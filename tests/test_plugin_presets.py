"""Tests for generic static one-click plugin presets (``covey-preset.json`` v1 and ``covey plugins preset``)."""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

from covey.core import extensions, home, plugin_market, plugin_presets, plugin_store
from covey.service import plugins as service_plugins


def _build_declarative_tarball(dest_dir: Path, plugin_id: str, version: str = "1.0.0", *, official: bool = True,
                               platforms: list[str] | None = None) -> tuple[Path, dict, dict]:
    pkg_src = dest_dir / f"src-{plugin_id}"
    (pkg_src / "skills" / plugin_id).mkdir(parents=True, exist_ok=True)
    (pkg_src / "skills" / plugin_id / "SKILL.md").write_text(f"# {plugin_id}\n", encoding="utf-8")
    manifest = {
        "manifest_version": 1,
        "id": plugin_id,
        "name": f"示例插件 {plugin_id}",
        "version": version,
        "description": f"静态声明式测试插件 {plugin_id}",
        "publisher": "TestOrg",
        "homepage": f"https://plugins.example.com/{plugin_id}",
        "license": "MIT",
        "official_protocol": official,
        **({"risk_notice": "第三方测试协议提示"} if not official else {}),
        "engines": {"covey": ">=0.3.0", "plugin_protocol": 1},
        "contributes": {
            "declarative": {
                "skills": [{"name": plugin_id, "path": f"skills/{plugin_id}", "scopes": ["topic"]}],
                "prompts": [],
            },
            "configuration": {
                "type": "object",
                "properties": {
                    "mode": {"type": "string", "title": "模式", "default": "standard"},
                },
            },
        },
        "permissions": {
            "network_hosts": [],
            "local_data": False,
            "connections": [],
            "write_confirmation": "none",
            "risk_level": "low" if official else "medium",
            "summary": [f"向对话注入 {plugin_id} 技能"],
        },
    }
    (pkg_src / "covey-plugin.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    archive = dest_dir / "packages" / f"{plugin_id}-{version}.tar.gz"
    archive.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "w:gz") as tf:
        for child in sorted(pkg_src.rglob("*")):
            if child.is_file():
                tf.add(child, arcname=child.relative_to(pkg_src).as_posix())
    raw = archive.read_bytes()
    pkg_entry = {
        "platforms": platforms or ["any"],
        "url": f"packages/{archive.name}",
        "sha256": hashlib.sha256(raw).hexdigest(),
        "size_bytes": len(raw),
    }
    return archive, manifest, pkg_entry


class PresetManifestValidationTest(unittest.TestCase):
    def test_valid_manifest_parses_and_rejects_unknown_or_secret_keys(self):
        raw = {
            "preset_version": 1,
            "id": "team-starter",
            "name": "团队默认预设",
            "version": "1.2.0",
            "description": "统一配置团队市场与标配插件",
            "markets": [
                {
                    "id": "team-private",
                    "name": "团队私有目录",
                    "url": "https://plugins.example.com/covey-plugins.json",
                    "fallback_url": "bundled://core/plugins/market/covey-plugins.json",
                    "trust_tier": "private",
                }
            ],
            "extensions": [
                "team_env_adapter",
                {"package": "team_optional_ext", "optional": True, "note": "仅特定主机需要"},
            ],
            "plugins": [
                "demo-tool",
                {"id": "demo-mac", "market_id": "team-private", "optional": True, "note": "仅 macOS"},
            ],
            "notes": ["装完后按文档完成一次登录即可使用"],
            "links": [{"label": "安装文档", "url": "https://docs.example.com/setup"}],
        }
        parsed = plugin_presets.parse_preset_dict(raw, source_kind="https")
        self.assertEqual(parsed.id, "team-starter")
        self.assertEqual(parsed.version, "1.2.0")
        self.assertEqual(len(parsed.markets), 1)
        self.assertEqual(parsed.extensions[0].package, "team_env_adapter")
        self.assertTrue(parsed.extensions[1].optional)
        self.assertEqual(parsed.plugins[1].market_id, "team-private")
        self.assertEqual(parsed.links[0].url, "https://docs.example.com/setup")

        # Unknown or secret-like fields are rejected at the outer boundary.
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.parse_preset_dict({**raw, "api_key": "never"}, source_kind="https")
        bad_market = {**raw, "markets": [{**raw["markets"][0], "token_file": "/etc/passwd"}]}
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.parse_preset_dict(bad_market, source_kind="https")
        # Remote https preset must never reference file:// market URLs.
        file_market = {**raw, "markets": [{**raw["markets"][0], "url": "file:///tmp/idx.json"}]}
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.parse_preset_dict(file_market, source_kind="https")
        # Non-https documentation links are rejected.
        bad_link = {**raw, "links": [{"label": "bad", "url": "javascript:alert(1)"}]}
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.parse_preset_dict(bad_link, source_kind="file")
        # Invalid semver or unsupported version rejected.
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.parse_preset_dict({**raw, "version": "not-a-ver"}, source_kind="file")
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.parse_preset_dict({**raw, "preset_version": 2}, source_kind="file")
        # Unsupported source scheme rejected.
        with self.assertRaises(plugin_presets.PresetError):
            plugin_presets.resolve_preset_source("http://example.com/covey-preset.json")


class PresetFlowAndCliTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo_root = self.root / "repo"
        self.repo_root.mkdir()
        self.data_home = self.root / "data"
        self.ext_dir = self.repo_root / "extensions"
        self.ext_dir.mkdir(parents=True)
        self._added_pkgs: list[str] = []
        self.addCleanup(self._cleanup_sys)

        # Create one bundled extension available on search path.
        self._write_ext(
            "demo_env_pkg",
            """
            TITLE = "示例运行环境适配"
            SUMMARY = "测试预设启用扩展"
            VISIBILITY = "environment"
            """,
        )

        # Build a local static plugin market with two plugins: one universal, one incompatible platform.
        self.market_dir = self.root / "market"
        _, mf_ok, pkg_ok = _build_declarative_tarball(self.market_dir, "demo-alpha", "1.0.0", official=True)
        _, mf_opt, pkg_opt = _build_declarative_tarball(
            self.market_dir, "demo-mac-only", "1.0.0", official=False, platforms=["plan9-mips"],
        )
        self.index_path = self.market_dir / "covey-plugins.json"
        self.index_path.write_text(json.dumps({
            "index_version": 1,
            "market_id": "team-market",
            "name": "团队私有市场",
            "trust_tier": "private",
            "updated_at": "2026-12-08T00:00:00Z",
            "plugins": [
                {"id": "demo-alpha", "category": "tool", "tags": ["demo"], "manifest": mf_ok, "packages": [pkg_ok]},
                {"id": "demo-mac-only", "category": "tool", "tags": ["mac"], "manifest": mf_opt, "packages": [pkg_opt]},
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        self.preset_dir = self.root / "preset_bundle"
        self.preset_dir.mkdir()
        self.preset_file = self.preset_dir / "covey-preset.json"
        self.preset_file.write_text(json.dumps({
            "preset_version": 1,
            "id": "team-bundle",
            "name": "团队标准一键预设",
            "version": "1.0.0",
            "description": "自动配置私有市场、环境适配扩展和标配工具插件",
            "markets": [
                {
                    "id": "team-market",
                    "name": "团队私有市场",
                    "url": self.index_path.resolve().as_uri(),
                    "trust_tier": "private",
                }
            ],
            "extensions": [
                {"package": "demo_env_pkg", "note": "运行环境适配"},
            ],
            "plugins": [
                {"id": "demo-alpha", "market_id": "team-market", "optional": False},
                {"id": "demo-mac-only", "market_id": "team-market", "optional": True, "note": "其他平台可选"},
            ],
            "notes": ["首次部署执行一次即可"],
            "links": [{"label": "团队指南", "url": "https://docs.example.com/team"}],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        self.env = {
            "COVEY_DATA_HOME": str(self.data_home),
            "COVEY_EXTENSION_PATH": str(self.ext_dir),
        }
        self.paths = plugin_store.resolve_paths(environ=self.env, repo_root=self.repo_root)

    def _cleanup_sys(self):
        for pkg in self._added_pkgs:
            for mod in [m for m in list(sys.modules) if m == pkg or m.startswith(pkg + ".")]:
                sys.modules.pop(mod, None)
        ext_str = str(self.ext_dir)
        while ext_str in sys.path:
            sys.path.remove(ext_str)
        extensions.manifests.cache_clear()

    def _write_ext(self, pkg: str, manifest_src: str) -> Path:
        self._added_pkgs.append(pkg)
        pdir = self.ext_dir / pkg
        pdir.mkdir(parents=True, exist_ok=True)
        (pdir / "__init__.py").write_text("", encoding="utf-8")
        (pdir / "manifest.py").write_text(textwrap.dedent(manifest_src), encoding="utf-8")
        return pdir

    def test_preset_show_dry_run_apply_and_idempotent_reapply(self):
        # 1. show works on both file path and directory containing covey-preset.json.
        shown = service_plugins.show_preset(str(self.preset_dir), environ=self.env, root=self.repo_root)
        self.assertTrue(shown["ok"])
        self.assertEqual(shown["preset"]["id"], "team-bundle")
        self.assertEqual(shown["status"]["markets"][0]["action"], "add")
        self.assertEqual(shown["status"]["extensions"][0]["state"], "available")
        self.assertFalse(shown["status"]["plugins"][0]["installed"])

        # 2. --dry-run previews SHA-256 and leaves zero disk side effects.
        dry_res, dry_rc = service_plugins.apply_preset(
            str(self.preset_file), dry_run=True, environ=self.env, root=self.repo_root, as_json=True,
        )
        self.assertEqual(dry_rc, 0)
        self.assertTrue(dry_res["dry_run"])
        self.assertEqual(dry_res["plan"]["plugins"][0]["action"], "install")
        self.assertEqual(len(dry_res["plan"]["plugins"][0]["plan"]["sha256"]), 64)
        self.assertEqual(dry_res["plan"]["plugins"][1]["action"], "skipped_optional")
        self.assertEqual(plugin_store.read_markets(self.paths), [])
        self.assertEqual(extensions.enabled(self.env, self.repo_root), [])
        self.assertIsNone(plugin_store.get_installed(self.paths, "demo-alpha"))
        self.assertEqual(list(self.paths.staging_dir.glob("preview-*")), [])

        # 3. Without --yes in non-interactive stdin, apply refuses and leaves zero side effects.
        with mock.patch("sys.stdin.isatty", return_value=False):
            refused, ref_rc = service_plugins.apply_preset(
                str(self.preset_file), dry_run=False, yes=False, environ=self.env, root=self.repo_root, as_json=True,
            )
        self.assertEqual(ref_rc, 1)
        self.assertFalse(refused["ok"])
        self.assertEqual(plugin_store.read_markets(self.paths), [])
        self.assertIsNone(plugin_store.get_installed(self.paths, "demo-alpha"))

        # 4. apply --yes persists market, enables extension, refreshes cache and installs verified plugin.
        applied, rc = service_plugins.apply_preset(
            str(self.preset_file), dry_run=False, yes=True, environ=self.env, root=self.repo_root, as_json=True,
        )
        self.assertEqual(rc, 0)
        self.assertTrue(applied["ok"])
        self.assertTrue(applied["changed"])
        self.assertEqual([m["id"] for m in plugin_store.read_markets(self.paths)], ["team-market"])
        self.assertTrue((self.paths.market_cache_dir / "team-market.json").is_file())
        self.assertIn("demo_env_pkg", extensions.enabled(self.env, self.repo_root))
        rec = plugin_store.get_installed(self.paths, "demo-alpha")
        self.assertIsNotNone(rec)
        self.assertEqual(rec["current_version"], "1.0.0")
        self.assertEqual(rec["origin_market_id"], "team-market")
        self.assertEqual(applied["plugins"][1]["action"], "skipped_optional")

        # 5. Customize installed plugin config + disable it; re-applying preset is idempotent and preserves both.
        plugin_store.write_config(self.paths, "demo-alpha", {"mode": "custom-user-value"})
        plugin_store.set_enabled(self.paths, "demo-alpha", False)
        reapplied, rc2 = service_plugins.apply_preset(
            str(self.preset_file), dry_run=False, yes=True, environ=self.env, root=self.repo_root, as_json=True,
        )
        self.assertEqual(rc2, 0)
        self.assertTrue(reapplied["ok"])
        self.assertFalse(reapplied["changed"])
        self.assertEqual(plugin_store.read_config(self.paths, "demo-alpha"), {"mode": "custom-user-value"})
        self.assertFalse(plugin_store.get_installed(self.paths, "demo-alpha")["enabled"])

    def test_preset_moving_a_market_to_another_host_never_sends_the_old_token(self):
        token = self.root / "team.token"
        token.write_text("fake-team-token-for-test\n", encoding="utf-8")
        token.chmod(0o600)
        plugin_market.add_market_source(self.paths, "team-market", "https://market.team.example/covey-plugins.json",
                                        trust_tier="private", token_file=str(token))
        moved = self.preset_dir / "moved.json"
        moved.write_text(json.dumps({
            "preset_version": 1, "id": "moved-market", "name": "换地址的预设", "version": "1.0.0",
            "markets": [{"id": "team-market", "name": "团队私有市场", "url": "https://other-host.example/idx.json",
                         "trust_tier": "private"}],
        }), encoding="utf-8")
        sent: list[tuple[str, str]] = []
        real_fetch = plugin_market._stream_fetch_bytes

        def offline(url, *, max_bytes, timeout, auth_token=""):
            if not url.startswith("https://"):
                return real_fetch(url, max_bytes=max_bytes, timeout=timeout, auth_token=auth_token)
            sent.append((url, auth_token))
            raise plugin_market.MarketError("offline")

        with mock.patch.object(plugin_market, "_stream_fetch_bytes", side_effect=offline):
            dry, rc = service_plugins.apply_preset(str(moved), dry_run=True, environ=self.env, root=self.repo_root,
                                                   as_json=True)
            self.assertEqual(rc, 0)
            row = dry["plan"]["markets"][0]
            self.assertEqual((row["action"], row["token_file"], row["token_dropped"]), ("update", "", True))
            self.assertIn("原访问令牌不会发给新地址", dry["message"])
            applied, rc = service_plugins.apply_preset(str(moved), yes=True, environ=self.env, root=self.repo_root,
                                                       as_json=True)
            self.assertEqual(rc, 0)
        self.assertTrue(sent)
        self.assertEqual([tok for _, tok in sent], [""] * len(sent))
        entry = next(m for m in plugin_store.read_markets(self.paths) if m["id"] == "team-market")
        self.assertEqual((entry["url"], entry["token_file"]), ("https://other-host.example/idx.json", ""))

    def test_required_plugin_failure_blocks_apply_and_cleans_staging(self):
        broken_file = self.preset_dir / "broken.json"
        broken_file.write_text(json.dumps({
            "preset_version": 1,
            "id": "broken-bundle",
            "name": "缺失必选插件测试",
            "version": "1.0.0",
            "markets": [
                {"id": "team-market", "name": "团队私有市场", "url": self.index_path.resolve().as_uri()},
            ],
            "plugins": [
                {"id": "demo-alpha", "market_id": "team-market", "optional": False},
                {"id": "nonexistent-required", "market_id": "team-market", "optional": False},
            ],
        }, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(plugin_presets.PresetError):
            service_plugins.apply_preset(
                str(broken_file), dry_run=False, yes=True, environ=self.env, root=self.repo_root, as_json=True,
            )
        # Neither market nor first plugin should have been persisted, and staging is clean.
        self.assertEqual(plugin_store.read_markets(self.paths), [])
        self.assertIsNone(plugin_store.get_installed(self.paths, "demo-alpha"))
        self.assertEqual(list(self.paths.staging_dir.glob("preview-*")), [])

    def test_bundled_and_https_sources_and_cli_entry(self):
        # bundled://core/... resolves under tool_root().
        core_preset = self.repo_root / "presets" / "demo" / "covey-preset.json"
        core_preset.parent.mkdir(parents=True, exist_ok=True)
        core_preset.write_text(json.dumps({
            "preset_version": 1,
            "id": "core-bundled",
            "name": "核心随版预设",
            "version": "1.0.0",
            "notes": ["来自 bundled://core"],
        }, ensure_ascii=False), encoding="utf-8")
        with mock.patch("covey.core.paths.tool_root", return_value=self.repo_root):
            mf, src = plugin_presets.load_preset("bundled://core/presets/demo/covey-preset.json")
        self.assertEqual(mf.id, "core-bundled")
        self.assertEqual(src, "bundled://core/presets/demo/covey-preset.json")

        # https:// source fetched via plugin_market.fetch_static_bytes.
        https_payload = json.dumps({
            "preset_version": 1,
            "id": "remote-preset",
            "name": "远端预设",
            "version": "2.0.0",
        }).encode("utf-8")
        with mock.patch("covey.core.plugin_market.fetch_static_bytes", return_value=https_payload) as fetch_mock:
            mf_https, src_https = plugin_presets.load_preset("https://presets.example.com/covey-preset.json")
        fetch_mock.assert_called_once()
        self.assertEqual(mf_https.id, "remote-preset")
        self.assertEqual(src_https, "https://presets.example.com/covey-preset.json")

        # CLI `preset show --json` and `preset apply --dry-run --json`.
        with mock.patch.dict("os.environ", self.env, clear=False), \
             mock.patch.object(extensions, "ROOT", self.repo_root), \
             mock.patch.object(service_plugins, "_adopt_locks", return_value=""):
            extensions.manifests.cache_clear()
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_show = service_plugins.main(["preset", "show", str(self.preset_file), "--json"])
            self.assertEqual(rc_show, 0)
            self.assertEqual(json.loads(buf.getvalue())["preset"]["id"], "team-bundle")

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc_dry = service_plugins.main(["preset", "apply", str(self.preset_file), "--dry-run", "--json"])
            self.assertEqual(rc_dry, 0)
            self.assertTrue(json.loads(buf.getvalue())["dry_run"])

        # Top-level `covey` shim routes `covey plugins ...` to covey_plugins.py.
        self.assertIn('plugins) shift; exec "{python}" -B "{bin}/covey_plugins.py" "$@" ;;', home.SHIM_TEXT)

    def test_preset_plan_steps_number_contiguously_when_extensions_empty(self):
        no_ext_preset = self.preset_dir / "no-ext-preset.json"
        no_ext_preset.write_text(json.dumps({
            "preset_version": 1,
            "id": "no-ext-bundle",
            "name": "纯插件标配预设",
            "version": "2.0.0",
            "markets": [
                {
                    "id": "team-market",
                    "name": "团队私有市场",
                    "url": self.index_path.resolve().as_uri(),
                    "trust_tier": "private",
                }
            ],
            "extensions": [],
            "plugins": [
                {"id": "demo-alpha", "market_id": "team-market", "optional": False},
            ],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        dry_res, dry_rc = service_plugins.apply_preset(
            str(no_ext_preset), dry_run=True, environ=self.env, root=self.repo_root, as_json=True,
        )
        self.assertEqual(dry_rc, 0)
        msg = dry_res["message"]
        self.assertIn("1. 市场源：", msg)
        self.assertIn("2. 插件安装：", msg)
        self.assertNotIn("2. 随版扩展：", msg)
        self.assertNotIn("3. 插件安装：", msg)

        only_plugins = service_plugins._format_preset_plan({
            "preset": {"name": "仅插件", "id": "only-p", "version": "1.0.0"},
            "source": "demo.json",
            "markets": [],
            "extensions": [],
            "plugins": [{"id": "demo-alpha", "action": "unchanged", "installed_version": "1.0.0"}],
            "has_changes": False,
        })
        self.assertIn("1. 插件安装：", only_plugins)
        self.assertNotIn("2. ", only_plugins)
        self.assertNotIn("3. ", only_plugins)


if __name__ == "__main__":
    unittest.main()
