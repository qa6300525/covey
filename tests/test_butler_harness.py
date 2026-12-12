"""The butler and a project's lead off Claude Code (T664): which Harness the butler runs on when its settings name none
(app/butler_harness.py), the lead's app before and after its topic.json (app/project/project_loop.py lead_app, app/project/projects.py
step_lead), the lead held to reading on every Harness that takes the Bridge's tools (core/harness.py LEAD: Claude Code's
tools, Codex's read-only sandbox with the Bridge's tools approved, Antigravity's deny rules), refused on one that does not
(app/turns/tool_limits.py refusal), and the small model's callers going where the 辅助模型 (app/assist.py) puts them."""
from __future__ import annotations

import argparse
import dataclasses
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context

from support.assist import topics_with
from covey.app import assist, butler_harness
from covey.app.turns import tool_limits
from covey.app.project import project_loop
from covey.backends.agy.bridge import READ_ONLY_SETTINGS, AntigravityBackend
from covey.backends.codex import appserver
from covey.backends.codex.bridge import CodexBackend
from covey.core import butler_settings
from covey.core.harness import (CONSULT, LEAD, READ, TOOL_LIMIT, HarnessCapabilities, backend_capabilities)

BRIDGE_TOOLS = {"mcpServers": {"bridge": {"command": "python3", "args": ["mcp.py"], "env": {"K": "v"}}}}


def app(name, *, tools=True, ask_once=False, workdir="/absolute/work"):
    # Claude Code answers through the Bridge's own one-shot of its CLI, as its backend declares (core/gates.py ONE_SHOT).
    one_shot = frozenset({"one_shot"}) if name == "claude" and not ask_once else frozenset()
    backend = SimpleNamespace(capabilities=lambda ctx: HarnessCapabilities(bridge_tools=tools, ask_once=ask_once,
                                                                           provides=one_shot))
    context = SimpleNamespace(default_workdir=Path(workdir), state_dir=Path("/absolute/state"), device=None,
                              options={"harness_id": name}, backend_cmd=[name])
    return SimpleNamespace(backend=backend, harness=SimpleNamespace(backend=backend, context=context))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        (self.root / "work").mkdir()


class ChoiceTest(Case):
    def test_none_named_claude_code_while_it_can_else_codex_else_antigravity(self):
        claude, codex, agy = app("claude"), app("codex"), app("agy")
        for apps, want in (({"claude": claude, "codex": codex, "agy": agy}, "claude"),
                           ({"codex": codex, "agy": agy, "dsh": app("dsh", tools=False)}, "codex"),
                           ({"agy": agy, "dsh": app("dsh", tools=False)}, "agy"),
                           ({"claude": app("claude", tools=False), "agy": agy}, "agy"),
                           ({"dsh": app("dsh", tools=False)}, "claude"), ({}, "claude")):
            with self.subTest(apps=sorted(apps)):
                self.assertEqual(butler_harness.default_name(apps), want)
                name, chosen = butler_harness.chosen(self.state, apps)
                self.assertEqual(name, want)
                self.assertIs(chosen, apps.get(want) if apps.get(want) and butler_harness.takes_tools(apps[want]) else None)

    def test_codex_and_antigravity_come_before_deepseek_without_claude_code(self):
        """T700: DeepSeek Harness takes the Bridge's tools too; a butler with no Harness named still falls back to
        Codex, then Antigravity, and to it only where neither is enabled; an extension's Harness after the roster's."""
        later, dsh, agy = app("later"), app("dsh"), app("agy")
        for apps, want in (({"dsh": dsh, "later": later, "agy": agy}, "agy"), ({"dsh": dsh, "codex": app("codex")}, "codex"),
                           ({"later": later, "dsh": dsh}, "dsh"), ({"later": later}, "later")):
            with self.subTest(apps=sorted(apps)):
                self.assertEqual(butler_harness.default_name(apps), want)

    def test_the_settings_choice_stands_even_where_it_cannot_run(self):
        butler_settings.update(self.state, harness="claude")
        self.assertEqual(butler_harness.chosen(self.state, {"codex": app("codex")}), ("claude", None))
        butler_settings.update(self.state, harness="agy")
        agy = app("agy")
        self.assertEqual(butler_harness.chosen(self.state, {"claude": app("claude"), "agy": agy}), ("agy", agy))

    def test_the_cards_draw_the_harness_it_runs_on_and_nothing_is_saved(self):
        settings = butler_settings.load(self.state)
        self.assertEqual(settings.harness, "")
        drawn = butler_harness.drawn(settings, {"codex": app("codex")})
        self.assertEqual((drawn.harness, drawn.butler_harness), ("codex", "codex"))
        self.assertFalse(butler_settings.path(self.state).exists())
        named = dataclasses.replace(settings, harness="agy")
        self.assertIs(butler_harness.drawn(named, {"codex": app("codex")}), named)

    def test_what_its_topic_json_will_say_before_its_first_message(self):
        butler_settings.update(self.state, harness="codex", model="gpt-x", effort="low")
        data = butler_harness.unwritten_topic(self.state, {"codex": app("codex", workdir=str(self.root / "work"))})
        self.assertEqual(data, {"harness_id": "codex", "model": "gpt-x", "effort": "low", "workspace_name": "work",
                                "workdir": str((self.root / "work").resolve())})
        self.assertEqual(butler_harness.unwritten_topic(self.state, {"dsh": app("dsh", tools=False)}), {})

    def test_a_model_saved_with_no_harness_named_is_claude_codes_and_a_fallback_runs_its_own_default(self):
        butler_settings.update(self.state, model="claude-opus-x", effort="max")
        settings = butler_settings.load(self.state)
        self.assertEqual(butler_harness.model_of(settings, "claude"), ("claude-opus-x", "max"))
        self.assertEqual(butler_harness.model_of(settings, "codex"), ("", ""))
        self.assertEqual(butler_harness.unwritten_topic(self.state, {"agy": app("agy")})["model"], "")
        drawn = butler_harness.drawn(settings, {"codex": app("codex")})
        self.assertEqual((drawn.harness, drawn.model, drawn.effort), ("codex", "", ""))
        drawn = butler_harness.drawn(settings, {"claude": app("claude"), "codex": app("codex")})
        self.assertEqual((drawn.harness, drawn.model, drawn.effort), ("claude", "claude-opus-x", "max"))
        named = dataclasses.replace(settings, harness="codex", model="gpt-x")
        self.assertEqual(butler_harness.model_of(named, "codex"), ("gpt-x", "max"))

    def test_claude_omitted_model_resolves_explicit_default_and_drawn_keeps_unset_for_settings_ui(self):
        from covey.backends.claude.bridge import ClaudeBackend, DEFAULT_EFFORT, DEFAULT_MODEL
        from covey.core.state import write_json
        backend = ClaudeBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        cfg = backend.build_config(parser.parse_args(["--model", "claude-opus-5-5", "--effort", "high"]))
        ctx = make_context(self.root, state_dir=self.state, workdir=self.root / "work",
                           model=cfg.model, effort=cfg.effort, options={"harness_id": "claude"})
        claude_app = SimpleNamespace(backend=backend, harness=SimpleNamespace(backend=backend, context=ctx))
        # Without cached catalog, omitted settings resolve to configured main model + default effort (never "").
        empty = butler_settings.load(self.state)
        self.assertEqual(butler_harness.model_of(empty, "claude", app=claude_app, state_dir=self.state),
                         ("claude-opus-5-5", "high"))
        self.assertEqual(butler_harness.current(self.state, {"claude": claude_app}),
                         {"harness": "claude", "model": "claude-opus-5-5", "effort": "high"})
        unwritten = butler_harness.unwritten_topic(self.state, {"claude": claude_app})
        self.assertEqual((unwritten["model"], unwritten["effort"]), ("claude-opus-5-5", "high"))
        # drawn() keeps raw unset "" so the Settings card still shows 未选 until saved.
        self.assertEqual((butler_harness.drawn(empty, {"claude": claude_app}).model,
                          butler_harness.drawn(empty, {"claude": claude_app}).effort), ("", ""))
        # With cached catalog lacking the configured model, falls back to the first explicit catalog model.
        write_json(self.state / "launch-models" / "claude.json", {
            "updated_at": time.time(),
            "models": {
                "default": {"display_name": "Default", "levels": ["medium", "high"]},
                "claude-live-top": {"display_name": "Live Top", "levels": ["low", "medium", "high"]},
            },
        })
        self.assertEqual(butler_harness.model_of(empty, "claude", app=claude_app, state_dir=self.state),
                         ("claude-live-top", "high"))
        # Explicit user choice in main-thread.json is preserved untouched.
        butler_settings.update(self.state, model="claude-explicit", effort="max")
        self.assertEqual(butler_harness.model_of(butler_settings.load(self.state), "claude",
                                                 app=claude_app, state_dir=self.state),
                         ("claude-explicit", "max"))
        # Default backend without custom CLI args uses DEFAULT_MODEL / DEFAULT_EFFORT.
        plain_backend = ClaudeBackend()
        plain_ctx = make_context(self.root, state_dir=self.root / "empty-state", workdir=self.root / "work",
                                 model="", effort="", options={"harness_id": "claude"})
        plain_app = SimpleNamespace(backend=plain_backend, harness=SimpleNamespace(backend=plain_backend, context=plain_ctx))
        self.assertEqual(butler_harness.model_of(empty, "claude", app=plain_app, state_dir=self.root / "empty-state"),
                         (DEFAULT_MODEL, DEFAULT_EFFORT))


class LeadAppTest(Case):
    def env(self, apps):
        return SimpleNamespace(topics=SimpleNamespace(apps=apps))

    def test_the_leads_own_harness_else_the_one_the_butler_runs_on_now(self):
        claude, codex = app("claude"), app("codex")
        env = self.env({"claude": claude, "codex": codex})
        self.assertIs(project_loop.lead_app(env, self.state, {"harness_id": "codex"}), codex)
        self.assertIs(project_loop.lead_app(env, self.state, {}), claude)
        self.assertIs(project_loop.lead_app(self.env({"codex": codex}), self.state, {}), codex)  # Not "claude" by default.
        self.assertIsNone(project_loop.lead_app(self.env({"codex": codex}), self.state, {"harness_id": "claude"}))


class LeadLimitTest(Case):
    """LEAD on each Harness: reading, searching and the Bridge's tools; nothing changed."""

    def ctx(self, **options):
        return make_context(self.root, options=options)

    def test_codex_runs_a_lead_read_only_with_its_bridge_tools_approved(self):
        params, _ = appserver.thread_params(self.ctx(**{TOOL_LIMIT: LEAD, "mcp_config": BRIDGE_TOOLS}), None)
        self.assertEqual(params["sandbox"], "read-only")
        self.assertEqual(params["approvalPolicy"], "never")
        config = params["config"]
        self.assertTrue(config["mcp_servers.bridge.enabled"])  # Not a CONSULT: the Bridge's tools stay.
        self.assertEqual(config["mcp_servers.bridge.default_tools_approval_mode"], "approve")
        self.assertEqual(config["mcp_servers.bridge.args"], ["mcp.py"])
        sent = {}
        rpc = SimpleNamespace(thread_id="thread-1", request=lambda method, params, timeout=None: sent.update(params)
                              or {"turn": {"id": "turn-1"}})
        appserver.start_turn(rpc, SimpleNamespace(inputs=SimpleNamespace(attachments=())),
                             self.ctx(**{TOOL_LIMIT: LEAD}), "hi", None)
        self.assertEqual(sent["sandboxPolicy"], {"type": "readOnly"})
        flags = appserver.server_flags(self.ctx(**{TOOL_LIMIT: LEAD}))
        self.assertEqual(flags, [part for flag in (*appserver.consult.READING_FLAGS, *appserver.LOCAL_SHELL_FLAGS)
                                 for part in ("-c", flag)])

    def test_the_butlers_codex_turn_is_as_before(self):
        params, _ = appserver.thread_params(self.ctx(mcp_config=BRIDGE_TOOLS), None)
        self.assertNotEqual(params["sandbox"], "read-only")
        self.assertNotIn("mcp_servers.bridge.default_tools_approval_mode", params["config"])
        self.assertEqual(appserver.server_flags(self.ctx()),
                         [part for flag in (appserver.QUESTION_FLAG, *appserver.LOCAL_SHELL_FLAGS)
                          for part in ("-c", flag)])

    def test_a_resumed_codex_lead_runs_in_a_home_without_the_owners_rules_and_hooks(self):
        backend = CodexBackend()
        for session_id, homes in (("thread-1", 1), (None, 0)):  # A new thread is recorded in the owner's home.
            with self.subTest(session_id=session_id):
                seen = []
                request = SimpleNamespace(session_id=session_id, check_cancelled=lambda: None,
                                          context=self.ctx(**{TOOL_LIMIT: LEAD, "mcp_config": BRIDGE_TOOLS}))
                with mock.patch.object(backend, "_run", side_effect=lambda request, ctx, env: seen.append(env) or "done"), \
                        mock.patch("covey.backends.codex.bridge.ReadingHome") as home:
                    home.return_value.__enter__.return_value = {"CODEX_HOME": "/absolute/reading"}
                    self.assertEqual(backend.run(request), "done")
                self.assertEqual(home.call_count, homes)
                self.assertEqual(seen[0] == {"CODEX_HOME": "/absolute/reading"}, bool(homes))

    def test_antigravity_holds_a_lead_by_deny_rules_for_this_run_alone(self):
        backend = AntigravityBackend()
        ctx = self.ctx(**{TOOL_LIMIT: LEAD, "mcp_config": BRIDGE_TOOLS})
        argv = backend.argv(ctx, None)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), READ_ONLY_SETTINGS)
        self.assertIn("--dangerously-skip-permissions", argv)  # A deny rule wins over it (agy 1.5.14, docs/projects.md).
        self.assertNotIn("--settings", backend.argv(self.ctx(mcp_config=BRIDGE_TOOLS), None))  # The butler's.
        self.assertIn("只读", backend.prompt_runtime_note(ctx))
        self.assertNotIn("只读", backend.prompt_runtime_note(self.ctx()))
        # W1-C: every file tool of agy's denied, edit_file and the older names too (Neon's T893 find); a READ turn has the
        # same rules, and a CONSULT one (a 协作 ask, run on agy since it reads the helper's conversation) them and reading
        # outside its workspace, its allow-list hook the first wall (tests/test_collab_backends.py AntigravityConsultTest).
        self.assertEqual(READ_ONLY_SETTINGS, {"permissions": {"deny": [
            "write_file(*)", "edit_file(*)", "write_to_file(*)", "replace_file_content(*)", "multi_replace_file_content(*)",
            "command(*)", "read_url(*)"]}})
        argv = backend.argv(self.ctx(**{TOOL_LIMIT: READ}), None)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), READ_ONLY_SETTINGS)
        argv = backend.argv(self.ctx(**{TOOL_LIMIT: CONSULT}), None)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), {**READ_ONLY_SETTINGS, "allowNonWorkspaceAccess": True})

    def test_a_harness_without_the_bridge_tools_does_not_run_a_lead(self):
        ctx = self.ctx(**{TOOL_LIMIT: LEAD})
        refused = tool_limits.refusal(ctx, HarnessCapabilities(read_only=True), "Later")
        self.assertIn("Later 不能当专项负责人", refused)
        self.assertEqual(tool_limits.refusal(ctx, HarnessCapabilities(bridge_tools=True), "Antigravity"), "")
        for backend in (CodexBackend(), AntigravityBackend()):
            self.assertEqual(tool_limits.refusal(ctx, backend_capabilities(backend, ctx), "x"), "")

    def test_the_other_limits_are_as_they_were(self):
        for limit in (READ, CONSULT):
            with self.subTest(limit=limit):
                self.assertNotIn("负责人", tool_limits.refusal(self.ctx(**{TOOL_LIMIT: limit}), HarnessCapabilities(), "x"))


class JudgeCallersTest(Case):
    """Every caller of the small model goes through the 辅助模型 (app/assist.py): no "claude" of its own."""

    def apps(self):
        return {"codex": app("codex", ask_once=True), "dsh": app("dsh", tools=False)}

    def test_tidy_and_the_learner_ask_codex_without_claude_code(self):
        apps = self.apps()
        found = assist.route(topics_with(self.state, apps))
        self.assertEqual((found.first.backend, found.first.ctx), (apps["codex"].harness.backend, apps["codex"].harness.context))

    def test_automatic_follows_the_butlers_harness_with_claude_code_enabled_and_the_default(self):
        apps = {"claude": app("claude"), **self.apps()}
        topics = topics_with(self.state, apps, default="claude")
        self.assertEqual(assist.route(topics).harness, "claude")  # Butler off, nothing named: the Bridge's default.
        butler_settings.save(self.state, butler_settings.Settings(harness="codex"))
        with mock.patch("covey.core.butler.available", return_value=True):
            self.assertEqual(assist.route(topics).harness, "codex")
        self.assertEqual(assist.route(topics).harness, "claude")  # The butler off: it is not followed.


if __name__ == "__main__":
    unittest.main()
