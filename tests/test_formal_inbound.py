"""The inbound claim (core/inbound_ledger.py) held to its model, formal/CoveyFormal/Inbound.lean.

``classify`` answers every marker as the model's decision table does (tests/golden/formal/inbound_classify.json,
written by ``lake exe export``). Then the real ledger is driven by two processes that deliver the same message, route
it, finish, raise, die and start again with the same pid (hypothesis picks the order): the model's promises hold on the
real functions. One routing at a time; a message with a job, a fate, a finished routing or a supplement that went in is
never routed again; and its effect is done once, also when two routings of it take different routes (a supplement into
the running turn, then a new turn once that turn ended). The last tests are the model's counterexamples: an effect
recorded nowhere is done twice, which is why every route must write a job record or a record keyed by the message id;
and the two routes, which the marker naming the supplement's topic before it is sent closes.

A failure here means the code and the model went apart: formal/README.md 日常同步 says what to do."""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import REPO
from support.formal import out_of_sync
from support.records import state_dir, write_job

from covey.core import inbound_ledger as ledger
from covey.core.deliveries import delivery_path, read_delivery, save_delivery

try:
    from hypothesis import HealthCheck, settings
    from hypothesis import strategies as st
    from hypothesis.stateful import RuleBasedStateMachine, invariant, precondition, rule, run_state_machine_as_test
except ImportError:  # hypothesis is a test dependency (CI installs it); without it the stateful case is skipped.
    RuleBasedStateMachine = None

GOLDEN = REPO / "tests" / "golden" / "formal"
MESSAGE = "om_formal_inbound_0001"
TOPIC = "t-formal"
SYNC = out_of_sync("core/inbound_ledger.py", "Inbound.lean")
WANT = {"claim": ledger.CLASSIFY_CLAIM, "reclaim": ledger.CLASSIFY_RECLAIM, "in_flight": ledger.CLAIM_IN_FLIGHT,
        "completed": ledger.CLAIM_COMPLETED}


class DecisionTableTest(unittest.TestCase):
    def test_classify_answers_every_marker_as_the_model_does(self):
        cases = json.loads((GOLDEN / "inbound_classify.json").read_text(encoding="utf-8"))
        self.assertEqual(len(cases), 40, SYNC)
        for case in cases:
            marker = case["marker"]
            if marker == "absent":
                row = None
            elif marker == "blank":
                row = {}
            else:
                row = {"completed": marker["completed"], "fate": "job" if marker["fate"] else "",
                       "in_flight": marker["in_flight"], "pid": 4242}
            with self.subTest(case=case):
                got = ledger.classify(row, lambda: case["recorded"], lambda _row: case["alive"])
                self.assertEqual(got, WANT[case["outcome"]], SYNC)

    def test_a_marker_is_read_as_the_model_reads_it(self):
        self.assertIsNone(ledger.marker_row(None))
        for raw in ("", "  ", "not json", "[1, 2]", "{}", "null"):
            with self.subTest(raw=raw):
                self.assertEqual(ledger.marker_row(raw), {})
        self.assertEqual(ledger.marker_row('{"in_flight": true}'), {"in_flight": True})

    def test_liveness_and_the_records_are_read_only_when_the_decision_needs_them(self):
        asked = []

        def has_record():
            asked.append("record")
            return False

        def alive(_row):
            asked.append("alive")
            return True

        self.assertEqual(ledger.classify({"completed": True}, has_record, alive), ledger.CLAIM_COMPLETED)
        self.assertEqual(asked, [])
        self.assertEqual(ledger.classify({"in_flight": True}, has_record, alive), ledger.CLAIM_IN_FLIGHT)
        self.assertEqual(asked, ["record", "alive"])


class Processes:
    """Two processes on one host, as the ledger sees them: a pid, a start time (/proc), alive or not."""

    def __init__(self):
        self.rows = [SimpleNamespace(pid=7001, start="s0", alive=True), SimpleNamespace(pid=7002, start="s0", alive=True)]
        self.current = self.rows[0]
        self.restarts = 0

    def alive_with(self, pid, start=None):
        return any(row.alive and row.pid == pid and (start is None or row.start == start) for row in self.rows)

    def patches(self):
        def kill(pid, _signal):
            if not self.alive_with(pid):
                raise ProcessLookupError(pid)

        fake_os = SimpleNamespace(getpid=lambda: self.current.pid, path=os.path, kill=kill)
        return [
            mock.patch.object(ledger, "os", fake_os),
            mock.patch.object(ledger, "boot_id", return_value="boot-formal"),
            mock.patch.object(ledger, "proc_info",
                              side_effect=lambda pid: (pid, "S", next(r.start for r in self.rows if r.pid == pid))),
            mock.patch.object(ledger, "process_alive", side_effect=lambda pid, start: self.alive_with(pid, start)),
        ]


def committed(state, message) -> bool:
    """Whether the message was routed for good: a fate, a finished routing, a job record, or a supplement of it that went
    (or may have gone) into the turn: its delivery record, refused meaning nothing was sent."""
    found = ledger.entry(state, message)
    saved = read_delivery(delivery_path(state, TOPIC, message))
    return (bool(found.get("completed") or found.get("fate")) or ledger.job_record(state, message) is not None
            or (saved is not None and saved.get("status") != "refused"))


def supplement(state, message, status="sent") -> bool:
    """app/butler/butler.py ``supplement`` sending the message into TOPIC's running turn: the marker names the topic, then
    the delivery record is written and the words sent (``Steering.deliver_steer``). A second time finds the record and
    sends nothing. Whether it sent the words now."""
    ledger.note(state, message, supplement_topic=TOPIC)
    path = delivery_path(state, TOPIC, message)
    if read_delivery(path) is not None:
        return False
    save_delivery(path, {"status": status, "topic_id": TOPIC, "mid": message, "job_id": 1, "job_key": "om_turn"})
    return status != "refused"


if RuleBasedStateMachine is not None:
    class ClaimMachine(RuleBasedStateMachine):
        """Processes deliver one message again and again. ``effects`` counts what routing it did. Each routing picks its
        route afresh, as the real one may change between deliveries (the turn it went into ended meanwhile): a new turn
        (a job record keyed by the message id) or a supplement into the topic's running turn (``supplement``)."""

        base = None  # Set by the test case: each run gets a state directory of its own under it.

        def __init__(self):
            super().__init__()
            self.state = Path(tempfile.mkdtemp(dir=self.base))
            self.procs = Processes()
            self.routing = [False, False]
            self.route = ["", ""]  # The fate each process's routing notes: "job" or "supplement" once it routed.
            self.effects = 0
            self.patchers = self.procs.patches()
            for patcher in self.patchers:
                patcher.start()

        def teardown(self):
            for patcher in reversed(self.patchers):
                patcher.stop()
            shutil.rmtree(self.state, ignore_errors=True)

        def act(self, p):
            self.procs.current = self.procs.rows[p]

        @rule(p=st.integers(0, 1))
        def deliver(self, p):
            proc = self.procs.rows[p]
            if not proc.alive or self.routing[p]:
                return
            self.act(p)
            was = committed(self.state, MESSAGE)
            outcome = ledger.claim_in_flight(self.state, MESSAGE, event={"message_id": MESSAGE, "chat_id": "oc_formal"})
            if was:
                assert outcome.state == ledger.CLAIM_COMPLETED, f"routed again after it was committed: {outcome}. {SYNC}"
            if outcome.claimed:
                self.routing[p], self.route[p] = True, ""

        @rule(p=st.integers(0, 1), into_turn=st.booleans())
        def effect(self, p, into_turn):
            """This routing's route: a supplement into the running turn, or a new turn."""
            if not self.routing[p] or self.route[p]:
                return
            self.act(p)
            if into_turn:
                self.route[p] = "supplement"
                self.effects += supplement(self.state, MESSAGE)
            else:
                self.route[p] = "job"
                write_job(self.state, MESSAGE, status="queued", chat_id="oc_formal", topic_id=TOPIC)
                self.effects += 1

        @rule(p=st.integers(0, 1))
        def note(self, p):
            if self.routing[p] and self.route[p]:
                self.act(p)
                ledger.note(self.state, MESSAGE, self.route[p], topic_id=TOPIC, job_id=1)

        @rule(p=st.integers(0, 1))
        def finish(self, p):
            if self.routing[p]:
                self.act(p)
                ledger.finish_claim(self.state, MESSAGE)
                self.routing[p] = False

        @rule(p=st.integers(0, 1))
        def raise_after_routing(self, p):
            if self.routing[p]:
                self.act(p)
                ledger.release_if_uncommitted(self.state, MESSAGE)
                self.routing[p] = False

        @rule(p=st.integers(0, 1))
        def die(self, p):
            self.procs.rows[p].alive = False
            self.routing[p] = False

        @precondition(lambda self: self.procs.restarts < 4)
        @rule(p=st.integers(0, 1))
        def start_again_with_the_same_pid(self, p):
            proc = self.procs.rows[p]
            if not proc.alive:
                self.procs.restarts += 1
                proc.alive, proc.start = True, f"s{self.procs.restarts}"

        @invariant()
        def one_routing(self):
            live = [p for p in (0, 1) if self.routing[p] and self.procs.rows[p].alive]
            assert len(live) <= 1, f"two processes route the message: {live}. {SYNC}"

        @invariant()
        def effect_done_once(self):
            assert self.effects <= 1, f"the message's effect was done {self.effects} times. {SYNC}"


@unittest.skipIf(RuleBasedStateMachine is None, "hypothesis is not installed (pip install hypothesis)")
class ClaimModelTest(unittest.TestCase):
    def test_the_ledger_keeps_the_models_promises_whatever_the_order(self):
        ClaimMachine.base = state_dir(self)
        run_state_machine_as_test(ClaimMachine, settings=settings(
            max_examples=60, stateful_step_count=20, deadline=None, database=None, derandomize=True,
            suppress_health_check=list(HealthCheck)))


class ModelCounterexampleTest(unittest.TestCase):
    def claimed(self):
        state = state_dir(self)
        procs = Processes()
        for patcher in procs.patches():
            patcher.start()
            self.addCleanup(patcher.stop)
        self.assertTrue(ledger.claim_in_flight(state, MESSAGE, event={"message_id": MESSAGE}).claimed)
        return state

    def test_an_effect_neither_recorded_nor_keyed_is_done_again_after_routing_raised(self):
        """formal/CoveyFormal/Inbound.lean finds this in five steps: claim, an effect with no record of its own, routing
        raises before the fate is noted, release_if_uncommitted removes the marker, the retried delivery claims it."""
        state = state_dir(self)
        procs = Processes()
        patchers = procs.patches()
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        effects = 0
        for _ in range(2):
            outcome = ledger.claim_in_flight(state, MESSAGE, event={"message_id": MESSAGE})
            if outcome.claimed:
                effects += 1  # The route's effect, nothing written for it.
                self.assertTrue(ledger.release_if_uncommitted(state, MESSAGE))  # It raised before noting its fate.
        self.assertEqual(effects, 2)
        outcome = ledger.claim_in_flight(state, MESSAGE, event={"message_id": MESSAGE})
        self.assertTrue(outcome.claimed)
        ledger.note(state, MESSAGE, "supplement")
        ledger.finish_claim(state, MESSAGE)
        self.assertEqual(ledger.claim_in_flight(state, MESSAGE).state, ledger.CLAIM_COMPLETED)

    def test_a_supplement_that_went_in_is_not_a_new_turn_after_routing_raised(self):
        """The model's five steps of two routes (``named := false``): claim, the supplement goes into the running turn,
        routing raises before its fate is noted, and the retried delivery, that turn having ended, would be a new turn.
        The marker names the supplement's topic before it is sent: its delivery record there commits the message as a job
        record does, the claim is kept and the retry is a duplicate."""
        state = self.claimed()
        self.assertTrue(supplement(state, MESSAGE))
        self.assertFalse(ledger.release_if_uncommitted(state, MESSAGE), SYNC)
        self.assertEqual(ledger.claim_in_flight(state, MESSAGE).state, ledger.CLAIM_COMPLETED, SYNC)
        self.assertFalse(ledger.lost_before(state, MESSAGE, now=time.time() + ledger.STALE_SECONDS + 1))
        found = ledger.where(state, MESSAGE)
        self.assertEqual((found["kind"], found["topic_id"], found["job_id"]), ("supplement", TOPIC, 1))

    def test_a_supplement_that_may_have_gone_in_commits_the_message_and_a_refused_one_does_not(self):
        for status, kept in (("submitting", True), ("held", True), ("sent", True), ("read", True), ("uncertain", True),
                             ("refused", False)):
            with self.subTest(status=status):
                state = self.claimed()
                supplement(state, MESSAGE, status=status)
                self.assertEqual(ledger.release_if_uncommitted(state, MESSAGE), not kept, SYNC)
                again = ledger.claim_in_flight(state, MESSAGE).state
                self.assertEqual(again, ledger.CLAIM_COMPLETED if kept else ledger.CLAIM_CLAIMED, SYNC)


if __name__ == "__main__":
    unittest.main()
