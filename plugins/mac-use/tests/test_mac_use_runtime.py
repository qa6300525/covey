"""Mac Use 运行时（run.py）：握手，和设置页「我的 Mac」的几种状态与动作。

连 Mac 的自检、接入、切档位后的同步、推桌面助手都经 ``MacCli.run`` 起子进程跑 mac_use.py：这里把它换成假的，只看运行时
怎么调、页面怎么画。页面照定稿的极简样子核对：一台一行、离线中性灰、底部添加入口、一条可复制的命令，没有裸公钥和路径。
"""
from __future__ import annotations

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

PACKAGE = Path(__file__).resolve().parent.parent
KEY = "ssh-ed25519 AAAATESTKEY covey-mac-use"


def load_runtime():
    spec = importlib.util.spec_from_file_location("mac_use_runtime_under_test", PACKAGE / "run.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def doctor_ok(alias, screen="active"):
    return {"ok": True, "device": alias, "screen": screen, "window": {"id": 22, "title": "内网首页"},
            "checks": [{"key": "device", "title": "设备登记", "ok": True, "detail": "", "fix": []},
                       {"key": "ssh", "title": "经 ssh 连接", "ok": True, "detail": "在线", "fix": []}]}


def doctor_offline(alias):
    return {"ok": False, "device": alias, "screen": "unknown", "window": None, "checks": [
        {"key": "device", "title": "设备登记", "ok": True, "detail": "", "fix": []},
        {"key": "ssh", "title": "经 ssh 连接", "ok": False, "detail": "反向隧道 127.0.0.1:2222 没有在监听",
         "fix": ["开发机 127.0.0.1:2222 没有在监听："], "error_code": "tunnel_down"}]}


def doctor_unreachable(alias):
    """不经反向隧道接的 Mac（比如经跳板直连）连不上：没有重连命令可给。"""
    report = doctor_offline(alias)
    report["checks"][1].update(detail="没有答复", error_code="device_offline")
    return report


def doctor_js_off(alias):
    report = doctor_ok(alias)
    report["ok"] = False
    report["checks"].append({"key": "js", "title": "读正文", "ok": False, "detail": "没开", "fix": [],
                             "error_code": "js_disabled"})
    return report


class RuntimeFixture(unittest.TestCase):
    def setUp(self):
        self.rt_mod = load_runtime()
        made = tempfile.TemporaryDirectory(prefix="mac-use-rt-")
        self.addCleanup(made.cleanup)
        self.tmp = Path(made.name)
        self.data = self.tmp / "data"
        self.state_dir = self.tmp / "state"
        self.home = self.tmp / "home"
        (self.home / ".ssh").mkdir(parents=True)
        (self.home / ".ssh" / "covey_office_mac.pub").write_text(KEY + "\n", encoding="utf-8")
        (self.home / ".ssh" / "covey_office_mac").write_text("PRIVATE-TEST-ONLY\n", encoding="utf-8")
        self.data.mkdir()
        self.calls: list[list[str]] = []
        self.doctor = {"office-mac": doctor_ok("office-mac"), "macmini": doctor_offline("macmini")}
        self.desktop_doctor = {}
        self.sync_ok = True
        self.reconnect_reply = None          # None：照常给一条带占位的命令；否则 (退出码, JSON) 原样回
        self.out = io.StringIO()
        self.rt = self.rt_mod.MacUseRuntime(out_stream=self.out, environ={"PATH": "/usr/bin:/bin",
                                                                            "COVEY_USER_HOME": str(self.home)})
        patcher = mock.patch.object(self.rt_mod.MacCli, "run", autospec=True, side_effect=self.fake_run)
        patcher.start()
        self.addCleanup(patcher.stop)

    def fake_run(self, runner, args, timeout):
        self.calls.append(list(args))
        if args[:2] == ["browser", "doctor"]:
            alias = args[args.index("--device") + 1]
            return 0, json.loads(json.dumps(self.doctor.get(alias, doctor_offline(alias))))
        if args[:2] == ["desktop", "doctor"]:
            alias = args[args.index("--device") + 1]
            return 0, self.desktop_doctor.get(alias, {"ok": False, "checks": [
                {"key": "helper", "ok": False, "detail": "还没装桌面助手"}]})
        if args[:2] == ["desktop", "helper-install-cmd"]:
            return 0, {"ok": True, "command": "bash ~/.covey/install-mac-helper.sh", "pushed": []}
        if args[:2] == ["desktop", "sync"]:
            return (0, {"ok": True}) if self.sync_ok else (4, {"ok": False})
        if args[0] == "reconnect":
            alias = args[args.index("--device") + 1]
            if self.reconnect_reply is not None:
                return self.reconnect_reply
            return 0, {"ok": True, "device": alias, "port": 2222, "done": [],
                       "mac_command": f"ssh 你连开发机的ssh名 'cat ~/.config/covey/mac-connect-{alias}.sh' | bash"}
        if args[0] == "setup":
            alias = "mac-2"
            dev = args[args.index("--dev-ssh") + 1] if "--dev-ssh" in args else ""
            command = (f"ssh {dev} 'cat ~/.config/covey/mac-connect-{alias}.sh' | bash -s -- {dev}" if dev else
                       f"ssh 你连开发机的ssh名 'cat ~/.config/covey/mac-connect-{alias}.sh' | bash")
            devices = json.loads((self.data / "devices.json").read_text(encoding="utf-8"))
            devices["devices"][alias] = {"title": "Mac 2", "ssh": {"host": alias}, "access": "write"}
            (self.data / "devices.json").write_text(json.dumps(devices), encoding="utf-8")
            return 0, {"ok": True, "device": alias, "port": 2223, "done": [], "public_key": KEY, "mac_command": command}
        raise AssertionError(args)

    def write_devices(self, devices, profiles=None):
        (self.data / "devices.json").write_text(json.dumps({"schema": 1, "devices": devices}), encoding="utf-8")
        for alias, os_name in (profiles or {}).items():
            folder = self.state_dir / "devices" / alias
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "profile.json").write_text(json.dumps({"os": os_name}), encoding="utf-8")

    def init(self, **extra):
        params = {"protocol": 1, "plugin_id": "mac-use", "version": "1.1.2", "data_dir": str(self.tmp / "plugin-data"),
                  "config": {}, "secrets": {}, "connections": {}, "data_home": str(self.data),
                  "state_dir": str(self.state_dir)}
        params.update(extra)
        return self.rt.handle_request("initialize", params)

    def view(self):
        return self.rt.handle_request("workbench.view", {"entry_id": "mac_use"})

    def settled_view(self):
        self.view()
        self.wait_background()
        return self.view()

    def act(self, action_id, **payload):
        return self.rt.handle_request("workbench.action", {"entry_id": "mac_use", "action_id": action_id,
                                                           "payload": payload})

    def wait_background(self):
        for _ in range(300):
            pushing = any(s.get("state") == "pushing" for s in self.rt._pushes.states.values())
            if not self.rt._doctors.threads and not pushing:
                return
            time.sleep(0.01)

    def config(self):
        return json.loads((self.data / "plugins" / "config" / "mac-use.json").read_text(encoding="utf-8"))

    @staticmethod
    def section(view, sid):
        return next(s for s in view["sections"] if s["id"] == sid)

    @staticmethod
    def rows(view):
        return {item["id"]: item for item in next(s for s in view["sections"] if s["id"] == "macs")["items"]}

    @staticmethod
    def actions(row):
        return [a["action_id"] for a in row.get("actions") or ()]


class HandshakeTest(RuntimeFixture):
    def test_initialize_ping_and_unknown_method(self):
        with self.assertRaises(self.rt_mod._RpcErr):
            self.rt.handle_request("ping", {})
        res = self.init()
        self.assertTrue(res["ok"])
        self.assertEqual(res["capabilities"], ["settings_pages"])
        self.assertEqual(self.rt.handle_request("ping", {})["version"], "1.1.2")
        with self.assertRaises(self.rt_mod._RpcErr) as caught:
            self.rt.handle_request("nope", {})
        self.assertEqual(caught.exception.code, self.rt_mod.ERR_METHOD_NOT_FOUND)
        self.assertEqual(self.calls, [])                                   # 握手不连 Mac

    def test_cli_env_uses_the_real_home_and_the_host_paths(self):
        self.init()
        env = self.rt._runner.env
        self.assertEqual(env["HOME"], str(self.home))
        self.assertEqual(env["COVEY_DATA_HOME"], str(self.data))
        self.assertEqual(env["COVEY_STATE"], str(self.state_dir))
        self.assertEqual(env["COVEY_PLUGIN_DATA_DIR"], str(self.tmp / "plugin-data"))

    def test_without_local_data_the_page_says_so(self):
        self.init(data_home="", state_dir="")
        view = self.view()
        self.assertEqual(view["sections"][0]["kind"], "notice")
        self.assertFalse(self.act("check", id="office-mac")["ok"])

    def test_serve_stream_round_trip(self):
        frames = [{"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}},
                  {"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"data_dir": str(self.tmp / "d")}},
                  {"jsonrpc": "2.0", "id": 3, "method": "ping", "params": {}}]
        stream = io.StringIO("".join(json.dumps(f) + "\n" for f in frames) + "{bad\n"
                             + json.dumps({"jsonrpc": "2.0", "method": "shutdown", "params": {}}) + "\n")
        self.assertEqual(self.rt.serve_stream(stream), 0)
        replies = [json.loads(line) for line in self.out.getvalue().splitlines()]
        by_id = {r.get("id"): r for r in replies}
        self.assertIn("error", by_id[1])
        self.assertTrue(by_id[2]["result"]["ok"])
        self.assertTrue(by_id[3]["result"]["ok"])
        self.assertEqual(by_id[None]["error"]["code"], self.rt_mod.ERR_PARSE)


class EmptyStateTest(RuntimeFixture):
    def test_no_mac_shows_only_the_two_field_add_form(self):
        self.write_devices({"testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"}},
                           profiles={"testbox": "Linux"})
        self.init()
        view = self.view()
        self.assertEqual((view["title"], view["summary"]), ("我的 Mac", "借你的 Mac 打开证书网页或操作桌面软件"))
        connect = self.section(view, "connect_mac")
        self.assertEqual(connect["items"], [])
        self.assertIn("还没有连接 Mac", connect["empty_text"])
        self.assertEqual(connect["add"]["action_id"], "setup_mac")
        self.assertEqual([f["name"] for f in connect["add"]["fields"]], ["mac_user", "dev_ssh_host"])
        self.assertEqual(connect["add"]["submit_label"], "生成接入命令")
        text = json.dumps(view, ensure_ascii=False)
        for word in ("fail", "ssh-ed25519", "PRIVATE-TEST-ONLY", "devices.json", "/"):
            self.assertNotIn(word, text)                                   # 不报红、不露公钥和路径
        self.assertEqual(self.calls, [])                                   # 不连 ssh、不跑自检


class DevicesViewTest(RuntimeFixture):
    def setUp(self):
        super().setUp()
        self.write_devices({
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"},
            "macmini": {"title": "Mac mini", "ssh": {"host": "macmini"}, "access": "write"},
            "testbox": {"title": "测试机", "ssh": {"host": "testbox"}, "access": "write"},
        }, profiles={"macmini": "Darwin", "testbox": "Linux"})
        self.init()

    def test_one_row_a_mac_offline_is_neutral_grey(self):
        self.doctor["macmini"] = doctor_unreachable("macmini")
        view = self.settled_view()
        rows = self.rows(view)
        self.assertEqual(sorted(rows), ["macmini", "office-mac"])
        office, mini = rows["office-mac"], rows["macmini"]
        self.assertEqual((office["title"], office["badge"], office["tone"]), ("办公 Mac", "在线", "done"))
        self.assertEqual(office["subtitle"], "默认 · 仅网页 · 未锁屏")
        self.assertEqual(self.actions(office), ["desktop_on", "check", "remove"])
        self.assertTrue(office["actions"][0]["danger"])                    # 办公主力机开桌面操控先确认一次
        self.assertIn("30 分钟", office["actions"][0]["confirm_text"])
        remove = office["actions"][-1]
        self.assertEqual((remove["label"], remove["danger"]), ("移除", True))   # 移除原地确认一次
        self.assertIn("Mac 上的文件不动", remove["confirm_text"])
        self.assertEqual((mini["badge"], mini["tone"]), ("离线", "stop"))
        self.assertEqual(mini["subtitle"], "仅网页 · 合盖或反向隧道未连接")
        self.assertEqual(self.actions(mini), ["check", "remove"])          # 不是经反向隧道接的，没有重连命令
        entry = self.section(view, "add_entry")["fields"][0]
        self.assertEqual((entry["label"], entry["button_label"], entry["button_action_id"]),
                         ("连接另一台 Mac", "添加 Mac", "toggle_add_mac"))
        self.assertEqual({s["id"] for s in view["sections"]}, {"macs", "add_entry"})
        text = json.dumps(view, ensure_ascii=False)
        for word in ('"fail"', "ssh-ed25519", "devices.json", "默认用哪台", "浏览器偏好", "静默档"):
            self.assertNotIn(word, text)
        doctors = sorted(c[c.index("--device") + 1] for c in self.calls if c[:2] == ["browser", "doctor"])
        self.assertEqual(doctors, ["macmini", "office-mac"])

    def test_needs_permission_is_amber_with_one_hint(self):
        self.doctor["macmini"] = doctor_js_off("macmini")
        row = self.rows(self.settled_view())["macmini"]
        self.assertEqual((row["badge"], row["tone"]), ("待授权", "wait"))
        self.assertEqual(row["subtitle"], "请在浏览器菜单勾上「允许 Apple 事件中的 JavaScript」")
        self.assertEqual(self.actions(row), ["set_default", "desktop_on", "check", "remove"])

    def test_set_default_and_check(self):
        self.doctor["macmini"] = doctor_ok("macmini")
        self.assertTrue(self.act("set_default", id="macmini")["ok"])
        self.assertEqual(self.config()["default_browser_device"], "macmini")
        rows = self.rows(self.settled_view())
        self.assertTrue(rows["macmini"]["subtitle"].startswith("默认 · "))
        self.assertIn("set_default", self.actions(rows["office-mac"]))
        before = len([c for c in self.calls if c[:2] == ["browser", "doctor"]])
        self.assertEqual(self.act("check", id="macmini"), {"ok": True, "toast": "Mac mini 能用"})
        self.assertEqual(len([c for c in self.calls if c[:2] == ["browser", "doctor"]]), before + 1)
        self.assertFalse(self.act("check", id="testbox")["ok"])

    def test_add_mac_gives_one_copyable_command_that_folds_once_connected(self):
        self.settled_view()
        self.assertTrue(self.act("toggle_add_mac", key="add_mac_entry")["ok"])
        form = self.section(self.view(), "connect_mac")["add"]
        self.assertEqual([f["name"] for f in form["fields"]], ["mac_user", "dev_ssh_host"])
        for bad in (dict(mac_user="a b"), dict(mac_user="alice", dev_ssh_host="dev box;rm")):
            with self.subTest(bad=bad):
                self.assertFalse(self.act("setup_mac", section_id="connect_mac", **bad)["ok"])
        self.assertFalse([c for c in self.calls if c[0] == "setup"])
        res = self.act("setup_mac", section_id="connect_mac", mac_user="alice", dev_ssh_host="devbox")
        self.assertTrue(res["ok"], res)
        self.assertEqual(next(c for c in self.calls if c[0] == "setup"),
                         ["setup", "--mac-user", "alice", "--dev-ssh", "devbox", "--register", "--json"])
        self.doctor["mac-2"] = doctor_offline("mac-2")
        view = self.settled_view()
        card = self.section(view, "connect_mac-2")["fields"][0]
        command = "ssh devbox 'cat ~/.config/covey/mac-connect-mac-2.sh' | bash -s -- devbox"
        self.assertEqual((card["label"], card["status_text"], card["tone"]), ("在 Mac 终端粘贴执行", "待完成", "wait"))
        self.assertEqual((card["copy_text"], card["copy_label"]), (command, "复制命令"))
        self.assertEqual(card["description"], "执行完点「我已执行，检查连接」，连通后这里自动收起。")  # 命令只在复制框里出现一次
        self.assertEqual((card["button_label"], card["button_action_id"]), ("我已执行，检查连接", "check_connect"))
        self.assertIn("远程登录", self.section(view, "connect_note")["text"])
        self.assertNotIn("connect_mac", {s["id"] for s in view["sections"]})  # 生成后表单收起
        self.assertIn("还没连上", self.act("check_connect", key="connect_mac-2")["toast"])
        self.doctor["mac-2"] = doctor_ok("mac-2")
        self.assertEqual(self.act("check_connect", key="connect_mac-2")["toast"], "Mac 2 连上了")
        self.assertNotIn("connect_mac-2", {s["id"] for s in self.settled_view()["sections"]})

    def test_reconnect_command_for_a_mac_added_here(self):
        """在这里添加过的 Mac（偏好里记着用户名），哪怕自检没认出是隧道，也给重连命令。"""
        self.doctor["macmini"] = doctor_unreachable("macmini")
        (self.data / "plugins" / "config").mkdir(parents=True)
        (self.data / "plugins" / "config" / "mac-use.json").write_text(json.dumps({"devices": {
            "macmini": {"mac_user": "me", "port": 2224, "dev_ssh": "devbox"}}}), encoding="utf-8")
        row = self.rows(self.settled_view())["macmini"]
        self.assertEqual(self.actions(row), ["reconnect", "check", "remove"])
        command = "ssh devbox 'cat ~/.config/covey/mac-connect-macmini.sh' | bash -s -- devbox"
        self.reconnect_reply = (0, {"ok": True, "device": "macmini", "port": 2224, "done": [], "mac_command": command})
        self.assertTrue(self.act("reconnect", id="macmini")["ok"])
        self.assertIn(["reconnect", "--device", "macmini", "--json"], self.calls)
        card = self.section(self.view(), "connect_macmini")["fields"][0]
        self.assertEqual(card["copy_text"], command)
        self.assertEqual(card["description"], "执行完点「我已执行，检查连接」，连通后这里自动收起。")

    def test_an_old_tunnel_mac_without_prefs_gets_a_reconnect_command_too(self):
        """早先接入的 Mac 偏好里没记用户名：自检认出反向隧道没在听，就给重连命令，不再只剩「检查」。"""
        self.assertFalse((self.data / "plugins" / "config" / "mac-use.json").exists())
        row = self.rows(self.settled_view())["macmini"]
        self.assertEqual(self.actions(row), ["reconnect", "check", "remove"])
        self.assertIn("在 Mac 终端粘贴", self.act("reconnect", id="macmini")["toast"])
        card = self.section(self.view(), "connect_macmini")["fields"][0]
        command = "ssh 你连开发机的ssh名 'cat ~/.config/covey/mac-connect-macmini.sh' | bash"
        self.assertEqual((card["copy_text"], card["copy_label"]), (command, "复制命令"))
        self.assertTrue(card["description"].startswith("先把命令里的「你连开发机的ssh名」换成"))
        self.assertNotIn(command, card["description"])

    def test_reconnect_says_why_when_no_command_can_be_made(self):
        self.settled_view()
        self.reconnect_reply = (4, {"ok": False, "error_code": "not_a_tunnel",
                                    "message": "Mac mini 不是经反向隧道接的，没有重连命令"})
        res = self.act("reconnect", id="macmini")
        self.assertEqual(res["error_code"], "reconnect_failed")
        self.assertIn("不是经反向隧道接的", res["error_text"])
        self.assertNotIn("connect_macmini", {s["id"] for s in self.view()["sections"]})

    def test_remove_clears_what_this_plugin_made_and_empties_back_to_the_add_form(self):
        cli = self.rt_mod.cli
        config_dir = self.data / "plugins" / "config"
        config_dir.mkdir(parents=True)
        (config_dir / "mac-use.json").write_text(json.dumps({"default_browser_device": "macmini", "devices": {
            "macmini": {"mac_user": "me", "port": 2224}, "office-mac": {"window_hint": "内网"}}}), encoding="utf-8")
        script = cli.connect_script_path(self.home, "macmini")
        script.parent.mkdir(parents=True)
        script.write_text("echo hi\n", encoding="utf-8")
        ssh_config = self.home / ".ssh" / "config"
        theirs = "# 别的工具写的\nHost office-mac\n    HostName 127.0.0.1\n    Port 2222\n"
        ssh_config.write_text("Host other\n    HostName example.test\n"
                              + cli.SSH_BLOCK.format(alias="macmini", port=2224, user="me", key="/k") + theirs,
                              encoding="utf-8")
        self.settled_view()
        self.rt._unsynced.add("macmini")
        before = len(self.calls)
        with mock.patch.dict(os.environ), mock.patch.object(cli, "_lock_root", return_value=None):
            os.environ.pop("COVEY_DEVICES_FILE", None)                    # 只改这里的临时 devices.json
            res = self.act("remove", id="macmini")
            self.assertEqual(res, {"ok": True, "toast": "已移除 Mac mini，Mac 上的文件没动"})
            self.assertEqual(self.calls[before:], [])                      # 不连 Mac
            devices = json.loads((self.data / "devices.json").read_text(encoding="utf-8"))["devices"]
            self.assertEqual(sorted(devices), ["office-mac", "testbox"])
            backup = json.loads((self.data / "devices.json.bak-covey-mac-use").read_text(encoding="utf-8"))
            self.assertIn("macmini", backup["devices"])
            self.assertEqual(self.config(), {"default_browser_device": "", "default_desktop_device": "", "devices": {
                "office-mac": cli.load_config(self.rt._paths).prefs("office-mac").to_json()}})
            self.assertFalse(script.exists())
            self.assertEqual(ssh_config.read_text(encoding="utf-8"),
                             "Host other\n    HostName example.test\n" + theirs)
            self.assertEqual(json.loads((self.tmp / "plugin-data" / "unsynced.json").read_text(encoding="utf-8")), [])
            self.assertEqual(sorted(self.rows(self.view())), ["office-mac"])
            res = self.act("remove", id="office-mac")
        self.assertIn("Host office-mac 不是 Mac Use 写的，留着没动", res["toast"])
        self.assertIn("Host office-mac", ssh_config.read_text(encoding="utf-8"))
        view = self.view()
        self.assertEqual([s["id"] for s in view["sections"]], ["connect_mac"])   # 删空了回到添加表单
        self.assertEqual(self.section(view, "connect_mac")["empty_text"], self.rt_mod.EMPTY_TEXT)
        self.assertFalse(self.act("remove", id="office-mac")["ok"])

    def test_unknown_action_and_entry(self):
        self.assertEqual(self.act("nope")["error_code"], "unknown_action")
        res = self.rt.handle_request("workbench.action", {"entry_id": "other", "action_id": "check"})
        self.assertEqual(res["error_code"], "invalid_entry")


class DesktopModeTest(RuntimeFixture):
    def setUp(self):
        super().setUp()
        self.write_devices({
            "office-mac": {"title": "办公 Mac", "ssh": {"host": "office-mac"}, "access": "write"},
            "macmini": {"title": "Mac mini", "ssh": {"host": "macmini"}, "access": "write"},
        }, profiles={"macmini": "Darwin"})
        self.doctor["macmini"] = doctor_ok("macmini")
        self.init()
        self.settled_view()

    def test_turning_on_desktop_pushes_the_helper_and_shows_one_short_command(self):
        res = self.act("desktop_on", id="macmini")
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.config()["devices"]["macmini"]["mode"], "desktop")
        self.assertEqual(self.config()["devices"]["macmini"]["desktop_until"], 0.0)
        view = self.settled_view()
        self.assertIn(["desktop", "helper-install-cmd", "--device", "macmini", "--json"], self.calls)
        row = self.rows(view)["macmini"]
        self.assertEqual((row["badge"], row["tone"], row["subtitle"]), ("待授权", "wait", "桌面操控 · 桌面助手还没装好"))
        self.assertIn("desktop_off", self.actions(row))
        card = self.section(view, "helper_macmini")["fields"][0]
        self.assertEqual((card["label"], card["status_text"]), ("Mac mini · 安装桌面助手", "待授权"))
        self.assertEqual(card["copy_text"], "bash ~/.covey/install-mac-helper.sh")
        self.assertEqual(card["button_action_id"], "check_helper")
        self.desktop_doctor["macmini"] = {"ok": True, "checks": []}
        self.assertEqual(self.act("check_helper", key="helper_macmini")["toast"], "Mac mini 的桌面助手可以用了")
        view = self.settled_view()
        self.assertNotIn("helper_macmini", {s["id"] for s in view["sections"]})
        self.assertEqual(self.rows(view)["macmini"]["subtitle"], "桌面操控 · 未锁屏")

    def test_the_workstation_gets_thirty_minutes(self):
        before = time.time()
        self.assertTrue(self.act("desktop_on", id="office-mac")["ok"])
        until = self.config()["devices"]["office-mac"]["desktop_until"]
        self.assertGreaterEqual(until, before + 30 * 60 - 1)
        self.wait_background()
        self.assertIn("自动关", self.rows(self.view())["office-mac"]["subtitle"])

    def test_turning_off_syncs_the_helper_and_retries_on_check_when_offline(self):
        self.act("desktop_on", id="macmini")
        self.wait_background()
        self.sync_ok = False
        res = self.act("desktop_off", id="macmini")
        self.assertIn("连上后点一次「检查」", res["toast"])
        self.assertEqual(self.config()["devices"]["macmini"]["mode"], "silent")
        self.assertIn("macmini", self.rt._unsynced)
        self.sync_ok = True
        self.act("check", id="macmini")
        self.assertNotIn("macmini", self.rt._unsynced)
        self.assertEqual(len([c for c in self.calls if c[:2] == ["desktop", "sync"]]), 2)

    def test_turning_desktop_on_again_pushes_and_syncs_again(self):
        """开、关、再开（或办公主力机到点后重开）：每次开都重推一遍，助手那边才会回到桌面档。"""
        for _ in range(2):
            self.act("desktop_on", id="macmini")
            self.wait_background()
            self.act("desktop_off", id="macmini")
        self.act("desktop_on", id="macmini")
        self.wait_background()
        pushes = [c for c in self.calls if c[:2] == ["desktop", "helper-install-cmd"]]
        self.assertEqual(len(pushes), 3)

    def test_an_owed_sync_survives_a_restart_and_is_paid_once_the_mac_is_back(self):
        self.act("desktop_on", id="macmini")
        self.wait_background()
        self.sync_ok = False
        self.act("desktop_off", id="macmini")
        saved = json.loads((self.tmp / "plugin-data" / "unsynced.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, ["macmini"])
        fresh = self.rt_mod.MacUseRuntime(out_stream=io.StringIO(), environ={"PATH": "/usr/bin:/bin",
                                                                            "COVEY_USER_HOME": str(self.home)})
        self.rt = fresh
        self.init()
        self.assertEqual(self.rt._unsynced, {"macmini"})
        self.sync_ok = True
        self.settled_view()                                   # Mac 在线：后台补同步
        for _ in range(300):
            if not self.rt._syncing and not self.rt._unsynced:
                break
            time.sleep(0.01)
        self.assertEqual(self.rt._unsynced, set())
        self.assertEqual(json.loads((self.tmp / "plugin-data" / "unsynced.json").read_text(encoding="utf-8")), [])

    def test_a_forced_check_while_one_runs_is_queued(self):
        doctors = self.rt._doctors
        gate = __import__("threading").Event()
        real = self.fake_run

        def slow(runner, args, timeout):
            if args[:2] == ["browser", "doctor"]:
                gate.wait(5)
            return real(runner, args, timeout)

        self.rt_mod.MacCli.run.side_effect = slow
        self.addCleanup(setattr, self.rt_mod.MacCli.run, "side_effect", real)
        doctors.refresh(["macmini"], force=True)
        doctors.refresh(["macmini"], force=True, desktop=frozenset({"macmini"}))
        self.assertEqual(doctors.again, {"macmini": True})
        gate.set()
        for _ in range(300):
            if not doctors.threads:
                break
            time.sleep(0.01)
        self.assertEqual(doctors.again, {})
        self.assertIn(["desktop", "doctor", "--device", "macmini", "--json"], self.calls)

    def test_allowed_apps_can_be_revoked(self):
        config = self.data / "plugins" / "config" / "mac-use.json"
        saved = json.loads(config.read_text(encoding="utf-8")) if config.exists() else {"devices": {}}
        saved.setdefault("devices", {})["macmini"] = {"allowed_apps": ["com.apple.TextEdit", "com.apple.Notes"]}
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps(saved), encoding="utf-8")
        listed = self.section(self.view(), "allowed_apps")["items"]
        self.assertEqual([i["id"] for i in listed], ["macmini|com.apple.Notes", "macmini|com.apple.TextEdit"])
        self.assertTrue(listed[0]["actions"][0]["danger"])
        self.assertTrue(self.act("revoke_app", id="macmini|com.apple.Notes")["ok"])
        self.assertEqual(self.config()["devices"]["macmini"]["allowed_apps"], ["com.apple.TextEdit"])


if __name__ == "__main__":
    unittest.main()
