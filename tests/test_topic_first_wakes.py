"""话题优先's 回看和叫醒 (COVEY_TOPIC_FIRST=1, T993 一期包 A; docs/projects.md 回看和叫醒): a project's member topic asks for
到点回来看 as an ordinary topic does, keeps it when it joins, and a look that found nothing new wakes nobody; the lead is not
woken for a topic taken in, for the owner's word while no other line is at work, nor for a failure whose automatic retry is to
come (the retry's end is the receipt); a member's turn that ended done waits up to two minutes for the other lines at work, a
failure wakes at once. With the switch off each of these is as before (the tests of app/panels/revisits.py and app/project/project_loop.py
keep that)."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.records import write_job, write_topic

from covey.app.butler import butler_relay
from covey.app.panels import revisits
from covey.app.project import project_lead, project_loop
from covey.app.prompts import WAIT_BG, WAIT_BG_REVISIT, WAIT_LEAD
from covey.app.turns.runs import Runs
from covey.core import projects, topic_first
from covey.core import revisits as records
from covey.core.jobs import job_key
from covey.core.state import write_json
from covey.core.topics import set_topic_project

from test_project_lead import CHAT, LEAD, NOW, PID, Case
from test_project_loop import THREAD, Loop
from test_revisits import MINUTE, RevisitCase

TOPIC_FIRST = {topic_first.SWITCH: "1"}
OTHER = "e" * 32


def first_on(case):
    """话题优先 on for the rest of ``case``."""
    patch = mock.patch.dict(os.environ, TOPIC_FIRST)
    patch.start()
    case.addCleanup(patch.stop)


class MemberRevisitTest(RevisitCase):
    """The topic is a project's member (its topic.json says so) and 到点回来看 is on."""

    def join(self):
        set_topic_project(self.state, self.topic, "abc123def456", projects.MEMBER)

    def test_a_member_asks_for_a_look_and_its_turn_is_queued_at_its_time(self):
        first_on(self)
        self.join()
        self.end(self.first, revisit={"minutes": 5, "look": "看训练 loss"})
        self.assertEqual(self.record()["state"], records.PENDING)
        self.assertEqual(len(revisits.board_rows(self.state, "chat", str)), 1)
        self.tick(after=6 * MINUTE)
        turn = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((turn.topic_id, turn.message_id), (self.topic, self.record()["message"]))
        self.assertTrue(records.is_revisit(turn.message_id))

    def test_joining_keeps_the_look_with_the_switch_on_and_drops_it_off(self):
        self.end(self.first, revisit={"minutes": 5})
        self.join()
        said = []
        with mock.patch.dict(os.environ, TOPIC_FIRST):
            self.assertFalse(revisits.drop_for_project(self.state, self.topic, said.append))
            self.tick(after=MINUTE)  # The thread's look does not purge it either.
            self.assertEqual(self.record()["state"], records.PENDING)
        self.assertEqual(said, [])
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.assertTrue(revisits.drop_for_project(self.state, self.topic, said.append))  # Off: as before.
        self.assertEqual(self.record(), {})

    def test_the_rule_and_the_long_wait_follow_the_switch(self):
        self.join()
        app, ctx = self.route("src")
        job = make_job(topic_id=self.topic, chat_id="chat")
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.assertEqual((Runs._revisit_note(self.ctx, job), Runs.waits_of(self.ctx, job)), ("", WAIT_LEAD))
            self.assertNotIn(revisits.REVISIT_RULE, app.runs._system_notes(ctx, job))
            self.assertFalse(revisits.may_revisit(self.state, self.topic, "chat"))
        with mock.patch.dict(os.environ, TOPIC_FIRST):
            self.assertIn(revisits.REVISIT_RULE, Runs._revisit_note(self.ctx, job))
            # The rules at the system level (one session keeps them) have the same note, the turn's message then none.
            self.assertIn(revisits.REVISIT_RULE, app.runs._system_notes(ctx, job))
            self.assertEqual(Runs._revisit_note(self.ctx, job, system=True), "")
            self.assertEqual(Runs.waits_of(self.ctx, job), WAIT_BG_REVISIT)
            self.assertTrue(revisits.may_revisit(self.state, self.topic, "chat"))
            self.assertFalse(revisits.ordinary(self.state, self.topic, "chat"))  # 周期任务 still go by ``ordinary``.
            with mock.patch.dict(os.environ, {records.SWITCH: "0"}):
                self.assertEqual(Runs.waits_of(self.ctx, job), WAIT_BG)  # No 到点回来看: local 长命令 still available for 话题优先 members.

    def test_a_lead_the_butlers_topic_and_a_proxy_topic_still_may_not(self):
        first_on(self)
        lead, proxy = "l" * 64, "p" * 64
        write_topic(self.state, topic_id=lead, chat_id="chat", project=projects.project_field("abc123def456", projects.LEAD))
        write_topic(self.state, {"proxy": {"contact": "user:x"}}, topic_id=proxy, chat_id="chat",
                    project=projects.project_field("abc123def456", projects.MEMBER))
        for topic in (lead, proxy, ""):
            self.assertFalse(revisits.may_revisit(self.state, topic, "chat"), topic)
            self.assertEqual(Runs._revisit_note(self.ctx, make_job(topic_id=topic or "x", chat_id="chat")) if topic else "", "")
        self.assertTrue(revisits.may_revisit(self.state, self.topic, "chat"))  # Still ordinary: never a project's.


class QuietLookTest(Case):
    """A member's revisit turn that found nothing new leaves its lead no receipt; the look that ends the watch does."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.dict(os.environ, {records.SWITCH: "1"})
        patch.start()
        self.addCleanup(patch.stop)
        self.thread(THREAD, "训练", 41)
        self.message = records.message_id({"topic_id": THREAD, "set_at": 100.0, "tries": 1})
        records.change(self.state, THREAD, lambda _: {
            **records.armed(THREAD, CHAT, {"minutes": 5, "look": "看 loss"}, by="k", round_=1, now=100.0),
            "state": records.FIRED, "message": self.message, "tries": 1})

    def look(self, job_id=42, **checkpoint):
        path = self.state / f"checkpoint-{job_id}.json"
        write_json(path, checkpoint)
        write_job(self.state, job_key(self.message, job_id), topic_id=THREAD, chat_id=CHAT, job_id=job_id,
                  message_id=self.message, status="done", checkpoint_path=str(path), final_text="没有变化。")
        project_loop.after_runner(self.logs.append, self.state,
                                  make_job(job_id=job_id, chat_id=CHAT, message_id=self.message, topic_id=THREAD))

    def test_a_quiet_look_writes_no_receipt_with_the_switch_on(self):
        first_on(self)
        self.look(unchanged=True, revisit={"minutes": 5})
        self.assertEqual(project_loop.unread(self.state, PID), [])
        self.assertIn("project receipt held job=#42: a quiet look", self.logs)
        self.assertEqual(self.reload()["tokens_used"], 0)  # Counted all the same (no usage in this record).

    def test_a_look_that_ends_the_watch_is_told(self):
        first_on(self)
        self.look(unchanged=True)  # No next look: it reports.
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["thread_end"])

    def test_a_look_that_found_something_is_told(self):
        first_on(self)
        self.look(revisit={"minutes": 5})
        self.assertEqual(len(project_loop.unread(self.state, PID)), 1)

    def test_the_last_look_in_a_row_is_told(self):
        first_on(self)
        records.change(self.state, THREAD, lambda data: {**data, "round": records.MAX_ROUND})
        self.look(unchanged=True, revisit={"minutes": 5})
        self.assertEqual(len(project_loop.unread(self.state, PID)), 1)

    def test_settled_already_it_is_still_quiet(self):
        first_on(self)
        records.change(self.state, THREAD, lambda _: records.armed(THREAD, CHAT, {"minutes": 5, "look": ""},
                                                                  by=job_key(self.message, 42), round_=2))
        self.look(unchanged=True, revisit={"minutes": 5})
        self.assertEqual(project_loop.unread(self.state, PID), [])

    def test_off_the_quiet_look_is_a_receipt_as_before(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.look(unchanged=True, revisit={"minutes": 5})
        self.assertEqual(len(project_loop.unread(self.state, PID)), 1)

    def finish_via_relay(self, job_id=42, *, message=None, status="done", retry_of=None, **checkpoint):
        message = message or self.message
        path = self.state / f"checkpoint-{job_id}.json"
        write_json(path, checkpoint)
        write_job(self.state, job_key(message, job_id), topic_id=THREAD, chat_id=CHAT, job_id=job_id,
                  message_id=message, status=status, checkpoint_path=str(path), retry_of=retry_of,
                  final_text="阶段进展。")
        gateway = SimpleNamespace(runtime=SimpleNamespace(log=self.logs.append))
        job = make_job(job_id=job_id, chat_id=CHAT, message_id=message, topic_id=THREAD)
        butler_relay.after_runner(gateway, job, SimpleNamespace(state_dir=self.state))

    def test_butler_relay_settles_revisit_before_project_receipt_and_keeps_progress_reports(self):
        first_on(self)
        # Quiet revisit settles round 2 first and writes no thread_end.
        self.finish_via_relay(job_id=42, unchanged=True, revisit={"minutes": 5})
        self.assertEqual(project_loop.unread(self.state, PID), [])
        self.assertEqual(records.read(self.state, THREAD)["round"], 2)
        self.assertEqual(records.read(self.state, THREAD)["set_by"], job_key(self.message, 42))
        # A revisit with real progress (no unchanged) settles the next revisit AND still reports to the lead.
        next_msg = records.message_id({**records.read(self.state, THREAD), "tries": 1})
        records.change(self.state, THREAD, lambda data: {**data, "state": records.FIRED, "message": next_msg, "tries": 1})
        self.finish_via_relay(job_id=43, message=next_msg, revisit={"minutes": 5}, phase="第一批跑完，继续等")
        self.assertEqual(records.read(self.state, THREAD)["round"], 3)
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["thread_end"])

    def test_first_turn_scheduling_revisit_still_reports_to_lead(self):
        first_on(self)
        records.change(self.state, THREAD, lambda _: None)
        self.finish_via_relay(job_id=44, message="om_start", revisit={"minutes": 10}, phase="已提交训练")
        self.assertEqual(records.read(self.state, THREAD)["round"], 1)
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["thread_end"])

    def test_a_retried_quiet_look_writes_no_receipt_while_a_retried_progress_look_reports(self):
        first_on(self)
        original = job_key(self.message, 41)
        write_job(self.state, original, topic_id=THREAD, chat_id=CHAT, job_id=41, message_id=self.message,
                  status="failed", auto_retry_state="queued")
        self.finish_via_relay(job_id=42, message="auto-retry-41-1", retry_of=original,
                              unchanged=True, revisit={"minutes": 5})
        self.assertEqual(project_loop.unread(self.state, PID), [])
        self.assertEqual(records.read(self.state, THREAD)["round"], 2)
        self.assertEqual(records.read(self.state, THREAD)["set_by"], job_key(self.message, 42))
        # A retried look that found progress (no unchanged) still writes thread_end.
        next_msg = records.message_id({**records.read(self.state, THREAD), "tries": 1})
        records.change(self.state, THREAD, lambda data: {**data, "state": records.FIRED, "message": next_msg, "tries": 1})
        orig2 = job_key(next_msg, 43)
        write_job(self.state, orig2, topic_id=THREAD, chat_id=CHAT, job_id=43, message_id=next_msg,
                  status="failed", auto_retry_state="queued")
        self.finish_via_relay(job_id=44, message="auto-retry-43-1", retry_of=orig2,
                              revisit={"minutes": 5}, phase="阶段指标达标")
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["thread_end"])


class RetryHeldTest(Loop):
    """A member's turn failed on a rate limit with its automatic retry to come: no receipt until the retry ends, or until it
    will not come."""

    def setUp(self):
        super().setUp()
        self.autowake()
        self.thread(THREAD, "迁移", 41)
        self.key = job_key("om_t1", 41)

    def limited(self, **fields):
        record = {"status": "failed", "failure_code": "rate_limited", "auto_retry_state": "pending",
                  "auto_retry_kind": "rate_limited", "auto_retry_at": NOW + 600, "auto_retry_attempt": 1, **fields}
        write_job(self.state, self.key, topic_id=THREAD, chat_id=CHAT, job_id=41, message_id="om_t1",
                  **{name: value for name, value in record.items() if value is not None})
        project_loop.after_runner(self.logs.append, self.state, make_job(job_id=41, chat_id=CHAT, message_id="om_t1",
                                                                         topic_id=THREAD))

    def retry_ends(self, status="done", **fields):
        message = "auto-retry-41-1"
        write_job(self.state, job_key(message, 42), topic_id=THREAD, chat_id=CHAT, job_id=42, message_id=message,
                  status=status, retry_of=self.key, final_text="迁完了", **fields)
        project_loop.after_runner(self.logs.append, self.state, make_job(job_id=42, chat_id=CHAT, message_id=message,
                                                                         topic_id=THREAD))

    def texts(self):
        return [item["text"] for item in project_loop.unread(self.state, PID)]

    def test_off_the_failure_is_a_receipt_and_wakes_the_lead_at_once(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.limited()
            self.assertEqual(len(self.texts()), 1)
            self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)

    def test_on_the_retrys_end_is_the_receipt_and_the_failure_none(self):
        first_on(self)
        self.limited()
        self.assertEqual(self.texts(), [])
        self.assertEqual([item["key"] for item in self.reload()[project_loop.RETRY_HELD]], [self.key])
        self.loop.tick(NOW + 5)
        self.assertEqual((self.queued, self.texts()), ([], []))  # Still to come: nothing.
        write_job(self.state, self.key, auto_retry_state="queued", retried_by="auto-retry-41-1")
        self.loop.tick(NOW + 700)
        self.assertNotIn(project_loop.RETRY_HELD, self.reload())  # Let go: the retry tells it.
        self.assertEqual(self.texts(), [])
        self.retry_ends()
        [text] = self.texts()
        self.assertIn("任务 #42 做完", text)
        self.loop.tick(NOW + 710)
        self.assertEqual(len(self.queued), 1)

    def test_a_retry_that_gives_up_is_told_as_any_failure(self):
        first_on(self)
        self.limited()
        write_job(self.state, self.key, auto_retry_state="queued", retried_by="auto-retry-41-1")
        self.retry_ends(status="failed")  # Its own retry did not come: the chain gave up.
        [text] = self.texts()
        self.assertIn("任务 #42 停住了", text)

    def test_a_retry_that_will_not_come_gets_the_receipt_then(self):
        first_on(self)
        self.limited()
        write_job(self.state, self.key, auto_retry_state="cancelled", auto_retry_note="model_switch")
        self.loop.tick(NOW + 5)
        [text] = self.texts()
        self.assertIn("任务 #41 停住了", text)
        self.assertNotIn(project_loop.RETRY_HELD, self.reload())
        self.loop.tick(NOW + 10)
        self.assertEqual(len(self.texts()), 1)  # Once.

    def test_a_newer_turn_that_took_over_leaves_it_to_that_turns_end(self):
        first_on(self)
        self.limited()
        write_job(self.state, self.key, auto_retry_state="cancelled", auto_retry_note="new_message")
        self.loop.tick(NOW + 5)
        self.assertEqual(self.texts(), [])
        self.assertNotIn(project_loop.RETRY_HELD, self.reload())

    def test_the_pack_says_the_retry_is_coming(self):
        first_on(self)
        self.limited()
        self.assertIn("已排自动重试", project_lead.member_row(self.state, THREAD)["status"])
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.assertEqual(project_lead.member_row(self.state, THREAD)["status"], "停住了")


class WakeTest(Loop):
    """Which receipts wake the lead, and when, with 话题优先 on."""

    def setUp(self):
        super().setUp()
        self.autowake()
        self.thread(THREAD, "迁移", 41)
        self.thread(OTHER, "对账", 42)

    def ended(self, status="done", at=NOW):
        """THREAD's turn #41 ended with ``status``: its job record and its receipt as after_runner writes it."""
        write_job(self.state, "k-t41", topic_id=THREAD, chat_id=CHAT, job_id=41, message_id="om_t41", status=status)
        words = {"done": "做完", "failed": "停住了", "cancelled": "已停止"}[status]
        return project_lead.add_receipt(self.state, PID, "thread_end", f"T41 的任务 #41 {words}：迁完了", thread=THREAD, at=at)

    def other(self, status="running"):
        write_job(self.state, "k-o42", topic_id=OTHER, chat_id=CHAT, job_id=42, message_id="om_o42", status=status)

    def test_off_every_receipt_wakes_as_before(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.other()
            self.receipt("joined", "整理专项把话题归进了这个专项")
            self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)

    def test_a_topic_taken_in_or_let_go_wakes_nobody(self):
        first_on(self)
        self.receipt("joined", "整理专项把话题归进了这个专项")
        self.receipt("left", "用户把话题移出了这个专项")
        self.loop.tick(NOW + 5)
        self.assertEqual(self.queued, [])
        self.assertEqual(len(project_loop.unread(self.state, PID)), 2)  # Kept for the next wake-up.
        self.ended()
        self.loop.tick(NOW + 10)
        self.assertEqual(len(self.queued), 1)

    def test_the_owners_word_wakes_the_lead_only_while_another_line_is_at_work(self):
        first_on(self)
        write_job(self.state, "k-t41", topic_id=THREAD, chat_id=CHAT, job_id=41, message_id="om_t41", status="running")
        project_loop.heard(self.state, THREAD, "先别动 orders 表")
        self.loop.tick(NOW + 5)
        self.assertEqual(self.queued, [])  # His own topic is the only one at work: its end wakes the lead.
        self.other("queued")
        self.loop.tick(NOW + 10)
        self.assertEqual(len(self.queued), 1)

    def test_a_done_end_waits_for_the_other_lines_two_minutes_at_most(self):
        first_on(self)
        self.other()
        self.ended()
        for after in (5, 60, 115):
            self.loop.tick(NOW + after)
        self.assertEqual(self.queued, [])
        self.loop.tick(NOW + project_loop.GATHER_SECONDS + 1)
        self.assertEqual(len(self.queued), 1)

    def test_the_other_line_ending_wakes_the_lead_once_for_both(self):
        first_on(self)
        self.other()
        self.ended()
        self.loop.tick(NOW + 5)
        self.other("done")
        project_lead.add_receipt(self.state, PID, "thread_end", "T42 的任务 #42 做完：对上了", thread=OTHER, at=NOW + 30)
        self.loop.tick(NOW + 35)
        self.assertEqual(len(self.queued), 1)
        self.assertEqual(len(project_lead.take_receipts(self.state, PID, self.queued[0][0])), 2)

    def test_alone_a_done_end_wakes_at_once(self):
        first_on(self)
        self.ended()
        self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)

    def test_a_failure_or_a_stop_wakes_at_once_while_others_run(self):
        first_on(self)
        self.other()
        self.ended("failed")
        self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)
        write_job(self.state, projects.wake_id(PID, 1), topic_id=LEAD, chat_id=CHAT, job_id=1, message_id=projects.wake_id(PID, 1),
                  status="done")
        project_lead.take_receipts(self.state, PID, projects.wake_id(PID, 1))
        self.ended("cancelled", at=NOW + 20)
        self.loop.tick(NOW + 25)
        self.assertEqual(len(self.queued), 2)

    def test_off_a_done_end_wakes_at_once_while_others_run(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.other()
            self.ended()
            self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)

class AskedReceiptTest(Case):
    """话题优先 with 专项的问题分流 off: a member turn that ends waiting for the owner leaves its lead a quiet ``asked``."""

    def setUp(self):
        super().setUp()
        self.thread(THREAD, "训练", 41)

    def ask(self, job_id=43, **checkpoint):
        path = self.state / f"checkpoint-{job_id}.json"
        write_json(path, checkpoint)
        write_job(self.state, job_key(f"om_{job_id}", job_id), topic_id=THREAD, chat_id=CHAT, job_id=job_id,
                  message_id=f"om_{job_id}", status="waiting_user", checkpoint_path=str(path), final_text="要你定。")
        project_loop.after_runner(self.logs.append, self.state,
                                  make_job(job_id=job_id, chat_id=CHAT, message_id=f"om_{job_id}", topic_id=THREAD))

    def test_it_is_told_and_wakes_no_one(self):
        first_on(self)
        self.ask(questions=[{"id": "q1", "header": "扩几台", "question": "扩几台？"}])
        pending = project_loop.unread(self.state, PID)
        self.assertEqual([item["kind"] for item in pending], ["asked"])
        self.assertIn("在等用户回答：扩几台", pending[0]["text"])
        self.assertEqual(project_loop.rousing(self.state, self.reload(), pending), [])

    def test_with_the_triage_on_a_question_held_for_the_lead_adds_nothing(self):
        first_on(self)
        write_json(self.state / "questions" / "h1.json",
                   {"token": "h1", "topic_id": THREAD, "chat_id": CHAT, "job_id": 43, "status": "pending",
                    "triage": {"state": "held", "at": NOW, "deadline": NOW + 60, "project": PID}})
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1"}):
            self.ask(questions=[{"id": "q1", "header": "扩几台"}])
        self.assertEqual(project_loop.unread(self.state, PID), [])  # Its ``question`` receipt tells the lead.

    def test_with_the_triage_on_a_question_sent_to_the_owner_straight_is_told(self):
        first_on(self)
        write_json(self.state / "questions" / "o1.json",
                   {"token": "o1", "topic_id": THREAD, "chat_id": CHAT, "job_id": 43, "status": "pending"})
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1"}):
            self.ask(questions=[{"id": "q1", "header": "扩几台", "kind": "owner_asked"}])
        pending = project_loop.unread(self.state, PID)
        self.assertEqual([item["kind"] for item in pending], ["asked"])
        self.assertIn("在等用户回答：扩几台", pending[0]["text"])

    def test_off_nothing_as_before(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "0"}):
            self.ask(questions=[{"id": "q1", "header": "扩几台"}])
        self.assertEqual(project_loop.unread(self.state, PID), [])


class StaleAskTest(Loop):
    """话题优先 with a card of the lead's own project_ask still waiting: the owner went on in a member topic instead (his word
    there, or that topic's question put to him straight), so the card may be settled or stale. The lead is woken once a card
    to look at it again (close it with project_ask_close or keep it); with no such card the old quiet rules hold, and the
    same card never wakes it twice."""

    CARD = "a" * 16

    def setUp(self):
        super().setUp()
        self.autowake()
        first_on(self)
        self.thread(THREAD, "迁移", 41)

    def lead_asks(self, token=CARD, job_id=1, status="pending", origin=project_loop.ASK_ORIGIN):
        """The lead's turn ``job_id`` asked the owner a card ``token`` and waits for it."""
        key = f"lead-ask-{job_id}"
        write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=job_id, message_id=key, status="waiting_user")
        write_json(self.state / "questions" / f"{token}.json",
                   {"token": token, "topic_id": LEAD, "chat_id": CHAT, "job_id": job_id, "job_key": key, "status": status,
                    "origin": origin, "created_at": NOW - 600, "questions": [{"id": "scope", "header": "剩下的题按哪个范围扫"}]})

    def member_runs(self):
        write_job(self.state, "k-t41", topic_id=THREAD, chat_id=CHAT, job_id=41, message_id="om_t41", status="running")

    def member_asks_owner(self, job_id=43):
        """The member's turn ends waiting for the owner on a question of the kinds that are his (owner_asked): with the triage
        on it goes to him straight, never held for the lead."""
        path = self.state / f"checkpoint-{job_id}.json"
        write_json(path, {"questions": [{"id": "q1", "header": "分析脚本改哪几处", "kind": "owner_asked"}]})
        write_json(self.state / "questions" / f"m{job_id}.json",
                   {"token": f"m{job_id}", "topic_id": THREAD, "chat_id": CHAT, "job_id": job_id, "status": "pending"})
        write_job(self.state, job_key(f"om_{job_id}", job_id), topic_id=THREAD, chat_id=CHAT, job_id=job_id,
                  message_id=f"om_{job_id}", status="waiting_user", checkpoint_path=str(path), final_text="要你定。")
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_TRIAGE": "1"}):
            project_loop.after_runner(self.logs.append, self.state,
                                      make_job(job_id=job_id, chat_id=CHAT, message_id=f"om_{job_id}", topic_id=THREAD))

    def lead_reads(self, n):
        """The lead's ``n``-th wake-up ran and read its receipts."""
        message = projects.wake_id(PID, n)
        write_job(self.state, message, topic_id=LEAD, chat_id=CHAT, job_id=100 + n, message_id=message, status="done")
        project_lead.take_receipts(self.state, PID, message)

    def test_the_owners_word_in_a_member_wakes_the_lead_once_for_its_card(self):
        self.lead_asks()
        self.member_runs()
        project_loop.heard(self.state, THREAD, "假阴先统计，关键看出包比例和假阳比例")
        self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)  # His topic is the only one at work, yet the card may be stale now.
        self.assertEqual(self.reload()[project_loop.RECHECKED], [f"{self.CARD}@{THREAD}"])
        self.lead_reads(1)
        project_loop.heard(self.state, THREAD, "再补一句：全 0 题也看看")
        self.loop.tick(NOW + 10)
        self.member_asks_owner()
        self.loop.tick(NOW + 15)
        self.assertEqual(len(self.queued), 1)  # The same card: no second wake for it.
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["owner_said", "asked"])

    def test_a_members_question_sent_to_the_owner_straight_wakes_it_too(self):
        self.lead_asks()
        self.member_asks_owner()
        self.assertEqual([item["kind"] for item in project_loop.unread(self.state, PID)], ["asked"])
        self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)

    def test_a_new_card_is_looked_at_again(self):
        self.lead_asks()
        project_loop.heard(self.state, THREAD, "先这样")
        self.loop.tick(NOW + 5)
        self.lead_reads(1)
        write_json(self.state / "questions" / f"{self.CARD}.json",
                   {"token": self.CARD, "topic_id": LEAD, "chat_id": CHAT, "job_id": 1, "status": "cancelled",
                    "origin": project_loop.ASK_ORIGIN})  # Closed with project_ask_close: its turn goes on.
        write_job(self.state, "lead-ask-1", topic_id=LEAD, chat_id=CHAT, job_id=1, message_id="lead-ask-1", status="continued")
        self.lead_asks("b" * 16, job_id=2)
        project_loop.heard(self.state, THREAD, "这张也定了")
        self.loop.tick(NOW + 10)
        self.assertEqual(len(self.queued), 2)

    def close(self, token, job_id):
        """The lead closed its card ``token`` with project_ask_close: its turn ``job_id`` goes on."""
        write_json(self.state / "questions" / f"{token}.json",
                   {"token": token, "topic_id": LEAD, "chat_id": CHAT, "job_id": job_id, "status": "cancelled",
                    "origin": project_loop.ASK_ORIGIN})
        write_job(self.state, f"lead-ask-{job_id}", topic_id=LEAD, chat_id=CHAT, job_id=job_id,
                  message_id=f"lead-ask-{job_id}", status="continued")

    def test_a_card_is_looked_at_again_for_each_member_topic_he_goes_on_in(self):
        # 2026-12-09 review: his word in T41 marked both cards, so when he settled the second one's matter in T42 the
        # lead was not woken and the card waited for T42's turn to end.
        self.thread(OTHER, "压测", 42)
        self.lead_asks("a" * 16, job_id=1)
        self.lead_asks("d" * 16, job_id=2)
        project_loop.heard(self.state, THREAD, "T41 这边我定了：先统计假阴")
        self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)
        self.lead_reads(1)
        self.close("a" * 16, 1)  # That card was about T41; the other one stays.
        write_job(self.state, "k-o42", topic_id=OTHER, chat_id=CHAT, job_id=42, message_id="om_o42", status="running")
        project_loop.heard(self.state, OTHER, "T42 用 3 台机器压就行")
        self.loop.tick(NOW + 10)
        self.assertEqual(len(self.queued), 2)
        self.lead_reads(2)
        project_loop.heard(self.state, OTHER, "再补一句")  # The same card and topic: looked at already.
        self.loop.tick(NOW + 15)
        self.assertEqual(len(self.queued), 2)

    def test_only_the_cards_its_state_pack_shows_count_as_looked_at(self):
        tokens = [f"{n:x}" * 16 for n in range(project_lead.ASKS_SHOWN + 2)]
        for job_id, token in enumerate(tokens, 1):
            self.lead_asks(token, job_id=job_id)
        project_loop.heard(self.state, THREAD, "先这样")
        self.loop.tick(NOW + 5)
        self.assertEqual(len(self.queued), 1)
        said = project_lead.add_receipt(self.state, PID, "owner_said", "用户在 T41 里说：先这样", thread=THREAD)
        shown = project_lead.asks_block(self.state, self.reload(), [said])
        self.assertEqual([token in shown for token in tokens], [False, False] + [True] * project_lead.ASKS_SHOWN)
        self.lead_reads(1)
        # He closes the two newest: the two oldest come into the pack, and the lead never saw them.
        self.close(tokens[-1], len(tokens))
        self.close(tokens[-2], len(tokens) - 1)
        project_loop.heard(self.state, THREAD, "还是这样")
        self.loop.tick(NOW + 10)
        self.assertEqual(len(self.queued), 2)

    def test_without_a_card_waiting_the_old_quiet_holds(self):
        for name, card in (("no card", None), ("answered", {"status": "answered"}),
                           ("not the lead's project_ask", {"origin": ""})):
            with self.subTest(name):
                self.queued.clear()
                for path in (self.state / "questions").glob("*.json"):
                    path.unlink()
                for item in project_loop.unread(self.state, PID):
                    project_lead.settle_receipt(self.state, PID, item["id"], "test reset")
                if card is not None:
                    self.lead_asks(**card)
                self.member_runs()
                project_loop.heard(self.state, THREAD, "先别动 orders 表")
                self.member_asks_owner()
                self.loop.tick(NOW + 5)
                self.assertEqual(self.queued, [])
                self.assertNotIn(project_loop.RECHECKED, self.reload())

    def test_the_wake_up_says_to_check_the_card_against_what_he_said(self):
        self.lead_asks()
        said = project_lead.add_receipt(self.state, PID, "owner_said", "用户在 T41 里说：假阴先统计", thread=THREAD)
        pack = project_lead.state_pack(self.state, self.reload(), "lead-wake", full=False, receipts=[said])
        self.assertIn(f"token={self.CARD}", pack)
        self.assertIn(project_lead.RECHECK_ASKS.format(where="T41"), pack)
        quiet = project_lead.state_pack(self.state, self.reload(), "lead-wake", full=False, receipts=[])
        self.assertNotIn("project_ask_close 收掉（reason 写他在哪说的）", quiet)


class RestingTest(Loop):
    """话题优先: a project with a member turn's end waiting for its retry does not fold away, and a topic stopped by its lead
    counts as taken over (its held end is not written again)."""

    def test_a_held_end_keeps_it_from_resting(self):
        record = {**self.reload(), project_loop.RETRY_HELD: [{"key": "k", "topic": THREAD, "at": 1.0}]}
        self.assertFalse(project_loop.resting(self.state, record, []))

    def test_stopped_is_taken_over(self):
        self.assertIn("stopped", project_loop.TAKEN_OVER)


if __name__ == "__main__":
    unittest.main()
