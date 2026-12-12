"""Active alert store for Antigravity turns whose core Bridge MCP tools were dropped by budget trimming.

When ``backends/agy/home.py`` detects via ``left_out`` that Antigravity omitted tools from the ``bridge`` MCP server,
the task runner records the alert under ``<state_dir>/agy-tools-left-out.json`` so the main Bridge log, health
snapshot (``app/health.py``) and diagnostics (``service/doctor.py``) surface it immediately instead of burying it in a
single ``runner.log``. Once a subsequent turn of the same topic observes the full ``bridge`` tool list, its alert is
cleared automatically.
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

from covey.core.butler import MCP_SERVER
from covey.core.butler_tool_specs import HANDING
from covey.core.locks import shared_file_lock
from covey.core.state import Unreadable, read_for_write, read_object, write_json

LOG = logging.getLogger(__name__)

FILENAME = "agy-tools-left-out.json"
RECENT_SECONDS = 24 * 3600
MAX_ENTRIES = 64
ROLE_LABELS = {"butler": "管家", "lead": "专项负责人", "topic": "话题"}


def store_path(state_dir: Path | str) -> Path:
    return Path(state_dir) / FILENAME


def core_dropped(server: str, missing: list[str] | tuple[str, ...]) -> list[str]:
    """Return the core dispatch tools in ``missing`` when ``server`` is the Bridge MCP server."""
    if server != MCP_SERVER:
        return []
    return [name for name in missing if name in HANDING]


def _normalize_entries(raw: Any, now: float) -> dict[str, dict[str, Any]]:
    if not isinstance(raw, dict):
        return {}
    entries: dict[str, dict[str, Any]] = {}
    for key, row in raw.items():
        if not isinstance(key, str) or not isinstance(row, dict):
            continue
        at = row.get("at")
        if not isinstance(at, (int, float)) or isinstance(at, bool) or now - float(at) > RECENT_SECONDS:
            continue
        missing = [str(name) for name in (row.get("missing") or ()) if str(name).strip()]
        if not missing:
            continue
        entries[key] = {
            "topic_id": str(row.get("topic_id") or key),
            "role": str(row.get("role") or ""),
            "server": str(row.get("server") or MCP_SERVER),
            "missing": missing,
            "core_missing": [str(name) for name in (row.get("core_missing") or ()) if str(name).strip()],
            "listed_count": int(row.get("listed_count") or 0),
            "conversation": str(row.get("conversation") or ""),
            "at": float(at),
        }
    if len(entries) > MAX_ENTRIES:
        ordered = sorted(entries.items(), key=lambda item: item[1]["at"], reverse=True)[:MAX_ENTRIES]
        entries = dict(ordered)
    return entries


def record_left_out(
    state_dir: Path | str,
    *,
    topic_id: str,
    role: str,
    server: str,
    missing: list[str] | tuple[str, ...],
    listed_count: int,
    conversation: str = "",
    now: float | None = None,
) -> dict[str, Any] | None:
    """Persist an active left-out alert for ``server == bridge``; returns the saved entry or None."""
    names = [str(name).strip() for name in missing if str(name).strip()]
    if server != MCP_SERVER or not names:
        return None
    ts = time.time() if now is None else float(now)
    key = str(topic_id or "").strip() or (role or "default")
    entry = {
        "topic_id": str(topic_id or ""),
        "role": str(role or ""),
        "server": server,
        "missing": names,
        "core_missing": core_dropped(server, names),
        "listed_count": max(0, int(listed_count)),
        "conversation": str(conversation or ""),
        "at": ts,
    }
    path = store_path(state_dir)
    try:
        with shared_file_lock(path):
            saved = read_for_write(path, expect=dict)
            entries = _normalize_entries(saved.get("entries"), ts)
            entries[key] = entry
            entries = _normalize_entries(entries, ts)
            write_json(path, {"schema_version": 1, "entries": entries}, ensure_ascii=False)
    except Unreadable as exc:
        LOG.warning("%s", exc)
        return None
    return entry


def clear_left_out(state_dir: Path | str, topic_id: str, role: str = "") -> bool:
    """Clear any active left-out alert for ``topic_id`` after a turn observes all Bridge tools intact."""
    path = store_path(state_dir)
    if not path.is_file():
        return False
    now = time.time()
    key = str(topic_id or "").strip() or (role or "default")
    try:
        with shared_file_lock(path):
            saved = read_for_write(path, expect=dict)
            entries = _normalize_entries(saved.get("entries"), now)
            if key not in entries:
                return False
            entries.pop(key, None)
            write_json(path, {"schema_version": 1, "entries": entries}, ensure_ascii=False)
    except Unreadable as exc:
        LOG.warning("%s", exc)
        return False
    return True


def active_left_out(state_dir: Path | str, now: float | None = None) -> list[dict[str, Any]]:
    """Return active recent Bridge tool drop alerts, newest first; [] when none or unreadable."""
    path = store_path(state_dir)
    if not path.is_file():
        return []
    ts = time.time() if now is None else float(now)
    saved = read_object(path)
    entries = _normalize_entries(saved.get("entries"), ts)
    return sorted(entries.values(), key=lambda row: row["at"], reverse=True)


def role_label(role: str) -> str:
    return ROLE_LABELS.get(str(role or ""), "会话")


def log_line(entry: dict[str, Any], job_id: int | str | None = None) -> str:
    """Format a concise warning line for the main Bridge log."""
    missing = [str(name) for name in (entry.get("missing") or ()) if str(name).strip()]
    core = [str(name) for name in (entry.get("core_missing") or ()) if str(name).strip()]
    server = str(entry.get("server") or MCP_SERVER)
    role = str(entry.get("role") or "unknown")
    topic = str(entry.get("topic_id") or "")[:12]
    listed = int(entry.get("listed_count") or 0)
    cid = str(entry.get("conversation") or "")
    parts = ["WARNING: agy core bridge tools dropped"]
    if job_id is not None:
        parts.append(f"job=#{job_id}")
    parts.append(f"role={role}")
    if topic:
        parts.append(f"topic={topic}")
    parts.append(f"server={server}")
    parts.append(f"missing={','.join(missing)}")
    if core:
        parts.append(f"core={','.join(core)}")
    if listed:
        parts.append(f"count={len(missing)}/{listed}")
    if cid:
        parts.append(f"conversation={cid}")
    return " ".join(parts)
