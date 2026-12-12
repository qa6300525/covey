"""话题区 (docs/butler.md 话题, the owner's choice of 2026-11-07 noon): a topic the butler opens hangs its
thread under the owner's question; a second one on the same question gets a topic card at the top level as its root;
the relay is a message of its own at the top level and is the topic's; quoting the card handed on to one topic alone goes to that topic. main-thread.json's
desk_topics, retired on 2026-11-09, opens no front-desk topic."""
from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.butler import switch_on
from test_compat_desk_topics import OWNER, DeskCase
from test_butler_topics import CHAT

from covey.app.turns import answer_cards
from covey.app.butler import butler_relay, relay_targets
from covey.cards import relay_card
from covey.app.artifacts import answer_files, artifact_key
from covey.cards.answer_card import ARTIFACTS_ID, tail
from covey.cards.review import answer_card
from covey.app.questions.question_display import standalone_card
from covey.cards.question_cards import settled_element, settled_peek
from covey.app.prompts import BUTLER_RULES_TEXT, butler_message
from covey.core import butler, butler_opened, butler_settings
from covey.core.jobs import job_key, upsert_job_record
from covey.core.butler import TOPIC
from covey.core.state import read_object, write_json
from covey.app.butler.butler import Butler
from covey.core.topics import (context_for_topic, load_topic, message_topic, remember_topic_message, route_message,
                                        routed_topic, topic_key)
from covey.feishu.message_request import reply_in_thread

BUTLER_CARD = "om_main_card"  # The butler job's card, quoting the owner's question at the top level.


class AreaCase(DeskCase):
    def setUp(self):
        super().setUp()
        upsert_job_record(self.ctx.state_dir, "main-job", card_id="card-main", card_message_id=BUTLER_CARD)


class OpenTest(AreaCase):
    def test_the_thread_hangs_under_the_owners_question(self):
        data, job = self.opened()
        self.app.messenger.create_and_send_card.assert_not_called()  # No topic card.
        self.assertEqual(data["root_message_id"], OWNER)
        self.assertEqual(data["topic_id"], topic_key(CHAT, OWNER))
        self.assertIs(butler.traits(data["topic_id"], CHAT), TOPIC)
        topic = load_topic(self.ctx.state_dir, data["topic_id"])
        self.assertEqual(topic["root_id"], OWNER)
        self.assertNotIn("quote", topic)
        # The question is the topic's now: replies to it go in its thread, quotes of it to the topic.
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, OWNER), data["topic_id"])
        self.assertEqual((job.topic_id, job.reply_to_message_id), (data["topic_id"], OWNER))
        self.assertTrue(reply_in_thread(CHAT, OWNER))
        self.assertIn("话题串挂在用户这条提问下面", self.start("open")["text"])

    def test_a_second_topic_on_the_same_question_gets_a_card_root(self):
        first, _ = self.opened("one")
        answer = self.start("two", title="改看板")
        self.assertTrue(answer["ok"], answer)
        self.app.messenger.create_and_send_card.assert_called_once()  # A topic card at the top level.
        self.assertTrue(answer["data"]["root_message_id"].startswith("om_root"))
        self.assertNotEqual(answer["data"]["topic_id"], first["topic_id"])
        self.assertIn("根是顶层一张小卡", answer["text"])
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, OWNER), first["topic_id"])

    def test_the_place_is_decided_once(self):
        record = butler_opened.record_path(self.ctx.state_dir, SimpleNamespace(id="once"))
        self.opened("once")
        saved = read_object(record)
        self.assertEqual((saved["area_root"], saved["area_taken"]), (OWNER, False))
        self.assertNotIn("desk", saved)

    def test_desk_topics_left_true_opens_a_topic_area_all_the_same(self):
        # Retired on 2026-11-09 (the owner: 下线): front-desk topics opened as before no more.
        (self.ctx.state_dir / butler_settings.FILE).write_text(json.dumps({"mode": "agent", "desk_topics": True}))
        data, _ = self.opened("desk")
        self.assertIs(butler.traits(data["topic_id"], CHAT), TOPIC)
        self.assertNotIn("desk", load_topic(self.ctx.state_dir, data["topic_id"])["origin"])
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, OWNER), data["topic_id"])
        self.assertFalse((self.ctx.state_dir / "main-thread" / "desk").exists())  # No registry entry either.


class RelayTest(AreaCase):
    def opened_turn(self, request="open", title="查日志", **timings):
        data, job = self.opened(request, title=title)
        token = butler_opened.request_token(SimpleNamespace(id=request))
        turn = make_job(job_id=job.job_id, chat_id=CHAT, message_id="main-" + token, topic_id=data["topic_id"],
                        timings=timings)
        return data, turn

    def test_it_quotes_the_main_card_and_is_the_topics(self):
        data, turn = self.opened_turn()
        target = relay_targets.relay_target(self.ctx.state_dir, turn)
        self.assertEqual((target["reply_to"], target["topic_id"], target["main_key"]), (BUTLER_CARD, data["topic_id"],
                                                                                         "main-job"))

    def test_the_second_topic_of_a_message_links_its_you_asked_to_its_own_root(self):
        # S6 (T444, 2026-11-08): both relays linked to the question's thread, which is the first topic's.
        upsert_job_record(self.ctx.state_dir, "main-job", user_text="A 和 B 两件事")
        first, first_turn = self.opened_turn("one")
        second, second_turn = self.opened_turn("two", title="改看板")  # Another topic of the message (W2-B: not the same call).
        self.assertTrue(second["root_message_id"].startswith("om_root"))
        links = []
        with mock.patch("covey.app.topic_links.topic_thread_link",
                        side_effect=lambda state, topic, **kwargs: links.append(topic) or ("https://link", "thread")):
            for turn in (first_turn, second_turn):
                block = relay_targets.ask_for(self.ctx.state_dir, turn, relay_targets.relay_target(self.ctx.state_dir, turn))
                self.assertIn("A 和 B 两件事", str(block))  # The words are the owner's question either way.
        # Each relay opens its own topic's thread (2026-11-10: 都能跳转到话题上); the second topic's root is its own.
        self.assertEqual(links, [first["topic_id"], second["topic_id"]])

    def test_threaded_a_quick_answer_is_a_message_of_its_own_quoting_no_card(self):
        _, turn = self.opened_turn(backend_requested=100.0, execution_finished=130.0)
        send = mock.Mock(side_effect=lambda chat, text, key, reply_to, card, on_sent: on_sent("om_relay") or True)
        self.assertEqual("sent", butler_relay.relay(self.ctx.state_dir, turn, relay_card.DONE, send=send, text="答案",
                                                  at=130.0, took=30.0, artifacts=0, inputs=["Claude Code"], outputs=[]))
        self.assertEqual(send.call_args.args[3], "")


class SettleTest(AreaCase):
    """after_runner: the butler's card handed on to one topic alone routes quotes to it."""

    def test_a_card_handed_on_to_one_topic_routes_quotes_to_it(self):
        data, _ = self.opened()
        upsert_job_record(self.ctx.state_dir, "main-job", status="done")
        gateway = SimpleNamespace(apps=self.app.topics.apps, runtime=self.app.runtime)
        butler_job = SimpleNamespace(message_id="main-job", job_id=1, chat_id=CHAT, topic_id=self.main)
        messenger = self.app.topics.apps["claude"].messenger
        with mock.patch.object(messenger, "send_message") as send:
            butler_relay.after_runner(gateway, butler_job, self.ctx)
        send.assert_not_called()
        # Quoting it goes there, a reply to it stays the butler's.
        self.assertEqual(routed_topic(self.ctx.state_dir, CHAT, BUTLER_CARD), data["topic_id"])
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, BUTLER_CARD), self.main)
        quote = {"chat_id": CHAT, "message_id": "om_quote", "root_id": OWNER, "parent_id": BUTLER_CARD}
        self.assertEqual(context_for_topic(self.ctx, quote, lambda w: w).topic_id, data["topic_id"])

    def test_a_topic_turn_routes_nothing(self):
        data, job = self.opened()
        turn = make_job(job_id=job.job_id, chat_id=CHAT, message_id="om_next", topic_id=data["topic_id"])
        gateway = SimpleNamespace(apps=self.app.topics.apps, runtime=self.app.runtime)
        butler_relay.after_runner(gateway, turn, self.ctx)
        self.assertEqual(routed_topic(self.ctx.state_dir, CHAT, BUTLER_CARD), "")

    def test_with_the_butler_off_a_turn_is_not_relayed(self):
        data, job = self.opened()
        switch_on(self, "0")
        turn = make_job(job_id=job.job_id, chat_id=CHAT, message_id="om_next", topic_id=data["topic_id"],
                        timings={"backend_requested": 1.0, "execution_finished": 200.0})
        send = mock.Mock()
        self.assertIsNone(butler_relay.relay(self.ctx.state_dir, turn, relay_card.DONE, send=send, text="答案", at=200.0,
                                           took=199.0, artifacts=0))
        send.assert_not_called()
        self.assertTrue(reply_in_thread(CHAT, OWNER))  # Replies go in threads again, the butler's too.

    def test_a_quick_relay_is_held_no_more(self):
        # The desk_topics layout's hold (a quick turn the card handed on to alone, written on it) went with it.
        data, job = self.opened()
        token = butler_opened.request_token(SimpleNamespace(id="open"))
        quick = make_job(job_id=job.job_id, chat_id=CHAT, message_id="main-" + token, topic_id=data["topic_id"],
                         timings={"backend_requested": 100.0, "execution_finished": 110.0})
        upsert_job_record(self.ctx.state_dir, "main-job", status="running")
        send = mock.Mock(side_effect=lambda chat, text, key, reply_to, card, on_sent: on_sent("om_quick") or True)
        self.assertEqual("sent", butler_relay.relay(self.ctx.state_dir, quick, relay_card.DONE, send=send, text="快",
                                                  at=110.0, took=10.0, artifacts=0))
        self.assertEqual(send.call_args.args[3], "")

    def test_a_card_handed_on_to_two_topics_stays_the_butlers(self):
        self.opened("one")
        self.opened("two", title="改看板")
        upsert_job_record(self.ctx.state_dir, "main-job", status="done")
        gateway = SimpleNamespace(apps=self.app.topics.apps, runtime=self.app.runtime)
        butler_relay.after_runner(gateway, SimpleNamespace(message_id="main-job", job_id=1, chat_id=CHAT, topic_id=self.main),
                                self.ctx)
        self.assertEqual(routed_topic(self.ctx.state_dir, CHAT, BUTLER_CARD), "")


class QuoteTest(AreaCase):
    def test_quoting_a_card_routed_to_an_appended_area_goes_there_and_its_card_goes_in_its_thread(self):
        data, _ = self.opened()
        # A later question the butler appended to this area (topic_send): its card is routed, the question is
        # the butler's.
        remember_topic_message(self.ctx.state_dir, self.main, CHAT, "om_q2")
        remember_topic_message(self.ctx.state_dir, self.main, CHAT, "om_card2")
        route_message(self.ctx.state_dir, CHAT, "om_card2", data["topic_id"], holder=self.main)
        event = {"chat_id": CHAT, "chat_type": "p2p", "message_id": "om_follow", "root_id": "om_q2",
                 "parent_id": "om_card2"}
        thread = Butler(self.app.topics)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertIsNone(thread.app_for(self.ctx, event, True))  # Not the butler's.
        ctx = context_for_topic(self.ctx, event, lambda w: w)
        self.assertEqual((ctx.topic_id, ctx.reply_to_message_id), (data["topic_id"], OWNER))  # In its thread.
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, "om_q2"), self.main)
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, "om_card2"), self.main)
        # A message in its thread is the area's, as ever.
        inside = {"chat_id": CHAT, "chat_type": "p2p", "message_id": "om_in", "root_id": OWNER, "parent_id": OWNER,
                  "thread_id": "omt_1"}
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertIsNone(thread.app_for(self.ctx, inside, True))
        self.assertEqual(context_for_topic(self.ctx, inside, lambda w: w).topic_id, data["topic_id"])


    def test_quoting_the_main_card_in_a_thread_goes_to_the_topic_it_handed_on_to(self):
        # S8 (T444, 2026-11-08): the butler's card is in the owner's message's thread, so a quote of it carries
        # a thread_id; it went to the butler, while the rest of that thread went to the topic.
        data, _ = self.opened()
        thread = Butler(self.app.topics)
        remember_topic_message(self.ctx.state_dir, self.main, CHAT, BUTLER_CARD)
        route_message(self.ctx.state_dir, CHAT, BUTLER_CARD, data["topic_id"], holder=self.main)
        # In the area's own thread (its root is the owner's question).
        event = {"chat_id": CHAT, "chat_type": "p2p", "message_id": "om_q_in", "root_id": OWNER,
                 "parent_id": BUTLER_CARD, "thread_id": "omt_1"}
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertIsNone(thread.app_for(self.ctx, event, True))
        ctx = context_for_topic(self.ctx, event, lambda w: w)
        self.assertEqual((ctx.topic_id, ctx.reply_to_message_id), (data["topic_id"], OWNER))
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, BUTLER_CARD), self.main)  # Still the butler's.
        # In the thread of a later question the butler handed on to this area (topic_send): the topic's, its
        # reply in the topic's own thread; the question and its thread stay the butler's.
        remember_topic_message(self.ctx.state_dir, self.main, CHAT, "om_q2")
        remember_topic_message(self.ctx.state_dir, self.main, CHAT, "om_card2")
        route_message(self.ctx.state_dir, CHAT, "om_card2", data["topic_id"], holder=self.main)
        handed = {"chat_id": CHAT, "chat_type": "p2p", "message_id": "om_q2_in", "root_id": "om_q2",
                  "parent_id": "om_card2", "thread_id": "omt_2"}
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertIsNone(thread.app_for(self.ctx, handed, True))
        ctx = context_for_topic(self.ctx, handed, lambda w: w)
        self.assertEqual((ctx.topic_id, ctx.reply_to_message_id), (data["topic_id"], OWNER))
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, "om_q2_in"), data["topic_id"])
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, "om_q2"), self.main)
        self.assertEqual(message_topic(self.ctx.state_dir, CHAT, "omt_2"), "")
        # The butler off (COVEY_BUTLER=0): a thread stays its root's, as before.
        with mock.patch.object(butler, "enabled", return_value=False):
            off = context_for_topic(self.ctx, {**handed, "message_id": "om_q2_off"}, lambda w: w)
        self.assertEqual(off.topic_id, self.main)
        # Not quoting anything there is the butler's, as before (left to the owner, VERIFY-edges S8 point 2).
        plain = {"chat_id": CHAT, "chat_type": "p2p", "message_id": "om_q2_plain", "root_id": "om_q2",
                 "parent_id": "om_q2", "thread_id": "omt_2"}
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertIsNotNone(thread.app_for(self.ctx, plain, True))


class EveryTurnTest(AreaCase):
    def test_a_turn_no_request_started_relays_through_the_latest_request_that_touched_its_area(self):
        data, job = self.opened()
        # The owner answered its question (or wrote in its thread): that turn is no request's.
        answered = make_job(job_id=job.job_id + 1, chat_id=CHAT, message_id="answer-tok", topic_id=data["topic_id"],
                            timings={"backend_requested": 1.0, "execution_finished": 5.0})
        target = relay_targets.relay_target(self.ctx.state_dir, answered)
        self.assertEqual((target["kind"], target["reply_to"], target["main_key"]), ("follow", BUTLER_CARD, "main-job"))
        # A topic no request touched is not relayed.
        self.assertIsNone(relay_targets.area_target(self.ctx.state_dir, "f" * 64, CHAT))


class MirrorCase(AreaCase):
    def setUp(self):
        super().setUp()
        self.data, self.job = self.opened()
        self.topic = self.data["topic_id"]
        harness = load_topic(self.ctx.state_dir, self.topic)["harness_id"]
        self.app_ = self.app.topics.apps[harness]
        self.tctx = context_for_topic(self.app_.harness.context, {"chat_id": CHAT, "message_id": OWNER,
                                                                  "root_id": OWNER}, lambda w: w)
        self.path = self.ctx.state_dir / "questions" / "qtok.json"
        self.record = {"token": "qtok", "topic_id": self.topic, "chat_id": CHAT, "job_id": self.job.job_id,
                       "status": "pending", "blocking": True, "created_at": 1.0,
                       "questions": [{"id": "q1", "question": "用哪个做法？", "options": [{"label": "A"}, {"label": "B"}]}]}
        write_json(self.path, self.record)


class MirrorTest(MirrorCase):
    def test_the_question_goes_up_once_with_the_output_and_folds_with_the_one_in_the_topic(self):
        display = self.app_.questions.display
        sends = self.app.messenger.create_and_send_card
        sends.reset_mock()
        with mock.patch.object(display.runtime, "log") as log:
            mid = display.mirror(self.tctx, self.record, "**结论**：A 比 B 快。")
        self.assertTrue(mid)
        self.assertEqual([c.args[0] for c in log.call_args_list if c.args[0].startswith("main relay")],
                         [f"main relay state=sent outcome=question job=#{self.job.job_id} kind=follow token=qtok"
                          f" message={mid[-8:]}"])
        self.assertEqual(sends.call_args.kwargs["reply_to_message_id"], "")  # Its own message at the top level.
        card = json.dumps(sends.call_args.args[2], ensure_ascii=False)
        self.assertIn("A 比 B 快", card)
        self.assertIn("用哪个做法", card)
        # One single-choice question: its options are buttons, as on a front-desk card, and on the one in the topic
        # (T604); only where to reply differs.
        self.assertIn('"pick": 0', card)
        self.assertIn("引用这张卡直接回复", card)
        topic_card = json.dumps(standalone_card(self.tctx, self.record), ensure_ascii=False)
        self.assertIn('"pick": 0', topic_card)
        self.assertIn("直接在话题里回复", topic_card)
        saved = read_object(self.path)
        self.assertEqual((saved["mirror_message_id"], saved["mirror_state"]), (mid, "sent"))
        self.assertEqual(routed_topic(self.ctx.state_dir, CHAT, mid), self.topic)  # Quoting it answers there.
        self.assertEqual(display.mirror(self.tctx, saved, "again"), "")  # Once.
        self.assertEqual(sends.call_count, 1)
        # Answered: its repaint repaints the copy too.
        self.app.messenger.put_card.reset_mock()
        display.paint_mirror(self.tctx, {**saved, "status": "answered"})
        self.assertEqual(self.app.messenger.put_card.call_count, 1, [line for line in self.logs if "repaint" in line])
        self.assertIn("A 比 B 快", json.dumps(self.app.messenger.put_card.call_args.args[2], ensure_ascii=False))

    def test_the_copy_s_you_asked_is_the_owner_s_question_linking_the_second_topic_to_its_own_root(self):
        # B1 review of S6: the copy took the topic's latest request as a turn the owner started there: the turn's
        # own words, and a link to its main- id, which has none.
        upsert_job_record(self.ctx.state_dir, "main-job", user_text="A 和 B 两件事")
        answer = self.start("two", title="另一件")  # The second topic of the message: not the first one's call again (W2-B).
        second, job = answer["data"], type(self).job(self, "two")  # setUp's self.job is the first topic's.
        self.assertTrue(second["root_message_id"].startswith("om_root"))
        token = butler_opened.request_token(SimpleNamespace(id="two"))
        turn = make_job(job_id=job.job_id, chat_id=CHAT, message_id="main-" + token, topic_id=second["topic_id"],
                        user_text="去做 B")
        record = {**self.record, "token": "q2", "topic_id": second["topic_id"], "job_id": job.job_id}
        write_json(self.ctx.state_dir / "questions" / "q2.json", record)
        links = []
        with mock.patch("covey.app.topic_links.topic_thread_link",
                        side_effect=lambda state, topic, **kwargs: links.append(topic) or ("https://link", "thread")):
            self.assertTrue(self.app_.questions.display.mirror(self.tctx, record, "输出", job=turn))
        ask = json.dumps(read_object(self.ctx.state_dir / "questions" / "q2.json")["mirror_ask"], ensure_ascii=False)
        self.assertIn("A 和 B 两件事", ask)
        self.assertNotIn("去做 B", ask)
        self.assertEqual(links, [second["topic_id"]])  # Its own topic's thread.
        self.assertIn("https://link", ask)

    def test_a_long_output_goes_on_its_own_first_and_a_topic_without_a_request_gets_none(self):
        display = self.app_.questions.display
        with mock.patch.object(self.app.messenger, "send_message", return_value=True) as send:
            mid = display.mirror(self.tctx, self.record, "长" * 5000)
        self.assertTrue(mid)
        self.assertEqual(send.call_args.kwargs["reply_to_message_id"], "")
        self.assertEqual(read_object(self.path)["mirror_output"], "")
        other = {**self.record, "token": "q2", "topic_id": "f" * 64}
        self.assertEqual(display.mirror(self.tctx, other, "x"), "")

    def test_a_long_output_goes_on_cards_with_the_copy_s_row_each_the_topic_s(self):
        # T663 (the owner, 2026-11-22): it went as one bare card, no T badge, title, 等你 or way into the topic, past
        # 30 KB when longer still.
        from covey.cards.pages import fits
        from covey.cards.question_cards import OUTPUT_NEXT
        display = self.app_.questions.display
        output = "\n\n".join(f"第{n}段。" + "很长的输出，" * 200 for n in range(1, 16))
        sent = []

        def send(profile, chat, text, key, **kwargs):
            sent.append((key, text, kwargs["card"]))
            kwargs["on_sent"](f"om_out{len(sent)}")
            return True
        with mock.patch.object(self.app.messenger, "send_message", side_effect=send):
            mid = display.mirror(self.tctx, self.record, output)
        self.assertTrue(mid)
        self.assertGreater(len(sent), 1)
        key = self.app_.voice.key("question-top-output", "qtok")
        self.assertEqual([each[0] for each in sent], [key] + [f"{key}-p{n}" for n in range(2, len(sent) + 1)])
        for n, (_, text, card) in enumerate(sent, 1):
            self.assertTrue(fits(card))
            row = re.sub(r"<[^>]*>|\*\*", "", json.dumps(card["body"]["elements"][0], ensure_ascii=False))
            self.assertIn("等你", row)
            self.assertIn(f"{n}/{len(sent)}", row)
            self.assertIn("topic-", json.dumps(card["config"], ensure_ascii=False))  # Its T number's badge.
            self.assertEqual(self.topic, routed_topic(self.ctx.state_dir, CHAT, f"om_out{n}"))  # Quoting it answers there.
        self.assertIn("这一轮输出", sent[0][2]["body"]["elements"][1]["content"])
        self.assertIn(OUTPUT_NEXT, json.dumps(sent[-1][2]["body"]["elements"][-1], ensure_ascii=False))
        self.assertEqual("".join(each[1] for each in sent).count("很长的输出，"), 15 * 200)
        self.assertEqual(read_object(self.path)["mirror_output"], "")  # The copy has none of it.

    def test_a_copy_too_large_with_its_output_sends_the_output_first(self):
        # Under MIRROR_OUTPUT_BYTES, yet the copy with it past a card's room (many long questions): apart, so the copy
        # itself is never refused.
        from covey.app.questions.question_display import MIRROR_OUTPUT_BYTES
        display = self.app_.questions.display
        questions = [{"id": f"q{n}", "question": f"第{n}题：" + "要你定的事说得很长，" * 120,
                      "options": [{"label": "A"}, {"label": "B"}]} for n in range(1, 7)]
        record = {**self.record, "questions": questions}
        write_json(self.path, record)
        output = "输出。" * 1300
        self.assertLess(len(output.encode("utf-8")), MIRROR_OUTPUT_BYTES)
        with mock.patch.object(self.app.messenger, "send_message", return_value=True) as send:
            self.assertTrue(display.mirror(self.tctx, record, output))
        self.assertEqual(send.call_count, 1)
        self.assertIn("这一轮输出", json.dumps(send.call_args.kwargs["card"], ensure_ascii=False))
        self.assertEqual(read_object(self.path)["mirror_output"], "")

    def test_a_question_of_a_topic_opened_on_the_web_page_goes_up(self):
        """T762 (2026-11-25): T753, opened on the web page, copied none of its three questions to the top level: no
        request of the butler opened it, so it had no 话题区 target, though its topic card is at the top level."""
        from covey.core.topics import topic_file

        display = self.app_.questions.display
        web = "e" * 64
        write_json(topic_file(self.ctx.state_dir, web), {
            "topic_id": web, "chat_id": CHAT, "root_id": "om_web_root", "topic_number": 753, "harness_id": "claude",
            "origin": {"kind": "web", "request": "web-op1", "title": "看看视觉"}})
        record = {**self.record, "token": "q-web", "topic_id": web}
        write_json(self.ctx.state_dir / "questions" / "q-web.json", record)
        sends = self.app.messenger.create_and_send_card
        sends.reset_mock()
        turn = make_job(job_id=self.job.job_id, chat_id=CHAT, message_id="web-op1", topic_id=web, user_text="看看视觉")
        mid = display.mirror(self.tctx, record, "两版样稿", job=turn)
        self.assertTrue(mid)
        self.assertEqual(sends.call_args.kwargs["reply_to_message_id"], "")  # At the top level.
        self.assertIn("用哪个做法", json.dumps(sends.call_args.args[2], ensure_ascii=False))
        self.assertEqual(read_object(self.ctx.state_dir / "questions" / "q-web.json")["mirror_message_id"], mid)
        self.assertEqual(routed_topic(self.ctx.state_dir, CHAT, mid), web)  # Quoting it answers there.

    def test_a_project_topic_s_question_goes_up_though_no_request_of_the_butler_opened_it(self):
        """The owner, 2026-11-19: a question the lead handed on to him (T538's, 09:59) went to the topic's thread alone,
        and so had every question of a project's topic: they are opened by the lead, never by a request of the butler, so
        there was no 话题区 target and no copy at the top level (core/placement.py says TOP for them)."""
        from covey.core import projects
        from covey.core.topics import topic_file

        display = self.app_.questions.display
        member = "e" * 64
        write_json(topic_file(self.ctx.state_dir, member), {
            "topic_id": member, "chat_id": CHAT, "topic_number": 538, "harness_id": "claude",
            "project": {"id": "1a5e5c7675eb", "role": projects.MEMBER}})
        record = {**self.record, "token": "q-member", "topic_id": member}
        write_json(self.ctx.state_dir / "questions" / "q-member.json", record)
        self.assertEqual(display.mirror(self.tctx, record, "x"), "")  # Without COVEY_PROJECTS: a plain topic, none.
        sends = self.app.messenger.create_and_send_card
        sends.reset_mock()
        turn = make_job(job_id=self.job.job_id, chat_id=CHAT, message_id="lead-1a5e5c7675eb-3", topic_id=member,
                        user_text="[Bridge 说明] 负责人派的活")
        with mock.patch.dict("os.environ", {projects.ENV: "1"}):
            mid = display.mirror(self.tctx, record, "三张样卡", job=turn)
        self.assertTrue(mid)
        self.assertEqual(sends.call_args.kwargs["reply_to_message_id"], "")  # At the top level.
        card = json.dumps(sends.call_args.args[2], ensure_ascii=False)
        self.assertIn("用哪个做法", card)
        self.assertNotIn("负责人派的活", card)  # No "你问" block: the lead asked for this turn, not the owner.
        # Who asks all the same (样卡 B, docs/ui.md 5.3): the topic, for work its lead handed it.
        built = sends.call_args.args[2]
        badge, line = (column["elements"][0] for column in built["body"]["elements"][0]["columns"])
        self.assertEqual("<font color='white'>**T538**</font>", badge["elements"][0]["content"])  # Its T number's badge.
        self.assertEqual("<text_tag color='orange'>等你</text_tag> <font color='grey'>专项里的任务，要你定</font>",
                         line["content"])
        self.assertIn(badge["background_style"], built["config"]["style"]["color"])  # Its colour is the card's own.
        self.assertEqual(read_object(self.ctx.state_dir / "questions" / "q-member.json")["mirror_message_id"], mid)

    def test_a_running_turn_s_output_is_its_notes_and_the_answer_so_far(self):
        from covey.app.questions.native_questions import turn_output
        from covey.core.trace import task_trace
        trace = task_trace()
        trace.note("n1", "A：改看板。\nB：改卡片。")  # Text before a tool: a 进展说明.
        trace.steps["t1"] = {"title": "Bash", "detail": "ls", "status": "done"}
        trace.note("agent-x", "子任务", "子任务")
        job = SimpleNamespace(tool_trace=trace, progress=SimpleNamespace(last_content=" "))
        self.assertEqual(turn_output(job), "A：改看板。\nB：改卡片。")
        job.progress.last_content = "所以先问你。"
        self.assertEqual(turn_output(job), "A：改看板。\nB：改卡片。\n\n所以先问你。")
        self.assertEqual(turn_output(SimpleNamespace(tool_trace=None, progress=None)), "")

    def test_a_waiting_turn_sends_its_questions_up_instead_of_a_line(self):
        delivery = SimpleNamespace(job=self.job, ctx=self.tctx, questions=self.app_.questions, retry=None,
                                   runtime=self.app.runtime,
                                   turn=SimpleNamespace(status="waiting_user", verified_delivery=SimpleNamespace(text="输出"),
                                                        status_message=""))
        send = mock.Mock()
        with mock.patch.object(self.app.messenger, "send_message", send):
            state = butler_relay.after_turn(delivery, True, "waiting_user", messenger=self.app.messenger,
                                          profile="p", voice=self.app_.voice)
        self.assertEqual(state, "mirrored")
        send.assert_not_called()
        saved = read_object(self.path)
        self.assertTrue(saved.get("mirror_message_id"))
        self.assertEqual(saved["mirror_output"], "输出")

    def test_a_waiting_turn_s_copy_brings_its_longer_progress_notes(self):
        from covey.core.trace import STAGE_HEADING, task_trace
        trace = task_trace()
        trace.note("n1", "第 4 批三组都跑完、评完了。" + "细节" * 200)
        self.job.tool_trace = trace
        delivery = SimpleNamespace(job=self.job, ctx=self.tctx, questions=self.app_.questions, retry=None,
                                   runtime=self.app.runtime,
                                   turn=SimpleNamespace(status="waiting_user", verified_delivery=SimpleNamespace(text="输出"),
                                                        status_message=""))
        with mock.patch.object(self.app.messenger, "send_message", mock.Mock()):
            self.assertEqual(butler_relay.after_turn(delivery, True, "waiting_user", messenger=self.app.messenger,
                                                     profile="p", voice=self.app_.voice), "mirrored")
        output = read_object(self.path)["mirror_output"]
        self.assertTrue(output.startswith("输出\n\n---\n\n" + STAGE_HEADING))
        self.assertIn("第 4 批三组都跑完", output)



    def refuse_copies(self):
        """CardKit refuses every card the Messenger creates, as it refused T884's copy (300305)."""
        from covey.feishu import transport

        def refused(*args, **kwargs):
            transport.set_failure(transport.Failure("api_rejected", code="300305", detail="ErrMsg: element exceeds the limit;"))
            return "", ""
        return mock.patch.object(self.app.messenger, "create_and_send_card", side_effect=refused)

    def test_a_copy_that_would_leave_out_a_sample_sends_its_output_first(self):
        """T889: the copy's row, output and samples are counted together; the output goes apart before a sample does."""
        from test_ui_samples import t884
        from covey.cards.question_cards import SAMPLE_LEFT_OUT
        from covey.core.trace import STAGE_HEADING
        from covey.app.questions.question_display import top_fit
        display = self.app_.questions.display
        output = "输出\n\n---\n\n" + STAGE_HEADING + "\n\n" + "\n\n".join(f"第 {n} 段汇报。" for n in range(6))

        def asked(nodes):
            return {**t884(nodes), "token": "qtok", "topic_id": self.topic, "chat_id": CHAT, "job_id": self.job.job_id}
        # The largest samples whose copy holds them all without the output, and not with it.
        nodes = max(n for n in range(4, 40) if top_fit(self.tctx, asked(n)).whole
                    and not top_fit(self.tctx, {**asked(n), "mirror_output": output}).whole)
        record = asked(nodes)
        write_json(self.path, record)
        with mock.patch.object(self.app.messenger, "send_message", return_value=True) as send:
            self.assertTrue(display.mirror(self.tctx, record, output))
        self.assertEqual(send.call_count, 1)  # The output, on a card of its own.
        copy = self.app.messenger.create_and_send_card.call_args.args[2]
        self.assertNotIn(SAMPLE_LEFT_OUT, json.dumps(copy, ensure_ascii=False))
        self.assertEqual(read_object(self.path)["mirror_output"], "")

    def test_a_refused_copy_says_why_and_where_to_answer(self):
        display = self.app_.questions.display
        from covey.core.topics import topic_label
        label = topic_label(self.ctx.state_dir, self.topic)
        with self.refuse_copies(), mock.patch.object(self.app.messenger, "reply") as reply:
            self.assertEqual(display.mirror(self.tctx, self.record, "输出"), "")
        text = reply.call_args.args[2]
        self.assertTrue(label and text.startswith(f"{label}「"), text)
        self.assertIn("的问题卡副本没建成：卡片超过飞书一张卡 200 个组件的上限（300305）。", text)
        self.assertIn("里的问题卡作答，或到网页工作台答题。", text)
        self.assertEqual(read_object(self.path)["mirror_state"], "uncertain")  # Never sent again (rule 1).

    def test_a_waiting_turn_whose_copy_is_refused_relays_where_to_answer_once(self):
        """The 等你 relay that follows a refused copy says where to answer: the copy's own line would say it twice."""
        delivery = SimpleNamespace(job=self.job, ctx=self.tctx, questions=self.app_.questions, retry=None,
                                   runtime=self.app.runtime,
                                   turn=SimpleNamespace(status="waiting_user", verified_delivery=SimpleNamespace(text="输出"),
                                                        status_message=""))
        send = mock.Mock(side_effect=lambda *args, on_sent=None, **kwargs: (on_sent("om_relay") if on_sent else None, True)[1])
        with self.refuse_copies(), mock.patch.object(self.app.messenger, "reply") as reply, \
                mock.patch.object(self.app.messenger, "send_message", send):
            state = butler_relay.after_turn(delivery, True, "waiting_user", messenger=self.app.messenger,
                                            profile="p", voice=self.app_.voice)
        self.assertNotEqual(state, "mirrored")
        reply.assert_not_called()
        self.assertEqual(send.call_count, 1)
        self.assertIn("问题卡里答", send.call_args.args[2])

class MemberCopyTest(MirrorCase):
    """A project topic's question copy at the top level (T658, the owner comparing a project topic's copy with an ordinary
    topic's): its row opens the topic's thread at the question whoever started the turn; a turn the owner started in the
    topic himself (his message there, his answer to its question, an automatic retry of either) quotes him as an ordinary
    topic's copy does, 你问 / 你答 with the line that opens; one the lead handed it quotes nothing and, settled, still says
    办负责人派的事 rather than 关于你的问题."""

    URL = "https://applink.feishu.cn/client/chat/open?openChatId=oc_x&openThreadId=omt_538"

    def setUp(self):
        super().setUp()
        from covey.core import projects
        from covey.core.topics import topic_file

        self.member = "e" * 64
        write_json(topic_file(self.ctx.state_dir, self.member), {
            "topic_id": self.member, "chat_id": CHAT, "topic_number": 538, "harness_id": "claude",
            "project": {"id": "1a5e5c7675eb", "role": projects.MEMBER}})
        self.question = {**self.record, "token": "q-member", "topic_id": self.member, "question_message_id": "om_qcard"}
        write_json(self.ctx.state_dir / "questions" / "q-member.json", self.question)
        on = mock.patch.dict("os.environ", {projects.ENV: "1"})
        on.start()
        self.addCleanup(on.stop)
        self.links = []
        link = mock.patch("covey.app.topic_links.topic_thread_link", side_effect=lambda state, topic, **kwargs: (
            self.links.append((topic, list(kwargs.get("at") or ()))) or (self.URL, "thread_at")))
        link.start()
        self.addCleanup(link.stop)

    def turn(self, message_id, text, **fields):
        return make_job(job_id=self.job.job_id, chat_id=CHAT, message_id=message_id, topic_id=self.member, user_text=text,
                        card_message_id="om_task", timings={"received": 1_800_000_000.0}, **fields)

    def copy(self, turn):
        sends = self.app.messenger.create_and_send_card
        sends.reset_mock()
        self.assertTrue(self.app_.questions.display.mirror(self.tctx, self.question, "三张样卡", job=turn))
        return sends.call_args.args[2], read_object(self.ctx.state_dir / "questions" / "q-member.json")

    def settled(self, saved):
        from covey.cards.question_cards import mirror_card
        answered = {**saved, "status": "answered", "answers": {"q1": {"answers": ["A"]}}}
        return mirror_card(answered, "T538", "", ask=saved.get("mirror_ask"))

    @staticmethod
    def row(built):
        return built["body"]["elements"][0]

    def test_a_turn_the_lead_handed_on_names_no_words_and_its_row_opens_the_topic(self):
        built, saved = self.copy(self.turn("main-lead-tok", "[Bridge 说明] 负责人派的活"))
        row = self.row(built)
        self.assertEqual(row["behaviors"], [{"type": "open_url", "default_url": self.URL}])  # The row is a link now.
        self.assertIn((self.member, ["om_qcard", "om_task"]), self.links)  # At the question, else its turn's card.
        text = json.dumps(built, ensure_ascii=False)
        self.assertIn("专项里的任务，要你定", text)
        self.assertNotIn("负责人派的活", text)  # The lead's words are never quoted as the owner's.
        self.assertNotIn("answer_words", text)  # No line of the owner's words: he said nothing here.
        head = json.dumps(self.row(self.settled(saved)), ensure_ascii=False)
        self.assertIn("专项里的任务", head)
        self.assertNotIn("要你定", head)
        self.assertNotIn("关于你", head)
        self.assertIn(self.URL, head)

    def test_a_copy_sent_before_keeps_saying_what_the_topic_does_once_settled(self):
        from covey.cards.answer_card import ask_block
        saved = {**self.question, "mirror_ask": ask_block("", who="T538 改看板", doing="member")}  # No link then.
        head = json.dumps(self.row(self.settled(saved)), ensure_ascii=False)
        self.assertIn("专项里的任务", head)
        self.assertNotIn("关于你的问题", head)

    def test_a_turn_the_owner_started_in_the_topic_quotes_him_like_an_ordinary_topic(self):
        built, saved = self.copy(self.turn("om_owner_m", "把 B 方案再细化一下"))
        self.assertEqual(saved["mirror_ask"]["_ask"]["verb"], "你问")
        self.assertEqual(saved["mirror_ask"]["_ask"]["url"], self.URL)
        text = json.dumps(built, ensure_ascii=False)
        self.assertIn("answer_words", text)  # The line of his words that opens.
        self.assertIn("把 B 方案再细化一下", text)
        self.assertIn("问的事，要你定", json.dumps(self.row(built), ensure_ascii=False))
        self.assertNotIn("专项里的任务", text)
        self.assertIn("关于你", json.dumps(self.row(self.settled(saved)), ensure_ascii=False))

    def test_his_answer_to_its_question_is_his_and_the_lead_s_is_not(self):
        previous = {**self.question, "token": "qprev", "status": "answered", "answers": {"q1": {"answers": ["A"]}}}
        write_json(self.ctx.state_dir / "questions" / "qprev.json", previous)
        built, saved = self.copy(self.turn("answer-qprev", "用户补充回答：\n用哪个做法？\nA"))
        self.assertEqual(saved["mirror_ask"]["_ask"]["verb"], "你答")
        self.assertIn("answer_words", json.dumps(built, ensure_ascii=False))
        # The same question answered by the lead for him (app/project/triage.py): the lead's turn, nothing of his quoted.
        from covey.core import triage
        write_json(self.ctx.state_dir / "questions" / "qprev.json",
                   {**previous, "triage": {"state": triage.ANSWERED, "by": "lead"}})
        write_json(self.ctx.state_dir / "questions" / "q-member.json", self.question)
        built, saved = self.copy(self.turn("answer-qprev", "用户补充回答：\n用哪个做法？\nA"))
        self.assertEqual(saved["mirror_ask"]["_ask"]["doing"], "member")
        self.assertNotIn("answer_words", json.dumps(built, ensure_ascii=False))

    def test_an_automatic_retry_is_followed_back_to_the_message_that_started_it(self):
        from covey.app.questions.question_display import owner_started

        state = self.ctx.state_dir
        upsert_job_record(state, job_key("om_owner_m", 41), message_id="om_owner_m", job_id=41, topic_id=self.member,
                          auto_retry_state="queued")
        upsert_job_record(state, job_key("retry-7", 42), message_id="retry-7", job_id=42, topic_id=self.member,
                          retry_of=job_key("om_owner_m", 41))
        retry = make_job(job_id=42, chat_id=CHAT, message_id="retry-7", topic_id=self.member)
        self.assertTrue(owner_started(state, retry))
        upsert_job_record(state, job_key("main-lead", 43), message_id="main-lead", job_id=43, topic_id=self.member,
                          auto_retry_state="queued")
        upsert_job_record(state, job_key("retry-8", 44), message_id="retry-8", job_id=44, topic_id=self.member,
                          retry_of=job_key("main-lead", 43))
        self.assertFalse(owner_started(state, make_job(job_id=44, chat_id=CHAT, message_id="retry-8", topic_id=self.member)))
        for message in ("main-lead", "lead-1a5e5c7675eb-3", "answer-", "answer-../x", "answer-gone"):
            self.assertFalse(owner_started(state, make_job(job_id=45, chat_id=CHAT, message_id=message)), message)


class MirrorFilesTest(MirrorCase):
    """The copy shows the asking turn's 产物 as its answer card in the topic does (the owner, 2026-11-09 14:57: 选哪张图
    at the top level had no pictures), brought up to date by the upload's end and a 重新上传 through CardKit."""

    def setUp(self):
        super().setUp()
        import tempfile
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        work = Path(temp.name)
        (work / "a.png").write_bytes(b"png")
        point = work / "checkpoint.json"
        point.write_text(json.dumps({"artifacts": [str(work / "a.png")]}))
        self.key = job_key(self.job.message_id, self.job.job_id)
        self.jrecord = upsert_job_record(self.ctx.state_dir, self.key, job_id=self.job.job_id, topic_id=self.topic,
                                         chat_id=CHAT, message_id=self.job.message_id, checkpoint_path=str(point),
                                         workdir=str(work))
        self.record = {**self.record, "job_key": self.key}
        write_json(self.path, self.record)
        self.file_key = artifact_key(str(work / "a.png"))

    def ledger(self, status):
        files = {self.file_key: {"name": "a.png", "size": 3, "url": "https://drive.invalid/a.png"}} if status == "done" else {}
        write_json(self.ctx.state_dir / "artifact-drive" / (self.app_.voice.safe_key(self.key) + ".json"),
                   {"status": status, "files": files, "folder_url": "https://drive.invalid/folder"})

    def answer_card(self):
        panel = answer_files(self.ctx.state_dir, self.jrecord, self.topic, self.app_.voice)
        answer_cards.register(self.ctx.state_dir, self.key, "answer", "om_answer", answer_card("好了", "s", tail(panel, ["a"], [])),
                              "uploading")

    def test_the_copy_shows_the_turn_s_files_under_its_output(self):
        self.ledger("done")
        self.answer_card()
        sends = self.app.messenger.create_and_send_card
        mid = self.app_.questions.display.mirror(self.tctx, self.record, "选哪张图？")
        built = sends.call_args.args[2]
        elements = built["body"]["elements"]
        ids = [e.get("element_id") for e in elements]
        # The turn's output first, then the question, then its files (the owner, 2026-11-22: 先展示这一轮输出).
        form = [i for i, e in enumerate(ids) if e and e.startswith("q_")][0]
        self.assertLess(ids.index("mirror_output"), form)
        self.assertLess(form, ids.index(ARTIFACTS_ID))
        self.assertIn("https://drive.invalid/a.png", json.dumps(built, ensure_ascii=False))
        self.assertTrue(answer_cards.clicked(self.ctx.state_dir, self.key, mid))  # Its 重新上传 is the answer cards'.
        self.assertFalse(answer_cards.holds_files(self.ctx.state_dir, "other"))

    def test_a_long_output_s_copy_keeps_the_files(self):
        self.ledger("done")
        self.answer_card()
        with mock.patch.object(self.app.messenger, "send_message", return_value=True):
            self.app_.questions.display.mirror(self.tctx, self.record, "长" * 5000)
        built = self.app.messenger.create_and_send_card.call_args.args[2]
        ids = [e.get("element_id") for e in built["body"]["elements"]]
        self.assertEqual(ids[-1], ARTIFACTS_ID)  # After the form; the output went as a message of its own.
        self.assertNotIn("mirror_output", ids)

    def test_none_without_an_answer_card_showing_them_nor_at_the_top_level_itself(self):
        self.ledger("done")
        self.app_.questions.display.mirror(self.tctx, self.record, "选哪张图？")  # A question mid-turn: no answer yet.
        self.assertNotIn(ARTIFACTS_ID, json.dumps(self.app.messenger.create_and_send_card.call_args.args[2]))
        self.answer_card()
        quiet = {**self.record, "at_top": True, "mirror_state": "at_top", "question_message_id": "om_q"}
        self.assertEqual(self.app_.questions.display.copy_files(self.tctx, quiet), (None, None))
        self.assertNotIn(ARTIFACTS_ID, json.dumps(standalone_card(self.tctx, quiet)))
        old = {key: value for key, value in self.record.items() if key != "job_key"}  # A record from before.
        self.assertEqual(self.app_.questions.display.copy_files(self.tctx, old), (None, None))

    def test_the_upload_s_end_repaints_the_copy_whole_and_an_answered_form_stays_folded(self):
        self.ledger("uploading")
        self.answer_card()
        display = self.app_.questions.display
        mid = display.mirror(self.tctx, self.record, "选哪张图？")
        self.assertIn("上传中", json.dumps(self.app.messenger.create_and_send_card.call_args.args[2], ensure_ascii=False))
        answered = {**read_object(self.path), "status": "answered", "continuation_job_id": 99}
        write_json(self.path, answered)
        put = self.app.messenger.put_card
        put.reset_mock()
        self.app.messenger.patch_card = mock.Mock(return_value=True)
        self.ledger("done")
        self.app_.artifacts.refresh_answer_cards(self.tctx, self.jrecord)
        self.assertEqual(put.call_count, 1)
        painted = put.call_args.args[2]
        text = json.dumps(painted, ensure_ascii=False)
        self.assertIn("https://drive.invalid/a.png", text)
        self.assertNotIn("上传中", text)
        self.assertNotIn('"pick"', text)  # Answered: folded as the card in the topic.
        panel = "q_" + answered["token"]
        again = lambda built: next(e for e in built["body"]["elements"] if e.get("element_id") == panel)  # noqa: E731
        # The copy's question is folded too, its first lines in view (cards/question_cards.py settled_element); the card
        # in the topic has the same look now (T647 A4), its fold closed as well.
        self.assertEqual(json.dumps(again(painted)), json.dumps(settled_element(answered)))
        peek = lambda element: element["columns"][0]["elements"][0]  # noqa: E731
        self.assertEqual(json.dumps(peek(again(painted))), json.dumps(settled_peek(answered)))
        self.assertFalse(peek(again(painted))["expanded"])
        self.assertFalse(peek(again(standalone_card(self.tctx, answered)))["expanded"])
        self.assertEqual([c.args[1] for c in self.app.messenger.patch_card.call_args_list], ["om_answer"])
        self.assertEqual(answer_cards.copies(self.ctx.state_dir, self.key, "done"), [])
        self.app_.artifacts.refresh_answer_cards(self.tctx, self.jrecord)
        self.assertEqual(put.call_count, 1)  # Already up to date.
        self.app_.artifacts.refresh_answer_cards(self.tctx, self.jrecord, force=True)
        self.assertEqual(put.call_count, 2)
        self.assertTrue(mid)

    def test_an_upload_ending_while_the_copy_goes_out_is_painted_once_it_is_out(self):
        self.ledger("uploading")
        self.answer_card()
        sent = self.app.messenger.create_and_send_card.side_effect

        def racing(*args, **kwargs):
            out = sent(*args, **kwargs)
            self.ledger("done")
            self.app_.artifacts.refresh_answer_cards(self.tctx, self.jrecord)  # Before the copy is listed.
            return out
        self.app.messenger.create_and_send_card.side_effect = racing
        self.app.messenger.patch_card = mock.Mock(return_value=True)
        put = self.app.messenger.put_card
        put.reset_mock()
        self.app_.questions.display.mirror(self.tctx, self.record, "选哪张图？")
        self.assertEqual(put.call_count, 1)
        self.assertNotIn("上传中", json.dumps(put.call_args.args[2], ensure_ascii=False))

    def test_retry_on_the_copy_uploads_again_and_never_touches_the_task_card(self):
        self.ledger("failed")
        self.answer_card()
        mid = self.app_.questions.display.mirror(self.tctx, self.record, "选哪张图？")
        self.assertIn("重新上传", json.dumps(self.app.messenger.create_and_send_card.call_args.args[2], ensure_ascii=False))
        artifacts = self.app_.artifacts
        event = {"chat_id": CHAT, "message_id": mid, "event_id": "ev1",
                 "action_value": {"kind": "bridge_artifact_upload", "topic_id": self.topic, "job_id": self.job.job_id}}
        with mock.patch.object(artifacts, "in_background") as background, \
                mock.patch.object(artifacts.cards, "update_record_panel") as task_card, \
                mock.patch.object(artifacts.harness, "topic_records", return_value=[self.jrecord]):
            self.assertTrue(artifacts.artifact_action(self.tctx, event))
        task_card.assert_not_called()
        again = background.call_args.args[0]
        put = self.app.messenger.put_card
        put.reset_mock()
        self.app.messenger.patch_card = mock.Mock(return_value=True)

        def upload(ctx, record):
            self.ledger("done")
        with mock.patch.object(artifacts, "upload_artifacts", side_effect=upload):
            again()
        self.assertEqual(put.call_count, 1)
        self.assertIn("https://drive.invalid/a.png", json.dumps(put.call_args.args[2], ensure_ascii=False))


    def test_an_answer_on_the_copy_repaints_the_copy_first(self):
        """The owner sees the card he clicked change one CardKit write (~0.3 s) sooner; any other click, or a paint
        off a click, keeps the order: the card in the topic first."""
        from covey.app import card_lanes
        display, order = self.app_.questions.display, []
        record = {**self.record, "mirror_message_id": "om_copy", "question_message_id": "om_form"}
        with mock.patch.object(display, "paint_mirror", side_effect=lambda ctx, r: order.append("copy")), \
                mock.patch.object(display.questions, "paint_standalone_question",
                                  side_effect=lambda ctx, r: order.append("topic")):
            for clicked, expected in (("om_copy", ["copy", "topic"]), ("om_form", ["topic", "copy"]),
                                      ("", ["topic", "copy"])):
                order.clear()
                card_lanes._click.message = clicked
                try:
                    display.paint(self.tctx, record)
                finally:
                    card_lanes._click.message = ""
                self.assertEqual(order, expected, clicked)

    def test_clicks_redrawing_the_copy_keep_its_files(self):
        """An empty 只发补充说明 (refused on the card while the question waits), 查看提交状态 and a click on a folded
        question each redraw the clicked copy: the pictures stay on it."""
        from covey.cards.question_cards import FOLDED, SKIP_ALL_KIND
        self.ledger("done")
        self.answer_card()
        token = "0123456789abcdef"  # A click's token is checked.
        self.path = self.ctx.state_dir / "questions" / (token + ".json")
        write_json(self.path, {**self.record, "token": token})
        mid = self.app_.questions.display.mirror(self.tctx, read_object(self.path), "选哪张图？")
        interaction = self.app_.interaction

        def click(kind, fields=None):
            return interaction.interaction_action(self.tctx, {
                "chat_id": CHAT, "event_id": "ev-" + kind, "message_id": mid, "form_value": fields or {},
                "action_value": {"kind": kind, "topic_id": self.topic, "token": token}})
        with mock.patch.object(interaction.cards, "repaint_browse_card", return_value=True) as repaint:
            click(SKIP_ALL_KIND, {"supplement": " "})
            refused = json.dumps(repaint.call_args.args[4], ensure_ascii=False)
            self.assertIn("补充说明是空的", refused)
            self.assertIn("https://drive.invalid/a.png", refused)
            self.assertEqual(read_object(self.path)["status"], "pending")
            write_json(self.path, {**read_object(self.path), "status": "superseded", "superseded_reason": FOLDED,
                                   "superseded_by_job": 7})
            click("bridge_question", {"option_0": "0"})
            self.assertIn("#7 又提了问题", json.dumps(repaint.call_args.args[4], ensure_ascii=False))
            self.assertIn(ARTIFACTS_ID, json.dumps(repaint.call_args.args[4]))
        with mock.patch.object(interaction.messenger, "publish_card") as publish:
            click("bridge_question_status")
        self.assertIn(ARTIFACTS_ID, json.dumps(publish.call_args.args[3]))

    def test_the_butler_s_own_question_s_copy_leaves_them_to_its_answer_card(self):
        """The butler's own turn answers at the top level, its 产物 there: its question's copy has none."""
        self.ledger("done")
        self.answer_card()
        own = {**self.record, "topic_id": butler.butler_topic_id(CHAT)}
        self.assertEqual(self.app_.questions.display.copy_files(self.tctx, own), (None, None))
        self.assertIsNotNone(self.app_.questions.display.copy_files(self.tctx, self.record)[0])

    def test_a_repaint_lists_the_copy_again_only_when_it_changed(self):
        answer_cards.register_copy(self.ctx.state_dir, self.key, "om_copy", "qtok", "uploading")
        with mock.patch.object(answer_cards, "write_json") as write:
            answer_cards.register_copy(self.ctx.state_dir, self.key, "om_copy", "qtok", "uploading")
            write.assert_not_called()
            answer_cards.register_copy(self.ctx.state_dir, self.key, "om_copy", "qtok", "done")
            write.assert_called_once()


class ButlerTopCopyNoRepeatTest(MirrorCase):
    """When a turn's reply was already sent straight to the chat's top level (row.answer == TOP, e.g. the butler's
    after its task card was revealed), its top-level question copy leaves out mirror_output and never runs output_apart.
    Threads whose reply stays in the thread (TOPIC_ROLE, MEMBER_ROLE) and butler turns whose body did not go to the top
    level (live or paused native questions) keep mirror_output."""

    def setUp(self):
        super().setUp()
        self.butler = butler.butler_topic_id(CHAT)
        self.bkey = job_key("om_owner_ask", 91)
        self.bjob = make_job(job_id=91, chat_id=CHAT, message_id="om_owner_ask", topic_id=self.butler,
                             user_text="帮我开一个只读审视话题", card_message_id="om_bcard",
                             timings={"received": 1_800_000_000.0})
        self.bctx = context_for_topic(self.app_.harness.context,
                                      {"chat_id": CHAT, "message_id": "om_owner_ask", "root_id": "om_owner_ask"},
                                      lambda w: w)
        self.bctx = self.bctx.__class__(**{**self.bctx.__dict__, "topic_id": self.butler})
        self.btok = "b0123456789abcde"
        self.bpath = self.ctx.state_dir / "questions" / f"{self.btok}.json"
        self.brecord = {
            "token": self.btok, "topic_id": self.butler, "chat_id": CHAT, "job_id": 91, "job_key": self.bkey,
            "status": "pending", "blocking": True, "created_at": 1.0, "body_delivery_required": True,
            "body_delivery_confirmed": True,
            "questions": [{"id": "q1", "header": "确认审视模型", "question": "下一步怎么开？",
                           "options": [{"label": "用 Opus 5.5（推荐）"}, {"label": "按默认开"}]}],
        }
        write_json(self.bpath, self.brecord)
        upsert_job_record(self.ctx.state_dir, self.bkey, job_id=91, message_id="om_owner_ask", chat_id=CHAT,
                          topic_id=self.butler, status="waiting_user", execution_status="waiting_user",
                          card_message_id="om_bcard", delivery_ok=True, verified_reply_authorized=True,
                          answer_message_id="om_top_ans", user_text="帮我开一个只读审视话题")

    def test_butler_after_turn_copy_omits_output_and_keeps_clean_structure_before_and_after_answer(self):
        from test_ui_rules import send_row_problems
        from covey.cards.ui import ROW_ID, has_band
        from covey.core.trace import task_trace

        trace = task_trace()
        trace.note("n1", "已核对上下文细节。" + "说明" * 120)
        self.bjob.tool_trace = trace
        reply = "这次没能直接用 Opus 5.5 开只读话题，点下面卡片确认一下我就立刻开。"
        delivery = SimpleNamespace(
            job=self.bjob, ctx=self.bctx, questions=self.app_.questions, retry=None, runtime=self.app.runtime,
            display_text=reply, in_place=False, silent=False,
            turn=SimpleNamespace(status="waiting_user", verified_delivery=SimpleNamespace(text=reply), status_message=""),
        )
        sends = self.app.messenger.create_and_send_card
        sends.reset_mock()
        with mock.patch.object(self.app.messenger, "send_message") as send_msg:
            state = butler_relay.after_turn(delivery, True, "waiting_user", messenger=self.app.messenger,
                                            profile="p", voice=self.app_.voice)
        self.assertEqual(state, "mirrored")
        send_msg.assert_not_called()
        built = sends.call_args.args[2]
        dumped = json.dumps(built, ensure_ascii=False)
        self.assertNotIn(reply, dumped)
        self.assertNotIn("这一轮输出", dumped)
        self.assertNotIn("mirror_output", dumped)
        elements = built["body"]["elements"]
        self.assertNotIn("header", built)
        self.assertFalse(has_band(elements))
        self.assertEqual(elements[0].get("element_id"), ROW_ID)
        self.assertEqual(elements[1].get("element_id"), "answer_words")
        self.assertEqual(elements[2].get("element_id"), "q_" + self.btok)
        self.assertEqual(len(elements), 3)
        self.assertFalse(any(e.get("tag") == "hr" for e in elements))
        self.assertEqual(send_row_problems(built), [])
        saved = read_object(self.bpath)
        self.assertEqual(saved["mirror_output"], "")

        # Repaint after answer (paint_mirror) and an at_top standalone card (paint_standalone) share the same clean layout.
        answered = {**saved, "status": "answered", "continuation_job_id": 92, "delivery_state": "done",
                    "answers": {"q1": {"answers": ["用 Opus 5.5（推荐）"]}}}
        self.app.messenger.put_card.reset_mock()
        self.assertTrue(self.app_.questions.display.paint_mirror(self.bctx, answered))
        repainted = self.app.messenger.put_card.call_args.args[2]
        re_elements = repainted["body"]["elements"]
        self.assertEqual([e.get("element_id") for e in re_elements], [ROW_ID, "answer_words", "q_" + self.btok])
        self.assertFalse(any(e.get("tag") == "hr" for e in re_elements))
        self.assertNotIn("这一轮输出", json.dumps(repainted, ensure_ascii=False))

        at_top_answered = {**answered, "at_top": True, "mirror_state": "at_top"}
        standalone = standalone_card(self.bctx, at_top_answered)
        self.assertEqual([e.get("element_id") for e in standalone["body"]["elements"]],
                         [ROW_ID, "answer_words", "q_" + self.btok])
        self.assertFalse(any(e.get("tag") == "hr" for e in standalone["body"]["elements"]))

    def test_butler_long_output_never_triggers_output_apart_via_after_turn_or_direct_mirror(self):
        long_reply = "很长的管家回复内容，" * 1200  # Over MIRROR_OUTPUT_BYTES.
        delivery = SimpleNamespace(
            job=self.bjob, ctx=self.bctx, questions=self.app_.questions, retry=None, runtime=self.app.runtime,
            display_text=long_reply, in_place=False, silent=False,
            turn=SimpleNamespace(status="waiting_user", verified_delivery=SimpleNamespace(text=long_reply), status_message=""),
        )
        with mock.patch.object(self.app.messenger, "send_message") as send_msg:
            self.assertEqual(butler_relay.after_turn(delivery, True, "waiting_user", messenger=self.app.messenger,
                                                     profile="p", voice=self.app_.voice), "mirrored")
        send_msg.assert_not_called()
        self.assertEqual(read_object(self.bpath)["mirror_output"], "")

        # Direct display.mirror (e.g. reconcile/triage resend) also skips mirror_output and output_apart, including when
        # a file delivery left answer_message_id empty but delivery_ok and verified_reply_authorized are True.
        tok2 = "b1123456789abcde"
        path2 = self.ctx.state_dir / "questions" / f"{tok2}.json"
        rec2 = {**self.brecord, "token": tok2}
        write_json(path2, rec2)
        upsert_job_record(self.ctx.state_dir, self.bkey, answer_message_id="", delivery_ok=True,
                          verified_reply_authorized=True)
        with mock.patch.object(self.app.messenger, "send_message") as send_msg:
            mid = self.app_.questions.display.mirror(self.bctx, rec2, long_reply, job=self.bjob)
        self.assertTrue(mid)
        send_msg.assert_not_called()
        self.assertEqual(read_object(path2)["mirror_output"], "")

    def test_butler_native_live_and_paused_questions_still_keep_output_when_body_not_at_top(self):
        # Running native_live_question: no top-level answer card yet, so turn_output stays on the copy.
        live_tok = "b2123456789abcde"
        live_path = self.ctx.state_dir / "questions" / f"{live_tok}.json"
        live_rec = {**self.brecord, "token": live_tok, "native_live_question": True, "body_delivery_required": False}
        write_json(live_path, live_rec)
        mid = self.app_.questions.display.mirror(self.bctx, live_rec, "运行中上下文", job=self.bjob)
        self.assertTrue(mid)
        self.assertEqual(read_object(live_path)["mirror_output"], "运行中上下文")

        # Paused native question with a revealed task card: body went to the thread, not top level.
        paused_tok = "b3123456789abcde"
        paused_path = self.ctx.state_dir / "questions" / f"{paused_tok}.json"
        paused_rec = {**self.brecord, "token": paused_tok, "native_paused_question": True}
        write_json(paused_path, paused_rec)
        upsert_job_record(self.ctx.state_dir, self.bkey, answer_message_id="", verified_reply_authorized=False,
                          paused_question_delivery={"version": 1})
        delivery = SimpleNamespace(
            job=self.bjob, ctx=self.bctx, questions=self.app_.questions, retry=None, runtime=self.app.runtime,
            display_text="暂停前正文", in_place=False, silent=False,
            turn=SimpleNamespace(status="waiting_user", verified_delivery=None, status_message=""),
        )
        self.assertEqual(butler_relay.after_turn(delivery, True, "waiting_user", messenger=self.app.messenger,
                                                 profile="p", voice=self.app_.voice), "mirrored")
        self.assertEqual(read_object(paused_path)["mirror_output"], "暂停前正文")

    def test_topic_and_member_copies_keep_output_even_with_delivered_answer_record(self):
        from covey.core import projects
        from covey.core.topics import topic_file

        # row.answer == THREAD (TOPIC_ROLE): answer card stays in thread, so top-level copy must still carry mirror_output.
        tkey = job_key(self.job.message_id, self.job.job_id)
        upsert_job_record(self.ctx.state_dir, tkey, job_id=self.job.job_id, message_id=self.job.message_id,
                          chat_id=CHAT, topic_id=self.topic, delivery_ok=True, verified_reply_authorized=True,
                          answer_message_id="om_thread_ans")
        trec = {**self.record, "job_key": tkey}
        write_json(self.path, trec)
        mid = self.app_.questions.display.mirror(self.tctx, trec, "话题里的结论上下文", job=self.job)
        self.assertTrue(mid)
        self.assertEqual(read_object(self.path)["mirror_output"], "话题里的结论上下文")

        # row.answer == THREAD (MEMBER_ROLE): member topic's copy keeps mirror_output and output_apart as before.
        member = "d" * 64
        write_json(topic_file(self.ctx.state_dir, member), {
            "topic_id": member, "chat_id": CHAT, "topic_number": 539, "harness_id": "claude",
            "project": {"id": "1a5e5c7675eb", "role": projects.MEMBER}})
        mkey = job_key("lead-1a5e5c7675eb-9", 99)
        upsert_job_record(self.ctx.state_dir, mkey, job_id=99, message_id="lead-1a5e5c7675eb-9",
                          chat_id=CHAT, topic_id=member, delivery_ok=True, verified_reply_authorized=True,
                          answer_message_id="om_member_ans")
        mtok = "m0123456789abcde"
        mpath = self.ctx.state_dir / "questions" / f"{mtok}.json"
        mrec = {**self.record, "token": mtok, "topic_id": member, "job_id": 99, "job_key": mkey}
        write_json(mpath, mrec)
        mjob = make_job(job_id=99, chat_id=CHAT, message_id="lead-1a5e5c7675eb-9", topic_id=member)
        with mock.patch.dict("os.environ", {projects.ENV: "1"}):
            mid2 = self.app_.questions.display.mirror(self.tctx, mrec, "专项子话题上下文", job=mjob)
        self.assertTrue(mid2)
        self.assertEqual(read_object(mpath)["mirror_output"], "专项子话题上下文")

    def test_blank_output_leaves_no_empty_block_or_stray_divider(self):
        from covey.cards.answer_card import ask_block
        from covey.cards.question_cards import mirror_card

        ask = ask_block("帮我确认", at="09:09", who="管家", doing="waiting")
        built = mirror_card(self.brecord, "管家", "   \n\t  ", ask=ask)
        elements = built["body"]["elements"]
        self.assertFalse(any(e.get("tag") == "hr" for e in elements))
        self.assertFalse(any(e.get("element_id") == "mirror_output" for e in elements))
        self.assertNotIn("这一轮输出", json.dumps(built, ensure_ascii=False))


class RulesTest(AreaCase):
    def test_the_rules_say_by_which_matter(self):
        self.assertIn("按“是不是同一件事”放", BUTLER_RULES_TEXT)
        self.assertIn("AskUserQuestion", BUTLER_RULES_TEXT)
        self.assertIn("放到 T432「标题」里做", butler_message("快照", "消息"))

    def test_the_opening_says_the_chat_area_and_no_rule_says_the_top_level_or_one_card(self):
        """T444 S2: the 话题区 rules say the chat area and a new message."""
        rules = butler_message("快照", "消息").split("\n\n")[0]
        for stale in ("顶层", "一分钟内", "一张回复卡", "写在你这张卡上"):
            self.assertNotIn(stale, rules)
        self.assertIn("私聊聊天区的每条消息由你接手", rules)
        self.assertIn("直接发回聊天区", rules)
        self.assertNotIn("显示在你这张卡上", rules)
        self.assertIn("用户原话和附件 Bridge 会自动附上", rules)

    def test_tool_notes_are_in_the_owners_language_everywhere(self):
        """T444 V11: commands' and subtasks' descriptions show on the card's 执行过程. 5.9 row 13: said once in a turn's
        rules, the constraints (a new session) or the reminder (a resumed turn); the butler's and the lead's rules, which
        open the message of every one of their turns, no longer say it again."""
        from covey.app.project import project_lead
        from covey.app.prompts import LANGUAGE_RULE, RESUME_REMINDERS, constraints, proxy_constraints
        for text in (constraints("Claude"), RESUME_REMINDERS, proxy_constraints("Claude")):
            self.assertEqual(text.count("用户提问的语言"), 1)
            self.assertIn(LANGUAGE_RULE, text)
        self.assertIn("工具调用里写给人看的说明（命令和子任务的 description、待办条目", LANGUAGE_RULE)
        # T738: Antigravity says it in toolSummary, a command with no such field (Codex's) in a comment it begins with.
        self.assertIn("toolSummary", LANGUAGE_RULE)
        self.assertIn("命令第一行写一行注释 `# 这一步做什么`", LANGUAGE_RULE)
        for text in (butler_message("快照", "消息"), project_lead.lead_rules()):
            self.assertNotIn("用户提问的语言", text)

if __name__ == "__main__":
    import unittest
    unittest.main()
