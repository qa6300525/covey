"""Supplements: a message for a running task reaches its turn once.

The supplement form, delivery states and receipts, the Claude and remote controls, and
messages that queue behind a task and turn into a supplement of the right turn.
"""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import quiet
from support.cards import remember_browse_card, text_of, walk_dicts
from support.fake_backends import RecordingBackend
from support.fake_lark import FakeCardKit
from support.processes import leftover_check
from support.world import QuestionFixture, TopicFixture, acknowledging_lanes, harness_app, wait_for
from support.records import run_files

from covey.app import runner_ipc
from covey.app.turns import detached, runner_spawn
from covey.app.submission import queue_hint
from covey.backends.claude.control import ClaudeControl
from covey.cards.steer_receipts import (CHECK_KIND, REQUEUE_KIND, WITHDRAW_KIND, history_lines, receipt_card,
                                                 stage_line)
from covey.app.steer.steer_forms import STEER_CLOSED
from covey.app.steer.steer_receipts_flow import REQUEUE_IN_FLIGHT
from covey.cards.streaming import STEER_LABEL, build_stop_action_row, steer_label
from covey.core import run_dir as rd
from covey.core.deliveries import (REQUEUE, delivery_path, end_unread, offers, read_delivery, reconcile,
                                            save_delivery, update_delivery)
from covey.core.harness import HarnessCapabilities, JobCancelled
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.steer import SteerNotReady, SteerRefused, SteerUncertain
from covey.app.runner_ipc import RunnerLink

setUpModule, tearDownModule = leftover_check()


class ClaudeSteerTest(unittest.TestCase):
    def control(self):
        sent, events = [], []
        process = SimpleNamespace(send=sent.append)
        state = SimpleNamespace(submit=lambda _: None, session_id="s")
        return ClaudeControl(process, state, lambda kind, data: events.append((kind, data))), sent, events

    def test_refusals_send_nothing_and_say_why(self):
        control, sent, _ = self.control()
        with self.assertRaisesRegex(SteerNotReady, "刚开始"):
            control.steer("more", "e1")  # Before Claude acknowledged the first input: held, not refused.
        control.accepting_steer = True
        control.user_requests.add("q")
        with self.assertRaisesRegex(SteerRefused, "回答"):
            control.steer("more", "e1")
        control.user_requests.clear()
        control.accepting_steer, control.closing = False, True
        with self.assertRaisesRegex(SteerRefused, "收尾") as closing:
            control.steer("more", "e1")
        self.assertNotIsInstance(closing.exception, SteerNotReady)
        self.assertEqual(sent, [])

    def test_a_pending_question_marks_the_turn_as_awaiting_an_answer(self):
        control, _, _ = self.control()
        self.assertFalse(control.awaiting_answer)
        control.user_requests.add("q")
        self.assertTrue(control.awaiting_answer)

    def test_the_replayed_supplement_reports_that_the_model_took_it(self):
        control, sent, events = self.control()
        control.accepting_steer = True
        control.steer("more", "e1")
        input_id = sent[0]["uuid"]
        control.accept({"type": "user", "uuid": "other"})
        control.accept({"type": "user", "uuid": input_id})
        control.accept({"type": "user", "uuid": input_id})
        self.assertEqual(events, [("steer_read", {"event_id": "e1"})])


class AwaitingAnswerTest(unittest.TestCase):
    def test_claude_reports_a_pending_question(self):
        # Another backend's control (MASO's, its extension's test) says the same through ``awaiting_answer``.
        for cls, field in ((ClaudeControl, "user_requests"),):
            control = cls.__new__(cls)
            setattr(control, field, {})
            self.assertFalse(control.awaiting_answer)
            setattr(control, field, {"q": {}})
            self.assertTrue(control.awaiting_answer)


class RemoteSteerTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = run_files(Path(tmp.name), folders=(rd.INBOX, rd.ACKS))

    def answer(self, **ack):
        def respond():
            for _ in range(200):
                ops = list((self.directory / rd.INBOX).glob("*.json"))
                if ops:
                    op = json.loads(ops[0].read_text())
                    ops[0].unlink()
                    rd.ack(self.directory, op["id"], **ack)
                    return
                time.sleep(0.02)
        thread = threading.Thread(target=respond)
        thread.start()
        self.addCleanup(thread.join, 5)

    def test_a_runner_refusal_and_failure_stay_apart(self):
        control = runner_ipc.RemoteControl(self.directory, True)
        self.answer(ok=False, error="任务正在等待回答问题，请先回答", refused=True)
        with self.assertRaisesRegex(SteerRefused, "等待回答"):
            control.steer("more", "e1")
        self.answer(ok=False, error="RuntimeError", refused=False)
        with self.assertRaises(SteerUncertain):
            control.steer("more", "e2")
        # Without "refused" (runners from before it, gone since 0.2.0): may have reached the task, never sent again.
        self.answer(ok=False, error="当前不能补充")
        with self.assertRaises(SteerUncertain):
            control.steer("more", "e3")
        self.answer(ok=True, held=True)  # The runner keeps it until its task can take it.
        self.assertEqual(control.steer("more", "e4"), "held")

    def test_a_late_acknowledgement_settles_an_unconfirmed_delivery(self):
        path = self.directory / "delivery.json"
        record = {"status": "uncertain", "op": "123-abcd", "run_dir": str(self.directory), "text": "more", "job_id": 7}
        save_delivery(path, record)
        self.assertEqual(reconcile(path, dict(record))["status"], "uncertain")
        rd.ack(self.directory, "123-abcd", True)
        self.assertEqual(reconcile(path, dict(record))["status"], "sent")
        self.assertEqual(read_delivery(path)["status"], "sent")
        # A settled record never moves back, whatever a stale copy says.
        (self.directory / rd.ACKS / "123-abcd.json").unlink()
        (self.directory / rd.INBOX / "123-abcd.json").write_text("{}")  # By hand: a stale copy, no op id in it.
        run_files(self.directory, exit={})
        self.assertEqual(reconcile(path, dict(record))["status"], "sent")
        # A runner that ended with the request still in its inbox never took it.
        save_delivery(path, record)
        self.assertEqual(reconcile(path, dict(record))["status"], "refused")


class DeliveryTransitionTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "delivery.json"
        save_delivery(self.path, {"status": "submitting", "text": "x"})

    def test_a_record_never_moves_back_and_stamps_sent_once(self):
        self.assertEqual(update_delivery(self.path, status="read", read_at=2.0)["status"], "read")
        sent_at = read_delivery(self.path)["sent_at"]
        self.assertIsNone(update_delivery(self.path, status="sent"))  # Claude's replay came first.
        self.assertIsNone(update_delivery(self.path, status="held"))
        self.assertEqual(read_delivery(self.path)["status"], "read")
        self.assertEqual(read_delivery(self.path)["sent_at"], sent_at)
        self.assertEqual(update_delivery(self.path, receipt={"kind": "browse"})["receipt"], {"kind": "browse"})

    def test_held_only_replaces_submitting_and_final_states_stay(self):
        self.assertEqual(update_delivery(self.path, status="held")["status"], "held")
        self.assertEqual(update_delivery(self.path, status="withdrawn")["status"], "withdrawn")
        for status in ("sent", "read", "refused", "uncertain", "held"):
            self.assertIsNone(update_delivery(self.path, status=status))
        self.assertIsNone(update_delivery(self.path.with_name("missing.json"), status="sent"))

    def test_a_task_that_ended_marks_only_its_unread_supplements(self):
        # #1773 was stopped at 12:36 with a supplement still "sent": its receipt kept saying 已补充到.
        root = self.path.parent
        records = {"unread": {"status": "sent"}, "read": {"status": "read"}, "merged": {"status": "sent", "merged": True},
                   "other": {"status": "sent", "job_key": "om_other"}}
        for name, record in records.items():
            save_delivery(root / "interaction-deliveries" / (name + ".json"),
                          {"job_key": "om_run", "job_id": 1773, "text": "x", **record})
        ended = end_unread(root, "om_run")
        self.assertEqual([r["status"] for r in ended], ["sent"])
        unread = read_delivery(root / "interaction-deliveries" / "unread.json")
        self.assertTrue(unread["target_ended"])
        self.assertIn("模型读到", unread["error"])
        for name in ("read", "merged", "other"):
            self.assertNotIn("target_ended", read_delivery(root / "interaction-deliveries" / (name + ".json")))
        self.assertEqual(end_unread(root, "om_run"), [])  # Once.
        late = update_delivery(root / "interaction-deliveries" / "unread.json", status="read", read_at=3.0)
        self.assertNotIn("target_ended", late)  # A read after all wins.

    def test_the_end_of_a_task_skips_records_written_before_it_started(self):
        root = self.path.parent
        old, new = root / "interaction-deliveries" / "old.json", root / "interaction-deliveries" / "new.json"
        for path in (old, new):
            save_delivery(path, {"job_key": "om_run", "job_id": 1, "text": "x", "status": "sent"})
        started = time.time()
        os.utime(old, (started - 3600, started - 3600))  # Last written an hour before the turn began.
        self.assertEqual(len(end_unread(root, "om_run", started)), 1)
        self.assertNotIn("target_ended", read_delivery(old))
        self.assertTrue(read_delivery(new)["target_ended"])

    def test_the_records_written_since_a_turn_began_are_looked_at_side_by_side_in_name_order(self):
        """T1130: a stopped turn's end stat'ed 776 records one by one, 1 s on the network disk; side by side the same ones come back."""
        from covey.core import deliveries
        folder, started = self.path.parent / "interaction-deliveries", time.time()
        names = [f"r{n:02d}" for n in range(3 * deliveries.STAT_THREADS)]
        for n, name in enumerate(names):
            save_delivery(folder / (name + ".json"), {"job_key": "om_run", "job_id": 1, "text": "x", "status": "sent"})
            if n % 3 == 0:
                os.utime(folder / (name + ".json"), (started - 3600, started - 3600))
        found = [path.stem for path in deliveries.written_since(self.path.parent, started - 60)]
        self.assertEqual(found, [name for n, name in enumerate(names) if n % 3])
        self.assertEqual(deliveries.written_since(self.path.parent / "none", 0), [])


class ReceiptCardTest(unittest.TestCase):
    def test_the_timeline_reads_in_the_order_things_happened(self):
        # #277 listed 等任务准备好 last though it came second.
        record = {"status": "read", "job_id": 277, "text": "x", "saved_at": 100.0, "held_at": 100.5, "sent_at": 107.0,
                  "read_at": 112.0, "topic_id": "t", "token": "a" * 64}
        line = history_lines(record)
        self.assertEqual([line.index(w) for w in ("已保存", "等任务准备好", "已送到", "模型已读取")],
                         sorted(line.index(w) for w in ("已保存", "等任务准备好", "已送到", "模型已读取")))

    def test_a_received_supplement_says_the_model_reads_it_once_its_step_ends(self):
        # Repo review U6: #1052 and #1078 were read 45 minutes after "✓ 已送到": both came while a foreground
        # subagent ran, and Claude Code takes queued input in only once the step it is on returns.
        record = {"status": "sent", "job_id": 1190, "text": "x", "saved_at": 1.0, "sent_at": 2.0,
                  "topic_id": "t", "token": "a" * 64}
        card = text_of(receipt_card(record))
        self.assertIn("**已补充到这一轮** · 已送到 · 做完这一步就读到", card)
        self.assertIn("（命令或子任务）结束后读取", card)
        read = text_of(receipt_card({**record, "status": "read", "read_at": 3.0}))
        self.assertIn("· 模型已读取", read)
        self.assertNotIn("当前一步结束后读到", read)

    def test_one_line_with_details_and_a_check_button_only_while_unconfirmed(self):
        record = {"status": "sent", "job_id": 252, "text": "第一行\n第二行", "saved_at": 1.0, "sent_at": 2.0,
                  "topic_id": "t", "token": "a" * 64}
        card = receipt_card(record, source="来源：#253 排队的消息")
        self.assertIn("**已补充到这一轮**，不再单独排队", text_of(card))
        self.assertIn("已送到", text_of(card))
        self.assertNotIn(CHECK_KIND, text_of(card))
        self.assertNotIn("排队中", text_of(card))
        self.assertIn(CHECK_KIND, text_of(receipt_card({**record, "status": "uncertain", "error": "超时"})))
        read = receipt_card({**record, "status": "read", "read_at": 3.0})
        self.assertIn("模型已读取", text_of(read))
        ended = receipt_card({**record, "status": "uncertain", "target_ended": True, "requeue": {"text": "x"}})
        self.assertIn(REQUEUE_KIND, text_of(ended))

    def test_a_supplement_its_task_ended_without_reading_offers_requeue(self):
        record = {"status": "sent", "job_id": 1773, "text": "x", "saved_at": 1.0, "sent_at": 2.0, "ended_at": 3.0,
                  "target_ended": True, "topic_id": "t", "token": "a" * 64, "requeue": {"text": "x"}}
        card = text_of(receipt_card(record))
        self.assertIn("这一轮已结束，模型没有读到这条补充", card)
        self.assertNotIn("已补充到", card)
        self.assertIn("任务结束，模型未读取", card)
        self.assertIn(REQUEUE_KIND, card)
        self.assertNotIn(REQUEUE_KIND, text_of(receipt_card({**record, "target_ended": False})))
        self.assertEqual(stage_line(record), "任务已结束，模型没有读到")  # The text reply of a click.
        self.assertEqual(stage_line({**record, "target_ended": False}), "已送到 · 做完这一步就读到")
        self.assertEqual(stage_line({**record, "merged": True}), "已送到 · 做完这一步就读到")
        unread = {**record, "target_ended": False, "reads": True}
        self.assertIn(CHECK_KIND, text_of(receipt_card(unread)))  # Its task may end outside the worker.
        self.assertNotIn(CHECK_KIND, text_of(receipt_card({**unread, "reads": False})))
        self.assertNotIn(CHECK_KIND, text_of(receipt_card({**unread, "merged": True})))
        self.assertNotIn(CHECK_KIND, text_of(receipt_card(record)))

    def test_offers_follow_the_record(self):
        from covey.core.deliveries import CHECK, REQUEUE, WITHDRAW, offers
        again = {"text": "x"}
        self.assertEqual(offers({"status": "held", "requeue": again}), {WITHDRAW})
        self.assertEqual(offers({"requeue": again}), {CHECK})  # No status yet: submitting.
        self.assertEqual(offers({"status": "uncertain", "target_ended": True, "requeue": again}), {CHECK, REQUEUE})
        self.assertEqual(offers({"status": "sent", "reads": True}), {CHECK})
        self.assertEqual(offers({"status": "sent", "reads": True, "merged": True}), set())
        self.assertEqual(offers({"status": "sent", "reads": True, "target_ended": True, "requeue": again}), {REQUEUE})
        self.assertEqual(offers({"status": "withdrawn", "requeue": again}), {REQUEUE})
        self.assertEqual(offers({"status": "refused"}), set())  # Nothing to queue again.
        for done in ({"requeue_state": "uncertain"}, {"requeue_state": "queued", "requeued_job_id": 8}):
            self.assertEqual(offers({"status": "refused", "requeue": again, **done}), set())

    def test_the_receipt_shows_the_buttons_its_record_offers(self):
        from covey.core.deliveries import CHECK, REQUEUE, WITHDRAW, offers
        kinds = ((WITHDRAW, WITHDRAW_KIND), (CHECK, CHECK_KIND), (REQUEUE, REQUEUE_KIND))
        for status, merged, ended, reads, again, state, requeued in itertools.product(
                ("submitting", "held", "sent", "read", "refused", "uncertain", "withdrawn"), (False, True),
                (False, True), (False, True), (None, {"text": "x"}), ("", "submitting", "uncertain", "queued"),
                (None, 8)):
            record = {"status": status, "merged": merged, "target_ended": ended, "reads": reads, "requeue": again,
                      "requeue_state": state, "requeued_job_id": requeued, "job_id": 7, "text": "x", "token": "a" * 64}
            shown = [node["value"]["kind"] for node in walk_dicts(receipt_card(record)) if node.get("tag") == "button"]
            self.assertEqual(shown, [kind for offer, kind in kinds if offer in offers(record)], record)

    BASE = {"job_id": 431, "text": "x", "saved_at": 1.0, "topic_id": "t", "token": "a" * 64}
    UNREAD = {"status": "sent", "sent_at": 2.0, "target_ended": True, "ended_at": 3.0}

    def test_a_supplement_queued_again_by_a_click_says_where_it_went_and_asks_nothing_more(self):
        # 2026-11-22 (T651): after a click on 重新排队 the receipt kept its band (停住了, 要你做 在话题里再发一次) above
        # 已重新排队为任务 #433; only a message that went in as it arrived lost it once queued.
        again = {"requeue": {"text": "x"}, "requeue_state": "queued", "requeued_job_id": 433}
        cases = (({"status": "refused", "error": "任务已结束"}, "**上一轮没有收到这条补充**"),
                 (self.UNREAD, "**上一轮结束前没有读到这条补充**"),
                 ({"status": "withdrawn", "withdrawn_at": 2.0}, "**已撤回**，这条补充没有发出"),
                 ({"status": "uncertain", "target_ended": True, "error": "任务 #431 已结束，无法确认是否收到这条补充"},
                  "**补充送达未确认**"))
        for fields, lead in cases:
            with self.subTest(fields["status"]):
                card = receipt_card({**self.BASE, **fields, **again})
                line = next(e for e in card["body"]["elements"] if e.get("element_id") == "steer_receipt_line")
                self.assertEqual(line, {"tag": "markdown", "element_id": "steer_receipt_line",
                                        "content": lead + "，已排成新一轮"})  # The line leads: no band above it.
                self.assertEqual(card["config"]["summary"]["content"], "补充已排成新一轮")
                self.assertNotIn("style", card["config"])  # Not styled: there is no band.
                shown = text_of(card)
                self.assertIn("已重新排队为任务 #433。", shown)
                for words in ("停住了", "要你处理", "要你做", "再发一次", "可重新排队", REQUEUE_KIND):
                    self.assertNotIn(words, shown)

    def test_a_supplement_that_did_not_get_through_asks_for_what_it_needs_without_a_tasks_state_word(self):
        # docs/glossary.md 状态词: 停住了 is a task that did not succeed, and the task this went into may be fine; its line
        # says what became of it and a line of its own what to do (要你做), only what the card's buttons offer. No band
        # (T666, the owner 2026-11-23): 要你处理 · 补充 #431 over the same words as the line was said twice.
        from covey.core.text import literal
        refused = {"status": "refused", "error": "任务已结束"}
        offered = {"requeue": {"text": "x"}}
        cases = ((self.UNREAD, "**这一轮已结束，模型没有读到这条补充**", "在话题里再发一次"),
                 ({**self.UNREAD, **offered}, "**这一轮已结束，模型没有读到这条补充**", "重新排队，或在话题里再发一次"),
                 (refused, "**没有补充进去**：任务已结束", "在话题里再发一次"),
                 ({**refused, **offered}, "**没有补充进去**：任务已结束", "重新排队，或在话题里再发一次"),
                 ({"status": "uncertain", "error": "飞书超时"}, "**补充送达未确认**：飞书超时", "先查送达状态，不会自动重发"),
                 # 重新排队 was clicked and its result is not known: not 再发一次 blindly, it might run twice.
                 ({**refused, **offered, "requeue_state": "uncertain"},
                  "**没有补充进去**：任务已结束；重新排队结果未确认，不会重复排队", "看话题里有没有新任务，没有再发一次"))
        for fields, said, todo in cases:
            with self.subTest(said, todo=todo):
                card = receipt_card({**self.BASE, **fields})
                line, ask = card["body"]["elements"][:2]
                self.assertEqual(line, {"tag": "markdown", "element_id": "steer_receipt_line", "content": said})
                self.assertEqual(ask, {"tag": "markdown", "content": f"<font color='orange'>**要你做**</font>　{literal(todo)}"})
                for words in ("停住了", "要你处理"):
                    self.assertNotIn(words, text_of(card))
                self.assertNotIn("band-line", json.dumps(card))
                self.assertNotIn("style", card["config"])

    def test_a_refusal_without_a_reason_leaves_no_colon_hanging(self):
        self.assertEqual(history_lines({**self.BASE, "status": "refused"}), "已保存 " + time.strftime(
            "%H:%M:%S", time.localtime(1.0)) + " → 没有发出")
        self.assertTrue(history_lines({**self.BASE, "status": "uncertain", "error": "超时"}).endswith("→ 送达未确认：超时"))

    def test_held_and_requeued_notes_reach_the_details_panel(self):
        record = {"status": "held", "job_id": 31, "text": "x", "saved_at": 1.0, "topic_id": "t", "token": "a" * 64}
        held = text_of(receipt_card(record))
        self.assertIn("送入前可以撤回", held)
        self.assertIn(WITHDRAW_KIND, held)
        requeued = text_of(receipt_card({**record, "status": "refused", "requeue": {"text": "x"}, "requeued_job_id": 32}))
        self.assertIn("已重新排队为任务 #32", requeued)
        self.assertNotIn(REQUEUE_KIND, requeued)


class FormSteerTest(TopicFixture, unittest.TestCase):
    """The #252 case: a supplement refused at the start of a task can simply be submitted again."""

    def setUp(self):
        super().setUp()
        self.fast_polling()
        self.receive("om_run", "task")
        self.job = self.app.runtime.jobs.queue.get_nowait()
        self.job.execution_started = True
        self.control = SimpleNamespace(steer=mock.Mock(side_effect=[SteerRefused("任务正在等待回答问题，请先回答"),
                                                                    None]), supports_steer=True)
        self.job.backend_control = self.control
        self.job.progress = SimpleNamespace(card_id="task-card", message_id="task-msg", sequence=1, element_id="answer")
        self.app.runtime.jobs.register(self.job)
        self.ctx_topic = self.topic("om_run")
        self.app.cards.set_task_element = mock.Mock(return_value=True)
        remember_browse_card(self.app, self.ctx_topic, "form-card", "cf")
        self.app.messenger.publish_card = mock.Mock(return_value=True)
        self.value = {"kind": "bridge_steer", "topic_id": self.job.topic_id, "job_id": self.job.job_id}
        self.addCleanup(self.app.runtime.unregister_reply_job, self.job)  # Ends any sender still holding a supplement.
        self.path = delivery_path(self.ctx_topic.state_dir, self.ctx_topic.topic_id, "steer-form-form-card")

    def status(self):
        return (read_delivery(self.path) or {}).get("status")

    def press(self, kind, event_id):
        record = read_delivery(self.path)
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": event_id, "message_id": "form-card",
            "action_value": {"kind": kind, "topic_id": self.ctx_topic.topic_id, "token": record["token"],
                             "job_id": self.job.job_id}})

    def submit(self, event_id):
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": event_id, "message_id": "form-card",
                                                     "action_value": self.value, "form_value": {"supplement": "加一节对比"}})
        return self.app.messenger.publish_card.call_args

    def test_refused_keeps_the_text_on_the_form_and_the_next_submit_delivers_it(self):
        call = self.submit("e1")
        card = text_of(call.args[3])
        self.assertTrue(call.kwargs["update_only"])
        self.assertIn("没有发出", card)
        self.assertIn('"default_value": "加一节对比"', card)
        self.assertIn("提交补充", card)
        path = delivery_path(self.ctx_topic.state_dir, self.ctx_topic.topic_id, "steer-form-form-card")
        self.assertEqual(read_delivery(path)["status"], "refused")
        card = text_of(self.submit("e2").args[3])
        self.assertIn("已补充到这一轮", card)
        self.assertNotIn('"tag": "form"', card)
        self.assertEqual(self.control.steer.call_count, 2)
        self.assertEqual(read_delivery(path)["status"], "sent")
        # The task card names the newest supplement, above the original request.
        element = self.app.cards.set_task_element.call_args
        self.assertEqual(element.kwargs["before"], "current_question")
        self.assertIn("加一节对比", element.args[2]["content"])
        self.submit("e3")  # A repeated callback shows the receipt and never resends.
        self.assertEqual(self.control.steer.call_count, 2)

    def test_a_form_submitted_again_says_once_in_the_thread_that_it_went_in(self):
        # 2026-12-03: a phone kept showing the filled form for 40 s after its receipt was drawn, and the owner submitted
        # it twice more while the supplement was already in. A repeat sends nothing again and says so in the thread.
        self.control.steer.side_effect = None
        self.app.messenger.reply = mock.Mock(return_value=True)
        self.submit("e1")
        self.assertEqual(self.status(), "sent")
        self.app.messenger.reply.assert_not_called()  # The first submit shows its receipt alone.
        self.submit("e2")
        self.submit("e3")
        self.assertEqual(self.control.steer.call_count, 1)
        self.assertIn("已补充到这一轮", text_of(self.app.messenger.publish_card.call_args.args[3]))
        texts = [c.args[2] for c in self.app.messenger.reply.call_args_list]
        self.assertTrue(texts and all("已经送进这一轮" in t and "不用再提交" in t for t in texts), texts)
        # One key for the form: Feishu sends the line once however often it is submitted.
        self.assertEqual(len({c.args[3] for c in self.app.messenger.reply.call_args_list}), 1)

    def test_a_refused_supplement_submitted_again_says_nothing_extra(self):
        self.app.messenger.reply = mock.Mock(return_value=True)
        self.submit("e1")
        self.submit("e2")  # Refused first, then delivered: an ordinary first delivery.
        self.assertEqual(self.status(), "sent")
        self.app.messenger.reply.assert_not_called()

    def test_a_runner_opens_the_form_before_its_backend_starts(self):
        # The task card exists before the runner's job has started: 补充 must not say the task ended.
        self.job.execution_started = False
        self.job.backend_control = None
        self.app.runtime.runner = RunnerLink(self.root / "run")  # This process is a task runner.
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open", "action_value": self.value})
        self.assertIn("提交补充", text_of(self.app.messenger.publish_card.call_args.args[3]))
        # Its worker has not read the request yet: the supplement joins it.
        self.assertIn("任务开始前收到，已并入本轮请求", text_of(self.submit("e1").args[3]))
        self.assertEqual(self.status(), "sent")
        self.assertIn("用户在任务开始前补充：\n加一节对比", self.job.prompt_text)

    def test_the_form_is_sent_after_the_click_is_acknowledged_and_none_for_a_task_ended_meanwhile(self):
        from covey.app.card_lanes import collecting

        open_form = {"chat_id": "oc_chat", "event_id": "open", "action_value": self.value}
        with collecting() as follow_ups:
            self.app.interaction.interaction_action(self.ctx_topic, open_form)
        self.app.messenger.publish_card.assert_not_called()  # A new card: after the acknowledgement (docs/cards.md).
        for work, _, _ in follow_ups:
            work()
        self.assertIn("提交补充", text_of(self.app.messenger.publish_card.call_args.args[3]))
        self.app.messenger.publish_card.reset_mock()
        with collecting() as follow_ups:
            self.app.interaction.interaction_action(self.ctx_topic, {**open_form, "event_id": "open-2"})
        self.job.cancel_event.set()  # It ended before the follow-up ran.
        with self.assertRaisesRegex(ValueError, "已结束，不能补充"):
            for work, _, _ in follow_ups:
                work()
        self.app.messenger.publish_card.assert_not_called()

    def test_the_card_of_a_task_about_to_start_takes_a_supplement_into_its_request(self):
        # #279: 补充当前任务 on a card that still said 已入队, with nothing ahead in the topic.
        self.job.execution_started = False
        self.job.backend_control = None
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open", "action_value": self.value})
        self.assertIn("提交补充", text_of(self.app.messenger.publish_card.call_args.args[3]))
        card = text_of(self.submit("e1").args[3])
        self.assertIn("已补充到这一轮", card)
        self.assertIn("并入本轮请求", card)
        self.assertIn("加一节对比", self.job.prompt_text)
        self.assertIn("加一节对比", find_job_record(self.ctx_topic.state_dir, self.job.message_id)["prompt_text"])
        self.control.steer.assert_not_called()
        # Once it has started, the same card sends the usual way.
        self.job.execution_started = True
        self.job.backend_control = self.control
        self.control.steer.side_effect = None
        self.app.messenger.publish_card.reset_mock()
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open-2", "message_id": "x",
                                                     "action_value": self.value})
        self.app.messenger.publish_card.assert_called_once()

    def test_a_supplement_before_the_task_is_ready_is_saved_and_sent_by_itself(self):
        self.control.steer.side_effect = [SteerNotReady("任务刚开始，Claude 还没准备好接收补充"), None]
        sent = threading.Event()
        shown = []
        self.app.steering.show_steer_receipt = mock.Mock(side_effect=lambda ctx, record: (shown.append(record["status"]),
                                                                                  record["status"] == "sent" and sent.set()))
        card = text_of(self.submit("e1").args[3])
        self.assertIn("已保存，尚未送达", card)
        self.assertIn(WITHDRAW_KIND, card)
        self.assertNotIn('"tag": "form"', card)
        self.assertEqual(self.status(), "held")
        self.assertTrue(sent.wait(8))  # Sent once the task could take it, without a second submit.
        self.assertEqual(self.status(), "sent")
        self.assertEqual(self.control.steer.call_count, 2)
        for _ in range(50):  # The task card's latest-supplement line follows the receipt.
            if self.app.cards.set_task_element.call_args:
                break
            time.sleep(0.1)
        self.assertIn("加一节对比", self.app.cards.set_task_element.call_args.args[2]["content"])
        self.submit("e2")  # A repeated callback never sends it again.
        self.assertEqual(self.control.steer.call_count, 2)

    def test_a_held_supplement_can_be_withdrawn_and_is_never_sent(self):
        self.control.steer.side_effect = SteerNotReady("任务刚开始")
        self.app.steering.show_steer_receipt = mock.Mock(return_value=True)
        self.submit("e1")
        self.press(WITHDRAW_KIND, "w1")
        self.assertEqual(self.status(), "withdrawn")
        tries = self.control.steer.call_count
        self.job.held_thread.join(10)
        self.assertFalse(self.job.held_thread.is_alive())  # Nothing left to try: the sender ended ...
        self.assertEqual(self.control.steer.call_count, tries)  # ... without trying again.
        self.assertIn("已撤回", text_of(receipt_card(read_delivery(self.path))))

    def test_a_task_that_ends_first_marks_its_held_supplement_not_sent(self):
        self.control.steer.side_effect = SteerNotReady("任务刚开始")
        self.app.steering.show_steer_receipt = mock.Mock(return_value=True)
        self.submit("e1")
        self.app.steering.close_steer_forms(self.ctx_topic, self.job)  # What the end of the task does.
        record = read_delivery(self.path)
        self.assertEqual(record["status"], "refused")
        self.assertIn("没有发出", record["error"])
        self.assertIn("没有补充进去", text_of(receipt_card(record)))
        # A topic's keeps its receipt and 重新排队执行; only the butler's queue by themselves (requeue_auto).
        self.assertNotIn("requeue_auto", record)
        self.assertEqual(self.app.runtime.jobs.topic_jobs(self.job.topic_id, self.job.chat_id), [self.job])

    def test_a_task_still_starting_sends_the_held_supplement_when_its_backend_comes_up(self):
        self.job.backend_control = None
        self.assertIn("已保存，尚未送达", text_of(self.submit("e1").args[3]))
        sent = threading.Event()
        self.app.steering.show_steer_receipt = mock.Mock(side_effect=lambda ctx, record: record["status"] == "sent" and sent.set())
        self.control.steer.side_effect = None
        self.job.backend_control = self.control
        self.assertTrue(sent.wait(8))
        self.control.steer.assert_called_once()

    def test_a_task_waiting_for_an_answer_is_sent_nothing_and_the_form_keeps_the_text(self):
        # Steering a paused Codex turn would fail the question it waits on.
        self.control.pause_for_question = "选哪个方案？"
        with self.assertRaisesRegex(ValueError, "正在等待回答"):
            self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open",
                                                         "message_id": "task-msg", "action_value": self.value})
        card = text_of(self.submit("e1").args[3])
        self.assertIn("请先回答", card)
        self.assertIn('"default_value": "加一节对比"', card)
        self.control.steer.assert_not_called()

    def test_a_turn_held_open_for_an_answer_opens_no_second_form(self):
        # Claude and MASO keep the turn open on a question (CUA #335 got a second form here).
        self.control.awaiting_answer = True
        with self.assertRaisesRegex(ValueError, "正在等待回答"):
            self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open",
                                                         "message_id": "task-msg", "action_value": self.value})
        self.app.messenger.publish_card.assert_not_called()
        card = text_of(self.submit("e1").args[3])
        self.assertIn("请先回答", card)
        self.control.steer.assert_not_called()

    def test_a_held_supplement_waits_while_the_task_waits_for_an_answer(self):
        self.job.backend_control = None
        self.assertIn("已保存，尚未送达", text_of(self.submit("e1").args[3]))
        self.control.steer.side_effect = None
        self.control.pause_for_question = "选哪个方案？"
        self.job.backend_control = self.control
        self.assertTrue(self.shutdown.wait_rounds("steer-hold", 3))  # Rounds that saw the paused turn ...
        self.control.steer.assert_not_called()  # ... sent nothing.
        self.assertEqual(self.status(), "held")
        sent = threading.Event()
        self.app.steering.show_steer_receipt = mock.Mock(side_effect=lambda ctx, record: record["status"] == "sent" and sent.set())
        self.control.pause_for_question = ""  # Answered: the turn runs again.
        self.assertTrue(sent.wait(8))
        self.control.steer.assert_called_once()

    def test_steer_read_marks_the_delivery_and_repaints_its_receipt(self):
        self.control.steer.side_effect = None
        self.submit("e1")
        repaint = threading.Event()
        self.app.steering.show_steer_receipt = mock.Mock(side_effect=lambda *a: repaint.set())
        self.app.interaction.structured_harness_event(self.ctx_topic, self.job, "steer_read", {"event_id": "steer-form-form-card"}, None)
        self.assertTrue(repaint.wait(5))
        path = delivery_path(self.ctx_topic.state_dir, self.ctx_topic.topic_id, "steer-form-form-card")
        self.assertEqual(read_delivery(path)["status"], "read")


class MergeFormClicks:
    """补充当前任务 on a queued message's card opens the 补充 form filled in with the message (repo review U3:
    the same form as on a running task's card); submitting it is the owner's second click. The form's
    repaints (its receipt, a refusal) are in ``self.repaints``."""

    def watch_repaints(self):
        self.repaints = []
        self.app.cards.repaint_browse_card = mock.Mock(
            side_effect=lambda ctx, chat, mid, source, card: (self.repaints.append((source, text_of(card))), True)[1])

    def open_merge_form(self, job, event_id="press"):
        """补充当前任务 clicked on ``job``'s card; the forms it opened (none for a queued message)."""
        forms = []

        def publish(ctx, chat, mid, card, *args, on_sent=None, **kwargs):
            forms.append(card)
            if on_sent:
                on_sent("form-" + event_id)
            return True
        with mock.patch.object(self.app.messenger, "publish_card", side_effect=publish):
            self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": event_id,
                "action_value": {"kind": "bridge_steer", "topic_id": job.topic_id, "job_id": job.job_id}})
        return forms

    def submit_merge_form(self, form, event_id="press", text=None):
        button = next(e for e in walk_dicts(form) if e.get("tag") == "button")
        box = next(e for e in walk_dicts(form) if e.get("name") == "supplement")
        remember_browse_card(self.app, self.ctx_topic, "form-" + event_id, "card-form-" + event_id)
        self.app.interaction.interaction_action(self.ctx_topic, {
            "chat_id": "oc_chat", "event_id": event_id + "-submit", "message_id": "form-" + event_id,
            "action_value": button["behaviors"][0]["value"],
            "form_value": {"supplement": box.get("default_value", "") if text is None else text}})

    def merge(self, job, event_id="press"):
        """One click sends the queued message itself, attachments and all (the owner, 2026-10-31: a form filled
        in with its text lost the files); it opens no form."""
        forms = self.open_merge_form(job, event_id)
        self.assertEqual(forms, [])


class FerryAccelerationRetiredTest(TopicFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from covey.backends.codex.bridge import CODEX_SPEC
        from covey.backends.codex.sessions import CodexSessionStore

        self.ctx = dataclasses.replace(
            self.ctx, model="ferry-gpt-6-astra-max", options={"harness_id": "codex"}
        )
        self.backend = RecordingBackend()
        self.backend.declare(steering=True)
        self.app = harness_app(CODEX_SPEC, self.backend, CodexSessionStore(self.root / "codex-sessions"))
        self.logs = quiet(self.app)
        self.app.cards.streaming = False
        self.app.messenger.send_message = mock.Mock(return_value=True)
        self.app.runtime.owner_open_id = "ou_user"
        card_ids, message_ids = itertools.count(1), itertools.count(1)

        def card_api(_profile, method, _path, _data, **_kwargs):
            if method == "POST":
                return {"data": {"card_id": f"card-{next(card_ids)}"}}
            return {"code": 0}

        def send_card(*_args, **_kwargs):
            return f"om_receipt_{next(message_ids)}", False

        self.cardkit = FakeCardKit(side_effect=card_api, sent_effect=send_card).start(self)

    def start(self, *, model="ferry-gpt-6-astra-max", steer=None):
        self.ctx = dataclasses.replace(self.ctx, model=model)
        self.receive("om_run", "task")
        self.running = self.app.runtime.jobs.queue.get_nowait()
        self.running.execution_started = True
        self.control = SimpleNamespace(
            steer=steer or mock.Mock(return_value="sent"), supports_steer=True
        )
        self.running.backend_control = self.control
        return self.running

    def test_a_ferry_acceleration_word_is_an_ordinary_message_even_with_the_retired_switch(self):
        """Ferry auto-acceleration is gone: "加速" while a ferry-* turn runs is a new message, as it
        was with the switch off: queued with COVEY_TOPIC_STEER=0, nothing steered; by default it goes into the
        running turn as any message does (app/steer/steering.py steer_on_arrival), its own words and nothing else."""
        self.start()
        with mock.patch("covey.app.steer.steering.topic_steer", return_value=False), \
                mock.patch("covey.app.submission.topic_steer", return_value=False), \
                mock.patch.dict(os.environ, {"COVEY_FERRY_AUTO_ACCELERATE": "1"}):
            self.receive("om_boost", "加速", root="om_run")
        queued = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual(queued.user_text, "加速")
        self.control.steer.assert_not_called()
        self.assertIsNone(read_delivery(delivery_path(self.ctx.state_dir, self.running.topic_id, "om_boost")))
        self.app.runtime.unregister_reply_job(queued)  # Gone: the next message is queued behind the running turn.
        with mock.patch.dict(os.environ, {"COVEY_FERRY_AUTO_ACCELERATE": "1"}):
            self.receive("om_boost_2", "加速", root="om_run")
        self.control.steer.assert_called_once_with("加速", "queued-steer-om_boost_2")
        self.assertIsNone(read_delivery(delivery_path(self.ctx.state_dir, self.running.topic_id, "om_boost_2")))


class QueueStatusTest(unittest.TestCase):
    def test_a_queued_card_says_what_it_waits_for_and_how_long_that_has_run(self):
        # Repo review U3: the owner stopped tasks that had run 85 minutes to 6 hours to get a message in; the
        # queued card said only "本话题前方 1 个任务".
        from covey.app.submission import queue_status
        began = time.mktime((2026, 10, 28, 10, 5, 0, 0, 0, -1))
        running = SimpleNamespace(job_id=1190, execution_started=True, message_id="om_run",
                                  timings={"backend_requested": began})
        waiting = SimpleNamespace(job_id=1191, execution_started=False, message_id="om_wait", timings={})
        with tempfile.TemporaryDirectory() as state:
            self.assertEqual(queue_status(Path(state), [running], now=began + 83 * 60 + 5),
                             "排队 · 排在 #1190 后面 · #1190 已运行 1小时23分（10:05 开始）")
            self.assertEqual(queue_status(Path(state), [running, waiting], now=began + 30),
                             "排队 · 这个话题前面还有 2 件 · #1190 已运行 30秒（10:05 开始）")
            self.assertEqual(queue_status(Path(state), [waiting]), "排队 · 排在 #1191 后面")  # Not started yet.


class QueuedReceiptTest(MergeFormClicks, TopicFixture, unittest.TestCase):
    """The #253 case: a queued message turned into a supplement shows one line, not a queued task card."""

    def setUp(self):
        super().setUp()
        self.receive("om_run", "第一项任务")
        self.running = self.app.runtime.jobs.queue.get_nowait()
        self.running.execution_started = True
        self.running.backend_control = SimpleNamespace(steer=mock.Mock(), supports_steer=True)
        self.app.cards.set_task_element = mock.Mock(return_value=True)
        self.app.messenger.send_message.reset_mock()
        self.app.cards.create_streaming_reply = mock.Mock(side_effect=lambda ctx, job, content, **_: SimpleNamespace(
            card_id="card-" + job.message_id, message_id="msg-" + job.message_id, sequence=1, disabled=False))
        self.receive("om_next", "顺便把日志也看一下", root="om_run", thread="omt_run")
        self.queued = self.app.runtime.jobs.queue.get_nowait()
        self.ctx_topic = self.topic("om_run")
        self.app.cards.close_streaming_reply = mock.Mock()
        self.app.cards.replace_record_card = mock.Mock(return_value=True)
        self.watch_repaints()

    def test_no_second_queue_notice_when_the_card_says_it(self):
        sent = " ".join(str(c) for c in self.app.messenger.send_message.call_args_list)
        self.assertNotIn("还没交给在做的那件", sent)
        status = find_job_record(self.ctx_topic.state_dir, "om_next")["status_message"]
        self.assertIn("排队 · ", status)

    def test_a_queued_message_for_a_task_still_starting_is_held_then_sent(self):
        self.running.backend_control.steer = mock.Mock(side_effect=[SteerNotReady("任务刚开始"), None])
        self.app.runtime.jobs.register(self.running)
        self.addCleanup(self.app.runtime.unregister_reply_job, self.running)
        sent = threading.Event()
        original = self.app.steering.show_steer_receipt
        self.app.steering.show_steer_receipt = mock.Mock(side_effect=lambda ctx, record: (original(ctx, record),
                                                                                  record["status"] == "sent" and sent.set()))
        self.merge(self.queued)
        self.assertIn("已保存，尚未送达", text_of(self.app.cards.replace_record_card.call_args.args[2]))
        self.assertIn("准备好后自动送入", find_job_record(self.ctx_topic.state_dir, "om_next")["status_message"])
        self.assertTrue(self.queued.cancelled_before_start)
        self.assertTrue(sent.wait(8))
        wait_for(self, lambda: "已补充到" in text_of(self.app.cards.replace_record_card.call_args.args[2]))

    def test_a_late_held_repaint_never_overwrites_the_sent_receipt(self):
        """The task takes the held supplement while this click is still closing the queued card: the
        click's own repaint comes last and must show where the supplement is now, not where it was."""
        self.fast_polling()
        self.running.backend_control.steer = mock.Mock(side_effect=[SteerNotReady("任务刚开始"), None])
        self.app.runtime.jobs.register(self.running)
        self.addCleanup(self.app.runtime.unregister_reply_job, self.running)
        painted_sent, cards = threading.Event(), []

        def replace(ctx, record, card):
            cards.append(text_of(card))
            if "已补充到" in cards[-1]:
                painted_sent.set()
            return True
        self.app.cards.replace_record_card = mock.Mock(side_effect=replace)
        self.app.cards.close_streaming_reply = mock.Mock(side_effect=lambda *args: painted_sent.wait(5))
        self.merge(self.queued)
        self.assertTrue(painted_sent.is_set())
        self.assertIn("已补充到", cards[-1])
        self.assertNotIn("已保存，尚未送达", cards[-1])

    def test_one_click_sends_the_message_with_its_attachments_and_the_queued_card_becomes_the_receipt(self):
        # The owner, 2026-10-31: the click opened a form filled in with the text only, so the files never went.
        self.queued.prompt_text = self.queued.user_text + "\n\n收到的附件（已下载到本地）：\n\n- 文件 1（a.json）: `/x/a.json`"
        self.merge(self.queued)
        self.assertIn("/x/a.json", self.running.backend_control.steer.call_args.args[0])
        record, card = self.app.cards.replace_record_card.call_args.args[1:]
        self.assertEqual(record["card_id"], "card-om_next")
        self.assertIn("已补充到这一轮**，不再单独排队", text_of(card))
        self.assertNotIn("排队中", text_of(card))
        self.assertNotIn("current_question", text_of(card))
        self.assertEqual(self.repaints, [])  # No form.
        self.app.cards.close_streaming_reply.assert_called_once()
        merged = find_job_record(self.ctx_topic.state_dir, "om_next")
        self.assertEqual((merged["merged_into_job_id"], merged["never_started"]), (self.running.job_id, True))
        self.assertNotIn("尚未传给", " ".join(str(c) for c in self.app.messenger.send_message.call_args_list))

    def test_a_form_an_older_release_opened_still_sends_what_it_says(self):
        # 8ec6c66 to 2a08179 opened a form filled in with the text: one already in the topic keeps working.
        from covey.cards.steer_form import steer_form
        form = steer_form(self.running.job_id, f"#{self.running.job_id}", {
            "kind": "bridge_steer", "topic_id": self.queued.topic_id, "job_id": self.queued.job_id,
            "merge": self.queued.job_id}, text=self.queued.user_text)
        self.submit_merge_form(form, text="改过的补充")
        self.running.backend_control.steer.assert_called_once_with("改过的补充", "queued-steer-om_next")
        self.assertTrue(self.queued.cancelled_before_start)
        self.assertEqual(self.repaints[-1][0], "form-press")
        self.assertIn("已补充到这一轮", self.repaints[-1][1])

    def test_the_receipt_shows_what_the_user_wrote_not_the_topic_background(self):
        self.queued.prompt_text = self.queued.user_text + "\n\n话题起始消息（背景参考）：\n- parent_id: `om_run`"
        self.running.progress = SimpleNamespace(card_id="card-om_run")
        self.merge(self.queued)  # The message as it came, its background too.
        self.assertIn("话题起始消息", self.running.backend_control.steer.call_args.args[0])  # The model still gets it.
        card = text_of(self.app.cards.replace_record_card.call_args.args[2])
        self.assertIn("顺便把日志也看一下", card)
        self.assertNotIn("话题起始消息", card)
        self.assertNotIn("parent_id", card)
        # The running task's card names the supplement in the same words (CUA #348).
        note = next(c.args[2]["content"] for c in self.app.cards.set_task_element.call_args_list
                    if c.args[2]["element_id"] == "latest_request")
        self.assertIn("顺便把日志也看一下", note)
        self.assertNotIn("话题起始消息", note)

    def test_a_task_runner_names_the_supplement_in_the_users_words(self):
        # A runner gets the full text in its inbox and finds what the user wrote in the delivery record.
        prompt = self.queued.user_text + "\n\n话题起始消息（背景参考）：\n- parent_id: `om_run`"
        path = delivery_path(self.ctx_topic.state_dir, self.running.topic_id, "queued-steer-om_next")
        save_delivery(path, {"status": "sent", "text": prompt, "receipt": {"kind": "job", "text": self.queued.user_text}})
        self.running.progress = SimpleNamespace(card_id="card-om_run")
        self.app.steering.note_latest_request(self.ctx_topic, self.running, prompt, "queued-steer-om_next")
        note = self.app.cards.set_task_element.call_args.args[2]["content"]
        self.assertIn("顺便把日志也看一下", note)
        self.assertNotIn("parent_id", note)


class ReceiptActionTest(TopicFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.fast_polling()
        self.ctx_topic = self.topic("om_run")
        self.path = delivery_path(self.ctx_topic.state_dir, self.ctx_topic.topic_id, "queued-steer-om_next")
        self.token = self.path.stem
        upsert_job_record(self.ctx_topic.state_dir, "om_run", job_id=7, status="running", topic_id=self.ctx_topic.topic_id,
                          chat_id="oc_chat")
        save_delivery(self.path, {"status": "uncertain", "error": "超时", "topic_id": self.ctx_topic.topic_id,
                                  "chat_id": "oc_chat", "job_id": 7, "job_key": "om_run", "token": self.token,
                                  "text": "看日志", "requeue": {"text": "看日志", "prompt": "看日志"}})
        self.app.steering.show_steer_receipt = mock.Mock(return_value=True)

    def press(self, kind):
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "e-" + kind, "action_value": {
            "kind": kind, "topic_id": self.ctx_topic.topic_id, "token": self.token}})
        return self.app.steering.show_steer_receipt.call_args.args[1]

    def test_a_late_runner_acknowledgement_repaints_the_receipt_by_itself(self):
        run = run_files(self.root / "run", folders=[rd.ACKS])
        record = read_delivery(self.path)
        save_delivery(self.path, {**record, "op": "1-ab", "run_dir": str(run)})
        repainted = threading.Event()
        self.app.steering.show_steer_receipt = mock.Mock(side_effect=lambda *a: repainted.set())
        self.app.steering.watch_steer(self.ctx_topic, self.path, seconds=10)
        rd.ack(run, "1-ab", True)
        self.assertTrue(repainted.wait(8))
        self.assertEqual(self.app.steering.show_steer_receipt.call_args.args[1]["status"], "sent")

    def test_check_keeps_a_running_task_unconfirmed_and_a_finished_one_offers_requeue(self):
        self.assertEqual(self.press(CHECK_KIND)["status"], "uncertain")
        with self.assertRaisesRegex(ValueError, "不能重新排队"):
            self.press(REQUEUE_KIND)  # The task may still take it.
        upsert_job_record(self.ctx_topic.state_dir, "om_run", status="done")
        record = self.press(CHECK_KIND)
        self.assertTrue(record["target_ended"])
        self.assertIn("无法确认", record["error"])
        record = self.press(REQUEUE_KIND)
        job = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((job.user_text, record["requeued_job_id"]), ("看日志", job.job_id))
        with self.assertRaisesRegex(ValueError, "已经排过队"):
            self.press(REQUEUE_KIND)

    def test_a_supplement_its_task_ended_without_reading_can_be_queued_again(self):
        record = read_delivery(self.path)
        save_delivery(self.path, {**record, "status": "sent", "error": "", "target_ended": True})
        upsert_job_record(self.ctx_topic.state_dir, "om_run", status="cancelled")
        record = self.press(REQUEUE_KIND)
        job = self.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((job.user_text, record["requeued_job_id"]), ("看日志", job.job_id))

    def test_a_check_after_its_task_ended_elsewhere_marks_an_unread_supplement(self):
        # A task runner that died, a retired Harness or a restart ends the task outside the worker.
        record = read_delivery(self.path)
        save_delivery(self.path, {**record, "status": "sent", "error": "", "reads": True})
        self.assertNotIn("target_ended", self.press(CHECK_KIND))  # Still running: it may yet be read.
        upsert_job_record(self.ctx_topic.state_dir, "om_run", status="interrupted")
        record = self.press(CHECK_KIND)
        self.assertEqual(record["status"], "sent")
        self.assertTrue(record["target_ended"])
        self.assertIn("模型读到", record["error"])
        record = self.press(REQUEUE_KIND)
        self.assertEqual(record["requeued_job_id"], self.app.runtime.jobs.queue.get_nowait().job_id)

    def test_a_check_leaves_a_sent_supplement_of_a_backend_without_reads_as_it_was(self):
        record = read_delivery(self.path)
        save_delivery(self.path, {**record, "status": "sent", "error": ""})  # Old record, or Codex.
        upsert_job_record(self.ctx_topic.state_dir, "om_run", status="interrupted")
        self.assertNotIn("target_ended", self.press(CHECK_KIND))
        with self.assertRaisesRegex(ValueError, "不能重新排队"):
            self.press(REQUEUE_KIND)

    def refuse(self):
        record = read_delivery(self.path)
        save_delivery(self.path, {**record, "status": "refused", "error": "任务已结束"})

    def test_requeue_sends_with_the_record_lock_free(self):
        """Rule 1: the delivery record's cross-process lock is free while the new task's
        submission talks to Feishu (S19 repro requeue_lock_repro.py saw it held)."""
        self.refuse()
        lockfile = self.path.parent / ".locks" / (self.path.name + ".lock")
        probe = ("import fcntl,os,sys\nfd=os.open(sys.argv[1],os.O_RDWR)\n"
                 "try:\n fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB); print('free')\n"
                 "except BlockingIOError: print('held')\n")
        seen, states = [], []

        def send(*args, **kwargs):
            seen.append(subprocess.run([sys.executable, "-c", probe, str(lockfile)], capture_output=True,
                                       text=True, timeout=30).stdout.strip())
            states.append(read_delivery(self.path).get("requeue_state"))
            return True
        self.app.messenger.send_message = mock.Mock(side_effect=send)
        record = self.press(REQUEUE_KIND)
        job = self.app.runtime.jobs.queue.get_nowait()
        self.assertTrue(seen)
        self.assertEqual(set(seen), {"free"})
        self.assertEqual(set(states), {"submitting"})  # The intent was saved before the send.
        self.assertEqual((record["requeue_state"], record["requeued_job_id"]), ("queued", job.job_id))

    def test_requeue_is_acknowledged_before_its_task_card_and_a_repeat_meanwhile_is_refused(self):
        # REVIEW2 item 9: the new task's card and the receipt took 2.9 s in the click.
        self.refuse()
        queuing, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        enqueue = self.app.steering.enqueue_chat_job
        self.app.steering.enqueue_chat_job = mock.Mock(side_effect=lambda *a, **k: (
            queuing.set(), release.wait(30), enqueue(*a, **k))[-1])
        lanes, acknowledged = acknowledging_lanes(self, self.app.handle_card_action_event)
        for event_id in ("requeue", "again"):
            lanes.submit({"operator_id": "ou_user", "chat_id": "oc_chat", "event_id": event_id, "action_value": {
                "kind": REQUEUE_KIND, "topic_id": self.ctx_topic.topic_id, "token": self.token}}, self.ctx_topic)
        self.assertTrue(queuing.wait(5))
        wait_for(self, lambda: acknowledged == ["requeue", "again"])
        wait_for(self, lambda: any(REQUEUE_IN_FLIGHT in str(c.args[2]) for c in self.app.messenger.send_message.call_args_list))
        release.set()
        wait_for(self, lambda: read_delivery(self.path).get("requeue_state") == "queued" and not lanes.lanes)
        self.assertEqual(self.app.steering.enqueue_chat_job.call_count, 1)
        self.assertEqual(self.app.runtime.jobs.queue.qsize(), 1)

    def test_an_error_while_requeuing_is_unconfirmed_and_never_queued_again(self):
        self.refuse()
        self.app.steering.enqueue_chat_job = mock.Mock(side_effect=RuntimeError("feishu"))
        with self.assertRaises(RuntimeError):
            self.press(REQUEUE_KIND)
        record = read_delivery(self.path)
        self.assertEqual(record["requeue_state"], "uncertain")
        card = text_of(receipt_card(record))
        self.assertNotIn(REQUEUE_KIND, card)
        self.assertIn("结果未确认", card)
        with self.assertRaisesRegex(ValueError, "结果未确认"):
            self.press(REQUEUE_KIND)
        self.assertEqual(self.app.steering.enqueue_chat_job.call_count, 1)

    def test_a_requeue_refused_before_queuing_can_be_tried_again(self):
        self.refuse()
        self.app.steering.enqueue_chat_job = mock.Mock(return_value=None)
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, "重新排队未成功"):
                self.press(REQUEUE_KIND)
        self.assertEqual(self.app.steering.enqueue_chat_job.call_count, 2)
        self.assertIn(REQUEUE_KIND, text_of(receipt_card(read_delivery(self.path))))

    def test_requeue_delivery_dedups_history_for_queued_steer_and_receipt_key(self):
        from covey.core.deliveries import QUEUED_STEER, delivery_token
        from covey.core.history_storage import append_history

        ctx = self.ctx_topic
        state = ctx.state_dir
        topic_id = ctx.topic_id
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        append_history(ctx.history_path, "user", "排队转补充的消息", {"message_id": "om_queued_1"})
        append_history(ctx.history_path, "user", "带回执键的消息", {"message_id": "om_receipt_key"})
        before = [json.loads(line)["message_id"] for line in ctx.history_path.read_text().splitlines()]

        # Case 1: origin_mid has QUEUED_STEER prefix while history holds the bare message_id.
        mid1 = QUEUED_STEER + "om_queued_1"
        path1 = delivery_path(state, topic_id, mid1)
        rec1 = {
            "status": "refused", "text": "排队转补充的消息", "topic_id": topic_id, "chat_id": "oc_chat",
            "job_id": 1, "job_key": "om_run", "token": delivery_token(topic_id, mid1),
            "mid": mid1, "saved_at": time.time(), "requeue": {"text": "排队转补充的消息", "prompt": "排队转补充的消息"},
        }
        save_delivery(path1, rec1)
        self.app.steering._requeue(ctx, "oc_chat", path1, rec1)

        # Case 2: receipt["key"] matches existing history row even when mid differs.
        mid2 = "steer-alt-2"
        path2 = delivery_path(state, topic_id, mid2)
        rec2 = {
            "status": "refused", "text": "带回执键的消息", "topic_id": topic_id, "chat_id": "oc_chat",
            "job_id": 1, "job_key": "om_run", "token": delivery_token(topic_id, mid2),
            "mid": mid2, "receipt": {"kind": "job", "key": "om_receipt_key"}, "saved_at": time.time(),
            "requeue": {"text": "带回执键的消息", "prompt": "带回执键的消息"},
        }
        save_delivery(path2, rec2)
        self.app.steering._requeue(ctx, "oc_chat", path2, rec2)

        after = [json.loads(line)["message_id"] for line in ctx.history_path.read_text().splitlines()]
        self.assertEqual(after, before)


class RunningTaskFormTest(QuestionFixture, unittest.TestCase):

    def test_steer_form_submit_routes_to_current_turn(self):
        value = {"kind": "bridge_steer", "topic_id": self.job.topic_id, "job_id": self.job.job_id}
        self.app.messenger.publish_card = mock.Mock()
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "action_value": value})
        card = self.app.messenger.publish_card.call_args.args[-1]
        self.assertNotIn(f"#{self.job.job_id}", text_of(card))  # Its task card shows no number (T666): the form neither.
        box, submit = next(e for e in card["body"]["elements"] if e.get("tag") == "form")["elements"]
        # A box that shows a long supplement (the owner, 2026-10-31: the old one was a few lines), at Feishu's limit.
        self.assertEqual((box["rows"], box["max_rows"], box["max_length"], box["width"]), (6, 15, 1000, "fill"))
        self.assertIn("附件", json.dumps(card, ensure_ascii=False))  # Where a longer one or files go.
        self.assertEqual(submit["form_action_type"], "submit")
        callback = submit["behaviors"][0]
        self.assertEqual(callback["type"], "callback")
        self.app.steering.deliver_steer = mock.Mock(wraps=self.app.steering.deliver_steer)
        remember_browse_card(self.app, self.ctx_topic, 'steer-card', 'steer-card')
        self.app.interaction.interaction_action(self.ctx_topic, {
            "chat_id": "oc_chat", "event_id": "steer-answer", "message_id": "steer-card", "action_value": callback["value"],
            "form_value": json.dumps({"supplement": "第一行\n第二行"}),
        })
        self.assertEqual(self.app.steering.deliver_steer.call_args.args, (self.ctx_topic, self.job, "第一行\n第二行", "steer-form-steer-card"))

    def test_a_supplement_to_a_task_that_reports_reads_says_so_on_its_record(self):
        self.job.backend_control = SimpleNamespace(steer=lambda text, mid: "sent")
        self.backend.declare(steering=True, steer_reads=True)
        record = self.app.steering.deliver_steer(self.ctx_topic, self.job, "看日志", "steer-reads")
        self.assertTrue(record["reads"])
        self.backend.declare(steering=True)  # Codex and the rest: as before.
        self.assertNotIn("reads", self.app.steering.deliver_steer(self.ctx_topic, self.job, "看日志", "steer-plain"))

    def test_a_submitted_form_shows_its_receipt_before_the_task_card_notes_it(self):
        # S37: the task card's note (0.35-1.1 s) was written before the form showed its receipt.
        order = []
        self.job.progress = SimpleNamespace(card_id="card-run")
        self.job.backend_control = SimpleNamespace(steer=lambda text, mid: order.append("sent") or "sent")
        self.app.cards.repaint_browse_card = mock.Mock(side_effect=lambda *a: order.append("receipt") or True)
        self.app.cards.set_task_element = mock.Mock(side_effect=lambda *a, **k: order.append("note"))
        remember_browse_card(self.app, self.ctx_topic, 'steer-card', 'steer-card')
        value = {"kind": "bridge_steer", "topic_id": self.job.topic_id, "job_id": self.job.job_id}
        self.app.interaction.interaction_action(self.ctx_topic, {
            "chat_id": "oc_chat", "event_id": "steer-answer", "message_id": "steer-card", "action_value": value,
            "form_value": json.dumps({"supplement": "再看一下日志"})})
        self.assertEqual(order, ["sent", "receipt", "note"])
        self.assertIn("再看一下日志", self.app.cards.set_task_element.call_args.args[2]["content"])

    def test_open_steer_forms_become_read_only_when_the_task_ends(self):
        value = {"kind": "bridge_steer", "topic_id": self.job.topic_id, "job_id": self.job.job_id}
        self.app.messenger.publish_card = mock.Mock(side_effect=lambda *a, on_sent=None, **k: on_sent and on_sent("steer-open"))
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open", "action_value": value})
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "open-2", "action_value": value})
        self.assertEqual(self.job.steer_forms, ["steer-open", "steer-open"])
        self.job.steer_forms = ["steer-open", "steer-sent"]
        # A form whose supplement was delivered keeps its receipt.
        token = hashlib.sha256(f"{self.ctx_topic.topic_id}-steer-form-steer-sent".encode()).hexdigest()
        sent = self.ctx_topic.state_dir / "interaction-deliveries" / (token + ".json")
        sent.parent.mkdir(parents=True, exist_ok=True)
        sent.write_text(json.dumps({"status": "sent"}))
        self.app.messenger.publish_card.reset_mock()
        self.app.steering.close_steer_forms(self.ctx_topic, self.job)
        self.app.steering.close_steer_forms(self.ctx_topic, self.job)
        self.assertEqual([c.kwargs["source_message"] for c in self.app.messenger.publish_card.call_args_list], ["steer-open"])
        call = self.app.messenger.publish_card.call_args
        self.assertTrue(call.kwargs["update_only"])
        self.assertIn(STEER_CLOSED, json.dumps(call.args[3], ensure_ascii=False))

    def add_second_question(self):
        self.record["questions"].append({"id": "order", "question": "顺序？", "options": []})
        self.path.write_text(json.dumps(self.record))


class UnreadAtTheEndTest(TopicFixture, unittest.TestCase):
    """A supplement the backend took but the model never read when its turn ended (#1773, stopped at 12:36)."""

    def run_turn(self, *, ending=None, read=False, **capabilities):
        self.backend.declare(steering=True, **capabilities)
        self.app.steering.show_steer_receipt = mock.Mock(return_value=True)
        self.receive("om_run", "task")
        job = self.app.runtime.jobs.queue.get_nowait()
        path = delivery_path(self.ctx.state_dir, job.topic_id, "steer-1")
        run = self.backend.run

        def run_with_a_supplement(request):  # Sent while the turn ran; no steer_read came.
            save_delivery(path, {"status": "sent", "job_id": job.job_id, "job_key": job.message_id, "text": "x",
                                 "sent_at": 1.0, "receipt": {"kind": "browse", "source": "form"},
                                 "requeue": {"text": "x"}})
            if read:  # Claude replayed it: the model took it in.
                self.app.steering.mark_steer_read(self.ctx, job, "steer-1")
            if ending is not None:
                raise ending
            return run(request)
        self.backend.run = run_with_a_supplement
        self.app.process_reply_job(job, self.ctx)
        return read_delivery(path)

    def test_claude_marks_it_ended_unread(self):
        record = self.run_turn(steer_reads=True)
        self.assertEqual(record["status"], "sent")
        self.assertTrue(record["target_ended"])
        wait_for(self, lambda: self.app.steering.show_steer_receipt.called)
        self.assertNotIn("requeue_auto", record)  # Its receipt offers 重新排队执行; nothing queues by itself.
        self.assertIn(REQUEUE, offers(record))

    def test_a_stopped_turn_marks_it_ended_unread(self):
        record = self.run_turn(ending=JobCancelled("任务已停止"), steer_reads=True)  # #1773 was stopped.
        self.assertEqual(record["status"], "sent")
        self.assertTrue(record["target_ended"])

    def test_a_supplement_read_during_the_turn_stays_read(self):
        record = self.run_turn(read=True, steer_reads=True)
        self.assertEqual(record["status"], "read")
        self.assertNotIn("target_ended", record)

    def test_it_is_marked_after_the_result_is_delivered(self):
        order = []
        end = self.app.steering.end_unread_steers
        self.app.steering.end_unread_steers = lambda ctx, job, **kw: order.append("marked") or end(ctx, job, **kw)
        with mock.patch("covey.app.turns.turn_delivery.TurnDelivery.deliver",
                        autospec=True, side_effect=lambda *a, **k: order.append("delivered")):
            self.run_turn(steer_reads=True)
        self.assertEqual(order, ["delivered", "marked"])

    def test_a_backend_without_read_receipts_keeps_it_as_it_was(self):
        record = self.run_turn()
        self.assertEqual(record["status"], "sent")
        self.assertNotIn("target_ended", record)


class QueuedSteerTest(MergeFormClicks, TopicFixture, unittest.TestCase):
    """"补充当前任务" on a queued message opens the 补充 form filled in with it; submitted, the message goes into
    the running task."""

    def setUp(self):
        super().setUp()
        self.receive("om_run", "第一项任务")
        self.running = self.app.runtime.jobs.queue.get_nowait()
        self.running.execution_started = True
        self.running.backend_control = SimpleNamespace(steer=mock.Mock())
        self.receive("om_next", "顺便把日志也看一下", root="om_run", thread="omt_run")
        self.queued = self.app.runtime.jobs.queue.get_nowait()
        self.ctx_topic = self.topic("om_run")
        self.value = {"kind": "bridge_steer", "topic_id": self.queued.topic_id, "job_id": self.queued.job_id}
        self.app.record_job_state = mock.Mock(wraps=self.app.record_job_state)
        self.watch_repaints()

    def press(self, event_id="press"):
        return self.merge(self.queued, event_id)

    def test_queued_message_is_delivered_once_and_never_runs(self):
        self.press()
        self.running.backend_control.steer.assert_called_once_with("顺便把日志也看一下", "queued-steer-om_next")
        self.assertTrue(self.queued.cancelled_before_start)
        self.assertIsNone(self.app.runtime.jobs.find(self.queued.job_id))
        status = [c.args[2:4] for c in self.app.record_job_state.call_args_list if c.args[1] is self.queued]
        self.assertEqual(status[-1][0], "cancelled")
        self.assertIn(f"#{self.running.job_id}", status[-1][1])
        history = self.ctx_topic.history_path.read_text().splitlines()
        self.assertEqual(sum("顺便把日志也看一下" in line for line in history), 1)  # only the arrival record
        self.app.process_reply_job(self.queued, self.ctx)
        self.assertEqual(len(self.backend.calls), 0)

    def test_a_refused_supplement_keeps_the_message_queued(self):
        self.running.backend_control.steer.side_effect = SteerRefused("turn already finished")
        self.press()  # Said on the queued card (here, without cards, in one message), not as an error.
        self.assertRegex(str(self.app.messenger.send_message.call_args), "没有发出.*继续排队")
        self.assertFalse(self.queued.cancelled_before_start)
        self.assertIs(self.app.runtime.jobs.find(self.queued.job_id), self.queued)
        # Nothing was sent, so pressing again sends it.
        self.running.backend_control.steer.side_effect = None
        self.press("press-again")
        self.assertEqual(self.running.backend_control.steer.call_count, 2)
        self.assertTrue(self.queued.cancelled_before_start)

    def test_an_unconfirmed_supplement_never_runs_the_message_again(self):
        self.running.backend_control.steer.side_effect = RuntimeError("connection lost")
        self.press()  # It may be in the running task: the queued message must not repeat it.
        self.assertTrue(self.queued.cancelled_before_start)
        status = [c.args[2:4] for c in self.app.record_job_state.call_args_list if c.args[1] is self.queued]
        self.assertIn("送达未确认", status[-1][1])
        self.assertIn("送达未确认", str(self.app.messenger.send_message.call_args))

    def test_with_the_task_ahead_not_started_the_message_joins_its_request(self):
        self.running.backend_control = None
        self.running.execution_started = False
        self.press()
        self.assertTrue(self.queued.cancelled_before_start)
        self.assertIn("用户在任务开始前补充：\n顺便把日志也看一下", self.running.prompt_text)
        self.assertIn("开始后会一并处理", str(self.app.record_job_state.call_args_list[-1]))
        self.assertIn("开始后会一并处理", str(self.app.messenger.send_message.call_args))

    def third_message(self):
        self.receive("om_third", "补充第二项的验收要求", root="om_run", thread="omt_run")
        return self.app.runtime.jobs.queue.get_nowait()

    def press_job(self, job):
        return self.merge(job, "press-third")

    def test_third_message_joins_previous_queued_question_not_first_running_task(self):
        third = self.third_message()
        detached.remember_queued(self.ctx_topic.state_dir, "claude", self.queued)
        self.press_job(third)
        self.running.backend_control.steer.assert_not_called()
        self.assertIn("补充第二项的验收要求", self.queued.prompt_text)
        self.assertTrue(third.cancelled_before_start)
        record = find_job_record(self.ctx_topic.state_dir, third.message_id)
        self.assertEqual(record["merged_into_job_id"], self.queued.job_id)
        restored = runner_spawn.load_job(json.loads(
            detached.queued_path(self.ctx_topic.state_dir, self.queued.message_id).read_text())["job"])
        self.assertIn("补充第二项的验收要求", restored.prompt_text)
        with self.assertRaisesRegex(ValueError, "已结束"):
            self.open_merge_form(third, "press-third-again")
        self.assertEqual(self.queued.prompt_text.count("补充第二项的验收要求"), 1)

    def test_previous_question_starting_does_not_redirect_to_first_task(self):
        third = self.third_message()
        self.queued.execution_started = True
        self.queued.backend_control = SimpleNamespace(steer=mock.Mock())
        self.press_job(third)
        self.running.backend_control.steer.assert_not_called()
        self.queued.backend_control.steer.assert_called_once_with(
            "补充第二项的验收要求", "queued-steer-om_third")

    def test_reply_to_topic_root_after_first_task_finished_steers_previous_turn(self):
        self.app.runtime.unregister_reply_job(self.running)
        self.queued.execution_started = True
        self.queued.backend_control = SimpleNamespace(steer=mock.Mock())
        third = self.third_message()
        self.assertEqual(third.reply_to_message_id, self.running.message_id)
        self.press_job(third)
        self.queued.backend_control.steer.assert_called_once_with(
            "补充第二项的验收要求", "queued-steer-om_third")
        self.running.backend_control.steer.assert_not_called()

    def test_finished_previous_target_never_falls_back_to_first_running_task(self):
        third = self.third_message()
        self.app.runtime.unregister_reply_job(self.queued)
        self.press_job(third)
        self.running.backend_control.steer.assert_not_called()
        self.assertFalse(third.cancelled_before_start)
        self.assertRegex(str(self.app.messenger.send_message.call_args), f"#{self.queued.job_id}.*继续排队")

    def test_card_target_survives_restart_and_is_visible_before_click(self):
        self.backend.capabilities = lambda _: HarnessCapabilities(steering=True)
        self.running.timings["backend_requested"] = time.time() - 125
        with mock.patch.object(self.app.cards, "create_streaming_reply", return_value=None) as create:
            third = self.third_message()
        # The card's first line says where the message goes; its 补充 button names the task it sends it into.
        self.assertEqual(create.call_args.kwargs["status"], f"排队 · 这句话会在 #{self.queued.job_id} 结束后单独执行")
        self.assertIn(f"点“现在补给 #{self.queued.job_id}”，这句话马上交给 #{self.queued.job_id}", create.call_args.args[2])
        # U3: how long the task running ahead of it has run, and since when.
        self.assertIn(f"排队 · 这个话题前面还有 2 件 · #{self.running.job_id} 已运行 2分0", create.call_args.args[2])
        restored = runner_spawn.load_job(json.loads(json.dumps(runner_spawn.dump_job(third))))
        self.assertEqual(restored.steer_target_job_id, self.queued.job_id)
        self.assertEqual(find_job_record(self.ctx_topic.state_dir, third.message_id)["steer_target_job_id"],
                         self.queued.job_id)
        restored.harness_capabilities = SimpleNamespace(steering=True)
        self.assertEqual(steer_label(restored), f"现在补给 #{self.queued.job_id}")
        card = str(build_stop_action_row(restored, include_steer=True, label=steer_label(restored)))
        self.assertIn(f"现在补给 #{self.queued.job_id}", card)
        self.assertIn(f"#{self.queued.job_id}", queue_hint(restored))
        restored.execution_started = True  # Its own task runs: its 补充 supplements that task.
        self.assertEqual(steer_label(restored), STEER_LABEL)
        self.assertIn(STEER_LABEL, str(build_stop_action_row(restored, include_steer=True, label=steer_label(restored))))

    def test_legacy_queued_card_also_targets_nearest_preceding_question(self):
        third = self.third_message()
        third.steer_target_job_id = None  # Queued before target binding was introduced.
        self.press_job(third)
        self.running.backend_control.steer.assert_not_called()
        self.assertIn("补充第二项的验收要求", self.queued.prompt_text)

    def test_a_task_ahead_that_has_started_keeps_the_message_until_it_can_take_it(self):
        # #279: the click came between the hand-off and the backend being up.
        self.running.backend_control = None
        self.addCleanup(self.app.runtime.unregister_reply_job, self.running)
        self.press()
        self.assertTrue(self.queued.cancelled_before_start)
        self.assertIn("准备好后自动送入", str(self.app.record_job_state.call_args_list[-1]))
        control = SimpleNamespace(steer=mock.Mock(), supports_steer=True)
        self.running.backend_control = control
        for _ in range(50):
            if control.steer.called:
                break
            time.sleep(0.1)
        control.steer.assert_called_once_with("顺便把日志也看一下", "queued-steer-om_next")

    def test_a_started_job_opens_the_ordinary_form(self):
        self.running.backend_control = SimpleNamespace(steer=mock.Mock())
        self.queued.execution_started = True
        self.app.messenger.publish_card = mock.Mock()
        self.app.interaction.interaction_action(self.ctx_topic, {"chat_id": "oc_chat", "event_id": "press-started",
                                                                 "action_value": self.value})
        self.running.backend_control.steer.assert_not_called()
        self.app.messenger.publish_card.assert_called_once()  # a started job opens the ordinary supplement form


class ArrivalSteerTest(TopicFixture, unittest.TestCase):
    """COVEY_TOPIC_STEER (on by default): a message sent in a topic while its task runs goes into that task the way a
    click on its queued card's 补充 sends it (app/steer/steering.py steer_on_arrival): the message itself, one delivery
    record, DONE on the message and 已补充 on the task's card (no card of its own, B7); what sends nothing leaves it queued as
    the next round, a card of its own saying why and 没送到 on the task's."""

    def setUp(self):
        super().setUp()
        self.backend.declare(steering=True, steer_reads=True)
        self.receive("om_run", "第一项任务")
        self.running = self.app.runtime.jobs.queue.get_nowait()
        self.running.execution_started = True
        self.control = SimpleNamespace(steer=mock.Mock(return_value=None), supports_steer=True)
        self.running.backend_control = self.control
        self.running.timings["backend_requested"] = 0
        self.ctx_topic = self.topic("om_run")
        self.app.harness.context = self.ctx
        self.drawn = {}  # message id: (body, status line) of its card
        self.app.cards.create_streaming_reply = mock.Mock(side_effect=self.card)
        self.app.cards.close_streaming_reply = mock.Mock()
        self.app.cards.replace_record_card = mock.Mock(return_value=True)
        self.app.cards.update_job_streaming_reply = mock.Mock(return_value=True)
        self.app.cards.update_card_activity = mock.Mock(return_value=True)
        self.app.cards.set_task_element = mock.Mock(return_value=True)
        self.running.progress = SimpleNamespace(card_id="card-run", message_id="msg-run", sequence=1, disabled=False)

    def line_on_task(self):
        """The 最新补充 line the running task's card was given last."""
        calls = [c for c in self.app.cards.set_task_element.call_args_list if c.args[2].get("element_id") == "latest_request"]
        return calls[-1].args[2]["content"] if calls else ""

    def said(self):
        """What was sent to the topic since the first task was acknowledged."""
        return [str(c.args[2]) for c in self.app.messenger.send_message.call_args_list
                if "轮到就开始" not in str(c.args[2])]

    def card(self, ctx, job, content, **kwargs):
        self.drawn[job.message_id] = (content, kwargs.get("status", ""))
        return SimpleNamespace(card_id="card-" + job.message_id, message_id="msg-" + job.message_id, sequence=1,
                               disabled=False)

    def say(self, message, text):
        self.receive(message, text, root="om_run", thread="omt_run")
        return next(job for job in self.app.runtime.jobs.queue.queue if job.message_id == message)

    def delivery(self, message):
        return read_delivery(delivery_path(self.ctx_topic.state_dir, self.running.topic_id, "queued-steer-" + message))

    def receipt(self):
        return text_of(self.app.cards.replace_record_card.call_args.args[2])

    def others(self):
        """The topic's jobs besides the running one."""
        return [job for job in self.app.runtime.jobs.topic_jobs(self.running.topic_id, "oc_chat") if job is not self.running]

    def synchronous(self):
        return mock.patch("covey.app.steer.steering.background.start", side_effect=lambda _, fn, *a: fn(*a))

    def ended(self):
        """The running task's end, as its worker settles its supplements (app/turns/worker.py end_unread_steers)."""
        from covey.core.jobs import context_for_job
        with self.synchronous():
            self.app.steering.end_unread_steers(context_for_job(self.ctx, self.running), self.running)

    def test_a_message_while_the_task_runs_goes_into_it_and_its_card_becomes_the_receipt(self):
        queued = self.say("om_next", "等一下，别改那个文件")
        self.control.steer.assert_called_once_with("等一下，别改那个文件", "queued-steer-om_next")
        self.assertTrue(queued.cancelled_before_start)
        self.assertEqual(self.others(), [])
        # B7: no card of its own and no receipt card (DONE on the message says it went in), the task's card says 已补充.
        self.assertNotIn("om_next", self.drawn)
        self.app.cards.replace_record_card.assert_not_called()
        self.assertEqual(self.said(), [])
        self.assertIn("已补充 · 等一下，别改那个文件", self.line_on_task())
        record = find_job_record(self.ctx_topic.state_dir, "om_next")
        self.assertEqual((record["status"], record["merged_into_job_id"]), ("cancelled", self.running.job_id))
        delivery = self.delivery("om_next")
        self.assertEqual((delivery["status"], delivery["receipt"]["auto"], delivery["requeue"]["sender_id"]),
                         ("sent", True, "ou_user"))
        history = self.ctx_topic.history_path.read_text().splitlines()
        self.assertEqual(sum("别改那个文件" in line for line in history), 1)  # Its arrival's line alone.
        self.assertFalse([c for c in self.app.messenger.send_message.call_args_list if "已排队" in str(c)])
        self.app.process_reply_job(queued, self.ctx)
        self.assertEqual(len(self.backend.calls), 0)  # It never runs as a round of its own.

    def test_a_question_a_quick_look_takes_goes_neither_into_the_task_nor_into_the_history(self):
        # 忙时快问 (T1213, app/steer/quick_ask.py take): taken, nothing of the topic changes; not taken, a 补充 as before.
        taken = []
        self.app.quick_ask = lambda app, ctx, event, text: taken.append((event["message_id"], text)) or True
        self.receive("om_q", "进度怎么样了", root="om_run", thread="omt_run")
        self.assertEqual(taken, [("om_q", "进度怎么样了")])
        self.control.steer.assert_not_called()
        self.assertEqual(self.others(), [])
        self.assertNotIn("进度怎么样了", self.ctx_topic.history_path.read_text())
        self.app.quick_ask = lambda *args: False
        self.say("om_q2", "进度怎么样了")
        self.control.steer.assert_called_once_with("进度怎么样了", "queued-steer-om_q2")

    def test_the_look_reads_the_owners_own_words_not_the_threads_root_appended(self):
        # The review (T1213): a reply in a thread has parent_id = its root, and the model's text carries the root as
        # background; the look judges the owner's words alone, or it never takes a real one.
        taken = []
        self.app.quick_ask = lambda app, ctx, event, text: taken.append(text) or True
        self.app.handle_event({"chat_id": "oc_chat", "sender_id": "ou_user", "message_id": "om_q", "content": "进度怎么样了",
                               "root_id": "om_run", "thread_id": "omt_run", "parent_id": "om_run"}, self.ctx,
                              fetch_message_details=False)
        self.assertEqual(taken, ["进度怎么样了"])

    def test_a_message_handed_on_from_a_looks_card_is_never_looked_at_again(self):
        hook = mock.Mock(return_value=True)
        self.app.quick_ask = hook
        self.app.handle_event({"chat_id": "oc_chat", "sender_id": "ou_user", "message_id": "om_q", "content": "进度怎么样了",
                               "root_id": "om_run", "thread_id": "omt_run"}, self.ctx, fetch_message_details=False,
                              again=True)
        hook.assert_not_called()
        self.control.steer.assert_called_once_with("进度怎么样了", "queued-steer-om_q")

    def test_several_messages_in_a_row_each_go_in_once_in_order(self):
        for n in range(3):
            self.say(f"om_more_{n}", f"再补一条 {n}")
        self.assertEqual([c.args for c in self.control.steer.call_args_list],
                         [(f"再补一条 {n}", f"queued-steer-om_more_{n}") for n in range(3)])
        self.assertEqual([self.delivery(f"om_more_{n}")["status"] for n in range(3)], ["sent"] * 3)
        self.assertEqual(self.others(), [])
        # The same message again (Feishu delivers at least once) is never sent a second time.
        self.say("om_more_0", "再补一条 0")
        self.assertEqual(self.control.steer.call_count, 3)
        self.assertEqual(self.others(), [])

    def test_a_task_closing_takes_nothing_and_the_message_stays_queued_saying_why(self):
        self.control.steer.side_effect = SteerRefused("这一轮在收尾，收不了补充了；等它做完再发")
        queued = self.say("om_late", "再加一项")
        self.assertFalse(queued.cancelled_before_start)
        self.assertEqual(self.others(), [queued])
        # Not in: now it gets its card, which says why, and the task's card says 没送到 (B7).
        notice, status = self.drawn["om_late"]
        self.assertIn(f"没有补充到 #{self.running.job_id}：这一轮在收尾，收不了补充了", notice)
        self.assertNotIn("⚠", notice)
        self.assertNotIn("请在本轮结束后", notice)
        self.assertIn(f"点“现在补给 #{self.running.job_id}”", notice)
        self.assertEqual(status, f"排队 · 这句话会在 #{self.running.job_id} 结束后单独执行")
        self.assertEqual(queued.progress.card_id, "card-om_late")
        self.assertIn("没送到 · 再加一项：没有补充到", self.line_on_task())
        self.assertEqual(self.delivery("om_late")["status"], "refused")
        self.ended()  # Nothing was sent: it is the next round already, never queued a second time.
        self.assertEqual(self.others(), [queued])
        self.app.runtime.unregister_reply_job(self.running)
        self.app.process_reply_job(queued, self.ctx)
        self.assertEqual(len(self.backend.calls), 1)

    def test_a_task_waiting_for_an_answer_takes_nothing(self):
        self.control.pause_for_question = "fmt"
        queued = self.say("om_wait", "先这样")
        self.control.steer.assert_not_called()
        self.assertEqual(self.others(), [queued])
        self.assertIn(f"没有补充到 #{self.running.job_id}：它在等回答", self.drawn["om_wait"][0])
        self.assertIn("没送到", self.line_on_task())
        self.assertIsNone(self.delivery("om_wait"))

    def test_a_task_whose_answer_is_final_takes_nothing_and_the_message_runs_next(self):
        self.running.answer_finalized = True  # Its turn is over; its answer is being delivered.
        queued = self.say("om_after", "再看一下")
        self.control.steer.assert_not_called()
        self.assertEqual(self.others(), [queued])
        self.assertIn(f"没有补充到 #{self.running.job_id}：它已经结束", self.drawn["om_after"][0])
        self.assertEqual(self.drawn["om_after"][1], f"排队 · 这句话会在 #{self.running.job_id} 结束后单独执行")

    def test_with_the_switch_off_it_is_queued_as_before(self):
        with mock.patch("covey.app.steer.steering.topic_steer", return_value=False), \
                mock.patch("covey.app.submission.topic_steer", return_value=False):
            queued = self.say("om_next", "顺便看下日志")
        self.control.steer.assert_not_called()
        self.assertEqual(self.others(), [queued])
        body, status = self.drawn["om_next"]
        self.assertEqual(status, f"排队 · 这句话会在 #{self.running.job_id} 结束后单独执行")
        self.assertIn(f"点“现在补给 #{self.running.job_id}”，这句话马上交给 #{self.running.job_id}", body)
        self.assertIsNone(self.delivery("om_next"))

    def test_a_harness_without_supplements_queues_it(self):
        self.backend.declare()  # As dsh: no 补充.
        queued = self.say("om_next", "顺便看下日志")
        self.control.steer.assert_not_called()
        self.assertEqual(self.others(), [queued])
        self.assertEqual(self.drawn["om_next"][1], f"排队 · 这句话会在 #{self.running.job_id} 结束后单独执行")
        self.assertIn("这条消息排在前面的任务后面", self.drawn["om_next"][0])

    def test_a_supplement_that_went_in_puts_a_done_reaction_on_the_owners_message(self):
        self.app.messenger.react = mock.Mock(return_value="rid")
        self.say("om_next", "等一下，别改那个文件")
        self.app.messenger.react.assert_called_once_with(self.ctx.profile, "om_next", "DONE")
        self.assertNotIn("om_next", self.drawn)  # DONE is the whole receipt.
        self.app.cards.replace_record_card.assert_not_called()

    def test_a_reaction_that_fails_leaves_the_supplement_in_and_its_receipt(self):
        self.app.messenger.react = mock.Mock(side_effect=RuntimeError("feishu down"))
        queued = self.say("om_next", "x")
        self.assertTrue(queued.cancelled_before_start)
        self.assertEqual(self.delivery("om_next")["status"], "sent")
        self.assertIn("已补充", self.line_on_task())  # The task's card still says it.

    def test_no_reaction_when_it_was_refused(self):
        self.app.messenger.react = mock.Mock(return_value="rid")
        self.control.steer.side_effect = SteerRefused("任务正在收尾")
        self.say("om_refused", "a")
        self.assertEqual(self.delivery("om_refused")["status"], "refused")
        self.app.messenger.react.assert_not_called()

    def test_no_reaction_when_the_delivery_is_uncertain(self):
        self.app.messenger.react = mock.Mock(return_value="rid")
        self.control.steer.side_effect = RuntimeError("connection lost")
        self.say("om_unsure", "b")
        self.assertEqual(self.delivery("om_unsure")["status"], "uncertain")
        self.app.messenger.react.assert_not_called()

    def test_no_reaction_while_the_supplement_is_held_for_a_task_not_ready(self):
        self.app.messenger.react = mock.Mock(return_value="rid")
        self.running.backend_control = None  # Started, its backend not up yet: held.
        self.say("om_held", "c")
        self.assertEqual(self.delivery("om_held")["status"], "held")
        # Waiting for its task: OneSecond, not DONE (``settle_steer`` puts DONE on once it is in).
        self.app.messenger.react.assert_called_once_with("unit", "om_held", "OneSecond")

    def test_a_held_one_gets_done_on_its_message_once_it_is_in(self):
        # B7: no card of its own, so OneSecond (held) turns into DONE (sent) on the message itself.
        self.app.messenger.react = mock.Mock(return_value="rid")
        self.app.messenger.reaction_ids = mock.Mock(return_value=["r1"])
        self.app.messenger.unreact = mock.Mock(return_value=True)
        self.running.backend_control = None
        self.say("om_held", "c")
        self.assertNotIn("om_held", self.drawn)
        with self.synchronous():
            self.app.steering.settle_steer(self.ctx_topic, self.running, "queued-steer-om_held", status="sent", error="")
        self.assertEqual([c.args[1:] for c in self.app.messenger.react.call_args_list],
                         [("om_held", "OneSecond"), ("om_held", "DONE")])
        self.app.messenger.unreact.assert_called_once_with(self.ctx.profile, "om_held", "r1")

    def test_an_unconfirmed_one_never_runs_again_and_keeps_its_check(self):
        self.control.steer.side_effect = RuntimeError("connection lost")
        queued = self.say("om_next", "x")
        self.assertTrue(queued.cancelled_before_start)
        delivery = self.delivery("om_next")
        self.assertEqual(delivery["status"], "uncertain")
        self.assertNotIn("om_next", self.drawn)
        self.assertEqual(self.said(), ["这条补充送达没有确认，不会自动重发。需要的话再说一次。"])
        self.assertIn("未确认", self.line_on_task())
        self.ended()
        self.assertEqual(self.others(), [])  # Rule 6: it may have arrived, so it is never queued by itself.

    def test_one_its_task_never_read_becomes_the_next_round_once(self):
        self.say("om_next", "等一下，别改那个文件")
        self.ended()
        again, = self.others()
        self.assertTrue(again.message_id.startswith("requeue-"))
        self.assertEqual((again.user_text, again.prompt_text, again.sender_id, again.topic_id),
                         ("等一下，别改那个文件", "等一下，别改那个文件", "ou_user", self.running.topic_id))
        delivery = self.delivery("om_next")
        self.assertEqual((delivery["requeue_state"], delivery["requeued_job_id"]), ("queued", again.job_id))
        self.assertEqual(self.said(), [])  # Its own turn's card is the sign (B7: no receipt card to repaint).
        # Once: the end again, the Bridge after a runner, a restart, a click queue nothing more.
        self.ended()
        detached.queue_lost(self.app, self.running, self.ctx)
        detached.queue_stranded(SimpleNamespace(apps={"claude": self.app}, runtime=self.app.runtime), self.ctx, None)
        token = delivery["token"]
        with self.assertRaisesRegex(ValueError, "已经排过队"):
            self.app.steering.steer_receipt_action(self.ctx_topic, "oc_chat", REQUEUE_KIND, {"token": token}, "click")
        self.assertEqual(self.others(), [again])

    def test_a_stopped_task_leaves_it_to_the_owner(self):
        self.say("om_next", "等一下")
        self.running.cancel_event.set()  # The owner stopped the turn and what came with it.
        self.ended()
        self.assertEqual(self.others(), [])  # Nothing queued by itself.
        self.assertEqual(self.said(), ["这条补充没有送到：任务已结束，模型没有读到。需要的话再说一次。"])
        self.assertNotIn("requeue_next", self.delivery("om_next"))

    def test_one_held_until_the_task_could_take_it_becomes_the_next_round_when_it_ends_first(self):
        self.running.backend_control = None  # Started, its backend not up yet: the supplement is held.
        queued = self.say("om_next", "先别动配置")
        self.assertTrue(queued.cancelled_before_start)
        self.assertEqual(self.delivery("om_next")["status"], "held")
        with self.synchronous():
            from covey.core.jobs import context_for_job
            self.app.steering.settle_held_at_end(context_for_job(self.ctx, self.running), self.running)
        again, = self.others()
        self.assertEqual(again.user_text, "先别动配置")
        self.assertEqual(self.delivery("om_next")["requeued_job_id"], again.job_id)

    def test_a_task_runner_marks_it_and_its_bridge_queues_it(self):
        self.say("om_next", "等一下")
        with mock.patch.object(type(self.app.runtime), "in_runner", new_callable=mock.PropertyMock, return_value=True):
            self.ended()
        self.assertEqual(self.others(), [])
        self.assertTrue(self.delivery("om_next")["requeue_next"])
        # Its own mark: a release before it reads every requeue_auto as the butler's.
        self.assertNotIn("requeue_auto", self.delivery("om_next"))
        self.assertEqual(self.said(), [])  # On its way to a round of its own: nothing to say.
        with mock.patch("covey.app.steer.steering.topic_steer", return_value=False):
            detached.queue_lost(self.app, self.running, self.ctx)  # Off: the Bridge reads none of them.
        self.assertEqual(self.others(), [])
        with self.synchronous():
            detached.queue_lost(self.app, self.running, self.ctx)  # The Bridge, once the runner is done.
        again, = self.others()
        self.assertEqual(self.delivery("om_next")["requeued_job_id"], again.job_id)

    def test_one_whose_turn_ended_with_no_bridge_is_queued_at_the_next_start_by_its_harness(self):
        self.say("om_next", "等一下")
        with mock.patch.object(type(self.app.runtime), "in_runner", new_callable=mock.PropertyMock, return_value=True):
            self.ended()
        self.app.runtime.unregister_reply_job(self.running)  # Gone while no Bridge watched it.
        butler = SimpleNamespace(steering=SimpleNamespace(queue_stranded=mock.Mock(return_value=[])),
                                 harness=SimpleNamespace(context=self.ctx))
        gateway = SimpleNamespace(apps={"butler": butler, "claude": self.app}, runtime=self.app.runtime)
        with self.synchronous():
            detached.queue_stranded(gateway, self.ctx, butler)
        again, = self.app.runtime.jobs.topic_jobs(self.running.topic_id, "oc_chat")
        self.assertEqual(self.delivery("om_next")["requeued_job_id"], again.job_id)
        # The butler's app is handed the records it may take, the topic's among them only for its Harness to judge.
        self.assertTrue(butler.steering.queue_stranded.call_args.kwargs["butler"])

    def test_a_recall_of_one_that_went_in_tells_its_task(self):
        from covey.app.steer import source_watch
        self.say("om_next", "等一下，别改那个文件")
        self.assertEqual(source_watch.steer_target(self.app.runtime, self.ctx_topic.state_dir, "oc_chat", "om_next"),
                         (self.running.job_id, self.running.topic_id))
        self.assertIsNone(source_watch.steer_target(self.app.runtime, self.ctx_topic.state_dir, "oc_chat", "om_other"))


class ArrivalRuleTest(unittest.TestCase):
    """app/submission.py steers_on_arrival: which message goes into the task before it as it arrives."""

    def job(self, **fields):
        values = dict(job_id=2, steer_target_job_id=1, topic_id="t" * 32, chat_id="oc_chat",
                      harness_capabilities=HarnessCapabilities(steering=True))
        values.update(fields)
        return SimpleNamespace(**values)

    def target(self, **fields):
        values = dict(job_id=1, cancel_event=threading.Event(), execution_started=True, backend_control=object())
        values.update(fields)
        values["runtime"] = SimpleNamespace(backend_control=values.pop("backend_control"), answer_finalized=False)
        target = SimpleNamespace(**values)
        target.backend_control = target.runtime.backend_control
        target.answer_finalized = False
        return target

    def test_only_a_steering_topic_task_that_has_started_takes_it(self):
        from covey.app.submission import steers_on_arrival
        from covey.core import butler
        self.assertTrue(steers_on_arrival(self.job(), [self.target()]))
        self.assertTrue(steers_on_arrival(self.job(), [self.target(backend_control=None)]))  # Starting: held.
        self.assertTrue(steers_on_arrival(self.job(), [self.target(backend_control=SimpleNamespace(
            pause_for_question="q"))]))  # Waiting for an answer: tried, its card says why nothing went.
        self.assertFalse(steers_on_arrival(self.job(), []))
        self.assertFalse(steers_on_arrival(self.job(), [self.target(execution_started=False, backend_control=None)]))
        ended = self.target()
        ended.cancel_event.set()
        self.assertTrue(steers_on_arrival(self.job(), [ended]))  # Ended, not gone yet: tried, the card says why.
        self.assertFalse(steers_on_arrival(self.job(steer_target_job_id=3), [self.target()]))  # Bound to another.
        self.assertFalse(steers_on_arrival(self.job(harness_capabilities=HarnessCapabilities()), [self.target()]))
        with mock.patch("covey.app.submission.topic_steer", return_value=False):
            self.assertFalse(steers_on_arrival(self.job(), [self.target()]))
        with mock.patch("covey.app.submission.traits_of", return_value=butler.BUTLER):
            self.assertFalse(steers_on_arrival(self.job(), [self.target()]))  # The butler's go their own way.


class QueuedLabelTest(TopicFixture, unittest.TestCase):
    """A queued card's 补充 reads 现在补给 #N (the task its click sends the message into); once the card's own task
    runs, a click supplements that task, and the label says 补充 again."""

    def started(self, label="现在补给 #1"):
        from covey.app.clicks.task_card import StreamingReply
        self.receive("om_a", "one")
        job = self.app.runtime.jobs.queue.get_nowait()
        job.execution_started = True
        job.progress = StreamingReply("card-a", "om_card", sequence=1, steer_label=label)
        return job, self.topic("om_a")

    def test_the_first_status_line_gives_the_button_its_label_back_in_the_same_batch(self):
        job, ctx = self.started()
        job.body_clear_pending = True
        with FakeCardKit() as lark:
            self.assertTrue(self.app.cards.update_card_activity(ctx, job, "执行中 · 已运行 0 秒"))
            self.assertTrue(self.app.cards.update_card_activity(ctx, job, "执行中 · 已运行 2 秒"))
        first, second = lark.calls
        actions = [json.loads(a["params"]["element"]) for a in json.loads(first.data["actions"])]
        self.assertEqual([a["element_id"] for a in actions], ["activity", "answer", "steer_action"])
        self.assertEqual((actions[2]["text"]["content"], actions[2]["value"]["job_id"]), (STEER_LABEL, job.job_id))
        self.assertTrue(second.path.endswith("/elements/activity"))
        self.assertEqual(job.progress.steer_label, "")

    def test_an_answer_before_the_first_line_relabels_it_on_its_own_once(self):
        job, ctx = self.started()
        with FakeCardKit() as lark:
            self.app.cards.update_card_activity(ctx, job, "执行中")
            self.app.cards.update_card_activity(ctx, job, "执行中 · 已运行 2 秒")
        self.assertEqual([c.path.rsplit("/", 1)[-1] for c in lark.calls], ["steer_action", "activity", "activity"])
        self.assertEqual(json.loads(lark.calls[0].data["element"])["text"]["content"], STEER_LABEL)

    def test_a_card_drawn_with_its_label_needs_none(self):
        job, ctx = self.started(label="")
        job.body_clear_pending = True
        with FakeCardKit() as lark:
            self.app.cards.update_card_activity(ctx, job, "执行中")
        actions = [json.loads(a["params"]["element"])["element_id"] for a in json.loads(lark.calls[0].data["actions"])]
        self.assertEqual(actions, ["activity", "answer"])

    def test_the_card_remembers_the_label_it_was_drawn_with(self):
        from covey.app.submission import queued_status
        from covey.cards.streaming import build_stream_card
        self.receive("om_a", "one")
        job = self.app.runtime.jobs.queue.get_nowait()
        job.steer_target_job_id, job.harness_capabilities = 7, HarnessCapabilities(steering=True)
        stream = self.app.cards.stream
        card = build_stream_card("排队中", "任务", stream, job=job, include_stop_action=True, status=queued_status(job))
        self.assertIn("这句话会在 #7 结束后单独执行", text_of(card))
        self.assertEqual(stream._progress(card, "card-q", "om_q").steer_label, "现在补给 #7")
        job.execution_started = True
        running = build_stream_card("执行中", "任务", stream, job=job, include_stop_action=True)
        self.assertEqual(stream._progress(running, "card-r", "om_r").steer_label, "")


class ButlerEditRequeueTest(TopicFixture, unittest.TestCase):
    """Unaliased butler edit supplements auto-requeue back into the butler topic without creating a numbered topic."""

    def test_unaliased_edit_supplement_stays_in_butler_topic_and_records_history(self):
        from covey.core.butler import butler_topic_id
        from covey.core.deliveries import delivery_token
        from covey.core.topics import topic_files

        chat = "oc_private"
        butler_tid = butler_topic_id(chat)
        state = self.ctx.state_dir
        self.app.harness.context = self.ctx
        tpath = state / "topics" / butler_tid / "topic.json"
        tpath.parent.mkdir(parents=True, exist_ok=True)
        tpath.write_text(json.dumps({
            "topic_id": butler_tid, "chat_id": chat, "main_thread": True,
            "workspace_name": self.ctx.workspace_name, "workdir": str(self.ctx.workdir),
            "harness_id": self.app.spec.name, "binding_revision": 1,
        }))

        mid = "edit-om_card123-1796458598020"
        path = delivery_path(state, butler_tid, mid)
        text = "【用户编辑了刚才的消息】修改后的全文如下，以它为准：\n\n真实卡片内容"
        record = {
            "status": "refused", "text": text, "topic_id": butler_tid, "chat_id": chat,
            "job_id": 11, "job_key": "om_orig", "token": delivery_token(butler_tid, mid),
            "mid": mid, "saved_at": time.time(), "requeue_auto": True,
            "requeue": {"text": text, "prompt": text, "sender_id": "ou_owner"},
        }
        save_delivery(path, record)

        with mock.patch.dict(os.environ, {"COVEY_BUTLER": "1"}):
            queued = self.app.steering._queue_marked(self.ctx, [(path, record)], chat, "butler end")
            self.assertEqual(len(queued), 1)
            # Only the butler topic exists; no orphan numbered topic was spawned.
            self.assertEqual([p.parent.name for p in topic_files(state)], [butler_tid])
            job = self.app.runtime.jobs.queue.get_nowait()
            self.assertEqual(job.topic_id, butler_tid)
            # Synthetic edit-* message id unwraps to its real Feishu message ID for replies.
            target_ctx = self.app.submission.event_context(self.app.harness.context, {"chat_id": chat, "message_id": mid})
            self.assertEqual(target_ctx.reply_to_message_id, "om_card123")
            # Missing user row was recorded in the target topic's history.jsonl.
            hist = [json.loads(line) for line in (state / "topics" / butler_tid / "history.jsonl").read_text().splitlines()]
            self.assertEqual(len(hist), 1)
            self.assertEqual((hist[0]["role"], hist[0]["message_id"], hist[0]["content"]), ("user", mid, text))
