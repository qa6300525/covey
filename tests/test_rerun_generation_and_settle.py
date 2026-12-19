"""Regressions for same-job rerun / in-turn failover generation sync (incl. Claude) and unsaved settle wording."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import threading
import unittest
import uuid
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.world import UnifiedCase

from covey.app.turn_settle import TurnResult, _settle_status
from covey.backends.claude.completion import ClaudeReplyState
from covey.core.jobs import job_key
from covey.core.reply_state import ReplyState
from covey.core.result import ExecutionOutcome
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import write_json, write_private_text
from covey.core.trace import ToolTrace


class RerunGenerationAndSettleTests(UnifiedCase):
    def _saving_job(self, n: int, *, harness: str = "codex", model: str = "trial/opus",
                    fallback: str = "ny/opus"):
        """A job wired to the real saved-result store (core/saved_results.py) and launch catalog."""
        write_json(
            self.ctx.state_dir / "launch-models" / f"{harness}.json",
            {
                "models": {
                    model: {"levels": ["high"], "default": "high"},
                    fallback: {"levels": ["high"], "default": "high"},
                }
            },
        )
        ctx = dataclasses.replace(
            self.ctx,
            model=model,
            effort="high",
            options={**self.ctx.options, "harness_id": harness, "models_first": (model, fallback)},
        )
        job = make_job(
            job_id=n,
            chat_id="oc_1",
            message_id=f"om_gen{n}",
            topic_id=f"om_gen{n}",
            prompt="hello",
            model=model,
            effort="high",
            checkpoint_path=str(self.ctx.state_dir / f"cp-gen{n}.json"),
        )
        job.cancel_event = threading.Event()
        job.tool_trace = ToolTrace()
        job.native_session_claims = set()
        job.bridge_run_id = str(uuid.uuid4())
        runs = self.app.apps[harness].runs
        self.addCleanup(self.app.apps[harness].cards.finalize_trace, ctx, job)
        backend = runs.harness.spec.name
        callbacks = SimpleNamespace(
            session=lambda sid: None,
            control=lambda c: None,
            process=lambda p: None,
            event=lambda *a, **kw: None,
            verified_reply=lambda r: observe_verified_reply(ctx, job, backend, r),
        )
        return ctx, runs, job, backend, callbacks

    @staticmethod
    def _replying_run(starts, models, backend, failing):
        """A backend run using ReplyState: honors START_GENERATION, revokes once on startup, then fails or replies."""
        def run(req):
            state = ReplyState({**req.context.options, "harness_id": backend, "harness_label": "Codex"},
                               req.inputs.run_id, req.publish)
            starts.append(state.generation)
            models.append(req.context.model)
            state.invalidate()
            code = failing(len(starts))
            if code is not None:
                return state.finish(f"failed:{code}", f"sid-{len(starts)}", "failed", code,
                                    identity=False, cleanup=True, session_untouched=True)
            sid = f"sid-{len(starts)}"
            state.preserve(sid, ("app-server", sid, state.run_id), ("final:" + state.run_id,), "已成功回答")
            return state.finish("已成功回答", sid, "completed", "", identity=True, cleanup=True)
        return run

    def test_in_turn_failover_after_initial_revocation_syncs_reply_state_generation(self):
        # Attempt 1 revokes at startup (advancing verified-results generation to 2) then hits rate_limited;
        # in-turn failover keeps bridge_run_id, syncs START_GENERATION=2, and saves attempt 2 cleanly without storage_failed.
        ctx, runs, job, backend, callbacks = self._saving_job(31, harness="codex")
        original_run_id = job.bridge_run_id
        starts, models = [], []
        run = self._replying_run(starts, models, backend, failing=lambda n: "rate_limited" if n == 1 else None)
        with mock.patch.object(runs.harness.backend, "run", side_effect=run), \
                mock.patch("covey.app.runs.stop_task_leftovers"):
            res = runs._run(ctx, job, None, None, callbacks, "hello", "", ())

        self.assertEqual(models, ["trial/opus", "ny/opus"])
        self.assertEqual(starts, [1, 2])
        self.assertEqual(job.bridge_run_id, original_run_id)
        self.assertFalse(res.is_error, res.text)
        self.assertEqual(res.text, "已成功回答")
        self.assertIsNotNone(res.public_reply)
        self.assertEqual(res.public_reply.generation, 3)
        self.assertTrue(authorize_verified_reply(ctx, job, backend, res.public_reply, res.outcome))

    def test_second_run_of_same_job_on_same_bridge_run_id_syncs_generation(self):
        # A second Runs._run() of the same job under the same bridge_run_id (e.g. fresh-session rerun)
        # starts from the generation the first run left on disk instead of resetting to 1 and hitting storage_failed.
        ctx, runs, job, backend, callbacks = self._saving_job(32, harness="codex")
        starts, models = [], []
        run = self._replying_run(starts, models, backend, failing=lambda n: "root_failed" if n == 1 else None)
        with mock.patch.object(runs.harness.backend, "run", side_effect=run), \
                mock.patch("covey.app.runs.stop_task_leftovers"):
            first = runs._run(ctx, job, "old-sid", None, callbacks, "hello", "", ())
            self.assertTrue(first.is_error)
            job.verified_reply, job.verified_result_key = None, ""
            second = runs._run(ctx, job, None, None, callbacks, "hello", "", ())

        self.assertEqual(starts, [1, 2])
        self.assertFalse(second.is_error, second.text)
        self.assertEqual(second.public_reply.generation, 3)
        self.assertTrue(authorize_verified_reply(ctx, job, backend, second.public_reply, second.outcome))

    def test_claude_reply_state_honors_start_generation_across_failover_and_rerun(self):
        # ClaudeReplyState does not inherit ReplyState; it must also start from START_GENERATION rather than hardcoding 1.
        ctx, runs, job, backend, callbacks = self._saving_job(33, harness="claude")
        direct_ctx = dataclasses.replace(ctx, options={**ctx.options, "reply_generation": 4})
        direct = ClaudeReplyState(direct_ctx, run_id=job.bridge_run_id)
        self.assertEqual(direct.generation, 4)

        starts, models = [], []
        sid_2 = "22222222-2222-4222-8222-222222222222"

        def claude_run(req):
            state = ClaudeReplyState(req.context, req.session_id, run_id=req.inputs.run_id, publish=req.publish)
            starts.append(state.generation)
            models.append(req.context.model)
            if len(starts) == 1:
                state.invalidate()
                return state.finish(1, cleanup=True, failure=("failed", "server_fault"), session_untouched=True)
            state.submit("in-1")
            state.accept({"type": "system", "subtype": "init", "session_id": sid_2})
            state.accept({"type": "user", "uuid": "in-1", "session_id": sid_2})
            state.accept({
                "type": "assistant",
                "uuid": "msg-1",
                "session_id": sid_2,
                "message": {"content": [{"type": "text", "text": "Claude 切线成功"}]},
            })
            state.accept({
                "type": "result",
                "subtype": "success",
                "uuid": "res-1",
                "session_id": sid_2,
                "is_error": False,
                "result": "Claude 切线成功",
                "stop_reason": "end_turn",
            })
            state.accept({"type": "system", "subtype": "session_state_changed", "state": "idle", "session_id": sid_2})
            return state.finish(0, cleanup=True)

        with mock.patch.object(runs.harness.backend, "run", side_effect=claude_run), \
                mock.patch("covey.app.runs.stop_task_leftovers"):
            res = runs._run(ctx, job, None, None, callbacks, "hello", "", ())

        self.assertEqual(models, ["trial/opus", "ny/opus"])
        self.assertEqual(starts, [1, 2])
        self.assertFalse(res.is_error, res.text)
        self.assertEqual(res.text, "Claude 切线成功")
        self.assertIsNotNone(res.public_reply)
        self.assertEqual(res.public_reply.generation, 2)
        self.assertTrue(authorize_verified_reply(ctx, job, backend, res.public_reply, res.outcome))

    def test_failover_stops_when_saved_generation_unreadable(self):
        # When the saved-result index cannot be read (corrupt or mismatched run_id), failover must not run
        # into a guaranteed storage_failed; the original attempt's failure stands.
        ctx, runs, job, backend, callbacks = self._saving_job(34, harness="codex")
        index_name = "index-" + hashlib.sha256(job_key(job.message_id, job.job_id).encode()).hexdigest() + ".json"
        index_path = ctx.state_dir / "verified-results" / index_name
        calls = []

        def run(req):
            calls.append(req.context.model)
            # Simulate an unreadable/mismatched index on disk when attempt 1 fails without setting verified_result_key.
            write_private_text(index_path, json.dumps({"result_key": "0" * 64, "generation": 2, "run_id": "other-run"}))
            outcome = ExecutionOutcome("failed", "rate_limited", cleanup_confirmed=True,
                                       protection_confirmed=True, session_untouched=True)
            return state_result_for(outcome)

        def state_result_for(outcome):
            from covey.core.harness import RunResult
            return RunResult(outcome.summary(), None, True, None, outcome)

        with mock.patch.object(runs.harness.backend, "run", side_effect=run), \
                mock.patch("covey.app.runs.stop_task_leftovers"):
            res = runs._run(ctx, job, None, None, callbacks, "hello", "", ())

        self.assertEqual(calls, ["trial/opus"])
        self.assertTrue(res.is_error)
        self.assertEqual(res.outcome.error_code, "rate_limited")

    def test_unsaved_reply_reports_failure_not_preserved_and_keeps_session_kept_wording(self):
        # A reply whose save was refused (storage_failed) is not a saved candidate: _settle_status must report
        # the failure text ("结果保存未完成"), never "公开回复仅已保全".
        ctx, _, job, backend, _ = self._saving_job(35, harness="codex")

        def refuse(reply):
            raise ValueError("公开回复与当前运行或周期不匹配")

        state = ReplyState({"harness_id": backend, "harness_label": "Codex"}, job.bridge_run_id, refuse)
        with self.assertRaises(state.error):
            state.preserve("sid-1", ("app-server", "sid-1", state.run_id), ("final:" + state.run_id,), "回答")
        result = state.finish("回答", "sid-1", "completed", "", identity=True, cleanup=True)
        self.assertIsNotNone(result.public_reply)
        self.assertEqual(result.outcome.error_code, "storage_failed")

        turn = TurnResult()
        _settle_status(turn, result, job, result.outcome, result.text, result.is_error)
        self.assertEqual(turn.status, "failed")
        self.assertNotIn("仅已保全", turn.final_text)
        self.assertNotIn("已保存", turn.final_text)
        self.assertIn("结果保存未完成", turn.final_text)

        # A candidate the store genuinely saved (job.verified_reply matches), whose turn failed before authorization,
        # still reports the preserved/held wording.
        job.verified_reply = result.public_reply
        turn_saved = TurnResult()
        _settle_status(turn_saved, result, job, result.outcome, result.text, result.is_error)
        self.assertIn("公开回复仅已保全", turn_saved.final_text)

        # Local session_kept wording on a failed turn without public_reply remains intact.
        kept_outcome = ExecutionOutcome("failed", "rate_limited", cleanup_confirmed=True, protection_confirmed=True)
        from covey.core.harness import RunResult
        kept_result = RunResult("rate limited", "sid-1", True, None, kept_outcome)
        turn_kept = TurnResult(session_kept=True)
        _settle_status(turn_kept, kept_result, job, kept_outcome, kept_result.text, True)
        self.assertEqual(turn_kept.final_text, kept_outcome.failure_reply("", kept=True))


if __name__ == "__main__":
    unittest.main()
