"""What an Antigravity (agy) conversation did, read from its local database for a 协作 ask (app/collab/collab_channel.py): agy has
no fork of a conversation, so a consult of a topic on it starts a new one from the topic's record and this digest.

agy keeps each conversation in one SQLite file (``conversations/<id>.db``, WAL mode), one row of table ``steps`` a step
(``idx`` its order, ``step_type`` its kind) whose ``step_payload`` is a protobuf message of its own. No schema is
published: the payload is walked by wire type alone and its text fields taken as they come (``texts``), as
``tool_summary`` below reads a call's JSON there. The kinds seen on agy 1.5.21 (``KINDS``): 14 the
message the turn was given, 15 the model's answer and next calls, 132 a tool call with its result, 101 a note agy or a
hook put in; any other is a step.

Read only (``mode=ro``), all rows in one short transaction that waits ``WAIT`` seconds for a lock at most, the connection
closed before anything else: a reader of a WAL database never holds up agy's writes (measured 12-02 on agy 1.5.21: 20
reads beside a turn writing its conversation, none refused, the turn went on; 3029 steps, 30.5 MB read in 0.05 s). The
step a running turn is writing may be cut short; the digest says when it was read. ``digest`` gives the messages of the
whole conversation and its latest steps, newest last, within ``limit`` characters; '' for anything it cannot read (the
consult then has the topic's record alone).

The same database tells a running turn two more things: what the model said a tool call is for (``tool_summary``, for
its line in 执行过程) and which of the Bridge's tools agy left out of its latest request (``left_out``,
backends/agy/home.py ``Homes.check``). Standard library only, besides core/harness.py's UUID_RE.
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import time
from pathlib import Path

from covey.core.harness import UUID_RE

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


# Where agy keeps a conversation under a HOME: one SQLite database each, ``<id>.db`` (``tool_summary``).
CONVERSATIONS = Path(".gemini") / "antigravity-cli" / "conversations"

SUMMARY_ROWS = 8  # Rows before a tool step's own looked at for its call: one model response may call several tools.
SUMMARY_BYTES = 262144  # Of a row's payload, read for its calls.
SUMMARY_TRIES = 64  # JSON objects tried in a row's payload.


def tool_summary(home, conversation, index, parameters):
    """What agy's model said a tool call is for, its ``toolSummary`` (the bridge rules ask for it in the owner's language,
    app/prompts.py LANGUAGE_RULE), which agy's stream-json leaves out of the call's ``parameters``: on 1.5.14 a run_command
    streams its CommandLine alone while the call carries toolSummary and WaitMsBeforeAsync (2026-11-24 T738: 1753 of 1807
    run_command calls in this machine's latest conversations had one). Read from the call as agy keeps it on this machine:
    ``<home>/.gemini/antigravity-cli/conversations/<conversation>.db``, table ``steps``, whose ``idx`` is the stream's
    step_index and whose ``step_payload`` holds the call's arguments as a JSON object; the call is the object there with a
    toolSummary whose values are the streamed ``parameters`` (none streamed: the step's own row only). Read only, with a
    short wait for agy's lock, and only to say what a step is for: None for anything it cannot read or find, a format agy
    no longer has among them, and the step keeps what it streamed."""
    if not home or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation) or type(index) is not int:
        return None
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    wanted = {str(key): value for key, value in (parameters or {}).items()} if isinstance(parameters, dict) else {}
    try:
        if not path.is_file():
            return None
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            rows = db.execute("SELECT step_payload FROM steps WHERE idx BETWEEN ? AND ? ORDER BY idx DESC",
                              (index if not wanted else index - SUMMARY_ROWS, index)).fetchall()
    except (sqlite3.Error, OSError, ValueError):
        return None
    decoder = json.JSONDecoder()
    for (payload,) in rows:
        if not isinstance(payload, (bytes, bytearray)):
            continue
        text = bytes(payload[:SUMMARY_BYTES]).decode("utf-8", "replace")
        at, tried = text.find('{"'), 0
        while at != -1 and tried < SUMMARY_TRIES:
            tried += 1
            try:
                found = decoder.raw_decode(text, at)[0]
            except ValueError:
                found = None
            said = found.get("toolSummary") if isinstance(found, dict) else None
            if isinstance(said, str) and said.strip() and all(str(found.get(key)) == str(value) for key, value in wanted.items()):
                return " ".join(said.split())[:160]
            at = text.find('{"', at + 2)
    return None


# The MCP servers and their tools as agy's prompt lists them, in each model request it keeps (table gen_metadata): after
# a line "# <server>" the tools it loads up front under "Eager:" and those it names only under "Lazy:" (1.5.16).
SERVERS_OPEN, SERVERS_CLOSE = b"<mcp_servers>", b"</mcp_servers>"
GEN_ROWS = 16  # Of the newest rows, looked through for the latest request: a request's row is followed by small ones.


def listed_in_prompt(block, server):
    """The tools ``block`` (the text of a ``<mcp_servers>`` block) names under the line "# ``server``"; None when it
    has no such line."""
    lines = [line.strip() for line in block.splitlines()]
    if f"# {server}" not in lines:
        return None
    names = set()
    for line in lines[lines.index(f"# {server}") + 1:]:
        if line.startswith("#") or line.startswith("</"):
            break
        if line and line not in ("Eager:", "Lazy:"):
            names.add(line)
    return names


def check_listed(home, conversation, listed) -> tuple[bool, dict[str, list[str]]]:
    """Read ``<mcp_servers>`` from ``conversation``'s latest model request and compare against ``listed``.

    Returns ``(observed, missing)`` where ``observed`` is True only when a ``<mcp_servers>`` block was found in
    ``gen_metadata`` (so callers can tell a clean check apart from an unreadable conversation database).
    """
    if not home or not listed or not isinstance(conversation, str) or not UUID_RE.fullmatch(conversation):
        return False, {}
    path = Path(home) / CONVERSATIONS / f"{conversation}.db"
    block = None
    try:
        if not path.is_file():
            return False, {}
        with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.2)) as db:
            for (data,) in db.execute("SELECT data FROM gen_metadata ORDER BY idx DESC LIMIT ?", (GEN_ROWS,)):
                at = data.rfind(SERVERS_OPEN) if isinstance(data, (bytes, bytearray)) else -1
                if at >= 0:
                    end = data.find(SERVERS_CLOSE, at)
                    block = bytes(data[at:end if end >= 0 else None]).decode("utf-8", "replace")
                    break
    except (sqlite3.Error, OSError, ValueError):
        return False, {}
    if block is None:
        return False, {}
    missing = {}
    for server, names in listed.items():
        named = listed_in_prompt(block, server)
        gone = [name for name in names if named is None or name not in named]
        if gone:
            missing[server] = gone
    return True, missing


def left_out(home, conversation, listed):
    """Of ``listed`` ({server: [tool]}, what the Bridge's servers listed for the turn, backends/agy/home.py), the tools
    agy did not give its model in the conversation's latest request, {server: [tool]}: neither up front nor by name, all
    of a server's when the request has no line for it (it did not start). Read from
    ``<home>/.gemini/antigravity-cli/conversations/<conversation>.db``, read only; {} for anything it cannot read or
    find, a request without the block among them, and nothing is said."""
    return check_listed(home, conversation, listed)[1]
