"""What a plugin can hand the core beside its own process: model gateways (``contributes.model_gateways``, their adapter
command and the Claude Code turn relay), a quota source's ``claude_pool`` and ``absent``, a background monitor's alerts to the
owner (``host.alert.*``), the hosting line of 更新 and 能做什么, a settings page's status link, the migration's look at command
lines and what a package leaves out."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO  # The repository on the path, a shell's Bridge settings left out.
from support.world import UnifiedCase, wait_for

from covey.app.panels import about_panel
from covey.app.plugins import plugin_alerts
from covey.app.web import web_plugins
from covey.backends.claude import turn_relay, upstream
from covey.backends.gateway import connection
from covey.backends.gateway.relay import BusyTransport
from covey.cards import system_alert
from covey.core import gateways, plugin_cache, plugin_gateways, plugin_logs, plugin_manifest, plugin_rpc, plugin_store, providers
from covey.core import process, quota, quota_sources
from covey.service import plugin_dev

ADAPTER = '''
import json, sys
call = sys.argv[1]
if call == "resolve":
    print(json.dumps({"ready": True, "base_url": "http://127.0.0.1:18999/route-7", "headers": {"x-route": "7"},
                      "token_file": sys.argv[0].rsplit("/", 1)[0] + "/token"}))
elif call == "ensure-ready":
    print(json.dumps({"ok": True}))
elif call == "discover":
    print(json.dumps({"rows": [{"id": "pro-1", "upstream_id": "team:3:pro-1", "protocol": "openai-responses"}]}))
'''


def manifest(plugin_id="nimbus", gateways_rows=None, **extra) -> dict:
    doc = {
        "manifest_version": 1, "id": plugin_id, "name": "Nimbus 网关", "version": "1.0.0",
        "description": "测试用的模型网关插件", "publisher": "covey-test", "homepage": "", "license": "MIT",
        "official_protocol": True, "risk_notice": "", "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "contributes": {"model_gateways": gateways_rows if gateways_rows is not None else [{
            "id": "nimbus", "display": "Nimbus", "prefix": "nimbus/", "base_url": "https://api.nimbus.example",
            "protocols": ["openai-responses", "anthropic-messages"], "secret_key": "api_key",
            "headers": {"x-tenant": "a"}, "header_envs": {"x-tenant": "NIMBUS_TENANT"},
            "env_from_config": {"NIMBUS_TENANT": "tenant"},
        }]},
        "secrets": [{"key": "api_key", "title": "个人密钥", "description": "", "managed_by": "user", "required": False}],
        "permissions": {"network_hosts": ["api.nimbus.example"], "local_data": False, "connections": [],
                        "write_confirmation": "confirm_always", "risk_level": "low", "summary": ["调用 Nimbus 模型"]},
    }
    doc.update(extra)
    return doc


class ManifestTests(unittest.TestCase):
    def test_a_gateway_entry_is_checked_as_core_gateways_checks_its_own(self):
        parsed = plugin_manifest.parse_manifest_dict(manifest())
        self.assertIn("model_gateway", parsed.slots)
        spec = parsed.model_gateways[0]
        self.assertEqual((spec.id, spec.mode, spec.secret_key, spec.retry_429), ("nimbus", "gateway", "api_key", True))
        self.assertEqual(spec.env_from_config, (("NIMBUS_TENANT", "tenant"),))
        bad = [
            ({"prefix": ""}, "prefix"),  # codex/claude need a prefix
            ({"base_url": "https://elsewhere.example"}, "network_hosts"),  # an upstream not granted
            ({"secret_key": "nope"}, "secrets"),
            ({"turn_env": {"X": "1"}}, "turn_relay"),
            ({"colour": "blue"}, "不认识"),
            ({"adapter": {"command": "adapter.py", "supports": ["teleport"]}}, "supports"),
            ({"adapter": {"command": "adapter.py", "ready_files": ["/etc/passwd"]}}, "data_home"),
        ]
        for change, words in bad:
            row = {**manifest()["contributes"]["model_gateways"][0], **change}
            with self.subTest(change=change), self.assertRaisesRegex(plugin_manifest.ManifestError, words):
                plugin_manifest.parse_manifest_dict(manifest(gateways_rows=[row]))

    def test_the_manifest_knows_the_gateway_fields_the_table_parses_and_install_checks_their_values(self):
        self.assertEqual(plugin_manifest.MODEL_GATEWAY_FIELDS, gateways.FIELDS - {"adapter"})
        row = {**manifest()["contributes"]["model_gateways"][0], "protocol_mode": "sideways"}
        parsed = plugin_manifest.parse_manifest_dict(manifest(gateways_rows=[row]))  # its shape is fine ...
        self.assertEqual(len(gateways.manifest_problems(parsed)), 1)  # ... its value is not: install refuses it
        self.assertIn("protocol_mode", gateways.manifest_problems(parsed)[0])
        self.assertEqual(gateways.manifest_problems(plugin_manifest.parse_manifest_dict(manifest())), [])

    def test_a_turn_relay_needs_a_signal_and_never_names_anthropic_variables(self):
        relay = {"id": "relay", "mode": "turn_relay", "normalize_anthropic": True, "retry_429": False,
                 "turn_env": {"CLAUDE_CODE_DISABLE_REFUSAL_RETRY": "1"},
                 "activate_when": {"config_files": ["${data_home}/relay-gateway.json"], "prefix": "relay/"}}
        parsed = plugin_manifest.parse_manifest_dict(manifest(gateways_rows=[relay]))
        self.assertEqual(parsed.model_gateways[0].activate_when.prefix, "relay/")
        for change, words in (({"activate_when": {}}, "至少"), ({"turn_env": {"ANTHROPIC_BASE_URL": "x"}}, "turn_env"),
                              ({"harnesses": ["codex"]}, "Claude Code"), ({"auth_mode": "env"}, "passthrough")):
            with self.subTest(change=change), self.assertRaisesRegex(plugin_manifest.ManifestError, words):
                plugin_manifest.parse_manifest_dict(manifest(gateways_rows=[{**relay, **change}]))

    def test_background_monitor_needs_a_runtime_and_grants_keep_old_digests(self):
        doc = manifest(contributes={"background_monitor": {"id": "peers", "title": "外部服务巡检"}})
        with self.assertRaisesRegex(plugin_manifest.ManifestError, "runtime"):
            plugin_manifest.parse_manifest_dict(doc)
        doc["runtime"] = {"kind": "python_venv", "entry": ["python3", "run.py"], "activation": "on_startup"}
        self.assertIn("background_monitor", plugin_manifest.parse_manifest_dict(doc).slots)
        perms = manifest()["permissions"]
        plain = plugin_manifest.permissions_digest(perms)
        self.assertEqual(plugin_manifest.permissions_digest({**perms, "home_read": False}), plain)
        self.assertNotEqual(plugin_manifest.permissions_digest({**perms, "home_read": True}), plain)
        diff = plugin_manifest.diff_permissions(perms, {**perms, "system_alerts": True, "home_read": True})
        self.assertTrue(diff["expanded"])
        self.assertEqual(diff["added_grants"], ["system_alerts", "home_read"])
        self.assertIn(plugin_manifest.GRANT_NOTES["home_read"], diff["added_summary"])

    def test_quota_source_claude_pool(self):
        doc = manifest(contributes={"quota_source": {"id": "pool", "command": "quota.py", "claude_pool": True}})
        self.assertTrue(plugin_manifest.parse_manifest_dict(doc).quota_source.claude_pool)


class InstalledPlugin(unittest.TestCase):
    """A data root of its own with one plugin installed and enabled, the Bridge's environment pointing at it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.paths = plugin_store.PluginPaths(self.root / "data", self.root / "state")
        self.enterContext(mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.root / "data")}))
        self.addCleanup(gateways.forget)
        self.addCleanup(plugin_cache.changed)
        self.addCleanup(plugin_gateways.forget_resolved)

    def install(self, doc, files=None, config=None, enabled=True):
        folder = self.paths.plugin_version_dir(doc["id"], doc["version"])
        folder.mkdir(parents=True, exist_ok=True)
        (folder / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(doc, ensure_ascii=False))
        for name, text in (files or {}).items():
            (folder / name).write_text(text)
        if config is not None:
            plugin_store.write_config(self.paths, doc["id"], config)
        plugin_store.upsert_installed(self.paths, doc["id"], {"enabled": enabled, "current_version": doc["version"]})
        return folder


class PluginGatewayTests(InstalledPlugin):
    def test_an_enabled_plugins_gateway_joins_the_table_and_leaves_with_it(self):
        self.install(manifest(), config={"tenant": "team-b"})
        found = gateways.named("nimbus")
        self.assertIsNotNone(found)
        self.assertEqual(found.plugin.plugin_id, "nimbus")
        self.assertEqual(found.auth_mode, "relay_lazy")  # its key is the sealed secret, read by the relay
        self.assertEqual(found.header_dict(), {"x-tenant": "team-b"})  # the plugin's setting under the declared name
        with mock.patch.dict(os.environ, {"NIMBUS_TENANT": "env-wins"}):
            self.assertEqual(found.header_dict(), {"x-tenant": "env-wins"})
        self.assertEqual(providers.provider_of("codex", "nimbus/gpt-x").key, "nimbus")
        with mock.patch("covey.core.plugin_secrets.read_plugin_secrets", return_value={"api_key": "sk-test-fake"}):
            self.assertEqual(gateways.api_key(found), "sk-test-fake")
        plugin_store.upsert_installed(self.paths, "nimbus", {"enabled": False, "current_version": "1.0.0"})
        self.assertIsNone(gateways.named("nimbus"))

    def test_a_plugin_gateway_never_takes_a_name_another_source_has(self):
        self.install(manifest())
        row = {"base_url": "https://api.other.example", "key_env": "OTHER_KEY", "prefix": "other/"}
        gateways.configure({"nimbus": row})
        self.addCleanup(gateways.configure, None)
        self.assertEqual(gateways.named("nimbus").base_url, "https://api.other.example")
        self.assertIsNone(gateways.named("nimbus").plugin)

    def test_the_adapter_command_answers_address_key_and_directory(self):
        row = {"id": "nimbus", "display": "Nimbus", "prefix": "nimbus/", "base_url": "http://127.0.0.1:18999",
               "protocols": ["openai-responses"], "models_path": "/models", "protocol_mode": "default",
               "adapter": {"command": "adapter.py", "ready_files": ["${data_home}/nimbus.json"]}}
        folder = self.install(manifest(gateways_rows=[row], secrets=[]), files={"adapter.py": ADAPTER, "token": "tok-123"})
        os.chmod(folder / "token", 0o600)
        gateway = gateways.named("nimbus")
        self.assertFalse(gateways.ready(gateway))  # no ready file: no command run at all
        (self.root / "data" / "nimbus.json").write_text("{}")
        self.assertTrue(gateways.ready(gateway))
        self.assertEqual(gateways.upstream_url(gateway, "openai-responses"), "http://127.0.0.1:18999/route-7")
        self.assertEqual(connection.token_loader(gateway)(), "tok-123")
        self.assertEqual(connection.gateway_headers(gateway), {"x-route": "7"})
        rows = connection.fetch_models(gateway)
        catalog = connection.parse_catalog(rows, "openai-responses", "default", gateway.protocols)
        self.assertEqual(catalog["pro-1"]["upstream_id"], "team:3:pro-1")

    def test_a_model_of_a_gateway_that_is_gone_is_refused_not_sent_to_the_account(self):
        said = providers.missing_gateway("codex", "nimbus/gpt-x")
        self.assertIn("模型网关插件没有安装或已停用", said)
        self.assertEqual(providers.missing_gateway("codex", "gpt-5"), "")
        self.assertEqual(providers.missing_gateway("codex", "nimbus/gpt-x", native={"nimbus/gpt-x": {}}), "")
        self.install(manifest())
        self.assertEqual(providers.missing_gateway("codex", "nimbus/gpt-x"), "")

    def test_without_429_retries_the_upstream_answer_goes_back_at_once(self):
        answer = mock.MagicMock(status=429, headers={"Content-Type": "application/json"})
        with mock.patch("covey.backends.gateway.relay.send", return_value=(429, answer)) as sent:
            outcome = BusyTransport(retry_429=False).open_upstream("POST", "http://127.0.0.1:1/v1/responses", b"{}", {})
        self.assertEqual((outcome.kind, outcome.status, sent.call_count), ("response", 429, 1))

    def test_invalidate_resolve_cache_clears_target_plugin_only_or_all(self):
        counter_adapter = '''
import json, pathlib, sys
log = pathlib.Path(sys.argv[0]).with_name("calls.txt")
count = int(log.read_text()) + 1 if log.exists() else 1
log.write_text(str(count))
if sys.argv[1] == "resolve":
    print(json.dumps({"ready": True, "headers": {"x-call": str(count)}}))
'''
        row_a = {"id": "nimbus", "display": "Nimbus", "prefix": "nimbus/", "base_url": "http://127.0.0.1:18991",
                 "protocols": ["openai-responses"], "adapter": {"command": "adapter.py", "supports": ["resolve"]}}
        row_b = {"id": "zephyr", "display": "Zephyr", "prefix": "zephyr/", "base_url": "http://127.0.0.1:18992",
                 "protocols": ["openai-responses"], "adapter": {"command": "adapter.py", "supports": ["resolve"]}}
        self.install(manifest(plugin_id="nimbus", gateways_rows=[row_a], secrets=[]), files={"adapter.py": counter_adapter})
        self.install(manifest(plugin_id="zephyr", gateways_rows=[row_b], secrets=[]), files={"adapter.py": counter_adapter})
        gw_a, gw_b = gateways.named("nimbus"), gateways.named("zephyr")
        self.assertEqual(connection.gateway_headers(gw_a), {"x-call": "1"})
        self.assertEqual(connection.gateway_headers(gw_b), {"x-call": "1"})
        # Still cached within 30s.
        self.assertEqual(connection.gateway_headers(gw_a), {"x-call": "1"})
        self.assertEqual(connection.gateway_headers(gw_b), {"x-call": "1"})
        # Invalidate only nimbus: zephyr stays cached.
        plugin_gateways.invalidate_resolve_cache("nimbus")
        self.assertEqual(connection.gateway_headers(gw_a), {"x-call": "2"})
        self.assertEqual(connection.gateway_headers(gw_b), {"x-call": "1"})
        # Invalidate all: both re-resolve.
        plugin_gateways.invalidate_resolve_cache()
        self.assertEqual(connection.gateway_headers(gw_a), {"x-call": "3"})
        self.assertEqual(connection.gateway_headers(gw_b), {"x-call": "2"})

    def test_the_adapter_is_told_its_data_folder_and_the_data_root_whatever_the_bridge_was_started_with(self):
        adapter = '''
import json, os
print(json.dumps({"data_dir": os.environ.get("COVEY_PLUGIN_DATA_DIR", ""),
                  "data_home": os.environ.get("COVEY_DATA_HOME", "")}))
'''
        row = {"id": "nimbus", "display": "Nimbus", "prefix": "nimbus/", "base_url": "http://127.0.0.1:18999",
               "protocols": ["openai-responses"], "adapter": {"command": "adapter.py", "supports": ["resolve"]}}
        self.install(manifest(gateways_rows=[row], secrets=[]), files={"adapter.py": adapter})
        gateway = gateways.named("nimbus")
        with mock.patch.dict(os.environ):
            del os.environ["COVEY_DATA_HOME"]  # A Bridge that found its data root another way.
            told = plugin_gateways.run_adapter(gateway, "where")
        data_dir = self.paths.plugin_data_dir("nimbus").resolve()
        self.assertEqual(told["data_dir"], str(data_dir))
        self.assertEqual(Path(told["data_home"]).resolve(), (self.root / "data").resolve())
        self.assertEqual(data_dir.stat().st_mode & 0o777, 0o700)  # Made for it, the owner's alone.

    def test_a_directory_the_adapter_fails_to_give_keeps_the_last_one_and_only_exit_3_drops_it(self):
        adapter = '''
import json, pathlib, sys
mode = pathlib.Path(sys.argv[0]).with_name("mode").read_text().strip()
if mode == "ok":
    print(json.dumps({"rows": [{"id": "pro-1", "protocol": "openai-responses"}]}))
elif mode == "none":
    print(json.dumps({"rows": []}))
elif mode == "garbage":
    print("not json")
elif mode == "no-rows":
    print(json.dumps({"error": "busy"}))
else:
    sys.exit(3 if mode == "refused" else 1)
'''
        row = {"id": "nimbus", "display": "Nimbus", "prefix": "nimbus/", "base_url": "http://127.0.0.1:18999",
               "protocols": ["openai-responses"], "adapter": {"command": "adapter.py", "supports": ["discover_models"]}}
        folder = self.install(manifest(gateways_rows=[row], secrets=[]), files={"adapter.py": adapter, "mode": "ok"})
        gateway, state = gateways.named("nimbus"), self.root / "state"
        self.assertEqual(set(connection.refresh_catalog(gateway, state, connection.RESPONSES)), {"pro-1"})
        for mode in ("crash", "garbage", "no-rows"):
            (folder / "mode").write_text(mode)
            self.assertEqual(set(connection.refresh_catalog(gateway, state, connection.RESPONSES)), {"pro-1"}, mode)
        with mock.patch.object(plugin_gateways.subprocess, "run", side_effect=subprocess.TimeoutExpired("adapter", 20)):
            self.assertEqual(set(connection.refresh_catalog(gateway, state, connection.RESPONSES)), {"pro-1"})
        log = (state / "nimbus" / "relay.log").read_text()
        self.assertEqual(log.count("nimbus catalog unavailable, the last one read stands in: "), 4)
        self.assertIn("Nimbus 的适配器 20 秒没有答复（discover）", log)
        (folder / "mode").write_text("refused")  # The gateway refused the key: the last directory must not stand in.
        with self.assertRaises(connection.CatalogError) as caught:
            connection.refresh_catalog(gateway, state, connection.RESPONSES)
        self.assertTrue(caught.exception.auth)
        self.assertIn("不认这个密钥（适配器 discover 退出码 3）", str(caught.exception))
        (folder / "mode").write_text("none")  # No models now is an answer: the gateway leaves the launch card.
        self.assertEqual(connection.refresh_catalog(gateway, state, connection.RESPONSES), {})
        self.assertEqual(connection.saved_rows(gateway, state), [])

    def test_secret_and_workbench_actions_trigger_configured_lifecycle_and_clear_resolve_cache(self):
        from covey.app.plugins import manager

        doc = manifest(
            runtime={"kind": "python_venv", "entry": ["python3", "run.py"], "activation": "on_call"},
        )
        doc["contributes"]["settings_pages"] = [{"id": "models", "title": "模型列表"}]
        self.install(doc, files={"run.py": ""})
        mgr = manager.PluginManager(self.paths)
        self.addCleanup(mgr.close)
        events = []
        mgr.add_lifecycle_listener(lambda ev, pid: events.append((ev, pid)))
        fake_runtime = SimpleNamespace(log=lambda _msg: None, plugins=mgr)
        wp = web_plugins.WebPlugins(SimpleNamespace(runtime=fake_runtime, state_dir=self.paths.state_dir))

        with mock.patch("covey.core.plugin_gateways.invalidate_resolve_cache") as inv:
            wp.execute({"action": "secret_set", "plugin_id": "nimbus", "name": "api_key", "value": "sk-fake-12345678"})
            wp.execute({"action": "secret_clear", "plugin_id": "nimbus", "name": "api_key"})
            with mock.patch.object(mgr.supervisor, "call", return_value={"ok": True, "refresh_gateways": True}):
                wp.execute({
                    "action": "workbench_action", "plugin_id": "nimbus", "entry_id": "models",
                    "action_id": "add_model", "client_action_id": "act-gw-1", "payload": {"source": "demo"},
                })
            with mock.patch.object(mgr.supervisor, "call", return_value={"ok": True, "refresh_plugin": True}):
                wp.execute({
                    "action": "workbench_action", "plugin_id": "nimbus", "entry_id": "models",
                    "action_id": "remove_model", "client_action_id": "act-gw-2", "payload": {"id": "demo"},
                })
            with mock.patch.object(mgr.supervisor, "call", return_value={"ok": True, "sections": [], "refresh_gateways": True}):
                wp.execute({"action": "workbench_view", "plugin_id": "nimbus", "entry_id": "models", "route": "models"})
        self.assertEqual(events, [
            ("configured", "nimbus"),
            ("configured", "nimbus"),
            ("configured", "nimbus"),
            ("configured", "nimbus"),
        ])
        self.assertEqual(inv.call_count, 4)

    def test_relay_lazy_plugin_adapter_resolve_headers_reach_all_relays(self):
        import urllib.request
        from covey.backends.gateway.catalog import PLACEHOLDER_KEY, gateway_relay
        from covey.backends.gateway.relay import read_http_body
        from covey.core.http_upstream import opener as build_opener
        from covey.core.serving import LoopbackServer

        seen = []

        def fake_upstream(handler, body):
            seen.append((handler.path, {k.lower(): v for k, v in handler.headers.items()}))
            if handler.path.endswith("/responses"):
                sse = (
                    b'data: {"type":"response.output_text.delta","delta":"ok"}\n\n'
                    b'data: {"type":"response.completed","response":{"id":"r1","status":"completed",'
                    b'"output":[{"type":"message","role":"assistant","content":[{"type":"output_text","text":"ok"}]}]}}\n\n'
                    b'data: [DONE]\n\n'
                )
                handler.send_response(200)
                handler.send_header("Content-Type", "text/event-stream")
                handler.send_header("Content-Length", str(len(sse)))
                handler.end_headers()
                handler.wfile.write(sse)
            else:
                out = json.dumps({"ok": True}).encode("utf-8")
                handler.send_response(200)
                handler.send_header("Content-Type", "application/json")
                handler.send_header("Content-Length", str(len(out)))
                handler.end_headers()
                handler.wfile.write(out)

        def post(url, payload, extra=None):
            req = urllib.request.Request(
                url,
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json", **(extra or {})},
                method="POST",
            )
            with build_opener(direct=True).open(req, timeout=10) as resp:
                return resp.status

        with LoopbackServer(fake_upstream, "lazy-hdr-up", read_body=read_http_body, verbs=("POST",)) as up:
            adapter_code = (
                "import json, sys\n"
                "if sys.argv[1] == 'resolve':\n"
                f"    print(json.dumps({{'ready': True, 'base_url': {up.base_url!r}, "
                "'headers': {'x-relay-passthrough': 'off', 'x-workspace-route': 'ws-9'}, 'token': 'tok-lazy-9'}))\n"
            )
            # 1) Bridged Responses gateway: codex (BusyRelay), claude (AnthropicResponsesBridge), agy (GeminiResponsesBridge)
            bridged_row = {
                "id": "lazyresp", "display": "LazyResp", "prefix": "lr/", "base_url": up.base_url,
                "protocols": ["openai-responses"], "allow_bridge": True, "auth_mode": "relay_lazy",
                "headers": {"x-static": "1"},
                "adapter": {"command": "adapter.py", "supports": ["resolve"]},
            }
            # 2) Direct passthrough gateway: claude (Anthropic PassthroughRelay) and agy (GenAI PassthroughRelay)
            direct_row = {
                "id": "lazydir", "display": "LazyDir", "prefix": "ld/", "base_url": up.base_url,
                "protocols": ["anthropic-messages", "genai"], "allow_bridge": False, "auth_mode": "relay_lazy",
                "headers": {"x-static": "2"},
                "adapter": {"command": "adapter.py", "supports": ["resolve"]},
            }
            self.install(
                manifest(plugin_id="lazyhdr", gateways_rows=[bridged_row, direct_row], secrets=[]),
                files={"adapter.py": adapter_code},
            )
            gw_b = gateways.named("lazyresp")
            gw_d = gateways.named("lazydir")
            with gateway_relay(None, gw_b, self.paths.state_dir, "codex", model="m1", effort="high") as (relay, _):
                self.assertEqual(post(relay.base_url + "/v1/responses", {"model": "m1", "input": []},
                                      {"Authorization": "Bearer " + PLACEHOLDER_KEY, "X-Relay-Passthrough": "on"}), 200)
            with gateway_relay(None, gw_b, self.paths.state_dir, "claude", model="m1", effort="high") as (srv, _):
                self.assertEqual(post(srv.base_url + "/v1/messages",
                                      {"model": "m1", "stream": False, "messages": [{"role": "user", "content": "hi"}]}), 200)
            with gateway_relay(None, gw_b, self.paths.state_dir, "agy", model="m1", effort="high") as (srv, _):
                self.assertEqual(post(srv.base_url + "/v1beta/models/m1:generateContent",
                                      {"contents": [{"role": "user", "parts": [{"text": "hi"}]}]}), 200)
            with gateway_relay(None, gw_d, self.paths.state_dir, "claude", model="m1", effort="high") as (srv, _):
                self.assertEqual(post(srv.base_url + "/v1/messages", {"model": "m1", "messages": []},
                                      {"X-Relay-Passthrough": "on"}), 200)
            with gateway_relay(None, gw_d, self.paths.state_dir, "agy", model="m1", effort="high") as (srv, _):
                self.assertEqual(post(srv.base_url + "/v1beta/models/m1:generateContent", {"contents": []}), 200)

        self.assertEqual(len(seen), 5)
        for idx, (_path, hdrs) in enumerate(seen):
            with self.subTest(relay_index=idx):
                self.assertEqual(hdrs.get("x-relay-passthrough"), "off")
                self.assertEqual(hdrs.get("x-workspace-route"), "ws-9")
                self.assertEqual(hdrs.get("x-static"), "1" if idx < 3 else "2")
                if idx == 4:
                    self.assertEqual(hdrs.get("x-goog-api-key"), "tok-lazy-9")
                else:
                    self.assertEqual(hdrs.get("authorization"), "Bearer tok-lazy-9")


class GatewaysDirtyTests(UnifiedCase):
    """A plugin's ``gateways.dirty`` (its background probe of the models ended, say) reaches the launch card now."""

    def test_the_gateways_are_read_again_at_once_then_at_most_once_a_window_for_each_plugin(self):
        from covey.app import unified

        self.enterContext(mock.patch.object(unified, "GATEWAYS_DIRTY_SECONDS", 0.5))
        synced = []
        self.enterContext(mock.patch.object(self.app, "_sync_plugin_gateways",
                                            side_effect=lambda pid: synced.append((pid, time.monotonic()))))
        dropped = self.enterContext(mock.patch.object(plugin_gateways, "invalidate_resolve_cache"))
        self.app._on_plugin_notification("nimbus", "gateways.dirty", {})
        wait_for(self, lambda: len(synced) == 1, timeout=5)
        for _ in range(4):  # A probe saying so after each model: one more re-read when the window is up.
            self.app._on_plugin_notification("nimbus", "gateways.dirty", {})
        self.app._on_plugin_notification("zephyr", "gateways.dirty", {})  # Another plugin has a window of its own.
        wait_for(self, lambda: len(synced) == 3, timeout=5)
        time.sleep(0.7)
        self.assertEqual(sorted(pid for pid, _ in synced), ["nimbus", "nimbus", "zephyr"])
        first, second = [at for pid, at in synced if pid == "nimbus"]
        self.assertGreaterEqual(second - first, 0.4)
        self.assertEqual(dropped.call_count, 6 + 3)  # Each notice drops the kept resolve answers, and each re-read.
        self.assertIn("plugin nimbus gateways.dirty: its model gateways are read again", "\n".join(self.logs))


class TurnRelayTests(InstalledPlugin):
    def relay(self, **change):
        fields = {"name": "relay", "plugin_id": "relay", "display": "Relay", "base_url": "https://up.example",
                  "normalize_anthropic": True, "turn_env": (("CLAUDE_CODE_DISABLE_REFUSAL_RETRY", "1"),),
                  "config_files": (str(self.root / "data" / "relay-gateway.json"),), "prefix": "relay/"}
        return plugin_gateways.TurnRelay(**{**fields, **change})

    def turn(self, model, relays, env=None):
        ctx = SimpleNamespace(model=model, options={}, state_dir=self.root / "state", device="")
        with mock.patch.object(plugin_gateways, "turn_relays", return_value=relays), \
                mock.patch.object(turn_relay, "device_of", return_value=""), \
                mock.patch("dataclasses.replace", side_effect=lambda obj, **kw: SimpleNamespace(**{**vars(obj), **kw})):
            with turn_relay.plugin_turn(ctx, env or {"HOME": str(self.root)}) as (next_ctx, next_env):
                return next_ctx, next_env

    def test_a_relay_takes_the_turn_only_on_one_of_its_signals(self):
        untouched_ctx, untouched_env = self.turn("claude-opus-5", (self.relay(),))
        self.assertNotIn(upstream.SETTINGS_ENV, untouched_ctx.options)
        self.assertNotIn("CLAUDE_CODE_DISABLE_REFUSAL_RETRY", untouched_env)
        self.assertNotIn(turn_relay.RELAY_ENDPOINT_ENV, untouched_env)
        self.assertNotIn(turn_relay.RELAY_UPSTREAM_ENV, untouched_env)
        ctx, env = self.turn("relay/claude-opus-5", (self.relay(),))
        self.assertEqual(ctx.model, "claude-opus-5")
        settings = ctx.options[upstream.SETTINGS_ENV]
        self.assertTrue(settings["ANTHROPIC_BASE_URL"].startswith("http://127.0.0.1:"))
        self.assertEqual((settings["CLAUDE_CODE_DISABLE_REFUSAL_RETRY"], env["CLAUDE_CODE_DISABLE_REFUSAL_RETRY"]), ("1", "1"))
        self.assertEqual(env[turn_relay.RELAY_ENDPOINT_ENV], settings["ANTHROPIC_BASE_URL"])
        self.assertEqual(env[turn_relay.RELAY_UPSTREAM_ENV], "https://up.example")
        self.assertNotIn(turn_relay.RELAY_ENDPOINT_ENV, settings)
        self.assertNotIn(turn_relay.RELAY_UPSTREAM_ENV, settings)
        config = self.root / "data" / "relay-gateway.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"url": "https://from-config.example"}))
        config.chmod(0o600)
        ctx, env_cfg = self.turn("claude-opus-5", (self.relay(),))
        self.assertIn(upstream.SETTINGS_ENV, ctx.options)
        self.assertEqual(env_cfg[turn_relay.RELAY_ENDPOINT_ENV], ctx.options[upstream.SETTINGS_ENV]["ANTHROPIC_BASE_URL"])
        self.assertEqual(env_cfg[turn_relay.RELAY_UPSTREAM_ENV], "https://from-config.example")
        config.write_text(json.dumps({"enabled": False}))
        ctx, _env = self.turn("claude-opus-5", (self.relay(),))
        self.assertNotIn(upstream.SETTINGS_ENV, ctx.options)

    def test_where_the_relay_sends_follows_the_turns_own_address_first(self):
        relay = self.relay()
        log = []
        self.assertEqual(turn_relay._activated(relay, SimpleNamespace(model="relay/x"), {"ANTHROPIC_BASE_URL": "https://own.example/"},
                                               log.append), "https://own.example")
        with mock.patch.object(upstream, "settings_upstream", return_value=""):
            self.assertEqual(turn_relay._activated(relay, SimpleNamespace(model="relay/x"), {}, log.append), "https://up.example")
        wrapper = self.relay(config_files=(), prefix="", wrapper_gateway_status=True)
        with mock.patch.object(upstream, "gateway_status", return_value=""):
            self.assertEqual(turn_relay._activated(wrapper, SimpleNamespace(model="x"), {}, log.append), "")
        with mock.patch.object(upstream, "gateway_status", side_effect=upstream.Unavailable("down")):
            self.assertEqual(turn_relay._activated(wrapper, SimpleNamespace(model="x"), {}, log.append), "")
        self.assertIn("skipped=upstream_unavailable detail=Unavailable", log)


class QuotaTests(InstalledPlugin):
    def test_absent_is_kept_as_absent_and_claude_pool_marks_the_claude_source(self):
        with self.assertRaises(quota_sources.SourceError) as caught:
            quota_sources._decode(b'{"status": "absent"}')
        self.assertTrue(caught.exception.absent)
        doc = manifest(contributes={"quota_source": {"id": "pool", "command": "quota.py", "claude_pool": True}})
        self.install(doc, files={"quota.py": 'print(\'{"status": "absent"}\')'})
        found, problems = quota_sources.plugin_sources()
        self.assertEqual(problems, [])
        source = next(s for s in found if s.id == "pool")
        self.assertTrue(source.claude)
        store = quota.Store(self.root / "state")
        entry = quota_sources.take(store, source)
        self.assertTrue(entry.get("absent"))


class FakeMessenger:
    def __init__(self):
        self.sent, self.patched = [], []

    def send_message(self, profile, chat, text, key, *, voice, card=None, on_card=None):
        self.sent.append((chat, text, key, card))
        if on_card is not None:
            on_card("om_card_1")
        return True

    def deliver_card(self, op, profile, *, message_id, card):
        self.patched.append((op, message_id, card))
        return True


class AlertTests(InstalledPlugin):
    def alerts(self, granted=True, channel=("feishu", False)):
        doc = manifest(gateways_rows=None, contributes={"background_monitor": {"id": "peers", "title": "外部服务巡检"}},
                       runtime={"kind": "python_venv", "entry": ["python3", "run.py"], "activation": "on_startup"})
        doc["permissions"] = {**doc["permissions"], "system_alerts": granted}
        doc.pop("secrets")
        self.install(doc, files={"run.py": ""})
        self.messenger = FakeMessenger()
        runtime = SimpleNamespace(log=lambda line: None, access=SimpleNamespace(notify_chat=lambda: "oc_owner"))
        voice = SimpleNamespace(safe_key=lambda value: value)
        self.enterContext(mock.patch("covey.app.channels.plain_presenter.deliver_system_notice", return_value=channel))
        return plugin_alerts.PluginAlerts(runtime, self.messenger, voice, self.paths, SimpleNamespace(profile="p"))

    def test_a_granted_alert_is_one_card_redrawn_in_place_once_resolved(self):
        alerts = self.alerts()
        params = {"alert_id": "db", "idempotency_key": "db-1", "level": "error", "title": "数据库", "summary": "连不上",
                  "since": time.time() - 600}
        sent = alerts.handle("nimbus", "host.alert.send", params)
        self.assertEqual((sent["sent"], sent["channel"], sent["supports_update"]), (True, "feishu", True))
        self.assertEqual(alerts.handle("nimbus", "host.alert.send", params)["delivery_id"], sent["delivery_id"])
        self.assertEqual(len(self.messenger.sent), 1)  # the same key sends once
        self.assertIn("数据库 不可用", json.dumps(self.messenger.sent[0][3], ensure_ascii=False))
        done = alerts.handle("nimbus", "host.alert.update", {"delivery_id": sent["delivery_id"], "level": "resolved"})
        self.assertTrue(done["ok"])
        self.assertIn("已恢复 · 断了 10 分钟", json.dumps(self.messenger.patched[0][2], ensure_ascii=False))

    def test_no_grant_no_alert_and_a_channel_without_cards_cannot_redraw(self):
        alerts = self.alerts(granted=False)
        with self.assertRaises(plugin_rpc.PluginRpcError) as caught:
            alerts.handle("nimbus", "host.alert.send", {"alert_id": "x", "title": "t"})
        self.assertEqual(caught.exception.code, plugin_rpc.ERR_PERMISSION_DENIED)

    def test_plain_channel_and_rate_limit(self):
        alerts = self.alerts(channel=("wechat", True))
        sent = alerts.handle("nimbus", "host.alert.send", {"alert_id": "x", "title": "t", "idempotency_key": "k0"})
        self.assertEqual((sent["sent"], sent["channel"], sent["supports_update"]), (True, "wechat", False))
        self.assertEqual(alerts.handle("nimbus", "host.alert.update", {"delivery_id": sent["delivery_id"]}),
                         {"ok": False, "reason": "unsupported"})
        for n in range(1, plugin_alerts.MAX_PER_MINUTE):
            alerts.handle("nimbus", "host.alert.send", {"alert_id": "x", "title": "t", "idempotency_key": f"k{n}"})
        with self.assertRaises(plugin_rpc.PluginRpcError) as caught:
            alerts.handle("nimbus", "host.alert.send", {"alert_id": "x", "title": "t", "idempotency_key": "k-more"})
        self.assertEqual(caught.exception.code, plugin_rpc.ERR_RATE_LIMITED)

    def test_cards_say_what_broke_and_how_long(self):
        down = system_alert.alert_card("群晖（小娜）", "warning", "响应慢", 0)
        self.assertIn("群晖（小娜）有异常", json.dumps(down, ensure_ascii=False))
        self.assertEqual(system_alert.outage(2 * 3600 + 300), "2 小时 5 分钟")


SEEING_PLUGIN = """
import json, os, sys
seen = {}
def send(obj):
    sys.stdout.write(json.dumps(obj) + "\\n"); sys.stdout.flush()
for line in sys.stdin:
    msg = json.loads(line)
    method, rid, params = msg.get("method"), msg.get("id"), msg.get("params") or {}
    if method == "shutdown":
        break
    if method == "initialize":
        seen = {"init": params, "user_home": os.environ.get("COVEY_USER_HOME", ""), "home": os.environ["HOME"]}
        send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "version": params.get("version")}})
        send({"jsonrpc": "2.0", "method": "plugin.status", "params": {"state": "error", "summary": "3 个服务连不上"}})
    elif method == "ping":
        send({"jsonrpc": "2.0", "id": rid, "result": {"pong": True}})
    elif method == "seen":
        send({"jsonrpc": "2.0", "id": rid, "result": seen})
    elif method == "settings.check":
        send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "message": "能连上", "warning": "版本旧了，缺遥测"}})
    elif rid is not None:
        send({"jsonrpc": "2.0", "id": rid, "result": {}})
"""


class RuntimeGrantTests(unittest.TestCase):
    def test_what_a_plugin_is_handed_follows_what_it_declared_and_its_reports_reach_its_row(self):
        from covey.app.plugins import manager
        from covey.core import plugin_catalog
        from test_plugin_runtime import install_fake_plugin

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        paths = plugin_store.resolve_paths(data_home=root / "data", state_dir=root / "state")
        plugin_store.ensure_layout(paths)
        folder = install_fake_plugin(paths, "seer", "1.0.0", script=SEEING_PLUGIN)
        doc = json.loads((folder / plugin_manifest.MANIFEST_FILENAME).read_text())
        doc["permissions"].update(home_read=True, system_alerts=True)  # local_data is already granted
        (folder / plugin_manifest.MANIFEST_FILENAME).write_text(json.dumps(doc))
        record = plugin_store.get_installed(paths, "seer")
        plugin_store.upsert_installed(paths, "seer", {**record, "permissions_digest": plugin_manifest.permissions_digest(doc["permissions"])})
        plugin_cache.changed()
        mgr = manager.PluginManager(paths)
        self.addCleanup(mgr.close)
        mgr.supervisor.start_plugin("seer")
        seen = mgr.supervisor.call("seer", "seen", {})
        self.assertEqual(seen["user_home"], str(Path.home()))
        self.assertNotEqual(seen["home"], str(Path.home()))  # HOME stays the plugin's own
        self.assertEqual(seen["init"]["host_capabilities"], {"alerts": True})
        self.assertEqual((seen["init"]["data_home"], seen["init"]["state_dir"]), (str(root / "data"), str(root / "state")))
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and not mgr.supervisor.get_managed("seer").snapshot()["report"]:
            time.sleep(0.05)
        row = next(item for item in plugin_catalog.project_installed_plugins(
            paths, runtime_states=mgr.supervisor.all_snapshots()) if item["id"] == "seer")
        self.assertEqual((row["status_note"], row["attention"]), ("3 个服务连不上", True))
        saved = mgr.save_config("seer", {"base_url": "https://api.example.com", "reply_prefix": ""})
        self.assertEqual((saved["ok"], saved["check_warning"]), (True, "版本旧了，缺遥测"))


class HostingAndPageTests(unittest.TestCase):
    def test_the_hosting_line_says_what_covey_doctor_says_and_names_an_extensions_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boot-installation.json").write_text(json.dumps({"mode": "acme-hook", "config": str(root / "boot.json"),
                                                                     "display": "开发机开机自启与保活"}))
            ready = {"status": "ready", "mode": "acme-hook", "display": "开发机开机自启与保活"}
            with mock.patch("covey.service.doctor._boot_report", return_value=dict(ready)):
                about_panel._hosting.clear()
                row = about_panel.hosting(root)
            self.assertEqual(row, {"status": "ok", "summary": "开机会自动拉起（开发机开机自启与保活）", "next": ""})
            with mock.patch("covey.service.doctor.boot_report", side_effect=AssertionError("read again")):
                self.assertEqual(about_panel.hosting(root), row)  # kept HOSTING_SECONDS
            about_panel._hosting.clear()
            (root / "boot-installation.json").unlink()
            self.assertEqual(about_panel.hosting(root)["status"], "warn")

    def test_a_status_link_is_https_or_this_machine(self):
        self.assertEqual(web_plugins._safe_link_url("https://board.example/me"), "https://board.example/me")
        self.assertEqual(web_plugins._safe_link_url("http://127.0.0.1:7796/"), "http://127.0.0.1:7796/")
        for raw in ("http://board.example/", "javascript:alert(1)", "file:///etc/passwd", "https://a b"):
            self.assertEqual(web_plugins._safe_link_url(raw), "", raw)
        tree = web_plugins.WebPlugins._sanitize_workbench_tree(
            {"type": "status", "link_url": "http://203.0.113.9/"}, SimpleNamespace(sanitize=lambda text: text))
        self.assertNotIn("link_url", tree)

    def test_status_copy_text_and_label_pass_through_workbench_sanitizer(self):
        ring = SimpleNamespace(sanitize=lambda text: text.replace("SECRET_TOKEN", plugin_logs.REDACTED))
        raw = {
            "ok": True,
            "sections": [{
                "id": "onboard",
                "kind": "fields",
                "fields": [{
                    "key": "connect_cmd",
                    "type": "status",
                    "label": "在 Mac 终端粘贴执行",
                    "status_text": "待完成",
                    "tone": "wait",
                    "copy_text": "ssh devbox 'cat ~/.config/covey/mac-connect.sh' | bash -s -- SECRET_TOKEN",
                    "copy_label": "复制接入命令",
                }],
            }],
        }
        tree = web_plugins.WebPlugins._sanitize_workbench_tree(raw, ring)
        field = tree["sections"][0]["fields"][0]
        self.assertEqual(
            field["copy_text"],
            "ssh devbox 'cat ~/.config/covey/mac-connect.sh' | bash -s -- ***",
        )
        self.assertEqual(field["copy_label"], "复制接入命令")


class MigrateAndPackTests(unittest.TestCase):
    def test_a_path_a_running_command_names_is_in_use(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "share" / "tool"
            copy.mkdir(parents=True)
            script = copy / "tool.py"
            script.write_text("import time\ntime.sleep(30)\n")
            idle = Path(tmp) / "bin" / "other"
            running = subprocess.Popen([sys.executable, str(script)], start_new_session=True)
            self.addCleanup(running.wait)
            self.addCleanup(running.kill)
            deadline = time.monotonic() + 5
            found = set()
            while time.monotonic() < deadline and not found:
                found = process.paths_in_commands([copy, idle])
                time.sleep(0.05)
            self.assertEqual(found, {copy})
            # The script was read and closed: the open files alone would call it unused.
            self.assertNotIn(copy, process.paths_in_use(copy.parent))

    def test_a_package_leaves_out_the_plugins_own_tests_and_market_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel in ("covey-plugin.json", "run.py", "market-meta.json", "tests/test_run.py", "lib/tests/data.json",
                        "lib/market-meta.json"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("{}")
            kept = sorted(rel.as_posix() for _path, rel in plugin_dev._collect_pack_files(root))
            self.assertEqual(kept, ["covey-plugin.json", "lib/market-meta.json", "lib/tests/data.json", "run.py"])
            loaded = importlib.util.spec_from_file_location("pack_plugin_under_test", REPO / "scripts" / "pack_plugin.py")
            pack_plugin = importlib.util.module_from_spec(loaded)
            self.enterContext(mock.patch.dict(sys.modules, {"pack_plugin_under_test": pack_plugin}))
            loaded.loader.exec_module(pack_plugin)
            self.assertEqual(sorted(rel.as_posix() for _path, rel in pack_plugin._collect_source_files(root)), kept)


if __name__ == "__main__":
    unittest.main()
