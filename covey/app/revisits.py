"""到点回来看 at the Bridge (COVEY_REVISIT=1, docs/usage.md 到点回来看): a topic that waits on something outside (a
training, CI, a deploy) ends its turn with ``revisit`` in its checkpoint, and the Bridge queues one turn of that topic
when the time comes, instead of a turn that polls for minutes holding a slot. The record is core/revisits.py's. Off: no rule line, no
thread, no record, nothing read.

- Asked for (``after_runner``, the Bridge once a turn's runner is gone, from app/butler_relay.py after_runner; rule 8 keeps
  a task process to its own card and record): a turn that ended done with ``revisit`` ({minutes, look}) in its checkpoint
  sets its topic's record, replacing the one before (one at a time a topic). An ordinary topic's only: not the butler's
  family, not a project's, not a 代答 topic (``REVISIT_RULE`` is in no other turn's message, app/runs.py).
- Queued (the ``revisits`` thread, every TICK seconds): a PENDING record past its ``due_at`` whose topic has nothing
  queued, running or waiting for the owner is marked FIRED with its turn's message id first, then the turn is queued as
  a message of the topic (``enqueue_chat_job``, as app/project_loop.py wakes a lead; ``WAKE`` is its text). One that
  could not be queued is PENDING again RETRY seconds later. A FIRED record whose turn has no job record LOST seconds on
  is queued again under the next try; one whose turn ended without ``after_runner`` seeing it (the Bridge was down) is
  settled by the thread the same way. The records are on disk: a restart goes on where it was.
- The revisit turn ended (``after_runner``): its own ``revisit`` sets the next one (``round`` one more, at most
  core/revisits.py MAX_ROUND in a row), else the record goes; a turn that did not end done ends the watch, unless
  an automatic retry (app/auto_retry.py: a rate limit, a server fault) is scheduled for it: the watch waits for that
  retry and goes on with its end (``lineage``), a retry that is cancelled or runs out ends it as before. A finished
  execution waiting for the owner's answer ends the watch too; its question stays, a live question's turn stays.
- Quiet (``silent``, app/turn_delivery.py TurnDelivery, in the task runner): a revisit turn that found nothing new
  (``"unchanged": true``) and asks for the next look is not told: its saved reply is kept and counts as delivered (no
  answer card, no relay to the top level), its task card shows its first sentence, and the 看板 keeps the topic as seen
  when its result before was (``keep_seen``). The look that ends the watch (no next ``revisit``, or MAX_ROUND reached)
  always reports.
- Not a revisit's any more (``drop_for_project``, ``purge``): a topic that joins or becomes a project (app/project_members.py
  join_topic, app/projects.py) loses its record then, with one log line; whatever is left of an earlier one (a record the
  Bridge before this rule wrote) is removed by the thread's next look and by ``settle``, and the 看板 and the web page never
  show a record of a topic that is not ordinary (``board_rows``, app/web_collect.py later_and_drafts).
- The owner moved on (``settle``): an owner's turn that ended done and set no revisit takes the pending record of its topic
  away when its time has passed (``due_at`` <= now) and the turn ran after it was set: the owner looked at it himself and
  the wake-up would only repeat him. Before its time the record stays: what it waits for (a training, CI) is outside the
  topic, a chat about something else does not end it, and the 取消 on the 看板 and the page takes it back.
- Seen and taken back (the 看板, cards/board.py REVISIT_KIND, app/digest.py claim): each record of the chat is a row
  (``board_rows``) with 取消, the owner's only (``cancel``).
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

from covey.core import projects as project_records
from covey.core import revisits as records
from covey.core import topic_first, turn_source
from covey.core.board_read import ended_at, unrun
from covey.core.butler import is_butler_topic
from covey.core.checkpoint import read_checkpoint
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record, job_field, job_key, select_job_records, topic_job_records
from covey.core.projects import topic_project
from covey.core.statuses import ENDED, NOT_ENDED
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
        "还要接着等，就在检查点再写 revisit：{{\"minutes\":30,\"look\":\"回来看什么\"}}。")
# Put after the checkpoint file in an ordinary topic's turns (app/runs.py _revisit_note), only with the switch on.
REVISIT_RULE = ("到点回来看：要等外部的事（训练、CI、部署）出结果时，不要在这一轮里反复查：在检查点写 "
                "revisit：{\"minutes\":30,\"look\":\"回来看什么\"}（知道外部任务进度时可顺手写进 revisit.progress，如 \"34/77\" 或 {\"done\":34,\"total\":77,\"label\":\"评测\"}），"
                "回复里说几点回来看，然后结束这一轮，Bridge 到点再叫醒这个话题一次。"
                "被叫醒的那一轮没有变化就写 \"unchanged\": true（不打扰主人）。只有主人明说要定期看时，才在每次看完后再写 revisit。")


def ordinary(state_dir, topic_id, chat_id) -> bool:
    """Whether a topic is an ordinary one: not the butler's family (its leads too), not a project's, not 代答's. Who may
    ask for a revisit is ``may_revisit``."""
    if not topic_id or is_butler_topic(topic_id, chat_id) or topic_project(state_dir, topic_id) is not None:
        return False
    return not _proxy(state_dir, topic_id)


def _proxy(state_dir, topic_id) -> bool:
    """Whether the topic is a 代答 one (True also when its topic.json cannot be read: the topic may not)."""
    try:
        return bool(load_topic(Path(state_dir), topic_id).get("proxy"))
    except (OSError, ValueError):
        return True


def may_revisit(state_dir, topic_id, chat_id) -> bool:
    """Whether a topic may ask for a revisit: an ordinary one (``ordinary``); with 话题优先 on (core/topic_first.py) also
    a project's member topic, which waits on its own line (not the lead, not the butler's family, not a 代答 one)."""
    if ordinary(state_dir, topic_id, chat_id):
        return True
    if not topic_first.enabled() or not topic_id or is_butler_topic(topic_id, chat_id):
        return False
    found = topic_project(state_dir, topic_id)
    return found is not None and found.role == project_records.MEMBER and not _proxy(state_dir, topic_id)


def kept_in_project(state_dir, topic_id) -> bool:
    """Whether the topic's revisit stays now that it is a project's (``may_revisit`` with its record's chat). Never raises."""
    try:
        if not records.enabled() or not state_dir:
            return False
        found = records.read(state_dir, topic_id)
        return bool(found) and may_revisit(state_dir, topic_id, str(found.get("chat_id") or ""))
    except Exception:  # noqa: BLE001 - dropped then, as before 话题优先
        return False


def drop_for_project(state_dir, topic_id, log=None) -> bool:
    """The topic's revisit removed because it is a project's now (``ordinary`` says no): whether there was one.
    With 话题优先 on a member topic keeps it (``may_revisit``): its line waits on what it waited on before it joined."""
    if topic_first.enabled() and kept_in_project(state_dir, topic_id):
        return False
    try:
        if not records.enabled() or not state_dir or not records.read(state_dir, topic_id):
            return False
        records.change(state_dir, topic_id, lambda data: None)
    except (OSError, ValueError):  # the join does not depend on it; the thread's look removes it later
        return False
    if log is not None:
        log(f"revisit dropped topic={str(topic_id)[-8:]}: the topic joined a project")
    return True


def purge(state_dir, record, log=None) -> bool:
    """``record`` (core/revisits.py) removed when its topic may not have one any more (``may_revisit``)."""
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
    except (OSError, ValueError):  # An unreadable revisit remains available to the next sweep.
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


def execution_ended(record) -> bool:
    """A finished turn, including a delivered question; a live question has no execution_finished mark yet."""
    return record.get("status") in ENDED or (record.get("status") == "waiting_user"
        and bool((record.get("timings") or {}).get("execution_finished")))


def lineage(state, record):
    """(the message of the revisit turn ``record`` belongs to or its own, the record that settles it, whether it is
    still to come): a revisit turn that failed has an automatic retry scheduled, queued or running (app/auto_retry.py),
    and that retry's end is the turn's; ``record`` may be the turn or one of its retries. Without a revisit turn in its
    lineage, (its own message, ``record``, False)."""
    origin = record
    for _ in range(HOPS):
        before = find_job_record(state, origin["retry_of"]) if origin.get("retry_of") else None
        if before is None:
            break
        origin = before
    message = str(origin.get("message_id") or "")
    if not records.is_revisit(message):
        return str(record.get("message_id") or ""), record, False
    current = origin
    for _ in range(HOPS):
        if current.get("auto_retry_state") in ("pending", "submitting"):
            return message, current, True
        if current.get("auto_retry_state") != "queued":
            break
        found = select_job_records(state, lambda r, key=current["key"]: r.get("retry_of") == key)
        if not found or not execution_ended(found[0]):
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
    if not topic or not execution_ended(record):
        return
    if not may_revisit(state, topic, chat):
        existing = records.read(state, topic) if records.enabled() else {}
        if existing:
            purge(state, existing, log)  # Left from before the topic became a project's.
        return
    now = time.time() if now is None else now
    revisit_turn = records.is_revisit(message)
    checkpoint = read_checkpoint(Path(record["checkpoint_path"])) if record.get("checkpoint_path") else {}
    raw_revisit = checkpoint.get("revisit") if isinstance(checkpoint, dict) else None
    want = records.wanted(checkpoint, now=now) if status == "done" else None
    said, quiet = [], []

    def edit(data):
        mine = revisit_turn and data.get("message") == message
        if revisit_turn and not mine:
            return data or None  # Settled already, replaced or cancelled: not this turn's to change.
        # Replacing a pending appointment consumes no look, and cannot replenish any.
        # A fired look already spent its slot, including when another message supersedes it.
        round_ = max(1, int(data.get("round") or 0) + int(mine or data.get("state") == records.FIRED))
        if want is not None and round_ <= records.MAX_ROUND:
            said.append(f"revisit set topic={topic[-8:]} minutes={want['minutes']:g} round={round_}")
            quiet.extend([True] if mine and records.unchanged(checkpoint) else [])  # The turn ``silent`` kept back.
            return records.armed(topic, chat, want, by=job_key(message, record.get("job_id")), round_=round_, now=now)
        if status == "done" and raw_revisit is not None and want is None:
            keys = ",".join(sorted(str(k) for k in raw_revisit)) if isinstance(raw_revisit, dict) else type(raw_revisit).__name__
            said.append(f"revisit ignored topic={topic[-8:]} job=#{record.get('job_id')}: unrecognized revisit ({keys})")
        if not mine:
            if (data and status == "done" and data.get("state") == records.PENDING and not data.get("triggered_at")
                    and float(data.get("due_at") or 0) <= now
                    and ended_at(record) > float(data.get("set_at") or 0)):
                said.append(f"revisit dropped topic={topic[-8:]}: the owner moved on past its time")
                return None  # Its time passed and the owner has been through the topic himself since: nothing is left to wake.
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
    """Whether the reply of the turn ``delivery`` (app/turn_delivery.py TurnDelivery) is kept, not sent: a revisit turn,
    done with its saved reply, that found nothing new and asks for the next look within MAX_ROUND. Never raises."""
    job, turn = delivery.job, delivery.turn
    try:
        if not records.enabled() or not records.is_revisit(job_field(job, "message_id")):
            return False
        if turn.status != "done" or getattr(turn, "verified_delivery", None) is None \
                or getattr(turn.verified_outcome, "status", "") != "completed":
            return False
        checkpoint = read_checkpoint(Path(job.checkpoint_path)) if job.checkpoint_path else {}
        current = records.read(delivery.ctx.state_dir, job.topic_id)
        if current.get("message") != job.message_id:
            return False
        return (records.unchanged(checkpoint) and records.wanted(checkpoint) is not None
                and int(current.get("round") or 0) + 1 <= records.MAX_ROUND)
    except Exception as exc:  # noqa: BLE001 - the reply goes out as any turn's does
        delivery.runtime.log(f"revisit reply not held back job=#{job_field(job, 'job_id')}: {type(exc).__name__}")
        return False


def _checkpoint_state(checkpoint):
    """Compare work, not the next alarm, wording of its reminder or housekeeping timestamp."""
    state = {k: v for k, v in checkpoint.items() if k not in ("updated_at", "unchanged", "revisit")}
    revisit = checkpoint.get("revisit")
    if isinstance(revisit, dict) and revisit.get("progress") is not None:
        state["revisit_progress"] = revisit["progress"]
    return state


def quiet_turn(state_dir, record) -> bool:
    """Suppress only the lead receipt. Owner delivery and the final look still follow silent()."""
    try:
        if not records.enabled() or record.get("status") != "done":
            return False
        message, settled, waiting = lineage(state_dir, record)
        if waiting or not records.is_revisit(message) or settled.get("status") != "done":
            return False
        path = settled.get("checkpoint_path")
        checkpoint = read_checkpoint(Path(path)) if path else {}
        if checkpoint.get("requires_user") or checkpoint.get("questions") or checkpoint.get("question"):
            return False
        if records.wanted(checkpoint) is None:
            return False
        topic = str(settled.get("topic_id") or "")
        current = records.read(state_dir, topic)
        if current.get("message") == message:
            if int(current.get("round") or 0) + 1 > records.MAX_ROUND:
                return False
        elif current.get("set_by") != job_key(message, settled.get("job_id")):
            return False  # Only a new appointment already settled by this turn may stand in for it.
        if records.unchanged(checkpoint):
            return True
        if checkpoint.get("unchanged") is False:
            return False
        state = _checkpoint_state(checkpoint)
        if not state:
            return False
        previous = find_job_record(state_dir, current["set_by"]) if (
            current.get("message") == message and current.get("set_by")) else None
        if not previous:
            # A concurrent sweep may already have settled/replaced the appointment.
            previous = max((row for row in topic_job_records(state_dir, topic, readonly=True)
                            if row.get("status") == "done" and 0 < int(row.get("job_id") or 0) < int(settled["job_id"])),
                           key=lambda row: int(row["job_id"]), default={})
        if previous.get("topic_id") != topic or not previous.get("checkpoint_path"):
            return False
        before = read_checkpoint(Path(previous["checkpoint_path"]))
        return bool(before) and state == _checkpoint_state(before)
    except (OSError, KeyError, ValueError, TypeError):
        return False


def board_rows(state_dir, chat_id, clock) -> list:
    """The 看板's rows (cards/board.py revisit_blocks): each revisit of ``chat_id``, the soonest first, as {topic, label,
    title, at (``clock`` of its due time), look, set_at, fired}; [] with the switch off."""
    if not records.enabled():
        return []
    rows = []
    for record in records.records(state_dir):
        if record.get("chat_id") != chat_id or not may_revisit(state_dir, record["topic_id"], chat_id):
            continue
        label, title = label_title(state_dir, record["topic_id"], "（话题未知）")
        rows.append({"topic": record["topic_id"], "label": label, "title": title, "at": clock(float(record["due_at"])),
                     "look": str(record.get("look") or ""), "set_at": record.get("set_at"),
                     "fired": record.get("state") == records.FIRED})
    return rows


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
    app/topics.py Topics (the Harness apps by name)."""
    name = "revisits"

    def __init__(self, runtime, topics) -> None:
        self.runtime, self.topics = runtime, topics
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
                self.look(state, record, now)
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                self.runtime.log(f"revisit failed topic={str(record.get('topic_id'))[-8:]}: {type(exc).__name__}")

    def look(self, state, record, now) -> None:
        topic, chat = record["topic_id"], str(record.get("chat_id") or "")
        if record.get("state") == records.FIRED:
            job = find_job_record(state, str(record.get("message") or ""))
            if job is None and now - float(record.get("fired_at") or 0) > LOST:
                self.again(state, record, now)  # Marked, never queued (the Bridge stopped in between).
            elif job is not None and execution_ended(job):
                settle(self.runtime.log, state, job)  # Ended while no Bridge saw its runner go.
            return
        if float(record.get("due_at") or 0) > now or self.busy(state, topic, chat):
            return
        self.fire(state, record, now)

    def busy(self, state, topic, chat) -> bool:
        """Whether the topic has a turn queued, running or waiting for the owner: the revisit waits for it."""
        return bool(self.runtime.jobs.open_in_topic(topic, chat)) or any(
            job.get("status") in NOT_ENDED for job in topic_job_records(state, topic, chat_id=chat))

    def again(self, state, record, now) -> None:
        set_at = record.get("set_at")
        records.change(state, record["topic_id"], lambda data: {**data, "state": records.PENDING, "due_at": now}
                       if data.get("set_at") == set_at else data or None)

    def fire(self, state, record, now) -> None:
        """The revisit turn queued: marked FIRED with its message id first, then queued outside the lock."""
        from covey.core import run_dir
        set_at, mine = record.get("set_at"), []

        try:
            with run_dir.inflight_intent(
                state, kind="revisit", key=f"{record['topic_id']}-{set_at}",
                detail=f"revisit {str(record['topic_id'])[-8:]}",
                shutdown=getattr(self.runtime, "shutdown", None),
            ) as intent:
                if intent is None:
                    return  # Restart gate active: keep revisit PENDING for the next Bridge.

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
                try:
                    queued = self.enqueue(state, marked)
                except run_dir.RestartGateBlockedError:
                    if not intent.io_started:
                        records.change(
                            state, marked["topic_id"],
                            lambda data: {**data, "state": records.PENDING,
                                          "tries": max(0, int(data.get("tries") or 1) - 1), "due_at": now}
                            if data.get("message") == marked["message"] else data or None,
                        )
                        intent.abort()
                    else:
                        intent.mark_uncertain(reason="RestartGateBlockedError")
                        if find_job_record(state, marked["message"]) is None:
                            records.change(state, marked["topic_id"],
                                           lambda data: None if data.get("message") == marked["message"] else data or None)
                    return
                if queued:
                    self.runtime.log(f"revisit queued topic={marked['topic_id'][-8:]} message={marked['message']}")
                    return
                if intent.io_started:
                    intent.mark_uncertain(reason="not_queued_after_io")
                    records.change(state, marked["topic_id"],
                                   lambda data: None if data.get("message") == marked["message"] else data or None)
                    self.runtime.log(
                        f"revisit uncertain topic={marked['topic_id'][-8:]} message={marked['message']}: "
                        "not queued after I/O, dropped without replay"
                    )
                    return
                self.runtime.log(f"revisit not queued topic={marked['topic_id'][-8:]} message={marked['message']}")
                records.change(state, marked["topic_id"], lambda data: {**data, "state": records.PENDING, "due_at": now + RETRY}
                               if data.get("message") == marked["message"] else data or None)
                intent.abort()
        except run_dir.UncertainIntentError:
            records.change(state, record["topic_id"],
                           lambda data: None if data.get("set_at") == set_at else data or None)
            self.runtime.log(f"revisit skipped topic={record['topic_id'][-8:]}: prior attempt uncertain, never auto-replaying")
            return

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
        text = WAKE.format(look=record.get("look") or "上一轮说要回来看的事")
        append_history(ctx.history_path, "user", text, {"message_id": message})
        return app.submission.enqueue_chat_job(ctx, text, chat, message, prompt_content=text) is not None
