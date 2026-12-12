"""The record of a change of home (DESIGN 6.4): <state>/home-switch.json, one file, the latest change only.

The web page's 更改主目录 (app/launch/home_switch.py) writes it as the change moves on, and the Manager (service/manager.py
``settle_home_switch``) reads it when a Bridge of a changed home never came up. Every change of state goes through ``move``:
under <state>/home-switch.lock it reads the file again and changes it only from a state that may go there (TRANSITIONS), so
a cancel from the page, the Bridge's own steps and the Manager's restore never pass each other. Written whole (core/state.py
write_durable_json); standard library and core/state.py only (the Manager imports it).

    checked ─▶ queued ─▶ waiting ─▶ preparing ─▶ restarting ─▶ verifying ─▶ done
                 │          │           │            │             └─▶ rolled_back
                 └──────────┴─▶ cancelled | timeout | failed        └─▶ rolled_back (the Manager's) | failed

A ``checked`` record is the page's look at a path (``home_check``), kept for the home block; it goes nowhere, a ``home_set``
starts a new record over it.
"""
from __future__ import annotations

import contextlib
import json
import secrets
import time
from pathlib import Path

from covey.core.state import write_durable_json

FILE, LOCK = "home-switch.json", "home-switch.lock"
VERSION = 1
CHECKED, QUEUED, WAITING, PREPARING, RESTARTING, VERIFYING = (
    "checked", "queued", "waiting", "preparing", "restarting", "verifying")
DONE, ROLLED_BACK, CANCELLED, TIMEOUT, FAILED = "done", "rolled_back", "cancelled", "timeout", "failed"
STATES = (CHECKED, QUEUED, WAITING, PREPARING, RESTARTING, VERIFYING, DONE, ROLLED_BACK, CANCELLED, TIMEOUT, FAILED)
ACTIVE = (QUEUED, WAITING, PREPARING, RESTARTING, VERIFYING)  # A change under way: no other may start.
ENDED = (DONE, ROLLED_BACK, CANCELLED, TIMEOUT, FAILED)
TOLD = (DONE, ROLLED_BACK, FAILED, TIMEOUT)  # Ends the owner is told of in the private chat (``told``), once.
# Where each state may go. A new change (``begin``) replaces a record that is not ACTIVE.
TRANSITIONS = {
    CHECKED: (),
    QUEUED: (WAITING, CANCELLED, FAILED),
    WAITING: (PREPARING, CANCELLED, TIMEOUT, FAILED),
    PREPARING: (RESTARTING, WAITING, FAILED),  # Back to waiting: a refusal or a deploy came just before the restart.
    RESTARTING: (VERIFYING, ROLLED_BACK, FAILED),
    VERIFYING: (DONE, ROLLED_BACK, FAILED),
    **{state: () for state in ENDED},
}


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def read(state_dir) -> dict | None:
    """The record, None when there is none or it cannot be read (no lock: a reader only looks)."""
    try:
        found = json.loads(path(state_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) and found.get("state") in STATES else None


def _write(state_dir, record: dict) -> None:
    write_durable_json(path(state_dir), record)


@contextlib.contextmanager
def locked(state_dir):
    """<state>/home-switch.lock held: one change of the record at a time, across the Bridge and the Manager."""
    from covey.core.file_lock import file_lock

    Path(state_dir).mkdir(parents=True, exist_ok=True)
    with file_lock(Path(state_dir) / LOCK):  # In COVEY_LOCK_ROOT when set (docs/runtime-locks.md).
        yield


def new_id() -> str:
    return "hs-" + time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)


def begin(state_dir, record: dict, *, now=None) -> dict | None:
    """``record`` (its ``state`` CHECKED or QUEUED) written as the latest change, unless one is under way (ACTIVE): then None,
    nothing written. It gets ``v``, an ``id`` when it has none, ``at`` and ``since``."""
    now = time.time() if now is None else now
    with locked(state_dir):
        found = read(state_dir)
        if found is not None and found.get("state") in ACTIVE:
            return None
        record = {"v": VERSION, "id": record.get("id") or new_id(), "at": now, "since": now, "error": "", "waiting": [],
                  **record}
        _write(state_dir, record)
        return record


def move(state_dir, switch_id: str, state: str, *, now=None, change=None, **fields) -> dict | None:
    """The change ``switch_id`` moved to ``state`` with ``fields``: under the lock, only when it is still the latest and its
    state now may go there (TRANSITIONS); None and nothing written otherwise (cancelled meanwhile, another one since).
    ``change(record)`` (under the lock, before the write) may refuse by raising; what it returns is merged in. ``at`` is now."""
    now = time.time() if now is None else now
    with locked(state_dir):
        found = read(state_dir)
        if found is None or found.get("id") != switch_id or state not in TRANSITIONS.get(found.get("state"), ()):
            return None
        more = change(found) if change is not None else None
        found.update(fields, **(more or {}), state=state, at=now)
        _write(state_dir, found)
        return found


def note(state_dir, switch_id: str, *, states=None, **fields) -> dict | None:
    """``fields`` written into the change ``switch_id`` without moving it (``waiting``, ``tries``, ``told``), only while its
    state is one of ``states`` (any when None); None when it is not."""
    with locked(state_dir):
        found = read(state_dir)
        if found is None or found.get("id") != switch_id or (states is not None and found.get("state") not in states):
            return None
        found.update(fields)
        _write(state_dir, found)
        return found
