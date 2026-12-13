"""Regression tests for W50 Batch 2 / B1 (IMP-010) on e4daa204:
1. Running commands no longer hold a permanent ``maybe_stuck`` exemption when silent past threshold,
   while active output stays not stuck and auto-unstick never kills a running command.
2. ``status_line.trace_progress()`` skips ``BRIDGE_NOTE`` so Bridge restarts never reset quiet timing.
3. ``turn_delivery.py`` & ``stale.py`` never strand ``waiting_user`` turns in ``running`` / ``cancel_requested``,
   clear ``process_alive`` / ``command_since`` on settlement, and preserve T233 daytime side-lane quiet gating.
4. Read-only web diagnostic interface (``stuck_check.diagnostic_view`` / ``running_diagnostics`` +
   ``web_ops.Ops.stuck_look`` + ``web_sync`` ephemeral full-JSON probe ack) for Batch 6.
5. One-off cleanup script ``scripts/cleanup_w50_zombie_jobs.py`` (dry-run by default; safe ``--apply``).
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import butler, stale, stuck_check, turn_delivery, web_ops, web_sync as app_web
from covey.core import progress, status_line, web_sync
from covey.core.jobs import job_key, job_path, read_job_record, upsert_job_record
from covey.core.longtask import TaskMonitor
from covey.core.run_dir import run_dir
from covey.core.state import write_json
from covey.core.trace import BRIDGE_NOTE, ToolTrace
from test_progress import MonitorTest
from test_web_sync import CHAT, TOPIC, WebCase

NOW = 1_800_000_000.0
REPO = Path(__file__).resolve().parents[1]


def _load_cleanup_script():
    spec = importlib.util.spec_from_file_location("cleanup_w50_zombie_jobs", REPO / "scripts" / "cleanup_w50_zombie_jobs.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _running_record(**overrides):
    base = {
        "status": "running",
        "timings": {"execution_started": NOW - 3600},
        "last_activity_at": NOW - 60,
        "last_activity": "在跑测试",
    }
    base.update(overrides)
    return base


class CommandStuckTest(unittest.TestCase):
    def test_silent_running_command_past_threshold_is_maybe_stuck_without_auto_kill(self):
        # Active command (started 45m ago, had output 1m ago): not stuck, no false positive.
        active_rec = _running_record(last_activity_at=NOW - 60, command_since=NOW - 2700)
        active = progress.progress(active_rec, now=NOW, stuck_after=1800)
        self.assertFalse(active["maybe_stuck"])
        self.assertEqual(active["command"], {"since": int(NOW - 2700), "seconds": 2700, "long": True})

        # Silent command (started 45m ago, no output for 45m): maybe_stuck=True AND command stays populated.
        silent_rec = _running_record(last_activity_at=NOW - 2700, command_since=NOW - 2700)
        silent = progress.progress(silent_rec, now=NOW, stuck_after=1800)
        self.assertTrue(silent["maybe_stuck"])
        self.assertEqual(silent["command"], {"since": int(NOW - 2700), "seconds": 2700, "long": True})
        self.assertEqual(progress.board_words(silent, NOW), ["可能卡住了"])

        # Butler snapshot surfaces stuck for silent command and waiting-for-command for active command; no process kill.
        self.assertIn("可能卡住了", butler.progress_words(silent_rec, [], NOW)[0])
        self.assertIn("在等一条命令跑完", butler.progress_words(active_rec, [], NOW)[0])

    def test_running_command_trace_only_silent_vs_active_progress_note(self):
        trace = ToolTrace()
        trace.accept("tool", {
            "id": "cmd-1",
            "name": "bash",
            "status": "running",
            "detail": "运行测试 · pytest",
            "started_at": NOW - 2400,
        })
        silent = progress.progress({"status": "running"}, trace=trace, now=NOW, stuck_after=1800)
        self.assertTrue(silent["maybe_stuck"])
        self.assertEqual(silent["command"]["seconds"], 2400)

        # Fresh record activity (e.g. streamed output 2m ago) keeps maybe_stuck False.
        active = progress.progress({"status": "running", "last_activity_at": NOW - 120}, trace=trace, now=NOW, stuck_after=1800)
        self.assertFalse(active["maybe_stuck"])
        self.assertEqual(active["command"]["seconds"], 2400)

    def test_monitor_marks_silent_command_stuck_and_clears_on_output(self):
        wall = [NOW]
        records, updates, told = [], [], []
        job, monitor = MonitorTest.monitor(self, wall, records=records, updates=updates, stuck=told.append)
        job.tool_trace.accept("tool", {
            "id": "cmd-1",
            "name": "bash",
            "status": "running",
            "detail": "跑评测 · python3 eval.py",
            "started_at": NOW,
        })
        monitor.tick()
        wall[0] = NOW + 2400
        monitor.last_ui = float("-inf")
        monitor.tick()
        self.assertEqual(told, [True])
        self.assertIn("可能卡住了", updates[-1])
        self.assertIn("在等一条命令跑完", updates[-1])

        # New output resets quiet timer and clears maybe_stuck without killing.
        wall[0] = NOW + 2460
        monitor.output()
        monitor.last_ui = float("-inf")
        monitor.tick()
        self.assertNotIn("可能卡住了", updates[-1])
        self.assertIn("在等一条命令跑完", updates[-1])


class BridgeNoteQuietTimerTest(unittest.TestCase):
    def test_trace_progress_skips_bridge_note_on_restart(self):
        trace = ToolTrace()
        trace.accept("tool", {
            "id": "cmd-1",
            "name": "bash",
            "status": "running",
            "detail": "跑任务 · ./run.sh",
            "started_at": NOW,
        })
        trace.note("bridge-restart-1", "Bridge 重启后恢复跟踪", title=BRIDGE_NOTE, received_at=NOW + 2100)
        _current, stamp, _phrase = status_line.trace_progress(trace, NOW + 2200)
        self.assertEqual(stamp, NOW)

    def test_trace_progress_skips_bridge_note_in_subtask(self):
        root = ToolTrace()
        child = ToolTrace()
        root.agents["sub-1"] = {"name": "子任务", "status": "running", "started_at": NOW + 10}
        root.children["sub-1"] = child
        child.accept("tool", {
            "id": "c-1",
            "name": "read",
            "status": "done",
            "detail": "a.py",
            "started_at": NOW + 15,
            "ended_at": NOW + 20,
        })
        child.steps["note-1"] = {"title": BRIDGE_NOTE, "status": "done", "started": NOW + 2000, "ended": NOW + 2000}
        _current, stamp, _phrase = status_line.trace_progress(root, NOW + 2100)
        self.assertEqual(stamp, NOW + 20)

    def test_monitor_does_not_reset_quiet_timer_after_bridge_restart(self):
        wall = [NOW]
        records, updates, told = [], [], []
        job, monitor = MonitorTest.monitor(self, wall, records=records, updates=updates, stuck=told.append)
        job.tool_trace.accept("tool", {
            "id": "cmd-1",
            "name": "bash",
            "status": "running",
            "detail": "跑测试 · python3 -m unittest",
            "started_at": NOW,
        })
        monitor.tick()
        job.tool_trace.note("bridge-restart-1", "Bridge 已重启并重新接管此任务", title=BRIDGE_NOTE, received_at=NOW + 2100)
        wall[0] = NOW + 2200
        monitor.last_ui = float("-inf")
        monitor.tick()
        self.assertEqual(records[-1]["last_activity_at"], int(NOW))
        self.assertEqual(records[-1]["last_progress_age_seconds"], 2200)
        self.assertEqual(told, [True])


class WaitingUserStateMachineTest(unittest.TestCase):
    def _make_delivery(self, state_dir: Path, *, status="waiting_user", deferred=True, cancel_requested=False,
                       deliver_questions_ok=True, record_attempt_raises=False, restore_raises=False):
        key = job_key("m-wait", 42)
        cp = state_dir / "cp.json"
        write_json(cp, {"requires_user": True, "question": "要继续吗？"})
        initial_status = "cancel_requested" if cancel_requested else "running"
        upsert_job_record(
            state_dir,
            key,
            job_id=42,
            message_id="m-wait",
            chat_id="oc_1",
            topic_id="a" * 32,
            status=initial_status,
            process_alive=True,
            command_since=int(NOW - 300),
            checkpoint_path=str(cp),
        )
        cancel_ev = threading.Event()
        if cancel_requested:
            cancel_ev.set()
        job = SimpleNamespace(
            job_id=42,
            message_id="m-wait",
            chat_id="oc_1",
            topic_id="a" * 32,
            checkpoint_path=str(cp),
            checkpoint_question_deferred=deferred,
            checkpoint_question_error="",
            checkpoint_question_registration_pending=False,
            paused_question_delivery=None,
            progress=None,
            cancel_event=cancel_ev,
            cancel_requested_at="2026-12-13T00:00:00+00:00" if cancel_requested else None,
            timings={},
            tool_trace=ToolTrace(),
            diff_artifact_path="",
            diff_json_path="",
        )
        turn = SimpleNamespace(
            status=status,
            status_message="等待确认",
            final_text="方案如上。\n\n要继续吗？",
            allow_resume=False,
            verified_delivery=None,
            verified_outcome=None,
            outcome=None,
            session_kept=False,
        )
        ctx = SimpleNamespace(
            state_dir=state_dir,
            workdir=state_dir,
            history_path=state_dir / "topics" / ("a" * 32) / "history.jsonl",
            profile="default",
            reply_to_message_id="om_1",
        )
        logs = []
        runtime = SimpleNamespace(log=logs.append)

        def record_job_state(_ctx, j, st, msg, **extra):
            upsert_job_record(state_dir, job_key(j.message_id, j.job_id), status=st, status_message=msg, **extra)

        cards = SimpleNamespace(
            render_stream_final=lambda _j, text, **_kw: {"body": text},
            exceeds_stream_card_limit=lambda _c: False,
            body_cut=lambda _j: False,
            update_job_streaming_reply=lambda *_a, **_kw: True,
            finalize_trace=lambda *_a, **_kw: True,
            reveal_held=lambda *_a, **_kw: None,
            stop_streaming=lambda *_a, **_kw: None,
            set_lead_summary=lambda *_a, **_kw: None,
            lead_first=lambda *_a, **_kw: None,
        )
        questions = SimpleNamespace(deliver_checkpoint_questions=lambda *_a, **_kw: deliver_questions_ok)
        steering = SimpleNamespace(close_task_controls=lambda *_a, **_kw: None)
        artifacts = SimpleNamespace(send_result_file=lambda *_a, **_kw: False)
        sent_msgs = []
        delivery = turn_delivery.TurnDelivery(
            ctx=ctx,
            job=job,
            turn=turn,
            prefix="test",
            retry=None,
            cards=cards,
            runtime=runtime,
            artifacts=artifacts,
            questions=questions,
            steering=steering,
            record_job_state=record_job_state,
            send_text=lambda _c, _chat, text, _key: (sent_msgs.append(text), True)[1],
        )
        return key, delivery, turn, logs, sent_msgs

    def test_awaiting_form_record_attempt_exception_still_settles_to_waiting_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            key, delivery, _turn, _logs, _sent = self._make_delivery(state, deliver_questions_ok=True)
            with mock.patch.object(turn_delivery, "record_attempt", side_effect=OSError("disk full")):
                delivery.deliver(snapshot=None)
            rec = read_job_record(job_path(state, key))
            self.assertEqual(rec["status"], "waiting_user")
            self.assertFalse(rec["process_alive"])
            self.assertIsNone(rec["command_since"])

    def test_standalone_record_attempt_exception_logs_via_self_runtime_without_name_error(self):
        with tempfile.TemporaryDirectory() as tmp1:
            state1 = Path(tmp1)
            # Branch 1: standalone_verified (done turn) -> deliver() logs via self.runtime.log
            key1, delivery1, turn1, logs1, _sent1 = self._make_delivery(state1, status="done", deferred=False)
            turn1.verified_delivery = {"body": "ok"}
            turn1.verified_outcome = SimpleNamespace(status="completed")
            with mock.patch.object(turn_delivery, "record_attempt", side_effect=OSError("disk full")), \
                 mock.patch.object(delivery1, "send", return_value=(True, False)), \
                 mock.patch.object(delivery1, "note_standalone_result"):
                delivery1.deliver(snapshot=None)
            rec1 = read_job_record(job_path(state1, key1))
            self.assertEqual(rec1["status"], "done")
            self.assertFalse(rec1["process_alive"])
            self.assertTrue(any("delivery attempt recording failed: disk full" in line for line in logs1))

        with tempfile.TemporaryDirectory() as tmp2:
            state2 = Path(tmp2)
            # Branch 2: standalone_question undelivered -> deliver() logs via self.runtime.log
            key2, delivery2, _turn2, logs2, _sent2 = self._make_delivery(state2, status="waiting_user", deferred=False)
            delivery2.job.paused_question_delivery = {"question": "要继续吗？"}
            with mock.patch.object(turn_delivery, "record_attempt", side_effect=OSError("io err")), \
                 mock.patch.object(delivery2, "send", return_value=(False, False)), \
                 mock.patch.object(delivery2, "note_standalone_result"):
                delivery2.deliver(snapshot=None)
            rec2 = read_job_record(job_path(state2, key2))
            self.assertEqual(rec2["status"], "failed")
            self.assertFalse(rec2["process_alive"])
            self.assertTrue(any("paused question attempt recording failed: io err" in line for line in logs2))

    def test_awaiting_form_restore_original_exception_still_settles_to_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            key, delivery, _turn, _logs, _sent = self._make_delivery(state, deliver_questions_ok=False)
            with mock.patch.object(turn_delivery.saved_send, "restore_original", side_effect=RuntimeError("boom")):
                delivery.deliver(snapshot=None)
            rec = read_job_record(job_path(state, key))
            self.assertEqual(rec["status"], "failed")
            self.assertFalse(rec["process_alive"])
            self.assertIsNone(rec["command_since"])

    def test_cancel_requested_before_waiting_user_settles_legally_to_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            key, delivery, _turn, _logs, _sent = self._make_delivery(state, cancel_requested=True)
            delivery.deliver(snapshot=None)
            rec = read_job_record(job_path(state, key))
            self.assertEqual(rec["status"], "done")
            self.assertFalse(rec["process_alive"])
            self.assertIsNone(rec["command_since"])

    def test_waiting_user_settlement_clears_process_alive_and_preserves_t233_side_quiet(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            key, delivery, _turn, _logs, sent_msgs = self._make_delivery(state, deferred=False)
            # Simulate T233 side-lane daytime quiet (non-om_ top-level reply suppressed).
            delivery.ctx.reply_to_message_id = "web-op-1"
            delivery.job.paused_question_delivery = {"question": "要继续吗？"}
            with mock.patch("covey.app.lane_routing.should_suppress_dm", return_value=True):
                delivery.deliver(snapshot=None)
            rec = read_job_record(job_path(state, key))
            self.assertEqual(rec["status"], "waiting_user")
            self.assertFalse(rec["process_alive"])
            self.assertIsNone(rec["command_since"])
            self.assertEqual(sent_msgs, [])  # T233 daytime quiet suppressed Feishu DM push.

            # Stale close also keeps process_alive=False, command_since=None.
            upsert_job_record(state, key, process_alive=True, command_since=int(NOW - 100))
            gateway = SimpleNamespace(apps={}, runtime=SimpleNamespace(log=lambda _m: None))
            with mock.patch.object(stale, "_running", return_value=False):
                stale._close_waiting_user(gateway, SimpleNamespace(state_dir=state), key)
            closed = read_job_record(job_path(state, key))
            self.assertEqual(closed["status"], "cancelled")
            self.assertFalse(closed["process_alive"])
            self.assertIsNone(closed["command_since"])


class WebStuckDiagnosticsTest(WebCase):
    def test_stuck_look_registered_in_web_sync_kinds_and_probe_pool(self):
        self.assertIn("stuck_look", web_sync.KINDS)
        self.assertIn("stuck_look", app_web.WebSync.SLOW_INBOX_KINDS)
        self.assertIn("stuck_look", app_web.WebSync.PROBE_INBOX_KINDS)
        self.assertIn("stuck_look", app_web.WebSync.EPHEMERAL_RESULT_RETRY_ERRORS)

    def test_running_diagnostics_reports_stuck_silent_command_and_over_24h_readonly(self):
        k_stuck = job_key("m-stuck", 101)
        k_active = job_key("m-active", 102)
        k_done = job_key("m-done", 103)
        upsert_job_record(
            self.state, k_stuck, job_id=101, message_id="m-stuck", chat_id=CHAT, topic_id=TOPIC,
            status="running", timings={"execution_started": NOW - 90000},
            created_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(NOW - 90000)),
            last_activity_at=NOW - 3000, command_since=NOW - 3000, process_alive=True,
        )
        upsert_job_record(
            self.state, k_active, job_id=102, message_id="m-active", chat_id=CHAT, topic_id=TOPIC,
            status="running", timings={"execution_started": NOW - 600},
            created_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(NOW - 600)),
            last_activity_at=NOW - 30, command_since=NOW - 500, process_alive=True,
        )
        upsert_job_record(
            self.state, k_done, job_id=103, message_id="m-done", chat_id=CHAT, topic_id=TOPIC,
            status="done", timings={"execution_started": NOW - 1000},
        )
        before = read_job_record(job_path(self.state, k_stuck))
        snap = stuck_check.running_diagnostics(self.state, chat_id=CHAT, now=NOW, stuck_after=1800, check_runner=False)
        self.assertEqual(snap["mode"], "overview")
        self.assertEqual(snap["running_count"], 2)
        self.assertEqual(snap["maybe_stuck_count"], 1)
        self.assertEqual(snap["command_silent_count"], 1)
        self.assertEqual(snap["over_24h_count"], 1)
        self.assertEqual([item["job_id"] for item in snap["items"]], [101, 102])
        self.assertTrue(snap["items"][0]["maybe_stuck"])
        self.assertTrue(snap["items"][0]["over_24h"])
        self.assertFalse(snap["items"][1]["maybe_stuck"])
        self.assertEqual(read_job_record(job_path(self.state, k_stuck)), before)  # Strictly read-only.

    def test_web_ops_stuck_look_overview_topic_and_ephemeral_full_json_ack(self):
        self.topic()
        now = time.time()
        k_run = job_key("m-run", 201)
        upsert_job_record(
            self.state, k_run, job_id=201, message_id="m-run", chat_id=CHAT, topic_id=TOPIC,
            status="running", timings={"execution_started": now - 3600},
            last_activity_at=now - 2400, command_since=now - 2400, process_alive=True,
        )
        ops = web_ops.Ops(self.env)
        # Non-owner refused.
        self.runtime.access.is_owner = lambda _uid: False
        state_denied, msg_denied = ops.run({"op_id": "op-deny", "kind": "stuck_look", "topic_key": "", "payload": {}})
        self.assertEqual(state_denied, "failed")
        self.assertIn("使用者", msg_denied)

        # Owner overview mode returns full JSON.
        self.runtime.access.is_owner = lambda _uid: True
        state_ov, msg_ov = ops.run({"op_id": "op-ov", "kind": "stuck_look", "topic_key": "", "payload": {}})
        self.assertEqual(state_ov, "done")
        ov = json.loads(msg_ov)
        self.assertEqual(ov["mode"], "overview")
        self.assertEqual(ov["running_count"], 1)
        self.assertEqual(ov["maybe_stuck_count"], 1)

        # Owner single-topic mode via inbox_once sends untruncated JSON in /sync/ack.
        fake_facts = {
            "progress": progress.progress(read_job_record(job_path(self.state, k_run)), now=NOW, stuck_after=1800),
            "runner": True,
            "detached": True,
            "processes": [{"name": "pytest", "state": "S", "depth": 2, "busy": False}],
            "log_quiet": 120.4,
            "log": ["line1"],
            "steps": [{"at": int(NOW - 2400), "did": "在跑测试"}],
        }
        self.web.op("stuck_look", 1, "op-topic-1", TOPIC)
        with mock.patch.object(stuck_check, "facts", return_value=fake_facts):
            self.assertEqual(self.sync.inbox_once(async_slow=False), 1)
        self.assertEqual(len(self.web.acks), 1)
        self.assertEqual(self.web.acks[0]["state"], "done")
        topic_view = json.loads(self.web.acks[0]["message"])
        self.assertEqual(topic_view["mode"], "topic")
        self.assertEqual(topic_view["topic_key"], TOPIC)
        self.assertEqual(topic_view["job_id"], 201)
        self.assertEqual(topic_view["process_count"], 1)
        self.assertTrue(topic_view["progress"]["maybe_stuck"])


class ZombieCleanupScriptTest(unittest.TestCase):
    def test_cleanup_script_dry_run_and_apply_transitions_safely(self):
        mod = _load_cleanup_script()
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # 1. Dirty settled record (like the 6 W50 historical waiting_user -> cancelled records).
            k_dirty = job_key("m-dirty", 1391)
            old_ts = "2026-12-01T00:00:00+00:00"
            upsert_job_record(
                state, k_dirty, job_id=1391, message_id="m-dirty", chat_id="oc_1", topic_id=TOPIC,
                status="cancelled", execution_status="waiting_user", created_at=old_ts, updated_at=old_ts,
                process_alive=True, command_since=int(NOW - 50000),
            )
            p_dirty = job_path(state, k_dirty)
            raw_dirty = read_job_record(p_dirty)
            raw_dirty["updated_at"] = old_ts
            write_json(p_dirty, raw_dirty)

            # 2. Stranded running waiting_user record with dead runner (> 18h).
            k_stranded = job_key("m-stranded", 5001)
            upsert_job_record(
                state, k_stranded, job_id=5001, message_id="m-stranded", chat_id="oc_1", topic_id=TOPIC,
                status="running", execution_status="waiting_user", delivery_ok=True, question_delivery_ok=True,
                timings={"execution_started": NOW - 24 * 3600}, process_alive=True, command_since=int(NOW - 80000),
            )

            # 3. Stranded cancel_requested record with dead runner & delivered reply (> 18h).
            k_cancel = job_key("m-cancel", 5002)
            upsert_job_record(
                state, k_cancel, job_id=5002, message_id="m-cancel", chat_id="oc_1", topic_id=TOPIC,
                status="cancel_requested", execution_status="waiting_user", delivery_ok=True,
                timings={"execution_started": NOW - 20 * 3600}, process_alive=True,
            )

            # 4. Live runner record (> 18h) must NEVER be touched.
            k_live = job_key("m-live", 5003)
            upsert_job_record(
                state, k_live, job_id=5003, message_id="m-live", chat_id="oc_1", topic_id=TOPIC,
                status="running", execution_status="waiting_user", delivery_ok=True,
                timings={"execution_started": NOW - 25 * 3600}, process_alive=True,
            )

            def fake_alive(d):
                return d == run_dir(state, k_live)

            with mock.patch.object(stale, "runner_alive", side_effect=fake_alive):
                # Dry-run via CLI entrypoint: emits valid JSON and mutates nothing on disk.
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = mod.main(["--state-dir", str(state), "--json"])
                self.assertEqual(rc, 0)
                cli_out = json.loads(buf.getvalue())
                self.assertEqual(cli_out["mode"], "dry-run")
                self.assertEqual(cli_out["dirty_settled_count"], 1)
                found = stale.scan_zombie_jobs(state, now=NOW, older_than_hours=18.0)
                self.assertEqual({c["job_id"] for c in found}, {1391, 5001, 5002})
                self.assertEqual(read_job_record(p_dirty)["process_alive"], True)
                self.assertEqual(read_job_record(job_path(state, k_stranded))["status"], "running")

                # Apply: cleans all 3 safely along JOB_TRANSITIONS; preserves updated_at on dirty_settled.
                res = stale.apply_zombie_cleanup(state, found, now_iso="2026-12-13T03:00:00+00:00")
                self.assertEqual(set(res["cleaned_stranded_running"]), {k_stranded, k_cancel})
                self.assertEqual(res["cleaned_dirty_settled"], [k_dirty])

            after_dirty = read_job_record(p_dirty)
            self.assertEqual(after_dirty["status"], "cancelled")
            self.assertFalse(after_dirty["process_alive"])
            self.assertIsNone(after_dirty["command_since"])
            self.assertEqual(after_dirty["updated_at"], old_ts)

            after_stranded = read_job_record(job_path(state, k_stranded))
            self.assertEqual(after_stranded["status"], "waiting_user")
            self.assertFalse(after_stranded["process_alive"])
            self.assertIsNone(after_stranded["command_since"])

            after_cancel = read_job_record(job_path(state, k_cancel))
            self.assertEqual(after_cancel["status"], "done")
            self.assertFalse(after_cancel["process_alive"])

            after_live = read_job_record(job_path(state, k_live))
            self.assertEqual(after_live["status"], "running")
            self.assertTrue(after_live["process_alive"])


if __name__ == "__main__":
    unittest.main()
