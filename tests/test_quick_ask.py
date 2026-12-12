"""忙时快问 (core/quick_ask.py, app/steer/quick_ask.py, cards/quick_ask.py, docs/architecture.md 忙时快问, T1213): a question in a
running topic's thread that only asks how it stands is answered by a read-only look in the thread; anything the rules are not
sure of goes on as a 补充, as before; 交给它补充 hands the owner's words on after all."""
from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_topic

from covey.app.steer import quick_ask as qa
from covey.cards import quick_ask as cards
from covey.core import collab, inbound_ledger, quick_ask as rules, turn_source
from covey.core.jobs import upsert_job_record
from covey.core.state import read_object

CHAT, OWNER, TOPIC = "oc_owner", "ou_owner", "d4" * 16


class RulesTest(unittest.TestCase):
    """The rules are held to be sure: a real 补充 taken for a question would never reach the running turn."""

    def test_questions_of_how_it_stands_are_looks(self):
        for text in ("进度怎么样了", "进度怎么样了？", "现在到哪一步了", "还要多久", "跑完了吗", "结论是什么？", "卡住了吗",
                     "做到哪了", "现在什么情况", "在干嘛呢", " 结果呢 ", "汇报一下进度"):
            with self.subTest(text):
                self.assertTrue(rules.status_query(text))

    def test_anything_that_changes_the_work_or_is_not_sure_goes_on_as_a_supplement(self):
        for text in ("进度怎么样了，顺便把表格改成三列", "别改那个文件", "先停一下，进度怎么样", "跑完了吗？跑完就部署",
                     "进度怎么样了。另外加一列", "还要多久？能不能先跑小样本", "结论是什么，记得写进文档",
                     "为什么这么慢", "T518 进度怎么样了", "看下 /absolute/log 进度", "进度怎么样了 https://x.example/a",
                     "以后先报进度", "立刻说一下进度", "继续", "好的", "", "进度" * 30,
                     "结论是什么\n再跑一次", "现在到哪一步了，要不要重新跑", "进度怎么样了，有问题吗",
                     # The review's (T1213): a condition or a second clause is an instruction, never a look.
                     "做完了吗？做完了就提MR", "好了吗？好了就发群里", "进度怎么样了，没进展就kill掉重启", "同步一下进度到群里",
                     "进度条要显示百分比", "进展如何？还要多久？", "进度 怎么样了 发我"):
            with self.subTest(text):
                self.assertFalse(rules.status_query(text))


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, topic_number=518, title="RLAC 质检", root_id="om_root",
                    harness_id="claude")
        self.logs = []
        self.running = SimpleNamespace(job_id=41, message_id="om_run", timings={"backend_requested": time.time() - 900},
                                       cancel_event=threading.Event(), answer_finalized=False, execution_started=True,
                                       backend_control=SimpleNamespace(), cancelled_before_start=False)
        self.jobs = SimpleNamespace(topic_jobs=lambda topic, chat: [self.running] if topic == TOPIC else [])
        self.access = SimpleNamespace(is_owner=lambda sender: sender == OWNER, agent_chat=lambda chat, group=None: chat == CHAT)
        self.runtime = SimpleNamespace(access=self.access, jobs=self.jobs, log=self.logs.append, in_runner=False,
                                       owner_open_id=OWNER)
        self.sent, self.patched, self.reacted = [], [], []

        def send_message(profile, chat, text, key, **kwargs):
            self.sent.append({"chat": chat, "text": text, "key": key, **kwargs})
            kwargs["on_card"]("om_card")
            return True
        self.messenger = SimpleNamespace(send_message=send_message, react=lambda p, m, e: self.reacted.append((m, e)) or "r",
                                         patch_card=lambda p, m, card: self.patched.append((m, card)) or True)
        self.voice = SimpleNamespace(safe_key=lambda key: key, key=lambda *parts: "-".join(map(str, parts)))
        self.collab = SimpleNamespace(reply_text=mock.Mock(return_value="在跑第 3/5 步：10 个 Bench 静态跑完 6 个，预计 20 分钟。"))
        self.topics = SimpleNamespace(apps={}, target=mock.Mock(return_value=None))
        self.quick = qa.QuickAsk(self.runtime, self.topics, self.messenger, self.voice, self.collab)
        self.queued = []
        self.queue = self.enterContext(mock.patch.object(
            self.quick, "queue", side_effect=lambda ctx, record, running: self.queued.append(record) or SimpleNamespace(job_id=9)))
        self.enterContext(mock.patch.object(qa.checks, "participant", return_value=collab.Participant(TOPIC, collab.TOPIC)))
        self.refusal = self.enterContext(mock.patch.object(qa.checks, "helper_refusal", return_value=""))
        self.ctx = SimpleNamespace(state_dir=self.state, profile="prof", topic_id=TOPIC)

    def event(self, message="om_q", text="进度怎么样了", sender=OWNER, chat=CHAT):
        return {"chat_id": chat, "sender_id": sender, "message_id": message, "content": text}

    def take(self, text="进度怎么样了", **fields):
        event = self.event(text=text, **fields)
        return self.quick.take(None, self.ctx, event, text)

    def record(self, message="om_q"):
        return qa.read(self.state, qa.look_id(TOPIC, message))


class TakeTest(Case):
    def test_a_question_of_the_owner_while_the_topic_runs_long_is_taken_once(self):
        self.assertTrue(self.take())
        record = self.record()
        self.assertEqual((record["state"], record["job"], record["topic"], record["message_id"]), (qa.ASKED, 41, TOPIC, "om_q"))
        self.assertEqual(record["ask_message"], collab.ask_message(record["id"]))
        self.assertEqual(len(self.queued), 1)
        self.assertEqual(self.reacted, [("om_q", "OnIt")])
        self.assertIn("quick_ask", str(inbound_ledger.entry(self.state, "om_q")))
        self.assertTrue(self.take())  # The same message again: its look is there, nothing queued twice.
        self.assertEqual(len(self.queued), 1)

    def test_what_is_not_sure_goes_on_as_before(self):
        cases = {"not a question": dict(text="顺便把表格改成三列"), "not the owner": dict(sender="ou_other"),
                 "not the private chat": dict(chat="oc_group")}
        for name, fields in cases.items():
            with self.subTest(name):
                self.assertFalse(self.take(**fields))
        self.refusal.return_value = "T518 使用的 DeepSeek Harness 暂不支持只读咨询"
        self.assertFalse(self.take())
        self.refusal.return_value = ""
        with mock.patch.object(qa.checks, "participant", return_value=collab.Participant(TOPIC, collab.LEAD, "p" * 16)):
            self.assertFalse(self.take())
        self.assertEqual(self.queued, [])

    def test_only_beside_a_task_running_for_a_minute_at_least(self):
        self.running.timings = {"backend_requested": time.time() - 20}
        self.assertFalse(self.take())
        self.jobs.topic_jobs = lambda topic, chat: []
        self.assertFalse(self.take())
        self.assertEqual(self.queued, [])

    def test_off_with_collab_off_and_in_a_runner(self):
        with mock.patch.dict(os.environ, {turn_source.SWITCH: "0"}):
            self.assertFalse(self.take())
        self.runtime.in_runner = True
        self.assertFalse(self.take())
        self.assertEqual(self.queued, [])

    def test_one_look_at_a_time(self):
        self.assertTrue(self.take())
        self.assertFalse(self.take(message="om_q2", text="还要多久"))
        self.assertEqual(len(self.queued), 1)

    def test_a_look_not_queued_leaves_the_message_to_go_on(self):
        self.queue.side_effect = lambda ctx, record, running: None
        self.assertFalse(self.take())
        self.assertEqual(self.record()["state"], cards.FAILED)
        self.queue.side_effect = OSError("disk")
        self.assertFalse(self.take(message="om_q3"))
        self.assertIn("quick ask not queued", "\n".join(self.logs))


class SettleTest(Case):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.take())
        self.look = self.record()

    def ended(self, status="done"):
        return upsert_job_record(self.state, self.look["ask_message"], status=status, job_id=9, topic_id="collab-x",
                                 chat_id=CHAT, message_id=self.look["ask_message"],
                                 turn_source=turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_OWNER,
                                                              collab=self.look["id"], ask=self.look["id"]))

    def test_the_answer_goes_to_the_thread_once_saying_it_is_a_read_only_look(self):
        job = self.ended()
        self.assertTrue(self.quick.settle(self.ctx, job))
        self.assertEqual(len(self.sent), 1)
        sent = self.sent[0]
        self.assertEqual((sent["chat"], sent["reply_to_message_id"]), (CHAT, "om_root"))
        card = str(sent["card"])
        for words in ("只读快查", "没有打断在跑的 #41", "10 个 Bench 静态跑完 6 个", "你这句话也没有交给它", "交给它补充", cards.HAND_KIND):
            self.assertIn(words, card)
        self.assertEqual(self.record()["state"], cards.ANSWERED)
        self.assertIn(("om_q", "DONE"), self.reacted)
        self.assertTrue(self.quick.settle(self.ctx, job))  # Settled once: no second card.
        self.quick.tick(self.ctx)
        self.assertEqual(len(self.sent), 1)

    def handing(self):
        app = SimpleNamespace(handle_event=mock.Mock())
        self.topics.target.return_value = (app, SimpleNamespace(topic_id=TOPIC), {})
        return app

    def test_a_look_that_did_not_answer_hands_the_words_on_at_once_and_says_so(self):
        app = self.handing()
        self.collab.reply_text.return_value = ""
        self.quick.settle(self.ctx, self.ended("failed"))
        app.handle_event.assert_called_once()
        self.assertIs(app.handle_event.call_args.kwargs["again"], True)
        card = str(self.sent[0]["card"])
        self.assertIn("没查到：这一轮停住了，没答完", card)
        self.assertIn("已把你这句话交给 T518", card)
        self.assertNotIn(cards.HAND_KIND, card)  # Handed on already: no button.
        record = self.record()
        self.assertEqual(record["state"], cards.FAILED)
        self.assertTrue(record["handed_at"])

    def test_an_answer_whose_card_did_not_go_hands_the_words_on_never_lost(self):
        app = self.handing()
        self.messenger.send_message = lambda *args, **kwargs: False
        self.quick.settle(self.ctx, self.ended())
        app.handle_event.assert_called_once()
        self.assertTrue(self.record()["handed_at"])
        self.quick.tick(self.ctx)
        app.handle_event.assert_called_once()

    def test_another_asks_turn_is_not_a_looks(self):
        other = {"status": "done", "turn_source": turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_TOPIC,
                                                                     collab="c" * 16, ask="a")}
        self.assertFalse(self.quick.settle(self.ctx, other))

    def test_the_tick_settles_a_turn_that_ended_unseen_and_one_that_never_ran(self):
        self.ended()
        self.quick.tick(self.ctx)
        self.assertEqual(self.record()["state"], cards.ANSWERED)
        app = self.handing()
        self.assertTrue(self.take(message="om_q4", text="还要多久"))
        self.quick.tick(self.ctx, now=time.time() + qa.LOST_SECONDS + 1)
        self.assertEqual(self.record("om_q4")["state"], cards.FAILED)
        self.assertIn("没跑起来", str(self.sent[-1]["card"]))
        self.assertEqual(app.handle_event.call_args.args[0]["message_id"], "om_q4")


class HandTest(Case):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.take())
        self.qid = self.record()["id"]
        self.quick.finish(self.ctx, self.qid, "", "在跑第 3/5 步", "")  # Answered: its card has the button.
        self.app = SimpleNamespace(handle_event=mock.Mock())
        self.topics.target.return_value = (self.app, SimpleNamespace(topic_id=TOPIC), {})

    def click(self, owner=True, event_id="ev1", qid=None):
        return self.quick.claim(self.ctx, {"event_id": event_id, "message_id": "om_card", "chat_id": CHAT},
                                {"kind": cards.HAND_KIND, "quick": qid or self.qid}, owner)

    def test_hand_on_sends_the_owners_message_as_it_came_without_a_look_once(self):
        self.assertEqual(self.click(), "quick_hand")
        self.app.handle_event.assert_called_once()
        event, = self.app.handle_event.call_args.args[:1]
        self.assertEqual((event["message_id"], event["content"]), ("om_q", "进度怎么样了"))
        self.assertIs(self.app.handle_event.call_args.kwargs["again"], True)
        message, card = self.patched[-1]
        self.assertEqual(message, "om_card")
        self.assertIn("已把你这句话交给 T518", str(card))
        self.assertNotIn(cards.HAND_KIND, str(card))
        self.assertEqual(self.click(event_id="ev2"), "quick_handed")
        self.app.handle_event.assert_called_once()

    def test_only_the_owner_each_click_once_and_a_bad_value_is_refused(self):
        self.assertEqual(self.click(owner=False), "owner_only")
        self.assertEqual(self.click(event_id="ev3", qid="../x"), "quick_bad_value")
        self.assertIsNone(self.quick.claim(self.ctx, {"event_id": "e"}, {"kind": "bridge_steer_status"}, True))
        self.app.handle_event.assert_not_called()

    def test_a_topic_that_cannot_take_it_now_is_said(self):
        self.topics.target.return_value = None
        self.assertEqual(self.click(), "quick_hand")
        self.assertIn("没交出去", str(self.patched[-1][1]))


class QueueTest(Case):
    """The look's turn: a 协作 ask's in its own 咨询通道, told the question and the running task's live progress."""

    def test_the_turn_is_an_ask_in_a_channel_of_its_own_with_the_live_progress(self):
        self.queue.side_effect = None
        self.quick.queue = qa.QuickAsk.queue.__get__(self.quick)
        enqueue = mock.Mock(return_value=SimpleNamespace(job_id=9))
        contexts = []

        def event_context(base, event):
            channel = qa.collab.channel_id(qa.look_id(TOPIC, "om_q"), TOPIC)
            contexts.append(event)
            return SimpleNamespace(topic_id=channel, history_path=self.state / "topics" / channel / "history.jsonl")
        self.topics.apps["claude"] = SimpleNamespace(harness=SimpleNamespace(context=SimpleNamespace()),
                                                    submission=SimpleNamespace(precheck=lambda *a, **k: "", event_context=event_context,
                                                                               enqueue_chat_job=enqueue))
        with mock.patch.object(qa.stuck_check, "facts", return_value={}), \
                mock.patch.object(qa.stuck_check, "facts_lines", return_value=["阶段：跑 Bench（3/5 步）"]):
            self.assertTrue(self.take())
        look = self.record()
        target, text, chat, message = enqueue.call_args.args
        self.assertEqual((chat, message), (CHAT, look["ask_message"]))
        self.assertTrue(collab.own_message(message))
        self.assertTrue(collab.is_channel(target.topic_id))
        source = enqueue.call_args.kwargs["source"]
        self.assertEqual((turn_source.kind({"turn_source": source}), source["collab"]), (turn_source.ASK, look["id"]))
        self.assertTrue(turn_source.behavior({"turn_source": source}).read_only)
        for words in ("[Bridge 只读快查]", "#41", "用户的问题：\n进度怎么样了", "阶段：跑 Bench（3/5 步）"):
            self.assertIn(words, text)
        channel = read_object(self.state / "topics" / target.topic_id / "topic.json")
        self.assertEqual((channel["collab_channel"]["helper"], channel["harness_id"]), (TOPIC, "claude"))
        self.assertNotIn("进度怎么样了", (self.state / "topics" / TOPIC / "history.jsonl").read_text()
                         if (self.state / "topics" / TOPIC / "history.jsonl").exists() else "")

    def test_collaborations_settle_hands_a_looks_turn_to_it(self):
        from covey.app.collab.collab_flow import Collaboration
        flow = Collaboration(self.runtime, self.topics, self.messenger, self.voice)
        flow.quick = SimpleNamespace(settle=mock.Mock(return_value=True), tick=mock.Mock())
        self.assertTrue(self.take())
        look = self.record()
        upsert_job_record(self.state, look["ask_message"], status="done", job_id=9, chat_id=CHAT,
                          message_id=look["ask_message"],
                          turn_source=turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_OWNER,
                                                       collab=look["id"], ask=look["id"]))
        with mock.patch.object(flow, "settle_ask") as settle_ask:
            flow._after_runner(SimpleNamespace(message_id=look["ask_message"], job_id=9), self.ctx)
        flow.quick.settle.assert_called_once()
        settle_ask.assert_not_called()
        flow.tick(self.ctx, now=1.0)
        flow.quick.tick.assert_called_once()


class CardTest(unittest.TestCase):
    def test_the_kind_is_the_bridges_before_topic_routing(self):
        from covey.app.card_actions import ACTIONS, BOT_ONLY
        from covey.app.unified import UnifiedBridgeApp
        self.assertIn(cards.HAND_KIND, ACTIONS)
        self.assertNotIn(cards.HAND_KIND, BOT_ONLY)
        self.assertIn("quick_ask", UnifiedBridgeApp.PANELS)
        self.assertIn("quick_ask", UnifiedBridgeApp.PARTS)


if __name__ == "__main__":
    unittest.main()
