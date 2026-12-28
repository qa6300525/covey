"""Persistent subagent tracker for Codex sub-agents (and grandchildren).

Tracks subagents independently of a parent turn's lifecycle:
1. Live ``agent_state`` events from ``CodexEventAdapter`` register/update a subagent under
   ``<state_dir>/subagents/<thread_id>.json`` immediately upon spawn.
2. Rollout discovery scans recent ``~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`` files
   (reading only line 0 ``session_meta``, cached by mtime+size) to discover subagents whose
   ``parent_thread_id`` belongs to any session ever used by a topic (or to an existing subagent
   of that topic, supporting grandchildren).
3. Incremental rollout parsing extracts live status, nickname, model, task summary, recent
   1-3 steps, token totals, full conclusion, artifact paths, and full conversation turns for
   the Web Workbench.
4. ``prompt_block(state_dir, topic_id, ...)`` formats an R6 summary block injected into
   subsequent main turns of the parent topic so a resumed or new main session always knows
   about running and recently completed subagents.
"""
from __future__ import annotations

import json
import os
import re
import signal
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from covey.core import process as core_process
from covey.core.locks import resource_lock
from covey.core.model_names import model_name
from covey.core.state import epoch_seconds

SUBAGENTS_DIR = "subagents"
SCAN_DAYS = 7
RECENT_STEPS_MAX = 3
MAX_CARDS_PER_TOPIC = 30
CONCLUSION_CARD_MAX = 3000
TURN_OUTPUT_MAX = 2000
TURN_TOTAL_OUTPUT_BUDGET = 24000
TURN_BODY_MAX = 16000
MAX_TURNS_SYNCED = 60
IDLE_WARN_SECONDS = 600  # 10 minutes without new activity

_LOCK = threading.Lock()
_META_REFRESH_LOCK = threading.Lock()
_PERSISTED_FILE_CACHE_MAX = 256
_TOPIC_SYNC_CACHE_MAX = 64
# Cached rollout line-0 metadata: path_str -> (inode, meta_dict | None)
_META_CACHE: dict[str, tuple[int, dict[str, Any] | None]] = {}
# Bounded LRU cache for persisted subagent JSON files: path_str -> ((st_ino, mtime_ns, size), rec_dict | None)
_PERSISTED_FILE_CACHE: OrderedDict[str, tuple[tuple[int, int, int], dict[str, Any] | None]] = OrderedDict()
# Lightweight incremental directory index:
# state_str -> (dir_stamp, {filename: (st_ino, mtime_ns, size, topic_id, status, started_at, thread_id)}, by_topic_names, active_topics)
_PERSISTED_DIR_CACHE: dict[
    str,
    tuple[tuple[int, int], dict[str, tuple[int, int, int, str, str, int, str]], dict[str, list[str]], set[str]],
] = {}
# Cached full rollout parse: path_str -> ((mtime_ns, size), parsed_dict)
_PARSE_CACHE: dict[str, tuple[tuple[int, int], dict[str, Any]]] = {}
# Throttle full sessions directory listing and cache per-day directory snapshots by mtime.
_INDEX_CACHE: dict[str, Any] = {"at": 0.0, "by_parent": {}, "by_id": {}, "dir_stamps": {}}
# Bounded LRU per-topic sync result cache: (state_dir, topic_id, seed_tuple) -> (at, cards, turns_by_tid, has_active)
_TOPIC_SYNC_CACHE: OrderedDict[tuple[str, str, tuple[str, ...]], tuple[float, list[dict[str, Any]], dict[str, list[dict[str, Any]]], bool]] = OrderedDict()
# (root_str, session_id) -> resolved rollout JSONL path cache
_ROLLOUT_PATH_CACHE: dict[tuple[str, str], Path] = {}


def _newest_rollout(paths: list[Path]) -> Path | None:
    best: Path | None = None
    best_mtime = -1
    for p in paths:
        try:
            st = p.stat()
        except OSError:
            continue
        if p.is_file() and st.st_mtime_ns >= best_mtime:
            best = p
            best_mtime = st.st_mtime_ns
    return best


def find_codex_rollout(session_id: str) -> Path | None:
    """Locate a Codex session rollout JSONL file by ``session_id`` under ``codex_home()/sessions``.

    Checks recent day directories (0..2 days) first so a newer rollout file for the same session supersedes
    any older cached path instead of pinning a stale rollout file.
    """
    from covey.core.paths import codex_home

    sid = str(session_id or "").strip()
    if not sid:
        return None
    root = codex_home() / "sessions"
    if not root.is_dir():
        return None
    cache_key = (str(root), sid)
    now = datetime.now()
    recent_matches: list[Path] = []
    for delta_days in (0, 1, 2):
        day = now - timedelta(days=delta_days)
        ddir = root / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
        if ddir.is_dir():
            recent_matches.extend(ddir.glob(f"*{sid}*.jsonl"))
    newest_recent = _newest_rollout(recent_matches)
    if newest_recent is not None:
        with _LOCK:
            if len(_ROLLOUT_PATH_CACHE) > 256:
                _ROLLOUT_PATH_CACHE.clear()
            _ROLLOUT_PATH_CACHE[cache_key] = newest_recent
        return newest_recent
    with _LOCK:
        cached = _ROLLOUT_PATH_CACHE.get(cache_key)
    if cached is not None:
        if cached.is_file():
            return cached
        with _LOCK:
            _ROLLOUT_PATH_CACHE.pop(cache_key, None)
    try:
        found = _newest_rollout(list(root.rglob(f"*{sid}*.jsonl")))
        if found is not None:
            with _LOCK:
                if len(_ROLLOUT_PATH_CACHE) > 256:
                    _ROLLOUT_PATH_CACHE.clear()
                _ROLLOUT_PATH_CACHE[cache_key] = found
            return found
    except OSError:
        return None
    return None

_STATUS_MAP = {
    "pendingInit": "preparing",
    "running": "running",
    "waiting": "waiting",
    "completed": "completed",
    "shutdown": "completed",
    "errored": "failed",
    "failed": "failed",
    "interrupted": "interrupted",
    "cancelled": "interrupted",
}
ACTIVE_STATUSES = frozenset({"preparing", "running", "waiting"})
TERMINAL_STATUSES = frozenset({"completed", "failed", "interrupted"})

_BOILERPLATE_PREFIXES = (
    "# AGENTS.md instructions",
    "<environment_context>",
    "<permissions instructions>",
    "<collaboration_mode>",
    "<app-context>",
    "<INSTRUCTIONS>",
)

_ARTIFACT_RE = re.compile(
    r"(?:`([^`\n]{4,220})`|((?:/Users/|/home/|/tmp/|hdfs://|https?://[a-z0-9-]+\.feishu|R/|[A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+\.[A-Za-z0-9]{1,8})[^\s`\"'<>()，。；、）]*))"
)


def _subagents_dir(state_dir: Path | str) -> Path:
    return Path(state_dir) / SUBAGENTS_DIR


def _safe_id(thread_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.:-]", "_", str(thread_id or "").strip())[:128]


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _extract_artifacts(text: str) -> list[str]:
    if not text:
        return []
    found: list[str] = []
    seen: set[str] = set()
    for match in _ARTIFACT_RE.finditer(text):
        raw = (match.group(1) or match.group(2) or "").strip().strip("*`").rstrip(".,;:)")
        if not raw or raw in seen:
            continue
        if "/" not in raw and not raw.startswith(("hdfs://", "http://", "https://")):
            continue
        if len(raw) < 4 or " " in raw or re.fullmatch(r"[\d.,%/*+-]+", raw):
            continue
        seen.add(raw)
        found.append(raw)
        if len(found) >= 12:
            break
    return found


extract_artifacts = _extract_artifacts


def invalidate_topic_cache(state_dir: Path | str, topic_id: str | None = None) -> None:
    """Clear cached topic subagent sync snapshots and directory index so live updates push immediately."""
    with _LOCK:
        _invalidate_topic_cache_locked(state_dir, topic_id)


def _invalidate_topic_cache_locked(state_dir: Path | str, topic_id: str | None) -> None:
    s_str = str(state_dir)
    t_str = str(topic_id or "")
    _PERSISTED_DIR_CACHE.pop(s_str, None)
    for k in [k for k in _TOPIC_SYNC_CACHE if k[0] == s_str and (not t_str or k[1] == t_str)]:
        _TOPIC_SYNC_CACHE.pop(k, None)


def save_invited_subagent(
    state_dir: Path | str,
    record: dict[str, Any],
    turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Persist an @-model invited subagent card and optional conversation turns atomically."""
    tid = str(record.get("thread_id") or "").strip()
    topic_id = str(record.get("topic_id") or "").strip()
    if not tid or not topic_id:
        return record
    sdir = _subagents_dir(state_dir)
    safe = _safe_id(tid)
    card_path = sdir / f"{safe}.json"
    turns_path = sdir / f"{safe}.turns.json"
    rec = dict(record)
    rec["source"] = "invited"
    rec["file_mtime_ns"] = time.time_ns()
    if turns is not None:
        rec["file_size"] = len(turns)
    with resource_lock("record", card_path):
        try:
            _write_json_atomic(card_path, rec)
            if turns is not None:
                _write_json_atomic(turns_path, {"turns": turns})
        except OSError:
            pass
    invalidate_topic_cache(state_dir, topic_id)
    return rec


def _terminate_orphan_invite_process(rec: dict[str, Any], log) -> None:
    """Verify and terminate the orphan OS process group of an interrupted invited subagent."""
    proc_info = rec.get("process") if isinstance(rec.get("process"), dict) else {}
    raw_pid = proc_info.get("pid") if "pid" in proc_info else rec.get("pid")
    if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
        return
    raw_pgid = proc_info.get("pgid") if "pgid" in proc_info else rec.get("pgid")
    pgid = raw_pgid if (isinstance(raw_pgid, int) and not isinstance(raw_pgid, bool) and raw_pgid > 0) else raw_pid
    if raw_pid == os.getpid() or pgid == os.getpgrp():
        return
    ident = proc_info.get("identity") if isinstance(proc_info.get("identity"), dict) else None
    if ident is not None and ident.get("pid") == raw_pid:
        state = core_process.owned_state(ident)
        if state is True:
            try:
                core_process.terminate_owned(ident, timeout=3)
            except (OSError, RuntimeError) as exc:
                log(f'invited subagent orphan terminate failed pid={raw_pid}: {type(exc).__name__}')
        elif state is False:
            try:
                core_process.cleanup_group(ident)
            except OSError as exc:
                log(f'invited subagent orphan cleanup failed pid={raw_pid}: {type(exc).__name__}')
        return
    live_ident = core_process.process_identity(raw_pid)
    if live_ident is None:
        return
    try:
        actual_pgid = os.getpgid(raw_pid)
    except OSError:
        return
    if actual_pgid != pgid or actual_pgid != raw_pid:
        return
    started_at = proc_info.get("started_at") or rec.get("proc_started_at") or rec.get("started_at")
    if not os.path.isdir("/proc") and isinstance(started_at, (int, float)) and not isinstance(started_at, bool) and started_at > 0:
        try:
            if abs(int(live_ident["start_ticks"]) - int(started_at)) > 60:
                return
        except (KeyError, TypeError, ValueError):
            return
    try:
        os.killpg(actual_pgid, signal.SIGTERM)
    except ProcessLookupError:
        return
    except OSError as exc:
        log(f'invited subagent orphan SIGTERM failed pgid={actual_pgid}: {type(exc).__name__}')
        return
    deadline = time.monotonic() + 2.0
    while core_process.owned_state(live_ident) is not False and time.monotonic() < deadline:
        time.sleep(0.05)
    if core_process.owned_state(live_ident) is not False:
        try:
            os.killpg(actual_pgid, signal.SIGKILL)
        except OSError:
            pass


def interrupt_orphan_invites(state_dir: Path, live: set[str], log) -> None:
    """Close the former Bridge's invitations after its successor acquires the instance lock."""
    folder = _subagents_dir(state_dir)
    now = int(time.time())
    for path in folder.glob('*.json'):
        if path.name.endswith('.turns.json') or path.stem in live or path.is_symlink():
            continue
        interrupted_rec: dict[str, Any] | None = None
        with resource_lock("record", path):
            rec = _read_json(path)
            if (not rec or rec.get('source') != 'invited' or rec.get('status') not in ACTIVE_STATUSES
                    or path.stem != _safe_id(rec.get('thread_id', ''))):
                continue
            rec.update(status='interrupted', ended_at=now, last_activity_at=now, file_mtime_ns=time.time_ns())
            if not rec.get('conclusion'):
                rec['conclusion'] = 'Bridge 重启时受邀子 Agent 已中断'
            try:
                turns = load_invited_turns(state_dir, rec['thread_id'])
                changed = False
                for turn in turns:
                    if turn.get('role') == 'agent' and turn.get('status') in ACTIVE_STATUSES:
                        turn.update(status='stopped', ended_at=now)
                        for call in turn.get('tool_calls') or []:
                            if call.get('status') == 'running':
                                call.update(status='failed', error=True)
                        changed = True
                for step in rec.get('recent_steps') or []:
                    if step.get('status') == 'running':
                        step['status'] = 'failed'
                if changed:
                    _write_json_atomic(folder / (path.stem + '.turns.json'), {'turns': turns})
                _write_json_atomic(path, rec)
                interrupted_rec = dict(rec)
            except OSError as exc:
                log(f'invited subagent recovery failed id={path.stem}: {type(exc).__name__}')
                continue
        if interrupted_rec is not None:
            _terminate_orphan_invite_process(interrupted_rec, log)
            invalidate_topic_cache(state_dir, interrupted_rec.get('topic_id'))


def load_invited_turns(state_dir: Path | str, thread_id: str) -> list[dict[str, Any]]:
    """Read persisted conversation turns for a subagent (invited or event-tracked), or [] when absent."""
    tid = str(thread_id or "").strip()
    if not tid:
        return []
    sdir = _subagents_dir(state_dir)
    safe = _safe_id(tid)
    card_path = sdir / f"{safe}.json"
    turns_path = sdir / f"{safe}.turns.json"
    with resource_lock("record", card_path):
        data = _read_json(turns_path)
    turns = data.get("turns") if isinstance(data, dict) else None
    return [t for t in turns if isinstance(t, dict)] if isinstance(turns, list) else []


load_persisted_turns = load_invited_turns


def _placeholder_name(name: str, tid: str) -> bool:
    s = str(name or "").strip()
    return (not s) or s in {"子任务", "子 Agent", tid, tid[:8]}


def _event_turn_status(status: str) -> str:
    if status in ACTIVE_STATUSES:
        return "running"
    if status == "failed":
        return "failed"
    if status == "interrupted":
        return "stopped"
    return "done"


def _sync_event_turns_locked(
    state_dir: Path | str,
    rec: dict[str, Any],
    *,
    step_entry: dict[str, Any] | None = None,
    note_text: str = "",
) -> int:
    """Maintain <safe_id>.turns.json for event-tracked subagents; caller holds _LOCK."""
    if rec.get("source") in ("rollout", "invited"):
        return int(rec.get("file_size") or 0)
    tid = str(rec.get("thread_id") or "").strip()
    if not tid:
        return 0
    turns_path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.turns.json"
    existing = _read_json(turns_path)
    raw_turns = existing.get("turns") if isinstance(existing, dict) else None
    turns: list[dict[str, Any]] = [dict(t) for t in raw_turns if isinstance(t, dict)] if isinstance(raw_turns, list) else []

    started_at = int(rec.get("started_at") or 0)
    last_at = int(rec.get("last_activity_at") or started_at or int(time.time()))
    ended_at = int(rec.get("ended_at") or 0)
    task = str(rec.get("task") or "").strip()
    conclusion = str(rec.get("conclusion") or "").strip()
    changed = False

    if task:
        owner_turn = next((t for t in turns if t.get("role") == "owner"), None)
        if owner_turn is None:
            turns.insert(0, {
                "role": "owner",
                "status": "done",
                "body": task[:TURN_BODY_MAX],
                "thinking": [],
                "tool_calls": [],
                "started_at": started_at or last_at,
                "ended_at": started_at or last_at,
            })
            changed = True
        elif len(task) > len(str(owner_turn.get("body") or "")):
            owner_turn["body"] = task[:TURN_BODY_MAX]
            changed = True

    agent_turn = next((t for t in reversed(turns) if t.get("role") == "agent"), None)
    need_agent = bool(conclusion or step_entry or note_text or agent_turn is not None)
    if need_agent:
        t_status = _event_turn_status(str(rec.get("status") or "running"))
        if agent_turn is None:
            agent_turn = {
                "role": "agent",
                "status": t_status,
                "body": conclusion[:TURN_BODY_MAX],
                "thinking": [],
                "tool_calls": [],
                "started_at": started_at or last_at,
                "ended_at": ended_at or last_at,
            }
            turns.append(agent_turn)
            changed = True
        else:
            if agent_turn.get("status") != t_status:
                agent_turn["status"] = t_status
                changed = True
            if conclusion and conclusion[:TURN_BODY_MAX] != str(agent_turn.get("body") or ""):
                agent_turn["body"] = conclusion[:TURN_BODY_MAX]
                changed = True
            new_end = ended_at or last_at
            if new_end > int(agent_turn.get("ended_at") or 0):
                agent_turn["ended_at"] = new_end
                changed = True

        if note_text:
            clean_note = note_text.replace("\x00", "").strip()[:600]
            ths = list(agent_turn.get("thinking") or [])
            if clean_note and (not ths or ths[-1] != clean_note):
                ths.append(clean_note)
                agent_turn["thinking"] = ths[-15:]
                changed = True

        if step_entry is not None:
            tcs = list(agent_turn.get("tool_calls") or [])
            cid = str(step_entry.get("id") or "")
            tc_obj = {
                "id": cid or f"step-{len(tcs) + 1}",
                "name": str(step_entry.get("name") or "tool"),
                "detail": str(step_entry.get("detail") or "").replace("\x00", "")[:240],
                "status": str(step_entry.get("status") or "running"),
                "at": int(step_entry.get("at") or last_at),
                "output": "",
                "error": str(step_entry.get("status") or "") == "failed",
            }
            matched = next((i for i, item in enumerate(tcs) if cid and item.get("id") == cid), None)
            if matched is not None:
                prev = tcs[matched]
                if not tc_obj["detail"] and prev.get("detail"):
                    tc_obj["detail"] = str(prev["detail"])
                if prev != tc_obj:
                    tcs[matched] = tc_obj
                    changed = True
            else:
                tcs.append(tc_obj)
                if len(tcs) > 40:
                    tcs = tcs[-40:]
                changed = True
            agent_turn["tool_calls"] = tcs

    if changed and turns:
        try:
            _write_json_atomic(turns_path, {"turns": turns})
        except OSError:
            pass
    return len(turns)


def _is_boilerplate(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    return any(stripped.startswith(prefix) for prefix in _BOILERPLATE_PREFIXES)


def _tool_summary(name: str, raw_args: Any) -> str:
    if isinstance(raw_args, str):
        try:
            parsed = json.loads(raw_args)
        except ValueError:
            parsed = None
        if isinstance(parsed, dict):
            raw_args = parsed
        else:
            # e.g. apply_patch input text
            first_file = re.search(r"\*\*\* (?:Update|Add|Delete) File:\s*(.+)", raw_args)
            if first_file:
                return first_file.group(1).strip()[:180]
            return " ".join(raw_args.split())[:180]
    if isinstance(raw_args, dict):
        for key in ("cmd", "command", "CommandLine", "path", "AbsolutePath", "file_path", "url", "query", "pattern", "prompt", "message"):
            val = raw_args.get(key)
            if isinstance(val, str) and val.strip():
                return " ".join(val.split())[:180]
        return " ".join(json.dumps(raw_args, ensure_ascii=False).split())[:180]
    return ""


def _read_session_meta(path: Path) -> dict[str, Any] | None:
    try:
        st = path.stat()
    except OSError:
        return None
    ino = st.st_ino
    key = str(path)
    with _LOCK:
        cached = _META_CACHE.get(key)
        if cached is not None and cached[0] == ino:
            return dict(cached[1]) if cached[1] is not None else None
    meta: dict[str, Any] | None = None
    complete_first_line = False
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            first_line = fh.readline()
        complete_first_line = first_line.endswith("\n")
        if first_line.strip():
            row = json.loads(first_line)
            if isinstance(row, dict) and row.get("type") == "session_meta" and isinstance(row.get("payload"), dict):
                pl = row["payload"]
                src = pl.get("source")
                sub = src.get("subagent") if isinstance(src, dict) else None
                spawn = sub.get("thread_spawn") if isinstance(sub, dict) else {}
                spawn = spawn if isinstance(spawn, dict) else {}
                parent_id = str(pl.get("parent_thread_id") or spawn.get("parent_thread_id") or "").strip()
                tid = str(pl.get("id") or "").strip()
                is_sub = (pl.get("thread_source") == "subagent") or bool(parent_id) or bool(spawn)
                if tid and is_sub and parent_id:
                    meta = {
                        "thread_id": tid,
                        "parent_thread_id": parent_id,
                        "session_id": str(pl.get("session_id") or ""),
                        "name": str(pl.get("agent_nickname") or spawn.get("agent_nickname") or spawn.get("agent_path") or "").strip(),
                        "agent_path": str(spawn.get("agent_path") or "").strip(),
                        "role": str(pl.get("agent_role") or spawn.get("agent_role") or "").strip(),
                        "depth": int(spawn.get("depth") or 1),
                        "cwd": str(pl.get("cwd") or ""),
                        "originator": str(pl.get("originator") or ""),
                        "started_at": int(epoch_seconds(pl.get("timestamp") or row.get("timestamp")) or st.st_mtime),
                        "rollout_path": str(path),
                    }
    except (OSError, ValueError, TypeError):
        meta = None
        complete_first_line = False
    if complete_first_line or meta is not None:
        with _LOCK:
            if len(_META_CACHE) > 4096:
                _META_CACHE.clear()
            _META_CACHE[key] = (ino, meta)
    return dict(meta) if meta is not None else None


def _scan_codex_subagents(force: bool = False) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    now = time.time()
    with _LOCK:
        if not force and now - _INDEX_CACHE["at"] < 6.0:
            return dict(_INDEX_CACHE["by_parent"]), dict(_INDEX_CACHE["by_id"])
    root = Path.home() / ".codex" / "sessions"
    dirs: list[Path] = []
    dir_stamps: dict[str, int] = {}
    if root.is_dir():
        today = datetime.now()
        for delta in range(SCAN_DAYS + 1):
            day = today - timedelta(days=delta)
            ddir = root / f"{day.year:04d}" / f"{day.month:02d}" / f"{day.day:02d}"
            try:
                if ddir.is_dir():
                    dirs.append(ddir)
                    dir_stamps[str(ddir)] = ddir.stat().st_mtime_ns
            except OSError:
                continue
    with _LOCK:
        if not force and dir_stamps and dir_stamps == _INDEX_CACHE.get("dir_stamps"):
            _INDEX_CACHE["at"] = now
            return dict(_INDEX_CACHE["by_parent"]), dict(_INDEX_CACHE["by_id"])
    by_parent: dict[str, list[dict[str, Any]]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    for ddir in dirs:
        try:
            files = sorted(ddir.glob("rollout-*.jsonl"))
        except OSError:
            continue
        for fp in files:
            meta = _read_session_meta(fp)
            if not meta:
                continue
            tid = meta["thread_id"]
            by_id[tid] = meta
            by_parent.setdefault(meta["parent_thread_id"], []).append(meta)
    with _LOCK:
        _INDEX_CACHE["at"] = now
        _INDEX_CACHE["by_parent"] = by_parent
        _INDEX_CACHE["by_id"] = by_id
        _INDEX_CACHE["dir_stamps"] = dir_stamps
    return by_parent, by_id


def parse_rollout(path: Path | str) -> dict[str, Any] | None:
    """Parse a Codex subagent rollout JSONL into card summary + full conversation turns (mtime+size cached)."""
    fp = Path(path)
    try:
        st = fp.stat()
    except OSError:
        return None
    stamp = (st.st_mtime_ns, st.st_size)
    key = str(fp)
    with _LOCK:
        cached = _PARSE_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return cached[1]
    try:
        raw_bytes = fp.read_bytes()
    except OSError:
        return None

    meta: dict[str, Any] = {}
    model = ""
    task = ""
    started_at = int(st.st_mtime)
    last_activity_at = int(st.st_mtime)
    ended_at = 0
    last_ordinal = 0
    turn_ids: dict[str, None] = {}
    started_turn_seq: dict[str, int] = {}
    ended_turn_seq: dict[str, int] = {}
    turn_event_seq = 0
    active_turn_id = ""
    active_turn_started_at = 0.0
    last_turn_id = ""
    last_turn_started_at = 0.0
    rollout_runs = 0
    status = "preparing"
    conclusion = ""
    tokens = {"input": 0, "output": 0, "cache_read": 0, "total": 0}
    steps: list[dict[str, Any]] = []
    step_by_call: dict[str, dict[str, Any]] = {}

    # Build chronological conversation turns for R5 detail view.
    turns: list[dict[str, Any]] = []
    current_agent: dict[str, Any] | None = None
    call_to_tc: dict[str, dict[str, Any]] = {}
    last_assistant_text = ""

    def flush_agent() -> None:
        nonlocal current_agent
        if current_agent is None:
            return
        if current_agent["body"] or current_agent["thinking"] or current_agent["tool_calls"]:
            turns.append(current_agent)
        current_agent = None

    def ensure_agent(at_ts: int) -> dict[str, Any]:
        nonlocal current_agent
        if current_agent is None:
            current_agent = {
                "role": "agent",
                "status": "done",
                "body": "",
                "thinking": [],
                "tool_calls": [],
                "started_at": at_ts,
                "ended_at": at_ts,
            }
        current_agent["ended_at"] = max(current_agent["ended_at"], at_ts)
        return current_agent

    for raw_line in raw_bytes.splitlines():
        line = raw_line.decode("utf-8", errors="replace")
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if not isinstance(row, dict):
            continue
        ts_exact = float(epoch_seconds(row.get("timestamp")) or 0.0)
        ts = int(ts_exact)
        if ts:
            last_activity_at = max(last_activity_at, ts)
        ordinal = row.get("ordinal")
        if isinstance(ordinal, int):
            last_ordinal = max(last_ordinal, ordinal)
        rtype = row.get("type")
        pl = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        turn_id = str(pl.get("turn_id") or pl.get("turnId") or "").strip()
        if turn_id and rtype in {"turn_context", "event_msg"}:
            turn_ids[turn_id] = None

        if rtype == "session_meta":
            src = pl.get("source")
            sub = src.get("subagent") if isinstance(src, dict) else None
            spawn = sub.get("thread_spawn") if isinstance(sub, dict) else {}
            spawn = spawn if isinstance(spawn, dict) else {}
            meta = {
                "thread_id": str(pl.get("id") or ""),
                "parent_thread_id": str(pl.get("parent_thread_id") or spawn.get("parent_thread_id") or ""),
                "name": str(pl.get("agent_nickname") or spawn.get("agent_nickname") or spawn.get("agent_path") or "").strip(),
                "agent_path": str(spawn.get("agent_path") or "").strip(),
                "role": str(pl.get("agent_role") or spawn.get("agent_role") or "").strip(),
                "depth": int(spawn.get("depth") or 1),
                "cwd": str(pl.get("cwd") or ""),
                "originator": str(pl.get("originator") or ""),
            }
            s_ts = int(epoch_seconds(pl.get("timestamp") or row.get("timestamp")) or 0)
            if s_ts:
                started_at = s_ts
        elif rtype == "turn_context":
            if pl.get("model"):
                model = str(pl["model"])
        elif rtype == "event_msg":
            ptype = pl.get("type")
            if ptype == "task_started":
                turn_event_seq += 1
                rollout_runs += 1
                active_turn_id = turn_id
                active_turn_started_at = ts_exact
                if turn_id:
                    last_turn_id = turn_id
                    started_turn_seq.setdefault(turn_id, turn_event_seq)
                last_turn_started_at = ts_exact
                status = "running"
                ended_at = 0
            elif ptype == "task_complete":
                turn_event_seq += 1
                ended_tid = turn_id or active_turn_id
                if ended_tid:
                    last_turn_id = ended_tid
                    ended_turn_seq[ended_tid] = turn_event_seq
                active_turn_id = ""
                active_turn_started_at = 0.0
                status = "completed"
                ended_at = ts or last_activity_at
                msg = str(pl.get("last_agent_message") or "").strip()
                if msg:
                    conclusion = msg
            elif ptype == "turn_aborted":
                turn_event_seq += 1
                ended_tid = turn_id or active_turn_id
                if ended_tid:
                    last_turn_id = ended_tid
                    ended_turn_seq[ended_tid] = turn_event_seq
                active_turn_id = ""
                active_turn_started_at = 0.0
                status = "interrupted"
                ended_at = ts or last_activity_at
            elif ptype == "token_count":
                info = pl.get("info") if isinstance(pl.get("info"), dict) else {}
                total_u = info.get("total_token_usage") if isinstance(info.get("total_token_usage"), dict) else {}
                if total_u:
                    tokens = {
                        "input": int(total_u.get("input_tokens") or 0),
                        "output": int(total_u.get("output_tokens") or 0),
                        "cache_read": int(total_u.get("cached_input_tokens") or 0),
                        "total": int(total_u.get("total_tokens") or 0),
                    }
        elif rtype == "response_item":
            ptype = pl.get("type")
            if ptype == "message":
                role = pl.get("role")
                parts = []
                for blk in pl.get("content") or []:
                    if isinstance(blk, dict) and blk.get("type") in ("input_text", "output_text", "text") and blk.get("text"):
                        parts.append(str(blk["text"]))
                text = "\n\n".join(parts).strip()
                if role == "user":
                    if not _is_boilerplate(text):
                        if not task:
                            task = text
                        flush_agent()
                        turns.append({
                            "role": "owner",
                            "status": "done",
                            "body": text[:TURN_BODY_MAX],
                            "thinking": [],
                            "tool_calls": [],
                            "started_at": ts or started_at,
                            "ended_at": ts or started_at,
                        })
                elif role == "assistant" and text:
                    last_assistant_text = text
                    ag = ensure_agent(ts or last_activity_at)
                    ag["body"] = (ag["body"] + "\n\n" + text).strip()[:TURN_BODY_MAX] if ag["body"] else text[:TURN_BODY_MAX]
                    if status == "preparing":
                        status = "running"
            elif ptype == "reasoning":
                parts = []
                for s in pl.get("summary") or []:
                    if isinstance(s, dict) and s.get("text"):
                        parts.append(str(s["text"]).strip())
                rtext = "\n".join(p for p in parts if p).strip()
                if rtext:
                    ag = ensure_agent(ts or last_activity_at)
                    if not ag["thinking"] or ag["thinking"][-1] != rtext:
                        ag["thinking"].append(rtext[:2000])
                if status == "preparing":
                    status = "running"
            elif ptype in ("function_call", "custom_tool_call"):
                cname = str(pl.get("name") or "tool")
                cid = str(pl.get("call_id") or pl.get("id") or f"call-{len(steps)}")
                raw_input = pl.get("arguments") if ptype == "function_call" else pl.get("input")
                detail = _tool_summary(cname, raw_input)
                step_entry = {
                    "name": cname,
                    "detail": detail,
                    "at": ts or last_activity_at,
                    "status": "running",
                }
                steps.append(step_entry)
                step_by_call[cid] = step_entry
                tc = {
                    "id": cid,
                    "name": cname,
                    "detail": detail,
                    "status": "running",
                    "at": ts or last_activity_at,
                    "output": "",
                    "error": False,
                }
                call_to_tc[cid] = tc
                ag = ensure_agent(ts or last_activity_at)
                ag["tool_calls"].append(tc)
                if status == "preparing":
                    status = "running"
            elif ptype in ("function_call_output", "custom_tool_call_output"):
                cid = str(pl.get("call_id") or "")
                out_raw = pl.get("output")
                out_str = out_raw if isinstance(out_raw, str) else json.dumps(out_raw, ensure_ascii=False) if out_raw is not None else ""
                is_err = bool(re.search(r"Process exited with code [1-9]|Exit code:\s*[1-9]|\"error\":", out_str))
                if cid in step_by_call:
                    step_by_call[cid]["status"] = "failed" if is_err else "done"
                if cid in call_to_tc:
                    call_to_tc[cid]["status"] = "failed" if is_err else "done"
                    call_to_tc[cid]["error"] = is_err
                    if len(out_str) > TURN_OUTPUT_MAX:
                        call_to_tc[cid]["output"] = out_str[:TURN_OUTPUT_MAX] + f"\n…（已截断，总长 {len(out_str)} 字）"
                    else:
                        call_to_tc[cid]["output"] = out_str

    flush_agent()
    if status == "completed" and not conclusion and last_assistant_text:
        conclusion = last_assistant_text
    if status in ACTIVE_STATUSES and turns and turns[-1]["role"] == "agent":
        turns[-1]["status"] = "running"
    elif status == "completed" and conclusion and (not turns or turns[-1]["role"] != "agent" or conclusion[:120] not in turns[-1]["body"]):
        turns.append({
            "role": "agent",
            "status": "done",
            "body": conclusion[:TURN_BODY_MAX],
            "thinking": [],
            "tool_calls": [],
            "started_at": ended_at or last_activity_at,
            "ended_at": ended_at or last_activity_at,
        })

    if len(turns) > MAX_TURNS_SYNCED:
        turns = [turns[0], *turns[-(MAX_TURNS_SYNCED - 1):]]
    # Keep each turn compact (<60 KB) and NUL-free for Postgres JSONB & 1 MiB web sync batches.
    for turn in turns:
        turn["body"] = str(turn.get("body") or "").replace("\x00", "")[:TURN_BODY_MAX]
        ths = [str(x).replace("\x00", "")[:600] for x in (turn.get("thinking") or []) if x]
        if len(ths) > 15:
            ths = ths[-15:]
        turn["thinking"] = ths
        tcs = turn.get("tool_calls") or []
        if len(tcs) > 40:
            omitted = len(tcs) - 40
            turn["tool_calls"] = [
                {"id": "omitted", "name": "info", "detail": f"（较早 {omitted} 条工具调用已省略，完整内容见本机 rollout）",
                 "status": "done", "at": tcs[0].get("at", 0), "output": "", "error": False},
                *tcs[-40:],
            ]
        out_cap = 800 if len(turn.get("tool_calls") or []) > 15 else TURN_OUTPUT_MAX
        budget = TURN_TOTAL_OUTPUT_BUDGET
        for tc in turn.get("tool_calls") or []:
            tc["detail"] = str(tc.get("detail") or "").replace("\x00", "")[:240]
            out_s = str(tc.get("output") or "").replace("\x00", "")
            limit = min(out_cap, budget)
            if len(out_s) > limit:
                out_s = (out_s[:limit] + "\n…（已截断，完整见本机 rollout）") if limit > 0 else "…（本轮工具输出较多，完整见本机 rollout）"
            tc["output"] = out_s
            budget = max(0, budget - len(out_s))

    result = {
        "meta": meta,
        "model": model,
        "model_name": model_name(model) if model else "",
        "task": " ".join(task.split())[:300] if task else "",
        "status": status,
        "started_at": started_at,
        "last_activity_at": last_activity_at,
        "ended_at": ended_at,
        "ordinal": last_ordinal,
        "turn_ids": list(turn_ids),
        "started_turn_seq": started_turn_seq,
        "ended_turn_seq": ended_turn_seq,
        "active_turn_id": active_turn_id,
        "active_turn_started_at": active_turn_started_at,
        "last_turn_id": last_turn_id or (list(turn_ids)[-1] if turn_ids else ""),
        "last_turn_started_at": last_turn_started_at,
        "rollout_runs": rollout_runs,
        "file_mtime_ns": st.st_mtime_ns,
        "file_size": st.st_size,
        "tokens": tokens,
        "recent_steps": steps[-RECENT_STEPS_MAX:],
        "step_count": len(steps),
        "conclusion": conclusion[:CONCLUSION_CARD_MAX],
        "artifacts": _extract_artifacts(conclusion),
        "turns": turns,
    }
    with _LOCK:
        if len(_PARSE_CACHE) > 128:
            _PARSE_CACHE.clear()
        _PARSE_CACHE[key] = (stamp, result)
    return result


def evaluate_subagent_transition(
    cur_status: str | None,
    incoming_status: str,
    *,
    cur_epoch: int = 0,
    incoming_epoch: int | None = None,
    is_resumed: bool = False,
    cur_active_turn: str | None = None,
    incoming_turn_id: str | None = None,
    closed_turn_ids: set[str] | frozenset[str] | tuple[str, ...] | list[str] = (),
    turn_epochs: dict[str, int] | None = None,
    explicit_close: bool = False,
    allow_fallback_reopen: bool = False,
) -> tuple[bool, int, str | None]:
    """Single source of truth for monotonic subagent state transitions across disk and ToolTrace.

    Returns ``(accepted, next_epoch, next_active_turn)``.
    """
    cur_norm = _STATUS_MAP.get(str(cur_status or ""), str(cur_status or "")) if cur_status else ""
    inc_norm = _STATUS_MAP.get(str(incoming_status or ""), str(incoming_status or "preparing"))
    cur_is_terminal = cur_norm in TERMINAL_STATUSES
    inc_is_terminal = inc_norm in TERMINAL_STATUSES
    inc_is_active = inc_norm in ACTIVE_STATUSES
    eff_epoch = cur_epoch if incoming_epoch is None else int(incoming_epoch)
    is_new_epoch = bool(is_resumed) or (incoming_epoch is not None and eff_epoch > cur_epoch)
    inc_tid = str(incoming_turn_id or "").strip() or None
    cur_tid = str(cur_active_turn or "").strip() or None
    closed = set(closed_turn_ids or ())
    t_epochs = turn_epochs or {}

    if not is_resumed and incoming_epoch is not None and eff_epoch < cur_epoch:
        return False, cur_epoch, cur_tid

    if inc_tid and not is_new_epoch:
        if inc_tid in t_epochs and int(t_epochs[inc_tid]) < cur_epoch:
            return False, cur_epoch, cur_tid
        if inc_tid in closed and not allow_fallback_reopen:
            return False, cur_epoch, cur_tid

    if is_new_epoch:
        if is_resumed:
            if cur_is_terminal or incoming_epoch is None:
                next_epoch = max(eff_epoch, cur_epoch + 1)
            else:
                next_epoch = max(eff_epoch, cur_epoch)
        else:
            next_epoch = eff_epoch
        next_active = None if inc_is_terminal else inc_tid
        return True, next_epoch, next_active

    if not cur_norm:
        next_active = None if inc_is_terminal else inc_tid
        return True, eff_epoch, next_active

    if cur_is_terminal:
        if allow_fallback_reopen and inc_is_active:
            return True, cur_epoch, inc_tid
        if inc_is_active:
            return False, cur_epoch, None
        if inc_norm != cur_norm:
            return False, cur_epoch, None
        return True, cur_epoch, None

    # Current status is active in the same epoch.
    if inc_is_active:
        if cur_tid and inc_tid and inc_tid != cur_tid:
            return False, cur_epoch, cur_tid
        return True, cur_epoch, inc_tid or cur_tid

    if inc_is_terminal:
        if cur_tid:
            if explicit_close:
                return True, cur_epoch, None
            if not inc_tid or inc_tid != cur_tid:
                return False, cur_epoch, cur_tid
        return True, cur_epoch, None

    return True, cur_epoch, cur_tid


def _save_event_locked(state_dir: Path | str, path: Path, rec: dict[str, Any]) -> None:
    if rec.get("source") == "event":
        rec["file_size"] = _sync_event_turns_locked(state_dir, rec)
    try:
        _write_json_atomic(path, rec)
    except OSError:
        pass
    _invalidate_topic_cache_locked(state_dir, rec.get("topic_id"))


def apply_event(
    state_dir: Path | str,
    *,
    topic_id: str,
    parent_thread_id: str,
    agent_id: str,
    data: dict[str, Any],
    model: str = "",
    harness: str = "",
) -> tuple[dict[str, Any] | None, bool]:
    """Validate and persist a subagent ``agent_state`` event; returns ``(record, accepted)``."""
    tid = str(agent_id or "").strip()
    if not tid or not topic_id or tid.lower() == str(parent_thread_id or "").lower():
        return None, False
    path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
    now_exact = float(time.time())
    now = int(now_exact)
    with _LOCK:
        cur = _read_json(path) or {}
        if cur.get("source") == "invited":
            return cur, False
        raw_status = str(data.get("status") or "")
        mapped = _STATUS_MAP.get(raw_status, cur.get("status") or "preparing")
        cur_status = str(cur.get("status") or "") or None
        cur_epoch = int(cur.get("run_epoch") or 0)
        raw_epoch = data.get("run_epoch")
        incoming_epoch = int(raw_epoch) if raw_epoch is not None else None
        is_resumed = bool(data.get("resumed"))
        explicit_close = bool(data.get("explicit_close")) or raw_status == "shutdown"
        # A reply received after interruption supplies evidence, not a new execution.
        if cur_status == "interrupted" and data.get("returned_at") and not is_resumed and not explicit_close:
            if cur.get("returned_at"):
                return cur, False
            conclusion = str(data.get("summary") or "").strip()[:CONCLUSION_CARD_MAX]
            if conclusion:
                cur["conclusion"] = conclusion
                cur["artifacts"] = _extract_artifacts(conclusion) or cur.get("artifacts") or []
            cur.update(returned_at=data["returned_at"], reported_to_parent_at=0)
            _save_event_locked(state_dir, path, cur)
            return cur, True
        inc_turn_id = str(data.get("turn_id") or data.get("turnId") or "").strip() or None
        cur_active_turn = str(cur.get("active_turn_id") or "").strip() or None
        closed_turns = list(cur.get("_closed_turn_ids") or ())
        turn_epochs = dict(cur.get("_turn_epochs") or {})
        allow_fallback_reopen = (
            incoming_epoch is None
            and not is_resumed
            and cur_status == "interrupted"
            and cur.get("end_reason") in _FALLBACK_SETTLE_REASONS
        )
        accepted, next_epoch, next_active_turn = evaluate_subagent_transition(
            cur_status,
            mapped,
            cur_epoch=cur_epoch,
            incoming_epoch=incoming_epoch,
            is_resumed=is_resumed,
            cur_active_turn=cur_active_turn,
            incoming_turn_id=inc_turn_id,
            closed_turn_ids=closed_turns,
            turn_epochs=turn_epochs,
            explicit_close=explicit_close,
            allow_fallback_reopen=allow_fallback_reopen,
        )
        if not accepted:
            return (cur or None), False
        # Never downgrade a rollout-verified completed status within the same epoch.
        if (
            cur.get("source") == "rollout"
            and cur.get("status") == "completed"
            and mapped in ACTIVE_STATUSES
            and next_epoch <= cur_epoch
            and not is_resumed
        ):
            return cur, False
        reopened = next_epoch > cur_epoch or is_resumed or (allow_fallback_reopen and mapped in ACTIVE_STATUSES)
        if reopened and mapped in ACTIVE_STATUSES:
            started = int(data.get("started_at") or now)
            ended = 0
        elif reopened and mapped in TERMINAL_STATUSES:
            started = int(data.get("started_at") or cur.get("started_at") or now)
            ended = int(data.get("ended_at") or now)
        else:
            started = int(data.get("started_at") or cur.get("started_at") or now)
            ended = int(data.get("ended_at") or cur.get("ended_at") or (now if mapped not in ACTIVE_STATUSES else 0))
            if mapped in ACTIVE_STATUSES:
                ended = 0
        summary = str(data.get("summary") or "").strip()
        conclusion = "" if reopened else (cur.get("conclusion") or "")
        if summary and (not conclusion or len(summary) > len(conclusion)):
            conclusion = summary[:CONCLUSION_CARD_MAX]
        incoming_name = str(data.get("agent_nickname") or data.get("name") or "").strip()
        cur_name = str(cur.get("name") or "").strip()
        if incoming_name and (_placeholder_name(cur_name, tid) or data.get("agent_nickname")):
            name = incoming_name
        else:
            name = cur_name or incoming_name or tid[:8]
        incoming_desc = str(data.get("description") or "").strip()
        cur_task = str(cur.get("task") or "").strip()
        task = incoming_desc if (incoming_desc and len(incoming_desc) > len(cur_task)) else cur_task
        incoming_model = str(data.get("model") or "").strip()
        eff_model = incoming_model or str(cur.get("model") or model or "")
        eff_model_name = model_name(eff_model) if eff_model else str(cur.get("model_name") or "")
        parent_agent_id = str(data.get("parent_id") or cur.get("parent_agent_id") or "")
        depth = int(data.get("depth") or cur.get("depth") or 1)
        if parent_agent_id and depth <= 1:
            parent_rec = _read_json(_subagents_dir(state_dir) / f"{_safe_id(parent_agent_id)}.json")
            if parent_rec:
                depth = int(parent_rec.get("depth") or 1) + 1
        rec: dict[str, Any] = {
            "thread_id": tid,
            "topic_id": str(cur.get("topic_id") or topic_id),
            "parent_thread_id": str(cur.get("parent_thread_id") or parent_thread_id or ""),
            "parent_agent_id": parent_agent_id,
            "name": name,
            "agent_path": str(data.get("name") or cur.get("agent_path") or ""),
            "role": str(data.get("role") or cur.get("role") or ""),
            "depth": depth,
            "model": eff_model,
            "model_name": eff_model_name,
            "task": task[:300],
            "rollout_path": str(data.get("rollout_path") or cur.get("rollout_path") or ""),
            "status": mapped,
            "run_epoch": next_epoch,
            "active_turn_id": next_active_turn,
            "started_at": started,
            "last_activity_at": max(int(cur.get("last_activity_at") or 0), now),
            "ended_at": ended,
            "ordinal": int(cur.get("ordinal") or 0),
            "file_mtime_ns": time.time_ns(),
            "file_size": int(cur.get("file_size") or 0),
            "tokens": cur.get("tokens") or {"input": 0, "output": 0, "cache_read": 0, "total": 0},
            "recent_steps": cur.get("recent_steps") or [],
            "step_count": int(cur.get("step_count") or 0),
            "conclusion": conclusion,
            "artifacts": _extract_artifacts(conclusion) or cur.get("artifacts") or [],
            "reported_to_parent_at": int(cur.get("reported_to_parent_at") or 0),
            "source": cur.get("source") or "event",
        }
        if data.get("last_activity_at"):
            rec["last_activity_at"] = max(int(data["last_activity_at"]), 0 if reopened else int(cur.get("last_activity_at") or 0))
        if mapped in TERMINAL_STATUSES:
            for field in ("end_reason", "returned_at", "settled_at_exact"):
                value = (None if reopened else cur.get(field)) or data.get(field)
                if value:
                    rec[field] = value
            if data.get("returned_at") and (reopened or not cur.get("returned_at")):
                rec["reported_to_parent_at"] = 0
        if data.get("usage_status") == "unreported" and not (cur.get("tokens") or {}).get("total"):
            rec["tokens"] = {"unreported": True}
        if inc_turn_id:
            turn_epochs[inc_turn_id] = next_epoch
        if mapped in TERMINAL_STATUSES:
            for finished_tid in (inc_turn_id, cur_active_turn):
                if finished_tid and finished_tid not in closed_turns:
                    closed_turns.append(finished_tid)
            if raw_status == "shutdown" or explicit_close:
                rec["end_reason"] = "close_agent"
                rec["settled_at_exact"] = now_exact
        if turn_epochs:
            rec["_turn_epochs"] = turn_epochs
        if closed_turns:
            rec["_closed_turn_ids"] = closed_turns
        prev_rollout_runs = int(cur.get("rollout_runs") or 0)
        if prev_rollout_runs:
            rec["rollout_runs"] = prev_rollout_runs
        if reopened:
            min_runs = max(
                int(cur.get("rollout_min_runs") or 0),
                prev_rollout_runs,
                1 if cur_status in TERMINAL_STATUSES else 0,
            )
            if min_runs:
                rec["rollout_min_runs"] = min_runs
        elif cur.get("rollout_min_runs"):
            rec["rollout_min_runs"] = int(cur["rollout_min_runs"])
        turn_ids = [*cur.get("rollout_task_turn_ids", ()), *data.get("turn_ids", ())]
        if inc_turn_id:
            turn_ids.append(inc_turn_id)
        if mapped in ACTIVE_STATUSES:
            rec["event_turn_id"] = inc_turn_id or ""
        if turn_ids:
            rec["rollout_task_turn_ids"] = list(dict.fromkeys(turn_ids))
            if mapped not in ACTIVE_STATUSES:
                rec["finished_turn_ids"] = rec["rollout_task_turn_ids"]
            elif cur.get("finished_turn_ids"):
                rec["finished_turn_ids"] = cur["finished_turn_ids"]
        elif cur.get("finished_turn_ids"):
            rec["finished_turn_ids"] = cur["finished_turn_ids"]
        if harness or cur.get("harness"):
            rec["harness"] = str(harness or cur.get("harness") or "")
        if cur.get("_step_ids"):
            rec["_step_ids"] = list(cur["_step_ids"])
        _save_event_locked(state_dir, path, rec)
    return rec, True


def record_event(
    state_dir: Path | str,
    *,
    topic_id: str,
    parent_thread_id: str,
    agent_id: str,
    data: dict[str, Any],
    model: str = "",
    harness: str = "",
) -> dict[str, Any] | None:
    """Persist/update a subagent record immediately when an ``agent_state`` event arrives (R1/R2/R3)."""
    rec, _accepted = apply_event(
        state_dir,
        topic_id=topic_id,
        parent_thread_id=parent_thread_id,
        agent_id=agent_id,
        data=data,
        model=model,
        harness=harness,
    )
    return rec


def record_step(
    state_dir: Path | str,
    *,
    topic_id: str,
    agent_id: str,
    step_data: dict[str, Any],
) -> dict[str, Any] | None:
    """Update an event-tracked subagent's recent_steps, step_count and turns from a child tool event."""
    tid = str(agent_id or "").strip()
    if not tid or not topic_id or not isinstance(step_data, dict):
        return None
    path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
    now = int(time.time())
    with _LOCK:
        cur = _read_json(path)
        if not cur or cur.get("source") in ("rollout", "invited"):
            return cur
        step_id = str(step_data.get("id") or "").strip()
        name = str(step_data.get("name") or "tool").strip()
        detail = str(step_data.get("detail") or "").strip()[:180]
        raw_st = str(step_data.get("status") or "running")
        st = raw_st if raw_st in ("running", "done", "failed") else "running"
        at = int(step_data.get("ended_at") or step_data.get("started_at") or now)

        seen_ids = list(cur.get("_step_ids") or [])
        step_count = int(cur.get("step_count") or 0)
        if step_id:
            if step_id not in seen_ids:
                seen_ids.append(step_id)
                if len(seen_ids) > 200:
                    seen_ids = seen_ids[-200:]
                step_count += 1
        else:
            step_count += 1

        recent = [dict(s) for s in (cur.get("recent_steps") or []) if isinstance(s, dict)]
        entry = {"name": name, "detail": detail, "at": at, "status": st}
        if step_id:
            entry["id"] = step_id
        matched = next((i for i, s in enumerate(recent) if step_id and s.get("id") == step_id), None)
        if matched is not None:
            if not detail and recent[matched].get("detail"):
                entry["detail"] = str(recent[matched]["detail"])
            recent[matched] = entry
        else:
            recent.append(entry)
            recent = recent[-RECENT_STEPS_MAX:]

        rec = dict(cur)
        rec["recent_steps"] = recent
        rec["step_count"] = max(step_count, len(recent))
        rec["last_activity_at"] = max(int(cur.get("last_activity_at") or 0), at, now)
        rec["file_mtime_ns"] = time.time_ns()
        if seen_ids:
            rec["_step_ids"] = seen_ids
        if rec.get("status") == "preparing":
            rec["status"] = "running"
        rec["file_size"] = _sync_event_turns_locked(state_dir, rec, step_entry=entry)
        try:
            _write_json_atomic(path, rec)
        except OSError:
            pass
    invalidate_topic_cache(state_dir, str(rec.get("topic_id") or topic_id))
    return rec


def record_note(
    state_dir: Path | str,
    *,
    topic_id: str,
    agent_id: str,
    text: str,
) -> dict[str, Any] | None:
    """Append a child progress_note to an event-tracked subagent's activity and turns."""
    tid = str(agent_id or "").strip()
    body = str(text or "").strip()
    if not tid or not topic_id or not body:
        return None
    path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
    now = int(time.time())
    with _LOCK:
        cur = _read_json(path)
        if not cur or cur.get("source") in ("rollout", "invited"):
            return cur
        rec = dict(cur)
        rec["last_activity_at"] = max(int(cur.get("last_activity_at") or 0), now)
        rec["file_mtime_ns"] = time.time_ns()
        rec["file_size"] = _sync_event_turns_locked(state_dir, rec, note_text=body)
        try:
            _write_json_atomic(path, rec)
        except OSError:
            pass
    invalidate_topic_cache(state_dir, str(rec.get("topic_id") or topic_id))
    return rec


def record_usage(
    state_dir: Path | str,
    *,
    topic_id: str,
    agents_usage: dict[str, Any],
) -> None:
    """Update event-tracked subagents' token totals from a ``subtask_usage`` event."""
    if not topic_id or not isinstance(agents_usage, dict):
        return
    touched = False
    now = int(time.time())
    for raw_tid, row in agents_usage.items():
        tid = str(raw_tid or "").strip()
        if not tid or not isinstance(row, dict):
            continue
        inp = int(row.get("input_tokens") or 0)
        out = int(row.get("output_tokens") or 0)
        cache_read = int(row.get("cache_read_tokens") or 0)
        total = inp + out
        if total <= 0 and cache_read <= 0:
            continue
        path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
        with _LOCK:
            cur = _read_json(path)
            if not cur or cur.get("source") in ("rollout", "invited"):
                continue
            prev_tok = cur.get("tokens") if isinstance(cur.get("tokens"), dict) else {}
            new_tok = {
                "input": max(int(prev_tok.get("input") or 0), inp),
                "output": max(int(prev_tok.get("output") or 0), out),
                "cache_read": max(int(prev_tok.get("cache_read") or 0), cache_read),
                "total": max(int(prev_tok.get("total") or 0), total),
            }
            if new_tok == prev_tok:
                continue
            rec = dict(cur)
            rec["tokens"] = new_tok
            rec["last_activity_at"] = max(int(cur.get("last_activity_at") or 0), now)
            rec["file_mtime_ns"] = time.time_ns()
            try:
                _write_json_atomic(path, rec)
                touched = True
            except OSError:
                pass
    if touched:
        invalidate_topic_cache(state_dir, topic_id)


ORPHAN_GRACE_SECONDS = 30
_DEFAULT_ORPHAN_REASON = "父话题已无在跑任务，子 Agent 未收到结束事件，已自动标记中断"
_FALLBACK_SETTLE_REASONS = frozenset({"web_stop", "turn_stopped", "turn_finished", "orphan"})


def _capture_rollout_settle_snapshots(candidates: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Read child turns outside _LOCK, refreshing a stale index at most once per batch."""
    snapshots: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] | None = None
    forced_scan = False
    for rec in candidates:
        tid = str(rec.get("thread_id") or "").strip()
        if not tid or tid in snapshots:
            continue
        rpath = str(rec.get("rollout_path") or "").strip()
        harness = str(rec.get("harness") or "").lower()
        if harness and harness != "codex" and rec.get("source") != "rollout":
            continue
        if not rpath:
            if by_id is None:
                try:
                    _, by_id = _scan_codex_subagents()
                except OSError:
                    by_id = {}
            meta = by_id.get(tid) if by_id else None
            if not meta and not forced_scan:
                forced_scan = True
                try:
                    _, by_id = _scan_codex_subagents(force=True)
                except TypeError:
                    try:
                        _, by_id = _scan_codex_subagents()
                    except OSError:
                        by_id = {}
                except OSError:
                    by_id = {}
                meta = by_id.get(tid) if by_id else None
            if meta:
                rpath = str(meta.get("rollout_path") or "").strip()
        if not rpath:
            continue
        try:
            parsed = parse_rollout(rpath)
        except (OSError, ValueError):
            parsed = None
        if parsed is not None:
            snapshots[tid] = parsed
    return snapshots


def _apply_settle_snapshot(
    rec: dict[str, Any],
    snapshot: dict[str, Any] | None,
    now_exact: float | None = None,
) -> None:
    snapshot = snapshot or {}
    rec["settled_rollout_turn_ids"] = list(dict.fromkeys([
        *rec.get("rollout_task_turn_ids", ()), *snapshot.get("turn_ids", ()),
    ]))
    # Prefer the live event's turn_id; when absent, fall back to the rollout's active_turn_id
    # as long as it is not already recorded as a previously finished turn.
    event_tid = rec.pop("event_turn_id", "")
    active_tid = str(rec.get("active_turn_id") or "").strip()
    current = event_tid or active_tid or snapshot.get("active_turn_id", "")
    finished = set(rec.get("finished_turn_ids") or ()) | set(rec.get("_closed_turn_ids") or ())
    rec["settled_turn_id"] = "" if current in finished else current
    rec["settled_at_exact"] = float(time.time() if now_exact is None else now_exact)
    rec["finished_turn_ids"] = rec["settled_rollout_turn_ids"]
    rec["rollout_task_turn_ids"] = rec["settled_rollout_turn_ids"]
    if active_tid:
        closed = list(rec.get("_closed_turn_ids") or ())
        if active_tid not in closed:
            closed.append(active_tid)
        rec["_closed_turn_ids"] = closed
    rec["active_turn_id"] = None
    if snapshot.get("rollout_runs"):
        rec["rollout_runs"] = max(int(rec.get("rollout_runs") or 0), int(snapshot["rollout_runs"]))


def reconcile_orphan_subagents(
    state_dir: Path | str,
    *,
    live_topics: set[str] | frozenset[str] | None = None,
    topic_id: str | None = None,
    grace_seconds: int = ORPHAN_GRACE_SECONDS,
    now: int | None = None,
    reason: str = "",
    include_rollout: bool = False,
    end_reason: str = "orphan",
    log=None,
) -> list[str]:
    """Mark stale non-invited subagents as interrupted when their parent topic has no live job.

    By default (``include_rollout=False``, used by cold-start recovery and passive web sync), only
    non-Codex ``source == "event"`` records are reconciled so native Codex/rollout subagents stay
    untouched until an explicit parent turn end or Stop fallback (``include_rollout=True``).
    Never touches invited subagents (owned by invited_subagents/recover_orphan_invites), topics in
    live_topics, or records within grace_seconds of their last activity. Performs local disk I/O only.
    """
    now_exact = float(time.time() if now is None else now)
    now_ts = int(now_exact)
    _meta, _by_topic, active_topics = _load_persisted_meta(state_dir)
    if topic_id is not None:
        if topic_id not in active_topics:
            return []
        target_topics = [topic_id]
    else:
        if not active_topics:
            return []
        target_topics = sorted(active_topics)
    candidates = [
        rec for tid in target_topics
        for rec in list_persisted(state_dir, tid)
    ]
    note = reason or _DEFAULT_ORPHAN_REASON
    allowed_sources = ("event", "rollout") if include_rollout else ("event",)
    eligible_snaps = [
        rec_snap for rec_snap in candidates
        if rec_snap.get("source") in allowed_sources
        and rec_snap.get("status") in ACTIVE_STATUSES
        and (include_rollout or str(rec_snap.get("harness") or "").lower() != "codex")
    ]
    rollout_snaps = _capture_rollout_settle_snapshots(eligible_snaps) if include_rollout and eligible_snaps else {}
    closed: list[str] = []
    touched_topics: set[str] = set()
    for rec_snap in eligible_snaps:
        rec_topic = str(rec_snap.get("topic_id") or "")
        if live_topics is not None and rec_topic in live_topics:
            continue
        if grace_seconds > 0:
            last_ts = int(rec_snap.get("last_activity_at") or rec_snap.get("started_at") or 0)
            if last_ts > 0 and (now_ts - last_ts) < grace_seconds:
                continue
        tid = str(rec_snap.get("thread_id") or "").strip()
        if not tid:
            continue
        path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
        with _LOCK:
            cur = _read_json(path)
            if (
                not cur
                or cur.get("source") not in allowed_sources
                or cur.get("status") not in ACTIVE_STATUSES
                or (not include_rollout and str(cur.get("harness") or "").lower() == "codex")
            ):
                continue
            cur_topic = str(cur.get("topic_id") or "")
            if topic_id is not None and cur_topic != topic_id:
                continue
            if live_topics is not None and cur_topic in live_topics:
                continue
            if grace_seconds > 0:
                last_ts = int(cur.get("last_activity_at") or cur.get("started_at") or 0)
                if last_ts > 0 and (now_ts - last_ts) < grace_seconds:
                    continue
            rec = dict(cur)
            rec["status"] = "interrupted"
            rec["ended_at"] = int(rec.get("ended_at") or now_ts)
            rec["last_activity_at"] = max(int(cur.get("last_activity_at") or 0), now_ts)
            rec["end_reason"] = end_reason or "orphan"
            _apply_settle_snapshot(rec, rollout_snaps.get(tid), now_exact)
            if not rec.get("conclusion"):
                rec["conclusion"] = note
            for step in rec.get("recent_steps") or []:
                if isinstance(step, dict) and step.get("status") == "running":
                    step["status"] = "failed"
            if rec.get("source") == "event":
                rec["file_mtime_ns"] = time.time_ns()
                rec["file_size"] = _sync_event_turns_locked(state_dir, rec)
            try:
                _write_json_atomic(path, rec)
                closed.append(tid)
                touched_topics.add(cur_topic)
            except OSError:
                pass
    for touched_tid in touched_topics:
        invalidate_topic_cache(state_dir, touched_tid)
    if closed and log is not None:
        log(f"orphan event subagents marked interrupted count={len(closed)} topics={len(touched_topics)}")
    return closed


def finish_turn_subagents(
    state_dir: Path | str,
    *,
    topic_id: str,
    agent_ids: list[str] | tuple[str, ...] | set[str],
    stopped: bool = False,
    end_reason: str = "",
) -> dict[str, dict]:
    """Close active children, returning the same settlement to the execution trace."""
    settled = {}
    if not topic_id or not agent_ids:
        return settled
    now_exact = float(time.time())
    now = int(now_exact)
    target_status = "interrupted" if stopped else "completed"
    eff_end_reason = end_reason or ("turn_stopped" if stopped else "turn_finished")
    rollout_snaps: dict[str, dict[str, Any]] = {}
    if target_status == "interrupted":
        active_snaps = []
        for raw_tid in agent_ids:
            tid = str(raw_tid or "").strip()
            if not tid:
                continue
            cur_snap = _read_json(_subagents_dir(state_dir) / f"{_safe_id(tid)}.json")
            if (
                cur_snap
                and cur_snap.get("source") != "invited"
                and str(cur_snap.get("topic_id") or "") == topic_id
                and cur_snap.get("status") in ACTIVE_STATUSES
            ):
                active_snaps.append(cur_snap)
        if active_snaps:
            rollout_snaps = _capture_rollout_settle_snapshots(active_snaps)
    touched = False
    for raw_tid in agent_ids:
        tid = str(raw_tid or "").strip()
        if not tid:
            continue
        path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
        with _LOCK:
            cur = _read_json(path)
            if (
                not cur
                or cur.get("source") == "invited"
                or str(cur.get("topic_id") or "") != topic_id
                or cur.get("status") not in ACTIVE_STATUSES
            ):
                continue
            rec = dict(cur)
            rec["status"] = target_status
            rec["ended_at"] = int(rec.get("ended_at") or now)
            rec["last_activity_at"] = max(int(cur.get("last_activity_at") or 0), now)
            if target_status == "interrupted":
                rec["end_reason"] = eff_end_reason
                _apply_settle_snapshot(rec, rollout_snaps.get(tid), now_exact)
            else:
                active_tid = str(rec.get("active_turn_id") or "").strip()
                if active_tid:
                    closed = list(rec.get("_closed_turn_ids") or ())
                    if active_tid not in closed:
                        closed.append(active_tid)
                    rec["_closed_turn_ids"] = closed
                rec["active_turn_id"] = None
            for step in rec.get("recent_steps") or []:
                if isinstance(step, dict) and step.get("status") == "running":
                    step["status"] = "failed" if stopped else "done"
            if rec.get("source") == "event":
                rec["file_mtime_ns"] = time.time_ns()
                rec["file_size"] = _sync_event_turns_locked(state_dir, rec)
            try:
                _write_json_atomic(path, rec)
                settled[tid] = {k: rec[k] for k in ("status", "end_reason", "ended_at", "last_activity_at", "run_epoch")
                                if k in rec}
                touched = True
            except OSError:
                pass
    if touched:
        invalidate_topic_cache(state_dir, topic_id)
    return settled


def _merge_rollout_record(
    state_dir: Path | str,
    topic_id: str,
    meta: dict[str, Any],
    parsed: dict[str, Any],
    *,
    parent_agent_id: str = "",
) -> dict[str, Any]:
    tid = meta["thread_id"]
    path = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
    with _LOCK:
        cur = _read_json(path) or {}
        name = meta.get("name") or cur.get("name") or tid[:8]
        conclusion = parsed.get("conclusion") or cur.get("conclusion") or ""
        parsed_status = str(parsed.get("status") or cur.get("status") or "preparing")
        parsed_mtime = int(parsed.get("file_mtime_ns") or 0)
        parsed_size = int(parsed.get("file_size") or 0)
        parsed_turn_ids = parsed["turn_ids"]
        parsed_runs = int(parsed.get("rollout_runs") or 0)
        known = tuple(cur.get("settled_rollout_turn_ids") or ())
        active = str(parsed.get("active_turn_id") or "").strip()
        last_tid = str(parsed.get("last_turn_id") or "").strip()
        rollout_tid = (active or last_tid) or None
        settled_tid = str(cur.get("settled_turn_id") or "")
        settled_exact = float(cur.get("settled_at_exact") or 0.0)
        active_started_at = float(parsed.get("active_turn_started_at") or 0.0)
        last_started_at = float(parsed.get("last_turn_started_at") or active_started_at or 0.0)
        cur_status = str(cur.get("status") or "") or None
        cur_epoch = int(cur.get("run_epoch") or 0)
        cur_active_turn = str(cur.get("active_turn_id") or "").strip() or None
        turn_epochs = dict(cur.get("_turn_epochs") or {})
        closed_turns = list(cur.get("_closed_turn_ids") or ())
        closed_set = set(closed_turns)

        is_fallback_settled = (
            cur_status == "interrupted"
            and cur.get("end_reason") in _FALLBACK_SETTLE_REASONS
        )
        has_new_start = (
            is_fallback_settled
            and bool(active)
            and active not in known
            and active not in closed_set
            and (
                (bool(settled_tid) and settled_tid in known)
                or (settled_exact > 0.0 and active_started_at > settled_exact)
            )
        )
        has_new_finished_turn = (
            is_fallback_settled
            and not active
            and parsed_status in TERMINAL_STATUSES
            and bool(rollout_tid)
            and rollout_tid not in known
            and rollout_tid not in closed_set
            and rollout_tid not in turn_epochs
            and (
                (bool(settled_tid) and settled_tid in known)
                or (settled_exact > 0.0 and last_started_at > settled_exact)
            )
        )

        min_runs = int(cur.get("rollout_min_runs") or 0)
        cur_runs = int(cur.get("rollout_runs") or 0)
        pos_by_tid = {t: idx for idx, t in enumerate(parsed_turn_ids)}
        rollout_tid_pos = pos_by_tid.get(rollout_tid, -1) if rollout_tid else -1
        parsed_started_seq = parsed.get("started_turn_seq") or {}
        parsed_ended_seq = parsed.get("ended_turn_seq") or {}
        rollout_start_seq = int(parsed_started_seq.get(rollout_tid) or 0) if rollout_tid else 0
        cur_epoch_tids = {t for t, ep in turn_epochs.items() if int(ep) == cur_epoch}
        if cur_active_turn:
            cur_epoch_tids.add(cur_active_turn)
        after_cur_epoch_turn = (
            bool(cur_epoch_tids)
            and rollout_tid_pos >= 0
            and any(t in pos_by_tid and pos_by_tid[t] < rollout_tid_pos for t in cur_epoch_tids)
        )
        is_explicit_close = cur.get("end_reason") == "close_agent"
        close_cleared = (not is_explicit_close) or (settled_exact > 0.0 and last_started_at > settled_exact)
        rollout_tid_is_fresh = (
            bool(rollout_tid)
            and rollout_tid != cur_active_turn
            and rollout_tid not in closed_set
            and rollout_tid not in turn_epochs
            and rollout_tid not in known
        )
        # Distinct from lagging old-turn rollouts: prove a genuine next turn from the rollout itself
        # either after a persisted normal terminal turn, or when polling crossed from an active turn A
        # directly past A's explicit terminal event (task_complete/turn_aborted) into B's task_started.
        terminal_has_next_turn = (
            cur_status in TERMINAL_STATUSES
            and (
                after_cur_epoch_turn
                or (not cur_epoch_tids and cur.get("source") == "rollout" and cur_runs > 0)
            )
        )
        active_crossed_ended_turn = (
            cur_status in ACTIVE_STATUSES
            and bool(cur_active_turn)
            and cur_active_turn in parsed_ended_seq
            and rollout_start_seq > int(parsed_ended_seq[cur_active_turn])
        )
        has_proven_next_turn = (
            not is_fallback_settled
            and close_cleared
            and rollout_tid_is_fresh
            and rollout_start_seq > 0
            and parsed_runs > max(cur_runs, min_runs)
            and (terminal_has_next_turn or active_crossed_ended_turn)
        )

        if rollout_tid and rollout_tid in turn_epochs:
            rollout_epoch = int(turn_epochs[rollout_tid])
        elif has_proven_next_turn:
            rollout_epoch = cur_epoch + 1
        elif has_new_start or has_new_finished_turn:
            rollout_epoch = cur_epoch
        elif cur_epoch > 0 and min_runs > 0 and parsed_runs <= min_runs:
            rollout_epoch = cur_epoch - 1
        elif cur_epoch > 0 and rollout_tid is None:
            rollout_epoch = cur_epoch - 1
        else:
            rollout_epoch = cur_epoch

        # Single source of truth: rollout sync delegates status/epoch decisions to evaluate_subagent_transition
        # so lagging rollout files (including an older terminal turn) cannot overwrite a newer epoch or terminal status.
        accepted, next_epoch, next_active_turn = evaluate_subagent_transition(
            cur_status,
            parsed_status,
            cur_epoch=cur_epoch,
            incoming_epoch=rollout_epoch,
            is_resumed=(has_new_finished_turn or has_proven_next_turn),
            cur_active_turn=cur_active_turn,
            incoming_turn_id=rollout_tid,
            closed_turn_ids=closed_set,
            turn_epochs=turn_epochs,
            allow_fallback_reopen=has_new_start,
        )
        keep_cur = not accepted and cur_status is not None
        eff_status = cur_status if keep_cur else parsed_status
        eff_epoch = cur_epoch if keep_cur else next_epoch
        eff_active_turn = (
            cur_active_turn
            if keep_cur
            else (next_active_turn or active or None)
        ) if eff_status in ACTIVE_STATUSES else None
        # Same-epoch, same-terminal-status rollout sync may still enrich conclusion/steps/timestamps without changing status.
        enrich_same_terminal = (
            keep_cur
            and rollout_epoch == cur_epoch
            and cur_status in TERMINAL_STATUSES
            and parsed_status == cur_status
        )
        preserve_cur_view = keep_cur and not enrich_same_terminal
        is_older_epoch_rollout = preserve_cur_view and rollout_epoch < cur_epoch
        keep_cur_active = preserve_cur_view and cur_status in ACTIVE_STATUSES
        keep_stopped = preserve_cur_view and is_fallback_settled

        if not keep_cur and rollout_tid:
            if has_proven_next_turn:
                for ended_tid, end_seq in parsed_ended_seq.items():
                    if ended_tid != rollout_tid and int(end_seq) < rollout_start_seq:
                        if ended_tid not in closed_set:
                            closed_turns.append(ended_tid)
                            closed_set.add(ended_tid)
                        turn_epochs.setdefault(ended_tid, cur_epoch)
            turn_epochs[rollout_tid] = eff_epoch
            if eff_status in TERMINAL_STATUSES and rollout_tid not in closed_set:
                closed_turns.append(rollout_tid)
                closed_set.add(rollout_tid)

        raw_steps = (
            (cur.get("recent_steps") or [])
            if is_older_epoch_rollout
            else (cur.get("recent_steps") or parsed.get("recent_steps") or [])
            if preserve_cur_view
            else (parsed.get("recent_steps") or cur.get("recent_steps") or [])
        )
        recent_steps = [
            ({**s, "status": "failed"} if keep_stopped and isinstance(s, dict) and s.get("status") == "running" else s)
            for s in raw_steps
        ]
        eff_conclusion = (
            str(cur.get("conclusion") or "")[:CONCLUSION_CARD_MAX]
            if is_older_epoch_rollout
            else (cur.get("conclusion") or conclusion)[:CONCLUSION_CARD_MAX]
            if preserve_cur_view
            else conclusion[:CONCLUSION_CARD_MAX]
        )
        eff_artifacts = (
            list(cur.get("artifacts") or [])
            if is_older_epoch_rollout
            else (cur.get("artifacts") or parsed.get("artifacts") or _extract_artifacts(conclusion))
            if preserve_cur_view
            else (parsed.get("artifacts") or cur.get("artifacts") or _extract_artifacts(conclusion))
        )
        eff_step_count = (
            int(cur.get("step_count") or 0)
            if is_older_epoch_rollout
            else int(cur.get("step_count") or parsed.get("step_count") or 0)
            if preserve_cur_view
            else int(parsed.get("step_count") or cur.get("step_count") or 0)
        )
        rec: dict[str, Any] = {
            "thread_id": tid,
            "topic_id": str(cur.get("topic_id") or topic_id),
            "parent_thread_id": str(meta.get("parent_thread_id") or cur.get("parent_thread_id") or ""),
            "parent_agent_id": str(parent_agent_id or cur.get("parent_agent_id") or ""),
            "name": name,
            "agent_path": str(meta.get("agent_path") or cur.get("agent_path") or ""),
            "role": str(meta.get("role") or cur.get("role") or ""),
            "depth": int(meta.get("depth") or cur.get("depth") or 1),
            "model": str(parsed.get("model") or cur.get("model") or ""),
            "model_name": str(parsed.get("model_name") or cur.get("model_name") or ""),
            "task": str(parsed.get("task") or cur.get("task") or ""),
            "rollout_path": str(meta.get("rollout_path") or cur.get("rollout_path") or ""),
            "status": eff_status,
            "run_epoch": eff_epoch,
            "active_turn_id": eff_active_turn,
            "started_at": int(cur.get("started_at") or parsed.get("started_at") or meta.get("started_at") or 0) if (keep_cur_active or is_older_epoch_rollout) else int(parsed.get("started_at") or meta.get("started_at") or cur.get("started_at") or 0),
            "last_activity_at": int(cur.get("last_activity_at") or 0) if preserve_cur_view else int(parsed.get("last_activity_at") or cur.get("last_activity_at") or 0),
            "ended_at": 0 if keep_cur_active else (int(cur.get("ended_at") or 0) if preserve_cur_view else (0 if eff_status in ACTIVE_STATUSES else int(parsed.get("ended_at") or cur.get("ended_at") or 0))),
            "ordinal": int(parsed.get("ordinal") or cur.get("ordinal") or 0),
            "rollout_task_turn_ids": list(dict.fromkeys([*cur.get("rollout_task_turn_ids", ()), *parsed_turn_ids])),
            "rollout_runs": max(int(cur.get("rollout_runs") or 0), parsed_runs),
            "file_mtime_ns": parsed_mtime,
            "file_size": parsed_size,
            "tokens": parsed.get("tokens") or cur.get("tokens") or {"input": 0, "output": 0, "cache_read": 0, "total": 0},
            "recent_steps": recent_steps,
            "step_count": eff_step_count,
            "conclusion": eff_conclusion,
            "artifacts": eff_artifacts,
            "reported_to_parent_at": int(cur.get("reported_to_parent_at") or 0),
            "source": "rollout",
        }
        if cur.get("harness"):
            rec["harness"] = str(cur["harness"])
        if turn_epochs:
            rec["_turn_epochs"] = turn_epochs
        if closed_turns:
            rec["_closed_turn_ids"] = closed_turns
        eff_min_runs = max(min_runs, cur_runs, 1) if (eff_epoch > cur_epoch) else min_runs
        if eff_min_runs and (preserve_cur_view or eff_epoch > 0):
            rec["rollout_min_runs"] = eff_min_runs
        if eff_epoch == cur_epoch and eff_status == cur_status and eff_status in TERMINAL_STATUSES:
            for field in ("end_reason", "returned_at", "settled_at_exact"):
                if cur.get(field):
                    rec[field] = cur[field]
        if keep_cur and cur.get("end_reason"):
            rec["end_reason"] = str(cur["end_reason"])
            rec["settled_rollout_turn_ids"] = list(known)
            rec["settled_turn_id"] = cur.get("settled_turn_id", "")
            if settled_exact > 0.0:
                rec["settled_at_exact"] = settled_exact
        elif parsed_status in ACTIVE_STATUSES and "event_turn_id" in cur:
            rec["event_turn_id"] = cur["event_turn_id"]
        if cur.get("finished_turn_ids"):
            rec["finished_turn_ids"] = cur["finished_turn_ids"]
        changed = any(
            cur.get(k) != rec.get(k)
            for k in ("status", "run_epoch", "active_turn_id", "ordinal", "file_mtime_ns", "file_size", "conclusion", "name", "model", "task")
        )
        if changed or not path.exists():
            try:
                _write_json_atomic(path, rec)
            except OSError:
                pass
        return rec


def _read_persisted_record(path: Path, st: os.stat_result | None = None) -> dict[str, Any] | None:
    try:
        st = st if st is not None else path.stat()
    except OSError:
        return None
    stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
    key = str(path)
    with _LOCK:
        cached = _PERSISTED_FILE_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            _PERSISTED_FILE_CACHE.move_to_end(key)
            return dict(cached[1]) if cached[1] is not None else None
    rec = _read_json(path)
    if not rec or not rec.get("thread_id"):
        rec = None
    with _LOCK:
        _PERSISTED_FILE_CACHE[key] = (stamp, rec)
        _PERSISTED_FILE_CACHE.move_to_end(key)
        while len(_PERSISTED_FILE_CACHE) > _PERSISTED_FILE_CACHE_MAX:
            _PERSISTED_FILE_CACHE.popitem(last=False)
    return dict(rec) if rec is not None else None


def _load_persisted_meta(
    state_dir: Path | str,
) -> tuple[dict[str, tuple[int, int, int, str, str, int, str]], dict[str, list[str]], set[str]]:
    """Lightweight incremental index of ``<state_dir>/subagents/*.json``: only changed files are re-read."""
    s_str = str(state_dir)
    sdir = _subagents_dir(state_dir)
    try:
        dir_st = os.stat(sdir)
        dir_stamp = (dir_st.st_ino, dir_st.st_mtime_ns)
    except OSError:
        with _LOCK:
            _PERSISTED_DIR_CACHE.pop(s_str, None)
        return {}, {}, set()
    with _LOCK:
        cached = _PERSISTED_DIR_CACHE.get(s_str)
        if cached is not None and cached[0] == dir_stamp:
            return cached[1], cached[2], cached[3]
    with _META_REFRESH_LOCK:
        try:
            dir_st = os.stat(sdir)
            dir_stamp = (dir_st.st_ino, dir_st.st_mtime_ns)
        except OSError:
            with _LOCK:
                _PERSISTED_DIR_CACHE.pop(s_str, None)
            return {}, {}, set()
        with _LOCK:
            cached = _PERSISTED_DIR_CACHE.get(s_str)
            if cached is not None and cached[0] == dir_stamp:
                return cached[1], cached[2], cached[3]
            prev_files = dict(cached[1]) if cached is not None else {}
        try:
            entries = list(os.scandir(sdir))
        except OSError:
            return {}, {}, set()
        files: dict[str, tuple[int, int, int, str, str, int, str]] = {}
        for entry in entries:
            name = entry.name
            if not name.endswith(".json") or name.endswith(".turns.json") or name.startswith("."):
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            prev = prev_files.get(name)
            if prev is not None and prev[0] == st.st_ino and prev[1] == st.st_mtime_ns and prev[2] == st.st_size:
                files[name] = prev
                continue
            rec = _read_json(Path(entry.path))
            if not rec or not rec.get("thread_id") or self_reference(rec):
                continue
            files[name] = (
                st.st_ino,
                st.st_mtime_ns,
                st.st_size,
                str(rec.get("topic_id") or ""),
                str(rec.get("status") or ""),
                int(rec.get("started_at") or 0),
                str(rec.get("thread_id") or ""),
            )
        ordered_names = sorted(files, key=lambda n: (files[n][5], files[n][6]))
        by_topic: dict[str, list[str]] = {}
        active: set[str] = set()
        for name in ordered_names:
            _, _, _, tid, status, _, _ = files[name]
            if tid:
                by_topic.setdefault(tid, []).append(name)
                if status in ACTIVE_STATUSES:
                    active.add(tid)
        with _LOCK:
            if len(_PERSISTED_DIR_CACHE) > 64:
                _PERSISTED_DIR_CACHE.clear()
            _PERSISTED_DIR_CACHE[s_str] = (dir_stamp, files, by_topic, active)
        return files, by_topic, active


def self_reference(rec):
    """A root reported as its own child by older runtimes must not enter any topic index."""
    sid = str(rec.get("thread_id") or "").lower()
    return bool(sid and sid in (str(rec.get("parent_thread_id") or "").lower(),
                                str(rec.get("parent_agent_id") or "").lower()))


def list_persisted(state_dir: Path | str, topic_id: str | None = None) -> list[dict[str, Any]]:
    files, by_topic, _ = _load_persisted_meta(state_dir)
    sdir = _subagents_dir(state_dir)
    if topic_id is not None:
        names = by_topic.get(topic_id, ())
    else:
        names = sorted(files, key=lambda n: (files[n][5], files[n][6]))
    out: list[dict[str, Any]] = []
    for name in names:
        rec = _read_persisted_record(sdir / name)
        if rec and not self_reference(rec):
            out.append(rec)
    return out


def topic_session_ids(state_dir: Path | str, topic_id: str, records: list[dict[str, Any]] | None = None) -> set[str]:
    """All Codex session/thread IDs ever associated with ``topic_id``."""
    sids: set[str] = set()
    sid_file = Path(state_dir) / "topics" / topic_id / "codex_session_id"
    try:
        if sid_file.is_file():
            val = sid_file.read_text(encoding="utf-8").strip()
            if val:
                sids.add(val)
    except OSError:
        pass
    if records is not None:
        for r in records:
            sid = str(r.get("session_id") or "").strip()
            if sid:
                sids.add(sid)
    for rec in list_persisted(state_dir, topic_id):
        pid = str(rec.get("parent_thread_id") or "").strip()
        if pid:
            sids.add(pid)
    return sids


def sync_topic_subagents(
    state_dir: Path | str,
    topic_id: str,
    parent_sids: set[str] | list[str] | tuple[str, ...],
) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    """Discover and refresh all subagents (and grandchildren) for ``topic_id``.

    Returns ``(cards, turns_by_tid)`` where ``cards`` are web-ready SubagentCard dicts and
    ``turns_by_tid`` maps each subagent's thread_id to its parsed dialogue turns.
    """
    seed_parents = {str(s).strip() for s in parent_sids if str(s).strip()}
    cache_key = (str(state_dir), str(topic_id), tuple(sorted(seed_parents)))
    now_mono = time.monotonic()
    with _LOCK:
        cached_sync = _TOPIC_SYNC_CACHE.get(cache_key)
        if cached_sync is not None:
            c_at, c_cards, c_turns, c_active = cached_sync
            ttl = 3.0 if c_active else 12.0
            if now_mono - c_at < ttl:
                return c_cards, c_turns
    known_records = {r["thread_id"]: r for r in list_persisted(state_dir, topic_id)}
    for r in known_records.values():
        if r.get("parent_thread_id"):
            seed_parents.add(str(r["parent_thread_id"]))
    if not seed_parents and not known_records:
        return [], {}
    by_parent, by_id = _scan_codex_subagents()

    # BFS over parent_thread_id to catch direct children AND grandchildren.
    discovered: dict[str, tuple[dict[str, Any], str]] = {}
    queue = [(pid, "") for pid in seed_parents]
    visited_parents = set(seed_parents)
    while queue:
        pid, parent_agent = queue.pop(0)
        for meta in by_parent.get(pid, ()):
            tid = meta["thread_id"]
            if tid in discovered or tid == pid or self_reference(meta):
                continue
            discovered[tid] = (meta, parent_agent)
            if tid not in visited_parents:
                visited_parents.add(tid)
                queue.append((tid, tid))

    # Also refresh any persisted record whose rollout path now exists by thread_id.
    for tid, rec in known_records.items():
        if tid not in discovered:
            meta = by_id.get(tid)
            if meta:
                discovered[tid] = (meta, str(rec.get("parent_agent_id") or ""))
            elif rec.get("rollout_path") and Path(rec["rollout_path"]).is_file():
                meta = _read_session_meta(Path(rec["rollout_path"]))
                if meta:
                    discovered[tid] = (meta, str(rec.get("parent_agent_id") or ""))

    cards_by_id: dict[str, dict[str, Any]] = dict(known_records)
    turns_by_tid: dict[str, list[dict[str, Any]]] = {}

    for tid, (meta, parent_agent) in discovered.items():
        if (known_records.get(tid) or {}).get("source") == "invited":
            continue
        parsed = parse_rollout(meta["rollout_path"])
        if parsed is not None:
            rec = _merge_rollout_record(state_dir, topic_id, meta, parsed, parent_agent_id=parent_agent)
            cards_by_id[tid] = rec
            turns_by_tid[tid] = parsed.get("turns") or []

    for tid, rec in cards_by_id.items():
        if tid not in turns_by_tid:
            inv_turns = load_invited_turns(state_dir, tid)
            if inv_turns:
                turns_by_tid[tid] = inv_turns
            elif rec.get("harness") in (None, "", "codex") and rec.get("rollout_path") and Path(str(rec["rollout_path"])).is_file():
                parsed = parse_rollout(rec["rollout_path"])
                if parsed is not None:
                    turns_by_tid[tid] = parsed.get("turns") or []

    ordered = sorted(
        cards_by_id.values(),
        key=lambda r: (0 if r.get("status") in ACTIVE_STATUSES else 1, -int(r.get("last_activity_at") or r.get("started_at") or 0)),
    )[:MAX_CARDS_PER_TOPIC]
    cards: list[dict[str, Any]] = []
    for r in ordered:
        extra = {}
        for field in ("run_epoch", "end_reason", "returned_at"):
            if r.get(field) is not None:
                extra[field] = r[field]
        if int(r.get("time_limit") or 0) > 0:
            extra["time_limit"] = int(r["time_limit"])
        cards.append({
            **extra,
            "thread_id": r["thread_id"],
            "parent_thread_id": r.get("parent_thread_id") or "",
            "parent_agent_id": r.get("parent_agent_id") or "",
            "name": str(r.get("name") or r["thread_id"][:8]).replace("\x00", ""),
            "agent_path": str(r.get("agent_path") or "").replace("\x00", ""),
            "role": str(r.get("role") or "").replace("\x00", ""),
            "depth": int(r.get("depth") or 1),
            "model": str(r.get("model") or "").replace("\x00", ""),
            "model_name": str(r.get("model_name") or (model_name(r["model"]) if r.get("model") else "")).replace("\x00", ""),
            "task": str(r.get("task") or "").replace("\x00", "")[:300],
            "rollout_path": str(r.get("rollout_path") or "").replace("\x00", ""),
            "status": r.get("status") or "preparing",
            "started_at": int(r.get("started_at") or 0),
            "last_activity_at": int(r.get("last_activity_at") or 0),
            "ended_at": int(r.get("ended_at") or 0),
            "tokens": r.get("tokens") or {"input": 0, "output": 0, "cache_read": 0, "total": 0},
            "recent_steps": r.get("recent_steps") or [],
            "step_count": int(r.get("step_count") or 0),
            "conclusion": str(r.get("conclusion") or "").replace("\x00", "")[:CONCLUSION_CARD_MAX],
            "artifacts": r.get("artifacts") or [],
        })
    has_active = any(c.get("status") in ACTIVE_STATUSES for c in cards)
    with _LOCK:
        _TOPIC_SYNC_CACHE[cache_key] = (time.monotonic(), cards, turns_by_tid, has_active)
        _TOPIC_SYNC_CACHE.move_to_end(cache_key)
        while len(_TOPIC_SYNC_CACHE) > _TOPIC_SYNC_CACHE_MAX:
            _TOPIC_SYNC_CACHE.popitem(last=False)
    return cards, turns_by_tid


def active_topic_ids(state_dir: Path | str) -> set[str]:
    """Topics that currently have an active (running/preparing/waiting) persisted subagent."""
    _, _, active = _load_persisted_meta(state_dir)
    return set(active)


def _fmt_ts(ts: int) -> str:
    if not ts:
        return "未知"
    return datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")


def prompt_block(
    state_dir: Path | str,
    topic_id: str,
    parent_sids: set[str] | list[str] | tuple[str, ...] = (),
    *,
    now: float | None = None,
) -> str:
    """R6: Context block injected into a parent topic's new turn listing active and unread-completed subagents."""
    if not topic_id:
        return ""
    now_exact = float(time.time() if now is None else now)
    now_ts = int(now_exact)
    sids = topic_session_ids(state_dir, topic_id) | {str(s).strip() for s in parent_sids if str(s).strip()}
    try:
        cards, _ = sync_topic_subagents(state_dir, topic_id, sids)
    except Exception:  # noqa: BLE001
        return ""
    if not cards:
        return ""

    persisted = {r["thread_id"]: r for r in list_persisted(state_dir, topic_id)}
    active_lines: list[str] = []
    finished_lines: list[str] = []
    to_mark: list[str] = []
    status_cn = {
        "preparing": "准备中",
        "running": "运行中",
        "waiting": "等待中",
        "completed": "已完成",
        "failed": "出错",
        "interrupted": "被中断",
    }

    for c in cards:
        tid = c["thread_id"]
        st = c["status"]
        last_at = int(c.get("last_activity_at") or 0)
        idle_min = (now_ts - last_at) // 60 if last_at and now_ts > last_at else 0
        step_hint = ""
        if c.get("recent_steps"):
            last_step = c["recent_steps"][-1]
            step_hint = f"，最近步骤：{last_step.get('name', '')} {str(last_step.get('detail', ''))[:80]}".strip()
        if st in ACTIVE_STATUSES:
            idle_note = f"（已 {idle_min} 分钟无新活动，尚未确认结束）" if idle_min >= 10 else ""
            active_lines.append(
                f"- **{c['name']}**（thread_id=`{tid}`，状态：{status_cn.get(st, st)}{idle_note}，"
                f"最后活动：{_fmt_ts(last_at)}{step_hint}，记录：`{c.get('rollout_path') or '未知'}`）"
            )
        else:
            rec = persisted.get(tid) or {}
            reported_at = int(rec.get("reported_to_parent_at") or 0)
            ended_at = int(c.get("ended_at") or last_at or 0)
            if reported_at == 0 or (ended_at and ended_at > reported_at):
                excerpt = str(c.get("conclusion") or "").strip()
                if len(excerpt) > 1000:
                    excerpt = excerpt[:1000] + "…（完整内容见会话记录）"
                art = f"\n  产物：{'、'.join(c['artifacts'][:6])}" if c.get("artifacts") else ""
                finished_lines.append(
                    f"- **{c['name']}**（thread_id=`{tid}`，终态：{status_cn.get(st, st)}，"
                    f"结束于：{_fmt_ts(ended_at)}，记录：`{c.get('rollout_path') or '未知'}`）"
                    + (" 已收到回传" if c.get("returned_at") and st != "completed" else "")
                    + (f"\n  结论：{excerpt}" if excerpt else "")
                    + art
                )
                to_mark.append(tid)

    if not active_lines and not finished_lines:
        return ""

    # Mark newly reported completed subagents so we don't repeat stale conclusions forever.
    for tid in to_mark:
        p = _subagents_dir(state_dir) / f"{_safe_id(tid)}.json"
        with _LOCK:
            rec = _read_json(p)
            if rec is not None:
                rec["reported_to_parent_at"] = now_ts
                try:
                    _write_json_atomic(p, rec)
                except OSError:
                    pass

    sections = [
        "\n\n[本话题独立跟踪的子 Agent 状态（Covey 持久化记录，断线/新主会话仍有效）]\n"
        "请据此判断子 Agent 进展，切勿仅凭数据机文件时间误判已停止或重复派人；如需完整细节可直接读取下方会话记录路径。"
    ]
    if active_lines:
        sections.append("仍在运行 / 未结束的子 Agent：\n" + "\n".join(active_lines))
    if finished_lines:
        sections.append("已结束、尚未向当前主会话汇报的子 Agent 结论：\n" + "\n".join(finished_lines))
    return "\n\n".join(sections)
