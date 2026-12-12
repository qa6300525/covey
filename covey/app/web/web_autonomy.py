"""The cards that went on by themselves lately, on the web page's 设置 (``config.autonomy``'s ``recent``, docs/web.md 设置条目): each
with its topic, the options the Bridge picked, where it stands and whether 停下来 and 改选 still apply.

``recent`` lists the cards of the owner's topics that went on by themselves (夜间托管 or 忙碌托管) in the last RECENT_DAYS days, the
newest first, at most RECENT_MOST (``recent_total`` says how many there were): the cards the 早晚汇总 lists (app/panels/digest.py
``auto_answered_in``), each read as its topic's settled card reads it (core/night_auto_advance.py ``controls``). It reads the
questions' and the jobs' indexes in memory (core/store.py), never the disk file by file, and is built again only when they moved
(``stamp``: the answered questions', and the turns of the cards it listed) or an hour went by; the page's 设置 is pushed again when
the stamp moves (app/web/web_settings.py ``stamps``), so a card that just went on, was stopped or chosen again shows at once.
"""
from __future__ import annotations

import threading
from pathlib import Path

from covey.app.panels import digest
from covey.core import night_auto_advance
from covey.core.jobs import records_dir
from covey.core.store import directory_store

RECENT_DAYS = 7
RECENT_MOST = 20
TITLE_MOST = 40  # Characters of a topic's title on a row.

_built: dict = {}  # str(state) -> (what it was built from, the view, the turns' job ids it reads).
_lock = threading.Lock()


def job_ids(records) -> frozenset:
    """The job ids of the turns the cards ``records`` started (``continuation_job_id``), as an int and as text: a record may
    hold either, and the jobs' index keys them as written."""
    found = set()
    for record in records:
        raw = str(record.get("continuation_job_id") or "")
        if raw.isdigit():
            found.update((int(raw), raw))
    return frozenset(found)


def questions_stamp(state) -> tuple:
    return directory_store(Path(state) / "questions").stamp(status="answered")


def jobs_stamp(state, ids) -> tuple:
    return directory_store(records_dir(Path(state))).stamp(job_id=ids) if ids else (0, 0)


def stamp_of(state, ids) -> tuple:
    """What ``recent`` reads, as the indexes in memory have it: the answered questions' stamp and the turns' ``ids``."""
    return questions_stamp(state), jobs_stamp(state, ids)


def stamp(state) -> tuple:
    """``stamp_of`` the turns ``recent`` listed last: what moves when a card goes on, is stopped or chosen again, or its turn
    ends. Reads nothing from the disk."""
    with _lock:
        kept = _built.get(str(state))
    return stamp_of(state, kept[2] if kept else frozenset())


def item(state, at, record, jobs) -> dict:
    """One card of ``recent``: its token, topic (key, T number, title), the options picked, the mode that stamped it, its level
    and its window's name (data contract v101), when it went on (``at``, epoch seconds) and its state and controls
    (core/night_auto_advance.py ``controls``; ``jobs``: the turns by id)."""
    topic = str(record.get("topic_id") or "")
    label, title = digest.topic_label(state, topic)
    job = jobs.get(str(record.get("continuation_job_id") or ""))
    found = night_auto_advance.controls(record, str(job.get("status") or "") if job else "")
    plan = night_auto_advance.plan(record)
    return {"token": str(record.get("token") or ""), "topic_key": topic,
            **({"topic_number": int(label[1:])} if label[1:].isdigit() else {}),
            "title": title if len(title) <= TITLE_MOST else title[:TITLE_MOST - 1] + "…",
            "pick": night_auto_advance.pick_summary(record),
            "mode": night_auto_advance.stamped_mode(plan), "level": night_auto_advance.level_of(plan),
            "label": night_auto_advance.label_of(plan), "at": at, **found}


def recent(state, chat, now) -> dict:
    """{"recent": [item], "recent_total": n}: ``chat``'s cards that went on by themselves in the last RECENT_DAYS days at ``now``,
    the newest RECENT_MOST of them; the last one built while nothing it reads moved."""
    state = Path(state)
    with _lock:
        kept = _built.get(str(state))
    hour = int(now // 3600)
    if kept is not None and kept[0] == (chat, stamp_of(state, kept[2]), hour):
        return kept[1]
    # Each stamp taken before what it covers is read: a change in between moves the next one, so it is built again.
    questions = questions_stamp(state)
    found = digest.auto_answered_in(state, chat, now - RECENT_DAYS * 86400, now)
    shown = found[:RECENT_MOST]
    ids = job_ids(record for _, record in shown)
    turns = jobs_stamp(state, ids)
    jobs = {str(job.get("job_id")): job
            for _, job in directory_store(records_dir(state)).query(job_id=ids, readonly=True)} if ids else {}
    view = {"recent": [item(state, at, record, jobs) for at, record in shown], "recent_total": len(found)}
    with _lock:
        _built[str(state)] = ((chat, (questions, turns), hour), view, ids)
    return view
