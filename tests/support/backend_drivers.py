"""One driver per live backend for the shared contract in ``test_backend_contract.py``.

A driver builds a real BridgeApp of its backend. Only the model boundary (the
Codex App Server RPC, a scripted Claude, dsh or agy child process; an enabled
extension's Harness its own, ``extension_drivers``), Git discovery and the Feishu
transport are simulated; the production adapter builds every result. A scenario
says what the one turn does:

- ``complete``: a verified reply and a clean finish;
- ``partial``: a verified reply, then the turn fails (Codex: a terminal callback
  fault, Claude: a child failing late);
- ``failed``: text appears but the turn fails before it is verified;
- ``stopped``: a verified reply, then 停止 before the turn has ended (the job's cancel event set as the candidate is
  saved): the turn ends cancelled with its reply kept (core/reply_state.py ``finish``). This is the partial reply of
  dsh, agy and acp: they verify a reply only once their process has exited cleanly, so no failure can follow it there.

``driver.run(case, scenario)`` is a context manager yielding a namespace with
``app``, ``ctx``, ``job``, ``tx`` (an OutboundTransport, failing until a test sets
``tx.ok``), ``body`` (the verified reply), ``secrets`` (texts that must never be
sent), ``backend_run``/``authorize``/``cas``/``finalize_session`` (wrapping mocks),
``candidates`` (the record as each verified candidate was observed) and, after
``process()``, ``sid`` (the native session of the turn).
"""
from __future__ import annotations

import contextlib
import dataclasses
import importlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import FIXTURES, make_context
from support.fake_backends import CLAUDE_JSONL, OTHER, SID, TURN, FakeRpc, agent, codex_context, finished, turn, codex_server
from support.worker_seams import leave_out_side_work
from support.fake_lark import OutboundTransport, install_card_transport
from support.sessions import write_session_id
from support.world import harness_app
from covey.app.harnesses import components
from covey.core.jobs import BridgeReplyJob, find_job_record
from covey.core.session_guard import session_is_blocked
from covey.core.state import write_private_text
from covey.backends.gateway import connection
from covey.core import extensions
from support import acme as acme_gateway

QUESTION = "Synthetic checkpoint question; a partial run must never publish it."
ERROR_SECRET = "PRIVATE_BACKEND_ERROR_SENTINEL"


class Driver:
    name = ""
    scenarios = ("complete", "partial", "failed")
    sid = SID
    other_sid = OTHER

    def __repr__(self):
        return self.name

    @contextlib.contextmanager
    def run(self, case, scenario, *, resume=True, send_ok=False, on_candidate=None):
        with contextlib.ExitStack() as stack:
            root = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix=self.name + "-contract-")))
            run = SimpleNamespace(driver=self, case=case, scenario=scenario, resume=resume, root=root,
                                  stack=stack, tx=OutboundTransport(ok=send_ok), candidates=[], secrets=[])
            run.ctx = dataclasses.replace(self.context(run), topic_id="topic-contract",
                                          reply_to_message_id="om-root")
            run.ctx.state_dir.mkdir(mode=0o700, exist_ok=True)
            spec, backend, store = components(self.name)
            run.app = app = harness_app(spec, backend, store)
            app.runtime.log_sink = mock.Mock()
            app.messenger.send_message = run.tx.send_text
            app.artifacts.send_result_file = run.tx.send_file
            app.cards.stream = dataclasses.replace(app.cards.stream, send_text_message=run.tx.send_text)
            install_card_transport(stack, run.tx)
            # The workspace is not Git: the real diff code runs, its one Git call answers so.
            stack.enter_context(mock.patch("covey.core.diff._run_git",
                                           return_value=SimpleNamespace(returncode=1, stdout="", stderr="")))
            leave_out_side_work(stack, diff=False, closing=False)
            if resume:
                self.seed_session(run)
            self.install(run)
            run.job = BridgeReplyJob(job_id=7, user_text="Produce the synthetic public result.",
                                     chat_id="chat-contract", message_id="om-contract", topic_id=run.ctx.topic_id,
                                     reply_to_message_id=run.ctx.reply_to_message_id, timeout=run.ctx.timeout,
                                     model=run.ctx.model, effort=run.ctx.effort, model_settings_snapshot=True,
                                     progress=None)
            wrap = lambda owner, name: stack.enter_context(  # noqa: E731
                mock.patch.object(owner, name, wraps=getattr(owner, name)))
            run.backend_run = wrap(backend, "run")
            run.defer_question = wrap(app.questions, "defer_checkpoint_question")
            run.deliver_question = wrap(app.questions, "deliver_checkpoint_questions")
            run.finalize_session = wrap(app.sessions, "finalize_session_from_worker")
            import covey.core.saved_results as saved
            import covey.app.turns.sessions as sessions
            run.cas = wrap(sessions, "compare_and_set_session")
            run.authorize = stack.enter_context(mock.patch("covey.app.turns.turn_settle.authorize_verified_reply",
                                                           wraps=saved.authorize_verified_reply))
            original_observe = saved.observe_verified_reply

            def observe(context, job, backend_name, reply):
                result = original_observe(context, job, backend_name, reply)
                if reply is not None:
                    record = find_job_record(run.ctx.state_dir, job.message_id)
                    run.candidates.append({"state": record.get("verified_reply_state"),
                                           "authorized": record.get("verified_reply_authorized"),
                                           "sid_blocked": session_is_blocked(context, self.name, reply.session_id)})
                    if scenario == "stopped":
                        run.job.cancel_event.set()  # The owner pressed 停止 just as the reply was verified.
                    if on_candidate is not None:
                        on_candidate(run)
                return result

            stack.enter_context(mock.patch("covey.app.turns.runs.observe_verified_reply", side_effect=observe))
            run.process = lambda: self.process(run)
            yield run

    def process(self, run):
        run.app.process_reply_job(run.job, run.ctx)
        record = find_job_record(run.ctx.state_dir, run.job.message_id)
        run.case.assertIsInstance(record, dict)
        run.case.assertEqual(run.backend_run.call_count, 1)
        request = run.backend_run.call_args.args[0]
        run.sid = self.turn_session(run)
        run.case.assertEqual(request.session_id, run.sid if run.resume else None)
        run.case.assertEqual(request.inputs.run_id, run.job.bridge_run_id)
        self.check_boundary(run, record)
        return record

    # Per backend.
    def context(self, run):
        raise NotImplementedError

    def seed_session(self, run):
        write_session_id(run.ctx.session_path, self.sid)

    def install(self, run):
        """Script the model boundary for ``run.scenario``; set ``run.body`` and ``run.secrets``."""
        raise NotImplementedError

    def turn_session(self, run):
        return self.sid

    def check_boundary(self, run, record):
        """What the backend's own boundary saw (one process, one turn ...)."""

    def check_sealed(self, run):
        """Backend-specific proof that a sealed session cannot be resumed."""

    def next_turn(self, run):
        """The topic's next turn after ``run``'s, its pointer put back at the sealed session first (as a writer that
        missed the seal would): what the native boundary is then asked is each core driver's ``check_sealed``."""
        write_session_id(run.ctx.session_path, run.sid)
        job = BridgeReplyJob(job_id=8, user_text="Go on.", chat_id="chat-contract", message_id="om-contract-sealed",
                             topic_id=run.ctx.topic_id, reply_to_message_id=run.ctx.reply_to_message_id,
                             timeout=run.ctx.timeout, model=run.ctx.model, effort=run.ctx.effort,
                             model_settings_snapshot=True, progress=None)
        calls = run.backend_run.call_count
        run.app.process_reply_job(job, run.ctx)
        run.case.assertEqual(run.backend_run.call_count, calls + 1)
        run.case.assertIsNone(run.backend_run.call_args.args[0].session_id)
        return job


class CodexDriver(Driver):
    """The Codex App Server over ``FakeRpc``."""

    name = "codex"
    scenarios = ("complete", "partial", "failed", "stopped")
    BODY = "# Verified report\n\n" + ("Current-run public evidence and limits.\n" * 12) + "\nVerified end."
    UNVERIFIED = "UNVERIFIED_CODEX_BODY_SENTINEL"

    def context(self, run):
        ctx = codex_context(run.root, "app-server")
        return dataclasses.replace(ctx, timeout=0, options={**ctx.options, "harness_id": self.name})

    def install(self, run):
        run.body, run.rpcs = self.BODY, []
        failed = run.scenario == "failed"
        if failed:
            run.secrets = [self.UNVERIFIED, self.BODY, ERROR_SECRET]
        if run.scenario == "partial":
            run.secrets = [ERROR_SECRET]
            original = run.app.interaction.structured_harness_event

            def event(context, job, kind, data, rpc):
                result = original(context, job, kind, data, rpc)
                if kind == "turn_finished":
                    raise RuntimeError(ERROR_SECRET)  # A terminal callback fault after the verified reply.
                return result

            run.app.interaction.structured_harness_event = event

        def rpc_factory(argv, cwd, env):
            rows = ([{"method": "item/completed", "params": {"threadId": SID, "turnId": TURN,
                                                             "item": agent("prefix", self.UNVERIFIED)}}]
                    if failed else [])
            rows.append(finished(turn([agent("final", self.BODY)], status="failed" if failed else "completed",
                                      error={"message": ERROR_SECRET} if failed else None)))
            rpc = FakeRpc(rows)
            run.rpcs.append(rpc)
            return rpc

        run.stack.enter_context(codex_server(factory=rpc_factory))

    def check_boundary(self, run, record):
        run.case.assertEqual(run.job.native_session_claims, {SID})
        run.case.assertEqual(len(run.rpcs), 1)
        rpc = run.rpcs[0]
        run.case.assertTrue(rpc.closed)
        methods = [name for name, _ in rpc.requests]
        run.case.assertEqual(methods.count("turn/start"), 1)
        run.case.assertEqual(methods.count("thread/resume"), int(run.resume))
        run.case.assertEqual(methods.count("thread/start"), int(not run.resume))
        if run.resume:
            run.case.assertEqual(next(p for name, p in rpc.requests if name == "thread/resume")["threadId"], SID)

    def check_sealed(self, run):
        self.next_turn(run)
        methods = [name for name, _ in run.rpcs[-1].requests]
        run.case.assertEqual((methods.count("thread/start"), methods.count("thread/resume")), (1, 0))


class ClaudeDriver(Driver):
    """Claude stream-json over the scripted ``claude_jsonl.py`` child process."""

    name = "claude"
    scenarios = ("complete", "partial", "failed", "stopped")
    SCRIPTS = {"complete": "success", "partial": "child-failed-late", "failed": "max-tokens", "stopped": "success"}

    def context(self, run):
        ctx = codex_context(run.root, "stream-json")
        return dataclasses.replace(ctx, timeout=8, options={**ctx.options, "harness_id": self.name},
                                   backend_cmd=[sys.executable, str(CLAUDE_JSONL), self.SCRIPTS[run.scenario]])

    def install(self, run):
        run.app.cards.streaming = False
        run.body = "Complete answer"
        if run.scenario == "failed":  # The answer stops at the output limit.
            run.secrets = [run.body]
        import covey.backends.claude.runtime as runtime
        run.claude = run.stack.enter_context(mock.patch.object(runtime, "ClaudeProcess", wraps=runtime.ClaudeProcess))

    def check_sealed(self, run):
        self.next_turn(run)
        argv = run.claude.call_args.args[0]
        run.case.assertNotIn("--resume", argv)
        run.case.assertNotIn(run.sid, argv)


class DshDriver(Driver):
    """dsh headless over the scripted ``dsh_headless.py`` child process; dsh has no children."""

    name = "dsh"
    scenarios = ("complete", "failed", "stopped")
    sid = "session-11111111-1111-4111-8111-111111111111"
    other_sid = "session-22222222-2222-4222-8222-222222222222"
    SCRIPTS = {"complete": "completed", "failed": "exit-after-final", "stopped": "completed"}
    BODY = "Verified dsh answer"

    def context(self, run):
        return make_context(run.root, model="ali-deepseek-v4.1-flash", effort="max", timeout=8,
                            backend_cmd=[sys.executable, "-I", str(FIXTURES / "harness/dsh_headless.py")],
                            options={"harness_id": self.name})

    def install(self, run):
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("ACME_", "DSH_"))}
        run.stack.enter_context(mock.patch.dict(os.environ, {
            **clean, "HOME": str(run.root), "ACME_API_KEY": "sk-unit-private-key",
            "FAKE_DSH_RECORD": str(run.root / "record.json"), "FAKE_DSH_SCENARIO": self.SCRIPTS[run.scenario],
            "FAKE_DSH_TEXT": self.BODY}, clear=True))
        path = connection.cache_path(acme_gateway(), run.ctx.state_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"updated_at": time.time(), "rows": [
            {"id": "ali-deepseek-v4.1-flash", "protocol": "anthropic-messages",
             "supported_reasoning_levels": ["low", "high", "max"], "default_reasoning_level": "high"}]}))
        run.app.cards.streaming = False
        run.body = self.BODY
        if run.scenario == "failed":  # The final row arrives, then the process exits 3.
            run.secrets = [run.body]

    def check_sealed(self, run):
        self.next_turn(run)
        argv = json.loads((run.root / "record.json").read_text())["argv"]
        run.case.assertNotIn("--session-id", argv)
        run.case.assertNotIn(run.sid, argv)


class AgyDriver(Driver):
    """Antigravity over the scripted ``agy_stream.py`` child process; its subagents' steps never reach the reply."""

    name = "agy"
    scenarios = ("complete", "failed", "stopped")
    sid = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
    other_sid = "11111111-2222-4333-8444-555555555555"
    SCRIPTS = {"complete": "ok", "failed": "exit-after-result", "stopped": "ok"}
    BODY = "Verified Antigravity answer"

    def context(self, run):
        return make_context(run.root, model="gemini-3.8-pro-high", effort="high", timeout=8,
                            backend_cmd=[sys.executable, "-I", str(FIXTURES / "harness/agy_stream.py")],
                            options={"harness_id": self.name})

    def install(self, run):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_AGY")}
        run.stack.enter_context(mock.patch.dict(os.environ, {
            **clean, "HOME": str(run.root), "FAKE_AGY_RECORD": str(run.root / "agy-record.json"),
            "FAKE_AGY_SCENARIO": self.SCRIPTS[run.scenario], "FAKE_AGY_TEXT": self.BODY}, clear=True))
        run.app.cards.streaming = False
        run.body = self.BODY
        if run.scenario == "failed":  # The result arrives, then agy exits 3.
            run.secrets = [run.body]

    def check_sealed(self, run):
        self.next_turn(run)
        argv = json.loads((run.root / "agy-record.json").read_text())["argv"]
        run.case.assertNotIn("--conversation", argv)
        run.case.assertNotIn(run.sid, argv)


class AcpDriver(Driver):
    """An ACP agent over the scripted ``acp_agent.py`` child process (JSON-RPC over stdio); it has no children."""

    name = "acp"
    scenarios = ("complete", "failed", "stopped")
    sid = "fake:sess-fake-1"
    other_sid = "fake:sess-other"
    SCRIPTS = {"complete": "ok", "failed": "exit-after-text", "stopped": "ok"}
    BODY = "Verified ACP answer"

    def context(self, run):
        return make_context(run.root, model="fake/m-a", effort="", timeout=8, backend_cmd=["acp"],
                            options={"harness_id": self.name})

    def install(self, run):
        from covey.core import acp_agents
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_ACP")}
        run.stack.enter_context(mock.patch.dict(os.environ, {
            **clean, "FAKE_ACP_RECORD": str(run.root / "acp-record.jsonl"), "FAKE_ACP_SCENARIO": self.SCRIPTS[run.scenario],
            "FAKE_ACP_TEXT": self.BODY}, clear=True))
        acp_agents.configure({"fake": {"command": [sys.executable, "-I", str(FIXTURES / "harness/acp_agent.py")]}})
        run.stack.callback(acp_agents.configure, None)
        run.app.cards.streaming = False
        run.body = self.BODY + " [permission=allow-once]"
        if run.scenario == "failed":  # The answer's words arrive, then the agent exits 3.
            run.secrets = [self.BODY]

    def check_sealed(self, run):
        record = run.root / "acp-record.jsonl"
        before = len(record.read_text().splitlines())
        self.next_turn(run)
        methods = [json.loads(line).get("method") for line in record.read_text().splitlines()[before:]]
        run.case.assertEqual((methods.count("session/new"), methods.count("session/load")), (1, 0))


def extension_drivers():
    """The drivers the enabled extensions add to the contract: DRIVERS of ``support/<package>_drivers.py`` in an extension's
    tests (its tests/support is part of this package then, support/__init__.py). None without extensions."""
    found = []
    for extension in extensions.manifests():
        name = f"support.{extension.package}_drivers"
        try:
            module = importlib.import_module(name)
        except ModuleNotFoundError as exc:
            if exc.name != name:
                raise
            continue
        found.extend(module.DRIVERS)
    return tuple(found)


DRIVERS = (CodexDriver(), ClaudeDriver(), DshDriver(), AgyDriver(), AcpDriver(), *extension_drivers())


def seed_checkpoint_question(run):
    """What a model's own checkpoint file would ask; a partial run must never publish it."""
    write_private_text(Path(run.job.checkpoint_path), json.dumps({
        "requires_user": True, "question": QUESTION, "phase": "synthetic-checkpoint"}))


def point_session_at_other(run):
    """A concurrent explicit session selection through the real pointer writer."""
    write_session_id(run.ctx.session_path, run.driver.other_sid)
