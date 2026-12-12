"""置顶 on the web workbench (data contract v59): core/topic_pins.py keeps the owner's pinned topics, the page's ``topic_pin``
operation pins and unpins one (app/web/web_ops.py), its item's ``pinned_at`` goes up with the ack (app/web/web_sync.py PATCHES) and in
every build after (app/web/web_collect.py), and a pinned topic stays on the page however long it has been quiet."""
from __future__ import annotations

import datetime
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from covey.app.web.web_sync import WebSync
from covey.core import http_upstream, topic_pins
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

    def test_pins_have_no_count_limit_and_drop_stale_topics_on_write(self):
        topics = [f"{n:02x}" + "e" * 30 for n in range(15)]
        for n, topic in enumerate(topics):
            self.topic(topic)
            self.assertTrue(topic_pins.set_pin(self.state, CHAT, topic, True, now=100.0 + n))
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), topics)
        # One retired and one gone: dropped from the file on the next write.
        self.topic(topics[0], retired="desk")
        (self.state / "topics" / topics[1] / "topic.json").unlink()
        extra = "ff" + "e" * 30
        self.topic(extra)
        self.assertTrue(topic_pins.set_pin(self.state, CHAT, extra, True, now=300.0))
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), [*topics[2:], extra])

    def test_retired_harness_provider_and_unreadable_topics_survive_pin_writes(self):
        from covey.core.state import Unreadable

        h_topic, p_topic, flaky_topic, fresh = "11" + "a" * 30, "22" + "b" * 30, "33" + "c" * 30, "44" + "d" * 30
        self.topic(h_topic, harness_id="neeko", retired="harness")
        self.topic(p_topic, retired="provider")
        self.topic(flaky_topic)
        self.topic(fresh)
        for idx, tid in enumerate((h_topic, p_topic, flaky_topic)):
            self.assertTrue(topic_pins.set_pin(self.state, CHAT, tid, True, now=100.0 + idx))
        self.assertEqual(topic_pins.all_pinned(self.state), {h_topic, p_topic, flaky_topic})

        real_read = topic_pins.read_for_write

        def flaky_read(target, **kwargs):
            if target.parent.name == flaky_topic:
                raise Unreadable("transient NAS error")
            return real_read(target, **kwargs)

        with mock.patch.object(topic_pins, "read_for_write", side_effect=flaky_read):
            self.assertTrue(topic_pins.set_pin(self.state, CHAT, fresh, True, now=200.0))
        self.assertEqual(list(topic_pins.read(self.state, CHAT)), [h_topic, p_topic, flaky_topic, fresh])

        topic_pins.path(self.state).write_text("{corrupt")
        with self.assertRaises(Unreadable):
            topic_pins.all_pinned(self.state, strict=True)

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
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7, retired="desk")
        self.assertEqual(self.pin(7)[0], "failed")
        self.runtime.access.is_owner = lambda open_id: False
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7)
        self.assertEqual(self.pin(8), ("failed", "只有机器人的使用者能置顶话题"))
        self.assertEqual(topic_pins.read(self.state, CHAT), {})

    def test_retired_harness_topic_can_be_pinned(self):
        self.topic()
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="neeko", topic_number=7, retired="harness")
        self.sync.push_once(T0)
        self.assertEqual(self.pin(1), ("done", "已置顶"))
        self.assertIn(TOPIC, topic_pins.read(self.state, CHAT))

    def test_an_archived_pinned_topic_is_built_by_the_full_pass_from_where_its_records_are(self):
        from covey.core import job_archive

        self.topic()
        self.topic(OTHER, number=8, title="归档置顶")
        topic_pins.set_pin(self.state, CHAT, OTHER, True, now=T0)
        path = job_file(self.state, f"k-{OTHER[:4]}")
        old = datetime.datetime.fromtimestamp(T0 - 45 * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        record = {**json.loads(path.read_text()), "updated_at": old, "status": "done"}
        write_private_text(path, json.dumps(record))
        self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(record), lambda _: True))
        self.assertFalse(path.exists())
        again = WebSync(self.runtime, self.env)
        again.client.opener = http_upstream.opener(direct=True)
        for step in range(1, 5):
            again.push_once(T0 + step)
        self.assertIn(OTHER, {item["key"] for item in self.web.items("topic")})
        self.assertFalse(path.exists(), "read in the archive, not moved back (core/jobs.py topic_window)")

    def test_pinning_beyond_ten_succeeds_without_limit(self):
        topics = [f"{n:02x}" + "f" * 30 for n in range(12)]
        for n, topic in enumerate(topics):
            write_topic(self.state, topic_id=topic, chat_id=CHAT, harness_id="claude", topic_number=20 + n)
            topic_pins.set_pin(self.state, CHAT, topic, True, now=100.0 + n)
        self.topic()
        self.assertEqual(self.pin(1), ("done", "已置顶"))
        self.assertIn(TOPIC, topic_pins.read(self.state, CHAT))
        self.assertEqual(len(topic_pins.read(self.state, CHAT)), 13)
        self.assertEqual(self.last()["pinned_at"], topic_pins.read(self.state, CHAT)[TOPIC])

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
        self.assertFalse(any(row.get("type") == "topic" and row.get("key") == OTHER for row in deleted), deleted)
        # Unpinned, the next process's pass deletes it as any other month-old topic.
        topic_pins.set_pin(self.state, CHAT, OTHER, False, now=T0)
        third = WebSync(self.runtime, self.env)
        third.client.opener = http_upstream.opener(direct=True)
        for step in range(4, 7):
            third.push_once(T0 + step)
        deleted = [row for batch in self.web.upserts for row in batch["deleted"]]
        self.assertTrue(any(row.get("type") == "topic" and row.get("key") == OTHER and row.get("ver", 0) > 0 for row in deleted), deleted)

    def test_the_page_is_told_it_can_pin(self):
        from covey.app.web.web_settings import page_ops
        self.assertIn("topic_pin", page_ops(self.state))



class RenameTest(WebCase):
    """改名 (v60): core/topics.py set_topic_title, the page's ``topic_rename``, the butler's topic_rename."""

    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"

    def rename(self, seq, title, topic=TOPIC):
        self.web.op("topic_rename", seq, f"op-r{seq}", topic, title=title)
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def last(self, topic=TOPIC):
        return next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == topic)

    def test_a_name_is_every_title_and_an_empty_one_gives_back_its_own(self):
        from covey.core import topics
        self.topic(title="整理账单")
        self.assertEqual(topics.topic_title(self.state, TOPIC), "整理账单")
        self.assertTrue(topics.set_topic_title(self.state, TOPIC, "  月底   对账  "))
        self.assertEqual(topics.topic_title(self.state, TOPIC), "月底 对账")
        self.assertEqual(topics.label_title(self.state, TOPIC)[1], "月底 对账")
        self.assertFalse(topics.set_topic_title(self.state, TOPIC, "月底 对账"))
        self.assertTrue(topics.set_topic_title(self.state, TOPIC, ""))
        self.assertEqual(topics.topic_title(self.state, TOPIC), "整理账单")
        self.assertEqual(topics.custom_title(self.state, TOPIC), "")
        self.assertTrue(topics.set_topic_title(self.state, TOPIC, "长" * 60))
        self.assertEqual(len(topics.topic_title(self.state, TOPIC)), topics.TITLE_CHARS)
        with self.assertRaises(FileNotFoundError):
            topics.set_topic_title(self.state, OTHER, "没有这个话题")

    def test_the_page_renames_and_the_item_says_so_with_the_ack(self):
        self.topic(title="整理账单")
        self.sync.push_once(T0)
        self.assertEqual((self.last()["title"], "title_custom" in self.last()), ("整理账单", False))
        self.assertEqual(self.rename(1, "月底对账"), ("done", "已改名：月底对账"))
        self.assertEqual((self.last()["title"], self.last().get("title_custom")), ("月底对账", True))  # With the ack.
        self.sync.push_once(T0 + 1)
        self.assertEqual((self.last()["title"], self.last().get("title_custom")), ("月底对账", True))
        self.assertEqual(self.rename(2, "月底对账"), ("done", "名字没变"))
        self.assertEqual(self.rename(3, ""), ("done", "已恢复成自动的标题"))
        self.assertEqual((self.last()["title"], "title_custom" in self.last()), ("整理账单", False))
        self.assertEqual(self.rename(4, "长" * 41)[0], "failed")
        self.assertEqual(self.rename(5, "x", topic=BUTLER)[0], "failed")
        self.assertEqual(self.rename(6, "x", topic=LEAD)[0], "failed")
        self.runtime.access.is_owner = lambda open_id: False
        self.assertEqual(self.rename(7, "别人改"), ("failed", "只有机器人的使用者能给话题改名"))

    def test_the_butler_renames_as_the_page_does(self):
        from covey.app.butler import butler_tools
        from covey.core import topics
        self.topic(title="整理账单")
        env = SimpleNamespace(state_dir=self.state, chat=lambda: CHAT)
        request = SimpleNamespace(args={"topic": "T7", "title": "月底对账"})
        with mock.patch.object(butler_tools, "resolve", return_value=(TOPIC, None)), \
                mock.patch.object(butler_tools, "label", return_value="T7"):
            ok = butler_tools.topic_rename(env, request)
            self.assertTrue(ok["ok"] if isinstance(ok, dict) else ok)
            self.assertEqual(topics.topic_title(self.state, TOPIC), "月底对账")
            request.args["title"] = ""
            butler_tools.topic_rename(env, request)
        self.assertEqual(topics.topic_title(self.state, TOPIC), "整理账单")

    def test_the_page_is_told_it_can_rename(self):
        from covey.app.web.web_settings import page_ops
        self.assertIn("topic_rename", page_ops(self.state))


class TopicMoveAndProjectRenameTest(WebCase):
    """跨专项移动话题归属与专项改名 (v66): core/projects.py set_name, app/project/project_members.py move_topic,
    app/web/web_ops.py topic_move & project_rename, and K5 ack push."""

    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        from covey.core import projects
        self.p1 = projects.new_record(chat_id=CHAT, name="专项甲", project_id="proj0001aaaa")
        self.p2 = projects.new_record(chat_id=CHAT, name="专项乙", project_id="proj0002bbbb")
        self.p_done = projects.new_record(chat_id=CHAT, name="已结专项", project_id="proj0003cccc")
        self.p_done["state"] = projects.DONE
        self.p_cancel = projects.new_record(chat_id=CHAT, name="已消专项", project_id="proj0004dddd")
        self.p_cancel["state"] = projects.CANCELLED
        for rec in (self.p1, self.p2, self.p_done, self.p_cancel):
            projects.create(self.state, rec)

    def send_op(self, kind, seq, *, topic_key="", project_key="", payload=None):
        self.web.outbox.append({
            "seq": seq, "op_id": f"op-v66-{seq}", "kind": kind,
            "topic_key": topic_key, "project_key": project_key, "payload": payload or {},
        })
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def last_item(self, typ, key):
        return next(item["data"] for item in reversed(self.web.items(typ)) if item["key"] == key)

    def test_topic_move_join_transfer_leave_and_refusals(self):
        from covey.core import project_proposals, projects
        self.topic(title="待移动话题")
        self.sync.push_once(T0)
        self.assertFalse(self.last_item("topic", TOPIC).get("project_key"))

        # 独立话题 -> 专项甲
        self.assertEqual(self.send_op("topic_move", 1, topic_key=TOPIC, payload={"project_key": self.p1["id"]}),
                         ("done", "已归入专项「专项甲」"))
        self.assertEqual(self.last_item("topic", TOPIC).get("project_key"), self.p1["id"])
        self.assertIn(TOPIC, projects.read_record(self.state, self.p1["id"])["threads"])

        # 幂等：已在专项甲再拖入专项甲
        self.assertEqual(self.send_op("topic_move", 2, topic_key=TOPIC, payload={"project_key": self.p1["id"]}), ("done", "归属没变"))

        # 跨专项：专项甲 -> 专项乙
        self.assertEqual(self.send_op("topic_move", 3, topic_key=TOPIC, payload={"project_key": self.p2["id"]}),
                         ("done", "已归入专项「专项乙」"))
        self.assertEqual(self.last_item("topic", TOPIC).get("project_key"), self.p2["id"])
        self.assertNotIn(TOPIC, projects.read_record(self.state, self.p1["id"])["threads"])
        self.assertIn(TOPIC, projects.read_record(self.state, self.p2["id"])["threads"])

        # 移出为独立话题，并写 never_auto 防止整理专项自动吸回
        self.assertEqual(self.send_op("topic_move", 4, topic_key=TOPIC, payload={"project_key": None}), ("done", "已移出专项"))
        self.assertFalse(self.last_item("topic", TOPIC).get("project_key"))
        self.assertNotIn(TOPIC, projects.read_record(self.state, self.p2["id"])["threads"])
        self.assertTrue(project_proposals.never_auto(self.state, TOPIC))

        # 再次手动归入专项甲应清除 never_auto
        self.assertEqual(self.send_op("topic_move", 5, topic_key=TOPIC, payload={"project_key": self.p1["id"]})[0], "done")
        self.assertFalse(project_proposals.never_auto(self.state, TOPIC))

        # 拒绝场景：已结束目标专项、管家、负责人、非所有者
        self.assertEqual(self.send_op("topic_move", 6, topic_key=TOPIC, payload={"project_key": self.p_done["id"]})[0], "failed")
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, self.p1["id"])  # 拒绝后原归属未丢
        self.assertEqual(self.send_op("topic_move", 7, topic_key=BUTLER, payload={"project_key": self.p2["id"]})[0], "failed")
        write_topic(self.state, topic_id=self.p1["lead_topic_id"], chat_id=CHAT, title="负责人")
        self.assertEqual(self.send_op("topic_move", 8, topic_key=self.p1["lead_topic_id"], payload={"project_key": self.p2["id"]})[0], "failed")
        self.runtime.access.is_owner = lambda open_id: False
        self.assertEqual(self.send_op("topic_move", 9, topic_key=TOPIC, payload={"project_key": None})[0], "failed")

    def test_project_rename_owner_flag_and_refusals(self):
        from covey.core import projects
        self.sync.push_once(T0)
        before_ts = projects.read_record(self.state, self.p1["id"])["updated_at"]

        self.assertEqual(self.send_op("project_rename", 10, project_key=self.p1["id"], payload={"title": "  新专项   名称  "}),
                         ("done", "已改名：新专项 名称"))
        rec = projects.read_record(self.state, self.p1["id"])
        self.assertEqual(rec["name"], "新专项 名称")
        self.assertEqual(rec["name_by"], "owner")
        self.assertEqual(rec["updated_at"], before_ts)
        self.assertEqual(self.last_item("project", self.p1["id"])["title"], "新专项 名称")

        # 幂等与拒绝：空名、超长、已取消专项、非所有者
        self.assertEqual(self.send_op("project_rename", 11, project_key=self.p1["id"], payload={"title": "新专项 名称"}), ("done", "名字没变"))
        self.assertEqual(self.send_op("project_rename", 12, project_key=self.p1["id"], payload={"title": "   "})[0], "failed")
        self.assertEqual(self.send_op("project_rename", 13, project_key=self.p1["id"], payload={"title": "长" * (projects.NAME_CHARS + 1)})[0], "failed")
        self.assertEqual(self.send_op("project_rename", 14, project_key=self.p_cancel["id"], payload={"title": "不能改"})[0], "failed")
        self.runtime.access.is_owner = lambda open_id: False
        self.assertEqual(self.send_op("project_rename", 15, project_key=self.p1["id"], payload={"title": "别人改"})[0], "failed")

    def test_page_ops_exposes_v66_ops_only_when_projects_enabled(self):
        from covey.app.web.web_settings import page_ops
        self.assertIn("topic_move", page_ops(self.state))
        self.assertIn("project_rename", page_ops(self.state))
        self.assertIn("project_avatar", page_ops(self.state))
        with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "0"}):
            self.assertNotIn("topic_move", page_ops(self.state))
            self.assertNotIn("project_rename", page_ops(self.state))
            self.assertNotIn("project_avatar", page_ops(self.state))

    def test_project_avatar_change_and_active_collision_avoidance(self):
        from covey.core import avatars, projects
        self.sync.push_once(T0)
        initial = self.last_item("project", self.p1["id"]).get("avatar")
        self.assertIn(initial, avatars.POOL)
        target = next(name for name in avatars.POOL if name != initial)

        # 手动换头像：写入 avatars.json 并随 K5 ack 推到网页
        self.assertEqual(self.send_op("project_avatar", 20, project_key=self.p1["id"], payload={"avatar": target}),
                         ("done", "已更换专项头像"))
        self.assertEqual(avatars.lead_name(self.state, CHAT, self.p1["id"]), target)
        self.assertEqual(self.last_item("project", self.p1["id"]).get("avatar"), target)
        # 幂等 + 拒绝非法头像名、已取消专项、非所有者
        self.assertEqual(self.send_op("project_avatar", 21, project_key=self.p1["id"], payload={"avatar": target})[0], "done")
        self.assertEqual(self.send_op("project_avatar", 22, project_key=self.p1["id"], payload={"avatar": "not-in-pool"})[0], "failed")
        self.assertEqual(self.send_op("project_avatar", 23, project_key=self.p_cancel["id"], payload={"avatar": target})[0], "failed")
        self.runtime.access.is_owner = lambda open_id: False
        self.assertEqual(self.send_op("project_avatar", 24, project_key=self.p1["id"], payload={"avatar": initial})[0], "failed")

        # 超过 20 个已结束历史专项占满池子时，新活跃专项仍应避开当前进行中专项已在用的头像
        for i in range(len(avatars.POOL)):
            old_rec = projects.new_record(chat_id=CHAT, name=f"旧专项{i}", project_id=f"pold{i:04d}")
            old_rec["state"] = projects.DONE
            projects.create(self.state, old_rec)
            avatars.lead_name(self.state, CHAT, old_rec["id"])
        active_taken = {
            avatars.lead_name(self.state, CHAT, self.p1["id"]),
            avatars.lead_name(self.state, CHAT, self.p2["id"]),
        }
        fresh_avatars = []
        for i in range(10):
            rec = projects.new_record(chat_id=CHAT, name=f"新活跃{i}", project_id=f"pnew{i:04d}")
            projects.create(self.state, rec)
            picked = avatars.lead_name(self.state, CHAT, rec["id"])
            self.assertNotIn(picked, active_taken)
            active_taken.add(picked)
            fresh_avatars.append(picked)
        self.assertEqual(len(fresh_avatars), len(set(fresh_avatars)))
