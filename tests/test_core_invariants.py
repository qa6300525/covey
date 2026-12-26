"""Lightweight pure-stdlib (<1s) counterexample gate for Covey's core state machines, scheduler
dispatch invariants, inbound intent latch, and review_preflight core-path auto-trigger (T503-4).
Zero external dependencies (no Lean, no hypothesis)."""
from __future__ import annotations

import importlib.util
import itertools
import queue
import random
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.core import deliveries
from covey.core import run_dir as rd
from covey.core.scheduler import RESERVED, WorkspaceScheduler, room_for, topic_key, topic_limit
from covey.core.statuses import (
    ENDED,
    JOB_TRANSITIONS,
    NOT_ENDED,
    OPEN_QUESTIONS,
    QUESTION_TRANSITIONS,
    RUNNING,
    TERMINAL,
    WAITING,
    merge_job_record,
)

REPO = Path(__file__).resolve().parents[1]
RUNNER_EXITED_MSG = "task runner exited before this job reached a terminal state"


def _load_review_preflight():
    name = "review_preflight_core_gate"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / "review_preflight.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


class StatusMachineExhaustiveGateTest(unittest.TestCase):
    def test_status_sets_and_transition_tables_invariants(self):
        all_jobs = set(JOB_TRANSITIONS)
        self.assertEqual(NOT_ENDED | ENDED, all_jobs)
        self.assertEqual(NOT_ENDED & ENDED, set())
        self.assertTrue(RUNNING.issubset(NOT_ENDED))
        self.assertEqual(WAITING, NOT_ENDED - RUNNING)
        self.assertTrue(TERMINAL.issubset(ENDED))
        for state, targets in JOB_TRANSITIONS.items():
            self.assertTrue(targets.issubset(all_jobs), (state, targets - all_jobs))
            if state in ENDED:
                self.assertEqual(targets, set(), f"ended state {state} must have zero outgoing edges")

        all_questions = set(QUESTION_TRANSITIONS)
        for state, targets in QUESTION_TRANSITIONS.items():
            self.assertTrue(targets.issubset(all_questions), (state, targets - all_questions))
        terminal_q = {s for s, t in QUESTION_TRANSITIONS.items() if not t}
        self.assertEqual(terminal_q, {"cancelled", "superseded"})
        self.assertEqual(OPEN_QUESTIONS & terminal_q, set())

        # Supplement delivery state machine monotonicity: sent only advances to read; final states have no outgoing edges.
        self.assertEqual(deliveries.NEXT["sent"], {"read"})
        for terminal_delivery in ("read", "refused", "withdrawn"):
            self.assertNotIn(terminal_delivery, deliveries.NEXT)
        self.assertNotIn("withdrawn", deliveries.NEXT["sent"])

    def test_exhaustive_merge_job_record_invariants(self):
        statuses = tuple(JOB_TRANSITIONS)
        exec_statuses = ("done", "waiting_user", "failed", "running", "queued", "cancel_requested", None)
        saved_shapes = (
            ("", False),
            ("saved reply", False),
            ("", True),
        )
        checked = 0
        # Exhaustive Cartesian exploration across critical status & exception flags (~6,000+ states, <0.1s).
        for (old, new, exec_st, (final_text, deferred), delivery_ok,
             resumed_by, runner_resumed, policy_old, policy_new, exited_msg) in itertools.product(
            statuses,
            statuses,
            exec_statuses,
            saved_shapes,
            (None, True),
            ("", "next-key"),
            (False, True),
            (False, True),
            (False, True),
            (False, True),
        ):
            # Prune redundant combinations where flags do not interact with the transition edge.
            if (policy_old or policy_new) and (resumed_by or runner_resumed or exited_msg or deferred):
                continue
            if exited_msg and old != "interrupted":
                continue
            if runner_resumed and old != "interrupted":
                continue
            if resumed_by and new != "continued":
                continue

            current = {
                "status": old,
                "status_message": RUNNER_EXITED_MSG if exited_msg else "old msg",
                "final_text": final_text,
                "revision": 3,
            }
            if exec_st is not None:
                current["execution_status"] = exec_st
            if deferred:
                current["checkpoint_question_deferred"] = True
            if policy_old:
                current["policy_guard_finalized"] = True

            fields = {"status": new}
            if delivery_ok is not None:
                fields["delivery_ok"] = delivery_ok
            if resumed_by:
                fields["resumed_by"] = resumed_by
            if runner_resumed:
                fields["runner_alive_resumed"] = True
            if policy_new:
                fields["policy_guard_finalized"] = True
            if exited_msg and new in {"done", "waiting_user"}:
                fields["execution_status"] = new

            out = merge_job_record(current, fields)
            checked += 1

            # S5: revision strictly increments and transient runner_alive_resumed never leaks.
            self.assertEqual(out["revision"], 4)
            self.assertNotIn("runner_alive_resumed", out)

            # S1: policy_guard_finalized is strictly absorbing.
            if policy_old or policy_new:
                self.assertEqual(out["status"], "cancelled")
                self.assertEqual(out["execution_status"], "cancelled")
                self.assertFalse(out["verified_reply_authorized"])
                self.assertEqual(out["verified_reply_state"], "revoked")
                self.assertFalse(out["native_resume_allowed"])
                continue

            # S2: delivery repair from failed/interrupted NEVER reverts back into RUNNING.
            if old in {"failed", "interrupted"} and not runner_resumed and not resumed_by:
                self.assertNotIn(
                    out["status"],
                    RUNNING,
                    f"terminal state {old} reverted to RUNNING ({out['status']}) on current={current} fields={fields}",
                )

            # S3: leaving an ENDED state is only possible through explicit allowlisted exceptions.
            if old in ENDED and out["status"] != old:
                saved_reply = bool(final_text) or (deferred and final_text == "")
                is_recovery = (new == "continued" and bool(resumed_by))
                is_repair = (
                    old in {"failed", "interrupted"}
                    and delivery_ok is True
                    and saved_reply
                    and new == current.get("execution_status", "done")
                    and new not in RUNNING
                )
                is_runner_resumed = (old == "interrupted" and runner_resumed and not final_text)
                is_runner_settled = (
                    old == "interrupted"
                    and not final_text
                    and exited_msg
                    and new in {"done", "waiting_user"}
                    and fields.get("execution_status") == new
                )
                self.assertTrue(
                    is_recovery or is_repair or is_runner_resumed or is_runner_settled,
                    f"illegal exit from ENDED {old} -> {out['status']} on current={current} fields={fields}",
                )

            # S4: done/cancelled/continued never leave themselves except via policy_guard or explicit recovery.
            if old in {"done", "cancelled", "continued"} and not (new == "continued" and resumed_by):
                self.assertEqual(out["status"], old)

        self.assertGreater(checked, 4000)


class SchedulerModelGateTest(unittest.TestCase):
    def test_exhaustive_room_for_and_topic_limit_invariants(self):
        ordinary_job = SimpleNamespace(chat_id="chat", topic_id="topic-ord")
        reserved_job = SimpleNamespace(chat_id="chat", topic_id="topic-res")

        def fake_keeps(job):
            return job.topic_id == "topic-res"

        with mock.patch("covey.core.scheduler.keeps_slot", side_effect=fake_keeps):
            for limit in range(1, 20):
                t_lim = topic_limit(limit)
                self.assertGreaterEqual(t_lim, 1)
                self.assertLessEqual(t_lim, limit)
                if limit > RESERVED:
                    self.assertEqual(t_lim, limit - RESERVED)
                for total in range(0, limit + 3):
                    for ordinary in range(0, total + 1):
                        ord_ok = room_for(ordinary_job, (total, ordinary), limit)
                        res_ok = room_for(reserved_job, (total, ordinary), limit)
                        if total >= limit:
                            self.assertFalse(ord_ok)
                            self.assertFalse(res_ok)
                        else:
                            self.assertTrue(res_ok)
                            self.assertEqual(ord_ok, ordinary < t_lim)

    def test_randomized_scheduler_traces_never_violate_mutex_quota_or_fifo(self):
        rng = random.Random(20261226)
        topics = ("t0", "t1", "t2", "t3", "butler", "lead")
        reserved_topics = frozenset({"butler", "lead"})

        def fake_keeps(job):
            return job.topic_id in reserved_topics

        with mock.patch("covey.core.scheduler.keeps_slot", side_effect=fake_keeps):
            for max_workers in (1, 2, 3, 4, 6):
                for trace_idx in range(25):
                    clock = [1000.0]
                    sched = WorkspaceScheduler(
                        threading.Event(), queue.Queue(), lambda _: None, lambda _: None, max_workers=max_workers,
                    )
                    seq = 0
                    dispatched_order: dict[str, list[int]] = {}
                    enqueued_order: dict[str, list[int]] = {}

                    with mock.patch("covey.core.scheduler.time.time", side_effect=lambda: clock[0]):
                        for _step in range(25):
                            op = rng.choice(("enqueue", "enqueue", "dispatch", "dispatch", "complete", "cancel", "tick"))
                            if op == "enqueue":
                                seq += 1
                                topic = rng.choice(topics)
                                hold = clock[0] + rng.choice((0.0, 0.0, 5.0))
                                job = SimpleNamespace(
                                    message_id=f"m-{trace_idx}-{seq}",
                                    chat_id="chat",
                                    topic_id=topic,
                                    seq=seq,
                                    start_held_until=hold if hold > clock[0] else 0.0,
                                    cancelled_before_start=False,
                                    cancel_event=threading.Event(),
                                )
                                sched.pending.append(job)
                                enqueued_order.setdefault(topic, []).append(seq)
                            elif op == "cancel" and sched.pending:
                                victim = rng.choice(sched.pending)
                                victim.cancelled_before_start = True
                                sched.pending.remove(victim)
                                sched.roles.pop(victim.message_id, None)
                                enqueued_order[victim.topic_id].remove(victim.seq)
                            elif op == "tick":
                                clock[0] += 3.0
                            elif op == "complete" and sched.active:
                                mid = rng.choice(list(sched.active))
                                sched.active.pop(mid, None)
                                sched.reserved.discard(mid)
                                sched.roles.pop(mid, None)
                            elif op == "dispatch":
                                picked = None
                                for idx in range(len(sched.pending)):
                                    if len(sched.active) >= sched.max_workers:
                                        break
                                    if sched.eligible(idx) and sched.room(sched.pending[idx]):
                                        job = sched.pending.pop(idx)
                                        # D4: chosen job must be the oldest uncancelled pending job of its topic and unheld.
                                        self.assertLessEqual(job.start_held_until, clock[0])
                                        expected_next = enqueued_order[job.topic_id][0]
                                        self.assertEqual(job.seq, expected_next)
                                        enqueued_order[job.topic_id].pop(0)
                                        dispatched_order.setdefault(job.topic_id, []).append(job.seq)
                                        sched.active[job.message_id] = topic_key(job)
                                        if sched.keeps(job):
                                            sched.reserved.add(job.message_id)
                                        picked = job
                                        break
                                # D5: liveness — if nothing picked, every pending job must be ineligible or quota-blocked.
                                if picked is None:
                                    for idx, pending_job in enumerate(sched.pending):
                                        self.assertFalse(sched.eligible(idx) and sched.room(pending_job))

                            # D1: total active never exceeds max_workers.
                            self.assertLessEqual(len(sched.active), sched.max_workers)
                            # D2: strict per-topic mutual exclusion.
                            self.assertEqual(len(set(sched.active.values())), len(sched.active))
                            # D3: ordinary active jobs never exceed topic_limit(max_workers).
                            ordinary_active = len(sched.active) - len(sched.reserved)
                            self.assertLessEqual(ordinary_active, topic_limit(sched.max_workers))

                    for topic, seqs in dispatched_order.items():
                        self.assertEqual(seqs, sorted(seqs), f"FIFO violated for {topic}: {seqs}")


class InboundIntentStateGateTest(unittest.TestCase):
    def test_inflight_intent_io_started_latch_prevents_claim_rollback(self):
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        claim_dir = root / "inbound-messages"

        # Pre-IO rollback succeeds and deletes claim file.
        state1, intent1 = rd.claim_inbound_intent(root, claim_dir, "claim-pre", key="k-pre")
        self.assertEqual(state1, "claimed")
        assert intent1 is not None
        self.assertTrue((claim_dir / "claim-pre").exists())
        self.assertTrue(intent1.rollback_claim())
        self.assertFalse((claim_dir / "claim-pre").exists())

        # Once inner intent marks io_started inside track_intent, outer intent latches io_started=True permanently.
        state2, outer = rd.claim_inbound_intent(root, claim_dir, "claim-post", key="k-post")
        self.assertEqual(state2, "claimed")
        assert outer is not None
        with rd.track_intent(outer):
            with rd.inflight_intent(root, kind="nested", key="k-nested") as inner:
                assert inner is not None
                inner.mark_io_started()
        self.assertTrue(outer.io_started)
        self.assertFalse(outer.rollback_claim())
        self.assertTrue((claim_dir / "claim-post").exists())
        outer.mark_uncertain(reason="gate_test")
        saved = rd.read_json(outer.path, {})
        self.assertEqual(saved.get("status"), "uncertain")
        self.assertFalse(saved.get("auto_resend"))


class PreflightCoreGateWiringTest(unittest.TestCase):
    def test_core_paths_trigger_core_invariants_in_review_preflight(self):
        rp = _load_review_preflight()
        for path in (
            "covey/core/statuses.py",
            "covey/core/scheduler.py",
            "covey/core/run_dir.py",
            "covey/app/card_routing.py",
        ):
            self.assertTrue(rp.needs_core_invariants([path]), path)
            merged, required = rp.merge_required_modules(["test_other"], [path], tree=REPO)
            self.assertEqual(required, ["test_core_invariants"])
            self.assertEqual(merged, ["test_core_invariants", "test_other"])

        for unrelated in ("covey/cards/ui.py", "docs/usage.md", "web/client/src/app.tsx"):
            self.assertFalse(rp.needs_core_invariants([unrelated]), unrelated)
            merged, required = rp.merge_required_modules(["test_other"], [unrelated], tree=REPO)
            self.assertEqual(required, [])
            self.assertEqual(merged, ["test_other"])

    def test_preflight_auto_injects_core_invariants_module_on_core_diff(self):
        rp = _load_review_preflight()
        cache_dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, cache_dir, ignore_errors=True)
        sha = "f" * 40
        rp.save_baseline_cache(cache_dir, sha, "full", {"ok": True, "wall_seconds": 10.0})
        seen_modules: list[list[str] | None] = []

        def fake_run_py(tree, **kw):
            seen_modules.append(kw.get("modules"))
            return {"ok": True, "wall_seconds": 0.15, "failing_modules": []}

        with (
            mock.patch.object(rp, "resolve_base", return_value=sha),
            mock.patch.object(rp, "changed_files", return_value=["covey/core/statuses.py"]),
            mock.patch.object(rp, "select_modules_for_diff", return_value=["test_statuses"]),
            mock.patch.object(rp, "run_python_tests", side_effect=fake_run_py),
        ):
            report = rp.preflight(REPO, rp.PreflightOptions(base=sha, cache_dir=cache_dir))

        self.assertTrue(report["ok"])
        self.assertTrue(report["core_invariants"]["triggered"])
        self.assertEqual(report["core_invariants"]["modules"], ["test_core_invariants"])
        self.assertEqual(seen_modules, [["test_core_invariants", "test_statuses"]])


if __name__ == "__main__":
    unittest.main()
