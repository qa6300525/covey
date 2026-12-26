"""Cross-event race & fault-sequence regression tests (T503-3) against real production entry points:
inbound claim + Manager restart gate (app/card_routing.py, core/run_dir.py), supplement delivery
reconciliation & rule-6 no-resend (app/steering.py, core/deliveries.py), and scheduler topic mutex /
quota / reserved slots / answer continuation ordering (core/scheduler.py, app/questions.py), plus
reproducible negative controls that disable one guard at a time and assert the same invariant fails."""
from __future__ import annotations

import hashlib
import os
import queue
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.butler import BUTLER, CHAT
from support.records import write_topic
from support.world import UnifiedCase
from covey.app import card_routing
from covey.core import butler as butler_contract
from covey.core import projects
from covey.core import run_dir as rd
from covey.core.deliveries import delivery_path, read_delivery
from covey.core.scheduler import WorkspaceScheduler
from covey.core.state import read_json, write_json
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import set_topic_project


def _inbound_claim_path(state_dir: Path, message_id: str) -> Path:
    digest = hashlib.sha256(message_id.encode()).hexdigest()
    return state_dir / card_routing.INBOUND_DIR / digest


class _RaceHelpers(UnifiedCase):
    """Shared real-entry invariant assertions reused by both positive tests and negative controls."""

    def _assert_restart_gate_defers_then_replays_once(self, message_id: str) -> None:
        state = self.ctx.state_dir
        routed: list[str] = []
        held: list[bool] = []
        event = self.event(message_id, "run once")

        def fake_butler_handle(ctx, ev, owner):
            routed.append(str(ev.get("message_id") or ""))
            return True

        with (
            mock.patch.object(rd, "RESTART_GATE_WAIT", 0.03),
            mock.patch("covey.feishu.event_spool.hold", side_effect=lambda: held.append(True)),
            mock.patch.object(self.app.butler, "handle_event", side_effect=fake_butler_handle),
        ):
            with rd.restart_gate(state, reason="unit-deploy", ttl=30.0):
                self.app.handle_event(event, self.ctx)
            self.assertEqual(routed, [], "restart gate active must block inbound routing")
            self.assertEqual(len(held), 1, "blocked inbound message must hold the event spool")
            self.assertFalse(_inbound_claim_path(state, message_id).exists(),
                             "blocked inbound message must not leave a dedup claim on disk")

            # After gate clears, the replayed message executes exactly once; a third copy is deduplicated.
            self.app.handle_event(event, self.ctx)
            self.app.handle_event(event, self.ctx)
            self.assertEqual(routed, [message_id])
            self.assertTrue(_inbound_claim_path(state, message_id).exists())

    def _assert_post_io_failure_preserves_dedup_and_blocks_replay(self, message_id: str) -> None:
        state = self.ctx.state_dir
        attempts: list[str] = []
        event = self.event(message_id, "side-effecting turn")

        def fail_after_io(ctx, ev, owner):
            attempts.append(str(ev.get("message_id") or ""))
            # Inner intent calls mark_io_started(); track_intent must propagate io_started to outer inbound intent.
            with rd.inflight_intent(state, kind="inner_send", key=f"inner-{message_id}") as inner:
                assert inner is not None
                inner.mark_io_started(step="feishu_send")
                raise rd.RestartGateBlockedError("gate closed mid-io")

        with (
            mock.patch.object(rd, "RESTART_GATE_WAIT", 0.03),
            mock.patch.object(self.app.butler, "handle_event", side_effect=fail_after_io),
        ):
            with self.assertRaises(rd.RestartGateBlockedError):
                self.app.handle_event(event, self.ctx)

            # Claim MUST survive post-IO error, intent MUST be uncertain (auto_resend=False), and replay MUST skip.
            self.assertTrue(_inbound_claim_path(state, message_id).exists(),
                            "post-IO failure must retain inbound dedup claim")
            intent_rec = read_json(rd.pending_intent_path(state, "inbound", message_id), {})
            self.assertEqual(intent_rec.get("status"), "uncertain")
            self.assertFalse(intent_rec.get("auto_resend"))

            self.app.handle_event(event, self.ctx)
            self.assertEqual(attempts, [message_id], "duplicate replay after post-IO error must never re-run")

    def _start_topic_and_get_running_job(self, root_mid: str = "src"):
        self.receive(root_mid, "initial task")
        app, ctx = self.route(root_mid)
        app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
        job = self.app.runtime.jobs.queue.get_nowait()
        job.execution_started = True
        return app, ctx, job

    def _assert_uncertain_steer_never_resends_then_reconciles_late_ack(self, mid: str) -> None:
        app, ctx, job = self._start_topic_and_get_running_job("steer-src")
        rdir = rd.run_dir(ctx.state_dir, job.message_id)
        (rdir / rd.ACKS).mkdir(parents=True, exist_ok=True)
        op_id = rd.new_op()
        calls: list[tuple[str, str]] = []

        class FailingControl:
            supports_steer = True
            remote = True

            def steer(self, text, event_id):
                calls.append((text, event_id))
                err = RuntimeError("runner ack timed out")
                err.op = op_id
                err.run_dir = str(rdir)
                raise err

        job.backend_control = FailingControl()
        with self.assertRaises(SteerUncertain):
            app.steering.deliver_steer(ctx, job, "补充内容", mid, record_history=False)

        path = delivery_path(ctx.state_dir, job.topic_id, mid)
        saved = read_delivery(path)
        self.assertEqual(saved["status"], "uncertain")
        self.assertEqual(len(calls), 1)

        # Second attempt while uncertain MUST NOT invoke control.steer again (rule 6).
        with self.assertRaises(SteerUncertain):
            app.steering.deliver_steer(ctx, job, "补充内容", mid, record_history=False)
        self.assertEqual(len(calls), 1, "uncertain supplement must never be auto-resent")

        # Late runner ack arrives on disk: next call reconciles to 'sent' without resending.
        rd.ack(rdir, op_id, True)
        settled = app.steering.deliver_steer(ctx, job, "补充内容", mid, record_history=False)
        self.assertEqual(settled["status"], "sent")
        self.assertEqual(len(calls), 1, "reconciled late ack must not invoke control.steer again")

    def _assert_scheduler_enforces_quota_and_reserved_slots(self) -> None:
        shutdown = threading.Event()
        release = threading.Event()
        incoming: queue.Queue = queue.Queue()
        started: list[str] = []
        active_now: set[str] = set()
        peak_total = 0
        peak_ordinary = 0
        ord_two = threading.Event()
        ord_three = threading.Event()
        butler_started = threading.Event()
        lead_started = threading.Event()
        lock = threading.Lock()
        self.addCleanup(release.set)
        self.addCleanup(shutdown.set)

        def is_reserved(mid: str) -> bool:
            return mid in ("butler-1", "lead-1")

        def process(job):
            nonlocal peak_total, peak_ordinary
            with lock:
                started.append(job.message_id)
                active_now.add(job.message_id)
                peak_total = max(peak_total, len(active_now))
                peak_ordinary = max(peak_ordinary, sum(1 for m in active_now if not is_reserved(m)))
                ord_count = sum(1 for m in started if not is_reserved(m))
                if ord_count >= 2:
                    ord_two.set()
                if ord_count >= 3:
                    ord_three.set()
                if job.message_id == "butler-1":
                    butler_started.set()
                if job.message_id == "lead-1":
                    lead_started.set()
            release.wait(5)
            with lock:
                active_now.discard(job.message_id)

        # max_workers=4 -> topic_limit(4)=2 ordinary slots + 2 reserved slots (butler + project lead).
        lead_tid = projects.lead_topic_id(CHAT, "abc123def456")
        write_topic(self.ctx.state_dir, {"chat_id": CHAT, "topic_id": lead_tid}, topic_id=lead_tid)
        set_topic_project(self.ctx.state_dir, lead_tid, "abc123def456", projects.LEAD)
        prev_state = butler_contract.configure_state(self.ctx.state_dir)
        self.addCleanup(butler_contract.configure_state, prev_state)

        for i in range(3):
            incoming.put(SimpleNamespace(
                message_id=f"ord-{i}", chat_id=CHAT, topic_id=f"topic-{i}",
                cancel_event=threading.Event(), start_held_until=0,
            ))
        incoming.put(SimpleNamespace(
            message_id="butler-1", chat_id=CHAT, topic_id=BUTLER,
            cancel_event=threading.Event(), start_held_until=0,
        ))
        incoming.put(SimpleNamespace(
            message_id="lead-1", chat_id=CHAT, topic_id=lead_tid,
            cancel_event=threading.Event(), start_held_until=0,
        ))

        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            sched = WorkspaceScheduler(shutdown, incoming, process, lambda _: None, max_workers=4)
            thread = threading.Thread(target=sched.run, daemon=True)
            thread.start()
            try:
                self.assertTrue(ord_two.wait(2), "first two ordinary jobs should start")
                self.assertTrue(butler_started.wait(2), "butler should take a reserved slot immediately")
                self.assertTrue(lead_started.wait(2), "lead should take the second reserved slot immediately")
                self.assertFalse(ord_three.wait(0.25), "3rd ordinary job must wait while ordinary share (2) is full")
                self.assertLessEqual(peak_ordinary, 2, "ordinary topics must never consume reserved slots")
                self.assertLessEqual(peak_total, 4, "total active jobs must never exceed max_workers")
                release.set()
                self.assertTrue(ord_three.wait(2), "3rd ordinary job should run once a slot frees up")
            finally:
                release.set()
                shutdown.set()
                thread.join(3)
        self.assertFalse(thread.is_alive())


class InboundRestartGateRaceTest(_RaceHelpers):
    def test_restart_gate_blocks_inbound_without_dedup_then_replays_once(self):
        self._assert_restart_gate_defers_then_replays_once("om_gate_1")

    def test_pre_io_restart_gate_error_rolls_back_claim_while_post_io_error_preserves_dedup_and_marks_uncertain(self):
        state = self.ctx.state_dir
        pre_io_mid = "om_pre_io_1"
        calls: list[int] = []
        held: list[bool] = []

        def fail_once_before_io(ctx, ev, owner):
            calls.append(1)
            if len(calls) == 1:
                raise rd.RestartGateBlockedError("gate tripped before io")
            return True

        with (
            mock.patch.object(rd, "RESTART_GATE_WAIT", 0.03),
            mock.patch("covey.feishu.event_spool.hold", side_effect=lambda: held.append(True)),
            mock.patch.object(self.app.butler, "handle_event", side_effect=fail_once_before_io),
        ):
            self.app.handle_event(self.event(pre_io_mid, "pre-io retry"), self.ctx)
            self.assertEqual(len(held), 1)
            self.assertFalse(_inbound_claim_path(state, pre_io_mid).exists(),
                             "pre-IO RestartGateBlockedError must roll back dedup claim")
            self.app.handle_event(self.event(pre_io_mid, "pre-io retry"), self.ctx)
            self.assertEqual(len(calls), 2, "rolled-back pre-IO message should replay cleanly")
            self.assertTrue(_inbound_claim_path(state, pre_io_mid).exists())

        self._assert_post_io_failure_preserves_dedup_and_blocks_replay("om_post_io_1")

    def test_orphan_submitting_intent_reconciles_to_uncertain_and_blocks_auto_resend(self):
        state = self.ctx.state_dir
        # Live intent owned by current process must trigger Manager restart refusal.
        live = rd.begin_inflight_intent(state, kind="submission", key="live-key-1")
        self.assertIsNotNone(live)
        refusals = rd.pending_intent_refusals(state)
        self.assertTrue(any("live-key-1" in line for line in refusals))
        live.commit()
        self.assertEqual(rd.pending_intent_refusals(state), [])

        # Orphaned submitting intent from a dead PID reconciles to uncertain and blocks resend.
        orphan_path = rd.pending_intent_path(state, "submission", "orphan-key-1")
        write_json(orphan_path, {
            "schema_version": 1,
            "kind": "submission",
            "key": "orphan-key-1",
            "status": "submitting",
            "io_started": True,
            "auto_resend": False,
            "created_at": time.time() - 5,
            "updated_at": time.time() - 5,
            "process": {"pid": 99999999, "start_ticks": "0", "boot_id": "dead-boot"},
        }, ensure_ascii=False)
        with mock.patch.object(rd, "owned_state", return_value=False):
            self.assertEqual(rd.pending_intent_refusals(state), [])
            reconciled = rd.reconcile_pending_intents(state)
            self.assertEqual(len(reconciled), 1)
            self.assertEqual(reconciled[0]["status"], "uncertain")
            self.assertFalse(reconciled[0]["auto_resend"])
            with self.assertRaises(rd.UncertainIntentError):
                rd.begin_inflight_intent(state, kind="submission", key="orphan-key-1")


class SteeringDeliveryRaceTest(_RaceHelpers):
    def test_uncertain_steer_never_auto_resends_and_reconciles_on_late_runner_ack(self):
        self._assert_uncertain_steer_never_resends_then_reconciles_late_ack("om_steer_uncertain_1")

    def test_restart_gate_blocks_steer_without_leaving_submitting_or_calling_backend(self):
        app, ctx, job = self._start_topic_and_get_running_job("steer-gate-src")
        called: list[str] = []
        job.backend_control = SimpleNamespace(
            supports_steer=True, remote=False, steer=lambda text, mid: called.append(mid) or "sent",
        )
        mid = "om_steer_blocked_1"
        with mock.patch.object(rd, "RESTART_GATE_WAIT", 0.03):
            with rd.restart_gate(ctx.state_dir, reason="deploy", ttl=30.0):
                with self.assertRaises(SteerRefused):
                    app.steering.deliver_steer(ctx, job, "补充", mid, record_history=False)
        self.assertEqual(called, [])
        self.assertIsNone(read_delivery(delivery_path(ctx.state_dir, job.topic_id, mid)))

    def test_steer_queued_job_preserves_queue_on_refused_but_cancels_duplicate_run_on_uncertain(self):
        app, ctx, running = self._start_topic_and_get_running_job("steer-q-src")
        running.backend_control = SimpleNamespace(supports_steer=True, remote=False, steer=lambda *a: "sent")

        queued_refused = make_job(
            job_id=running.job_id + 1, message_id="om_q_refused", chat_id="chat",
            topic_id=ctx.topic_id, user_text="q1", steer_target_job_id=running.job_id,
        )
        app.runtime.jobs.register(queued_refused)
        with mock.patch.object(app.steering, "deliver_steer", side_effect=SteerRefused("paused")):
            taken = app.steering.steer_queued_job(ctx, "chat", queued_refused, "om_q_refused", auto=True)
        self.assertFalse(taken)
        self.assertFalse(queued_refused.cancelled_before_start)

        queued_uncertain = make_job(
            job_id=running.job_id + 2, message_id="om_q_uncertain", chat_id="chat",
            topic_id=ctx.topic_id, user_text="q2", steer_target_job_id=running.job_id,
        )
        app.runtime.jobs.register(queued_uncertain)
        dpath = delivery_path(ctx.state_dir, running.topic_id, "queued-steer-om_q_uncertain")
        write_json(dpath, {"status": "uncertain", "job_id": running.job_id, "topic_id": running.topic_id,
                           "mid": "queued-steer-om_q_uncertain"})
        with (
            mock.patch.object(app.steering, "deliver_steer", side_effect=SteerUncertain("maybe sent")),
            mock.patch.object(app.steering, "watch_steer"),
        ):
            taken = app.steering.steer_queued_job(ctx, "chat", queued_uncertain, "om_q_uncertain", auto=True)
        self.assertTrue(taken)
        self.assertTrue(queued_uncertain.cancelled_before_start,
                        "uncertain queued steer must cancel standalone run so work never executes twice")


class SchedulerRaceAndAnswerOrderTest(_RaceHelpers):
    def test_same_topic_mutex_fifo_and_hold_blocks_only_own_topic(self):
        shutdown = threading.Event()
        incoming: queue.Queue = queue.Queue()
        a1_release = threading.Event()
        a1_started = threading.Event()
        a2_started = threading.Event()
        b1_started = threading.Event()
        active_topics: dict[tuple[str, str], int] = {}
        order_a: list[str] = []
        mutex_violated = False
        lock = threading.Lock()
        self.addCleanup(a1_release.set)
        self.addCleanup(shutdown.set)

        def process(job):
            nonlocal mutex_violated
            key = (job.chat_id, job.topic_id)
            with lock:
                active_topics[key] = active_topics.get(key, 0) + 1
                if active_topics[key] > 1:
                    mutex_violated = True
                if job.topic_id == "topic-a":
                    order_a.append(job.message_id)
            try:
                if job.message_id == "a1":
                    a1_started.set()
                    a1_release.wait(3)
                elif job.message_id == "a2":
                    a2_started.set()
                elif job.message_id == "b1":
                    b1_started.set()
            finally:
                with lock:
                    active_topics[key] -= 1

        now = time.time()
        a1 = SimpleNamespace(message_id="a1", chat_id=CHAT, topic_id="topic-a",
                             cancel_event=threading.Event(), start_held_until=now + 0.25)
        a2 = SimpleNamespace(message_id="a2", chat_id=CHAT, topic_id="topic-a",
                             cancel_event=threading.Event(), start_held_until=0)
        b1 = SimpleNamespace(message_id="b1", chat_id=CHAT, topic_id="topic-b",
                             cancel_event=threading.Event(), start_held_until=0)
        for job in (a1, a2, b1):
            incoming.put(job)

        sched = WorkspaceScheduler(shutdown, incoming, process, lambda _: None, max_workers=4)
        thread = threading.Thread(target=sched.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(b1_started.wait(1), "unrelated topic must run while topic-a head is held")
            self.assertFalse(a2_started.is_set(), "topic-a second job must not overtake held head a1")
            self.assertTrue(a1_started.wait(2), "a1 must start once hold expires")
            self.assertFalse(a2_started.wait(0.15), "a2 must wait while a1 is still active")
            a1_release.set()
            self.assertTrue(a2_started.wait(2))
        finally:
            a1_release.set()
            shutdown.set()
            thread.join(3)
        self.assertFalse(mutex_violated)
        self.assertEqual(order_a, ["a1", "a2"])

    def test_quota_and_reserved_slots_protect_butler_and_lead_under_ordinary_saturation(self):
        self._assert_scheduler_enforces_quota_and_reserved_slots()

    def test_question_answer_gate_uncertain_and_cancelled_head_yields_to_answer_continuation(self):
        app, ctx, job = self._start_topic_and_get_running_job("ans-src")
        token = "abcdef0123456789"
        q_path = ctx.state_dir / "questions" / f"{token}.json"
        write_json(q_path, {
            "token": token,
            "status": "pending",
            "chat_id": "chat",
            "topic_id": ctx.topic_id,
            "job_id": job.job_id,
            "questions": [{"id": "q1", "question": "继续？", "options": [{"label": "继续"}]}],
            "body_delivery_required": False,
        })

        # 1. Restart gate active refuses answer submission and leaves question pending.
        with mock.patch.object(rd, "RESTART_GATE_WAIT", 0.03):
            with rd.restart_gate(ctx.state_dir, reason="deploy", ttl=30.0):
                with self.assertRaises(rd.RestartGateBlockedValueError):
                    app.questions.submit_answer(ctx, "chat", token, {"option_0": "0"}, "ev_gate")
        self.assertEqual(read_json(q_path)["status"], "pending")

        # 2. Failure during delivery transitions question to uncertain and blocks duplicate submit.
        with mock.patch.object(app.questions, "_deliver_answer", side_effect=RuntimeError("boom")):
            with self.assertRaises(RuntimeError):
                app.questions.submit_answer(ctx, "chat", token, {"option_0": "0"}, "ev_fail")
        self.assertEqual(read_json(q_path)["status"], "uncertain")
        with self.assertRaisesRegex(ValueError, "送达状态未确认"):
            app.questions.submit_answer(ctx, "chat", token, {"option_0": "0"}, "ev_dup")

        # 3. Scheduler skips cancelled head and dispatches answer continuation ahead of trailing ordinary turn.
        shutdown = threading.Event()
        incoming: queue.Queue = queue.Queue()
        ran: list[str] = []
        done = threading.Event()
        self.addCleanup(shutdown.set)

        def process(item):
            ran.append(item.message_id)
            if len(ran) == 2:
                done.set()

        cancelled_head = SimpleNamespace(
            message_id="om_stale_head", chat_id=CHAT, topic_id=ctx.topic_id,
            cancel_event=threading.Event(), start_held_until=0, cancelled_before_start=True,
        )
        answer_job = SimpleNamespace(
            message_id="answer-" + token, chat_id=CHAT, topic_id=ctx.topic_id,
            cancel_event=threading.Event(), start_held_until=0, cancelled_before_start=False,
        )
        trailing = SimpleNamespace(
            message_id="om_after_answer", chat_id=CHAT, topic_id=ctx.topic_id,
            cancel_event=threading.Event(), start_held_until=0, cancelled_before_start=False,
        )
        for item in (cancelled_head, answer_job, trailing):
            incoming.put(item)

        sched = WorkspaceScheduler(shutdown, incoming, process, lambda _: None, max_workers=4)
        thread = threading.Thread(target=sched.run, daemon=True)
        thread.start()
        try:
            self.assertTrue(done.wait(2))
        finally:
            shutdown.set()
            thread.join(3)
        self.assertEqual(ran, ["answer-" + token, "om_after_answer"])


class NegativeControlMutationTest(_RaceHelpers):
    """Reproducible negative controls: temporarily disabling a single guard makes the exact same
    production invariant assertion fail with AssertionError (proving each test has real fault power)."""

    def test_negative_control_removing_restart_gate_guard_breaks_inbound_invariant(self):
        with mock.patch.object(rd, "restart_gate_active", return_value=False):
            with self.assertRaises(AssertionError):
                self._assert_restart_gate_defers_then_replays_once("om_neg_gate")

    def test_negative_control_allowing_post_io_claim_rollback_breaks_dedup_invariant(self):
        def buggy_rollback(intent_self):
            if intent_self.claim_path is not None:
                intent_self.claim_path.unlink(missing_ok=True)
            intent_self.abort()
            return True

        def buggy_mark_io(intent_self, **meta):
            # Simulate losing io_started propagation to outer inbound intent so rollback runs after I/O.
            intent_self._mark_self_io_started(**meta)

        with (
            mock.patch.object(rd.InflightIntent, "mark_io_started", buggy_mark_io),
            mock.patch.object(rd.InflightIntent, "rollback_claim", buggy_rollback),
        ):
            with self.assertRaises(AssertionError):
                self._assert_post_io_failure_preserves_dedup_and_blocks_replay("om_neg_post_io")

    def test_negative_control_bypassing_uncertain_steer_guard_breaks_no_resend_invariant(self):
        orig_read_delivery = read_delivery
        orig_begin_intent = rd.begin_inflight_intent

        def buggy_read_delivery(path):
            rec = orig_read_delivery(path)
            if isinstance(rec, dict) and rec.get("status") == "uncertain":
                return None  # Pretend prior uncertain delivery record was forgotten.
            return rec

        def buggy_begin_intent(*args, **kwargs):
            kwargs["allow_uncertain"] = True  # Also bypass pending-intent uncertain guard.
            return orig_begin_intent(*args, **kwargs)

        with (
            mock.patch("covey.app.steering.read_delivery", side_effect=buggy_read_delivery),
            mock.patch.object(rd, "begin_inflight_intent", side_effect=buggy_begin_intent),
        ):
            with self.assertRaises(AssertionError):
                self._assert_uncertain_steer_never_resends_then_reconciles_late_ack("om_neg_steer")

    def test_negative_control_removing_reserved_slot_quota_breaks_scheduler_invariant(self):
        # Allowing ordinary topics to consume all max_workers slots violates reserved slot protection.
        with mock.patch("covey.core.scheduler.topic_limit", side_effect=lambda limit: limit):
            with self.assertRaises(AssertionError):
                self._assert_scheduler_enforces_quota_and_reserved_slots()


if __name__ == "__main__":
    unittest.main()
