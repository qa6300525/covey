"""FEAT-046 regressions: diskless direct stop in task runner, SIGUSR2 async-signal-safe emergency stop,
wake.json stop_signal capability negotiation, hard_stop_later SIGKILL escalation, core/task_stop.py,
web_sync handoff stop preservation, and AST anti-regression gates."""
from __future__ import annotations

import ast
import importlib
import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import runner, runner_ipc, task_controls, web_ops, web_sync
from covey.app.runtime import Runtime
from covey.core import jobs, run_dir
from covey.core.jobs import JOB_STOP_ACTION_KIND
from covey.cards.dispatch_card import STOP_KIND as DISPATCH_STOP_KIND

REPO = Path(__file__).resolve().parents[1]


class TestRunnerDirectStopAndControls(unittest.TestCase):
    def test_runner_take_inbox_stop_bypasses_generic_card_routing(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / run_dir.INBOX).mkdir()
            job = SimpleNamespace(
                job_id=42, message_id="m-42", topic_id="t-42", chat_id="c-42",
                harness_id="codex", binding_revision=0,
            )
            rt = Runtime(script_path="/tmp/fake.py")
            rt.access = SimpleNamespace(allows=lambda _op, _ch: True)
            generic_called = []
            stop_calls = []
            dispatch_calls = []
            replies = []

            gateway = SimpleNamespace(
                runtime=rt,
                handle_card_action_event=lambda *a, **k: generic_called.append(a),
            )
            ctx = SimpleNamespace(options={"harness_id": "codex", "binding_revision": 0}, state_dir=d)
            app = SimpleNamespace(
                spec=SimpleNamespace(name="codex"),
                voice=SimpleNamespace(key=lambda *a: "k"),
                key=lambda *a: "k",
                harness=SimpleNamespace(context=ctx),
                messenger=SimpleNamespace(reply=lambda *a, **k: replies.append(a)),
                controls=SimpleNamespace(
                    stop_action=lambda _c, ev: stop_calls.append(ev) or True,
                    dispatch_stop=lambda _c, ev: dispatch_calls.append(ev) or True,
                ),
            )
            # 1. Valid bridge_job_stop (binding_revision == 0 matches)
            run_dir.post(d / run_dir.INBOX, {
                "kind": "card_event",
                "event": {"operator_id": "ou_1", "chat_id": "c-42", "message_id": "card-1", "event_id": "ev-1",
                          "action_value": {"kind": JOB_STOP_ACTION_KIND, "job_id": "42", "message_id": "m-42",
                                           "harness_id": "codex", "binding_revision": 0}},
            })
            # 2. Valid bridge_dispatch_stop
            run_dir.post(d / run_dir.INBOX, {
                "kind": "card_event",
                "event": {"operator_id": "ou_1", "chat_id": "c-42", "message_id": "card-2", "event_id": "ev-2",
                          "action_value": {"kind": DISPATCH_STOP_KIND, "job_id": "42", "topic_id": "t-42"}},
            })
            # 3. Stale binding_revision (1 != 0)
            run_dir.post(d / run_dir.INBOX, {
                "kind": "card_event",
                "event": {"operator_id": "ou_1", "chat_id": "c-42", "message_id": "card-3", "event_id": "ev-3",
                          "action_value": {"kind": JOB_STOP_ACTION_KIND, "job_id": "42", "message_id": "m-42",
                                           "harness_id": "codex", "binding_revision": 1}},
            })
            with mock.patch("covey.app.runner_ipc.context_for_job", return_value=ctx):
                runner_ipc.take_inbox(gateway, app, job, ctx, d)
            self.assertEqual(generic_called, [])
            self.assertEqual(len(stop_calls), 1)
            self.assertEqual(len(dispatch_calls), 1)
            self.assertEqual(len(replies), 1)

    def test_cancel_reply_job_sets_cancel_and_arms_hard_stop_before_io(self):
        rt = Runtime(script_path="/tmp/fake.py")
        job = SimpleNamespace(
            job_id=7, message_id="m-7", topic_id="t-7", chat_id="c-7",
            execution_lock=threading.Lock(), execution_started=True,
            cancelled_before_start=False, cancel_event=threading.Event(),
            cancel_requested_by="", cancel_requested_at="",
            answer_finalized=False, progress=SimpleNamespace(),
            runtime=jobs.RunState(), backend_process=None,
        )
        rt.jobs.find = lambda *a, **k: job
        order = []

        def fake_hard_stop(j, _log, **_kw):
            order.append(("hard_stop", j.cancel_event.is_set(), j.cancel_requested_by))
            return None

        def fake_show_stopping(_ctx, j):
            order.append(("show_stopping", j.cancel_event.is_set(), j.cancel_requested_by))
            return True

        def fake_record(_ctx, j, status, _msg):
            order.append(("record", status, j.cancel_event.is_set()))

        ctrl = task_controls.TaskControls.__new__(task_controls.TaskControls)
        ctrl.runtime = rt
        ctrl.voice = SimpleNamespace(key=lambda *a: "k")
        ctrl.messenger = SimpleNamespace(reply=lambda *a, **k: None)
        ctrl.cards = SimpleNamespace(show_stopping=fake_show_stopping)
        ctrl.steering = SimpleNamespace(close_task_controls=lambda *a, **k: None)
        ctrl.record_job_state = fake_record
        ctx = SimpleNamespace(topic_id="t-7", state_dir=Path("/tmp"))

        with mock.patch.object(task_controls, "context_for_job", return_value=ctx), \
             mock.patch.object(task_controls, "hard_stop_later", side_effect=fake_hard_stop):
            ok = ctrl.cancel_reply_job_from_card(ctx, {"job_id": "7", "message_id": "m-7", "by": "web"}, "c-7", "ev-7")
        self.assertTrue(ok)
        self.assertEqual(order[0], ("hard_stop", True, "web"))
        self.assertEqual(order[1], ("show_stopping", True, "web"))
        self.assertEqual(order[2], ("record", "cancel_requested", True))


class TestSigusr2EmergencyStopAndCompat(unittest.TestCase):
    def test_signal_stop_requires_stop_signal_capability_in_wake_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_dir = Path(tmp) / "old"
            new_dir = Path(tmp) / "new"
            old_dir.mkdir()
            new_dir.mkdir()
            prev_wake = signal.getsignal(run_dir.WAKE_SIGNAL)
            prev_stop = signal.getsignal(run_dir.STOP_SIGNAL)
            prev_fd = signal.set_wakeup_fd(-1)
            signal.set_wakeup_fd(prev_fd)
            fd1 = runner_ipc.accept_wake(old_dir, stop_signal=False)
            try:
                self.assertIsNotNone(fd1)
                self.assertTrue(run_dir.wake_runner(old_dir))
                runner_ipc.await_wake(fd1, 2)
                # Old wake.json has no stop_signal flag -> signal_stop MUST refuse
                self.assertFalse(run_dir.signal_stop(old_dir))
            finally:
                runner_ipc.release_wake(fd1)
                signal.signal(run_dir.WAKE_SIGNAL, prev_wake)
                signal.signal(run_dir.STOP_SIGNAL, prev_stop)
                signal.set_wakeup_fd(prev_fd)

            fd2 = runner_ipc.accept_wake(new_dir, stop_signal=True)
            try:
                self.assertIsNotNone(fd2)
                wake_doc = json.loads((new_dir / run_dir.WAKE).read_text())
                # wake.json MUST stay strictly equal to process_identity(pid) so older Bridges (4dec40b02)
                # that check `process_identity(pid) != named` keep SIGUSR1 wake-up compatibility.
                from covey.core.process import process_identity
                self.assertEqual(wake_doc, process_identity(os.getpid()))
                self.assertNotIn(run_dir.STOP_SIGNAL_CAP, wake_doc)
                stop_doc = json.loads((new_dir / run_dir.STOP_WAKE).read_text())
                self.assertIs(stop_doc.get(run_dir.STOP_SIGNAL_CAP), True)
                self.assertTrue(run_dir.wake_runner(new_dir))
                runner_ipc.await_wake(fd2, 2)
                self.assertTrue(run_dir.signal_stop(new_dir))
                runner_ipc.await_wake(fd2, 2)
                # Forward/upstream compat: signal_stop also accepts stop_signal in wake.json when stop-signal.json is absent.
                (new_dir / run_dir.STOP_WAKE).unlink()
                (new_dir / run_dir.WAKE).write_text(json.dumps({**wake_doc, run_dir.STOP_SIGNAL_CAP: True}))
                self.assertTrue(run_dir.signal_stop(new_dir))
                runner_ipc.await_wake(fd2, 2)
            finally:
                runner_ipc.release_wake(fd2)
                signal.signal(run_dir.WAKE_SIGNAL, prev_wake)
                signal.signal(run_dir.STOP_SIGNAL, prev_stop)
                signal.set_wakeup_fd(prev_fd)

    def test_apply_emergency_stop_atomic_and_refined_by_late_click(self):
        job = SimpleNamespace(
            job_id=9, message_id="m-9", topic_id="t-9", chat_id="c-9",
            execution_lock=threading.Lock(), execution_started=True,
            cancelled_before_start=False, cancel_event=threading.Event(),
            cancel_requested_by="", cancel_requested_at="",
            answer_finalized=False, progress=None, runtime=jobs.RunState(),
        )
        logs = []
        self.assertTrue(runner.apply_emergency_stop(job, logs.append))
        self.assertTrue(job.cancel_event.is_set())
        self.assertEqual(job.cancel_requested_by, "card")
        self.assertTrue(job.runtime.signal_stopped)

        # Late forwarded click refines source to "web" and clears signal_stopped
        rt = Runtime(script_path="/tmp/fake.py")
        rt.jobs.find = lambda *a, **k: job
        ctrl = task_controls.TaskControls.__new__(task_controls.TaskControls)
        ctrl.runtime = rt
        ctrl.voice = SimpleNamespace(key=lambda *a: "k")
        ctrl.messenger = SimpleNamespace(reply=lambda *a, **k: None)
        ctrl.cards = SimpleNamespace(show_stopping=lambda *a, **k: False)
        ctrl.steering = SimpleNamespace(close_task_controls=lambda *a, **k: None)
        ctrl.record_job_state = lambda *a, **k: None
        ctx = SimpleNamespace(topic_id="t-9", state_dir=Path("/tmp"))
        with mock.patch.object(task_controls, "context_for_job", return_value=ctx), \
             mock.patch.object(task_controls, "hard_stop_later", return_value=None):
            ctrl.cancel_reply_job_from_card(ctx, {"job_id": "9", "message_id": "m-9", "by": "web"}, "c-9", "ev-9")
        self.assertEqual(job.cancel_requested_by, "web")
        self.assertFalse(job.runtime.signal_stopped)

        # Finalized job is never overwritten
        job.answer_finalized = True
        self.assertFalse(runner.apply_emergency_stop(job, logs.append))

    def test_hard_stop_later_escalates_sigterm_to_sigkill_within_6s(self):
        code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)"
        proc = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
        try:
            job = SimpleNamespace(job_id=77, answer_finalized=False, backend_process=None)
            logs = []
            started = time.monotonic()
            timer = task_controls.hard_stop_later(job, logs.append, after=0.1, kill_after=0.3, wait_for_process=True)
            self.assertIsNotNone(timer)
            job.backend_process = proc  # Attached after timer armed (wait_for_process=True)
            proc.wait(timeout=5.0)
            elapsed = time.monotonic() - started
            self.assertLess(elapsed, 6.0)
            self.assertIsNotNone(proc.poll())
            self.assertTrue(any("SIGKILL" in line for line in logs))
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.wait(timeout=2)

    def test_check_stop_timeouts_escalates_once_and_drops_old_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            jobs.upsert_job_record(state, "k-1", job_id=1, status="running")
            jobs.upsert_job_record(state, "k-2", job_id=2, status="running")
            d1, d2 = state / "r1", state / "r2"
            d1.mkdir()
            d2.mkdir()
            rt = Runtime(script_path="/tmp/fake.py")
            logs = []
            rt.log_sink = logs.append
            runner_ipc._record_stop_watch(rt, state, {"kind": JOB_STOP_ACTION_KIND, "job_id": "1"}, d1, "k-1")
            runner_ipc._record_stop_watch(rt, state, {"kind": JOB_STOP_ACTION_KIND, "job_id": "2"}, d2, "k-2")
            self.assertTrue(runner_ipc.has_pending_stop(rt, 1))

            now = time.monotonic() + 10.0
            with mock.patch.object(runner_ipc, "here", return_value=True), \
                 mock.patch.object(runner_ipc, "signal_stop", side_effect=lambda d: d == d1) as sig:
                esc1 = runner_ipc.check_stop_timeouts(rt, now=now, after=5.0, job_id=1)
                esc1_again = runner_ipc.check_stop_timeouts(rt, now=now + 1.0, after=5.0, job_id=1)
                esc2 = runner_ipc.check_stop_timeouts(rt, now=now, after=5.0, job_id=2)
            self.assertEqual(esc1, [1])
            self.assertEqual(esc1_again, [])
            self.assertEqual(esc2, [])
            self.assertEqual(sig.call_count, 2)
            self.assertNotIn("2", rt.stop_watches)
            self.assertFalse(runner_ipc.has_pending_stop(rt, 1))
            runner_ipc.forget_stop_watch(rt, 1)
            self.assertNotIn("1", rt.stop_watches)


class TestTaskStopAndWebSyncHandoff(unittest.TestCase):
    def test_task_stop_uses_remember_and_falls_back_to_sigusr2(self):
        task_stop = importlib.import_module("covey.core.task_stop")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            d = run_dir.run_dir(state, "k-stop")
            d.mkdir(parents=True)
            (d / run_dir.HANDOFF).write_text(json.dumps({
                "owner": "ou_1",
                "job": {"fields": {"job_id": 5, "topic_id": "t-5", "chat_id": "c-5", "message_id": "k-stop"}},
            }))
            with mock.patch.object(run_dir, "runner_here", return_value=True), \
                 mock.patch.object(run_dir, "send_click", side_effect=OSError("disk full")), \
                 mock.patch.object(run_dir, "signal_stop", return_value=True) as sig:
                err = task_stop.stop_runner(state, "k-stop", 5, "t-5", event_id="ev-s")
            self.assertEqual(err, "")
            sig.assert_called_once_with(d)

    def test_web_sync_leaving_preserves_stop_and_close_waits_for_active_stop(self):
        self.assertTrue(web_sync.stops_by_number({"kind": "stop", "payload": {"target_job_id": 12}}))
        self.assertFalse(web_sync.stops_by_number({"kind": "stop", "payload": {}}))
        self.assertFalse(web_sync.stops_by_number({"kind": "say", "payload": {"target_job_id": 12}}))

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rt = Runtime(script_path="/tmp/fake.py")
            rt.state_dir = state
            rt.owner_open_id = "ou_1"
            rt.access = SimpleNamespace(owner_chat=lambda: "oc_1", is_owner=lambda _u: True)
            env = SimpleNamespace(runtime=rt, state_dir=state, topics=SimpleNamespace(apps={}, target=lambda *a: None))
            ws = web_sync.WebSync(rt, env)
            try:
                # 1. During shutdown: skip new non-stop ops, keep stop-by-number, leave failed stop unacked
                rt.shutdown.set()
                acks = []
                ops_ran = []

                def fake_req(method, path, body=None, **_kw):
                    if path.startswith("/sync/inbox"):
                        return {"items": [
                            {"seq": 1, "op_id": "op-say", "kind": "say", "payload": {"text": "hi"}},
                            {"seq": 2, "op_id": "op-stop", "kind": "stop", "payload": {"target_job_id": 88}},
                        ]}
                    if path == "/sync/ack":
                        acks.extend(body.get("results", []))
                    return {}

                ws.client.request = fake_req
                ws.ops.run = lambda row: ops_ran.append(row["op_id"]) or ("failed", "closing")
                ws.inbox_once(concurrent=False)
                self.assertEqual(ops_ran, ["op-stop"])
                self.assertEqual(acks, [])

                # 2. Next Bridge (shutdown cleared): interrupted "received" stop-by-number is redone
                rt.shutdown.clear()
                ops_ran.clear()
                ws._inbox_after = 0
                ws.ops.run = lambda row: ops_ran.append(row["op_id"]) or ("done", "#88 已经停下")
                ws.inbox_once(concurrent=False)
                self.assertIn("op-stop", ops_ran)
                self.assertTrue(any(r["op_id"] == "op-stop" and r["state"] == "done" for r in acks))

                # 3. close() waits briefly for forwarded stop until job finalizes
                job = SimpleNamespace(job_id=88, answer_finalized=False)
                rt.jobs.find = lambda jid: job if jid == 88 else None
                rt.stops_sent.add("88")

                def finish_soon():
                    time.sleep(0.12)
                    job.answer_finalized = True

                threading.Thread(target=finish_soon, daemon=True).start()
                t0 = time.monotonic()
                ws.close()
                dt = time.monotonic() - t0
                self.assertGreaterEqual(dt, 0.08)
                self.assertLess(dt, 2.0)
            finally:
                ws.close()

    def test_web_ops_stop_reports_already_stopped_owner_cancel(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rt = Runtime(script_path="/tmp/fake.py")
            rt.state_dir = state
            rt.owner_open_id = "ou_1"
            rt.access = SimpleNamespace(owner_chat=lambda: "oc_1", is_owner=lambda _u: True)
            rt.jobs = SimpleNamespace(topic_jobs=lambda *a: [])
            env = SimpleNamespace(runtime=rt, state_dir=state, topics=SimpleNamespace(apps={}, target=lambda *a: None))
            ops = web_ops.Ops(env)
            jobs.upsert_job_record(state, "m-55", job_id=55, topic_id="t-55", chat_id="oc_1",
                                   status="cancelled", cancel_requested_by="web")
            fake_ctx = SimpleNamespace(topic_id="t-55", state_dir=state)
            with mock.patch.object(ops, "topic", return_value=(SimpleNamespace(), fake_ctx)):
                res = ops.stop(state, "oc_1", {"op_id": "op-55", "topic_key": "t-55"}, {"target_job_id": 55})
            self.assertEqual(res, "#55 已经停下")


class TestFastStopAstGates(unittest.TestCase):
    def test_sigusr2_only_in_core_run_dir(self):
        hits = []
        for root in ("covey", "bin", "extensions"):
            base = REPO / root
            if not base.exists():
                continue
            for path in base.rglob("*.py"):
                tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
                if any(
                    (isinstance(node, ast.Attribute) and node.attr == "SIGUSR2")
                    or (isinstance(node, ast.Name) and node.id == "SIGUSR2")
                    for node in ast.walk(tree)
                ):
                    hits.append(str(path.relative_to(REPO)))
        self.assertEqual(hits, ["covey/core/run_dir.py"])

    def test_runner_ipc_and_task_controls_and_task_stop_ast_invariants(self):
        # 1. runner_ipc: STOP_KINDS, empty lambda for STOP_SIGNAL, take_inbox bypass
        ipc_src = (REPO / "covey/app/runner_ipc.py").read_text(encoding="utf-8")
        ipc_tree = ast.parse(ipc_src)
        stop_kinds_found = False
        for node in ipc_tree.body:
            if isinstance(node, ast.Assign):
                for tgt in node.targets:
                    if isinstance(tgt, ast.Name) and tgt.id == "STOP_KINDS":
                        names = {e.id for e in ast.walk(node.value) if isinstance(e, ast.Name)}
                        self.assertTrue({"JOB_STOP_ACTION_KIND", "DISPATCH_STOP_KIND"} <= names)
                        stop_kinds_found = True
        self.assertTrue(stop_kinds_found)

        accept_fn = next(n for n in ipc_tree.body if isinstance(n, ast.FunctionDef) and n.name == "accept_wake")
        stop_sig_calls = [
            c for c in ast.walk(accept_fn)
            if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "signal"
            and c.args and isinstance(c.args[0], ast.Name) and c.args[0].id == "STOP_SIGNAL"
        ]
        self.assertTrue(stop_sig_calls)
        for call in stop_sig_calls:
            if len(call.args) >= 2 and isinstance(call.args[1], ast.Lambda):
                self.assertIsInstance(call.args[1].body, ast.Constant)
                self.assertIsNone(call.args[1].body.value)

        # 2. task_controls: cancel_event.set() and hard_stop_later() before cards/record IO
        tc_src = (REPO / "covey/app/task_controls.py").read_text(encoding="utf-8")
        tc_tree = ast.parse(tc_src)
        tc_cls = next(n for n in tc_tree.body if isinstance(n, ast.ClassDef) and n.name == "TaskControls")
        cancel_fn = next(n for n in tc_cls.body if isinstance(n, ast.FunctionDef) and n.name == "cancel_reply_job_from_card")
        cancel_line = next(c.lineno for c in ast.walk(cancel_fn)
                           if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute) and c.func.attr == "set"
                           and isinstance(c.func.value, ast.Attribute) and c.func.value.attr == "cancel_event")
        hard_line = next(c.lineno for c in ast.walk(cancel_fn)
                         if isinstance(c, ast.Call) and isinstance(c.func, ast.Name) and c.func.id == "hard_stop_later")
        io_lines = [c.lineno for c in ast.walk(cancel_fn)
                    if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)
                    and c.func.attr in ("show_stopping", "record_job_state")]
        self.assertTrue(io_lines)
        self.assertLess(cancel_line, min(io_lines))
        self.assertLess(hard_line, min(io_lines))

        # 3. core/task_stop.py: stop_click uses remember_topic_message, never move_topic_message
        ts_src = (REPO / "covey/core/task_stop.py").read_text(encoding="utf-8")
        self.assertIn("remember_topic_message", ts_src)
        self.assertNotIn("move_topic_message", ts_src)


class TestWebSyncObjectNewStubCompat(unittest.TestCase):
    def test_websync_object_new_stub_handles_stop_and_close_without_attribute_error(self):
        import threading
        from covey.app import web_sync as web_sync_mod
        from covey.core import web_sync as core_web_sync

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            acks = []

            class _FakeRuntime:
                shutdown = threading.Event()

                class access:
                    @staticmethod
                    def owner_chat():
                        return "oc_stub"

                @staticmethod
                def log(_msg):
                    pass

            class _FakeClient:
                def __init__(self):
                    self.sent = False

                def request(self, method, path, body=None, **_kw):
                    if path.startswith("/sync/inbox"):
                        if self.sent:
                            return {"items": []}
                        self.sent = True
                        return {
                            "items": [
                                {
                                    "seq": 1,
                                    "op_id": "op-stop-stub",
                                    "kind": "stop",
                                    "topic_key": "t-1",
                                    "payload": {"target_job_id": 12},
                                }
                            ]
                        }
                    if path == "/sync/ack":
                        acks.append(body)
                        return {"ok": True}
                    return {}

            class _FakeOps:
                @staticmethod
                def run(_row):
                    return ("done", "已请停下 #12")

                @staticmethod
                def opened_topic(_row):
                    return ""

                @staticmethod
                def drain_queued_inputs(_state, _chat):
                    return []

            class _FakeCollector:
                @staticmethod
                def touch(_tk):
                    pass

            class _FakeShared:
                lock = threading.Lock()
                stuck = {}

            class _FakeEnv:
                state_dir = state

            def make_stub():
                s = object.__new__(web_sync_mod.WebSync)
                s.env = _FakeEnv()
                s.ops = _FakeOps()
                s.runtime = _FakeRuntime()
                s.client = _FakeClient()
                s.collector = _FakeCollector()
                s.shared = _FakeShared()
                s.wake = threading.Event()
                s.ledger = core_web_sync.Ledger(state)
                s._inbox_after = 0
                s._in_flight_lock = threading.Lock()
                s._in_flight_ops = set()
                s.inbox_waited = False
                s.settings_due = False
                s.tidy_stamps = None
                s.touch_soon = lambda _t: None
                return s

            stub_a = make_stub()
            stub_b = make_stub()
            self.assertFalse(stub_a._has_stopping_in_flight())
            stub_a._wait_stopping_on_close(timeout=0.05)
            # Inline stop op via inbox_once must not raise AttributeError on object.__new__(WebSync).
            fresh = stub_a.inbox_once(async_slow=False, concurrent=False)
            self.assertEqual(fresh, 1)
            self.assertEqual(len(acks), 1)
            self.assertEqual(acks[0]["results"][0]["state"], "done")
            self.assertFalse(stub_a._has_stopping_in_flight())
            # Per-instance isolation: mutating stub_a's stopping set must not leak into stub_b.
            stub_a._stopping_ops_set().add("op-only-a")
            self.assertNotIn("op-only-a", stub_b._stopping_ops_set())
            self.assertFalse(stub_b._has_stopping_in_flight())


if __name__ == "__main__":
    unittest.main()
