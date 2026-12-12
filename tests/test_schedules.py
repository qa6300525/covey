"""周期任务 (COVEY_SCHEDULES, app/panels/schedules.py, core/schedules.py): 到点回来看 made to repeat. A rule said in words and its next time
(工作日 09:00 · 下一次 11-30 周一 09:00); at each time one turn of the butler (whatever session it has then), which decides who does
it: itself, a new topic, a topic on the same matter or a project's lead; the time skipped, and why, while the turn before it or one
it handed on has not ended; only the last time run after the Bridge was down; the web page's two operations and the butler's two
tools. Before T991 only a one-off 到点回来看 existed and a daily job was a revisit asked for again each time (T252); T991's first
round had the owner pick who does it (the butler or a topic), which the owner said the model should decide (11-29)."""
from __future__ import annotations

import datetime
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_butler import CHAT as MAIN_CHAT, ButlerUnifiedCase
from test_web_sync import CHAT as WEB_CHAT, WebCase

from covey.app.panels import schedules
from covey.app.web.web_settings import page_ops
from covey.core import butler, butler_tool_specs, projects, turn_source, web_sync
from covey.core import schedules as records
from covey.core.butler import mcp_config
from covey.core.jobs import upsert_job_record
from covey.core.quiet_hours import ZONE
from covey.core.topics import message_topic

CHAT, OWNER = "oc_owner", "ou_owner"
TOPIC = "a1" * 16
OTHER = "b2" * 16


def at(text) -> float:
    """``2026-11-29 11:48`` in UTC+8 as seconds."""
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=ZONE).timestamp()


def rule(every, at_="09:00", days=None, hours=None):
    return records.rule_of({"every": every, "at": at_, **({"days": days} if days is not None else {}),
                            **({"hours": hours} if hours is not None else {})})


class RuleTest(unittest.TestCase):
    def test_a_rule_is_checked_and_said_in_words(self):
        self.assertEqual(rule("workday"), {"every": "workday", "at": "09:00", "days": [], "hours": 0})
        self.assertEqual(records.rule_of({"every": "day", "at": "9:05"})["at"], "09:05")
        self.assertEqual(rule("week", days=[5, 1, 3, 3])["days"], [1, 3, 5])
        words = {("day",): "每天 09:00", ("workday",): "工作日 09:00", ("week", (1, 2, 3, 4, 5)): "工作日 09:00",
                 ("week", tuple(range(1, 8))): "每天 09:00", ("week", (6, 7)): "周末 09:00",
                 ("week", (1, 3, 5)): "每周一、三、五 09:00", ("week", (7,)): "每周日 09:00"}
        for key, said in words.items():
            self.assertEqual(records.text(rule(key[0], days=list(key[1]) if len(key) > 1 else None)), said, key)
        self.assertEqual(records.text(rule("hours", hours=2)), "每天 09:00 起每 2 小时")
        for bad in (None, {"every": "month", "at": "09:00"}, {"every": "day", "at": "24:00"}, {"every": "day", "at": "9点"},
                    {"every": "week", "at": "09:00"}, {"every": "week", "at": "09:00", "days": [0]},
                    {"every": "week", "at": "09:00", "days": [True]}, {"every": "hours", "at": "09:00", "hours": 13},
                    {"every": "hours", "at": "09:00"}):
            self.assertIsInstance(records.rule_of(bad), str, bad)

    def test_the_next_time_is_strictly_later_in_utc_plus_eight(self):
        cases = [(rule("workday"), "2026-11-29 11:48", "2026-11-30 09:00"),  # A Sunday: the next is Monday.
                 (rule("day"), "2026-11-29 08:00", "2026-11-29 09:00"),
                 (rule("day"), "2026-11-29 09:00", "2026-11-30 09:00"),
                 (rule("week", "18:30", days=[1, 3, 5]), "2026-11-27 19:00", "2026-11-30 18:30"),
                 (rule("hours", hours=2), "2026-11-29 10:30", "2026-11-29 11:00"),
                 (rule("hours", hours=2), "2026-11-29 23:30", "2026-11-30 09:00"),
                 (rule("hours", hours=2), "2026-11-29 05:00", "2026-11-29 09:00")]
        for found, now, wanted in cases:
            self.assertEqual(records.next_after(found, at(now)), at(wanted), (found, now))
        self.assertEqual(records.latest(rule("workday"), at("2026-11-29 11:48")), at("2026-11-27 09:00"))
        self.assertEqual(records.latest(rule("day"), at("2026-11-29 09:00")), at("2026-11-29 09:00"))
        self.assertEqual(records.between(rule("day"), at("2026-11-26 09:00"), at("2026-11-29 09:00")), 3)
        self.assertEqual(records.when(at("2026-11-30 09:00"), at("2026-11-29 11:48")), "明天 09:00")
        self.assertEqual(records.when(at("2026-12-01 09:00"), at("2026-11-29 11:48")), "12-01 周二 09:00")
        self.assertEqual(records.when(at("2026-11-29 18:00"), at("2026-11-29 11:48")), "今天 18:00")
        self.assertEqual(records.when(at("2026-11-28 09:00"), at("2026-11-29 11:48")), "昨天 09:00")


class Case(unittest.TestCase):
    """The schedules of chat CHAT over a temporary state directory; the butler's app and its line are mocks."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {records.SWITCH: "1", projects.ENV: "1"}))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, origin={"title": "订单库迁移"}, harness_id="claude")
        self.logs = []
        self.root = butler.butler_topic_id(CHAT)
        self.enqueued = []
        base = SimpleNamespace(profile="prof", state_dir=self.state)

        def enqueue(ctx, text, chat, message, **kwargs):
            self.enqueued.append((ctx.topic_id, text, chat, message, kwargs))
            return SimpleNamespace(message_id=message)

        def app(name):
            return SimpleNamespace(
                spec=SimpleNamespace(name=name), harness=SimpleNamespace(context=base),
                submission=SimpleNamespace(
                    precheck=lambda *a, **k: "",
                    event_context=lambda context, event: SimpleNamespace(
                        topic_id=message_topic(self.state, event["chat_id"], event["message_id"]),
                        history_path=self.state / "history.jsonl"),
                    enqueue_chat_job=enqueue))
        self.apps = {"claude": app("claude"), "codex": app("codex")}
        self.app_for = mock.Mock(return_value=self.apps["claude"])
        self.keep = mock.Mock(return_value="claude")
        self.send_text = mock.Mock(return_value="om_line")
        runtime = SimpleNamespace(log=self.logs.append, owner_open_id=OWNER, shutdown=SimpleNamespace(wait=lambda s: True))
        self.feature = schedules.Schedules(runtime, SimpleNamespace(apps=self.apps, default="claude"),
                                           SimpleNamespace(send_text=self.send_text), SimpleNamespace(safe_key=lambda key: key),
                                           SimpleNamespace(app_for=self.app_for, keep_topic=self.keep))
        self.ctx = SimpleNamespace(state_dir=self.state)

    def made(self, every="workday", now=None, **payload):
        said = schedules.save(self.state, CHAT, {"title": "晨会前看 CI", "prompt": "看 main 的 CI，红了找出是哪个提交",
                                                 "rule": {"every": every, "at": "09:00", **payload}},
                              by="web", now=now or at("2026-11-29 11:48"))
        [record] = records.records(self.state, CHAT)
        return said, record

    def tick(self, now):
        self.feature.tick(self.ctx, now=at(now) if isinstance(now, str) else now)

    def record(self, record):
        return records.read(self.state, record["id"])

    def handed(self, key, topic=TOPIC, status="running", message="om_line"):
        """A turn the butler handed on from the schedule's line ``message`` (a relay, its origin that line)."""
        source = turn_source.make(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": message})
        upsert_job_record(self.state, key, status=status, topic_id=topic, chat_id=CHAT, message_id=key, turn_source=source)


class SetTest(Case):
    def test_set_changed_turned_off_and_on_and_removed(self):
        said, record = self.made()
        self.assertEqual(said, "已创建：工作日 09:00，下次执行 明天 09:00")
        self.assertEqual((record["next_at"], record["created_by"], "target" in record), (at("2026-11-30 09:00"), "web", False))
        now = at("2026-11-29 12:00")
        self.assertEqual(schedules.save(self.state, CHAT, {"id": record["id"], "enabled": False}, by="web", now=now), "已停用")
        self.assertIsNone(self.record(record)["next_at"])
        self.assertEqual(schedules.save(self.state, CHAT, {"id": record["id"], "enabled": True}, by="web", now=now),
                         "已启用，下一次 明天 09:00")
        said = schedules.save(self.state, CHAT, {"id": record["id"], "rule": {"every": "week", "at": "18:30", "days": [3]}},
                              by="web", now=now)
        self.assertEqual(said, "已保存：每周三 18:30，下一次 12-02 周三 18:30")
        self.assertEqual(schedules.remove(self.state, CHAT, record["id"]), "已删除周期任务「晨会前看 CI」")
        self.assertEqual(schedules.remove(self.state, CHAT, record["id"]), "这个周期任务已经没有了")
        with self.assertRaisesRegex(ValueError, "找不到"):
            schedules.save(self.state, CHAT, {"id": record["id"], "enabled": True}, by="web")

    def test_who_does_it_is_not_asked_and_an_older_pages_target_is_taken_and_not_kept(self):
        base = {"title": "x", "prompt": "y", "rule": {"every": "day", "at": "09:00"}}
        schedules.save(self.state, CHAT, {**base, "target": TOPIC}, by="web")  # A page before the second round sends it.
        [record] = records.records(self.state, CHAT)
        self.assertNotIn("target", record)

    def test_what_may_not_be_set_is_refused_and_nothing_is_written(self):
        base = {"title": "x", "prompt": "y", "rule": {"every": "day", "at": "09:00"}}
        for change, why in (({"title": " "}, "标题"), ({"prompt": "y" * 2001}, "2000"), ({"rule": {"every": "day"}}, "HH:MM"),
                            ({"extra": 1}, "不支持")):
            with self.assertRaisesRegex(ValueError, why):
                schedules.save(self.state, CHAT, {**base, **change}, by="web")
        with self.assertRaisesRegex(ValueError, "新建需填写要做的事"):
            schedules.save(self.state, CHAT, {k: v for k, v in base.items() if k != "prompt"}, by="web")
        with mock.patch.object(butler, "enabled", return_value=False):
            with self.assertRaisesRegex(ValueError, "管家未开启"):
                schedules.save(self.state, CHAT, base, by="web")
        with mock.patch.object(records, "COUNT", 0):
            with self.assertRaisesRegex(ValueError, "最多"):
                schedules.save(self.state, CHAT, base, by="web")
        self.assertEqual(records.records(self.state), [])


class FireTest(Case):
    def test_at_its_time_a_line_at_the_top_level_and_a_turn_of_the_butler_that_decides_who_does_it(self):
        _, record = self.made()
        self.tick("2026-11-30 08:59")
        self.send_text.assert_not_called()
        self.tick("2026-11-30 09:00")
        (profile, chat, line, key), _ = self.send_text.call_args
        self.assertEqual((profile, chat), ("prof", CHAT))
        self.assertEqual(line, "⏰ 周期任务「晨会前看 CI」到点了（工作日 09:00）：看 main 的 CI，红了找出是哪个提交")
        self.assertEqual(key, f"schedule-{record['id']}-{int(at('2026-11-30 09:00'))}")
        [(topic, shown, chat, message, kwargs)] = self.enqueued
        self.assertEqual((topic, shown, chat, message, kwargs["sender_id"]), (self.root, line, CHAT, "om_line", OWNER))
        prompt = kwargs["prompt_content"]
        self.assertIn("[Bridge 周期任务]", prompt)
        self.assertIn("看 main 的 CI，红了找出是哪个提交", prompt)
        self.assertIn("之前的对话可能看不到", prompt)
        for way in ("自己答", "topic_start", "topic_send", "project_send"):  # The butler decides: the four ways are named.
            self.assertIn(way, prompt)
        self.assertNotIn("指定过交给", prompt)
        source = kwargs["source"]
        self.assertEqual((source["kind"], source["asserted_by"], source["level"]), (turn_source.SCHEDULE, "owner", "agent"))
        behavior = turn_source.behavior({"turn_source": source})
        self.assertEqual((behavior.owner_words, behavior.answers_questions, behavior.joinable, behavior.own_delivery),
                         (False, False, False, True))
        self.assertEqual(turn_source.refusal({"turn_source": source}), "")
        saved = self.record(record)
        self.assertEqual((saved["next_at"], saved["current"]["message"], saved["runs"][0]["state"], saved["runs"][0]["message"]),
                         (at("2026-12-01 09:00"), "om_line", records.FIRED, "om_line"))
        self.assertFalse(saved["runs"][0]["late"])
        self.tick("2026-11-30 09:01")
        self.assertEqual(self.send_text.call_count, 1)  # Once a time.

    def test_the_butler_of_the_chat_when_the_time_comes_whatever_session_or_harness_it_has_then(self):
        """管家换会话、换 Harness: the record names no session, job or Harness; the butler's app and topic.json are read when
        the time comes (Butler.app_for, keep_topic), so the turn goes to the butler as it is then."""
        _, record = self.made()
        self.assertFalse({"target", "session", "harness"} & set(record))
        self.tick("2026-11-30 09:00")
        self.keep.return_value = "codex"  # The butler went on with a new session on another Harness.
        upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.send_text.return_value = "om_line2"
        self.tick("2026-12-01 09:00")
        self.assertEqual([entry[3] for entry in self.enqueued], ["om_line", "om_line2"])
        self.assertEqual(self.enqueued[1][0], self.root)
        self.assertEqual(self.keep.call_count, 2)
        self.assertEqual(message_topic(self.state, CHAT, "om_line2"), self.root)

    def test_a_time_whose_turn_before_has_not_ended_is_skipped_and_says_why(self):
        _, record = self.made()
        self.tick("2026-11-30 09:00")
        upsert_job_record(self.state, "om_line", status="running", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.tick("2026-12-01 09:00")
        self.assertEqual(self.send_text.call_count, 1)
        saved = self.record(record)
        self.assertEqual((saved["runs"][0]["state"], saved["next_at"]), (records.SKIPPED, at("2026-12-02 09:00")))
        self.assertEqual(saved["runs"][0]["why"], "上一次（昨天 09:00）还没跑完，这一次跳过")
        upsert_job_record(self.state, "om_line", status="waiting_user")
        self.tick("2026-12-02 09:00")
        self.assertIn("在等你", self.record(record)["runs"][0]["why"])
        upsert_job_record(self.state, "om_line", status="running")  # Answered: it ran on and ended.
        upsert_job_record(self.state, "om_line", status="done")
        self.send_text.return_value = "om_line3"
        self.tick("2026-12-03 09:00")
        self.assertEqual(self.send_text.call_count, 2)
        view = schedules.item(self.state, self.record(record), at("2026-12-03 09:01"))  # No job record yet: queued.
        self.assertEqual([run["state"] for run in view["runs"]], ["queued", "skipped", "skipped", "done"])

    def test_a_turn_the_butler_handed_on_still_open_skips_the_time_too_and_the_page_says_where(self):
        _, record = self.made()
        self.tick("2026-11-30 09:00")
        upsert_job_record(self.state, "om_line", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line")
        self.handed("om_handed")  # The butler gave it to T12, which still works on it.
        shown = schedules.item(self.state, self.record(record), at("2026-11-30 09:30"))
        self.assertEqual((shown["running"], shown["runs"][0]["state"], shown["runs"][0]["why"]), (True, "running", "交给 T12 在做"))
        self.tick("2026-12-01 09:00")
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.record(record)["runs"][0]["why"], "上一次（昨天 09:00）交给 T12 的那一轮还没跑完，这一次跳过")
        upsert_job_record(self.state, "om_handed", status="done")
        self.send_text.return_value = "om_line2"
        self.tick("2026-12-02 09:00")
        self.assertEqual(self.send_text.call_count, 2)
        self.handed("om_other", message="om_elsewhere")  # Handed on from another message: not this schedule's.
        upsert_job_record(self.state, "om_line2", status="done", topic_id=self.root, chat_id=CHAT, message_id="om_line2")
        self.assertEqual(schedules.unfinished(self.state, self.record(record), at("2026-12-02 10:00")), "")

    def test_one_set_before_naming_a_topic_goes_to_the_butler_with_that_topic_as_a_hint(self):
        """Compatibility: a schedule of T991's first round with ``target`` a topic (and a topic's ``held``) is not lost."""
        _, record = self.made()
        records.change(self.state, record["id"], lambda data: {**data, "target": {"kind": "topic", "topic_id": TOPIC},
                                                               "held": {"at": 1.0, "why": "话题在忙"}})
        self.tick("2026-11-30 09:00")
        [(topic, _, _, _, kwargs)] = self.enqueued
        self.assertEqual(topic, self.root)
        self.assertIn("设这个周期任务时指定过交给 T12「订单库迁移」", kwargs["prompt_content"])
        self.assertNotIn("held", self.record(record))
        self.assertEqual(schedules.item(self.state, self.record(record), time.time())["target"]["key"], "butler")
        with mock.patch.object(schedules, "ordinary", return_value=False):  # That topic is a project's now: no hint.
            self.assertEqual(schedules.pinned(self.state, self.record(record)), "")

    def test_after_the_bridge_was_down_only_the_last_time_is_run_and_the_turn_is_told(self):
        _, record = self.made(every="day", now=at("2026-11-26 08:00"))
        self.tick("2026-11-29 11:48")  # Down since the 26th: the 26th, 27th and 28th were missed; the 29th 09:00 is run.
        self.assertEqual(self.send_text.call_count, 1)
        saved = self.record(record)
        run = saved["runs"][0]
        self.assertEqual((run["at"], run["late"], run["missed"]), (at("2026-11-29 09:00"), True, 3))
        self.assertEqual(saved["next_at"], at("2026-11-30 09:00"))
        prompt = self.enqueued[0][4]["prompt_content"]
        self.assertIn("本该 今天 09:00 跑，Covey 那时停着，这是补的一次；之前还错过 3 次，没有补。", prompt)

    def test_a_line_not_sent_fails_the_run_and_is_never_sent_again(self):
        _, record = self.made()
        self.send_text.return_value = ""
        with mock.patch("covey.feishu.transport.last_failure", return_value=SimpleNamespace(ambiguous=False)):
            self.tick("2026-11-30 09:00")
        saved = self.record(record)
        self.assertEqual((saved["runs"][0]["state"], saved["runs"][0]["why"], saved["current"]), (records.FAILED, "提醒消息没发出去", {}))
        self.tick("2026-11-30 09:10")
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.enqueued, [])

    def test_with_the_butler_off_the_time_is_skipped(self):
        _, record = self.made()
        with mock.patch.object(butler, "enabled", return_value=False):
            self.tick("2026-11-30 09:00")
            self.assertEqual(schedules.view(self.state, CHAT, time.time()), {"on": False})
        self.assertIn("管家没开", self.record(record)["runs"][0]["why"])
        self.send_text.assert_not_called()

    def test_the_switch_off_reads_nothing(self):
        self.made()
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            self.assertEqual(self.feature.threads(), ())
            self.tick("2026-11-30 09:00")
            self.assertEqual(schedules.view(self.state, CHAT, time.time()), {"on": False})
            with self.assertRaisesRegex(ValueError, "未开启"):
                schedules.save(self.state, CHAT, {"id": "00000000", "enabled": False}, by="web")
        self.send_text.assert_not_called()


class ButlerToolTest(Case):
    def env(self):
        return SimpleNamespace(state_dir=self.state, chat=lambda: CHAT)

    def call(self, name, **args):
        return schedules.TOOLS[name](self.env(), SimpleNamespace(args=args))

    def test_the_butler_sets_lists_changes_and_removes_one(self):
        answer = self.call("schedule_set", title="周报", prompt="交给 T12：汇总本周订单库迁移的进展发给我", every="week",
                           at="17:00", days=[5], target="T12")  # An older session's target: not kept.
        self.assertTrue(answer["ok"], answer)
        self.assertIn("每周五 17:00", answer["text"])
        self.assertIn("到点交给你判断怎么做", answer["text"])
        [record] = records.records(self.state, CHAT)
        self.assertEqual((record["created_by"], "target" in record), ("butler", False))
        listed = self.call("schedules_list")["text"]
        self.assertIn(f"{record['id']} · 周报 · 每周五 17:00 · 下一次 ", listed)
        self.assertNotIn("交给 管家", listed)
        self.assertTrue(self.call("schedule_set", id=record["id"], at="16:30")["ok"])
        self.assertEqual(records.read(self.state, record["id"])["rule"]["at"], "16:30")
        self.assertFalse(self.call("schedule_set", id=record["id"], every="week", days=[])["ok"])
        self.assertIn("已删除", self.call("schedule_set", id=record["id"], remove=True)["text"])
        self.assertEqual(self.call("schedules_list")["text"], "还没有周期任务。")

    def test_listed_to_the_butler_unless_the_switch_is_off_and_handed_on_to_its_server(self):
        names = [tool["name"] for tool in butler_tool_specs.listed({})]
        self.assertIn("schedule_set", names)
        self.assertNotIn("schedule_set", [tool["name"] for tool in butler_tool_specs.listed({records.SWITCH: "0"})])
        self.assertNotIn("schedule_set", [tool["name"] for tool in butler_tool_specs.listed({butler_tool_specs.LEAD_ENV: "p1"})])
        tool = next(tool for tool in butler_tool_specs.listed({}) if tool["name"] == "schedule_set")
        self.assertIn("到点那一轮看不到现在的对话", tool["description"])
        self.assertIn("再决定自己答或派活", tool["description"])
        self.assertNotIn("target", tool["input_schema"]["properties"])
        self.assertIn("schedule_set", butler_tool_specs.SECONDARY)
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            env = mcp_config(Path("/absolute/release"), self.state, "k", "python3")["mcpServers"]["bridge"]["env"]
        self.assertEqual(env[records.SWITCH], "0")


class PageTest(WebCase):
    """The ``schedules`` item and the two operations of the page (data contract v48)."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {records.SWITCH: "1"}))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"

    def pushed(self):
        return [each for batch in self.web.upserts for each in batch["items"] if each["key"] == "schedules"]

    def save(self, payload, op="o1"):
        return self.sync.ops.run({"kind": "schedule_save", "op_id": op, "payload": payload})

    def test_set_from_the_page_pushed_then_turned_off_and_removed(self):
        self.assertIn("schedule_save", web_sync.KINDS)
        self.assertIn("schedules", web_sync.SETTINGS_KEYS)
        self.assertIn("schedule_remove", page_ops())
        self.assertEqual(self.sync.push_schedules(WEB_CHAT, full=True), 0)  # None ever: nothing pushed, the page draws it empty.
        state, message = self.save({"title": "晨会前看 CI", "prompt": "看 CI", "rule": {"every": "workday", "at": "09:00"}})
        self.assertEqual(state, "done")
        self.assertTrue(message.startswith("已创建：工作日 09:00，下次执行 "), message)
        self.assertEqual(self.save({"title": "旧页面", "prompt": "看 CI", "target": "butler",  # A page before the second round.
                                    "rule": {"every": "day", "at": "10:00"}}, "o0")[0], "done")
        self.assertEqual(self.sync.push_schedules(WEB_CHAT), 1)
        items = self.pushed()[-1]["data"]["items"]
        item = next(each for each in items if each["title"] == "晨会前看 CI")
        self.assertEqual((item["rule_text"], item["target"], item["enabled"], item["runs"]),
                         ("工作日 09:00", {"key": "butler", "label": "管家", "gone": False}, True, []))
        self.assertEqual(self.pushed()[-1]["data"]["limits"]["prompt"], 2000)
        self.assertEqual(self.save({"id": item["id"], "enabled": False}, "o2"), ("done", "已停用"))
        for each, op in zip(items, ("o3", "o4")):
            self.assertEqual(self.sync.ops.run({"kind": "schedule_remove", "op_id": op, "payload": {"id": each["id"]}})[0], "done")
        self.assertEqual(self.sync.push_schedules(WEB_CHAT), 1)
        self.assertEqual(self.pushed()[-1]["data"]["items"], [])
        self.assertNotIn("targets", self.pushed()[-1]["data"])

    def test_the_owners_alone_without_topic_or_project_and_listed_only_with_the_switch_and_the_butler_on(self):
        self.runtime.owner_open_id = "ou_someone_else"
        self.assertEqual(self.save({"id": "00000000", "enabled": False}), ("failed", "只有机器人的使用者能改周期任务"))
        self.runtime.owner_open_id = "ou_owner"
        self.assertEqual(self.sync.ops.run({"kind": "schedule_save", "op_id": "o", "topic_key": "t1", "payload": {}})[0], "failed")
        self.assertEqual(self.sync.ops.run({"kind": "schedule_remove", "op_id": "o4", "payload": {"id": "zz"}})[0], "failed")
        with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
            self.assertNotIn("schedule_save", page_ops())
            self.assertEqual(self.sync.push_schedules(WEB_CHAT, full=True), 0)  # Never pushed: nothing to take back.
        with mock.patch.object(butler, "enabled", return_value=False):
            self.assertNotIn("schedule_save", page_ops())  # Each turn is the butler's to route.


class BridgeTest(ButlerUnifiedCase):
    """The Bridge as it runs: its ``schedules`` part sends the line and queues the butler's turn on it."""

    def test_the_butlers_turn_is_queued_on_the_line_with_its_source(self):
        self.enterContext(mock.patch.dict(os.environ, {records.SWITCH: "1"}))
        state = self.ctx.state_dir
        self.app.runtime.owner_open_id = "owner"
        self.app.runtime.access.remember_owner_chat(MAIN_CHAT)
        self.app.messenger.send_text = mock.Mock(return_value="om_line")
        schedules.save(state, MAIN_CHAT, {"title": "看 CI", "prompt": "看 main 的 CI",
                                          "rule": {"every": "day", "at": "09:00"}}, by="web", now=at("2026-11-29 08:00"))
        [record] = records.records(state, MAIN_CHAT)
        self.assertIn(self.app.schedules.name, [name for name, _ in self.app.schedules.threads()])
        self.app.schedules.tick(self.ctx, now=at("2026-11-29 09:00"))
        self.assertEqual(self.app.messenger.send_text.call_args.args[2], "⏰ 周期任务「看 CI」到点了（每天 09:00）：看 main 的 CI")
        turn = self.job_of("om_line")
        self.assertIsNotNone(turn)
        self.assertEqual((turn.topic_id, turn_source.kind(turn)), (butler.butler_topic_id(MAIN_CHAT), turn_source.SCHEDULE))
        self.assertEqual(records.read(state, record["id"])["runs"][0]["message"], "om_line")


if __name__ == "__main__":
    unittest.main()
