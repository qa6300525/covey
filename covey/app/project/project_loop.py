"""Continuing runs and guards of a project (docs/architecture.md 专项, phase 2's P2-6, COVEY_PROJECTS=1): what wakes the lead
when something happened since it last looked, and the mechanical checks that stop a project that runs on by itself.

- ``ProjectLoop`` (app/unified.py PARTS ``project_loop``, a feature object: ``threads()``, none without COVEY_PROJECTS=1): a
  thread that looks at every active project each ``TICK`` seconds. A project with receipts nobody has read (the inbox,
  app/project/project_lead.py) and no lead turn queued, running or waiting for the owner (``lead_busy``: a turn that only waits for
  the answer to its project_ask does not count, W1-A C4 ③) gets one wake-up turn, queued like any message of the lead's
  topic (``enqueue_chat_job``, message id ``lead-<project id>-<n>``, ``n`` kept in the record's ``wakes``) with the source
  ``wake`` (WAVE12 C1: it answers no question the lead waits on, C4 ①). A ``start`` receipt, the owner's choice on a pause
  card (``owner_choice``) and a held question (``question``) always wake (ALWAYS_WAKE); the others only with
  COVEY_PROJECT_AUTOWAKE=1. After a restart the same look finds the receipts on disk again (``take_receipts`` gives
  back what a turn that did not end well had taken). ``lead_free`` tells app/project/triage.py whether the lead can take a member's
  question now; when it cannot, the question goes to the owner at once.
- Guards, any of which pauses the project with ``state_reason`` in ``core/projects.py`` ``GUARD_REASONS`` and wakes it no
  more: the lead's and the members' tokens over COVEY_PROJECT_BUDGET, only when a deployment sets it (``tokens_used`` is added
  once per task by ``after_runner`` all the same, the 专项卡 shows it); ``wake_idle`` for 6 idle wake-ups in a row or 12 in the
  last hour (a completed wake-up that neither changed project state nor watched healthy external progress, ``idle_turn``);
  ``wake_failed`` for 6 consecutive failed wake-ups; ``wake_loop`` for 12 wake-ups within 10 minutes (runaway loop); ``stalled``
  for no task and no receipt for 30 minutes, which first wakes the lead with a ``stalled`` receipt and, as long again with
  nothing moving, pauses (only a project with something to do, ``has_work``, can stall). Healthy multi-line progress has no
  hourly or daily wake cap. The owner's own turn in the lead's topic (``owner_turn``) clears the counts and starts a project a
  guard or the owner's stop paused (a ``tokens`` pause gets a new budget from there, ``token_floor``).
- A project with nothing to do (``has_work``: no task queued, running or waiting for the owner in the lead's or a member's topic, no
  question waiting, no receipt unread) and nothing said or done for COVEY_PROJECT_IDLE_DAYS days (default 7, ``fold``) is
  folded away: PAUSED with ``state_reason`` ``idle`` (``projects.IDLE``) and ``idle`` ({at, days}); no pause card, no question. The owner's own
  turn in the lead's topic, his word in a member's topic (``heard``) or the butler's ``project_send`` (all go through ``reopen``)
  open it again; ``idle_reopened_at`` keeps it from folding again before something has happened. With MAX_ACTIVE projects
  on, a new one (the butler's start, an upgrade, 整理专项's 建 and 拆) first folds the quietest one that rests and has been
  quiet a day (``make_room``) instead of being refused; only when none can be folded is it refused, naming the quietest.
- A project its lead finished (``done``) opens again when the owner speaks to it (``owner_spoke``, ``unfinish``): his turn in
  the lead's topic, the butler's ``project_send``, the web page; there is more to do. His word in a member's topic
  (``heard``) is that topic's and leaves a finished project finished (W2-C; one folded away still opens). ``owner_at``
  keeps when he last spoke in the project, ``owner_lead_at`` when he last spoke to it (app/project/project_tools.py finish_gate).
- With COVEY_PROJECT_ASK=1 a pause a guard made is also put to the owner (``pause``): the record gets ``pause_ask`` ({reason,
  why, at, choice, card}), app/project/project_cards.py sends the card (继续 / 收尾 / 停) and ``answer_pause`` is what a click does
  to the record. A ``tokens`` pause also stops the member topics' running tasks; a wake-guard pause leaves them running; a
  ``stalled`` one has none. 继续 and 收尾 start the project again (``reopen``, what the owner's own turn does too) and leave an
  ``owner_choice`` receipt, which always wakes the lead.
- Receipts: ``after_runner`` (the Bridge, once a task's runner is gone: rule 8 keeps a task process to its own card and
  record) writes ``thread_end`` (the receipt kind keeps its name on disk) for a member's turn that ended and counts the tokens; ``heard`` (the Bridge, on the owner's
  message in a member's topic) writes ``owner_said``; the loop writes ``stalled``; the Bridge's sweep of the held questions (app/project/triage.py, COVEY_PROJECT_TRIAGE=1) writes ``question``.
- A lead that a wake would only see fail on a limit is not woken (``limit_wait``): its latest turn failed on a rate limit,
  a spent quota or a passing server fault and its automatic retry is to come (app/turns/auto_retry.py, at the reset when one is
  known), or none is to come and it ended less than LIMIT_REST ago, or its model draws on a gateway quota that is held
  (core/quota_hold.py), or its latest turns did not start (``backend_down``: its Harness's login check or program failed,
  its task runner did not start), or failed as the next would (``stuck``: a refusal, a model the account cannot use, a
  login, or nothing done at all), and the latest ended less than DOWN_LADDER says ago. The receipts wait in the inbox; the
  retry, or the wake after the wait, reads them all in one turn, as any lead turn takes them. A receipt of the owner's own
  doing that came after that turn (``start``, ``owner_choice``) still wakes it, once.
- A wake-up the owner was not in that fails or is cut off tells him nothing then (``failure_held``): its receipts go back
  and the loop wakes the lead again. Only one he must mend (a login, a model, a refusal, a spent quota, a Harness that does
  not start) is told, once an hour; failures that keep coming end in the wake guard's pause card.
- ``silent`` (app/turns/turn_delivery.py TurnDelivery): the reply of a wake-up turn the owner was not in (``woken``) is not sent,
  done or waiting for the answer to what it asked (its question cards go all the same); its report notes that its style
  lets through (``project_lead.reportable``) go instead, as one message under who says it (``report_out``, W1-A C4: the
  three channels are project_ask, report notes, and the reply only when the owner is there). A member's turn the owner
  waits for (the lead handed it on while he was there) has its result sent to him by its relay (app/butler/relay_targets.py
  awaited_target): a wake-up turn that read only such receipts (its relay read when the lead reports: on its way, sent or
  maybe sent, ``receipt_told``; and consults' ``collab_answered`` ones, which are the integrator's to deliver) sends none of
  its ``thread`` or ``note`` notes (``told_already``): one result, told once; one whose relay failed is the report's to tell.
- 用户在场 (WAVE12 C5) is read in one place: ``woken`` (core/projects.py woken on the job and on its record, ``present``):
  a wake-up is one by its ``wake`` source (or, queued before the stamp, its message id), and the owner is in it once a
  supplement of his is about to go into it (``owner_steered``, written before the supplement is sent and taken back when it
  surely did not go, P1-8) or its source carries his message.
- With 协作 on (COVEY_COLLAB=1, docs/projects.md 负责人对照目标跟进): ordinary receipts that come close together wake the lead
  once (``settling``: it waits until none has come for ``batch_seconds``, at most BATCH_STRETCH times as long; a ``start``,
  the owner's choice, a held question or a 协作 gap wakes at once), and a consult's turn (``collab_ask``, in its 咨询通道)
  has its tokens counted in the project of its collaboration's integrator, else of its helper (``consult_project``), once,
  so consults spend the same budget (COVEY_PROJECT_BUDGET). It still leaves no ``thread_end`` and adds nothing to the library.

- With 话题优先 on (core/topic_first.py, docs/projects.md 回看和叫醒) the lead is woken less: a topic taken in or let go
  (``joined``, ``left``) wakes nobody; the owner's word in a member topic (``owner_said``) wakes it only while another line
  has a turn queued or running (``rousing``); a member's turn that ended waiting for the owner on questions none of which was
  held for the lead (``held_for_lead``) leaves a quiet ``asked``. While a card of the lead's own project_ask still waits, his
  word in a member topic and such an ``asked`` wake it all the same, once a card and topic (``rechecks``, RECHECKED): he may
  have settled the card where he went on talking, and the lead closes it (project_ask_close) or keeps it. A member's turn that
  ended done waits up to GATHER_SECONDS for the other lines still at work (``gathering``, 协作 or not); a failure, a stop, a
  stall, a question, a start or his choice wakes at once. A member's turn whose automatic retry is to come
  (app/turns/auto_retry.py) writes no ``thread_end``: the retry's end does, and one whose retry will not come gets it then
  (``RETRY_HELD``, ``held_ends``); a revisit look that found nothing new (app/panels/revisits.py quiet_turn) writes none.

Rules 1 and 5 (AGENTS.md): records are written under their own lock, nothing is sent to Feishu from under it, and the only
reply that goes out is the saved, authorized one."""
from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path

from covey.app import butler_harness
from covey.app.panels import revisits
from covey.app.turns import auto_retry
from covey.app.project import lead_harness, project_context, project_end, project_lead, triage as triage_flow
from covey.app.artifacts import write_result_file
from covey.core import (avatars, board_read, collab, collab_records, failure, file_cache, project_checklist, projects, quota_hold, topic_first, triage,
                        turn_source, waiting)
from covey.core.checkpoint import read_checkpoint, turn_summary
from covey.core.history_storage import append_history
from covey.core.jobs import (find_job_record, job_field, job_key, job_path, owner_stopped, read_job_record, topic_job_records,
                              update_job_record_if)
from covey.core.loops import Stuck, Worker
from covey.core.state import read_object
from covey.core.statuses import ENDED, NOT_ENDED, OPEN_QUESTIONS, RUNNING, retry_pending, retry_queued
from covey.core.store import directory_store, one_scan
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_label
from covey.core.turn_words import RESULTS

TICK = 10  # Seconds between two looks.
# A look runs in a Worker (core/loops.py). One with no progress (the sweep's next question, a project looked at) in STUCK_SECONDS
# is left behind: an NFS open can hold its thread for good, and with it every wake-up and every hand-over to the owner (T726,
# 2026-11-24: 12:13:14 the sweep wrote a held question's receipt, then nothing until the Bridge restarted at 12:35: no wake,
# and the 12:16:03 deadline passed). The next look runs in a new thread and leaves out the project the old one was stuck on
# while that thread lives; a left-behind look that comes back changes nothing (``behind``).
STUCK_SECONDS = 60
SLOW_SECONDS = 10  # A look that took longer is logged (``project loop slow``), at most once a SLOW_LOG seconds.
SLOW_LOG = 300
MAX_LEFT = 3  # Left-behind looks still stuck: with this many the next waits for one to end, at most LEFT_WAIT seconds.
LEFT_WAIT = 300
START_WAIT = 20  # After the Bridge starts: its own recovery of interrupted turns goes first.
HOUR = 3600
DAY = 24 * HOUR  # Window for matching external topic watch notes.
SUCCESS_ENDS = frozenset({"done", "waiting_user", "continued"})  # Lead wake-up outcomes that finished normally.
PROGRESS_RECEIPTS = frozenset({"thread_end", "external_end", "owner_said", "collab_answered"})
ACTION_REQUIRED_RECEIPTS = frozenset({"stalled", "question", "member_ask"})
# The reply of a wake-up turn reaches no one (T1261: 六成 of a lead's replies, written as a third person's report, came back
# as its own context): a few lines of what it did and what it waits for. What the owner is to read goes by project_note.
WAKE_TEXT = ("[Bridge 唤醒] 收件箱有新回执，用户这一轮不在。按回执决定下一步："
             "要用户定的用 project_ask（出问题卡，任何汇报风格都发），要告诉用户的用 project_note 标 report（Bridge 按汇报风格把原文发给他）。"
             "这一轮的回复不发给用户，只写几行调度记录：调了什么、在等什么，不写给人看的汇报；用户中途插话时回复会发给他，照常对他说。")
# The first turn of a project the owner started or upgraded himself (``started_by``): he is there and waits for its reply.
OWNER_START_TEXT = ("[Bridge 唤醒] 用户刚建了这个专项，在等你的第一轮回复：按收件箱里的开工回执（用户的原话）安排下一步，"
                    "这一轮的回复会发给用户：第一行一句话写怎么拆、先交给了谁，派活一个话题一行。要用户定的事用 project_ask 问他；进展用 project_note 记下。")
TOKEN_JOBS_KEPT = projects.TOKEN_JOBS_KEPT
EXECUTING = frozenset({"running", "cancel_requested"})
COUNTED = ENDED | {"waiting_user"}  # A turn waiting for the owner's answer has used its tokens too.
RECEIPT_ENDS = ("done", "failed", "cancelled")  # What a member's receipt says; an interrupted turn goes on by itself.
SAID = 600  # Characters of the owner's words in an ``owner_said`` receipt.
RECEIPT_CHARS = project_lead.RECEIPT_CHARS  # Shared receipt budget so full-text paths are never chopped off.
END_SUMMARY_CHARS = 600  # Characters of a member's summary kept in a ``thread_end`` receipt.
RETOLD = ("thread",)  # Only single-topic completion recaps are suppressed when the relay already told the owner.
ALWAYS_WAKE = ("start", "owner_choice", "question", "member_ask")  # The receipts that wake the lead without COVEY_PROJECT_AUTOWAKE=1.
CHOICE_RECEIPT = {
    "continue": "用户看了停住的原因（{why}），选了继续：专项已经重新开始，叫醒次数清零。接着按专项状态判断下一步。",
    "finish": "用户看了停住的原因（{why}），选了收尾：这个专项不再开新的话题。请总结做完了什么、还有什么没做完，"
              "用 project_note 标 report 告诉用户，然后调 project_finish（还有话题在做时它会拒绝，等它们结束再收尾）。",
}
# With 协作 on the 收尾 receipt says how the 目标检查表 is left: the owner chose to stop, not that the rest was met. A drop names
# his word for it (W2-C, core/project_checklist.py BASIS): on the pause card that is his choice (CHOICE_BASIS).
CHOICE_CHECKLIST = ("目标检查表里没满足的条目标 dropped，gap 写“用户选了收尾，没做完：还差什么”，evidence 写用户的依据；"
                    "没处理的协作缺口用 close_gaps 写同样的话。不要把没做完的标成 done。")
CHOICE_BASIS = "这次的依据是用户在停住卡上选的收尾：evidence 写 {ref}。"
BATCH_SECONDS = 20
BATCH_STRETCH = 4  # The oldest receipt of a batch waits at most this many windows, however many keep coming.
QUICK_SECONDS = 5  # Urgent receipts (a held question, a 协作 gap) are gathered this long (``settling``, W2-C).
LIMIT_REST = 600  # A lead turn that failed on a limit with no retry to come: the next wake waits this long after it ended.
OWN_WAKES = ("start", "owner_choice", "member_ask")  # The owner's own doing: wakes the lead once even while it waits out a limit.
RETRY_COMING = ("pending", "submitting")  # app/turns/auto_retry.py AUTO_RETRY_TRANSITIONS: the retry has not been queued yet.
# 话题优先 (core/topic_first.py): how the lead is woken less.
QUIET_KINDS = ("joined", "left", "asked")  # Receipts that wake nobody: the lead's next wake-up reads them.
ASKED_TITLES = 4  # Questions an ``asked`` receipt names (话题优先, a question that went to the owner straight: ``asked_receipt``).
# The owner went on in a member topic (his word there, its question put to him straight) while a card of the lead's own
# project_ask still waits: these wake the lead once a card and topic to look at it again (``rechecks``).
RECHECK_KINDS = project_lead.WENT_ON
# The record's ["<token>@<member topic>"]: each card a wake-up was already queued to check against what he said in that
# topic, newest last. One of a release before it holds a bare token: it matches none, so such a card is looked at once more.
RECHECKED = "asks_rechecked"
RECHECKED_KEPT = 60
GATHER_SECONDS = 120  # A member's turn that ended done waits this long at most for the other lines at work (``gathering``).
RETRY_AHEAD = (*RETRY_COMING, "queued")  # A member's failed turn whose retry is to come or is out: its thread_end waits.
RETRY_HELD = "retry_held"  # The record's [{key, topic, at}]: the member turns whose thread_end waits for their retry.
RETRY_HELD_KEPT = 50
COUNCIL_HELD = "council_held"
COUNCIL_HELD_KEPT = 50
TAKEN_OVER = ("manual", "new_message", "stopped")  # app/turns/auto_retry.py CANCELLED: a newer turn went on, or the topic was stopped.
POLICY_TAKEN_OVER = ("manual", "new_message", "owner")  # app/turns/policy_retry.py CANCELLED: newer turn or explicit stop.
DOWN_LADDER = (60, 180, 600)  # The lead's turns that did not start, 1, 2, 3 or more in a row: the next wake waits this long.
# A lead's turn that failed in a way the next one fails the same (``stuck``): a refusal of its content, a model its
# account cannot use, a login or an account block. T872, 2026-11-27: a lead on a model its account had lost woke every
# 10 s, 12 failed turns in two minutes each time, until the wake guard paused the project.
WONT_HEAL = frozenset({"policy_refusal", "model_unavailable", "authentication_error", "model_blocked"})
# A wake-up's failure the owner is told of (``needs_owner``, ``failure_held``): the ones no retry mends, and a spent quota.
OWNER_MENDS = WONT_HEAL | {auto_retry.QUOTA}


def _times(given) -> list:
    return [float(t) for t in given or () if isinstance(t, (int, float)) and not isinstance(t, bool)]


def wakes_of(record) -> dict:
    """The record's ``wakes`` ({count, last_at, streak, recent, idle, idle_recent, failed}) with each missing or invalid
    part at none: ``recent`` tracks wake-ups in ``projects.LOOP_WINDOW`` for runaway loop detection, ``idle`` and
    ``idle_recent`` track genuine idle wake-ups, and ``failed`` tracks consecutive failed wake-ups."""
    given = record.get("wakes") if isinstance(record.get("wakes"), dict) else {}
    number = lambda value: value if type(value) is int and value >= 0 else 0  # noqa: E731
    return {"count": number(given.get("count")), "streak": number(given.get("streak")), "recent": _times(given.get("recent")),
            "last_at": float(given["last_at"]) if isinstance(given.get("last_at"), (int, float)) else 0.0,
            "idle": number(given.get("idle")), "idle_recent": _times(given.get("idle_recent")),
            "failed": number(given.get("failed"))}


def stepped_in(record) -> dict:
    """``record``'s ``wakes`` once someone stepped in (the owner's turn, his word in a member topic, his choice on a pause
    card): every guard counter starts again, the number of the next wake-up goes on."""
    return {**wakes_of(record), "streak": 0, "recent": [], "idle": 0, "idle_recent": [], "failed": 0}


def hold(record, now) -> str:
    """The guard a project is over now ('' for none): ``tokens`` (only with a budget, COVEY_PROJECT_BUDGET),
    ``wake_failed`` (FAIL_WAKES failed wake-ups in a row), ``wake_idle`` (IDLE_WAKES idle wake-ups in a row or
    IDLE_WAKES_HOUR in the last hour), or ``wake_loop`` (LOOP_WAKES wake-ups within LOOP_WINDOW)."""
    floor = record.get("token_floor") if type(record.get("token_floor")) is int else 0
    used = record.get("tokens_used") if type(record.get("tokens_used")) is int else 0
    limit = projects.token_limit()
    if limit and used - floor >= limit:
        return "tokens"
    wakes = wakes_of(record)
    if wakes["failed"] >= projects.FAIL_WAKES:
        return "wake_failed"
    if wakes["idle"] >= projects.IDLE_WAKES or within(wakes["idle_recent"], now) >= projects.IDLE_WAKES_HOUR:
        return "wake_idle"
    if within(wakes["recent"], now, projects.LOOP_WINDOW) >= projects.LOOP_WAKES:
        return "wake_loop"
    return ""


def within(times, now, span=None) -> int:
    """How many of ``times`` are in the hour (or ``span`` seconds) before ``now``."""
    span = HOUR if span is None else span
    return sum(1 for t in times if now - t < span)


def busy_turn(record, key) -> bool:
    """Whether the lead's turn ``key`` changed project state (``record``: the project's): an ``acted`` row (dispatch,
    stop, answer, ask, checklist, goal, memory, style) or a ``notes`` row of its own."""
    return any(isinstance(row, dict) and row.get("job") == key for field in ("acted", "notes") for row in record.get(field) or ())


def watchful_wait(state_dir, record, key) -> bool:
    """Whether a completed wake-up turn ``key`` without write tool calls was a healthy check-and-wait: it consumed fresh
    external progress receipts (without any stall reminder, held question, collab gap, or failed member task) while member
    topics are still running, awaiting retry, armed for revisit, or waiting on the owner."""
    pid = str(record.get("id") or "")
    if not pid:
        return False
    taken = project_lead.taken_receipts(state_dir, pid, key)
    if not taken:
        return False
    saw_progress = False
    for item in taken:
        kind = item.get("kind")
        if kind in ACTION_REQUIRED_RECEIPTS or collab.RECEIPT_WAKES.get(kind) is True:
            return False
        if kind == "thread_end" and receipt_status(state_dir, item) == "failed":
            return False
        if kind in PROGRESS_RECEIPTS:
            saw_progress = True
    if not saw_progress:
        return False
    members = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
    lead = str(record.get("lead_topic_id") or "")
    topics = [lead, *members] if lead else members
    return (bool(record.get(RETRY_HELD)) or open_turns(state_dir, members)
            or has_armed_revisit(state_dir, record) or has_question(state_dir, topics))


def idle_turn(record, key, job, now, waiting=False) -> None:
    """Edit ``record`` in place: the lead's turn ``key`` (its job record ``job``) has ended, counted for the wake-up guard
    (``hold``). A wake-up the owner was in starts every counter again; one he stopped changes nothing. A failed wake-up
    increments ``failed`` (unless an automatic retry is queued or pending) instead of counting as idle; a completed wake-up
    resets ``failed`` and resets ``idle`` when it acted (``busy_turn``) or watched ongoing external progress (``waiting``)."""
    if not projects.woken(job):
        record["wakes"] = stepped_in(record)
        return
    if owner_stopped(job):
        return
    wakes = wakes_of(record)
    status = str(job.get("status") or "")
    if status not in SUCCESS_ENDS:
        if retry_pending(job, include_queued=True):
            return
        record["wakes"] = {**wakes, "failed": wakes["failed"] + 1}
        return
    if busy_turn(record, key) or waiting:
        record["wakes"] = {**wakes, "idle": 0, "failed": 0}
        return
    record["wakes"] = {**wakes, "idle": wakes["idle"] + 1, "failed": 0,
                       "idle_recent": [t for t in wakes["idle_recent"] if now - t < HOUR][-projects.IDLE_WAKES_HOUR:] + [now]}


def record_tokens(record) -> int:
    """A task's tokens: its input (cache included) and output, and its subtasks' (core/trace.py ``turn_usage`` counts them
    so); a count that is not a non-negative int adds nothing."""
    report = record.get("subtask_usage") if isinstance(record.get("subtask_usage"), dict) else {}
    levels = report.get("levels") if report.get("count") and isinstance(report.get("levels"), list) else []
    parts = [record, *(level for level in levels if isinstance(level, dict))]
    return sum(value for part in parts for name in ("input_tokens", "output_tokens")
               if type(value := part.get(name)) is int and value >= 0)


# Receipts that no longer change (project_lead.settled_for_good): taken by a lead turn that ended well and is over, or that the
# owner stopped, or settled by the Bridge (project_lead.take_receipts never takes such a one again). Read once per process
# instead of every TICK: an inbox holds hundreds of them until past project_lead.ARCHIVE_ABOVE they move to its archive.
_settled = {}  # inbox directory -> {file name: receipt}
_settled_lock = threading.Lock()
ARCHIVE_EVERY = 60  # Seconds between two looks at whether a project's inbox has receipts to archive (``ProjectLoop.tidy``).


def inbox(state_dir, project_id) -> list:
    """[(receipt, unread)] of every receipt of the project's inbox, oldest first; ``unread``: no lead turn has read it (or one that
    did not end well took it, unless the owner stopped that one: W2-C, his stop is not undone by the next look). The settled
    ones (``_settled``) are not read again."""
    folder = project_lead.inbox_dir(state_dir, project_id)
    try:
        paths = file_cache.paths(folder, "*.json")
    except OSError:
        return []
    with _settled_lock:
        known = dict(_settled.get(str(folder)) or {})
    found, settled = [], {}
    for path in paths:
        item = known.get(path.name)
        if item is not None:
            settled[path.name] = item
            found.append((item, False))
            continue
        item = read_object(path)
        taker = item.get("taken_by")
        job = (read_job_record(job_path(state_dir, taker)) or {}) if taker else {}
        done = bool(item.get(project_lead.RECEIPT_DONE))  # Settled by the Bridge (project_lead.settle_receipt): read by nobody now.
        if project_lead.settled_for_good(item, job):
            settled[path.name] = item
        # project_lead.took_it with no turn of its own: untaken, or taken by a turn that did not end well and the owner
        # did not stop (``gives_back``).
        found.append((item, bool(item.get("id")) and not done and (not taker or project_lead.gives_back(job))))
    with _settled_lock:
        _settled[str(folder)] = settled  # Only the files still there.
    found.sort(key=lambda pair: project_lead.receipt_order(pair[0]))
    return found


def unread(state_dir, project_id) -> list:
    """The inbox's receipts no lead turn has read (or one that did not end well took), oldest first."""
    return [item for item, fresh in inbox(state_dir, project_id) if fresh]


_memo = threading.local()  # .jobs: {topic: its job records} while ``remembered`` holds (one project's look).


@contextmanager
def remembered():
    """Inside, each topic's job records are read once (``jobs_of``): a project's look asks for the same topics up to five times."""
    before = getattr(_memo, "jobs", None)
    _memo.jobs = {} if before is None else before
    try:
        yield
    finally:
        _memo.jobs = before


def jobs_of(state_dir, topic) -> list:
    """``topic``'s job records, once per ``remembered`` block: the store's own (``readonly``), not copies, as every reader
    of them here only reads them; copying them was most of a look (12-09: 75% of the loop's samples, a project of 200 topics
    copying all their records at each look). Change nothing in them."""
    cache = getattr(_memo, "jobs", None)
    if cache is None:
        return topic_job_records(state_dir, topic, readonly=True)
    if topic not in cache:
        cache[topic] = topic_job_records(state_dir, topic, readonly=True)
    return cache[topic]


def open_turns(state_dir, topics) -> bool:
    """Whether any of ``topics`` has a task not ended: queued, running, or waiting for the owner."""
    return any(record.get("status") in NOT_ENDED for topic in topics for record in jobs_of(state_dir, topic))


ASK_ORIGIN = "project_ask"  # A question record's ``origin`` when the lead asked it with project_ask (app/project/project_tools.py).


def asks_owner(state_dir, record) -> bool:
    """Whether the lead's task ``record`` only waits for the owner's answer to what it asked with project_ask (W1-A C4 ③): it
    is ``waiting_user`` and a question of it still pending says ``origin`` ASK_ORIGIN. Such a turn is over as far as the lead
    goes: it neither holds a wake-up back nor keeps a member's question from the lead."""
    if record.get("status") != "waiting_user":
        return False
    key = str(record.get("key") or job_key(record.get("message_id"), record.get("job_id")))
    return any(True for _ in directory_store(Path(state_dir) / "questions").query(
        status="pending", where=lambda row: row.get("job_key") == key and row.get("origin") == ASK_ORIGIN, readonly=True))


def lead_busy(state_dir, lead) -> bool:
    """Whether the lead's topic ``lead`` has a turn that keeps a wake-up back: one queued, running or waiting for the owner,
    but not one that only waits for the answer to a project_ask question (``asks_owner``): the owner may take his time, and
    the receipts and the members' questions meanwhile go to the lead as ever (W1-A C4 ③)."""
    return any(record.get("status") in NOT_ENDED and not asks_owner(state_dir, record) for record in jobs_of(state_dir, lead))


def lead_free(state_dir, record, now=None) -> bool:
    """Whether the lead of the project ``record`` can take a member's question now (app/project/triage.py ``_route``, W1-A C4 ③): no
    turn of it busy (``lead_busy``), no guard over it (``hold``) and no wait for a limit or a backend down (``limit_wait``).
    When it cannot, the question goes to the owner at once instead of waiting its three minutes for a lead that will not
    come. Never raises: False when the record or the lead's turns cannot be read (the owner's card is the safe answer); a
    wait that cannot be worked out (the lead's topic.json unreadable) holds nothing, as before W1-A (the three minutes do)."""
    try:
        now = time.time() if now is None else now
        lead = str(record.get("lead_topic_id") or "")
        if not lead or record.get("state") != projects.ACTIVE or lead_busy(state_dir, lead) or hold(record, now):
            return False
    except Exception:  # noqa: BLE001 - see above
        return False
    try:
        return not limit_wait(state_dir, record, [], now)[0]
    except Exception:  # noqa: BLE001 - see above
        return True


triage_flow.LEAD_FREE = lead_free  # app/project/triage.py _route asks it (it may not import this module: no import cycle).


def has_question(state_dir, topics) -> bool:
    """Whether any of ``topics`` has an open question waiting on the owner or unconfirmed delivery."""
    store = directory_store(Path(state_dir) / "questions")
    for topic in topics:
        rows = [row for _, row in store.query(topic_id=topic, status=OPEN_QUESTIONS, readonly=True)]
        if rows and waiting.waiting_on((), rows).party in (waiting.OWNER, waiting.UNCERTAIN):
            return True
    return False


def open_checklist_work(record) -> list[str]:
    """Open checklist items whose next step is not waiting on the owner, so an active project with unfinished non-owner
    work does not rest silently forever."""
    found = []
    for item in project_checklist.items(record):
        if item.get("state") == project_checklist.OPEN and item.get("waiting_on") != project_checklist.OWNER:
            item_id = str(item.get("id") or "")
            title = str(item.get("title") or "").strip()
            if not title:
                title = str(item.get("criterion") or "").strip()
            found.append(f"{item_id}（{cut(title, 20)}）" if title and title != item_id else item_id)
    return [name for name in found if name]


def has_armed_revisit(state_dir, record) -> bool:
    """Whether any member topic of ``record`` has an active revisit timer armed."""
    from covey.core import revisits as revisit_records

    for topic in record.get("threads") or ():
        if isinstance(topic, str) and revisit_records.read(state_dir, topic).get("state") in (
                revisit_records.PENDING, revisit_records.FIRED):
            return True
    return False


def has_work(state_dir, record, pending) -> bool:
    """Whether ``record``'s project has something to do: a task queued, running or waiting for the owner in the lead's or a member's
    topic, a question waiting for an answer, open non-owner checklist items, or a receipt other than the stall reminder."""
    topics = [str(record.get("lead_topic_id") or ""), *(topic for topic in record.get("threads") or () if isinstance(topic, str))]
    return (open_turns(state_dir, topics) or has_question(state_dir, topics)
            or bool(open_checklist_work(record)) or any(item.get("kind") != "stalled" for item in pending))


def movable(state_dir, topics, pending, record=None) -> bool:
    """Whether the project has work the lead or the Bridge can move: a task queued, a receipt (``pending``: the unread ones)
    other than the stall reminder, or open non-owner checklist items with no pending user question and no armed member revisit."""
    if any(item.get("kind") != "stalled" for item in pending):
        return True
    if any(job.get("status") == "queued" for topic in topics for job in jobs_of(state_dir, topic)):
        return True
    if record is not None and open_checklist_work(record):
        return not has_question(state_dir, topics) and not has_armed_revisit(state_dir, record)
    return False


def running_turns(state_dir, topics) -> bool:
    """Whether any of ``topics`` has a task executing (one still queued or waiting for the owner's answer is work that is not moving)."""
    return any(record.get("status") in EXECUTING for topic in topics for record in jobs_of(state_dir, topic))


def last_activity(state_dir, record, receipts) -> float:
    """When something last happened in the project that was not the lead's own wake-up: a member's task or the lead's
    turn the owner started ending, a receipt other than ``stalled`` coming in, the project beginning."""
    lead = str(record.get("lead_topic_id") or "")
    times = [float(record.get("created_at") or 0)]
    for topic in (lead, *(record.get("threads") or ())):
        for job in jobs_of(state_dir, topic):
            if topic == lead and projects.woken(job):
                continue
            times.append(board_read.ended_at(job))
    times += [float(item.get("at") or 0) for item in receipts if item.get("kind") != "stalled"]
    return max(times)


def receipts(state_dir, project_id) -> list:
    """Every receipt of the project's inbox, read or not: a member's end the lead has read is activity all the same."""
    return [item for item, _ in inbox(state_dir, project_id)]


def resting(state_dir, record, pending) -> bool:
    """Whether ``record``'s project has nothing the lead or the Bridge could move: nothing to do, or only the owner's answer
    awaited (``ProjectLoop.look`` folds such a one away after the idle days, ``rest``)."""
    if record.get(RETRY_HELD) or record.get(COUNCIL_HELD):
        return False  # 话题优先: a member turn's end still waits for its retry or an active council.
    topics = [str(record.get("lead_topic_id") or ""), *(record.get("threads") or ())]
    return not has_work(state_dir, record, pending) or not (running_turns(state_dir, topics) or movable(state_dir, topics, pending, record))


def quiet_since(state_dir, record) -> float:
    """When something last happened in the project, its opening again after a fold counted (what the idle days run from)."""
    return max(last_activity(state_dir, record, receipts(state_dir, record["id"])), float(record.get("idle_reopened_at") or 0))


# Making room for a new project when MAX_ACTIVE are on (``make_room``): the quietest active project that has rested this
# long is folded away now instead of after the idle days, so a project that has gone still does not keep a new one out.
ROOM_IDLE = 86400
QUIETEST_SHOWN = 3  # The quietest projects a refusal names, for the owner to wrap up or stop.
Room = namedtuple("Room", "ok folded words")  # ok: a new project may begin; folded: the name of the one folded for it; words: why not.


def quietest(state_dir, now=None) -> list:
    """[(seconds quiet, record, whether it rests)] of the active projects (``quiet_since``, ``resting``), the quietest
    first: what ``make_room`` folds and what a refusal names."""
    now = time.time() if now is None else now
    found = []
    for record in projects.records(state_dir, readonly=True):
        if projects.state_of(record) != projects.ACTIVE:
            continue
        found.append((now - quiet_since(state_dir, record), record, resting(state_dir, record, unread(state_dir, record["id"]))))
    return sorted(found, key=lambda item: item[0], reverse=True)


def room_possible(state_dir, now=None) -> bool:
    """Whether a new project could begin, without changing anything: fewer than MAX_ACTIVE are on, or one of them could be
    folded away for it (what a proposal of 整理专项 asks before it is shown)."""
    if projects.active_count(state_dir) < projects.MAX_ACTIVE:
        return True
    return any(rests and quiet >= ROOM_IDLE and not projects.is_pinned(record)
               for quiet, record, rests in quietest(state_dir, now))


def make_room(state_dir, log=None, now=None) -> Room:
    """Whether a new project may begin. Fewer than MAX_ACTIVE on: yes. Else the quietest active project that rests and has been
    quiet ROOM_IDLE at least is folded away as the idle fold does it (PAUSED, ``idle`` with ``by`` "room" and the days it
    rested; its card becomes 收起 and new work opens it again), and its name is in ``folded``. None to fold: ``words`` says
    so and names the quietest ones, for the owner to wrap up or stop. Records only (rule 1): the caller writes the new
    project after."""
    if not projects.enabled() or projects.active_count(state_dir) < projects.MAX_ACTIVE:
        return Room(True, "", "")
    now = time.time() if now is None else now
    ranked = quietest(state_dir, now)
    for quiet, record, rests in ranked:
        if not rests or quiet < ROOM_IDLE or projects.is_pinned(record):
            continue
        days, done = max(1, int(quiet // 86400)), []

        def change(data):
            if data.get("state") != projects.ACTIVE or projects.is_pinned(data):
                return
            data["state"], data["state_reason"] = projects.PAUSED, projects.IDLE
            data["idle"] = {"at": now, "days": days, "by": "room"}
            data.pop("stall", None)
            done.append(True)
        try:
            projects.update(state_dir, record["id"], change)
        except (KeyError, ValueError, OSError):
            continue
        if done:
            if log is not None:
                log(f"project folded away to make room project={str(record['id'])[:8]} days={days}")
            return Room(True, cut(record.get("name"), 30) or "专项", "")
    named = "、".join(f"「{cut(record.get('name'), 20) or '专项'}」（{quiet_words(quiet)}没有动静）"
                     for quiet, record, _ in ranked[:QUIETEST_SHOWN])
    return Room(False, "", f"已经有 {projects.MAX_ACTIVE} 个专项在做，都还有事在做或刚动过，没有能收起腾位置的"
                           + (f"；最久没动静的是{named}，收尾或停掉一个就能再开" if named else ""))


def quiet_words(seconds) -> str:
    """How long a project has been quiet, in the owner's words: N 天, else N 小时, else 不到 1 小时."""
    seconds = max(0, int(seconds))
    if seconds >= 86400:
        return f"{seconds // 86400} 天"
    return f"{seconds // 3600} 小时" if seconds >= 3600 else "不到 1 小时"


def room_words(room) -> str:
    """The sentence a new project's answer adds when ``make_room`` folded a project away for it; '' when none was."""
    return f"为腾位置收起了最久没动静的专项「{room.folded}」，有新的事它会自动展开。" if room.folded else ""


def semantic_report_rows(record, key) -> list:
    """All ``project_note(report=True)`` rows of the lead's turn ``key`` regardless of Feishu dedup (``told_already``),
    so the web lead room keeps the lead's report body instead of collapsing it into ``event="wake"``."""
    return [row for row in (record.get("notes") or ())
            if isinstance(row, dict) and row.get("job") == key and row.get("report") is True
            and str(row.get("text") or "").strip()]


def split_report_rows(state_dir, project_id, record, key, taken=None) -> tuple[list, list]:
    """Split a lead turn's reportable notes into ``(feishu_rows, deduped_rows)``:
    ``feishu_rows`` are delivered to Feishu (unchanged ``told_already`` behavior); ``deduped_rows`` are semantically
    ``report=True`` notes skipped on Feishu because the member topic already relayed to the owner. ``taken``: the receipts the
    turn took when the caller has them (app/web/web_collect.py reads them for every turn of a build at once), else read
    here once, and only when a RETOLD note asks."""
    rows = [row for row in semantic_report_rows(record, key)
            if project_lead.reportable(record.get("style"), row.get("kind"))]
    if not any(row.get("kind") in RETOLD for row in rows):
        return rows, []
    taken = project_lead.taken_receipts(state_dir, project_id, key) if taken is None else taken
    if told(state_dir, taken):
        told_labels = set()
        for item in taken:
            label = str(item.get("label") or "").strip()
            if not label and item.get("thread"):
                label = str(topic_label(Path(state_dir), str(item["thread"])) or "").strip()
            if label:
                told_labels.add(label.upper())
            if item.get("kind") == collab.RECEIPT_ANSWERED:
                told_labels.update(match.upper() for match in TOPIC_REF_RE.findall(str(item.get("text") or "")))
        kept, deduped = [], []
        for row in rows:
            if row.get("kind") not in RETOLD:
                kept.append(row)
                continue
            mentioned = {match.upper() for match in TOPIC_REF_RE.findall(str(row.get("text") or ""))}
            if mentioned and not mentioned.issubset(told_labels):
                kept.append(row)
            else:
                deduped.append(row)
        return kept, deduped
    return rows, []


def report_rows(state_dir, project_id, record, key, taken=None) -> list:
    """The report notes of the lead's turn ``key`` that go to the owner (``report_out``): ``report`` true and of a kind the
    project's style lets through (project_lead.reportable), the RETOLD ones left out only when they merely retell the
    topics already relayed or answered in this turn's taken receipts (``told_already``): a note that explicitly reports
    another member topic is kept. ``taken``: as ``split_report_rows``'s."""
    return split_report_rows(state_dir, project_id, record, key, taken)[0]


def web_report_info(state_dir, project_id, record, key, taken=None) -> tuple[bool, bool]:
    """``(has_semantic_report, feishu_deduped)`` for the lead's turn ``key`` on the web workbench:
    any ``project_note(report=True)`` keeps the turn as ``role="agent"`` even when Feishu deduped it. ``taken``: as
    ``split_report_rows``'s; without it the receipts the turn took are read here once, and only when a RETOLD note asks."""
    sem = semantic_report_rows(record, key)
    if taken is None and any(row.get("kind") in RETOLD for row in sem):
        taken = project_lead.taken_receipts(state_dir, project_id, key)
    if report_rows(state_dir, project_id, record, key, taken):
        return True, False
    if not sem:
        return False, False
    _, deduped_rows = split_report_rows(state_dir, project_id, record, key, taken)
    deduped = bool(deduped_rows) or any(row.get("feishu_deduped") is True for row in sem)
    return True, deduped


def reported(state_dir, topic_id, key) -> bool:
    """Whether the turn ``key`` of the lead topic ``topic_id`` recorded a report note that goes to the owner (``report_rows``):
    its project's style lets it through and, a ``thread`` or ``note`` one (RETOLD), the owner was not sent the member's result
    itself (``told_already``). What a wake-up turn changed (``acted``) no longer counts (W1-A C4): the owner hears of a
    wake-up only through its report notes (``report_out``) and its questions (project_ask). The web page shows such a turn's
    reply by it (app/web/web_collect.py)."""
    found = projects.topic_project(state_dir, str(topic_id or ""))
    record = projects.read_record(state_dir, found.id) if found is not None else {}
    return found is not None and bool(report_rows(state_dir, found.id, record, key))


def present(state_dir, job) -> bool:
    """Whether the owner's words went into ``job`` (a job or its record) as it ran (``projects.OWNER_PRESENT``, on the job
    or, as a task runner's job has it, on its record: ``owner_steered`` writes it in the Bridge, before the supplement
    goes, P1-8), or its record is of a turn he is in all the same (``projects.woken`` false: his message in a wake-up's
    source, WAVE12 C5). Never raises."""
    if job_field(job, projects.OWNER_PRESENT) is True:
        return True
    try:
        record = read_job_record(job_path(Path(state_dir), job_key(job_field(job, "message_id"), job_field(job, "job_id"))))
    except (OSError, ValueError):
        return False
    return isinstance(record, dict) and (record.get(projects.OWNER_PRESENT) is True
                                         or projects.wake_turn(record) and not projects.woken(record))


def woken(state_dir, job) -> bool:
    """Whether ``job`` is a lead's wake-up turn the owner was not in (``projects.woken``, with its record read: ``present``):
    the one read of 用户在场 (WAVE12 C5) for ``silent``, app/web/web_collect.py and, on the record, app/butler/relay_targets.py."""
    return projects.woken(job) and not present(state_dir, job)


def owner_steered(state_dir, job, log=None) -> bool:
    """The owner's words go into ``job``, a supplement it is about to take (app/steer/steering.py deliver_steer: his message in the
    topic, the butler's project_send, the web page). A project lead's wake-up turn is his now (W0-2): its record says
    ``owner_present``, so its reply is sent (``silent``) and what it hands out relays as his turn's does, and the wake-ups
    count afresh (``owner_spoke``), as his own turn's would. Written before the supplement is sent (P1-8: a turn that took it
    and ended at once was judged a wake-up the owner was not in, its reply held back and no new turn queued); one that then
    does not go is taken back (``owner_unsteered``). Whether this call wrote the mark (False for any other job, or one marked
    already). Never raises."""
    try:
        message, topic = str(job_field(job, "message_id")), str(job_field(job, "topic_id"))
        if not projects.enabled() or not projects.wake_turn(job) or job_field(job, projects.OWNER_PRESENT) is True:
            return False
        if not projects.is_lead_topic(state_dir, topic, str(job_field(job, "chat_id")) or None):
            return False
        if present(state_dir, job):
            return False
        update_job_record_if(Path(state_dir), job_key(message, job_field(job, "job_id")), lambda current: True,
                             **{projects.OWNER_PRESENT: True})
        if not isinstance(job, dict):
            setattr(job, projects.OWNER_PRESENT, True)
        found = projects.topic_project(state_dir, topic)
        if found is not None:
            projects.update(state_dir, found.id, owner_spoke)
        return True
    except (KeyError, ValueError, OSError, AttributeError, TypeError) as exc:
        if log is not None:
            log(f"owner presence not noted job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


def owner_unsteered(state_dir, job, log=None) -> None:
    """Take back the mark ``owner_steered`` wrote for a supplement that then surely did not go into ``job`` (refused, not
    ready: rule 6, nothing was sent). The wake-up counts it reset stay reset: the owner did speak. Never raises."""
    try:
        update_job_record_if(Path(state_dir), job_key(str(job_field(job, "message_id")), job_field(job, "job_id")),
                             lambda current: current.get(projects.OWNER_PRESENT) is True, **{projects.OWNER_PRESENT: False})
        if not isinstance(job, dict):
            setattr(job, projects.OWNER_PRESENT, False)
    except (KeyError, ValueError, OSError, AttributeError, TypeError) as exc:
        if log is not None:
            log(f"owner presence not taken back job=#{job_field(job, 'job_id')}: {type(exc).__name__}")


QUIET_ENDS = ("done", "waiting_user")  # The ends of a wake-up turn whose reply is held back (``silent``).


def _wake_delivery_completed(job, turn) -> bool:
    if (turn.status not in QUIET_ENDS or getattr(turn, "verified_delivery", None) is None
            or getattr(turn.verified_outcome, "status", "") != "completed"):
        return False
    return not (turn.status == "waiting_user" and getattr(job, "paused_question_delivery", None) is not None)


def silent(delivery) -> bool:
    """Whether the reply of the turn ``delivery`` (app/turns/turn_delivery.py TurnDelivery) is not to be sent (W1-A C4 ④): the turn
    is a wake-up the owner was not in (``woken``: none of his supplements went into it, W0-2 and P1-8), done with its saved
    reply or waiting for the answer to what it asked (project_ask: the questions still go out as cards, through
    TurnDelivery.deliver_questions, and a card that does not go says so as any does). Its reply stays saved and counts as
    delivered, so nothing redelivers it and no recovery card offers it again; what the owner is to hear of it are its report
    notes (``report_out``). A wake-up that failed is not hidden; nor one paused on a native question of its Harness, whose
    words carry that question. Never raises."""
    job, turn = delivery.job, delivery.turn
    try:
        if projects.enabled() and woken(delivery.ctx.state_dir, job) and _wake_delivery_completed(job, turn):
            return True
        from covey.app import lane_routing
        if lane_routing.should_suppress_dm(delivery.ctx.state_dir, job) and _wake_delivery_completed(job, turn):
            return True
        return False
    except Exception as exc:  # noqa: BLE001 - the reply goes out as an owner's turn's does
        delivery.runtime.log(f"wake-up reply not held back job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


def should_report_out(delivery) -> bool:
    """Whether ``report_out`` should deliver ``project_note(report=True)`` notes for ``delivery``: any completed
    background wake-up turn (not an owner-start turn), including one that flipped to ``owner_present`` after a
    mid-turn supplement so report notes already written before the interruption are never silently dropped."""
    job, turn = delivery.job, delivery.turn
    try:
        if not projects.enabled() or not projects.wake_turn(job) or turn_source.origin(job).get("message_id"):
            return False
        return _wake_delivery_completed(job, turn)
    except Exception as exc:  # noqa: BLE001 - falls back to lead_quiet alone
        delivery.runtime.log(f"wake-up report check failed job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


REPORT_HEAD = "专项「{name}」负责人："  # What the lead's report notes of a wake-up turn go out under (``report_out``).


def report_body(record, rows, key) -> str:
    """The notes of a wake-up turn's report ``rows`` as the lead wrote them, their lines kept: one alone; several of
    one line each a list; several of which one has lines a block each, a blank line between. Who says them is the card's
    speaker row (``report_card``) or REPORT_HEAD (``report_text``)."""
    texts = [str(row.get("text") or "").strip() for row in rows]
    if len(texts) == 1:
        return texts[0]
    if any("\n" in text for text in texts):
        return "\n\n".join(texts)
    return "\n".join(f"- {text}" for text in texts)


def report_text(record, rows, key) -> str:
    """A wake-up turn's report as Markdown (what goes when its card does not): REPORT_HEAD, then ``report_body``, from the next
    line when it is more than one line (several notes, or one with lines: a list it opens with must start a line)."""
    body = report_body(record, rows, key)
    lines = len(rows) > 1 or "\n" in str(rows[0].get("text") or "").strip() if rows else False
    return REPORT_HEAD.format(name=str(record.get("name") or "")) + ("\n" if lines else "") + body


def report_card(delivery, record, rows, key, top) -> dict | None:
    """The card a wake-up turn's report goes as (``report_out``), in the look of a lead's answer card (cards/review.py
    answer_card; docs/ui.md 说话人: a speaker's card opens with its row, not as Markdown with none): at the top level
    (``top``) the lead's row (TurnDelivery.ask_block "report": its picture, "**专项名 · 负责人** 主动来汇报 · 09:40") over
    ``report_body``, else ``report_text`` alone; the chat list previews REPORT_HEAD and the first note's lead, and the T
    numbers of the chat's topics are links (app/turns/saved_send.py linked). None when it cannot be made or would not fit one card
    message: the report then goes as ``report_text``, as before. Never raises."""
    from covey.app.turns import saved_send
    from covey.cards.elements import item, note, text_button
    from covey.cards.project_card import SEND_LABEL, TALK_KIND
    from covey.cards.review import answer_card, answer_lead
    from covey.cards.ui import ASK_META
    from covey.feishu.message_request import optimize_markdown

    try:
        ask = delivery.ask_block("report") if top else None
        spoken = isinstance(ask, dict) and isinstance(ask.get(ASK_META), dict)
        body = report_body(record, rows, key) if spoken else report_text(record, rows, key)
        head = REPORT_HEAD.format(name=str(record.get("name") or ""))
        lead = answer_lead(str(rows[0].get("text") or ""))
        pid = str(record.get("id") or "")
        tail = ([item(note("回复这张卡，就是直接跟负责人说"),
                      text_button(SEND_LABEL, {"kind": TALK_KIND, "project_id": pid}))] if pid else ())
        built = answer_card(optimize_markdown(body, step_headings=False), head + lead if lead else head.rstrip("："), tail,
                            [ask] if spoken else [])
        return None if built is None else saved_send.linked(delivery.ctx, str(delivery.job.chat_id or ""), built)
    except Exception as exc:  # noqa: BLE001 - the report goes as Markdown
        delivery.runtime.log(f"lead report card unavailable job=#{job_field(delivery.job, 'job_id')}: {type(exc).__name__}")
        return None


def report_out(delivery) -> bool:
    """A wake-up turn whose reply is held back (``silent``) sends its report notes (``report_rows``) to the owner as one
    message, where the reply would have gone (W1-A C4: the report channel), once (key ``lead-report-<任务键>``): its card
    (``report_card``), ``report_text`` when Feishu refuses the card or there is none. The card is the turn's answer message
    (``delivery.answer_message``, the job's ``answer_message_id``): a 专项卡 its turn finished links to it
    (app/project/project_cards.py finishing_answer). Nothing when there is no note: a turn that only did things tells nobody. Called
    by app/turns/turn_delivery.py TurnDelivery.deliver outside any lock (rule 1). Whether a message went; never raises."""
    job, ctx = delivery.job, delivery.ctx
    try:
        if not projects.enabled():
            return False
        found = projects.topic_project(ctx.state_dir, str(job.topic_id or ""))
        if found is None or found.role != projects.LEAD:
            return False
        key = job_key(job.message_id, job.job_id)
        record = projects.read_record(ctx.state_dir, found.id)
        rows, deduped = split_report_rows(ctx.state_dir, found.id, record, key)
        if deduped:
            deduped_ids = {str(item.get("id") or "") for item in deduped if item.get("id")}
            if deduped_ids:
                def mark_deduped(data):
                    for note in data.get("notes") or ():
                        if isinstance(note, dict) and str(note.get("id") or "") in deduped_ids:
                            note["feishu_deduped"] = True
                projects.update(ctx.state_dir, found.id, mark_deduped, stamp=False)
        if not rows:
            return False
        from covey.core import memory_words, placement

        # What the owner reads of each note (display only, the record keeps the lead's words): titles for memory short codes,
        # in the card's title and its Markdown alike (core/memory_words.py for_chat).
        rows = [{**row, "text": memory_words.for_chat(str(row.get("text") or ""), ctx.state_dir, job.chat_id)} for row in rows]

        top = placement.plan(ctx.state_dir, job).row.answer == placement.TOP
        where = delivery.top_ctx() if top else ctx
        card, carded = report_card(delivery, record, rows, key, top), []
        sent = bool(delivery.send_text(where, job.chat_id, report_text(record, rows, key), f"lead-report-{key}",
                                       **({"card": card, "on_card": carded.append} if card is not None else {})))
        if carded and not getattr(delivery, "answer_message", ""):
            delivery.answer_message = carded[0]
        delivery.runtime.log(f"lead report {'sent' if sent else 'not sent'} job=#{job.job_id} notes={len(rows)}"
                             f" card={'yes' if carded else 'no'}")
        return sent
    except Exception as exc:  # noqa: BLE001 - the notes stay on the 专项卡
        delivery.runtime.log(f"lead report failed job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


# What the Bridge sees.

def owner_turn(state_dir, topic_id, chat_id, message_id) -> None:
    """``enqueue_chat_job`` of a turn in a lead's topic the owner started (or the butler for them: any message id that is
    not a wake-up's): the counts of wake-ups start again, and a project a guard (or the owner's stop) paused is active
    again, and so is one its lead finished (``owner_spoke``). A ``tokens`` pause starts a new budget at the tokens used so
    far. Never raises."""
    try:
        if not projects.enabled() or projects.is_wake(message_id) or not projects.is_lead_topic(state_dir, topic_id, chat_id):
            return
        found = projects.topic_project(state_dir, topic_id)
        before = projects.read_record(state_dir, found.id)
        updated = projects.update(state_dir, found.id, owner_spoke)
        if before and projects.state_of(before) not in (projects.ACTIVE, projects.PAUSED):
            avatars.reopen_lead(state_dir, str(updated.get("chat_id") or chat_id or ""), found.id)
    except (KeyError, ValueError, OSError):
        return


def owner_spoke(record) -> None:
    """Edit ``record`` in place: the owner spoke to the project (his turn in the lead's topic or a supplement of his to its
    turn, the butler's ``project_send``, the web page, his click on its pause card; not his word in a member's topic,
    ``heard``). ``owner_at`` and ``owner_lead_at`` say when (app/project/project_approvals.py spoke_since, app/project/project_tools.py
    finish_gate), a project its lead finished is open again (``unfinish``), and whatever ``reopen`` opens opens."""
    record["owner_at"] = record["owner_lead_at"] = time.time()
    unfinish(record)
    reopen(record)


REOPENS_KEPT = 10  # The record's ``reopened`` rows kept.


def unfinish(record) -> None:
    """Edit ``record`` in place: a project its lead finished (``done``) is active again (a finished
    project the owner speaks in opens again, as a folded one does). ``reopened`` keeps when and what the finish had said, for the
    lead's next turn (app/project/project_lead.py state_pack); the finish's turn and conclusion are forgotten, and the card that had
    shrunk to one line is drawn whole again in place (app/project/project_cards.py). A record in any other state is left alone."""
    if record.get("state") != projects.DONE:
        return
    rows = record.get("reopened")
    rows = record["reopened"] = rows if isinstance(rows, list) else []
    rows.append({"at": time.time(), "job": str(record.get("state_job") or ""), "summary": cut(str(record.get("state_reason") or ""), 200)})
    del rows[:-REOPENS_KEPT]
    for name in ("state_job", "conclusion_message_id", "stall_paused"):
        record.pop(name, None)
    record["state"], record["state_reason"] = projects.ACTIVE, ""
    card = record.get("card")
    if isinstance(card, dict) and card.get("closed"):
        card["closed"], card["digest"] = False, ""
        card.pop("settled_at", None)


def reopen(record) -> None:
    """Edit ``record`` in place (``projects.update``'s ``change``): the counts of wake-ups start again, the stall reminder is
    forgotten, any unanswered pause ask is retired so a future stall issues a fresh card, and a project a guard (or the
    owner's stop) paused is active again; a ``tokens`` pause gets a new budget from the tokens used so far."""
    record["wakes"] = stepped_in(record)
    record.pop("stall", None)
    record.pop("stall_paused", None)
    ask = record.get("pause_ask")
    if isinstance(ask, dict) and not ask.get("choice"):
        card = ask.get("card") if isinstance(ask.get("card"), dict) else {}
        if card.get("message_id") and not card.get("closed"):
            ask["reopened"] = True  # Keeps card info so ProjectCards.ask still closes the old Feishu card.
        else:
            record.pop("pause_ask", None)
    if record.get("state") == projects.PAUSED and record.get("state_reason") in projects.RESUMABLE:
        if record.get("state_reason") == "tokens":
            record["token_floor"] = int(record.get("tokens_used") or 0)
        if record.get("state_reason") == projects.IDLE:
            record.pop("idle", None)
            record["idle_reopened_at"] = time.time()
        record["state"], record["state_reason"] = projects.ACTIVE, ""


def reset_wakes(state_dir, project_id) -> None:
    """Reset the consecutive wake-up streak for an owner-configured scheduled topic opening in ``project_id``
    (app/scheduled_topics.py), so recurring unattended runs do not accumulate into DEFAULT_WAKES=30. Never raises."""
    def change(data):
        data["wakes"] = {**wakes_of(data), "streak": 0, "recent": []}
        data.pop("stall", None)
        if projects.folded(data):
            reopen(data)
    try:
        projects.update(state_dir, project_id, change)
    except (KeyError, ValueError, OSError):
        return


def answer_pause(state_dir, project_id, choice, message="", now=None) -> str:
    """What a click on the pause card (``pause_ask``, cards/project_card.py ask_card) does to the record, once and under the
    record's lock: 'ok' with the choice kept in ``pause_ask`` (``continue`` and ``finish`` start the project again,
    ``reopen``; ``stop`` leaves it paused with the owner's stop as the reason, and after a ``tokens`` pause the new budget it will start with), else why not: 'none' (no pause was put to the
    owner), 'answered' (a choice was made already), 'stale' (the click is on another pause's card), 'moved' (the project
    is not paused for that reason any more: the owner's own turn, the lead, a stop got there first)."""
    outcome = []

    def change(record):
        ask = record.get("pause_ask") if isinstance(record.get("pause_ask"), dict) else None
        card = ask.get("card") if ask and isinstance(ask.get("card"), dict) else {}
        if ask is None:
            return outcome.append("none")
        if ask.get("choice"):
            return outcome.append("answered")
        if message and card.get("message_id") and card["message_id"] != message:
            return outcome.append("stale")
        if record.get("state") != projects.PAUSED or record.get("state_reason") != ask.get("reason"):
            return outcome.append("moved")
        ask["choice"], ask["chosen_at"] = choice, time.time() if now is None else now
        if choice == "stop":
            record["state_reason"] = projects.OWNER_STOP
            if ask.get("reason") == "tokens":
                record["token_floor"] = int(record.get("tokens_used") or 0)  # Started again later, it has a budget (as ``reopen`` gives).
        else:
            owner_spoke(record)  # His click: a project 整理专项 made may be finished from here (project_finish's gate).
        outcome.append("ok")
    projects.update(state_dir, project_id, change)
    return outcome[0]


def pause_receipt(state_dir, project_id, choice, ask) -> None:
    """The lead's receipt of the owner's choice on the pause card ``ask`` (``pause_ask``): ``owner_choice``, which wakes it; 继续 and
    收尾 only, a stop leaves none. A ``tokens`` pause that asked the member topics' tasks to stop says so, and that 继续 does not
    start them again: the lead hands them their work again."""
    if choice not in CHOICE_RECEIPT:
        return
    text = CHOICE_RECEIPT[choice].format(why=str(ask.get("why") or ""))
    if ask.get("reason") == "tokens" and type(ask.get("halted")) is int and ask["halted"] > 0:
        text += f"停住时有 {ask['halted']} 个话题的任务被请停了，不会自己接着做；要接着做的用 project_topic_send 再交给它们。"
    if choice == "finish" and turn_source.enabled():
        ref = project_checklist.pause_ref(ask)
        text += CHOICE_CHECKLIST + (CHOICE_BASIS.format(ref=ref) if ref else "")
    project_lead.add_receipt(state_dir, project_id, "owner_choice", text)


def resume(state_dir, project_id, chat_id="") -> str:
    """继续 from outside the pause card (the 看板's block of a project a guard paused, cards/board.py PROJECT_GO_KIND): what the
    pause card's 继续 does. With the pause put to the owner and not answered (``pause_ask``, COVEY_PROJECT_ASK=1) it is that
    answer (``answer_pause``: the card then becomes "你选了继续"), else the owner's word (``owner_spoke``: active again, the
    wake-ups counted afresh, a ``tokens`` pause with a new budget); either way the lead's ``owner_choice`` receipt wakes it.
    'ok', else why not: 'none' (no such project in ``chat_id``), 'moved' (no guard's pause to go on from any more: the owner's
    own turn, the lead or a stop got there first)."""
    record = projects.read_record(state_dir, str(project_id or ""))
    if not record or (chat_id and record.get("chat_id") != chat_id):
        return "none"
    if not projects.halted(record):
        return "moved"
    ask = record.get("pause_ask") if isinstance(record.get("pause_ask"), dict) else None
    try:
        if ask is not None and not ask.get("choice") and ask.get("reason") == record.get("state_reason"):
            outcome = answer_pause(state_dir, project_id, "continue")
            if outcome == "ok":
                pause_receipt(state_dir, project_id, "continue",
                              (projects.read_record(state_dir, project_id) or {}).get("pause_ask") or ask)
            return outcome if outcome in ("ok", "none") else "moved"
        reason, moved = str(record.get("state_reason") or ""), []

        def change(data):
            if not projects.halted(data):
                return moved.append(True)
            owner_spoke(data)
            if data.get("state") == projects.PAUSED:  # A reason ``reopen`` does not know (a newer release's guard): his click.
                data["state"], data["state_reason"] = projects.ACTIVE, ""
        projects.update(state_dir, project_id, change)
    except KeyError:  # Gone since it was read.
        return "none"
    except ValueError:  # Moved on to a state its pause cannot go on from.
        return "moved"
    if moved:
        return "moved"
    pause_receipt(state_dir, project_id, "continue", {"reason": reason, "why": projects.REASON_WORDS.get(reason, reason)})
    return "ok"


def idle_words(seconds) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60} 分钟" if seconds >= 120 else f"{seconds} 秒"


def pause_words(record, reason, now, idle=0) -> str:
    """Why a guard paused ``record`` in a sentence for the owner (the pause card, cards/project_card.py ask_card)."""
    if reason == "tokens":
        limit = projects.token_limit()  # 0 once the budget is gone again: an older pause is still worded.
        return f"token 用到上限 {projects.count_words(limit)}" if limit else "token 用到上限"
    if reason in projects.WAKE_REASONS:
        wakes = wakes_of(record)
        if reason == "wake_failed" or (reason == "wakes" and wakes["failed"] >= projects.FAIL_WAKES):
            return f"负责人连续 {wakes['failed']} 轮唤醒都失败了"
        if reason == "wake_idle" or (reason == "wakes" and (
                wakes["idle"] >= projects.IDLE_WAKES or within(wakes["idle_recent"], now) >= projects.IDLE_WAKES_HOUR)):
            if wakes["idle"] >= projects.IDLE_WAKES:
                return f"负责人连续 {wakes['idle']} 轮唤醒都在空转，没派活、没更新进度，也没有话题在推进"
            idle_hour = within(wakes["idle_recent"], now)
            return f"负责人最近 1 小时里有 {idle_hour} 轮唤醒都在空转，没有实质推进"
        if reason == "wake_loop" or (reason == "wakes" and within(wakes["recent"], now, projects.LOOP_WINDOW) >= projects.LOOP_WAKES):
            burst = within(wakes["recent"], now, projects.LOOP_WINDOW)
            return f"负责人最近 {projects.LOOP_WINDOW // 60} 分钟里连续被唤醒 {burst} 轮，疑似陷入死循环"
        return projects.REASON_WORDS.get(reason, "触发了唤醒保护")
    return f"{idle_words(idle)}没有进展"


def heard(state_dir, topic_id, text) -> None:
    """The owner wrote ``text`` in the topic ``topic_id`` (app/app.py handle_event): a member of a project gets an
    ``owner_said`` receipt, the wake-ups in a row start again (someone stepped in), and a project folded away is open again.
    His word is that topic's (W2-C): a project its lead finished stays finished (it opened again before, and its lead's
    next wake-up finished it once more; the receipt waits for the lead's next turn if he opens it), and the lead's finish
    gate does not take it as his word to the project (``owner_lead_at``). Never raises."""
    try:
        if not projects.enabled() or not projects.is_member_topic(state_dir, topic_id):
            return
        found = projects.topic_project(state_dir, topic_id)
        record = projects.read_record(state_dir, found.id)
        if record.get("state") not in (projects.ACTIVE, projects.PAUSED, projects.DONE):
            return
        label = topic_label(Path(state_dir), topic_id) or topic_id[:8]
        project_lead.add_receipt(state_dir, found.id, "owner_said", f"用户在 {label} 里说：{cut(text, SAID)}", thread=topic_id)
        def change(data):
            data["owner_at"] = time.time()
            if projects.folded(data):
                reopen(data)  # A project folded away for being idle: his word opens it again.
            data["wakes"] = stepped_in(data)
        projects.update(state_dir, found.id, change)
    except (KeyError, ValueError, OSError):
        return


def count_tokens(state_dir, project_id, key, used, also=None) -> bool:
    """``used`` tokens of the task ``key`` added to the project's ``tokens_used``, once a task (``token_jobs``), and ``also``
    (an edit of the record, or None) done in the same write that first time; whether this was the first time."""
    first = []

    def change(data):
        counted = data.get("token_jobs") if isinstance(data.get("token_jobs"), list) else []
        if key in counted:
            return
        counted.append(key)
        data["token_jobs"] = counted[-TOKEN_JOBS_KEPT:]
        data["tokens_used"] = int(data.get("tokens_used") or 0) + used
        if also is not None:
            also(data)
        first.append(True)
    projects.update(state_dir, project_id, change)
    return bool(first)


def consult_project(state_dir, record) -> str:
    """The project a consult's turn (``collab_ask``, ``record`` its job record) spends the budget of: its collaboration's
    integrator's, else the helper it asked's, as they are now (core/projects.py topic_project; a lead's topic only when it is
    the lead's); '' for none (the collaboration is gone, neither is in a project)."""
    source = turn_source.of(record) or {}
    found = collab_records.read(state_dir, str(source.get("collab") or ""))
    if not found:
        return ""
    ask = collab_records.ask_of(found, str(source.get("ask") or ""))
    chat = str(found.get("chat_id") or "")
    for key in ((found.get("integrator") or {}).get("key"), ask.get("to")):
        place = projects.topic_project(state_dir, str(key or ""))
        if place is not None and (place.role != projects.LEAD or projects.is_lead_topic(state_dir, key, chat)):
            return place.id
    return ""


def consult_tokens(log, state_dir, job) -> None:
    """A consult's turn that ended (协作 ``collab_ask``, in a 咨询通道): its tokens counted once in its project
    (``consult_project``), so asking one another spends the same budget as working. No receipt, nothing in the library:
    its collaboration tells the lead (app/collab/collab_flow.py)."""
    key = job_key(str(job_field(job, "message_id")), job_field(job, "job_id"))
    record = find_job_record(Path(state_dir), key) or {}
    if str(record.get("status") or "") not in COUNTED or turn_source.kind(record) != turn_source.ASK:
        return
    project = consult_project(state_dir, record)
    if project and count_tokens(state_dir, project, key, record_tokens(record)):
        log(f"project tokens of a consult counted project={project[:8]} job=#{record.get('job_id')}")


def after_runner(log, state_dir, job) -> None:
    """The Bridge, once ``job``'s run has ended (app/butler/butler_relay.py after_runner): a task of a project's lead or one of its
    threads has its tokens added once to ``tokens_used``, and a member's turn that ended says so in a ``thread_end`` receipt
    ("T12 的任务 #41 做完：<turn_summary>（全文 <path>）": its number, status, what became of it, where its whole reply is).
    That whole reply, however short, is kept first (C7: app/artifacts.py write_result_file, ``result-files/<key>.md``, an
    over-long one its runner sent as a file stays as it is) and noted in the library (app/project/project_context.py
    result_to_library). A lead's turn is counted for the wake-up guard in the same write (``idle_turn``). A consult's turn of 协作 has its tokens counted in its collaboration's project
    (``consult_tokens``) and nothing else. Never raises."""
    try:
        topic, chat = str(job_field(job, "topic_id")), str(job_field(job, "chat_id"))
        if not projects.enabled() or not topic:
            return
        if collab.is_channel(topic):
            return consult_tokens(log, state_dir, job)
        found = projects.topic_project(state_dir, topic)
        key = job_key(str(job_field(job, "message_id")), job_field(job, "job_id"))
        record = find_job_record(Path(state_dir), key) or {}
        status = str(record.get("status") or "")
        if status not in COUNTED or not turn_source.behavior(record).own_delivery:
            return  # Nor a 协作 ask's turn: its collaboration writes the lead's receipt (app/collab/collab_flow.py), no thread_end.
        is_lead = found is not None and found.role == projects.LEAD
        is_member = found is not None and found.role == projects.MEMBER
        whole = ""
        from covey.app.panels import bg_commands

        held = status in RECEIPT_ENDS and topic_first.enabled() and retry_pending(record, include_queued=True)
        quiet = (status in RECEIPT_ENDS and not held and topic_first.enabled()
                 and (revisits.quiet_turn(state_dir, record) or bg_commands.quiet_turn(state_dir, record)))
        if found is not None and not (is_lead and not projects.is_lead_topic(state_dir, topic, chat)):
            proj = projects.read_record(state_dir, found.id)
            if not proj:
                return
            ended = is_member and status in RECEIPT_ENDS
            taken_over = (
                retry_queued(record)
                or bool(record.get("retried_by"))
                or record.get("auto_retry_note") in TAKEN_OVER
                or record.get("policy_retry_note") in POLICY_TAKEN_OVER
            )
            from covey.core import model_council as core_council
            active_cids = core_council.active_council_ids(state_dir, topic) if (ended and not held and not quiet) else []
            council_id = active_cids[-1] if active_cids else ""
            council_live = bool(council_id)
            whole = kept_reply(log, state_dir, found.id, topic, key, record) if ended else ""  # Whether or not it is the first look.
            # Write the deterministic thread_end receipt before marking token_jobs so a crash between the two
            # never permanently drops the receipt, and a turn first counted as waiting_user still emits thread_end
            # when it later reaches a terminal status.
            if ended and not (held or quiet or taken_over or council_live):
                end_receipt(state_dir, found.id, topic, key, record, whole)
            # Compute healthy check-and-wait outside the project record lock (no disk I/O under the lock).
            waiting_ok = (is_lead and projects.woken(record) and not owner_stopped(record) and status in SUCCESS_ENDS
                          and watchful_wait(state_dir, proj, key))
            guard = (lambda data: idle_turn(data, key, record, time.time(), waiting=waiting_ok)) if is_lead else None
            if ended and held:
                guard = lambda data: hold_end(data, key, topic, time.time())  # noqa: E731
            elif ended and council_live:
                guard = lambda data: hold_council_end(data, key, topic, time.time(), council_id=council_id)  # noqa: E731
            first = count_tokens(state_dir, found.id, key, record_tokens(record), also=guard)
            if first and ended and (held or quiet or council_live):
                why_hold = "its retry is to come" if held else "a quiet look" if quiet else "a multi-model council started"
                log(f"project receipt held job=#{record.get('job_id')}: {why_hold}")
            elif (first and is_member and status == "waiting_user" and topic_first.enabled()
                  and not held_for_lead(state_dir, topic, record.get("job_id"))):
                asked_receipt(state_dir, found.id, topic, record)  # 话题优先: the lead knows what the owner was asked.
            if ended and not council_live and proj.get(COUNCIL_HELD):
                release_council_ends(state_dir, topic_id=topic, project_id=found.id, log=log)
            if first and is_member:
                project_context.turn_to_library(state_dir, found.id, topic, record, log)  # COVEY_PROJECT_MEMORY=1: its artifacts and delivery.
        if not is_lead and status in RECEIPT_ENDS and not held and not quiet:
            notify_external_watchers(log, state_dir, topic, chat, record, whole or str(record.get("result_file_path") or ""))
    except KeyError:
        return  # The project's record is gone.
    except Exception as exc:  # noqa: BLE001 - the task's end does not depend on it
        log(f"project receipt after job #{job_field(job, 'job_id')} failed: {type(exc).__name__}")


def _watching_projects(state_dir, chat, topic, label, now) -> list[dict]:
    """Active projects in ``chat`` that do not own ``topic`` yet explicitly reference ``label`` (e.g. T99) in an open
    non-owner checklist item or in their latest recent note while no member topic is running."""
    if not re.fullmatch(r"T\d+", label):
        return []
    pat = re.compile(rf"(?<![A-Za-z0-9]){re.escape(label)}(?![0-9])", re.IGNORECASE)
    found = []
    for proj in projects.records(state_dir, chat, readonly=True):
        if proj.get("state") != projects.ACTIVE:
            continue
        threads = [t for t in proj.get("threads") or () if isinstance(t, str)]
        if topic == proj.get("lead_topic_id") or topic in threads:
            continue
        matched = False
        for item in project_checklist.items(proj):
            if item.get("state") in (project_checklist.OPEN, project_checklist.BLOCKED) and item.get("waiting_on") != project_checklist.OWNER:
                haystack = " ".join((str(item.get("topic") or ""), *(str(t) for t in item.get("topics") or ()),
                                     str(item.get("gap") or "")))
                if pat.search(haystack):
                    matched = True
                    break
        if not matched and not open_turns(state_dir, threads):
            notes = proj.get("notes") or ()
            last = notes[-1] if notes and isinstance(notes[-1], dict) else {}
            if last and now - float(last.get("at") or 0) <= DAY and pat.search(str(last.get("text") or "")):
                matched = True
        if matched:
            found.append(proj)
    return found


def notify_external_watchers(log, state_dir, topic, chat, record, whole="") -> int:
    """Write one ``external_end`` receipt to each active project watching external topic ``topic`` when a turn ends."""
    label = topic_label(Path(state_dir), topic)
    if not label:
        return 0
    watchers = _watching_projects(state_dir, chat, topic, label, time.time())
    if not watchers:
        return 0
    status = str(record.get("status") or "")
    job_tag = f"#{record.get('job_id')}"
    checkpoint = str(record.get("checkpoint_path") or "")
    cp = read_checkpoint(Path(checkpoint)) if checkpoint else {}
    head = f"关注的外部话题 {label} 的任务 {job_tag} {RESULTS.get(status, status)}"
    tail = f"（全文 {whole}）" if whole else ""
    room = max(80, min(END_SUMMARY_CHARS, RECEIPT_CHARS - len(head) - len(tail) - 2))
    said = turn_summary(record, cp, room)
    body = head + (f"：{said}" if said else "") + tail
    sent = 0
    for proj in watchers:
        pid = proj["id"]
        if any(item.get("kind") == "external_end" and item.get("thread") == topic and job_tag in str(item.get("text") or "")
               for item in receipts(state_dir, pid)):
            continue
        project_lead.add_receipt(state_dir, pid, "external_end", body, thread=topic)
        log(f"project external watch notified project={pid[:8]} topic={label} job={job_tag}")
        sent += 1
    return sent


def end_receipt_id(key: str) -> str:
    """Deterministic inbox receipt id derived from a member job key so retried receipt writes stay idempotent."""
    return "end-" + hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:16]


def end_receipt(state_dir, project_id, topic, key, record, whole) -> dict:
    """The ``thread_end`` receipt of the member turn ``key`` (``record``, ended): "T12 的任务 #41 做完：<turn_summary>（全文 <path>）",
    ``whole`` where its whole reply is kept ('' for none)."""
    status = str(record.get("status") or "")
    checkpoint = str(record.get("checkpoint_path") or "")
    cp = read_checkpoint(Path(checkpoint)) if checkpoint else {}
    head = f"{topic_label(Path(state_dir), topic) or topic[:8]} 的任务 #{record.get('job_id')} {RESULTS.get(status, status)}"
    artifacts = [str(item) for item in (cp.get("artifacts") or ()) if item][:2] if isinstance(cp, dict) else []
    art_note = f"；产物：{'、'.join(artifacts)}" if artifacts else ""
    tail = f"（全文 {whole}）" if whole else ""
    room = max(80, min(END_SUMMARY_CHARS, RECEIPT_CHARS - len(head) - len(art_note) - len(tail) - 2))
    said = turn_summary(record, cp, room)
    body = head + (f"：{said}" if said else "") + art_note + tail
    return project_lead.add_receipt(state_dir, project_id, "thread_end", body, thread=topic,
                                    relayed=relayed_to_owner(state_dir, key),
                                    receipt_id=end_receipt_id(key), job=key)


def held_for_lead(state_dir, topic, job_id) -> bool:
    """With 专项的问题分流 on, whether a question of ``topic``'s turn ``job_id`` was held for the lead (core/triage.py ``of``:
    held, then answered by it or handed on): its ``question`` receipt told the lead already. One the owner's by its kind, or
    asked while the lead was busy, went to him straight and was not; with the triage off none is."""
    if not triage.enabled():
        return False
    return any(True for _ in directory_store(Path(state_dir) / "questions").query(
        topic_id=topic, where=lambda row: str(row.get("job_id")) == str(job_id) and bool(triage.of(row)), readonly=True))


def asked_receipt(state_dir, project_id, topic, record) -> dict:
    """话题优先: the member turn ``record`` ended waiting for the owner's answer, its question cards went to the owner
    straight (none held for the lead, ``held_for_lead``); an ``asked`` receipt tells the lead what was asked, "T12 的任务 #41
    在等用户回答：<the questions' titles>", for its next wake-up to weigh against the other lines. It wakes no one
    (QUIET_KINDS) unless a card of the lead's own project_ask still waits (``rechecks``)."""
    checkpoint = str(record.get("checkpoint_path") or "")
    found = read_checkpoint(Path(checkpoint)) if checkpoint else {}
    asked = found.get("questions") if isinstance(found, dict) else None
    titles = [cut(str(item.get("header") or item.get("question") or ""), 60) for item in asked or () if isinstance(item, dict)]
    titles = [title for title in titles if title][:ASKED_TITLES]
    head = f"{topic_label(Path(state_dir), topic) or topic[:8]} 的任务 #{record.get('job_id')} 在等用户回答"
    said = "；".join(titles) or (str(found.get("question") or "").strip() if isinstance(found, dict) else "")
    return project_lead.add_receipt(state_dir, project_id, "asked", head + (f"：{cut(said, 300)}" if said else ""), thread=topic)


def hold_end(data, key, topic, now) -> None:
    """话题优先: the member turn ``key`` of ``topic`` noted in the record's RETRY_HELD (one entry a turn, the newest kept): its
    ``thread_end`` waits for its automatic retry (``ProjectLoop.held_ends``)."""
    held = [item for item in data.get(RETRY_HELD) or () if isinstance(item, dict) and item.get("key") != key]
    data[RETRY_HELD] = (held + [{"key": key, "topic": topic, "at": now}])[-RETRY_HELD_KEPT:]


def hold_council_end(data, key, topic, now, *, council_id: str = "") -> None:
    held = [item for item in data.get(COUNCIL_HELD) or () if isinstance(item, dict) and item.get("key") != key]
    entry = {"key": key, "topic": topic, "at": now}
    if council_id:
        entry["council_id"] = str(council_id)
    data[COUNCIL_HELD] = (held + [entry])[-COUNCIL_HELD_KEPT:]


def _council_launched_synthesis(state: Path, topic: str, held_at: float, *, council_id: str = "") -> bool:
    """Whether the bound council (or, for legacy entries without ``council_id``, a council from this turn's window)
    actually enqueued a main-model synthesis job."""
    from covey.core import model_council as core_council
    from covey.core.jobs import topic_job_records

    cid = str(council_id or "").strip()
    if cid:
        rec = core_council.load_council(state, topic, cid)
        if not isinstance(rec, dict):
            return False
        sjid = str(rec.get("synth_job_id") or "").strip()
        if not sjid:
            return False
        jobs = topic_job_records(state, topic)
        return any(str(r.get("job_id") or "") == sjid for r in jobs)

    councils = core_council.list_councils(state, topic)
    if not councils:
        return False
    jobs_cache: list[dict] | None = None
    for rec in councils:
        sjid = str(rec.get("synth_job_id") or "").strip()
        if not sjid:
            continue
        ts = float(rec.get("updated_at") or rec.get("created_at") or 0.0)
        if held_at > 0 and ts > 0 and ts < held_at - 60.0:
            continue
        if jobs_cache is None:
            jobs_cache = topic_job_records(state, topic)
        if any(str(r.get("job_id") or "") == sjid for r in jobs_cache):
            return True
    return False


def release_council_ends(state_dir, *, topic_id: str = "", project_id: str = "", log=None) -> int:
    """Atomically release member ``thread_end`` receipts that waited for an active council once that council
    reaches a terminal state without starting a main-model synthesis turn. Idempotent across concurrent callers."""
    if not projects.enabled() or not state_dir:
        return 0
    from covey.core import model_council as core_council

    state = Path(state_dir)
    pid = str(project_id or "").strip()
    tid_filter = str(topic_id or "").strip()
    if not pid:
        if not tid_filter:
            return 0
        found = projects.topic_project(state, tid_filter)
        if found is None or found.role != projects.MEMBER:
            return 0
        pid = found.id
    record = projects.read_record(state, pid)
    if not record or not record.get(COUNCIL_HELD):
        return 0
    ready_keys: set[str] = set()
    for item in record.get(COUNCIL_HELD) or ():
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "")
        topic = str(item.get("topic") or "")
        if not key or not topic:
            continue
        if tid_filter and topic != tid_filter:
            continue
        cid = str(item.get("council_id") or "").strip()
        still_active = (
            core_council.is_council_active(state, topic, cid)
            if cid
            else core_council.topic_council_active(state, topic)
        )
        if not still_active:
            ready_keys.add(key)
    if not ready_keys:
        return 0
    mine: list[dict] = []

    def change(data):
        kept = []
        for item in data.get(COUNCIL_HELD) or ():
            key = str(item.get("key") or "") if isinstance(item, dict) else ""
            (mine if key in ready_keys else kept).append(item)
        if kept:
            data[COUNCIL_HELD] = kept
        else:
            data.pop(COUNCIL_HELD, None)

    try:
        projects.update(state, pid, change)
    except KeyError:
        return 0
    emitted = 0
    for item in mine:
        key = str(item.get("key") or "")
        topic = str(item.get("topic") or "")
        held_at = float(item.get("at") or 0.0)
        cid = str(item.get("council_id") or "").strip()
        job = find_job_record(state, key) if key else None
        if not job:
            continue
        if _council_launched_synthesis(state, topic, held_at, council_id=cid):
            continue
        whole = kept_reply(log or (lambda _m: None), state, pid, topic, key, job)
        end_receipt(state, pid, topic, key, job, whole)
        emitted += 1
        if callable(log):
            log(f"project receipt released after council ended job=#{job.get('job_id')} topic={topic[-8:]}")
    return emitted


def kept_reply(log, state_dir, project_id, topic, key, record) -> str:
    """Where the member turn ``key``'s whole reply is kept (C7: app/artifacts.py write_result_file, written once; an
    over-long one its runner sent as a file stays as it is), noted in the project's library; '' without a reply or when it
    could not be written (logged)."""
    try:
        path = write_result_file(state_dir, key, record.get("final_text"))
    except Exception as exc:  # noqa: BLE001 - the receipt goes all the same, without the path
        log(f"project result file of job #{record.get('job_id')} failed: {type(exc).__name__}")
        return ""
    if path is None:
        return ""
    project_context.result_to_library(state_dir, project_id, topic, record, path, log)
    return str(path)


# The states of a member turn's relay (app/butler/relay_send.py) in which its result reaches the owner, or may have: on its way
# (``pending`` in the merge window, ``submitting``), ``sent``, or ``uncertain`` (it may have arrived and is never sent again
# by itself). ``failed`` and ``unsent`` did not: the lead's report of it is then the owner's way to hear it (§5.4 R3).
RELAY_TOLD = frozenset({"pending", "submitting", "sent", "uncertain"})
PENDING_STALE = 180  # A pending merged relay older than this (well past MERGE_SECONDS=20 / flush_stale=40s) is stale.
RECEIPT_JOB = re.compile(r"的任务 #(\d+) ")  # The task number in a ``thread_end`` receipt's head (``after_runner``).
TOPIC_REF_RE = re.compile(r"(?<![A-Za-z0-9])T\d+(?![0-9])", re.IGNORECASE)


def _relay_record(state_dir, key) -> dict:
    from covey.app.butler.relay_send import relay_path

    return read_object(relay_path(state_dir, key))


def _relay_delivered(saved: dict) -> bool:
    state = str(saved.get("state") or "")
    if state == "pending":
        at = saved.get("at")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and time.time() - float(at) > PENDING_STALE:
            return False
    return state in RELAY_TOLD


def relay_state(state_dir, key) -> str:
    """The state of the member turn ``key``'s relay record ('' for none)."""
    return str(_relay_record(state_dir, key).get("state") or "")


def relayed_to_owner(state_dir, key) -> bool:
    """Whether the member's turn ``key`` has its conclusion or stop going, or gone, to the owner's top level (RELAY_TOLD):
    by its task runner before the runner ended, or by the Bridge after it (app/butler/butler_relay.py: a turn the owner waits for,
    app/butler/relay_targets.py awaited_target; a merged relay waits ``pending`` a moment first; a stale pending record past
    PENDING_STALE is not counted as delivered)."""
    return _relay_delivered(_relay_record(state_dir, key))


def receipt_job(state_dir, item) -> str:
    """The task key of the member turn a ``thread_end`` receipt ``item`` is of: its ``job`` when it has one, else its topic's
    task of the number its head names ('' when none is found)."""
    given = item.get("job")
    if isinstance(given, str) and given:
        return given
    found, thread = RECEIPT_JOB.search(str(item.get("text") or "")), str(item.get("thread") or "")
    if found is None or not thread:
        return ""
    number = int(found.group(1))
    for record in topic_job_records(Path(state_dir), thread, readonly=True):
        if str(record.get("job_id") or "") == str(number):
            return str(record.get("key") or job_key(record.get("message_id"), record.get("job_id")))
    return ""


def receipt_told(state_dir, item) -> bool:
    """Whether the owner gets the result of the member turn the ``thread_end`` receipt ``item`` is of from its relay: its relay
    record read now (``relayed_to_owner``), not what it said when the receipt was written (§5.4 R3: a relay merged a moment
    later, or the Bridge's own once the runner is gone; one that failed or went stale is not); without a record, what the
    receipt says (``relayed``)."""
    key = receipt_job(state_dir, item)
    if key:
        saved = _relay_record(state_dir, key)
        if str(saved.get("state") or ""):
            return _relay_delivered(saved)
    return item.get("relayed") is True


def told_already(state_dir, project_id, key) -> bool:
    """Whether every receipt the lead's turn ``key`` read is of a member's turn whose result the owner gets from its relay
    (``receipt_told``, read when the lead reports: W1-A C4), or a consult's (``collab_answered``: its integrator delivers what
    came of it, the lead only reads it): a ``thread`` or ``note`` report of that turn would tell him the same again, so it is
    not sent (``report_rows``)."""
    return told(state_dir, project_lead.taken_receipts(state_dir, project_id, key))


def told(state_dir, taken) -> bool:
    """``told_already`` of the receipts ``taken`` a lead turn took."""
    return bool(taken) and all(item.get("kind") == "thread_end" and receipt_told(state_dir, item)
                               or item.get("kind") == collab.RECEIPT_ANSWERED for item in taken)


# The loop.

class ProjectLoop:
    """The feature object: the thread that wakes leads and applies the guards. ``env``: app/butler/butler_env.py ButlerEnv (the Harness
    apps, the state directory)."""
    name = "project_loop"

    def __init__(self, runtime, env, stop=None) -> None:
        """``stop``: app/project/project_clicks.py ``stop_tasks`` (it imports this module, so the wiring hands it over); none, no task is stopped."""
        self.runtime, self.env, self.stop = runtime, env, stop
        triage_flow.attach(env)  # app/clicks/interaction.py tells a wired project loop by it (app/project/triage.py ENV).
        self.worker, self.left = None, []  # The Worker the looks run in; the left-behind ones still stuck.
        self.stuck = {}  # project id -> the thread of a left-behind look stuck on it: the project is left out while it lives.
        self.generation = 0  # Moves on when a look is left behind; a look of an older one changes nothing (``behind``).
        self.mine = threading.local()  # .generation of the look this thread runs.
        self.at, self.moved, self.slowest, self.slow_logged = "", 0.0, ("", 0.0), 0.0
        self.waiting = {}  # project id -> (why, until) of the wake held back last (``waits``): logged once.
        self.enqueue_waits = {}  # project id -> (failures, until, failed_at) after ``enqueue`` returned False.
        self.tidied = {}  # project id -> when its inbox was last looked at for receipts to archive (``tidy``).

    def threads(self):
        return ((self.name, self.run),) if projects.enabled() else ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        while not self.runtime.shutdown.is_set():
            self.step()
            self.runtime.shutdown.wait(TICK)

    def step(self, now=None) -> None:
        """One look (``tick``) in the Worker, left behind when it has not moved in STUCK_SECONDS. Never raises."""
        if self.worker is None:
            self.worker = Worker(f"{self.name}-step")
        generation, began = self.generation, time.monotonic()
        self.moved, self.at, self.slowest = began, "", ("", 0.0)
        try:
            self.worker.call(lambda: self.tick(now, generation), STUCK_SECONDS, lambda: self.moved)
        except Stuck as stuck:
            return self.leave_behind(stuck.trace)
        except Exception as exc:  # noqa: BLE001 - the next look runs all the same
            self.runtime.log(f"{self.name} step failed: {type(exc).__name__}")
        took = time.monotonic() - began
        if took >= SLOW_SECONDS and time.monotonic() - self.slow_logged >= SLOW_LOG:
            self.slow_logged = time.monotonic()
            where, longest = self.slowest
            self.runtime.log(f"project loop slow: a look took {took:.0f} s, the longest part {longest:.0f} s at {where or '?'}")

    def leave_behind(self, trace="") -> None:
        """The look stuck: its thread is left to it, the project it was at left out while that thread lives, and the next look runs
        in a new Worker (after waiting for one of MAX_LEFT left-behind ones to end, LEFT_WAIT seconds at most). ``trace``: where the
        stuck thread was (core/loops.py Stuck), at the end of the log line."""
        old, at = self.worker, self.at
        self.generation += 1
        self.left = [worker for worker in (*self.left, old) if worker.thread.is_alive()]
        self.stuck = {pid: thread for pid, thread in self.stuck.items() if thread.is_alive()}
        if at.startswith("project:"):
            self.stuck[at.split(":", 1)[1]] = old.thread
        self.runtime.log(f"project loop stuck: a look has not moved in {STUCK_SECONDS} s, at: {at or 'its start'}; "
                         f"left behind ({len(self.left)} so far)" + (f"; thread {trace}" if trace else ""))
        began = time.monotonic()
        while len(self.left) >= MAX_LEFT and time.monotonic() - began < LEFT_WAIT and not self.runtime.shutdown.wait(10):
            self.left = [worker for worker in self.left if worker.thread.is_alive()]
        if len(self.left) >= MAX_LEFT:
            self.runtime.log(f"project loop: {len(self.left)} left-behind looks still stuck after {LEFT_WAIT} s; going on in a new thread")
        self.worker = Worker(f"{self.name}-step")

    def behind(self) -> bool:
        """Whether this thread's look was left behind (``leave_behind``): what it read is old, a newer look does the work."""
        return getattr(self.mine, "generation", self.generation) != self.generation

    def going(self, at) -> bool:
        """A part of the look done: progress for the Worker's watch (``moved``), and whether to go on (not ``behind``). A left-behind
        look touches nothing of the current one's."""
        if self.behind():
            return False
        now = time.monotonic()
        if now - self.moved > self.slowest[1]:
            self.slowest = (self.at, now - self.moved)
        self.moved, self.at = now, at
        return not self.behind()

    def tick(self, now=None, generation=None) -> None:
        """One look at every active project (``generation``: the look's, ``step``; none, the current one). The lead of an
        active or paused one is brought to the butler's setting first (``follow``)."""
        if not projects.enabled() or not self.env.state_dir:
            return
        self.mine.generation = self.generation if generation is None else generation
        now = time.time() if now is None else now
        with file_cache.reading(), one_scan():
            if triage.enabled():  # COVEY_PROJECT_TRIAGE=1: receipts for the held questions, the owner's turn for the late ones.
                triage_flow.sweep(self.env, now, going=lambda: self.going("sweep"))
            if not self.going("projects"):
                return
            for record in projects.records(Path(self.env.state_dir), states=(projects.ACTIVE, projects.PAUSED), readonly=True):
                pid = str(record.get("id"))
                if pid in self.stuck and self.stuck[pid].is_alive():
                    continue  # A left-behind look is stuck on it: this one does not get stuck there too.
                if not self.going(f"project:{pid}"):
                    return
                try:
                    with remembered():
                        self.follow(record)
                        if record.get("state") == projects.ACTIVE:
                            self.look(record, now)
                        self.tidy(record, now)
                except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                    self.runtime.log(f"project loop failed project={pid[:8]}: {type(exc).__name__}")
            self.going("")

    def follow(self, record) -> None:
        """Apply any pending owner switch first, else bring the lead to the butler's setting (lead_harness.follow).
        Never raises: the look goes on with the lead as it is."""
        try:
            lead = str(record.get("lead_topic_id") or "")
            chat = str(record.get("chat_id") or "")
            if lead:
                lead_harness.consume_pending(self.env, self.env.state_dir, lead, chat)
            lead_harness.follow(self.env.topics, self.env.state_dir, record)
        except Exception as exc:  # noqa: BLE001 - it tries again at the next look
            self.runtime.log(f"project lead follow failed project={str(record.get('id'))[:8]}: {type(exc).__name__}")

    def tidy(self, record, now) -> None:
        """The receipts that change no more moved out of the project's inbox (project_lead.archive_settled), a look at it each
        ARCHIVE_EVERY seconds at most; logged when some moved. A disk error is logged, and the next look tries again."""
        pid = str(record["id"])
        if now - self.tidied.get(pid, 0.0) < ARCHIVE_EVERY or self.behind():
            return
        self.tidied[pid] = now
        try:
            moved, left = project_lead.archive_settled(Path(self.env.state_dir), pid)
        except OSError as exc:
            self.runtime.log(f"project inbox archive failed project={pid[:8]}: {type(exc).__name__}")
            return
        if moved:
            self.runtime.log(f"project inbox archived project={pid[:8]} moved={moved} left={left}")

    def pause(self, record, reason, now=None, idle=0) -> None:
        """The project paused by a guard (``reason``: tokens, wake_idle, wake_loop, wake_failed, stalled). With COVEY_PROJECT_ASK=1 the same write keeps
        ``pause_ask`` for app/project/project_cards.py to put to the owner, and a ``tokens`` pause stops the member topics' tasks."""
        if self.behind():
            return
        ask = projects.ask_enabled()
        now = time.time() if now is None else now
        kept = []
        pending_threads = []
        if ask:
            state = Path(self.env.state_dir)
            seen_labels = set()
            for item in unread(state, record["id"]):
                kind = item.get("kind")
                if kind not in ("thread_end", "external_end"):
                    continue
                if kind == "thread_end" and receipt_told(state, item):
                    continue
                label = str(item.get("label") or "").strip()
                if not label and item.get("thread"):
                    label = str(topic_label(state, str(item["thread"])) or "").strip()
                if label and label not in seen_labels:
                    seen_labels.add(label)
                    pending_threads.append(label)

        def change(data):
            fresh = data.get("state") == projects.ACTIVE
            existing_ask = data.get("pause_ask") if isinstance(data.get("pause_ask"), dict) else {}
            existing_card = existing_ask.get("card") if isinstance(existing_ask.get("card"), dict) else {}
            same_stall = (
                reason == "stalled"
                and (
                    isinstance(data.get("stall_paused"), dict)
                    or (
                        existing_ask.get("reason") == "stalled"
                        and not existing_ask.get("choice")
                        and not existing_ask.get("reopened")
                        and not existing_card.get("closed")
                    )
                )
            )
            data["state"], data["state_reason"] = projects.PAUSED, str(reason)[:200]
            if reason == "stalled":
                marker = data.get("stall") if isinstance(data.get("stall"), dict) else {}
                data.pop("stall", None)
                if not isinstance(data.get("stall_paused"), dict):
                    data["stall_paused"] = {"at": now, "activity": float(marker.get("activity") or 0)}
            if ask and fresh and not same_stall:
                data["pause_ask"] = {"reason": reason, "why": pause_words(data, reason, now, idle), "at": now, "choice": "",
                                     "halted": 0, "card": {},
                                     **({"pending_threads": pending_threads} if pending_threads else {})}
                kept.append(True)
        try:
            projects.update(self.env.state_dir, record["id"], change)
        except (KeyError, ValueError):
            return  # Moved on already (the owner stopped it, the lead finished it).
        self.runtime.log(f"project paused project={record['id'][:8]} reason={reason}")
        if kept and reason == "tokens":
            self.halt_members(record)

    def halt_members(self, record) -> None:
        """A ``tokens`` pause the owner is asked about: the member topics' queued and running tasks are stopped as a stop on their
        cards does (``stop``), so the budget is not spent on while the card waits. Never raises."""
        if self.stop is None:
            return
        try:
            state, chat, lead = Path(self.env.state_dir), str(record.get("chat_id") or ""), str(record["lead_topic_id"])
            app = lead_app(self.env, state, load_topic(state, lead))
            if app is None:
                return
            message = f"project-pause-{record['id']}"
            remember_topic_message(state, lead, chat, message)
            ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
            members = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
            stopped = self.stop(app.controls, ctx, members, chat, message, by="guard")

            def count(data):
                if isinstance(data.get("pause_ask"), dict):
                    data["pause_ask"]["halted"] = stopped
            projects.update(state, record["id"], count)
            self.runtime.log(f"project pause stopped {stopped} tasks project={record['id'][:8]}")
        except Exception as exc:  # noqa: BLE001 - the pause stands; the tasks can be stopped from their cards
            self.runtime.log(f"project pause could not stop its tasks project={str(record.get('id'))[:8]}: {type(exc).__name__}")

    def look(self, record, now) -> None:
        state, pid, lead = Path(self.env.state_dir), record["id"], str(record.get("lead_topic_id") or "")
        from covey.app.binding import active_task, pending_switch_of
        switching = pending_switch_of(state, lead, now) if lead else None
        if switching is not None and (switching.get("force") or active_task(self.env.topics, state, lead)):
            # The owner's switch waits for the lead's turn to end (``follow`` makes it at the look after): no wake under the
            # old binding meanwhile. One that waits for nothing but the owner's answer (lead_harness.py consume_pending)
            # holds nothing: the lead goes on as it is until then.
            return
        if hold(record, now) == "tokens":
            return self.pause(record, "tokens", now)
        if record.get(RETRY_HELD):
            self.held_ends(record, state)  # 话题优先: the ends that waited for a retry which is out or will not come.
        if record.get(COUNCIL_HELD):
            release_council_ends(state, project_id=pid, log=self.runtime.log)
        pending = unread(state, pid)
        if pending:
            fewer = topic_first.enabled()
            asks = rechecks(state, record, pending) if fewer else []
            waking = rousing(state, record, pending, asks) if fewer else pending
            due = bool(waking) and autowake_due(waking)
            if due and (settling(waking, now) or fewer and gathering(state, record, waking, now)):
                return  # More may come in a moment (members ending together, questions held together): one turn reads them all.
            if due and not lead_busy(state, lead):
                if self.waits(record, state, pending, now):
                    return  # A wake would only fail (a limit, a backend down); no wake, so nothing for the wakes guard to count either.
                failed_wait = self.enqueue_waits.get(pid)
                if failed_wait and now < failed_wait[1] and not any(
                        item.get("kind") in OWN_WAKES and float(item.get("at") or 0) > failed_wait[2]
                        for item in pending):
                    return
                reason = hold(record, now)
                return self.pause(record, reason, now) if reason else self.wake(record, now, pending, asks)
            if not due:
                # Without COVEY_PROJECT_AUTOWAKE=1 these wake no one: the lead reads them in its next turn, which the owner
                # starts. Nothing else moving, the project rests and folds away after the idle days as one with nothing to
                # do (T647 P0-6: it said 在做 and never folded); the owner's next word opens it again.
                if (not projects.autowake_enabled() or fewer) and resting(state, record, []):
                    return self.rest(record, state, now)  # 话题优先: a quiet receipt holds no project open either.
                return
        if resting(state, record, pending):
            # Nothing to do, or only the owner's answer awaited (the lead can move nothing): no stall, and it folds away
            # after the idle days all the same (the question card stays; the owner's answer opens the project again).
            return self.rest(record, state, now)
        if projects.autowake_enabled():
            self.stall(record, state, now, lead, pending)

    def inbox(self, state, pid) -> list:
        return receipts(state, pid)

    def held_ends(self, record, state) -> None:
        """话题优先: the member turns whose ``thread_end`` waited for their automatic retry (RETRY_HELD, ``after_runner``), each
        let go once its retry is out or will not come. One whose retry was queued has none of its own: the retry's end is
        the receipt, as any member turn's is. One whose retry will not come (cancelled for a model switch, refused, uncertain)
        gets its receipt now, unless a newer turn of its topic went on instead (TAKEN_OVER: that turn's end says it)."""
        if self.behind():
            return
        pid, settled = record["id"], {}
        for item in record.get(RETRY_HELD) or ():
            key = str(item.get("key") or "") if isinstance(item, dict) else ""
            job = find_job_record(state, key) if key else None
            if job is None or not retry_pending(job):
                settled[key] = job or {}
        if not settled:
            return
        done_keys = set()
        for item in record.get(RETRY_HELD) or ():
            key = str(item.get("key") or "") if isinstance(item, dict) else ""
            if key not in settled:
                continue
            job = settled.get(key) or {}
            if (not job or retry_queued(job) or job.get("retried_by")
                    or job.get("auto_retry_note") in TAKEN_OVER
                    or job.get("policy_retry_note") in POLICY_TAKEN_OVER):
                done_keys.add(key)
                continue
            topic = str(job.get("topic_id") or item.get("topic") or "")
            try:
                # Write the deterministic receipt before dropping RETRY_HELD so a failure or crash retries cleanly.
                end_receipt(state, pid, topic, key, job, kept_reply(self.runtime.log, state, pid, topic, key, job))
                self.runtime.log(f"project receipt of job #{job.get('job_id')} written: its retry will not come")
                done_keys.add(key)
            except Exception as exc:  # noqa: BLE001 - keep in RETRY_HELD for next tick
                self.runtime.log(f"project held receipt failed job=#{job.get('job_id')}: {type(exc).__name__}")
        if not done_keys:
            return

        def change(data):
            kept = [item for item in data.get(RETRY_HELD) or ()
                    if (str(item.get("key") or "") if isinstance(item, dict) else "") not in done_keys]
            if kept:
                data[RETRY_HELD] = kept
            else:
                data.pop(RETRY_HELD, None)
        projects.update(state, pid, change, stamp=False)  # The loop's bookkeeping: no move of the project.

    def rest(self, record, state, now) -> None:
        """Nothing to do: folded away once ``projects.idle_seconds()`` have passed since anything happened (a task ended, a receipt came, the
        owner spoke, the project was opened or opened again). The pause card is not sent and nothing is asked."""
        pid = record["id"]
        if self.behind() or projects.is_pinned(record):
            return
        self.unstall(record, state)  # Nothing left to do: a reminder of a stall is over.
        if now - quiet_since(state, record) < projects.idle_seconds():
            return
        days = projects.idle_days()

        def change(data):
            if data.get("state") != projects.ACTIVE or projects.is_pinned(data):
                return
            data["state"], data["state_reason"] = projects.PAUSED, projects.IDLE
            data["idle"] = {"at": now, "days": days}
            data.pop("stall", None)
        try:
            projects.update(state, pid, change)
        except (KeyError, ValueError):
            return
        self.runtime.log(f"project folded away project={str(pid)[:8]} days={days}")

    def unstall(self, record, state) -> None:
        """Drop the stall reminder's marker of a project that has nothing the lead could move any more."""
        if isinstance(record.get("stall"), dict):
            try:
                projects.update(state, record["id"], lambda data: data.pop("stall", None), stamp=False)
            except (KeyError, ValueError):
                pass

    def stall(self, record, state, now, lead, pending=()) -> None:
        """Something to do and nothing moving: a reminder after ``projects.stall_seconds()`` of it (a ``stalled`` receipt, which wakes the lead),
        and as long again with nothing moving the project is paused. A task running is movement; a project with nothing to do never stalls,
        nor one that only waits for the owner's answer (``movable``: the owner, not the lead, moves it)."""
        topics = [lead, *(record.get("threads") or ())]
        if running_turns(state, topics) or self.behind():
            return
        if not movable(state, topics, pending, record):
            return self.unstall(record, state)  # Only the owner's answer is awaited now: no stall, and none left over.
        pid = record["id"]
        if isinstance(record.get("stall_paused"), dict):
            # Already paused and asked once for this stall: keep paused without emitting another reminder or pause card
            # until the owner explicitly resumes or reopens the project.
            if record.get("state") == projects.ACTIVE:
                self.pause(record, "stalled", now, 0)
            return
        receipts = self.inbox(state, pid)
        activity = last_activity(state, record, receipts)
        marker = record.get("stall") if isinstance(record.get("stall"), dict) else {}
        if marker and activity > float(marker.get("activity") or 0):
            marker = {}  # Something moved since the reminder: a new idle begins.
            projects.update(state, pid, lambda data: data.pop("stall", None), stamp=False)
        if not marker:
            if now - activity > projects.stall_seconds():
                minutes = int((now - activity) // 60)
                open_items = open_checklist_work(record)
                if open_items and not pending:
                    text = (f"专项还有未完成项（{'、'.join(open_items[:4])}），已经 {minutes} 分钟没有任务在跑、也没有等用户回答的问题："
                            "请检查外部依赖并推进下一步、发 project_ask 请用户定夺，或把等待用户的条目标成 waiting_on=owner。")
                else:
                    text = f"专项还有要做的事，已经 {minutes} 分钟没有任务在跑，也没有新的回执。"
                project_lead.add_receipt(state, pid, "stalled", text, at=now)
                projects.update(state, pid, lambda data: data.__setitem__("stall", {"at": now, "activity": activity}), stamp=False)
            return
        if now - float(marker.get("at") or now) > projects.stall_seconds():
            self.pause(record, "stalled", now, now - activity)

    def waits(self, record, state, pending, now) -> bool:
        """Whether the lead's wake is held back (``limit_wait``): a wake would only fail. Logged when it begins
        or what it waits for changes, not every look."""
        pid = record["id"]
        why, until = limit_wait(state, record, pending, now)
        if not why or self.behind():
            return bool(why)
        if self.waiting.get(pid) != (why, until):
            self.waiting[pid] = (why, until)
            self.runtime.log(f"project wake held project={pid[:8]} why={why} until={time.strftime('%H:%M:%S', time.localtime(until))}")
        return True

    def wake(self, record, now, pending=(), asks=()) -> None:
        """One wake-up turn queued (its number counted first: a lost one is looked for again, never doubled); ``pending``,
        the receipts it is for, may carry the owner's message (``started_by``). ``asks``: the lead's cards it is to look at
        again against the member topics he went on in (``rechecks``), noted in RECHECKED once it is queued so that they
        wake it no more."""
        pid, mine, prev_last = record["id"], [], []
        if self.behind():
            return
        self.waiting.pop(pid, None)  # A wait that begins again later is logged again.

        def change(data):
            wakes = wakes_of(data)
            prev_last.append(wakes["last_at"])
            data["wakes"] = {**wakes, "count": wakes["count"] + 1, "streak": wakes["streak"] + 1, "last_at": now,
                             "recent": [t for t in wakes["recent"] if now - t < projects.LOOP_WINDOW][-projects.LOOP_WAKES:] + [now]}
            mine.append(data["wakes"]["count"])
        projects.update(self.env.state_dir, pid, change)
        message = projects.wake_id(pid, mine[0])
        ask_ref = _member_ask_handoff_ref(pid, pending)
        error = ""
        try:
            queued = bool(self.enqueue(record, message, started_by(pending), handoff_ref=ask_ref))
        except Exception as exc:  # noqa: BLE001 - roll back wake quota and back off on enqueue failure
            queued = False
            error = f" error={type(exc).__name__}"
        if queued:
            self.enqueue_waits.pop(pid, None)
            if asks:
                def checked(data):
                    seen = [token for token in data.get(RECHECKED) or () if token not in asks]
                    data[RECHECKED] = (seen + list(asks))[-RECHECKED_KEPT:]
                projects.update(self.env.state_dir, pid, checked, stamp=False)
            self.runtime.log(f"project woken project={pid[:8]} message={message}" + (f" asks={len(asks)}" if asks else ""))
        else:
            last_before = prev_last[0] if prev_last else 0.0

            def rollback(data):
                wakes = wakes_of(data)
                recent = list(wakes["recent"])
                for idx in range(len(recent) - 1, -1, -1):
                    if recent[idx] == now:
                        recent.pop(idx)
                        break
                restored_last = last_before if wakes["last_at"] == now else wakes["last_at"]
                data["wakes"] = {**wakes, "streak": max(0, wakes["streak"] - 1), "recent": recent, "last_at": restored_last}
            projects.update(self.env.state_dir, pid, rollback, stamp=False)
            fails = self.enqueue_waits.get(pid, (0, 0.0, 0.0))[0] + 1
            wait = DOWN_LADDER[min(fails, len(DOWN_LADDER)) - 1]
            self.enqueue_waits[pid] = (fails, now + wait, now)
            self.runtime.log(f"project wake not queued project={pid[:8]} message={message} backoff={wait}s{error}")

    def enqueue(self, record, message, owner="", *, handoff_ref=None) -> bool:
        """The wake-up turn queued as a message in the lead's topic (an alias makes the message the topic's). ``owner``: the
        owner's message that started or upgraded the project (``started_by``), in the source's origin: the owner is there,
        so the turn is his (core/projects.py woken, WAVE12 C5) and says so (OWNER_START_TEXT)."""
        state, chat, topic = Path(self.env.state_dir), str(record.get("chat_id") or ""), str(record["lead_topic_id"])
        data = load_topic(state, topic)
        app = lead_app(self.env, state, data)
        if app is None:
            return False
        remember_topic_message(state, topic, chat, message)
        ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if ctx.topic_id != topic:
            return False
        text = OWNER_START_TEXT if owner else WAKE_TEXT
        prompt = text
        if owner:
            from covey.core.attachments import attachment_block, attachments_from_dicts

            origin_items = attachments_from_dicts((record.get("origin") or {}).get("attachments"))
            if origin_items:
                prompt = text + "\n\n" + "\n".join(attachment_block(origin_items))
        if app.submission.precheck(ctx, chat, message):
            return False  # Refused by the lead's model settings, said naming the project: no history line left behind.
        append_history(ctx.history_path, "user", text, {"message_id": message})
        # The Bridge's wake-up (WAVE12 C1 ``wake``): it answers no question the lead still waits on (C4 ①), its words are
        # not the owner's, and it sends nothing as his (core/turn_source.py BEHAVIOR); his message in its origin makes
        # him there all the same (C5), its words still the Bridge's.
        source = turn_source.stamp(turn_source.WAKE, origin={"message_id": owner} if owner else None)
        return app.submission.enqueue_chat_job(ctx, text, chat, message, prompt_content=prompt,
                                               **({"source": source} if source else {}),
                                               **({"handoff_ref": handoff_ref} if handoff_ref else {})) is not None


def _member_ask_handoff_ref(project_id: str, pending) -> dict:
    """Build a persistent ``ask_lead`` handoff_ref when pending inbox receipts contain a ``member_ask``."""
    from covey.app.butler import butler_asks, butler_handoff

    for item in pending or ():
        if not isinstance(item, dict) or item.get("kind") != butler_asks.MEMBER_ASK_KIND:
            continue
        thread = str(item.get("thread") or "").strip()
        if not thread:
            continue
        return butler_handoff.make_handoff_ref(
            "ask_lead", from_room=f"topic:{thread}", to_room=f"lead:{project_id}",
            from_job_key=str(item.get("ask_key") or ""),
            source_message_id=str(item.get("message_id") or ""),
        )
    return {}


def started_by(pending) -> str:
    """The owner's message (his own, turn_source.DIRECT: Feishu's, the web page's) that a ``start`` receipt of ``pending``
    says began the project (app/project/projects.py step_receipt: his direct start, his upgrade); '' for none (a project
    整理专项 made, a receipt from before W2-C)."""
    for item in pending:
        given = str(item.get("message_id") or "") if item.get("kind") == "start" else ""
        if given.startswith(turn_source.DIRECT):
            return given
    return ""


def lead_app(env, state, data):
    """The app a lead's turns run on: the Harness its topic.json (``data``) is bound to, else, before the lead has one, the
    butler's (app/butler_harness.py: the settings', else Claude Code while it can, else the first enabled Harness that takes
    the Bridge's tools). None when that Harness is not enabled here: a lead's session is its Harness's own."""
    apps = env.topics.apps
    return apps.get(data.get("harness_id") or butler_harness.chosen(state, apps)[0])


def batch_seconds() -> float:
    """How long ordinary receipts are gathered before they wake the lead (0 when 协作 is off)."""
    return float(BATCH_SECONDS) if turn_source.enabled() else 0.0


def urgent(item) -> bool:
    """Whether the receipt ``item`` wakes the lead at once, never gathered: a ``start``, the owner's choice on a pause card,
    a held question (it waits only 60 seconds, core/triage.py DEADLINE), a 协作 gap (core/collab.py RECEIPT_WAKES)."""
    return item.get("kind") in ALWAYS_WAKE or collab.RECEIPT_WAKES.get(item.get("kind")) is True


def quick(item) -> bool:
    """Whether the receipt ``item`` is an urgent one gathered for QUICK_SECONDS all the same (``settling``): a held question,
    a 协作 gap. A ``start`` and the owner's choice on a pause card (OWN_WAKES, his own doing) never wait."""
    return item.get("kind") == "question" or collab.RECEIPT_WAKES.get(item.get("kind")) is True


def settling(pending, now) -> bool:
    """Whether the lead's wake-up waits a moment for more receipts. A ``start`` or the owner's choice (OWN_WAKES) wakes at once.
    Urgent receipts that come close together (``quick``: questions held from several topics, 协作 gaps, W2-C) wake once:
    until none has come for QUICK_SECONDS, the oldest at most BATCH_STRETCH times as long; with 协作 on or off, the
    question's 60 seconds (core/triage.py DEADLINE) leave room. Else, with 协作 on (``batch_seconds``), the ordinary ones: the newest came less than
    the window ago and the oldest has waited less than BATCH_STRETCH windows. Topics that end within seconds of one another
    are then read in one turn, not one turn each. A consult's receipt (``collab_answered``) wakes nobody and counts for
    none."""
    if any(item.get("kind") in OWN_WAKES for item in pending):
        return False
    hurried = [float(item.get("at") or 0) for item in pending if quick(item)]
    if hurried:
        return now - max(hurried) < QUICK_SECONDS and now - min(hurried) < QUICK_SECONDS * BATCH_STRETCH
    window = batch_seconds()
    if window <= 0 or any(urgent(item) for item in pending):
        return False
    times = [float(item.get("at") or 0) for item in pending if item.get("kind") not in collab.RECEIPT_WAKES]
    return bool(times) and now - max(times) < window and now - min(times) < window * BATCH_STRETCH


def others_running(state_dir, record, besides) -> bool:
    """Whether a member topic of ``record``'s project other than ``besides`` has a turn queued or running."""
    return any(job.get("status") in RUNNING for topic in record.get("threads") or ()
               if isinstance(topic, str) and topic not in besides for job in jobs_of(state_dir, topic))


def rousing(state_dir, record, pending, asks=()) -> list:
    """话题优先: the receipts of ``pending`` that may wake the lead. A topic taken in or let go (QUIET_KINDS) wakes nobody: the
    lead's next wake-up reads it. The owner's word in a member topic (``owner_said``) wakes it only while another line of
    the project has a turn queued or running (``others_running``: his word may change what that line does); with his topic
    the only one at work, that topic's end wakes the lead, which reads his word with it. ``asks``: the lead's cards to look
    at again (``rechecks``); while there is one, his word and a member's question put to him (RECHECK_KINDS) wake it."""
    def wakes(item):
        kind = item.get("kind")
        if asks and kind in RECHECK_KINDS:
            return True
        return kind not in QUIET_KINDS and not (
            kind == "owner_said" and not others_running(state_dir, record, {str(item.get("thread") or "")}))
    return [item for item in pending if wakes(item)]


def rechecks(state_dir, record, pending) -> list:
    """话题优先: the lead's own project_ask cards still waiting for the owner that its state pack shows (the newest
    ASKS_SHOWN of app/project/project_end.py lead_asks, as app/project/project_lead.py asks_block lists them), each with a
    member topic where ``pending`` has the owner's word or a member's question put to him (RECHECK_KINDS), as RECHECKED
    keeps them ("<token>@<topic>"), less those a wake-up was already queued for; [] for none. He may have settled such a
    card where he went on talking, and it would wait in his 等你 until some member's end woke the lead: it is woken to close
    it (project_ask_close) or keep it, once for each topic he goes on in. A card the pack leaves out is not looked at, so it
    is not counted as looked at either: it counts once a closed card makes room for it."""
    went = list(dict.fromkeys(str(item["thread"]) for item in pending if item.get("kind") in RECHECK_KINDS and item.get("thread")))
    if not went:
        return []
    seen = set(record.get(RECHECKED) or ())
    shown = [str(row["token"]) for row in project_end.lead_asks(state_dir, record)[-project_lead.ASKS_SHOWN:] if row.get("token")]
    return [mark for token in shown for thread in went if (mark := f"{token}@{thread}") not in seen]


def receipt_status(state_dir, item) -> str:
    """The status of the member turn the ``thread_end`` receipt ``item`` is of ('' when it is not found): its topic's task of
    the number its head names (``RECEIPT_JOB``), from the look's job records (``jobs_of``)."""
    found, thread = RECEIPT_JOB.search(str(item.get("text") or "")), str(item.get("thread") or "")
    if found is None or not thread:
        return ""
    return next((str(job.get("status") or "") for job in jobs_of(state_dir, thread)
                 if str(job.get("job_id") or "") == found.group(1)), "")


def gathering(state_dir, record, pending, now) -> bool:
    """话题优先: whether the lead's wake-up waits for the project's other lines. Only when every receipt that wakes it is a
    member's turn that ended done (``thread_end``; a failure, a stop, the owner's word, a stall, a question, a start or his
    choice wakes at once), another member topic has a turn queued or running (``others_running``), and the oldest of them
    came less than GATHER_SECONDS ago: lines that end close together are read in one turn, and one that runs on holds the
    others back no longer than that. A consult's answer (core/collab.py RECEIPT_WAKES False) counts for none."""
    ends = [item for item in pending if collab.RECEIPT_WAKES.get(item.get("kind")) is not False]
    if not ends or any(item.get("kind") != "thread_end" or receipt_status(state_dir, item) != "done" for item in ends):
        return False
    if now - min(float(item.get("at") or 0) for item in ends) >= GATHER_SECONDS:
        return False
    return others_running(state_dir, record, {str(item.get("thread") or "") for item in ends})


def autowake_due(pending) -> bool:
    """Whether ``pending`` receipts wake the lead: a ``start``, the owner's choice on a pause card or a ``question`` (a held
    question waits only 60 seconds, core/triage.py DEADLINE, app/project/triage.py) always does, the others with COVEY_PROJECT_AUTOWAKE=1. 协作's own
    (core/collab.py RECEIPT_WAKES): a gap the integrator cannot close always wakes, an answer never does."""
    kinds = [item.get("kind") for item in pending]
    if any(kind in ALWAYS_WAKE or collab.RECEIPT_WAKES.get(kind) for kind in kinds):
        return True
    return projects.autowake_enabled() and any(kind not in collab.RECEIPT_WAKES for kind in kinds)


def limit_wait(state_dir, record, pending, now) -> tuple:
    """(why, until when) a lead that ``pending`` receipts are due to wake is not woken now, or ('', 0.0): a wake would
    only fail, on a limit or a backend down. T99, 2026-11-25 21:59–22:11: three accounts spent; each failed wake gave
    its receipts back (``unread``), the next look woke the lead again, about every 20 s (65 failed turns), and each wake,
    a new message in the topic, cancelled the retry the failed turn had at the account's reset.

    - ``retry``: the lead's latest turn failed on a limit (app/turns/auto_retry.py OTHER_CODES: a rate limit, a spent quota, a
      passing server fault) and its automatic retry is to come: that turn takes the inbox as any lead turn does, every
      receipt that came meanwhile in one turn. One overdue by LIMIT_REST holds no more (its tick may be gone).
    - ``rest``: it failed so with no retry to come (the ladder ran out, its Harness retries none): until LIMIT_REST
      after it ended.
    - ``quota``: the lead's model draws on a gateway quota that is held (core/quota_hold.py ``blocks``): its turn would
      fail before it starts. Until the reset; the hold itself is checked again RECHECK after it was last found spent.
    - ``down``: the lead's latest turn did not start, or failed as the next one would (``stuck``; ``backend_down``,
      2026-11-26 10:57: a Claude Code on the remote
      machine that its login check could not reach, a wake every 10 s, each telling the owner 后端暂不可用 with a
      recovery card). Until DOWN_LADDER after it ended, by how many of its latest turns in a row did not; the wake then
      is the try whether it starts again, and the first that does reads every receipt.

    A receipt of the owner's own doing (OWN_WAKES) that came after the latest turn ended wakes the lead all the same:
    once, as the turn it wakes is then the latest. A retry cancelled (the owner's 停止自动重试, a model switch) holds
    nothing."""
    lead = str(record.get("lead_topic_id") or "")
    data = load_topic(Path(state_dir), lead)
    turns = sorted(jobs_of(state_dir, lead), key=lambda job: int(job.get("job_id") or 0), reverse=True)
    latest = turns[0] if turns else {}
    ended = board_read.ended_at(latest) if latest else 0.0
    if any(item.get("kind") in OWN_WAKES and float(item.get("at") or 0) > ended for item in pending):
        return "", 0.0
    # If failover or a manual switch moved this lead to a different Harness/model since ``latest``, do not hold it
    # back under the old model's failure or rate-limit cooldown.
    raw_latest_harness = latest["backend"] if "backend" in latest else latest.get("harness_id", "") if latest else ""
    latest_harness = str(raw_latest_harness or "")
    latest_model = str(latest.get("model") or "") if latest else ""
    active_harness = str(data.get("harness_id") or "")
    active_model = str(data.get("model") or "")
    moved_off_latest = bool(latest and active_harness and (
        (latest_harness and latest_harness != active_harness)
        or (latest_model and active_model and latest_model != active_model)
    ))
    if not moved_off_latest:
        if latest and latest.get("policy_retry_state") in RETRY_COMING and now - ended < LIMIT_REST:
            return "retry", max(now + TICK, ended + 60)
        if latest and stuck(latest):
            row = next((n for n, job in enumerate(turns) if not stuck(job)), len(turns))
            until = ended + DOWN_LADDER[min(row, len(DOWN_LADDER)) - 1]
            if now < until:
                return "down", until
        if latest and failed_again(latest):
            streak = next((n for n, job in enumerate(turns) if not failed_again(job)), len(turns))
            if streak >= 2:
                until = ended + DOWN_LADDER[min(streak - 1, len(DOWN_LADDER)) - 1]
                if now < until:
                    return "down", until
        if latest and latest.get("status") == "cancelled" and owner_stopped(latest):
            # Owner stopping a lead must not immediately bounce back on the next 10 s tick while they are
            # switching models or investigating; preserve any prior stuck backoff streak or hold at least one step.
            rest = [job for job in turns if not (job.get("status") == "cancelled" and owner_stopped(job))]
            prior_row = next((n for n, job in enumerate(rest) if not stuck(job)), len(rest)) if rest and stuck(rest[0]) else 1
            until = ended + DOWN_LADDER[min(max(1, prior_row), len(DOWN_LADDER)) - 1]
            if now < until:
                return "down", until
        if latest and failure.failure_code(latest) in auto_retry.OTHER_CODES:
            state = latest.get("auto_retry_state")
            due = float(latest.get("auto_retry_at") or 0) or ended
            if state in RETRY_COMING and now - due < LIMIT_REST:
                return "retry", due
            if not state and now - ended < LIMIT_REST:
                return "rest", ended + LIMIT_REST
    found = quota_hold.blocks(state_dir, data.get("harness_id"), data.get("model"), now)
    return ("quota", float(found[1]["reset_at"])) if found is not None else ("", 0.0)


def backend_down(job) -> bool:
    """Whether nothing of ``job``'s turn ran as its Harness could not start it: its login check or its program failed, or
    its start-up raised (app/turns/job_dispatch.py, core/failure.py STARTUP_FAILED), or its task runner did not start
    (START_FAILED)."""
    if job.get("status") == "failed" and str(job.get("status_message") or "").startswith((failure.STARTUP_FAILED, failure.STARTUP_FAILED_OLD)):
        return True
    return failure.failure_code(job) == failure.START_FAILED


def failed_again(job) -> bool:
    """Whether the lead's turn ``job`` (a record) failed, whatever failed it and whether or not it did work first, but on a
    limit whose automatic retry or rest ``limit_wait`` holds for (auto_retry.OTHER_CODES): two in a row wait the
    DOWN_LADDER. A list of the codes that count let the others wake the lead every 10 s until the wake guard's pause."""
    if job.get("status") not in ("failed", "timed_out"):
        return False
    code = failure.failure_code(job)
    return bool(code) and code not in auto_retry.OTHER_CODES


def stuck(job) -> bool:
    """Whether the next turn of ``job``'s lead would fail as it did: it did not start (``backend_down``), or it failed
    as one of WONT_HEAL, or with nothing done at all (no tool step, no token) for a reason it did not name."""
    if backend_down(job):
        return True
    code = failure.failure_code(job)
    if code in WONT_HEAL:
        return True
    idle = not int(job.get("tool_step_count") or 0) and not int(job.get("input_tokens") or 0)
    return code in ("root_failed", "process_exit", "root_incomplete") and idle


def needs_owner(job) -> bool:
    """Whether the failed turn ``job`` (a record) is one only the owner can mend, whatever the loop tries: its Harness did not
    start (``backend_down``), or it failed as one of OWNER_MENDS."""
    return backend_down(job) or failure.failure_code(job) in OWNER_MENDS


def failure_held(log, state_dir, record, now=None) -> bool:
    """Whether the owner is told nothing now of the turn of ``record``, a lead's wake-up he was not in (``woken``) that failed or
    was cut off: no notice at the chat's top level, no recovery card (app/turns/turn_delivery.py, app/turns/job_dispatch.py,
    app/clicks/task_controls.py report_unfinished). Nobody waits on it and nothing of it is lost: the receipts it took go back to
    the inbox (project_lead.gives_back) and the loop wakes the lead again with them, after its automatic retry when one is
    planned (``limit_wait``). 2026-12-09 17:26: Antigravity's NOT_FOUND three steps into a wake-up sent the owner a notice and a
    停住了 card with 检查并继续, while the wake-up the loop queued 2 s later did the work.

    He is told of one only he can mend (``needs_owner``: a login, a model, a refusal, a spent quota, a Harness that does not
    start), once: not again while the lead's turn before it was such a one less than an hour ago, as the loop tries again
    DOWN_LADDER apart. Of failures that keep coming he hears by the wake guard's pause card (FAIL_WAKES in a row,
    ``pause_words``). A project not active wakes nobody: told. Never raises: on any doubt he is told, as before."""
    now = time.time() if now is None else now
    try:
        if record.get("status") not in ("failed", "interrupted") or not projects.enabled() or not woken(state_dir, record):
            return False
        found = projects.topic_project(state_dir, str(record.get("topic_id") or ""))
        if found is None or found.role != projects.LEAD or projects.read_record(state_dir, found.id).get("state") != projects.ACTIVE:
            return False
        if not needs_owner(record):
            return True
        number = int(record.get("job_id") or 0)
        earlier = [job for job in topic_job_records(Path(state_dir), str(record["topic_id"]), readonly=True) if int(job.get("job_id") or 0) < number]
        before = max(earlier, key=lambda job: int(job.get("job_id") or 0), default=None)
        return before is not None and needs_owner(before) and now - board_read.ended_at(before) < HOUR
    except Exception as exc:  # noqa: BLE001 - on the failure path of a turn: he is told, as before
        log(f"wake-up failure told as before job=#{record.get('job_id')}: {type(exc).__name__}")
        return False
