"""负责人话题串 (docs/projects.md 负责人话题串): what a project's lead hands its topics is said
in the thread under its 专项卡 (app/project/lead_thread.py handed), the held task card of a lead's turn the owner is in goes in that
thread (core/placement.py thread_card, app/clicks/cards.py Cards.reveal, app/clicks/task_card.py card_target), and a message in the
thread is the lead's."""
from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from support import enter_context
from support.records import write_job, write_topic

from test_project_lead import CHAT, LEAD, PID, ToolsCase

from covey.app.butler.quiet_delivery import QuietDelivery
from covey.app.clicks import cards as cards_module
from covey.app.clicks.cards import Cards
from covey.app.clicks.task_card import card_target
from covey.app.project import lead_thread
from covey.core import placement, projects
from covey.core.topics import message_topic, remember_topic_message, route_message

CARD = "om_project_card"
TASK = "把旧库 2024 年账单导成 csv，按月分文件"


class ThreadCase(ToolsCase):
    """A lead's project with its 专项卡 sent (CARD, routed to the lead as app/project/project_cards.py routes it); the messages
    sent are kept in ``self.sent`` (the lead-thread ones in ``lines``), each given the id om_line<n>."""

    def setUp(self):
        super().setUp()
        projects.update_card(self.state, PID, card_id="card-p", message_id=CARD, sequence=0)
        remember_topic_message(self.state, LEAD, CHAT, CARD)
        route_message(self.state, CHAT, CARD, LEAD, holder=LEAD)
        self.sent, self.broken = [], False
        enter_context(self, mock.patch.object(self.env.messenger, "send_message", side_effect=self.say))

    def say(self, profile, chat, text, key, *, reply_to_message_id="", voice=None, on_sent=None, **kwargs):
        if self.broken and "lead-thread" in key:
            raise RuntimeError("lark-cli down")
        message = f"om_line{len(self.sent) + 1}"
        self.sent.append(SimpleNamespace(chat=chat, text=text, key=key, reply_to=reply_to_message_id, message=message))
        if on_sent is not None:
            on_sent(message)
        return True

    def lines(self):
        return [sent for sent in self.sent if "lead-thread" in sent.key]

    def start(self, request_id="r1", **args):
        fields = dict(title="导出旧账单", prompt=TASK, workspace="project", readonly=True, why="脚本在这个仓库")
        fields.update(args)
        answer = self.tool("project_topic_start", request_id=request_id, **fields)
        self.assertTrue(answer["ok"], answer)
        return answer["data"]["topic_id"]


class HandedTest(ThreadCase):
    def test_a_topic_opened_is_said_under_the_card_word_for_word_and_the_line_is_the_leads(self):
        topic = self.start()
        [line] = self.lines()
        self.assertEqual((line.chat, line.reply_to), (CHAT, CARD))
        self.assertRegex(line.text, r"^→ T\d+ 开工：导出旧账单\n\n")
        self.assertIn(TASK, line.text)
        self.assertEqual(message_topic(self.state, CHAT, line.message), LEAD)
        self.assertTrue(topic)

    def test_words_added_and_a_stop_are_said_with_what_came_along(self):
        topic = self.start()
        answer = self.tool("project_topic_send", request_id="r2", thread=topic, text="再把 2023 年的也导出来",
                           note="财务要对比两年")
        self.assertTrue(answer["ok"], answer)
        answer = self.tool("project_topic_stop", request_id="r3", thread=topic, why="用户说先不导了")
        self.assertTrue(answer["ok"], answer)
        start, send, stop = self.lines()
        self.assertRegex(send.text, r"^→ T\d+ 加话\n\n再把 2023 年的也导出来\n\n背景：财务要对比两年$")
        self.assertRegex(stop.text, r"^⏹ 停了 T\d+：用户说先不导了$")
        self.assertEqual({line.reply_to for line in (start, send, stop)}, {CARD})

    def test_a_request_run_again_is_said_under_the_same_key(self):
        self.start("r1")
        self.start("r1")
        keys = [line.key for line in self.lines()]
        self.assertEqual(len(set(keys)), 1, keys)

    def test_a_project_without_its_card_says_nothing(self):
        projects.update_card(self.state, PID, card_id="", message_id="")
        self.start()
        self.assertEqual(self.lines(), [])

    def test_a_line_that_fails_leaves_the_hand_out_done_and_is_logged(self):
        self.broken = True
        log = enter_context(self, mock.patch.object(self.env.runtime, "log"))
        topic = self.start()
        self.assertIn(topic, projects.read_record(self.state, PID)["threads"])
        self.assertTrue(any("lead thread line not sent" in str(call) for call in log.call_args_list))


class WordsTest(unittest.TestCase):
    def test_a_long_task_is_cut_and_says_how_much_more_and_where(self):
        text = lead_thread.words(SimpleNamespace(args={"title": "长任务", "prompt": "字" * (lead_thread.SHOWN + 500)}),
                                 "start", "T3")
        self.assertTrue(text.endswith("…（还有 500 字，全文在 T3 的话题串里）"), text[-40:])
        self.assertEqual(text.count("字"), lead_thread.SHOWN + 1)  # The kept ones and the note's "500 字".

    def test_what_came_along_is_named_without_memory_codes(self):
        text = lead_thread.words(SimpleNamespace(args={"text": "看图修", "attachments": ["图片 1"], "memory": ["K3F", "R2A"],
                                                       "approval": "A1"}), "send", "T4")
        self.assertIn("附件：图片 1\n带上 2 条记忆\n带上了部署授权", text)
        self.assertNotIn("K3F", text)


class ThreadCardTest(ThreadCase):
    def owner_turn(self, message_id="om_owner_1"):
        write_job(self.state, "lead-owner", topic_id=LEAD, chat_id=CHAT, job_id=2, status="running", message_id=message_id)
        return {"topic_id": LEAD, "chat_id": CHAT, "message_id": message_id}

    def test_on_a_turn_the_owner_is_in_goes_under_the_card_and_a_wake_up_does_not(self):
        self.assertEqual(placement.thread_card(self.state, self.owner_turn()), CARD)
        self.assertEqual(placement.thread_card(self.state, self.owner_turn(projects.wake_id(PID, 3))), "")

    def test_a_topic_of_the_project_is_none_of_it(self):
        topic = self.start()
        self.assertEqual(placement.thread_card(self.state, {"topic_id": topic, "chat_id": CHAT, "message_id": "om_x"}), "")

    def test_the_card_goes_where_thread_card_says_and_missing_card_stays_held(self):
        held = SimpleNamespace(card_deferred=True, cancel_requested_at=None, answer_finalized=False, topic_id=LEAD,
                               chat_id=CHAT, message_id="om_owner_1", reply_to_message_id="om_owner_1", card_reply_to="")
        cards = SimpleNamespace(_send_held=mock.Mock(return_value=True))
        ctx = SimpleNamespace(state_dir=self.state)
        enter_context(self, mock.patch.object(cards_module, "held_due", return_value=True))
        projects.update_card(self.state, PID, card_id="", message_id="")
        self.assertFalse(Cards.reveal(cards, ctx, held, "执行中"))
        cards._send_held.assert_not_called()
        projects.update_card(self.state, PID, card_id="card-p", message_id=CARD, sequence=0)
        self.assertTrue(Cards.reveal(cards, ctx, held, "执行中"))
        self.assertEqual((held.card_reply_to, card_target(held)), (CARD, CARD))
        cards._send_held.assert_called_once()

    def test_a_card_in_the_thread_leaves_what_the_turn_says_where_it_was(self):
        """QuietDelivery.bare: with its card under the 专项卡, a lead's turn still says its failure, its question's words and
        its fallback at the chat's top level, never in a thread under the owner's message; a butler card's turn is not bare."""
        turn = SimpleNamespace(progress=object(), card_reply_to=CARD, topic_id=LEAD, chat_id=CHAT, message_id="om_owner_1")
        delivery = SimpleNamespace(job=turn, ctx=SimpleNamespace(state_dir=self.state))
        self.assertTrue(QuietDelivery.bare(delivery))
        turn.card_reply_to = ""
        self.assertFalse(QuietDelivery.bare(delivery))

    def test_an_ordinary_card_answers_the_message_of_its_turn(self):
        self.assertEqual(card_target(SimpleNamespace(card_reply_to="", reply_to_message_id="om_a")), "om_a")


class TalkInThreadTest(ThreadCase):
    """A message in the card's thread, or quoting a line of it, is the lead's: not the butler's, routed to the lead's topic."""

    def event(self, message, parent):
        return {"chat_id": CHAT, "chat_type": "p2p", "message_id": message, "parent_id": parent, "root_id": CARD,
                "thread_id": "omt_card", "content": '{"text":"先做 2024 年的"}', "message_type": "text"}

    def test_the_thread_is_the_leads(self):
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="claude", workdir=str(self.state),
                    workspace_name="project", project=projects.project_field(PID, projects.LEAD))
        self.start()
        [line] = self.lines()
        for event in (self.event("om_said_1", CARD), self.event("om_said_2", line.message)):
            self.assertIsNone(self.app.butler.app_for(self.ctx, event, True))
            app, target = self.app.topics.route_or_refuse(self.ctx, event)
            self.assertEqual(target.topic_id, LEAD)


class LeadTopDeliveryTest(ThreadCase):
    """Under COVEY_LEAD_THREAD=1, a lead turn's revealed progress card lives in the lead thread, so its question card
    and recovery card still go directly to the chat top level instead of hanging under the owner's message."""

    def test_revealed_lead_card_still_places_question_and_recovery_card_at_top_level(self):
        from covey.app.clicks.task_controls import TOP_CARD
        from covey.app.questions.question_display import QuestionDisplay
        from covey.core.jobs import find_job_record

        write_job(self.state, "om_lead_turn", topic_id=LEAD, chat_id=CHAT, job_id=12, status="failed",
                  message_id="om_lead_turn", reply_to_message_id="om_lead_turn",
                  card_id="card-in-thread", card_message_id="om_card_in_thread", user_text="查一下专项进展")

        # QuestionDisplay.ask_block_for does not treat the revealed lead-thread card as an in-thread card.
        ask = QuestionDisplay.ask_block_for(self.ctx, {"job_key": "om_lead_turn", "topic_id": LEAD, "chat_id": CHAT})
        self.assertIsNotNone(ask)

        # TaskControls.show_recovery_card skips repainting the thread card, sends one top-level card, and repoints the
        # record to it; a second call repaints that top-level card in place.
        claude = self.app.apps["claude"]
        replace = enter_context(self, mock.patch.object(claude.cards, "replace_record_card", return_value=True))
        create_send = enter_context(self, mock.patch.object(
            claude.messenger, "create_and_send_card", return_value=("card-top-1", "om_top_recover")))
        record = find_job_record(self.state, "om_lead_turn")
        self.assertTrue(claude.controls.show_recovery_card(self.ctx, record))
        replace.assert_not_called()
        create_send.assert_called_once()
        self.assertEqual(create_send.call_args.kwargs.get("reply_to_message_id"), "")
        self.assertIs(create_send.call_args.kwargs.get("in_thread"), False)
        updated = find_job_record(self.state, "om_lead_turn")
        self.assertEqual((updated["card_id"], updated["card_message_id"], updated.get(TOP_CARD)),
                         ("card-top-1", "om_top_recover", True))
        # Calling show_recovery_card again now repaints the top-level recovery card in place.
        self.assertTrue(claude.controls.show_recovery_card(self.ctx, updated))
        replace.assert_called_once()
        self.assertEqual(create_send.call_count, 1)


if __name__ == "__main__":
    unittest.main()
