"""直答话题 (docs/usage.md 直答话题): ``/agent <要做的事>`` opens a topic of its own past the butler, started at once with no
launch card, and every turn of it is quiet (core/placement.py ANSWER_ROLE): reactions on the message, no task card, the
answer a Markdown message in its thread, its notices there too; ``/stop`` in its thread stops it (app/clicks/agent_command.py,
core/agent_command.py)."""
from __future__ import annotations

import dataclasses
import json
import os
import unittest
from unittest import mock

from support.butler import CHAT
from support.world import UnifiedCase
import test_butler_quiet as quiet_turns
from test_butler_quiet import ASK, Case, DeliverCase

from covey.app import butler_reactions
from covey.app.clicks.agent_command import NOTHING, USAGE, AgentCommand, is_stop
from covey.app.turns import saved_send
from covey.core import agent_command, butler, placement
from covey.core.jobs import find_job_record, job_key, upsert_job_record
from covey.core.topics import message_topic, read_topic, set_answer_only
from covey.feishu.media import enrich_incoming_event


class WordsTest(unittest.TestCase):
    def test_only_a_leading_agent_command_is_one(self):
        self.assertEqual(agent_command.request_of("/agent 提炼下今天的大事"), "提炼下今天的大事")
        self.assertEqual(agent_command.request_of(" ​/Agent 看下日志"), "看下日志")
        self.assertEqual(agent_command.request_of("/agent\n第二行"), "第二行")
        self.assertEqual(agent_command.request_of("/agent"), "")
        for text in ("/agents x", "/agent/x", "看下 /agent", "", None, "/settings"):
            self.assertIsNone(agent_command.request_of(text), text)

    def test_the_command_comes_out_of_each_kind_of_content_and_nothing_else_does(self):
        post = {"title": "", "content": [[{"tag": "text", "text": "/agent 看图"}, {"tag": "img", "image_key": "img_1"}]]}
        self.assertEqual(agent_command.without_command("/agent 提炼下"), "提炼下")
        self.assertEqual(agent_command.without_command("<p>/agent 提炼下</p>"), "<p>提炼下</p>")
        self.assertEqual(json.loads(agent_command.without_command(json.dumps({"text": "/agent 提炼下"}))),
                         {"text": "提炼下"})
        self.assertEqual(json.loads(agent_command.without_command(json.dumps(post))),
                         {"title": "", "content": [[{"tag": "text", "text": "看图"},
                                                    {"tag": "img", "image_key": "img_1"}]]})
        self.assertEqual(agent_command.without_command("看下 /agents"), "看下 /agents")

    def test_agent_command_is_always_enabled(self):
        self.assertTrue(agent_command.enabled({}))

    def test_stops_said_in_the_thread(self):
        for text in ("/stop", "/停止", "/停", "停", "停下。", "stop"):
            self.assertTrue(is_stop(text), text)
        for text in ("停一下再看看日志里怎么说", "/stopwatch", "继续"):
            self.assertFalse(is_stop(text), text)


class PlacementTest(DeliverCase):
    """The 直答话题's row, in both layouts, ahead of everything a topic's topic.json may also say."""

    def setUp(self):
        super().setUp()
        self.topic("d1", chat_id=CHAT, root_id="om_d1", answer_only=True)
        self.topic("t2", chat_id=CHAT, root_id="om_t2")

    def test_every_turn_of_it_is_quiet_cardless_and_kept_in_its_thread(self):
        for layout in ("1", "0"):
            with mock.patch.dict(os.environ, {butler.ENV: layout}):
                for message in ("om_d1", "om_f2", "web-op1", "answer-tok"):
                    job = self.job(topic="d1", message=message)
                    where = placement.plan(self.state, job)
                    self.assertEqual(where.role, placement.ANSWER_ROLE)
                    self.assertEqual((where.row.answer, where.row.conclusion, where.row.stop, where.row.question_copy),
                                     (placement.THREAD, placement.NONE, placement.NONE, placement.NONE))
                    self.assertTrue(where.row.plain)
                    self.assertTrue(placement.quiet(self.state, job))
                    self.assertTrue(placement.cardless(self.state, job))
                    self.assertFalse(placement.aside(self.state, job))  # Nothing of it at the top level.
                    self.assertEqual(placement.marked(self.state, job), message.startswith("om_"))

    def test_an_ordinary_topic_and_the_butler_are_as_before(self):
        topic = self.job(topic="t2", message="om_t2")
        self.assertEqual(placement.plan(self.state, topic).role, placement.TOPIC_ROLE)
        self.assertFalse(placement.quiet(self.state, topic))
        self.assertFalse(placement.plan(self.state, topic).row.plain)
        self.assertTrue(placement.aside(self.state, self.job()))  # The butler's quiet turn: the top level.
        set_answer_only(self.state, "t2")
        self.assertEqual(placement.plan(self.state, topic).role, placement.ANSWER_ROLE)  # Read again once it changed.


class DeliverTest(DeliverCase):
    """A 直答话题's turn ends in its thread: the answer as Markdown, its failure in a few words, its reaction on the message."""

    def setUp(self):
        super().setUp()
        self.topic("d1", chat_id=CHAT, root_id="om_d1", answer_only=True)
        self.ctx = dataclasses.replace(self.ctx, topic_id="d1", reply_to_message_id="om_d1")

    def test_the_answer_is_a_markdown_message_in_its_thread_and_the_message_says_done(self):
        self.deliver(self.job(topic="d1", message="om_d1"), reply="今天的大事：1. 发布了新版本。")
        self.send_text.assert_called_once()
        where, chat, text, _key = self.send_text.call_args.args
        self.assertEqual((where.reply_to_message_id, chat, text), ("om_d1", CHAT, "今天的大事：1. 发布了新版本。"))
        self.assertIsNone(self.send_text.call_args.kwargs.get("card"))
        self.assertEqual(self.emojis(), [butler_reactions.DONE])

    def test_a_failure_says_so_in_its_thread_with_no_card_and_the_message_gets_the_cross(self):
        self.deliver(self.job(topic="d1", message="om_d1"), status="failed", verified=False, reply="模型网关超时了")
        self.send_text.assert_called_once()
        where, _chat, text, _key = self.send_text.call_args.args
        self.assertEqual(where.reply_to_message_id, "om_d1")
        self.assertIn("模型网关超时了", text)
        self.assertIsNone(self.send_text.call_args.kwargs.get("card"))
        self.assertEqual(self.emojis(), [butler_reactions.FAILED])


class AsideTest(Case):
    """What a 直答话题's quiet turn says beside its answer stays in its thread: its recovery card, its question card."""

    controls, record, show = (quiet_turns.RetryAndRecoveryTest.controls, quiet_turns.RetryAndRecoveryTest.record,
                             quiet_turns.RetryAndRecoveryTest.show)

    def setUp(self):
        super().setUp()
        self.topic("d1", chat_id=CHAT, root_id="om_1", answer_only=True)

    def test_its_recovery_card_replies_in_its_thread_and_the_onit_comes_off(self):
        record = self.record(topic_id="d1")
        upsert_job_record(self.state, record["key"], **{name: value for name, value in record.items() if name != "key"})
        controls = self.show(record)
        call = controls.messenger.create_and_send_card.call_args
        self.assertEqual(call.kwargs["reply_to_message_id"], "om_1")
        self.assertNotIn("in_thread", call.kwargs)
        self.assertNotEqual(call.args[2]["body"]["elements"][0], ASK)  # No "你问" block in its own thread.
        self.assertFalse(find_job_record(self.state, record["key"]).get("card_top_level"))
        controls.messenger.unreact.assert_called_once_with(self.ctx.profile, "om_1", "r1")  # OnIt off.

    def test_its_question_card_asks_in_its_thread(self):
        upsert_job_record(self.state, job_key("om_1", 7), message_id="om_1", job_id=7, topic_id="d1", chat_id=CHAT)
        display = quiet_turns.QuestionTest.display(self)
        record = {**quiet_turns.QuestionTest.record(self), "topic_id": "d1"}
        display.publish(self.ctx, record)
        self.assertNotIn("at_top", record)
        self.assertEqual(display.messenger.publish_card.call_args.args[0].reply_to_message_id,
                         self.ctx.reply_to_message_id)


class PlainPlanTest(unittest.TestCase):
    """saved_send.plan's ``plain``: the reply as Markdown, a small card after it only for 产物; never kept, drawn again."""

    def ctx(self, root):
        from support import make_context
        return make_context(root, topic_id="d1")

    def test_markdown_alone_unless_there_are_files(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp:
            ctx = self.ctx(Path(tmp))
            reply = mock.Mock(text="答案")
            bare = saved_send.plan(ctx, 3, "done", reply, "答案", key="k", file=False, top=False, tail=[{"tag": "x"}],
                                   head=[], bare=True, files=False, upload_status=None, plain=True)
            self.assertEqual((bare.answer, bare.tail, bare.file, bare.pages), (None, None, False, ()))
            self.assertIsNone(saved_send.kept(ctx.state_dir, "job", "k", "答案"))  # Not kept: drawn again each time.
            with_files = saved_send.plan(ctx, 3, "done", reply, "答案", key="k", file=False, top=False,
                                         tail=[{"tag": "markdown", "content": "产物"}], head=[], bare=True, files=True,
                                         upload_status="uploading", plain=True)
            self.assertIsNone(with_files.answer)
            self.assertIsInstance(with_files.tail, dict)
            sent = []

            def send(where, chat, text, key, card=None, on_card=None):
                sent.append((text, key, card))
                return True
            job = mock.Mock(message_id="om_d1", job_id=3, chat_id="oc_c")
            with mock.patch("covey.app.turns.answer_cards.register"):
                delivered, message = saved_send.send_saved(ctx, job, "答案", bare, send=send, artifacts=mock.Mock(),
                                                           log=lambda line: None)
            self.assertEqual((delivered, message, sent), (True, "", [("答案", "k", None)]))


class OpenCase(UnifiedCase):
    def setUp(self):
        super().setUp()

    def send(self, mid, content, **fields):
        """The owner's message ``mid`` through the Bridge, message details from the event alone."""
        real = enrich_incoming_event
        event = {"chat_id": "chat", "sender_id": "owner", "message_id": mid, "content": content, **fields}
        with mock.patch("covey.app.app.enrich_incoming_event",
                        side_effect=lambda *a, **k: real(*a, **{**k, "fetch_message_details": False})):
            self.app.handle_event(event, self.ctx)

    def topic_of(self, mid):
        return message_topic(self.ctx.state_dir, "chat", mid)

    def queued(self):
        jobs = []
        while not self.app.runtime.jobs.queue.empty():
            jobs.append(self.app.runtime.jobs.queue.get_nowait())
        return jobs

    def cards_made(self):
        return sum(app.cards.create_streaming_reply.call_count for app in self.app.apps.values())

    def launch_cards(self):
        return sum(app.submission.selection_card.call_count for app in self.app.apps.values())


class OpenTest(OpenCase):
    def test_agent_opens_a_quiet_topic_under_the_message_and_starts_it_at_once(self):
        self.send("om_a1", "/agent 提炼下今天的大事")
        topic = self.topic_of("om_a1")
        self.assertTrue(topic)
        self.assertTrue(agent_command.answer_only(self.ctx.state_dir, topic))
        self.assertEqual(self.launch_cards(), 0)  # No launch card: started as it would preselect.
        [job] = self.queued()
        self.assertEqual((job.message_id, job.topic_id), ("om_a1", topic))
        self.assertTrue(job.card_deferred)
        self.assertIsNone(job.progress)
        self.assertEqual(self.cards_made(), 0)  # No task card.
        self.assertNotIn("/agent", job.user_text)
        self.assertIn("提炼下今天的大事", job.user_text)
        self.assertNotEqual(find_job_record(self.ctx.state_dir, "om_a1")["status"], "waiting_workspace")
        reacted = [call.args[1:] for call in self.app.messenger.react.call_args_list]
        self.assertIn(("om_a1", butler_reactions.ON_IT), reacted)
        self.assertTrue(any(line.startswith("agent topic=") for line in self.logs))

    def test_a_quoted_message_is_read_but_does_not_choose_the_topic(self):
        self.send("om_t1", "看下日志")  # An ordinary topic of its own.
        ordinary = self.topic_of("om_t1")
        self.send("om_a2", "/agent 总结下上面这条", parent_id="om_t1", root_id="om_t1")
        topic = self.topic_of("om_a2")
        self.assertNotEqual(topic, ordinary)
        self.assertTrue(agent_command.answer_only(self.ctx.state_dir, topic))
        self.assertFalse(agent_command.answer_only(self.ctx.state_dir, ordinary))

    def test_agent_alone_says_how_to_use_it_and_opens_nothing(self):
        self.send("om_u1", "/agent")
        self.assertEqual(self.topic_of("om_u1"), "")
        self.assertIn(USAGE, self.said())
        self.assertEqual(self.queued(), [])

    def test_another_word_is_an_ordinary_message(self):
        self.send("om_o2", "/agents 看下日志")
        self.assertFalse(agent_command.answer_only(self.ctx.state_dir, self.topic_of("om_o2")))
        self.assertEqual(self.launch_cards(), 0)
        self.assertEqual(self.cards_made(), 1)
        self.assertEqual([job.message_id for job in self.queued()], ["om_o2"])

    def test_a_message_in_its_thread_goes_on_quietly_without_the_command(self):
        self.send("om_a1", "/agent 提炼下今天的大事")
        topic = self.topic_of("om_a1")
        self.send("om_f1", "/agent 再按重要程度排个序", root_id="om_a1", parent_id="om_a1", thread_id="omt_1")
        jobs = self.queued()
        self.assertEqual([job.message_id for job in jobs], ["om_a1", "om_f1"])
        self.assertEqual(jobs[1].topic_id, topic)
        self.assertTrue(jobs[1].card_deferred)
        self.assertNotIn("/agent", jobs[1].user_text)
        self.assertEqual(self.cards_made(), 0)

    def test_stop_in_its_thread_stops_its_tasks_and_an_ordinary_thread_is_as_before(self):
        self.send("om_a1", "/agent 提炼下今天的大事")
        topic = self.topic_of("om_a1")
        took = []
        with mock.patch("covey.app.project.project_clicks.stop_tasks",
                        side_effect=lambda host, ctx, topics, chat, event_id, by="project": took.append((topics, by)) or 1):
            self.send("om_s1", "/stop", root_id="om_a1", parent_id="om_a1", thread_id="omt_1")
        self.assertEqual(took, [([topic], "word")])
        self.assertTrue(any("已停下这个话题里的 1 个任务" in text for text in self.said()))
        self.queued()
        # Nothing running: /stop says so, a bare stop word is an ordinary message of the topic.
        with mock.patch.object(type(self.app.runtime.jobs), "open_in_topic", return_value=[]):
            self.send("om_s2", "/stop", root_id="om_a1", parent_id="om_a1", thread_id="omt_1")
            self.assertIn(NOTHING, self.said())
            agent = AgentCommand(self.app.runtime, self.app.topics, self.app.messenger, self.app.voice)
            event = {"chat_id": "chat", "message_id": "om_s3", "content": "停", "root_id": "om_a1", "thread_id": "omt_1"}
            self.assertIs(agent.take(self.ctx, event), event)

    def test_a_topic_marked_start_at_once_starts_with_no_launch_card_and_shows_its_task_card(self):
        from covey.core.topics import set_start_at_once
        app, target = self.app.topics.route(self.ctx, {"chat_id": "chat", "message_id": "om_x1"})
        self.assertTrue(set_start_at_once(target.state_dir, target.topic_id))
        self.assertFalse(set_start_at_once(target.state_dir, target.topic_id))  # Once.
        self.send("om_x1", "看下日志")
        self.assertEqual(self.launch_cards(), 0)
        [job] = self.queued()
        self.assertFalse(job.card_deferred)  # An ordinary topic's turn: its task card as ever.
        self.assertEqual(placement.plan(self.ctx.state_dir, job).role, placement.TOPIC_ROLE)
        self.assertNotEqual(find_job_record(self.ctx.state_dir, "om_x1")["status"], "waiting_workspace")

    def test_the_topic_json_keeps_the_rest(self):
        self.send("om_a1", "/agent 提炼下今天的大事")
        app, target = self.app.topics.route(self.ctx, {"chat_id": "chat", "message_id": "om_a1"})
        data = read_topic(target)
        self.assertIs(data["answer_only"], True)
        self.assertEqual(data["root_id"], "om_a1")
        self.assertTrue(data.get("model"))  # Bound as a launch card would have bound it.

    def test_extension_taking_agent_command_yields_core_before_opening_a_topic(self):
        seen = []

        class FakeFeature:
            def takes_agent_command(self, ctx, event, owner, *, bot_mentioned=False):
                seen.append((owner, bot_mentioned, event.get("message_id")))
                return True

        self.app.extension_features = [FakeFeature()]
        self.send("om_ext1", "/agent 交给扩展接管")
        self.assertEqual(seen, [(True, False, "om_ext1")])
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.topic_of("om_ext1"), "")


if __name__ == "__main__":
    unittest.main()
