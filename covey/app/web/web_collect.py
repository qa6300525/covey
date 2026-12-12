"""网页工作台同步的收集 (app/web/web_sync.py): ``Collector`` reads the records of the owner's chat and makes the items (topics, turns, questions, projects)
the page is sent; a topic of a group the page shows (``scope``, data contract v61) is read in its group. Reading only: it sends nothing and holds no lock (rule 1, AGENTS.md). The reading rules are in app/web/web_sync.py's docstring."""

from __future__ import annotations

import bisect
import collections
import copy
import dataclasses
import hashlib
import html
import itertools
import json
import math
import re
import threading
import time
from pathlib import Path

from covey.app import topic_links
from covey.app.butler import butler_asks
from covey.app.butler.butler_handoff import MERGED
from covey.app.panels import bg_commands, owner_ledger, pins, revisits as revisit_rules
from covey.app.turns import live, worker_failover
from covey.app.web import web_images, web_pairing, web_room, web_said, web_session, web_switch, web_turns
from covey.app.project import project_lead, project_loop
from covey.app.proxy import owner_send
from covey.cards.owner_send import PICKS as DRAFT_PICKS
from covey.app.project.project_facts import checkpoint_next, progress_line, rebound
from covey.core import agent_command, bg, board_read, butler_tracks, collab, collab_records, delivery_state, failure, file_cache, history_index, job_archive, look, memory_words, notes, project_actions, project_checklist, project_library, project_memory, project_proposals, projects, revisit_checks, revisits, schedules, store, topic_first, topic_gist, turn_source, turn_words, waiting, web_sync
from covey.core import butler_settings, owner_send as owner_send_records
from covey.core import worker_failover as pool_rules
from covey.core import topic_pins
from covey.core import memory as core_memory, memstore
from covey.core import progress as turn_progress
from covey.core.attachments import split_message_words, strip_topic_root
from covey.core.history_storage import history_lines
from covey.core.butler import butler_topic_id, is_butler_root_or_track, is_butler_topic
from covey.core.butler import enabled as butler_on
from covey.core.checkpoint import current as current_checkpoint, upload_ledger
from covey.core.jobs import job_key, records_dir, select_job_records, topic_job_records, topic_turns, topic_window
from covey.core.scheduler import is_answer_continuation, question_blocks_queue
from covey.core.metrics import run_start, timings_of
from covey.core.model_names import model_name
from covey.core.state import epoch_seconds, read_object
from covey.core import rich_md
from covey.core.figure import made as figure_made, read_canvas as figure_read_canvas
from covey.core.text import cut, local_links, no_paths
from covey.core.statuses import ENDED, NOT_ENDED, OPEN_QUESTIONS, RUNNING
from covey.core.store import directory_store
from covey.core.topics import topic_file
from covey.core.trace_store import load_trace

PASS_SLICE = 25  # Topics of a full pass looked at per step of the pass thread (a pass is many steps, never one long look).
TOPIC_DAYS = 30  # A full look takes the topics with a job written within this many days, and the pinned ones (置顶).
# A topic the pass leaves unbuilt because its inputs did not change (Collector.unchanged) is built again all the same at the latest
# this long after its last build, for what its inputs cannot say (``limit``: each topic's own, between half of it and all of it): an
# upload's ledger 重新上传 rewrote, an image another topic sent up, one gone with its message after KEEP_DAYS.
REBUILD_SECONDS = 1800.0
CLOSED_REBUILD_SECONDS = 6 * 3600.0  # Closed (done/cancelled) projects skip forced rebuilds every 15-30 min unless inputs move.
CLOSED_PROJECT_STATES = frozenset({projects.CANCELLED, projects.DONE})
DONE_HANDOVER_JOBS = 4096  # Collector.done_handover_jobs is cleared past this many (each look reads its records again).
FOLDER_SECONDS = 60.0  # A folder the pass reads whole (Collector.folder) is listed again at least this often, changed or not.
MENU_SECONDS = 60.0  # How long the model menu a topic's ``config`` reads is kept (Collector.menu).
# The quick look reads the board again at least this often (``Shared.board_at``), whatever its indexes say: 可能卡住 comes with time,
# and a proposal of 整理专项, a project a guard paused or a result seen in Feishu touch none of the indexes it reads. A pass reads it
# when it starts, but on the network disk a pass can take many minutes (its steps stuck 60 s and more: ``web sync pass stuck``).
BOARD_SECONDS = 60.0
# What the quick looks read of every project and of the live turns' traces, read again only when the file changed (2026-12-01 T1083:
# the quick look opened every project's record and every running turn's trace on the network disk each second, 3.5-4.8 s a look and
# 235-373 stuck reads a day): the projects' folder is listed again when its stamp moves and at least every PROJECTS_SECONDS, and every
# record is read again then whatever its stamp says; a trace (append-only) is read again when its stamp moves. TRACES_KEPT at most.
PROJECTS_SECONDS = 60.0
TRACES_KEPT = 64
# A touch (Collector.collect_touched) takes the projects and the collaborations as the last quick look read them when that is at most
# this old and nothing marked them changed since (Shared.stale_projects): it reads only the topics the page acted on.
TOUCH_REUSE_SECONDS = 15.0
# What every quick look read again each second though nothing had changed (2026-12-01 T1083, second round: the quick look's step at
# 1.1-2.3 s and stuck 15 s on the network disk): the collaborations' folder is listed again only when its stamp moved or
# COLLAB_SECONDS after the last listing (every writer renames a whole new file in, so the folder's stamp moves with each write);
# topic.json and gist.json are read again only when their stamp moved (META_KEPT kept); a topic's 定时回看 and 代发 drafts are made
# again when their folders' stamps say so (Collector.folder) or LATER_SECONDS after; and a hot topic that only waits (a question
# open, nothing queued or running, not acted on) is built again only when what it is built from changed (``hot_inputs``) or
# HOT_REBUILD_SECONDS after its last build.
COLLAB_SECONDS = 30.0
# A folder whose stamp was this young when it was listed may still change within the same tick of the disk's clock (two renames in
# one tick leave its mtime as it was): such a listing is not trusted for the next look (``settled``), which lists it again.
SETTLE_SECONDS = 2.0
META_KEPT = 4096
LATER_SECONDS = 60.0
HOT_REBUILD_SECONDS = 60.0
# A running lead and the butler are built every look, and their turns name other topics: a lead's members (which of its turns started
# each, web_pairing.lead_starts) and what the butler's turns handed on to (web_room.Room.handed). Each look read every member's job
# records, topic.json and label again, and a project's record from the network disk for each butler turn (2026-12-01 T1083, third
# round: a look of the live chat at load ~330 spent 62% of its time there, 0.65 s a lead). Now a member's first run (it never changes
# once there is one) is kept, FIRST_SECONDS at most, and a topic's label as long as its topic.json's stamp; a project's name is the
# one this look read (Shared.project_records).
FIRST_SECONDS = 600.0
# Every project built again after a pass started (``projects_due``) took one quick look 5.8 s for the live 17 projects (T1083: their
# 1,172 receipts and members' records read again): at most PROJECTS_FORCED of them a look now, the rest in the next ones (one that
# changed is built at once all the same), and a receipt is read again only when its inode in the inbox's listing moved
# (RECEIPT_FILES_KEPT kept: enough for several projects of a thousand receipts each).
PROJECTS_FORCED = 2
RECEIPT_FILES_KEPT = 8192
TURNS_KEPT = 100  # The newest turns of a topic that are pushed.
KNOWN_RECORD_STATUSES = frozenset({"done", "waiting_user", "cancelled", "failed", "interrupted"})
# Legacy topic ``state`` text is looked up strictly from the canonical ``tone`` table (core/look.py STATES).
# ``stuck``/``queued`` map to ``在做`` and ``result`` maps to ``做完`` to stay compatible with older pages and DB queries.
STATE_BY_TONE = {
    "waiting": look.word("waiting"),
    "stopped": look.word("stopped"),
    "stuck": look.word("running"),
    "result": look.word("done"),
    "running": look.word("running"),
    "queued": look.word("running"),
    "done": look.word("done"),
    "cancelled": look.word("cancelled"),
    "idle": look.word("idle"),
}
VIEW_SORT_KEYS = {
    "waiting": 0,
    "stopped": 1,
    "stuck": 2,
    "running": 3,
    "queued": 4,
    "result": 5,
    "done": 6,
    "cancelled": 7,
    "idle": 8,
}
BUTLER_TITLE = "管家"
LEAD_TITLE = "负责人"
EXTRA_TURNS = 20  # The newest turns of a topic that get their process and plan; every kept turn gets its figures (each read from its trace file once).
# A turn that ended more than this long ago goes without its process (``steps``): most of the page's database was the process of
# old turns (37.6 of 61 MB of its turns, 2026-11-27), and the page is opened for what is going on now. Its plan, figures and words stay.
STEPS_SECONDS = 7 * 86400
FIGURES_KEPT = 8192  # Ended turns whose figures are remembered (a few numbers each): all kept turns of all topics a full look builds.
# The caches go oldest first, a quarter at a time, never all at once (``Shared.keep``): a cleared cache read every topic's
# history and trace files again in the next steps (2026-11-23 T673: 512 ended turns' extras were cleared every 26 topics).
HISTORY_KEPT = 512  # Topics whose history lines are kept (Collector.rows).
EXTRA_KEPT = 4096  # Ended turns whose process and plan are kept (Collector.ended_extras): single-item LRU avoids quarter-evict thrash.
LEAD_PREFIX_KEPT = 64  # Lead topics whose settled history prefix is kept for incremental pairing (Shared.lead_prefix).
SETTLED_TURNS_KEPT = 128  # Hot/running topics whose dressed settled turn items are kept (Shared.settled_turns).
LEAD_STARTS_KEPT = 64  # Lead projects whose member-to-turn mapping is kept (Shared.lead_starts_cache).
RECORD_REVS_KEPT = 16384  # Store-cached job/question/collab records whose web_sync.rev is kept by object identity.
RECORD_STATS_KEPT = 256  # Topics whose settled-prefix record aggregates (turn_seconds, updated, round) are kept.
FILES_GOING, FILES_SETTLED = 15.0, 300.0  # Seconds a turn's 产物 are kept before they are read again: while one goes up, and after.
RECEIPTS_KEPT = 200  # The newest receipts of a project's inbox that are looked at.
# A lead's wake-up turn that told the owner nothing (data contract v68): one folded event line on the page, never left out. The line
# says the first words of its 调度记录 (WAKE_LINE_CHARS at most); opened, why it woke and the record (WAKE_TEXT_CHARS at most).
WAKE_HEAD = "[Bridge 唤醒]"
WAKE_LINE_CHARS = 60
WAKE_TEXT_CHARS = 1200
WAKE_RECORD_HEAD = re.compile(r"^\s*(调度记录|调度|记录)\s*[:：]\s*")
EDIT_PREFIX = "edit-"  # The message id of the owner's edit sent into a running task (app/steer/source_watch.py): edit-<message id>-<stamp>.
UNSTARTED_WORDS = "没开工，已取消"  # The line under the owner's words whose task was cancelled before it started (its record's reason after it).
# The line under the owner's words whose task waits for 开始 on its launch card (``start_turn``); the page puts 等你： before it.
START_WORDS = "在启动卡上点开始，这一轮才会开工"
LIVE = ("running", "cancel_requested")  # The statuses whose turn has a topic.data progress.
QUEUED_TEXT_CHARS = 4000  # Max characters kept per queued follow-up in topic.queued_jobs (data contract v75).
QUEUED_JOBS_MAX = 20  # Max queued follow-ups carried in a topic snapshot.
QUEUED_ATTACHMENTS_MAX = 6  # Max attachment summary lines kept per queued follow-up.
REPLY_MESSAGE = re.compile(r"collab-([0-9a-f]{24})-reply-\d+(?:-r\d+)?")  # core/collab.py reply_message: the integrator's continuation turn.
CONTINUED_WORDS = "（协作的答复到齐，接着汇总）"  # What the page shows of the long prompt the Bridge wrote for that turn.
NOTES_SHOWN = 10  # The newest milestones and decisions a project item carries (its 进度 tab on the page, docs/web.md 专项条目).
CHECKLIST_SHOWN = ("id", "criterion", "topic", "needs", "evidence", "gap", "state", "at")  # What an item of the 目标检查表 carries.
ACTION_SHOWN = ("id", "title", "note", "items", "topics", "state", "at")  # What an action of the 简报 carries.
GAP_TEXT = 200  # Characters of a 协作 gap a project item carries.
NEXT_STEP, WAITING_TEXT = 120, 160  # Characters of a running topic's next step and of what it waits for the owner to answer.


def board_marks(running, asking, starting=None) -> frozenset:
    """What the board's 要你处理 turns on, as the quick look's indexes read it: each task running (its topic, number and status), each
    question pending (its token, and whether it ``asks``: shown, its card sent) and each task waiting for 开始 (its topic, key and
    card). The quick look reads the board again when these change, not only when the topics among them do: a topic whose task runs,
    asks the owner and runs on once the owner answered on its card is among them all along. 2026-11-29 T978: the last two questions
    answered on their cards by 01:02:31 and none pending, the page said 1 件事要你处理 at 01:04 and drew no topic under 等你."""
    return frozenset([
        *(("job", str(record.get("topic_id") or ""), str(record.get("job_id") or ""), str(record.get("status") or ""))
          for record in running),
        *(("question", str(row.get("topic_id") or ""), str(row.get("token") or ""), board_read.asks(row)) for row in asking),
        *(("start", str(topic), str(wait.record.get("key") or ""), wait.card) for topic, wait in (starting or {}).items())])


def unasked(latest, questions) -> bool:
    """Whether ``latest`` waits for an answer (waiting_user) while ``waiting_on`` says the owner is not the party waiting
    (its card is on its way, held by a project's lead, submitting/uncertain, or already answered): reads as 在做 on the
    page, while a plain ``waiting_user`` turn with no question record (``KIND_PLAIN_WAIT``) stays 等你."""
    if latest is None or latest.get("status") != "waiting_user":
        return False
    wait = waiting.waiting_on((latest,), questions)
    return not wait.waiting_owner and not wait.only_set_aside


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
FIGURE_ON_FEISHU = "（这里有一张图解，在飞书里看）"  # A figure on a page older than FIGURES_FROM: its caption and this.
UI_ON_FEISHU = "（这里是一个交互界面，在飞书里能调）"  # A ui block on a page older than UI_FROM: its words and this.


def _resolve_figures(shared, images, now, text, topic, at) -> tuple[str, list[dict]]:
    """Rewrite ``figure`` blocks for web sync and collect verified sandbox (v89) and native (v90) canvases."""
    text = str(text or "")
    page_figures = bool(shared.page_figures)
    page_canvas = bool(shared.page_canvas)
    page_canvas_native = bool(shared.page_canvas_native)
    canvases: list[dict] = []
    canvas_bytes = 0
    for block in rich_md.figures(text):
        kept = []
        for n, (label, picture) in enumerate(block.states if page_figures and images is not None else ()):
            path = Path(picture)
            ident = images.known(path) if figure_made(path) else None  # Only what ``covey figure`` drew.
            if ident is None or ident in images.bad:
                continue
            sent = images.refs([(path, label)], "figure", topic, at, now)  # Sent with the turns' images.
            if sent and sent[0].get("gone"):
                continue  # Older than the page keeps an image (web_images.KEEP_DAYS): never fetched again.
            kept.append((label, f"img:{ident}", n == block.pick, path, ident))
        if kept and not any(first for _, _, first, _, _ in kept):
            label0, ref0, _, path0, ident0 = kept[0]
            kept[0] = (label0, ref0, True, path0, ident0)
        lines = [ref if not label else f"{label} | {ref}" + (" | 默认" if first and len(kept) > 1 else "")
                 for label, ref, first, _, _ in kept]
        shown = "\n".join(["```figure", block.caption, *lines, "```"]) if kept else f"{block.caption}\n\n{FIGURE_ON_FEISHU}"
        text = text.replace(block.source, shown, 1)
        if (page_canvas or page_canvas_native) and kept and len(canvases) < web_sync.CANVAS_MAX_PER_TURN:
            picked = next((item for item in kept if item[2]), kept[0])
            ordered_paths = [picked[3], *(item[3] for item in kept if item[3] != picked[3])]
            canvas = None
            for candidate in ordered_paths:
                canvas = figure_read_canvas(candidate)
                if canvas is not None:
                    break
            if canvas is not None:
                kind = canvas.get("kind") or "sandbox"
                if kind == "native":
                    if not page_canvas_native:
                        continue
                    spec = canvas["spec"]
                    payload_bytes = len(json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
                else:
                    if not page_canvas:
                        continue
                    html_text = canvas["html"]
                    payload_bytes = len(html_text.encode("utf-8"))
                if payload_bytes <= web_sync.CANVAS_HTML_MAX_BYTES and canvas_bytes + payload_bytes <= web_sync.CANVAS_TURN_TOTAL_MAX_BYTES:
                    raw_cap = canvas.get("caption") or block.caption
                    cap = raw_cap if len(raw_cap) <= 200 else raw_cap[:199] + "…"
                    item: dict = {
                        "id": f"c{len(canvases)}",
                        "kind": kind,
                        "image_id": str(picked[4]).lower(),
                        "caption": cap,
                    }
                    if kind == "native":
                        item["spec"] = canvas["spec"]
                    else:
                        item["html"] = canvas["html"]
                        if canvas.get("vary_name"):
                            item["vary_name"] = canvas["vary_name"]
                    if canvas.get("states"):
                        item["states"] = canvas["states"]
                        item["pick"] = canvas.get("pick", 0)
                    if canvas.get("theme") in ("light", "dark"):
                        item["theme"] = canvas["theme"]
                    canvases.append(item)
                    canvas_bytes += payload_bytes
    return text, canvases


def live_notes_body(notes, limit=web_sync.BODY_BYTES) -> str:
    """Committed progress notes of a running turn joined for ``turn.body``.

    When a long run exceeds ``limit`` bytes, keep the newest notes from the tail instead of clipping the end off,
    so the page always shows what the model just wrote."""
    cleaned = [text for text in (html.unescape(str(item)).strip() for item in (notes or ())) if text]
    if not cleaned:
        return ""
    joined = "\n\n".join(cleaned)
    if len(joined.encode("utf-8")) <= limit:
        return joined
    kept = []
    used = 0
    for idx in range(len(cleaned) - 1, -1, -1):
        piece = cleaned[idx]
        omitted = idx
        prefix = f"（已省略较早 {omitted} 条进展说明）\n\n" if omitted > 0 else ""
        added = len(piece.encode("utf-8")) + (2 if kept else 0)
        if kept and used + added + len(prefix.encode("utf-8")) > limit:
            break
        if not kept and len(piece.encode("utf-8")) + len(prefix.encode("utf-8")) > limit:
            head = prefix.encode("utf-8")
            budget = max(0, limit - len(head))
            if budget <= len(web_sync.CUT_NOTE.encode("utf-8")):
                return web_sync.clip(piece)
            return prefix + piece.encode("utf-8")[:budget - len(web_sync.CUT_NOTE.encode("utf-8"))].decode(errors="ignore") + web_sync.CUT_NOTE
        kept.append(piece)
        used += added
    kept.reverse()
    omitted = len(cleaned) - len(kept)
    prefix = f"（已省略较早 {omitted} 条进展说明）\n\n" if omitted > 0 else ""
    return prefix + "\n\n".join(kept)


def _question_blocks_queue(records, questions) -> bool:
    """Whether an ordinary topic's queued follow-ups are paused waiting on an open blocking question."""
    by_key = {r.get("key"): r for r in records if r.get("key")}
    return question_blocks_queue(questions, waiting_jobs=records, jobs_by_key=by_key)


def active_live_job(records, questions, top_level=False):
    """The one active turn shown in ``turns``: running first, then an answer continuation waiting to start, then a
    waiting_user turn holding back queued follow-ups on an ordinary topic, else the oldest queued task or waiting turn."""
    job = next((record for record in reversed(records) if record.get("status") in LIVE), None)
    if job is not None:
        return job
    job = next((record for record in records
                if record.get("status") == "queued" and is_answer_continuation(record)), None)
    if job is not None:
        return job
    waiting = next((record for record in reversed(records)
                    if record.get("status") == "waiting_user" and not board_read.set_aside(record, questions)), None)
    if not top_level and _question_blocks_queue(records, questions):
        return waiting
    job = next((record for record in records if record.get("status") == "queued"), None)
    return job if job is not None else waiting


def queued_jobs_of(records, active, butler=False, *, paused=False) -> tuple:
    """(oldest QUEUED_JOBS_MAX queued user jobs behind ``active``, total count) for ``topic.queued_jobs`` (data contract v75)."""
    if butler or (active is None and not paused):
        return [], 0
    out = []
    for record in records:
        if record is active or record.get("status") != "queued":
            continue
        mid = str(record.get("message_id") or "")
        if projects.is_wake(mid) or is_answer_continuation(record):
            continue
        jid = str(record.get("job_id") or "")
        if not jid:
            continue
        words_raw, extra_raw = split_message_words(str(record.get("user_text") or ""))
        words = web_images.clean_card_fallback(web_images.scrub(words_raw)).strip()
        att_lines = [line.strip() for line in web_images.clean_card_fallback(web_images.scrub(extra_raw)).splitlines()
                     if line.strip()][:QUEUED_ATTACHMENTS_MAX] if extra_raw else []
        if not words and not att_lines:
            continue
        body_empty = not words and bool(att_lines)
        shown = "；".join(att_lines) if body_empty else words
        truncated = not body_empty and len(shown) > QUEUED_TEXT_CHARS
        clipped = shown[:QUEUED_TEXT_CHARS - 1].rstrip() + "…" if truncated else shown
        item = {
            "job_id": jid,
            "message_id": mid,
            "text": clipped,
            "created_at": epoch_seconds(record.get("created_at")) or epoch_seconds(record.get("updated_at")) or 0,
        }
        if truncated:
            item["truncated"] = True
        if att_lines:
            item["attachments"] = att_lines
        if body_empty:
            item["body_empty"] = True
        out.append(item)
    return out[:QUEUED_JOBS_MAX], len(out)


def hidden_queued_mids(records, active, butler=False, *, paused=False) -> set:
    """Message ids of user rows held out of ``turns``: all jobs queued behind ``active`` and withdrawn queued jobs."""
    hidden = set()
    for record in records:
        mid = str(record.get("message_id") or "")
        if not mid:
            continue
        if (not butler and (active is not None or paused) and record is not active
                and record.get("status") == "queued" and not projects.is_wake(mid)
                and not is_answer_continuation(record)):
            hidden.add(mid)
        elif (record.get("status") == "cancelled" and record.get("never_started")
              and not record.get("merged_into_job_id") and record.get("steer_target_job_id")):
            hidden.add(mid)
    return hidden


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
        self.extra = collections.OrderedDict()  # (job key, updated_at) -> optional fields of an ended turn (single-item LRU).
        self.figures = {}  # (job key, updated_at) -> the figures of an ended turn (web_turns.ended_figures).
        self.files = {}  # (job key, updated_at) -> (when read, the turn's 产物) (``artifacts``, data contract v32).
        self.receipts = {}  # project id -> {receipt file name: its row} (thread_end only).
        self.numbers = {}  # topic id -> its T number once it has one (a number is never changed): a project's rows name it.
        self.project_rows = {}  # project id -> (what it was built from, its item) (Collector.project_items).
        # project id -> (its record as project_records keeps it, that record's web_sync.rev): a record is read again only when its file
        # changed, so the same object has the same hash; each quick look hashed every project's whole record (12-09: 2 % of the CPU).
        self.project_revs = {}
        self.record_revs = {}  # (kind, id) -> (readonly record object, web_sync.rev): skips re-hashing unchanged records in inputs().
        self.record_stats_cache = {}  # topic id -> settled-prefix record aggregates (turn_seconds, max_updated, ran_count, first_started).
        self.project_stamps_at = {}  # project id -> monotonic clock when project_stamp() was last stat'ed for a closed project.
        self.lead_starts_cache = {}  # project id -> (basis, wakes dict) (Collector._lead_starts).
        self.member_ends_cache = {}  # project id -> (inbox folder stamp, entries tuple, settled) (Collector.member_ends).
        self.lead_prefix = {}  # lead topic id -> _LeadPrefix settled history prefix for incremental pairing.
        self.settled_turns = {}  # topic id -> _SettledTurns assembled settled turn items for running topics.
        self.images_gen = 0  # Monotonic counter bumped whenever WebSync.push_images uploads new turn images.
        self.job_seqs = {}  # topic id -> {job id: seq of its answer turn}, of a topic in a collaboration (the evidence's seq).
        self.states = {}  # topic id -> its state word, from its last build (a project's 等你 reads it).
        self.unpaired = {}  # topic id -> its answer turns with no task record, as last logged (count_unpaired).
        self.unseen = set()
        self.board = None  # topic id -> its group on the board (``board_groups``), with the board off too (its rules' defaults).
        self.recent_seen = {}  # topic id -> monotonic time marked seen via web op, guarding in-flight board reads.
        self.recent_dismissed = {}  # topic id -> monotonic time dismissed via web op, guarding in-flight board reads.
        self.asks = None  # 要你处理 as every card counts it ({waiting, stopped, stuck}, core/board_read.py Asks.counts), data contract v34.
        # 群里的话题 (data contract v61): topic id -> the group it is in, as the looks found it (Collector.chat_for); 要你处理 of the
        # groups' topics the owner started ({waiting, stopped, stuck}, ``read_group_boards``), None while no group is shown; and
        # topic id -> the open_id that started it ('' when its first task kept none), read once (a first task never changes).
        self.chat_of, self.group_asks, self.starters = {}, None, {}
        # The groups whose topics go to the page beside the chat's (WebSync.group_scope, set before each look): chat_id -> its view,
        # {key, space, name, open_url, names, left}; {} (no group) for a page older than GROUPS_FROM or a config that says no.
        self.scope = {}
        # Whether ``scope`` is the page's: not before the page's first answer of the process (WebSync.heard_answer), when it is {}.
        self.scope_known = False
        self.page_figures = False  # Whether the page draws 图解 (data contract FIGURES_FROM), set with ``scope`` before each look.
        self.page_ui = False  # Whether the page draws ui blocks (data contract UI_FROM), set with ``page_figures``.
        self.page_canvas = False  # Whether the page renders verified sandbox figure canvases (data contract CANVAS_FROM).
        self.page_canvas_native = False  # Whether the page renders structured native figure canvases (CANVAS_NATIVE_FROM).
        self.board_at = -math.inf  # ``now`` of the last look that read the board (Collector.read_board), the quick look's or the pass's.
        self.pushed_topics, self.pass_seen, self.pushed_collabs = set(), set(), set()
        # topic id -> the left-behind thread stuck reading it, or a tuple of them (a quick look's, then a touch's or a reread's, app/web/web_sync.py):
        # looks leave the topic out while one of them lives (``hold``, ``alive_stuck``).
        self.stuck = {}
        self.dirty = set()  # The topics the next quick look builds whatever the indexes say (Collector.touch).
        self.unbuilt = {}  # topic id -> the error its build raised, as last logged (Collector.build_each).
        # topic id -> (its inputs as the pass's last build of it read them, ((type, key), rev) of each item that build made, when it
        # is built again whatever its inputs say): Collector.unchanged. Only the pass's thread writes it.
        self.prints = {}
        # The room's record files as last read (app/web/web_room.py Files): a collector made again, or the touch's, reads only what changed.
        self.room_files = web_room.Files()
        # The projects' records as last read (``project_records``): (the folder's stamp, when it was listed, its files), file name ->
        # (its stamp, its record), file name -> (chat_id, lead_topic_id) kept across transient read failures, and when every record was
        # last read whatever its stamp (PROJECTS_SECONDS).
        self.project_listing, self.project_files, self.project_leads, self.projects_full = None, {}, {}, -math.inf
        self.traces = {}  # trace path -> (its stamp, the snapshot load_trace made of it): a live turn's (``Collector.trace_of``).
        self.meta = {}  # path of a topic.json or gist.json -> (its stamp, what read_object made of it) (``Collector.kept_json``).
        self.later = {}  # topic id -> (what its 定时回看 and drafts are made from, monotonic time, later_and_drafts) (``Collector.later_of``).
        # topic id -> (its ``hot_inputs``, the seq of the build, its items, when it is built again whatever they say): a hot topic that
        # only waits (``Collector.build`` ``hot``). Written by the quick look's thread.
        self.hot_prints = {}
        self.firsts = {}  # member topic id -> (web_pairing.first_came, monotonic time) once it has run (``Collector.first_came``).
        self.labels = {}  # topic id -> (its topic.json's stamp, board_read.topic_label) (``Collector.label_of``).
        self.receipt_files = {}  # path of a project's receipt -> (its stamp, its record) (``Collector.inbox_of``).
        # What the last look read of the projects and the collaborations, for a touch (``Collector.collect_touched``): (monotonic
        # time its read began, chat, generation, records, leads, projects) and (monotonic time, chat, generation, collab_now,
        # collab_helpers, collab_topics); a later read begun before replaces none of them.
        self.looked_projects, self.looked_collabs = None, None
        # Moved on by an operation that may have changed a project or a collaboration (WebSync.do_op): a reading of an older
        # generation is not reused, the next touch reads them again.
        self.generation = 0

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

    def recall_lru(self, cache, key):
        """Return ``cache[key]`` and mark it most recently used, or None."""
        with self.lock:
            value = cache.get(key)
            if value is not None:
                cache.move_to_end(key)
            return value

    def keep_lru(self, cache, key, value, limit) -> None:
        """Store ``cache[key] = value`` as most recently used, evicting single oldest entries past ``limit``."""
        with self.lock:
            cache[key] = value
            cache.move_to_end(key)
            while len(cache) > limit:
                cache.popitem(last=False)

    def project_records(self, state, chat=None) -> list:
        """projects.records(state, chat) as last read when nothing changed: the folder listed again when its stamp moved or
        PROJECTS_SECONDS after the last listing, a record read again when its stamp moved, and every record read again
        PROJECTS_SECONDS after the last time that happened. The oldest first; one that cannot be read is left out."""
        folder = projects.folder(state)
        clock = time.monotonic()
        stamp = file_stamp(folder)
        with self.lock:
            listing, full = self.project_listing, clock - self.projects_full >= PROJECTS_SECONDS
        if full or listing is None or listing[0] != stamp:
            if stamp is not None:
                try:
                    paths = file_cache.paths(folder)
                    listing = (stamp, clock, paths)
                except OSError:
                    listing = (None, clock, listing[2] if listing is not None else [])
            elif listing is not None and listing[2]:
                try:
                    paths = file_cache.paths(folder)
                    listing = (file_stamp(folder), clock, paths)
                except FileNotFoundError:
                    listing = (None, clock, [])
                except OSError:
                    listing = (None, clock, listing[2])
            else:
                listing = (None, clock, [])
        kept, kept_leads, found = {}, {}, []
        for path in listing[2]:
            try:
                if file_cache.is_symlink(path) or not projects.valid_id(path.stem):
                    continue
            except OSError:
                continue
            mark = file_stamp(path)
            with self.lock:
                old = self.project_files.get(path.name)
                prev_lead = self.project_leads.get(path.name)
            closed_cached = (old is not None and old[0] == mark and mark is not None
                             and old[1].get("state") in CLOSED_PROJECT_STATES)
            record = old[1] if (old is not None and old[0] == mark and mark is not None and (not full or closed_cached)) else read_object(path)
            # One that did not read as its record (a passing error of the network disk, a file half written) is read again next time.
            valid = record.get("id") == path.stem
            kept[path.name] = (mark if valid else None, record)
            if valid:
                lead_id = str(record.get("lead_topic_id") or "")
                if lead_id:
                    kept_leads[path.name] = (str(record.get("chat_id") or ""), lead_id)
                if chat is None or record.get("chat_id") == chat:
                    found.append(record)
            elif mark is not None and prev_lead is not None:
                kept_leads[path.name] = prev_lead
        with self.lock:
            self.project_listing, self.project_files, self.project_leads = listing, kept, kept_leads
            if full:
                self.projects_full = clock
        return sorted(found, key=lambda record: (record.get("created_at") or 0, record["id"]))

    def mark_seen(self, topic, now=None) -> None:
        """Immediately reflect a web ``seen`` op in shared board state so follow-up touch builds do not revert it."""
        key = str(topic)
        if not key:
            return
        at = time.monotonic() if now is None else now
        with self.lock:
            self.recent_seen[key] = at
            if key in self.unseen:
                self.unseen = self.unseen - {key}
            if self.board is not None and self.board.get(key) == "result":
                self.board = {**self.board, key: "done"}

    def mark_dismissed(self, topic, now=None) -> None:
        """Immediately reflect a web ``dismiss`` op in shared board state so follow-up touch builds do not revert it."""
        key = str(topic)
        if not key:
            return
        at = time.monotonic() if now is None else now
        with self.lock:
            self.recent_dismissed[key] = at
            if self.board is not None and self.board.get(key):
                self.board = {**self.board, key: ""}

    def built(self, topics) -> None:
        """``topics`` were built and their items handed to the push: the page has them, and the pass under way has seen them."""
        names = {("topic", topic) for topic in topics}
        with self.lock:
            self.pushed_topics |= names
            self.pass_seen |= names

    def alive_stuck(self) -> set:
        """The topics whose read is stuck in a thread still alive."""
        with self.lock:
            for topic in list(self.stuck):
                self.keep_alive(topic)
            return set(self.stuck)

    def hold(self, topic, thread) -> None:
        """``thread`` is stuck reading ``topic``: the topic is left out while it lives, or one stuck on it before (not replaced)."""
        with self.lock:
            threads = self.keep_alive(topic)
            if thread not in threads:
                threads += (thread,)
            self.stuck[topic] = threads if len(threads) > 1 else threads[0]

    def keep_alive(self, topic) -> tuple:
        """Under ``lock``: the threads still stuck on ``topic``, the dead ones dropped (the topic too when none lives)."""
        held = self.stuck.get(topic)
        threads = () if held is None else held if isinstance(held, tuple) else (held,)
        alive = tuple(thread for thread in threads if thread.is_alive())
        if not alive:
            self.stuck.pop(topic, None)
        elif len(alive) != len(threads):
            self.stuck[topic] = alive if len(alive) > 1 else alive[0]
        return alive



@dataclasses.dataclass(slots=True)
class _TurnCtx:
    """Bundled per-topic inputs shared across settled-turn caching and tail-turn building."""
    state: Path
    chat: str
    topic: str
    records: list
    latest: dict | None
    project: dict | None
    now: float
    questions: list
    form: dict
    butler: bool
    topic_data: dict
    topic_stamp: object
    is_group: bool
    is_answer_only: bool
    active: dict | None
    hidden: frozenset
    tracks: tuple
    live_record: dict | None = None
    live_checkpoint: dict | None = None


@dataclasses.dataclass(frozen=True)
class _LeadPrefix:
    """Settled prefix of a lead topic's history lines and paired entries for incremental reuse."""
    project_id: str
    project_style: object
    page_figures: bool
    page_ui: bool
    page_canvas: bool
    page_canvas_native: bool
    rows_prefix: tuple
    records_prefix: tuple
    questions_prefix: tuple
    entries: tuple
    floor: float
    shown: frozenset
    by_message_keys: frozenset
    prefix_user_mids: frozenset
    prefix_asst_jids: frozenset
    prefix_record_mids: frozenset
    prefix_record_jids: frozenset
    prefix_job_ids: frozenset
    prefix_job_keys: tuple
    prefix_asst_keys: frozenset
    prefix_wake_keys: tuple
    prefix_wake_values: tuple
    prefix_answered_sig: tuple
    prefix_report_notes: tuple
    prefix_retold_keys: tuple
    prefix_retold_reported: tuple
    inbox_stamp: object
    prefix_collab_mids: tuple
    prefix_collab_values: tuple
    has_unpaired_asst: bool
    max_unpaired_asst_at: float
    max_unused_prefix_updated: float
    has_untaken_prefix_questions: bool
    max_prefix_user_key: tuple | None
    has_media_or_figures: bool
    images_sig: tuple
    images_expire_at: float
    has_handed: bool
    origins_sig: tuple


@dataclasses.dataclass(frozen=True)
class _SettledTurns:
    """Dressed, room-stamped and rev-hashed turn items for a topic's settled history entries."""
    basis: tuple
    settled_records: tuple
    tail_records_sig: tuple
    tail_records_exact: tuple | None
    questions: tuple
    wakes: dict | None
    menu_ref: object
    turn_items: tuple
    total: int
    last_seq: int
    context: dict | None
    job_seqs: tuple
    entry_job_ids: frozenset
    asst_row_jids: frozenset
    last_row_role_jid: tuple
    tail_check_rows: tuple
    entries_anchors: tuple
    artifact_cache_keys: tuple
    files_due: float
    due_at: float
    built_at: float


def _memory_words_sig(state) -> tuple:
    """Cheap invalidation token for ``memory_words.for_chat`` across a single sync look."""
    return (
        core_memory.enabled(),
        memory_words.owner_chat(state),
        memory_words.memory_url(),
        file_stamp(memstore.rev_path(state)),
        file_stamp(memstore.codes_path(state)),
    )


def _seq_matches(prefix: tuple, seq) -> bool:
    """Whether ``seq`` starts with ``prefix`` (fast identity check for cached readonly dicts)."""
    if len(seq) < len(prefix):
        return False
    for old, cur in zip(prefix, seq):
        if old is not cur and old != cur:
            return False
    return True


def _running_entry_sig(record) -> tuple:
    """Fields of a non-ended job record that can affect history pairing, owner rows, or synthetic owner rows."""
    timings = timings_of(record)
    return (
        record.get("key"),
        record.get("job_id"),
        record.get("message_id"),
        record.get("status") in RUNNING,
        record.get("status") == "queued",
        record.get("never_started"),
        record.get("retry_of"),
        record.get("sender_id"),
        record.get("source_op"),
        record.get("turn_project_key"),
        record.get("prompt_text"),
        record.get("user_text"),
        record.get("turn_source"),
        record.get("handoff_ref"),
        record.get("handoff"),
        record.get("handed_refs"),
        timings.get("dispatched"),
        timings.get("backend_requested"),
        timings.get("backend_started"),
    )


def _lead_report_notes_sig(project, job_keys=None) -> tuple:
    """Normalized signature of ``report=True`` notes on ``project`` (optionally filtered to ``job_keys``)."""
    out = []
    for row in project.get("notes") or ():
        if not isinstance(row, dict) or row.get("report") is not True:
            continue
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        job = row.get("job")
        if job_keys is not None and job not in job_keys:
            continue
        out.append((job, row.get("kind"), text, row.get("feishu_deduped")))
    return tuple(out)


def _row_has_media_or_figure(row, job) -> bool:
    """Whether a history row can read turn images or figure pictures (so image uploads/expiry affect it)."""
    content = str(row.get("content") or "")
    if row.get("role") == "user":
        if "/" + web_images.MEDIA + "/" in content or "附件：" in content:
            return True
        if job is not None and row.get("message_id") and str(job.get("message_id") or "") == str(row.get("message_id")):
            prompt = str(job.get("prompt_text") or "")
            if "图片: /" in prompt:
                return True
        return False
    return "```figure" in content


def _find_lead_prefix_cut(rows, paired, ordered, records, questions) -> tuple[int, int, int]:
    """Largest safe settled boundary ``(row_cut, record_cut, question_cut)`` where ``rows[:row_cut]`` pairs only to
    ended ``records[:record_cut]``, does not reorder across the cut, and is not edited by any row in ``rows[row_cut:]``."""
    rec_cut = 0
    for rec in records:
        if rec.get("status") not in ENDED:
            break
        rec_cut += 1
    q_cut = 0
    for q in questions:
        if q.get("status", "pending") in OPEN_QUESTIONS:
            break
        q_cut += 1
    if rec_cut == 0 or len(rows) < 2:
        return 0, 0, 0
    prefix_rec_ids = {id(rec) for rec in records[:rec_cut]}
    tail_rec_ids = {id(rec) for rec in records[rec_cut:]}
    n = len(rows)
    # Track cumulative row ids on both paired and ordered: ordered[:p] is a permutation of paired[:p] iff XOR/count matches.
    in_paired: set[int] = set()
    in_ordered: set[int] = set()
    diff_count = 0
    perm_ok = [False] * (n + 1)
    prefix_jobs_ok = [True] * (n + 1)
    user_started_ok = [True] * (n + 1)
    for idx in range(n):
        rp_id = id(paired[idx][0])
        ro_id = id(ordered[idx][0])
        if rp_id in in_ordered:
            in_ordered.remove(rp_id)
            diff_count -= 1
        else:
            in_paired.add(rp_id)
            diff_count += 1
        if ro_id in in_paired:
            in_paired.remove(ro_id)
            diff_count -= 1
        else:
            in_ordered.add(ro_id)
            diff_count += 1
        perm_ok[idx + 1] = (diff_count == 0)
        row_p, job_p, _ = paired[idx]
        job_ok = job_p is None or id(job_p) in prefix_rec_ids
        prefix_jobs_ok[idx + 1] = prefix_jobs_ok[idx] and job_ok
        u_ok = True
        if row_p.get("role") == "user" and web_pairing._job_id_of(job_p) > 0:
            u_ok = web_pairing._exec_start(job_p) is not None
        user_started_ok[idx + 1] = user_started_ok[idx] and u_ok
    # Suffix check: no row in paired[p:] may reference a record in records[:rec_cut].
    tail_jobs_ok = [True] * (n + 1)
    for idx in range(n - 1, -1, -1):
        job_p = paired[idx][1]
        ok = job_p is None or id(job_p) in tail_rec_ids
        tail_jobs_ok[idx] = tail_jobs_ok[idx + 1] and ok
    # Collect edit targets from the right so no tail edit mutates a cached prefix entry.
    # Conservative: stop before any row whose message_id is targeted by a later edit row.
    edit_targets_after: list[set[str]] = [set() for _ in range(n + 1)]
    seen_targets: set[str] = set()
    for idx in range(n - 1, -1, -1):
        edit_targets_after[idx] = set(seen_targets)
        row = rows[idx]
        if row.get("role") == "user":
            mid = str(row.get("message_id") or "")
            if mid.startswith(EDIT_PREFIX):
                seen_targets.add(mid[len(EDIT_PREFIX):].rsplit("-", 1)[0])
    # Prefix registered mids for quick edit-crossing check.
    for split_at in range(n, 1, -1):
        if rows[split_at - 1].get("role") == "user":
            continue
        if not (perm_ok[split_at] and prefix_jobs_ok[split_at] and user_started_ok[split_at] and tail_jobs_ok[split_at]):
            continue
        targets = edit_targets_after[split_at - 1]
        if targets:
            crossed = False
            for idx in range(split_at):
                row = rows[idx]
                if row.get("role") != "user":
                    continue
                mid = str(row.get("message_id") or "")
                omid = str(row.get("origin_message_id") or "")
                if (mid and mid in targets) or (omid and omid in targets):
                    crossed = True
                    break
            if crossed:
                continue
        return split_at, rec_cut, q_cut
    return 0, 0, 0


def _dedup_running_turns(turns: list) -> list:
    """Keep at most one non-event ``status == 'running'`` turn per track, preferring the highest ``(seq, index)``."""
    best_running: dict[int, int] = {}
    for idx, turn in enumerate(turns):
        if turn.get("role") != "event" and turn.get("status") == "running":
            track = int(turn.get("track") or 0)
            prev = best_running.get(track)
            if prev is None or (int(turn.get("seq") or 0), idx) >= (int(turns[prev].get("seq") or 0), prev):
                best_running[track] = idx
    if not best_running:
        return turns
    keep = set(best_running.values())
    return [turn for idx, turn in enumerate(turns)
            if turn.get("role") == "event" or turn.get("status") != "running" or idx in keep]


_HANDOFF_REF_KINDS = frozenset({"dispatch", "project_send", "ask_butler", "ask_lead"})
_NOISE_EVENTS = frozenset({"collab_helper", "member_end", "dispatch"})


def clean_handoff_ref(raw) -> dict | None:
    """Validate and copy a persistent ``handoff_ref`` dict for ``turns.data``; None when missing or malformed."""
    if not isinstance(raw, dict):
        return None
    kind = str(raw.get("kind") or "").strip()
    from_room = str(raw.get("from_room") or "").strip()
    to_room = str(raw.get("to_room") or "").strip()
    if kind not in _HANDOFF_REF_KINDS or not from_room or not to_room or len(from_room) > 160 or len(to_room) > 160:
        return None
    out = {"kind": kind, "from_room": from_room, "to_room": to_room}
    fk = str(raw.get("from_job_key") or "").strip()
    if fk and len(fk) <= 160:
        out["from_job_key"] = fk
    src = str(raw.get("source_message_id") or "").strip()
    if src and len(src) <= 160:
        out["source_message_id"] = src
    return out


def extract_handoff_ref(job, row=None) -> dict | None:
    """Read persistent ``handoff_ref`` from a history row, job record, or embedded ``job['handoff']``."""
    if isinstance(row, dict):
        ref = clean_handoff_ref(row.get("handoff_ref"))
        if ref:
            return ref
    if not isinstance(job, dict):
        return None
    ref = clean_handoff_ref(job.get("handoff_ref"))
    if ref:
        return ref
    handoff = job.get("handoff")
    if isinstance(handoff, dict):
        ref = clean_handoff_ref(handoff.get("handoff_ref"))
        if ref:
            return ref
    handed_refs = job.get("handed_refs")
    if isinstance(handed_refs, list):
        for item in handed_refs:
            if isinstance(item, dict):
                ref = clean_handoff_ref(item.get("ref"))
                if ref:
                    return ref
    return None


def _topic_project_intervals(topic: str, all_projects) -> list[tuple[float, float, str]]:
    """Historical ``(start_ts, end_ts, project_id)`` membership intervals for ``topic`` across project records."""
    intervals: list[tuple[float, float, str]] = []
    for proj in all_projects or ():
        if not isinstance(proj, dict):
            continue
        pid = str(proj.get("id") or "")
        if not pid:
            continue
        state = str(proj.get("state") or "")
        reason = str(proj.get("state_reason") or "")
        undo = proj.get("undo") if isinstance(proj.get("undo"), dict) else {}
        downgraded = state == projects.CANCELLED and reason == projects.DOWNGRADED
        used_at = float(undo.get("used_at") or 0)
        down_at = float(undo.get("at") or 0) if (downgraded or used_at > 0) else 0.0
        threads = [str(t) for t in (proj.get("threads") or ()) if isinstance(t, str)]
        in_threads = topic in threads
        undo_topics = {
            str(item.get("topic") if isinstance(item, dict) else item or "")
            for item in (undo.get("topics") or ())
        }
        in_undo = topic in undo_topics

        def _append_split(start: float, end: float) -> None:
            if downgraded and down_at > 0 and not used_at:
                if start < down_at:
                    intervals.append((start, min(end, down_at), pid))
            elif down_at > 0 and used_at > down_at and start < down_at < end:
                intervals.append((start, down_at, pid))
                if end > used_at:
                    intervals.append((used_at, end, pid))
            elif start < end:
                intervals.append((start, end, pid))

        matched_joins = [item for item in (proj.get("joins") or ())
                         if isinstance(item, dict) and str(item.get("topic") or "") == topic]
        if matched_joins:
            for item in matched_joins:
                start = float(item.get("at") or 0)
                raw_left = item.get("left_at")
                if isinstance(raw_left, (int, float)) and not isinstance(raw_left, bool) and raw_left > 0:
                    end = float(raw_left)
                else:
                    end = math.inf
                _append_split(start, end)
            continue
        joined_ts = projects.joined_at(proj, topic)
        origin = proj.get("origin") if isinstance(proj.get("origin"), dict) else {}
        upgraded_from = str(origin.get("topic_id") or "") == topic
        if joined_ts is None and not in_threads and not in_undo and not upgraded_from:
            continue
        start = joined_ts if joined_ts is not None else (
            float(epoch_seconds(proj.get("created_at")) or 0) if upgraded_from else 0.0
        )
        if in_threads or (downgraded and in_undo):
            _append_split(start, math.inf)
        elif joined_ts is not None:
            # Left without a joins.left_at entry: do not claim turns after the project's last update.
            end = float(epoch_seconds(proj.get("updated_at")) or joined_ts)
            _append_split(start, max(start, end))
    return intervals


def resolve_turn_project_key(turn_at: float, topic_data: dict, intervals, job=None) -> str:
    """Resolve ``turn_project_key`` for an ordinary/member topic turn: prefer the frozen snapshot on ``job``,
    else backfill historically from the topic's project membership ``intervals`` (``_topic_project_intervals``, worked out
    once per topic by the caller: per turn it cost a pass over every project for each old turn) without drifting on later moves."""
    if isinstance(job, dict) and "turn_project_key" in job and job["turn_project_key"] is not None:
        return str(job["turn_project_key"])
    if intervals:
        if turn_at > 0:
            hits = [(start, pid) for start, end, pid in intervals if start <= turn_at < end]
            if hits:
                hits.sort(key=lambda pair: pair[0])
                return hits[-1][1]
            return ""
        zero_hits = [pid for start, _, pid in intervals if start <= 0]
        if zero_hits:
            return zero_hits[-1]
    found = project_of(topic_data)
    return str(found.id) if found is not None else ""


def compute_room_at(turn: dict) -> float | int:
    """Unified timeline sort timestamp (epoch seconds): owner turns use start time, others prefer end time."""
    started = turn.get("started_at")
    ended = turn.get("ended_at")
    s_val = started if isinstance(started, (int, float)) and not isinstance(started, bool) and started > 0 else 0
    e_val = ended if isinstance(ended, (int, float)) and not isinstance(ended, bool) and ended > 0 else 0
    if turn.get("role") == "owner":
        return s_val or e_val or 0
    return e_val or s_val or 0


def compute_feed_scopes(
    turn: dict,
    *,
    home_room: str,
    turn_project_key: str,
    topic_data: dict,
    is_group: bool,
    is_answer_only: bool,
) -> list[str]:
    """Compute semantic web feed scopes independently of Feishu ``relays/`` delivery."""
    role = str(turn.get("role") or "")
    event = str(turn.get("event") or "")
    source = str(turn.get("source") or "")
    if turn.get("merged") is True or source == turn_source.ASK:
        return []
    if role == "event" and event in _NOISE_EVENTS:
        return []
    if home_room == "butler":
        return ["butler", "activity"]
    if home_room.startswith("lead:"):
        if role == "event":
            return [home_room]
        return [home_room, "activity"]
    if home_room.startswith("topic:"):
        if is_group or is_answer_only or bool((topic_data or {}).get("proxy")):
            return []
        if role != "agent":
            return []
        status = str(turn.get("status") or "")
        body = str(turn.get("body") or "").strip()
        qualifies = (status == "done" and bool(body)) or status in ("stopped", "failed", "waiting")
        if not qualifies:
            return []
        return [f"lead:{turn_project_key}", "activity"] if turn_project_key else ["butler", "activity"]
    return []


def wake_entry(woke, said, at, started) -> dict:
    """The folded event line of a lead's wake-up turn that told the owner nothing (data contract v68): ``body`` one line (负责人调度：
    the first words of its 调度记录, or the topics it started), ``wake`` why it woke (the words after WAKE_HEAD up to the first stop,
    with none the words a card gives such a turn, core/turn_words.py BRIDGE_DEFAULTS: 收件箱有新回执) and the record itself, cut
    to WAKE_TEXT_CHARS with an ellipsis. A page older than v68 shows the body alone, one short line."""
    why = re.split(r"[，。,.:：；;\n]", woke.replace(WAKE_HEAD, "", 1).strip(), maxsplit=1)[0].strip() if woke else ""
    text = WAKE_RECORD_HEAD.sub("", said.strip(), count=1).strip()
    first = next((line for line in (re.sub(r"^[#>*\-\s]+|[*`]", "", each).strip() for each in text.splitlines()) if line), "")
    if not first and started:
        first = "派出了 " + "、".join((f"T{each['number']} " if each.get("number") else "") + str(each.get("title") or "") for each in started)
    line = first if len(first) <= WAKE_LINE_CHARS else first[:WAKE_LINE_CHARS - 1] + "…"
    data = {"role": "event", "event": "wake", "body": "负责人调度：" + (line or "看了一眼收件箱，没有动作"), "status": "done", "job_id": "",
            "started_at": at, "ended_at": at, "artifacts": [],
            "wake": {"why": why or turn_words.BRIDGE_DEFAULTS["唤醒"], "text": text if len(text) <= WAKE_TEXT_CHARS else text[:WAKE_TEXT_CHARS] + "…"}}
    if started:
        data["started_topics"] = started
    return data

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
        self.retired = False  # Left behind (WebSync.start_over_pass): a pass it ends late changes nothing the new one keeps.
        self.hot = set()  # The topics the last quick look found running, asking or waiting for 开始.
        self.marks = frozenset()  # What the board's 要你处理 turns on, as the last quick look read its indexes (``board_marks``).
        # The full pass under way: the topics still to look at, and whether the last step ended it.
        self.pass_left, self.pass_done = [], False
        # What the pass under way may delete at its end: None, every topic pushed that it did not see; a set, only those of it. A pass
        # begun before the page's first answer (Shared.scope_known) read the chat's topics, in jobs/ and its archive, and no group's:
        # the page may show one it did not read. The next pass, knowing the groups, deletes it if the page should not have it.
        self.deletable = None
        self.urgent = 0  # How many of the last look's items, at its head, are the hot topics' (WebSync.push_once sends them first).
        self.groups = []  # The last look's items by whose they are: [(topic or "project:<id>", seq of its read, items)] (WebSync).
        self.projects_due = True  # The next quick looks build every project again, not only the ones that changed (a pass started).
        self.projects_left = set()  # The projects still to be built again since ``projects_due`` (PROJECTS_FORCED a look).
        self.history, self.extra, self.figures, self.files = self.shared.history, self.shared.extra, self.shared.figures, self.shared.files
        self.receipts, self.job_seqs, self.states, self.unpaired = self.shared.receipts, self.shared.job_seqs, self.shared.states, self.shared.unpaired
        self.leads = {}  # lead topic id -> its project's record (COVEY_PROJECTS=1 only), from this look.
        self.projects = {}  # project id -> its record, from this look (a member topic's ``joined_at``).
        self.log = log  # The bridge.log writer (WebSync's runtime.log); None: nothing logged.
        # Whom the butler's turns handed on to and which topic turns went to the private chat (data contract v23).
        self.room = web_room.Room(self.shared.room_files)
        self.origins = None  # web_said.Origins of the owner's chat: who wrote each hand-on, read once.
        self.moved = 0.0  # Monotonic time of the last progress of a look and its push: a topic built, a batch sent (WebSync.loop's stuck check).
        self.collab_cache, self.collab_primed = {}, False  # name -> ((mtime_ns, size), record) of <state>/collab/ (read_collabs).
        # The collaborations' folder at its last listing: (its stamp, monotonic time, chat, whether that stamp was ``settled``).
        self.collab_dir = (None, -math.inf, None, False)
        self.collab_now, self.collab_helpers, self.collab_topics = {}, {}, set()  # This look's: id -> record (the chat's), helper topic -> records, topics in any.
        self.menu_at, self.menu_models = -MENU_SECONDS, {}  # The model menu (available_models) a topic's ``config`` reads, read again after MENU_SECONDS.
        self.due = math.inf  # When the items of the topic being built change by themselves (``files_due``): it is built again by then.
        # What this look of the pass read for every topic's inputs (``look_inputs``): its share of them (a hash), the 到点回来看 by topic
        # and the 代发 drafts by topic (``folder``: path -> (the folder's stamp, when listed, what was made of it)).
        self.look_rev, self.later, self.drafts, self.butler_answers, self.folders = "", {}, {}, None, {}
        self._menu_rev_ref, self._menu_rev_val, self._look_rev_key = None, "", None
        self._handover_revs = None
        self._handover_rows, self._handover_answers_ref = {}, None
        self._handover_topic_revs = {}  # topic id -> (rows ref, rev) for pass/build reuse.
        self._collab_item_cache = {}  # cid -> (record ref, reply_refs, seqs, built item).
        self._scope_revs = {}  # chat id -> (scope dict ref, rev).
        self._closed_q_stamps = {}  # (state, chat, topic) -> q_stamp once verified no open questions.
        self._state_stores = None  # (str(state), jobs_store, q_store) cached to skip per-topic Path/resolve lookups.
        self._proposals_on = None  # Cached project_proposals.enabled() for the current look.
        self.done_handover_jobs = set()  # Start jobs of handovers whose chain ended done (butler_asks.live_receipt done_jobs).
        self.ask_receipt_cache = {}  # Folder-stamp and settled-record cache for build_ask_receipts.
        self._looked_projects = ([], [])  # (records, family) loaded by look_begins before look_inputs.
        self.bg_files, self.bg_stat_bucket = {}, -1
        self.schedule_records = {}  # schedule id -> record (core/schedules.py), cached by folder stamp.
        self._schedule_index = None  # Cached index_schedules(self.schedule_records) when ref unchanged.
        self._schedule_index_src = None
        self._bound_schedules_cache = {}  # (chat, topic, id(records), len(records)) -> bound schedules in this look.
        self.pinned = {}  # This look's 置顶 of the chat (core/topic_pins.py read): topic id -> when it was pinned.
        self.ended = {}  # This look's 终结 of the chat (core/web_ended.py): topic id -> end record.
        self.active_councils = set()  # Topics with an active multi-model council, read once per look.
        self.active_subagents = set()  # Topics with an active persisted subagent, read once per look.
        self._later_ready = False  # True once look_inputs() populated self.later/self.drafts/self.bg_files for this look.
        self._worktree_prefix = None  # Cached web_switch._worktree_prefix() for the current look.
        self._mem_words_sig = None  # Cached memory_words invalidation stamp for the current look.
        self._owner_send_on = None  # Cached owner_send.enabled() for the current look.
        # The 干活话题备用池 as main-thread.json says it (``look_inputs``) and that file's stamp when it was read.
        self.pool, self._pool_stamp = butler_settings.WorkerFailover(), None
        # The old topics the page fetched back (topic_fetch, v68; core/web_sync.py fetched): kept on the page as the pinned ones are.
        self.fetched = {}
        # The topics a full pass left off the page (older than TOPIC_DAYS, not pinned nor fetched): topic id -> its last job's time,
        # for the 历史话题目录 (app/web/web_sync.py push_archive). Set when a pass starts.
        self.archived = {}

    # What the two collectors share, as attributes of each.
    stuck = property(lambda self: self.shared.stuck, lambda self, value: setattr(self.shared, "stuck", value))
    unseen = property(lambda self: self.shared.unseen, lambda self, value: setattr(self.shared, "unseen", value))
    board = property(lambda self: self.shared.board, lambda self, value: setattr(self.shared, "board", value))
    asks = property(lambda self: self.shared.asks, lambda self, value: setattr(self.shared, "asks", value))
    pushed_topics = property(lambda self: self.shared.pushed_topics, lambda self, value: setattr(self.shared, "pushed_topics", value))
    pass_seen = property(lambda self: self.shared.pass_seen, lambda self, value: setattr(self.shared, "pass_seen", value))
    pushed_collabs = property(lambda self: self.shared.pushed_collabs, lambda self, value: setattr(self.shared, "pushed_collabs", value))
    scope = property(lambda self: self.shared.scope, lambda self, value: setattr(self.shared, "scope", value))

    def menu(self) -> dict:
        """The launch card's model menu (app/launch_models.py available_models), read at most every MENU_SECONDS; {} when it cannot be read
        (a topic's ``config`` then names its own model as it is)."""
        now = time.monotonic()
        if now - self.menu_at >= MENU_SECONDS:
            self.menu_at = now
            try:
                from covey.app.launch_models import available_models
                from covey.app.web.web_launch import base_app
                self.menu_models = available_models(self.env.topics, base_app(self.env)[1])
            except Exception:  # noqa: BLE001 - a push never fails for it
                self.menu_models = {}
        return self.menu_models

    dirty = property(lambda self: self.shared.dirty)

    def touch(self, topic) -> None:
        """The page acted on ``topic`` (or a collaboration of it changed): the next quick look builds it whatever the indexes say."""
        key = str(topic)
        with self.shared.lock:
            self.shared.dirty.add(key)
            self.shared.lead_prefix.pop(key, None)
            self.shared.settled_turns.pop(key, None)
            self.shared.record_stats_cache.pop(key, None)

    def mark(self, doing) -> None:
        """Progress: the look is at ``doing`` now (WebSync.loop's stuck check reads ``moved``, its log line ``doing``)."""
        self.doing, self.moved = doing, time.monotonic()

    def look_begins(self, chat, now, reuse=False) -> Path:
        """What every look reads first: who said each hand-on, the private chat's room, the collaborations. The state directory.
        ``reuse`` (a touch's): the collaborations as the last quick look read them, when that is at most TOUCH_REUSE_SECONDS old."""
        state = Path(self.env.state_dir)
        self.thread = threading.current_thread()
        self.now = now
        self.mark("room and collaborations")
        self._worktree_prefix = web_switch._worktree_prefix()
        self._mem_words_sig = _memory_words_sig(state)
        if self.origins is None or self.origins.chat != str(chat):
            self.origins = web_said.Origins(state, chat)
        self.room.refresh(state)
        # Load projects before look_inputs so receipt_handed reads project names from memory instead of falling back to disk.
        self._looked_projects = self.read_projects(state, chat, reuse=reuse)
        self.look_inputs(state, chat)  # The 定时回看 and drafts by topic (two folders' stamps), the 置顶, the switches and the menu: once a look.
        with self.shared.lock:
            kept, generation = self.shared.looked_collabs, self.shared.generation
        began = time.monotonic()
        if reuse and kept is not None and kept[1] == chat and kept[2] == generation and began - kept[0] <= TOUCH_REUSE_SECONDS:
            _, _, _, self.collab_now, self.collab_helpers, self.collab_topics = kept
        else:
            self.read_collabs(state, chat)
            with self.shared.lock:
                if self.shared.looked_collabs is None or self.shared.looked_collabs[0] <= began:
                    self.shared.looked_collabs = (began, chat, generation, self.collab_now, self.collab_helpers, self.collab_topics)
        return state

    def read_projects(self, state, chat, reuse=False) -> tuple:
        """(the chat's project records, the conversations not on the board: the butler's and the projects' leads), each record
        read again only when its file changed (Shared.project_records). ``reuse`` (a touch's): as the last quick look read them,
        when that is at most TOUCH_REUSE_SECONDS old and no operation may have changed a project since."""
        with self.shared.lock:
            kept, generation = self.shared.looked_projects, self.shared.generation
        began = time.monotonic()
        if reuse and kept is not None and kept[1] == chat and kept[2] == generation and began - kept[0] <= TOUCH_REUSE_SECONDS:
            _, _, _, records, self.leads, self.projects = kept
            return records, [butler_topic_id(chat), *self.leads]
        records = self.shared.project_records(state, chat)
        self.leads = {str(record.get("lead_topic_id")): record for record in records if record.get("lead_topic_id")} if projects.enabled() else {}
        self.projects = {str(record.get("id")): record for record in records}
        with self.shared.lock:
            if self.shared.looked_projects is None or self.shared.looked_projects[0] <= began:
                self.shared.looked_projects = (began, chat, generation, records, self.leads, self.projects)
        return records, [butler_topic_id(chat), *self.leads]

    def read_board(self, state, chat, now) -> None:
        """The board's reading (app/panels/pins.py): which results the owner has not seen, each topic's group, 要你处理. Without
        the board laid (COVEY_PINNED_TOPICS or COVEY_PINNED_OVERVIEW off) it is read as the 看板 card reads it then (``board``
        False: the rules' defaults, the topics taken off still left out), so the page's 停住了 is the card's: 2026-12-03 the
        page drew every stop of three days red (a project's members its lead had stopped too) while the card said none."""
        began = time.monotonic()
        read = board_read.read(state, chat, now, keep=pins.kept(state, chat) if pins.laid() else ())
        looked = pins.PinnedTopics(None, None)
        looked.look(state, chat, now, read, board=pins.laid())
        unseen = unseen_keys(looked.unseen, read.cells)
        asked = self.asked(state, chat, now, looked)
        # A project's result behind its question or work first: the thread's ``board`` says result, which thread the project's 有结果 is
        # (the page names it on the project's row); a row of its own on the board, later, says more.
        board = board_groups([*looked.behind, *looked.rows], looked.dismissed, asked)
        self.read_group_boards(state, now, unseen=unseen, board=board)
        with self.shared.lock:
            cutoff = began - 120.0
            for key in [k for k, at in self.shared.recent_seen.items() if at < cutoff]:
                self.shared.recent_seen.pop(key, None)
            for key in [k for k, at in self.shared.recent_dismissed.items() if at < cutoff]:
                self.shared.recent_dismissed.pop(key, None)
            for key, at in self.shared.recent_seen.items():
                if at >= began:
                    unseen.discard(key)
                    if board.get(key) == "result":
                        board[key] = "done"
            for key, at in self.shared.recent_dismissed.items():
                if at >= began and board.get(key):
                    board[key] = ""
            self.unseen = unseen
            self.board = board
            self.asks = dict(asked.counts()) if asked is not None else None
            self.board_due, self.shared.board_at = False, now

    def read_group_boards(self, state, now, *, unseen=None, board=None) -> None:
        """The board's reading of each group shown (``scope``, data contract v61), after the chat's: each topic's group and its result
        unseen, as the chat's are read (``read_board``), and 要你处理 of the groups' topics the owner started himself (``group_asks``:
        a member's question is the member's to answer). Read only, as the chat's: a group keeps no board record of its own, so its
        results are read by the rules' defaults (a result within RESULT_AGE, not seen) and its topics taken off are those of the owner's
        不管了 on the page its record keeps (the scope's ``dismissed``). A group whose reading fails is left out of this look."""
        if not self.scope:
            self.group_asks = None
            return
        counts, topics = {"waiting": 0, "stopped": 0, "stuck": 0}, []
        for group in sorted(self.scope):
            try:
                read = board_read.read(state, group, now, keep=())
                looked = pins.PinnedTopics(None, None)
                # A group keeps no board record (app/panels/pins.py record_path): read as a deployment without the board reads its chat
                # (``board`` False: the rules' defaults), not with the private chat's record's ``since``, which would leave out every result.
                looked.look(state, group, now, read, board=False)
                # The owner's 不管了 on the page for the group's topics, kept in the group's record (core/spaces.py note_group).
                looked.dismissed = pins.active_dismissed(self.scope[group].get("dismissed"), looked.rows, looked.asking)
                asked = owner_ledger.of(state, group, now, looked).asks
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            if unseen is not None:
                unseen |= unseen_keys(looked.unseen, read.cells)
            else:
                self.unseen = set(self.unseen) | unseen_keys(looked.unseen, read.cells)
            group_board = board_groups([*looked.behind, *looked.rows], looked.dismissed, asked)
            if board is not None:
                board.update(group_board)
            elif self.board is not None:
                self.board = {**self.board, **group_board}
            for key, found in (("waiting", asked.waiting), ("stopped", asked.stopped), ("stuck", asked.stuck)):
                for topic in found:
                    if topic not in topics and self.started_by_owner(state, group, topic):
                        counts[key] += 1
                        topics.append(topic)
        self.group_asks = {**counts, "topics": topics}

    group_asks = property(lambda self: self.shared.group_asks, lambda self, value: setattr(self.shared, "group_asks", value))

    def starter(self, state, chat, topic) -> str:
        """The open_id that started ``topic`` (the sender its first task kept), '' when it kept none; read once (``Shared.starters``)."""
        with self.shared.lock:
            if topic in self.shared.starters:
                return self.shared.starters[topic]
        # Oldest first, from the archive too: a group's topic back after a month has its first turn there (core/jobs.py topic_turns).
        seen, found = False, ""
        for record in topic_turns(state, topic, oldest_first=True, chat_id=chat):
            seen = True
            if record.get("sender_id"):
                found = str(record["sender_id"])
                break
        if seen:
            with self.shared.lock:
                self.shared.starters[topic] = found
        return found

    def is_owner(self, user) -> bool:
        """Whether ``user`` is the owner (app/access.py is_owner, rule 11); False without an access to ask."""
        access = getattr(getattr(self.env, "runtime", None), "access", None)
        return bool(user) and access is not None and access.is_owner(user) is True

    def started_by_owner(self, state, chat, topic) -> bool:
        """Whether the owner started ``topic`` of group ``chat``: one whose first task kept no sender counts as his."""
        found = self.starter(state, chat, topic)
        return not found or self.is_owner(found)

    def chat_for(self, topic, chat) -> str:
        """The chat ``topic`` is read in: its group when a look found it in one shown now (``scope``), its own chat when it is a
        直答话题 opened outside the owner's chats the page fetched (``outside_of``), else ``chat`` (the owner's)."""
        group = self.shared.chat_of.get(topic)
        if group is not None and group in self.scope:
            return group
        outside = self.outside_of(topic)
        if outside:
            return outside
        if self.scope and self.env.state_dir:
            found = str(self.kept_json(topic_file(Path(self.env.state_dir), topic), readonly=True)[0].get("chat_id") or "")
            if found in self.scope:
                with self.shared.lock:
                    self.shared.chat_of[topic] = found
                return found
        return chat

    def outside_of(self, topic) -> str:
        """The chat of ``topic`` when it is a 直答话题 a channel plugin opened outside the owner's chats (core/agent_command.py
        outside_chat) and it is fetched (``fetched``: the Bridge notes each one it opens or goes on with, app/clicks/agent_command.py,
        and the page one it opens from its chat area, app/web/web_ops.py topic_fetch), else ''. Only the fetched ones are looked at,
        one topic.json each as the look keeps it: the owner's chats' jobs are listed by chat, an outside topic's are not."""
        if topic not in self.fetched or not self.env.state_dir:
            return ""
        return agent_command.outside_chat(self.kept_json(topic_file(Path(self.env.state_dir), topic), readonly=True)[0])

    def group_hot(self, state) -> tuple:
        """(the groups' topics that run, ask or wait for 开始, their ``board_marks``): the three index queries of the chat's, for each
        group shown (in memory: core/store.py). Each topic found is noted as its group's (``chat_of``)."""
        found, marks = {}, frozenset()
        for group in sorted(self.scope):
            running = board_read.running_jobs(state, group)
            asking = board_read.pending_questions(state, group)
            starting = board_read.starts(state, group)
            for topic in [row.get("topic_id") for row in (*running, *asking)] + list(starting):
                if topic:
                    found[topic] = group
            marks |= board_marks(running, asking, starting)
        if found:
            with self.shared.lock:
                self.shared.chat_of.update(found)
        return set(found), marks

    board_due = True  # The quick look reads the board before its first build (a pass reads it when it starts).

    def build(self, state, chat, topic, now, sent=None, hot=False) -> tuple:
        """(seq, items) of ``topic``: its records read now, after the seq is taken (``Shared.next_seq``). ``sent`` (the pass's: what the
        page has, (type, key) -> rev): its inputs are read first (``inputs``), before anything the build reads, and when they are those of
        its last build and the page has what that build made (``unchanged``), nothing is built: (seq, None). ``hot`` (the quick look's,
        a topic not acted on): one that only waits whose ``hot_inputs`` are those of its last build, not HOT_REBUILD_SECONDS old,
        is that build again, its seq and its items (a read older than what the page has of it is never sent after it: fresh_rows)."""
        seq = self.shared.next_seq()
        self.doing = f"topic {topic[:12]}"
        chat = self.chat_for(topic, chat)  # A group's topic is read in its group (data contract v61).
        # As the store keeps them, not copies: a build only reads its records (the tests' readonly guard holds it to that), and a
        # running lead with hundreds of them is built every second (12-09: their copies were 6 % of the Bridge's CPU).
        records = topic_window(state, topic, chat_id=chat)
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
            with self.shared.lock:  # Any other build of it (acted on, the pass's, a touch's): the quick look's next is a whole one.
                if waits is None:
                    self.shared.hot_prints.pop(topic, None)
                else:
                    self.shared.hot_prints[topic] = (waits, seq, items, min(self.due, now + HOT_REBUILD_SECONDS))
        self.moved = time.monotonic()
        return seq, items

    def build_each(self, state, chat, topics, now, sent=None, always=(), hot=()) -> tuple:
        """([(topic, seq, items)], the topics whose build raised, the topics left unbuilt) of ``topics``, one at a time. One that raises
        (a record of a shape the build does not know, a read that failed) is left out of this look and logged once per topic and error;
        the others go on. A busy index (core/store.py Busy) ends the look: nothing of it is sent. ``sent``: the pass's (``build``); the
        topics in ``always`` are built whatever their inputs (the butler's and the leads' conversations read other topics' files); those
        in ``hot`` (the quick look's, not acted on) may be their last build again (``build`` ``hot``). The butler's other tracks
        (core/butler_tracks.py slots 1..SLOTS) are built as the butler: their lines are the butler's conversation's (``track_turns``),
        never a topic of their own (a touch of one, its task ended, built it as 话题未知 until the next pass took it off)."""
        groups, failed, kept = [], [], []
        family = butler_tracks.family_ids(chat)
        if len(family) > 1:
            others = set(family[1:])
            topics = list(dict.fromkeys(family[0] if topic in others else topic for topic in topics))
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
        starting = board_read.starts(state, chat)
        records, family = self._looked_projects
        hot = {row.get("topic_id") for row in (*running, *asking) if row.get("topic_id")}
        hot |= set(starting)  # Waiting for 开始 on a launch card: 等我 as a question is.
        live, family_marks = self.family_live(state, chat, family)
        hot |= live  # A turn of one runs or asks (the board does not list them).
        marks = board_marks(running, asking, starting) | family_marks
        group_hot, group_marks = self.group_hot(state)  # The groups shown (data contract v61): their topics are built as the chat's.
        hot |= group_hot
        hot |= self.active_councils  # Keep topic hot while a multi-model council is active.
        hot |= self.active_subagents  # Keep parent topic hot while any subagent runs.
        marks |= group_marks
        with self.shared.lock:
            asked = set(self.shared.dirty)  # Taken off once this look went through: one given up leaves them to the next.
        touched = asked | back
        bg_files = self.folder(Path(state) / bg.FOLDER, stamps_by_name)
        if bg_files:
            bucket = int(now // BG_STAT_SECONDS)
            if bucket != self.bg_stat_bucket:
                self.bg_stat_bucket = bucket
                touched |= set(bg_files)
        else:
            self.bg_stat_bucket = -1
        answers = self.butler_answers or {}
        if self._handover_revs is None:
            self._handover_rows = dict(answers)
            self._handover_revs = {tid: web_sync.rev(rows) for tid, rows in answers.items()}
            self._handover_answers_ref = answers
        elif answers is not self._handover_answers_ref:
            prev_rows = self._handover_rows
            prev_revs = self._handover_revs
            new_rows = {}
            new_revs = {}
            for tid, rows in answers.items():
                new_rows[tid] = rows
                old_r = prev_rows.get(tid)
                if old_r is rows or (old_r is not None and len(old_r) == len(rows) and all(a is b for a, b in zip(old_r, rows))):
                    new_revs[tid] = prev_revs[tid]
                else:
                    new_revs[tid] = web_sync.rev(rows)
            for tid in set(new_revs) | set(prev_revs):
                if new_revs.get(tid) != prev_revs.get(tid):
                    touched.add(tid)
            self._handover_rows = new_rows
            self._handover_revs = new_revs
            self._handover_answers_ref = answers
        # Not only when topics come and go: one that runs, asks and runs on (answered on its card) stays hot all along (``board_marks``).
        if (self.board_due or hot != self.hot or marks != self.marks or touched
                or now - self.shared.board_at >= BOARD_SECONDS):
            had_board = self.board is not None
            prev_unseen = set(self.unseen)
            prev_board = dict(self.board) if had_board else None
            self.mark("board")
            self.read_board(state, chat, now)
            if had_board:
                touched |= prev_unseen ^ set(self.unseen)
                if self.board is not None:
                    touched |= {t for t in set(prev_board) | set(self.board) if prev_board.get(t) != self.board.get(t)}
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
            with self.shared.lock:
                cached_rows = set(self.shared.project_rows)
            self.projects_left = {
                str(record.get("id")) for record in records
                if not (record.get("state") in CLOSED_PROJECT_STATES and record.get("id") in cached_rows)
            }
            self.projects_due = False
        forced = set(sorted(self.projects_left)[:PROJECTS_FORCED])
        made = self.project_items(state, chat, records, force=forced) + self.collab_items()
        self.projects_left -= forced
        groups += [(f"{each['type']}:{each['key']}", seq, [each]) for each in made]
        # The look went through: what it was asked to build is done with. A topic whose build raised was logged; it is built again when
        # it runs, asks or is touched again, and by every pass (kept in the hot set it would read the board again at every look).
        self.hot, self.left, self.marks = hot, out, marks
        with self.shared.lock:
            self.shared.pushed_collabs |= {each["key"] for each in made if each["type"] == "collab"}
            self.shared.dirty -= asked
        self.groups = groups
        items = [each for _, _, mine in groups for each in mine]
        self.urgent = len(items)
        self.mark("")
        return items

    def collect_touched(self, chat, topics, now, skip=()) -> list:
        """A look of its own at ``topics``, the ones the page just acted on (WebSync.touch_once): those alone are built, with the
        board's reading the last quick look left in ``shared`` (it reads the board again soon after: Collector.touch). One whose read
        is stuck in a left-behind quick look or pass is read again here all the same: a call hung on the network disk is that call's,
        a new read of the same files comes back at once (2026-11-23 T673), and the page waits for what it just did (2026-11-26 T837:
        an answer to T732 reached the page 3.5 minutes late, behind a quick look stuck on it). Only those in ``skip``, the ones a
        touch's own read hangs on, are left to the quick look. The projects and the collaborations are the last quick look's when
        it is at most TOUCH_REUSE_SECONDS old (``reuse``): a touch reads the topics it builds, not every project and collaboration
        again (2026-12-01 T1083). ``groups`` says whose each item is and when it was read."""
        state = self.look_begins(chat, now, reuse=True)
        groups, _, _ = self.build_each(state, chat, [topic for topic in topics if topic not in skip], now)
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
        records, family = self._looked_projects
        if start:
            self.mark("board")
            self.read_board(state, chat, now)
            backfill, self.backfill = self.backfill, False  # Every topic once, not only the recent ones (images of older turns).
            self.backfilling = backfill
            jobs = board_read.topic_jobs(state, chat)
            for group in sorted(self.scope):  # The groups shown (data contract v61): their topics as the chat's, each noted as its group's.
                found = board_read.topic_jobs(state, group)
                with self.shared.lock:
                    self.shared.chat_of.update({topic: group for topic in found})
                jobs.update({topic: records_ for topic, records_ in found.items() if topic not in jobs})
            for topic in self.fetched:  # A 直答话题 opened outside the owner's chats that the page fetched: read in its own chat.
                outside = "" if topic in jobs else self.outside_of(topic)
                if outside:
                    jobs[topic] = topic_window(state, topic, chat_id=outside)
            # A pinned topic stays on the page however long it has been quiet (置顶, core/topic_pins.py), and so does one the page
            # fetched back: not only the TOPIC_DAYS ones. Daily job archiving keeps their newest TURNS_KEPT in jobs/; one whose jobs
            # all left before it was pinned or fetched has them read where they are (topic_window), none moved back.
            for topic in sorted({*self.pinned, *self.fetched}):
                if not jobs.get(topic) and (found := topic_window(state, topic, chat_id=self.chat_for(topic, chat))):
                    jobs[topic] = found
            # so does one the page fetched back from the 历史话题目录 (topic_fetch, core/web_sync.py fetched).
            self.pass_left = [topic for topic, records_ in jobs.items()
                              if topic in skip or topic in self.pinned or topic in self.fetched or self.recent(records_, now)]
            kept = set(self.pass_left)
            self.archived = {topic: max((epoch_seconds(record.get("updated_at")) or 0 for record in records_), default=0)
                             for topic, records_ in jobs.items() if topic not in kept}
            # One quiet a month whose records all went to jobs/archive/ is in none of the readings of jobs/ above: the 历史话题目录
            # lists it all the same, from the archive's manifests, so the page finds it and 取回 brings it back.
            for topic, (chat_id, at) in job_archive.topics_of(state, {chat, *self.scope}).items():
                if topic not in jobs and not is_butler_topic(topic, chat_id) and not collab.is_channel(topic):
                    self.archived[topic] = at
            self.deletable = None if self.shared.scope_known else {("topic", topic) for topic in (*jobs, *self.archived)}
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
        looked = []
        if start:
            for topic in family:
                if topic in out or topic in skip:
                    left.add(topic)
                else:
                    looked.append(topic)
        # Active/paused leads and the butler are rebuilt every pass; terminal (cancelled/done) leads use inputs() so
        # unchanged archived/cancelled big projects do not hammer the disk re-reading dozens of member topics every 60 s.
        always = {topic for topic in family
                  if topic not in self.leads or self.leads[topic].get("state") not in CLOSED_PROJECT_STATES}
        groups, failed, kept = self.build_each(state, chat, [*slice_, *looked], now, sent=sent, always=always)
        # Built, or left unbuilt as the page has it: the page has them, and this pass has seen them.
        self.shared.built([topic for topic, _, mine in groups if topic in slice_ or mine] + kept)
        with self.shared.lock:  # Left to the quick look, stuck, or its build raised: still on the page, not deleted at the pass's end.
            self.shared.pass_seen |= {("topic", topic) for topic in left | set(failed)}
        self.pass_done = not self.pass_left
        deleted = []
        if self.pass_done and not self.retired:
            with self.shared.lock:
                # Butler and existing project leads never age out of the page; guard them against start-step skip races and transient NFS read errors.
                known_leads = (
                    {lead for owner_chat, lead in self.shared.project_leads.values() if owner_chat == chat}
                    if projects.enabled()
                    else set()
                )
                family_kept = {("topic", topic) for topic in (*family, *known_leads)} & self.shared.pushed_topics
                # A topic left out (its read stuck) is still on the page, and so is one the quick look builds: not deleted.
                seen = self.shared.pass_seen | family_kept | {("topic", topic) for topic in out | skip | set(self.fetched)}
                gone = self.shared.pushed_topics - seen
                if self.deletable is not None:
                    gone &= self.deletable
                deleted += [{"type": kind, "key": key} for kind, key in sorted(gone)]
                self.shared.pushed_topics = (self.shared.pushed_topics - gone | seen) - self.backfill_extra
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
        the 干活话题备用池 (``pool``: main-thread.json read again only when it changed) and ``chat``'s 置顶 (core/topic_pins.py: one
        small file; without ``chat``, as the last look read them)."""
        if chat is not None:
            self.pinned = topic_pins.read(state, chat)
            from covey.core import web_ended
            raw_ended = read_object(web_ended.path(state)).get(chat)
            self.ended = {k: v for k, v in raw_ended.items() if isinstance(v, dict)} if isinstance(raw_ended, dict) else {}
            for group in self.scope:  # A group's topic is pinned under its group (Ops.run gives the op that chat).
                self.pinned.update(topic_pins.read(state, group))
            self.fetched = web_sync.fetched(state, time.time())
        from covey.core import model_council as core_council, subagents as core_subagents
        self.active_councils = core_council.active_topic_ids(state)
        self.active_subagents = core_subagents.active_topic_ids(state)
        revisits_on = revisits.enabled()
        schedules_on = schedules.enabled()
        owner_send_on = owner_send.enabled()
        proposals_on = project_proposals.enabled()
        self._owner_send_on = owner_send_on
        self._proposals_on = proposals_on
        menu = self.menu()
        if menu is not self._menu_rev_ref:
            self._menu_rev_ref = menu
            self._menu_rev_val = web_sync.rev(menu)
        look_key = (
            projects.enabled(), proposals_on, revisits_on, schedules_on, owner_send_on,
            turn_source.enabled(), pins.laid(), self.images is not None, self._menu_rev_val,
            self.shared.page_figures, self.shared.page_ui, self.shared.page_canvas, self.shared.page_canvas_native,
        )
        if look_key != self._look_rev_key:
            self._look_rev_key = look_key
            self.look_rev = web_sync.rev(list(look_key))
        self.later = self.folder(Path(state) / revisits.FOLDER, stamps_by_name) if revisits_on else {}
        self.bg_files = self.folder(Path(state) / bg.FOLDER, stamps_by_name)
        self.schedule_records = self.folder(Path(state) / schedules.FOLDER, schedule_records_from_files) if schedules_on else {}
        if self.schedule_records is not self._schedule_index_src:
            self._schedule_index_src = self.schedule_records
            self._schedule_index = index_schedules(self.schedule_records) if self.schedule_records else None
        self._bound_schedules_cache.clear()
        self.drafts = self.folder(owner_send_records.folder(state), drafts_by_topic) if owner_send_on else {}
        self._later_ready = True
        pool_stamp = file_stamp(butler_settings.path(state))  # Read again only when main-thread.json changed.
        if pool_stamp != self._pool_stamp:
            self.pool, self._pool_stamp = butler_settings.load(state).worker_failover, pool_stamp
        self.butler_answers = self.read_butler_answers(state)
        # Where topics' commits are (结果收件箱的层, core/delivery_state.py): measured in a thread of its own when due; a topic's
        # ``inputs`` read the last measure, so one whose commits moved is built again.
        delivery_state.looker(state).look(log=self.log)

    def read_butler_answers(self, state) -> dict:
        """Read ``<state>/butler-asks/*.json`` (cached by folder stamp) and derive live handover receipts per topic."""
        if not projects.enabled():
            return {}
        folder_path = Path(state) / butler_asks.FOLDER
        raw = self.folder(folder_path, _ask_records_from_files)
        if len(self.done_handover_jobs) > DONE_HANDOVER_JOBS:
            self.done_handover_jobs.clear()
        kept_folder = self.folders.get(str(folder_path))
        folder_stamp = kept_folder[0] if (kept_folder is not None and kept_folder[3]) else None
        opened_token = (
            self.room.opened_rev,
            tuple((pid, str(rec.get("name") or "")) for pid, rec in self.projects.items()),
        )
        return build_ask_receipts(raw, state=Path(state), now=self.now or time.time(), done_jobs=self.done_handover_jobs,
                                  handed=lambda record: self.receipt_handed(state, record),
                                  cache=self.ask_receipt_cache, folder_stamp=folder_stamp, opened_at=opened_token)

    def receipt_handed(self, state, record) -> list:
        """``handed`` of a 转交 (``record``, its butler-asks record): whom the butler's or the lead's turns on it handed the words to and,
        past another project's lead, what that lead's turn on them opened (web_room.Room.targets). The page links its receipt to them
        and shows where each stands, so the asker sees what came of it without a wake-up."""
        keys = [str(record.get(field) or "") for field in ("butler_job", "lifecycle_job", "answered_by")]
        return self.room.targets(state, [key for key in keys if key], follow=True, label=lambda topic: self.label_of(state, topic),
                                 project=lambda pid: self.project_of(state, pid),
                                 member=lambda topic: project_of(self.kept_json(topic_file(state, topic), readonly=True)[0]))

    def folder(self, path, make) -> dict:
        """``make(the folder's *.json files)``, made again only when the folder changed or FOLDER_SECONDS after it was last made (every
        writer of these renames a whole new file in, so the folder's stamp moves with each write; the time is for a stamp that did not)."""
        stamp = file_stamp(path)
        kept = self.folders.get(str(path))
        if kept is not None and kept[0] == stamp and kept[3] and self.now - kept[1] < FOLDER_SECONDS:
            return kept[2]
        try:
            files = file_cache.paths(path) if stamp is not None else []
        except OSError:
            files = []
        made = make(files)
        self.folders[str(path)] = (stamp, self.now, made, settled(stamp))
        return made

    def _project_rev(self, record) -> str:
        pid = str(record.get("id") or "")
        if pid:
            held = self.shared.project_revs.get(pid)
            if held is not None and held[0] is record:
                return held[1]
        rec_rev = web_sync.rev(record)
        if pid:
            with self.shared.lock:
                self.shared.project_revs[pid] = (record, rec_rev)
        return rec_rev

    def _record_rev(self, kind: str, key_field: str, record) -> str:
        ident = record.get(key_field)
        if ident is None:
            return web_sync.rev(record)
        cache_key = (kind, str(ident))
        with self.shared.lock:
            held = self.shared.record_revs.get(cache_key)
        if held is not None and held[0] is record:
            return held[1]
        rec_rev = web_sync.rev(record)
        self.shared.keep(self.shared.record_revs, cache_key, (record, rec_rev), RECORD_REVS_KEPT)
        return rec_rev

    def _handover_rev(self, topic: str, rows=None) -> str:
        if rows is None:
            answers = self.butler_answers
            rows = answers.get(topic) if answers else None
        if not rows:
            return ""
        if self._handover_revs is not None and self._handover_rows.get(topic) is rows:
            return self._handover_revs[topic]
        held = self._handover_topic_revs.get(topic)
        if held is not None:
            old_r, old_rev = held
            if old_r is rows or (len(old_r) == len(rows) and all(a is b for a, b in zip(old_r, rows))):
                return old_rev
        rev = web_sync.rev(rows)
        if len(self._handover_topic_revs) > 4096:
            self._handover_topic_revs.clear()
        self._handover_topic_revs[topic] = (rows, rev)
        return rev

    def _scope_rev(self, chat) -> str | None:
        if chat not in self.scope:
            return None
        entry = self.scope[chat]
        held = self._scope_revs.get(chat)
        if held is not None and held[0] is entry:
            return held[1]
        rev = web_sync.rev(entry)
        self._scope_revs[chat] = (entry, rev)
        return rev

    def _stores_for(self, state):
        key = str(state)
        held = self._state_stores
        if held is not None and held[0] == key:
            return held[1], held[2]
        jobs_store = directory_store(records_dir(state))
        q_store = directory_store(state / "questions")
        self._state_stores = (key, jobs_store, q_store)
        return jobs_store, q_store

    def _bound_schedules(self, topic: str, records: list, chat: str) -> list[dict]:
        """Indexed, per-look cached ``bound_schedules_of`` for ``inputs``, ``hot_inputs``, and ``topic_items``."""
        if not self.schedule_records or not topic or topic == butler_topic_id(chat):
            return []
        if self.schedule_records is not self._schedule_index_src:
            self._schedule_index_src = self.schedule_records
            self._schedule_index = index_schedules(self.schedule_records)
            self._bound_schedules_cache.clear()
        key = (chat, topic, id(records), len(records))
        cached = self._bound_schedules_cache.get(key)
        if cached is not None:
            return cached
        bound = bound_schedules_of(self.schedule_records, topic, records, chat, index=self._schedule_index)
        if len(self._bound_schedules_cache) > 4096:
            self._bound_schedules_cache.clear()
        self._bound_schedules_cache[key] = bound
        return bound

    def inputs(self, state, chat, topic, records):
        """What ``topic``'s items are built from (``topic_items``), as cheaply as it can be read: its job and question
        store stamps (no record copy or JSON rev), a stat of each file of its own the build reads (history.jsonl,
        topic.json, gist.json), and what this look read already: its board group and whether its result is unseen, the
        projects it joined and when, the collaborations it is in, the relays of its turns, its 到点回来看 and 代发 drafts,
        the look's share (``look_inputs``). A hashable tuple; None while its items change by themselves (a task not
        ended: queued, running, waiting for an answer or for 开始; a question still open): such a topic is built every
        time. Read before anything the build reads, so a change in between is a change at the next look."""
        if any(record.get("status") not in ENDED for record in records):
            return None
        if topic in self.active_subagents or topic in self.active_councils:
            return None
        jobs_store, q_store = self._stores_for(state)
        jobs_stamp = jobs_store.stamp(chat_id=chat, topic_id=topic)
        q_stamp = q_store.stamp(chat_id=chat, topic_id=topic)
        q_key = (str(state), chat, topic)
        if q_stamp[0] > 0:
            if self._closed_q_stamps.get(q_key) != q_stamp:
                questions = q_store.query(chat_id=chat, topic_id=topic, readonly=True)
                if any(row.get("status", "pending") in OPEN_QUESTIONS for _, row in questions):
                    self._closed_q_stamps.pop(q_key, None)
                    return None
                if len(self._closed_q_stamps) > 4096:
                    self._closed_q_stamps.clear()
                self._closed_q_stamps[q_key] = q_stamp
        else:
            self._closed_q_stamps.pop(q_key, None)

        files = [
            file_stamp(state / "topics" / topic / "history.jsonl"),
            file_stamp(topic_file(state, topic)),
            file_stamp(state / "topics" / topic / "codex_session_id"),
        ]
        if notes.TOPIC_KEY_RE.fullmatch(topic):
            files.append(file_stamp(notes.note_path(state, "topic", topic)))
        if self._proposals_on if self._proposals_on is not None else project_proposals.enabled():
            files.append(file_stamp(topic_gist.path(state, topic)))
        involved = tuple(sorted((cid, self._record_rev("collab", "id", record)) for cid, record in self.collab_now.items()
                                if topic in parties(record))) if topic in self.collab_topics else ()
        joined = tuple(sorted((pid, projects.joined_at(record, topic)) for pid, record in self.projects.items() if projects.joined_at(record, topic)))
        lead_project = self.leads.get(topic)
        lead_mark = None
        if lead_project is not None:
            pid = str(lead_project.get("id") or "")
            members = [t for t in lead_project.get("threads") or () if isinstance(t, str)]
            lead_mark = (
                self._project_rev(lead_project),
                file_stamp(project_lead.inbox_dir(state, pid)) if pid else None,
                tuple(self.states.get(t) for t in members),
            )
        bg_stamp = self.bg_files.get(topic)
        from covey.core import model_council as core_council, subagents as core_subagents
        sub_stamp = tuple((r.get("thread_id"), r.get("status"), r.get("file_mtime_ns"), r.get("file_size"),
                           r.get("last_activity_at"), r.get("ended_at"))
                          for r in core_subagents.list_persisted(state, topic))
        council_stamp = tuple((c.get("id"), c.get("status"), c.get("stage"), len(c.get("messages") or ()), c.get("updated_at"))
                              for c in core_council.list_councils(state, topic))
        return (
            jobs_stamp,
            len(records),
            q_stamp,
            tuple(files),
            involved,
            joined,
            lead_mark,
            tuple(self.room.relayed_at(record) for record in records),
            self.board.get(topic, "") if self.board is not None else None,
            topic in self.unseen,
            self.later.get(topic),
            (bg_stamp, int(self.now // BG_STAT_SECONDS)) if bg_stamp else None,
            tuple(
                (s["id"], s["enabled"], s["next_at"], s.get("running", False), s["rule_text"], s["title"], s.get("paused_why", ""))
                for s in self._bound_schedules(topic, records, chat)
            ) if self.schedule_records else (),
            self.drafts.get(topic),
            self._handover_rev(topic),
            self.pinned.get(topic),
            self.look_rev,
            self._scope_rev(chat),
            self.delivery_print(state, chat, topic, records),
            # What the 备用池 offers its stopped turns (web_turns.failure_of ``backup``): turned on or off, or a rule changed,
            # such a topic is built again by the next pass, not REBUILD_SECONDS on; a change of any other setting builds none.
            tuple(filter(None, (pool_rules.offer(self.pool, record) for record in records))),
            sub_stamp,
            council_stamp,
        )

    def hot_inputs(self, state, chat, topic, records):
        """What a hot topic that only waits is built from (``inputs``'s reading, and the stamps of its waiting turns' traces and
        checkpoints), a hash; None for one whose items may change by themselves or with what no stamp says: a task queued, running
        or stopping (its progress, its seconds), a waiting turn whose run has not ended (its 用时), one waiting for 开始 (its launch
        card's choices), the butler's and a lead's (they read other topics' files)."""
        if topic == butler_topic_id(chat) or topic in self.leads:
            return None
        if any(record.get("status") in RUNNING or record.get("status") == board_read.START for record in records):
            return None
        if any(record.get("status") not in ENDED and run_start(timings_of(record)) is not None
               and not isinstance(timings_of(record).get("execution_finished"), (int, float)) for record in records):
            return None  # A turn that waits with its run not ended (a question its task asks while it lives): its 用时 goes on.
        from covey.core import project_proposals, topic_gist
        from covey.core.trace_store import trace_path
        questions = [row for _, row in directory_store(state / "questions").query(chat_id=chat, topic_id=topic, readonly=True)]
        files = [
            file_stamp(state / "topics" / topic / "history.jsonl"),
            file_stamp(topic_file(state, topic)),
            file_stamp(state / "topics" / topic / "codex_session_id"),
        ]
        if notes.TOPIC_KEY_RE.fullmatch(topic):
            files.append(file_stamp(notes.note_path(state, "topic", topic)))
        if project_proposals.enabled():
            files.append(file_stamp(topic_gist.path(state, topic)))
        for record in records:
            if record.get("status") in ENDED:
                continue
            if record.get("key"):
                files.append(file_stamp(trace_path(state, str(record["key"]))))
            if record.get("checkpoint_path"):
                files.append(file_stamp(record["checkpoint_path"]))
        involved = sorted((cid, self._record_rev("collab", "id", record)) for cid, record in self.collab_now.items()
                          if topic in parties(record)) if topic in self.collab_topics else []
        joined = sorted((pid, projects.joined_at(record, topic)) for pid, record in self.projects.items() if projects.joined_at(record, topic))
        lead_project = self.leads.get(topic)
        lead_mark = None
        if lead_project is not None:
            pid = str(lead_project.get("id") or "")
            members = [t for t in lead_project.get("threads") or () if isinstance(t, str)]
            lead_mark = (
                self._project_rev(lead_project),
                file_stamp(project_lead.inbox_dir(state, pid)) if pid else None,
                tuple(self.states.get(t) for t in members),
            )
        return web_sync.rev([[self._record_rev("job", "key", record) for record in records],
                             [self._record_rev("q", "token", row) for row in questions],
                             files, involved, joined, lead_mark,
                             [self.room.relayed_at(record) for record in records],
                             self.board.get(topic, "") if self.board is not None else None, topic in self.unseen,
                             self.later.get(topic),
                             (self.bg_files.get(topic), int(self.now // BG_STAT_SECONDS)) if self.bg_files.get(topic) else None,
                             self._bound_schedules(topic, records, chat) if self.schedule_records else None,
                             self.drafts.get(topic),
                             self._handover_rev(topic),
                             self.pinned.get(topic), self.look_rev,
                             self._scope_rev(chat),
                             self.delivery_print(state, chat, topic, records)])

    def delivery_print(self, state, chat, topic, records) -> tuple | None:
        """Where the commits of ``topic``'s newest delivery are as its Looker last measured them (core/delivery_state.py), for
        ``inputs`` and ``hot_inputs``: its item is built again when they move. None for the butler, a lead, and a topic with
        no commit to follow."""
        if topic in self.leads or topic == butler_topic_id(chat):
            return None
        record, delivery = delivery_state.newest(records)
        label = self.label_of(state, topic)[0]
        key = delivery_state.topic_key(record, delivery, int(label[1:]) if label[1:].isdigit() else 0, topic)
        found = delivery_state.looker(state).stage(key) if key else None
        return tuple(sorted(found.items())) if found else None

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
        with self.shared.lock:
            if inputs is None:
                self.shared.prints.pop(topic, None)
            else:
                lead_project = self.leads.get(topic)
                horizon = (CLOSED_REBUILD_SECONDS
                           if lead_project is not None and lead_project.get("state") in CLOSED_PROJECT_STATES
                           else limit(topic))
                self.shared.prints[topic] = (inputs, tuple(((each["type"], each["key"]), each["rev"]) for each in items),
                                             min(self.due, now + horizon))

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
            paths = file_cache.paths(folder)
        except OSError:
            paths = []
        seen, mine, changed = {}, {}, []
        for path in paths:
            stamp = file_cache.stamp(path)
            if stamp is None:
                continue
            kept = self.collab_cache.get(path.stem)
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
        live_ids = set(self.collab_now)
        for stale in [cid for cid in self._collab_item_cache if cid not in live_ids]:
            del self._collab_item_cache[stale]
        out = []
        for cid, record in self.collab_now.items():
            cached = self._collab_item_cache.get(cid)
            if cached is not None and cached[0] is record:
                refs = cached[1]
                seqs = tuple((self.job_seqs.get(helper) or {}).get(job) for helper, job in refs)
                if seqs == cached[2]:
                    out.append(cached[3])
                    continue
            else:
                refs = _collab_reply_refs(record)
                seqs = tuple((self.job_seqs.get(helper) or {}).get(job) for helper, job in refs)
            item = web_sync.item("collab", cid, self.collab_data(record))
            self._collab_item_cache[cid] = (record, refs, seqs, item)
            out.append(item)
        return out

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

    def helper_rows(self, topic, turns, last, *, topic_live=True) -> list:
        """[(collaboration id, turn)]: a line of role event in the topic of a helper of each collaboration, 已协助 T3（看这次协作） (正在协助
        while an ask waits or runs, 没能协助 when none was answered), that changes nothing else of the topic. Its seq is the latest turn
        started by then and never past ``last`` (the page drops what is: data contract v12), its place under the key
        ``<topic>:collab-<id>`` where no turn of the topic has one.

        An ended collaboration never emits ``status="running"`` even if an ask record lagged behind, and a ``TOPIC_ASK``
        (交回) only marks its event row ``running`` while the helper topic itself is active (``topic_live``)."""
        out = []
        for record in self.collab_helpers.get(topic) or ():
            asks = [ask for ask in record.get("asks") or () if ask.get("to") == topic and ask.get("state") != collab.NOT_TAKEN]
            if not asks or not turns or not last:
                continue
            label = (record.get("integrator") or {}).get("label") or "汇总方"
            collab_open = record.get("state") == collab.OPEN
            pending = [ask for ask in asks if ask.get("state") in (collab.CHECKING, collab.QUEUED, collab.TAKEN)]
            live = collab_open and bool(pending)
            running = live and any(not collab.topic_ask(ask) or topic_live for ask in pending)
            helped = any(ask.get("state") in (collab.REPLIED, collab.READ) for ask in asks)
            at = float(record.get("created_at") or 0) if live else max(float(ask.get("updated_at") or 0) for ask in asks)
            before = [turn["seq"] for turn in turns if (turn.get("started_at") or 0) <= at]
            seq = min(max(before, default=min(turn["seq"] for turn in turns)), last)
            words = f"正在协助 {label}" if live else f"已协助 {label}" if helped else f"没能协助 {label}"
            out.append((str(record["id"]), {"topic_key": topic, "seq": seq, "role": "event", "event": "collab_helper", "body": f"{words}（看这次协作）",
                                            "status": "running" if running else "done", "job_id": "", "started_at": int(at),
                                            "ended_at": 0 if running else int(at), "artifacts": [],
                                            "collab": {"key": str(record["id"]), "role": "helper"}}))
        return out

    @staticmethod
    def family_live(state, chat, topics) -> tuple:
        """(which of ``topics`` has a task running or a question waiting, the ``board_marks`` of those tasks and questions): one index
        query of the running tasks, one of the chat's pending questions (not one a topic: 16 of them each look, T1083)."""
        wanted = set(topics)
        running = select_job_records(state, lambda record: record.get("topic_id") in wanted, chat_id=chat, status=frozenset(RUNNING), readonly=True)
        asking = [row for _, row in directory_store(state / "questions").query(
            lambda record: record.get("topic_id") in wanted, chat_id=chat, status="pending", readonly=True)]
        return {row.get("topic_id") for row in (*running, *asking)} & wanted, board_marks(running, asking)

    @staticmethod
    def recent(records, now) -> bool:
        return any((epoch_seconds(record.get("updated_at")) or now) >= now - TOPIC_DAYS * 86400 for record in records)

    # -- topics ---------------------------------------------------------------------------------------------------------

    def topic_items(self, state, chat, topic, records, now) -> list:
        butler = topic == butler_topic_id(chat)
        project = self.leads.get(topic)  # The record of the project this topic leads (COVEY_PROJECTS=1).
        from covey.core import model_council as core_council, subagents as core_subagents, web_ended
        raw_councils = []
        if not butler:
            try:
                raw_councils = core_council.list_councils(state, topic)
            except (OSError, ValueError):
                raw_councils = []
        if not records and not raw_councils and not ((butler or project) and self.rows(state, topic)):
            return []  # A topic with no task or council has nothing the page shows (and a name the page made up is not looked up).
        asking = sorted(directory_store(state / "questions").query(chat_id=chat, topic_id=topic, readonly=True),
                        key=lambda pair: pair[1].get("created_at") or 0)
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
                        state, topic_id=topic, now=now, grace_seconds=core_subagents.ORPHAN_GRACE_SECONDS,
                    ):
                        self.active_subagents = core_subagents.active_topic_ids(state)
                parent_sids = core_subagents.topic_session_ids(state, topic, records)
                sub_cards, sub_turns_map = core_subagents.sync_topic_subagents(state, topic, parent_sids)
            except (OSError, ValueError):  # never block topic sync
                sub_cards, sub_turns_map = [], {}
        live_cards = sum(1 for card in sub_cards if card.get("status") in core_subagents.ACTIVE_STATUSES)
        live_sub = max(live_cards, self.live_subagents(topic))
        subagents_only = (not (butler or project) and live_sub > 0
                          and not topic_has_live_job
                          and not (starts or any(board_read.asks(row) for row in questions)))
        live = next((record for record in reversed(records) if record.get("status") in LIVE), None)
        history_secs, updated, ran_count, first_started = self._record_stats(
            topic, records, exclude=live.get("job_id") if live is not None else None, need_seconds=live is not None,
        )
        live_cp = current_checkpoint(live) if live is not None else None
        progress = None
        if live is not None:  # Its running turn's progress (core/progress.py), from the record the task monitor keeps.
            progress = {**turn_progress.progress(live, now=now or time.time(), history=history_secs),
                        **checkpoint_fields(live, checkpoint=live_cp)}
            if live.get("status") == "cancel_requested":
                progress["stopping"] = True  # Asked to stop, not stopped yet; the page says 正在停… where it says 在做.
        raw_unseen = topic in self.unseen and not butler and not project
        tone = self.tone(records, latest, questions, raw_unseen, progress, starts)
        council_state = ""
        if raw_councils:
            if any(c.get("status") == "awaiting_owner" for c in raw_councils):
                council_state = "awaiting_owner"
            elif any(c.get("status") in ("running", "synthesizing") for c in raw_councils):
                council_state = "running"
            council_updated = max(
                (float(c.get("updated_at") or c.get("created_at") or 0.0) for c in raw_councils),
                default=0.0,
            )
            if council_updated > (updated or 0.0):
                updated = council_updated
        if subagents_only and tone not in ("running", "stuck", "waiting"):
            tone = "running"
        if council_state == "running" and tone not in ("running", "stuck", "waiting"):
            tone = "running"
        elif council_state == "awaiting_owner" and tone not in ("running", "stuck", "waiting"):
            tone = "waiting"
        elif raw_councils and not records and tone == "idle":
            tone = "done"
        if (not (butler or project) and topic in self.ended and not starts and live is None
                and not subagents_only and council_state not in ("running", "awaiting_owner")
                and tone in ("result", "waiting", "stopped", "done")
                and not any(row.get("status", "pending") in OPEN_QUESTIONS for row in questions)):
            newest_job = max((board_read.job_number(r) for r in records), default=0)
            if web_ended.holds(self.ended[topic], newest_job):
                tone = "cancelled"
        word = STATE_BY_TONE.get(tone, look.word("idle"))
        # A project's lead stands for its project's 有结果 (``unseen_keys``): one of its threads done and not seen, whatever the lead
        # itself is doing; the project's page marks it seen. An ordinary topic's is its own result, as its tone says.
        unseen = topic in self.unseen if project else not butler and tone == "result"
        self.states[topic] = word
        label, title = ("", BUTLER_TITLE) if butler else ("", LEAD_TITLE) if project else self.label_of(state, topic)
        data, stamp = self.kept_json(topic_file(state, topic), readonly=True)
        found = None if butler else project_of(data)  # projects.topic_project's reading of the same topic.json.
        top_level = butler or project is not None
        paused = not top_level and _question_blocks_queue(records, questions)
        active = active_live_job(records, questions, top_level=top_level)
        queued_items, queued_total = queued_jobs_of(records, active, butler=butler, paused=paused)
        tracks = tuple((slot, track) for slot, track in enumerate(butler_tracks.family_ids(chat)[1:], 1)) if butler else ()
        is_group = chat in self.scope and not (butler or project)
        is_answer_only = (not (butler or project) and isinstance(topic, str) and bool(topic)
                          and "/" not in topic and topic != ".." and data.get(agent_command.FIELD) is True)
        ctx = _TurnCtx(
            state=state, chat=chat, topic=topic, records=records, latest=latest, project=project, now=now,
            questions=questions, form=form, butler=butler, topic_data=data, topic_stamp=stamp,
            is_group=is_group, is_answer_only=is_answer_only, active=active,
            hidden=frozenset(hidden_queued_mids(records, active, butler=butler, paused=paused)), tracks=tracks,
            live_record=live, live_checkpoint=live_cp,
        )
        turn_items, count, last_seq, context = self._topic_turn_items(ctx)
        number = int(label[1:]) if label[1:].isdigit() else 0
        # Waiting for 开始, it runs with what its launch card has chosen, not the binding it was given to wait with.
        # Else its binding's Harness, workspace and model (bound_model).
        bound = bound_model(data, latest)
        choice = launch_choice(form) or {"workspace": str(data.get("workspace_name") or ""), "harness": str(data.get("harness_id") or ""),
                                         "model": bound, "model_name": model_name(bound)}
        kind = "butler" if butler else "lead" if project else "topic"
        body = {
            "number": number, "title": title, "project_key": (project["id"] if project else found.id if found else ""), "state": word,
            "workspace": choice["workspace"], "harness": choice["harness"],
            "model": choice["model"], "model_name": choice["model_name"], "updated_at": updated, "unseen": unseen,
            "kind": kind, "round": ran_count}
        body.update(self.harness_of(choice["harness"], choice["model"], data))  # v62: harness_title and actions.
        from covey.app.launch_models import provider_name
        named = provider_name(self.menu(), choice["harness"], choice["model"])
        if named:
            # A provider not the Harness's own, named as the selects name it (Antigravity · Flux · Gemini 4 Neon): ``model_name``
            # leaves the route out, so without it a topic on a gateway reads as if on the Harness's own login.
            body["provider_name"] = named
        if ran_count:
            body["started_at"] = first_started
        body.update(web_turns.topic_fields(data))  # v43: the repositories it uses and whether it started in the home.
        if context:
            body["context"] = context
        if progress is not None:
            body["progress"] = progress
        if queued_items:
            body["queued_jobs"] = queued_items
            if queued_total > len(queued_items):
                body["queued_total"] = queued_total
        if not butler or butler_on():  # Data contract v47 / v74: 会话状态 for butler, lead and ordinary topics (app/web/web_session.py).
            found_session = web_session.health(state, topic, records, butler=butler, lead=bool(project), model=choice["model"],
                                               running=live is not None, now=now or time.time())
            if found_session:
                body["session"] = found_session
        body["tone"] = tone
        board_value = self.board.get(topic, "") if (self.board is not None and not (butler or project)) else None
        if board_value is not None:
            body["board"] = board_value
        if data.get("custom_title") and not (butler or project):
            body["title_custom"] = True  # v60: the owner named it (core/topics.py set_topic_title); ``title`` is that name.
        if topic in self.pinned and not (butler or project):
            body["pinned_at"] = self.pinned[topic]  # v59: 置顶 on the page's sidebar, when (core/topic_pins.py).
        try:
            note_summary = notes.note_meta(state, "topic", topic)
        except Exception as exc:  # noqa: BLE001 - a broken note file must never block topic sync
            self.log(f"web collect topic note_meta failed topic={topic[:12]}: {type(exc).__name__}")
            note_summary = None
        if note_summary is not None:
            body["note_meta"] = note_summary  # v82: compact note summary (rev, counts, Feishu link).
        group_meta = self.group_fields(state, chat, topic) if (chat in self.scope and not (butler or project)) else {}
        if group_meta:
            body.update(group_meta)  # v61: the group it is in, who started it, what the page may do on it.
        elif not (butler or project) and self.outside_of(topic):
            # v95: a 直答话题 opened outside the owner's chats, fetched from a plugin's chat: the page may look at it and stop it.
            body["ops"] = list(web_sync.OUTSIDE_TOPIC_OPS)
            ext = data.get("external_session") if isinstance(data.get("external_session"), dict) else {}
            body["outside"] = {"title": cut(ext.get("chat_title"), 120)}
        by_member = (group_meta.get("started_by") or {}).get("by") == "member"
        body["view"] = topic_view(tone, kind=kind, board=board_value, by_member=by_member, unseen=unseen)
        # What it runs with, for 换配置 on the page (data contract v21, app/web/web_switch.py; a project's lead's too, v36); none while
        # it waits for 开始, its launch card's to choose (a switch now would bind it to what the card is about to replace), nor for a
        # permanently frozen front-desk topic.
        if not (butler or starts) and data.get("retired") != "desk":
            config = web_switch.topic_config(data, self.menu(), prefix=self._worktree_prefix)
            if config:
                body["config"] = config
        moved = worker_failover.page_status(data) if not (butler or project) else None
        if moved:
            body["worker_failover"] = moved  # 干活话题备用池: on a backup model now; the bar's 切回原模型 (docs/web.md).
        gist = self.kept_gist(state, topic) if not (butler or project) else None
        if gist:
            body["gist"] = gist
        if not (butler or project):
            # 结果收件箱的层 (core/delivery_state.py): beside ``view``, which it leaves as it is, and where its commits are.
            try:
                found_delivery = delivery_state.topic_state(delivery_state.looker(state), tone, records, number, topic)
            except Exception as exc:  # noqa: BLE001 - a record of an odd shape leaves the field out, not the topic
                found_delivery = None
                if self.log is not None:
                    self.log(f"web collect topic delivery_state failed topic={topic[:12]}: {type(exc).__name__}: {exc}")
            if found_delivery:
                body["delivery_state"] = found_delivery
        if not (butler or project):  # Data contract v34: what comes back to it at a time it set, and what waits for the owner to send.
            if not self._later_ready or topic in self.later or topic in self.drafts:
                body.update(self.later_of(state, topic, stamp))
            if not self._later_ready or topic in self.bg_files:
                bg_rows = bg_commands_of(state, topic, now=now)
                if bg_rows:
                    body["bg_commands"] = bg_rows
            if self.schedule_records:
                bound = self._bound_schedules(topic, records, chat)
                if bound:
                    body["bound_schedules"] = bound
        # The page drops this topic's turns past it (data contract v12): a turn pushed as running at count + 1 whose answer came in
        # at a lower seq (the answer's row and a stale "running" row of the same task) was never replaced,
        # so the 专项报告 counted that task's tokens twice and drew it as still running.
        body["last_seq"] = last_seq
        # When a member topic came into its project (data contract v13, core/projects.py add_member): the 专项报告 counts its turns
        # from then, as the 专项卡's token does.
        joined = projects.joined_at(self.projects.get(found.id) or {}, topic) if found is not None and project is None else None
        if joined:
            body["joined_at"] = joined
        if sub_cards:
            body["subagents"] = sub_cards
        if live_sub:
            body["subagents_live"] = live_sub
        if subagents_only:
            body["subagents_only"] = True
        if raw_councils:
            try:
                by_job = {str(r.get("job_id") or ""): r for r in records if r.get("job_id")}
                body["councils"] = [
                    core_council.web_view(c, synth_job=by_job.get(str(c.get("synth_job_id") or "")))
                    for c in raw_councils
                ]
            except (OSError, ValueError):
                pass
        out = [web_sync.item("topic", topic, body)]
        out.extend(turn_items)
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
        if not butler and self.collab_helpers.get(topic):
            topic_live = body["tone"] in ("running", "stuck", "queued", "waiting")
            helpers = self.helper_rows(topic, [it["data"] for it in turn_items], body["last_seq"], topic_live=topic_live)
            if helpers:
                self._stamp_room_meta(state, chat, topic, data, [turn for _, turn in helpers], records, butler=False,
                                      project=project, is_group=is_group, is_answer_only=is_answer_only)
            out += [web_sync.item("turn", f"{topic}:collab-{cid}", turn) for cid, turn in helpers]
        for row in questions:
            made = owner_question(state, chat, web_pairing.question(row, topic, count, body["project_key"], number, records, questions))
            if made:
                out.append(web_sync.item("question", row.get("token"), made))
        return out

    @staticmethod
    def live_subagents(topic) -> int:
        """How many @-model subagents of ``topic`` run in this Bridge (app/invited_subagents.py live_subagents)."""
        from covey.app import invited_subagents
        return invited_subagents.live_subagents(topic)

    def harness_of(self, harness, model, data) -> dict:
        """A topic item's ``harness_title`` and ``actions`` (data contract v62, app/web/web_switch.py harness_fields) for the Harness and
        model it runs its next turn with; {} when they cannot be told (the page then guesses as before v62)."""
        try:
            return web_switch.harness_fields(self.env.topics.apps, harness, model, (data or {}).get("workdir"))
        except Exception:  # noqa: BLE001 - a push never fails for it
            return {}

    def group_fields(self, state, chat, topic) -> dict:
        """A group's topic's fields (data contract v61): ``chat`` (the group's view, ``scope``, without its names) and ``started_by``
        (the owner, or a member with the name the group's record keeps; none when its first task kept no sender). Active groups omit
        ``ops`` (full control, app/web/web_ops.py chat_for); a group the bot has left limits ``ops`` to LEFT_GROUP_OPS."""
        view = self.scope[chat]
        out = {"chat": {key: view[key] for key in ("key", "space", "name", "open_url") if key in view}}
        if view.get("left"):
            out["chat"]["left"] = True
            out["ops"] = list(web_sync.LEFT_GROUP_OPS)
        found = self.starter(state, chat, topic)
        if found:
            out["started_by"] = ({"by": "owner"} if self.is_owner(found)
                                 else {"by": "member", "name": str((view.get("names") or {}).get(found) or "")})
        return out

    def spoke(self, data, row, job, topic) -> None:
        """An owner line of a group's topic that a member wrote (data contract v61): ``by`` ``member`` and ``by_name``, the name the
        group's record keeps ('' when it has none). Who wrote it is the sender its task kept (``job``, paired by its message id), else
        the line's own (older lines kept none); the owner's lines, and every line of the chat's topics, are as ``said`` made them."""
        group = self.chat_for(topic, "")
        if not group or data.get("by", "owner") != "owner":
            return
        own = job is not None and row.get("message_id") and str(job.get("message_id") or "") == str(row.get("message_id"))
        sender = str((job.get("sender_id") if own else None) or row.get("sender_id") or "")
        if sender and not self.is_owner(sender):
            data["by"] = "member"
            data["by_name"] = str((self.scope[group].get("names") or {}).get(sender) or "")

    def _stamp_room_meta(
        self, state, chat: str, topic: str, topic_data: dict, turns: list, records: list, *,
        butler: bool, project: dict | None, is_group: bool, is_answer_only: bool, tracks=(),
        intervals=None,
    ) -> None:
        """Stamp v83 room-routing metadata (``home_room``, ``turn_project_key``, ``feed_scopes``, ``room_at``,
        ``handoff_ref``) onto every collected turn, decoupling web room visibility from Feishu ``relays/``."""
        if not turns:
            return
        pure_butler = butler or is_butler_root_or_track(topic, chat)
        lead_pid = str(project.get("id") or "") if (project is not None and not pure_butler) else ""
        if not pure_butler and not lead_pid and projects.is_lead_topic(state, topic, chat):
            found_lead = projects.topic_project(state, topic)
            if found_lead is not None and found_lead.role == projects.LEAD:
                lead_pid = str(found_lead.id)
        home_room = "butler" if pure_butler else f"lead:{lead_pid}" if lead_pid else f"topic:{topic}"
        by_job_id = None
        by_mid = None
        if tracks or len(turns) > 4:
            all_records = list(records)
            for _, track_id in tracks or ():
                all_records.extend(topic_job_records(state, track_id, readonly=True))
            by_job_id = {str(rec.get("job_id") or ""): rec for rec in all_records if rec.get("job_id")}
            by_mid = {str(rec.get("message_id") or ""): rec for rec in all_records if rec.get("message_id")}
        if pure_butler or lead_pid:
            intervals = ()
        elif intervals is None:
            all_projects = list(self.projects.values()) if self.projects else (
                projects.records(state, chat, readonly=True) if projects.enabled() else []
            )
            intervals = _topic_project_intervals(topic, all_projects)
        for turn in turns:
            job = None
            jid = str(turn.get("job_id") or "")
            mid = str(turn.get("message_id") or "")
            if by_job_id is not None:
                if jid and jid in by_job_id:
                    job = by_job_id[jid]
                elif mid and mid in by_mid:
                    job = by_mid[mid]
            else:
                if jid:
                    for rec in reversed(records):
                        if str(rec.get("job_id") or "") == jid:
                            job = rec
                            break
                if job is None and mid:
                    for rec in reversed(records):
                        if str(rec.get("message_id") or "") == mid:
                            job = rec
                            break
            room_at = compute_room_at(turn)
            if pure_butler:
                tpk = ""
            elif lead_pid:
                tpk = lead_pid
            else:
                tpk = resolve_turn_project_key(float(room_at or 0), topic_data, intervals, job=job)
            turn["home_room"] = home_room
            turn["turn_project_key"] = tpk
            turn["room_at"] = room_at
            turn["feed_scopes"] = compute_feed_scopes(
                turn, home_room=home_room, turn_project_key=tpk, topic_data=topic_data,
                is_group=is_group, is_answer_only=is_answer_only,
            )
            if not turn.get("handoff_ref"):
                ref = extract_handoff_ref(job)
                if ref:
                    turn["handoff_ref"] = ref

    def put_ran_with(self, turns, records, data) -> None:
        """Each answer's ``ran_with`` (data contract v27, web_turns.ran_with) from its task's record: the page writes it under the answer."""
        by_job = {str(record.get("job_id") or ""): record for record in records if record.get("job_id")}
        menu = None
        tiers_cache: dict = {}
        for turn in turns:
            job = by_job.get(str(turn.get("job_id") or "")) if turn.get("role") == "agent" else None
            if job is None:
                continue
            menu = self.menu() if menu is None else menu
            ran = web_turns.ran_with(job, menu, data, tiers_cache=tiers_cache)
            if ran:
                turn["ran_with"] = ran

    @staticmethod
    def asked(state, chat, now, looked):
        """要你处理 now as every card counts it (core/board_read.py Asks, what the 看板 and 手上的事 say: 等你 with the butler's and
        the leads' questions and 整理专项's proposals, 停住了 with the projects a guard paused, 可能卡住), from the look just taken
        (``looked``: app/panels/pins.py PinnedTopics, its topics taken off left out); None when it cannot be read. Its ``counts`` are
        the page's numbers (data contract v34 ``asks``) and its 停住了 the topics ``board_groups`` says it of."""
        try:
            return owner_ledger.of(state, chat, now, looked, proposals=True).asks  # 等用户的账 (app/panels/owner_ledger.py).
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    @staticmethod
    def gist(state, topic):
        """The topic's 话题要点 (core/topic_gist.py) as the page shows it, COVEY_PROJECT_TIDY on: {essence, goal, involves, related,
        changed, updated_at}; None without one."""
        from covey.core import project_proposals, topic_gist

        if not project_proposals.enabled():
            return None
        return gist_view(topic_gist.read(state, topic))

    def kept_gist(self, state, topic):
        """``gist``, its gist.json read again only when its stamp moved (``kept_json``)."""
        from covey.core import project_proposals, topic_gist

        if not project_proposals.enabled() or not topic or "/" in str(topic):
            return None
        return gist_view(self.kept_json(topic_gist.path(state, topic), readonly=True)[0])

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

    def inbox_of(self, state, pid, readonly=False) -> list:
        """app/project/project_lead.py inbox_items of project ``pid`` (every receipt, oldest first), told apart by one listing of the
        inbox (core/file_cache.py stamps: each receipt's inode as its folder lists it, no stat of its own) and a receipt read again
        only when its inode moved: every writer renames a whole new one in (a lead's turn taking it, the Bridge settling it). A long
        project gathers a thousand receipts, and a stat of each on the network disk held its build (and an operation's ack, which
        builds it before, WebSync.patch_projects) for seconds. A copy of each the caller may change unless ``readonly``."""
        folder = project_lead.inbox_dir(state, pid)
        out = []
        for name, stamp in file_cache.stamps(folder).items():
            path = folder / name
            kept = self.shared.recall(self.shared.receipt_files, str(path))
            if kept is not None and kept[0] == stamp:
                item = kept[1]
            else:
                item = read_object(path)
                if item.get("id"):
                    self.shared.keep(self.shared.receipt_files, str(path), (stamp, item), RECEIPT_FILES_KEPT)
            if item.get("id"):
                out.append(item if readonly else copy.deepcopy(item))
        out.sort(key=project_lead.receipt_order)
        return out

    def project_of(self, state, pid) -> dict:
        """The record of project ``pid`` as this look read it (Collector.read_projects), else from its file."""
        found = self.projects.get(str(pid))
        return found if found is not None else projects.read_record(state, pid, readonly=True)

    def kept_json(self, path, readonly=False) -> tuple:
        """(read_object(path), its stamp), the file read again only when its stamp moved (Shared.meta, META_KEPT kept): a copy
        the caller may change unless ``readonly``. ({}, None) without the file, read not at all; one that reads as nothing is not kept."""
        stamp = file_stamp(path)
        if stamp is None:
            return {}, None
        kept = self.shared.recall(self.shared.meta, str(path))
        if kept is not None and kept[0] == stamp:
            return (kept[1], stamp) if readonly else (copy.deepcopy(kept[1]), stamp)
        data = read_object(path)
        if data:
            self.shared.keep(self.shared.meta, str(path), (stamp, data), META_KEPT)
        return (data, stamp) if readonly else (copy.deepcopy(data), stamp)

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
    def word(records, latest, questions, starts=False) -> str:
        """The topic's legacy Chinese ``state`` word, derived solely by looking up ``Collector.tone`` in ``STATE_BY_TONE``."""
        tone = Collector.tone(records, latest, questions, False, None, starts=starts)
        return STATE_BY_TONE.get(tone, look.word("idle"))

    @staticmethod
    def tone(records, latest, questions, unseen, progress, starts=False) -> str:
        """The topic's state as a core/look.py STATES key (data contract v5 ``tone``): the page colours by it, and says
        its word. May be stuck for a running turn that stopped moving, result for an ended one not seen (``unseen``)
        and done once seen, stopped for a failed one and for one stopped by anyone but the owner (core/look.py
        owner_stopped), cancelled for his own."""
        wait = waiting.waiting_on(records or ([latest] if latest is not None else ()), questions)
        if starts or wait.kind == waiting.KIND_QUESTION:
            return "waiting"
        live = next((record for record in reversed(records) if record.get("status") in LIVE), None)
        if live is None:
            live = next((record for record in reversed(records) if record.get("status") in RUNNING), None)
        if live is not None:
            return look.record_tone(live, stuck=bool((progress or {}).get("maybe_stuck")))
        if latest is not None and latest.get("status") == "continued":
            latest = next((record for record in reversed(records) if record.get("status") in KNOWN_RECORD_STATUSES), None)
        if latest is not None and board_read.set_aside(latest, questions):
            latest = {**latest, "status": "done"}
        if unasked(latest, questions):
            return "running"
        if latest is None and never_started(records):
            return "cancelled"  # Nothing ever ran and the last task was cancelled before it started: 已停止, not 空闲.
        if latest is None or latest.get("status") not in KNOWN_RECORD_STATUSES:
            return "idle"
        return look.record_tone(latest, seen=not unseen)

    def rows(self, state, topic) -> list:
        """The user and assistant lines of the topic's history, from a cache that is read again when the file changed."""
        path = state / "topics" / topic / "history.jsonl"
        stamp = file_cache.stamp(path)
        if stamp is None:
            return []
        kept = self.shared.recall(self.history, topic)
        if kept and kept[0] == stamp:
            return kept[1]
        rows = []
        for line in _history_lines(path):
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") in ("user", "assistant"):
                rows.append(row)
        self.shared.keep(self.history, topic, (stamp, rows), HISTORY_KEPT)
        return rows

    def _images_sig(self) -> tuple:
        if self.images is None:
            return (False, 0, 0, 0)
        with self.shared.lock:
            gen = self.shared.images_gen
        return (True, gen, len(self.images.ids), len(self.images.bad))

    def _record_stats(self, topic, records, *, exclude=None, need_seconds: bool = False) -> tuple[list, float, int, float | None]:
        """Cached settled-prefix aggregates of ``records``: (turn_seconds, max_updated, ran_count, first_started_at)."""
        rec_cut = 0
        for rec in records:
            if rec.get("status") not in ENDED:
                break
            rec_cut += 1
        settled = tuple(records[:rec_cut])
        tail = records[rec_cut:]
        kept = self.shared.recall(self.shared.record_stats_cache, topic) if settled else None
        if kept is not None and len(kept[0]) == rec_cut and _seq_matches(kept[0], settled):
            _, settled_secs, settled_done_jids, settled_max_upd, settled_ran, settled_first = kept
            if need_seconds and settled_secs is None:
                settled_secs = tuple(turn_progress.turn_seconds(settled))
                settled_done_jids = frozenset(str(r.get("job_id")) for r in settled if r.get("status") == "done")
                self.shared.keep(
                    self.shared.record_stats_cache,
                    topic,
                    (settled, settled_secs, settled_done_jids, settled_max_upd, settled_ran, settled_first),
                    RECORD_STATS_KEPT,
                )
        else:
            settled_secs = tuple(turn_progress.turn_seconds(settled)) if need_seconds else None
            settled_done_jids = (
                frozenset(str(r.get("job_id")) for r in settled if r.get("status") == "done")
                if need_seconds else frozenset()
            )
            settled_max_upd = max((epoch_seconds(r.get("updated_at")) or 0 for r in settled), default=0)
            settled_ran = 0
            settled_first = None
            for rec in settled:
                if not board_read.unrun(rec):
                    if settled_ran == 0:
                        settled_first = board_read.started_at(rec)
                    settled_ran += 1
            if settled:
                self.shared.keep(
                    self.shared.record_stats_cache,
                    topic,
                    (settled, settled_secs, settled_done_jids, settled_max_upd, settled_ran, settled_first),
                    RECORD_STATS_KEPT,
                )
        max_updated = max(settled_max_upd, max((epoch_seconds(r.get("updated_at")) or 0 for r in tail), default=0))
        ran_count = settled_ran
        first_started = settled_first
        for rec in tail:
            if not board_read.unrun(rec):
                if ran_count == 0:
                    first_started = board_read.started_at(rec)
                ran_count += 1
        if not need_seconds:
            secs = []
        elif (settled_secs is not None
              and not any(r.get("status") == "done" for r in tail)
              and (exclude is None or str(exclude) not in settled_done_jids)):
            secs = list(settled_secs)
        else:
            secs = turn_progress.turn_seconds(records, exclude=exclude)
        return secs, max_updated, ran_count, first_started

    def _lead_starts(self, state, project, records) -> dict:
        """Cached ``web_pairing.lead_starts`` keyed by the lead's started turns and its members' first runs and topic.json stamps."""
        pid = str(project.get("id") or "")
        threads = tuple(member for member in (project.get("threads") or ()) if isinstance(member, str))
        if not threads:
            return {}
        kept = self.shared.recall(self.shared.lead_starts_cache, pid) if pid else None
        rec_cut = 0
        for rec in records:
            if rec.get("status") not in ENDED:
                break
            rec_cut += 1
        settled = tuple(records[:rec_cut])
        if kept is not None and len(kept[0]) <= rec_cut and _seq_matches(kept[0], settled[:len(kept[0])]):
            old_n = len(kept[0])
            settled_turns_sig = kept[1] + tuple(
                (board_read.started_at(rec), job_key(rec.get("message_id"), rec.get("job_id")))
                for rec in settled[old_n:] if not board_read.unrun(rec)
            )
        else:
            settled_turns_sig = tuple(
                (board_read.started_at(rec), job_key(rec.get("message_id"), rec.get("job_id")))
                for rec in settled if not board_read.unrun(rec)
            )
        tail_turns_sig = tuple(
            (board_read.started_at(rec), job_key(rec.get("message_id"), rec.get("job_id")))
            for rec in records[rec_cut:] if not board_read.unrun(rec)
        )
        turns_sig = settled_turns_sig + tail_turns_sig
        state_str = str(state)
        if kept is not None and kept[3] == threads and kept[4] == state_str:
            thread_paths = kept[5]
        else:
            thread_paths = tuple(topic_file(state, member) for member in threads)
        came_map = {}
        member_sigs = []
        for member, path in zip(threads, thread_paths):
            at = self.first_came(state, member)
            came_map[member] = at
            member_sigs.append((member, at, file_stamp(path)))
        member_sigs_t = tuple(member_sigs)
        if kept is not None and kept[2] == turns_sig and kept[6] == member_sigs_t:
            if len(kept[0]) != rec_cut and pid:
                self.shared.keep(
                    self.shared.lead_starts_cache,
                    pid,
                    (settled, settled_turns_sig, turns_sig, threads, state_str, thread_paths, member_sigs_t, kept[7]),
                    LEAD_STARTS_KEPT,
                )
            return kept[7]
        path_by_member = dict(zip(threads, thread_paths))
        wakes = web_pairing.lead_starts(
            state, project, records,
            came=came_map.get,
            label=lambda member: self.label_of(state, member),
            topic=lambda member: self.kept_json(path_by_member.get(member) or topic_file(state, member), readonly=True)[0],
        )
        if pid:
            self.shared.keep(
                self.shared.lead_starts_cache,
                pid,
                (settled, settled_turns_sig, turns_sig, threads, state_str, thread_paths, member_sigs_t, wakes),
                LEAD_STARTS_KEPT,
            )
        return wakes

    def _tail_turn(self, ctx: _TurnCtx, total: int, job, rows, wakes) -> dict | None:
        """Build the single trailing live, failed, unstarted, or launch-wait turn after settled history entries, or None."""
        def _trigger_text_for(target_job) -> str:
            if not target_job or not rows:
                return ""
            target_mid = str(target_job.get("message_id") or "")
            for row in reversed(rows[-6:]):
                if row.get("role") != "user":
                    continue
                row_mid = str(row.get("message_id") or "")
                if target_mid and row_mid == target_mid:
                    return str(row.get("content") or "")
            last_row = rows[-1]
            if not target_mid and last_row.get("role") == "user" and not last_row.get("message_id"):
                return str(last_row.get("content") or "")
            return ""

        if job is not None:
            cp = ctx.live_checkpoint if job is ctx.live_record else None
            live_item = self.live_turn(ctx.state, ctx.topic, total + 1, job, wakes, ctx.now, butler=ctx.butler, checkpoint=cp)
            trigger = _trigger_text_for(job)
            if trigger:
                web_turns.put_source(live_item, job, trigger_text=trigger)
            self.mark_collab(live_item, job.get("message_id"))
            return live_item
        latest = ctx.latest
        if latest is not None and latest.get("status") in ("failed", "interrupted", "cancelled") and (not rows or rows[-1].get("role") == "user"):
            at = epoch_seconds(latest.get("updated_at")) or 0
            ended = {"topic_key": ctx.topic, "seq": total + 1, "role": "agent", "body": web_sync.clip(latest.get("status_message") or ""),
                     "status": "stopped" if (latest.get("status") == "cancelled" and failure.is_owner_cancel(latest)) else "failed",
                     "job_id": str(latest.get("job_id") or ""),
                     "started_at": board_read.started_at(latest), "ended_at": at, "artifacts": []}
            fail = web_turns.failure_of(latest, ctx.state)
            if fail:  # A stop the owner did not make (官方拒绝, a guard) did not succeed either (data contract v10).
                ended["failure"], ended["status"] = fail, "failed"
            self.room_fields(ctx.state, ended, latest, butler=ctx.butler, lead=ctx.project is not None)
            web_turns.put_source(ended, latest, trigger_text=_trigger_text_for(latest))
            self.mark_collab(ended, latest.get("message_id"))
            return ended
        if (ctx.records and ctx.records[-1].get("status") == "cancelled" and ctx.records[-1].get("never_started")
                and str(ctx.records[-1].get("message_id") or "") not in ctx.hidden and rows and rows[-1].get("role") == "user"):
            # The owner's last words were never run: their task waited for 开始 (or in the queue) and was cancelled. Without a
            # line for it the page drew 排队中… under them for good (launch cards closed by a stop, say).
            unstarted = ctx.records[-1]
            why = str(unstarted.get("status_message") or "").strip()
            return {"topic_key": ctx.topic, "seq": total + 1, "role": "agent", "status": "stopped",
                    "body": web_sync.clip(UNSTARTED_WORDS + (f"（{why}）" if why else "")),
                    "job_id": str(unstarted.get("job_id") or ""), "started_at": 0,
                    "ended_at": epoch_seconds(unstarted.get("updated_at")) or 0, "artifacts": []}
        if ctx.form and latest is not None and (not rows or rows[-1].get("role") == "user"):
            return self.start_turn(ctx.state, ctx.topic, total + 1, latest, ctx.form)
        return None

    def _build_settled_turns(self, ctx: _TurnCtx, wakes) -> tuple:
        """Pair and dress a topic's settled history turns; returns ``(turns, total, job, rows, meta_dict)``."""
        rows = self.rows(ctx.state, ctx.topic)
        if ctx.hidden:
            rows = [row for row in rows if str(row.get("message_id") or "") not in ctx.hidden]
        answered = web_pairing.answered(ctx.questions, ctx.records)
        entries = (
            self.lead_entries(ctx.state, ctx.topic, ctx.project, rows, ctx.records, wakes, answered, ctx.questions, topic_data=ctx.topic_data)
            if ctx.project is not None
            else self.entries(rows, ctx.records, answered, ctx.questions, topic=ctx.topic, state=ctx.state)
        )
        if (file_cache.active() is not None and ctx.latest is not None
                and ctx.latest.get("status") in ("done", "waiting_user")):
            jid = str(ctx.latest.get("job_id") or "")
            paired = (any(entry_job is ctx.latest or (jid and entry_job is not None and str(entry_job.get("job_id") or "") == jid)
                          for _, _, entry_job in entries)
                      or any(row.get("role") == "assistant" and jid and str(row.get("job_id") or "") == jid for row in rows))
            updated = epoch_seconds(ctx.latest.get("updated_at")) or 0
            if not paired and (not updated or abs((ctx.now or time.time()) - updated) <= max(file_cache.COLD_EVERY * 2, 120)):
                path = ctx.state / "topics" / ctx.topic / "history.jsonl"
                cached_stamp = file_cache.stamp(path)
                with file_cache.bypass():
                    disk_stamp = file_cache.stamp(path)
                if disk_stamp != cached_stamp:
                    file_cache.drop(path)
                    with self.shared.lock:
                        self.history.pop(ctx.topic, None)
                    rows = self.rows(ctx.state, ctx.topic)
                    if ctx.hidden:
                        rows = [row for row in rows if str(row.get("message_id") or "") not in ctx.hidden]
                    entries = (
                        self.lead_entries(ctx.state, ctx.topic, ctx.project, rows, ctx.records, wakes, answered, ctx.questions, topic_data=ctx.topic_data)
                        if ctx.project is not None
                        else self.entries(rows, ctx.records, answered, ctx.questions, topic=ctx.topic, state=ctx.state)
                    )
        # Prefer an actively running task (LIVE) over one merely queued behind it (e.g. a wake-up
        # queued while a lead turn runs), and never emit a second live_turn when this job already
        # produced an assistant turn in entries/history (running about to flip, or waiting_user
        # that already wrote its final reply alongside a question card).
        job = ctx.active
        entry_job_ids = frozenset(
            str(entry_job.get("job_id") or "") for _, _, entry_job in entries if entry_job is not None and entry_job.get("job_id")
        )
        if job is not None:
            jid = str(job.get("job_id") or "")
            if (any(entry_job is job for _, _, entry_job in entries)
                    or (jid and jid in entry_job_ids)
                    or (jid and rows and rows[-1].get("role") != "user" and str(rows[-1].get("job_id") or "") == jid)):
                job = None
        tail_job = (job if job is not None
                    else ctx.latest if (ctx.latest is not None and ctx.latest.get("status") in ("failed", "interrupted", "cancelled")
                                        and (not rows or rows[-1].get("role") == "user"))
                    else ctx.latest if (ctx.form and ctx.latest is not None and (not rows or rows[-1].get("role") == "user"))
                    else None)
        if ctx.project is None and tail_job is not None and (not entries or entries[-1][1].get("role") != "owner"):
            syn = self.synthetic_owner_entry(tail_job, ctx.topic, answered, hidden=ctx.hidden,
                                             include_topic_root=not any(d.get("role") == "owner" for _, d, _ in entries))
            if syn is not None:
                entries.append(syn)
        total = len(entries)
        self.count_unpaired(ctx.topic, entries)
        before = web_pairing.retried(ctx.records, entries)
        out = []
        seqs = {} if ctx.topic in self.collab_topics else None  # The seq of each answer turn by its task, for the evidence of a collaboration.
        if seqs is not None:
            self.job_seqs[ctx.topic] = seqs
        artifact_cache_keys = []
        tail_referenced = False
        now_val = ctx.now or time.time()
        next_due_at = math.inf
        wake_by_mid: dict[str, dict] = {}
        prev_owner_wake: tuple[str, dict] | None = None
        for seq, (at, data, entry_job) in enumerate(entries, 1):
            if seqs is not None and entry_job is not None and data.get("role") == "agent":
                seqs[str(entry_job.get("job_id") or "")] = seq
            if entry_job is not None and entry_job.get("status") not in ENDED:
                tail_referenced = True
            if data.get("role") == "owner":
                owner_wake = data.get("auto_wake")
                owner_mid = str(data.get("message_id") or "")
                if isinstance(owner_wake, dict):
                    if owner_mid:
                        wake_by_mid[owner_mid] = owner_wake
                    prev_owner_wake = (owner_mid, owner_wake)
                else:
                    prev_owner_wake = None
            if seq <= total - TURNS_KEPT:
                continue
            turn = {"topic_key": ctx.topic, "seq": seq, **data}
            self.dress(ctx.state, ctx.topic, turn, entry_job, recent=seq > total - EXTRA_TURNS, before=before, wakes=wakes,
                       butler=ctx.butler, lead=ctx.project is not None)
            if turn.get("role") == "agent":
                if turn.get("auto") and entry_job is not None:
                    job_mid = str(entry_job.get("message_id") or "")
                    matched_wake = wake_by_mid.get(job_mid) if job_mid else None
                    if matched_wake is None and prev_owner_wake is not None and (not job_mid or not prev_owner_wake[0] or prev_owner_wake[0] == job_mid):
                        matched_wake = prev_owner_wake[1]
                    if matched_wake is not None:
                        turn["auto_wake"] = dict(matched_wake)
                prev_owner_wake = None
            if entry_job is not None and turn.get("role") == "agent":
                ak = (job_key(entry_job.get("message_id"), entry_job.get("job_id")), str(entry_job.get("updated_at")))
                artifact_cache_keys.append(ak)
                hit = self.files.get(ak)
                if hit is not None and hit[1]:
                    going = any(item.get("uploading") for item in hit[1])
                    next_due_at = min(next_due_at, hit[0] + (FILES_GOING if going else FILES_SETTLED))
            if ("steps" in turn or "progress_notes" in turn) and turn.get("ended_at"):
                next_due_at = min(next_due_at, float(turn["ended_at"]) + STEPS_SECONDS)
            if self.images is not None and (turn.get("images") or (turn.get("role") == "agent" and "img:" in str(turn.get("body") or ""))):
                exp = float(turn.get("started_at") or now_val) + web_images.KEEP_DAYS * 86400
                if exp > now_val:
                    next_due_at = min(next_due_at, exp)
            out.append(turn)
        asst_row_jids = frozenset(
            str(row.get("job_id") or "") for row in rows if row.get("role") == "assistant" and row.get("job_id")
        )
        last_row_role_jid = (str(rows[-1].get("role") or ""), str(rows[-1].get("job_id") or "")) if rows else ("", "")
        meta = {
            "entry_job_ids": entry_job_ids,
            "asst_row_jids": asst_row_jids,
            "last_row_role_jid": last_row_role_jid,
            "tail_check_rows": (rows[-1],) if rows else (),
            "entries_anchors": tuple(sorted(at for at, _, _ in entries)) if ctx.tracks else (),
            "seqs": tuple(seqs.items()) if seqs is not None else (),
            "tail_referenced": tail_referenced,
            "artifact_cache_keys": tuple(artifact_cache_keys),
            "next_due_at": next_due_at,
        }
        return out, total, job, rows, meta

    def _topic_turn_items(self, ctx: _TurnCtx) -> tuple[list, int, int, dict | None]:
        """Build all ``web_sync.item('turn', ...)`` entries for ``ctx``, reusing cached dressed settled turns when unchanged."""
        wakes = self._lead_starts(ctx.state, ctx.project, ctx.records) if ctx.project is not None else {}
        history_stamp = file_stamp(ctx.state / "topics" / ctx.topic / "history.jsonl")
        now_val = ctx.now or time.time()
        rec_cut = 0
        for rec in ctx.records:
            if rec.get("status") not in ENDED:
                break
            rec_cut += 1
        settled_records = tuple(ctx.records[:rec_cut])
        tail_records = tuple(ctx.records[rec_cut:])
        tail_sig = tuple(_running_entry_sig(r) for r in tail_records)
        mem_sig = self._mem_words_sig if self._mem_words_sig is not None else _memory_words_sig(ctx.state)
        images_sig = self._images_sig()
        menu = self.menu()
        in_collab = ctx.topic in self.collab_topics
        collab_sig = (
            (True, tuple(sorted((cid, self._record_rev("collab", "id", rec)) for cid, rec in self.collab_now.items() if ctx.topic in parties(rec))))
            if in_collab else (False, ())
        )
        room_sig = (
            self.room.opened_rev if ctx.butler
            else None if ctx.project is not None
            else tuple(self.room.relayed_at(r) for r in settled_records)
        )
        if ctx.butler or ctx.project is not None:
            intervals_sig = None
        else:
            all_projects = list(self.projects.values()) if self.projects else (
                projects.records(ctx.state, ctx.chat, readonly=True) if projects.enabled() else []
            )
            intervals_sig = tuple(_topic_project_intervals(ctx.topic, all_projects))
        if ctx.project is None:
            lead_sig = None
        else:
            pid = str(ctx.project.get("id") or "")
            lead_sig = (pid, ctx.project.get("style"), _lead_report_notes_sig(ctx.project), tuple(self.member_ends(ctx.state, ctx.project)))
        receipts = self.butler_ask_receipts(ctx.state, ctx.topic)
        handover_sig = self._handover_rev(ctx.topic, receipts) if receipts else ""
        scope_sig = tuple(sorted((self.scope[ctx.chat].get("names") or {}).items())) if ctx.is_group else None
        basis = (
            ctx.chat, ctx.butler, ctx.is_group, ctx.is_answer_only, ctx.topic_stamp,
            history_stamp, ctx.hidden, self.shared.page_figures, self.shared.page_ui, self.shared.page_canvas, self.shared.page_canvas_native,
            mem_sig, images_sig, collab_sig, room_sig, intervals_sig, lead_sig, handover_sig, scope_sig,
            bool(ctx.form),
            str(ctx.latest.get("status") or "") if ctx.latest is not None else "",
            str(ctx.latest.get("job_id") or "") if ctx.latest is not None else "",
        )
        cached = self.shared.recall(self.shared.settled_turns, ctx.topic)
        hit = (
            cached is not None
            and cached.basis == basis
            and cached.menu_ref is menu
            and (cached.wakes is wakes or cached.wakes == wakes)
            and cached.built_at <= now_val < cached.due_at
            and len(settled_records) == len(cached.settled_records)
            and _seq_matches(cached.settled_records, settled_records)
            and (
                (len(tail_records) == len(cached.tail_records_exact) and _seq_matches(cached.tail_records_exact, tail_records))
                if cached.tail_records_exact is not None
                else cached.tail_records_sig == tail_sig
            )
            and len(ctx.questions) == len(cached.questions)
            and _seq_matches(cached.questions, ctx.questions)
            and all(ak in self.files for ak in cached.artifact_cache_keys)
        )
        if hit and file_cache.active() is not None and ctx.latest is not None and ctx.latest.get("status") in ("done", "waiting_user"):
            latest_jid = str(ctx.latest.get("job_id") or "")
            if not (latest_jid and (latest_jid in cached.entry_job_ids or latest_jid in cached.asst_row_jids)):
                hit = False
        if hit:
            self.due = min(self.due, cached.files_due)
            if in_collab:
                self.job_seqs[ctx.topic] = dict(cached.job_seqs)
            job = ctx.active
            if job is not None:
                jid = str(job.get("job_id") or "")
                if jid and (jid in cached.entry_job_ids or (cached.last_row_role_jid[0] != "user" and cached.last_row_role_jid[1] == jid)):
                    job = None
            extra_turns = []
            tail = self._tail_turn(ctx, cached.total, job, cached.tail_check_rows, wakes)
            if tail is not None:
                extra_turns.append(tail)
            if ctx.tracks:
                extra_turns += self.track_turns(ctx.state, ctx.topic, ctx.tracks, list(cached.entries_anchors))
            if extra_turns:
                extra_turns = [owner_turn(ctx.state, ctx.chat, turn) for turn in extra_turns]
                self.put_ran_with(extra_turns, ctx.records, ctx.topic_data)
                self._stamp_room_meta(
                    ctx.state, ctx.chat, ctx.topic, ctx.topic_data, extra_turns, ctx.records,
                    butler=ctx.butler, project=ctx.project, is_group=ctx.is_group,
                    is_answer_only=ctx.is_answer_only, tracks=ctx.tracks, intervals=intervals_sig,
                )
                extra_turns = _dedup_running_turns(extra_turns)
            extra_items = [
                web_sync.item("turn", f"{ctx.topic}:t{turn['track']}-{turn['track_seq']}" if turn.get("track") else f"{ctx.topic}:{turn['seq']}", turn)
                for turn in extra_turns
            ]
            context = next((turn["context"] for turn in reversed(extra_turns) if turn.get("context")), None) or cached.context
            last_seq = max(cached.last_seq, max((turn["seq"] for turn in extra_turns), default=0))
            return [*cached.turn_items, *extra_items], cached.total, last_seq, context

        prev_due = self.due
        self.due = math.inf
        settled_turns, total, job, rows, meta = self._build_settled_turns(ctx, wakes)
        settled_files_due = self.due
        self.due = min(prev_due, settled_files_due)
        settled_turns = [owner_turn(ctx.state, ctx.chat, turn) for turn in settled_turns]
        self.put_ran_with(settled_turns, ctx.records, ctx.topic_data)
        self._stamp_room_meta(
            ctx.state, ctx.chat, ctx.topic, ctx.topic_data, settled_turns, ctx.records,
            butler=ctx.butler, project=ctx.project, is_group=ctx.is_group,
            is_answer_only=ctx.is_answer_only, tracks=ctx.tracks, intervals=intervals_sig,
        )
        has_running_settled = any(turn.get("role") != "event" and turn.get("status") == "running" for turn in settled_turns)
        settled_items = tuple(
            web_sync.item("turn", f"{ctx.topic}:{turn['seq']}", turn)
            for turn in settled_turns
        )
        settled_context = next((turn["context"] for turn in reversed(settled_turns) if turn.get("context")), None)
        settled_last_seq = max((turn["seq"] for turn in settled_turns), default=0)
        if not has_running_settled:
            snapshot = _SettledTurns(
                basis=basis,
                settled_records=settled_records,
                tail_records_sig=tail_sig,
                tail_records_exact=tail_records if meta["tail_referenced"] else None,
                questions=tuple(ctx.questions),
                wakes=wakes,
                menu_ref=menu,
                turn_items=settled_items,
                total=total,
                last_seq=settled_last_seq,
                context=settled_context,
                job_seqs=meta["seqs"],
                entry_job_ids=meta["entry_job_ids"],
                asst_row_jids=meta["asst_row_jids"],
                last_row_role_jid=meta["last_row_role_jid"],
                tail_check_rows=meta["tail_check_rows"],
                entries_anchors=meta["entries_anchors"],
                artifact_cache_keys=meta["artifact_cache_keys"],
                files_due=settled_files_due,
                due_at=min(settled_files_due, meta["next_due_at"]),
                built_at=now_val,
            )
            self.shared.keep(self.shared.settled_turns, ctx.topic, snapshot, SETTLED_TURNS_KEPT)
        extra_turns = []
        tail = self._tail_turn(ctx, total, job, rows, wakes)
        if tail is not None:
            extra_turns.append(tail)
        if ctx.tracks:
            extra_turns += self.track_turns(ctx.state, ctx.topic, ctx.tracks, list(meta["entries_anchors"]))
        if extra_turns:
            extra_turns = [owner_turn(ctx.state, ctx.chat, turn) for turn in extra_turns]
            self.put_ran_with(extra_turns, ctx.records, ctx.topic_data)
            self._stamp_room_meta(
                ctx.state, ctx.chat, ctx.topic, ctx.topic_data, extra_turns, ctx.records,
                butler=ctx.butler, project=ctx.project, is_group=ctx.is_group,
                is_answer_only=ctx.is_answer_only, tracks=ctx.tracks, intervals=intervals_sig,
            )
        if has_running_settled:
            merged = _dedup_running_turns([*settled_turns, *extra_turns])
            all_items = [
                web_sync.item("turn", f"{ctx.topic}:t{turn['track']}-{turn['track_seq']}" if turn.get("track") else f"{ctx.topic}:{turn['seq']}", turn)
                for turn in merged
            ]
            context = next((turn["context"] for turn in reversed(merged) if turn.get("context")), None)
            last_seq = max((turn["seq"] for turn in merged), default=0)
            return all_items, total, last_seq, context
        if extra_turns:
            extra_turns = _dedup_running_turns(extra_turns)
        extra_items = [
            web_sync.item("turn", f"{ctx.topic}:t{turn['track']}-{turn['track_seq']}" if turn.get("track") else f"{ctx.topic}:{turn['seq']}", turn)
            for turn in extra_turns
        ]
        context = next((turn["context"] for turn in reversed(extra_turns) if turn.get("context")), None) or settled_context
        last_seq = max(settled_last_seq, max((turn["seq"] for turn in extra_turns), default=0))
        return [*settled_items, *extra_items], total, last_seq, context

    def turns(self, state, topic, records, latest, word, project=None, now=0.0, questions=(), form=None, butler=False, tracks=()) -> tuple:
        """([turn data with seq], number of turns in the history) for ``topic``: the newest TURNS_KEPT, and one more for the task that runs
        (its progress notes as the body), waits (for an answer, or for 开始 on the launch card ``form``: ``start_turn``) or ended without an
        answer. The newest EXTRA_TURNS answers of a task also carry its process, plan and figures (core web_turns.py). A project's lead
        (``project``, its record) has its own reading: ``lead_turns``."""
        top_level = butler or project is not None
        paused = not top_level and _question_blocks_queue(records, questions)
        active = active_live_job(records, questions, top_level=top_level)
        hidden = frozenset(hidden_queued_mids(records, active, butler=butler, paused=paused))
        ctx = _TurnCtx(
            state=state, chat="", topic=topic, records=records, latest=latest, project=project, now=now,
            questions=list(questions), form=form or {}, butler=butler, topic_data={}, topic_stamp=None,
            is_group=False, is_answer_only=False, active=active, hidden=hidden, tracks=tuple(tracks),
        )
        wakes = self._lead_starts(state, project, records) if project is not None else {}
        out, total, job, rows, meta = self._build_settled_turns(ctx, wakes)
        tail = self._tail_turn(ctx, total, job, rows, wakes)
        if tail is not None:
            out.append(tail)
        if tracks:
            out += self.track_turns(state, topic, tracks, list(meta["entries_anchors"]))
        return _dedup_running_turns(out), total

    def track_turns(self, state, topic, tracks, anchors) -> list:
        """The history lines of the butler's other tracks (core/butler_tracks.py: ``tracks`` is [(slot, topic id)] of slots 1..SLOTS) as
        lines of the butler's own conversation ``topic``, so the page shows the owner's words and the butler's answers of every track in one
        line of time, the butler speaking. Line n of slot k is the item ``<topic>:t<k>-<n>`` (``track``, ``track_seq``; fixed, as the
        tracks' histories only grow), its seq the number of the butler's own lines no later than it (``anchors``, their times sorted):
        never past the butler's ``last_seq``, so the page's drop of stale turns leaves it. The newest TURNS_KEPT of each track, the whole
        process of its newest EXTRA_TURNS, as for the butler's own. A track's task still running shows once its answer is written."""
        out = []
        for slot, track in tracks:
            records = sorted(topic_job_records(state, track, readonly=True), key=board_read.job_number)
            rows = self.rows(state, track)
            if not records and not rows:
                continue
            entries = self.entries(rows, records, topic=topic, state=state, receipts=False)
            total = len(entries)
            before = web_pairing.retried(records, entries)
            for n, (at, data, entry_job) in enumerate(entries, 1):
                if n <= total - TURNS_KEPT:
                    continue
                turn = {"topic_key": topic, "seq": max(1, bisect.bisect_right(anchors, at)), **data, "track": slot, "track_seq": n}
                self.dress(state, topic, turn, entry_job, recent=n > total - EXTRA_TURNS, before=before, wakes={}, butler=True)
                out.append(turn)
        return out

    def dress(self, state, topic, turn, entry_job, *, recent, before, wakes, butler=False, lead=False) -> None:
        """Put on ``turn`` (one line of ``entries``, its data already in it) what its task ``entry_job`` tells the page: the answer's task,
        images and 产物, the process and figures (the whole process only when ``recent``: one of the newest EXTRA_TURNS), the memory notes,
        why it did not succeed, the estimate, what a lead's wake-up started (``wakes``), the butler's and a lead's room fields and what
        started it. ``before``: web_pairing.retried's, the earlier tries of each task. Every line of a topic is dressed the same way, the
        butler's other tracks' too (``track_turns``)."""
        cp = None
        expired = steps_expired(turn, self.now)
        if entry_job is not None and turn.get("role") == "agent" and recent and entry_job.get("checkpoint_path") and entry_job.get("status") not in NOT_ENDED:
            jk = (job_key(entry_job.get("message_id"), entry_job.get("job_id")), str(entry_job.get("updated_at")))
            with self.shared.lock:
                need_files = jk not in self.files
                need_extra = jk not in self.extra and (not expired or (*jk, "nosteps") not in self.extra)
            if need_files and need_extra:
                cp = web_turns._checkpoint(entry_job)
        if entry_job is not None and turn.get("role") == "agent":
            turn["job_id"] = str(entry_job.get("job_id") or "")
            web_pairing.put_images(turn, self.images.shown(entry_job, topic, turn.get("started_at"), self.now) if self.images else [])
            files = self.artifacts(state, entry_job, checkpoint=cp)
            if files:
                turn["artifacts"] = files
        if entry_job is not None:
            extra = self.ended_extras(state, entry_job, include_steps=not expired, checkpoint=cp) if recent else self.ended_figures(state, entry_job)
            if ("steps" in extra or "progress_notes" in extra) and expired:
                extra = {key: value for key, value in extra.items() if key not in ("steps", "total_steps", "progress_notes")}  # Not the cached dict: others read it.
            turn.update(extra)
            self.fold_usage(state, turn, before.get(id(entry_job)) or ())
            # The memory notes are written after the turn has ended (app/memory/memory_collect.py), maybe within the same
            # second as its end: read them from the record every time, not from the cache.
            notes = web_turns.notes_of(entry_job)
            if notes:
                turn["notes"] = notes
            else:
                turn.pop("notes", None)
        if entry_job is not None:
            # Why it did not succeed and what next, with what the page's buttons do (web_turns.failure_of). Not of a task
            # still running: its answer line is written once its result has gone out and before its record says so
            # (app/turns/worker.py deliver), and a look in between read it as 没发出去.
            fail = web_turns.failure_of(entry_job, state) if entry_job.get("status") not in RUNNING else None
            if fail:
                turn["failure"] = fail
                if turn.get("role") == "agent":
                    # The line the history has is the stop's own words (or an answer that never went out), not an answer
                    # (data contract v10): an 官方拒绝 is no finished turn with the stop message as its conclusion.
                    turn["status"] = "failed"
            else:
                turn.pop("failure", None)
                if turn.get("role") == "agent" and entry_job.get("status") == "cancelled":
                    # Only owner-cancelled turns read stopped; stops by members, leads, guards or unknown sources stay failed.
                    turn["status"] = "stopped" if failure.is_owner_cancel(entry_job) else "failed"
        if entry_job is not None:
            estimate_of(entry_job, turn)
        if entry_job is not None and wakes.get(job_key(entry_job.get("message_id"), entry_job.get("job_id"))):
            turn["started_topics"] = wakes[job_key(entry_job.get("message_id"), entry_job.get("job_id"))]
        if entry_job is not None and turn.get("role") == "agent":
            self.room_fields(state, turn, entry_job, butler=butler, lead=lead)
            web_turns.put_source(turn, entry_job)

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

    @staticmethod
    def _attach_owner_source_op(data, row, job, *, own: bool, asked=None) -> None:
        """Expose structured ``source_op`` (and ``web-<op_id>`` ``message_id``) on web-originated owner turns,
        including web answers paired via question records or continuation jobs."""
        raw = str(row.get("source_op") or "").strip()
        if not raw and own and job is not None:
            raw = str(job.get("source_op") or "").strip()
        if not raw:
            mid = str(row.get("message_id") or "").strip()
            if mid.startswith(web_sync.PREFIX):
                raw = mid[len(web_sync.PREFIX):].strip()
        if not raw and isinstance(asked, dict):
            answer_event = str(asked.get("answer_event") or "").strip()
            if answer_event.startswith(web_sync.PREFIX):
                raw = answer_event[len(web_sync.PREFIX):].strip()
        if not raw and job is not None and turn_source.kind(job) == turn_source.ANSWER and isinstance(asked, dict):
            # Only the line that answers the question this continuation carries on: the same job can ask another question
            # (answered in Feishu, or by its lead) whose line pairs to it too, and must not take the web answer's op.
            origin = turn_source.origin(job)
            origin_mid = str(origin.get("message_id") or "").strip()
            token = str(asked.get("token") or "")
            if origin_mid.startswith(web_sync.PREFIX) and token and str(origin.get("question") or "") == token:
                raw = origin_mid[len(web_sync.PREFIX):].strip()
        if not raw:
            return
        data["source_op"] = raw
        if not data.get("message_id"):
            data["message_id"] = web_sync.PREFIX + raw

    def _owner_entry(self, row, job, asked, topic, at, by_message, answered, *, include_topic_root: bool = False) -> tuple:
        row = self.owner_row(row, topic, at, job)
        body = row["display_content"] if row.get("display_content") else row.get("content")
        data = {"role": "owner", "body": web_sync.clip(body), "status": "done", "job_id": "",
                "started_at": at, "ended_at": at, "artifacts": []}
        mid = str(row.get("message_id") or "")
        own = job is not None and bool(mid) and str(job.get("message_id") or "") == mid
        self._attach_owner_source_op(data, row, job, own=own, asked=asked)
        owner_ref = extract_handoff_ref(job if own else None, row)
        if owner_ref:
            data["handoff_ref"] = owner_ref
        prompt = str(job.get("prompt_text") or "") if own else ""
        self.said(data, row, asked, prompt=prompt, include_topic_root=include_topic_root, job=job if own else None)
        web_turns.put_source(data, job if own else None, mid)
        self.spoke(data, row, job, topic)
        web_pairing.put_images(data, row.get("images"))
        origin_mid = (
            str(row.get("origin_message_id") or "")
            or (str(turn_source.origin(job).get("message_id") or "") if own else "")
            or (self.origins.origin_message_id(mid) if mid.startswith(web_said.HANDED) and self.origins is not None else "")
        )
        self.merge_edit(data, mid, by_message, origin_message_id=origin_mid)
        self.mark_collab(data, mid, prompt=True)
        web_pairing.put_answers(data, answered, job, True)
        return at, data, None

    def synthetic_owner_entry(self, job, topic, answered=None, *, hidden=(), seen_mids=(), seen_jobs=(),
                              include_topic_root: bool = False):
        """Build an owner turn from a job record's ``user_text`` when history.jsonl has no user line for that round."""
        if job is None or board_read.unrun(job) or job.get("retry_of"):
            return None
        mid = str(job.get("message_id") or "")
        jid = str(job.get("job_id") or "")
        text = str(job.get("user_text") or "")
        if not text.strip() or (mid and (mid in hidden or mid in seen_mids or projects.is_wake(mid))) or (jid and jid in seen_jobs):
            return None
        at = int(web_pairing.moment(job.get("created_at")) or board_read.started_at(job) or 0)
        syn_row = {"role": "user", "content": text, "message_id": mid, "time": job.get("created_at") or "",
                   **({"sender_id": job["sender_id"]} if job.get("sender_id") else {})}
        return self._owner_entry(syn_row, job, None, topic, at, {}, answered, include_topic_root=include_topic_root)

    def entries(self, rows, records, answered=None, questions=(), topic="", state=None, receipts=True) -> list:
        """[(time, turn data, job record or None)] of a topic's history lines; the job only on an assistant line. ``answered``
        (``answered``): the turns that answered a question card get its ``answers``. An owner line says who said it and
        what the page shows of it (``said``). With ``receipts`` the topic's handover receipts (``butler_ask_entries``) go in too:
        not for the butler's other tracks, whose lines join the butler's own (``track_turns``)."""
        out, by_message = [], {}
        seen_mids, seen_jobs = set(), set()
        seen_owner = False
        prev_was_user = False
        for row, job, asked in web_pairing.order_queued_users(web_pairing.pair(rows, records, questions)):
            at = epoch_seconds(row.get("time")) or 0
            owner = row.get("role") == "user"
            if owner:
                mid = str(row.get("message_id") or "")
                if mid:
                    seen_mids.add(mid)
                if job is not None and job.get("job_id"):
                    seen_jobs.add(str(job.get("job_id")))
                out.append(self._owner_entry(row, job, asked, topic, at, by_message, answered,
                                             include_topic_root=not seen_owner))
                seen_owner = True
                prev_was_user = True
                continue
            if not prev_was_user and job is not None:
                syn = self.synthetic_owner_entry(job, topic, answered, seen_mids=seen_mids, seen_jobs=seen_jobs,
                                                 include_topic_root=not seen_owner)
                if syn is not None:
                    if job.get("message_id"):
                        seen_mids.add(str(job.get("message_id")))
                    if job.get("job_id"):
                        seen_jobs.add(str(job.get("job_id")))
                    out.append(syn)
                    seen_owner = True
            prev_was_user = False
            data = self.agent_entry(row, topic, at)
            if job is not None:
                self.mark_collab(data, job.get("message_id"))
            web_pairing.put_answers(data, answered, job, False)
            out.append((at, data, job))
        base = state if state is not None else getattr(self.env, "state_dir", None)
        if topic and base and receipts:
            extra = self.butler_ask_entries(base, topic)
            if extra:
                out.extend(extra)
                out.sort(key=lambda entry: entry[0])
        return out

    @staticmethod
    def merge_edit(data, message_id, by_message, origin_message_id: str = "") -> None:
        """The owner's edit of a message sent into the running task as a line of its own (app/steer/source_watch.py, message id
        ``edit-<message id>-<stamp>``) goes onto the line of the message it edits: that one shows the edited text, marked edited
        (its ``body`` stays the original), and the edit's own line is ``merged`` (the page leaves it out). Handed-on rows also
        register their ``origin_message_id`` so downstream edits merge onto the relayed turn and inherit its ``via``/``by``."""
        if message_id.startswith(EDIT_PREFIX) and data.get("edited"):
            first = by_message.get(message_id[len(EDIT_PREFIX):].rsplit("-", 1)[0])
            if first is not None:
                first["display"], first["edited"] = data["display"], True
                if data.get("quote"):
                    first["quote"] = data["quote"]
                if first.get("via") and not data.get("via"):
                    data["via"] = first["via"]
                if first.get("by") in ("butler", "lead") and data.get("by", "owner") == "owner":
                    data["by"] = first["by"]
                data["merged"] = True
                return
        if message_id:
            by_message[message_id] = data
        if origin_message_id:
            by_message[origin_message_id] = data

    def agent_entry(self, row, topic, at) -> dict:
        """An agent's history line ``row`` as the page's turn: its words with figures and ui blocks as the page draws them, its
        canvases, and the polished reply Feishu got beside them when one went out (``plain_body``, data contract v97: the line
        itself keeps the reply as written, app/turns/turn_delivery.py)."""
        fig_text, canvases = _resolve_figures(self.shared, self.images, self.now, row.get("content"), topic, at)
        data = {"role": "agent", "body": web_sync.clip(self.ui_words(fig_text)), "status": "done", "job_id": "",
                "started_at": at, "ended_at": at, "artifacts": []}
        if canvases:
            data["canvases"] = canvases
        if row.get("plain_body"):
            plain, _ = _resolve_figures(self.shared, self.images, self.now, row["plain_body"], topic, at)
            data["plain_body"] = web_sync.clip(self.ui_words(plain))
        return data

    def ui_words(self, text) -> str:
        """An agent's words ``text`` as the page draws its ui blocks (core/rich_md.py ui, data contract UI_FROM): as they
        are for a page that draws them and whose cut (web_sync.clip) halves none; else each as its words (its title, summary
        and metrics at their defaults), for an older page with a line that it can be used on Feishu."""
        text = str(text or "")
        found = [block for block in rich_md.blocks(text) if block.kind == rich_md.UI] if "ui" in text.lower() else []
        if not found or (self.shared.page_ui and len(text.encode()) <= web_sync.BODY_BYTES):
            return text
        for block in found:
            words = rich_md.ui_markdown(block)
            text = text.replace(block.source, words if self.shared.page_ui else f"{words}\n\n{UI_ON_FEISHU}", 1)
        return text

    def owner_row(self, row, topic, at, job=None) -> dict:
        """The owner's history line ``row`` as the page gets it: its words without local paths (web_images.scrub: the attachment
        block becomes its "附件：…" line) and, under ``images``, the refs of the images it came with (data contract v19). A line the
        butler or a lead handed on keeps only the owner's words and their "附件：…" line; its images are listed in the prompt of the
        task it started (``job``, paired by its message id), under "收到的附件", and so are those of a merged forward or of the
        message it quotes ("[图片: …]" lines)."""
        content = str(row.get("content") or "")
        own = job is not None and row.get("message_id") and str(job.get("message_id") or "") == str(row.get("message_id"))
        prompt = str(job.get("prompt_text") or "") if own else ""
        first_prompt = strip_topic_root(prompt.split(MERGED, 1)[0]) if prompt else ""
        has_inline_media = "/" + web_images.MEDIA + "/" in content
        can_fallback = own and not has_inline_media and ("附件：" in content or "图片: /" in first_prompt)
        images: list = []
        dropped = 0
        if self.images is not None:
            images, dropped = self.images.sent_with_dropped(content, topic, at, self.now)
            if not images and not dropped and can_fallback:
                images, dropped = self.images.sent_with_dropped(web_images.listed(first_prompt), topic, at, self.now)
        else:
            from covey.feishu.message_parts import is_card_fallback_image_file
            source = content if has_inline_media else (web_images.listed(first_prompt) if can_fallback else "")
            if source:
                dropped = sum(1 for path in web_images.media_paths(source, self.state) if is_card_fallback_image_file(path))
        clean = {**row, "content": web_images.clean_card_fallback(web_images.scrub(content), dropped)}
        if row.get("display_content"):
            clean["display_content"] = web_images.clean_card_fallback(web_images.scrub(row["display_content"]), dropped)
        clean["images"] = images
        return clean

    def said(self, data, row, asked, *, prompt: str = "", include_topic_root: bool = False, job=None) -> None:
        """``data`` (an owner line's turn) takes web_said's fields (data contract v11): ``by`` always, ``display`` clipped as the
        body is; the answers of the question record ``asked`` when it has them (``put_answers`` may put them again)."""
        found = web_said.said(row, asked, self.origins, prompt=prompt, include_topic_root=include_topic_root, job=job)
        if found.get("display"):
            found["display"] = web_sync.clip(found["display"])
        if asked is not None and web_pairing.answer_rows(asked):
            found["answers"] = web_pairing.answer_rows(asked)
        data.update(found)

    # -- a project's lead ---------------------------------------------------------------------------------------------------

    def _build_lead_rows(self, state, topic, paired_ordered, wakes, answered, reported, *, floor=0.0, shown=None, cut_at=None) -> tuple:
        """Assemble lead history entries from an already-paired, queue-ordered sequence.

        When ``cut_at`` is given, captures ``(entry_count, floor, frozenset(shown), frozenset(by_message))`` immediately after
        processing index ``cut_at - 1`` so the caller can snapshot a settled prefix without re-running the loop."""
        out: list = []
        by_message: dict = {}
        shown = set() if shown is None else shown
        waking, woke = False, ""
        snap = None
        for idx, (row, job, asked) in enumerate(paired_ordered):
            at = epoch_seconds(row.get("time")) or 0
            if row.get("role") == "user":
                waking = projects.is_wake(row.get("message_id"))
                woke = str(row.get("content") or "") if waking else ""
                if not waking:
                    timings = timings_of(job) if job is not None else {}
                    started = next((timings[stage] for stage in ("backend_requested", "backend_started", "dispatched") if stage in timings), None)
                    if started is not None and started > at:
                        at = started - 0.001
                    if at < floor:
                        at = floor
                    floor = max(floor, at)
                    row = self.owner_row(row, topic, at, job)
                    body = row["display_content"] if row.get("display_content") else row.get("content")
                    data = {"role": "owner", "body": web_sync.clip(body), "status": "done",
                            "job_id": "", "started_at": at, "ended_at": at, "artifacts": []}
                    mid = str(row.get("message_id") or "")
                    own = job is not None and bool(mid) and str(job.get("message_id") or "") == mid
                    self._attach_owner_source_op(data, row, job, own=own, asked=asked)
                    owner_ref = extract_handoff_ref(job if own else None, row)
                    if owner_ref:
                        data["handoff_ref"] = owner_ref
                    self.said(data, row, asked, prompt=str(job.get("prompt_text") or "") if own else "",
                              job=job if own else None)
                    # Only the butler's project_send writes main-* rows to a lead, so keep via=butler even after opened records age out.
                    if mid.startswith(web_said.HANDED) and data.get("by", "owner") == "owner" and not data.get("via"):
                        data["via"] = "butler"
                    web_turns.put_source(data, job if own else None, mid)
                    web_pairing.put_images(data, row.get("images"))
                    origin_mid = (
                        str(row.get("origin_message_id") or "")
                        or (str(turn_source.origin(job).get("message_id") or "") if own else "")
                        or (self.origins.origin_message_id(mid) if mid.startswith(web_said.HANDED) and self.origins is not None else "")
                    )
                    self.merge_edit(data, mid, by_message, origin_message_id=origin_mid)
                    web_pairing.put_answers(data, answered, job, True)
                    self.mark_collab(data, mid, prompt=True)
                    out.append((at, data, None))
                if cut_at is not None and idx + 1 == cut_at:
                    snap = (len(out), floor, frozenset(shown), frozenset(by_message))
                continue
            key = job_key(job.get("message_id"), job.get("job_id")) if job is not None else ""
            has_report, is_deduped = reported(key) if key else (False, False)
            if waking and (job is None or projects.woken(job) and not has_report):
                waking = False
                started = (wakes.get(key) or []) if key else []
                if key:
                    shown.add(key)  # What it started rides on its line, not a line of its own.
                if at < floor:
                    at = floor
                floor = max(floor, at)
                out.append((at, wake_entry(woke, str(row.get("content") or ""), at, started), None))
                if cut_at is not None and idx + 1 == cut_at:
                    snap = (len(out), floor, frozenset(shown), frozenset(by_message))
                continue
            waking = False
            if key:
                shown.add(key)
            if at < floor:
                at = floor
            floor = max(floor, at)
            data = self.agent_entry(row, topic, at)
            if is_deduped:
                data["feishu_deduped"] = True
            web_pairing.put_answers(data, answered, job, False)
            if job is not None:
                self.mark_collab(data, job.get("message_id"))
            out.append((at, data, job))
            if cut_at is not None and idx + 1 == cut_at:
                snap = (len(out), floor, frozenset(shown), frozenset(by_message))
        return out, floor, shown, snap

    def _build_lead_prefix(self, state, project, slice_data, wakes, answered, reported, base: _LeadPrefix | None = None) -> _LeadPrefix:
        """Build or extend a ``_LeadPrefix`` over a newly settled slice of rows/records/questions."""
        s_rows, s_paired, s_entries, s_records, s_questions, floor, shown, by_message_keys = slice_data
        pid = str(project.get("id") or "")
        user_mids = set(base.prefix_user_mids) if base else set()
        asst_jids = set(base.prefix_asst_jids) if base else set()
        asst_keys = set(base.prefix_asst_keys) if base else set()
        wake_keys = list(base.prefix_wake_keys) if base else []
        wake_vals = list(base.prefix_wake_values) if base else []
        wake_seen = set(wake_keys)
        collab_mids = list(base.prefix_collab_mids) if base else []
        collab_vals = list(base.prefix_collab_values) if base else []
        collab_seen = set(collab_mids)
        has_unpaired = base.has_unpaired_asst if base else False
        max_unpaired_at = base.max_unpaired_asst_at if base else 0.0
        max_user_key = base.max_prefix_user_key if base else None
        has_media = base.has_media_or_figures if base else False
        img_expire = base.images_expire_at if base else math.inf
        has_handed = base.has_handed if base else False
        now_val = self.now or time.time()
        used_rec_ids = set()
        taken_tokens = set()
        waking = False
        for row, job, asked in s_paired:
            if row.get("role") == "user":
                mid = str(row.get("message_id") or "")
                waking = projects.is_wake(mid)
                if mid:
                    user_mids.add(mid)
                    if mid.startswith(web_said.HANDED):
                        has_handed = True
                    if REPLY_MESSAGE.fullmatch(mid) and mid not in collab_seen:
                        collab_seen.add(mid)
                        collab_mids.append(mid)
                        collab_vals.append(self.collab_of(mid))
                if asked is not None and asked.get("token"):
                    taken_tokens.add(str(asked.get("token")))
                jid = web_pairing._job_id_of(job)
                if jid > 0:
                    began = web_pairing._exec_start(job)
                    if began is not None:
                        ukey = (began, jid)
                        if max_user_key is None or ukey > max_user_key:
                            max_user_key = ukey
                if not waking and _row_has_media_or_figure(row, job):
                    has_media = True
                    at = epoch_seconds(row.get("time")) or 0
                    if at > 0 and at + web_images.KEEP_DAYS * 86400 > now_val:
                        img_expire = min(img_expire, at + web_images.KEEP_DAYS * 86400)
                continue
            rjid = str(row.get("job_id") or "")
            if rjid:
                asst_jids.add(rjid)
            if job is not None:
                used_rec_ids.add(id(job))
                jkey = job_key(job.get("message_id"), job.get("job_id"))
                if jkey:
                    asst_keys.add(jkey)
                    if waking and projects.woken(job) and not reported(jkey)[0] and jkey not in wake_seen:
                        wake_seen.add(jkey)
                        wake_keys.append(jkey)
                        wake_vals.append(wakes.get(jkey))
                jmid = str(job.get("message_id") or "")
                if jmid and REPLY_MESSAGE.fullmatch(jmid) and jmid not in collab_seen:
                    collab_seen.add(jmid)
                    collab_mids.append(jmid)
                    collab_vals.append(self.collab_of(jmid))
            else:
                has_unpaired = True
                max_unpaired_at = max(max_unpaired_at, float(epoch_seconds(row.get("time")) or 0))
            if _row_has_media_or_figure(row, job):
                has_media = True
                at = epoch_seconds(row.get("time")) or 0
                if at > 0 and at + web_images.KEEP_DAYS * 86400 > now_val:
                    img_expire = min(img_expire, at + web_images.KEEP_DAYS * 86400)
            waking = False
        rec_mids = set(base.prefix_record_mids) if base else set()
        rec_jids = set(base.prefix_record_jids) if base else set()
        job_ids = set(base.prefix_job_ids) if base else set()
        job_keys = list(base.prefix_job_keys) if base else []
        job_keys_seen = set(job_keys)
        max_unused_updated = base.max_unused_prefix_updated if base else 0.0
        for rec in s_records:
            mid = str(rec.get("message_id") or "")
            if mid:
                rec_mids.add(mid)
            jid = str(rec.get("job_id") or "")
            if jid:
                rec_jids.add(jid)
                job_ids.add(jid)
            jk = job_key(rec.get("message_id"), rec.get("job_id"))
            if jk and jk not in job_keys_seen:
                job_keys_seen.add(jk)
                job_keys.append(jk)
            if id(rec) not in used_rec_ids and not board_read.unrun(rec):
                max_unused_updated = max(max_unused_updated, web_pairing.moment(rec.get("updated_at")))
        has_untaken_q = (base.has_untaken_prefix_questions if base else False) or any(
            str(q.get("token") or "") not in taken_tokens for q in s_questions
        )
        ans = answered or {}
        ans_sig = tuple((k, ans.get(("owner", k)), ans.get(("agent", k))) for k in job_keys)
        report_notes = _lead_report_notes_sig(project, asst_keys)
        retold_keys = tuple(sorted({
            job for job, kind, _, _ in report_notes if kind in project_loop.RETOLD and job
        }))
        retold_reported = tuple(reported(k) for k in retold_keys)
        inbox_stamp = file_stamp(project_lead.inbox_dir(state, pid)) if (pid and retold_keys) else None
        return _LeadPrefix(
            project_id=pid,
            project_style=project.get("style"),
            page_figures=self.shared.page_figures,
            page_ui=self.shared.page_ui,
            page_canvas=self.shared.page_canvas,
            page_canvas_native=self.shared.page_canvas_native,
            rows_prefix=(base.rows_prefix + tuple(s_rows)) if base else tuple(s_rows),
            records_prefix=(base.records_prefix + tuple(s_records)) if base else tuple(s_records),
            questions_prefix=(base.questions_prefix + tuple(s_questions)) if base else tuple(s_questions),
            entries=(base.entries + tuple(s_entries)) if base else tuple(s_entries),
            floor=floor,
            shown=frozenset(shown),
            by_message_keys=(base.by_message_keys | by_message_keys) if base else by_message_keys,
            prefix_user_mids=frozenset(user_mids),
            prefix_asst_jids=frozenset(asst_jids),
            prefix_record_mids=frozenset(rec_mids),
            prefix_record_jids=frozenset(rec_jids),
            prefix_job_ids=frozenset(job_ids),
            prefix_job_keys=tuple(job_keys),
            prefix_asst_keys=frozenset(asst_keys),
            prefix_wake_keys=tuple(wake_keys),
            prefix_wake_values=tuple(wake_vals),
            prefix_answered_sig=ans_sig,
            prefix_report_notes=report_notes,
            prefix_retold_keys=retold_keys,
            prefix_retold_reported=retold_reported,
            inbox_stamp=inbox_stamp,
            prefix_collab_mids=tuple(collab_mids),
            prefix_collab_values=tuple(collab_vals),
            has_unpaired_asst=has_unpaired,
            max_unpaired_asst_at=max_unpaired_at,
            max_unused_prefix_updated=max_unused_updated,
            has_untaken_prefix_questions=has_untaken_q,
            max_prefix_user_key=max_user_key,
            has_media_or_figures=has_media,
            images_sig=self._images_sig(),
            images_expire_at=img_expire,
            has_handed=has_handed,
            origins_sig=(id(self.origins), self.room.opened_rev),
        )

    def _can_reuse_lead_prefix(self, state, project, cached: _LeadPrefix, rows, records, wakes, answered, questions, reported) -> bool:
        """Whether ``cached`` settled lead prefix is 100% equivalent to re-pairing ``rows[:P]`` from scratch."""
        pid = str(project.get("id") or "")
        if (cached.project_id != pid or cached.project_style != project.get("style")
                or cached.page_figures != self.shared.page_figures or cached.page_ui != self.shared.page_ui
                or cached.page_canvas != self.shared.page_canvas
                or cached.page_canvas_native != self.shared.page_canvas_native):
            return False
        if not (_seq_matches(cached.rows_prefix, rows)
                and _seq_matches(cached.records_prefix, records)
                and _seq_matches(cached.questions_prefix, questions)):
            return False
        if cached.has_media_or_figures:
            if cached.images_sig != self._images_sig():
                return False
            if (self.now or time.time()) >= cached.images_expire_at:
                return False
        if cached.has_handed and cached.origins_sig != (id(self.origins), self.room.opened_rev):
            return False
        tail_questions = questions[len(cached.questions_prefix):]
        for q in tail_questions:
            if str(q.get("job_id") or "") in cached.prefix_job_ids:
                return False
            if ("answer-" + str(q.get("token") or "")) in cached.prefix_record_mids:
                return False
        ans = answered or {}
        if tuple((k, ans.get(("owner", k)), ans.get(("agent", k))) for k in cached.prefix_job_keys) != cached.prefix_answered_sig:
            return False
        tail_records = records[len(cached.records_prefix):]
        for rec in tail_records:
            mid = str(rec.get("message_id") or "")
            if mid and mid in cached.prefix_user_mids:
                return False
            jid = str(rec.get("job_id") or "")
            if jid and jid in cached.prefix_asst_jids:
                return False
            if cached.has_unpaired_asst and not board_read.unrun(rec) and rec.get("status") not in RUNNING:
                if board_read.started_at(rec) <= cached.max_unpaired_asst_at + 2:
                    return False
        tail_rows = rows[len(cached.rows_prefix):]
        for row in tail_rows:
            if row.get("role") == "user":
                mid = str(row.get("message_id") or "")
                if mid:
                    if mid in cached.prefix_record_mids:
                        return False
                    if mid.startswith(EDIT_PREFIX):
                        target = mid[len(EDIT_PREFIX):].rsplit("-", 1)[0]
                        if target in cached.by_message_keys:
                            return False
                elif cached.has_untaken_prefix_questions:
                    return False
            else:
                jid = str(row.get("job_id") or "")
                if jid and jid in cached.prefix_record_jids:
                    return False
        for k, expected in zip(cached.prefix_wake_keys, cached.prefix_wake_values):
            if wakes.get(k) != expected:
                return False
        if _lead_report_notes_sig(project, cached.prefix_asst_keys) != cached.prefix_report_notes:
            return False
        if cached.prefix_retold_keys and file_stamp(project_lead.inbox_dir(state, pid)) != cached.inbox_stamp:
            if tuple(reported(k) for k in cached.prefix_retold_keys) != cached.prefix_retold_reported:
                return False
        for mid, expected in zip(cached.prefix_collab_mids, cached.prefix_collab_values):
            if self.collab_of(mid) != expected:
                return False
        return True

    def lead_entries(self, state, topic, project, rows, records, wakes, answered=None, questions=(), topic_data=None) -> list:
        """The lead's conversation: the owner's words and the lead's answers, as ``entries``; a wake-up turn (the Bridge's, not the owner's
        words) is not his words: its answer is the lead's when the lead meant it for the owner (project_loop.reported), else one folded
        line of the page's own (role event, ``wake``: why it woke and its 调度记录, with the topics it started), so the page shows the
        lead at work without the record filling it (data contract v68). What a wake-up turn nobody sees started is a line of its own (role
        event); so is a member's end (the inbox's ``thread_end`` receipt). All in the order they happened."""
        running = {job_key(job.get("message_id"), job.get("job_id")) for job in records if job.get("status") in RUNNING or job.get("status") == "waiting_user"}
        reported = self.reported_by(state, topic, project, topic_data=topic_data)
        cached = self.shared.recall(self.shared.lead_prefix, topic)
        out = None
        shown: set = set()
        if cached is not None and self._can_reuse_lead_prefix(state, project, cached, rows, records, wakes, answered, questions, reported):
            p_len, r_len, q_len = len(cached.rows_prefix), len(cached.records_prefix), len(cached.questions_prefix)
            tail_rows = rows[p_len:]
            tail_records = records[r_len:]
            tail_questions = questions[q_len:]
            tail_paired = list(web_pairing.pair(tail_rows, tail_records, tail_questions)) if tail_rows else []
            tail_safe = True
            for r_row, r_job, _ in tail_paired:
                if r_row.get("role") == "user":
                    continue
                if r_job is None and cached.max_unused_prefix_updated > 0:
                    at = epoch_seconds(r_row.get("time")) or 0
                    if at <= cached.max_unused_prefix_updated + web_pairing.PAIR_SLACK:
                        tail_safe = False
                        break
                jid = web_pairing._job_id_of(r_job)
                if jid > 0:
                    began = web_pairing._exec_start(r_job)
                    if began is None or (cached.max_prefix_user_key is not None and (began, jid) <= cached.max_prefix_user_key):
                        tail_safe = False
                        break
            if tail_safe:
                tail_ordered = web_pairing.order_queued_users(tail_paired) if tail_paired else []
                delta_p, delta_r, delta_q = _find_lead_prefix_cut(tail_rows, tail_paired, tail_ordered, tail_records, tail_questions)
                tail_entries, _, shown, snap = self._build_lead_rows(
                    state, topic, tail_ordered, wakes, answered, reported,
                    floor=cached.floor, shown=set(cached.shown), cut_at=delta_p or None,
                )
                if delta_p >= 2 and snap is not None:
                    delta_e, cut_floor, cut_shown, cut_mids = snap
                    advanced = self._build_lead_prefix(
                        state, project,
                        (tail_rows[:delta_p], tail_paired[:delta_p], tail_entries[:delta_e],
                         tail_records[:delta_r], tail_questions[:delta_q], cut_floor, cut_shown, cut_mids),
                        wakes, answered, reported, base=cached,
                    )
                    self.shared.keep(self.shared.lead_prefix, topic, advanced, LEAD_PREFIX_KEPT)
                out = [*cached.entries, *tail_entries]
        if out is None:
            paired = list(web_pairing.pair(rows, records, questions))
            ordered = web_pairing.order_queued_users(paired)
            cut_p, cut_r, cut_q = _find_lead_prefix_cut(rows, paired, ordered, records, questions)
            out, _, shown, snap = self._build_lead_rows(
                state, topic, ordered, wakes, answered, reported, cut_at=cut_p or None,
            )
            if cut_p >= 2 and snap is not None:
                cut_e, cut_floor, cut_shown, cut_mids = snap
                fresh = self._build_lead_prefix(
                    state, project,
                    (rows[:cut_p], paired[:cut_p], out[:cut_e],
                     records[:cut_r], questions[:cut_q], cut_floor, cut_shown, cut_mids),
                    wakes, answered, reported,
                )
                self.shared.keep(self.shared.lead_prefix, topic, fresh, LEAD_PREFIX_KEPT)
            elif cached is not None:
                with self.shared.lock:
                    self.shared.lead_prefix.pop(topic, None)
        for key, started in wakes.items():  # What a wake-up turn nobody sees started.
            if key in shown or key in running or not started:
                continue
            at = next((board_read.started_at(job) for job in records if job_key(job.get("message_id"), job.get("job_id")) == key), 0)
            words = "、".join((f"T{each['number']} " if each["number"] else "") + each["title"] for each in started)
            out.append((at, {"role": "event", "event": "dispatch", "body": "负责人派出了 " + words, "status": "done", "job_id": "", "started_at": at, "ended_at": at,
                             "artifacts": [], "started_topics": started}, None))
        for at, words in self.member_ends(state, project):
            out.append((at, {"role": "event", "event": "member_end", "body": words, "status": "done", "job_id": "", "started_at": at, "ended_at": at, "artifacts": []}, None))
        out.extend(self.butler_ask_entries(state, topic))
        out.sort(key=lambda entry: entry[0])
        return out

    def butler_ask_receipts(self, state, topic) -> list:
        """Structured handover receipts ``[{at, line, target, phase}]`` for ``topic`` (ordinary topic or project lead)."""
        if not topic or not projects.enabled():
            return []
        rows = self.butler_answers if self.butler_answers is not None else self.read_butler_answers(state)
        return list(rows.get(topic) or ())

    def butler_ask_entries(self, state, topic) -> list:
        """``[(at, turn_data, None)]`` handover receipt event entries shared by ordinary topics and project leads."""
        out = []
        for item in self.butler_ask_receipts(state, topic):
            at = item["at"]
            out.append((at, {
                "role": "event",
                "event": "handover",
                "body": item["line"],
                "status": "done",
                "job_id": "",
                "started_at": at,
                "ended_at": at,
                "artifacts": [],
                "handover": {"target": item["target"], "phase": item["phase"]},
                **({"handed": item["handed"]} if item.get("handed") else {}),
            }, None))
        return out

    def butler_ask_answers(self, state, topic) -> list:
        """[(time, '↩ 管家回复（...）：...')] saved by app/butler/butler_asks.py answered for ``topic``."""
        return [(item["at"], item["line"]) for item in self.butler_ask_receipts(state, topic)]

    @staticmethod
    def reported_by(state, topic, project, topic_data=None):
        """``project_loop.web_report_info`` for the turns of the lead topic ``topic``, its project's record read once a build:
        returns ``(has_semantic_report, feishu_deduped)`` so ``report=True`` notes stay ``role='agent'`` on web even when
        Feishu skipped sending a card due to ``told_already``. What the turns with a RETOLD note took is read for all of them
        at once, at the first asked (project_lead.taken_by_turn): asked turn by turn, a long project's inbox was gone over
        whole up to four times a turn, a lock of the 本机实时通道's copy for each receipt (2026-12-12: 2,258 receipts, the
        build held for 2-7 s)."""
        found = project_of(topic_data) if topic_data is not None else projects.topic_project(state, str(topic or ""))
        if found is None:
            return lambda key: (False, False)
        record = project if str(project.get("id") or "") == found.id else projects.read_record(state, found.id, readonly=True)
        notes_by_job: dict = {}
        for row in record.get("notes") or ():
            if isinstance(row, dict) and row.get("report") is True and str(row.get("text") or "").strip():
                job = row.get("job")
                if job:
                    notes_by_job.setdefault(job, []).append(row)
        retold = [job for job, rows in notes_by_job.items() if any(row.get("kind") in project_loop.RETOLD for row in rows)]
        memo: dict = {}
        taken: dict = {}

        def check(key):
            hit = memo.get(key)
            if hit is not None:
                return hit
            rows = notes_by_job.get(key)
            slim = {**record, "notes": rows if rows is not None else ()}
            if retold and not taken:
                taken.update(project_lead.taken_by_turn(state, found.id, retold))
            res = project_loop.web_report_info(state, found.id, slim, key, taken.get(key, []) if retold else ())
            memo[key] = res
            return res

        return check

    def member_ends(self, state, project) -> list:
        """[(time, "T34 做完了")] of the project's inbox and its archive (app/project/project_lead.py archived: a receipt moved
        there is still one of the lead's history), the newest RECEIPTS_KEPT: only the receipts of a member's end, which the
        owner reads as they are. Built again when the inbox's stamp moves, which a move into the archive does (it removes
        the inbox's files); an archive that does not read leaves the inbox's, logged."""
        pid = project["id"]
        folder = project_lead.inbox_dir(state, pid)
        stamp = file_stamp(folder)
        if stamp is None:
            return []
        kept = self.shared.recall(self.shared.member_ends_cache, pid)
        if kept is not None and kept[0] == stamp and kept[2]:
            return list(kept[1])
        try:
            names = file_cache.names(folder)[-RECEIPTS_KEPT:]
        except OSError:
            return []
        seen = self.receipts.setdefault(pid, {})
        for name in names:
            if name not in seen:
                row = read_object(folder / name)
                seen[name] = row if row.get("kind") == "thread_end" else {}
        for name in set(seen) - set(names):
            seen.pop(name, None)
        try:
            ends = {rid: row for rid, row in project_lead.archived(state, pid).items.items() if row.get("kind") == "thread_end"}
        except OSError as exc:
            if self.log:
                self.log(f"web collect project inbox archive failed project={str(pid)[:12]}: {type(exc).__name__}")
            ends = {}
        ends.update((row["id"], row) for row in map(seen.get, names) if row and row.get("id"))  # The inbox's copy counts.
        found = []
        for row in ends.values():
            words = web_turns.event_words(row.get("text"))
            if words:
                found.append((float(row.get("at") or 0), words))
        found = sorted(found, key=lambda pair: pair[0])[-RECEIPTS_KEPT:]
        self.shared.keep(self.shared.member_ends_cache, pid, (stamp, tuple(found), settled(stamp)), LEAD_STARTS_KEPT)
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

    def artifacts(self, state, job, checkpoint=None) -> list:
        """The 产物 of an answer turn (web_turns.artifacts_of, data contract v32), read again only while they can still change: after
        FILES_GOING seconds while one goes up; once settled, FILES_SETTLED after, only when its upload's ledger changed (重新上传 on a
        card rewrites the ledger, not the job's record; the files and what may be published of them are the job's, which has ended);
        a turn without any is read once."""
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
        items = web_turns.artifacts_of(state, job, now, checkpoint=checkpoint) if checkpoint is not None else web_turns.artifacts_of(state, job, now)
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

    def ended_extras(self, state, job, include_steps=True, checkpoint=None) -> dict:
        """The process, plan and figures of an ended turn, read once (they do not change once it has ended)."""
        key = (job_key(job.get("message_id"), job.get("job_id")), str(job.get("updated_at")))
        found = self.shared.recall_lru(self.extra, key)
        if found is not None:
            return found
        if not include_steps:
            short_key = (*key, "nosteps")
            found = self.shared.recall_lru(self.extra, short_key)
            if found is not None:
                return found
            found = web_turns.extras(state, job, False, include_steps=False, checkpoint=checkpoint)
            self.shared.keep_lru(self.extra, short_key, found, EXTRA_KEPT)
            return found
        found = web_turns.extras(state, job, False, checkpoint=checkpoint) if checkpoint is not None else web_turns.extras(state, job, False)
        self.shared.keep_lru(self.extra, key, found, EXTRA_KEPT)
        return found

    def room_fields(self, state, turn, job, *, butler=False, lead=False) -> None:
        """The private chat's fields of an answer turn (data contract v23, app/web/web_room.py): a butler turn's ``handed``, an ordinary topic
        turn's ``relayed_at``; neither on a lead's (its answers are at the top level already)."""
        if butler:
            handed = self.room.handed(state, job, label=lambda topic: self.label_of(state, topic), project=lambda pid: self.project_of(state, pid),
                                      member=lambda topic: project_of(self.kept_json(topic_file(state, topic), readonly=True)[0]))
            if handed:
                turn["handed"] = handed
        elif not lead:
            at = self.room.relayed_at(job)
            if at:
                turn["relayed_at"] = int(at)

    def trace_of(self, state, job):
        """load_trace of a live turn's ``job``, read again only when its trace file's stamp moved (an append-only file: each step
        moves it); the snapshot is shared, read only (Shared.traces)."""
        key = str(job.get("key") or "")
        if not key:
            return load_trace(state, job)
        from covey.core.trace_store import trace_path
        try:
            path = trace_path(state, key)
        except (OSError, ValueError):
            return load_trace(state, job)
        book = live.book() if job.get("status") in NOT_ENDED else None
        found = book.trace(path.stem) if book is not None else None
        if found is not None:  # The 本机实时通道's copy (app/turns/live.py): no look at the disk while the task runs.
            return found
        stamp = file_stamp(path)
        if stamp is None:
            return load_trace(state, job)  # Not there, or gzipped once the task is long finished: as before.
        kept = self.shared.recall(self.shared.traces, str(path))
        if kept is not None and kept[0] == stamp:
            return kept[1]
        snapshot = load_trace(state, job)
        if snapshot:  # Not one that read as nothing (a passing error of the network disk): read again next time.
            self.shared.keep(self.shared.traces, str(path), (stamp, snapshot), TRACES_KEPT)
        return snapshot

    def live_turn(self, state, topic, seq, job, wakes=None, now=0.0, butler=False, *, checkpoint=None) -> dict:
        notes, snapshot = [], None
        try:
            snapshot = self.trace_of(state, job) or {}
            steps = snapshot.get("steps") or {}
            for key in snapshot.get("step_order") or list(steps):
                step = steps.get(key) or {}
                if step.get("status") == "note" and step.get("title") == "进展说明" and step.get("detail"):
                    notes.append(str(step["detail"]))
        except (OSError, ValueError, KeyError, TypeError):
            notes = []
        job_id = (str(job.get("job_id") or "").strip()
                  or str(job.get("key") or "").strip()
                  or str(job.get("message_id") or "").strip())
        turn = {"topic_key": topic, "seq": seq, "role": "agent", "body": live_notes_body(notes),
                "status": "waiting" if job.get("status") == "waiting_user" else "running", "job_id": job_id,
                "started_at": board_read.started_at(job), "ended_at": 0, "artifacts": []}
        if job.get("status") == "cancel_requested":
            turn["stopping"] = True  # T1130: as the topic's progress ``stopping``.
        turn.update(web_turns.extras(state, job, job.get("status") in RUNNING, now or time.time(), snapshot, checkpoint=checkpoint))
        web_pairing.put_images(turn, self.images.shown(job, topic, turn["started_at"], now or time.time()) if self.images else [])
        estimate_of(job, turn)
        started = (wakes or {}).get(job_key(job.get("message_id"), job.get("job_id")))
        if started:
            turn["started_topics"] = started
        if butler:  # What it handed on so far (a running butler turn: its line under the owner's words, before it ends).
            self.room_fields(state, turn, job, butler=True)
        web_turns.put_source(turn, job)
        return turn

    # -- projects -------------------------------------------------------------------------------------------------------

    def project_items(self, state, chat, records=None, force=False) -> list:
        """An item per project. One is built again only when what it is built from changed (its record, its state word, the files of
        its folder: memory, meta, library), or with ``force`` (a pass started: True, every one; a set, those projects): a quick look
        every second reads no project's memory."""
        out = []
        clock = time.monotonic()
        first = topic_first.enabled()
        for record in projects.records(state, chat, readonly=True) if records is None else records:
            pid = record["id"]
            members = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
            lead = str(record.get("lead_topic_id") or "")
            word, why = self.project_state(record, [lead, *members])
            forced_this = force is True or (isinstance(force, (set, frozenset)) and str(pid) in force)
            rec_rev = self._project_rev(record)
            pstate = record.get("state")
            member_states = tuple(self.states.get(topic) for topic in members) if (first and pstate != projects.CANCELLED) else None
            kept = self.shared.project_rows.get(pid)
            if kept is not None and not forced_this and pstate in CLOSED_PROJECT_STATES:
                checked_at = self.shared.project_stamps_at.get(pid, 0.0)
                head_ok = kept[0][:3] == (rec_rev, word, why)
                tail_ok = (len(kept[0]) == 4) if member_states is None else (len(kept[0]) == 5 and kept[0][4] == member_states)
                if head_ok and tail_ok and clock - checked_at < PROJECTS_SECONDS:
                    out.append(kept[1])
                    continue
            basis = (rec_rev, word, why, project_stamp(state, str(pid)))
            if member_states is not None:  # 进度一行 reads its members: built again when one of them changes state too.
                basis += (member_states,)
            if pstate in CLOSED_PROJECT_STATES:
                with self.shared.lock:
                    self.shared.project_stamps_at[pid] = clock
            if kept is not None and kept[0] == basis and not forced_this:
                out.append(kept[1])
                continue
            try:
                entries = project_memory.entries(state, record)
                # The read a member topic's turn takes (app/project/project_context.py memory_view).
                view = core_memory.project_view(entries, pid)
                carried = {item["ref"] for item in view["kept"]}
                def number(topic):
                    return self.topic_number(state, topic)
                memory = [self.memory_row(row, pid, carried, number) for row in entries if not row["deleted"]]
                library = [self.library_row(state, row, number) for row in project_library.entries(state, pid)
                           if not row.get("purged") and row.get("source") != "result"]  # Whole replies: the lead's (C7).
                version = view["version"]
            except Exception:  # noqa: BLE001 - the rest of the project is still worth pushing
                memory, library, version = [], [], ""
            progress = owner_progress(state, chat, {"goal": project_lead.lead_goal(record), **progress_fields(
                record, self.inbox_of(state, str(pid), readonly=True) if turn_source.enabled() else ())})
            goal = progress.pop("goal")
            line = self.progress_of(state, record) if first else {}
            try:
                note_summary = notes.note_meta(state, "project", str(pid))
            except Exception as exc:  # noqa: BLE001 - a broken note file must never block project sync
                self.log(f"web collect project note_meta failed project={str(pid)[:12]}: {type(exc).__name__}")
                note_summary = None
            pat = projects.pinned_at(record)
            proj_lane = projects.lane_of(record)
            item = web_sync.item("project", pid, {
                "title": str(record.get("name") or ""), "goal": goal, "status": word, "status_reason": why,
                "lead_topic_key": lead, "topic_keys": members, "memory": memory, "memory_version": version, "library": library,
                "started_at": web_pairing.moment(record.get("created_at")), "updated_at": web_pairing.moment(record.get("updated_at")),
                **progress, **({"progress": line} if line else {}),
                **({"note_meta": note_summary} if note_summary is not None else {}),
                **({"pinned_at": pat} if pat is not None else {}),
                **({"lane": proj_lane} if proj_lane else {})})
            with self.shared.lock:
                self.shared.project_rows[pid] = (basis, item)
            out.append(item)
        return out

    @staticmethod
    def progress_of(state, record) -> dict:
        """The project item's ``progress`` (v49, 话题优先 on; docs/web.md 专项条目): its 进度一行 as the cards say it (app/project/project_facts.py
        progress_line), {state, lead, text, next, revisit_at, revisit, revisit_fired}; {} for a project done or folded away, or
        when its records cannot be read (the item goes without it)."""
        try:
            return progress_line(state, record, time.time())
        except Exception:  # noqa: BLE001 - the rest of the project is still worth pushing
            return {}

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
        return out

    @staticmethod
    def library_row(state, row, number=None) -> dict:
        """One entry of a project's library as the page shows it, with its own ``id`` (core/project_library.py): ``link`` only for
        a web address, a delivery's words with any local path cut to its last part; where a file of this machine is never goes
        to the page. ``number``: a topic's T number (read from its topic.json without)."""
        ref = str(row["ref"])
        out = {"id": row["id"], "name": no_paths(row["name"]), "at": row["at"], "kind": web_turns.library_kind(row)}
        if ref.startswith(("http://", "https://")):
            out["link"] = ref
        elif row["kind"] == "delivery":
            out["link"] = no_paths(ref)
        if row.get("size"):
            out["size"] = row["size"]
        if row.get("topic_id"):
            if number is not None:
                out["topic_number"] = number(row["topic_id"])
            else:
                label = board_read.topic_label(state, row["topic_id"])[0]
                out["topic_number"] = int(label[1:]) if label[1:].isdigit() else 0
        return out

    def project_state(self, record, topics) -> tuple:
        state = record.get("state")
        if state == projects.DONE:
            return "做完", "再说话会重开"
        if state == projects.CANCELLED:
            return "已取消", ""
        if state == projects.PAUSED:
            if record.get("state_reason") == projects.IDLE:
                return "收起", "没有新的事"
            return "停住", projects.REASON_WORDS.get(record.get("state_reason"), str(record.get("state_reason") or ""))
        if any(self.states.get(topic) == "等你" for topic in topics):
            return "等你", "有题等你"
        return "在做", ""


def file_stamp(path):
    """(inode, mtime, size) of the file or folder at ``path``, None when there is none: every writer of a record replaces it whole (the
    inode moves), history.jsonl grows."""
    # A stat of a topic.json that hangs is logged; with the 本机实时通道 on, the page's threads have it from memory (core/file_cache.py).
    return file_cache.stamp(path)


def _history_lines(path):
    """The lines of a topic's history (core/history_storage.py history_lines): inside the page's threads with the 本机实时通道 on,
    a history with no archived parts from memory (core/file_cache.py), not opened on each change."""
    if file_cache.active() is not None and file_cache.stamp(path.parent / (path.name + ".archive")) is None:
        try:
            return file_cache.read_bytes(path).decode("utf-8", "replace").splitlines()
        except OSError:
            return []
    return history_lines(path)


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


def _collab_reply_refs(record) -> tuple[tuple[str, str], ...]:
    refs: list[tuple[str, str]] = []
    for ask in record.get("asks") or ():
        if not isinstance(ask, dict):
            continue
        reply = ask.get("reply")
        if not isinstance(reply, dict) or not reply.get("text"):
            continue
        to = str(ask.get("to") or "")
        grounds = reply.get("evidence") if isinstance(reply.get("evidence"), dict) and reply.get("evidence") else ask.get("evidence")
        grounds = grounds if isinstance(grounds, dict) else {}
        job = str(grounds.get("job_id") or "")
        if not job and isinstance(ask.get("base"), dict):
            job = str(ask["base"].get("job_id") or "")
        if not job:
            job = str(reply.get("job_id") or "")
        refs.append((to, job))
    return tuple(refs)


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


_HANDOVER_PHASES = frozenset({"queued", "running", "waiting_user", "done", "failed"})


def _handover_phase(raw_phase, line: str) -> str:
    phase = str(raw_phase or "").strip()
    if phase in _HANDOVER_PHASES:
        return phase
    if line.startswith("↩ "):
        return "done"
    if line.startswith("⚠️ "):
        return "failed"
    if line.startswith("⏳ "):
        return "waiting_user"
    if line.startswith("↪ "):
        return "queued"
    return "done"


def _ask_records_from_files(files) -> list:
    out = []
    for file in files:
        record = read_object(file)
        if record and record.get("topic_id"):
            out.append((file.stem, record))
    return out


def schedule_records_from_files(files) -> dict:
    """Load valid schedule JSON records indexed by schedule id."""
    out: dict[str, dict] = {}
    for file in files:
        record = read_object(file)
        sid = str(record.get("id") or "") if isinstance(record, dict) else ""
        if sid and schedules.ID.fullmatch(sid):
            out[sid] = record
    return out


BOUND_SCHEDULES_MAX = 8
SCHEDULE_RUNS_CHECKED = 10


def _schedule_entry_base(rec: dict) -> tuple[dict, frozenset[str]]:
    """Precompute static display fields and recent run message ids for one schedule record."""
    current = rec.get("current") if isinstance(rec.get("current"), dict) else {}
    runs = [r for r in (rec.get("runs") or [])[:SCHEDULE_RUNS_CHECKED] if isinstance(r, dict)]
    sched_mids = frozenset(
        m for m in ({str(current.get("message") or "")} | {str(r.get("message") or "") for r in runs}) if m
    )
    rule = rec.get("rule") if isinstance(rec.get("rule"), dict) else {}
    enabled = bool(rec.get("enabled"))
    next_raw = rec.get("next_at") if enabled else None
    next_at = round(float(next_raw)) if isinstance(next_raw, (int, float)) and not isinstance(next_raw, bool) and next_raw > 0 else None
    rule_text = ""
    if rule and rule.get("every") and rule.get("at") is not None:
        try:
            rule_text = schedules.text(rule)
        except (KeyError, TypeError, ValueError):
            rule_text = ""
    entry: dict = {
        "id": str(rec["id"]),
        "title": cut(rec.get("title") or "", 60),
        "rule_text": rule_text,
        "enabled": enabled,
        "next_at": next_at,
    }
    paused = cut(rec.get("paused_why") or "", 120)
    if paused:
        entry["paused_why"] = paused
    return entry, sched_mids


def index_schedules(schedule_records: dict) -> dict:
    """Pre-index schedule records by ``(chat, topic)`` and ``(chat, origin_message_id)`` for O(1) lookup per topic."""
    by_topic: dict[tuple[str, str], list[str]] = {}
    by_mid: dict[tuple[str, str], list[str]] = {}
    bases: dict[str, tuple[dict, frozenset[str]]] = {}
    for rec in schedule_records.values():
        if not isinstance(rec, dict) or not rec.get("id"):
            continue
        sid = str(rec["id"])
        chat_id = str(rec.get("chat_id") or "")
        base_entry, sched_mids = _schedule_entry_base(rec)
        bases[sid] = (base_entry, sched_mids)
        topics_hit: set[str] = set()
        target = rec.get("target")
        if isinstance(target, dict) and target.get("kind") == "topic" and target.get("topic_id"):
            topics_hit.add(str(target["topic_id"]))
        current = rec.get("current") if isinstance(rec.get("current"), dict) else {}
        if current.get("topic_id"):
            topics_hit.add(str(current["topic_id"]))
        for r in (rec.get("runs") or [])[:SCHEDULE_RUNS_CHECKED]:
            if isinstance(r, dict) and r.get("topic_id"):
                topics_hit.add(str(r["topic_id"]))
        for tid in topics_hit:
            by_topic.setdefault((chat_id, tid), []).append(sid)
        for mid in sched_mids:
            by_mid.setdefault((chat_id, mid), []).append(sid)
    return {"by_topic": by_topic, "by_mid": by_mid, "bases": bases}


def bound_schedules_of(schedule_records: dict, topic: str, records: list, chat: str, *, index: dict | None = None) -> list[dict]:
    """Schedules deterministically associated with ``topic`` via explicit target, direct run topic_id, or handed-on origin."""
    if not schedule_records or not topic or topic == butler_topic_id(chat):
        return []
    idx = index if index is not None else index_schedules(schedule_records)
    matched_ids: set[str] = set(idx["by_topic"].get((chat, topic), ()))
    by_mid = idx["by_mid"]
    if by_mid:
        for rec in records:
            if not isinstance(rec, dict):
                continue
            mid = str(turn_source.origin(rec).get("message_id") or "")
            if mid:
                sids = by_mid.get((chat, mid))
                if sids:
                    matched_ids.update(sids)
    if not matched_ids:
        return []
    running_mids = {
        str(turn_source.origin(r).get("message_id") or "")
        for r in records
        if isinstance(r, dict) and r.get("status") in NOT_ENDED
    }
    running_mids.discard("")
    matched: list[dict] = []
    bases = idx["bases"]
    for sid in matched_ids:
        base_pair = bases.get(sid)
        if base_pair is None:
            continue
        base_entry, sched_mids = base_pair
        entry = dict(base_entry)
        if running_mids and sched_mids and (running_mids & sched_mids):
            entry["running"] = True
        matched.append(entry)
    matched.sort(key=lambda item: (not item["enabled"], item["next_at"] if item["next_at"] is not None else math.inf, item["id"]))
    return matched[:BOUND_SCHEDULES_MAX]


def _ask_settled(record: dict, now: float, done_jobs: set | None = None) -> bool:
    """Whether a handover record can no longer emit a changing live_receipt."""
    if str(record.get("state") or "") != "sent":
        return True
    saved = str(record.get("lifecycle") or "")
    if saved in ("done", "failed", "skipped") or record.get("answered_line"):
        return True
    at = 0.0
    for field in ("lifecycle_at", "sent_at", "at"):
        raw = record.get(field)
        if isinstance(raw, (int, float)) and raw > 0:
            at = float(raw)
            break
    if at <= 0 or now - at > butler_asks.SAME_DAYS * 86400:
        return True
    if done_jobs is not None:
        cur_key = str(record.get("lifecycle_job") or "") or str(record.get("butler_job") or "")
        if cur_key and cur_key in done_jobs:
            return True
    return False


def build_ask_receipts(records, state: Path | None = None, now: float | None = None, done_jobs: set | None = None,
                       handed=None, *, cache: dict | None = None, folder_stamp=None, opened_at=None) -> dict:
    """``{topic id: [{at, line, target, phase}, ...]}`` from ``<state>/butler-asks/`` records, sorted oldest first.
    Covers persisted status/answer/failure receipts plus active in-flight queued/running handovers when ``state`` is given
    (``done_jobs``: butler_asks.live_receipt's, kept by the caller across looks). ``handed(record)``: where the record's words went
    (Collector.receipt_handed), kept as ``handed`` on its newest receipt, the one the page links from.
    When ``cache`` is given, settled records are cached by ``(record, opened_at)`` so steady ticks only recompute active
    handovers, and a settled folder with no active handovers returns in O(1)."""
    has_handed = handed is not None
    if (cache is not None and folder_stamp is not None and not cache.get("active")
            and cache.get("folder_stamp") == folder_stamp and cache.get("opened_at") == opened_at
            and cache.get("has_handed") == has_handed and "result" in cache):
        return cache["result"]
    now_ts = time.time() if now is None else now
    prev_settled = cache.get("settled") if cache is not None else None
    next_settled = {} if cache is not None else None
    active_count = 0
    found = {}
    seen: dict[str, set[tuple[str, str]]] = {}
    for stem, record in records:
        topic = str(record.get("topic_id") or "")
        if not topic:
            continue
        entries = found.setdefault(topic, [])
        topic_seen = seen.setdefault(topic, set())
        rec_key = str(record.get("job_key") or "") or str(stem)
        rec_target = str(record.get("target") or butler_asks.TARGET_BUTLER)
        rec_id = f"{rec_key}:{rec_target}"
        is_settled = state is None or _ask_settled(record, now_ts, done_jobs)
        if is_settled and prev_settled is not None:
            cached = prev_settled.get(stem)
            if (cached is not None and cached[1] == opened_at and cached[2] == has_handed
                    and (cached[0] is record or cached[0] == record)):
                next_settled[stem] = cached
                for row in cached[3]:
                    key = (rec_id, row["line"])
                    if key not in topic_seen:
                        topic_seen.add(key)
                        entries.append(row)
                continue
        rec_rows = []
        rec_seen = set()
        rec_added = 0
        rec_max_at = 0.0
        for item in record.get("status_receipts") or ():
            if not isinstance(item, dict):
                continue
            line = str(item.get("line") or "").strip()
            at = float(item.get("at") or 0)
            if line and at > 0 and line not in rec_seen:
                rec_seen.add(line)
                rec_rows.append({"at": at, "line": line, "target": rec_target,
                                 "phase": _handover_phase(item.get("lifecycle"), line)})
                rec_added += 1
                rec_max_at = max(rec_max_at, at)
        line = str(record.get("answered_line") or "").strip()
        at = float(record.get("answered_at") or 0)
        if line and at > 0 and line not in rec_seen:
            rec_seen.add(line)
            rec_rows.append({"at": at, "line": line, "target": rec_target, "phase": "done"})
            rec_added += 1
            rec_max_at = max(rec_max_at, at)
        rec_state = str(record.get("state") or "")
        if not rec_added and rec_state in butler_asks.NOT_HANDED:
            raw_at = record.get("lifecycle_at")
            if not (isinstance(raw_at, (int, float)) and raw_at > 0):
                raw_at = record.get("at")
            fail_at = float(raw_at) if isinstance(raw_at, (int, float)) and raw_at > 0 else 0.0
            if fail_at > 0:
                if record.get("from_lead") and record.get("project_name"):
                    label = f"专项「{record['project_name']}」负责人"
                elif state is not None:
                    label = butler_asks.asker_label(state, topic, str(record.get("chat_id") or ""))
                else:
                    label = topic[:8]
                fail_line = butler_asks.NOT_HANDED[rec_state].format(label=label)
                if fail_line not in rec_seen:
                    rec_seen.add(fail_line)
                    rec_rows.append({"at": fail_at, "line": fail_line, "target": rec_target, "phase": "failed"})
                    rec_max_at = max(rec_max_at, fail_at)
        if state is not None and not is_settled:
            live = butler_asks.live_receipt(state, record, now=now_ts, done_jobs=done_jobs)
            if live is not None:
                live_at, live_line, live_phase = live
                if rec_max_at > 0 and live_at <= rec_max_at:
                    live_at = rec_max_at + 0.001
                if live_line not in rec_seen:
                    rec_seen.add(live_line)
                    rec_rows.append({"at": live_at, "line": live_line, "target": rec_target, "phase": live_phase})
            # Re-check after live_receipt may have added a finished legacy job into done_jobs.
            is_settled = _ask_settled(record, now_ts, done_jobs)
        if not is_settled:
            active_count += 1
        if handed is not None and rec_rows:
            went = handed(record)
            if went:
                max(rec_rows, key=lambda row: row["at"])["handed"] = went
        if next_settled is not None and is_settled:
            next_settled[stem] = (record, opened_at, has_handed, tuple(rec_rows))
        for row in rec_rows:
            key = (rec_id, row["line"])
            if key not in topic_seen:
                topic_seen.add(key)
                entries.append(row)
    result = {topic: sorted(rows, key=lambda row: row["at"]) for topic, rows in found.items() if rows}
    if cache is not None:
        cache["folder_stamp"] = folder_stamp
        cache["opened_at"] = opened_at
        cache["has_handed"] = has_handed
        cache["active"] = active_count > 0
        cache["settled"] = next_settled
        cache["result"] = result
    return result


def ask_answers_by_topic(files) -> dict:
    """{topic id: [(at, line), ...]} of <state>/butler-asks/ (app/butler/butler_asks.py answered &
    app/project/member_asks.py answered): persisted lifecycle status and reply receipts, sorted oldest first."""
    grouped = build_ask_receipts(_ask_records_from_files(files), state=None)
    return {topic: [(row["at"], row["line"]) for row in rows] for topic, rows in grouped.items()}


def parties(record) -> set:
    """The topics of a collaboration record: its integrator's and those it asked (Collector.read_collabs)."""
    return {str((record.get("integrator") or {}).get("key") or ""), *(str(ask.get("to")) for ask in record.get("asks") or ())} - {""}


def project_stamp(state, pid) -> tuple:
    """What a project's memory, its meta and its library, and with 协作 on its inbox (the gaps are read from it), are read from, as stats
    (each written whole and renamed over, so a change is a new inode; the inbox is a folder, which a receipt added or taken changes): a
    quick look builds the project again only when one changed (Collector.project_items)."""
    out = []
    for path in (project_memory.memory_path(state, pid), project_memory.meta_path(state, pid), project_library.index_path(state, pid),
                 *((notes.note_path(state, "project", pid),) if projects.valid_id(pid) else ()),
                 *((project_lead.inbox_dir(state, pid),) if turn_source.enabled() else ())):
        stamp = file_cache.stamp(path)
        out.append(() if stamp is None else stamp)
    return tuple(out)


def owner_turn(state, chat, turn) -> dict:
    """An agent's turn as the page shows it: its ``body`` with the memory short codes as their entries' titles, each linked to
    the page's 记忆 where it opens there (core/memory_words.py for_chat: the owner's private chat only), and a link to a file
    of the machine the task ran on as its words (core/text.py local_links: as the cards show it; the page cannot open it
    either). The turn itself when nothing changes (a cached one is never changed in place)."""
    body = turn.get("body") if isinstance(turn, dict) else None
    if turn.get("role") != "agent" or not isinstance(body, str):
        return turn
    shown = memory_words.for_chat(local_links(body), state, chat)
    return turn if shown == body else {**turn, "body": shown}


def owner_question(state, chat, made):
    """A question item's words (its ``header``, ``question``, ``context`` and the options' ``description``) as ``owner_turn``
    shows a turn's, in plain words; its ids and the options' labels, which the page answers with, as they are."""
    if not isinstance(made, dict):
        return made

    def clean(value):
        return memory_words.for_chat(value, state, chat, url="") if isinstance(value, str) else value

    made["questions"] = [{**q, **{key: clean(q.get(key)) for key in ("header", "question", "context") if key in q},
                          "options": [{**o, "description": clean(o.get("description"))} for o in q.get("options") or ()]}
                         if isinstance(q, dict) else q for q in made.get("questions") or ()]
    return made


def owner_progress(state, chat, fields) -> dict:
    """A project item's goal, background and the texts of its milestones and decisions as ``owner_turn`` shows a turn's."""
    def clean(value):
        return memory_words.for_chat(value, state, chat) if isinstance(value, str) else value

    out = dict(fields)
    for key in ("goal", "background"):
        if key in out:
            out[key] = clean(out[key])
    for key in ("milestones", "decisions"):
        if isinstance(out.get(key), list):
            out[key] = [{**row, "text": clean(row.get("text"))} if isinstance(row, dict) else row for row in out[key]]
    return out


def progress_fields(record, receipts=()) -> dict:
    """What a project's 简报 and 进度 tabs are drawn from (docs/web.md 专项条目): its 目标检查表 as ``checklist`` (core/project_checklist.py
    items; ``topic`` and ``topics`` are topic ids, the page's topic keys; ``title``, ``waiting_on``, ``done_at`` and ``topics`` only on an
    item that has them), its ``background`` (the lead's), its ``actions`` (core/project_actions.py, the dropped too), the 协作 gaps not
    dealt with as ``gaps`` ({id, thread, text, at} of ``receipts``, the inbox's), the newest NOTES_SHOWN of its milestone and finish notes
    as ``milestones`` and of its decision log as ``decisions``, each {id, at, kind, text}. A field the record has nothing for is left out, so
    a page from before reads the item as it did; the item is built again when the record or the inbox changes (Collector.project_items)."""
    out = {}
    checklist = [{**{key: item[key] for key in CHECKLIST_SHOWN}, **optional_fields(item)} for item in project_checklist.items(record)]
    if checklist:
        out["checklist"] = checklist
    background = project_lead.lead_background(record)
    if background:
        out["background"] = background
    actions = [{key: action[key] for key in ACTION_SHOWN} for action in project_actions.items(record)]
    if actions:
        out["actions"] = actions
    gaps = [{"id": gap["id"], "thread": gap["thread"], "text": gap["text"][:GAP_TEXT], "at": gap["at"]}
            for gap in project_checklist.gaps(record, receipts)]
    if gaps:
        out["gaps"] = gaps
    for field, source, kinds in (("milestones", "notes", ("milestone", "finish")), ("decisions", "decisions", None)):
        rows = [note_row(row) for row in record.get(source) or ()
                if isinstance(row, dict) and str(row.get("text") or "").strip() and (kinds is None or row.get("kind") in kinds)]
        if rows:
            out[field] = rows[-NOTES_SHOWN:]
    return out


def optional_fields(item) -> dict:
    """What an item of the checklist says besides CHECKLIST_SHOWN, only where it says it: ``title``, ``waiting_on`` (written: ``owner``,
    or '' for not the owner's), ``done_at`` (not 0), ``topics`` (the other topics on it), ``waiting_since`` (not 0: since when its
    next step has been the owner's)."""
    return {key: item[key] for key in ("title", "waiting_on", "done_at", "topics", "waiting_since")
            if item[key] or key == "waiting_on" and item[key] is not None}


def checkpoint_fields(record, checkpoint=None) -> dict:
    """What a running topic's checkpoint (the file ``record`` names) says that its ``progress`` carries besides core/progress.py's: its
    ``next_step`` (NEXT_STEP characters; not the seed's, not "无"), and ``waiting``, the ``question`` it asks the owner while its
    ``requires_user`` is true (WAITING_TEXT). Each only when there is one (docs/web.md 进度)."""
    found = checkpoint if checkpoint is not None else current_checkpoint(record)  # The 本机实时通道's copy while it runs (app/turns/live.py), else the file.
    step = checkpoint_next(found)[:NEXT_STEP]  # The 专项's 进度一行 reads a member's the same way (app/project/project_facts.py).
    asked = " ".join(str(found.get("question") or "").split())
    out = {}
    if step:
        out["next_step"] = step
    if found.get("requires_user") is True and asked:
        out["waiting"] = asked[:WAITING_TEXT]
    return out


def note_row(row) -> dict:
    """A note of a project record (app/project/project_lead.py entry) as the page reads it: {id, at, kind, text}."""
    at = row.get("at")
    return {"id": str(row.get("id") or ""), "at": at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0,
            "kind": str(row.get("kind") or "note"), "text": str(row["text"])}


def launch_choice(form) -> dict:
    """What the launch form ``form`` (core/board_read.py launch_form) would start its topic with now, from the selects it recorded
    (app/launch/launch.py form_draft): {harness, model, model_name, label, effort, workspace}; {} without a form."""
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


def bound_model(topic, latest) -> str:
    """The model ``topic`` (its topic.json) runs its next turn on, named on the page with the Harness and workspace it is
    bound to (the chat box's 工作区 · Harness · 模型 line, the topic page's head): its binding's; for a topic.json that names
    none (older topics), the one its ``latest`` task ran on, unless a 换配置 bound it anew since (app/project/project_facts.py
    rebound). 2026-11-24 T724: a topic opened on Claude Code · opus, its turn stopped, switched to Antigravity · Gemini 4
    Neon, and the page said Antigravity · Opus until its next turn ran: the binding's Harness, the stopped task's model."""
    model = str(topic.get("model") or "")
    if model or latest is None or rebound(topic, latest):
        return model
    return str(latest.get("model") or "")


def start_link(state, topic, card) -> str:
    """The applink that opens ``topic``'s launch card ``card`` in Feishu (app/topic_links.py link_for), from topic-links.json only
    (手上的事 keeps it there, app/panels/overview.py link): '' when it is not there, as the push reads no message from Feishu."""
    def unread(message_id, profile):
        raise LookupError(message_id)
    try:
        return topic_links.link_for(state, topic, card=str(card or ""), fetch=unread)
    except Exception:  # noqa: BLE001 - no link, the words say where the card is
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


def _clip_draft_words(text: str, limit: int) -> str:
    clean = str(text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[:limit - 1].rstrip() + "…"


def draft_view(row: dict) -> dict:
    """One ``owner_send`` item of a topic (data contract v34 / v79): keeps legacy ``id``/``to``/``preview``/``created_at``/``link``
    and adds full web-confirmation fields (``state``, ``to_kind``, ``recipient``, ``why``, ``text``, ``digest``, ``reason``,
    ``candidates``, ``placeholders``, ``updated_at``), and since v95 ``target_chat_id`` / ``target_open_id`` once it knows them."""
    status = str(row.get("status") or "")
    view = row.get("view") if isinstance(row.get("view"), dict) else {}
    recipient_raw = row.get("recipient") if isinstance(row.get("recipient"), dict) else {}
    candidates_raw = row.get("candidates") if isinstance(row.get("candidates"), list) else []
    if status == "drafted" and (view.get("state") == "choose" or (not recipient_raw and bool(candidates_raw))):
        state = "choose"
    else:
        state = status

    to_label = str(row.get("to_label") or "").strip()
    if not to_label:
        rec_name = str(recipient_raw.get("name") or "").strip()
        if rec_name:
            to_label = rec_name
        else:
            raw_to = row.get("to")
            if isinstance(raw_to, dict):
                for field in ("name", "email", "chat_id", "open_id"):
                    val = str(raw_to.get(field) or "").strip()
                    if val:
                        to_label = val
                        break
            elif isinstance(raw_to, str):
                to_label = raw_to.strip()

    raw_text = str(row.get("text") or "").strip()
    created_raw = row.get("created_at")
    created_at = round(created_raw) if isinstance(created_raw, (int, float)) and not isinstance(created_raw, bool) else None
    item: dict = {
        "id": str(row.get("id") or ""),
        "to": _clip_draft_words(to_label, 60),
        "state": state,
        "preview": _clip_draft_words(" ".join(raw_text.split()), 120),
        "created_at": created_at,
    }
    link = str(row.get("link") or "").strip()
    if link.startswith("https://"):
        item["link"] = link

    rec_kind = str(recipient_raw.get("kind") or "")
    if rec_kind in ("p2p", "group"):
        item["to_kind"] = rec_kind
    elif state == "choose" and candidates_raw and isinstance(candidates_raw[0], dict):
        cand_kind = str(candidates_raw[0].get("kind") or "")
        if cand_kind in ("p2p", "group"):
            item["to_kind"] = cand_kind

    recipient: dict = {}
    for field, limit in (("name", 80), ("department", 120), ("email", 160)):
        val = _clip_draft_words(str(recipient_raw.get(field) or ""), limit)
        if val:
            recipient[field] = val
    if recipient:
        item["recipient"] = recipient
    # v95: the chat and the person the draft goes to, as the platform names them, so the page's chat area finds the draft for
    # the chat open in it (a plugin's chat row gives the same ids) and the owner confirms it with the chat in view.
    for field, key in (("target_chat_id", "chat_id"), ("target_open_id", "open_id")):
        val = str(recipient_raw.get(key) or "").strip()
        if val and len(val) <= 128 and val.isascii() and not any(ch.isspace() for ch in val):
            item[field] = val

    why = _clip_draft_words(str(row.get("why") or ""), owner_send_records.WHY_CHARS)
    if why:
        item["why"] = why

    if raw_text:
        item["text"] = _clip_draft_words(raw_text, owner_send_records.TEXT_LIMIT)
        item["digest"] = owner_send_records.digest(raw_text)
        blanks = owner_send_records.placeholders(raw_text)
        if blanks:
            item["placeholders"] = blanks[:10]

    reason = _clip_draft_words(str(row.get("reason") or ""), 300)
    if reason:
        item["reason"] = reason

    if state == "choose" and candidates_raw:
        cands = []
        for idx, cand in enumerate(candidates_raw[:DRAFT_PICKS]):
            if not isinstance(cand, dict):
                continue
            name = _clip_draft_words(str(cand.get("name") or ""), 80)
            dept = _clip_draft_words(str(cand.get("department") or ""), 120)
            email = _clip_draft_words(str(cand.get("email") or ""), 160)
            if not name and not email:
                continue
            entry: dict = {"index": idx, "name": name}
            if dept:
                entry["department"] = dept
            if email:
                entry["email"] = email
            cands.append(entry)
        if cands:
            item["candidates"] = cands

    updated_raw = row.get("updated_at")
    if isinstance(updated_raw, (int, float)) and not isinstance(updated_raw, bool) and updated_raw > 0:
        item["updated_at"] = round(updated_raw)

    return item


def later_and_drafts(state, topic) -> dict:
    """A topic's ``revisit`` {at, what, set_at, running, look?, round?, check?, hit?, note?}: its 定时回看
    (core/revisits.py, COVEY_REVISIT=1, state pending or, ``running``, fired: Covey's turn is out), and its
    ``owner_send``: the active 代发 drafts (drafted / choose / unsent / sending, plus recent uncertain within 24 h) with full
    web-confirmation fields (data contract v79), newest first, at most DRAFTS_SHOWN. {} for neither."""
    out = {}
    if revisits.enabled():
        found = revisits.read(state, topic)
        # A topic that may have one only (app/panels/revisits.py may_revisit: a record left from before the topic joined a project is not
        # shown; the Bridge's thread removes it).
        if (found.get("state") in (revisits.PENDING, revisits.FIRED) and isinstance(found.get("due_at"), (int, float))
                and revisit_rules.may_revisit(state, topic, str(found.get("chat_id") or ""))):
            what = cut(revisits.shown_look(found), 200)
            revisit_item: dict = {
                "at": round(found["due_at"]),
                "what": what,
                "set_at": found.get("set_at"),
                "running": found.get("state") == revisits.FIRED,
            }
            raw_look = cut(found.get("look") or "", 200)
            if raw_look and raw_look != what:
                revisit_item["look"] = raw_look
            round_raw = found.get("round")
            if isinstance(round_raw, int) and not isinstance(round_raw, bool) and round_raw > 1:
                revisit_item["round"] = round_raw
            check_raw = found.get("check")
            if isinstance(check_raw, dict) and check_raw.get("run"):
                every_raw = check_raw.get("every")
                every_min = int(every_raw) if isinstance(every_raw, int) and not isinstance(every_raw, bool) and every_raw > 0 else revisit_checks.EVERY_DEFAULT
                check_item: dict = {
                    "every": every_min,
                    "when": "changed" if check_raw.get("when") == revisit_checks.CHANGED else revisit_checks.OK,
                    "run_text": cut(no_paths(history_index.scrub(revisit_checks.shown(check_raw["run"], 2000))), 160),
                    "runs": int(check_raw.get("runs") or 0),
                    "errors": int(check_raw.get("errors") or 0),
                }
                next_raw = check_raw.get("next_at")
                if isinstance(next_raw, (int, float)) and not isinstance(next_raw, bool) and next_raw > 0:
                    check_item["next_at"] = round(float(next_raw))
                last_raw = check_raw.get("last")
                if isinstance(last_raw, dict) and isinstance(last_raw.get("at"), (int, float)) and last_raw["at"] > 0:
                    check_item["last"] = {
                        "at": round(float(last_raw["at"])),
                        "found": str(last_raw.get("found") or ""),
                        "said": cut(no_paths(history_index.scrub(str(last_raw.get("said") or ""))), 120),
                    }
                revisit_item["check"] = check_item
            hit_raw = found.get("hit")
            if isinstance(hit_raw, dict) and hit_raw.get("why"):
                hit_item: dict = {
                    "why": str(hit_raw["why"]),
                    "said": cut(no_paths(history_index.scrub(str(hit_raw.get("said") or ""))), 120),
                }
                if isinstance(hit_raw.get("at"), (int, float)) and not isinstance(hit_raw.get("at"), bool) and hit_raw["at"] > 0:
                    hit_item["at"] = round(float(hit_raw["at"]))
                revisit_item["hit"] = hit_item
            note_raw = cut(found.get("note") or "", 120)
            if note_raw:
                revisit_item["note"] = note_raw
            out["revisit"] = revisit_item
    if owner_send.enabled():
        now = time.time()
        drafts = []
        for row in owner_send_records.topic_records(state, topic):
            status = row.get("status")
            if status not in DRAFT_WAITS:
                continue
            if status == "uncertain":
                ended = row.get("ended_at")
                if isinstance(ended, (int, float)) and not isinstance(ended, bool) and ended > 0 and now - float(ended) > DRAFT_UNCERTAIN_SECONDS:
                    continue
            drafts.append(row)
        if drafts:
            out["owner_send"] = [draft_view(row) for row in drafts[:DRAFTS_SHOWN]]
    return out


DRAFT_WAITS = ("drafted", "unsent", "sending", "uncertain")
DRAFT_STATES = ("drafted", "choose", "unsent", "sending", "uncertain")
DRAFT_UNCERTAIN_SECONDS = owner_send_records.NOTE_HOURS * 3600
DRAFTS_SHOWN = 5
BG_SHOWN = 20
BG_CMD_CHARS = 160
BG_PATH_CHARS = 260
BG_STAT_SECONDS = 15.0  # Refresh stat-only log activity at most once per 15 s for topics with active 长命令.


def bg_commands_of(state, topic, now=None) -> list[dict]:
    """A topic's optional ``bg_commands`` list (data contract v77): active 长命令 with stat-only ``log_activity``
    (never reading log contents) and ``can_stop``. Empty list when none are active or the topic is ineligible."""
    views = bg_commands.list_topic_commands(state, topic, now=now)
    if not views:
        return []
    rows: list[dict] = []
    for view in views[:BG_SHOWN]:
        item = view.item
        act = view.log_activity
        log_act: dict = {"exists": bool(act.exists)}
        if act.exists:
            log_act["size_bytes"] = int(act.size_bytes)
            if act.mtime is not None:
                log_act["mtime"] = round(float(act.mtime), 1)
        cmd_text = " ".join(web_images.scrub(history_index.scrub(item.command_text or " ".join(item.command))).split())
        if len(cmd_text) > BG_CMD_CHARS:
            cmd_text = cmd_text[:BG_CMD_CHARS - 1] + "…"
        log_path = web_images.scrub(item.log_path).strip()
        if len(log_path) > BG_PATH_CHARS:
            log_path = "…" + log_path[-(BG_PATH_CHARS - 1):]
        raw_label = str(item.label or "")
        label_text = raw_label if len(raw_label) <= 80 else raw_label[:79] + "…"
        entry: dict = {
            "id": item.id,
            "kind": item.kind,
            "label": label_text,
            "command": cmd_text,
            "log_path": log_path,
            "log_activity": log_act,
            "started_at": round(float(item.started_at)),
            "state": item.state,
            "can_stop": bool(view.can_stop),
        }
        if item.ended_at is not None and item.ended_at > 0:
            entry["ended_at"] = round(float(item.ended_at))
        if item.rc is not None:
            entry["rc"] = int(item.rc)
        if item.end_reason:
            entry["end_reason"] = str(item.end_reason)
        if item.timeout_hook_seconds and item.timeout_hook_seconds > 0:
            entry["timeout_hook_seconds"] = int(item.timeout_hook_seconds)
        if item.hook_count and item.hook_count > 0:
            entry["hook_count"] = int(item.hook_count)
        if item.last_hook_at is not None and item.last_hook_at > 0:
            entry["last_hook_at"] = round(float(item.last_hook_at))
        if item.hook_due_at is not None and item.hook_due_at > 0:
            entry["hook_due_at"] = round(float(item.hook_due_at))
        rows.append(entry)
    return rows


def topic_view(tone: str, *, kind: str = "topic", board: str | None = None, by_member: bool = False,
               unseen: bool = False) -> dict:
    """Derive the unified workbench ``view`` object from a topic's canonical ``tone`` and board placement.

    Single source of truth shared with the web server and frontend:
    - queued topics count as live and running (group="running");
    - stopped/failed topics never count as unread_result even if unread;
    - project leads waiting or running/queued count as live and participate in counts;
    - a project lead's ``unseen`` (a thread of its project done and not seen) is its unread_result, whatever its own tone
      and group: the project is one 有结果 even while another of its threads runs or the lead asks;
    - group member-initiated topics stay visible in their group without pressing on the owner.
    """
    raw_tone = tone if tone in look.STATES else "idle"
    if kind == "topic" and raw_tone == "stopped" and isinstance(board, str) and board != "stopped":
        display_tone = "cancelled"
    else:
        display_tone = raw_tone
    waiting = display_tone == "waiting"
    stopped_pressing = kind == "topic" and display_tone == "stopped"
    stuck_pressing = kind == "topic" and display_tone == "stuck"
    unread_result = kind == "topic" and display_tone == "result"
    doing = display_tone in ("running", "queued") or (kind != "topic" and display_tone == "stuck")
    if waiting or stopped_pressing or stuck_pressing:
        group = "act"
    elif doing:
        group = "running"
    elif unread_result:
        group = "result"
    else:
        group = "calm"
    pressing = False if by_member else (group == "act")
    out = {
        "tone": display_tone,
        "group": group,
        "pressing": pressing,
        "live": group != "calm",
        "unread_result": unread_result or (kind == "lead" and unseen),
        "sort_key": VIEW_SORT_KEYS.get(display_tone, 8),
    }
    if display_tone != raw_tone:
        out["raw_tone"] = raw_tone
    return out


def unseen_keys(found, cells) -> set:
    """The page's 有结果 of a board look's ``found`` (core/board_read.py unseen, topic -> record): every topic's, and a project's
    (its lead's topic id, a value of ``cells``) only when its thread's result is done: a thread that stopped is 停住了 on its
    own row (core/board_read.py asking), not the project's 有结果."""
    leads = set(cells.values())
    return {topic for topic, record in found.items() if topic not in leads or record.get("status") == "done"}


def board_groups(rows, dismissed, asks=None) -> dict:
    """topic id -> its group on the board (app/panels/pins.py PinnedTopics.look ``rows``, without the topics the owner took off,
    ``dismissed``), as a core/look.py STATES key: waiting, running, stuck, or a result's (stopped, result, done, cancelled).
    A project's thread is its own topic here (the board's row is its project's cell, the record says which thread). The page
    lists 要你处理 by this (data contract v6 ``board``), so a stopped topic the board no longer lists (seen KEEP_SEEN ago,
    taken off with 不管了) is not 停住了 there either: a topic stopped and seen at once must not come back on the page as
    停住了 while the board has let it go.

    停住了 is exactly what ``asks`` (core/board_read.py Asks, whose ``counts`` are the page's numbers) counts: each of its topics,
    though the board's row is its project's cell showing another thread or it ended before the board's rules; and a stopped
    result it leaves out (a project's member its lead is woken for) is on the page as one the board let go, not 停住了.
    2026-11-24 T734: the page said 9 停住了 and drew none, nine members of one project behind their project's cell."""
    stopped = asks.stopped if asks is not None else None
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
            tone = look.record_tone(record, seen=row.get("seen") is not None)
            if tone != "stopped" or stopped is None or topic in stopped:
                out[topic] = tone
    for topic in stopped or ():
        out[str(topic)] = "stopped"
    return out

