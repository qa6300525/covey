"""End-to-end tests for plugin-contributed ACP agents, ACP thought_level negotiation, plugin quota_source with
45 s SWR and stale-on-failure preservation, and upgrade preview command-change review."""
from __future__ import annotations

import dataclasses
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import make_context
from covey.app import availability
from covey.app.harnesses import enabled_names
from covey.app.web import web_quota
from covey.backends.acp import bridge
from covey.backends.acp.bridge import AcpBackend
from covey.core import (
    acp_agents,
    plugin_manifest,
    plugin_market,
    plugin_store,
    providers,
    quota,
    quota_sources,
)
from covey.core.harness import RunCallbacks, RunInputs, RunRequest

NOW = 1_800_000_000.0
RUN = "55555555-5555-4555-8555-555555555555"


def make_base_manifest(plugin_id: str = "demo-acp", version: str = "1.0.0", **overrides) -> dict:
    doc = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": "示例 ACP 插件",
        "version": version,
        "description": "用于测试通用 ACP 与额度能力槽的插件",
        "publisher": "covey-test",
        "homepage": f"https://example.com/plugins/{plugin_id}",
        "license": "MIT",
        "official_protocol": True,
        "risk_notice": "",
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "contributes": {},
        "permissions": {
            "network_hosts": ["api.example.com"],
            "local_data": False,
            "connections": [],
            "write_confirmation": "confirm_always",
            "risk_level": "low",
            "summary": ["连接本机或声明接口执行任务"],
        },
    }
    doc.update(overrides)
    return doc


def build_tar_package(dest: Path, manifest: dict, extra_files: dict[str, bytes] | None = None) -> tuple[Path, str, int]:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        mf_bytes = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
        info = tarfile.TarInfo(name=f"{manifest['id']}/covey-plugin.json")
        info.size = len(mf_bytes)
        info.mode = 0o644
        tf.addfile(info, io.BytesIO(mf_bytes))
        for rel, content in (extra_files or {}).items():
            finfo = tarfile.TarInfo(name=f"{manifest['id']}/{rel}")
            finfo.size = len(content)
            finfo.mode = 0o755 if rel.endswith(".py") else 0o644
            tf.addfile(finfo, io.BytesIO(content))
    raw = buf.getvalue()
    dest.write_bytes(raw)
    return dest, hashlib.sha256(raw).hexdigest(), len(raw)


def write_static_index(path: Path, market_id: str, trust_tier: str, entries: list[dict]) -> Path:
    doc = {
        "index_version": 1,
        "market_id": market_id,
        "name": f"测试市场 {market_id}",
        "trust_tier": trust_tier,
        "updated_at": "2026-12-08T00:00:00Z",
        "plugins": entries,
    }
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def install_enabled_plugin(
    paths: plugin_store.PluginPaths,
    manifest_dict: dict,
    files: dict[str, str],
    *,
    enabled: bool = True,
    config: dict | None = None,
) -> Path:
    plugin_store.ensure_layout(paths)
    plugin_id = manifest_dict["id"]
    version = manifest_dict["version"]
    version_dir = paths.plugin_version_dir(plugin_id, version)
    version_dir.mkdir(parents=True, exist_ok=True)
    (version_dir / plugin_manifest.MANIFEST_FILENAME).write_text(
        json.dumps(manifest_dict, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    for rel, body in files.items():
        target = version_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    mf = plugin_manifest.load_manifest(version_dir)
    plugin_store.upsert_installed(
        paths,
        plugin_id,
        {
            "id": plugin_id,
            "name": mf.name,
            "current_version": version,
            "previous_version": "",
            "origin_market_id": "test-market",
            "source": "official",
            "enabled": enabled,
            "permissions_digest": mf.permissions_digest,
            "runtime_kind": mf.runtime.kind if mf.runtime else "declarative",
            "activation": mf.runtime.activation if mf.runtime else "declarative",
            "official_protocol": mf.official_protocol,
        },
    )
    if config is not None:
        plugin_store.write_config(paths, plugin_id, config)
    return version_dir


class PluginAcpSlotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.state_dir = self.root / "state"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home, state_dir=self.state_dir)
        env_patch = mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home)}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.addCleanup(acp_agents.configure, None)
        acp_agents.configure(None)

    def test_manifest_validates_acp_agent_and_blocks_escape_and_protected_env(self):
        good = make_base_manifest(
            contributes={
                "acp_agent": {
                    "id": "acme-acp",
                    "display": "Acme ACP",
                    "entry": "bin/bridge.py",
                    "args": ["--stdio", "${plugin_dir}/data.json"],
                    "approve_args": ["--yes"],
                    "models_command": ["bin/bridge.py", "--models", "--json"],
                    "env_from_config": {"ACME_ENDPOINT": "base_url", "ACME_STRICT": "strict"},
                    "quota_notice": [r"quota.*reset (?P<reset>\w+)"],
                    "session_lost": [r"session not found"],
                    "verified": ["read_only"],
                }
            },
            configuration={
                "type": "object",
                "properties": {
                    "base_url": {"type": "string", "default": "http://127.0.0.1:9999"},
                    "strict": {"type": "boolean", "default": True},
                },
            },
        )
        mf = plugin_manifest.parse_manifest_dict(good)
        self.assertIn("acp_agent", mf.slots)
        self.assertIsNotNone(mf.acp_agent)
        self.assertEqual(mf.acp_agent.id, "acme-acp")
        self.assertEqual(mf.acp_agent.verified, ("read_only",))

        bad_cases = [
            ({"entry": "../escape.py"}, "路径穿越"),
            ({"entry": "/usr/bin/python3"}, "相对路径"),
            ({"entry": "${plugin_dir}/../outside.py"}, "路径穿越"),
            ({"entry": "bash"}, "裸 shell"),
            ({"entry": "bin/bridge.py", "args": ["--cfg=${plugin_dir}/../secret.json"]}, "禁止穿越"),
            ({"entry": "bin/bridge.py", "models_command": ["/bin/sh", "-c", "echo hi"]}, "裸 shell"),
            ({"entry": "bin/bridge.py", "models_command": ["../list.py"]}, "路径穿越"),
            ({"entry": "bin/bridge.py", "env_from_config": {"PATH": "base_url"}}, "受保护环境变量"),
            ({"entry": "bin/bridge.py", "env_from_config": {"COVEY_DATA_HOME": "base_url"}}, "受保护环境变量"),
            ({"entry": "bin/bridge.py", "verified": ["bridge_tools"]}, "verified"),
            ({"entry": "bin/bridge.py", "quota_notice": ["("]}, "正则表达式"),
            ({"id": "BadUpper", "entry": "bin/bridge.py"}, "id 不合法"),
        ]
        for override, pattern in bad_cases:
            with self.subTest(override=override):
                payload = make_base_manifest(contributes={"acp_agent": {"id": "acme-acp", **override}})
                with self.assertRaisesRegex(plugin_manifest.ManifestError, pattern):
                    plugin_manifest.parse_manifest_dict(payload)

    def test_enabled_plugin_acp_agent_merges_automatically_and_harnesses_json_wins(self):
        self.assertEqual(acp_agents.agents(), {})
        self.assertFalse(acp_agents.configured({}))

        mf = make_base_manifest(
            plugin_id="acme-agent",
            contributes={
                "acp_agent": {
                    "id": "acme",
                    "display": "Acme Bridge",
                    "entry": "bridge.py",
                    "args": ["--stdio"],
                    "approve_args": ["--auto"],
                    "models_command": ["bridge.py", "--models", "--json"],
                    "env_from_config": {"ACME_URL": "endpoint", "ACME_MODE": "nested.mode"},
                    "quota_notice": [r"quota exhausted"],
                    "session_lost": [r"session gone"],
                    "verified": [],
                }
            },
            configuration={
                "type": "object",
                "properties": {
                    "endpoint": {"type": "string", "default": "http://127.0.0.1:18080"},
                    "nested": {
                        "type": "object",
                        "properties": {"mode": {"type": "string", "default": "fast"}},
                    },
                },
            },
        )
        install_enabled_plugin(
            self.paths,
            mf,
            {"bridge.py": "import sys\nprint('ok')\n"},
            config={"endpoint": "http://127.0.0.1:19090"},
        )

        # Without touching harnesses.json, ACP is auto-enabled and visible in providers / availability.
        self.assertTrue(acp_agents.configured({}))
        self.assertIn("acp", enabled_names({}))
        found = acp_agents.agents()
        self.assertIn("acme", found)
        agent = found["acme"]
        self.assertEqual(agent.title, "Acme Bridge")
        self.assertEqual(agent.command[0], sys.executable)
        self.assertTrue(agent.command[1].endswith("bridge.py"))
        self.assertEqual(agent.command[2:], ("--stdio",))
        self.assertEqual(agent.models_command[0], sys.executable)
        self.assertEqual(dict(agent.env), {"ACME_URL": "http://127.0.0.1:19090", "ACME_MODE": "fast"})
        self.assertEqual(acp_agents.for_model("acme/model-1")[0].name, "acme")
        self.assertIn("acme", [p.key for p in providers.providers() if p.harness == "acp"])
        ctx = make_context(self.root, backend_cmd=["acp"])
        self.assertEqual(availability.local_check("acp", ctx)["status"], "configured")

        # Explicit harnesses.json entry with same name overrides plugin entry.
        acp_agents.configure({"acme": {"display": "Manual Acme", "command": [sys.executable, "-c", "pass"]}})
        self.assertEqual(acp_agents.agents()["acme"].title, "Manual Acme")
        acp_agents.configure(None)

        # Disabling the plugin immediately removes it.
        plugin_store.set_enabled(self.paths, "acme-agent", False)
        self.assertEqual(acp_agents.agents(), {})
        self.assertFalse(acp_agents.configured({}))

    def test_enabled_names_includes_acp_for_plugin_despite_explicit_enabled_harnesses(self):
        explicit_cfg = {"enabled_harnesses": ["claude", "codex"]}
        self.assertEqual(enabled_names(explicit_cfg, paths=self.paths), ("claude", "codex"))

        mf = make_base_manifest(
            plugin_id="auto-acp-plugin",
            contributes={"acp_agent": {"id": "autoacp", "display": "AutoACP", "entry": "bridge.py"}},
        )
        install_enabled_plugin(self.paths, mf, {"bridge.py": "print('ok')\n"})
        self.assertEqual(enabled_names(explicit_cfg, paths=self.paths), ("claude", "codex", "acp"))

        plugin_store.set_enabled(self.paths, "auto-acp-plugin", False)
        self.assertEqual(enabled_names(explicit_cfg, paths=self.paths), ("claude", "codex"))

    def test_runtime_null_settings_check_runs_short_lived_probe_and_blocks_bad_config(self):
        from covey.app.plugins import manager as plugin_manager

        probe_script = (
            "import json, os, sys\n"
            "url = os.environ.get('DEMO_LOOPBACK_URL', '').strip()\n"
            "home_seen = os.environ.get('HOME', '')\n"
            "if url == 'http://127.0.0.1:9999/fake-green':\n"
            "    print(json.dumps({'ok': False, 'status': 'error', 'message': '令牌已过期'}))\n"
            "    sys.exit(0)\n"
            "if url and not url.startswith('http://127.0.0.1:'):\n"
            "    print(json.dumps({'ok': False, 'status': 'error', 'message': '仅允许本机回环地址'}))\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'ok': True, 'status': 'ok', 'message': f'probe-ok home={home_seen}'}))\n"
        )
        mf = make_base_manifest(
            plugin_id="probe-acp",
            contributes={
                "acp_agent": {
                    "id": "probeacp",
                    "display": "ProbeACP",
                    "entry": "agent.py",
                    "args": ["--stdio"],
                    "env_from_config": {"DEMO_LOOPBACK_URL": "base_url"},
                }
            },
            configuration={
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "base_url": {"type": "string", "title": "服务地址", "default": ""},
                },
            },
            settings_check={"enabled": True, "timeout_seconds": 5},
        )
        install_enabled_plugin(self.paths, mf, {"agent.py": probe_script})
        mgr = plugin_manager.PluginManager(self.paths)
        self.addCleanup(mgr.close)

        # 1) Non-loopback URL is rejected by real short-lived --check subprocess.
        bad = mgr.save_config("probe-acp", {"base_url": "https://example.com"})
        self.assertFalse(bad["ok"])
        self.assertIn("仅允许本机回环地址", bad["message"])
        self.assertEqual(plugin_store.read_config(self.paths, "probe-acp"), {})

        # 2) Anti-fake-green: exit code 0 with JSON ok=false is still rejected.
        fake_green = mgr.save_config("probe-acp", {"base_url": "http://127.0.0.1:9999/fake-green"})
        self.assertFalse(fake_green["ok"])
        self.assertIn("令牌已过期", fake_green["message"])

        # 3) Empty config {} still runs probe (not skipped) and inherits host HOME.
        empty_probe = mgr.supervisor.check_settings("probe-acp", {})
        self.assertTrue(empty_probe["ok"])
        self.assertFalse(empty_probe["skipped"])
        self.assertIn(f"home={os.environ.get('HOME', '')}", empty_probe["message"])

        good = mgr.save_config("probe-acp", {"base_url": "http://127.0.0.1:19009"})
        self.assertTrue(good["ok"])
        self.assertEqual(plugin_store.read_config(self.paths, "probe-acp")["base_url"], "http://127.0.0.1:19009")

        # 4) Explicit settings_check.command + args + env_from_config works independently too.
        mf_explicit = make_base_manifest(
            plugin_id="probe-explicit",
            contributes={"declarative": {"skills": [], "prompts": []}},
            configuration={
                "type": "object",
                "properties": {"base_url": {"type": "string", "title": "地址", "default": ""}},
            },
            settings_check={
                "enabled": True,
                "timeout_seconds": 5,
                "command": "check_probe.py",
                "args": ["--strict"],
                "env_from_config": {"DEMO_LOOPBACK_URL": "base_url"},
            },
        )
        install_enabled_plugin(self.paths, mf_explicit, {"check_probe.py": probe_script})
        res_bad = mgr.save_config("probe-explicit", {"base_url": "https://evil.example.com"})
        self.assertFalse(res_bad["ok"])
        self.assertIn("仅允许本机回环地址", res_bad["message"])
        res_ok = mgr.save_config("probe-explicit", {"base_url": "http://127.0.0.1:8080"})
        self.assertTrue(res_ok["ok"])

    def test_runtime_symlink_escape_outside_plugin_dir_is_rejected(self):
        outside = self.root / "outside.py"
        outside.write_text("print('escaped')\n", encoding="utf-8")
        mf = make_base_manifest(
            plugin_id="sym-agent",
            contributes={"acp_agent": {"id": "sym", "display": "Sym", "entry": "bin/entry.py"}},
        )
        version_dir = install_enabled_plugin(self.paths, mf, {})
        (version_dir / "bin").mkdir(parents=True, exist_ok=True)
        os.symlink(outside, version_dir / "bin" / "entry.py")

        self.assertEqual(acp_agents.plugin_agents(paths=self.paths), {})


class AcpThoughtLevelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.work = self.root / "work"
        self.work.mkdir()
        self.state = self.root / "state"
        self.record_file = self.root / "record.jsonl"
        env_patch = mock.patch.dict(
            os.environ,
            {
                "COVEY_DATA_HOME": str(self.data_home),
                "THOUGHT_RECORD": str(self.record_file),
            },
            clear=False,
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.addCleanup(acp_agents.configure, None)
        acp_agents.configure(None)
        self.backend = AcpBackend()

        self.agent_script = self.root / "thought_agent.py"
        self.agent_script.write_text(
            """import json, os, sys

RECORD = os.environ.get("THOUGHT_RECORD", "")
MODE = os.environ.get("THOUGHT_MODE", "config")
SESSION = "sess-thought-1"
CUR_MODEL = "m-a"
CUR_EFFORT = "medium"

def out(row):
    print(json.dumps(row, ensure_ascii=False), flush=True)

def record(row):
    if RECORD:
        with open(RECORD, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\\n")

def config_options():
    if MODE == "no-thought-opt":
        return [{"id": "model", "category": "model", "type": "select", "currentValue": CUR_MODEL,
                 "options": [{"value": "m-a", "name": "Model A"}, {"value": "m-b", "name": "Model B"}]}]
    levels = ([{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]
              if CUR_MODEL == "m-b"
              else [{"value": "low", "name": "Low"}, {"value": "medium", "name": "Medium"}, {"value": "high", "name": "High"}])
    return [
        {"id": "model", "category": "model", "type": "select", "currentValue": CUR_MODEL,
         "options": [{"value": "m-a", "name": "Model A"}, {"value": "m-b", "name": "Model B"}]},
        {"id": "thought_level", "category": "thought_level", "type": "select", "currentValue": CUR_EFFORT,
         "options": levels},
    ]

if len(sys.argv) > 1 and sys.argv[1] == "--models":
    print(json.dumps([
        {"id": "m-a", "display_name": "Model A", "supported_reasoning_levels": ["low", "medium", "high"], "default_reasoning_level": "medium"},
        {"id": "m-b", "display_name": "Model B", "supported_reasoning_levels": ["low", "high"], "default_reasoning_level": "high"},
        {"id": "m-plain", "display_name": "Plain", "supported_reasoning_levels": [], "default_reasoning_level": ""},
    ], ensure_ascii=False))
    sys.exit(0)

while True:
    line = sys.stdin.readline()
    if not line:
        break
    row = json.loads(line)
    record(row)
    method, rid = row.get("method"), row.get("id")
    params = row.get("params") or {}
    if method == "initialize":
        out({"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}})
    elif method in ("session/new", "session/load"):
        out({"jsonrpc": "2.0", "id": rid, "result": {"sessionId": SESSION, "configOptions": config_options()}})
    elif method == "session/set_config_option":
        cid, val = params.get("configId"), params.get("value")
        if cid == "model":
            CUR_MODEL = val
            if CUR_MODEL == "m-b" and CUR_EFFORT == "medium":
                CUR_EFFORT = "high"
            out({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": config_options()}})
        elif cid == "thought_level":
            if MODE == "reject-thought":
                out({"jsonrpc": "2.0", "id": rid, "error": {"code": -32602, "message": f"unsupported effort {val}"}})
            else:
                CUR_EFFORT = val
                out({"jsonrpc": "2.0", "id": rid, "result": {"configOptions": config_options()}})
    elif method == "session/prompt":
        out({"jsonrpc": "2.0", "method": "session/update", "params": {"sessionId": SESSION, "update": {
            "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": f"ok model={CUR_MODEL} effort={CUR_EFFORT}"}}}})
        out({"jsonrpc": "2.0", "id": rid, "result": {"stopReason": "end_turn"}})
""",
            encoding="utf-8",
        )

    def _requests(self, method: str) -> list[dict]:
        if not self.record_file.exists():
            return []
        return [
            json.loads(line)
            for line in self.record_file.read_text(encoding="utf-8").splitlines()
            if json.loads(line).get("method") == method
        ]

    def test_models_of_and_probe_parse_thought_level_and_structured_models_command(self):
        # 1) Direct configOptions parsing with category == "thought_level"
        sample = {
            "configOptions": [
                {"id": "model", "category": "model", "currentValue": "m-a", "options": [{"value": "m-a", "name": "Model A"}]},
                {"id": "thought_level", "category": "thought_level", "currentValue": "medium",
                 "options": [{"value": "low", "name": "Low"}, {"value": "medium", "name": "Medium"}, {"value": "high", "name": "High"}]},
            ]
        }
        models, current = bridge.models_of(sample)
        self.assertEqual(current, "m-a")
        self.assertEqual(models["m-a"]["supported_reasoning_levels"], [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}])
        self.assertEqual(models["m-a"]["default_reasoning_level"], "medium")

        # 2) Probe via live ACP session (no models_command)
        acp_agents.configure({"th": {"display": "Thought", "command": [sys.executable, "-I", str(self.agent_script)]}})
        ctx = make_context(self.work, state_dir=self.state, model="th/m-a", effort="", backend_cmd=["acp"], options={"harness_id": "acp"})
        cat = self.backend.refresh_model_catalog(ctx)
        self.assertEqual(cat["th/m-a"]["supported_reasoning_levels"], [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}])
        self.assertEqual(cat["th/m-a"]["default_reasoning_level"], "medium")
        # Cached read preserves levels too.
        cached = self.backend.model_catalog(ctx)
        self.assertEqual(cached["th/m-a"]["supported_reasoning_levels"], [{"effort": "low"}, {"effort": "medium"}, {"effort": "high"}])

        # 3) Probe via structured models_command --json
        acp_agents.configure({
            "th2": {
                "display": "ThoughtCmd",
                "command": [sys.executable, "-I", str(self.agent_script)],
                "models_command": [sys.executable, "-I", str(self.agent_script), "--models", "--json"],
            }
        })
        cat2 = self.backend.refresh_model_catalog(ctx)
        self.assertEqual(cat2["th2/m-b"]["supported_reasoning_levels"], [{"effort": "low"}, {"effort": "high"}])
        self.assertEqual(cat2["th2/m-b"]["default_reasoning_level"], "high")
        self.assertEqual(cat2["th2/m-plain"]["supported_reasoning_levels"], [])

        # 4) normalize_model_settings validates & preserves effort, fills default when empty, rejects invalid
        self.assertEqual(self.backend.normalize_model_settings(ctx, "th2/m-a", "high"), ("th2/m-a", "high"))
        self.assertEqual(self.backend.normalize_model_settings(ctx, "th2/m-a", ""), ("th2/m-a", "medium"))
        self.assertEqual(self.backend.normalize_model_settings(ctx, "th2/m-plain", "high"), ("th2/m-plain", ""))
        with self.assertRaisesRegex(ValueError, "不支持思考强度"):
            self.backend.normalize_model_settings(ctx, "th2/m-b", "medium")

    def test_choose_model_sets_thought_level_after_model_switch_and_rejects_unsupported(self):
        acp_agents.configure({"th": {"display": "Thought", "command": [sys.executable, "-I", str(self.agent_script)]}})
        ctx = make_context(
            self.work,
            state_dir=self.state,
            model="th/m-b",
            effort="low",
            timeout=0,
            backend_cmd=["acp"],
            options={"harness_id": "acp"},
        )
        result = self.backend.run(
            RunRequest(
                ctx,
                "你好",
                callbacks=RunCallbacks(),
                inputs=RunInputs(threading.Event(), run_id=RUN),
            )
        )
        self.assertFalse(result.is_error, result.text)
        self.assertEqual(result.text, "ok model=m-b effort=low")

        # Verify model switch happened first, then thought_level switch, both before session/prompt.
        set_opts = self._requests("session/set_config_option")
        self.assertEqual(
            [(req["params"]["configId"], req["params"]["value"]) for req in set_opts],
            [("model", "m-b"), ("thought_level", "low")],
        )

        # Requesting an effort unsupported by the switched model (m-b only allows low/high) fails before prompt.
        self.record_file.unlink(missing_ok=True)
        bad_ctx = dataclasses.replace(ctx, model="th/m-b", effort="medium")
        bad_res = self.backend.run(
            RunRequest(bad_ctx, "你好", callbacks=RunCallbacks(), inputs=RunInputs(threading.Event(), run_id=RUN))
        )
        self.assertTrue(bad_res.is_error)
        self.assertEqual(bad_res.outcome.error_code, "model_unavailable")
        self.assertIn("不支持思考强度 medium", bad_res.failure_detail)
        self.assertEqual(self._requests("session/prompt"), [])

        # When agent accepts thought_level directly without declaring configOption, still sends configId="thought_level".
        self.record_file.unlink(missing_ok=True)
        with mock.patch.dict(os.environ, {"THOUGHT_MODE": "no-thought-opt"}):
            direct_ctx = dataclasses.replace(ctx, model="th/m-a", effort="high")
            direct_res = self.backend.run(
                RunRequest(direct_ctx, "你好", callbacks=RunCallbacks(), inputs=RunInputs(threading.Event(), run_id=RUN))
            )
        self.assertFalse(direct_res.is_error, direct_res.text)
        self.assertEqual(
            [(req["params"]["configId"], req["params"]["value"]) for req in self._requests("session/set_config_option")],
            [("thought_level", "high")],
        )

    def test_legacy_plain_catalog_cache_still_loads_cleanly(self):
        acp_agents.configure({"th": {"display": "Thought", "command": [sys.executable, "-I", str(self.agent_script)]}})
        ctx = make_context(self.work, state_dir=self.state, model="th/m-a", effort="", backend_cmd=["acp"], options={"harness_id": "acp"})
        agent = acp_agents.agents()["th"]
        cache_file = bridge.catalog_path(ctx, agent)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps({"updated_at": time.time(), "models": {"m-a": "Legacy A"}}), encoding="utf-8")
        cat = self.backend.model_catalog(ctx)
        self.assertEqual(cat["th/m-a"]["display_name"], "Legacy A")
        self.assertEqual(cat["th/m-a"]["supported_reasoning_levels"], [])


class PluginQuotaSourceAndSwrTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.data_home = self.root / "data"
        self.state_dir = self.root / "state"
        self.paths = plugin_store.resolve_paths(data_home=self.data_home, state_dir=self.state_dir)
        env_patch = mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.data_home), "COVEY_EXTENSIONS": ""}, clear=False)
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def test_manifest_validates_quota_source_and_blocks_escape(self):
        good = make_base_manifest(
            plugin_id="acme-quota",
            contributes={
                "quota_source": {
                    "id": "acme-daily",
                    "title": "Acme 每日额度",
                    "command": "probe_quota.py",
                    "args": ["--json"],
                    "interval": 60,
                    "timeout": 10,
                    "pooled": False,
                    "env_from_config": {"ACME_URL": "base_url"},
                }
            },
        )
        mf = plugin_manifest.parse_manifest_dict(good)
        self.assertIn("quota_source", mf.slots)
        self.assertEqual(mf.quota_source.id, "acme-daily")
        self.assertFalse(mf.quota_source.pooled)

        for bad, pattern in (
            ({"id": "agy-dup", "command": "probe.py"}, "id 不合法"),
            ({"id": "gateway-dup", "command": "probe.py"}, "id 不合法"),
            ({"id": "acme", "command": "../escape.py"}, "路径穿越"),
            ({"id": "acme", "command": "/bin/sh"}, "裸 shell"),
            ({"id": "acme", "command": "probe.py", "interval": 10}, "interval"),
            ({"id": "acme", "command": "probe.py", "pooled": "no"}, "pooled"),
            ({"id": "acme", "command": "probe.py", "env_from_config": {"LD_PRELOAD": "x"}}, "受保护环境变量"),
        ):
            with self.subTest(bad=bad):
                with self.assertRaisesRegex(plugin_manifest.ManifestError, pattern):
                    plugin_manifest.parse_manifest_dict(make_base_manifest(contributes={"quota_source": bad}))

    def test_plugin_quota_probe_anti_false_green_degraded_stale_and_45s_swr(self):
        counter_file = self.root / "calls.txt"
        mode_file = self.root / "mode.txt"
        mode_file.write_text("ok", encoding="utf-8")

        probe_script = f"""import json, os, sys
from pathlib import Path
counter = Path({str(counter_file)!r})
count = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(count))
mode = Path({str(mode_file)!r}).read_text().strip()
endpoint = os.environ.get("ACME_PROBE_URL", "")
if mode == "ok":
    print(json.dumps({{
        "status": "ok",
        "warning": "",
        "pooled": False,
        "title": f"Acme {{endpoint or 'local'}}",
        "pools": [
            {{"id": "model-a", "alias": "Model A", "windows": [{{"kind": "day", "label": "日额度", "remaining_pct": 75, "resets_at": {NOW + 3600}}}]}},
            {{"id": "model-b", "alias": "Model B", "windows": [{{"kind": "day", "label": "日额度", "remaining_pct": 0, "over": True, "resets_at": {NOW + 7200}}}]}},
        ],
    }}))
elif mode == "degraded_empty":
    print(json.dumps({{
        "status": "degraded",
        "warning": "登录令牌将在 1 小时后过期，请尽快续签",
        "pooled": False,
        "pools": [],
    }}))
elif mode == "error_exit_0":
    # Anti-false-green: exit code 0 but status=="error" MUST fail and preserve previous valid pools as stale!
    print(json.dumps({{
        "status": "error",
        "error": "0 models returned (401 unauthorized)",
        "warning": "请重新登录本机服务",
        "pools": [],
    }}))
elif mode == "crash":
    sys.exit(2)
"""
        mf = make_base_manifest(
            plugin_id="acme-quota",
            contributes={
                "quota_source": {
                    "id": "acme-daily",
                    "title": "Acme 额度",
                    "command": "bin/probe.py",
                    "args": ["--json"],
                    "interval": 60,
                    "timeout": 10,
                    "pooled": False,
                    "env_from_config": {"ACME_PROBE_URL": "endpoint"},
                }
            },
            configuration={
                "type": "object",
                "properties": {"endpoint": {"type": "string", "default": "v1"}},
            },
        )
        install_enabled_plugin(self.paths, mf, {"bin/probe.py": probe_script}, config={"endpoint": "edge"})

        found, problem = quota_sources.sources()
        self.assertEqual(problem, "")
        self.assertEqual([s.id for s in found], ["acme-daily"])
        src = found[0]
        self.assertTrue(src.plugin_protocol)
        self.assertFalse(src.pooled)

        # 1) Cold start read_swr runs synchronously and stores valid pools with pooled=False & stale=False.
        first = quota_sources.read_swr(self.state_dir, src, now=NOW, background=False)
        self.assertFalse(first["stale"])
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["error"], "")
        self.assertEqual(first["snapshot"]["pooled"], False)
        self.assertEqual(len(first["snapshot"]["pools"]), 2)
        self.assertEqual(first["snapshot"]["accounts"][0]["alias"], "Model A")
        self.assertEqual(first["snapshot"]["accounts"][0]["windows"][0]["used"], 0.25)
        self.assertEqual(first["snapshot"]["accounts"][1]["state"], "spent")
        self.assertEqual(int(counter_file.read_text()), 1)

        # Compatible with web_quota.view() without modifying web_quota.py.
        web_view = web_quota.view(self.state_dir, now=NOW + 10)
        self.assertEqual(len(web_view["sources"]), 1)
        self.assertFalse(web_view["sources"][0]["pooled"])
        self.assertTrue(web_view["sources"][0]["expand"])

        # 2) Within 45 s SWR window: returns cached entry immediately without invoking probe again.
        cached = quota_sources.read_swr(self.state_dir, src, now=NOW + 44, background=False)
        self.assertFalse(cached["stale"])
        self.assertEqual(int(counter_file.read_text()), 1)

        # 3) Anti-false-green: exit code 0 with status=="error" does NOT wipe previous valid pools; marks stale=True.
        mode_file.write_text("error_exit_0", encoding="utf-8")
        stale_view = quota_sources.read_swr(self.state_dir, src, now=NOW + 46, background=False)
        self.assertTrue(stale_view["stale"])
        self.assertEqual(int(counter_file.read_text()), 2)
        persisted_err = quota.Store(self.state_dir).read("acme-daily")
        self.assertTrue(persisted_err["stale"])
        self.assertTrue(persisted_err["snapshot"]["stale"])
        self.assertEqual(persisted_err["status"], "error")
        self.assertIn("401", persisted_err["error"])
        self.assertEqual(len(persisted_err["snapshot"]["pools"]), 2)
        self.assertEqual(persisted_err["snapshot"]["accounts"][0]["alias"], "Model A")

        # 4) Degraded status without fresh pools keeps last valid pools with stale=True, warning kept, error cleared.
        mode_file.write_text("degraded_empty", encoding="utf-8")
        degraded = quota_sources.read_swr(self.state_dir, src, now=NOW + 120, force=True)
        self.assertTrue(degraded["stale"])
        self.assertEqual(degraded["status"], "degraded")
        self.assertEqual(degraded["error"], "")
        self.assertIn("过期", degraded["warning"])
        self.assertEqual(len(degraded["snapshot"]["pools"]), 2)

        # 5) Subprocess crash preserves previous valid pools as stale=True.
        mode_file.write_text("crash", encoding="utf-8")
        crashed = quota_sources.take(quota.Store(self.state_dir), src, now=NOW + 180)
        self.assertTrue(crashed["stale"])
        self.assertEqual(crashed["error"], "命令退出码 2")
        self.assertEqual(len(crashed["snapshot"]["pools"]), 2)

        # 6) Recovery clears stale and error.
        mode_file.write_text("ok", encoding="utf-8")
        recovered = quota_sources.take(quota.Store(self.state_dir), src, now=NOW + 240)
        self.assertFalse(recovered["stale"])
        self.assertEqual(recovered["status"], "ok")
        self.assertEqual(recovered["error"], "")

    def test_swr_background_singleflight_and_quota_symlink_escape_rejection(self):
        # 1) Symlink escaping plugin dir is blocked when loading v1 plugin quota sources.
        outside = self.root / "outside_probe.py"
        outside.write_text("print('{}')\n", encoding="utf-8")
        sym_mf = make_base_manifest(
            plugin_id="sym-quota",
            contributes={"quota_source": {"id": "sym-src", "command": "bin/probe.py"}},
        )
        ver_dir = install_enabled_plugin(self.paths, sym_mf, {})
        (ver_dir / "bin").mkdir(parents=True, exist_ok=True)
        os.symlink(outside, ver_dir / "bin" / "probe.py")
        found, problem = quota_sources.sources()
        self.assertEqual(found, [])
        self.assertIn("sym-quota", problem)
        plugin_store.set_enabled(self.paths, "sym-quota", False)

        # 2) Background SWR serves cached snapshot immediately and deduplicates concurrent refreshes.
        calls_file = self.root / "swr_calls.txt"
        probe_py = self.root / "swr_probe.py"
        probe_py.write_text(
            f"""import json, time
from pathlib import Path
p = Path({str(calls_file)!r})
n = int(p.read_text()) + 1 if p.exists() else 1
p.write_text(str(n))
if n > 1:
    time.sleep(0.25)
print(json.dumps({{
    "status": "ok",
    "pooled": False,
    "pools": [{{"id": "p1", "alias": f"Pool-{{n}}", "windows": [{{"kind": "day", "remaining_pct": 80}}]}}],
}}))
""",
            encoding="utf-8",
        )
        src = quota_sources.Source(
            id="swr-test",
            kind="command",
            argv=(sys.executable, str(probe_py)),
            timeout=10,
            title="SWR Test",
            plugin_protocol=True,
            pooled=False,
        )
        first = quota_sources.read_swr(self.state_dir, src, now=NOW, background=True)
        self.assertEqual(first["snapshot"]["accounts"][0]["alias"], "Pool-1")
        self.assertFalse(first["stale"])

        # Two back-to-back calls past 45 s both return immediately with stale Pool-1 and only spawn 1 refresh.
        t0 = time.monotonic()
        r1 = quota_sources.read_swr(self.state_dir, src, now=NOW + 50, background=True)
        r2 = quota_sources.read_swr(self.state_dir, src, now=NOW + 50, background=True)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 0.2)
        self.assertTrue(r1["stale"] and r2["stale"])
        self.assertEqual(r1["snapshot"]["accounts"][0]["alias"], "Pool-1")
        self.assertEqual(r2["snapshot"]["accounts"][0]["alias"], "Pool-1")

        # Wait for the single background refresh to settle.
        deadline_ts = time.monotonic() + 5.0
        while time.monotonic() < deadline_ts:
            cur = quota.Store(self.state_dir).read("swr-test")
            if cur.get("snapshot", {}).get("accounts", [{}])[0].get("alias") == "Pool-2":
                break
            time.sleep(0.05)
        final = quota.Store(self.state_dir).read("swr-test")
        self.assertFalse(final["stale"])
        self.assertEqual(final["snapshot"]["accounts"][0]["alias"], "Pool-2")
        self.assertEqual(int(calls_file.read_text()), 2)


class UpgradeCommandDiffReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.paths = plugin_store.resolve_paths(data_home=self.root / "data", state_dir=self.root / "state")
        plugin_store.ensure_layout(self.paths)
        ext_patch = mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[])
        ext_patch.start()
        self.addCleanup(ext_patch.stop)
        self.site = self.root / "site"
        self.site.mkdir()

    def _publish(self, idx_path: Path, market_id: str, manifest: dict, extra_files: dict[str, bytes] | None = None) -> None:
        pkg_path = self.site / f"{manifest['id']}-{manifest['version']}.tar.gz"
        pkg, sha, size = build_tar_package(pkg_path, manifest, extra_files=extra_files)
        write_static_index(
            idx_path,
            market_id,
            "official",
            [{
                "id": manifest["id"],
                "category": "tool",
                "manifest": manifest,
                "packages": [{"platforms": ["any"], "url": pkg.as_uri(), "sha256": sha, "size_bytes": size}],
            }],
        )
        plugin_market.refresh_all_markets(self.paths, market_id=market_id, include_official=False)

    def test_upgrade_preview_requires_risk_ack_on_runtime_mcp_or_acp_command_change(self):
        idx_path = self.site / "index.json"
        v1 = make_base_manifest(
            plugin_id="cmd-guard",
            version="1.0.0",
            runtime={"kind": "python_venv", "entry": ["python", "-I", "main.py"], "activation": "on_call"},
            contributes={
                "connector": {"id": "guard-conn", "capabilities": ["status"]},
                "mcp_servers": [{"id": "helper", "transport": "stdio", "command": "mcp.py", "args": ["--v1"]}],
                "acp_agent": {"id": "guard-acp", "display": "Guard", "entry": "acp.py", "args": ["--v1"]},
            },
        )
        files = {"main.py": b"pass\n", "mcp.py": b"pass\n", "acp.py": b"pass\n"}
        plugin_market.add_market_source(self.paths, "guard-mkt", idx_path.as_uri(), trust_tier="official")
        self._publish(idx_path, "guard-mkt", v1, files)

        p1 = plugin_market.preview_install(self.paths, "cmd-guard", market_id="guard-mkt", include_official=False)
        self.assertFalse(p1["requires_risk_ack"])
        self.assertFalse(p1["command_diff"]["changed"])
        plugin_market.commit_install(self.paths, p1["plan_id"], p1["plan_hash"], install_deps=False)

        # 1) Benign patch upgrade (same commands & permissions) -> NO risk ack required.
        v1_1 = {**v1, "version": "1.0.1", "description": "仅修复文案"}
        self._publish(idx_path, "guard-mkt", v1_1, files)
        updates_benign = plugin_market.check_available_updates(self.paths, include_official=False)
        self.assertEqual(updates_benign["cmd-guard"]["upgrade_state"], "available")
        p_benign = plugin_market.preview_install(self.paths, "cmd-guard", include_official=False)
        self.assertFalse(p_benign["requires_risk_ack"])
        self.assertFalse(p_benign["command_diff"]["changed"])

        # 2) Change runtime.entry -> requires_risk_ack=True + warning + needs_permission
        v2 = json.loads(json.dumps(v1))
        v2["version"] = "1.1.0"
        v2["runtime"]["entry"] = ["python", "-I", "main_v2.py"]
        self._publish(idx_path, "guard-mkt", v2, {**files, "main_v2.py": b"pass\n"})
        updates_rt = plugin_market.check_available_updates(self.paths, include_official=False)
        self.assertEqual(updates_rt["cmd-guard"]["upgrade_state"], "needs_permission")
        p_rt = plugin_market.preview_install(self.paths, "cmd-guard", include_official=False)
        self.assertTrue(p_rt["requires_risk_ack"])
        self.assertTrue(p_rt["command_diff"]["runtime_entry_changed"])
        self.assertTrue(p_rt["permissions_diff"]["expanded"])
        self.assertTrue(any("runtime.entry" in s for s in p_rt["permissions_diff"]["added_summary"]))
        with self.assertRaisesRegex(plugin_market.MarketError, "确认风险"):
            plugin_market.commit_install(self.paths, p_rt["plan_id"], p_rt["plan_hash"], risk_acknowledged=False, install_deps=False)

        # 3) Change mcp_servers args only -> requires_risk_ack=True
        v3 = json.loads(json.dumps(v1))
        v3["version"] = "1.2.0"
        v3["contributes"]["mcp_servers"][0]["args"] = ["--v2", "--extra"]
        self._publish(idx_path, "guard-mkt", v3, files)
        p_mcp = plugin_market.preview_install(self.paths, "cmd-guard", include_official=False)
        self.assertTrue(p_mcp["requires_risk_ack"])
        self.assertTrue(p_mcp["command_diff"]["mcp_servers_changed"])
        self.assertTrue(any("mcp_servers.helper" in s for s in p_mcp["permissions_diff"]["added_summary"]))

        # 4) Change acp_agent args only -> requires_risk_ack=True, succeeds once risk_acknowledged=True
        v4 = json.loads(json.dumps(v1))
        v4["version"] = "1.3.0"
        v4["contributes"]["acp_agent"]["args"] = ["--v2"]
        self._publish(idx_path, "guard-mkt", v4, files)
        p_acp = plugin_market.preview_install(self.paths, "cmd-guard", include_official=False)
        self.assertTrue(p_acp["requires_risk_ack"])
        self.assertTrue(p_acp["command_diff"]["acp_agent_changed"])
        self.assertTrue(any("acp_agent" in s for s in p_acp["permissions_diff"]["added_summary"]))
        committed = plugin_market.commit_install(
            self.paths, p_acp["plan_id"], p_acp["plan_hash"], risk_acknowledged=True, install_deps=False
        )
        self.assertEqual(committed["version"], "1.3.0")


if __name__ == "__main__":
    unittest.main()
