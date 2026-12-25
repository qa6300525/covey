"""A turn the owner stopped or a rate limit ended keeps its native session on a Harness that resumes one
(``resume_interrupted``, app/sessions.py keeps); every other unfinished turn blocks it as before."""
from __future__ import annotations

import contextlib
import dataclasses
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]

import covey.app.sessions as sessions
import covey.core.session_guard as guards
from covey.app.sessions import Sessions
from covey.backends.claude.bridge import CLAUDE_SPEC
from covey.backends.claude.sessions import ClaudeSessionStore
from covey.core.harness import BackendRuntime, HarnessCapabilities, JobCancelled, RunResult, for_device
from covey.core.jobs import BridgeReplyJob, find_job_record, topic_job_records
from covey.core.result import KEPT, NOTICE, NOTICE_KEPT, RECOVERY, ExecutionOutcome, VerifiedRootReply
from covey.core.session_state import capture_session_state
from support import make_context
from support.fake_lark import MemoryTransport, install_card_transport
from support.sessions import write_session_id
from support.world import harness_app
from support.worker_seams import leave_out_side_work

OLD = "11111111-1111-4111-8111-111111111111"
NEW = "22222222-2222-4222-8222-222222222222"
RUN = "33333333-3333-4333-8333-333333333333"
POLICY = {"kind": "refusal", "category": "cyber", "source_model": "m", "target_model": "", "scope": "main",
          "child_id": "", "response_id": "", "evidence": "refusal_stop"}


class ScriptedBackend(BackendRuntime):
    """Runs ``script(request)`` as the turn; declares ``resume_interrupted`` unless told not to."""

    def __init__(self, script, *, resumes=True):
        self.script, self.resumes = script, resumes

    def capabilities(self, ctx):
        return for_device(HarnessCapabilities(resume_interrupted=self.resumes), ctx)

    def run(self, request):
        return self.script(request)

    def prompt_runtime_note(self, ctx) -> str:
        return ""


class WorkerKeepsTests(unittest.TestCase):
    def turn(self, script, *, old_sid=OLD, resumes=True, by="web"):
        """Run one job through the shared worker; ``script(request, job)`` is the backend's turn."""
        temporary = tempfile.TemporaryDirectory(prefix="session-kept-")
        self.addCleanup(temporary.cleanup)
        ctx = dataclasses.replace(make_context(Path(temporary.name)), topic_id="kept-topic", reply_to_message_id="om-kept")
        ctx.state_dir.mkdir(mode=0o700, exist_ok=True)
        if old_sid:
            write_session_id(ctx.session_path, old_sid)
        job = BridgeReplyJob(job_id=7, user_text="Synthetic stopped work", chat_id="chat-kept", message_id="om-kept-job",
                             topic_id=ctx.topic_id, reply_to_message_id=ctx.reply_to_message_id, timeout=0,
                             model=ctx.model, effort=ctx.effort, model_settings_snapshot=True, progress=None)
        job.cancel_requested_by = by
        app = harness_app(CLAUDE_SPEC, ScriptedBackend(lambda request: script(request, job), resumes=resumes),
                          ClaudeSessionStore())
        app.runtime.log_sink = mock.Mock()
        with contextlib.ExitStack() as stack:
            tx = self.tx = MemoryTransport(card_ok=False, text_ok=True, file_ok=True)
            app.messenger.send_message, app.artifacts.send_result_file = tx.send_text, tx.send_file
            app.cards.streaming = False
            app.cards.finish_result_controls = mock.Mock()
            app.cards.stream = dataclasses.replace(app.cards.stream, card_limit=20000, replacement_limit=0,
                                                   send_text_message=tx.send_text)
            install_card_transport(stack, tx)
            leave_out_side_work(stack)
            app.process_reply_job(job, ctx)
        return ctx, app, job, find_job_record(ctx.state_dir, job.message_id)

    def assert_kept(self, ctx, app, sid, record):
        self.assertEqual(app.sessions.read_session_id(ctx.session_path), sid)
        self.assertFalse(guards._path(ctx, CLAUDE_SPEC.name, sid).exists())
        self.assertEqual(app.sessions.capture_session(ctx)[1], sid)
        self.assertIs(record.get("session_kept"), True)
        self.assertIs(record.get("native_resume_allowed"), False)

    def assert_blocked(self, ctx, app, sid, record):
        self.assertIsNone(app.sessions.read_session_id(ctx.session_path))
        self.assertTrue(guards.session_is_blocked(ctx, CLAUDE_SPEC.name, sid))
        self.assertNotIn("session_kept", record)

    @staticmethod
    def stopped(sid):
        def script(request, job):
            request.callbacks.session(sid)
            job.cancel_event.set()
            raise JobCancelled("任务已停止")
        return script

    def test_native_compaction_timeout_keeps_session_without_authorizing_reply(self):
        def script(request, job):
            request.callbacks.session(OLD)
            outcome = ExecutionOutcome("failed", "claude_compaction_timeout", True, True, True)
            return RunResult("PRIVATE_PARTIAL", OLD, True, outcome=outcome)

        ctx, app, _, record = self.turn(script, by="")
        self.assertEqual(record["status"], "failed")
        self.assert_kept(ctx, app, OLD, record)
        self.assertIn("轮内压缩超时", record["final_text"])
        self.assertIn("原会话已保留", record["final_text"])
        self.assertNotIn("PRIVATE_PARTIAL", record["final_text"])

    def test_native_compaction_timeout_with_unconfirmed_cleanup_blocks_session(self):
        def script(request, job):
            request.callbacks.session(OLD)
            outcome = ExecutionOutcome("failed", "claude_compaction_timeout", True, False, True)
            return RunResult("PRIVATE_PARTIAL", OLD, True, outcome=outcome)

        ctx, app, _, record = self.turn(script, by="")
        self.assert_blocked(ctx, app, OLD, record)

    def test_an_owner_stop_without_a_reply_keeps_the_session(self):
        ctx, app, job, record = self.turn(self.stopped(OLD))
        self.assertEqual(record["status"], "cancelled")
        self.assert_kept(ctx, app, OLD, record)
        self.assertIn(KEPT, record["final_text"])
        self.assertIn("接着原来的会话", record["final_text"])

    def test_a_session_the_stopped_turn_started_becomes_the_pointer(self):
        ctx, app, job, record = self.turn(self.stopped(NEW), old_sid=None)
        self.assert_kept(ctx, app, NEW, record)

    def test_a_stop_with_the_last_complete_reply_sends_it_and_keeps_the_session(self):
        def script(request, job):
            request.callbacks.session(OLD)
            reply = VerifiedRootReply("claude", request.inputs.run_id, OLD, ("synthetic-user",), ("synthetic-message",),
                                      "Synthetic last complete reply")
            request.callbacks.verified_reply(reply)
            job.cancel_event.set()
            outcome = ExecutionOutcome("cancelled", "cancelled", identity_confirmed=True, cleanup_confirmed=True,
                                       protection_confirmed=True, reply_fingerprint=reply.fingerprint)
            return RunResult(reply.text, OLD, public_reply=reply, outcome=outcome)
        ctx, app, job, record = self.turn(script)
        self.assertIs(record["verified_reply_authorized"], True)
        self.assertIn("Synthetic last complete reply", record["final_text"])
        self.assert_kept(ctx, app, OLD, record)
        # The line before it says what happens now (c2): before, it said a new session would start.
        sent = "\n".join(str(event[1]) for event in self.tx.events if event[0] in ("body_text", "body_card", "body_file"))
        self.assertIn(NOTICE_KEPT["cancelled"], sent)
        self.assertNotIn("新会话", sent)

    @staticmethod
    def failed(code, sid=OLD, policy=None):
        def script(request, job):
            request.callbacks.session(sid)
            outcome = ExecutionOutcome("failed" if policy is None else "cancelled", code, identity_confirmed=True,
                                       cleanup_confirmed=True, protection_confirmed=True, policy_event=policy)
            return RunResult("Synthetic failure", sid, is_error=True, outcome=outcome)
        return script

    def test_a_rate_limit_keeps_the_session_and_says_so(self):
        for code in ("rate_limited", "server_fault"):
            with self.subTest(code):
                ctx, app, job, record = self.turn(self.failed(code))
                self.assertEqual(record["status"], "failed")
                self.assert_kept(ctx, app, OLD, record)
                self.assertIn("接着原来的会话", record["final_text"])
                self.assertNotIn("会开一个新会话", record["final_text"])

    def test_other_unfinished_turns_block_the_session_as_before(self):
        cases = {
            "no capability": dict(script=self.stopped(OLD), resumes=False),
            "root_failed": dict(script=self.failed("root_failed")),
            "policy": dict(script=self.failed("policy_refusal", policy=POLICY)),
            "recall": dict(script=self.stopped(OLD), by="recall"),
            "rate limit without capability": dict(script=self.failed("rate_limited"), resumes=False),
            "server fault without capability": dict(script=self.failed("server_fault"), resumes=False),
        }
        for name, case in cases.items():
            with self.subTest(name):
                ctx, app, job, record = self.turn(case.pop("script"), **case)
                self.assert_blocked(ctx, app, OLD, record)
                if name == "rate limit without capability":
                    self.assertIn("会开一个新会话", record["final_text"])

    def test_two_root_sessions_block_both(self):
        def script(request, job):
            request.callbacks.session(NEW)
            job.cancel_event.set()
            raise JobCancelled("任务已停止")
        ctx, app, job, record = self.turn(script)  # The pointer's OLD and the turn's NEW.
        self.assertIsNone(app.sessions.read_session_id(ctx.session_path))
        self.assertTrue(guards.session_is_blocked(ctx, CLAUDE_SPEC.name, NEW))
        self.assertNotIn("session_kept", record)
        self.assertNotIn(KEPT, record["final_text"])

    def test_a_sigterm_to_the_runner_is_not_kept(self):
        def script(request, job):
            request.callbacks.session(OLD)
            job.cancel_event.set()
            job.interrupted = True
            raise JobCancelled("任务进程收到 SIGTERM")
        ctx, app, job, record = self.turn(script)
        self.assertIsNone(app.sessions.read_session_id(ctx.session_path))
        self.assertTrue(guards.session_is_blocked(ctx, CLAUDE_SPEC.name, OLD))
        self.assertNotIn("session_kept", record)

    def test_a_guard_that_does_not_release_falls_back_to_blocking(self):
        original = guards.finish_native_session

        def finish(ctx, backend, sid, run_id, allow_resume):
            return False if allow_resume else original(ctx, backend, sid, run_id, allow_resume)
        for script in (self.stopped(OLD), self.failed("rate_limited")):
            with self.subTest(script=script), mock.patch.object(sessions, "finish_native_session", side_effect=finish):
                ctx, app, job, record = self.turn(script)
                self.assert_blocked(ctx, app, OLD, record)
                self.assertNotIn(KEPT, record["final_text"])


class KeepsConditionTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="session-keeps-")
        self.addCleanup(temporary.cleanup)
        self.ctx = make_context(Path(temporary.name))
        self.ctx.state_dir.mkdir(mode=0o700, exist_ok=True)
        self.backend = ScriptedBackend(None)
        harness = SimpleNamespace(spec=CLAUDE_SPEC, backend=self.backend)
        self.sessions = Sessions(harness, runtime=SimpleNamespace(session_lock=threading.RLock(), log=lambda _: None))

    def job(self, **fields):
        job = SimpleNamespace(interrupted=False, native_question_deferred=False, cancel_event=threading.Event(),
                              cancel_requested_by="card", native_session_claims={OLD}, bridge_run_id=RUN)
        for name, value in fields.items():
            setattr(job, name, value)
        return job

    def stopped(self, **fields):
        job = self.job(**fields)
        job.cancel_event.set()
        return job

    def test_conditions(self):
        limited = ExecutionOutcome("failed", "rate_limited")
        for by in ("card", "word", "web", "project"):
            self.assertTrue(self.sessions.keeps(self.ctx, self.stopped(cancel_requested_by=by), None, OLD, OLD), by)
        for code in ("rate_limited", "server_fault"):
            self.assertTrue(self.sessions.keeps(self.ctx, self.job(), ExecutionOutcome("failed", code), OLD, OLD), code)
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(cancel_requested_by="recall"), None, OLD, OLD))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(cancel_requested_by="guard"), None, OLD, OLD))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(interrupted=True), None, OLD, OLD))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(native_question_deferred=True), None, OLD, OLD))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(), ExecutionOutcome(
            "cancelled", "policy_refusal", policy_event=POLICY), OLD, OLD))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(native_session_claims={OLD, NEW}), None, OLD, NEW))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(native_session_claims=set()), None, OLD, NEW))
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(native_session_claims=set()), None, None, None))
        for code in ("root_failed", "quota_exhausted", "timeout"):
            self.assertFalse(self.sessions.keeps(self.ctx, self.job(), ExecutionOutcome("failed", code), OLD, OLD), code)
        self.assertFalse(self.sessions.keeps(self.ctx, self.job(), None, OLD, OLD))
        self.backend.resumes = False
        self.assertFalse(self.sessions.keeps(self.ctx, self.stopped(), None, OLD, OLD))
        self.assertFalse(self.sessions.keeps(self.ctx, self.job(), limited, OLD, OLD))

    def test_a_device_turn_is_not_kept(self):
        ctx = dataclasses.replace(self.ctx, device="laptop")
        self.assertFalse(self.sessions.keeps(ctx, self.stopped(), None, OLD, OLD))

    def test_keep_records_a_new_session_and_leaves_the_old_pointer(self):
        revision, _ = capture_session_state(self.ctx.session_path, CLAUDE_SPEC.session_pattern)
        job = self.stopped(native_session_claims=set())
        self.assertTrue(self.sessions.keep_session_from_worker(self.ctx, job, None, NEW, revision))
        self.assertEqual(self.sessions.read_session_id(self.ctx.session_path), NEW)
        self.assertFalse(guards.session_is_blocked(self.ctx, CLAUDE_SPEC.name, NEW))
        write_session_id(self.ctx.session_path, OLD)
        revision, _ = capture_session_state(self.ctx.session_path, CLAUDE_SPEC.session_pattern)
        job = self.stopped()
        guards.claim_native_session(self.ctx, CLAUDE_SPEC.name, OLD, RUN)
        self.assertTrue(self.sessions.keep_session_from_worker(self.ctx, job, OLD, OLD, revision))
        self.assertEqual(capture_session_state(self.ctx.session_path, CLAUDE_SPEC.session_pattern), (revision, OLD))
        self.assertFalse(self.sessions.keep_session_from_worker(self.ctx, self.stopped(native_session_claims={OLD, NEW}),
                                                                OLD, NEW, revision))

    def test_policy_evidence_on_the_guard_refuses_the_keep(self):
        guards.claim_native_session(self.ctx, CLAUDE_SPEC.name, OLD, RUN)
        guards.block_policy_session(self.ctx, CLAUDE_SPEC.name, OLD, "evidence")
        self.assertFalse(self.sessions.keep_session_from_worker(self.ctx, self.stopped(), OLD, OLD, 0))
        self.assertTrue(guards.session_is_blocked(self.ctx, CLAUDE_SPEC.name, OLD))


class KeptWordsTests(unittest.TestCase):
    def test_texts(self):
        limited = ExecutionOutcome("failed", "rate_limited")
        self.assertIn(RECOVERY["rate_limited"], limited.failure_reply())
        self.assertNotIn("新会话", limited.failure_reply(kept=True))
        self.assertIn("接着原来的会话", limited.failure_reply(kept=True))
        self.assertEqual(ExecutionOutcome("failed", "root_failed").failure_reply(kept=True),
                         ExecutionOutcome("failed", "root_failed").failure_reply())
        stopped = ExecutionOutcome("cancelled", "cancelled")
        self.assertTrue(stopped.notice().endswith(NOTICE["cancelled"]))
        self.assertTrue(stopped.notice(kept=True).endswith(NOTICE_KEPT["cancelled"]))


class SettledMarkerTests(unittest.TestCase):
    def test_session_kept_counts_as_settled(self):
        from covey.app import session_recovery, switch_handoff
        from support.records import write_job
        for kept in (True, False):
            with self.subTest(kept=kept), tempfile.TemporaryDirectory(prefix="session-kept-marker-") as root:
                ctx = dataclasses.replace(make_context(Path(root)), topic_id="t" * 32)
                ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
                write_job(ctx.state_dir, "om1", job_id=1, topic_id=ctx.topic_id, chat_id="oc", backend="claude",
                          status="cancelled", session_id=OLD, binding_revision=2, native_resume_allowed=False,
                          **({"session_kept": True} if kept else {}))
                self.assertEqual(len(topic_job_records(ctx.state_dir, ctx.topic_id)), 1)
                self.assertIs(switch_handoff.settled(ctx, 2), kept)
                self.assertIs(session_recovery._marker_settled(ctx, 0.0), kept)


if __name__ == "__main__":
    unittest.main()
