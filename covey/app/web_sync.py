"""网页工作台同步 (docs/web.md, COVEY_WEB=1 and COVEY_WEB_CONFIG): pushes the state of the owner's projects, topics, turns and
questions to the web page (网页应用) and fetches what the page sent, which app/web_ops.py does. Off by default: without the switch
there is no thread and no request.

- ``WebSync`` (app/unified.py PARTS ``web_sync``, a feature object: ``threads()``, none without the switch): four supervised threads.
  ``web-push`` (the quick looks, ``push_hot``) builds the hot items (``Collector.collect_hot``, app/web_collect.py), keeps those whose ``rev``
  (core/web_sync.py) differs from what was sent, and posts them to /sync/upsert in batches, then a batch of what the pass read; ``web-pass``
  (``pass_once``) reads the full pass a slice a step into that backlog; ``web-inbox`` asks /sync/inbox, writes each operation's seq and op_id
  into the ledger before it is done, does it (``Ops.run``), acknowledges it at /sync/ack at once and then runs what it left for after the ack
  (app/card_lanes.py ``after_ack``, in ``OpLanes``); ``web-touch`` (``touch_once``) builds what an operation touched and pushes it at once,
  not at the quick look's turn. A failed request backs off (2, 4 ... 30 seconds)
  and touches no other thread.
- What is read, and how often: every ``push_seconds``, and at once when this process wrote a job or a question (core/store.py listen: an
  answer on a card), only the running tasks, the pending questions and the tasks waiting for 开始 on a launch card (three index queries, the
  records they name; core/board_read.py starts), plus the topics that stopped running a moment ago or that the page just acted on, and the
  projects that changed; FULL_SECONDS after the last pass ended a full pass of all topics of the last TOPIC_DAYS days, PASS_SLICE of them a
  step in its own thread (2026-11-23 T673: in the one push thread a pass's read stuck on the network disk held the hot topics up a minute at
  a time), the deletions once it ends. The pass builds only a topic whose inputs changed since its last build or whose items the page does
  not have, and each at the latest REBUILD_SECONDS after its last build (app/web_collect.py Collector.inputs, unchanged; 2026-11-23 T678:
  every pass built the 598 live topics again, 44-83 s and up to 277 thousand file calls warm). Each topic's read has a seq: a read older
  than what the page has of a topic is never sent after it.
  A topic's state and "做完没看" are the board's reading (core/board_read.py, app/pins.py
  board_results), not a scan of every job record each second. The butler's conversation (core/butler.py butler_topic_id; the other tracks
  of the family and the leads are not) is one more topic item, ``kind`` "butler", number 0, title 管家, no project, never unseen: its
  turns are its history's (the owner's top-level words, the butler's answers), looked at while its task runs, after an operation of the page
  touched it and in the full look. A running turn's body is its progress notes as the trace file has them, each time it changes.
- A project's lead (COVEY_PROJECTS=1) is looked at the same way and is a topic of ``kind`` "lead" (title 负责人, number 0, its project's id as
  ``project_key``): the owner's words and its answers, a wake-up turn left out (its reply only when the lead meant it for the owner), and
  a line of the page's own (role event) for a member's end and for what a silent wake-up started; ``started_topics`` says which turn started
  which member. A turn's process, plan and figures (app/web_turns.py) and a question's times ride on the items; the memory and library rows
  say who wrote them (data contract v3).
- The key is read from the config's key_file and appears in no log line and no record.

Rule 1 (AGENTS.md): no lock is held across a request; records are read, not locked."""
from __future__ import annotations

import collections
from concurrent.futures import ThreadPoolExecutor
import functools
import itertools
import random
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from covey.app import card_lanes, web_images, web_switch
from covey.app.web_collect import Collector, Shared
from covey.app.web_live import WebLive
from covey.app.web_ops import Ops
from covey.app.web_push_client import (
    INBOX_COOLDOWN_MAX_WAIT,
    SHARED_COOLDOWN_MAX,
    TIMEOUT,
    Client,
    Stuck,
    WebError,
    Worker,
)
from covey.cards import butler_panel as butler_panel_cards
from covey.core import avatars, fast_json, queued_inputs, store, topic_pins, web_archive as core_web_archive, web_sync
from covey.core.butler import butler_topic_id, enabled as butler_on, is_butler_root, is_butler_root_or_track
from covey.core.model_names import model_name
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.topics import topic_file

FULL_SECONDS = web_sync.FULL_SECONDS  # A full pass starts this long after the last one ended (its own thread reads it a slice a step).
STEP_BYTES = web_sync.BATCH_BYTES  # What a quick look sends of the pass's items (the backlog) after its own: one batch.
SENT_FILE = "sent.json"  # <state>/web/: what the page took (key -> rev), so a restart sends only what changed since.
SENT_SAVE_SECONDS = 30.0  # It is written at most this often, and when a pass ends.
SENT_KEEP_SECONDS = 86400.0  # Once a day ``sent`` starts empty again, so everything goes once (a page whose database was emptied fills again).
MAX_BACKOFF = 30
STUCK_SECONDS = 60  # A step with no progress in this long is left behind (an NFS read can hold its thread for good); the next runs in a new thread.
# The quick look's own limit: what runs, asks or just ended waits no longer than this for a read stuck on the network disk
# (2026-11-23 T673: an open of a running topic's topic.json held its thread over 2 minutes while other processes read the file in 5 ms).
HOT_STUCK_SECONDS = 15
# A step waiting on the page's answer (``posting``: /sync/upsert) is not stuck before its request could time out: left behind at
# 15 s of a 20 s request, its POST still went out and the new thread sent the same batch again (T86 体检第 6 条, 31 times).
POSTING = "posting"
POST_STUCK_SECONDS = TIMEOUT + int(SHARED_COOLDOWN_MAX) + 5
HOT_WAIT = 5.0  # Seconds a quick look waits for a store's lock (core/store.py bounded) before it gives its step up: another thread's scan may be stuck.
HOT_GAP = 0.25  # The least time between two quick looks, however often this process writes a record.
HOT_PUSH_SECONDS = 0.5  # Faster quick-look cadence while any topic/subagent is actively running.
IDLE_PUSH_SECONDS = 5.0  # Relaxed quick-look cadence when completely idle (store.listen still wakes immediately).
PASS_PAUSE = 1.0  # Seconds between two steps of a pass (each a slice of PASS_SLICE topics), and between two checks whether one is due.
BUSY_EVERY = 60  # A quick look given up for a busy store is logged the first time, then every this many.
MAX_LEFT = 3  # Left-behind steps still stuck: with this many no new thread is started until one of them ends, or LEFT_WAIT has passed.
LEFT_WAIT = 300  # Seconds waited at MAX_LEFT; then the next step runs in a new thread anyway (an open stuck for good must not stop the push).
IMAGES_WAIT = 300  # Seconds images are held back after a non-transient refusal (e.g. 404 on an older page without /sync/image).
IMAGES_TRANSIENT_BASE_WAIT = 5.0  # Initial jittered backoff (s) for push_images on transient 5xx/429/network errors (lays groundwork for FEAT-031).
IMAGES_TRANSIENT_MAX_WAIT = 60.0  # Cap (s) for transient push_images backoff instead of holding back 5 minutes.
INBOX_WAIT_MS = 8000  # Long-poll window on /sync/inbox when idle so page actions wake in ~0 ms without busy polling.
INBOX_QUEUE_WAIT_MS = 400  # Shorter wait used only in single-thread inbox_once(concurrent=False) when draining inline.
DRAIN_IDLE_SECONDS = 2.0  # Fallback wake interval for the decoupled web-drain thread.
PACE_SECONDS = 60.0  # A quick look's and a touch's step times are logged once this often (Pace).
PACED = ("push",)  # The loops whose step times are logged by loop(); a touch logs its own (from its wake, not its wait).
PATCHES = ("seen", "dismiss", "topic_pin", "topic_archive", "switch")
BUTLER_MODEL_SETTINGS_KINDS = frozenset({
    butler_panel_cards.HARNESS,
    butler_panel_cards.PROVIDER,
    butler_panel_cards.MODEL,
    butler_panel_cards.EFFORT,
    butler_panel_cards.REDACTION,
})
PUSH_RETRY_MIN_WAIT = 0.2  # Minimum jittered wait (s) before one fast retry of an idempotent POST /sync/upsert.
PUSH_RETRY_MAX_WAIT = 0.6  # Maximum jittered wait (s) before one fast retry of an idempotent POST /sync/upsert.
PUSH_429_MIN_WAIT = 0.8  # Minimum jittered wait (s) before one inline retry of POST /sync/upsert on HTTP 429.
PUSH_429_MAX_WAIT = 2.0  # Maximum jittered wait (s) before one inline retry of POST /sync/upsert on HTTP 429 without Retry-After.
PUSH_429_INLINE_MAX_WAIT = 4.0  # Longer Retry-After defers to the outer loop backoff so Worker never falsely triggers Stuck.
PUSH_TRANSIENT_STATUSES = frozenset({500, 502, 503, 504})
PUSH_TRANSIENT_ERRORS = frozenset({
    "TimeoutError",
    "ConnectionResetError",
    "ConnectionAbortedError",
    "BrokenPipeError",
    "ConnectionRefusedError",
    "SSLEOFError",
    "SSLZeroReturnError",
    "SSLError",
    "OSError",
    "URLError",
    "gaierror",
})
PUSH_TRANSIENT_LOG_LABELS = frozenset({"push", "pass", "touch"})
USER_VISIBLE_FAILURES = 3  # Consecutive push-loop failures before emitting an explicit failed log line.
TRANSIENT_LOG_SECONDS = 300.0  # Aggregation window (s) for transient push retry/failure summary logs.
# Operations on a topic's tasks that wait for the topic's answer before them to queue its new turn: that turn is
# queued after the answer's ack, beside the topic's lane, and a stop or a switch is about it too.
AFTER_ANSWER = ("stop", "switch", "stop_and_retry", "stop_and_switch")
ANSWER_WAIT = 120  # Seconds they wait at most (a continuation waited 76 s on the network disk, 2026-12-11), then go on.


PACE_PHASES = 8  # The phases a line names, those that took longest in all first.


class Pace:
    """How long the steps of a loop took, one line a minute: ``web sync push steps=N p50=…ms p90=…ms max=…ms`` (2026-11-25 T765:
    the quick look meant to run every second ran about every 3 s, and nothing said so). With what each step was at
    (Collector.phases), a second line says where the time went, in all and at most in one step: ``web sync push phases
    projects=…/…ms board=…/…ms``."""

    def __init__(self, log, every=PACE_SECONDS, clock=time.monotonic) -> None:
        self.log, self.every, self.clock = log, every, clock
        self.seconds, self.since, self.phases = {}, {}, {}

    def note(self, label, seconds, phases=None) -> None:
        now = self.clock()
        self.seconds.setdefault(label, []).append(seconds)
        for name, took in (phases or {}).items():
            whole, most = self.phases.setdefault(label, {}).get(name, (0.0, 0.0))
            self.phases[label][name] = (whole + took, max(most, took))
        since = self.since.setdefault(label, now)
        if now - since >= self.every:
            got = sorted(self.seconds.pop(label))
            self.since[label] = now
            at = lambda share: got[min(len(got) - 1, int(len(got) * share))] * 1000  # noqa: E731
            self.log(f"web sync {label} steps={len(got)} p50={at(0.5):.0f}ms p90={at(0.9):.0f}ms max={got[-1] * 1000:.0f}ms")
            parts = sorted(self.phases.pop(label, {}).items(), key=lambda part: -part[1][0])[:PACE_PHASES]
            if parts:
                self.log(f"web sync {label} phases " + " ".join(f"{name}={whole * 1000:.0f}/{most * 1000:.0f}ms"
                                                                 for name, (whole, most) in parts))


def is_transient_push_error(exc: Exception) -> bool:
    """Whether ``exc`` is a transient network/gateway WebError safe for one fast retry on idempotent POST /sync/upsert."""
    if not isinstance(exc, WebError):
        return False
    if exc.status in PUSH_TRANSIENT_STATUSES:
        return True
    if exc.status != 0:
        return False
    return str(exc).strip() in PUSH_TRANSIENT_ERRORS


class TransientLog:
    """Aggregate transient idempotent-push retries and suppressed short loop failures into one periodic summary line."""

    def __init__(self, log, every=TRANSIENT_LOG_SECONDS, clock=time.monotonic) -> None:
        self.log, self.every, self.clock = log, every, clock
        self.lock = threading.Lock()
        self.since = None
        self.retried_ok = 0
        self.retried_failed = 0
        self.suppressed = 0
        self.retry_reasons = collections.Counter()
        self.suppressed_reasons = collections.Counter()

    @staticmethod
    def reason_of(exc: Exception) -> str:
        detail = str(exc).strip()[:40] if isinstance(exc, WebError) else ""
        return detail or type(exc).__name__

    def _record(self, field: str, reasons: collections.Counter, exc: Exception) -> None:
        line = None
        now = self.clock()
        reason = self.reason_of(exc)
        with self.lock:
            if self.since is None:
                self.since = now
            setattr(self, field, getattr(self, field) + 1)
            reasons[reason] += 1
            if now - self.since >= self.every:
                line = self._drain_locked(now)
        if line:
            self.log(line)

    def note_retry_ok(self, exc: Exception) -> None:
        self._record("retried_ok", self.retry_reasons, exc)

    def note_retry_failed(self, exc: Exception) -> None:
        self._record("retried_failed", self.retry_reasons, exc)

    def note_suppressed(self, exc: Exception) -> None:
        self._record("suppressed", self.suppressed_reasons, exc)

    def flush(self, *, force: bool = False) -> bool:
        line = None
        with self.lock:
            if self.since is None:
                return False
            now = self.clock()
            if force or now - self.since >= self.every:
                line = self._drain_locked(now)
        if line:
            self.log(line)
            return True
        return False

    def _drain_locked(self, now: float) -> str | None:
        total = self.retried_ok + self.retried_failed + self.suppressed
        if not total:
            self.since = None
            return None
        elapsed = max(1, int(round(now - (self.since if self.since is not None else now))))
        counts = self.retry_reasons if (self.retried_ok or self.retried_failed) else self.suppressed_reasons
        top = ", ".join(f"{name}={count}" for name, count in counts.most_common(6))
        line = (
            f"web sync push transient summary ({elapsed}s): "
            f"retried_ok={self.retried_ok} retried_failed={self.retried_failed} "
            f"suppressed={self.suppressed} ({top})"
        )
        self.since = None
        self.retried_ok = 0
        self.retried_failed = 0
        self.suppressed = 0
        self.retry_reasons.clear()
        self.suppressed_reasons.clear()
        return line


class OpLanes:
    """The page's post-ack follow-ups in order within a lane (a topic, a project, the chat) and side by side across lanes: a thread
    for each lane that has work, gone once it has none (one stuck on Feishu or the network disk holds its lane, not the others).
    ``put`` gives the Event set once that work has run."""

    def __init__(self, log) -> None:
        self.log = log
        self.lock = threading.Lock()
        self.lanes = {}  # lane -> deque of (work, done); present while its thread runs
        self.count = itertools.count(1)

    def put(self, lane, work) -> threading.Event:
        done = threading.Event()
        with self.lock:
            start = lane not in self.lanes
            if start:
                self.lanes[lane] = collections.deque()
            self.lanes[lane].append((work, done))
        if start:
            threading.Thread(target=self.drain, args=(lane,), name=f"web-op-{next(self.count)}", daemon=True).start()
        return done

    def drain(self, lane) -> None:
        while True:
            with self.lock:
                items = self.lanes[lane]
                if not items:
                    del self.lanes[lane]
                    return
                work, done = items[0]
            try:
                work()
            except Exception as exc:  # noqa: BLE001 - one operation must not end its lane
                self.log(f"web op lane error: {type(exc).__name__}")
            finally:
                done.set()
                with self.lock:
                    items.popleft()


class _LanePool:
    """Bounded thread pool with strict FIFO ordering per lane and full parallelism across distinct lanes."""

    def __init__(self, max_workers: int, thread_name_prefix: str, log) -> None:
        self.log = log
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)
        self._lock = threading.Lock()
        self._queues: dict[str, collections.deque] = {}
        self._active: set[str] = set()

    def submit(self, lane: str, work) -> None:
        with self._lock:
            q = self._queues.get(lane)
            if q is None:
                q = collections.deque()
                self._queues[lane] = q
            q.append(work)
            if lane in self._active:
                return
            self._active.add(lane)
        self._executor.submit(self._drain, lane)

    def _drain(self, lane: str) -> None:
        while True:
            with self._lock:
                q = self._queues.get(lane)
                if not q:
                    self._queues.pop(lane, None)
                    self._active.discard(lane)
                    return
                work = q.popleft()
            try:
                work()
            except Exception as exc:  # noqa: BLE001 - isolate one op from its lane
                self.log(f"web inbox lane error: {type(exc).__name__}")

    def shutdown(self, wait: bool = True) -> None:
        self._executor.shutdown(wait=wait)


STOPPING_WAIT_SECONDS = 3.0  # Max wait on Bridge close() for an in-flight or forwarded stop to settle.
STOPPING_POLL_GAP = 0.05


def stops_by_number(row) -> bool:
    """Whether the operation ``row`` stops or withdraws one task it names: asked twice it stops nothing more, so it may be done again."""
    payload = row.get("payload")
    return row.get("kind") == "stop" and isinstance(payload, dict) and bool(payload.get("target_job_id") or payload.get("job_id"))


class WebSync:
    """The feature object (``threads()``). ``runtime``: app/runtime.py Runtime; ``env``: app/butler_env.py ButlerEnv; ``hear``: app/unified.py
    web_message, how the owner's words to the butler get in (None: none can); ``login``: app/web_login.py WebLogin, which the ``login`` operation hands its card to (None: it is ``failed``)."""

    _stop_drained: bool = False  # Class default for tests/stubs using object.__new__(WebSync).

    def _stopping_ops_set(self) -> set[str]:
        """Lazy per-instance set of in-flight stop op_ids (safe for object.__new__(WebSync) stubs)."""
        ops = self.__dict__.get("_stopping_ops")
        if ops is None:
            ops = set()
            self._stopping_ops = ops
        return ops
    name = "web-sync"

    def __init__(self, runtime, env, hear=None, login=None, web_terminal=None) -> None:
        self.runtime, self.env = runtime, env
        self.client = Client(shutdown=runtime.shutdown)
        self.shared = Shared()  # The caches and what the page has, shared by the two collectors and kept by a new one (start_over).
        self.images = None  # web_images.WebImages, made once the state directory is known (images_ready)
        self.collector = Collector(env, None, runtime.log, shared=self.shared)  # The quick looks' (push_hot).
        self.passer = Collector(env, None, runtime.log, shared=self.shared)  # The pass's (pass_once).
        self.toucher = Collector(env, None, runtime.log, shared=self.shared)  # What the page just acted on (touch_once).
        self.touch_due, self.touch_lock, self.touch_event = set(), threading.Lock(), threading.Event()
        self.post_lock = threading.Lock()  # Kept for compatibility; HTTP posts are no longer serialized under this lock.
        self._last_sync_seq = int(time.time() * 1_000_000)  # Cross-restart monotonic microsecond sequence (< 2^53).
        self._sent_seq: dict[tuple[str, str], int] = {}  # (type, key) -> highest sync_seq recorded in self.sent.
        self.images_ready()
        self.ops = Ops(env, hear, fetch=self.client.request, login=login, on_touch=self._touch_topic, web_terminal=web_terminal)
        self.sent = {}  # (type, key) -> the rev pushed last.
        self.topic_items = collections.OrderedDict()  # Bounded LRU: topic id -> the topic item last posted (its ``sent`` rev).
        self._topic_items_max = 256
        # (type, key) -> (item, whose, seq): what a pass read and the page has not got, the newest read of each; sent a batch a quick look.
        self.backlog, self.backlog_lock = {}, threading.Lock()
        # whose (a topic id, "project:<id>", "collab:<id>") -> the seq of its newest read handed to the page: an older read of it is
        # never sent after it (a pass that read a topic before the owner's answer must not put 等你 back on the page).
        self.fresh = {}
        self.deletions = []  # [(seq, [{type, key}])] of the passes that ended, for the next quick look to send.
        self.pass_ended = False  # A pass ended since the last quick look: that one posts, an empty batch too, so 最后同步 moves on.
        self.wake = threading.Event()  # Set when this process wrote a job or a question (core/store.py listen) or the page acted: look now.
        self.drain_event = threading.Event()  # Wakes web-drain immediately on task end or queue mutation.
        self.busy = 0  # Quick looks given up in a row because a store was busy.
        self.sent_loaded, self.sent_saved, self.sent_changed = False, 0.0, False  # <state>/web/sent.json (load_sent, save_sent).
        self.sent_since = None  # When ``sent`` last started empty (wall clock).
        self.last_full = 0.0
        self.settings_due, self.settings_stamps = True, None  # The 设置 item: built on a full look, after the page changed one, or when its files did.
        self._stopping_ops: set[str] = set()  # In-flight stop ops (guarded by _in_flight_lock), waited on close().
        self._stop_drained = False
        self._settings_gen = 0  # Monotonic counter bumped on each settings mutation so concurrent pushes never clear a newer dirty flag.
        self.pricing_stamp = None
        self.settings_lock = threading.Lock()  # push_settings runs in both threads.
        self.tidy_stamps, self.tidy_lock, self.tidy_failed = None, threading.Lock(), 0  # The 整理专项 item (push_tidy).
        self.asks_failed, self.asks_tried, self.asks_full = 0, None, False  # The 要你处理 item (push_asks): failures in a row, the rev tried last, a pass began.
        self.ledger = None
        self.op_lanes = OpLanes(runtime.log)
        # topic id -> (kind, seq, monotonic time it was done, seconds its follow-ups took): the touch after them logs ``next=``.
        self.next_marks = {}
        # lane -> Event set once the answer handed to its ``beside:`` lane has queued its new turn (AFTER_ANSWER), under _in_flight_lock.
        self.answer_follow_ups = {}
        self.inbox_waited = False
        self.pace = Pace(runtime.log)
        self.transient_log = TransientLog(runtime.log)  # Aggregated summary for transient push retries & suppressed short failures.
        # The last completely consumed page. On restart scan from zero: the server only returns unacked rows,
        # including any earlier rows left behind if a fast operation from their page was prioritized before a crash.
        self._inbox_after = 0
        self._in_flight_ops: set[str] = set()
        self._in_flight_lock = threading.Lock()
        self._lane_tail: dict[str, threading.Event] = {}  # lane -> Event of the latest submitted lane/media op (same-lane FIFO across pools).
        self._slow_inbox_pool: ThreadPoolExecutor | None = None  # Write slow-op pool (settings, tidy, tidy_decide, quota_config).
        self._probe_inbox_pool: ThreadPoolExecutor | None = None  # Read-only probe pool (quota_refresh, semantic_search, stuck_look) with hard timeout.
        self._io_inbox_pool: ThreadPoolExecutor | None = None  # Fast read-only local IO pool (file_preview, file_open).
        self._media_inbox_pool: ThreadPoolExecutor | None = None  # Attachment-bearing say pool so downloads never stall text ops.
        self._lane_inbox_pool: _LanePool | None = None  # Per-topic sharded pool (strict FIFO per lane, parallel across topics).
        self.down = {}  # thread name -> failures in a row.
        self.down_logged = {}  # thread name -> whether the active failure streak logged an explicit failed line.
        self.push_retries_skipped = 0  # Inline _post_upsert retries skipped during shared congestion bursts.
        self.images_wait, self.images_down = 0.0, 0  # push_images: no sending before this time; failures in a row.
        self.live = WebLive(
            runtime, env, self.client, self.shared, self._next_sync_seq,
            on_fallback=self.wake.set,
        )

    @property
    def stuck(self) -> dict:
        return self.shared.stuck

    def threads(self):
        if not web_sync.enabled():
            return ()
        return (("web-push", lambda ctx: self.run_push()),
                ("web-pass", lambda ctx: self.loop("pass", self.pass_once, lambda: PASS_PAUSE, self.start_over_pass,
                                                   lambda: self.passer.moved, where=lambda: self.passer.doing)),
                ("web-inbox", lambda ctx: self.loop("inbox", lambda: self.inbox_once(async_slow=True, concurrent=True, wait_ms=INBOX_WAIT_MS),
                                                    self.inbox_pause, again=True)),
                ("web-touch", lambda ctx: self.loop("touch", self.touch_once, lambda: 0, self.start_over_touch,
                                                    lambda: self.toucher.moved, stuck=HOT_STUCK_SECONDS, where=lambda: self.toucher.doing)),
                ("web-drain", lambda ctx: self.run_drain()),
                ("web-live", lambda ctx: self.live.run()))

    def drain_once(self) -> list[str]:
        """Drain queued_inputs for idle topics outside the inbox long-poll loop."""
        if not self.env.state_dir:
            return []
        chat = self.runtime.access.owner_chat()
        if not chat:
            return []
        if not queued_inputs.topics_with_queue(self.env.state_dir):
            return []
        drained = self.ops.drain_queued_inputs(Path(self.env.state_dir), chat)
        for tk in drained:
            self.collector.touch(tk)
        if drained:
            self.wake.set()
            self.touch_soon(drained)
        return drained

    def run_drain(self) -> None:
        """Event-driven drain thread for queued_inputs so /sync/inbox stays in full 8s long-poll."""
        while not self.runtime.shutdown.is_set():
            self.drain_event.wait(DRAIN_IDLE_SECONDS)
            self.drain_event.clear()
            if self.runtime.shutdown.is_set():
                break
            try:
                self.drain_once()
            except Exception as exc:  # noqa: BLE001 - never break drain loop
                self.runtime.log(f"queued inputs drain failed: {type(exc).__name__}")

    def _client_congested(self) -> bool:
        """Whether ``self.client`` is currently inside a shared cooldown window or failure burst."""
        checker = getattr(self.client, "is_congested", None)
        if callable(checker):
            try:
                val = checker()
                if isinstance(val, bool):
                    return val
            except Exception:  # noqa: BLE001
                return False
        return False

    def _client_in_burst(self) -> bool:
        """Whether ``self.client`` has accumulated a multi-failure 429/transport/5xx burst."""
        checker = getattr(self.client, "in_burst", None)
        if callable(checker):
            try:
                val = checker()
                if isinstance(val, bool):
                    return val
            except Exception:  # noqa: BLE001
                return False
        return False

    def _client_cooldown_remaining(self) -> float:
        """Remaining seconds in ``self.client``'s shared cooldown window (capped at SHARED_COOLDOWN_MAX)."""
        getter = getattr(self.client, "cooldown_remaining", None)
        if callable(getter):
            try:
                val = getter()
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0.0:
                    return min(float(val), float(SHARED_COOLDOWN_MAX))
            except Exception:  # noqa: BLE001
                return 0.0
        return 0.0

    def _inbox_cooldown_wait(self) -> float:
        """Bounded wait (s) for GET /sync/inbox when Client reports shared 429/timeout congestion."""
        getter = getattr(self.client, "inbox_cooldown_remaining", None)
        if callable(getter):
            try:
                val = getter()
                if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0.0:
                    return min(float(val), float(INBOX_COOLDOWN_MAX_WAIT))
            except Exception:  # noqa: BLE001
                return 0.0
        return 0.0

    def inbox_pause(self) -> float:
        """Seconds between two asks of the inbox: none after one the page held (it waits for the next operation itself), else poll_seconds.
        During shared 429/timeout congestion, pace long-polls within INBOX_COOLDOWN_MAX_WAIT."""
        base = 0.0 if self.inbox_waited else float(self.client.known("poll_seconds", web_sync.POLL_SECONDS))
        return max(base, self._inbox_cooldown_wait())

    def run_push(self) -> None:
        """The quick looks' thread: every push_seconds, and at once (HOT_GAP apart at most) when this process wrote a job or a question."""
        store.listen(self.heard)
        try:
            def cadence() -> float:
                base = self.client.known("push_seconds", web_sync.PUSH_SECONDS)
                if self.collector.hot:
                    return min(base, HOT_PUSH_SECONDS)
                if self.backlog or self.pass_ended or self.touch_due or self.shared.dirty:
                    return base
                return max(base, IDLE_PUSH_SECONDS)
            self.loop("push", self.push_hot, cadence, self.start_over_hot,
                      lambda: self.collector.moved, stuck=HOT_STUCK_SECONDS, wake=self.wake, where=lambda: self.collector.doing)
        finally:
            store.unlisten(self.heard)
            self.transient_log.flush(force=True)

    def heard(self, folder, name) -> None:
        """core/store.py listen: this process wrote record ``name`` in ``folder`` (a card's answer, a job's start or end, or a topic switch)."""
        if folder in ("jobs", "questions", "topics"):
            self.wake.set()
        if folder == "jobs":
            self.live.wake()

    def _butler_key(self, topic: str) -> str:
        """Fold any butler parallel-track topic id back to the butler root topic id; leave project leads,
        stewards and ordinary topics untouched."""
        if not topic:
            return topic
        chat = self.runtime.access.owner_chat()
        return butler_topic_id(chat) if chat and is_butler_root_or_track(topic, chat) else topic

    def _touch_topic(self, topic: str) -> None:
        """Mark ``topic`` dirty and wake both the touch thread and the quick push thread immediately."""
        if topic:
            folded = self._butler_key(str(topic))
            self.collector.touch(folded)
            self.wake.set()
            self.touch_soon([folded])

    def loop(self, label, step, seconds, reset=None, moved=None, again=False, stuck=None, wake=None, where=None) -> None:
        """``step`` every ``seconds()``, in a Worker; a failure is logged (the first, then every tenth) and waited out 2, 4 ... MAX_BACKOFF
        seconds. A step with no progress in ``stuck`` seconds (STUCK_SECONDS without; ``moved()``: the monotonic time of its last; without
        it, the step's start) is logged and left behind: ``reset()`` drops what it was building and the next step runs in a new Worker
        (none while MAX_LEFT left-behind ones are still stuck). With ``again``, a step that returned something (the inbox's new operations)
        is followed by the next at once: the page's next click is waiting. With ``wake`` (an Event), setting it ends the wait between two
        steps that went well early, HOT_GAP after the last at the least. ``where()``: what a step left behind was at, for its log line."""
        base = STUCK_SECONDS if stuck is None else stuck

        def allowance() -> float:
            """``base``, or POST_STUCK_SECONDS while the step waits on the page's answer."""
            return max(base, POST_STUCK_SECONDS) if where is not None and where() == POSTING else base
        worker, left = Worker(f"web-{label}-step"), []
        while not self.runtime.shutdown.is_set():
            backing = False
            try:
                began = time.monotonic()
                got = worker.call(step, allowance, moved)
                if label in PACED:
                    self.pace.note(label, time.monotonic() - began, self.collector.phases())  # The push's: PACED.
                if self.down.pop(label, 0):
                    if self.down_logged.pop(label, False):
                        self.runtime.log(f"web sync {label} recovered")
                else:
                    self.down_logged.pop(label, None)
                if label in PUSH_TRANSIENT_LOG_LABELS:
                    self.transient_log.flush()
                wait = 0 if again and got else seconds()
                if label == "inbox" and wait == 0:
                    wait = self._inbox_cooldown_wait()
            except Stuck:
                left = [each for each in (*left, worker) if each.thread.is_alive()]
                at = f", at: {where() or 'its end'}" if where is not None else ""
                limit = allowance()
                self.runtime.log(f"web sync {label} stuck: a step has not moved in {limit:g} s{at}; left behind ({len(left)} so far)")
                began = time.monotonic()
                while len(left) >= MAX_LEFT and time.monotonic() - began < LEFT_WAIT and not self.runtime.shutdown.wait(
                        min(limit, LEFT_WAIT)):
                    left = [each for each in left if each.thread.is_alive()]
                if len(left) >= MAX_LEFT:
                    self.runtime.log(f"web sync {label}: {len(left)} left-behind steps still stuck after {LEFT_WAIT} s; going on in a new thread")
                if reset is not None:
                    reset()
                worker, wait = Worker(f"web-{label}-step"), 0
            except Exception as exc:  # noqa: BLE001 - a failing page must not stop anything else
                failed = self.down[label] = self.down.get(label, 0) + 1
                if label in PUSH_TRANSIENT_LOG_LABELS and is_transient_push_error(exc) and failed < USER_VISIBLE_FAILURES:
                    self.transient_log.note_suppressed(exc)
                elif not self.down_logged.get(label) or failed % 10 == 0:
                    self.down_logged[label] = True
                    self.runtime.log(f"web sync {label} failed ({failed}): {type(exc).__name__}: {self.why(exc)}")
                wait, backing = min(MAX_BACKOFF, 2 ** min(failed, 5)), True
                if isinstance(exc, WebError) and exc.status == 429:
                    if exc.retry_after is not None:
                        wait = min(float(MAX_BACKOFF), max(float(wait), float(exc.retry_after)))
                    else:
                        wait = min(float(MAX_BACKOFF), max(float(wait), random.uniform(1.0, 2.5)))
                shared_rem = self._inbox_cooldown_wait() if label == "inbox" else self._client_cooldown_remaining()
                if shared_rem > 0.0:
                    wait = min(float(MAX_BACKOFF), max(float(wait), shared_rem))
            if wake is None or backing:
                if self.runtime.shutdown.wait(wait):
                    break
                continue
            ended = time.monotonic()
            wake.wait(wait)
            wake.clear()
            rest = HOT_GAP - (time.monotonic() - ended)
            if self.runtime.shutdown.wait(rest) if rest > 0 else self.runtime.shutdown.is_set():
                break
        worker.steps.put(None)

    @staticmethod
    def why(exc) -> str:
        return str(exc)[:80] if isinstance(exc, (WebError, ValueError)) else ""

    def _push_retry_delay(self) -> float:
        """Short jittered wait before one fast retry of an idempotent POST /sync/upsert."""
        return random.uniform(PUSH_RETRY_MIN_WAIT, PUSH_RETRY_MAX_WAIT)

    def _push_429_retry_delay(self, exc: WebError) -> float | None:
        """Jittered wait before one inline retry on HTTP 429; None when Retry-After exceeds inline budget."""
        if exc.retry_after is not None:
            if exc.retry_after > PUSH_429_INLINE_MAX_WAIT:
                return None
            return min(PUSH_429_INLINE_MAX_WAIT, max(PUSH_429_MIN_WAIT, float(exc.retry_after)) + random.uniform(0.0, 0.25))
        return random.uniform(PUSH_429_MIN_WAIT, PUSH_429_MAX_WAIT)

    def _post_upsert(self, body: dict, *, on_retry=None) -> dict:
        """POST /sync/upsert with at most one jittered fast retry on transient network/5xx or short 429 errors.
        Skips inline 2x retry amplification during shared congestion bursts so callers defer to outer loop backoff.
        Strictly for idempotent push upserts; /sync/inbox and non-idempotent write ops never use this (Rule 1)."""
        congested_before = self._client_congested()
        try:
            return self.client.request("POST", "/sync/upsert", body)
        except WebError as exc:
            if congested_before:
                self.push_retries_skipped += 1
                raise
            if is_transient_push_error(exc):
                delay = self._push_retry_delay()
            elif exc.status == 429:
                delay = self._push_429_retry_delay(exc)
                if delay is None:
                    self.push_retries_skipped += 1
                    raise
            else:
                raise
            if self._client_in_burst() or self._client_cooldown_remaining() > PUSH_429_INLINE_MAX_WAIT:
                self.push_retries_skipped += 1
                raise
            if self.runtime.shutdown.wait(delay):
                raise
            if on_retry is not None:
                on_retry()
            try:
                answer = self.client.request("POST", "/sync/upsert", body)
            except WebError as retry_exc:
                self.transient_log.note_retry_failed(retry_exc)
                raise retry_exc
            self.transient_log.note_retry_ok(exc)
            return answer

    # -- push -----------------------------------------------------------------------------------------------------------

    def leave_out(self, old, label) -> None:
        """The topic ``old`` (a collector left behind) was reading when it got stuck is left out of every look while its thread lives,
        so the next look does not get stuck on it again (an NFS open of its topic.json that never returned, say)."""
        if old.at and old.thread is not None and old.thread.is_alive():
            with self.shared.lock:
                self.shared.stuck[old.at] = old.thread
            self.runtime.log(f"web sync {label} leaves topic {old.at[:12]} out while its read is stuck")

    def _keep_topic_item(self, key: str, item: dict) -> None:
        self.topic_items[key] = item
        self.topic_items.move_to_end(key)
        while len(self.topic_items) > self._topic_items_max:
            self.topic_items.popitem(last=False)

    def start_over_hot(self) -> None:
        """After a quick look was left behind: a new collector for the quick looks. The caches stay (``Shared``): nothing is read again
        that has not changed, and no pass starts for it. The left-behind look writes only to the old collector and sends nothing (one
        that comes back an hour late must not put a topic back to 在做 on the page)."""
        old = self.collector
        self.leave_out(old, "push")
        fresh = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
        fresh.hot, fresh.left, fresh.projects_due = set(old.hot), set(old.left), old.projects_due
        fresh.projects_left = set(old.projects_left)  # The projects still to be built again since a pass started.
        # Carry the last index marks (when present) and board_due so a replacement collector does not immediately
        # re-run the same slow whole-board scan while the left-behind thread is still stuck on it.
        if hasattr(old, "marks"):
            fresh.marks = old.marks
        fresh.board_due = old.board_due
        if fresh.board_due and old.board is not None:
            fresh.board_due = False
        self.collector = fresh

    def start_over_pass(self) -> None:
        """After a step of the pass was left behind: a new collector for the pass, which starts a new one at once (the topics of the
        slice it was building were taken off the old pass: a pass that ended without them would delete them from the page). The caches
        stay; the quick looks go on all the while in their own thread."""
        old = self.passer
        old.retired = True
        self.leave_out(old, "pass")
        fresh = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
        fresh.backfill = old.backfill or old.backfilling
        self.passer, self.last_full = fresh, 0.0

    def start_over(self) -> None:
        """Both collectors made again (start_over_hot, start_over_pass): ``push_once``'s, which does a step of each in one thread."""
        self.start_over_hot()
        self.start_over_pass()

    def push_once(self, now=None) -> int:
        """A step of the pass and a quick look, one after the other in this thread (the threads run them each in its own): how many
        items went out. Raises WebError when the page did not take a batch (the batches before it count)."""
        self.pass_once(now)
        count = self.push_hot(now)
        self.save_due(now)
        return count

    def _next_sync_seq_locked(self) -> int:
        candidate = int(time.time() * 1_000_000)
        self._last_sync_seq = max(self._last_sync_seq + 1, candidate)
        return self._last_sync_seq

    def _next_sync_seq(self) -> int:
        with self.backlog_lock:
            return self._next_sync_seq_locked()

    def _stamp_sync_seq(self, items: list[dict], *, locked: bool = False) -> list[dict]:
        """Attach a cross-restart monotonic ``sync_seq`` to each item copy without mutating caller dicts."""
        if locked:
            return [{**each, "sync_seq": self._next_sync_seq_locked()} for each in items]
        with self.backlog_lock:
            return [{**each, "sync_seq": self._next_sync_seq_locked()} for each in items]

    def _record_sent_locked(self, sent: dict, batch: list[dict], *, clear_backlog: bool = False) -> None:
        """Under ``backlog_lock``: record pushed revs only when their ``sync_seq`` is at least the newest recorded."""
        for each in batch:
            name = (each["type"], each["key"])
            item_seq = int(each.get("sync_seq") or 0)
            if item_seq and item_seq < self._sent_seq.get(name, 0):
                continue
            if item_seq:
                self._sent_seq[name] = item_seq
            sent[name] = each["rev"]
            if each["type"] == "topic":
                self._keep_topic_item(each["key"], each)
            if clear_backlog:
                queued = self.backlog.get(name)
                if queued is not None and queued[0].get("rev") == each["rev"]:
                    del self.backlog[name]

    def push_hot(self, now=None) -> int:
        """One quick look (Collector.collect_hot) and one push: its items that changed, then a batch of what the pass read (the backlog,
        each an item not older than what the page has of its topic), then the deletions of a pass that ended (an empty batch when there
        is nothing else, so the page's 最后同步 moves on in a quiet minute), then 要你处理. How many items went out. A store whose lock
        another thread holds HOT_WAIT seconds (a scan stuck on the network disk) gives the step up: nothing is sent, the next look tries
        again. Raises WebError when the page did not take a batch (the batches before it count)."""
        chat = self.runtime.access.owner_chat()
        if not chat or not self.env.state_dir:
            return 0
        if not self.sent_loaded:
            self.load_sent(now)
        self.images_ready()
        collector, sent = self.collector, self.sent
        now = time.time() if now is None else now
        try:
            with store.bounded(HOT_WAIT):
                items = collector.collect_hot(chat, now)
        except store.Busy as exc:
            self.busy += 1
            if self.busy == 1 or self.busy % BUSY_EVERY == 0:
                self.runtime.log(f"web sync push waits: the {exc} index is held by a read that has not ended ({self.busy} looks given up)")
            return 0
        if self.busy:
            self.runtime.log(f"web sync push goes on: the index is free again after {self.busy} looks given up")
            self.busy = 0
        if collector is not self.collector:
            return 0  # Left behind while it looked: what it read is old.
        # The images a running task just showed (its show_images, a QR code that lasts a minute) waited for the pass's next
        # step: the touch's thread sends them now and builds their topics again with them (touch_once), not this one. Not while
        # the page refuses images (push_images holds them back until ``images_wait``).
        waiting = self.images.waiting(collector.hot) if self.images is not None and now >= self.images_wait else set()
        if waiting:
            self.touch_soon(waiting)
        collector.mark(POSTING)
        # Keep avatar allocation outside the read-only Collector and finish its lock before any HTTP call.
        # Feishu and the web share this ledger, including collision handling and assignments already made.
        for each in items:
            if each["type"] == "project" and "avatar" not in each["data"]:
                name = avatars.lead_name(self.env.state_dir, chat, each["key"])
                if name:
                    each["data"]["avatar"] = name
                    each["rev"] = web_sync.rev(each["data"])
        return self.post_hot(collector, sent)

    def post_hot(self, collector, sent) -> int:
        """push_hot's posting without holding any lock across HTTP (Rule 1): fresh items (with ``asks`` merged when eligible),
        a batch of the backlog, deletions, and standalone ``asks`` fallback when no topic batch went out."""
        full, self.asks_full = self.asks_full, False
        asks_item = None
        with self.backlog_lock:
            urgent = self.fresh_items(collector.groups)
            later, size = [], 0
            for name, (each, whose, seq) in list(self.backlog.items()):
                if seq < self.fresh.get(whose, 0) or sent.get(name) == each["rev"]:
                    del self.backlog[name]  # A newer read of its topic went out, or the page has it already.
                    continue
                weight = len(fast_json.dumps_bytes(each))
                if later and size + weight > STEP_BYTES:
                    break
                later.append(each)
                size += weight
                self.fresh[whose] = max(self.fresh.get(whose, 0), seq)
            if collector.asks is not None and self.asks_failed == 0 and (urgent or later):
                cand = web_sync.item("settings", web_sync.ASKS_KEY, collector.asks)
                asks_name = (cand["type"], cand["key"])
                if sent.get(asks_name) != cand["rev"] and (self.asks_tried != cand["rev"] or full):
                    asks_item = cand
                    self.asks_tried = cand["rev"]
            staged = self._stamp_sync_seq(urgent + ([asks_item] if asks_item is not None else []) + later, locked=True)
            stamped_asks = staged[len(urgent)] if asks_item is not None else None
            deletions, self.deletions = self.deletions, []
            ended, self.pass_ended = self.pass_ended, False
        count, posted = 0, False
        try:
            for batch in web_sync.batches(staged):
                if collector is not self.collector:
                    return count  # Left behind (start_over) while it looked: what it read is old, the page would go back to it.
                has_asks = stamped_asks is not None and any(each is stamped_asks for each in batch)
                try:
                    self._post_upsert({"items": batch, "deleted": []},
                                      on_retry=lambda: setattr(collector, "moved", time.monotonic()))
                except WebError as exc:
                    if has_asks and exc.status == 400:
                        self.asks_failed += 1
                        if self.asks_failed == 1 or self.asks_failed % 10 == 0:
                            self.runtime.log(f"web asks not pushed ({self.asks_failed}): {type(exc).__name__}: {self.why(exc)}")
                        batch = [each for each in batch if each is not stamped_asks]
                        has_asks = False
                        if not batch:
                            continue
                        self._post_upsert({"items": batch, "deleted": []},
                                          on_retry=lambda: setattr(collector, "moved", time.monotonic()))
                    else:
                        raise
                collector.moved = time.monotonic()  # The first push of a big chat is many batches: each one taken is progress.
                if has_asks:
                    self.asks_failed = 0
                with self.backlog_lock:
                    self._record_sent_locked(sent, batch, clear_backlog=True)
                count += sum(1 for each in batch if each is not stamped_asks)
                self.sent_changed = True
            if collector is not self.collector:
                return count
            # A topic a pass did not see but a quick look built since (an old topic written to again) stays.
            deleted = [each for seq, rows in deletions for each in rows
                       if self.fresh.get(each["key"] if each["type"] == "topic" else f"{each['type']}:{each['key']}", 0) < seq]
            if deleted or (ended and not count):
                self._post_upsert({"items": [], "deleted": deleted},
                                  on_retry=lambda: setattr(collector, "moved", time.monotonic()))
            posted = True
        finally:
            if not posted:  # Failed or left behind: the page took none of them, the next quick look sends the deletions.
                with self.backlog_lock:
                    self.deletions[:0] = deletions
                    self.pass_ended = self.pass_ended or ended
        if deleted or (ended and not count):
            gone = {each["key"] for each in deleted if each["type"] == "topic"}
            with self.backlog_lock:
                for each in deleted:
                    name = (each["type"], each["key"])
                    sent.pop(name, None)
                    self._sent_seq.pop(name, None)
                for key in gone:
                    self.topic_items.pop(key, None)
                for name, (each, whose, _) in list(self.backlog.items()):  # Nothing of a topic deleted goes after it.
                    if whose in gone or each["key"] in gone or str((each.get("data") or {}).get("topic_key") or "") in gone:
                        del self.backlog[name]
            self.sent_changed = True
        if collector is self.collector:
            if asks_item is None:
                self.push_asks(collector, full)
            collector.mark("")
        return count

    def fresh_items(self, groups) -> list:
        """Under ``backlog_lock``: of ``groups`` [(whose, seq, items)], the items the page should get. A read older than the newest
        the page has of its topic is left out whole (the quick look's read from before an answer must not follow the touch's read
        after it); the others are marked the newest, taken off the backlog, and kept when the page does not have their rev."""
        out = []
        for whose, seq, mine in groups:
            if seq < self.fresh.get(whose, 0):
                continue
            self.fresh[whose] = seq
            for each in mine:
                name = (each["type"], each["key"])
                self.backlog.pop(name, None)
                if self.sent.get(name) != each["rev"]:
                    out.append(each)
        return out

    def task_ended(self, topic) -> None:
        """``topic``'s task ended in its task runner (app/detached.py release_done): its record is the runner's write, which ``heard``
        does not hear, so the page got it only at the next quick look (p50 1.3 s, p90 2.3 s): a stop took that much longer to show
        (T1130). Built and pushed by the touch thread at once, while COVEY_WEB=1."""
        if topic and web_sync.enabled():
            folded = self._butler_key(str(topic))
            if self.live is not None:
                self.live.task_ended(topic)
                if folded != topic:
                    self.live.task_ended(folded)
            self.touch_soon([folded])
            self.drain_event.set()

    def touch_soon(self, topics) -> None:
        """The page acted on ``topics``: the touch thread builds and pushes them at once (touch_once)."""
        with self.touch_lock:
            self.touch_due |= {self._butler_key(str(topic)) for topic in topics if topic}
        self.touch_event.set()

    def touch_once(self, now=None) -> int:
        """Waits up to a second for topics the page acted on (touch_soon), builds just those (Collector.collect_touched: the board's
        reading the last quick look left) and posts them; how many items went out. Each topic's read has its seq as every read has."""
        if not self.touch_event.wait(1.0):
            return 0
        self.touch_event.clear()
        woke = time.monotonic()
        with self.touch_lock:
            topics, self.touch_due = self.touch_due, set()
        chat = self.runtime.access.owner_chat()
        if not topics or not chat or not self.env.state_dir:
            return 0
        if not self.sent_loaded:
            return 0  # The quick look loads what the page has first; it builds these too (Collector.touch).
        self.images_ready()
        toucher = self.toucher
        toucher.touching = set(topics)
        try:
            with store.bounded(HOT_WAIT):
                toucher.collect_touched(chat, sorted(topics), time.time() if now is None else now)
        except store.Busy:
            self.touch_soon(topics)  # The quick look builds them all the same; this one tries again.
            return 0
        if toucher is not self.toucher:
            return 0  # Left behind while it looked: what it read is old.
        toucher.mark(POSTING)
        count = 0
        try:
            with self.backlog_lock:
                items = self._stamp_sync_seq(self.fresh_items(toucher.groups), locked=True)
            for batch in web_sync.batches(items):
                if toucher is not self.toucher:
                    return count
                self._post_upsert({"items": batch, "deleted": []},
                                  on_retry=lambda: setattr(toucher, "moved", time.monotonic()))
                toucher.moved = time.monotonic()
                with self.backlog_lock:
                    self._record_sent_locked(self.sent, batch)
                count += len(batch)
                self.sent_changed = True
        except Exception:
            self.touch_soon(topics)
            raise
        toucher.touching = set()
        self.pace.note("touch", time.monotonic() - woke)
        self.touched_log(topics)
        toucher.mark("images")
        self.push_images(toucher, time.time() if now is None else now, only=set(topics))
        toucher.mark("")
        return count

    def touched_log(self, topics) -> None:
        """A content-free line for each operation whose follow-ups ran (an answer's new turn queued): how long they
        took and when what they made went up (``web op <kind> seq=N follow_up=…ms next=…ms``)."""
        clock = time.monotonic()
        with self.touch_lock:
            after = {self.next_marks.pop(topic) for topic in topics if topic in self.next_marks}
        for kind, seq, ran, took in sorted(after, key=lambda mark: mark[1]):
            self.runtime.log(f"web op {kind} seq={seq} follow_up={took * 1000:.0f}ms next={(clock - ran) * 1000:.0f}ms")

    def start_over_touch(self) -> None:
        """After a touch was left behind (a read stuck on the network disk): a new collector for it, the topics it had taken back in
        the queue but the one it is stuck on (the quick look builds that one when its read comes back)."""
        old = self.toucher
        self.leave_out(old, "touch")
        self.toucher = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
        again = set(getattr(old, "touching", ()) or ()) - self.shared.alive_stuck()
        if again:
            self.touch_soon(again)

    def pass_once(self, now=None) -> int:
        """One step of the full pass (Collector.collect_pass), in its own thread: when one is due (FULL_SECONDS after the last ended) it
        starts, with the 设置 and 整理专项 items built again; each step reads PASS_SLICE topics into the backlog, which the
        quick looks send a batch at a time after their own items; one that ended leaves its deletions to the next quick look. Then some
        images (push_images) and, now and then, what the page has (save_sent). How many items it put in the backlog."""
        chat = self.runtime.access.owner_chat()
        if not chat or not self.env.state_dir:
            return 0
        if not self.sent_loaded:
            self.load_sent(now)
        self.images_ready()
        passer, sent = self.passer, self.sent
        now = time.time() if now is None else now
        full = not passer.pass_left and now - self.last_full >= FULL_SECONDS  # A full pass is due and none is under way.
        if full and (self.sent_since is None or now - self.sent_since >= SENT_KEEP_SECONDS):
            if self.sent_since is not None:
                with self.backlog_lock:
                    sent.clear()  # A day on: everything once more, a step's worth at a time behind the hot topics.
                    self.topic_items.clear()
                self.sent_changed = True
            self.sent_since = now
        # ``sent``: a topic whose inputs did not change is left unbuilt when the page has what its last build made (Collector.unchanged);
        # emptied (a new day above, a new process) it has nothing, and every topic is built again. One scan of each index a second
        # (core/store.py one_scan), not one per topic: the step queries the jobs and the questions of each of its PASS_SLICE topics.
        with store.one_scan():
            with self.backlog_lock:
                sent_snap = dict(sent)
            items, deleted = passer.collect_pass(chat, now, full, skip=self.collector.hot | self.collector.dirty, sent=sent_snap)
        if passer is not self.passer:
            return 0  # Left behind while it looked: what it read is old, and must not wait in the backlog either.
        put = 0
        with self.backlog_lock:
            for whose, seq, mine in passer.groups:
                if seq < self.fresh.get(whose, 0):
                    continue  # A quick look sent a newer read of it already.
                for each in mine:
                    name = (each["type"], each["key"])
                    if sent.get(name) != each["rev"]:
                        self.backlog[name] = (each, whose, seq)
                        put += 1
                    else:
                        self.backlog.pop(name, None)
            if passer.pass_done:
                self.deletions.append((self.shared.next_seq(), deleted))
                self.pass_ended = True
                self.last_full = max(self.last_full, now)
        if put or passer.pass_done:
            self.wake.set()
        if full:
            self.collector.projects_due, self.asks_full = True, True  # Every project built again, 要你处理 sent again if it was refused.
            self.last_full = now
        # The 设置 and 整理专项 items: built when their files changed (a few stats) or a pass starts. Here, in the thread whose stuck
        # step holds up nothing else, not in the inbox's each poll (2026-11-23 T673: the inbox stuck 60 s on those stats).
        passer.mark("settings")
        self.push_settings(chat, now, full=full)
        passer.mark("tidy")
        self.push_tidy(now, full=full)
        if passer.pass_done and core_web_archive.enabled():
            from covey.app import digest as digest_mod
            archiver = getattr(self.env, "web_archive", None)
            if archiver is not None and not digest_mod.has_times():
                archiver.start_daily(self.env.state_dir, chat, now=now)
        passer.mark("images")
        self.push_images(passer, now)
        passer.mark("saving")
        self.save_due(now)
        passer.mark("")
        return put

    def save_due(self, now=None) -> None:
        """``save_sent`` when what the page has changed, at most every SENT_SAVE_SECONDS, and when a pass ended."""
        if self.sent_changed and (self.passer.pass_done or time.monotonic() - self.sent_saved >= SENT_SAVE_SECONDS):
            self.save_sent(now)

    def images_ready(self) -> None:
        """The images' ledger, once the state directory is known: the unified Bridge builds this object before build_context fills
        the butler env's state directory in."""
        if self.images is not None or not self.env.state_dir:
            return
        self.images = web_images.WebImages(self.env.state_dir, self.runtime.log)
        self.collector.images = self.passer.images = self.toucher.images = self.images
        self.passer.backfill = not self.images.backfilled

    def _images_backoff(self, exc: WebError, streak: int) -> float:
        """Short jittered exponential backoff for transient 5xx/429/network image errors; full IMAGES_WAIT (300s) for non-transient refusals (e.g. 404)."""
        if exc.status == 429 or is_transient_push_error(exc):
            base = min(IMAGES_TRANSIENT_MAX_WAIT, IMAGES_TRANSIENT_BASE_WAIT * (2 ** min(max(streak - 1, 0), 4)))
            jittered = min(IMAGES_TRANSIENT_MAX_WAIT, max(IMAGES_TRANSIENT_BASE_WAIT, random.uniform(base * 0.8, base * 1.2)))
            if exc.status == 429 and exc.retry_after is not None:
                return min(float(IMAGES_WAIT), max(jittered, float(exc.retry_after)))
            return jittered
        return float(IMAGES_WAIT)

    def push_images(self, collector, now, only=None) -> None:
        """Some of the images the turns asked for (web_images.WebImages.upload), from the pass's thread; their topics are built again
        on the next quick look, now with them. ``only`` (from the touch's thread): just the images of the topics the page acted on,
        and the touch builds and pushes them again. Non-transient refusals (e.g. an older page without /sync/image) hold back IMAGES_WAIT
        seconds, while transient 5xx/429/network errors use short exponential backoff so image sync recovers quickly."""
        if self.images is None or now < self.images_wait or only == set():
            return
        try:
            topics = self.images.upload(self.client, now, lambda: setattr(collector, "moved", time.monotonic()), only=only)
        except WebError as exc:
            self.images_down += 1
            if self.images_down == 1 or self.images_down % 10 == 0:
                self.runtime.log(f"web sync images failed ({self.images_down}): {self.why(exc)}")
            self.images_wait = now + self._images_backoff(exc, self.images_down)
            return
        self.images_down = 0
        if only is not None:
            if topics:
                self.touch_soon(topics)
            return
        for topic in topics:
            self.collector.touch(topic)
        if topics:
            self.wake.set()

    def sent_path(self) -> Path:
        return Path(self.env.state_dir) / web_sync.FOLDER / SENT_FILE

    def load_sent(self, now=None) -> None:
        """What the page took before this process (save_sent), when it was saved for the same page less than SENT_KEEP_SECONDS ago:
        a restart sends only what changed since, not every item again. Anything else (none, another page, too old, unreadable):
        nothing, so everything goes once, as before."""
        now = time.time() if now is None else now
        try:
            base = self.client.settings().base_url
        except ValueError:
            self.sent_loaded = True
            return
        data = read_object(self.sent_path())
        saved_seq = data.get("sync_seq")
        if isinstance(saved_seq, int) and not isinstance(saved_seq, bool) and saved_seq > 0:
            with self.backlog_lock:
                self._last_sync_seq = max(self._last_sync_seq, saved_seq)
        since = data.get("since")
        rows = data.get("sent")
        if data.get("base_url") != base or not isinstance(since, (int, float)) or not 0 <= now - since < SENT_KEEP_SECONDS or not isinstance(rows, list):
            self.sent_loaded = True
            return
        with self.backlog_lock:
            self.sent_since = since
            for row in rows:
                if isinstance(row, list) and len(row) == 3 and all(isinstance(part, str) for part in row):
                    self.sent.setdefault((row[0], row[1]), row[2])
            topics = {name for name in self.sent if name[0] == "topic"}
            self.sent_loaded = True
        # The topics the page has count as pushed (Shared.pushed_topics), so the first pass's end deletes those it no longer takes:
        # one that left the TOPIC_DAYS window while no process ran a pass to its end stayed on the page for good (2026-12-02 T1155:
        # 62 month-old topics, their times put right minutes before a restart).
        with self.shared.lock:
            self.shared.pushed_topics |= topics

    def save_sent(self, now=None) -> None:
        """``sent`` to <state>/web/sent.json for the next process (load_sent); a failure to write is only a slower next start."""
        self.sent_saved, self.sent_changed = time.monotonic(), False
        try:
            base = self.client.settings().base_url
            with self.backlog_lock:
                rows = [[kind, key, rev] for (kind, key), rev in self.sent.items()]
                sent_since = self.sent_since
                last_seq = self._last_sync_seq
            path = self.sent_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(
                path,
                {
                    "base_url": base,
                    "since": sent_since,
                    "saved_at": time.time() if now is None else now,
                    "sync_seq": last_seq,
                    "sent": rows,
                },
                ensure_ascii=False,
            )
        except (OSError, ValueError):
            pass

    def mark_settings_due(self) -> None:
        """Mark the settings snapshot dirty and advance its generation so an in-flight push cannot clear this update."""
        self._settings_gen += 1
        self.settings_due = True

    def settings_items(self, chat, now, full) -> list:
        """The ``settings`` item when due: on a full look, after a page change or when the settings files changed."""
        if getattr(self.env, "settings", None) is None:
            return []
        builder = self.ops.web_settings
        try:
            gen = self._settings_gen
            stamps = builder.stamps()
            if not (full or self.settings_due or stamps != self.settings_stamps):
                return []
            items = [web_sync.item("settings", web_sync.SETTINGS_KEY, builder.snapshot(chat, now))]
            from covey.app import web_quota
            quota_snapshot = web_quota.read_cached(now)
            if quota_snapshot is not None:
                items.append(web_sync.item("settings", web_sync.QUOTA_KEY, quota_snapshot))
            from covey.core import model_pricing
            p_stamp = model_pricing.stamp(Path(self.env.state_dir))
            prev_p = self.pricing_stamp
            self.pricing_stamp = p_stamp
            pricing_changed = (prev_p is not None and p_stamp != prev_p) or (prev_p is None and p_stamp > 0 and not full and self.settings_stamps is not None)
            if full or pricing_changed:  # 本周用量: once a full look, or immediately when model pricing changed.
                items.append(web_sync.item("settings", web_sync.USAGE_KEY, builder.usage(now)))
                if quota_snapshot is not None:
                    web_quota.maybe_start_auto_refresh(now=now, log=self.runtime.log)
            self.settings_stamps = stamps
            if self._settings_gen == gen:
                self.settings_due = False
            return items
        except Exception as exc:  # noqa: BLE001 - logged; the next look tries again
            self.runtime.log(f"web settings not built: {type(exc).__name__}")
            return []

    def push_settings(self, chat, now, full=False, *, wait: bool = False) -> int:
        """The ``settings`` item posted on its own when it is due and changed (``settings_items``): from the pass thread each step (a few
        stats of its files: a change on the card is on the page a second later, however long the quick looks take) and on a full pass;
        and from the inbox thread right after the page changed a setting, so it is on the page before the operation's ack. One at a
        time (``settings_lock``). How many went (0 or 1); a failed post is logged and tried on the next look."""
        acquired = self.settings_lock.acquire(timeout=15.0) if wait else self.settings_lock.acquire(blocking=False)
        if not acquired:
            return 0  # The other thread posts it, or a look left behind still holds it (a read on the network disk that hangs).
        try:
            candidates = self.settings_items(chat, now, full)
            with self.backlog_lock:
                due = [each for each in candidates if self.sent.get((each["type"], each["key"])) != each["rev"]]
                stamped = self._stamp_sync_seq(due, locked=True) if due else []
            if not due:
                return 0
            try:
                self._post_upsert({"items": stamped, "deleted": []})
            except Exception as exc:  # noqa: BLE001 - the inbox goes on; the settings are due again
                self.mark_settings_due()
                self.runtime.log(f"web settings not pushed: {type(exc).__name__}: {self.why(exc)}")
                return 0
            with self.backlog_lock:
                self._record_sent_locked(self.sent, stamped)
            self.sent_changed = True
            return len(due)
        finally:
            self.settings_lock.release()

    def push_asks(self, collector, full=False) -> int:
        """The ``settings`` item ``asks`` (data contract v34): 要你处理 as every card counts it ({waiting, stopped, stuck},
        core/board_read.py Asks.counts, the collector's last look), posted on its own right after the step's topics, when it
        changed. A page older than v34 refuses the key: that is logged (the first time, then every tenth) and the same counts are
        tried again only on a full look, never holding up the topics, which went in their own request. How many went (0 or 1)."""
        if collector.asks is None:
            return 0
        counts = dict(collector.asks)
        raw_keys = counts.get("waiting_keys")
        if isinstance(raw_keys, list):
            seen: set[str] = set()
            kept: list[str] = []
            truncated = bool(counts.get("waiting_keys_truncated"))
            for item in raw_keys:
                if not isinstance(item, str):
                    continue
                key = item.strip()
                if not key or key in seen:
                    continue
                seen.add(key)
                if len(kept) >= web_sync.WAITING_KEYS_MAX:
                    truncated = True
                    break
                kept.append(key)
            counts["waiting_keys"] = kept
            if truncated:
                counts["waiting_keys_truncated"] = True
            else:
                counts.pop("waiting_keys_truncated", None)
        each = web_sync.item("settings", web_sync.ASKS_KEY, counts)
        name = (each["type"], each["key"])
        with self.backlog_lock:
            if self.sent.get(name) == each["rev"] or (self.asks_tried == each["rev"] and not full):
                return 0
            self.asks_tried = each["rev"]
            stamped = self._stamp_sync_seq([each], locked=True)
        try:
            self._post_upsert({"items": stamped, "deleted": []})
        except Exception as exc:  # noqa: BLE001 - logged; a change or the next full look tries again
            self.asks_failed += 1
            if self.asks_failed == 1 or self.asks_failed % 10 == 0:
                self.runtime.log(f"web asks not pushed ({self.asks_failed}): {type(exc).__name__}: {self.why(exc)}")
            return 0
        self.asks_failed = 0
        with self.backlog_lock:
            self._record_sent_locked(self.sent, stamped)
        self.sent_changed = True
        return 1

    def push_tidy(self, now, full=False) -> int:
        """The ``settings`` item ``tidy`` (整理专项's suggestions, app/project_tidy.py web_view, data contract v16), posted on its own: when
        the runs or the proposals changed (a stat of two folders, from the pass thread each step), on a full pass, and from the inbox
        thread after the page decided a suggestion. A page older than v16 refuses the key: that is logged (the first time, then every
        tenth) and tried again only on the next full pass or change, and never holds up the settings, which go in a request of their
        own. How many went (0 or 1)."""
        tidy = getattr(self.env, "tidy", None)
        if tidy is None or not getattr(self.env, "state_dir", None) or not self.tidy_lock.acquire(blocking=False):
            return 0
        try:
            stamps = tidy.web_stamps()
            if not full and stamps == self.tidy_stamps:
                return 0
            self.tidy_stamps = stamps
            data = tidy.web_view(now)
            if data is None:
                return 0
            each = web_sync.item("settings", web_sync.TIDY_KEY, data)
            with self.backlog_lock:
                if self.sent.get((each["type"], each["key"])) == each["rev"]:
                    return 0
                stamped = self._stamp_sync_seq([each], locked=True)
            try:
                self._post_upsert({"items": stamped, "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next full look or change tries again
                self.tidy_failed += 1
                if self.tidy_failed == 1 or self.tidy_failed % 10 == 0:
                    self.runtime.log(f"web tidy not pushed ({self.tidy_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.tidy_failed = 0
            with self.backlog_lock:
                self._record_sent_locked(self.sent, stamped)
            return 1
        except Exception as exc:  # noqa: BLE001 - a 整理专项 that cannot be read stops nothing
            self.runtime.log(f"web tidy not built: {type(exc).__name__}")
            return 0
        finally:
            self.tidy_lock.release()

    # -- inbox ----------------------------------------------------------------------------------------------------------

    def patch_topic(self, topic, kind) -> int:
        """The topic item the page has, with what a 看过 (``seen``: not unseen, 有结果 now 做完), a 置顶 (``topic_pin``: its ``pinned_at`` as
        core/topic_pins.py has it now), a 不管了 (``dismiss``: off the board) or a 换配置 (``switch``) changed in it, posted before the ack:
        the page that sees done shows it at once, not after the touch's whole build, which follows and puts right anything else. Nothing when
        the item the page has is not the one kept (``topic_items``). How many went (0 or 1); never raises."""
        topic = self._butler_key(str(topic))
        with self.backlog_lock:
            kept = self.topic_items.get(topic)
            if kept is None or self.sent.get(("topic", topic)) != kept["rev"]:
                return 0
        data = dict(kept.get("data") or {})
        if kind == "seen":
            data["unseen"] = False
            if data.get("tone") == "result":
                data["tone"] = "done"
        elif kind == "dismiss" and "board" in data:
            data["board"] = ""
        elif kind == "topic_pin" and data.get("kind") == "topic":
            at = topic_pins.read(self.env.state_dir, self.runtime.access.owner_chat()).get(topic)
            if at is None:
                data.pop("pinned_at", None)
            else:
                data["pinned_at"] = at
        elif kind == "topic_archive" and data.get("kind") == "topic":
            chat_id = self.runtime.access.owner_chat()
            entry = core_web_archive.read_chat(self.env.state_dir, chat_id)["archived"].get(topic)
            newest_job = core_web_archive.latest_job(self.env.state_dir, chat_id, topic)
            if core_web_archive.holds(entry, newest_job):
                data["archived"] = True
                data["archived_at"] = float(entry.get("at") or 0)
            else:
                data.pop("archived", None)
                data.pop("archived_at", None)
        elif kind == "switch":
            disk = read_object(topic_file(self.env.state_dir, topic))
            kind_val = data.get("kind")
            apps = getattr(getattr(self.env, "topics", None), "apps", None)
            menu = self.collector.menu()
            if kind_val == "butler":
                source = web_switch.butler_binding(self.env.state_dir, apps, disk, menu)
                cfg = web_switch.butler_config(self.env.state_dir, apps, disk, menu)
            else:
                source = disk
                cfg = web_switch.topic_config(disk, menu) if disk else None
            if source:
                model = str(source.get("model") or "")
                data["harness"] = str(source.get("harness_id") or data.get("harness") or "")
                data["model"] = model
                data["model_name"] = model_name(model)
                if source.get("workspace_name"):
                    data["workspace"] = str(source.get("workspace_name") or "")
            if cfg:
                if kind_val != "butler":
                    from covey.app import auto_fallback, binding
                    fb = auto_fallback.topic_fallback_status(disk, menu)
                    if fb:
                        cfg["fallback"] = fb
                    if kind_val == "lead":
                        ps = binding.pending_switch_view(disk, now=time.time())
                        if ps:
                            cfg["pending_switch"] = ps
                data["config"] = cfg
        made = web_sync.item("topic", topic, data)
        if made["rev"] == kept["rev"]:
            return 0
        seq = self.shared.next_seq()
        with self.backlog_lock:
            if self.topic_items.get(topic) is not kept or self.sent.get(("topic", topic)) != kept["rev"] or seq < self.fresh.get(topic, 0):
                return 0
            self.fresh[topic] = seq
            self.backlog.pop(("topic", topic), None)
            stamped = self._stamp_sync_seq([made], locked=True)
        try:
            self._post_upsert({"items": stamped, "deleted": []})
            with self.backlog_lock:
                self._record_sent_locked(self.sent, stamped)
            self.sent_changed = True
            return 1
        except Exception as exc:  # noqa: BLE001 - the ack goes on; the touch builds the topic all the same
            self.runtime.log(f"web sync topic before ack failed: {self.why(exc) or type(exc).__name__}")
            return 0

    def patch_project(self, project_id) -> int:
        """Push the updated project item (e.g. after ``project_pin``) before the ack so the page sees ``pinned_at`` at once."""
        with self.shared.lock:
            kept = self.shared.project_rows.get(project_id)
        if kept is None:
            return 0
        item = kept[1]
        data = dict(item.get("data") or {})
        from covey.core import projects as core_projects
        record = core_projects.read_record(self.env.state_dir, project_id)
        if not record:
            return 0
        if record.get("expired"):
            data["expired"] = True
        else:
            data.pop("expired", None)
        pat = core_projects.pinned_at(record)
        if pat is None:
            data.pop("pinned_at", None)
        else:
            data["pinned_at"] = pat
        if "coordinating" in record:
            data["is_steward"] = True
            data["coordinating"] = list(record["coordinating"])
            data["coordinating_count"] = len(record["coordinating"])
        proj_lane = core_projects.lane_of(record)
        if proj_lane:
            data["lane"] = proj_lane
        else:
            data.pop("lane", None)
        made = web_sync.item("project", project_id, data)
        if made["rev"] == item["rev"]:
            return 0
        with self.backlog_lock:
            stamped = self._stamp_sync_seq([made], locked=True)
        try:
            self._post_upsert({"items": stamped, "deleted": []})
            with self.backlog_lock:
                self._record_sent_locked(self.sent, stamped)
            self.sent_changed = True
            return 1
        except Exception as exc:  # noqa: BLE001 - the ack goes on; the next look builds the project all the same
            self.runtime.log(f"web sync project before ack failed: {self.why(exc) or type(exc).__name__}")
            return 0

    def prune_rewound_turns(self, topic_key: str, payload: Any) -> None:
        """Delete stale turn rows above the rewound seq from the web store immediately so discarded trajectory never reappears."""
        seq = payload.get("seq") if isinstance(payload, dict) else None
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 1:
            return
        prefix = f"{topic_key}:"
        stale_keys: list[str] = []
        with self.backlog_lock:
            for kind, key in list(self.sent):
                if kind == "turn" and key.startswith(prefix):
                    tail = key[len(prefix):]
                    if tail.isdigit() and int(tail) > seq:
                        stale_keys.append(key)
                        self.sent.pop((kind, key), None)
                        self.backlog.pop((kind, key), None)
        if not stale_keys:
            return
        try:
            self._post_upsert({
                "items": [],
                "deleted": [{"type": "turn", "key": key} for key in sorted(stale_keys)],
            })
            self.sent_changed = True
        except Exception as exc:  # noqa: BLE001 - next pass still reconciles
            self.runtime.log(f"web prune rewound turns failed topic={topic_key[:12]}: {type(exc).__name__}")

    SLOW_INBOX_KINDS = frozenset({"settings", "tidy", "tidy_decide", "quota_refresh", "quota_config", "semantic_search", "stuck_look"})
    PROBE_INBOX_KINDS = frozenset({"quota_refresh", "semantic_search", "stuck_look"})
    PROBE_OP_TIMEOUT_SECONDS = 25.0
    FAST_INBOX_KINDS = frozenset({"file_preview", "file_open", "terminal_ticket"})
    # Operations whose full JSON body must not be persisted in the local inbox ledger:
    # the initial online ack sends the raw JSON directly, while ledger retries report an explicit retryable failure
    # (which the server's conditional WHERE state='new' update ignores if the original JSON was already committed).
    EPHEMERAL_RESULT_RETRY_ERRORS = {
        "semantic_search": "语义搜索结果回传中断，未保存原文，请重新搜索",
        "file_preview": "文件预览结果回传中断，未保存原文，请重新预览",
        "stuck_look": "卡死诊断结果回传中断，未保存原文，请重新查看",
        "terminal_ticket": "终端票据回传中断，未保存票据，请重新连接",
    }

    @classmethod
    def _finish_inbox_result(cls, ledger, op_id: str, kind_name: str, state: str, message: Any) -> str | None:
        retry_err = cls.EPHEMERAL_RESULT_RETRY_ERRORS.get(kind_name) if state == "done" else None
        if retry_err is not None:
            ledger.finish(op_id, "failed", retry_err)
            return str(message)
        ledger.finish(op_id, state, message)
        return None

    @staticmethod
    def lane_of(row, chat: str = "") -> str:
        """The lane of an operation: its topic's (folding butler parallel tracks onto the butler root), its project's,
        else the one of the chat-wide ones (settings, launch, tidy, memory)."""
        if row.get("topic_key"):
            raw = str(row["topic_key"])
            if chat and is_butler_root_or_track(raw, chat):
                raw = butler_topic_id(chat)
            return "topic:" + raw
        if row.get("project_key"):
            return "project:" + str(row["project_key"])
        return "chat"

    def _run_follow_ups(self, later, touched) -> None:
        card_lanes.run_follow_ups(later, self.runtime.log)
        if touched:
            self.touch_soon(touched)

    def follow_up(self, primary, touched, mark=None) -> None:
        """An operation's follow-ups (``card_lanes.collecting``), then the push of what they made (an answer's new turn), which
        is said with how long they took once it is on the page (``touched_log``). ``mark``: the operation's (kind, seq, done)."""
        began = time.monotonic()
        card_lanes.run_follow_ups(primary, self.runtime.log)
        if touched:
            if mark is not None:
                with self.touch_lock:
                    for topic in touched:
                        self.next_marks[topic] = (*mark, time.monotonic() - began)
            self.touch_soon(touched)  # Without waiting for the independent card repaints.

    def answer_follow_up(self, lane, queued_turn, primary, beside, touched, mark) -> None:
        """An answer's follow-ups in the ``beside:`` lane: its new turn queued (``queued_turn`` set, which a stop or a
        switch of the topic waits for) and pushed, then its card repainted."""
        try:
            self.follow_up(primary, touched, mark)
        finally:
            queued_turn.set()
            with self._in_flight_lock:
                if self.answer_follow_ups.get(lane) is queued_turn:
                    del self.answer_follow_ups[lane]
        if beside:
            card_lanes.run_follow_ups(beside, self.runtime.log)

    def put_beside(self, row, work) -> None:
        """``work`` in the ``beside:`` lane of operation ``row``'s lane: waiting for none of its operations nor its touch, but in
        operation order with the other work there."""
        try:
            self.op_lanes.put("beside:" + self.lane_of(row, self.runtime.access.owner_chat()), work)
        except RuntimeError:
            work()

    def _run_probe_with_timeout(self, row: dict, timeout: float) -> tuple[str, str, list]:
        """Run a read-only probe operation with a hard timeout so a stalled probe never blocks acks or write ops."""
        box: dict[str, object] = {}
        done = threading.Event()

        def _worker() -> None:
            try:
                with card_lanes.collecting() as collected:
                    box["result"] = self.ops.run(row)
                box["later"] = collected
            except BaseException as exc:  # noqa: BLE001 - surface error to caller thread
                box["error"] = exc
            finally:
                done.set()

        t = threading.Thread(target=_worker, name=f"web-probe-{str(row.get('kind') or 'op')}", daemon=True)
        t.start()
        if not done.wait(timeout=max(0.05, float(timeout))):
            return "failed", f"探活或查询超时（>{timeout:.0f}s），请稍后重试", []
        if "error" in box:
            raise box["error"]  # type: ignore[misc]
        state, message = box["result"]  # type: ignore[misc]
        return state, message, list(box.get("later") or ())

    def _run_slow_inbox_op(self, ledger, row: dict, op_id: str, seq: int, kind_name: str) -> None:
        """Execute a potentially slow settings/tidy/probe operation off the main inbox lane so fast user clicks never stall."""
        later = []
        touched: list[str] = []
        try:
            ran = time.monotonic()
            if kind_name in self.PROBE_INBOX_KINDS:
                state, message, later = self._run_probe_with_timeout(row, self.PROBE_OP_TIMEOUT_SECONDS)
            else:
                with card_lanes.collecting() as later:
                    state, message = self.ops.run(row)
            raw_message = self._finish_inbox_result(ledger, op_id, kind_name, state, message)
            run_ms = (time.monotonic() - ran) * 1000
            if row.get("topic_key"):
                tk = self._butler_key(str(row["topic_key"]))
                touched.append(tk)
                self.collector.touch(tk)
            self.wake.set()
            began = time.monotonic()
            chat = self.runtime.access.owner_chat()
            if kind_name in ("settings", "quota_refresh", "quota_config"):  # sync updated settings/quota
                self.mark_settings_due()
                if chat:
                    self.push_settings(chat, time.time(), wait=True)
                payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                if (kind_name == "settings" and state == "done" and chat and butler_on()
                        and payload.get("kind") in BUTLER_MODEL_SETTINGS_KINDS):
                    bkey = butler_topic_id(chat)
                    touched.append(bkey)
                    self.collector.touch(bkey)
                    self.patch_topic(bkey, "switch")
            elif kind_name in ("tidy", "tidy_decide"):
                self.tidy_stamps = None
                if chat:
                    self.push_tidy(time.time())
            pushed = time.monotonic()
            saved = ledger.get(op_id) or {"state": state, "message": str(message)[:500]}
            self.client.request("POST", "/sync/ack", {"results": [{
                "seq": seq,
                "op_id": op_id,
                "state": state if raw_message is not None else saved["state"],
                "message": raw_message if raw_message is not None else saved["message"],
            }]})
            ledger.acked([op_id])
            self.runtime.log(
                f"web op {kind_name} seq={seq} run={run_ms:.0f}ms "
                f"push={(pushed - began) * 1000:.0f}ms ack={(time.monotonic() - pushed) * 1000:.0f}ms async=1"
            )
        except Exception as exc:  # noqa: BLE001 - isolate background slow op; next poll acks saved result if finished
            self.runtime.log(f"web slow op {kind_name} seq={seq} failed: {type(exc).__name__}: {self.why(exc)}")
        finally:
            with self._in_flight_lock:
                self._in_flight_ops.discard(op_id)
        if touched:
            self.touch_soon(touched)
        if later:
            self._run_follow_ups(later, touched)

    @staticmethod
    def _has_media_files(row: dict) -> bool:
        if str(row.get("kind") or "") != "say":
            return False
        payload = row.get("payload")
        return isinstance(payload, dict) and bool(payload.get("files"))

    def _dispatch_follow_ups(self, row: dict, kind_name: str, seq: int, ran: float, later: list, touched: list[str], *, async_lanes: bool) -> None:
        if not later:
            return
        primary = [item for item in later if not item[2]]
        beside = [item for item in later if item[2]]
        if kind_name == "answer" and primary:
            # An answer's new turn is queued in the topic's ``beside:`` lane, so the topic's next operation
            # need not wait for it. A stop or a switch still waits for it (AFTER_ANSWER). Its card is
            # repainted after it, in the same lane.
            lane, queued_turn = self.lane_of(row, self.runtime.access.owner_chat()), threading.Event()
            with self._in_flight_lock:
                self.answer_follow_ups[lane] = queued_turn
            self.put_beside(
                row,
                functools.partial(
                    self.answer_follow_up,
                    lane,
                    queued_turn,
                    primary,
                    beside,
                    list(touched),
                    (kind_name, seq, ran),
                ),
            )
            return
        if primary:
            if async_lanes:
                self.op_lanes.put(
                    self.lane_of(row, self.runtime.access.owner_chat()),
                    functools.partial(self.follow_up, primary, list(touched), (kind_name, seq, ran)),
                )
            else:
                self.follow_up(primary, touched, (kind_name, seq, ran))
        if beside:
            self.put_beside(row, functools.partial(card_lanes.run_follow_ups, beside, self.runtime.log))

    def _run_concurrent_inbox_op(
        self,
        ledger,
        row: dict,
        op_id: str,
        seq: int,
        kind_name: str,
        fetched: float,
        prev_done: threading.Event | None,
        my_done: threading.Event | None,
        lane: str | None,
    ) -> None:
        """Execute a regular/IO/media inbox operation in its dedicated pool while preserving per-lane FIFO order."""
        later: list = []
        touched: list[str] = []
        ran = time.monotonic()
        try:
            if prev_done is not None:
                prev_done.wait()
            if kind_name in AFTER_ANSWER:
                with self._in_flight_lock:
                    answering = self.answer_follow_ups.get(self.lane_of(row, self.runtime.access.owner_chat()))
                if answering is not None and not answering.wait(ANSWER_WAIT):
                    self.runtime.log(
                        f"web op {kind_name} seq={seq} goes on: the answer before it has not queued its turn in {ANSWER_WAIT} s"
                    )
            ran = time.monotonic()
            with card_lanes.collecting() as later:
                state, message = self.ops.run(row)
            if state == "failed" and self._shutting_down() and stops_by_number(row):
                # Stopping as this Bridge exits: leave received in ledger and unacked so the next Bridge finishes it.
                self.runtime.log(f"web op stop seq={seq} not done as the Bridge goes: left to the next one")
                return
            raw_message = self._finish_inbox_result(ledger, op_id, kind_name, state, message)
            run_ms = (time.monotonic() - ran) * 1000
            tk = ""
            if row.get("topic_key"):
                tk = self._butler_key(str(row["topic_key"]))
                touched.append(tk)
                if kind_name == "edit_resend" and state == "done":
                    self.prune_rewound_turns(tk, row.get("payload"))
                self.collector.touch(tk)
                with self.shared.lock:
                    stuck_t = self.shared.stuck.get(tk)
                    if stuck_t is not None and not stuck_t.is_alive():
                        self.shared.stuck.pop(tk, None)
            opened = self.ops.opened_topic(row)
            if opened:
                touched.append(opened)
                self.collector.touch(opened)
            self.wake.set()
            began = time.monotonic()
            if kind_name == "launch":
                self.mark_settings_due()
            if kind_name in ("project_pin", "project_lane", "project_expire", "steward_append") and state == "done" and row.get("project_key"):
                self.collector.mark("projects")
                self.patch_project(str(row["project_key"]))
            if kind_name in ("project_join", "project_move") and state == "done":
                self.collector.mark("projects")
            if kind_name in PATCHES and state == "done" and tk:
                self.patch_topic(tk, kind_name)
            if kind_name == "switch" and state == "done" and tk:
                chat = self.runtime.access.owner_chat()
                if chat and is_butler_root(tk, chat):
                    self.mark_settings_due()
                    self.push_settings(chat, time.time(), wait=True)
            pushed = time.monotonic()
            saved = ledger.get(op_id) or {"state": state, "message": str(message)[:500]}
            self.client.request("POST", "/sync/ack", {"results": [{
                "seq": seq,
                "op_id": op_id,
                "state": state if raw_message is not None else saved["state"],
                "message": raw_message if raw_message is not None else saved["message"],
            }]})
            ledger.acked([op_id])
            written = epoch_seconds(row.get("created_at")) if row.get("created_at") else None
            wait = f"wait={max(0.0, fetched - written) * 1000:.0f}ms " if written else ""
            self.runtime.log(
                f"web op {kind_name} seq={seq} {wait}run={run_ms:.0f}ms "
                f"push={(pushed - began) * 1000:.0f}ms ack={(time.monotonic() - pushed) * 1000:.0f}ms"
            )
        except Exception as exc:  # noqa: BLE001 - isolate pool worker; next poll retries saved ack if finished
            self.runtime.log(f"web op {kind_name} seq={seq} failed: {type(exc).__name__}: {self.why(exc)}")
        finally:
            try:
                if touched:
                    self.touch_soon(touched)
                if kind_name not in self.FAST_INBOX_KINDS:
                    self.drain_event.set()
                # Register answer_follow_ups BEFORE signaling my_done so any cross-pool follower on the same lane sees it.
                self._dispatch_follow_ups(row, kind_name, seq, ran, later, touched, async_lanes=True)
            finally:
                with self._in_flight_lock:
                    self._in_flight_ops.discard(op_id)
                    self._stopping_ops_set().discard(op_id)
                    if lane is not None and my_done is not None and self._lane_tail.get(lane) is my_done:
                        del self._lane_tail[lane]
                if my_done is not None:
                    my_done.set()

    def inbox_once(self, *, async_slow: bool = False, concurrent: bool = False, wait_ms: int = 0) -> int:
        """Fetch, do and acknowledge the page's operations; how many were new. Each operation defers its Feishu card/notice
        follow-ups (``card_lanes.collecting``) until after /sync/ack, and wakes ``web-touch`` (``touch_soon``) immediately.
        When ``concurrent=True`` (production ``web-inbox``), IO ops (file_preview/file_open), media-bearing ``say``, and
        per-topic sharded ops execute across isolated pools without head-of-line blocking, and ``queued_inputs`` draining
        is handled by ``web-drain`` so long-poll stays at full ``wait_ms``."""
        if not self.env.state_dir:
            return 0
        if self.ledger is None:
            self.ledger = web_sync.Ledger(self.env.state_dir)
        ledger = self.ledger
        effective_wait = max(0, int(wait_ms or 0))
        if not concurrent and effective_wait > INBOX_QUEUE_WAIT_MS and queued_inputs.topics_with_queue(self.env.state_dir):
            effective_wait = INBOX_QUEUE_WAIT_MS
        with self._in_flight_lock:
            in_flight_ids = sorted(self._in_flight_ops)
            after, retry = ledger.poll(self._inbox_after, self._in_flight_ops)
        # An ack may have succeeded remotely even when its response was lost. Retry directly from the ledger.
        for offset in range(0, len(retry), 100):
            chunk = retry[offset:offset + 100]
            self.client.request("POST", "/sync/ack", {"results": chunk})
            ledger.acked([each["op_id"] for each in chunk])
        cooldown_wait = self._inbox_cooldown_wait()
        if cooldown_wait > 0.0 and self.runtime.shutdown.wait(cooldown_wait):
            return 0
        inbox_path = f"/sync/inbox?after={after}&limit=100"
        if after > 0:
            inbox_path += "&lookback=1"
        if in_flight_ids:
            inbox_path += "&in_flight=" + ",".join(urllib.parse.quote(op, safe="") for op in in_flight_ids)
        if effective_wait > 0:
            inbox_path += f"&wait_ms={effective_wait}"
        req_began = time.monotonic()
        data = self.client.request("GET", inbox_path)
        fetched = time.time()
        self.inbox_waited = bool(data.get("waited") is True or (effective_wait >= 1000 and (time.monotonic() - req_began) >= 0.2))
        results, fresh, wanted = [], 0, False

        def flush(timing=None, row=None) -> None:
            """What the page reads before it sees done (the new settings, the tidy list), then the ack of the results so far: one
            operation's ack does not wait for the ones after it in the same batch or for its Feishu card follow-ups."""
            nonlocal results, wanted
            began = time.monotonic()
            if wanted:  # Only after an operation that changed them: an empty poll reads no file (T673).
                chat = self.runtime.access.owner_chat()
                if chat:
                    self.push_settings(chat, time.time(), wait=True)
                    self.push_tidy(time.time())
                wanted = False
            pushed = time.monotonic()
            if results:
                self.client.request("POST", "/sync/ack", {"results": results})
                ledger.acked([each["op_id"] for each in results])
                if timing is not None:  # Content-free: where the seconds of a page's change go (docs/web.md).
                    written = epoch_seconds(row.get("created_at")) if isinstance(row, dict) and row.get("created_at") else None
                    wait = f"wait={max(0.0, fetched - written) * 1000:.0f}ms " if written else ""
                    self.runtime.log(f"web op {timing[0]} seq={timing[1]} {wait}run={timing[2]:.0f}ms push={(pushed - began) * 1000:.0f}ms "
                                     f"ack={(time.monotonic() - pushed) * 1000:.0f}ms")
            results = []

        raw_items = list(data.get("items") or ())
        if async_slow and len(raw_items) > 1:
            raw_items.sort(key=lambda r: 0 if isinstance(r, dict) and str(r.get("kind") or "") in self.FAST_INBOX_KINDS else 1)

        through = self._inbox_after
        leaving = self._shutting_down()
        for row in raw_items:
            op_id, seq = str(row.get("op_id") or ""), row.get("seq")
            if not op_id or not isinstance(seq, int) or isinstance(seq, bool):
                continue
            through = max(through, seq)
            with self._in_flight_lock:
                if op_id in self._in_flight_ops:
                    continue
            known = ledger.get(op_id)
            is_stop_num = stops_by_number(row)
            if known is None and leaving and not is_stop_num:
                continue  # A Bridge that is leaving takes no other new operation: the next one does it.
            if known is not None and known.get("state") == "received" and is_stop_num:
                known = None  # Stop by number interrupted by restart: redo it instead of failing uncertain.
            timing = None
            raw_message = None
            later = []
            touched: list[str] = []
            ran = 0.0
            kind_name = str(row.get("kind") or "")
            if known is None:
                fresh += 1
                ledger.take(op_id, seq)
                if async_slow and kind_name in self.SLOW_INBOX_KINDS:
                    flush()
                    with self._in_flight_lock:
                        self._in_flight_ops.add(op_id)
                        if kind_name in self.PROBE_INBOX_KINDS:
                            if self._probe_inbox_pool is None:
                                self._probe_inbox_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="web-inbox-probe")
                            pool = self._probe_inbox_pool
                        else:
                            if self._slow_inbox_pool is None:
                                self._slow_inbox_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="web-inbox-write")
                            pool = self._slow_inbox_pool
                    pool.submit(self._run_slow_inbox_op, ledger, dict(row), op_id, seq, kind_name)
                    continue
                if concurrent:
                    flush()
                    if kind_name in self.FAST_INBOX_KINDS:
                        with self._in_flight_lock:
                            self._in_flight_ops.add(op_id)
                            if self._io_inbox_pool is None:
                                self._io_inbox_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="web-inbox-io")
                            io_pool = self._io_inbox_pool
                        io_pool.submit(
                            self._run_concurrent_inbox_op,
                            ledger, dict(row), op_id, seq, kind_name, fetched, None, None, None,
                        )
                        continue
                    lane = self.lane_of(row, self.runtime.access.owner_chat())
                    my_done = threading.Event()
                    with self._in_flight_lock:
                        self._in_flight_ops.add(op_id)
                        if kind_name == "stop":
                            self._stopping_ops_set().add(op_id)
                        prev_done = self._lane_tail.get(lane)
                        self._lane_tail[lane] = my_done
                        if self._has_media_files(row):
                            if self._media_inbox_pool is None:
                                self._media_inbox_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="web-inbox-media")
                            media_pool = self._media_inbox_pool
                            lane_pool = None
                        else:
                            if self._lane_inbox_pool is None:
                                self._lane_inbox_pool = _LanePool(6, "web-inbox-lane", self.runtime.log)
                            lane_pool = self._lane_inbox_pool
                            media_pool = None
                    work = functools.partial(
                        self._run_concurrent_inbox_op,
                        ledger, dict(row), op_id, seq, kind_name, fetched, prev_done, my_done, lane,
                    )
                    try:
                        if media_pool is not None:
                            media_pool.submit(work)
                        else:
                            lane_pool.submit(lane, work)
                    except RuntimeError:
                        with self._in_flight_lock:
                            self._in_flight_ops.discard(op_id)
                            self._stopping_ops_set().discard(op_id)
                            if self._lane_tail.get(lane) is my_done:
                                del self._lane_tail[lane]
                        my_done.set()
                        if self._shutting_down() and is_stop_num:
                            self.runtime.log(f"web op stop seq={seq} pool closed on exit: left to the next Bridge")
                            continue
                        raise
                    continue
                if kind_name in AFTER_ANSWER:
                    with self._in_flight_lock:
                        follow_ups = self.__dict__.get("answer_follow_ups")
                        answering = follow_ups.get(self.lane_of(row, self.runtime.access.owner_chat())) if follow_ups else None
                    if answering is not None and not answering.wait(ANSWER_WAIT):
                        self.runtime.log(
                            f"web op {kind_name} seq={seq} goes on: the answer before it has not queued its turn in {ANSWER_WAIT} s"
                        )
                if kind_name == "stop":
                    with self._in_flight_lock:
                        self._stopping_ops_set().add(op_id)
                try:
                    ran = time.monotonic()
                    with card_lanes.collecting() as later:
                        state, message = self.ops.run(row)
                finally:
                    if kind_name == "stop":
                        with self._in_flight_lock:
                            self._stopping_ops_set().discard(op_id)
                if state == "failed" and self._shutting_down() and is_stop_num:
                    self.runtime.log(f"web op stop seq={seq} not done as the Bridge goes: left to the next one")
                    continue
                raw_message = self._finish_inbox_result(ledger, op_id, kind_name, state, message)
                timing = (kind_name, seq, (time.monotonic() - ran) * 1000)
                tk = ""
                if row.get("topic_key"):
                    tk = self._butler_key(str(row["topic_key"]))
                    touched.append(tk)
                    if kind_name == "edit_resend" and state == "done":
                        self.prune_rewound_turns(tk, row.get("payload"))
                    self.collector.touch(tk)
                    with self.shared.lock:
                        stuck_t = self.shared.stuck.get(tk)
                        if stuck_t is not None and not stuck_t.is_alive():
                            self.shared.stuck.pop(tk, None)
                opened = self.ops.opened_topic(row)
                if opened:  # Else the page waits a minute for the topic it has just opened.
                    touched.append(opened)
                    self.collector.touch(opened)
                self.wake.set()  # The quick look builds what the operation touched now, not at its next tick.
                if kind_name in ("settings", "quota_refresh", "quota_config"):  # sync updated settings/quota
                    self.mark_settings_due()
                    wanted = True  # Pushed below, before the ack: the page reads the new settings when it sees done.
                    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                    chat = self.runtime.access.owner_chat()
                    if (kind_name == "settings" and state == "done" and chat and butler_on()
                            and payload.get("kind") in BUTLER_MODEL_SETTINGS_KINDS):
                        bkey = butler_topic_id(chat)
                        touched.append(bkey)
                        self.collector.touch(bkey)
                        self.patch_topic(bkey, "switch")
                elif kind_name == "launch":
                    self.mark_settings_due()  # Preselect refresh runs asynchronously so launch ack is not blocked.
                if kind_name == "tidy_decide":
                    self.tidy_stamps, wanted = None, True  # Pushed below, before the ack, as the settings are.
                if kind_name in ("project_pin", "project_lane", "project_expire", "steward_append") and state == "done" and row.get("project_key"):
                    self.collector.mark("projects")
                    self.patch_project(str(row["project_key"]))
                if kind_name in ("project_join", "project_move") and state == "done":
                    self.collector.mark("projects")
                if kind_name in PATCHES and state == "done" and tk:
                    self.patch_topic(tk, kind_name)  # 看过, 不管了, 置顶, 换配置: the topic's flag on the page with the ack.
                if kind_name == "switch" and state == "done" and tk:
                    chat = self.runtime.access.owner_chat()
                    if chat and is_butler_root(tk, chat):
                        self.mark_settings_due()
                        wanted = True
            elif known.get("state") == "received":
                ledger.finish(op_id, "failed", "这条执行到一半没有结果（Covey 重启或卡住了），结果不确定，没有重发")
            saved = ledger.get(op_id)
            results.append({
                "seq": seq,
                "op_id": op_id,
                "state": state if raw_message is not None else saved["state"],
                "message": raw_message if raw_message is not None else saved["message"],
            })
            try:
                if timing is not None:
                    flush(timing, row=row)  # Acked at once, before the rest of the batch and before Feishu card follow-ups.
            finally:
                if touched:
                    self.touch_soon(touched)  # Built and pushed by web-touch immediately.
                self._dispatch_follow_ups(row, kind_name, seq, ran, later, touched, async_lanes=async_slow)
        flush()
        if raw_items and fresh == 0 and not results:
            # All returned items were already in-flight: back off instead of tight-looping when long-poll returned immediately.
            self.inbox_waited = False
        self._inbox_after = max(self._inbox_after, through)
        if not concurrent:
            chat = self.runtime.access.owner_chat()
            if chat:
                try:
                    drained = self.ops.drain_queued_inputs(Path(self.env.state_dir), chat)
                    for tk in drained:
                        self.collector.touch(tk)
                    if drained:
                        self.wake.set()
                        self.touch_soon(drained)
                except Exception as exc:  # noqa: BLE001 - never break inbox loop
                    self.runtime.log(f"queued inputs drain failed: {type(exc).__name__}")
        return fresh

    def _shutting_down(self) -> bool:
        ev = getattr(getattr(self, "runtime", None), "shutdown", None)
        return bool(ev is not None and ev.is_set())

    def _has_stopping_in_flight(self) -> bool:
        """Whether a web stop op is still executing or a forwarded stop has not yet reached a terminal state."""
        if self.__dict__.get("_stopping_ops"):
            return True
        runtime = getattr(self, "runtime", None)
        stops_sent = getattr(runtime, "stops_sent", None)
        if not stops_sent:
            return False
        jobs_reg = getattr(runtime, "jobs", None)
        if jobs_reg is None:
            return False
        for raw_id in list(stops_sent):
            try:
                job = jobs_reg.find(int(raw_id))
            except (TypeError, ValueError):
                continue
            if job is not None and not getattr(job, "answer_finalized", False):
                return True
        return False

    def _wait_stopping_on_close(self, timeout: float = STOPPING_WAIT_SECONDS) -> None:
        """Briefly wait during Bridge handoff for in-flight or forwarded stops so they are not dropped mid-restart."""
        if self._stop_drained or timeout <= 0:
            return
        if not self.__dict__.get("_stopping_ops") and not getattr(getattr(self, "runtime", None), "stops_sent", None):
            return
        self._stop_drained = True

        def _drain():
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and self._has_stopping_in_flight():
                time.sleep(min(STOPPING_POLL_GAP, max(0.0, deadline - time.monotonic())))

        waiter = threading.Thread(target=_drain, daemon=True, name="web-stop-drain")
        waiter.start()
        waiter.join(timeout=timeout)

    def close(self, *, wait: bool = False) -> None:
        """Release lazy inbox pools and pooled HTTP keep-alive sockets on Bridge shutdown or test teardown."""
        self._wait_stopping_on_close()
        self.wake.set()
        self.touch_event.set()
        self.drain_event.set()
        self.live.stop()
        with self._in_flight_lock:
            pools = (
                self._slow_inbox_pool,
                self._probe_inbox_pool,
                self._io_inbox_pool,
                self._media_inbox_pool,
                self._lane_inbox_pool,
            )
            self._slow_inbox_pool = None
            self._probe_inbox_pool = None
            self._io_inbox_pool = None
            self._media_inbox_pool = None
            self._lane_inbox_pool = None
        for pool in pools:
            if pool is not None:
                try:
                    pool.shutdown(wait=wait)
                except Exception:  # noqa: BLE001 - best-effort shutdown
                    pass
        try:
            self.client.close()
        except Exception:  # noqa: BLE001 - best-effort shutdown
            pass
