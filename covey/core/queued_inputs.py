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
_FAILURE_FIELDS = ("attempts", "last_error", "last_failed_at", "needs_review")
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


def is_dispatching(row: dict[str, Any] | None) -> bool:
    """Whether an item is currently marked as being handed off to a task (survives process exit for reconciliation)."""
    return isinstance((row or {}).get("dispatching"), dict)


def stuck(row: dict[str, Any] | None) -> bool:
    """Whether the auto-drain has given up on this item (MAX_ATTEMPTS failures or needs_review) until the owner acts on it."""
    return bool((row or {}).get("needs_review")) or attempts_of(row) >= MAX_ATTEMPTS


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


_QUEUED_TOPICS_CACHE: dict[str, tuple[tuple[int, int], float, set[str]]] = {}  # topics_root -> (root_stamp, scanned_at, topic_ids)
_QUEUED_RESCAN_SECONDS = 30.0


def _update_queued_cache(path: Path, has_items: bool) -> None:
    root = path.parent.parent
    key = str(root)
    cached = _QUEUED_TOPICS_CACHE.get(key)
    if cached is None:
        return
    try:
        st = root.stat()
        root_stamp = (st.st_ino, st.st_mtime_ns)
    except OSError:
        _QUEUED_TOPICS_CACHE.pop(key, None)
        return
    topics = set(cached[2])
    if has_items:
        topics.add(path.parent.name)
    else:
        topics.discard(path.parent.name)
    _QUEUED_TOPICS_CACHE[key] = (root_stamp, cached[1], topics)


def _write_raw(path: Path, items: list[dict[str, Any]]) -> None:
    _READ_CACHE.pop(str(path), None)
    if not items:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        _update_queued_cache(path, False)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json(path, items, ensure_ascii=False, indent=2)
    _update_queued_cache(path, True)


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
                if is_dispatching(row):
                    return None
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
                if is_dispatching(row):
                    return None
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
                if is_dispatching(row):
                    return None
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
        if not items or is_dispatching(items[0]) or (skip_stuck and (stuck(items[0]) or waiting(items[0], now))):
            return None
        head = items.pop(0)
        _write_raw(path, items)
        return dict(head)


def claim_head(
    state_dir: Path | str,
    topic_id: str,
    *,
    message_id: str = "",
    message_id_fn=None,
    mode: str = "drain",
    skip_stuck: bool = False,
    now: float | None = None,
    pid: int | None = None,
) -> dict[str, Any] | None:
    """Mark the head item as dispatching in-place (preserving its text on disk until ``complete_claim`` removes it).
    Returns None when the queue is empty, the head is already dispatching, or ``skip_stuck`` skips a stuck/waiting head."""
    ts = time.time() if now is None else float(now)
    owner_pid = os.getpid() if pid is None else int(pid)
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        if not items or is_dispatching(items[0]) or (skip_stuck and (stuck(items[0]) or waiting(items[0], now))):
            return None
        msg = str(message_id_fn(items[0]) if message_id_fn is not None else message_id)
        items[0]["dispatching"] = {"message_id": msg, "mode": str(mode), "at": ts, "pid": owner_pid}
        _write_raw(path, items)
        return dict(items[0])


def claim_item(
    state_dir: Path | str,
    topic_id: str,
    item_id: str,
    *,
    message_id: str,
    mode: str = "steer",
    now: float | None = None,
    pid: int | None = None,
) -> dict[str, Any] | None:
    """Mark one specific item as dispatching in-place so concurrent auto-drain / queue_steer never double-send it."""
    ts = time.time() if now is None else float(now)
    owner_pid = os.getpid() if pid is None else int(pid)
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for row in items:
            if row.get("id") == item_id:
                if is_dispatching(row):
                    return None
                row["dispatching"] = {"message_id": str(message_id), "mode": str(mode), "at": ts, "pid": owner_pid}
                _write_raw(path, items)
                return dict(row)
        return None


def complete_claim(
    state_dir: Path | str,
    topic_id: str,
    item_id: str,
    *,
    message_id: str | None = None,
) -> dict[str, Any] | None:
    """Remove a claimed item once its task or delivery is durably recorded."""
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for idx, row in enumerate(items):
            if row.get("id") == item_id:
                if message_id is not None and is_dispatching(row):
                    if str(row["dispatching"].get("message_id") or "") != str(message_id):
                        return None
                removed = items.pop(idx)
                _write_raw(path, items)
                return dict(removed)
        return None


def release_claim(
    state_dir: Path | str,
    topic_id: str,
    item_id: str,
    *,
    error: str = "",
    final: bool = False,
    needs_review: bool = False,
    now: float | None = None,
) -> dict[str, Any] | None:
    """Clear the dispatching mark on an item so its original text stays in-place. Optionally records a failure or
    marks it ``needs_review`` (paused for owner inspection)."""
    ts = time.time() if now is None else float(now)
    path = queue_path(state_dir, topic_id)
    with _LOCK:
        items = _read_raw(path, strict=True)
        for row in items:
            if row.get("id") == item_id:
                row.pop("dispatching", None)
                if needs_review:
                    row["needs_review"] = True
                    row["attempts"] = MAX_ATTEMPTS
                    if error:
                        row["last_error"] = str(error)[:200]
                        row["last_failed_at"] = ts
                elif error:
                    row["attempts"] = MAX_ATTEMPTS if final else attempts_of(row) + 1
                    row["last_error"] = str(error)[:200]
                    row["last_failed_at"] = ts
                _write_raw(path, items)
                return dict(row)
        return None


def _steer_delivery_outcome(state: Path, topic_id: str, message_id: str) -> str:
    """Return 'sent', 'unsent', or 'uncertain' for a steer delivery record in ``interaction-deliveries/``."""
    from covey.core.deliveries import delivery_path, read_delivery, reconcile

    path = delivery_path(state, topic_id, message_id)
    record = read_delivery(path)
    if not isinstance(record, dict):
        return "uncertain"
    if str(record.get("mid") or "") != message_id:
        return "uncertain"
    record = reconcile(path, record)
    status = str((record or {}).get("status") or "")
    if status in {"sent", "read"}:
        return "sent"
    if status in {"refused", "withdrawn"}:
        return "unsent"
    return "uncertain"


def reconcile_dispatching(
    state_dir: Path | str,
    *,
    current_pid: int | None = None,
    live_keys: Any = (),
    log=None,
) -> list[str]:
    """Reconcile dispatching items left behind by an earlier process exit.

    For each item whose ``dispatching.pid`` differs from ``current_pid``:
    - If a job record / queued file / run dir / live key (or sent steer delivery) exists for its ``message_id``:
      remove the item (already handed off).
    - If ``mode == 'drain'`` and no job/queue/run record exists: restore the item as normal queued text.
    - Otherwise (e.g. ``mode == 'steer'`` with uncertain delivery, or missing ``message_id`` / I/O uncertainty):
      keep the original text and mark ``needs_review=True`` so auto-drain never resends it automatically.
    Returns the topic ids whose queue file changed."""
    from covey.core.jobs import find_job_record
    from covey.core.run_dir import queued_path, run_dir

    state = Path(state_dir)
    root = state / "topics"
    if not root.is_dir():
        return []
    me = os.getpid() if current_pid is None else int(current_pid)
    live = set(live_keys or ())
    changed_topics: list[str] = []
    with _LOCK:
        paths = _candidate_queue_paths(root)
    for path in paths:
        topic_id = path.parent.name
        with _LOCK:
            try:
                items = _read_raw(path, strict=True)
            except OSError:
                continue
            stale = [
                (idx, dict(row))
                for idx, row in enumerate(items)
                if is_dispatching(row) and row["dispatching"].get("pid") != me
            ]
        if not stale:
            continue
        # Decide outside _LOCK for any directory queries, then apply atomically under _LOCK.
        actions: dict[str, tuple[str, str]] = {}
        for _, row in stale:
            item_id = str(row["id"])
            disp = row["dispatching"]
            msg_id = str(disp.get("message_id") or "")
            mode = str(disp.get("mode") or "")
            if not msg_id:
                actions[item_id] = ("review", "重启时缺少原消息编号，无法判定是否已发送，请核查")
                continue
            try:
                has_job = (
                    msg_id in live
                    or find_job_record(state, msg_id) is not None
                    or queued_path(state, msg_id).exists()
                    or run_dir(state, msg_id).exists()
                )
            except OSError:
                actions[item_id] = ("review", "重启时核对任务记录失败，状态不确定，请核查")
                continue
            if has_job:
                actions[item_id] = ("remove", "")
            elif mode == "drain":
                actions[item_id] = ("restore", "")
            elif mode == "steer":
                outcome = _steer_delivery_outcome(state, topic_id, msg_id)
                if outcome == "sent":
                    actions[item_id] = ("remove", "")
                elif outcome == "unsent":
                    actions[item_id] = ("restore", "")
                else:
                    actions[item_id] = ("review", "重启时立即发送状态不确定，未自动重发，请核查后再发")
            else:
                actions[item_id] = ("review", "重启时发送状态不确定，未自动重发，请核查")

        changed = False
        now_ts = time.time()
        with _LOCK:
            try:
                items = _read_raw(path, strict=True)
            except OSError:
                continue
            kept: list[dict[str, Any]] = []
            for row in items:
                item_id = str(row.get("id") or "")
                action = actions.get(item_id)
                if action is None or not is_dispatching(row) or row["dispatching"].get("pid") == me:
                    kept.append(row)
                    continue
                kind, err = action
                changed = True
                if kind == "remove":
                    if log is not None:
                        log(f"queued input reconciled (removed, already queued) topic={topic_id[:12]} item={item_id}")
                    continue
                row.pop("dispatching", None)
                if kind == "review":
                    row["needs_review"] = True
                    row["attempts"] = MAX_ATTEMPTS
                    row["last_error"] = err[:200]
                    row["last_failed_at"] = now_ts
                    if log is not None:
                        log(f"queued input reconciled (needs_review) topic={topic_id[:12]} item={item_id}")
                else:
                    if log is not None:
                        log(f"queued input reconciled (restored) topic={topic_id[:12]} item={item_id}")
                kept.append(row)
            if changed:
                _write_raw(path, kept)
                changed_topics.append(topic_id)
    return changed_topics


def _candidate_queue_paths(root: Path) -> list[Path]:
    key = str(root)
    try:
        st = root.stat()
    except OSError:
        _QUEUED_TOPICS_CACHE.pop(key, None)
        return []
    root_stamp = (st.st_ino, st.st_mtime_ns)
    now_mono = time.monotonic()
    cached = _QUEUED_TOPICS_CACHE.get(key)
    if cached is not None and cached[0] == root_stamp and (now_mono - cached[1]) < _QUEUED_RESCAN_SECONDS:
        return [root / tid / FILENAME for tid in sorted(cached[2])]
    paths = sorted(root.glob(f"*/{FILENAME}"))
    if len(_QUEUED_TOPICS_CACHE) > 32 and key not in _QUEUED_TOPICS_CACHE:
        _QUEUED_TOPICS_CACHE.clear()
    _QUEUED_TOPICS_CACHE[key] = (root_stamp, now_mono, {p.parent.name for p in paths})
    return paths


def topics_with_queue(state_dir: Path | str) -> list[str]:
    root = Path(state_dir) / "topics"
    if not root.is_dir():
        return []
    found: list[str] = []
    with _LOCK:
        for path in _candidate_queue_paths(root):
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
        if row.get("id") and str(row.get("text") or "").strip() and not is_dispatching(row)
    ]
