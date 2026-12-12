"""The butler's tool channel (docs/butler.md 工具通道): the MCP server in its session (core/butler_mcp.py through
bin/covey_butler_mcp.py, run as a process), the Bridge's loop that runs the calls (app/butler/butler_tools.py ButlerTools) and
the handlers of app/butler/butler_tools.py TOOLS on records written into a temporary state directory."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO
from support.records import write_job, state_dir, write_topic
from support.world import QuestionFixture
from test_question_followup import AnswerFollowUpFixture
from covey.app.butler import butler_tools
from covey.app.answers import answer_fields
from covey.app.butler.butler_env import ButlerEnv, reply
from covey.app.butler.butler_tools import PROXY_NOTE, REFUSED, ButlerTools
from covey.core import butler_mcp, butler_opened, butler_requests, butler, mcp_stdio
from covey.core.butler_tool_specs import NAMES
from covey.core.state import write_private_text
from covey.core.history_storage import append_history
from covey.core.topic_seen import SEEN_FILE

# The tool list the server is started with: the optional tools are off at 0 (unset means on).
SWITCHES_OFF = {"COVEY_KNOWLEDGE": "0", "COVEY_BUTLER_RULES": "0", "COVEY_PROJECTS": "0", "COVEY_PROJECT_TIDY": "off"}

CHAT = "oc_dm"
BUTLER = butler.butler_topic_id(CHAT)
NOW = time.time()


def runtime(chat=CHAT, logs=None):
    logs = [] if logs is None else logs
    return SimpleNamespace(
        log=logs.append,
        access=SimpleNamespace(owner_chat=lambda: chat, owner_space=lambda: chat,
                               feishu_owner_chat=lambda: chat, feishu_deliverable=lambda c: True,
                               owner_id=lambda: "ou_owner"),
        shutdown=threading.Event(),
    )


def make_env(state, *, chat=CHAT, logs=None, topics=None):
    topics = topics or SimpleNamespace(harnesses={}, default="claude", target=lambda *args: None)
    return ButlerEnv(runtime(chat, logs), topics, None, None, state_dir=Path(state), profile="unit")


def butler_job(state, key="main-1", status="running", chat=CHAT):
    return write_job(state, key, chat_id=chat, topic_id=butler.butler_topic_id(chat), job_id=1, status=status)


def iso(seconds):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


class McpServerTest(unittest.TestCase):
    """bin/covey_butler_mcp.py as Claude Code runs it: lines in, lines out."""

    def setUp(self):
        self.state = state_dir(self)

    def serve(self, messages, env):
        lines = "".join(json.dumps(m, ensure_ascii=False) + "\n" for m in messages)
        result = subprocess.run([sys.executable, "-B", str(REPO / "bin/covey_butler_mcp.py")], input=lines,
                                capture_output=True, text=True, timeout=60,
                                env={"PATH": os.environ.get("PATH", ""), **env})
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return {reply["id"]: reply for reply in map(json.loads, result.stdout.splitlines())}

    def bridge(self, answers, seen, stop):
        """A stand-in for the Bridge: answers each request it claims with ``answers[tool]``."""
        while not stop.is_set():
            for request in butler_requests.pending(self.state):
                if butler_requests.claim(self.state, request.id):
                    seen.append(request)
                    butler_requests.answer(self.state, request.id, answers[request.tool])
            stop.wait(0.01)

    def test_initialize_list_and_calls(self):
        seen, stop = [], threading.Event()
        worker = threading.Thread(target=self.bridge, args=({
            "topics_list": reply(True, "T1 · 标题", total=1),
            "topic_read": reply(False, "找不到话题“T9”")}, seen, stop))
        worker.start()
        self.addCleanup(worker.join)
        self.addCleanup(stop.set)
        replies = self.serve([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "claude-code"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
             "params": {"name": "topics_list", "arguments": {"group": "all"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call",
             "params": {"name": "topic_read", "arguments": {"topic": "T9"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "rm_rf", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 7, "method": "resources/list"},
        ], {butler.STATE_ENV: str(self.state), butler.JOB_ENV: "main-1", **SWITCHES_OFF})
        self.assertEqual(sorted(replies), [1, 2, 3, 4, 5, 6, 7])  # Nothing for the notification.
        init = replies[1]["result"]
        self.assertEqual(init["protocolVersion"], "2025-06-18")
        self.assertIn("tools", init["capabilities"])
        self.assertEqual(init["serverInfo"]["name"], butler_mcp.SERVER["name"])
        self.assertEqual(replies[2]["result"], {})
        tools = replies[3]["result"]["tools"]
        self.assertEqual([tool["name"] for tool in tools], list(NAMES))
        for tool in tools:
            self.assertEqual(set(tool), {"name", "description", "inputSchema"})
            self.assertEqual(tool["inputSchema"]["type"], "object")
        listed = replies[4]["result"]
        self.assertFalse(listed["isError"])
        self.assertEqual(listed["content"][0]["type"], "text")
        self.assertTrue(listed["content"][0]["text"].startswith("T1 · 标题\n\n"))
        self.assertEqual(json.loads(listed["content"][0]["text"].split("\n\n", 1)[1]), {"total": 1})
        self.assertEqual(replies[5]["result"], {"content": [{"type": "text", "text": "找不到话题“T9”"}], "isError": True})
        self.assertTrue(replies[6]["result"]["isError"])
        self.assertEqual(replies[7]["error"]["code"], mcp_stdio.NO_METHOD)
        # Each tools/call runs on a thread of its own: the Bridge may see them in either order.
        self.assertCountEqual([(r.tool, r.args, r.job_key) for r in seen],
                              [("topics_list", {"group": "all"}, "main-1"), ("topic_read", {"topic": "T9"}, "main-1")])
        self.assertEqual(list(butler_requests.folder(self.state).iterdir()), [])

    def test_an_older_protocol_is_answered_in_kind_and_an_unknown_one_with_the_newest(self):
        replies = self.serve([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}},
            {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}}], {})
        self.assertEqual(replies[1]["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(replies[2]["result"]["protocolVersion"], mcp_stdio.PROTOCOLS[0])

    def test_without_its_environment_every_call_says_what_is_missing(self):
        replies = self.serve([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "topics_list", "arguments": {}}}],
            {butler.STATE_ENV: str(self.state), **SWITCHES_OFF})
        self.assertEqual(len(replies[1]["result"]["tools"]), len(NAMES))
        result = replies[2]["result"]
        self.assertTrue(result["isError"])
        self.assertIn(butler.JOB_ENV, result["content"][0]["text"])
        self.assertNotIn(butler.STATE_ENV, result["content"][0]["text"])
        self.assertFalse((self.state / butler_requests.DIR).exists())  # Nothing was written for the Bridge.

    def test_bad_lines_get_errors_and_the_server_keeps_going(self):
        server = butler_mcp.Server({})
        out = []
        ping = json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"})
        butler_mcp.serve(server, ["not json\n", "[1]\n", ping + "\n"], out.append)
        codes = [json.loads(line).get("error", {}).get("code") for line in out]
        self.assertEqual(codes, [mcp_stdio.PARSE_ERROR, mcp_stdio.INVALID_REQUEST, None])

    def test_arguments_must_be_an_object(self):
        server = butler_mcp.Server({butler.STATE_ENV: "/s", butler.JOB_ENV: "k"},
                                 submit=mock.Mock(side_effect=AssertionError("not submitted")))
        answer = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                "params": {"name": "topics_list", "arguments": [1]}})
        self.assertTrue(answer["result"]["isError"])


class LoopTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        self.logs = []
        self.handler = mock.Mock(return_value=reply(True, "好"))
        self.tools = ButlerTools(make_env(self.state, logs=self.logs), {"topics_list": self.handler})

    def request(self, tool="topics_list", job_key="main-1", args=None):
        request_id = f"r{len(list(butler_requests.folder(self.state).glob('*.json')))}"
        butler_requests._write(butler_requests.folder(self.state) / f"{request_id}.json",
                             {"id": request_id, "tool": tool, "args": args or {}, "job_key": job_key,
                              "created_at": time.time()})
        return request_id

    def answer(self, request_id):
        return json.loads((butler_requests.folder(self.state) / f"{request_id}.answer.json").read_text())

    def test_only_with_the_switch_a_thread(self):
        with mock.patch.dict(os.environ, {butler.ENV: "0"}):
            self.assertEqual(self.tools.threads(), ())
        with mock.patch.dict(os.environ, {butler.ENV: "1"}):
            self.assertEqual([name for name, _ in self.tools.threads()], ["main-tools"])

    def test_the_running_butler_job_is_served_and_logged(self):
        butler_job(self.state)
        request_id = self.request(args={"group": "all"})
        self.tools.tick()
        self.assertEqual(self.answer(request_id), reply(True, "好"))
        called = self.handler.call_args.args
        self.assertEqual((called[1].tool, called[1].args), ("topics_list", {"group": "all"}))
        self.assertRegex(self.logs[-1], r"^main tool name=topics_list ok=True ms=\d+ job=main-1$")
        self.tools.tick()
        self.handler.assert_called_once()  # Claimed once, answered once.

    def test_calls_from_anything_but_the_running_butler_job_are_refused(self):
        butler_job(self.state, "ended", status="done")
        write_job(self.state, "topic-job", chat_id=CHAT, topic_id="ab" * 16, job_id=2, status="running")
        butler_job(self.state, "other-chat", chat="oc_other")
        ids = [self.request(job_key=key) for key in ("ended", "topic-job", "other-chat", "missing", "")]
        self.tools.tick()
        self.assertEqual([self.answer(i)["text"] for i in ids], [REFUSED] * 5)
        self.handler.assert_not_called()

    def test_no_private_chat_yet_refuses(self):
        butler_job(self.state)
        tools = ButlerTools(make_env(self.state, chat=""), {"topics_list": self.handler})
        request_id = self.request()
        tools.tick()
        self.assertEqual(self.answer(request_id)["text"], REFUSED)

    def test_an_unknown_tool_is_refused(self):
        butler_job(self.state)
        request_id = self.request(tool="topic_start")
        self.tools.tick()
        answer = self.answer(request_id)
        self.assertFalse(answer["ok"])
        self.assertIn("topic_start", answer["text"])

    def test_a_handler_that_raises_is_answered_and_the_loop_goes_on(self):
        butler_job(self.state)
        self.handler.side_effect = [RuntimeError("boom"), ValueError("话题 T9 不存在"), reply(True, "好")]
        first, second, third = self.request(), self.request(), self.request()
        self.tools.tick()
        answers = [self.answer(i) for i in (first, second, third)]
        self.assertEqual([a["ok"] for a in answers], [False, False, True])
        self.assertIn("RuntimeError", answers[0]["text"])
        self.assertIn("话题 T9 不存在", answers[1]["text"])
        self.assertTrue(any("failed: RuntimeError: boom" in line for line in self.logs))
        self.assertIn("ok=False", self.logs[1])

    def test_a_slow_call_of_one_turn_holds_up_no_other_turns_call(self):
        """T1037: a lead's project_checklist ran 836 s on the one loop thread and the butler's project_send, twice, was
        not taken in 120 s ("没有接"). The loop as the Bridge runs it (``run``) serves each turn's call on a thread of its own."""
        butler_job(self.state)
        butler_job(self.state, "lead-1")
        release, started = threading.Event(), threading.Event()

        def handler(env, request):
            if request.job_key == "lead-1":
                started.set()
                release.wait(10)
            return reply(True, request.job_key)
        tools = ButlerTools(make_env(self.state, logs=self.logs), {"topics_list": handler})
        loop = threading.Thread(target=tools.run, args=(SimpleNamespace(),), daemon=True)
        slow = self.request(job_key="lead-1")
        loop.start()
        self.addCleanup(lambda: (release.set(), tools.env.runtime.shutdown.set(), loop.join(10)))
        self.assertTrue(started.wait(5))
        fast = self.request(job_key="main-1")
        answered = butler_requests.folder(self.state) / f"{fast}.answer.json"
        for _ in range(60):
            if answered.exists():
                break
            time.sleep(0.05)
        self.assertTrue(answered.exists(), "the other turn's call waited behind the slow one")
        self.assertEqual(self.answer(fast)["text"], "main-1")
        self.assertFalse((butler_requests.folder(self.state) / f"{slow}.answer.json").exists())  # Still running.
        release.set()
        tools.env.runtime.shutdown.set()
        loop.join(10)
        self.assertEqual(self.answer(slow)["text"], "lead-1")  # A stop lets a call running finish (drain).

    def test_a_turns_next_call_waits_unclaimed_behind_its_call_running_and_workers_are_bounded(self):
        butler_job(self.state)
        release = threading.Event()
        handler = lambda env, request: release.wait(10) and reply(True, "好")
        tools = ButlerTools(make_env(self.state, logs=self.logs), {"topics_list": handler})
        tools.start = tools.threaded
        first = self.request()
        tools.tick()
        second = self.request()
        tools.tick()
        folder = butler_requests.folder(self.state)
        self.assertTrue((folder / f"{first}.taken").exists())
        self.assertFalse((folder / f"{second}.taken").exists())  # The server's give-up then says it never ran.
        for key in ("b", "c", "d", "e"):
            butler_job(self.state, key)
        others = {key: self.request(job_key=key) for key in ("b", "c", "d", "e")}
        tools.tick()
        taken = [key for key, request_id in others.items() if (folder / f"{request_id}.taken").exists()]
        self.assertEqual(len(taken), butler_tools.WORKERS - 1)  # main-1's call holds the fourth worker.
        release.set()
        tools.drain(5)
        for _ in range(3):
            tools.tick()
            tools.drain(5)
        self.assertEqual(self.answer(second)["text"], "好")
        self.assertTrue(all(self.answer(request_id)["ok"] for request_id in others.values()))

    def test_a_server_that_gives_up_while_the_bridge_is_busy_says_so(self):
        folder = butler_requests.folder(self.state)
        (folder / "running.json").write_text("{}")
        (folder / "running.taken").write_text("")
        answer = butler_requests.submit(self.state, "project_send", {}, job_key="main-1", timeout=0.01, poll=0.005)
        self.assertFalse(answer["ok"])
        self.assertIn("没排上", answer["text"])
        self.assertEqual(answer["data"], {"busy": 1})
        (folder / "running.answer.json").write_text("{}")
        answer = butler_requests.submit(self.state, "project_send", {}, job_key="main-1", timeout=0.01, poll=0.005)
        self.assertIn("可能在重启", answer["text"])

    def test_orphans_are_answered_uncertain_and_not_run(self):
        butler_job(self.state)
        request_id = self.request()
        self.assertTrue(butler_requests.claim(self.state, request_id))  # A previous process took it and stopped.
        self.tools.recover()
        self.assertEqual(self.answer(request_id), butler_requests.UNCERTAIN)
        self.tools.tick()
        self.handler.assert_not_called()

    def test_an_orphan_start_that_made_its_topic_names_it(self):
        butler_job(self.state)
        made = self.request(tool="topic_start", args={"title": "排查"})
        empty = self.request(tool="topic_start", args={"title": "另一个"})
        for request_id in (made, empty):
            self.assertTrue(butler_requests.claim(self.state, request_id))
        topic = "ab" * 32
        write_topic(self.state, topic_id=topic, chat_id="oc_x", topic_number=12)
        opened = butler_opened.record_path(self.state, SimpleNamespace(id=made))
        butler_opened.save(opened, {"request": made, "plan": {"harness": "codex"}, "topic_id": topic})
        butler_opened.save(butler_opened.record_path(self.state, SimpleNamespace(id=empty)),
                           {"request": empty, "plan": {"harness": "codex"}})  # Stopped before its topic was made.
        self.tools.recover()
        answer = self.answer(made)
        self.assertFalse(answer["ok"])
        self.assertEqual(answer["data"], {"uncertain": True, "topic_id": topic, "label": "T12"})
        self.assertIn("T12", answer["text"])
        self.assertIn("不要再开一个新话题", answer["text"])
        self.assertEqual(self.answer(empty), butler_requests.UNCERTAIN)
        self.assertIn(f"made={topic[:12]}", " ".join(self.logs))
        self.tools.tick()
        self.handler.assert_not_called()

    def test_run_recovers_then_polls_until_shutdown(self):
        butler_job(self.state)
        request_id = self.request()
        butler_requests.claim(self.state, request_id)
        fresh = self.request()
        runtime = self.tools.env.runtime
        runtime.shutdown.wait = lambda seconds: runtime.shutdown.set()  # One round.
        self.tools.run(SimpleNamespace())
        self.assertEqual(self.answer(request_id), butler_requests.UNCERTAIN)
        self.assertEqual(self.answer(fresh)["text"], "好")


class HandlerTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        self.harnesses = {"claude": SimpleNamespace(spec=SimpleNamespace(title="Claude Code"))}
        self.env = make_env(self.state, topics=SimpleNamespace(harnesses=self.harnesses, default="claude",
                                                               target=lambda *args: None))

    def topic(self, topic_id, number, title, *, workspace="bridge", jobs=(), chat=CHAT):
        write_topic(self.state, topic_id=topic_id, chat_id=chat, topic_number=number, harness_id="claude",
                    workspace_name=workspace, root_id="om_" + topic_id[:6])
        append_history(self.state / "topics" / topic_id / "history.jsonl", "user", title + "\n第二行")
        for job_id, fields in jobs:
            # A task card, as every job that ran has: the board's results are those (core/board_read.py).
            write_job(self.state, f"{topic_id[:6]}-{job_id}", chat_id=chat, topic_id=topic_id, job_id=job_id,
                      workspace_name=workspace, **{"card_message_id": f"om_card_{topic_id[:6]}{job_id}", **fields})

    def question(self, token, topic_id, questions, **fields):
        write_private_text(self.state / "questions" / (token + ".json"), json.dumps({
            "token": token, "topic_id": topic_id, "chat_id": CHAT, "job_id": 1, "status": "pending",
            "created_at": NOW - 60, "question_message_id": "om_q_" + token[:6], "questions": questions, **fields},
            ensure_ascii=False))

    def call(self, name, **args):
        return butler_tools.TOOLS[name](self.env, butler_requests.Request("r1", name, args, "main-1", NOW))

    def seed(self):
        self.topic("a1" * 16, 1, "修首页", jobs=[(1, {"status": "running", "user_text": "修首页", "phase": "改代码"})])
        self.topic("b2" * 16, 2, "查日志", jobs=[(2, {"status": "done", "user_text": "查日志", "final_text": "查完了\n没有异常"})])
        self.topic("c3" * 16, 3, "要不要发版", jobs=[(3, {"status": "done", "final_text": "等你定"})])
        self.question("q" * 16, "c3" * 16, [{"id": "ship", "question": "现在发版吗？", "options": [{"label": "发"}]}])
        self.topic("d4" * 16, 4, "很久以前", jobs=[(4, {"status": "done", "final_text": "旧的"})])
        path = self.state / "jobs"
        for record in path.glob("d4d4d4-4*.json"):
            data = json.loads(record.read_text())
            data["updated_at"] = iso(NOW - 10 * 86400)
            record.write_text(json.dumps(data))
        butler_job(self.state)

    def test_topics_list_groups(self):
        self.seed()
        listed = self.call("topics_list", group="all")
        lines = listed["text"].splitlines()
        self.assertTrue(listed["ok"])
        self.assertEqual([line.split(" · ")[0] for line in lines], ["T3", "T2", "T1", "T4"])
        self.assertEqual([line.split(" · ")[2] for line in lines], ["等你", "有结果没看", "在做", "更早"])
        self.assertIn("问：现在发版吗？", lines[0])
        self.assertIn("最后：查完了 没有异常", lines[1])  # Its reply's opening paragraph (core/checkpoint.py turn_summary).
        self.assertIn("在做：改代码", lines[2])
        self.assertIn("Claude Code", lines[2])
        self.assertTrue(lines[0].endswith("c3" * 16))
        self.assertNotIn(BUTLER, listed["text"])
        self.assertEqual([l.split(" · ")[0] for l in self.call("topics_list")["text"].splitlines()], ["T3", "T2", "T1"])
        self.assertEqual(self.call("topics_list", group="running")["text"].split(" · ")[0], "T1")
        self.assertEqual(self.call("topics_list", group="all", query="日志")["text"].split(" · ")[0], "T2")
        self.assertEqual(len(self.call("topics_list", group="all", limit=1)["text"].splitlines()), 2)  # And the count.

    def test_a_result_the_owner_has_seen_is_not_unread(self):
        self.seed()
        # T3 also ended unseen, but it asks a question: a topic is in one group.
        self.assertEqual(self.call("topics_list", group="result")["text"].split(" · ")[0], "T2")
        self.assertEqual(self.call("topics_list", group="result")["data"]["total"], 1)
        # Read after the job record was written: it has no timings, so it ended when written (its updated_at),
        # which comes long after NOW when this module runs late in a process that imported it first.
        write_private_text(self.state / SEEN_FILE, json.dumps({"b2" * 16: time.time() + 60}))
        self.assertEqual(self.call("topics_list", group="result")["data"]["total"], 0)

    def test_a_record_written_after_its_end_is_not_a_new_result(self):
        ended = NOW - 3600
        self.topic("b2" * 16, 2, "查日志", jobs=[(2, {"status": "done", "final_text": "查完了",
                                                     "timings": {"execution_finished": ended - 5, "delivered": ended}})])
        # Seen after it ended; the record's updated_at, written just now, is later than that.
        write_private_text(self.state / SEEN_FILE, json.dumps({"b2" * 16: ended + 60}))
        self.assertEqual(self.call("topics_list", group="result")["data"]["total"], 0)
        write_private_text(self.state / SEEN_FILE, json.dumps({"b2" * 16: ended - 60}))
        self.assertEqual(self.call("topics_list", group="result")["data"]["total"], 1)

    def test_topic_read(self):
        checkpoint = self.state / "cp.json"
        checkpoint.write_text(json.dumps({"phase": "验证", "completed": ["改完"], "next_step": "跑测试",
                                          "requires_user": True, "question": "要不要发版？"}), encoding="utf-8")
        self.topic("c3" * 16, 3, "发版", jobs=[(1, {"status": "done", "user_text": "第一轮", "final_text": "旧"}),
                                               (2, {"status": "done", "user_text": "第二轮", "final_text": "结论" * 400}),
                                               (3, {"status": "done", "user_text": "第三轮", "final_text": "等你定",
                                                    "checkpoint_path": str(checkpoint)})])
        self.question("q" * 16, "c3" * 16, [
            {"id": "ship", "header": "发版", "question": "现在发版吗？", "options": [{"label": "发"}, {"label": "不发"}]},
            {"id": "why", "question": "为什么？"}])
        read = self.call("topic_read", topic="T3")
        text = read["text"]
        self.assertTrue(read["ok"])
        self.assertNotIn("第一轮", text)
        self.assertIn("用户：第二轮", text)
        self.assertIn("结论" * 250 + "…", text)
        self.assertIn("检查点阶段：验证", text)
        self.assertIn("检查点下一步：跑测试", text)
        self.assertIn("检查点：在等用户", text)
        self.assertIn("[ship] 发版：现在发版吗？（单选）", text)
        self.assertIn("    · 不发", text)
        self.assertIn("[why] 为什么？（自由回答，没有选项）", text)
        self.assertEqual(read["data"]["pending_questions"], 1)
        self.assertIn("第一轮", self.call("topic_read", topic="c3" * 16, turns=5)["text"])
        with self.assertRaisesRegex(ValueError, "T9"):
            self.call("topic_read", topic="T9")

    def test_topic_read_says_where_each_turns_whole_reply_is(self):
        kept = self.state / "result-files" / "k2.md"
        self.topic("c3" * 16, 3, "发版", jobs=[(1, {"status": "done", "user_text": "第一轮", "final_text": "旧"}),
                                               (2, {"status": "done", "user_text": "第二轮", "final_text": "做完了",
                                                    "result_file_path": str(kept), "result_file_kept": True})])
        text = self.call("topic_read", topic="T3", turns=5)["text"]
        self.assertIn(f"  结果开头：做完了\n  结果全文：{kept}", text)
        self.assertEqual(text.count("结果全文："), 1)  # The first turn kept none.

    def test_topic_read_of_the_butler_gives_a_turn_of_any_of_its_tracks_by_number(self):
        from covey.core import butler_tracks
        track = butler_tracks.track_topic_id(CHAT, 1)
        write_job(self.state, "om_root", chat_id=CHAT, topic_id=BUTLER, job_id=40, user_text="管家自己的", final_text="答一")
        write_job(self.state, "om_track", chat_id=CHAT, topic_id=track, job_id=41, user_text="另一路的问题",
                  final_text="全文" * 2000)
        self.topic("c3" * 16, 3, "发版", jobs=[(42, {"status": "done", "final_text": "话题的"})])
        with mock.patch.dict(os.environ, {butler_tracks.ENV: "1"}):
            read = self.call("topic_read", topic="管家", job="#41")
            self.assertTrue(read["ok"])
            self.assertIn("用户：另一路的问题", read["text"])
            self.assertTrue(("全文" * 1500 + "…") in read["text"])  # JOB_RESULT_CHARS of it.
            self.assertNotIn("答一", read["text"])
            self.assertIn("答一", self.call("topic_read", topic="管家", job="40")["text"])
            with self.assertRaisesRegex(ValueError, "#42"):
                self.call("topic_read", topic="管家", job="42")  # A topic's turn is the topic's, not the butler's.
            self.assertFalse(self.call("topic_read", topic="管家")["ok"])  # Its number is what it needs.
            with mock.patch.object(butler_tools.butler_topics, "lead_of", return_value=("p1", "专项")):
                self.assertFalse(self.call("topic_read", topic="管家", job="41")["ok"])

    def test_a_topic_whose_turns_all_went_to_the_archive_is_read_by_its_number_and_its_id(self):
        """Quiet a month, every record of T6 went to jobs/archive/ (core/job_archive.py) while its topic.json stayed: topic_read by
        T6 said the owner's chat had no T6, by its id 还没有任务. Read where they are, none moved back."""
        from covey.core import job_archive
        from covey.core.jobs import job_file, read_job_record
        topic = "f6" * 16
        self.topic(topic, 6, "旧账", jobs=[(1, {"status": "done", "user_text": "对一下上月的账", "final_text": "对完了"}),
                                          (2, {"status": "done", "user_text": "再看看", "final_text": "没有差额"})])
        for key in ("f6f6f6-1", "f6f6f6-2"):
            path = job_file(self.state, key)
            month = job_archive.month_of(read_job_record(path))
            self.assertTrue(job_archive.archive_one(self.state, path.name, month, lambda current: True))
        for ref in ("T6", topic):
            read = self.call("topic_read", topic=ref, turns=5)
            self.assertTrue(read["ok"])
            self.assertIn("用户：对一下上月的账", read["text"])
            self.assertIn("没有差额", read["text"])
            self.assertNotIn("还没有任务", read["text"])
        self.assertIn("对完了", self.call("topic_read", topic="T6", job="#1")["text"])
        self.assertTrue(self.call("topic_rename", topic="T6", title="上月对账")["ok"])
        self.assertEqual(job_archive.archived_count(self.state), 2, "a read moves nothing back")

    def test_a_topic_back_after_a_month_is_read_with_its_turns_in_the_archive(self):
        """Its new turn is in jobs/, those before in jobs/archive/ (core/job_archive.py), none moved back for the new turn."""
        from covey.core import job_archive
        from covey.core.jobs import job_file, read_job_record
        topic = "f6" * 16
        self.topic(topic, 6, "旧账", jobs=[(1, {"status": "done", "user_text": "对一下上月的账", "final_text": "对完了"})])
        path = job_file(self.state, "f6f6f6-1")
        self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda current: True))
        write_private_text(job_file(self.state, "f6f6f6-2"), json.dumps({
            "key": "f6f6f6-2", "topic_id": topic, "chat_id": CHAT, "job_id": 2, "status": "done", "user_text": "这个月的呢",
            "final_text": "也对完了", "card_message_id": "om_card_f6f6f62", "created_at": NOW - 60}, ensure_ascii=False))
        read = self.call("topic_read", topic="T6", turns=5)
        self.assertIn("对一下上月的账", read["text"])
        self.assertIn("这个月的呢", read["text"])
        self.assertEqual(job_archive.archived_count(self.state), 1)

    def test_topics_list_all_lists_a_topic_whose_turns_all_went_to_the_archive_last(self):
        from covey.core import job_archive
        from covey.core.jobs import job_file, read_job_record
        self.topic("f6" * 16, 6, "旧账", jobs=[(1, {"status": "done", "user_text": "对一下上月的账", "final_text": "对完了"})])
        self.topic("a7" * 16, 7, "新账", jobs=[(2, {"status": "done", "user_text": "对本月的账", "final_text": "对好了"})])
        path = job_file(self.state, "f6f6f6-1")
        self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda current: True))
        listed = self.call("topics_list", group="all")
        self.assertEqual((listed["data"]["total"], listed["data"]["shown"]), (2, 2))
        self.assertLess(listed["text"].index("T7"), listed["text"].index("T6 · 旧账"))
        self.assertIn("对完了", listed["text"])
        self.assertEqual(self.call("topics_list", group="all", query="旧账")["data"]["total"], 1)
        self.assertEqual(self.call("topics_list", group="all", limit=1)["data"]["total"], 2)
        self.assertNotIn("T6", self.call("topics_list", group="recent")["text"])
        self.assertEqual(job_archive.archived_count(self.state), 1)

    def test_another_chats_topic_is_not_found(self):
        self.topic("e5" * 16, 5, "别人的", chat="oc_other", jobs=[(1, {"status": "done"})])
        for ref in ("T5", "e5" * 16):
            with self.assertRaises(ValueError):
                self.call("topic_read", topic=ref)

    def test_workspaces_list(self):
        (self.state / "workspace-config.json").write_text(json.dumps(
            {"default": "bridge", "workspaces": {"bridge": "/w/bridge", "misc": "/w/misc"}}))
        (self.state / "main-thread.json").write_text(json.dumps({"workspace_notes": {"bridge": "Bridge 仓库"}},
                                                                ensure_ascii=False), encoding="utf-8")
        self.topic("a1" * 16, 1, "修首页", jobs=[(1, {"status": "done"})])
        lines = self.call("workspaces_list")["text"].splitlines()
        self.assertEqual(lines, ["bridge（默认） · /w/bridge · 用途：Bridge 仓库 · 最近：T1 修首页", "misc · /w/misc"])

    def test_workspaces_list_says_a_workspace_on_a_device_opens_no_topic(self):
        # COVEY_DEVICES=1: what topic_start refuses (用户 D2Y4T, app/butler/butler_topics.py device_refusal), said up front.
        (self.state / "devices.json").write_text(json.dumps({"schema": 1, "control_dir": "/dev/shm/covey-ssh-tools", "devices": {
            "gpu1": {"title": "GPU 1", "ssh": {"host": "gpu1.example"}, "harnesses": ["claude", "agy"]},
            "team1": {"ssh": {"host": "team1.example"}, "spaces": ["team"]}}}))
        (self.state / "workspace-config.json").write_text(json.dumps({"default": "bridge", "workspaces": {
            "bridge": "/w/bridge", "gpu1-proj": "gpu1:/home/me/proj", "team-x": "team1:/srv/x", "gone": "gpu9:/x"}}))
        self.env.topics.apps = {"claude": SimpleNamespace(spec=SimpleNamespace(title="Claude Code"))}
        self.env.runtime.access.allows_device = lambda chat, device: chat == CHAT and device.alias == "gpu1"
        with mock.patch.dict(os.environ, {"COVEY_DEVICES": "1", "COVEY_DEVICES_FILE": str(self.state / "devices.json")}):
            lines = self.call("workspaces_list")["text"].splitlines()
        way = " 上的目录：不能在这里开话题（执行设备入口已下线），话题从主目录开，开好后用 covey device 访问 "
        self.assertEqual(lines, ["bridge（默认） · /w/bridge",
                                 f"gpu1-proj · gpu1:/home/me/proj · 设备 gpu1{way}gpu1",
                                 f"team-x · team1:/srv/x · 设备 team1{way}team1",
                                 f"gone · gpu9:/x · 设备 gpu9{way}gpu9"])
        # Off, each is the line it was.
        self.assertEqual(self.call("workspaces_list")["text"].splitlines()[1:], [
            "gpu1-proj · gpu1:/home/me/proj", "team-x · team1:/srv/x", "gone · gpu9:/x"])

    def test_topic_priority(self):
        self.topic("a1" * 16, 1, "修首页", jobs=[(1, {"status": "done"})])
        answer = self.call("topic_priority", topic="t1")
        self.assertTrue(answer["ok"])
        saved = json.loads((self.state / butler_tools.PRIORITY).read_text())
        self.assertEqual(list(saved), ["a1" * 16])
        self.assertGreaterEqual(saved["a1" * 16], NOW)

    def test_topic_priority_can_take_a_topic_off_the_board(self):
        from covey.app.panels import pins
        from covey.core.topic_seen import PINNED_TOPICS_ENV
        self.topic("a1" * 16, 1, "修首页", jobs=[(1, {"status": "done"})])
        # The Feishu pins off as on: the topic is taken off all the same (every reader leaves it out, app/panels/pins.py look).
        with mock.patch.dict(os.environ, {PINNED_TOPICS_ENV: "0"}):
            answer = self.call("topic_priority", topic="t1", remove=True)
        self.assertTrue(answer["ok"], answer)
        self.assertIn("从看板撤下", answer["text"])
        dismissed = json.loads((self.state / pins.RECORD).read_text())["dismissed"]
        self.assertEqual(list(dismissed), ["a1" * 16])
        self.assertGreaterEqual(dismissed["a1" * 16]["at"], NOW)
        self.assertFalse((self.state / butler_tools.PRIORITY).exists())  # Not moved up.

    def test_the_two_answer_tools_say_how_they_differ(self):
        """Both read “替用户答” and were told apart by nothing: the butler's hands on an option the owner himself named, the
        lead's answers the same question by a decision already made (its evidence is checked: app/project/triage.py)."""
        from covey.core.butler_tool_specs import TOOLS, TRIAGE_TOOLS
        said = {tool["name"]: tool["description"] for tool in (*TOOLS, *TRIAGE_TOOLS)}
        self.assertTrue(said["question_answer"].startswith("转交用户本人明确说的选项"))
        self.assertTrue(said["project_answer"].startswith("按已有决定答话题转来的同一问题"))
        for name in ("question_answer", "project_answer"):
            self.assertNotIn("替用户答", said[name])

    def test_topic_priority_describes_the_board_order(self):
        # The butler explains the board from this note: it names the groups in pins.GROUPS order (D2).
        from covey.app.panels import pins
        from covey.core.butler_tool_specs import TOOLS
        note = next(tool["description"] for tool in TOOLS if tool["name"] == "topic_priority")
        names = {"waiting": "等你", "running": "在做", "result": "有结果"}
        self.assertEqual(" → ".join(names[group] for group in pins.GROUPS), "等你 → 在做 → 有结果")
        self.assertIn("本组内提到最前", note)  # Within its group: the groups' order stays the board's.


class ReposAndMemoryToolsTest(unittest.TestCase):
    """repos_list and the memory tools (docs/butler.md 记忆), each run as the older tools were until their own handlers
    are there (app/turns/repos_turn.py repos_list, app/butler/butler_knowledge.py memory_*), and the older names an earlier session
    still calls (core/butler_tool_specs.py RENAMED_TOOLS) taken with their arguments as they were."""

    def setUp(self):
        HandlerTest.setUp(self)
        # The butler's turn whose owner's words a memory_save quotes (app/memory/memory_proof.py prove, T908 M3a).
        self.env.runtime.access.owner_turn = lambda chat, sender: sender == "ou_owner"
        write_job(self.state, "main-1", message_id="om_b1", chat_id=CHAT, sender_id="ou_owner", status="running",
                  user_text="以后都回复先给结论；以后所有长任务都用 Codex 跑")

    def call(self, name, **args):
        from covey.app.butler import butler_memory
        handlers = {**butler_tools.TOOLS, **butler_memory.TOOLS}  # As app/unified.py puts them together.
        return handlers[name](self.env, butler_requests.Request("r1", name, args, "main-1", NOW))

    def test_repos_list_reads_the_repo_map_and_without_one_the_saved_workspaces(self):
        (self.state / "workspace-config.json").write_text(json.dumps({"default": "bridge", "workspaces": {"bridge": "/w/bridge"}}))
        answer = self.call("repos_list")
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["text"].splitlines(), ["常用路径还没有建，下面是登记的工作区（名字可以写进 repos）：", "bridge（默认） · /w/bridge"])
        self.assertEqual((answer["data"]["repos"], answer["data"]["count"], answer["data"]["workspaces"]["default"]), ([], 0, "bridge"))
        (self.state / "repos.json").write_text(json.dumps({"version": 1, "repos": [
            {"name": "covey", "path": "/w/covey", "note": "核心", "status": "active"},
            {"name": "old", "path": "/w/old", "status": "frozen"}]}, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.call("repos_list")["text"].splitlines(), ["covey · 可写 · 用途：核心 · /w/covey", "old · 已冻结 · /w/old"])

    def test_repos_list_says_app_repos_turns_answer_as_a_list_for_the_calling_jobs_topic(self):
        """Seam W2 ↔ W1 (T870): the Bridge tool hands app/turns/repos_turn.py repos_list a context of its own (the home of the
        default Harness, the topic of the job that called), never the ButlerEnv, and says its dict as lines; the dict stays
        the answer's data."""
        home = self.state.parent / "home"
        home.mkdir()
        self.harnesses["claude"].context = SimpleNamespace(default_workdir=str(home))
        (self.state / "repos.json").write_text(json.dumps({"version": 1, "repos": [
            {"name": "covey", "path": "/w/covey", "note": "核心", "write_mode": "inplace"},
            {"name": "web", "path": "/w/web", "status": "readonly"}]}, ensure_ascii=False), encoding="utf-8")
        lead = "1e" * 16
        write_topic(self.state, topic_id=lead, chat_id=CHAT, harness_id="claude", repos=[
            {"name": "covey", "path": "/w/covey", "mode": "write", "worktree": "/wt/T1-x/covey", "source": "declared"},
            {"name": "notes", "path": "/w/notes", "mode": "read", "source": "touched"}])
        write_job(self.state, "lead-1", chat_id=CHAT, topic_id=lead, job_id=1, status="running")
        answer = butler_tools.TOOLS["repos_list"](self.env, butler_requests.Request("r1", "repos_list", {}, "lead-1", NOW))
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["text"].splitlines(), [
            f"主目录：{home} · 常用路径：{self.state / 'repos.md'}",
            "covey · 可写 · 原地改 · 用途：核心 · /w/covey · 本话题在改", "web · 只读 · /w/web",
            "本话题还用到（常用路径里没有）：", "notes · /w/notes · 本话题在读"])
        data = answer["data"]
        self.assertEqual((data["home"], data["count"], data["map"]), (str(home), 2, str(self.state / "repos.md")))
        self.assertEqual([(row["name"], row.get("used"), row.get("worktree")) for row in data["repos"]],
                         [("covey", "write", "/wt/T1-x/covey"), ("web", None, None)])
        self.assertEqual(data["unmapped"], [{"name": "notes", "path": "/w/notes", "used": "read", "worktree": ""}])
        # A job whose record is gone: the map alone, no topic's repositories.
        alone = butler_tools.TOOLS["repos_list"](self.env, butler_requests.Request("r2", "repos_list", {}, "gone-1", NOW))
        self.assertEqual(alone["text"].splitlines()[1:], ["covey · 可写 · 原地改 · 用途：核心 · /w/covey", "web · 只读 · /w/web"])
        self.assertEqual(alone["data"]["unmapped"], [])
        # An empty map and no saved workspace: what the topic uses is still said.
        (self.state / "repos.json").write_text(json.dumps({"version": 1, "repos": []}), encoding="utf-8")
        empty = butler_tools.TOOLS["repos_list"](self.env, butler_requests.Request("r3", "repos_list", {}, "lead-1", NOW))
        self.assertTrue(empty["ok"], empty)
        self.assertIn("covey · /w/covey · 本话题在改", empty["text"])

    def test_the_older_names_run_as_the_new_tools(self):
        from covey.core.butler_tool_specs import current_name
        self.assertEqual([current_name(name) for name in ("workspaces_list", "principle_save", "knowledge_save", "principle_delete",
                                                          "knowledge_update", "knowledge_drop", "principles_list", "knowledge_search")],
                         ["repos_list", "memory_save", "memory_save", "memory_revise", "memory_revise", "memory_revise",
                          "memory_search", "memory_search"])

    def test_memory_save_writes_the_store_and_an_older_calls_arguments_are_said_in_the_new_words(self):
        """With package M2 in (T870 Wave 2B) the memory tools are app/butler/butler_knowledge.py's on core/memstore.py: the code back."""
        from covey.app.butler import butler_knowledge
        from covey.core import memstore
        saved = self.call("memory_save", text="回复先给结论", kind="rule", scope="global", quote="以后都回复先给结论")
        self.assertTrue(saved["ok"], saved)
        self.assertTrue(saved["text"].startswith("记下了："), saved)
        self.assertRegex(saved["data"]["code"], memstore.CODE_RE)
        entry = memstore.find(self.state, saved["data"]["ref"])
        self.assertEqual((entry.kind, entry.scope, entry.text, entry.origin["message_id"]), ("rule", "global", "回复先给结论", "om_b1"))
        # principle_save's arguments, in the new words: they carry no quote of his words, so it is asked for (T908 M3a).
        old = self.call("memory_save", scope="owner", text="不在根目录递归搜索")
        self.assertEqual((old["ok"], old["text"]), (False, butler_knowledge.UNPROVEN))
        listed = self.call("memory_search")["text"]  # principles_list's: no query, the latest.
        self.assertIn(saved["data"]["code"], listed)
        self.assertIn("加 project", self.call("memory_save", text="x", kind="rule", scope="project", quote="以后都回复先给结论")["text"])
        self.assertFalse(self.call("memory_save", text="x", kind="practice", scope="global")["ok"])

    def test_memory_revise_changes_or_retires_an_entry_by_its_code_or_its_old_arguments(self):
        from covey.core import memstore
        said = "以后所有长任务都用 Codex 跑"
        first = self.call("memory_save", text="用 Codex 跑长任务", kind="rule", scope="global", quote=said)["data"]
        changed = self.call("memory_revise", key=first["code"], action="update", text="长任务用 Codex", quote=said)
        self.assertTrue(changed["ok"], changed)
        self.assertEqual(memstore.find(self.state, first["ref"]).text, "长任务用 Codex")
        # The owner's rule is changed only with his words of the turn (T908 M3b): principle_delete's arguments carry none.
        self.assertFalse(self.call("memory_revise", id=first["ref"])["ok"])
        self.assertEqual(memstore.find(self.state, first["ref"]).status, "active")
        lead = memstore.add(self.state, kind="rule", scope="global", text="负责人总结的一条", said="summary", by="lead")
        gone = self.call("memory_revise", id=lead.ref)  # principle_delete's arguments: retired.
        self.assertTrue(gone["ok"], gone)
        self.assertNotEqual(memstore.find(self.state, lead.ref).status, "active")
        self.assertNotIn(lead.code, self.call("memory_search")["text"])
        self.assertTrue(self.call("memory_revise", key=first["code"], action="retire", quote=said)["ok"])
        self.assertFalse(self.call("memory_revise", key="R7K2", action="retire")["ok"])

    def test_the_memory_tools_hand_on_to_their_own_handlers_once_they_are_there(self):
        calls = []

        def made(env, args, *request):
            calls.append(args)
            return {"ok": True, "text": "记下了 R7K2", "data": {"code": "R7K2"}}
        with mock.patch("covey.app.butler.butler_knowledge.memory_save", create=True, side_effect=made):
            self.assertEqual(self.call("memory_save", text="t", kind="note", scope="global")["text"], "记下了 R7K2")
            self.call("memory_save", scope="workspace", workspace="covey", kind="pitfall", text="坑")  # knowledge_save's.
        self.assertEqual(calls, [{"text": "t", "kind": "note", "scope": "global"},
                                 {"text": "坑", "kind": "note", "scope": "global", "repos": ["covey"]}])
        with mock.patch("covey.app.butler.butler_knowledge.memory_revise", create=True, side_effect=made):
            self.call("memory_revise", id="k1a2b3c", reason="作废")  # knowledge_drop's.
        self.assertEqual(calls[-1], {"key": "k1a2b3c", "action": "retire", "why": "作废"})
        # memory_search's arguments go on as called (T870, for M2): what narrows a search is not cut to query and limit.
        with mock.patch("covey.app.butler.butler_knowledge.memory_search", create=True, side_effect=made):
            self.call("memory_search", query="部署", limit=3, scope="project", project="P1", kinds=["rule"])
        self.assertEqual(calls[-1], {"query": "部署", "limit": 3, "scope": "project", "project": "P1", "kinds": ["rule"]})

    def test_the_leads_project_remember_hands_rule_and_note_on_as_they_are(self):
        seen = []
        from covey.app.butler import butler_memory
        with mock.patch.dict(butler_tools.project_tools.TOOLS, {"project_remember": lambda env, request: seen.append(request.args) or {
                "ok": True, "text": "ok", "data": {}}}):
            butler_memory.TOOLS["project_remember"](self.env, butler_requests.Request("r1", "project_remember", {
                "kind": "rule", "title": "部署", "text": "改完就部署"}, "lead-1", NOW))
            butler_memory.TOOLS["project_remember"](self.env, butler_requests.Request("r2", "project_remember", {
                "kind": "fact", "text": "旧的"}, "lead-1", NOW))
        # M3's project_tools takes rule and note itself (MEMORY_KINDS): handed on as they are, never said in older kinds.
        self.assertEqual(seen, [{"kind": "rule", "title": "部署", "text": "改完就部署"}, {"kind": "fact", "text": "旧的"}])
        self.assertTrue({"rule", "note"} <= set(butler_tools.project_tools.MEMORY_KINDS))


class OpeningArgumentsTest(unittest.TestCase):
    """What the model reads of topic_start and project_topic_start: a Harness, model or budget the owner names must be
    passed on (2026-11-16: "用 Claude Code" opened a topic on the default Harness)."""

    def properties(self, tools, name):
        return next(tool for tool in tools if tool["name"] == name)["input_schema"]["properties"]

    def test_the_harness_model_and_budget_say_they_are_required_when_the_owner_names_them(self):
        from covey.core.butler_tool_specs import PROJECT_TOOLS, TOOLS
        for tools, name in ((TOOLS, "topic_start"), (PROJECT_TOOLS, "project_topic_start")):
            properties = self.properties(tools, name)
            for field in ("harness", "model", "effort"):
                text = properties[field]["description"]
                self.assertIn("点名", text, (name, field))
                self.assertIn("必须填", text, (name, field))
                self.assertIn("没点名就不填", text, (name, field))
            self.assertIn("harness/model/effort", properties["basis"]["description"])
            self.assertIn("claude", properties["harness"]["description"])
            self.assertIn("Claude Code", properties["harness"]["description"])

    def test_the_butlers_rules_say_to_pass_on_what_the_owner_names(self):
        from covey.app.prompts import BUTLER_RULES
        rule = next(rule for rule in BUTLER_RULES if "点名" in rule)
        for words in ("Harness", "模型", "思考预算", "topic_start", "没点名不填"):
            self.assertIn(words, rule)


class GeminiSchemaTest(unittest.TestCase):
    """Every tool any Bridge MCP server lists, under every switch, as Gemini takes a function declaration: agy hands the
    butler's and a lead's tools to it, and it refuses the whole request over one of them (T839: ``waiting_on``'s enum
    ``["owner", ""]`` failed each turn of every lead on agy with 400 ``enum[1]: cannot be empty``)."""

    TYPES = {"string", "number", "integer", "boolean", "array", "object"}
    # Each switch of core/butler_tool_specs.py ``listed`` and ``lead_tools``, off and on.
    SWITCHES = {"COVEY_PROJECT_LEAD": ("", "p1"), "COVEY_KNOWLEDGE": ("0", "1"), "COVEY_HISTORY_CMD": ("", "/bin/true"),
                "COVEY_BUTLER_RULES": ("0", "1"), "COVEY_PROJECTS": ("0", "1"), "COVEY_PROJECT_TIDY": ("off", "suggest"),
                "COVEY_PROJECT_TRIAGE": ("0", "1"), "COVEY_COLLAB": ("0", "1"), "COVEY_PROJECT_AUTOWAKE": ("0", "1")}

    def tools(self):
        import itertools
        from covey.backends.codex.workspace_reader import TOOLS as READER
        found = {}
        for values in itertools.product(*self.SWITCHES.values()):
            for tool in butler_mcp.tool_list(dict(zip(self.SWITCHES, values))):
                found.setdefault(json.dumps(tool, sort_keys=True), tool)
        return [*found.values(), *READER]

    def faults(self, node, path):
        """What Gemini refuses in the schema ``node`` and those under it."""
        if not isinstance(node, dict):
            return [f"{path}: not an object"]
        faults, kind = [], node.get("type")
        if "enum" in node:
            values = node["enum"]
            if kind != "string" or not isinstance(values, list) or not values:
                faults.append(f"{path}.enum: a non-empty list on a string")
            faults += [f"{path}.enum[{index}]: {value!r} is not a non-empty string" for index, value in enumerate(values or ())
                       if not isinstance(value, str) or not value.strip()]
        if "type" in node and kind not in self.TYPES:
            faults.append(f"{path}.type: {kind!r}")
        if kind == "array" and "items" not in node:
            faults.append(f"{path}: an array with no items")
        properties = node.get("properties") or {}
        faults += [f"{path}.required: {name!r} is not a property" for name in node.get("required") or () if name not in properties]
        for name, each in properties.items():
            faults += self.faults(each, f"{path}.properties[{name}]")
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                faults += self.faults(node[key], f"{path}.{key}")
        for index, each in enumerate(node.get("anyOf") or ()):
            faults += self.faults(each, f"{path}.anyOf[{index}]")
        return faults

    def test_no_tool_has_what_gemini_refuses(self):
        tools = self.tools()
        self.assertIn("project_checklist", {tool["name"] for tool in tools})  # The switches reach the lead's 协作 tools.
        self.assertIn("project_memory_revise", {tool["name"] for tool in tools})
        for tool in tools:
            with self.subTest(tool=tool["name"]):
                self.assertEqual(tool["inputSchema"].get("type"), "object")
                self.assertEqual(self.faults(tool["inputSchema"], "parameters"), [])

    def test_the_check_finds_an_empty_enum_value(self):
        schema = {"type": "object", "required": ["a"], "properties": {"items": {"type": "array", "items": {
            "type": "object", "properties": {"waiting_on": {"type": "string", "enum": ["owner", ""]}}}}}}
        self.assertEqual(self.faults(schema, "parameters"),
                         ["parameters.required: 'a' is not a property",
                          "parameters.properties[items].items.properties[waiting_on].enum[1]: '' is not a non-empty string"])


class AnswerFieldsTest(unittest.TestCase):
    RECORD = {"questions": [
        {"id": "ship", "question": "现在发版吗？", "options": [{"label": "发"}, {"label": "不发"}]},
        {"id": "where", "question": "发到哪？", "multiple": True, "options": [{"label": "灰度"}, {"label": "全量"}]}]}

    def test_choices_become_the_card_form(self):
        fields = answer_fields(self.RECORD, {"ship": "不发", "发到哪？": ["全量", "灰度"]}, PROXY_NOTE)
        self.assertEqual(fields, {"option_0": "1", "option_1": ["1", "0"], "supplement": PROXY_NOTE})
        self.assertEqual(answer_fields(self.RECORD, {"ship": ["发"], "where": "灰度"}, PROXY_NOTE)["option_1"], ["0"])

    def test_refusals(self):
        for answers, said in (({"ship": "发"}, "每题都要答"),
                              ({"ship": ["发", "不发"], "where": "灰度"}, "单选"),
                              ({"ship": "也许", "where": "灰度"}, "不是"),
                              ({"ship": "发", "where": "灰度", "nope": "x"}, "没有题目"),
                              ({"ship": "发", "现在发版吗？": "发", "where": "灰度"}, "答了两次"),
                              ({"ship": 1, "where": "灰度"}, "选项原文"),
                              ([], "对象")):
            with self.subTest(said), self.assertRaisesRegex(ValueError, said):
                answer_fields(self.RECORD, answers, PROXY_NOTE)
        free = {"questions": [*self.RECORD["questions"], {"id": "why", "question": "为什么？"}]}
        with self.assertRaisesRegex(ValueError, "topic_send"):
            answer_fields(free, {"ship": "发", "where": "灰度", "why": "因为"}, PROXY_NOTE)


SAID = "om_said"  # The owner's message the butler's turn answers (question_answer needs one, WAVE12 C2).


def said(state):
    """The butler's turn of the owner's message SAID, its record as the Bridge writes it."""
    import datetime

    from covey.core.butler import butler_topic_id
    from covey.core.jobs import upsert_job_record

    upsert_job_record(state, SAID, job_id=50, message_id=SAID, topic_id=butler_topic_id("oc_chat"), chat_id="oc_chat",
                      user_text="要一半就行", prompt_text="要一半就行", sender_id="ou_user",
                      created_at=datetime.datetime.fromtimestamp(NOW - 5, datetime.timezone.utc).isoformat())


class FinishedTaskAnswerTest(AnswerFollowUpFixture, unittest.TestCase):
    """question_answer when the task that asked has ended: the answer is saved and a continuation task queued."""

    def test_the_continuation_carries_the_choice_and_the_mark(self):
        state = self.ctx_topic.state_dir
        write_topic(state, topic_id=self.ctx_topic.topic_id, chat_id="oc_chat", topic_number=8, harness_id="claude",
                    root_id="om_q")
        record = json.loads(self.path.read_text())
        record["questions"][0]["options"] = [{"label": "全部"}, {"label": "一半"}]
        self.path.write_text(json.dumps(record))
        self.app.questions.enqueue_continuation = mock.Mock(return_value=SimpleNamespace(job_id=93))
        env = ButlerEnv(runtime("oc_chat"),
                      SimpleNamespace(harnesses={}, target=lambda *args: (self.app, self.ctx_topic, {})),
                      None, None, state_dir=state, profile="unit")
        said(state)
        request = butler_requests.Request("r2", "question_answer", {"topic": "T8", "answers": {"q": "一半"}}, SAID, NOW)
        answer = butler_tools.question_answer(env, request)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(answer["data"]["status"], "answered")
        self.assertEqual(self.record()["continuation_job_id"], 93)
        self.app.questions.enqueue_continuation.assert_called_once()
        sent = self.app.questions.enqueue_continuation.call_args.args[1]
        self.assertIn("范围？\n一半", sent)
        self.assertIn(PROXY_NOTE + "用户原话（", sent)
        self.assertIn("要一半就行", sent)
        # The butler's, on the owner's message (WAVE12 C2): kept on the record, its continuation his answer with it.
        self.assertEqual(self.record()["answer_by"], {"party": "butler", "channel": "tool", "message_id": SAID})
        self.assertEqual(self.app.questions.enqueue_continuation.call_args.kwargs["source"]["origin"],
                         {"question": self.record()["token"], "message_id": SAID})


class QuestionAnswerTest(QuestionFixture, unittest.TestCase):
    """question_answer through the path of 提交回答 on the card: a running task's blocking question (request 17)."""

    def setUp(self):
        super().setUp()
        state = self.ctx_topic.state_dir
        write_topic(state, topic_id=self.job.topic_id, chat_id="oc_chat", topic_number=7, harness_id="claude",
                    root_id="om_question")
        self.targets = []

        def target(state_dir, topic_id, chat):
            self.targets.append((topic_id, chat))
            return self.app, self.ctx_topic, {}

        self.env = ButlerEnv(runtime("oc_chat"), SimpleNamespace(harnesses={}, target=target), None, None,
                           state_dir=state, profile="unit")
        said(state)

    def call(self, job_key=None, **args):
        return butler_tools.question_answer(self.env, butler_requests.Request("r1", "question_answer", args,
                                                                              job_key or SAID, NOW))

    def test_the_answer_reaches_the_task_marked_as_the_butlers(self):
        answer = self.call(topic="T7", answers={"scope": "全部"})
        self.assertTrue(answer["ok"], answer)
        self.assertIn("范围？ → 全部", answer["text"])
        self.assertEqual(self.targets, [(self.job.topic_id, "oc_chat")])
        note = PROXY_NOTE + "用户原话（" + butler_tools.stamp(NOW - 5, "%H:%M", "") + "）：要一半就行"
        self.rpc.answer.assert_called_once_with(17, {"scope": {"answers": ["全部", "补充说明：" + note]}})
        saved = json.loads(self.path.read_text())
        self.assertEqual((saved["status"], saved["supplement"], saved["answer_event"]),
                         ("answered", note, "main-r1"))
        again = self.call(topic="T7", answers={"scope": "全部"})
        self.assertFalse(again["ok"])
        self.assertIn("没有等用户回答的问题", again["text"])
        self.rpc.answer.assert_called_once()

    def test_without_the_owners_message_the_butler_answers_nothing(self):
        # WAVE12 C2: a turn of no message of his (a wake-up, a hand-on, a turn whose record is gone) has none to answer by.
        from covey.core.jobs import upsert_job_record

        upsert_job_record(self.ctx_topic.state_dir, "main-req-9", job_id=60, message_id="main-req-9", chat_id="oc_chat",
                          user_text="管家自己整理的", sender_id="ou_user")
        for key in ("main-req-9", "gone-1"):
            with self.subTest(key):
                answer = self.call(job_key=key, topic="T7", answers={"scope": "全部"})
                self.assertFalse(answer["ok"])
                self.assertIn("取不到用户原话", answer["text"])
        self.rpc.answer.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["status"], "pending")

    def test_a_label_not_in_the_list_sends_nothing(self):
        with self.assertRaisesRegex(ValueError, "不是"):
            self.call(topic="T7", answers={"scope": "一半"})
        self.rpc.answer.assert_not_called()
        self.assertEqual(json.loads(self.path.read_text())["status"], "pending")


if __name__ == "__main__":
    unittest.main()
