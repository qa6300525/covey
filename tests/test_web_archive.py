"""历史话题目录与取回 (data contract v68): the topics a full pass leaves off the page (older than TOPIC_DAYS) go up as the settings item
``topic_archive`` to a page that says v68 or newer (app/web/web_sync.py push_archive), for its search; the page's ``topic_fetch``
operation brings one back (app/web/web_ops.py, core/web_sync.py fetch) and it stays on the page FETCH_DAYS as a pinned one does."""
from __future__ import annotations

import datetime
import json
from unittest import mock

from covey.app.web.web_sync import WebSync
from covey.core import http_upstream, topic_gist, web_sync
from covey.core.jobs import job_file
from covey.core.maintenance import maintain
from covey.core.state import write_private_text
from support.records import write_topic

from test_project_lead import LEAD
from test_web_sync import BUTLER, CHAT, OTHER, T0, TOPIC, WebCase


class ArchiveTest(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"

    def age(self, topic, days=31):
        """The topic's only task last moved ``days`` before T0: out of the TOPIC_DAYS window."""
        path = job_file(self.state, f"k-{topic[:4]}")
        old = datetime.datetime.fromtimestamp(T0 - days * 86400, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        write_private_text(path, json.dumps({**json.loads(path.read_text()), "updated_at": old}))

    def fresh(self):
        sync = WebSync(self.runtime, self.env)
        sync.client.opener = http_upstream.opener(direct=True)
        return sync

    def archive(self):
        rows = [item["data"] for item in self.web.items("settings") if item["key"] == web_sync.ARCHIVE_KEY]
        return rows[-1] if rows else None

    def deleted(self):
        return [{"type": row["type"], "key": row["key"]} for batch in self.web.upserts for row in batch["deleted"]]

    def fetch(self, seq, topic=OTHER):
        self.web.op("topic_fetch", seq, f"op-f{seq}", topic)
        self.assertEqual(self.sync.inbox_once(), 1)
        return self.web.acks[-1]["state"], self.web.acks[-1]["message"]

    def test_the_old_topics_go_up_as_the_archive_to_a_new_enough_page_only(self):
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        topic_gist.save(self.state, OTHER, {"essence": "核对上月账目" + "账" * 100, "goal": "对上"})
        self.sync.push_once(T0)
        self.age(OTHER)
        self.web.contract = 66
        self.sync = self.fresh()
        for step in range(1, 4):
            self.sync.push_once(T0 + step)
        self.assertIsNone(self.archive(), "a v66 page refuses the key: nothing sent")
        self.assertIn({"type": "topic", "key": OTHER}, self.deleted())
        self.web.contract = web_sync.ARCHIVE_FROM
        self.sync = self.fresh()
        for step in range(4, 7):
            self.sync.push_once(T0 + step)
        found = self.archive()
        self.assertEqual(found["cut"], 0)
        row = found["topics"][0]
        self.assertEqual((row["key"], row["number"], row["title"], row["project"]), (OTHER, 8, "对账", ""))
        self.assertEqual(len(row["essence"]), 80)
        self.assertTrue(row["essence"].startswith("核对上月账目") and row["essence"].endswith("…"))
        self.assertEqual([each["key"] for each in found["topics"]], [OTHER], "the recent topic is on the page, not in the archive")
        pushed = len([item for item in self.web.items("settings") if item["key"] == web_sync.ARCHIVE_KEY])
        for step in range(7, 10):
            self.sync.push_once(T0 + step)
        self.assertEqual(len([item for item in self.web.items("settings") if item["key"] == web_sync.ARCHIVE_KEY]), pushed,
                         "nothing moved: not pushed again")

    def test_a_fetched_topic_comes_back_and_stays_however_long_it_has_been_quiet(self):
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        self.sync.push_once(T0)
        self.age(OTHER)
        self.web.contract = web_sync.ARCHIVE_FROM
        self.sync = self.fresh()
        for step in range(1, 4):
            self.sync.push_once(T0 + step)
        self.assertIn({"type": "topic", "key": OTHER}, self.deleted())
        self.assertEqual(self.fetch(1), ("done", "已取回网页，稍等就能看到它的对话"))
        self.assertIn(OTHER, web_sync.fetched(self.state, T0 + 10))
        self.sync.touch_once(T0 + 10)
        self.assertEqual(self.web.items("topic")[-1]["key"], OTHER, "built and pushed by the op's touch")
        self.assertEqual(self.fetch(2), ("done", "已经取回过了，正在刷新它的对话"))
        before = len(self.deleted())
        again = self.fresh()
        for step in range(11, 15):
            again.push_once(T0 + step)
        self.assertNotIn({"type": "topic", "key": OTHER}, self.deleted()[before:], "kept on the page as a pinned topic is")
        self.assertNotIn(OTHER, [row["key"] for row in self.archive()["topics"]])
        # FETCH_DAYS later it is an old topic again: the next process's pass deletes it.
        with mock.patch("covey.app.web.web_collect.time.time", return_value=T0 + (web_sync.FETCH_DAYS + 1) * 86400):
            third = self.fresh()
            for step in range(15, 19):
                third.push_once(T0 + step)
        self.assertIn({"type": "topic", "key": OTHER}, self.deleted()[before:])

    def test_a_topic_whose_records_all_went_to_the_archive_comes_back_with_its_turns(self):
        """Quiet a month, its records all went to jobs/archive/ (core/job_archive.py): the op's touch built nothing from jobs/, and the
        page waited on 正在载入. 取回 builds it from the archive, where its records stay (core/jobs.py topic_window), and so does
        the next process's pass while it stays fetched."""
        from covey.core import job_archive
        from covey.core.jobs import read_job_record

        self.topic()
        self.topic(OTHER, number=8, title="对账")
        self.sync.push_once(T0)
        self.age(OTHER)
        path = job_file(self.state, f"k-{OTHER[:4]}")
        self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda current: True))
        self.web.contract = web_sync.ARCHIVE_FROM
        self.sync = self.fresh()
        for step in range(1, 4):
            self.sync.push_once(T0 + step)
        self.assertIn({"type": "topic", "key": OTHER}, self.deleted())
        before = len(self.web.items("topic"))
        self.assertEqual(self.fetch(1), ("done", "已取回网页，稍等就能看到它的对话"))
        self.sync.touch_once(T0 + 10)
        built = [item for item in self.web.items("topic")[before:] if item["key"] == OTHER]
        self.assertTrue(built, "built and pushed by the op's touch")
        plan = maintain(self.state, apply=True, idle=lambda: True, backup=False)
        self.assertEqual(plan["archive_jobs"], [])
        again = self.fresh()
        before = len(self.web.items("topic"))
        for step in range(11, 15):
            again.push_once(T0 + step)
        built = [item for item in self.web.items("topic")[before:] if item["key"] == OTHER]
        self.assertTrue(built, "read where it is and built by the pass")
        self.assertEqual(job_archive.archived_count(self.state), 1, "nothing moved back for the page")

    def test_a_topic_back_after_a_month_draws_its_earlier_turns_with_their_records_from_the_archive(self):
        """Its new turn's record is in jobs/, the turns before in jobs/archive/: the page draws those with their records (task
        number, status), read where they are (core/jobs.py topic_window), none moved back for it."""
        from covey.core import job_archive
        from covey.core.history_storage import append_history
        from covey.core.jobs import read_job_record

        self.topic(OTHER, number=8, title="对账", lines=(("user", "先对一下"),))
        append_history(self.state / "topics" / OTHER / "history.jsonl", "assistant", "对完了", {"job_id": 8})
        self.age(OTHER, days=40)
        path = job_file(self.state, f"k-{OTHER[:4]}")
        self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)), lambda _: True))
        # Written as is, not through upsert_job_record: what the page reads, not what a write of it would move back.
        write_private_text(job_file(self.state, "k-new"), json.dumps({"key": "k-new", "topic_id": OTHER, "chat_id": CHAT, "job_id": 12,
                                                                      "status": "running", "model": "opus"}))
        append_history(self.state / "topics" / OTHER / "history.jsonl", "user", "再对一次", {"message_id": "m-again"})
        self.sync = self.fresh()
        self.sync.push_once(T0)
        turns = {each["key"]: each["data"] for each in self.web.items("turn") if each["key"].startswith(OTHER)}
        earlier = turns[f"{OTHER}:2"]
        self.assertEqual((str(earlier.get("job_id")), earlier.get("status")), ("8", "done"), earlier)
        self.assertEqual(job_archive.archived_count(self.state), 1)

    def test_a_topic_whose_records_all_went_to_the_archive_is_listed(self):
        """Quiet a month, its records all went to jobs/archive/: no reading of jobs/ has it, and the 历史话题目录 listed only the quiet
        topics still in jobs/ (12-12: 355 of the 371 topics left off the page were missing), so the page could neither find it
        nor 取回 it. It is listed from the archive's manifests; one of another chat archived the same is not."""
        from covey.core import job_archive
        from covey.core.jobs import read_job_record
        from support.records import write_job, write_topic

        stranger = "f" * 32
        write_topic(self.state, topic_id=stranger, chat_id="oc_stranger", harness_id="claude", topic_number=9, origin={"title": "别处"})
        write_job(self.state, "k-ffff", topic_id=stranger, chat_id="oc_stranger", job_id=9, status="done")
        self.topic()
        self.topic(OTHER, number=8, title="对账")
        self.sync.push_once(T0)
        self.age(OTHER)
        for key in (f"k-{OTHER[:4]}", "k-ffff"):
            path = job_file(self.state, key)
            self.assertTrue(job_archive.archive_one(self.state, path.name, job_archive.month_of(read_job_record(path)),
                                                    lambda current: True))
        self.web.contract = web_sync.ARCHIVE_FROM
        self.sync = self.fresh()
        for step in range(1, 4):
            self.sync.push_once(T0 + step)
        rows = self.archive()["topics"]
        self.assertEqual([(row["key"], row["number"], row["title"]) for row in rows], [(OTHER, 8, "对账")])
        self.assertEqual(rows[0]["at"], int(T0) - 31 * 86400, "its last change, as the manifest kept it (whole seconds)")

    def test_what_cannot_be_fetched_fails_and_writes_nothing(self):
        self.topic()
        write_topic(self.state, topic_id=OTHER, chat_id="oc_other", harness_id="claude", topic_number=8)
        self.assertEqual(self.fetch(1, topic=OTHER)[0], "failed")
        self.assertEqual(self.fetch(2, topic="nothex")[0], "failed")
        write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude", topic_number=8, proxy={"name": "张三"})
        self.assertEqual(self.fetch(3, topic=OTHER), ("failed", "代答的话题不在网页上"))
        self.runtime.access.is_owner = lambda open_id: False
        self.assertEqual(self.fetch(4, topic=TOPIC), ("failed", "只有机器人的使用者能取回话题"))
        self.assertEqual(web_sync.fetched(self.state, T0), {})

    def test_the_page_is_told_it_can_fetch_and_the_fetched_file_forgets_old_ones(self):
        from covey.app.web.web_settings import page_ops
        self.assertIn("topic_fetch", page_ops(self.state))
        self.assertTrue(web_sync.fetch(self.state, "a" * 32, 1000.0))
        self.assertFalse(web_sync.fetch(self.state, "a" * 32, 2000.0))
        self.assertTrue(web_sync.fetch(self.state, "b" * 32, 1000.0 + web_sync.FETCH_DAYS * 86400 + 10))
        self.assertEqual(sorted(web_sync.fetched(self.state, 1000.0 + web_sync.FETCH_DAYS * 86400 + 10)), ["a" * 32, "b" * 32])
        self.assertEqual(list(web_sync.fetched(self.state, 2000.0 + web_sync.FETCH_DAYS * 86400 + 1)), ["b" * 32])
        write_private_text(web_sync.fetched_path(self.state), "[1, 2]")
        self.assertEqual(web_sync.fetched(self.state, 0), {})

    def test_the_butler_and_a_lead_in_the_archive(self):
        """The butler's conversation is never in the archive; a quiet project's lead is, named after its project."""
        self.butler_topic()
        self.topic()
        self.web.contract = web_sync.ARCHIVE_FROM
        self.sync = self.fresh()
        self.sync.push_once(T0)  # The page says its contract in its answers.
        archived = {BUTLER: T0 - 40 * 86400, LEAD: T0 - 35 * 86400}
        self.assertEqual(self.sync.push_archive(CHAT, archived), 1)
        rows = self.archive()["topics"]
        self.assertEqual([row["key"] for row in rows], [LEAD])
        self.assertTrue(rows[0]["title"].endswith(" · 负责人"), rows[0]["title"])
        self.assertEqual(self.sync.push_archive(CHAT, archived), 0, "the same: not built again")
