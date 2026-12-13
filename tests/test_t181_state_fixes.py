"""T181 S1/S2 regression tests: web follow-up safety on ack exceptions and two-phase continuation submission.

- S1: a non-WebError exception after ledger.finish (e.g. in before_ack or ack) must still dispatch
  after_ack continuations once and schedule touch_soon, while keeping normal ack-before-follow-up ordering.
- S2: waiting_user jobs and SET_ASIDE questions must not be marked continued/answered before the new job
  is durably enqueued; a crash after enqueue before confirm is reconciled monotonically on restart.
"""
from __future__ import annotations

import time
import unittest
from unittest import mock

from covey.app import card_lanes
from covey.app.turns import detached
from covey.cards.question_cards import RESTORE_KIND, SET_ASIDE
from covey.core import web_sync
from covey.core.jobs import find_job_record
from covey.core.state import read_object, write_json

from test_set_aside import SetAsideFixture
from test_web_sync import TOKEN, TOPIC, WebCase


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class S1WebAnswerAckFailureTest(WebCase):
    """S1: unexpected exception in ack/before_ack after ledger.finish must never drop after_ack continuations."""

    def _setup_answer_op(self, op_id="op-ans-1", seq=1):
        self.topic(status="waiting_user")
        self.question()
        self.continued = []
        self.ack_order = []

        def fake_submit_answer(ctx, chat, token, fields, event_id, **kwargs):
            path = self.state / "questions" / f"{token}.json"
            row = read_object(path)
            write_json(path, {**row, "status": "submitting"})

            def continue_job():
                self.ack_order.append("follow_up")
                cur = read_object(path)
                write_json(path, {**cur, "status": "answered", "delivery_state": "queued", "continuation_job_id": 99})
                self.continued.append((token, event_id))

            card_lanes.after_ack(continue_job)

        self.app.questions.submit_answer = fake_submit_answer
        row = {
            "op_id": op_id,
            "seq": seq,
            "kind": "answer",
            "topic_key": TOPIC,
            "payload": {"token": TOKEN, "answers": {"q1": ["A"]}},
        }
        return row

    def test_unexpected_ack_exception_still_dispatches_follow_up_and_touch(self):
        # First verify normal path keeps ack-before-follow-up ordering.
        self._setup_answer_op("op-s1-ok", 1)
        self.web.op("answer", 1, "op-s1-ok", TOPIC, token=TOKEN, answers={"q1": ["A"]})
        real_request = self.sync.client.request

        def recording_request(method, path, body=None):
            if method == "POST" and path == "/sync/ack":
                self.ack_order.append("ack")
            return real_request(method, path, body)

        self.sync.client.request = recording_request
        self.sync.inbox_once()
        self.assertTrue(_wait_for(lambda: len(self.continued) == 1))
        self.assertEqual(self.ack_order, ["ack", "follow_up"])

        # Now verify an unexpected non-WebError exception in ack still dispatches follow_up and touch_soon.
        row = self._setup_answer_op("op-s1-boom", 2)
        self.sync.ledger.take(row["op_id"], row["seq"])
        with mock.patch.object(self.sync, "ack", side_effect=OSError("disk error writing ledger ack")), \
                mock.patch.object(self.sync, "touch_soon", wraps=self.sync.touch_soon) as touch:
            with self.assertRaises(OSError):
                self.sync.do_op(row, time.time())

        self.assertTrue(_wait_for(lambda: len(self.continued) == 1))
        saved_q = read_object(self.state / "questions" / f"{TOKEN}.json")
        self.assertEqual(saved_q.get("status"), "answered")
        self.assertGreaterEqual(touch.call_count, 1)

    def test_before_ack_exception_still_dispatches_follow_up_and_touch(self):
        row = self._setup_answer_op("op-s1-push-boom", 3)
        self.sync.ledger = web_sync.Ledger(self.state, self.web.server.base_url)
        self.sync.ledger.take(row["op_id"], row["seq"])
        with mock.patch.object(self.sync, "push_question", side_effect=RuntimeError("unexpected push failure")), \
                mock.patch.object(self.sync, "touch_soon", wraps=self.sync.touch_soon) as touch:
            with self.assertRaises(RuntimeError):
                self.sync.do_op(row, time.time())

        self.assertTrue(_wait_for(lambda: len(self.continued) == 1))
        saved_q = read_object(self.state / "questions" / f"{TOKEN}.json")
        self.assertEqual(saved_q.get("status"), "answered")
        self.assertGreaterEqual(touch.call_count, 1)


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
        self.click(RESTORE_KIND, "ev-undo-after-enq-fail")
        self.assertEqual(self.saved()["status"], "pending")

    def test_crash_after_enqueue_before_confirm_reconciles_on_restart(self):
        self.click()
        self.assertEqual(self.saved()["status"], SET_ASIDE)

        with mock.patch.object(self.app.controls, "confirm_waiting_answer", side_effect=SystemExit("crash")):
            with self.assertRaises(SystemExit):
                self.receive("om_crash_confirm", "继续做", root="om_ask")

        new_rec = find_job_record(self.ctx_topic.state_dir, "om_crash_confirm")
        self.assertIsNotNone(new_rec)
        self.assertEqual(new_rec["status"], "queued")
        self.assertEqual(find_job_record(self.ctx_topic.state_dir, self.asking.message_id)["status"], "waiting_user")
        self.assertEqual(self.saved()["status"], SET_ASIDE)

        updated = detached.reconcile_pending_continuations(self.ctx_topic.state_dir, log=lambda _: None)
        self.assertGreaterEqual(updated, 2)
        old_rec = find_job_record(self.ctx_topic.state_dir, self.asking.message_id)
        self.assertEqual(old_rec["status"], "continued")
        self.assertEqual(old_rec["resumed_by"], "om_crash_confirm")
        saved_q = self.saved()
        self.assertEqual(saved_q["status"], "answered")
        self.assertEqual(saved_q["delivery_state"], "delivered")
        self.assertEqual(saved_q["continuation_job_id"], new_rec["job_id"])

        # Idempotent on repeated reconciliation.
        self.assertEqual(detached.reconcile_pending_continuations(self.ctx_topic.state_dir, log=lambda _: None), 0)
        self.assertEqual(self.saved()["continuation_job_id"], new_rec["job_id"])


if __name__ == "__main__":
    unittest.main()
