"""网页工作台同步 (docs/web.md, COVEY_WEB=1 and COVEY_WEB_CONFIG): pushes the state of the owner's projects, topics, turns and
questions to the web page (网页应用) and fetches what the page sent, which app/web/web_ops.py does. Off by default: without the switch
there is no thread and no request.

- ``WebSync`` (app/unified.py PARTS ``web_sync``, a feature object: ``threads()``, none without the switch): five supervised threads.
  ``web-push`` (the quick looks, ``push_hot``) builds the hot items (``Collector.collect_hot``, app/web/web_collect.py), keeps those whose ``rev``
  (core/web_sync.py) differs from what was sent, and posts them to /sync/upsert in batches, then a batch of what the pass read; ``web-pass``
  (``pass_once``) reads the full pass a slice a step into that backlog; ``web-inbox`` asks /sync/inbox, writes each operation's seq and op_id
  into the ledger before it is done and hands it to its lane (``OpLanes``: a topic's in order, topics side by side), which does it
  (``Ops.run``), acknowledges it at /sync/ack at once and then runs what it left for after the ack (app/card_lanes.py ``after_ack``),
  and asks again at once, naming the operations still being done (``skip``, K6) so the page holds the request for the next click
  instead of handing those out again; what an operation changed rides on its ack when the page writes it there (K5, ``AckBundle``);
  ``web-touch`` (``touch_once``) builds what an operation touched and pushes it at once, not at the quick look's turn; ``web-reread``
  (``reread_once``) reads again, one at a time and within bounds, a topic the quick look leaves out while a read of it is stuck on the
  network disk (2026-11-26 T837). A failed request backs off (2, 4 ... 30 seconds) and touches no other thread.
- What is read, and how often: every ``push_seconds``, and at once when this process wrote a job or a question (core/store.py listen: an
  answer on a card), only the running tasks, the pending questions and the tasks waiting for 开始 on a launch card (three index queries, the
  records they name; core/board_read.py starts), plus the topics that stopped running a moment ago or that the page just acted on, and the
  projects that changed; FULL_SECONDS after the last pass ended a full pass of all topics of the last TOPIC_DAYS days, PASS_SLICE of them a
  step in its own thread (2026-11-23 T673: in the one push thread a pass's read stuck on the network disk held the hot topics up a minute at
  a time), the deletions once it ends. The pass builds only a topic whose inputs changed since its last build or whose items the page does
  not have, and each at the latest REBUILD_SECONDS after its last build (app/web/web_collect.py Collector.inputs, unchanged; 2026-11-23 T678:
  every pass built the 598 live topics again, 44-83 s and up to 277 thousand file calls warm). Each topic's read has a seq: a read older
  than what the page has of a topic is never sent after it.
  A topic's state and "做完没看" are the board's reading (core/board_read.py, app/panels/pins.py
  board_results), not a scan of every job record each second. The butler's conversation (core/butler.py butler_topic_id; the leads are
  not) is one more topic item, ``kind`` "butler", number 0, title 管家, no project, never unseen: its turns are its history's (the
  owner's top-level words, the butler's answers) and its other tracks' (core/butler_tracks.py, no topic of their own: their lines join
  the butler's, ``track``/``track_seq``), looked at while its task runs, after an operation of the page touched it and in the full look. A running turn's body is its progress notes as the trace file has them, each time it changes.
- A project's lead (COVEY_PROJECTS=1) is looked at the same way and is a topic of ``kind`` "lead" (title 负责人, number 0, its project's id as
  ``project_key``): the owner's words and its answers, a wake-up turn left out (its reply only when the lead meant it for the owner), and
  a line of the page's own (role event) for a member's end and for what a silent wake-up started; ``started_topics`` says which turn started
  which member. A turn's process, plan and figures (app/web/web_turns.py) and a question's times ride on the items; the memory and library rows
  say who wrote them (data contract v3).
- The ``settings`` items of their own, each built when its few stats moved: 整理专项 (push_tidy), the 记忆 tab of v37 (push_memory), the
  记忆's ``memory:*`` keys of v43/v45 (push_memory_center: one stat of the memory's sentinel; a key gone taken back), 版本与更新
  (push_upgrade), 账号与额度 (push_quota) and 周期任务 (push_schedules).
- The key is read from the config's key_file and appears in no log line and no record.

Rule 1 (AGENTS.md): no lock is held across a request; records are read, not locked."""
from __future__ import annotations

import collections
import contextlib
import functools
import hashlib
import itertools
import json
import random
import threading
import time
from pathlib import Path

from covey.app import card_lanes, topic_links
from covey.app.panels import schedules, self_upgrade, usage_report
from covey.app.web import web_files, web_images, web_ledger, web_memory, web_pairing, web_plugins, web_quota, web_switch, web_turns
from covey.app.web.web_browser import WebBrowser
from covey.app.web.web_collect import Collector, Shared, topic_view
from covey.app.web.web_ops import TOKEN, Ops
from covey.app.web.web_push_client import Client, SmoothPacer, WebError
from covey.app.turns import worker_failover
from covey.cards.settings_rows import WORKER_BACKUP_RESTORE
from covey.core import (avatars, board_read, file_cache, model_names, night_auto_advance, notes, projects, spaces, store, topic_gist,
                        topic_pins, web_sync)
from covey.core.butler import butler_topic_id
from covey.core.jobs import topic_job_records
from covey.core.topics import topic_file, topic_files
from covey.core.loops import Stuck, Worker
from covey.core.state import epoch_seconds, read_object, write_json

FULL_SECONDS = web_sync.FULL_SECONDS  # A full pass starts this long after the last one ended (its own thread reads it a slice a step).
DETAIL_SECONDS = 300.0  # 用量明细 is pushed at most this often (push_usage_detail): the biggest item, read from every job record.
# 历史话题目录 (push_archive, data contract v68): the newest ARCHIVE_MOST of the topics a pass left off the page, some 150 bytes each.
ARCHIVE_MOST = 3000
ARCHIVE_ESSENCE_CHARS = 80
# 编号总账 (push_ledger, data contract v98): counted again when a pass ends, at most this often (the first count of a process reads
# every topic.json, some 5 s for two thousand on the network disk; later ones only the topics made since).
LEDGER_SECONDS = 600.0
# 群里的话题 (data contract v61, ``group_scope``): the groups shown and their views are read again at most this often; a group's name is
# asked of Feishu again after GROUP_NAME_SECONDS, its members (the names of who started its topics) at most that often, and a lookup
# that failed is tried again after GROUP_RETRY_SECONDS. All of it in a short thread of its own (web-groups, ``refresh_groups``).
GROUP_SCOPE_SECONDS, GROUP_NAME_SECONDS, GROUP_RETRY_SECONDS = 30.0, 86400.0, 3600.0
SENT_FILE = "sent.json"  # <state>/web/: what the page took (key -> rev), so a restart sends only what changed since.
SENT_SAVE_SECONDS = 30.0  # It is written at most this often, and when a pass ends.
SENT_KEEP_SECONDS = 86400.0  # Once a day ``sent`` starts empty again, so everything goes once (a page whose database was emptied fills again).
VER_KEEP_SECONDS = 600.0  # Inactive sent_ver / whose_ver entries stay this long before pruning (outlives any hung read).
VER_MAX_ENTRIES = 50000  # Soft upper bound on inactive sent_ver / whose_ver entries kept in memory.
MAX_BACKOFF = 30
STUCK_SECONDS = 60  # A step with no progress in this long is left behind (an NFS read can hold its thread for good); the next runs in a new thread.
# The quick look's own limit: what runs, asks or just ended waits no longer than this for a read stuck on the network disk
# (2026-11-23 T673: an open of a running topic's topic.json held its thread over 2 minutes while other processes read the file in 5 ms).
HOT_STUCK_SECONDS = 15
HOT_WAIT = 5.0  # Seconds a quick look waits for a store's lock (core/store.py bounded) before it gives its step up: another thread's scan may be stuck.
HOT_GAP = 0.25  # The least time between two quick looks, however often this process writes a record.
STREAM_WAKE_GAP = 1.2  # Minimum interval between stream-only (traces/checkpoints) quick-look wakes.
PASS_PAUSE = 1.0  # Seconds between two steps of a pass (each a slice of PASS_SLICE topics), and between two checks whether one is due.
# While the page's server says tabs of an older build are open, <state>/web/peer.json is written again at most this often
# (note_peer): core/delivery_pipeline.py counts them for STALE_TAB_SECONDS after the last time it was said.
PEER_SECONDS = 60.0
UPGRADE_PAUSE = 60.0  # Seconds between two looks of the web-upgrade thread whether a check of a newer version is due (app/panels/self_upgrade.py due).
BUSY_EVERY = 60  # A quick look given up for a busy store is logged the first time, then every this many.
MAX_LEFT = 3  # Left-behind steps still stuck: with this many no new thread is started until one of them ends, or LEFT_WAIT has passed.
LEFT_WAIT = 300  # Seconds waited at MAX_LEFT; then the next step runs in a new thread anyway (an open stuck for good must not stop the push).
# A step left behind while an older one is still stuck is not followed by a new thread at once: two stuck at a time says every read
# is slow (a host at full load, a lock another thread holds), not that one open hung, and a third thread only adds to what they
# wait for (2026-12-09: from 17:25 to 17:37 web-push piled MAX_LEFT left-behind threads every minute on a full host and the page
# stood still). The next step waits for one of them to end, PILE_WAIT seconds the first time, doubled each time it happens again
# before a step ends well, LEFT_WAIT at most, and goes on in a new thread as soon as one ends (looked at every PILE_POLL seconds)
# or the wait is over: what changed meanwhile is read by that step, the quick looks' hot topics carried over (start_over_hot).
PILE_WAIT, PILE_POLL = 15.0, 1.0
IMAGES_WAIT = 300  # Seconds images are held back after the page did not take one (push_images).
CENTER_WAIT, CENTER_WAIT_MAX = 60.0, 1800.0  # The memory center's keys after a refused post: tried again this long after, doubled each time.
# After the page's change was pushed (a quick build, before its ack) the pass builds it all again no sooner than this: the page's
# next change within the undo bar's 5 s (an undo) does not find a full build holding the lock (T870 Wave 3.5).
CENTER_REST = 20.0
HELD_LOG_SECONDS = 60.0  # A push that finds its lock held says so at most this often an item (WebSync.lock_held).
CENTER_LOCK_WAIT = 5.0  # A push before the page's ack waits this long for a build the pass is making, then goes without.
# The settings pushed before a 设置 op's ack wait this long for the other thread's push, then go without (T970: a page that saw done
# before the new settings drew the old value again until the next push).
SETTINGS_LOCK_WAIT = 3.0
PLUGINS_LOCK_WAIT = 3.0
INBOX_WAIT = 8  # Seconds a page that knows ``wait`` holds an empty /sync/inbox (it answers ``waited``); within the client's TIMEOUT.
# Seconds an inbox step waits for the operations it handed to their lanes before it asks again: none (2026-12-01 T1083, K6: it named
# them in ``skip`` and asks again at once; up to 5 s here held every next click behind a slow one). A test sets it to read an outcome.
OP_WAIT = 0.0
# A page that hands out again an operation still being done here (one that does not know ``skip``) is asked again after this, doubled
# while it goes on, INBOX_BACKOFF_MOST at most: not at once (that would ask without a pause), not poll_seconds behind the next click.
INBOX_BACKOFF, INBOX_BACKOFF_MOST = 0.2, 1.0
# K5: whether the page writes the items an ack carries is learned from its answer (core/web_sync.py ack_took); one that did not is
# asked again (a copy rides on an ack, the items go by /sync/upsert as before) this long after.
ACK_PROBE_SECONDS = 600.0
ACK_RETRY_WAIT = 0.25  # Short backoff before one immediate retry of a transient POST /sync/ack failure.
ACK_429_RETRY_WAIT = 1.6  # Wait for gateway cooldown before retrying a rate-limited POST /sync/ack.
SYNC_429_RETRY_WAIT = 1.6  # Default wait before one lightweight retry on HTTP 429 for sync push, plugins, and inbox calls.
PUSH_RETRY_MIN_WAIT = 0.2  # Minimum jittered wait (s) before one fast retry of an idempotent POST /sync/upsert.
PUSH_RETRY_MAX_WAIT = 0.6  # Maximum jittered wait (s) before one fast retry of an idempotent POST /sync/upsert.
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
PUSH_TRANSIENT_LOG_LABELS = frozenset({"push", "pass", "touch", "reread"})
USER_VISIBLE_FAILURES = 3  # Consecutive push-loop failures before emitting an explicit failed log line.
TRANSIENT_LOG_SECONDS = 300.0  # Aggregation window (s) for transient push retry/failure summary logs.
PLUGIN_ACK_MIN_GAP = 0.14  # Space plugin_op acks retried after a 429 on remote HTTPS pages so they do not hit the gateway together.
STEPS_ACK_413_FIRST_BYTES = 400_000  # First shrunk payload budget on HTTP 413 for steps_fetch ack.
STEPS_ACK_413_FLOOR_BYTES = 24_576  # Tight 24 KiB floor before falling back to a clean failed ack on HTTP 413.
# Consecutive late-replay ack failures allowed for one steps_fetch before settling it with a data-less failed ack.
LATE_STEPS_MAX_RETRIES = 3
PACE_SECONDS = 60.0  # A quick look's, a touch's and a reread's step times are logged once this often (Pace).
# 换线程重读 (web-reread, ``reread_once``): a topic a look left out because its read hangs on the network disk is read again in a thread
# of its own, so a running topic does not stand still on the page for the minutes such a read can last (2026-11-26 T837: T732 from 18:17:05
# to 18:20:43). Bounded so that it cannot pile threads up or hold the other threads: one reread at a time; REREAD_AFTER seconds after the
# topic was left out; then every REREAD_GAP while the quick look would look at it (it runs, asks, just ended, the page acted on it) and once
# more when it stops being so; a topic whose reread hung too waits REREAD_BACKOFF, doubled each time up to REREAD_BACKOFF_MAX, and is not
# read again while that reread lives; with REREAD_MAX_LEFT rereads still stuck none is started.
REREAD_PAUSE = 1.0
REREAD_AFTER = 5.0
REREAD_GAP = 10.0
REREAD_BACKOFF = 60.0
REREAD_BACKOFF_MAX = 600.0
REREAD_MAX_LEFT = 2
PACED = ("push",)  # The loops whose step times are logged by loop(); a touch logs its own (from its wake, not its wait).
# The operations whose pushes go before their ack (WebSync.before_ack), and those whose topic item is put right with it (patch_topic).
BEFORE_ACK = ("settings", "launch", "tidy_decide", "memory_edit", "upgrade", "quota_refresh", "schedule_save", "schedule_remove")
PATCHES = ("seen", "dismiss", "end", "topic_pin", "topic_rename", "topic_move", "revisit_cancel", "bg_stop", "owner_send_act", "switch", "queue_edit", "recover", "stop")
# Metadata-only topic operations: patched from topic.json + small metadata files without rebuilding turns.
LIGHT_TOPIC_PATCHES = frozenset({"topic_pin", "seen", "topic_rename", "switch", "dismiss"})
# Operations on a topic's tasks that wait for the topic's answer before them to queue its new turn (``do_op``): that turn
# is queued after the answer's ack, beside the topic's lane, and a stop or a switch is about it too.
AFTER_ANSWER = ("stop", "switch")
ANSWER_WAIT = 120  # Seconds they wait at most (a continuation waited 76 s on the network disk, 2026-12-11), then go on.
# The operations whose projects (app/web/web_ops.py ``_note_projects``) are put right with the ack (patch_projects).
PROJECT_PATCHES = ("topic_move", "project_rename", "project_avatar", "project_pin", "project_lane", "launch", "reopen", "project_stop", "project_finish")


class PersistentVerClock(web_sync.VerClock):
    """Monotonic version clock backed by a persisted high-water mark in ``sent.json`` so restarts or NTP clock
    step-backs never emit a smaller ``ver`` than what the page already accepted."""

    def __init__(self, floor_loader=None, clock=time.time) -> None:
        super().__init__(clock=clock)
        self._floor_loader = floor_loader
        self._floor_loaded = floor_loader is None

    def current(self) -> int:
        with self._lock:
            return self._last

    def raise_floor(self, ver: int) -> None:
        if isinstance(ver, bool) or not isinstance(ver, int) or ver <= 0:
            return
        with self._lock:
            if ver > self._last:
                self._last = ver

    def next(self, now=None) -> int:
        if not self._floor_loaded and self._floor_loader is not None:
            floor = self._floor_loader()
            if floor is not None:
                with self._lock:
                    if not self._floor_loaded:
                        if floor > self._last:
                            self._last = floor
                        self._floor_loaded = True
        return super().next(now=now)


class Pace:
    """How long the steps of a loop took, one line a minute: ``web sync push steps=N p50=…ms p90=…ms max=…ms`` (2026-11-25 T765:
    the quick look meant to run every second ran about every 3 s, and nothing said so)."""

    def __init__(self, log, every=PACE_SECONDS, clock=time.monotonic) -> None:
        self.log, self.every, self.clock = log, every, clock
        self.seconds, self.since = {}, {}

    def note(self, label, seconds) -> None:
        now = self.clock()
        self.seconds.setdefault(label, []).append(seconds)
        since = self.since.setdefault(label, now)
        if now - since >= self.every:
            got = sorted(self.seconds.pop(label))
            self.since[label] = now
            at = lambda share: got[min(len(got) - 1, int(len(got) * share))] * 1000  # noqa: E731
            self.log(f"web sync {label} steps={len(got)} p50={at(0.5):.0f}ms p90={at(0.9):.0f}ms max={got[-1] * 1000:.0f}ms")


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
        with self.lock:
            now = self.clock()
            if self.since is None:
                self.since = now
            setattr(self, field, getattr(self, field) + 1)
            reasons[self.reason_of(exc)] += 1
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


PLUGIN_LANE_CONCURRENCY = {
    "plugin-read": 4,
    # As many pictures at once as the page asks for (4): with 2, the fifth cold picture of a chat waited two whole fetches. Their
    # uploads take a share of the gateway's tokens of their own (web_push_client.Client.media), not the reads'.
    "plugin-media": 4,
    "plugin-avatar": 2,
    # Two quiet refreshes at once: an open chat's incremental pull does not wait behind the chat list's (each is a few ms in the
    # plugin; one lane made the second wait the whole round trip of the first).
    "plugin-poll": 2,
    # The chat area's AI summaries and reply drafts (im_assist): a model's answer takes seconds to a minute, two at once, behind
    # nothing else and nothing behind them.
    "im-assist": 2,
}


class OpLanes:
    """The page's operations in order within a single-worker lane (a topic, a project, the chat, plugin writes) and side by
    side across lanes; read-only plugin lanes may allow bounded parallel workers via ``concurrency``. Threads exit once a
    lane's queue drains. ``put`` gives the Event set once that work has run."""

    def __init__(self, log, concurrency=None) -> None:
        self.log = log
        self.lock = threading.Lock()
        self.lanes = {}  # lane -> deque of (work, done)
        self.active = {}  # lane -> number of running worker threads
        self.concurrency = dict(concurrency or {})
        self.count = itertools.count(1)

    def put(self, lane, work) -> threading.Event:
        done = threading.Event()
        with self.lock:
            items = self.lanes.get(lane)
            if items is None:
                items = self.lanes[lane] = collections.deque()
            items.append((work, done))
            limit = max(1, int(self.concurrency.get(lane, 1)))
            running = self.active.get(lane, 0)
            start = running < limit
            if start:
                self.active[lane] = running + 1
        if start:
            threading.Thread(target=self.drain, args=(lane,), name=f"web-op-{next(self.count)}", daemon=True).start()
        return done

    def drain(self, lane) -> None:
        while True:
            with self.lock:
                items = self.lanes.get(lane)
                if not items:
                    left = self.active.get(lane, 1) - 1
                    if left <= 0:
                        self.active.pop(lane, None)
                        self.lanes.pop(lane, None)
                    else:
                        self.active[lane] = left
                    return
                work, done = items.popleft()
            try:
                work()
            except Exception as exc:  # noqa: BLE001 - one operation must not end its lane
                self.log(f"web op lane error: {type(exc).__name__}")
            finally:
                done.set()


class AckBundle:
    """What one operation's pushes before its ack hand the page (K5, core/web_sync.py ``ack_fits``): ``mode`` "ack" (the page writes
    what an ack carries: the items ride on it alone) or "probe" (not known: the items go by /sync/upsert as before and a copy rides on
    the ack, whose answer says whether the page wrote it). Out-of-order protection relies on each item's monotonic ``ver``."""

    def __init__(self, mode) -> None:
        self.mode, self.items = mode, []

    def take(self, items) -> bool:
        """Whether ``items`` ride on the ack (within the bounds); in mode "ack" they ride on it alone (the caller sends nothing)."""
        items = list(items)
        if not items or not web_sync.ack_fits(self.items + items):
            return False
        self.items += items
        return True


class WebSync:
    """The feature object (``threads()``). ``runtime``: app/runtime.py Runtime; ``env``: app/butler/butler_env.py ButlerEnv; ``hear``: app/unified.py
    web_message, how the owner's words to the butler get in (None: none can); ``login``: app/web/web_login.py WebLogin, which the ``login`` operation hands its card to (None: it is ``failed``)."""
    name = "web-sync"

    def __init__(self, runtime, env, hear=None, login=None) -> None:
        self.runtime, self.env = runtime, env
        # The data contract version the page last said in an answer (core/web_sync.py contract_of); None: none yet, or an older page.
        self.page_contract, self.contract_lock = None, threading.Lock()
        # What the page's server last said of its page's version (core/web_sync.py peer_of) as written to <state>/web/peer.json,
        # when, and when it last said tabs of an older build were open (``note_peer``).
        self.peer_said, self.peer_written, self.peer_stale_at, self.peer_lock = None, 0.0, 0.0, threading.Lock()
        self.peer_record, self.peer_writing = None, False  # The newest record to write, and whether its writer runs.
        # 群里的话题 (``group_scope``): (monotonic time, the scope) as last read; chat_id -> (monotonic time of its last name lookup, of its
        # last member listing); the web-groups thread while one runs (``refresh_groups``).
        self.scope_read, self.group_tried, self.group_thread = None, {}, None
        self.group_named = {}  # chat_id -> when Feishu last gave its name (its record's ``title_at``), as ``group_scope`` last read it.
        # The groups shown changed since the last pass began (``group_scope``): the next one starts once none is under way, so the groups'
        # topics that are not hot reach the page in seconds, not FULL_SECONDS later.
        self.scope_moved = False
        # Whether the page answered once since this process began (``heard_answer``): till then which groups it shows is not known.
        self.page_answered = False
        self.client = Client(heard=self.heard_answer)
        self.ver_clock = PersistentVerClock(floor_loader=self.read_persisted_max_ver)
        self.shared = Shared()  # The caches and what the page has, shared by the two collectors and kept by a new one (start_over).
        # Bind per-topic/project read sequence directly to VerClock so every build in Collector stamps its monotonic ver at disk-read start,
        # and hot_prints cache hits preserve their original read-time ver without modifying web_collect.py.
        self.shared.next_seq = self.ver_clock.next
        self.images = None  # web_images.WebImages, made once the state directory is known (images_ready)
        self.collector = Collector(env, None, runtime.log, shared=self.shared)  # The quick looks' (push_hot).
        self.passer = Collector(env, None, runtime.log, shared=self.shared)  # The pass's (pass_once).
        # What the page just acted on, built and pushed in a thread of its own (touch_once) instead of waiting for the quick look: that one
        # builds every running topic, about 3 s a look on the dev machine and now and then a minute on a stuck read (2026-11-25 T765).
        self.toucher = Collector(env, None, runtime.log, shared=self.shared)
        self.touch_due, self.touch_lock, self.touch_event = set(), threading.Lock(), threading.Event()
        # The question records this process wrote since the last touch (``heard``: a question answered on its Feishu card, asked,
        # closed): the touch reads whose topic each is and builds it, whatever the quick look is doing (``asked_topics``).
        self.asked_due = set()
        # topic -> the thread of a touch's read stuck on it (start_over_touch): touches leave that topic to the quick look while the thread
        # lives (one stuck in a quick look or the pass a touch reads again: Collector.collect_touched); and touches given up in a row
        # because a store was busy, logged as the quick look's are.
        self.touch_hung, self.touch_busy = {}, 0
        # web-reread (reread_once): its collector, each stuck topic's reread state (``rereads``: topic -> left, next, at, hot, hangs, reads), the threads of rereads that hung (topic ->
        # thread), whether it holds back at REREAD_MAX_LEFT, rereads given up in a row for a busy store; and when each topic was left out
        # first and by whom (leave_out), for the line that says when its stuck read came back.
        self.rereader = Collector(env, None, runtime.log, shared=self.shared)
        self.rereads, self.reread_hung, self.reread_capped, self.reread_busy = {}, {}, False, 0
        self.stuck_since, self.stuck_lock = {}, threading.Lock()
        self.images_ready()
        self.ops = Ops(env, hear, fetch=self.fetch_plugin_upload, login=login)
        self.ops.on_touch = self._touch_topic
        # A check the page asked for ended: what it found goes up now.
        self.ops.checked = lambda: self.push_upgrade(full=True, wait=SETTINGS_LOCK_WAIT)
        self.ops.quota_pushed = lambda: self.push_quota(full=True, wait=SETTINGS_LOCK_WAIT)  # 刷新: each side as it ends.
        self.ops.plugins_changed = lambda: self.push_plugins(force=True, wait=PLUGINS_LOCK_WAIT)  # Async plugin op update.
        self.ops.image_put = self.put_plugin_image
        self.ops.image_put_batch = self.put_plugin_images
        self.ops.image_put_files = self.put_plugin_image_files
        self.ops.image_known = self.known_plugin_images
        self.ops.image_note = self.note_plugin_images
        self.ops.image_forget = self.forget_plugin_image
        self.ops.file_put = self.put_plugin_file
        self.browser = WebBrowser(self)  # 网页签 (v93): the item ``browser``, 看进度's frames and ``browser_op``.
        self.ops.browser = self.browser
        self.ops.shown = self.shown_groups  # 群里的话题 (v61): loaded on demand so early inbox ops do not race the first push.
        self.ops.groups_changed = lambda: setattr(self, "scope_read", None)  # A group's 不管了: its record is read again at once.
        self.ops.steps_max_bytes = lambda: min(web_turns.FULL_STEPS_BYTES, max(400_000, self.client.batch_bytes() - 100_000))
        self.sent = {}  # (type, key) -> the rev pushed last.
        self.sent_ver = {}  # (type, key) -> highest monotonic ver recorded for sent/deleted items.
        self.sent_ver_at = {}  # (type, key) -> monotonic timestamp of last sent_ver update (for idle pruning).
        self.whose_ver = {}  # whose (topic id / "project:<id>" / "collab:<id>") -> highest ver read alive.
        self.whose_ver_at = {}  # whose -> monotonic timestamp of last whose_ver update (for idle pruning).
        self.inflight_revs = {}  # (type, key) -> Counter({rev: count}) currently posted in flight (guards A-B-A dedup).
        # (type, key) -> (item, whose, ver): what a pass read and the page has not got, newest ver per key; sent a batch a quick look.
        self.backlog, self.backlog_lock = {}, threading.Lock()
        self.sent_load_lock = threading.Lock()
        self.deletions = []  # [(del_ver, [{type, key}])] of the passes that ended, for the next quick look to send.
        self.pass_ver = 0  # Monotonic ver captured when the current full pass began (used for pass-end deletions).
        self.pass_ended = False  # A pass ended since the last quick look: that one posts, an empty batch too, so 最后同步 moves on.
        self.wake = threading.Event()  # Set when this process wrote a job or a question (core/store.py listen) or the page acted: look now.
        self._last_stream_wake = 0.0
        self._stream_wake_lock = threading.Lock()
        self.busy = 0  # Quick looks given up in a row because a store was busy.
        # A push that found its lock held and went away (``lock_held``): name -> when (wall clock), until its next turn gives the item a
        # full push (``catch_up``); name -> when its line was last logged (monotonic), at most one a minute an item.
        self.held, self.held_logged = {}, {}
        self.sent_loaded, self.sent_saved, self.sent_changed = False, 0.0, False  # <state>/web/sent.json (load_sent, save_sent).
        self.sent_since = None  # When ``sent`` last started empty (wall clock).
        self.last_full = 0.0
        self.settings_due, self.settings_stamps = True, None  # The 设置 item: built on a full look, after the page changed one, or when its files did.
        self.settings_lock = threading.Lock()  # push_settings runs in both threads.
        self.settings_failed, self.settings_build_failed = 0, 0
        self.tidy_stamps, self.tidy_lock, self.tidy_failed = None, threading.Lock(), 0  # The 整理专项 item (push_tidy).
        self.memory_stamps, self.memory_lock, self.memory_failed = None, threading.Lock(), 0  # The 记忆 item (push_memory).
        # The memory center's keys (push_memory_center, data contract v43): the sentinel last built at, when (monotonic), failures in a
        # row and no try before (monotonic) while the page refuses them; the builder, made once the state directory is known.
        self.center_stamps, self.center_built, self.center_lock, self.center_failed = None, None, threading.Lock(), 0
        self.center_wait, self.memory_center = 0.0, None
        self.center_rest, self.center_broken = 0.0, 0  # No full build before (monotonic); builds that raised in a row.
        self.upgrade_stamps, self.upgrade_lock, self.upgrade_failed = None, threading.Lock(), 0  # The 版本与更新 item (push_upgrade).
        self.quota_stamps, self.quota_lock, self.quota_failed = None, threading.Lock(), 0  # The 账号与额度 item (push_quota).
        self.detail_at, self.detail_lock, self.detail_failed = 0.0, threading.Lock(), 0  # The 用量明细 item (push_usage_detail).
        self.schedules_stamps, self.schedules_lock, self.schedules_failed = None, threading.Lock(), 0  # The 周期任务 item (push_schedules).
        self.report_stamp, self.report_lock, self.report_failed = None, threading.Lock(), 0  # The 用量战报 item (push_report).
        self.plugins_stamps, self.plugins_lock, self.plugins_failed, self.plugins_wait = None, threading.Lock(), 0, 0.0
        self.plugins_building = 0  # Active plugin snapshot builds outside plugins_lock so background ticks coalesce cleanly.
        # The 历史话题目录 item (push_archive): snapshot last pushed, pass version counters, failures in a row, cached topic rows.
        self.archive_stamp, self.archive_failed, self.archive_rows = None, 0, {}
        self.archive_snapshot = None
        self.archive_gen, self.archive_pushed_gen = 1, 0
        # The 编号总账 item (push_ledger): when it was counted last, whether a pass's end made a count due, the topics' facts read
        # so far (web_ledger.read_facts).
        self.ledger_at, self.ledger_due, self.ledger_facts = None, False, {}
        # When every topic folder last counted as pushed for the pass that started then (pass_once): None until this process's first pass.
        self.swept_at = None
        # The 主目录的文件 item (push_home_files, v52): what it was built from, its lock, failures in a row, a thread of the pass's under way.
        self.home_files_stamps, self.home_files_lock, self.home_files_failed = None, threading.Lock(), 0
        self.home_files_running, self.home_warmed = False, False
        self.asks_failed, self.asks_tried, self.asks_full = 0, None, False  # The 要你处理 item (push_asks): failures in a row, the rev tried last, a pass began.
        self.ledger = None
        self.op_lanes = OpLanes(runtime.log, PLUGIN_LANE_CONCURRENCY)  # The page's operations (inbox_once, do_op).
        self.inflight, self.inflight_lock = {}, threading.Lock()  # op_id -> monotonic time it was handed to its lane, until it is acknowledged.
        self.inflight_seq = {}  # op_id -> its seq while it is in ``inflight``: named in the next /sync/inbox's ``skip`` (K6).
        self.inbox_waited = False  # The page held the last /sync/inbox (it knows ``wait``): the next one goes at once.
        self.inbox_busy = 0  # Asks in a row the page answered with an operation still being done here (``inbox_pause``).
        self.inbox_ack_failed = 0  # Rounds in a row where late or late_steps acks could not be delivered (``inbox_pause``).
        self.inbox_skips = None  # Whether the page said it takes ``skip`` (``skipping``, K6) the last time one was named; None: not asked yet.
        # K5: whether the page writes the items an ack carries (None: not known yet; core/web_sync.py ack_took), and when one that did
        # not is asked again (monotonic); the bundle of the operation this thread is doing (``bundling``).
        self.ack_items, self.ack_probe_at, self.bundle_local = None, 0.0, threading.local()
        self.plugin_ack_pacer = SmoothPacer(PLUGIN_ACK_MIN_GAP)
        self.topic_items = {}  # topic id -> the topic item last posted (its ``sent`` rev): what ``patch_topic`` changes a field of.
        self.touch_marks = {}  # topic id -> (kind, seq, monotonic time) of the operation whose touch is due: its touch logs how long it took.
        # topic id -> (kind, seq, monotonic time it was done, seconds its follow-ups took): the touch after them logs ``next=``.
        self.next_marks = {}
        # lane -> Event set once the answer handed to its ``beside:`` lane has queued its new turn (AFTER_ANSWER), under inflight_lock.
        self.answer_follow_ups = {}
        self.pace = Pace(runtime.log)  # The quick looks' and the touches' step times, logged once a minute.
        self.transient_log = TransientLog(runtime.log)  # Aggregated summary for transient push retries & suppressed short failures.
        self.down = {}  # thread name -> failures in a row.
        self.down_logged = {}  # thread name -> whether the active failure streak logged an explicit failed line.
        self.health_lock = threading.Lock()
        self.loop_health = {}  # thread name -> {failures, failing_since, last_error, last_error_at, last_ok_at}.
        self.images_wait, self.images_down = 0.0, 0  # push_images: no sending before this time; failures in a row.

    @property
    def stuck(self) -> dict:
        return self.shared.stuck

    def _publish_health(self) -> None:
        """Under ``health_lock``: expose bounded per-loop web sync health to the Bridge health snapshot."""
        with self.contract_lock:
            contract = self.page_contract
        self.runtime.web_sync_health = {
            "enabled": True,
            "contract": contract,
            "loops": {name: dict(state) for name, state in sorted(self.loop_health.items())},
        }

    def note_loop_ok(self, label: str, now: float | None = None) -> None:
        at = time.time() if now is None else float(now)
        with self.health_lock:
            self.loop_health[label] = {
                "failures": 0,
                "failing_since": None,
                "last_error": "",
                "last_error_at": None,
                "last_ok_at": at,
            }
            self._publish_health()

    def note_loop_error(self, label: str, failed: int, exc: Exception, now: float | None = None) -> None:
        at = time.time() if now is None else float(now)
        detail = self.why(exc)
        err = f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
        with self.health_lock:
            prev = self.loop_health.get(label) or {}
            prev_since = prev.get("failing_since") if prev.get("failures") else None
            since = float(prev_since) if isinstance(prev_since, (int, float)) and not isinstance(prev_since, bool) else at
            self.loop_health[label] = {
                "failures": int(failed),
                "failing_since": since,
                "last_error": err,
                "last_error_at": at,
                "last_ok_at": prev.get("last_ok_at"),
            }
            self._publish_health()

    def threads(self):
        if not web_sync.enabled():
            return ()
        with self.health_lock:
            self._publish_health()
        self.warm_home()
        upgrader = self.ops.self_upgrade
        # 版本与更新 (v39): its own thread, only with an upgrader set up (a check fetches two repositories, up to STATUS_SECONDS).
        upgrading = (("web-upgrade", lambda ctx: self.loop("upgrade", self.upgrade_once, lambda: UPGRADE_PAUSE,
                                                           stuck=self_upgrade.STATUS_SECONDS + 60)),) \
            if upgrader is not None and upgrader.on() else ()
        return upgrading + (("web-push", lambda ctx: self.run_push()),
                ("web-pass", lambda ctx: self.loop("pass", file_cache.scoped(self.pass_once, keep=False), lambda: PASS_PAUSE, self.start_over_pass,
                                                   lambda: self.passer.moved, where=lambda: self.passer.doing)),
                ("web-inbox", lambda ctx: self.loop("inbox", self.inbox_once, self.inbox_pause, again=True)),
                ("web-touch", lambda ctx: self.loop("touch", file_cache.scoped(self.touch_once), lambda: 0, self.start_over_touch, lambda: self.toucher.moved,
                                                    stuck=HOT_STUCK_SECONDS, where=lambda: self.toucher.doing)),
                ("web-reread", lambda ctx: self.loop("reread", file_cache.scoped(self.reread_once), lambda: REREAD_PAUSE, self.start_over_reread,
                                                     lambda: self.rereader.moved, stuck=HOT_STUCK_SECONDS, where=lambda: self.rereader.doing)),
                ("web-browser", lambda ctx: self.browser.run()))

    def warm_home(self) -> None:
        """The 设置 item's home block built once in the background as the Bridge starts (app/web/web_settings.py ``warm``): the home
        is on the network disk, and a part never built holds the first push before a setting's ack PART_SECONDS. Once a process."""
        if self.home_warmed or getattr(self.env, "settings", None) is None:
            return
        self.home_warmed = True
        threading.Thread(target=self.ops.web_settings.warm, name="web-home-warm", daemon=True).start()

    def inbox_pause(self) -> float:
        """Seconds between two asks of the inbox: exponential backoff (2, 4 ... MAX_BACKOFF) after a round whose late
        acks could not be delivered; none after one the page held (it waits for the next operation itself); a short
        backoff (INBOX_BACKOFF, doubled up to INBOX_BACKOFF_MOST) while a page that does not know ``skip`` hands out
        again an operation still being done here; else poll_seconds (a page that does not hold the request)."""
        if self.inbox_ack_failed:
            return min(MAX_BACKOFF, 2 ** min(self.inbox_ack_failed, 5))
        if self.inbox_waited:
            return 0
        if self.inbox_busy:
            return min(INBOX_BACKOFF_MOST, INBOX_BACKOFF * 2 ** (self.inbox_busy - 1))
        return self.client.known("poll_seconds", web_sync.POLL_SECONDS)

    def run_push(self) -> None:
        """The quick looks' thread: every push_seconds, and at once (HOT_GAP apart at most) when this process wrote a job or a question."""
        store.listen(self.heard)
        try:
            self.loop("push", file_cache.scoped(self.push_hot), lambda: self.client.known("push_seconds", web_sync.PUSH_SECONDS), self.start_over_hot,
                      lambda: self.collector.moved, stuck=HOT_STUCK_SECONDS, wake=self.wake, where=lambda: self.collector.doing)
        finally:
            store.unlisten(self.heard)
            self.transient_log.flush(force=True)
            if self.sent_changed and self.env.state_dir:
                self.save_sent()

    def heard(self, folder, name) -> None:
        """core/store.py listen: wake push_hot at once on job/question transitions, while throttling high-frequency
        stream writes (traces/checkpoints) to STREAM_WAKE_GAP so running turns do not pin push_hot at 4 Hz."""
        if folder in ("jobs", "questions"):
            self.wake.set()
        elif folder in ("traces", "checkpoints"):
            now_mono = time.monotonic()
            with self._stream_wake_lock:
                if now_mono - self._last_stream_wake >= STREAM_WAKE_GAP:
                    self._last_stream_wake = now_mono
                    self.wake.set()
        if folder == "questions" and name.endswith(".json"):
            with self.touch_lock:
                self.asked_due.add(name[:-len(".json")])
            self.touch_event.set()

    def loop(self, label, step, seconds, reset=None, moved=None, again=False, stuck=None, wake=None, where=None) -> None:
        """``step`` every ``seconds()``, in a Worker; a failure is logged (the first, then every tenth) and waited out 2, 4 ... MAX_BACKOFF
        seconds. A step with no progress in ``stuck`` seconds (STUCK_SECONDS without; ``moved()``: the monotonic time of its last; without
        it, the step's start) is logged and left behind: ``reset()`` drops what it was building and the next step runs in a new Worker
        (none while MAX_LEFT left-behind ones are still stuck, and with an older one still stuck not before one of them ends or a
        growing wait is over: PILE_WAIT). With ``again``, a step that returned something (the inbox's new operations)
        is followed by the next at once: the page's next click is waiting. With ``wake`` (an Event), setting it ends the wait between two
        steps that went well early, HOT_GAP after the last at the least. ``where()``: what a step left behind was at, for its log line,
        which also has the stuck thread's stack and, on Linux, its wchan and kernel stack (core/loops.py Stuck ``trace``)."""
        limit = STUCK_SECONDS if stuck is None else stuck
        worker, left, piles = Worker(f"web-{label}-step"), [], 0
        while not self.runtime.shutdown.is_set():
            backing = False
            try:
                began = time.monotonic()
                got = worker.call(step, limit, moved)
                if label in PACED:
                    self.pace.note(label, time.monotonic() - began)
                if self.down.pop(label, 0):
                    if self.down_logged.pop(label, False):
                        self.runtime.log(f"web sync {label} recovered")
                else:
                    self.down_logged.pop(label, None)
                if label in PUSH_TRANSIENT_LOG_LABELS:
                    self.transient_log.flush()
                self.note_loop_ok(label)
                piles = 0
                wait = 0 if again and got else seconds()
            except Stuck as stuck:
                left = [each for each in (*left, worker) if each.thread.is_alive()]
                at = f", at: {where() or 'its end'}" if where is not None else ""
                thread = f"; thread {stuck.trace}" if stuck.trace else ""  # Its stack, and the kernel's wchan on Linux.
                self.runtime.log(f"web sync {label} stuck: a step has not moved in {limit} s{at}; left behind ({len(left)} so far){thread}")
                piles = piles + 1 if len(left) > 1 else 0
                capped = len(left) >= MAX_LEFT
                # Wait while this many are still stuck: at the cap, until one of them ends; on a pile, until only one is left.
                floor, hold = (MAX_LEFT, LEFT_WAIT) if capped else (2, min(LEFT_WAIT, PILE_WAIT * 2 ** (piles - 1)) if piles else 0)
                if piles and not capped:
                    self.runtime.log(f"web sync {label}: {len(left)} left-behind steps still stuck; the next waits up to {hold:.0f} s "
                                     "for one to end before it starts in a new thread")
                began = time.monotonic()
                while len(left) >= floor and (remaining := hold - (time.monotonic() - began)) > 0 \
                        and not self.runtime.shutdown.wait(min(PILE_POLL, remaining)):
                    left = [each for each in left if each.thread.is_alive()]
                if len(left) >= MAX_LEFT:
                    self.runtime.log(f"web sync {label}: {len(left)} left-behind steps still stuck after {hold:.0f} s; going on in a new thread")
                if reset is not None:
                    reset()
                worker, wait = Worker(f"web-{label}-step"), 0
            except Exception as exc:  # noqa: BLE001 - a failing page must not stop anything else
                failed = self.down[label] = self.down.get(label, 0) + 1
                self.note_loop_error(label, failed, exc)
                if label in PUSH_TRANSIENT_LOG_LABELS and is_transient_push_error(exc) and failed < USER_VISIBLE_FAILURES:
                    self.transient_log.note_suppressed(exc)
                elif not self.down_logged.get(label) or failed % 10 == 0:
                    self.down_logged[label] = True
                    self.runtime.log(f"web sync {label} failed ({failed}): {type(exc).__name__}: {self.why(exc)}")
                wait, backing = min(MAX_BACKOFF, 2 ** min(failed, 5)), True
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

    # -- push -----------------------------------------------------------------------------------------------------------

    def leave_out(self, old, label) -> None:
        """The topic ``old`` (a collector left behind) was reading when it got stuck is left out of every look while its thread lives,
        so the next look does not get stuck on it again (an NFS open of its topic.json that never returned, say). A touch reads such a
        topic all the same (Collector.collect_touched), and web-reread reads it again (reread_once): one stuck on it too is held with the
        threads stuck there before (Shared.hold), and the topic stays out until all of them have ended."""
        if old.at and old.thread is not None and old.thread.is_alive():
            self.shared.hold(old.at, old.thread)
            with self.stuck_lock:
                self.stuck_since.setdefault(old.at, (label, time.monotonic()))
            self.runtime.log(f"web sync {label} leaves topic {old.at[:12]} out while its read is stuck")

    def start_over_hot(self) -> None:
        """After a quick look was left behind: a new collector for the quick looks. The caches stay (``Shared``): nothing is read again
        that has not changed, and no pass starts for it. The left-behind look writes only to the old collector and sends nothing (one
        that comes back an hour late must not put a topic back to 在做 on the page)."""
        old = self.collector
        self.leave_out(old, "push")
        fresh = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
        fresh.hot, fresh.left, fresh.projects_due = set(old.hot), set(old.left), old.projects_due
        fresh.projects_left = set(old.projects_left)  # The projects still to be built again since a pass started.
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
        self.passer, self.last_full, self.pass_ver = fresh, 0.0, 0
        self.archive_gen += 1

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

    def push_hot(self, now=None) -> int:
        """One quick look (Collector.collect_hot) and one push: its items that changed, then a batch of what the pass read (the backlog,
        each an item not older than what the page has of its topic), then the deletions of a pass that ended (an empty batch when there
        is nothing else, so the page's 最后同步 moves on in a quiet minute), then 要你处理. How many items went out. A store whose lock
        another thread holds HOT_WAIT seconds (a scan stuck on the network disk) gives the step up: nothing is sent, the next look tries
        again. Raises WebError when the page did not take a batch (the batches before it count)."""
        chat = self.runtime.access.owner_space()
        if not chat or not self.env.state_dir:
            return 0
        if not self.sent_loaded:
            self.load_sent(now)
        self.images_ready()
        collector, sent = self.collector, self.sent
        now = time.time() if now is None else now
        ask_ver = self.ver_clock.next()
        self.shared.scope, self.shared.page_figures = self.group_scope(), self.page_says(web_sync.FIGURES_FROM)
        self.shared.page_ui = self.page_says(web_sync.UI_FROM)
        self.shared.page_canvas = self.page_says(web_sync.CANVAS_FROM)
        self.shared.page_canvas_native = self.page_says(web_sync.CANVAS_NATIVE_FROM)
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
        collector.mark("posting")
        # Keep avatar allocation outside the read-only Collector and finish its lock before any HTTP call.
        # Feishu and the web share this ledger, including collision handling and assignments already made.
        for each in items:
            if each["type"] == "project" and "avatar" not in each["data"]:
                name = avatars.lead_name(self.env.state_dir, chat, each["key"])
                if name:
                    each["data"]["avatar"] = name
                    each["rev"] = web_sync.rev(each["data"])
        try:
            return self.post_hot(collector, sent, ask_ver=ask_ver)
        finally:
            with self._stream_wake_lock:
                self._last_stream_wake = time.monotonic()

    def page_says(self, version) -> bool:
        """Whether the page said data contract ``version`` or a newer one (``page_contract``)."""
        with self.contract_lock:
            page = self.page_contract
        return page is not None and page >= version

    def group_scope(self) -> dict:
        """The groups whose topics go to the page (data contract v61): chat_id -> its view {key, space, name, open_url, names, left}
        (``key`` a short hash, never the chat id; ``names`` the starters' the group's record keeps, core/spaces.py note_group). Every
        group app/access.py web_groups lists, but none for a page that has not said contract GROUPS_FROM or newer (an older page
        would list them as the private chat's) or a config with ``"groups": false``. Read again at most every GROUP_SCOPE_SECONDS."""
        with self.contract_lock:
            page = self.page_contract
        access = getattr(self.runtime, "access", None)
        if (page is None or page < web_sync.GROUPS_FROM or not self.client.known("groups", True) or not self.env.state_dir
                or not hasattr(access, "web_groups")):
            self.scope_read = None
            return {}
        clock = time.monotonic()
        kept = self.scope_read
        if kept is not None and clock - kept[0] < GROUP_SCOPE_SECONDS:
            return kept[1]
        state = Path(self.env.state_dir)
        scope = {}
        for chat, space in access.web_groups().items():
            record = spaces.read_space(state, chat)
            names = record.get("names") if isinstance(record.get("names"), dict) else {}
            dismissed = record.get("dismissed") if isinstance(record.get("dismissed"), dict) else {}
            scope[chat] = {"key": "c_" + hashlib.sha256(chat.encode()).hexdigest()[:10], "space": space,
                           "name": str(record.get("title") or ""), "open_url": topic_links.chat_link(chat), "names": dict(names),
                           **({"left": True} if record.get("left") else {}), **({"dismissed": dict(dismissed)} if dismissed else {})}
            self.group_named[chat] = epoch_seconds(record.get("title_at"))
        if set(scope) != set(kept[1] if kept is not None else ()):
            self.scope_moved = True  # The groups shown changed: the next pass starts at once (pass_once), not FULL_SECONDS on.
        self.scope_read = (clock, scope)
        return scope

    def shown_groups(self) -> dict:
        """The groups shown on the page, loaded on demand once the page's contract is known."""
        if self.shared.scope:
            return self.shared.scope
        scope = self.group_scope()
        if scope:
            self.shared.scope = scope
        return scope

    def topic_chat(self, topic) -> str:
        """The chat ``topic`` belongs to among the owner's chat and ``shown_groups``."""
        chat = self.runtime.access.owner_space()
        shown = self.shown_groups()
        if not shown or not topic:
            return chat
        group = self.shared.chat_of.get(topic)
        if group in shown:
            return group
        if self.env.state_dir:
            found = str(read_object(topic_file(Path(self.env.state_dir), topic)).get("chat_id") or "")
            if found in shown:
                with self.shared.lock:
                    self.shared.chat_of[topic] = found
                return found
        return chat

    def groups_due(self, collector) -> None:
        """A full pass begins: the groups shown whose name is not known or a day old, or with a starter whose name is not known, are
        looked up in a short thread of its own (web-groups, ``refresh_groups``), one at a time, so a slow Feishu call holds up no
        step of the pass. Nothing without a group shown, while one runs, or for a group tried within GROUP_RETRY_SECONDS."""
        scope = dict(self.shared.scope)
        if not scope or (self.group_thread is not None and self.group_thread.is_alive()):
            return
        clock, now = time.monotonic(), time.time()
        with self.shared.lock:
            starters = {topic: who for topic, who in self.shared.starters.items() if who}
            where = dict(self.shared.chat_of)
        work = []
        for chat, view in scope.items():
            named_at = self.group_named.get(chat)
            tried = self.group_tried.get(chat, (-float("inf"), -float("inf")))
            name = (not view.get("name") or named_at is None or now - named_at >= GROUP_NAME_SECONDS) and clock - tried[0] >= GROUP_RETRY_SECONDS
            unknown = {who for topic, who in starters.items() if where.get(topic) == chat and who not in view.get("names", {})
                       and not collector.is_owner(who)}
            members = bool(unknown) and clock - tried[1] >= GROUP_NAME_SECONDS
            if name or members:
                work.append((chat, name, unknown if members else set()))
        if work:
            self.group_thread = threading.Thread(target=self.refresh_groups, args=(work,), name="web-groups", daemon=True)
            self.group_thread.start()

    def refresh_groups(self, work) -> None:
        """The web-groups thread: for each (chat, whether its name is asked, the starters whose names are wanted) of ``work``, Feishu's
        name of the group (app/access.py chat_info) and its members' (chat_members, which need im:chat.members:read), noted in the
        group's record (app/access.py note_group); the page's next look of the group reads them. Outside every lock; never raises."""
        access = self.runtime.access
        profile = getattr(self.env, "profile", None)
        for chat, name, wanted in work:
            clock = time.monotonic()
            tried = self.group_tried.get(chat, (-float("inf"), -float("inf")))
            try:
                if name:
                    tried = (clock, tried[1])
                    data = access.lookup(profile, chat)
                    title = str((data or {}).get("name") or "") if isinstance(data, dict) else ""
                    if title:
                        access.note_group(chat, title=title)
                if wanted:
                    tried = (tried[0], clock)
                    found = access.members(profile, chat)
                    names = {str(m.get("id")): str(m.get("name") or "") for m in found or () if isinstance(m, dict) and m.get("id") in wanted}
                    if names:
                        access.note_group(chat, names=names)
            except Exception as exc:  # noqa: BLE001 - the page shows the group unnamed; tried again later
                self.runtime.log(f"web sync group {chat[-8:]} not looked up: {type(exc).__name__}")
            self.group_tried[chat] = tried
        self.scope_read = None  # The next look reads the views again.

    def heard_answer(self, answer) -> None:
        """A /sync answer of the page: the data contract version it says (``contract``, core/web_sync.py contract_of) is logged once
        when first heard and again when it moves; an answer without one (a page from before the handshake) changes nothing.
        What it says of its page's version goes to ``note_peer``."""
        self.note_peer(answer)
        contract = web_sync.contract_of(answer)
        with self.contract_lock:
            same = contract is None or contract == self.page_contract
            if not same:
                self.page_contract = contract
        self.page_answered = True  # After the contract: a pass that sees it reads the groups the page shows (pass_once).
        if same:
            return
        # What the next look draws for it: no wait for the next pass's scope (figures and ui blocks, look_rev with them).
        self.shared.page_figures, self.shared.page_ui = self.page_says(web_sync.FIGURES_FROM), self.page_says(web_sync.UI_FROM)
        self.shared.page_canvas = self.page_says(web_sync.CANVAS_FROM)
        self.shared.page_canvas_native = self.page_says(web_sync.CANVAS_NATIVE_FROM)
        if self.page_says(web_sync.PLUGINS_FROM):
            self.plugins_stamps = None
        health_lock = getattr(self, "health_lock", None)
        if health_lock is not None:
            with health_lock:
                if self.loop_health or getattr(self.runtime, "web_sync_health", None):
                    self._publish_health()
        self.runtime.log(f"web contract: page reports v{contract} (this Bridge v{web_sync.CONTRACT_VERSION})")

    def note_peer(self, answer) -> None:
        """What the page's server said of the page it serves (core/web_sync.py peer_of: the commit it was built from, tabs of an
        older build still asking it), kept in <state>/web/peer.json for core/delivery_pipeline.py. Every /sync answer says it,
        a few a second: written only when it moved, and while tabs of an older build are open once PEER_SECONDS, on a thread
        of its own (a write on the network disk can stall; the sync does not wait for it)."""
        found = web_sync.peer_of(answer)
        if found is None:
            return
        state = getattr(self.env, "state_dir", None)
        if not state:
            return
        now = time.time()
        said = (found["web_rev"], found["web_build"], found["stale_tabs"], web_sync.contract_of(answer))
        with self.peer_lock:
            if said == self.peer_said and (not found["stale_tabs"] or now - self.peer_written < PEER_SECONDS):
                return
            self.peer_said, self.peer_written = said, now
            if found["stale_tabs"]:
                self.peer_stale_at = now
            self.peer_record = {**found, "contract": said[3] or 0, "heard_at": now, "stale_heard_at": self.peer_stale_at}
            if self.peer_writing:
                return  # The writer running writes this one after its own: one writer, the newest record last.
            self.peer_writing = True
        path = Path(state) / web_sync.FOLDER / web_sync.PEER

        def write():
            while True:
                with self.peer_lock:
                    record, self.peer_record = self.peer_record, None
                    if record is None:
                        self.peer_writing = False
                        return
                try:
                    write_json(path, record)
                except OSError as exc:
                    with self.peer_lock:
                        self.peer_said = None  # The next answer writes it again.
                    self.runtime.log(f"web peer not written: {type(exc).__name__}")
        threading.Thread(target=write, name="web-peer", daemon=True).start()

    def post_hot(self, collector, sent, ask_ver=0) -> int:
        """push_hot's posting: the look's fresh items, a batch of the backlog, the deletions, then 要你处理.
        Concurrent threads post freely without per-topic blocking; monotonic ``ver`` on each item guards out-of-order writes."""
        step = self.client.batch_bytes()  # What a quick look sends of the pass's items (the backlog) after its own: one batch.
        with self.backlog_lock:
            urgent = self.stamp_group_items(collector.groups)
            later, size = [], 0
            for name, entry in list(self.backlog.items()):
                each, whose, ver = entry
                if ((ver and (ver < self.whose_ver.get(whose, 0) or ver < self.sent_ver.get(name, 0)))
                        or (sent.get(name) == each["rev"] and not self.other_rev_inflight(name, each["rev"]))):
                    del self.backlog[name]  # A newer read went out, or the page has it already.
                    continue
                stamped = each if (not ver or each.get("ver") == ver) else {**each, "ver": ver}
                weight = web_sync.item_bytes(stamped)
                if later and size + weight > step:
                    break
                later.append(stamped)
                size += weight
            deletions, self.deletions = self.deletions, []
            ended, self.pass_ended = self.pass_ended, False
        count, posted, deleted = 0, False, []
        try:
            for batch in web_sync.batches(urgent + later, step):
                if collector is not self.collector:
                    return count  # Left behind (start_over) while it looked: what it read is old.
                count += self.post_batch(batch, collector)  # The first push of a big chat is many batches: each one taken is progress.
            if collector is not self.collector:
                return count
            deleted = self.post_deletions(deletions, ended and not count)
            posted = True
        finally:
            if not posted:  # Failed or left behind: the page took none of them, the next quick look sends the deletions.
                with self.backlog_lock:
                    self.deletions[:0] = deletions
                    self.pass_ended = self.pass_ended or ended
        if deleted or (ended and not count):
            gone = {each["key"] for each in deleted if each["type"] == "topic"}
            now_mono = time.monotonic()
            with self.backlog_lock:
                for each in deleted:
                    name = (each["type"], each["key"])
                    dv = each.get("ver") or 0
                    if not dv or dv >= self.sent_ver.get(name, 0):
                        sent.pop(name, None)
                        if each["type"] == "topic":
                            self.topic_items.pop(each["key"], None)
                        if dv > self.sent_ver.get(name, 0):
                            self.sent_ver[name] = dv
                            self.sent_ver_at[name] = now_mono
                            self.ver_clock.raise_floor(dv)
                if gone:
                    for name in [name for name in sent if name[0] == "turn" and name[1].split(":", 1)[0] in gone]:
                        sent.pop(name, None)
                for name, (each, whose, _ver) in list(self.backlog.items()):  # Nothing of a topic deleted goes after it.
                    if (whose in gone or name[1] in gone or str((each.get("data") or {}).get("topic_key") or "") in gone
                            or (name[0] == "turn" and name[1].split(":", 1)[0] in gone)):
                        del self.backlog[name]
            self.sent_changed = True
        if collector is self.collector:
            full, self.asks_full = self.asks_full, False
            self.push_asks(collector, full, ver=ask_ver)
            collector.mark("")
        return count

    def other_rev_inflight(self, name, rev) -> bool:
        """Under ``backlog_lock``: whether another ``rev`` for ``name`` is currently posted in flight (guards A-B-A dedup)."""
        bucket = self.inflight_revs.get(name)
        return bool(bucket) and any(other != rev for other in bucket)

    def prune_ver_maps(self, clock=None, keep_seconds=VER_KEEP_SECONDS, max_entries=VER_MAX_ENTRIES) -> int:
        """Under ``backlog_lock``: drop inactive ``sent_ver`` / ``whose_ver`` entries older than ``keep_seconds`` (or beyond
        ``max_entries``), preserving every key referenced by ``sent``, ``backlog``, ``deletions``, ``inflight_revs``,
        ``topic_items``, or ``shared`` pushed sets."""
        now_mono = time.monotonic() if clock is None else clock
        with self.shared.lock:
            pushed_topics = set(self.shared.pushed_topics)
            pushed_collabs = set(self.shared.pushed_collabs)
        active_sent = set(self.sent) | set(self.backlog) | set(self.inflight_revs) | pushed_topics
        active_sent |= {("collab", key) for key in pushed_collabs}
        active_sent |= {("topic", key) for key in self.topic_items}
        for _dv, rows in self.deletions:
            for row in rows:
                active_sent.add((row["type"], row["key"]))
        active_whose = {key for kind, key in active_sent if kind == "topic"}
        active_whose |= {f"{kind}:{key}" for kind, key in active_sent if kind in ("project", "collab")}
        for _item, whose, _ver in self.backlog.values():
            if whose:
                active_whose.add(whose)
        removed = 0
        for store_map, seen_map, active in (
            (self.sent_ver, self.sent_ver_at, active_sent),
            (self.whose_ver, self.whose_ver_at, active_whose),
        ):
            for key in list(store_map):
                seen_at = seen_map.setdefault(key, now_mono)
                if key not in active and now_mono - seen_at >= keep_seconds:
                    del store_map[key]
                    seen_map.pop(key, None)
                    removed += 1
            if len(store_map) > max_entries:
                inactive = [(seen_map.get(key, 0.0), store_map[key], key) for key in store_map if key not in active]
                inactive.sort()
                for _, _, key in inactive[:len(store_map) - max_entries]:
                    del store_map[key]
                    seen_map.pop(key, None)
                    removed += 1
            for key in list(seen_map):
                if key not in store_map:
                    seen_map.pop(key, None)
        return removed

    def stamp_group_items(self, groups) -> list:
        """Under ``backlog_lock``: extract items from ``groups`` [(whose, ver, mine)] stamped with their read-time ``ver``,
        recording ``whose_ver`` for alive reads and skipping items older than ``sent_ver`` or whose ``rev`` the page already has
        (unless a different ``rev`` is currently in flight, so same-``rev`` A-B-A still advances server ``ver``)."""
        out = []
        now_mono = time.monotonic()
        for whose, ver, mine in groups:
            if ver and ver < self.whose_ver.get(whose, 0):
                continue
            if ver:
                self.whose_ver[whose] = ver
                self.whose_ver_at[whose] = now_mono
                self.ver_clock.raise_floor(ver)
            for each in mine:
                name = (each["type"], each["key"])
                if ver and ver < self.sent_ver.get(name, 0):
                    continue
                queued = self.backlog.get(name)
                if queued is not None and (not ver or queued[2] <= ver):
                    del self.backlog[name]
                if self.sent.get(name) != each["rev"] or self.other_rev_inflight(name, each["rev"]):
                    out.append({**each, "ver": ver} if ver else dict(each))
        return out

    def mark_sent(self, items) -> None:
        """Under ``backlog_lock``: record pushed items into ``sent`` / ``sent_ver`` / ``topic_items`` without letting a slower
        older-version post roll back local cache state."""
        now_mono = time.monotonic()
        for each in items:
            name = (each["type"], each["key"])
            ver = each.get("ver") or 0
            prev_ver = self.sent_ver.get(name, 0)
            if ver and prev_ver and ver < prev_ver:
                continue
            if ver > prev_ver:
                self.sent_ver[name] = ver
                self.sent_ver_at[name] = now_mono
                self.ver_clock.raise_floor(ver)
            self.sent[name] = each["rev"]
            self.sent_changed = True
            if each["type"] == "topic":
                self.topic_items[each["key"]] = each
            queued = self.backlog.get(name)
            if queued is not None and (queued[0] is each or (ver and queued[2] <= ver)):
                del self.backlog[name]

    def post_batch(self, items, collector=None) -> int:
        """Post one batch of stamped ``items`` without holding any lock across HTTP; updates ``sent`` / ``sent_ver`` monotonically."""
        if not items:
            return 0
        tracked = [((each["type"], each["key"]), each["rev"]) for each in items]
        with self.backlog_lock:
            for name, rev in tracked:
                bucket = self.inflight_revs.get(name)
                if bucket is None:
                    bucket = collections.Counter()
                    self.inflight_revs[name] = bucket
                bucket[rev] += 1
        try:
            self.upsert({"items": items, "deleted": []}, lone=True)
        finally:
            with self.backlog_lock:
                for name, rev in tracked:
                    bucket = self.inflight_revs.get(name)
                    if bucket is not None:
                        if bucket[rev] <= 1:
                            bucket.pop(rev, None)
                        else:
                            bucket[rev] -= 1
                        if not bucket:
                            self.inflight_revs.pop(name, None)
        if collector is not None:
            collector.moved = time.monotonic()
        with self.backlog_lock:
            self.mark_sent(items)
        return len(items)

    def post_deletions(self, deletions, empty) -> list:
        """Post pass-end deletions [(del_ver, [{type, key}])] carrying ``ver`` so the server ignores stale deletions of
        entities updated since the pass started; sends an empty batch when ``empty`` so 最后同步 advances. Raises WebError."""
        picked = {}
        with self.backlog_lock:
            for del_ver, rows in deletions:
                for each in rows:
                    name = (each["type"], each["key"])
                    whose = each["key"] if each["type"] == "topic" else f"{each['type']}:{each['key']}"
                    latest = max(self.sent_ver.get(name, 0), self.whose_ver.get(whose, 0))
                    if del_ver and latest > del_ver:
                        continue  # Read alive or updated after this pass began: keep it.
                    prev = picked.get(name)
                    if prev is None or (del_ver or 0) >= (prev.get("ver") or 0):
                        picked[name] = {**each, "ver": del_ver} if del_ver else dict(each)
        deleted = list(picked.values())
        if empty and not deleted:
            self.upsert({"items": [], "deleted": []}, lone=True)
        for start in range(0, len(deleted), web_sync.BATCH_ITEMS):  # A day's sweep (pass_once) deletes hundreds.
            self.upsert({"items": [], "deleted": deleted[start:start + web_sync.BATCH_ITEMS]}, lone=True)
        return deleted

    def upsert(self, body, carry=True, lone=False) -> dict:
        """POST /sync/upsert, or, for an operation's push before its ack to a page that writes what an ack carries (K5,
        ``AckBundle`` mode "ack"), its items kept for that ack ({"bundled": True}, ``bundled``): the caller marks them the page's
        either way, and an ack that does not get there takes them back (``unbundle``). Monotonic ``ver`` guards out-of-order writes
        without blocking concurrent builds. Urgent (Client.urgent) inside an operation. A batch the page refuses goes again in halves
        (``post_halves``; ``lone``: a batch of one item it refuses is left out too, not raised)."""
        items = body.get("items") or []
        carried, alone = (False, False) if body.get("deleted") or not carry else self.carry(items)
        if alone:
            return {"ok": True, "bundled": True, "carried": True}
        bundle = getattr(self.bundle_local, "bundle", None)
        try:
            answer = self.post_halves(body, lone)
        except WebError:
            if carried and bundle is not None:  # Not taken: its copy does not ride on the ack either.
                mine = {id(each) for each in items}
                bundle.items = [each for each in bundle.items if id(each) not in mine]
            raise
        return {**answer, "carried": True} if carried else answer

    def _retry_429_delay(self, exc: WebError, default: float = SYNC_429_RETRY_WAIT) -> float:
        """Honor a bounded Retry-After carried by ``exc`` when present; otherwise fall back to ``default``."""
        hint = getattr(exc, "retry_after", None)
        if isinstance(hint, (int, float)) and not isinstance(hint, bool) and hint > 0:
            return float(hint)
        return float(default)

    def _request_with_429_retry(self, method: str, path: str, body=None) -> dict:
        """Send one idempotent sync request with a single cooldown-aware retry on HTTP 429."""
        call = (lambda: self.client.request(method, path)) if body is None else (lambda: self.client.request(method, path, body))
        try:
            return call()
        except WebError as exc:
            if exc.status != 429 or self.runtime.shutdown.wait(self._retry_429_delay(exc)):
                raise
            return call()

    def _push_retry_delay(self) -> float:
        """Short jittered wait before one fast retry of an idempotent POST /sync/upsert."""
        return random.uniform(PUSH_RETRY_MIN_WAIT, PUSH_RETRY_MAX_WAIT)

    def _post_upsert(self, body: dict) -> dict:
        """POST /sync/upsert with at most one retry: cooldown-aware on HTTP 429, or jittered fast retry on transient
        network/5xx errors. Strictly for idempotent push upserts; inbox and non-idempotent write ops never use this (Rule 1)."""
        try:
            return self.client.request("POST", "/sync/upsert", body)
        except WebError as exc:
            if exc.status == 429:
                if self.runtime.shutdown.wait(self._retry_429_delay(exc)):
                    raise
                return self.client.request("POST", "/sync/upsert", body)
            if not is_transient_push_error(exc):
                raise
            if self.runtime.shutdown.wait(self._push_retry_delay()):
                raise
            try:
                answer = self.client.request("POST", "/sync/upsert", body)
            except WebError as retry_exc:
                self.transient_log.note_retry_failed(retry_exc)
                raise retry_exc
            self.transient_log.note_retry_ok(exc)
            return answer

    def post_halves(self, body, lone=False) -> dict:
        """POST /sync/upsert. The page refuses a whole batch (400) for one item or deletion it does not take, so one bad item held up
        every topic, turn and deletion behind it for good. A refused batch goes again in two halves, down to the one the page refuses:
        that one is logged and left out (the caller marks it sent like the rest, so it goes again only once it changes, or with the
        day's full push), the rest goes. A batch of one item is raised as before unless ``lone`` (the topics' and deletions'
        pushes): the other pushes of one item handle a refusal themselves (an older page that does not know the key). The halves'
        answers in one, with ``refused``: how many were left out."""
        try:
            return self._post_upsert(body)
        except WebError as exc:
            parts = [("items", each) for each in body.get("items") or ()] + [("deleted", each) for each in body.get("deleted") or ()]
            if exc.status != 400 or not parts or (len(parts) == 1 and not lone):
                raise
            if len(parts) == 1:
                kind, each = parts[0]
                what = "deletion of" if kind == "deleted" else "item"
                self.runtime.log(f"web sync: the page refused the {what} {each.get('type')} {each.get('key')} "
                                 f"({self.why(exc) or exc.status}); left out until it changes")
                return {"ok": True, "refused": 1}
        half = len(parts) // 2
        answers = [self.post_halves({"items": [each for kind, each in side if kind == "items"],
                                     "deleted": [each for kind, each in side if kind == "deleted"]}, True)
                   for side in (parts[:half], parts[half:])]
        return {**answers[0], **answers[1], "refused": sum(answer.get("refused") or 0 for answer in answers)}

    def carry(self, items) -> tuple:
        """(carried, alone): whether ``items`` ride on this thread's operation's ack (AckBundle.take), and on it alone (mode "ack":
        nothing else sends them)."""
        bundle = getattr(self.bundle_local, "bundle", None)
        if bundle is None or not bundle.take(items):
            return False, False
        return True, bundle.mode == "ack"

    def task_ended(self, topic) -> None:
        """``topic``'s task ended in its task runner (app/turns/detached.py release_done): its record is the runner's write, which ``heard``
        does not hear, so the page got it only at the next quick look (p50 1.3 s, p90 2.3 s): a stop took that much longer to show
        (T1130). Built and pushed by the touch thread at once, while COVEY_WEB=1."""
        if topic and web_sync.enabled():
            self.touch_soon([topic])

    def topics_seen(self, topics) -> None:
        """Topics read in Feishu (app/panels/topic_seen.py): wake the quick look so the page drops the unread dot at once."""
        if not topics or not web_sync.enabled():
            return
        for topic in topics:
            if topic:
                self.collector.touch(str(topic))
        self.wake.set()

    def _touch_topic(self, topic) -> None:
        self.bg_changed(topic)

    def bg_changed(self, topic) -> None:
        """A topic's 长命令 changed (app/panels/bg_commands.py): rebuild and push the topic soon."""
        if not topic or not web_sync.enabled():
            return
        tid = str(topic)
        self.collector.touch(tid)
        self.wake.set()
        self.touch_soon([tid])

    def handover_changed(self, topic) -> None:
        """A topic's or project lead's handover receipt changed: rebuild and push it right away."""
        if not topic or not web_sync.enabled():
            return
        tid = str(topic)
        self.collector.touch(tid)
        self.wake.set()
        self.touch_soon([tid])

    def owner_send_changed(self, topic) -> None:
        """A topic's 代发 draft changed (app/proxy/owner_send.py): rebuild and push it right away."""
        if not topic or not web_sync.enabled():
            return
        tid = str(topic)
        self.collector.touch(tid)
        self.wake.set()
        self.touch_soon([tid])

    def touch_soon(self, topics) -> None:
        """The page acted on ``topics``: the touch thread builds and pushes them at once (touch_once)."""
        with self.touch_lock:
            self.touch_due |= {str(topic) for topic in topics if topic}
        self.touch_event.set()

    def touch_once(self, now=None) -> int:
        """Waits up to a second for topics the page acted on (touch_soon), builds just those (Collector.collect_touched: the board's
        reading the last quick look left) and posts them; how many items went out. Each topic's read has its seq as every read has.
        A topic whose read is stuck in a left-behind quick look or pass is read again here (the page waits for what it just did); one
        a touch's own read hangs on (``touch_hung``) is left to the quick look while that read lasts, and said so. A busy store or a
        batch the page did not take puts the topics back for the next touch, and is logged: a touch never drops one silently."""
        if not self.touch_event.wait(1.0):
            return 0
        self.touch_event.clear()
        woke = time.monotonic()
        with self.touch_lock:
            topics, self.touch_due = self.touch_due, set()
            asked, self.asked_due = self.asked_due, set()
        chat = self.runtime.access.owner_space()
        if not (topics or asked) or not chat or not self.env.state_dir:
            return 0
        if not self.sent_loaded:
            return 0  # The quick look loads what the page has first; it builds these too (Collector.touch).
        if not self.shared.scope:
            self.shared.scope = self.shown_groups()
        if asked:
            self.toucher.mark("questions")
            topics = set(topics) | self.asked_topics(asked, chat)
            if not topics:
                return 0
        hung = self.touch_hung_now()
        for topic in sorted(set(topics) & hung):
            self.runtime.log(f"web sync touch leaves topic {topic[:12]} to the quick look: a touch's read of it is stuck")
        toucher = self.toucher
        toucher.touching = set(topics)
        # The images the owner sent with these words (expect_images) go up first, so this one build carries them: built before, the
        # words went out bare and the topic was built a second time once the image was up (2026-11-28 T933: 14 s for one screenshot).
        toucher.mark("images")
        self.push_images(toucher, time.time() if now is None else now, only=set(topics) - hung, again=False)
        try:
            with store.bounded(HOT_WAIT):
                toucher.collect_touched(chat, sorted(topics), time.time() if now is None else now, skip=hung)
        except store.Busy as exc:
            self.touch_busy += 1
            if self.touch_busy == 1 or self.touch_busy % BUSY_EVERY == 0:
                self.runtime.log(f"web sync touch waits: the {exc} index is held by a read that has not ended ({self.touch_busy} touches given up)")
            self.touch_soon(topics)  # The quick look builds them all the same; this one tries again.
            return 0
        if self.touch_busy:
            self.runtime.log(f"web sync touch goes on: the index is free again after {self.touch_busy} touches given up")
            self.touch_busy = 0
        if toucher is not self.toucher:
            return 0  # Left behind while it looked: what it read is old.
        toucher.mark("posting")
        try:
            with self.client.urgent():
                count = self.post_fresh(toucher)
        except WebError:
            self.touch_soon(set(topics) - hung)  # Read again and sent once the page takes batches again (the loop waits it out).
            raise
        toucher.touching = set()
        self.pace.note("touch", time.monotonic() - woke)
        self.touched_log(topics)
        # The images the owner just sent with his words (or a task showed him) go up now, and these topics are built and pushed
        # again with them: left to the pass's step, which reads 25 topics on the network disk, they came 20-40 s after his words
        # (2026-11-28 T932: the page said 附件：图片 1 张 and showed none).
        toucher.mark("images")
        self.push_images(toucher, time.time() if now is None else now, only=set(topics) - hung)
        toucher.mark("")
        return count

    def touched_log(self, topics) -> None:
        """A content-free line for each operation whose topics a touch just pushed: from the operation done to its topic on the page
        (``web op <kind> seq=N touch=…ms``), which the operation's own line (run, push, ack) does not cover; for one whose
        follow-ups ran (``follow_up``: an answer's new turn queued), how long they took and when what they made went up
        (``web op <kind> seq=N follow_up=…ms next=…ms``): its touch line comes before them."""
        clock = time.monotonic()
        with self.touch_lock:
            done = {self.touch_marks.pop(topic) for topic in topics if topic in self.touch_marks}
            after = {self.next_marks.pop(topic) for topic in topics if topic in self.next_marks}
        for kind, seq, ran in sorted(done, key=lambda mark: mark[1]):
            self.runtime.log(f"web op {kind} seq={seq} touch={(clock - ran) * 1000:.0f}ms")
        for kind, seq, ran, took in sorted(after, key=lambda mark: mark[1]):
            self.runtime.log(f"web op {kind} seq={seq} follow_up={took * 1000:.0f}ms next={(clock - ran) * 1000:.0f}ms")

    def asked_topics(self, tokens, chat) -> set:
        """The topics of the owner's chat or shown groups the question records ``tokens`` belong to (``heard``)."""
        state, out = Path(self.env.state_dir), set()
        allowed = {chat, *self.shown_groups()}
        for token in sorted(tokens):
            if not TOKEN.fullmatch(token):
                continue
            record = read_object(state / "questions" / (token + ".json"))
            if record.get("chat_id") in allowed and record.get("topic_id"):
                out.add(str(record["topic_id"]))
        return out

    def touch_hung_now(self) -> set:
        """The topics a touch's read is stuck on (start_over_touch), while the thread of that read lives."""
        for topic, thread in list(self.touch_hung.items()):
            if not thread.is_alive():
                self.touch_hung.pop(topic, None)
        return set(self.touch_hung)

    def start_over_touch(self) -> None:
        """After a touch was left behind (a read stuck on the network disk): a new collector for it, the topics it had taken back in
        the queue but the one it is stuck on (``touch_hung``: the quick look builds that one when its read comes back)."""
        old = self.toucher
        self.leave_out(old, "touch")
        if old.at and old.thread is not None and old.thread.is_alive():
            self.touch_hung[old.at] = old.thread
        self.toucher = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
        again = set(getattr(old, "touching", ()) or ()) - self.touch_hung_now()
        if again:
            self.touch_soon(again)

    def post_fresh(self, collector) -> int:
        """Posts the items of ``collector``'s last look (its ``groups``) stamped with their read-time ``ver``, a batch at a time:
        how many went out. Raises WebError when the page did not take a batch (the batches before it count)."""
        count = 0
        with self.backlog_lock:
            items = self.stamp_group_items(collector.groups)
        for batch in web_sync.batches(items, self.client.batch_bytes()):
            count += self.post_batch(batch, collector)
        return count

    # -- reread (换线程重读) ----------------------------------------------------------------------------------------------

    def reread_once(self, now=None) -> int:
        """One step of web-reread: notes which topics are left out for a stuck read now (and says when one's read came back), then reads
        again the one most due, if any (``reread_due``), with the board's reading the last quick look left (Collector.collect_touched, as
        a touch) and posts it; how many items went out. Bounded as REREAD_* says; a reread that hangs too is left behind by the loop
        (start_over_reread)."""
        chat = self.runtime.access.owner_space()
        if not chat or not self.env.state_dir or not self.sent_loaded:
            return 0
        clock = time.monotonic()
        stuck = self.shared.alive_stuck()
        self.note_stuck(stuck, clock)
        hung = self.reread_hung_now()
        if len(hung) >= REREAD_MAX_LEFT:
            if not self.reread_capped:
                self.reread_capped = True
                self.runtime.log(f"web sync reread waits: {len(hung)} rereads still stuck, none is started until one of them ends")
            return 0
        if self.reread_capped:
            self.reread_capped = False
            self.runtime.log("web sync reread goes on: a stuck reread ended")
        with self.shared.lock:
            hot = set(self.collector.hot) | set(self.shared.dirty)
        topic = self.reread_due(clock, hot, hung | self.touch_hung_now())
        if not topic:
            return 0
        state = self.rereads[topic]
        state.update(began=clock, hot=topic in hot)
        rereader = self.rereader
        rereader.rereading = topic
        try:
            return self.reread_topic(rereader, chat, topic, state, clock, now)
        finally:
            rereader.rereading = ""

    def reread_topic(self, rereader, chat, topic, state, clock, now) -> int:
        """reread_once's read of ``topic`` and its post: how many items went out."""
        try:
            with store.bounded(HOT_WAIT):
                rereader.collect_touched(chat, [topic], time.time() if now is None else now)
        except store.Busy as exc:
            state["next"] = clock + REREAD_GAP
            self.reread_busy += 1
            if self.reread_busy == 1 or self.reread_busy % BUSY_EVERY == 0:
                self.runtime.log(f"web sync reread waits: the {exc} index is held by a read that has not ended ({self.reread_busy} rereads given up)")
            return 0
        if self.reread_busy:
            self.runtime.log(f"web sync reread goes on: the index is free again after {self.reread_busy} rereads given up")
            self.reread_busy = 0
        if rereader is not self.rereader:
            return 0  # Left behind while it read: what it read is old.
        rereader.mark("posting")
        try:
            count = self.post_fresh(rereader)
        except WebError:
            state["next"] = time.monotonic() + REREAD_GAP
            raise
        took = time.monotonic() - clock
        state.update(at=clock, next=clock + REREAD_GAP, hangs=0, reads=state["reads"] + 1)
        if state["reads"] == 1:
            self.runtime.log(f"web sync reread topic {topic[:12]}: read again in {took * 1000:.0f} ms, {count} items sent, "
                             f"while a read of it stuck since {clock - state['left']:.0f} s holds it out of the quick looks")
        rereader.mark("")
        self.pace.note("reread", took)
        return count

    def reread_due(self, clock, hot, hung) -> str:
        """The stuck topic to read again now, or "": not one a touch's or a reread's read hangs on (``hung``); REREAD_AFTER after it was
        left out the first time; then while the quick look would look at it (``hot``) every REREAD_GAP; once more when it stopped being
        hot since the last reread; after a hung one, not before its backoff. The most overdue first."""
        due = []
        for topic, state in self.rereads.items():
            if topic in hung or clock < state["next"]:
                continue
            if state["at"] is not None and topic not in hot and not state["hot"]:
                continue  # Read again since it went quiet: nothing more to fetch until it runs or is acted on again.
            due.append((state["next"], topic))
        return min(due)[1] if due else ""

    def note_stuck(self, stuck, clock) -> None:
        """Keeps ``rereads`` to the topics left out now (``stuck``); a topic no longer left out had its stuck read come back: logged
        with how long it held the topic out and how often it was read again meanwhile."""
        with self.stuck_lock:
            for topic in list(self.stuck_since):
                if topic not in stuck:
                    label, since = self.stuck_since.pop(topic)
                    reads = (self.rereads.get(topic) or {}).get("reads", 0)
                    self.runtime.log(f"web sync {label} read of topic {topic[:12]} came back after {clock - since:.0f} s; "
                                     f"read again {reads} times meanwhile")
            since = dict(self.stuck_since)
        for topic in list(self.rereads):
            if topic not in stuck:
                del self.rereads[topic]
        for topic in stuck:
            if topic not in self.rereads:
                left = since.get(topic, ("", clock))[1]
                self.rereads[topic] = {"left": left, "next": left + REREAD_AFTER, "at": None, "hot": False, "hangs": 0, "reads": 0,
                                       "began": None}

    def reread_hung_now(self) -> set:
        """The topics a reread's read is stuck on (start_over_reread), while the thread of that read lives."""
        for topic, thread in list(self.reread_hung.items()):
            if not thread.is_alive():
                self.reread_hung.pop(topic, None)
        return set(self.reread_hung)

    def start_over_reread(self) -> None:
        """After a reread was left behind (its read hung too): a new collector for web-reread. The topic is not read again while that read
        lives (``reread_hung``, at most REREAD_MAX_LEFT of them before rereads stop) nor before its backoff, doubled each time."""
        old = self.rereader
        topic = getattr(old, "rereading", "") or old.at
        self.leave_out(old, "reread")
        if topic and old.thread is not None and old.thread.is_alive():
            self.reread_hung[topic] = old.thread
        state = self.rereads.get(topic)
        if state is not None:
            state["hangs"] += 1
            wait = min(REREAD_BACKOFF_MAX, REREAD_BACKOFF * 2 ** (state["hangs"] - 1))
            state["next"] = time.monotonic() + wait
            self.runtime.log(f"web sync reread of topic {topic[:12]} hung too: not read again while it hangs nor for {wait:.0f} s "
                             f"({len(self.reread_hung_now())} rereads still stuck)")
        self.rereader = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)

    def pass_once(self, now=None) -> int:
        """One step of the full pass (Collector.collect_pass), in its own thread: when one is due (FULL_SECONDS after the last ended) it
        starts, with the 设置 and 整理专项 items built again; each step reads PASS_SLICE topics into the backlog, which the
        quick looks send a batch at a time after their own items; one that ended leaves its deletions to the next quick look. Then some
        images (push_images) and, now and then, what the page has (save_sent). How many items it put in the backlog."""
        chat = self.runtime.access.owner_space()
        if not chat or not self.env.state_dir:
            return 0
        if not self.sent_loaded:
            self.load_sent(now)
        self.images_ready()
        passer, sent = self.passer, self.sent
        now = time.time() if now is None else now
        self.shared.scope_known = self.page_answered  # Read before the scope: a contract heard between the two only adds groups.
        self.shared.scope, self.shared.page_figures = self.group_scope(), self.page_says(web_sync.FIGURES_FROM)
        self.shared.page_ui = self.page_says(web_sync.UI_FROM)
        self.shared.page_canvas = self.page_says(web_sync.CANVAS_FROM)
        self.shared.page_canvas_native = self.page_says(web_sync.CANVAS_NATIVE_FROM)
        # A full pass is due (or the groups shown changed) and none is under way.
        full = not passer.pass_left and (now - self.last_full >= FULL_SECONDS or self.scope_moved)
        if full:
            self.scope_moved = False
            self.pass_ver = self.ver_clock.next()
            self.groups_due(passer)  # The groups' names and their starters', looked up in a thread of their own when due.
        if full and (self.sent_since is None or now - self.sent_since >= SENT_KEEP_SECONDS):
            if self.sent_since is not None:
                sent.clear()  # A day on: everything once more, a step's worth at a time behind the hot topics.
                self.sent_changed = True
            self.sent_since = now
        if full and (self.swept_at is None or now - self.swept_at >= SENT_KEEP_SECONDS):
            # A process's first pass, and one a day: every topic folder counts as pushed, so the pass's end deletes each the page
            # has and the pass did not take. ``pushed_topics`` alone knows only what this process, or the sent.json it found,
            # pushed: a topic that left the page's window while a deletion was lost (a restart with no sent.json of the day, a
            # pass that never ended) stayed on the page for good, and the 看板 counted more topics than there are. Deleting a key
            # the page does not have changes nothing there.
            self.swept_at = now
            folders = {("topic", path.parent.name) for path in topic_files(self.env.state_dir)}
            with self.shared.lock:
                self.shared.pushed_topics |= folders
        # ``sent``: a topic whose inputs did not change is left unbuilt when the page has what its last build made (Collector.unchanged);
        # emptied (a new day above, a new process) it has nothing, and every topic is built again. One scan of each index a second
        # (core/store.py one_scan), not one per topic: the step queries the jobs and the questions of each of its PASS_SLICE topics.
        with store.one_scan():
            items, deleted = passer.collect_pass(chat, now, full, skip=self.collector.hot | self.collector.dirty, sent=sent)
        if passer is not self.passer:
            return 0  # Left behind while it looked: what it read is old, and must not wait in the backlog either.
        put = 0
        with self.backlog_lock:
            for whose, ver, mine in passer.groups:
                if ver and ver < self.whose_ver.get(whose, 0):
                    continue  # A quick look or touch read it newer already.
                for each in mine:
                    name = (each["type"], each["key"])
                    if ver and ver < self.sent_ver.get(name, 0):
                        continue  # A quick look or touch sent a newer read already.
                    queued = self.backlog.get(name)
                    if queued is not None and ver and queued[2] > ver:
                        continue
                    if sent.get(name) != each["rev"] or self.other_rev_inflight(name, each["rev"]):
                        self.backlog[name] = ({**each, "ver": ver} if ver else dict(each), whose, ver)
                        put += 1
                    else:
                        self.backlog.pop(name, None)
            if passer.pass_done:
                del_ver = self.pass_ver or self.ver_clock.next()
                self.deletions.append((del_ver, deleted))
                self.pass_ver = 0
                self.pass_ended = True
                self.last_full = max(self.last_full, now)
                self.prune_ver_maps()
        if full:
            self.collector.projects_due, self.asks_full = True, True  # Every project built again, 要你处理 sent again if it was refused.
            self.last_full = now
        # The 设置 and 整理专项 items: built when their files changed (a few stats) or a pass starts. Here, in the thread whose stuck
        # step holds up nothing else, not in the inbox's each poll (2026-11-23 T673: the inbox stuck 60 s on those stats).
        passer.mark("settings")
        self.push_settings(chat, now, full=full)
        passer.mark("tidy")
        self.push_tidy(now, full=full)
        passer.mark("memory")
        self.push_memory(full=full)
        passer.mark("memory_center")
        self.push_memory_center(full=full)
        passer.mark("upgrade")
        self.push_upgrade(full=full)
        passer.mark("quota")
        self.push_quota(full=full)
        passer.mark("usage_detail")
        self.push_usage_detail(now, full=full)
        passer.mark("schedules")
        self.push_schedules(chat, full=full)
        passer.mark("usage_report")
        self.push_report(full=full)
        if full or passer.pass_done:
            self.archive_gen += 1
        passer.mark("archive")
        if self.archive_pushed_gen != self.archive_gen or self.archive_snapshot is None:
            self.push_archive(chat, passer.archived)
            if self.archive_failed == 0:
                self.archive_pushed_gen = self.archive_gen
        if passer.pass_done and (self.ledger_at is None or now - self.ledger_at >= LEDGER_SECONDS):
            self.ledger_due = True
        if self.ledger_due and not passer.pass_left:  # Between passes: what the page has is what the last pass left pushed.
            passer.mark("ledger")
            self.push_ledger(chat, now, passer.archived)
        passer.mark("plugins")
        self.push_plugins(full=full)
        passer.mark("home_files")
        self.home_files_due(full=full)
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
        self.images = web_images.WebImages(self.env.state_dir, self.runtime.log, stop=self.runtime.shutdown)
        # The touch's and the reread's too: a turn they build carries its images as the quick look's does, or the page would lose them
        # between two pushes of the same topic.
        self.collector.images = self.passer.images = self.toucher.images = self.rereader.images = self.images
        self.passer.backfill = not self.images.backfilled

    def put_plugin_image(self, data: bytes, mime: str, full: bool = True, full_later: bool = False) -> dict:
        """A chat plugin's picture (app/web/web_plugins.py im_media; an artifact's) on the page now, its thumbnail alone unless
        ``full`` (or with the full size behind it, ``full_later``), through the pictures' own share of the gateway's tokens
        (web_push_client.Client.media)."""
        self.images_ready()
        if self.images is None:
            raise ValueError("网页图片通道还没准备好")
        with self.client.media():
            return self.images.put_bytes(self.client, data, mime, full=full, full_later=full_later)

    def put_plugin_images(self, items: list[tuple[bytes, str]], thumb_only: bool = False) -> list[dict | None]:
        """Batch upload of a chat plugin's pictures (e.g. avatar batches) through the pictures' own share of tokens."""
        self.images_ready()
        if self.images is None:
            raise ValueError("网页图片通道还没准备好")
        with self.client.media():
            return self.images.put_batch(self.client, items, thumb_only=thumb_only)

    def put_plugin_image_files(self, items, thumb_only: bool = True) -> list[dict | None]:
        """Path-cached batch upload of plugin avatar files through the pictures' own share of tokens."""
        self.images_ready()
        if self.images is None:
            raise ValueError("网页图片通道还没准备好")
        with self.client.media():
            return self.images.put_batch_files(self.client, items, thumb_only=thumb_only)

    def known_plugin_images(self, plugin_id: str, kind: str, keys) -> dict[str, dict]:
        """What of a chat plugin's pictures the page has (web_images.WebImages.recall); {} before the images are ready."""
        self.images_ready()
        return {} if self.images is None else self.images.recall(plugin_id, kind, keys)

    def note_plugin_images(self, plugin_id: str, kind: str, shown: dict[str, dict]) -> None:
        """Remember what a chat plugin's pictures are on the page (web_images.WebImages.remember)."""
        self.images_ready()
        if self.images is not None:
            self.images.remember(plugin_id, kind, shown)

    def forget_plugin_image(self, image_id: str) -> bool:
        """The page could not get ``image_id`` (410 or 404): send it again on the next put (web_images.WebImages.forget)."""
        self.images_ready()
        return self.images is not None and self.images.forget(image_id)

    def put_plugin_file(self, data: bytes, name: str, mime: str) -> dict:
        """A chat plugin's file (app/web/web_plugins.py im_media kind='file') on the page through urgent chunked uploads."""
        with self.client.urgent():
            return web_files.upload_bytes(self._request_with_429_retry, data, name, mime)

    def fetch_plugin_upload(self, method: str, path: str, body=None) -> dict:
        """Fetch interactive web uploads (chat send/reply attachments, say/launch files) bypassing background throttling; one
        retry after HTTP 429 (``_request_with_429_retry``): a refused part no longer fails the whole send."""
        with self.client.urgent():
            return self._request_with_429_retry(method, path, body)

    def expect_images(self, row, topics) -> None:
        """The images a say or a launch of the page (``row``) brought, now in the incoming_media of ``topics`` (app/web/web_files.py fetch:
        ``web-<id's first 16>-<name>``), wait to go up (web_images.WebImages.refs) before any build has asked for them: the touch
        that follows sends them before it builds (touch_once). Nothing of an operation without image files."""
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        try:
            ids = [each["id"] for each in web_files.listed(payload.get("files")) if each["mime"].startswith("image/")]
        except ValueError:
            return
        if not ids or not self.env.state_dir:
            return
        self.images_ready()
        if self.images is None:
            return
        now = time.time()
        for topic in topics:
            media = Path(self.env.state_dir) / "topics" / str(topic) / web_images.MEDIA
            paths = [found for ident in ids for found in sorted(media.glob(f"web-{ident[:16]}-*"))]
            if paths:
                self.images.refs([(path, "") for path in paths], "sent", str(topic), now, now, stable=True)

    def push_images(self, collector, now, only=None, again=True) -> None:
        """Some of the images the turns asked for (web_images.WebImages.upload), from the pass's thread; their topics are built again
        on the next quick look, now with them. ``only`` (from the touch's thread): just the images of the topics the page acted on,
        and the touch builds and pushes them again (not ``again``: it is about to build them). A page that does not take them (an
        older page without /sync/image, a refusal) only holds the images back IMAGES_WAIT seconds: the items go on as before."""
        if self.images is None or now < self.images_wait or only == set():
            return
        try:
            topics = self.images.upload(self.client, now, lambda: setattr(collector, "moved", time.monotonic()), only=only)
        except WebError as exc:
            self.images_down += 1
            if self.images_down == 1 or self.images_down % 10 == 0:
                self.runtime.log(f"web sync images failed ({self.images_down}): {self.why(exc)}")
            self.images_wait = now + IMAGES_WAIT
            return
        self.images_down = 0
        if topics:
            with self.shared.lock:
                self.shared.images_gen += 1
        if only is not None:
            if topics and again:
                self.touch_soon(topics)
            return
        for topic in topics:
            self.collector.touch(topic)
        if topics:
            self.wake.set()

    def sent_path(self) -> Path:
        return Path(self.env.state_dir) / web_sync.FOLDER / SENT_FILE

    def read_persisted_max_ver(self):
        """Read the persisted ``max_ver`` floor for the current target page from ``sent.json`` (None if state_dir is not ready)."""
        if not self.env.state_dir:
            return None
        try:
            base = self.client.settings().base_url
        except ValueError:
            return 0
        data = read_object(self.sent_path())
        if data.get("base_url") != base:
            return 0
        val = data.get("max_ver")
        return val if isinstance(val, int) and not isinstance(val, bool) and val > 0 else 0

    def load_sent(self, now=None) -> None:
        """What the page took before this process (save_sent), when it was saved for the same page less than SENT_KEEP_SECONDS ago:
        a restart sends only what changed since, not every item again. Also restores ``max_ver`` onto ``ver_clock`` for the same
        target page even after ``SENT_KEEP_SECONDS`` so a clock rollback across restarts never freezes updates."""
        with self.sent_load_lock:
            self.sent_loaded = True
            now = time.time() if now is None else now
            try:
                base = self.client.settings().base_url
            except ValueError:
                return
            data = read_object(self.sent_path())
            if data.get("base_url") == base:
                persisted_ver = data.get("max_ver")
                if isinstance(persisted_ver, int) and not isinstance(persisted_ver, bool) and persisted_ver > 0:
                    self.ver_clock.raise_floor(persisted_ver)
            since = data.get("since")
            rows = data.get("sent")
            if data.get("base_url") != base or not isinstance(since, (int, float)) or not 0 <= now - since < SENT_KEEP_SECONDS or not isinstance(rows, list):
                return
            self.sent_since = since
            with self.backlog_lock:
                for row in rows:
                    if isinstance(row, list) and len(row) == 3 and all(isinstance(part, str) for part in row):
                        self.sent.setdefault((row[0], row[1]), row[2])
                topics = {name for name in self.sent if name[0] == "topic"}
            # The topics the page has count as pushed (Shared.pushed_topics), so the first pass's end deletes those it no longer takes:
            # one that left the TOPIC_DAYS window while no process ran a pass to its end stayed on the page for good (2026-12-02 T1155:
            # 62 month-old topics, their times put right minutes before a restart).
            with self.shared.lock:
                self.shared.pushed_topics |= topics

    def save_sent(self, now=None) -> None:
        """``sent`` and ``max_ver`` to <state>/web/sent.json for the next process (load_sent); a failure to write is only a slower next start."""
        self.sent_saved, self.sent_changed = time.monotonic(), False
        try:
            base = self.client.settings().base_url
            with self.backlog_lock:
                rows = [[kind, key, rev] for (kind, key), rev in list(self.sent.items())]
                max_ver = max(
                    self.ver_clock.current(),
                    max(self.sent_ver.values(), default=0),
                    max(self.whose_ver.values(), default=0),
                )
            path = self.sent_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            write_json(
                path,
                {
                    "base_url": base,
                    "since": self.sent_since,
                    "saved_at": time.time() if now is None else now,
                    "max_ver": max_ver,
                    "sent": rows,
                },
                ensure_ascii=False,
            )
        except (OSError, ValueError):
            pass

    def lock_held(self, name) -> int:
        """A push's non-blocking lock was taken: remember it (``held[name]``, the first time since the last catch-up) so the item's next
        turn pushes it in full, and log it once a minute an item. Always 0 (what the push returns)."""
        since = self.held.setdefault(name, time.time())
        clock = time.monotonic()
        last = self.held_logged.get(name)
        if last is None or clock - last >= HELD_LOG_SECONDS or clock < last:
            self.held_logged[name] = clock
            self.runtime.log(f"web sync {name} skipped: its lock is held (since {time.strftime('%H:%M:%S', time.localtime(since))})")
        return 0

    def catch_up(self, name, full) -> bool:
        """``full``, or True when this item's earlier push found its lock held (``lock_held``); the mark is cleared. Called with the
        lock held, so a push that is skipped again keeps it."""
        return self.held.pop(name, None) is not None or full

    def settings_items(self, chat, now, full, fresh=None, need=None) -> list:
        """The ``settings`` item (app/web/web_settings.py) when it is due: on a full look, after the page changed a setting, when main-thread.json
        or the workspace list or the term list changed (three stats); else none. Never raises (a 设置 that cannot be read stops nothing).
        ``fresh`` (``full`` unless said): every part of it built again; else only the parts whose files moved (WebSettings ``snapshot``),
        the worktrees scanned in a thread of their own. ``need``: the parts to wait for (``snapshot``; None waits for every part up to
        PART_SECONDS so background refreshes do not trip PART_GRACE and self-trigger ``late_gen``; ``before_ack`` passes the changed parts)."""
        if getattr(self.env, "settings", None) is None:
            return []
        builder = self.ops.web_settings
        try:
            stamps = builder.stamps()
            if not (full or self.settings_due or stamps != self.settings_stamps):
                return []
            self.settings_due, self.settings_stamps = False, stamps
            fresh = full if fresh is None else fresh
            read_ver = self.ver_clock.next()
            items = [web_sync.item("settings", web_sync.SETTINGS_KEY,
                                   builder.snapshot(chat, now, fresh=fresh, background=True, need=need), ver=read_ver)]
            if full:  # 本周用量 as the card counts it (data contract v15): once a full look, its rev changes as tasks run.
                items.append(web_sync.item("settings", web_sync.USAGE_KEY, builder.usage(now), ver=read_ver))
            self.settings_build_failed = 0
            return items
        except Exception as exc:  # noqa: BLE001 - logged; the next look tries again
            failed = getattr(self, "settings_build_failed", 0) + 1
            self.settings_build_failed = failed
            if failed == 1 or failed % 10 == 0:
                self.runtime.log(f"web settings not built ({failed}): {type(exc).__name__}")
            return []

    def push_settings(self, chat, now, full=False, wait=0.0, need=None) -> int:
        """Build the ``settings`` item under ``settings_lock`` and release the lock before HTTP ``upsert`` so
        slow network round-trips never trigger lock contention."""
        if not (self.settings_lock.acquire(timeout=wait) if wait > 0 else self.settings_lock.acquire(blocking=False)):
            self.settings_due = True
            return self.lock_held("settings")
        try:
            caught = self.catch_up("settings", full)
            due = [each for each in self.settings_items(chat, now, caught, fresh=full, need=need)
                   if self.sent.get((each["type"], each["key"])) != each["rev"]]
            if not due:
                return 0
        finally:
            self.settings_lock.release()
        try:
            self.upsert({"items": due, "deleted": []})
        except Exception as exc:  # noqa: BLE001 - the inbox goes on; the settings are due again
            with self.settings_lock:
                self.settings_due = True
                failed = getattr(self, "settings_failed", 0) + 1
                self.settings_failed = failed
            if failed == 1 or failed % 10 == 0:
                self.runtime.log(f"web settings not pushed ({failed}): {type(exc).__name__}: {self.why(exc)}")
            return 0
        with self.settings_lock:
            self.settings_failed = 0
        with self.backlog_lock:
            self.mark_sent(due)
        return len(due)

    def push_asks(self, collector, full=False, ver=0) -> int:
        """The ``settings`` item ``asks`` (data contract v34): 要你处理 as every card counts it ({waiting, stopped, stuck},
        core/board_read.py Asks.counts, the collector's last look), posted on its own right after the step's topics, when it
        changed. A page older than v34 refuses the key: that is logged (the first time, then every tenth) and the same counts are
        tried again only on a full look, never holding up the topics, which went in their own request. How many went (0 or 1)."""
        if collector.asks is None:
            return 0
        counts = dict(collector.asks)
        groups = getattr(collector, "group_asks", None)
        if groups is not None:  # Data contract v61: how many of them are the groups' (the page writes N（群里 M）).
            counts["groups"] = {key: groups[key] for key in ("waiting", "stopped", "stuck")}
        each = web_sync.item("settings", web_sync.ASKS_KEY, counts, ver=ver or self.ver_clock.next())
        name = (each["type"], each["key"])
        if self.sent.get(name) == each["rev"] or (self.asks_tried == each["rev"] and not full):
            return 0
        self.asks_tried = each["rev"]
        try:
            self.upsert({"items": [each], "deleted": []})
        except Exception as exc:  # noqa: BLE001 - logged; a change or the next full look tries again
            self.asks_failed += 1
            if self.asks_failed == 1 or self.asks_failed % 10 == 0:
                self.runtime.log(f"web asks not pushed ({self.asks_failed}): {type(exc).__name__}: {self.why(exc)}")
            return 0
        self.asks_failed = 0
        with self.backlog_lock:
            self.mark_sent([each])
        self.sent_changed = True
        return 1

    def push_tidy(self, now, full=False) -> int:
        """The ``settings`` item ``tidy`` (整理专项's suggestions, app/project/project_tidy.py web_view, data contract v16), posted on its own: when
        the runs or the proposals changed (a stat of two folders, from the pass thread each step), on a full pass, and from the inbox
        thread after the page decided a suggestion. A page older than v16 refuses the key: that is logged (the first time, then every
        tenth) and tried again only on the next full pass or change, and never holds up the settings, which go in a request of their
        own. How many went (0 or 1)."""
        tidy = getattr(self.env, "tidy", None)
        if tidy is None or not getattr(self.env, "state_dir", None):
            return 0
        if not self.tidy_lock.acquire(blocking=False):
            return self.lock_held("tidy")
        try:
            full = self.catch_up("tidy", full)
            stamps = tidy.web_stamps()
            if not full and stamps == self.tidy_stamps:
                return 0
            self.tidy_stamps = stamps
            read_ver = self.ver_clock.next()
            data = tidy.web_view(now)
            if data is None:
                return 0
            each = web_sync.item("settings", web_sync.TIDY_KEY, data, ver=read_ver)
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next full look or change tries again
                self.tidy_failed += 1
                if not (isinstance(exc, WebError) and 400 <= exc.status < 500 and exc.status != 429):
                    self.tidy_stamps = None
                if self.tidy_failed == 1 or self.tidy_failed % 10 == 0:
                    self.runtime.log(f"web tidy not pushed ({self.tidy_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.tidy_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        except Exception as exc:  # noqa: BLE001 - a 整理专项 that cannot be read stops nothing
            self.runtime.log(f"web tidy not built: {type(exc).__name__}")
            return 0
        finally:
            self.tidy_lock.release()

    def default_workdir(self):
        """The default Harness's default workdir (the workspace list's fallback), None when it cannot be told."""
        try:
            return self.ops.web_settings.context().default_workdir
        except Exception:  # noqa: BLE001 - the list in workspaces.json is read all the same
            return None

    # Old contract R1 (the v37 记忆 tab, app/web/web_memory.py view): retire when every page in use says ``contract`` 43 or newer
    # (core/web_sync.py CONTRACT_VERSION, docs/compat.md 弃用预告), with the page's v37 tab in one batch, the page first.
    def push_memory(self, full=False) -> int:
        """The ``settings`` item ``memory`` (the page's 记忆 tab, app/web/web_memory.py view, data contract v37), posted on its own as
        ``push_tidy`` is: when a file of the memory changed (a few stats, from the pass thread each step: a change of the page's is
        there a second after its ack, whose own push is the memory center's) and on a full pass. With COVEY_MEMORY off it is ``{on: false}``, so a page
        that had the tab drops it, and nothing at all when the page never had one. A page older than v37 refuses the key: logged the first time and every tenth. How many went."""
        state = getattr(self.env, "state_dir", None)
        if not state:
            return 0
        if not self.memory_lock.acquire(blocking=False):
            return self.lock_held("memory")
        try:
            full = self.catch_up("memory", full)
            on = web_memory.enabled()
            if not on and ("settings", web_sync.MEMORY_KEY) not in self.sent:
                return 0  # Never pushed (the memory was never on here): nothing on the page to take back.
            stamps = (on, web_memory.stamps(state)) if on else (False,)
            if not full and stamps == self.memory_stamps:
                return 0
            self.memory_stamps = stamps
            read_ver = self.ver_clock.next()
            data = web_memory.view(state, self.default_workdir()) if on else {"on": False}
            each = web_sync.item("settings", web_sync.MEMORY_KEY, data, ver=read_ver)
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next full look or change tries again
                self.memory_failed += 1
                if not (isinstance(exc, WebError) and 400 <= exc.status < 500 and exc.status != 429):
                    self.memory_stamps = None
                if self.memory_failed == 1 or self.memory_failed % 10 == 0:
                    self.runtime.log(f"web memory not pushed ({self.memory_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.memory_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        except Exception as exc:  # noqa: BLE001 - a memory that cannot be read stops nothing
            self.runtime.log(f"web memory not built: {type(exc).__name__}")
            return 0
        finally:
            self.memory_lock.release()

    def push_memory_center(self, full=False, force=False) -> int:
        """The memory center's ``settings`` items (data contract v43, app/web/web_memory.py Center): every ``memory:*`` key whose rev
        the page does not have, the data keys first and ``memory:index`` (whose ``revs`` name theirs) last, in requests of their own
        after the 记忆 item's; a key gone since (a project cancelled, fewer import pages) taken back with a ``deleted`` row. Built
        when the memory's one sentinel moved (``stamps``: one stat, from the pass thread each step), on a full pass at most every
        REBUILD_SECONDS, and ``force``d from the inbox thread after the page changed the memory, before the ack. With COVEY_MEMORY
        off: ``memory:index`` says so and the rest is taken back; nothing at all when the page never had any. A page older than
        v43 refuses the keys: logged the first time and every tenth, tried again later and later (at most CENTER_WAIT_MAX).
        How many items went."""
        state = getattr(self.env, "state_dir", None)
        if not state:
            return 0
        if not (self.center_lock.acquire(timeout=CENTER_LOCK_WAIT) if force else self.center_lock.acquire(blocking=False)):
            return 0 if force else self.lock_held("memory center")  # A forced push waited for it: that is as it was.
        try:
            caught = self.catch_up("memory center", False)  # A pass skipped at the lock: built now, whatever REBUILD_SECONDS says.
            on = web_memory.enabled()
            had = [key for kind, key in list(self.sent) if kind == "settings" and web_sync.MEMORY_KEY_RE.match(key)]
            if not on and not had:
                return 0
            stamps = (on, web_memory.stamps(state)) if on else (False,)
            clock = time.monotonic()
            due = force or caught or self.center_stamps is None or stamps != self.center_stamps or \
                (full and clock - (self.center_built or 0) >= web_memory.REBUILD_SECONDS)
            if not due or (not force and clock < max(self.center_wait, self.center_rest)):
                return 0
            read_ver = self.ver_clock.next()
            if on:
                if self.memory_center is None:
                    self.memory_center = web_memory.Center(state)
                built = self.memory_center.build(quick=force)  # Before the page's ack when forced.
            else:
                built = {web_memory.INDEX_KEY: web_memory.off_index()}
            # After a forced one a pass builds it again, off the page's ack and CENTER_REST later.
            self.center_stamps, self.center_built, self.center_broken = (None if force and on else stamps), clock, 0
            if force and on:
                self.center_rest = clock + CENTER_REST
            items = [web_sync.item("settings", key, data, ver=read_ver) for key, data in built.items()]
            index = [each for each in items if each["key"] == web_memory.INDEX_KEY]
            fresh = [each for each in items if each["key"] != web_memory.INDEX_KEY and self.sent.get(("settings", each["key"])) != each["rev"]]
            index = [each for each in index if self.sent.get(("settings", each["key"])) != each["rev"]]
            gone = [{"type": "settings", "key": key, "ver": read_ver} for key in had if key not in built]
            if not fresh and not index and not gone:
                return 0
            try:
                bundle = getattr(self.bundle_local, "bundle", None)
                if not gone and bundle is not None and bundle.mode == "ack" and self.carry(fresh + index)[1]:
                    with self.backlog_lock:
                        self.mark_sent(fresh)  # All of them ride on the operation's ack, ``memory:index`` last (K5); none went alone before it.
                    self.sent_changed = True
                else:
                    for batch in web_sync.batches(fresh, self.client.batch_bytes()):
                        self.upsert({"items": batch, "deleted": []}, carry=False)
                        with self.backlog_lock:
                            self.mark_sent(batch)
                        self.sent_changed = True
                    self.upsert({"items": index, "deleted": gone}, carry=False)
            except Exception as exc:  # noqa: BLE001 - logged; tried again later (the keys not sent stay due)
                self.center_failed += 1
                self.center_stamps = None
                self.center_wait = clock + min(CENTER_WAIT * 2 ** (self.center_failed - 1), CENTER_WAIT_MAX)
                if self.center_failed == 1 or self.center_failed % 10 == 0:
                    self.runtime.log(f"web memory center not pushed ({self.center_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.center_failed, self.center_wait = 0, 0.0
            with self.backlog_lock:
                self.mark_sent(index)
                for each in gone:
                    self.sent.pop(("settings", each["key"]), None)
            self.sent_changed = True
            return len(fresh) + len(index) + len(gone)
        except Exception as exc:  # noqa: BLE001 - a memory that cannot be read stops nothing; tried again later and later
            self.center_broken += 1
            self.center_wait = time.monotonic() + min(CENTER_WAIT * 2 ** (self.center_broken - 1), CENTER_WAIT_MAX)
            if self.center_broken == 1 or self.center_broken % 10 == 0:
                self.runtime.log(f"web memory center not built ({self.center_broken}): {type(exc).__name__}")
            return 0
        finally:
            self.center_lock.release()

    def upgrade_once(self) -> int:
        """The web-upgrade thread's step: a check of a newer version when one is due (app/panels/self_upgrade.py due), then the item."""
        upgrader = self.ops.self_upgrade
        if upgrader is None:
            return 0
        if upgrader.due():
            upgrader.check()
        return self.push_upgrade()

    def push_upgrade(self, full=False, wait=0.0) -> int:
        """The ``settings`` item ``upgrade`` (版本与更新, app/panels/self_upgrade.py view, data contract v39), posted on its own as
        ``push_memory`` is: when its two files or the upgrade's process changed (a few stats, from the pass thread each step and the
        web-upgrade thread), on a full pass, before the ack of an ``upgrade`` operation and once the check it asked for ended (``wait``:
        seconds it waits for another thread's push of it, which may have read the status before the check ended). Nothing without an
        upgrader set up. A page
        older than v39 refuses the key: logged the first time and every tenth. How many went."""
        upgrader = self.ops.self_upgrade
        if upgrader is None or not upgrader.on():
            return 0
        if not (self.upgrade_lock.acquire(timeout=wait) if wait > 0 else self.upgrade_lock.acquire(blocking=False)):
            return self.lock_held("upgrade")
        try:
            full = self.catch_up("upgrade", full)
            stamps = upgrader.stamps()
            if not full and stamps == self.upgrade_stamps:
                return 0
            self.upgrade_stamps = stamps
            read_ver = self.ver_clock.next()
            each = web_sync.item("settings", web_sync.UPGRADE_KEY, upgrader.view(), ver=read_ver)
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next change or full look tries again
                self.upgrade_failed += 1
                self.upgrade_stamps = None
                if self.upgrade_failed == 1 or self.upgrade_failed % 10 == 0:
                    self.runtime.log(f"web upgrade not pushed ({self.upgrade_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.upgrade_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        except Exception as exc:  # noqa: BLE001 - a status that cannot be read stops nothing
            self.runtime.log(f"web upgrade not built: {type(exc).__name__}")
            return 0
        finally:
            self.upgrade_lock.release()

    def push_quota(self, full=False, wait=0.0) -> int:
        """The ``settings`` item ``quota`` (账号与额度, app/web/web_quota.py view, data contract v42), posted on its own as ``push_upgrade``
        is: when a quota snapshot or the refresh record changed (a few stats, from the pass thread each step), on a full pass, and
        before the ack of a ``quota_refresh`` operation, and from the reading's own thread as each of its sides ends (``wait``:
        seconds it waits for another thread's push; app/web/web_quota.py Refresher). Nothing while there is no source and never was one; a source gone after one
        was pushed pushes ``sources: []``, so the page drops its tab. A page older than v42 refuses the key: logged the first time
        and every tenth. How many went."""
        state = getattr(self.env, "state_dir", None)
        if not state:
            return 0
        if not (self.quota_lock.acquire(timeout=wait) if wait > 0 else self.quota_lock.acquire(blocking=False)):
            return self.lock_held("quota")
        try:
            full = self.catch_up("quota", full)
            stamps = web_quota.stamps(state)
            if not full and stamps == self.quota_stamps:
                return 0
            self.quota_stamps = stamps
            read_ver = self.ver_clock.next()
            data = web_quota.view(state)
            if not data["sources"] and ("settings", web_sync.QUOTA_KEY) not in self.sent:
                return 0
            each = web_sync.item("settings", web_sync.QUOTA_KEY, {**data, "at": 0}, ver=read_ver)  # ``at`` moves each time: not part of the rev.
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            each["data"]["at"] = data["at"]
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next change or full look tries again
                self.quota_failed += 1
                self.quota_stamps = None
                if self.quota_failed == 1 or self.quota_failed % 10 == 0:
                    self.runtime.log(f"web quota not pushed ({self.quota_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.quota_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        except Exception as exc:  # noqa: BLE001 - snapshots that cannot be read stop nothing
            self.runtime.log(f"web quota not built: {type(exc).__name__}")
            return 0
        finally:
            self.quota_lock.release()

    def push_usage_detail(self, now, full=False) -> bool:
        """The ``settings`` item ``usage_detail`` (用量明细, app/web/web_settings.py usage_detail, data contract v51), posted on its own from
        a thread of its own (``post_usage_detail``): on a full pass at most once every DETAIL_SECONDS. It is the biggest item (the 用量
        page's days by topic and model), read from every job record of the 90 days and every topic.json they name: its first read after
        a restart takes some ten seconds on a network disk, which holds up no other push this way. Whether a thread started (none while
        one is under way)."""
        if (not full or getattr(self.ops, "web_settings", None) is None or getattr(self.env, "settings", None) is None
                or now - self.detail_at < DETAIL_SECONDS):
            return False
        if not self.detail_lock.acquire(blocking=False):
            return False
        self.detail_at = now

        def run():
            try:
                self.post_usage_detail(now)
            finally:
                self.detail_lock.release()
        threading.Thread(target=run, name="web-usage-detail", daemon=True).start()
        return True

    def post_usage_detail(self, now) -> int:
        """``push_usage_detail``'s thread: 用量明细 built and posted when it changed. A page older than v51 refuses the key: logged the
        first time and every tenth, tried again DETAIL_SECONDS later, holding up nothing else. How many went (0 or 1)."""
        try:
            read_ver = self.ver_clock.next()
            data = self.ops.web_settings.usage_detail(now)
            each = web_sync.item("settings", web_sync.USAGE_DETAIL_KEY, {**data, "at": 0}, ver=read_ver)  # ``at`` moves each time: not part of the rev.
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            each["data"]["at"] = data["at"]
            body = {"items": [each], "deleted": []}
            size = len(json.dumps(body, ensure_ascii=False).encode())
            try:
                if size > self.client.body_bytes():  # The page would refuse it: its 用量 page goes on without the detail.
                    raise ValueError(f"{size} bytes, more than the page takes")
                self._post_upsert(body)
            except Exception as exc:  # noqa: BLE001 - logged; tried again DETAIL_SECONDS later
                self.detail_failed += 1
                if self.detail_failed == 1 or self.detail_failed % 10 == 0:
                    self.runtime.log(f"web usage detail not pushed ({self.detail_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.detail_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        except Exception as exc:  # noqa: BLE001 - records that cannot be read stop nothing
            self.runtime.log(f"web usage detail not built: {type(exc).__name__}")
            return 0

    def home_files_due(self, full=False) -> bool:
        """The ``settings`` item ``home_files`` (主目录的文件, app/web/web_settings.py home_files, data contract v52), from the pass: when
        what it is built from moved (app/web/web_settings.py ``home_files_stamps``: the home's files stamped at most every
        HOME_SECONDS), on a full pass, or after a push that found its lock held, built and posted in a thread of its own
        (``push_home_files``), so a read of AGENTS.md on the network disk holds up no other item. Whether a thread started."""
        builder = getattr(self.ops, "web_settings", None)
        if builder is None or getattr(self.env, "settings", None) is None or self.home_files_running:
            return False
        try:
            moved = builder.home_files_stamps() != self.home_files_stamps
        except Exception as exc:  # noqa: BLE001 - the next pass looks again
            self.runtime.log(f"web home files not looked at: {type(exc).__name__}")
            return False
        if not (full or moved or "home files" in self.held):
            return False
        self.home_files_running = True

        def run():
            try:
                self.push_home_files(full=full)
            finally:
                self.home_files_running = False
        threading.Thread(target=run, name="web-home-files", daemon=True).start()
        return True

    def push_home_files(self, full=False, wait=0.0) -> int:
        """The ``settings`` item ``home_files`` (HomeFiles: AGENTS.md's text and its owner's part, the snapshots, the log, the
        repositories' previews, the last save's outcome) posted on its own when what it is built from moved and its hash with it:
        from ``home_files_due``'s thread, and from the inbox thread before the ack of a ``home_file_save``, ``home_file_restore``,
        ``repo_rules_peek`` or ``home_snapshot_peek`` (``wait``: seconds it waits for the other thread's). A page older than v52 refuses the key: logged
        the first time and every tenth, tried again on a change or a full pass. How many went (0 or 1)."""
        builder = getattr(self.ops, "web_settings", None)
        if builder is None or getattr(self.env, "settings", None) is None:
            return 0
        if not (self.home_files_lock.acquire(timeout=wait) if wait > 0 else self.home_files_lock.acquire(blocking=False)):
            return self.lock_held("home files")
        try:
            full = self.catch_up("home files", full)
            stamps = builder.home_files_stamps()
            if not full and stamps == self.home_files_stamps:
                return 0
            read_ver = self.ver_clock.next()
            data = builder.home_files()
            self.home_files_stamps = stamps
            if data is None:
                return 0
            each = web_sync.item("settings", web_sync.HOME_FILES_KEY, data, ver=read_ver)
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; a change or the next full pass tries again
                self.home_files_failed += 1
                if not (isinstance(exc, WebError) and 400 <= exc.status < 500 and exc.status != 429):
                    self.home_files_stamps = None
                if self.home_files_failed == 1 or self.home_files_failed % 10 == 0:
                    self.runtime.log(f"web home files not pushed ({self.home_files_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.home_files_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            self.sent_changed = True
            return 1
        except Exception as exc:  # noqa: BLE001 - a home that cannot be read stops nothing
            self.runtime.log(f"web home files not built: {type(exc).__name__}")
            return 0
        finally:
            self.home_files_lock.release()

    def push_archive(self, chat, archived) -> int:
        """The ``settings`` item ``topic_archive`` (历史话题目录, data contract v68): skip rebuilding when ``archived`` matches
        the last pushed snapshot without re-sorting or hashing on every pass tick."""
        state = getattr(self.env, "state_dir", None)
        if not state or not chat or not self.page_says(web_sync.ARCHIVE_FROM):
            return 0
        if self.archive_snapshot is not None and archived == self.archive_snapshot:
            return 0
        read_ver = self.ver_clock.next()
        butler, names, rows = butler_topic_id(chat), {}, {}
        newest = sorted(((at, topic) for topic, at in archived.items() if topic != butler), reverse=True)
        for at, topic in newest[:ARCHIVE_MOST]:
            kept = self.archive_rows.get(topic)
            if kept is not None and kept[0] == at:
                rows[topic] = kept
                continue
            label, title = board_read.topic_label(state, topic)
            found = projects.topic_project(state, topic)
            if found is not None and found.id not in names:
                names[found.id] = str(projects.read_record(state, found.id).get("name") or "")
            project = names[found.id] if found is not None else ""
            if found is not None and found.role == projects.LEAD:
                title = f"{project or '专项'} · 负责人"
            essence = str(topic_gist.read(state, topic).get("essence") or "")
            rows[topic] = (at, {"key": topic, "number": int(label[1:]) if label[1:].isdigit() else None, "title": title,
                                "project": project, "at": at,
                                "essence": essence if len(essence) <= ARCHIVE_ESSENCE_CHARS else essence[:ARCHIVE_ESSENCE_CHARS - 1] + "…"})
        self.archive_rows = rows
        data = {"topics": [rows[topic][1] for _, topic in newest[:ARCHIVE_MOST]], "cut": max(0, len(newest) - ARCHIVE_MOST)}
        each = web_sync.item("settings", web_sync.ARCHIVE_KEY, data, ver=read_ver)
        snapshot = dict(archived)
        if self.sent.get((each["type"], each["key"])) == each["rev"]:
            self.archive_snapshot = snapshot
            self.archive_stamp = each["rev"]
            return 0
        try:
            self.upsert({"items": [each], "deleted": []})
        except Exception as exc:  # noqa: BLE001 - logged; the next pass tries again
            self.archive_failed += 1
            if self.archive_failed == 1 or self.archive_failed % 10 == 0:
                self.runtime.log(f"web topic archive not pushed ({self.archive_failed}): {type(exc).__name__}: {self.why(exc)}")
            return 0
        self.archive_failed, self.archive_snapshot, self.archive_stamp = 0, snapshot, each["rev"]
        with self.backlog_lock:
            self.mark_sent([each])
        return 1

    def push_ledger(self, chat, now, archived) -> int:
        """The ``settings`` item ``topic_ledger`` (编号总账, data contract v98): where every T number went, counted once a pass
        ended (web_ledger.take), the counts alone. The page's topics are those the pass left pushed, the 历史话题目录's those it
        left off (``archived``). Pushed when a count moved; waits for a page that says v98 (none has said one before the first
        answer), and one that failed is tried again at the next pass's end."""
        if not self.page_says(web_sync.LEDGER_FROM):
            return 0
        self.ledger_at, self.ledger_due = now, False
        with self.shared.lock:
            on_page = {key for kind, key in self.shared.pushed_topics if kind == "topic"}
        try:
            ledger, self.ledger_facts = web_ledger.take(self.env.state_dir, chat, on_page, set(archived), self.ledger_facts)
        except OSError as exc:
            self.runtime.log(f"web topic ledger not counted: {type(exc).__name__}: {exc}")
            return 0
        each = web_sync.item("settings", web_sync.LEDGER_KEY, ledger.as_item(), ver=self.ver_clock.next())
        if self.sent.get((each["type"], each["key"])) == each["rev"]:
            return 0
        try:
            self.upsert({"items": [each], "deleted": []})
        except Exception as exc:  # noqa: BLE001 - logged; the next pass's end tries again
            self.ledger_at = None
            self.runtime.log(f"web topic ledger not pushed: {type(exc).__name__}: {self.why(exc)}")
            return 0
        with self.backlog_lock:
            self.mark_sent([each])
        return 1

    def push_plugins(self, full=False, force=False, wait=0.0) -> int:
        """Plugin Center ``settings`` items (``plugin:index`` and ``plugin:item:<id>``, data contract v80/v81):
        ``plugins_lock`` only guards short in-memory state checks and updates; both ``builder.stamps()`` /
        ``builder.build_all()`` and HTTP ``upsert`` run outside the lock so slow disk or network I/O never
        causes lock contention or ``plugins skipped`` noise."""
        if not self.env.state_dir or not self.page_says(web_sync.PLUGINS_FROM):
            return 0
        lock_wait = wait if wait > 0 else (PLUGINS_LOCK_WAIT if force else 0.0)
        if not (self.plugins_lock.acquire(timeout=lock_wait) if lock_wait > 0 else self.plugins_lock.acquire(blocking=False)):
            return self.lock_held("plugins")
        try:
            caught = self.catch_up("plugins", full)
            clock = time.monotonic()
            if not force and clock < self.plugins_wait:
                return 0
            if not force and self.plugins_building > 0:
                if full or caught:
                    self.plugins_stamps = None
                return 0
            prev_stamps = self.plugins_stamps
            self.plugins_building += 1
        finally:
            self.plugins_lock.release()
        bundle = getattr(self.bundle_local, "bundle", None)
        try:
            builder = self.ops.web_plugins
            stamps = builder.stamps()
            if not (force or caught or full or prev_stamps is None or stamps != prev_stamps):
                return 0
            read_ver = self.ver_clock.next()
            built = builder.build_all()
            with self.backlog_lock:
                had = [key for kind, key in list(self.sent) if kind == "settings" and web_sync.PLUGIN_KEY_RE.match(key)]
                items = [web_sync.item("settings", key, data, ver=read_ver) for key, data in built.items()]
                detail_items = [
                    each for each in items
                    if each["key"] != web_plugins.INDEX_KEY and self.sent.get(("settings", each["key"])) != each["rev"]
                ]
                index_items = [
                    each for each in items
                    if each["key"] == web_plugins.INDEX_KEY and self.sent.get(("settings", each["key"])) != each["rev"]
                ]
            gone = [{"type": "settings", "key": key, "ver": read_ver} for key in had if key not in built]
            if not detail_items and not index_items and not gone:
                with self.plugins_lock:
                    self.plugins_stamps = stamps
                return 0
            if not gone and bundle is not None and bundle.mode == "ack" and self.carry(detail_items + index_items)[1]:
                with self.backlog_lock:
                    self.mark_sent(detail_items + index_items)
                self.sent_changed = True
                with self.plugins_lock:
                    self.plugins_failed, self.plugins_wait, self.plugins_stamps = 0, 0.0, stamps
                return len(detail_items) + len(index_items)
            # Mark stamps before HTTP so background pass ticks with unchanged stamps skip rebuilding during network I/O.
            with self.plugins_lock:
                self.plugins_stamps = stamps
        except Exception as exc:  # noqa: BLE001 - a plugin snapshot error must not halt other sync loops
            with self.plugins_lock:
                self.plugins_failed += 1
                self.plugins_wait = time.monotonic() + min(CENTER_WAIT * 2 ** (self.plugins_failed - 1), CENTER_WAIT_MAX)
                failed = self.plugins_failed
            if failed == 1 or failed % 10 == 0:
                self.runtime.log(f"web plugins not built ({failed}): {type(exc).__name__}")
            return 0
        finally:
            with self.plugins_lock:
                self.plugins_building = max(0, self.plugins_building - 1)
        try:
            push_ctx = self.client.urgent() if force else contextlib.nullcontext()
            with push_ctx:
                for batch in web_sync.batches(detail_items, self.client.batch_bytes()):
                    self.upsert({"items": batch, "deleted": []}, carry=False)
                    with self.backlog_lock:
                        self.mark_sent(batch)
                    self.sent_changed = True
                if index_items or gone:
                    self.upsert({"items": index_items, "deleted": gone}, carry=False)
            if not gone and bundle is not None and bundle.mode == "probe":
                self.carry(detail_items + index_items)
            with self.backlog_lock:
                self.mark_sent(index_items)
                now_mono = time.monotonic()
                for each in gone:
                    name = ("settings", each["key"])
                    self.sent.pop(name, None)
                    if read_ver > self.sent_ver.get(name, 0):
                        self.sent_ver[name] = read_ver
                        self.sent_ver_at[name] = now_mono
                        self.ver_clock.raise_floor(read_ver)
            self.sent_changed = True
        except Exception as exc:  # noqa: BLE001 - logged; retried with backoff
            with self.plugins_lock:
                self.plugins_failed += 1
                if self.plugins_stamps == stamps:
                    self.plugins_stamps = None
                self.plugins_wait = clock + min(CENTER_WAIT * 2 ** (self.plugins_failed - 1), CENTER_WAIT_MAX)
                failed = self.plugins_failed
            if failed == 1 or failed % 10 == 0:
                self.runtime.log(f"web plugins not pushed ({failed}): {type(exc).__name__}: {self.why(exc)}")
            return 0
        with self.plugins_lock:
            self.plugins_failed, self.plugins_wait = 0, 0.0
        return len(detail_items) + len(index_items) + len(gone)

    def push_schedules(self, chat, full=False) -> int:
        """The ``settings`` item ``schedules`` (周期任务, app/panels/schedules.py view, data contract v48), posted on its own as ``push_quota`` is:
        when a schedule's record changed (a stat each), once a minute (the state of a run's turn, the next time's words), on a full pass
        and before the ack of a ``schedule_save`` or ``schedule_remove``. Nothing while there is no schedule and never was one (the page
        draws an empty 周期任务 from ``ops``); with the switch off it is ``{on: false}`` once, if it was pushed. A page older than v48
        refuses the key: logged the first time and every tenth. How many went."""
        state = getattr(self.env, "state_dir", None)
        if not state or not chat:
            return 0
        if not self.schedules_lock.acquire(blocking=False):
            return self.lock_held("schedules")
        try:
            full = self.catch_up("schedules", full)
            now = time.time()
            on = schedules.records.enabled()
            stamps = (on, schedules.records.stamps(state) if on else (), int(now // 60))
            if not full and stamps == self.schedules_stamps:
                return 0
            self.schedules_stamps = stamps
            if (not on or not stamps[1]) and ("settings", web_sync.SCHEDULES_KEY) not in self.sent:
                return 0
            read_ver = self.ver_clock.next()
            data = schedules.view(state, chat, now)
            each = web_sync.item("settings", web_sync.SCHEDULES_KEY, data, ver=read_ver)
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next change or full look tries again
                self.schedules_failed += 1
                self.schedules_stamps = None
                if self.schedules_failed == 1 or self.schedules_failed % 10 == 0:
                    self.runtime.log(f"web schedules not pushed ({self.schedules_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.schedules_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        except Exception as exc:  # noqa: BLE001 - records that cannot be read stop nothing
            self.runtime.log(f"web schedules not built: {type(exc).__name__}")
            return 0
        finally:
            self.schedules_lock.release()

    def push_report(self, full=False) -> int:
        """The ``settings`` item ``usage_report`` (用量战报, data contract v99): ``latest.json`` as app/panels/usage_report.py's thread
        last wrote it (six periods, recomputed every 15 minutes), posted on its own when that file moved (one stat) or on a full pass.
        Never to a page older than REPORT_FROM, which refuses the key and the batch with it. How many went."""
        state = getattr(self.env, "state_dir", None)
        if not state or not self.page_says(web_sync.REPORT_FROM):
            return 0
        if not self.report_lock.acquire(blocking=False):
            return self.lock_held("usage_report")
        try:
            full = self.catch_up("usage_report", full)
            try:
                stat = (usage_report.folder(state) / usage_report.LATEST).stat()
            except FileNotFoundError:
                return 0  # The report thread's first step writes it, a minute or so after the Bridge starts.
            stamp = (stat.st_mtime_ns, stat.st_size)
            if not full and stamp == self.report_stamp:
                return 0
            self.report_stamp = stamp
            each = web_sync.item("settings", web_sync.REPORT_KEY, usage_report.cached(state), ver=self.ver_clock.next())
            if self.sent.get((each["type"], each["key"])) == each["rev"]:
                return 0
            try:
                self.upsert({"items": [each], "deleted": []})
            except Exception as exc:  # noqa: BLE001 - logged; the next change or full look tries again
                self.report_failed += 1
                self.report_stamp = None
                if self.report_failed == 1 or self.report_failed % 10 == 0:
                    self.runtime.log(f"web usage report not pushed ({self.report_failed}): {type(exc).__name__}: {self.why(exc)}")
                return 0
            self.report_failed = 0
            with self.backlog_lock:
                self.mark_sent([each])
            return 1
        finally:
            self.report_lock.release()

    # -- inbox ----------------------------------------------------------------------------------------------------------

    def inbox_once(self) -> int:
        """Fetch the page's operations and hand each to its lane (``OpLanes``: in order within a topic, side by side across topics),
        which does it, acknowledges it at once and only then runs what it left for after the acknowledgement (``after_ack``: the
        new task's card, the notices) and pushes what it touched (``touch_soon``). This step does not wait for what it handed out
        (OP_WAIT, none): the next ask names the operations still being done (``skip``, K6) and goes at once, so the page holds it
        for the next click; a page that does not know ``skip`` hands them out again, and the next ask then waits a short backoff
        (``inbox_pause``). How many were new.

        The ledger has each before it is done (``take``): one of a step left behind that is still running is skipped (``inflight``)
        and acknowledged by that step when it ends, with its real outcome; one taken and never finished by this process (a restart)
        is failed as uncertain and never done again. With ``wait`` (INBOX_WAIT) a page that knows it (``waited`` in its answer,
        data contract: docs/web.md 更快的取数) holds the request until an operation comes; an older page answers at once, and the
        next ask waits poll_seconds as before."""
        if not self.env.state_dir:
            return 0
        try:
            base = self.client.settings().base_url
        except ValueError:
            base = ""  # No page configured: the request below fails with what is wrong with it, nothing is taken.
        if self.ledger is None or self.ledger.base_url != base:
            self.ledger = web_sync.Ledger(self.env.state_dir, base)
            if self.ledger.dropped:
                self.runtime.log(f"web sync inbox: the page's address changed; the {self.ledger.dropped} operations taken from the "
                                 "old page are forgotten and its operations are asked for from the start")
        ledger = self.ledger
        with self.inflight_lock:
            doing = list(self.inflight_seq.values())
        after = ledger.after()
        lookback = "&lookback=1" if after > 0 else ""
        with self.client.urgent():
            data = self._request_with_429_retry(
                "GET",
                f"/sync/inbox?after={after}&limit=100&wait={INBOX_WAIT:g}{lookback}{web_sync.skip_param(doing)}",
            )
        fetched = time.time()
        top = data.get("max_seq")
        if isinstance(top, int) and not isinstance(top, bool) and 0 <= top < after:
            # The page's database is behind what was taken from it (rebuilt, or restored from a backup): asking after ``after`` would
            # never get its operations. A page from before ``max_seq`` does not say it; nothing changes for it.
            forgot = ledger.restart()
            self.runtime.log(f"web sync inbox: the page's newest operation is #{top}, below #{after} taken before (its database was "
                             f"rebuilt or restored); {forgot} seqs forgotten, asking from the start")
        late, late_data_ops, handed, fresh, busy = [], [], [], 0, False
        for row in data.get("items") or ():
            op_id, seq = str(row.get("op_id") or ""), row.get("seq")
            if not op_id or not isinstance(seq, int) or isinstance(seq, bool):
                continue
            readonly_op = self.is_readonly_plugin_op(row)
            mem_only_op = self.is_memory_only_ledger_op(row)
            with self.inflight_lock:
                if op_id in self.inflight:
                    busy = True
                    continue  # Being done (a lane, or a step left behind): it is acknowledged when it ends.
                if readonly_op:
                    # Idempotent read-only plugin queries stay in memory-only inflight tracking to avoid disk ledger writes.
                    known = None
                    self.inflight[op_id] = time.monotonic()
                    self.inflight_seq[op_id] = seq
                else:
                    known = ledger.get(op_id)
                    if known is None:
                        ledger.take(op_id, seq, persist=not mem_only_op)
                        self.inflight[op_id] = time.monotonic()
                        self.inflight_seq[op_id] = seq
            if known is None:
                fresh += 1
                handed.append(self.op_lanes.put(self.lane_of(row), functools.partial(self.do_op, row, fetched)))
                continue
            if known.get("state") == "received":
                ledger.finish(op_id, "failed", "这条执行到一半没有结果（Covey 重启或卡住了），结果不确定，没有重发")
            saved = ledger.get(op_id)
            entry = {"seq": seq, "op_id": op_id, "state": saved["state"], "message": saved["message"], "kind": str(row.get("kind") or "")}
            if row.get("kind") == "steps_fetch" and saved["state"] == "done":
                if ledger.replay_failures(op_id) >= LATE_STEPS_MAX_RETRIES:
                    entry["state"] = "failed"
                    entry["message"] = "刚才发送完整步骤多次失败，暂时只能查看已同步步骤，请重试"
                    ledger.finish(op_id, entry["state"], entry["message"])
                else:
                    re_state, re_msg = self.ops.run(row)
                    re_data = self.ops.pop_op_data(op_id)
                    if re_state == "done" and isinstance(re_data, dict):
                        if re_msg != saved["message"]:
                            ledger.finish(op_id, "done", re_msg)
                        late_data_ops.append(("steps_fetch", seq, op_id, "done", re_data))
                        continue
                    entry["state"] = "failed"
                    entry["message"] = re_msg if re_state == "failed" else "刚才发送完整步骤时网络波动，请重试"
                    ledger.finish(op_id, entry["state"], entry["message"])
            elif row.get("kind") == "artifact_fetch" and saved["state"] == "done":
                # What it read went with the ack that did not arrive and is not kept: the page is told to open it again.
                entry["state"] = "failed"
                entry["message"] = "刚才送产物内容时网络断了一下，请再点一次"
                ledger.finish(op_id, entry["state"], entry["message"])
            elif row.get("kind") == "note_op" and saved["state"] == "done":
                saved_data = saved.get("data") if isinstance(saved.get("data"), dict) else None
                if saved_data is None:
                    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                    if str(payload.get("action") or "").strip() == "fetch":
                        re_state, re_msg = self.ops.run(row)
                        re_data = self.ops.pop_op_data(op_id)
                        if re_state == "done" and isinstance(re_data, dict):
                            saved_data = re_data
                            ledger.finish(op_id, "done", re_msg, data=re_data)
                if isinstance(saved_data, dict):
                    if ledger.replay_failures(op_id) >= LATE_STEPS_MAX_RETRIES:
                        entry["state"] = "failed"
                        entry["message"] = "刚才补发笔记回执多次失败，请刷新笔记后重试"
                        ledger.finish(op_id, entry["state"], entry["message"])
                    else:
                        late_data_ops.append(("note_op", seq, op_id, "done", saved_data))
                        continue
            late.append(entry)
        self.inbox_busy = self.inbox_busy + 1 if busy else 0
        if doing and (data.get("skipping") is True) != self.inbox_skips:
            self.inbox_skips = data.get("skipping") is True
            self.runtime.log(f"web sync inbox: the page {'skips' if self.inbox_skips else 'does not skip'} what is still being done")
        if late:  # Done before and not acknowledged (the page did not take the ack), or failed as uncertain just now.
            try:
                with self.client.urgent():
                    self._request_with_429_retry("POST", "/sync/ack", {"results": late})
            except WebError:
                self.inbox_ack_failed += 1
                self.inbox_waited = False
                raise
            ledger.acked([each["op_id"] for each in late])
        late_ack_failed = False
        next_fail = self.inbox_ack_failed + 1
        should_log = next_fail == 1 or next_fail % 10 == 0
        logged_step_fail = False
        for op_kind, op_seq, op_key, op_state, op_payload in late_data_ops:
            # Reuse the regular ack path so replayed steps_fetch/note_op payloads keep full data and isolated error handling.
            ok = self.ack(
                op_kind,
                op_seq,
                op_key,
                op_state,
                ledger,
                None,
                data=op_payload,
                log_fail=should_log and not logged_step_fail,
            )
            if not ok:
                late_ack_failed = True
                logged_step_fail = True
                ledger.note_replay_failure(op_key)
        if late_ack_failed:
            self.inbox_ack_failed = next_fail
        elif self.inbox_ack_failed:
            self.runtime.log("web sync inbox late ack recovered")
            self.inbox_ack_failed = 0
        # Held by the page until an operation came: ask again at once. Not when it answered because of one still being done here
        # or when a late ack could not be delivered (the row stays unacked on the page and would immediately return waited:true).
        self.inbox_waited = data.get("waited") is True and not busy and not late_ack_failed
        if OP_WAIT > 0:
            deadline = time.monotonic() + OP_WAIT
            for done in handed:
                if not done.wait(max(0.0, deadline - time.monotonic())):
                    break
        chat = self.runtime.access.owner_space()
        if chat and hasattr(self.ops, "drain_queued_inputs"):
            try:
                drained = self.ops.drain_queued_inputs(Path(self.env.state_dir), chat)
                for tk in drained:
                    self.collector.touch(tk)
            except Exception as exc:  # noqa: BLE001 - never block inbox polling
                self.runtime.log(f"web sync queued input drain failed: {type(exc).__name__}")
        return fresh

    @staticmethod
    def is_readonly_plugin_op(row) -> bool:
        """Whether ``row`` is an idempotent read-only ``plugin_op`` that can bypass persistent inbox ledger disk writes."""
        if row.get("kind") != "plugin_op":
            return False
        payload = row.get("payload")
        action = str(payload.get("action") or "").strip() if isinstance(payload, dict) else ""
        return action in web_plugins.READ_ACTIONS

    @staticmethod
    def is_memory_only_ledger_op(row) -> bool:
        """Whether ``row`` is an idempotent read-only op tracked in-memory for replay guards without writing inbox files."""
        kind = row.get("kind")
        if kind in ("steps_fetch", "im_assist"):
            return True
        if kind == "note_op":
            payload = row.get("payload")
            action = str(payload.get("action") or "").strip() if isinstance(payload, dict) else ""
            return action == "fetch" or action in notes.DOC_READ_ACTIONS
        return False

    @staticmethod
    def lane_of(row) -> str:
        """The lane of an operation: its topic's, its project's, ``upgrade``'s own (its check takes a minute: no setting waits for it),
        else the one of the chat-wide ones (settings, launch, tidy, memory)."""
        if row.get("kind") == "upgrade":
            return "upgrade"
        if row.get("kind") == "share_doc":
            return "share_doc"
        if row.get("kind") == "plugin_op":
            payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
            action = str(payload.get("action") or "").strip()
            if action == "im_media":  # A picture takes seconds to fetch and send up: not in front of the chat's reads.
                return "plugin-media"
            if action in ("im_avatars", "im_emojis"):  # Small pictures by batch: neither in front of the chat's reads nor of its pictures.
                return "plugin-avatar"
            if action == "im_mark_read":  # A local read cursor (milliseconds): not behind a send with attachments (up to 90 s).
                return "plugin-mark-read"
            if action == "im_link_preview":  # Links coming into view, about a second each on the platform: one batch at a time,
                return "plugin-preview"  # behind none of the owner's clicks and holding none of them up.
            if (
                (action == "im_chats" and payload.get("since_rev") and not payload.get("force_refresh"))
                or (action == "im_messages" and payload.get("after_msg_id"))
                or (action in ("im_threads", "im_thread_messages") and payload.get("after_thread_pos") is not None)
                # The read counts under a page of messages; who read one message is a click and stays in plugin-read.
                or (action == "im_read_state" and not payload.get("detail_msg_id"))
            ):
                return "plugin-poll"  # The chat page's quiet refreshes: what the owner just clicked does not wait behind them.
            return "plugin-read" if action in web_plugins.READ_ACTIONS else "plugins"
        if row.get("kind") == "note_op":
            payload = row.get("payload")
            action = str(payload.get("action") or "").strip() if isinstance(payload, dict) else ""
            if action in notes.DOC_ACTIONS:
                return "note_doc"
            if action in notes.DOC_READ_ACTIONS:
                return "note_view"
            scope = str(payload.get("scope") or "").strip() if isinstance(payload, dict) else ""
            target = str(row.get("topic_key") or "") if scope == "topic" else str(row.get("project_key") or "")
            return f"note:{scope}:{target}"
        if row.get("kind") == "steps_fetch":
            return "read:" + str(row.get("topic_key") or "")
        if row.get("kind") == "artifact_fetch":  # Reads and uploads up to 20 MB: one at a time, behind no chat's operation.
            return "artifact-read"
        if row.get("kind") == "im_assist":
            return "im-assist"
        if row.get("topic_key"):
            return "topic:" + str(row["topic_key"])
        if row.get("project_key"):
            return "project:" + str(row["project_key"])
        return "chat"

    def do_op(self, row, fetched) -> None:
        """One operation in its lane: done, written down, acknowledged, then its follow-ups and the push of what it touched.
        A content-free line says where its seconds went (``wait``: from the page's row to this fetch, by the two clocks)."""
        ledger, op_id, seq, kind = self.ledger, str(row["op_id"]), row["seq"], str(row.get("kind") or "")
        readonly_op = self.is_readonly_plugin_op(row)
        if kind in AFTER_ANSWER:
            with self.inflight_lock:
                answering = self.answer_follow_ups.get(self.lane_of(row))
            if answering is not None and not answering.wait(ANSWER_WAIT):
                self.runtime.log(f"web op {kind} seq={seq} goes on: the answer before it has not queued its turn in {ANSWER_WAIT} s")
        began = time.monotonic()
        queued = (began - self.inflight.get(op_id, began)) * 1000
        bundle = None
        touched = []
        later = []
        ran = began
        touched_started = False
        try:
            with card_lanes.collecting() as later:
                state, message = self.ops.run(row)
            op_data = self.ops.pop_op_data(op_id)
            raw_msg = str(message)
            clipped_msg = raw_msg[:499] + "…" if len(raw_msg) > 500 else raw_msg
            if not readonly_op:
                ledger.finish(op_id, state, message, data=op_data if kind == "note_op" and isinstance(op_data, dict) else None)
            ran = time.monotonic()
            if kind == "plugin_op":
                if self.ops.pop_plugin_push(op_id):
                    mode = self.ack_mode()
                    bundle = AckBundle(mode) if mode else None
                    self.bundle_local.bundle = bundle
                    try:
                        with self.client.urgent():
                            self.before_ack(kind, row)
                    finally:
                        self.bundle_local.bundle = None
            elif kind == "note_op":
                patch_target = self.ops.pop_note_patch(op_id)
                if patch_target is not None and state == "done":
                    note_scope, note_key = patch_target
                    if note_scope == "topic":
                        touched = [note_key]
                        self.collector.touch(note_key)
                        with self.touch_lock:
                            self.touch_marks[note_key] = (kind, seq, ran)
                    else:
                        with self.shared.lock:
                            self.shared.generation += 1
                    self.wake.set()
                    mode = self.ack_mode()
                    bundle = AckBundle(mode) if mode else None
                    self.bundle_local.bundle = bundle
                    try:
                        with self.client.urgent():
                            if note_scope == "topic":
                                self.patch_topic(note_key, kind)
                            else:
                                self.patch_projects([note_key], kind)
                    finally:
                        self.bundle_local.bundle = None
            elif kind not in ("steps_fetch", "share_doc", "artifact_fetch", "im_assist"):
                touched = [str(row["topic_key"])] if row.get("topic_key") else []
                payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
                # 切回原模型 is a settings row whose option is the topic it rebinds (app/web/web_settings.py apply_worker), sent
                # with or without that topic_key: pushed with the ack as a switch is, or the bar stays until the next full pass.
                restored = (str(payload.get("option") or "") if kind == "settings" and state == "done"
                            and payload.get("kind") == WORKER_BACKUP_RESTORE else "")
                if restored and restored not in touched:
                    touched.append(restored)
                opened = self.ops.opened_topic(row)
                if opened:  # Else the page waits a minute for the topic it has just opened.
                    touched.append(opened)
                if row.get("project_key") or kind in ("say", "stop", *PROJECT_PATCHES):
                    with self.shared.lock:  # It may have changed a project or a collaboration: the touch reads them again.
                        self.shared.generation += 1
                if state == "done" and row.get("topic_key"):
                    if kind == "seen":
                        self.shared.mark_seen(str(row["topic_key"]))
                    elif kind == "dismiss":
                        self.shared.mark_dismissed(str(row["topic_key"]))
                self.expect_images(row, touched)
                for topic in touched:
                    self.collector.touch(topic)
                with self.touch_lock:
                    for topic in touched:
                        self.touch_marks[topic] = (kind, seq, ran)
                self.wake.set()  # The quick look builds what the operation touched now, not at its next tick.
                mode = self.ack_mode()
                bundle = AckBundle(mode) if mode else None
                self.bundle_local.bundle = bundle
                try:
                    with self.client.urgent():
                        if kind in BEFORE_ACK:
                            self.before_ack(kind, row)  # The page reads the new settings, the tidy list, the memory when it sees done.
                        if kind == "answer":
                            # Only the question before the ack: its topic goes up with the touch, built beside the ack.
                            asked = self.push_question(row)
                            if asked and asked not in touched:
                                touched.append(asked)
                                self.collector.touch(asked)
                                with self.touch_lock:
                                    self.touch_marks[asked] = (kind, seq, ran)
                        if kind == "launch" and state == "done" and opened:
                            self.patch_topic(opened, kind)
                        if kind in PATCHES and state == "done" and row.get("topic_key"):
                            self.patch_topic(str(row["topic_key"]), kind)
                        if restored:
                            self.patch_topic(restored, "switch")  # Its binding and bar as topic.json now says (a light patch).
                        touched_pids = self.ops.pop_touched_projects(op_id)
                        if state == "done" and touched_pids and (kind in PROJECT_PATCHES or kind == "say"):
                            self.patch_projects(touched_pids, kind)
                finally:
                    self.bundle_local.bundle = None
            pushed = time.monotonic()
            if touched:
                touched_started = True
                # Start building touched topics in parallel with the /sync/ack round-trip instead of waiting for ack to return.
                self.touch_soon(touched)
            self.ack(kind, seq, op_id, state, ledger, bundle, data=op_data, message=clipped_msg, skip_ledger=readonly_op)
            acked = time.monotonic()
            written = epoch_seconds(row.get("created_at")) if row.get("created_at") else None
            wait = f"wait={max(0.0, fetched - written) * 1000:.0f}ms " if written else ""
            rode = f" items={len(bundle.items)}" if bundle is not None and bundle.mode == "ack" and bundle.items else ""
            self.runtime.log(f"web op {kind} seq={seq} {wait}queue={queued:.0f}ms run={(ran - began) * 1000:.0f}ms "
                             f"push={(pushed - ran) * 1000:.0f}ms ack={(acked - pushed) * 1000:.0f}ms{rode}")
        finally:
            self.ops.pop_op_data(op_id)
            self.ops.pop_plugin_push(op_id)
            self.ops.pop_note_patch(op_id)
            with self.inflight_lock:
                self.inflight.pop(op_id, None)
                self.inflight_seq.pop(op_id, None)
            if touched and not touched_started:
                self.touch_soon(touched)
            if later:
                self._dispatch_later(row, kind, seq, ran, touched, later)

    def _dispatch_later(self, row, kind, seq, ran, touched, later) -> None:
        primary = [item for item in later if not item[2]]
        beside = [item for item in later if item[2]]
        if kind == "answer" and primary:
            # An answer's new turn is queued in the topic's ``beside:`` lane, so the topic's next operation need not wait for
            # it: before queuing it the answered task's record turns continued, a write in the jobs folder that waited 33 s on a
            # busy network disk (2026-12-12), and every operation of the topic waited as long. A stop or a switch still waits
            # for it (AFTER_ANSWER). Its card is repainted after it, in the same lane, as before.
            lane, queued_turn = self.lane_of(row), threading.Event()
            with self.inflight_lock:
                self.answer_follow_ups[lane] = queued_turn
            self.put_beside(row, functools.partial(self.answer_follow_up, lane, queued_turn, primary, beside, touched,
                                                   (kind, seq, ran)))
            return
        if primary:
            self.follow_up(primary, touched, (kind, seq, ran))
        if beside:
            self.put_beside(row, functools.partial(card_lanes.run_follow_ups, beside, self.runtime.log))

    def follow_up(self, primary, touched, mark) -> None:
        """An operation's follow-ups (``card_lanes.collecting``), then the push of what they made (an answer's new turn), which
        is said with how long they took once it is on the page (``touched_log``). ``mark``: the operation's (kind, seq, done)."""
        began = time.monotonic()
        card_lanes.run_follow_ups(primary, self.runtime.log)
        if touched:
            with self.touch_lock:
                for topic in touched:
                    self.next_marks[topic] = (*mark, time.monotonic() - began)
            self.touch_soon(touched)  # Without waiting for the independent card repaints.

    def answer_follow_up(self, lane, queued_turn, primary, beside, touched, mark) -> None:
        """An answer's follow-ups in the ``beside:`` lane (``do_op``): its new turn queued (``queued_turn`` set, which a stop
        or a switch of the topic waits for) and pushed, then its card repainted."""
        try:
            self.follow_up(primary, touched, mark)
        finally:
            queued_turn.set()
            with self.inflight_lock:
                if self.answer_follow_ups.get(lane) is queued_turn:
                    del self.answer_follow_ups[lane]
        card_lanes.run_follow_ups(beside, self.runtime.log)

    def put_beside(self, row, work) -> None:
        """``work`` in the ``beside:`` lane of operation ``row``'s lane: waiting for none of its operations nor its touch, but in
        operation order with the other work there: two 不对 in a row redraw the answer card whole, and the earlier one
        finishing last would leave the card showing the memory before the second undo."""
        try:
            self.op_lanes.put("beside:" + self.lane_of(row), work)
        except RuntimeError:
            work()

    def ack_mode(self):
        """How an operation's pushes before its ack go (AckBundle): "ack" when the page writes what an ack carries, "probe" while that
        is not known (or ACK_PROBE_SECONDS after it did not), else None (by /sync/upsert, as before)."""
        if self.ack_items is True:
            return "ack"
        if self.ack_items is None or time.monotonic() >= self.ack_probe_at:
            return "probe"
        return None

    def ack(self, kind, seq, op_id, state, ledger, bundle, data=None, *, log_fail=True, message=None, skip_ledger=False) -> bool:
        """POST /sync/ack of one operation, with the items its pushes left for it (``bundle``, K5). Whether the page wrote them is
        learned from its answer (core/web_sync.py ack_took); items that rode on the ack alone and were not written go by /sync/upsert
        right after, or are taken back (``unbundle``) when that fails too. Returns True once acknowledged in the ledger, or False on
        WebError so callers can back off or bound retries."""
        items = []
        if bundle is not None:
            with self.backlog_lock:  # Skip any bundled item already superseded by a newer ver.
                items = [each for each in bundle.items
                         if self.sent.get((each["type"], each["key"])) == each["rev"]
                         and (not each.get("ver") or each["ver"] >= self.sent_ver.get((each["type"], each["key"]), 0))]
        ack_message = message if skip_ledger else ledger.get(op_id)["message"]
        # ``kind``: the page checks an artifact's content only on an artifact_fetch's ack, without asking its database which (v91).
        entry = {"seq": seq, "op_id": op_id, "state": state, "message": ack_message, "kind": kind}
        if data is not None:
            entry["data"] = data
        body = {"results": [entry], **({"items": items} if items else {})}
        alone = bundle is not None and bundle.mode == "ack"
        try:
            # A first ack goes at once (the inbox's and the ack's own floor in the client keeps the gateway's rate); only the retry
            # after a 429 is spaced from the others retrying, so a burst of them does not hit the gateway again together.
            pace_plugin_ack = kind == "plugin_op" and self.client.is_remote()
            with self.client.urgent():
                try:
                    answer = self.client.request("POST", "/sync/ack", body)
                except WebError as exc:
                    if exc.status == 413 and kind == "steps_fetch" and isinstance(data, dict):
                        answer = self._retry_steps_ack_413(op_id, state, ledger, entry, body)
                    elif exc.status == 429 and not self.runtime.shutdown.wait(self._retry_429_delay(exc, ACK_429_RETRY_WAIT)):
                        if pace_plugin_ack:
                            self.plugin_ack_pacer.wait(self.runtime.shutdown)
                        answer = self.client.request("POST", "/sync/ack", body)
                    elif exc.status in (0, 502, 503, 504) and not self.runtime.shutdown.wait(ACK_RETRY_WAIT):
                        try:
                            answer = self.client.request("POST", "/sync/ack", body)
                        except WebError as retry_exc:
                            if retry_exc.status == 413 and kind == "steps_fetch" and isinstance(data, dict):
                                answer = self._retry_steps_ack_413(op_id, state, ledger, entry, body)
                            else:
                                raise
                    else:
                        raise
        except WebError as exc:  # The page hands the row out again: the next step acknowledges it from the ledger.
            if log_fail:
                self.runtime.log(f"web op {kind} seq={seq} ack failed: {self.why(exc) or type(exc).__name__}")
            if items and alone:
                self.post_after_ack(items)
            return False
        if items:
            self.ack_learned(answer, items if alone else [])
        if not skip_ledger:
            ledger.acked([op_id])
        return True

    def _retry_steps_ack_413(self, op_id, state, ledger, entry, body):
        """Shrink a ``steps_fetch`` ack payload after HTTP 413 so the browser gets a bounded window or clean failure instead of timing out."""
        raw_data = entry.get("data")
        cur_bytes = len(json.dumps(raw_data, ensure_ascii=False).encode("utf-8"))
        targets = []
        half = min(STEPS_ACK_413_FIRST_BYTES, max(STEPS_ACK_413_FLOOR_BYTES, cur_bytes // 2))
        for cap in (half, STEPS_ACK_413_FLOOR_BYTES):
            if cap < cur_bytes and cap not in targets:
                targets.append(cap)
        if not targets:
            targets.append(STEPS_ACK_413_FLOOR_BYTES)
        for cap in targets:
            shrunk = web_turns.shrink_full_process(raw_data, cap)
            if shrunk is None:
                continue
            entry["data"] = shrunk
            entry["message"] = str(shrunk.get("notice") or entry["message"])
            try:
                answer = self.client.request("POST", "/sync/ack", body)
            except WebError as exc:
                if exc.status == 413:
                    raw_data = shrunk
                    continue
                raise
            ledger.finish(op_id, state, entry["message"])
            return answer
        fail_msg = "这一轮的步骤数据超过单次传输上限，暂时只能查看已同步步骤"
        entry.pop("data", None)
        entry["state"] = "failed"
        entry["message"] = fail_msg
        answer = self.client.request("POST", "/sync/ack", body)
        ledger.finish(op_id, "failed", fail_msg)
        return answer

    def ack_learned(self, answer, alone) -> None:
        """What an ack's answer says of the items it carried (K5, core/web_sync.py ack_took, ack_knows): whether the page knows
        them (else asked again ACK_PROBE_SECONDS later); ``alone`` (the items nothing else sent) not written go by /sync/upsert now."""
        knows, took = web_sync.ack_knows(answer), web_sync.ack_took(answer)
        if knows != (self.ack_items is True):
            self.runtime.log(f"web sync ack items: the page {'writes' if knows else 'does not write'} what an ack carries")
        self.ack_items = knows
        if not knows:
            self.ack_probe_at = time.monotonic() + ACK_PROBE_SECONDS
        elif not took:
            self.runtime.log(f"web sync ack items not written: {str(answer.get('items_error') or '')[:80]}")
        if not took and alone:
            self.post_after_ack(alone)

    def post_after_ack(self, items) -> None:
        """Items that rode on an ack the page did not write (or that did not get there) posted on their own; taken back when that fails
        too (``unbundle``): the next look or pass sends them again."""
        try:
            with self.client.urgent():
                for batch in web_sync.batches(items, self.client.batch_bytes()):
                    self._post_upsert({"items": batch, "deleted": []})
        except WebError as exc:
            self.runtime.log(f"web sync ack items not posted: {self.why(exc) or type(exc).__name__}")
            self.unbundle(items)

    def unbundle(self, items) -> None:
        """``items`` were marked the page's and never got there: no longer (``sent``), and whatever built them builds them again on its
        next turn (the settings items' stamps forgotten, a topic's touched)."""
        topics = set()
        with self.backlog_lock:
            for each in items:
                name = (each["type"], each["key"])
                if self.sent.get(name) == each["rev"]:
                    del self.sent[name]
                if each["type"] == "topic":
                    topics.add(each["key"])
                elif each["type"] in ("question", "turn"):
                    topics.add(str((each.get("data") or {}).get("topic_key") or ""))
        self.settings_due, self.tidy_stamps, self.memory_stamps, self.center_stamps = True, None, None, None
        self.upgrade_stamps = self.quota_stamps = self.schedules_stamps = self.home_files_stamps = self.plugins_stamps = None
        self.sent_changed = True
        self.touch_soon(topics)

    def _patch_topic_light(self, topic, kind) -> int | None:
        """Fast metadata-only topic patch reading ``topic.json`` and small metadata files without scanning turns.
        Returns None when no baseline item exists yet so ``patch_topic`` falls back to a full collector build."""
        chat = self.runtime.access.owner_space()
        if not chat or not self.env.state_dir:
            return 0
        with self.backlog_lock:
            base_item = self.topic_items.get(topic)
        if base_item is None or not isinstance(base_item.get("data"), dict):
            return None
        state = Path(self.env.state_dir)
        read_ver = self.ver_clock.next()
        try:
            data = read_object(topic_file(state, topic))
            if not data or not data.get("chat_id"):
                return None
            topic_chat = str(data.get("chat_id") or chat)
            body = dict(base_item["data"])
            kind_val = str(body.get("kind") or "topic")
            plain = kind_val == "topic"
            if plain:
                label, title = board_read.topic_label(state, topic)
                body["title"] = title
                if label[1:].isdigit():
                    body["number"] = int(label[1:])
                if data.get("custom_title"):
                    body["title_custom"] = True
                else:
                    body.pop("title_custom", None)
                pinned = topic_pins.read(state, topic_chat)
                if topic in pinned:
                    body["pinned_at"] = pinned[topic]
                else:
                    body.pop("pinned_at", None)
                if kind == "seen":
                    body["unseen"] = False
                    if body.get("tone") == "result":
                        body["tone"] = "done"
                        body["state"] = "做完"
                elif kind == "dismiss":
                    body["board"] = ""
                by_member = (body.get("started_by") or {}).get("by") == "member"
                board_val = body.get("board") if "board" in body else None
                body["view"] = topic_view(str(body.get("tone") or "idle"), kind=kind_val, board=board_val, by_member=by_member)
            if kind == "switch":
                old_harness = str(body.get("harness") or "")
                harness_id = str(data.get("harness_id") or "") or old_harness
                bound = str(data.get("model") or "")
                if not bound and harness_id == old_harness and not data.get("switches"):
                    bound = str(body.get("model") or "")
                body["harness"] = harness_id
                body["model"] = bound
                body["model_name"] = model_names.model_name(bound)
                body["workspace"] = str(data.get("workspace_name") or "")
                body.update(web_switch.harness_fields(getattr(self.env.topics, "apps", None), harness_id, bound, data.get("workdir")))
                from covey.app.launch_models import provider_name
                menu = self.collector.menu()
                named = provider_name(menu, harness_id, bound)
                if named:
                    body["provider_name"] = named
                else:
                    body.pop("provider_name", None)
                body.pop("repos", None)
                body.update(web_turns.topic_fields(data))
                if kind_val != "butler":
                    cfg = web_switch.topic_config(data, menu)
                    if cfg:
                        body["config"] = cfg
                # Any switch ends a move to the 备用池's backup model, 切回原模型 too (app/binding.py switch_topic): the bar goes.
                moved = worker_failover.page_status(data) if plain else None
                if moved:
                    body["worker_failover"] = moved
                else:
                    body.pop("worker_failover", None)
        except Exception as exc:  # noqa: BLE001 - fall back to full build on any unexpected metadata shape
            self.runtime.log(f"web sync light topic patch fell back ({kind}): {type(exc).__name__}")
            return None
        made = web_sync.item("topic", topic, body, ver=read_ver)
        name = ("topic", topic)
        with self.backlog_lock:
            if read_ver < self.whose_ver.get(topic, 0) or read_ver < self.sent_ver.get(name, 0):
                return 0
            if self.sent.get(name) == made["rev"] and not self.other_rev_inflight(name, made["rev"]):
                return 0
            self.whose_ver[topic] = read_ver
            self.whose_ver_at[topic] = time.monotonic()
        try:
            return self.post_batch([made])
        except WebError as exc:
            self.runtime.log(f"web sync topic before ack failed: {self.why(exc) or type(exc).__name__}")
            return 0

    def _build_topic_patch(self, topic, kind):
        """Build a fresh topic patch item from disk with read-start ``ver`` and reserve its version slot, or None."""
        chat = self.runtime.access.owner_space()
        if not chat or not self.env.state_dir:
            return None
        now = time.time()
        reader = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
        try:
            with store.bounded(HOT_WAIT):
                state = reader.look_begins(chat, now, reuse=True)
                reader.read_projects(state, chat, reuse=True)
                seq, mine = reader.build(state, chat, topic, now)
        except (store.Busy, Exception) as exc:  # noqa: BLE001 - touch_once catches up after the ack
            self.runtime.log(f"web sync topic before ack skipped ({kind}): {type(exc).__name__}: {exc}")
            return None
        found = next((each for each in (mine or ()) if each.get("type") == "topic" and each.get("key") == topic), None)
        if found is None:
            return None
        made = {**found, "ver": seq} if seq else dict(found)
        name = ("topic", topic)
        with self.backlog_lock:
            if seq and (seq < self.whose_ver.get(topic, 0) or seq < self.sent_ver.get(name, 0)):
                return None
            if self.sent.get(name) == made["rev"] and not self.other_rev_inflight(name, made["rev"]):
                return None
            if seq:
                self.whose_ver[topic] = seq
                self.whose_ver_at[topic] = time.monotonic()
        return made

    def patch_topic(self, topic, kind) -> int:
        """Push the updated topic item before the ack (K5): metadata-only ops read ``topic.json`` directly without
        rebuilding historical turns; structural/turn-bearing ops build freshly from disk with a read-start ``ver``."""
        if kind in LIGHT_TOPIC_PATCHES:
            light = self._patch_topic_light(topic, kind)
            if light is not None:
                return light
        made = self._build_topic_patch(topic, kind)
        if made is None:
            return 0
        try:
            return self.post_batch([made])
        except WebError as exc:
            self.runtime.log(f"web sync topic before ack failed: {self.why(exc) or type(exc).__name__}")
            return 0

    def patch_projects(self, pids, kind) -> int:
        """Freshly read affected project records from disk with a read-start ``ver`` and push them with the ack (K5) after one
        of PROJECT_PATCHES, never mutating shared caches or stamping stale items with a newer ``ver``. Only those records are
        read, not every project of the chat. Never raises."""
        self.tidy_stamps = None
        if kind == "project_rename":
            self.center_stamps = None
            self.memory_stamps = None
        wanted = {str(p) for p in (pids or ()) if p}
        chat = self.runtime.access.owner_space()
        if not wanted or not chat or not self.env.state_dir:
            return 0
        state = Path(self.env.state_dir)
        read_ver = self.ver_clock.next()
        with self.backlog_lock:
            states = {tid: str((it.get("data") or {}).get("state") or "") for tid, it in self.topic_items.items()}
        try:
            with store.bounded(HOT_WAIT):
                reader = Collector(self.env, None, self.runtime.log, self.images, shared=self.shared)
                reader.states = states
                records = [record for record in (projects.read_record(state, pid) for pid in sorted(wanted))
                           if record.get("id") and record.get("chat_id") == chat]
                built = reader.project_items(state, chat, records=records, force=wanted)
        except (store.Busy, Exception) as exc:  # noqa: BLE001 - quick look catches up after the ack
            self.runtime.log(f"web sync project before ack skipped ({kind}): {type(exc).__name__}: {exc}")
            return 0
        sent = 0
        for item in built:
            pid = item.get("key")
            if pid not in wanted:
                continue
            data = dict(item["data"])
            name = avatars.lead_name(state, chat, pid)
            if name:
                data["avatar"] = name
            stamped = web_sync.item("project", pid, data, ver=read_ver)
            key = ("project", pid)
            whose = f"project:{pid}"
            with self.backlog_lock:
                if read_ver < self.whose_ver.get(whose, 0) or read_ver < self.sent_ver.get(key, 0):
                    continue
                if self.sent.get(key) == stamped["rev"] and not self.other_rev_inflight(key, stamped["rev"]):
                    continue
                self.whose_ver[whose] = read_ver
                self.whose_ver_at[whose] = time.monotonic()
            try:
                sent += self.post_batch([stamped])
            except WebError as exc:
                self.runtime.log(f"web sync project before ack failed: {self.why(exc) or type(exc).__name__}")
        return sent

    def push_question(self, row) -> str:
        """Push the question before the ack (K5) on answer/aside/restore (including ``restore=True`` which flips ``status``
        back to ``pending``): the page reads it folded (or open again) when it sees done. Its topic is left to the touch,
        which builds it beside the ack: with the topic built in it, this push held the ack 1.8 s at the median on 2026-12-12
        (10.6 s at most). Returns its topic id or ''."""
        payload = row.get("payload") or {}
        token = str(payload.get("token") or "")
        is_restore = payload.get("restore") is True
        chat = self.runtime.access.owner_space()
        if not TOKEN.fullmatch(token) or not chat or not self.env.state_dir or not self.sent_loaded:
            return ""
        state = Path(self.env.state_dir)
        read_ver = self.ver_clock.next()
        topic = str(row.get("topic_key") or "")
        batch = []
        try:
            record = read_object(state / "questions" / (token + ".json"))
            rec_topic = str(record.get("topic_id") or "")
            if rec_topic:
                topic = rec_topic
            allowed = {chat, *self.shown_groups()}
            if record.get("chat_id") in allowed and rec_topic and (is_restore or record.get("status", "pending") != "pending"):
                # Its topic's number and project as Collector.topic_items gives them: a project's lead has no number.
                found = projects.topic_project(state, rec_topic)
                lead = found is not None and found.role == projects.LEAD and projects.enabled()
                label = "" if lead else board_read.topic_label(state, rec_topic)[0]
                # A card that went on by itself is drawn with its turn's status (web_pairing.auto_control), as the topic's build has it.
                auto = night_auto_advance.auto_answered(record)
                rec_jobs = topic_job_records(state, rec_topic, readonly=True) if is_restore or auto else ()
                made = web_pairing.question(record, rec_topic, 0, found.id if found is not None else "", int(label[1:]) if label[1:].isdigit() else 0, rec_jobs)
                if made:
                    q_item = web_sync.item("question", token, made, ver=read_ver)
                    with self.backlog_lock:
                        if read_ver >= self.sent_ver.get(("question", token), 0) and self.sent.get(("question", token)) != q_item["rev"]:
                            batch.append(q_item)
        except Exception as exc:  # noqa: BLE001 - the ack goes on; the touch builds the topic all the same
            self.runtime.log(f"web sync question before ack failed: {type(exc).__name__}")
        if batch:
            try:
                self.post_batch(batch)
            except WebError as exc:
                self.runtime.log(f"web sync question before ack failed: {self.why(exc) or type(exc).__name__}")
        return topic

    def before_ack(self, kind, row=None) -> None:
        """What the page must read when it sees done, and only that (2026-12-01 T1083: every settings, tidy and memory change pushed all
        three one after the other before its ack, 3.5-6.6 s at p90): a setting's parts it shows in (app/web/web_settings.py ``parts_of``,
        and ``home_files`` for a file of the home), the tidy list for a decision on it, the memory center's keys for a change of the
        memory (its 记忆 tab of v37 and anything a setting may move elsewhere: the pass, a second later). A launch pushes nothing: what
        the next one preselects is the pass's to push."""
        chat = self.runtime.access.owner_space()
        if not chat:
            return
        if kind == "plugin_op":
            self.push_plugins(force=True, wait=PLUGINS_LOCK_WAIT)
            return
        if kind == "upgrade":
            self.push_upgrade(full=True)  # The page reads that the check is under way, or that the upgrade is, when it sees done.
            return
        if kind == "quota_refresh":
            # The page reads that the reading is under way (or the snapshots as they are: it just did) when it sees done. It waits
            # for the lock: the reading's own thread may be pushing a side already, and the ack must not go before that push.
            self.push_quota(full=True, wait=SETTINGS_LOCK_WAIT)
            return
        if kind in ("schedule_save", "schedule_remove"):
            self.push_schedules(chat, full=True)  # The page reads the schedule as it is now when it sees done.
            return
        if kind == "launch":
            self.settings_due = True  # What the next launch preselects: the pass's next step pushes it.
            return
        if kind == "tidy_decide":
            self.tidy_stamps = None
            self.push_tidy(time.time())
            return
        if kind == "memory_edit":
            self.memory_stamps = None  # The 记忆 tab of v37: the pass's next step.
            self.push_memory_center(force=True)  # The page reads the center as the change left it when it sees done.
            return
        if kind != "settings":
            return
        self.settings_due = True
        # Wait only for the parts it shows in (app/web/web_settings.py ``parts_of``), not the slowest other one (T1001).
        from covey.app.web.web_settings import HOME_FILES_WHATS, parts_of
        payload = (row or {}).get("payload")
        need = parts_of(payload)
        self.push_settings(chat, time.time(), wait=SETTINGS_LOCK_WAIT, need=need)
        if isinstance(payload, dict) and payload.get("what") in HOME_FILES_WHATS:
            self.push_home_files(wait=SETTINGS_LOCK_WAIT)  # The page reads the file as written (or the disk's, on a conflict).
        if need is None or not need or "config" in {str(part) for part in need}:
            # A row of 配置 (or one not known) may change what the tidy list or the 记忆 tab shows: the pass looks at both again.
            self.tidy_stamps, self.memory_stamps = None, None
