"""提交前校验 (app/submission.py Submission.precheck): a new turn its topic's model settings refuse is refused before its message
goes into the topic's history or anything is done for it, and why reaches whoever sent it: the web page's op, the topic's
thread, or the chat's top level naming whose task it was. Words from the page are never said in Feishu.

2026-12-08: a lead set to a model without the budget xhigh; each of the owner's words on the page went into the lead's
history (drawn as sent, its ``source_op`` the op's), the op said only 话已记进历史但没有开始, and the private chat got
an unattributed 任务未提交：模型配置无法确认。此模型不支持所选推理档位 at its top level for each of them."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from support.world import TopicFixture
from test_web_sync import BUTLER, CHAT, LEAD, PID, TOPIC, ButlerUnifiedCase, WebCase

from covey.app import submission as submission_module
from covey.app.web import web_ops
from covey.backends.gateway import connection
from covey.core import inbound_ledger, projects
from covey.core.butler import butler_topic_id
from covey.core.topics import topic_number

REASON = "Antigravity 的模型 gemini-4-neon 261118 (Flux) 不支持推理档位 xhigh（它可选：low、medium、high），请换模型或档位后再发"
WORDS = "任务未提交，模型配置有问题：" + REASON


def history(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class WebSayRefusedTest(WebCase):
    """A say from the page to a topic whose next turn its model settings refuse."""

    def setUp(self):
        super().setUp()
        self.app.submission.precheck = mock.Mock(return_value=WORDS)
        self.app.submission.enqueue_chat_job = mock.Mock(return_value=None)  # As the real one answers a refused job.

    def test_the_op_fails_with_why_and_the_topics_history_gets_no_line_of_it(self):
        self.topic()
        path = self.state / "topics" / TOPIC / "history.jsonl"
        before = history(path)
        self.web.op("say", 1, "op-r1", TOPIC, text="接着做吧")
        self.sync.inbox_once()
        self.assertEqual([(r["op_id"], r["state"]) for r in self.web.acks], [("op-r1", "failed")])
        self.assertIn(REASON, self.web.acks[-1]["message"])  # The model, the budget, the budgets it has.
        self.assertNotIn("记进历史", self.web.acks[-1]["message"])
        self.assertEqual(history(path), before)  # No line carrying the op's source_op for the page to draw as sent.
        self.app.submission.enqueue_chat_job.assert_not_called()
        self.assertEqual(self.app.submission.precheck.call_args.args[1:], (CHAT, "web-op-r1"))

    def test_a_finished_projects_lead_stays_finished_and_has_no_line_of_it(self):
        self.env.topics.apps = {"claude": self.app}
        projects.update(self.state, PID, lambda record: record.update(state="done", state_reason="做完了"))
        self.web.op("say", 1, "op-r2", LEAD, text="还在吗")
        self.sync.inbox_once()
        self.assertEqual((self.web.acks[-1]["state"], REASON in self.web.acks[-1]["message"]), ("failed", True))
        self.assertEqual(self.reload()["state"], "done")  # Not opened again by words that never became a turn.
        self.assertEqual(history(self.state / "topics" / LEAD / "history.jsonl"), [])
        self.app.submission.enqueue_chat_job.assert_not_called()

    def test_words_a_running_task_takes_are_not_checked(self):
        self.topic()
        self.jobs[TOPIC] = [SimpleNamespace(job_id=3)]
        self.web.op("say", 1, "op-r3", TOPIC, text="补一句")
        self.sync.inbox_once()
        self.assertEqual(self.app.steered, [(3, "web-op-r3", "补一句")])  # A supplement starts no job of its own.
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.app.submission.precheck.assert_not_called()


class ButlerWebRefusedTest(ButlerUnifiedCase):
    """The page's words to the butler, through the real Bridge, when the butler's turn is refused by its model settings."""

    def test_the_op_fails_with_why_nothing_is_written_and_nothing_is_said_in_feishu(self):
        env = SimpleNamespace(runtime=self.app.runtime, state_dir=self.state, topics=self.app.topics)
        ops = web_ops.Ops(env, self.app.web_message)
        row = {"kind": "say", "op_id": "op-b1", "topic_key": BUTLER, "payload": {"text": "帮我看下账单"}}
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT))
            for app in self.app.topics.apps.values():  # Whichever Harness the butler is on refuses, as a backend's check does.
                stack.enter_context(mock.patch.object(app.models, "prepare_submission_context", side_effect=ValueError(REASON)))
            state, message = ops.run(row)
        self.assertEqual(state, "failed")
        self.assertIn(REASON, message)
        self.assertEqual(self.app.runtime.jobs.topic_jobs(BUTLER, CHAT), [])
        self.assertEqual(history(self.state / "topics" / BUTLER / "history.jsonl"), [])
        self.assertEqual(inbound_ledger.entry(self.state, "web-op-b1")["fate"], "not_queued")
        self.app.messenger.send_message.assert_not_called()
        self.app.messenger.react.assert_not_called()


class FeishuRefusedTest(TopicFixture, unittest.TestCase):
    """A Feishu message, and the Bridge's own turns, refused by the topic's model settings."""

    def setUp(self):
        super().setUp()
        self.receive("om_root", "第一项任务")
        self.topic_id = self.work().topic_id
        self.ctx_topic = self.topic("om_root")
        self.app.messenger.send_message.reset_mock()

    def said(self):
        return [call.args[2] for call in self.app.messenger.send_message.call_args_list]

    def test_a_message_in_the_thread_writes_no_history_line_and_is_told_why_there(self):
        before = history(self.ctx_topic.history_path)
        with mock.patch.object(self.app.models, "prepare_submission_context", side_effect=ValueError(REASON)):
            self.receive("om_next", "接着做", root="om_root", thread="omt_root")
        self.assertTrue(self.app.runtime.jobs.queue.empty())
        self.assertEqual(history(self.ctx_topic.history_path), before)
        self.assertEqual(self.said(), [WORDS])  # In its thread: the thread says whose it is.
        fate = inbound_ledger.entry(self.ctx.state_dir, "om_next")
        self.assertEqual((fate["fate"], fate["why"]), ("not_queued", WORDS))

    def test_at_the_chats_top_level_the_refusal_names_whose_task_it_was(self):
        number = topic_number(self.ctx.state_dir, self.topic_id)
        top = dataclasses.replace(self.ctx_topic, reply_to_message_id="")  # A lead's or a wake-up's: no thread to answer in.
        with mock.patch.object(self.app.models, "prepare_submission_context", side_effect=ValueError(REASON)):
            self.assertEqual(self.app.submission.precheck(top, "oc_chat", "revisit-1"), WORDS)
        self.assertEqual(self.said(), [f"话题 T{number}「第一项任务」的{WORDS}"])

    def test_words_from_the_page_are_refused_without_a_feishu_message(self):
        with mock.patch.object(self.app.models, "prepare_submission_context", side_effect=ValueError(REASON)):
            self.assertEqual(self.app.submission.precheck(self.ctx_topic, "oc_chat", "web-op-9"), WORDS)
            self.assertIsNone(self.app.submission.enqueue_chat_job(self.ctx_topic, "接着做", "oc_chat", "web-op-9"))
        self.assertEqual(self.said(), [])
        self.app.messenger.react.assert_not_called()

    def test_whose_task_names_a_lead_by_its_project_and_the_butler_as_such(self):
        with mock.patch.object(submission_module, "label_title", return_value=("专项", "Covey产品体验优化")):
            self.assertEqual(submission_module.whose_task(self.ctx.state_dir, "f" * 32, "oc_chat"),
                             "专项「Covey产品体验优化」负责人")
        self.assertEqual(submission_module.whose_task(self.ctx.state_dir, butler_topic_id("oc_chat"), "oc_chat"), "管家")
        self.assertEqual(submission_module.whose_task(self.ctx.state_dir, "", "oc_chat"), "")


class BudgetWordsTest(unittest.TestCase):
    def test_a_gateways_refused_budget_names_the_model_the_budget_and_the_ones_it_has(self):
        rows = {"m1": {"supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"}]}}
        gateway = SimpleNamespace(display="Gw", protocol_mode="field")
        with mock.patch.object(connection, "catalog", return_value=rows):
            with self.assertRaisesRegex(ValueError, r"^Gw 的模型 m1 不支持推理档位 xhigh（它可选：low、high），请换模型或档位后再发$"):
                connection.check_model(gateway, "/absolute/state", connection.RESPONSES, "m1", "xhigh")


if __name__ == "__main__":
    unittest.main()
