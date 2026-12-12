"""The paths the topics came across that the repo map does not list (路径观测账本, ``<state>/path-observations.json``).

A turn's settle (app/turns/repos_turn.py) notes each git repository its steps read or wrote that 常用路径 (core/repomap.py) does not
list, and the Bridge after the turn (app/launch/path_notes.py) each project directory the owner named in his words: one row per
path, the topics it was seen in (``topics``, at most MAX_TOPICS, oldest dropped), when it was first and last seen, how often it
was read, written and named, its kind (``git`` or ``dir``) and the job it was last seen in (``last_job``). Nothing here is
in force: the map changes only when the owner says so (core/path_memory.py), and 整理记忆 (app/memory/memory_tidy.py) proposes, in
待审核, the paths seen in two topics or written to. Who filtered what comes in is the caller (core/path_memory.py
``eligible``: never the home itself, the data root, the home's run and session roots, a worktree, /tmp, a path of the map or
one the owner said 不用 to).

``purposes`` (T1098) is the other part: for a path of the map that has no 用途, the one line a topic that used it wrote of what it
is for (its checkpoint's ``repo_purposes``, app/launch/path_notes.py), with the topic, the job and when; 整理记忆 drafts a 补用途 of 待审核
from it before guessing from the directory's README (core/path_memory.py proposals), and a turn is no longer asked to write one
for a path that has it (app/turns/repos_turn.py). A draft only: the map still changes only when the owner says 采纳.

Bounded: at most MAX_PATHS rows (the ones seen longest ago go first), a row not seen for EXPIRE_DAYS dropped on the next write,
as many ``purposes`` and as old, at most MAX_IGNORED paths in ``ignored``. ``hints`` counts the light hints of an empty map
(app/launch/path_notes.py): how many went out (``shown``) and for which paths. Written whole under its own file lock, read without it; a file that cannot be read is
never written over (core/state.py read_for_write). No model, no Feishu call, never the owner's words.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from covey.core.file_lock import file_lock
from covey.core.state import Unreadable, read_for_write, read_object, write_json

FILE = "path-observations.json"
VERSION = 1
MAX_PATHS = 200
MAX_TOPICS = 8
MAX_IGNORED = 500
EXPIRE_DAYS = 60
HINT_LIMIT = 2  # Light hints of an empty map, in all (app/launch/path_notes.py): the first one or two paths a new owner works in.
HOWS = ("read", "write", "mention")
COUNTS = {"read": "reads", "write": "writes", "mention": "mentions"}


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def _norm(where) -> str:
    text = str(where or "").strip()
    return os.path.normpath(text) if text.startswith("/") else ""


def _clean(data) -> dict:
    data = data if isinstance(data, dict) else {}
    rows = data.get("paths") if isinstance(data.get("paths"), dict) else {}
    ignored = data.get("ignored") if isinstance(data.get("ignored"), dict) else {}
    hints = data.get("hints") if isinstance(data.get("hints"), dict) else {}
    shown = hints.get("shown") if type(hints.get("shown")) is int else 0
    hinted = hints.get("paths") if isinstance(hints.get("paths"), dict) else {}
    purposes = data.get("purposes") if isinstance(data.get("purposes"), dict) else {}
    return {"version": VERSION, "paths": {str(k): dict(v) for k, v in rows.items() if isinstance(v, dict)},
            "ignored": {str(k): v for k, v in ignored.items()}, "hints": {"shown": max(shown, 0), "paths": dict(hinted)},
            "purposes": {str(k): dict(v) for k, v in purposes.items() if isinstance(v, dict) and str(v.get("note") or "").strip()}}


def read(state_dir) -> dict:
    """The ledger as it is: {version, paths {path: row}, ignored {path: at}, hints {shown, paths}, purposes {path: {note, at,
    topic, job}}}; empty when missing."""
    return _clean(read_object(path(state_dir)))


def _number(value) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _bounded(data, now) -> dict:
    cutoff = now - EXPIRE_DAYS * 86400
    rows = {key: row for key, row in data["paths"].items() if _number(row.get("last_at")) >= cutoff}
    if len(rows) > MAX_PATHS:
        kept = sorted(rows, key=lambda key: -_number(rows[key].get("last_at")))[:MAX_PATHS]
        rows = {key: rows[key] for key in kept}
    data["paths"] = rows
    written = {key: row for key, row in data["purposes"].items() if _number(row.get("at")) >= cutoff}
    if len(written) > MAX_PATHS:
        kept = sorted(written, key=lambda key: -_number(written[key].get("at")))[:MAX_PATHS]
        written = {key: written[key] for key in kept}
    data["purposes"] = written
    if len(data["ignored"]) > MAX_IGNORED:
        kept = sorted(data["ignored"], key=lambda key: -_number(data["ignored"][key]))[:MAX_IGNORED]
        data["ignored"] = {key: data["ignored"][key] for key in kept}
    return data


def change(state_dir, edit, *, now=None):
    """``edit(data)`` (the ledger as ``read`` gives it, changed in place; what it returns is returned) under the ledger's
    lock, then written bounded. A file there that cannot be read raises core/state.py Unreadable and is left as it is."""
    stamp = time.time() if now is None else now
    target = path(state_dir)
    with file_lock(Path(state_dir) / (FILE + ".lock")):
        data = _clean(read_for_write(target))
        out = edit(data)
        write_json(target, _bounded(data, stamp), ensure_ascii=False, indent=1)
    return out


def observe(state_dir, rows, *, topic="", job="", now=None) -> int:
    """Note each of ``rows`` ({path, name, kind, how}; ``how`` one of HOWS) seen in the topic ``topic``'s job ``job``; a path
    the owner said 不用 to is passed over. How many rows were noted. Never raises (the turn's ending goes on)."""
    stamp = time.time() if now is None else now
    wanted = []
    for row in rows or ():
        where = _norm(row.get("path"))
        if where and row.get("how") in HOWS:
            wanted.append({**row, "path": where})
    if not wanted:
        return 0

    def edit(data):
        noted = 0
        for row in wanted:
            where = row["path"]
            if where in data["ignored"]:
                continue
            old = data["paths"].get(where) or {"first_at": stamp, "topics": []}
            topics = [str(t) for t in old.get("topics") or () if str(t)]
            if topic and topic not in topics:
                topics = (topics + [topic])[-MAX_TOPICS:]
            counted = COUNTS[row["how"]]
            data["paths"][where] = {
                **old, "name": str(row.get("name") or old.get("name") or os.path.basename(where))[:64],
                "kind": "dir" if (row.get("kind") or old.get("kind")) == "dir" else "git",
                "topics": topics, "last_at": stamp, "last_job": str(job or old.get("last_job") or ""),
                counted: int(old.get(counted) or 0) + 1}
            noted += 1
        return noted
    try:
        return change(state_dir, edit, now=stamp)
    except (OSError, ValueError, Unreadable):
        return 0


def purpose(state_dir, rows, *, topic="", job="", now=None) -> int:
    """Keep each of ``rows`` ({path, note}: the one line a topic wrote of what a path of the map is for, checked by the
    caller) as that path's ``purposes``, the latest one standing. How many were kept. Never raises (the turn's ending goes on)."""
    stamp = time.time() if now is None else now
    wanted = [(_norm(row.get("path")), " ".join(str(row.get("note") or "").split())) for row in rows or ()]
    wanted = [(where, text) for where, text in wanted if where and text]
    if not wanted:
        return 0

    def edit(data):
        for where, text in wanted:
            data["purposes"][where] = {"note": text, "at": stamp, "topic": str(topic or ""), "job": str(job or "")}
        return len(wanted)
    try:
        return change(state_dir, edit, now=stamp)
    except (OSError, ValueError, Unreadable):
        return 0


def purposes(state_dir) -> dict:
    """{path: the line a topic wrote of what it is for} of ``purposes``."""
    return {key: str(row.get("note") or "") for key, row in read(state_dir)["purposes"].items()}


def ignore(state_dir, where, *, now=None) -> bool:
    """The owner said 不用 to ``where``: never hinted or proposed again, its row dropped. Whether it was noted."""
    key = _norm(where)
    if not key:
        return False
    stamp = time.time() if now is None else now

    def edit(data):
        data["ignored"][key] = stamp
        data["paths"].pop(key, None)
        return True
    try:
        return change(state_dir, edit, now=stamp)
    except (OSError, ValueError, Unreadable):
        return False


def unignore(state_dir, where, *, now=None) -> bool:
    """A 不用 taken back (撤销 of a 不要 in 待审核): the path may be seen and proposed again."""
    key = _norm(where)
    if not key:
        return False

    def edit(data):
        return data["ignored"].pop(key, None) is not None
    try:
        return bool(change(state_dir, edit, now=now))
    except (OSError, ValueError, Unreadable):
        return False


def ignored(state_dir) -> set:
    return set(read(state_dir)["ignored"])


def forget(state_dir, where, *, now=None) -> None:
    """``where``'s row dropped: it is in the map now (or the owner said what to do with it)."""
    key = _norm(where)
    if not key:
        return

    def edit(data):
        data["paths"].pop(key, None)
    try:
        change(state_dir, edit, now=now)
    except (OSError, ValueError, Unreadable):
        pass


def seen_in(state_dir, job) -> list[dict]:
    """The rows last seen in the job ``job`` (its key), each with its ``path``: what its turn came across."""
    if not job:
        return []
    return [{**row, "path": key} for key, row in read(state_dir)["paths"].items() if row.get("last_job") == job]


def hint(state_dir, where, *, now=None) -> bool:
    """Whether a light hint of an empty map may go out for ``where`` now, counted when it may: fewer than HINT_LIMIT went
    out, none for this path, the owner did not say 不用 to it."""
    key = _norm(where)
    if not key:
        return False
    stamp = time.time() if now is None else now

    def edit(data):
        hints = data["hints"]
        if hints["shown"] >= HINT_LIMIT or key in hints["paths"] or key in data["ignored"]:
            return False
        hints["shown"] += 1
        hints["paths"][key] = stamp
        return True
    try:
        return bool(change(state_dir, edit, now=stamp))
    except (OSError, ValueError, Unreadable):
        return False


def hints_left(state_dir) -> int:
    return max(HINT_LIMIT - read(state_dir)["hints"]["shown"], 0)
