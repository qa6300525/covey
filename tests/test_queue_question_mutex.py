"""待执行队列与问题卡互斥调度、跨进程缓存同步、网页展示及时间线归位回归测试。"""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.fake_backends import codex_context
from support.records import state_dir, write_job, write_topic

from covey.app.clicks.task_controls import TaskControls
from covey.app.runtime import JobRegistry, job_stage
from covey.app.turns import detached
from covey.app.turns.job_dispatch import JobDispatch
from covey.cards.question_cards import SET_ASIDE
from covey.core import butler, projects, turn_source
from covey.core.history_storage import append_history
from covey.core.jobs import BridgeReplyJob, find_job_record
from covey.core.scheduler import WorkspaceScheduler, is_answer_continuation, topic_waiting_for_question
from covey.core.state import write_json
from covey.core.store import directory_store
from test_web_queue_send import make_live_job
from test_web_sync import T0, TOPIC, WebCase, at

CHAT = "oc_owner_dm"
PID = "a1b2c3d4e5f6"
LEAD = projects.lead_topic_id(CHAT, PID)


def _write_question(state: Path, token: str, **fields) -> Path:
    path = state / "questions" / f"{token}.json"
    record = {
        "schema_version": 1,
        "revision": 1,
        "token": token,
        "topic_id": TOPIC,
        "chat_id": CHAT,
        "job_id": 1,
        "job_key": "k1",
        "blocking": True,
        "status": "pending",
        "display_pending": False,
        "body_delivery_required": True,
        "body_delivery_confirmed": True,
        "question_message_id": f"om_q_{token}",
        "created_at": T0 + 10,
        "questions": [{"id": "q1", "question": "是否确认落盘生效？", "options": [{"label": "确认（推荐）"}]}],
        **fields,
    }
    write_json(path, record, ensure_ascii=False)
    return path


def _sched_job(job_id: int, message_id: str, *, topic_id: str = TOPIC, chat_id: str = CHAT,
               turn_source_data: dict | None = None):
    job = SimpleNamespace(
        job_id=job_id,
        message_id=message_id,
        chat_id=chat_id,
        topic_id=topic_id,
        workdir=Path("/tmp/work"),
        cancel_event=threading.Event(),
        cancelled_before_start=False,
        start_held_until=0.0,
    )
    if turn_source_data:
        job.turn_source = turn_source_data
    return job


class SchedulerQuestionMutexTest(unittest.TestCase):
    def test_queued_follow_up_pauses_behind_pending_and_submitting_question_and_runs_after_chained_answers(self):
        state = state_dir(self)
        shutdown = threading.Event()
        incoming = queue.Queue()
        self.addCleanup(shutdown.set)

        order = []
        j1_done = threading.Event()
        a1_done = threading.Event()
        a2_done = threading.Event()
        q2_done = threading.Event()
        release_j1 = threading.Event()
        self.addCleanup(release_j1.set)

        def process(job):
            order.append(job.message_id)
            if job.message_id == "j1":
                release_j1.wait(3)
                write_job(state, "j1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="j1",
                          status="waiting_user", execution_status="waiting_user")
                _write_question(state, "1111111111111111", job_id=1, job_key="j1", status="pending")
                j1_done.set()
            elif job.message_id == "answer-1111111111111111":
                # First answer turn asks a second blocking question: queued follow-up must stay paused.
                write_job(state, "answer-1111111111111111", topic_id=TOPIC, chat_id=CHAT, job_id=3,
                          message_id="answer-1111111111111111", status="waiting_user", execution_status="waiting_user")
                _write_question(state, "2222222222222222", job_id=3, job_key="answer-1111111111111111",
                                status="pending")
                a1_done.set()
            elif job.message_id == "answer-2222222222222222":
                write_job(state, "answer-2222222222222222", topic_id=TOPIC, chat_id=CHAT, job_id=4,
                          message_id="answer-2222222222222222", status="done", execution_status="done")
                a2_done.set()
            elif job.message_id == "web-queued-1":
                q2_done.set()

        scheduler = WorkspaceScheduler(shutdown, incoming, process, lambda _: None, state_dir=state)
        thread = threading.Thread(target=scheduler.run, daemon=True)
        thread.start()
        try:
            write_job(state, "j1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="j1", status="running")
            incoming.put(_sched_job(1, "j1"))
            incoming.put(_sched_job(2, "web-queued-1"))
            release_j1.set()
            self.assertTrue(j1_done.wait(3))
            # While question 1 is pending, web-queued-1 must stay paused.
            time.sleep(0.35)
            self.assertEqual(order, ["j1"])

            # During the submitting window (before answer continuation is queued), web-queued-1 must still stay paused.
            _write_question(state, "1111111111111111", job_id=1, job_key="j1", status="submitting")
            time.sleep(0.35)
            self.assertEqual(order, ["j1"])

            # Answer 1 is queued and Q1 is committed answered: answer-1 must jump ahead of web-queued-1.
            write_job(state, "j1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="j1",
                      status="continued", resumed_by="answer-1111111111111111")
            incoming.put(_sched_job(3, "answer-1111111111111111",
                                    turn_source_data={"v": 1, "kind": turn_source.ANSWER}))
            _write_question(state, "1111111111111111", job_id=1, job_key="j1", status="answered")
            self.assertTrue(a1_done.wait(3))

            # Answer 1 produced Q2, so web-queued-1 must remain paused.
            time.sleep(0.35)
            self.assertEqual(order, ["j1", "answer-1111111111111111"])

            # Answer 2 finishes with no open question: web-queued-1 now runs automatically.
            write_job(state, "answer-1111111111111111", topic_id=TOPIC, chat_id=CHAT, job_id=3,
                      message_id="answer-1111111111111111", status="continued",
                      resumed_by="answer-2222222222222222")
            incoming.put(_sched_job(4, "answer-2222222222222222",
                                    turn_source_data={"v": 1, "kind": turn_source.ANSWER}))
            _write_question(state, "2222222222222222", job_id=3, job_key="answer-1111111111111111", status="answered")
            self.assertTrue(a2_done.wait(3))
            self.assertTrue(q2_done.wait(3))
            self.assertEqual(order, ["j1", "answer-1111111111111111", "answer-2222222222222222", "web-queued-1"])
        finally:
            shutdown.set()
            thread.join(3)

    def test_uncertain_question_holds_queue_while_other_topic_runs_and_set_aside_or_orphan_resumes(self):
        state = state_dir(self)
        other_topic = "b" * 64
        shutdown = threading.Event()
        incoming = queue.Queue()
        self.addCleanup(shutdown.set)

        other_done = threading.Event()
        paused_done = threading.Event()

        def process(job):
            if job.topic_id == other_topic:
                other_done.set()
            elif job.message_id == "web-q":
                paused_done.set()

        write_job(state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="k1", status="waiting_user")
        _write_question(state, "aaaaaaaaaaaaaaaa", job_id=1, job_key="k1", status="uncertain")

        scheduler = WorkspaceScheduler(shutdown, incoming, process, lambda _: None, state_dir=state)
        thread = threading.Thread(target=scheduler.run, daemon=True)
        thread.start()
        try:
            incoming.put(_sched_job(2, "web-q", topic_id=TOPIC))
            incoming.put(_sched_job(3, "other-m", topic_id=other_topic))
            # Unrelated topic must not be blocked by TOPIC's uncertain question.
            self.assertTrue(other_done.wait(3))
            time.sleep(0.3)
            self.assertFalse(paused_done.is_set())

            # Setting aside the question unblocks the queued job even while k1 still sits at waiting_user.
            _write_question(state, "aaaaaaaaaaaaaaaa", job_id=1, job_key="k1", status=SET_ASIDE)
            self.assertTrue(paused_done.wait(3))
        finally:
            shutdown.set()
            thread.join(3)

        # An orphaned native_live_question whose own task already failed must not deadlock the queue.
        state2 = state_dir(self)
        write_job(state2, "dead-1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="dead-1", status="failed")
        _write_question(state2, "bbbbbbbbbbbbbbbb", job_id=1, job_key="dead-1",
                        status="pending", native_live_question=True)
        self.assertFalse(topic_waiting_for_question(state2, CHAT, TOPIC))

    def test_top_level_butler_and_lead_queues_ignore_open_questions(self):
        state = state_dir(self)
        with mock.patch.dict(os.environ, {butler.ENV: "1", projects.ENV: "1"}):
            butler_tid = butler.butler_topic_id(CHAT)
            _write_question(state, "cccccccccccccccc", topic_id=butler_tid, chat_id=CHAT, status="pending")
            self.assertFalse(topic_waiting_for_question(state, CHAT, butler_tid))

            write_json(state / "projects" / f"{PID}.json", {
                "id": PID, "chat_id": CHAT, "name": "测试专项", "goal": "验证",
                "state": projects.ACTIVE, "lead_topic_id": LEAD, "members": [],
            })
            write_topic(state, topic_id=LEAD, chat_id=CHAT, harness_id="claude",
                        project={"id": PID, "role": projects.LEAD})
            _write_question(state, "dddddddddddddddd", topic_id=LEAD, chat_id=CHAT, status="pending")
            self.assertFalse(topic_waiting_for_question(state, CHAT, LEAD))

            member_tid = "e" * 32
            write_topic(state, topic_id=member_tid, chat_id=CHAT, harness_id="claude",
                        project={"id": PID, "role": projects.MEMBER})
            _write_question(state, "dededededededede", topic_id=member_tid, chat_id=CHAT, status="pending")
            self.assertTrue(topic_waiting_for_question(state, CHAT, member_tid))

    def test_adopted_runner_bypasses_open_question_block_and_precedes_queued_jobs(self):
        state = state_dir(self)
        shutdown = threading.Event()
        incoming = queue.Queue()
        self.addCleanup(shutdown.set)

        write_job(state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="k1",
                  status="waiting_user", execution_status="waiting_user")
        _write_question(state, "abababababababab", job_id=1, job_key="k1", status="pending", display_pending=True)

        order = []
        adopted_ran = threading.Event()
        answer_ran = threading.Event()
        release_adopted = threading.Event()
        self.addCleanup(release_adopted.set)

        def process(job):
            order.append(job.message_id)
            if job.message_id == "k1":
                adopted_ran.set()
                release_adopted.wait(3)
            elif job.message_id == "answer-abababababababab":
                answer_ran.set()

        adopted = _sched_job(1, "k1")
        adopted.detached_run_dir = state / "runs" / "k1"
        adopted.start_held_until = time.time() + 60.0  # Already running before restart; hold must not block watching.
        queued_ordinary = _sched_job(2, "web-queued-after-restart")
        queued_answer = _sched_job(3, "answer-abababababababab",
                                   turn_source_data={"v": 1, "kind": turn_source.ANSWER})

        scheduler = WorkspaceScheduler(shutdown, incoming, process, lambda _: None, state_dir=state)
        thread = threading.Thread(target=scheduler.run, daemon=True)
        thread.start()
        try:
            # Even if queued follow-ups or answer continuations sit ahead in pending, the adopted runner runs first.
            incoming.put(queued_ordinary)
            incoming.put(queued_answer)
            incoming.put(adopted)
            self.assertTrue(adopted_ran.wait(3))
            self.assertEqual(order, ["k1"])

            release_adopted.set()
            self.assertTrue(answer_ran.wait(3))
            time.sleep(0.3)
            # Ordinary queued follow-up stays blocked behind the still-pending question.
            self.assertEqual(order, ["k1", "answer-abababababababab"])
        finally:
            shutdown.set()
            thread.join(3)

    def test_scheduler_waiting_uses_readonly_avoids_10hz_lock_polling_and_wakes_on_question_write(self):
        from covey.core import scheduler as sched_mod
        state = state_dir(self)
        write_job(state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="k1", status="waiting_user")
        _write_question(state, "1212121212121212", job_id=1, job_key="k1", status="pending")

        # topic_waiting_for_question must query questions/jobs with readonly=True.
        q_store = directory_store(state / "questions")
        j_store = directory_store(state / "jobs")
        readonly_flags = []
        real_q_query, real_j_query = q_store.query, j_store.query

        def wrap_query(fn):
            def inner(*args, **kwargs):
                readonly_flags.append(bool(kwargs.get("readonly")))
                return fn(*args, **kwargs)
            return inner

        with mock.patch.object(q_store, "query", side_effect=wrap_query(real_q_query)), \
                mock.patch.object(j_store, "query", side_effect=wrap_query(real_j_query)):
            self.assertTrue(topic_waiting_for_question(state, CHAT, TOPIC))
        self.assertTrue(readonly_flags)
        self.assertTrue(all(readonly_flags), readonly_flags)

        # Waiting state must back off instead of polling at 10 Hz under scheduler.lock, and wake promptly on write.
        shutdown = threading.Event()
        incoming = queue.Queue()
        self.addCleanup(shutdown.set)
        ran = threading.Event()
        scheduler = WorkspaceScheduler(shutdown, incoming, lambda _j: ran.set(), lambda _: None, state_dir=state)
        checks = []
        lock_held = []
        real_waiting = sched_mod.topic_waiting_for_question

        def spy_waiting(sdir, cid, tid):
            checks.append(time.monotonic())
            lock_held.append(scheduler.lock.locked())
            return real_waiting(sdir, cid, tid)

        with mock.patch.object(sched_mod, "topic_waiting_for_question", side_effect=spy_waiting):
            thread = threading.Thread(target=scheduler.run, daemon=True)
            thread.start()
            try:
                incoming.put(_sched_job(2, "web-wait-1", topic_id=TOPIC))
                time.sleep(1.3)
                self.assertFalse(ran.is_set())
                # At 10 Hz there would be ~13 checks; with backoff (0.5 s -> 1.0 s -> ...) there are at most 4.
                self.assertLessEqual(len(checks), 4, f"too many waiting checks: {len(checks)}")
                self.assertTrue(all(not held for held in lock_held), f"lock held during query: {lock_held}")
                # Unblocking question wakes the scheduler promptly without waiting for max backoff.
                t0 = time.monotonic()
                _write_question(state, "1212121212121212", job_id=1, job_key="k1", status=SET_ASIDE)
                self.assertTrue(ran.wait(1.0))
                self.assertLess(time.monotonic() - t0, 0.8)
            finally:
                shutdown.set()
                thread.join(3)


class QueueQuestionSubmissionAndControlsTest(unittest.TestCase):
    def test_ahead_of_lets_answer_continuation_bypass_paused_queued_jobs_only(self):
        registry = JobRegistry()
        paused = make_live_job(2, "web-q2", started=False)
        registry.register(paused)

        answer = make_live_job(3, "answer-1111111111111111", started=False)
        registry.register(answer)
        # Unstarted ordinary queued job is not ahead of an answer continuation.
        self.assertEqual(registry.ahead_of(answer), [])
        # Asking task still registered at or before after_job_id stays ahead of its answer continuation.
        asking = make_live_job(1, "om_ask", started=False)
        registry.register(asking)
        self.assertEqual([j.job_id for j in registry.ahead_of(answer, after_job_id=1)], [1])
        # Ordinary queued job #4 still sees earlier jobs ahead of it.
        later = make_live_job(4, "web-q4", started=False)
        registry.register(later)
        self.assertEqual([j.job_id for j in registry.ahead_of(later)], [1, 2, 3])

        # A started running job IS ahead of a later answer continuation even without after_job_id.
        asking.execution_started = True
        self.assertEqual([j.job_id for j in registry.ahead_of(answer)], [1])

    def test_acknowledge_waiting_answer_preserves_waiting_user_while_question_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            ctx = dataclasses.replace(codex_context(Path(tmp), "app-server"), topic_id=TOPIC)
            state = ctx.state_dir
            prev = write_job(state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="k1",
                             status="waiting_user", execution_status="waiting_user")
            _write_question(state, "eeeeeeeeeeeeeeee", job_id=1, job_key="k1", status="pending")
            controls = TaskControls(
                SimpleNamespace(
                    voice=SimpleNamespace(key=lambda *parts: ":".join(parts)),
                    topic_records=lambda _ctx, _chat, status=None: [prev] if status == "waiting_user" else [prev],
                ),
                runtime=SimpleNamespace(jobs=JobRegistry(), log=lambda _: None, in_runner=False),
                messenger=SimpleNamespace(reply=lambda *a, **k: None),
                cards=SimpleNamespace(),
                questions=SimpleNamespace(take_set_aside=lambda _ctx, _job: []),
                artifacts=SimpleNamespace(),
                models=SimpleNamespace(),
                steering=SimpleNamespace(),
                record_job_state=lambda *a, **k: None,
            )

            # Ordinary queued follow-up must not flip k1 from waiting_user to continued while question is open.
            queued = BridgeReplyJob(job_id=2, user_text="下一轮", chat_id=CHAT, message_id="web-q2",
                                    timeout=60, topic_id=TOPIC)
            self.assertIsNone(controls.acknowledge_waiting_answer(ctx, queued))
            self.assertEqual(find_job_record(state, "k1")["status"], "waiting_user")

            # Submitting state also keeps k1 waiting_user against ordinary queued jobs.
            _write_question(state, "eeeeeeeeeeeeeeee", job_id=1, job_key="k1", status="submitting")
            self.assertIsNone(controls.acknowledge_waiting_answer(ctx, queued))
            self.assertEqual(find_job_record(state, "k1")["status"], "waiting_user")

            # The answer continuation itself transitions k1 to continued.
            answer = BridgeReplyJob(job_id=3, user_text="确认", chat_id=CHAT, message_id="answer-eeeeeeeeeeeeeeee",
                                    timeout=60, topic_id=TOPIC)
            controls.acknowledge_waiting_answer(ctx, answer)
            self.assertEqual(find_job_record(state, "k1")["status"], "continued")
            self.assertEqual(find_job_record(state, "k1")["resumed_by"], "answer-eeeeeeeeeeeeeeee")

    def test_dispatch_takes_set_aside_questions_when_paused_queued_job_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = codex_context(Path(tmp), "app-server")
            state = base.state_dir
            history_path = state / "topics" / TOPIC / "history.jsonl"
            ctx = dataclasses.replace(base, topic_id=TOPIC, history_path=history_path)
            write_topic(state, topic_id=TOPIC, chat_id=CHAT, harness_id="codex", binding_revision=1,
                        workspace_name="ws1")
            _write_question(state, "ffffffffffffffff", job_id=1, job_key="k1", status=SET_ASIDE)

            acknowledged = []
            processed = []
            app = SimpleNamespace(
                harness=SimpleNamespace(context=ctx, ensure_started=lambda _ctx: None),
                backend=None,
                controls=SimpleNamespace(
                    acknowledge_waiting_answer=lambda _ctx, j: (acknowledged.append(j.job_id), lambda: None)[1],
                ),
                runtime=SimpleNamespace(unregister_reply_job=lambda _j: None),
                process_reply_job=lambda j, _ctx: processed.append(j.job_id),
            )
            dispatcher = JobDispatch()
            dispatcher.apps = {"codex": app}
            dispatcher.runtime = SimpleNamespace(
                in_runner=False, detached=lambda: False, log=lambda _: None,
                unregister_reply_job=lambda _j: None,
            )
            job = BridgeReplyJob(job_id=2, user_text="排队任务", chat_id=CHAT, message_id="web-q2",
                                 timeout=60, topic_id=TOPIC, harness_id="codex", binding_revision=1,
                                 history_path=history_path)
            with mock.patch("covey.app.turns.job_dispatch.check_or_raise"), \
                    mock.patch("covey.app.turns.job_dispatch.detached.after_job"):
                dispatcher._process_reply_job(job, ctx)
            self.assertEqual(acknowledged, [2])
            self.assertEqual(processed, [2])

    def test_release_done_syncs_waiting_user_and_checkpoint_question_into_following_store(self):
        state = state_dir(self)
        jobs_store = directory_store(state / "jobs")
        q_store = directory_store(state / "questions")
        write_job(state, "web-r1", topic_id=TOPIC, chat_id=CHAT, job_id=10, message_id="web-r1", status="running")
        jobs_store.catch_up()
        q_store.catch_up()

        # Simulate live-channel following mode where queries read memory without scanning the disk.
        jobs_store.following = True
        q_store.following = True
        self.addCleanup(lambda: (setattr(jobs_store, "following", False), setattr(q_store, "following", False)))

        # External runner writes waiting_user job and deterministic checkpoint question directly to disk
        # (bypassing Bridge in-memory store).
        job_disk = state / "jobs" / "web-r1.json"
        current = json.loads(job_disk.read_text())
        current.update(status="waiting_user", execution_status="waiting_user",
                       checkpoint_question_deferred=True, revision=int(current.get("revision", 1)) + 1)
        job_disk.write_text(json.dumps(current, ensure_ascii=False))
        token = hashlib.sha256(b"web-r1-checkpoint-web-r1").hexdigest()[:16]
        q_disk = state / "questions" / f"{token}.json"
        q_disk.parent.mkdir(parents=True, exist_ok=True)
        q_disk.write_text(json.dumps({
            "schema_version": 1, "revision": 1, "token": token, "topic_id": TOPIC, "chat_id": CHAT,
            "job_id": 10, "job_key": "web-r1", "blocking": True, "status": "pending",
            "display_pending": False, "body_delivery_required": True, "body_delivery_confirmed": True,
            "question_message_id": "om_q_sync", "questions": [{"id": "q1", "question": "确认吗？"}],
        }, ensure_ascii=False))

        # Before sync, following memory store still sees the old running state.
        self.assertFalse(topic_waiting_for_question(state, CHAT, TOPIC))

        job = BridgeReplyJob(job_id=10, user_text="任务一", chat_id=CHAT, message_id="web-r1",
                             timeout=60, topic_id=TOPIC)
        detached._sync_turn_records(state, job, lambda _: None)
        # Immediately after sync (before scheduler slot is released), topic is blocked by the question.
        self.assertTrue(topic_waiting_for_question(state, CHAT, TOPIC))


class WebQueueQuestionConsistencyTest(WebCase):
    def setUp(self):
        super().setUp()
        self._pushed_turns = {}
        self._step = 0
        self.app.steering = SimpleNamespace(steer_stage=job_stage, deliver_steer=self.app.deliver)
        self.app.controls = SimpleNamespace(cancel_reply_job_from_card=lambda *a, **k: True)
        self.app.submission = SimpleNamespace(precheck=lambda *a, **k: "", event_context=self.app.event_context,
                                              enqueue_chat_job=self.app.enqueue)
        self.answered_calls = []
        self.app.questions = SimpleNamespace(
            submit_answer=lambda ctx, chat, token, fields, mid, **kw: self.answered_calls.append((token, fields)),
        )

    def _topic_and_turns(self):
        self._step += 10
        self.sync.push_once(T0 + self._step)
        topic = next(item["data"] for item in reversed(self.web.items("topic")) if item["key"] == TOPIC)
        last_seq = int(topic.get("last_seq") or 0)
        for item in self.web.items("turn"):
            if item["data"]["topic_key"] == TOPIC:
                self._pushed_turns[item["data"]["seq"]] = item["data"]
        for seq in list(self._pushed_turns):
            if seq > last_seq:
                del self._pushed_turns[seq]
        ordered = [self._pushed_turns[seq] for seq in sorted(self._pushed_turns)]
        return topic, ordered

    def test_say_delivery_queue_while_asking_queues_without_answering_question(self):
        self.topic(status="waiting_user")
        _write_question(self.state, "1212121212121212", job_id=1, job_key="k1", status="pending")

        # Explicit delivery="queue" queues behind the open question instead of submitting it as the answer.
        self.web.op("say", 1, "op-q-wait", TOPIC, text="答完题再分析 case009", delivery="queue")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.answered_calls, [])
        self.assertEqual(self.app.queued, [(TOPIC, "web-op-q-wait", "答完题再分析 case009")])
        self.assertEqual(self.web.acks[0]["state"], "done")
        self.assertIn("待执行队列", self.web.acks[0]["message"])

        # Default delivery="steer" still answers a single pending question directly.
        self.web.op("say", 2, "op-ans-word", TOPIC, text="确认落盘")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.answered_calls, [("1212121212121212", {"answer_0": "确认落盘"})])

    def test_stop_with_job_id_refuses_withdrawing_answer_continuation(self):
        self.topic(status="running")
        running = make_live_job(4, "om_run", started=True)
        answer_job = make_live_job(5, "answer-3434343434343434", started=False, steer_target=4)
        self.jobs[TOPIC] = [running, answer_job]
        self.assertTrue(is_answer_continuation(answer_job))

        self.web.op("stop", 1, "op-w-ans", TOPIC, job_id="5")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[0]["state"], "failed")
        self.assertIn("问题卡的回答", self.web.acks[0]["message"])

        self.web.op("queue_edit", 2, "op-e-ans", TOPIC, job_id="5", text="改写回答")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[1]["state"], "failed")
        self.assertIn("问题卡的回答", self.web.acks[1]["message"])

    def test_waiting_question_keeps_queued_jobs_visible_excludes_answer_and_orders_turns_by_execution(self):
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=7,
                    origin={"title": "问题卡与待执行队列"}, workspace_name="ws1")
        hpath = self.state / "topics" / TOPIC / "history.jsonl"

        # Stage 1: Job 1 ended waiting_user with a pending question; Job 2 (queued earlier) is paused behind it.
        append_history(hpath, "user", "更新 skills 草稿", {"message_id": "m1", "time": at(0)})
        append_history(hpath, "user", "分析 case009", {"message_id": "web-q2", "time": at(5)})
        append_history(hpath, "assistant", "草稿已备好，请确认是否落盘。", {"job_id": 1, "time": at(20)})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="waiting_user", execution_status="waiting_user", user_text="更新 skills 草稿",
                  model="opus", timings={"backend_started": T0}, updated_at=at(20))
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="queued", user_text="分析 case009", steer_target_job_id=1,
                  model="opus", timings={"received": T0 + 5, "queued": T0 + 5}, updated_at=at(5))
        _write_question(self.state, "5656565656565656", job_id=1, job_key="k1", status="pending", created_at=T0 + 20)

        topic, turns = self._topic_and_turns()
        self.assertEqual((topic["state"], topic["tone"]), ("等你", "waiting"))
        # Paused queued job stays in queued_jobs and stays out of turns.
        self.assertEqual([(q["job_id"], q["message_id"], q["text"]) for q in topic.get("queued_jobs", [])], [
            ("2", "web-q2", "分析 case009"),
        ])
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "更新 skills 草稿"),
            (2, "agent", "草稿已备好，请确认是否落盘。"),
        ])

        # Stage 2: Even if an answer continuation is queued alongside another task, it never appears in queued_jobs.
        append_history(hpath, "user", "用户补充回答：\n是否确认落盘生效？\n确认（推荐）", {"time": at(30)})
        write_job(self.state, "k1", topic_id=TOPIC, chat_id=CHAT, job_id=1, message_id="m1",
                  status="continued", execution_status="waiting_user", resumed_by="answer-5656565656565656",
                  user_text="更新 skills 草稿", model="opus", timings={"backend_started": T0}, updated_at=at(30))
        _write_question(self.state, "5656565656565656", job_id=1, job_key="k1", status="answered",
                        continuation_job_id=3, delivery_state="queued",
                        answers={"q1": {"answers": ["确认（推荐）"]}}, created_at=T0 + 20)
        write_job(self.state, "answer-5656565656565656", topic_id=TOPIC, chat_id=CHAT, job_id=3,
                  message_id="answer-5656565656565656", status="queued",
                  user_text="用户补充回答：\n是否确认落盘生效？\n确认（推荐）",
                  model="opus", timings={"queued": T0 + 30}, updated_at=at(30))

        topic, _ = self._topic_and_turns()
        self.assertEqual([q["job_id"] for q in topic.get("queued_jobs", [])], ["2"])
        self.assertFalse(any(q["message_id"].startswith("answer-") for q in topic.get("queued_jobs", [])))

        # Stage 3: Answer turn (#3) finishes while #2 is briefly still queued before starting: #2 stays after #3.
        append_history(hpath, "assistant", "已确认并提交推送 skills。", {"job_id": 3, "time": at(45)})
        write_job(self.state, "answer-5656565656565656", topic_id=TOPIC, chat_id=CHAT, job_id=3,
                  message_id="answer-5656565656565656", status="done",
                  user_text="用户补充回答：\n是否确认落盘生效？\n确认（推荐）",
                  model="opus", timings={"queued": T0 + 30, "backend_started": T0 + 31}, updated_at=at(45))
        _, handoff_turns = self._topic_and_turns()
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in handoff_turns[:5]], [
            (1, "owner", "更新 skills 草稿"),
            (2, "agent", "草稿已备好，请确认是否落盘。"),
            (3, "owner", "用户补充回答：\n是否确认落盘生效？\n确认（推荐）"),
            (4, "agent", "已确认并提交推送 skills。"),
            (5, "owner", "分析 case009"),
        ])

        # Stage 4: Queued follow-up (#2) runs and finishes after #3.
        append_history(hpath, "assistant", "case009 分析完成。", {"job_id": 2, "time": at(60)})
        write_job(self.state, "k2", topic_id=TOPIC, chat_id=CHAT, job_id=2, message_id="web-q2",
                  status="done", user_text="分析 case009", steer_target_job_id=1,
                  model="opus", timings={"received": T0 + 5, "queued": T0 + 5, "backend_started": T0 + 46}, updated_at=at(60))

        topic, turns = self._topic_and_turns()
        self.assertNotIn("queued_jobs", topic)
        # Execution order preserved: #1 -> #3 (answer) -> #2 (queued follow-up), despite job_id 2 < 3.
        self.assertEqual([(t["seq"], t["role"], t["body"]) for t in turns], [
            (1, "owner", "更新 skills 草稿"),
            (2, "agent", "草稿已备好，请确认是否落盘。"),
            (3, "owner", "用户补充回答：\n是否确认落盘生效？\n确认（推荐）"),
            (4, "agent", "已确认并提交推送 skills。"),
            (5, "owner", "分析 case009"),
            (6, "agent", "case009 分析完成。"),
        ])


if __name__ == "__main__":
    unittest.main()
