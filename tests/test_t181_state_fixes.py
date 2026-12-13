"""T181 regression tests for S1, S2, S3, S10 (T179 batch 1 P1 state & queue fixes).

- S1: web answer ack failure must not drop after_ack continuation callback.
- S2: waiting job and SET_ASIDE question must not be marked continued/answered before new job is durably queued.
- S3: queued inputs must stay durably in queued-inputs.json as dispatching until job is recoverable, with restart reconciliation and steer concurrency safety.
- S10: auto-drain must respect web_ended.holds so ended topics are not reopened by stale queued inputs.
"""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from unittest import mock

from covey.app import card_lanes, detached
from covey.cards.question_cards import RESTORE_KIND, SET_ASIDE
from covey.core import queued_inputs, web_ended
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.state import read_object, write_json

from test_set_aside import SetAsideFixture
from test_web_sync import CHAT, TOKEN, TOPIC, WebCase


class S1WebAnswerAckFailureTest(WebCase):
    """S1: web answer ack failure (before DB write or lost response) must still run after_ack continuation once."""

    def _setup_answer_op(self, op_id="op-ans-1", seq=1):
        self.topic(status="waiting_user")
        self.question()
        self.continued = []
        self.ack_order = []

        def fake_submit_answer(ctx, chat, token, fields, event_id):
            path = self.state / "questions" / f"{token}.json"
            row = read_object(path)
            write_json(path, {**row, "status": "submitting"})

            def continue_job():
                self.ack_order.append("follow_up")
                self.continued.append((token, event_id))
                cur = read_object(path)
                write_json(path, {**cur, "status": "answered", "delivery_state": "queued", "continuation_job_id": 99})

            card_lanes.after_ack(continue_job)

        self.app.questions.submit_answer = fake_submit_answer
        self.web.op("answer", seq, op_id, TOPIC, token=TOKEN, answers={"q1": ["A"]})

    def _wait_lanes(self, timeout=5.0):
        deadline = time.monotonic() + timeout
        while self.sync.op_lanes.lanes and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(self.sync.op_lanes.lanes)

    def test_ack_failure_before_db_write_still_queues_continuation_once(self):
        self._setup_answer_op("op-s1-before", 1)
        real_request = self.sync.client.request
        failed_once = {"done": False}

        def flaky_request(method, path, body=None):
            if method == "POST" and path == "/sync/ack" and not failed_once["done"]:
                failed_once["done"] = True
                raise ConnectionError("network down before db write")
            return real_request(method, path, body)

        self.sync.client.request = flaky_request
        with self.assertRaises(ConnectionError):
            self.sync.inbox_once()
        self._wait_lanes()

        # Continuation must have run once even though the first ack raised before DB write.
        self.assertEqual(len(self.continued), 1)
        saved_q = read_object(self.state / "questions" / f"{TOKEN}.json")
        self.assertEqual(saved_q.get("status"), "answered")

        # Next inbox_once retries the ack from ledger without re-running continuation.
        self.sync.inbox_once()
        self._wait_lanes()
        self.assertEqual(len(self.continued), 1)
        self.assertEqual([a["op_id"] for a in self.web.acks], ["op-s1-before"])
        self.assertEqual(self.web.acks[0]["state"], "done")

        # Another pass / duplicate delivery still does not re-trigger continuation.
        self.sync.inbox_once()
        self._wait_lanes()
        self.assertEqual(len(self.continued), 1)

    def test_ack_response_lost_after_db_write_still_queues_continuation_once(self):
        self._setup_answer_op("op-s1-lost", 2)
        real_request = self.sync.client.request
        lost_once = {"done": False}

        def flaky_request(method, path, body=None):
            result = real_request(method, path, body)
            if method == "POST" and path == "/sync/ack" and not lost_once["done"]:
                lost_once["done"] = True
                raise TimeoutError("response lost after db write")
            return result

        self.sync.client.request = flaky_request
        with self.assertRaises(TimeoutError):
            self.sync.inbox_once()
        self._wait_lanes()

        self.assertEqual(len(self.continued), 1)
        saved_q = read_object(self.state / "questions" / f"{TOKEN}.json")
        self.assertEqual(saved_q.get("status"), "answered")

        # Retry ack succeeds and does not re-trigger continuation.
        self.sync.inbox_once()
        self._wait_lanes()
        self.assertEqual(len(self.continued), 1)

    def test_successful_ack_still_runs_before_follow_up_callback(self):
        self._setup_answer_op("op-s1-ok", 3)
        real_request = self.sync.client.request

        def recording_request(method, path, body=None):
            if method == "POST" and path == "/sync/ack":
                self.ack_order.append("ack")
            return real_request(method, path, body)

        self.sync.client.request = recording_request
        self.sync.inbox_once()
        self._wait_lanes()
        self.assertEqual(self.ack_order, ["ack", "follow_up"])
        self.assertEqual(len(self.continued), 1)


class S2SubmissionOrderTest(SetAsideFixture, unittest.TestCase):
    """S2: waiting job and SET_ASIDE question must stay untouched when new job fails before durable enqueue."""

    def test_record_job_state_failure_keeps_waiting_job_and_set_aside_question(self):
        self.click()
        self.assertEqual(self.saved()["status"], SET_ASIDE)

        def fail_record(*args, **kwargs):
            raise OSError("disk full on job record")

        with mock.patch.object(self.app.submission, "record_job_state", side_effect=fail_record):
            with self.assertRaises(OSError):
                self.receive("om_fail_rec", "继续做", root="om_ask")

        self.assertTrue(self.app.runtime.jobs.queue.empty())
        self.assertEqual(find_job_record(self.ctx_topic.state_dir, self.asking.message_id)["status"], "waiting_user")
        self.assertEqual(self.saved()["status"], SET_ASIDE)
        # Owner can still undo 不处理 because nothing was queued.
        self.click(RESTORE_KIND, "ev-undo-after-rec-fail")
        self.assertEqual(self.saved()["status"], "pending")

    def test_enqueue_failure_keeps_waiting_job_and_set_aside_question(self):
        self.click()
        self.assertEqual(self.saved()["status"], SET_ASIDE)

        def fail_enqueue(job, harness):
            raise OSError("disk full on queued file")

        with mock.patch.object(self.app.runtime, "enqueue_reply_job", side_effect=fail_enqueue):
            with self.assertRaises(OSError):
                self.receive("om_fail_enq", "继续做", root="om_ask")

        self.assertTrue(self.app.runtime.jobs.queue.empty())
        failed_new = find_job_record(self.ctx_topic.state_dir, "om_fail_enq")
        self.assertIsNotNone(failed_new)
        self.assertEqual(failed_new["status"], "failed")
        self.assertEqual(find_job_record(self.ctx_topic.state_dir, self.asking.message_id)["status"], "waiting_user")
        self.assertEqual(self.saved()["status"], SET_ASIDE)
        # Owner can still undo 不处理 because new job was not queued.
        self.click(RESTORE_KIND, "ev-undo-after-enq-fail")
        self.assertEqual(self.saved()["status"], "pending")

    def test_crash_after_enqueue_before_confirm_reconciles_on_restart(self):
        self.click()
        self.assertEqual(self.saved()["status"], SET_ASIDE)

        # Simulate process exit right after enqueue_reply_job succeeds, before confirm runs.
        with mock.patch.object(self.app.controls, "confirm_waiting_answer", side_effect=SystemExit("crash")):
            with self.assertRaises(SystemExit):
                self.receive("om_crash_confirm", "继续做", root="om_ask")

        new_rec = find_job_record(self.ctx_topic.state_dir, "om_crash_confirm")
        self.assertIsNotNone(new_rec)
        self.assertEqual(new_rec["status"], "queued")
        # Before restart reconciliation, old records are still waiting_user / set_aside.
        self.assertEqual(find_job_record(self.ctx_topic.state_dir, self.asking.message_id)["status"], "waiting_user")
        self.assertEqual(self.saved()["status"], SET_ASIDE)

        # Restart reconciliation completes old job & set_aside question using the same new job_id/message_id.
        detached.reconcile_pending_continuations(self.ctx_topic.state_dir, log=lambda _: None)
        old_rec = find_job_record(self.ctx_topic.state_dir, self.asking.message_id)
        self.assertEqual(old_rec["status"], "continued")
        self.assertEqual(old_rec["resumed_by"], "om_crash_confirm")
        saved_q = self.saved()
        self.assertEqual(saved_q["status"], "answered")
        self.assertEqual(saved_q["delivery_state"], "delivered")
        self.assertEqual(saved_q["continuation_job_id"], new_rec["job_id"])

        # Idempotent on repeated reconciliation.
        detached.reconcile_pending_continuations(self.ctx_topic.state_dir, log=lambda _: None)
        self.assertEqual(self.saved()["continuation_job_id"], new_rec["job_id"])


class S3QueuedInputsDurabilityTest(WebCase):
    """S3: queued inputs stay in file as dispatching until job is recoverable; restart reconciles by message_id."""

    def test_exit_after_claim_before_enqueue_preserves_item_and_reconciles_back(self):
        self.topic(status="done")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-crash-1", "不要丢我", now=100.0)
        queued_inputs.enqueue_item(self.state, TOPIC, "q-crash-2", "第二条", now=101.0)

        # Simulate hard process exit (os._exit / SIGKILL style: no except handler runs) right before enqueue_chat_job.
        def abort_before_enqueue(*args, **kwargs):
            raise BaseException("simulated hard exit")

        self.app.submission.enqueue_chat_job = abort_before_enqueue
        # Use a custom drain invocation that mimics hard exit by bypassing release on BaseException:
        # Actually, if we inspect the file *inside* enqueue_chat_job before it raises, the item MUST still be on disk!
        seen_on_disk = []

        def inspect_and_exit(*args, **kwargs):
            raw = json.loads(queued_inputs.queue_path(self.state, TOPIC).read_text(encoding="utf-8"))
            seen_on_disk.extend(raw)
            # Mark dispatching pid as a dead/different pid to simulate a new process after restart.
            for row in raw:
                if row.get("id") == "q-crash-1" and isinstance(row.get("dispatching"), dict):
                    row["dispatching"]["pid"] = -1
            queued_inputs.queue_path(self.state, TOPIC).write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            raise KeyboardInterrupt("hard exit")

        self.app.submission.enqueue_chat_job = inspect_and_exit
        with self.assertRaises(KeyboardInterrupt):
            self.sync.ops.drain_queued_inputs(self.state, CHAT)

        # While in flight, q-crash-1 MUST still exist on disk with dispatching metadata.
        self.assertEqual([r["id"] for r in seen_on_disk], ["q-crash-1", "q-crash-2"])
        self.assertTrue(isinstance(seen_on_disk[0].get("dispatching"), dict))
        self.assertEqual(seen_on_disk[0]["dispatching"].get("message_id"), "web-q-crash-1")

        # Simulate restart: write back the exact in-flight snapshot (as if SIGKILL skipped any cleanup).
        queued_inputs.queue_path(self.state, TOPIC).write_text(json.dumps(seen_on_disk, ensure_ascii=False), encoding="utf-8")
        queued_inputs._READ_CACHE.clear()

        # Reconcile on restart: no job record exists -> restored as normal queued item.
        queued_inputs.reconcile_dispatching(self.state, current_pid=os.getpid())
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual([(i["id"], i["text"]) for i in items], [("q-crash-1", "不要丢我"), ("q-crash-2", "第二条")])
        self.assertNotIn("dispatching", items[0])

        # Subsequent drain succeeds and queues exactly once.
        self.app.submission.enqueue_chat_job = self.app.enqueue
        self.assertEqual(self.sync.ops.drain_queued_inputs(self.state, CHAT), [TOPIC])
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-crash-1", "不要丢我")])
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-crash-2"])

    def test_exit_after_job_created_reconciles_by_removing_item(self):
        self.topic(status="done")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-done-1", "已建任务", now=100.0)
        queued_inputs.enqueue_item(self.state, TOPIC, "q-done-2", "下一条", now=101.0)

        claimed = queued_inputs.claim_head(self.state, TOPIC, message_id="web-q-done-1", mode="drain", pid=-1)
        self.assertIsNotNone(claimed)
        # Job record already exists for web-q-done-1 before process crashed.
        upsert_job_record(self.state, "web-q-done-1", job_id=12, topic_id=TOPIC, chat_id=CHAT, status="queued")

        queued_inputs.reconcile_dispatching(self.state, current_pid=os.getpid())
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual([i["id"] for i in items], ["q-done-2"])

    def test_exit_during_uncertain_steer_marks_needs_review_and_does_not_auto_resend(self):
        self.topic(status="done")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-steer-1", "不确定是否送达", now=100.0)
        claimed = queued_inputs.claim_item(self.state, TOPIC, "q-steer-1", message_id="web-op-steer-1", mode="steer", pid=-1)
        self.assertIsNotNone(claimed)

        # No job record and no confirmed delivery record -> uncertain -> needs_review, kept in queue, never auto-drained.
        queued_inputs.reconcile_dispatching(self.state, current_pid=os.getpid())
        items = queued_inputs.list_items(self.state, TOPIC)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["text"], "不确定是否送达")
        self.assertTrue(items[0].get("needs_review"))
        self.assertTrue(queued_inputs.stuck(items[0]))
        self.assertNotIn("dispatching", items[0])

        # Auto-drain skips it.
        self.assertEqual(self.sync.ops.drain_queued_inputs(self.state, CHAT), [])
        self.assertEqual(self.app.queued, [])

    def test_steer_reconcile_uses_real_interaction_deliveries_contract(self):
        """S3 contract: reconcile_dispatching reads interaction-deliveries/ via delivery_path & mid for sent/read/refused/uncertain."""
        from covey.core.deliveries import delivery_path, delivery_token, save_delivery

        def seed_delivery(item_id: str, mid: str, text: str, status: str) -> None:
            queued_inputs.enqueue_item(self.state, TOPIC, item_id, text, now=100.0)
            claimed = queued_inputs.claim_item(self.state, TOPIC, item_id, message_id=mid, mode="steer", pid=-1)
            self.assertIsNotNone(claimed)
            path = delivery_path(self.state, TOPIC, mid)
            save_delivery(path, {
                "status": status,
                "text": text,
                "topic_id": TOPIC,
                "chat_id": CHAT,
                "job_id": 7,
                "job_key": "k-running",
                "token": delivery_token(TOPIC, mid),
                "mid": mid,
                "saved_at": 100.0,
            })

        self.topic(status="done")
        seed_delivery("q-d-sent", "web-op-sent", "已送达", "sent")
        seed_delivery("q-d-read", "web-op-read", "已读", "read")
        seed_delivery("q-d-refused", "web-op-refused", "明确拒绝", "refused")
        seed_delivery("q-d-uncertain", "web-op-uncertain", "不确定", "uncertain")

        changed = queued_inputs.reconcile_dispatching(self.state, current_pid=os.getpid())
        self.assertEqual(changed, [TOPIC])

        items = {row["id"]: row for row in queued_inputs.list_items(self.state, TOPIC)}
        # sent and read are removed (already delivered).
        self.assertNotIn("q-d-sent", items)
        self.assertNotIn("q-d-read", items)
        # refused is restored as a normal queued item (not stuck, no dispatching, no needs_review).
        self.assertIn("q-d-refused", items)
        self.assertNotIn("dispatching", items["q-d-refused"])
        self.assertFalse(items["q-d-refused"].get("needs_review"))
        self.assertFalse(queued_inputs.stuck(items["q-d-refused"]))
        # uncertain is kept as needs_review (stuck, never auto-resent).
        self.assertIn("q-d-uncertain", items)
        self.assertNotIn("dispatching", items["q-d-uncertain"])
        self.assertTrue(items["q-d-uncertain"].get("needs_review"))
        self.assertTrue(queued_inputs.stuck(items["q-d-uncertain"]))

    def test_concurrent_drain_and_queue_steer_never_double_send(self):
        self.topic(status="done")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-race-1", "并发抢占", now=100.0)
        barrier = threading.Barrier(2)
        real_claim_head = queued_inputs.claim_head
        real_claim_item = queued_inputs.claim_item

        def synced_claim_head(*args, **kwargs):
            barrier.wait(timeout=5)
            return real_claim_head(*args, **kwargs)

        def synced_claim_item(*args, **kwargs):
            barrier.wait(timeout=5)
            return real_claim_item(*args, **kwargs)

        outcomes = {"drain": None, "steer_ok": False, "steer_err": None}

        def run_drain():
            outcomes["drain"] = self.sync.ops.drain_queued_inputs(self.state, CHAT)

        def run_steer():
            try:
                self.sync.ops.queue_steer(self.state, CHAT, {"topic_key": TOPIC, "op_id": "op-race"}, {"item_id": "q-race-1"})
                outcomes["steer_ok"] = True
            except Exception as exc:
                outcomes["steer_err"] = exc

        with mock.patch.object(queued_inputs, "claim_head", side_effect=synced_claim_head), \
                mock.patch.object(queued_inputs, "claim_item", side_effect=synced_claim_item):
            t1 = threading.Thread(target=run_drain)
            t2 = threading.Thread(target=run_steer)
            t1.start()
            t2.start()
            t1.join(5)
            t2.join(5)

        # Exactly one of drain or queue_steer won and submitted the message.
        self.assertEqual(len(self.app.queued), 1)
        self.assertEqual(self.app.queued[0][2], "并发抢占")
        self.assertEqual(bool(outcomes["drain"]) + bool(outcomes["steer_ok"]), 1)
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])


class S10EndedTopicQueueTest(WebCase):
    """S10: auto-drain must respect web_ended.holds and keep queued inputs until owner starts a new turn or steers."""

    def test_ended_topic_holds_queued_inputs_across_repeated_drains_and_resumes_after_owner_turn(self):
        self.topic(status="done")
        # Latest job from self.topic is #7 (done); topic has two stale queued inputs.
        queued_inputs.enqueue_item(self.state, TOPIC, "q-old-1", "旧待发一", now=100.0)
        queued_inputs.enqueue_item(self.state, TOPIC, "q-old-2", "旧待发二", now=101.0)

        # Owner ends the topic at latest job (#7).
        web_ended.mark(self.state, CHAT, TOPIC, time.time())
        ended_job = web_ended.entry(self.state, CHAT, TOPIC)["job"]
        self.assertGreaterEqual(ended_job, 1)

        # Repeated drains must NOT reopen the ended topic and must preserve both queued inputs.
        for _ in range(3):
            self.assertEqual(self.sync.ops.drain_queued_inputs(self.state, CHAT), [])
        self.assertEqual(self.app.queued, [])
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-old-1", "q-old-2"])

        # Owner actively starts a new turn (ended_job + 1) and it finishes -> ended record no longer holds -> FIFO resumes.
        upsert_job_record(self.state, f"m-job-{ended_job + 1}", job_id=ended_job + 1, topic_id=TOPIC, chat_id=CHAT, status="done")
        self.assertEqual(self.sync.ops.drain_queued_inputs(self.state, CHAT), [TOPIC])
        self.assertEqual(self.app.queued, [(TOPIC, "web-q-old-1", "旧待发一")])
        self.assertEqual([i["id"] for i in queued_inputs.list_items(self.state, TOPIC)], ["q-old-2"])

    def test_owner_queue_steer_still_works_on_ended_topic(self):
        self.topic(status="done")
        upsert_job_record(self.state, "m-job-4", job_id=4, topic_id=TOPIC, chat_id=CHAT, status="done")
        queued_inputs.enqueue_item(self.state, TOPIC, "q-manual-1", "主人主动立即发", now=100.0)
        web_ended.mark(self.state, CHAT, TOPIC, time.time())

        self.web.op("queue_steer", 1, "op-manual-1", TOPIC, item_id="q-manual-1")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-manual-1", "主人主动立即发")])
        self.assertEqual(queued_inputs.list_items(self.state, TOPIC), [])


if __name__ == "__main__":
    unittest.main()
