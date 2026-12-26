"""Tests for W52 codex exit-code-0 transport_error empirical root causes, safe classification and guardrails."""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import auto_retry, runs, sessions, turn_settle
from covey.backends.codex import appserver, rpc as codex_rpc, turn as codex_turn
from covey.core.harness import BridgeContext, ExecutionOutcome, HarnessCapabilities, RunCallbacks, RunInputs, RunRequest, RunResult
from covey.core.reply_state import START_GENERATION
from covey.core.trace import ToolTrace


class _DummyAppServer:
    """Minimal AppServer harness to unit-test AppServer.request JSON-RPC error capture without spawning a subprocess."""

    def __init__(self, response_row):
        self.lock = threading.RLock()
        self.counter = 0
        self.pending = {}
        self.error_lines = []
        self._response_row = response_row

    def send(self, row):
        rid = row["id"]
        waiter = self.pending[rid]
        waiter.put({"id": rid, **self._response_row})


class CodexTransportErrorTest(unittest.TestCase):
    def _ctx(self, state_dir: Path, model: str = "ark/gpt-6.2-sol") -> BridgeContext:
        return BridgeContext(
            profile="default",
            workspace_name="covey",
            default_workdir=state_dir,
            workdir=state_dir,
            state_dir=state_dir,
            history_path=state_dir / "history.jsonl",
            session_path=state_dir / "session.txt",
            sessions_dir=state_dir / "sessions",
            model=model,
            effort="high",
            timeout=60,
            backend_cmd=["codex"],
            skip_permissions=True,
            options={},
            topic_id="topic_test",
            reply_to_message_id="om_root",
        )

    def test_rpc_request_preserves_redacted_json_rpc_error_details(self):
        srv = _DummyAppServer({
            "error": {
                "code": -32000,
                "message": "thread-store conflict: thread thr_demo already has an active writer token=sk-secret1234567890",
            }
        })
        with self.assertRaises(codex_rpc.RpcError) as ctx_err:
            codex_rpc.AppServer.request(srv, "thread/resume", {"threadId": "thr_demo"}, timeout=5)
        err = ctx_err.exception
        self.assertEqual(err.code, "transport_error")
        self.assertEqual(err.rpc_code, -32000)
        self.assertEqual(err.rpc_method, "thread/resume")
        self.assertIn("thread-store conflict", err.rpc_message)
        self.assertNotIn("sk-secret1234567890", err.rpc_message)
        self.assertEqual(len(srv.error_lines), 1)
        self.assertIn("thread/resume RPC error (-32000)", srv.error_lines[0])
        self.assertNotIn("sk-secret1234567890", srv.error_lines[0])

    def test_open_thread_resume_conflict_fast_fails_without_open_delays_and_unblocks_pointer(self):
        # Covers W52 cases #10256/#10260 (active writer lock) and #11635/#11640/#11667 (provider mismatch).
        cases = (
            "thread-store conflict: thread thr_a already has an active writer",
            "Model provider mismatch: expected ark, got openai",
        )
        for msg in cases:
            with self.subTest(msg=msg), tempfile.TemporaryDirectory() as tmp:
                ctx = self._ctx(Path(tmp))
                seen = []
                open_calls = []

                class ConflictRpc:
                    thread_id = ""
                    turn_id = ""
                    turn_error = None
                    input_lock = threading.RLock()
                    accepting_input = False
                    control_error = False
                    cleanup_confirmed = True
                    error_lines = [f"thread/resume RPC error (-32000): {msg}"]
                    stderr_tail = []
                    process = SimpleNamespace(poll=lambda: 0)
                    no_questions = False

                    def close(self):
                        return True

                def fake_open(*_a, **_kw):
                    open_calls.append(1)
                    raise codex_rpc.RpcError(
                        f"Codex RPC 请求失败（thread/resume）: {msg}",
                        rpc_code=-32000,
                        rpc_message=msg,
                        rpc_method="thread/resume",
                    )

                req = RunRequest(
                    ctx, "hello", "thr_old_session", lambda *a: None,
                    RunCallbacks(session=lambda *a: None, process=lambda *a: None, control=lambda *a: None,
                                 event=lambda kind, data, _rpc=None: seen.append((kind, data))),
                    RunInputs(threading.Event(), ctx.state_dir / "cp.json", (), "run-1"),
                )
                with mock.patch.object(appserver, "AppServer", return_value=ConflictRpc()), \
                     mock.patch.object(appserver, "open_thread", side_effect=fake_open):
                    res = appserver.run_appserver(req, dict(os.environ))

                # Must fail fast on attempt 1 without burning OPEN_DELAYS
                self.assertEqual(len(open_calls), 1)
                self.assertTrue(res.is_error)
                self.assertEqual(res.outcome.error_code, "transport_error")
                # session_untouched must be False so turn_settle does not lock in the dead pointer
                self.assertFalse(res.outcome.session_untouched)
                self.assertEqual((res.limit or {}).get("codex_resume_conflict"), True)
                self.assertIn("RPC error", res.backend_said)
                failures = [data for kind, data in seen if kind == "backend_failure"]
                self.assertEqual(len(failures), 1)
                self.assertTrue(failures[0].get("resume_conflict"))
                self.assertEqual(failures[0].get("rpc_method"), "thread/resume")
                self.assertEqual(failures[0].get("rpc_code"), -32000)

    def test_classify_transport_failure_and_codex_failure_code_guardrails(self):
        # Transient clean transport error (0 side effects, 0 4xx/KEPT/policy/quota) -> server_fault
        self.assertEqual(
            codex_turn.classify_transport_failure(
                ["upstream 502 Bad Gateway"],
                stage="open",
                turn_sent=False,
                side_effect_seen=False,
                rpc_message="App Server connection closed",
            ),
            "server_fault",
        )
        # CONNECTION with httpStatusCode=0 -> server_fault (no HTTP response received)
        self.assertEqual(
            codex_turn.codex_failure_code({"message": "connection dropped", "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": 0}}}),
            "server_fault",
        )
        # W51 FEAT-023 KEPT guardrail: incomplete response / content_filter must NEVER become server_fault
        self.assertEqual(
            codex_turn.codex_failure_code({
                "message": "stream disconnected before completion: incomplete response due to content_filter",
                "codexErrorInfo": {"responseStreamDisconnected": {}},
            }),
            "root_failed",
        )
        self.assertEqual(
            codex_turn.classify_transport_failure(
                ["incomplete response blocked by content_filter"],
                stage="turn",
                turn_sent=True,
                side_effect_seen=False,
                rpc_message="stream closed",
            ),
            "root_failed",
        )
        # 4xx / bad request / quota / policy / auth / region guardrails: NEVER server_fault
        for text, expected in (
            ("HTTP 400 bad request invalid_argument", "transport_error"),
            ("HTTP 404 model endpoint not found", "transport_error"),
            ("HTTP 422 malformed payload", "transport_error"),
            ("Quota exceeded. Check your plan and billing details.", "quota_exhausted"),
            ("Invalid prompt: your prompt was flagged as potentially violating our usage policy.", "policy_refusal"),
            ("401 unauthorized invalid api key", "authentication_error"),
            ("region is not supported", "region_blocked"),
            ("thread-store conflict: already has an active writer", "transport_error"),
        ):
            with self.subTest(text=text):
                code = codex_turn.classify_transport_failure([text], stage="open", turn_sent=False, side_effect_seen=False)
                self.assertEqual(code, expected)
                self.assertNotEqual(code, "server_fault")

        # AGENTS rule 6 guardrail: side_effect_seen=True must NEVER reclassify transport drop as server_fault
        self.assertEqual(
            codex_turn.classify_transport_failure(
                ["connection reset by peer"],
                stage="turn",
                turn_sent=True,
                side_effect_seen=True,
                rpc_message="App Server connection closed",
            ),
            "transport_error",
        )

    def test_transient_zero_side_effect_rpc_error_becomes_server_fault_for_auto_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self._ctx(Path(tmp))

            class TransientRpc:
                thread_id = ""
                turn_id = ""
                turn_error = None
                input_lock = threading.RLock()
                accepting_input = False
                control_error = False
                cleanup_confirmed = True
                side_effect_seen = False
                input_ids = []
                user_requests = set()
                pause_for_question = ""
                error_lines = ["turn/start RPC error (-32000): connection reset by peer"]
                stderr_tail = []
                process = SimpleNamespace(poll=lambda: 0)
                no_questions = False

                def close(self):
                    return True

            req = RunRequest(
                ctx, "hello", None, lambda *a: None,
                RunCallbacks(session=lambda *a: None, process=lambda *a: None, control=lambda *a: None, event=lambda *a: None),
                RunInputs(threading.Event(), ctx.state_dir / "cp.json", (), "run-1"),
            )
            with mock.patch.object(appserver, "AppServer", return_value=TransientRpc()), \
                 mock.patch.object(
                     appserver, "open_thread",
                     side_effect=codex_rpc.RpcError(
                         "Codex RPC 请求失败（thread/start）: connection reset by peer",
                         rpc_code=-32000,
                         rpc_message="connection reset by peer",
                         rpc_method="thread/start",
                     ),
                 ):
                res = appserver.run_appserver(req, dict(os.environ))
            self.assertEqual(res.outcome.error_code, "server_fault")

            # Verify auto_retry.plan schedules SERVER_FAULT for this outcome
            harness = SimpleNamespace(
                name="codex",
                spec=SimpleNamespace(name="codex"),
                backend=SimpleNamespace(capabilities=lambda _ctx: HarnessCapabilities(fault_retry=True)),
            )
            job = SimpleNamespace(
                message_id="om_1",
                job_id=1,
                topic_id="topic_test",
                cancel_event=threading.Event(),
                tool_trace=ToolTrace(),
                auto_fault=0,
                auto_retry=0,
                auto_continue=0,
                auto_resume=0,
                auto_resource=0,
                auto_remote_relay=0,
                auto_timeout=0,
                timeout=0,
                model="gpt-6.3-astra",
                effort="high",
            )
            turn_obj = SimpleNamespace(outcome=res.outcome, verified_delivery=None, limit=None)
            with mock.patch.object(auto_retry, "find_job_record", return_value={}):
                planned = auto_retry.plan(harness, ctx, job, turn_obj, now=1000.0)
            self.assertIsNotNone(planned)
            self.assertEqual(planned.kind, auto_retry.SERVER_FAULT)

    def test_cross_provider_cooldown_fallback_records_owner_model_and_drops_on_return(self):
        # Covers W52 root cause B (#11635/#11640/#11667):
        # 1) ark/gpt-6.2-sol skips to openai gpt-6.3-astra and records owner model in <session>.model;
        # 2) while cooling down, a subsequent turn on gpt-6.3-astra can still resume that session;
        # 3) once cooldown expires and topic returns to ark/gpt-6.2-sol, Runs._run proactively drops the
        #    cross-provider session before open_thread instead of hitting thread/resume provider mismatch.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ctx = self._ctx(state_dir, model="ark/gpt-6.2-sol")
            ctx.session_path.write_text("thr_ark_healthy\n", encoding="utf-8")

            harness = SimpleNamespace(
                spec=SimpleNamespace(name="codex", session_pattern=mock.Mock(fullmatch=lambda s: bool(s))),
                backend=SimpleNamespace(),
            )
            logs = []
            runtime = SimpleNamespace(log=lambda msg: logs.append(msg), session_lock=threading.RLock())
            sess_mgr = sessions.Sessions(harness, runtime=runtime)

            # Turn 1 settled after temporary fallback to gpt-6.3-astra -> records session + owner model "gpt-6.3-astra"
            job1 = SimpleNamespace(
                job_id=11217,
                message_id="om_11217",
                topic_id="topic_test",
                model="gpt-6.3-astra",
                effort="high",
                bridge_run_id="run-11217",
                native_session_claims=set(),
                session_id="thr_openai_temp",
                session_dropped=True,
                session_dropped_untouched=True,
                verified_result_key="vrk-1",
            )
            candidate = SimpleNamespace(backend="codex", text="done")
            outcome = ExecutionOutcome("completed", "", identity_confirmed=True, cleanup_confirmed=True, protection_confirmed=True)
            result_obj = SimpleNamespace(session_id="thr_openai_temp", public_reply=candidate)
            turn_state = SimpleNamespace(
                allow_resume=True,
                session_finalized=False,
                session_kept=False,
                verified_delivery=None,
                verified_outcome=None,
            )
            orig_fin = sess_mgr.finalize_session_from_worker
            sess_mgr.finalize_session_from_worker = lambda *a, **kw: True
            sess_mgr.keeps = lambda *a, **kw: False
            rev, old_sid = sessions.capture_session_state(ctx.session_path, harness.spec.session_pattern)
            with mock.patch.object(turn_settle, "authorize_verified_reply", return_value=True):
                turn_settle._authorize_public_reply(
                    turn_state, result_obj, ctx, job1, outcome, "done",
                    sessions=sess_mgr, session_id=old_sid, revision=rev,
                )
            sess_mgr.finalize_session_from_worker = orig_fin
            self.assertEqual(sessions.read_session_model(ctx.session_path, "thr_openai_temp"), "gpt-6.3-astra")

            # Turn 3 (after cooldown expires): topic returns to ark/gpt-6.2-sol while pointer holds thr_openai_temp.
            # Runs._run must proactively drop thr_openai_temp before calling backend.run!
            seen_sids = []

            class FakeBackend:
                def run(self, req: RunRequest):
                    seen_sids.append((req.context.model, req.session_id))
                    out = ExecutionOutcome("completed", "", identity_confirmed=True,
                                           cleanup_confirmed=True, protection_confirmed=True)
                    return RunResult("ok", "thr_ark_fresh", False, None, out)

            harness2 = SimpleNamespace(spec=harness.spec, backend=FakeBackend())
            runner = runs.Runs(
                harness2,
                runtime=runtime,
                interaction=SimpleNamespace(structured_harness_event=lambda *a, **kw: None),
                cards=SimpleNamespace(),
                switch=SimpleNamespace(),
                forks=SimpleNamespace(),
                rewinds=SimpleNamespace(),
                compaction=SimpleNamespace(),
                questions=SimpleNamespace(),
                record_job_state=lambda *a, **kw: None,
            )
            runner._backend_refusal = lambda _ctx: None
            runner._at_saved_generation = lambda c, _j: c
            runner._leave_checkpoint_question = lambda *a, **kw: None
            runner._prompt = lambda live, job, sid: ("fresh-prompt", "rules", True, ())

            job3 = SimpleNamespace(
                job_id=11635,
                message_id="om_11635",
                topic_id="topic_test",
                model="ark/gpt-6.2-sol",
                effort="high",
                prompt_text="continue",
                user_text="continue",
                recovery_context=None,
                cancel_event=threading.Event(),
                interrupted=False,
                checkpoint_path=str(state_dir / "cp.json"),
                bridge_run_id="run-11635",
                tool_trace=ToolTrace(),
                verified_reply=None,
                native_question_deferred=False,
                native_session_claims={"thr_openai_temp"},
                session_id="thr_openai_temp",
                session_dropped=False,
                session_dropped_untouched=False,
                backend_retry={},
                lead_reuse_receipts=False,
            )
            live = runs._Live(ctx)
            with mock.patch.object(runs, "stop_task_leftovers"), \
                 mock.patch.object(runs, "finish_native_session"), \
                 mock.patch.object(runs.model_health, "is_cooling_down", return_value=(False, {})):
                res = runner._run(
                    ctx, job3, "thr_openai_temp", lambda *a: None,
                    RunCallbacks(session=lambda *a: None, process=lambda *a: None, control=lambda *a: None, event=lambda *a: None),
                    "resume-prompt", "rules", (), live=live,
                )
            self.assertFalse(res.is_error)
            self.assertEqual(seen_sids, [("ark/gpt-6.2-sol", None)])
            self.assertTrue(job3.session_dropped)
            self.assertTrue(any("cross-provider session drop" in m for m in logs))

    def test_runs_in_turn_rebuilds_clean_session_once_on_codex_resume_conflict(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ctx = self._ctx(state_dir, model="gpt-6.2-sol")
            calls = []
            prompt_reuses = []

            class FakeBackend:
                def run(self, req: RunRequest):
                    calls.append(req.session_id)
                    if req.session_id:
                        out = ExecutionOutcome("failed", "transport_error", cleanup_confirmed=True,
                                               protection_confirmed=True, session_untouched=False)
                        return RunResult("failed", req.session_id, True, None, out,
                                         limit={"codex_resume_conflict": True})
                    out = ExecutionOutcome("completed", "", identity_confirmed=True,
                                           cleanup_confirmed=True, protection_confirmed=True)
                    return RunResult("recovered", "thr_fresh_clean", False, None, out)

            harness = SimpleNamespace(
                spec=SimpleNamespace(name="codex", session_pattern=mock.Mock(fullmatch=lambda s: bool(s))),
                backend=FakeBackend(),
            )
            logs = []
            runner = runs.Runs(
                harness,
                runtime=SimpleNamespace(log=lambda msg: logs.append(msg)),
                interaction=SimpleNamespace(structured_harness_event=lambda *a, **kw: None),
                cards=SimpleNamespace(),
                switch=SimpleNamespace(),
                forks=SimpleNamespace(),
                rewinds=SimpleNamespace(),
                compaction=SimpleNamespace(),
                questions=SimpleNamespace(),
                record_job_state=lambda *a, **kw: None,
            )
            runner._backend_refusal = lambda _ctx: None
            runner._at_saved_generation = lambda c, _j: c if START_GENERATION in c.options else (
                c.__class__(**{**c.__dict__, "options": {**c.options, START_GENERATION: 1}})
            )
            runner._bridge_note = lambda *a, **kw: None
            runner._leave_checkpoint_question = lambda *a, **kw: None

            def fake_prompt(live, job, sid):
                prompt_reuses.append((sid, getattr(job, "lead_reuse_receipts", False)))
                return "rebuilt-prompt", "rules", True, ()

            runner._prompt = fake_prompt

            job = SimpleNamespace(
                job_id=10256,
                message_id="om_10256",
                topic_id="topic_lead",
                model="gpt-6.2-sol",
                effort="high",
                prompt_text="check status",
                user_text="check status",
                recovery_context=None,
                cancel_event=threading.Event(),
                interrupted=False,
                checkpoint_path=str(state_dir / "cp.json"),
                bridge_run_id="run-10256",
                tool_trace=ToolTrace(),
                verified_reply=None,
                native_question_deferred=False,
                native_session_claims={"thr_locked"},
                session_id="thr_locked",
                session_dropped=False,
                session_dropped_untouched=False,
                backend_retry={},
                lead_reuse_receipts=False,
            )
            live = runs._Live(ctx)
            with mock.patch.object(runs, "stop_task_leftovers"), \
                 mock.patch.object(runs, "finish_native_session"), \
                 mock.patch.object(runs, "run_began", return_value=False), \
                 mock.patch.object(runs.model_health, "is_cooling_down", return_value=(False, {})):
                res = runner._run(
                    ctx, job, "thr_locked", lambda *a: None,
                    RunCallbacks(session=lambda *a: None, process=lambda *a: None, control=lambda *a: None, event=lambda *a: None),
                    "initial-prompt", "rules", (), live=live,
                )

            self.assertEqual(calls, ["thr_locked", None])
            self.assertFalse(res.is_error)
            self.assertEqual(res.session_id, "thr_fresh_clean")
            self.assertEqual(prompt_reuses, [(None, True)])
            self.assertFalse(job.lead_reuse_receipts)  # Restored cleanly in finally
            self.assertTrue(any("codex resume conflict rebuild" in m for m in logs))

    def test_t386_stream_cut_and_rule6_transport_guardrails_aligned(self):
        rpc = SimpleNamespace(
            side_effect_seen=False,
            input_lock=threading.RLock(),
            input_ids=[],
            user_requests=set(),
            control_error=False,
            pause_for_question="",
            process=SimpleNamespace(poll=lambda: None),
            turn_error={"message": "reading openai's stream failed: unexpected eof"},
        )
        self.assertTrue(codex_turn.can_continue_stream_cut(rpc, "failed", "server_fault"))
        self.assertEqual(
            codex_turn.classify_transport_failure(
                ["reading openai's stream failed: unexpected eof"],
                stage="turn",
                turn_sent=True,
                side_effect_seen=False,
            ),
            "server_fault",
        )
        rpc.side_effect_seen = True
        self.assertFalse(codex_turn.can_continue_stream_cut(rpc, "failed", "server_fault"))
        self.assertEqual(
            codex_turn.classify_transport_failure(
                ["reading openai's stream failed: unexpected eof"],
                stage="turn",
                turn_sent=True,
                side_effect_seen=True,
            ),
            "transport_error",
        )
        rpc.side_effect_seen = False
        rpc.input_ids.append("steer:1")
        self.assertFalse(codex_turn.can_continue_stream_cut(rpc, "failed", "server_fault"))


if __name__ == "__main__":
    unittest.main()
