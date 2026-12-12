"""Contract tests for Plugin Center display fixes, capability separation, and internal base visibility."""
from __future__ import annotations

import contextlib
import importlib
import io
import json
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from covey.app.panels import about_panel
from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugins
from covey.core import extensions, plugin_catalog, plugin_market, plugin_store, providers, roster
from covey.service import plugins as service_plugins
from test_web_sync import WebCase


def _write_pkg(ext_root: Path, pkg_name: str, manifest_src: str, *, setup_hook_rel: str = "", readme: str = "") -> Path:
    pkg_dir = ext_root / pkg_name
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    (pkg_dir / "manifest.py").write_text(textwrap.dedent(manifest_src), encoding="utf-8")
    if readme:
        (pkg_dir / "README.md").write_text(readme, encoding="utf-8")
    if setup_hook_rel:
        hook_path = pkg_dir / setup_hook_rel
        hook_path.parent.mkdir(parents=True, exist_ok=True)
        hook_path.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    importlib.invalidate_caches()
    return pkg_dir


class ExtensionMetadataAndProviderSynthesisTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.ext_root = self.root / "exts"
        self.ext_root.mkdir()
        self._added_pkgs: list[str] = []
        self.addCleanup(self._cleanup_sys)

    def _cleanup_sys(self):
        for pkg in self._added_pkgs:
            for mod in [m for m in list(sys.modules) if m == pkg or m.startswith(pkg + ".")]:
                sys.modules.pop(mod, None)
        ext_str = str(self.ext_root)
        while ext_str in sys.path:
            sys.path.remove(ext_str)
        extensions.manifests.cache_clear()

    def _register_pkg(self, pkg: str, src: str, **kwargs) -> Path:
        self._added_pkgs.append(pkg)
        return _write_pkg(self.ext_root, pkg, src, **kwargs)

    def test_manifest_title_summary_visibility_and_validation(self):
        self._register_pkg(
            "demo_internal_base",
            """
            TITLE = "示例部署底座"
            SUMMARY = "托管与共享环境基础配置"
            VISIBILITY = "internal"
            HOOKS = {"service_hosting": "demo_internal_base.hosting"}
            """,
            setup_hook_rel="scripts/setup_hook.sh",
        )
        self._register_pkg(
            "demo_bad_vis",
            """
            VISIBILITY = "hidden"
            """,
        )
        env_ok = {
            "COVEY_EXTENSION_PATH": str(self.ext_root),
            "COVEY_EXTENSIONS": "demo_internal_base",
            "COVEY_DATA_HOME": str(self.root / "data"),
        }
        # Runtime loading keeps internal deployment bases active.
        loaded = extensions.load(env_ok, self.root)
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].title, "示例部署底座")
        self.assertEqual(loaded[0].summary, "托管与共享环境基础配置")
        self.assertEqual(loaded[0].visibility, "internal")

        self._register_pkg(
            "demo_env_adapter",
            """
            TITLE = "示例容器托管适配"
            SUMMARY = "绑定特定容器平台的保活检测"
            VISIBILITY = "environment"
            HOOKS = {"service_hosting": "demo_env_adapter.hosting"}
            """,
        )
        env_adapter = {**env_ok, "COVEY_EXTENSIONS": "demo_env_adapter"}
        loaded_env = extensions.load(env_adapter, self.root)
        self.assertEqual(len(loaded_env), 1)
        self.assertEqual(loaded_env[0].visibility, "environment")

        env_bad = {**env_ok, "COVEY_EXTENSIONS": "demo_bad_vis"}
        with self.assertRaises(extensions.ExtensionError):
            extensions.load(env_bad, self.root)

    def test_harness_own_providers_synthesized_without_placeholder_and_not_duplicated(self):
        custom_harnesses = {
            **roster.CORE_HARNESSES,
            "alpha": roster.RosterEntry(
                module="example.alpha",
                store="AlphaStore",
                title="Alpha 引擎",
                own_access="Alpha 本机配置",
            ),
            "beta": roster.RosterEntry(
                module="example.beta",
                store="BetaStore",
            ),
        }
        existing = (
            *providers.CORE_PROVIDERS,
            providers.Provider("beta", "beta", "", "", "Beta 显式自带"),
        )
        synthesized = providers.harness_own_providers(harnesses=custom_harnesses, existing=existing)
        self.assertEqual([p.key for p in synthesized], ["alpha"])
        self.assertEqual(synthesized[0].harness, "alpha")
        self.assertEqual(synthesized[0].prefix, "")
        self.assertEqual(synthesized[0].name, "")
        self.assertEqual(synthesized[0].access, "Alpha 本机配置")
        # dsh and acp never receive synthesized built-in providers.
        self.assertNotIn("dsh", {p.harness for p in synthesized})
        self.assertNotIn("acp", {p.harness for p in synthesized})

    def test_catalog_hides_internal_filters_own_provider_and_fixes_setup_hook_path(self):
        self._register_pkg(
            "demo_base_ext",
            """
            TITLE = "示例底座"
            SUMMARY = "不应出现在插件中心"
            VISIBILITY = "internal"
            HOOKS = {"service_hosting": "demo_base_ext.host"}
            """,
            setup_hook_rel="scripts/setup_hook.sh",
        )
        self._register_pkg(
            "demo_user_ext",
            """
            TITLE = "示例能力包"
            SUMMARY = "聚合自定义后端、模型网关与外部提供方"
            VISIBILITY = "user"
            HARNESSES = {
                "spark": {"module": "demo_user_ext.spark", "store": "SparkStore", "title": "Spark 引擎"},
            }
            PROVIDERS = [
                {"key": "spark", "harness": "spark", "name": "", "prefix": "", "access": "Spark 自带"},
                {"key": "acme-agy", "harness": "agy", "name": "Acme", "prefix": "acme/", "access": "Acme Plan"},
                {"key": "acme-claude", "harness": "claude", "name": "Acme", "prefix": "acme/", "access": "Acme Plan"},
            ]
            GATEWAYS = {
                "nebula": {
                    "display": "Nebula 网关",
                    "prefix": "nebula/",
                    "base_url": "https://gateway.example.com",
                    "key_env": "NEBULA_API_KEY",
                    "harnesses": ["codex", "dsh"],
                }
            }
            HOOKS = {
                "claude_turn": "demo_user_ext.relay",
                "quota_sources": "demo_user_ext.quota",
            }
            """,
            setup_hook_rel="scripts/setup_hook.sh",
        )
        env_map = {
            "COVEY_EXTENSION_PATH": str(self.ext_root),
            "COVEY_EXTENSIONS": "demo_base_ext,demo_user_ext",
            "COVEY_DATA_HOME": str(self.root / "data"),
        }
        visible = plugin_catalog.project_core_hooks(env_map=env_map, root=self.root)
        self.assertEqual([item["id"] for item in visible], ["demo_user_ext"])
        user_item = visible[0]
        self.assertEqual(user_item["name"], "示例能力包")
        self.assertEqual(user_item["summary"], "聚合自定义后端、模型网关与外部提供方")
        self.assertEqual(user_item["visibility"], "user")
        details = user_item["core_hook_details"]
        self.assertTrue(details["has_setup_hook"])
        self.assertEqual(details["harnesses"], [{"key": "spark", "title": "Spark 引擎"}])
        self.assertEqual(details["gateways"], [{"key": "nebula", "display": "Nebula 网关"}])
        # prefix == "" built-in placeholder provider must be filtered out.
        self.assertEqual([p["key"] for p in details["providers"]], ["acme-agy", "acme-claude"])

        all_hooks = plugin_catalog.project_core_hooks(env_map=env_map, root=self.root, include_internal=True)
        self.assertEqual({item["id"] for item in all_hooks}, {"demo_base_ext", "demo_user_ext"})
        base_item = next(item for item in all_hooks if item["id"] == "demo_base_ext")
        self.assertEqual(base_item["visibility"], "internal")
        self.assertTrue(base_item["core_hook_details"]["has_setup_hook"])

    def test_about_panel_and_cli_visibility_and_version_format(self):
        self._register_pkg(
            "demo_about_base",
            """
            TITLE = "关于页隐藏底座"
            SUMMARY = "仅 CLI 可见"
            VISIBILITY = "internal"
            """,
        )
        self._register_pkg(
            "demo_about_user",
            """
            TITLE = "关于页可见扩展"
            SUMMARY = "用户可见扩展"
            VISIBILITY = "user"
            """,
        )
        env_map = {
            "COVEY_EXTENSION_PATH": str(self.ext_root),
            "COVEY_EXTENSIONS": "demo_about_base,demo_about_user",
            "COVEY_DATA_HOME": str(self.root / "data"),
        }
        with mock.patch.dict("os.environ", env_map, clear=False):
            extensions.manifests.cache_clear()
            with mock.patch.object(about_panel.welcome, "harnesses", return_value=(["Codex"], [])), \
                    mock.patch.object(about_panel, "features", return_value=[]):
                view = about_panel.facts(self.root / "state", {}, None)
            self.assertEqual(view["extensions"], ["demo_about_user"])

            # CLI list includes internal base and labels it [底座].
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = service_plugins.main(["list"])
            self.assertEqual(rc, 0)
            list_out = buf.getvalue()
            self.assertIn("demo_about_base", list_out)
            self.assertIn("[底座]", list_out)
            self.assertIn("demo_about_user", list_out)

            # CLI status shows "随系统版本" (never "vbundled") and keeps internal base inspectable.
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = service_plugins.main(["status", "demo_about_base"])
            self.assertEqual(rc, 0)
            status_out = buf.getvalue()
            self.assertIn("随系统版本", status_out)
            self.assertNotIn("vbundled", status_out)
            self.assertIn("[底座]", status_out)

    def test_environment_adapter_visible_readonly_in_catalog_about_and_cli(self):
        self._register_pkg(
            "demo_env_host",
            """
            TITLE = "容器运行环境适配"
            SUMMARY = "检测当前容器平台并托管看门狗"
            VISIBILITY = "environment"
            HOOKS = {"service_hosting": "demo_env_host.hosting"}
            """,
        )
        env_map = {
            "COVEY_EXTENSION_PATH": str(self.ext_root),
            "COVEY_EXTENSIONS": "demo_env_host",
            "COVEY_DATA_HOME": str(self.root / "data"),
        }
        visible = plugin_catalog.project_core_hooks(env_map=env_map, root=self.root)
        self.assertEqual([item["id"] for item in visible], ["demo_env_host"])
        item = visible[0]
        self.assertEqual(item["visibility"], "environment")
        self.assertIn("environment_adapter", item["capabilities"])
        self.assertFalse(item["capabilities_ui"]["can_toggle"])
        self.assertIn("运行环境托管", item["capabilities_ui"]["disabled_reasons"]["toggle"])

        # Even without COVEY_EXTENSIONS override, environment adapter stays non-toggleable on web.
        plain_env = {"COVEY_EXTENSION_PATH": str(self.ext_root), "COVEY_DATA_HOME": str(self.root / "data")}
        (self.root / "extensions").mkdir(exist_ok=True)
        (self.root / "extensions" / "enabled").write_text("demo_env_host\n", encoding="utf-8")
        plain_visible = plugin_catalog.project_core_hooks(env_map=plain_env, root=self.root)
        self.assertFalse(plain_visible[0]["capabilities_ui"]["can_toggle"])
        self.assertIn("不在网页在线停用" if "不在网页在线停用" in plain_visible[0]["capabilities_ui"]["disabled_reasons"]["toggle"] else "不可在网页在线停用",
                      plain_visible[0]["capabilities_ui"]["disabled_reasons"]["toggle"])

        with mock.patch.dict("os.environ", env_map, clear=False):
            extensions.manifests.cache_clear()
            with mock.patch.object(about_panel.welcome, "harnesses", return_value=(["Codex"], [])), \
                    mock.patch.object(about_panel, "features", return_value=[]):
                view = about_panel.facts(self.root / "state", {}, None)
            self.assertEqual(view["extensions"], ["demo_env_host"])

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = service_plugins.main(["list"])
            self.assertEqual(rc, 0)
            self.assertIn("[运行环境适配]", buf.getvalue())

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = service_plugins.main(["status", "demo_env_host"])
            self.assertEqual(rc, 0)
            self.assertIn("[运行环境适配]", buf.getvalue())


class WebPluginsDisplayContractTest(WebCase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.data_root = self.root / "data"
        self.paths = plugin_store.PluginPaths(self.data_root, self.state)
        ext_markets = mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[])
        ext_markets.start()
        self.addCleanup(ext_markets.stop)
        self.pm = PluginManager(self.paths, repo_root=self.root)
        self.addCleanup(self.pm.close)
        self.runtime.plugins = self.pm
        self.runtime.access.is_owner = lambda uid: True
        self.env.features = ()

    def test_hook_labels_cover_all_registered_hooks(self):
        self.assertEqual(set(web_plugins.HOOK_LABELS), set(extensions.HOOK_NAMES))
        for key, label in web_plugins.HOOK_LABELS.items():
            self.assertTrue(label and label != key, key)

    def test_extensions_stay_off_the_web_list_and_a_stale_toggle_is_still_refused(self):
        internal_entry = {
            "id": "demo_base",
            "name": "部署底座",
            "summary": "纯部署底座",
            "visibility": "internal",
            "version": "bundled",
            "previous_version": "",
            "source": "builtin",
            "origin": "release_bundled",
            "market_id": "",
            "runtime_kind": "core_hook",
            "activation": "on_startup",
            "capabilities": ["core_hook"],
            "core_hook_details": {"hooks": ["service_hosting"]},
            "enabled": True,
            "requires_restart": True,
            "status": "running",
            "status_note": "",
            "auth_state": "none",
            "auth_account": "",
            "official_protocol": True,
            "unofficial": False,
            "risk_notice": "",
            "upgradable_to": "",
            "upgrade_state": "",
            "attention": False,
            "has_inbox": False,
            "capabilities_ui": {"can_toggle": True, "can_upgrade": False, "can_rollback": False, "can_uninstall": False, "disabled_reasons": {}},
        }
        user_entry = {
            **internal_entry,
            "id": "demo_ext",
            "name": "多能力扩展",
            "summary": "提供网关、提供方与钩子",
            "visibility": "user",
            "core_hook_details": {
                "harnesses": [{"key": "spark", "title": "Spark 引擎"}],
                "gateways": [{"key": "nebula", "display": "Nebula 网关"}],
                "providers": [
                    {"key": "spark", "harness": "spark", "name": "", "prefix": ""},
                    {"key": "acme-agy", "harness": "agy", "name": "Acme", "prefix": "acme/"},
                    {"key": "acme-claude", "harness": "claude", "name": "Acme", "prefix": "acme/"},
                ],
                "hooks": ["claude_turn", "quota_sources", "future_custom_hook"],
            },
        }

        def fake_hooks(env_map=None, root=None, include_internal=False):
            return [internal_entry, user_entry] if include_internal else [user_entry]

        with mock.patch("covey.core.plugin_catalog.project_core_hooks", side_effect=fake_hooks):
            snaps = self.sync.ops.web_plugins.build_all()
            # The page lists plugins alone: an extension (user or internal) is neither on the list nor has a detail item.
            self.assertEqual(snaps[web_plugins.INDEX_KEY]["items"], [])
            self.assertNotIn(web_plugins.ITEM_PREFIX + "demo_ext", snaps)
            self.assertNotIn(web_plugins.ITEM_PREFIX + "demo_base", snaps)
            # The command line still lists both, for the operators.
            listed = plugin_catalog.unified_catalog(self.paths, include_internal=True, include_core_hooks=True)
            self.assertEqual([it["id"] for it in listed["items"]], ["demo_base", "demo_ext"])

            # Web toggle & restart explicitly reject internal base packages.
            with self.assertRaisesRegex(ValueError, "系统部署底座不可在网页停用"):
                self.sync.ops.web_plugins.execute({"action": "toggle", "plugin_id": "demo_base", "enabled": False})
            with self.assertRaisesRegex(ValueError, "系统部署底座不可在网页重启"):
                self.sync.ops.web_plugins.execute({"action": "restart", "plugin_id": "demo_base"})

    def test_environment_adapter_stays_off_the_web_list_and_a_stale_toggle_is_refused(self):
        env_entry = {
            "id": "demo_env_host",
            "name": "容器运行环境适配",
            "summary": "检测容器运行环境并负责保活",
            "visibility": "environment",
            "version": "bundled",
            "previous_version": "",
            "source": "builtin",
            "origin": "release_bundled",
            "market_id": "",
            "runtime_kind": "core_hook",
            "activation": "on_startup",
            "capabilities": ["core_hook", "environment_adapter"],
            "core_hook_details": {"hooks": ["service_hosting"]},
            "enabled": True,
            "requires_restart": True,
            "status": "running",
            "status_note": "运行环境适配（随当前运行环境托管）",
            "auth_state": "none",
            "auth_account": "",
            "official_protocol": True,
            "unofficial": False,
            "risk_notice": "",
            "upgradable_to": "",
            "upgrade_state": "",
            "attention": False,
            "has_inbox": False,
            "capabilities_ui": {
                "can_toggle": False,
                "can_upgrade": False,
                "can_rollback": False,
                "can_uninstall": False,
                "disabled_reasons": {
                    "toggle": "随当前运行环境托管，不可在网页在线停用",
                    "upgrade": "随系统版本一起更新，无法单独升级",
                    "rollback": "随系统版本一起回退，无法单独回滚",
                    "uninstall": "随系统版本提供，无法单独卸载",
                },
            },
        }
        with mock.patch("covey.core.plugin_catalog.project_core_hooks", return_value=[env_entry]):
            snaps = self.sync.ops.web_plugins.build_all()
            # Not on the page's list: its hosting shows as one line under 更新 and 能做什么 (app/panels/about_panel.py).
            self.assertEqual(snaps[web_plugins.INDEX_KEY]["items"], [])
            self.assertNotIn(web_plugins.ITEM_PREFIX + "demo_env_host", snaps)

            with self.assertRaisesRegex(ValueError, "运行环境适配插件随当前运行环境托管，不可在网页在线停用"):
                self.sync.ops.web_plugins.execute({"action": "toggle", "plugin_id": "demo_env_host", "enabled": False})

    def test_catalog_fetch_reserves_acp_agent_quota_source_and_tool_agent_categories(self):
        fake_indexes = [{
            "market_id": "demo-market",
            "trust_tier": "private",
            "plugins": [
                {
                    "id": "demo-tool",
                    "manifest": {
                        "manifest_version": 1,
                        "id": "demo-tool",
                        "name": "纯声明式工具",
                        "version": "1.0.0",
                        "description": "只注入技能，无常驻进程",
                        "publisher": "Demo",
                        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                        "contributes": {"declarative": {"skills": [], "prompts": []}},
                        "permissions": {"summary": []},
                    },
                    "packages": [{"platforms": ["any"], "url": "packages/demo-tool-1.0.0.tar.gz", "sha256": "a" * 64}],
                },
                {
                    "id": "demo-acp",
                    "manifest": {
                        "manifest_version": 1,
                        "id": "demo-acp",
                        "name": "外部 ACP 引擎",
                        "version": "1.0.0",
                        "description": "提供 ACP Agent 与额度数据源",
                        "publisher": "Demo",
                        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
                        "contributes": {"acp_agent": {"id": "demo"}, "quota_source": {"command": ["status"]}},
                        "permissions": {"summary": []},
                    },
                    "packages": [{"platforms": ["any"], "url": "packages/demo-acp-1.0.0.tar.gz", "sha256": "b" * 64}],
                },
            ],
        }]
        with mock.patch("covey.core.plugin_market.load_cached_indexes", return_value=fake_indexes):
            _, all_res, _ = self.sync.ops.web_plugins.execute({"action": "catalog_fetch"})
            by_id = {it["id"]: it for it in all_res["items"]}
            self.assertEqual(by_id["demo-tool"]["category"], "tool")
            self.assertEqual(by_id["demo-tool"]["capabilities"], ["declarative"])
            self.assertEqual(by_id["demo-acp"]["category"], "agent")
            self.assertEqual(by_id["demo-acp"]["capabilities"], ["acp_agent", "quota_source"])

            _, tool_only, _ = self.sync.ops.web_plugins.execute({"action": "catalog_fetch", "cat": "tool"})
            self.assertEqual([it["id"] for it in tool_only["items"]], ["demo-tool"])
            _, agent_only, _ = self.sync.ops.web_plugins.execute({"action": "catalog_fetch", "cat": "agent"})
            self.assertEqual([it["id"] for it in agent_only["items"]], ["demo-acp"])

    def test_project_preview_includes_runtime_kind(self):
        # 1) Declarative package -> runtime_kind == "declarative"
        decl_id = "preview-" + "a" * 24
        decl_dir = self.paths.staging_dir / decl_id / "package"
        (decl_dir / "skills" / "demo").mkdir(parents=True, exist_ok=True)
        (decl_dir / "skills" / "demo" / "SKILL.md").write_text("# Demo\n", encoding="utf-8")
        decl_mf = {
            "manifest_version": 1,
            "id": "demo-decl",
            "name": "声明式示例",
            "version": "1.0.0",
            "description": "无常驻进程技能包",
            "publisher": "Demo",
            "homepage": "https://plugins.example.com/demo-decl",
            "license": "MIT",
            "official_protocol": True,
            "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
            "contributes": {
                "declarative": {
                    "skills": [{"name": "demo", "path": "skills/demo", "scopes": ["topic"]}],
                    "prompts": [],
                }
            },
            "permissions": {
                "network_hosts": [],
                "local_data": False,
                "connections": [],
                "write_confirmation": "none",
                "risk_level": "low",
                "summary": ["仅向对话注入技能说明"],
            },
        }
        (decl_dir / "covey-plugin.json").write_text(json.dumps(decl_mf, ensure_ascii=False), encoding="utf-8")
        decl_projected = self.sync.ops.web_plugins._project_preview(
            self.pm,
            {
                "plan_id": decl_id,
                "plugin_id": "demo-decl",
                "name": "声明式示例",
                "version": "1.0.0",
                "expires_at_ts": 1800000000,
                "permissions_digest": "sha256:12345678",
                "sha256": "c" * 64,
                "permissions": {},
                "official_protocol": True,
            },
        )
        self.assertEqual(decl_projected["runtime_kind"], "declarative")

        # 2) Subprocess package -> runtime_kind == "process"
        proc_id = "preview-" + "b" * 24
        proc_dir = self.paths.staging_dir / proc_id / "package"
        proc_dir.mkdir(parents=True, exist_ok=True)
        (proc_dir / "run.sh").write_text("#!/bin/sh\n", encoding="utf-8")
        proc_mf = {
            **decl_mf,
            "id": "demo-proc",
            "name": "独立进程示例",
            "runtime": {"kind": "binary", "entry": ["run.sh"], "activation": "on_call"},
            "contributes": {
                "connector": {"id": "demo-proc", "capabilities": ["status"], "connection_provider": "demo-proc"}
            },
        }
        (proc_dir / "covey-plugin.json").write_text(json.dumps(proc_mf, ensure_ascii=False), encoding="utf-8")
        proc_projected = self.sync.ops.web_plugins._project_preview(
            self.pm,
            {
                "plan_id": proc_id,
                "plugin_id": "demo-proc",
                "name": "独立进程示例",
                "version": "1.0.0",
                "expires_at_ts": 1800000000,
                "permissions_digest": "sha256:87654321",
                "sha256": "d" * 64,
                "permissions": {},
                "official_protocol": True,
            },
        )
        self.assertEqual(proc_projected["runtime_kind"], "process")

    def test_honest_market_trust_connector_mapping_and_summary_status_note_separation(self):
        # 1) Official market with cached index never fakes signature="verified" or catalog verified=True.
        site = self.root / "contract-market"
        site.mkdir(parents=True, exist_ok=True)
        idx_file = site / "covey-plugins.json"
        channel_conn_mf = {
            "manifest_version": 1,
            "id": "chan-only-conn",
            "name": "纯渠道连接测试",
            "version": "1.0.0",
            "description": "只有状态和登录能力的渠道插件",
            "publisher": "Covey 官方",
            "homepage": "https://example.com/chan",
            "license": "MIT",
            "official_protocol": True,
            "risk_notice": "",
            "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
            "runtime": {"kind": "python_venv", "entry": ["python", "-I", "main.py"], "activation": "on_startup"},
            "contributes": {
                "channel": {"id": "chanonly", "display_name": "纯渠道", "connection_provider": "chan_p", "capabilities": {}},
                "connector": {"id": "chan-conn", "capabilities": ["status", "auth"], "connection_provider": "chan_p"},
            },
            "permissions": {
                "network_hosts": [],
                "local_data": False,
                "connections": [],
                "write_confirmation": "none",
                "risk_level": "low",
                "summary": ["测试渠道权限"],
            },
        }
        inbox_conn_mf = {
            **channel_conn_mf,
            "id": "real-inbox-conn",
            "name": "收件箱连接测试",
            "contributes": {
                "connector": {"id": "inbox-conn", "capabilities": ["status", "auth", "inbox"], "connection_provider": "inbox_p"},
            },
        }
        idx_payload = {
            "index_version": 1,
            "market_id": "covey-official",
            "name": "Covey 官方插件目录",
            "trust_tier": "official",
            "updated_at": "2026-12-08T00:00:00Z",
            "plugins": [
                {
                    "id": "chan-only-conn",
                    "manifest": channel_conn_mf,
                    "packages": [{"platforms": ["any"], "url": "https://example.com/a.tar.gz", "sha256": "a" * 64, "size_bytes": 10}],
                },
                {
                    "id": "real-inbox-conn",
                    "manifest": inbox_conn_mf,
                    "packages": [{"platforms": ["any"], "url": "https://example.com/b.tar.gz", "sha256": "b" * 64, "size_bytes": 10}],
                },
            ],
        }
        idx_file.write_text(json.dumps(idx_payload, ensure_ascii=False), encoding="utf-8")
        self.paths.market_cache_dir.mkdir(parents=True, exist_ok=True)
        (self.paths.market_cache_dir / "covey-official.json").write_text(
            json.dumps({**idx_payload, "synced_at": "2026-12-08T00:00:00Z", "source_url": idx_file.as_uri()}, ensure_ascii=False),
            encoding="utf-8",
        )

        _, cat_data, _ = self.sync.ops.web_plugins.execute({"action": "catalog_fetch"})
        official_meta = next(m for m in cat_data["markets"] if m["id"] == "covey-official")
        self.assertEqual(official_meta["signature"], "unsigned")
        by_id = {row["id"]: row for row in cat_data["items"]}
        self.assertFalse(by_id["chan-only-conn"]["verified"])
        self.assertEqual(by_id["chan-only-conn"]["capabilities"], ["channel"])
        self.assertEqual(by_id["real-inbox-conn"]["capabilities"], ["connector"])
        self.assertEqual(by_id["real-inbox-conn"]["category"], "connector")

        # 2) Failed sync with no cache stays "missing" instead of falsely flagging "invalid".
        self.sync.ops.web_plugins._record_market_results([{"market_id": "missing-mkt", "ok": False, "error": "timeout"}])
        self.assertEqual(self.sync.ops.web_plugins._market_status["missing-mkt"]["signature"], "missing")

        # 3) Enabled built-in core_hook and healthy declarative plugin leave status_note empty so summary stays visible.
        ext_root = self.root / "ext-clean-note"
        pkg = ext_root / "extensions" / "clean_ext"
        pkg.mkdir(parents=True, exist_ok=True)
        (pkg / "__init__.py").write_text("", encoding="utf-8")
        (pkg / "manifest.py").write_text('TITLE = "清晰扩展"\nSUMMARY = "一句话功能简介"\n', encoding="utf-8")
        (ext_root / "extensions" / "enabled").write_text("clean_ext\n", encoding="utf-8")
        hooks = plugin_catalog.project_core_hooks(env_map={}, root=ext_root)
        self.assertEqual(hooks[0]["summary"], "一句话功能简介")
        self.assertEqual(hooks[0]["status_note"], "")


if __name__ == "__main__":
    unittest.main()
