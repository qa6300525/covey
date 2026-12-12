"""Bounded concurrency across topics; FIFO within each topic.

How many tasks run at once is ``worker_limit``: COVEY_MAX_WORKERS, DEFAULT_WORKERS when it is unset or not a whole number
above 0, at most WORKERS_CEILING. Of those slots RESERVED are kept for the butler's and the projects' leads' turns
(``keeps_slot``): ordinary topics filling the rest never leave the owner's private chat or a project waiting behind them.
2026-11-24 T744: the limit was 10, written in, and a new topic waited with "排队中 · 并发已满（最多 10 个任务）" while the
machine had room for many more; app/submission.py says the same limit as this scheduler (``room_for``)."""

from __future__ import annotations

import queue
import threading
import time
from pathlib import Path
from covey.core import env as cenv, storage_watch, turn_source, waiting
from covey.core.metrics import mark
from covey.core.store import directory_store, listen, unlisten

ANSWER_PREFIX = "answer-"  # An answer continuation's message_id prefix (app/questions/questions.py).
DEFERRED = object()  # Returned by a worker when a pre-start recheck finds the topic blocked again.
IDLE_POLL = 0.2  # Shutdown/wake check slice while waiting on ``incoming``.
HOLD_POLL = 0.1  # Shorter slice while a pending job waits on an in-memory ``start_held_until``.
WAIT_BACKOFF_MIN = 0.5  # Initial fallback recheck when pending jobs stay blocked with no wake event.
WAIT_BACKOFF_MAX = 4.0  # Ceiling for fallback recheck; record writes and worker exits wake immediately.

WORKERS_ENV = "COVEY_MAX_WORKERS"
DEFAULT_WORKERS = 32
WORKERS_CEILING = 512  # A value with a few zeros too many is not a run of thousands of processes.
RESERVED = 2  # Of the limit, the slots only the butler's and the leads' turns take.


def worker_limit() -> int:
    """How many tasks may run at once: COVEY_MAX_WORKERS when it is a whole number above 0 (at most WORKERS_CEILING),
    else DEFAULT_WORKERS. Read when the Bridge starts its scheduler and when a message is queued."""
    raw = str(cenv.get(WORKERS_ENV, "") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return DEFAULT_WORKERS
    return min(WORKERS_CEILING, value) if value > 0 else DEFAULT_WORKERS


def topic_limit(limit) -> int:
    """Of ``limit`` slots, how many an ordinary topic's tasks may take together: all but RESERVED, at least one."""
    return max(1, limit - RESERVED)


def keeps_slot(job) -> bool:
    """Whether ``job`` is a turn of the butler or of a project's lead (core/butler.py traits, its row's ``keeps_slot``), which
    may take the reserved slots; False for anything else, and for a job its row cannot be read of."""
    from covey.core.butler import traits_of
    try:
        return traits_of(job).keeps_slot
    except Exception:  # noqa: BLE001 - a job the rows cannot place is an ordinary one.
        return False


def room_for(job, running_topics, limit) -> bool:
    """Whether ``job`` may start while ``running_topics`` (the topics of the tasks running: a count, or how many of them are
    ordinary topics' with ``(all, ordinary)``) take slots of ``limit``: any slot for the butler's and the leads' turns, all
    but the reserved ones for an ordinary topic's."""
    total, ordinary = running_topics if isinstance(running_topics, tuple) else (running_topics, running_topics)
    if total >= limit:
        return False
    return ordinary < topic_limit(limit) or keeps_slot(job)  # Its row read only when the topics' share is full.


def topic_key(job):
    return (job.chat_id, job.topic_id)


def is_answer_continuation(job) -> bool:
    """Whether ``job`` (a job object or job record dict) continues a turn after an answered question card."""
    message_id = job.get("message_id") if isinstance(job, dict) else getattr(job, "message_id", "")
    if str(message_id or "").startswith(ANSWER_PREFIX):
        return True
    source = turn_source.of(job)
    return source is not None and turn_source.kind(source) in (turn_source.ANSWER, turn_source.ANSWER_FOR)


def memory_eligible(pending, index, active_topics, now: float, has_state_dir: bool) -> tuple[bool, bool]:
    """``(may start as far as the queue in memory says, its topic's questions must be read first)`` for
    ``pending[index]``, while the topics in ``active_topics`` run.

    formal/CoveyFormal/Scheduler.lean ``memoryEligible`` is this function; it proves that an ordinary job that may start
    has no earlier job of its topic waiting and no answer of its topic waiting after it."""
    job = pending[index]
    key = topic_key(job)
    if key in active_topics:
        return False, False
    if getattr(job, "detached_run_dir", None):
        # Adopted runners are already executing in their own process; open questions (including ones
        # the runner just created before restart), start holds, or queued follow-ups must not block watching them.
        return not any(topic_key(j) == key and getattr(j, "detached_run_dir", None) for j in pending[:index]), False
    if any(topic_key(j) == key and getattr(j, "detached_run_dir", None) for j in pending):
        return False, False
    if (getattr(job, "start_held_until", 0) or 0) > now:
        return False, False  # Held for the owner's words (app/butler/butler.py); its topic's later jobs wait behind it.
    if is_answer_continuation(job):
        # Answer continuations take priority over ordinary queued follow-ups paused on a question card.
        return not any(topic_key(j) == key and is_answer_continuation(j) for j in pending[:index]), False
    if any(topic_key(j) == key for j in pending[:index]):
        return False, False
    if any(topic_key(j) == key and is_answer_continuation(j) for j in pending[index + 1:]):
        return False, False
    return True, has_state_dir


def dispatch_pass(pending, active, max_workers, now: float, has_state_dir: bool, checked, blocked, keeps):
    """The jobs of ``pending`` one dispatch pass starts, in order, and whether a job was left ready because its topic's
    questions were not read this pass (``unchecked_ready``: the scheduler scans again at once).

    ``active``: the running jobs as ``(topic key, keeps_slot)``; ``checked``: the topics whose questions were read
    before the pass, ``blocked`` those of them found waiting; ``keeps(job)``: ``keeps_slot`` of a job, read only when
    the ordinary topics' share of the slots is full. Neither argument is changed.

    formal/CoveyFormal/Scheduler.lean ``dispatch`` is this loop; it proves a pass never starts a second job of a running
    topic, never goes over ``max_workers`` and never lets an ordinary topic take a reserved slot."""
    pending = list(pending)
    topics = [key for key, _ in active]
    reserved = sum(1 for _, kept in active if kept)
    started, unchecked_ready = [], False
    index = 0
    while index < len(pending) and len(topics) < max_workers:
        job = pending[index]
        ok, needs_check = memory_eligible(pending, index, topics, now, has_state_dir)
        if not ok or not (len(topics) - reserved < topic_limit(max_workers) or keeps(job)):
            index += 1
            continue
        key = topic_key(job)
        if needs_check and key not in checked:
            unchecked_ready = True
            index += 1
            continue
        if needs_check and key in blocked:
            index += 1
            continue
        pending.pop(index)
        topics.append(key)
        reserved += 1 if keeps(job) else 0
        started.append(job)
    return started, unchecked_ready


def question_blocks_queue(questions, waiting_jobs=(), jobs_by_key=None) -> bool:
    """Whether an ordinary topic's open blocking questions or ``waiting_user`` turns hold back queued follow-ups.

    Delegates to ``core/waiting.py`` ``waiting_on()`` so queue blocking shares one read model with all other readers.
    """
    return waiting.waiting_on(waiting_jobs, questions, jobs_by_key=jobs_by_key).blocks_queue


def topic_waiting_for_question(state_dir, chat_id, topic_id) -> bool:
    """Whether ``topic_id`` in ``chat_id`` waits on an open blocking question (or an answer in flight).

    Top-level roles (the butler and project leads) accept independent turns while a question waits, so their queues
    are not held back here.
    """
    if not state_dir or not topic_id or not chat_id:
        return False
    from covey.core import projects
    from covey.core.butler import traits
    state = Path(state_dir)
    top = traits(topic_id, chat_id).top_level or projects.is_lead_topic(state, topic_id, chat_id)
    if top:
        return False
    all_questions = [row for _, row in directory_store(state / "questions").query(
        topic_id=topic_id, chat_id=chat_id, readonly=True)]
    cache = {}

    def lookup():
        if "jobs" not in cache:
            cache["jobs"] = {
                r.get("key"): r
                for _, r in directory_store(state / "jobs").query(topic_id=topic_id, chat_id=chat_id, readonly=True)
                if r.get("key")
            }
        return cache["jobs"]

    if waiting.waiting_on((), all_questions, jobs_by_key=lookup, top_level=False).blocks_queue:
        return True
    waiting_jobs = [r for _, r in directory_store(state / "jobs").query(
        topic_id=topic_id, chat_id=chat_id, status="waiting_user", readonly=True)]
    return waiting.waiting_on(waiting_jobs, all_questions, jobs_by_key=lookup, top_level=False).blocks_queue


class WorkspaceScheduler:
    def __init__(self, shutdown, incoming, process, log, max_workers=None, state_dir=None):
        self.shutdown, self.incoming = shutdown, incoming
        self.process, self.log = process, log
        self.max_workers = max(1, worker_limit() if max_workers is None else int(max_workers))
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.active = {}
        self.reserved = set()  # The message ids of the active jobs that are the butler's or a lead's (``keeps_slot``).
        self.roles = {}  # message id -> keeps_slot of a pending or active job, read once while it waits or runs.
        self.lock = threading.Lock()
        self.pending = []
        self._wake = threading.Event()

    def keeps(self, job):
        """``keeps_slot`` of ``job``, read once while it waits or runs."""
        if job.message_id not in self.roles:
            self.roles[job.message_id] = keeps_slot(job)
        return self.roles[job.message_id]

    def room(self, job):
        """Whether a slot is free for ``job`` now (``room_for``, its role read once); the caller holds ``lock``."""
        total, ordinary = len(self.active), len(self.active) - len(self.reserved)
        if total >= self.max_workers:
            return False
        return ordinary < topic_limit(self.max_workers) or self.keeps(job)

    def _drain_incoming(self):
        """Move every already-queued item from ``incoming`` into ``pending`` without blocking, dropping cancelled ones."""
        if self.incoming is None:
            return
        while True:
            try:
                queued = self.incoming.get_nowait()
            except queue.Empty:
                break
            if getattr(queued, "cancelled_before_start", False):
                self.roles.pop(queued.message_id, None)
                self.incoming.task_done()
            else:
                self.pending.append(queued)

    def _requeue_deferred(self, job):
        """Put a deferred job back into ``pending`` ahead of later jobs of its topic to preserve FIFO order."""
        key = topic_key(job)
        pos = next((i for i, other in enumerate(self.pending) if topic_key(other) == key), 0)
        self.pending.insert(pos, job)

    def _drop_cancelled(self):
        """Remove cancelled jobs from ``pending`` and acknowledge them; caller holds ``lock``."""
        cancelled = [job for job in self.pending if getattr(job, "cancelled_before_start", False)]
        for job in cancelled:
            self.pending.remove(job)
            self.roles.pop(job.message_id, None)
            if self.incoming is not None:
                self.incoming.task_done()

    def _memory_eligible(self, index, now: float) -> tuple[bool, bool]:
        """``memory_eligible`` for ``pending[index]``; caller holds ``lock``."""
        return memory_eligible(self.pending, index, self.active.values(), now, self.state_dir is not None)

    def eligible(self, index):
        self._drain_incoming()
        ok, check_question = self._memory_eligible(index, time.time())
        if not ok:
            return False
        if check_question:
            job = self.pending[index]
            if topic_waiting_for_question(self.state_dir, job.chat_id, job.topic_id):
                return False
        return True

    def execute(self, job):
        deferred = False
        try:
            mark(job, 'dispatched')
            deferred = self.process(job) is DEFERRED
        except Exception as exc:  # noqa: BLE001 - keep other workspaces running.
            storage_watch.note_failure(exc, "workspace job")
            self.log(f"workspace job failed: {exc}")
        finally:
            requeued = False
            with self.lock:
                self.active.pop(job.message_id, None)
                self.reserved.discard(job.message_id)
                if (deferred and not getattr(job, "cancelled_before_start", False)
                        and (self.shutdown is None or not self.shutdown.is_set())):
                    self._requeue_deferred(job)
                    requeued = True
                else:
                    self.roles.pop(job.message_id, None)
            self._wake.set()
            if not requeued and self.incoming is not None:
                self.incoming.task_done()

    def run(self):
        threads = []
        force_scan = False
        backoff = WAIT_BACKOFF_MIN
        next_check = 0.0
        held_ids: set = set()

        def on_record(folder, _name):
            if folder in ("jobs", "questions"):
                self._wake.set()

        listen(on_record)
        try:
            while not self.shutdown.is_set():
                arrived = False
                if not force_scan:
                    now_mono = time.monotonic()
                    now_wall = time.time()
                    with self.lock:
                        has_pending = bool(self.pending)
                        earliest_hold = min(
                            (float(getattr(j, "start_held_until", 0) or 0) for j in self.pending
                             if (getattr(j, "start_held_until", 0) or 0) > now_wall),
                            default=None,
                        )
                    if not has_pending:
                        wait = IDLE_POLL
                    elif self._wake.is_set():
                        wait = 0.0
                    elif earliest_hold is not None:
                        wait = max(0.0, min(HOLD_POLL, earliest_hold - now_wall, next_check - now_mono))
                    else:
                        wait = max(0.0, min(IDLE_POLL, next_check - now_mono))
                    try:
                        job = self.incoming.get_nowait() if wait <= 0 else self.incoming.get(timeout=wait)
                        with self.lock:
                            self.pending.append(job)
                            self._drain_incoming()
                        arrived = True
                    except queue.Empty:
                        pass
                with self.lock:
                    self._drain_incoming()
                    self._drop_cancelled()
                    if not self.pending:
                        held_ids.clear()
                        force_scan = False
                        backoff = WAIT_BACKOFF_MIN
                        self._wake.clear()
                        continue
                    now_wall = time.time()
                    current_held = {j.message_id for j in self.pending if (getattr(j, "start_held_until", 0) or 0) > now_wall}
                    hold_released = bool(held_ids - current_held)
                    woken = self._wake.is_set()
                    if woken:
                        self._wake.clear()
                    due = force_scan or arrived or woken or hold_released or time.monotonic() >= next_check
                    if not due:
                        continue
                    check_topics = set()
                    if self.state_dir is not None and len(self.active) < self.max_workers:
                        for index, job in enumerate(self.pending):
                            ok, needs_check = self._memory_eligible(index, now_wall)
                            if ok and needs_check and self.room(job):
                                check_topics.add(topic_key(job))
                blocked = {key for key in check_topics
                           if topic_waiting_for_question(self.state_dir, key[0], key[1])}
                with self.lock:
                    self._drain_incoming()
                    self._drop_cancelled()
                    now_wall = time.time()
                    active = [(key, message_id in self.reserved) for message_id, key in self.active.items()]
                    started, unchecked_ready = dispatch_pass(self.pending, active, self.max_workers, now_wall,
                                                             self.state_dir is not None, check_topics, blocked, self.keeps)
                    for job in started:
                        del self.pending[next(i for i, queued in enumerate(self.pending) if queued is job)]
                        self.active[job.message_id] = topic_key(job)
                        if self.keeps(job):
                            self.reserved.add(job.message_id)
                        thread = threading.Thread(target=self.execute, args=(job,), daemon=True)
                        threads = [t for t in threads if t.is_alive()]
                        threads.append(thread)
                        thread.start()
                    dispatched = bool(started)
                    held_ids = {j.message_id for j in self.pending if (getattr(j, "start_held_until", 0) or 0) > now_wall}
                if dispatched or unchecked_ready:
                    force_scan = True
                    backoff = WAIT_BACKOFF_MIN
                else:
                    force_scan = False
                    if arrived or woken or hold_released:
                        backoff = WAIT_BACKOFF_MIN
                    else:
                        backoff = min(WAIT_BACKOFF_MAX, backoff * 2)
                    next_check = time.monotonic() + backoff
        finally:
            unlisten(on_record)
        for job in self.pending:
            job.cancel_event.set()
        for thread in threads:
            thread.join(timeout=12)
