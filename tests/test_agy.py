"""Antigravity (agy) over its headless stream-json: argv, events, verified completion and failure codes."""
import dataclasses
import errno
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from support import FIXTURES
from covey.app.unified import UnifiedBridgeApp
from covey.backends.agy.bridge import (AntigravityEventAdapter, CONVERSATIONS, NOT_LOGGED_IN, models_from_listing,
                                      tool_inputs)
from covey.core.harness import RunCallbacks, RunInputs, RunRequest
from covey.core.steer import SteerNotReady, SteerRefused

RUN = "33333333-3333-4333-8333-333333333333"
SID = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
FAKE = FIXTURES / "harness/agy_stream.py"


def stat_mode(path) -> int:
    return Path(path).stat().st_mode & 0o777


class AntigravityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_AGY")}
        patcher = mock.patch.dict(os.environ, {**clean, "HOME": str(self.root), "GEMINI_API_KEY": "fake-for-test",
                                               "COVEY_DATA_HOME": str(self.root / "data"),
                                               "FAKE_AGY_RECORD": str(self.root / "record.json")}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = UnifiedBridgeApp(script_path=Path(__file__).resolve().parents[1] / "bin/covey_bridge.py")
        self.app.build_context(self.app.build_parser().parse_args(
            ["--workdir", str(self.root), "--state-dir", str(self.root / "state"), "--profile", "unit"]))
        self.backend = self.app.apps["agy"].backend
        self.ctx = dataclasses.replace(self.app.harnesses["agy"].context, backend_cmd=[sys.executable, "-I", str(FAKE)],
                                       model="gemini-3.8-pro-high", effort="high")

    def run_agy(self, scenario, session=None, cancel=None, ctx=None, prompt="做个任务", **rules):
        os.environ["FAKE_AGY_SCENARIO"] = scenario
        events, replies, sessions = [], [], []
        result = self.backend.run(RunRequest(ctx or self.ctx, prompt, session_id=session, callbacks=RunCallbacks(
            event=lambda kind, data, control: events.append((kind, data)), session=sessions.append,
            verified_reply=replies.append), inputs=RunInputs(cancel or threading.Event(), run_id=RUN), **rules))
        path = self.root / "record.json"
        record = json.loads(path.read_text()) if path.exists() else {}
        for leftover in (path, path.with_name("record.json.all"), path.with_name("record.json.empty_once")):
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
        of its own: every entry a link to the real one but that file, which adds the Bridge's server (lazy tools so agy
        does not drop oversized schemas under its eager budget, and a wait above the server's own 120 seconds) to the
        owner's; the real file is left alone and the home goes."""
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
        self.assertNotIn("tools", bridge)

    def test_lead_turn_keeps_bridge_tools_lazy_without_eager_overrides(self):
        """agy excludes and disables eager MCP tools whose schema exceeds its per-tool budget (e.g.
        project_topic_start). Leaving Bridge tools lazy keeps every lead and butler tool enabled."""
        from covey.backends.agy.home import agy_servers
        from covey.core.butler import mcp_config
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_COLLAB": "1", "COVEY_PROJECT_TRIAGE": "1"},
                             clear=False):
            config = mcp_config(Path(__file__).resolve().parents[1], self.root / "state", "lead-1-1", sys.executable,
                                lead="proj12345678")
        servers = agy_servers(config, dict(os.environ))
        bridge = servers["bridge"]
        self.assertEqual(bridge["timeoutSeconds"], 150)
        self.assertNotIn("tools", bridge)
        self.assertEqual(bridge["env"].get("COVEY_PROJECT_LEAD"), "proj12345678")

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

    def test_any_other_turn_keeps_the_real_home(self):
        _result, _events, _replies, _sessions, record = self.run_agy("ok")
        self.assertEqual(Path(record["home"]), self.root)

    def test_a_topics_conversations_are_its_own(self):
        """T1167: a topic's turn sees its own conversations alone under ~/.gemini/covey-agy-topics/."""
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
            self.assertEqual(list((own / "conversations").iterdir()), [])
            for name in ("antigravity-oauth-token", "log", "brain"):
                self.assertEqual((own / name).resolve(), (cli / name).resolve())
            self.assertFalse(os.path.lexists(own / "conversation_summaries.db"))
            (own / "conversations" / "new.db").write_text("topic-1's")
            (own / "conversation_summaries.db").write_text("topic-1's")
            (own / "antigravity-oauth-token").unlink()
            (own / "antigravity-oauth-token").write_text("renewed in the topic")
        self.assertFalse(first.exists() or second.exists())
        self.assertEqual((store("topic-1", self.root) / "conversations" / "new.db").read_text(), "topic-1's")
        self.assertEqual((cli / "conversation_summaries.db").read_text(), "everyone's")
        self.assertEqual(sorted(path.name for path in (cli / "conversations").iterdir()), ["other.db"])
        with home("topic-1") as again:
            own = again / ".gemini" / "antigravity-cli"
            self.assertTrue((own / "conversations" / "new.db").is_file())
            self.assertEqual((own / "conversation_summaries.db").read_text(), "topic-1's")
            self.assertEqual((own / "antigravity-oauth-token").read_text(), "login")
            self.assertEqual(stat_mode(store("topic-1", self.root)), 0o700)
        with home("") as shared:
            self.assertEqual((shared / ".gemini" / "antigravity-cli").resolve(), cli.resolve())

    def test_a_conversation_from_before_is_moved_into_its_topics_own(self):
        from covey.backends.agy.bridge import AntigravitySessionStore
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
        self.assertEqual((own / f"{SID}.db-wal").read_text(), "before-wal")
        self.assertEqual(list(shared.iterdir()), [])
        (shared / f"{SID}.db").write_text("a copy")
        with PrivateHome(self.root / "state", self.root, None, {}, key="topic-1", rules="r", conversation=SID) as path:
            self.assertEqual((path / ".gemini" / "antigravity-cli" / "conversations" / f"{SID}.db").read_text(), "before")
        self.assertEqual((shared / f"{SID}.db").read_text(), "a copy")
        self.assertEqual(AntigravitySessionStore().transcript(self.root, SID), own / f"{SID}.db")

    def test_a_topics_turn_runs_in_its_own_home_with_its_conversation_moved_in(self):
        from covey.backends.agy.home import home_name, store
        shared = self.root / ".gemini" / "antigravity-cli" / "conversations"
        shared.mkdir(parents=True)
        (shared / f"{SID}.db").write_text("before")
        spy = self.root / "spy_stream.py"
        seen_file = self.root / "seen_conv.txt"
        spy.write_text(f"import os, runpy, sys\n"
                       f"open({str(seen_file)!r}, 'w').write(os.path.realpath(os.path.join("
                       f"os.environ['HOME'], '.gemini', 'antigravity-cli', 'conversations')))\n"
                       f"sys.argv = [{str(FAKE)!r}, *sys.argv[1:]]\n"
                       f"runpy.run_path({str(FAKE)!r}, run_name='__main__')\n")
        ctx = dataclasses.replace(self.ctx, topic_id="topic-1", backend_cmd=[sys.executable, "-I", str(spy)])
        result, *_rest, record = self.run_agy("ok", session=SID, ctx=ctx)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(Path(record["home"]), self.root / "state" / "tmp" / home_name("topic-1", self.root))
        self.assertEqual(Path(seen_file.read_text()), (store("topic-1", self.root) / "conversations").resolve())
        self.assertTrue((store("topic-1", self.root) / "conversations" / f"{SID}.db").is_file())
        self.assertFalse((shared / f"{SID}.db").exists())

    def test_an_accounts_turn_keeps_the_accounts_login_and_the_topics_conversations(self):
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

    def test_a_rules_session_puts_them_in_the_homes_gemini_md_and_sends_the_owners_words(self):
        # app/runs.py: an ordinary topic's session with the rules at system level. agy has no system prompt flag and
        # reads ~/.gemini/GEMINI.md into its system prompt on each process: the turn runs in a home of its own whose
        # GEMINI.md is the owner's with the rules after it; the turn's context goes in a file of the topic.
        from covey.backends.agy.bridge import CONTEXT_FILE
        (self.root / ".gemini").mkdir()
        (self.root / ".gemini" / "GEMINI.md").write_text("主人自己的规则\n")
        context_file = self.ctx.session_path.parent / CONTEXT_FILE
        for session in (None, SID):
            with self.subTest(resumed=bool(session)):
                result, *_rest, record = self.run_agy("ok", session=session, instructions="RULES",
                                                      user_message="主人的原话")
                self.assertFalse(result.is_error, result.text)
                self.assertEqual(json.loads(record["stdin"])["message"]["content"], "主人的原话")
                self.assertTrue(record["rules"].startswith("主人自己的规则\n\nRULES\n\n"))
                self.assertIn(str(context_file), record["rules"])
                self.assertEqual(context_file.read_text(), "做个任务")
                self.assertEqual(Path(record["home"]).parent, self.root / "state" / "tmp")
                self.assertFalse(Path(record["home"]).exists())
        self.assertEqual((self.root / ".gemini" / "GEMINI.md").read_text(), "主人自己的规则\n")
        self.assertTrue(self.backend.capabilities(self.ctx).system_instructions)
        # Without rules at system level: the real home and its GEMINI.md, the whole prompt as the message.
        context_file.unlink()
        *_rest, record = self.run_agy("ok", session=SID)
        self.assertEqual((Path(record["home"]), record["rules"]), (self.root, "主人自己的规则\n"))
        self.assertEqual(json.loads(record["stdin"])["message"]["content"], "做个任务")
        self.assertFalse(context_file.exists())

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

        from covey.app.launch_models import refresh_catalog
        refresh_catalog(self.app.apps["agy"], self.ctx)
        known = dataclasses.replace(self.ctx, model="gemini-4-neon", effort="high")
        for scenario, ctx, expected in (("catalog-miss", known, "server_fault"),
                                        ("catalog-miss", self.ctx, "model_unavailable"),
                                        ("model-denied", known, "model_unavailable")):
            with self.subTest(scenario=scenario, model=ctx.model):
                result, _events, replies, _sessions, _record = self.run_agy(scenario, ctx=ctx)
                self.assertEqual(result.outcome.error_code, expected)
                self.assertFalse(replies)

    def test_empty_conversation_id_on_first_launch_retries_in_turn_without_stopping(self):
        from covey.backends.agy import bridge
        with mock.patch.object(bridge, "STARTUP_DELAYS", (0.01, 0.01, 0.01)):
            result, events, replies, sessions, _record = self.run_agy("empty-cid-once")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id, sessions), ("完成", SID, [SID]))
        self.assertEqual(len(replies), 1)
        retry_notes = [d for k, d in events if k == "progress_note" and isinstance(d.get("retry"), dict)]
        self.assertEqual(len(retry_notes), 1)
        self.assertIn("正在自动重试（第 1/3 次）", retry_notes[0]["text"])
        self.assertEqual([k for k, _d in events].count("backend_failure"), 0)

    def test_a_limit_and_a_passing_fault_are_told_from_what_no_retry_gets_past(self):
        """agy's ``result.error`` read for app/auto_retry.py: a limit or a quota that resets by itself (retried), a
        passing server fault (retried), and a login, a spent quota or anything else (never)."""
        from covey.backends.agy.bridge import error_code
        cases = {
            "rate_limited": ("429 Too Many Requests", "RESOURCE_EXHAUSTED (code 429): rate limit exceeded",
                             "Quota exceeded for quota metric 'Generate Content API requests per minute'",
                             "Your quota will reset after 4h12m. You have exhausted your capacity on this model."),
            "server_fault": ("UNAVAILABLE (code 503): The model is overloaded.", "INTERNAL (code 500): oops",
                             "DEADLINE_EXCEEDED (code 504)", "stream error: stream ID 7; INTERNAL_ERROR",
                             'Post "https://example.invalid/v1": read: connection reset by peer',
                             "The model API is currently overloaded and may experience intermittent errors.",
                             "unexpected EOF", "context deadline exceeded",
                             "There was a network issue connecting to the server, please try again."),
            "quota_exhausted": ("you are out of credits", "Quota exhausted for this account", "usage limit reached"),
            "authentication_error": ("You are not logged into Antigravity.", "401 Unauthorized",
                                     "authentication failed or timed out"),
            "model_unavailable": ("model not found",),
            "policy_refusal": (
                # A safety block is never a limit or a fault, whatever else it says.
                "INTERNAL (code 500): response blocked by SAFETY", "429: content violates the usage policy",
                "UNAVAILABLE: PROHIBITED_CONTENT",
            ),
            "": ("PRIVATE_DETAIL internal", "PERMISSION_DENIED (code 403): Your location is not eligible",
                 "INVALID_ARGUMENT (code 400): bad request", "tool run_command failed", ""),
        }
        cases["rate_limited"] += ("model gemini-3.1-pro is out of quota until 2026-11-23T08:00:00Z",
                                  'error: request failed (code 400): {"error":{"code":"InvalidParameter","message":"429: '
                                  'TPM quota exhausted. No spare capacity is currently available to serve over-limit '
                                  'requests."}}', "RPM quota exceeded")
        for code, errors in cases.items():
            for error in errors:
                with self.subTest(error=error):
                    self.assertEqual(error_code(error), code)

    def test_a_stopped_turn_is_never_a_limit_or_a_fault(self):
        """The stop's own end (agy cut off mid-stream) says cancelled, never what app/auto_retry.py would retry."""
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

    def test_a_supplement_before_agy_said_its_conversation_waits(self):
        from covey.backends.agy.bridge import AgyControl
        control = AgyControl(lambda *a: None)
        with self.assertRaises(SteerNotReady):
            control.steer("x", "ev")
        with self.assertRaises(SteerRefused):
            control.steer("  ", "ev")

    def test_a_supplement_held_while_the_turn_starts_waits_until_agy_took_the_words_in(self):
        """A supplement arriving right after init (~150ms window) must wait until root user_input is emitted;
        otherwise SIGINT aborts agy's initial prompt send and the resumed process only receives the supplement."""
        os.environ["FAKE_AGY_SCENARIO"] = "steer-early"
        events, controls, sent, stop = [], [], threading.Event(), threading.Event()
        done = {}
        request = RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
            event=lambda kind, data, control: events.append((kind, data)), control=controls.append,
            verified_reply=lambda reply: None), inputs=RunInputs(threading.Event(), run_id=RUN))

        def held():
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
        time.sleep(0.25)
        early = sent.is_set()
        (self.root / "record.json.go").write_text("")
        self.assertTrue(sent.wait(20))
        worker.join(40)
        result = done["result"]
        self.assertFalse(result.is_error, result.text)
        taken = [json.loads(line) for line in (self.root / "record.json.taken").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(taken[0], "做个任务")
        self.assertEqual(len(taken), 2)
        self.assertTrue(taken[1].startswith("用户补充（") and taken[1].endswith("改成 B"), taken[1])
        self.assertIn(("steer_read", {"event_id": "ev-1"}), events)
        self.assertFalse(early)

    def test_only_the_root_user_input_makes_a_supplement_ready(self):
        from covey.backends.agy.bridge import AgyControl, AntigravityEventAdapter, StreamRows
        control = AgyControl(lambda *a: None)
        rows = StreamRows(mock.Mock(), AntigravityEventAdapter(lambda *a: None), None, control)
        rows.on_line(json.dumps({"event": "init", "conversation_id": SID, "init": {}}))
        with self.assertRaises(SteerNotReady):
            control.steer("改成 B", "ev-1")
        other = "11111111-2222-4333-8444-555555555555"
        rows.on_line(json.dumps({"event": "step_update", "step_update": {
            "conversation_id": other, "step_index": 0, "state": "DONE", "step_type": "user_input"}}))
        with self.assertRaises(SteerNotReady):
            control.steer("改成 B", "ev-1")
        rows.on_line(json.dumps({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": 0, "state": "DONE", "step_type": "user_input"}}))
        control.steer("改成 B", "ev-1")
        self.assertEqual(control.pending, [("改成 B", "ev-1")])

    def test_an_unknown_budget_never_starts_agy(self):
        with self.assertRaises(ValueError):
            self.backend.run(RunRequest(dataclasses.replace(self.ctx, effort="ultra"), "x"))
        self.assertFalse((self.root / "record.json").exists())

    def test_catalog_precheck_skips_cli_without_login_and_bounds_signed_in_probe(self):
        from subprocess import CompletedProcess
        with mock.patch.object(self.backend, 'environment', return_value={'HOME': str(self.root)}) as environment, \
                mock.patch('covey.backends.agy.bridge.subprocess.run', return_value=CompletedProcess([], 0, 'gemini-example\tExample', '')) as run:
            with self.assertRaisesRegex(ValueError, '还没有登录'):
                self.backend.refresh_model_catalog(self.ctx)
            run.assert_not_called()
            environment.return_value['GEMINI_API_KEY'] = 'fake-for-test'
            self.backend.refresh_model_catalog(self.ctx)
            self.assertLessEqual(run.call_args.kwargs['timeout'], 15)

    def test_catalog_lists_agy_models_and_refuses_without_a_login(self):
        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        shared = self.root / ".gemini" / "antigravity-cli"
        (shared / "conversations").mkdir(parents=True)
        (shared / "conversations" / f"{SID}.db").write_text("a topic's, running")
        (shared / "antigravity-oauth-token").write_text("login")
        models_seen = self.root / "record.json.models"
        spy = self.root / "spy_models.py"
        spy.write_text(f"import json, os, runpy, sys\n"
                       f"if sys.argv[1:] == ['models']:\n"
                       f"    c = os.path.join(os.environ.get('HOME', ''), '.gemini', 'antigravity-cli', 'conversations')\n"
                       f"    json.dump({{'home': os.environ.get('HOME', ''), 'conversations': sorted(os.listdir(c)) if os.path.isdir(c) else None}}, open({str(models_seen)!r}, 'w'))\n"
                       f"sys.argv = [{str(FAKE)!r}, *sys.argv[1:]]\n"
                       f"runpy.run_path({str(FAKE)!r}, run_name='__main__')\n")
        ctx = dataclasses.replace(self.ctx, backend_cmd=[sys.executable, "-I", str(spy)])
        catalog = self.backend.refresh_model_catalog(ctx)
        seen = json.loads(models_seen.read_text())
        self.assertEqual(Path(seen["home"]).parent, self.root / "state" / "tmp")
        self.assertIsNone(seen["conversations"])
        self.assertFalse(Path(seen["home"]).exists())
        self.assertEqual(catalog, {
            "gemini-4-neon": {"display_name": "Gemini 4 Neon", "default_reasoning_level": "high",
                              "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]},
            "gemini-pro-orchestrator": {"display_name": "Orchestrator (Carbon)", "supported_reasoning_levels": []},
            "gemini-3.8-flash": {"display_name": "Gemini 3.8 Flash", "default_reasoning_level": "medium",
                                 "supported_reasoning_levels": [{"effort": "medium"}]}})
        os.environ["FAKE_AGY_SCENARIO"] = "logged-out"
        with self.assertRaisesRegex(ValueError, "还没有登录"):
            self.backend.refresh_model_catalog(ctx)
        self.assertEqual(models_from_listing("Fetching available models...\nModels\n"), {})

    def test_single_account_quota_hold_returns_group_and_bridge_note_is_ignored_in_newest_activity(self):
        from covey.backends.agy import accounts
        from covey.core.progress import newest_activity
        from covey.core.trace import BRIDGE_NOTE
        now = time.time()
        accounts.hold(self.ctx.state_dir, "gemini-3.8-pro-high", now + 7200, now)
        code, words, reset, more = self.backend.start_refusal(self.ctx)
        self.assertEqual((code, reset, more), ("quota_exhausted", now + 7200, {"group": "gemini"}))
        self.assertIn("额度用完了", words)
        self.assertIsNotNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="gemini-3.8-flash")))
        self.assertIsNone(self.backend.start_refusal(dataclasses.replace(self.ctx, model="claude-opus-5-5")))
        trace = {"steps": {
            "1": {"title": "执行命令", "detail": "pytest", "status": "done", "started": now - 3600, "ended": now - 3500},
            "2": {"title": BRIDGE_NOTE, "detail": "机器人 09:32 重启过", "status": "note", "started": now - 60, "ended": now - 60},
        }}
        self.assertEqual(newest_activity(trace, now=now), (now - 3500, "跑了测试"))

    def test_a_failed_models_command_preserves_the_last_answer_for_one_hour(self):
        from subprocess import CompletedProcess
        from covey.app import launch_models
        app = self.app.apps['agy']
        path = self.ctx.state_dir / 'launch-models' / 'agy.json'
        catalog = {'example': {'display_name': 'Example', 'levels': [], 'default': ''}}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({'models': catalog, 'updated_at': 10000}))
        def offered():
            return 'agy:example' in launch_models.available_models(self.app.topics, self.ctx)
        # A transient nonzero exit supplies no catalog. Time since the last real list bounds the grace period.
        with mock.patch('covey.backends.agy.bridge.subprocess.run', return_value=CompletedProcess([], 1, '', 'backend busy')):
            with mock.patch.object(launch_models.time, 'time', return_value=10901):
                launch_models.refresh_once(self.app.topics, app, self.ctx)
                self.assertTrue(offered())
            with mock.patch.object(launch_models.time, 'time', return_value=13601):
                launch_models.refresh_once(self.app.topics, app, self.ctx)
                self.assertFalse(offered())
        with mock.patch('covey.backends.agy.bridge.subprocess.run', return_value=CompletedProcess([], 1, '', '401 unauthorized')), \
                mock.patch.object(launch_models.time, 'time', return_value=10902):
            launch_models.refresh_once(self.app.topics, app, self.ctx)
            self.assertFalse(offered())

    def test_the_saved_catalog_keeps_budgets_agy_refuses_from_it(self):
        from covey.app.launch_models import refresh_catalog
        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        refresh_catalog(self.app.apps["agy"], self.ctx)
        # The nonempty menu lacks this bound model. Only the native selector can refuse it.
        absent = dataclasses.replace(self.ctx, model="gemini-4-carbon", effort="medium")
        self.assertIsNone(self.backend.start_refusal(absent))
        result, *_ = self.run_agy("ok", ctx=absent)
        self.assertFalse(result.is_error)
        with self.assertRaisesRegex(ValueError, "不支持所选推理档位"):
            self.backend.run(RunRequest(dataclasses.replace(self.ctx, model="gemini-4-neon", effort="medium"), "x"))
        self.assertFalse((self.root / "record.json").exists())
        _result, *_rest, record = self.run_agy("ok", ctx=dataclasses.replace(
            self.ctx, model="gemini-pro-orchestrator", effort="high"))
        self.assertNotIn("--effort", record["argv"])  # agy refuses a budget for a model without any.
        _result, *_rest, record = self.run_agy("ok", ctx=dataclasses.replace(self.ctx, model="gemini-4-neon"))
        self.assertEqual(record["argv"][-2:], ["--model", "gemini-4-neon-high"])
        self.assertNotIn("--effort", record["argv"])

    def test_tool_parameters_read_like_the_other_harnesses(self):
        self.assertEqual(tool_inputs({"CommandLine": "ls", "Cwd": "/x"}), {"command": "ls"})
        self.assertEqual(tool_inputs({"AbsolutePath": "/a.py", "StartLine": 3}), {"path": "/a.py"})
        adapter = AntigravityEventAdapter(lambda kind, data: None)
        adapter.accept({"event": "step_update", "step_update": {
            "step_index": 4, "state": "ACTIVE", "step_type": "tool", "tool_name": "read_url_content",
            "tool_info": {"parameters": {"Url": "https://example.invalid/doc?token=PRIVATE#part"}}}}, 1.0)
        self.assertEqual(adapter.tools["step-4"]["detail"], "https://example.invalid/doc")
        self.assertEqual(adapter.tools["step-4"]["name"], "webfetch")

    def replay_probe(self, name):
        """StreamRows fed what agy 1.5.30 printed against a local fake gateway:
        ``tests/fixtures/harness/agy_probe/<name>.jsonl``."""
        from covey.backends.agy.bridge import StreamRows
        rows = StreamRows(None, AntigravityEventAdapter(lambda *a: None), None)
        for line in (FIXTURES / "harness/agy_probe" / f"{name}.jsonl").read_text(encoding="utf-8").splitlines():
            rows.on_line(line)
        self.assertFalse(rows.invalid)
        return rows

    def test_imp011_resolve_model_effort_shared_by_bridge_and_handoff_and_legacy_records(self):
        """IMP-011: bridge._command and handoff.summary_argv share resolve_model_effort, keep current combined
        <base>-<effort> output unchanged, and handle legacy combined slugs without double-suffixing."""
        from covey.backends.agy import bridge as agy_bridge, handoff as agy_handoff
        from covey.app.launch_models import refresh_catalog

        self.assertEqual(agy_bridge.resolve_model_effort("gemini-4-neon", "high", ["low", "high"]),
                         ("gemini-4-neon-high", ""))
        self.assertEqual(agy_bridge.resolve_model_effort("gemini-4-neon-high", "high", ["low", "high"]),
                         ("gemini-4-neon-high", "high"))
        self.assertEqual(agy_bridge.resolve_model_effort("gemini-4-neon-high", "", None),
                         ("gemini-4-neon-high", ""))
        self.assertEqual(agy_bridge.resolve_model_effort("gemini-pro-orchestrator", "high", []),
                         ("gemini-pro-orchestrator", ""))
        self.assertEqual(agy_bridge.resolve_model_effort("gemini-4-carbon", "medium", None),
                         ("gemini-4-carbon", "medium"))

        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        refresh_catalog(self.app.apps["agy"], self.ctx)
        # Legacy combined slug stored on an old topic binding still normalizes and builds valid argv.
        legacy_ctx = dataclasses.replace(self.ctx, model="gemini-4-neon-high", effort="")
        self.assertEqual(self.backend.normalize_model_settings(legacy_ctx, "gemini-4-neon-high", ""),
                         ("gemini-4-neon-high", ""))
        argv_legacy, listed_legacy = self.backend._command(legacy_ctx, None, allow_slash=False)
        self.assertEqual(argv_legacy[argv_legacy.index("--model") + 1], "gemini-4-neon-high")
        self.assertNotIn("--effort", argv_legacy)
        self.assertEqual(listed_legacy, "")

        # Base + effort uses resolve_model_effort identically in both bridge and handoff (with summary downgrade).
        base_ctx = dataclasses.replace(self.ctx, model="gemini-4-neon", effort="high")
        with mock.patch.object(agy_bridge, "resolve_model_effort", wraps=agy_bridge.resolve_model_effort) as spy:
            argv_run, listed_run = self.backend._command(base_ctx, None, allow_slash=False)
            argv_handoff = agy_handoff.summary_argv(self.backend, base_ctx, SID, {})
        self.assertEqual(spy.call_count, 2)
        self.assertEqual(argv_run[argv_run.index("--model") + 1], "gemini-4-neon-high")
        self.assertNotIn("--effort", argv_run)
        self.assertEqual(listed_run, "gemini-4-neon-high")
        self.assertEqual(argv_handoff[argv_handoff.index("--model") + 1], "gemini-4-neon-low")
        self.assertNotIn("--effort", argv_handoff)

    def test_imp011_available_models_contains_matches_display_name_and_slug_while_keeping_omission_guard(self):
        """IMP-011: available_models_contains reconciles display names without numeric family version
        (e.g. 'Gemini Neon (High)' vs 'gemini-4-neon-high') while preserving 05b80e40c fast-fail on omitted models."""
        from covey.backends.agy import bridge as agy_bridge

        avail_display = ["Gemini Neon (High)", "Gemini Carbon (Medium)", "Orchestrator (Carbon)"]
        self.assertTrue(agy_bridge.available_models_contains(avail_display, "gemini-4-neon-high"))
        self.assertTrue(agy_bridge.available_models_contains(avail_display, "gemini-4-neon"))
        self.assertFalse(agy_bridge.available_models_contains(avail_display, "gemini-4-neon-low"))
        self.assertFalse(agy_bridge.available_models_contains(avail_display, "gemini-4-hydrogen-high"))
        self.assertTrue(agy_bridge.available_models_contains(
            avail_display, "gemini-pro-orchestrator", aliases=("Orchestrator (Carbon)",)))

        avail_slug = ["gemini-4-neon-high (Gemini Neon (High))", "gemini-3.8-flash-medium\tGemini 3.8 Flash (Medium)"]
        self.assertTrue(agy_bridge.available_models_contains(avail_slug, "Gemini Neon"))
        self.assertTrue(agy_bridge.available_models_contains(avail_slug, "Gemini Neon (High)"))
        self.assertFalse(agy_bridge.available_models_contains(avail_slug, "gemini-3-neon-high"))
        self.assertFalse(agy_bridge.available_models_contains(avail_slug, "gemini-4-flash-medium"))

        # 05b80e40c guard MUST precede UNSTARTED_MODEL_MAP_RE: non-empty Available models omitting target fails fast.
        stderr_absent = (
            'error: invalid model selection (--model "gemini-4-neon-high"): '
            "model gemini-4-neon-high is not recognized as a known model or custom model in settings\n"
            "Available models:\n"
            "  gemini-4-hydrogen-high (Gemini Hydrogen (High))\n"
        )
        self.assertFalse(agy_bridge.is_transient_model_map(
            'error: invalid model selection (--model "gemini-4-neon-high")',
            False, stderr=stderr_absent, listed_model="gemini-4-neon-high",
        ))
        # When Available models lists display name "Gemini Neon (High)", target "gemini-4-neon-high" IS present.
        stderr_present_display = (
            'error: invalid model selection (--model "gemini-4-neon-high"): '
            "model gemini-4-neon-high is not recognized as a known model or custom model in settings\n"
            "Available models:\n"
            "  Gemini Neon (High)\n"
        )
        self.assertTrue(agy_bridge.is_transient_model_map(
            'error: invalid model selection (--model "gemini-4-neon-high")',
            False, stderr=stderr_present_display, listed_model="gemini-4-neon-high",
        ))

    def test_imp014_bare_400_logs_lost_retries_applies_1_5s_backoff_and_emits_failure_metric(self):
        """IMP-014: BARE_400_RE stays strict; midway bare 400 sleeps LOST_RETRY_DELAY (1.5s), logs to runner.log,
        and emits lost_retries on backend_failure when the second 400 fails (still root_failed, not auto_retry)."""
        from types import SimpleNamespace
        from covey.backends.agy import bridge as agy_bridge
        from covey.core.harness import BridgeContext

        self.assertEqual(agy_bridge.LOST_RETRY_DELAY, 1.5)
        self.assertFalse(agy_bridge.bare_400("INVALID_ARGUMENT (code 400): Unsupported mime_type video/mp4"))
        self.assertTrue(agy_bridge.bare_400("INVALID_ARGUMENT (code 400): Request contains an invalid argument."))

        sid = "6105fd4f-a282-440a-954d-0e9139635948"
        err_id = f"{sid}-4011"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_cli = root / "fake_agy_400_imp014.py"
            fake_cli.write_text(
                "import json, os, sys\n"
                f"conv = {sid!r}\n"
                "print(json.dumps({'event': 'init', 'conversation_id': conv, 'init': {'cwd': '.', 'tools': []}}), flush=True)\n"
                "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 0, 'step_type': 'user_input', 'state': 'DONE'}}), flush=True)\n"
                "err = 'INVALID_ARGUMENT (code 400): Request contains an invalid argument.'\n"
                "print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'ERROR', 'error': err}}), flush=True)\n"
                "sys.stderr.write('error: ' + err + '\\n')\n"
                f"sys.stderr.write('AGY_ERROR {{\"error_id\":\"{err_id}\",\"retryable\":false,\"short_error\":\"INVALID_ARGUMENT (code 400): Request contains an invalid argument.\"}}\\n')\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            ctx = BridgeContext(
                profile=None, workspace_name="ws", default_workdir=root, workdir=root, state_dir=root,
                history_path=root / "history.jsonl", session_path=root / "sid", sessions_dir=root / "sessions",
                model="gemini-4-neon", effort="", timeout=15, backend_cmd=[sys.executable, str(fake_cli)],
                skip_permissions=True, options={"harness_id": "agy", "harness_label": "Antigravity"},
            )
            events, waited = [], []
            cancel = threading.Event()
            orig_wait = cancel.wait

            def spy_wait(timeout=None):
                waited.append(timeout)
                return orig_wait(0.01)

            request = SimpleNamespace(
                context=ctx, prompt="hi", session_id=None, instructions="", publish=lambda *a, **kw: None,
                inputs=SimpleNamespace(run_id="00000000-0000-4000-8000-000000000041", attachments=(),
                                       cancel_event=cancel, progress=lambda *a, **kw: None),
                observers=SimpleNamespace(control=lambda c: None, session=lambda s: None, process=lambda p: None,
                                          verified_reply=lambda r: None),
                emit=lambda name, data, cb=None: events.append((name, data)),
            )
            with mock.patch.object(cancel, "wait", side_effect=spy_wait), \
                    self.assertLogs("covey.backends.agy.bridge", logging.WARNING) as logged:
                res = agy_bridge.run_stream(request, [sys.executable, str(fake_cli)], "hi\n", os.environ.copy())

            self.assertTrue(res.is_error)
            self.assertEqual(res.outcome.error_code, "root_failed")
            self.assertEqual(waited, [1.5])
            failure = [d for k, d in events if k == "backend_failure"][-1]
            self.assertEqual(failure.get("lost_retries"), 1)
            log_text = "\n".join(logged.output)
            self.assertIn("agy lost midway (bare_400)", log_text)
            self.assertIn("lost_retries=1/1", log_text)
            self.assertIn("backoff=1.5s", log_text)
            self.assertIn("agy turn failed after lost_retries=1", log_text)

    def test_agy_refusing_its_effort_before_reading_a_prompt_larger_than_a_pipe_says_why_and_is_retried_once(self):
        """FEAT-026 (e3e9964a0): agy refusing effort before reading >pipe prompt retains exit code & stderr,
        retries once before conversation starts, and fails as model_unavailable on a second refusal."""
        from covey.backends.agy import bridge as agy_bridge

        prompt = "长" * 40000  # 120 KB in UTF-8: larger than a pipe buffer.
        with mock.patch.object(agy_bridge, "MAP_RETRY_DELAY", 0.01):
            result, events, _replies, _sessions, _record = self.run_agy("model-gone-unread", prompt=prompt)
        self.assertEqual((result.is_error, result.outcome.error_code), (True, "model_unavailable"))
        self.assertIn("invalid model selection", result.backend_said)
        failure = [d for k, d in events if k == "backend_failure"][-1]
        self.assertEqual((failure["code"], failure["exit_code"]), ("model_unavailable", 1))
        self.assertIn("--effort is not supported", "\n".join(failure["stderr"]))
        self.assertNotIn("exception", failure)
        retries = [d["id"] for k, d in events if k == "progress_note" and d.get("id", "").startswith("agy-model-map")]
        self.assertEqual(retries, ["agy-model-map-1"])

        with mock.patch.object(agy_bridge, "MAP_RETRY_DELAY", 0.01):
            result, events, _replies, _sessions, record = self.run_agy("effort-flaky", prompt=prompt)
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(json.loads(record["stdin"])["message"]["content"], prompt)
        self.assertNotIn("backend_failure", [k for k, _d in events])

    def test_an_effort_refused_is_retried_only_before_the_conversation_began(self):
        """FEAT-026 (e3e9964a0): UNSTARTED_MODEL_MAP_RE retries effort/model refusal only before conversation began."""
        from covey.backends.agy.bridge import is_transient_model_map

        refused = 'error: invalid model selection (--model "gemini-4-neon" --effort "xhigh"): --effort is not supported'
        for words, before, after in (
            (refused, True, False),
            ("--effort is not supported by this model", True, False),
            ('invalid model selection (--model "gemini-4-neon")', True, False),
            ("unknown model key MODEL_PLACEHOLDER_M26", True, True),
            ("Failed to resolve model flag gemini-4-neon", True, True),
            ("PRIVATE_DETAIL internal", False, False),
            ("", False, False),
        ):
            with self.subTest(words=words):
                self.assertEqual((is_transient_model_map(words, False), is_transient_model_map(words, True)),
                                 (before, after))

    def test_a_turn_an_exception_ended_logs_it_and_its_failure_names_it(self):
        """FEAT-026 (e3e9964a0 + 99e34657e): exception ending a turn is logged with sanitized reason + traceback
        and emits exception/errno on backend_failure."""
        ctx = dataclasses.replace(self.ctx, backend_cmd=[str(self.root / "no-such-agy")])
        with self.assertLogs("covey.backends.agy.bridge", logging.WARNING) as logged:
            result, events, *_rest = self.run_agy("ok", ctx=ctx)
        self.assertEqual(result.outcome.error_code, "process_exit")
        failure = [d for k, d in events if k == "backend_failure"][-1]
        self.assertEqual((failure["exception"], failure["errno"]), ("FileNotFoundError", 2))
        self.assertIn("agy turn ended by FileNotFoundError: [Errno 2] No such file or directory", logged.output[0])
        self.assertIn("no-such-agy'; its stderr: (nothing)", logged.output[0])
        self.assertIn("in stream_subprocess_lines", logged.output[0])

    def test_a_retry_that_fails_to_start_says_its_own_failure_not_the_refusal_before_it(self):
        """FEAT-026 (99e34657e): rc and stderr are reset before each retry launch and secrets are redacted in logs."""
        from covey.backends.agy import bridge as agy_bridge

        launches, launch = [], agy_bridge.stream_subprocess_lines
        missing = "/x/agy?token=FAKE_SECRET_123"

        def second_fails(argv, **kwargs):
            launches.append(argv)
            if len(launches) == 2:
                raise FileNotFoundError(errno.ENOENT, "No such file or directory", missing)
            return launch(argv, **kwargs)

        with mock.patch.object(agy_bridge, "MAP_RETRY_DELAY", 0.01), \
                mock.patch.object(agy_bridge, "stream_subprocess_lines", side_effect=second_fails), \
                self.assertLogs("covey.backends.agy.bridge", logging.WARNING) as logged:
            result, events, *_rest = self.run_agy("model-gone-unread")
        self.assertEqual(len(launches), 2)
        self.assertEqual(result.outcome.error_code, "process_exit")
        failure = [d for k, d in events if k == "backend_failure"][-1]
        self.assertEqual((failure["code"], failure["exception"], failure["errno"], failure["stderr"]),
                         ("process_exit", "FileNotFoundError", 2, []))
        self.assertNotIn("exit_code", failure)
        self.assertNotIn("invalid model selection", result.backend_said)
        self.assertIn("its stderr: (nothing)", logged.output[0])
        self.assertNotIn("FAKE_SECRET_123", logged.output[0])

    def test_a_reply_agy_took_for_whole_though_its_stream_was_cut_off_is_no_completed_turn(self):
        """FEAT-026 (2ef17dea7 + f2cc79740): replay real agy_probe captures; error_block/eof fail as STREAM_TRUNCATED
        only when exit code is 0, while rst/finish_safety/idle_comment complete normally."""
        from covey.backends.agy.bridge import STREAM_TRUNCATED, lost_midway, outcome

        running, stopped = threading.Event(), threading.Event()
        stopped.set()
        for name in ("error_block", "eof"):
            with self.subTest(name=name):
                rows = self.replay_probe(name)
                self.assertEqual((rows.result["status"], rows.result["response"]), ("SUCCESS", "接下来开始写文件。\n"))
                self.assertTrue(rows.truncated)
                self.assertEqual(outcome(rows, 0, "", running), ("failed", STREAM_TRUNCATED))
                self.assertEqual(outcome(rows, 0, "", stopped), ("cancelled", "cancelled"))
                self.assertEqual(outcome(rows, 3, "", running), ("failed", "root_failed"))
                self.assertEqual(lost_midway(rows, ""), "")
        for name in ("rst", "finish_safety", "idle_comment"):
            with self.subTest(name=name):
                rows = self.replay_probe(name)
                self.assertFalse(rows.truncated)
                self.assertEqual(outcome(rows, 0, "", running), ("completed", ""))
                self.assertEqual(lost_midway(rows, ""), "")

    def test_only_the_roots_last_reply_ended_with_no_tokens_and_no_tool_after_it_is_cut_off(self):
        """FEAT-026 (2ef17dea7 + f2cc79740): StreamRows.truncated edge cases including malformed step_type overwrite."""
        from covey.backends.agy.bridge import StreamRows

        nothing = {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 0}
        spent = {"input_tokens": 10, "output_tokens": 5, "thinking_tokens": 0, "cache_read_tokens": 0, "total_tokens": 15}
        other = "99999999-2222-4333-8444-555555555555"

        def reply(index, usage, state="DONE", **fields):
            return {"step_index": index, "step_type": "agent_response", "state": state, "text_delta": "好",
                    **({"usage": usage} if usage is not None else {}), **fields}

        def tool(index, kind="tool"):
            return {"step_index": index, "step_type": kind, "state": "DONE", "tool_name": "run_command"}

        user = {"step_index": 0, "step_type": "user_input", "state": "DONE"}
        cases = {
            "cut off after tool rounds": ([user, reply(1, spent), tool(2), reply(3, spent), tool(4), reply(5, nothing)],
                                          spent, True),
            "cut off at its only request": ([user, reply(1, nothing)], nothing, True),
            "whole": ([user, reply(1, spent)], spent, False),
            "whole after one cut off": ([user, reply(1, nothing), tool(2), reply(3, spent)], spent, False),
            "a tool after it": ([user, reply(1, nothing), tool(2)], spent, False),
            "a subagent sent after it": ([user, reply(1, nothing), tool(2, "subagent")], spent, False),
            "a subagent's own reply with none": ([user, reply(1, spent), reply(2, nothing, conversation_id=other)],
                                                 spent, False),
            "a subagent's own reply with its tokens": ([user, reply(1, nothing), reply(2, spent, conversation_id=other)],
                                                       spent, True),
            "ended in an error": ([user, reply(1, nothing, state="ERROR")], nothing, False),
            "not ended": ([user, reply(1, nothing, state="ACTIVE")], nothing, False),
            "no usage on its step, none in the result": ([user, reply(1, None)], nothing, True),
            "no usage on its step, the result's tokens": ([user, reply(1, None)], spent, False),
            "no usage anywhere": ([user, reply(1, None)], None, False),
            "its step said again without a type": ([user, reply(1, nothing), {"step_index": 1, "state": "DONE"}],
                                                   nothing, False),
        }
        for why, (steps, usage, cut) in cases.items():
            with self.subTest(why=why):
                rows = StreamRows(None, AntigravityEventAdapter(lambda *a: None), None)
                rows.on_line(json.dumps({"event": "init", "conversation_id": SID, "init": {}}))
                for step in steps:
                    rows.on_line(json.dumps({"event": "step_update", "step_update": {"conversation_id": SID, **step}}))
                self.assertFalse(rows.truncated)
                rows.on_line(json.dumps({"event": "result", "result": {
                    "conversation_id": SID, "status": "SUCCESS", "response": "好",
                    **({"usage": usage} if usage is not None else {})}}))
                self.assertFalse(rows.invalid)
                self.assertEqual(rows.truncated, cut)

    def test_a_reply_cut_off_goes_on_once_in_the_same_conversation_then_ends_the_turn_for_a_retry(self):
        """FEAT-026 (2ef17dea7 + f2cc79740): truncated reply resumes once in same conversation; second cut fails as
        server_fault with TRUNCATED_SAID; non-zero exit stays root_failed without resuming."""
        from covey.backends.agy.bridge import TRUNCATED_NOTE, TRUNCATED_RESUMED, TRUNCATED_SAID

        def run_all(scenario):
            os.environ["FAKE_AGY_SCENARIO"] = scenario
            all_path = self.root / "record.json.all"
            if all_path.exists():
                all_path.unlink()
            events = []
            res = self.backend.run(RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
                event=lambda kind, data, control: events.append((kind, data)),
                verified_reply=lambda _reply: None), inputs=RunInputs(threading.Event(), run_id=RUN)))
            runs = [json.loads(line) for line in all_path.read_text(encoding="utf-8").splitlines()]
            return res, events, runs

        with self.assertLogs("covey.backends.agy.bridge", logging.WARNING) as logged:
            result, events, runs = run_all("truncated")
        self.assertFalse(result.is_error, result.text)
        self.assertEqual((result.text, result.session_id), ("完成", SID))
        self.assertEqual(len(runs), 2)
        self.assertEqual(runs[1]["argv"][runs[1]["argv"].index("--conversation") + 1], SID)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertEqual(message, TRUNCATED_RESUMED)
        for words in ("被截断", "已经做完的仍然有效", "每次不超过约 300 行", "最后的回复要写完整的结论"):
            self.assertIn(words, message)
        notes = [(d.get("id"), d["text"]) for k, d in events if k == "progress_note"]
        self.assertIn(("agy-lost-1", TRUNCATED_NOTE), notes)
        self.assertTrue(any("先补齐核心交付物" in text for _id, text in notes), notes)
        self.assertIn(f"conversation {SID}, its step 3 ended DONE with no usage", "\n".join(logged.output))

        result, _events, runs = run_all("truncated-always")
        self.assertEqual(len(runs), 2)
        self.assertEqual((result.is_error, result.outcome.error_code), (True, "server_fault"))
        self.assertEqual(result.backend_said, TRUNCATED_SAID)

        result, _events, runs = run_all("truncated-exit")
        self.assertEqual(len(runs), 1)
        self.assertEqual((result.is_error, result.outcome.error_code), (True, "root_failed"))

    def test_a_supplement_that_came_as_a_reply_was_cut_off_goes_on_told_of_the_cut(self):
        """FEAT-026 (f2cc79740): a supplement arriving right as a truncated reply finishes continues with
        TRUNCATED_BEFORE prepended and without consuming a lost-request retry."""
        from covey.backends.agy.bridge import TRUNCATED_BEFORE

        os.environ["FAKE_AGY_SCENARIO"] = "truncated-steer"
        events, controls, tools = [], [], threading.Event()

        def event(kind, data, control):
            events.append((kind, data))
            if kind == "tool" and data.get("status") == "running":
                tools.set()

        done = {}
        request = RunRequest(self.ctx, "做个任务", callbacks=RunCallbacks(
            event=event, control=controls.append, verified_reply=lambda _reply: None),
            inputs=RunInputs(threading.Event(), run_id=RUN))
        with self.assertLogs("covey.backends.agy.bridge", logging.WARNING) as logged:
            worker = threading.Thread(target=lambda: done.update(result=self.backend.run(request)))
            worker.start()
            self.assertTrue(tools.wait(20))
            controls[0].steer("改成 B", "ev-1")
            (self.root / "record.json.go").write_text("")
            worker.join(40)
        result = done["result"]
        self.assertFalse(result.is_error, result.text)
        runs = [json.loads(line) for line in (self.root / "record.json.all").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(runs), 2)
        message = json.loads(runs[1]["stdin"])["message"]["content"]
        self.assertTrue(message.startswith(TRUNCATED_BEFORE + "用户补充（上一步做完后停下来读这条补充"), message)
        self.assertTrue(message.endswith("改成 B"), message)
        self.assertIn("里面要调的工具一个都没有执行", message)
        self.assertIn("going on with the supplement", "\n".join(logged.output))
        self.assertNotIn("agy-lost-1", [d.get("id") for k, d in events if k == "progress_note"])
        self.assertIn(("steer_read", {"event_id": "ev-1"}), events)

    def test_detach_guidance_is_local_and_ordinary_only(self):
        from covey.core.harness import CONSULT, LEAD, TOOL_LIMIT
        notes = "".join(self.backend.prompt_notes(self.ctx))
        for word in ("限定目录", "超时", "start_new_session=True", "DEVNULL", "STDOUT", "PID", "日志"):
            self.assertIn(word, notes)
        for mode in (LEAD, CONSULT):
            ctx = dataclasses.replace(self.ctx, options={TOOL_LIMIT: mode})
            self.assertNotIn("start_new_session", "".join(self.backend.prompt_notes(ctx)))

    def test_agys_rules_ask_for_a_large_file_in_parts_only_for_ordinary_topic_turns(self):
        """FEAT-026 (2ef17dea7 + f2cc79740): WRITE_IN_PARTS is injected only on ordinary topic turns, never on
        butler, lead/steward, consult, proxy, read/look, council guest, or remote read-only turns."""
        from covey.backends.agy.bridge import WRITE_IN_PARTS
        from covey.core.harness import CONSULT, LEAD, LOOK, PROXY, READ, TOOL_LIMIT

        self.assertIn(WRITE_IN_PARTS, self.backend.prompt_notes(self.ctx))
        self.assertIn("超过约 300 行或 20 KB 的文件，先写骨架，再分几次追加或编辑", WRITE_IN_PARTS)
        for name, extra in (
            ("lead", {TOOL_LIMIT: LEAD}),
            ("consult", {TOOL_LIMIT: CONSULT}),
            ("proxy", {TOOL_LIMIT: PROXY}),
            ("read", {TOOL_LIMIT: READ}),
            ("look", {TOOL_LIMIT: LOOK}),
            ("butler_mcp", {"mcp_config": {"mcpServers": {"bridge": {}}}}),
            ("butler_compact", {"compact_instructions": "keep"}),
            ("coordinator_flag", {"coordinator": True}),
            ("council_guest", {"council_read_only": True}),
        ):
            with self.subTest(role=name):
                ctx = dataclasses.replace(self.ctx, options={**self.ctx.options, **extra})
                self.assertNotIn(WRITE_IN_PARTS, self.backend.prompt_notes(ctx))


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
            with self.subTest(raises=raises), self.assertLogs("covey.backends.agy.bridge", "WARNING") as logs:
                result, events, replies, _sessions, _record = self.hooked(self.hook("after-steps", raises=raises))
                if not raises:
                    logging.getLogger("covey.backends.agy.bridge").warning("none")  # assertLogs wants one.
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


class AgyCacheAndSummaryTests(unittest.TestCase):
    CONVERSATION = "0d6c1f9e-1b2a-4c3d-8e9f-0a1b2c3d4e5f"

    def test_private_home_name_stays_stable_across_ephemeral_account_homes(self):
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
            self.assertTrue((acc1 / ".gemini" / "antigravity-cli").is_dir())

    def test_tool_summary_and_schedule_words(self):
        import sqlite3
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / CONVERSATIONS).mkdir(parents=True)
            db = sqlite3.connect(home / CONVERSATIONS / f"{self.CONVERSATION}.db")
            db.execute("CREATE TABLE steps (idx integer PRIMARY KEY, step_type integer, step_payload blob)")
            call = {"CommandLine": "make test", "WaitMsBeforeAsync": 5000, "toolSummary": "跑单测"}
            db.execute("INSERT INTO steps VALUES (6, 132, ?)", (b"\x1a" + json.dumps(call, ensure_ascii=False).encode(),))
            db.commit()
            db.close()
            adapter = AntigravityEventAdapter(lambda *a: None)
            adapter.home, adapter.conversation = str(home), self.CONVERSATION
            adapter.accept({"event": "step_update", "step_update": {
                "step_index": 6, "state": "DONE", "step_type": "tool", "tool_name": "run_command",
                "tool_info": {"name": "run_command", "parameters": {"CommandLine": "make test"}}}}, 1.0)
            adapter.accept({"event": "step_update", "step_update": {
                "step_index": 7, "state": "ACTIVE", "step_type": "tool", "tool_name": "schedule",
                "tool_info": {"name": "schedule", "parameters": {"DurationSeconds": 180, "Prompt": "查看结果"}}}}, 2.0)
            self.assertEqual(adapter.tools["step-6"]["detail"], "跑单测 · make test")
            self.assertEqual((adapter.tools["step-7"]["name"], adapter.tools["step-7"]["detail"]),
                             ("定时等待", "查看结果（3 分钟后）"))

    def test_eligibility_check_location_error_classifies_as_region_blocked(self):
        from types import SimpleNamespace
        from covey.backends.agy.bridge import error_code, outcome
        stderr = (
            "error: Eligibility check failed: Your current account is not eligible for "
            "Antigravity, because it is not currently available in your location.\n"
        )
        self.assertEqual(error_code(stderr), "region_blocked")
        rows = SimpleNamespace(invalid=False, sid="conv-123", result={"status": "ERROR", "error": ""})
        self.assertEqual(outcome(rows, 1, stderr, None), ("failed", "region_blocked"))

    def test_auto_compact_override_env_priority_scope_and_capabilities(self):
        from covey.backends.agy import bridge as agy_bridge
        from covey.core.harness import BridgeContext, CONSULT, TOOL_LIMIT

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            state = root / "state"
            state.mkdir()

            def mk_ctx(*, topic_id="", device="", remote_workdir="", options=None):
                return BridgeContext(
                    profile=None, workspace_name="ws", default_workdir=root, workdir=root,
                    state_dir=state, history_path=state / "history.jsonl", session_path=state / "session_id",
                    sessions_dir=state / "sessions", model="", effort="", timeout=30,
                    backend_cmd=["agy"], skip_permissions=True, options=dict(options or {}),
                    topic_id=topic_id, device=device, remote_workdir=remote_workdir,
                )

            ctx = mk_ctx(topic_id="t-compact")
            dev_ctx = mk_ctx(device="mac-mini", remote_workdir="/tmp/work")
            consult_ctx = mk_ctx(options={TOOL_LIMIT: CONSULT})
            guest_ctx = mk_ctx(options={"council_read_only": True})
            backend = agy_bridge.AntigravityBackend()

            saved = {k: os.environ.get(k) for k in (agy_bridge.AUTO_COMPACT_ENV, agy_bridge.AGY_AUTO_COMPACT_ENV)}
            try:
                os.environ.pop(agy_bridge.AUTO_COMPACT_ENV, None)
                os.environ.pop(agy_bridge.AGY_AUTO_COMPACT_ENV, None)

                # Default: 400000 injected on local PrivateHome, device passthrough, and account switch;
                # never injected on one-shot consult / council_guest / handoff / judge paths.
                self.assertTrue(backend.capabilities(ctx).auto_compaction)
                self.assertTrue(backend.capabilities(dev_ctx).auto_compaction)

                homes = agy_bridge.Homes(ctx, rules="", conversation="")
                try:
                    local_env = homes.env({"HOME": str(home), "PATH": "/usr/bin"})
                    self.assertEqual(local_env.get(agy_bridge.AGY_AUTO_COMPACT_ENV), "400000")
                    switched_env, note = homes.switched(({"HOME": str(home)}, "switched"))
                    self.assertEqual(note, "switched")
                    self.assertEqual(switched_env.get(agy_bridge.AGY_AUTO_COMPACT_ENV), "400000")
                finally:
                    homes.close()

                dev_homes = agy_bridge.Homes(dev_ctx, rules="", conversation="")
                try:
                    dev_env = dev_homes.env({"PWD": "/tmp/work"})
                    self.assertEqual(dev_env.get(agy_bridge.AGY_AUTO_COMPACT_ENV), "400000")
                finally:
                    dev_homes.close()

                # One-shot consult / council guest / backend.environment() do not get auto-compact injection.
                self.assertNotIn(agy_bridge.AGY_AUTO_COMPACT_ENV, backend.environment(ctx))
                consult_homes = agy_bridge.Homes(consult_ctx, rules="", conversation="")
                try:
                    self.assertNotIn(agy_bridge.AGY_AUTO_COMPACT_ENV, consult_homes.env({"HOME": str(home)}))
                finally:
                    consult_homes.close()
                guest_homes = agy_bridge.Homes(guest_ctx, rules="", conversation="")
                try:
                    self.assertNotIn(agy_bridge.AGY_AUTO_COMPACT_ENV, guest_homes.env({"HOME": str(home)}))
                finally:
                    guest_homes.close()

                # Explicit AGY_CLI_AUTO_COMPACT_OVERRIDE in target env takes precedence over COVEY_AGY_AUTO_COMPACT_TOKENS.
                explicit_env = agy_bridge.with_auto_compact_env({"HOME": str(home), agy_bridge.AGY_AUTO_COMPACT_ENV: "80%"})
                self.assertEqual(explicit_env[agy_bridge.AGY_AUTO_COMPACT_ENV], "80%")

                # COVEY_AGY_AUTO_COMPACT_TOKENS=0 disables injection and turns off auto_compaction capability.
                os.environ[agy_bridge.AUTO_COMPACT_ENV] = "0"
                self.assertFalse(backend.capabilities(ctx).auto_compaction)
                self.assertNotIn(agy_bridge.AGY_AUTO_COMPACT_ENV, agy_bridge.with_auto_compact_env({"HOME": str(home)}))

                # Even when COVEY_AGY_AUTO_COMPACT_TOKENS=0, an explicit AGY_CLI_AUTO_COMPACT_OVERRIDE stays active.
                os.environ[agy_bridge.AGY_AUTO_COMPACT_ENV] = "500K"
                self.assertTrue(backend.capabilities(ctx).auto_compaction)
                self.assertEqual(
                    agy_bridge.with_auto_compact_env({"HOME": str(home), agy_bridge.AGY_AUTO_COMPACT_ENV: "500K"})[
                        agy_bridge.AGY_AUTO_COMPACT_ENV
                    ],
                    "500K",
                )
            finally:
                for k, v in saved.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v

    def test_checkpoint_step_renders_context_compaction_without_overwriting_context_tokens(self):
        from covey.backends.agy.bridge import AntigravityEventAdapter

        events = []
        adapter = AntigravityEventAdapter(lambda kind, payload: events.append((kind, payload)),
                                          model="gemini-4-hydrogen-low")
        adapter.accept({"event": "step_update", "step_update": {
            "step_index": 1, "state": "DONE", "step_type": "agent_response", "text_delta": "ACK1",
            "usage": {"input_tokens": 71_184, "output_tokens": 35, "cache_read_tokens": 0},
        }}, 1.0)
        self.assertEqual(adapter.context_extra.get("context_tokens"), 71_219)

        adapter.accept({"event": "step_update", "step_update": {
            "step_index": 3, "state": "ACTIVE", "step_type": "checkpoint",
        }}, 2.0)
        self.assertEqual(adapter.tools["step-3"]["name"], "context_compaction")
        self.assertEqual(adapter.tools["step-3"]["status"], "running")

        adapter.accept({"event": "step_update", "step_update": {
            "step_index": 3, "state": "DONE", "step_type": "checkpoint", "duration_seconds": 4.2,
            "usage": {"input_tokens": 69_063, "output_tokens": 624, "cache_read_tokens": 71_185},
        }}, 6.2)
        self.assertEqual(adapter.tools["step-3"]["status"], "done")
        self.assertIn("624", adapter.tools["step-3"]["detail"])
        # Compaction's own request usage counts toward turn totals but does not clobber context_tokens.
        self.assertEqual(adapter.context_extra.get("context_tokens"), 71_219)

        adapter.accept({"event": "step_update", "step_update": {
            "step_index": 4, "state": "DONE", "step_type": "agent_response", "text_delta": "ACK2",
            "usage": {"input_tokens": 43_443, "output_tokens": 23, "cache_read_tokens": 0},
        }}, 8.0)
        self.assertEqual(adapter.context_extra.get("context_tokens"), 43_466)

    def test_authentication_error_recognized_with_or_without_sid_and_gives_relogin_words(self):
        from types import SimpleNamespace
        from covey.backends.agy import bridge as agy_bridge

        stderr = "Error: authentication required. Run 'agy' to log in, then retry.\n"
        stopped = threading.Event()
        for sid, result in (
            (None, None),
            ("055a398f-db14-4c5f-abbb-1bf03f8120a7", None),
            ("055a398f-db14-4c5f-abbb-1bf03f8120a7", {"status": "ERROR", "error": ""}),
            ("055a398f-db14-4c5f-abbb-1bf03f8120a7", {"status": "ERROR", "error": "authentication failed or timed out"}),
        ):
            with self.subTest(sid=sid, result=result):
                rows = SimpleNamespace(sid=sid, result=result, invalid=False, kinds={})
                self.assertEqual(agy_bridge.outcome(rows, 1, stderr, stopped), ("failed", "authentication_error"))
                adapter = SimpleNamespace(steps=SimpleNamespace(steps={}))
                self.assertFalse(agy_bridge._can_startup_retry(rows, adapter, "failed", "authentication_error", stderr))
        ctx = SimpleNamespace(model="gemini-4-neon")
        words = agy_bridge.failure_words(ctx, "authentication_error", stderr, None, 0.0)
        self.assertEqual(words, agy_bridge.NOT_LOGGED_IN)
        self.assertIn("agy", words)

    def test_agy_model_map_retry_goes_on_in_the_conversation_the_failed_process_opened(self):
        from types import SimpleNamespace
        from covey.backends.agy import bridge as agy_bridge
        from covey.core.harness import BridgeContext

        sid = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = root / "agy-calls.jsonl"
            fake_cli = root / "fake_agy_resume.py"
            fake_cli.write_text(
                "import json, os, sys\n"
                f"p = {str(calls)!r}\n"
                "n = len(open(p).read().splitlines()) if os.path.exists(p) else 0\n"
                "open(p, 'a').write(json.dumps({'argv': sys.argv[1:], 'stdin': sys.stdin.read()}) + '\\n')\n"
                "opened = ['055a398f-db14-4c5f-abbb-1bf03f8120a7', '9b1c2d3e-0f4a-4b5c-8d6e-7f8091a2b3c4'][min(n, 1)]\n"
                "conv = sys.argv[sys.argv.index('--conversation') + 1] if '--conversation' in sys.argv else opened\n"
                "print(json.dumps({'event': 'init', 'conversation_id': conv, 'init': {'cwd': '.', 'tools': []}}), flush=True)\n"
                "if n == 0:\n"
                "    print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 0, 'step_type': 'user_input', 'state': 'DONE'}}), flush=True)\n"
                "    sys.stderr.write('error: unknown model key MODEL_PLACEHOLDER_M26\\n')\n"
                "    sys.exit(1)\n"
                "print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'SUCCESS', 'response': '接着做完了', 'error': ''}}), flush=True)\n",
                encoding="utf-8",
            )
            ctx = BridgeContext(
                profile=None, workspace_name="ws", default_workdir=root, workdir=root, state_dir=root,
                history_path=root / "history.jsonl", session_path=root / "sid", sessions_dir=root / "sessions",
                model="gemini-3.1-pro", effort="", timeout=15, backend_cmd=[sys.executable, str(fake_cli)],
                skip_permissions=True, options={"harness_id": "agy", "harness_label": "Antigravity"},
            )
            request = SimpleNamespace(
                context=ctx, prompt="hi", session_id=None, instructions="", publish=lambda *a, **kw: None,
                inputs=SimpleNamespace(run_id="00000000-0000-4000-8000-000000000011", attachments=(),
                                       cancel_event=threading.Event(), progress=lambda *a, **kw: None),
                observers=SimpleNamespace(control=lambda c: None, session=lambda s: None, process=lambda p: None,
                                          verified_reply=lambda r: None),
                emit=lambda name, data, cb=None: None,
            )
            with mock.patch.object(agy_bridge, "MAP_RETRY_DELAY", 0.01), \
                    mock.patch.object(agy_bridge, "StreamRows", wraps=agy_bridge.StreamRows) as rows_cls:
                res = agy_bridge.run_stream(request, [sys.executable, str(fake_cli)], "hi\n", os.environ.copy())

            first, second = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
            self.assertNotIn("--conversation", first["argv"])
            self.assertEqual(second["argv"][second["argv"].index("--conversation") + 1], sid)
            self.assertIn("没找到模型映射", second["stdin"])
            self.assertFalse(res.is_error, res.text)
            self.assertEqual((res.text, res.session_id), ("接着做完了", sid))
            retried = rows_cls.call_args_list[-1]
            self.assertEqual((retried.args[2], retried.kwargs.get("resumed")), (sid, True))

    def test_agy_native_run_and_catalog_probe_strip_leaked_gateway_relay_env(self):
        import contextlib
        from types import SimpleNamespace
        from covey.backends.agy import bridge as agy_bridge
        from covey.core.harness import BridgeContext

        leaked = {name: "http://127.0.0.1:19999" for name in agy_bridge._NATIVE_STRIP_ENV}
        seen_turn = []
        seen_probe = []

        @contextlib.contextmanager
        def fake_ext(ctx, env, *, run_id=""):
            seen_turn.append(dict(env))
            yield env, None

        def fake_sub_run(argv, **kwargs):
            seen_probe.append(dict(kwargs.get("env") or {}))
            return SimpleNamespace(returncode=0, stdout="gemini-4-neon\tGemini 4 Neon\n", stderr="")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = BridgeContext(
                profile=None, workspace_name="ws", default_workdir=root, workdir=root, state_dir=root,
                history_path=root / "history.jsonl", session_path=root / "sid", sessions_dir=root / "sessions",
                model="gemini-4-neon", effort="", timeout=15, backend_cmd=["agy"],
                skip_permissions=True, options={},
            )
            backend = agy_bridge.AntigravityBackend()
            with mock.patch.object(backend, "environment", return_value={"BASE": "1", "HOME": str(root), **leaked}), \
                    mock.patch.object(agy_bridge.agy_home, "signed_in", return_value=True), \
                    mock.patch.object(agy_bridge.subprocess, "run", side_effect=fake_sub_run):
                backend.refresh_model_catalog(ctx)
            self.assertEqual(len(seen_probe), 1)
            for key in agy_bridge._NATIVE_STRIP_ENV:
                self.assertNotIn(key, seen_probe[0])

            from covey.core.harness import RunInputs, RunRequest
            request = RunRequest(
                context=ctx, prompt="hi", session_id=None, instructions="",
                inputs=RunInputs(threading.Event(), run_id="r1"),
            )
            with mock.patch.object(backend, "environment", return_value={"BASE": "1", "HOME": str(root), **leaked}), \
                    mock.patch.object(agy_bridge, "extension_turn", side_effect=fake_ext), \
                    mock.patch.object(agy_bridge, "run_stream", return_value=SimpleNamespace(session_id=None)):
                backend.run(request)
            self.assertEqual(seen_turn, [{"BASE": "1", "HOME": str(root)}])

    def test_agy_midway_bare_400_resumes_once_without_rerunning_side_effect_and_stops_on_second_400(self):
        from types import SimpleNamespace
        from covey.backends.agy import bridge as agy_bridge
        from covey.core.harness import BridgeContext

        sid = "6105fd4f-a282-440a-954d-0e9139635948"
        err_id = f"{sid}-3017"
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls = root / "agy-400-calls.jsonl"
            side_effect = root / "side-effect.log"
            fake_cli = root / "fake_agy_400.py"
            fake_cli.write_text(
                "import json, os, sys\n"
                f"p, se = {str(calls)!r}, {str(side_effect)!r}\n"
                "mode = os.environ['FAKE_MODE']\n"
                "n = len(open(p).read().splitlines()) if os.path.exists(p) else 0\n"
                "open(p, 'a').write(json.dumps({'argv': sys.argv[1:], 'stdin': sys.stdin.read()}) + '\\n')\n"
                f"conv = sys.argv[sys.argv.index('--conversation') + 1] if '--conversation' in sys.argv else {sid!r}\n"
                "print(json.dumps({'event': 'init', 'conversation_id': conv, 'init': {'cwd': '.', 'tools': []}}), flush=True)\n"
                "if n == 0:\n"
                "    open(se, 'a').write('ran-once\\n')\n"
                "    print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 0, 'step_type': 'user_input', 'state': 'DONE'}}), flush=True)\n"
                "    print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 1, 'step_type': 'tool', 'tool_name': 'run_command', 'state': 'DONE', 'tool_info': {'name': 'run_command', 'parameters': {'CommandLine': 'echo done'}}}}), flush=True)\n"
                "    if mode == 'reasoned':\n"
                "        err = 'INVALID_ARGUMENT (code 400): Unsupported mime_type video/mp4'\n"
                "        print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'ERROR', 'error': err}}), flush=True)\n"
                "        sys.stderr.write('error: ' + err + '\\n')\n"
                "    else:\n"
                "        err = 'INVALID_ARGUMENT (code 400): Request contains an invalid argument.'\n"
                "        print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'ERROR', 'error': err}}), flush=True)\n"
                "        sys.stderr.write('error: ' + err + '\\n')\n"
                f"        sys.stderr.write('AGY_ERROR {{\"error_id\":\"{err_id}\",\"retryable\":false,\"short_error\":\"INVALID_ARGUMENT (code 400): Request contains an invalid argument.\"}}\\n')\n"
                "    sys.exit(1)\n"
                "if mode == 'fail_twice':\n"
                "    err = 'INVALID_ARGUMENT (code 400): Request contains an invalid argument.'\n"
                "    print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'ERROR', 'error': err}}), flush=True)\n"
                "    sys.stderr.write('error: ' + err + '\\n')\n"
                f"    sys.stderr.write('AGY_ERROR {{\"error_id\":\"{err_id}\",\"retryable\":false,\"short_error\":\"INVALID_ARGUMENT (code 400): Request contains an invalid argument.\"}}\\n')\n"
                "    sys.exit(1)\n"
                "print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'SUCCESS', 'response': '续跑成功', 'error': ''}}), flush=True)\n",
                encoding="utf-8",
            )
            ctx = BridgeContext(
                profile=None, workspace_name="ws", default_workdir=root, workdir=root, state_dir=root,
                history_path=root / "history.jsonl", session_path=root / "sid", sessions_dir=root / "sessions",
                model="gemini-4-neon", effort="", timeout=15, backend_cmd=[sys.executable, str(fake_cli)],
                skip_permissions=True, options={"harness_id": "agy", "harness_label": "Antigravity"},
            )

            def run_case(mode):
                calls.unlink(missing_ok=True)
                side_effect.unlink(missing_ok=True)
                notes = []
                request = SimpleNamespace(
                    context=ctx, prompt="hi", session_id=None, instructions="", publish=lambda *a, **kw: None,
                    inputs=SimpleNamespace(run_id="00000000-0000-4000-8000-000000000040", attachments=(),
                                           cancel_event=threading.Event(), progress=lambda *a, **kw: None),
                    observers=SimpleNamespace(control=lambda c: None, session=lambda s: None, process=lambda p: None,
                                              verified_reply=lambda r: None),
                    emit=lambda name, data, cb=None: notes.append((name, data)),
                )
                env = {**os.environ, "FAKE_MODE": mode}
                return agy_bridge.run_stream(request, [sys.executable, str(fake_cli)], "hi\n", env), notes

            # 1) Bare 400 midway -> resumes same conversation once, never re-runs initial side-effect step.
            res, notes = run_case("recover")
            self.assertFalse(res.is_error, res.text)
            self.assertEqual((res.text, res.session_id), ("续跑成功", sid))
            self.assertEqual(side_effect.read_text(encoding="utf-8").splitlines(), ["ran-once"])
            first, second = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(second["argv"][second["argv"].index("--conversation") + 1], sid)
            self.assertIn("已经做完的仍然有效", second["stdin"])
            self.assertTrue(any(k == "progress_note" and "400" in str(d.get("text")) for k, d in notes))

            # 2) Second bare 400 -> ends as root_failed (never server_fault) with backend_error_id populated.
            res2, _ = run_case("fail_twice")
            self.assertTrue(res2.is_error)
            self.assertEqual(res2.outcome.error_code, "root_failed")
            self.assertEqual(res2.backend_error_id, err_id)
            self.assertEqual(len(calls.read_text(encoding="utf-8").splitlines()), 2)

            # 3) Reasoned 400 -> never retried even once.
            res3, _ = run_case("reasoned")
            self.assertTrue(res3.is_error)
            self.assertEqual(res3.outcome.error_code, "root_failed")
            self.assertEqual(len(calls.read_text(encoding="utf-8").splitlines()), 1)

    def test_fault_re_word_boundary_and_stderr_middle_cut_and_error_id_masking(self):
        from covey.app.runs import log_backend_failure
        from covey.backends.agy import bridge as agy_bridge

        # Gateway "Upstream error (400)" must NOT match "\bstream error" as server_fault.
        self.assertEqual(agy_bridge.error_code("Upstream error (400): Unsupported mime_type 'video/mp4'"), "")
        self.assertEqual(agy_bridge.error_code("stream error: connection reset"), "server_fault")

        # AGY_ERROR step 401/429 inside error_id must not trigger AUTH_RE or LIMIT_RE, and error_id is extracted.
        eid = "6105fd4f-a282-440a-954d-0e9139635948-401"
        long_mid = "x" * 600
        stderr = f'AGY_ERROR {{"short_error":"{long_mid}","retryable":false,"error_id":"{eid}"}}\n'
        self.assertFalse(agy_bridge.auth_failure(stderr))
        self.assertEqual(agy_bridge.error_id(stderr), eid)
        cut_lines = agy_bridge.stderr_lines(stderr)
        self.assertEqual(len(cut_lines), 1)
        self.assertIn("中间省略", cut_lines[0])
        self.assertIn(eid, cut_lines[0])
        self.assertIn('"retryable":false', cut_lines[0])

        logged = []
        log_backend_failure(logged.append, 9, {"status": "failed", "code": "root_failed", "stderr": [stderr.strip()]})
        self.assertTrue(any("中间省略" in line and eid in line for line in logged), logged)


class AgyNoteWatchTests(unittest.TestCase):
    """NoteWatch (backends/agy/transcript.py): notes held back behind a background command read from transcript."""

    def setUp(self):
        self.reset_watch()

    def reset_watch(self):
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
        with open(self.path, "a", encoding="utf-8") as file:
            file.write("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows) + tail)

    def stream(self, index, kind, state="DONE", **fields):
        self.adapter.accept({"event": "step_update", "step_update": {
            "conversation_id": SID, "step_index": index, "step_type": kind, "state": state, **fields}}, 1.0)

    def bash(self, index, state):
        self.stream(index, "tool", state, tool_name="run_command",
                    tool_info={"name": "run_command", "parameters": {"CommandLine": "sleep 600"}})

    def published(self):
        return [(data["id"], data["text"]) for kind, data in self.events if kind == "progress_note"]

    def blocked_turn(self, command, response, *, revisit=False, tool="run_command", kind="tool", sid=SID):
        from types import SimpleNamespace
        checkpoint = self.path.parent / "checkpoint.json"
        checkpoint.write_text(json.dumps({"revisit": {"minutes": 25}} if revisit else {}))
        self.rows.request = SimpleNamespace(inputs=RunInputs(threading.Event(), str(checkpoint)))
        for step in (dict(step_index=command - 2, step_type="user_input", state="DONE"),
                     dict(step_index=command, step_type=kind, state="ACTIVE", tool_name=tool, conversation_id=sid,
                          tool_info={"name": tool, "parameters": {"CommandLine": "sleep 60"}})):
            self.rows.on_line(json.dumps({"event": "step_update", "step_update": step}))
        return dict(self.note(response, "PRIVATE_ANSWER", calls=False),
                    created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()))

    def test_command_68_truncated_121_is_only_a_notice(self):
        row = self.blocked_turn(68, 121)
        self.write(dict(row, truncated_fields=["content"]))
        start = self.rows.last
        with mock.patch("time.monotonic", return_value=start + 4) as clock:
            self.watch.look()
            clock.return_value += 29.9
            self.watch.look()
            self.assertFalse(self.published())
            clock.return_value += 0.1
            with self.assertLogs("covey.backends.agy.transcript", level="WARNING") as logs:
                self.watch.look()
                self.watch.look()
            self.assertIn("command=68 response=121", logs.output[0])
        self.assertEqual(len(self.published()), 1)
        text = self.published()[0][1]
        self.assertIn("68", text)
        self.assertIn("30 秒", text)
        self.assertNotIn("回看", text)
        self.assertNotIn("PRIVATE_ANSWER", str(self.events))
        self.assertIsNone(self.rows.result)

    def test_command_471_requires_current_501_and_live_step(self):
        row = self.blocked_turn(471, 501, revisit=True)
        with mock.patch("time.monotonic", return_value=self.rows.last + 4) as clock:
            for old in (dict(row, step_index=468), dict(row, created_at="2020-01-01T00:00:00Z"),
                        dict(row, tool_calls=[{}]), dict(row, truncated_fields=["tool_calls"])):
                self.write(old)
                self.watch.look()
                clock.return_value += 40
                self.watch.look()
                self.assertNotIn("agy-blocked", dict(self.published()))
            self.write(row)
            self.watch.look()
            clock.return_value += 31
            self.watch.look()
            self.assertIn("自动回看尚未登记", dict(self.published())["agy-blocked"])
            self.assertIn("471", dict(self.published())["agy-blocked"])
            self.rows.on_line(json.dumps({"event": "result", "result": {"status": "SUCCESS"}}))
            self.watch.look()
            self.assertEqual([k for k, _ in self.published()].count("agy-blocked"), 1)

    def test_blocked_notice_suppressed_on_stop_result_subagent_and_new_activity(self):
        for case in ("stop", "result", "child", "agent", "slow", "new", "ended"):
            with self.subTest(case=case):
                self.reset_watch()
                row = self.blocked_turn(68, 121, kind="subagent" if case == "agent" else "tool",
                                        sid="other" if case == "child" else SID)
                if case != "slow":
                    self.write(row)
                with mock.patch("time.monotonic", return_value=self.rows.last + 4) as clock:
                    self.watch.look()
                    if case == "stop":
                        self.rows.request.inputs.cancel_event.set()
                    if case == "result":
                        self.rows.on_line(json.dumps({"event": "result", "result": {"status": "SUCCESS"}}))
                    if case == "new":
                        self.write(self.note(122, "还在继续"))
                    if case == "ended":
                        self.rows.track(dict(step_type="tool", step_index=68, state="DONE"))
                    clock.return_value += 35
                    self.watch.look()
                    self.assertNotIn("agy-blocked", dict(self.published()))

    def test_only_notes_after_what_the_stream_printed_go_out_and_the_streams_rows_add_nothing(self):
        self.stream(1, "agent_response", text_delta="先跑测试")
        self.bash(2, "ACTIVE")
        self.assertEqual(self.published(), [("step-1", "先跑测试")])
        self.write(self.note(1, "先跑测试"), {"step_index": 2, "type": "GENERIC", "status": "RUNNING", "content": "x"},
                   self.note(3, "测试还在跑，先看日志"), {"step_index": 4, "type": "GENERIC", "status": "DONE"},
                   self.note(5, "完成", calls=False), self.note(6, "还在写", status="RUNNING"), self.note(7, "  "),
                   tail='{"step_index": 8, "type": "PLANNER_RESPONSE"')
        self.watch.look()
        self.watch.look()
        self.assertEqual(self.published()[1:], [("step-3", "测试还在跑，先看日志")])
        self.write(tail=', "status": "DONE", "content": "再看一眼", "tool_calls": [{"name": "view_file"}]}\n')
        self.watch.look()
        self.assertEqual(self.published()[1:], [("step-3", "测试还在跑，先看日志"), ("step-8", "再看一眼")])
        before = len(self.events)
        self.bash(2, "DONE")
        self.stream(3, "agent_response", text_delta="测试还在跑，先看日志\n")
        self.bash(4, "ACTIVE")
        self.assertEqual(self.published()[1:], [("step-3", "测试还在跑，先看日志"), ("step-8", "再看一眼")])
        self.assertNotIn("测试还在跑，先看日志\n", [data.get("text") for kind, data in self.events[before:]])

    def test_a_note_held_from_the_stream_goes_first_and_the_next_process_starts_its_own(self):
        self.stream(1, "agent_response", text_delta="先说一句")
        self.write(self.note(1, "先说一句"), self.note(3, "后来的"))
        self.watch.look()
        self.assertEqual(self.published(), [("step-1", "先说一句"), ("step-3", "后来的")])
        self.adapter.stopped(2.0)
        self.write(self.note(5, "新进程里的"))
        self.watch.look()
        self.assertEqual(len(self.published()), 2)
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
        self.path.write_text(json.dumps(self.note(3, "第一句"), ensure_ascii=False) + "\n", encoding="utf-8")
        self.watch.look()
        self.write(self.note(5, "第三句"))
        self.watch.look()
        self.assertEqual(self.published(), [("step-3", "第一句"), ("step-4", "第二句"), ("step-5", "第三句")])

    def test_it_reads_only_while_the_stream_is_quiet_with_a_step_under_way_and_never_on_a_device(self):
        from covey.backends.agy import transcript as agy_transcript
        now = time.monotonic()
        self.rows.last = now - agy_transcript.QUIET - 1
        self.assertFalse(self.watch.held(now))
        self.rows.track({"conversation_id": SID, "step_index": 2, "step_type": "tool", "state": "ACTIVE"})
        self.assertTrue(self.watch.held(now))
        self.rows.last = now
        self.assertFalse(self.watch.held(now))
        self.rows.last, self.rows.result = now - agy_transcript.QUIET - 1, {"status": "SUCCESS"}
        self.assertFalse(self.watch.held(now))
        self.adapter.home = None
        self.assertIsNone(self.watch.start().thread)
        self.watch.stop()

    def test_background_command_stream_end_to_end_publishes_early_note_before_stream_unblocks(self):
        from covey.backends.agy import transcript as agy_transcript
        from covey.backends.agy.bridge import AntigravityBackend
        from covey.core.harness import BridgeContext, RunCallbacks, RunInputs, RunRequest

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = root / "home"
            home.mkdir()
            record_file = root / "record.json"
            go = Path(str(record_file) + ".go")
            events = []

            def event(kind, data, control):
                events.append((kind, data))
                if kind == "progress_note" and data.get("id") == "step-3":
                    go.touch()

            ctx = BridgeContext(
                profile=None, workspace_name="ws", default_workdir=root, workdir=root, state_dir=root / "state",
                history_path=root / "history.jsonl", session_path=root / "sid", sessions_dir=root / "sessions",
                model="", effort="", timeout=15,
                backend_cmd=[sys.executable, str(Path(__file__).parent / "fixtures" / "harness" / "agy_stream.py")],
                skip_permissions=True, options={},
            )
            env_patch = {
                "HOME": str(home),
                "FAKE_AGY_RECORD": str(record_file),
                "FAKE_AGY_SCENARIO": "background",
                "FAKE_AGY_TEXT": "完成",
            }
            with mock.patch.dict(os.environ, env_patch), \
                    mock.patch.object(agy_transcript, "BLOCKED_SECONDS", 0, create=True), \
                    mock.patch.object(agy_transcript, "QUIET", 0.2), \
                    mock.patch.object(agy_transcript, "LOOK", 0.05):
                result = AntigravityBackend().run(RunRequest(
                    ctx, "做个任务",
                    callbacks=RunCallbacks(event=event, verified_reply=lambda reply: None),
                    inputs=RunInputs(threading.Event(), run_id="00000000-0000-4000-8000-000000000055"),
                ))
            self.assertFalse(result.is_error, result.text)
            self.assertEqual(result.text, "完成")
            notes = [(data["id"], data["text"]) for kind, data in events if kind == "progress_note"]
            self.assertEqual([n for n in notes if n[0] != "agy-blocked"],
                             [("step-1", "先看一下目录"), ("step-3", "后台还在跑，先看日志")])
            self.assertEqual([k for k, _ in notes].count("agy-blocked"), 1)
            order = [(kind, data["id"], data.get("status")) for kind, data in events if kind in ("progress_note", "tool")]
            self.assertLess(order.index(("progress_note", "step-3", None)), order.index(("tool", "step-2", "done")))
            self.assertFalse([t for t in threading.enumerate() if t.name == agy_transcript.NoteWatch.name])


class PicoPluginAutoSkipTests(unittest.TestCase):
    def _setup_home(self, root: Path) -> Path:
        home = root / "real_home"
        plugins = home / ".gemini" / "config" / "plugins"
        (plugins / "pico-general-agentic-tools").mkdir(parents=True)
        (plugins / "custom-other-plugin").mkdir(parents=True)
        return home

    def test_ordinary_workspace_skips_pico_plugins_and_keeps_other_plugins(self):
        from covey.backends.agy.home import PrivateHome, workspace_needs_pico_plugins

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = self._setup_home(root)
            workdir = root / "ordinary-repo"
            workdir.mkdir()
            (workdir / "README.md").write_text("hello", encoding="utf-8")
            self.assertFalse(workspace_needs_pico_plugins(workdir))
            with PrivateHome(root / "state", home, None, {}, workdir=workdir) as private:
                plugins_dir = private / ".gemini" / "config" / "plugins"
                self.assertFalse((plugins_dir / "pico-general-agentic-tools").exists())
                self.assertTrue((plugins_dir / "custom-other-plugin").is_symlink())

    def test_unity_and_pico_workspaces_keep_pico_plugins(self):
        from covey.backends.agy.home import PrivateHome, workspace_needs_pico_plugins

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            home = self._setup_home(root)
            for name, setup in (
                ("unity", lambda d: (d / "ProjectSettings").mkdir() or (d / "ProjectSettings" / "ProjectVersion.txt").write_text("6000.0")),
                ("vibelab", lambda d: (d / "vibelab.yaml").write_text("app: demo")),
                ("gradle_pico", lambda d: (d / "build.gradle").write_text("implementation 'com.pico:spatial:1.0'")),
                ("app_gradle_pico", lambda d: (d / "app").mkdir() or (d / "app" / "build.gradle.kts").write_text('implementation("com.pico:spatial:1.0")')),
            ):
                ws = root / name
                ws.mkdir()
                setup(ws)
                self.assertTrue(workspace_needs_pico_plugins(ws), name)
                with PrivateHome(root / "state", home, None, {}, workdir=ws) as private:
                    plugins_dir = private / ".gemini" / "config" / "plugins"
                    self.assertTrue((plugins_dir / "pico-general-agentic-tools").exists(), name)


if __name__ == "__main__":
    unittest.main()
