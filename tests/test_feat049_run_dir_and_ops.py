"""FEAT-049 regressions: atomic inbox take/withdraw, dead-runner steer refusal,
late supplement convergence, web_files parallel fetch, web_ops.say deferred side effects,
and web_push_client settings CAS race guard."""
from __future__ import annotations

import base64
import errno
import gzip
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import detached, project_loop, runner_ipc, steering, web_files, web_ops, web_push_client
from covey.app.runtime import Runtime
from covey.app.steering import Steering
from covey.core import deliveries, history_storage, jobs, projects, run_dir, web_sync
from covey.core.steer import SteerRefused, SteerUncertain


class TestRunDirAtomicClaim(unittest.TestCase):
    def test_take_claims_each_message_once_under_concurrency(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "inbox"
            inbox.mkdir()
            ops = [run_dir.post(inbox, {"n": idx}) for idx in range(20)]
            seen, lock = [], threading.Lock()
            barrier = threading.Barrier(4)

            def reader():
                barrier.wait()
                for item in run_dir.take(inbox):
                    with lock:
                        seen.append(item["id"])

            threads = [threading.Thread(target=reader) for _ in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=5)
            self.assertEqual(sorted(seen), sorted(ops))
            self.assertEqual(len(seen), len(ops))

    def test_take_skips_estale_and_returns_remaining_messages(self):
        with tempfile.TemporaryDirectory() as tmp:
            inbox = Path(tmp) / "inbox"
            inbox.mkdir()
            first = run_dir.post(inbox, {"n": 1})
            second = run_dir.post(inbox, {"n": 2})
            real_replace = os.replace

            def flaky_replace(src, dst):
                if str(src).endswith(first + ".json"):
                    raise OSError(errno.ESTALE, "Stale file handle")
                return real_replace(src, dst)

            with mock.patch("covey.core.run_dir.os.replace", side_effect=flaky_replace):
                taken = list(run_dir.take(inbox))
            self.assertEqual([item["id"] for item in taken], [second])

    def test_withdraw_is_idempotent_and_prevents_take(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / run_dir.INBOX).mkdir()
            op = run_dir.post(d / run_dir.INBOX, {"kind": "steer"})
            self.assertTrue(run_dir.withdraw(d, op))
            self.assertTrue(run_dir.withdraw(d, op))
            self.assertTrue((d / run_dir.INBOX / (op + run_dir.WITHDRAWN)).exists())
            self.assertEqual(list(run_dir.take(d / run_dir.INBOX)), [])

    def test_runner_gone_false_without_identity_and_true_when_dead(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            self.assertFalse(run_dir.runner_gone(d))
            (d / run_dir.WAKE).write_text(json.dumps({"pid": 99999999, "start_ticks": "0", "boot_id": "x"}))
            self.assertTrue(run_dir.runner_gone(d))


class TestRemoteSteerAndLateDelivery(unittest.TestCase):
    def test_remote_steer_refuses_fast_when_done_exit_or_gone(self):
        for marker in ("done", "exit", "gone"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                (d / run_dir.INBOX).mkdir()
                (d / run_dir.ACKS).mkdir()
                if marker == "done":
                    run_dir.mark_done(d, "done")
                elif marker == "exit":
                    run_dir.mark_exit(d, "done")
                else:
                    (d / run_dir.RUNNER).write_text(json.dumps({"pid": 99999999, "start_ticks": "0", "boot_id": "x"}))
                ctrl = runner_ipc.RemoteControl(d, supports_steer=True)
                started = time.monotonic()
                with self.assertRaises(SteerRefused):
                    ctrl.steer("hello", "evt-1")
                self.assertLess(time.monotonic() - started, 1.0)
                self.assertEqual(list((d / run_dir.INBOX).iterdir()), [])

    def test_remote_steer_timeout_withdraws_when_runner_gone(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / run_dir.INBOX).mkdir()
            (d / run_dir.ACKS).mkdir()
            ctrl = runner_ipc.RemoteControl(d, supports_steer=True)
            calls = {"n": 0}

            def fake_gone(_dir):
                calls["n"] += 1
                return calls["n"] >= 2

            with mock.patch.object(runner_ipc, "ACK_TIMEOUT", 0.02), \
                 mock.patch.object(runner_ipc, "runner_gone", side_effect=fake_gone):
                with self.assertRaises(SteerRefused):
                    ctrl.steer("hello", "evt-2")
            withdrawn = list((d / run_dir.INBOX).glob("*" + run_dir.WITHDRAWN))
            self.assertEqual(len(withdrawn), 1)

    def test_late_ack_withdraws_when_runner_gone_without_exit_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / run_dir.INBOX).mkdir()
            (d / run_dir.ACKS).mkdir()
            (d / run_dir.RUNNER).write_text(json.dumps({"pid": 99999999, "start_ticks": "0", "boot_id": "x"}))
            op = run_dir.post(d / run_dir.INBOX, {"kind": "steer"})
            ack = deliveries._late_ack({"op": op, "run_dir": str(d)})
            self.assertIsNotNone(ack)
            self.assertTrue(ack.get("refused"))
            self.assertEqual(list(run_dir.take(d / run_dir.INBOX)), [])


class TestCoreAndSteeringPrimitives(unittest.TestCase):
    def test_unregister_sets_answer_finalized_before_registry_remove(self):
        rt = Runtime(script_path="/tmp/fake.py")
        job = SimpleNamespace(job_id=11, message_id="m-11", topic_id="t-1", chat_id="c-1",
                              answer_finalized=False, detached_run_dir=None)
        seen = {}

        def fake_unregister(j):
            seen["finalized_at_unregister"] = j.answer_finalized

        with mock.patch.object(rt.jobs, "unregister", side_effect=fake_unregister):
            rt.unregister_reply_job(job)
        self.assertTrue(seen["finalized_at_unregister"])
        self.assertTrue(job.answer_finalized)

    def test_relaunch_unstarted_treats_taking_file_as_used_inbox(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / run_dir.INBOX).mkdir()
            (d / run_dir.INBOX / ("1-deadbeef" + run_dir.TAKING)).write_text("{}")
            job = SimpleNamespace(job_id=1, message_id="m-1", runner_relaunched=False,
                                  cancel_event=threading.Event(), execution_lock=threading.Lock())
            gw = SimpleNamespace(runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None))
            app = SimpleNamespace(runtime=gw.runtime, spec=SimpleNamespace(name="codex"))
            ctx = SimpleNamespace(state_dir=d)
            with mock.patch.object(detached, "here", return_value=False), \
                 mock.patch.object(detached, "unstarted", return_value=True), \
                 mock.patch.object(detached, "_gone", return_value=detached.ENDED) as gone:
                res = detached.relaunch_unstarted(gw, app, job, ctx, d, None)
            self.assertEqual(res, detached.ENDED)
            gone.assert_called_once()

    def test_stamp_source_op_and_append_user_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            jobs.upsert_job_record(state, "m-1", job_id=1, status="running")
            jobs.stamp_source_op(state, "m-1", "op-root")
            jobs.stamp_source_op(state, "m-1", "op-s1", supplement=True)
            jobs.stamp_source_op(state, "m-1", "op-s2", supplement=True)
            jobs.stamp_source_op(state, "m-1", "op-s1", supplement=True)
            rec = jobs.find_job_record(state, "m-1")
            self.assertEqual(rec["source_op"], "op-root")
            self.assertEqual(rec["source_ops"], ["op-s1", "op-s2"])
            self.assertEqual(rec["last_source_op"], "op-s1")

            hist = state / "history.jsonl"
            arch = state / "history.jsonl.archive"
            arch.mkdir()
            with gzip.open(arch / "0001.jsonl.gz", "wt", encoding="utf-8") as gz:
                gz.write(json.dumps({"role": "user", "message_id": "old-1", "content": "old"}) + "\n")
            self.assertTrue(history_storage.append_user_once(hist, {"web-op1"}, "hello",
                                                             {"message_id": "web-op1", "source_op": "op1"}))
            self.assertFalse(history_storage.append_user_once(hist, {"web-op1"}, "hello",
                                                              {"message_id": "web-op1", "source_op": "op1"}))
            lines = [json.loads(line) for line in hist.read_text(encoding="utf-8").splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0]["source_op"], "op1")

    def test_owner_unsteered_accepts_record_dict_with_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            jobs.upsert_job_record(state, "lead-key-1", job_id=5, status="running", **{projects.OWNER_PRESENT: True})
            project_loop.owner_unsteered(state, {"key": "lead-key-1", "job_id": 5})
            rec = jobs.find_job_record(state, "lead-key-1")
            self.assertIs(rec[projects.OWNER_PRESENT], False)

    def test_steering_settle_marks_requeue_next_respects_bound_and_stops_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rt = Runtime(script_path="/tmp/fake.py")
            harness = SimpleNamespace(voice=SimpleNamespace(key=lambda *a: "k"), spec=SimpleNamespace(name="codex"), context=None)
            st = Steering(harness, runtime=rt, messenger=SimpleNamespace(), cards=SimpleNamespace(),
                          record_job_state=lambda *a, **k: None, enqueue_chat_job=lambda *a, **k: None)
            ctx = SimpleNamespace(state_dir=state, history_path=state / "h.jsonl")

            # Unbound web supplement refused -> requeue_next=True
            p1 = deliveries.delivery_path(state, "t1", "web-op1")
            r1 = {"status": "uncertain", "topic_id": "t1", "chat_id": "c1", "job_id": 7, "job_key": "k7",
                  "token": p1.stem, "mid": "web-op1", "requeue": {"text": "hi", "prompt": "hi", "topic": True}}
            deliveries.save_delivery(p1, r1)
            with mock.patch("covey.app.steering.reconcile", return_value=deliveries.update_delivery(p1, status="refused")):
                out1 = st._settle(ctx, p1, r1)
            self.assertTrue(out1.get("requeue_next"))

            # Bound web supplement refused -> NO requeue_next
            p2 = deliveries.delivery_path(state, "t1", "web-op2")
            r2 = {**r1, "token": p2.stem, "mid": "web-op2",
                  "requeue": {"text": "hi", "prompt": "hi", "topic": True, "bound": True}}
            deliveries.save_delivery(p2, r2)
            with mock.patch("covey.app.steering.reconcile", return_value=deliveries.update_delivery(p2, status="refused")):
                out2 = st._settle(ctx, p2, r2)
            self.assertFalse(out2.get("requeue_next"))

            # In-flight stop (stops_sent) -> NO requeue_next
            rt.stops_sent.add("8")
            p3 = deliveries.delivery_path(state, "t1", "web-op3")
            r3 = {**r1, "job_id": 8, "job_key": "k8", "token": p3.stem, "mid": "web-op3"}
            deliveries.save_delivery(p3, r3)
            with mock.patch("covey.app.steering.reconcile", return_value=deliveries.update_delivery(p3, status="refused")):
                out3 = st._settle(ctx, p3, r3)
            self.assertFalse(out3.get("requeue_next"))

            # told_to_stop ignores interrupted jobs
            j_int = SimpleNamespace(cancel_event=threading.Event(), interrupted=True)
            j_int.cancel_event.set()
            self.assertFalse(steering.told_to_stop(j_int))
            j_user = SimpleNamespace(cancel_event=threading.Event(), interrupted=False)
            j_user.cancel_event.set()
            self.assertTrue(steering.told_to_stop(j_user))


class TestWebFilesOpsAndPushClient(unittest.TestCase):
    def test_web_files_fetch_parallel_rejects_negative_size_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            media = Path(tmp) / "media"
            media.mkdir()
            existing = media / "web-aaaaaaaaaaaaaaaa-keep.txt"
            existing.write_bytes(b"old")
            files = [
                {"id": "a" * 16, "name": "keep.txt", "mime": "text/plain"},
                {"id": "b" * 16, "name": "new.txt", "mime": "text/plain"},
                {"id": "c" * 16, "name": "bad.txt", "mime": "text/plain"},
            ]

            def request(_method, path):
                if path.endswith("a" * 16):
                    return {"done": True, "size": 2, "parts": 1, "name": "keep.txt", "mime": "text/plain"}
                if path.endswith("b" * 16):
                    return {"done": True, "size": 2, "parts": 1, "name": "new.txt", "mime": "text/plain"}
                if path.endswith("c" * 16):
                    return {"done": True, "size": 2, "parts": 1, "name": "bad.txt", "mime": "text/plain"}
                if "id=" + "c" * 16 in path:
                    raise ValueError("corrupt")
                return {"data": base64.b64encode(b"ok").decode()}

            with self.assertRaises(ValueError):
                web_files.fetch(request, media, files)
            # Newly created file rolled back; pre-existing file kept
            self.assertTrue(existing.exists())
            self.assertFalse((media / "web-bbbbbbbbbbbbbbbb-new.txt").exists())

            # Negative size refused
            with self.assertRaises(ValueError):
                web_files.fetch(lambda _m, _p: {"done": True, "size": -1, "parts": 1}, media,
                                [{"id": "d" * 16, "name": "neg.txt", "mime": "text/plain"}])

    def test_web_ops_say_defers_reopen_and_handles_stale_bound_turn(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rt = Runtime(script_path="/tmp/fake.py")
            rt.state_dir = state
            rt.owner_open_id = "ou_owner"
            rt.access = SimpleNamespace(owner_chat=lambda: "oc_owner", is_owner=lambda _u: True)
            env = SimpleNamespace(runtime=rt, state_dir=state, topics=SimpleNamespace(apps={}, target=lambda *a: None))

            enqueued = []
            watched = []
            live_jobs = []
            where = SimpleNamespace(topic_id="t-lead", state_dir=state, history_path=state / "h.jsonl")

            class FakeSteering:
                def steer_stage(self, j):
                    return getattr(j, "stage", "running")

                def deliver_steer(self, *a, **k):
                    raise SteerUncertain("uncertain")

                def watch_steer(self, w, p):
                    watched.append(p)

            app = SimpleNamespace(
                harness=SimpleNamespace(context=where),
                steering=FakeSteering(),
                submission=SimpleNamespace(
                    event_context=lambda *a, **k: where,
                    enqueue_chat_job=lambda *a, **k: enqueued.append(a) or SimpleNamespace(job_id=99),
                ),
            )
            rt.jobs = SimpleNamespace(topic_jobs=lambda *a: list(live_jobs))

            ops = web_ops.Ops(env, fetch=lambda *a: (_ for _ in ()).throw(ValueError("boom")))
            lead = {"id": "p1", "state": projects.DONE, "chat_id": "oc_owner"}

            with mock.patch.object(projects, "lead_record", return_value=lead), \
                 mock.patch.object(projects, "update") as proj_upd, \
                 mock.patch.object(project_loop, "heard") as proj_heard, \
                 mock.patch.object(ops, "lead_app", return_value=app):
                # 1. Attachment fetch failure must NOT reopen DONE project or call heard()
                with self.assertRaises(ValueError):
                    ops.say(state, "oc_owner", {"op_id": "op1", "topic_key": "t-lead"},
                            {"text": "hi", "files": [{"id": "a" * 16, "name": "a.png", "mime": "image/png"}]})
                proj_upd.assert_not_called()
                proj_heard.assert_not_called()

                # 2. Bound turn ended during say -> opens new turn instead of merging into another live turn
                live_jobs.append(SimpleNamespace(job_id=50, message_id="m-50", stage="running"))
                msg = ops.say(state, "oc_owner", {"op_id": "op2", "topic_key": "t-lead"},
                              {"text": "follow", "target_job_id": 49})
                self.assertIn("上一轮已结束", msg)
                self.assertEqual(len(enqueued), 1)
                proj_upd.assert_called_once()
                proj_heard.assert_called_once()

                # 3. SteerUncertain on bound non-wake turn -> calls watch_steer and returns bound hint
                msg2 = ops.say(state, "oc_owner", {"op_id": "op3", "topic_key": "t-lead"},
                               {"text": "more", "target_job_id": 50})
                self.assertIn("请到任务里看一眼", msg2)
                self.assertEqual(len(watched), 1)

    def test_web_push_client_settings_cas_blocks_stale_overwrite(self):
        client = web_push_client.Client()
        cfg1 = web_sync.Config(base_url="http://127.0.0.1:1", key="tok1", push_seconds=1.0, poll_seconds=1.0)
        cfg2 = web_sync.Config(base_url="http://127.0.0.1:2", key="tok2", push_seconds=1.0, poll_seconds=1.0)
        client.config, client.loaded, client.stamp = cfg1, 0.0, (1, 1)

        entered = threading.Event()
        release = threading.Event()

        def slow_load():
            entered.set()
            release.wait(timeout=5)
            return cfg1

        results = {}

        def worker_a():
            with mock.patch.object(web_push_client, "config_stamp", return_value=(2, 2)), \
                 mock.patch.object(web_sync, "load_config", side_effect=slow_load):
                results["a"] = client.settings()

        t = threading.Thread(target=worker_a)
        t.start()
        self.assertTrue(entered.wait(timeout=5))
        # Simulate concurrent auth refusal + fresh config installed
        with client._config_lock:
            client.config, client.loaded, client.stamp = cfg2, time.monotonic(), (3, 3)
            client._refusals += 1
        release.set()
        t.join(timeout=5)
        self.assertIs(client.config, cfg2)
        self.assertIs(results["a"], cfg2)
        self.assertFalse(hasattr(client, "post_lock"))


if __name__ == "__main__":
    unittest.main()
