"""Antigravity (agy) over its headless stream-json: argv, events, verified completion and failure codes."""
import dataclasses
import json
import logging
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from support import FIXTURES
from covey.app.unified import UnifiedBridgeApp
from covey.backends.agy.bridge import (AntigravityEventAdapter, CONVERSATIONS, NOT_LOGGED_IN, models_from_listing, tool_inputs,
                                      tool_summary)
from covey.app.butler import idle_compaction
from covey.core.harness import RunCallbacks, RunInputs, RunRequest, backend_capabilities
from covey.core.steer import SteerNotReady, SteerRefused

def stat_mode(path) -> int:
    return Path(path).stat().st_mode & 0o777


RUN = "33333333-3333-4333-8333-333333333333"
SID = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
FAKE = FIXTURES / "harness/agy_stream.py"


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_AGY")}
        patcher = mock.patch.dict(os.environ, {**clean, "HOME": str(self.root),
                                               "FAKE_AGY_RECORD": str(self.root / "record.json")}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = UnifiedBridgeApp(script_path=Path(__file__).resolve().parents[1] / "bin/covey_bridge.py")
        self.app.build_context(self.app.build_parser().parse_args(
            ["--workdir", str(self.root), "--state-dir", str(self.root / "state"), "--profile", "unit"]))
        self.backend = self.app.apps["agy"].backend
        self.ctx = dataclasses.replace(self.app.harnesses["agy"].context, backend_cmd=[sys.executable, "-I", str(FAKE)],
                                       model="gemini-3.8-pro-high", effort="high")

    def run_agy(self, scenario, session=None, cancel=None, ctx=None):
        os.environ["FAKE_AGY_SCENARIO"] = scenario
        events, replies, sessions = [], [], []
        result = self.backend.run(RunRequest(ctx or self.ctx, "做个任务", session_id=session, callbacks=RunCallbacks(
            event=lambda kind, data, control: events.append((kind, data)), session=sessions.append,
            verified_reply=replies.append), inputs=RunInputs(cancel or threading.Event(), run_id=RUN)))
        path = self.root / "record.json"
        record = json.loads(path.read_text()) if path.exists() else {}
        for leftover in (path, path.with_name("record.json.all")):
            if leftover.exists():
                leftover.unlink()
        return result, events, [r for r in replies if r is not None], sessions, record

    def test_completed_turn_is_verified_and_its_events_are_public_only(self):
        result, events, replies, sessions, record = self.run_agy("ok")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id, sessions), ("完成", SID, [SID]))
        self.assertTrue(result.outcome.resume_allowed)
        self.assertEqual(replies[-1].backend, "agy")
        self.assertEqual(replies[-1].fingerprint, result.outcome.reply_fingerprint)
        published = json.dumps(events, ensure_ascii=False)
        for private in ("PRIVATE_OUTPUT", "PRIVATE_SUBAGENT"):
            self.assertNotIn(private, published)
        tools = [d for k, d in events if k == "tool"]
        self.assertEqual([(t["name"], t["status"]) for t in tools], [("bash", "running"), ("bash", "done")])
        self.assertEqual(tools[0]["detail"], "ls")
        self.assertIn(("progress_note", "先看一下目录"), [(k, d.get("text")) for k, d in events])
        self.assertEqual([k for k, _d in events].count("model_output"), 1)
        usage = [d for k, d in events if k == "token_usage"]
        self.assertEqual(len(usage), 2)  # One a model request, the result's sum not added again.
        self.assertEqual((usage[-1]["output_tokens"], usage[-1]["input_tokens"], usage[-1]["cache_read_tokens"]),
                         (132, 15436 + 11130, 11130))
        self.assertEqual((usage[-1]["measured_output_tokens"], usage[-1]["generation_seconds"]), (132, 5.0))
        self.assertEqual(events[-1][0], "trace_finished")
        self.assertEqual(json.loads(record["stdin"]), {"event": "user", "message": {"content": "做个任务"}})
        self.assertEqual(record["argv"], ["--output-format", "stream-json", "--input-format", "stream-json",
                                          "--disable-slash-commands", "--dangerously-skip-permissions",
                                          "--model", "gemini-3.8-pro-high", "--effort", "high"])
        self.assertEqual(Path(record["cwd"]).resolve(), Path(self.ctx.workdir).resolve())

    def test_a_topic_that_keeps_off_this_machines_files_starts_agy_in_its_outputs_directory(self):
        """T923 §5 (VERIFY-P1 V1): agy has no setting that keeps the home's AGENTS.md out, so a topic opened with ``local``
        false (``options[EXTERNAL]``) runs its process in the topic's outputs directory, its file tools let out of that
        workspace; the workdir is not changed. A home in a git work tree keeps the workdir (agy reads up to the top)."""
        from covey.core.harness import EXTERNAL
        from support.git import init_git_repo
        home, outputs = self.root / "home", self.root / "home" / "tasks" / "runs" / "t1"
        outputs.mkdir(parents=True)
        ctx = dataclasses.replace(self.ctx, workdir=home, default_workdir=home,
                                  options={**self.ctx.options, EXTERNAL: {"home": str(home), "dir": str(outputs)}})
        result, _events, _replies, _sessions, record = self.run_agy("ok", ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(Path(record["cwd"]).resolve(), outputs.resolve())
        self.assertEqual(json.loads(record["argv"][record["argv"].index("--settings") + 1]), {"allowNonWorkspaceAccess": True})
        self.assertEqual(ctx.workdir, home)
        init_git_repo(home)
        result, _events, _replies, _sessions, record = self.run_agy("ok", ctx=ctx)
        self.assertEqual(Path(record["cwd"]).resolve(), home.resolve())
        self.assertNotIn("--settings", record["argv"])

    def test_the_answer_is_what_the_model_wrote_after_its_last_tool_subagent_or_system_message(self):
        # agy's result.response joins the progress lines and the waits before the answer (T588 #5298, #5309).
        result, events, replies, *_rest = self.run_agy("waits")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, replies[-1].text), ("完成", "完成"))
        notes = [d.get("text") for k, d in events if k == "progress_note"]
        self.assertIn("正在等待子 Agent。\n", notes)
        self.assertIn(("agent", "done"), [(d["name"], d["status"]) for k, d in events if k == "tool" and d["id"] == "step-3"])

    def test_an_answer_that_is_not_the_end_of_the_response_falls_back_to_the_response(self):
        from covey.backends.agy.bridge import StreamRows
        rows = StreamRows(None, AntigravityEventAdapter(lambda *a: None), None)
        rows.sid, rows.result = SID, {"response": "全文"}
        rows.kinds, rows.texts = {0: "agent_response"}, {0: "别的"}
        self.assertEqual(rows.reply(), "全文")
        rows.texts = {}
        self.assertEqual(rows.reply(), "全文")

    def test_the_butlers_turn_gets_the_bridge_tools_through_a_home_of_its_own(self):
        """T614: agy reads MCP servers from ~/.gemini/config/mcp_config.json alone. The butler's turn runs with a home
        of its own: every entry a link to the real one but that file, which adds the Bridge's server (eager tools, a
        wait above the server's own 120 seconds) to the owner's; the real file is left alone and the home goes."""
        from covey.core.butler import mcp_config
        real = self.root / ".gemini" / "config"
        real.mkdir(parents=True)
        owner = {"mcpServers": {"mine": {"command": "my-server", "args": ["--x"]}}}
        (real / "mcp_config.json").write_text(json.dumps(owner))
        (real / "config.json").write_text("{}")
        (self.root / ".gemini" / "antigravity-cli").mkdir()
        (self.root / ".gitconfig").write_text("[user]\n")
        config = mcp_config(Path(__file__).resolve().parents[1], self.root / "state", "om_1-1", sys.executable)
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "mcp_config": config})
        result, _events, _replies, _sessions, record = self.run_agy("ok", ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        home = Path(record["home"])
        self.assertNotEqual(home, self.root)
        self.assertEqual(home.parent, self.root / "state" / "tmp")
        self.assertFalse(home.exists())  # Removed with the turn, its links never followed.
        self.assertEqual(json.loads((real / "mcp_config.json").read_text()), owner)
        self.assertTrue((real / "config.json").exists() and (self.root / ".gitconfig").exists())
        servers = record["mcp"]["mcpServers"]
        self.assertEqual(servers["mine"], owner["mcpServers"]["mine"])
        bridge = servers["bridge"]
        self.assertEqual((bridge["command"], bridge["args"], bridge["env"]),
                         (config["mcpServers"]["bridge"]["command"], config["mcpServers"]["bridge"]["args"],
                          config["mcpServers"]["bridge"]["env"]))
        self.assertEqual(bridge["timeoutSeconds"], 150)
        self.assertIn("topic_start", bridge["tools"])
        self.assertTrue(all(tool == {"eager": True} for tool in bridge["tools"].values()))

    def test_a_private_home_links_everything_but_the_mcp_file_and_says_when_the_owners_file_is_not_json(self):
        from covey.backends.agy.home import PrivateHome
        real = self.root / ".gemini" / "config"
        real.mkdir(parents=True)
        (real / "mcp_config.json").write_text('{"mcpServers": {"mine": {"command": "x"},},}  // agy takes this')
        (self.root / ".gemini" / "antigravity-cli").mkdir()
        server = {"command": sys.executable, "args": ["-c", "pass"]}  # Answers nothing: its tools are not eager.
        home = PrivateHome(self.root / "state", self.root, {"mcpServers": {"bridge": server}}, dict(os.environ))
        with home as path:
            self.assertTrue((path / ".gemini" / "antigravity-cli").is_symlink())
            self.assertTrue((path / ".gemini" / "config").is_dir() and not (path / ".gemini" / "config").is_symlink())
            self.assertTrue((path / ".gitconfig").is_symlink() or not (self.root / ".gitconfig").exists())
            data = json.loads((path / ".gemini" / "config" / "mcp_config.json").read_text())
            self.assertEqual(list(data["mcpServers"]), ["bridge"])
            self.assertNotIn("tools", data["mcpServers"]["bridge"])
            self.assertIn("not plain JSON", home.note)
        self.assertFalse(path.exists())
        self.assertTrue((self.root / ".gemini" / "antigravity-cli").is_dir())
        (real / "mcp_config.json").write_text("")  # As agy leaves it with no server: nothing to say.
        home = PrivateHome(self.root / "state", self.root, {"mcpServers": {"bridge": server}}, dict(os.environ))
        with home:
            self.assertEqual(home.note, "")

    def test_a_topics_turns_run_in_a_home_of_the_same_name(self):
        """T776: agy writes its HOME into the start of its prompt (App Data Directory, every skill's path). A name of
        its own each turn made the butler's and the leads' first request of a turn read nothing from the cache; each
        turn of a topic now runs in the same one."""
        from covey.backends.agy.home import home_name
        from covey.core.butler import mcp_config
        (self.root / ".gemini" / "antigravity-cli").mkdir(parents=True)
        config = mcp_config(Path(__file__).resolve().parents[1], self.root / "state", "om_1-1", sys.executable)
        ctx = dataclasses.replace(self.ctx, topic_id="topic-1", options={**self.ctx.options, "mcp_config": config})
        homes = [Path(self.run_agy("ok", ctx=ctx)[-1]["home"]) for _ in range(2)]
        self.assertEqual(homes, [self.root / "state" / "tmp" / home_name("topic-1", self.root)] * 2)
        self.assertFalse(homes[0].exists())  # Removed with each turn all the same.
        other = Path(self.run_agy("ok", ctx=dataclasses.replace(ctx, topic_id="topic-2"))[-1]["home"])
        self.assertNotEqual(other, homes[0])
        self.assertEqual(other.parent, homes[0].parent)

    def test_a_turn_takes_a_home_of_its_own_while_another_of_the_topic_holds_its_name(self):
        from covey.backends.agy.home import PrivateHome, home_name
        (self.root / ".gemini" / "antigravity-cli").mkdir(parents=True)
        server = {"command": sys.executable, "args": ["-c", "pass"]}

        def home(key="topic-1"):
            return PrivateHome(self.root / "state", self.root, {"mcpServers": {"bridge": server}}, dict(os.environ), key)
        with home() as first:
            self.assertEqual(first.name, home_name("topic-1", self.root))
            with home() as second:  # An idle compaction not stopped yet: the turn still runs, in a name of its own.
                self.assertNotEqual(second, first)
                self.assertTrue((second / ".gemini" / "config" / "mcp_config.json").exists())
            self.assertTrue(first.is_dir())  # The other's end leaves this one's alone.
        self.assertFalse(first.exists())
        (first / ".gemini").mkdir(parents=True)  # What a killed turn left: made again, empty.
        (first / "left").write_text("x")
        with home() as again:
            self.assertEqual(again, first)
            self.assertFalse((again / "left").exists())
        with home("") as own:  # No topic: a name of its own, as before.
            self.assertNotEqual(own, first)
            self.assertTrue(own.name.startswith("agy-home-"))

    def test_the_results_usage_counts_only_in_a_conversation_the_turn_started(self):
        """agy's result.usage is the whole conversation's: in one the turn goes on with it is every turn's before (T776:
        a butler turn stopped by a supplement before its first request ended took 164M as its own)."""
        _result, events, *_rest = self.run_agy("result-usage")
        usage = [d for k, d in events if k == "token_usage"]
        self.assertEqual((usage[-1]["output_tokens"], usage[-1]["input_tokens"], usage[-1]["cache_read_tokens"]),
                         (132, 15436 + 11130, 11130))
        # The result's total is no request's context: never a context_tokens from it (context=False).
        self.assertTrue(all("context_tokens" not in d and "context_window" not in d for d in usage))
        result, events, *_rest = self.run_agy("result-usage", session=SID)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual([d for k, d in events if k == "token_usage"], [])

    BUTLER_ENV = {"COVEY_BUTLER_RULES": "1", "COVEY_PROJECTS": "1", "COVEY_KNOWLEDGE": "1",
                  "COVEY_HISTORY_CMD": "/absolute/history", "COVEY_PROJECT_TIDY": "suggest", "COVEY_SCHEDULES": "1",
                  "COVEY_TOPIC_FIRST": "1"}

    def butler_home(self, **env):
        """The butler's server in a private home with BUTLER_ENV's switches on: its eager tools, in order, and the
        names it listed."""
        from covey.backends.agy.home import PrivateHome
        from covey.core.butler import mcp_config
        (self.root / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
        with mock.patch.dict(os.environ, {**self.BUTLER_ENV, **env}):
            config = mcp_config(Path(__file__).resolve().parents[1], self.root / "state", "om_1-1", sys.executable)
            home = PrivateHome(self.root / "state", self.root, config, dict(os.environ))
            with home as path:
                bridge = json.loads((path / ".gemini" / "config" / "mcp_config.json").read_text())["mcpServers"]["bridge"]
        self.assertTrue(all(tool == {"eager": True} for tool in (bridge.get("tools") or {}).values()))
        return list(bridge.get("tools") or {}), home.listed["bridge"]

    @staticmethod
    def sizes(environ):
        from covey.backends.agy.home import tool_size
        from covey.core.butler_tool_specs import listed
        return {tool["name"]: tool_size({"description": tool["description"], "inputSchema": tool["input_schema"]})
                for tool in listed(environ)}

    def test_the_butlers_tools_that_work_with_topics_are_loaded_up_front_and_the_others_named(self):
        """T750: agy fits a turn's skills and MCP tools in one budget and drops the largest tool whole. With all 21 of
        the butler's eager beside 62 skills topic_start was gone, and the butler forked a finished topic for each new
        matter. Eager are those that hand work to topics, then the others but SECONDARY, within EAGER_BYTES."""
        from covey.backends.agy.home import EAGER_BYTES
        from covey.core.butler_tool_specs import SECONDARY
        eager, names = self.butler_home()
        sizes = self.sizes(self.BUTLER_ENV)
        self.assertEqual(names, list(sizes))
        self.assertEqual(eager[:4], ["topic_start", "topic_send", "topic_fork", "project_send"])
        working = [name for name in names if name not in SECONDARY]
        self.assertLessEqual(sum(sizes[name] for name in working), EAGER_BYTES,
                             "the butler's tools that work with topics outgrew EAGER_BYTES: agy would not load the last "
                             "of them up front; make their descriptions shorter, or measure agy's room again")
        self.assertEqual(eager[:len(working)], sorted(working, key=lambda name: name not in {
            "topic_start", "topic_send", "topic_fork", "project_send"}))
        self.assertLessEqual(sum(sizes[name] for name in eager), EAGER_BYTES)
        # All of them up front, with room to spare: the rules say when to use a tool, its description says what it takes
        # (they used to say both, and the last tools went to the by-name list one after another).
        self.assertEqual(set(eager), set(names))
        self.assertLessEqual(sum(sizes.values()), EAGER_BYTES - 1000)

    def test_a_lower_room_keeps_the_tools_that_hand_work_on_and_none_names_them_all(self):
        sizes = self.sizes(self.BUTLER_ENV)
        room = sizes["topic_start"] + sizes["topic_send"]
        with mock.patch("covey.backends.agy.home.EAGER_BYTES", room):
            eager, names = self.butler_home()
        self.assertEqual(eager, ["topic_start", "topic_send"])
        with mock.patch("covey.backends.agy.home.EAGER_BYTES", 0):
            eager, names = self.butler_home()
        self.assertEqual((eager, len(names)), ([], len(sizes)))
        eager, _names = self.butler_home()
        self.assertIn("project_send", eager)

    def test_a_leads_tools_are_all_loaded_up_front(self):
        """All but SECONDARY (topics_switch, T786: a lead proposes a batch switch rarely; agy names it when the room is out)."""
        from covey.backends.agy.home import EAGER_BYTES
        from covey.core.butler_tool_specs import SECONDARY
        lead = {"COVEY_PROJECT_LEAD": "p1", "COVEY_PROJECT_TRIAGE": "1", "COVEY_COLLAB": "1", "COVEY_PROJECT_AUTOWAKE": "1"}
        sizes = self.sizes(lead)
        self.assertLessEqual(sum(size for name, size in sizes.items() if name not in SECONDARY), EAGER_BYTES,
                             "a lead's tools outgrew EAGER_BYTES: agy would name the last of them only")
        self.assertIn("topics_switch", sizes)
        self.assertLessEqual(sum(sizes.values()), EAGER_BYTES - 1000)  # Every one of them, with room to spare.

    BLOCK = ("<mcp_servers>\nEach MCP server has a directory `<appDataDir>/mcp/<serverName>` containing tool schemas.\n"
             "```\n# <serverName>\nEager:\n<toolName>\nLazy:\n<toolName>\n```\n"
             "# bridge\nEager:\ntopics_list\n{eager}Lazy:\nknowledge_search\n# mine\nEager:\nmy_tool\n</mcp_servers>")

    def conversation(self, *blobs):
        """A conversation's database as agy keeps it: its model requests' rows (table gen_metadata), oldest first."""
        import contextlib
        import sqlite3
        path = self.root / CONVERSATIONS / f"{SID}.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE gen_metadata (idx integer, data blob, size integer NOT NULL DEFAULT 0, PRIMARY KEY (idx))")
            db.executemany("INSERT INTO gen_metadata (idx, data) VALUES (?, ?)", enumerate(blobs))
            db.commit()
        return path

    def test_left_out_names_the_bridge_tools_agys_latest_request_did_not_have(self):
        from covey.backends.agy.bridge import left_out
        listed = {"bridge": ["topics_list", "topic_start", "topic_send", "knowledge_search"]}
        self.assertEqual(left_out(self.root, SID, listed), {})  # No conversation: nothing to say.
        older = b"\x12\x08proto" + self.BLOCK.format(eager="topic_start\n").encode() + b"\x1a\x00"
        latest = b"\x12\x08proto" + self.BLOCK.format(eager="topic_send\n").encode() + b"\x1a\x00"
        self.conversation(older, latest, b"\x0a\x02ok")  # A small row after the request's.
        self.assertEqual(left_out(self.root, SID, listed), {"bridge": ["topic_start"]})
        self.assertEqual(left_out(self.root, SID, {"bridge": ["topics_list", "knowledge_search"]}), {})
        self.assertEqual(left_out(self.root, SID, {"other": ["x", "y"]}), {"other": ["x", "y"]})  # Never started.
        self.assertEqual(left_out(self.root, "not-a-uuid", listed), {})

    def test_left_out_says_nothing_of_a_conversation_whose_requests_have_no_server_list(self):
        from covey.backends.agy.bridge import left_out
        self.conversation(b"\x12\x08no servers here")
        self.assertEqual(left_out(self.root, SID, {"bridge": ["topic_start"]}), {})

    def test_a_butler_turn_whose_tools_agy_left_out_says_which_in_the_log(self):
        from covey.core.butler import mcp_config
        (self.root / ".gemini" / "antigravity-cli").mkdir(parents=True, exist_ok=True)
        self.conversation(self.BLOCK.format(eager="topic_send\n").encode())
        config = mcp_config(Path(__file__).resolve().parents[1], self.root / "state", "om_1-1", sys.executable)
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "mcp_config": config})
        with self.assertLogs("covey.backends.agy.home", level="WARNING") as logs:
            result, *_rest = self.run_agy("ok", ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        said = "\n".join(logs.output)
        self.assertIn(f"out of conversation {SID}: ", said)
        self.assertIn("topic_start", said)
        self.assertNotIn("topics_list,", said)
        self.assertIn("fewer skills leave more room", said)

    def test_any_other_turn_keeps_the_real_home(self):
        _result, _events, _replies, _sessions, record = self.run_agy("ok")
        self.assertEqual(Path(record["home"]), self.root)

    def test_a_topics_conversations_are_its_own(self):
        """T1167: an agy through an LLM gateway (1.5.20, 1.5.21) goes on, as it starts, with every conversation in its
        conversations directory it takes for one a server restart cut short, those of the agy processes running beside
        it too; with one directory for every turn a turn took over the others' (14 hours 运行中, a lead's read-only rules
        refusing a topic's commands). A topic's turn now sees its own conversations alone: its antigravity-cli is the
        topic's, the same at each of its turns, with its conversations, presence/ and summaries (made again each turn
        they cost agy seconds of reconciling at each start); the login, the logs, brain/ are links to the shared ones."""
        from covey.backends.agy.home import PrivateHome, store
        cli = self.root / ".gemini" / "antigravity-cli"
        for name in ("conversations", "presence", "log", "brain"):
            (cli / name).mkdir(parents=True)
        (cli / "antigravity-oauth-token").write_text("login")
        (cli / "conversation_summaries.db").write_text("everyone's")
        (cli / "conversations" / "other.db").write_text("another topic's")

        def home(key, conversation=""):
            return PrivateHome(self.root / "state", self.root, None, {}, key=key, rules="rules", conversation=conversation)
        with home("topic-1") as first, home("topic-2") as second:
            own = first / ".gemini" / "antigravity-cli"
            self.assertEqual(own.resolve(), store("topic-1", self.root).resolve())
            self.assertEqual((second / ".gemini" / "antigravity-cli").resolve(), store("topic-2", self.root).resolve())
            for name in ("conversations", "presence"):
                self.assertTrue((own / name).is_dir() and not (own / name).is_symlink())
            self.assertEqual(list((own / "conversations").iterdir()), [])  # Not the other topic's.
            for name in ("antigravity-oauth-token", "log", "brain"):
                self.assertEqual((own / name).resolve(), (cli / name).resolve())
            self.assertFalse(os.path.lexists(own / "conversation_summaries.db"))  # agy makes the topic's own.
            (own / "conversations" / "new.db").write_text("topic-1's")
            (own / "conversation_summaries.db").write_text("topic-1's")
            (own / "antigravity-oauth-token").unlink()  # agy writing a renewed login over the link.
            (own / "antigravity-oauth-token").write_text("renewed in the topic")
        self.assertFalse(first.exists() or second.exists())  # The private homes go; the topics' stay.
        self.assertEqual((store("topic-1", self.root) / "conversations" / "new.db").read_text(), "topic-1's")
        self.assertEqual((cli / "conversation_summaries.db").read_text(), "everyone's")
        self.assertEqual(sorted(path.name for path in (cli / "conversations").iterdir()), ["other.db"])
        with home("topic-1") as again:  # The next turn of the topic finds its conversations and summaries.
            own = again / ".gemini" / "antigravity-cli"
            self.assertTrue((own / "conversations" / "new.db").is_file())
            self.assertEqual((own / "conversation_summaries.db").read_text(), "topic-1's")
            self.assertEqual((own / "antigravity-oauth-token").read_text(), "login")  # The HOME's login again.
            self.assertEqual(stat_mode(store("topic-1", self.root)), 0o700)
        with home("") as shared:  # No topic: the one directory, as before.
            self.assertEqual((shared / ".gemini" / "antigravity-cli").resolve(), cli.resolve())

    def test_a_conversation_from_before_is_moved_into_its_topics_own(self):
        from covey.backends.agy.home import PrivateHome, store
        shared = self.root / ".gemini" / "antigravity-cli" / "conversations"
        shared.mkdir(parents=True)
        for part in ("", "-wal", "-shm"):
            (shared / f"{SID}.db{part}").write_text(f"before{part}")
        own = store("topic-1", self.root) / "conversations"
        home = PrivateHome(self.root / "state", self.root, None, {}, key="topic-1", rules="r", conversation=SID)
        with home as path:
            self.assertEqual((path / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db").read_text(), "before")
        self.assertEqual(sorted(p.name for p in own.iterdir()), [f"{SID}.db", f"{SID}.db-shm", f"{SID}.db-wal"])
        self.assertEqual((own / f"{SID}.db-wal").read_text(), "before-wal")  # Its journal with it.
        self.assertEqual(list(shared.iterdir()), [])  # Gone from where the other turns look.
        (shared / f"{SID}.db").write_text("a copy")  # The topic's own is the one it goes on with.
        with PrivateHome(self.root / "state", self.root, None, {}, key="topic-1", rules="r", conversation=SID) as path:
            self.assertEqual((path / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db").read_text(), "before")
        self.assertEqual((shared / f"{SID}.db").read_text(), "a copy")
        from covey.backends.agy.bridge import AntigravitySessionStore
        self.assertEqual(AntigravitySessionStore().transcript(self.root, SID), own / f"{SID}.db")

    def test_a_topics_turn_runs_in_its_own_home_with_its_conversation_moved_in(self):
        """Without rules or tools too (a 协作 ask, COVEY_SYSTEM_RULES=0): a topic's turn has its own conversations."""
        from covey.backends.agy.home import home_name, store
        shared = self.root / ".gemini" / "antigravity-cli" / "conversations"
        shared.mkdir(parents=True)
        (shared / f"{SID}.db").write_text("before")
        ctx = dataclasses.replace(self.ctx, topic_id="topic-1")
        result, *_rest, record = self.run_agy("ok", session=SID, ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(Path(record["home"]), self.root / "state" / "tmp" / home_name("topic-1", self.root))
        self.assertEqual(Path(record["conversations"]), (store("topic-1", self.root) / "conversations").resolve())
        self.assertTrue((store("topic-1", self.root) / "conversations" / f"{SID}.db").is_file())
        self.assertFalse((shared / f"{SID}.db").exists())

    def test_an_accounts_turn_keeps_the_accounts_login_and_the_topics_conversations(self):
        """backends/agy/accounts.py: another Google account is a HOME of its own whose conversations link to the real
        ones; its turn's conversations are the topic's under the real home, whichever account runs it."""
        from covey.backends.agy.home import PrivateHome, store
        real, account = self.root / "real", self.root / "account"
        (real / ".gemini" / "antigravity-cli" / "conversations").mkdir(parents=True)
        (account / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (account / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("account b")
        os.symlink(real / ".gemini" / "antigravity-cli" / "conversations",
                   account / ".gemini" / "antigravity-cli" / "conversations")
        (real / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db").write_text("before")
        with PrivateHome(self.root / "state", account, None, {}, key="topic-1", rules="r", name_home=real,
                         conversation=SID) as path:
            cli = path / ".gemini" / "antigravity-cli"
            self.assertEqual((cli / "antigravity-oauth-token").read_text(), "account b")
            self.assertEqual((cli / "conversations").resolve(), (store("topic-1", real) / "conversations").resolve())
            self.assertEqual((cli / "conversations" / f"{SID}.db").read_text(), "before")

    def test_agys_own_default_model_and_budget_pass_no_flag(self):
        result, *_rest, record = self.run_agy("ok", ctx=dataclasses.replace(self.ctx, model="", effort=""))
        self.assertFalse(result.is_error, result.text)
        self.assertNotIn("--model", record["argv"])
        self.assertNotIn("--effort", record["argv"])

    def test_without_skip_permissions_agy_asks_for_none(self):
        _result, *_rest, record = self.run_agy("ok", ctx=dataclasses.replace(self.ctx, skip_permissions=False))
        self.assertNotIn("--dangerously-skip-permissions", record["argv"])

    def test_resume_passes_the_conversation_and_rejects_another(self):
        result, *_rest, record = self.run_agy("ok", session=SID)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(record["argv"][record["argv"].index("--conversation") + 1], SID)
        result, _events, replies, _sessions, _record = self.run_agy("mismatch", session=SID)
        self.assertTrue(result.is_error)
        self.assertEqual(result.outcome.error_code, "protocol_error")
        self.assertEqual(replies, [])

    def test_failures_map_to_bridge_codes_without_native_text(self):
        for scenario, code in (("logged-out", "authentication_error"), ("garbage", "protocol_error"),
                               ("busy", "rate_limited"), ("error", "root_failed"),
                               ("exit-after-result", "root_failed"), ("unavailable", "server_fault"),
                               ("quota-window", "rate_limited"), ("quota", "quota_exhausted")):
            with self.subTest(scenario=scenario):
                result, events, replies, _sessions, _record = self.run_agy(scenario)
                self.assertTrue(result.is_error)
                self.assertEqual(result.outcome.error_code, code)
                self.assertFalse(result.outcome.resume_allowed)
                self.assertNotIn("PRIVATE_DETAIL", result.text)
                self.assertEqual(replies, [])
                if scenario == "logged-out":
                    self.assertEqual(result.text, NOT_LOGGED_IN)
                    failure = [d for k, d in events if k == "backend_failure"][-1]
                    self.assertFalse([line for line in failure["stderr"] if "oauth2" in line])

    def test_a_limit_and_a_passing_fault_are_told_from_what_no_retry_gets_past(self):
        """agy's ``result.error`` read for app/turns/auto_retry.py: a limit or a quota that resets by itself (retried), a
        passing server fault (retried), and a login, a spent quota, a safety block, a model the account cannot use or
        anything else (never)."""
        from covey.backends.agy.bridge import error_code
        cases = {
            "rate_limited": ("429 Too Many Requests", "RESOURCE_EXHAUSTED (code 429): rate limit exceeded",
                             "Quota exceeded for quota metric 'Generate Content API requests per minute'",
                             "Your quota will reset after 4h12m. You have exhausted your capacity on this model.",
                             "MODEL_CAPACITY_EXHAUSTED", "No capacity available for this model",
                             "Model capacity exhausted, please try again later"),
            "server_fault": ("UNAVAILABLE (code 503): The model is overloaded.", "INTERNAL (code 500): oops",
                             "DEADLINE_EXCEEDED (code 504)", "stream error: stream ID 7; INTERNAL_ERROR",
                             'Post "https://example.invalid/v1": read: connection reset by peer',
                             "The model API is currently overloaded and may experience intermittent errors.",
                             "unexpected EOF", "context deadline exceeded",
                             "There was a network issue connecting to the server, please try again."),
            "quota_exhausted": ("you are out of credits", "Quota exhausted for this account", "usage limit reached",
                                "You have exhausted your capacity on this model."),
            "authentication_error": ("You are not logged into Antigravity.", "401 Unauthorized",
                                     "authentication failed or timed out",
                                     "Eligibility check failed: Your current account is not eligible for Antigravity, "
                                     "because it is not currently available in your location."),
            # A safety block is never a limit or a fault, whatever else it says (T872: said as what it is).
            "policy_refusal": ("INTERNAL (code 500): response blocked by SAFETY", "429: content violates the usage policy",
                               "UNAVAILABLE: PROHIBITED_CONTENT",
                               "The request violates Google's Generative AI Prohibited Use Policy.",
                               "This prompt violates the Gemini API Additional Terms of Service",
                               '{"error": {"code": "content_policy_violation"}}'),
            "model_unavailable": ("model not found",
                                  'invalid model selection (--model "gemini-4-neon" --effort "xhigh"): --effort is not '
                                  'supported for model "gemini-4-neon"',
                                  "failed to construct executor: unknown model key MODEL_PLACEHOLDER_M535: model not found"),
            # "sign in" and "log in" as words of their own: not inside "assigning" or "catalog index".
            "": ("PRIVATE_DETAIL internal", "PERMISSION_DENIED (code 403): Your location is not eligible",
                 "INVALID_ARGUMENT (code 400): bad request", "tool run_command failed",
                 "protocol violation: unexpected frame", "assigning tool ids failed", "catalog index is stale", ""),
        }
        cases["rate_limited"] += ("model gemini-3.1-pro is out of quota until 2026-11-23T08:00:00Z",
                                  # Ark through an LLM gateway: a minute's tokens, not a spent quota (T1167).
                                  'error: request failed (code 400): {"error":{"code":"InvalidParameter","message":"429: '
                                  'TPM quota exhausted. No spare capacity is currently available to serve over-limit '
                                  'requests."}}', "RPM quota exceeded")
        for code, errors in cases.items():
            for error in errors:
                with self.subTest(error=error):
                    self.assertEqual(error_code(error), code)

    def test_only_words_refusing_the_account_say_it_and_a_bare_eligibility_check_failed_does_not(self):
        """agy 1.5.28's own strings refusing the account's region or eligibility are the account's failure (a login-like
        one: held out, the next account takes over); a bare "Eligibility check failed" is not, for agy printed it for a
        service briefly unavailable or rate-limited at launch too (its release notes): what follows it says which."""
        from covey.backends.agy.errors import error_code
        for words in ("Eligibility check failed: Your current account is not eligible for Antigravity, because it is not "
                      "currently available in your location.", "This account is not eligible for Antigravity.",
                      "Your account is not eligible for Gemini Code Assist at this time.",
                      "Ineligible tier: {reason_code: UNSUPPORTED_LOCATION}"):
            with self.subTest(words=words):
                self.assertEqual(error_code(words), "authentication_error")
        for words, code in (("error: Eligibility check failed", ""),
                            ("Eligibility check failed: UNAVAILABLE (code 503): The service is currently unavailable.",
                             "server_fault"),
                            ("Eligibility check failed: RESOURCE_EXHAUSTED (code 429): Too many requests", "rate_limited"),
                            ("Eligibility check unavailable after 3 attempts; not blocking the session: EOF", "")):
            with self.subTest(words=words):
                self.assertEqual(error_code(words), code)

    def test_stderr_fallback_promotes_eligibility_limits_and_server_faults(self):
        from types import SimpleNamespace
        from covey.backends.agy.errors import failure_words, outcome
        elig = ("error: Eligibility check failed: Your current account is not eligible for Antigravity, "
                "because it is not currently available in your location.")
        rows_no_result = SimpleNamespace(invalid=False, result=None, sid=None)
        self.assertEqual(outcome(rows_no_result, 1, elig, threading.Event()), ("failed", "authentication_error"))
        self.assertIn("地区或当前资格不可用", failure_words(self.ctx, "authentication_error", elig, None, time.time()))
        rows_with_sid = SimpleNamespace(invalid=False, result={"status": "ERROR", "error": ""}, sid=SID)
        self.assertEqual(outcome(rows_with_sid, 1, elig, threading.Event()), ("failed", "authentication_error"))
        # A login word in a line of a conversation under way may be a tool's: the account is not held out for it.
        self.assertNotEqual(outcome(rows_with_sid, 1, "error: git credential helper failed: authentication required",
                                    threading.Event())[1], "authentication_error")
        self.assertEqual(outcome(rows_no_result, 1, "error: 429 Too Many Requests", threading.Event()),
                         ("failed", "rate_limited"))
        self.assertEqual(outcome(rows_no_result, 1, "error: UNAVAILABLE (code 503): overloaded", threading.Event()),
                         ("failed", "server_fault"))
        cancelled = threading.Event()
        cancelled.set()
        self.assertEqual(outcome(rows_no_result, 1, "error: UNAVAILABLE (code 503): overloaded", cancelled),
                         ("failed", "process_exit"))

    def test_authentication_error_recognized_with_or_without_sid_and_gives_relogin_words(self):
        from types import SimpleNamespace
        from covey.backends.agy.errors import failure_words, outcome

        stderr = "Error: authentication required. Run 'agy' to log in, then retry.\n"
        stopped = threading.Event()
        for sid, result in (
            (None, None),
            (None, {"status": "ERROR", "error": ""}),
            (SID, None),
            (SID, {"status": "ERROR", "error": ""}),
            (SID, {"status": "ERROR", "error": "authentication failed or timed out"}),
        ):
            with self.subTest(sid=sid, result=result):
                rows = SimpleNamespace(sid=sid, result=result, invalid=False)
                self.assertEqual(outcome(rows, 1, stderr, stopped), ("failed", "authentication_error"))

        # Structured AGY_ERROR auth frames with a sid also classify as authentication_error,
        # while step-401 error_id in NOT_FOUND and child tool stderr still do not trip false positives.
        rows_sid = SimpleNamespace(sid=SID, result=None, invalid=False)
        agy_401 = 'AGY_ERROR: {"error_id":"traj-1","short_error":"UNAUTHENTICATED (code 401): token expired"}\n'
        self.assertEqual(outcome(rows_sid, 1, agy_401, stopped), ("failed", "authentication_error"))
        not_found_401 = 'AGY_ERROR: {"error_id":"traj-401","short_error":"NOT_FOUND (code 404): entity not found"}\n'
        self.assertEqual(outcome(rows_sid, 1, not_found_401, stopped), ("failed", "server_fault"))
        tool_err = "error: git credential helper failed: authentication required\n"
        self.assertNotEqual(outcome(rows_sid, 1, tool_err, stopped)[1], "authentication_error")

        # failure_words returns Chinese relogin guidance for ordinary login expiry while keeping region wording.
        words = failure_words(self.ctx, "authentication_error", stderr, None, 0.0)
        self.assertEqual(words, NOT_LOGGED_IN)
        self.assertIn("agy", words)
        self.assertIn("Google OAuth", words)
        elig = "This account is not eligible for Antigravity."
        self.assertIn("地区或当前资格不可用", failure_words(self.ctx, "authentication_error", elig, None, 0.0))

        # End-to-end logged-out run populates failure_detail for web/card relogin guidance.
        result, _events, _replies, _sessions, _record = self.run_agy("logged-out")
        self.assertEqual(result.outcome.error_code, "authentication_error")
        self.assertEqual(result.failure_detail, NOT_LOGGED_IN)

    def test_a_failure_says_what_it_was_and_agys_own_words_go_to_the_card(self):
        """T872: a failure agy named is said as what it was (a model the account lost: the title's failure_detail), and
        whatever the error, agy's own words go to the card's 技术详情 (backend_said) and the run's log."""
        for scenario, code, title, said in (
                ("model-gone", "model_unavailable", "Antigravity 不认 gemini-3.8-pro-high", "invalid model selection"),
                ("refused", "policy_refusal", "", "response blocked by SAFETY"),
                ("bad-request", "root_failed", "", "INVALID_ARGUMENT (code 400): * GenerateContentRequest.tools"),
                ("error", "root_failed", "", "PRIVATE_DETAIL internal"),
                # Ended with no result and no error line: its last line of stderr (T872).
                ("crash", "process_exit", "", "panic: runtime error: index out of range")):
            with self.subTest(scenario=scenario):
                result, events, _replies, _sessions, _record = self.run_agy(scenario)
                self.assertEqual((result.is_error, result.outcome.error_code), (True, code))
                self.assertEqual(result.failure_detail.startswith(title) and bool(result.failure_detail) == bool(title),
                                 True, result.failure_detail)
                self.assertIn(said, result.backend_said)
                self.assertNotIn("PRIVATE_DETAIL", result.text)
                failure = [d for k, d in events if k == "backend_failure"][-1]
                self.assertEqual(failure["code"], code)

    def test_a_quota_back_in_days_is_spent_held_and_refused_before_the_next_turn_starts(self):
        """T872, 2026-11-27: "Individual quota reached … Resets in 157h33m41s" was a passing limit, retried every few
        minutes, each failing. It is a spent quota with its reset (app/turns/auto_retry.py retries none that far off), and the
        model's group is held: the next turn on it is refused before it starts, until HOLD_RECHECK passes."""
        from covey.backends.agy import accounts
        before = time.time()
        result, *_rest = self.run_agy("quota-days")
        self.assertEqual(result.outcome.error_code, "quota_exhausted")
        self.assertAlmostEqual(result.limit["reset_at"] - before, 157 * 3600 + 33 * 60 + 41, delta=60)
        self.assertIn("gemini-3.8-pro-high 额度用完了", result.failure_detail)
        self.assertIn("恢复", result.failure_detail)
        self.assertNotIn("PRIVATE_DETAIL", result.failure_detail)
        code, words, reset, more = self.backend.start_refusal(self.ctx)
        self.assertEqual((code, reset, more), ("quota_exhausted", result.limit["reset_at"], {"group": "gemini"}))
        self.assertIn("额度用完了", words)
        # The same group's other models too; another group's not; the hold over after the recheck wait.
        self.assertIsNotNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-3.8-flash")))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="claude-opus-4-6-thinking")))
        later = time.time() + accounts.HOLD_RECHECK + 1
        self.assertIsNone(accounts.holding(self.ctx.state_dir, self.ctx.model, now=later))
        # A window that comes back within hours stays a passing limit, retried at its reset.
        result, *_rest = self.run_agy("quota-window")
        self.assertEqual(result.outcome.error_code, "rate_limited")
        self.assertAlmostEqual(result.limit["reset_at"] - time.time(), 3723, delta=60)

    def test_native_models_are_never_refused_from_cached_catalog_before_start(self):
        """Cached launch-models/agy.json may lag a login switch or hold a partial native list (e.g. non-Ultra subset):
        never pre-refuse native Antigravity models from the cache before agy itself runs."""
        folder = Path(self.ctx.state_dir) / "launch-models"
        folder.mkdir(parents=True, exist_ok=True)
        # Even a populated partial native list (e.g. missing gemini-4-neon during login-cache window) must not block.
        (folder / "agy.json").write_text(json.dumps({"models": {
            "claude-sonnet-5-5": {"display_name": "Claude Sonnet 5.5", "levels": ["high"]},
            "gemini-4-hydrogen": {"display_name": "Gemini 4 Hydrogen", "levels": ["high"]},
            "claude-opus-5-5": {"display_name": "Claude Opus 5.5", "levels": ["high"]},
        }}))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-4-neon")))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-4-hydrogen")))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="")))
        (folder / "agy.json").write_text(json.dumps({"models": {}}))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-4-neon")))

    def test_gateway_models_are_refused_only_within_their_providers_cached_catalog(self):
        """Prefixed gateway/extension models are still refused when absent from their own provider's cached entries,
        while a missing provider prefix or native model never triggers a false refusal."""
        from covey.core.providers import Provider
        from covey.backends.agy import bridge as agy_bridge

        folder = Path(self.ctx.state_dir) / "launch-models"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "agy.json").write_text(json.dumps({"models": {
            "acme/gemini-4-pro": {"display_name": "Gemini 4 Pro", "levels": ["high"]},
        }}))
        # Native model passes through to agy whether the cache has only gateway models or partial native models.
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-4-neon")))
        # Missing gateway model is refused when that provider has entries in the catalog.
        code, words, reset = self.backend.start_refusal(dataclasses.replace(self.ctx, model="acme/removed-model"))
        self.assertEqual((code, reset), ("model_unavailable", 0.0))
        self.assertIn("acme/removed-model", words)
        # Another declared provider with zero entries in the catalog (e.g. temporarily unreachable) is not false-refused.
        other = Provider("other", "agy", "Other", "other/", "gateway")
        with mock.patch.object(agy_bridge, "provider_of", return_value=other):
            self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="other/gemini-4-pro")))
        # Adding partial native entries still never refuses native gemini-4-neon.
        (folder / "agy.json").write_text(json.dumps({"models": {
            "gemini-4-hydrogen": {"display_name": "Gemini 4 Hydrogen", "levels": ["high"]},
            "acme/gemini-4-pro": {"display_name": "Gemini 4 Pro", "levels": ["high"]},
        }}))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-4-neon")))

    def test_refresh_model_catalog_strips_gateway_env_and_follows_active_multi_account(self):
        """Native ``agy models`` strips leaked AGY_LLM_GATEWAY_* vars and probes the active unheld account from
        agy-accounts.json, while ``catalog_fingerprint`` changes on login token updates and account switches."""
        from types import SimpleNamespace
        from covey.backends.agy import accounts as agy_accounts, bridge as agy_bridge
        from covey.core import agy_home as core_agy_home

        # 1) Leaked gateway relay env vars must be stripped before probing native agy models.
        seen_envs = []

        def fake_run(cmd, **kwargs):
            seen_envs.append(dict(kwargs.get("env") or {}))
            return SimpleNamespace(returncode=0, stdout="gemini-4-neon-high\tGemini 4 Neon (High)\n", stderr="")

        with mock.patch.dict(os.environ, {
            "AGY_LLM_GATEWAY_URL": "http://127.0.0.1:19999",
            "AGY_LLM_GATEWAY_API_KEY": "placeholder",
            "AGY_LLM_GATEWAY_WIRE_PROTOCOL": "genai",
            "AGY_LLM_GATEWAY_HEADERS": "X-Test: 1",
            "AGY_LLM_GATEWAY_PROXY_URL": "http://127.0.0.1:8888",
        }):
            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=fake_run), \
                    mock.patch.object(agy_bridge, "gateway_models", return_value={}), \
                    mock.patch.object(agy_bridge, "extension_models", return_value={}):
                catalog = self.backend.refresh_model_catalog(self.ctx)
        self.assertIn("gemini-4-neon", catalog)
        self.assertEqual(len(seen_envs), 1)
        for leaked in agy_bridge._NATIVE_STRIP_ENV:
            self.assertNotIn(leaked, seen_envs[0])

        # 2) auth_fingerprint changes when token file appears, changes size/mtime, or vanishes.
        token = self.root / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        token.parent.mkdir(parents=True, exist_ok=True)
        fp_missing = core_agy_home.auth_fingerprint({"HOME": str(self.root)})
        token.write_text("fake-token-a")
        fp_a = core_agy_home.auth_fingerprint({"HOME": str(self.root)})
        self.assertNotEqual(fp_missing, fp_a)
        token.write_text("fake-token-account-b")
        fp_b = core_agy_home.auth_fingerprint({"HOME": str(self.root)})
        self.assertNotEqual(fp_a, fp_b)

        # 3) Multi-account: refresh_model_catalog & catalog_fingerprint follow the active unheld Gemini account.
        acct_b = self.root / "acct-b"
        tok_b = acct_b / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
        tok_b.parent.mkdir(parents=True, exist_ok=True)
        tok_b.write_text("fake-token-b")
        cfg = self.root / "agy-accounts.json"
        cfg.write_text(json.dumps({"accounts": [
            {"name": "主号"},
            {"name": "副号", "home": str(acct_b)},
        ]}))
        records = agy_accounts.Records(self.ctx.state_dir)
        records.change(lambda s: s["active"].__setitem__("gemini", "主号"))
        with mock.patch.dict(os.environ, {"COVEY_AGY_ACCOUNTS": str(cfg)}):
            fp_main = self.backend.catalog_fingerprint(self.ctx)
            self.assertEqual(fp_main[0], "主号")
            # Switch active Gemini account to 副号: fingerprint changes and refresh links 副号's token.
            records.change(lambda s: s["active"].__setitem__("gemini", "副号"))
            fp_sub = self.backend.catalog_fingerprint(self.ctx)
            self.assertEqual(fp_sub[0], "副号")
            self.assertNotEqual(fp_main, fp_sub)
            linked_targets = []

            def check_link(cmd, **kwargs):
                home = Path(kwargs["env"]["HOME"])
                linked_targets.append(os.readlink(home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"))
                return SimpleNamespace(returncode=0, stdout="gemini-4-neon-high\tGemini 4 Neon (High)\n", stderr="")

            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=check_link), \
                    mock.patch.object(agy_bridge, "gateway_models", return_value={}), \
                    mock.patch.object(agy_bridge, "extension_models", return_value={}):
                self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(linked_targets, [str(tok_b)])

    def test_refresh_model_catalog_goes_on_to_the_next_account_when_one_is_signed_out_or_refused(self):
        """With several accounts, ``agy models`` failing for the account itself (its login gone, its region refused) holds
        it out as a turn's failure would and lists with the next account; what agy said goes to the log."""
        from types import SimpleNamespace
        from covey.backends.agy import accounts as agy_accounts, bridge as agy_bridge

        acct_b = self.root / "acct-b"
        (acct_b / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (acct_b / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("fake-token-b")
        cfg = self.root / "agy-accounts.json"
        cfg.write_text(json.dumps({"accounts": [{"name": "主号"}, {"name": "副号", "home": str(acct_b)}]}))
        records = agy_accounts.Records(self.ctx.state_dir)
        listing = SimpleNamespace(returncode=0, stdout="gemini-4-neon-high\tGemini 4 Neon (High)\n", stderr="")
        for said, reason in (("Authentication required. Please visit the URL to log in:", None),
                             ("error: Eligibility check failed: This account is not eligible for Antigravity.",
                              "eligibility")):
            with self.subTest(said=said):
                records.change(lambda s: (s["login"].clear(), s["active"].update({"gemini": "主号", "3p": "主号"})))
                homes = []

                def run(cmd, **kwargs):
                    homes.append(kwargs["env"]["HOME"])
                    if len(homes) == 1:
                        return SimpleNamespace(returncode=1, stdout="", stderr=said)
                    return listing

                with mock.patch.dict(os.environ, {"COVEY_AGY_ACCOUNTS": str(cfg)}), \
                        mock.patch.object(agy_bridge.subprocess, "run", side_effect=run), \
                        mock.patch.object(agy_bridge, "gateway_models", return_value={}), \
                        mock.patch.object(agy_bridge, "extension_models", return_value={}), \
                        self.assertLogs("covey.backends.agy.bridge", level="WARNING") as logs:
                    catalog = self.backend.refresh_model_catalog(self.ctx)
                self.assertIn("gemini-4-neon", catalog)
                self.assertEqual(len(homes), 2)
                state = records.read()
                self.assertEqual(state["active"], {"gemini": "副号", "3p": "副号"})
                self.assertEqual(state["login"]["主号"].get("reason"), reason)
                self.assertIn(said, "\n".join(logs.output))

    def test_refresh_model_catalog_keeps_cached_native_models_and_logs_on_transient_failure(self):
        """When ``agy models`` fails transiently while gateway models are available, keep cached native models from
        launch-models/agy.json and emit a warning log instead of wiping native models; explicit auth failures still
        drop native models."""
        from types import SimpleNamespace
        from covey.backends.agy import bridge as agy_bridge

        folder = Path(self.ctx.state_dir) / "launch-models"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "agy.json").write_text(json.dumps({"models": {
            "gemini-4-neon": {"display_name": "Gemini 4 Neon", "levels": ["low", "high"], "default": "high"},
            "stale-gw/old": {"display_name": "Old GW", "levels": ["high"]},
        }}))
        gw_rows = {
            "acme/gemini-4-pro": {"display_name": "Gemini 4 Pro (Acme)",
                                  "supported_reasoning_levels": [{"effort": "high"}]},
        }
        # Transient timeout: preserves cached native models (not stale gateway entries) alongside fresh gateway rows.
        with mock.patch.object(agy_bridge.subprocess, "run", side_effect=subprocess.TimeoutExpired(["agy", "models"], 60)), \
                mock.patch.object(agy_bridge, "gateway_models", return_value=gw_rows), \
                mock.patch.object(agy_bridge, "extension_models", return_value={}), \
                self.assertLogs("covey.backends.agy.bridge", level="WARNING") as logs:
            refreshed = self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(set(refreshed), {"gemini-4-neon", "acme/gemini-4-pro"})
        self.assertEqual(refreshed["gemini-4-neon"], {
            "display_name": "Gemini 4 Neon",
            "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}],
            "default_reasoning_level": "high",
        })
        self.assertIn("1 saved native", "\n".join(logs.output))

        # Non-auth non-zero exit also preserves cached native models with a warning log.
        transient_fail = SimpleNamespace(returncode=1, stdout="", stderr="rpc service temporarily unavailable")
        with mock.patch.object(agy_bridge.subprocess, "run", return_value=transient_fail), \
                mock.patch.object(agy_bridge, "gateway_models", return_value=gw_rows), \
                mock.patch.object(agy_bridge, "extension_models", return_value={}), \
                self.assertLogs("covey.backends.agy.bridge", level="WARNING") as logs:
            refreshed_err = self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(set(refreshed_err), {"gemini-4-neon", "acme/gemini-4-pro"})
        self.assertIn("退出码 1", "\n".join(logs.output))

        # Explicit auth failure drops cached native models and logs a warning while keeping gateway models.
        auth_fail = SimpleNamespace(returncode=1, stdout="", stderr="401 unauthorized: not signed in")
        with mock.patch.object(agy_bridge.subprocess, "run", return_value=auth_fail), \
                mock.patch.object(agy_bridge, "gateway_models", return_value=gw_rows), \
                mock.patch.object(agy_bridge, "extension_models", return_value={}), \
                self.assertLogs("covey.backends.agy.bridge", level="WARNING") as logs:
            refreshed_auth = self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(set(refreshed_auth), {"acme/gemini-4-pro"})
        self.assertIn("0 saved native", "\n".join(logs.output))

        # agy that cannot run at all, or a listing that answered with no models, drops them too.
        empty = SimpleNamespace(returncode=0, stdout="", stderr="")
        for outcome in ({"side_effect": FileNotFoundError(2, "No such file or directory")}, {"return_value": empty}):
            with mock.patch.object(agy_bridge.subprocess, "run", **outcome), \
                    mock.patch.object(agy_bridge, "gateway_models", return_value=gw_rows), \
                    mock.patch.object(agy_bridge, "extension_models", return_value={}), \
                    self.assertLogs("covey.backends.agy.bridge", level="WARNING"):
                self.assertEqual(set(self.backend.refresh_model_catalog(self.ctx)), {"acme/gemini-4-pro"})

    def test_a_stopped_turn_is_never_a_limit_or_a_fault(self):
        """The stop's own end (agy cut off mid-stream) says cancelled, never what app/turns/auto_retry.py would retry."""
        from types import SimpleNamespace
        from covey.backends.agy.bridge import stream_outcome
        stopped, running = threading.Event(), threading.Event()
        stopped.set()
        for error in ("UNAVAILABLE (code 503): stream closed", "429 Too Many Requests"):
            with self.subTest(error=error):
                rows = SimpleNamespace(result={"status": "ERROR", "error": error}, invalid=False, sid=SID)
                self.assertEqual(stream_outcome(rows, 1, stopped), ("cancelled", "cancelled"))
                self.assertIn(stream_outcome(rows, 1, running)[1], ("server_fault", "rate_limited"))
        # A login that failed is still said as one.
        rows = SimpleNamespace(result={"status": "ERROR", "error": "401 Unauthorized"}, invalid=False, sid=SID)
        self.assertEqual(stream_outcome(rows, 1, stopped), ("failed", "authentication_error"))

    def test_a_not_found_once_the_conversation_is_under_way_is_a_passing_fault(self):
        """2026-12-09: Antigravity said NOT_FOUND (code 404) three to five tool steps into four turns of gemini-4-neon, its
        AGY_ERROR saying retryable false; each turn run again went through, and the owner had to click 检查并继续 for each.
        Once the conversation began it is a passing server fault, which app/turns/auto_retry.py retries; before it began,
        or at a stop, it stays what it was."""
        from types import SimpleNamespace
        from covey.backends.agy.errors import outcome
        stderr = ("error: NOT_FOUND (code 404): Requested entity was not found.\n"
                  'AGY_ERROR: {"short_error":"NOT_FOUND (code 404): Requested entity was not found.","status":"NOT_FOUND",'
                  '"error_code":404,"code_kind":"http","retryable":false}')
        running, stopped = threading.Event(), threading.Event()
        stopped.set()
        midway = SimpleNamespace(result={"status": "ERROR", "error": ""}, invalid=False, sid=SID)
        self.assertEqual(outcome(midway, 3, stderr, running), ("failed", "server_fault"))
        self.assertEqual(outcome(midway, 3, stderr, stopped), ("failed", "root_failed"))
        unstarted = SimpleNamespace(result=None, invalid=False, sid=None)
        self.assertEqual(outcome(unstarted, 3, stderr, running), ("failed", "process_exit"))
        # Another error the turn did not name stays as it was.
        other = "error: INVALID_ARGUMENT (code 400): bad request"
        self.assertEqual(outcome(midway, 3, other, running), ("failed", "root_failed"))
        # The failed request's step in AGY_ERROR's error_id is no status code: step 401 is not a login, 429 not a limit.
        for step in ("401", "429"):
            with self.subTest(step=step):
                named = stderr.replace('"retryable":false}', f'"retryable":false,"error_id":"5b2fbc50-9a0e-4c1d-8b5e-1f2a3b4c5d6e-{step}"}}')
                self.assertEqual(outcome(midway, 3, named, running), ("failed", "server_fault"))
                self.assertEqual(outcome(unstarted, 3, named, running), ("failed", "process_exit"))

    def test_a_request_lost_midway_goes_on_once_in_the_same_conversation(self):
        """A NOT_FOUND that lost one model request of the conversation (9 turns of 12-09 to 12-10 failed on it, each one
        run again went through): the same conversation goes on once, the model told why and to write its last reply
        again; a second one ends the turn as a server fault for app/turns/auto_retry.py."""
        result, events, runs = self.run_watched("lost")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id), ("完成", SID))
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1]["argv"][runs[1]["argv"].index("--conversation") + 1], SID)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertTrue(message.startswith("（刚才那次模型请求被 Antigravity 的服务端回了 NOT_FOUND（404）"), message)
        self.assertIn("把它完整地再写一遍", message)
        notes = [d["text"] for k, d in events if k == "progress_note" and d.get("id") == "agy-lost-1"]
        self.assertEqual(notes, ["Antigravity 服务端对一次模型请求回了 NOT_FOUND（404），在同一个会话里接着做"])
        (self.root / "record.json.all").unlink()
        result, _events, runs = self.run_watched("lost-always")
        self.assertEqual(len(runs), 2)
        self.assertEqual((result.is_error, result.outcome.error_code), (True, "server_fault"))
        self.assertIn("NOT_FOUND", result.backend_said)

    def test_a_bare_invalid_argument_midway_goes_on_once_then_ends_the_turn_unretried(self):
        """2026-12-12: the fifth model request of a lead's turn ended INVALID_ARGUMENT (code 400) with no reason, its
        answer already streaming; the turn failed root_failed and its conversation of 3000 steps was left. One such
        request lost goes on once in the same conversation, the model told what came back; a second ends the turn as
        root_failed, which nothing retries later (each retry would send the whole context again), and its card has the
        failed request's error_id."""
        result, events, runs = self.run_watched("bare-400")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id), ("完成", SID))
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1]["argv"][runs[1]["argv"].index("--conversation") + 1], SID)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertTrue(message.startswith("（刚才那次模型请求被 Antigravity 的服务端回了 INVALID_ARGUMENT（400，没说原因）"),
                        message)
        notes = [d["text"] for k, d in events if k == "progress_note" and d.get("id") == "agy-lost-1"]
        self.assertEqual(notes, ["Antigravity 服务端对一次模型请求回了 INVALID_ARGUMENT（400，没说原因），在同一个会话里接着做"])
        (self.root / "record.json.all").unlink()
        result, _events, runs = self.run_watched("bare-400-always")
        self.assertEqual(len(runs), 2)
        self.assertEqual((result.is_error, result.outcome.error_code), (True, "root_failed"))
        self.assertEqual(result.backend_error_id, "6105fd4f-0000-4000-8000-000000000000-3017")
        self.assertIn("INVALID_ARGUMENT", result.backend_said)

    def test_only_a_400_that_names_no_reason_counts_as_a_request_lost(self):
        """The bare sentence alone, as agy wrote it on 2026-12-12 (its ``error:`` line with "(response may be truncated)",
        its AGY_ERROR's short_error, its result's error), and only once the conversation began and not at a stop. A 400
        that names its reason would fail again as it is and stays what it was: a tool's schema (T839, 11-26), a context
        over the window (11-30), a region (11-23), a file type a gateway refused (12-11)."""
        from types import SimpleNamespace
        from covey.backends.agy.errors import BARE_400, error_id, lost_midway, outcome
        error = "INVALID_ARGUMENT (code 400): Request contains an invalid argument."
        stderr = (f"error: {error} (response may be truncated)\n"
                  f'AGY_ERROR: {{"short_error":"{error}","status":"INVALID_ARGUMENT","error_code":400,"code_kind":"http",'
                  '"retryable":false,"error_id":"6105fd4f-a282-440a-954d-0e9139635948-3017"}')
        running, stopped = threading.Event(), threading.Event()
        stopped.set()
        midway = SimpleNamespace(result={"status": "ERROR", "error": error}, invalid=False, sid=SID)
        self.assertEqual(lost_midway(midway, stderr), BARE_400)
        self.assertEqual(outcome(midway, 0, stderr, running), ("failed", "root_failed"))  # Not a fault retried later.
        self.assertEqual(error_id(stderr), "6105fd4f-a282-440a-954d-0e9139635948-3017")
        self.assertEqual(lost_midway(SimpleNamespace(result={"status": "ERROR", "error": ""}, invalid=False, sid=SID),
                                     stderr), BARE_400)  # Said on stderr alone.
        self.assertEqual(lost_midway(SimpleNamespace(result=None, invalid=False, sid=None), stderr), "")
        named = {
            "schema": "INVALID_ARGUMENT (code 400): * GenerateContentRequest.tools[0].function_declarations[27]"
                      ".parameters.properties[items].items.properties[waiting_on].enum[1]: cannot be empty",
            "window": "INVALID_ARGUMENT (code 400): The input token count (1088617) exceeds the maximum number of tokens "
                      "allowed (1048576).",
            "region": "FAILED_PRECONDITION (code 400): User location is not supported for the API use.",
            "file type": "INVALID_ARGUMENT (code 400): Upstream error (400): {\"error\":{\"code\":\"InvalidParameter\","
                         "\"message\":\"Unsupported mime_type 'video/mp4' in document content.\"}}",
            "more after it": "INVALID_ARGUMENT (code 400): Request contains an invalid argument. tools[3].name: bad",
            "beside a named one": f"{error}\nINVALID_ARGUMENT (code 400): * GenerateContentRequest.contents: empty",
        }
        for why, words in named.items():
            with self.subTest(why=why):
                rows = SimpleNamespace(result={"status": "ERROR", "error": words}, invalid=False, sid=SID)
                said = f"error: {words.splitlines()[0]} (response may be truncated)"
                self.assertEqual(lost_midway(rows, said), "")
                self.assertNotEqual(outcome(rows, 0, said, running)[1], "server_fault")

    def test_an_upstream_error_400_is_no_server_fault(self):
        """2026-12-11: a gateway's "Upstream error (400)" (its upstream refused a .mp4 the model read) was read as a
        server fault for "stream error" in "Upstream error" and queued for an automatic retry that would send it again.
        A stream's own error stays a fault."""
        from types import SimpleNamespace
        from covey.backends.agy.errors import error_code, outcome
        said = ('error: Upstream error (400): {"error":{"code":"InvalidParameter","message":"{\\"error\\":{\\"message\\":'
                '\\"Unsupported mime_type \'video/mp4\' in document content.\\",\\"code\\":\\"invalid_request\\"}}",'
                '"param":"","type":"BadRequest"}} (response may be truncated)')
        rows = SimpleNamespace(result={"status": "ERROR", "error": ""}, invalid=False, sid=SID)
        self.assertEqual(outcome(rows, 0, said, threading.Event()), ("failed", "root_failed"))
        for fault in ("stream error: stream ID 5; INTERNAL_ERROR", "http2: stream closed", "upstream stream error"):
            with self.subTest(fault=fault):
                self.assertEqual(error_code(fault), "server_fault")

    def test_a_long_agy_error_line_keeps_its_end_in_the_log(self):
        """An AGY_ERROR whose short_error is long (a gateway's whole JSON) lost its retryable and error_id to the log's
        400 characters (2026-12-11): its middle gives way, marked, and its end stays."""
        from covey.app.turns.runs import log_backend_failure
        from covey.backends.agy.errors import stderr_lines
        line = ('AGY_ERROR: {"short_error":"INVALID_ARGUMENT (code 400): Upstream error (400): ' + "x" * 600 + '",'
                '"status":"INVALID_ARGUMENT","error_code":400,"code_kind":"http","retryable":false,'
                '"error_id":"5b2fbc50-9a0e-4c1d-8b5e-1f2a3b4c5d6e-3017"}')
        [kept] = stderr_lines(line)
        self.assertTrue(kept.startswith('AGY_ERROR: {"short_error":"INVALID_ARGUMENT (code 400)'), kept)
        self.assertTrue(kept.endswith('"retryable":false,"error_id":"5b2fbc50-9a0e-4c1d-8b5e-1f2a3b4c5d6e-3017"}'), kept)
        self.assertIn("中间省略", kept)
        self.assertLess(len(kept), 440)
        logged = []
        log_backend_failure(logged.append, 7, {"status": "failed", "code": "root_failed", "stderr": [kept, "y" * 900]})
        self.assertIn(f"backend stderr job=#7 | {kept}", logged)  # Already bounded: as it is.
        self.assertTrue(logged[-1].endswith("y" * 120) and "中间省略" in logged[-1], logged[-1])

    def test_a_subagent_lost_to_not_found_is_sent_again_once(self):
        """agy ends a subagent whose request comes back NOT_FOUND and never sends it again (2026-12-11): the turn's rules
        say to send the same task once more, then go on without it and say so."""
        from covey.backends.agy.bridge import FILE_LINKS, SUBAGENT_LOST
        note, links = self.backend.prompt_notes(self.ctx)
        self.assertTrue(note.endswith(SUBAGENT_LOST), note)
        self.assertEqual(links, FILE_LINKS)
        self.assertIn("NOT_FOUND（code 404）", SUBAGENT_LOST)
        self.assertIn("原样重新派一次", SUBAGENT_LOST)

    def test_stop_ends_the_process_and_is_not_resumable(self):
        cancel = threading.Event()
        threading.Timer(1.0, cancel.set).start()
        started = time.monotonic()
        result, *_rest = self.run_agy("slow", cancel=cancel)
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result.outcome.status, "cancelled")
        self.assertFalse(result.outcome.resume_allowed)

    def test_a_supplement_stops_the_turn_and_the_conversation_goes_on_with_it(self):
        os.environ["FAKE_AGY_SCENARIO"] = "steer"
        events, replies, controls, tools = [], [], [], threading.Event()

        def event(kind, data, control):
            events.append((kind, data))
            if kind == "tool" and data.get("status") == "running":
                tools.set()
        done = {}
        request = RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
            event=event, control=controls.append, verified_reply=replies.append),
            inputs=RunInputs(threading.Event(), run_id=RUN))
        worker = threading.Thread(target=lambda: done.update(result=self.backend.run(request)))
        worker.start()
        self.assertTrue(tools.wait(20))
        control = controls[0]
        control.steer("改成 B", "ev-1")
        # The command runs on: a supplement waits for its step. The owner's 打断它，马上读 (or an urgent one) stops it.
        time.sleep(0.5)
        self.assertTrue(worker.is_alive() and not (self.root / "record.json.all").read_text().count("--conversation"))
        self.assertEqual(control.stop_command("Bridge 停了命令"), {"stopped": ["ls"]})
        worker.join(30)
        result = done["result"]
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id), ("完成", SID))
        runs = [json.loads(line) for line in (self.root / "record.json.all").read_text().splitlines()]
        self.assertEqual(len(runs), 2)
        self.assertNotIn("--conversation", runs[0]["argv"])
        self.assertEqual(runs[1]["argv"][runs[1]["argv"].index("--conversation") + 1], SID)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertTrue(message.startswith("用户补充（你刚才的执行被这条补充打断了") and message.endswith("改成 B"), message)
        self.assertIn("停下来的命令没有跑完", message)
        self.assertLess(message.index("Bridge 停了命令"), message.index("改成 B"))
        self.assertIn("最后的回复要写完整的结论", message)
        self.assertIn(("steer_read", {"event_id": "ev-1"}), events)
        steps = {}
        for kind, data in events:
            if kind == "tool":
                steps[data["id"]] = data["status"]
        # The stopped command ends failed; the next process's steps have keys of their own.
        self.assertEqual(steps, {"step-2": "failed", "step-1-2": "done"})
        self.assertEqual([k for k, _d in events].count("trace_finished"), 1)
        child = int((self.root / "record.json.child").read_text())
        self.assertFalse(Path(f"/proc/{child}").exists() and "python" in Path(f"/proc/{child}/cmdline").read_text())
        self.assertIsNone(controls[-1])  # The controls are dropped when the turn ends.
        with self.assertRaises(SteerRefused):
            control.steer("太晚了", "ev-2")

    def test_a_supplement_waits_for_the_running_step_and_the_next_process_reads_it_after_it(self):
        os.environ["FAKE_AGY_SCENARIO"] = "steer-between"
        events, controls, tools = [], [], threading.Event()

        def event(kind, data, control):
            events.append((kind, data))
            if kind == "tool" and data.get("status") == "running":
                tools.set()
        done = {}
        request = RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
            event=event, control=controls.append, verified_reply=lambda reply: None),
            inputs=RunInputs(threading.Event(), run_id=RUN))
        worker = threading.Thread(target=lambda: done.update(result=self.backend.run(request)))
        worker.start()
        self.assertTrue(tools.wait(20))
        controls[0].steer("改成 B", "ev-1")
        time.sleep(0.7)
        child = int((self.root / "record.json.child").read_text())
        self.assertTrue(Path(f"/proc/{child}").exists())  # The step's command was not stopped.
        self.assertEqual(len((self.root / "record.json.all").read_text().splitlines()), 1)
        (self.root / "record.json.go").write_text("")  # The command ends: the step is DONE, then the process stops.
        worker.join(40)
        result = done["result"]
        self.assertFalse(result.is_error, result.text)
        runs = [json.loads(line) for line in (self.root / "record.json.all").read_text().splitlines()]
        self.assertEqual(len(runs), 2)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertTrue(message.startswith("用户补充（上一步做完后停下来读这条补充") and message.endswith("改成 B"), message)
        self.assertNotIn("停下来的命令没有跑完", message)
        self.assertIn("最后的回复要写完整的结论", message)
        self.assertIn(("steer_read", {"event_id": "ev-1"}), events)
        steps = {}
        for kind, data in events:
            if kind == "tool":
                steps[data["id"]] = data["status"]
        self.assertEqual(steps["step-2"], "done")  # Its command finished: the stop did not fail it.

    def test_a_supplement_held_while_the_turn_starts_waits_until_agy_took_the_words_in(self):
        """A supplement sent as the turn starts is held and tried again each second (app/steer/steering.py _send_held).
        Taken once agy said its conversation (init), its SIGINT came before agy had sent the turn's words to it: the
        next process went on with the supplement alone and the words never reached the model (12-12, a lead's turn
        lost the owner's message and its 专项状态 block). It is taken once agy took the words in (user_input)."""
        os.environ["FAKE_AGY_SCENARIO"] = "steer-early"
        events, controls, sent, stop = [], [], threading.Event(), threading.Event()
        done = {}
        request = RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
            event=lambda kind, data, control: events.append((kind, data)), control=controls.append,
            verified_reply=lambda reply: None), inputs=RunInputs(threading.Event(), run_id=RUN))

        def held():  # As _send_held: tried again while it is not ready, sent once.
            while not stop.is_set():
                try:
                    if controls and controls[0] is not None:
                        controls[0].steer("改成 B", "ev-1")
                        sent.set()
                        return
                except SteerNotReady:
                    pass
                time.sleep(0.02)
        sender = threading.Thread(target=held)
        sender.start()
        self.addCleanup(stop.set)
        worker = threading.Thread(target=lambda: done.update(result=self.backend.run(request)))
        worker.start()
        marker = self.root / "record.json.init"
        waited = time.monotonic() + 20
        while not marker.exists() and time.monotonic() < waited:
            time.sleep(0.02)
        self.assertTrue(marker.exists())
        time.sleep(0.5)
        early = sent.is_set()
        (self.root / "record.json.go").write_text("")
        self.assertTrue(sent.wait(20))
        worker.join(40)
        result = done["result"]
        self.assertFalse(result.is_error, result.text)
        taken = [json.loads(line) for line in (self.root / "record.json.taken").read_text().splitlines()]
        self.assertEqual(taken[0], "做个任务")  # The first process took the turn's words in before it was stopped.
        self.assertEqual(len(taken), 2)
        self.assertTrue(taken[1].startswith("用户补充（") and taken[1].endswith("改成 B"), taken[1])
        self.assertIn(("steer_read", {"event_id": "ev-1"}), events)
        self.assertFalse(early)  # agy had said its conversation, the words were not in it yet: it waited.

    def test_only_the_root_user_input_makes_a_supplement_ready(self):
        from covey.backends.agy.control import AgyControl
        from covey.backends.agy.events import StreamRows
        control = AgyControl(lambda *a: None)
        rows = StreamRows(mock.Mock(), AntigravityEventAdapter(lambda *a: None), None, control)
        rows.on_line(json.dumps({"event": "init", "conversation_id": SID, "init": {}}))
        with self.assertRaises(SteerNotReady):
            control.steer("改成 B", "ev-1")
        other = "11111111-2222-4333-8444-555555555555"  # A subagent's conversation taking its words in.
        rows.on_line(json.dumps({"event": "step_update", "step_update": {
            "conversation_id": other, "step_index": 0, "state": "DONE", "step_type": "user_input"}}))
        with self.assertRaises(SteerNotReady):
            control.steer("改成 B", "ev-1")
        rows.on_line(json.dumps({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": 0, "state": "DONE", "step_type": "user_input"}}))
        control.steer("改成 B", "ev-1")
        self.assertEqual(control.pending, [("改成 B", "ev-1")])

    def test_a_tool_that_failed_or_was_stopped_ends_its_step(self):
        """agy 1.5.20 ends a failed tool ERROR and a stopped one CANCELED: the step ends failed, not 运行中 (T1051)."""
        for scenario in ("tool-error", "tool-cancelled"):
            with self.subTest(scenario=scenario):
                result, events, *_rest = self.run_agy(scenario)
                self.assertFalse(result.is_error, result.text)
                tools = [(d["id"], d["status"]) for k, d in events if k == "tool"]
                self.assertEqual(tools, [("step-2", "running"), ("step-2", "failed")])
                self.assertNotIn("PRIVATE_ERROR", json.dumps(events, ensure_ascii=False))

    def test_a_step_that_ended_failed_holds_no_supplement(self):
        """A supplement waits for the running step (AgyControl.steer); one that ended ERROR is not running any more."""
        from covey.backends.agy.bridge import AgyControl
        control = AgyControl(lambda *a: None)
        adapter = AntigravityEventAdapter(lambda *a: None)
        adapter.control = control
        row = {"conversation_id": SID, "step_index": 4, "step_type": "tool", "tool_name": "read_file",
               "tool_info": {"name": "read_file", "parameters": {"Path": "/x/AGENTS.md"}}}
        adapter.accept({"event": "step_update", "step_update": {**row, "state": "ACTIVE"}}, 1.0)
        self.assertEqual(list(control.steps), ["step-4"])
        adapter.accept({"event": "step_update", "step_update": {
            **row, "state": "ERROR", "tool_info": {**row["tool_info"], "error": {"message": "file does not exist"}}}}, 2.0)
        self.assertEqual(control.steps, {})
        self.assertEqual(adapter.steps.running(), [])

    def run_watched(self, scenario):
        """``scenario`` with StallWatch at 2 s, looking every 0.1 s: (result, events, every process's record)."""
        from covey.backends.agy import control as agy_control, runtime as agy_runtime
        os.environ["FAKE_AGY_SCENARIO"] = scenario
        events = []
        with mock.patch.object(agy_runtime, "stall_seconds", return_value=2.0), \
                mock.patch.object(agy_control, "STALL_LOOK", 0.1):
            result = self.backend.run(RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
                event=lambda kind, data, control: events.append((kind, data)), verified_reply=lambda reply: None),
                inputs=RunInputs(threading.Event(), run_id=RUN)))
        runs = [json.loads(line) for line in (self.root / "record.json.all").read_text().splitlines()]
        return result, events, runs

    def test_what_the_model_says_while_a_background_command_holds_the_stream_reaches_the_trace_at_once(self):
        """agy holds every later step's rows back behind a command it sent to the background (1.5.23, 1.5.24): the note
        the model wrote meanwhile is read from the conversation's transcript and published while the stream is still
        held, once, under its step's key; the answer, a response without tool calls, waits for the stream."""
        from covey.backends.agy import transcript as agy_transcript
        os.environ["FAKE_AGY_SCENARIO"] = "background"
        go = Path(os.environ["FAKE_AGY_RECORD"] + ".go")
        events = []

        def event(kind, data, control):
            events.append((kind, data))
            if kind == "progress_note" and data.get("id") == "step-3":
                go.touch()  # The fake agy prints the held rows only now.

        with mock.patch.object(agy_transcript, "QUIET", 0.3), mock.patch.object(agy_transcript, "LOOK", 0.05):
            result = self.backend.run(RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
                event=event, verified_reply=lambda reply: None), inputs=RunInputs(threading.Event(), run_id=RUN)))
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.text, "完成")
        notes = [(data["id"], data["text"]) for kind, data in events if kind == "progress_note"]
        self.assertEqual(notes, [("step-1", "先看一下目录"), ("step-3", "后台还在跑，先看日志")])
        order = [(kind, data["id"], data.get("status")) for kind, data in events if kind in ("progress_note", "tool")]
        self.assertLess(order.index(("progress_note", "step-3", None)), order.index(("tool", "step-2", "done")))
        self.assertIn(("tool", "step-4", "done"), order)
        snapshots = [data["text"] for kind, data in events if kind == "answer_snapshot"]
        self.assertNotIn("后台还在跑，先看日志\n", snapshots)  # The stream's own rows add nothing.
        self.assertFalse([t for t in threading.enumerate() if t.name == agy_transcript.NoteWatch.name])

    def test_a_command_waiting_for_keyboard_input_is_stopped_and_the_turn_ends(self):
        """agy runs a command in a pseudo-terminal nothing writes to (1.5.27, 2026-12-10: ``tail -n 30`` with no file sat
        in read(0) for hours and held the turn's answer back): InputWatch stops that process alone, the step ends, the
        turn ends with its answer, and 执行过程 says which command waited."""
        from covey.backends.agy import input_watch
        from covey.core import procfs
        if procfs.READ_SYSCALL.get(platform.machine().lower()) is None or not Path("/proc/self/syscall").exists():
            self.skipTest("/proc/<pid>/syscall is Linux on x86_64 or arm64")
        started = time.monotonic()
        with mock.patch.object(input_watch, "WAIT", 0.5), mock.patch.object(input_watch, "LOOK", 0.1):
            result, events, _replies, _sessions, _record = self.run_agy("tty-read")
        self.assertLess(time.monotonic() - started, 20)  # The fake command would wait 30 s.
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.text, "完成")
        child = int(Path(os.environ["FAKE_AGY_RECORD"] + ".child").read_text())
        notes = [data["text"] for kind, data in events if kind == "progress_note" and data["id"] == f"agy-input-{child}"]
        self.assertEqual(notes, ["命令里的 `tail -n 30` 在等键盘输入，Antigravity 的命令没人能输入，等了 1 分钟，"
                                 "已停下它，命令接着往下跑"])
        self.assertFalse([t for t in threading.enumerate() if t.name == input_watch.InputWatch.name])

    def test_a_process_reading_a_pipe_is_not_taken_for_one_waiting_on_its_terminal(self):
        """A command fed by a pipe (``sort`` behind a slow producer) waits in read too, but for its input: never stopped."""
        from covey.core import procfs
        number = procfs.READ_SYSCALL.get(platform.machine().lower())
        if number is None or not Path("/proc/self/syscall").exists():
            self.skipTest("/proc/<pid>/syscall is Linux on x86_64 or arm64")
        child = subprocess.Popen(["tail", "-n", "30"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL)
        self.addCleanup(child.stdin.close)
        self.addCleanup(child.wait)
        self.addCleanup(child.kill)
        syscall = Path("/proc") / str(child.pid) / "syscall"
        waited = time.monotonic() + 10
        while syscall.read_text().split()[0] != str(number) and time.monotonic() < waited:
            time.sleep(0.05)
        self.assertEqual(syscall.read_text().split()[0], str(number))  # It sits in a read...
        self.assertIsNone(procfs.terminal_read(child.pid, number))  # ...of a pipe, not a terminal.

    def test_a_hung_model_request_goes_on_in_the_same_conversation(self):
        """agy printed nothing with no step under way (its model's stream left open, T1051): StallWatch stops it and the
        conversation goes on, the model told why and to write its last reply again."""
        started = time.monotonic()
        result, events, runs = self.run_watched("hang")
        self.assertLess(time.monotonic() - started, 20)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id), ("完成", SID))
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1]["argv"][runs[1]["argv"].index("--conversation") + 1], SID)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertTrue(message.startswith("（刚才那次模型请求 2 秒没有任何回应"), message)
        self.assertNotIn("子 Agent", message)
        self.assertIn("把它完整地再写一遍", message)
        notes = [d["text"] for k, d in events if k == "progress_note" and d.get("id") == "agy-stall-1"]
        self.assertEqual(notes, ["模型请求 2 秒没有回应，已停下这次请求，在同一个会话里接着做（第 1 次）"])
        steps = {}
        for kind, data in events:
            if kind == "tool":
                steps[data["id"]] = data["status"]
        self.assertEqual(steps, {"step-2": "done", "step-1-2": "done"})  # Its command was not cut off.

    def test_a_request_that_hangs_every_time_fails_the_turn_as_a_server_fault(self):
        result, _events, runs = self.run_watched("hang-always")
        self.assertEqual(len(runs), 3)  # MAX_STALLS times it goes on, the next one ends the turn.
        self.assertEqual((result.is_error, result.outcome.error_code), (True, "server_fault"))
        self.assertIn("连续 3 次 2 秒没有回应", result.backend_said)

    def test_a_long_command_is_not_a_hung_request(self):
        """Quiet while a tool step is under way (a long command, a background one) is never stopped."""
        result, _events, runs = self.run_watched("hang-tool")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(len(runs), 1)

    def test_a_timer_and_steps_of_a_subagent_keep_the_watch_off(self):
        from types import SimpleNamespace
        from covey.backends.agy.bridge import StallWatch, StreamRows
        rows = StreamRows(None, None, None)
        watch = StallWatch(SimpleNamespace(), rows, 60)
        now = time.monotonic()
        rows.last = now - 61
        self.assertTrue(watch.hung(now))
        sub = {"conversation_id": "99999999-2222-4333-8444-555555555555", "step_index": 2, "step_type": "tool",
               "tool_name": "run_command"}
        rows.track({**sub, "state": "ACTIVE"})
        self.assertFalse(watch.hung(now))  # A subagent's command runs.
        rows.track({**sub, "state": "CANCELED"})
        self.assertTrue(watch.hung(now))
        rows.track({"conversation_id": SID, "step_index": 5, "step_type": "tool", "tool_name": "schedule", "state": "DONE",
                    "tool_info": {"name": "schedule", "parameters": {"DurationSeconds": 300, "Prompt": "看结果"}}})
        self.assertFalse(watch.hung(now))  # It waits for its timer.
        self.assertTrue(watch.hung(now + 400))
        rows.result = {"status": "SUCCESS", "response": "完成"}
        self.assertFalse(watch.hung(now + 400))  # Its turn is over: only slow to exit.

    def test_quiet_counts_from_the_process_start_and_names_a_subagent_cut_off(self):
        from covey.backends.agy.bridge import StreamRows, stall_words, user_line
        rows = StreamRows(None, None, None)
        rows.last = 0.0  # A long compaction before the process.
        rows.observe(FakeProcess())
        self.assertGreater(rows.last, time.monotonic() - 5)
        rows.sid, rows.kinds = SID, {0: "user_input", 1: "agent_response"}
        rows.track({"conversation_id": SID, "step_index": 3, "step_type": "subagent", "state": "DONE"})
        self.assertTrue(rows.subagents_out)  # Sent off in the background: not back yet.
        argv, stdin = stall_words(rows, ["agy"], "x", 600, "用户补充：改成 B")
        self.assertEqual(argv, ["agy", "--conversation", SID])
        message = json.loads(stdin)["message"]["content"]
        self.assertIn("10 分钟没有任何回应", message)
        self.assertIn("子 Agent 也一起停了", message)
        self.assertTrue(message.endswith("用户补充：改成 B"), message)
        rows.track({"conversation_id": SID, "step_index": 4, "step_type": "system_message", "state": "DONE"})
        self.assertFalse(rows.subagents_out)
        # agy had not taken the words in: the same words again.
        rows.kinds = {}
        self.assertEqual(stall_words(rows, ["agy"], user_line("x"), 600), (["agy", "--conversation", SID], user_line("x")))

    def test_a_state_not_seen_before_keeps_its_step_under_way(self):
        from covey.backends.agy.bridge import AgyControl, StreamRows
        control = AgyControl(lambda *a: None)
        adapter = AntigravityEventAdapter(lambda *a: None)
        adapter.control = control
        rows = StreamRows(None, None, None)
        rows.sid = SID
        row = {"conversation_id": SID, "step_index": 2, "step_type": "tool", "tool_name": "run_command",
               "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pytest -q"}}}
        for state in ("ACTIVE", "SOMETHING_NEW"):
            adapter.accept({"event": "step_update", "step_update": {**row, "state": state}}, 1.0)
            rows.track({**row, "state": state})
        self.assertEqual(control.steps, {"step-2": "pytest -q"})
        self.assertEqual(rows.under_way, {(SID, 2)})
        self.assertEqual(adapter.steps.running(), ["step-2"])

    def test_stall_minutes_switch(self):
        from covey.backends.agy.bridge import stall_seconds
        for raw in (None, "0", "3", "x"):
            with self.subTest(raw=raw):
                with mock.patch.dict(os.environ, {} if raw is None else {"COVEY_AGY_STALL_MINUTES": raw}):
                    if raw is None:
                        os.environ.pop("COVEY_AGY_STALL_MINUTES", None)
                    self.assertEqual(stall_seconds(), 600.0)

    def test_agy_stops_commands_on_this_machine_only(self):
        self.assertTrue(backend_capabilities(self.backend, self.ctx).command_stop)
        self.assertFalse(backend_capabilities(self.backend, dataclasses.replace(self.ctx, device="box")).command_stop)

    def test_the_switch_words_ask_for_the_whole_reply_too(self):
        from covey.backends.agy.bridge import SWITCH_RESUMED
        self.assertIn("最后的回复要写完整的结论", SWITCH_RESUMED)

    def test_a_supplement_before_agy_said_its_conversation_waits(self):
        from covey.backends.agy.bridge import AgyControl
        control = AgyControl(lambda *a: None)
        with self.assertRaises(SteerNotReady):
            control.steer("x", "ev")
        with self.assertRaises(SteerRefused):
            control.steer("  ", "ev")

    def test_an_unknown_budget_never_starts_agy(self):
        with self.assertRaises(ValueError):
            self.backend.run(RunRequest(dataclasses.replace(self.ctx, effort="ultra"), "x"))
        self.assertFalse((self.root / "record.json").exists())

    def test_catalog_lists_agy_models_and_refuses_without_a_login(self):
        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        shared = self.root / ".gemini" / "antigravity-cli"
        (shared / "conversations").mkdir(parents=True)
        (shared / "conversations" / f"{SID}.db").write_text("a topic's, running")
        (shared / "antigravity-oauth-token").write_text("login")
        catalog = self.backend.refresh_model_catalog(self.ctx)
        # In a scratch HOME with the login and no conversation: through an LLM gateway even `agy models` goes on with
        # the conversations it finds as it starts (T1167), and it is gone after.
        seen = json.loads((self.root / "record.json.models").read_text())
        self.assertEqual(Path(seen["home"]).parent, self.root / "state" / "tmp")
        self.assertIsNone(seen["conversations"])
        self.assertFalse(Path(seen["home"]).exists())
        # The budgets its slugs name, from the lowest up; no default of its own (the card's is core/budgets.py's).
        self.assertEqual(catalog, {
            "gemini-4-neon": {"display_name": "Gemini 4 Neon",
                              "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]},
            "gemini-pro-orchestrator": {"display_name": "Orchestrator (Carbon)", "supported_reasoning_levels": []},
            "gemini-3.8-flash": {"display_name": "Gemini 3.8 Flash", "supported_reasoning_levels": [{"effort": "medium"}]}})
        os.environ["FAKE_AGY_SCENARIO"] = "logged-out"
        with self.assertRaisesRegex(ValueError, "还没有登录"):
            self.backend.refresh_model_catalog(self.ctx)
        self.assertEqual(models_from_listing("Fetching available models...\nModels\n"), {})

    def test_the_saved_catalog_keeps_budgets_agy_refuses_from_it(self):
        from covey.app.launch_models import refresh_catalog
        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        refresh_catalog(self.app.apps["agy"], self.ctx)
        # Why, in words the owner acts on: the model, the budget it lacks, the budgets it has, and what to do.
        with self.assertRaisesRegex(ValueError, r"Gemini 4 Neon（gemini-4-neon） 不支持推理档位 medium（它可选：low、high），"
                                                r"请换模型或档位后再发"):
            self.backend.run(RunRequest(dataclasses.replace(self.ctx, model="gemini-4-neon", effort="medium"), "x"))
        self.assertFalse((self.root / "record.json").exists())
        _result, *_rest, record = self.run_agy("ok", ctx=dataclasses.replace(
            self.ctx, model="gemini-pro-orchestrator", effort="high"))
        self.assertNotIn("--effort", record["argv"])  # agy refuses a budget for a model without any.
        _result, *_rest, record = self.run_agy("ok", ctx=dataclasses.replace(self.ctx, model="gemini-4-neon"))
        self.assertEqual(record["argv"][-4:], ["--model", "gemini-4-neon", "--effort", "high"])

    def test_tool_parameters_read_like_the_other_harnesses(self):
        self.assertEqual(tool_inputs({"CommandLine": "ls", "Cwd": "/x"}), {"command": "ls"})
        self.assertEqual(tool_inputs({"AbsolutePath": "/a.py", "StartLine": 3}), {"path": "/a.py"})
        adapter = AntigravityEventAdapter(lambda kind, data: None)
        adapter.accept({"event": "step_update", "step_update": {
            "step_index": 4, "state": "ACTIVE", "step_type": "tool", "tool_name": "read_url_content",
            "tool_info": {"parameters": {"Url": "https://example.invalid/doc?token=PRIVATE#part"}}}}, 1.0)
        self.assertEqual(adapter.tools["step-4"]["detail"], "https://example.invalid/doc")
        self.assertEqual(adapter.tools["step-4"]["name"], "webfetch")


    def test_each_root_request_says_the_context_the_next_one_starts_from(self):
        # What the butler's compaction threshold reads (app/butler/butler.py compact_butler): input, cache reads and output.
        _result, events, *_ = self.run_agy("ok")
        usage = [d for k, d in events if k == "token_usage"]
        self.assertEqual([d.get("context_tokens") for d in usage], [13187 + 0 + 91, 2249 + 11130 + 41])

    def test_no_context_window_is_reported_as_agy_names_none(self):
        # agy's stream (init, step and result rows), `agy models` and its conversation files carry no window (T910 W2-A).
        _result, events, *_ = self.run_agy("ok")
        usage = [d for k, d in events if k == "token_usage"]
        self.assertTrue(usage and all("context_window" not in d for d in usage))

    def compact(self, how="", ctx=None):
        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        os.environ["FAKE_AGY_COMPACT"] = how
        processes = []
        done = self.backend.compact_session(RunRequest(ctx or self.ctx, "", session_id=SID, callbacks=RunCallbacks(
            process=processes.append), inputs=RunInputs(threading.Event(), run_id=RUN)))
        path = self.root / "record.json"
        record = json.loads(path.read_text()) if path.exists() else {}
        return done, record, processes

    def test_the_idle_compaction_is_agys_own_compact_with_slash_commands_on(self):
        done, record, processes = self.compact()
        self.assertTrue(done)
        self.assertEqual(json.loads(record["stdin"]), {"event": "user", "message": {"content": "/compact"}})
        self.assertEqual(record["argv"], ["--output-format", "stream-json", "--input-format", "stream-json",
                                          "--dangerously-skip-permissions", "--conversation", SID,
                                          "--model", "gemini-3.8-pro-high", "--effort", "high"])
        self.assertTrue(processes)  # The runner records the process, so 停止 can stop it.

    def test_a_conversation_agy_did_not_compact_is_no_compaction(self):
        for how in ("short", "fail"):
            with self.subTest(how=how):
                self.assertFalse(self.compact(how)[0])

    def test_the_idle_compaction_runs_in_the_butlers_home_with_its_tools(self):
        config = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"]}}}
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "mcp_config": config})
        done, record, _ = self.compact(ctx=ctx)
        self.assertTrue(done)
        self.assertIn("bridge", record["mcp"]["mcpServers"])
        self.assertNotEqual(record["home"], str(self.root))

    def test_a_turn_asked_to_compact_first_compacts_then_runs(self):
        os.environ["FAKE_AGY_COMPACT"] = ""
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "compact_first": True})
        result, events, replies, _sessions, _record = self.run_agy("ok", session=SID, ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        steps = [d for k, d in events if k == "tool" and d.get("id") == "compact-before-turn"]
        self.assertEqual([d["status"] for d in steps], ["running", "done"])
        self.assertIn("压缩前上下文 7.30 万 token", steps[-1]["detail"])
        usage = [d for k, d in events if k == "token_usage"]
        self.assertEqual(usage[-1]["input_tokens"], 3125 + 69866 + 13187 + 0 + 2249 + 11130)
        self.assertEqual(usage[-1]["context_tokens"], 2249 + 11130 + 41)  # The compaction's is not the context after it.

    def test_a_failed_compaction_first_leaves_the_turn_as_it_was(self):
        os.environ["FAKE_AGY_COMPACT"] = "fail"
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "compact_first": True})
        result, events, *_ = self.run_agy("ok", session=SID, ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        step = [d for k, d in events if k == "tool" and d.get("id") == "compact-before-turn"][-1]
        self.assertEqual(step["status"], "failed")
        self.assertIn("本轮按原上下文继续", step["detail"])

    def test_it_compacts_here_and_not_on_a_device(self):
        self.assertTrue(backend_capabilities(self.backend, self.ctx).compaction)
        device = dataclasses.replace(self.ctx, device="box")
        self.assertFalse(backend_capabilities(self.backend, device).compaction)
        self.assertFalse(self.backend.compact_session(RunRequest(device, "", session_id=SID)))
        self.assertEqual(idle_compaction.idle_seconds(self.backend), 180.0)


class AgyStepWordsTests(unittest.TestCase):
    """T738 (2026-11-24): 执行过程 of an Antigravity turn read "set -euo pipefail for v in http_proxy…" step under step and a bare
    "schedule". agy's stream-json leaves a call's toolSummary out of its parameters (1.5.14: a run_command streams its CommandLine
    alone); the call as agy keeps it in this machine's conversation database has it."""

    CONVERSATION = "0d6c1f9e-1b2a-4c3d-8e9f-0a1b2c3d4e5f"
    COMMAND = "set -euo pipefail\nfor v in http_proxy https_proxy; do unset \"$v\"; done\n.venv/bin/python tools/check.py --pool a"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / CONVERSATIONS).mkdir(parents=True)

    def database(self, rows):
        """A conversation database in agy's shape: ``steps`` rows whose payload is protobuf bytes around the call's JSON."""
        import sqlite3
        db = sqlite3.connect(self.home / CONVERSATIONS / f"{self.CONVERSATION}.db")
        db.execute("CREATE TABLE steps (idx integer PRIMARY KEY, step_type integer, step_payload blob)")
        for index, call in rows:
            payload = b"\n\x18call_6767\x12\x0brun_command\x1a\xac\x04" + json.dumps(call, ensure_ascii=False).encode() + b":\xbf\x02\x12"
            db.execute("INSERT INTO steps VALUES (?, 132, ?)", (index, payload))
        db.commit()
        db.close()

    def run_rows(self, rows, home=True):
        events = []
        adapter = AntigravityEventAdapter(lambda kind, data: events.append((kind, data)))
        adapter.home, adapter.conversation = (str(self.home) if home else None), self.CONVERSATION
        for row in rows:
            adapter.accept({"event": "step_update", "step_update": row}, 1.0)
        return adapter.tools

    def tool(self, index, name, parameters, state="ACTIVE"):
        return {"step_index": index, "state": state, "step_type": "tool", "tool_name": name,
                "tool_info": {"name": name, "parameters": parameters}}

    def test_a_command_leads_with_its_calls_summary(self):
        self.database([(5, {"CommandLine": "ls", "toolSummary": "别的调用"}),
                       (6, {"CommandLine": self.COMMAND, "WaitMsBeforeAsync": 5000, "toolSummary": "看 a 池的在线状态"})])
        steps = self.run_rows([self.tool(6, "run_command", {"CommandLine": self.COMMAND}),
                               self.tool(6, "run_command", {"CommandLine": self.COMMAND}, "DONE")])
        self.assertEqual(steps["step-6"]["detail"], "看 a 池的在线状态 · " + self.COMMAND)
        self.assertEqual((steps["step-6"]["name"], steps["step-6"]["status"]), ("bash", "done"))

    def test_without_its_summary_it_reads_as_what_it_runs(self):
        from covey.core.text import safe_text, shown_command
        self.database([(6, {"CommandLine": "other", "toolSummary": "不是这一条"})])
        for home in (True, False):  # Not found, or a device's turn (no HOME of this machine).
            with self.subTest(home=home):
                detail = self.run_rows([self.tool(6, "run_command", {"CommandLine": self.COMMAND})], home)["step-6"]["detail"]
                self.assertEqual(detail, self.COMMAND)
                self.assertEqual(shown_command(safe_text(detail, None)), ".venv/bin/python tools/check.py --pool a")

    def test_a_summary_written_down_after_the_start_is_found_at_the_end(self):
        steps = self.run_rows([self.tool(6, "run_command", {"CommandLine": "make test"})])
        self.assertEqual(steps["step-6"]["detail"], "make test")
        self.database([(6, {"CommandLine": "make test", "toolSummary": "跑单测"})])
        adapter = AntigravityEventAdapter(lambda kind, data: None)
        adapter.home, adapter.conversation = str(self.home), self.CONVERSATION
        adapter.accept({"event": "step_update", "step_update": self.tool(6, "run_command", {"CommandLine": "make test"})}, 1.0)
        adapter.accept({"event": "step_update", "step_update": self.tool(6, "run_command", {"CommandLine": "make test"}, "DONE")}, 2.0)
        self.assertEqual(adapter.tools["step-6"]["detail"], "跑单测 · make test")

    def test_a_call_with_nothing_streamed_reads_its_own_row_only(self):
        self.database([(8, {"toolSummary": "上一步的话"}), (9, {"toolSummary": "列出工作区"})])
        steps = self.run_rows([self.tool(9, "mcp_bridge_workspaces_list", {}), self.tool(10, "mcp_bridge_workspaces_list", {})])
        self.assertEqual((steps["step-9"]["detail"], steps["step-10"]["detail"]), ("列出工作区", ""))

    def test_a_database_it_cannot_read_gives_nothing(self):
        (self.home / CONVERSATIONS / f"{self.CONVERSATION}.db").write_bytes(b"not sqlite")
        self.assertIsNone(tool_summary(str(self.home), self.CONVERSATION, 6, {"CommandLine": "ls"}))
        self.assertIsNone(tool_summary(str(self.home), "not-a-uuid", 6, {"CommandLine": "ls"}))
        self.assertIsNone(tool_summary(None, self.CONVERSATION, 6, {"CommandLine": "ls"}))

    def test_a_schedule_says_what_it_comes_back_to_do_and_when(self):
        steps = self.run_rows([self.tool(2, "schedule", {"DurationSeconds": 180, "Prompt": "查看第 2 批的严检结果"}),
                               self.tool(3, "schedule", {"DurationSeconds": 5, "Prompt": "检查探针"}),
                               self.tool(4, "schedule", {"DurationSeconds": 7200})])
        self.assertEqual([(steps[k]["name"], steps[k]["detail"]) for k in ("step-2", "step-3", "step-4")],
                         [("定时等待", "查看第 2 批的严检结果（3 分钟后）"), ("定时等待", "检查探针（5 秒后）"), ("定时等待", "2 小时后回来接着做")])

    def test_newer_tool_names_read_as_the_others(self):
        steps = self.run_rows([self.tool(1, "edit_file", {"Path": "/x/a.py"}), self.tool(2, "write_file", {"Path": "/x/b.md"}),
                               self.tool(3, "update_steps", {"steps": []})])
        self.assertEqual([steps[k]["name"] for k in ("step-1", "step-2", "step-3")], ["edit", "write", "更新计划"])
        self.assertEqual(steps["step-1"]["detail"], "/x/a.py")


class AgyTurnHookTests(unittest.TestCase):
    """T674: an extension's ``agy_turn`` hook gives a turn its environment and, after a process that failed on a spent
    quota, a limit or a sign-in, another one in which the same conversation goes on (several Google accounts, each a
    HOME of its own, are the extension's). Without the hook, or when it has none, a turn runs and fails as before."""

    def setUp(self):
        AntigravityTests.setUp(self)
        self.failures = []
        # Each process's record, kept past run_agy (which removes record.json's): ``runs`` reads and removes them.
        self.record = self.root / "hook-record.json"
        os.environ["FAKE_AGY_RECORD"] = str(self.record)

    run_agy = AntigravityTests.run_agy

    def runs(self):
        path = self.record.with_name(self.record.name + ".all")
        found = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        if path.exists():
            path.unlink()
        return found

    def hook(self, *spent, note="主号的 Gemini 额度用完了，换副号接着做", raises=False, cancel=None):
        """A hook whose turn starts with ``FAKE_AGY_SPENT=spent[0]`` (the fake agy's failure, '' none) and HOME
        <root>/acct-0, each switch going on with the next one; None once they are used up."""
        import contextlib
        from types import SimpleNamespace

        def env_of(env, index):
            home = self.root / f"acct-{index}"
            home.mkdir(exist_ok=True)
            return {**env, "HOME": str(home), "FAKE_AGY_SPENT": spent[index]}

        @contextlib.contextmanager
        def turn(ctx, env, *, run_id=""):
            self.assertEqual(run_id, RUN)
            left = list(range(1, len(spent)))

            def switch(failure):
                self.failures.append(failure)
                if raises:
                    raise RuntimeError("the hook broke")
                if cancel is not None:
                    cancel.set()
                return (env_of(env, left.pop(0)), note) if left else None
            yield env_of(env, 0), switch
        return SimpleNamespace(turn=turn)

    def hooked(self, hook, scenario="ok", **kwargs):
        from covey.core import extensions
        with mock.patch.object(extensions, "hook", return_value=hook) as asked:
            found = self.run_agy(scenario, **kwargs)
        asked.assert_called_with("agy_turn")
        return found

    def test_a_spent_quota_goes_on_in_the_hooks_next_environment_in_the_same_conversation(self):
        from covey.backends.agy.bridge import SWITCH_RESUMED
        result, events, replies, sessions, _record = self.hooked(self.hook("after-steps", ""))
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id, sessions), ("完成", SID, [SID]))
        self.assertEqual(replies[-1].fingerprint, result.outcome.reply_fingerprint)
        first, second = self.runs()
        self.assertEqual((first["spent"], first["home"]), ("after-steps", str(self.root / "acct-0")))
        self.assertEqual((second["spent"], second["home"]), ("", str(self.root / "acct-1")))
        self.assertNotIn("--conversation", first["argv"])
        self.assertEqual(second["argv"][second["argv"].index("--conversation") + 1], SID)
        self.assertEqual(json.loads(second["stdin"])["message"]["content"], SWITCH_RESUMED)
        failure, = self.failures
        self.assertEqual((failure["code"], failure["conversation"], failure["model"]),
                         ("quota_exhausted", SID, "gemini-3.8-pro-high"))
        self.assertIn("exhausted your quota", failure["error"])
        notes = [data for kind, data in events if kind == "progress_note" and data["id"].startswith("agy-switch-")]
        self.assertEqual([note["text"] for note in notes], ["主号的 Gemini 额度用完了，换副号接着做"])
        steps = {}
        for kind, data in events:
            if kind == "tool":
                steps[data["id"]] = data["status"]
        self.assertEqual(steps, {"step-2": "done", "step-1-2": "done"})  # The next process's steps have keys of their own.
        self.assertEqual([kind for kind, _data in events].count("backend_failure"), 0)
        self.assertEqual([kind for kind, _data in events].count("trace_finished"), 1)

    def test_words_agy_never_took_in_go_again_and_taken_ones_are_gone_on_from(self):
        from covey.backends.agy.bridge import SWITCH_RESUMED
        cases = (("before-init", None, False, "做个任务"), ("before-init", SID, True, "做个任务"),
                 ("after-input", None, True, SWITCH_RESUMED), ("logged-out", None, False, "做个任务"))
        for spent, session, resumes, words in cases:
            with self.subTest(spent=spent, session=session):
                self.failures.clear()
                result, _events, _replies, sessions, _record = self.hooked(self.hook(spent, ""), session=session)
                self.assertFalse(result.is_error, result.text)
                self.assertEqual(sessions, [SID])  # Said once, by the process that began it.
                first, second = self.runs()
                self.assertEqual("--conversation" in second["argv"], resumes)
                self.assertEqual(json.loads(second["stdin"])["message"]["content"], words)
                if spent == "before-init":
                    self.assertEqual((second["argv"], second["stdin"]), (first["argv"], first["stdin"]))
                self.assertEqual(self.failures[0]["code"],
                                 {"before-init": "rate_limited", "after-input": "quota_exhausted",
                                  "logged-out": "authentication_error"}[spent])

    def test_without_the_hook_or_another_environment_the_turn_fails_as_before(self):
        from covey.core import extensions
        with mock.patch.object(extensions, "hook", return_value=None):
            result, *_rest = self.run_agy("ok")
        self.assertFalse(result.is_error)
        self.assertEqual(Path(self.runs()[0]["home"]), self.root)  # The environment as it is.
        for raises in (False, True):
            with self.subTest(raises=raises), self.assertLogs("covey.backends.agy.runtime", "WARNING") as logs:
                result, events, replies, _sessions, _record = self.hooked(self.hook("after-steps", raises=raises))
                if not raises:
                    logging.getLogger("covey.backends.agy.runtime").warning("none")  # assertLogs wants one.
                self.assertEqual(any("agy_turn switch failed" in line for line in logs.output), raises)
                self.assertTrue(result.is_error)
                self.assertEqual(result.outcome.error_code, "quota_exhausted")
                self.assertEqual((len(self.runs()), replies), (1, []))
                self.assertFalse([data for kind, data in events if kind == "progress_note"
                                  and data["id"].startswith("agy-switch-")])
                self.assertEqual([kind for kind, _data in events].count("backend_failure"), 1)

    def test_a_turn_goes_on_elsewhere_at_most_max_switches_times(self):
        from covey.backends.agy.bridge import MAX_SWITCHES
        result, *_rest = self.hooked(self.hook(*["after-steps"] * (MAX_SWITCHES + 2)))
        self.assertEqual(result.outcome.error_code, "quota_exhausted")
        self.assertEqual((len(self.runs()), len(self.failures)), (MAX_SWITCHES + 1, MAX_SWITCHES))

    def test_other_failures_a_stop_and_a_device_never_ask_the_hook(self):
        from covey.backends.agy import bridge
        result, *_rest = self.hooked(self.hook("", ""), scenario="error")
        self.assertEqual((result.outcome.error_code, len(self.runs()), self.failures), ("root_failed", 1, []))
        cancel = threading.Event()
        result, *_rest = self.hooked(self.hook("after-steps", "", cancel=cancel), cancel=cancel)
        self.assertTrue(result.is_error)
        self.assertEqual((len(self.runs()), len(self.failures)), (1, 1))  # Stopped while the hook looked: no next one.
        hook = mock.Mock()
        with mock.patch.object(bridge, "device_of", return_value="box"), \
                mock.patch.object(bridge.extensions, "hook", return_value=hook):
            with bridge.extension_turn(self.ctx, {"HOME": "/x"}) as found:
                self.assertEqual(found, ({"HOME": "/x"}, None))
        hook.turn.assert_not_called()

    def test_the_butlers_home_is_made_again_over_the_next_environments_home(self):
        from covey.core.butler import mcp_config
        for index in (0, 1):
            cli = self.root / f"acct-{index}" / ".gemini" / "antigravity-cli"
            cli.mkdir(parents=True)
            (cli.parent / "config").mkdir()
        config = mcp_config(Path(__file__).resolve().parents[1], self.root / "state", "om_1-1", sys.executable)
        ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, "mcp_config": config})
        result, *_rest = self.hooked(self.hook("after-steps", ""), ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        first, second = self.runs()
        for index, run in enumerate((first, second)):
            self.assertEqual(Path(run["home"]).parent, self.root / "state" / "tmp")
            self.assertFalse(Path(run["home"]).exists())  # Each removed: the first when the turn moved on.
            self.assertEqual(run["cli"], str((self.root / f"acct-{index}" / ".gemini" / "antigravity-cli").resolve()))
            self.assertIn("bridge", run["mcp"]["mcpServers"])
        self.assertNotEqual(first["home"], second["home"])


class AgyNoteWatchTests(unittest.TestCase):
    """NoteWatch (backends/agy/transcript.py): the notes agy holds back behind a background command, read from the
    conversation's transcript, each once and in order, the stream's own rows adding nothing after them."""

    def setUp(self):
        from covey.backends.agy import transcript as agy_transcript
        from covey.backends.agy.bridge import StreamRows
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.events = []
        self.adapter = AntigravityEventAdapter(lambda kind, data: self.events.append((kind, data)))
        self.adapter.home = temp.name
        self.rows = StreamRows(None, self.adapter, None)
        self.rows.sid = SID
        self.path = Path(temp.name) / agy_transcript.TRANSCRIPT / SID / agy_transcript.LOG
        self.path.parent.mkdir(parents=True)
        self.watch = agy_transcript.NoteWatch(self.adapter, self.rows)

    @staticmethod
    def note(index, text, calls=True, status="DONE"):
        return {"step_index": index, "type": "PLANNER_RESPONSE", "status": status, "content": text,
                **({"tool_calls": [{"name": "run_command", "args": {"CommandLine": '"ls"'}}]} if calls else {})}

    def write(self, *rows, tail=""):
        with open(self.path, "a") as file:
            file.write("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows) + tail)

    def stream(self, index, kind, state="DONE", **fields):
        self.adapter.accept({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": index, "step_type": kind, "state": state, **fields}}, 1.0)

    def bash(self, index, state):
        self.stream(index, "tool", state, tool_name="run_command",
                    tool_info={"name": "run_command", "parameters": {"CommandLine": "sleep 600"}})

    def published(self):
        return [(data["id"], data["text"]) for kind, data in self.events if kind == "progress_note"]

    def test_only_notes_after_what_the_stream_printed_go_out_and_the_streams_rows_add_nothing(self):
        self.stream(1, "agent_response", text_delta="先跑测试")
        self.bash(2, "ACTIVE")  # Sent to the background: the stream prints nothing more until it ends.
        self.assertEqual(self.published(), [("step-1", "先跑测试")])
        self.write(self.note(1, "先跑测试"), {"step_index": 2, "type": "GENERIC", "status": "RUNNING", "content": "x"},
                   self.note(3, "测试还在跑，先看日志"), {"step_index": 4, "type": "GENERIC", "status": "DONE"},
                   self.note(5, "完成", calls=False), self.note(6, "还在写", status="RUNNING"), self.note(7, "  "),
                   tail='{"step_index": 8, "type": "PLANNER_RESPONSE"')
        self.watch.look()
        self.watch.look()  # Nothing new: nothing again.
        self.assertEqual(self.published()[1:], [("step-3", "测试还在跑，先看日志")])
        self.write(tail=', "status": "DONE", "content": "再看一眼", "tool_calls": [{"name": "view_file"}]}\n')
        self.watch.look()  # The line was being written: read once whole.
        self.assertEqual(self.published()[1:], [("step-3", "测试还在跑，先看日志"), ("step-8", "再看一眼")])
        before = len(self.events)
        self.bash(2, "DONE")
        self.stream(3, "agent_response", text_delta="测试还在跑，先看日志\n")
        self.bash(4, "ACTIVE")
        self.assertEqual(self.published()[1:], [("step-3", "测试还在跑，先看日志"), ("step-8", "再看一眼")])
        self.assertNotIn("测试还在跑，先看日志\n", [data.get("text") for kind, data in self.events[before:]])

    def test_a_note_held_from_the_stream_goes_first_and_the_next_process_starts_its_own(self):
        self.stream(1, "agent_response", text_delta="先说一句")  # No tool after it yet: held as the answer so far.
        self.write(self.note(1, "先说一句"), self.note(3, "后来的"))
        self.watch.look()
        self.assertEqual(self.published(), [("step-1", "先说一句"), ("step-3", "后来的")])
        self.adapter.stopped(2.0)  # A supplement: the next process goes on in the same conversation.
        self.write(self.note(5, "新进程里的"))
        self.watch.look()
        self.assertEqual(len(self.published()), 2)  # The next process printed nothing yet.
        self.stream(4, "user_input")
        self.write(self.note(5, "新进程里的"))
        self.watch.look()
        self.assertEqual(self.published()[2:], [("step-1-5", "新进程里的")])

    def test_the_first_look_reads_the_end_and_a_line_longer_than_a_read_is_skipped(self):
        from covey.backends.agy import transcript as agy_transcript
        self.write(*[self.note(index, "早就说过的话" * 20) for index in range(1, 40)])
        self.bash(40, "ACTIVE")
        with mock.patch.object(agy_transcript, "READ_BYTES", 400):
            self.write(self.note(41, "后台跑着"))
            self.watch.look()
            self.assertEqual(self.published(), [("step-41", "后台跑着")])
            self.write(self.note(42, "很长" * 300), self.note(43, "短的"))
            for _ in range(8):
                self.watch.look()
        self.assertEqual(self.published(), [("step-41", "后台跑着"), ("step-43", "短的")])

    def test_a_file_rewritten_shorter_is_read_again_without_saying_a_note_twice(self):
        self.bash(2, "ACTIVE")
        self.write(self.note(3, "第一句"), self.note(4, "第二句"))
        self.watch.look()
        self.path.write_text(json.dumps(self.note(3, "第一句"), ensure_ascii=False) + "\n")
        self.watch.look()  # Shorter: read again from its start, the note it said already not again.
        self.write(self.note(5, "第三句"))
        self.watch.look()
        self.assertEqual(self.published(), [("step-3", "第一句"), ("step-4", "第二句"), ("step-5", "第三句")])

    def test_it_reads_only_while_the_stream_is_quiet_with_a_step_under_way_and_never_on_a_device(self):
        from covey.backends.agy import transcript as agy_transcript
        now = time.monotonic()
        self.rows.last = now - agy_transcript.QUIET - 1
        self.assertFalse(self.watch.held(now))  # Quiet, but nothing under way: a model request (StallWatch's).
        self.rows.track({"conversation_id": SID, "step_index": 2, "step_type": "tool", "state": "ACTIVE"})
        self.assertTrue(self.watch.held(now))
        self.rows.last = now
        self.assertFalse(self.watch.held(now))
        self.rows.last, self.rows.result = now - agy_transcript.QUIET - 1, {"status": "SUCCESS"}
        self.assertFalse(self.watch.held(now))
        self.adapter.home = None
        self.assertIsNone(self.watch.start().thread)
        self.watch.stop()


class FakeProcess:
    pid = 4242

    def __init__(self):
        self.code = None

    def poll(self):
        return self.code


class AgyControlStagingTests(unittest.TestCase):
    """AgyControl: a supplement waits for the running step, the stop is once, stop_command (T910 W2-A)."""

    def make(self):
        from covey.backends.agy import control as agy_control
        control = agy_control.AgyControl(lambda *a: None)
        control.started(FakeProcess())
        control.ready = True
        kills = []
        for patcher in (mock.patch.object(agy_control.os, "kill", lambda pid, sig: kills.append((pid, sig))),
                        mock.patch.object(agy_control, "descendants", lambda pid: []),
                        mock.patch.object(agy_control.AgyControl, "reap", staticmethod(lambda process, left: None))):
            patcher.start()
            self.addCleanup(patcher.stop)
        return control, kills

    def test_no_step_running_stops_at_once(self):
        control, kills = self.make()
        control.steer("改成 B", "ev-1")
        self.assertEqual(len(kills), 1)
        message, ids = control.take()
        self.assertEqual(ids, ["ev-1"])
        self.assertIn("停下来的命令没有跑完", message)

    def test_a_running_step_holds_the_stop_until_the_last_one_is_done(self):
        control, kills = self.make()
        control.step_started("a", "pytest -q")
        control.step_started("b", "")
        control.steer("改成 B", "ev-1")
        control.steer("再加 C", "ev-2")
        control.step_done("a")
        self.assertEqual(kills, [])
        control.step_done("b")
        self.assertEqual(len(kills), 1)
        control.step_done("c")  # Nothing runs and it is stopping: never a second one.
        control.steer("D", "ev-3")
        self.assertEqual(len(kills), 1)
        message, ids = control.take()
        self.assertEqual(ids, ["ev-1", "ev-2", "ev-3"])
        self.assertTrue(message.startswith("用户补充（上一步做完后停下来读这条补充"), message)
        self.assertNotIn("停下来的命令没有跑完", message)
        self.assertIn("最后的回复要写完整的结论", message)

    def test_a_step_done_without_a_supplement_stops_nothing(self):
        control, kills = self.make()
        control.step_started("a", "ls")
        control.step_done("a")
        self.assertEqual(kills, [])

    def test_a_supplement_and_the_end_of_the_step_together_stop_once_and_lose_none(self):
        for _ in range(60):
            control, kills = self.make()
            control.step_started("a", "pytest -q")
            gate = threading.Barrier(2)

            def steer():
                gate.wait()
                control.steer("改成 B", "ev-1")

            def finish():
                gate.wait()
                control.step_done("a")
            threads = [threading.Thread(target=steer), threading.Thread(target=finish)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(len(kills), 1, kills)
            message, ids = control.take()
            self.assertEqual((ids, message.count("改成 B")), (["ev-1"], 1))

    def test_stop_command_stops_the_step_with_the_note_ahead_of_the_supplement(self):
        control, kills = self.make()
        control.step_started("a", "pytest -q")
        control.steer("改成 B", "ev-1")
        self.assertEqual(control.stop_command("（Bridge 停了命令）"), {"stopped": ["pytest -q"]})
        self.assertEqual(len(kills), 1)
        message, _ids = control.take()
        self.assertIn("停下来的命令没有跑完", message)
        self.assertLess(message.index("Bridge 停了命令"), message.index("改成 B"))
        self.assertEqual(control.stop_command("x")["reason"], "模型现在没有在等命令")

    def test_stop_command_with_only_stops_only_a_waiting_step(self):
        from covey.core.steer import waits_only
        control, kills = self.make()
        control.step_started("a", "python3 perm.py")
        control.steer("改成 B", "ev-1")
        self.assertIn("不只是", control.stop_command("n", only=waits_only)["reason"])
        self.assertEqual(kills, [])
        control.steps["a"] = "pytest -q"
        self.assertEqual(control.stop_command("n", only=waits_only), {"stopped": ["pytest -q"]})
        self.assertEqual(len(kills), 1)

    def test_stop_command_keeps_a_push_and_says_why_it_stopped_nothing(self):
        control, kills = self.make()
        self.assertEqual(control.stop_command("n"), {"reason": "模型现在没有在等命令"})
        control.step_started("a", "git push origin main")
        control.steer("改成 B", "ev-1")
        self.assertEqual(control.stop_command("n"), {"kept": "git push origin main"})
        control.step_started("b", "")  # A subagent: no command to stop.
        control.steps.pop("a")
        self.assertIn("子任务", control.stop_command("n")["reason"])
        self.assertEqual(kills, [])
        control.step_done("b")  # The held supplement goes on at the end of the step.
        self.assertEqual(len(kills), 1)

    def test_stop_command_refuses_while_stopping_closing_and_on_a_device(self):
        from covey.backends.agy.bridge import AgyControl
        control, kills = self.make()
        control.step_started("a", "pytest -q")
        control.steer("x", "ev")
        control.stop_command("n")
        self.assertIn("正在", control.stop_command("n")["reason"])
        closing, _ = self.make()
        closing.closing = True
        self.assertEqual(closing.stop_command("n"), {"reason": "任务正在收尾"})
        self.assertIn("设备", AgyControl(lambda *a: None, device=True).stop_command("n")["reason"])

    def test_a_step_that_ended_error_lets_a_held_supplement_go_on(self):
        control, kills = self.make()
        adapter = AntigravityEventAdapter(lambda *a: None)
        adapter.control = control
        row = {"conversation_id": SID, "step_index": 2, "step_type": "tool", "tool_name": "read_file",
               "tool_info": {"name": "read_file", "parameters": {"Path": "/x/AGENTS.md"}}}
        adapter.accept({"event": "step_update", "step_update": {**row, "state": "ACTIVE"}}, 1.0)
        control.steer("改成 B", "ev-1")
        self.assertEqual(kills, [])  # It waits for the step.
        adapter.accept({"event": "step_update", "step_update": {**row, "state": "ERROR"}}, 2.0)
        self.assertEqual(len(kills), 1)

    def test_a_watch_stops_only_the_process_it_watches(self):
        control, kills = self.make()
        old, new = control.process, FakeProcess()
        control.started(new)
        self.assertFalse(control.stall(old))  # A watch late after its process ended.
        self.assertEqual((kills, control.take_stall()), ([], False))
        self.assertTrue(control.stall(new))
        self.assertFalse(control.stall(new))  # Once.
        self.assertEqual(len(kills), 1)
        control.take()
        self.assertTrue(control.take_stall())
        self.assertFalse(control.take_stall())

    def test_the_adapter_tells_its_control_when_a_step_starts_and_ends(self):
        calls = []
        control = mock.Mock(step_started=lambda *a: calls.append(("start", *a)), step_done=lambda *a: calls.append(("done", *a)))
        adapter = AntigravityEventAdapter(lambda *a: None)
        adapter.control = control
        row = {"conversation_id": SID, "step_index": 2, "step_type": "tool", "tool_name": "run_command",
               "tool_info": {"name": "run_command", "parameters": {"CommandLine": "pytest -q"}}}
        adapter.accept({"event": "step_update", "step_update": {**row, "state": "ACTIVE"}}, 1.0)
        adapter.accept({"event": "step_update", "step_update": {**row, "state": "DONE"}}, 2.0)
        sub = {"conversation_id": SID, "step_index": 3, "step_type": "subagent", "tool_name": "invoke_subagent",
               "state": "ACTIVE"}
        adapter.accept({"event": "step_update", "step_update": sub}, 3.0)
        self.assertEqual(calls, [("start", "step-2", "pytest -q"), ("done", "step-2"), ("start", "step-3", "")])

    def test_checkpoint_steps_emit_context_compaction_and_preserve_context_tokens(self):
        from covey.core.trace import ToolTrace
        events = []
        adapter = AntigravityEventAdapter(lambda kind, data: events.append((kind, data)))
        # Pre-compaction agent_response sets context_tokens and holds a progress line.
        adapter.accept({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": 1, "step_type": "agent_response", "state": "DONE",
            "text_delta": "先看下文件。", "duration_seconds": 1.2,
            "usage": {"input_tokens": 20000, "cache_read_tokens": 40000, "output_tokens": 50},
        }}, 10.0)
        # Single DONE-only checkpoint row (as emitted by agy 1.5.24) plus a duplicate DONE row.
        ckpt = {"conversation_id": SID, "step_index": 2, "step_type": "checkpoint", "state": "DONE",
                "duration_seconds": 0.4, "usage": {"input_tokens": 58000, "cache_read_tokens": 4000, "output_tokens": 200}}
        adapter.accept({"event": "step_update", "step_update": ckpt}, 20.0)
        adapter.accept({"event": "step_update", "step_update": ckpt}, 20.5)
        # ACTIVE then ERROR checkpoint row reports failed compaction without adding usage.
        adapter.accept({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": 3, "step_type": "checkpoint", "state": "ACTIVE",
        }}, 30.0)
        adapter.accept({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": 3, "step_type": "checkpoint", "state": "ERROR",
        }}, 31.0)
        trace = ToolTrace()
        for kind, data in events:
            trace.accept(kind, data)
        self.assertEqual(trace.compactions(), 1)
        self.assertIn("Antigravity 自动压缩 · 压缩前上下文", trace.steps["step-2"]["detail"])
        self.assertEqual(trace.steps["step-3"]["status"], "failed")
        self.assertEqual(trace.steps["step-3"]["detail"], "Antigravity 自动压缩没有成功")
        self.assertIn(("progress_note", "先看下文件。"), [(k, d.get("text")) for k, d in events])
        usage_events = [d for k, d in events if k == "token_usage"]
        # Checkpoint usage adds to turn totals once (duplicate DONE ignored) without overwriting context_tokens.
        self.assertEqual(len(usage_events), 2)
        self.assertNotIn("context_tokens", usage_events[1])
        self.assertEqual(usage_events[1]["output_tokens"], 250)


class EagerNamesTests(unittest.TestCase):
    def test_a_tool_too_big_for_the_room_is_left_out_and_the_small_ones_after_it_still_load(self):
        from covey.backends.agy import home
        small = lambda name: {"name": name, "description": "x" * 10}
        big = {"name": "big_one", "description": "y" * 500}
        tools = [small("a"), big, small("b"), small("c")]
        room = home.tool_size(small("a")) * 3 + 5
        self.assertEqual(home.eager_names(tools, room), ["a", "b", "c"])
        # Skipped, it takes none of the room: the three small ones fill it exactly.
        self.assertEqual(home.eager_names(tools, home.tool_size(small("a")) * 3), ["a", "b", "c"])
        self.assertEqual(home.eager_names(tools, 0), [])


class ToolListTests(unittest.TestCase):
    """2026-12-12: the Bridge's server listed nothing before a lead's turn (it took longer than LIST_SECONDS, said
    nowhere), so all 23 of its tools were lazy; the model called one by its name, got "unknown tool" and went round
    through call_mcp_tool. A server that does not list its tools is said in the log, and has the ones it listed last
    with the same command and environment, a new job's key or not."""

    TOOLS = [{"name": "project_checklist", "description": "清单", "inputSchema": {"type": "object"}},
             {"name": "project_topic_start", "description": "开话题", "inputSchema": {"type": "object"}}]

    def server(self, job, release="/absolute/release-a"):
        from covey.core import env as cenv
        env = {"COVEY_PROJECT_LEAD": "p1"}
        cenv.put(env, "COVEY_BUTLER_JOB", job)
        return {"mcpServers": {"bridge": {"command": "python3", "args": ["-B", f"{release}/bin/covey_butler_mcp.py"],
                                          "env": env}}}

    def listing(self):
        answer = json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": self.TOOLS}})
        return subprocess.CompletedProcess([], 0, stdout=answer + "\n", stderr="")

    def test_a_server_that_does_not_list_its_tools_in_time_has_the_ones_it_listed_last(self):
        from covey.backends.agy import home
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / home.KEPT_DIR
            with mock.patch.object(home.subprocess, "run", return_value=self.listing()):
                servers, listed = home.agy_servers(self.server("main-1"), {}, role_scope="lead", cache=cache)
            self.assertEqual(listed["bridge"], ["project_checklist", "project_topic_start"])
            self.assertEqual(len(list(cache.glob("*.json"))), 1)
            slow = subprocess.TimeoutExpired(["python3"], home.LIST_SECONDS)
            with mock.patch.object(home.subprocess, "run", side_effect=slow), \
                    self.assertLogs("covey.backends.agy.home", level="WARNING") as logs:
                again, listed = home.agy_servers(self.server("main-2"), {}, role_scope="lead", cache=cache)
            said = "\n".join(logs.output)
            self.assertIn("agy MCP server bridge listed no tools before the turn (no answer in 10 s)", said)
            self.assertIn("its 2 tools as it listed them last", said)
            self.assertEqual(listed["bridge"], ["project_checklist", "project_topic_start"])
            self.assertEqual(again["bridge"]["tools"], servers["bridge"]["tools"])
            self.assertTrue(again["bridge"]["tools"])
            # Another release is another command: nothing of the old one's, said so.
            with mock.patch.object(home.subprocess, "run", side_effect=slow), \
                    self.assertLogs("covey.backends.agy.home", level="WARNING") as logs:
                other, listed = home.agy_servers(self.server("main-3", "/absolute/release-b"), {}, role_scope="lead",
                                                 cache=cache)
            self.assertIn("none kept: its tools are all lazy this turn", "\n".join(logs.output))
            self.assertEqual((listed["bridge"], other["bridge"].get("tools")), ([], None))

    def test_a_server_that_ends_without_listing_says_its_exit_code_and_first_line_of_stderr(self):
        from covey.backends.agy import home
        broken = subprocess.CompletedProcess([], 1, stdout="", stderr="\nImportError: no module named covey\nmore\n")
        with mock.patch.object(home.subprocess, "run", return_value=broken):
            with self.assertRaises(home.Unlisted) as raised:
                home.listed_tools({"command": "python3", "args": []}, {})
        self.assertIn("exit code 1", str(raised.exception))
        self.assertIn("stderr: ImportError: no module named covey", str(raised.exception))
        with mock.patch.object(home.subprocess, "run", side_effect=FileNotFoundError(2, "No such file")):
            with self.assertRaises(home.Unlisted) as raised:
                home.listed_tools({"command": "missing", "args": []}, {})
        self.assertIn("not started", str(raised.exception))
        # A server that lists no tools at all did list them.
        empty = subprocess.CompletedProcess([], 0, stdout=json.dumps({"id": 2, "result": {"tools": []}}) + "\n", stderr="")
        with mock.patch.object(home.subprocess, "run", return_value=empty):
            self.assertEqual(home.listed_tools({"command": "python3", "args": []}, {}), [])


class AccountHomeCacheKeyTests(unittest.TestCase):
    def test_private_home_name_stays_stable_across_ephemeral_account_homes(self):
        import tempfile
        from covey.backends.agy.home import PrivateHome
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, real_home = root / "state", root / "real_home"
            acc1, acc2 = root / "agy-account-aaa", root / "agy-account-bbb"
            for d in (state, real_home / ".gemini" / "config", acc1 / ".gemini" / "config", acc2 / ".gemini" / "config"):
                d.mkdir(parents=True, exist_ok=True)
            with PrivateHome(state, acc1, None, {}, key="topic-1", rules="r", name_home=real_home) as p1:
                name1 = p1.name
            with PrivateHome(state, acc2, None, {}, key="topic-1", rules="r", name_home=real_home) as p2:
                name2 = p2.name
            self.assertEqual(name1, name2)
            self.assertTrue(name1.startswith("agy-home-"))


class CoordinatorSkillsAndDynamicBudgetTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    @staticmethod
    def _write_skill(parent: Path, folder: str, name: str, desc: str, extra: str = "") -> Path:
        skill_dir = parent / folder
        skill_dir.mkdir(parents=True, exist_ok=True)
        body = f"---\nname: {name}\ndescription: {desc}\n{extra}---\n# {name}\n"
        (skill_dir / "SKILL.md").write_text(body, encoding="utf-8")
        return skill_dir

    def test_coordinator_homes_strip_user_and_plugin_skills_while_ordinary_topics_keep_all(self):
        from support import make_context
        from covey.backends.agy.home import Homes
        from covey.core import plugin_inject
        from covey.core.harness import LEAD, TOOL_LIMIT

        real_home = self.root / "real-home"
        state_dir = self.root / "state"
        workdir = self.root / "work"
        workdir.mkdir()
        (real_home / ".gemini" / "antigravity-cli" / "builtin" / "skills").mkdir(parents=True)
        self._write_skill(real_home / ".gemini" / "antigravity-cli" / "builtin" / "skills", "builtin-one", "builtin-one", "内置技能")
        self._write_skill(real_home / ".gemini" / "skills", "user-gem", "user-gem", "用户 gemini 技能")
        self._write_skill(real_home / ".gemini" / "config" / "skills", "user-cfg", "user-cfg", "用户 config 技能")
        self._write_skill(real_home / ".agents" / "skills", "user-agent", "user-agent", "用户 agent 技能")
        (real_home / ".agents" / ".skill-lock.json").write_text("{}", encoding="utf-8")
        plug_dir = self._write_skill(self.root / "plugins", "plug-one", "plug-one", "插件技能")
        plug_opt = [{"link": "plug-one", "path": str(plug_dir)}]
        bridge_cfg = {"mcpServers": {"bridge": {"command": sys.executable, "args": ["-c", "pass"], "env": {}}}}

        # 1. Butler turn (has bridge MCP) strips all user & plugin skills, keeps builtin and .agents metadata.
        butler_ctx = make_context(workdir, state_dir=state_dir, options={
            "mcp_config": bridge_cfg,
            plugin_inject.SKILLS_OPTION: plug_opt,
            plugin_inject.TURN_SCOPE_OPTION: plugin_inject.SCOPE_BUTLER,
        })
        butler_homes = Homes(butler_ctx)
        try:
            b_home = Path(butler_homes.env({"HOME": str(real_home)})["HOME"])
            self.assertFalse((b_home / ".gemini" / "skills").exists())
            self.assertFalse((b_home / ".gemini" / "config" / "skills").exists())
            self.assertFalse((b_home / ".agents" / "skills").exists())
            self.assertTrue((b_home / ".agents" / ".skill-lock.json").is_symlink())
            self.assertTrue((b_home / ".gemini" / "antigravity-cli" / "builtin" / "skills" / "builtin-one" / "SKILL.md").is_file())
        finally:
            butler_homes.close()

        # 2. Lead turn (TOOL_LIMIT=LEAD, even without mcp_config) strips all user & plugin skills too.
        lead_ctx = make_context(workdir, state_dir=state_dir, options={
            TOOL_LIMIT: LEAD,
            plugin_inject.SKILLS_OPTION: plug_opt,
        })
        lead_homes = Homes(lead_ctx)
        try:
            l_home = Path(lead_homes.env({"HOME": str(real_home)})["HOME"])
            self.assertFalse((l_home / ".gemini" / "skills").exists())
            self.assertFalse((l_home / ".gemini" / "config" / "skills").exists())
            self.assertFalse((l_home / ".agents" / "skills").exists())
        finally:
            lead_homes.close()

        # 3. Ordinary worker topic keeps all user skills and injected plugin skills intact.
        topic_ctx = make_context(workdir, state_dir=state_dir, options={
            plugin_inject.SKILLS_OPTION: plug_opt,
            plugin_inject.TURN_SCOPE_OPTION: plugin_inject.SCOPE_TOPIC,
        })
        topic_homes = Homes(topic_ctx)
        try:
            t_home = Path(topic_homes.env({"HOME": str(real_home)})["HOME"])
            self.assertTrue((t_home / ".gemini" / "skills" / "user-gem" / "SKILL.md").is_file())
            self.assertTrue((t_home / ".gemini" / "config" / "skills" / "user-cfg" / "SKILL.md").is_file())
            self.assertTrue((t_home / ".agents" / "skills" / "user-agent" / "SKILL.md").is_file())
            self.assertTrue((t_home / ".agents" / "skills" / "plug-one" / "SKILL.md").is_file())
        finally:
            topic_homes.close()

    def test_trimmed_bridge_tool_specs_stay_compact_with_headroom(self):
        from covey.backends.agy.home import EAGER_BYTES, tool_size
        from covey.core.butler_tool_specs import SECONDARY, listed

        butler_env = {"COVEY_PROJECTS": "1", "COVEY_BUTLER_RULES": "1", "COVEY_TOPIC_FIRST": "1",
                      "COVEY_SCHEDULES": "1", "COVEY_HISTORY_CMD": "/bin/true"}
        lead_env = {"COVEY_PROJECT_LEAD": "p1", "COVEY_COLLAB": "1", "COVEY_TOPIC_FIRST": "1",
                    "COVEY_PROJECT_TRIAGE": "1", "COVEY_PROJECT_AUTOWAKE": "1"}
        butler_sizes = {t["name"]: tool_size({"description": t["description"], "inputSchema": t["input_schema"]})
                        for t in listed(butler_env)}
        lead_sizes = {t["name"]: tool_size({"description": t["description"], "inputSchema": t["input_schema"]})
                      for t in listed(lead_env)}
        self.assertLessEqual(butler_sizes["topic_start"], 4000)
        self.assertLessEqual(lead_sizes["project_topic_start"], 2500)
        self.assertLessEqual(sum(v for k, v in butler_sizes.items() if k not in SECONDARY), 12000)
        self.assertLessEqual(sum(v for k, v in lead_sizes.items() if k not in SECONDARY), 12000)
        self.assertLess(sum(v for k, v in butler_sizes.items() if k not in SECONDARY), EAGER_BYTES)

    def test_home_skill_bytes_counts_folded_yaml_deduplicates_and_skips_disabled(self):
        from covey.backends.agy.home import SKILL_HEADER_BYTES, home_skill_bytes

        home = self.root / "home-count"
        workdir = self.root / "work-count"
        self.assertEqual(home_skill_bytes(home, workdir), 0)
        self._write_skill(home / ".gemini" / "skills", "dup", "dup", "first copy")
        self._write_skill(workdir / ".agents" / "skills", "folded", "folded", ">-\n  line one\n  line two")
        baseline = home_skill_bytes(home, workdir)
        self.assertGreater(baseline, SKILL_HEADER_BYTES + 40)
        # Adding a duplicate skill name and a disable-model-invocation skill must not inflate the footprint.
        self._write_skill(home / ".agents" / "skills", "dup", "dup", "duplicate ignored " + "x" * 200)
        self._write_skill(home / ".agents" / "skills", "disabled", "disabled", "x" * 300, extra="disable-model-invocation: true\n")
        self.assertEqual(home_skill_bytes(home, workdir), baseline)

    def test_dynamic_eager_budget_demotes_excess_core_tools_to_lazy_without_dropping(self):
        from covey.backends.agy import home as agy_home
        from covey.core import butler_mcp

        butler_env = {"COVEY_PROJECTS": "1", "COVEY_BUTLER_RULES": "1", "COVEY_TOPIC_FIRST": "1", "COVEY_SCHEDULES": "1"}
        tools = butler_mcp.tool_list(butler_env)
        sizes = {t["name"]: agy_home.tool_size(t) for t in tools}
        config = {"mcpServers": {"bridge": {"command": "/bin/bridge"}}}

        # 1. Heavy skills leave ~6 KB: core handing tools (topic_start + topic_send) stay eager, rest demote to lazy.
        target_room = sizes["topic_start"] + sizes["topic_send"] + 100
        heavy_skills = agy_home.AGY_BUDGET_BYTES - agy_home.BUDGET_MARGIN_BYTES - target_room
        self.assertEqual(agy_home.available_eager_bytes(heavy_skills), target_room)
        with mock.patch.object(agy_home, "listed_tools", return_value=tools):
            servers, listed = agy_home.agy_servers(config, {}, skill_bytes=heavy_skills)
        eager = set((servers["bridge"].get("tools") or {}).keys())
        self.assertEqual(len(listed["bridge"]), len(tools))  # Every tool stays listed and callable via Lazy.
        self.assertIn("topic_start", eager)
        self.assertIn("topic_send", eager)
        self.assertLess(len(eager), len(tools))
        self.assertLessEqual(sum(sizes[name] for name in eager), target_room)

        # 2. Extreme skill footprint saturates budget: all tools demote to lazy (no tools key) instead of hitting agy cap.
        extreme_skills = agy_home.AGY_BUDGET_BYTES
        with mock.patch.object(agy_home, "listed_tools", return_value=tools):
            servers_lazy, listed_lazy = agy_home.agy_servers(config, {}, skill_bytes=extreme_skills)
        self.assertEqual(len(listed_lazy["bridge"]), len(tools))
        self.assertNotIn("tools", servers_lazy["bridge"])

        # 3. End-to-end PrivateHome measures mounted workdir skills and demotes excess tools dynamically.
        real_home = self.root / "dyn-home"
        workdir = self.root / "dyn-work"
        (real_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        # Put ~47 KB of workspace skills so dynamic available room (~8 KB) fits core handing tools but demotes excess.
        for idx in range(44):
            self._write_skill(workdir / ".agents" / "skills", f"ws-{idx:02d}", f"ws-{idx:02d}", "a" * 950)
        with mock.patch.object(agy_home, "listed_tools", return_value=tools):
            priv = agy_home.PrivateHome(self.root / "state", real_home, config, {}, workdir=workdir)
            with priv as priv_path:
                written = json.loads((priv_path / ".gemini" / "config" / "mcp_config.json").read_text())
        self.assertGreater(priv.skill_bytes, 44000)
        self.assertLess(agy_home.available_eager_bytes(priv.skill_bytes), agy_home.EAGER_BYTES)
        dyn_eager = set((written["mcpServers"]["bridge"].get("tools") or {}).keys())
        self.assertIn("topic_start", dyn_eager)
        self.assertLess(len(dyn_eager), len(tools))
        self.assertLessEqual(sum(sizes[name] for name in dyn_eager), agy_home.available_eager_bytes(priv.skill_bytes))

    def test_core_bridge_tool_left_out_persists_alert_and_clears_on_recovery(self):
        import contextlib
        import sqlite3
        from support import make_context
        from covey.backends.agy.home import Homes
        from covey.core import agy_tools

        real_home = self.root / "alert-home"
        state_dir = self.root / "alert-state"
        workdir = self.root / "alert-work"
        workdir.mkdir()
        (real_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        config = {"mcpServers": {"bridge": {"command": "/bin/bridge"}}}
        tools = [
            {"name": "topic_start", "description": "start", "inputSchema": {"type": "object"}},
            {"name": "topics_list", "description": "list", "inputSchema": {"type": "object"}},
        ]
        ctx = make_context(workdir, state_dir=state_dir, topic_id="butler-topic-1", options={"mcp_config": config})

        def write_db(priv_home: Path, eager_block: str) -> None:
            db_path = priv_home / CONVERSATIONS / f"{SID}.db"
            db_path.parent.mkdir(parents=True, exist_ok=True)
            block = f"<mcp_servers>\n# bridge\nEager:\n{eager_block}\n</mcp_servers>".encode("utf-8")
            with contextlib.closing(sqlite3.connect(db_path)) as db:
                db.execute("CREATE TABLE IF NOT EXISTS gen_metadata (idx integer, data blob, PRIMARY KEY (idx))")
                db.execute("DELETE FROM gen_metadata")
                db.execute("INSERT INTO gen_metadata (idx, data) VALUES (1, ?)", (block,))
                db.commit()

        # First turn: topic_start is missing -> alert recorded and returned.
        homes = Homes(ctx)
        with mock.patch("covey.backends.agy.home.listed_tools", return_value=tools):
            env = homes.env({"HOME": str(real_home)})
            write_db(Path(env["HOME"]), "topics_list")
            with self.assertLogs("covey.backends.agy.home", level="WARNING"):
                alert = homes.check(SID)
        homes.close()
        self.assertIsNotNone(alert)
        self.assertEqual(alert["missing"], ["topic_start"])
        self.assertEqual(alert["core_missing"], ["topic_start"])
        self.assertEqual(alert["role"], "butler")
        active = agy_tools.active_left_out(state_dir)
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["missing"], ["topic_start"])

        # Second turn of the same topic: all bridge tools intact -> alert cleared automatically.
        homes2 = Homes(ctx)
        with mock.patch("covey.backends.agy.home.listed_tools", return_value=tools):
            env2 = homes2.env({"HOME": str(real_home)})
            write_db(Path(env2["HOME"]), "topics_list\ntopic_start")
            alert2 = homes2.check(SID)
        homes2.close()
        self.assertIsNone(alert2)
        self.assertEqual(agy_tools.active_left_out(state_dir), [])


if __name__ == "__main__":
    unittest.main()
