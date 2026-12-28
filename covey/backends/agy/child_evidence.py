"""Antigravity 子会话的派发关系、命令回执和终态证据。"""
from __future__ import annotations

import contextlib
import re
import sqlite3
from pathlib import Path

UUID = re.compile(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", re.I)
ENVELOPE = re.compile(r"\[Message\]\s+(?:timestamp=\S+\s+)?sender=(" + UUID.pattern + r")(?=\s|$)", re.I)
COMMAND = re.compile(r'^Task id ["\']?([\w.-]{1,128})["\']? (?:finished with result|completed|failed|exited)\b', re.I)
LIMIT = 262144


@contextlib.contextmanager
def reader(directory, sid):
    path = Path(directory) / f"{sid}.db"
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.05)) as db:
        yield db


def aliases(directory, sid):
    """The stream may call the root by its trajectory ID instead of its cascade ID."""
    if not directory or not UUID.fullmatch(sid or ""):
        return set()
    try:
        with reader(directory, sid) as db:
            return {str(value).lower() for row in db.execute(
                "SELECT trajectory_id,cascade_id FROM trajectory_meta LIMIT 8") for value in row if value}
    except (sqlite3.Error, OSError, ValueError):
        return set()


def envelope(payload):
    text = bytes(payload[:LIMIT]).decode("utf-8", "replace")
    match = ENVELOPE.search(text)
    if not match or "content=" in text[:match.start()]:
        return None, ""
    tail = text[match.end():].lstrip()
    # Older native rows put the JSON body immediately after sender.
    content = (tail if tail.startswith("{") else tail.partition("content=")[2]).split("\x00", 1)[0].strip()
    return match[1].lower(), content


def linked(directory, sid, parents):
    """Only a native initial dispatch from this parent can substitute for a missed invoke."""
    if not directory or not UUID.fullmatch(sid):
        return False
    try:
        with reader(directory, sid) as db:
            row = db.execute("SELECT step_payload FROM steps WHERE idx=0 AND step_type=101").fetchone()
            if row and isinstance(row[0], bytes):
                sender, _ = envelope(row[0])
                return sender in parents and b'"Prompt"' in row[0] and b'"TypeName"' in row[0]
    except (sqlite3.Error, OSError, ValueError):
        pass
    return False


def failure(payload):
    if re.search(rb"RESOURCE_EXHAUSTED|ResourceExhausted|HTTP 429\b", payload, re.I):
        return "rate_limited"
    return "native_error"


def reconcile(directory, root, pending, first_index):
    """Read bounded native evidence only. Never infer delivery from parent success or a model draft."""
    if not directory or not UUID.fullmatch(root or ""):
        return {}, {}
    messages, errors = {}, {}
    try:
        with reader(directory, root) as db:
            for idx, payload in db.execute(
                    "SELECT idx,substr(step_payload,1,?) FROM steps WHERE step_type=101 AND idx>=? "
                    "ORDER BY idx DESC LIMIT 128", (LIMIT, first_index)):
                if not isinstance(payload, bytes):
                    continue
                sender, text = envelope(payload)
                if sender in pending and idx >= pending[sender] and not COMMAND.match(text):
                    messages.setdefault(sender, idx)
    except (sqlite3.Error, OSError, ValueError):
        pass
    for sid in pending:
        if not UUID.fullmatch(sid):
            continue
        try:
            with reader(directory, sid) as db:
                row = db.execute("SELECT step_type,substr(step_payload,1,?) FROM steps ORDER BY idx DESC LIMIT 1",
                                 (LIMIT,)).fetchone()
                if row and row[0] == 17:
                    errors[sid] = failure(row[1] or b"")
        except (sqlite3.Error, OSError, ValueError):
            continue
    return messages, errors
