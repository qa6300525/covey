"""在跑轮次的实时思考与输出流提取 (app/web_collect.py): reads Agy transcript and Codex rollout events for live Web Workbench turns."""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime
from pathlib import Path

from covey.backends.claude.sessions import ClaudeSessionStore
from covey.core import subagents as core_subagents, web_sync
from covey.core.jobs import job_key

LIVE_PROCESS_MAX_ITEMS = 24
LIVE_PROCESS_MAX_CHARS = 12000
LIVE_CONTENT_STEPS_MAX = 32
LIVE_CONTENT_DETAIL_CHARS = 2000
CLAUDE_LIVE_TAIL_BYTES = 2 * 1024 * 1024
LIVE_TAIL_BYTES = CLAUDE_LIVE_TAIL_BYTES
_LIVE_CACHE_LOCK = threading.Lock()
_LIVE_READ_CACHE: dict[str, tuple[tuple[int, int], list[dict]]] = {}


def _read_tail_lines(path: Path, size: int, max_bytes: int = LIVE_TAIL_BYTES) -> list[str]:
    """Read at most the last ``max_bytes`` of a live JSONL transcript, dropping a partial leading line when truncated."""
    with path.open("rb") as handle:
        start = max(0, size - max_bytes)
        if start:
            handle.seek(start)
        raw_bytes = handle.read()
    lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    if size > max_bytes and lines:
        lines = lines[1:]
    return lines


def _iso_epoch(ts: object, fallback: float = 0.0) -> float:
    if isinstance(ts, (int, float)) and not isinstance(ts, bool):
        return float(ts)
    if isinstance(ts, str) and ts.strip():
        try:
            return datetime.fromisoformat(ts.strip().replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    return fallback


def _as_blockquote(text: str) -> str:
    cleaned = re.sub(r"\n{3,}", "\n\n", text.strip())
    if not cleaned:
        return ""
    lines = cleaned.splitlines()
    return "\n".join([f"> 💭 {lines[0]}", *(f"> {line}" if line.strip() else ">" for line in lines[1:])])


def read_agy_live_events(job: dict) -> list[dict]:
    sid = str(job.get("session_id") or "").strip()
    if not sid:
        return []
    sessions_dir = str(job.get("sessions_dir") or "").strip()
    base = Path(sessions_dir).expanduser().parent if sessions_dir else (Path.home() / ".gemini" / "antigravity-cli")
    path = base / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    try:
        st = path.stat()
    except OSError:
        return []
    stamp = (st.st_mtime_ns, st.st_size)
    cache_key = f"agy:{path}"
    with _LIVE_CACHE_LOCK:
        cached = _LIVE_READ_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return list(cached[1])
    try:
        raw_lines = _read_tail_lines(path, st.st_size)
    except OSError:
        return []
    rows = []
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    start_idx = 0
    for idx, row in enumerate(rows):
        if row.get("type") == "USER_INPUT":
            start_idx = idx + 1
    events: list[dict] = []
    fallback_ts = st.st_mtime
    for row in rows[start_idx:]:
        if row.get("type") != "PLANNER_RESPONSE":
            continue
        ts = _iso_epoch(row.get("created_at"), fallback_ts)
        thinking = str(row.get("thinking") or "").strip()
        if thinking and (not events or events[-1]["text"] != thinking):
            events.append({"ts": ts, "kind": "reasoning", "text": thinking})
        content = str(row.get("content") or "").strip()
        if content and (not events or events[-1]["text"] != content):
            events.append({"ts": ts, "kind": "content", "text": content})
    with _LIVE_CACHE_LOCK:
        if len(_LIVE_READ_CACHE) > 64:
            _LIVE_READ_CACHE.clear()
        _LIVE_READ_CACHE[cache_key] = (stamp, list(events))
    return events


def read_codex_live_events(job: dict) -> list[dict]:
    sid = str(job.get("session_id") or "").strip()
    if not sid:
        return []
    path = core_subagents.find_codex_rollout(sid)
    if path is None:
        return []
    try:
        st = path.stat()
    except OSError:
        return []
    stamp = (st.st_mtime_ns, st.st_size)
    cache_key = f"codex:{path}"
    with _LIVE_CACHE_LOCK:
        cached = _LIVE_READ_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return list(cached[1])
    try:
        raw_lines = _read_tail_lines(path, st.st_size)
    except OSError:
        return []
    rows = []
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    start_idx = 0
    for idx, row in enumerate(rows):
        rtype = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if (rtype == "event_msg" and payload.get("type") == "user_message") or (
            rtype == "response_item" and payload.get("type") == "message" and payload.get("role") == "user"
        ):
            start_idx = idx + 1
    events: list[dict] = []
    seen_plain: set[str] = set()
    fallback_ts = st.st_mtime
    for row in rows[start_idx:]:
        rtype = row.get("type")
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        ptype = payload.get("type")
        ts = _iso_epoch(row.get("timestamp"), fallback_ts)
        if rtype == "response_item" and ptype == "reasoning":
            parts = []
            for s in payload.get("summary") or []:
                if isinstance(s, dict) and s.get("text"):
                    parts.append(str(s["text"]).strip())
            text = "\n".join(p for p in parts if p).strip()
            if text and text not in seen_plain:
                seen_plain.add(text)
                events.append({"ts": ts, "kind": "reasoning", "text": text})
        elif rtype == "event_msg" and ptype == "agent_reasoning":
            text = str(payload.get("text") or "").strip()
            if text and text not in seen_plain:
                seen_plain.add(text)
                events.append({"ts": ts, "kind": "reasoning", "text": text})
        elif rtype == "response_item" and ptype == "message" and payload.get("role") == "assistant":
            parts = []
            for block in payload.get("content") or []:
                if isinstance(block, dict) and block.get("type") in ("output_text", "text") and block.get("text"):
                    parts.append(str(block["text"]).strip())
            text = "\n\n".join(p for p in parts if p).strip()
            if text and text not in seen_plain:
                seen_plain.add(text)
                events.append({"ts": ts, "kind": "content", "text": text})
    with _LIVE_CACHE_LOCK:
        if len(_LIVE_READ_CACHE) > 64:
            _LIVE_READ_CACHE.clear()
        _LIVE_READ_CACHE[cache_key] = (stamp, list(events))
    return events


def _is_claude_user_prompt(row: dict) -> bool:
    if row.get("type") != "user" or row.get("isSidechain") or row.get("parent_tool_use_id") is not None:
        return False
    msg = row.get("message")
    content = msg.get("content") if isinstance(msg, dict) else None
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list) and content:
        return not all(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)
    return False


def read_claude_live_events(job: dict) -> list[dict]:
    sid = str(job.get("session_id") or "").strip()
    workdir = str(job.get("workdir") or "").strip()
    if not sid or not workdir:
        return []
    path = ClaudeSessionStore().locate(workdir, sid)
    if path is None:
        return []
    try:
        st = path.stat()
    except OSError:
        return []
    stamp = (st.st_mtime_ns, st.st_size)
    cache_key = f"claude:{path}"
    with _LIVE_CACHE_LOCK:
        cached = _LIVE_READ_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            return list(cached[1])
    try:
        with path.open("rb") as handle:
            start = max(0, st.st_size - CLAUDE_LIVE_TAIL_BYTES)
            if start:
                handle.seek(start)
            raw_bytes = handle.read()
    except OSError:
        return []
    raw_lines = raw_bytes.decode("utf-8", errors="replace").splitlines()
    if st.st_size > CLAUDE_LIVE_TAIL_BYTES and raw_lines:
        raw_lines = raw_lines[1:]
    rows = []
    for line in raw_lines:
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            rows.append(obj)
    start_idx = 0
    for idx, row in enumerate(rows):
        if _is_claude_user_prompt(row):
            start_idx = idx + 1
    events: list[dict] = []
    seen_plain: set[str] = set()
    fallback_ts = st.st_mtime
    for row in rows[start_idx:]:
        if (
            row.get("type") != "assistant"
            or row.get("isSidechain")
            or row.get("parent_tool_use_id") is not None
            or row.get("is_api_error_message") is True
        ):
            continue
        msg = row.get("message") if isinstance(row.get("message"), dict) else {}
        ts = _iso_epoch(row.get("timestamp"), fallback_ts)
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            if btype == "thinking" and block.get("thinking"):
                text = str(block["thinking"]).strip()
                if text and text not in seen_plain:
                    seen_plain.add(text)
                    events.append({"ts": ts, "kind": "reasoning", "text": text})
            elif btype == "text" and block.get("text"):
                text = str(block["text"]).strip()
                if text and text not in seen_plain:
                    seen_plain.add(text)
                    events.append({"ts": ts, "kind": "content", "text": text})
    with _LIVE_CACHE_LOCK:
        if len(_LIVE_READ_CACHE) > 64:
            _LIVE_READ_CACHE.clear()
        _LIVE_READ_CACHE[cache_key] = (stamp, list(events))
    return events


def live_events(state: Path, job: dict, trace_notes: list[tuple[float, str]]) -> list[dict]:
    events: list[dict] = []
    backend = str(job.get("backend") or job.get("harness_id") or "").strip()
    if not job.get("redaction_enabled"):
        if backend == "agy":
            events.extend(read_agy_live_events(job))
        elif backend == "codex":
            events.extend(read_codex_live_events(job))
        elif backend == "claude":
            events.extend(read_claude_live_events(job))
    seen = {ev["text"] for ev in events}
    for ts, note in trace_notes:
        text = str(note or "").strip()
        if text and text not in seen:
            seen.add(text)
            events.append({"ts": ts, "kind": "content", "text": text})
    try:
        live_file = Path(state) / "runs" / job_key(job.get("message_id"), job.get("job_id")) / "live-text.txt"
        if live_file.is_file():
            live_text = live_file.read_text(encoding="utf-8", errors="replace").strip()
            if live_text and live_text not in seen:
                events.append({"ts": live_file.stat().st_mtime, "kind": "content", "text": live_text})
    except OSError:
        pass
    events.sort(key=lambda ev: float(ev.get("ts") or 0.0))
    return events


def events_to_body(events: list[dict]) -> str:
    if not events:
        return ""
    items: list[str] = []
    for ev in events:
        txt = _as_blockquote(ev["text"]) if ev.get("kind") == "reasoning" else ev["text"]
        if txt:
            items.append(txt)
    truncated = False
    if len(items) > LIVE_PROCESS_MAX_ITEMS:
        items = items[-LIVE_PROCESS_MAX_ITEMS:]
        truncated = True
    joined = "\n\n".join(items)
    if len(joined) > LIVE_PROCESS_MAX_CHARS:
        joined = joined[-LIVE_PROCESS_MAX_CHARS:]
        cut_at = joined.find("\n\n")
        if 0 < cut_at < 600:
            joined = joined[cut_at + 2:]
        truncated = True
    if truncated:
        joined = "_（较早过程已折叠，以下为最新思考与输出）_\n\n" + joined
    return web_sync.clip(joined)


def pack_live_events(events: list[dict]) -> list[dict]:
    if not events:
        return []
    out: list[dict] = []
    for ev in events[-LIVE_CONTENT_STEPS_MAX:]:
        text = str(ev.get("text") or "").strip()
        if not text:
            continue
        out.append({
            "ts": float(ev.get("ts") or 0.0),
            "kind": "reasoning" if ev.get("kind") == "reasoning" else "content",
            "text": text[:LIVE_CONTENT_DETAIL_CHARS],
        })
    return out
