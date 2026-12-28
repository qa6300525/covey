"""Continuing runs and guards of a project (docs/architecture.md 专项, phase 2's P2-6, COVEY_PROJECTS=1): what wakes the lead
when something happened since it last looked, and the mechanical checks that stop a project that runs on by itself.

- ``ProjectLoop`` (app/unified.py PARTS ``project_loop``, a feature object: ``threads()``, none without COVEY_PROJECTS=1): a
  thread that looks at every active project each ``TICK`` seconds. A project with receipts nobody has read (the inbox,
  app/project_lead.py) and no lead turn queued, running or waiting for the owner gets one wake-up turn, queued like any
  message of the lead's topic (``enqueue_chat_job``, message id ``lead-<project id>-<n>``, ``n`` kept in the record's
  ``wakes``). A ``start`` receipt always wakes; the others only with COVEY_PROJECT_AUTOWAKE=1. After a restart the same
  look finds the receipts on disk again (``take_receipts`` gives back what a turn that did not end well had taken).
- Guards, any of which pauses the project with ``state_reason`` ``tokens``, ``wakes`` or ``stalled`` (core/projects.py
  GUARD_REASONS) and wakes it no more: the lead's and the members' tokens over COVEY_PROJECT_BUDGET, only when a deployment
  sets it (``tokens_used`` is added once per task by ``after_runner`` all the same, the 专项卡 shows it); 30 wake-ups in a row with nobody stepping in, or 12 in the last hour; no task and no
  receipt for 30 minutes, which first wakes the lead with a ``stalled`` receipt and, as long again with nothing moving,
  pauses (only a project with something to do, ``has_work``, can stall). The owner's own turn in the lead's topic (``owner_turn``) clears the counts and starts a project a guard or the
  owner's stop paused (a ``tokens`` pause gets a new budget from there, ``token_floor``).
- A project with nothing to do (``has_work``: no task queued, running or waiting for the owner in the lead's or a member's topic, no
  question waiting, no receipt unread) and nothing said or done for COVEY_PROJECT_IDLE_DAYS days (default 7, ``fold``) is
  folded away: PAUSED with ``state_reason`` ``idle`` (``projects.IDLE``) and ``idle`` ({at, days}); no pause card, no question. The owner's own
  turn in the lead's topic, his word in a member's topic (``heard``) or the butler's ``project_send`` (all go through ``reopen``)
  open it again; ``idle_reopened_at`` keeps it from folding again before something has happened. With MAX_ACTIVE projects
  on, a new one (the butler's start, an upgrade, 整理专项's 建 and 拆) first folds the quietest one that rests and has been
  quiet a day (``make_room``) instead of being refused; only when none can be folded is it refused, naming the quietest.
- A project its lead finished (``done``) opens again the same ways (``owner_spoke``, ``unfinish``): the owner speaking in
  it means there is more to do; ``owner_at`` keeps when he last did (app/project_tools.py project_finish's gate).
- With COVEY_PROJECT_ASK=1 a pause a guard made is also put to the owner (``pause``): the record gets ``pause_ask`` ({reason,
  why, at, choice, card}), app/project_cards.py sends the card (继续 / 收尾 / 停) and ``answer_pause`` is what a click does
  to the record. A ``tokens`` pause also stops the member topics' running tasks; a ``wakes`` pause leaves them running; a
  ``stalled`` one has none. 继续 and 收尾 start the project again (``reopen``, what the owner's own turn does too) and leave an
  ``owner_choice`` receipt, which always wakes the lead.
- Receipts: ``after_runner`` (the Bridge, once a task's runner is gone: rule 8 keeps a task process to its own card and
  record) writes ``thread_end`` (the receipt kind keeps its name on disk) for a member's turn that ended and counts the tokens; ``heard`` (the Bridge, on the owner's
  message in a member's topic) writes ``owner_said``; the loop writes ``stalled``; the Bridge's sweep of the held questions (app/triage.py, COVEY_PROJECT_TRIAGE=1) writes ``question``.
- ``silent`` (app/turn_delivery.py TurnDelivery): a wake-up turn's reply is not sent to the owner, unless the lead recorded a
  report note in it that its style lets through (``project_lead.reportable``); then it goes as the lead's reply does. A
  member's turn the owner waits for (the lead handed it on while he was there) had its result sent to him by its runner
  (app/relay_targets.py awaited_target): its ``thread_end`` receipt says ``relayed``, and a wake-up turn that read only such
  receipts (and consults' ``collab_answered`` ones, which are the integrator's to deliver) and reported only ``thread`` or
  ``note`` notes stays quiet (``told_already``): one result, told once.
- With 协作 on (COVEY_COLLAB=1, docs/projects.md 负责人对照目标跟进): ordinary receipts that come close together wake the lead
  once (``settling``: it waits until none has come for ``batch_seconds``, at most BATCH_STRETCH times as long; a ``start``,
  the owner's choice, a held question or a 协作 gap wakes at once), and a consult's turn (``collab_ask``, in its 咨询通道)
  has its tokens counted in the project of its collaboration's integrator, else of its helper (``consult_project``), once,
  so consults spend the same budget (COVEY_PROJECT_BUDGET). It still leaves no ``thread_end`` and adds nothing to the library.

Rules 1 and 5 (AGENTS.md): records are written under their own lock, nothing is sent to Feishu from under it, and the only
reply that goes out is the saved, authorized one."""
from __future__ import annotations

import re
import time
from collections import namedtuple
from pathlib import Path

from covey.app import butler_harness, project_context, project_end, project_lead, project_review, revisits, steward, triage as triage_flow
from covey.core import board_read, collab, collab_records, failure, lanes, look, projects, topic_first, triage, turn_source
from covey.core import env as cenv
from covey.core.checkpoint import SUMMARY_CHARS, read_checkpoint, turn_summary
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, job_field, job_key, topic_job_records, update_job_record_if, upsert_job_record
from covey.core.locks import resource_lock
from covey.core.loops import every
from covey.core.state import epoch_seconds, read_object
from covey.core.statuses import ENDED, NOT_ENDED, RUNNING
from covey.core.store import directory_store
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_label
from covey.core.turn_words import RESULTS, STOPPED_BY

TICK = 10  # Seconds between two looks.
START_WAIT = 20  # After the Bridge starts: its own recovery of interrupted turns goes first.
HOUR = 3600
SWEEP_EVERY = 300  # Periodic reconciliation putting away open questions of ended projects (app/project_end.py sweep).
WAKE_TEXT = ("[Bridge 唤醒] 专项状态里的收件箱有新的回执，主人不在场：按回执判断下一步。"
             "要主人定的事用 project_ask 问他（出问题卡，任何汇报风格都发）；要告诉主人的进展用 project_note 并标 report，"
             "这一轮的回复不会发给主人。")
TOKEN_JOBS_KEPT = projects.TOKEN_JOBS_KEPT
EXECUTING = frozenset({"running", "cancel_requested"})
COUNTED = ENDED | {"waiting_user"}  # A turn waiting for the owner's answer has used its tokens too.
RECEIPT_ENDS = ("done", "failed", "cancelled")  # What a member's receipt says; an interrupted turn goes on by itself.
RECEIPT_JOB = re.compile(r"的任务 #(\d+) ")
SAID = 300  # Characters of the owner's words in an ``owner_said`` receipt.
RETOLD = ("thread", "note")  # The report kinds that would tell a result the owner was sent again; a milestone or finish goes on.
ALWAYS_WAKE = ("start", "owner_choice", "question", project_lead.LEAD_REQUEST_KIND)  # The receipts that wake the lead without COVEY_PROJECT_AUTOWAKE=1.
ASK_ORIGIN = "project_ask"
QUIET_ENDS = ("done", "waiting_user")
CHOICE_RECEIPT = {
    "continue": "主人看了停住的原因（{why}），选了继续：专项已经重新开始，叫醒次数清零。接着按状态包判断下一步。",
    "finish": "主人看了停住的原因（{why}），选了收尾：这个专项不再开新的话题。请总结做完了什么、还有什么没做完，"
              "用 project_note 标 report 告诉主人，然后调 project_finish（还有话题在做时它会拒绝，等它们结束再收尾）。",
}
# With 协作 on the 收尾 receipt says how the 目标检查表 is left: the owner chose to stop, not that the rest was met.
CHOICE_CHECKLIST = ("目标检查表里没满足的条目标 dropped，gap 写“主人选了收尾，没做完：还差什么”；没处理的协作缺口用 close_gaps 写同样的话。"
                    "不要把没做完的标成 done。")
BATCH_ENV = "COVEY_PROJECT_BATCH_SECONDS"  # 协作 on: how long ordinary receipts are gathered before they wake the lead.
BATCH_SECONDS = 20
BATCH_STRETCH = 4  # The oldest receipt of a batch waits at most this many windows, however many keep coming.
GATHER_ENV = "COVEY_PROJECT_GATHER_SECONDS"
LIMIT_REST = 600  # A lead turn that failed on a limit with no retry to come: the next wake waits this long after it ended.
LIMIT_CODES = ("rate_limited", "quota_exhausted", "server_fault")
OWN_WAKES = ("start", "owner_choice")  # The owner's own doing: wakes the lead once even while it waits out a limit.
RETRY_COMING = ("pending", "submitting")  # app/auto_retry.py: the retry has not been queued yet.
DOWN_LADDER = (60, 180, 600)  # The lead's turns that did not start, 1, 2, 3 or more in a row: the next wake waits this long.
# 话题优先 (core/topic_first.py): how the lead is woken less.
QUIET_KINDS = ("joined", "left", "asked")  # Receipts that wake nobody: the lead's next wake-up reads them.
ASKED_TITLES = 4
GATHER_SECONDS = 120
RETRY_AHEAD = (*RETRY_COMING, "queued")
RETRY_HELD = "retry_held"
RETRY_HELD_KEPT = 50
COUNCIL_HELD = "council_held"
COUNCIL_HELD_KEPT = 50
TAKEN_OVER = ("manual", "new_message", "stopped")
# A lead's turn that failed in a way the next one fails the same (``stuck``): a refusal of its content, a model its
# account cannot use, a login or an account block.
WONT_HEAL = frozenset({"policy_refusal", "model_unavailable", "authentication_error", "model_blocked"})


def wakes_of(record) -> dict:
    """The record's ``wakes`` ({count, last_at, streak, recent}) with each missing or invalid part at none."""
    given = record.get("wakes") if isinstance(record.get("wakes"), dict) else {}
    number = lambda value: value if type(value) is int and value >= 0 else 0  # noqa: E731
    recent = [float(t) for t in given.get("recent") or () if isinstance(t, (int, float)) and not isinstance(t, bool)]
    return {"count": number(given.get("count")), "streak": number(given.get("streak")), "recent": recent,
            "last_at": float(given["last_at"]) if isinstance(given.get("last_at"), (int, float)) else 0.0}


def hold(record, now) -> str:
    """The guard a project is over now ('' for none): ``tokens`` (only with a budget, COVEY_PROJECT_BUDGET), or ``wakes`` (30
    in a row, or 12 in the last hour)."""
    floor = record.get("token_floor") if type(record.get("token_floor")) is int else 0
    used = record.get("tokens_used") if type(record.get("tokens_used")) is int else 0
    limit = projects.token_limit()
    if limit and used - floor >= limit:
        return "tokens"
    wakes = wakes_of(record)
    if wakes["streak"] >= projects.DEFAULT_WAKES or sum(1 for t in wakes["recent"] if now - t < HOUR) >= projects.MAX_WAKES_HOUR:
        return "wakes"
    return ""


def record_tokens(record) -> int:
    """A task's tokens: its input (cache included) and output, and its subtasks' (core/trace.py ``turn_usage`` counts them
    so); a count that is not a non-negative int adds nothing."""
    report = record.get("subtask_usage") if isinstance(record.get("subtask_usage"), dict) else {}
    levels = report.get("levels") if report.get("count") and isinstance(report.get("levels"), list) else []
    parts = [record, *(level for level in levels if isinstance(level, dict))]
    return sum(value for part in parts for name in ("input_tokens", "output_tokens")
               if type(value := part.get(name)) is int and value >= 0)


def unread(state_dir, project_id) -> list:
    """The inbox's receipts no lead turn has read (or one that did not end well took), oldest first."""
    return project_lead.peek_receipts(state_dir, project_id, limit=None)


def open_turns(state_dir, topics) -> bool:
    """Whether any of ``topics`` has a task not ended: queued, running, or waiting for the owner."""
    return any(record.get("status") in NOT_ENDED for topic in topics for record in topic_job_records(state_dir, topic))


def asks_owner(state_dir, record) -> bool:
    """Whether the lead's task ``record`` only waits for the owner's answer to what it asked with project_ask."""
    if record.get("status") != "waiting_user":
        return False
    key = str(record.get("key") or job_key(record.get("message_id"), record.get("job_id")))
    return any(True for _ in directory_store(Path(state_dir) / "questions").query(
        status="pending", where=lambda row: row.get("job_key") == key and row.get("origin") == ASK_ORIGIN))


def lead_busy(state_dir, lead) -> bool:
    """Whether the lead's topic ``lead`` has a turn that keeps a wake-up back (excluding turns only waiting on project_ask)."""
    return any(record.get("status") in NOT_ENDED and not asks_owner(state_dir, record)
               for record in topic_job_records(state_dir, lead))


def has_question(state_dir, topics) -> bool:
    """Whether any of ``topics`` has a question card shown and not answered."""
    return any(True for topic in topics for _ in directory_store(Path(state_dir) / "questions").query(topic_id=topic, status="pending"))


def has_work(state_dir, record, pending) -> bool:
    """Whether ``record``'s project has something to do: a task queued, running or waiting for the owner in the lead's or a member's
    topic, a question waiting for an answer, or a receipt (``pending``: the unread ones) other than the stall reminder."""
    topics = [str(record.get("lead_topic_id") or ""), *(topic for topic in record.get("threads") or () if isinstance(topic, str))]
    return open_turns(state_dir, topics) or has_question(state_dir, topics) or any(item.get("kind") != "stalled" for item in pending)


def movable(state_dir, topics, pending) -> bool:
    """Whether the project has work the lead or the Bridge can move: a task queued, or a receipt (``pending``: the unread ones)
    other than the stall reminder or an owner-stopped member receipt. A task or question waiting for the owner is work, so the project does not fold away, but it is
    the owner's to move, not the lead's: a project that only waits for the owner never stalls (the owner sees the question card)."""
    if any(item.get("kind") != "stalled" and not item.get("owner_stopped") for item in pending):
        return True
    return any(record.get("status") == "queued" for topic in topics for record in topic_job_records(state_dir, topic))


def running_turns(state_dir, topics) -> bool:
    """Whether any of ``topics`` has a task executing (one still queued or waiting for the owner's answer is work that is not moving)."""
    return any(record.get("status") in EXECUTING for topic in topics for record in topic_job_records(state_dir, topic))


def last_activity(state_dir, record, receipts) -> float:
    """When something last happened in the project that was not the lead's own wake-up: a member's task or the lead's
    turn the owner started ending, a receipt other than ``stalled`` coming in, the project beginning."""
    lead = str(record.get("lead_topic_id") or "")
    times = [float(record.get("created_at") or 0)]
    for topic in (lead, *(record.get("threads") or ())):
        for job in topic_job_records(state_dir, topic):
            if topic == lead and projects.is_wake(job.get("message_id")):
                continue
            times.append(board_read.ended_at(job))
    times += [float(item.get("at") or 0) for item in receipts if item.get("kind") != "stalled"]
    return max(times)


def receipts(state_dir, project_id) -> list:
    """Every receipt of the project's inbox, read or not: a member's end the lead has read is activity all the same."""
    return project_lead.inbox_items(state_dir, project_id)


def resting(state_dir, record, pending) -> bool:
    """Whether ``record``'s project has nothing the lead or the Bridge could move: nothing to do, or only the owner's answer
    awaited (``ProjectLoop.look`` folds such a one away after the idle days, ``rest``)."""
    if record.get(RETRY_HELD) or record.get(COUNCIL_HELD):
        return False
    if project_review.project_has_active_reviews(state_dir, record):
        return False
    topics = [str(record.get("lead_topic_id") or ""), *(record.get("threads") or ())]
    return not has_work(state_dir, record, pending) or not (running_turns(state_dir, topics) or movable(state_dir, topics, pending))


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
    for record in projects.records(state_dir):
        if record.get("expired") or projects.state_of(record) != projects.ACTIVE:
            continue
        rests = not record.get("coordinating") and resting(state_dir, record, unread(state_dir, record["id"]))
        found.append((now - quiet_since(state_dir, record), record, rests))
    return sorted(found, key=lambda item: item[0], reverse=True)


def room_possible(state_dir, now=None) -> bool:
    """Whether a new project could begin, without changing anything: fewer than MAX_ACTIVE are on, or one of them could be
    folded away for it (what a proposal of 整理专项 asks before it is shown)."""
    if projects.active_count(state_dir) < projects.MAX_ACTIVE:
        return True
    return any(rests and quiet >= ROOM_IDLE and not projects.is_pinned(record)
               for quiet, record, rests in quietest(state_dir, now))


def make_room(state_dir, log=None, now=None, *, keep=()) -> Room:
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
        if not rests or quiet < ROOM_IDLE or projects.is_pinned(record) or record["id"] in keep:
            continue
        days, done = max(1, int(quiet // 86400)), []

        def change(data):
            if data.get("state") != projects.ACTIVE or data.get("expired") or projects.is_pinned(data):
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


def reported(state_dir, topic_id, key, *, record=None) -> bool:
    """Whether the turn ``key`` of the lead topic ``topic_id`` recorded a report note its project's style lets through, or
    changed something (handed out work, stopped a topic, answered or handed on a question: the record's ``acted``,
    app/project_tools.py): the reply of a wake-up turn is sent then, as an owner's turn's is (有变化才发). A turn whose only
    reports are ``thread`` or ``note`` ones (RETOLD), about member turns whose results the owner was sent already (``told_already``), is not."""
    if record is None:
        found = projects.topic_project(state_dir, str(topic_id or ""))
        project_id = found.id if found is not None else None
        record = projects.read_record(state_dir, project_id) if project_id is not None else {}
    else:
        project_id = record.get("id") if isinstance(record, dict) else None
    if any(isinstance(row, dict) and row.get("job") == key and row.get("what") not in ("ask", "close_ask", "answer_reversible", "bounce")
           for row in record.get("acted") or ()):
        return True
    rows = [row for row in record.get("notes") or ()
            if isinstance(row, dict) and row.get("job") == key and row.get("report") is True
            and project_lead.reportable(record.get("style"), row.get("kind"))]
    if rows and all(row.get("kind") in RETOLD for row in rows) and project_id and told_already(state_dir, project_id, key):
        return False  # The owner was sent the member's result itself (``told_already``): not the same again.
    return bool(rows)


def owner_present(state_dir, job) -> bool:
    """Whether the owner's words went into ``job`` (a job or its record) as it ran (``projects.OWNER_PRESENT``)."""
    if job_field(job, projects.OWNER_PRESENT) is True:
        return True
    key = job_key(str(job_field(job, "message_id") or ""), job_field(job, "job_id") or "")
    if not state_dir or not key:
        return False
    record = find_job_record(Path(state_dir), key)
    return isinstance(record, dict) and record.get(projects.OWNER_PRESENT) is True


def woken(state_dir, job) -> bool:
    """Whether ``job`` is a wake-up turn the owner was not in (``projects.woken`` + disk record check)."""
    return projects.woken(job) and not owner_present(state_dir, job)


def owner_steered(state_dir, job, log=None) -> bool:
    """Mark a running lead wake-up turn ``job`` as having the owner present (``projects.OWNER_PRESENT``), before the
    supplement is sent, so its reply and any member topic it hands out are treated as turns the owner is in."""
    try:
        if not projects.enabled() or not projects.wake_turn(job) or job_field(job, projects.OWNER_PRESENT) is True:
            return False
        key = job_key(str(job_field(job, "message_id") or ""), job_field(job, "job_id") or "")
        if not state_dir or not key:
            return False
        upsert_job_record(Path(state_dir), key, **{projects.OWNER_PRESENT: True})
        if not isinstance(job, dict):
            setattr(job, projects.OWNER_PRESENT, True)
        return True
    except Exception as exc:  # noqa: BLE001 - never blocks a supplement
        if log is not None:
            log(f"project owner_steered failed job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


def owner_unsteered(state_dir, job, log=None) -> None:
    """Take back the mark ``owner_steered`` wrote for a supplement that surely did not go into ``job``."""
    try:
        key = str(job_field(job, "key") or "") or job_key(str(job_field(job, "message_id") or ""), job_field(job, "job_id") or "")
        if not state_dir or not key:
            return
        update_job_record_if(Path(state_dir), key,
                             lambda current: current.get(projects.OWNER_PRESENT) is True,
                             **{projects.OWNER_PRESENT: False})
        if not isinstance(job, dict):
            setattr(job, projects.OWNER_PRESENT, False)
    except Exception as exc:  # noqa: BLE001 - never blocks error handling
        if log is not None:
            log(f"project owner_unsteered failed job=#{job_field(job, 'job_id')}: {type(exc).__name__}")


def silent(delivery) -> bool:
    """Whether the reply of the turn ``delivery`` (app/turn_delivery.py TurnDelivery) is not to be sent: the turn is a wake-up
    (message id ``lead-…``) without the owner stepping in, done (or waiting on project_ask) with its saved reply, and the lead
    recorded no report note in it."""
    job, turn = delivery.job, delivery.turn
    try:
        if not projects.enabled() or not woken(delivery.ctx.state_dir, job):
            return False
        if turn.status not in QUIET_ENDS or getattr(turn, "verified_delivery", None) is None \
                or getattr(turn.verified_outcome, "status", "") != "completed":
            return False
        from covey.app import lane_routing
        if lane_routing.should_suppress_dm(delivery.ctx.state_dir, job):
            return True
        if turn.status == "waiting_user" and getattr(job, "paused_question_delivery", None) is not None:
            return False
        return not reported(delivery.ctx.state_dir, job.topic_id, job_key(job.message_id, job.job_id))
    except Exception as exc:  # noqa: BLE001 - the reply goes out as an owner's turn's does
        delivery.runtime.log(f"wake-up reply not held back job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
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
        projects.update(state_dir, found.id, owner_spoke)
    except (KeyError, ValueError, OSError):
        return


def owner_spoke(record) -> None:
    """Edit ``record`` in place: the owner spoke in the project (his turn in the lead's topic, his word in a member's topic,
    the butler's ``project_send``, the web page). ``owner_at`` says when (app/project_tools.py project_finish's gate), a
    project its lead finished is open again (``unfinish``), and whatever ``reopen`` opens opens."""
    record["owner_at"] = time.time()
    record.pop("lead_wakes_paused", None)
    unfinish(record)
    reopen(record)


def wake_lock(state, project_id):
    return resource_lock("project-wake", projects.record_path(state, project_id))


FAILURE_BACKOFF_SECONDS = 30.0  # Cooldown after one failed lead turn before auto-waking again.
FAILURE_PAUSE_STREAK = 2  # Consecutive failed lead turns pause auto-wakes until the owner speaks or switches config.


def _lead_switch_state(state: Path, topic_id: str) -> tuple[float, int]:
    try:
        topic = load_topic(state, topic_id)
    except (OSError, ValueError):
        return 0.0, 0
    switches = topic.get("switches") or ()
    if not (isinstance(switches, list) and switches and isinstance(switches[-1], dict)):
        return 0.0, 0
    return float(switches[-1].get("at") or 0.0), int(topic.get("binding_revision") or 0)


def _job_updated_at(record: dict) -> float:
    raw = record.get("updated_at_epoch")
    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    return float(epoch_seconds(record.get("updated_at") or record.get("created_at")) or 0.0)


def _lead_failure_guard(state: Path, record: dict, now: float) -> str:
    """Prevent rapid infinite auto-wake loops when the lead fails (e.g. broken model/provider config).
    Returns '' (ok to wake), 'cooldown' (wait FAILURE_BACKOFF_SECONDS), or 'pause' (auto-pause lead wakes)."""
    lead = str(record.get("lead_topic_id") or "")
    if not lead:
        return ""
    switched_at, switched_rev = _lead_switch_state(state, lead)
    since = max(float(record.get("owner_at") or 0.0), switched_at)
    ended = [r for r in topic_job_records(state, lead) if r.get("status") in ENDED]
    if not ended:
        return ""
    ended.sort(key=lambda r: (_job_updated_at(r), int(r.get("job_id") or 0)))
    streak = 0
    latest_fail_at = 0.0
    for r in reversed(ended):
        if r.get("status") != "failed":
            break
        if switched_rev and int(r.get("binding_revision") or 0) < switched_rev:
            break
        ts = _job_updated_at(r)
        if since and ts and ts < since:
            break
        streak += 1
        if not latest_fail_at:
            latest_fail_at = ts
    if streak >= FAILURE_PAUSE_STREAK:
        return "pause"
    if streak >= 1 and latest_fail_at and now - latest_fail_at < FAILURE_BACKOFF_SECONDS:
        return "cooldown"
    return ""


def pause_lead_wakes(state, project_id) -> None:
    with wake_lock(state, project_id):
        projects.update(state, project_id, lambda record: record.update(lead_wakes_paused=True))


def resume_lead_wakes(state, project_id) -> None:
    with wake_lock(state, project_id):
        projects.update(state, project_id, lambda record: record.pop("lead_wakes_paused", None))


REOPENS_KEPT = 10  # The record's ``reopened`` rows kept.


def unfinish(record) -> None:
    """Edit ``record`` in place: a project its lead finished (``done``) is active again (a finished
    project the owner speaks in opens again, as a folded one does). ``reopened`` keeps when and what the finish had said, for the
    lead's next turn (app/project_lead.py state_pack); the finish's turn and conclusion are forgotten, and the card that had
    shrunk to one line is drawn whole again in place (app/project_cards.py). A record in any other state is left alone."""
    if record.get("state") != projects.DONE:
        return
    rows = record.get("reopened")
    rows = record["reopened"] = rows if isinstance(rows, list) else []
    rows.append({"at": time.time(), "job": str(record.get("state_job") or ""), "summary": cut(str(record.get("state_reason") or ""), 200)})
    del rows[:-REOPENS_KEPT]
    for name in ("state_job", "conclusion_message_id"):
        record.pop(name, None)
    record["state"], record["state_reason"] = projects.ACTIVE, ""
    card = record.get("card")
    if isinstance(card, dict) and card.get("closed"):
        card["closed"], card["digest"] = False, ""
        card.pop("settled_at", None)


def reopen(record) -> None:
    """Edit ``record`` in place (``projects.update``'s ``change``): the counts of wake-ups start again, the stall reminder is
    forgotten, and a project a guard (or the owner's stop) paused is active again; a ``tokens`` pause gets a new budget from
    the tokens used so far."""
    record["wakes"] = {**wakes_of(record), "streak": 0, "recent": []}
    record.pop("stall", None)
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


def owner_finish(state_dir, record):
    owner_spoke(record)
    if record.get("coordinating"):
        if lanes.enabled():
            record["lane"] = projects.coordination_lane(state_dir, record)
        record["coordinating"] = {}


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
        elif choice == "finish":
            owner_finish(state_dir, record)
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
        text += CHOICE_CHECKLIST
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
    if reason == "wakes":
        wakes = wakes_of(record)
        if wakes["streak"] >= projects.DEFAULT_WAKES:
            return f"负责人连续叫醒 {wakes['streak']} 次没有你的消息"
        return f"负责人一小时内叫醒了 {sum(1 for t in wakes['recent'] if now - t < HOUR)} 次"
    return f"{idle_words(idle)}没有进展"


def heard(state_dir, topic_id, text) -> None:
    """The owner wrote ``text`` in the topic ``topic_id`` (app/app.py handle_event): a member of a project gets an
    ``owner_said`` receipt, the wake-ups in a row start again (someone stepped in), and a project folded away or finished
    is open again. Never raises."""
    try:
        if not projects.enabled() or not projects.is_member_topic(state_dir, topic_id):
            return
        found = projects.topic_project(state_dir, topic_id)
        record = projects.read_record(state_dir, found.id)
        if record.get("state") not in (projects.ACTIVE, projects.PAUSED, projects.DONE):
            return
        label = topic_label(Path(state_dir), topic_id) or topic_id[:8]
        project_lead.add_receipt(state_dir, found.id, "owner_said", f"主人在 {label} 里说：{cut(text, SAID)}", thread=topic_id)
        def change(data):
            data["owner_at"] = time.time()
            data.pop("lead_wakes_paused", None)
            unfinish(data)  # A project its lead finished: his word opens it again.
            if projects.folded(data):
                reopen(data)  # A project folded away for being idle: his word opens it again.
            data["wakes"] = {**wakes_of(data), "streak": 0}
        projects.update(state_dir, found.id, change)
    except (KeyError, ValueError, OSError):
        return


def count_tokens(state_dir, project_id, key, used, *, also=None) -> bool:
    """``used`` tokens of the task ``key`` added to the project's ``tokens_used``, once a task (``token_jobs``); whether this
    was the first time."""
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
    its collaboration tells the lead (app/collab_flow.py)."""
    key = job_key(str(job_field(job, "message_id")), job_field(job, "job_id"))
    record = find_job_record(Path(state_dir), key) or {}
    if str(record.get("status") or "") not in COUNTED or turn_source.kind(record) != turn_source.ASK:
        return
    project = consult_project(state_dir, record)
    if project and count_tokens(state_dir, project, key, record_tokens(record)):
        log(f"project tokens of a consult counted project={project[:8]} job=#{record.get('job_id')}")


OWNER_STOP_WORDS = {
    "web": "主人通过网页手动停止",
    "card": "主人通过卡片手动停止",
    "word": "主人发消息手动停止",
    "project": "主人手动停止了专项",
    "recall": "主人撤回消息取消",
}


def _stop_note(record) -> str:
    """Who stopped a cancelled member turn, so the lead never mistakes an owner stop for a restart or crash."""
    by = str(record.get("cancel_requested_by") or "")
    if by in OWNER_STOP_WORDS:
        return OWNER_STOP_WORDS[by] + "（非故障/重启，未经主人指示不要自动重开）"
    if look.owner_stopped(record) is True:
        return "主人手动停止（非故障/重启，未经主人指示不要自动重开）"
    if by in STOPPED_BY:
        return STOPPED_BY[by]
    return ""


def after_runner(log, state_dir, job) -> None:
    """The Bridge, once ``job``'s run has ended (app/butler_relay.py after_runner): a task of a project's lead or one of its
    threads has its tokens added once to ``tokens_used``, and a member's turn that ended says so in a ``thread_end`` receipt
    (what became of it in a sentence, its status and number). A consult's turn of 协作 has its tokens counted in its
    collaboration's project (``consult_tokens``) and nothing else. Never raises."""
    try:
        topic, chat = str(job_field(job, "topic_id")), str(job_field(job, "chat_id"))
        if not projects.enabled() or not topic:
            return
        if collab.is_channel(topic):
            return consult_tokens(log, state_dir, job)
        found = projects.topic_project(state_dir, topic)
        if found is None or (found.role == projects.LEAD and not projects.is_lead_topic(state_dir, topic, chat)):
            return
        key = job_key(str(job_field(job, "message_id")), job_field(job, "job_id"))
        record = find_job_record(Path(state_dir), key) or {}
        status = str(record.get("status") or "")
        if status not in COUNTED or not turn_source.behavior(record).own_delivery:
            return  # Nor a 协作 ask's turn: its collaboration writes the lead's receipt (app/collab_flow.py), no thread_end.
        from covey.core import model_council as core_council

        ended = found.role == projects.MEMBER and status in RECEIPT_ENDS
        held = ended and topic_first.enabled() and record.get("auto_retry_state") in RETRY_AHEAD
        quiet = ended and not held and topic_first.enabled() and revisits.quiet_turn(state_dir, record)
        active_cids = core_council.running_council_ids(state_dir, topic) if (ended and not held and not quiet) else []
        council_id = active_cids[-1] if active_cids else ""
        council_live = bool(council_id)
        also = (
            (lambda data: hold_end(data, key, topic, time.time()))
            if held
            else (lambda data: hold_council_end(data, key, topic, time.time(), council_id=council_id))
            if council_live
            else None
        )
        first = count_tokens(state_dir, found.id, key, record_tokens(record), also=also)
        covered_by_lead = first and ended and project_lead.has_lead_request(state_dir, found.id, key)
        if first and ended and covered_by_lead:
            checkpoint = str(record.get("checkpoint_path") or "")
            cp = read_checkpoint(Path(checkpoint)) if checkpoint else {}
            try:
                project_context.collect_progress(state_dir, found.id, topic, record, cp)
            except (OSError, ValueError, KeyError, TypeError, OverflowError):
                pass
            log(f"project receipt deduped job=#{record.get('job_id')}: covered by lead_request")
        elif first and ended and (held or quiet or council_live):
            why_hold = "its retry is to come" if held else "a quiet look" if quiet else "a multi-model council started"
            log(f"project receipt held job=#{record.get('job_id')}: {why_hold}")
        elif first and ended:
            rev = project_review.start_review(state_dir, found.id, topic, key, record, log=log)
            if rev.started:
                log(f"project review started job=#{record.get('job_id')} review={rev.review_id}")
            elif rev.reason in ("already_reviewed", "already_delivered"):
                log(f"project receipt deduped job=#{record.get('job_id')}: {rev.reason} {rev.review_id}")
            elif rev.reason == "owner_transient":
                log(f"project review skipped job=#{record.get('job_id')}: transient topic owner unreadable")
            else:
                target_pid = rev.review_id if rev.reason == "moved_plain" and rev.review_id else found.id
                note = "（本话题独立复核已达上限，跳过自动复核）" if rev.reason == "rework_cap" else ""
                end_receipt(state_dir, target_pid, topic, key, record, note=note)
        elif first and found.role == projects.MEMBER and status == "waiting_user" and topic_first.enabled() and not triage.enabled():
            asked_receipt(state_dir, found.id, topic, record)
        if not first and found.role == projects.MEMBER:
            release_council_ends(state_dir, topic_id=topic, project_id=found.id, log=log)
        if first and found.role == projects.MEMBER:
            project_context.turn_to_library(state_dir, found.id, topic, record, log)  # COVEY_PROJECT_MEMORY=1: its artifacts and delivery.
    except KeyError:
        return  # The project's record is gone.
    except Exception as exc:  # noqa: BLE001 - the task's end does not depend on it
        log(f"project receipt after job #{job_field(job, 'job_id')} failed: {type(exc).__name__}")


def end_receipt(state_dir, project_id, topic, key, record, *, note: str = "") -> dict:
    """The ``thread_end`` receipt of the member turn ``key`` (``record``, ended)."""
    status = str(record.get("status") or "")
    checkpoint = str(record.get("checkpoint_path") or "")
    label = topic_label(Path(state_dir), topic) or topic[:8]
    head = f"{label} 的任务 #{record.get('job_id')} {RESULTS.get(status, status)}"
    stop_note = _stop_note(record) if status == "cancelled" else ""
    cp = read_checkpoint(Path(checkpoint)) if checkpoint else {}
    try:
        project_context.collect_progress(state_dir, project_id, topic, record, cp)
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass  # An unreadable progress file must not swallow the ordinary receipt.
    said = turn_summary(record, cp, max(40, min(SUMMARY_CHARS, project_lead.RECEIPT_CHARS - len(head) - 1)))
    detail = f"{stop_note}；{cut(said, 120)}" if stop_note and said else (stop_note or cut(said, 160))
    if note:
        detail = f"{detail}{note}" if detail else note
    owner_stop = status == "cancelled" and look.owner_stopped(record) is True
    with projects.lock_records(state_dir, project_id):
        if project_lead.has_lead_request(state_dir, project_id, key):
            return read_object(project_lead.inbox_dir(state_dir, project_id) / f"{project_lead.lead_receipt_id(key)}.json")
        if project_review.enabled():
            existing = next(
                (item for item in project_lead.inbox_items(state_dir, project_id)
                 if item.get("kind") == "thread_end" and str(item.get("source_job_key") or "") == str(key)),
                None,
            )
            if existing is not None:
                return existing
        return project_lead.add_receipt(state_dir, project_id, "thread_end", head + (f"：{detail}" if detail else ""),
                                        thread=topic, relayed=relayed_to_owner(state_dir, key), outcome=status,
                                        owner_stopped=owner_stop, source_job_key=key)


def asked_receipt(state_dir, project_id, topic, record) -> dict:
    """话题优先 with 专项的问题分流 off: an ``asked`` receipt (QUIET_KINDS: wakes no one) tells the lead what was asked."""
    checkpoint = str(record.get("checkpoint_path") or "")
    found = read_checkpoint(Path(checkpoint)) if checkpoint else {}
    asked = found.get("questions") if isinstance(found, dict) else None
    titles = [cut(str(item.get("header") or item.get("question") or ""), 60) for item in asked or () if isinstance(item, dict)]
    titles = [title for title in titles if title][:ASKED_TITLES]
    head = f"{topic_label(Path(state_dir), topic) or topic[:8]} 的任务 #{record.get('job_id')} 在等主人回答"
    said = "；".join(titles) or (str(found.get("question") or "").strip() if isinstance(found, dict) else "")
    return project_lead.add_receipt(state_dir, project_id, "asked", head + (f"：{cut(said, 300)}" if said else ""), thread=topic)


def hold_end(data, key, topic, now) -> None:
    held = [item for item in data.get(RETRY_HELD) or () if isinstance(item, dict) and item.get("key") != key]
    data[RETRY_HELD] = (held + [{"key": key, "topic": topic, "at": now}])[-RETRY_HELD_KEPT:]


def hold_council_end(data, key, topic, now, *, council_id: str = "") -> None:
    held = [item for item in data.get(COUNCIL_HELD) or () if isinstance(item, dict) and item.get("key") != key]
    entry = {"key": key, "topic": topic, "at": now}
    if council_id:
        entry["council_id"] = str(council_id)
    data[COUNCIL_HELD] = (held + [entry])[-COUNCIL_HELD_KEPT:]


def _council_launched_synthesis(
    state: Path,
    topic: str,
    held_at: float,
    *,
    council_id: str = "",
    held_job_id: int = 0,
) -> bool:
    """Whether the bound council (or, for legacy entries without ``council_id``, a council from this turn's window)
    actually enqueued a main-model synthesis job, or was explicitly resolved by a closing turn at/after ``held_job_id``."""
    from covey.core import model_council as core_council
    from covey.core.jobs import topic_job_records

    cid = str(council_id or "").strip()
    if cid:
        rec = core_council.load_council(state, topic, cid)
        if not isinstance(rec, dict):
            return False
        sjid = str(rec.get("synth_job_id") or "").strip()
        rjid = str(rec.get("resolved_by_job_id") or "").strip()
        if not sjid and not rjid:
            return False
        jobs = topic_job_records(state, topic)
        if sjid and any(str(r.get("job_id") or "") == sjid for r in jobs):
            return True
        if rjid and any(str(r.get("job_id") or "") == rjid for r in jobs):
            try:
                rnum = int(rjid)
            except ValueError:
                rnum = 0
            if not held_job_id or (rnum > 0 and held_job_id <= rnum):
                return True
        return False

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
        if _council_launched_synthesis(
            state,
            topic,
            held_at,
            council_id=cid,
            held_job_id=int(job.get("job_id") or 0),
        ):
            continue
        if project_lead.has_lead_request(state, pid, key):
            continue
        end_receipt(state, pid, topic, key, job)
        emitted += 1
        if callable(log):
            log(f"project receipt released after council ended job=#{job.get('job_id')} topic={topic[-8:]}")
    return emitted


COUNCIL_HELD_DISPOSED = "council_held_disposed"
COUNCIL_HELD_DISPOSED_KEPT = 64


def dispose_council_held(
    state_dir,
    project_id: str,
    *,
    topic_id: str,
    council_id: str,
    handled_keys: dict[str, str] | None = None,
    emit_keys: tuple[str, ...] | list[str] | set[str] = (),
    log=None,
) -> dict:
    """Explicit item-by-item disposition of historical ``council_held`` entries bound to ``(topic_id, council_id)``.

    - Entries in ``handled_keys`` (``key -> verification evidence``) are atomically removed from ``council_held`` and
      recorded under ``council_held_disposed`` without replaying stale ``thread_end`` receipts.
    - Entries in ``emit_keys`` are atomically removed and emitted exactly once as ``thread_end`` receipts (unhandled
      receipts are never dropped).
    - Any other entry currently in ``council_held`` is left untouched and reported in ``unclassified`` so newly arrived
      items are never silently discarded.
    """
    state = Path(state_dir)
    pid = str(project_id or "").strip()
    tid = str(topic_id or "").strip()
    cid = str(council_id or "").strip()
    handled = {str(k).strip(): str(v).strip() for k, v in (handled_keys or {}).items() if str(k).strip()}
    to_emit = {str(k).strip() for k in (emit_keys or ()) if str(k).strip()} - set(handled)

    skipped: list[dict] = []
    emit_items: list[dict] = []
    unclassified: list[dict] = []
    now = time.time()

    def change(data):
        kept = []
        disposed = [x for x in (data.get(COUNCIL_HELD_DISPOSED) or ()) if isinstance(x, dict)]
        disposed_keys = {str(x.get("key") or "") for x in disposed}
        for item in data.get(COUNCIL_HELD) or ():
            if not isinstance(item, dict):
                continue
            key = str(item.get("key") or "")
            if str(item.get("topic") or "") != tid or str(item.get("council_id") or "") != cid:
                kept.append(item)
                continue
            if key in handled:
                entry = {
                    "key": key,
                    "topic": tid,
                    "council_id": cid,
                    "action": "handled_skip",
                    "evidence": handled[key],
                    "at": now,
                }
                skipped.append(entry)
                if key not in disposed_keys:
                    disposed.append(entry)
                    disposed_keys.add(key)
            elif key in to_emit:
                emit_items.append(item)
                if key not in disposed_keys:
                    disposed.append({
                        "key": key,
                        "topic": tid,
                        "council_id": cid,
                        "action": "emitted",
                        "evidence": "verified_unhandled",
                        "at": now,
                    })
                    disposed_keys.add(key)
            else:
                kept.append(item)
                unclassified.append(item)
        if kept:
            data[COUNCIL_HELD] = kept
        else:
            data.pop(COUNCIL_HELD, None)
        if disposed:
            data[COUNCIL_HELD_DISPOSED] = disposed[-COUNCIL_HELD_DISPOSED_KEPT:]

    projects.update(state, pid, change)
    emitted: list[str] = []
    for item in emit_items:
        key = str(item.get("key") or "")
        job = find_job_record(state, key) if key else None
        if not job:
            continue
        end_receipt(state, pid, tid, key, job)
        emitted.append(key)
        if callable(log):
            log(f"project receipt emitted during council_held disposition job=#{job.get('job_id')} topic={tid[-8:]}")
    return {
        "skipped": [x["key"] for x in skipped],
        "emitted": emitted,
        "unclassified": [str(x.get("key") or "") for x in unclassified],
    }


def relayed_to_owner(state_dir, key) -> bool:
    """Whether the member's turn ``key`` had its conclusion or stop sent to the owner's top level, by its task runner before
    the runner ended (app/butler_relay.py: a turn the owner waits for, app/relay_targets.py awaited_target)."""
    from covey.app.relay_send import relay_path

    return read_object(relay_path(state_dir, key)).get("state") == "sent"


def told_already(state_dir, project_id, key) -> bool:
    """Whether every receipt the lead's turn ``key`` read is of a member's turn whose result the owner was sent already
    (``relayed``), or a consult's (``collab_answered``: its integrator delivers what came of it, the lead only reads it): a
    ``thread`` or ``note`` report of that turn would tell him the same again, so it is not sent (``reported``)."""
    taken = project_lead.taken_receipts(state_dir, project_id, key)
    return bool(taken) and all(item.get("kind") == "thread_end" and item.get("relayed") is True
                               or item.get("kind") == collab.RECEIPT_ANSWERED for item in taken)


# The loop.

class ProjectLoop:
    """The feature object: the thread that wakes leads and applies the guards. ``env``: app/butler_env.py ButlerEnv (the Harness
    apps, the state directory)."""
    name = "project_loop"

    def __init__(self, runtime, env, stop=None) -> None:
        """``stop``: app/project_clicks.py ``stop_tasks`` (it imports this module, so the wiring hands it over); none, no task is stopped."""
        self.runtime, self.env, self.stop = runtime, env, stop
        self.waiting = {}
        self.last_sweep = 0.0
        self._steward_sweep = True
        self._reviews_recovered = False
        triage_flow.attach(env)  # The 专项卡's 不对 click reaches the member topic through it (app/triage.py correct).
        project_review.attach(env)  # Topic-side two-step review resolves model catalog through ButlerEnv.

    def threads(self):
        return ((self.name, self.run),) if projects.enabled() else ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        every(self.runtime, TICK, self.tick, isolate=self.name)

    def tick(self, now=None) -> None:
        """One look at every active project."""
        if not projects.enabled() or not self.env.state_dir:
            return
        now = time.time() if now is None else now
        state = Path(self.env.state_dir)
        if project_review.enabled() and not self._reviews_recovered:
            try:
                _, converged = project_review.recover_interrupted_reviews(state, log=self.runtime.log, return_status=True)
                if converged:
                    self._reviews_recovered = True
            except Exception as exc:  # noqa: BLE001
                self.runtime.log(f"project review startup recovery failed: {type(exc).__name__}")
        if now - self.last_sweep >= SWEEP_EVERY:
            self.last_sweep = now
            project_end.sweep(state, getattr(self.env, "topics", None), self.runtime.log)
        records = projects.records(state)
        has_steward = any(row.get("coordinating") for row in records)
        if triage.enabled() or has_steward or self._steward_sweep:
            triage_flow.sweep(self.env, now)
            self._steward_sweep = has_steward or triage_flow.has_pending_work(state)
        for record in records:
            if record.get("expired") or record.get("state") != projects.ACTIVE:
                continue
            try:
                self.look(record, now)
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                self.runtime.log(f"project loop failed project={str(record.get('id'))[:8]}: {type(exc).__name__}")

    def pause(self, record, reason, now=None, idle=0) -> None:
        """The project paused by a guard (``reason``: tokens, wakes, stalled). With COVEY_PROJECT_ASK=1 the same write keeps
        ``pause_ask`` for app/project_cards.py to put to the owner, and a ``tokens`` pause stops the member topics' tasks."""
        ask = projects.ask_enabled()
        now = time.time() if now is None else now
        kept = []

        def change(data):
            fresh = data.get("state") == projects.ACTIVE
            data["state"], data["state_reason"] = projects.PAUSED, str(reason)[:200]
            if ask and fresh:
                data["pause_ask"] = {"reason": reason, "why": pause_words(data, reason, now, idle), "at": now, "choice": "",
                                     "halted": 0, "card": {}}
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

    def observe(self, record, now) -> None:
        state, pid = Path(self.env.state_dir), record["id"]
        lane = projects.coordination_lane(state, record)
        changes = {}
        for other, before in record["coordinating"].items():
            target = steward.target_of(state, record, other)
            if not target or target.get("expired") or steward.quiet(state, target, now):
                continue
            current = steward.signal(state, target)
            if current != before:
                changes[other] = current
        if not changes and lane == record.get("lane"):
            return
        changed = []

        def mark(data):
            if data.get("expired") or data["state"] != projects.ACTIVE or not data["coordinating"]:
                return
            data["lane"] = lane
            for other, current in changes.items():
                if data["coordinating"].get(other) == record["coordinating"][other]:
                    data["coordinating"][other] = current
                    changed.append(other)

        projects.update(state, pid, mark, touch=False)
        if changed:
            text = "这些专项有变化，请核对是否需要协调：" + "、".join(changed)
            project_lead.add_receipt(state, pid, "project_progress", text, at=now)

    def look(self, record, now) -> None:
        state, pid, lead = Path(self.env.state_dir), record["id"], str(record.get("lead_topic_id") or "")
        if lead:
            from covey.app import binding
            try:
                lead_data = load_topic(state, lead)
            except (OSError, ValueError):
                lead_data = {}
            ps = binding.pending_switch_view(lead_data, now=now)
            if ps is not None:
                if lead_busy(state, lead):
                    return  # Wait for running turn to settle before applying pending switch or waking lead.
                chat_id = str(record.get("chat_id") or lead_data.get("chat_id") or "")
                applied = binding.consume_pending_lead_switch(self.env, state, lead, chat_id)
                if applied is None:
                    # If pending_switch is still held (e.g. open owner project_ask or transient busy),
                    # never fall through to wake() on the old model.
                    try:
                        after_data = load_topic(state, lead)
                    except (OSError, ValueError):
                        after_data = {}
                    if binding.pending_switch_view(after_data, now=now) is not None:
                        return
                record = projects.read_record(state, pid) or record
            elif isinstance(lead_data.get(binding.PENDING_SWITCH_KEY), dict):
                # Expired pending_switch on disk: consume cleans it up and restores any paused auto-wakes.
                chat_id = str(record.get("chat_id") or lead_data.get("chat_id") or "")
                binding.consume_pending_lead_switch(self.env, state, lead, chat_id)
                record = projects.read_record(state, pid) or record
        if hold(record, now) == "tokens":
            return self.pause(record, "tokens", now)
        if record.get(RETRY_HELD):
            self.held_ends(record, state)
        if record.get(COUNCIL_HELD):
            release_council_ends(state, project_id=pid, log=self.runtime.log)
        if project_review.enabled():
            project_review.flush_pending_reviews(state, record, log=self.runtime.log)
        if record.get("lead_wakes_paused"):
            return
        if record.get("coordinating") and projects.autowake_enabled():
            self.observe(record, now)
        pending = unread(state, pid)
        if pending:
            fewer = topic_first.enabled()
            waking = rousing(state, record, pending) if fewer else pending
            due = bool(waking) and autowake_due(waking)
            if due and (settling(waking, now) or sibling_running_hold(state, record, waking, now)
                        or (fewer and gathering(state, record, waking, now))):
                return  # Gather ordinary receipts, and coalesce intermediate done receipts while siblings still run.
            if due and not lead_busy(state, lead):
                if self.waits(record, state, waking, now):
                    return
                guard = _lead_failure_guard(state, record, now)
                if guard == "pause":
                    pause_lead_wakes(state, pid)
                    self.runtime.log(f"project lead auto-wakes paused after consecutive failures project={pid[:8]}")
                    return
                if guard == "cooldown":
                    return
                reason = hold(record, now)
                return self.pause(record, reason, now) if reason else self.wake(record, now)
            if not due:
                if (not projects.autowake_enabled() or fewer) and resting(state, record, []):
                    return self.rest(record, state, now)
                return
        if resting(state, record, pending):
            return self.rest(record, state, now)
        if projects.autowake_enabled():
            self.stall(record, state, now, lead, pending)

    def inbox(self, state, pid) -> list:
        return receipts(state, pid)

    def held_ends(self, record, state) -> None:
        """话题优先: member turns whose ``thread_end`` waited for their automatic retry, let go once retry is out or will not come."""
        pid, settled = record["id"], {}
        for item in record.get(RETRY_HELD) or ():
            key = str(item.get("key") or "") if isinstance(item, dict) else ""
            job = find_job_record(state, key) if key else None
            if job is None or job.get("auto_retry_state") not in RETRY_COMING:
                settled[key] = job or {}
        if not settled:
            return
        mine = []

        def change(data):
            kept = []
            for item in data.get(RETRY_HELD) or ():
                key = str(item.get("key") or "") if isinstance(item, dict) else ""
                (mine if key in settled else kept).append(item)
            if kept:
                data[RETRY_HELD] = kept
            else:
                data.pop(RETRY_HELD, None)
        projects.update(state, pid, change)
        for item in mine:
            key = str(item.get("key") or "") if isinstance(item, dict) else ""
            job = settled.get(key) or {}
            if (not job or job.get("auto_retry_state") == "queued" or job.get("retried_by")
                    or job.get("auto_retry_note") in TAKEN_OVER):
                continue
            topic = str(job.get("topic_id") or item.get("topic") or "")
            end_receipt(state, pid, topic, key, job)
            self.runtime.log(f"project receipt of job #{job.get('job_id')} written: its retry will not come")

    def rest(self, record, state, now) -> None:
        """Nothing to do: folded away once ``projects.idle_seconds()`` have passed since anything happened (a task ended, a receipt came, the
        owner spoke, the project was opened or opened again). Pinned projects are kept active and not auto-folded. The pause card is not sent and nothing is asked."""
        pid = record["id"]
        self.unstall(record, state)  # Nothing left to do: a reminder of a stall is over.
        if record.get("coordinating"):
            return
        if record.get("expired") or projects.is_pinned(record):
            return
        if now - quiet_since(state, record) < projects.idle_seconds():
            return
        days = projects.idle_days()

        def change(data):
            if data.get("state") != projects.ACTIVE or data.get("expired") or projects.is_pinned(data):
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
                projects.update(state, record["id"], lambda data: data.pop("stall", None))
            except (KeyError, ValueError):
                pass

    def stall(self, record, state, now, lead, pending=()) -> None:
        """Something to do and nothing moving: a reminder after ``projects.stall_seconds()`` of it (a ``stalled`` receipt, which wakes the lead),
        and as long again with nothing moving the project is paused. A task running is movement; a project with nothing to do never stalls,
        nor one that only waits for the owner's answer (``movable``: the owner, not the lead, moves it)."""
        topics = [lead, *(record.get("threads") or ())]
        if running_turns(state, topics) or project_review.project_has_active_reviews(state, record):
            return
        if not movable(state, topics, pending):
            return self.unstall(record, state)  # Only the owner's answer is awaited now: no stall, and none left over.
        pid = record["id"]
        receipts = self.inbox(state, pid)
        activity = last_activity(state, record, receipts)
        marker = record.get("stall") if isinstance(record.get("stall"), dict) else {}
        if marker and activity > float(marker.get("activity") or 0):
            marker = {}  # Something moved since the reminder: a new idle begins.
            projects.update(state, pid, lambda data: data.pop("stall", None))
        if not marker:
            if now - activity > projects.stall_seconds():
                minutes = int((now - activity) // 60)
                project_lead.add_receipt(state, pid, "stalled", f"专项还有要做的事，已经 {minutes} 分钟没有任务在跑，也没有新的回执。", at=now)
                projects.update(state, pid, lambda data: data.__setitem__("stall", {"at": now, "activity": activity}))
            return
        if now - float(marker.get("at") or now) > projects.stall_seconds():
            self.pause(record, "stalled", now, now - activity)

    def waits(self, record, state, pending, now) -> bool:
        """Whether the lead's wake is held back (``limit_wait``): a wake would only fail."""
        pid = record["id"]
        why, until = limit_wait(state, record, pending, now)
        if not why:
            return False
        if self.waiting.get(pid) != (why, until):
            self.waiting[pid] = (why, until)
            self.runtime.log(f"project wake held project={pid[:8]} why={why} until={time.strftime('%H:%M:%S', time.localtime(until))}")
        return True

    def wake(self, record, now) -> None:
        """One wake-up turn queued (its number counted first: a lost one is looked for again, never doubled)."""
        pid, mine = record["id"], []
        self.waiting.pop(pid, None)

        def change(data):
            if data.get("state") != projects.ACTIVE or data.get("expired"):
                return
            if data.get("lead_wakes_paused"):
                return
            wakes = wakes_of(data)
            data["wakes"] = {"count": wakes["count"] + 1, "streak": wakes["streak"] + 1, "last_at": now,
                             "recent": [t for t in wakes["recent"] if now - t < HOUR][-projects.MAX_WAKES_HOUR:] + [now]}
            mine.append(data["wakes"]["count"])
        with wake_lock(self.env.state_dir, pid):
            lead = str(record.get("lead_topic_id") or "")
            if lead and lead_busy(self.env.state_dir, lead):
                return
            fresh = projects.update(self.env.state_dir, pid, change)
            if not mine:
                return
            message = projects.wake_id(pid, mine[0])
            if self.enqueue(fresh, message):
                self.runtime.log(f"project woken project={pid[:8]} message={message}")
            else:
                self.runtime.log(f"project wake not queued project={pid[:8]} message={message}")

    def nudge(self, project_id: str, now=None) -> None:
        """Immediately inspect one active project (e.g. after a same-project ``lead_request`` lands in its inbox).
        Serialized against ``wake`` via ``wake_lock`` and never raises."""
        if not projects.enabled() or not self.env.state_dir or not project_id:
            return
        try:
            record = projects.read_record(self.env.state_dir, project_id)
            if not record or record.get("expired") or record.get("state") != projects.ACTIVE:
                return
            self.look(record, time.time() if now is None else now)
        except Exception as exc:  # noqa: BLE001 - periodic tick will pick up the inbox receipt
            self.runtime.log(f"project nudge failed project={str(project_id)[:8]}: {type(exc).__name__}")

    def enqueue(self, record, message) -> bool:
        """The wake-up turn queued as a message in the lead's topic (an alias makes the message the topic's)."""
        state, chat, topic = Path(self.env.state_dir), str(record.get("chat_id") or ""), str(record["lead_topic_id"])
        data = load_topic(state, topic)
        app = lead_app(self.env, state, data)
        if app is None:
            return False
        remember_topic_message(state, topic, chat, message)
        ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if ctx.topic_id != topic:
            return False
        append_history(ctx.history_path, "user", WAKE_TEXT, {"message_id": message})
        return app.submission.enqueue_chat_job(ctx, WAKE_TEXT, chat, message, prompt_content=WAKE_TEXT) is not None


def lead_app(env, state, data):
    """The app a lead's turns run on: the Harness its topic.json (``data``) is bound to, else, before the lead has one, the
    butler's (app/butler_harness.py: the settings', else Claude Code while it can, else the first enabled Harness that takes
    the Bridge's tools). None when that Harness is not enabled here: a lead's session is its Harness's own."""
    apps = env.topics.apps
    return apps.get(data.get("harness_id") or butler_harness.chosen(state, apps)[0])


def batch_seconds() -> float:
    """How long ordinary receipts are gathered before they wake the lead: with 协作 on (COVEY_COLLAB=1)
    COVEY_PROJECT_BATCH_SECONDS, else BATCH_SECONDS (also for a value that is not a number); 0 turns it off. Off with 协作 off:
    each wakes at the next look, as before."""
    if not turn_source.enabled():
        return 0.0
    raw = str(cenv.get(BATCH_ENV, "")).strip()
    try:
        value = float(raw) if raw else float(BATCH_SECONDS)
    except ValueError:
        return float(BATCH_SECONDS)
    return value if 0 <= value < 3600 else float(BATCH_SECONDS)  # Also NaN and infinity.


def gather_seconds() -> float:
    """Quiet interval for routine results while sibling topics run, shared with topic-first gathering."""
    try:
        value = float(cenv.get(GATHER_ENV, GATHER_SECONDS))
    except (TypeError, ValueError):
        return GATHER_SECONDS
    return value if 0 <= value < 3600 else GATHER_SECONDS


def urgent(item) -> bool:
    """Whether the receipt ``item`` wakes the lead at once, never gathered: a ``start``, the owner's choice on a pause card,
    a held question (it waits only 180 seconds), a 协作 gap (core/collab.py RECEIPT_WAKES)."""
    kind = item.get("kind")
    return (kind in (*ALWAYS_WAKE, "owner_said", "asked", "blocked", "failed") or collab.RECEIPT_WAKES.get(kind) is True
            or (kind == "thread_end" and not _routine_done_receipt(item)))


def settling(pending, now) -> bool:
    """Whether the lead's wake-up waits a moment for more receipts (``batch_seconds``, with 协作 on): none of ``pending`` is
    ``urgent``, the newest ordinary one came less than the window ago, and the oldest has waited less than BATCH_STRETCH
    windows. Topics that end within seconds of one another are then read in one turn, not one turn each. A consult's
    receipt (``collab_answered``) wakes nobody and counts for neither."""
    window = batch_seconds()
    if window <= 0 or any(urgent(item) for item in pending):
        return False
    times = [float(item.get("at") or 0) for item in pending if item.get("kind") not in collab.RECEIPT_WAKES]
    return bool(times) and now - max(times) < window and now - min(times) < window * BATCH_STRETCH


def _routine_done_receipt(item) -> bool:
    """Whether ``item`` is a normal completed member ``thread_end`` (not failed, cancelled, owner word, question or start)."""
    if item.get("kind") != "thread_end":
        return False
    outcome = str(item.get("outcome") or "")
    txt = str(item.get("text") or "")
    if "阻塞" in txt or "卡住" in txt:
        return False
    return outcome == "done" if outcome else not any(bad in txt for bad in ("失败", "出错", "已取消", "已停止"))


def sibling_running_hold(state_dir, record, pending, now) -> bool:
    """Event-graded lead wake: while other member topics of the project are still actively executing, hold purely routine
    intermediate ``done`` receipts for one quiet interval (at most two intervals) so the lead does not wake after every
    single sub-turn just to say it is still waiting on siblings. Releases immediately when all member topics finish, or when
    any failure/cancellation, question, owner message or gap arrives."""
    window = gather_seconds()
    if window <= 0 or batch_seconds() <= 0 or any(urgent(item) for item in pending):
        return False
    active_items = [item for item in pending if item.get("kind") not in collab.RECEIPT_WAKES]
    if not active_items or not all(_routine_done_receipt(item) for item in active_items):
        return False
    members = [topic for topic in record.get("threads") or () if isinstance(topic, str)]
    if not members or not running_turns(state_dir, members):
        return False
    times = [float(item.get("at") or 0) for item in active_items]
    return bool(times) and now - max(times) < window and now - min(times) < 2 * window


def others_running(state_dir, record, besides) -> bool:
    """Whether a member topic of ``record``'s project other than ``besides`` has a turn queued or running."""
    return any(job.get("status") in RUNNING for topic in record.get("threads") or ()
               if isinstance(topic, str) and topic not in besides for job in topic_job_records(state_dir, topic))


def rousing(state_dir, record, pending) -> list:
    """话题优先: receipts of ``pending`` that may wake the lead."""
    return [item for item in pending if (item.get("kind") not in QUIET_KINDS or item.get("checklist_affected")) and not (
        item.get("kind") == "owner_said" and not others_running(state_dir, record, {str(item.get("thread") or "")}))]


def receipt_status(state_dir, item) -> str:
    if item.get("outcome"):
        return str(item["outcome"])
    found, thread = RECEIPT_JOB.search(str(item.get("text") or "")), str(item.get("thread") or "")
    if found is None or not thread:
        return ""
    return next((str(job.get("status") or "") for job in topic_job_records(state_dir, thread)
                 if str(job.get("job_id") or "") == found.group(1)), "")


def gathering(state_dir, record, pending, now) -> bool:
    """话题优先: hold purely routine done receipts up to GATHER_SECONDS while sibling member topics still execute."""
    window = gather_seconds()
    if window <= 0:
        return False
    ends = [item for item in pending if collab.RECEIPT_WAKES.get(item.get("kind")) is not False]
    if not ends or any(urgent(item) or item.get("kind") != "thread_end"
                       or receipt_status(state_dir, item) != "done" for item in ends):
        return False
    if now - min(float(item.get("at") or 0) for item in ends) >= window:
        return False
    return others_running(state_dir, record, {str(item.get("thread") or "") for item in ends})


def autowake_due(pending) -> bool:
    """Whether ``pending`` receipts wake the lead: a ``start``, the owner's choice on a pause card or a ``question`` (a held
    question waits only 180 seconds, app/triage.py) always does, the others with COVEY_PROJECT_AUTOWAKE=1. 协作's own
    (core/collab.py RECEIPT_WAKES): a gap the integrator cannot close always wakes, an answer never does. A member turn the
    owner manually stopped (``owner_stopped``) is kept in the inbox for context but never auto-wakes the lead."""
    kinds = [item.get("kind") for item in pending]
    if any(kind in ALWAYS_WAKE or collab.RECEIPT_WAKES.get(kind) for kind in kinds):
        return True
    return projects.autowake_enabled() and any(
        item.get("kind") not in collab.RECEIPT_WAKES and not item.get("owner_stopped")
        for item in pending
    )


def limit_wait(state_dir, record, pending, now) -> tuple:
    """(why, until when) a lead that ``pending`` receipts are due to wake is not woken now, or ('', 0.0)."""
    lead = str(record.get("lead_topic_id") or "")
    turns = sorted(topic_job_records(state_dir, lead), key=lambda job: int(job.get("job_id") or 0), reverse=True)
    latest = turns[0] if turns else {}
    ended = board_read.ended_at(latest) if latest else 0.0
    if any(item.get("kind") in OWN_WAKES and float(item.get("at") or 0) > ended for item in pending):
        return "", 0.0
    if latest and stuck(latest):
        row = next((n for n, job in enumerate(turns) if not stuck(job)), len(turns))
        until = ended + DOWN_LADDER[min(row, len(DOWN_LADDER)) - 1]
        if now < until:
            return "down", until
    if latest and failure.failure_code(latest) in LIMIT_CODES:
        state = latest.get("auto_retry_state")
        due = float(latest.get("auto_retry_at") or 0) or ended
        if state in RETRY_COMING and now - due < LIMIT_REST:
            return "retry", due
        if not state and now - ended < LIMIT_REST:
            return "rest", ended + LIMIT_REST
    return "", 0.0


def backend_down(job) -> bool:
    if job.get("status") == "failed" and str(job.get("status_message") or "").startswith(failure.STARTUP_FAILED):
        return True
    return failure.failure_code(job) == failure.START_FAILED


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


def quiet_start(state_dir, job, now=None) -> bool:
    """Whether the owner is told nothing of ``job``, a wake-up turn whose Harness did not start after an earlier one didn't."""
    now = time.time() if now is None else now
    try:
        if not projects.enabled() or not projects.is_wake(job_field(job, "message_id")):
            return False
        number = int(job_field(job, "job_id") or 0)
        earlier = [record for record in topic_job_records(Path(state_dir), job_field(job, "topic_id"))
                   if int(record.get("job_id") or 0) < number]
        before = max(earlier, key=lambda record: int(record.get("job_id") or 0), default=None)
        return before is not None and backend_down(before) and now - board_read.ended_at(before) < HOUR
    except Exception:  # noqa: BLE001
        return False
