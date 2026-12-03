"""话题内可编辑的待发消息队列（<state>/topics/<topic>/queued-inputs.json）：借鉴 Codex 的 Queued Messages，
在当前轮执行期间暂存用户排队输入，支持执行前随时编辑、删除或一键改为插入本轮（steer），当前轮正常结束后自动按 FIFO 出队执行。"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Any

from covey.core.state import read_json, write_json

FILENAME = "queued-inputs.json"
MAX_QUEUED_PER_TOPIC = 20
# Failed automatic submissions of one item before the auto-drain leaves its topic alone (the owner can still edit,
# remove or 立即发送 it; an edit starts the count again).
MAX_ATTEMPTS = 3
# Seconds the auto-drain leaves an item alone after its first and its second failure: three tries one inbox pass apart
# (under a second) would give a passing fault no time to pass.
RETRY_SECONDS = (15, 60)
_FAILURE_FIELDS = ("attempts", "last_error", "last_failed_at")
_LOCK = threading.Lock()
_CORRUPT: list[Path] = []  # Unreadable queue files set aside since take_corrupt last ran (under _LOCK).
_READ_CACHE: dict[str, tuple[tuple[int, int, int] | None, list[dict[str, Any]]]] = {}


def queue_path(state_dir: Path | str, topic_id: str) -> Path:
    return Path(state_dir) / "topics" / str(topic_id) / FILENAME


def _set_aside(path: Path) -> None:
    """Rename a queue file that does not parse to ``<name>.corrupt-<ms>`` beside it, so the next write cannot
    overwrite what it held. The caller holds _LOCK."""
    kept = path.with_name(f"{path.name}.corrupt-{int(time.time() * 1000)}")
    os.replace(path, kept)
    _CORRUPT.append(kept)


def _read_raw(path: Path, *, strict: bool = False) -> list[dict[str, Any]]:
    """The queue's rows. A file that is no JSON list is set aside (_set_aside) and the queue starts empty; a read
    that fails (OSError) is an empty queue for readers and raises for ``strict`` callers, which write afterwards."""
    if not path.is_file():
        return []
    try:
        data = read_json(path)
    except FileNotFoundError:
        return []
    except OSError:
        if strict:
            raise
        return []
    except (ValueError, TypeError):
        data = None
    if not isinstance(data, list):
        try:
            _set_aside(path)
        except OSError:
            if strict:
                raise
        return []
    return [row for row in data if isinstance(row, dict) and row.get("id") and isinstance(row.get("text"), str)]


def take_corrupt() -> list[Path]:
    """The queue files set aside as unreadable since the last call (each reported once), for the caller's log."""
    with _LOCK:
        found = list(_CORRUPT)
        _CORRUPT.clear()
    return found


def attempts_of(row: dict[str, Any] | None) -> int:
    """Failed automatic submissions recorded on an item; 0 for an item from before the count existed."""
    try:
        return max(0, int((row or {}).get("attempts") or 0))
    except (TypeError, ValueError):
        return 0


def stuck(row: dict[str, Any] | None) -> bool:
    """Whether the auto-drain has given up on this item (MAX_ATTEMPTS failures) until the owner acts on it."""
    return attempts_of(row) >= MAX_ATTEMPTS


def waiting(row: dict[str, Any] | None, now: float | None = None) -> bool:
    """Whether the auto-drain leaves this item alone for now: it failed less than its wait ago (RETRY_SECONDS)."""
    count = attempts_of(row)
    if not count or count >= MAX_ATTEMPTS:
        return False
    try:
        failed = float((row or {}).get("last_failed_at") or 0)
    except (TypeError, ValueError):
        return False
    wait = RETRY_SECONDS[min(count, len(RETRY_SECONDS)) - 1]
    return (time.time() if now is None else float(now)) - failed < wait


def _write_raw(path: Path, items: list[dict[str, Any]]) -> None:
    _READ_CACHE.pop(str(path), None)
    if not items:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, items, ensure_ascii=False, indent=2)


def list_items(state_dir: Path | str, topic_id: str) -> list[dict[str, Any]]:
    path = queue_path(state_dir, topic_id)
    key = str(path)
    try:
        st = path.stat()
        stamp: tuple[int, int, int] | None = (st.st_ino, st.st_mtime_ns, st.st_size)
    except OSError:
        stamp = None
    with _LOCK:
        cached = _READ_CACHE.get(key)
        if cached is not None and cached[0] == stamp:
            return [dict(row) for row in cached[1]]
        rows = [] if stamp is None else _read_raw(path)
        if len(_READ_CACHE) > 512:
            _READ_CACHE.clear()
        _READ_CACHE[key] = (stamp, rows)
        return [dict(row) for row in rows]


def enqueue_item(
    state_dir: Path | str,
    topic_id: str,
    item_id: str,
    text: str,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    ts = time.time() if now is None else float(now)
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for existing in items:
            if existing.get("id") == item_id:
                return dict(existing)
        if len(items) >= MAX_QUEUED_PER_TOPIC:
            raise ValueError(f"待发队列已满（最多 {MAX_QUEUED_PER_TOPIC} 条）")
        entry = {
            "id": str(item_id),
            "text": str(text),
            "created_at": ts,
            "updated_at": ts,
        }
        items.append(entry)
        _write_raw(path, items)
        return dict(entry)


def update_item(
    state_dir: Path | str,
    topic_id: str,
    item_id: str,
    text: str,
    *,
    now: float | None = None,
) -> dict[str, Any] | None:
    ts = time.time() if now is None else float(now)
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for row in items:
            if row.get("id") == item_id:
                row["text"] = str(text)
                row["updated_at"] = ts
                for key in _FAILURE_FIELDS:  # The owner changed it: the auto-drain tries it afresh.
                    row.pop(key, None)
                _write_raw(path, items)
                return dict(row)
        return None


def remove_item(state_dir: Path | str, topic_id: str, item_id: str) -> dict[str, Any] | None:
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for idx, row in enumerate(items):
            if row.get("id") == item_id:
                removed = items.pop(idx)
                _write_raw(path, items)
                return dict(removed)
        return None


def take_item(state_dir: Path | str, topic_id: str, item_id: str) -> tuple[int, dict[str, Any]] | None:
    """Remove one item and return (its index, it), so a submission that fails can put_back it where it was."""
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for idx, row in enumerate(items):
            if row.get("id") == item_id:
                removed = items.pop(idx)
                _write_raw(path, items)
                return idx, dict(removed)
        return None


def put_back(
    state_dir: Path | str,
    topic_id: str,
    row: dict[str, Any],
    index: int = 0,
    *,
    error: str = "",
    final: bool = False,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Return a taken item to its place (``index``, the head by default) with its id, text and times unchanged; with
    ``error`` it counts one more failed automatic submission (``attempts``, ``last_error``, ``last_failed_at``), or with
    ``final`` all of them at once: a submission that was refused outright is not tried again by itself. None,
    and nothing written, when an item with its id is in the queue again (it was queued anew meanwhile)."""
    path = queue_path(state_dir, topic_id)
    entry = dict(row)
    if error:
        entry["attempts"] = MAX_ATTEMPTS if final else attempts_of(entry) + 1
        entry["last_error"] = str(error)[:200]
        entry["last_failed_at"] = time.time() if now is None else float(now)
    with _LOCK:
        items = _read_raw(path, strict=True)
        if any(existing.get("id") == entry.get("id") for existing in items):
            return None
        items.insert(max(0, min(int(index), len(items))), entry)
        _write_raw(path, items)
        return dict(entry)


def pop_head(state_dir: Path | str, topic_id: str, *, skip_stuck: bool = False,
             now: float | None = None) -> dict[str, Any] | None:
    """Remove and return the head; with ``skip_stuck`` None, and the queue untouched, while the head is stuck or
    failed too lately to be tried again (``waiting``)."""
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        if not items or (skip_stuck and (stuck(items[0]) or waiting(items[0], now))):
            return None
        head = items.pop(0)
        _write_raw(path, items)
        return dict(head)


def topics_with_queue(state_dir: Path | str) -> list[str]:
    root = Path(state_dir) / "topics"
    if not root.is_dir():
        return []
    found: list[str] = []
    with _LOCK:
        for path in root.glob(f"*/{FILENAME}"):
            if _read_raw(path):
                found.append(path.parent.name)
    return found


def web_view(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": str(row.get("id") or ""),
            "text": str(row.get("text") or ""),
            "created_at": float(row.get("created_at") or 0),
            "updated_at": float(row.get("updated_at") or row.get("created_at") or 0),
        }
        for row in items
        if row.get("id") and str(row.get("text") or "").strip()
    ]
