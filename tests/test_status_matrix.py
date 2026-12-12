"""Comprehensive transition and concurrency matrix tests for Covey status machines and dual retries."""
from __future__ import annotations

import itertools
import queue
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.clicks.task_controls import TaskControls
from covey.app.turns import auto_retry, policy_retry
from covey.app.turns.job_dispatch import JobDispatch
from covey.core import scheduler as scheduler_mod
from covey.core import stale
from covey.core.jobs import BridgeReplyJob, job_key, read_job_record, upsert_job_record
from covey.core.state import write_json
from covey.core.statuses import (
    ENDED,
    JOB_TRANSITIONS,
    NOT_ENDED,
    QUESTION_TRANSITIONS,
    RETRY_AHEAD_STATES,
    RETRY_PENDING_STATES,
    RUNNING,
    TERMINAL,
    WAITING,
    merge_job_record,
    retry_pending,
    retry_queued,
)
from covey.core.store import invalidate_directory, transition_question

ALL_JOB_STATES = tuple(JOB_TRANSITIONS.keys())
ALL_QUESTION_STATES = tuple(QUESTION_TRANSITIONS.keys())
ALL_RETRY_STATES = (None, "pending", "submitting", "queued", "cancelled", "uncertain")


class JobTransitionMatrixTest(unittest.TestCase):
    def test_status_group_partitions_are_exact(self):
        self.assertEqual(NOT_ENDED | ENDED, set(JOB_TRANSITIONS))
        self.assertEqual(NOT_ENDED & ENDED, set())
        self.assertEqual(RUNNING | WAITING, NOT_ENDED)
        self.assertEqual(RUNNING & WAITING, set())
        self.assertEqual(ENDED, TERMINAL | {"continued"})

    def test_full_cartesian_job_transition_matrix(self):
        for old, new in itertools.product(ALL_JOB_STATES, ALL_JOB_STATES):
            with self.subTest(old=old, new=new):
                current = {"status": old, "status_message": f"was-{old}", "revision": 3}
                merged = merge_job_record(current, {"status": new, "status_message": f"now-{new}"})
                self.assertEqual(merged["schema_version"], 1)
                self.assertEqual(merged["revision"], 4)
                allowed = (old == new) or (new in JOB_TRANSITIONS[old])
                if allowed:
                    self.assertEqual(merged["status"], new)
                    self.assertEqual(merged["status_message"], f"now-{new}")
                else:
                    self.assertEqual(merged["status"], old)
                    self.assertEqual(merged["status_message"], f"was-{old}")

    def test_continued_exemption_boundaries(self):
        # waiting_user -> continued is allowed with or without resumed_by (legal edge in JOB_TRANSITIONS).
        for resumed_by in ("", "om_next"):
            merged = merge_job_record(
                {"status": "waiting_user", "status_message": "waiting", "revision": 1},
                {"status": "continued", "status_message": "answered", "resumed_by": resumed_by},
            )
            self.assertEqual(merged["status"], "continued")

        # failed -> continued requires BOTH resumed_by AND a delivery-failure marker.
        delivery_markers = (
            {"delivery_ok": False},
            {"question_delivery_ok": False},
            {"checkpoint_question_error": "send failed"},
            {"checkpoint_question_registration_pending": True},
        )
        for marker in delivery_markers:
            with self.subTest(marker=marker):
                ok = merge_job_record(
                    {"status": "failed", "status_message": "err", **marker},
                    {"status": "continued", "status_message": "resumed", "resumed_by": "om_next"},
                )
                self.assertEqual(ok["status"], "continued")

                no_resumed_by = merge_job_record(
                    {"status": "failed", "status_message": "err", **marker},
                    {"status": "continued", "status_message": "resumed"},
                )
                self.assertEqual(no_resumed_by["status"], "failed")

        # Plain failed (no delivery failure) and all other terminal states must NEVER revert to continued.
        for old in ("failed", "done", "cancelled", "interrupted"):
            with self.subTest(blocked_old=old):
                blocked = merge_job_record(
                    {"status": old, "status_message": f"end-{old}", "delivery_ok": True},
                    {"status": "continued", "status_message": "resumed", "resumed_by": "om_next"},
                )
                self.assertEqual(blocked["status"], old)
                self.assertEqual(blocked["status_message"], f"end-{old}")

        # continued itself is strictly terminal: cannot transition to any other status even with exemptions.
        for target in ALL_JOB_STATES:
            if target == "continued":
                continue
            with self.subTest(from_continued_to=target):
                merged = merge_job_record(
                    {"status": "continued", "status_message": "done", "final_text": "reply", "execution_status": target},
                    {"status": target, "status_message": "late", "delivery_ok": True, "resumed_by": "om_2"},
                )
                self.assertEqual(merged["status"], "continued")

    def test_delivery_repaired_and_deferred_delivery_failed_exemptions(self):
        # delivery_repaired: failed/interrupted + saved reply + delivery_ok=True + matching execution_status.
        for old in ("failed", "interrupted"):
            repaired = merge_job_record(
                {"status": old, "status_message": "broken", "final_text": "saved reply", "execution_status": "done"},
                {"status": "done", "status_message": "delivered", "delivery_ok": True},
            )
            self.assertEqual(repaired["status"], "done")

            deferred_repaired = merge_job_record(
                {"status": old, "status_message": "broken", "final_text": "",
                 "checkpoint_question_deferred": True, "execution_status": "waiting_user"},
                {"status": "waiting_user", "status_message": "asked", "delivery_ok": True},
            )
            self.assertEqual(deferred_repaired["status"], "waiting_user")

            # Mismatched execution_status or missing saved reply stays blocked.
            wrong_target = merge_job_record(
                {"status": old, "status_message": "broken", "final_text": "saved reply", "execution_status": "done"},
                {"status": "waiting_user", "status_message": "wrong", "delivery_ok": True},
            )
            self.assertEqual(wrong_target["status"], old)

            no_reply = merge_job_record(
                {"status": old, "status_message": "broken", "final_text": "", "execution_status": "done"},
                {"status": "done", "status_message": "empty", "delivery_ok": True},
            )
            self.assertEqual(no_reply["status"], old)

        # deferred_delivery_failed: running/waiting_user -> failed when deferred checkpoint question fails delivery.
        for old in ("running", "waiting_user"):
            failed = merge_job_record(
                {"status": old, "status_message": "wait", "checkpoint_question_deferred": True,
                 "execution_status": "waiting_user"},
                {"status": "failed", "status_message": "q failed", "question_delivery_ok": False},
            )
            self.assertEqual(failed["status"], "failed")

    def test_policy_guard_finalized_locks_status_and_fields(self):
        locked = merge_job_record(
            {"status": "running", "status_message": "running", "auto_retry_state": "pending"},
            {"status": "done", "policy_guard_finalized": True, "policy_stop": {"category": "bio"},
             "final_text": "blocked text", "status_message": "stopped by policy"},
        )
        self.assertEqual(locked["status"], "cancelled")
        self.assertEqual(locked["execution_status"], "cancelled")
        self.assertFalse(locked["native_resume_allowed"])
        self.assertFalse(locked["verified_reply_authorized"])
        self.assertEqual(locked["verified_reply_state"], "revoked")
        self.assertEqual(locked["auto_retry_state"], "cancelled")

        # Subsequent writes cannot overwrite final_text/status_message unless policy_retry_unpromised=True.
        kept = merge_job_record(locked, {"status": "done", "final_text": "hijack", "status_message": "hijack"})
        self.assertEqual(kept["status"], "cancelled")
        self.assertEqual(kept["final_text"], "blocked text")
        self.assertEqual(kept["status_message"], "stopped by policy")

        unpromised = merge_job_record(
            locked,
            {"policy_retry_unpromised": True, "final_text": "no fallback", "status_message": "retry cancelled"},
        )
        self.assertEqual(unpromised["status"], "cancelled")
        self.assertEqual(unpromised["final_text"], "no fallback")
        self.assertEqual(unpromised["status_message"], "retry cancelled")


class QuestionTransitionMatrixTest(unittest.TestCase):
    def test_full_cartesian_question_transition_matrix(self):
        with tempfile.TemporaryDirectory() as tmp:
            qdir = Path(tmp) / "questions"
            qdir.mkdir()
            for idx, (old, new) in enumerate(itertools.product(ALL_QUESTION_STATES, ALL_QUESTION_STATES)):
                with self.subTest(old=old, new=new):
                    path = qdir / f"q{idx:03d}.json"
                    write_json(path, {"token": f"tok{idx:03d}", "status": old, "topic_id": "t1"})
                    invalidate_directory(qdir, path.name)
                    allowed = (old == new) or (new in QUESTION_TRANSITIONS[old])
                    if allowed:
                        updated = transition_question(path, status=new)
                        self.assertEqual(updated["status"], new)
                        if old != new and new in ("submitting", "answered", "set_aside"):
                            self.assertIn("answered_at", updated)
                        if old != new and new in ("cancelled", "superseded"):
                            self.assertIn("cancelled_at", updated)
                    else:
                        with self.assertRaises(ValueError):
                            transition_question(path, status=new)

    def test_transition_question_enforces_expected_old_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            qdir = Path(tmp) / "questions"
            qdir.mkdir()
            path = qdir / "q_guard.json"
            write_json(path, {"token": "tokguard", "status": "pending", "topic_id": "t1"})
            invalidate_directory(qdir, path.name)
            self.assertIsNone(transition_question(path, {"submitting"}, status="answered"))
            moved = transition_question(path, {"pending"}, status="submitting")
            self.assertIsNotNone(moved)
            self.assertEqual(moved["status"], "submitting")


class DualRetryMatrixTest(unittest.TestCase):
    def test_retry_pending_and_retry_queued_full_truth_table(self):
        self.assertFalse(retry_pending(None))
        self.assertFalse(retry_queued(None))
        for a_state, p_state in itertools.product(ALL_RETRY_STATES, ALL_RETRY_STATES):
            job = {"auto_retry_state": a_state, "policy_retry_state": p_state}
            with self.subTest(auto=a_state, policy=p_state):
                self.assertEqual(
                    retry_pending(job, include_queued=False),
                    (a_state in RETRY_PENDING_STATES) or (p_state in RETRY_PENDING_STATES),
                )
                self.assertEqual(
                    retry_pending(job, include_queued=True),
                    (a_state in RETRY_AHEAD_STATES) or (p_state in RETRY_AHEAD_STATES),
                )
                self.assertEqual(
                    retry_queued(job),
                    (a_state == "queued") or (p_state == "queued"),
                )

    def test_auto_retry_full_transition_matrix(self):
        states = tuple(auto_retry.AUTO_RETRY_TRANSITIONS.keys())
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            for idx, (old, new) in enumerate(itertools.product(states, states)):
                with self.subTest(old=old, new=new):
                    key = f"auto-{idx}"
                    upsert_job_record(state_dir, key, status="failed", auto_retry_state=old, job_id=idx + 1)
                    allowed = new in auto_retry.AUTO_RETRY_TRANSITIONS[old]
                    if allowed:
                        updated = auto_retry.advance(state_dir, key, old, new, auto_retry_note="ok")
                        self.assertIsNotNone(updated)
                        self.assertEqual(updated["auto_retry_state"], new)
                    else:
                        with self.assertRaises(ValueError):
                            auto_retry.advance(state_dir, key, old, new)

    def test_policy_retry_full_transition_matrix(self):
        states = tuple(policy_retry.POLICY_RETRY_TRANSITIONS.keys())
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            for idx, (old, new) in enumerate(itertools.product(states, states)):
                with self.subTest(old=old, new=new):
                    key = f"policy-{idx}"
                    upsert_job_record(state_dir, key, status="cancelled", policy_retry_state=old, job_id=idx + 1)
                    allowed = new in policy_retry.POLICY_RETRY_TRANSITIONS[old]
                    if allowed:
                        updated = policy_retry.advance(state_dir, key, old, new, policy_retry_note="ok")
                        self.assertIsNotNone(updated)
                        self.assertEqual(updated["policy_retry_state"], new)
                    else:
                        with self.assertRaises(ValueError):
                            policy_retry.advance(state_dir, key, old, new)

    def test_advance_rejects_stale_old_state_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            upsert_job_record(state_dir, "k1", status="failed", auto_retry_state="cancelled", job_id=1)
            self.assertIsNone(auto_retry.advance(state_dir, "k1", "pending", "submitting"))
            upsert_job_record(state_dir, "k2", status="cancelled", policy_retry_state="cancelled", job_id=2)
            self.assertIsNone(policy_retry.advance(state_dir, "k2", "pending", "submitting"))

    def test_policy_retry_advances_cleanly_while_auto_retry_is_locked_cancelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            upsert_job_record(
                state_dir,
                "k_guard",
                status="cancelled",
                policy_guard_finalized=True,
                auto_retry_state="cancelled",
                policy_retry_state="pending",
                job_id=7,
            )
            sub = policy_retry.advance(state_dir, "k_guard", "pending", "submitting")
            self.assertIsNotNone(sub)
            self.assertEqual(sub["auto_retry_state"], "cancelled")
            self.assertEqual(sub["policy_retry_state"], "submitting")
            queued = policy_retry.advance(state_dir, "k_guard", "submitting", "queued", retried_by="policy-retry-7")
            self.assertIsNotNone(queued)
            self.assertEqual(queued["policy_retry_state"], "queued")
            self.assertEqual(queued["auto_retry_state"], "cancelled")


def _make_controls(state_dir: Path, records: list[dict]) -> TaskControls:
    harness = SimpleNamespace(
        voice=mock.Mock(),
        topic_records=lambda ctx, chat_id, **kw: [dict(r) for r in records],
    )
    runtime = SimpleNamespace(log=lambda _: None)
    cards = SimpleNamespace(paint_record=lambda *a, **kw: None)
    return TaskControls(
        harness,
        runtime=runtime,
        messenger=mock.Mock(),
        cards=cards,
        questions=mock.Mock(),
        artifacts=mock.Mock(),
        models=mock.Mock(),
        steering=mock.Mock(),
        record_job_state=mock.Mock(),
    )


class StateMachineConcurrencyTest(unittest.TestCase):
    """Concurrency & invariant edge cases backed by unified waiting_on() and locked dispatch recheck."""

    def test_illegal_transition_must_not_pollute_business_fields_batch2(self):
        # Illegal transitions must revert status-bound fields (status, status_message, delivery_ok),
        # log a warning, and still preserve unrelated business fields in the same write.
        current = {"key": "k_cancel", "status": "cancelled", "status_message": "已停止", "delivery_ok": False}
        with self.assertLogs("covey.core.statuses", level="WARNING") as cm:
            merged = merge_job_record(
                current,
                {
                    "status": "waiting_user",
                    "status_message": "wait",
                    "delivery_ok": True,
                    "memory_notes": ["记下一条结论"],
                    "card_update_failures": 2,
                },
            )
        self.assertEqual(merged["status"], "cancelled")
        self.assertEqual(merged["status_message"], "已停止")
        self.assertIs(merged["delivery_ok"], False)
        self.assertEqual(merged["memory_notes"], ["记下一条结论"])
        self.assertEqual(merged["card_update_failures"], 2)
        self.assertTrue(any("rejected illegal job transition" in msg and "k_cancel" in msg for msg in cm.output))

        # upsert_job_record also rejects non-terminal illegal transitions without corrupting timings while keeping unrelated fields.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            upsert_job_record(state_dir, "k_ws", status="waiting_workspace", timings={"received": 10.0})
            with self.assertLogs("covey.core.statuses", level="WARNING"):
                after = upsert_job_record(
                    state_dir,
                    "k_ws",
                    status="done",
                    status_message="bad jump",
                    delivery_ok=True,
                    timings={"delivered": 20.0},
                    memory_notes=["保留业务字段"],
                )
            self.assertEqual(after["status"], "waiting_workspace")
            self.assertNotIn("delivery_ok", after)
            self.assertNotIn("delivered", after.get("timings", {}))
            self.assertEqual(after["memory_notes"], ["保留业务字段"])

    def test_illegal_transition_reverts_final_text_cancel_retry_and_updated_at(self):
        # Late illegal transition onto a delivered job must not clobber final_text, cancel/retry flags, or updated_at.
        delivered_at = "2026-12-06T01:00:00Z"
        current = {
            "key": "k_done",
            "status": "done",
            "execution_status": "done",
            "status_message": "已完成交付",
            "final_text": "已交付的完整结论",
            "auto_retry_state": "none",
            "updated_at": delivered_at,
        }
        with self.assertLogs("covey.core.statuses", level="WARNING") as cm:
            merged = merge_job_record(
                current,
                {
                    "status": "cancelled",
                    "status_message": "已停止",
                    "final_text": "已停止（覆盖正文）",
                    "auto_retry_state": "cancelled",
                    "cancel_requested_at": "2026-12-06T09:00:00Z",
                    "cancel_requested_by": "member",
                    "cancel_requested_by_id": "ou_member",
                    "cancel_reason": "timeout",
                    "never_started": True,
                    "updated_at": "2026-12-06T09:00:00Z",
                    "memory_notes": ["业务备注照常保留"],
                },
            )
        self.assertEqual(merged["status"], "done")
        self.assertEqual(merged["final_text"], "已交付的完整结论")
        self.assertEqual(merged["auto_retry_state"], "none")
        self.assertEqual(merged["updated_at"], delivered_at)
        for field in ("cancel_requested_at", "cancel_requested_by", "cancel_requested_by_id", "cancel_reason", "never_started"):
            self.assertNotIn(field, merged)
        self.assertEqual(merged["memory_notes"], ["业务备注照常保留"])
        self.assertTrue(any("final_text" in msg and "updated_at" in msg for msg in cm.output))

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            saved = upsert_job_record(
                state_dir,
                "k_done_disk",
                status="done",
                final_text="盘上已交付正文",
                auto_retry_state="none",
            )
            original_updated = saved["updated_at"]
            with self.assertLogs("covey.core.statuses", level="WARNING"):
                after = upsert_job_record(
                    state_dir,
                    "k_done_disk",
                    status="cancelled",
                    final_text="晚到停止正文",
                    auto_retry_state="cancelled",
                    cancel_requested_by="card",
                    cancel_reason="late_stop",
                    never_started=True,
                    memory_notes=["保留"],
                )
            self.assertEqual(after["status"], "done")
            self.assertEqual(after["final_text"], "盘上已交付正文")
            self.assertEqual(after["auto_retry_state"], "none")
            self.assertEqual(after["updated_at"], original_updated)
            for field in ("cancel_requested_by", "cancel_reason", "never_started"):
                self.assertNotIn(field, after)
            self.assertEqual(after["memory_notes"], ["保留"])

    def test_set_aside_restore_before_dispatch_must_block_queued_job_batch2(self):
        # Batch 2 state-machine line (waiting_on() + locked recheck in JobDispatch):
        # User set_aside question Q -> scheduler dequeues queued job B -> before JobDispatch runs B,
        # user clicks 撤销 restoring Q back to pending -> JobDispatch currently only checks status='set_aside'
        # without rechecking waiting_on(), letting B race past the reopened pending question card.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            qdir = state_dir / "questions"
            qdir.mkdir()
            qpath = qdir / "q_restored.json"
            write_json(
                qpath,
                {"token": "qrestored", "topic_id": "t1", "chat_id": "oc_1", "job_key": "om_prev",
                 "status": "pending", "blocking": True},
            )
            invalidate_directory(qdir, qpath.name)
            tdir = state_dir / "topics" / "t1"
            tdir.mkdir(parents=True)
            (tdir / "topic.json").write_text('{"topic_id":"t1","chat_id":"oc_1","harness_id":"codex","binding_revision":1}',
                                             encoding="utf-8")

            started = []
            app = SimpleNamespace(
                harness=SimpleNamespace(
                    context=SimpleNamespace(state_dir=state_dir),
                    ensure_started=lambda ctx: None,
                ),
                runtime=SimpleNamespace(unregister_reply_job=lambda j: None, in_runner=False),
                controls=SimpleNamespace(acknowledge_waiting_answer=lambda *a, **kw: None),
                record_job_state=lambda *a, **kw: None,
                process_reply_job=lambda job, ctx: started.append(job.message_id),
            )
            runtime = SimpleNamespace(in_runner=False, detached=lambda: False, log=lambda _: None,
                                      unregister_reply_job=lambda j: None)
            dispatch = JobDispatch()
            dispatch.apps = {"codex": app}
            dispatch.runtime = runtime
            dispatch.close_retired_jobs = lambda ctx: None
            dispatch.refuse_source = lambda a, j, c: False
            job = BridgeReplyJob(
                job_id=2,
                user_text="queued follow-up",
                chat_id="oc_1",
                message_id="om_queued",
                timeout=60,
                topic_id="t1",
                harness_id="codex",
                binding_revision=1,
            )
            with mock.patch("covey.app.turns.job_dispatch.check_or_raise", return_value=None), \
                 mock.patch("covey.app.turns.job_dispatch.context_for_job",
                            return_value=SimpleNamespace(state_dir=state_dir, topic_id="t1", chat_id="oc_1",
                                                         history_path=tdir / "history.jsonl")):
                dispatch._process_reply_job(job, SimpleNamespace(state_dir=state_dir))
            self.assertEqual(started, [], "queued job must not start after question was restored to pending")

    def test_answer_continuation_in_incoming_beats_plain_queued_job_batch2(self):
        # Batch 2 state-machine line (locked recheck & draining incoming before eligible()):
        # Answer continuation C is already enqueued in scheduler.incoming, while plain queued job B is in
        # scheduler.pending; eligible(0) only inspects pending[index+1:] and lets B jump ahead of C.
        incoming = queue.Queue()
        sched = scheduler_mod.WorkspaceScheduler(
            shutdown=threading.Event(),
            incoming=incoming,
            process=lambda j: None,
            log=lambda _: None,
            max_workers=2,
            state_dir=None,
        )
        plain = BridgeReplyJob(job_id=2, user_text="plain", chat_id="oc_1", message_id="om_plain",
                               timeout=60, topic_id="t1")
        answer = BridgeReplyJob(job_id=3, user_text="ans", chat_id="oc_1", message_id="answer-tok1",
                                timeout=60, topic_id="t1")
        sched.pending.append(plain)
        incoming.put(answer)
        self.assertFalse(
            sched.eligible(0),
            "plain queued job must not become eligible while an answer continuation is already queued in incoming",
        )

    def test_uncertain_question_wait_semantics_consistent_between_scheduler_and_stale_batch2(self):
        # Batch 2 state-machine line (unified waiting_on()):
        # An uncertain question blocks the scheduler queue (OPEN_QUESTIONS), yet stale_records ignores it,
        # leaving a topic permanently blocked with no automatic cleanup.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            old_ts = 1_700_000_000.0
            now_ts = old_ts + (stale.STALE_DAYS + 2) * 86400
            qdir = state_dir / "questions"
            qdir.mkdir()
            qpath = qdir / "q_uncertain.json"
            write_json(
                qpath,
                {"token": "quncertain", "topic_id": "t1", "chat_id": "oc_1", "job_key": "om_1",
                 "status": "uncertain", "blocking": True, "created_at": old_ts, "updated_at": old_ts},
            )
            invalidate_directory(qdir, qpath.name)
            self.assertTrue(scheduler_mod.topic_waiting_for_question(state_dir, "oc_1", "t1"))
            found = stale.stale_records(state_dir, [], set(), now=now_ts)
            self.assertEqual(
                len(found["questions"]),
                1,
                "an uncertain blocking question past STALE_DAYS must be surfaced",
            )

    def test_stop_auto_retry_cancels_both_retries_when_both_pending_batch2(self):
        # Batch 2 state-machine line: if a record ever has both auto_retry_state='pending' and
        # policy_retry_state='pending', stop_auto_retry returns immediately after cancelling auto_retry
        # and leaves policy_retry_state='pending'.
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            key = job_key("om_dual", 9)
            rec = upsert_job_record(
                state_dir,
                key,
                job_id=9,
                topic_id="t1",
                chat_id="oc_1",
                status="failed",
                auto_retry_state="pending",
                policy_retry_state="pending",
            )
            controls = _make_controls(state_dir, [rec])
            ctx = SimpleNamespace(state_dir=state_dir, topic_id="t1", chat_id="oc_1")
            controls.stop_auto_retry(ctx, "oc_1", 9)
            after = read_job_record(state_dir / "jobs" / f"{key}.json")
            self.assertEqual(after["auto_retry_state"], "cancelled")
            self.assertEqual(after["policy_retry_state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
