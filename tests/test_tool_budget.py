"""The butler's tool budget hooks (app/prompts.py tool_budget): the environment variable COVEY_BUTLER_TOOL_BUDGET
is retired (default off); when a turn context explicitly supplies a tool_budget dict, Claude Code's PreToolUse hook
(backends/claude/hooks.py) and agy's hooks.json command (backends/agy/budget_hook.py) enforce the cap."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.butler import CHAT, BUTLER, ButlerCase
from covey.app.butler import butler as session
from covey.app import prompts
from covey.backends.agy import budget_hook
from covey.backends.agy.home import BUDGET_COUNT, BUDGET_NAME, BUDGET_STATE, HOOKS_FILE, PrivateHome
from covey.backends.claude import hooks
from covey.core.harness import HarnessCapabilities

def _budget(calls: int) -> dict:
    return {"calls": calls, "text": prompts.BUDGET_TEXT.replace("{calls}", str(calls))}


class SwitchTest(unittest.TestCase):
    def test_the_budget_is_on_at_about_ten_calls_whatever_the_old_variable_says(self):
        """It was written as 0 (off) and the butler went on into long looks past its reminder; the retired variable sets
        nothing either way."""
        for raw in ("3", "5", "", "0"):
            with mock.patch.dict(os.environ, {"COVEY_BUTLER_TOOL_BUDGET": raw}):
                self.assertEqual(prompts.budget_calls(), prompts.BUDGET_CALLS, raw)
                self.assertEqual(prompts.tool_budget("帮我查一下日志"), _budget(prompts.BUDGET_CALLS), raw)
        self.assertEqual(prompts.BUDGET_CALLS, 10)
        self.assertGreater(prompts.BUDGET_CALLS, prompts.TOOL_NUDGE_CALLS)  # The reminder comes first.

    def test_a_turn_the_owner_told_to_do_it_there_has_no_budget(self):
        self.assertEqual(prompts.tool_budget("这个你直接做吧，查一下日志"), {})

    def test_a_no_a_question_or_a_quote_of_those_words_keeps_the_budget_and_the_reminder(self):
        """"不要你直接做" and "你自己做了吗？" lost the butler both, as if the owner had said to do it right there."""
        for said in ("你直接做", "别开话题，就在这里做", "你自己做吧", "不要开话题，查一下日志"):
            with self.subTest(said=said):
                self.assertEqual((prompts.tool_budget(said), prompts.tool_nudge(said)), ({}, {}))
        for said in ("不要你直接做", "你自己做了吗？", "不用你自己做，开个话题", "他说“你直接做”，你看呢", "你直接做吧？",
                     "你自己做的？"):
            with self.subTest(said=said):
                self.assertEqual(prompts.tool_budget(said), _budget(prompts.BUDGET_CALLS))
                self.assertTrue(prompts.tool_nudge(said))

    def test_the_refusal_says_to_answer_with_what_was_found_and_hand_on_the_facts(self):
        self.assertNotIn("别再自己查", prompts.BUDGET_TEXT)
        self.assertIn("已经查到、够答的就直接答", prompts.BUDGET_TEXT)
        self.assertIn("写上已经查到的事实", prompts.BUDGET_TEXT)

    def test_a_reminder_at_another_number_says_that_number(self):
        self.assertEqual(prompts.tool_nudge("查"), {"after": prompts.TOOL_NUDGE_CALLS, "text": prompts.TOOL_NUDGE_TEXT})
        lowered = prompts.tool_nudge("查", after=3)
        self.assertEqual(lowered["after"], 3)
        self.assertIn("已经自己调了 3 次工具", lowered["text"])


class ClaudeHookTest(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(os.environ, {})
        patch.start()
        self.addCleanup(patch.stop)
        self.turn = hooks.TurnHooks(SimpleNamespace(options={"mcp_config": {"mcpServers": {}},
                                                             "tool_budget": _budget(2)}))

    def call(self, tool, **fields):
        return self.turn.answer(hooks.BUDGET, {"hook_event_name": "PreToolUse", "tool_name": tool, **fields})

    def test_the_call_past_the_budget_is_refused_naming_its_tool(self):
        registered = self.turn.registration()["PreToolUse"]
        self.assertIn({"hookCallbackIds": [hooks.BUDGET]}, registered)  # Every tool, beside the Bridge's matcher.
        self.assertEqual(self.call("Read"), {})
        self.assertEqual(self.call("mcp__bridge__topic_read"), {})  # The Bridge's tools are its job.
        self.assertEqual(self.call("mcp__lark__docs_fetch"), {})  # No MCP server's counts.
        self.assertEqual(self.call("ToolSearch"), {})
        self.assertEqual(self.call("Bash", agent_id="a1"), {})  # A subagent's calls are its own.
        self.assertEqual(self.call("Grep"), {})
        refused = self.call("Bash")
        output = refused["hookSpecificOutput"]
        self.assertEqual((output["hookEventName"], output["permissionDecision"]), ("PreToolUse", "deny"))
        self.assertIn("这次的 Bash 被拦下了", output["permissionDecisionReason"])
        self.assertEqual(self.call("Agent")["hookSpecificOutput"]["permissionDecision"], "deny")  # Every one after.

    def test_without_the_option_or_with_the_hooks_off_nothing_is_refused(self):
        for options in ({}, {"tool_budget": {}}, {"tool_budget": {"calls": "2", "text": "x"}}, {"tool_budget": {"calls": 2}}):
            turn = hooks.TurnHooks(SimpleNamespace(options=options))
            self.assertNotIn({"hookCallbackIds": [hooks.BUDGET]}, turn.registration().get("PreToolUse", []), options)
            for _ in range(4):
                self.assertEqual(turn.answer(hooks.BUDGET, {"tool_name": "Bash"}), {}, options)
        with mock.patch.object(hooks, "enabled", return_value=False):
            turn = hooks.TurnHooks(SimpleNamespace(options={"tool_budget": {"calls": 1, "text": "x"}}))
            self.assertEqual(turn.registration(), {})
            for _ in range(3):
                self.assertEqual(turn.answer(hooks.BUDGET, {"tool_name": "Bash"}), {})


class AgyHookTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="budget-", dir=os.environ.get("TMPDIR")))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.root)], check=False))
        self.state = self.root / "state.json"
        self.state.write_text(json.dumps({"calls": 2, "text": "拦下 {tool}", "count": str(self.root / "count")}))

    def call(self, tool, conversation="c1"):
        return budget_hook.decide(self.state, {"toolCall": {"id": "t", "name": tool, "args": {}}, "conversationId": conversation})

    def test_the_call_past_the_budget_is_refused_and_every_other_passes(self):
        self.assertEqual(self.call("run_command"), budget_hook.PASS)
        self.assertEqual(self.call("mcp_tool"), budget_hook.PASS)  # Not agy's own work (an MCP server's, the Bridge's).
        self.assertEqual(self.call("view_file", conversation="sub"), budget_hook.PASS)  # A subagent's conversation.
        self.assertEqual(self.call("grep_search"), budget_hook.PASS)
        self.assertEqual(self.call("run_command"), {"decision": "deny", "reason": "拦下 run_command"})
        self.assertEqual(self.call("invoke_subagent"), {"decision": "deny", "reason": "拦下 invoke_subagent"})

    def test_side_by_side_calls_count_one_by_one(self):
        self.state.write_text(json.dumps({"calls": 10, "text": "x", "count": str(self.root / "count")}))
        threads = [threading.Thread(target=self.call, args=("run_command",)) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(json.loads((self.root / "count").read_text())["calls"], 12)

    def test_as_agy_runs_it_a_script_that_cannot_read_its_state_passes(self):
        def run(state, stdin):
            done = subprocess.run([sys.executable, "-I", "-B", str(Path(budget_hook.__file__)), str(state)], input=stdin,
                                  capture_output=True, text=True, timeout=30)
            return done.returncode, json.loads(done.stdout)
        call = json.dumps({"toolCall": {"name": "run_command"}, "conversationId": "c1"})
        self.assertEqual(run(self.state, call), (0, budget_hook.PASS))  # Standard library alone, under -I.
        self.assertEqual(run(self.root / "missing.json", call), (0, budget_hook.PASS))
        self.assertEqual(run(self.state, "not json"), (0, budget_hook.PASS))

    def home(self, budget, owner=None):
        real = self.root / "home" / ".gemini" / "config"
        real.mkdir(parents=True, exist_ok=True)
        if owner is not None:
            (real / HOOKS_FILE).write_text(owner)
        return PrivateHome(self.root / "stateDir", self.root / "home", None, dict(os.environ), budget=budget)

    def test_the_private_home_has_the_owners_hooks_and_the_budgets(self):
        owner = {"silent-nudge": {"PreInvocation": [{"type": "command", "command": "python3 nudge.py"}]}}
        home = self.home(_budget(3), json.dumps(owner))
        with home as path:
            written = path / ".gemini" / "config" / HOOKS_FILE
            self.assertFalse(written.is_symlink())
            data = json.loads(written.read_text())
            self.assertEqual(data["silent-nudge"], owner["silent-nudge"])
            hook = data[BUDGET_NAME]["PreToolUse"][0]
            self.assertEqual(hook["matcher"], "*")
            command = hook["hooks"][0]["command"]
            self.assertIn(str(Path(budget_hook.__file__)), command)
            self.assertIn(str(path / BUDGET_STATE), command)
            state = json.loads((path / BUDGET_STATE).read_text())
            self.assertEqual((state["calls"], state["count"]), (3, str(path / BUDGET_COUNT)))
        self.assertEqual(json.loads((self.root / "home" / ".gemini" / "config" / HOOKS_FILE).read_text()), owner)

    def test_an_owners_hooks_file_it_cannot_read_leaves_the_budget_out_never_the_owners_hooks(self):
        home = self.home(_budget(3), "{\"a\": {},}  // agy may take this")
        with home as path:
            self.assertTrue((path / ".gemini" / "config" / HOOKS_FILE).is_symlink())
            self.assertFalse((path / BUDGET_STATE).exists())
            self.assertIn("tool budget is left out", home.note)
        for budget in (None, {}, {"calls": 0, "text": "x"}):
            with self.home(budget, "{}") as path:
                self.assertTrue((path / ".gemini" / "config" / HOOKS_FILE).is_symlink(), budget)
                self.assertFalse((path / BUDGET_STATE).exists(), budget)

    def test_no_owners_file_is_the_budget_alone(self):
        with self.home(_budget(3)) as path:
            self.assertEqual(list(json.loads((path / ".gemini" / "config" / HOOKS_FILE).read_text())), [BUDGET_NAME])


class TurnTest(ButlerCase):
    """butler_turn holds the butler to BUDGET_CALLS working calls where its Harness can, with the 6-call reminder before it,
    unless the owner told it to do it here."""

    def turn(self, caps, text="帮我查一下上周的失败任务"):
        job = SimpleNamespace(topic_id=BUTLER, chat_id=CHAT, message_id="om_1", job_id=3, kind="chat", prompt_text=None,
                              user_text=text, cancel_event=threading.Event())
        compaction = SimpleNamespace(request=mock.Mock(return_value=None), supported=lambda ctx: True)
        ctx = dataclasses.replace(self.ctx, state_dir=self.state)
        harness = SimpleNamespace(backend=object())
        with mock.patch.object(session.contract, "traits_of", return_value=session.contract.BUTLER), \
                mock.patch.object(session, "backend_capabilities", return_value=caps):
            return session.butler_turn(ctx, job, "RAW", None, compaction, lambda line: None, harness)[0]

    def test_the_budget_by_default_and_the_reminder_at_its_own_calls(self):
        ctx = self.turn(HarnessCapabilities(tool_budget=True))
        self.assertEqual(ctx.options["tool_budget"], _budget(prompts.BUDGET_CALLS))
        self.assertEqual(ctx.options["tool_nudge"]["after"], prompts.TOOL_NUDGE_CALLS)
        held = self.turn(HarnessCapabilities(tool_budget=False))  # No hook to refuse with: reminded at the budget's number.
        self.assertNotIn("tool_budget", held.options)
        self.assertEqual(held.options["tool_nudge"]["after"], min(prompts.BUDGET_CALLS, prompts.TOOL_NUDGE_CALLS))

    def test_the_owners_do_it_here_turns_off_reminder_too(self):
        ctx = self.turn(HarnessCapabilities(tool_budget=True), text="你直接做，别开话题")
        self.assertNotIn("tool_budget", ctx.options)
        self.assertNotIn("tool_nudge", ctx.options)


if __name__ == "__main__":
    unittest.main()
