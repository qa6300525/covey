"""置顶 on the web workbench (data contract v59): core/topic_pins.py keeps the owner's pinned topics, the page's ``topic_pin``
operation pins and unpins one (app/web_ops.py), its item's ``pinned_at`` goes up with the ack (app/web_sync.py PATCHES) and in
every build after (app/web_collect.py), and a pinned topic stays on the page however long it has been quiet."""
from __future__ import annotations

import datetime
import json
import unittest

from covey.app import web_settings as web_settings_mod
from covey.app.web_sync import WebSync
from covey.core import http_upstream, topic_pins, web_sync
from covey.core.jobs import job_file
from covey.core.state import write_private_text
from support.records import state_dir, write_topic

from test_project_lead import LEAD
from test_web_sync import BUTLER, CHAT, OTHER, T0, TOPIC, WebCase


class StoreTest(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)

    def topic(self, topic, chat=CHAT, **fields):
        write_topic(self.state, topic_id=topic, chat_id=chat, **fields)

    def test_pins_keep_the_order_they_were_pinned_in_and_an_unpin_brought_back_keeps_its_place(self):
        a, b, c = "a" * 32, "b" * 32, "c" * 32
        for topic in (a, b, c):
            self.topic(topic)
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, b, True, now=100.0))
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, a, True, now=200.0))
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, c, True, now=300.0))
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), [b, a, c])
        self.assertFalse(topic_pins.set_pin(self.state, CHAT, a, True, now=400.0))  # Pinned already: its place stays.
        self.assertEqual(topic_pins.read(self.state, CHAT)[a], 200.0)
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, a, False, now=500.0))
        self.assertFalse(topic_pins.set_pin(self.state, CHAT, a, False, now=500.0))
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), [b, c])
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, a, True, at=200.0, now=600.0))  # 撤销: back where it was.
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), [b, a, c])

    def test_an_at_ahead_of_the_clock_or_not_a_time_is_now(self):
        self.topic(TOPIC)
        topic_pins.set_pin(self.state, CHAT, TOPIC, True, at=10_000.0, now=100.0)
        self.assertEqual(topic_pins.read(self.state, CHAT)[TOPIC], 100.0)
        topic_pins.set_pin(self.state, CHAT, TOPIC, False, now=100.0)
        for wrong in (True, "50", float("nan"), -1):
            topic_pins.set_pin(self.state, CHAT, TOPIC, True, at=wrong, now=200.0)
            self.assertEqual(topic_pins.read(self.state, CHAT)[TOPIC], 200.0)
            topic_pins.set_pin(self.state, CHAT, TOPIC, False, now=200.0)

    def test_at_most_limit_a_chat_counting_only_the_live_ones(self):
        topics = [f"{n:02x}" + "e" * 30 for n in range(topic_pins.LIMIT + 1)]
        for n, topic in enumerate(topics[:-1]):
            self.topic(topic)
            topic_pins.set_pin(self.state, CHAT, topic, True, now=100.0 + n)
        self.topic(topics[-1])
        with self.assertRaisesRegex(ValueError, "最多置顶"):
            topic_pins.set_pin(self.state, CHAT, topics[-1], True, now=200.0)
        self.assertNotIn(topics[-1], topic_pins.read(self.state, CHAT))
        # One retired and one gone: they make room, and are dropped from the file.
        self.topic(topics[0], retired="desk")
        (self.state / "topics" / topics[1] / "topic.json").unlink()
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, topics[-1], True, now=300.0))
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), topics[2:])

    def test_each_chat_has_its_own_and_a_file_that_cannot_be_read_has_none(self):
        self.topic(TOPIC)
        self.topic(OTHER, chat="oc_other")
        topic_pins.set_pin(self.state, CHAT, TOPIC, True, now=100.0)
        topic_pins.set_pin(self.state, "oc_other", OTHER, True, now=100.0)
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), [TOPIC])
        self.assertEqual(list(topic_pins.read(self.state, "oc_other")), [OTHER])
        topic_pins.set_pin(self.state, CHAT, TOPIC, False, now=200.0)
        record = json.loads(topic_pins.path(self.state).read_text())
        self.assertEqual(list(record["chats"]), ["oc_other"])  # A chat with none left is not kept.
        topic_pins.path(self.state).write_text("{not json")
        self.assertEqual(topic_pins.read(self.state, CHAT), {})
        with self.assertRaisesRegex(ValueError, "读不出来"):  # Not written over with only this pin.
            topic_pins.set_pin(self.state, CHAT, TOPIC, True, now=300.0)
        self.assertEqual(topic_pins.path(self.state).read_text(), "{not json")
        self.assertEqual(topic_pins.read(self.state, ""), {})


class PinOpTest(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"

    def pin(self, seq, pinned=True, topic=TOPIC, **extra):
        self.web.op("topic_pin", seq, f"op-p{seq}", topic, pinned=pinned, **extra)
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def last(self, topic=TOPIC):
        return next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == topic)

    def test_a_pin_goes_up_with_its_ack_and_an_unpin_takes_it_off(self):
        self.topic()
        self.sync.push_once(T0)
        self.assertNotIn("pinned_at", self.last())
        self.assertEqual(self.pin(1), ("done", "已置顶"))
        at = topic_pins.read(self.state, CHAT)[TOPIC]
        self.assertEqual(self.last()["pinned_at"], at)  # Before any push: it went with the ack.
        self.sync.push_once(T0 + 1)
        self.assertEqual(self.last()["pinned_at"], at)  # The build after says the same.
        self.assertEqual(self.pin(2), ("done", "已经置顶了"))
        self.assertEqual(self.pin(3, pinned=False), ("done", "已取消置顶"))
        self.assertNotIn("pinned_at", self.last())
        self.sync.push_once(T0 + 2)
        self.assertNotIn("pinned_at", self.last())
        self.assertEqual(self.pin(4, pinned=False), ("done", "本来就没置顶"))
        self.assertEqual(self.pin(5, at=at), ("done", "已置顶"))
        self.assertEqual(self.last()["pinned_at"], at)

    def test_what_cannot_be_pinned_fails_and_writes_nothing(self):
        self.topic()
        self.butler_topic()
        write_topic(self.state, topic_id=OTHER, chat_id="oc_other", harness_id="claude", topic_number=8)
        self.assertEqual(self.pin(1, topic=BUTLER)[0], "failed")
        self.assertEqual(self.pin(2, topic=LEAD)[0], "failed")  # A project's lead (WebCase's project, test_project_lead).
        self.assertEqual(self.pin(3, topic=OTHER)[0], "failed")
        self.assertEqual(self.pin(4, topic="nothex")[0], "failed")
        self.web.op("topic_pin", 5, "op-p5", TOPIC, pinned="yes")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, proxy={"name": "张三"})
        self.assertEqual(self.pin(6)[0], "failed")
        self.runtime.access.is_owner = lambda open_id: False
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7)
        self.assertEqual(self.pin(7), ("failed", "只有主人能置顶话题"))
        self.assertEqual(topic_pins.read(self.state, CHAT), {})

    def test_the_eleventh_fails_with_what_to_do(self):
        topics = [f"{n:02x}" + "f" * 30 for n in range(topic_pins.LIMIT)]
        for n, topic in enumerate(topics):
            write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="claude", topic_number=20 + n)
            topic_pins.set_pin(self.state, CHAT, topic, True, now=100.0 + n)
        self.topic()
        self.assertEqual(self.pin(1), ("failed", topic_pins.FULL))

    def test_a_pinned_topic_stays_on_the_page_however_long_it_has_been_quiet(self):
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        topic_pins.set_pin(self.state, CHAT, OTHER, True, now=T0)
        self.sync.push_once(T0)
        self.assertIn(OTHER, {item["key"] for item in self.web.items("topic")})
        path = job_file(self.state, f"k-{OTHER[:4]}")  # Its only task last moved before the TOPIC_DAYS window.
        old = datetime.datetime.fromtimestamp(T0 - 31 * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        write_private_text(path, json.dumps({**json.loads(path.read_text()), "updated_at": old}))
        again = WebSync(self.runtime, self.env)
        again.client.opener = http_upstream.opener(direct=True)
        for step in range(1, 4):
            again.push_once(T0 + step)
        deleted = [row for batch in self.web.upserts for row in batch["deleted"]]
        self.assertNotIn({"type": "topic", "key": OTHER}, deleted)
        # Unpinned, the next process's pass deletes it as any other month-old topic.
        topic_pins.set_pin(self.state, CHAT, OTHER, False, now=T0)
        third = WebSync(self.runtime, self.env)
        third.client.opener = http_upstream.opener(direct=True)
        for step in range(4, 7):
            third.push_once(T0 + step)
        deleted = [row for batch in self.web.upserts for row in batch["deleted"]]
        self.assertIn({"type": "topic", "key": OTHER}, deleted)

    def test_the_page_is_told_it_can_pin(self):
        self.assertIn("topic_pin", web_sync.KINDS)
        if hasattr(web_settings_mod, "page_ops"):
            self.assertIn("topic_pin", web_settings_mod.page_ops(self.state))
        else:
            self.assertIn("topic_pin", web_settings_mod.web_sync.KINDS)
