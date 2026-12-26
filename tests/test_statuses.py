"""Job status merge invariants (core/statuses.py, T503-1): delivery repair never reverts terminal
records (failed/interrupted) back into RUNNING while preserving live runner recovery, deferred
question delivery, legal terminal repairs, and policy-guard cancellation."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from covey.core.jobs import upsert_job_record
from covey.core.statuses import RUNNING, merge_job_record

RUNNER_EXITED_MSG = "task runner exited before this job reached a terminal state"


class DeliveryRepairStatusTest(unittest.TestCase):
    def test_delivery_repair_rejects_every_running_status_while_keeping_legal_repairs(self):
        saved_shapes = (
            {"final_text": "saved reply"},
            {"final_text": "", "checkpoint_question_deferred": True},
        )
        for old_status in ("failed", "interrupted"):
            for shape in saved_shapes:
                # Legal delivery repairs (done / waiting_user) still succeed.
                for legal_target in ("done", "waiting_user"):
                    current = {
                        "status": old_status,
                        "status_message": "delivery failed",
                        "execution_status": legal_target,
                        **shape,
                    }
                    merged = merge_job_record(current, {"status": legal_target, "delivery_ok": True})
                    self.assertEqual(merged["status"], legal_target, (old_status, legal_target, shape))
                # Delivery repair must NEVER revert a failed/interrupted record back into RUNNING.
                for running_target in sorted(RUNNING):
                    current = {
                        "status": old_status,
                        "status_message": "previous failure",
                        "execution_status": running_target,
                        **shape,
                    }
                    merged = merge_job_record(
                        current,
                        {"status": running_target, "delivery_ok": True, "status_message": "repaired"},
                    )
                    self.assertEqual(merged["status"], old_status, (old_status, running_target, shape))
                    self.assertEqual(merged["status_message"], "previous failure")

    def test_delivery_repair_guard_preserves_runner_recovery_deferred_question_and_policy_stop(self):
        # Live runner recovery (no final_text, explicit runner_alive_resumed) stays allowed.
        resumed = merge_job_record(
            {"status": "interrupted", "status_message": "bridge restarted"},
            {"status": "running", "runner_alive_resumed": True},
        )
        self.assertEqual(resumed["status"], "running")
        self.assertNotIn("runner_alive_resumed", resumed)

        # Runner settled after interrupted exit without final_text stays allowed.
        settled = merge_job_record(
            {"status": "interrupted", "status_message": RUNNER_EXITED_MSG},
            {"status": "done", "execution_status": "done"},
        )
        self.assertEqual(settled["status"], "done")

        # Deferred checkpoint question delivery failure stays allowed.
        deferred_failed = merge_job_record(
            {"status": "waiting_user", "execution_status": "waiting_user", "checkpoint_question_deferred": True},
            {"status": "failed", "question_delivery_ok": False},
        )
        self.assertEqual(deferred_failed["status"], "failed")

        # Recovery continuation (continued + resumed_by) stays allowed.
        continued = merge_job_record(
            {"status": "failed", "status_message": "err"},
            {"status": "continued", "resumed_by": "job-next"},
        )
        self.assertEqual(continued["status"], "continued")

        # Policy guard finalization always wins with cancelled.
        guarded = merge_job_record(
            {"status": "failed", "execution_status": "done", "final_text": "reply"},
            {"status": "done", "delivery_ok": True, "policy_guard_finalized": True},
        )
        self.assertEqual(guarded["status"], "cancelled")
        self.assertEqual(guarded["execution_status"], "cancelled")
        self.assertFalse(guarded["verified_reply_authorized"])

        # By contrast, delivery_ok=True with a saved reply cannot masquerade as runner recovery into RUNNING.
        for target in sorted(RUNNING):
            blocked = merge_job_record(
                {"status": "interrupted", "execution_status": target, "final_text": "reply", "status_message": "lost"},
                {"status": target, "delivery_ok": True},
            )
            self.assertEqual(blocked["status"], "interrupted", target)
            self.assertEqual(blocked["status_message"], "lost")

    def test_upsert_job_record_blocks_delivery_repair_rollback_into_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            for target in sorted(RUNNING):
                key = f"job-rollback-{target}"
                upsert_job_record(
                    state,
                    key,
                    status="failed",
                    status_message="send error",
                    execution_status=target,
                    final_text="saved answer",
                    delivery_ok=False,
                )
                after = upsert_job_record(state, key, status=target, delivery_ok=True, status_message="bad repair")
                self.assertEqual(after["status"], "failed", target)
                self.assertEqual(after["status_message"], "send error")
            # Sanity check: legal delivery repair through the same persistence path still transitions to done.
            upsert_job_record(
                state,
                "job-legal-done",
                status="failed",
                status_message="send error",
                execution_status="done",
                final_text="saved answer",
                delivery_ok=False,
            )
            repaired = upsert_job_record(state, "job-legal-done", status="done", delivery_ok=True)
            self.assertEqual(repaired["status"], "done")


if __name__ == "__main__":
    unittest.main()
