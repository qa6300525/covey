"""W50 B1 regression tests:
1. core/progress.py: running commands no longer hold a permanent maybe_stuck exemption (silent >= threshold => stuck,
   active output => not stuck, never auto-killed by unstick.py).
2. core/status_line.py: trace_progress() skips BRIDGE_NOTE so Bridge restarts never reset quiet/progress timing.
3. app/turns/turn_delivery.py: awaiting_form delivery errors and cancel_requested races always settle out of RUNNING
   along JOB_TRANSITIONS and clear stale process_alive/command_since.
4. app/turns/stuck_check.py + app/web/web_ops.py + core/web_sync.py: read-only diagnostic endpoint ``stuck_look`` for B7.
"""
from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job

from covey.app.butler import unstick
from covey.app.turns import stuck_check
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.web.web_ops import DONE, FAILED, Ops
from covey.core import progress, web_sync
from covey.core.jobs import find_job_record, record_bridge_job_state, upsert_job_record
from covey.core.longtask import TaskMonitor
from covey.core.status_line import Facts, trace_progress
from covey.core.trace import BRIDGE_NOTE, ToolTrace

NOW = 1_800_000_000.0


def _running_record(**fields):
    return {
        "status": "running",
        "phase": "跑检查",
        "timings": {"backend_requested": NOW - 3000},
        "last_activity_at": NOW - 2400,
        "last_activity": "在跑命令：截取视图",
        **fields,
    }


class CommandStuckTest(unittest.TestCase):
    def test_silent_running_command_past_threshold_is_maybe_stuck_without_auto_kill(self):
        record = _running_record(command_since=NOW - 2400, last_activity_at=NOW - 2400)
        found = progress.progress(record, now=NOW, stuck_after=1800)
        self.assertTrue(found["maybe_stuck"])
        self.assertEqual(found["command"], {"since": int(NOW - 2400), "seconds": 2400, "long": True})
        self.assertEqual(progress.board_words(found, NOW), ["可能卡住了"])
        # Auto-unstick still sees ``command`` and NEVER auto-kills a running command.
        facts = Facts(
            elapsed=2400, quiet=2400, alive=True, finished=False, phase="跑检查",
            last_event="现在：跑检查", checked="12-13 05:00:00", question="", waiting=False,
            native_question_active=False, activity=None, traced=False, wall=NOW, stirred=True,
            retry=None, epoch=NOW, long_mode=True, frame=1, progress=found, stuck_after=1800,
        )
        self.assertIsNone(unstick.quiet_for(facts, NOW))
        # A long-running command that STILL has recent output/activity (< threshold) is NOT maybe_stuck (no false positive).
        active = progress.progress(_running_record(command_since=NOW - 2400, last_activity_at=NOW - 120),
                                   now=NOW, stuck_after=1800)
        self.assertFalse(active["maybe_stuck"])
        self.assertEqual(active["command"], {"since": int(NOW - 2400), "seconds": 2400, "long": True})
        self.assertEqual(progress.board_words(active, NOW), ["在等一条命令跑完"])

    def test_running_command_trace_only_silent_vs_active_progress_note(self):
        trace = ToolTrace()
        trace.accept("tool", {
            "id": "cmd-1", "name": "bash", "status": "running",
            "detail": "跑评测 · python3 eval.py", "started_at": NOW - 2400,
        })
        silent = progress.progress({"status": "running"}, trace=trace, now=NOW, stuck_after=1800)
        self.assertTrue(silent["maybe_stuck"])
        self.assertEqual(silent["command"]["seconds"], 2400)
        # Once a real progress note arrives while the command runs, it is no longer silent/stuck.
        trace.accept("progress_note", {
            "id": "note-1", "title": "进展说明", "text": "已完成 80/100 题", "received_at": NOW - 120,
        })
        active = progress.progress({"status": "running"}, trace=trace, now=NOW, stuck_after=1800)
        self.assertFalse(active["maybe_stuck"])

    def test_monitor_marks_silent_command_stuck_and_clears_on_output(self):
        wall = [NOW]
        updates, told, records = [], [], []
        with tempfile.TemporaryDirectory() as tmp:
            job = make_job(key="cmd-silent", job_id=101, checkpoint_path=str(Path(tmp) / "cp.json"))
            job.tool_trace = ToolTrace()
            job.trace_lock = threading.Lock()
            job.backend_process = SimpleNamespace(poll=lambda: None)
            job.timings["backend_requested"] = NOW
            job.tool_trace.accept("tool", {
                "id": "cmd-1", "name": "bash", "status": "running",
                "detail": "截取视图 · node shot.mjs", "started_at": NOW,
            })
            monitor = TaskMonitor(
                job, Path(job.checkpoint_path),
                update=updates.append, persist=lambda **kw: records.append(kw),
                notify=lambda *_a, **_kw: None, log=lambda *_a: None, end_stream=lambda: None,
                clock=lambda: wall[0], wall=lambda: wall[0], stuck=told.append,
            )
            wall[0] = NOW + 2400
            monitor.last_ui = float("-inf")
            monitor.tick()
            self.assertEqual(told, [True])
            self.assertIn("可能卡住", updates[-1])
            self.assertIn("点“看看”查一下", updates[-1])
            self.assertIn("在等一条命令跑完", updates[-1])
            # New streamed output clears maybe_stuck without false positives.
            wall[0] = NOW + 2460
            monitor.output()
            monitor.last_ui = float("-inf")
            monitor.tick()
            self.assertEqual(told, [True, False])
            self.assertNotIn("可能卡住了", updates[-1])


class BridgeNoteQuietTimerTest(unittest.TestCase):
    def test_trace_progress_skips_bridge_note_on_restart(self):
        trace = ToolTrace()
        trace.accept("tool", {
            "id": "cmd-1", "name": "bash", "status": "running",
            "detail": "多视口测量 · node playtest.mjs", "started_at": NOW,
        })
        trace.note("bridge-restart-1", "机器人 20:34 重启过，任务未中断。", title=BRIDGE_NOTE, received_at=NOW + 2100)
        _current, stamp, _phrase = trace_progress(trace, NOW + 2400)
        self.assertEqual(stamp, NOW)

    def test_trace_progress_skips_bridge_note_in_subtask(self):
        trace = ToolTrace()
        trace.accept("agent_state", {"id": "a1", "name": "子任务A", "status": "running", "started_at": NOW})
        trace.accept("tool", {
            "id": "s1", "name": "read", "status": "done", "detail": "/repo/a.py",
            "child_id": "a1", "started_at": NOW + 10, "ended_at": NOW + 20,
        })
        trace.accept("progress_note", {
            "id": "bridge-restart-2", "title": BRIDGE_NOTE, "text": "机器人重启过",
            "child_id": "a1", "received_at": NOW + 2000,
        })
        _current, stamp, _phrase = trace_progress(trace, NOW + 2400)
        self.assertEqual(stamp, NOW + 20)

    def test_monitor_does_not_reset_quiet_timer_after_bridge_restart(self):
        wall = [NOW]
        records, told = [], []
        with tempfile.TemporaryDirectory() as tmp:
            job = make_job(key="restart-quiet", job_id=102, checkpoint_path=str(Path(tmp) / "cp.json"))
            job.tool_trace = ToolTrace()
            job.trace_lock = threading.Lock()
            job.backend_process = SimpleNamespace(poll=lambda: None)
            job.timings["backend_requested"] = NOW
            job.tool_trace.accept("tool", {
                "id": "cmd-1", "name": "bash", "status": "running",
                "detail": "300格自测 · node test.mjs", "started_at": NOW,
            })
            # Simulate Bridge restart writing BRIDGE_NOTE 35 min after command started.
            job.tool_trace.note("bridge-restart-3", "机器人 20:34 重启过，任务未中断。",
                                title=BRIDGE_NOTE, received_at=NOW + 2100)
            monitor = TaskMonitor(
                job, Path(job.checkpoint_path),
                update=lambda _t: None, persist=lambda **kw: records.append(kw),
                notify=lambda *_a, **_kw: None, log=lambda *_a: None, end_stream=lambda: None,
                clock=lambda: wall[0], wall=lambda: wall[0], stuck=told.append,
            )
            wall[0] = NOW + 2400
            monitor.tick()
            self.assertEqual(records[-1]["last_activity_at"], int(NOW))
            self.assertEqual(records[-1]["last_progress_age_seconds"], 2400)
            self.assertEqual(told, [True])


class WaitingUserStateMachineTest(unittest.TestCase):
    def _make_delivery(self, tmp, *, initial_status="running", deliver_ok=True,
                       cancel_requested=False, question_omitted=False):
        state = Path(tmp)
        topic_id = "t" * 32
        (state / "topics" / topic_id).mkdir(parents=True, exist_ok=True)
        cp_path = state / "checkpoints" / "job-w1.json"
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        cp_path.write_text('{"requires_user": true, "question": "请确认方案？"}', encoding="utf-8")

        job = make_job(
            key="job-w1", job_id=201, topic_id=topic_id, chat_id="oc_owner",
            checkpoint_path=str(cp_path), history_path=str(state / "topics" / topic_id / "history.jsonl"),
        )
        job.checkpoint_question_deferred = True
        job.checkpoint_question_error = ""
        job.paused_question_delivery = None
        job.progress = None
        if cancel_requested:
            job.cancel_requested_at = "2026-12-13T05:00:00Z"
            job.cancel_event.set()

        ctx = SimpleNamespace(
            state_dir=state, topic_id=topic_id, reply_to_message_id="om_root",
            workdir=state, history_path=Path(job.history_path), session_path=state / "session.json",
            profile=SimpleNamespace(name="default"), device="", remote_workdir="", options={},
        )

        # Seed existing running/cancel_requested record with stale process_alive=True and command_since
        upsert_job_record(
            state, job.message_id, job_id=job.job_id, message_id=job.message_id,
            topic_id=topic_id, chat_id="oc_owner", backend="agy", status=initial_status,
            process_alive=True, command_since=NOW - 100,
        )

        def record_job_state(c, j, status, status_message="", **fields):
            # Mirror worker.keep_stop behavior
            if status == "running" and j.cancel_requested_at and j.cancel_event.is_set():
                status = "cancel_requested"
            record_bridge_job_state(
                state_dir=c.state_dir, backend="agy", job=j,
                status=status, status_message=status_message, **fields,
            )

        turn = SimpleNamespace(
            status="waiting_user",
            status_message="等待你在本话题回答",
            allow_resume=True,
            final_text="方案已产出。\n\n请确认方案？",
            verified_delivery=SimpleNamespace(text="方案已产出。\n\n请确认方案？", fingerprint="fp1"),
            verified_outcome=SimpleNamespace(status="completed"),
            outcome=SimpleNamespace(status="completed", error_code="", policy_event=None),
            failure_detail="", failure_said="",
        )
        questions = SimpleNamespace(
            deliver_checkpoint_questions=mock.Mock(return_value=deliver_ok),
        )
        cards = SimpleNamespace(
            render_stream_final=lambda *_a, **_kw: {},
            exceeds_stream_card_limit=lambda *_a, **_kw: False,
            body_cut=lambda *_a, **_kw: False,
        )
        runtime = SimpleNamespace(
            log=mock.Mock(),
            access=SimpleNamespace(feishu_deliverable=lambda _c: True),
        )
        artifacts = SimpleNamespace(send_result_file=lambda *_a, **_kw: False)
        steering = SimpleNamespace(list_supplements=lambda *_a, **_kw: [])
        delivery = TurnDelivery(
            job, ctx, turn, prefix="agy", cards=cards, runtime=runtime,
            artifacts=artifacts, questions=questions, steering=steering,
            record_job_state=record_job_state, send_text=lambda *_a, **_kw: True,
        )
        return state, job, ctx, turn, delivery

    def test_awaiting_form_record_attempt_exception_still_settles_to_waiting_user(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, job, _ctx, _turn, delivery = self._make_delivery(tmp, deliver_ok=True)
            with mock.patch("covey.app.turns.turn_delivery.record_attempt", side_effect=OSError("disk full")):
                delivery.deliver_questions(True, False, "waiting_user", {}, "方案已产出。", False, True, False)
            rec = find_job_record(state, job.message_id)
            self.assertEqual(rec["status"], "waiting_user")
            self.assertTrue(rec["question_delivery_ok"])
            self.assertIs(rec["process_alive"], False)
            self.assertIsNone(rec["command_since"])

    def test_awaiting_form_restore_original_exception_still_settles_to_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, job, _ctx, _turn, delivery = self._make_delivery(tmp, deliver_ok=False)
            with mock.patch("covey.app.turns.turn_delivery.record_attempt"), \
                 mock.patch("covey.app.turns.turn_delivery.saved_send.restore_original", side_effect=RuntimeError("boom")):
                delivery.deliver_questions(True, False, "waiting_user", {}, "方案已产出。", True, True, False)
            rec = find_job_record(state, job.message_id)
            self.assertEqual(rec["status"], "failed")
            self.assertFalse(rec["question_delivery_ok"])
            self.assertIs(rec["process_alive"], False)
            self.assertIsNone(rec["command_since"])

    def test_cancel_requested_before_waiting_user_settles_legally_to_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, job, _ctx, _turn, delivery = self._make_delivery(
                tmp, initial_status="cancel_requested", deliver_ok=True, cancel_requested=True,
            )
            delivery.texts = lambda _s: ("方案已产出。", "方案已产出。", False)
            delivery.send = lambda *_a, **_kw: (True, False)
            delivery.finish_card = lambda *_a, **_kw: None
            with mock.patch("covey.app.turns.turn_delivery.record_attempt"), \
                 mock.patch("covey.app.turns.turn_delivery.append_history"), \
                 mock.patch("covey.app.turns.turn_delivery.butler_reply.answers_in_place", return_value=False), \
                 mock.patch("covey.app.turns.turn_delivery.butler_reply.handed_quietly", return_value=False), \
                 mock.patch("covey.app.turns.turn_delivery.revisits.silent", return_value=False), \
                 mock.patch("covey.app.turns.turn_delivery.bg_commands.silent", return_value=False), \
                 mock.patch("covey.app.turns.turn_delivery.project_loop.silent", return_value=False), \
                 mock.patch("covey.app.turns.turn_delivery.project_loop.should_report_out", return_value=False):
                delivery.deliver(None)
            rec = find_job_record(state, job.message_id)
            self.assertEqual(rec["status"], "done")
            self.assertIs(rec["process_alive"], False)
            self.assertIsNone(rec["command_since"])
            delivery.questions.deliver_checkpoint_questions.assert_not_called()

    def test_waiting_user_settlement_clears_process_alive_and_command_since(self):
        with tempfile.TemporaryDirectory() as tmp:
            state, job, _ctx, _turn, delivery = self._make_delivery(tmp, deliver_ok=True)
            with mock.patch("covey.app.turns.turn_delivery.record_attempt"):
                delivery.deliver_questions(True, False, "waiting_user", {}, "方案已产出。", False, True, False)
            rec = find_job_record(state, job.message_id)
            self.assertEqual(rec["status"], "waiting_user")
            self.assertIs(rec["process_alive"], False)
            self.assertIsNone(rec["command_since"])


class WebStuckDiagnosticsTest(unittest.TestCase):
    def test_stuck_look_registered_in_web_sync_kinds(self):
        self.assertIn("stuck_look", web_sync.KINDS)
        self.assertIn("stuck_look", web_sync.OUTSIDE_TOPIC_OPS)

    def test_running_diagnostics_reports_stuck_silent_command_and_over_24h_readonly(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # 1) Active command with recent output: NOT maybe_stuck
            upsert_job_record(
                state, "j-active", job_id=1, topic_id="a" * 32, chat_id="oc_1", backend="agy",
                status="running", phase="跑构建", command_since=NOW - 2400, last_activity_at=NOW - 60,
                last_activity="在跑命令", timings={"backend_requested": NOW - 2400},
            )
            # 2) Silent command > 30m: maybe_stuck + command_silent
            upsert_job_record(
                state, "j-cmd-stuck", job_id=2, topic_id="b" * 32, chat_id="oc_1", backend="agy",
                status="running", phase="截屏测量", command_since=NOW - 3600, last_activity_at=NOW - 3600,
                last_activity="在跑命令：截屏", timings={"backend_requested": NOW - 3600},
            )
            # 3) Running > 24h without command: maybe_stuck + over_24h
            upsert_job_record(
                state, "j-old", job_id=3, topic_id="c" * 32, chat_id="oc_1", backend="agy",
                status="running", phase="长跑任务", last_activity_at=NOW - 90000,
                last_activity="在思考", timings={"backend_requested": NOW - 90000},
            )
            # 4) waiting_user: excluded from running diagnostics
            upsert_job_record(
                state, "j-wait", job_id=4, topic_id="d" * 32, chat_id="oc_1", backend="agy",
                status="waiting_user", phase="等主人定", last_activity_at=NOW - 90000,
            )
            diag = stuck_check.running_diagnostics(state, chat_id="oc_1", now=NOW, stuck_after=1800, check_runner=False)
            self.assertEqual(diag["mode"], "overview")
            self.assertEqual(diag["running_count"], 3)
            self.assertEqual(diag["maybe_stuck_count"], 2)
            self.assertEqual(diag["command_silent_count"], 1)
            self.assertEqual(diag["over_24h_count"], 1)
            self.assertEqual([item["job_id"] for item in diag["items"]], [3, 2, 1])
            self.assertTrue(diag["items"][1]["maybe_stuck"])
            self.assertIn("command", diag["items"][1])
            self.assertFalse(diag["items"][2]["maybe_stuck"])

    def test_web_ops_stuck_look_overview_and_topic_mode_and_owner_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic = "e" * 32
            tdir = state / "topics" / topic
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "topic.json").write_text('{"chat_id": "oc_owner"}', encoding="utf-8")
            upsert_job_record(
                state, "j-run", job_id=77, topic_id=topic, chat_id="oc_owner", backend="agy",
                status="running", phase="跑测试", command_since=NOW - 2400, last_activity_at=NOW - 2400,
                last_activity="在跑测试", timings={"backend_requested": NOW - 2400},
            )
            owner_ok = [True]
            runtime = SimpleNamespace(
                log=mock.Mock(),
                access=SimpleNamespace(
                    owner_space=lambda: "oc_owner",
                    owner_id=lambda: "ou_owner",
                    is_owner=lambda _oid: owner_ok[0],
                    channel_enabled=lambda _ch: True,
                ),
            )
            env = SimpleNamespace(state_dir=state, runtime=runtime, topics=SimpleNamespace(apps={}))
            ops = Ops(env)

            # Overview mode (no topic_key)
            st, msg = ops.run({"op_id": "op-overview", "seq": 1, "kind": "stuck_look", "payload": {}})
            self.assertEqual(st, DONE)
            self.assertIn("运行中 1 个", msg)
            data = ops.pop_op_data("op-overview")
            self.assertEqual(data["mode"], "overview")
            self.assertEqual(data["running_count"], 1)

            # Topic mode (with topic_key)
            fake_found = {
                "progress": progress.progress(find_job_record(state, "j-run"), now=NOW, stuck_after=1800),
                "runner": True, "detached": True,
                "processes": [{"name": "node", "state": "S", "depth": 2, "busy": False}],
                "log_quiet": 120.5, "log": [], "steps": [{"at": int(NOW - 2400), "did": "在跑测试"}],
            }
            with mock.patch("covey.app.turns.stuck_check.facts", return_value=fake_found):
                st2, msg2 = ops.run({"op_id": "op-topic", "seq": 2, "kind": "stuck_look", "topic_key": topic, "payload": {}})
            self.assertEqual(st2, DONE)
            self.assertIn("在等命令 node 返回", msg2)
            data2 = ops.pop_op_data("op-topic")
            self.assertEqual(data2["mode"], "topic")
            self.assertEqual(data2["job_id"], 77)
            self.assertTrue(data2["progress"]["maybe_stuck"])
            self.assertEqual(data2["processes"], [{"name": "node", "state": "S", "depth": 2, "busy": False}])

            # Non-owner rejected
            owner_ok[0] = False
            st3, msg3 = ops.run({"op_id": "op-denied", "seq": 3, "kind": "stuck_look", "payload": {}})
            self.assertEqual(st3, FAILED)
            self.assertIn("只有机器人的使用者", msg3)


if __name__ == "__main__":
    unittest.main()
