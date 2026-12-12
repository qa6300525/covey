"""到点回来看 at the Bridge (COVEY_REVISIT=1, docs/usage.md 到点回来看): a topic that waits on something outside (a
training, CI, a deploy) ends its turn with ``revisit`` in its checkpoint, and the Bridge queues one turn of that topic
when the time comes, instead of a turn that polls for minutes holding a slot. The record is core/revisits.py's. Off: no rule line, no
thread, no record, nothing read.

- Asked for (``after_runner``, the Bridge once a turn's runner is gone, from app/butler/butler_relay.py after_runner; rule 8 keeps
  a task process to its own card and record): a turn that ended done with ``revisit`` ({minutes, look}) in its checkpoint
  sets its topic's record, replacing the one before (one at a time a topic). An ordinary topic's only: not the butler's
  family, not a project's, not a 代答 topic (``REVISIT_RULE`` is in no other turn's message, app/turns/runs.py). With 话题优先
  on (core/topic_first.py) a project's member topic may too (``may_revisit``): its line waits on its own; the lead and the
  butler's family still may not.
- Queued (the ``revisits`` thread, every TICK seconds): a PENDING record past its ``due_at`` whose topic has nothing
  queued, running or waiting for the owner is marked FIRED with its turn's message id first, then the turn is queued as
  a message of the topic (``enqueue_chat_job``, as app/project/project_loop.py wakes a lead; ``WAKE`` is its text). One that
  could not be queued is PENDING again RETRY seconds later. A FIRED record whose turn has no job record LOST seconds on
  is queued again under the next try; one whose turn ended without ``after_runner`` seeing it (the Bridge was down) is
  settled by the thread the same way. The records are on disk: a restart goes on where it was.
- The revisit turn ended (``after_runner``): its own ``revisit`` sets the next one (``round`` one more, at most
  core/revisits.py MAX_ROUND in a row), else the record goes; a turn that did not end done ends the watch, unless
  an automatic retry (app/turns/auto_retry.py: a rate limit, a server fault) is scheduled for it: the watch waits for that
  retry and goes on with its end (``lineage``), a retry that is cancelled or runs out ends it as before.
- Quiet (``silent``, app/turns/turn_delivery.py TurnDelivery, in the task runner): a revisit turn that found nothing new
  (``"unchanged": true``) and asks for the next look is not told: its saved reply is kept and counts as delivered (no
  answer card, no relay to the top level), its task card shows its first sentence, and the 看板 keeps the topic as seen
  when its result before was (``keep_seen``). The look that ends the watch (no next ``revisit``, or MAX_ROUND reached)
  always reports.
- Not a revisit's any more (``drop_for_project``, ``purge``): a topic that joins or becomes a project (app/project/project_members.py
  join_topic, app/project/projects.py) loses its record then, with one log line; whatever is left of an earlier one (a record the
  Bridge before this rule wrote) is removed by the thread's next look and by ``settle``, and the 看板 and the web page never
  show a record of a topic that may not have one (``board_rows``, app/web/web_collect.py later_and_drafts). With 话题优先 on a
  member topic keeps its record when it joins (``may_revisit`` says yes); one that becomes a lead's still loses it.
- A member's quiet look (``quiet_turn``, 话题优先 on): a revisit turn ``silent`` keeps back leaves its lead no ``thread_end``
  either (app/project/project_loop.py after_runner): nothing changed, nobody is woken for it.
- The owner stopped it (``settle``, ``look``, T990): a turn of the topic the owner stopped himself (core/jobs.py owner_stopped)
  takes the pending record away at once, and one not yet fired whose topic's latest task the owner stopped since it was
  set (core/jobs.py stopped_by_owner: the Bridge was down when the turn ended) is dropped instead of queued; the butler's
  or a lead's stop of the topic (app/project/project_tools.py stop_topic) takes it away too (``drop``).
- The owner moved on (``settle``): an owner's turn that ended done and set no revisit takes the pending record of its topic
  away when its time has passed (``due_at`` <= now) and the turn ran after it was set: the owner looked at it himself and
  the wake-up would only repeat him. Before its time the record stays: what it waits for (a training, CI) is outside the
  topic, a chat about something else does not end it, and the 取消 on the 看板 and the page takes it back.
- Seen and taken back (the 看板, cards/board.py REVISIT_KIND, app/panels/digest.py claim): each record of the chat is a row
  (``board_rows``) with 取消, the owner's only (``cancel``).
- The last look of a row (``enqueue``): the revisit turn of a record at MAX_ROUND is told it is the last (``LAST``), so its
  reply does not promise a look that will not come.
- 写了回看却不结束 (``Linger``, in the task runner: app/turns/worker.py hands it to the turn's task monitor, core/longtask.py
  ``watch``): a revisit is set only once its turn has ended, so a turn that wrote ``revisit`` and watches on in itself holds a
  slot for nothing (T134 looked for hours in one turn). One still running LINGER seconds after its checkpoint first asked for
  one is reminded once, as the Bridge's own words into the running turn (app/steer/steering.py deliver_steer ``internal``, as
  app/clicks/interaction.py's tool reminder), to say where it stands and end; its 执行过程 gets a line of the Bridge's. Never a
  stop: a turn with real work left finishes it. Only where its revisit would be set (``linger``: the switch on, a topic
  that may ask for one, a turn that delivers its own result) and its Harness takes words mid-turn (``steering``).
- 条件回看 (core/revisit_checks.py, on by default): a revisit may name a check, one command the Bridge
  runs every few minutes with no model (``watch``, on this thread's tick: at most WORKERS at once on a small pool, so its
  marks go through the same record lock as the rest). Taken only for a topic of the owner's private chat that works on this
  machine (``checks_allowed``): a group's (whose members' turns run as his), a device's or one that keeps off this
  machine's files gets its revisit with ``note`` instead and is looked at by time. Met, or given up after errors, the
  record gets ``hit`` and its ``due_at`` becomes now: the turn is queued as at its time (``look``, ``fire``), and its
  words say what was found (``wake_text``); the minutes asked for are the latest it looks. Its rule is in the turn's
  rules only where it would be taken (``revisit_rule``). A met or given-up check is not dropped when the owner moves on
  (``settle``): his turn may not have seen it; its words then say when he was last through the topic (``owner_at``).
  The Bridge's stop ends the checks still running (``close``, app/unified.py stop_children).
"""
from __future__ import annotations

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from covey.cards.trace_view import BRIDGE_NOTE
from covey.core import background
from covey.core import home as homes
from covey.core import revisit_checks as checks
from covey.core import revisits as records
from covey.core import schedules, topic_first, topic_wake, turn_source, waiting
from covey.core.board_read import ended_at, launch_form, unrun
from covey.core.checkpoint import read_checkpoint
from covey.core import gates
from covey.core.harness import backend_capabilities
from covey.core.history_storage import append_history
from covey.core.memory_words import owner_chat
from covey.core.process import stop_group
from covey.core.process_env import child_process_env
from covey.core.jobs import (find_job_record, job_field, job_key, owner_stopped, select_job_records, stopped_by_owner,
                             topic_job_records)
from covey.core.statuses import ENDED, retry_pending, retry_queued
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.store import directory_store
from covey.core.topic_seen import read_seen, record_reads
from covey.core.topics import label_title, load_topic, remember_topic_message

TICK = 30
START_WAIT = 20  # After the Bridge starts: its own recovery of interrupted turns goes first.
RETRY = 60  # Seconds before a turn that could not be queued is tried again.
LOST = 120  # Seconds a FIRED record's turn may have no job record before it is queued again.
MAX_TRIES = 5  # Turns of one revisit queued (each lost or refused one tried again) before it is given up.
# The turn's message: what it is and what to do, the look the turn before asked for in it.
WAKE = ("[Bridge 叫醒] 到了上一轮约定的回看时间，要看的是：{look}\n"
        "先看现在的状态。和上次比没有变化：检查点写 \"unchanged\": true，回复一句话。有变化：照常回复。"
        "还要接着等，就再写 revisit。")
# Added to WAKE for the revisit turn of a record at core/revisits.py MAX_ROUND: no look comes after it.
LAST = ("\n这是连续自动回看的第 {n} 次，也是最后一次：这一轮结束后不会再自动叫醒，再写 revisit 也不会排上。"
        "照常回复用户现在的状态；还要接着盯的，在回复里请用户在话题里说一声，他说了就能接着约。")
# Put after the checkpoint file in an ordinary topic's turns (app/turns/runs.py _revisit_note), only with the switch on.
REVISIT_RULE = ("到点回来看：要等外部的事（训练、CI、部署）出结果时，不在这一轮里反复查：在检查点写 "
                "revisit：{\"minutes\":30,\"look\":\"回来看什么\"}，回复里交代现状和几点回来看，然后结束这一轮，"
                "不在同一轮里接着守着（回看从这一轮结束才开始计时），Bridge 到点叫醒这个话题一次。"
                "被叫醒的那一轮没有变化就写 \"unchanged\": true（不打扰用户）；只有用户明说要定期看时，才每次看完再约下一次。")
# With 周期任务 on and a butler to hand it to (app/butler/butler_asks.py enabled): where a revisit's row ends and a 周期任务 begins.
SCHEDULE_HINT = ("用户要按钟点长期反复做的（每天 9 点、每周五）是周期任务，不用回看一次次接力：只有管家能建，"
                 "用户亲自发来的那一轮按“要管家办的事”交给管家，其余的轮在回复里请用户对管家说。")


# 条件回看 (on by default), where a check would be taken (``checks_allowed``): after REVISIT_RULE.
CHECK_RULE = ("要等的事能用一条命令判断时，revisit 里再写 check，如 "
              "\"check\":{\"run\":[\"ssh\",\"-o\",\"BatchMode=yes\",\"主机\",\"true\"],\"every\":10}："
              "Bridge 每 every 分钟（默认 5，最短 1）自己跑一次，不经模型；退出码 0 就马上叫醒你，1 是还没有，"
              "别的退出码或 30 秒没跑完算出错，连着出错 3 次也叫醒你。要看结果有没有变就加 \"when\":\"changed\"（约下时的结果算看过）。"
              "run 是参数列表，不经 shell：不写 bash -c、管道、分号、重定向；文件用 [\"test\",\"-e\",路径]，网页用 [\"curl\",\"-fsS\",网址]；"
              "默认在主目录跑，别处写 \"cwd\":绝对路径。到 minutes 分钟还没满足，也会回来看一次。回复里写清盯的是哪条命令。")
# A turn of a revisit whose check was met (``wake_text``): what was found, and what to do.
WAKE_MET = ("[Bridge 叫醒] 你约的条件满足了，提前回来看：{look}\n检查命令：{command}\n它这次的结果：{said}\n"
            "先看现在的状态，照常回复。还要接着等，就再写 revisit。")
# A turn of a revisit whose check gave up after errors.
WAKE_ERROR = ("[Bridge 叫醒] 你约的条件检查出错，已经停了，提前叫醒你：{look}\n检查命令：{command}\n出错：{said}\n"
              "多半是命令写错了、目录不对或缺权限。还要接着盯，就修好命令重新写 revisit 的 check，或只写 minutes 按时间回看。")
FALLBACK = "\n你约的条件到这个时间还没满足（查了 {runs} 次，最后一次 {at}：{said}）。"
NOTE = "\n上一轮写的 check 没有生效（{note}），这次是按时间回来的。"
OWNER_AT = "\n用户 {at} 在这个话题里亲自推进过一轮，先看这件事是不是已经处理了。"


def revisit_rule(checks_too=False) -> str:
    """The rule a turn of a topic that may ask for a revisit carries (app/turns/runs.py _revisit_note): REVISIT_RULE, with
    CHECK_RULE where a check would be taken (``checks_too``: ``checks_allowed`` said yes) and SCHEDULE_HINT when a 周期任务
    could be asked of the butler instead (COVEY_SCHEDULES on, app/butler/butler_asks.py enabled)."""
    from covey.app.butler import butler_asks

    return (REVISIT_RULE + (CHECK_RULE if checks_too and checks.enabled() else "")
            + (SCHEDULE_HINT if schedules.enabled() and butler_asks.enabled() else ""))


UNREAD = topic_wake.UNREAD
checks_allowed = topic_wake.checks_allowed
ordinary = topic_wake.ordinary


def may_revisit(state_dir, topic_id, chat_id) -> bool:
    """Whether a topic may ask for a revisit: an ordinary one (``ordinary``); with 话题优先 on (core/topic_first.py) also
    a project's member topic, which waits on its own line (not the lead, not the butler's family, not a 代答 one)."""
    if ordinary(state_dir, topic_id, chat_id):
        return True
    return topic_wake.may_revisit_member(state_dir, topic_id, chat_id)


def drop(state_dir, topic_id, why, log=None, set_at=None) -> bool:
    """The topic's revisit removed (``set_at``: only the one set then), ``why`` in the log line: whether there was one. Called
    outside the topic's lock; the record's own lock is a leaf (core/revisits.py change). Never raises."""
    removed = []

    def edit(data):
        if not data or set_at is not None and data.get("set_at") != set_at:
            return data or None  # Replaced meanwhile, or already gone.
        removed.append(True)
        return None
    try:
        if not records.enabled() or not state_dir or not records.read(state_dir, topic_id):
            return False
        records.change(state_dir, topic_id, edit)
    except Exception:  # noqa: BLE001 - what removes it does not depend on it; the thread's look removes it later
        return False
    if removed and log is not None:
        log(f"revisit dropped topic={str(topic_id)[-8:]}: {why}")
    return bool(removed)


def drop_for_project(state_dir, topic_id, log=None) -> bool:
    """The topic's revisit removed because it is a project's now (``ordinary`` says no): whether there was one (``drop``).
    With 话题优先 on a member topic keeps it (``may_revisit``): its line waits on what it waited on before it joined."""
    if topic_first.enabled() and kept_in_project(state_dir, topic_id):
        return False
    return drop(state_dir, topic_id, "the topic joined a project", log)


def kept_in_project(state_dir, topic_id) -> bool:
    """Whether the topic's revisit stays now that it is a project's (``may_revisit`` with its record's chat). Never raises."""
    try:
        if not records.enabled() or not state_dir:
            return False
        found = records.read(state_dir, topic_id)
        return bool(found) and may_revisit(state_dir, topic_id, str(found.get("chat_id") or ""))
    except Exception:  # noqa: BLE001 - dropped then, as before 话题优先
        return False


def purge(state_dir, record, log=None) -> bool:
    """``record`` (core/revisits.py) removed when its topic may not have one any more (``may_revisit``): a project's (its
    lead's, or with 话题优先 off any), the butler's, 代答's, which nothing reads it for (``settle``). Whether it was. Never raises."""
    topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
    removed = []

    def edit(data):
        if data and data.get("set_at") == record.get("set_at"):
            removed.append(True)
            return None
        return data or None  # Replaced meanwhile, or already gone.
    try:
        if may_revisit(state_dir, topic, chat):
            return False
        records.change(state_dir, topic, edit)
    except Exception:  # noqa: BLE001
        return False
    if removed and log is not None:
        log(f"revisit removed topic={topic[-8:]}: not an ordinary topic")
    return bool(removed)


def after_runner(log, state_dir, job) -> None:
    """The Bridge, once ``job``'s run has ended: its topic's revisit set, followed on or ended. Never raises."""
    try:
        if not records.enabled() or not state_dir:
            return
        record = find_job_record(Path(state_dir), job_key(str(job_field(job, "message_id")), job_field(job, "job_id"))) or {}
        if record and not turn_source.behavior(record).own_delivery:
            return  # A 协作 ask's turn asks for no revisit and ends none.
        settle(log, Path(state_dir), record)
    except Exception as exc:  # noqa: BLE001 - the task's end does not depend on it
        log(f"revisit after job #{job_field(job, 'job_id')} failed: {type(exc).__name__}")


HOPS = 8  # Automatic retries followed from a revisit turn at most.


def _is_revisit_turn(record) -> bool:
    """Whether ``record`` is a revisit turn: stamped ``bridge_wake`` with a ``revisit-`` message id, or an unstamped
    legacy record whose message id starts with ``revisit-``."""
    message = str((record or {}).get("message_id") or "")
    if not records.is_revisit(message):
        return False
    if turn_source.of(record) is None:
        return True
    return turn_source.kind(record) == turn_source.BRIDGE_WAKE


def lineage(state, record):
    """(the message of the revisit turn ``record`` belongs to or its own, the record that settles it, whether it is
    still to come): a revisit turn that failed has an automatic retry scheduled, queued or running (app/turns/auto_retry.py),
    and that retry's end is the turn's; ``record`` may be the turn or one of its retries. Without a revisit turn in its
    lineage, (its own message, ``record``, False)."""
    origin = record
    for _ in range(HOPS):
        before = find_job_record(state, origin["retry_of"]) if origin.get("retry_of") else None
        if before is None:
            break
        origin = before
    message = str(origin.get("message_id") or "")
    if not _is_revisit_turn(origin):
        return str(record.get("message_id") or ""), record, False
    current = origin
    for _ in range(HOPS):
        if retry_pending(current):
            return message, current, True
        if not retry_queued(current):
            break
        found = select_job_records(state, lambda r, key=current["key"]: r.get("retry_of") == key)
        if not found or found[0].get("status") not in ENDED:
            return message, current, True  # Queued or running: its end is the turn's.
        current = found[0]
    return message, current, False


def settle(log, state, record, now=None) -> None:
    """What the turn of job ``record`` (ended) does to its topic's revisit, decided under the record's lock: the Bridge's
    after_runner and its thread may both see a revisit turn end, and only the first one acts."""
    message, record, waiting = lineage(state, record)
    if waiting:
        return  # A retry of a revisit turn that failed is to come: the watch waits for it.
    topic, chat = str(record.get("topic_id") or ""), str(record.get("chat_id") or "")
    status = str(record.get("status") or "")
    if not topic or status not in ENDED:
        return
    if not may_revisit(state, topic, chat):
        existing = records.read(state, topic) if records.enabled() else {}
        if existing:
            purge(state, existing, log)  # Left from before the topic became a project's.
        return
    revisit_turn = _is_revisit_turn({"message_id": message, turn_source.FIELD: turn_source.of(record)})
    checkpoint = read_checkpoint(Path(record["checkpoint_path"])) if record.get("checkpoint_path") else {}
    want = records.wanted(checkpoint) if status == "done" else None
    now = time.time() if now is None else now
    said, quiet = [], []
    spec, note = None, ""  # 条件回看: the check asked for, taken (``spec``) or not (``note``, why).
    if want is not None and "check" in want:
        refused = want["check"] if isinstance(want["check"], str) else checks_allowed(state, topic, chat)
        spec, note = (None, refused) if refused else (want["check"], "")

    def edit(data):
        mine = revisit_turn and data.get("message") == message
        if revisit_turn and not mine:
            return data or None  # Settled already, replaced or cancelled: not this turn's to change.
        round_ = int(data.get("round") or 0) + 1 if mine else 1
        if want is not None and round_ <= records.MAX_ROUND:
            said.append(f"revisit set topic={topic[-8:]} minutes={want['minutes']:g} round={round_}"
                        + (" check" if spec else "") + (" check refused" if note else ""))
            quiet.extend([True] if mine and records.unchanged(checkpoint) else [])  # The turn ``silent`` kept back.
            # Woken by its check's errors, a check set again waits for ERRORS_MAX of them, not for its first.
            patient = mine and (data.get("hit") or {}).get("why") == checks.ERROR
            return records.armed(topic, chat, want, by=job_key(message, record.get("job_id")), round_=round_, now=now,
                                 check=checks.armed(spec, now, patient=patient) if spec else None, note=note)
        if not mine:
            if data and data.get("state") == records.PENDING and status == "cancelled" and owner_stopped(record):
                said.append(f"revisit dropped topic={topic[-8:]}: the owner stopped the topic")
                return None  # He stopped the topic himself: nothing of the Bridge's wakes it (T990).
            # Non-revisit Bridge wakes (such as a background command wake) are not owner turns that moved the topic on.
            through = (data and status == "done" and data.get("state") == records.PENDING
                       and turn_source.kind(record) != turn_source.BRIDGE_WAKE
                       and ended_at(record) > float(data.get("set_at") or 0))
            if through and data.get("hit"):
                # 条件回看: what its check found may be news to the owner's turn; its words say when he was through.
                return {**data, "owner_at": ended_at(record)}
            if through and float(data.get("due_at") or 0) <= now and not data.get("triggered_at"):
                said.append(f"revisit dropped topic={topic[-8:]}: the owner moved on past its time")
                return None  # Its time passed and the owner has been through the topic himself since: nothing is left to wake.
            if through and data.get("check"):
                return {**data, "owner_at": ended_at(record)}  # Its check runs on (it waits on something outside).
            return data or None  # An owner's turn that asked for none: the revisit set before stays (its time is to come).
        said.append(f"revisit ended topic={topic[-8:]} status={status} round={round_ - 1}"
                    + (" (the last one in a row)" if want is not None else ""))
        return None
    records.change(state, topic, edit)
    for line in said:
        log(line)
    if quiet:
        keep_seen(state, topic, chat, record)


def keep_seen(state, topic, chat, record) -> None:
    """A quiet revisit turn's result read as seen when the topic's result before it was: the 看板 does not call it 有结果没看."""
    end = ended_at(record)
    before = max((ended_at(other) for other in topic_job_records(state, topic, chat_id=chat)
                  if other.get("job_id") != record.get("job_id") and other.get("status") in ENDED and not unrun(other)
                  and ended_at(other) <= end), default=0.0)
    if read_seen(state).get(topic, 0.0) >= before:
        record_reads(state, {topic: end})


def silent(delivery) -> bool:
    """Whether the reply of the turn ``delivery`` (app/turns/turn_delivery.py TurnDelivery) is kept, not sent: a revisit turn
    (or its automatic retry), done with its saved reply, that found nothing new and asks for the next look within MAX_ROUND.
    Never raises."""
    job, turn = delivery.job, delivery.turn
    try:
        if not records.enabled():
            return False
        if turn.status != "done" or getattr(turn, "verified_delivery", None) is None \
                or getattr(turn.verified_outcome, "status", "") != "completed":
            return False
        state = Path(delivery.ctx.state_dir)
        message_id = str(job_field(job, "message_id") or "")
        job_source = turn_source.of(job)
        fallback = {"message_id": message_id, **({turn_source.FIELD: job_source} if job_source is not None else {})}
        record = find_job_record(state, job_key(message_id, job_field(job, "job_id"))) or fallback
        message, settled, _ = lineage(state, record)
        if not _is_revisit_turn({"message_id": message, turn_source.FIELD: turn_source.of(settled)}):
            return False
        checkpoint = read_checkpoint(Path(job.checkpoint_path)) if job.checkpoint_path else {}
        current = records.read(delivery.ctx.state_dir, job.topic_id)
        if current.get("message") != message:
            return False
        return (records.unchanged(checkpoint) and records.wanted(checkpoint) is not None
                and int(current.get("round") or 0) + 1 <= records.MAX_ROUND)
    except Exception as exc:  # noqa: BLE001 - the reply goes out as any turn's does
        delivery.runtime.log(f"revisit reply not held back job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


def quiet_turn(state_dir, record) -> bool:
    """Whether the ended turn of job ``record`` is a look ``silent`` kept back: a revisit turn (or its automatic retry),
    done, that found nothing new (``"unchanged": true``) and asked for the next look within MAX_ROUND. Read from its
    record and checkpoint, before or after ``settle`` set the next look. Never raises."""
    try:
        if not records.enabled() or record.get("status") != "done":
            return False
        message, settled, waiting = lineage(Path(state_dir), record)
        if waiting or not _is_revisit_turn({"message_id": message, turn_source.FIELD: turn_source.of(settled)}) or settled.get("status") != "done":
            return False
        path = str(settled.get("checkpoint_path") or "")
        checkpoint = read_checkpoint(Path(path)) if path else {}
        if not records.unchanged(checkpoint) or records.wanted(checkpoint) is None:
            return False
        current = records.read(state_dir, str(settled.get("topic_id") or ""))
        if current.get("message") == message:
            return int(current.get("round") or 0) + 1 <= records.MAX_ROUND
        return current.get("set_by") == job_key(message, settled.get("job_id"))  # Settled: the next look is the one it set.
    except Exception:  # noqa: BLE001 - told as any turn's end is
        return False


def board_rows(state_dir, chat_id, clock) -> list:
    """The 看板's rows (cards/board.py revisit_blocks): each revisit of ``chat_id``, the soonest first, as {topic, label,
    title, at (``clock`` of its due time), look, set_at, fired, round}; [] with the switch off. ``round``: which look in a row
    it is (core/revisits.py, the one coming or under way; 0 for a record from before it was kept)."""
    if not records.enabled():
        return []
    rows = []
    for record in records.records(state_dir):
        if record.get("chat_id") != chat_id or not may_revisit(state_dir, record["topic_id"], chat_id):
            continue
        label, title = label_title(state_dir, record["topic_id"], "（话题未知）")
        rows.append({"topic": record["topic_id"], "label": label, "title": title, "at": clock(float(record["due_at"])),
                     "look": records.shown_look(record), "set_at": record.get("set_at"),
                     "fired": record.get("state") == records.FIRED, "round": int(record.get("round") or 0)})
    return rows


def check_env(ctx, data, topic) -> tuple:
    """(the environment of a check run for ``topic``, its home): what the topic's own commands get (core/process_env.py
    child_process_env, core/home.py env: ``COVEY_HOME``, ``COVEY_TOPIC``, ``COVEY_STATE``, ``<数据根>/bin`` first on ``PATH``),
    so a command that worked in its turn works here. ``data`` is its topic.json ({} for the butler's: the deployment's home)."""
    home = homes.started_in(data) or homes.pinned(data) or str(homes.service(ctx))
    env = child_process_env(Path(home))
    first = str(homes.bin_dir())
    rest = [part for part in env.get("PATH", "").split(os.pathsep) if part and part != first]
    env.update({"COVEY_HOME": home, "COVEY_TOPIC": str(topic), "COVEY_STATE": str(ctx.state_dir),
                "PATH": os.pathsep.join([first, *rest])})
    return env, home


def wake_text(record) -> str:
    """What the revisit turn of ``record`` is told: WAKE at its time; with a check, what it found (WAKE_MET, WAKE_ERROR) or,
    at the time asked for, that it was not met (FALLBACK); with a ``note``, that the check asked for was not taken; with
    ``owner_at``, when the owner was through the topic since it was set."""
    look = record.get("look") or "上一轮说要回来看的事"
    check, hit = record.get("check") or {}, record.get("hit") or {}
    command = checks.shown(check.get("run"), 200) if check.get("run") else ""
    if command and hit.get("why") == checks.MET:
        text = WAKE_MET.format(look=look, command=command, said=hit.get("said") or "（没有输出）")
    elif command and hit.get("why") == checks.ERROR:
        text = WAKE_ERROR.format(look=look, command=command, said=hit.get("said") or "（没有说明）")
    else:
        text = WAKE.format(look=look)
        last = check.get("last") or {}
        if command and int(check.get("runs") or 0) and last.get("at"):
            text += FALLBACK.format(runs=int(check["runs"]), at=schedules.when(float(last["at"])), said=last.get("said") or "—")
        elif record.get("note"):
            text += NOTE.format(note=record["note"])
    owner_at = record.get("owner_at")
    if command and isinstance(owner_at, (int, float)) and owner_at > float(record.get("set_at") or 0):
        text += OWNER_AT.format(at=schedules.when(float(owner_at)))
    return text


def trigger_now(state_dir, topic_id, set_at, *, now=None, revisits=None) -> bool:
    """Pull a matching PENDING revisit forward to ``now`` (guarded by ``set_at``) and wake the revisits thread if given."""
    if not records.trigger_now(state_dir, topic_id, set_at, now=now):
        return False
    wake = getattr(revisits, "wake", None)
    if callable(wake):
        wake()
    return True


class Revisits:
    """The feature object (app/unified.py PARTS ``revisits``): its thread, none with the switch off. ``topics``:
    app/topics.py Topics (the Harness apps by name). 条件回看's checks run on ``executor`` (WORKERS threads, made when the
    first is due), each at most once at a time (``in_flight``: its process once started, for ``close``)."""
    name = "revisits"

    def __init__(self, runtime, topics) -> None:
        self.runtime, self.topics = runtime, topics
        self.lock, self.in_flight, self.executor, self.closed = threading.Lock(), {}, None, False
        self._wake = threading.Event()

    def wake(self) -> None:
        """Wake the revisits loop immediately (e.g. after ``trigger_now`` pulls a record's due_at forward)."""
        self._wake.set()

    def trigger_now(self, state_dir, topic_id, set_at, now=None) -> bool:
        """Pull a matching PENDING revisit forward to ``now`` and wake this loop to check it immediately."""
        return trigger_now(state_dir, topic_id, set_at, now=now, revisits=self)

    def threads(self):
        return ((self.name, self.run),) if records.enabled() else ()

    def run(self, ctx) -> None:
        if self.runtime.shutdown.wait(START_WAIT):
            return
        while not self.runtime.shutdown.is_set():
            self._wake.clear()
            try:
                self.tick(ctx)
            except Exception as exc:  # noqa: BLE001
                self.runtime.log(f"{self.name} step {self.tick.__module__}.{self.tick.__name__} failed: {type(exc).__name__}")
            if self.runtime.shutdown.is_set():
                break
            deadline = time.monotonic() + TICK
            while not self.runtime.shutdown.is_set() and not self._wake.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._wake.wait(min(remaining, 1.0))

    def tick(self, ctx, now=None) -> None:
        """One look at every revisit."""
        if not records.enabled():
            return
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        for record in records.records(state):
            try:
                if not may_revisit(state, str(record.get("topic_id") or ""), str(record.get("chat_id") or "")):
                    purge(state, record, self.runtime.log)  # A project's topic now: nothing is queued for it.
                    continue
                if self.watch(ctx, state, record, now):
                    record = records.read(state, record["topic_id"]) or record  # A check run at once may have been met.
                    if not record:
                        continue
                self.look(state, record, now)
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                self.runtime.log(f"revisit failed topic={str(record.get('topic_id'))[-8:]}: {type(exc).__name__}")

    def look(self, state, record, now) -> None:
        topic, chat = record["topic_id"], str(record.get("chat_id") or "")
        if record.get("state") == records.FIRED:
            job = find_job_record(state, str(record.get("message") or ""))
            if job is None and now - float(record.get("fired_at") or 0) > LOST:
                self.again(state, record, now)  # Marked, never queued (the Bridge stopped in between).
            elif job is not None and job.get("status") in ENDED:
                settle(self.runtime.log, state, job)  # Ended while no Bridge saw its runner go.
            return
        if float(record.get("due_at") or 0) > now or self.busy(state, topic, chat):
            return
        stopped = stopped_by_owner(topic_job_records(state, topic, chat_id=chat))
        if stopped is not None and ended_at(stopped) >= float(record.get("set_at") or 0):
            drop(state, topic, "the owner stopped the topic", self.runtime.log, set_at=record.get("set_at"))
            return  # Its turn ended while no Bridge saw it (``settle`` drops it then): the owner's stop holds all the same.
        self.fire(state, record, now)

    # -- 条件回看 -------------------------------------------------------------------------------------------------------------

    def pool(self):
        with self.lock:
            if self.executor is None:
                self.executor = ThreadPoolExecutor(max_workers=checks.WORKERS, thread_name_prefix="revisit-check")
            return self.executor

    def watch(self, ctx, state, record, now) -> bool:
        """The record's check handed to the pool when its time has come (``watching``, its ``next_at``) and it is not
        running already: whether it was."""
        if self.closed or not checks.enabled() or not records.watching(record):
            return False
        if float(record["check"].get("next_at") or 0) > now:
            return False
        key = (record["topic_id"], record.get("set_at"))
        with self.lock:
            if key in self.in_flight:
                return False
            self.in_flight[key] = None
        try:
            self.pool().submit(self.check_one, ctx, state, record, key, now)
        except RuntimeError:  # The pool is shut down: the Bridge stops.
            with self.lock:
                self.in_flight.pop(key, None)
            return False
        return True

    def check_one(self, ctx, state, record, key, now) -> None:
        """One run of the record's check, and what it found written (``found``). Never raises."""
        topic, chat = record["topic_id"], str(record.get("chat_id") or "")
        try:
            if not owner_chat(state):
                return  # Not known this moment (owner-chat.json unreadable): the next tick tries again.
            refused = checks_allowed(state, topic, chat)
            if refused == UNREAD:
                return
            if refused:
                self.refuse(state, record, refused)
                return
            data = load_topic(state, topic)
            check = record["check"]
            env, home = self.check_env(ctx, data, topic)
            cwd = check.get("cwd") or home
            result = checks.run(check["run"], cwd=cwd, env={**env, "PWD": cwd},
                                started=lambda process: self.started(key, process))
            if not self.closed:  # Stopped by the Bridge's stop: not the check's error.
                self.found(state, record, result, now)
        except Exception as exc:  # noqa: BLE001 - the next tick tries again
            self.runtime.log(f"revisit check failed topic={topic[-8:]}: {type(exc).__name__}")
        finally:
            with self.lock:
                self.in_flight.pop(key, None)

    def started(self, key, process) -> None:
        with self.lock:
            if key in self.in_flight:
                self.in_flight[key] = process
        if self.closed:
            stop_group(process, grace=1)

    check_env = staticmethod(lambda ctx, data, topic: check_env(ctx, data, topic))

    def found(self, state, record, result, now) -> None:
        """A run's ``result`` written to the record it was of (the same ``set_at``, still watched): met, or given up after
        errors, it gets ``hit`` and is due now."""
        said = []

        def edit(data):
            if not data or data.get("set_at") != record.get("set_at") or not records.watching(data):
                return data or None  # Replaced, cancelled or fired meanwhile.
            check, found, words = checks.judge(data["check"], result, now)
            data = {**data, "check": check}
            if found in (checks.MET, checks.ERROR):
                data["hit"] = {"at": now, "why": found, "said": words}
                data["due_at"] = min(float(data.get("due_at") or now), now)
                said.append(f"revisit check {found} topic={record['topic_id'][-8:]} runs={check['runs']}")
            return data
        records.change(state, record["topic_id"], edit)
        for line in said:
            self.runtime.log(line)

    def refuse(self, state, record, why) -> None:
        """The record's check taken away (the topic may not have one now: ``checks_allowed``): it is looked at by time."""
        def edit(data):
            if not data or data.get("set_at") != record.get("set_at") or not records.watching(data):
                return data or None
            data = {key: value for key, value in data.items() if key != "check"}
            return {**data, "note": why}
        records.change(state, record["topic_id"], edit)
        self.runtime.log(f"revisit check refused topic={record['topic_id'][-8:]}: {why}")

    def close(self) -> None:
        """The Bridge stops (app/unified.py stop_children): no check starts, and the ones running are stopped (not written)."""
        with self.lock:
            self.closed = True
            running = [process for process in self.in_flight.values() if process is not None]
            executor = self.executor
        for process in running:
            stop_group(process, grace=1)
        if executor is not None:
            executor.shutdown(wait=False, cancel_futures=True)

    def busy(self, state, topic, chat) -> bool:
        """Whether the topic has a turn queued, running or waiting (aligned with ``core/waiting.py`` ``waiting_on``)."""
        if self.runtime.jobs.open_in_topic(topic, chat):
            return True
        jobs = topic_job_records(state, topic, chat_id=chat)
        qstore = directory_store(Path(state) / "questions")
        rows = qstore.query(topic_id=topic, chat_id=chat) if chat else qstore.query(topic_id=topic)
        questions = [row for _, row in rows]
        form = (launch_form(state, topic, chat) or None) if chat else None
        # Evaluate non-revisit activity only: this call decides whether the armed revisit itself may fire.
        wait = waiting.waiting_on(jobs, questions, launch_form=form, has_revisit=False)
        return not wait.idle or wait.blocks_queue

    def again(self, state, record, now) -> None:
        set_at = record.get("set_at")
        records.change(state, record["topic_id"], lambda data: {**data, "state": records.PENDING, "due_at": now}
                       if data.get("set_at") == set_at else data or None)

    def fire(self, state, record, now) -> None:
        """The revisit turn queued: marked FIRED with its message id first, then queued outside the lock."""
        set_at, mine = record.get("set_at"), []

        def mark(data):
            if data.get("set_at") != set_at or data.get("state") != records.PENDING:
                return data or None  # Replaced or cancelled meanwhile.
            if int(data.get("tries") or 0) >= MAX_TRIES:
                mine.append(None)
                return None  # Its topic cannot take a turn (its Harness is gone): the watch ends.
            data = {**data, "state": records.FIRED, "fired_at": now, "tries": int(data.get("tries") or 0) + 1}
            data["message"] = records.message_id(data)
            mine.append(data)
            return data
        records.change(state, record["topic_id"], mark)
        if mine == [None]:
            self.runtime.log(f"revisit dropped topic={record['topic_id'][-8:]}: not queued {MAX_TRIES} times")
        if not mine or mine == [None]:
            return
        marked = mine[0]
        if self.enqueue(state, marked):
            self.runtime.log(f"revisit queued topic={marked['topic_id'][-8:]} message={marked['message']}")
            return
        self.runtime.log(f"revisit not queued topic={marked['topic_id'][-8:]} message={marked['message']}")
        records.change(state, marked["topic_id"], lambda data: {**data, "state": records.PENDING, "due_at": now + RETRY}
                       if data.get("message") == marked["message"] else data or None)

    def enqueue(self, state, record) -> bool:
        """The revisit turn queued as a message of its topic (an alias makes the message the topic's)."""
        topic, chat, message = record["topic_id"], str(record.get("chat_id") or ""), record["message"]
        try:
            data = load_topic(state, topic)
        except (OSError, ValueError):
            return False
        app = self.topics.apps.get(data.get("harness_id") or "")
        if app is None:
            return False
        remember_topic_message(state, topic, chat, message)
        ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if ctx.topic_id != topic:
            return False
        text = wake_text(record)
        if int(record.get("round") or 0) >= records.MAX_ROUND:
            text += LAST.format(n=records.MAX_ROUND)  # Its own revisit would make one past MAX_ROUND (``settle``).
        source = turn_source.make(
            turn_source.BRIDGE_WAKE,
            asserted_by=turn_source.PARTY_BRIDGE,
            origin={"chat": chat, "topic": topic},
        )
        if app.submission.precheck(ctx, chat, message):
            return False  # Refused by the topic's model settings, said in its thread: no history line left behind.
        append_history(ctx.history_path, "user", text, {"message_id": message})
        return app.submission.enqueue_chat_job(
            ctx, text, chat, message, prompt_content=text, source=source,
        ) is not None


# -- 写了回看却不结束 (the module's last item) ------------------------------------------------------------------------------

LINGER = 600  # Seconds a turn may run on after its checkpoint first asked for a revisit before it is reminded, once.
LINGER_LOOK = 30  # Seconds between two readings of the checkpoint for it.
LINGER_TEXT = ("[Bridge 提醒] 你已经在检查点登记了到点回来看（这一轮结束后 {minutes} 分钟回来看：{look}），"
               "可写下它以后这一轮又跑了 {ran} 分钟还没结束。回看从这一轮结束才开始计时，在这一轮里守着、反复查只会白占着执行名额。"
               "该做的已经做完、剩下的只是等，就现在交代现状（做到哪、在等什么、几点回来看）然后结束这一轮，到点 Bridge 会再叫醒你；"
               "还有正事没做完的，做完就结束。")
LINGER_NOTE = "检查点已约到点回来看，这一轮又跑了 {ran} 分钟没结束：已提醒它交代现状后结束这一轮"


def linger(ctx, job, interaction, log):
    """A ``Linger`` for ``job``'s turn (``interaction``: its Harness's app/clicks/interaction.py Interaction, its ``steering`` and
    ``structured_harness_event``) when its ``revisit`` would be set: the switch on, a topic that may ask for one
    (``may_revisit``), a turn that delivers its own result (not a 协作 ask), on a Harness that takes the Bridge's words
    mid-turn; None otherwise. Never raises."""
    try:
        if interaction is None or not records.enabled():
            return None
        topic = str(job_field(job, "topic_id") or getattr(ctx, "topic_id", "") or "")
        if not may_revisit(ctx.state_dir, topic, str(job_field(job, "chat_id") or "")):
            return None
        if not turn_source.behavior(job).own_delivery:
            return None
        if not gates.allows(backend_capabilities(getattr(interaction.harness, "backend", None), ctx), gates.STEER, ctx):
            return None
        return Linger(ctx, job, interaction, log)
    except Exception as exc:  # noqa: BLE001 - the turn runs as before, unreminded
        log(f"revisit linger check off job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return None


class Linger:
    """写了回看却不结束 for one running turn: ``check`` at each tick of its task monitor (core/longtask.py ``watch``, with
    the monitor's lock held: the reminder goes out on a thread of its own, ``remind``). The checkpoint is read at most
    every LINGER_LOOK seconds; the reminder goes once a turn, sent or not."""

    def __init__(self, ctx, job, interaction, log, clock=time.time) -> None:
        self.ctx, self.job, self.interaction, self.log, self.clock = ctx, job, interaction, log, clock
        self.since, self.next_look, self.done = None, 0.0, False

    def check(self, facts) -> None:
        if self.done:
            return
        now = self.clock()
        if now < self.next_look:
            return
        self.next_look = now + LINGER_LOOK
        if facts.waiting or facts.alive is False:
            return  # It waits for the owner's answer, or its process has ended: no word goes in.
        path = str(getattr(self.job, "checkpoint_path", "") or "")
        checkpoint = read_checkpoint(Path(path)) if path else {}
        want = records.wanted(checkpoint)
        if want is None or checkpoint.get("requires_user") is True:
            self.since = None  # Taken back, or a question for the owner (that turn sets no revisit): counted afresh.
            return
        if self.since is None:
            self.since = now
            return
        if now - self.since < LINGER:
            return
        self.done = True
        ran = max(1, int((now - self.since) // 60))
        text = LINGER_TEXT.format(minutes=f"{want['minutes']:g}", look=want["look"] or "上一轮说要看的事", ran=ran)
        background.start(background.CARD_UPDATES, self.remind, text, ran)

    def remind(self, text, ran) -> None:
        """The reminder into the running turn as the Bridge's own words (never the owner's, never a turn of its own), and a
        line of the Bridge's in its 执行过程. Never raises."""
        job = self.job
        try:
            self.interaction.steering.deliver_steer(self.ctx, job, text, "linger_" + job_key(job.message_id, job.job_id),
                                                    record_history=False, internal=True)
        except (SteerRefused, SteerUncertain) as exc:
            self.log(f"revisit linger reminder not sent job=#{job.job_id}: {type(exc).__name__}")
            return
        except Exception as exc:  # noqa: BLE001 - off the monitor's thread: logged, never raised
            self.log(f"revisit linger reminder failed job=#{job.job_id}: {type(exc).__name__}")
            return
        self.log(f"revisit linger reminder sent job=#{job.job_id} after={ran}m")
        if getattr(job, "tool_trace", None) is None:
            return
        at = time.strftime("%H:%M")
        try:
            self.interaction.structured_harness_event(self.ctx, job, "progress_note", {
                "id": f"revisit-linger-{job.job_id}", "title": BRIDGE_NOTE,
                "text": f"机器人 {at}：" + LINGER_NOTE.format(ran=ran)}, None, from_backend=False)
        except Exception as exc:  # noqa: BLE001 - the reminder went; only the card line failed
            self.log(f"revisit linger note not shown job=#{job.job_id}: {type(exc).__name__}")
