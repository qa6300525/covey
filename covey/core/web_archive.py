"""网页工作台话题归档与保留偏好 (docs/web.md 历史话题整理与归档): ``<state>/web/archived.json`` keeps which topics are archived on the web
page, which ones the owner asked to keep, and the reversible batches of scheduled scans.

Only the web page's topic list is affected; Feishu's pinned board and 手上的事 stay as they are. An archive record holds only while the
topic's latest job is still at most the job it was archived at (``holds``): a new turn in Feishu, from the butler or on the page brings
the topic back to the active list by itself. Unarchiving a topic (or undoing a batch) marks it in ``keep``, so scheduled scans never
archive it again unless the owner archives it by hand. Standard library and covey.core only.
"""
from __future__ import annotations

import math
import secrets
import time
from pathlib import Path

from covey.core import env as cenv
from covey.core.jobs import topic_job_records
from covey.core.locks import resource_lock
from covey.core.state import DAY, Unreadable, read_for_write, read_object, write_json
from covey.core.topics import retired_topic, topic_file

ENV = "COVEY_WEB_ARCHIVE"  # ``1``: scheduled idle-topic archiving on (with COVEY_WEB=1); unset or ``0``/``off``: off.
DAYS_ENV = "COVEY_WEB_ARCHIVE_DAYS"
DEFAULT_DAYS = 7
SHORT_DAYS = 3
UNSEEN_DAYS = 14
SCHEMA = 1
FOLDER = "web"
FILE = "archived.json"
BATCHES_KEPT = 30
RAN_KEPT = 60
LESSONS_KEPT = 12
WHY_CHARS = 120
DEFAULT_KEEP_WHY = "手动恢复保留"
UNDO_KEEP_WHY = "撤销归档保留"


def enabled(environ=None) -> bool:
    """Whether scheduled web-topic archiving (COVEY_WEB_ARCHIVE=1) is on."""
    return str(cenv.get(ENV, "", environ)).strip() in ("1", "auto", "true")


def days(environ=None) -> int:
    """Idle days before a seen finished topic is archived (COVEY_WEB_ARCHIVE_DAYS, DEFAULT_DAYS by default)."""
    raw = str(cenv.get(DAYS_ENV, "", environ)).strip()
    if raw.isdigit():
        val = int(raw)
        if 1 <= val <= 365:
            return val
    return DEFAULT_DAYS


def path(state_dir) -> Path:
    return Path(state_dir) / FOLDER / FILE


def clean_why(text) -> str:
    return " ".join(str(text or "").split())[:WHY_CHARS]


def _seconds(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _job_number(record) -> int:
    try:
        return int((record or {}).get("job_id") or 0)
    except (TypeError, ValueError):
        return 0


def latest_job(state_dir, chat, topic) -> int:
    """The topic's highest job number in ``chat`` (0 for none)."""
    return max((_job_number(r) for r in topic_job_records(Path(state_dir), topic, chat_id=chat)), default=0)


def holds(entry, newest_job_id) -> bool:
    """Whether an archive entry still holds: no task newer than the one it was archived at."""
    if not isinstance(entry, dict) or _seconds(entry.get("at")) is None:
        return False
    try:
        archived_job = int(entry.get("job") or 0)
        current_job = int(newest_job_id or 0)
    except (TypeError, ValueError):
        return False
    return current_job <= archived_job


def _chat_view(record, chat) -> dict:
    chats = record.get("chats") if isinstance(record.get("chats"), dict) else {}
    raw = chats.get(str(chat)) if chat else None
    raw = raw if isinstance(raw, dict) else {}
    archived = {}
    for topic, row in (raw.get("archived") or {}).items() if isinstance(raw.get("archived"), dict) else ():
        if isinstance(topic, str) and topic and isinstance(row, dict) and _seconds(row.get("at")) is not None:
            archived[topic] = {
                "at": float(row["at"]),
                "job": _job_number({"job_id": row.get("job")}),
                "by": "auto" if row.get("by") == "auto" else "owner",
                **({"batch": str(row["batch"])} if row.get("batch") else {}),
                **({"reason": clean_why(row["reason"])} if row.get("reason") else {}),
            }
    keep = {}
    for topic, row in (raw.get("keep") or {}).items() if isinstance(raw.get("keep"), dict) else ():
        if isinstance(topic, str) and topic and isinstance(row, dict) and _seconds(row.get("at")) is not None:
            keep[topic] = {"at": float(row["at"]), "why": clean_why(row.get("why")) or DEFAULT_KEEP_WHY}
    lessons = []
    for row in raw.get("lessons") or () if isinstance(raw.get("lessons"), list) else ():
        if isinstance(row, dict) and clean_why(row.get("text")):
            lessons.append({"text": clean_why(row["text"]), "at": _seconds(row.get("at")) or 0.0})
    return {"archived": archived, "keep": keep, "lessons": lessons[-LESSONS_KEPT:]}


def read_chat(state_dir, chat) -> dict:
    """{archived, keep, lessons} of ``chat`` without taking a lock ({} fields when missing or unreadable)."""
    if not state_dir or not chat:
        return {"archived": {}, "keep": {}, "lessons": []}
    return _chat_view(read_object(path(state_dir)), chat)


def read_batches(state_dir) -> list[dict]:
    """Recorded automatic/manual scan batches, oldest first."""
    record = read_object(path(state_dir))
    rows = record.get("batches") if isinstance(record.get("batches"), list) else []
    return [dict(row) for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)]


def find_batch(state_dir, batch_id) -> dict | None:
    wanted = str(batch_id or "").strip()
    if not wanted:
        return None
    return next((row for row in reversed(read_batches(state_dir)) if row.get("id") == wanted), None)


def last_scan(state_dir, chat="") -> float:
    record = read_object(path(state_dir))
    if chat and isinstance(record.get("last_scans"), dict):
        at = _seconds(record["last_scans"].get(str(chat)))
        if at is not None:
            return at
    return _seconds(record.get("last_scan")) or 0.0


def slot_ran(state_dir, slot) -> bool:
    record = read_object(path(state_dir))
    ran = record.get("ran") if isinstance(record.get("ran"), list) else []
    return any(isinstance(x, (int, float)) and not isinstance(x, bool) and abs(float(x) - float(slot)) < 1.0 for x in ran)


def daily_due(state_dir, chat, now=None) -> bool:
    now = time.time() if now is None else float(now)
    return enabled() and now - last_scan(state_dir, chat) >= DAY


def active(state_dir, chat, latest_jobs: dict[str, int] | None = None) -> dict[str, dict]:
    """{topic: entry} of topics in ``chat`` whose archive entry still holds."""
    found = read_chat(state_dir, chat)["archived"]
    if not found:
        return {}
    out = {}
    for topic, entry in found.items():
        newest = latest_jobs[topic] if latest_jobs is not None and topic in latest_jobs else latest_job(state_dir, chat, topic)
        if holds(entry, newest):
            out[topic] = entry
    return out


def _alive(state_dir, chat, topic) -> bool:
    data = read_object(topic_file(Path(state_dir), topic))
    return bool(data) and data.get("chat_id") == chat and not retired_topic(state_dir, topic)


def _add_lesson(lessons: list[dict], why: str, now: float) -> list[dict]:
    text = clean_why(why)
    if not text or text in (DEFAULT_KEEP_WHY, UNDO_KEEP_WHY):
        return lessons[-LESSONS_KEPT:]
    key = text.casefold()
    kept = [row for row in lessons if clean_why(row.get("text")).casefold() != key]
    kept.append({"text": text, "at": now})
    return kept[-LESSONS_KEPT:]


def _load_mutable(file: Path) -> dict:
    try:
        record = read_for_write(file)
    except Unreadable as exc:
        raise ValueError("归档记录这会儿读不出来，没改，稍后再试") from exc
    return {
        "schema_version": SCHEMA,
        "chats": dict(record["chats"]) if isinstance(record.get("chats"), dict) else {},
        "batches": [dict(r) for r in (record.get("batches") or ()) if isinstance(r, dict) and isinstance(r.get("id"), str)],
        "ran": [float(x) for x in (record.get("ran") or ()) if isinstance(x, (int, float)) and not isinstance(x, bool)],
        "last_scan": _seconds(record.get("last_scan")) or 0.0,
        "last_scans": {str(k): float(v) for k, v in (record.get("last_scans") or {}).items()
                       if isinstance(k, str) and _seconds(v) is not None} if isinstance(record.get("last_scans"), dict) else {},
    }


def set_archived(state_dir, chat, topic, archived: bool, *, by="owner", why="", job=None, keep_on_restore=True, now=None) -> bool:
    """Archive or unarchive ``topic`` in ``chat``; returns whether effective state changed.

    Unarchiving with ``keep_on_restore=True`` records ``topic`` in ``keep`` so automatic scans do not archive it again;
    archiving by the owner clears any earlier ``keep`` on that topic.
    """
    now = time.time() if now is None else float(now)
    newest = latest_job(state_dir, chat, topic) if job is None else int(job or 0)
    file = path(state_dir)
    with resource_lock("web-archive", str(file)):
        data = _load_mutable(file)
        view = _chat_view(data, chat)
        arch_map = {k: v for k, v in view["archived"].items() if k == topic or _alive(state_dir, chat, k)}
        keep_map = {k: v for k, v in view["keep"].items() if k == topic or _alive(state_dir, chat, k)}
        lessons = list(view["lessons"])
        was_holding = holds(arch_map.get(topic), newest)
        changed = False
        if archived:
            entry = {
                "at": now,
                "job": newest,
                "by": "auto" if by == "auto" else "owner",
                **({"reason": clean_why(why)} if clean_why(why) else {}),
            }
            if not was_holding or arch_map.get(topic, {}).get("job") != newest:
                changed = True
            arch_map[topic] = entry
            if by != "auto":
                keep_map.pop(topic, None)
        else:
            if topic in arch_map:
                arch_map.pop(topic, None)
                if was_holding:
                    changed = True
            if keep_on_restore:
                note = clean_why(why) or DEFAULT_KEEP_WHY
                if keep_map.get(topic, {}).get("why") != note:
                    changed = True
                keep_map[topic] = {"at": now, "why": note}
                lessons = _add_lesson(lessons, why, now)
        data["chats"][str(chat)] = {"archived": arch_map, "keep": keep_map, "lessons": lessons}
        write_json(file, data, ensure_ascii=False, indent=1)
    return changed


def mark_scanned(state_dir, chat, *, slot=None, now=None) -> None:
    """Record that a scheduled scan checked ``chat`` at ``now`` (even when 0 topics matched)."""
    now = time.time() if now is None else float(now)
    file = path(state_dir)
    with resource_lock("web-archive", str(file)):
        data = _load_mutable(file)
        data["last_scan"] = now
        data["last_scans"][str(chat)] = now
        if slot is not None and not any(abs(x - float(slot)) < 1.0 for x in data["ran"]):
            data["ran"] = [*data["ran"], float(slot)][-RAN_KEPT:]
        write_json(file, data, ensure_ascii=False, indent=1)


def record_batch(state_dir, chat, items: list[dict], *, by="auto", slot=None, now=None) -> dict | None:
    """Archive ``items`` ([{topic, job, label, reason}]) as one reversible batch; None when nothing remained eligible."""
    now = time.time() if now is None else float(now)
    file = path(state_dir)
    with resource_lock("web-archive", str(file)):
        data = _load_mutable(file)
        if slot is not None and any(abs(x - float(slot)) < 1.0 for x in data["ran"]):
            return None
        view = _chat_view(data, chat)
        arch_map = dict(view["archived"])
        keep_map = dict(view["keep"])
        batch_id = "a" + secrets.token_hex(4)
        applied, labels = [], []
        for item in items:
            topic = str(item.get("topic") or "")
            if not topic or topic in keep_map or not _alive(state_dir, chat, topic):
                continue
            expected_job = int(item.get("job") or 0)
            current_job = latest_job(state_dir, chat, topic)
            if current_job > expected_job or holds(arch_map.get(topic), current_job):
                continue
            arch_map[topic] = {
                "at": now,
                "job": current_job,
                "by": "auto" if by == "auto" else "owner",
                "batch": batch_id,
                **({"reason": clean_why(item.get("reason"))} if clean_why(item.get("reason")) else {}),
            }
            applied.append(topic)
            if item.get("label"):
                labels.append(str(item["label"]))
        data["last_scan"] = now
        data["last_scans"][str(chat)] = now
        if slot is not None and not any(abs(x - float(slot)) < 1.0 for x in data["ran"]):
            data["ran"] = [*data["ran"], float(slot)][-RAN_KEPT:]
        if not applied:
            write_json(file, data, ensure_ascii=False, indent=1)
            return None
        batch = {
            "id": batch_id,
            "chat": str(chat),
            "at": now,
            "by": "auto" if by == "auto" else "owner",
            **({"slot": float(slot)} if slot is not None else {}),
            "topics": applied,
            "labels": labels,
            "state": "done",
        }
        data["chats"][str(chat)] = {"archived": arch_map, "keep": keep_map, "lessons": view["lessons"]}
        data["batches"] = [*data["batches"], batch][-BATCHES_KEPT:]
        write_json(file, data, ensure_ascii=False, indent=1)
        return batch


def undo_batch(state_dir, batch_id, *, now=None) -> dict | None:
    """Undo ``batch_id``: unarchive its topics and mark them in ``keep`` so future automatic scans leave them alone."""
    wanted = str(batch_id or "").strip()
    if not wanted:
        return None
    now = time.time() if now is None else float(now)
    file = path(state_dir)
    with resource_lock("web-archive", str(file)):
        data = _load_mutable(file)
        target = next((row for row in reversed(data["batches"]) if row.get("id") == wanted), None)
        if target is None:
            return None
        chat = str(target.get("chat") or "")
        if target.get("state") == "undone" or not chat:
            return dict(target)
        view = _chat_view(data, chat)
        arch_map = dict(view["archived"])
        keep_map = dict(view["keep"])
        restored = []
        for topic in target.get("topics") or ():
            entry = arch_map.get(topic)
            if isinstance(entry, dict) and entry.get("batch") == wanted:
                arch_map.pop(topic, None)
                restored.append(topic)
            if isinstance(topic, str) and topic:
                keep_map[topic] = {"at": now, "why": UNDO_KEEP_WHY}
        target["state"] = "undone"
        target["undone_at"] = now
        target["restored"] = restored
        data["chats"][chat] = {"archived": arch_map, "keep": keep_map, "lessons": view["lessons"]}
        write_json(file, data, ensure_ascii=False, indent=1)
        return dict(target)
