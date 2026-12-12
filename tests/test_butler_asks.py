"""话题转交管家 (app/butler/butler_asks.py, docs/architecture.md 话题转交管家): the owner's own turn of a topic carries the rule, a
turn that wrote ``ask_butler`` is handed to the butler once (a message at the top level, then a queued butler turn with
the turn source ``handover``), and what cannot be handed on is said in the topic."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic
from test_butler import BUTLER as MAIN_BUTLER, CHAT as MAIN_CHAT, ButlerUnifiedCase

from covey.app.butler import butler_asks as asks
from covey.app import prompts
from covey.app.turns import detached
from covey.app.app import BridgeApp
from covey.core import butler, projects, schedules, turn_source
from covey.core.jobs import BridgeReplyJob, find_job_record, upsert_job_record
from covey.core.state import read_object
from covey.core.topics import message_topic, topic_file

CHAT, OWNER, TOPIC = "oc_owner", "ou_owner", "a1" * 16


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        self.enterContext(mock.patch.object(butler, "enabled", return_value=True))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="迁移订单库")
        self.logs = []
        self.access = SimpleNamespace(owner_turn=lambda chat, sender: sender in ("", OWNER) and chat == CHAT,
                                      agent_chat=lambda chat, group=None: chat == CHAT,
                                      spaces=SimpleNamespace(personal_groups=()))
        base = SimpleNamespace(profile="prof", state_dir=self.state)
        root = butler.butler_topic_id(CHAT)
        self.enqueue = mock.Mock(side_effect=lambda ctx, text, chat, message, **kwargs: SimpleNamespace(message_id=message))
        self.butler_app = SimpleNamespace(
            harness=SimpleNamespace(context=base),
            submission=SimpleNamespace(
                precheck=lambda *a, **k: "",
                event_context=lambda context, event: SimpleNamespace(
                    topic_id=root, history_path=self.state / "topics" / root / "history.jsonl"),
                enqueue_chat_job=self.enqueue))
        self.app_for = mock.Mock(return_value=self.butler_app)
        self.send_text = mock.Mock(return_value="om_handed")
        self.send_message = mock.Mock(return_value="om_note")
        self.gateway = SimpleNamespace(
            runtime=SimpleNamespace(access=self.access, log=self.logs.append, owner_open_id=OWNER, in_runner=False),
            topics=SimpleNamespace(apps={"claude": SimpleNamespace(harness=SimpleNamespace(context=base))}, default="claude"),
            butler=SimpleNamespace(app_for=self.app_for, keep_topic=lambda ctx, app, chat: "claude-butler"),
            messenger=SimpleNamespace(send_text=self.send_text, send_message=self.send_message),
            voice=SimpleNamespace(safe_key=lambda key: key, key=lambda *parts: "-".join(map(str, parts))))
        self.ctx = SimpleNamespace(state_dir=self.state, profile="prof")
        self.enterContext(mock.patch.object(asks, "context_for_job", return_value=SimpleNamespace(
            profile="prof", reply_to_message_id="om_thread")))

    def turn(self, key="om_turn1", ask=None, **fields):
        """A finished turn of the topic whose checkpoint has ``ask`` as its ask_butler; the job the Bridge has of it."""
        checkpoint = self.state / f"{key}.cp.json"
        checkpoint.write_text(json.dumps({"phase": "完成", **({asks.FIELD: ask} if ask is not None else {})}, ensure_ascii=False))
        upsert_job_record(self.state, key, **{"status": "done", "verified_reply_authorized": True, "job_id": 7,
                                              "topic_id": TOPIC, "chat_id": CHAT, "message_id": key, "sender_id": OWNER,
                                              "user_text": "开个专项推进这件事", "checkpoint_path": str(checkpoint), **fields})
        return SimpleNamespace(message_id=key, job_id=7, topic_id=TOPIC, chat_id=CHAT)


class RuleTest(Case):
    def offered(self, message_id="om_1", sender=OWNER, topic=TOPIC, chat=CHAT, **fields):
        job = {"message_id": message_id, "chat_id": chat, "sender_id": sender, "topic_id": topic, **fields}
        return asks.offered(self.access, self.state, job)

    def test_the_owners_own_turn_of_a_topic_carries_the_rule(self):
        self.assertTrue(self.offered())
        self.assertTrue(self.offered("web-op1"))  # His words from the web page.
        self.assertTrue(self.offered(sender=""))  # A record without a sender, in his private chat.

    def test_hand_ons_wake_ups_answers_retries_and_other_peoples_turns_do_not(self):
        for message in ("main-abc", "lead-p1-3", "revisit-a1a1-1-0", "answer-q1"):  # q1: no question on record.
            self.assertFalse(self.offered(message), message)
        self.assertFalse(self.offered(sender="ou_colleague"))
        self.assertFalse(self.offered(chat="oc_somewhere"))  # No butler in that chat.
        self.assertFalse(self.offered(auto_retry=1))  # An automatic retry (app/turns/auto_retry.py COUNTS).
        self.assertFalse(self.offered(policy_retry={"of": "k"}))
        ask = turn_source.make(turn_source.ASK, asserted_by="topic", collab="c1")
        self.assertFalse(self.offered(turn_source=ask))  # A 协作 turn.

    def question(self, token, **fields):
        path = self.state / "questions" / f"{token}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"token": token, "topic_id": TOPIC, "chat_id": CHAT, "status": "answered", **fields}))

    def test_the_owners_answer_on_the_question_card_is_his_own_words(self):
        self.question("qcard", answer_event="evt-click-1")  # His click on the card.
        self.question("qweb", answer_event="web-op9")  # His answer from the web page.
        self.question("qsaid", answer_event="om_said")  # A message of the topic taken as the answer.
        for token in ("qcard", "qweb", "qsaid"):
            self.assertTrue(self.offered(f"answer-{token}"), token)
        self.assertFalse(self.offered("answer-qcard", sender="ou_colleague"))
        self.assertFalse(self.offered("answer-qcard", auto_retry=1))

    def test_an_answer_the_butler_or_a_lead_gave_for_him_is_not(self):
        self.question("qbutler", answer_event="main-req1")  # The butler's question_answer.
        self.question("qlead", answer_event="lead-req2", triage={"state": "answered_by_lead"})  # A lead's project_answer.
        self.question("qlead2", answer_event="evt", triage={"state": "answered_by_lead"})
        for token in ("qbutler", "qlead", "qlead2", "../qcard", ".hidden"):
            self.assertFalse(self.offered(f"answer-{token}"), token)

    def test_the_butlers_family_and_a_proxy_topic_do_not(self):
        self.assertFalse(self.offered(topic=butler.butler_topic_id(CHAT)))
        self.assertFalse(self.offered(topic=projects.lead_topic_id(CHAT, "p1p1p1")))
        write_topic(self.state, topic_id="b2" * 16, chat_id=CHAT, proxy={"contact": "x"})
        self.assertFalse(self.offered(topic="b2" * 16))

    def test_off_without_projects_or_the_butler(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertFalse(self.offered())
        with mock.patch.object(butler, "enabled", return_value=False):
            self.assertFalse(self.offered())

    def test_the_rule_is_put_after_the_checkpoint_file_of_the_owners_turn_only(self):
        from covey.app.turns.runs import Runs

        runs = SimpleNamespace(runtime=SimpleNamespace(access=self.access))
        ctx = SimpleNamespace(state_dir=self.state, topic_id=TOPIC)
        job = SimpleNamespace(topic_id="", chat_id=CHAT, message_id="om_1", sender_id=OWNER)
        self.assertEqual(Runs._ask_note(runs, ctx, job), "\n\n" + asks.rule())  # The context's topic when the job has none.
        self.assertEqual(Runs._ask_note(runs, ctx, SimpleNamespace(**{**vars(job), "message_id": "main-tok"})), "")

    def test_the_butlers_rule_reads_the_handed_message(self):
        self.assertIn(prompts.ASKED_RULE, "\n".join(prompts.project_rules()))
        self.assertIn(asks.HEAD.format(label="T12"), prompts.ASKED_RULE)
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            self.assertEqual(prompts.project_rules(), ())

    def test_with_schedules_on_a_topic_hands_a_schedule_to_the_butler_and_off_the_rules_are_as_before(self):
        # T1127: a topic could not set a 周期任务 (the butler's tool alone) and spent half an hour looking for a way.
        with mock.patch.dict(os.environ, {schedules.SWITCH: "1"}):
            self.assertEqual(asks.rule(), asks.SCHEDULE_RULE)
            for words in ("建或改、停周期任务", "\"background\"", "crontab", "到点回来看"):
                self.assertIn(words, asks.rule())
            self.assertIn(prompts.ASKED_RULE + prompts.ASKED_SCHEDULE, "\n".join(prompts.project_rules()))
            self.assertIn("schedule_set", prompts.ASKED_SCHEDULE)
        with mock.patch.dict(os.environ, {schedules.SWITCH: "0"}):
            self.assertEqual(asks.rule(), asks.RULE)
            self.assertNotIn("周期任务", asks.rule())
            self.assertIn(prompts.ASKED_RULE, prompts.project_rules()[-1])
            self.assertNotIn("schedule_set", prompts.project_rules()[-1])

    def test_the_checkpoint_field_is_read_as_written_and_cut(self):
        self.assertEqual(asks.wanted({asks.FIELD: "开专项「X」"}), {"ask": "开专项「X」", "why": ""})
        self.assertEqual(asks.wanted({asks.FIELD: {"ask": "  开专项\n「X」 ", "why": "话题开不了"}}),
                         {"ask": "开专项 「X」", "why": "话题开不了"})
        self.assertEqual(len(asks.wanted({asks.FIELD: {"ask": "长" * 900}})["ask"]), asks.ASK_CHARS)
        for raw in (None, "", {"why": "x"}, ["开专项"], {"ask": "  "}):
            self.assertIsNone(asks.wanted({asks.FIELD: raw}), raw)
        self.assertIsNone(asks.wanted({}))
        got = asks.wanted({asks.FIELD: {"ask": "建周期任务", "background": " 看 /logs 下的 loss \n\n 异常就停  "}})
        self.assertEqual(got["background"], "看 /logs 下的 loss\n\n异常就停")  # Its lines kept, each on one line.
        self.assertNotIn("background", asks.wanted({asks.FIELD: {"ask": "建周期任务", "background": "  "}}))
        self.assertEqual(len(asks.wanted({asks.FIELD: {"ask": "x", "background": "长" * 3000}})["background"]),
                         asks.BACKGROUND_CHARS)


class HandOnTest(Case):
    ASK = {"ask": "开专项「迁移订单库」，按启动包推进，把 T12 收进去", "why": "话题开不了专项"}
    TEXT = "↪ T12 转给管家\n你在 T12 说：开个专项推进这件事\nT12 转交说明：开专项「迁移订单库」，按启动包推进，把 T12 收进去"

    def test_a_turn_with_an_ask_is_a_message_at_the_top_level_and_a_queued_handover_turn_of_the_butler(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        (profile, chat, text, key), _ = self.send_text.call_args
        self.assertEqual((profile, chat, text), ("prof", CHAT, self.TEXT))
        (target, shown, chat, message), kwargs = self.enqueue.call_args
        self.assertEqual((shown, chat, message, kwargs["prompt_content"], kwargs["sender_id"]),
                         (self.TEXT, CHAT, "om_handed", self.TEXT, OWNER))
        source = kwargs["source"]
        self.assertEqual((source["kind"], source["asserted_by"], source["recorded_by"], source["level"]),
                         (turn_source.HANDOVER, "owner", "bridge", "owner"))
        self.assertEqual(source["origin"], {"topic": TOPIC, "message_id": "om_turn1", "chat": CHAT})
        self.assertEqual(turn_source.refusal({"turn_source": source}), "")  # This release runs it.
        self.assertFalse(turn_source.behavior({"turn_source": source}).steers)  # Queued, never a 补充.
        self.assertEqual(message_topic(self.state, CHAT, "om_handed"), butler.butler_topic_id(CHAT))
        self.assertIn("om_handed", target.history_path.read_text(encoding="utf-8"))
        record = read_object(asks.record_path(self.state, "om_turn1"))
        self.assertEqual((record["state"], record["message_id"], record["butler_job"], record["why"]),
                         ("sent", "om_handed", "om_handed", "话题开不了专项"))
        self.send_message.assert_not_called()

    def test_a_schedules_background_reaches_the_butlers_model_only(self):
        ask = {"ask": "建周期任务：工作日 09:00 看训练 loss，结果交回 T12", "why": "周期任务只有管家能建",
               "background": "看 wandb 上 run-7 的 loss；高于 2.0 算异常，异常时交回 T12 排查"}
        asks.collect(self.gateway, self.turn(ask=ask), self.ctx)
        shown = self.send_text.call_args.args[2]
        self.assertNotIn("wandb", shown)  # The message at the top level is as before: three lines.
        (target, text, chat, message), kwargs = self.enqueue.call_args
        self.assertEqual(text, shown)
        self.assertTrue(kwargs["prompt_content"].startswith(shown + "\n\n"))
        self.assertIn(asks.BACKGROUND_HEAD.format(label="T12") + "\n" + ask["background"], kwargs["prompt_content"])
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["background"], ask["background"])

    def test_the_butlers_model_reads_the_owners_message_whole_its_message_and_card_the_start(self):
        # W0-3 (T892 P0-2): the butler got 200 characters of the owner's message, a forward as "[合并转发 2 条]".
        whole = "合并转发消息，共 2 条记录。\n\n1. 张三：订单服务 502 了\n2. 李四：先看网关日志"
        asks.collect(self.gateway, self.turn(ask=self.ASK, user_text="[合并转发 2 条]", prompt_text=whole), self.ctx)
        text = self.send_text.call_args.args[2]
        self.assertNotIn("订单服务 502", text)
        (target, shown, chat, message), kwargs = self.enqueue.call_args
        self.assertEqual(shown, text)
        self.assertTrue(kwargs["prompt_content"].startswith(text + "\n\n"), kwargs["prompt_content"])
        self.assertIn("> 1. 张三：订单服务 502 了\n> 2. 李四：先看网关日志", kwargs["prompt_content"])

    def test_the_attachments_of_his_message_reach_the_butlers_model_and_not_the_card(self):
        # W0-3 P1-3: a topic's hand-over left the files behind, and the butler did not even know there were any.
        from covey.core.attachments import ATTACHMENTS_HEADER

        body = "\n".join(f"第 {i} 段：" + "这是一段比较长的原话，" * 6 for i in range(1, 9))
        media = self.state / "topics" / TOPIC / "incoming_media"
        media.mkdir(parents=True)
        image = media / "om_x-1.png"
        image.write_bytes(b"\x89PNG fake")
        prompt = "\n\n".join((body, ATTACHMENTS_HEADER, f"- 图片 1: `{image}`", "请在需要理解图片或文件内容时读取上述本地路径。"))
        asks.collect(self.gateway, self.turn(ask=self.ASK, user_text=body[:40] + "\n附件：图片 1 张", prompt_text=prompt), self.ctx)
        shown = self.send_text.call_args.args[2]
        got = self.enqueue.call_args.kwargs["prompt_content"]
        copy = self.state / "topics" / butler.butler_topic_id(CHAT) / "incoming_media" / "om_x-1.png"
        self.assertFalse(copy.exists())  # Nothing copied: the butler reads the topic's file by its path.
        self.assertIn(f"`{image.resolve()}`", got)
        self.assertIn("图片 1 张", got)
        self.assertTrue(all(f"> 第 {i} 段：" in got for i in range(1, 9)))  # The whole words, line breaks kept.
        self.assertNotIn("incoming_media", shown)  # The card and the history say no path.
        self.assertEqual(self.enqueue.call_args.args[1], shown)

    def test_an_attachment_outside_the_topics_files_is_not_carried(self):
        from covey.core.attachments import ATTACHMENTS_HEADER

        elsewhere = self.state / "elsewhere.png"
        elsewhere.write_bytes(b"x")
        prompt = "\n\n".join(("看这张图", ATTACHMENTS_HEADER, f"- 图片 1: `{elsewhere}`"))
        asks.collect(self.gateway, self.turn(ask=self.ASK, prompt_text=prompt), self.ctx)
        self.assertNotIn(str(elsewhere), self.enqueue.call_args.kwargs["prompt_content"])
        self.assertNotIn("附件", self.enqueue.call_args.kwargs["prompt_content"])

    def test_words_no_more_than_the_message_says_and_a_turn_not_on_his_message_add_nothing(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK, prompt_text="开个专项推进这件事"), self.ctx)
        self.assertEqual(self.enqueue.call_args.kwargs["prompt_content"], self.TEXT)
        self.assertEqual(asks.whole_words({"message_id": "answer-q7", "prompt_text": "用户补充回答：很长的一段"}, "x"), "")

    def test_an_answer_on_the_question_card_is_handed_on_with_the_question_as_its_origin(self):
        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        (questions / "q7.json").write_text(json.dumps({"token": "q7", "topic_id": TOPIC, "chat_id": CHAT,
                                                       "status": "answered", "answer_event": "evt-click"}))
        asks.collect(self.gateway, self.turn("answer-q7", ask=self.ASK, user_text="用户补充回答：\n怎么推进\n交给管家"),
                     self.ctx)
        self.assertIn("你在 T12 说：用户补充回答： 怎么推进 交给管家", self.send_text.call_args.args[2])
        source = self.enqueue.call_args.kwargs["source"]
        self.assertEqual(source["origin"], {"topic": TOPIC, "message_id": "answer-q7", "chat": CHAT, "question": "q7"})
        self.assertEqual(source["level"], "owner")
        self.assertEqual(read_object(asks.record_path(self.state, "answer-q7"))["state"], "sent")

    def test_the_owners_words_come_from_the_topics_history_by_the_message_id(self):
        from covey.core.history_storage import append_history
        from covey.core.topics import topic_file

        history = topic_file(self.state, TOPIC).parent / "history.jsonl"
        append_history(history, "user", "把这个开成专项吧\n附件：", {"message_id": "om_turn1"})
        append_history(history, "assistant", "好，交给管家", {"message_id": "om_turn1"})
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.assertIn("你在 T12 说：把这个开成专项吧", self.send_text.call_args.args[2])

    def test_a_turn_read_twice_and_a_later_turn_with_the_same_words_hand_on_once(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)  # Its checkpoint copied.
        self.assertEqual(self.send_text.call_count, 1)
        self.assertEqual(self.enqueue.call_count, 1)
        self.assertTrue(any("same words" in line for line in self.logs))
        asks.collect(self.gateway, self.turn("om_turn3", ask={"ask": "另开一个话题查 Y"}), self.ctx)
        self.assertEqual(self.send_text.call_count, 2)

    def test_what_is_not_handed_on(self):
        cases = {"om_failed": {"status": "failed"}, "om_unauthorized": {"verified_reply_authorized": False},
                 "main-tok": {}, "om_colleague": {"sender_id": "ou_colleague"}, "answer-q1": {}}
        for key, fields in cases.items():
            asks.collect(self.gateway, self.turn(key, ask=self.ASK, **fields), self.ctx)
        asks.collect(self.gateway, self.turn("om_none"), self.ctx)  # No ask_butler.
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()
        self.send_message.assert_not_called()
        self.assertEqual(sum("butler ask ignored" in line for line in self.logs), 5)

    def test_an_automatic_retrys_ask_is_not_handed_on_and_its_thread_says_so(self):
        asks.collect(self.gateway, self.turn("om_retry", ask=self.ASK, auto_retry=1, retry_of="om_turn0"), self.ctx)
        self.send_text.assert_not_called()
        (profile, chat, text, key), kwargs = self.send_message.call_args
        self.assertIn("这一轮是自动重试", text)
        self.assertEqual(kwargs["reply_to_message_id"], "om_thread")

    def test_no_butler_to_take_it_is_said_in_the_topic_and_a_later_turn_may_hand_it_on(self):
        self.app_for.return_value = None
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.send_text.assert_not_called()
        (profile, chat, text, key), kwargs = self.send_message.call_args
        self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_thread"))
        self.assertIn("没能交给管家：管家现在没有开", text)
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["state"], "no_butler")
        self.app_for.return_value = self.butler_app  # The owner turned the butler on and asked again.
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)
        self.assertEqual(self.send_text.call_count, 1)

    def test_a_message_that_did_not_go_out_is_not_sent_again_and_is_said(self):
        self.send_text.return_value = ""
        for ambiguous, word in ((False, "failed"), (True, "uncertain")):
            with self.subTest(word=word), mock.patch("covey.feishu.transport.last_failure",
                                                     return_value=SimpleNamespace(ambiguous=ambiguous)):
                key = f"om_{word}"
                asks.collect(self.gateway, self.turn(key, ask={"ask": f"开专项 {word}"}), self.ctx)
                asks.collect(self.gateway, self.turn(key, ask={"ask": f"开专项 {word}"}), self.ctx)
                self.assertEqual(read_object(asks.record_path(self.state, key))["state"], word)
        self.assertEqual(self.send_text.call_count, 2)  # Once each, never again.
        self.enqueue.assert_not_called()
        texts = [call.args[2] for call in self.send_message.call_args_list]
        self.assertIn("消息没发出去", texts[0])
        self.assertIn("可能没发出去：私聊里没看到“↪ T12 转给管家”", texts[1])

    def test_a_butler_turn_that_was_not_queued_is_said_and_not_handed_again(self):
        self.enqueue.side_effect = None
        self.enqueue.return_value = None
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["state"], "not_queued")
        self.assertIn("管家的这一轮没排上", self.send_message.call_args.args[2])
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)  # The message is there: not sent twice.
        self.assertEqual(self.send_text.call_count, 1)

    def test_a_butler_turn_whose_queueing_raised_is_said_and_never_left_sent(self):
        # T688: a task runner's enqueue_chat_job raised (任务进程不新建任务); collect swallowed it, the record stayed
        # "sent" with no butler turn and nothing said, and the same words were then taken as handed on for 7 days.
        self.enqueue.side_effect = RuntimeError("任务进程不新建任务")
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        record = read_object(asks.record_path(self.state, "om_turn1"))
        self.assertEqual((record["state"], record["message_id"]), ("not_queued", "om_handed"))
        self.assertNotIn("butler_job", record)
        self.assertIn("管家的这一轮没排上", self.send_message.call_args.args[2])
        self.assertEqual(self.send_message.call_args.kwargs["reply_to_message_id"], "om_thread")
        self.assertTrue(any("butler ask raised" in line and "RuntimeError" in line for line in self.logs))
        asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)  # The message is there: not again.
        self.assertEqual(self.send_text.call_count, 1)

    def test_a_step_that_raised_before_or_in_the_send_is_said_as_what_it_left(self):
        self.app_for.side_effect = OSError("topics unreadable")  # Nothing sent: a later turn may hand it on.
        asks.collect(self.gateway, self.turn("om_a", ask={"ask": "开专项 A"}), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_a"))["state"], "failed")
        self.assertIn("消息没发出去", self.send_message.call_args.args[2])
        self.send_text.assert_not_called()
        self.app_for.side_effect = None
        self.send_text.side_effect = TimeoutError("lark-cli")  # It may have gone: never sent again (rule 1).
        asks.collect(self.gateway, self.turn("om_b", ask={"ask": "开专项 B"}), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_b"))["state"], "uncertain")
        self.assertIn("可能没发出去", self.send_message.call_args.args[2])
        self.send_text.side_effect = None
        asks.collect(self.gateway, self.turn("om_a2", ask={"ask": "开专项 A"}), self.ctx)
        asks.collect(self.gateway, self.turn("om_b2", ask={"ask": "开专项 B"}), self.ctx)
        self.assertEqual([call.args[2].splitlines()[-1] for call in self.send_text.call_args_list[1:]],
                         ["T12 转交说明：开专项 A"])  # A again, B not.
        self.enqueue.assert_called_once()

    def test_a_task_runner_hands_nothing_on_and_its_bridge_does_once(self):
        # T688: a runner's process_reply_job reached collect too, sent "↪ T12 转给管家", could not queue the butler's
        # turn and left the record "sent"; its Bridge then skipped it as handed on.
        self.gateway.runtime.in_runner = True
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()
        self.send_message.assert_not_called()
        self.assertFalse((self.state / asks.FOLDER).exists())
        self.gateway.runtime.in_runner = False  # Its Bridge, once the runner has exited.
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.assertEqual((self.send_text.call_count, self.enqueue.call_count), (1, 1))
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn1"))["butler_job"], "om_handed")

    def test_nothing_at_all_with_the_switch_off(self):
        with mock.patch.dict(os.environ, {projects.ENV: "0"}):
            asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        self.send_text.assert_not_called()
        self.assertFalse((self.state / asks.FOLDER).exists())

    def test_a_later_turn_may_hand_on_the_same_words_after_the_days(self):
        asks.collect(self.gateway, self.turn(ask=self.ASK), self.ctx)
        with mock.patch.object(asks.time, "time", return_value=time.time() + (asks.SAME_DAYS + 1) * 86400):
            asks.collect(self.gateway, self.turn("om_turn2", ask=self.ASK), self.ctx)
        self.assertEqual(self.send_text.call_count, 2)


class BackTest(Case):
    """交回 (T1142): an ask with ``back`` keeps it, the butler's model is told the result goes back by itself, and the
    butler's handover turn finds the asking topic (``back_of``) for the topics it opens or hands work to; its answer is one
    line in the asking topic's thread (``answered``)."""

    ASK = {"ask": "另开一个 Claude Code 只读话题，让 Fable 审这道题还该问哪些问题", "why": "另开话题只有管家能办", "back": True}
    OTHER = "b2" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))

    def handed(self, ask=None):
        """The topic's turn handed on, and the butler's turn on it as the Bridge recorded it: its job key."""
        asks.collect(self.gateway, self.turn(ask=ask or self.ASK), self.ctx)
        _, kwargs = self.enqueue.call_args
        upsert_job_record(self.state, "om_handed", status="running", job_id=8, topic_id=butler.butler_topic_id(CHAT),
                          chat_id=CHAT, message_id="om_handed", turn_source=kwargs["source"])
        return kwargs

    def test_the_ask_keeps_back_and_the_butlers_model_is_told_it_goes_back(self):
        kwargs = self.handed()
        self.assertTrue(read_object(asks.record_path(self.state, "om_turn1"))["back"])
        self.assertIn(asks.BACK_NOTE.format(label="T12"), kwargs["prompt_content"])
        self.assertNotIn("交回 T12", kwargs.get("content", ""))
        self.assertIsNone(asks.wanted({asks.FIELD: {"ask": "x", "back": "yes"}}).get("back"))
        self.assertIn(asks.BACK_RULE, asks.rule())
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.assertNotIn(asks.BACK_RULE, asks.rule())
            self.assertNotIn("Bridge 会把结论交回", asks.butler_prompt("t", "T12", "", back=True))

    def test_the_butlers_handover_turn_finds_the_asking_topic_only_for_an_ask_with_back(self):
        self.handed()
        back = asks.back_of(self.state, "om_handed")
        self.assertEqual((back["topic"], back["chat"], back["message_id"], back["job_key"], back["job_id"]),
                         (TOPIC, CHAT, "om_turn1", "om_turn1", 7))
        self.assertEqual(back["words"], "开个专项推进这件事")
        self.assertEqual(asks.back_of(self.state, "om_turn1"), {})  # Not a handover turn.
        self.assertEqual(asks.back_of(self.state, "om_nothing"), {})

    def test_an_ask_without_back_hands_nothing_back(self):
        self.handed({k: v for k, v in self.ASK.items() if k != "back"})
        self.assertEqual(asks.back_of(self.state, "om_handed"), {})

    def test_the_butlers_topic_start_or_send_links_the_topic_it_opened_or_handed_to(self):
        from covey.app.butler import butler_topics

        self.handed()
        write_topic(self.state, topic_id=self.OTHER, chat_id=CHAT, topic_number=40, title="Fable 审题")
        upsert_job_record(self.state, "om_other", status="done", job_id=3, topic_id=self.OTHER, chat_id=CHAT,
                          message_id="om_other")
        flow = SimpleNamespace(hand_back=mock.Mock(return_value={"collab": {"id": "c"}}))
        env = SimpleNamespace(collab=flow, state_dir=self.state, chat=lambda: CHAT)
        request = SimpleNamespace(job_key="om_handed", args={})
        said = butler_topics.link_back(env, request, self.ctx, self.OTHER, text="只读审一遍")
        self.assertIn("交回 T12", said)
        _, kwargs = flow.hand_back.call_args
        self.assertEqual((kwargs["integrator"], kwargs["helper"], kwargs["text"], kwargs["after"]),
                         (TOPIC, self.OTHER, "只读审一遍", 3))  # Its task that ended before is not the answer.
        self.assertEqual((kwargs["root"]["message_id"], kwargs["root"]["job_id"]), ("om_turn1", 7))
        # The asking topic itself, a call of no handover turn, and 协作 off (no feature): nothing linked.
        flow.hand_back.reset_mock()
        self.assertEqual(butler_topics.link_back(env, request, self.ctx, TOPIC, text="x"), "")
        self.assertEqual(butler_topics.link_back(env, SimpleNamespace(job_key="om_turn1", args={}), self.ctx,
                                                 self.OTHER, text="x"), "")
        self.assertEqual(butler_topics.link_back(SimpleNamespace(collab=None, state_dir=self.state), request, self.ctx,
                                                 self.OTHER, text="x"), "")
        flow.hand_back.assert_not_called()
        self.assertEqual(butler_topics.joined("已开 T40：直接开工", "它做完会交回"), "已开 T40：直接开工。它做完会交回。")
        self.assertEqual(butler_topics.joined("已转给 T40。", ""), "已转给 T40。")

    def test_the_butlers_answer_is_one_line_in_the_asking_topics_thread(self):
        self.handed()
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="迁移订单库", root_id="om_root12")
        upsert_job_record(self.state, "om_handed", status="done", verified_reply_authorized=True)
        job = SimpleNamespace(message_id="om_handed", job_id=8)
        with mock.patch.object(asks, "saved_reply", return_value="放到 T40「Fable 审题」里用 Claude Code 只读审。"):
            asks.answered(self.gateway, job, self.ctx)
            (profile, chat, text, key), kwargs = self.send_message.call_args
            self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_root12"))
            self.assertEqual(text, "↩ 管家回复（T12 转的事）：放到 T40「Fable 审题」里用 Claude Code 只读审。")
            # Not the butler's handover turn, or not done: nothing.
            self.send_message.reset_mock()
            asks.answered(self.gateway, SimpleNamespace(message_id="om_turn1", job_id=7), self.ctx)
            source = find_job_record(self.state, "om_handed")["turn_source"]
            upsert_job_record(self.state, "om_handed2", status="failed", job_id=9, topic_id=butler.butler_topic_id(CHAT),
                              chat_id=CHAT, message_id="om_handed2", turn_source=source)
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed2", job_id=9), self.ctx)
            self.send_message.assert_not_called()


class TaskRunnerTest(ButlerUnifiedCase):
    """T688 through the Bridge's own parts: a topic's turn that wrote ask_butler ran in a task runner (its
    process_reply_job reaches the turn's end as a turn run in the Bridge does, runtime.detached() being False there);
    then its Bridge ends it once the runner has exited (app/turns/detached.py after_job, as finish_detached calls it)."""

    TOPIC = "c3" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {projects.ENV: "1"}))
        self.app.runtime.access.remember_owner_chat(MAIN_CHAT)
        self.app.messenger.send_text = mock.Mock(return_value="om_handed")
        write_topic(self.state, topic_id=self.TOPIC, chat_id=MAIN_CHAT, harness_id="claude", binding_revision=1,
                    topic_number=12, title="迁移订单库", workspace_locked=True)
        checkpoint = self.state / "om_turn.cp.json"
        checkpoint.write_text(json.dumps({asks.FIELD: HandOnTest.ASK}, ensure_ascii=False))
        upsert_job_record(self.state, "om_turn", status="done", verified_reply_authorized=True, job_id=7,
                          topic_id=self.TOPIC, chat_id=MAIN_CHAT, message_id="om_turn", sender_id="owner",
                          user_text="开个专项推进这件事", checkpoint_path=str(checkpoint), backend="claude")
        self.job = BridgeReplyJob(job_id=7, user_text="开个专项推进这件事", chat_id=MAIN_CHAT, message_id="om_turn",
                                  timeout=60, topic_id=self.TOPIC, sender_id="owner",
                                  history_path=topic_file(self.state, self.TOPIC).parent / "history.jsonl")
        self.job.harness_id = "claude"

    def run_turn(self, runner):
        """The job's process_reply_job, its turn already ended (done, the checkpoint written): ``runner`` is the
        runtime's link to its Bridge, None in the Bridge itself."""
        self.app.runtime.runner = runner
        try:
            with mock.patch("covey.app.turns.job_dispatch.check_or_raise"), \
                    mock.patch.object(BridgeApp, "process_reply_job", autospec=True) as turn:
                self.app.process_reply_job(self.job, self.ctx)
            turn.assert_called_once()
        finally:
            self.app.runtime.runner = None

    def test_the_runner_hands_nothing_on_and_leaves_no_queued_job_and_its_bridge_hands_it_on_once(self):
        self.run_turn(object())
        # Live on 2026-11-23 (T682's turn #6205): "↪ T682 转给管家" went out from the runner, its job #1 (the runner's
        # own count) was recorded queued and refused, the record said "sent", and the next deploy waited on job #1.
        self.app.messenger.send_text.assert_not_called()
        self.assertEqual(read_object(asks.record_path(self.state, "om_turn")), {})
        self.assertIsNone(find_job_record(self.state, "om_handed"))
        self.assertEqual(detached.restart_blockers(self.state), [])
        self.assertEqual(self.butler_jobs(), [])
        detached.after_job(self.app, self.app.apps["claude"], self.job, self.ctx)  # finish_detached's, in the Bridge.
        (profile, chat, text, key), _ = self.app.messenger.send_text.call_args
        self.assertEqual((chat, text.splitlines()[0]), (MAIN_CHAT, "↪ T12 转给管家"))
        (butler_job,) = self.butler_jobs()
        self.assertEqual((butler_job.message_id, butler_job.topic_id), ("om_handed", MAIN_BUTLER))
        self.assertEqual(turn_source.kind(butler_job), turn_source.HANDOVER)
        self.assertEqual(find_job_record(self.state, "om_handed")["status"], "queued")
        record = read_object(asks.record_path(self.state, "om_turn"))
        self.assertEqual((record["state"], record["butler_job"]), ("sent", "om_handed"))
        detached.after_job(self.app, self.app.apps["claude"], self.job, self.ctx)  # Read twice: handed on once.
        self.assertEqual((self.app.messenger.send_text.call_count, len(self.butler_jobs())), (1, 1))

    def test_a_turn_run_in_the_bridge_itself_is_handed_on_at_its_end_as_before(self):
        self.run_turn(None)  # No task runners (a test app): process_reply_job ends the turn here.
        self.assertEqual(self.app.messenger.send_text.call_count, 1)
        self.assertEqual([job.message_id for job in self.butler_jobs()], ["om_handed"])


class LeadHandOnTest(Case):
    """Project lead hand-on to the butler: allowed in owner-direct turns via project_ask_butler, header
    '↪ 专项「名称」负责人 转给管家', lossless full words/quotes/forwards/attachments, anti-bounce note, phase-1
    no back_of, and Feishu + Web receipt via answered() without waking the lead."""

    PID = "a1b2c3d4e5f6"
    ASK = {"ask": "另开新专项「报表升级」，把月报和周报统一重构", "why": "超出本专项范围，需要另开新专项"}

    def setUp(self):
        super().setUp()
        self.lead = projects.lead_topic_id(CHAT, self.PID)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移订单库", goal="迁订单库",
                                                        project_id=self.PID, now=time.time()))
        projects.update_card(self.state, self.PID, message_id="om_project_card")
        write_topic(self.state, topic_id=self.lead, chat_id=CHAT, root_id="", thread_id="",
                    project=projects.project_field(self.PID, projects.LEAD))

    def lead_turn(self, key="om_lead1", ask=None, **fields):
        checkpoint = self.state / f"{key}.cp.json"
        checkpoint.write_text(json.dumps({"phase": "完成", **({asks.FIELD: ask} if ask is not None else {})}, ensure_ascii=False))
        upsert_job_record(self.state, key, **{"status": "done", "verified_reply_authorized": True, "job_id": 11,
                                              "topic_id": self.lead, "chat_id": CHAT, "message_id": key, "sender_id": OWNER,
                                              "user_text": "顺便另开一个报表升级专项", "checkpoint_path": str(checkpoint), **fields})
        return SimpleNamespace(message_id=key, job_id=11, topic_id=self.lead, chat_id=CHAT)

    def test_lead_is_allowed_in_topic_ok_but_never_offered_checkpoint_rule(self):
        from covey.core import butler_tracks

        owner_job = {"message_id": "om_l1", "chat_id": CHAT, "sender_id": OWNER, "topic_id": self.lead}
        self.assertTrue(asks.topic_ok(self.state, self.lead, CHAT, self.access))
        self.assertFalse(asks.offered(self.access, self.state, owner_job))  # Leads use Bridge tool, not checkpoint rules.
        self.assertFalse(asks.topic_ok(self.state, butler.butler_topic_id(CHAT), CHAT, self.access))
        self.assertFalse(asks.topic_ok(self.state, butler_tracks.track_topic_id(CHAT, 1), CHAT, self.access))
        write_topic(self.state, topic_id="d4" * 16, chat_id=CHAT, proxy={"contact": "colleague"})
        self.assertFalse(asks.topic_ok(self.state, "d4" * 16, CHAT, self.access))

    def test_lead_handover_uses_lead_header_carries_full_context_and_adds_anti_bounce_note(self):
        from covey.app.butler import butler_topics
        from covey.core.attachments import ATTACHMENTS_HEADER

        media = self.state / "topics" / self.lead / "incoming_media"
        media.mkdir(parents=True)
        image = media / "om_lead1-1.png"
        image.write_bytes(b"\x89PNG fake")
        whole = ("引用的消息：月报接口老超时\n\n合并转发消息，共 2 条记录。\n\n1. 王五：报表要重构\n2. 赵六：另立项目\n\n"
                 + "\n".join((ATTACHMENTS_HEADER, f"- 图片 1: `{image}`", "请在需要理解图片或文件内容时读取上述本地路径。")))
        ask = {**self.ASK, "background": "财务报表独立仓库在 reports-svc"}
        asks.collect(self.gateway, self.lead_turn("om_lead1", ask=ask, user_text="顺便另开报表专项\n附件：图片 1 张",
                                                  prompt_text=whole), self.ctx)
        (_, chat, text, _), _ = self.send_text.call_args
        self.assertEqual(chat, CHAT)
        self.assertEqual(text.splitlines()[0], "↪ 专项「迁移订单库」负责人 转给管家")
        self.assertIn("你在 专项「迁移订单库」负责人 说：顺便另开报表专项", text)
        self.assertIn("专项「迁移订单库」负责人 转交说明：另开新专项「报表升级」", text)
        self.assertNotIn("incoming_media", text)
        self.assertEqual(butler_topics.handover_words(text), "顺便另开报表专项")
        _, kwargs = self.enqueue.call_args
        prompt = kwargs["prompt_content"]
        self.assertIn("1. 王五：报表要重构", prompt)
        self.assertIn("引用的消息：月报接口老超时", prompt)
        self.assertIn(f"`{image.resolve()}`", prompt)
        self.assertIn("财务报表独立仓库在 reports-svc", prompt)
        self.assertIn("来源专项：「迁移订单库」", prompt)
        self.assertIn(self.PID, prompt)
        self.assertIn("不要用 project_send 弹回「迁移订单库」", prompt)
        self.assertNotIn("Bridge 会把结论交回", prompt)
        self.assertEqual(kwargs["source"]["origin"],
                         {"topic": self.lead, "message_id": "om_lead1", "chat": CHAT})
        self.assertEqual(kwargs["handoff"]["by"], "lead")
        self.assertEqual(kwargs["handoff"]["project_id"], self.PID)
        saved = read_object(asks.record_path(self.state, "om_lead1"))
        self.assertEqual((saved["state"], saved["from_lead"], saved["project_id"], saved["project_name"]),
                         ("sent", True, self.PID, "迁移订单库"))
        self.assertIn("↪ 专项「名称」负责人 转给管家", prompts.ASKED_RULE)
        self.assertIn("不要用 project_send 弹回来源专项", prompts.ASKED_RULE)

    def test_lead_talk_card_and_question_answer_pass_direct_and_carry_whole_words(self):
        talk_src = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER,
                                    origin={"message_id": "om_card_src"}, via="card")
        asks.collect(self.gateway, self.lead_turn(
            "talk-card1", ask=self.ASK, turn_source=talk_src,
            user_text="另建周期任务", prompt_text="另建周期任务\n\n详细要求：每个工作日 09:00 汇总报错并检查队列",
        ), self.ctx)
        self.assertEqual(self.send_text.call_count, 1)
        self.assertIn("每个工作日 09:00 汇总报错", self.enqueue.call_args.kwargs["prompt_content"])

        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        (questions / "qlead1.json").write_text(json.dumps({
            "token": "qlead1", "topic_id": self.lead, "chat_id": CHAT, "status": "answered", "answer_event": "evt-1",
        }))
        asks.collect(self.gateway, self.lead_turn(
            "answer-qlead1", ask={"ask": "另开独立话题调研监控", "why": "独立需求"},
            user_text="用户补充回答：\n顺便另开一个监控调研话题",
        ), self.ctx)
        self.assertEqual(self.send_text.call_count, 2)
        self.assertEqual(self.enqueue.call_args.kwargs["source"]["origin"]["question"], "qlead1")

    def test_lead_non_direct_turns_are_rejected_and_retry_notifies_project_card_thread(self):
        wake_src = turn_source.make(turn_source.WAKE, asserted_by="bridge", origin={"project": self.PID})
        relay_src = turn_source.make(turn_source.RELAY, asserted_by="butler", origin={"message_id": "om_orig"})
        for key, fields in (
            (projects.wake_id(self.PID, 1), {"turn_source": wake_src}),
            ("main-req1", {"turn_source": relay_src}),
            ("revisit-lead-1", {}),
            ("om_other_user", {"sender_id": "ou_colleague"}),
        ):
            asks.collect(self.gateway, self.lead_turn(key, ask=self.ASK, **fields), self.ctx)
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()

        with mock.patch.object(asks, "context_for_job", return_value=SimpleNamespace(profile="prof", reply_to_message_id="")):
            asks.collect(self.gateway, self.lead_turn("om_lead_retry", ask=self.ASK, auto_retry=1, retry_of="om_lead0"), self.ctx)
        self.send_text.assert_not_called()
        (_, chat, text, _), kwargs = self.send_message.call_args
        self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_project_card"))
        self.assertIn("自动重试", text)

    def test_lead_phase_one_ignores_back_and_blocks_back_of(self):
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}):
            asks.collect(self.gateway, self.lead_turn("om_lead_back", ask={**self.ASK, "back": True}), self.ctx)
            _, kwargs = self.enqueue.call_args
            self.assertNotIn("Bridge 会把结论交回", kwargs["prompt_content"])
            saved = read_object(asks.record_path(self.state, "om_lead_back"))
            self.assertNotIn("back", saved)
            upsert_job_record(self.state, "om_handed", status="running", job_id=12, topic_id=butler.butler_topic_id(CHAT),
                              chat_id=CHAT, message_id="om_handed", turn_source=kwargs["source"])
            self.assertEqual(asks.back_of(self.state, "om_handed"), {})
            # Even if a record on disk has back=True, back_of refuses lead topics.
            asks.write_json(asks.record_path(self.state, "om_lead_back"), {**saved, "back": True})
            self.assertEqual(asks.back_of(self.state, "om_handed"), {})

    def test_answered_writes_receipt_to_lead_card_thread_and_web_without_waking_lead(self):
        from covey.app.project import project_lead as lead_mod
        from covey.app.web import web_collect

        asks.collect(self.gateway, self.lead_turn("om_lead_ans", ask=self.ASK), self.ctx)
        _, kwargs = self.enqueue.call_args
        upsert_job_record(self.state, "om_handed", status="done", verified_reply_authorized=True, job_id=12,
                          topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT, message_id="om_handed",
                          turn_source=kwargs["source"])
        sent_callbacks = []

        def fake_send(*args, **kw):
            cb = kw.get("on_sent")
            if cb is not None:
                cb("om_receipt_1")
                sent_callbacks.append("om_receipt_1")
            return "om_receipt_1"

        self.send_message.side_effect = fake_send
        with mock.patch.object(asks, "saved_reply", return_value="已另开专项「报表升级」并由负责人推进。"):
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed", job_id=12), self.ctx)

        (_, chat, text, _), kw = self.send_message.call_args
        self.assertEqual((chat, kw["reply_to_message_id"]), (CHAT, "om_project_card"))
        self.assertEqual(text, "↩ 管家回复（专项「迁移订单库」负责人 转的事）：已另开专项「报表升级」并由负责人推进。")
        self.assertEqual(sent_callbacks, ["om_receipt_1"])
        self.assertEqual(message_topic(self.state, CHAT, "om_receipt_1"), self.lead)
        # Must not write to project inbox or lead history.jsonl (zero re-wake / re-handover).
        self.assertEqual(lead_mod.inbox_items(self.state, self.PID), [])
        self.assertFalse((topic_file(self.state, self.lead).parent / "history.jsonl").exists())
        saved = read_object(asks.record_path(self.state, "om_lead_ans"))
        self.assertEqual(saved["answered_line"], text)
        self.assertGreater(saved["answered_at"], 0)
        # Web workbench lead timeline surfaces the receipt as a read-only event entry.
        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        collector.look_inputs(self.state, CHAT)
        entries = collector.lead_entries(self.state, self.lead, projects.read_record(self.state, self.PID), [], [], {})
        self.assertTrue(any(data["role"] == "event" and data["body"] == text for _, data, _ in entries))

        # A reply's lines stay lines (T1507): its list was put on one line, "修复。 - 刚上线的… - 已把…".
        self.send_message.reset_mock()
        asks.write_json(asks.record_path(self.state, "om_lead_ans"), {**saved, "lifecycle": "running"})
        reply = "已交给手机端专项紧急排查修复。\n\n- 刚上线的改动（T40）都在这个专项里。\n  - 同一位负责人统筹\n- 已把两处问题一并交过去。"
        with mock.patch.object(asks, "saved_reply", return_value=reply):
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed", job_id=12), self.ctx)
        (_, _, text, _), _ = self.send_message.call_args
        self.assertEqual(text, "↩ 管家回复（专项「迁移订单库」负责人 转的事）：" + reply)
        self.assertEqual(asks.receipt_text("一" * 400), "一" * (asks.ANSWERED_CHARS - 1) + "…")

        # Without a Feishu card message yet, answered() still records for Web and skips Feishu send cleanly.
        self.send_message.reset_mock()
        projects.update(self.state, self.PID, lambda rec: rec.pop("card", None))
        with mock.patch.object(asks, "saved_reply", return_value="已建好周期任务。"):
            asks.answered(self.gateway, SimpleNamespace(message_id="om_handed", job_id=12), self.ctx)
        self.send_message.assert_not_called()
        self.assertIn("已建好周期任务", read_object(asks.record_path(self.state, "om_lead_ans"))["answered_line"])


class MemberAskRoutingTest(Case):
    """Root cause 1: active project member topics route in-project collaboration directly to their project lead
    via ``ask_lead`` (preserving full words, attachments, and ``back`` hand-back) instead of bypassing to the butler."""

    PID = "f1e2d3c4b5a6"
    OTHER = "e5" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))
        self.lead = projects.lead_topic_id(CHAT, self.PID)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="退出唤醒重构", goal="重构长任务唤醒",
                                                        project_id=self.PID, now=time.time()))
        write_topic(self.state, topic_id=self.lead, chat_id=CHAT, root_id="", thread_id="",
                    project=projects.project_field(self.PID, projects.LEAD))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="设计方案", root_id="om_root12",
                    project=projects.project_field(self.PID, projects.MEMBER))
        projects.add_member(self.state, self.PID, TOPIC)

    def test_active_member_topic_gets_ask_lead_and_narrowed_ask_butler_rules(self):
        from covey.app.turns.runs import Runs
        from covey.core import checkpoint

        runs = SimpleNamespace(runtime=SimpleNamespace(access=self.access))
        ctx = SimpleNamespace(state_dir=self.state, topic_id=TOPIC)
        job = SimpleNamespace(topic_id=TOPIC, chat_id=CHAT, message_id="om_1", sender_id=OWNER)
        note = Runs._ask_note(runs, ctx, job)
        self.assertIn("ask_lead", note)
        self.assertIn("要本专项负责人办的事", note)
        self.assertIn("只限跨出本专项", note)
        self.assertNotIn("ask_butler 里再加", note)
        self.assertIn("ask_lead", checkpoint.SECOND_LOOK_RULE)

        # Paused project member falls back to ordinary topic rule.
        projects.update(self.state, self.PID, lambda d: d.update(state=projects.PAUSED, state_reason=projects.OWNER_STOP))
        self.assertEqual(asks.member_project(self.state, TOPIC, CHAT), {})
        ordinary = Runs._ask_note(runs, ctx, job)
        self.assertEqual(ordinary, "\n\n" + asks.rule())
        self.assertNotIn("ask_lead", ordinary)

    def test_member_ask_lead_routes_to_inbox_wakes_lead_passes_basis_and_links_back(self):
        from covey.app.butler import butler_topics, config_basis
        from covey.app.collab import collab_flow
        from covey.app.project import member_asks, project_lead, project_loop
        from covey.app.web import web_collect
        from covey.core import butler_opened
        from covey.core.attachments import ATTACHMENTS_HEADER

        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        (questions / "qmem1.json").write_text(json.dumps({
            "token": "qmem1", "topic_id": TOPIC, "chat_id": CHAT, "status": "answered", "answer_event": "web-op1",
        }))
        media = self.state / "topics" / TOPIC / "incoming_media"
        media.mkdir(parents=True)
        img = media / "arch.png"
        img.write_bytes(b"\x89PNG fake")
        skipped_answer = (
            "用户补充回答：\n"
            + "\n".join(f"设计细节问题 {i}：" + "这是很长的题面说明" * 6 + "\n用户选择不回答此题（不表示同意或授权）" for i in range(1, 4))
            + "\n\n用户补充说明（没有回答上面的问题，不表示同意或授权）：\n"
            + "请从第一性原理重新审视，同时你可以拿一个 Opus 5.5 帮你一起看一下"
        )
        prompt = "\n\n".join((skipped_answer, ATTACHMENTS_HEADER, f"- 图片 1: `{img}`"))
        ask_lead = {
            "ask": "请另开一个只读话题从第一性原理独立审视方案并交回",
            "why": "同专项内需要换模型独立审视",
            "background": "重点核对 revisit 与 device 边界",
            "back": True,
        }
        cp = self.state / "answer-qmem1.cp.json"
        cp.write_text(json.dumps({"phase": "等待审视", asks.LEAD_FIELD: ask_lead}, ensure_ascii=False))
        upsert_job_record(
            self.state, "answer-qmem1", status="done", verified_reply_authorized=True, job_id=21,
            topic_id=TOPIC, chat_id=CHAT, message_id="answer-qmem1", sender_id=OWNER,
            user_text=skipped_answer, prompt_text=prompt, checkpoint_path=str(cp),
        )
        job = SimpleNamespace(message_id="answer-qmem1", job_id=21, topic_id=TOPIC, chat_id=CHAT)

        self.assertTrue(member_asks.collect(self.gateway, job, self.ctx))
        asks.collect(self.gateway, job, self.ctx)  # Must not also hand to butler.
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()
        self.assertIn("已交给本专项「退出唤醒重构」负责人处理", self.send_message.call_args.args[2])

        saved = read_object(asks.lead_record_path(self.state, "answer-qmem1"))
        self.assertEqual((saved["target"], saved["project_id"], saved["back"], saved["lifecycle"]),
                         (asks.TARGET_LEAD, self.PID, True, "queued"))
        self.assertIn("Opus 5.5", saved["owner_words"])
        self.assertTrue(Path(saved["full_text_file"]).is_file())
        self.assertEqual(len(saved["attachments"]), 1)

        # Project loop wakes immediately even with COVEY_PROJECT_AUTOWAKE=0 and zero settling delay.
        pending = project_loop.unread(self.state, self.PID)
        self.assertEqual([item["kind"] for item in pending], ["member_ask"])
        with mock.patch.dict(os.environ, {"COVEY_PROJECT_AUTOWAKE": "0"}):
            self.assertTrue(project_loop.autowake_due(pending))
        self.assertFalse(project_loop.settling(pending, time.time()))
        self.assertFalse(project_loop.gathering(self.state, projects.read_record(self.state, self.PID), pending, time.time()))

        # Lead wakes up, takes the member_ask receipt, passes config_basis, carries words/attachments, and links back.
        lead_key = projects.wake_id(self.PID, 1)
        upsert_job_record(
            self.state, lead_key, status="running", job_id=22, topic_id=self.lead, chat_id=CHAT,
            message_id=lead_key, turn_source=turn_source.make(turn_source.WAKE, asserted_by="bridge", origin={}),
        )
        pack = project_lead.state_pack(self.state, projects.read_record(self.state, self.PID), lead_key, full=True)
        self.assertIn("member_ask（T12）", pack)
        self.assertIn("重点核对 revisit 与 device 边界", pack)
        self.assertIn("Bridge 会自动把结论交回 T12", pack)

        shown, why = config_basis.check(self.state, lead_key, "拿一个 Opus 5.5 帮你一起看一下", project_id=self.PID)
        self.assertEqual(why, "")
        self.assertIn("Opus 5.5", shown)
        # Agent-written ask text not spoken by the owner is still refused.
        _, bad_why = config_basis.check(self.state, lead_key, "重点核对 revisit 与 device 边界", project_id=self.PID)
        self.assertIn("没找到", bad_why)

        heard = butler_topics.lead_heard(self.state, lead_key)
        self.assertIn("Opus 5.5", heard.model_words)
        atts, roots, _, _ = butler_topics._lead_turn_attachments(self.state, lead_key)
        self.assertEqual([Path(item.path).name for item in atts], ["arch.png"])
        self.assertTrue(any(TOPIC in str(r) for r in roots))

        back = asks.back_of(self.state, lead_key)
        self.assertEqual((back["topic"], back["via"], back["job_key"]), (TOPIC, asks.TARGET_LEAD, "answer-qmem1"))
        write_topic(self.state, topic_id=self.OTHER, chat_id=CHAT, topic_number=40, title="第一性原理独立审视")
        flow = SimpleNamespace(hand_back=mock.Mock(return_value={"collab": {"id": "c1"}}))
        env = SimpleNamespace(collab=flow, state_dir=self.state, chat=lambda: CHAT)
        said = butler_topics.link_back(env, SimpleNamespace(job_key=lead_key, args={}), self.ctx, self.OTHER, text="只读审视")
        self.assertIn("交回 T12", said)
        self.assertEqual(flow.hand_back.call_args.kwargs["via"], asks.TARGET_LEAD)

        # Collab continuation prompt uses lead-specific heading when hand_back_via == "lead".
        cf = collab_flow.Collaboration.__new__(collab_flow.Collaboration)
        msg = cf.reply_message_text(
            {"id": "c12345678", "hand_back": True, "hand_back_via": "lead",
             "root": {"job_id": 21, "words": "请从第一性原理重新审视"},
             "integrator": {"key": TOPIC, "project": self.PID},
             "helpers": [{"key": self.OTHER, "label": "T40"}],
             "asks": [{"id": "a1", "to": self.OTHER, "number": 1, "mode": "topic", "state": "replied",
                       "reply": {"text": "建议简化抽象"}, "evidence": {"level": "direct", "job_id": 23}}]},
            {"asks": ["a1"]},
        )
        self.assertIn("交给本专项负责人、请同专项别的话题去做的事", msg)

        # Lead finishes done after opening T40 -> status receipt posted to T12 thread & web timeline without new inbox item.
        req = SimpleNamespace(id="req-open-40")
        butler_opened.save(
            butler_opened.record_path(self.state, req),
            {"request": req.id, "job_key": lead_key, "chat_id": CHAT, "topic_id": self.OTHER, "title": "第一性原理独立审视",
             "plan": {"harness": "claude"}, "answer": {"ok": True, "data": {"label": "T40", "topic_id": self.OTHER}}, "at": time.time()},
        )
        upsert_job_record(self.state, lead_key, status="done", verified_reply_authorized=True)
        self.send_message.reset_mock()
        inbox_before = len(project_lead.inbox_items(self.state, self.PID))
        member_asks.answered(self.gateway, SimpleNamespace(message_id=lead_key, job_id=22), self.ctx)
        self.assertEqual(len(project_lead.inbox_items(self.state, self.PID)), inbox_before)
        (_, chat, text, _), kwargs = self.send_message.call_args
        self.assertEqual((chat, kwargs["reply_to_message_id"]), (CHAT, "om_root12"))
        self.assertIn("专项「退出唤醒重构」负责人已处理（T12 转的事）：已开 T40「第一性原理独立审视」，做完会自动交回这里", text)
        after = read_object(asks.lead_record_path(self.state, "answer-qmem1"))
        self.assertEqual(after["lifecycle"], "done")
        self.assertEqual(after["opened_topics"][0]["label"], "T40")
        rows = web_collect.ask_answers_by_topic(list((self.state / asks.FOLDER).glob("*.json")))
        self.assertTrue(any("已开 T40" in line for _, line in rows.get(TOPIC, ())))

    def test_in_project_ask_butler_with_back_redirects_to_lead_and_out_of_project_goes_to_butler(self):
        from covey.app.project import member_asks, project_lead

        # Legacy/resumed session writes ask_butler(back=True) for in-project review -> redirected to lead.
        in_proj_ask = {"ask": "另开一个 Opus 5.5 只读话题独立审视设计并交回", "why": "换模型审视", "back": True}
        j1 = self.turn("om_redirect", ask=in_proj_ask, user_text="拿一个 Opus 5.5 一起看一下")
        self.assertTrue(member_asks.collect(self.gateway, j1, self.ctx))
        asks.collect(self.gateway, j1, self.ctx)
        self.send_text.assert_not_called()
        self.assertEqual(read_object(asks.lead_record_path(self.state, "om_redirect"))["target"], asks.TARGET_LEAD)
        self.assertEqual(len(project_lead.inbox_items(self.state, self.PID)), 1)

        # Out-of-project butler-only request (open a new project) still goes to butler and tags member_project_id.
        out_ask = {"ask": "另开一个新专项做监控告警升级", "why": "属于本专项外的新专项"}
        j2 = self.turn("om_out_proj", ask=out_ask, user_text="顺便另开一个新专项做监控告警升级")
        self.assertFalse(member_asks.collect(self.gateway, j2, self.ctx))
        asks.collect(self.gateway, j2, self.ctx)
        self.send_text.assert_called_once()
        saved = read_object(asks.record_path(self.state, "om_out_proj"))
        self.assertEqual((saved["target"], saved["member_project_id"], saved["lifecycle"]),
                         (asks.TARGET_BUTLER, self.PID, "queued"))

    def test_lead_member_ask_continuation_waiting_and_failure_sync(self):
        from covey.app.butler import config_basis
        from covey.app.project import member_asks, project_lead

        cp = self.state / "om_mwait.cp.json"
        cp.write_text(json.dumps({asks.LEAD_FIELD: {
            "ask": "开 Opus 5.5 话题独立审视并交回", "why": "换模型审视", "back": True,
        }}, ensure_ascii=False))
        upsert_job_record(
            self.state, "om_mwait", status="done", verified_reply_authorized=True, job_id=71,
            topic_id=TOPIC, chat_id=CHAT, message_id="om_mwait", sender_id=OWNER,
            user_text="请用 Opus 5.5 独立审一下再交回", checkpoint_path=str(cp),
        )
        self.assertTrue(member_asks.collect(
            self.gateway, SimpleNamespace(message_id="om_mwait", job_id=71, topic_id=TOPIC, chat_id=CHAT), self.ctx,
        ))
        lead_key = projects.wake_id(self.PID, 2)
        upsert_job_record(
            self.state, lead_key, status="waiting_user", job_id=72, topic_id=self.lead, chat_id=CHAT,
            message_id=lead_key, turn_source=turn_source.make(turn_source.WAKE, asserted_by="bridge", origin={}),
        )
        project_lead.take_receipts(self.state, self.PID, lead_key)
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "qlm1.json").write_text(json.dumps({
            "token": "qlm1", "topic_id": self.lead, "chat_id": CHAT, "job_key": lead_key,
            "status": "pending", "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认审视范围", "question": "审哪些模块？"}],
        }, ensure_ascii=False))
        self.send_message.reset_mock()
        member_asks.answered(self.gateway, SimpleNamespace(message_id=lead_key, job_id=72), self.ctx)
        self.assertIn("⏳ 专项「退出唤醒重构」负责人正在等你确认（T12 转的事）：确认审视范围",
                      self.send_message.call_args.args[2])

        # User answers lead card -> continuation preserves back_of(via="lead") and config_basis!
        (qdir / "qlm1.json").write_text(json.dumps({
            "token": "qlm1", "topic_id": self.lead, "chat_id": CHAT, "job_key": lead_key,
            "status": "answered", "answer_event": "evt-lm1", "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认审视范围", "question": "审哪些模块？"}],
        }, ensure_ascii=False))
        upsert_job_record(self.state, lead_key, status="continued", resumed_by="answer-qlm1")
        upsert_job_record(
            self.state, "answer-qlm1", status="running", job_id=73, topic_id=self.lead, chat_id=CHAT,
            message_id="answer-qlm1", user_text="用户补充回答：\n审哪些模块？\n全部模块",
            turn_source=turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER,
                                         origin={"question": "qlm1"}, via="card"),
        )
        back = asks.back_of(self.state, "answer-qlm1")
        self.assertEqual((back["topic"], back["via"], back["job_key"]), (TOPIC, asks.TARGET_LEAD, "om_mwait"))
        self.assertEqual(config_basis.check(self.state, "answer-qlm1", "请用 Opus 5.5 独立审", project_id=self.PID)[1], "")

        # Terminal failure on lead continuation syncs a single readable failure notice without leaking status_message.
        upsert_job_record(self.state, "answer-qlm1", status="failed", status_message="task runner failed internally")
        self.send_message.reset_mock()
        member_asks.answered(self.gateway, SimpleNamespace(message_id="answer-qlm1", job_id=73), self.ctx)
        self.send_message.assert_called_once()
        fail_notice = self.send_message.call_args.args[2]
        self.assertIn("⚠️ 专项「退出唤醒重构」负责人处理未完成（T12 转的事）：负责人那边这件事没做完", fail_notice)
        self.assertNotIn("task runner failed internally", fail_notice)
        self.assertEqual(read_object(asks.lead_record_path(self.state, "om_mwait"))["lifecycle"], "failed")

    def test_same_turn_ask_lead_and_cross_project_ask_butler_both_deliver_without_collision(self):
        from covey.app.project import member_asks, project_lead

        cp = self.state / "om_both.cp.json"
        cp.write_text(json.dumps({
            "phase": "完成",
            asks.LEAD_FIELD: {"ask": "换 Opus 审一下设计并交回", "why": "同专项换模型审视", "background": "看锁边界", "back": True},
            asks.FIELD: {"ask": "另开一个新专项做监控告警升级", "why": "属于本专项外"},
        }, ensure_ascii=False))
        upsert_job_record(
            self.state, "om_both", status="done", verified_reply_authorized=True, job_id=81,
            topic_id=TOPIC, chat_id=CHAT, message_id="om_both", sender_id=OWNER,
            user_text="先用 Opus 审一下并交回，顺便另开一个新专项做监控告警升级", checkpoint_path=str(cp),
        )
        job = SimpleNamespace(message_id="om_both", job_id=81, topic_id=TOPIC, chat_id=CHAT)
        self.assertTrue(member_asks.collect(self.gateway, job, self.ctx))
        asks.collect(self.gateway, job, self.ctx)

        self.send_text.assert_called_once()
        self.enqueue.assert_called_once()
        self.assertEqual(len(project_lead.inbox_items(self.state, self.PID)), 1)
        lead_rec = read_object(asks.lead_record_path(self.state, "om_both"))
        butler_rec = read_object(asks.record_path(self.state, "om_both"))
        self.assertEqual((lead_rec["target"], lead_rec["state"], lead_rec["back"]), (asks.TARGET_LEAD, "sent", True))
        self.assertEqual((butler_rec["target"], butler_rec["state"], butler_rec["member_project_id"]),
                         (asks.TARGET_BUTLER, "sent", self.PID))

        lead_key = projects.wake_id(self.PID, 3)
        upsert_job_record(self.state, lead_key, status="running", job_id=82, topic_id=self.lead, chat_id=CHAT,
                          message_id=lead_key)
        pack = project_lead.state_pack(self.state, projects.read_record(self.state, self.PID), lead_key, full=True)
        self.assertIn("看锁边界", pack)
        self.assertIn("本专项近期的转交管家记录", pack)
        self.assertIn("另开一个新专项做监控告警升级", pack)

    def test_copied_redirected_ask_butler_in_later_turn_does_not_leak_to_butler(self):
        from covey.app.project import member_asks, project_lead

        ask = {"ask": "另开一个 Opus 5.5 只读话题独立审视设计并交回", "why": "换模型审视", "back": True}
        j1 = self.turn("om_dup1", ask=ask, user_text="拿一个 Opus 5.5 帮我审一下")
        self.assertTrue(member_asks.collect(self.gateway, j1, self.ctx))
        asks.collect(self.gateway, j1, self.ctx)
        self.send_text.assert_not_called()
        self.assertEqual(len(project_lead.inbox_items(self.state, self.PID)), 1)

        # Next user turn copies the same redirected ask_butler in checkpoint: stays on lead dedup, never leaks to butler.
        j2 = self.turn("om_dup2", ask=ask, user_text="继续刚才的方案")
        self.assertTrue(member_asks.collect(self.gateway, j2, self.ctx))
        asks.collect(self.gateway, j2, self.ctx)
        self.send_text.assert_not_called()
        self.enqueue.assert_not_called()
        self.assertEqual(len(project_lead.inbox_items(self.state, self.PID)), 1)
        self.assertEqual(read_object(asks.record_path(self.state, "om_dup2")), {})
        dup_rec = read_object(asks.lead_record_path(self.state, "om_dup2"))
        self.assertEqual((dup_rec["target"], dup_rec["state"], dup_rec["redirected_from_butler"]),
                         (asks.TARGET_LEAD, "skipped_duplicate", True))

    def test_out_of_project_independent_topic_with_back_goes_to_butler(self):
        from covey.app.project import member_asks

        ask = {"ask": "开本专项外的独立话题查一下网关日志并交回", "why": "不属于本专项", "back": True}
        job = self.turn("om_indep", ask=ask, user_text="开本专项外的独立话题查一下网关日志并交回")
        self.assertFalse(member_asks.collect(self.gateway, job, self.ctx))
        asks.collect(self.gateway, job, self.ctx)
        self.send_text.assert_called_once()
        saved = read_object(asks.record_path(self.state, "om_indep"))
        self.assertEqual((saved["target"], saved["state"], saved["back"]), (asks.TARGET_BUTLER, "sent", True))

    def test_retry_redirected_ask_butler_sends_only_lead_retry_notice(self):
        from covey.app.project import member_asks

        ask = {"ask": "另开一个 Opus 5.5 只读话题独立审视设计并交回", "why": "换模型审视", "back": True}
        job = self.turn("om_mretry", ask=ask, auto_retry=1, retry_of="om_prev")
        self.assertTrue(member_asks.collect(self.gateway, job, self.ctx))
        asks.collect(self.gateway, job, self.ctx)
        self.send_text.assert_not_called()
        self.assertEqual(self.send_message.call_count, 1)
        self.assertEqual(self.send_message.call_args.args[2], asks.LEAD_RETRY_LINE)

    def test_save_member_words_logs_oserror_and_inactive_project_logs_ignored_ask_lead(self):
        from covey.app.project import member_asks

        cp = self.state / "om_err.cp.json"
        cp.write_text(json.dumps({asks.LEAD_FIELD: {"ask": "请同专项配合排查", "why": "同专项"}}, ensure_ascii=False))
        upsert_job_record(self.state, "om_err", status="done", verified_reply_authorized=True, job_id=83,
                          topic_id=TOPIC, chat_id=CHAT, message_id="om_err", sender_id=OWNER,
                          user_text="请同专项配合排查", checkpoint_path=str(cp))
        with mock.patch("covey.app.project.member_asks.write_private_text", side_effect=OSError("disk full")):
            self.assertTrue(member_asks.collect(
                self.gateway, SimpleNamespace(message_id="om_err", job_id=83, topic_id=TOPIC, chat_id=CHAT), self.ctx,
            ))
        self.assertTrue(any("member ask full text not saved" in line for line in self.logs))

        projects.update(self.state, self.PID, lambda d: d.update(state=projects.PAUSED, state_reason=projects.OWNER_STOP))
        cp2 = self.state / "om_paused.cp.json"
        cp2.write_text(json.dumps({asks.LEAD_FIELD: {"ask": "请负责人安排并行排查", "why": "同专项"}}, ensure_ascii=False))
        upsert_job_record(self.state, "om_paused", status="done", verified_reply_authorized=True, job_id=84,
                          topic_id=TOPIC, chat_id=CHAT, message_id="om_paused", sender_id=OWNER,
                          user_text="请负责人安排并行排查", checkpoint_path=str(cp2))
        self.logs.clear()
        self.assertFalse(member_asks.collect(
            self.gateway, SimpleNamespace(message_id="om_paused", job_id=84, topic_id=TOPIC, chat_id=CHAT), self.ctx,
        ))
        self.assertTrue(any("project-inactive" in line and "paused" in line for line in self.logs))


class SkippedQuestionTruncationAndBasisTest(Case):
    """Root cause 2: skipped-question display condensation, lossless whole_words / handoff.origin_text beyond 200 chars,
    and config_basis verifying full owner words while still rejecting agent summaries and attached materials."""

    def test_skipped_question_supplement_and_long_direct_message_keep_full_words_and_pass_config_basis(self):
        from covey.app.butler import config_basis

        questions = self.state / "questions"
        questions.mkdir(parents=True, exist_ok=True)
        (questions / "qskip.json").write_text(json.dumps({
            "token": "qskip", "topic_id": TOPIC, "chat_id": CHAT, "status": "answered", "answer_event": "web-op2",
        }))
        skipped_answer = (
            "用户补充回答：\n"
            + "\n".join(f"问题 {i}：" + "关于多任务后台退出唤醒机制的长背景描述" * 4 + "\n用户选择不回答此题（不表示同意或授权）"
                        for i in range(1, 4))
            + "\n\n用户补充说明（没有回答上面的问题，不表示同意或授权；请据此重新评估）：\n"
            + "感觉这些事儿都没有从第一性原理出发。同时你可以拿一个 Opus 5.5 帮你一起看一下"
        )
        ask = {"ask": "请另开一个只读话题审视方案并交回", "why": "需要独立审视", "back": True}
        asks.collect(self.gateway, self.turn("answer-qskip", ask=ask, user_text=skipped_answer, prompt_text=skipped_answer),
                     self.ctx)

        shown = self.send_text.call_args.args[2]
        self.assertIn("补充说明：感觉这些事儿都没有从第一性原理出发", shown)
        self.assertIn("Opus 5.5", shown)
        self.assertIn("跳过 3 题", shown)
        self.assertNotIn("用户选择不回答此题", shown)

        _, kwargs = self.enqueue.call_args
        prompt = kwargs["prompt_content"]
        self.assertIn("用户在 T12 的原话全文", prompt)
        self.assertIn("同时你可以拿一个 Opus 5.5 帮你一起看一下", prompt)
        self.assertIn("Opus 5.5", kwargs["handoff"]["origin_text"])

        # Simulate butler turn on this handover (even with a legacy 200-char truncated user_text!).
        upsert_job_record(
            self.state, "om_handed", status="running", job_id=30, topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT,
            message_id="om_handed", user_text="↪ T12 转给管家\n你在 T12 说：" + "跳题占位" * 60 + "…\nT12 转交说明：用 Codex 审",
            prompt_text=prompt, turn_source=kwargs["source"], handoff=kwargs["handoff"],
        )
        found, why = config_basis.check(self.state, "om_handed", "拿一个 Opus 5.5 帮你一起看一下")
        self.assertEqual(why, "")
        self.assertIn("Opus 5.5", found)
        # Agent-written 转交说明 ("用 Codex 审") is NEVER accepted as owner basis.
        _, refused = config_basis.check(self.state, "om_handed", "用 Codex 审")
        self.assertIn("没找到", refused)

        # Long direct message (>200 chars, no merged forward) also preserves WHOLE_HEAD and passes config_basis.
        long_direct = "这是开头背景说明，" * 26 + "请用 Claude Opus 5.5 独立审一遍架构"
        self.send_text.reset_mock()
        self.enqueue.reset_mock()
        asks.collect(self.gateway, self.turn("om_long", ask={"ask": "另开只读话题审架构", "why": "独立审视"},
                                             user_text=long_direct, prompt_text=long_direct), self.ctx)
        _, kw2 = self.enqueue.call_args
        self.assertIn("用户在 T12 的原话全文", kw2["prompt_content"])
        self.assertIn("Claude Opus 5.5", kw2["prompt_content"])
        upsert_job_record(
            self.state, "om_handed_long", status="running", job_id=31, topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT,
            message_id="om_handed_long", user_text=self.send_text.call_args.args[2], prompt_text=kw2["prompt_content"],
            turn_source=kw2["source"], handoff=kw2["handoff"],
        )
        _, why2 = config_basis.check(self.state, "om_handed_long", "请用 Claude Opus 5.5")
        self.assertEqual(why2, "")

    def test_config_basis_rejects_words_only_in_forwarded_material_or_relayed_notes(self):
        from covey.app.butler import config_basis

        forward = "合并转发消息，共 2 条记录。\n\n1. 同事甲：这事必须用 Codex 来跑\n2. 同事乙：同意"
        asks.collect(self.gateway, self.turn("om_fwd", ask={"ask": "开一个话题跟进", "why": "新任务"},
                                             user_text="[合并转发 2 条]\n帮我看一下这个讨论",
                                             prompt_text=forward + "\n\n帮我看一下这个讨论"), self.ctx)
        _, kw = self.enqueue.call_args
        upsert_job_record(
            self.state, "om_handed_fwd", status="running", job_id=32, topic_id=butler.butler_topic_id(CHAT), chat_id=CHAT,
            message_id="om_handed_fwd", user_text=self.send_text.call_args.args[2], prompt_text=kw["prompt_content"],
            turn_source=kw["source"], handoff=kw["handoff"],
        )
        _, why = config_basis.check(self.state, "om_handed_fwd", "必须用 Codex 来跑")
        self.assertIn("没找到", why)


class ContinuationBackOfTest(Case):
    """Root cause 3: ``back_of`` walks back through owner-answered ``answer-`` and ``retry_of`` chains with cycle
    protection, while preserving phase-1 refusal for project leads asking the butler."""

    OTHER = "d4" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))

    def test_back_of_and_config_basis_survive_question_card_continuation_and_retry_and_resist_cycles(self):
        from covey.app.butler import butler_topics, config_basis

        ask = {"ask": "另开 Opus 5.5 只读话题独立审视并交回", "why": "独立审视", "back": True}
        asks.collect(self.gateway, self.turn("om_ask_src", ask=ask, user_text="请用 Opus 5.5 帮我审一下"), self.ctx)
        _, kw = self.enqueue.call_args
        butler_tid = butler.butler_topic_id(CHAT)
        upsert_job_record(
            self.state, "om_handed", status="continued", job_id=41, topic_id=butler_tid, chat_id=CHAT,
            message_id="om_handed", user_text=self.send_text.call_args.args[2], prompt_text=kw["prompt_content"],
            turn_source=kw["source"], handoff=kw["handoff"], resumed_by="answer-qbutler1",
        )
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "qbutler1.json").write_text(json.dumps({
            "token": "qbutler1", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_handed",
            "status": "answered", "answer_event": "evt-card-1",
        }))
        ans_src = turn_source.make(turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER,
                                   origin={"question": "qbutler1"}, via="card")
        upsert_job_record(
            self.state, "answer-qbutler1", status="running", job_id=42, topic_id=butler_tid, chat_id=CHAT,
            message_id="answer-qbutler1", user_text="用户补充回答：\n下一步怎么开？\n按推荐开只读话题",
            turn_source=ans_src,
        )

        # back_of resolves across the answer- continuation turn.
        back = asks.back_of(self.state, "answer-qbutler1")
        self.assertEqual((back["topic"], back["job_key"], back["job_id"]), (TOPIC, "om_ask_src", 7))
        # config_basis also resolves the original handover's full owner words across the answer- continuation.
        _, why = config_basis.check(self.state, "answer-qbutler1", "请用 Opus 5.5 帮我审")
        self.assertEqual(why, "")

        # link_back wires collab_flow.hand_back on the continuation turn.
        write_topic(self.state, topic_id=self.OTHER, chat_id=CHAT, topic_number=45, title="Opus 审视")
        flow = SimpleNamespace(hand_back=mock.Mock(return_value={"collab": {"id": "c_cont"}}))
        env = SimpleNamespace(collab=flow, state_dir=self.state, chat=lambda: CHAT)
        said = butler_topics.link_back(env, SimpleNamespace(job_key="answer-qbutler1", args={}), self.ctx,
                                       self.OTHER, text="独立审视")
        self.assertIn("交回 T12", said)
        self.assertEqual(flow.hand_back.call_args.kwargs["integrator"], TOPIC)

        # Automatic retry of the continuation turn also resolves back_of.
        upsert_job_record(
            self.state, "retry-43", status="running", job_id=43, topic_id=butler_tid, chat_id=CHAT,
            message_id="retry-43", retry_of="answer-qbutler1", turn_source=ans_src,
        )
        self.assertEqual(asks.back_of(self.state, "retry-43")["topic"], TOPIC)

        # Self-cycle in question record terminates safely without infinite recursion.
        (qdir / "qcycle.json").write_text(json.dumps({
            "token": "qcycle", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "answer-qcycle",
            "status": "answered", "answer_event": "evt-c",
        }))
        upsert_job_record(
            self.state, "answer-qcycle", status="running", job_id=44, topic_id=butler_tid, chat_id=CHAT,
            message_id="answer-qcycle", turn_source=turn_source.make(
                turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": "qcycle"}, via="card",
            ),
        )
        self.assertEqual(asks.back_of(self.state, "answer-qcycle"), {})

    def test_back_of_survives_the_owner_typing_a_reply_to_the_waiting_handover_turn(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="迁移订单库", root_id="om_root12")
        ask = {"ask": "另开 Opus 只读话题独立审视并交回", "why": "独立审视", "back": True}
        asks.collect(self.gateway, self.turn("om_ask_src", ask=ask, user_text="请用 Opus 帮我审一下"), self.ctx)
        _, kw = self.enqueue.call_args
        butler_tid = butler.butler_topic_id(CHAT)
        # The handover turn waited for the owner, who typed a reply (no card, no answer-): app/turns/runs.py
        # _continue_previous marks it continued, resumed_by the new turn, and the new turn names nothing back.
        upsert_job_record(self.state, "om_handed", status="continued", job_id=41, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_handed", turn_source=kw["source"], handoff=kw["handoff"], resumed_by="om_next")
        owner = turn_source.make(turn_source.OWNER, asserted_by=turn_source.PARTY_OWNER, origin={"message_id": "om_next"})
        upsert_job_record(self.state, "om_next", status="running", job_id=42, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_next", user_text="用 Opus 开吧", turn_source=owner)
        back = asks.back_of(self.state, "om_next")  # Before: {} (the chain stopped at om_next), no 交回, no receipt.
        self.assertEqual((back["topic"], back["job_key"], back["job_id"]), (TOPIC, "om_ask_src", 7))
        kind, handover, chain = asks.handover_chain(self.state, "om_next")
        self.assertEqual((kind, handover["key"], [key for key, _ in chain]),
                         (turn_source.HANDOVER, "om_handed", ["om_next", "om_handed"]))
        # Its end reaches the asking topic, once (before: no receipt, the chain stopped at om_next).
        upsert_job_record(self.state, "om_next", status="waiting_user")
        self.send_message.reset_mock()
        for _ in range(2):
            asks.answered(self.gateway, SimpleNamespace(message_id="om_next", job_id=42), self.ctx)
        self.send_message.assert_called_once()
        self.assertEqual(read_object(asks.record_path(self.state, "om_ask_src"))["lifecycle"], "waiting_user")
        # A turn folded by a newer question (app/questions/questions.py) names in resumed_by a turn that did not go on
        # from it: no link.
        upsert_job_record(self.state, "om_handed", superseded_question_by="qnewer")
        self.assertEqual(asks.back_of(self.state, "om_next"), {})

    def test_lead_to_butler_handover_still_blocks_back_of_across_answer_continuation(self):
        pid = "c0ffee123456"
        lead = projects.lead_topic_id(CHAT, pid)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="账单迁移", goal="迁移", project_id=pid,
                                                        now=time.time()))
        write_topic(self.state, topic_id=lead, chat_id=CHAT, project=projects.project_field(pid, projects.LEAD))
        cp = self.state / "om_lead_c.cp.json"
        cp.write_text(json.dumps({asks.FIELD: {"ask": "另开新专项", "why": "跨专项", "back": True}}, ensure_ascii=False))
        upsert_job_record(self.state, "om_lead_c", status="done", verified_reply_authorized=True, job_id=50,
                          topic_id=lead, chat_id=CHAT, message_id="om_lead_c", sender_id=OWNER,
                          user_text="另开新专项", checkpoint_path=str(cp))
        asks.collect(self.gateway, SimpleNamespace(message_id="om_lead_c", job_id=50, topic_id=lead, chat_id=CHAT), self.ctx)
        _, kw = self.enqueue.call_args
        butler_tid = butler.butler_topic_id(CHAT)
        upsert_job_record(self.state, "om_handed", status="continued", job_id=51, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_handed", turn_source=kw["source"])
        # Even if back=True is manually forced on disk, lead->butler stays blocked across answer-.
        saved = read_object(asks.record_path(self.state, "om_lead_c"))
        asks.write_json(asks.record_path(self.state, "om_lead_c"), {**saved, "back": True})
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "qlb.json").write_text(json.dumps({
            "token": "qlb", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_handed",
            "status": "answered", "answer_event": "evt-lb",
        }))
        upsert_job_record(self.state, "answer-qlb", status="running", job_id=52, topic_id=butler_tid, chat_id=CHAT,
                          message_id="answer-qlb", turn_source=turn_source.make(
                              turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": "qlb"}, via="card",
                          ))
        self.assertEqual(asks.back_of(self.state, "answer-qlb"), {})


class LifecycleSyncAndProjectVisibilityTest(Case):
    """Root cause 4: butler-asks maintains queued/running/waiting_user/done/failed lifecycle, syncs receipts back
    to the asking topic and web timeline across answer- continuations, and surfaces in-flight/waiting/completed
    handovers in the owning project lead's state_pack with explicit anti-duplication guidance."""

    PID = "aabbccddeeff"
    OPENED_TOPIC = "f9" * 16

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))
        self.lead = projects.lead_topic_id(CHAT, self.PID)
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="退出唤醒重构", goal="重构",
                                                        project_id=self.PID, now=time.time()))
        write_topic(self.state, topic_id=self.lead, chat_id=CHAT, root_id="", thread_id="",
                    project=projects.project_field(self.PID, projects.LEAD))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=12, title="设计方案", root_id="om_root12",
                    project=projects.project_field(self.PID, projects.MEMBER))
        projects.add_member(self.state, self.PID, TOPIC)

    def test_waiting_user_continuation_done_and_failed_sync_to_topic_web_and_lead_state_pack(self):
        from covey.app.project import project_lead
        from covey.app.web import web_collect
        from covey.core import butler_opened

        butler_tid = butler.butler_topic_id(CHAT)
        # 1. Member topic hands out-of-project ask to butler -> queued.
        asks.collect(self.gateway, self.turn("om_sync1", ask={"ask": "另开新专项做定时巡检", "why": "跨专项"}), self.ctx)
        _, kw = self.enqueue.call_args
        upsert_job_record(self.state, "om_handed", status="queued", job_id=61, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_handed", turn_source=kw["source"])
        proj = projects.read_record(self.state, self.PID)
        pack_queued = project_lead.state_pack(self.state, proj, "lead-check-1", full=True, receipts=[])
        self.assertIn("本专项近期的转交管家记录", pack_queued)
        self.assertIn("不要再发问题卡催促或重复开话题", pack_queued)
        self.assertIn("排队中", pack_queued)

        # 2. Butler job starts running -> live lifecycle shows 处理中.
        upsert_job_record(self.state, "om_handed", status="running")
        pack_running = project_lead.state_pack(self.state, proj, "lead-check-2", full=False, receipts=[])
        self.assertIn("处理中", pack_running)

        # 3. Butler job enters waiting_user on a confirmation card -> synced to T12, web, and project lead state_pack.
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "qwait1.json").write_text(json.dumps({
            "token": "qwait1", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_handed",
            "status": "pending", "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认是否另开新专项", "question": "是否另开新专项？"}],
        }, ensure_ascii=False))
        upsert_job_record(self.state, "om_handed", status="waiting_user")
        self.send_message.reset_mock()
        asks.answered(self.gateway, SimpleNamespace(message_id="om_handed", job_id=61), self.ctx)
        (_, chat, wait_text, _), wait_kw = self.send_message.call_args
        self.assertEqual((chat, wait_kw["reply_to_message_id"]), (CHAT, "om_root12"))
        self.assertIn("⏳ 管家正在等你确认（T12 转的事）：确认是否另开新专项", wait_text)
        self.assertEqual(project_lead.inbox_items(self.state, self.PID), [])  # Never writes to inbox.

        saved_wait = read_object(asks.record_path(self.state, "om_sync1"))
        self.assertEqual(saved_wait["lifecycle"], "waiting_user")
        self.assertEqual(saved_wait["waiting_question"]["headers"], ["确认是否另开新专项"])
        pack_wait = project_lead.state_pack(self.state, proj, "lead-check-3", full=False, receipts=[])
        self.assertIn("等用户确认：「确认是否另开新专项」", pack_wait)

        # 4. User answers card -> answer-qwait1 opens T45 and finishes done -> synced across continuation!
        (qdir / "qwait1.json").write_text(json.dumps({
            "token": "qwait1", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_handed",
            "status": "answered", "answer_event": "evt-confirm", "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认是否另开新专项", "question": "是否另开新专项？"}],
        }, ensure_ascii=False))
        upsert_job_record(self.state, "om_handed", status="continued", resumed_by="answer-qwait1")
        upsert_job_record(
            self.state, "answer-qwait1", status="running", job_id=62, topic_id=butler_tid, chat_id=CHAT,
            message_id="answer-qwait1", turn_source=turn_source.make(
                turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": "qwait1"}, via="card",
            ),
        )
        # While continuation runs, live_lifecycle transitions from waiting_user -> running.
        self.assertEqual(asks.live_lifecycle(self.state, read_object(asks.record_path(self.state, "om_sync1")))[0], "running")

        write_topic(self.state, topic_id=self.OPENED_TOPIC, chat_id=CHAT, topic_number=45, title="定时巡检新专项")
        req = SimpleNamespace(id="req-butler-45")
        butler_opened.save(
            butler_opened.record_path(self.state, req),
            {"request": req.id, "job_key": "answer-qwait1", "chat_id": CHAT, "topic_id": self.OPENED_TOPIC,
             "title": "定时巡检新专项", "plan": {"harness": "claude"},
             "answer": {"ok": True, "data": {"label": "T45", "topic_id": self.OPENED_TOPIC}}, "at": time.time()},
        )
        upsert_job_record(self.state, "answer-qwait1", status="done", verified_reply_authorized=True)
        self.send_message.reset_mock()
        with mock.patch.object(asks, "saved_reply", return_value="已开 T45「定时巡检新专项」推进。"):
            asks.answered(self.gateway, SimpleNamespace(message_id="answer-qwait1", job_id=62), self.ctx)
        (_, chat, done_text, _), done_kw = self.send_message.call_args
        self.assertEqual((chat, done_kw["reply_to_message_id"]), (CHAT, "om_root12"))
        self.assertEqual(done_text, "↩ 管家回复（T12 转的事）：已开 T45「定时巡检新专项」推进。")

        saved_done = read_object(asks.record_path(self.state, "om_sync1"))
        self.assertEqual(saved_done["lifecycle"], "done")
        self.assertNotIn("waiting_question", saved_done)
        self.assertEqual(saved_done["opened_topics"][0]["label"], "T45")
        pack_done = project_lead.state_pack(self.state, proj, "lead-check-4", full=False, receipts=[])
        self.assertIn("已处理（已开 T45「定时巡检新专项」）", pack_done)

        # Web timeline shows waiting + final reply receipts in chronological order, deduplicated.
        timeline = web_collect.ask_answers_by_topic(list((self.state / asks.FOLDER).glob("*.json"))).get(TOPIC, [])
        self.assertEqual([line for _, line in timeline], [wait_text, done_text])

        # 5. Terminal failure (without pending retry) syncs failure receipt; pending auto_retry does not prematurely fail.
        self.send_text.return_value = "om_handed_fail"
        asks.collect(self.gateway, self.turn("om_sync_fail", ask={"ask": "另开新专项做财务核对", "why": "跨专项"}), self.ctx)
        _, kw_fail = self.enqueue.call_args
        upsert_job_record(self.state, "om_handed_fail", status="failed", status_message="模型请求超时",
                          auto_retry_state="pending", job_id=63, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_handed_fail", turn_source=kw_fail["source"])
        self.send_message.reset_mock()
        asks.answered(self.gateway, SimpleNamespace(message_id="om_handed_fail", job_id=63), self.ctx)
        self.send_message.assert_not_called()  # Retry pending -> wait.

        upsert_job_record(self.state, "om_handed_fail", auto_retry_state="cancelled")
        asks.answered(self.gateway, SimpleNamespace(message_id="om_handed_fail", job_id=63), self.ctx)
        self.send_message.assert_called_once()
        fail_line = self.send_message.call_args.args[2]
        self.assertIn("⚠️ 管家处理未完成（T12 转的事）：管家那边这件事没做完", fail_line)
        self.assertNotIn("模型请求超时", fail_line)
        pack_fail = project_lead.state_pack(self.state, proj, "lead-check-5", full=False, receipts=[])
        self.assertIn("未完成（管家那边这件事没做完）", pack_fail)

    def test_waiting_user_continued_cancelled_or_question_closed_exits_wait_and_notifies_source(self):
        from covey.app.project import project_lead

        butler_tid = butler.butler_topic_id(CHAT)
        now = time.time()

        # Case 1: direct typed reply continues a waiting butler turn (non-answer- resumed_by), even if the old
        # question card was closed/folded in sync — must follow resumed_by first without false failure.
        self.send_text.return_value = "om_b_cont"
        asks.collect(self.gateway, self.turn("om_w1", ask={"ask": "另开新专项做指标看板", "why": "跨专项"}), self.ctx)
        _, kw1 = self.enqueue.call_args
        upsert_job_record(self.state, "om_b_cont", status="waiting_user", job_id=91, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_b_cont", turn_source=kw1["source"])
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "qw1.json").write_text(json.dumps({
            "token": "qw1", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_b_cont",
            "status": "pending", "created_at": now,
            "questions": [{"id": "q1", "header": "确认看板范围", "question": "要哪几个指标？"}],
        }, ensure_ascii=False))
        asks.answered(self.gateway, SimpleNamespace(message_id="om_b_cont", job_id=91), self.ctx)
        self.assertEqual(read_object(asks.record_path(self.state, "om_w1"))["lifecycle"], "waiting_user")

        # Prior question card closes while direct typed reply starts a new turn.
        (qdir / "qw1.json").write_text(json.dumps({
            "token": "qw1", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_b_cont",
            "status": "cancelled", "cancel_reason": "superseded", "created_at": now,
        }, ensure_ascii=False))
        upsert_job_record(self.state, "om_b_cont", status="continued",
                          status_message="#92 已接着开始，这组问题没有回答", resumed_by="om_next")

        # 1a: follow-up turn running -> live_lifecycle is running (never failed).
        upsert_job_record(self.state, "om_next", status="running", job_id=92, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_next")
        self.assertEqual(asks.live_lifecycle(self.state, read_object(asks.record_path(self.state, "om_w1")))[0], "running")

        # 1b: follow-up turn asks a new question (waiting_user) -> live_lifecycle is waiting_user with new headers.
        upsert_job_record(self.state, "om_next", status="waiting_user")
        (qdir / "qw1_next.json").write_text(json.dumps({
            "token": "qw1_next", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_next",
            "status": "pending", "created_at": now + 1,
            "questions": [{"id": "q1", "header": "确认新专项名称", "question": "叫什么名字？"}],
        }, ensure_ascii=False))
        phase_w, detail_w = asks.live_lifecycle(self.state, read_object(asks.record_path(self.state, "om_w1")))
        self.assertEqual(phase_w, "waiting_user")
        self.assertEqual(detail_w["headers"], ["确认新专项名称"])

        # 1c: user replies again (multi-hop continued -> om_next2 done) -> done, zero failure warning, quietly settled.
        upsert_job_record(self.state, "om_next", status="continued",
                          status_message="#93 已接着开始，这组问题没有回答", resumed_by="om_next2")
        upsert_job_record(self.state, "om_next2", status="done", job_id=93, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_next2", verified_reply_authorized=True)
        phase1, _ = asks.live_lifecycle(self.state, read_object(asks.record_path(self.state, "om_w1")))
        self.assertEqual(phase1, "done")
        self.send_message.reset_mock()
        asks.answered(self.gateway, SimpleNamespace(message_id="om_next2", job_id=93), self.ctx)
        self.send_message.assert_not_called()
        self.assertEqual(read_object(asks.record_path(self.state, "om_w1"))["lifecycle"], "done")

        # Respects 24h visibility window in project_handovers instead of hanging for 7 days.
        proj = projects.read_record(self.state, self.PID)
        self.assertEqual(len(asks.project_handovers(self.state, proj, now=now + 3600)), 1)
        self.assertEqual(asks.project_handovers(self.state, proj, now=now + asks.HANDOVER_RECENT_SECONDS + 120), [])

        # Case 1d: direct-reply follow-up ends failed / cancelled / interrupted -> failed with readable Chinese reason
        # (never exposing internal status_message), and single idempotent warning receipt.
        for idx, (st, expected_reason) in enumerate((
            ("cancelled", "已取消"), ("interrupted", "中途停住了"), ("failed", "管家那边这件事没做完"),
        )):
            prev_k, next_k = f"om_b_f_{idx}", f"om_next_f_{idx}"
            upsert_job_record(self.state, prev_k, status="continued",
                              status_message="#96 已接着开始，这组问题没有回答", resumed_by=next_k,
                              topic_id=butler_tid, chat_id=CHAT, message_id=prev_k)
            upsert_job_record(self.state, next_k, status=st, job_id=190 + idx, topic_id=butler_tid, chat_id=CHAT,
                              message_id=next_k, status_message="task runner could not be started")
            ph, det = asks.live_lifecycle(self.state, {"state": "sent", "lifecycle": "waiting_user",
                                                       "lifecycle_job": prev_k})
            self.assertEqual((ph, det["reason"]), ("failed", expected_reason))
            self.assertNotIn("这组问题没有回答", det["reason"])
            self.assertNotIn("task runner", det["reason"])

        self.send_text.return_value = "om_b_f1"
        asks.collect(self.gateway, self.turn("om_wf1", ask={"ask": "另开新专项做故障回放", "why": "跨专项"}), self.ctx)
        _, kwf1 = self.enqueue.call_args
        upsert_job_record(self.state, "om_b_f1", status="waiting_user", job_id=95, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_b_f1", turn_source=kwf1["source"])
        asks.answered(self.gateway, SimpleNamespace(message_id="om_b_f1", job_id=95), self.ctx)
        upsert_job_record(self.state, "om_b_f1", status="continued",
                          status_message="#96 已接着开始，这组问题没有回答", resumed_by="om_next_fail")
        upsert_job_record(self.state, "om_next_fail", status="failed", job_id=96, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_next_fail", status_message="task runner could not be started")
        self.send_message.reset_mock()
        asks.answered(self.gateway, SimpleNamespace(message_id="om_next_fail", job_id=96), self.ctx)
        self.send_message.assert_called_once()
        warn = self.send_message.call_args.args[2]
        self.assertIn("⚠️ 管家处理未完成（T12 转的事）：管家那边这件事没做完", warn)
        self.assertNotIn("这组问题没有回答", warn)
        self.assertNotIn("task runner", warn)
        self.assertEqual(read_object(asks.record_path(self.state, "om_wf1"))["lifecycle"], "failed")
        # Idempotent on repeated call.
        self.send_message.reset_mock()
        asks.answered(self.gateway, SimpleNamespace(message_id="om_next_fail", job_id=96), self.ctx)
        self.send_message.assert_not_called()

        # Continued with missing follow-up or cycle also resolves safely to failed without internal status_message.
        upsert_job_record(self.state, "om_orphan", status="continued",
                          status_message="#97 已接着开始，这组问题没有回答", resumed_by="om_missing",
                          topic_id=butler_tid, chat_id=CHAT, message_id="om_orphan")
        ph_orphan, det_orphan = asks.live_lifecycle(self.state, {"state": "sent", "lifecycle": "waiting_user",
                                                                 "lifecycle_job": "om_orphan"})
        self.assertEqual((ph_orphan, det_orphan["reason"]), ("failed", "管家那边这件事没做完"))
        upsert_job_record(self.state, "om_cyc_a", status="continued", resumed_by="om_cyc_b",
                          topic_id=butler_tid, chat_id=CHAT, message_id="om_cyc_a")
        upsert_job_record(self.state, "om_cyc_b", status="continued", resumed_by="om_cyc_a",
                          topic_id=butler_tid, chat_id=CHAT, message_id="om_cyc_b")
        ph_cyc, _ = asks.live_lifecycle(self.state, {"state": "sent", "lifecycle": "waiting_user",
                                                     "lifecycle_job": "om_cyc_a"})
        self.assertEqual(ph_cyc, "failed")

        # Case 2: waiting_user job cancelled by stale cleanup -> failed + source receipt via stale._close_waiting_user.
        from covey.app import stale

        self.send_text.return_value = "om_b_can"
        asks.collect(self.gateway, self.turn("om_w2", ask={"ask": "另开新专项做灰度清理", "why": "跨专项"}), self.ctx)
        _, kw2 = self.enqueue.call_args
        upsert_job_record(self.state, "om_b_can", status="waiting_user", job_id=93, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_b_can", turn_source=kw2["source"])
        asks.answered(self.gateway, SimpleNamespace(message_id="om_b_can", job_id=93), self.ctx)
        self.gateway.runtime.jobs = SimpleNamespace(has_key=lambda k: False)
        self.gateway.apps = {}
        self.send_message.reset_mock()
        closed = stale._close_waiting_user(self.gateway, self.ctx, "om_b_can")
        self.assertEqual(len(closed), 1)
        phase2, detail2 = asks.live_lifecycle(self.state, read_object(asks.record_path(self.state, "om_w2")))
        self.assertEqual((phase2, detail2["reason"]), ("failed", "长时间未处理，已自动关闭"))
        self.send_message.assert_called_once()
        self.assertIn("⚠️ 管家处理未完成（T12 转的事）：长时间未处理，已自动关闭", self.send_message.call_args.args[2])
        self.assertEqual(read_object(asks.record_path(self.state, "om_w2"))["lifecycle"], "failed")

        # Case 3: question card closed/superseded while job record still says waiting_user -> failed.
        self.send_text.return_value = "om_b_sup"
        asks.collect(self.gateway, self.turn("om_w3", ask={"ask": "另开新专项做归档", "why": "跨专项"}), self.ctx)
        _, kw3 = self.enqueue.call_args
        upsert_job_record(self.state, "om_b_sup", status="waiting_user", job_id=94, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_b_sup", turn_source=kw3["source"])
        (qdir / "qw3.json").write_text(json.dumps({
            "token": "qw3", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_b_sup",
            "status": "pending", "created_at": now,
            "questions": [{"id": "q1", "header": "确认归档范围", "question": "归档哪几个目录？"}],
        }, ensure_ascii=False))
        asks.answered(self.gateway, SimpleNamespace(message_id="om_b_sup", job_id=94), self.ctx)
        (qdir / "qw3.json").write_text(json.dumps({
            "token": "qw3", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_b_sup",
            "status": "superseded", "superseded_by": "qw_newer", "created_at": now,
        }, ensure_ascii=False))
        phase3, detail3 = asks.live_lifecycle(self.state, read_object(asks.record_path(self.state, "om_w3")))
        self.assertEqual(phase3, "failed")
        self.assertIn("收起", detail3["reason"])

        # Project handovers pack shows Case 1 as 已处理 and Cases 1d/2/3 as 未完成, none stuck at 等用户确认.
        pack_items = project_lead.handovers_block(self.state, proj).splitlines()[1:]
        self.assertEqual(len(pack_items), 4)
        self.assertTrue(all("等用户确认" not in line for line in pack_items))
        self.assertEqual(sum("已处理" in line for line in pack_items), 1)
        self.assertEqual(sum("未完成" in line for line in pack_items), 3)

    def test_reconcile_waiting_skips_records_older_than_seven_days_and_non_waiting(self):
        butler_tid = butler.butler_topic_id(CHAT)
        now = time.time()
        old = now - (asks.SAME_DAYS + 2) * 86400

        # 1. File older than 7 days by mtime -> skipped before reading.
        p_mtime = asks.record_path(self.state, "om_old_mtime")
        asks.write_json(p_mtime, {"job_key": "om_old_mtime", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                                  "target": asks.TARGET_BUTLER, "lifecycle": "waiting_user",
                                  "lifecycle_job": "om_job_old_mtime", "at": old, "lifecycle_at": old})
        os.utime(p_mtime, (old, old))
        upsert_job_record(self.state, "om_job_old_mtime", status="cancelled", topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_job_old_mtime")

        # 2. Record with fresh mtime but recorded timestamps older than 7 days -> skipped.
        p_at = asks.record_path(self.state, "om_old_at")
        asks.write_json(p_at, {"job_key": "om_old_at", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                               "target": asks.TARGET_BUTLER, "lifecycle": "waiting_user",
                               "lifecycle_job": "om_job_old_at", "at": old, "lifecycle_at": old})
        upsert_job_record(self.state, "om_job_old_at", status="cancelled", topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_job_old_at")

        # 3. Recent record already settled as done -> skipped without calling live_lifecycle.
        p_done = asks.record_path(self.state, "om_recent_done")
        asks.write_json(p_done, {"job_key": "om_recent_done", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                                 "target": asks.TARGET_BUTLER, "lifecycle": "done",
                                 "lifecycle_job": "om_job_done", "at": now - 60, "lifecycle_at": now - 60})

        # 4. Recent waiting_user record whose job was cancelled -> settled and notified once.
        p_recent = asks.record_path(self.state, "om_recent_wait")
        asks.write_json(p_recent, {"job_key": "om_recent_wait", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                                   "target": asks.TARGET_BUTLER, "lifecycle": "waiting_user",
                                   "lifecycle_job": "om_job_recent", "at": now - 60, "lifecycle_at": now - 60})
        upsert_job_record(self.state, "om_job_recent", status="cancelled", topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_job_recent")

        self.send_message.reset_mock()
        settled = asks.reconcile_waiting(self.gateway, self.ctx, target=asks.TARGET_BUTLER)
        self.assertEqual(settled, 1)
        self.assertEqual(read_object(p_mtime)["lifecycle"], "waiting_user")
        self.assertEqual(read_object(p_at)["lifecycle"], "waiting_user")
        self.assertEqual(read_object(p_done)["lifecycle"], "done")
        self.assertEqual(read_object(p_recent)["lifecycle"], "failed")
        self.send_message.assert_called_once()
        self.assertIn("已取消", self.send_message.call_args.args[2])

        # Explicit target_job (used by daily stale cleanup) still settles records older than 7 days.
        self.send_message.reset_mock()
        self.assertEqual(asks.reconcile_waiting(self.gateway, self.ctx, target_job="om_job_old_mtime"), 1)
        self.assertEqual(read_object(p_mtime)["lifecycle"], "failed")
        self.send_message.assert_called_once()

    def test_project_handovers_truncation_shows_more_count(self):
        from covey.app.project import project_lead

        butler_tid = butler.butler_topic_id(CHAT)
        for idx in range(8):
            self.send_text.return_value = f"om_bh_{idx}"
            asks.collect(self.gateway, self.turn(f"om_h_{idx}", ask={"ask": f"另开新专项任务 {idx}", "why": "跨专项"}), self.ctx)
            upsert_job_record(self.state, f"om_bh_{idx}", status="queued", job_id=100 + idx,
                              topic_id=butler_tid, chat_id=CHAT, message_id=f"om_bh_{idx}")
        proj = projects.read_record(self.state, self.PID)
        rows = asks.project_handovers(self.state, proj)
        self.assertEqual((len(rows), rows.more), (6, 2))
        block = project_lead.handovers_block(self.state, proj)
        self.assertIn("另有 2 条", block)

    def test_hand_on_final_write_preserves_concurrent_lifecycle_update(self):
        def fast_queue(gateway, base, app, chat, message, text, owner, origin, **kwargs):
            asks.update_lifecycle(
                self.state, "om_race", TOPIC, lifecycle="done", job_key_str=message, now=time.time(),
                receipt_line="↩ 管家回复（T12 转的事）：已秒速处理", answer_line="↩ 管家回复（T12 转的事）：已秒速处理",
            )
            return message

        with mock.patch.object(asks, "queue_turn", side_effect=fast_queue):
            asks.collect(self.gateway, self.turn("om_race", ask={"ask": "另开新专项验证并发写", "why": "跨专项"}), self.ctx)
        saved = read_object(asks.record_path(self.state, "om_race"))
        self.assertEqual((saved["state"], saved["butler_job"], saved["lifecycle"]), ("sent", "om_handed", "done"))
        self.assertEqual(saved["answered_line"], "↩ 管家回复（T12 转的事）：已秒速处理")
        self.assertEqual(len(saved["status_receipts"]), 1)

    def test_web_timeline_keeps_same_receipt_text_from_distinct_handovers(self):
        from covey.app.web import web_collect

        now = time.time()
        same_wait = asks.WAITING_PLAIN.format(label="T12")
        same_done = "↩ 管家回复（T12 转的事）：已处理"
        asks.write_json(asks.record_path(self.state, "om_wt1"), {
            "job_key": "om_wt1", "topic_id": TOPIC, "target": asks.TARGET_BUTLER,
            "status_receipts": [{"at": now - 40, "lifecycle": "waiting_user", "job": "b1", "line": same_wait},
                                {"at": now - 30, "lifecycle": "done", "job": "b1", "line": same_done}],
            "answered_at": now - 30, "answered_line": same_done,
        })
        asks.write_json(asks.record_path(self.state, "om_wt2"), {
            "job_key": "om_wt2", "topic_id": TOPIC, "target": asks.TARGET_BUTLER,
            "status_receipts": [{"at": now - 10, "lifecycle": "waiting_user", "job": "b2", "line": same_wait}],
        })
        timeline = web_collect.ask_answers_by_topic(list((self.state / asks.FOLDER).glob("*.json"))).get(TOPIC, [])
        self.assertEqual([line for _, line in timeline], [same_wait, same_done, same_wait])

    def test_lead_handover_failure_routes_to_project_card_and_persists_web_receipt(self):
        from covey.app.web import web_collect
        from covey.core.topics import message_topic, routed_topic

        projects.update_card(self.state, self.PID, card_id="c_fail", message_id="om_proj_card_fail")
        notify = mock.Mock()
        self.gateway.web_sync = SimpleNamespace(handover_changed=notify)
        self.app_for.return_value = None
        sent_callbacks = []

        def fake_send(*args, **kw):
            cb = kw.get("on_sent")
            if cb is not None:
                cb("om_lead_fail_notice")
                sent_callbacks.append("om_lead_fail_notice")
            return True

        self.send_message.side_effect = fake_send
        cp = self.state / "om_lead_fail.cp.json"
        cp.write_text(json.dumps({asks.FIELD: {"ask": "另开新专项做故障止血", "why": "跨专项"}}, ensure_ascii=False))
        upsert_job_record(
            self.state, "om_lead_fail", status="done", verified_reply_authorized=True, job_id=101,
            topic_id=self.lead, chat_id=CHAT, message_id="om_lead_fail", sender_id=OWNER,
            user_text="请转给管家另开新专项", checkpoint_path=str(cp),
        )
        lead_ctx = SimpleNamespace(state_dir=self.state, topic_id=self.lead, profile="p", reply_to_message_id="om_lead_fail")
        asks.collect(self.gateway, SimpleNamespace(message_id="om_lead_fail", job_id=101, topic_id=self.lead, chat_id=CHAT), lead_ctx)

        (_, chat, text, _), kw = self.send_message.call_args
        self.assertEqual((chat, kw["reply_to_message_id"]), (CHAT, "om_proj_card_fail"))
        self.assertIn("没能交给管家", text)
        self.assertEqual(sent_callbacks, ["om_lead_fail_notice"])
        self.assertEqual(message_topic(self.state, CHAT, "om_lead_fail_notice"), self.lead)
        self.assertEqual(routed_topic(self.state, CHAT, "om_lead_fail_notice"), self.lead)
        notify.assert_called_with(self.lead)

        saved = read_object(asks.record_path(self.state, "om_lead_fail"))
        self.assertEqual(saved["lifecycle"], "failed")
        self.assertEqual(len(saved["status_receipts"]), 1)
        self.assertEqual(saved["status_receipts"][0]["lifecycle"], "failed")

        collector = web_collect.Collector(SimpleNamespace(state_dir=self.state))
        entries = collector.lead_entries(self.state, self.lead, projects.read_record(self.state, self.PID), [], [], {})
        handovers = [data for _, data, _ in entries if data.get("handover")]
        self.assertEqual(len(handovers), 1)
        self.assertEqual(handovers[0]["handover"], {"target": "butler", "phase": "failed"})
        self.assertIn("没能交给管家", handovers[0]["body"])

    def test_all_handover_phases_visible_consistently_on_topic_and_lead_web_entries(self):
        from covey.app.project import member_asks
        from covey.app.web import web_collect

        butler_tid = butler.butler_topic_id(CHAT)
        projects.update_card(self.state, self.PID, card_id="c_all", message_id="om_proj_card_all")
        notify = mock.Mock()
        self.gateway.web_sync = SimpleNamespace(handover_changed=notify)

        # 1. Lead -> butler transitions through queued -> running -> waiting_user -> done.
        cp = self.state / "om_lead_flow.cp.json"
        cp.write_text(json.dumps({asks.FIELD: {"ask": "转交另一专项紧急修复线上样式", "why": "跨专项"}}, ensure_ascii=False))
        upsert_job_record(
            self.state, "om_lead_flow", status="done", verified_reply_authorized=True, job_id=110,
            topic_id=self.lead, chat_id=CHAT, message_id="om_lead_flow", sender_id=OWNER,
            user_text="手机端边距塌了", checkpoint_path=str(cp),
        )
        self.send_text.return_value = "om_b_lead_flow"
        asks.collect(self.gateway, SimpleNamespace(message_id="om_lead_flow", job_id=110, topic_id=self.lead, chat_id=CHAT), self.ctx)
        _, kw = self.enqueue.call_args
        notify.assert_called_with(self.lead)
        upsert_job_record(self.state, "om_b_lead_flow", status="queued", job_id=111, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_b_lead_flow", turn_source=kw["source"])

        def lead_handovers():
            c = web_collect.Collector(SimpleNamespace(state_dir=self.state))
            return [d for _, d, _ in c.lead_entries(self.state, self.lead, projects.read_record(self.state, self.PID), [], [], {}) if d.get("handover")]

        queued = lead_handovers()
        self.assertEqual([h["handover"] for h in queued], [{"target": "butler", "phase": "queued"}])
        self.assertIn("排队处理中", queued[0]["body"])

        upsert_job_record(self.state, "om_b_lead_flow", status="running")
        running = lead_handovers()
        self.assertEqual([h["handover"] for h in running], [{"target": "butler", "phase": "running"}])
        self.assertIn("管家正在处理", running[0]["body"])

        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        (qdir / "qleadflow.json").write_text(json.dumps({
            "token": "qleadflow", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_b_lead_flow",
            "status": "pending", "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认路由专项", "question": "是否转给手机端改造专项？"}],
        }, ensure_ascii=False))
        upsert_job_record(self.state, "om_b_lead_flow", status="waiting_user")
        notify.reset_mock()
        asks.answered(self.gateway, SimpleNamespace(message_id="om_b_lead_flow", job_id=111), self.ctx)
        notify.assert_called_with(self.lead)
        waiting = lead_handovers()
        self.assertEqual([h["handover"] for h in waiting], [{"target": "butler", "phase": "waiting_user"}])

        (qdir / "qleadflow.json").write_text(json.dumps({
            "token": "qleadflow", "topic_id": butler_tid, "chat_id": CHAT, "job_key": "om_b_lead_flow",
            "status": "answered", "answer_event": "evt-lead-flow", "created_at": time.time(),
            "questions": [{"id": "q1", "header": "确认路由专项", "question": "是否转给手机端改造专项？"}],
        }, ensure_ascii=False))
        upsert_job_record(self.state, "om_b_lead_flow", status="continued", resumed_by="answer-qleadflow")
        upsert_job_record(
            self.state, "answer-qleadflow", status="done", verified_reply_authorized=True, job_id=114,
            topic_id=butler_tid, chat_id=CHAT, message_id="answer-qleadflow",
            turn_source=turn_source.make(
                turn_source.ANSWER, asserted_by=turn_source.PARTY_OWNER, origin={"question": "qleadflow"}, via="card",
            ),
        )
        with mock.patch.object(asks, "saved_reply", return_value="已转交手机端改造专项紧急处理。"):
            asks.answered(self.gateway, SimpleNamespace(message_id="answer-qleadflow", job_id=114), self.ctx)
        done = lead_handovers()
        self.assertEqual([h["handover"]["phase"] for h in done], ["waiting_user", "done"])
        self.assertIn("已转交手机端改造专项紧急处理", done[-1]["body"])

        # 2. Ordinary/member topic -> lead (ask_lead) shows queued -> running -> done with identical handover contract.
        cp_m = self.state / "om_mem_flow.cp.json"
        cp_m.write_text(json.dumps({asks.LEAD_FIELD: {"ask": "请开只读话题复核", "why": "同专项协作"}}, ensure_ascii=False))
        upsert_job_record(
            self.state, "om_mem_flow", status="done", verified_reply_authorized=True, job_id=112,
            topic_id=TOPIC, chat_id=CHAT, message_id="om_mem_flow", sender_id=OWNER,
            user_text="请开个只读话题复核", checkpoint_path=str(cp_m),
        )
        notify.reset_mock()
        self.assertTrue(member_asks.collect(self.gateway, SimpleNamespace(message_id="om_mem_flow", job_id=112, topic_id=TOPIC, chat_id=CHAT), self.ctx))
        notify.assert_called_with(TOPIC)

        def topic_handovers():
            c = web_collect.Collector(SimpleNamespace(state_dir=self.state))
            return [d for _, d, _ in c.entries([], [], topic=TOPIC, state=self.state) if d.get("handover")]

        m_queued = topic_handovers()
        self.assertEqual([h["handover"] for h in m_queued], [{"target": "lead", "phase": "queued"}])
        self.assertIn("排队处理中", m_queued[0]["body"])

        # Lead takes inbox receipt and runs -> live phase flips to running.
        from covey.app.project import project_lead
        lead_job = projects.wake_id(self.PID, 7)
        upsert_job_record(self.state, lead_job, status="running", job_id=113, topic_id=self.lead, chat_id=CHAT, message_id=lead_job)
        project_lead.take_receipts(self.state, self.PID, lead_job)
        m_running = topic_handovers()
        self.assertEqual([h["handover"] for h in m_running], [{"target": "lead", "phase": "running"}])
        self.assertIn("负责人正在处理", m_running[0]["body"])

        # 3. Legacy pre-lifecycle record without a live job must never show phantom queued; legacy failed/answered still surface.
        now = time.time()
        asks.write_json(asks.record_path(self.state, "om_legacy_orphan"), {
            "job_key": "om_legacy_orphan", "topic_id": self.lead, "chat_id": CHAT, "state": "sent",
            "at": now - 600, "butler_job": "om_purged_job",
        })
        asks.write_json(asks.record_path(self.state, "om_legacy_fail"), {
            "job_key": "om_legacy_fail", "topic_id": TOPIC, "chat_id": CHAT, "state": "failed", "at": now - 500,
        })
        self.assertEqual([h["handover"]["phase"] for h in lead_handovers()], ["waiting_user", "done"])
        topic_phases = [h["handover"]["phase"] for h in topic_handovers()]
        self.assertIn("failed", topic_phases)

    def test_collect_hot_rebuilds_idle_lead_and_topic_when_handover_changes(self):
        from covey.app.web import web_collect

        butler_tid = butler.butler_topic_id(CHAT)
        now = time.time()
        upsert_job_record(self.state, "om_idle_lead", status="done", verified_reply_authorized=True, job_id=120,
                          topic_id=self.lead, chat_id=CHAT, message_id="om_idle_lead", updated_at=now - 120)
        env = SimpleNamespace(state_dir=str(self.state), runtime=SimpleNamespace(access=self.access),
                              topics=SimpleNamespace(apps={}, default=""))
        col = web_collect.Collector(env, None, lambda _msg: None)
        col.collect_hot(CHAT, now)
        # First quick look saw no handover; lead is idle and not built.
        self.assertNotIn(self.lead, [t for t, _, _ in col.groups])

        # Butler handover record appears with queued job -> next quick look immediately touches and builds idle lead.
        upsert_job_record(self.state, "om_b_hot", status="queued", job_id=121, topic_id=butler_tid, chat_id=CHAT,
                          message_id="om_b_hot")
        asks.write_json(asks.record_path(self.state, "om_idle_lead"), {
            "job_key": "om_idle_lead", "topic_id": self.lead, "chat_id": CHAT, "from_lead": True,
            "project_id": self.PID, "project_name": "退出唤醒重构", "target": asks.TARGET_BUTLER,
            "ask": "跨专项紧急修样式", "state": "sent", "lifecycle": "queued",
            "butler_job": "om_b_hot", "lifecycle_job": "om_b_hot", "at": now, "lifecycle_at": now,
        })
        items_q = col.collect_hot(CHAT, now + 1)
        lead_turns_q = [it["data"] for it in items_q if it["type"] == "turn" and it["data"].get("topic_key") == self.lead]
        self.assertTrue(any(t.get("handover") == {"target": "butler", "phase": "queued"} for t in lead_turns_q))

        # Butler job flips queued -> running (without rewriting butler-asks json) -> quick look detects live phase change!
        upsert_job_record(self.state, "om_b_hot", status="running")
        items_r = col.collect_hot(CHAT, now + 2)
        lead_turns_r = [it["data"] for it in items_r if it["type"] == "turn" and it["data"].get("topic_key") == self.lead]
        self.assertTrue(any(t.get("handover") == {"target": "butler", "phase": "running"} for t in lead_turns_r))

        # Butler finishes and writes done receipt -> quick look immediately builds and pushes idle lead with done receipt!
        asks.update_lifecycle(
            self.state, "om_idle_lead", self.lead, lifecycle="done", job_key_str="om_b_hot", now=now + 3,
            receipt_line="↩ 管家回复（专项「退出唤醒重构」负责人 转的事）：已交由对应专项处理。",
            answer_line="↩ 管家回复（专项「退出唤醒重构」负责人 转的事）：已交由对应专项处理。",
        )
        items_d = col.collect_hot(CHAT, now + 4)
        lead_turns_d = [it["data"] for it in items_d if it["type"] == "turn" and it["data"].get("topic_key") == self.lead]
        self.assertTrue(any(t.get("handover") == {"target": "butler", "phase": "done"} and "已交由对应专项处理" in t["body"]
                            for t in lead_turns_d))


class HandoverReceiptScanTest(Case):
    """Web sync builds every topic's handover receipts on each look (web_collect.build_ask_receipts → live_receipt): with
    1,000+ requests in main-thread/opened/ and a backlog of pre-lifecycle handovers whose butler turn is done, a look must
    not read main-thread/opened/ at all, and a done handover must cost nothing on the next look (12-06: 38 s a look on
    the live data left the web sync threads stuck and the page stopped updating)."""

    OPENED_FILES = 1200
    LEGACY = 30

    def setUp(self):
        super().setUp()
        from covey.core import butler_opened

        self.butler_opened = butler_opened
        butler_tid = butler.butler_topic_id(CHAT)
        opened = self.state / butler_opened.OPENED
        opened.mkdir(parents=True)
        for idx in range(self.OPENED_FILES):
            (opened / f"{idx:032x}.json").write_text(json.dumps({
                "job_key": f"om_legacy_{idx % self.LEGACY}", "topic_id": f"{idx:032x}", "title": f"话题 {idx}",
                "answer": {"ok": True, "data": {"label": f"T{idx}"}}, "at": 1000.0 + idx}), encoding="utf-8")
        now = time.time()
        self.now = now
        for idx in range(self.LEGACY):  # Handed on before lifecycle tracking: state sent, no lifecycle, the butler turn done.
            key = f"om_legacy_{idx}"
            upsert_job_record(self.state, key, status="done", topic_id=butler_tid, chat_id=CHAT, message_id=key)
            asks.write_json(asks.record_path(self.state, f"om_ask_legacy_{idx}"), {
                "job_key": f"om_ask_legacy_{idx}", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                "butler_job": key, "ask": f"旧事项 {idx}", "at": now - 3600})
        for idx in range(20):  # Settled long ago or answered: never looked up.
            asks.write_json(asks.record_path(self.state, f"om_ask_done_{idx}"), {
                "job_key": f"om_ask_done_{idx}", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                "target": asks.TARGET_BUTLER, "lifecycle": "done", "lifecycle_job": f"om_gone_{idx}",
                "at": now - 600, "lifecycle_at": now - 600})
        for key, status in (("om_live_q", "queued"), ("om_live_r", "running")):
            upsert_job_record(self.state, key, status=status, topic_id=butler_tid, chat_id=CHAT, message_id=key)
            asks.write_json(asks.record_path(self.state, f"om_ask_{key}"), {
                "job_key": f"om_ask_{key}", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                "target": asks.TARGET_BUTLER, "lifecycle": "queued", "butler_job": key, "lifecycle_job": key,
                "ask": f"在跑的事 {status}", "at": now - 30, "lifecycle_at": now - 30})

    def raw(self):
        from covey.app.web import web_collect

        return web_collect._ask_records_from_files(sorted((self.state / asks.FOLDER).glob("*.json")))

    def opened_reads(self):
        real = self.butler_opened.read_object
        calls = []

        def spy(path, *args, **kwargs):
            calls.append(path)
            return real(path, *args, **kwargs)

        self.enterContext(mock.patch.object(self.butler_opened, "read_object", side_effect=spy))
        return calls

    def test_web_receipts_never_scan_opened_and_skip_done_handovers_next_look(self):
        from covey.app.web import web_collect

        raw = self.raw()
        reads = self.opened_reads()
        done_jobs = set()
        begun = time.perf_counter()
        first = web_collect.build_ask_receipts(raw, state=self.state, now=self.now, done_jobs=done_jobs)
        first_s = time.perf_counter() - begun
        self.assertEqual(reads, [])
        self.assertEqual(done_jobs, {f"om_legacy_{idx}" for idx in range(self.LEGACY)})
        phases = sorted(row["phase"] for row in first.get(TOPIC, ()))
        self.assertEqual(phases, ["queued", "running"])
        self.assertLess(first_s, 2.0)

        real_find = asks.find_job_record
        looked = []
        with mock.patch.object(asks, "find_job_record", side_effect=lambda st, ref: looked.append(ref) or real_find(st, ref)):
            begun = time.perf_counter()
            again = web_collect.build_ask_receipts(raw, state=self.state, now=self.now, done_jobs=done_jobs)
            again_s = time.perf_counter() - begun
        self.assertEqual(again, first)
        self.assertEqual(sorted(set(looked)), ["om_live_q", "om_live_r"])  # O(handovers in flight), not O(all records).
        self.assertLess(again_s, 0.2)
        self.assertEqual(reads, [])

    def test_live_receipt_never_walks_opened_topics(self):
        with mock.patch.object(asks, "opened_topics_for_chain", side_effect=AssertionError("scanned main-thread/opened")):
            for _, record in self.raw():
                asks.live_receipt(self.state, record, now=self.now)
        # Whoever wants the opened topics of a done handover (reconcile, the lead's state pack) still gets them.
        record = read_object(asks.record_path(self.state, "om_ask_legacy_3"))
        phase, detail = asks.live_lifecycle(self.state, record)
        self.assertEqual(phase, "done")
        self.assertEqual(len(detail["opened"]), self.OPENED_FILES // self.LEGACY)

    def test_opened_scans_parse_each_file_once_until_it_changes(self):
        reads = self.opened_reads()
        self.assertEqual(len(self.butler_opened.by_job(self.state, "om_legacy_1")), self.OPENED_FILES // self.LEGACY)
        self.assertEqual(len(reads), self.OPENED_FILES)
        reads.clear()
        rows = self.butler_opened.by_job(self.state, "om_legacy_1")
        self.assertEqual(reads, [])
        rows[0][1]["title"] = "调用方改了自己的那份"
        token = rows[1][0]
        path = self.state / self.butler_opened.OPENED / f"{token}.json"
        self.butler_opened.save(path, {**read_object(path), "title": "改过的标题"})
        rows = dict(self.butler_opened.by_job(self.state, "om_legacy_1"))
        self.assertEqual([p.name for p in reads], [f"{token}.json"])
        self.assertEqual(rows[token]["title"], "改过的标题")
        self.assertNotEqual(rows[next(iter(rows))]["title"], "调用方改了自己的那份")

    def test_steady_build_ask_receipts_caches_settled_records_and_runs_in_milliseconds(self):
        """With 100 settled history handovers plus 2 active handovers, steady-state build_ask_receipts must reuse cached
        entries for settled records (zero receipt_handed calls or topic.json deepcopies) and stay within milliseconds,
        while invalidating immediately when opened_at moves or a record changes."""
        from types import SimpleNamespace
        from covey.app.web import web_collect
        from covey.core import projects

        pid = "pcache01"
        lead = "leadcache01"
        rec = projects.new_record(chat_id=CHAT, name="缓存验证专项", goal="验证热同步缓存")
        rec["id"] = pid
        rec["lead_topic_id"] = lead
        projects.create(self.state, rec)
        for idx in range(100):
            bjob = f"om_done_b_{idx}"
            asks.write_json(self.state / self.butler_opened.OPENED / f"done_{idx:03d}.json", {
                "job_key": bjob, "chat_id": CHAT, "lead_topic_id": lead, "project_id": pid,
                "answer": {"ok": True, "data": {"project_id": pid, "lead_topic_id": lead}},
                "at": self.now - 1000 + idx,
            })
            asks.write_json(asks.record_path(self.state, f"om_settled_{idx}"), {
                "job_key": f"om_settled_{idx}", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent",
                "target": asks.TARGET_BUTLER, "lifecycle": "done", "butler_job": bjob, "lifecycle_job": bjob,
                "answered_line": f"↩ 管家回复：已完成 {idx}", "answered_at": self.now - 500 + idx,
                "at": self.now - 600 + idx, "lifecycle_at": self.now - 500 + idx,
            })
        asks_dir = self.state / asks.FOLDER
        old_ns = int((self.now - 10.0) * 1e9)
        os.utime(asks_dir, ns=(old_ns, old_ns))
        os.utime(self.state / self.butler_opened.OPENED, ns=(old_ns, old_ns))

        env = SimpleNamespace(state_dir=str(self.state), runtime=None, topics=SimpleNamespace(apps={}))
        collector = web_collect.Collector(env)
        # 1. Cold look_begins must load projects BEFORE look_inputs/read_butler_answers so project_of uses memory, not disk.
        disk_project_reads = []
        real_read_record = projects.read_record
        with mock.patch.object(projects, "read_record", side_effect=lambda st, p: disk_project_reads.append(p) or real_read_record(st, p)):
            collector.look_begins(CHAT, self.now)
        self.assertIn(pid, collector.projects)
        self.assertEqual(disk_project_reads, [], "look_begins must read_projects before receipt_handed so project_of does not fall back to disk")

        # 2. Steady-state read_butler_answers: settled 100 records must NOT rerun receipt_handed; only active records run.
        handed_calls = []
        real_rh = collector.receipt_handed
        with mock.patch.object(collector, "receipt_handed", side_effect=lambda st, r: handed_calls.append(r.get("job_key")) or real_rh(st, r)):
            begun = time.perf_counter()
            steady = collector.read_butler_answers(self.state)
            steady_ms = (time.perf_counter() - begun) * 1000.0
        self.assertEqual([k for k in handed_calls if str(k).startswith("om_settled_")], [],
                         "settled records must not rerun receipt_handed on steady ticks")
        self.assertLess(steady_ms, 50.0, f"steady read_butler_answers took {steady_ms:.2f} ms")
        settled_rows = [r for r in steady.get(TOPIC, ()) if "已完成 0" in r.get("line", "")]
        self.assertTrue(settled_rows and settled_rows[0].get("handed"), "cached settled receipt must preserve handed targets")

        # 3. Moving opened folder invalidates settled handed cache and picks up newly added targets.
        asks.write_json(self.state / self.butler_opened.OPENED / "new_open.json", {
            "job_key": "om_done_b_0", "chat_id": CHAT, "topic_id": "t_extra_99",
            "answer": {"ok": True, "data": {"label": "T99"}}, "at": self.now,
        })
        new_ns = int((self.now - 5.0) * 1e9)
        os.utime(self.state / self.butler_opened.OPENED, ns=(new_ns, new_ns))
        collector.room.refresh(self.state)
        refreshed = collector.read_butler_answers(self.state)
        row0 = next(r for r in refreshed.get(TOPIC, ()) if "已完成 0" in r.get("line", ""))
        self.assertIn("t_extra_99", [h["key"] for h in row0.get("handed") or ()])

        # 4. collect_pass must call look_inputs at most once (no duplicate call when sent is given).
        calls = []
        real_li = collector.look_inputs
        with mock.patch.object(collector, "look_inputs", side_effect=lambda *a, **kw: calls.append(1) or real_li(*a, **kw)):
            collector.collect_pass(CHAT, self.now + 1, full=True, sent={})
        self.assertEqual(len(calls), 1, "collect_pass must not call look_inputs twice in one step")


if __name__ == "__main__":
    unittest.main()
