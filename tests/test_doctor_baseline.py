"""The doctor's checks of how a machine's deployments are set up (service/doctor_baseline.py, T1202): agy's 中途汇报 rule and
nudge hook in the service's HOME, how far a bot is behind with its daily automatic upgrade, and the bots of one root or data home
in each other's way; each read only, said and never degrading, and absent where it has nothing to say: in the JSON report, the
terminal's summary (service/doctor_words.py)."""
from __future__ import annotations

import json
import os
import stat
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from support import exec_tempdir
from covey.core import upgrader
from covey.core.process import service_key
from covey.service import doctor, doctor_baseline, doctor_words
from covey.service.doctor_baseline import agy_baseline, instances, release_of, script_of, upgrade_row

NOW = 1_796_200_000.0
RULE = "## 中途汇报：不要长时间闷头调用工具\n每次一两句。\n"


class Case(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.home = self.root / "home"
        self.config = self.home / ".gemini" / "config"

    def hooks(self, data):
        self.config.mkdir(parents=True, exist_ok=True)
        (self.config / "hooks.json").write_text(data if isinstance(data, str) else json.dumps(data))

    def rule(self, text=RULE, where="config"):
        folder = self.config if where == "config" else self.home / ".gemini"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "GEMINI.md").write_text(text)

    def script(self):
        path = self.config / "hooks" / "nudge.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("print('{}')\n")
        return path


def hook(command, **spec):
    return {"enabled": True, "PreInvocation": [{"type": "command", "timeout": 5, "command": command}], **spec}


class AgyBaselineTests(Case):
    def test_nothing_set_up_says_both_with_the_advice(self):
        found = agy_baseline(self.home)
        self.assertEqual((found["rule"], found["hooks_file"], found["hooks"]), ("missing", "missing", []))
        self.assertEqual(len(found["problems"]), 2)
        self.assertIn("没有「中途汇报」规则", found["problems"][0])
        self.assertIn("没登记 PreInvocation 轻推钩子", found["problems"][1])
        self.assertIn("Covey 只读不改", found["advice"])
        self.assertFalse(self.home.exists())  # Read only: nothing made.

    def test_a_rule_and_an_absolute_hook_that_is_there_is_all_well(self):
        self.rule()
        script = self.script()
        self.hooks({"other": {"enabled": True, "PreToolUse": [{"type": "command", "command": "x"}]},
                    "silent-nudge": hook(f"python3 -I {script}")})
        found = agy_baseline(self.home)
        self.assertEqual((found["rule"], found["problems"]), ("ok", []))
        self.assertEqual(found["hooks"], [{"name": "silent-nudge", "script": str(script), "state": "ok"}])
        self.assertNotIn("advice", found)
        before = {path: path.stat().st_mtime_ns for path in self.home.rglob("*")}
        agy_baseline(self.home)
        self.assertEqual(before, {path: path.stat().st_mtime_ns for path in self.home.rglob("*")})  # Nothing written.

    def test_the_rule_may_be_in_either_rules_file_and_one_that_cannot_be_read_is_said(self):
        self.rule(where="home")
        self.assertEqual(agy_baseline(self.home)["rule"], "ok")
        self.rule("# 别的规矩\n")
        self.assertEqual(agy_baseline(self.home)["rule"], "ok")  # ~/.gemini/GEMINI.md has it.
        (self.home / ".gemini" / "GEMINI.md").unlink()
        self.assertEqual(agy_baseline(self.home)["rule"], "missing")
        (self.config / "GEMINI.md").unlink()
        (self.config / "GEMINI.md").mkdir()  # Not a file: reading it fails.
        found = agy_baseline(self.home)
        self.assertEqual(found["rule"], "unreadable")
        self.assertIn("读不出来", found["problems"][0])

    def test_a_hook_by_home_variable_relative_or_gone_is_said_with_the_absolute_path_to_write(self):
        self.rule()
        self.hooks({"a": hook("python3 -I $HOME/.gemini/config/hooks/nudge.py"), "b": hook("~/bin/nudge.sh"),
                    "c": hook("python3 -B -I hooks/nudge.py"), "d": hook(f"{self.root}/gone.py"),
                    "e": hook("python3 ${HOME}/n.py"), "off": hook("python3 /x.py", enabled=False),
                    "kind": {"PreInvocation": [{"type": "http", "url": "http://x"}]}, "bad": {"PreInvocation": {"x": 1}}})
        found = agy_baseline(self.home)
        states = {one["name"]: one["state"] for one in found["hooks"]}
        self.assertEqual(states, {"a": "variable", "b": "variable", "c": "relative", "d": "missing", "e": "variable"})
        fixes = {one["name"]: one.get("fix") for one in found["hooks"]}
        self.assertEqual(fixes["a"], f"{self.home}/.gemini/config/hooks/nudge.py")
        self.assertEqual(fixes["b"], f"{self.home}/bin/nudge.sh")
        self.assertEqual(fixes["e"], f"{self.home}/n.py")
        self.assertEqual(len(found["problems"]), 5)
        self.assertIn(f"改成 {self.home}/.gemini/config/hooks/nudge.py", found["problems"][0])
        self.assertIn("不是绝对路径", found["problems"][2])
        self.assertIn("不存在", found["problems"][3])

    def test_a_hooks_file_that_is_no_object_or_has_no_nudge(self):
        self.rule()
        for text in ("{not json", "[1, 2]"):
            self.hooks(text)
            found = agy_baseline(self.home)
            self.assertEqual(found["hooks_file"], "unreadable")
            self.assertIn("读不成 JSON 对象", found["problems"][0])
        self.hooks("   \n")
        self.assertEqual(agy_baseline(self.home)["hooks_file"], "missing")
        self.hooks({"budget": {"PreToolUse": [{"type": "command", "command": "/x"}]}})
        found = agy_baseline(self.home)
        self.assertEqual((found["hooks_file"], found["hooks"]), ("ok", []))
        self.assertIn("没登记 PreInvocation 轻推钩子", found["problems"][0])

    def test_the_script_of_a_command(self):
        self.assertEqual(script_of("python3 -I /a/b.py --flag"), "/a/b.py")
        self.assertEqual(script_of("/usr/bin/python3.11 -B -I '/a b/c.py'"), "/a b/c.py")
        self.assertEqual(script_of("/opt/hook.sh arg"), "/opt/hook.sh")
        self.assertEqual(script_of("bash"), "")
        self.assertEqual(script_of("python3 'unclosed"), "'unclosed")  # shlex refuses it: split on spaces.
        self.assertEqual(script_of("FLUX_SOCKET_PATH=/x/hooks.sock /opt/flux/hook --event pre"), "/opt/flux/hook")
        self.assertEqual(script_of("env FOO=1 -u BAR python3 -I /a/b.py --flag"), "/a/b.py")

    def test_env_prefix_inline_shell_and_noop_fix_do_not_false_positive(self):
        self.rule()
        bin_file = self.script()
        orca_cmd = (
            'ORCA_HOOK_AGENT_PID="${PPID:-}"; export ORCA_HOOK_AGENT_PID; '
            "if [ -n \"${ORCA_PANE_KEY-}${ORCA_AGENT_PANE-}\" ] && [ -f '/opt/orca/hook.sh' ]; "
            "then ORCA_ANTIGRAVITY_EVENT='PreInvocation' /bin/sh '/opt/orca/hook.sh'; else :; fi"
        )
        self.hooks({
            "flux-island-antigravity": hook(f"FLUX_SOCKET_PATH=/absolute/flux.sock {bin_file} --event pre"),
            "env-wrapped": hook(f"env FOO=1 BAR=2 python3 -I {bin_file}"),
            "orca-status": hook(orca_cmd),
            "inline-exec-ok": hook(f"bash -c 'exec {bin_file} \"$@\"'"),
            "non-home-var": hook("$CUSTOM_TOOL_DIR/hook.sh"),
        })
        found = agy_baseline(self.home)
        self.assertEqual(found["problems"], [])
        self.assertTrue(all(h["state"] == "ok" for h in found["hooks"]), found["hooks"])

        # Inline shell referencing $HOME still warns with a real changed fix; missing inline/compound targets warn missing/relative.
        self.hooks({
            "inline-home": hook("bash -c 'python3 $HOME/.gemini/config/hooks/nudge.py'"),
            "inline-missing": hook(f"sh -c 'exec {self.root}/missing-hook.sh \"$@\"'"),
            "compound-missing": hook(f"{self.root}/missing-compound.sh && echo done"),
            "compound-relative": hook("python3 hooks/rel.py | cat"),
        })
        found2 = agy_baseline(self.home)
        by_name = {h["name"]: h for h in found2["hooks"]}
        self.assertEqual(by_name["inline-home"]["state"], "variable")
        self.assertNotEqual(by_name["inline-home"]["fix"], by_name["inline-home"]["script"])
        self.assertIn(str(self.home), by_name["inline-home"]["fix"])
        self.assertEqual(by_name["inline-missing"]["state"], "missing")
        self.assertEqual(by_name["compound-missing"]["state"], "missing")
        self.assertEqual(by_name["compound-relative"]["state"], "relative")
        self.assertEqual(len(found2["problems"]), 4)


class AgyRowTests(Case):
    """service/doctor.py agy_baseline_row: only with the agy Harness on and its program on the service's PATH."""

    def manifest(self, names=None, agy_args=None, path=""):
        config = {"enabled_harnesses": names} if names else {}
        if agy_args is not None:
            config["harnesses"] = {"agy": {"args": agy_args}}
        file = self.root / "harnesses.json"
        file.write_text(json.dumps(config))
        return {"command": ["/absolute/python", "bridge", "--harness-config", str(file)], "state_dir": str(self.root / "state"),
                "environment": {"HOME": str(self.home), "PATH": path}}

    def test_off_or_not_installed_is_the_report_as_before(self):
        bin_dir = Path(self.enterContext(exec_tempdir()))
        program = bin_dir / "agy"
        program.write_text("#!/bin/sh\n")
        program.chmod(program.stat().st_mode | stat.S_IXUSR)
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(["claude", "codex"], path=str(bin_dir))))
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(["agy"], path=str(self.root / "nowhere"))))
        found = doctor.agy_baseline_row(self.manifest(["agy"], path=str(bin_dir)))
        self.assertEqual(found["config"], str(self.config))  # The manifest's HOME.
        self.assertEqual(len(found["problems"]), 2)
        # --agy-cmd naming an absolute program: that file, whatever the PATH.
        self.assertIsNotNone(doctor.agy_baseline_row(self.manifest(None, ["--agy-cmd", f"{program} --x"], path="")))
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(None, ["--agy-cmd", f"{self.root}/no-agy"], path=str(bin_dir))))
        self.assertIsNone(doctor.agy_baseline_row(self.manifest(None, ["--agy-cmd", "agy 'unclosed"], path=str(bin_dir))))

    def test_the_terminal_says_it(self):
        found = agy_baseline(self.home)
        words = doctor_words.agy_baseline_rows(found)
        self.assertEqual(words[0][0], doctor_words.NOTE)
        self.assertIn("Antigravity 的中途汇报配置有缺口", words[0][1])
        self.assertIn("docs/harnesses.md", words[0][2])
        self.rule()
        script = self.script()
        self.hooks({"silent-nudge": hook(f"python3 -I {script}")})
        self.assertEqual(doctor_words.agy_baseline_rows(agy_baseline(self.home)),
                         [(doctor_words.OK, "Antigravity 有中途汇报规则和轻推钩子（silent-nudge）", "")])
        self.assertEqual(doctor_words.agy_baseline_rows({}), [])


def report(others=1, instances_found=None, **service):
    """A report as service/doctor.py diagnose makes it: service k1 running and ready, ``others`` more in the root."""
    row = {"id": "k1", "desired_state": "running", "status": "ready", "alive": True, "generation": 7, "switches": [],
           "bridge": {"status": "ready", "remote_connection": {"status": "connected"}},
           "events": {"status": "ready", "owned_required_consumers": True, "dropped": 0}, **service}
    found = {"schema_version": 1, "status": "ready", "runtime_status": "ready", "manager": {"lag": 0.4},
             "boot": {"status": "ready", "mode": "systemd-user"},
             "services": [row] + [{"id": f"k{n + 2}", "desired_state": "running", "status": "ready"} for n in range(others)],
             "model_access": "not_probed", "harness_probe": {"claude": {"ok": True, "reason": "ok", "checked_at": NOW}},
             "events_checked": True}
    if instances_found:
        found["instances"] = instances_found
    return found


class UpgradeTests(Case):
    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        self.folder = self.state / upgrader.FOLDER

    def write(self, name, data):
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / name).write_text(json.dumps(data))

    def test_no_record_is_the_report_as_before(self):
        self.assertIsNone(upgrade_row(self.state, "aaaaaaaa-bbbbbbbb", {"COVEY_AUTO_UPGRADE": "05:00"}))
        self.write(upgrader.RUN, {"state": "running"})  # The page's last upgrade alone says nothing of being behind.
        self.assertIsNone(upgrade_row(self.state, "", {}))

    def test_the_last_check_and_whether_it_is_older_than_the_release(self):
        self.write(upgrader.STATUS, {"live": "aaaaaaaa-bbbbbbbb", "latest": "cccccccc-dddddddd", "bridge": True, "count": 3,
                                     "blocked": "检出有没提交的改动", "error": "", "checked_at": NOW - 600, "changes": [{"x": 1}]})
        found = upgrade_row(self.state, "aaaaaaaa-bbbbbbbb", {})
        self.assertEqual(found["check"], {"live": "aaaaaaaa-bbbbbbbb", "latest": "cccccccc-dddddddd", "bridge": True, "count": 3,
                                          "blocked": "检出有没提交的改动", "error": "", "checked_at": NOW - 600, "stale": False})
        self.assertNotIn("auto", found)
        self.assertTrue(upgrade_row(self.state, "eeeeeeee-ffffffff", {})["check"]["stale"])  # Deployed since the check.
        self.assertFalse(upgrade_row(self.state, "", {})["check"]["stale"])  # Run from a checkout: not known.
        self.write(upgrader.STATUS, {"live": "a" * 8, "count": True, "checked_at": "x"})
        found = upgrade_row(self.state, "a" * 40, {})["check"]
        self.assertEqual((found["stale"], found["count"], found["checked_at"]), (False, 0, None))  # A full commit, said by 8.

    def test_the_daily_automatic_upgrade(self):
        from covey.core import butler_settings
        self.write(upgrader.AUTO, {"day": "2026-12-02", "state": "gave_up", "tries": 4, "why": "2 个任务在跑",
                                   "ended_at": NOW - 60, "next_at": NOW - 900, "told": "sent"})
        butler_settings.update(self.state, auto_upgrade="5:00")
        found = upgrade_row(self.state, "", {})
        self.assertEqual(found["auto"], {"at": "05:00", "day": "2026-12-02", "state": "gave_up", "why": "2 个任务在跑",
                                         "tries": 4, "at_time": NOW - 60})
        self.assertNotIn("check", found)
        butler_settings.update(self.state, auto_upgrade="off")
        self.assertEqual(upgrade_row(self.state, "", {})["auto"]["at"], "")
        (self.folder / upgrader.AUTO).unlink()
        self.write(upgrader.STATUS, {"live": "x", "latest": "x"})
        butler_settings.update(self.state, auto_upgrade="05:30")
        self.assertEqual(upgrade_row(self.state, "", {})["auto"], {"at": "05:30"})
        butler_settings.update(self.state, auto_upgrade="")
        self.assertNotIn("auto", upgrade_row(self.state, "", {}))

    def test_the_release_a_command_runs(self):
        data = self.root / "data"
        entry = data / "releases" / "aaaaaaaa-bbbbbbbb" / "bin" / "covey_bridge.py"
        self.assertEqual(release_of(["/usr/bin/python3", "-B", str(entry), "--harness"], data), "aaaaaaaa-bbbbbbbb")
        self.assertEqual(release_of(["/usr/bin/python3", "-B", "/absolute/covey/bin/covey_bridge.py"], data), "")
        self.assertEqual(release_of(["/usr/bin/python3"], data), "")
        self.assertEqual(release_of(None, data), "")

    def test_the_terminal_says_each_case(self):
        def said(check=None, auto=None, release="r2"):
            return doctor_words.upgrade_rows({"release": release, **({"check": check} if check else {}),
                                              **({"auto": auto} if auto else {})})
        base = {"live": "r1", "latest": "r2", "bridge": True, "count": 3, "blocked": "", "error": "", "checked_at": None}
        self.assertEqual(said(dict(base, stale=True))[0][0], doctor_words.INFO)
        self.assertIn("现网还是 r1，现在跑的是 r2", said(dict(base, stale=True))[0][1])
        row = said(dict(base, stale=False), release="r1")[0]
        self.assertEqual(row[:2], (doctor_words.NOTE, "版本落后 3 个提交：现网 r1，最新 r2"))
        self.assertIn("设置 → 更新", row[2])
        row = said(dict(base, stale=False, blocked="检出有没提交的改动"), release="r1")[0]
        self.assertIn("；现在不能升：检出有没提交的改动", row[1])
        self.assertEqual(row[2], "先处理上面说的，再升级")
        self.assertEqual(said(dict(base, stale=False, latest="", error="超时"), release="r1")[0][:2],
                         (doctor_words.NOTE, "上次检查新版本没查成：超时"))
        self.assertEqual(said(dict(base, stale=False, bridge=False, live="r1"), release="r1")[0][:2],
                         (doctor_words.OK, "已是最新版本（r1）"))
        self.assertEqual(said(auto={"at": "05:00"}), [(doctor_words.INFO, "定时自动升级（每天 05:00）：还没到点跑过", "")])
        row = said(auto={"at": "05:00", "state": "failed", "why": "预检没过", "log": "/absolute/log"})[0]
        self.assertEqual(row, (doctor_words.NOTE, "定时自动升级（每天 05:00）：没升成：预检没过", "看日志：/absolute/log"))
        row = said(auto={"at": "05:00", "state": "gave_up", "why": "忙", "at_time": time.time()})[0]
        self.assertTrue(row[1].startswith("定时自动升级（每天 05:00）：推迟几次后放弃了：忙（"))
        self.assertIn("第二天到点会再试", row[2])
        self.assertEqual(said(auto={"state": "done", "from": "r1", "to": "r2"})[0][:2],
                         (doctor_words.OK, "定时自动升级没开，上次：升好了：r1 → r2"))
        self.assertEqual(said(auto={"at": "05:00", "state": "new"})[0][1], "定时自动升级（每天 05:00）：状态不明")
        self.assertEqual(doctor_words.upgrade_rows({}), [])

class InstancesTests(Case):
    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        self.data.mkdir()

    def bot(self, name, running=True, home=None, app="", auto="", used_days=None, own=False):
        from covey.core import butler_settings
        state = self.data / name
        state.mkdir(exist_ok=True)
        if own:
            (state / upgrader.NAME).write_text("{}")
        if used_days is not None:
            (state / "jobs").mkdir(exist_ok=True)
            when = NOW - used_days * 86400
            os.utime(state / "jobs", (when, when))
        if auto:
            butler_settings.update(state, auto_upgrade=auto)
        command = ["/usr/bin/python3", "-B", "/absolute/bin/covey_bridge.py", "--state-dir", str(state)]
        return {"id": service_key(state), "state": str(state), "home": str(home or self.data), "running": running,
                "command": command + (["--app-id", app] if app else []),
                "environment": {}}

    def shared(self, run):
        (self.data / upgrader.NAME).write_text(json.dumps({"by": "x", "status": ["/x", "status"], "run": run}))

    def kinds(self, bots):
        found = instances(bots, NOW)
        return [(one["kind"], one["what"]) for one in (found or {}).get("findings", [])]

    def test_one_bot_or_bots_each_with_their_own_say_nothing(self):
        self.shared(["/x", "upgrade"])
        self.assertIsNone(instances([self.bot("a", used_days=100)], NOW))  # Alone: the shared file is its own; idle is its own business.
        self.assertIsNone(instances([self.bot("a", own=True, used_days=1), self.bot("b", own=True)], NOW))
        self.assertIsNone(instances([], NOW))

    def test_a_bot_without_its_own_upgrader_and_which_bot_the_shared_one_upgrades(self):
        self.shared(["/x/install.py", "upgrade", "--app-id", "cli_b"])
        bots = [self.bot("a", app="cli_a"), self.bot("b", app="cli_b", own=True), self.bot("c", running=False, app="cli_c")]
        found = instances(bots, NOW)
        self.assertEqual(found["count"], 3)
        [one] = found["findings"]  # The stopped bot c neither upgrades nor is said.
        self.assertEqual((one["kind"], one["other"], one["app"], one["states"]), ("shared_upgrader", "b", "cli_a", [bots[0]["state"]]))
        self.assertEqual(one["what"], "机器人 a 没有自己的 upgrade.json，网页上的升级和定时自动升级照数据根那份做，那份升的是机器人 b"
                                      "（这个数据根有 3 个机器人）")
        self.shared(["/x/upgrade.sh", "--state-dir", str(self.data / "a")])  # Its own, by its state directory.
        self.assertNotIn("那份升的是", self.kinds(bots)[0][1])
        self.shared(["/x/upgrade.sh", "--state-dir", str(self.data / "b")])
        self.assertIn("那份升的是机器人 b", self.kinds(bots)[0][1])
        self.shared(["/x/install.py", "--app-id", "cli_zzz"])  # A bot not of this root: named by its app.
        self.assertIn("那份升的是机器人 cli_zzz", self.kinds(bots)[0][1])
        (self.data / upgrader.NAME).unlink()
        self.assertIsNone(instances(bots, NOW))  # No upgrader at all: nothing upgrades by another's.

    def test_bots_of_other_data_homes_do_not_crowd_each_other(self):
        other = self.root / "elsewhere"
        other.mkdir()
        self.shared(["/x", "upgrade"])
        self.assertIsNone(instances([self.bot("a", auto="05:00"), self.bot("b", home=other, auto="05:00")], NOW))

    def test_several_with_the_daily_upgrade_and_whether_they_share_the_upgrader(self):
        self.shared(["/x", "upgrade"])
        bots = [self.bot("a", auto="05:00"), self.bot("b", auto="5:30"), self.bot("c", running=False, auto="05:00")]
        found = {one["kind"]: one for one in instances(bots, NOW)["findings"]}
        self.assertEqual(found["auto_upgrade"]["what"],
                         "同一数据根有 2 个机器人开了定时自动升级：a 每天 05:00、b 每天 05:30，用的是同一份 upgrade.json，会各自去升同一套")
        self.assertTrue(found["auto_upgrade"]["same"])
        bots = [self.bot("a", auto="05:00", own=True), self.bot("b", auto="06:00", own=True)]
        [one] = instances(bots, NOW)["findings"]
        self.assertEqual((one["kind"], one["same"]), ("auto_upgrade", False))
        self.assertNotIn("同一份", one["what"])
        self.assertIsNone(instances([self.bot("a", auto="05:00", own=True), self.bot("b", auto="off", own=True)], NOW))

    def test_a_bot_unused_for_long_beside_another(self):
        bots = [self.bot("a", own=True, used_days=1), self.bot("b", own=True, used_days=30, auto="05:00"),
                self.bot("c", own=True, used_days=60, running=False), self.bot("d", own=True)]
        found = instances(bots, NOW)["findings"]
        idle = [one for one in found if one["kind"] == "idle"]
        self.assertEqual([(one["states"], one["days"], one["auto"]) for one in idle], [([bots[1]["state"]], 30, True)])
        self.assertEqual(idle[0]["what"], "机器人 b 已 30 天没有新任务，还在运行，还开着定时自动升级")
        from covey.core import butler_settings
        butler_settings.update(Path(bots[1]["state"]), auto_upgrade="")
        self.assertEqual(self.kinds(bots), [("idle", "机器人 b 已 30 天没有新任务，还在运行")])

    def test_manifests_that_share_a_state_directory(self):
        a = self.bot("a", own=True)
        (self.data / "a-link").symlink_to(self.data / "a")
        twin = {**a, "id": "other-id", "state": str(self.data / "a-link")}
        [one] = instances([a, twin], NOW)["findings"]
        self.assertEqual((one["kind"], one["ids"], one["states"]), ("shared_state", [a["id"], "other-id"], [a["state"], twin["state"]]))
        self.assertEqual(one["what"], "2 份服务清单用同一个状态目录 a：几个进程会同时写同一份记录")

    def test_the_terminal_says_each_with_what_to_do(self):
        findings = [{"kind": "shared_upgrader", "what": "机器人 a 没有自己的 upgrade.json", "states": ["/absolute/data/a"], "app": "cli_a"},
                    {"kind": "auto_upgrade", "what": "两个都开了", "states": ["/absolute/data/a", "/absolute/data/b"]},
                    {"kind": "idle", "what": "机器人 b 很久没用", "states": ["/absolute/data/b"]},
                    {"kind": "shared_state", "what": "共用状态目录", "states": ["/absolute/data/c", "/absolute/data/c2"]}]
        rows = doctor_words.instance_rows({"count": 3, "findings": findings}, " --root /absolute/root")
        self.assertEqual([row[0] for row in rows], [doctor_words.NOTE] * 4)
        self.assertIn("scripts/upgrade.sh --state-dir /absolute/data/a", rows[0][2])
        self.assertIn("./install upgrade --app-id cli_a", rows[0][2])
        self.assertIn("网页「设置 → 更新」把定时自动升级关掉", rows[1][2])
        self.assertIn("covey_service.py --root /absolute/root stop --state-dir /absolute/data/b", rows[2][2])
        self.assertIn("services/", rows[3][2])
        self.assertIn("<它的应用>", doctor_words.instance_rows({"findings": [{"kind": "shared_upgrader", "what": "x"}]})[0][2])
        text = "\n".join(doctor_words.lines(report(instances_found={"count": 3, "findings": findings}), root="/absolute/root"))
        self.assertIn("! 机器人 a 没有自己的 upgrade.json", text)
        self.assertIn("结论：都正常，有 4 条提示", text)
        self.assertLess(text.index("机器人 b 很久没用"), text.index("开机会自动拉起"))


class DiagnoseTests(Case):
    """service/doctor.py diagnose: the rows are added and never change a status."""

    def test_a_plain_root_is_the_report_as_before_and_the_rows_never_degrade(self):
        from covey.service.manager import process_identity, register, save
        root = self.root / "data" / "bridge-services"
        states = [self.root / "data" / name for name in ("a", "b")]
        identity = process_identity(os.getpid())
        config = self.root / "harnesses.json"
        config.write_text(json.dumps({"enabled_harnesses": ["claude"]}))
        from covey.core import butler_settings
        for st in states:
            st.mkdir(parents=True, exist_ok=True)
            butler_settings.update(st, auto_upgrade="05:00")
        env = {}
        manifest = register(root, states[0], [sys.executable, "-c", "pass", "--harness-config", str(config)], workdir=self.root,
                            profile="a", environment=env)
        save(root / "status" / (service_key(states[0]) + ".json"), {"process": identity, "generation": manifest["generation"]})

        def diagnose():
            with mock.patch.object(doctor, "manager_health", return_value={"process": identity, "lag": 0}), \
                    mock.patch.object(doctor, "query", return_value={"process": identity, "status": "ready"}):
                return doctor.diagnose(root, check_events=False)
        found = diagnose()
        self.assertNotIn("instances", found)
        [row] = found["services"]
        self.assertNotIn("upgrade", row)
        self.assertNotIn("agy_baseline", row)  # The agy Harness is not on.
        self.assertEqual(row["status"], "ready")
        folder = states[0] / upgrader.FOLDER
        folder.mkdir(parents=True)
        (folder / upgrader.STATUS).write_text(json.dumps({"live": "old", "latest": "new", "bridge": True, "count": 2}))
        (root.parent / upgrader.NAME).write_text(json.dumps({"by": "x", "status": ["/x"], "run": ["/x"]}))
        register(root, states[1], [sys.executable, "-c", "pass", "--harness-config", str(config)], workdir=self.root,
                 profile="b", environment=env)
        found = diagnose()
        first = next(one for one in found["services"] if one["id"] == service_key(states[0]))
        self.assertEqual(first["upgrade"]["check"]["count"], 2)
        self.assertEqual(first["upgrade"]["auto"], {"at": "05:00"})
        self.assertEqual(first["status"], "ready")
        kinds = sorted(one["kind"] for one in found["instances"]["findings"])
        self.assertEqual(kinds, ["auto_upgrade", "shared_upgrader", "shared_upgrader"])  # The data home is the root's folder.
        self.assertEqual(found["runtime_status"], "degraded")  # b has no process: that, and only that, degrades it.
        b = next(one for one in found["services"] if one["id"] == service_key(states[1]))
        self.assertEqual(b["status"], "degraded")
        with mock.patch.object(doctor_baseline, "instances", side_effect=OSError("disk")):
            self.assertNotIn("instances", diagnose())  # A check that cannot be made is left out.

    def test_the_data_home_of_a_manifest(self):
        self.assertEqual(doctor.data_home_of({"environment": {"LARK_BRIDGE_DATA_HOME": "/absolute/d"}}, Path("/x/bridge-services")),
                         Path("/absolute/d"))
        self.assertEqual(doctor.data_home_of({}, Path("/absolute/d/bridge-services")), Path("/absolute/d"))
        with mock.patch("covey.core.paths.data_home", return_value=Path("/absolute/own")):
            self.assertEqual(doctor.data_home_of({}, Path("/absolute/root")), Path("/absolute/own"))


class SelfUpgradeLogTests(unittest.TestCase):
    def test_two_upgrades_of_one_data_home_in_one_second_write_two_logs(self):
        from covey.app.panels import self_upgrade
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())) / "deploy-runs"
        first = self_upgrade.fresh(parent, "20261202-050000-auto")
        second = self_upgrade.fresh(parent, "20261202-050000-auto")
        third = self_upgrade.fresh(parent, "20261202-050000-auto")
        self.assertEqual([first.name, second.name, third.name],
                         ["20261202-050000-auto", "20261202-050000-auto-2", "20261202-050000-auto-3"])
        self.assertTrue(all(path.is_dir() for path in (first, second, third)))

    def test_the_upgrader_a_bot_goes_by(self):
        home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        state = home / "state"
        state.mkdir()
        self.assertIsNone(upgrader.used(home, state))
        (home / upgrader.NAME).write_text("{}")
        self.assertEqual(upgrader.used(home, state), home / upgrader.NAME)
        (state / upgrader.NAME).write_text("{}")
        self.assertEqual(upgrader.used(home, state), state / upgrader.NAME)
        self.assertEqual(upgrader.used(home), home / upgrader.NAME)


if __name__ == "__main__":
    unittest.main()
