"""FEAT-044 tests: work_step_count, cardless turn trace finalize, historical trace close, live_activity & web_collect."""
from __future__ import annotations

import sys
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from covey.app import task_details, web_collect, web_turns, worker
from covey.app.app import BridgeApp
from covey.core import progress as turn_progress
from covey.core.jobs import find_job_record, job_key, upsert_job_record
from covey.core.trace import BRIDGE_NOTE, SYSTEM_NOTE_TITLES, ToolTrace, is_system_note
from covey.core.trace_store import load_trace, save_trace, trace_path


class WorkStepCountAndProgressTest(unittest.TestCase):
    def test_work_step_count_excludes_bridge_and_device_system_notes(self):
        trace = ToolTrace()
        trace.note("bridge-restart-1", "重启恢复", title=BRIDGE_NOTE, received_at=1000.0)
        trace.note("dev-1", "连接已建立", title="设备连接", received_at=1001.0)
        trace.note("dev-2", "设备在线", title="设备", received_at=1002.0)
        self.assertEqual(trace.total, 3)
        self.assertEqual(trace.work_step_count(), 0)
        for step in trace.steps.values():
            self.assertTrue(is_system_note(step))

        trace.apply_normalized({"id": "s1", "name": "read", "detail": "a.py", "status": "done", "started_at": 1005.0, "ended_at": 1006.0})
        trace.note("n1", "进展说明正文", title="进展说明", received_at=1007.0)
        self.assertEqual(trace.total, 5)
        self.assertEqual(trace.work_step_count(), 2)
        self.assertFalse(is_system_note(trace.steps["n1"]))

    def test_progress_newest_skips_system_note_titles_and_keeps_command_stuck_rule(self):
        now = 2_000_000.0
        trace = ToolTrace()
        trace.apply_normalized({"id": "cmd1", "name": "bash", "detail": "pytest", "status": "running", "started_at": now - 2400})
        trace.note("dev-link", "设备已重连", title="设备连接", received_at=now - 5)
        self.assertIn("设备连接", SYSTEM_NOTE_TITLES)

        stamp, words = turn_progress.newest_activity(trace.snapshot(), now=now)
        self.assertEqual(stamp, now - 2400)
        self.assertIn("跑", words)

        rec = {
            "status": "running",
            "process_alive": True,
            "timings": {"started": now - 2500},
            "last_activity_at": now - 2400,
        }
        prog = turn_progress.progress(rec, trace=trace.snapshot(), now=now, stuck_after=1800)
        self.assertEqual(prog["last_activity_at"], int(now - 2400))
        self.assertTrue(prog["maybe_stuck"])
        self.assertIn("command", prog)
        self.assertEqual(prog["command"]["since"], int(now - 2400))

        # When trace is None, command_since on record is preserved.
        rec_no_trace = {
            "status": "running",
            "process_alive": True,
            "command_since": now - 900,
            "last_activity_at": now - 10,
            "timings": {"started": now - 1000},
        }
        prog_no_trace = turn_progress.progress(rec_no_trace, trace=None, now=now, stuck_after=1800)
        self.assertIn("command", prog_no_trace)
        self.assertEqual(prog_no_trace["command"]["since"], int(now - 900))
        self.assertFalse(prog_no_trace["maybe_stuck"])


class FinalizeTurnTraceTest(unittest.TestCase):
    def _make_job(self, msg_id: str, job_id: int, trace: ToolTrace):
        closed = []

        class _Updates:
            def close(self):
                closed.append(True)
                return True

        job = types.SimpleNamespace(
            message_id=msg_id,
            job_id=job_id,
            chat_id="oc_test",
            topic_id="t_test",
            tool_trace=trace,
            trace_lock=threading.RLock(),
            trace_disk_lock=threading.Lock(),
            trace_disk_seq=1,
            trace_disk_written_seq=0,
            trace_disk_saved_at=0.0,
            trace_step_count=None,
            trace_card_updates=_Updates(),
            card_updates=None,
        )
        return job, closed

    def test_finalize_turn_trace_closes_cardless_running_step_and_uses_work_step_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = types.SimpleNamespace(state_dir=state)
            trace = ToolTrace()
            trace.note("bridge-restart-1", "重启", title=BRIDGE_NOTE, received_at=1000.0)
            trace.apply_normalized({"id": "s1", "name": "bash", "detail": "echo hi", "status": "running", "started_at": 1001.0})
            upsert_job_record(state, "om_cardless", job_id=101, message_id="om_cardless", status="running")
            job, closed = self._make_job("om_cardless", 101, trace)

            snap = worker.finalize_turn_trace(ctx, job, stopped=True, close_updates=True)
            self.assertIsNotNone(snap)
            self.assertIsNotNone(snap["ended_at"])
            self.assertTrue(snap["stopped"])
            self.assertNotEqual(snap["steps"]["s1"]["status"], "running")
            self.assertEqual(closed, [True])

            on_disk = load_trace(state, {"key": job_key("om_cardless", 101), "message_id": "om_cardless", "job_id": 101})
            self.assertIsNotNone(on_disk["ended_at"])
            self.assertNotEqual(on_disk["steps"]["s1"]["status"], "running")
            rec = find_job_record(state, "om_cardless")
            self.assertEqual(rec.get("tool_step_count"), 1)

    def test_app_process_reply_job_exception_finalizes_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = types.SimpleNamespace(state_dir=state)
            trace = ToolTrace()
            trace.apply_normalized({"id": "s1", "name": "read", "detail": "x.py", "status": "running", "started_at": 1000.0})
            upsert_job_record(state, "om_err", job_id=202, message_id="om_err", status="running")
            job, closed = self._make_job("om_err", 202, trace)

            app = BridgeApp.__new__(BridgeApp)
            app.harness = types.SimpleNamespace(voice=types.SimpleNamespace(key=lambda tag, mid: f"{tag}:{mid}"))
            app.runtime = types.SimpleNamespace(log=lambda *_: None, unregister_reply_job=lambda *_: None)
            app.messenger = types.SimpleNamespace(reply=lambda *_, **__: True)
            app.cards = object()
            app.sessions = object()
            app.runs = object()
            app.artifacts = object()
            app.questions = object()
            app.steering = types.SimpleNamespace(settle_held_at_end=lambda *_: None)
            recorded = []
            app.record_job_state = lambda target, j, status, msg="": recorded.append((status, msg))

            with mock.patch("covey.app.app.process_bridge_reply_job", side_effect=RuntimeError("boom")), \
                 mock.patch("covey.app.app.context_for_job", return_value=ctx):
                app.process_reply_job(job, ctx)

            self.assertEqual(recorded[0][0], "failed")
            self.assertTrue(len(closed) >= 1)
            on_disk = load_trace(state, {"key": job_key("om_err", 202), "message_id": "om_err", "job_id": 202})
            self.assertIsNotNone(on_disk["ended_at"])
            self.assertNotEqual(on_disk["steps"]["s1"]["status"], "running")

    def test_task_details_finalize_trace_writes_work_step_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = types.SimpleNamespace(state_dir=state)
            trace = ToolTrace()
            trace.note("bridge-restart-1", "重启", title=BRIDGE_NOTE, received_at=1000.0)
            trace.apply_normalized({"id": "s1", "name": "read", "detail": "a.py", "status": "done", "started_at": 1001.0, "ended_at": 1002.0})
            upsert_job_record(state, "om_td", job_id=303, message_id="om_td", status="running")
            job, _ = self._make_job("om_td", 303, trace)
            cards = types.SimpleNamespace(
                _end_trace=lambda c, j, stopped: j.tool_trace.finish(stopped),
                runtime=types.SimpleNamespace(log=lambda *_: None),
            )
            td = task_details.TaskDetails(cards)
            td.queue_trace = lambda c, j, urgent=False: True
            td.trace_updates = lambda j: types.SimpleNamespace(close=lambda: True)
            td.finalize_trace(ctx, job, stopped=False)
            rec = find_job_record(state, "om_td")
            self.assertEqual(rec.get("tool_step_count"), 1)


class WebTurnsAndCollectFirstOutputTest(unittest.TestCase):
    def test_ended_trace_with_open_running_step_closes_in_memory_without_touching_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            trace = ToolTrace()
            trace.apply_normalized({"id": "s1", "name": "bash", "detail": "sleep 5", "status": "running", "started_at": 1000.0})
            rec = {
                "key": job_key("om_hist", 401),
                "message_id": "om_hist",
                "job_id": 401,
                "status": "done",
                "updated_at": "2026-12-26T10:00:00Z",
                "timings": {"started": 1000.0, "execution_finished": 1020.0},
            }
            save_trace(state, job_key("om_hist", 401), trace.snapshot())
            raw_before = trace_path(state, job_key("om_hist", 401)).read_bytes()

            extra = web_turns.extras(state, rec, running=False, now=1030.0)
            self.assertEqual(len(extra["steps"]), 1)
            self.assertEqual(extra["steps"][0]["status"], "done")
            closed_snap = web_turns._closed_snapshot(trace.snapshot(), rec)
            self.assertIsNotNone(closed_snap["ended_at"])
            self.assertEqual(closed_snap["steps"]["s1"]["status"], "unconfirmed")
            self.assertEqual(trace_path(state, job_key("om_hist", 401)).read_bytes(), raw_before)

            figs = web_turns.ended_figures(state, rec)
            self.assertIn("seconds", figs)

    def test_live_activity_signals_and_system_note_exclusion(self):
        now = 2_000_000.0
        sys_only = ToolTrace()
        sys_only.note("bridge-restart-1", "重启", title=BRIDGE_NOTE, received_at=now - 5)
        sys_only.note("dev-1", "设备重连", title="设备连接", received_at=now - 2)
        rec_no_output = {"status": "running", "timings": {"started": now - 60}, "tool_step_count": 0}
        act_empty = web_turns.live_activity(rec_no_output, sys_only.snapshot(), now=now)
        self.assertNotIn("first_output", act_empty)
        self.assertNotIn("has_steps", act_empty)

        rec_with_output = {
            "status": "running",
            "timings": {"started": now - 60, "first_output": now - 45.2},
            "last_activity_at": now - 10,
            "tool_step_count": 3,
        }
        act = web_turns.live_activity(rec_with_output, {}, now=now)
        self.assertEqual(act["first_output"], int(now - 45.2))
        self.assertTrue(act["has_steps"])
        self.assertEqual(act["last_activity_at"], int(now - 10))

        with tempfile.TemporaryDirectory() as tmp:
            extra = web_turns.extras(Path(tmp), rec_with_output, running=True, now=now, snapshot={})
            self.assertEqual(extra["first_output"], int(now - 45.2))
            self.assertTrue(extra["has_steps"])
            self.assertEqual(extra["total_steps"], 3)
            self.assertEqual(extra["last_activity_at"], int(now - 10))

    def test_web_collect_topic_items_propagates_first_output_and_preserves_command_since_on_trace_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            now = 2_000_000.0
            topic = "topic_live_test"
            chat = "oc_chat"
            rec = {
                "message_id": "om_live_1",
                "job_id": 505,
                "topic_id": topic,
                "chat_id": chat,
                "status": "running",
                "process_alive": True,
                "command_since": now - 120,
                "last_activity_at": now - 15,
                "tool_step_count": 2,
                "timings": {"started": now - 200, "first_output": now - 180},
                "updated_at": "2026-12-26T10:00:00Z",
            }
            collector = web_collect.Collector(env=None, log=None)
            collector.now = now
            with mock.patch.object(web_collect, "load_trace", side_effect=OSError("io fail")):
                items = collector.topic_items(state, chat, topic, [rec], now)
            topic_item = next(it for it in items if it["type"] == "topic")
            turn_item = next(it for it in items if it["type"] == "turn" and it["data"]["status"] == "running")

            prog = topic_item["data"]["progress"]
            self.assertEqual(prog["first_output"], int(now - 180))
            self.assertTrue(prog["has_steps"])
            self.assertEqual(prog["last_activity_at"], int(now - 15))
            self.assertIn("command", prog)
            self.assertEqual(prog["command"]["since"], int(now - 120))

            tdata = turn_item["data"]
            self.assertEqual(tdata["first_output"], int(now - 180))
            self.assertTrue(tdata["has_steps"])
            self.assertEqual(tdata["last_activity_at"], int(now - 15))


if __name__ == "__main__":
    unittest.main()
