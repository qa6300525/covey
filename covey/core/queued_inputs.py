"""话题内可编辑的待发消息队列（<state>/topics/<topic>/queued-inputs.json）：借鉴 Codex 的 Queued Messages，
在当前轮执行期间暂存用户排队输入，支持执行前随时编辑、删除或一键改为插入本轮（steer），当前轮正常结束后自动按 FIFO 出队执行。"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from covey.core.state import read_json, write_json

FILENAME = "queued-inputs.json"
MAX_QUEUED_PER_TOPIC = 20
_LOCK = threading.Lock()


def queue_path(state_dir: Path | str, topic_id: str) -> Path:
    return Path(state_dir) / "topics" / str(topic_id) / FILENAME


def _read_raw(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    try:
        data = read_json(path)
    except (OSError, ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [row for row in data if isinstance(row, dict) and row.get("id") and isinstance(row.get("text"), str)]


def _write_raw(path: Path, items: list[dict[str, Any]]) -> None:
    if not items:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, items, ensure_ascii=False, indent=2)


def list_items(state_dir: Path | str, topic_id: str) -> list[dict[str, Any]]:
    with _LOCK:
        return [dict(row) for row in _read_raw(queue_path(state_dir, topic_id))]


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
        items = _read_raw(path)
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
        items = _read_raw(path)
        for row in items:
            if row.get("id") == item_id:
                row["text"] = str(text)
                row["updated_at"] = ts
                _write_raw(path, items)
                return dict(row)
        return None


def remove_item(state_dir: Path | str, topic_id: str, item_id: str) -> dict[str, Any] | None:
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path)
        for idx, row in enumerate(items):
            if row.get("id") == item_id:
                removed = items.pop(idx)
                _write_raw(path, items)
                return dict(removed)
        return None


def pop_head(state_dir: Path | str, topic_id: str) -> dict[str, Any] | None:
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path)
        if not items:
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
