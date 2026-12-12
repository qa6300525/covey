"""A long project's inbox (app/project/project_lead.py, app/project/project_loop.py): thousands of receipts read once a web build
instead of once per lead turn shown, the settled ones moved out of the inbox with every reader seeing them as before, and a
backlog (the lead failed or was paused for hours) read in one wake-up instead of INBOX_ROWS a wake-up, every TICK.

2026-12-12: a project that had run for nine days held 2,258 receipts; the web page's build of its lead went over all of them
up to four times for each lead turn with a ``thread`` report (``told_already``), one global lock each, and held for 2-7 s; and
after a pause the lead was woken ten times in ten minutes to read 189 receipts twenty at a time."""
from __future__ import annotations

import time
from types import SimpleNamespace
from unittest import mock

from support.records import write_job

from covey.app.butler import butler_asks
from covey.app.project import project_lead, project_loop
from covey.app.project.project_loop import ProjectLoop
from covey.app.web import web_collect as app_collect
from covey.core import collab, file_cache, project_checklist, projects
from covey.core.jobs import job_path
from covey.core.state import write_json

from test_project_lead import CHAT, LEAD, NOW, PID, Case
from test_project_loop import THREAD, Loop

HOUR = 3600
DAY = 24 * HOUR


class InboxScaleTest(Case):
    """2,200 receipts taken by 110 lead turns that ended well, 30 of which wrote a ``thread`` report: 20 of those read only
    results the owner was sent already (the web page marks their report deduped), 10 read the owner's word too."""
    TURNS, EACH, REPORTED, RETOLD = 110, 20, 30, 20

    def setUp(self):
        super().setUp()
        file_cache.reset()
        self.addCleanup(file_cache.reset)
        folder = project_lead.inbox_dir(self.state, PID)
        notes = []
        for n in range(self.TURNS):
            key = f"lead-{n}"
            write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=n + 1, status="done")
            for m in range(self.EACH):
                at = NOW - 10 * DAY + (n * self.EACH + m) * 60
                rid = f"end-{n:04d}{m:02d}" if m % 4 == 0 else f"{int(at * 1000):013d}-{n:02x}{m:02x}"
                said = n >= self.RETOLD and n < self.REPORTED and m == 0
                write_json(folder / f"{rid}.json", {
                    "id": rid, "kind": "owner_said" if said else "thread_end", "thread": THREAD, "label": "T55",
                    "text": "用户说先停一下" if said else f"T55 的任务 #{m} 完成：第 {n} 批", "at": at, "taken_by": key,
                    **({} if said else {"relayed": True})}, ensure_ascii=False, indent=1)
            if n < self.REPORTED:
                notes.append({"id": f"n{n}", "at": NOW, "kind": "thread", "text": "T55 已完成并合入主干。", "report": True,
                              "job": key})
        projects.update(self.state, PID, lambda record: record.update(notes=notes, style={"report": "each_thread", "detail": "简"}))
        self.gap = project_lead.add_receipt(self.state, PID, collab.RECEIPT_GAP, "T55 的交付缺验收", thread=THREAD, at=NOW - 9 * DAY)
        self.start = project_lead.add_receipt(self.state, PID, "start", "接手账单迁移", at=NOW - 9 * DAY)
        for item in (self.gap, self.start):
            write_json(folder / f"{item['id']}.json", {**item, "taken_by": f"lead-{self.TURNS - 1}"}, ensure_ascii=False, indent=1)
        self.fresh = [project_lead.add_receipt(self.state, PID, "thread_end", f"T56 第 {n} 轮", at=NOW + n) for n in range(15)]
        self.keys = [f"lead-{n}" for n in range(self.TURNS)]

    def expected(self):
        return {key: (n < self.REPORTED, n < self.RETOLD) for n, key in enumerate(self.keys)}

    def built(self):
        """What one build of the lead's page asks of each of its turns (app/web/web_collect.py lead_entries), with the 本机实时通道's
        copy on as the Bridge has it; (answers, reads of a receipt through the copy's lock)."""
        file_cache.enable("test-file-cache")
        reads = []
        real = file_cache.Cache.read_bytes_and_stamp

        def counted(cache, path, keep=True, pin=False):
            if "/inbox/" in str(path):
                reads.append(path)
            return real(cache, path, keep, pin)
        with mock.patch.object(file_cache.Cache, "read_bytes_and_stamp", counted), file_cache.reading():
            check = app_collect.Collector.reported_by(self.state, LEAD, self.reload())
            answers = {key: check(key) for key in self.keys}
        return answers, len(reads)

    def live(self):
        return sorted(path.name for path in project_lead.inbox_dir(self.state, PID).glob("*.json"))

    def test_a_build_reads_each_receipt_at_most_once_however_many_turns_it_shows(self):
        files = len(self.live())
        answers, reads = self.built()
        self.assertEqual(answers, self.expected())
        self.assertLessEqual(reads, files)  # Before: each reported turn went over the whole inbox up to four times (~200,000).
        answers, reads = self.built()
        self.assertEqual(answers, self.expected())
        self.assertLessEqual(reads, files)

    def test_the_settled_receipts_leave_the_inbox_and_every_reader_sees_them_as_before(self):
        state = self.state
        before = {key: project_lead.taken_receipts(state, PID, key) for key in self.keys}
        unread = [item["id"] for item in project_loop.unread(state, PID)]
        gaps = project_checklist.gaps(self.reload(), project_lead.inbox_items(state, PID))
        self.assertEqual(self.built()[0], self.expected())  # The 本机实时通道's copy has the inbox listed before it is tidied.
        moved, rounds = 0, 0
        while True:
            step, left = project_lead.archive_settled(state, PID)
            rounds += 1
            if not step:
                break
            moved += step
        self.assertGreater(moved, 1900)
        live = self.live()
        self.assertEqual(left, len(live))
        self.assertLessEqual(len(live), project_lead.ARCHIVE_ABOVE)  # Tidied in batches down to under the line.
        self.assertIn(f"{self.gap['id']}.json", live)  # A 协作 gap stays until the lead closes it (core/project_checklist.py gaps).
        self.assertIn(f"{self.start['id']}.json", live)  # app/project/projects.py has_receipt looks for it.
        self.assertEqual({key: project_lead.taken_receipts(state, PID, key) for key in self.keys}, before)
        self.assertEqual([item["id"] for item in project_loop.unread(state, PID)], unread)
        self.assertEqual(project_checklist.gaps(self.reload(), project_lead.inbox_items(state, PID)), gaps)
        answers, reads = self.built()
        self.assertEqual(answers, self.expected())
        self.assertLessEqual(reads, len(live))
        self.assertEqual(project_lead.archive_settled(state, PID), (0, len(live)))  # Under the line: nothing to move.

    def test_a_receipt_written_again_by_its_id_after_it_was_moved_is_not_written_twice(self):
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        self.assertNotIn("end-000000.json", self.live())
        again = project_lead.add_receipt(self.state, PID, "thread_end", "重放的回执", thread=THREAD, receipt_id="end-000000")
        self.assertEqual((again["taken_by"], again["text"]), ("lead-0", "T55 的任务 #0 完成：第 0 批"))
        self.assertNotIn("end-000000.json", self.live())
        self.assertNotIn("end-000000", [item["id"] for item in project_loop.unread(self.state, PID)])

    def test_a_move_cut_short_leaves_each_receipt_once_and_the_next_one_finishes_it(self):
        before = project_lead.taken_receipts(self.state, PID, "lead-0")
        real = project_lead.Path.unlink
        failed = []

        def flaky(path, missing_ok=False):
            if path.name == "end-000004.json" and not failed:
                failed.append(path)
                raise OSError(5, "Input/output error")
            return real(path, missing_ok=missing_ok)
        with mock.patch.object(project_lead.Path, "unlink", flaky), self.assertLogs(project_lead.LOGGER, "WARNING") as logged:
            project_lead.archive_settled(self.state, PID)
        self.assertEqual(len(failed), 1)
        self.assertIn("end-000004.json stays in the inbox", logged.output[0])
        self.assertIn("end-000004.json", self.live())  # In the archive and still in the inbox: the inbox's copy counts.
        self.assertEqual(project_lead.taken_receipts(self.state, PID, "lead-0"), before)
        segments = sorted(project_lead.archive_dir(self.state, PID).glob("*.jsonl"))
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        self.assertNotIn("end-000004.json", self.live())
        lines = [line for path in sorted(project_lead.archive_dir(self.state, PID).glob("*.jsonl"))
                 for line in path.read_text(encoding="utf-8").splitlines() if '"end-000004"' in line]
        self.assertEqual(len(lines), 1, segments)  # Not archived twice.
        self.assertEqual(project_lead.taken_receipts(self.state, PID, "lead-0"), before)

    def test_a_receipt_changed_while_it_was_moved_stays_in_the_inbox_as_it_is_now(self):
        real = project_lead.read_for_write

        def settled_meanwhile(path):
            item = real(path)
            if path.name == "end-000008.json":
                item = {**item, project_lead.RECEIPT_DONE: {"why": "转给用户", "at": NOW}}
                write_json(path, item, ensure_ascii=False, indent=1)
            return item
        with mock.patch.object(project_lead, "read_for_write", settled_meanwhile):
            project_lead.archive_settled(self.state, PID)
        self.assertIn("end-000008.json", self.live())
        taken = {item["id"]: item for item in project_lead.taken_receipts(self.state, PID, "lead-0")}
        self.assertIn(project_lead.RECEIPT_DONE, taken["end-000008"])  # The inbox's copy, not the archive's older one.
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        self.assertNotIn("end-000008.json", self.live())
        taken = {item["id"]: item for item in project_lead.taken_receipts(self.state, PID, "lead-0")}
        self.assertIn(project_lead.RECEIPT_DONE, taken["end-000008"])  # The later copy wins in the archive too.

    def test_a_receipt_a_failed_turn_took_stays_in_the_inbox(self):
        job_path(self.state, "lead-1").unlink()
        write_job(self.state, "lead-1", topic_id=LEAD, chat_id=CHAT, job_id=2, status="failed")
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        given_back = [item["id"] for item in project_loop.unread(self.state, PID) if item.get("taken_by") == "lead-1"]
        self.assertEqual(len(given_back), self.EACH)
        self.assertTrue(all(f"{rid}.json" in self.live() for rid in given_back))

    def test_a_receipt_the_bridge_settled_stays_while_the_turn_that_has_it_may_read_it_again(self):
        job_path(self.state, "lead-2").unlink()
        write_job(self.state, "lead-2", topic_id=LEAD, chat_id=CHAT, job_id=3, status="running")
        self.assertTrue(project_lead.settle_receipt(self.state, PID, "end-000200", "转给用户"))
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        held = [item["id"] for item in project_lead.taken_receipts(self.state, PID, "lead-2")]
        self.assertEqual(len(held), self.EACH)
        self.assertTrue(all(f"{rid}.json" in self.live() for rid in held))
        again = project_lead.take_receipts(self.state, PID, "lead-2", limit=100)  # Its second call has it again.
        self.assertIn("end-000200", [item["id"] for item in again])

    def test_a_members_ask_stays_in_the_inbox_for_the_butlers_handover(self):
        ask = project_lead.add_receipt(self.state, PID, "member_ask", "T55 问负责人：先合哪个", thread=THREAD, at=NOW - 9 * DAY)
        write_json(project_lead.inbox_dir(self.state, PID) / f"{ask['id']}.json", {**ask, "taken_by": "lead-3"},
                   ensure_ascii=False, indent=1)
        before = butler_asks.taken_member_asks(self.state, PID, "lead-3")
        self.assertEqual(len(before), 1)
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        self.assertIn(f"{ask['id']}.json", self.live())  # app/butler/butler_asks.py reads the inbox's files for it.
        self.assertEqual(butler_asks.taken_member_asks(self.state, PID, "lead-3"), before)

    def test_an_archive_that_does_not_list_is_not_taken_for_empty(self):
        blocked = self.state / "not-a-folder"
        blocked.write_text("", encoding="utf-8")
        with mock.patch.object(project_lead, "archive_dir", return_value=blocked), self.assertRaises(OSError):
            project_lead.archive_settled(self.state, PID)  # Before any file goes (app/project/project_loop.py tidy logs it).
        self.assertEqual(len(self.live()), 2217)
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        with mock.patch.object(project_lead, "archive_dir", return_value=blocked):
            with self.assertRaises(OSError):  # Taken for empty, the receipt would be written again, untaken.
                project_lead.add_receipt(self.state, PID, "thread_end", "重放的回执", thread=THREAD, receipt_id="end-000000")
            with self.assertLogs(project_lead.LOGGER, "WARNING") as logged:
                self.assertEqual(project_lead.taken_receipts(self.state, PID, "lead-0"), [])
            self.assertIn("does not read", logged.output[0])
        self.assertNotIn("end-000000.json", self.live())
        self.assertEqual(len(project_lead.taken_receipts(self.state, PID, "lead-0")), self.EACH)


    def test_the_project_loop_moves_them_a_batch_a_minute_and_says_so(self):
        runtime = SimpleNamespace(log=self.logs.append, shutdown=mock.Mock())
        loop = ProjectLoop(runtime, SimpleNamespace(state_dir=self.state, topics=SimpleNamespace(apps={})), mock.Mock())
        loop.tick(NOW)
        loop.tick(NOW + 10)
        moved = [line for line in self.logs if line.startswith("project inbox archived")]
        self.assertEqual(moved, [f"project inbox archived project={PID[:8]} moved={project_lead.ARCHIVE_MOST} "
                                 f"left={2217 - project_lead.ARCHIVE_MOST}"])
        loop.tick(NOW + project_loop.ARCHIVE_EVERY)
        self.assertEqual(len([line for line in self.logs if line.startswith("project inbox archived")]), 2)


class BacklogTest(Loop):
    """The lead failed or was paused for hours: receipts piled up. The wake-up that reads them reads all, the newest INBOX_ROWS
    whole and the older ones as one digest, and the next look wakes nobody until something new comes."""

    def setUp(self):
        super().setUp()
        self.autowake()
        self.clock = time.time()

    def pile(self, count, kind="thread_end", age=2 * DAY):
        return [project_lead.add_receipt(self.state, PID, kind, f"{kind} 第 {n} 条", thread=THREAD,
                                         at=self.clock - age + n * 60) for n in range(count)]

    def drain(self, most=20):
        """The loop looks a minute apart; each wake-up it queues runs as the lead's turn does (its state pack takes the
        receipts) and ends well. The packs, one a wake-up, until a look wakes nobody."""
        packs = []
        for _ in range(most):
            before = len(self.queued)
            self.clock += 60
            self.loop.tick(self.clock)
            if len(self.queued) == before:
                break
            n = len(self.queued)
            key = f"k-wake-{n}"
            write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=n, status="running", message_id=self.queued[-1][0])
            packs.append(project_lead.state_pack(self.state, self.reload(), key, full=False))
            write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=n, status="done", message_id=self.queued[-1][0])
        return packs

    def test_a_backlog_is_read_in_one_wake_up_and_the_next_look_wakes_nobody(self):
        piled = self.pile(150) + self.pile(40, "stalled", age=DAY)
        packs = self.drain()
        self.assertEqual(len(packs), 1)  # Before: ten wake-ups a minute apart, twenty receipts each.
        self.assertEqual(project_loop.unread(self.state, PID), [])
        pack = packs[0]
        self.assertIn(piled[-1]["text"], pack)  # The newest, whole.
        self.assertIn(f"较早积压的 {len(piled) - project_lead.INBOX_ROWS} 条回执", pack)
        self.assertIn("thread_end 150 条、stalled 20 条", pack[pack.index("较早积压的"):])
        self.assertNotIn("下一轮接着给", pack)
        self.assertNotIn(piled[0]["text"] + "\n", pack)
        self.receipt(text="T42 刚做完", at=self.clock)
        self.assertEqual(len(self.drain()), 1)  # Something new wakes it as ever.

    def test_what_the_lead_must_act_on_is_never_folded(self):
        # The owner's word and a member's question put to him are what project_loop rechecks wakes the lead for.
        must = self.pile(10, "question", age=3 * DAY) + self.pile(8, "owner_said", age=3 * DAY) + self.pile(7, "asked", age=3 * DAY)
        self.pile(60)
        packs = self.drain()
        self.assertEqual(len(packs), 2)
        for item in must:
            self.assertIn(item["text"], "".join(packs))
        # The first 18 to look at, the 2 newest ends, 58 ends folded: the 7 questions put to the owner wait for the next.
        self.assertIn("另有 7 条较早的回执这一轮没给，下一轮接着给。", packs[0])
        self.assertIn("较早积压的 58 条回执", packs[0])

    def test_a_burst_of_fresh_receipts_is_still_given_whole_over_two_turns(self):
        fresh = self.pile(25, age=30 * 60)
        packs = self.drain()
        self.assertEqual(len(packs), 2)
        self.assertNotIn("较早积压的", "".join(packs))
        for item in fresh:
            self.assertIn(item["text"], "".join(packs))

    def test_a_turn_that_failed_gives_back_what_it_folded_too(self):
        self.pile(80)
        self.clock += 60
        self.loop.tick(self.clock)
        write_job(self.state, "k-bad", topic_id=LEAD, chat_id=CHAT, job_id=1, status="running", message_id=self.queued[-1][0])
        taken = project_lead.take_receipts(self.state, PID, "k-bad")
        self.assertEqual((len(taken), len(taken.folded), taken.left), (project_lead.INBOX_ROWS, 60, 0))
        write_job(self.state, "k-bad", topic_id=LEAD, chat_id=CHAT, job_id=1, status="failed", message_id=self.queued[-1][0])
        self.assertEqual(len(project_loop.unread(self.state, PID)), 80)
        again = project_lead.take_receipts(self.state, PID, "k-next")
        self.assertEqual((len(again), len(again.folded)), (project_lead.INBOX_ROWS, 60))

    def test_a_consult_peeks_without_folding(self):
        self.pile(80)
        peeked = project_lead.peek_receipts(self.state, PID)  # It takes nothing, so nothing counts as read.
        self.assertEqual((len(peeked), len(peeked.folded), peeked.left), (project_lead.INBOX_ROWS, 0, 60))
        self.assertNotIn("较早积压的", project_lead.read_only_pack(self.state, self.reload()))

    def test_a_turn_that_took_only_a_folded_backlog_says_so(self):
        taken = project_lead.Taken()
        taken.folded = self.pile(30)
        block = project_lead.inbox_block(self.state, taken, self.reload())
        self.assertIn("没有新的逐条回执。", block)
        self.assertIn("较早积压的 30 条回执", block)


class StoppedBacklogTest(Case):
    def test_a_stopped_turn_that_took_a_backlog_lists_what_it_was_given_whole(self):
        ask = project_lead.add_receipt(self.state, PID, "member_ask", "T41 问负责人：要不要切官方版", thread=THREAD,
                                       at=NOW - 5 * HOUR)
        for n in range(30):
            project_lead.add_receipt(self.state, PID, "thread_end", f"T41 的任务 #{n} 完成", thread=THREAD, at=NOW - 6 * HOUR + n * 720)
        taken = project_lead.take_receipts(self.state, PID, "lead-1", now=NOW)
        self.assertIn(ask["id"], [item["id"] for item in taken])
        self.assertEqual(len(taken.folded), 11)  # Some came after the ask: the newest 20 by time would leave it out.
        self.lead_job("lead-1", status="cancelled", cancel_requested_by="card")
        pack = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False)
        self.assertIn("上一轮被用户停了，它拿到的 31 条回执没读完", pack)
        self.assertIn("要不要切官方版", pack)
        self.assertIn("另有 11 条是积压时按话题合并给它的，不再逐条列", pack)


class MemberEndsTest(Case):
    """The lead page's grey lines of members' ends (app/web/web_collect.py member_ends) read the archive too: tidying the
    inbox takes none off the page."""

    def test_the_lead_page_shows_the_same_ends_after_the_inbox_is_tidied(self):
        folder = project_lead.inbox_dir(self.state, PID)
        write_job(self.state, "lead-0", topic_id=LEAD, chat_id=CHAT, job_id=1, status="done")
        for n in range(400):
            at = NOW - 5 * DAY + n * 60
            end = n % 3 == 0
            rid = f"end-{n:06d}" if end else f"{int(at * 1000):013d}-{n:04x}"
            write_json(folder / f"{rid}.json", {"id": rid, "kind": "thread_end" if end else "owner_said", "thread": THREAD,
                                                "text": f"T55 的任务 #{n} 完成：合入" if end else "用户说接着做", "at": at,
                                                "taken_by": "lead-0"}, ensure_ascii=False, indent=1)

        def ends():
            return sorted(app_collect.Collector(SimpleNamespace(state_dir=self.state)).member_ends(self.state, self.reload()))
        before = ends()
        self.assertEqual(len(before), 134)
        while project_lead.archive_settled(self.state, PID)[0]:
            pass
        self.assertEqual(len(list(folder.glob("*.json"))), project_lead.ARCHIVE_ABOVE)
        self.assertEqual(ends(), before)
