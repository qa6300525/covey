"""常驻浏览器 without a browser (docs/browser.md): who drives a page (core/browser_drive.py) and which clicks wait for the
owner; the browser tools' MCP server (core/browser_mcp.py) against a stand-in service on the socket; which turns get the
tools (core/browser_client.py ``mcp_server``, app/turns/runs.py ``_inject_browser``) and that they stay behind the
Bridge's own servers and out of Claude Code's eager load; the Manager keeping the service running, replacing it once
idle when its code changed, and stopping it when no service wants it (service/manager.py ``ensure_browser``)."""
from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.turns.runs import Runs
from covey.backends.agy import home as agy_home
from covey.backends.claude import argv as claude_argv
from covey.backends.codex import appserver
from covey.core import browser_client, browser_drive, browser_mcp, plugin_inject
from covey.core.browser_drive import APPROVE, CONFIRM, DENY, DONE, FREE, HANDOFF, HARNESS, HUMAN, Drive
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT
from covey.core.state import write_json
from covey.service import browser_host, manager
from support import exec_tempdir, make_context


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class DriveTest(unittest.TestCase):
    def setUp(self):
        self.clock = Clock()
        patch = mock.patch.object(browser_drive.time, "monotonic", self.clock)
        patch.start()
        self.addCleanup(patch.stop)
        self.drive = Drive()

    def test_the_harness_holds_while_it_calls_and_lets_go_after_the_lease(self):
        self.assertTrue(self.drive.harness_take())
        self.assertEqual(self.drive.state, HARNESS)
        self.clock.now += browser_drive.HARNESS_LEASE + 5  # A long call: the lease does not run out under it.
        self.assertEqual(self.drive.tick(), "")
        self.assertEqual(self.drive.state, HARNESS)
        self.drive.harness_done()
        self.clock.now += browser_drive.HARNESS_LEASE - 1
        self.assertEqual(self.drive.tick(), "")
        self.clock.now += 2
        self.assertEqual(self.drive.tick(), "lease")
        self.assertEqual(self.drive.state, FREE)

    def test_the_owner_takes_over_at_once_and_the_harness_only_waits(self):
        self.drive.harness_take()
        self.drive.takeover()  # While the Harness holds it: no asking, no waiting.
        self.assertEqual(self.drive.state, HUMAN)
        self.assertFalse(self.drive.harness_take())
        self.assertEqual(self.drive.state, HUMAN)
        self.drive.harness_done()  # A call that was under way ends: the owner keeps the page.
        self.assertEqual(self.drive.state, HUMAN)
        self.drive.release("好了")
        self.assertTrue(self.drive.harness_take())

    def test_giving_the_page_back_settles_the_handoff_with_the_note_not_a_confirm(self):
        handoff = self.drive.ask(HANDOFF, "请扫码登录")
        confirm = self.drive.ask(CONFIRM, "点击『提交』", {"name": "browser_click", "args": {"ref": "2"}})
        self.drive.takeover()
        settled = self.drive.release("码扫好了")
        self.assertEqual([request.id for request in settled], [handoff.id])
        self.assertEqual((handoff.decision, handoff.note), (DONE, "码扫好了"))
        self.assertEqual(confirm.decision, "")
        self.assertEqual([request.id for request in self.drive.pending()], [confirm.id])

    def test_a_handoff_answered_done_gives_the_page_back_and_a_bare_release_note_reaches_the_next_call(self):
        handoff = self.drive.ask(HANDOFF, "请扫码登录")
        self.drive.takeover()
        self.drive.answer(handoff.id, DONE, "扫好了")
        self.assertEqual(self.drive.state, FREE)
        self.assertEqual(self.drive.take_note(), "")  # The handoff took the words.
        self.drive.takeover()
        self.drive.release("我改了标题，你接着填")
        self.assertEqual(self.drive.take_note(), "我改了标题，你接着填")
        self.assertEqual(self.drive.take_note(), "")  # Read once.

    def test_a_request_nobody_answers_is_refused_and_one_caller_claims_an_answer(self):
        confirm = self.drive.ask(CONFIRM, "点击『提交』")
        self.clock.now += browser_drive.REQUEST_TTL - 1
        self.assertEqual(self.drive.tick(), "")
        self.clock.now += 2
        self.assertEqual(self.drive.tick(), "expired")
        self.assertEqual(confirm.decision, DENY)
        self.assertIn("没人回答", confirm.note)
        self.assertEqual(self.drive.pending(), [])
        self.assertTrue(self.drive.claim(confirm.id))
        self.assertFalse(self.drive.claim(confirm.id))  # A second waiter on it does not act again.

    def test_answers_are_checked(self):
        confirm = self.drive.ask(CONFIRM, "点击『发送』")
        with self.assertRaises(ValueError):
            self.drive.answer(confirm.id, DONE)  # A confirm is yes or no.
        with self.assertRaises(ValueError):
            self.drive.answer("nope", APPROVE)
        self.drive.answer(confirm.id, DENY, "先别发")
        self.assertEqual((confirm.decision, confirm.note), (DENY, "先别发"))
        with self.assertRaises(ValueError):
            self.drive.answer(confirm.id, APPROVE)  # Settled once.

    def test_an_idle_owner_is_warned_once_then_the_page_goes_back(self):
        handoff = self.drive.ask(HANDOFF, "输入验证码")
        self.drive.takeover()
        self.clock.now += browser_drive.HUMAN_IDLE - 1
        self.assertTrue(self.drive.touch())  # Input: the idle time starts again.
        self.clock.now += browser_drive.HUMAN_IDLE
        self.assertEqual(self.drive.tick(), "warn")
        self.assertTrue(self.drive.view()["warned"])
        self.assertEqual(self.drive.tick(), "")
        self.clock.now += browser_drive.HUMAN_GRACE
        self.assertEqual(self.drive.tick(), "returned")
        self.assertEqual(self.drive.state, FREE)
        self.assertEqual(handoff.decision, DONE)
        self.assertIn("没操作", handoff.note)

    def test_input_without_the_page_is_not_taken(self):
        self.assertFalse(self.drive.touch())
        self.assertEqual(self.drive.state, FREE)


class WriteReasonTest(unittest.TestCase):
    def test_what_changes_data_waits_for_the_owner(self):
        reason = browser_drive.write_reason
        self.assertIn("提交", reason("click", {"tag": "button", "type": "submit", "name": "提交"}))
        self.assertTrue(reason("click", {"tag": "button", "type": "", "name": "下一步", "in_form": True}))
        self.assertTrue(reason("click", {"tag": "div", "role": "button", "name": "同意"}))
        self.assertTrue(reason("click", {"tag": "a", "name": "Delete repository"}))
        self.assertTrue(reason("press", {"tag": "div", "name": "消息输入框", "editable": True}))
        self.assertTrue(reason("submit", {"tag": "input", "type": "text", "name": "标题", "in_form": True, "editable": True}))
        # A chat box sends on Enter with no form around it.
        self.assertTrue(reason("press", {"tag": "input", "type": "text", "name": "说点什么", "editable": True}))

    def test_reading_and_moving_around_do_not(self):
        reason = browser_drive.write_reason
        self.assertEqual(reason("click", {"tag": "a", "name": "去表单"}), "")
        self.assertEqual(reason("click", {"tag": "button", "type": "button", "name": "展开", "in_form": True}), "")
        self.assertEqual(reason("submit", {"tag": "input", "type": "search", "name": "", "in_form": True}), "")
        self.assertEqual(reason("press", {"tag": "input", "type": "text", "name": "搜索文档", "in_form": True}), "")
        self.assertEqual(reason("press", {"tag": "input", "type": "text", "name": "名字", "editable": True, "hint": "search"}), "")
        self.assertEqual(reason("press", {"tag": "button", "name": "展开"}), "")
        self.assertEqual(reason("space", {"tag": "button", "name": "展开", "in_form": True, "type": "button"}), "")
        self.assertEqual(reason("space", {"tag": "textarea", "name": "发送消息", "editable": True}), "")  # A space typed.

    def test_a_key_on_a_button_asks_what_a_click_on_it_would(self):
        reason, action = browser_drive.write_reason, browser_drive.key_action
        self.assertEqual([action(key) for key in ("Enter", "NumpadEnter", "Control+Enter", "\r", "Space", " ", "Shift+Space")],
                         ["press", "press", "press", "press", "space", "space", "space"])
        self.assertEqual([action(key) for key in ("Tab", "Escape", "Control+A", "+", "s")], ["", "", "", "", ""])
        # Enter on a button outside any form, and Space on any button that submits, sends or deletes.
        self.assertIn("删除", reason("press", {"tag": "button", "name": "删除"}))
        self.assertIn("审批通过", reason("press", {"tag": "button", "type": "submit", "name": "审批通过"}))
        self.assertIn("提交", reason("space", {"tag": "button", "type": "submit", "name": "提交", "in_form": True}))
        self.assertIn("发送", reason("space", {"tag": "div", "role": "button", "name": "发送"}))
        self.assertIn("按空格", reason("space", {"tag": "input", "type": "submit", "name": "保存", "editable": True}))
        self.assertIn("按回车", reason("press", {"tag": "input", "type": "submit", "name": "确定", "editable": True}))


class FakeService:
    """A socket that answers like the 常驻浏览器: every request kept, ``answer(request)`` the reply."""

    def __init__(self, home: Path, answer):
        self.requests, self.answer = [], answer
        folder = browser_client.service_dir(home)
        folder.mkdir(parents=True)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        with browser_client.short(folder / browser_client.SOCKET) as name:
            self.server.bind(name)
        self.server.listen(4)
        self.path = folder / browser_client.SOCKET
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            with conn, conn.makefile("r", encoding="utf-8") as reader:
                request = json.loads(reader.readline())
                self.requests.append(request)
                conn.sendall((json.dumps({**self.answer(request), "done": True}, ensure_ascii=False) + "\n").encode())

    def close(self):
        with contextlib.suppress(OSError):
            self.server.shutdown(socket.SHUT_RDWR)  # Wakes the thread in accept, which close alone does not.
        self.server.close()
        self.thread.join(5)
        self.path.unlink(missing_ok=True)


class McpTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "web-browser"
        self.server = browser_mcp.Server(self.home, "topic-1")

    def rpc(self, method, params=None, request_id=1):
        return self.server.handle({"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}})

    def test_the_tools_listed_fit_a_small_budget(self):
        tools = self.rpc("tools/list")["result"]["tools"]
        self.assertEqual({tool["name"] for tool in tools}, {
            "browser_open", "browser_snapshot", "browser_click", "browser_type", "browser_press", "browser_scroll",
            "browser_screenshot", "browser_wait", "browser_close", "browser_ask_human"})
        # Antigravity loads a core server's tools eagerly within a shared budget (backends/agy/home.py EAGER_BYTES).
        self.assertLess(len(json.dumps(tools, ensure_ascii=False).encode()), 5000)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_a_call_goes_to_the_service_for_its_topic(self):
        service = FakeService(self.home, lambda request: {"ok": True, "text": "打开了", "data": {"path": "/x.png"}})
        self.addCleanup(service.close)
        result = self.rpc("tools/call", {"name": "browser_open", "arguments": {"url": "https://example.com"}})["result"]
        self.assertEqual(service.requests, [{"cmd": "tool", "topic": "topic-1", "name": "browser_open",
                                             "args": {"url": "https://example.com"}}])
        self.assertFalse(result["isError"])
        self.assertIn("打开了", result["content"][0]["text"])
        self.assertIn("/x.png", result["content"][0]["text"])

    def test_refusals_are_errors_the_model_reads(self):
        service = FakeService(self.home, lambda request: {"ok": False, "code": "human_driving", "text": "用户正在操作这个页面"})
        self.addCleanup(service.close)
        result = self.rpc("tools/call", {"name": "browser_click", "arguments": {"ref": "3"}})["result"]
        self.assertTrue(result["isError"])
        self.assertIn("用户正在操作", result["content"][0]["text"])
        self.assertTrue(self.rpc("tools/call", {"name": "browser_drive", "arguments": {}})["result"]["isError"])
        self.assertTrue(self.rpc("tools/call", {"name": "browser_open", "arguments": [1]})["result"]["isError"])
        self.assertEqual(len(service.requests), 1)

    def test_no_service_says_so(self):
        result = self.rpc("tools/call", {"name": "browser_snapshot", "arguments": {}})["result"]
        self.assertTrue(result["isError"])
        self.assertIn("没在运行", result["content"][0]["text"])


class TurnToolsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patch = mock.patch.object(browser_client, "ping", return_value={"ok": True})
        self.ping = patch.start()
        self.addCleanup(patch.stop)

    def ctx(self, **overrides):
        return make_context(self.root, **{"topic_id": "topic-1", **overrides})

    def test_a_topic_turn_on_this_machine_gets_them(self):
        server = browser_client.mcp_server(self.ctx())
        self.assertEqual(server["command"], sys.executable)
        self.assertEqual(server["args"][-2:], ["--topic", "topic-1"])
        self.assertTrue(server["args"][1].endswith("bin/covey_browser_mcp.py"))

    def test_turns_that_must_not_drive_a_browser_do_not(self):
        for limit in (CONSULT, PROXY, READ, LEAD):
            self.assertIsNone(browser_client.mcp_server(self.ctx(options={TOOL_LIMIT: limit})), limit)
        self.assertIsNone(browser_client.mcp_server(self.ctx(device="mac")))
        self.assertIsNone(browser_client.mcp_server(self.ctx(topic_id="")))

    def test_only_while_the_service_runs(self):
        self.ping.side_effect = browser_client.Unreachable("no socket")  # Not running: an old Manager never starts it.
        self.assertIsNone(browser_client.mcp_server(self.ctx()))
        self.ping.side_effect = TimeoutError("slow")  # Took the ping, answers slowly: it runs.
        self.assertIsNotNone(browser_client.mcp_server(self.ctx()))
        self.assertEqual(self.ping.call_args.kwargs["timeout"], browser_client.PING_SECONDS)

    def test_runs_put_them_after_the_bridges_own_and_before_a_plugins(self):
        fake = mock.Mock(slim=mock.Mock(return_value=False))
        ctx = self.ctx(options={"mcp_config": {"mcpServers": {"plug-a": {"command": "/x"}, "bridge_workspace": {"command": "/y"}}},
                                plugin_inject.MCP_META_OPTION: {"plug-a": {"plugin_id": "a"}}})
        done = Runs._inject_browser(fake, ctx, None)
        self.assertEqual(list(done.options["mcp_config"]["mcpServers"]), ["bridge_workspace", "bridge_browser", "plug-a"])
        fake.slim.return_value = True  # The butler's or a lead's turn.
        self.assertIs(Runs._inject_browser(fake, ctx, None), ctx)

    def test_the_three_harnesses_get_the_same_tools(self):
        ctx = Runs._inject_browser(mock.Mock(slim=mock.Mock(return_value=False)), self.ctx(), None)
        server = ctx.options["mcp_config"]["mcpServers"][browser_client.MCP_SERVER]
        # Claude Code: its --mcp-config.
        self.assertIn(browser_client.MCP_SERVER, plugin_inject.effective_mcp_config(ctx)["mcpServers"])
        # Codex: a stdio server of the thread, given as long as the Bridge's own tools.
        config = appserver.bridge_servers(ctx)
        self.assertEqual(config["mcp_servers.bridge_browser.args"], server["args"])
        self.assertEqual(config["mcp_servers.bridge_browser.tool_timeout_sec"], appserver.BRIDGE_TOOL_SECONDS)
        # Antigravity: its home's MCP file, the tools listed by the server itself and loaded with the session like a
        # core server's; the turn is still a worker's, not the butler's.
        home_config = agy_home.home_config(ctx)
        servers, listed = agy_home.agy_servers(home_config, dict(os.environ))
        self.assertEqual(set(listed[browser_client.MCP_SERVER]), browser_mcp.NAMES)
        self.assertEqual(set(servers[browser_client.MCP_SERVER]["tools"]), browser_mcp.NAMES)
        self.assertGreaterEqual(servers[browser_client.MCP_SERVER]["timeoutSeconds"], browser_mcp.CALL_SECONDS)
        self.assertFalse(agy_home.is_coordinator_turn(config=home_config))

    def test_claude_code_finds_them_through_tool_search(self):
        servers = {"bridge_browser": {"command": "/x", "args": [], "env": {}}}
        ctx = self.ctx(options={"mcp_config": {"mcpServers": servers}})
        self.assertNotIn("ENABLE_TOOL_SEARCH", claude_argv.turn_env(ctx, {}))
        ctx = self.ctx(options={"mcp_config": {"mcpServers": {**servers, "bridge": {"command": "/b"}}}})
        self.assertEqual(claude_argv.turn_env(ctx, {})["ENABLE_TOOL_SEARCH"], "false")


STUB = r'''
import json, os, socket, sys, time
home = sys.argv[sys.argv.index("--home") + 1]
folder = os.path.join(home, "service")
os.makedirs(folder, exist_ok=True)
with open(os.path.join(folder, "stub-starts"), "a") as f:
    f.write(f"{os.getpid()} {sys.argv[2]} {os.environ.get('SECRET_TOKEN', '')}\n")
if os.path.exists(os.path.join(folder, "die")):
    sys.exit(3)
server = socket.socket(socket.AF_UNIX)
os.chdir(folder)  # A long temporary path does not fit a socket address.
path = "browser.sock"
if os.path.exists(path):
    os.unlink(path)
server.bind(path)
server.listen(4)
while True:
    conn, _ = server.accept()
    with conn, conn.makefile("r") as reader:
        cmd = json.loads(reader.readline())["cmd"]
        state = json.load(open(os.path.join(folder, "stub.json")))
        said = {"ok": True, "version": state["version"], "busy": state["busy"], "pid": os.getpid(), "done": True}
        if state.get("code"):
            said["code"] = state["code"]
        conn.sendall((json.dumps(said) + "\n").encode())
    if cmd == "stop":
        os.unlink(path)
        sys.exit(0)
'''


class ManagerTest(unittest.TestCase):
    def setUp(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        self.root, self.data = base / "services-root", base / "data"
        self.home = self.data / "web-browser"
        python = self.data / "proxy-web" / "venv" / "bin" / "python"
        python.parent.mkdir(parents=True)
        (base / "stub.py").write_text(STUB)
        python.write_text(f"#!/bin/sh\nexec {sys.executable} {base / 'stub.py'} \"$@\"\n")
        python.chmod(0o755)
        self.logged = []
        for patch in (mock.patch.object(manager, "say", self.logged.append), mock.patch.object(manager, "BROWSER_CHECK", 0),
                      mock.patch.dict(os.environ, {"SECRET_TOKEN": "must-not-reach-the-browser"})):
            patch.start()
            self.addCleanup(patch.stop)
        self.manager = manager.Manager(self.root, base_delay=0, max_delay=0)
        self.addCleanup(self.stop_all)
        self.stub(browser_host.code_version(), False)

    def stub(self, version, busy, code=""):
        folder = browser_client.service_dir(self.home)
        folder.mkdir(parents=True, exist_ok=True)
        write_json(folder / "stub.json", {"version": version, "busy": busy, "code": code})

    def stop_all(self):
        child = self.manager.browser["child"]
        if child is not None and child.poll() is None:
            child.kill()
            child.wait()

    def manifest(self, desired="running", command=()):
        write_json(self.root / "services" / "s1.json", {"id": "s1", "desired_state": desired, "generation": 1,
                                                       "command": ["/usr/bin/python3", "-B", *command],
                                                       "environment": {"COVEY_DATA_HOME": str(self.data)}})

    def answering(self):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                return browser_client.ping(self.home)
            except browser_client.Unreachable:
                time.sleep(0.05)
        self.fail("the stub service did not answer")

    def starts(self):
        path = browser_client.service_dir(self.home) / "stub-starts"
        return path.read_text().splitlines() if path.exists() else []

    def test_nothing_runs_without_a_service_that_wants_it(self):
        self.manager.ensure_browser()
        self.assertIsNone(self.manager.browser["child"])
        self.manifest(desired="stopped")
        self.manager.ensure_browser()
        self.assertEqual(self.starts(), [])

    def test_started_once_and_kept_with_only_what_a_browser_needs(self):
        self.manifest()
        self.manager.ensure_browser()
        self.answering()
        self.manager.ensure_browser()
        self.manager.ensure_browser()
        starts = self.starts()
        self.assertEqual(len(starts), 1)
        self.assertNotIn("must-not-reach", starts[0])  # Not the Manager's whole environment.

    def test_replaced_once_idle_when_its_code_changed(self):
        self.manifest()
        self.stub("old", True)
        self.manager.ensure_browser()
        self.answering()
        self.manager.ensure_browser()  # Busy: its pages are left alone.
        self.assertEqual(len(self.starts()), 1)
        self.stub("old", False)
        self.manager.ensure_browser()  # Idle now: told to stop.
        self.manager.browser["child"].wait(5)
        self.stub(browser_host.code_version(), False)
        self.manager.ensure_browser()
        self.answering()
        self.assertEqual(len(self.starts()), 2)
        self.assertTrue(any("stopped: code=None version=old" in line for line in self.logged))

    def test_an_exit_at_once_backs_off(self):
        self.manifest()
        (browser_client.service_dir(self.home) / "die").write_text("")
        with mock.patch.object(self.manager, "base_delay", 60), mock.patch.object(self.manager, "max_delay", 60):
            self.manager.ensure_browser()
            self.manager.browser["child"].wait(5)
            self.manager.ensure_browser()  # Sees the exit: not before the delay.
            self.manager.ensure_browser()
        self.assertEqual(len(self.starts()), 1)
        self.assertTrue(any("starting again in 60s" in line for line in self.logged))

    def release(self, name, changed=False):
        """A release folder as a deploy leaves it: the service's sources, its entry, its Bridge's entry."""
        release = self.root.parent / "releases" / name
        for source in browser_host.CODE_SOURCES:
            target = release / "covey" / source
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((browser_host.RELEASE / "covey" / source).read_bytes() + (b"# changed\n" if changed else b""))
        for entry in ("covey_browser.py", "covey_bridge.py"):
            (release / "bin").mkdir(exist_ok=True)
            (release / "bin" / entry).write_text("")
        return release

    def test_it_runs_the_release_the_service_runs_and_follows_a_deploy(self):
        old, new = self.release("old"), self.release("new", changed=True)
        self.assertNotEqual(browser_host.code_version(old), browser_host.code_version(new))
        self.manifest(command=[str(old / "bin" / "covey_bridge.py")])
        self.stub(browser_host.code_version(old), False)
        self.manager.ensure_browser()
        self.answering()
        self.manager.ensure_browser()
        self.assertEqual([line.split()[1] for line in self.starts()], [str(old / "bin" / "covey_browser.py")])
        self.manifest(command=[str(new / "bin" / "covey_bridge.py")])  # A deploy: the Manager stays, the release changes.
        self.manager.ensure_browser()  # Idle and older: told to stop.
        self.manager.browser["child"].wait(5)
        self.stub(browser_host.code_version(new), False)
        self.manager.ensure_browser()
        self.answering()
        self.assertEqual([line.split()[1] for line in self.starts()],
                         [str(old / "bin" / "covey_browser.py"), str(new / "bin" / "covey_browser.py")])
        # A Bridge release from before the service: the Manager's own release runs it.
        self.assertEqual(browser_host.bridge_release(["/x/releases/r0/bin/covey_bridge.py"]), browser_host.RELEASE)

    def test_the_files_every_manager_hashes_never_change(self):
        """A deploy does not replace the Manager: it hashes a new release with the list of the code it started with. The
        service's ``version`` is that list's hash, so a Manager of any release sees it run its release's code; with a longer
        list it read as other code to every older Manager, which stopped it again and again (2026-12-12, the 直连实时通道's
        file added to the list). Files added since go in CODE_SOURCES (``code``)."""
        self.assertEqual(browser_host.SOURCES, ("service/browser_host.py", "core/browser_drive.py", "core/browser_client.py"))
        self.assertEqual(browser_host.CODE_SOURCES[:len(browser_host.SOURCES)], browser_host.SOURCES)
        self.assertIn("service/browser_live.py", browser_host.CODE_SOURCES)

    def test_a_service_that_says_its_code_is_judged_by_all_of_it(self):
        new = self.release("new")
        self.manifest(command=[str(new / "bin" / "covey_bridge.py")])
        whole = browser_host.code_version(new, browser_host.CODE_SOURCES)
        self.stub(browser_host.code_version(new), False, code=whole)
        self.manager.ensure_browser()
        self.answering()
        for _ in range(3):
            self.manager.ensure_browser()  # Its code is the release's: kept, not stopped and started again.
        self.assertEqual(len(self.starts()), 1)
        self.assertFalse(any("stopped" in line for line in self.logged))
        self.stub(browser_host.code_version(new), False, code="other")  # Only the channel's file differs.
        self.manager.ensure_browser()
        self.manager.browser["child"].wait(5)
        self.assertTrue(any(f"stopped: code=other version={browser_host.code_version(new)} -> {whole}" in line
                            for line in self.logged))
        self.assertTrue(browser_host.runs_other_code({"version": "old"}, new))  # A service from before ``code``.
        self.assertFalse(browser_host.runs_other_code({"version": browser_host.code_version(new)}, new))

    def test_stopped_when_no_service_wants_it(self):
        self.manifest()
        self.manager.ensure_browser()
        self.answering()
        self.manifest(desired="stopped")
        self.manager.ensure_browser()
        self.manager.browser["child"].wait(5)
        self.assertTrue(any("no service wants it" in line for line in self.logged))


class FakePage:
    """Stands for a Playwright page in the service's own logic: what was done to it, in order, into ``done``."""

    def __init__(self, done, url="https://example.test/"):
        self.done, self.url = done, url
        self.mouse = mock.Mock(move=mock.AsyncMock(side_effect=lambda x, y: done.append(f"owner {x},{y}")))
        self.closed = mock.AsyncMock()

    def once(self, event, callback):
        pass

    async def close(self):
        await self.closed()


class HostTest(unittest.IsolatedAsyncioTestCase):
    """The service's own logic with stand-ins for Chromium (service/browser_host.py): the profile's holds, the pages'
    locks and timeouts, the housekeeping loop and the frames' one writer."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.host = browser_host.Host(Path(tmp.name) / "web-browser")
        self.service = browser_host.Service(self.host)
        self.done = []

    def page_for(self, topic):
        session = browser_host.Session(topic)
        session.pages.append(FakePage(self.done))
        self.host.sessions[topic] = session
        return session

    async def test_each_program_resumes_its_own_hold_of_the_profile(self):
        first = (await self.service.c_release({"hold": 60}, None, None))["lease"]
        second = (await self.service.c_release({"hold": 60}, None, None))["lease"]
        self.assertNotEqual(first, second)
        # One that failed to get its turn gives its hold back: the other's still keeps the profile.
        self.assertTrue((await self.service.c_resume({"lease": second}, None, None))["held"])
        self.assertEqual(self.host.browser_state(), "held")
        self.assertFalse((await self.service.c_resume({"lease": "nope"}, None, None))["ended"])
        answer = await self.service.c_resume({"lease": first}, None, None)
        self.assertEqual((answer["ended"], answer["held"]), (True, False))
        # A client from before leases names none: each resume ends one hold, the oldest.
        for _ in range(2):
            await self.service.c_release({"hold": 60}, None, None)
        await self.service.c_resume({}, None, None)
        self.assertEqual(self.host.browser_state(), "held")
        await self.service.c_resume({}, None, None)
        self.assertEqual(self.host.browser_state(), "off")
        # A program that died holding the profile: its hold ran out, and the next program's bare resume ends its own.
        self.host.holds["gone"] = time.monotonic() - 1
        await self.service.c_release({"hold": 60}, None, None)
        self.assertTrue((await self.service.c_resume({}, None, None))["ended"])
        self.assertEqual(self.host.browser_state(), "off")

    async def test_a_call_waits_for_the_profile_without_holding_starting_and_wakes_at_resume(self):
        lease = self.host.hold(5)
        waiting = asyncio.ensure_future(self.host.held_off())
        await asyncio.sleep(0.2)
        self.assertFalse(waiting.done())
        self.assertFalse(self.host.starting.locked())  # release and stop are not kept waiting behind it.
        started = time.monotonic()
        await self.service.c_resume({"lease": lease}, None, None)
        await asyncio.wait_for(waiting, 2)
        self.assertLess(time.monotonic() - started, 1)
        self.host.hold(browser_host.BUSY_WAIT + 30)
        with self.assertRaises(browser_host.Failure) as caught:
            await self.host.held_off()
        self.assertEqual(caught.exception.code, "profile_held")

    async def test_a_page_that_closed_itself_is_no_page_and_never_none(self):
        session = self.page_for("A")
        session.pages.clear()  # window.close() on its only page: the session stays, its page goes.
        with self.assertRaises(browser_host.Failure) as caught:
            self.service.tools.still_open(session)
        self.assertEqual(caught.exception.code, "no_page")
        answer = await self.service.tools.call("A", "browser_snapshot", {})
        self.assertEqual(answer["code"], "no_page")

    async def test_a_call_that_never_ends_gives_up_and_lets_the_page_go(self):
        session = self.page_for("A")

        async def stuck(tools, topic, args):
            async with tools.driving(session):
                await asyncio.Event().wait()  # A page whose script loops: nothing ever answers.
        with mock.patch.object(browser_host, "CALL_MAX", 0.3), mock.patch.object(browser_host.Tools, "t_snapshot", stuck):
            answer = await asyncio.wait_for(self.service.tools.call("A", "browser_snapshot", {}), 5)
        self.assertEqual(answer["code"], "page_hung")
        self.assertFalse(session.lock.locked())
        self.assertFalse(session.acting.locked())
        self.assertEqual(session.drive.active, 0)

    async def test_a_page_script_that_never_answers_is_given_up(self):
        never = asyncio.get_running_loop().create_future()
        with mock.patch.object(browser_host, "JS_SECONDS", 0.2):
            with self.assertRaises(browser_host.Failure) as caught:
                await browser_host.within(never)
        self.assertEqual(caught.exception.code, "page_hung")

    async def test_the_owners_input_waits_for_the_harness_step_under_way(self):
        session = self.page_for("A")

        async def harness():
            async with self.service.tools.driving(session):
                self.done.append("harness starts")
                await asyncio.sleep(0.3)
                self.done.append("harness ends")
        step = asyncio.ensure_future(harness())
        await asyncio.sleep(0.05)
        answer = await self.service.human("A", "input", {"takeover": True, "events": [{"type": "move", "x": 1, "y": 2}]})
        await step
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(self.done, ["harness starts", "harness ends", "owner 1.0,2.0"])

    async def test_housekeeping_goes_on_past_a_round_that_fails(self):
        self.page_for("A")
        rounds = []

        async def look(session):
            rounds.append(session.topic)
            if len(rounds) == 1:
                raise OSError(116, "Stale file handle")
            self.host.stopping.set()
        with mock.patch.object(self.host, "look", look), mock.patch.object(self.host, "write_state"), \
                mock.patch.object(browser_host, "log") as logged:
            await asyncio.wait_for(self.host.tend(), 5)
        self.assertEqual(rounds, ["A", "A"])
        self.assertIn("Stale file handle", logged.call_args_list[0].args[0])

    async def test_frames_go_out_one_write_at_a_time_in_their_order(self):
        session = self.page_for("A")
        self.host.context = object()
        writing, most, said = 0, 0, []

        async def say(payload):
            nonlocal writing, most
            writing += 1
            most = max(most, writing)
            await asyncio.sleep(0.02)  # A slow client: the connection drains.
            said.append(payload["frame"])
            writing -= 1

        class Cast:
            def __init__(self, context, page, emit, **kwargs):
                self.emit, self.seq = emit, 0

            async def start(self):
                for _ in range(3):
                    self.seq += 1
                    self.emit(self.seq, "jpeg", {})

            async def ack(self, seq):
                pass

            async def stop(self):
                pass

        async def readline():  # The client goes after a while.
            await asyncio.sleep(0.3)
            return b""
        reader = mock.Mock(readline=readline)
        with mock.patch.object(browser_host.browser_live, "Screencast", Cast):
            answer = await self.service.c_frames({"topic": session.topic}, reader, say)
        self.assertEqual(answer["frames"], 3)
        self.assertEqual(said, [1, 2, 3])
        self.assertEqual(most, 1)

    async def test_a_page_that_does_not_open_says_which_address_and_why(self):
        page = UnreachablePage(self.done)
        context = mock.Mock(new_page=mock.AsyncMock(return_value=page))
        with mock.patch.object(self.host, "browser", mock.AsyncMock(return_value=context)):
            answer = await self.service.tools.call("A", "browser_open", {"url": "https://docs.example.test/pricing"})
        self.assertEqual(answer["code"], "nav_error")
        # The redirect's target is what failed, said in words with its code; not Playwright's call log.
        self.assertTrue(answer["text"].startswith(
            "打不开 https://learn.example.test/docs/pricing（https://docs.example.test/pricing 跳转到了这里）：浏览器经代理上网"),
            answer["text"])
        self.assertIn("net::ERR_TUNNEL_CONNECTION_FAILED", answer["text"])
        self.assertNotIn("Call log", answer["text"])
        # Chromium's error page, drawn blank by the headless shell, is written over with the same.
        page.commit_error_page()
        for _ in range(50):
            if page.set_content.await_count:
                break
            await asyncio.sleep(0.01)
        body = page.set_content.await_args.args[0]
        self.assertIn("<title>打不开 learn.example.test</title>", body)
        self.assertIn("https://learn.example.test/docs/pricing", body)
        self.assertIn("代理没连通这个网站", body)
        # A later navigation that goes through forgets the failure.
        page.url = page.main_frame.url = "https://example.test/"
        page.handlers["framenavigated"](page.main_frame)
        self.assertEqual(self.host.sessions["A"].failed, {})

    async def test_a_title_given_up_mid_navigation_leaves_no_answer_unread(self):
        # Playwright waits for a page's answer with asyncio.wait, which does not pass a cancel on: a title given up on
        # by cancelling leaves its answer, an error once the navigation ends, unread and logged at every look.
        loop = asyncio.get_running_loop()
        unread = []
        loop.set_exception_handler(lambda _loop, context: unread.append(context["message"]))
        self.addCleanup(loop.set_exception_handler, None)
        session = self.page_for("A")
        answers = []

        async def title():  # As Playwright's Channel._inner_send.
            answer = loop.create_future()
            answers.append(answer)
            done, _ = await asyncio.wait({answer})
            return next(iter(done)).result()
        session.page.title = title
        await self.host.look(session)
        self.assertEqual(len(answers), 1)
        answers.pop().set_exception(RuntimeError("Execution context was destroyed, most likely because of a navigation"))
        await asyncio.sleep(0.05)
        gc.collect()
        self.assertEqual(unread, [])


class UnreachablePage(FakePage):
    """A page whose navigation fails as Chromium's does through a proxy that cannot reach the site a redirect leads to:
    the request fails (``requestfailed``), then ``goto`` raises, then the error page commits (``commit_error_page``)."""

    def __init__(self, done):
        super().__init__(done, url="about:blank")
        self.handlers = {}
        self.main_frame = mock.Mock(url="about:blank")
        self.set_content = mock.AsyncMock()

    def on(self, event, callback):
        self.handlers[event] = callback

    def is_closed(self):
        return False

    async def goto(self, url, **kwargs):
        request = mock.Mock(url="https://learn.example.test/docs/pricing", failure="net::ERR_TUNNEL_CONNECTION_FAILED",
                            frame=self.main_frame)
        request.is_navigation_request.return_value = True
        self.handlers.get("requestfailed", lambda _request: None)(request)
        raise RuntimeError(f"Page.goto: net::ERR_TUNNEL_CONNECTION_FAILED at {url}\nCall log:\n  - navigating to \"{url}\"")

    def commit_error_page(self):
        self.url = self.main_frame.url = "chrome-error://chromewebdata/"
        self.handlers.get("framenavigated", lambda _frame: None)(self.main_frame)


if __name__ == "__main__":
    unittest.main()
