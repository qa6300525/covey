"""按月归档 (core/job_archive.py, COVEY_ARCHIVE_DAYS): which records go, how they go and come back, and every reader that
still finds them (T1138)."""
from __future__ import annotations

import json
import time
from itertools import islice
import unittest
from datetime import datetime, timezone
from unittest import mock

from support.records import state_dir

from covey.app.harnesses import chat_records, earlier_chat_records
from covey.app.memory import knowledge_turn
from covey.app.turns.runs import Runs
from covey.core import job_archive
from covey.core.board_read import previous_start
from covey.core.jobs import (find_job_record, job_file, max_job_id, read_job_record, slim_finished_job_record, topic_turns,
                             topic_window, update_job_record_if, upsert_job_record)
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

    def test_a_new_job_of_a_topic_quiet_a_month_moves_nothing_back_and_its_earlier_turns_are_read_where_they_are(self):
        """Its newest turns came back for each new job: the job waited behind the move (13 s typical, up to 54 s) and the next
        daily maintenance moved them out again (2,999 such moves in ten days). Read where they are, nothing moves."""
        for number in range(1, 4):
            self.job(f"k{number}", number, topic="came-back")
            self.archive(f"k{number}")
        upsert_job_record(self.state, "new", topic_id="came-back", chat_id="chat", job_id=10, status="queued")
        self.assertEqual(sorted(p.name for p in (self.state / "jobs").glob("*.json")), ["new.json"])
        self.assertEqual(job_archive.archived_count(self.state), 3)
        self.assertEqual([record["job_id"] for record in topic_turns(self.state, "came-back")], [10, 3, 2, 1])
        with mock.patch.object(job_archive, "TURNS_KEPT", 3):
            self.assertEqual([record["job_id"] for record in topic_window(self.state, "came-back")], [2, 3, 10])
        self.assertEqual(job_archive.select([read_job_record(job_file(self.state, "new"))], set(), NOW, 30, []), [])

    def test_a_topics_turns_are_read_from_jobs_and_the_archive_together_and_nothing_moves(self):
        for number in range(1, 5):
            self.job(f"k{number}", number, topic="quiet", final_text=f"第 {number} 轮", status="failed" if number == 2 else "done")
            self.archive(f"k{number}")
        self.job("k5", 5, topic="quiet", age=1)
        self.job("other", 6, topic="elsewhere")
        numbers = lambda records: [record["job_id"] for record in records]
        self.assertEqual(numbers(topic_turns(self.state, "quiet")), [5, 4, 3, 2, 1])
        self.assertEqual(numbers(topic_turns(self.state, "quiet", oldest_first=True)), [1, 2, 3, 4, 5])
        self.assertEqual(next(topic_turns(self.state, "quiet", oldest_first=True))["final_text"], "第 1 轮")
        with mock.patch.object(job_archive, "read_entry", wraps=job_archive.read_entry) as read:
            self.assertEqual(numbers(islice(topic_turns(self.state, "quiet"), 2)), [5, 4])
        self.assertEqual(read.call_count, 1, "an archived record is read only when the iteration gets to it")
        self.assertEqual(numbers(topic_turns(self.state, "quiet", status="failed")), [2])
        self.assertEqual(numbers(topic_turns(self.state, "quiet", status=frozenset({"failed", "done"}), chat_id="chat")),
                         [5, 4, 3, 2, 1])
        self.assertEqual((numbers(topic_turns(self.state, "nowhere")), numbers(topic_turns(self.state, ""))), ([], []))
        self.assertEqual(job_archive.archived_count(self.state), 4, "nothing moved for a read")

    def test_the_turns_before_a_new_one_come_from_jobs_first_and_then_from_the_archive(self):
        for key, number, fields in (("k1", 1, {}), ("k2", 2, {"kind": "steer"}), ("k3", 3, {}), ("k4", 4, {"chat_id": "else"})):
            self.job(key, number, topic="quiet", **fields)
            self.archive(key)
        self.job("k5", 5, topic="quiet", age=1)
        numbers = lambda records: [record["job_id"] for record in records]
        self.assertEqual(numbers(earlier_chat_records(self.state, "quiet", "chat")), [5, 3, 1])
        self.assertEqual(numbers(earlier_chat_records(self.state, "quiet", "chat", status="failed")), [])
        with mock.patch.object(job_archive, "_index", wraps=job_archive._index) as index:
            self.assertEqual(next(earlier_chat_records(self.state, "quiet", "chat"))["job_id"], 5)
        self.assertEqual(index.call_count, 0, "the archive is not looked at while jobs/ has what is wanted")

    def test_whether_a_resumed_session_saw_the_topic_root_reads_the_archive_only_when_jobs_has_none_of_its_turns(self):
        # runs.py _session_saw_topic_root, before each resumed turn of a thread. s-old began with the topic's first message
        # and went to the archive with it; s-new, in jobs/, only quoted it: jobs/ answers for s-new, the archive unread.
        quoted = "回复上下文：\n- root_id: `om_root`"
        self.job("k1", 1, topic="quiet", session_id="s-older")
        self.job("k2", 2, topic="quiet", session_id="s-old", message_id="om_root")
        self.job("k3", 3, topic="quiet", session_id="s-old", prompt_text=quoted)
        for key in ("k1", "k2", "k3"):
            self.archive(key)
        self.job("k4", 4, topic="quiet", age=1, session_id="s-new", prompt_text=quoted)
        runs = mock.Mock(harness=mock.Mock(topic_records=lambda ctx, chat_id: chat_records(self.state, "quiet", chat_id),
                                           earlier_turns=lambda ctx, chat_id: earlier_chat_records(self.state, "quiet", chat_id)))
        job = mock.Mock(chat_id="chat", job_id=5)
        with mock.patch.object(job_archive, "_index", wraps=job_archive._index) as index:
            self.assertFalse(Runs._session_saw_topic_root(runs, None, job, "s-new", "om_root"))
        self.assertEqual(index.call_count, 0, "jobs/ has a turn of the session: the archive is not read")
        with mock.patch.object(job_archive, "read_entry", wraps=job_archive.read_entry) as read:
            self.assertTrue(Runs._session_saw_topic_root(runs, None, job, "s-old", "om_root"), "its first turn, archived")
        self.assertEqual([call.args[1] for call in read.call_args_list], ["k3.json", "k2.json"], "read until one answers")
        self.assertTrue(Runs._session_saw_topic_root(runs, None, job, "s-none", "om_root"))

    def test_a_resumed_turn_of_a_topic_quiet_a_month_knows_when_its_last_turn_began_and_ended(self):
        # What changed since the last turn (memory, knowledge entries) is told from its times: they are in the archive now.
        for key, number in (("k1", 1), ("k2", 2)):
            self.job(key, number, topic="quiet", timings={"backend_started": 1000.0 + number, "execution_finished": 2000.0 + number})
            self.archive(key)
        self.assertEqual(previous_start(self.state, "quiet", 3), 1002.0)
        self.assertEqual(knowledge_turn.previous_turn(self.state, "quiet", 3), (2002.0, {"k2"}))
        self.assertEqual((previous_start(self.state, "quiet", 1), knowledge_turn.previous_turn(self.state, "quiet", 1)),
                         (None, (None, set())))
        self.job("k3", 3, topic="quiet", age=1, timings={"backend_started": 3000.0, "execution_finished": 3500.0})
        self.assertEqual((previous_start(self.state, "quiet", 4), knowledge_turn.previous_turn(self.state, "quiet", 4)),
                         (3000.0, (3500.0, {"k3"})))
        self.assertEqual(job_archive.archived_count(self.state), 2)

    def test_a_record_moved_since_the_manifests_were_read_is_read_where_it_is_now(self):
        self.job("back", 1, topic="quiet", final_text="回来了")
        self.job("gone", 2, topic="quiet")
        for key in ("back", "gone"):
            self.archive(key)
        entries = {name: month for _, name, month in job_archive.topic_entries(self.state, "quiet")}
        self.assertTrue(job_archive.restore(self.state, "back.json"))
        (job_archive.folder(self.state) / entries["gone.json"] / "gone.json").unlink()
        self.assertEqual(job_archive.read_entry(self.state, "back.json", entries["back.json"])["final_text"], "回来了")
        with self.assertLogs(job_archive.LOG, "WARNING") as logged:
            self.assertIsNone(job_archive.read_entry(self.state, "gone.json", entries["gone.json"]))
        self.assertIn("gone.json", logged.output[0])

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
