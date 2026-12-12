"""Single-turn runaway loop guard (core/loop_guard.py): compaction storm, turn limit, identical failed steps, and settlement."""
from __future__ import annotations

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from covey.app.clicks.interaction import Interaction
from covey.app.steer.steering import Steering
from covey.app.turns import auto_retry
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.turns.turn_settle import TurnResult, settle_turn
from covey.app.turns.worker import _turn_from_exception
from covey.core import failure, loop_guard
from covey.core.deliveries import delivery_path, save_delivery
from covey.core.harness import JobCancelled, RunResult
from covey.core.result import ExecutionOutcome, VerifiedRootReply


class LoopGuardUnitTests(unittest.TestCase):
    def test_rapid_compaction_burst_trips_at_threshold_and_ignores_pre_turn_and_duplicates(self):
        guard = loop_guard.LoopGuard()
        # Pre-turn compaction does not count toward in-turn burst.
        self.assertIsNone(guard.observe({"id": loop_guard.PRE_TURN_COMPACT_ID, "name": "context_compaction", "status": "done"}, now=100.0))
        # Running / failed compactions do not count.
        self.assertIsNone(guard.observe({"id": "c-run", "name": "context_compaction", "status": "running"}, now=110.0))
        self.assertIsNone(guard.observe({"id": "c-fail", "name": "context_compaction", "status": "failed"}, now=120.0))
        for i in range(1, loop_guard.COMPACT_BURST_COUNT):
            ev = {"id": f"c-{i}", "name": "context_compaction", "status": "done"}
            self.assertIsNone(guard.observe(ev, now=100.0 + i * 60))
            # Duplicate done event for the same id is ignored.
            self.assertIsNone(guard.observe(ev, now=100.0 + i * 60 + 1))
        verdict = guard.observe({"id": f"c-{loop_guard.COMPACT_BURST_COUNT}", "name": "context_compaction", "status": "done"},
                                now=100.0 + loop_guard.COMPACT_BURST_COUNT * 60)
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["reason"], "compaction_burst")
        self.assertEqual(verdict["count"], loop_guard.COMPACT_BURST_COUNT)
        self.assertIn("连续自动压缩", verdict["detail"])
        # Once tripped, further events return None.
        self.assertIsNone(guard.observe({"id": "c-extra", "name": "context_compaction", "status": "done"}, now=999.0))

    def test_spread_out_compactions_stay_allowed_until_turn_limit(self):
        guard = loop_guard.LoopGuard()
        # Spacing compactions 5 minutes apart avoids the 6-in-15m burst (only 4 fit in any 15m window),
        # but still stops cleanly at COMPACT_TURN_LIMIT.
        for i in range(1, loop_guard.COMPACT_TURN_LIMIT):
            verdict = guard.observe({"id": f"slow-{i}", "name": "context_compaction", "status": "done"}, now=i * 300.0)
            self.assertIsNone(verdict, f"unexpected trip at {i}")
        verdict = guard.observe({"id": f"slow-{loop_guard.COMPACT_TURN_LIMIT}", "name": "context_compaction", "status": "done"},
                                now=loop_guard.COMPACT_TURN_LIMIT * 300.0)
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["reason"], "compaction_limit")
        self.assertEqual(verdict["count"], loop_guard.COMPACT_TURN_LIMIT)

    def test_identical_consecutive_failed_steps_trip_while_succeeded_polls_and_generic_details_do_not(self):
        guard = loop_guard.LoopGuard()
        # Identical succeeded polling steps (like 30s bash polls) must never trip.
        for i in range(40):
            self.assertIsNone(guard.observe({"id": f"poll-{i}", "name": "bash", "detail": "sleep 25 && check", "status": "done"}, now=float(i)))
        # Generic/empty failed details do not trip.
        for i in range(20):
            self.assertIsNone(guard.observe({"id": f"gen-{i}", "name": "read", "detail": "读取文件", "status": "failed"}, now=100.0 + i))
        # A succeeded step resets the failed streak.
        for i in range(loop_guard.FAILED_STEP_STREAK - 1):
            self.assertIsNone(guard.observe({"id": f"f1-{i}", "name": "bash", "detail": "pytest tests/bad.py", "status": "failed"}, now=200.0 + i))
        self.assertIsNone(guard.observe({"id": "ok-1", "name": "read", "detail": "foo.py", "status": "done"}, now=250.0))
        # Now FAILED_STEP_STREAK identical consecutive failures trip.
        for i in range(loop_guard.FAILED_STEP_STREAK - 1):
            self.assertIsNone(guard.observe({"id": f"f2-{i}", "name": "bash", "detail": "pytest tests/bad.py", "status": "failed"}, now=300.0 + i))
        verdict = guard.observe({"id": "f2-last", "name": "bash", "detail": "pytest tests/bad.py", "status": "failed"}, now=350.0)
        self.assertIsNotNone(verdict)
        self.assertEqual(verdict["reason"], "failed_step_loop")
        self.assertEqual(verdict["count"], loop_guard.FAILED_STEP_STREAK)
        self.assertIn("执行命令", verdict["detail"])


class LoopGuardIntegrationTests(unittest.TestCase):
    def _make_interaction(self, state_dir: Path):
        logs = []
        queued = []
        harness = SimpleNamespace(voice=SimpleNamespace())
        runtime = SimpleNamespace(log=logs.append, in_runner=True)
        cards = SimpleNamespace(queue_trace=lambda ctx, job, urgent: queued.append(urgent))
        interaction = Interaction(harness, runtime=runtime, messenger=SimpleNamespace(), cards=cards,
                                  questions=SimpleNamespace(), steering=SimpleNamespace())
        ctx = SimpleNamespace(state_dir=state_dir)
        job = SimpleNamespace(job_id=99, message_id="om_loop", topic_id="topic-1", chat_id="oc_1",
                              cancel_event=threading.Event(), interrupted=False, trace_lock=threading.Lock(),
                              tool_trace=None, timings={}, execution_started=False, backend_retry={},
                              backend_queue={}, activity_monitor=None, agents={})
        return interaction, ctx, job, logs, queued

    def test_interaction_trips_guard_sets_cancel_event_and_ignores_subagent_compactions(self):
        with tempfile.TemporaryDirectory() as tmp:
            interaction, ctx, job, logs, queued = self._make_interaction(Path(tmp))
            # Subagent compactions never trip main guard.
            for i in range(10):
                interaction.structured_harness_event(
                    ctx, job, "tool",
                    {"id": f"sub-c-{i}", "child_id": "sub-1", "name": "context_compaction", "status": "done",
                     "started_at": 99.0 + i, "ended_at": 100.0 + i},
                    None,
                )
            self.assertFalse(job.cancel_event.is_set())
            self.assertIsNone(getattr(job, "loop_stop", None))

            # Main-task rapid compactions trip on the 6th one and set cancel_event immediately.
            for i in range(1, loop_guard.COMPACT_BURST_COUNT + 1):
                interaction.structured_harness_event(
                    ctx, job, "tool",
                    {"id": f"main-c-{i}", "name": "context_compaction", "status": "done",
                     "started_at": 999.0 + i * 30, "ended_at": 1000.0 + i * 30},
                    None,
                )
            self.assertTrue(job.cancel_event.is_set())
            self.assertEqual(job.loop_stop["reason"], "compaction_burst")
            self.assertTrue(any("runaway loop stopped job=#99" in line for line in logs))
            self.assertIn("loop-guard-stop", job.tool_trace.steps)
            self.assertTrue(queued[-1])

    def test_worker_settle_delivery_failure_view_and_no_auto_retry(self):
        job = SimpleNamespace(job_id=99, topic_id="topic-1", chat_id="oc_1", cancel_event=threading.Event(),
                              interrupted=False, session_id="sid-1", native_session_claims=set(),
                              result_backend="agy", model="flux/gemini-4-neon-261118",
                              loop_stop={"reason": "compaction_burst", "count": 6,
                                         "detail": "5 分钟内连续自动压缩 6 次（15 分钟阈值 6 次），怀疑上下文窗口或压缩阈值异常"})
        job.cancel_event.set()
        # Even if backend raced and produced a reply, settle_turn rejects it with JobCancelled.
        with tempfile.TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(state_dir=Path(tmp))
            reply = VerifiedRootReply("agy", "11111111-2222-4333-8444-555555555555", "sid-1", ("u",), ("r",), "raced reply")
            res = RunResult("raced reply", "sid-1", False, reply, ExecutionOutcome("completed", reply_fingerprint=reply.fingerprint))
            with self.assertRaises(JobCancelled):
                settle_turn(TurnResult(), res, ctx, job, sessions=SimpleNamespace(), session_id="sid-1",
                            revision=1, runtime=SimpleNamespace(log=lambda *a: None), prefix="agy")

        found = _turn_from_exception(JobCancelled("触发防死循环保护，任务已停止"), job, False)
        self.assertEqual(found["status"], "failed")
        self.assertEqual(found["status_message"], loop_guard.LOOP_STATUS)
        self.assertEqual(found["outcome"].error_code, "runaway_loop")
        self.assertIn("连续自动压缩 6 次", found["failure_detail"])

        turn = TurnResult(allow_resume=False, **found)
        delivery = TurnDelivery(job, SimpleNamespace(), turn, prefix="agy", cards=None, runtime=None, artifacts=None,
                                questions=None, steering=None, record_job_state=None, send_text=None)
        fields = delivery.failure_fields()
        self.assertEqual(fields["failure_code"], "runaway_loop")
        self.assertIn("连续自动压缩 6 次", fields["failure_detail"])

        record = {"job_id": 99, "topic_id": "topic-1", "status": "failed", "execution_status": "failed",
                  "status_message": found["status_message"], **fields}
        self.assertEqual(failure.failure_code(record), "runaway_loop")
        view = failure.failure_view(record)
        self.assertIn("防死循环保护", view["title"])
        self.assertEqual(view["actions"], ["diagnose", "switch_model"])
        self.assertIn("错误码 runaway_loop", view["detail"])
        self.assertIn("连续自动压缩 6 次", view["detail"])
        # Auto-retry must never reschedule a tripped circuit breaker.
        harness = SimpleNamespace(spec=SimpleNamespace(auto_retry=("rate_limited", "server_fault", "quota_exhausted", "incomplete")))
        self.assertIsNone(auto_retry.plan(harness, SimpleNamespace(state_dir=Path("/tmp")), job, turn))

    def test_loop_stopped_turn_still_requeues_waiting_supplements(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            steering = Steering.__new__(Steering)
            steering.runtime = SimpleNamespace(in_runner=True)
            job = SimpleNamespace(job_id=99, message_id="om_1", topic_id="topic-1", chat_id="oc_1",
                                  cancel_event=threading.Event(), loop_stop={"reason": "compaction_burst", "count": 6})
            job.cancel_event.set()
            path = delivery_path(state, "topic-1", "om_2")
            rec = {"mid": "om_2", "status": "sent", "topic_id": "topic-1", "requeue": {"text": "后续"}, "target_ended": True}
            save_delivery(path, rec)
            marked = steering.requeue_lost(SimpleNamespace(state_dir=state), job, [rec])
            self.assertEqual([item["mid"] for item in marked], ["om_2"])


if __name__ == "__main__":
    unittest.main()
