"""Tests for pre-first-output silence tracking, anti-false-positive boundaries, early alerts and W52 decoupling."""
from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from covey.app.diag_summary import summary as diag_summary
from covey.app.interaction import Interaction
from covey.core import first_output
from covey.core.longtask import TaskMonitor
from covey.core.protocol import retry_note
from covey.core.status_line import Facts, quiet_note, status_summary, status_text, usage_warning
from covey.core.trace import BRIDGE_NOTE, ToolTrace


def _job(**overrides):
    base = dict(
        job_id=10127,
        message_id="om_test_first_output",
        topic_id="topic_test",
        model="gemini-4-neon",
        timings={"backend_requested": 1000.0},
        backend_process=SimpleNamespace(poll=lambda: None),
        backend_retry={},
        backend_queue={},
        tool_trace=ToolTrace(),
        trace_lock=threading.RLock(),
        native_question_active=False,
        cancel_event=threading.Event(),
        activity_monitor=None,
        execution_started=True,
        turn_progress=None,
        device_state=None,
    )
    base.update(overrides)
    return SimpleNamespace(**base)


class FirstOutputUnitTest(unittest.TestCase):
    def test_alert_seconds_env_defaults_and_bounds(self):
        self.assertEqual(first_output.alert_seconds({}), 15 * 60)
        self.assertEqual(first_output.alert_seconds({first_output.ALERT_ENV: "10"}), 10 * 60)
        self.assertEqual(first_output.alert_seconds({first_output.ALERT_ENV: "0"}), 15 * 60)
        self.assertEqual(first_output.alert_seconds({first_output.ALERT_ENV: "9999"}), 15 * 60)
        self.assertEqual(first_output.alert_seconds({first_output.ALERT_ENV: "bad"}), 15 * 60)

    def test_wait_of_tracks_all_six_stages_and_priority(self):
        # 1. preparing (no backend_started yet)
        job = _job(timings={"backend_requested": 1000.0})
        wait = first_output.wait_of(job, now=1010.0)
        self.assertEqual(wait, {"stage": "preparing", "since": 1000})
        self.assertFalse(first_output.WORDS["preparing"][2])

        # 2. retrying (backend_started + backend_retry with ms timestamp)
        job.timings["backend_started"] = 1005.0
        job.backend_retry = {"attempt": 2, "since": 1_010_000, "reason": "上游限流（429）"}
        wait = first_output.wait_of(job, now=1020.0)
        self.assertEqual(wait["stage"], "retrying")
        self.assertEqual(wait["since"], 1010)
        self.assertEqual(wait["attempt"], 2)
        self.assertIn("429", wait["reason"])

        # 3. queued
        job.backend_retry = {}
        job.backend_queue = {"since": 1_015_000, "ahead": 3}
        wait = first_output.wait_of(job, now=1020.0)
        self.assertEqual(wait, {"stage": "queued", "since": 1015, "ahead": 3})

        # 4. starting (backend declares model_requests and hasn't sent first call)
        job.backend_queue = {}
        wait = first_output.wait_of(job, starting="正在启动 Claude…", requested_at=None, now=1020.0)
        self.assertEqual(wait, {"stage": "starting", "since": 1000})

        # 5. waiting (model call requested, no output yet)
        wait = first_output.wait_of(job, starting="正在启动 Claude…", requested_at=1018.0, now=1020.0)
        self.assertEqual(wait, {"stage": "waiting", "since": 1018})

        # 6. thinking (reasoning_at beats preparing/retrying/waiting and is non-switchable)
        wait = first_output.wait_of(job, reasoning_at=1025.0, now=1030.0)
        self.assertEqual(wait, {"stage": "thinking", "since": 1025})
        self.assertFalse(first_output.WORDS["thinking"][2])

    def test_seven_anti_false_positive_boundaries(self):
        # 1. first_output already marked in timings
        job = _job(timings={"backend_requested": 1000.0, "backend_started": 1001.0, "first_output": 1002.0})
        self.assertTrue(first_output.answered(job))
        self.assertIsNone(first_output.wait_of(job, now=2500.0))

        # 2. streamed output_at present
        job2 = _job(timings={"backend_requested": 1000.0, "backend_started": 1001.0})
        self.assertIsNone(first_output.wait_of(job2, output_at=1003.0, now=2500.0))

        # 3. reasoning_at -> thinking, NEVER triggers early_alert even after 25 minutes
        wait_thinking = first_output.wait_of(job2, reasoning_at=1005.0, now=2500.0)
        self.assertEqual(wait_thinking["stage"], "thinking")
        self.assertIsNone(first_output.early_alert(wait_thinking, elapsed=1500.0, now=2500.0, alert_after=900))

        # 4. tool steps / output_tokens / ttft (like W52 #11290 with untouched checkpoint phase)
        trace = ToolTrace()
        trace.steps["step-1"] = {"title": "读取文件", "detail": "a.py", "status": "done", "started": 1002.0, "ended": 1003.0}
        job_tools = _job(timings={"backend_requested": 1000.0, "backend_started": 1001.0}, tool_trace=trace)
        self.assertTrue(first_output.answered(job_tools))
        self.assertIsNone(first_output.wait_of(job_tools, now=2500.0))

        # BRIDGE_NOTE and retry notes alone do NOT falsely count as answered
        trace_bridge_only = ToolTrace()
        trace_bridge_only.steps["note-1"] = {"title": BRIDGE_NOTE, "detail": "重启过", "status": "note", "started": 1002.0}
        trace_bridge_only.steps["backend-retry"] = {"title": "模型请求重试", "detail": "429", "status": "note", "started": 1003.0}
        job_bridge = _job(timings={"backend_requested": 1000.0, "backend_started": 1001.0}, tool_trace=trace_bridge_only)
        self.assertFalse(first_output.answered(job_bridge))
        self.assertEqual(first_output.wait_of(job_bridge, now=2500.0)["stage"], "waiting")

        # 5. native_question_active or waiting for user answer
        job_q = _job(timings={"backend_requested": 1000.0, "backend_started": 1001.0}, native_question_active=True)
        self.assertTrue(first_output.answered(job_q))
        self.assertIsNone(first_output.wait_of(job_q, now=2500.0))
        wait_plain = {"stage": "waiting", "since": 1000}
        self.assertIsNone(first_output.early_alert(wait_plain, elapsed=1500.0, now=2500.0, alert_after=900, waiting=True))
        self.assertIsNone(first_output.early_alert(wait_plain, elapsed=1500.0, now=2500.0, alert_after=900, native_question_active=True))

        # 6. running command
        self.assertIsNone(first_output.wait_of(job2, command_since=1010.0, now=2500.0))
        self.assertIsNone(first_output.early_alert(wait_plain, elapsed=1500.0, now=2500.0, alert_after=900, has_command=True))

        # 7. active backend retry does not trigger silent-hang early_alert and does not falsely mark first_output
        self.assertIsNone(first_output.early_alert({"stage": "retrying", "since": 1000}, elapsed=1500.0, now=2500.0, alert_after=900))
        self.assertIsNone(first_output.early_alert(wait_plain, elapsed=1500.0, now=2500.0, alert_after=900, retry={"attempt": 1}))
        self.assertIsNone(first_output.early_alert(wait_plain, elapsed=1500.0, now=2500.0, alert_after=900, finished=True))

    def test_retry_progress_note_never_marks_first_output_in_interaction(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            harness = SimpleNamespace(name="codex", voice=SimpleNamespace())
            cards = SimpleNamespace(
                trace_updates=lambda _job: SimpleNamespace(submit=lambda *a, **kw: None),
                queue_trace=lambda *a, **kw: None,
            )
            inter = Interaction(harness, runtime=SimpleNamespace(log=lambda *a: None), messenger=None, cards=cards, questions=None, steering=None)
            ctx = SimpleNamespace(state_dir=state_dir, topic_id="t1")
            job = _job(timings={"backend_requested": 1000.0, "backend_started": 1001.0}, execution_started=False)

            # Upstream retry progress_note must NOT set timings["first_output"]
            note = retry_note(1, "上游限流（429）", received_at=1005.0, since=1_005_000)
            inter.structured_harness_event(ctx, job, "progress_note", note, None, from_backend=True)
            self.assertNotIn("first_output", job.timings)
            self.assertEqual(job.backend_retry.get("attempt"), 1)

            # A genuine non-retry progress_note DOES mark first_output
            inter.structured_harness_event(
                ctx, job, "progress_note", {"id": "note-1", "text": "开始读取仓库"}, None, from_backend=True
            )
            self.assertIn("first_output", job.timings)
            self.assertEqual(job.backend_retry, {})

    def test_silence_read_view_and_route_error_filtering(self):
        record = {
            "job_id": 10127,
            "status": "running",
            "harness_id": "codex",
            "model": "gpt-6.3-astra",
            "process_alive": True,
            "timings": {"backend_requested": 1000.0, "backend_started": 1002.0},
            "model_wait": {"stage": "waiting", "since": 1005},
        }
        # Below threshold - lead (180 - 60 = 120s) -> None
        self.assertIsNone(first_output.silence(record, now=1100.0))

        # Past threshold - lead -> structured dict without per-second volatile fields
        observations = [
            {"backend": "codex", "model": "gpt-6.3-astra", "error": "server_fault", "checked_at": 1150.0},
        ]
        view = first_output.silence(record, observations=observations, now=1200.0)
        self.assertIsNotNone(view)
        self.assertEqual(view["stage"], "waiting")
        self.assertTrue(view["switchable"])
        self.assertEqual(view["code"], "server_fault")
        self.assertNotIn("silent_seconds", view)

        # Later success or policy_refusal clears route error attribution
        obs_recovered = [
            {"backend": "codex", "model": "gpt-6.3-astra", "error": "server_fault", "checked_at": 1150.0},
            {"backend": "codex", "model": "gpt-6.3-astra", "error": "", "checked_at": 1180.0},
        ]
        view2 = first_output.silence(record, observations=obs_recovered, now=1200.0)
        self.assertNotIn("code", view2)

        obs_policy = [
            {"backend": "codex", "model": "gpt-6.3-astra", "error": "policy_refusal", "checked_at": 1190.0},
        ]
        view3 = first_output.silence(record, observations=obs_policy, now=1200.0)
        self.assertNotIn("code", view3)

        # retrying: newer activity_at cannot mask the earlier retry start
        rec_retry = {
            **record,
            "model_wait": {"stage": "retrying", "since": 1000, "attempt": 3, "reason": "503"},
        }
        view_retry = first_output.silence(rec_retry, activity_at=1190.0, now=1200.0)
        self.assertIsNotNone(view_retry)
        self.assertEqual(view_retry["since"], 1000)
        self.assertIn("已重试 3 次", view_retry["detail"])

    def test_task_monitor_persists_wait_logs_early_alert_once_and_clears_on_first_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            cp = Path(tmp) / "cp.json"
            live_state = Path(tmp) / "live-state.json"
            job = _job(timings={"backend_requested": 1000.0})
            now_mono = [0.0]
            now_wall = [1000.0]
            persisted = []
            updates = []
            logs = []

            monitor = TaskMonitor(
                job,
                cp,
                update=lambda text: updates.append(text),
                persist=lambda **fields: persisted.append(fields),
                notify=lambda *a: None,
                log=lambda msg: logs.append(msg),
                end_stream=lambda: None,
                clock=lambda: now_mono[0],
                wall=lambda: now_wall[0],
                live_state_path=live_state,
                harness_name="maso",
            )
            monitor.first_output_alert_after = 900  # 15m

            # Tick 1 at +10s: preparing, no early alert yet
            now_mono[0], now_wall[0] = 10.0, 1010.0
            monitor.tick()
            self.assertEqual(persisted[-1].get("model_wait"), {"stage": "preparing", "since": 1000})
            self.assertNotIn("first_output_alert", persisted[-1])
            self.assertEqual([m for m in logs if "first_output_silent" in m], [])

            # Tick 2 at +905s (15m5s, reproducing #10127): early alert fires once, logs once, status line shows clear alert
            now_mono[0], now_wall[0] = 905.0, 1905.0
            monitor.tick()
            self.assertEqual(persisted[-1].get("model_wait"), {"stage": "preparing", "since": 1000})
            self.assertEqual(persisted[-1]["first_output_alert"]["stage"], "preparing")
            self.assertEqual(persisted[-1]["first_output_alert"]["threshold_seconds"], 900)
            silent_logs = [m for m in logs if "first_output_silent" in m]
            self.assertEqual(len(silent_logs), 1)
            self.assertIn("stage=preparing", silent_logs[0])
            self.assertIn("未收到首个输出", updates[-1])
            self.assertIn("还在准备环境", updates[-1])

            # Tick 3 at +965s: does NOT emit duplicate log for same stage
            now_mono[0], now_wall[0] = 965.0, 1965.0
            monitor.tick()
            self.assertEqual(len([m for m in logs if "first_output_silent" in m]), 1)

            # T387 live-state.json v1 schema remains intact
            live_payload = json.loads(live_state.read_text(encoding="utf-8"))
            self.assertEqual(live_payload["v"], 1)
            self.assertIn("stage", live_payload)
            self.assertIn("live_seq", live_payload)

            # First output arrives -> model_wait cleared once to None, then omitted on next tick
            job.timings["backend_started"] = 1970.0
            job.timings["first_output"] = 1975.0
            now_mono[0], now_wall[0] = 975.0, 1975.0
            monitor.tick()
            self.assertIn("model_wait", persisted[-1])
            self.assertIsNone(persisted[-1]["model_wait"])

            now_mono[0], now_wall[0] = 1000.0, 2000.0
            monitor.tick()
            self.assertNotIn("model_wait", persisted[-1])

    def test_w52_usage_warning_remains_strictly_advisory_and_decoupled(self):
        # >45m and >30M tokens with active work (no model_wait) must only emit 🔴 advisory, never stuck or first_output_alert
        facts = Facts(
            elapsed=50 * 60,
            quiet=30,
            alive=True,
            finished=False,
            phase="处理本轮请求",
            last_event="尚无阶段进展",
            checked="12-26 23:00:00",
            question="",
            waiting=False,
            native_question_active=False,
            activity=("模型思考或生成回复中", 1970.0, None),
            traced=True,
            wall=2000.0,
            stirred=True,
            retry={},
            epoch=2000.0,
            long_mode=True,
            frame=1,
            progress={"maybe_stuck": False, "last_activity_at": 1970, "last_activity": "在跑测试", "eta_seconds": None, "slow_step": None},
            input_tokens=35_000_000,
            model_wait=None,
            first_output_alert_after=900,
        )
        warn = usage_warning(facts)
        self.assertIn("🔴", warn)
        self.assertIn("45 分钟", warn)
        self.assertIn("3000 万 token", warn)
        self.assertEqual(quiet_note(facts), "")
        rendered = status_summary(facts)
        self.assertIn("🔴", rendered)
        self.assertNotIn("可能卡住", rendered)
        self.assertNotIn("未收到首个输出", rendered)
        self.assertEqual(status_text(facts), rendered)

    def test_diag_summary_includes_first_output_wait_line(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            record = {
                "key": "om_diag",
                "job_id": 10127,
                "harness_id": "maso",
                "model": "gemini-4-neon",
                "status": "cancelled",
                "execution_status": "cancelled",
                "timings": {"backend_requested": 1000.0},
                "model_wait": {"stage": "preparing", "since": 1000},
                "first_output_alert": {"stage": "preparing", "since": 1000, "threshold_seconds": 900},
            }
            block = diag_summary(state_dir, record, bridge_release="585fac310")
            self.assertIn("首包等待：还在准备环境（preparing），已触发 15 分钟首包前静默早提醒", block)


if __name__ == "__main__":
    unittest.main()
