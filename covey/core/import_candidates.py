"""首次导入's second part, its rules only (no model): from the history index (core/history_index.py) and the session files, the
candidates the 导入总览卡 lists (cards/first_import.py) and one click hands a model to settle.

- 没做完的事 (``unfinished``): one session a project, its latest, active in the last RECENT_DAYS days with MIN_TURNS turns or
  more, that a signal says may have been left: its file ends on the owner's words with no answer, or on an interruption
  (``asked``, ``stopped``); its directory has changes not committed (``dirty``); its branch has commits the default branch
  lacks (``ahead``). The signals are worded on the card (cards/first_import.py WHY); at most MAX_UNFINISHED, the most signals first, then the
  latest. A session that ended on a plain answer with nothing left in the repository gives no signal: the rules cannot tell
  a finished one from one put aside, which is what the model is for (the click).
- 专项 (``projects``): the (project, branch) pairs used on PROJECT_DAYS days or more in the last PROJECT_WINDOW days with
  PROJECT_TURNS turns or more over two sessions or more of MIN_TURNS turns each (a script's one-shot runs are no long job),
  a branch other than the default first, at most MAX_PROJECTS.

A project is what core/first_import.py ``fold`` makes of a session's directory, when core/path_memory.py ``eligible`` lets it
in (never the home or above it, the data root, a temporary directory).

Each look at a repository (git status, rev-list) is bounded by GIT_SECONDS; the session files are read from their end only
(TAIL_BYTES). Read only, standard library only."""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

from covey.core import first_import, history_index, path_memory, topic_repos

RECENT_DAYS = 7
MIN_TURNS = 2
MAX_UNFINISHED = 10
PROJECT_WINDOW = 30
PROJECT_DAYS = 3
PROJECT_TURNS = 10
MAX_PROJECTS = 2
GIT_SECONDS = 3.0
TAIL_BYTES = 256 * 1024
DEFAULT_BRANCHES = ("main", "master", "trunk", "develop", "HEAD")  # HEAD: a detached checkout
ASKED, STOPPED, DIRTY, AHEAD = "asked", "stopped", "dirty", "ahead"


def _git(path, *args) -> str | None:
    """``git -C path args``' output; None when it failed or took longer than GIT_SECONDS."""
    try:
        done = subprocess.run(["git", "-C", str(path), *args], capture_output=True, text=True, timeout=GIT_SECONDS,
                              check=False, env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def dirty(path) -> bool:
    out = _git(path, "status", "--porcelain", "--untracked-files=no")
    return bool(out and out.strip())


def default_branch(path) -> str:
    out = _git(path, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if out and out.strip():
        return out.strip()
    for name in DEFAULT_BRANCHES:
        if _git(path, "rev-parse", "--verify", "--quiet", name) is not None:
            return name
    return ""


def ahead(path, branch) -> bool:
    """Whether ``branch`` has commits the default branch lacks (False for a default branch, or when git cannot say)."""
    if not branch or branch in DEFAULT_BRANCHES or branch == "HEAD":
        return False
    base = default_branch(path)
    if not base or base.split("/")[-1] == branch:
        return False
    out = _git(path, "rev-list", "--count", f"{base}..{branch}")
    try:
        return bool(out) and int(out.strip()) > 0
    except ValueError:
        return False


def _tail_records(path):
    """The JSON records of the end of a session file, last first (a ``.zst`` one is not read: [])."""
    path = Path(path)
    if path.name.endswith(".zst"):
        return []
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return []
    found = []
    for line in reversed(data.splitlines()[1 if size > TAIL_BYTES else 0:]):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            found.append(record)
    return found


def ending(path, kind) -> str:
    """How a session file ends: ASKED (the owner's words, no answer after), STOPPED (an interruption) or ''."""
    for record in _tail_records(path):
        if kind == "codex":
            payload = record.get("payload") or {}
            if record.get("type") == "event_msg" and payload.get("type") in ("turn_aborted",):
                return STOPPED
            if record.get("type") != "response_item" or not isinstance(payload, dict) or payload.get("type") != "message":
                continue
            if payload.get("role") == "assistant":
                return ""
            if payload.get("role") == "user":
                text = json.dumps(payload.get("content"), ensure_ascii=False)
                if "<turn_aborted>" in text:
                    return STOPPED
                return "" if any(mark in text for mark in ("<environment_context>", "# AGENTS.md")) else ASKED
            continue
        kind_of = record.get("type")
        if kind_of == "assistant":
            return ""
        if kind_of != "user" or record.get("isMeta") or record.get("isSidechain"):
            continue
        content = (record.get("message") or {}).get("content")
        if isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content):
            return ""  # A tool's result: the agent was working when the file ends.
        text = content if isinstance(content, str) else " ".join(
            b.get("text", "") for b in content or [] if isinstance(b, dict) and b.get("type") == "text")
        if "[Request interrupted" in text:
            return STOPPED
        return ASKED if text.strip() else ""
    return ""


def _rows(state_dir, since) -> list[dict]:
    path = history_index.db_path(state_dir)
    if not path.is_file():
        return []
    conn = history_index.connect(path)
    try:
        names = ("src", "file", "ts", "cwd", "branch", "session", "request")
        return [dict(zip(names, row)) for row in conn.execute(
            f"SELECT {','.join(names)} FROM turns WHERE dead=0 AND ts>=? ORDER BY ts", (since,))]
    finally:
        conn.close()


def _project(state_dir, cwd, home) -> str:
    """The project ``cwd`` belongs to (core/first_import.py fold) when core/path_memory.py ``eligible`` lets it in; else ''."""
    top, _kind = first_import.fold(cwd)
    if not top or path_memory.eligible(top, home=home, skip=topic_repos.skip_roots(state_dir, home)):
        return ""
    return top


def _since(days, now) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now - days * 86400))


def _sessions(rows) -> dict:
    found = {}
    for row in rows:
        one = found.setdefault(row["session"] or row["file"], {**row, "turns": 0, "first": row["request"], "start": row["ts"],
                                                                "days": set()})
        one.update(turns=one["turns"] + 1, ts=row["ts"], last=row["request"], branch=row["branch"] or one["branch"])
        one["days"].add(row["ts"][:10])
    return found


def unfinished(state_dir, *, home="", now=None) -> list[dict]:
    """The 没做完的事 candidates (the module's docstring): [{repo, path, cwd, branch, session, file, src, when, first, last,
    turns, why: [signal]}], at most MAX_UNFINISHED."""
    stamp = time.time() if now is None else now
    latest = {}
    for one in _sessions(_rows(state_dir, _since(RECENT_DAYS, stamp))).values():
        if one["turns"] < MIN_TURNS:
            continue
        top = _project(state_dir, one["cwd"], home)
        if not top:
            continue
        if top not in latest or one["ts"] > latest[top]["ts"]:
            latest[top] = {**one, "repo": os.path.basename(top), "path": top}
    found = []
    for one in latest.values():
        signals = []
        end = ending(one["file"], one["src"])
        if end:
            signals.append(end)
        where = one["cwd"] if os.path.isdir(one["cwd"]) else one["path"]
        if dirty(where):
            signals.append(DIRTY)
        if ahead(one["path"], one["branch"]):
            signals.append(AHEAD)
        if signals:
            found.append({key: one[key] for key in ("repo", "path", "cwd", "branch", "session", "file", "src", "first", "last",
                                                    "turns")} | {"when": one["ts"], "why": signals})
    found.sort(key=lambda row: row["when"], reverse=True)
    found.sort(key=lambda row: len(row["why"]), reverse=True)
    return found[:MAX_UNFINISHED]


def projects(state_dir, *, home="", now=None) -> list[dict]:
    """The 专项 candidates (the module's docstring): [{repo, path, branch, days, turns, sessions, first, last}], at most
    MAX_PROJECTS."""
    stamp = time.time() if now is None else now
    groups = {}
    for one in _sessions(_rows(state_dir, _since(PROJECT_WINDOW, stamp))).values():
        if one["turns"] < MIN_TURNS:
            continue  # A one-shot run (a script's `claude -p`) is no part of a long job.
        top = _project(state_dir, one["cwd"], home)
        if not top:
            continue
        group = groups.setdefault((top, one["branch"] or ""), {"repo": os.path.basename(top), "path": top,
                                                                "branch": one["branch"] or "", "days": set(), "turns": 0,
                                                                "sessions": 0, "first": one["first"], "start": one["start"],
                                                                "last": one["last"], "ts": one["ts"]})
        group["turns"] += one["turns"]
        group["sessions"] += 1
        group["days"] |= one["days"]
        if one["start"] < group["start"]:
            group.update(first=one["first"], start=one["start"])
        if one["ts"] > group["ts"]:
            group.update(last=one["last"], ts=one["ts"])
    found = [group for group in groups.values() if len(group["days"]) >= PROJECT_DAYS and group["turns"] >= PROJECT_TURNS
             and group["sessions"] >= 2]
    found.sort(key=lambda group: (group["branch"] not in DEFAULT_BRANCHES + ("",), len(group["days"]), group["turns"]),
               reverse=True)
    return [{key: group[key] for key in ("repo", "path", "branch", "turns", "sessions", "first", "last")}
            | {"days": len(group["days"])} for group in found[:MAX_PROJECTS]]


RULE_CUES = ("以后", "每次", "记住", "别再", "不要", "不许", "必须", "一律", "统一用", "默认用", "always", "never", "don't",
             "do not", "from now on")
RULE_WINDOW = 90
MAX_RULE_LINES = 40
RULE_CHARS = 160


def rule_lines(state_dir, *, home="", now=None) -> list[dict]:
    """What the owner said that reads like a standing requirement (RULE_CUES), short, each with how many sessions said it:
    [{text, sessions, repo}], the most repeated first, at most MAX_RULE_LINES. The model merges them into 规矩 (one said in one
    session only is still handed on: the model sees whether two say the same in other words)."""
    stamp = time.time() if now is None else now
    found, repos = {}, {}
    for row in _rows(state_dir, _since(RULE_WINDOW, stamp)):
        for line in str(row["request"] or "").splitlines():
            text = " ".join(line.split())
            if not 4 <= len(text) <= RULE_CHARS or not any(cue in text.lower() for cue in RULE_CUES):
                continue
            key = text.lower().strip("。.！!，,；; ")
            one = found.setdefault(key, {"text": text, "sessions": set(), "repo": ""})
            one["sessions"].add(row["session"])
            if not one["repo"] and row["cwd"]:
                if row["cwd"] not in repos:
                    top = _project(state_dir, row["cwd"], home)
                    repos[row["cwd"]] = os.path.basename(top) if top else ""
                one["repo"] = repos[row["cwd"]]
    ranked = sorted(found.values(), key=lambda one: len(one["sessions"]), reverse=True)[:MAX_RULE_LINES]
    return [{"text": one["text"], "sessions": len(one["sessions"]), "repo": one["repo"]} for one in ranked]


MAX_COMMANDS = 15
MAX_FINALS = 8


def repo_excerpts(state_dir, path, *, now=None) -> dict:
    """What the sessions did in the project at ``path`` (its directory or under it) in the last RULE_WINDOW days, for the
    model to write its 知识条目 from: {commands: [(command, times)], finals: [text]}: the shell commands run most often (cut
    to 120 characters) and the latest conclusions (300 characters each). Secrets are already hidden in the index."""
    stamp = time.time() if now is None else now
    db = history_index.db_path(state_dir)
    if not db.is_file():
        return {"commands": [], "finals": []}
    root = os.path.normpath(str(path))
    conn = history_index.connect(db)
    try:
        rows = conn.execute("SELECT cwd, steps, final FROM turns WHERE dead=0 AND ts>=? AND (cwd=? OR cwd LIKE ?) "
                            "ORDER BY ts DESC", (_since(RULE_WINDOW, stamp), root, root.rstrip("/") + "/%")).fetchall()
    finally:
        conn.close()
    counts, finals = {}, []
    for _cwd, steps, final in rows:
        for step in json.loads(steps or "[]"):
            if step.startswith("$ "):
                command = " ".join(step[2:].split(" # ")[0].split())[:120]  # The description after " # " (agent_history._tool_step).
                if command:
                    counts[command] = counts.get(command, 0) + 1
        if final and len(finals) < MAX_FINALS:
            finals.append(" ".join(final.split())[:300])
    commands = sorted(counts.items(), key=lambda pair: pair[1], reverse=True)[:MAX_COMMANDS]
    return {"commands": commands, "finals": finals}


def last_answer(state_dir, session) -> str:
    """The last conclusion the index has of ``session`` (400 characters), '' when none."""
    db = history_index.db_path(state_dir)
    if not session or not db.is_file():
        return ""
    conn = history_index.connect(db)
    try:
        row = conn.execute("SELECT final FROM turns WHERE dead=0 AND session=? AND final!='' ORDER BY ts DESC LIMIT 1",
                           (session,)).fetchone()
    finally:
        conn.close()
    return " ".join(str(row[0]).split())[:400] if row else ""
