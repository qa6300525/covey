"""Which queued job starts (core/scheduler.py) held to its model, formal/CoveyFormal/Scheduler.lean.

``dispatch_pass`` starts what the model's ``dispatch`` starts for every queue of up to three jobs of five kinds, with
three sets of running jobs, two slot counts and three ways the questions were read (2808 passes,
tests/golden/formal/scheduler_dispatch.json.xz, written by ``lake exe export``). Then hypothesis runs larger queues
through it and checks what the model proves for every queue: a pass never starts a second job of a running topic,
never goes over the slots, never lets an ordinary topic take a reserved slot, and starts an ordinary job only when no
earlier job of its topic waits, no answer of its topic waits and its topic was read as not waiting."""
from __future__ import annotations

import json
import lzma
import unittest
from types import SimpleNamespace

from support import REPO
from support.formal import out_of_sync

from covey.core import scheduler

try:
    from hypothesis import given, settings
    from hypothesis import strategies as st
except ImportError:  # hypothesis is a test dependency (CI installs it); without it the property case is skipped.
    given = None

GOLDEN = REPO / "tests" / "golden" / "formal"
NOW = 1_800_000_000.0
CHAT = "oc_formal"
SYNC = out_of_sync("core/scheduler.py", "Scheduler.lean")


def job_of(code: str, number: int):
    """A queued job as the model writes it: its topic and a letter (p ordinary, h held, a an answer's continuation,
    d an adopted runner, k the butler's or a lead's turn)."""
    topic, letter = code[0], code[1]
    return SimpleNamespace(
        message_id=f"answer-q{number}" if letter == "a" else f"om_{number}", chat_id=CHAT, topic_id=f"t{topic}",
        detached_run_dir="/absolute/runs/x" if letter == "d" else None,
        start_held_until=NOW + 60 if letter == "h" else 0, keeps=letter == "k", code=code, number=number)


def key(topic) -> tuple:
    return (CHAT, f"t{topic}")


class DispatchVectorsTest(unittest.TestCase):
    def test_a_pass_starts_what_the_model_starts(self):
        cases = json.loads(lzma.open(GOLDEN / "scheduler_dispatch.json.xz").read())
        self.assertEqual(len(cases), 2808, SYNC)
        for queue, running, max_workers, checked, blocked, started, unchecked in cases:
            pending = [job_of(code, i) for i, code in enumerate(queue)]
            active = [(key(code[0]), code[1] == "k") for code in running]
            got, got_unchecked = scheduler.dispatch_pass(
                pending, active, max_workers, NOW, True, {key(t) for t in checked}, {key(t) for t in blocked},
                lambda job: job.keeps)
            with self.subTest(queue=queue, running=running, max_workers=max_workers, checked=checked, blocked=blocked):
                self.assertEqual([job.number for job in got], started, SYNC)
                self.assertEqual(got_unchecked, unchecked, SYNC)
                self.assertEqual([job.number for job in pending], list(range(len(queue))))


CODES = [f"{topic}{letter}" for topic in "012" for letter in "phadk"]


def check_pass(test, queue, running, max_workers, checked, blocked):
    pending = [job_of(code, i) for i, code in enumerate(queue)]
    active = [(key(code[0]), code[1] == "k") for code in running]
    started, _ = scheduler.dispatch_pass(pending, active, max_workers, NOW, True, checked, blocked,
                                         lambda job: job.keeps)
    after = [job for job in pending if all(job is not s for s in started)]
    topics = [k for k, _ in active] + [scheduler.topic_key(job) for job in started]
    limit = scheduler.topic_limit(max_workers)
    ordinary_before = sum(1 for _, kept in active if not kept)
    ordinary_after = ordinary_before + sum(1 for job in started if not job.keeps)
    if len(set(k for k, _ in active)) == len(active):
        test.assertEqual(len(set(topics)), len(topics), "two jobs of one topic run. " + SYNC)
    if len(active) <= max_workers:
        test.assertLessEqual(len(topics), max_workers, SYNC)
    if ordinary_before <= limit:
        test.assertLessEqual(ordinary_after, limit, "an ordinary topic took a reserved slot. " + SYNC)
    for job in started:
        if job.detached_run_dir or job.message_id.startswith("answer-"):
            continue
        same = [j for j in after if scheduler.topic_key(j) == scheduler.topic_key(job)]
        test.assertFalse(any(j.number < job.number and not j.message_id.startswith("answer-") for j in same),
                         "an ordinary job started ahead of an earlier one of its topic. " + SYNC)
        test.assertFalse(any(j.message_id.startswith("answer-") for j in same),
                         "an ordinary job started ahead of an answer of its topic. " + SYNC)
        test.assertIn(scheduler.topic_key(job), checked, SYNC)
        test.assertNotIn(scheduler.topic_key(job), blocked, SYNC)


@unittest.skipIf(given is None, "hypothesis is not installed (pip install hypothesis)")
class DispatchPropertiesTest(unittest.TestCase):
    if given is not None:
        @settings(max_examples=400, deadline=None, database=None, derandomize=True)
        @given(queue=st.lists(st.sampled_from(CODES), max_size=8),
               running=st.lists(st.sampled_from([f"{t}{letter}" for t in "0123" for letter in "pk"]), max_size=3,
                                unique_by=lambda code: code[0]),
               max_workers=st.integers(1, 6),
               checked=st.sets(st.sampled_from(["0", "1", "2"])), blocked=st.sets(st.sampled_from(["0", "1", "2"])))
        def test_every_pass_keeps_the_models_rules(self, queue, running, max_workers, checked, blocked):
            check_pass(self, queue, running, max_workers, {key(t) for t in checked}, {key(t) for t in checked & blocked})


if __name__ == "__main__":
    unittest.main()
