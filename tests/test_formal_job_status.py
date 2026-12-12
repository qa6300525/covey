"""A job record's status (core/statuses.py) held to its model, formal/CoveyFormal/JobStatus.lean.

``JOB_TRANSITIONS`` is the model's table (tests/golden/formal/job_transitions.json, written by ``lake exe export``).
Then every late write of a small domain is merged into every record of it (the fields merge_job_record reads, each
with the values that change its answer: 50 000 merges, a fraction of a second) and the model's two theorems are
checked: an ended job's status changes only by the policy guard, a continuation after a failed delivery or a delivery
repair to how its turn ended; and an ended job never goes back to queued or running."""
from __future__ import annotations

import itertools
import json
import unittest
from unittest import mock

from support import REPO
from support.formal import out_of_sync

from covey.core import statuses

GOLDEN = REPO / "tests" / "golden" / "formal"
STATUSES = sorted(statuses.JOB_TRANSITIONS)
MISSING = object()
SYNC = out_of_sync("core/statuses.py", "JobStatus.lean")


class TransitionTableTest(unittest.TestCase):
    def test_the_table_is_the_models(self):
        model = json.loads((GOLDEN / "job_transitions.json").read_text(encoding="utf-8"))
        self.assertEqual({state: set(following) for state, following in model.items()}, statuses.JOB_TRANSITIONS,
                         SYNC)

    def test_a_repair_does_not_take_an_interrupted_job_back_to_running(self):
        """The model's counterexample without the ``not in RUNNING`` check: a record whose execution_status said running
        (no writer writes that today) and a delivery repair."""
        current = {"status": "interrupted", "execution_status": "running", "final_text": "saved", "key": "k"}
        with mock.patch.object(statuses, "_log"):
            merged = statuses.merge_job_record(current, {"status": "running", "delivery_ok": True})
        self.assertEqual(merged["status"], "interrupted")


def rows(**domains):
    """Every combination of the fields' values; MISSING leaves a field out."""
    names = list(domains)
    for values in itertools.product(*domains.values()):
        yield {name: value for name, value in zip(names, values) if value is not MISSING}


class MergeTheoremsTest(unittest.TestCase):
    def test_an_ended_job_changes_status_only_by_a_listed_repair_and_never_runs_again(self):
        seen = 0
        with mock.patch.object(statuses, "_log"):
            for old, new in itertools.product(STATUSES, STATUSES):
                records = rows(status=[old], execution_status=[MISSING, new, "waiting_user"],
                               delivery_ok=[MISSING, False], final_text=[MISSING, "", "saved reply"],
                               checkpoint_question_deferred=[MISSING, True],
                               policy_guard_finalized=[MISSING, True])
                for current in records:
                    writes = rows(status=[new], resumed_by=[MISSING, "answer-q1"], delivery_ok=[MISSING, True],
                                  question_delivery_ok=[MISSING, False], policy_guard_finalized=[MISSING, True])
                    for fields in writes:
                        seen += 1
                        self.check(current, fields)
        self.assertGreater(seen, 50_000)

    def check(self, current, fields):
        old = current["status"]
        result = statuses.merge_job_record(current, fields)["status"]
        if old not in statuses.ENDED:
            return
        self.assertNotIn(result, statuses.RUNNING, f"an ended job went back: {current} + {fields}. {SYNC}")
        if result == old:
            return
        guard = current.get("policy_guard_finalized") or fields.get("policy_guard_finalized")
        continued = old == "failed" and result == "continued" and bool(fields.get("resumed_by"))
        repaired = old in {"failed", "interrupted"} and fields.get("delivery_ok") is True \
            and result == current.get("execution_status", "done")
        self.assertTrue(guard or continued or repaired, f"{old} -> {result}: {current} + {fields}. {SYNC}")
        if guard:
            self.assertEqual(result, "cancelled")


if __name__ == "__main__":
    unittest.main()
