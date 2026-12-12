"""模型网关的配置（core/gateways.py）：harnesses.json 的 gateways、按协议自动推导、向前与回滚兼容、校验、冲突，以及没有网关时 dsh 和供应商的样子。"""
from __future__ import annotations

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from covey.backends.dsh.bridge import DshBackend, NO_GATEWAY
from covey.core import gateways, plugin_catalog, providers, same_account
from covey.core.extensions import Extension, ExtensionError

OWN = {"display": "MyGW", "prefix": "mygw/", "base_url": "https://gw.example/", "key_env": "MYGW_KEY",
       "headers": {"x-source": "bridge"}, "harnesses": ["codex", "dsh"], "quota_pattern": "over quota",
       "busy_hint": "看一下用量页"}


class ConfiguredGatewayTest(unittest.TestCase):
    def tearDown(self):
        gateways.configure(None)
        gateways.configure_quotas(None)
        gateways.forget()

    def test_a_gateway_from_harnesses_json_becomes_a_provider_and_owns_its_prefix(self):
        before = {g.name for g in gateways.all_gateways()}
        gateways.configure({"mygw": OWN})
        gw = gateways.named("mygw")
        self.assertEqual((gw.display, gw.url(), gw.header_dict()), ("MyGW", "https://gw.example", {"x-source": "bridge"}))
        self.assertIs(gateways.for_model("codex", "mygw/gpt-6").name == "mygw", True)
        self.assertIsNone(gateways.for_model("dsh", "mygw/gpt-6"))  # dsh's ids carry no prefix.
        self.assertEqual(providers.provider_of("codex", "mygw/gpt-6").name, "MyGW")
        self.assertEqual(providers.menu_name(providers.provider_of("dsh", "x"), "DeepSeek Harness"),
                         "MyGW" if "acme" not in before else providers.menu_name(providers.provider_of("dsh", "x"), ""))
        self.assertTrue(gw.quota_text("403: Over Quota"))
        self.assertTrue(gateways.quota_text("403: Over Quota"))
        self.assertIn("MyGW 个人密钥未配置：写入 ~/.config/harness-bridge/mygw-api-key（权限 600）或设置 MYGW_KEY", gw.missing_key)

    def test_a_retired_harness_an_older_entry_still_names_is_left_out(self):
        # Pi was retired (T766): an extension's manifest or a harnesses.json written before still says "pi".
        gw = gateways.parse("mygw", {**OWN, "harnesses": ["codex", "pi", "dsh"]}, "")
        self.assertEqual(gw.harnesses, ("codex", "dsh"))
        dsh_only = gateways.parse("dshgw", {**OWN, "prefix": "", "harnesses": ["pi", "dsh"]}, "")
        self.assertEqual((dsh_only.harnesses, dsh_only.prefix), (("dsh",), ""))
        # Omitted or empty harnesses auto-derives from default protocols (openai-responses + anthropic-messages) + bridge.
        derived_omitted = gateways.parse("mygw", {k: v for k, v in OWN.items() if k != "harnesses"}, "")
        self.assertEqual(derived_omitted.harnesses, ("codex", "claude", "agy", "dsh"))
        derived_empty = gateways.parse("mygw", {**OWN, "harnesses": []}, "")
        self.assertEqual(derived_empty.harnesses, ("codex", "claude", "agy", "dsh"))

    def test_protocol_derivation_and_bridge_control(self):
        # Responses-only with bridge enabled covers all four Harnesses.
        resp_bridged = gateways.parse("resp", {
            "display": "Resp", "prefix": "resp/", "base_url": "https://resp.example", "key_env": "RESP_KEY",
            "protocols": ["openai-responses"], "allow_bridge": True,
        }, "")
        self.assertEqual(resp_bridged.harnesses, ("codex", "claude", "agy", "dsh"))
        self.assertEqual(resp_bridged.wire_for("codex"), ("openai-responses", False))
        self.assertEqual(resp_bridged.wire_for("claude"), ("openai-responses", True))
        self.assertEqual(resp_bridged.wire_for("agy"), ("openai-responses", True))
        self.assertEqual(resp_bridged.wire_for("dsh"), ("openai-responses", True))

        # Responses-only with allow_bridge=False narrows to codex only.
        resp_native = gateways.parse("respn", {
            "display": "RespN", "prefix": "respn/", "base_url": "https://resp.example", "key_env": "RESP_KEY",
            "protocols": ["openai-responses"], "allow_bridge": False,
        }, "")
        self.assertEqual(resp_native.harnesses, ("codex",))
        self.assertEqual(resp_native.wire_for("claude"), ("", False))

        # Anthropic-only covers claude and dsh natively (never codex/agy).
        anth_only = gateways.parse("anth", {
            "display": "Anth", "prefix": "anth/", "base_url": "https://anth.example", "key_env": "ANTH_KEY",
            "protocols": ["anthropic"], "normalize_anthropic": True,
        }, "")
        self.assertEqual(anth_only.protocols, ("anthropic-messages",))
        self.assertEqual(anth_only.harnesses, ("claude", "dsh"))
        self.assertEqual(anth_only.wire_for("claude"), ("anthropic-messages", False))
        self.assertTrue(anth_only.normalize_anthropic)

        # GenAI-only covers agy natively.
        genai_only = gateways.parse("gem", {
            "display": "Gem", "prefix": "gem/", "base_url": "https://gem.example", "key_env": "GEM_KEY",
            "protocols": ["genai"],
        }, "")
        self.assertEqual(genai_only.harnesses, ("agy",))
        self.assertEqual(genai_only.wire_for("agy"), ("genai", False))

        # Per-protocol URL mapping overrides base_url for specific wire protocols.
        split = gateways.parse("split", {
            "display": "Split", "prefix": "split/", "base_url": "https://base.example", "key_env": "SPLIT_KEY",
            "protocols": {"openai-responses": "https://resp.example/api/", "anthropic-messages": "https://anth.example/"},
        }, "")
        self.assertEqual(split.url_for("openai-responses"), "https://resp.example/api")
        self.assertEqual(split.url_for("anthropic-messages"), "https://anth.example")
        self.assertEqual(split.url_for("genai"), "https://base.example")

    def test_four_harness_providers_quota_and_same_account(self):
        gateways.configure({"uni": {
            "display": "UniGW", "prefix": "uni/", "base_url": "https://uni.example", "key_env": "UNI_KEY",
            "protocols": ["openai-responses", "anthropic-messages"], "quota_pattern": "daily quota",
        }})
        for harness in ("codex", "claude", "agy"):
            self.assertEqual(gateways.for_model(harness, "uni/m1").name, "uni")
            self.assertEqual(providers.provider_of(harness, "uni/m1").name, "UniGW")
            self.assertEqual(gateways.quota_gateway(harness, "uni/m1").name, "uni")
        gw = gateways.named("uni")
        with mock.patch.dict(os.environ, {"UNI_KEY": "secret-uni-key"}, clear=False):
            self.assertTrue(gateways.ready(gw))
            self.assertEqual(
                same_account.gateway_login(gw, harness="claude"),
                ("https://uni.example", same_account.digest("secret-uni-key")),
            )
        # Shared quota routing also works for claude/agy.
        gateways.configure_quotas({"uni": {"shared": ["alt/"], "instead": ["Claude"]}})
        self.assertEqual(gateways.quota_gateway("claude", "alt/m2").name, "uni")
        self.assertEqual(gateways.quota_gateway("agy", "alt/m2").name, "uni")

    def test_relay_lazy_and_adapter_readiness(self):
        mod_name = "tests._fake_gw_adapter_unit"
        fake_mod = types.ModuleType(mod_name)
        fake_mod.is_ready = lambda gw, env=None: True
        sys.modules[mod_name] = fake_mod
        self.addCleanup(sys.modules.pop, mod_name, None)

        gw = gateways.parse("lazy", {
            "display": "LazyGW", "prefix": "lazy/", "base_url": "http://127.0.0.1:18446/api",
            "models_path": "/models", "protocol_mode": "default", "auth_mode": "relay_lazy",
            "adapter": mod_name, "protocols": ["openai-responses"],
        }, "")
        self.assertEqual(gw.auth_mode, "relay_lazy")
        self.assertEqual(gw.models_path, "/models")
        self.assertEqual(gw.protocol_mode, "default")
        self.assertEqual(gw.key_env, "")
        self.assertTrue(gateways.ready(gw))
        self.assertIsNone(same_account.gateway_login(gw))

    def test_same_account_compares_the_adapters_run_time_address(self):
        mod_name = "tests._fake_gw_route_unit"
        fake_mod = types.ModuleType(mod_name)
        fake_mod.base_url = lambda gw, env, protocol: "https://gw.example/route/" + protocol
        sys.modules[mod_name] = fake_mod
        self.addCleanup(sys.modules.pop, mod_name, None)
        gw = gateways.parse("routed", {**OWN, "adapter": mod_name, "protocols": ["openai-responses"]}, "")
        with mock.patch.dict(os.environ, {"MYGW_KEY": "secret-routed-key"}, clear=False):
            self.assertEqual(same_account.gateway_login(gw, harness="codex"),
                             ("https://gw.example/route/openai-responses", same_account.digest("secret-routed-key")))

            def not_set_up(gw, env, protocol):
                raise ValueError("路由未配置")

            fake_mod.base_url = not_set_up
            with self.assertLogs("covey.core.same_account", "WARNING"):
                self.assertIsNone(same_account.gateway_login(gw, harness="codex"))

    def test_forward_compatibility_and_rollback_safe_config(self):
        # strict=False (used by configure()) logs and ignores future fields & future harnesses instead of crashing.
        gateways.configure({"future": {
            **OWN,
            "harnesses": ["codex", "claude", "future-harness"],
            "future_toggle": True,
        }})
        gw = gateways.named("future")
        self.assertEqual(gw.harnesses, ("codex", "claude"))

        # rollback_safe_config strips extended fields, clamps harnesses to codex/dsh, and drops key_env-less entries.
        safe, notes = gateways.rollback_safe_config({
            "mixed": {**OWN, "harnesses": ["codex", "claude", "agy", "dsh"], "protocols": ["openai-responses"], "allow_bridge": True},
            "claude_only": {**OWN, "harnesses": ["claude"], "protocols": ["anthropic-messages"]},
            "lazy_only": {"display": "Lazy", "prefix": "lz/", "base_url": "http://127.0.0.1:9000", "auth_mode": "relay_lazy", "key_file": "/tmp/k"},
        })
        self.assertEqual(list(safe), ["mixed"])
        self.assertEqual(safe["mixed"]["harnesses"], ["codex", "dsh"])
        self.assertNotIn("protocols", safe["mixed"])
        self.assertNotIn("allow_bridge", safe["mixed"])
        self.assertTrue(any("claude_only" in n for n in notes))
        self.assertTrue(any("lazy_only" in n for n in notes))

    def test_plugin_catalog_exposes_gateway_details_and_deduplicates_providers(self):
        with tempfile.TemporaryDirectory() as td:
            pkg_dir = Path(td) / "demo_ext"
            pkg_dir.mkdir()
            (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
            (pkg_dir / "manifest.py").write_text(
                'TITLE = "Demo"\n'
                'PROVIDERS = [{"harness": "claude", "key": "demo", "name": "Demo", '
                '"prefix": "demo/", "access": "Demo 个人密钥"}]\n'
                'GATEWAYS = {"demo": {"display": "Demo 网关", "prefix": "demo/", '
                '"base_url": "https://demo.example", "key_env": "DEMO_KEY", '
                '"protocols": ["openai-responses"], "allow_bridge": True}}\n',
                encoding="utf-8",
            )
            env_map = {"COVEY_EXTENSION_PATH": td, "COVEY_EXTENSIONS": "demo_ext"}
            rows = plugin_catalog.project_core_hooks(env_map=env_map, root=Path(td))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["status_note"], "")
            details = rows[0]["core_hook_details"]
            self.assertEqual(details["gateways"], [{"key": "demo", "display": "Demo 网关"}])
            self.assertEqual(details["gateway_details"][0]["harnesses"], ["codex", "claude", "agy", "dsh"])
            self.assertEqual(details["gateway_details"][0]["protocols"], ["openai-responses"])
            self.assertEqual(details["providers"], [])  # Deduplicated against gateway-owned (claude, demo/).
            sys.modules.pop("demo_ext.manifest", None)
            sys.modules.pop("demo_ext", None)

    def test_the_key_file_default_is_under_the_config_dir(self):
        gw = gateways.parse("mygw", OWN, "")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/xdg"}):
            self.assertEqual(gw.key_path(), Path("/xdg/harness-bridge/mygw-api-key"))
        with mock.patch.dict(os.environ, {"MYGW_FILE": "/k"}):
            self.assertEqual(gateways.parse("g", {**OWN, "key_file_env": "MYGW_FILE"}, "").key_path(), Path("/k"))

    def test_declared_reasoning_levels_are_kept_low_to_max(self):
        self.assertEqual(gateways.parse("mygw", OWN, "").reasoning_levels, ())
        self.assertEqual(gateways.parse("mygw", {**OWN, "reasoning_levels": ["max", "low", "xhigh"]}, "").reasoning_levels,
                         ("low", "xhigh", "max"))

    def test_bad_entries_are_refused(self):
        for fields in (
            {**OWN, "extra": 1},
            {**OWN, "base_url": "gw.example"},
            {**OWN, "key_env": ""},
            {**OWN, "prefix": ""},
            {**OWN, "harnesses": ["unknown-harness"]},
            {**OWN, "protocols": ["openai-responses"], "allow_bridge": False, "harnesses": ["claude"]},
            {**OWN, "protocols": ["unknown-proto"]},
            {**OWN, "protocols": []},
            {**OWN, "models_path": "relative/models"},
            {**OWN, "protocol_mode": "invalid"},
            {**OWN, "allow_bridge": "yes"},
            {**OWN, "auth_mode": "oauth"},
            {**OWN, "adapter": "bad/module/path"},
            {**OWN, "normalize_anthropic": "yes"},
            {**OWN, "reasoning_levels": "max"},
            {**OWN, "reasoning_levels": ["high", "ultra"]},
            {**OWN, "quota_pattern": "("},
            {**OWN, "headers": {"a": 1}},
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                gateways.parse("mygw", fields, "")
        with self.assertRaises(ValueError):
            gateways.parse("Bad Name", OWN, "")
        with self.assertRaises(ValueError):
            gateways.configure(["not", "an", "object"])

    def test_a_prefix_or_name_the_extension_has_is_refused(self):
        fake = Extension("fake_ext", {}, (), {}, {}, gateways={"taken": {**OWN, "prefix": "taken/"}})
        first = gateways.parse("taken", fake.gateways["taken"], "fake_ext")
        patch = mock.patch.object(gateways, "manifests", return_value=(fake,))
        patch.start()
        self.addCleanup(patch.stop)
        for name, fields in ((first.name, OWN), ("other", {**OWN, "prefix": first.prefix, "harnesses": ["codex"]})):
            with self.subTest(name=name):
                gateways.configure({name: fields})
                with self.assertRaises((ValueError, ExtensionError)):
                    gateways.all_gateways()
                gateways.configure(None)


class NoGatewayTest(unittest.TestCase):
    def setUp(self):
        self.patch = mock.patch.object(gateways, "all_gateways", return_value=())
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def test_without_a_gateway_there_is_no_gateway_provider_and_dsh_has_no_models(self):
        self.assertEqual([p for p in providers.providers() if p.key == "acme"], [])
        self.assertEqual(providers.provider_of("codex", "acme/gpt-6").prefix, "")  # The Harness's own.
        self.assertIsNone(gateways.dsh_gateway())
        with tempfile.TemporaryDirectory() as root:
            ctx = mock.Mock(state_dir=Path(root))
            self.assertEqual(DshBackend().model_catalog(ctx), {})
            with self.assertRaisesRegex(ValueError, NO_GATEWAY[:12]):
                DshBackend().refresh_model_catalog(ctx)


if __name__ == "__main__":
    unittest.main()
