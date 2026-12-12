"""超时提醒 (core/wait_remind.py, app/panels/wait_remind.py): off unless the owner turns it on in web settings; a card waiting for
him that will not go on by itself is told of once, never in the quiet hours, never one already overdue when he turned it on, and
the cards one look finds go in one message."""
from __future__ import annotations

import dataclasses
import datetime
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels.wait_remind import WaitRemind
from covey.cards import settings_rows
from covey.core import butler_settings, night_auto_advance as night, quiet_hours, wait_remind
from covey.core.state import write_json
from test_questions import QuestionFixture
from test_web_settings import SettingsCase

ZONE = quiet_hours.ZONE
DAY = datetime.datetime(2026, 12, 11, 14, 0, tzinfo=ZONE).timestamp()
NIGHT = datetime.datetime(2026, 12, 11, 23, 30, tzinfo=ZONE).timestamp()  # Inside 22:00-09:00.
MORNING = datetime.datetime(2026, 12, 12, 9, 0, 30, tzinfo=ZONE).timestamp()  # The first look after them.
ON = butler_settings.Settings(quiet_hours="22:00-09:00", wait_remind_minutes=30, wait_remind_since=DAY - 3600)


def card(token="a" * 16, shown=DAY - 1800, **extra):
    return {"token": token, "topic_id": "t" * 16, "chat_id": "oc_chat", "status": "pending", "shown_at": shown,
            "created_at": shown, "question_message_id": "om_q", "questions": [{"id": "q", "question": "用哪套？"}], **extra}


class SettingsTest(unittest.TestCase):
    def test_off_by_default_and_the_minutes_only_in_range(self):
        self.assertIsNone(butler_settings.Settings().wait_remind_minutes)
        for raw, want in (("off", 0), ("0", 0), (False, 0), ("30", 30), (15, 15), ("480", 480),
                          ("14", None), (481, None), ("半小时", None), (30.0, None), (True, None)):
            with self.subTest(raw=raw):
                self.assertEqual(butler_settings.parse_wait_remind(raw), want)

    def test_the_file_keeps_since_only_while_it_is_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            butler_settings.save(state, butler_settings.Settings())
            self.assertNotIn("wait_remind_minutes", json.loads((state / butler_settings.FILE).read_text()))
            butler_settings.update(state, wait_remind_minutes=30, wait_remind_since=DAY)
            self.assertEqual(butler_settings.load(state).wait_remind_since, DAY)
            butler_settings.update(state, wait_remind_minutes=0, wait_remind_since=0.0)
            written = json.loads((state / butler_settings.FILE).read_text())
            self.assertEqual(written["wait_remind_minutes"], 0)
            self.assertNotIn("wait_remind_since", written)
            # A hand edit that left since behind while off is not read as on.
            write_json(state / butler_settings.FILE, {"wait_remind_minutes": "off", "wait_remind_since": DAY})
            self.assertEqual(butler_settings.load(state).wait_remind_since, 0.0)

    def test_turning_it_on_starts_its_clock_and_a_change_of_minutes_keeps_it(self):
        off = butler_settings.Settings()
        self.assertEqual(wait_remind.switch(off, 30, DAY), {"wait_remind_minutes": 30, "wait_remind_since": DAY})
        self.assertEqual(wait_remind.switch(ON, 60, DAY), {"wait_remind_minutes": 60})
        self.assertEqual(wait_remind.switch(ON, 0, DAY), {"wait_remind_minutes": 0, "wait_remind_since": 0.0})
        self.assertEqual(wait_remind.switch(ON, 30, DAY), {})


class DueTest(unittest.TestCase):
    def test_a_card_is_due_once_overdue_after_it_was_turned_on(self):
        self.assertTrue(wait_remind.due(card(), ON, DAY))
        self.assertFalse(wait_remind.due(card(shown=DAY - 1700), ON, DAY))  # Not 30 minutes yet.
        # Overdue before it was turned on: one of the old cards, never told of.
        self.assertFalse(wait_remind.due(card(shown=DAY - 3 * 86400), ON, DAY))
        self.assertTrue(wait_remind.due(card(shown=None, created_at=DAY - 1800), ON, DAY))  # A record from before shown_at.
        self.assertFalse(wait_remind.due(card(), butler_settings.Settings(wait_remind_minutes=0), DAY))

    def test_a_card_that_goes_on_by_itself_is_held_or_answered_is_not_due(self):
        stamped = card(**{night.RECORD: {"at": DAY + 300, "wait": 600, "until": DAY + 3600, "mode": "busy"}})
        self.assertIsNotNone(night.plan(stamped))
        self.assertFalse(wait_remind.due(stamped, ON, DAY))
        self.assertFalse(wait_remind.due(card(status="answered"), ON, DAY))
        self.assertFalse(wait_remind.due(card(triage={"state": "held"}), ON, DAY))
        # 「先等我」 drops the stamp: the card is told of like any.
        self.assertTrue(wait_remind.due(card(**{night.HELD: True}), ON, DAY))


class LedgerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)

    def test_a_card_is_claimed_once_and_given_back_only_by_the_claim_that_failed(self):
        self.assertEqual(wait_remind.claim(self.state, ["a", "b"], DAY, ["a", "b"]), ["a", "b"])
        self.assertEqual(wait_remind.claim(self.state, ["a", "b", "c"], DAY + 30, ["a", "b", "c"]), ["c"])
        wait_remind.release(self.state, ["a", "c"], DAY + 30)  # Only c was claimed at DAY + 30.
        told = json.loads(wait_remind.path(self.state).read_text())["told"]
        self.assertEqual(set(told), {"a", "b"})
        self.assertEqual(wait_remind.claim(self.state, ["c"], DAY + 60, ["a", "b", "c"]), ["c"])

    def test_a_card_no_longer_waiting_is_forgotten_after_a_month(self):
        wait_remind.claim(self.state, ["a", "b"], DAY, ["a", "b"])
        later = DAY + wait_remind.KEEP_SECONDS + 1
        self.assertEqual(wait_remind.claim(self.state, ["c"], later, ["b", "c"]), ["c"])
        self.assertEqual(set(json.loads(wait_remind.path(self.state).read_text())["told"]), {"b", "c"})

    def test_an_unreadable_ledger_claims_nothing(self):
        wait_remind.path(self.state).write_text("{not json")
        with self.assertRaises(Exception):
            wait_remind.claim(self.state, ["a"], DAY, ["a"])
        self.assertEqual(wait_remind.path(self.state).read_text(), "{not json")


class WordsTest(unittest.TestCase):
    def test_one_card_links_its_topic_and_more_go_in_one_short_message(self):
        one = wait_remind.Card("a", "t1", "T12", "改登录页", 45 * 60, "https://covey.example/topics/t1")
        self.assertEqual(wait_remind.words([one], 30, "https://covey.example"),
                         "T12「改登录页」的问题卡等你 45 分钟了，还没回。去网页回：https://covey.example/topics/t1")
        self.assertTrue(wait_remind.words([dataclasses.replace(one, url="")], 30).endswith("在原问题卡上回就行。"))
        many = [wait_remind.Card(str(n), f"t{n}", f"T{n}", "很长的话题标题" * 5, 3600) for n in range(7)]
        text = wait_remind.words(many, 30, "https://covey.example")
        self.assertTrue(text.startswith("有 7 张问题卡等你超过 30 分钟还没回：T0「"))
        self.assertIn("…」等了 1 小时", text)
        self.assertIn("；另有 2 张。去网页看：https://covey.example", text)
        self.assertEqual(text.count("等了"), wait_remind.LISTED_MOST)


class TickTest(QuestionFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.state = self.ctx_topic.state_dir
        self.look = SimpleNamespace(state_dir=self.state, profile=None)
        self.watch = WaitRemind(self.app.runtime, self.app.messenger, self.app.voice)
        space = mock.patch.object(self.app.runtime.access, "owner_space", return_value="oc_chat")
        space.start()
        self.addCleanup(space.stop)

    def settings(self, **fields):
        write_json(self.state / butler_settings.FILE, {"quiet_hours": "22:00-09:00", "wait_remind_minutes": 30,
                                                       "wait_remind_since": DAY - 3600, **fields})

    def save(self, token, shown=DAY - 1800, **extra):
        saved = {**self.record, **card(token, shown, topic_id=self.record["topic_id"]), **extra}
        (self.state / "questions" / f"{token}.json").write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        return saved

    def tick(self, now, sent=True):
        with mock.patch.object(self.watch, "send", return_value=sent) as send:
            told = self.watch.tick(self.look, now=now)
        return told, [call.args[1] for call in send.call_args_list]

    def test_off_by_default_sends_nothing(self):
        self.save(self.token)
        self.assertEqual(self.tick(DAY), ([], []))
        self.assertFalse(wait_remind.path(self.state).exists())

    def test_the_cards_one_look_finds_go_in_one_message_and_each_only_once(self):
        self.settings()
        self.save(self.token, DAY - 1800)
        self.save("c" * 16, DAY - 2400)
        self.save("e" * 16, DAY - 600)  # Not 30 minutes yet.
        told, texts = self.tick(DAY)
        self.assertEqual(sorted(told), sorted([self.token, "c" * 16]))
        self.assertEqual(len(texts), 1)
        self.assertTrue(texts[0].startswith("有 2 张问题卡等你超过 30 分钟还没回："), texts[0])
        self.assertLess(texts[0].index("等了 40 分钟"), texts[0].index("等了 30 分钟"))  # The longest waiting first.
        self.assertEqual(self.tick(DAY + 30), ([], []))  # Told of once in its life.
        told, texts = self.tick(DAY + 1200)
        self.assertEqual((told, len(texts)), (["e" * 16], 1))
        self.assertIn("的问题卡等你 30 分钟了，还没回。", texts[0])

    def test_turned_on_the_old_cards_never_come(self):
        self.settings(wait_remind_since=DAY)
        self.save(self.token, DAY - 5 * 86400)  # Waiting for days when it was turned on.
        self.save("c" * 16, DAY - 600)
        self.assertEqual(self.tick(DAY + 60), ([], []))
        told, texts = self.tick(DAY + 1200)
        self.assertEqual((told, len(texts)), (["c" * 16], 1))
        self.assertEqual(self.tick(DAY + 86400), ([], []))

    def test_on_in_a_file_that_does_not_say_since_when_starts_now_and_sends_nothing(self):
        write_json(self.state / butler_settings.FILE, {"wait_remind_minutes": 30})
        self.save(self.token, DAY - 86400)
        self.assertEqual(self.tick(DAY), ([], []))
        self.assertEqual(butler_settings.load(self.state).wait_remind_since, DAY)
        self.assertEqual(self.tick(DAY + 30), ([], []))  # The old card stays untold.

    def test_the_quiet_hours_send_and_record_nothing_and_the_first_look_after_tells_all(self):
        self.settings()
        self.save(self.token, NIGHT - 1800)
        self.save("c" * 16, NIGHT + 3600)
        self.assertEqual(self.tick(NIGHT), ([], []))
        self.assertEqual(self.tick(NIGHT + 3 * 3600), ([], []))
        self.assertFalse(wait_remind.path(self.state).exists())
        told, texts = self.tick(MORNING)
        self.assertEqual((sorted(told), len(texts)), (sorted([self.token, "c" * 16]), 1))

    def test_a_card_that_goes_on_by_itself_or_is_answered_is_not_told_of(self):
        self.settings()
        self.save(self.token, **{night.RECORD: {"at": DAY + 300, "wait": 600, "until": DAY + 3600, "mode": "busy"}})
        self.save("c" * 16, status="answered")
        self.save("e" * 16, question_message_id="")  # Not in front of him yet.
        self.save("f" * 16, display_pending=True)
        self.assertEqual(self.tick(DAY), ([], []))

    def test_a_message_that_failed_is_tried_again_and_one_that_may_have_gone_is_not(self):
        self.settings()
        self.save(self.token)
        self.assertEqual(self.tick(DAY, sent=False), ([], [mock.ANY]))
        self.assertNotIn(self.token, json.loads(wait_remind.path(self.state).read_text())["told"])
        self.assertEqual(self.tick(DAY + 30, sent=None)[0], [])  # No channel: given back too.
        told, texts = self.tick(DAY + 60)
        self.assertEqual((told, len(texts)), ([self.token], 1))
        self.save("c" * 16)
        with mock.patch.object(self.watch, "send", side_effect=TimeoutError) as send:
            self.assertEqual(self.watch.tick(self.look, now=DAY + 90), ["c" * 16])
        send.assert_called_once()
        self.assertEqual(self.tick(DAY + 120), ([], []))  # Never sent twice.

    def test_the_message_goes_to_the_notify_chat_as_a_notice(self):
        self.settings()
        self.save(self.token)
        with mock.patch.object(self.app.runtime.access, "notify_chat", return_value="oc_notify"), \
                mock.patch("covey.app.panels.wait_remind.deliver_system_notice", return_value=("feishu", False)):
            self.assertEqual(self.watch.tick(self.look, now=DAY), [self.token])
        chat, text = self.app.messenger.send_message.call_args.args[1:3]
        self.assertEqual(chat, "oc_notify")
        self.assertIn("的问题卡等你 30 分钟了，还没回。", text)


class WaitRemindSettingsTest(SettingsCase):
    def op(self, **payload):
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value="oc_dm"):
            return self.ops.run({"kind": "settings", "op_id": "op1", "payload": payload})

    def test_the_page_turns_it_on_with_its_clock_changes_its_minutes_and_turns_it_off(self):
        found = self.snap()["config"]["autonomy"]["wait_remind"]
        self.assertEqual((found["kind"], found["current"], found["minutes"], found["editable"]),
                         (settings_rows.WAIT_REMIND, "off", 0, True))
        self.assertEqual([o["value"] for o in found["options"]], ["off", "30", "60", "120"])
        self.assertTrue(found["when"])
        self.assertEqual(self.op(what="row", kind=settings_rows.WAIT_REMIND, option="30")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual(saved.wait_remind_minutes, 30)
        since = saved.wait_remind_since
        self.assertTrue(since)
        self.assertEqual(self.op(what="row", kind=settings_rows.WAIT_REMIND, option="90")[0], "done")
        saved = butler_settings.load(self.ctx.state_dir)
        self.assertEqual((saved.wait_remind_minutes, saved.wait_remind_since), (90, since))
        self.assertEqual(self.snap()["config"]["autonomy"]["wait_remind"]["minutes"], 90)
        for option in ("5", "481", "半小时"):
            with self.subTest(option=option):
                self.assertEqual(self.op(what="row", kind=settings_rows.WAIT_REMIND, option=option)[0], "failed")
        self.assertEqual(self.op(what="row", kind=settings_rows.WAIT_REMIND, option="off")[0], "done")
        written = json.loads((self.ctx.state_dir / butler_settings.FILE).read_text())
        self.assertEqual(written["wait_remind_minutes"], 0)
        self.assertNotIn("wait_remind_since", written)


if __name__ == "__main__":
    unittest.main()
