"""Mac Use 命令行（skills/covey-mac-use/scripts/mac_use.py）：用假的 covey 命令测开发机这一侧。

假 covey 命令模拟 ``covey device run|get``：跑 ioreg 时按状态文件回一段注册表输出，跑 osascript 时按载荷里的 action 回答，
浏览器的窗口和标签存在一个 JSON 里。Mac 端的 mac_browser.js 只能在真 Mac 上跑：这里查它的语法（有 node 时）和几条硬规矩。
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parent.parent
SCRIPTS = PACKAGE / "skills" / "covey-mac-use" / "scripts"
SCRIPT = SCRIPTS / "mac_use.py"
MAC_JS = SCRIPTS / "mac_browser.js"

IOREG_ACTIVE = ('+-o Root  <class IORegistryEntry>\n    {\n      "IOConsoleLocked" = No\n      "IOConsoleUsers" = '
                '({"kCGSSessionOnConsoleKey"=Yes,"kCGSessionLoginDoneKey"=Yes,"kCGSSessionUserIDKey"=501})\n    }\n')
IOREG_LOCKED = IOREG_ACTIVE.replace('"IOConsoleLocked" = No', '"IOConsoleLocked" = Yes').replace(
    '"kCGSSessionUserIDKey"=501', '"kCGSSessionUserIDKey"=501,"CGSSessionScreenIsLocked"=Yes')
IOREG_AWAY = IOREG_ACTIVE.replace('"kCGSSessionOnConsoleKey"=Yes', '"kCGSSessionOnConsoleKey"=No')

FAKE_COVEY = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
state_path = os.environ["FAKE_STATE"]
state = json.load(open(state_path))
def save():
    json.dump(state, open(state_path, "w"))
if args[:2] == ["device", "get"]:
    remote, local = args[-2], args[-1]
    open(local, "wb").write(b"PNG:" + remote.encode()); print(json.dumps({"ok": True})); sys.exit(0)
assert args[:3] == ["device", "run", "--json"], args
argv = args[args.index("--") + 1:]
alias = args[args.index("--") - 1]
if alias in state.get("offline", []):
    sys.stderr.write("[covey device] 没有答复\n"); sys.exit(4)
def reply(out="", code=0, err="", timed_out=False):
    save(); print(json.dumps({"code": code, "out": out, "err": err, "timed_out": timed_out, "truncated": False})); sys.exit(0)
if argv[0] == "/usr/sbin/ioreg":
    reply(state.get("ioreg", ""))
if argv[0] == "/bin/rm":
    state.setdefault("removed", []).append(argv[-1]); reply()
assert argv[:4] == ["/usr/bin/osascript", "-l", "JavaScript", "-e"], argv
p = json.loads(argv[-1])
chrome = state["chrome"]
if chrome.get("hang"):
    reply("", 124, "", True)
if chrome.get("error"):
    reply(json.dumps({"ok": False, "code": chrome["error"], "message": "fake " + chrome["error"]}))
if not chrome.get("running", True):
    reply(json.dumps({"ok": True, "running": False}) if p["action"] == "probe" else
          json.dumps({"ok": False, "code": "chrome_not_running", "message": "没开"}))
def summary():
    out = []
    for i, w in enumerate(chrome["windows"]):
        urls = [t["url"] for t in w["tabs"]]
        out.append({"id": w["id"], "index": i + 1, "title": w["tabs"][0]["title"], "mode": w.get("mode", "normal"),
                    "minimized": w.get("minimized", False), "visible": True, "tabs": len(urls),
                    "has_host": bool(p.get("host")) and any(p["host"] in u for u in urls),
                    "has_hint": bool(p.get("hint")) and any(p["hint"] in u for u in urls)})
    return out
if p["action"] == "probe":
    res = {"ok": True, "running": True, "frontmost": False, "windows": summary(), "js": chrome.get("js", True)}
    if not res["js"]: res["js_error"] = "js_disabled"
    if p.get("shot_path"):
        res["shot"] = {"path": p["shot_path"], "bytes": 10} if chrome.get("screen", True) else False
        if not chrome.get("screen", True): res["shot_error"] = "screencapture: could not create image"
    reply(json.dumps(res))
if p["action"] == "windows":
    reply(json.dumps({"ok": True, "frontmost": False, "windows": summary()}))
assert p["action"] == "browse", p
state.setdefault("opened", []).append({"window": p["window_id"], "url": p["url"], "visible": p["visible"], "app": p["app"]})
title, text = chrome.get("pages", {}).get(p["url"], ["页面", "正文" * 500])
page = {"title": title, "url": p["url"], "text": text if chrome.get("js", True) else "", "js": chrome.get("js", True)}
res = {"ok": True, "window_id": p["window_id"], "page": page, "closed": not chrome.get("stuck_tab"), "notes": []}
if chrome.get("browse_error"):
    res = {"ok": False, "code": chrome["browse_error"], "message": "fake", "closed": True, "notes": []}
if p.get("shot_path") and res["ok"]:
    res["shot"] = {"path": p["shot_path"], "bytes": 10}
if p.get("eval_js") and res["ok"]:
    res["eval"] = "ran:" + p["eval_js"]
if p.get("keep_tab") and res["ok"]:
    res["kept"] = 777
reply(json.dumps(res))
'''


def load_module():
    spec = importlib.util.spec_from_file_location("mac_use_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.POLL = 0.01
    return module


# 在任何用例改 HOME 之前定下来：能直接执行脚本的临时目录候选（核心的测试地图把默认临时目录放在 noexec 的
# /dev/shm，另用 BRIDGE_TEST_EXEC_TMPDIR 给一个能执行的）
EXEC_BASES = tuple(base for base in (os.environ.get("BRIDGE_TEST_EXEC_TMPDIR", ""), tempfile.gettempdir(),
                                     str(Path.home() / ".cache")) if base)


def exec_tempdir() -> tempfile.TemporaryDirectory:
    """一个能直接执行脚本的临时目录（有的测试环境把默认临时目录挂成 noexec）。"""
    for base in EXEC_BASES:
        Path(base).mkdir(parents=True, exist_ok=True)
        made = tempfile.TemporaryDirectory(prefix="mac-use-test-", dir=base)
        probe = Path(made.name) / "probe.sh"
        probe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        probe.chmod(0o700)
        try:
            if subprocess.run([str(probe)], capture_output=True, timeout=5).returncode == 0:
                return made
        except OSError:
            pass
        made.cleanup()
    raise unittest.SkipTest("没有能执行脚本的临时目录")


def lock_parent() -> str:
    """锁目录的上级：核心和插件都不认别人能改又没有粘滞位的祖先目录（有的机器 /tmp 就是 777），挑一个合格的。"""
    for base in ("/dev/shm", tempfile.gettempdir(), str(Path.home())):
        path = Path(base).resolve()
        if path.is_dir() and all(not (p.stat().st_mode & 0o022) or p.stat().st_mode & stat.S_ISVTX
                                 for p in (path, *path.parents)):
            return str(path)
    raise unittest.SkipTest("没有合格的锁目录上级")


class Fixture(unittest.TestCase):
    def setUp(self):
        self.mu = load_module()
        made = exec_tempdir()
        self.addCleanup(made.cleanup)
        self.tmp = Path(made.name)
        self.data = self.tmp / "data"
        self.state_dir = self.data / "state"
        self.home = self.tmp / "home"
        self.home.mkdir()
        fake = self.tmp / "covey"
        fake.write_text("#!" + sys.executable + "\n" + FAKE_COVEY, encoding="utf-8")
        fake.chmod(0o755)
        self.log = self.tmp / "covey.log"
        self.state = self.tmp / "state.json"
        self.reset()
        env = {"COVEY_DATA_HOME": str(self.data), "COVEY_STATE": str(self.state_dir), "COVEY_BIN": str(fake),
               "COVEY_PLUGIN_DATA_DIR": str(self.data / "plugins" / "data" / "mac-use"), "HOME": str(self.home),
               "FAKE_LOG": str(self.log), "FAKE_STATE": str(self.state)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("COVEY_LOCK_ROOT", "COVEY_DEVICES_FILE", "COVEY_SERVICE_ROOT"):
            os.environ.pop(name, None)
        # 假设备不经反向隧道：ssh -G 不去读真 ssh 配置，单独的测试再改
        for name, value in (("loopback_port", None), ("tunnel_open", True)):
            patcher = mock.patch.object(self.mu, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def reset(self):
        """三台设备（办公 Mac、自检记下是 Darwin 的 Mac mini、Linux 测试机）、亮屏未锁、浏览器两个窗口，清空调用记录。"""
        self.write_devices({
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"},
            "macmini": {"title": "家里", "ssh": {"host": "macmini"}, "access": "write"},
            "testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"},
        }, profiles={"macmini": "Darwin", "testbox": "Linux"})
        self.write_state(ioreg=IOREG_ACTIVE, chrome={"windows": [
            {"id": 11, "tabs": [{"title": "用户在看的页面", "url": "https://mail.example.test/"}]},
            {"id": 22, "tabs": [{"title": "内网首页", "url": "https://intra.example.test/home"}]}],
            "pages": {"https://intra.example.test/deny": ["无法访问", "根据企业安全策略，需要先完成设备信息授权"],
                      "https://intra.example.test/login": ["登录", "请登录后继续"]}})
        self.log.unlink(missing_ok=True)

    def write_devices(self, devices, profiles=None):
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "devices.json").write_text(json.dumps({"schema": 1, "devices": devices}), encoding="utf-8")
        for alias, os_name in (profiles or {}).items():
            folder = self.state_dir / "devices" / alias
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "profile.json").write_text(json.dumps({"alias": alias, "os": os_name}), encoding="utf-8")

    def write_state(self, **state):
        self.state.write_text(json.dumps(state), encoding="utf-8")

    def patch_state(self, **changes):
        state = json.loads(self.state.read_text(encoding="utf-8"))
        for key, value in changes.items():
            if key in ("ioreg", "offline"):
                state[key] = value
            else:
                state["chrome"][key] = value
        self.state.write_text(json.dumps(state), encoding="utf-8")

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def payloads(self):
        return [json.loads(c[-1]) for c in self.calls() if "/usr/bin/osascript" in c]

    def fake_state(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.mu.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def cli_json(self, *argv):
        code, out, _err = self.cli(*argv, "--json")
        return code, json.loads(out)

    def paths(self):
        return self.mu.find_paths()


CONTRACT_KEYS = {"ok", "engine", "device", "mode", "status", "title", "url", "final_url", "text", "screenshot", "notes",
                 "error_code", "hint"}


class DevicesTest(Fixture):
    def test_finds_macs_by_profile_or_name_and_skips_linux(self):
        code, body = self.cli_json("devices")
        self.assertEqual(code, 0)
        rows = {row["alias"]: row for row in body["devices"]}
        self.assertEqual(sorted(rows), ["macmini", "office-mac"])          # testbox 自检记下是 Linux
        self.assertEqual(body["default_browser_device"], "office-mac")
        self.assertTrue(rows["office-mac"]["is_workstation"])
        self.assertFalse(rows["macmini"]["is_workstation"])
        self.assertEqual({row["mode"] for row in rows.values()}, {"silent"})

    def test_default_and_prefs_round_trip_privately(self):
        paths = self.paths()
        self.mu.save_default_device(paths, "macmini")
        self.mu.save_device_prefs(paths, "macmini", app="Microsoft Edge", window_hint="intra", is_workstation=True)
        saved = json.loads(paths.config_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["default_browser_device"], "macmini")
        self.assertEqual(saved["devices"]["macmini"], {"mode": "silent", "app": "Microsoft Edge", "window_hint": "intra",
                                                       "is_workstation": True, "mac_user": "", "port": 2222,
                                                       "dev_ssh": "", "desktop_until": 0.0, "allowed_apps": []})
        self.assertEqual(paths.config_file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.mu.default_alias(self.mu.load_config(paths), self.mu.mac_devices(paths, self.mu.load_config(paths))),
                         "macmini")

    def test_hand_edited_bad_fields_fall_back_and_broken_file_says_so(self):
        paths = self.paths()
        paths.config_file.parent.mkdir(parents=True, exist_ok=True)
        paths.config_file.write_text(json.dumps({"default_browser_device": "Bad Name", "devices": {
            "office-mac": {"mode": "turbo", "app": "Terminal", "port": "22", "is_workstation": "yes",
                           "desktop_until": "soon", "dev_ssh": "a b; rm", "allowed_apps": "all"}}}), encoding="utf-8")
        prefs = self.mu.load_config(paths).prefs("office-mac")
        self.assertEqual((prefs.mode, prefs.app, prefs.port, prefs.is_workstation), ("silent", "auto", 2222, True))
        self.assertEqual((prefs.desktop_until, prefs.dev_ssh, prefs.allowed_apps), (0.0, "", ()))
        paths.config_file.write_text("{not json", encoding="utf-8")
        with self.assertRaises(self.mu.Problem) as caught:
            self.mu.load_config(paths)
        self.assertEqual(caught.exception.error_code, "bad_config")


class DoctorTest(Fixture):
    def check(self, report, key):
        return next(c for c in report["checks"] if c["key"] == key)

    def test_all_green_on_the_default_mac(self):
        code, report = self.cli_json("browser", "doctor")
        self.assertEqual(code, 0, report)
        self.assertTrue(report["ok"])
        self.assertEqual(report["device"], "office-mac")
        self.assertEqual(report["screen"], "active")
        self.assertEqual(report["window"]["id"], 22)                      # 不是最前面那个
        self.assertTrue(self.check(report, "screen")["ok"])
        self.assertIn("/usr/sbin/ioreg", sum(self.calls(), []))

    def test_no_mac_at_all_is_a_quiet_setup_hint(self):
        self.write_devices({"testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"}},
                           profiles={"testbox": "Linux"})
        code, report = self.cli_json("browser", "doctor")
        self.assertEqual(code, 4)
        self.assertEqual(report["error_code"], "no_mac_device")
        self.assertIn("设置 › 插件 › Mac Use", report["hint"])
        self.assertEqual(self.calls(), [])                                # 不连任何设备

    def test_each_broken_link_is_named(self):
        cases = [
            (dict(offline=["office-mac"]), "ssh", "device_offline"),
            (dict(error="not_authorized"), "browser", "not_authorized"),
            (dict(running=False), "browser", "browser_not_running"),
            (dict(js=False), "js", "js_disabled"),
            (dict(screen=False), "screen", "screen_recording"),
        ]
        for change, key, code in cases:
            with self.subTest(code=code):
                self.reset()
                self.patch_state(**change)
                _exit, report = self.cli_json("browser", "doctor")
                self.assertFalse(report["ok"])
                self.assertFalse(self.check(report, key)["ok"])
                self.assertEqual(report["error_code"], code)
                self.assertTrue(report["hint"])

    def test_read_only_device_and_tunnel_down(self):
        self.write_devices({"office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "read"}})
        _code, report = self.cli_json("browser", "doctor")
        self.assertEqual(report["error_code"], "device_read_only")
        self.write_devices({"office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"}})
        with mock.patch.object(self.mu, "loopback_port", return_value=2222), \
                mock.patch.object(self.mu, "tunnel_open", return_value=False):
            started = time.monotonic()
            code, report = self.cli_json("browser", "doctor")
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(code, 4)
        self.assertEqual(report["error_code"], "tunnel_down")
        self.assertIn("RemoteForward", "\n".join(self.check(report, "ssh")["fix"]))
        self.assertFalse([c for c in self.calls() if "/usr/bin/osascript" in c])


class ScreenStateTest(Fixture):
    def test_ioreg_states(self):
        self.assertEqual(self.mu.parse_screen(IOREG_ACTIVE), "active")
        self.assertEqual(self.mu.parse_screen(IOREG_LOCKED), "locked")
        self.assertEqual(self.mu.parse_screen(IOREG_LOCKED.replace('"IOConsoleLocked" = Yes', '"IOConsoleLocked" = No')),
                         "locked")
        self.assertEqual(self.mu.parse_screen(IOREG_AWAY), "away")
        self.assertEqual(self.mu.parse_screen("+-o Root\n{}\n"), "unknown")

    def test_ioreg_is_read_only_and_bounded(self):
        self.cli_json("browser", "doctor", "--no-screenshot")
        ioreg = [c for c in self.calls() if "/usr/sbin/ioreg" in c]
        self.assertEqual(len(ioreg), 1)
        self.assertEqual(ioreg[0][ioreg[0].index("--") + 1:], ["/usr/sbin/ioreg", "-n", "Root", "-d1"])
        self.assertLessEqual(int(ioreg[0][ioreg[0].index("--timeout") + 1]), 10)

    def test_locked_mac_still_reads_in_the_background_with_a_note(self):
        self.patch_state(ioreg=IOREG_LOCKED)
        code, body = self.cli_json("browser", "read", "https://intra.example.test/doc")
        self.assertEqual(code, 0)
        self.assertEqual(body["screen"], "locked")
        self.assertTrue(any("锁屏" in note for note in body["notes"]))


class BrowseTest(Fixture):
    def test_read_in_the_background_with_the_full_contract(self):
        code, body = self.cli_json("browser", "read", "https://intra.example.test/doc", "--from-plugin",
                                   "linux-intranet-browser")
        self.assertEqual(code, 0)
        self.assertTrue(CONTRACT_KEYS <= set(body), CONTRACT_KEYS - set(body))
        self.assertEqual((body["ok"], body["engine"], body["device"], body["status"]), (True, "mac", "office-mac", "ok"))
        self.assertEqual(body["from_plugin"], "linux-intranet-browser")
        self.assertIn("linux-intranet-browser", body["notes"][0])
        self.assertEqual(body["window"], 22)
        self.assertTrue(body["closed"])
        opened = self.fake_state()["opened"]
        self.assertEqual(opened, [{"window": 22, "url": "https://intra.example.test/doc", "visible": False, "app": "auto"}])

    def test_prefs_pick_the_browser_and_window(self):
        paths = self.paths()
        self.mu.save_device_prefs(paths, "office-mac", app="Microsoft Edge", window_hint="mail.example")
        code, body = self.cli_json("browser", "read", "https://intra.example.test/doc")
        self.assertEqual((code, body["window"]), (0, 11))
        self.assertEqual(self.fake_state()["opened"][0]["app"], "Microsoft Edge")

    def test_other_device_by_flag(self):
        code, body = self.cli_json("browser", "read", "https://intra.example.test/doc", "--device", "macmini")
        self.assertEqual((code, body["device"]), (0, "macmini"))
        self.assertTrue(any(c[c.index("--") - 1] == "macmini" for c in self.calls() if "--" in c))

    def test_shot_fetches_and_cleans_up(self):
        out = self.tmp / "out" / "x.png"
        code, body = self.cli_json("browser", "shot", "https://intra.example.test/doc", "--out", str(out))
        self.assertEqual(code, 0)
        self.assertEqual(body["screenshot"], str(out.resolve()))
        self.assertTrue(out.read_bytes().startswith(b"PNG:/tmp/covey-mac-use/"))
        self.assertEqual(len(self.fake_state()["removed"]), 1)

    def test_eval_and_keep_tab(self):
        code, body = self.cli_json("browser", "eval", "https://intra.example.test/doc", "--js", "1+1", "--keep-tab")
        self.assertEqual(code, 0)
        self.assertEqual(body["eval"], "ran:1+1")
        self.assertEqual(body["kept_tab"], 777)
        self.assertFalse(body["closed"])

    def test_blocked_and_login_exit_codes(self):
        code, body = self.cli_json("browser", "read", "https://intra.example.test/deny")
        self.assertEqual((code, body["status"], body["error_code"], body["ok"]), (2, "blocked", "blocked", False))
        code, body = self.cli_json("browser", "read", "https://intra.example.test/login")
        self.assertEqual((code, body["status"]), (3, "login"))
        self.assertEqual(self.mu.classify("x", "https://sso.example.test/login?next=1", "正文" * 900), "login")
        self.assertEqual(self.mu.classify("周报", "https://intra.example.test/a", "设备证书" + "正文" * 900), "ok")

    def test_failures_keep_the_contract_and_exit_codes(self):
        cases = [
            (dict(offline=["office-mac"]), 4, "device_offline"),
            (dict(running=False), 4, "browser_not_running"),
            (dict(browse_error="error"), 5, "browser_failed"),
            (dict(hang=True), 5, "mac_timeout"),
        ]
        for change, exit_code, error_code in cases:
            with self.subTest(error_code=error_code):
                self.reset()
                self.patch_state(**change)
                code, body = self.cli_json("browser", "read", "https://intra.example.test/doc", "--from-plugin", "x-y")
                self.assertEqual(code, exit_code)
                self.assertTrue(CONTRACT_KEYS <= set(body))
                self.assertEqual((body["ok"], body["status"], body["error_code"]), (False, "error", error_code))
                self.assertEqual((body["device"], body["from_plugin"]), ("office-mac", "x-y"))
                self.assertTrue(body["hint"])

    def test_js_off_still_returns_title_with_a_note(self):
        self.patch_state(js=False)
        code, body = self.cli_json("browser", "read", "https://intra.example.test/doc")
        self.assertEqual(code, 0)
        self.assertTrue(any("Apple 事件中的 JavaScript" in note for note in body["notes"]))

    def test_bad_input_never_reaches_the_mac(self):
        for argv in (["browser", "read", "file:///etc/passwd"], ["browser", "read", "https://a b"],
                     ["browser", "shot", "https://intra.example.test/"], ["browser", "eval", "https://intra.example.test/"],
                     ["browser", "read", "https://intra.example.test/", "--from-plugin", "Bad Id"],
                     ["browser", "read"], ["browser", "nope"]):
            with self.subTest(argv=argv):
                code, out, _err = self.cli(*argv, "--json")
                self.assertEqual(code, 1)
                body = json.loads(out)
                self.assertTrue(CONTRACT_KEYS <= set(body))
                self.assertIn(body["error_code"], ("bad_url", "bad_args"))
        self.assertEqual(self.calls(), [])

    def test_unknown_or_linux_device(self):
        code, body = self.cli_json("browser", "read", "https://intra.example.test/", "--device", "nope")
        self.assertEqual((code, body["error_code"]), (4, "device_not_registered"))
        code, body = self.cli_json("browser", "read", "https://intra.example.test/", "--device", "testbox")
        self.assertEqual((code, body["error_code"]), (4, "not_a_mac"))

    def test_human_output(self):
        code, out, _err = self.cli("browser", "read", "https://intra.example.test/doc", "--max-chars", "10")
        self.assertEqual(code, 0)
        self.assertIn("正常打开", out)
        self.assertIn("这里只印前 10 字", out)


class LockTest(Fixture):
    def test_locks_are_per_device_under_the_plugin_data_dir(self):
        paths = self.paths()
        with self.mu.device_lock(paths, "office-mac", wait=0.05):
            with self.mu.device_lock(paths, "macmini", wait=0.05):
                pass
            with self.assertRaises(self.mu.Problem) as caught:
                with self.mu.device_lock(paths, "office-mac", wait=0.05):
                    pass
        self.assertEqual((caught.exception.code, caught.exception.error_code), (5, "busy"))
        self.assertTrue((paths.plugin_data / "device-office-mac.lock").is_file())
        self.assertTrue((paths.plugin_data / "device-macmini.lock").is_file())

    def test_second_caller_waits_for_the_first(self):
        paths = self.paths()
        order = []

        def hold():
            with self.mu.device_lock(paths, "office-mac", wait=5):
                order.append("first")
                time.sleep(0.2)

        worker = threading.Thread(target=hold)
        worker.start()
        time.sleep(0.05)
        with self.mu.device_lock(paths, "office-mac", wait=5):
            order.append("second")
        worker.join()
        self.assertEqual(order, ["first", "second"])


class SetupTest(Fixture):
    def keygen(self):
        def fake(argv, **_kw):
            if argv[0] != "ssh-keygen":
                raise AssertionError(argv)
            Path(argv[-1]).write_text("PRIVATE-TEST-ONLY\n", encoding="utf-8")
            Path(argv[-1] + ".pub").write_text("ssh-ed25519 AAAATESTKEY covey-mac-use\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")
        return mock.patch.object(self.mu.subprocess, "run", side_effect=fake)

    def test_setup_key_ssh_alias_register_and_prefs(self):
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh" / "config").write_text("Host other\n    HostName example.test\n", encoding="utf-8")
        self.write_devices({})
        with self.keygen():
            code, out, _err = self.cli("setup", "--device", "office-mac", "--mac-user", "alice", "--port", "2233",
                                       "--register", "--json")
            again = self.mu.setup(self.paths(), self.home, "office-mac", "alice", 2233, register=True)
        self.assertEqual(code, 0)
        done = json.loads(out)
        text = (self.home / ".ssh" / "config").read_text(encoding="utf-8")
        self.assertIn("Host other", text)
        self.assertEqual(text.count("Host office-mac"), 1)
        self.assertIn("Port 2233", text)
        self.assertIn("User alice", text)
        self.assertTrue((self.home / ".ssh" / "config.bak-covey-mac-use").is_file())
        entry = json.loads((self.data / "devices.json").read_text(encoding="utf-8"))["devices"]["office-mac"]
        self.assertEqual((entry["ssh"], entry["access"]), ({"host": "office-mac"}, "write"))
        self.assertEqual(done["public_key"], "ssh-ed25519 AAAATESTKEY covey-mac-use")
        self.assertIn("RemoteForward 2233 127.0.0.1:22", "\n".join(done["mac_steps"]))
        self.assertNotIn("辅助功能", "\n".join(done["mac_steps"]))
        self.assertNotIn("PRIVATE-TEST-ONLY", out + json.dumps(again, ensure_ascii=False))
        self.assertTrue(any("已有" in line for line in again["done"]))
        prefs = self.mu.load_config(self.paths()).prefs("office-mac")
        self.assertEqual((prefs.mac_user, prefs.port, prefs.is_workstation), ("alice", 2233, True))

    def test_register_locks_devices_json_where_the_services_do(self):
        """服务在锁目录里锁 devices.json 时，这里也要锁同一个文件，两边才互斥。"""
        runtime = Path(tempfile.mkdtemp(prefix="mac-use-locks-", dir=lock_parent())).resolve()
        self.addCleanup(shutil.rmtree, runtime, ignore_errors=True)
        services = self.tmp / "svc"
        (services / "services").mkdir(parents=True)
        # 老部署的清单里这个设置还是改名前的写法：前缀不同，按 _LOCK_ROOT 结尾认
        (services / "services" / "one.json").write_text(
            json.dumps({"id": "one", "environment": {"OLD_PREFIX_LOCK_ROOT": str(runtime / "locks")}}), encoding="utf-8")
        self.write_devices({})
        with mock.patch.dict(os.environ, {"COVEY_SERVICE_ROOT": str(services)}):
            self.assertIn("登记了", self.mu.register_device(self.paths(), "macbook"))
            self.assertIn("已有", self.mu.register_device(self.paths(), "macbook"))
            (services / "services" / "two.json").write_text(
                json.dumps({"id": "two", "environment": {"COVEY_LOCK_ROOT": str(runtime / "other")}}), encoding="utf-8")
            with self.assertRaises(self.mu.Problem) as caught:
                self.mu.register_device(self.paths(), "macbook2")
        self.assertEqual(caught.exception.error_code, "lock_root_conflict")
        devices = (self.data / "devices.json").resolve()
        self.assertFalse(devices.with_name("devices.json.lock").exists())
        name = hashlib.sha256(os.fsencode(devices.with_name("devices.json.lock"))).hexdigest() + ".lock"
        self.assertTrue((runtime / "locks" / name).is_file())
        saved = json.loads(devices.read_text(encoding="utf-8"))
        self.assertEqual(sorted(saved["devices"]), ["macbook"])
        self.assertEqual(devices.stat().st_mode & 0o777, 0o600)

    def test_bad_input(self):
        for alias, user, port in (("office-mac", "a b; rm", 2222), ("Office", "alice", 2222), ("office-mac", "alice", 22)):
            with self.subTest(alias=alias, user=user, port=port), self.assertRaises(self.mu.Problem):
                self.mu.setup(self.paths(), self.home, alias, user, port)
        self.assertFalse((self.home / ".ssh").exists())


class ReconnectTest(Fixture):
    """离线的反向隧道 Mac 重新接上：沿用设备名和端口，早先接入、偏好里没记用户名的也行。"""

    def setUp(self):
        super().setUp()
        (self.home / ".ssh").mkdir()
        (self.home / ".ssh" / "covey_office_mac").write_text("PRIVATE-TEST-ONLY\n", encoding="utf-8")
        (self.home / ".ssh" / "covey_office_mac.pub").write_text("ssh-ed25519 AAAATESTKEY covey-mac-use\n",
                                                                 encoding="utf-8")
        no_keygen = mock.patch.object(self.mu.subprocess, "run", side_effect=AssertionError("不该跑子进程"))
        no_keygen.start()
        self.addCleanup(no_keygen.stop)

    def settings(self, **conf):
        return mock.patch.object(self.mu, "ssh_settings", return_value=conf)

    def test_an_old_mac_reuses_user_and_port_from_the_ssh_config(self):
        with self.settings(hostname="127.0.0.1", port="2222", user="alice"):
            code, body = self.cli_json("reconnect", "--device", "office-mac")
        self.assertEqual(code, 0, body)
        self.assertEqual((body["device"], body["port"]), ("office-mac", 2222))
        self.assertEqual(body["mac_command"], "ssh 你连开发机的ssh名 'cat ~/.config/covey/mac-connect-office-mac.sh' | bash")
        text = self.mu.connect_script_path(self.home, "office-mac").read_text(encoding="utf-8")
        self.assertIn("PORT='2222'", text)
        self.assertIn("KEY='ssh-ed25519 AAAATESTKEY covey-mac-use'", text)
        self.assertNotIn("PRIVATE-TEST-ONLY", text + json.dumps(body, ensure_ascii=False))
        self.assertFalse((self.home / ".ssh" / "config").exists())       # ssh 配置里那段本来就在，不动
        prefs = self.mu.load_config(self.paths()).prefs("office-mac")
        self.assertEqual((prefs.mac_user, prefs.port, prefs.is_workstation), ("alice", 2222, True))

    def test_the_dev_ssh_name_given_when_added_goes_into_the_command(self):
        self.mu.save_device_prefs(self.paths(), "macmini", dev_ssh="devbox")
        with self.settings(hostname="localhost", port="2230", user="bob"):
            body = self.mu.reconnect(self.paths(), self.home, "macmini")
        self.assertEqual(body["mac_command"],
                         "ssh devbox 'cat ~/.config/covey/mac-connect-macmini.sh' | bash -s -- devbox")

    def test_a_lost_ssh_block_comes_back_from_the_prefs(self):
        self.mu.save_device_prefs(self.paths(), "macmini", mac_user="bob", port=2230)
        with self.settings(hostname="macmini", port="22", user="tester"):
            body = self.mu.reconnect(self.paths(), self.home, "macmini")
        self.assertEqual(body["port"], 2230)
        text = (self.home / ".ssh" / "config").read_text(encoding="utf-8")
        self.assertIn(self.mu.SSH_MARK + "\nHost macmini\n", text)
        self.assertIn("Port 2230", text)
        self.assertIn("User bob", text)
        self.assertIn("PORT='2230'", self.mu.connect_script_path(self.home, "macmini").read_text(encoding="utf-8"))

    def test_a_mac_not_behind_a_tunnel_has_no_reconnect_command(self):
        with self.settings(hostname="192.0.2.5", port="22", user="me"):
            code, body = self.cli_json("reconnect", "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (4, "not_a_tunnel"))
        self.assertFalse(self.mu.connect_script_path(self.home, "macmini").exists())
        with self.settings(hostname="127.0.0.1", port="22", user="me"):
            self.assertEqual(self.cli_json("reconnect", "--device", "macmini")[1]["error_code"], "bad_tunnel")

    def test_ssh_settings_carry_the_registered_ssh_options(self):
        relay = {"host": "macmini-relay", "options": ["-F", "/x/cfg"]}
        self.write_devices({"macmini": {"title": "Mac mini", "ssh": relay, "access": "write"}},
                           profiles={"macmini": "Darwin"})
        mac = self.mu.pick_device(self.paths(), self.mu.load_config(self.paths()), "macmini")
        done = subprocess.CompletedProcess([], 0, "hostname 192.0.2.5\nport 22\nuser me\n", "")
        with mock.patch.object(self.mu.subprocess, "run", return_value=done) as run:
            self.assertEqual(self.mu.ssh_settings(mac), {"hostname": "192.0.2.5", "port": "22", "user": "me"})
        self.assertEqual(run.call_args.args[0], ["ssh", "-G", "-F", "/x/cfg", "macmini-relay"])
        bad = subprocess.CompletedProcess([], 255, "", "Bad configuration option")
        with mock.patch.object(self.mu.subprocess, "run", return_value=bad), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(self.mu.ssh_settings(mac), {})
        self.assertIn("Bad configuration option", err.getvalue())

    def test_a_new_mac_never_takes_the_port_of_an_old_mac_whose_tunnel_is_down(self):
        old_mac = {"office-mac": 2222}
        with mock.patch.object(self.mu, "loopback_port", side_effect=lambda mac: old_mac.get(mac.alias)), \
                mock.patch.object(self.mu, "tunnel_open", return_value=False):
            self.assertEqual(self.mu.next_port(self.paths()), 2223)


class RemoveTest(Fixture):
    """移除一台 Mac：只清本插件和 Covey 设备登记里的，别处写的 ssh 配置和 Mac 上的文件不动。"""

    def test_remove_clears_registration_prefs_script_and_only_its_own_ssh_block(self):
        ssh = self.home / ".ssh"
        ssh.mkdir()
        mine = self.mu.SSH_BLOCK.format(alias="macmini", port=2224, user="me", key="/k")
        theirs = "Host office-mac\n    HostName 127.0.0.1\n    Port 2222\n"
        (ssh / "config").write_text("Host other\n    HostName example.test\n" + mine + theirs, encoding="utf-8")
        self.mu.save_device_prefs(self.paths(), "macmini", mac_user="me", port=2224)
        self.mu.save_default_device(self.paths(), "macmini")
        self.mu.save_default_device(self.paths(), "macmini", desktop=True)
        self.mu.save_device_prefs(self.paths(), "office-mac", window_hint="内网")
        script = self.mu.connect_script_path(self.home, "macmini")
        script.parent.mkdir(parents=True)
        script.write_text("echo hi\n", encoding="utf-8")
        done = self.mu.remove_device(self.paths(), self.home, "macmini")
        self.assertEqual(len(done), 4, done)
        devices = json.loads((self.data / "devices.json").read_text(encoding="utf-8"))["devices"]
        self.assertEqual(sorted(devices), ["office-mac", "testbox"])
        self.assertEqual((self.data / "devices.json").stat().st_mode & 0o777, 0o600)
        self.assertIn("macmini", json.loads((self.data / "devices.json.bak-covey-mac-use").read_text(encoding="utf-8"))
                      ["devices"])
        cfg = self.mu.load_config(self.paths())
        self.assertEqual(([p.alias for p in cfg.devices], cfg.default_browser_device, cfg.default_desktop_device),
                         (["office-mac"], "", ""))
        self.assertEqual(cfg.prefs("office-mac").window_hint, "内网")
        self.assertFalse(script.exists())
        self.assertEqual((ssh / "config").read_text(encoding="utf-8"),
                         "Host other\n    HostName example.test\n" + theirs)
        self.assertTrue((ssh / "config.bak-covey-mac-use").is_file())
        kept = self.mu.remove_device(self.paths(), self.home, "office-mac")
        self.assertIn("~/.ssh/config 里的 Host office-mac 不是 Mac Use 写的，没动", kept)
        self.assertIn("Host office-mac", (ssh / "config").read_text(encoding="utf-8"))
        self.assertIn("没有 office-mac", self.mu.remove_device(self.paths(), self.home, "office-mac")[0])
        self.assertFalse([c for c in self.calls()])                     # 不连 Mac
        with self.assertRaises(self.mu.Problem):
            self.mu.remove_device(self.paths(), self.home, "../x")

    def test_drop_host_block_only_takes_the_marked_block_of_that_alias(self):
        mine = self.mu.SSH_BLOCK.format(alias="mac-2", port=2223, user="me", key="/k")
        self.assertEqual(self.mu.drop_host_block(mine.lstrip("\n"), "mac-2"), "")
        self.assertIsNone(self.mu.drop_host_block(mine, "mac-3"))
        self.assertIsNone(self.mu.drop_host_block("Host mac-2\n    Port 2223\n", "mac-2"))
        tail = "\tHost other\nHost next\n"
        self.assertEqual(self.mu.drop_host_block("Host a\n" + mine + "Host next\n", "mac-2"), "Host a\nHost next\n")
        self.assertTrue(self.mu.drop_host_block(mine + tail, "mac-2").endswith("Host next\n"))


class MacScriptTest(unittest.TestCase):
    """mac_browser.js：语法（有 node 时）和几条硬规矩。"""

    def setUp(self):
        self.text = MAC_JS.read_text(encoding="utf-8")

    def test_syntax(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("没有 node")
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "mac_browser.js"
            copy.write_text(self.text, encoding="utf-8")
            done = subprocess.run([node, "--check", str(copy)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_never_brings_the_browser_forward_or_asks_system_events(self):
        code = "\n".join(line for line in self.text.splitlines() if not line.lstrip().startswith("//"))
        self.assertNotIn(".activate(", code)
        self.assertNotIn("frontmost =", code)
        self.assertNotIn("System Events", code)                   # ssh 里问它会卡到超时
        self.assertIn("app.close(tabById(w, id))", code)          # 只关认出来的那个
        self.assertIn("function ours(", code)                     # 换了 id 也能认回来，认不出就不关
        self.assertNotIn("activeTab().close", code)


if __name__ == "__main__":
    unittest.main()
