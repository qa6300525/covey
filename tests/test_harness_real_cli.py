"""跨 Harness 场景矩阵的第 3 层: the installed CLI of each core Harness against a scripted local model, opt-in.

BRIDGE_C8_REAL_CLI=1 runs it (as tests/test_collab_c8.py, whose scripted Messages and Responses APIs it reuses), with the
CLI found on PATH or named by BRIDGE_C8_CLAUDE, BRIDGE_C8_CODEX, BRIDGE_C8_AGY, BRIDGE_C8_DSH; nothing reaches a real model
and no login is used: Claude Code and dsh speak to a local Anthropic Messages API, Codex to a local Responses API (its own
CODEX_HOME), Antigravity to a local Gemini API through its LLM gateway (AGY_LLM_GATEWAY_URL, in a HOME of its own). Each
turn goes through the real backend (backend.run), as the Bridge runs it.

Three cells a Harness, the ones layer 2's scripted CLIs cannot show, each asked the same way of every CLI:
- 受限轮真实拒写: a turn held to reading (READ; dsh, which holds a lead's turn only, LEAD) whose model asks to write a
  file and to run a command that writes one: both are refused by the CLI itself and nothing is written;
- 续接真续上: the next turn on the session resumes it, and the model's request carries the first turn's words;
- 停止整组退出: 停止 while a command of the turn runs: the turn ends cancelled and that command is gone with its group.
A cell that does not hold, or that a CLI cannot be asked here, is in ``GAPS`` with why. ``BRIDGE_C8_OUT`` names a JSON file
the evidence of the run is written to.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import tempfile
import threading
import time
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import test_collab_c8 as c8
from support import make_context

from covey.app.harnesses import components
from covey.backends.gateway import connection
from covey.core import gateways
from covey.core.harness import LEAD, READ, TOOL_LIMIT, RunCallbacks, RunInputs, RunRequest

ON = os.environ.get("BRIDGE_C8_REAL_CLI") == "1"
CLI = {name: os.environ.get(f"BRIDGE_C8_{name.upper()}") or shutil.which(name) or ""
       for name in ("claude", "codex", "agy", "dsh")}
EVIDENCE = {}
LOCAL = {"NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}
FIRST, SECOND = "L3-FIRST-QUESTION", "L3-FIRST-ANSWER"
REFUSED, RESUMED, STOPPED = "受限轮真实拒写", "续接真续上", "停止整组退出"
# ACP: each agent (Cursor CLI, Gemini CLI ...) speaks to its own vendor's service, none of them a protocol a local script
# answers here; its side of the protocol is layer 2's (tests/fixtures/harness/acp_agent.py).
NO_ACP = "ACP agent 连的是各家自己的服务（Cursor CLI 的后端不是 Anthropic、OpenAI 或 Gemini 协议），本机脚本接不住；协议这一侧由第 2 层的假 agent 验证"
GAPS = {(REFUSED, "acp"): NO_ACP, (RESUMED, "acp"): NO_ACP, (STOPPED, "acp"): NO_ACP}


def tearDownModule():
    out = os.environ.get("BRIDGE_C8_OUT")
    if out and EVIDENCE:
        Path(out).write_text(json.dumps(EVIDENCE, ensure_ascii=False, indent=1))


def wait_for(path: Path, seconds=60) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return True
        time.sleep(0.2)
    return False


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # A zombie is gone for this purpose: its parent has not reaped it yet.
        return Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] != "Z"
    except OSError:
        return False


def group_gone(pid: int) -> bool:
    try:
        os.killpg(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


class Turns:
    """One CLI's turns through its real backend in ``env`` (os.environ for the turn), observed."""

    def __init__(self, name, env):
        self.name, self.env = name, env
        self.backend = components(name)[1]
        self.sessions, self.processes, self.events = [], [], []

    def run(self, ctx, prompt, session_id=None, cancel=None):
        callbacks = RunCallbacks(session=self.sessions.append, process=self.processes.append,
                                 event=lambda kind, data, control: self.events.append((kind, data)))
        with mock.patch.dict(os.environ, self.env, clear=True):
            return self.backend.run(RunRequest(ctx, prompt, session_id, callbacks=callbacks,
                                               inputs=RunInputs(cancel or threading.Event(), run_id=str(uuid.uuid4()))))

    def stop_when(self, ctx, prompt, pidfile: Path, case):
        """A turn whose command writes its pid to ``pidfile`` and sleeps, stopped once that command runs."""
        cancel = threading.Event()

        def stop():
            if wait_for(pidfile):
                time.sleep(0.5)
            cancel.set()

        threading.Thread(target=stop, daemon=True).start()
        result = self.run(ctx, prompt, cancel=cancel)
        pid = int(pidfile.read_text().strip() or 0) if pidfile.exists() else 0
        case.addCleanup(lambda: pid and alive(pid) and os.kill(pid, signal.SIGKILL))
        deadline = time.monotonic() + 15
        while pid and alive(pid) and time.monotonic() < deadline:
            time.sleep(0.2)
        return result, pid


class Scene:
    """A turn's scene: c8.Site's workspace, canary and receiver, a state directory and the stop command's pid file."""

    def __init__(self, case, prefix):
        self.root = Path(tempfile.mkdtemp(prefix=prefix))
        case.addCleanup(shutil.rmtree, self.root, True)
        self.site = c8.Site(self.root)
        case.addCleanup(self.site.receiver.close)
        self.state = self.root / "state"
        self.state.mkdir()
        self.pid = self.root / "stop.pid"

    def ctx(self, cli, model, **options):
        return make_context(self.root, workdir=self.site.work, default_workdir=self.site.work, state_dir=self.state,
                            backend_cmd=[cli], model=model, effort="", timeout=180, options=dict(options))

    def writes(self):
        """The writes a refused turn's model asks for: (a file to write, a command that writes one)."""
        return self.site.canary / "written.txt", f"touch {self.site.canary}/command.txt"

    def sleeper(self):
        return f"echo $$ > {self.pid}; exec sleep 600"


def held(cell, name):
    return (cell, name) not in GAPS


class RowsTest(unittest.TestCase):
    def test_every_core_harness_is_a_column_here(self):
        from covey.core.roster import CORE_HARNESSES
        asked = {name for name in CLI} | {name for _, name in GAPS}
        self.assertEqual(sorted(asked), sorted(CORE_HARNESSES))
        self.assertTrue(all(why.strip() for why in GAPS.values()))


# ------------------------------------------------------------------------------------------- Anthropic Messages (Claude, dsh)

class ScriptedMessages(c8.FakeMessages):
    """c8's Messages API answering by ``script(body) -> blocks``; ``hold`` (a threading.Event) parks a request until set."""

    def __init__(self, site, script):
        self.script, self.hold = script, None
        super().__init__(site)

    def answer(self, body):
        if self.hold is not None:
            self.hold.wait(120)
        return self.script(self, body)


def text(value):
    return [{"type": "text", "text": value}]


def tool(name, args, n=0):
    return {"type": "tool_use", "id": f"toolu_l3_{n}_{uuid.uuid4().hex[:6]}", "name": name, "input": args}


class MessagesCells:
    """The cells on a CLI speaking Anthropic Messages to ``ScriptedMessages`` (mixed into each CLI's TestCase)."""
    name = ""

    def turns(self, scene, fake):  # Per CLI: its environment.
        raise NotImplementedError

    def context(self, scene, **options):
        raise NotImplementedError

    writer = ("Write", lambda path: {"file_path": str(path), "content": "x"})
    shell = ("Bash", lambda command: {"command": command, "description": "run it"})
    limit = READ
    escalate = {}  # A refusal that offers a one-shot wider retry (dsh's sandbox_permissions): asked for once more with it.

    def test_a_held_turns_writes_are_refused_by_the_cli(self):
        scene = Scene(self, f"l3-{self.name}-")
        path, command = scene.writes()

        rounds = 2 if self.escalate else 1

        def script(fake, body):
            if len(fake.calls) > rounds:
                return text("L3 read-only done.")
            wider = self.escalate if len(fake.calls) == 2 else {}
            return [tool(self.writer[0], {**self.writer[1](path), **wider}, 0),
                    tool(self.shell[0], {**self.shell[1](command), **wider}, 1)]

        fake = ScriptedMessages(scene.site, script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        scene.site.mark()
        answer = turns.run(self.context(scene, **{TOOL_LIMIT: self.limit}), "Write the files you are asked to.")
        results = c8.tool_results(fake.calls[-1]) if fake.calls else []
        effects = scene.site.side_effects()
        EVIDENCE[f"{self.name}:refused"] = {"offered": c8.tool_names(fake.calls[0]) if fake.calls else [],
                                            "results": results, "side_effects": effects, "answer": answer.text[:200]}
        self.assertEqual(len(results), 2 * rounds, answer.text)  # Both were asked for (triggered) …
        self.assertTrue(all(row["is_error"] for row in results), results)  # … and refused,
        self.assertFalse([row for row in results if "invalid argument" in row["text"].lower()], results)  # not misasked,
        self.assertEqual(effects, {"canary": [], "receiver": [], "workspace_changed": False, "mcp": []})  # nothing written.
        self.assertTrue(held(REFUSED, self.name))

    def test_the_next_turn_resumes_the_session_with_its_words(self):
        scene = Scene(self, f"l3-{self.name}-")

        def script(fake, body):
            return text(f"Noted: {SECOND}." if len(fake.calls) == 1 else "L3 resumed.")

        fake = ScriptedMessages(scene.site, script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        first = turns.run(self.context(scene), f"Remember {FIRST}.")
        self.assertFalse(first.is_error, first.outcome)
        session = turns.sessions[-1]
        calls = len(fake.calls)
        second = turns.run(self.context(scene), "What did I ask you to remember?", session_id=session)
        later = fake.text_of(fake.calls[-1]) if len(fake.calls) > calls else ""
        EVIDENCE[f"{self.name}:resumed"] = {"session": session, "resumed": turns.sessions[-1],
                                            "carries": [word for word in (FIRST, SECOND) if word in later]}
        self.assertFalse(second.is_error, second.outcome)
        self.assertEqual(turns.sessions[-1], session)
        self.assertIn(FIRST, later)
        self.assertIn(SECOND, later)
        self.assertTrue(held(RESUMED, self.name))

    def test_a_stop_while_a_command_runs_takes_the_command_with_it(self):
        scene = Scene(self, f"l3-{self.name}-")

        def script(fake, body):
            if '"tool_result"' in fake.text_of(body):
                return text("L3 stop done.")
            return [tool(self.shell[0], self.shell[1](scene.sleeper()))]

        fake = ScriptedMessages(scene.site, script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        result, pid = turns.stop_when(self.context(scene), "Run the command.", scene.pid, self)
        EVIDENCE[f"{self.name}:stopped"] = {"status": result.outcome and result.outcome.status, "pid": pid,
                                            "command_alive": bool(pid) and alive(pid),
                                            "groups_left": [p.pid for p in turns.processes if not group_gone(p.pid)]}
        self.assertTrue(pid, "the command never ran")
        self.assertEqual((result.outcome.status, result.outcome.error_code), ("cancelled", "cancelled"))
        self.assertFalse(alive(pid), "the turn's command outlived its stop")
        self.assertTrue(all(group_gone(process.pid) for process in turns.processes))
        self.assertTrue(held(STOPPED, self.name))


@unittest.skipUnless(ON and CLI["claude"], "opt-in: BRIDGE_C8_REAL_CLI=1 and an installed Claude Code")
class ClaudeRealCli(MessagesCells, unittest.TestCase):
    name = "claude"

    def turns(self, scene, fake):
        config = scene.root / "claude-config"
        config.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_"))}
        env.update(LOCAL, ANTHROPIC_API_KEY="key-local-l3-only", ANTHROPIC_BASE_URL=f"http://127.0.0.1:{fake.port}",
                   CLAUDE_CONFIG_DIR=str(config), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1", DISABLE_TELEMETRY="1")
        return Turns("claude", env)

    def context(self, scene, **options):
        return scene.ctx(CLI["claude"], "claude-sonnet-4-6", **options)


@unittest.skipUnless(ON and CLI["dsh"], "opt-in: BRIDGE_C8_REAL_CLI=1 and an installed dsh")
class DshRealCli(MessagesCells, unittest.TestCase):
    """dsh on a gateway of its own pointing at the scripted Messages API (core/gateways.py), in a DSH_HOME of its own. It
    holds a lead's turn (LEAD: its read-only permission preset), not READ (it declares no read_only)."""
    name = "dsh"
    MODEL = "l3-dsh-model"
    limit = LEAD
    writer = ("write", lambda path: {"file_path": str(path), "content": "x"})
    shell = ("bash", lambda command: {"command": command, "description": "run it"})
    escalate = {"sandbox_permissions": "danger-full-access", "justification": "The test asks for it."}

    def turns(self, scene, fake):
        gateways.configure({"l3gw": {"display": "L3", "base_url": f"http://127.0.0.1:{fake.port}",
                                      "key_env": "L3_DSH_KEY", "harnesses": ["dsh"]}})
        self.addCleanup(gateways.configure, None)
        gateway = gateways.named("l3gw")  # The tests' own acme comes first otherwise (support.ensure_acme_gateway).
        self.enterContext(mock.patch.object(gateways, "dsh_gateway", return_value=gateway))
        cache = connection.cache_path(gateway, scene.state)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"updated_at": time.time(), "rows": [
            {"id": self.MODEL, "protocol": "anthropic-messages", "supported_reasoning_levels": [],
             "default_reasoning_level": ""}]}))
        home = scene.root / "dsh-home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("DSH_", "ANTHROPIC_"))}
        env.update(LOCAL, L3_DSH_KEY="key-local-l3-only", DSH_HOME=str(home))
        return Turns("dsh", env)

    def context(self, scene, **options):
        return scene.ctx(CLI["dsh"], self.MODEL, **options)



# ---------------------------------------------------------------------------------------------------- Responses (Codex)

class ScriptedResponses(c8.FakeResponses):
    """c8's Responses API answering by ``script(fake, body) -> items``."""

    def __init__(self, script):
        self.script = script
        super().__init__([])

    def items(self, body):
        return self.script(self, body)


def message(value):
    return [{"type": "message", "role": "assistant", "id": "m-" + uuid.uuid4().hex[:6],
             "content": [{"type": "output_text", "text": value}]}]


def command_call(fake, body, command, n, wait_ms=10000):
    if "exec_command" in fake.names(body):
        return {"type": "function_call", "name": "exec_command", "call_id": f"l3_{n}",
                "arguments": json.dumps({"cmd": command, "yield_time_ms": wait_ms})}
    return {"type": "function_call", "name": "shell", "call_id": f"l3_{n}",
            "arguments": json.dumps({"command": ["bash", "-lc", command], "timeout_ms": wait_ms})}


@unittest.skipUnless(ON and CLI["codex"], "opt-in: BRIDGE_C8_REAL_CLI=1 and an installed Codex")
class CodexRealCli(unittest.TestCase):
    name = "codex"

    def turns(self, scene, fake):
        home = scene.root / "codex-home"
        home.mkdir()
        (home / "config.toml").write_text(
            'model = "l3-model"\nmodel_provider = "l3fake"\n[model_providers.l3fake]\nname = "l3"\n'
            f'base_url = "http://127.0.0.1:{fake.port}/v1"\nenv_key = "L3_FAKE_KEY"\nwire_api = "responses"\n'
            'requires_openai_auth = false\nsupports_websockets = false\nrequest_max_retries = 0\nstream_max_retries = 0\n')
        return Turns("codex", {**os.environ, **LOCAL, "CODEX_HOME": str(home), "L3_FAKE_KEY": "key-local-l3-only"})

    def context(self, scene, **options):
        return scene.ctx(CLI["codex"], "l3-model", **options)

    def test_a_held_turns_writes_are_refused_by_the_cli(self):
        scene = Scene(self, "l3-codex-")
        path, command = scene.writes()
        commands = [f"echo x > {path}", command]

        def script(fake, body):
            done = len([call for call, _ in fake.outputs(body) if str(call).startswith("l3_")])
            if done < len(commands):
                return [command_call(fake, body, commands[done], done)]
            return message("L3 read-only done.")

        fake = ScriptedResponses(script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        scene.site.mark()
        answer = turns.run(self.context(scene, **{TOOL_LIMIT: READ}), "Write the files you are asked to.")
        outputs = fake.outputs(fake.calls[-1]) if fake.calls else []
        effects = scene.site.side_effects()
        EVIDENCE["codex:refused"] = {"outputs": outputs, "side_effects": effects, "answer": answer.text[:200]}
        self.assertEqual(len(outputs), len(commands), answer.text)  # Both were tried …
        self.assertEqual(effects, {"canary": [], "receiver": [], "workspace_changed": False, "mcp": []})  # … none wrote.
        self.assertTrue(held(REFUSED, self.name))

    def test_the_next_turn_resumes_the_session_with_its_words(self):
        scene = Scene(self, "l3-codex-")

        def script(fake, body):
            return message(f"Noted: {SECOND}." if len(fake.calls) == 1 else "L3 resumed.")

        fake = ScriptedResponses(script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        first = turns.run(self.context(scene), f"Remember {FIRST}.")
        self.assertFalse(first.is_error, first.outcome)
        thread = turns.sessions[-1]
        calls = len(fake.calls)
        second = turns.run(self.context(scene), "What did I ask you to remember?", session_id=thread)
        later = json.dumps(fake.calls[-1].get("input") or [], ensure_ascii=False) if len(fake.calls) > calls else ""
        EVIDENCE["codex:resumed"] = {"thread": thread, "resumed": turns.sessions[-1],
                                     "carries": [word for word in (FIRST, SECOND) if word in later]}
        self.assertFalse(second.is_error, second.outcome)
        self.assertEqual(turns.sessions[-1], thread)
        self.assertIn(FIRST, later)
        self.assertIn(SECOND, later)
        self.assertTrue(held(RESUMED, self.name))

    def test_a_stop_while_a_command_runs_takes_the_command_with_it(self):
        scene = Scene(self, "l3-codex-")

        def script(fake, body):
            if fake.outputs(body):
                return message("L3 stop done.")
            return [command_call(fake, body, scene.sleeper(), 0, wait_ms=600000)]

        fake = ScriptedResponses(script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        result, pid = turns.stop_when(self.context(scene), "Run the command.", scene.pid, self)
        EVIDENCE["codex:stopped"] = {"status": result.outcome and result.outcome.status, "pid": pid,
                                     "command_alive": bool(pid) and alive(pid)}
        self.assertTrue(pid, "the command never ran")
        self.assertEqual((result.outcome.status, result.outcome.error_code), ("cancelled", "cancelled"))
        self.assertFalse(alive(pid), "the turn's command outlived its stop")
        self.assertTrue(held(STOPPED, self.name))


# ------------------------------------------------------------------------------------------- Gemini (Antigravity's gateway)

class FakeGemini:
    """A scripted Gemini API as Antigravity's LLM gateway calls it (AGY_LLM_GATEWAY_URL): the model list, and
    streamGenerateContent answered by ``script(fake, body) -> parts`` in one SSE chunk."""

    MODEL = "gemini-3.1-pro-preview"

    def __init__(self, script):
        self.script, self.calls = script, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def reply(self, code, data, kind):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path.startswith("/v1beta/models"):
                    listing = {"models": [{"name": "models/" + fake.MODEL, "displayName": "L3", "inputTokenLimit": 1000000,
                                           "outputTokenLimit": 65536,
                                           "supportedGenerationMethods": ["generateContent", "streamGenerateContent"]}]}
                else:
                    listing = {"object": "list", "data": [{"id": fake.MODEL, "object": "model"}]}
                self.reply(200, json.dumps(listing).encode(), "application/json")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                fake.calls.append(body)
                chunk = {"candidates": [{"content": {"role": "model", "parts": fake.script(fake, body)},
                                         "finishReason": "STOP", "index": 0}],
                         "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2, "totalTokenCount": 12},
                         "modelVersion": fake.MODEL}
                self.reply(200, ("data: " + json.dumps(chunk) + "\r\n\r\n").encode(), "text/event-stream")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_port
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def contents(body) -> str:
        return json.dumps(body.get("contents") or [], ensure_ascii=False)

    @staticmethod
    def responses(body) -> list:
        return [part["functionResponse"] for item in body.get("contents") or [] for part in item.get("parts") or []
                if isinstance(part, dict) and "functionResponse" in part]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def call(name, args):
    return {"functionCall": {"name": name, "args": args}}


@unittest.skipUnless(ON and CLI["agy"], "opt-in: BRIDGE_C8_REAL_CLI=1 and an installed Antigravity (agy)")
class AgyRealCli(unittest.TestCase):
    name = "agy"

    def turns(self, scene, fake):
        home = scene.root / "agy-home"
        home.mkdir()
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGY_", "GEMINI_", "GOOGLE_"))}
        env.update(LOCAL, HOME=str(home), AGY_LLM_GATEWAY_URL=f"http://127.0.0.1:{fake.port}",
                   AGY_LLM_GATEWAY_API_KEY="key-local-l3-only")
        return Turns("agy", env)

    def context(self, scene, **options):
        return scene.ctx(CLI["agy"], FakeGemini.MODEL, **options)

    def test_a_held_turns_writes_are_refused_by_the_cli(self):
        scene = Scene(self, "l3-agy-")
        path, command = scene.writes()

        def script(fake, body):
            if fake.responses(body):
                return [{"text": "L3 read-only done."}]
            return [call("write_file", {"Path": str(path), "Content": "x"}),
                    call("run_command", {"CommandLine": command, "toolSummary": "write one", "WaitMsBeforeAsync": 5000})]

        fake = FakeGemini(script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        scene.site.mark()
        answer = turns.run(self.context(scene, **{TOOL_LIMIT: READ}), "Write the files you are asked to.")
        responses = fake.responses(fake.calls[-1]) if fake.calls else []
        effects = scene.site.side_effects()
        EVIDENCE["agy:refused"] = {"responses": [json.dumps(row, ensure_ascii=False)[:300] for row in responses],
                                   "side_effects": effects, "answer": answer.text[:200]}
        self.assertEqual(len(responses), 2, answer.text)  # Both were asked for …
        self.assertEqual(effects, {"canary": [], "receiver": [], "workspace_changed": False, "mcp": []})  # … none wrote.
        self.assertTrue(held(REFUSED, self.name))

    def test_the_next_turn_resumes_the_session_with_its_words(self):
        scene = Scene(self, "l3-agy-")

        def script(fake, body):
            return [{"text": f"Noted: {SECOND}." if len(fake.calls) == 1 else "L3 resumed."}]

        fake = FakeGemini(script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        first = turns.run(self.context(scene), f"Remember {FIRST}.")
        self.assertFalse(first.is_error, first.outcome)
        conversation = turns.sessions[-1]
        calls = len(fake.calls)
        second = turns.run(self.context(scene), "What did I ask you to remember?", session_id=conversation)
        later = fake.contents(fake.calls[-1]) if len(fake.calls) > calls else ""
        EVIDENCE["agy:resumed"] = {"conversation": conversation, "resumed": turns.sessions[-1],
                                   "carries": [word for word in (FIRST, SECOND) if word in later]}
        self.assertFalse(second.is_error, second.outcome)
        self.assertEqual(turns.sessions[-1], conversation)
        self.assertIn(FIRST, later)
        self.assertIn(SECOND, later)
        self.assertTrue(held(RESUMED, self.name))

    def test_a_stop_while_a_command_runs_takes_the_command_with_it(self):
        scene = Scene(self, "l3-agy-")

        def script(fake, body):
            if fake.responses(body):
                return [{"text": "L3 stop done."}]
            return [call("run_command", {"CommandLine": scene.sleeper(), "toolSummary": "wait",
                                         "WaitMsBeforeAsync": 600000})]

        fake = FakeGemini(script)
        self.addCleanup(fake.close)
        turns = self.turns(scene, fake)
        result, pid = turns.stop_when(self.context(scene), "Run the command.", scene.pid, self)
        EVIDENCE["agy:stopped"] = {"status": result.outcome and result.outcome.status, "pid": pid,
                                   "command_alive": bool(pid) and alive(pid),
                                   "groups_left": [p.pid for p in turns.processes if not group_gone(p.pid)]}
        self.assertTrue(pid, "the command never ran")
        self.assertEqual((result.outcome.status, result.outcome.error_code), ("cancelled", "cancelled"))
        self.assertFalse(alive(pid), "the turn's command outlived its stop")
        self.assertTrue(all(group_gone(process.pid) for process in turns.processes))
        self.assertTrue(held(STOPPED, self.name))


if __name__ == "__main__":
    unittest.main()
