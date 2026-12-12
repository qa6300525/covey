"""Mac Use 官方插件（``plugins/mac-use``）：清单、V01–V11、协议一致性、插件自带的隔离单测（含桌面操控档的四道
护栏）、官方市场归档（含 Mac 上的桌面助手源码），以及给别的插件转交用的命令行契约（多设备发现、没接 Mac 时静默待命、
统一 JSON 字段和退出码，1.1.0 起不变）。

这里不连任何真设备：所有用例的 devices.json 里要么没有 Mac，要么只跑不碰设备的 ``devices`` 命令。
"""
from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

from covey.app.plugins.manager import PluginManager
from covey.core import plugin_manifest, plugin_market, plugin_store
from covey.service import plugin_dev

REPO_ROOT = Path(__file__).resolve().parent.parent
PLUGIN_SRC = REPO_ROOT / "plugins" / "mac-use"
INDEX_PATH = REPO_ROOT / "plugins" / "market" / "covey-plugins.json"
VERSION = "1.1.2"
ARCHIVE_PATH = REPO_ROOT / "plugins" / "market" / "packages" / f"mac-use-{VERSION}.tar.gz"
CONTRACT_ENTRY = Path("mac-use-covey-mac-use") / "scripts" / "mac_use.py"
CONTRACT_KEYS = {"ok", "engine", "device", "mode", "status", "title", "url", "final_url", "text", "screenshot", "notes",
                 "error_code", "hint"}
# 开源官方插件对聊天平台保持中立，不写死某一家 IM（按小写比对）；公司名词不写在这里，由 scripts/privacy_check.py
# 按部署给的词表（COVEY_PRIVACY_DENYLIST）查
IM_PLATFORM_WORDS = ("feishu", "飞书", "lark")


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


PACK_PLUGIN = _load_module("test_mac_use_pack_plugin", REPO_ROOT / "scripts" / "pack_plugin.py")
PRIVACY = _load_module("test_mac_use_privacy_check", REPO_ROOT / "scripts" / "privacy_check.py")


def _run_entry(entry: Path, *argv: str, env: dict[str, str]) -> tuple[int, dict]:
    done = subprocess.run([sys.executable, "-I", "-B", str(entry), *argv], capture_output=True, text=True,
                          timeout=60, env=env)
    return done.returncode, json.loads(done.stdout)


def _write_devices(data_home: Path, state_dir: Path, devices: dict, profiles: dict) -> None:
    data_home.mkdir(parents=True, exist_ok=True)
    (data_home / "devices.json").write_text(json.dumps({"schema": 1, "devices": devices}), encoding="utf-8")
    for alias, os_name in profiles.items():
        folder = state_dir / "devices" / alias
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "profile.json").write_text(json.dumps({"alias": alias, "os": os_name}), encoding="utf-8")


class ManifestTest(unittest.TestCase):
    def test_manifest_matches_the_agreed_shape(self):
        manifest = plugin_manifest.load_manifest(PLUGIN_SRC, allow_core_hook=False)
        self.assertEqual((manifest.id, manifest.name, manifest.version), ("mac-use", "Mac Use", VERSION))
        self.assertEqual(manifest.description, "借你的 Mac 打开证书网页或操作桌面软件")
        self.assertEqual((manifest.publisher, manifest.license), ("Covey 官方", "MIT"))
        self.assertTrue(manifest.official_protocol)
        self.assertEqual(plugin_manifest.check_compatibility(manifest), [])
        rt = manifest.runtime
        self.assertEqual((rt.kind, rt.activation, rt.idle_timeout_seconds), ("python_venv", "on_call", 600))
        contributes = manifest.contributes()
        skills = contributes["declarative"]["skills"]
        self.assertEqual([(s["name"], s["scopes"]) for s in skills], [("covey-mac-use", ["topic"])])
        self.assertEqual([(page["id"], page["title"]) for page in contributes["settings_pages"]], [("mac_use", "我的 Mac")])
        perms = manifest.permissions
        self.assertEqual((perms.local_data, perms.home_read), (True, True))
        self.assertEqual((perms.risk_level, perms.write_confirmation), ("high", "confirm_always"))
        self.assertEqual(tuple(perms.network_hosts), ())
        self.assertTrue(1 <= len(perms.summary) <= 4)
        raw = json.loads((PLUGIN_SRC / plugin_manifest.MANIFEST_FILENAME).read_text(encoding="utf-8"))
        self.assertNotIn("configuration", raw)       # 多设备偏好由设置页自己读写，核心不会覆盖 mac-use.json
        self.assertNotIn("auth", raw)

    def test_shipped_files_are_generic_and_isolated(self):
        for path in sorted(p for p in PLUGIN_SRC.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            rel = path.relative_to(PLUGIN_SRC).as_posix()
            source = path.read_text(encoding="utf-8")
            for word in IM_PLATFORM_WORDS:
                self.assertNotIn(word, source.lower(), f"{rel} 带了 {word!r}")
            if path.suffix != ".py":
                continue
            for node in ast.walk(ast.parse(source)):
                names = ([alias.name for alias in node.names] if isinstance(node, ast.Import)
                         else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
                for name in names:
                    self.assertFalse(name.split(".")[0] in ("covey", "extensions"), f"{rel} 导入了 {name}")
        found = io.StringIO()
        with contextlib.redirect_stdout(found), contextlib.redirect_stderr(io.StringIO()):
            code = PRIVACY.main([str(PLUGIN_SRC), __file__])     # 设了词表就连公司名词一起查，这个测试文件自己也查
        self.assertEqual(code, 0, found.getvalue())


class ValidationTest(unittest.TestCase):
    def test_static_checks_v01_to_v11_pass_without_warnings(self):
        res = plugin_dev.validate_plugin(PLUGIN_SRC)
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual(res["warnings"], [], res["message"])

    def test_conformance_v10(self):
        res = plugin_dev.run_conformance_checks(PLUGIN_SRC)
        self.assertTrue(res["ok"], res["message"])
        self.assertEqual({c["name"] for c in res["checks"]},
                         {"pre_init_guard", "initialize", "error_codes", "concurrent_ping", "graceful_shutdown"})

    def test_the_plugins_own_isolated_tests(self):
        res = plugin_dev.run_plugin_tests(PLUGIN_SRC, timeout=300)
        self.assertTrue(res["ok"], res["output"][-3000:])
        self.assertEqual(res["test_files"], ["tests/test_mac_use_cli.py", "tests/test_mac_use_desktop.py",
                                             "tests/test_mac_use_runtime.py"])


class OfficialMarketTest(unittest.TestCase):
    def test_committed_archive_and_index_match_the_source(self):
        verified = PACK_PLUGIN.verify_index_against_packages(INDEX_PATH)
        self.assertTrue(any(line.startswith(f"mac-use@{VERSION}") for line in verified), verified)
        self.assertTrue(any(line.startswith("wechat-ilink@1.0.0") for line in verified), verified)
        index = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        entry = next(p for p in index["plugins"] if p["id"] == "mac-use")
        self.assertEqual((entry["category"], entry["featured"]), ("tool", False))
        pkg = entry["packages"][0]
        self.assertEqual(pkg["url"], f"packages/mac-use-{VERSION}.tar.gz")
        with tempfile.TemporaryDirectory() as tmp:
            repacked = PACK_PLUGIN.pack_plugin_dir(PLUGIN_SRC, Path(tmp))
            self.assertEqual(pkg["sha256"], repacked.sha256,
                             "plugins/mac-use 源码和已提交的官方市场包不一致，请重跑 scripts/pack_plugin.py 更新 plugins/market/")
            self.assertEqual(ARCHIVE_PATH.read_bytes(), repacked.archive_path.read_bytes())
            self.assertEqual(entry["manifest"], repacked.manifest_dict())
        with tarfile.open(ARCHIVE_PATH, "r:gz") as tf:
            names = tf.getnames()
            self.assertFalse(any(m.issym() or m.islnk() for m in tf.getmembers()))
        root = f"mac-use-{VERSION}"
        for rel in ("skills/covey-mac-use/scripts/mac_use.py", "helper/CoveyMacHelper/main.swift",
                    "helper/CoveyMacHelper/Info.plist", "helper/install.sh", "helper/mac-connect.sh"):
            self.assertIn(f"{root}/{rel}", names)
        self.assertFalse([n for n in names if n.startswith(f"{root}/tests/")])   # 插件自带单测不进包

    def test_bundled_fallback_install_shows_high_risk_and_exposes_the_contract_entry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = plugin_store.PluginPaths(data_home=root / "data", state_dir=root / "state")
            plugin_store.ensure_layout(paths)
            real_fetch = plugin_market._stream_fetch_bytes

            def offline_https(url: str, *, max_bytes: int, timeout: int, auth_token: str = "") -> bytes:
                if str(url).startswith("https://"):
                    raise plugin_market.MarketError("simulated offline primary")
                return real_fetch(url, max_bytes=max_bytes, timeout=timeout, auth_token=auth_token)

            with mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[]), \
                    mock.patch.object(plugin_market, "_stream_fetch_bytes", side_effect=offline_https):
                refreshed = plugin_market.refresh_all_markets(paths, market_id=plugin_market.OFFICIAL_MARKET_ID)[0]
                self.assertTrue(refreshed["ok"], refreshed)
                self.assertTrue(refreshed["fallback_used"])
                plan = plugin_market.preview_install(paths, "mac-use", market_id=plugin_market.OFFICIAL_MARKET_ID)
                # 安装预览把高风险、读家目录和逐次确认写给用户看
                self.assertEqual(plan["permissions"]["risk_level"], "high")
                self.assertTrue(plan["permissions"]["home_read"])
                self.assertEqual(plan["permissions"]["write_confirmation"], "confirm_always")
                done = plugin_market.commit_install(paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True,
                                                    install_deps=False)
            self.assertEqual(done["version"], VERSION)
            self.assertEqual(done["record"]["origin_market_id"], plugin_market.OFFICIAL_MARKET_ID)
            entry = paths.active_skills_dir / CONTRACT_ENTRY
            self.assertTrue(entry.is_file())
            self.assertEqual(entry.resolve(),
                             (paths.plugin_version_dir("mac-use", VERSION) / "skills" / "covey-mac-use" / "scripts"
                              / "mac_use.py").resolve())

            # 别的插件的进程里没有 COVEY_DATA_HOME：入口按自己装在哪推出数据根
            _write_devices(root / "data", root / "state", {
                "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"}}, {})
            code, body = _run_entry(entry, "devices", "--json", env={"PATH": os.environ.get("PATH", ""),
                                                                    "HOME": str(root / "home")})
            self.assertEqual(code, 0)
            self.assertEqual([row["alias"] for row in body["devices"]], ["office-mac"])


class HandoverContractTest(unittest.TestCase):
    """别的插件（如开发机上的内网浏览插件）遇到证书拦截时按 README 的契约以子进程调用 mac_use.py。"""

    def setUp(self):
        made = tempfile.TemporaryDirectory(prefix="mac-use-contract-")
        self.addCleanup(made.cleanup)
        self.root = Path(made.name)
        self.data = self.root / "data"
        self.state_dir = self.root / "state"
        self.entry = PLUGIN_SRC / "skills" / "covey-mac-use" / "scripts" / "mac_use.py"
        self.env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.root / "home"),
                    "COVEY_DATA_HOME": str(self.data), "COVEY_STATE": str(self.state_dir),
                    "COVEY_BIN": str(self.root / "no-covey")}

    def test_no_mac_answers_in_contract_shape_without_touching_any_device(self):
        _write_devices(self.data, self.state_dir, {
            "testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"}}, {"testbox": "Linux"})
        for action, extra in (("read", ()), ("shot", ("--out", str(self.root / "x.png"))), ("eval", ("--js", "1"))):
            with self.subTest(action=action):
                code, body = _run_entry(self.entry, "browser", action, "https://intranet.example.test/page", *extra,
                                        "--from-plugin", "linux-intranet-browser", "--json", env=self.env)
                self.assertEqual(code, 4)
                self.assertTrue(CONTRACT_KEYS <= set(body), CONTRACT_KEYS - set(body))
                self.assertEqual((body["ok"], body["engine"], body["status"]), (False, "mac", "error"))
                self.assertEqual((body["error_code"], body["from_plugin"]), ("no_mac_device", "linux-intranet-browser"))
                self.assertEqual(body["url"], "https://intranet.example.test/page")
                self.assertTrue(body["hint"])
        code, report = _run_entry(self.entry, "browser", "doctor", "--json", env=self.env)
        self.assertEqual((code, report["ok"], report["error_code"]), (4, False, "no_mac_device"))
        self.assertFalse((self.root / "no-covey").exists())

    def test_desktop_on_a_silent_mac_is_refused_without_touching_it(self):
        _write_devices(self.data, self.state_dir, {
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"}}, {"office-mac": "Darwin"})
        for argv in (("state",), ("act", "press", "--app", "com.example.editor", "--element", "w0/1")):
            with self.subTest(argv=argv):
                code, body = _run_entry(self.entry, "desktop", *argv, "--device", "office-mac", "--json", env=self.env)
                self.assertEqual((code, body["engine"], body["error_code"]), (2, "mac-desktop", "silent_mode"))
        self.assertFalse((self.root / "no-covey").exists())

    def test_usage_errors_exit_1_with_a_json_body(self):
        _write_devices(self.data, self.state_dir, {}, {})
        for argv in (("browser", "read", "ftp://intranet.example.test/"), ("browser", "read"),
                     ("browser", "read", "https://intranet.example.test/", "--from-plugin", "Not An Id")):
            with self.subTest(argv=argv):
                code, body = _run_entry(self.entry, *argv, "--json", env=self.env)
                self.assertEqual(code, 1)
                self.assertTrue(CONTRACT_KEYS <= set(body))
                self.assertIn(body["error_code"], ("bad_url", "bad_args"))

    def test_lists_every_mac_with_its_own_preferences(self):
        _write_devices(self.data, self.state_dir, {
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"},
            "macmini": {"title": "家里", "ssh": {"host": "macmini"}, "access": "write"},
            "studio": {"title": "工作室", "ssh": {"host": "studio"}, "access": "read"},
            "testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"},
        }, {"macmini": "Darwin", "studio": "Darwin", "testbox": "Linux"})
        config = self.data / "plugins" / "config" / "mac-use.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"default_browser_device": "macmini", "devices": {
            "macmini": {"mode": "silent", "app": "Microsoft Edge", "window_hint": "intranet", "is_workstation": False}}}),
            encoding="utf-8")
        code, body = _run_entry(self.entry, "devices", "--json", env=self.env)
        self.assertEqual(code, 0)
        rows = {row["alias"]: row for row in body["devices"]}
        self.assertEqual(sorted(rows), ["macmini", "office-mac", "studio"])
        self.assertEqual(body["default_browser_device"], "macmini")
        self.assertEqual((rows["macmini"]["app"], rows["macmini"]["window_hint"]), ("Microsoft Edge", "intranet"))
        self.assertTrue(rows["office-mac"]["is_workstation"])
        self.assertFalse(rows["studio"]["writable"])
        self.assertEqual({row["mode"] for row in rows.values()}, {"silent"})


class RuntimeEndToEndTest(unittest.TestCase):
    def test_installed_plugin_page_waits_quietly_without_a_mac(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            self.assertEqual(PACK_PLUGIN.main([str(PLUGIN_SRC), "--out-dir", str(dist), "--market-id", "local-test",
                                               "--trust-tier", "local"]), 0)
            paths = plugin_store.PluginPaths(data_home=root / "data", state_dir=root / "state")
            (root / "state").mkdir(parents=True)
            _write_devices(root / "data", root / "state", {
                "testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"}}, {"testbox": "Linux"})
            manager = PluginManager(paths)
            try:
                with mock.patch.object(plugin_market, "_extension_declared_markets", return_value=[]):
                    source = plugin_market.add_market_source(paths, "local-test", (dist / "covey-plugins.json").as_uri(),
                                                             name="Local Test Market", trust_tier="local")
                    self.assertTrue(plugin_market.refresh_market(paths, source)["ok"])
                    preview = manager.preview_install("mac-use", market_id="local-test", include_official=False)
                installed = manager.commit_install(preview["plan_id"], preview["plan_hash"], risk_acknowledged=True,
                                                   enable_after=True, install_deps=False)
                self.assertEqual(installed["record"]["current_version"], VERSION)
                self.assertTrue(manager.supervisor.call("mac-use", "ping", {}, timeout=20.0)["ok"])
                view = manager.supervisor.call("mac-use", "workbench.view", {"entry_id": "mac_use"}, timeout=15.0)
                self.assertEqual((view["title"], view["summary"]), ("我的 Mac", "借你的 Mac 打开证书网页或操作桌面软件"))
                connect = next(s for s in view["sections"] if s["id"] == "connect_mac")
                self.assertEqual((connect["items"], connect["add"]["action_id"]), ([], "setup_mac"))
                self.assertEqual([f["name"] for f in connect["add"]["fields"]], ["mac_user", "dev_ssh_host"])
                self.assertNotIn('"fail"', json.dumps(view, ensure_ascii=False))
                res = manager.supervisor.call("mac-use", "workbench.action",
                                              {"entry_id": "mac_use", "action_id": "check", "payload": {"id": "nope"}},
                                              timeout=20.0)
                self.assertEqual((res["ok"], res["error_code"]), (False, "unknown_device"))
                manager.disable_plugin("mac-use")
            finally:
                manager.close()


if __name__ == "__main__":
    unittest.main()
