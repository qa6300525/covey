"""Unit tests for M6 multi-Harness static plugin skill/MCP injection and budget guards."""
from __future__ import annotations

import dataclasses
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_context, make_job
from covey.app.plugins import manager
from covey.app.turns import runs
from covey.backends.acp import bridge as acp_bridge, offer as acp_offer
from covey.backends.agy import home as agy_home
from covey.backends.claude import argv as claude_argv
from covey.backends.claude.bridge import ClaudeBackend
from covey.backends.codex import appserver as codex_appserver
from covey.backends.dsh import bridge as dsh_bridge
from covey.core import plugin_inject, plugin_manifest, plugin_store
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT, HarnessSpec


def _install_plugin(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    version: str = "1.0.0",
    *,
    enabled: bool = True,
    activation: str = "on_call",
    declarative_only: bool = False,
    skills: list[dict] | None = None,
    mcp_servers: list[dict] | None = None,
    create_venv: bool = False,
    create_scripts: tuple[str, ...] = ("mcp_server.py",),
) -> Path:
    vdir = paths.plugin_version_dir(plugin_id, version)
    vdir.mkdir(parents=True, exist_ok=True)
    for rel in create_scripts:
        script = vdir / rel
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("#!/usr/bin/env python3\nprint('ok')\n", encoding="utf-8")
        os.chmod(script, 0o700)

    venv_name = ""
    if create_venv:
        venv_name = "venv-deadbeef1234"
        venv_bin = paths.plugin_install_root(plugin_id) / venv_name / "bin"
        venv_bin.mkdir(parents=True, exist_ok=True)
        py_link = venv_bin / "python"
        if not py_link.exists():
            os.symlink(sys.executable, py_link)

    skill_specs = []
    for item in skills or ():
        sname = item["name"]
        rel_path = item.get("path", f"skills/{sname}")
        sdir = vdir / rel_path
        sdir.mkdir(parents=True, exist_ok=True)
        desc = item.get("description", f"Skill {sname} from {plugin_id}")
        (sdir / "SKILL.md").write_text(f"---\nname: {sname}\ndescription: {desc}\n---\n# {sname}\n", encoding="utf-8")
        skill_specs.append({
            "name": sname,
            "path": rel_path,
            "scopes": list(item.get("scopes", ["topic"])),
        })

    contributes: dict = {
        "declarative": {"skills": skill_specs, "prompts": []},
        "mcp_servers": list(mcp_servers or ()),
    }
    if not declarative_only and not skill_specs:
        contributes["connector"] = {"id": plugin_id, "capabilities": ["read_tools"]}

    manifest_data: dict = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"Plugin {plugin_id}",
        "version": version,
        "description": f"Test plugin {plugin_id}",
        "publisher": "covey-test",
        "homepage": f"https://example.com/plugins/{plugin_id}",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "contributes": contributes,
        "permissions": {
            "network_hosts": [],
            "local_data": True,
            "connections": [],
            "write_confirmation": "none",
            "risk_level": "low",
            "summary": ["test plugin"],
        },
    }
    if not declarative_only:
        manifest_data["runtime"] = {
            "kind": "python_venv",
            "entry": ["python", "-I", "mcp_server.py"],
            "activation": activation,
        }
    (vdir / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(manifest_data), encoding="utf-8")
    plugin_store.upsert_installed(
        paths,
        plugin_id,
        {
            "id": plugin_id,
            "name": manifest_data["name"],
            "current_version": version,
            "enabled": enabled,
            "venv_name": venv_name,
            "runtime_kind": "declarative" if declarative_only else "python_venv",
            "activation": "declarative" if declarative_only else activation,
        },
    )
    plugin_store.rebuild_active_skills(paths)
    return vdir


def _make_tool(name: str, desc_len: int) -> dict:
    return {
        "name": name,
        "description": "x" * desc_len,
        "inputSchema": {"type": "object", "properties": {}},
    }


class PluginInjectCoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_home = self.root / "data-home"
        self.state_dir = self.root / "state"
        self.workdir = self.root / "home"
        self.workdir.mkdir(parents=True)
        self.paths = plugin_store.PluginPaths(data_home=self.data_home, state_dir=self.state_dir)
        plugin_store.ensure_layout(self.paths)

    def test_static_view_expands_paths_blocks_shells_and_filters_env(self) -> None:
        vdir = _install_plugin(
            self.paths,
            "alpha",
            create_venv=True,
            skills=[{"name": "inspect", "scopes": ["topic", "butler"]}],
            mcp_servers=[
                {
                    "id": "alpha",
                    "transport": "stdio",
                    "command": "${plugin_venv}/bin/python",
                    "args": ["-I", "${plugin_dir}/mcp_server.py"],
                    "scopes": ["topic"],
                    "eager_hint": "eager",
                    "timeout_seconds": 45,
                    "env_keys": ["COVEY_PLUGIN_DATA_DIR", "COVEY_PLUGIN_ID", "SECRET_API_KEY"],
                }
            ],
        )
        # Shared StaticView reference between core and app/plugins/manager.
        self.assertIs(manager.PluginStaticView, plugin_inject.PluginStaticView)

        ctx = make_context(self.workdir, state_dir=self.state_dir)
        with mock.patch("subprocess.Popen", side_effect=AssertionError("must not spawn subprocesses")):
            bundle = plugin_inject.prepare_turn(ctx, paths=self.paths)

        self.assertEqual(bundle.scope, "topic")
        self.assertFalse(bundle.mcp_blocked)
        self.assertEqual(len(bundle.skills), 1)
        self.assertEqual(bundle.skills[0].link_name, "alpha-inspect")
        self.assertEqual(len(bundle.mcp_servers), 1)
        srv = bundle.mcp_servers[0]
        self.assertEqual(srv.name, "alpha")
        # Preserves venv interpreter symlink path (not resolved to /usr/bin/python3).
        expected_py = str(self.paths.plugin_install_root("alpha").resolve() / "venv-deadbeef1234" / "bin" / "python")
        self.assertEqual(srv.command, expected_py)
        self.assertEqual(srv.args, ("-I", str(vdir.resolve() / "mcp_server.py")))
        self.assertEqual(srv.eager_hint, "eager")
        self.assertEqual(srv.timeout_seconds, 45)
        self.assertTrue(srv.healthy)
        # Only non-secret allowlisted env keys are exposed.
        env_map = srv.env_dict()
        self.assertIn("COVEY_PLUGIN_DATA_DIR", env_map)
        self.assertEqual(env_map["COVEY_PLUGIN_ID"], "alpha")
        self.assertNotIn("SECRET_API_KEY", env_map)

        # Static shell blocking & path traversal guards.
        for bad in ("sh", "/bin/sh", "/bin/bash", "curl", "${plugin_dir}/../outside", "/usr/bin/python3", "${unknown}/bin"):
            cmd, err = plugin_inject.validate_and_expand_mcp_command(bad, vdir, None)
            self.assertEqual(cmd, "", f"should block {bad}")
            self.assertTrue(err, f"should explain why {bad} was blocked")

        # Symlink inside plugin_dir pointing to /bin/sh must also be rejected.
        bad_link = vdir / "sneaky"
        os.symlink("/bin/sh", bad_link)
        cmd, err = plugin_inject.validate_and_expand_mcp_command("${plugin_dir}/sneaky", vdir, None)
        self.assertEqual(cmd, "")
        self.assertTrue(err)

    def test_server_name_never_collides_with_core_or_exceeds_32_chars(self) -> None:
        used = set(plugin_inject.CORE_MCP_SERVERS)
        n1 = plugin_inject.mcp_server_name("demo", "bridge", used)
        self.assertNotIn(n1, plugin_inject.CORE_MCP_SERVERS)
        self.assertRegex(n1, plugin_inject.SERVER_NAME_RE)
        n2 = plugin_inject.mcp_server_name("very-long-plugin-identifier-1234", "very-long-server-identifier-5678", used)
        self.assertLessEqual(len(n2), 32)
        self.assertRegex(n2, plugin_inject.SERVER_NAME_RE)

    def test_tool_limit_blocks_consult_proxy_read_and_filters_scopes(self) -> None:
        _install_plugin(
            self.paths,
            "topic-only",
            create_venv=True,
            skills=[{"name": "t-skill", "scopes": ["topic"]}],
            mcp_servers=[{
                "id": "topic-only",
                "transport": "stdio",
                "command": "${plugin_venv}/bin/python",
                "args": ["${plugin_dir}/mcp_server.py"],
                "scopes": ["topic"],
            }],
        )
        _install_plugin(
            self.paths,
            "butler-opt",
            create_venv=True,
            skills=[{"name": "b-skill", "scopes": ["butler", "lead"]}],
            mcp_servers=[{
                "id": "butler-opt",
                "transport": "stdio",
                "command": "${plugin_venv}/bin/python",
                "args": ["${plugin_dir}/mcp_server.py"],
                "scopes": ["butler", "lead"],
            }],
        )

        # CONSULT / PROXY / READ: zero plugin MCPs and zero plugin skills.
        for blocked_limit in (CONSULT, PROXY, READ):
            ctx = make_context(self.workdir, state_dir=self.state_dir, options={TOOL_LIMIT: blocked_limit})
            bundle = plugin_inject.prepare_turn(ctx, paths=self.paths)
            self.assertTrue(bundle.mcp_blocked)
            self.assertEqual(bundle.mcp_servers, ())
            self.assertEqual(bundle.skills, ())

        # Ordinary topic turn sees only topic-only.
        topic_bundle = plugin_inject.prepare_turn(make_context(self.workdir, state_dir=self.state_dir), paths=self.paths)
        self.assertEqual([s.plugin_id for s in topic_bundle.mcp_servers], ["topic-only"])
        self.assertEqual([s.plugin_id for s in topic_bundle.skills], ["topic-only"])

        # Butler turn sees only butler-opt MCP (never plugin skills), and after applying to context core "bridge" stays first.
        butler_ctx = make_context(
            self.workdir,
            state_dir=self.state_dir,
            options={"mcp_config": {"mcpServers": {"bridge": {"command": sys.executable, "args": [], "env": {}}}}},
        )
        butler_bundle = plugin_inject.prepare_turn(butler_ctx, paths=self.paths, is_butler=True)
        self.assertTrue(butler_bundle.skills_blocked)
        self.assertEqual(butler_bundle.skills, ())
        self.assertEqual([s.plugin_id for s in butler_bundle.mcp_servers], ["butler-opt"])
        merged_ctx = plugin_inject.apply_to_context(butler_ctx, butler_bundle)
        self.assertEqual(list(merged_ctx.options["mcp_config"]["mcpServers"]), ["bridge", "butler-opt"])
        self.assertNotIn(plugin_inject.SKILLS_OPTION, merged_ctx.options)
        # Defense-in-depth: turn_skill_links also returns () on coordinator roles even if options carry plugin skills.
        forced_skill_ctx = dataclasses.replace(merged_ctx, options={
            **merged_ctx.options,
            plugin_inject.SKILLS_OPTION: [{"link": "butler-opt-b-skill", "path": str(self.paths.active_skills_dir)}],
        })
        self.assertEqual(plugin_inject.turn_skill_links(forced_skill_ctx), ())

        # Lead turn sees only butler-opt MCP (declared lead scope), zero plugin skills, never topic-only.
        lead_ctx = make_context(self.workdir, state_dir=self.state_dir, options={TOOL_LIMIT: LEAD})
        lead_bundle = plugin_inject.prepare_turn(lead_ctx, paths=self.paths, is_lead=True)
        self.assertTrue(lead_bundle.skills_blocked)
        self.assertEqual(lead_bundle.skills, ())
        self.assertEqual([s.plugin_id for s in lead_bundle.mcp_servers], ["butler-opt"])

        # Remote device turn skips local hub plugins.
        dev_ctx = dataclasses.replace(make_context(self.workdir, state_dir=self.state_dir), device="gpu-1")
        dev_bundle = plugin_inject.prepare_turn(dev_ctx, paths=self.paths)
        self.assertEqual(dev_bundle.mcp_servers, ())
        self.assertEqual(dev_bundle.skills, ())


class MultiHarnessInjectionAndBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.data_home = self.root / "data-home"
        self.state_dir = self.root / "state"
        self.workdir = self.root / "home"
        self.workdir.mkdir(parents=True)
        self.paths = plugin_store.PluginPaths(data_home=self.data_home, state_dir=self.state_dir)
        plugin_store.ensure_layout(self.paths)

    def test_agy_butler_and_lead_force_plugin_lazy_while_topic_caps_at_8000_bytes(self) -> None:
        bridge_tools = [_make_tool("topic_start", 6000), _make_tool("topic_send", 6000)]
        ws_tools = [_make_tool("device_list", 1000)]
        plugin_a_tools = [_make_tool("pa_1", 3500), _make_tool("pa_2", 3500)]
        plugin_b_tools = [_make_tool("pb_1", 3500), _make_tool("pb_2", 800)]
        plugin_lazy_tools = [_make_tool("pl_1", 500)]
        fake_lists = {
            "/bin/bridge": bridge_tools,
            "/bin/ws": ws_tools,
            "/bin/pa": plugin_a_tools,
            "/bin/pb": plugin_b_tools,
            "/bin/pl": plugin_lazy_tools,
        }
        plugin_meta = {
            "pa": {"plugin_id": "pa", "eager_hint": "eager", "timeout_seconds": 40, "healthy": True},
            "pb": {"plugin_id": "pb", "eager_hint": "eager", "timeout_seconds": 50, "healthy": True},
            "pl": {"plugin_id": "pl", "eager_hint": "lazy", "timeout_seconds": 30, "healthy": True},
        }

        # 1. Butler/Lead turn: plugin MCPs passed BEFORE bridge in dict are still reordered AFTER bridge & bridge_workspace,
        # and forced Lazy-only (0 eager bytes consumed from EAGER_BYTES = 15000).
        butler_cfg = {
            "mcpServers": {
                "pa": {"command": "/bin/pa"},
                "bridge_workspace": {"command": "/bin/ws"},
                "bridge": {"command": "/bin/bridge"},
            }
        }
        with mock.patch.object(agy_home, "listed_tools", lambda srv, env: fake_lists[srv["command"]]):
            servers, _ = agy_home.agy_servers(butler_cfg, {}, plugin_meta=plugin_meta, role_scope="lead")
        self.assertEqual(list(servers), ["bridge", "bridge_workspace", "pa"])
        self.assertEqual(set(servers["bridge"]["tools"]), {"topic_start", "topic_send"})
        self.assertEqual(set(servers["bridge_workspace"]["tools"]), {"device_list"})
        self.assertNotIn("tools", servers["pa"])  # Forced lazy-only on lead/butler!

        # 2. Ordinary topic turn: eager plugin servers share PLUGIN_EAGER_BYTES = 8000; lazy server gets 0 eager tools.
        topic_cfg = {
            "mcpServers": {
                "pa": {"command": "/bin/pa"},
                "pb": {"command": "/bin/pb"},
                "pl": {"command": "/bin/pl"},
            }
        }
        with mock.patch.object(agy_home, "listed_tools", lambda srv, env: fake_lists[srv["command"]]):
            topic_servers, _ = agy_home.agy_servers(topic_cfg, {}, plugin_meta=plugin_meta, role_scope="topic")
        eager_bytes = 0
        for name, spec in topic_servers.items():
            eager_set = set((spec.get("tools") or {}).keys())
            for tool in fake_lists[topic_cfg["mcpServers"][name]["command"]]:
                if tool["name"] in eager_set:
                    eager_bytes += agy_home.tool_size(tool)
        self.assertLessEqual(eager_bytes, agy_home.PLUGIN_EAGER_BYTES)
        # pa_1 (35xx) + pa_2 (35xx) + pb_2 (8xx) fit in 8000 B; pb_1 (35xx) stays lazy; pl stays lazy.
        self.assertEqual(set(topic_servers["pa"]["tools"]), {"pa_1", "pa_2"})
        self.assertEqual(set(topic_servers["pb"]["tools"]), {"pb_2"})
        self.assertNotIn("tools", topic_servers["pl"])
        self.assertEqual(topic_servers["pa"]["timeoutSeconds"], 40)

        # 3. Ordinary topic with heavy user skills (~51 KB) shrinks plugin eager room below 8000 B and demotes excess to lazy.
        heavy_skill_bytes = agy_home.AGY_BUDGET_BYTES - agy_home.BUDGET_MARGIN_BYTES - 4500
        with mock.patch.object(agy_home, "listed_tools", lambda srv, env: fake_lists[srv["command"]]):
            tight_servers, _ = agy_home.agy_servers(
                topic_cfg, {}, plugin_meta=plugin_meta, role_scope="topic", skill_bytes=heavy_skill_bytes
            )
        self.assertEqual(set(tight_servers["pa"]["tools"]), {"pa_1"})
        self.assertEqual(set(tight_servers["pb"]["tools"]), {"pb_2"})
        self.assertNotIn("tools", tight_servers["pl"])

    def test_agy_private_home_merges_active_skills_without_polluting_real_home_and_consult_stays_clean(self) -> None:
        _install_plugin(
            self.paths,
            "skill-plug",
            declarative_only=True,
            skills=[{"name": "helper", "scopes": ["topic"]}],
        )
        real_home = self.root / "real-user-home"
        user_skill = real_home / ".agents" / "skills" / "my-own-skill"
        user_skill.mkdir(parents=True)
        (user_skill / "SKILL.md").write_text("---\nname: my-own-skill\n---\n", encoding="utf-8")
        (real_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
        (real_home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token").write_text("tok", encoding="utf-8")

        ctx = make_context(self.workdir, state_dir=self.state_dir)
        bundle = plugin_inject.prepare_turn(ctx, paths=self.paths)
        ctx = plugin_inject.apply_to_context(ctx, bundle)

        homes = agy_home.Homes(ctx)
        try:
            turn_env = homes.env({"HOME": str(real_home)})
            priv_home = Path(turn_env["HOME"])
            self.assertNotEqual(priv_home.resolve(), real_home.resolve())
            priv_skills = priv_home / ".agents" / "skills"
            self.assertTrue((priv_skills / "my-own-skill").is_symlink())
            self.assertTrue((priv_skills / "skill-plug-helper").is_symlink())
            self.assertTrue((priv_skills / "skill-plug-helper" / "SKILL.md").is_file())
            # Real user ~/.agents/skills must remain completely untouched!
            self.assertEqual(sorted(p.name for p in (real_home / ".agents" / "skills").iterdir()), ["my-own-skill"])
        finally:
            homes.close()

        # Real user home still untouched after exit.
        self.assertEqual(sorted(p.name for p in (real_home / ".agents" / "skills").iterdir()), ["my-own-skill"])

        # CONSULT turn uses ScratchHome: zero plugin skills, zero plugin MCPs.
        consult_ctx = dataclasses.replace(ctx, options={**ctx.options, TOOL_LIMIT: CONSULT})
        consult_homes = agy_home.Homes(consult_ctx)
        try:
            consult_env = consult_homes.env({"HOME": str(real_home)})
            scratch = Path(consult_env["HOME"])
            self.assertFalse((scratch / ".agents").exists())
            self.assertFalse((scratch / ".gemini" / "config" / "mcp_config.json").exists())
        finally:
            consult_homes.close()

    def test_claude_codex_dsh_acp_isolate_restricted_turns_and_inject_normal_turns(self) -> None:
        _install_plugin(
            self.paths,
            "tool-plug",
            create_venv=True,
            mcp_servers=[{
                "id": "tool-plug",
                "transport": "stdio",
                "command": "${plugin_venv}/bin/python",
                "args": ["-I", "${plugin_dir}/mcp_server.py"],
                "scopes": ["topic"],
                "eager_hint": "lazy",
                "timeout_seconds": 42,
                "env_keys": ["COVEY_PLUGIN_ID"],
            }],
        )
        base_ctx = make_context(self.workdir, state_dir=self.state_dir, backend_cmd=["claude"])
        bundle = plugin_inject.prepare_turn(base_ctx, paths=self.paths)
        topic_ctx = plugin_inject.apply_to_context(base_ctx, bundle)

        # 1. Claude Code normal topic: injects --mcp-config + --allowedTools without --strict-mcp-config;
        # lazy-only plugin MCP does NOT force ENABLE_TOOL_SEARCH=false.
        argv = claude_argv.stream_argv(ClaudeBackend(), topic_ctx)
        self.assertIn("--mcp-config", argv)
        self.assertNotIn("--strict-mcp-config", argv)
        self.assertEqual(argv[argv.index("--allowedTools") + 1], "mcp__tool-plug")
        self.assertNotIn("ENABLE_TOOL_SEARCH", claude_argv.turn_env(topic_ctx, {}))

        # Claude Code PROXY / READ / CONSULT: even if options carry plugin mcp_config, defense-in-depth strips it
        # and enforces --strict-mcp-config with empty mcpServers so host MCPs NEVER leak!
        for limit in (PROXY, READ, CONSULT):
            restricted = dataclasses.replace(topic_ctx, options={**topic_ctx.options, TOOL_LIMIT: limit})
            r_argv = claude_argv.stream_argv(ClaudeBackend(), restricted)
            self.assertIn("--strict-mcp-config", r_argv, limit)
            self.assertEqual(r_argv[r_argv.index("--mcp-config") + 1], '{"mcpServers":{}}', limit)
            self.assertNotIn("--allowedTools", r_argv, limit)

        # 2. Codex: bridge_servers emits config.mcp_servers.tool-plug.* on normal topic, empty on CONSULT/PROXY/READ.
        codex_cfg = codex_appserver.bridge_servers(topic_ctx)
        self.assertTrue(codex_cfg["mcp_servers.tool-plug.enabled"])
        self.assertEqual(codex_cfg["mcp_servers.tool-plug.tool_timeout_sec"], 42.0)
        for limit in (PROXY, READ, CONSULT):
            restricted = dataclasses.replace(topic_ctx, options={**topic_ctx.options, TOOL_LIMIT: limit})
            self.assertEqual(codex_appserver.bridge_servers(restricted), {}, limit)

        # 3. DSH: route_patch includes @deepseek-ai/dsh-mcp-client on normal topic, none on CONSULT/PROXY/READ.
        rows = dsh_bridge.mcp_rows(
            plugin_inject.effective_mcp_config(topic_ctx),
            plugin_meta=topic_ctx.options.get(plugin_inject.MCP_META_OPTION),
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["config"]["serverName"], "tool-plug")
        self.assertEqual(rows[0]["config"]["toolCallTimeoutMs"], 42_000)
        for limit in (PROXY, READ, CONSULT):
            restricted = dataclasses.replace(topic_ctx, options={**topic_ctx.options, TOOL_LIMIT: limit})
            self.assertIsNone(plugin_inject.effective_mcp_config(restricted), limit)

        # 4. ACP: mcp_servers converts to ACP array format when offer.mcp=True, empty when offer.mcp=False or restricted.
        offer_on = acp_offer.Offer(mcp=True)
        offer_off = acp_offer.Offer(mcp=False)
        acp_list = acp_bridge.mcp_servers(topic_ctx, offer_on)
        self.assertEqual(len(acp_list), 1)
        self.assertEqual(acp_list[0]["name"], "tool-plug")
        self.assertEqual(acp_list[0]["env"], [{"name": "COVEY_PLUGIN_ID", "value": "tool-plug"}])
        self.assertEqual(acp_bridge.mcp_servers(topic_ctx, offer_off), [])
        for limit in (PROXY, READ, CONSULT):
            restricted = dataclasses.replace(topic_ctx, options={**topic_ctx.options, TOOL_LIMIT: limit})
            self.assertEqual(acp_bridge.mcp_servers(restricted, offer_on), [], limit)

    def test_workspace_skills_projection_seeded_vs_taken_over_and_runs_integration(self) -> None:
        _install_plugin(
            self.paths,
            "doc-plug",
            declarative_only=True,
            skills=[{"name": "guide", "scopes": ["topic"]}],
        )

        # 1. Seeded home: projects <home>/.skills/_covey_plugins/doc-plug-guide cleanly; removing plugin cleans it up.
        seeded = self.root / "seeded-home"
        seeded.mkdir()
        (seeded / ".covey-home").write_text('{"version":1}\n', encoding="utf-8")
        (seeded / ".skills").mkdir()
        (seeded / ".skills" / "user-skill").mkdir()
        ctx_seeded = make_context(seeded, state_dir=self.state_dir)
        bundle = plugin_inject.prepare_turn(ctx_seeded, paths=self.paths)
        projected, extra = plugin_inject.sync_workspace_plugin_skills(seeded, bundle)
        self.assertTrue(projected)
        self.assertEqual(extra, ())
        link = seeded / ".skills" / "_covey_plugins" / "doc-plug-guide"
        self.assertTrue(link.is_symlink())
        self.assertTrue((link / "SKILL.md").is_file())
        self.assertTrue((seeded / ".skills" / "user-skill").is_dir())

        # Disabling plugin cleans _covey_plugins without touching user-skill.
        plugin_store.set_enabled(self.paths, "doc-plug", False)
        plugin_store.rebuild_active_skills(self.paths)
        empty_bundle = plugin_inject.prepare_turn(ctx_seeded, paths=self.paths)
        plugin_inject.sync_workspace_plugin_skills(seeded, empty_bundle)
        self.assertFalse((seeded / ".skills" / "_covey_plugins").exists())
        self.assertTrue((seeded / ".skills" / "user-skill").is_dir())

        # 2. Taken-over home without .skills/: NEVER creates .skills/, falls back to single-turn prompt note.
        plugin_store.set_enabled(self.paths, "doc-plug", True)
        plugin_store.rebuild_active_skills(self.paths)
        taken_over = self.root / "taken-over"
        taken_over.mkdir()
        (taken_over / "README.md").write_text("existing", encoding="utf-8")
        ctx_taken = make_context(taken_over, state_dir=self.state_dir)
        bundle2 = plugin_inject.prepare_turn(ctx_taken, paths=self.paths)
        projected2, extra2 = plugin_inject.sync_workspace_plugin_skills(taken_over, bundle2)
        self.assertFalse(projected2)
        self.assertEqual(len(extra2), 1)
        self.assertFalse((taken_over / ".skills").exists())
        note = plugin_inject.skills_prompt_note(extra2)
        self.assertIn("doc-plug/guide", note)
        self.assertIn("SKILL.md", note)

        # 3. End-to-end Runs._inject_plugins respects COVEY_DATA_HOME and Harness type.
        fake_runtime = SimpleNamespace(log=lambda _msg: None)
        fake_harness = SimpleNamespace(
            spec=HarnessSpec("claude", "Claude", "Claude", "c", "C", "c", "c", None, None),
            backend=SimpleNamespace(),
        )
        runner = runs.Runs(
            fake_harness,
            runtime=fake_runtime,
            interaction=None,
            forks=None,
            switch=None,
            cards=None,
            questions=None,
            compaction=None,
            rewinds=None,
            record_job_state=None,
        )
        job = make_job(topic_id="t-1", chat_id="oc_1")
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home)}):
            out_ctx, out_note = runner._inject_plugins(ctx_taken, job)
        self.assertIn("doc-plug/guide", out_note)
        self.assertIn(plugin_inject.SKILLS_OPTION, out_ctx.options)

        # CONSULT turn via Runs._inject_plugins produces zero MCPs and empty note.
        consult_ctx = dataclasses.replace(ctx_taken, options={TOOL_LIMIT: CONSULT})
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home)}):
            c_ctx, c_note = runner._inject_plugins(consult_ctx, job)
        self.assertEqual(c_note, "")
        self.assertNotIn("mcp_config", c_ctx.options)
        self.assertNotIn(plugin_inject.SKILLS_OPTION, c_ctx.options)

    def test_select_bounded_mcp_servers_respects_health_and_limit_4(self) -> None:
        # Prepare 5 dummy executables.
        cmds = {}
        for idx in range(5):
            exe = self.root / f"srv{idx}.py"
            exe.write_text("#!/usr/bin/env python3\n", encoding="utf-8")
            os.chmod(exe, stat.S_IRWXU)
            cmds[f"p{idx}"] = str(exe)

        options = {
            "mcp_config": {
                "mcpServers": {
                    "p0": {"command": cmds["p0"], "args": [], "env": {}},
                    "p1": {"command": cmds["p1"], "args": [], "env": {}},
                    "p2": {"command": cmds["p2"], "args": [], "env": {}},
                    "p3": {"command": cmds["p3"], "args": [], "env": {}},
                    "p4": {"command": cmds["p4"], "args": [], "env": {}},
                    "bridge": {"command": sys.executable, "args": ["-B", "/x/mcp.py"], "env": {}},
                }
            },
            plugin_inject.MCP_META_OPTION: {
                "p0": {"plugin_id": "p0", "healthy": False, "runtime_status": "error_paused"},
                "p1": {"plugin_id": "p1", "healthy": True, "runtime_status": "running"},
                "p2": {"plugin_id": "p2", "healthy": True, "runtime_status": "stopped"},
                "p3": {"plugin_id": "p3", "healthy": True, "runtime_status": "running"},
                "p4": {"plugin_id": "p4", "healthy": True, "runtime_status": "running"},
            },
        }
        selected, skipped = plugin_inject.select_bounded_mcp_servers(options, limit_count=4)
        self.assertEqual(list(selected), ["bridge", "p1", "p2", "p3"])
        self.assertTrue(any("p0" in s for s in skipped))
        self.assertTrue(any("p4" in s for s in skipped))


if __name__ == "__main__":
    unittest.main()
