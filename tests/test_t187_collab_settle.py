"""T187 S9 regressions: visible failure state on collab continuation non-enqueue and history deduplication."""
from __future__ import annotations

import json
import os
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.world import UnifiedCase
from covey.app.collab import collab_flow
from covey.cards import collab_card
from covey.core import collab, turn_source
from covey.core import collab_records as records
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import context_for_job, find_job_record, job_key, upsert_job_record
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import write_json
from covey.core.topics import load_topic, topic_file

SESSION = "11111111-2222-4333-8444-555555555555"


def _history_ids(path: Path) -> list[str]:
    if not path.is_file():
        return []
    found = []
    for line in history_lines(path):
        item = json.loads(line)
        if item.get("message_id"):
            found.append(str(item["message_id"]))
    return found


class TestS9CollabReplyFailureAndReconcile(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))
        self.app.runtime.access.agent_chat = lambda chat, group=None: chat == "chat"
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("", ""))
        self.state = self.ctx.state_dir
        self.flow = self.app.collab

    def _topic(self, mid: str) -> str:
        with mock.patch("covey.app.submission.start_at_once", return_value=False):
            self.receive(mid, "initial " + mid)
        _, ctx = self.route(mid)
        self.app.topics.select_harness(ctx, "chat", "claude")
        app, ctx = self.route(mid)
        app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
        job = self.app.runtime.jobs.queue.get_nowait()
        upsert_job_record(self.state, job.message_id, status="done", prompt_uuid="u-" + mid,
                          prompt_session=SESSION, final_text="T done " + mid)
        self.app.runtime.unregister_reply_job(job)
        (topic_file(self.state, ctx.topic_id).parent / "claude_session_id").write_text(SESSION)
        return ctx.topic_id

    def _label(self, topic: str) -> str:
        return f"T{load_topic(self.state, topic)['topic_number']}"

    def _queued(self) -> list:
        jobs = []
        while not self.app.runtime.jobs.queue.empty():
            jobs.append(self.app.runtime.jobs.queue.get_nowait())
        return jobs

    def _start_and_get_ask_job(self):
        helper, integrator = self._topic("om_h"), self._topic("om_i")
        key = "om_root"
        checkpoint = self.state / "checkpoints" / f"{key}.json"
        asks = [{"to": self._label(helper), "question": "确认下方案"}]
        write_json(checkpoint, {"phase": "完成", collab_flow.FIELD: asks}, ensure_ascii=False)
        append_history(topic_file(self.state, integrator).parent / "history.jsonl",
                       "user", "问问对方", {"message_id": key})
        upsert_job_record(self.state, key, status="done", verified_reply_authorized=True, job_id=50,
                          topic_id=integrator, chat_id="chat", message_id=key, sender_id="owner",
                          user_text="问问对方", checkpoint_path=str(checkpoint), backend="claude", harness_id="claude")
        rec = find_job_record(self.state, key)
        self.flow.after_runner(SimpleNamespace(message_id=rec["message_id"], job_id=rec["job_id"]), self.ctx)
        [ask_job] = self._queued()
        return helper, integrator, ask_job

    def _finish_ask(self, ask_job, text: str = "结论是采用方案 B"):
        app = self.app.apps[ask_job.harness_id]
        ctx = context_for_job(app.harness.context, ask_job)
        ask_job.bridge_run_id = str(uuid.uuid4())
        reply = VerifiedRootReply(backend="claude", run_id=ask_job.bridge_run_id,
                                  session_id="22222222-2222-4333-8444-555555555555",
                                  boundary=("u1",), message_ids=("a1",), text=text)
        observe_verified_reply(ctx, ask_job, "claude", reply)
        outcome = ExecutionOutcome(status="completed", identity_confirmed=True, cleanup_confirmed=True,
                                   protection_confirmed=True, resume_allowed=True, reply_fingerprint=reply.fingerprint)
        self.assertTrue(authorize_verified_reply(ctx, ask_job, "claude", reply, outcome))
        upsert_job_record(self.state, ask_job.message_id, status="done")
        self.app.runtime.unregister_reply_job(ask_job)
        self.flow.after_runner(ask_job, self.ctx)

    def test_s9_explicit_non_enqueue_fails_once_keeps_replies_and_writes_history_once(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        claude_app = self.app.apps["claude"]
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"

        with mock.patch.object(claude_app.models, "prepare_submission_context",
                               side_effect=ValueError("模型未配置")), \
                mock.patch.object(self.app.messenger, "send_message",
                                  wraps=self.app.messenger.send_message) as send_msg:
            self._finish_ask(ask_job, "结论是采用方案 B")
            base_now = time.time()
            for delta in (collab_flow.LOST + 10, collab_flow.LOST * 3, 1000, collab.WINDOW_SECONDS + 60):
                self.flow.tick(self.ctx, now=base_now + delta)

        [record] = records.records(self.state)
        self.assertEqual(len(record["replies"]), 1)
        reply = record["replies"][0]
        reply_mid = reply["message_id"]
        self.assertEqual(reply["state"], "failed")
        self.assertTrue(reply.get("reason"))
        self.assertEqual(record["asks"][0]["reply"]["text"], "结论是采用方案 B")
        self.assertIsNone(find_job_record(self.state, reply_mid))
        self.assertEqual(self._queued(), [])
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 0)
        view = records.view(record)
        self.assertEqual(view["replies"][0]["state"], "failed")
        self.assertTrue(view["replies"][0].get("reason"))
        self.assertFalse(collab_card.stoppable(view))
        card_json = json.dumps(collab_card.collab_card(view), ensure_ascii=False)
        self.assertIn("续接没有排上", card_json)
        failed_notices = [call for call in send_msg.call_args_list if "续接没能排上" in str(call)]
        self.assertEqual(len(failed_notices), 1)

    def test_s9_precheck_refusal_records_reason_and_stops_retrying(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        claude_app = self.app.apps["claude"]
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"

        with mock.patch.object(claude_app.submission, "precheck", return_value="当前模型不可用") as precheck:
            self._finish_ask(ask_job, "模型不可用时保留答复")
            base_now = time.time()
            self.flow.tick(self.ctx, now=base_now + collab_flow.LOST + 10)
            self.flow.tick(self.ctx, now=base_now + collab_flow.LOST * 3)

        self.assertEqual(precheck.call_count, 1)
        [record] = records.records(self.state)
        reply = record["replies"][0]
        self.assertEqual(reply["state"], "failed")
        self.assertIn("当前模型不可用", reply.get("reason") or "")
        self.assertEqual(_history_ids(hist_path).count(reply["message_id"]), 0)
        view = records.view(record)
        card_json = json.dumps(collab_card.collab_card(view), ensure_ascii=False)
        self.assertIn("当前模型不可用", card_json)

    def test_s9_restart_with_existing_job_does_not_requeue_or_duplicate_history(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"
        self._finish_ask(ask_job, "已有任务不重排")
        [cont_job] = self._queued()
        reply_mid = cont_job.message_id
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)

        upsert_job_record(self.state, reply_mid, status="running")
        self.app.runtime.unregister_reply_job(cont_job)
        now = time.time() + collab_flow.LOST + 30
        self.flow.tick(self.ctx, now=now)
        self.flow.tick(self.ctx, now=now + collab_flow.LOST + 30)
        self.assertEqual(self._queued(), [])
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)
        [record] = records.records(self.state)
        self.assertEqual(record["replies"][0]["state"], "queued")
        self.assertEqual(record["replies"][0].get("job_key"), job_key(reply_mid, cont_job.job_id))

        upsert_job_record(self.state, reply_mid, status="done")
        self.flow.tick(self.ctx, now=now + collab_flow.LOST + 60)
        self.assertEqual(self._queued(), [])
        [record] = records.records(self.state)
        self.assertEqual(record["state"], collab.DONE)
        self.assertEqual(record["replies"][0]["state"], "done")

    def test_s9_restart_without_job_reconciles_intent_and_writes_history_once(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"
        with mock.patch.object(self.flow, "queue_reply", return_value=None):
            self._finish_ask(ask_job, "崩溃前尚未入队")
        [record] = records.records(self.state)
        reply = record["replies"][0]
        reply_mid = reply["message_id"]
        self.assertEqual(reply["state"], "queued")
        self.assertIsNone(find_job_record(self.state, reply_mid))
        append_history(hist_path, "user", "pre-crash line", {"message_id": reply_mid, "chat_id": "chat"})
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)

        self.flow.tick(self.ctx, now=time.time() + collab_flow.LOST + 5)
        [requeued] = self._queued()
        self.assertEqual(requeued.message_id, reply_mid)
        self.assertIsNotNone(find_job_record(self.state, reply_mid))
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)


if __name__ == "__main__":
    unittest.main()
