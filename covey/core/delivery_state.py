"""话题的交付状态 (docs/web.md 话题条目 ``delivery_state``): the layer of the 结果收件箱 a topic's result is in, and where the
commits of its newest delivery are now.

The four layers (``LAYER_WORDS``): 待拍板 (it waits for the owner: 等你), 报错停住 (停住了, 可能卡住), 已生效可用 (what it
delivered can be used now: a report or an analysis, or commits the release this machine runs has, those another topic's
land took along too) and 排队上线中 (commits on their way, with the step they are at: 排队合入, 自动测试中, 网页待审批…). The
layer is shown beside a topic's four states (app/web/web_collect.py topic_view) and leaves them, 要你处理 and the unread
counts as they are. A topic running, queued, idle or stopped by the owner has none.

Where the commits are is core/delivery_pipeline.py's alone (local files and the local git checkout, never a request):
``Looker`` measures it in a thread of its own, when a key was asked for that it never measured, when a file it read
moved (looked at by stat every LOOK_SECONDS) and every REDO_SECONDS anyway, and keeps each topic's stage for the readers
(the web page's collector, 手上的事), who never wait on git. A commit no checkout here has (another repository's, or one
made on a device) is said as the topic wrote it: 已提交待部署 without a ``deployed``, 已生效可用 with one.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from covey.core import delivery_pipeline as dp, versions
from covey.core.checkpoint import HEX, checkpoint_delivery, deployed, delivery_commits
from covey.core.state import epoch_seconds
from covey.core.text import no_paths
from covey.core.topic_repos import branch_name

DECIDE, ERROR, LIVE, SHIPPING = "decide", "error", "live", "shipping"
LAYER_WORDS = {DECIDE: "待拍板", ERROR: "报错停住", LIVE: "已生效可用", SHIPPING: "排队上线中"}
TONE_LAYERS = {"waiting": DECIDE, "stopped": ERROR, "stuck": ERROR}  # core/look.py STATES keys whose layer is their own.
RESULT_TONES = frozenset({"result", "done"})  # Those whose layer is where their delivery is.
DOC, CODE = "doc", "code"
# Commits nothing here can follow, said as the topic wrote them: no ``deployed`` (COMMITTED) or one (CLAIMED). UNKNOWN is
# the Looker's word for such commits.
COMMITTED, CLAIMED, UNKNOWN = "committed", "claimed", "unknown"
LIVE_STAGES = frozenset({dp.LIVE, CLAIMED})
# The pipeline's stages, least advanced first: a delivery of several commits is where the least advanced of them is.
ORDER = (dp.UNLANDED, dp.QUEUED_LAND, dp.LANDING, dp.LANDED, dp.HELD, dp.QUEUED_RELEASE, dp.RELEASING, dp.BRIDGE_LIVE,
         dp.LIVE)
# The short tag of a stage, what a row of the inbox or 手上的事 shows (``phase_of`` says some more precisely).
PHASES = {dp.LIVE: "已生效", dp.BRIDGE_LIVE: "网页待更新", dp.RELEASING: "自动上线中", dp.QUEUED_RELEASE: "排队测试",
          dp.HELD: "自动上线停住", dp.LANDED: "待上线", dp.LANDING: "合入测试中", dp.QUEUED_LAND: "排队合入",
          dp.UNLANDED: "待合入", COMMITTED: "已提交待部署", CLAIMED: "已部署"}
TEST_STEPS = ("test", "smoke")  # Steps of the automatic release (auto-release/current.json) that test: 自动测试中.
KEY_COMMITS = 8  # Commits of a delivery followed; a delivery naming more is where its first ones are.
# A delivery whose turn's record was last written longer ago is not followed: its commits are mostly off the main line
# the pipeline indexes (delivery_pipeline LINE_DEPTH, about four days of a busy repository), where each costs git calls
# again after every restart (a deploy restarts the Bridge): a month of topics kept a measure running git for minutes.
FOLLOW_DAYS = 3
COMMITS_SHOWN = 3
DETAIL_CHARS = 120
LOOK_SECONDS, REDO_SECONDS = 5.0, 60.0
UNKNOWN_SECONDS = 600  # A commit no checkout here has is asked of git again this much later (it may be fetched since).
KEEP_SECONDS = 1800  # A key not asked for this long is forgotten.
MEASURE_MAX = 64  # Keys never measured that one look measures (a new process has hundreds: a few looks take them all).


def newest(records) -> tuple[dict, dict]:
    """(the record, its delivery) of the newest of ``records`` (oldest first) whose checkpoint wrote a ``delivery``
    (core/longtask.py keeps it on the record, cleaned by core/checkpoint.py checkpoint_delivery); ({}, {}) for none."""
    for record in reversed(records):
        found = checkpoint_delivery({"delivery": record.get("delivery")})
        if found:
            return record, found
    return {}, {}


def commits_of(delivery) -> tuple:
    """The commit ids of ``delivery``, lower case, at most KEY_COMMITS: what ``Looker`` follows (words that are no commit
    id, "bridge/x 分支", are not followed)."""
    return tuple(commit.lower() for commit in delivery_commits(delivery) if HEX.fullmatch(commit))[:KEY_COMMITS]


def followed(record, now=None) -> bool:
    """Whether the commits of ``record``'s delivery are still followed: the record written within FOLLOW_DAYS (one with no
    time of the Bridge's is)."""
    at = epoch_seconds(record.get("updated_at"))
    return at is None or (time.time() if now is None else now) - at < FOLLOW_DAYS * 86400


def topic_key(record, delivery, number, topic_id) -> tuple | None:
    """The ``Looker`` key of a topic's newest delivery: (its commits, the land name of its branch: core/topic_repos.py
    branch_name, '' without a T number); None when there is nothing it follows: no commit id, a turn that ran on a device
    (its commits are on that machine), a delivery no longer ``followed``."""
    commits = commits_of(delivery)
    if not commits or record.get("device") or not followed(record):
        return None
    return commits, dp.land_name(branch_name(number, topic_id)) if number and topic_id else ""


def phase_of(src: dp.Sources, ctx: dp.Context, found: dict) -> str:
    """The short tag of a stage the pipeline gave (``found``: {stage, words}), with what it is doing where that says more:
    the step the automatic release is at, how the web page stands, a member's machine waiting for its upgrade."""
    stage = found["stage"]
    if stage == dp.RELEASING:
        current = src.auto.current
        doing = [step["key"] for step in (current["steps"] if current else ()) if step["state"] == dp.DOING]
        return "自动测试中" if doing and doing[-1].startswith(TEST_STEPS) else PHASES[stage]
    if stage == dp.BRIDGE_LIVE:
        return {dp.PUBLISHING: "网页发布中", dp.APPROVAL: "网页待审批"}.get(ctx.align["state"] if ctx.align else "", PHASES[stage])
    if stage == dp.LANDED and src.role == dp.MEMBER:
        return "等本机升级"
    if stage == dp.QUEUED_LAND and found["words"].startswith(dp.LAND_FAILED):
        return dp.LAND_FAILED
    if stage == dp.HELD and src.auto.paused:
        return "自动上线暂停"
    return PHASES[stage]


def code_fields(delivery, stage) -> dict:
    """What ``state_of`` says of a delivery with commits or a ``deployed``, where ``stage`` (``Looker.stage``) says they
    are: {stage, phase, detail, measured, held?, commits?, commits_more?}."""
    commits = commits_of(delivery)
    shown = {"commits": [commit[:dp.SHORT] for commit in commits[:COMMITS_SHOWN]]} if commits else {}
    if len(commits) > COMMITS_SHOWN:
        shown["commits_more"] = len(commits) - COMMITS_SHOWN
    if stage["stage"] == UNKNOWN:
        if deployed(delivery):
            return {"stage": CLAIMED, "phase": PHASES[CLAIMED], "measured": False,
                    "detail": versions.clip(no_paths(delivery["deployed"]), DETAIL_CHARS), **shown}
        return {"stage": COMMITTED, "phase": PHASES[COMMITTED], "measured": False, "detail": "写了提交，没写部署到哪", **shown}
    return {"stage": stage["stage"], "phase": stage["phase"], "measured": True, "detail": versions.clip(stage["words"], DETAIL_CHARS),
            **({"held": True} if stage.get("held") else {}), **shown}


def state_of(tone, delivery, stage=None) -> dict | None:
    """A topic's ``delivery_state`` from its ``tone`` (core/look.py STATES key), its newest ``delivery`` and where that
    delivery's commits are (``stage``: ``Looker.stage``'s, {stage: UNKNOWN} for commits nothing here can follow, None
    while they are not measured yet). {layer, label, kind, …``code_fields``}; None for a topic in no layer, and for a
    result whose commits are not measured yet (rather than a layer it would leave a moment later)."""
    layer = TONE_LAYERS.get(tone)
    if layer is None and tone not in RESULT_TONES:
        return None
    if not (delivery_commits(delivery) or deployed(delivery)):
        layer = layer or LIVE
        return {"layer": layer, "label": LAYER_WORDS[layer], "kind": DOC}
    if stage is None:
        return {"layer": layer, "label": LAYER_WORDS[layer], "kind": CODE} if layer else None
    fields = code_fields(delivery, stage)
    layer = layer or (LIVE if fields["stage"] in LIVE_STAGES else SHIPPING)
    return {"layer": layer, "label": LAYER_WORDS[layer], "kind": CODE, **fields}


def topic_state(looker, tone, records, number, topic_id) -> dict | None:
    """``state_of`` of a topic whose job records are ``records`` (oldest first), its commits' stage as ``looker`` (a
    ``Looker``) last measured it; ``number``: its T number (0: none). Commits no longer ``followed`` have no stage: a
    result of them has no layer, rather than one guessed."""
    if tone not in TONE_LAYERS and tone not in RESULT_TONES:
        return None
    record, delivery = newest(records)
    key = topic_key(record, delivery, number, topic_id)
    if key:
        stage = looker.stage(key)
    elif commits_of(delivery) and not record.get("device"):
        stage = None
    else:
        stage = {"stage": UNKNOWN}
    return state_of(tone, delivery, stage)


class Looker:
    """Where topics' commits are, for readers that must not wait on git (the page's collector, 手上的事): ``look`` starts a
    measure in a thread of its own when one is due and returns at once; ``stage`` answers from the last measure, None
    for a key not measured yet (the next measure takes it)."""

    def __init__(self, state_dir, home=None) -> None:
        self.state_dir, self.home = Path(state_dir), home
        self.lock = threading.Lock()
        self.found: dict = {}  # key -> its stage: {stage, words, phase, held?}, or {stage: UNKNOWN}
        self.asked: dict = {}  # key -> when a reader last asked for it
        self.tried: dict = {}  # key -> when a measure last took it (one git could not answer stays unmeasured till REDO)
        self.unknown: dict = {}  # commit -> until when no checkout here is taken to have it (UNKNOWN_SECONDS)
        self.watched: tuple = ()  # What the last measure read (core/delivery_pipeline.py Sources.watched)
        self.seen: tuple = ()  # Their stamps then
        self.stat_at = 0.0
        self.measured_at = 0.0
        self.thread: threading.Thread | None = None  # The measure under way, or the last one

    def stage(self, key) -> dict | None:
        """The stage of ``key`` (``topic_key``) as last measured; None when it has not been yet."""
        with self.lock:
            self.asked[key] = time.time()
            return self.found.get(key)

    def due(self, now) -> bool:
        """Whether a measure is due at ``now``: a key asked for and never tried, REDO_SECONDS since the last, or (looked at
        by stat at most every LOOK_SECONDS) a file the last one read that moved. Never while no key is asked for."""
        with self.lock:
            if not self.asked:
                return False
            if any(key not in self.tried for key in self.asked) or now - self.measured_at >= REDO_SECONDS:
                return True
            if now - self.stat_at < LOOK_SECONDS:
                return False
            self.stat_at = now
            watched, seen = self.watched, self.seen
        return dp.stamps(watched) != seen

    def look(self, now=None, log=None) -> None:
        """A measure started in its own thread when one is due and none is under way; never waits for it. ``log``: where a
        measure that failed says why."""
        now = time.time() if now is None else now
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
        if not self.due(now):
            return
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
            self.thread = threading.Thread(target=self.measure, args=(log,), name="delivery-state", daemon=True)
            self.thread.start()

    def measure(self, log=None) -> None:
        """Every key asked for in the last KEEP_SECONDS measured again (MEASURE_MAX of those never measured, the latest asked
        first), the pipeline gathered once for all of them."""
        now = time.time()
        with self.lock:
            self.asked = {key: at for key, at in self.asked.items() if now - at < KEEP_SECONDS}
            self.found = {key: value for key, value in self.found.items() if key in self.asked}
            self.tried = {key: at for key, at in self.tried.items() if key in self.asked}
            fresh = sorted((key for key in self.asked if key not in self.found), key=self.asked.get, reverse=True)
            keys = [key for key in self.asked if key in self.found] + fresh[:MEASURE_MAX]
        self.unknown = {commit: until for commit, until in self.unknown.items() if until > now}
        try:
            src = dp.gather(self.state_dir, home=self.home)
            seen = dp.stamps(src.watched)
            ctx = dp.context(src)
            measured = {key: self.measure_key(src, ctx, key, now) for key in keys}
        except Exception as exc:  # noqa: BLE001 - a progress file of an odd shape: no stage this time, said in the log
            if log is not None:
                log(f"delivery state not measured: {type(exc).__name__}: {exc}")
            with self.lock:
                self.measured_at = now
                self.tried.update(dict.fromkeys(keys, now))
            return
        with self.lock:
            for key, found in measured.items():
                if found is not None:
                    self.found[key] = found
            self.tried.update(dict.fromkeys(keys, now))
            self.watched, self.seen, self.measured_at = src.watched, seen, now

    def measure_key(self, src: dp.Sources, ctx: dp.Context, key, now) -> dict | None:
        """The stage of ``key``: the least advanced of its commits a checkout here has (ORDER), with its ``phase`` and
        whether its release stopped (``held``); {stage: UNKNOWN} when no checkout here has any of them; None when git
        cannot tell one of them now."""
        commits, name = key
        rows = []
        for commit in commits:
            if self.unknown.get(commit, 0) > now:
                continue
            if not (dp.full(src.repos["core"], commit) or dp.full(src.repos["ext"], commit)):
                self.unknown[commit] = now + UNKNOWN_SECONDS
                continue
            found = dp.topic_stage(src, ctx, commit, name)
            if found is None:
                return None
            rows.append(found)
        if not rows:
            return {"stage": UNKNOWN}
        least = min(rows, key=lambda row: ORDER.index(row["stage"]))
        held = least["stage"] == dp.HELD or least["words"].startswith(dp.LAND_FAILED)
        return {**least, "phase": phase_of(src, ctx, least), **({"held": True} if held else {})}


_LOOKERS: dict = {}
_LOOKERS_LOCK = threading.Lock()


def looker(state_dir) -> Looker:
    """The ``Looker`` of the state directory ``state_dir``: one a process, shared by every reader of it."""
    with _LOOKERS_LOCK:
        found = _LOOKERS.get(str(state_dir))
        if found is None:
            found = _LOOKERS[str(state_dir)] = Looker(state_dir)
        return found
