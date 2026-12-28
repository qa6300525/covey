"""网页工作台同步的收集 (app/web_sync.py): ``Collector`` reads the records of the owner's chat and makes the items (topics, turns, questions, projects)
the page is sent. Reading only: it sends nothing and holds no lock (rule 1, AGENTS.md). The reading rules are in app/web_sync.py's docstring."""

from __future__ import annotations

import bisect
import collections
import copy
import logging
import hashlib
import itertools
import math
import re
import threading
import time
from pathlib import Path

from covey.app import owner_send, pins, project_lead, project_loop, revisits as revisit_rules, topic_links, web_images, web_live, web_live_events, web_pairing, web_room, web_said, web_session, web_switch, web_turns
from covey.core import board_read, butler_settings, butler_tracks, collab, collab_records, fast_json, look, model_council as core_council, project_library, project_memory, projects, queued_inputs as core_queued, revisits, store, subagents as core_subagents, topic_first, turn_source, web_ended, web_sync
from covey.core import owner_send as owner_send_records
from covey.core import topic_pins, triage, web_archive as core_web_archive
from covey.core import memory as core_memory
from covey.core import progress as turn_progress
from covey.core import project_progress
from covey.core.history_storage import history_lines
from covey.core.butler import butler_topic_id, is_butler_root_or_track
from covey.core.butler import enabled as butler_on
from covey.core.checkpoint import upload_ledger
from covey.core.jobs import job_key, select_job_records, topic_job_records
from covey.core.metrics import run_start, timings_of
from covey.core.model_names import model_name
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import ENDED, OPEN_QUESTIONS, RUNNING
from covey.core.store import directory_store
from covey.core.topics import topic_file
from covey.core.trace_store import load_trace

PASS_SLICE = 25  # Topics of a full pass looked at per step of the pass thread (a pass is many steps, never one long look).
TOPIC_DAYS = 30  # A full look takes the topics with a job written within this many days, and the pinned ones (置顶).
# A topic the pass leaves unbuilt because its inputs did not change (Collector.unchanged) is built again all the same at the latest
# this long after its last build, for what its inputs cannot say (``limit``: each topic's own, between half of it and all of it): an
# upload's ledger 重新上传 rewrote, an image another topic sent up, one gone with its message after KEEP_DAYS.
REBUILD_SECONDS = 1800.0
FOLDER_SECONDS = 60.0  # A folder the pass reads whole (Collector.folder) is listed again at least this often, changed or not.
MENU_SECONDS = 60.0  # How long the model menu a topic's ``config`` reads is kept (Collector.menu).
# Settled question cards whose source topics are kept (Shared.question_refs), and how long before they are looked for again.
QUESTION_REFS_KEPT, QUESTION_REFS_SECONDS = 8192, 1800.0
SETTLED_QUESTIONS = frozenset({"answered", "cancelled", "superseded"})
COLLAB_SECONDS = 30.0
SETTLE_SECONDS = 2.0
META_KEPT = 512
LATER_SECONDS = 60.0
HOT_REBUILD_SECONDS = 60.0
FIRST_SECONDS = 600.0
PROJECTS_FORCED = 2
RECEIPT_FILES_KEPT = 512
TURNS_KEPT = 100  # The newest turns of a topic that are pushed.
STATE_WORDS = {"done": "做完", "waiting_user": "等你", "cancelled": "已停止", "failed": "失败", "interrupted": "失败"}
BUTLER_TITLE = "管家"
LEAD_TITLE = "负责人"
EXTRA_TURNS = 20  # The newest turns of a topic that get their process and plan; every kept turn gets its figures (each read from its trace file once).
STEPS_SECONDS = 7 * 86400  # A turn that ended more than this long ago goes without its process (``steps``); its plan, figures and words stay.
FIGURES_KEPT = 1024  # Ended turns whose figures are remembered (a few numbers each).
# The caches go oldest first, a quarter at a time, never all at once (``Shared.keep``).
HISTORY_KEPT = 512  # Topics whose history lines are kept (Collector.rows): preserves single-pass zero-reread invariant.
EXTRA_KEPT = 1024  # Ended turns whose process and plan are kept (Collector.ended_extras): preserves single-pass zero-reread.
HOT_PRINTS_KEPT = 64  # Bounded hot-topic payload cache.
PRINTS_KEPT = 512  # Bounded pass-input fingerprint cache.
FILES_GOING, FILES_SETTLED = 15.0, 300.0  # Seconds a turn's 产物 are kept before they are read again: while one goes up, and after.
MEMBER_ENDS_KEPT = 256  # Max projects kept in _member_ends_cache / receipts to bound memory while preserving all receipts per project.
EDIT_PREFIX = "edit-"  # The message id of the owner's edit sent into a running task (app/source_watch.py): edit-<message id>-<stamp>.
UNSTARTED_WORDS = "没开工，已取消"  # The line under the owner's words whose task was cancelled before it started (its record's reason after it).
# The line under the owner's words whose task waits for 开始 on its launch card (``start_turn``); the page puts 等你： before it.
START_WORDS = "在启动卡上点开始，这一轮才会开工"
LIVE = ("running", "cancel_requested")  # The statuses whose turn has a topic.data progress.
REPLY_MESSAGE = re.compile(r"collab-([0-9a-f]{24})-reply-\d+")  # core/collab.py reply_message: the integrator's continuation turn.
CONTINUED_WORDS = "（协作的答复到齐，接着汇总）"  # What the page shows of the long prompt the Bridge wrote for that turn.


def estimate_of(job, turn) -> None:
    """``turn`` takes ``estimate_seconds``, the first estimate of its whole 用时 the task monitor kept on the job record
    (core/longtask.py), or loses it: a turn whose task never had one has none."""
    value = job.get("estimate_seconds")
    if type(value) is int and value > 0:
        turn["estimate_seconds"] = value
    else:
        turn.pop("estimate_seconds", None)


def steps_expired(turn, now) -> bool:
    """Whether an ended turn's process is no longer pushed (STEPS_SECONDS after it ended); a turn without an end (running, waiting)
    keeps it, as does any turn while ``now`` is not known."""
    ended = turn.get("ended_at") or 0
    return bool(ended) and bool(now) and now - float(ended) > STEPS_SECONDS


_find_codex_rollout = core_subagents.find_codex_rollout
_ORIG_TOPIC_JOBS = board_read.topic_jobs
_read_agy_live_events = web_live_events.read_agy_live_events
_read_codex_live_events = web_live_events.read_codex_live_events
_live_events = web_live_events.live_events
_events_to_body = web_live_events.events_to_body
_pack_live_events = web_live_events.pack_live_events


class Shared:
    """What the two collectors of one WebSync share (the quick look's, ``collect_hot``, and the pass's, ``collect_pass``, each used by
    one thread) and what a collector made again after a stuck read keeps (WebSync.start_over): the caches of what ended turns and
    histories read, so a new collector does not read every topic's files again; the board's reading; which topics the page has.
    A left-behind thread that comes back late may still write a cache entry: each is keyed by what it was read from (a turn's
    record time, a file's stamp), so a late one is right or read again, never wrong. Compound changes take ``lock``, no read
    of a file or a request under it."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.seq = itertools.count(1)  # Each topic's read takes the next (``next_seq``): the newer read of a topic has the higher.
        self.history = {}  # topic id -> ((mtime_ns, size), rows)
        self.extra = {}  # (job key, updated_at) -> the optional fields of an ended turn (web_turns.extras).
        self.figures = {}  # (job key, updated_at) -> the figures of an ended turn (web_turns.ended_figures).
        self.files = {}  # (job key, updated_at) -> (when read, the turn's 产物) (``artifacts``, data contract v32).
        self.handed = {}  # (job key, updated_at) -> an answer turn's ``handed_back`` line, '' for none (Collector.handed_back).
        self.receipts = {}  # project id -> {receipt file name: its row} (thread_end only).
        self.numbers = {}  # topic id -> its T number once it has one (a number is never changed): a project's rows name it.
        self.project_rows = {}  # project id -> (what it was built from, its item) (Collector.project_items).
        self.job_seqs = {}  # topic id -> {job id: seq of its answer turn}, of a topic in a collaboration (the evidence's seq).
        self.live_turn_seq = {}  # job_key -> seq of the live turn for web-live fast channel alignment (v63).
        self.states = {}  # topic id -> its state word, from its last build (a project's 等你 reads it).
        self.own_waiting = {}  # topic id -> bool: waiting for the ordinary project itself (excluding steward-taken asks).
        self.unpaired = {}  # topic id -> its answer turns with no task record, as last logged (count_unpaired).
        self.unseen = set()
        self.board = None  # topic id -> its group on the board (``board_groups``); None without the board (COVEY_PINNED_TOPICS unset).
        self.asks = None  # 要你处理 as every card counts it ({waiting, stopped, stuck}, core/board_read.py Asks.counts), data contract v34.
        self.pushed_topics, self.pass_seen, self.pushed_collabs = set(), set(), set()
        self.stuck = {}  # topic id -> the left-behind thread stuck reading it: looks leave the topic out while that thread lives.
        self.dirty = set()  # The topics the next quick look builds whatever the indexes say (Collector.touch).
        self.unbuilt = {}  # topic id -> the error its build raised, as last logged (Collector.build_each).
        # topic id -> (its inputs as the pass's last build of it read them, ((type, key), rev) of each item that build made, when it
        # is built again whatever its inputs say): Collector.unchanged. Only the pass's thread writes it.
        self.prints = {}
        self.meta = {}  # path of a topic.json or gist.json -> (its stamp, what read_object made of it) (``Collector.kept_json``).
        self.later = {}  # topic id -> (what its 定时回看 and drafts are made from, monotonic time, later_and_drafts) (``Collector.later_of``).
        self.hot_prints = {}  # topic id -> (its ``hot_inputs``, the seq of the build, its items, when it is built again whatever they say).
        self.firsts = {}  # member topic id -> (web_pairing.first_came, monotonic time) once it has run (``Collector.first_came``).
        self.labels = {}  # topic id -> (its topic.json's stamp, board_read.topic_label) (``Collector.label_of``).
        self.receipt_files = {}  # path of a project's receipt -> (its stamp, its record) (``Collector.inbox_of``).
        self.question_refs = {}  # question token -> (its revision, monotonic time, web_pairing.source_refs) (Collector.question_sources).
        self.room = web_room.Room()  # Shared incremental opened/relays index across push, pass, touch and stuck restarts.

    def next_seq(self) -> int:
        return next(self.seq)

    def recall(self, cache, key):
        """``cache[key]``, made the newest, or None."""
        with self.lock:
            value = cache.pop(key, None)
            if value is not None:
                cache[key] = value
            return value

    def keep(self, cache, key, value, limit) -> None:
        """``cache[key] = value``; over ``limit`` the oldest quarter goes."""
        with self.lock:
            cache.pop(key, None)
            cache[key] = value
            if len(cache) > limit:
                for old in list(itertools.islice(cache, max(1, len(cache) // 4))):
                    cache.pop(old, None)

    def built(self, topics) -> None:
        """``topics`` were built and their items handed to the push: the page has them, and the pass under way has seen them."""
        names = {("topic", topic) for topic in topics}
        with self.lock:
            self.pushed_topics |= names
            self.pass_seen |= names

    def alive_stuck(self) -> set:
        """The topics whose read is stuck in a thread still alive."""
        with self.lock:
            for topic, thread in list(self.stuck.items()):
                if not thread.is_alive():
                    del self.stuck[topic]
            return set(self.stuck)


class Collector:
    """The items of the owner's chat from the records (see the module's reading rules). One thread uses it: the quick look's
    (``collect_hot``) or the pass's (``collect_pass``); WebSync.push_once runs one of each in turn. What two collectors share is
    ``shared``."""

    def __init__(self, env, stuck=None, log=None, images=None, shared=None) -> None:
        self.env = env
        self.shared = Shared() if shared is None else shared
        if stuck is not None:
            self.shared.stuck = stuck
        self.images = images  # web_images.WebImages (data contract v19); None: turns carry no images (their words lose local paths all the same).
        self.now = 0.0  # The time of the look under way.
        self.backfill = images is not None and not images.backfilled  # The first pass looks at every topic once (their images).
        self.backfilling, self.backfill_extra = False, set()  # The pass under way is that one; the topics only it looks at.
        self.left = set()  # The topics the last look left out because their read is stuck.
        self.at, self.thread = "", None  # The topic being built now, and the thread that looks.
        self.doing = ""  # What the look is at, for the log line of one left behind (WebSync.loop): indexes, board, topic, projects...
        self.spent, self.spent_at = collections.Counter(), time.monotonic()  # Seconds of this look by what it was at (``mark``).
        self.retired = False  # Left behind (WebSync.start_over_pass): a pass it ends late changes nothing the new one keeps.
        self.hot = set()  # The topics the last quick look found running, asking or waiting for 开始.
        # The full pass under way: the topics still to look at, and whether the last step ended it.
        self.pass_left, self.pass_done = [], False
        self.urgent = 0  # How many of the last look's items, at its head, are the hot topics' (WebSync.push_once sends them first).
        self.groups = []  # The last look's items by whose they are: [(topic or "project:<id>", seq of its read, items)] (WebSync).
        self.projects_due = True  # The next quick looks build every project again, not only the ones that changed (a pass started).
        self.projects_left = set()  # The projects still to be built again since ``projects_due`` (PROJECTS_FORCED a look).
        self.history, self.extra, self.figures, self.files = self.shared.history, self.shared.extra, self.shared.figures, self.shared.files
        self.receipts, self.job_seqs, self.states, self.unpaired = self.shared.receipts, self.shared.job_seqs, self.shared.states, self.shared.unpaired
        self.own_waiting = self.shared.own_waiting
        self.leads = {}  # lead topic id -> its project's record (COVEY_PROJECTS=1 only), from this look.
        self.projects = {}  # project id -> its record, from this look (a member topic's ``joined_at``).
        self.log = log  # The bridge.log writer (WebSync's runtime.log); None: nothing logged.
        self.room = self.shared.room  # Shared incremental index (data contract v23); never duplicated or reset on stuck.
        self.origins = None  # web_said.Origins of the owner's chat: who wrote each hand-on, read once.
        self.moved = 0.0  # Monotonic time of the last progress of a look and its push: a topic built, a batch sent (WebSync.loop's stuck check).
        self.collab_cache, self.collab_primed = {}, False  # name -> ((mtime_ns, size), record) of <state>/collab/ (read_collabs).
        self.collab_dir = (None, -math.inf, None, False)
        self.collab_now, self.collab_helpers, self.collab_topics = {}, {}, set()  # This look's: id -> record (the chat's), helper topic -> records, topics in any.
        self.menu_at, self.menu_models = -MENU_SECONDS, {}  # The model menu (available_models) a topic's ``config`` reads, read again after MENU_SECONDS.
        self.due = math.inf  # When the items of the topic being built change by themselves (``files_due``): it is built again by then.
        # What this look of the pass read for every topic's inputs (``look_inputs``): its share of them (a hash), the 到点回来看 by topic
        # and the 代发 drafts by topic (``folder``: path -> (the folder's stamp, when listed, what was made of it)).
        self.look_rev, self.later, self.drafts, self.folders = "", {}, {}, {}
        self.pinned = {}  # This look's 置顶 of the chat (core/topic_pins.py read): topic id -> when it was pinned.
        self.archived = {}  # This look's 归档 of the chat (core/web_archive.py read_chat): topic id -> archive entry.
        self.ended = {}  # This look's 终结 of the chat (core/web_ended.py): topic id -> end record.
        self.active_councils = set()  # Topics with an active multi-model council, read once per look.
        self.active_subagents = set()  # Topics with an active persisted subagent, read once per look.
        self._file_cache = {}  # name -> (file_stamp, parsed_value) for chat-level JSON files.
        self._member_ends_cache = {}  # project_id -> (inbox_stamp, at_mono, settled, [(at, words)])

    # What the two collectors share, as attributes of each.
    stuck = property(lambda self: self.shared.stuck, lambda self, value: setattr(self.shared, "stuck", value))
    unseen = property(lambda self: self.shared.unseen, lambda self, value: setattr(self.shared, "unseen", value))
    board = property(lambda self: self.shared.board, lambda self, value: setattr(self.shared, "board", value))
    asks = property(lambda self: self.shared.asks, lambda self, value: setattr(self.shared, "asks", value))
    pushed_topics = property(lambda self: self.shared.pushed_topics, lambda self, value: setattr(self.shared, "pushed_topics", value))
    pass_seen = property(lambda self: self.shared.pass_seen, lambda self, value: setattr(self.shared, "pass_seen", value))
    pushed_collabs = property(lambda self: self.shared.pushed_collabs, lambda self, value: setattr(self.shared, "pushed_collabs", value))

    def menu(self) -> dict:
        """The launch card's model menu (app/launch_models.py available_models), read at most every MENU_SECONDS; {} when it cannot be read
        (a topic's ``config`` then names its own model as it is)."""
        now = time.monotonic()
        if now - self.menu_at >= MENU_SECONDS:
            self.menu_at = now
            try:
                from covey.app.launch_models import available_models
                from covey.app.web_launch import base_app
                self.menu_models = available_models(self.env.topics, base_app(self.env)[1])
            except Exception as exc:  # a push never fails for it
                logging.getLogger(__name__).warning("launch menu collection failed: %s", type(exc).__name__)
                self.menu_models = {}
        return self.menu_models

    dirty = property(lambda self: self.shared.dirty)

    def touch(self, topic) -> None:
        """The page acted on ``topic`` (or a collaboration of it changed): the next quick look builds it whatever the indexes say."""
        with self.shared.lock:
            self.shared.dirty.add(str(topic))

    def mark(self, doing) -> None:
        """Progress: the look is at ``doing`` now (WebSync.loop's stuck check reads ``moved``, its log line ``doing``). The time
        since the last mark goes to what it was at until now (``spent``, all topics as one: the line a minute of ``Pace``)."""
        now = time.monotonic()
        if self.doing:
            self.spent["topics" if self.doing.startswith("topic ") else self.doing] += now - self.spent_at
        self.doing, self.moved, self.spent_at = doing, now, now

    def phases(self) -> dict:
        """{what this look was at: seconds} until now (``mark``); told once, so a step that began no look adds none again."""
        self.mark(self.doing)
        spent, self.spent = self.spent, collections.Counter()
        return dict(spent)

    def look_begins(self, chat, now) -> Path:
        """What every look reads first: who said each hand-on, the private chat's room, the collaborations. The state directory."""
        state = Path(self.env.state_dir)
        self.thread = threading.current_thread()
        self.now = now
        self.doing, self.spent = "", collections.Counter()
        self.mark("room and collaborations")
        if self.origins is None or self.origins.chat != str(chat):
            self.origins = web_said.Origins(state, chat)
        self.room.refresh(state)
        self.look_inputs(state, chat)  # The 定时回看 and drafts by topic (two folders' stamps), the 置顶, the switches and the menu: once a look.
        self.read_collabs(state, chat)
        return state

    def read_projects(self, state, chat) -> tuple:
        """(the chat's project records, the conversations not on the board: the butler's and the projects' leads)."""
        records = projects.records(state, chat)
        self.leads = {str(record.get("lead_topic_id")): record for record in records if record.get("lead_topic_id")} if projects.enabled() else {}
        self.projects = {str(record.get("id")): record for record in records}
        return records, [butler_topic_id(chat), *self.leads]

    def read_board(self, state, chat, now) -> None:
        """The board's reading (app/pins.py): which results the owner has not seen, each topic's group, 要你处理."""
        read = board_read.read(state, chat, now, keep=pins.kept(state, chat) if pins.laid() else ())
        looked = pins.PinnedTopics(None, None)
        looked.look(state, chat, now, read, board=pins.laid())
        self.unseen = set(looked.unseen)
        self.board = board_groups(looked.rows, looked.dismissed) if pins.laid() else None
        self.asks = self.counted(state, chat, now, looked)
        self.board_due = False

    board_due = True  # The quick look reads the board before its first build (a pass reads it when it starts).

    def build(self, state, chat, topic, now, sent=None, hot=False) -> tuple:
        """(seq, items) of ``topic``: its records read now, after the seq is taken (``Shared.next_seq``). ``sent`` (the pass's: what the
        page has, (type, key) -> rev): its inputs are read first (``inputs``), before anything the build reads, and when they are those of
        its last build and the page has what that build made (``unchanged``), nothing is built: (seq, None). ``hot`` (the quick look's,
        a topic not acted on): one that only waits whose ``hot_inputs`` are those of its last build, not HOT_REBUILD_SECONDS old,
        is that build again, its seq and its items (a read older than what the page has of it is never sent after it: fresh_items)."""
        seq = self.shared.next_seq()
        moved = self.moved
        self.mark(f"topic {topic[:12]}")
        self.moved = moved  # Begun, not built: no progress yet.
        records = sorted(topic_job_records(state, topic, chat_id=chat), key=board_read.job_number)
        self.at = topic
        inputs = self.inputs(state, chat, topic, records) if sent is not None else None
        if sent is not None and self.unchanged(topic, inputs, now, sent):
            self.moved = time.monotonic()
            return seq, None
        waits = self.hot_inputs(state, chat, topic, records) if hot else None
        if waits is not None:
            with self.shared.lock:
                kept = self.shared.hot_prints.get(topic)
            if kept is not None and kept[0] == waits and now < kept[3]:
                self.moved = time.monotonic()
                return kept[1], kept[2]
        self.due = math.inf
        items = self.topic_items(state, chat, topic, records, now)
        if sent is not None:
            self.keep_inputs(topic, inputs, items, now)
        if not self.retired:
            if waits is None:
                with self.shared.lock:  # Any other build of it (acted on, the pass's, a touch's): the quick look's next is a whole one.
                    self.shared.hot_prints.pop(topic, None)
            else:
                self.shared.keep(
                    self.shared.hot_prints, topic,
                    (waits, seq, items, min(self.due, now + HOT_REBUILD_SECONDS)), HOT_PRINTS_KEPT,
                )
        self.moved = time.monotonic()
        return seq, items

    def build_each(self, state, chat, topics, now, sent=None, always=(), hot=()) -> tuple:
        """([(topic, seq, items)], the topics whose build raised, the topics left unbuilt) of ``topics``, one at a time. One that raises
        (a record of a shape the build does not know, a read that failed) is left out of this look and logged once per topic and error;
        the others go on. A busy index (core/store.py Busy) ends the look: nothing of it is sent. ``sent``: the pass's (``build``); the
        topics in ``always`` are built whatever their inputs (the butler's and the leads' conversations read other topics' files); those
        in ``hot`` (the quick look's, not acted on) may be their last build again (``build`` ``hot``)."""
        groups, failed, kept = [], [], []
        for topic in topics:
            try:
                seq, mine = self.build(state, chat, topic, now, None if topic in always else sent, hot=topic in hot)
            except store.Busy:
                raise
            except Exception as exc:  # noqa: BLE001 - one topic must not hold up the others
                failed.append(topic)
                why = f"{type(exc).__name__}: {str(exc)[:80]}"
                if self.shared.unbuilt.get(topic) != why:
                    self.shared.unbuilt[topic] = why
                    if self.log is not None:
                        self.log(f"web sync topic {topic[:12]} not built: {why}")
                continue
            if mine is None:
                kept.append(topic)
                continue
            self.shared.unbuilt.pop(topic, None)
            groups.append((topic, seq, mine))
        self.at = ""
        return groups, failed, kept

    def collect_hot(self, chat, now) -> list:
        """The quick look (WebSync.push_hot, every push_seconds and when this process wrote a job or a question): the topics that
        run, ask or wait for 开始 (three index queries), the ones that stopped a moment ago or the page just acted on, the butler's
        and a lead's conversation while one of those, then the projects (built again only when one changed, every one after a pass
        started) and the collaborations. All its items are urgent; ``groups`` says whose each is and when it was read."""
        state = self.look_begins(chat, now)
        out = self.shared.alive_stuck()
        back = self.left - out  # A stuck read that came back: its topic is looked at again now.
        self.mark("indexes")
        running = board_read.running_jobs(state, chat)
        asking = board_read.pending_questions(state, chat)
        records, family = self.read_projects(state, chat)
        hot = {row.get("topic_id") for row in (*running, *asking) if row.get("topic_id")}
        hot |= set(board_read.starts(state, chat))  # Waiting for 开始 on a launch card: 等我 as a question is.
        hot |= self.family_live(state, chat, family)  # A turn of one runs or asks (the board does not list them).
        hot |= self.active_subagents  # R2/R4: keep parent topic hot while any subagent runs.
        hot |= self.active_councils  # Keep topic hot while a multi-model council is active.
        with self.shared.lock:
            asked = set(self.shared.dirty)  # Taken off once this look went through: one given up leaves them to the next.
        touched = asked | back
        if self.board_due or hot != self.hot or touched:
            self.mark("board")
            self.read_board(state, chat, now)
        quick = [topic for topic in hot | self.hot | touched if topic not in family and topic not in out]
        looked = [topic for topic in family if (topic in hot or topic in self.hot or topic in touched) and topic not in out]
        groups, _, _ = self.build_each(state, chat, [*quick, *looked], now, hot=set(quick) - touched)
        self.shared.built([topic for topic, _, mine in groups if topic in quick or mine])
        with self.shared.lock:  # Kept for the topics this look builds alone: one hot again later is built whole once (T1089).
            for topic in [topic for topic in self.shared.hot_prints if topic not in quick]:
                del self.shared.hot_prints[topic]
        self.mark("projects")
        seq = self.shared.next_seq()
        if self.projects_due:
            self.projects_left, self.projects_due = {str(record.get("id")) for record in records}, False
        forced = set(sorted(self.projects_left)[:PROJECTS_FORCED])
        made = self.project_items(state, chat, records, force=forced) + self.collab_items()
        self.projects_left -= forced
        groups += [(f"{each['type']}:{each['key']}", seq, [each]) for each in made]
        # The look went through: what it was asked to build is done with. A topic whose build raised was logged; it is built again when
        # it runs, asks or is touched again, and by every pass (kept in the hot set it would read the board again at every look).
        self.hot, self.left = hot, out
        with self.shared.lock:
            self.shared.pushed_collabs |= {each["key"] for each in made if each["type"] == "collab"}
            self.shared.dirty -= asked
        self.groups = groups
        items = [each for _, _, mine in groups for each in mine]
        self.urgent = len(items)
        self.mark("")
        return items

    def collect_touched(self, chat, topics, now) -> list:
        """A look of its own at ``topics``, the ones the page just acted on (WebSync.touch_once): those alone are built, with the
        board's reading the last quick look left in ``shared`` (it reads the board again soon after: Collector.touch). One whose read is
        stuck in a left-behind thread is left to the quick look. ``groups`` says whose each item is and when it was read."""
        state = self.look_begins(chat, now)
        out = self.shared.alive_stuck()
        self.mark("projects")
        self.read_projects(state, chat)
        groups, _, _ = self.build_each(state, chat, [topic for topic in topics if topic not in out], now)
        self.shared.built([topic for topic, _, _ in groups])
        self.groups = groups
        self.mark("")
        return [each for _, _, mine in groups for each in mine]

    def collect_pass(self, chat, now, full, skip=(), sent=None) -> tuple:
        """One step of the full pass (WebSync.pass_once, its own thread: a slow read here holds up no quick look). When ``full`` and
        none is under way a pass starts: the board read again, every topic with a job written in the last TOPIC_DAYS days, the
        butler's and the leads' conversations. Each step looks at the next PASS_SLICE topics; those in ``skip`` (the quick look builds
        them every step) are left to it. With ``sent`` (what the page has, (type, key) -> rev) a topic whose inputs are those of its
        last build is left unbuilt when the page has what that build made (``unchanged``): it is seen all the same, never deleted.
        (items, deleted): ``deleted`` once the pass ended, the topics and collaborations pushed before that it did not see. Nothing
        to do: ([], [])."""
        start = full and not self.pass_left  # A new pass only once the last one has ended (``full``: one is due).
        self.pass_done, self.groups, self.urgent = False, [], 0
        if not start and not self.pass_left:
            return [], []
        state = self.look_begins(chat, now)
        out = self.shared.alive_stuck()
        self.left = out
        skip = set(skip)
        self.mark("indexes")
        records, family = self.read_projects(state, chat)
        if start:
            self.mark("board")
            self.read_board(state, chat, now)
            backfill, self.backfill = self.backfill, False  # Every topic once, not only the recent ones (images of older turns).
            self.backfilling = backfill
            jobs = (board_read.topic_jobs(state, chat, columns=("topic_id", "job_id", "updated_at"))
                    if board_read.topic_jobs is _ORIG_TOPIC_JOBS else board_read.topic_jobs(state, chat))
            # A pinned topic stays on the page however long it has been quiet (置顶, core/topic_pins.py): not only the TOPIC_DAYS ones.
            self.pass_left = [topic for topic, records_ in jobs.items()
                              if topic in skip or topic in self.pinned or self.recent(records_, now)]
            # Council-only topics (e.g. butler direct council with no main job records yet) must also be seen by the pass.
            council_only = core_council.council_topic_ids(state, chat_id=chat, since=now - TOPIC_DAYS * 86400)
            for topic in sorted(council_only):
                if topic not in jobs and topic not in self.pass_left:
                    self.pass_left.append(topic)
            # The topics only that pass looks at: once it ends they are forgotten as pushed, so the next pass does not delete them.
            self.backfill_extra = {("topic", topic) for topic in jobs if topic not in self.pass_left} if backfill else set()
            self.pass_left += [key for _, key in sorted(self.backfill_extra)]
            with self.shared.lock:
                self.shared.pass_seen = set()
        slice_, left = [], set()
        while self.pass_left and len(slice_) < PASS_SLICE:
            topic = self.pass_left.pop(0)
            if topic in skip or topic in out:
                left.add(topic)
            else:
                slice_.append(topic)
        looked = [topic for topic in family if topic not in out and topic not in skip] if start else []
        active_family = {butler_topic_id(chat)} | {
            tid for tid, rec in self.leads.items() if projects.state_of(rec) == projects.ACTIVE
        }
        groups, failed, kept = self.build_each(state, chat, [*slice_, *looked], now, sent=sent, always=active_family)
        # Built, or left unbuilt as the page has it: the page has them, and this pass has seen them.
        self.shared.built([topic for topic, _, mine in groups if topic in slice_ or mine] + kept)
        with self.shared.lock:  # Left to the quick look, stuck, or its build raised: still on the page, not deleted at the pass's end.
            self.shared.pass_seen |= {("topic", topic) for topic in left | set(failed)}
        self.pass_done = not self.pass_left
        deleted = []
        if self.pass_done and not self.retired:
            with self.shared.lock:
                # A topic left out (its read stuck) is still on the page, and so is one the quick look builds: not deleted.
                seen = self.shared.pass_seen | {("topic", topic) for topic in out | skip}
                deleted += [{"type": kind, "key": key} for kind, key in sorted(self.shared.pushed_topics - seen)]
                self.shared.pushed_topics = seen - self.backfill_extra
                for topic in [topic for topic in self.shared.prints if ("topic", topic) not in self.shared.pushed_topics]:
                    del self.shared.prints[topic]  # Deleted, or only a backfill looked at it: its next build is a whole one.
                current = set(self.collab_now)
                deleted += [{"type": "collab", "key": key} for key in sorted(self.shared.pushed_collabs - current)]
                self.shared.pushed_collabs = current
            if self.backfilling:
                self.backfilling, self.backfill_extra = False, set()
                self.images.mark_backfilled(now)
        self.groups = groups
        self.mark("")
        return [each for _, _, mine in groups for each in mine], deleted

    # -- what a topic is built from (the pass leaves one unbuilt whose inputs did not change) -------------------------------------

    def look_inputs(self, state, chat=None) -> None:
        """What this look of the pass reads once for every topic's ``inputs``: the switches a build reads and the model menu (its share,
        ``look_rev``), the 到点回来看 by topic and the 代发 drafts by topic (``folder``: each folder listed again only when it changed),
        and ``chat``'s 置顶 (core/topic_pins.py: one small file; without ``chat``, as the last look read them)."""
        if chat is not None:
            self.pinned = self._cached_file(("pinned", str(chat)), topic_pins.path(state), lambda: topic_pins.read(state, chat))
            self.archived = self._cached_file(("archived", str(chat)), core_web_archive.path(state),
                                              lambda: core_web_archive.read_chat(state, chat)["archived"])
            self.ended = self._cached_file(("ended", str(chat)), web_ended.path(state),
                                           lambda: self._read_ended_chat(state, chat))
        self.active_councils = core_council.active_topic_ids(state)
        self.active_subagents = core_subagents.active_topic_ids(state)
        from covey.core import project_proposals

        self.look_rev = web_sync.rev([projects.enabled(), project_proposals.enabled(), core_web_archive.enabled(), revisits.enabled(),
                                      owner_send.enabled(), turn_source.enabled(), pins.laid(), self.images is not None, self.menu()])
        self.later = self.folder(Path(state) / revisits.FOLDER, stamps_by_name) if revisits.enabled() else {}
        self.drafts = self.folder(owner_send_records.folder(state), drafts_by_topic) if owner_send.enabled() else {}

    def _cached_file(self, cache_key, file_path, reader):
        stamp = file_stamp(file_path)
        kept = self._file_cache.get(cache_key)
        if kept is not None and kept[0] == stamp:
            return kept[1]
        value = reader()
        self._file_cache[cache_key] = (stamp, value)
        return value

    @staticmethod
    def _read_ended_chat(state, chat) -> dict:
        rows = read_object(web_ended.path(state)).get(chat)
        if not isinstance(rows, dict):
            return {}
        return {k: v for k, v in rows.items() if isinstance(v, dict)}

    def folder(self, path, make) -> dict:
        """``make(the folder's *.json files)``, made again only when the folder changed or FOLDER_SECONDS after it was last made (every
        writer of these renames a whole new file in, so the folder's stamp moves with each write; the time is for a stamp that did not)."""
        stamp = file_stamp(path)
        kept = self.folders.get(str(path))
        if kept is not None and kept[0] == stamp and kept[3] and self.now - kept[1] < FOLDER_SECONDS:
            return kept[2]
        try:
            files = sorted(Path(path).glob("*.json")) if stamp is not None else []
        except OSError:
            files = []
        made = make(files)
        self.folders[str(path)] = (stamp, self.now, made, settled(stamp))
        return made

    def inputs(self, state, chat, topic, records):
        """What ``topic``'s items are built from (``topic_items``), as cheaply as it can be read: its job and question records as the
        stores hold them (no file read), a stat of each file of its own the build reads (history.jsonl, topic.json, gist.json), and what
        this look read already: its board group and whether its result is unseen, the projects it joined and when, the collaborations it
        is in, the relays of its turns, its 到点回来看 and 代发 drafts, the look's share (``look_inputs``). A hash; None while its items
        change by themselves (a task not ended: queued, running, waiting for an answer or for 开始; a question still open): such a topic
        is built every time. Read before anything the build reads, so a change in between is a change at the next look."""
        if any(record.get("status") not in ENDED for record in records):
            return None
        questions = [row for _, row in directory_store(state / "questions").query(chat_id=chat, topic_id=topic)]
        if any(row.get("status", "pending") in OPEN_QUESTIONS for row in questions):
            return None
        if topic in self.active_subagents or topic in self.active_councils:
            return None
        from covey.core import project_proposals, topic_gist

        files = [
            history_stamp(state / "topics" / topic / "history.jsonl"),
            file_stamp(topic_file(state, topic)),
            file_stamp(state / "topics" / topic / "codex_session_id"),
        ]
        if topic == butler_topic_id(chat):
            files.append(file_stamp(butler_settings.path(state)))
            tracks = butler_tracks.family_ids(chat)[1:]
            if tracks:
                wanted = frozenset(tracks)
                if directory_store(state / "questions").query(chat_id=chat, topic_id=wanted, status=OPEN_QUESTIONS, readonly=True):
                    return None
                for track in tracks:
                    track_records = topic_job_records(state, track, readonly=True, chat_id=chat)
                    if any(r.get("status") not in ENDED for r in track_records):
                        return None
                    files.append(history_stamp(state / "topics" / track / "history.jsonl"))
                    files.append(file_stamp(topic_file(state, track)))
                    files.append(len(track_records))
        archived_entry = self.archived.get(topic)
        if project_proposals.enabled() or core_web_archive.enabled() or archived_entry:
            files.append(file_stamp(topic_gist.path(state, topic)))
        involved = sorted((cid, web_sync.rev(record)) for cid, record in self.collab_now.items()
                          if topic in parties(record)) if topic in self.collab_topics else []
        joined = sorted((pid, projects.joined_at(record, topic)) for pid, record in self.projects.items() if projects.joined_at(record, topic))
        ended_entry = self.ended.get(topic, {})
        sub_stamp = [(r.get("thread_id"), r.get("status"), r.get("file_mtime_ns"), r.get("file_size"),
                      r.get("last_activity_at"), r.get("ended_at"))
                     for r in core_subagents.list_persisted(state, topic)]
        council_stamp = [(c.get("id"), c.get("status"), c.get("stage"), len(c.get("messages") or ()), c.get("updated_at"))
                         for c in core_council.list_councils(state, topic)]
        queue_stamp = [(q.get("id"), q.get("updated_at")) for q in core_queued.list_items(state, topic)]
        lead_project = self.leads.get(topic)
        lead_extra = (
            [web_sync.rev(lead_project), file_stamp(project_lead.inbox_dir(state, lead_project["id"]))]
            if lead_project is not None else []
        )
        return web_sync.rev([records, questions, files, involved, joined, [self.room.relayed_at(record) for record in records],
                             self.board.get(topic, "") if self.board is not None else None, topic in self.unseen,
                             self.later.get(topic), self.drafts.get(topic), self.pinned.get(topic), self.look_rev,
                             ended_entry, sub_stamp, council_stamp, queue_stamp]
                            + ([archived_entry] if archived_entry else [])
                            + lead_extra)

    def hot_inputs(self, state, chat, topic, records):
        """What a hot topic that only waits is built from (``inputs``'s reading, and the stamps of its waiting turns' traces and
        checkpoints), a hash; None for one whose items may change by themselves or with what no stamp says: a task queued, running
        or stopping (its progress, its seconds), a waiting turn whose run has not ended (its 用时), one waiting for 开始 (its launch
        card's choices), active subagents or councils, the butler's and a lead's (they read other topics' files)."""
        if topic == butler_topic_id(chat) or topic in self.leads:
            return None
        if any(record.get("status") in RUNNING or record.get("status") == board_read.START for record in records):
            return None
        if topic in self.active_subagents or topic in self.active_councils or self.live_subagents(topic) > 0:
            return None
        if any(record.get("status") not in ENDED and run_start(timings_of(record)) is not None
               and not isinstance(timings_of(record).get("execution_finished"), (int, float)) for record in records):
            return None  # A turn that waits with its run not ended (a question its task asks while it lives): its 用时 goes on.
        from covey.core import project_proposals, topic_gist
        from covey.core.trace_store import trace_path
        questions = [row for _, row in directory_store(state / "questions").query(chat_id=chat, topic_id=topic)]
        files = [
            history_stamp(state / "topics" / topic / "history.jsonl"),
            file_stamp(topic_file(state, topic)),
            file_stamp(state / "topics" / topic / "codex_session_id"),
        ]
        archived_entry = self.archived.get(topic)
        if project_proposals.enabled() or core_web_archive.enabled() or archived_entry:
            files.append(file_stamp(topic_gist.path(state, topic)))
        for record in records:
            if record.get("status") in ENDED:
                continue
            if record.get("key"):
                files.append(file_stamp(trace_path(state, str(record["key"]))))
            if record.get("checkpoint_path"):
                files.append(file_stamp(record["checkpoint_path"]))
        involved = sorted((cid, web_sync.rev(record)) for cid, record in self.collab_now.items()
                          if topic in parties(record)) if topic in self.collab_topics else []
        joined = sorted((pid, projects.joined_at(record, topic)) for pid, record in self.projects.items() if projects.joined_at(record, topic))
        ended_entry = self.ended.get(topic, {})
        sub_stamp = [(r.get("thread_id"), r.get("status"), r.get("file_mtime_ns"), r.get("file_size"),
                      r.get("last_activity_at"), r.get("ended_at"))
                     for r in core_subagents.list_persisted(state, topic)]
        council_stamp = [(c.get("id"), c.get("status"), c.get("stage"), len(c.get("messages") or ()), c.get("updated_at"))
                         for c in core_council.list_councils(state, topic)]
        queue_stamp = [(q.get("id"), q.get("updated_at")) for q in core_queued.list_items(state, topic)]
        return web_sync.rev([records, questions, files, involved, joined, [self.room.relayed_at(record) for record in records],
                             self.board.get(topic, "") if self.board is not None else None, topic in self.unseen,
                             self.later.get(topic), self.drafts.get(topic), self.pinned.get(topic), self.look_rev,
                             ended_entry, sub_stamp, council_stamp, queue_stamp]
                            + ([archived_entry] if archived_entry else []))

    def unchanged(self, topic, inputs, now, sent) -> bool:
        """Whether the pass leaves ``topic`` unbuilt: its ``inputs`` (not None) are those of its last build, that build is not due again
        (``limit``, or sooner: 产物 still going up, ``files_due``), and the page has every item it made (``sent``). One
        whose items never got there (left behind, refused, still waiting to go) or of which a quick look sent another reading since is
        built again, and so is every topic once ``sent`` starts empty (a new day, a new process)."""
        kept = self.shared.prints.get(topic)
        return (inputs is not None and kept is not None and kept[0] == inputs and now < kept[2]
                and all(sent.get(name) == rev for name, rev in kept[1]))

    def keep_inputs(self, topic, inputs, items, now) -> None:
        """The pass built ``topic`` from ``inputs`` into ``items``: kept for ``unchanged``, with when it is due again (``limit``, or the
        build's own ``due``). Nothing of a topic whose items change by themselves (``inputs`` None), and nothing from a collector left
        behind (one that comes back late read what is old)."""
        if self.retired:
            return
        if inputs is None or not items:
            with self.shared.lock:
                self.shared.prints.pop(topic, None)
        else:
            self.shared.keep(
                self.shared.prints, topic,
                (inputs, tuple(((each["type"], each["key"]), each["rev"]) for each in items),
                 min(self.due, now + limit(topic))), PRINTS_KEPT,
            )

    # -- collaborations (COVEY_COLLAB=1) ---------------------------------------------------------------------------------------

    def read_collabs(self, state, chat) -> None:
        """This look's collaborations of ``chat`` (``collab_now``) from <state>/collab/, a file read again only when it changed (its
        inode too: a rewrite within one tick of the clock keeps its mtime and often its size); a topic in one whose record changed is
        built on the next look (``touch``: its marks and its 已协助 line). The folder is listed (and each file stat'ed) again only when
        its stamp moved, it was not ``settled`` when last listed, or COLLAB_SECONDS after the last listing. Without COVEY_COLLAB
        nothing is read and nothing is kept."""
        if not turn_source.enabled():
            self.collab_cache, self.collab_primed = {}, False
            self.collab_now, self.collab_helpers, self.collab_topics = {}, {}, set()
            self.job_seqs.clear()
            return
        folder, clock = Path(state) / collab_records.FOLDER, time.monotonic()
        listed = file_stamp(folder)
        if (self.collab_primed and self.collab_dir[2] == chat and listed == self.collab_dir[0] and self.collab_dir[3]
                and clock - self.collab_dir[1] < COLLAB_SECONDS):
            return  # Not one written since the last listing (each write renames a file in): as read then, not a stat a file.
        try:
            paths = sorted(folder.glob("*.json"))
        except OSError:
            paths = []
        seen, mine, changed = {}, {}, []
        for path in paths:
            try:
                stat = path.stat()
            except OSError:
                continue
            stamp, kept = (stat.st_ino, stat.st_mtime_ns, stat.st_size), self.collab_cache.get(path.stem)
            if kept is not None and kept[0] == stamp:
                record = kept[1]
            else:
                record = collab_records.read(state, path.stem)
                if record and self.collab_primed:
                    changed.append(record)
            seen[path.stem] = (stamp, record)
            if record and record.get("chat_id") == chat:
                mine[str(record["id"])] = record
        self.collab_cache, self.collab_primed, self.collab_now = seen, True, mine
        self.collab_dir = (listed, clock, chat, settled(listed))
        self.collab_helpers, self.collab_topics = {}, set()
        for record in sorted(mine.values(), key=lambda each: float(each.get("created_at") or 0)):
            self.collab_topics |= parties(record)
            for helper in dict.fromkeys(str(ask.get("to")) for ask in record.get("asks") or ()):
                self.collab_helpers.setdefault(helper, []).append(record)
        for topic in [topic for topic in list(self.job_seqs) if topic not in self.collab_topics]:
            self.job_seqs.pop(topic, None)
        for record in changed:
            for topic in parties(record):
                self.touch(topic)

    def collab_items(self) -> list:
        """One ``collab`` item (docs/web.md 协作与三层记忆) for each collaboration of the chat, the oldest first; none without COVEY_COLLAB."""
        return [web_sync.item("collab", cid, self.collab_data(record)) for cid, record in self.collab_now.items()]

    def collab_data(self, record) -> dict:
        """A collaboration as the page reads it: ``collab_records.view`` with the owner's words and the job of its root, each ask's ``from``
        (the integrator when it has none), its answer with the evidence level in words and, where the helper's topic shows which of its
        turns the answer stands on, that turn's ``seq`` (``job_seqs``: the task the evidence names), and a late answer's words."""
        view = collab_records.view(record)
        integrator = str((view.get("integrator") or {}).get("key") or "")
        raw = {str(ask.get("id")): ask for ask in record.get("asks") or ()}
        asks = []
        for each in view["asks"]:
            ask, to = raw.get(str(each["id"])) or {}, str(each.get("to") or "")
            late = ask.get("late") if isinstance(ask.get("late"), dict) else {}
            asks.append({"id": str(each["id"]), "from": str(each.get("from") or integrator), "to": to, "number": 2 if each.get("number") == 2 else 1,
                         "state": str(each.get("state") or ""), "words": str(each.get("words") or ""), "reason": str(each.get("reason") or ""),
                         "text": str(each.get("text") or ""), "reply": self.collab_reply(ask, to),
                         "late": {"text": web_sync.clip(late["text"]), "at": int(late.get("at") or 0)} if late.get("text") else None})
        root = record.get("root") or {}
        job = str(root.get("job_key") or root.get("job_id") or "")
        return {"key": view["id"], "root": {"message_id": str(root.get("message_id") or ""), **({"job": job} if job else {}),
                                            "words": str(root.get("words") or "")},
                "integrator": integrator, "helpers": [str(row.get("key")) for row in view["helpers"] if row.get("key")],
                "state": str(view.get("state") or ""), "goal_rev": str(view.get("goal_rev") or ""),
                "created_at": int(view.get("created_at") or 0), "updated_at": int(view.get("updated_at") or 0), "asks": asks}

    def collab_reply(self, ask, helper) -> dict | None:
        """The answer of ``ask`` (a record's): {text, at, topic_key, seq?, evidence}; None until it has one."""
        reply = ask.get("reply") if isinstance(ask.get("reply"), dict) else {}
        if not reply.get("text"):
            return None
        grounds = reply.get("evidence") if isinstance(reply.get("evidence"), dict) and reply.get("evidence") else ask.get("evidence")
        grounds = grounds if isinstance(grounds, dict) else {}
        words = collab.EVIDENCE_WORDS.get(grounds.get("level"), "")
        job = str(grounds.get("job_id") or (ask.get("base") or {}).get("job_id") or reply.get("job_id") or "")
        seq = (self.job_seqs.get(helper) or {}).get(job)
        out = {"text": web_sync.clip(reply["text"]), "at": int(reply.get("at") or 0), "topic_key": helper,
               "evidence": [{"text": words, "topic_key": helper, **({"seq": seq} if seq else {})}] if words else []}
        if seq and words:
            out["seq"] = seq
        return out

    def collab_of(self, message_id) -> str:
        """The collaboration whose integrator's continuation turn has the message id ``message_id`` ('' for any other)."""
        found = REPLY_MESSAGE.fullmatch(str(message_id or ""))
        return found[1] if found and found[1] in self.collab_now else ""

    def mark_collab(self, data, message_id, *, prompt=False) -> None:
        """``data``, the integrator's continuation turn (its owner line, ``prompt``, or its answer), takes ``collab`` {key, role}; the
        owner line shows ``CONTINUED_WORDS`` for the long prompt the Bridge wrote."""
        found = self.collab_of(message_id)
        if not found:
            return
        data["collab"] = {"key": found, "role": "integrator"}
        if prompt:
            data["body"] = data["display"] = CONTINUED_WORDS

    def helper_rows(self, topic, turns, last) -> list:
        """[(collaboration id, turn)]: a line of role event in the topic of a helper of each collaboration, 已协助 T3（看这次协作） (正在协助
        while an ask waits or runs, 没能协助 when none was answered), that changes nothing else of the topic. Its seq is the latest turn
        started by then and never past ``last`` (the page drops what is: data contract v12), its place under the key
        ``<topic>:collab-<id>`` where no turn of the topic has one."""
        out = []
        for record in self.collab_helpers.get(topic) or ():
            asks = [ask for ask in record.get("asks") or () if ask.get("to") == topic and ask.get("state") != collab.NOT_TAKEN]
            if not asks or not turns or not last:
                continue
            label = (record.get("integrator") or {}).get("label") or "汇总方"
            live = any(ask.get("state") in (collab.CHECKING, collab.QUEUED, collab.TAKEN) for ask in asks)
            helped = any(ask.get("state") in (collab.REPLIED, collab.READ) for ask in asks)
            at = float(record.get("created_at") or 0) if live else max(float(ask.get("updated_at") or 0) for ask in asks)
            before = [turn["seq"] for turn in turns if (turn.get("started_at") or 0) <= at]
            seq = min(max(before, default=min(turn["seq"] for turn in turns)), last)
            words = f"正在协助 {label}" if live else f"已协助 {label}" if helped else f"没能协助 {label}"
            out.append((str(record["id"]), {"topic_key": topic, "seq": seq, "role": "event", "body": f"{words}（看这次协作）",
                                            "status": "running" if live else "done", "job_id": "", "started_at": int(at),
                                            "ended_at": 0 if live else int(at), "artifacts": [],
                                            "collab": {"key": str(record["id"]), "role": "helper"}}))
        return out

    @staticmethod
    def family_live(state, chat, topics) -> set:
        """Which of ``topics`` has a task running or a question waiting: one index query of the running tasks, one of the chat's
        pending questions (not one a topic: 16 of them each look, T1083). Parallel tracks of the butler fold back to the
        butler root when it is among ``topics``."""
        wanted = set(topics)
        root = butler_topic_id(chat)
        if root in wanted:
            wanted |= set(butler_tracks.family_ids(chat))
        running = select_job_records(state, lambda record: record.get("topic_id") in wanted, chat_id=chat, status=frozenset(RUNNING), readonly=True)
        asking = [row for _, row in directory_store(state / "questions").query(
            lambda record: record.get("topic_id") in wanted, chat_id=chat, status="pending", readonly=True)]
        live = {row.get("topic_id") for row in (*running, *asking)} & wanted
        return {root if is_butler_root_or_track(tid, chat) else tid for tid in live}

    @staticmethod
    def track_reads(state, tracks, chat="") -> dict:
        """``{track_id: (records, questions)}`` for the butler's parallel tracks (slots 1..SLOTS), using a single
        readonly question index query."""
        wanted = frozenset(track for _, track in tracks)
        if not wanted:
            return {}
        chat_filter = {"chat_id": chat} if chat else {}
        asked_by_track: dict[str, list] = {track: [] for track in wanted}
        for _, row in directory_store(state / "questions").query(topic_id=wanted, readonly=True, **chat_filter):
            tid = str(row.get("topic_id") or "")
            if tid in asked_by_track:
                asked_by_track[tid].append(row)
        for rows in asked_by_track.values():
            rows.sort(key=lambda row: (row.get("created_at") or 0, str(row.get("token") or "")))
        out = {}
        for _, track in tracks:
            track_records = sorted(
                topic_job_records(state, track, readonly=True, **chat_filter),
                key=board_read.job_number,
            )
            out[track] = (track_records, asked_by_track.get(track, []))
        return out

    @staticmethod
    def family_tone(tone: str, reads: dict) -> str:
        """Fold parallel tracks' waiting/running status into the butler topic's tone."""
        if any(row.get("status") == "pending" and board_read.asks(row) for _, asked in reads.values() for row in asked):
            return "waiting"
        if tone not in ("running", "stuck") and any(
            rec.get("status") in LIVE for records, _ in reads.values() for rec in records
        ):
            return "running"
        return tone

    @staticmethod
    def family_word(word: str, reads: dict) -> str:
        """Fold parallel tracks' 等你/在做 status into the butler topic's state label."""
        if any(row.get("status") == "pending" and board_read.asks(row) for _, asked in reads.values() for row in asked):
            return "等你"
        if word != "在做" and any(
            rec.get("status") in LIVE for records, _ in reads.values() for rec in records
        ):
            return "在做"
        return word

    @staticmethod
    def track_live_job(reads: dict) -> tuple[str, dict | None]:
        """The newest live job on the first parallel track that has one, else ``("", None)``."""
        for track, (track_records, _) in reads.items():
            found = next((r for r in reversed(track_records) if r.get("status") in LIVE), None)
            if found is not None:
                return track, found
        return "", None

    @staticmethod
    def recent(records, now) -> bool:
        return any((epoch_seconds(record.get("updated_at")) or now) >= now - TOPIC_DAYS * 86400 for record in records)

    # -- topics ---------------------------------------------------------------------------------------------------------

    def topic_items(self, state, chat, topic, records, now) -> list:
        butler = topic == butler_topic_id(chat)
        tracks = tuple((slot, track) for slot, track in enumerate(butler_tracks.family_ids(chat)[1:], 1)) if butler else ()
        reads = self.track_reads(state, tracks, chat) if tracks else {}
        project = self.leads.get(topic)  # The record of the project this topic leads (COVEY_PROJECTS=1).
        raw_councils = []
        if not butler:
            try:
                raw_councils = core_council.list_councils(state, topic)
            except (OSError, ValueError):  # never block topic sync
                raw_councils = []
        if (not records and not raw_councils
                and not any(tr or tq for tr, tq in reads.values())
                and not ((butler or project) and self.rows(state, topic))):
            return []  # A topic with no task or council has nothing the page shows (and a name the page made up is not looked up).
        asking = sorted(directory_store(state / "questions").query(chat_id=chat, topic_id=topic), key=lambda pair: pair[1].get("created_at") or 0)
        questions = [row for _, row in asking]
        latest = next((record for record in reversed(records) if not board_read.unrun(record)), None)
        # 等我 as every reader counts it (core/board_read.py waits): a question that asks, else a task waiting for 开始
        # on a launch card that can still start it (``form``, its record).
        form = board_read.launch_form(state, topic, chat) if latest and latest.get("status") == board_read.START else {}
        starts = bool(form)
        sub_cards, sub_turns_map = ([], {})
        topic_has_live_job = any(record.get("status") in RUNNING for record in records)
        if not (butler or project):
            try:
                if not topic_has_live_job and topic in self.active_subagents:
                    if core_subagents.reconcile_orphan_subagents(
                        state,
                        topic_id=topic,
                        now=now,
                        grace_seconds=core_subagents.ORPHAN_GRACE_SECONDS,
                    ):
                        self.active_subagents = core_subagents.active_topic_ids(state)
                parent_sids = core_subagents.topic_session_ids(state, topic, records)
                sub_cards, sub_turns_map = core_subagents.sync_topic_subagents(state, topic, parent_sids)
            except (OSError, ValueError):  # never block topic sync
                sub_cards, sub_turns_map = [], {}
        live_cards = sum(1 for card in sub_cards if card.get("status") in core_subagents.ACTIVE_STATUSES)
        live_sub = max(live_cards, self.live_subagents(topic))
        # 在做 only because its subagents run (data contract v37 subagents_only): no turn of the main model is queued or
        # runs, nothing waits for the owner.
        subagents_only = (not (butler or project) and live_sub > 0
                          and not any(record.get("status") in RUNNING for record in records)
                          and not (starts or any(board_read.asks(row) for row in questions)))
        council_state = ""
        if raw_councils:
            if any(c.get("status") == "awaiting_owner" for c in raw_councils):
                council_state = "awaiting_owner"
            elif any(c.get("status") in ("running", "synthesizing") for c in raw_councils):
                council_state = "running"
            elif not records:
                council_state = str(raw_councils[-1].get("status") or "")
        word = self.word(records, latest, questions, starts, subagents=subagents_only, council_state=council_state)
        if reads:
            word = self.family_word(word, reads)
        self.states[topic] = word
        asking = [row for row in questions if board_read.asks(row)]
        track_asking = [row for _, asked in reads.values() for row in asked if board_read.asks(row)]
        self.own_waiting[topic] = (word == "等你") and (
            starts or council_state == "awaiting_owner"
            or any(not row.get("steward") for row in asking)
            or bool(track_asking)
            or (not asking and not track_asking))
        label, title = ("", BUTLER_TITLE) if butler else ("", LEAD_TITLE) if project else self.label_of(state, topic)
        data, stamp = self.kept_json(topic_file(state, topic))
        found = None if butler else project_of(data)  # projects.topic_project's reading of the same topic.json.
        live = next((record for record in reversed(records) if record.get("status") in LIVE), None)
        _track_live_topic, track_live = self.track_live_job(reads) if reads else ("", None)
        shown_live = live if live is not None else track_live
        live_trace = None
        live_activity = None
        progress = None
        if shown_live is not None:
            try:
                live_trace = load_trace(state, shown_live)
            except (OSError, ValueError, KeyError, TypeError):
                live_trace = None
            progress_now = now or time.time()
            # Pass ``live_trace or None`` so a trace read failure / empty trace falls back to record.command_since.
            progress = turn_progress.progress(
                shown_live,
                now=progress_now,
                history=turn_progress.turn_seconds(records, exclude=live.get("job_id") if live is not None else None),
                trace=live_trace or None,
            )
            live_activity = web_turns.live_activity(
                shown_live, live_trace, progress_now, last_activity_at=progress.get("last_activity_at"),
            )
            if "first_output" in live_activity:
                progress["first_output"] = live_activity["first_output"]
            if live_activity.get("has_steps"):
                progress["has_steps"] = True
            if progress.get("last_activity_at") is None and "last_activity_at" in live_activity:
                progress["last_activity_at"] = live_activity["last_activity_at"]
            live_job_id = shown_live.get("job_id")
            if type(live_job_id) is int and live_job_id > 0:
                # Which task the progress is of: a stop asked of one task ends with it, though a queued one takes the topic
                # over at once and the topic never stops being 在做 (the page keeps its 正在停… to the task it asked).
                progress["job_id"] = live_job_id
            if shown_live.get("status") == "cancel_requested":
                progress["stopping"] = True  # T1130: asked to stop, not stopped yet; the page says 正在停… where it says 在做.
            ls = web_live.read_live_state(state, shown_live)
            ls_obj = web_live.live_stage_object(ls, shown_live, state_dir=state)
            if ls_obj is not None:
                progress["live_stage"] = ls_obj
                if ls_obj.get("heartbeat_at") is not None:
                    progress["heartbeat_at"] = ls_obj["heartbeat_at"]
                progress["process_alive"] = ls_obj.get("process_alive", True)
                if ls_obj.get("retry") is not None:
                    progress["retry"] = ls_obj["retry"]
                if ls_obj.get("failover") is not None:
                    progress["failover"] = ls_obj["failover"]
        turns, count = self.turns(
            state, topic, records, latest, word, project, now, questions,
            form=form, butler=butler, tracks=tracks, track_reads=reads, track_live=track_live,
            live_record=shown_live, live_trace=live_trace, live_activity=live_activity,
        )
        all_records = [*records, *(r for tr, _ in reads.values() for r in tr)] if reads else records
        self.put_ran_with(turns, all_records, data)
        number = int(label[1:]) if label[1:].isdigit() else 0
        updated = max((epoch_seconds(record.get("updated_at")) or 0 for record in all_records), default=0)
        if raw_councils:
            council_updated = max(
                (int(float(c.get("updated_at") or c.get("created_at") or 0)) for c in raw_councils),
                default=0,
            )
            updated = max(updated, council_updated)
        ran = [record for record in records if not board_read.unrun(record)]
        # Waiting for 开始, it runs with what its launch card has chosen, not the binding it was given to wait with (the
        # default Harness and workspace of a reply that opened it, 2026-11-21 T622: Codex and the default workspace on the
        # page, Claude Code · Opus 5.5 · covey on the card).
        # The model the topic is bound to now (its 换配置 writes topic.json), not the one its last turn ran: else the page reads
        # the old model after a switch (Codex · Gemini 4 Neon). The last turn's only when the binding names none and ran on
        # this same Harness.
        latest_row = latest or {}
        apps = getattr(getattr(self.env, "topics", None), "apps", None)
        choices = None
        if butler:
            choices = self.menu()
            butler_data = web_switch.butler_binding(state, apps, data, choices)
            current_model = butler_data.get("model") or (
                latest_row.get("model") if latest_row.get("backend") in (None, "", butler_data.get("harness_id")) else ""
            )
            choice = {
                "workspace": str(butler_data.get("workspace_name") or ""),
                "harness": str(butler_data.get("harness_id") or ""),
                "model": str(current_model or ""),
                "model_name": model_name(current_model),
            }
        else:
            current_model = data.get("model") or (latest_row.get("model") if latest_row.get("backend") in (None, "", data.get("harness_id")) else "")
            choice = launch_choice(form) or {"workspace": str(data.get("workspace_name") or ""), "harness": str(data.get("harness_id") or ""),
                                             "model": str(current_model or ""), "model_name": model_name(current_model)}
        body = {
            "number": number, "title": title, "project_key": (project["id"] if project else found.id if found else ""), "state": word,
            "workspace": choice["workspace"], "harness": choice["harness"],
            "model": choice["model"], "model_name": choice["model_name"], "updated_at": updated, "unseen": topic in self.unseen and not butler and not project,
            "kind": "butler" if butler else "lead" if project else "topic", "round": len(ran)}
        if ran:
            body["started_at"] = board_read.started_at(ran[0])
        elif raw_councils:
            first_c = int(float(raw_councils[0].get("created_at") or 0))
            if first_c:
                body["started_at"] = first_c
        context = next((turn["context"] for turn in reversed(turns) if turn.get("context")), None)
        if context:
            body["context"] = context
        if progress is not None:
            body["progress"] = progress
        if (butler and butler_on()) or project:  # Data contract v47: 会话体检, how far its session is from a compaction or a new one (app/web_session.py).
            found_session = web_session.health(state, topic, records, butler=butler, model=choice["model"], running=live is not None,
                                               now=now or time.time())
            if found_session:
                body["session"] = found_session
        body["tone"] = self.tone(records, latest, questions, body["unseen"], body.get("progress") if live is not None else None, starts,
                                 subagents=subagents_only, council_state=council_state)
        if reads:
            body["tone"] = self.family_tone(body["tone"], reads)
        # 终结 on the page (core/web_ended.py): 已停止 until a newer task, whatever the board's switches.
        if not (butler or project) and body["tone"] in web_ended.ENDABLE:
            newest = max(records, key=lambda r: int(r.get("job_id") or 0), default=None)
            if web_ended.holds(self.ended.get(topic, {}), newest):
                body["tone"], body["ended"] = "cancelled", True
        if self.board is not None and not (butler or project):
            body["board"] = self.board.get(topic, "")
        if topic in self.pinned and not (butler or project):
            body["pinned_at"] = self.pinned[topic]  # v59: 置顶 on the page's sidebar, when (core/topic_pins.py).
        if not (butler or project) and topic in self.archived and not starts and live is None and not subagents_only \
                and council_state not in ("running", "awaiting_owner") \
                and not any(row.get("status", "pending") in OPEN_QUESTIONS for row in questions):
            newest_job = max((board_read.job_number(r) for r in records), default=0)
            if core_web_archive.holds(self.archived[topic], newest_job):
                body["archived"] = True
                body["archived_at"] = float(self.archived[topic].get("at") or 0)
        # What it runs with, for 换配置 on the page (data contract v21, app/web_switch.py; a project's lead's too, v36;
        # the butler's too, synced with main-thread.json); none while it waits for 开始.
        if not starts:
            if choices is None:
                choices = self.menu()
            if butler:
                config = web_switch.butler_config(state, apps, data, choices)
                if config:
                    body["config"] = config
            else:
                config = web_switch.topic_config(data, choices)
                if config:
                    from covey.app import auto_fallback, binding
                    fb = auto_fallback.topic_fallback_status(data, choices)
                    if fb:
                        config["fallback"] = fb
                    if project:
                        ps = binding.pending_switch_view(data, now=now)
                        if ps:
                            config["pending_switch"] = ps
                    body["config"] = config
        gist = self.kept_gist(state, topic) if not (butler or project) else None
        if gist:
            body["gist"] = gist
        if not (butler or project):  # Data contract v34: what comes back to it at a time it set, and what waits for the owner to send.
            body.update(self.later_of(state, topic, stamp))
        # The page drops this topic's turns past it (data contract v12): a turn pushed as running at count + 1 whose answer came in
        # at a lower seq (the answer's row and a stale "running" row of the same task) was never replaced,
        # so the 专项报告 counted that task's tokens twice and drew it as still running.
        body["last_seq"] = max((turn["seq"] for turn in turns), default=0)
        # When a member topic came into its project (data contract v13, core/projects.py add_member): the 专项报告 counts its turns
        # from then, as the 专项卡's token does.
        joined = projects.joined_at(self.projects.get(found.id) or {}, topic) if found is not None and project is None else None
        if joined:
            body["joined_at"] = joined
        if sub_cards:
            body["subagents"] = sub_cards
        if live_sub:  # Data contract v37: the subagents that are 在做, whether the main model runs or not.
            body["subagents_live"] = live_sub
        if subagents_only:
            body["subagents_only"] = True
        if not butler:
            if raw_councils:
                try:
                    by_job = {str(r.get("job_id") or ""): r for r in records if r.get("job_id")}
                    body["councils"] = [
                        core_council.web_view(c, synth_job=by_job.get(str(c.get("synth_job_id") or "")))
                        for c in raw_councils
                    ]
                except (OSError, ValueError):  # never block topic sync
                    pass
            try:
                raw_queued = core_queued.list_items(state, topic)
                if raw_queued:
                    body["queued_inputs"] = core_queued.web_view(raw_queued)
            except (OSError, ValueError):  # never block topic sync
                pass
        out = [web_sync.item("topic", topic, body)]
        out += [
            web_sync.item(
                "turn",
                f"{topic}:t{turn['track']}-{turn['track_seq']}" if turn.get("track") else f"{topic}:{turn['seq']}",
                turn,
            )
            for turn in turns
        ]
        for card in sub_cards:
            tid = card["thread_id"]
            sturns = sub_turns_map.get(tid) or []
            for idx, st in enumerate(sturns, 1):
                st_item = {
                    "topic_key": f"subagent:{tid}",
                    "seq": idx,
                    "role": st.get("role", "agent"),
                    "status": st.get("status", "done"),
                    "body": web_sync.clip(st.get("body", "")),
                    "job_id": "",
                    "started_at": int(st.get("started_at") or 0),
                    "ended_at": int(st.get("ended_at") or 0),
                    "artifacts": [],
                    "thinking": st.get("thinking") or [],
                    "tool_calls": st.get("tool_calls") or [],
                }
                out.append(web_sync.item("turn", f"subagent:{tid}:{idx}", st_item))
        if not butler:
            out += [web_sync.item("turn", f"{topic}:collab-{cid}", turn) for cid, turn in self.helper_rows(topic, turns, body["last_seq"])]
        sources = self.question_sources(state, topic, body["project_key"], questions, records)
        for row in questions:
            made = web_pairing.question_body(row, topic, count, body["project_key"], number, records, questions, state=state)
            if made:
                made.update(web_pairing.source_fields(row, sources(row), state))
                out.append(web_sync.item("question", row.get("token"), made))
        for track_records, track_questions in reads.values():
            for row in track_questions:
                made = web_pairing.question(row, topic, count, body["project_key"], number, track_records, track_questions, state=state)
                if made:
                    out.append(web_sync.item("question", row.get("token"), made))
        return out

    def question_sources(self, state, topic, project, questions, records):
        """``web_pairing.source_refs`` of a row of ``questions``, the cards ``topic`` asked. What the turns that asked them took from
        the project's inbox is read for all of them at once, at the first asked: read card by card, a lead with many cards went
        over its inbox repeatedly. A settled card's refs are kept (``Shared.question_refs``) until the card is written again or
        QUESTION_REFS_SECONDS, once its turn ended and gives no receipt back (project_lead.gives_back). Titles are still read fresh."""
        clock, kept, taken = time.monotonic(), {}, None
        for row in questions:
            held = self.shared.recall(self.shared.question_refs, row.get("token"))
            if held is not None and held[0] == row.get("revision") and clock - held[1] < QUESTION_REFS_SECONDS:
                kept[row.get("token")] = held[2]

        def receipts(state_dir, project_id, key):
            nonlocal taken
            if taken is None:
                turns = [web_pairing.asking_turn(row, records, state) for row in questions if row.get("token") not in kept]
                taken = project_lead.taken_by_turn(state_dir, project_id, turns)
            return taken.get(key, [])

        def sources(row):
            token = row.get("token")
            if token in kept:
                return kept[token]
            refs = web_pairing.source_refs(row, topic, records, project=project, state=state, receipts=receipts)
            if token and row.get("status") in SETTLED_QUESTIONS and row.get("revision") is not None:
                turn = web_pairing.asking_job(row, records, state) or {}
                if turn.get("status") in ENDED and not project_lead.gives_back(turn):
                    self.shared.keep(self.shared.question_refs, token, (row["revision"], clock, refs), QUESTION_REFS_KEPT)
            return refs

        return sources

    def put_ran_with(self, turns, records, data) -> None:
        """Each answer's ``ran_with`` (data contract v27, web_turns.ran_with) from its task's record: the page writes it under the answer."""
        by_job = {str(record.get("job_id") or ""): record for record in records if record.get("job_id")}
        redaction = data.get(REDACTION_KEY) is True
        menu = None
        for turn in turns:
            actual = str(turn.pop("actual_model", "") or "")
            job = by_job.get(str(turn.get("job_id") or "")) if turn.get("role") == "agent" else None
            if job is None:
                continue
            menu = self.menu() if menu is None else menu
            ran = web_turns.ran_with(job, menu, redaction, data, actual_model=actual)
            if ran:
                turn["ran_with"] = ran

    @staticmethod
    def counted(state, chat, now, looked):
        """要你处理 now as every card counts it (core/board_read.py Asks.counts, what the 看板 and 手上的事 say: 等你 with the
        butler's and the leads' questions and 整理专项's proposals, 停住了 with the projects a guard paused, 可能卡住), from the look
        just taken (``looked``: app/pins.py PinnedTopics, its topics taken off left out); None when it cannot be read."""
        try:
            off = {**{topic: {"group": "", "at": value.get("at", 0)} for topic, value in web_ended.active(state, chat).items()},
                   **dict(looked.dismissed)}
            found = board_read.waits(state, chat, now, off=off)
            asked = looked.asks(state, chat, found, now, off, proposals=True)
            counts = dict(asked.counts())
            if hasattr(asked, "waiting"):
                raw_waiting = getattr(asked, "waiting", None) or ()
                root = butler_topic_id(chat)
                waits = [root if is_butler_root_or_track(str(k), chat) else str(k) for k in raw_waiting if k]
                unique_waits = list(dict.fromkeys(waits))
                folded = len(waits) - len(unique_waits)
                if folded > 0:
                    counts["waiting"] = max(0, counts.get("waiting", 0) - folded)
                if len(unique_waits) > web_sync.WAITING_KEYS_MAX:
                    counts["waiting_keys"] = unique_waits[:web_sync.WAITING_KEYS_MAX]
                    counts["waiting_keys_truncated"] = True
                else:
                    counts["waiting_keys"] = unique_waits
            return counts
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def gist(state, topic):
        """The topic's 话题要点 (core/topic_gist.py) as the page shows it: {essence, goal, involves, related,
        changed, updated_at}; None without one."""
        from covey.core import project_proposals, topic_gist

        if not (project_proposals.enabled() or core_web_archive.enabled()):
            return None
        return gist_view(topic_gist.read(state, topic))

    def kept_gist(self, state, topic):
        """``gist``, its gist.json read again only when its stamp moved (``kept_json``)."""
        from covey.core import project_proposals, topic_gist

        if not topic or "/" in str(topic) or not (project_proposals.enabled() or core_web_archive.enabled() or topic in self.archived):
            return None
        return gist_view(self.kept_json(topic_gist.path(state, topic))[0])

    def first_came(self, state, member):
        """web_pairing.first_came of ``member``, kept once it has run (it never changes then) for FIRST_SECONDS; a member that has not
        run yet is asked again each time."""
        clock = time.monotonic()
        kept = self.shared.recall(self.shared.firsts, member)
        if kept is not None and clock - kept[1] < FIRST_SECONDS:
            return kept[0]
        came = web_pairing.first_came(state, member)
        if came is not None:
            self.shared.keep(self.shared.firsts, member, (came, clock), META_KEPT)
        return came

    def label_of(self, state, topic) -> tuple:
        """board_read.topic_label of ``topic``, kept as long as its topic.json's stamp (what its number and title are read from,
        core/topics.py label_title); a project's lead's (its project's name) is read each time."""
        if topic in self.leads:
            return board_read.topic_label(state, topic)
        stamp = file_stamp(topic_file(state, topic))
        kept = self.shared.recall(self.shared.labels, topic)
        if kept is not None and stamp is not None and kept[0] == stamp:
            return kept[1]
        found = board_read.topic_label(state, topic)
        if stamp is not None and not projects.is_lead_topic(state, topic):
            self.shared.keep(self.shared.labels, topic, (stamp, found), META_KEPT)
        return found

    def inbox_of(self, state, pid) -> list:
        """app/project_lead.py inbox_items of project ``pid`` (every receipt, oldest first), a receipt read again only when its file
        changed (every writer renames a whole new one in)."""
        try:
            paths = sorted(project_lead.inbox_dir(state, pid).glob("*.json"))
        except OSError:
            return []
        out = []
        for path in paths:
            stamp = file_stamp(path)
            kept = self.shared.recall(self.shared.receipt_files, str(path))
            if kept is not None and stamp is not None and kept[0] == stamp:
                item = kept[1]
            else:
                item = read_object(path)
                if stamp is not None and item.get("id"):
                    self.shared.keep(self.shared.receipt_files, str(path), (stamp, item), RECEIPT_FILES_KEPT)
            if item.get("id"):
                out.append(copy.deepcopy(item))
        return out

    def project_of(self, state, pid) -> dict:
        """The record of project ``pid`` as this look read it (Collector.read_projects), else from its file."""
        found = self.projects.get(str(pid))
        return found if found is not None else projects.read_record(state, pid)

    def kept_json(self, path) -> tuple:
        """(read_object(path), its stamp), the file read again only when its stamp moved (Shared.meta, META_KEPT kept): a copy
        the caller may change. ({}, None) without the file, read not at all; one that reads as nothing is not kept."""
        stamp = file_stamp(path)
        if stamp is None:
            return {}, None
        kept = self.shared.recall(self.shared.meta, str(path))
        if kept is not None and kept[0] == stamp:
            return copy.deepcopy(kept[1]), stamp
        data = read_object(path)
        if data:
            self.shared.keep(self.shared.meta, str(path), (stamp, data), META_KEPT)
        return copy.deepcopy(data), stamp

    def later_of(self, state, topic, stamp) -> dict:
        """``later_and_drafts`` of ``topic``, made again only when what it is made from moved: its 定时回看's file and its drafts as
        this look's folders say them (``look_inputs``: each folder listed again when its stamp moved), its topic.json (``stamp``:
        whether it may have one), the switches; and LATER_SECONDS after it was made, whatever they say."""
        key = (revisits.enabled(), owner_send.enabled(), topic_first.enabled(), self.later.get(topic), self.drafts.get(topic), stamp)
        clock = time.monotonic()
        kept = self.shared.recall(self.shared.later, topic)
        if kept is not None and kept[0] == key and clock - kept[1] < LATER_SECONDS:
            return copy.deepcopy(kept[2])
        made = later_and_drafts(state, topic)
        self.shared.keep(self.shared.later, topic, (key, clock, made), META_KEPT)
        return copy.deepcopy(made)

    @staticmethod
    def live_subagents(topic) -> int:
        """How many @-model subagents of ``topic`` run in this Bridge (app/invited_subagents.py live_subagents)."""
        from covey.app import invited_subagents

        return invited_subagents.live_subagents(topic)

    @staticmethod
    def word(records, latest, questions, starts=False, *, subagents=False, council_state="") -> str:
        """The topic's state word. 等你 for 等我 (core/board_read.py waits: a question that ``asks``, or ``starts``, its
        task waiting for 开始 on a launch card); running is what RUNNING says, or ``subagents`` (only its @-model
        subagents run); a ``continued`` turn's outcome is its follow-up's, so the turn before it speaks; any other
        status (one this does not know) is not running: 空闲."""
        if starts or any(board_read.asks(row) for row in questions):
            return "等你"
        if any(row.get("steward") and triage.held(row) for row in questions):
            return "在做"
        if subagents or any(record.get("status") in RUNNING for record in records):
            return "在做"
        if council_state == "awaiting_owner":
            return "等你"
        if council_state == "running":
            return "在做"
        if latest is not None and latest.get("status") == "continued":
            latest = next((record for record in reversed(records) if record.get("status") in STATE_WORDS), None)
        if latest is not None and board_read.set_aside(latest, questions):
            latest = {**latest, "status": "done"}  # Its question set aside (不处理): a turn that ended, no 等你.
        if latest is None:
            if council_state == "done":
                return "做完"
            if council_state == "stopped":
                return "已停止"
            if council_state == "failed":
                return "失败"
            return "已停止" if never_started(records) else "空闲"
        if latest.get("status") == "done" and look.record_tone(latest) == "stopped":
            return look.STATES["stopped"].word
        return STATE_WORDS.get(latest.get("status"), "空闲")

    @staticmethod
    def tone(records, latest, questions, unseen, progress, starts=False, *, subagents=False, council_state="") -> str:
        """The topic's state as a core/look.py STATES key (data contract v5 ``tone``): the page colours by it, and says
        its word. As ``word`` reads the records, and more: 可能卡住 for a running turn that may be stuck, 有结果 for an
        ended one not seen (``unseen``) and 做完 once seen, 停住了 for a failed one or an abnormal stop,
        已停止 for the owner's or lead's explicit stop (core/look.py record_tone); running while only its @-model subagents run
        (``subagents``, v37)."""
        if starts or any(board_read.asks(row) for row in questions):  # 等我, as ``word``.
            return "waiting"
        if any(row.get("steward") and triage.held(row) for row in questions):
            return "running"
        live = next((record for record in reversed(records) if record.get("status") in LIVE), None)
        if live is None:
            live = next((record for record in reversed(records) if record.get("status") in RUNNING), None)
        if live is not None:
            return look.record_tone(live, stuck=bool((progress or {}).get("maybe_stuck")))
        if subagents:
            return "running"
        if council_state == "awaiting_owner":
            return "waiting"
        if council_state == "running":
            return "running"
        if latest is not None and latest.get("status") == "continued":
            latest = next((record for record in reversed(records) if record.get("status") in STATE_WORDS), None)
        if latest is not None and board_read.set_aside(latest, questions):
            latest = {**latest, "status": "done"}  # As ``word``.
        if latest is None:
            if council_state == "done":
                return "unseen" if unseen else "done"
            if council_state == "stopped":
                return "cancelled"
            if council_state == "failed":
                return "failed"
            return "cancelled" if never_started(records) else "idle"
        if latest.get("status") not in STATE_WORDS:
            return "idle"
        return look.record_tone(latest, seen=not unseen)

    def rows(self, state, topic) -> list:
        """The user and assistant lines of the topic's history, from a cache that is read again when the active or archived files changed."""
        path = state / "topics" / topic / "history.jsonl"
        stamp = history_stamp(path)
        if stamp is None:
            return []
        kept = self.shared.recall(self.history, topic)
        if kept and kept[0] == stamp:
            return kept[1]
        rows = []
        for line in history_lines(path):
            try:
                row = fast_json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") in ("user", "assistant"):
                rows.append(row)
        self.shared.keep(self.history, topic, (stamp, rows), HISTORY_KEPT)
        return rows

    def turns(self, state, topic, records, latest, word, project=None, now=0.0, questions=(), form=None, butler=False,
              tracks=(), track_reads=None, track_live=None, *,
              live_record=None, live_trace=None, live_activity=None) -> tuple:
        """([turn data with seq], number of turns in the history) for ``topic``: the newest TURNS_KEPT, and one more for the task that runs
        (its progress notes as the body), waits (for an answer, or for 开始 on the launch card ``form``: ``start_turn``) or ended without an
        answer. The newest EXTRA_TURNS answers of a task also carry its process, plan and figures (core web_turns.py). A project's lead
        (``project``, its record) has its own reading: ``lead_turns``."""
        rows = self.rows(state, topic)
        wakes = {}
        if project is not None:
            wakes = web_pairing.lead_starts(state, project, records, came=lambda member: self.first_came(state, member),
                                            label=lambda member: self.label_of(state, member),
                                            topic=lambda member: self.kept_json(topic_file(state, member))[0])
        answered = web_pairing.answered(questions, records)
        entries = (self.lead_entries(state, topic, project, rows, records, wakes, answered, questions) if project is not None
                   else self.entries(rows, records, answered, questions, topic=topic))
        total = len(entries)
        self.count_unpaired(topic, entries)
        before = web_pairing.retried(records, entries)
        out = []
        seqs = {} if topic in self.collab_topics else None  # The seq of each answer turn by its task, for the evidence of a collaboration.
        if seqs is not None:
            self.job_seqs[topic] = seqs
        for seq, (at, data, job) in enumerate(entries, 1):
            if seqs is not None and job is not None and data.get("role") == "agent":
                seqs[str(job.get("job_id") or "")] = seq
            if seq <= total - TURNS_KEPT:
                continue
            turn = {"topic_key": topic, "seq": seq, **data}
            if job is not None and data.get("role") == "agent":
                turn["job_id"] = str(job.get("job_id") or "")
                web_pairing.put_images(turn, self.images.shown(job, topic, data.get("started_at"), self.now) if self.images else [])
                files = self.artifacts(state, job)
                if files:
                    turn["artifacts"] = files
                review_page = web_turns.review_page_of(state, job, self.now)
                if review_page:
                    turn["review_page"] = review_page
            if job is not None:
                extra = self.ended_extras(state, job) if seq > total - EXTRA_TURNS else self.ended_figures(state, job)
                if "steps" in extra and steps_expired(turn, self.now):
                    extra = {key: value for key, value in extra.items() if key != "steps"}  # Not the cached dict: others read it.
                turn.update(extra)
                self.fold_usage(state, turn, before.get(id(job)) or ())
                # The memory notes are written after the turn has ended (app/memory_collect.py), maybe within the same
                # second as its end: read them from the record every time, not from the cache.
                notes = web_turns.notes_of(job)
                if notes:
                    turn["notes"] = notes
                else:
                    turn.pop("notes", None)
            if job is not None:
                # Why it did not succeed and what next, with what the page's buttons do (web_turns.failure_of). Not of a task
                # still running: its answer line is written once its result has gone out and before its record says so
                # (app/worker.py deliver), and a look in between read it as 没发出去.
                fail = web_turns.failure_of(job, state_dir=state) if job.get("status") not in RUNNING else None
                if fail:
                    turn["failure"] = fail
                    if turn.get("role") == "agent":
                        # The line the history has is the stop's own words (or an answer that never went out), not an answer
                        # (data contract v10): an 官方拒绝 is no finished turn with the stop message as its conclusion.
                        turn["status"] = "failed"
                else:
                    turn.pop("failure", None)
            if job is not None:
                estimate_of(job, turn)
            if job is not None and wakes.get(job_key(job.get("message_id"), job.get("job_id"))):
                turn["started_topics"] = wakes[job_key(job.get("message_id"), job.get("job_id"))]
            if job is not None and data.get("role") == "agent":
                self.room_fields(state, turn, job, butler=butler, lead=project is not None)
                # Not on a line drawn as failed (``fail``: a stop written after its done, an answer that did not go out):
                # the page takes the field for a finished member turn that needs nothing of the owner.
                handed = self.handed_back(state, job) if not fail and turn.get("status") == "done" else ""
                if handed:
                    turn["handed_back"] = handed
            out.append(turn)
        job = (
            next((r for r in reversed(records) if r.get("status") in ("running", "cancel_requested")), None)
            or next((r for r in reversed(records) if r.get("status") == "waiting_user" and not board_read.set_aside(r, questions)), None)
            or next((r for r in reversed(records) if r.get("status") == "queued"), None)
        )
        if job is not None:
            jid = str(job.get("job_id") or "")
            if (any(entry_job is job or (jid and entry_job is not None and str(entry_job.get("job_id") or "") == jid)
                    for _, _, entry_job in entries)
                    or (jid and rows and rows[-1].get("role") != "user" and str(rows[-1].get("job_id") or "") == jid)):
                job = None  # Its answer is already present, including waiting_user and a later queued owner line.
        if (job is None or job.get("status") not in LIVE) and track_live is not None:
            job = track_live
        if job is not None:
            same_live = job is live_record
            reuse_trace = (live_trace or {}) if same_live else None
            reuse_activity = live_activity if same_live else None
            queued_owners = [t for t in out if t.get("role") == "owner" and t.get("status") == "queued"]
            if queued_owners and job.get("status") != "queued":
                base_seq = out[0]["seq"] if out else 1
                normal = [t for t in out if not (t.get("role") == "owner" and t.get("status") == "queued")]
                live = self.live_turn(
                    state, topic, total + 1, job, wakes, now,
                    butler=butler, snapshot=reuse_trace, activity=reuse_activity,
                )
                self.mark_collab(live, job.get("message_id"))
                out = [*normal, live, *queued_owners]
                for idx, item in enumerate(out):
                    item["seq"] = base_seq + idx
                with self.shared.lock:
                    self.shared.live_turn_seq[job_key(job.get("message_id"), job.get("job_id"))] = int(live["seq"])
            else:
                live = self.live_turn(
                    state, topic, total + 1, job, wakes, now,
                    butler=butler, snapshot=reuse_trace, activity=reuse_activity,
                )
                out.append(live)
                self.mark_collab(out[-1], job.get("message_id"))
                with self.shared.lock:
                    self.shared.live_turn_seq[job_key(job.get("message_id"), job.get("job_id"))] = int(live["seq"])
        elif latest is not None and latest.get("status") in ("failed", "interrupted", "cancelled") and (not rows or rows[-1].get("role") == "user"):
            at = epoch_seconds(latest.get("updated_at")) or 0
            ended = {"topic_key": topic, "seq": total + 1, "role": "agent", "body": web_sync.clip(latest.get("status_message") or ""),
                     "status": "stopped" if latest.get("status") == "cancelled" else "failed", "job_id": str(latest.get("job_id") or ""),
                     "started_at": board_read.started_at(latest), "ended_at": at, "artifacts": []}
            ended.update(self.ended_extras(state, latest))
            fail = web_turns.failure_of(latest, state_dir=state)
            if fail:  # A stop the owner did not make (官方拒绝, a guard) did not succeed either (data contract v10).
                ended["failure"], ended["status"] = fail, "failed"
            self.mark_collab(ended, latest.get("message_id"))
            out.append(ended)
        elif records and records[-1].get("status") == "cancelled" and records[-1].get("never_started") and rows \
                and rows[-1].get("role") == "user":
            # The owner's last words were never run: their task waited for 开始 (or in the queue) and was cancelled. Without a
            # line for it the page drew 排队中… under them for good (launch cards closed by a stop, say).
            unstarted = records[-1]
            why = str(unstarted.get("status_message") or "").strip()
            out.append({"topic_key": topic, "seq": total + 1, "role": "agent", "status": "stopped",
                        "body": web_sync.clip(UNSTARTED_WORDS + (f"（{why}）" if why else "")),
                        "job_id": str(unstarted.get("job_id") or ""), "started_at": 0,
                        "ended_at": epoch_seconds(unstarted.get("updated_at")) or 0, "artifacts": []})
        elif form and latest is not None and (not rows or rows[-1].get("role") == "user"):
            out.append(self.start_turn(state, topic, total + 1, latest, form))
        if tracks:
            anchors = [at for at, _, _ in entries]
            out.extend(self.track_turns(state, topic, tracks, anchors, track_reads or {}))
        return out, total

    def track_turns(self, state, topic, tracks, anchors, reads) -> list:
        """Completed turns from the butler's parallel tracks (slots 1..SLOTS), folded under the butler's ``topic_key``
        with stable anchor ``seq`` and distinct ``track`` / ``track_seq``."""
        out = []
        for slot, track in tracks:
            records, asked = reads.get(track, ([], []))
            rows = self.rows(state, track)
            if not rows and not records:
                continue
            answered = web_pairing.answered(asked, records)
            entries = self.entries(rows, records, answered, asked, topic=topic)
            total = len(entries)
            before = web_pairing.retried(records, entries)
            for track_seq, (at, data, job) in enumerate(entries, 1):
                if track_seq <= total - TURNS_KEPT:
                    continue
                seq = max(1, bisect.bisect_right(anchors, at))
                turn = {"topic_key": topic, "seq": seq, **data, "track": slot, "track_seq": track_seq}
                if job is not None and data.get("role") == "agent":
                    turn["job_id"] = str(job.get("job_id") or "")
                    web_pairing.put_images(turn, self.images.shown(job, track, data.get("started_at"), self.now) if self.images else [])
                    files = self.artifacts(state, job)
                    if files:
                        turn["artifacts"] = files
                if job is not None:
                    extra = self.ended_extras(state, job) if track_seq > total - EXTRA_TURNS else self.ended_figures(state, job)
                    if "steps" in extra and steps_expired(turn, self.now):
                        extra = {key: value for key, value in extra.items() if key != "steps"}
                    turn.update(extra)
                    self.fold_usage(state, turn, before.get(id(job)) or ())
                    notes = web_turns.notes_of(job)
                    if notes:
                        turn["notes"] = notes
                    else:
                        turn.pop("notes", None)
                    fail = web_turns.failure_of(job, state_dir=state) if job.get("status") not in RUNNING else None
                    if fail:
                        turn["failure"] = fail
                        if turn.get("role") == "agent":
                            turn["status"] = "failed"
                    else:
                        turn.pop("failure", None)
                    estimate_of(job, turn)
                if job is not None and data.get("role") == "agent":
                    self.room_fields(state, turn, job, butler=True, lead=False)
                out.append(turn)
        return out

    @staticmethod
    def start_turn(state, topic, seq, job, form) -> dict:
        """The turn of the owner's words whose task ``job`` waits for 开始 on the launch card ``form`` (core/board_read.py launch_form):
        等你 (``status`` waiting), what to do, what 开始 would run them with, and a link that opens the card in Feishu when one is
        known (app/topic_links.py, from its file only: the push reads no message from Feishu). 2026-11-21 T622: without it the page
        drew 排队中… under the words, said 等你 with nothing to act on, and (the topic's ``round`` counting the task) numbered them a
        round past it, under 再早的 1 轮网页上没有载入."""
        choice = launch_choice(form)
        runs = " · ".join(part for part in (choice["label"], f"思考预算 {choice['effort']}" if choice["effort"] else "",
                                            f"工作区 {choice['workspace']}" if choice["workspace"] else "") if part)
        link = start_link(state, topic, form.get("message_id"))
        lines = [START_WORDS + "。"]
        if runs:
            lines.append(f"点了开始会用：{runs}（卡上还能改）。")
        lines.append(f"[去飞书点开始]({link})" if link else "启动卡在飞书里这个话题的话题串中。")
        return {"topic_key": topic, "seq": seq, "role": "agent", "status": "waiting", "body": web_sync.clip("\n\n".join(lines)),
                "job_id": str(job.get("job_id") or ""), "started_at": board_read.started_at(job), "ended_at": 0, "artifacts": []}

    def entries(self, rows, records, answered=None, questions=(), topic="") -> list:
        """[(time, turn data, job record or None)] of a topic's history lines; the job only on an assistant line. ``answered``
        (``answered``): the turns that answered a question card get its ``answers``. An owner line says who said it and
        what the page shows of it (``said``)."""
        out, by_message = [], {}
        has_active = any(r.get("status") in ("running", "cancel_requested", "waiting_user") for r in records)
        queued_mids = ({str(r.get("message_id") or "") for r in records if r.get("status") == "queued" and r.get("message_id")}
                       if has_active else set())
        for row, job, asked in web_pairing.pair(rows, records, questions):
            at = epoch_seconds(row.get("time")) or 0
            owner = row.get("role") == "user"
            if owner:
                row = self.owner_row(row, topic, at, job)
            body = row.get("display_content") if owner and row.get("display_content") else row.get("content")
            mid = str(row.get("message_id") or "")
            data = {"role": "owner" if owner else "agent", "body": web_sync.clip(body),
                    "status": "queued" if (owner and mid and mid in queued_mids) else "done", "job_id": "",
                    "started_at": at, "ended_at": at, "artifacts": []}
            if owner:
                self.said(data, row, asked)
                web_pairing.put_images(data, row.get("images"))
                self.merge_edit(data, str(row.get("message_id") or ""), by_message)
                self.mark_collab(data, row.get("message_id"), prompt=True)
            elif job is not None:
                self.mark_collab(data, job.get("message_id"))
            web_pairing.put_answers(data, answered, job, owner)
            out.append((at, data, None if owner else job))
        return out

    @staticmethod
    def merge_edit(data, message_id, by_message) -> None:
        """The owner's edit of a message sent into the running task as a line of its own (app/source_watch.py, message id
        ``edit-<message id>-<stamp>``) goes onto the line of the message it edits: that one shows the edited text, marked edited
        (its ``body`` stays the original), and the edit's own line is ``merged`` (the page leaves it out). Without the first line
        among these (older than the turns kept) the edit stays a line of its own. Data contract v19 (not both, the second as
        改过)."""
        if message_id.startswith(EDIT_PREFIX) and data.get("edited"):
            first = by_message.get(message_id[len(EDIT_PREFIX):].rsplit("-", 1)[0])
            if first is not None:
                first["display"], first["edited"] = data["display"], True
                data["merged"] = True
                return
        if message_id:
            by_message[message_id] = data

    def owner_row(self, row, topic, at, job=None) -> dict:
        """The owner's history line ``row`` as the page gets it: its words without local paths (web_images.scrub: the attachment
        block becomes its "附件：…" line) and, under ``images``, the refs of the images it came with (data contract v19). A line the
        butler or a lead handed on keeps only the owner's words and their "附件：…" line; its images are listed in the prompt of the
        task it started (``job``, paired by its message id), under "收到的附件"."""
        content = str(row.get("content") or "")
        clean = {**row, "content": web_images.scrub(content)}
        if row.get("display_content"):
            clean["display_content"] = web_images.scrub(row["display_content"])
        clean["images"] = []
        if self.images is not None:
            clean["images"] = self.images.sent(content, topic, at, self.now)
            own = job is not None and row.get("message_id") and str(job.get("message_id") or "") == str(row.get("message_id"))
            if not clean["images"] and own and "附件：" in content:
                clean["images"] = self.images.sent(web_images.listed(job.get("prompt_text")), topic, at, self.now)
        return clean

    def said(self, data, row, asked) -> None:
        """``data`` (an owner line's turn) takes web_said's fields (data contract v11): ``by`` always, ``display`` clipped as the
        body is; the answers of the question record ``asked`` when it has them (``put_answers`` may put them again)."""
        found = web_said.said(row, asked, self.origins)
        if found.get("display"):
            found["display"] = web_sync.clip(found["display"])
        if asked is not None and web_pairing.answer_rows(asked):
            found["answers"] = web_pairing.answer_rows(asked)
        data.update(found)

    # -- a project's lead ---------------------------------------------------------------------------------------------------

    def lead_entries(self, state, topic, project, rows, records, wakes, answered=None, questions=()) -> list:
        """The lead's conversation: the owner's words and the lead's answers, as ``entries``; a wake-up turn (the Bridge's, not the owner's
        words) is left out, with its answer unless the lead meant it for the owner (project_loop.reported), and what it started is a line of
        the page's own (role event); so is a member's end (the inbox's ``thread_end`` receipt). All in the order they happened."""
        out, shown, waking = [], set(), False
        running = {job_key(job.get("message_id"), job.get("job_id")) for job in records if job.get("status") in RUNNING or job.get("status") == "waiting_user"}
        for row, job, asked in web_pairing.pair(rows, records, questions):
            at = epoch_seconds(row.get("time")) or 0
            if row.get("role") == "user":
                waking = projects.is_wake(row.get("message_id"))
                if not waking:
                    row = self.owner_row(row, topic, at, job)
                    data = {"role": "owner", "body": web_sync.clip(row.get("display_content") or row.get("content")), "status": "done",
                            "job_id": "", "started_at": at, "ended_at": at, "artifacts": []}
                    self.said(data, row, asked)
                    web_pairing.put_images(data, row.get("images"))
                    web_pairing.put_answers(data, answered, job, True)
                    self.mark_collab(data, row.get("message_id"), prompt=True)
                    out.append((at, data, None))
                continue
            key = job_key(job.get("message_id"), job.get("job_id")) if job is not None else ""
            if waking and (job is None or not project_loop.reported(state, topic, key, record=project)):
                waking = False
                continue
            waking = False
            if key:
                shown.add(key)
            data = {"role": "agent", "body": web_sync.clip(row.get("content")), "status": "done", "job_id": "", "started_at": at,
                    "ended_at": at, "artifacts": []}
            web_pairing.put_answers(data, answered, job, False)
            if job is not None:
                self.mark_collab(data, job.get("message_id"))
            out.append((at, data, job))
        begun = None  # job key -> its record, built lazily once: a lead has hundreds of wake-ups and as many records.
        for key, started in wakes.items():  # What a wake-up turn nobody sees started.
            if key in shown or key in running or not started:
                continue
            if begun is None:
                begun = {job_key(job.get("message_id"), job.get("job_id")): job for job in reversed(records)}
            at = board_read.started_at(begun[key]) if key in begun else 0
            words = "、".join((f"T{each['number']} " if each["number"] else "") + each["title"] for each in started)
            out.append((at, {"role": "event", "body": "负责人派出了 " + words, "status": "done", "job_id": "", "started_at": at, "ended_at": at,
                             "artifacts": [], "started_topics": started}, None))
        for at, words in self.member_ends(state, project):
            out.append((at, {"role": "event", "body": words, "status": "done", "job_id": "", "started_at": at, "ended_at": at, "artifacts": []}, None))
        out.sort(key=lambda entry: entry[0])
        return out

    def member_ends(self, state, project) -> list:
        """[(time, "T34 做完了")] of the project's inbox: every receipt of a member's end, ordered stably.

        Never slices to a fixed tail (dropping older receipts would shift every later lead line's seq and overwrite
        older rows on the web page). On transient OSError or missing folder stamp, keeps any previously cached ends
        without refreshing the cache clock so the next pass retries while seq stays stable."""
        pid = project["id"]
        folder = project_lead.inbox_dir(state, pid)
        stamp = file_stamp(folder)
        clock = time.monotonic()
        cached = self._member_ends_cache.get(pid)
        last = list(cached[3]) if cached is not None else []
        if stamp is None:
            return last
        if cached is not None and cached[0] == stamp and cached[2] and clock - cached[1] < FOLDER_SECONDS:
            return last
        try:
            names = sorted(path.name for path in folder.glob("*.json"))
        except OSError:
            return last
        seen = self.receipts.setdefault(pid, {})
        for name in names:
            if name not in seen:
                try:
                    raw = (folder / name).read_text(encoding="utf-8")
                except OSError:
                    if cached is not None:
                        return last
                    continue
                try:
                    row = fast_json.loads(raw)
                except ValueError:
                    row = {}
                seen[name] = row if isinstance(row, dict) and row.get("kind") == "thread_end" else {}
        for name in set(seen) - set(names):
            seen.pop(name, None)
        found = []
        for name in names:
            row = seen.get(name) or {}
            words = web_turns.event_words(row.get("text"))
            if words:
                found.append((float(row.get("at") or 0), words))
        found.sort(key=lambda pair: pair[0])
        self._member_ends_cache.pop(pid, None)
        self._member_ends_cache[pid] = (stamp, clock, settled(stamp), tuple(found))
        while len(self._member_ends_cache) > MEMBER_ENDS_KEPT:
            evicted = next(iter(self._member_ends_cache))
            self._member_ends_cache.pop(evicted, None)
            self.receipts.pop(evicted, None)
        return found

    # -- a running turn -----------------------------------------------------------------------------------------------------

    def count_unpaired(self, topic, entries) -> None:
        """Logs (bridge.log, once each time the number changes) how many of the topic's answer turns have no task record: none should
        (pair), and one that has none reaches the page with no token, process or plan."""
        answers = [job for _, data, job in entries if data.get("role") == "agent"]
        missing = sum(1 for job in answers if job is None)
        if self.unpaired.get(topic, 0) != missing:
            self.unpaired[topic] = missing
            if self.log is not None:
                self.log(f"web sync topic {topic[:12]}: {missing} of {len(answers)} answer turns have no task record")

    def fold_usage(self, state, turn, before) -> None:
        """``turn``'s ``usage`` takes the tokens of the tasks ``before`` it (``retried``): what its answer cost in all."""
        for job in before:
            usage = self.ended_figures(state, job).get("usage")
            if not usage:
                continue
            mine = dict(turn.get("usage") or {"input": 0, "output": 0, "cache_read": 0, "total": 0})
            for name in ("input", "output", "cache_read", "total"):
                mine[name] = int(mine.get(name) or 0) + int(usage.get(name) or 0)
            turn["usage"] = mine

    def ended_figures(self, state, job) -> dict:
        """The figures alone (usage, seconds, speed, context) of an ended turn older than the newest EXTRA_TURNS, read once."""
        key = (job_key(job.get("message_id"), job.get("job_id")), str(job.get("updated_at")))
        found = self.shared.recall(self.figures, key)
        if found is None:
            found = web_turns.ended_figures(state, job)
            self.shared.keep(self.figures, key, found, FIGURES_KEPT)
        return found

    def handed_back(self, state, job) -> str:
        """``handed_back`` of the answer turn of ``job`` (web_turns.handed_back), read once a record time: the project's record
        and, for an answer, its question's and the asking turn's are read for it. Only a ``done`` record is asked and kept:
        the answer line is written while its record still says running, and record times are whole seconds, so a running record
        kept as '' could share its key with the done one written in the same second and hide it for good."""
        if job.get("status") != "done":
            return ""
        key = (job_key(job.get("message_id"), job.get("job_id")), str(job.get("updated_at")))
        found = self.shared.recall(self.shared.handed, key)
        if found is None:
            found = web_turns.handed_back(state, job)
            self.shared.keep(self.shared.handed, key, found, FIGURES_KEPT)
        return found

    def artifacts(self, state, job) -> list:
        """The 产物 of an answer turn (web_turns.artifacts_of, data contract v32), read again only while they can still change: after
        FILES_GOING seconds while one goes up; once settled, FILES_SETTLED after, only when its upload's ledger changed (重新上传 on a
        card rewrites the ledger, not the job's record; the files and what may be published of them are the job's, which has ended:
        2026-11-23 T678, the paths of every 产物 resolved again every 300 s were 197 thousand lstats a pass of the live topics); a
        turn without any is read once."""
        key = (job_key(job.get("message_id"), job.get("job_id")), str(job.get("updated_at")))
        now = self.now or time.time()
        hit = self.shared.recall(self.files, key)
        if hit is not None:
            at, items, ledger = hit
            going = any(item.get("uploading") for item in items)
            if not items or now - at < (FILES_GOING if going else FILES_SETTLED):
                self.files_due(at, items)
                return items
            if not going and ledger is not None and ledger == ledger_rev(state, job):
                self.shared.keep(self.files, key, (now, items, ledger), FIGURES_KEPT)
                return items
        items = web_turns.artifacts_of(state, job, now)
        # Read after them: an upload that changes the ledger in between went through "uploading", which is read again whole.
        self.shared.keep(self.files, key, (now, items, ledger_rev(state, job) if items else None), FIGURES_KEPT)
        self.files_due(now, items)
        return items

    def files_due(self, at, items) -> None:
        """The topic being built is built again (``due``) when these 产物, read at ``at``, are read again while one of them goes up
        (FILES_GOING after): its link comes with the upload's ledger, not with the job's record. One that could not go up waits for its
        topic's ``limit`` (重新上传 is a click on a card; 154 of the live 2471 ledgers keep an error for good: a file too large, a
        configuration path)."""
        if any(item.get("uploading") for item in items):
            self.due = min(self.due, at + FILES_GOING)

    def ended_extras(self, state, job) -> dict:
        """The process, plan and figures of an ended turn, read once (they do not change once it has ended)."""
        key = (job_key(job.get("message_id"), job.get("job_id")), str(job.get("updated_at")))
        found = self.shared.recall(self.extra, key)
        if found is None:
            found = web_turns.extras(state, job, False)
            self.shared.keep(self.extra, key, found, EXTRA_KEPT)
        return found

    def room_fields(self, state, turn, job, *, butler=False, lead=False) -> None:
        """The private chat's fields of an answer turn (data contract v23, app/web_room.py): a butler turn's ``handed``, an ordinary topic
        turn's ``relayed_at``; neither on a lead's (its answers are at the top level already)."""
        if butler:
            handed = self.room.handed(state, job, label=lambda topic: self.label_of(state, topic), project=lambda pid: self.project_of(state, pid),
                                      member=lambda topic: project_of(self.kept_json(topic_file(state, topic))[0]))
            if handed:
                turn["handed"] = handed
        elif not lead:
            at = self.room.relayed_at(job)
            if at:
                turn["relayed_at"] = int(at)

    def live_turn(self, state, topic, seq, job, wakes=None, now=0.0, butler=False, *,
                  snapshot=None, activity=None) -> dict:
        notes: list[tuple[float, str]] = []
        try:
            if snapshot is None:
                snapshot = load_trace(state, job) or {}
            steps = snapshot.get("steps") or {}
            for key in snapshot.get("step_order") or list(steps):
                step = steps.get(key) or {}
                if step.get("status") == "note" and step.get("title") == "进展说明" and step.get("detail"):
                    ts = float(step.get("started") or step.get("ended") or 0.0)
                    notes.append((ts, str(step["detail"])))
        except (OSError, ValueError, KeyError, TypeError):
            notes = []
        events = _live_events(state, job, notes)
        jkey = job_key(job.get("message_id"), job.get("job_id"))
        # Single source of truth for running turn.body: live-text.txt first, else Bridge progress notes
        # (native thinking/reasoning stays strictly in live_events and never enters turn.body).
        live_text = web_live.clip_tail_utf16(web_live.read_live_text(state, jkey))
        body = live_text if live_text else web_sync.clip("\n\n".join(text for _, text in notes if str(text or "").strip()))
        turn = {"topic_key": topic, "seq": seq, "role": "agent", "body": body,
                "status": "waiting" if job.get("status") == "waiting_user" else "running", "job_id": str(job.get("job_id") or ""),
                "started_at": board_read.started_at(job), "ended_at": 0, "artifacts": []}
        if job.get("status") == "cancel_requested":
            turn["stopping"] = True  # T1130: as the topic's progress ``stopping``.
        turn.update(web_turns.extras(
            state, job, job.get("status") in RUNNING, now or time.time(), snapshot, activity=activity,
        ))
        packed = _pack_live_events(events)
        if packed:
            turn["live_events"] = packed
        ls = web_live.read_live_state(state, job)
        ls_obj = web_live.live_stage_object(ls, job, state_dir=state)
        ls_seq = ls.get("live_seq") if isinstance(ls.get("live_seq"), int) else 0
        cur_live_seq = web_live.current_live_seq(topic, str(job.get("job_id") or ""), floor=ls_seq)
        if cur_live_seq > 0:
            turn["live_seq"] = cur_live_seq
        if ls_obj is not None:
            turn["live_stage"] = ls_obj
            if ls_obj.get("heartbeat_at") is not None:
                turn["heartbeat_at"] = ls_obj["heartbeat_at"]
            turn["process_alive"] = ls_obj.get("process_alive", True)
            if ls_obj.get("ttft_ms") is not None:
                turn["ttft_ms"] = ls_obj["ttft_ms"]
            if ls_obj.get("retry") is not None:
                turn["retry"] = ls_obj["retry"]
            if ls_obj.get("failover") is not None:
                turn["failover"] = ls_obj["failover"]
            if not ls_obj.get("redacted"):
                if ls_obj.get("reasoning_preview"):
                    turn["reasoning_preview"] = ls_obj["reasoning_preview"]
                if ls_obj.get("reasoning_chars"):
                    turn["reasoning_chars"] = ls_obj["reasoning_chars"]
        web_pairing.put_images(turn, self.images.shown(job, topic, turn["started_at"], now or time.time()) if self.images else [])
        estimate_of(job, turn)
        started = (wakes or {}).get(job_key(job.get("message_id"), job.get("job_id")))
        if started:
            turn["started_topics"] = started
        if butler:  # What it handed on so far (a running butler turn: its line under the owner's words, before it ends).
            self.room_fields(state, turn, job, butler=True)
        return turn

    # -- projects -------------------------------------------------------------------------------------------------------

    def project_items(self, state, chat, records=None, force=False) -> list:
        """An item per project. One is built again only when what it is built from changed (its record, its state word, the files of
        its folder: memory, meta, library), or with ``force`` (a pass started: True, every one; a set, those projects): a quick look
        every second reads no project's memory."""
        out = []
        doing = self.doing
        for record in projects.records(state, chat) if records is None else records:
            self.mark("projects")
            pid = record["id"]
            members = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
            lead = str(record.get("lead_topic_id") or "")
            word, why = self.project_state(record, [lead, *members], state=state)
            basis = (web_sync.rev(record), word, why, project_stamp(state, str(pid)))
            kept = self.shared.project_rows.get(pid)
            if kept is not None and kept[0] == basis and not (force is True or (isinstance(force, (set, frozenset)) and str(pid) in force)):
                out.append(kept[1])
                continue
            self.mark("projects memory")
            try:
                entries = project_memory.entries(state, record)
                # The read a member topic's turn takes (app/project_context.py memory_view): one without redaction, and a line
                # from a topic with redaction on as a topic with it on carries it.
                view = core_memory.project_view(entries, pid)
                carried = {item["ref"] for item in view["kept"]} | {
                    item["ref"] for item in core_memory.project_view(entries, pid, redacted=True)["kept"] if item["redacted"]}
                def number(topic):
                    return self.topic_number(state, topic)
                memory = [self.memory_row(row, pid, carried, number) for row in entries if not row["deleted"]]
                library = [self.library_row(state, row, number) for row in project_library.entries(state, pid) if not row.get("purged")]
                version = view["version"]
            except (OSError, ValueError):  # the rest of the project is still worth pushing
                memory, library, version = [], [], ""
            self.mark("projects progress")
            from covey.core import project_checklist
            checklist_topics = sorted(project_checklist.active_topics(record))
            body = {
                "title": str(record.get("name") or ""), "goal": project_lead.lead_goal(record), "status": word, "status_reason": why,
                "lead_topic_key": lead, "topic_keys": members, "checklist_topic_keys": checklist_topics,
                "memory": memory, "memory_version": version, "library": library,
                "started_at": web_pairing.moment(record.get("created_at")), "updated_at": web_pairing.moment(record.get("updated_at"))}
            if "coordinating" in record:
                body["is_steward"] = True
                body["coordinating"] = list(record["coordinating"])
                body["coordinating_count"] = len(record["coordinating"])
                body["answered_reviews"] = [
                    {"token": str(item.get("token") or ""), "topic_key": str(item.get("topic") or ""),
                     "source": dict(item["source"]),
                     "at": web_pairing.moment(item.get("at")), "text": str(item.get("text") or ""),
                     "grounds": [
                         (f"{ref.get('ref')} · {ref.get('text')}" if ref.get("text") else str(ref.get("ref") or ""))
                         for ref in (item.get("evidence") if isinstance(item.get("evidence"), list) else ())
                         if isinstance(ref, dict) and ref.get("ref")]}
                    for item in (record.get("triage") if isinstance(record.get("triage"), list) else ())
                    if isinstance(item, dict) and item.get("kind") == "answered"
                    and isinstance(item.get("source"), dict) and item.get("token") and item.get("topic")]
            if project_progress.enabled() and "coordinating" not in record and not record.get("expired"):
                try:
                    graph = project_progress.view(state, record)
                    body["progress_summary"] = project_progress.summary(graph, record)
                    body["progress_nodes"] = graph["nodes"]
                except (OSError, ValueError, KeyError, TypeError, OverflowError):
                    pass  # A damaged optional journal must not suppress the entire project.
            if record.get("expired"):
                body["expired"] = True
            pat = projects.pinned_at(record)
            if pat is not None:
                body["pinned_at"] = pat
            proj_lane = projects.lane_of(record)
            if proj_lane:
                body["lane"] = proj_lane
            item = web_sync.item("project", pid, body)
            with self.shared.lock:
                self.shared.project_rows[pid] = (basis, item)
            out.append(item)
        self.mark(doing)
        return out

    def topic_number(self, state, topic) -> int:
        """The T number of ``topic`` (0 when it has none yet), read once it has one: a number is never changed, and a project's
        memory and library name the same topics in every row (18 thousand reads of topic.json in two passes, 2026-11-23 T673)."""
        if not topic:
            return 0
        found = self.shared.numbers.get(topic)
        if found:
            return found
        label = board_read.topic_label(state, topic)[0]
        found = int(label[1:]) if label[1:].isdigit() else 0
        if found:
            self.shared.numbers[topic] = found
        return found

    @staticmethod
    def memory_row(row, project_id="", carried=(), number=None) -> dict:
        """One entry of a project's memory as core/memory.py reads it for a turn (docs/web.md 三层记忆): its words; who said it
        and who wrote it down (``asserted_by``, ``recorded_by``), its ``level`` (core/turn_source.py provenance) and the label
        ``said_by`` (你说的 for what the owner said, 它总结的 for the rest), ``by`` owner or lead; its ``layer`` (rule, decision,
        history; the style line is a rule of kind style) and the ``part`` a turn carries it in (rule, decision, reference 待核对参考;
        none for history), ``applies``, ``valid``, ``superseded_by``; its ``ref`` (as a turn's memory_ids name it), whether a
        member topic's next turn carries it (``carried``), and where it came from (``origin``: {at} and, when the entry knows,
        ``message_id`` or ``question`` with its ``item`` and ``index``, ``topic`` and its ``topic_number``, ``job``, the owner's
        words ``quote``). ``number``: a topic's T number, for ``topic_number``."""
        facts = core_memory.describe(row)
        out = {"id": str(row.get("id") or ""), "text": row["text"], "kind": row["kind"], "source": row["source"], "at": row["at"]}
        out.update(said_by=core_memory.OWNER_WORDS[core_memory.OWNER if facts["asserted_by"] == "owner" else core_memory.LEAD],
                   by=core_memory.OWNER if facts["asserted_by"] == "owner" else core_memory.LEAD, ref=f"project:{project_id}:{out['id']}",
                   **{key: facts[key] for key in ("asserted_by", "recorded_by", "level", "layer", "part", "applies", "valid",
                                                  "superseded_by")})
        if row["kind"] == "style":
            out["part"] = None
        out["carried"] = out["ref"] in carried
        origin = {"at": row["at"]} if row["at"] else {}
        origin.update({key: value for key, value in facts["origin"].items() if value})
        if origin.get("topic") and number is not None and number(origin["topic"]):
            origin["topic_number"] = number(origin["topic"])
        if origin:
            out["origin"] = origin
        if row.get("redacted"):
            out["redacted"] = True
        return out

    @staticmethod
    def library_row(state, row, number=None) -> dict:
        """One entry of a project's library as the page shows it; ``number``: a topic's T number (read from its topic.json without)."""
        out = {"name": row["name"], "link": row["ref"], "at": row["at"], "kind": web_turns.library_kind(row)}
        if row.get("size"):
            out["size"] = row["size"]
        if row.get("topic_id"):
            if number is not None:
                out["topic_number"] = number(row["topic_id"])
            else:
                label = board_read.topic_label(state, row["topic_id"])[0]
                out["topic_number"] = int(label[1:]) if label[1:].isdigit() else 0
        return out

    def project_state(self, record, topics, state=None) -> tuple:
        proj_state = record.get("state")
        if proj_state == projects.DONE:
            return "做完", "再说话会重开"
        if proj_state == projects.CANCELLED:
            return "已取消", ""
        if proj_state == projects.PAUSED:
            if record.get("state_reason") == projects.IDLE:
                return "收起", "没有新的事"
            return "停住", projects.REASON_WORDS.get(record.get("state_reason"), str(record.get("state_reason") or ""))
        is_steward = "coordinating" in record
        for topic in topics:
            if self.states.get(topic) != "等你":
                continue
            if is_steward:
                return "等你", "有问题等你回答"
            if topic in self.own_waiting:
                if self.own_waiting[topic]:
                    return "等你", "有问题等你回答"
                continue
            if state is not None:
                asking = [row for _, row in directory_store(Path(state) / "questions").query(topic_id=topic)
                          if board_read.asks(row)]
                if asking and all(row.get("steward") for row in asking):
                    continue
            return "等你", "有问题等你回答"
        return "在做", ""


def file_stamp(path):
    """(inode, mtime, size) of the file or folder at ``path``, None when there is none: every writer of a record replaces it whole (the
    inode moves), history.jsonl grows."""
    try:
        stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def history_stamp(path):
    """Cache stamp covering both active ``history.jsonl`` and its ``history.jsonl.archive/`` segments.

    Returns None only when neither the active file nor any archived segment exists.
    """
    path = Path(path)
    active = file_stamp(path)
    archive = path.parent / (path.name + ".archive")
    archive_dir = file_stamp(archive)
    if archive_dir is None:
        return (active, None, ()) if active is not None else None
    segments = []
    try:
        for entry in sorted(archive.iterdir(), key=lambda p: p.name):
            if not entry.is_file() or entry.is_symlink():
                continue
            if entry.name.endswith(".jsonl") or entry.name.endswith(".jsonl.gz"):
                seg = file_stamp(entry)
                if seg is not None:
                    segments.append((entry.name, seg))
    except OSError:
        pass
    if active is None and not segments:
        return None
    return (active, archive_dir, tuple(segments))


def settled(stamp, now=None) -> bool:
    """Whether a folder's ``stamp`` (``file_stamp``) is SETTLE_SECONDS old or older: a write after it moves its mtime on (None, no
    folder: its making moves the stamp)."""
    if stamp is None:
        return True
    return (time.time() if now is None else now) - stamp[1] / 1e9 >= SETTLE_SECONDS


def limit(topic) -> float:
    """How long after its last build the pass builds ``topic`` again whatever its inputs say: REBUILD_SECONDS less up to half of it, by
    the topic's id, so the topics of a big chat built in one pass do not all come due in the same pass again."""
    share = int(hashlib.sha1(str(topic).encode()).hexdigest()[:8], 16) / 0xFFFFFFFF
    return REBUILD_SECONDS * (1 - share / 2)


def ledger_rev(state, job):
    """A hash of the upload ledger of ``job``'s 产物 (core/checkpoint.py upload_ledger: one file), None when it cannot be read."""
    try:
        return web_sync.rev(upload_ledger(state, job["key"]))
    except (OSError, ValueError, KeyError, TypeError):
        return None


def stamps_by_name(files) -> dict:
    """{file stem: its stamp}: <state>/revisits/<topic id>.json by topic (core/revisits.py path)."""
    return {file.stem: file_stamp(file) for file in files}


def drafts_by_topic(files) -> dict:
    """{topic id: a hash of its drafts' records} of <state>/owner-send/ (core/owner_send.py), every status: what ``later_and_drafts`` shows of
    them changes only with one of these."""
    found = {}
    for file in files:
        record = read_object(file)
        found.setdefault(str(record.get("topic_id") or ""), []).append([file.name, record])
    return {topic: web_sync.rev(rows) for topic, rows in found.items()}


def parties(record) -> set:
    """The topics of a collaboration record: its integrator's and those it asked (Collector.read_collabs)."""
    return {str((record.get("integrator") or {}).get("key") or ""), *(str(ask.get("to")) for ask in record.get("asks") or ())} - {""}


def project_stamp(state, pid) -> tuple:
    """What a project's memory, its meta and its library are read from, as stats (each written whole and renamed over, so a change
    is a new inode): a quick look builds the project again only when one changed (Collector.project_items)."""
    out = []
    files = [project_memory.memory_path(state, pid), project_memory.meta_path(state, pid), project_library.index_path(state, pid)]
    if project_progress.enabled():
        files.append(project_progress.path(state, pid))
    for path in files:
        try:
            stat = path.stat()
        except OSError:
            out.append(())
            continue
        out.append((stat.st_ino, stat.st_mtime_ns, stat.st_size))
    return tuple(out)


def launch_choice(form) -> dict:
    """What the launch form ``form`` (core/board_read.py launch_form) would start its topic with now, from the selects it recorded
    (app/launch.py form_draft): {harness, model, model_name, label, effort, workspace}; {} without a form."""
    if not form:
        return {}
    key = str(form.get("selected_model") or "")
    entry = (form.get("models") or {}).get(key)
    entry = entry if isinstance(entry, dict) else {}
    harness, _, model = key.partition(":")
    harness, model = str(entry.get("harness") or harness or form.get("harness_id") or ""), str(entry.get("model") or model)
    defaults = form.get("form_defaults") if isinstance(form.get("form_defaults"), dict) else {}
    return {"harness": harness, "model": model, "model_name": str(entry.get("display_name") or "") or model_name(model),
            "label": str(entry.get("label") or ""), "effort": str(form.get("selected_effort") or ""),
            "workspace": str(defaults.get("path") or defaults.get("workspace") or "")}


def start_link(state, topic, card) -> str:
    """The applink that opens ``topic``'s launch card ``card`` in Feishu (app/topic_links.py link_for), from topic-links.json only
    (手上的事 keeps it there, app/overview.py link): '' when it is not there, as the push reads no message from Feishu."""
    def unread(message_id, profile):
        raise LookupError(message_id)
    try:
        return topic_links.link_for(state, topic, card=str(card or ""), fetch=unread)
    except (OSError, ValueError):  # no link, the words say where the card is
        return ""


def never_started(records) -> bool:
    """Whether a topic's last task was cancelled before it started (a launch card closed by a stop, one taken out of the queue)."""
    return bool(records) and records[-1].get("status") == "cancelled" and bool(records[-1].get("never_started"))


def gist_view(record):
    """A gist.json record (core/topic_gist.py) as the page shows it: {essence, goal, involves, related, changed, updated_at}; None
    without an essence."""
    from covey.core import topic_gist

    found = topic_gist.gist_of(record)
    return {**found, "updated_at": record.get("updated_at") or 0} if found else None


def project_of(data):
    """The ``TopicProject`` of a topic whose topic.json is ``data``, as core/projects.py topic_project reads it from the same file:
    a well formed ``project`` field {id, role}, else None."""
    field = data.get("project") if isinstance(data, dict) else None
    if isinstance(field, dict) and projects.valid_id(field.get("id")) and field.get("role") in projects.ROLES:
        return projects.TopicProject(field["id"], field["role"], str(data.get("chat_id") or ""))
    return None


def later_and_drafts(state, topic) -> dict:
    """A topic's ``revisit`` {at, what, set_at, running}: its 定时回看 (core/revisits.py, COVEY_REVISIT=1, state pending or, ``running``, fired: Covey's turn is out), and its
    ``owner_send``: the 代发 drafts that wait for the owner on their card in Feishu (core/owner_send.py drafted, or unsent and to be
    sent again; COVEY_OWNER_SEND, with a 代答 sender), each {id, to, state, preview, created_at}, newest first, at most
    DRAFTS_SHOWN. The page shows them and sends nobody anything: a draft goes out only from its card. {} for neither."""
    out = {}
    if revisits.enabled():
        found = revisits.read(state, topic)
        # An ordinary topic's only (a record left from before the topic joined a project is not shown; the Bridge's thread removes it).
        if (found.get("state") in (revisits.PENDING, revisits.FIRED) and isinstance(found.get("due_at"), (int, float))
                and revisit_rules.may_revisit(state, topic, str(found.get("chat_id") or ""))):
            item = {"at": round(found["due_at"]), "what": " ".join(str(found.get("look") or "").split())[:200],
                    "set_at": found.get("set_at"), "running": found.get("state") == revisits.FIRED,
                    "round": max(1, int(found.get("round") or 1)), "max_round": revisits.MAX_ROUND}
            mins = found.get("minutes")
            if not isinstance(mins, bool) and isinstance(mins, (int, float)):
                try:
                    if math.isfinite(mins) and mins > 0:
                        item["minutes"] = mins
                except OverflowError:
                    pass
            prog = revisits.clean_progress(found.get("progress"))
            if prog is not None:
                item["progress"] = prog
            out["revisit"] = item
    if owner_send.enabled():
        drafts = [row for row in owner_send_records.topic_records(state, topic) if row.get("status") in DRAFT_WAITS]
        if drafts:
            out["owner_send"] = [{
                "id": str(row.get("id") or ""), "to": str(row.get("to_label") or row.get("to") or "")[:60],
                "state": "waiting" if row.get("status") == "drafted" else "failed",
                "preview": " ".join(str(row.get("text") or "").split())[:120],
                "created_at": round(row["created_at"]) if isinstance(row.get("created_at"), (int, float)) else None,
            } for row in drafts[:DRAFTS_SHOWN]]
    return out


DRAFT_WAITS = ("drafted", "unsent")  # A draft that waits for the owner's 确认 on its card (app/owner_send.py decide).
DRAFTS_SHOWN = 5


def board_groups(rows, dismissed) -> dict:
    """topic id -> its group on the board (app/pins.py PinnedTopics.look ``rows``, without the topics the owner took off,
    ``dismissed``), as a core/look.py STATES key: waiting, running, stuck, or a result's (stopped, result, done, cancelled).
    A project's thread is its own topic here (the board's row is its project's cell, the record says which thread). The page
    counts 要你处理 by this (data contract v6 ``board``), so a stopped topic the board no longer lists (seen KEEP_SEEN ago,
    taken off with 不管了) is not 停住了 there either: a topic stopped and seen at once must not come back on the page as
    停住了 while the board has let it go."""
    out = {}
    for row in rows:
        if row["topic"] in dismissed:
            continue
        record = row.get("record") or {}
        topic = str(record.get("topic_id") or row["topic"])
        if row["group"] == "waiting":
            out[topic] = "waiting"
        elif row["group"] == "running":
            out[topic] = "running"
        else:
            out[topic] = look.record_tone(record, seen=row.get("seen") is not None)
    return out

