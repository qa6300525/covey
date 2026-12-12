"""Topics the owner ended (终结) on the web page's 看板: ``<state>/web/ended.json`` {chat: {topic: {at, job}}}.

An ended topic leaves 要你处理 and shows as 已停止 (tone ``cancelled``) while its latest task is still the one it was ended at
(``job``): a new turn (the owner's word, a retry) brings it back by itself. Kept apart from the pinned board's record
(app/panels/pins.py ``dismissed``), so it works with the board off; nothing about a job or a question changes here.
"""
from __future__ import annotations

from pathlib import Path

from covey.core.jobs import topic_job_records
from covey.core.locks import resource_lock
from covey.core.state import read_object, write_json

# The tones an end turns into 已停止; a question (等你) and a turn at work stay as they are.
ENDABLE = frozenset({"stopped", "stuck", "result"})


def path(state_dir) -> Path:
    return Path(state_dir) / "web" / "ended.json"


def _job_number(record) -> int:
    try:
        return int((record or {}).get("job_id") or 0)
    except (TypeError, ValueError):
        return 0


def latest_job(state_dir, chat, topic) -> int:
    """The topic's highest job number in ``chat`` (0 for none)."""
    return max((_job_number(r) for r in topic_job_records(Path(state_dir), topic, chat_id=chat)), default=0)


def mark(state_dir, chat, topic, at, job=None) -> None:
    """Record ``topic`` as ended at ``at`` with its latest task ``job`` (read when None)."""
    job = latest_job(state_dir, chat, topic) if job is None else int(job or 0)
    target = path(state_dir)
    with resource_lock("web-ended", str(target)):
        data = read_object(target)
        rows = data.get(chat) if isinstance(data.get(chat), dict) else {}
        rows = {**rows, topic: {"at": float(at), "job": job}}
        write_json(target, {**data, chat: rows})


def entry(state_dir, chat, topic) -> dict:
    """The topic's end record ({} for none)."""
    rows = read_object(path(state_dir)).get(chat)
    value = rows.get(topic) if isinstance(rows, dict) else None
    return value if isinstance(value, dict) else {}


def holds(value, latest_record) -> bool:
    """Whether an end record still holds: no task newer than the one it was ended at."""
    return bool(value) and _job_number(latest_record) <= int(value.get("job") or 0)


def active(state_dir, chat) -> dict:
    """{topic: record} of the ended topics in ``chat`` that still hold (each checked against its job records)."""
    rows = read_object(path(state_dir)).get(chat)
    if not isinstance(rows, dict):
        return {}
    return {topic: value for topic, value in rows.items()
            if isinstance(value, dict) and latest_job(state_dir, chat, topic) <= int(value.get("job") or 0)}
