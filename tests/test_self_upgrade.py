"""网页上点一下就升级 (app/panels/self_upgrade.py, data contract v39; T778): the upgrader the installer sets up (``<data home>/upgrade.json``),
its check kept and turned into the ``upgrade`` item the page draws, the upgrade started in a session of its own whose end is written
for the next Bridge, the ``upgrade`` operation, and nothing at all without an upgrader (no thread, no ``upgrade`` in ``ops``)."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock

from test_web_sync import WebCase
from covey.app.panels import self_upgrade
from covey.app.panels.self_upgrade import SelfUpgrade
from covey.app.web import web_ops
from covey.app.web.web_ops import Ops
from covey.app.web.web_settings import page_ops

STATUS = {"live": "aaaaaaaa-bbbbbbbb", "latest": "aaaaaaaa-cccccccc", "bridge": True,
          "web": {"kind": "app", "current": False, "manual": False}, "count": 2,
          "changes": [{"repo": "covey-internal", "sha": "cccccccc", "subject": "新功能 (T1)", "at": 1795600000},
                      {"repo": "covey", "sha": "dddddddd", "subject": "修了一处 (T2)", "at": 1795590000}],
          "blocked": "", "extra": "a newer installer's field"}


def upgrader_file(home, status_argv=None, run_argv=None):
    data = {"by": "covey-internal", "status": status_argv or ["/usr/bin/python3", "/absolute/ext/dev/install.py", "status", "--json"],
            "run": run_argv or ["/usr/bin/python3", "/absolute/ext/dev/install.py", "upgrade"]}
    (Path(home) / self_upgrade.CONFIG).write_text(json.dumps(data))


def answered(status, code=0):
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, code, "[准备] …\n" + json.dumps(status, ensure_ascii=False) + "\n", "")
    return run


class Case(TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.home, self.state = root / "data", root / "data" / "state"
        self.state.mkdir(parents=True)
        self.now = 1795600000.0
        self.logs = []

    def up(self, **kw):
        return SelfUpgrade(self.state, self.logs.append, home=self.home, clock=lambda: self.now, **kw)


class ConfigTests(Case):
    def test_only_two_absolute_commands_count(self):
        self.assertIsNone(self_upgrade.config(self.home))
        (self.home / self_upgrade.CONFIG).write_text('{"status": ["install.py", "status"], "run": ["/x/install.py"]}')
        self.assertIsNone(self_upgrade.config(self.home))  # A relative command is not run.
        (self.home / self_upgrade.CONFIG).write_text('["not", "an", "object"]')
        self.assertIsNone(self_upgrade.config(self.home))
        upgrader_file(self.home)
        found = self_upgrade.config(self.home)
        self.assertEqual((found["by"], found["run"][-1]), ("covey-internal", "upgrade"))

    def test_each_bot_of_a_data_home_checks_and_upgrades_itself(self):
        """T1091: one data home, two bots. Each reads the upgrade.json of its own state directory, the data home's only while it
        has none (a deployment from before); its own one that cannot be read is no upgrader, never the data home's instead
        (that may be the other bot's). The page's ``ops``, the checks and the upgrade all follow it."""
        ext = ["/usr/bin/python3", "/absolute/ext/dev/install.py"]
        upgrader_file(self.home, [*ext, "status", "--json", "--app-id", "cli_other"], [*ext, "upgrade", "--app-id", "cli_other"])
        self.assertEqual(self_upgrade.config(self.home, self.state)["run"][-1], "cli_other")  # Before: the data home's.
        upgrader_file(self.state, [*ext, "status", "--json", "--app-id", "cli_mine"], [*ext, "upgrade", "--app-id", "cli_mine"])
        self.assertEqual(self_upgrade.config(self.home, self.state)["run"][-1], "cli_mine")
        self.assertEqual(self_upgrade.config(self.home)["run"][-1], "cli_other")  # No state directory given: the data home's.
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.home)}):
            self.assertIn("upgrade", page_ops(self.state))
        seen, started = [], []

        def run(argv, **kwargs):
            seen.append(argv)
            return answered(STATUS)(argv)
        spawn = lambda argv, **kw: started.append(argv) or SimpleNamespace(pid=os.getpid(), wait=lambda: 0)  # noqa: E731
        self.up(run=run, popen=spawn).start("op-1")
        self.assertEqual((seen[0][-1], started[0][-2:]), ("cli_mine", ["--app-id", "cli_mine"]))
        (self.state / self_upgrade.CONFIG).write_text("{not json")
        self.assertIsNone(self_upgrade.config(self.home, self.state))
        self.assertFalse(self.up().on())
        with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.home)}):
            self.assertNotIn("upgrade", page_ops(self.state))


class PipelineTests(Case):
    """交付进度 (core/delivery_pipeline.py, data contract v92) rides on the item as its optional ``pipeline``."""

    def test_the_item_carries_the_delivery_pipeline_and_leaves_out_one_too_big(self):
        found = {"v": 1, "role": "member", "stages": [{"key": "ready", "state": "done"}], "align": None}
        with mock.patch.object(self_upgrade.delivery_pipeline, "view", return_value=found):
            self.assertEqual(self.up().view()["pipeline"], found)
        with mock.patch.object(self_upgrade.delivery_pipeline, "view", return_value=None):
            self.assertNotIn("pipeline", self.up().view())
        self.assertIn("交付进度 over", self.logs[-1])

    def test_a_progress_file_moving_moves_the_stamps_and_a_quiet_minute_too(self):
        up = self.up()
        up.view()  # Reads the files once: their paths are what the stamps look at.
        self.assertIn(self.home / "upgrade-stage.json", up.pipeline_watched)
        first = up.stamps()
        self.assertEqual(up.stamps(), first)
        (self.home / "upgrade-stage.json").write_text(json.dumps({"state": "running", "pid": os.getpid(), "step": "web"}))
        self.assertEqual(up.stamps(), first)  # Looked at no more than every PIPELINE_LOOK_SECONDS.
        self.now += self_upgrade.PIPELINE_LOOK_SECONDS
        moved = up.stamps()
        self.assertNotEqual(moved, first)
        self.now += self_upgrade.PIPELINE_REDO_SECONDS  # Nothing moved, but a process may be gone or a tab no longer seen.
        self.assertNotEqual(up.stamps(), moved)


class PlacesTests(TestCase):
    """core/upgrader.py: an installer writes a bot's own upgrader every time and the data home's only while the bot is alone in it."""

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.services = self.home / "bridge-services" / "services"
        self.services.mkdir(parents=True)
        self.main, self.fleet = self.home / "harness-cli_main", self.home / "harness-cli_fleet"

    def register(self, state):
        (self.services / f"{state.name}.json").write_text(json.dumps({"state_dir": str(state), "command": ["/x"]}))

    def test_a_second_bot_never_rewrites_the_data_home_s(self):
        from covey.core import upgrader
        root = self.home / "bridge-services"
        self.assertTrue(upgrader.only_one(root, self.main))  # Nothing registered yet.
        self.register(self.main)
        self.assertTrue(upgrader.only_one(root, self.main))
        main = {"by": "x", "status": ["/main", "status"], "run": ["/main", "run"]}
        self.assertEqual(upgrader.write(self.home, self.main, main, alone=upgrader.only_one(root, self.main)),
                         [self.main / "upgrade.json", self.home / "upgrade.json"])
        (self.services / "not-json.json").write_text("{")
        self.register(self.fleet)
        self.assertFalse(upgrader.only_one(root, self.fleet))
        self.assertFalse(upgrader.only_one(root, self.main))
        fleet = {"by": "x", "status": ["/fleet", "status"], "run": ["/fleet", "run"]}
        self.assertEqual(upgrader.write(self.home, self.fleet, fleet, alone=upgrader.only_one(root, self.fleet)),
                         [self.fleet / "upgrade.json"])
        self.assertEqual(json.loads((self.home / "upgrade.json").read_text()), main)
        self.assertEqual(self_upgrade.config(self.home, self.main)["run"], ["/main", "run"])
        self.assertEqual(self_upgrade.config(self.home, self.fleet)["run"], ["/fleet", "run"])
        self.assertEqual(upgrader.write(self.home, None, fleet, alone=False), [])  # No bot named, not alone: nothing.
        self.assertEqual(upgrader.write(self.home, self.main, fleet, alone=True, keep=lambda found: found["by"] == "x"), [])
        (self.main / "upgrade.json").unlink()  # The bot uses the data home's, another installer's: neither is written.
        self.assertEqual(upgrader.write(self.home, self.main, fleet, alone=True, keep=lambda found: found["by"] == "x"), [])
        self.assertFalse((self.main / "upgrade.json").exists())
        # With another bot there, the data home's is not this one's to keep: its own is written, the data home's left.
        self.assertEqual(upgrader.write(self.home, self.main, fleet, alone=False, keep=lambda found: found["by"] == "x"),
                         [self.main / "upgrade.json"])


class CheckTests(Case):
    def test_a_check_keeps_what_the_page_reads_and_says_an_update_is_there(self):
        upgrader_file(self.home)
        seen = {}

        def run(argv, **kwargs):
            seen.update(argv=argv, **kwargs)
            return answered(STATUS)(argv)
        status = self.up(run=run).check()
        self.assertEqual(seen["argv"][-2:], ["status", "--json"])
        self.assertEqual(seen["stdin"], subprocess.DEVNULL)
        self.assertNotIn("extra", status)
        self.assertEqual((status["latest"], status["count"], status["checked_at"], status["error"]), ("aaaaaaaa-cccccccc", 2, self.now, ""))
        view = self.up().view()
        self.assertTrue(view["available"])
        self.assertEqual([c["subject"] for c in view["changes"]], ["新功能 (T1)", "修了一处 (T2)"])
        self.assertIsNone(view["running"])
        self.assertIsNone(view["last"])

    def test_only_a_page_left_behind_is_an_update_too_and_a_manual_page_is_not(self):
        same = {**STATUS, "latest": STATUS["live"], "bridge": False, "count": 0, "changes": []}
        self.assertTrue(self_upgrade.available(self_upgrade.clean_status(same)))
        self.assertFalse(self_upgrade.available(self_upgrade.clean_status({**same, "web": {"kind": "app", "current": True}})))
        self.assertFalse(self_upgrade.available(self_upgrade.clean_status({**same, "web": {"kind": "app", "manual": True}})))
        self.assertFalse(self_upgrade.available(self_upgrade.clean_status({**same, "latest": ""})))

    def test_a_failed_check_says_why_and_keeps_the_last_answer(self):
        upgrader_file(self.home)
        self.up(run=answered(STATUS)).check()
        self.now += 60

        def broken(argv, **kwargs):
            return subprocess.CompletedProcess(argv, 1, "", "停在这里：git fetch 失败\n")
        status = self.up(run=broken).check()
        self.assertIn("git fetch 失败", status["error"])
        self.assertEqual((status["latest"], status["checked_at"]), ("aaaaaaaa-cccccccc", self.now))

        def slow(argv, **kwargs):
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        self.assertIn("没结束", self.up(run=slow).check()["error"])

    def test_due_after_the_start_then_every_few_hours_and_soon_after_an_upgrade(self):
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS))
        self.assertFalse(up.due())  # Just started.
        self.now += self_upgrade.FIRST_CHECK_SECONDS
        self.assertTrue(up.due())
        up.check()
        self.assertFalse(up.due())
        self.now += self_upgrade.CHECK_SECONDS
        self.assertTrue(up.due())
        up.check()
        self_upgrade.write(up.run_path, {"state": "running", "code": 0, "finished_at": self.now + 1})
        self.now += 1 + self_upgrade.AFTER_RUN_SECONDS
        self.assertTrue(up.due())  # What is new now, so the page stops offering what was just deployed.


class StartTests(Case):
    def test_nothing_starts_without_an_upgrader_when_blocked_or_up_to_date(self):
        with self.assertRaisesRegex(ValueError, "upgrade.json"):
            self.up().start("op-1")
        upgrader_file(self.home)
        with self.assertRaisesRegex(ValueError, "不能升级：检出有没提交的改动"):
            self.up(run=answered({**STATUS, "blocked": "检出有没提交的改动"})).start("op-1")
        latest = {**STATUS, "latest": STATUS["live"], "bridge": False, "web": {"kind": "app", "current": True}}
        with self.assertRaisesRegex(ValueError, "已经是最新"):
            self.up(run=answered(latest)).start("op-1")

    def test_the_upgrade_runs_in_a_session_of_its_own_and_once_at_a_time(self):
        upgrader_file(self.home)
        started = []

        def popen(argv, **kwargs):
            started.append((argv, kwargs))
            return SimpleNamespace(pid=os.getpid(), wait=lambda: 0)
        up = self.up(run=answered(STATUS), popen=popen)
        said = up.start("op-1")
        self.assertIn("aaaaaaaa-cccccccc", said)
        argv, kwargs = started[0]
        self.assertTrue(kwargs["start_new_session"])
        self.assertEqual(argv[-1], "upgrade")  # The upgrader's ``run``, behind the wrapper.
        record = self_upgrade.read(up.run_path)
        self.assertEqual((record["state"], record["op_id"], record["to"]), ("running", "op-1", "aaaaaaaa-cccccccc"))
        self.assertTrue(Path(record["log"]).parent.is_dir())
        self.assertIsNotNone(up.running())  # Its wrapper has not written its pid yet: under way for SPAWN_SECONDS.
        with self.assertRaisesRegex(ValueError, "已经在升级"):
            up.start("op-2")
        self.assertFalse(up.view()["available"])
        self.assertEqual(up.view()["running"]["op_id"], "op-1")
        self.now += self_upgrade.SPAWN_SECONDS
        self.assertIsNone(up.running())
        self.assertEqual(up.view()["last"]["state"], "failed")  # Gone without a word: the page says the result is not known.

    def test_two_starts_at_once_start_one_upgrade(self):
        """The page's click while the daily automatic upgrade checks: one upgrade, and run.json stays the first one's."""
        upgrader_file(self.home)
        checking, go, started = threading.Event(), threading.Event(), []

        def run(argv, **kwargs):
            checking.set()
            go.wait(10)
            return answered(STATUS)(argv)
        spawn = lambda argv, **kw: started.append(argv) or SimpleNamespace(pid=os.getpid(), wait=lambda: 0)  # noqa: E731
        up = self.up(run=run, popen=spawn)
        first = threading.Thread(target=up.start, args=("op-auto", None, "auto"))
        first.start()
        self.assertTrue(checking.wait(10))
        try:
            with self.assertRaisesRegex(ValueError, "已经在升级"):
                up.start("op-page")
        finally:
            go.set()
            first.join(10)
        self.assertEqual(len(started), 1)
        self.assertEqual(self_upgrade.read(up.run_path)["op_id"], "op-auto")
        self.assertIsNotNone(up.running())

    def test_the_wrapper_writes_the_end_the_next_bridge_reads(self):
        script = Path(self.home) / "fake_upgrade.py"
        script.write_text("print('Bridge 升级完成。回滚：…')\n"
                          "print('[网页] 没更新上（Bridge 已经是新版，不用回滚）：平台发布在等审批')\n"
                          "raise SystemExit(4)\n")
        upgrader_file(self.home, run_argv=[sys.executable, "-B", str(script)])
        up = SelfUpgrade(self.state, self.logs.append, home=self.home, run=answered(STATUS))
        up.start("op-1")
        deadline = time.time() + 30
        while "code" not in self_upgrade.read(up.run_path) and time.time() < deadline:
            time.sleep(0.05)
        record = self_upgrade.read(up.run_path)
        self.assertEqual(record["code"], 4)
        self.assertEqual(record["state"], "partial")
        self.assertTrue(record["pid"])
        self.assertIn("Bridge 升级完成", Path(record["log"]).read_text())
        last = up.view()["last"]
        self.assertEqual(last["state"], "partial")
        self.assertIn("平台发布在等审批", last["message"])
        self.assertEqual(last["tail"][-1], "[网页] 没更新上（Bridge 已经是新版，不用回滚）：平台发布在等审批")

    def test_the_wrapper_and_spawn_error_write_terminal_state_in_run_json(self):
        cases = (
            ("done", "print('Bridge 升级完成')\nprint('[网页] 更新好了')\nraise SystemExit(0)\n", 0, "done"),
            ("partial-code0", "print('[网页] 没更新上：待审批')\nraise SystemExit(0)\n", 0, "partial"),
            ("failed", "print('停在这里：失败')\nraise SystemExit(1)\n", 1, "failed"),
        )
        for name, body, want_code, want_state in cases:
            with self.subTest(name=name):
                script = Path(self.home) / f"fake_{name}.py"
                script.write_text(body, encoding="utf-8")
                upgrader_file(self.home, run_argv=[sys.executable, "-B", str(script)])
                up = SelfUpgrade(self.state, self.logs.append, home=self.home, run=answered(STATUS))
                up.start(f"op-{name}")
                deadline = time.time() + 30
                while "code" not in self_upgrade.read(up.run_path) and time.time() < deadline:
                    time.sleep(0.05)
                record = self_upgrade.read(up.run_path)
                self.assertEqual((record["code"], record["state"]), (want_code, want_state))
                self.assertIsNone(up.running())

        # Spawn OSError also leaves terminal state="failed", never "running".
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS), popen=mock.Mock(side_effect=OSError("no exec")))
        with self.assertRaisesRegex(ValueError, "升级没能开始"):
            up.start("op-spawn-err")
        record = self_upgrade.read(up.run_path)
        self.assertEqual((record["code"], record["state"]), (127, "failed"))

    def test_the_page_gets_no_local_path(self):
        """T996: an installer's words name its checkout's path; the page (maybe hosted on another machine) gets the last part of a path,
        a log under the data home relative to it."""
        tree = "/absolute/data/worktrees/T1-abcd/covey-internal"
        self.assertEqual(self_upgrade.no_paths(f"{tree} 不在有上游的分支上：在终端里运行 ./install channel master"),
                         "covey-internal 不在有上游的分支上：在终端里运行 ./install channel master")
        self.assertEqual(self_upgrade.no_paths("日志 /absolute/data/deploy-runs/20261129-120907，还有 ./install"),
                         "日志 20261129-120907，还有 ./install")
        upgrader_file(self.home)
        up = self.up(run=answered({**STATUS, "blocked": f"{tree} 不在有上游的分支上"}))
        up.check()
        log = self.home / "deploy-runs" / "20261129-120907-page" / "upgrade.log"
        self_upgrade.write(up.run_path, {"state": "failed", "code": 1, "finished_at": self.now, "log": str(log),
                                         "tail": [f"停在这里：{tree} 拉不了新提交", f"    日志 {log.parent}"]})
        shown = json.dumps(up.view(), ensure_ascii=False)
        self.assertNotIn("/absolute", shown)
        view = up.view()
        self.assertEqual(view["blocked"], "covey-internal 不在有上游的分支上")
        self.assertEqual(view["last"]["log"], "deploy-runs/20261129-120907-page/upgrade.log")
        self.assertEqual(view["last"]["message"], "停在这里：covey-internal 拉不了新提交")
        self.assertEqual(self_upgrade.log_name("/elsewhere/run-1/upgrade.log", self.home), "run-1")

    def test_what_each_end_says(self):
        self.assertEqual(self_upgrade.outcome({"code": 0, "tail": ["[网页] 更新好了（日志 x）：网页刷新一下就是新版"]})[0], "done")
        self.assertEqual(self_upgrade.outcome({"code": 3, "tail": []})[0], "failed")
        state, message = self_upgrade.outcome({"code": 1, "tail": ["[预检] …", "预检没过，什么都没换。", "…"]})
        self.assertEqual(state, "failed")
        self.assertIn("预检没过", message)
        self.assertIn("退出码 2", self_upgrade.outcome({"code": 2, "tail": []})[1])
        line = "[网页] 没更新上（Bridge 已经是新版，不用回滚）：平台发布在等审批"
        self.assertEqual(self_upgrade.outcome({"code": 4, "tail": ["Bridge 升级完成。", line]}), ("partial", "平台发布在等审批"))
        self.assertEqual(self_upgrade.outcome({"code": 0, "by": "cli", "scope": "bridge", "tail": []}),
                         ("done", "服务已通过命令行更新"))
        self.assertEqual(self_upgrade.outcome({"code": 0, "by": "cli", "scope": "all", "tail": ["[网页] 更新好了"]}),
                         ("done", "服务与网页已通过命令行更新，刷新页面即可生效"))

    def test_full_counts_and_structured_blockers_scrub_terminal_hints(self):
        # 1. Explicit full counts (including 0) and structured blockers are preserved.
        raw = {
            **STATUS,
            "count": 39,
            "core_count": 25,
            "ext_count": 14,
            "web_count": 0,
            "blocked": "当前版本分叉（见核心 docs/deploy.md「升级与回滚」）",
            "blockers": [{"code": "rollback", "title": "当前版本存在分叉", "detail": "/abs/a/b 分叉",
                          "action": "先处理本地改动（见 docs/deploy.md）"}],
        }
        cleaned = self_upgrade.clean_status(raw)
        self.assertEqual((cleaned["count"], cleaned["core_count"], cleaned["ext_count"], cleaned["web_count"]),
                         (39, 25, 14, 0))
        self.assertNotIn("docs/deploy.md", cleaned["blocked"])
        self.assertEqual(len(cleaned["blockers"]), 1)
        self.assertNotIn("/abs/", cleaned["blockers"][0]["detail"])
        self.assertNotIn("docs/deploy.md", cleaned["blockers"][0]["action"])

        # 2. Untruncated >20 changes without explicit counts computes core/ext counts only (never guesses web_count from titles).
        many = [{"repo": "covey" if i < 20 else "covey-internal", "sha": f"{i:08x}",
                 "subject": "网页优化 build UI" if i < 3 else f"fix {i}", "at": 1795600000 - i} for i in range(25)]
        computed = self_upgrade.clean_status({**STATUS, "count": 25, "changes": many})
        self.assertEqual(len(computed["changes"]), self_upgrade.CHANGES)
        self.assertEqual((computed["core_count"], computed["ext_count"]), (20, 5))
        self.assertNotIn("web_count", computed)

        # Bare docs/... paths inside genuine git errors are preserved while parenthetical doc hints are removed.
        self.assertEqual(
            self_upgrade.clean_web_text("冲突文件 docs/deploy.md 未提交（各项含义见核心 docs/deploy.md「升级与回滚」）"),
            "冲突文件 docs/deploy.md 未提交",
        )

        # 3. Already truncated legacy status (< count) without counts does not fabricate misleading subcounts.
        legacy = self_upgrade.clean_status({**STATUS, "count": 39, "changes": many[:20]})
        self.assertNotIn("core_count", legacy)
        self.assertNotIn("ext_count", legacy)

        # 4. Legacy pre-check failure tail with "按上面" and docs/deploy.md is cleaned and decoded into last.blockers.
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS))
        up.check()
        self_upgrade.write(up.run_path, {
            "state": "failed", "code": 1, "finished_at": self.now,
            "tail": [
                'ok=False；error=pre-checks failed: [\'rollback\']；拦下：{"rollback": "17d5e0f1 is not ancestor"}',
                "预检没过，什么都没换。按上面“拦下”的项处理（各项含义见核心 docs/deploy.md「升级与回滚」）",
            ],
        })
        last = up.view()["last"]
        self.assertNotIn("按上面", last["message"])
        self.assertNotIn("docs/deploy.md", last["message"])
        self.assertIn("当前运行版本与目标版本存在分叉或回退", last["message"])
        self.assertEqual(last["blockers"][0]["code"], "rollback")
        self.assertEqual(last["blockers"][0]["detail"], "17d5e0f1 is not ancestor")

        # 5. Machine-readable [拦下JSON] line preserves exact code & semicolons inside detail, and is hidden from displayed tail.
        payload = json.dumps([
            {"code": "extension_checks", "title": "扩展自检未通过",
             "detail": "covey_mine：缺少模块 A；依赖 B 不可用", "action": "先停用异常扩展再重试"},
        ], ensure_ascii=False)
        self_upgrade.write(up.run_path, {
            "state": "failed", "code": 1, "finished_at": self.now,
            "tail": [
                "[拦下] 扩展自检未通过；covey_mine：缺少模块 A；依赖 B 不可用；建议：先停用异常扩展再重试",
                f"[拦下JSON] {payload}",
                "预检没过，什么都没换：扩展自检未通过",
            ],
        })
        last2 = up.view()["last"]
        self.assertEqual(last2["blockers"][0]["code"], "extension_checks")
        self.assertEqual(last2["blockers"][0]["detail"], "covey_mine：缺少模块 A；依赖 B 不可用")
        self.assertEqual(last2["blockers"][0]["action"], "先停用异常扩展再重试")
        self.assertFalse(any("[拦下JSON]" in line for line in last2["tail"]))

    def test_cli_upgrade_record_refreshes_last_and_skips_active_page_wrapper(self):
        from covey.core import upgrader

        # Without upgrade.json or run.json, CLI deploy does not create unused upgrade records.
        self.assertFalse(upgrader.record_cli_upgrade(self.state, self.home, "1" * 40, now=self.now))
        self.assertFalse((self.state / upgrader.FOLDER / upgrader.RUN).exists())

        upgrader_file(self.home)
        up = self.up(run=answered(STATUS))
        up.check()
        # Seed a stale partial failure from an earlier release.
        self_upgrade.write(up.run_path, {
            "state": "running", "by": "page", "from": "00000000-11111111", "to": "22222222-33333333",
            "code": 4, "finished_at": self.now - 3600, "tail": ["[网页] 没更新上（Bridge 已经是新版，不用回滚）：旧报错"],
        })
        self.now += 10
        self.assertTrue(upgrader.record_cli_upgrade(
            self.state, self.home, "ffffffff-11111111", previous="aaaaaaaa-bbbbbbbb", code=0,
            log=str(self.home / "deploy-runs" / "cli-1" / "bootstrap.log"),
            tail=["Bridge 升级完成（第 45 代）"], scope="bridge", now=self.now,
        ))
        last = up.view()["last"]
        self.assertEqual(last["state"], "done")
        self.assertEqual(last["message"], "服务已通过命令行更新")
        self.assertEqual(last["release"], "ffffffff-11111111")
        self.assertEqual(last["log"], "deploy-runs/cli-1/bootstrap.log")
        self.now += self_upgrade.AFTER_RUN_SECONDS
        self.assertTrue(up.due())  # Triggers a fresh status check after CLI upgrade.

        # Active page wrapper must never be clobbered by CLI recording.
        self_upgrade.write(up.run_path, {"state": "running", "op_id": "op-live", "pid": os.getpid(), "started_at": self.now})
        self.assertFalse(upgrader.record_cli_upgrade(self.state, self.home, "99999999-aaaaaaaa", now=self.now))
        self.assertEqual(self_upgrade.read(up.run_path)["op_id"], "op-live")

    def test_stale_partial_or_failed_run_is_cleared_after_live_release_moves_on(self):
        upgrader_file(self.home)
        up = self.up()
        # Partial failure: Bridge moved R1 -> R2, web failed on R2.
        self_upgrade.write(up.run_path, {
            "state": "running", "by": "page", "from": "11111111-aaaaaaaa", "to": "22222222-bbbbbbbb",
            "code": 4, "finished_at": self.now, "tail": ["[网页] 没更新上（Bridge 已经是新版，不用回滚）：旧报错"],
        })
        # Status checked BEFORE run finished -> keep showing partial warning.
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "11111111-aaaaaaaa", "web": {"kind": "app", "current": False, "manual": False},
            "checked_at": self.now - 10,
        })
        self.assertEqual(up.view()["last"]["state"], "partial")
        # Status checked AFTER run finished, still on R2 with web lagging -> keep showing partial warning.
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "22222222-bbbbbbbb", "web": {"kind": "app", "current": False, "manual": False},
            "checked_at": self.now + 60,
        })
        self.assertEqual(up.view()["last"]["state"], "partial")
        # Web later caught up on R2 -> stale partial warning cleared.
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "22222222-bbbbbbbb", "web": {"kind": "app", "current": True, "manual": False},
            "checked_at": self.now + 120,
        })
        self.assertIsNone(up.view()["last"])
        # Or live moved on to R3 via CLI -> stale R2 partial warning cleared even if web status differs.
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "33333333-cccccccc", "web": {"kind": "app", "current": False, "manual": False},
            "checked_at": self.now + 180,
        })
        self.assertIsNone(up.view()["last"])

        # Failed upgrade: stuck on R1 -> keep showing failed error while live stays R1, clear once live moves off R1.
        self_upgrade.write(up.run_path, {
            "state": "running", "by": "page", "from": "11111111-aaaaaaaa", "to": "22222222-bbbbbbbb",
            "code": 1, "finished_at": self.now, "tail": ["预检没过"],
        })
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "11111111-aaaaaaaa", "checked_at": self.now + 60,
        })
        self.assertEqual(up.view()["last"]["state"], "failed")
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "33333333-cccccccc", "checked_at": self.now + 120,
        })
        self.assertIsNone(up.view()["last"])

    def test_due_rechecks_promptly_when_running_release_differs_from_last_status(self):
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS))
        self_upgrade.write(up.status_path, {**STATUS, "live": "aaaaaaaa-bbbbbbbb", "checked_at": self.now - 600})
        with mock.patch.object(up, "resolve_running_release", return_value="ffffffff-22222222"):
            self.assertFalse(up.due())
            self.now += self_upgrade.AFTER_RUN_SECONDS
            self.assertTrue(up.due())
            # Once a check runs after startup (even if it fails and leaves live stale), fall back to CHECK_SECONDS.
            self_upgrade.write(up.status_path, {
                **STATUS, "live": "aaaaaaaa-bbbbbbbb", "checked_at": self.now, "error": "network down",
            })
            self.now += 60
            self.assertFalse(up.due())


class OpTests(Case):
    def ops(self, up):
        return SimpleNamespace(self_upgrade=up)

    def test_check_and_run_from_the_page(self):
        with self.assertRaisesRegex(ValueError, "未配置"):
            Ops.upgrade(self.ops(self.up()), self.state, "oc_chat", {}, {"action": "check"})
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS), popen=lambda argv, **kw: SimpleNamespace(pid=os.getpid(), wait=lambda: 0))
        self.assertEqual(self.checked(up), "已开始检查更新")  # T1083: in a thread of its own, done at once.
        self.assertTrue(up.view()["available"])
        self.assertEqual(up.view()["count"], 2)
        with self.assertRaisesRegex(ValueError, "check 或 run"):
            Ops.upgrade(self.ops(up), self.state, "oc_chat", {}, {"action": "now"})
        with self.assertRaisesRegex(ValueError, "不带话题"):
            Ops.upgrade(self.ops(up), self.state, "oc_chat", {"topic_key": "t"}, {"action": "run"})
        self.assertTrue(Ops.upgrade(self.ops(up), self.state, "oc_chat", {"op_id": "op-9"}, {"action": "run"}).startswith("开始升级"))
        up.run_path.unlink()  # The fake upgrade "runs" as this process: a check during an upgrade keeps the last answer.
        latest = self.up(run=answered({**STATUS, "latest": STATUS["live"], "bridge": False, "web": {"kind": "app", "current": True}}))
        self.assertEqual(self.checked(latest), "已开始检查更新")
        self.assertFalse(latest.view()["available"])
        blocked = self.up(run=answered({**STATUS, "blocked": "/absolute/ext 有没提交的改动"}))
        # T996: why is said once, by the item's blocked the page shows; the ack does not say it again.
        self.assertEqual(self.checked(blocked), "已开始检查更新")
        self.assertTrue(blocked.view()["blocked"])

    def checked(self, up):
        """The page's check (Ops.upgrade) and its thread run to its end: the operation's words; ``checked`` called once."""
        told = []
        ops = SimpleNamespace(self_upgrade=up, checked=lambda: told.append(up.checking))
        said = Ops.upgrade(ops, self.state, "oc_chat", {}, {"action": "check"})
        self.assertTrue(up.checking or told)  # The item says a check is under way from the done on.
        deadline = time.monotonic() + 5
        while not told and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(told, [False])  # Called once, the check over.
        return said

    def test_a_check_under_way_is_not_started_again(self):
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS))
        up.checking = True
        self.assertEqual(Ops.upgrade(SimpleNamespace(self_upgrade=up), self.state, "oc_chat", {}, {"action": "check"}), "正在检查更新")


class UpgradePushTest(WebCase):
    """The ``settings`` item ``upgrade``: only with an upgrader set up, alone in its request, again when the check or the upgrade changed;
    the ``upgrade`` operation in its own lane, its item pushed before the ack; the thread and ``ops`` only with an upgrader."""

    def setUp(self):
        super().setUp()
        self.home = self.state / "home"
        self.home.mkdir()
        self.enterContext(mock.patch.dict(os.environ, {"COVEY_DATA_HOME": str(self.home)}))

    def pushed(self):
        return [each for batch in self.web.upserts for each in batch["items"] if each["key"] == "upgrade"]

    def names(self):
        return [name for name, _ in self.sync.threads()]

    def test_nothing_without_an_upgrader(self):
        self.assertNotIn("web-upgrade", self.names())
        self.assertEqual(self.sync.push_upgrade(full=True), 0)
        self.assertNotIn("upgrade", page_ops())
        self.assertEqual(self.sync.ops.run({"kind": "upgrade", "op_id": "op-1", "payload": {"action": "check"}})[0], "failed")
        self.assertEqual(self.pushed(), [])

    def test_pushed_when_it_changed_and_before_the_ack_of_a_check(self):
        upgrader_file(self.home)
        self.assertEqual(self.names()[0], "web-upgrade")
        self.assertIn("upgrade", page_ops())
        self.assertEqual(self.sync.push_upgrade(), 1)
        self.assertEqual(self.pushed()[-1]["data"]["checked_at"], 0)  # Not checked yet.
        self.assertEqual(self.sync.push_upgrade(), 0)  # Nothing changed.
        self.assertEqual(self.sync.ops.self_upgrade.run_status.__name__, "run_status_command")
        self.sync.ops.self_upgrade.run_status = answered(STATUS)
        self.web.op("upgrade", 1, "op-u1", action="check")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual((self.web.acks[-1]["state"], self.web.acks[-1]["message"]), ("done", "已开始检查更新"))
        deadline = time.monotonic() + 5  # The check's thread pushes what it found once it ends (T1083).
        while not self.pushed()[-1]["data"]["available"] and time.monotonic() < deadline:
            time.sleep(0.01)
        data = self.pushed()[-1]["data"]
        self.assertTrue(data["available"])
        self.assertEqual(data["latest"], "aaaaaaaa-cccccccc")
        self.assertEqual(self.sync.lane_of({"kind": "upgrade", "op_id": "x"}), "upgrade")


class CheckHardeningTest(Case):
    def test_check_returns_cached_status_immediately_when_lock_is_held(self):
        upgrader_file(self.home)
        up = self.up(run=answered(STATUS))
        cached = {"live": "11111111", "latest": "22222222", "checked_at": 100.0, "error": ""}
        self_upgrade.write(up.status_path, cached)
        up.check_lock.acquire()
        try:
            began = time.monotonic()
            got = up.check()
            elapsed = time.monotonic() - began
        finally:
            up.check_lock.release()
        self.assertLess(elapsed, 0.5)
        self.assertEqual(got["live"], "11111111")

    def test_run_status_command_kills_entire_process_group_on_timeout(self):
        marker = self.state / "grandchild.pid"
        script = (
            "import subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "open(sys.argv[1], 'w').write(str(p.pid))\n"
            "time.sleep(60)\n"
        )
        with self.assertRaises(subprocess.TimeoutExpired):
            self_upgrade.run_status_command([sys.executable, "-c", script, str(marker)], timeout=0.6)
        pid = int(marker.read_text().strip())
        deadline = time.monotonic() + 5
        alive = True
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        self.assertFalse(alive, f"grandchild pid {pid} survived status command timeout")

    def test_concurrent_web_check_and_wait_singleflight_dedups_and_keeps_checking_true(self):
        upgrader_file(self.home)
        entered = threading.Event()
        release = threading.Event()
        calls = []

        def slow_run(argv, **kw):
            calls.append(argv)
            entered.set()
            release.wait(5)
            return subprocess.CompletedProcess(argv, 0, json.dumps({**STATUS, "latest": "deadbeef"}), "")

        up = self.up(run=slow_run)
        self_upgrade.write(up.status_path, {"live": "11111111", "latest": "old00000", "checked_at": 100.0, "error": ""})
        self.now = 100.0 + self_upgrade.CHECK_SECONDS + 10
        ops = Ops(SimpleNamespace(runtime=SimpleNamespace(log=lambda text: None), topics=SimpleNamespace(apps={}),
                                  state_dir=self.state))
        ops._upgrader = up
        pushed = threading.Event()
        ops.checked = pushed.set

        first = ops.upgrade(self.state, "oc_1", {"op_id": "op-1"}, {"action": "check"})
        self.assertEqual(first, "已开始检查更新")
        self.assertTrue(entered.wait(2))
        self.assertTrue(up.checking)
        self.assertFalse(up.due())  # Must not re-trigger background check while checking is active.

        # Second concurrent web check is deduplicated without clearing checking.
        second = ops.upgrade(self.state, "oc_1", {"op_id": "op-2"}, {"action": "check"})
        self.assertEqual(second, "正在检查更新")
        # Direct concurrent check_upgrade call also must not clear checking while first check runs.
        web_ops.check_upgrade(up)
        self.assertTrue(up.checking)

        # Singleflight waiter receives the fresh result from the in-flight check without spawning a second run.
        waited = []
        waiter = threading.Thread(target=lambda: waited.append(up.check(wait=True)))
        waiter.start()
        time.sleep(0.05)
        release.set()
        waiter.join(5)
        self.assertTrue(pushed.wait(5))
        self.assertEqual(len(calls), 1)
        self.assertEqual(waited[0]["latest"], "deadbeef")
        self.assertFalse(up.checking)

    def test_run_status_command_injects_non_interactive_git_env(self):
        script = (
            "import json, os, sys; "
            "print(json.dumps({k: os.environ.get(k, '') for k in "
            "('GIT_TERMINAL_PROMPT', 'GCM_INTERACTIVE', 'GIT_SSH_COMMAND', 'GIT_PAGER')}))"
        )
        done = self_upgrade.run_status_command([sys.executable, "-c", script], timeout=10)
        got = json.loads(done.stdout.strip())
        self.assertEqual(got["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(got["GCM_INTERACTIVE"], "never")
        self.assertEqual(got["GIT_PAGER"], "cat")
        self.assertIn("BatchMode=yes", got["GIT_SSH_COMMAND"])

    def test_non_interactive_git_env_preserves_repo_core_ssh_command_and_git_ssh(self):
        from covey.core import upgrader as upgrader_core

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "core.sshCommand", "ssh -i /fake/deploy_key"], check=True)
            env_with_cfg = upgrader_core.non_interactive_git_env({}, repo=repo)
            self.assertNotIn("GIT_SSH_COMMAND", env_with_cfg)
            self.assertEqual(env_with_cfg["GIT_TERMINAL_PROMPT"], "0")
            self.assertEqual(env_with_cfg["GIT_PAGER"], "cat")

            env_with_git_ssh = upgrader_core.non_interactive_git_env({"GIT_SSH": "/usr/local/bin/custom-ssh"})
            self.assertNotIn("GIT_SSH_COMMAND", env_with_git_ssh)

            script = "import os; print(os.environ.get('GIT_SSH_COMMAND', ''))"
            done = self_upgrade.run_status_command(
                [sys.executable, "-c", script, "--repo", str(repo)], timeout=10, env={},
            )
            self.assertEqual(done.stdout.strip(), "")

            # Extension installer argv (dev/install.py) resolves to repo root so core.sshCommand is respected.
            installer = repo / "dev" / "install.py"
            installer.parent.mkdir(parents=True, exist_ok=True)
            installer.write_text("import os; print(os.environ.get('GIT_SSH_COMMAND', ''))\n", encoding="utf-8")
            data_home = Path(tmp) / "data-home"
            data_home.mkdir()
            ext_argv = [sys.executable, "-B", "-I", str(installer), "status", "--json", "--data-home", str(data_home)]
            self.assertEqual(self_upgrade._repo_for_command(ext_argv, str(data_home)), repo.resolve())
            done_ext = self_upgrade.run_status_command(ext_argv, timeout=10, cwd=str(data_home), env={})
            self.assertEqual(done_ext.stdout.strip(), "")

            # Unknown repo (script & cwd outside any git repo) must not inject GIT_SSH_COMMAND into child env.
            opaque = data_home / "check.py"
            opaque.write_text("import os; print(os.environ.get('GIT_SSH_COMMAND', ''))\n", encoding="utf-8")
            self.assertIsNone(self_upgrade._repo_for_command([sys.executable, str(opaque)], str(data_home)))
            done_unknown = self_upgrade.run_status_command(
                [sys.executable, str(opaque)], timeout=10, cwd=str(data_home), env={},
            )
            self.assertEqual(done_unknown.stdout.strip(), "")

    def test_check_classifies_fetch_auth_and_network_errors_clearly(self):
        from covey.core import upgrader as upgrader_core

        ssh_info = upgrader_core.classify_fetch_error("git@github.com: Permission denied (publickey).", 128)
        self.assertEqual(ssh_info["code"], "fetch_auth")
        self.assertIn("SSH", ssh_info["message"])

        https_info = upgrader_core.classify_fetch_error(
            "fatal: could not read Username for 'https://github.com': terminal prompts disabled", 128
        )
        self.assertEqual(https_info["code"], "fetch_auth")
        self.assertIn("SSH", https_info["action"])

        net_info = upgrader_core.classify_fetch_error(
            "fatal: unable to access 'https://alice:topsecret@example.com/org/repo.git/': Failed to connect to example.com port 443",
            128,
        )
        self.assertEqual(net_info["code"], "fetch_network")
        self.assertIn("http.https://github.com.proxy", net_info["action"])
        self.assertNotIn("topsecret", net_info["detail"])
        self.assertNotIn("topsecret", net_info["message"])


class WebUpgradeHardeningTests(Case):
    def test_outcome_never_treats_web_failure_as_done_even_on_exit_zero(self):
        state, msg = self_upgrade.outcome({
            "code": 0,
            "tail": ["Bridge 升级完成。", "[网页] 没更新上（Bridge 已经是新版，不用回滚）：网页构建失败"],
        })
        self.assertEqual((state, msg), (self_upgrade.PARTIAL, "网页构建失败"))
        state2, _ = self_upgrade.outcome({"code": 0, "web_failed": True, "tail": []})
        self.assertEqual(state2, self_upgrade.PARTIAL)
        # A later web success line supersedes an earlier web failure line.
        state3, _ = self_upgrade.outcome({
            "code": 0,
            "tail": ["[网页] 没更新上：旧错", "[网页] 更新好了（日志 x）：网页刷新一下就是新版"],
        })
        self.assertEqual(state3, self_upgrade.DONE)
        # Exit 3 carrying an explicit web failure line maps to PARTIAL instead of "another deploy running".
        state4, msg4 = self_upgrade.outcome({
            "code": self_upgrade.DEPLOY_RUNNING,
            "tail": ["[网页] 没更新上（Bridge 已经是新版，不用回滚）：平台发布在等审批"],
        })
        self.assertEqual((state4, msg4), (self_upgrade.PARTIAL, "平台发布在等审批"))

    def test_failed_status_check_or_manual_web_never_erases_partial_failure(self):
        upgrader_file(self.home)
        up = self.up()
        self_upgrade.write(up.run_path, {
            "state": "running", "by": "page", "from": "11111111-aaaaaaaa", "to": "22222222-bbbbbbbb",
            "code": 4, "finished_at": self.now, "tail": ["[网页] 没更新上（Bridge 已经是新版，不用回滚）：构建超时"],
        })
        # A failed post-run status check keeps stale live=R1 with a newer checked_at: must NOT clear PARTIAL.
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "11111111-aaaaaaaa", "checked_at": self.now + 60, "error": "git fetch 失败",
        })
        self.assertEqual(up.view()["last"]["state"], self_upgrade.PARTIAL)
        # Same live release reporting web.manual=True must NOT erase an explicit PARTIAL web failure either.
        self_upgrade.write(up.status_path, {
            **STATUS, "live": "22222222-bbbbbbbb", "web": {"kind": "app", "current": False, "manual": True},
            "checked_at": self.now + 120, "error": "",
        })
        self.assertEqual(up.view()["last"]["state"], self_upgrade.PARTIAL)

    def test_web_upgrade_archives_target_core_and_rejects_unverified_selfhost_build(self):
        from covey.service import web_upgrade

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        repo = root / "core"
        repo.mkdir()
        git_env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
        subprocess.run(["git", "-C", str(repo), "init", "-q"], env=git_env, check=True)
        build_rel = repo / "web" / "deploy" / "selfhost" / "build.sh"
        build_rel.parent.mkdir(parents=True)
        build_rel.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], env=git_env, check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "core web"], env=git_env, check=True)
        sha = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True, capture_output=True, check=True).stdout.strip()

        target = root / "web-selfhost"
        target.mkdir()
        (target / web_upgrade.MARK).write_text("source /old/web\n", encoding="utf-8")
        manifest = {"environment": {"COVEY_WEB_SELFHOST_DIR": str(target / "app")}}
        release = root / "releases" / sha[:8]
        said = []

        # Exit 0 WITHOUT updating .covey-selfhost-build mark must fail rather than report DONE.
        noop_run = lambda argv, **kw: subprocess.CompletedProcess(argv, 0)  # noqa: E731
        outcome = web_upgrade.update(self.home, manifest, release, said.append, run=noop_run, core_repo=repo, core_ref=sha)
        self.assertEqual(outcome, web_upgrade.FAILED)
        self.assertTrue((release / "web" / "deploy" / "selfhost" / "build.sh").is_file())
        self.assertTrue(any("未更新目标版本标记" in line for line in said), said)

        # Real update that writes the matching target mark succeeds with DONE.
        def good_run(argv, **kw):
            (target / web_upgrade.MARK).write_text(f"covey web selfhost build; source {release / 'web'}\n", encoding="utf-8")
            return subprocess.CompletedProcess(argv, 0)

        said.clear()
        outcome_ok = web_upgrade.update(self.home, manifest, release, said.append, run=good_run)
        self.assertEqual(outcome_ok, web_upgrade.DONE)
        self.assertTrue(web_upgrade.current(web_upgrade.plan(manifest, release), release))

        # Bad core_ref fails cleanly with FAILED.
        said.clear()
        outcome_bad = web_upgrade.update(self.home, manifest, root / "releases" / "bad", said.append,
                                         run=noop_run, core_repo=repo, core_ref="0" * 40)
        self.assertEqual(outcome_bad, web_upgrade.FAILED)
        self.assertTrue(any("归档目标核心失败" in line for line in said), said)
