"""Configurable automatic model fallback after repeated resource-unavailability failures (app/auto_fallback.py)."""
from __future__ import annotations

import json
import os
import time
import unittest
from unittest import mock

from support.fake_backends import SID, RecordingBackend
from support.world import UnifiedCase

from covey.app import auto_fallback, auto_retry
from covey.core import failure
from covey.core.harness import HarnessCapabilities, RunResult
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.core.result import ExecutionOutcome
from covey.core.state import write_json
from covey.core.workspaces import read_topic


class ScriptedBackend(RecordingBackend):
    """Backend returning a scripted sequence of outcomes (or a single outcome repeatedly)."""

    def __init__(self, endings, *, caps=None):
        super().__init__()
        self.endings = list(endings) if isinstance(endings, list) else [endings]
        self._caps = caps or HarnessCapabilities(rate_limit_retry=True, fault_retry=True, redaction=True, read_only=True)

    def capabilities(self, ctx):
        return self._caps

    def run(self, request):
        self.calls.append((request.context, request.prompt, request.session_id))
        item = self.endings.pop(0) if len(self.endings) > 1 else self.endings[0]
        done = dict(identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True)
        if item == "ok":
            return RunResult("Fallback answer.", SID)
        status, code, extra = item if len(item) == 3 else (*item, {})
        outcome = ExecutionOutcome(status, code, **done, **extra)
        return RunResult(outcome.failure_reply(), None, True, None, outcome)


class AutoFallbackTest(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.claude = self.app.apps["claude"]
        self.agy = self.app.apps["agy"]
        self.claude.cards.update_record_elements = mock.Mock(return_value=True)
        self.agy.cards.update_record_elements = mock.Mock(return_value=True)
        patcher = mock.patch.object(auto_retry, "jitter", return_value=0.0)
        patcher.start()
        self.addCleanup(patcher.stop)
        # Seed a verified agy catalog containing real gemini-4-neon with medium/high levels.
        write_json(self.ctx.state_dir / "launch-models" / "agy.json", {
            "updated_at": time.time(),
            "models": {
                "gemini-4-neon": {
                    "display_name": "Gemini 4 Neon",
                    "levels": ["low", "medium", "high", "xhigh"],
                    "default": "high",
                },
            },
        })

    def _env(self, **overrides):
        base = {
            auto_fallback.ENABLED_ENV: "1",
            auto_fallback.RETRIES_ENV: "3",
            auto_fallback.HARNESS_ENV: "agy",
            auto_fallback.MODEL_ENV: "gemini-4-neon",
            auto_fallback.EFFORT_ENV: "medium",
        }
        base.update(overrides)
        return mock.patch.dict(os.environ, base, clear=False)

    def _start_claude_topic(self, mid="task"):
        self.receive(mid, "请帮我排查问题")
        _, ctx = self.route(mid)
        self.app.topics.select_harness(ctx, "chat", "claude")
        app, ctx = self.route(mid)
        app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
        job = self.app.runtime.jobs.queue.get_nowait()
        self.topic_ctx = ctx
        return app, ctx, job

    def _run_job(self, app, job):
        app.process_reply_job(job, app.harness.context)
        return find_job_record(self.ctx.state_dir, job.message_id)

    def _tick(self, record, *, after=1):
        auto_retry.tick(self.app, self.ctx, now=float(record.get("auto_retry_at") or time.time()) + after)
        return find_job_record(self.ctx.state_dir, record["key"])

    def test_disabled_by_default_keeps_original_behavior(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        with mock.patch.dict(os.environ, {auto_fallback.ENABLED_ENV: "0"}, clear=False):
            app, _, job = self._start_claude_topic("t-disabled")
            rec = self._run_job(app, job)
        self.assertIsNone(rec.get("auto_retry_state"))
        self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "claude")

    def test_quota_exhausted_retries_three_times_then_switches_to_agy_neon_medium_and_continues(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend(
            "ok", caps=HarnessCapabilities(rate_limit_retry=True, fault_retry=True, redaction=False, read_only=False))
        with self._env():
            app, _, job = self._start_claude_topic("t-quota")
            rec = self._run_job(app, job)
            # Initial failure -> retry 1, 2, 3 on Claude.
            for expected_attempt in (1, 2, 3):
                self.assertEqual(rec.get("auto_retry_state"), "pending")
                self.assertEqual(rec.get("auto_retry_kind"), auto_retry.RESOURCE_UNAVAILABLE)
                self.assertEqual(rec.get("auto_retry_attempt"), expected_attempt)
                self._tick(rec)
                next_job = self.app.runtime.jobs.queue.get_nowait()
                self.assertEqual(next_job.auto_resource, expected_attempt)
                rec = self._run_job(app, next_job)

            # After 3rd retry still fails (initial + 3 retries = 4 Claude turns) -> schedule automatic fallback.
            self.assertEqual(len(self.claude.harness.backend.calls), 4)
            self.assertEqual(rec.get("auto_retry_state"), "pending")
            self.assertEqual(rec.get("auto_retry_kind"), auto_retry.AUTO_FALLBACK)
            before_rev = read_topic(self.topic_ctx).get("binding_revision", 1)

            settled = self._tick(rec)
            self.assertEqual(settled.get("auto_retry_state"), "queued")
            topic = read_topic(self.topic_ctx)
            self.assertEqual(topic["harness_id"], "agy")
            self.assertEqual(topic["model"], "gemini-4-neon")
            self.assertEqual(topic["effort"], "medium")
            self.assertEqual(topic["binding_revision"], before_rev + 1)
            self.assertEqual(topic["switches"][-1]["reason"], "auto_fallback")

            # Fallback continuation job runs on agy with handoff context and succeeds.
            fb_job = self.app.runtime.jobs.queue.get_nowait()
            self.assertEqual(fb_job.model, "gemini-4-neon")
            self.assertEqual(fb_job.effort, "medium")
            self.assertTrue(fb_job.auto_fallback)
            fb_rec = self._run_job(self.agy, fb_job)
            self.assertEqual(fb_rec["status"], "done")
            self.assertEqual(len(self.agy.harness.backend.calls), 1)
            _, prompt, sid = self.agy.harness.backend.calls[0]
            self.assertIsNone(sid)
            self.assertIn("请帮我排查问题", prompt)
            handoff_files = list((self.topic_ctx.history_path.parent / "handoff").glob("transcript-*.md"))
            self.assertTrue(handoff_files)
            self.assertIn(str(handoff_files[0]), prompt)

    def test_mixed_resource_failures_count_together_and_trigger_fallback(self):
        self.claude.harness.backend = ScriptedBackend([
            ("failed", "rate_limited"),
            ("failed", "model_unavailable"),
            ("failed", "quota_exhausted"),
            ("failed", "quota_exhausted"),
        ])
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="3"):
            app, _, job = self._start_claude_topic("t-mixed")
            rec = self._run_job(app, job)
            for attempt in (1, 2, 3):
                self.assertEqual(rec.get("auto_retry_attempt"), attempt)
                self._tick(rec)
                rec = self._run_job(app, self.app.runtime.jobs.queue.get_nowait())
            self.assertEqual(len(self.claude.harness.backend.calls), 4)
            self.assertEqual(rec.get("auto_retry_kind"), auto_retry.AUTO_FALLBACK)

    def test_server_fault_does_not_trigger_auto_fallback(self):
        """Ordinary 5xx / server_fault stays on SERVER_FAULT retries and never triggers model fallback."""
        self.claude.harness.backend = ScriptedBackend(("failed", "server_fault"))
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            app, _, job = self._start_claude_topic("t-5xx")
            rec = self._run_job(app, job)
            self.assertEqual(rec.get("auto_retry_kind"), auto_retry.SERVER_FAULT)
            for _ in range(3):
                self._tick(rec)
                rec = self._run_job(app, self.app.runtime.jobs.queue.get_nowait())
            # Exhausting SERVER_FAULT retries stops without scheduling auto_fallback.
            self.assertIsNone(rec.get("auto_retry_state"))
            self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "claude")

    def test_zero_retries_switches_immediately_on_first_failure(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "model_unavailable"))
        self.agy.harness.backend = ScriptedBackend("ok")
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            app, _, job = self._start_claude_topic("t-zero")
            rec = self._run_job(app, job)
            self.assertEqual(rec.get("auto_retry_kind"), auto_retry.AUTO_FALLBACK)
            settled = self._tick(rec)
            self.assertEqual(settled.get("auto_retry_state"), "queued")
            self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "agy")

    def test_non_resource_and_policy_and_unknown_failures_do_not_trigger(self):
        cases = [
            ("failed", "root_failed", {}),
            ("failed", "process_exit", {}),
            ("failed", "policy_refusal", {}),
            ("failed", "authentication_error", {}),
            ("failed", "quota_exhausted", {"policy_event": {"kind": "refusal", "category": "safety"}}),
        ]
        for idx, ending in enumerate(cases):
            self.claude.harness.backend = ScriptedBackend(ending)
            with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
                app, _, job = self._start_claude_topic(f"t-skip-{idx}")
                rec = self._run_job(app, job)
            self.assertIsNone(rec.get("auto_retry_state"), msg=f"unexpected trigger for {ending}")

    def test_fallback_failure_stops_explicitly_without_looping(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            app, _, job = self._start_claude_topic("t-stop")
            rec = self._run_job(app, job)
            self._tick(rec)
            fb_job = self.app.runtime.jobs.queue.get_nowait()
            fb_rec = self._run_job(self.agy, fb_job)
        self.assertIsNone(fb_rec.get("auto_retry_state"))
        self.assertTrue(fb_rec.get("auto_fallback"))
        view = failure.failure_view(fb_rec)
        self.assertIn("备用模型同样资源不可用", view["title"])
        self.assertIn("已停止自动重试与切换", view["title"])

    def test_redaction_is_never_disabled_for_incompatible_fallback(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend(
            "ok", caps=HarnessCapabilities(rate_limit_retry=True, fault_retry=True, redaction=False, read_only=False))
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            app, ctx, job = self._start_claude_topic("t-redact")
            topic_path = ctx.history_path.parent / "topic.json"
            topic_data = json.loads(topic_path.read_text())
            topic_data[REDACTION_KEY] = True
            write_json(topic_path, topic_data)

            rec = self._run_job(app, job)
            self.assertEqual(rec.get("auto_retry_kind"), auto_retry.AUTO_FALLBACK)
            settled = self._tick(rec)

        self.assertEqual(settled.get("auto_retry_state"), "cancelled")
        self.assertEqual(settled.get("auto_retry_note"), "incompatible")
        self.assertIn("敏感词脱敏", settled.get("status_message", ""))
        after = read_topic(self.topic_ctx)
        self.assertEqual(after["harness_id"], "claude")
        self.assertIs(after.get(REDACTION_KEY), True)

    def test_read_only_group_refuses_fallback_without_read_only_capability(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend(
            "ok", caps=HarnessCapabilities(rate_limit_retry=True, fault_retry=True, redaction=False, read_only=False))
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"), \
                mock.patch.object(self.app.runtime.access, "read_only", return_value=True):
            app, _, job = self._start_claude_topic("t-ro")
            rec = self._run_job(app, job)
            settled = self._tick(rec)
        self.assertEqual(settled.get("auto_retry_state"), "cancelled")
        self.assertEqual(settled.get("auto_retry_note"), "incompatible")
        self.assertIn("群成员只读", settled.get("status_message", ""))
        self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "claude")

    def test_unknown_model_or_effort_refuses_fallback_explicitly(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend("ok")
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0", COVEY_AUTO_FALLBACK_EFFORT="ultra"):
            app, _, job = self._start_claude_topic("t-bad-effort")
            rec = self._run_job(app, job)
            settled = self._tick(rec)
        self.assertEqual(settled.get("auto_retry_state"), "cancelled")
        self.assertEqual(settled.get("auto_retry_note"), "incompatible")
        self.assertIn("不支持思考预算", settled.get("status_message", ""))
        self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "claude")

    def test_submitting_interrupted_moves_to_uncertain_without_replaying(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            app, _, job = self._start_claude_topic("t-uncertain")
            rec = self._run_job(app, job)
            upsert_job_record(self.ctx.state_dir, rec["key"], auto_retry_state="submitting")
            settled = self._tick(rec)
        self.assertEqual(settled.get("auto_retry_state"), "uncertain")
        self.assertTrue(self.app.runtime.jobs.queue.empty())

    def test_switch_succeeded_but_requeue_raises_marks_uncertain_without_replaying(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend("ok")
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"), \
                mock.patch.object(self.agy.controls, "retry_after_fallback", side_effect=RuntimeError("queue down")):
            app, _, job = self._start_claude_topic("t-requeue-err")
            rec = self._run_job(app, job)
            settled = self._tick(rec)
            # Re-ticking must never replay an uncertain fallback.
            again = self._tick(settled)
        self.assertEqual(settled.get("auto_retry_state"), "uncertain")
        self.assertEqual(again.get("auto_retry_state"), "uncertain")
        self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "agy")
        self.assertTrue(self.app.runtime.jobs.queue.empty())

    def test_switch_succeeded_but_requeue_refused_marks_cancelled_without_replaying(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.agy.harness.backend = ScriptedBackend("ok")
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"), \
                mock.patch.object(self.agy.controls, "retry_after_fallback", return_value="未自动接续"):
            app, _, job = self._start_claude_topic("t-requeue-refused")
            rec = self._run_job(app, job)
            settled = self._tick(rec)
            again = self._tick(settled)
        self.assertEqual(settled.get("auto_retry_state"), "cancelled")
        self.assertEqual(settled.get("auto_retry_note"), "refused")
        self.assertEqual(again.get("auto_retry_state"), "cancelled")
        self.assertEqual(read_topic(self.topic_ctx)["harness_id"], "agy")
        self.assertTrue(self.app.runtime.jobs.queue.empty())

    def test_already_on_fallback_target_does_not_loop_switch(self):
        self.agy.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            self.receive("t-same", "已经在备用模型上了")
            _, ctx = self.route("t-same")
            self.app.topics.select_harness(ctx, "chat", "agy")
            app, ctx = self.route("t-same")
            topic_path = ctx.history_path.parent / "topic.json"
            topic_data = json.loads(topic_path.read_text())
            topic_data.update(model="gemini-4-neon", effort="medium", model_settings_snapshot=True)
            write_json(topic_path, topic_data)
            app, ctx = self.route("t-same")
            app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
            job = self.app.runtime.jobs.queue.get_nowait()
            job.model, job.effort = "gemini-4-neon", "medium"
            rec = self._run_job(app, job)
        self.assertIsNone(rec.get("auto_retry_state"))

    def test_auto_fallback_skips_old_model_handoff_summary(self):
        self.claude.harness.backend = ScriptedBackend(("failed", "quota_exhausted"))
        self.claude.harness.backend.handoff_summary = mock.Mock(return_value=("should not run", "ok"))
        self.agy.harness.backend = ScriptedBackend("ok")
        with self._env(COVEY_AUTO_FALLBACK_RETRIES="0"):
            app, ctx, job = self._start_claude_topic("t-skip-summary")
            # Simulate an existing Claude session before quota exhaustion.
            (ctx.history_path.parent / self.claude.spec.session_filename).write_text(f"session_id={SID}\n")
            rec = self._run_job(app, job)
            self._tick(rec)
            fb_job = self.app.runtime.jobs.queue.get_nowait()
            fb_rec = self._run_job(self.agy, fb_job)
        self.assertEqual(fb_rec["status"], "done")
        self.claude.harness.backend.handoff_summary.assert_not_called()


if __name__ == "__main__":
    unittest.main()
