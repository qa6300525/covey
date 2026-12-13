"""What an Antigravity (agy) conversation did, read from its local database for a 协作 ask (app/collab_channel.py): agy has
no fork of a conversation, so a consult of a topic on it starts a new one from the topic's record and this digest.

agy keeps each conversation in one SQLite file (``conversations/<id>.db``, WAL mode), one row of table ``steps`` a step
(``idx`` its order, ``step_type`` its kind) whose ``step_payload`` is a protobuf message of its own. No schema is
published: the payload is walked by wire type alone and its text fields taken as they come (``texts``), as
backends/agy/bridge.py ``tool_summary`` reads a call's JSON there. The kinds seen on agy 1.5.21 (``KINDS``): 14 the
message the turn was given, 15 the model's answer and next calls, 132 a tool call with its result, 101 a note agy or a
hook put in; any other is a step.

Read only (``mode=ro``), all rows in one short transaction that waits ``WAIT`` seconds for a lock at most, the connection
closed before anything else: a reader of a WAL database never holds up agy's writes (measured 12-02 on agy 1.5.21: 20
reads beside a turn writing its conversation, none refused, the turn went on; 3029 steps, 30.5 MB read in 0.05 s). The
step a running turn is writing may be cut short; the digest says when it was read. ``digest`` gives the messages of the
whole conversation and its latest steps, newest last, within ``limit`` characters; '' for anything it cannot read (the
consult then has the topic's record alone). Standard library only.
"""
from __future__ import annotations

import contextlib
import re
import sqlite3
import time
from pathlib import Path

WAIT = 0.2  # Seconds a read waits for agy's lock before it gives up.
LIMIT = 24000  # Characters of a digest by default.
INPUT, ANSWER, TOOL, NOTE = 14, 15, 132, 101
KINDS = {INPUT: "收到", ANSWER: "回复", TOOL: "工具", NOTE: "说明"}
INPUT_CHARS, STEP_CHARS = 600, 360  # Of one step's text in the digest.
INPUTS_SHARE = 0.3  # Of the digest at most for the earlier messages (the latest steps take the rest).
MIN_TEXT = 8  # Shorter text fields are ids and flags.
DEPTH = 12
# Ids, links and rule patterns agy keeps beside the words: a UUID (a task's too), a call id, a number, a file link, a hex
# or base64 id, a permission pattern such as read_url(*).
SKIP = re.compile(r"^(?:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}(?:/\S*)?|call_\w+|\d+|file://\S+|"
                  r"(?=[A-Za-z_-]*\d)[A-Za-z0-9_-]{16,40}|\w+\(\*\))$", re.I)


def _varint(data: bytes, at: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        byte = data[at]
        at += 1
        value |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return value, at


def _text(chunk: bytes) -> str | None:
    """``chunk`` as text when it reads as UTF-8 with no control characters but line breaks and tabs, else None."""
    try:
        text = chunk.decode("utf-8")
    except UnicodeDecodeError:
        return None
    return text if text and not any(ord(c) < 32 and c not in "\n\r\t" for c in text) else None


def _walk(data: bytes, found: list, depth: int) -> bool:
    """Append the text fields of the protobuf message ``data`` to ``found``, in order; False when ``data`` is not one."""
    at = 0
    try:
        while at < len(data):
            key, at = _varint(data, at)
            wire = key & 7
            if wire == 0:
                _, at = _varint(data, at)
            elif wire == 1:
                at += 8
            elif wire == 5:
                at += 4
            elif wire == 2:
                size, at = _varint(data, at)
                chunk = data[at:at + size]
                if len(chunk) != size:
                    return False
                at += size
                inner = []
                if depth < DEPTH and size > 1 and _walk(chunk, inner, depth + 1) and inner:
                    found.extend(inner)
                else:
                    text = _text(chunk)
                    if text is not None:
                        found.append(text)
            else:
                return False
        return at == len(data)
    except IndexError:
        return False


def texts(payload) -> list[str]:
    """The text of one step's payload worth reading: its text fields in order, ids and repeats left out, each on one
    line."""
    found: list[str] = []
    if isinstance(payload, (bytes, bytearray, memoryview)):
        _walk(bytes(payload), found, 0)
    kept, seen = [], set()
    for text in found:
        line = " ".join(text.split())
        if len(line) < MIN_TEXT or SKIP.match(line) or line in seen:
            continue
        seen.add(line)
        kept.append(line)
    return kept


def steps(path, *, wait=WAIT) -> list[tuple[int, int, list[str]]]:
    """Every step of the conversation database ``path`` as (idx, step_type, texts), in order; [] when it cannot be read
    (missing, locked past ``wait``, not agy's)."""
    try:
        if not Path(path).is_file():
            return []
        with contextlib.closing(sqlite3.connect(Path(path).absolute().as_uri() + "?mode=ro", uri=True, timeout=wait)) as db:
            rows = db.execute("SELECT idx, step_type, step_payload FROM steps ORDER BY idx").fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return []
    return [(int(idx or 0), int(kind or 0), texts(payload)) for idx, kind, payload in rows]


def _line(idx: int, kind: int, found: list[str], chars: int) -> str:
    body = " ‖ ".join(found)
    if len(body) > chars:
        body = body[:chars - 1] + "…"
    return f"[{idx}] {KINDS.get(kind, '步骤')}：{body}"


def digest(path, limit=LIMIT, *, now=None) -> str:
    """The conversation at ``path`` as a consult reads it: a head line, the messages it was given before its latest
    steps (the newest that fit ``INPUTS_SHARE`` of ``limit``), then its latest steps (as many as fit), each cut; ''
    when there is nothing to read."""
    rows = [row for row in steps(path) if row[2]]
    if not rows:
        return ""
    at = time.strftime("%m-%d %H:%M", time.localtime(time.time() if now is None else now))
    head = f"原会话的轨迹（共 {rows[-1][0] + 1} 步，{at} 只读读出；每步只摘文字，长的截断）"
    room = max(0, int(limit) - len(head))
    latest, used, first = [], 0, 0
    for idx, kind, found in reversed(rows):
        line = _line(idx, kind, found, INPUT_CHARS if kind == INPUT else STEP_CHARS)
        if used + len(line) + 1 > room * (1 - INPUTS_SHARE) and latest:
            break
        latest.append(line)
        used, first = used + len(line) + 1, idx
    earlier, spent = [], 0
    for idx, kind, found in reversed([row for row in rows if row[1] == INPUT and row[0] < first]):
        line = _line(idx, kind, found, INPUT_CHARS // 2)
        if used + spent + len(line) + 1 > room:
            break
        earlier.append(line)
        spent += len(line) + 1
    parts = [head]
    if earlier:
        parts += ["更早收到的消息：", *reversed(earlier), "最近的步骤："]
    return "\n".join([*parts, *reversed(latest)])
