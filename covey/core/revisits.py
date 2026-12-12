"""到点回来看 (COVEY_REVISIT=1, docs/usage.md 到点回来看): a topic ends its turn with ``revisit`` in its checkpoint (when, and
what to look at) and the Bridge queues one turn of that topic at that time, instead of the turn polling for minutes.

The record, one per topic, ``revisits/<topic_id>.json`` (only the Bridge writes it, under the ``revisit`` lock of its
topic; no Feishu call under it): ``topic_id``, ``chat_id``, ``state`` (PENDING until its time, FIRED once its turn is
queued), ``due_at``, ``minutes``, ``look`` (what the turn is to look at), ``set_at`` and ``set_by`` (the job key of the
turn that asked for it), ``round`` (1 for one an owner's turn asked for, one more for each revisit turn that asked for
the next), ``tries`` and, once fired, ``message`` (the revisit turn's message id, ``message_id``) and ``fired_at``. A
newer request replaces the older one; the owner's 取消 on the 看板 removes it. Off, nothing reads or writes the folder.

With 条件回看 on (core/revisit_checks.py) a record may also have ``check`` (the command the Bridge runs until it is met, its
runs and baseline) or ``note`` (why the one its turn asked for was not taken), and once the check is met or gave up,
``hit`` ({at, why: met or error, said}: its ``due_at`` is then that time); ``owner_at`` is when an owner's turn of the topic
ended since it was set. Standard library and core only.
"""
from __future__ import annotations

import time
from pathlib import Path

from covey.core import file_cache
from covey.core import revisit_checks as checks
from covey.core.process_env import env_flag
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_json

SWITCH = "COVEY_REVISIT"
FOLDER = "revisits"
PREFIX = "revisit-"  # A revisit turn's message id: ``revisit-<topic id head>-<set_at>-<try>`` (``message_id``).
PENDING, FIRED = "pending", "fired"
MIN_MINUTES, MAX_MINUTES = 3, 7 * 24 * 60
# Revisit turns in a row that may ask for the next one: past it the watch ends and its reply goes out. A guard against a
# watch that never ends, not a length: 168 is a week of hourly looks or 3.5 days of half-hourly ones (24 was half a day of
# half-hourly ones, short of a training or an evaluation watched for days).
MAX_ROUND = 168
LOOK_CHARS = 200


def enabled() -> bool:
    """Whether 到点回来看 is on: COVEY_REVISIT unset or anything but 0/off/false/no (read on every call)."""
    return env_flag(SWITCH, True)


def path(state_dir, topic_id) -> Path:
    return Path(state_dir) / FOLDER / f"{topic_id}.json"


def message_id(record) -> str:
    """The message id of the turn ``record`` queues now (a lost one is queued again under the next ``tries``)."""
    return f"{PREFIX}{str(record['topic_id'])[:12]}-{int(record['set_at'])}-{int(record.get('tries') or 0)}"


def is_revisit(message) -> bool:
    """Whether a job's message id is a revisit turn's: the Bridge queued it, nobody spoke."""
    return isinstance(message, str) and message.startswith(PREFIX)


def wanted(checkpoint) -> dict | None:
    """The checkpoint's ``revisit`` as {minutes, look}: minutes a number (or its digits), kept within MIN_MINUTES and
    MAX_MINUTES; look its words on one line, at most LOOK_CHARS. None without one, or with no number of minutes. With
    条件回看 on and a ``check`` in it, also ``check``: core/revisit_checks.py parse's (a dict, or a str saying what is wrong)."""
    raw = checkpoint.get("revisit") if isinstance(checkpoint, dict) else None
    if not isinstance(raw, dict) or isinstance(raw.get("minutes"), bool):
        return None
    try:
        minutes = float(raw.get("minutes"))
    except (TypeError, ValueError):
        return None
    if minutes != minutes:  # NaN
        return None
    look = " ".join(str(raw.get("look") or "").split())[:LOOK_CHARS]
    found = {"minutes": min(max(minutes, MIN_MINUTES), MAX_MINUTES), "look": look}
    if raw.get("check") is not None and checks.enabled():
        found["check"] = checks.parse(raw["check"])
    return found


def unchanged(checkpoint) -> bool:
    """Whether a revisit turn said it found nothing new (``"unchanged": true``)."""
    return isinstance(checkpoint, dict) and checkpoint.get("unchanged") is True


def read(state_dir, topic_id) -> dict:
    record = read_object(path(state_dir, topic_id))
    return record if record.get("topic_id") == topic_id else {}


def records(state_dir) -> list:
    """Every topic's record, the soonest due first."""
    folder = Path(state_dir) / FOLDER
    try:
        names = [Path(name).stem for name in file_cache.names(folder)]  # Kept listing on the page's threads (core/file_cache.py).
    except OSError:
        return []
    found = [record for record in (read(state_dir, name) for name in names) if record]
    return sorted(found, key=lambda record: float(record.get("due_at") or 0))


def change(state_dir, topic_id, edit):
    """``edit(record)`` under the topic's lock: the record it returns is written (None removes it). What was written."""
    target = path(state_dir, topic_id)
    with resource_lock("revisit", topic_id):
        current = read(state_dir, topic_id)
        new = edit(dict(current))
        if new is None:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json(target, {"schema_version": 1, **new}, ensure_ascii=False)
        return new


def armed(topic_id, chat_id, want, *, by, round_, now=None, check=None, note="") -> dict:
    """The record of a revisit of ``topic_id`` ``want['minutes']`` from ``now``, asked for by the turn ``by``; with
    ``check`` (core/revisit_checks.py armed) the command run until then, with ``note`` why the one asked for was not taken."""
    now = time.time() if now is None else now
    record = {"topic_id": topic_id, "chat_id": chat_id, "state": PENDING, "due_at": now + want["minutes"] * 60,
              "minutes": want["minutes"], "look": want["look"], "set_at": now, "set_by": by, "round": int(round_),
              "tries": 0}
    if check:
        record["check"] = check
    if note:
        record["note"] = str(note)
    return record


def watching(record) -> bool:
    """Whether the record's check is still to be run: it has one, it is pending and neither met nor given up."""
    check = record.get("check") if isinstance(record, dict) else None
    return (isinstance(check, dict) and bool(check.get("run")) and record.get("state") == PENDING
            and not record.get("hit"))


SHOWN_LOOK = 120  # Of the look, where a check's words follow it (the page cuts a row's words at 200).


def shown_look(record) -> str:
    """The record's look as the 看板 and the page show it: with a check, what runs and how often, or what became of it;
    with a ``note``, that the check asked for was not taken."""
    look = " ".join(str(record.get("look") or "").split())
    check, hit, note = record.get("check"), record.get("hit") or {}, str(record.get("note") or "")
    if isinstance(check, dict) and check.get("run"):
        look = look[:SHOWN_LOOK]
        if hit.get("why") == checks.MET:
            tail = "条件已满足"
        elif hit.get("why") == checks.ERROR:
            tail = "条件检查出错已停"
        else:
            tail = f"条件满足就提前：每 {check.get('every')} 分钟跑 {checks.shown(check['run'], 60)}"
        return f"{look}（{tail}）" if look else tail
    if note:
        return f"{look[:SHOWN_LOOK]}（条件没生效：{note[:40]}）" if look else f"条件没生效：{note[:40]}"
    return look


def cancel(state_dir, topic_id, set_at) -> bool:
    """The owner's 取消: the revisit of ``topic_id`` asked for at ``set_at`` removed (a newer one stays); whether it was."""
    gone = []

    def edit(record):
        if record and abs(float(record.get("set_at") or 0) - float(set_at)) < 0.001:
            gone.append(True)
            return None
        return record or None
    try:
        change(state_dir, topic_id, edit)
    except (TypeError, ValueError):
        return False
    return bool(gone)


def trigger_now(state_dir, topic_id, set_at, now=None) -> bool:
    """Pull a matching PENDING revisit's ``due_at`` forward to ``now`` (guarded by ``set_at``) and mark ``triggered_at``
    so an in-flight ordinary turn finishing right after does not mistake it for an expired watch; whether it was updated."""
    now = time.time() if now is None else float(now)
    moved = []

    def edit(record):
        if (record and record.get("state") == PENDING
                and abs(float(record.get("set_at") or 0) - float(set_at)) < 0.001):
            due = float(record.get("due_at") or now)
            moved.append(True)
            return {**record, "due_at": min(due, now), "triggered_at": now}
        return record or None
    try:
        change(state_dir, topic_id, edit)
    except (TypeError, ValueError, OverflowError):
        return False
    return bool(moved)
