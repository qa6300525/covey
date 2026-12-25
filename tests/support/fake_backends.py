"""Backend doubles: generic fake backends, the Codex App Server RPC, synthetic
Claude CLI rows and MASO SDK messages.

Every double replaces the model process only; the adapters and the shared
worker that consume them are the production code.
"""
from __future__ import annotations

import queue
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import FIXTURES, make_context
from covey.core.harness import BackendRuntime, HarnessCapabilities, RunCallbacks, RunInputs, RunRequest, RunResult
from covey.backends.codex import appserver
from covey.backends.codex.rpc import AppServer
from covey.backends.codex.bridge import CodexBackend

SID = "11111111-1111-4111-8111-111111111111"
OTHER = "22222222-2222-4222-8222-222222222222"
RUN = "33333333-3333-4333-8333-333333333333"
TURN = "turn-current"
SECRET = "PRIVATE_ERROR_SENTINEL"


class FakeBackend(BackendRuntime):
    """Answers "ok" to every prompt and records it."""

    def __init__(self, note: str = "") -> None:
        self.prompts: list[str] = []
        self.note = note

    def run(self, request):
        self.prompts.append(request.prompt)
        return RunResult("ok", None)

    def prompt_runtime_note(self, ctx) -> str:
        return self.note


class InstructedBackend(FakeBackend):
    """A FakeBackend with a system channel: also records each turn's ``request.instructions`` and ``user_message``
    and, given ``sid``, reports that native session as the turn's."""

    def __init__(self, note: str = "", sid: str | None = None) -> None:
        super().__init__(note)
        self.instructions: list[str] = []
        self.user_messages: list[str | None] = []
        self.sid = sid

    def capabilities(self, ctx):
        return HarnessCapabilities(system_instructions=True)

    def run(self, request):
        self.instructions.append(request.instructions)
        self.user_messages.append(request.user_message)
        if self.sid:
            request.observers.session(self.sid)
        self.prompts.append(request.prompt)
        return RunResult("ok", self.sid)


class RecordingBackend(BackendRuntime):
    """Answers "完成" and records (ctx, prompt, session_id); keeps or mints a session. It declares no
    capabilities until a test gives some (``declare(questions=True)``): what every caller then reads."""

    def __init__(self):
        self.calls = []
        self.declared = HarnessCapabilities()

    def declare(self, **capabilities):
        self.declared = HarnessCapabilities(**capabilities)

    def capabilities(self, ctx):
        return self.declared

    def run(self, request):
        self.calls.append((request.context, request.prompt, request.session_id))
        return RunResult("完成", request.session_id or str(uuid.uuid4()))

    def prompt_runtime_note(self, ctx):
        return ""


# Codex App Server.

def codex_context(root, transport):
    return make_context(root, workspace_name="unit", model="fixture-model", timeout=10,
                        backend_cmd=["never-run-codex"], options={"transport": transport})


def agent(mid="answer", text="Verified answer", phase="final_answer"):
    return {"type": "agentMessage", "id": mid, "text": text, "phase": phase}


def turn(items=None, **extra):
    return {"id": TURN, "status": "completed", "error": None, "itemsView": "full",
            "items": [agent()] if items is None else items, **extra}


def finished(value=None, **extra):
    return {"method": "turn/completed", "params": {"threadId": SID,
        "turn": turn() if value is None else value, **extra}}


class AppServerProcess:
    def __init__(self, rc=None):
        self.returncode = rc

    def poll(self):
        return self.returncode


def codex_server(rpc=None, *, factory=None):
    """The Codex app-server process replaced: each ``AppServer(argv, cwd, env)`` the backend starts is
    ``rpc``, or what ``factory(argv, cwd, env)`` returns. A patch to use with ``with`` (``as server``:
    the class mock) or ``stack.enter_context``; its calls are checked against AppServer's signature."""
    answer = {"side_effect": factory} if factory else {"return_value": rpc} if rpc is not None else {}
    return mock.patch.object(appserver, "AppServer", mock.create_autospec(AppServer, **answer))


class FakeRpc(AppServer):
    """The App Server client with its process replaced by a fixed queue of rows."""

    def __init__(self, rows, *, snapshot=None, close_error=False, exit_code=0, start_sid=SID):
        self.process = AppServerProcess()
        self.events = queue.Queue()
        for row in rows:
            self.events.put(row)
        self.events.put({"method": "bridge/closed"})
        self.input_lock = threading.RLock()
        self.accepting_input = True
        self.reply_state = None
        self.input_ids = []
        self.control_error = False
        self.cleanup_confirmed = False
        self.thread_id = self.turn_id = ""
        self.user_requests = set()
        self.pause_for_question = ""
        self.snapshot = snapshot
        self.close_error = close_error
        self.exit_code = exit_code
        self.start_sid = start_sid
        self.requests = []
        self.sent = []
        self.closed = False

    def request(self, method, params, timeout=30):
        self.requests.append((method, params))
        if method in {"thread/start", "thread/resume"}:
            return {"thread": {"id": self.start_sid}}
        if method == "turn/start":
            return {"turn": {"id": TURN}}
        if method == "turn/steer":
            return {"turnId": TURN}
        if method == "thread/read":
            return self.snapshot
        return {}

    def send(self, row):
        self.sent.append(row)

    def close(self):
        self.accepting_input = False
        self.turn_id = ""
        if self.close_error:
            raise OSError(SECRET)
        self.process.returncode = self.exit_code
        self.closed = True
        self.cleanup_confirmed = True
        return True


class CodexRunCase(unittest.TestCase):
    """Runs the real CodexBackend against a FakeRpc; records events and saved replies."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.saved = []
        self.events = []
        self.cancel = threading.Event()

    def run_rpc(self, rpc, *, event_hook=None, control_hook=None, session=None, save_hook=None):
        def emit(kind, data, control):
            self.events.append((kind, data))
            if event_hook:
                event_hook(kind, data, control)
        callbacks = RunCallbacks(event=emit, control=control_hook or (lambda _: None),
            verified_reply=save_hook or self.saved.append)
        with codex_server(rpc):
            result = CodexBackend().run(RunRequest(codex_context(self.root, "app-server"), "private prompt",
                session, callbacks=callbacks, inputs=RunInputs(self.cancel, run_id=RUN)))
        self.assertTrue(rpc.closed or rpc.close_error)
        return result


# Claude Code stream-json.

CLAUDE_JSONL = FIXTURES / "harness/claude_jsonl.py"


def assistant(text="Complete answer", key="answer", **extra):
    return {
        "type": "assistant",
        "session_id": SID,
        "uuid": key,
        "message": {"id": key, "content": [{"type": "text", "text": text}]},
        **extra,
    }


def result(**extra):
    return {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "session_id": SID,
        "uuid": "result-id",
        "result": "Complete answer",
        "terminal_reason": "completed",
        **extra,
    }


class ScriptedClaudeProcess:
    """``ClaudeProcess`` replaced by the rows claude_jsonl.py writes for ``scenario``, on a FakeClock.

    - ``success``: one turn that replies "Complete answer".
    - ``background-running`` / ``background-chain``: each turn starts a background task and
      replies "Reply n"; the task's end ``interval`` seconds later wakes the next turn
      (1 or 3 turns) and the last task never ends.
    - ``slow-exit``: ``success``, then the output ends but the CLI does not exit.
    - ``*-hang``: the CLI never exits after its input closes (Claude Code's settle wait runs out):
      ``settled-hang`` after ``success``; ``late-turn-hang`` after ``success`` and one more turn that
      replies "Late reply" once input closed; ``unfinished-hang`` after ``success`` and a turn that
      never ends; ``rate-limited-hang`` after a turn that ends on an API 429.
    - ``queued-after-failure``: as task #1556 ran on a gateway: the turn shows "First part", fails with
      an API 502 5 s later, and only then does the CLI take up a supplement sent meanwhile; that
      turn replies "Final after supplement" 30 s later. ``queue-lost-after-failure``: the same, but the
      CLI never takes the supplement up.

    ``receive()`` checks cancel and the task deadline as the real one does, returns the
    next row that is due, and otherwise lets 0.1 s pass. ``stop_at`` sets the task's cancel
    event at that clock time, as a person pressing stop would.
    """

    def __init__(self, clock, ctx, scenario, *, interval=1.2, stop_at=None, cancel=None):
        import subprocess

        self.clock, self.scenario, self.interval, self.stop_at = clock, scenario, interval, stop_at
        self.cancel = cancel or threading.Event()
        self.deadline = clock.monotonic() + ctx.timeout if ctx.timeout > 0 else None
        self.prelude = []

        def wait(timeout=None):
            if scenario == "slow-exit":
                raise subprocess.TimeoutExpired("claude", timeout)
            return 0
        # A hung CLI ends only when the Bridge stops it (SIGTERM).
        hangs = scenario.endswith("-hang") or scenario == "queue-lost-after-failure"
        self.process = SimpleNamespace(poll=lambda: -15 if hangs else 0, wait=wait)
        self.rows = []  # (due, row), in order
        self.rows_sent = False
        self.ended = False

    def initialize(self, hooks=None):
        self.hooks = hooks  # backends/claude/hooks.py registration, as the real process sends it.
        return {}

    def check(self):
        import subprocess
        from covey.core.harness import JobCancelled

        if self.stop_at is not None and self.clock.monotonic() >= self.stop_at:
            self.cancel.set()
        if self.cancel.is_set():
            raise JobCancelled("Claude task cancelled")
        if self.deadline is not None and self.clock.monotonic() >= self.deadline:
            raise subprocess.TimeoutExpired("claude", 0)

    def send(self, row):
        if row.get("type") != "user":
            return
        now = self.clock.monotonic()
        if self.scenario.endswith("after-failure") and self.rows_sent:
            if self.scenario == "queued-after-failure":
                self.queue_after_failure(row)
            return
        self.rows_sent = True
        self.rows += [(now, {"type": "system", "subtype": "init", "session_id": SID}),
                      (now, {**row, "session_id": SID, "isReplay": True})]
        running, idle = ({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": state}
                         for state in ("running", "idle"))
        if self.scenario.endswith("after-failure"):
            self.failed_at = now + 5
            self.rows += [(now, running), (now, assistant("First part", "progress"))] + [(self.failed_at, row) for row in (
                {"type": "assistant", "session_id": SID, "uuid": "api-error", "isApiErrorMessage": True,
                 "error": "server_error", "message": {"id": "api-error", "content": [
                     {"type": "text", "text": "API Error: 502 upstream response could not be completed."}]}},
                result(uuid="result-1", is_error=True, terminal_reason="api_error", stop_reason="stop_sequence",
                       api_error_status=502, result="API Error: 502"), idle)]
            return
        if self.scenario == "rate-limited-hang":
            self.rows += [(now, row) for row in (
                running, {"type": "assistant", "session_id": SID, "uuid": "api-error", "error": "rate_limit",
                          "message": {"id": "api-error", "content": [{"type": "text", "text": "API Error: 429"}]}},
                result(uuid="result-1", is_error=True, terminal_reason="api_error", stop_reason="stop_sequence",
                       api_error_status=429, result="API Error: 429"), idle)]
            return
        if not self.scenario.startswith("background-"):
            self.rows += [(now, row) for row in (running, assistant("Complete answer", "answer-1"),
                                                 result(uuid="result-1"), idle)]
            return
        for n in range(1, (3 if self.scenario == "background-chain" else 1) + 1):
            due = now + (n - 1) * self.interval
            if n > 1:
                self.rows.append((due, {"type": "system", "subtype": "task_notification", "session_id": SID,
                                        "task_id": f"bg-{n - 1}", "tool_use_id": f"bg-{n - 1}-call",
                                        "status": "completed"}))
            self.rows += [(due, row) for row in (
                {"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "running"},
                {"type": "assistant", "session_id": SID, "uuid": f"wait-{n}", "message": {"id": f"wait-{n}",
                 "content": [{"type": "tool_use", "id": f"bg-{n}-call", "name": "Bash", "input": {}}]}},
                {"type": "system", "subtype": "task_started", "session_id": SID, "task_id": f"bg-{n}",
                 "tool_use_id": f"bg-{n}-call"},
                assistant(f"Reply {n}", f"answer-{n}"),
                result(uuid=f"result-{n}", result=f"Reply {n}"),
                {"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "idle"})]

    def queue_after_failure(self, row):
        """The supplement waits in the CLI's queue until the failed turn ends, then starts a turn."""
        due, done = self.failed_at + 0.1, self.failed_at + 30
        self.rows += [(due, {**row, "session_id": SID, "isReplay": True}),
                      (due, {"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "running"}),
                      (due, {"type": "stream_event", "session_id": SID, "event": {"type": "message_start"}}),
                      (done, assistant("Final after supplement", "answer-2")),
                      (done, result(uuid="result-2", result="Final after supplement")),
                      (done, {"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "idle"})]
        self.rows.sort(key=lambda item: item[0])

    def receive(self, timeout=0.1):
        self.check()
        if self.rows and self.rows[0][0] <= self.clock.monotonic():
            return self.rows.pop(0)[1]
        if self.ended:
            return {"type": "bridge_eof"}
        self.clock.advance(timeout)
        return None

    def end_input(self):
        late = {"late-turn-hang": [assistant("Late reply", "late"), result(uuid="result-late", result="Late reply")],
                "unfinished-hang": []}.get(self.scenario)
        if late is not None:
            now = self.clock.monotonic()
            self.rows += [(now, row) for row in (
                {"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "running"},
                {"type": "stream_event", "session_id": SID, "event": {"type": "message_start"}}, *late)]
            if late:
                self.rows.append((now, {"type": "system", "subtype": "session_state_changed", "session_id": SID,
                                        "state": "idle"}))
        self.ended = not (self.scenario.endswith("-hang") or self.scenario == "queue-lost-after-failure")

    def close(self):
        self.ended = True
        return True


class _InProcessHandle:
    """Minimal Popen-like handle for InProcessClaudeProcess."""

    def __init__(self, *, slow_exit=False):
        self.returncode = None
        self.pid = None
        self._slow_exit = slow_exit
        self._done = threading.Event()

    def finish(self, rc):
        if self.returncode is None:
            self.returncode = rc
        self._done.set()

    def signal_group(self, signum):
        self.finish(-int(signum))

    def terminate(self):
        import signal
        self.signal_group(signal.SIGTERM)

    def kill(self):
        import signal
        self.signal_group(signal.SIGKILL)

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        import subprocess
        if self.returncode is not None:
            return self.returncode
        if self._slow_exit:
            if not self._done.wait(timeout=timeout):
                raise subprocess.TimeoutExpired("claude", timeout)
            return self.returncode
        if self._done.wait(timeout=timeout):
            return self.returncode
        raise subprocess.TimeoutExpired("claude", timeout)


class InProcessClaudeProcess:
    """In-process equivalent of ``tests/fixtures/harness/claude_jsonl.py`` over ``ClaudeProcess``'s API.

    Preserves every wire row, file artifact, error code, control handshake and lifecycle hook without paying
    per-turn macOS subprocess spawn overhead. Real subprocess smoke tests bypass this patch.
    """

    QUESTION_INPUT = {
        "questions": [
            {
                "question": "Select inputs",
                "header": "Inputs",
                "multiSelect": True,
                "options": [{"label": "A", "description": "first"}, {"label": "B", "description": "second"}],
            }
        ]
    }

    def __init__(self, argv, ctx, env, *, cancel=None, observe=None):
        import collections
        import os

        self.argv = list(argv)
        self.ctx = ctx
        self.env = dict(env or {})
        self.workdir = Path(ctx.workdir)
        if not self.workdir.is_dir():
            raise FileNotFoundError(str(self.workdir))
        idx = self.argv.index(str(CLAUDE_JSONL))
        raw_scenario = self.argv[idx + 1] if idx + 1 < len(self.argv) else "success"
        self.scenario, _, self.pause = raw_scenario.partition(":")
        self.cancel = cancel or threading.Event()
        self.deadline = None
        if ctx.timeout > 0:
            import time
            self.deadline = time.monotonic() + ctx.timeout
        self.events = queue.Queue()
        self.stop = threading.Event()
        self.prelude = []
        self.stderr_tail = collections.deque(maxlen=40)
        self.policy_stop = False
        self.device = False
        self.write_size = 0
        self.write_offset = 0
        self.turn = 0
        self._timers = []
        self._awaiting_handoff_tool = False
        self._eof_emitted = False
        self._input_closed = False
        self.process = _InProcessHandle(slow_exit=(self.scenario == "slow-exit"))
        try:
            (observe or (lambda _: None))(self.process)
        except BaseException:
            self.close()
            raise

    def _emit(self, row):
        import time
        if not self.stop.is_set():
            self.events.put({**row, "_bridge_received_at": time.time()})

    def _emit_eof(self):
        if not self._eof_emitted:
            self._eof_emitted = True
            self.events.put({"type": "bridge_eof"})

    def _assistant(self, text, key, **extra):
        self._emit({
            "type": "assistant", "session_id": SID, "uuid": key,
            "message": {"id": key, "content": [{"type": "text", "text": text}]}, **extra,
        })

    def _finish(self, text="Complete answer", **extra):
        self._assistant(text, f"answer-{self.turn}")
        self._emit({
            "type": "result", "session_id": SID, "uuid": f"result-{self.turn}",
            "subtype": "success", "is_error": False, "result": text,
            "terminal_reason": "completed", **extra,
        })
        self._emit({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "idle"})

    def _task_event(self, subtype, task, **extra):
        self._emit({"type": "system", "subtype": subtype, "session_id": SID, "task_id": task,
                    "tool_use_id": task + "-call", **extra})

    def _schedule(self, delay, fn):
        def run():
            if not self.stop.is_set():
                fn()
        timer = threading.Timer(delay, run)
        timer.daemon = True
        self._timers.append(timer)
        timer.start()

    def check(self):
        import subprocess
        import time
        from covey.core.harness import JobCancelled

        if self.cancel.is_set():
            raise JobCancelled("Claude task cancelled")
        if self.deadline is not None and time.monotonic() >= self.deadline:
            raise subprocess.TimeoutExpired("claude", 0)

    def initialize(self, hooks=None):
        self.check()
        self.hooks = hooks
        return {
            "claude_code_version": "2.1.300",
            "models": [{
                "value": "fixture-model", "displayName": "Fixture",
                "supportsEffort": True, "supportedEffortLevels": ["high", "max"],
            }],
        }

    def send(self, row):
        import datetime
        import json
        import os
        import re
        from covey.backends.claude.process import transport_error

        self.check()
        if self.stop.is_set() or self.process.poll() is not None or self._input_closed:
            raise transport_error("process_closed")
        data = (json.dumps(row, ensure_ascii=False) + "\n").encode()
        self.write_size = self.write_offset = len(data)
        kind = row.get("type")
        if kind == "user":
            content = (row.get("message") or {}).get("content")
            first_text = str(content[0].get("text", "")) if isinstance(content, list) and content and isinstance(content[0], dict) else ""
            if isinstance(content, list) and len(content) == 1 and first_text.split(" ", 1)[0] == "/compact":
                self._handle_compact(row, first_text)
                return
            if first_text.startswith("[Bridge 交接请求]"):
                self._handle_handoff(first_text)
                return
            self._handle_user(row, content, datetime, json, os, re)
        elif kind == "control_response":
            import json as _json
            answer = row["response"]["response"]
            if row["response"]["request_id"] == "compact-permission":
                assert answer["behavior"] == "deny"
                self._emit({"type": "system", "subtype": "compact_boundary", "session_id": SID,
                            "compact_metadata": {"trigger": "manual", "pre_tokens": 20, "post_tokens": 10,
                                                 "summary": "PRIVATE_SUMMARY"}})
                self._emit({"type": "result", "subtype": "success", "session_id": SID})
            elif self._awaiting_handoff_tool:
                self._awaiting_handoff_tool = False
                (self.workdir / "handoff-permission.json").write_text(_json.dumps(answer))
                self._finish_handoff()
            else:
                assert answer["updatedInput"]["answers"] == {"Select inputs": "A, B"}
                self._emit({
                    "type": "user", "session_id": SID,
                    "message": {"content": [{"type": "tool_result", "tool_use_id": "ask-call",
                                             "content": "PRIVATE_TOOL_RESULT"}]},
                })
                self._finish("Answered correctly")

    def _handle_compact(self, row, text):
        import json
        # Match sys.argv inside claude_jsonl.py: strip leading python executable so argv[0] is script path.
        cli_argv = self.argv[1:] if len(self.argv) > 1 and str(self.argv[1]) == str(CLAUDE_JSONL) else list(self.argv)
        (self.workdir / "compact-argv.json").write_text(json.dumps(cli_argv))
        (self.workdir / "compact-command.txt").write_text(text)
        with (self.workdir / "compact-attempts.txt").open("a") as handle:
            handle.write("1\n")
        self._emit({"type": "system", "subtype": "init", "session_id": SID, "model": "fixture-model"})
        self._emit({"type": "system", "subtype": "status", "status": "compacting", "session_id": SID})
        if self.scenario == "compact-control":
            self._emit({"type": "control_request", "request_id": "compact-permission",
                        "request": {"subtype": "can_use_tool", "input": {"text": "PRIVATE_INPUT"}}})
            return
        marker = self.workdir / "compact-failed-once"
        once = self.scenario in {"compact-error-once", "compact-exit-once"} and not marker.exists()
        if once:
            marker.write_text("")
        if once and self.scenario == "compact-exit-once":
            self.process.finish(1)
            self._emit_eof()
            return
        if self.scenario == "compact-error" or (once and self.scenario == "compact-error-once"):
            self._emit({"type": "system", "subtype": "status", "status": None, "compact_result": "failed",
                        "session_id": SID})
            self._emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "session_id": SID,
                        "uuid": "compact-result", "result": "", "num_turns": 0, "local_command": "compact"})
        else:
            self._emit({"type": "system", "subtype": "status", "status": None, "compact_result": "success",
                        "session_id": SID})
            self._emit({"type": "system", "subtype": "compact_boundary", "session_id": SID,
                        "compact_metadata": {"trigger": "manual", "pre_tokens": 412000, "post_tokens": 9800}})
            self._emit({**row, "session_id": SID, "isReplay": True})
            self._emit({
                "type": "result", "subtype": "success", "is_error": False, "session_id": SID,
                "uuid": "compact-result", "result": "", "num_turns": 0, "local_command": "compact",
                "usage": {"input_tokens": 0, "output_tokens": 0},
                "model_usage_since_last_result": {"fixture-model": {
                    "inputTokens": 2, "outputTokens": 1900, "cacheReadInputTokens": 410000,
                    "cacheCreationInputTokens": 0, "contextWindow": 1000000}},
            })
        self._emit({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "idle"})

    def _handle_handoff(self, text):
        import json
        cli_argv = self.argv[1:] if len(self.argv) > 1 and str(self.argv[1]) == str(CLAUDE_JSONL) else list(self.argv)
        (self.workdir / "handoff-argv.json").write_text(json.dumps(cli_argv))
        (self.workdir / "handoff-prompt.txt").write_text(text)
        self._emit({"type": "system", "subtype": "init", "session_id": OTHER, "model": "fixture-model"})
        if self.scenario == "handoff-hang":
            return
        if self.scenario == "handoff-tool":
            self._awaiting_handoff_tool = True
            self._emit({"type": "control_request", "request_id": "perm-1", "request": {
                "subtype": "can_use_tool", "tool_name": "Bash", "input": {"command": "rm -rf x"}}})
            return
        self._finish_handoff()

    def _finish_handoff(self):
        if self.scenario == "handoff-error":
            self._emit({"type": "result", "subtype": "error_during_execution", "is_error": True,
                        "session_id": OTHER, "result": ""})
        else:
            self._emit({"type": "assistant", "session_id": OTHER, "uuid": "summary",
                        "message": {"id": "summary", "content": [{"type": "text", "text": "目标：修好 X。下一步：跑测试。"}]}})
            self._emit({"type": "result", "subtype": "success", "is_error": False, "session_id": OTHER,
                        "result": "目标：修好 X。下一步：跑测试。"})

    def _handle_user(self, row, content, datetime, json, os, re):
        self.turn += 1
        if self.turn == 1:
            self._emit({"type": "system", "subtype": "init", "session_id": SID})
        if self.scenario != "missing-ack":
            self._emit({**row, "session_id": SID, "isReplay": True})
        self._emit({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "running"})
        sc = self.scenario
        if sc.startswith("policy-"):
            child = {"parent_tool_use_id": "child-policy"} if "child" in sc else {}
            if "fallback" in sc:
                event = {"type": "content_block_start", "index": 0, "content_block": {
                    "type": "fallback", "from": {"model": "claude-opus-5-5"}, "to": {"model": "claude-opus-5"},
                    "trigger": {"type": "refusal", "category": "frontier_llm", "explanation": "PRIVATE_POLICY_TEXT"}}}
            else:
                event = {"type": "message_delta", "delta": {"stop_reason": "refusal", "stop_details": {
                    "type": "refusal", "category": "cyber", "explanation": "PRIVATE_POLICY_TEXT"}}}
            if child:
                for n, name in ((1, "policy"), (2, "policy-2")):
                    self._emit({"type": "assistant", "session_id": SID, "uuid": f"spawn-{n}", "message": {
                        "id": f"spawn-{n}", "content": [{"type": "tool_use", "id": "child-" + name, "name": "Agent",
                                                         "input": {"description": f"标注第 {n} 块", "prompt": "PRIVATE_PROMPT"}}]}})
                    self._emit({"type": "assistant", "session_id": SID, "parent_tool_use_id": "child-" + name,
                                "uuid": f"read-{n}", "message": {"id": f"read-{n}", "content": [
                                    {"type": "tool_use", "id": f"read-call-{n}", "name": "Read", "input": {
                                        "file_path": f"/work/chunk0{n}.txt", "offset": 1201, "limit": 400}}]}})
            self._emit({"type": "stream_event", "session_id": SID, "event": event, **child})
            if child:
                self._emit({"type": "assistant", "session_id": SID, "uuid": "refused-1", **child,
                            "message": {"id": "refused-msg-1", "stop_reason": "refusal", "content": []}})
            if "once" in sc:
                self._emit({"type": "user", "session_id": SID, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "child-policy", "is_error": True, "content": "refused"}]}})
                self._emit({"type": "user", "session_id": SID, "message": {"content": [
                    {"type": "tool_result", "tool_use_id": "child-policy-2", "content": "chunk 2 done"}]}})
                self._finish("主任务绕开了被拦的那块")
            else:
                if child and "main" in sc:
                    self._emit({"type": "stream_event", "session_id": SID, "event": event})
                elif child:
                    self._emit({"type": "stream_event", "session_id": SID, "event": event,
                                "parent_tool_use_id": "child-policy-2"})
                self._finish("THIS LATER SUCCESS MUST NOT BE DELIVERED")
        elif sc == "native-compact-hang":
            self._assistant("PRIVATE_PARTIAL", "progress")
            for _ in range(3):
                self._emit({"type": "system", "subtype": "status", "status": "compacting", "session_id": SID})
        elif sc in {"cancel", "timeout"}:
            self._assistant("working", "progress")
        elif sc == "question":
            self._emit({
                "type": "assistant", "session_id": SID, "uuid": "question-message",
                "message": {"id": "question-message", "content": [
                    {"type": "tool_use", "id": "ask-call", "name": "AskUserQuestion", "input": self.QUESTION_INPUT}]},
            })
            self._emit({
                "type": "control_request", "request_id": "question-request",
                "request": {"subtype": "can_use_tool", "tool_name": "AskUserQuestion",
                            "tool_use_id": "ask-call", "input": self.QUESTION_INPUT},
            })
        elif sc == "steer" and self.turn == 1:
            self._assistant("First part", "progress")
            self._finish("First turn")
        elif sc == "errors":
            self._emit({"type": "result", "subtype": "error_max_turns", "is_error": True,
                        "session_id": SID, "uuid": "result-error", "errors": ["PRIVATE_ERROR_SENTINEL"]})
        elif sc == "aborted":
            self._finish(terminal_reason="aborted_tools")
        elif sc == "foreign":
            self._finish(session_id=OTHER)
        elif sc == "child":
            self._assistant("CHILD_ONLY", "child-answer", parent_tool_use_id="agent-call")
            self._finish()
        elif sc in ("subagents", "subagent-ends"):
            usage = {"input_tokens": 2, "cache_read_input_tokens": 100, "cache_creation_input_tokens": 10,
                     "output_tokens": 1}
            self._emit({"type": "assistant", "session_id": SID, "uuid": "call", "message": {"id": "root-call", "content": [
                {"type": "tool_use", "id": "agent-call", "name": "Agent", "input": {"description": "检查"}}]}})
            child = {"id": "child-1", "content": [{"type": "text", "text": "CHILD_ONLY"}], "stop_reason": None, "usage": usage}
            for key in ("c1", "c1-again"):
                self._emit({"type": "assistant", "session_id": SID, "uuid": key, "parent_tool_use_id": "agent-call",
                            "message": child})
            cwd = os.path.realpath(str(self.workdir))
            config_dir = self.env.get("CLAUDE_CONFIG_DIR") or os.environ["CLAUDE_CONFIG_DIR"]
            store = os.path.join(config_dir, "projects", re.sub(r"[^a-zA-Z0-9]", "-", cwd), SID, "subagents")
            os.makedirs(store, exist_ok=True)
            with open(os.path.join(store, "agent-a1.meta.json"), "w") as handle:
                json.dump({"toolUseId": "agent-call", "spawnDepth": 1}, handle)
            now = datetime.datetime.now(datetime.timezone.utc).isoformat()
            final = {**child, "stop_reason": "end_turn", "usage": {**usage, "output_tokens": 40}}
            old = {"id": "earlier-turn", "stop_reason": "end_turn", "usage": {**usage, "output_tokens": 999}}
            with open(os.path.join(store, "agent-a1.jsonl"), "w") as handle:
                for stamp, message in (("2000-01-01T00:00:00.000Z", old), (now, final)):
                    handle.write(json.dumps({"type": "assistant", "timestamp": stamp, "message": message}) + "\n")
            if sc == "subagent-ends":
                self._emit({"type": "user", "session_id": SID, "uuid": "call-result", "message": {
                    "role": "user", "content": [{"type": "tool_result", "tool_use_id": "agent-call", "content": "done"}]}})
            self._finish()
        elif sc == "child-failed":
            for task, status in (("check-1", "failed"), ("check-2", "completed")):
                self._task_event("task_started", task)
                self._task_event("task_notification", task, status=status)
            self._finish()
        elif sc == "child-failed-late":
            self._finish()
            self._task_event("task_notification", "child-task", status="failed")
            self.process.finish(0)
            self._emit_eof()
        elif sc == "background-late":
            self._task_event("task_started", "bg-task")
            self._finish("Waiting for the background task")
            def resume_bg():
                self._task_event("task_notification", "bg-task", status="completed")
                self._emit({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "running"})
                self.turn += 1
                self._finish("Final after background")
            self._schedule(0.05, resume_bg)
        elif sc in {"background-running", "background-chain"}:
            rounds = 3 if sc == "background-chain" else 1
            step_delay = float(self.pause or 1.2)
            def emit_round(n):
                if n > 1:
                    self._task_event("task_notification", f"bg-{n - 1}", status="completed")
                    self._emit({"type": "system", "subtype": "session_state_changed", "session_id": SID, "state": "running"})
                    self.turn += 1
                self._emit({"type": "assistant", "session_id": SID, "uuid": f"wait-{n}", "message": {
                    "id": f"wait-{n}", "content": [{"type": "tool_use", "id": f"bg-{n}-call", "name": "Bash", "input": {}}]}})
                self._task_event("task_started", f"bg-{n}")
                self._finish(f"Reply {n}")
            emit_round(1)
            for n in range(2, rounds + 1):
                self._schedule(step_delay * (n - 1), lambda n=n: emit_round(n))
        elif sc == "max-tokens":
            self._finish(stop_reason="max_tokens")
        elif sc == "image":
            assert any(b.get("type") == "image" and b["source"]["data"] == "aW1hZ2U=" for b in content)
            self._finish()
        elif sc == "malformed":
            self._emit({"type": "bridge_error"})
        else:
            self._finish("Final after supplement" if sc == "steer" else "Complete answer")

    def receive(self, timeout=0.1):
        import time
        self.check()
        wait = timeout
        if self.deadline is not None:
            wait = min(wait, max(0.0, self.deadline - time.monotonic()))
        wait = min(wait, 0.05)
        try:
            return self.events.get(timeout=wait)
        except queue.Empty:
            return None

    def end_input(self):
        self._input_closed = True
        if self.scenario == "slow-exit":
            self._emit_eof()
            return
        stays_open = (self.scenario in {"cancel", "timeout", "handoff-hang", "background-running", "background-chain"}
                      or (self.scenario.startswith("policy-") and "once" not in self.scenario))
        if not stays_open:
            self.process.finish(7 if self.scenario == "nonzero" else 0)
            self._emit_eof()

    def close(self):
        self.stop.set()
        for timer in self._timers:
            timer.cancel()
        self._timers.clear()
        if self.process.returncode is None:
            self.process.finish(-15)
        self._emit_eof()
        return True


def in_process_claude_process():
    """Patch ``ClaudeProcess`` in runtime/handoff so ``claude_jsonl.py`` runs in-process."""
    import contextlib
    from covey.backends.claude import handoff as claude_handoff, process as claude_process, runtime as claude_runtime

    real_cls = claude_process.ClaudeProcess

    def factory(argv, ctx, env, *, cancel=None, observe=None):
        if any(str(part) == str(CLAUDE_JSONL) for part in argv):
            return InProcessClaudeProcess(argv, ctx, env, cancel=cancel, observe=observe)
        return real_cls(argv, ctx, env, cancel=cancel, observe=observe)

    @contextlib.contextmanager
    def _ctx():
        with mock.patch.object(claude_runtime, "ClaudeProcess", factory), \
                mock.patch.object(claude_handoff, "ClaudeProcess", factory):
            yield

    return _ctx()


# MASO SDK.

class Unreadable:
    def __getattribute__(self, name):
        raise AssertionError("non-public data was accessed")


def maso_message(message_id, text, *, tools=False, role="assistant", finish_reason="end_turn"):
    return SimpleNamespace(id=message_id, role=role, content=text,
                           tool_calls=[Unreadable()] if tools else [],
                           extra={"finish_reason": finish_reason, "reasoning_content": Unreadable()})
