"""周期任务的条件触发 (a rule of core/schedules.py CHECK, app/panels/schedules.py, on by default): every few minutes
the schedule's command runs with no model, and the butler gets a turn each time its result turns met (exit 0 after a run
that was not, or a different result with ``changed``); what is there when it is set counts as seen. Held, not lost, while the
turn before has not ended; at most so many an hour; errors in a row turn it off and the owner is told. Before it a 周期任务
could only come at a time: "when the training fails, look into it" was a look every hour that mostly found nothing (T1221)."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_schedules as base  # noqa: E402
from covey.app.panels import schedules  # noqa: E402
from covey.core import revisit_checks as checks  # noqa: E402
from covey.core import schedules as records  # noqa: E402
from covey.core.jobs import upsert_job_record  # noqa: E402

CHAT = base.CHAT
PY = sys.executable
MINUTE = 60


class Inline:
    """The checks' pool, run where they are handed over."""

    def submit(self, fn, *args):
        fn(*args)

    def shutdown(self, **_):
        pass


class CheckCase(base.Case):
    def setUp(self):
        super().setUp()
        self.ctx = SimpleNamespace(state_dir=self.state, workdir=self.state, default_workdir=self.state)
        self.feature.executor = Inline()
        self.flag = self.state / "flag"
        self.now = time.time()

    def set(self, run=None, minutes=5, when="ok", **payload):
        run = run if run is not None else ["test", "-e", str(self.flag)]
        said = schedules.save(self.state, CHAT, {"title": "训练挂了就查", "prompt": "查训练为什么挂，能修就开话题修",
                                                 "rule": {"every": "check", "minutes": minutes},
                                                 "check": {"run": run, "when": when}, **payload}, by="web", now=self.now)
        [record] = records.records(self.state, CHAT)
        return said, record

    def at(self, minutes):
        self.tick(self.now + minutes * MINUTE)

    def read(self, record):
        return records.read(self.state, record["id"])


class SetTest(CheckCase):
    def test_a_check_is_a_command_never_a_shell_and_only_with_a_rule_of_its_own(self):
        said, record = self.set(run="test -e '/a b'")
        self.assertEqual(said, "已创建：条件满足时（每 5 分钟查一次），现在先查一次，记下眼下的结果，之后变成满足才执行")
        self.assertEqual((record["check"]["run"], record["next_at"]), (["test", "-e", "/a b"], self.now))
        self.assertEqual(records.text(record["rule"]), "条件满足时（每 5 分钟查一次）")
        bad = {"title": "x", "prompt": "y", "rule": {"every": "check", "minutes": 5}}
        for check, why in (({"run": "pgrep x | wc -l"}, "不经 shell"), ({"run": "a && b"}, "不经 shell"),
                           ({"run": ["bash", "-c", "x"]}, "shell"), ({"run": "a 'b"}, "引号"), (None, "请填写检查命令")):
            with self.assertRaisesRegex(ValueError, why):
                schedules.save(self.state, CHAT, {**bad, **({"check": check} if check is not None else {})}, by="web")
        with self.assertRaisesRegex(ValueError, "只有"):
            schedules.save(self.state, CHAT, {**bad, "rule": {"every": "day", "at": "09:00"}, "check": {"run": ["true"]}}, by="web")
        with mock.patch.object(checks, "enabled", return_value=False):
            with self.assertRaisesRegex(ValueError, "执行频率"):
                schedules.save(self.state, CHAT, {**bad, "check": {"run": ["true"]}}, by="web")
            self.assertFalse(schedules.view(self.state, CHAT, self.now)["limits"]["check"])
        view = schedules.view(self.state, CHAT, self.now)
        self.assertTrue(view["limits"]["check"])
        self.assertEqual(view["items"][0]["check"]["run_text"], "test -e '/a b'")

    def test_changed_to_a_time_it_loses_its_check_and_back_needs_one(self):
        _, record = self.set()
        schedules.save(self.state, CHAT, {"id": record["id"], "rule": {"every": "day", "at": "09:00"}}, by="web", now=self.now)
        self.assertNotIn("check", self.read(record))
        with self.assertRaisesRegex(ValueError, "请填写检查命令"):
            schedules.save(self.state, CHAT, {"id": record["id"], "rule": {"every": "check", "minutes": 5}}, by="web")


class FireTest(CheckCase):
    def test_each_time_it_turns_met_the_butler_gets_a_turn_and_what_was_there_counts_as_seen(self):
        _, record = self.set()
        self.at(0)  # Its first run: not there, the baseline.
        self.assertEqual((self.read(record)["check"]["met"], self.read(record)["check"]["runs"]), (False, 1))
        self.flag.write_text("x")
        self.at(2)
        self.send_text.assert_not_called()  # Every 5 minutes.
        self.at(5)
        (_, chat, line, key), _ = self.send_text.call_args
        self.assertEqual(line, "⚡ 周期任务「训练挂了就查」条件满足了（条件满足时（每 5 分钟查一次））：查训练为什么挂，能修就开话题修")
        [(topic, _, _, _, kwargs)] = self.enqueued
        self.assertEqual(topic, self.root)
        self.assertIn("的条件满足了", kwargs["prompt_content"])
        self.assertIn(f"test -e {self.flag}", kwargs["prompt_content"])
        self.assertIn("topic_start", kwargs["prompt_content"])
        saved = self.read(record)
        self.assertEqual((saved["runs"][0]["state"], saved["next_at"]), (records.FIRED, self.now + 10 * MINUTE))
        upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.at(10)
        self.assertEqual(len(self.enqueued), 1)  # Still met: not new.
        self.flag.unlink()
        self.at(15)
        self.flag.write_text("x")
        self.at(20)
        self.assertEqual(len(self.enqueued), 2)  # Met again after it was not.

    def test_met_while_the_turn_before_is_open_it_is_held_and_fires_once_that_ended(self):
        _, record = self.set()
        self.at(0)
        self.flag.write_text("x")
        self.at(5)
        upsert_job_record(self.state, "om_line", status="running", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.flag.unlink()
        self.at(10)
        self.flag.write_text("x")
        self.at(15)
        self.assertEqual(len(self.enqueued), 1)
        held = self.read(record)
        self.assertEqual((held["check"]["met"], held["check"]["pending"], len(held["runs"])), (False, self.now + 15 * MINUTE, 1))
        upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.at(20)
        self.assertEqual(len(self.enqueued), 2)
        self.assertIn("那时上一次还没跑完", self.enqueued[-1][4]["prompt_content"])
        self.assertEqual(self.read(record)["check"]["pending"], 0)

    def test_past_the_hours_limit_it_is_skipped_and_not_tried_again(self):
        _, record = self.set(run=[PY, "-c", f"import sys; sys.exit(0 if open({str(self.flag)!r}).read() == 'on' else 1)"])
        self.flag.write_text("off")
        self.at(0)
        with mock.patch.object(schedules, "FIRES_PER_HOUR", 1):
            self.flag.write_text("on")
            self.at(5)
            upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
            self.flag.write_text("off")
            self.at(10)
            self.flag.write_text("on")
            self.at(15)
        self.assertEqual(len(self.enqueued), 1)
        run = self.read(record)["runs"][0]
        self.assertEqual((run["state"], run["why"]), (records.SKIPPED, "这一小时已经触发 1 次，这次不起"))

    def test_changed_fires_when_the_result_differs_from_the_one_before(self):
        _, record = self.set(run=[PY, "-c", f"print(open({str(self.flag)!r}).read())"], when="changed")
        self.flag.write_text("v1")
        self.at(0)
        self.at(5)
        self.assertEqual(self.enqueued, [])
        self.flag.write_text("v2")
        self.at(10)
        self.assertEqual(len(self.enqueued), 1)
        self.assertIn("v2", self.enqueued[0][4]["prompt_content"])

    def test_errors_in_a_row_turn_it_off_and_the_owner_is_told(self):
        _, record = self.set(run=["covey-no-such-command-t1221"])
        for minutes in range(0, checks.ERRORS_MAX * 5, 5):
            self.at(minutes)
        saved = self.read(record)
        self.assertEqual((saved["enabled"], saved["next_at"]), (False, None))
        self.assertIn("检查命令连着出错 3 次：找不到命令", saved["paused_why"])
        (_, _, line, _), _ = self.send_text.call_args
        self.assertIn("⚠️ 周期任务「训练挂了就查」的检查命令连着出错 3 次，已停用", line)
        self.assertEqual(self.enqueued, [])
        said = schedules.save(self.state, CHAT, {"id": record["id"], "enabled": True}, by="web", now=self.now + 3600)
        self.assertEqual(said, "已启用：条件满足时（每 5 分钟查一次）")
        on = self.read(record)
        self.assertEqual((on["next_at"], on["check"]["errors"], on["check"]["met"]), (self.now + 3600, 0, None))

    def test_off_a_check_is_not_run(self):
        _, record = self.set()
        with mock.patch.object(checks, "enabled", return_value=False):
            self.at(0)
        self.assertEqual(self.read(record)["check"]["runs"], 0)

    def test_the_bridges_stop_starts_no_more(self):
        _, record = self.set()
        self.feature.close()
        self.at(0)
        self.assertEqual(self.read(record)["check"]["runs"], 0)


class ToolTest(CheckCase):
    def test_the_butler_sets_one_and_lists_it(self):
        env = SimpleNamespace(chat=lambda: CHAT, state_dir=self.state)
        answer = schedules.schedule_set(env, SimpleNamespace(args={
            "title": "CI 红了就修", "prompt": "看 main 的 CI，红了开话题修", "every": "check", "minutes": 10,
            "run": ["gh", "run", "list", "--status", "failure", "--limit", "1"], "when": "changed"}))
        self.assertTrue(answer["ok"], answer)
        [record] = records.records(self.state, CHAT)
        self.assertEqual((record["rule"]["minutes"], record["check"]["when"]), (10, "changed"))
        listed = schedules.schedules_list(env, SimpleNamespace(args={}))
        self.assertIn("检查命令：gh run list --status failure --limit 1（结果变了算满足）", listed["text"])
        self.assertIn("还没查过", listed["text"])
        schedules.schedule_set(env, SimpleNamespace(args={"id": record["id"], "minutes": 30}))
        self.assertEqual((self.read(record)["rule"]["minutes"], self.read(record)["check"]["run"][0]), (30, "gh"))
