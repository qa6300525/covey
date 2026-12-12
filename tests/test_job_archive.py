"""按月归档 (core/job_archive.py, COVEY_ARCHIVE_DAYS): which records go, how they go and come back, and every reader that
still finds them (T1138)."""
from __future__ import annotations

import json
import time
import unittest
from datetime import datetime, timezone
from unittest import mock

from support.records import state_dir

from covey.core import job_archive
from covey.core.jobs import (find_job_record, job_file, max_job_id, read_job_record, slim_finished_job_record,
                             update_job_record_if, upsert_job_record)
from covey.core.maintenance import dry_run_report, maintain
from covey.core.state import write_private_text
from covey.core.store import JsonDirectoryStore, directory_store
from covey.core.trace_store import has_trace, load_trace, save_trace, trace_path

DAY = 86400
NOW = time.time()


def iso(at):
    return datetime.fromtimestamp(at, timezone.utc).isoformat().replace("+00:00", "Z")


class ArchiveCase(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        (self.state / "jobs").mkdir()

    def job(self, key, number, *, topic="t-old", age=40, status="done", **fields):
        record = {"key": key, "job_id": number, "topic_id": topic, "chat_id": "chat", "status": status,
                  "updated_at": iso(NOW - age * DAY), **fields}
        write_private_text(job_file(self.state, key), json.dumps(record))
        return record

    def trace(self, key):
        path = trace_path(self.state, key)
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps({"v": 1, "full": True, "set": [[["f", "title"], "旧任务"]]}) + "\n")
        return path

    def archive(self, key, record=None):
        record = record or read_job_record(job_file(self.state, key))
        return job_archive.archive_one(self.state, job_file(self.state, key).name, job_archive.month_of(record),
                                       lambda current: True)


class SelectTest(ArchiveCase):
    def test_only_old_ended_records_no_reader_waits_on_go(self):
        records = [
            self.job("old", 1),
            self.job("young", 2, age=5, topic="t-young"),
            self.job("running", 3, status="running"),
            self.job("asked", 4),
            self.job("outbox", 5, outbox_version=1, delivery_ok=False),
            self.job("alive", 6),
        ]
        questions = [{"job_key": "asked", "status": "pending"}, {"job_key": "old", "status": "answered"}]
        chosen = job_archive.select(records, {"alive"}, NOW, 30, questions)
        self.assertEqual([key for key, _ in chosen], ["old"])
        self.assertEqual(chosen[0][1], datetime.fromtimestamp(NOW - 40 * DAY).strftime("%Y-%m"))

    def test_an_active_topics_newest_turns_stay_for_the_web_page_and_a_retry_chain_goes_whole(self):
        records = [self.job(f"k{n}", n, topic="busy", age=60) for n in range(1, 106)]
        records.append(self.job("now", 200, topic="busy", age=1))
        chosen = {key for key, _ in job_archive.select(records, set(), NOW, 30, [])}
        self.assertEqual(chosen, {f"k{n}" for n in range(1, 7)})  # The newest TURNS_KEPT of the topic stay.
        chain = [self.job("first", 1, topic="q"), self.job("second", 2, topic="q", retry_of="first", age=10)]
        self.assertEqual(job_archive.select(chain, set(), NOW, 30, []), [])  # Its retry is young: neither goes.
        chain[1] = self.job("second", 2, topic="q", retry_of="first", age=31)
        self.assertEqual(sorted(key for key, _ in job_archive.select(chain, set(), NOW, 30, [])), ["first", "second"])

    def test_off_unless_set(self):
        self.assertEqual(job_archive.days({}), job_archive.DEFAULT_DAYS)
        self.assertEqual(job_archive.days({"COVEY_ARCHIVE_DAYS": "0"}), job_archive.DEFAULT_DAYS)
        self.assertEqual(job_archive.days({"COVEY_ARCHIVE_DAYS": "x"}), job_archive.DEFAULT_DAYS)
        self.assertEqual(job_archive.days({"COVEY_ARCHIVE_DAYS": "30"}), job_archive.DEFAULT_DAYS)

    def test_pinned_topics_are_exempt_from_archiving_and_unreadable_pins_defers(self):
        from types import SimpleNamespace
        from covey.core import maintenance_rules, topic_pins

        pinned = self.job("pin-old", 1, topic="t-pinned", age=60)
        unpinned = self.job("other-old", 2, topic="t-other", age=60)
        chosen = job_archive.select([pinned, unpinned], set(), NOW, 30, [], pinned={"t-pinned"})
        self.assertEqual([key for key, _ in chosen], ["other-old"])

        topic_pins.path(self.state).write_text(json.dumps({"schema_version": 1, "chats": {"chat": {"t-pinned": 100.0}}}))
        run = SimpleNamespace(state=self.state, live=set(), now=NOW)
        due = maintenance_rules.ArchiveJobs.due(run, [pinned, unpinned])
        self.assertEqual([key for key, _ in due], ["other-old"])

        topic_pins.path(self.state).write_text("{corrupt")
        self.assertEqual(maintenance_rules.ArchiveJobs.due(run, [pinned, unpinned]), [])

    def test_a_topic_the_web_page_fetched_back_keeps_its_newest_turns_while_it_stays_fetched(self):
        from types import SimpleNamespace
        from covey.core import maintenance_rules, web_sync

        fetched = self.job("fetched-old", 1, topic="t-fetched", age=60)
        other = self.job("other-old", 2, topic="t-other", age=60)
        run = SimpleNamespace(state=self.state, live=set(), now=NOW)
        self.assertEqual(len(maintenance_rules.ArchiveJobs.due(run, [fetched, other])), 2)
        web_sync.fetch(self.state, "t-fetched", NOW - 86400)
        self.assertEqual([key for key, _ in maintenance_rules.ArchiveJobs.due(run, [fetched, other])], ["other-old"])
        later = SimpleNamespace(state=self.state, live=set(), now=NOW + web_sync.FETCH_DAYS * 86400)
        self.assertEqual(len(maintenance_rules.ArchiveJobs.due(later, [fetched, other])), 2, "FETCH_DAYS on, it goes")


class MoveTest(ArchiveCase):
    def test_an_archived_record_is_found_by_its_key_its_number_and_its_trace(self):
        record = self.job("old", 41)
        self.trace("old")
        self.assertTrue(self.archive("old", record))
        hot = job_file(self.state, "old")
        self.assertFalse(hot.exists())
        month = job_archive.month_of(record)
        self.assertTrue((self.state / "jobs" / "archive" / month / hot.name).is_file())
        self.assertTrue((self.state / "traces" / "archive" / month / "old.jsonl").is_file())
        self.assertEqual(json.loads((self.state / "jobs" / "archive" / "FORMAT").read_text()), {"format": 1})
        self.assertEqual(read_job_record(hot)["job_id"], 41)
        self.assertIsNone(read_job_record(hot, archived=False))
        self.assertEqual(find_job_record(self.state, "old")["key"], "old")
        self.assertEqual(find_job_record(self.state, "#41")["key"], "old")
        self.assertEqual(max_job_id(self.state), 41)
        self.assertTrue(has_trace(self.state, "old"))
        self.assertEqual(load_trace(self.state, {"key": "old"})["title"], "旧任务")
        self.assertEqual(job_archive.archived_count(self.state), 1)

    def test_a_store_that_knew_it_drops_it_and_a_write_puts_it_back_whole(self):
        self.job("old", 41, title="原来的标题")
        store = JsonDirectoryStore(self.state / "jobs")  # Another process's: it learns of the move from the journal.
        self.assertEqual([r["key"] for _, r in store.query()], ["old"])
        self.archive("old")
        time.sleep(1.1)  # FRESH_SECONDS
        self.assertEqual(store.query(), [])
        upsert_job_record(self.state, "old", delivery_ok=True)
        record = read_job_record(job_file(self.state, "old"), archived=False)
        self.assertEqual((record["title"], record["delivery_ok"], record["job_id"]), ("原来的标题", True, 41))  # No shadow.
        self.assertEqual(job_archive.archived_count(self.state), 0)
        time.sleep(1.1)
        self.assertEqual([r["key"] for _, r in store.query()], ["old"])

    def test_the_other_writers_put_it_back_or_leave_it(self):
        self.job("a", 1, status="done", history_snapshot=["x"])
        self.archive("a")
        self.assertFalse(slim_finished_job_record(self.state, "a"))  # Housekeeping leaves an archived record where it is.
        self.assertEqual(job_archive.archived_count(self.state), 1)
        self.assertIsNotNone(update_job_record_if(self.state, "a", lambda r: r["status"] == "done", outbox_state="x"))
        self.assertEqual(job_archive.archived_count(self.state), 0)
        self.job("b", 2)
        self.trace("b")
        self.archive("b")
        save_trace(self.state, "b", {"title": "旧任务", "steps": {}})
        self.assertTrue(trace_path(self.state, "b").is_file())  # Back with its record, not a new file beside it.
        self.assertTrue(job_file(self.state, "b").is_file())

    def test_a_new_job_of_a_topic_brings_back_its_newest_turns(self):
        """The new job counts among the topic's newest TURNS_KEPT: the archive gives what jobs/ lacks of them."""
        for number in range(1, 4):
            self.job(f"k{number}", number, topic="came-back")
            self.archive(f"k{number}")
        self.job("other", 9, topic="elsewhere")
        self.archive("other")
        with mock.patch.object(job_archive, "TURNS_KEPT", 3):
            upsert_job_record(self.state, "new", topic_id="came-back", job_id=10, status="queued")
        back = sorted(p.name for p in (self.state / "jobs").glob("*.json"))
        self.assertEqual(back, ["k2.json", "k3.json", "new.json"])
        self.assertEqual(job_archive.archived_count(self.state), 2)  # k1 and the other topic's.

    def test_the_manifests_are_read_once_for_all_that_come_back(self):
        """They were read again for each record brought back: 10–54 s for a hundred on the network disk."""
        for number in range(1, 6):
            self.job(f"k{number}", number, topic="quiet")
            self.archive(f"k{number}")
        with mock.patch.object(job_archive, "_index", wraps=job_archive._index) as index:
            self.assertEqual(job_archive.revive_topic(self.state, "quiet"), 5)
        self.assertEqual(index.call_count, 1)
        self.assertEqual(job_archive.archived_count(self.state), 0)

    def test_a_busy_topic_brings_back_none_and_jobs_holds_its_newest_turns_and_no_more(self):
        """A topic with TURNS_KEPT records in jobs/ reads no manifest: what it has archived is older, and brought back it went
        out again at the next daily maintenance while the new turn waited (2,999 such moves in ten days)."""
        for number in range(1, 6):
            self.job(f"old{number}", number, topic="busy")
            self.archive(f"old{number}")
        for number in range(6, 8):
            self.job(f"hot{number}", number, topic="busy", age=1)
        with mock.patch.object(job_archive, "TURNS_KEPT", 4):
            self.assertEqual(job_archive.revive_topic(self.state, "busy"), 2)  # 6 and 7 in jobs/: 5 and 4 complete four.
            self.assertEqual(sorted(p.name for p in (self.state / "jobs").glob("*.json")),
                             ["hot6.json", "hot7.json", "old4.json", "old5.json"])
            due = job_archive.select([read_job_record(path) for path in (self.state / "jobs").glob("*.json")], set(), NOW, 30, [])
            self.assertEqual(due, [], "what came back stays: the next maintenance has nothing of it to move out again")
            upsert_job_record(self.state, "hot8", topic_id="busy", job_id=8, status="queued")
            with mock.patch.object(job_archive, "_index", wraps=job_archive._index) as index:
                self.assertEqual(job_archive.revive_topic(self.state, "busy"), 0)
            self.assertEqual(index.call_count, 0)
        self.assertEqual(job_archive.archived_count(self.state), 3)

    def test_a_proxy_topic_and_the_butlers_own_bring_back_none(self):
        from covey.core.butler import butler_topic_id
        from support.records import write_topic
        butler = butler_topic_id("chat")
        write_topic(self.state, topic_id="t-proxy", chat_id="oc_proxy", proxy={"name": "张三"})
        write_topic(self.state, topic_id=butler, chat_id="chat", main_thread=True)
        for topic in ("t-proxy", butler):
            self.job(f"{topic[:8]}-1", 1, topic=topic)
            self.archive(f"{topic[:8]}-1")
            upsert_job_record(self.state, f"{topic[:8]}-2", topic_id=topic, chat_id="chat", job_id=2, status="queued")
            self.assertEqual(job_archive.revive_topic(self.state, topic), 0)
        self.assertEqual(job_archive.archived_count(self.state), 2)

    def test_a_reader_reads_a_topics_archived_records_where_they_are(self):
        for number in range(1, 5):
            self.job(f"k{number}", number, topic="quiet", final_text=f"第 {number} 轮")
            self.archive(f"k{number}")
        with mock.patch.object(job_archive, "TURNS_KEPT", 3):
            found = job_archive.topic_records(self.state, "quiet")
        self.assertEqual([record["job_id"] for record in found], [4, 3, 2])
        self.assertEqual(found[0]["final_text"], "第 4 轮")
        self.assertEqual((job_archive.topic_records(self.state, "elsewhere"), job_archive.topic_records(self.state, "")), ([], []))
        self.assertEqual(job_archive.archived_count(self.state), 4, "nothing moved for a read")

    def test_archived_topic_ids_are_the_topics_with_a_record_still_archived(self):
        self.job("a1", 1, topic="t-a", age=50)
        self.job("a2", 2, topic="t-a", age=40)
        self.job("b1", 3, topic="t-b", age=45, chat_id="other")
        self.job("back", 4, topic="t-c", age=60)
        for key in ("a1", "a2", "b1", "back"):
            self.assertTrue(self.archive(key))
        job_archive.restore(self.state, job_file(self.state, "back").name)  # Back in jobs/: no longer archived.
        job_archive._forget(self.state)
        self.assertEqual(job_archive.archived_topic_ids(self.state), {"t-a", "t-b"})

    def test_a_crash_between_the_manifest_and_the_rename_leaves_it_where_it_was(self):
        record = self.job("old", 1)
        month = job_archive.month_of(record)
        folder = job_archive._ensure_month(self.state, month)
        job_archive._append(folder / job_archive.MANIFEST, {"op": "in", "name": "old.json", "fields": {"job_id": 1}})
        job_archive._forget(self.state)
        self.assertIsNone(job_archive.locate(self.state, "old.json"))
        self.assertEqual(find_job_record(self.state, "old")["job_id"], 1)
        self.assertTrue(self.archive("old"))  # The next run moves it.
        self.assertEqual(job_archive.archived_count(self.state), 1)

    def test_unarchive_puts_every_record_back(self):
        for number in range(1, 4):
            self.job(f"k{number}", number)
            self.trace(f"k{number}")
            self.archive(f"k{number}")
        self.assertEqual(job_archive.unarchive_all(self.state), 3)
        self.assertEqual(sorted(p.name for p in (self.state / "jobs").glob("*.json")), ["k1.json", "k2.json", "k3.json"])
        self.assertEqual(sorted(p.name for p in (self.state / "traces").glob("*.jsonl")), ["k1.jsonl", "k2.jsonl", "k3.jsonl"])
        self.assertEqual((job_archive.archived_count(self.state), job_archive.max_job_id(self.state)), (0, 0))


class FollowTest(ArchiveCase):
    def test_a_following_store_drops_a_record_archived_and_takes_it_back(self):
        # The Bridge with the 本机实时通道 (core/store.py follow): its queries read no disk, the follow thread does.
        self.job("old", 41)
        store = directory_store(self.state / "jobs")
        store.follow(every=0.05)
        self.addCleanup(store.unfollow)

        def keys(want):
            for _ in range(100):
                found = [r["key"] for _, r in store.query()]
                if found == want:
                    return found
                time.sleep(0.05)
            return found
        self.assertEqual(keys(["old"]), ["old"])
        self.archive("old")
        self.assertEqual(keys([]), [])
        job_archive.restore(self.state, "old.json")
        self.assertEqual(keys(["old"]), ["old"])


class MaintenanceTest(ArchiveCase):
    def test_the_rule_moves_nothing_unset_and_the_old_records_set(self):
        self.job("old", 1)
        self.job("young", 2, age=1, topic="t-young")
        with mock.patch.object(job_archive, "days", return_value=None):
            self.assertEqual(maintain(self.state)["archive_jobs"], [])
        report = dry_run_report(self.state)
        self.assertIn("已结束超过 30 天的 1 条", report)
        self.assertIn("jobs/ 现有 2 条，挪完剩 1 条", report)
        plan = maintain(self.state, apply=True, idle=lambda: True, backup=False)
        self.assertEqual((plan["archive_jobs"][0][0], plan["archived"]), ("old", 1))
        self.assertEqual(sorted(p.name for p in (self.state / "jobs").glob("*.json")), ["young.json"])
        self.assertEqual(find_job_record(self.state, "old")["job_id"], 1)


if __name__ == "__main__":
    unittest.main()
