"""桌面操控档（mac_use.py desktop）的隔离单测：四道护栏、用户批准的核对、文字只走文件、截图坐标换算、审计脱敏，
和 Mac 上助手的回答怎么变成退出码。

不连任何真设备：假的 ``covey`` 命令记下每次 ``covey device run|put|get`` 的参数，按设定回 ioreg 和助手的回答。
助手的 Swift 源码在这里只做静态核对（高危 App 名单和开发机这边一致、护栏和 LaunchAgent 的关键写法都在），
编译和在真 Mac 上的冒烟另做。
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parent.parent
SCRIPT = PACKAGE / "skills" / "covey-mac-use" / "scripts" / "mac_use.py"
HELPER = PACKAGE / "helper"
TOPIC = "a" * 64
SECRET = "SECRET-TEXT-不该出现在命令行"

IOREG_ACTIVE = ('+-o Root  <class IORegistryEntry>\n    {\n      "IOConsoleLocked" = No\n      "IOConsoleUsers" = '
                '({"kCGSSessionOnConsoleKey"=Yes,"kCGSessionLoginDoneKey"=Yes,"kCGSSessionUserIDKey"=501})\n    }\n')
IOREG_LOCKED = IOREG_ACTIVE.replace('"IOConsoleLocked" = No', '"IOConsoleLocked" = Yes')

FAKE_COVEY = r'''
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
state_path = os.environ["FAKE_STATE"]
state = json.load(open(state_path))
def save():
    json.dump(state, open(state_path, "w"))
if args[:2] == ["device", "put"]:
    local, remote = args[-2], args[-1]
    state.setdefault("puts", []).append({"remote": remote, "body": open(local, encoding="utf-8").read(),
                                          "mode": oct(os.stat(local).st_mode & 0o777), "write": "--write" in args})
    save(); print(json.dumps({"path": remote})); sys.exit(0)
if args[:2] == ["device", "get"]:
    remote, local = args[-2], args[-1]
    w, h = state.get("jpeg", [1600, 1000])
    open(local, "wb").write(bytes.fromhex("ffd8ffe000104a46494600010100000100010000") + b"\xff\xc0\x00\x11\x08"
                            + h.to_bytes(2, "big") + w.to_bytes(2, "big") + bytes.fromhex("03012200021101031101ffd9"))
    print(json.dumps({"ok": True})); sys.exit(0)
assert args[:3] == ["device", "run", "--json"], args
argv = args[args.index("--") + 1:]
def reply(out="", code=0, err=""):
    save(); print(json.dumps({"code": code, "out": out, "err": err, "timed_out": False, "truncated": False})); sys.exit(0)
if argv[0] == "/usr/sbin/ioreg":
    reply(state.get("ioreg", ""))
if argv[0] == "/bin/rm":
    state.setdefault("removed", []).append(argv[-1]); reply()
assert argv[0] == "Applications/CoveyMacHelper.app/Contents/MacOS/CoveyMacHelper" and argv[1] == "call", argv
if state.get("no_helper"):
    sys.stderr.write("[covey device] mac 没有答复或出错（SpawnFailed）：spawn_failed: No such file or directory\n")
    sys.exit(4)
if argv[2] == "--file":
    request = json.loads(state["puts"][-1]["body"])
    state.setdefault("removed_inbox", []).append(argv[3])
else:
    request = json.loads(argv[2])
state.setdefault("requests", []).append(request)
answer = state.get("answers", {}).get(request["action"], {"ok": True})
reply(json.dumps(answer))
'''


def load_module():
    spec = importlib.util.spec_from_file_location("mac_use_desktop_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    module.POLL = 0.01
    return module


EXEC_BASES = tuple(base for base in (os.environ.get("BRIDGE_TEST_EXEC_TMPDIR", ""), tempfile.gettempdir(),
                                     str(Path.home() / ".cache")) if base)


def exec_tempdir() -> tempfile.TemporaryDirectory:
    """一个能直接执行脚本的临时目录（有的测试环境把默认临时目录挂成 noexec）。"""
    for base in EXEC_BASES:
        Path(base).mkdir(parents=True, exist_ok=True)
        made = tempfile.TemporaryDirectory(prefix="mac-use-desk-", dir=base)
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


def jpeg(width: int, height: int) -> bytes:
    return (bytes.fromhex("ffd8ffe000104a46494600010100000100010000") + b"\xff\xc0\x00\x11\x08"
            + struct.pack(">HH", height, width) + bytes.fromhex("03012200021101031101ffd9"))


class Fixture(unittest.TestCase):
    def setUp(self):
        self.mu = load_module()
        made = exec_tempdir()
        self.addCleanup(made.cleanup)
        self.tmp = Path(made.name)
        self.data = self.tmp / "data"
        self.state_dir = self.data / "state"
        self.task = self.tmp / "task"
        self.task.mkdir()
        (self.task / "device-turn.json").write_text(json.dumps({"topic": TOPIC}), encoding="utf-8")
        self.home = self.tmp / "home"
        self.home.mkdir()
        fake = self.tmp / "covey"
        fake.write_text("#!" + sys.executable + "\n" + FAKE_COVEY, encoding="utf-8")
        fake.chmod(0o755)
        self.log = self.tmp / "covey.log"
        self.state = self.tmp / "state.json"
        self.state.write_text(json.dumps({"ioreg": IOREG_ACTIVE}), encoding="utf-8")
        self.plugin_data = self.data / "plugins" / "data" / "mac-use"
        env = {"COVEY_DATA_HOME": str(self.data), "COVEY_STATE": str(self.state_dir), "COVEY_BIN": str(fake),
               "COVEY_PLUGIN_DATA_DIR": str(self.plugin_data), "HOME": str(self.home),
               "COVEY_TASK_DIR": str(self.task), "FAKE_LOG": str(self.log), "FAKE_STATE": str(self.state)}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in ("COVEY_LOCK_ROOT", "COVEY_DEVICES_FILE", "COVEY_SERVICE_ROOT"):
            os.environ.pop(name, None)
        for name, value in (("loopback_port", None), ("tunnel_open", True)):
            patcher = mock.patch.object(self.mu, name, return_value=value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "devices.json").write_text(json.dumps({"schema": 1, "devices": {
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"},
            "macmini": {"title": "Mac mini", "ssh": {"host": "macmini"}, "access": "write"}}}), encoding="utf-8")

    # --- 辅助

    def paths(self):
        return self.mu.find_paths()

    def desktop(self, alias="macmini", **prefs):
        self.mu.switch_mode(self.paths(), alias, "desktop")
        if prefs:
            self.mu.save_device_prefs(self.paths(), alias, **prefs)

    def fake(self, **changes):
        state = json.loads(self.state.read_text(encoding="utf-8"))
        state.update(changes)
        self.state.write_text(json.dumps(state), encoding="utf-8")

    def fake_state(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]

    def helper_requests(self):
        return self.fake_state().get("requests", [])

    def cli(self, *argv, stdin=""):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            code = self.mu.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def cli_json(self, *argv, stdin=""):
        code, out, _err = self.cli(*argv, "--json", stdin=stdin)
        return code, json.loads(out)

    def answer(self, qid="ask_click", said=("仅这次允许",), party="owner", age=60.0, topic=TOPIC, status="answered",
               app="com.apple.TextEdit", extra=()):
        folder = self.state_dir / "questions"
        folder.mkdir(parents=True, exist_ok=True)
        token = os.urandom(8).hex()
        questions = [{"id": qid, "header": "桌面操作", "question": f"要在 Mac mini 的 {app} 里点一下发送，允许吗？"},
                     *({"id": q, "question": "别的事"} for q in extra)]
        (folder / f"{token}.json").write_text(json.dumps({
            "token": token, "topic_id": topic, "status": status, "questions": questions,
            "answers": {qid: {"answers": list(said)}}, "answer_by": {"party": party, "channel": "web"},
            "answered_at": time.time() - age}), encoding="utf-8")
        return token

    def audit_lines(self):
        path = self.plugin_data / "desktop-audit.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []


class ModeTest(Fixture):
    def test_effective_mode_follows_the_same_rule_as_the_helper(self):
        prefs = self.mu.DevicePrefs
        now = 1000.0
        self.assertEqual(self.mu.effective_mode(prefs("m"), now), "silent")
        self.assertEqual(self.mu.effective_mode(prefs("m", mode="desktop"), now), "desktop")
        self.assertEqual(self.mu.effective_mode(prefs("m", mode="desktop", desktop_until=2000), now), "desktop")
        self.assertEqual(self.mu.effective_mode(prefs("m", mode="desktop", desktop_until=999), now), "silent")
        # 办公主力机的桌面操控档必须带限时，而且不超过 30 分钟：手改出来的不限时、超长限时都不算数
        self.assertEqual(self.mu.effective_mode(prefs("m", mode="desktop", is_workstation=True), now), "silent")
        self.assertEqual(self.mu.effective_mode(prefs("m", mode="desktop", is_workstation=True, desktop_until=now + 1700),
                                                now), "desktop")
        self.assertEqual(self.mu.effective_mode(prefs("m", mode="desktop", is_workstation=True, desktop_until=now + 9e9),
                                                now), "silent")

    def test_helper_policy_is_a_relative_lease(self):
        prefs = self.mu.DevicePrefs
        now = 1000.0
        self.assertEqual(self.mu.helper_policy(prefs("m"), now), {"mode": "silent", "ttl": 0, "workstation": False})
        self.assertEqual(self.mu.helper_policy(prefs("m", mode="desktop"), now),
                         {"mode": "desktop", "ttl": 12 * 3600, "workstation": False})
        self.assertEqual(self.mu.helper_policy(prefs("m", mode="desktop", is_workstation=True, desktop_until=now + 600), now),
                         {"mode": "desktop", "ttl": 600, "workstation": True})

    def test_switching_gives_the_workstation_thirty_minutes(self):
        paths = self.paths()
        cfg = self.mu.switch_mode(paths, "office-mac", "desktop", now=1000.0)
        self.assertEqual(cfg.prefs("office-mac").desktop_until, 1000.0 + 30 * 60)
        cfg = self.mu.switch_mode(paths, "macmini", "desktop", now=1000.0)
        self.assertEqual(cfg.prefs("macmini").desktop_until, 0.0)
        cfg = self.mu.switch_mode(paths, "office-mac", "silent")
        self.assertEqual((cfg.prefs("office-mac").mode, cfg.prefs("office-mac").desktop_until), ("silent", 0.0))
        with self.assertRaises(self.mu.Problem):
            self.mu.switch_mode(paths, "macmini", "turbo")

    def test_the_cli_cannot_switch_modes(self):
        code, _out, err = self.cli("desktop", "mode", "--device", "macmini")
        self.assertEqual(code, 1)
        self.assertIn("用法错", err)

    def test_silent_blocks_every_desktop_action_without_touching_the_mac(self):
        for argv in (("state",), ("screenshot", "--full", "--out", str(self.tmp / "s.jpg")),
                     ("tree", "--app", "com.apple.TextEdit"), ("act", "press", "--app", "com.apple.TextEdit",
                                                                  "--element", "w0/1", "--role", "AXButton")):
            with self.subTest(argv=argv):
                code, body = self.cli_json("desktop", *argv, "--device", "macmini")
                self.assertEqual((code, body["error_code"], body["engine"]), (2, "silent_mode", "mac-desktop"))
        self.assertEqual(self.calls(), [])
        self.assertEqual({row["error_code"] for row in self.audit_lines()}, {"silent_mode"})

    def test_an_expired_workstation_window_falls_back_to_silent(self):
        self.mu.save_device_prefs(self.paths(), "office-mac", mode="desktop", desktop_until=time.time() - 1)
        code, body = self.cli_json("desktop", "state", "--device", "office-mac")
        self.assertEqual((code, body["error_code"]), (2, "silent_mode"))
        self.assertIn("限时已过", body["message"])


class HighRiskTest(Fixture):
    def test_the_two_lists_match(self):
        """开发机和助手两边的高危 App 名单是同一张表。"""
        swift = (HELPER / "CoveyMacHelper" / "main.swift").read_text(encoding="utf-8")
        start = swift.index("let highRiskBundles")
        bundles = dict(re.findall(r'"([a-z0-9.-]+)": "(terminal|system|secrets)"', swift[start:swift.index("\n]", start)]))
        self.assertEqual(bundles, self.mu.HIGH_RISK_BUNDLES)
        names_block = swift[swift.index("let highRiskNames"):swift.index("\n]", swift.index("let highRiskNames"))]
        self.assertEqual(dict(re.findall(r'"([^"]+)": "(terminal|system|secrets)"', names_block)), self.mu.HIGH_RISK_NAMES)

    def test_risk_by_bundle_or_name(self):
        for bundle, risk in (("com.apple.Terminal", "terminal"), ("com.1password.1password", "secrets"),
                             ("com.apple.systempreferences", "system"), ("com.example.iterm2", "terminal"),
                             ("com.apple.ScriptEditor2", "terminal"), ("com.microsoft.VSCode", "terminal"),
                             ("com.apple.UserNotificationCenter", "system"), ("com.apple.TextEdit", "")):
            with self.subTest(bundle=bundle):
                self.assertEqual(self.mu.risk_of(bundle), risk)

    def test_high_risk_writes_always_need_the_owner_and_are_never_remembered(self):
        self.desktop()
        code, body = self.cli_json("desktop", "act", "click", "--app", "com.apple.Terminal", "--x", "5", "--y", "5",
                                   "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (2, "needs_approval"))
        self.assertIn("不能记住", body["hint"])
        self.assertEqual(self.calls(), [])
        self.answer(said=("允许此 App（以后免确认，可在设置页撤销）",), app="com.apple.Terminal")
        code, body = self.cli_json("desktop", "act", "click", "--app", "com.apple.Terminal", "--x", "5", "--y", "5",
                                   "--approved", "ask_click", "--remember-app", "--device", "macmini")
        self.assertEqual(code, 0, body)
        self.assertFalse(body["remembered_app"])
        self.assertEqual(self.helper_requests()[-1]["approval"], "ask_click")
        self.assertEqual(self.mu.load_config(self.paths()).prefs("macmini").allowed_apps, ())

    def test_hand_edited_allow_list_never_lets_a_high_risk_app_in(self):
        paths = self.paths()
        paths.config_file.parent.mkdir(parents=True, exist_ok=True)
        paths.config_file.write_text(json.dumps({"devices": {"macmini": {
            "mode": "desktop", "allowed_apps": ["com.apple.Terminal", "com.1password.1password", "com.apple.TextEdit",
                                                "bad app", 7]}}}), encoding="utf-8")
        self.assertEqual(self.mu.load_config(paths).prefs("macmini").allowed_apps, ("com.apple.TextEdit",))

    def test_password_manager_reads_need_approval_too(self):
        self.desktop()
        for argv in (("tree", "--app", "com.1password.1password"),
                     ("screenshot", "--app", "com.1password.1password", "--out", str(self.tmp / "p.jpg"))):
            with self.subTest(argv=argv):
                code, body = self.cli_json("desktop", *argv, "--device", "macmini")
                self.assertEqual((code, body["error_code"]), (2, "needs_approval"))
        self.assertEqual(self.calls(), [])


class ApprovalTest(Fixture):
    def setUp(self):
        super().setUp()
        self.desktop()

    def act(self, *extra, app="com.apple.TextEdit"):
        return self.cli_json("desktop", "act", "press", "--app", app, "--element", "w0/2", "--role", "AXButton",
                             "--device", "macmini", *extra)

    def test_first_time_on_an_ordinary_app_asks_then_remembers_when_the_owner_says_so(self):
        code, body = self.act()
        self.assertEqual((code, body["error_code"]), (2, "needs_approval"))
        self.assertIn("允许此 App", body["hint"])
        self.answer(said=("仅这次允许",))
        code, body = self.act("--approved", "ask_click", "--remember-app")
        self.assertEqual(code, 0, body)
        self.assertFalse(body["remembered_app"])                # 用户只选了仅这次
        self.assertEqual(self.mu.load_config(self.paths()).prefs("macmini").allowed_apps, ())
        self.answer(qid="ask_app", said=["允许此 App（以后免确认，可在设置页撤销）"])
        code, body = self.act("--approved", "ask_app", "--remember-app")
        self.assertTrue(body["remembered_app"])
        self.assertEqual(self.mu.load_config(self.paths()).prefs("macmini").allowed_apps, ("com.apple.TextEdit",))
        code, body = self.act()                                   # 记住以后免确认
        self.assertEqual((code, body["approved"]), (0, ""))

    def test_each_approval_lets_one_action_through_for_the_app_it_names(self):
        self.answer(qid="once")
        self.assertEqual(self.act("--approved", "once")[0], 0)
        code, body = self.act("--approved", "once")
        self.assertEqual((code, body["error_code"]), (2, "approval_invalid"))
        self.assertIn("用过一次", body["message"])
        self.answer(qid="for_editor")                             # 题面写的是 TextEdit
        code, body = self.act("--approved", "for_editor", app="com.apple.Notes")
        self.assertEqual((code, body["error_code"]), (2, "approval_invalid"))
        self.assertIn("题面", body["message"])
        token = self.answer(qid="two", extra=("other",))          # 一个答案号对着两道题，要说清是哪一道
        code, body = self.act("--approved", token)
        self.assertEqual((code, body["error_code"]), (2, "approval_invalid"))
        self.assertEqual(self.act("--approved", f"{token}-1")[0], 0)

    def test_the_workstation_asks_every_time_even_for_remembered_apps(self):
        self.mu.save_device_prefs(self.paths(), "office-mac", allowed_apps=("com.apple.TextEdit",))
        self.mu.switch_mode(self.paths(), "office-mac", "desktop")
        code, body = self.cli_json("desktop", "act", "press", "--app", "com.apple.TextEdit", "--element", "w0/2",
                                   "--role", "AXButton", "--device", "office-mac")
        self.assertEqual((code, body["error_code"]), (2, "needs_approval"))
        self.assertIn("办公主力机", body["message"])

    def test_answers_that_do_not_count(self):
        cases = {"butler": dict(party="butler"), "refused": dict(said=("不允许",)), "stale": dict(age=3 * 3600),
                 "other_topic": dict(topic="b" * 64), "pending": dict(status="pending"),
                 "skipped": dict(said=("用户选择不回答此题",)), "vague": dict(said=("看情况",)),
                 # 自己写的话一律不算，否定说法也就不会被当成同意
                 "not_allowed": dict(said=("不能允许",)), "dont": dict(said=("Don't allow",)),
                 "hold_on": dict(said=("先别动，确认一下再说",)), "mixed": dict(said=("仅这次允许", "其实不行"))}
        for qid, kwargs in cases.items():
            self.answer(qid=qid, **kwargs)
        for qid in (*cases, "missing"):
            with self.subTest(qid=qid):
                code, body = self.act("--approved", qid)
                self.assertEqual((code, body["error_code"]), (2, "approval_invalid"), body)
        self.assertEqual(self.helper_requests(), [])

    def test_the_answer_token_works_too_and_outside_a_topic_nothing_does(self):
        token = self.answer(qid="q1")
        code, body = self.act("--approved", token)
        self.assertEqual(code, 0, body)
        self.assertEqual(self.act("--approved", f"{token}-1")[1]["error_code"], "approval_invalid")   # 同一道题，用过了
        with mock.patch.dict(os.environ, {"COVEY_TASK_DIR": ""}):
            code, body = self.act("--approved", "q1")
        self.assertEqual((code, body["error_code"]), (2, "approval_unverifiable"))


class ScreenAndTextTest(Fixture):
    def setUp(self):
        super().setUp()
        self.desktop(allowed_apps=("com.apple.TextEdit",))

    def test_a_locked_screen_stops_before_the_helper(self):
        self.fake(ioreg=IOREG_LOCKED)
        code, body = self.cli_json("desktop", "act", "press", "--app", "com.apple.TextEdit", "--element", "w0/1",
                                   "--role", "AXButton", "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (4, "screen_locked"))
        self.assertEqual(self.helper_requests(), [])
        self.assertTrue(any("/usr/sbin/ioreg" in c for c in self.calls()))

    def test_typed_text_goes_through_a_private_file_never_the_command_line(self):
        code, body = self.cli_json("desktop", "act", "type", "--app", "com.apple.TextEdit", "--text-stdin",
                                   "--device", "macmini", stdin=SECRET + "\n")
        self.assertEqual(code, 0, body)
        puts = self.fake_state()["puts"]
        self.assertEqual(len(puts), 1)
        self.assertTrue(puts[0]["remote"].startswith("~/.covey/mac-helper/inbox/"))
        self.assertEqual(puts[0]["mode"], "0o600")
        self.assertEqual(json.loads(puts[0]["body"])["text"], SECRET)        # 末尾的换行去掉了
        self.assertEqual(len(json.loads(puts[0]["body"])["nonce"]), 32)
        for call in self.calls():
            self.assertNotIn(SECRET, json.dumps(call, ensure_ascii=False))
        run = next(c for c in self.calls() if "call" in c)
        self.assertEqual(run[run.index("call") + 1], "--file")
        self.assertEqual(list((self.plugin_data / "outbox").iterdir()), [])  # 开发机上的请求文件传完就删
        self.assertEqual(self.helper_requests()[-1]["text"], SECRET)
        audit = self.audit_lines()[-1]
        self.assertEqual((audit["op"], audit["app"], audit["payload_bytes"], audit["ok"]),
                         ("type", "com.apple.TextEdit", len(SECRET.encode()), True))
        self.assertNotIn(SECRET, (self.plugin_data / "desktop-audit.jsonl").read_text(encoding="utf-8"))

    def test_text_only_from_stdin(self):
        code, body = self.cli_json("desktop", "act", "type", "--app", "com.apple.TextEdit", "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (1, "bad_args"))
        code, _out, err = self.cli("desktop", "act", "type", "--app", "com.apple.TextEdit", "--text", SECRET)
        self.assertEqual(code, 1)
        self.assertEqual(self.calls(), [])

    def test_helper_missing_cleans_up_the_request_file(self):
        self.fake(no_helper=True)
        code, body = self.cli_json("desktop", "act", "set-value", "--app", "com.apple.TextEdit", "--element", "w0/3",
                                   "--role", "AXTextArea", "--text-stdin", "--device", "macmini", stdin=SECRET)
        self.assertEqual((code, body["error_code"]), (4, "helper_not_installed"))
        self.assertTrue(self.fake_state()["removed"][0].startswith(".covey/mac-helper/inbox/"))
        self.assertIn("helper-install-cmd", body["hint"])

    def test_helper_refusals_map_to_exit_codes(self):
        for kind, code in (("blocked", 2), ("not_ready", 4), ("failed", 5), ("bad_request", 1)):
            with self.subTest(kind=kind):
                self.fake(answers={"ax_act": {"ok": False, "kind": kind, "error_code": "occluded", "message": "挡住了"}})
                got, body = self.cli_json("desktop", "act", "press", "--app", "com.apple.TextEdit", "--element", "w0/1",
                                          "--role", "AXButton", "--device", "macmini")
                self.assertEqual((got, body["error_code"]), (code, "occluded"))


class ScreenshotTest(Fixture):
    def setUp(self):
        super().setUp()
        self.desktop(allowed_apps=("com.apple.TextEdit",))
        self.fake(jpeg=[1600, 1000], answers={"capture": {
            "ok": True, "kind": "window", "window_id": 42, "bundle_id": "com.apple.TextEdit", "origin": [100, 50],
            "size": [800, 500], "width_px": 1600, "height_px": 1000, "scale": 2.0,
            "path": "/Users/me/.covey/mac-helper/out/cap-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0.jpg"}})
        self.shot = self.tmp / "shots" / "edit.jpg"

    def take(self):
        code, body = self.cli_json("desktop", "screenshot", "--app", "com.apple.TextEdit", "--out", str(self.shot),
                                   "--device", "macmini")
        self.assertEqual(code, 0, body)
        return body

    def test_window_shot_at_full_resolution_with_its_frame(self):
        body = self.take()
        self.assertEqual((body["width_px"], body["height_px"], body["scale"]), (1600, 1000, 2.0))
        self.assertEqual(self.helper_requests()[-1]["action"], "capture")
        self.assertEqual(self.fake_state()["removed"],
                         ["/Users/me/.covey/mac-helper/out/cap-0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0.jpg"])
        frame = json.loads(self.shot.with_name("edit.jpg.json").read_text(encoding="utf-8"))
        self.assertEqual((frame["device"], frame["origin"], frame["scale"]), ("macmini", [100, 50], 2.0))

    def test_clicks_by_shot_pixels_map_to_points_without_downsampling(self):
        self.take()
        code, body = self.cli_json("desktop", "act", "click", "--app", "com.apple.TextEdit", "--x", "400", "--y", "300",
                                   "--shot", str(self.shot), "--device", "macmini")
        self.assertEqual(code, 0, body)
        request = self.helper_requests()[-1]
        self.assertEqual((request["action"], request["op"], request["x"], request["y"], request["shot_scale"]),
                         ("gui_act", "click", 300.0, 200.0, 2.0))
        self.assertEqual((request["shot_window"], request["shot_x"], request["shot_y"], request["shot_w"], request["shot_h"]),
                         (42, 100.0, 50.0, 800.0, 500.0))

    def test_a_capture_path_outside_the_helper_folder_is_not_fetched(self):
        answers = self.fake_state()["answers"]
        answers["capture"]["path"] = "/Users/me/.ssh/id_ed25519"
        self.fake(answers=answers)
        code, body = self.cli_json("desktop", "screenshot", "--app", "com.apple.TextEdit", "--out", str(self.shot),
                                   "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (5, "helper_error"))
        self.assertFalse(any(c[:2] == ["device", "get"] for c in self.calls()))

    def test_a_resized_shot_or_a_point_outside_it_is_refused(self):
        self.take()
        for argv, code_word in ((("--x", "1700", "--y", "10"), "outside_window"),):
            code, body = self.cli_json("desktop", "act", "click", "--app", "com.apple.TextEdit", *argv,
                                       "--shot", str(self.shot), "--device", "macmini")
            self.assertEqual((code, body["error_code"]), (2, code_word))
        self.shot.write_bytes(jpeg(800, 500))                       # 被缩成一半
        code, body = self.cli_json("desktop", "act", "click", "--app", "com.apple.TextEdit", "--x", "10", "--y", "10",
                                   "--shot", str(self.shot), "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (2, "scaled_shot"))
        code, body = self.cli_json("desktop", "act", "click", "--app", "com.apple.Notes", "--x", "10", "--y", "10",
                                   "--shot", str(self.shot), "--device", "macmini")
        self.assertEqual(code, 2)
        self.assertEqual([r for r in self.helper_requests() if r["action"] == "gui_act"], [])

    def test_jpeg_size_reader(self):
        path = self.tmp / "x.jpg"
        path.write_bytes(jpeg(2880, 1800))
        self.assertEqual(self.mu.jpeg_size(path), (2880, 1800))
        path.write_bytes(b"\x89PNG")
        with self.assertRaises(self.mu.Problem):
            self.mu.jpeg_size(path)


class TreeAndStateTest(Fixture):
    def setUp(self):
        super().setUp()
        self.desktop()

    def test_tree_passes_the_budget_and_says_when_it_stopped(self):
        nodes = [{"id": "w0", "depth": 0, "role": "AXWindow", "title": "未命名"},
                 {"id": "w0/1", "depth": 1, "role": "AXButton", "title": "发送", "actions": ["AXPress"]}]
        self.fake(answers={"ax_tree": {"ok": True, "nodes": nodes, "visited": 900, "truncated": True,
                                       "stopped": "max_nodes"}})
        code, body = self.cli_json("desktop", "tree", "--app", "com.apple.TextEdit", "--query", "发送",
                                   "--max-nodes", "2", "--device", "macmini")
        self.assertEqual(code, 0, body)
        request = self.helper_requests()[-1]
        self.assertEqual((request["query"], request["max_nodes"]), ("发送", 2))
        self.assertTrue(body["truncated"])
        self.assertIn("没读完", body["notes"][0])
        code, out, _err = self.cli("desktop", "tree", "--app", "com.apple.TextEdit", "--device", "macmini")
        self.assertIn("w0/1 AXButton「发送」", out)

    def test_state_and_doctor(self):
        self.fake(answers={"screen_state": {"ok": True, "session": "active", "displays": [], "frontmost": {},
                                            "windows": [], "windows_total": 0, "windows_omitted": 0},
                           "permissions": {"ok": True, "version": self.mu.HELPER_VERSION, "accessibility": True,
                                           "screen_recording": False,
                                           "policy": {"effective": "silent"}}})
        code, body = self.cli_json("desktop", "state", "--device", "macmini")
        self.assertEqual((code, body["session"]), (0, "active"))
        code, report = self.cli_json("desktop", "doctor", "--device", "macmini")
        self.assertEqual(code, 4)
        checks = {c["key"]: c["ok"] for c in report["checks"]}
        self.assertEqual(checks, {"mode": True, "ssh": True, "helper": True, "accessibility": True,
                                  "screen_recording": False, "policy": False})
        self.assertEqual(report["error_code"], "no_screen_recording")

    def test_default_desktop_device_prefers_the_desktop_mac(self):
        code, body = self.cli_json("desktop", "state")
        self.assertEqual(body["device"], "macmini")
        self.assertEqual(code, 0, body)


class HelperInstallTest(Fixture):
    def test_pushes_the_sources_and_policy_and_gives_one_short_command(self):
        self.desktop()
        code, body = self.cli_json("desktop", "helper-install-cmd", "--device", "macmini")
        self.assertEqual(code, 0, body)
        self.assertEqual(body["command"], "bash ~/.covey/install-mac-helper.sh")
        puts = {p["remote"]: p for p in self.fake_state()["puts"]}
        self.assertEqual(sorted(puts), sorted([
            "~/.covey/install-mac-helper.sh", "~/.covey/mac-helper/src/CoveyMacHelper/main.swift",
            "~/.covey/mac-helper/src/CoveyMacHelper/Info.plist", "~/.covey/mac-helper/policy.json"]))
        self.assertTrue(all(p["write"] for p in puts.values()))
        self.assertEqual(json.loads(puts["~/.covey/mac-helper/policy.json"]["body"]),
                         {"mode": "desktop", "ttl": 12 * 3600, "workstation": False})
        self.assertFalse(any("launchctl" in json.dumps(c) for c in self.calls()))     # 经 ssh 只传文件，不注册

    def test_sync_writes_what_the_settings_page_chose(self):
        self.mu.switch_mode(self.paths(), "office-mac", "desktop", now=time.time())
        code, body = self.cli_json("desktop", "sync", "--device", "office-mac")
        self.assertEqual(code, 0, body)
        policy = json.loads(self.fake_state()["puts"][-1]["body"])
        self.assertEqual((policy["mode"], policy["workstation"]), ("desktop", True))
        self.assertTrue(29 * 60 < policy["ttl"] <= 30 * 60)
        self.assertFalse(any("/usr/sbin/ioreg" in c for c in self.calls()))   # 同步只传文件，不先跑 ioreg

    def test_a_silent_answer_from_the_helper_renews_its_lease_once(self):
        self.desktop()
        self.fake(answers={"screen_state": {"ok": False, "kind": "blocked", "error_code": "silent_mode", "message": "过期"}})
        code, body = self.cli_json("desktop", "state", "--device", "macmini")
        self.assertEqual((code, body["error_code"]), (2, "silent_mode"))
        self.assertEqual([p["remote"] for p in self.fake_state()["puts"]], ["~/.covey/mac-helper/policy.json"])
        self.assertEqual(len(self.helper_requests()), 2)                    # 续了一次、重试一次，不会一直续

    def test_no_push_only_prints(self):
        code, out, _err = self.cli("desktop", "helper-install-cmd", "--no-push")
        self.assertEqual((code, out.strip()), (0, "bash ~/.covey/install-mac-helper.sh"))
        self.assertEqual(self.calls(), [])


class HelperSourceTest(unittest.TestCase):
    """助手源码的静态核对：编译和真机冒烟另做（Linux 上没有 swiftc）。"""

    def setUp(self):
        self.swift = (HELPER / "CoveyMacHelper" / "main.swift").read_text(encoding="utf-8")
        self.install = (HELPER / "install.sh").read_text(encoding="utf-8")
        self.connect = (HELPER / "mac-connect.sh").read_text(encoding="utf-8")

    def test_scripts_parse(self):
        for path in (HELPER / "install.sh", HELPER / "mac-connect.sh"):
            with self.subTest(path=path.name):
                done = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True, timeout=30)
                self.assertEqual(done.returncode, 0, done.stderr)

    def test_install_refuses_over_ssh_before_touching_anything(self):
        made = exec_tempdir()
        self.addCleanup(made.cleanup)
        stub, home = Path(made.name) / "bin", Path(made.name) / "home"
        stub.mkdir()
        home.mkdir()
        (stub / "uname").write_text("#!/bin/sh\necho Darwin\n", encoding="utf-8")
        (stub / "uname").chmod(0o755)
        env = {"PATH": f"{stub}:/usr/bin:/bin", "HOME": str(home), "SSH_CONNECTION": "192.0.2.1 50000 192.0.2.2 22"}
        done = subprocess.run(["bash", str(HELPER / "install.sh")], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(done.returncode, 1)
        self.assertIn("不要经 ssh", done.stderr)
        self.assertEqual(list(home.iterdir()), [])

    def test_launch_agent_is_interactive_aqua_and_never_installed_over_ssh(self):
        self.assertIn("<key>ProcessType</key><string>Interactive</string>", self.install)
        self.assertIn("<key>LimitLoadToSessionType</key><string>Aqua</string>", self.install)
        self.assertIn('SSH_CONNECTION', self.install)
        guard = self.install.index("SSH_CONNECTION")
        self.assertLess(guard, self.install.index("launchctl bootstrap"))
        self.assertLess(self.install.index("xcode-select -p"), self.install.index("xcrun swiftc"))

    def test_helper_guards_are_all_there(self):
        for needle in ('"silent_mode"', "AXIsProcessTrusted()", "CGPreflightScreenCaptureAccess()",
                       '"-dimsu"', '"-t", "600", "-w"', "getpeereid", "chmod(places.socket, 0o600)", '"expired"',
                       "AXUIElementCopyElementAtPosition", '"window_moved"', '"interrupted"', "workstationTTLMax",
                       "requireActiveScreen()", '"needs_approval"', '"occluded"',
                       '"scale_mismatch"', 'value_hidden', "unlink(path)", "SCScreenshotManager.captureImage"):
            with self.subTest(needle=needle):
                self.assertIn(needle, self.swift)
        # 审计只记字节数，不记文字本身
        audit = self.swift[self.swift.index("final class Audit"):self.swift.index("final class Awake")]
        self.assertIn('row["payload_bytes"] = text.utf8.count', audit)
        self.assertNotIn('row["text"]', audit)

    def test_helper_version_is_one_number_everywhere(self):
        """插件出小版本不改助手时，Mac 上的助手不算旧版；助手源码改了要三处一起升。"""
        mu = load_module()
        self.assertIn(f'let helperVersion = "{mu.HELPER_VERSION}"', self.swift)
        plist = (HELPER / "CoveyMacHelper" / "Info.plist").read_text(encoding="utf-8")
        self.assertEqual(plist.count(f"<string>{mu.HELPER_VERSION}</string>"), 2)

    def test_connect_script_knows_both_ways_ssh_prints_a_remote_forward(self):
        """Mac 的 ssh 配置里已配过同一个 RemoteForward 时不再加 -R（加了会撞端口、隧道起不来）。"""
        line = next(l for l in self.connect.splitlines() if "grep -qiE" in l and "remoteforward" in l)
        pattern = line[line.index('grep -qiE "') + len('grep -qiE "'):line.index('"; then')]
        for printed, found in (("remoteforward 2222 [127.0.0.1]:22", True),
                               ("remoteforward [127.0.0.1]:2222 [127.0.0.1]:22", True),
                               ("remoteforward 22220 [127.0.0.1]:22", False),
                               ("remoteforward [localhost]:2223 [127.0.0.1]:22", False)):
            with self.subTest(printed=printed):
                done = subprocess.run(["bash", "-c", f'printf "%s\\n" "$LINE" | grep -qiE "{pattern}"'],
                                      env={"PATH": "/usr/bin:/bin", "PORT": "2222", "LINE": printed}, timeout=30)
                self.assertEqual(done.returncode == 0, found)

    def test_connect_script_template(self):
        self.assertIn("__COVEY_PUBLIC_KEY__", self.connect)
        self.assertIn("__COVEY_TUNNEL_PORT__", self.connect)
        self.assertIn("ssh -n -o BatchMode=yes", self.connect)         # 脚本自己从标准输入来，里面的 ssh 不能读它
        code = [line for line in self.connect.splitlines() if not line.lstrip().startswith("#")]
        self.assertFalse([line for line in code if "sudo" in line])


class SetupCommandTest(Fixture):
    def test_setup_picks_name_and_port_and_writes_the_connect_script(self):
        (self.data / "devices.json").write_text(json.dumps({"schema": 1, "devices": {
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"}}}), encoding="utf-8")

        def keygen(argv, **_kw):
            Path(argv[-1]).write_text("PRIVATE-TEST-ONLY\n", encoding="utf-8")
            Path(argv[-1] + ".pub").write_text("ssh-ed25519 AAAATESTKEY covey-mac-use\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0, "", "")

        with mock.patch.object(self.mu.subprocess, "run", side_effect=keygen), \
                mock.patch.object(self.mu, "tunnel_open", side_effect=lambda port: port == 2222):
            code, body = self.cli_json("setup", "--mac-user", "alice", "--dev-ssh", "devbox", "--register")
        self.assertEqual(code, 0, body)
        self.assertEqual((body["device"], body["port"]), ("mac-2", 2223))
        self.assertEqual(body["mac_command"],
                         "ssh devbox 'cat ~/.config/covey/mac-connect-mac-2.sh' | bash -s -- devbox")
        script = self.home / ".config" / "covey" / "mac-connect-mac-2.sh"
        text = script.read_text(encoding="utf-8")
        self.assertEqual(script.stat().st_mode & 0o777, 0o600)
        self.assertIn("KEY='ssh-ed25519 AAAATESTKEY covey-mac-use'", text)
        self.assertIn("PORT='2223'", text)
        self.assertNotIn("PRIVATE-TEST-ONLY", text)
        self.assertNotIn("__COVEY_", text)
        self.assertEqual(subprocess.run(["bash", "-n", str(script)], timeout=30).returncode, 0)
        devices = json.loads((self.data / "devices.json").read_text(encoding="utf-8"))["devices"]
        self.assertEqual(devices["mac-2"]["title"], "Mac 2")
        self.assertEqual(self.mu.load_config(self.paths()).prefs("mac-2").dev_ssh, "devbox")
        self.assertEqual(self.mu.connect_command("mac-2", ""),
                         "ssh 你连开发机的ssh名 'cat ~/.config/covey/mac-connect-mac-2.sh' | bash")


if __name__ == "__main__":
    unittest.main()
