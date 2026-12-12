"""按月归档 (COVEY_ARCHIVE_DAYS, off unset): the records of jobs that ended long ago leave jobs/ for jobs/archive/<YYYY-MM>/,
their process records (traces/) with them, and a read of one by its key or its number still finds it (T1138).

jobs/ held 9,600 records after two months, listed whole by every process now and then (core/store.py LIST_SECONDS), read
whole at each start of the Bridge and in every daily maintenance and backup; it grew by about 260 a day. The records a
reader may still want stay: those not ended, those of the last COVEY_ARCHIVE_DAYS days, the newest TURNS_KEPT of each topic
with a job of the last TOPIC_DAYS days (the web page draws them with their records, app/web/web_collect.py), those a question
still open waits on, those whose result the outbox may still send, and a chain of retries goes whole or not at all.

Each move is a rename on the same disk under the record's lock (the writers' lock, core/jobs.py), its manifest line first:
``.manifest.jsonl`` of the month, ``in`` with the record's indexed fields, ``out`` when it comes back. A reader (core/jobs.py
read_job_record, find_job_record, max_job_id; core/trace_store.py load_trace) looks here only when jobs/ has no such file;
a writer (upsert_job_record and the others) puts an archived record back first (``restore``), and the first record of a new
job of a topic brings back what jobs/ lacks of the topic's newest TURNS_KEPT (``revive_topic``), so the web page draws its turns
whole again; a reader of a topic whose records all left reads them where they are (``topic_records``).
A release without this module does not know these folders: scripts/deploy_bridge.sh refuses it while any record is here
(``covey_maintenance.py --unarchive`` puts them all back)."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from covey.core import butler_tracks, file_cache
from covey.core.locks import resource_lock
from covey.core.state import read_object
from covey.core.statuses import NOT_ENDED, OPEN_QUESTIONS

ARCHIVE = "archive"  # jobs/archive/, traces/archive/
DEFAULT_DAYS = 30  # 已结束超过 30 天的任务记录默认按月归档。
FORMAT = 1  # jobs/archive/FORMAT: {"format": 1}. scripts/deploy_bridge.sh refuses a release whose FORMAT is lower.
FORMAT_FILE = "FORMAT"
MANIFEST = ".manifest.jsonl"  # Not *.json: no glob of records takes it.
MONTH = re.compile(r"\d{4}-\d{2}")
DAY = 86400
# The web page's full look (app/web/web_collect.py TOPIC_DAYS, TURNS_KEPT): the topics with a job of the last 30 days, the newest
# 100 turns of each, each drawn with its job's record. Kept here, not imported: core does not import app.
TOPIC_DAYS = 30
TURNS_KEPT = 100
BATCH = 500  # Records one maintenance run moves at most; the rest go the next day.
CACHE_SECONDS = 10.0  # How long a process trusts what it read of the manifests; a miss looks in the month folders anyway.
# Questions a job's record stays for: still waiting, or put aside (不处理, which goes back to pending on 撤销).
WAITING_QUESTIONS = OPEN_QUESTIONS | {"set_aside"}
# The record fields the manifest keeps of each record, for a find by number or by topic without reading it (core/store.py).
FIELDS = ("topic_id", "chat_id", "job_id", "status", "request_id", "updated_at", "retry_of")

_cache: dict[str, tuple[float, object, dict, dict]] = {}  # key -> (checked_at, dir_stamp, {month: manifest_stamp}, index)
_guard = threading.Lock()


def days(environ=None) -> int:
    """按月归档默认保留最近 DEFAULT_DAYS 天（30 天）热记录。"""
    return DEFAULT_DAYS


def folder(state) -> Path:
    return Path(state) / "jobs" / ARCHIVE


def trace_folder(state) -> Path:
    return Path(state) / "traces" / ARCHIVE


def _hot(state, name) -> Path:
    return Path(state) / "jobs" / name


def _trace_names(name):
    """The process record file names of the job record ``name``: core/trace_store.py trace_path, plain and gzipped."""
    stem = name[:-len(".json")]
    return (stem + ".jsonl", stem + ".jsonl.gz")


def _raw_stamp(path: Path):
    """Unwatched (ino, mtime_ns, size) stat with transient ESTALE retry; None if absent."""
    try:
        st = file_cache.retry_transient(lambda: os.stat(path))
    except OSError:
        return None
    return st.st_ino, st.st_mtime_ns, st.st_size


def _months(state) -> list[str]:
    def scan():
        with os.scandir(folder(state)) as entries:
            return sorted(entry.name for entry in entries if MONTH.fullmatch(entry.name) and entry.is_dir())
    try:
        return file_cache.retry_transient(scan)
    except OSError:
        return []


def _index(state) -> dict:
    """name -> (month, fields) of every record the manifests say is archived, validated by archive directory and
    manifest file stamps so unchanged manifests are never re-parsed after CACHE_SECONDS."""
    key, now = str(Path(state)), time.monotonic()
    with _guard:
        kept = _cache.get(key)
    if kept is not None and now - kept[0] < CACHE_SECONDS:
        return kept[3]
    root = folder(state)
    dir_stamp = _raw_stamp(root)
    if dir_stamp is None:
        with _guard:
            _cache[key] = (now, None, {}, {})
        return {}
    months = list(kept[2]) if (kept is not None and kept[1] == dir_stamp) else _months(state)
    manifest_stamps = {month: _raw_stamp(root / month / MANIFEST) for month in months}
    if kept is not None and kept[1] == dir_stamp and manifest_stamps == kept[2]:
        with _guard:
            _cache[key] = (now, dir_stamp, manifest_stamps, kept[3])
        return kept[3]
    index = {}
    for month in months:
        try:
            lines = file_cache.retry_transient(lambda m=month: (root / m / MANIFEST).read_text(encoding="utf-8")).splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except ValueError:
                continue  # A line cut short by a crash: the month folder itself still says what is there.
            name = row.get("name") if isinstance(row, dict) else None
            if not isinstance(name, str):
                continue
            if row.get("op") == "in":
                index[name] = (month, row.get("fields") if isinstance(row.get("fields"), dict) else {})
            elif row.get("op") == "out" and index.get(name, ("",))[0] == month:
                index.pop(name)
    with _guard:
        _cache[key] = (now, dir_stamp, manifest_stamps, index)
    return index


def _forget(state):
    with _guard:
        _cache.pop(str(Path(state)), None)


def locate(state, name) -> Path | None:
    """Where the archived record ``name`` (a jobs/ file name) is, None when it is not archived."""
    index = _index(state)
    if not index and not folder(state).is_dir():
        return None
    entry = index.get(name)
    if entry is not None:
        path = folder(state) / entry[0] / name
        if path.is_file():
            return path
    for month in reversed(_months(state)):  # What the manifests read CACHE_SECONDS ago may miss a move since.
        path = folder(state) / month / name
        if path.is_file():
            return path
    return None


def _read(path) -> dict | None:
    found = file_cache.read_object_cached(path, copy_result=True)
    if found:
        return found
    try:
        value = json.loads(file_cache.retry_transient(lambda: Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def read_archived(path) -> dict | None:
    """The archived record of the jobs/ file ``path`` (core/jobs.py read_job_record when jobs/ has none), None otherwise."""
    path = Path(path)
    if path.parent.name != "jobs" or not path.name.endswith(".json"):
        return None
    found = locate(path.parent.parent, path.name)
    return _read(found) if found is not None else None


def _matches(fields, number, filters):
    if str(fields.get("job_id")) != str(number):
        return False
    return all(fields.get(name) == value for name, value in filters.items() if value)


def find_by_number(state, number, **filters) -> dict | None:
    """The archived record of job ``number`` (and ``filters``: topic_id, chat_id), None when none is archived."""
    for name, (month, fields) in sorted(_index(state).items()):
        if _matches(fields, number, filters):
            found = _read(folder(state) / month / name)
            if found is not None:
                return found
    return None


def archived_topic_ids(state) -> set[str]:
    """The topics with an archived record, from the manifests alone (no record read). A topic all of whose records left
    jobs/ is in no query of jobs/ any more: the 编号总账 (app/web/web_ledger.py) tells it from a topic that never had one."""
    return {topic for _, fields in _index(state).values() if isinstance(topic := fields.get("topic_id"), str) and topic}


def max_job_id(state) -> int:
    """The largest job number of an archived record, 0 without one (core/jobs.py max_job_id)."""
    numbers = [fields.get("job_id") for _, fields in _index(state).values()]
    return max((int(n) for n in numbers if isinstance(n, int) or (isinstance(n, str) and n.isdigit())), default=0)


def trace_paths(state, name) -> list[Path]:
    """The archived process record files of the job whose record is jobs/``name`` (core/jobs.py job_file's name), plain
    first, as they are there. Names, not keys, here and below: core/jobs.py imports this module, not this one it."""
    record = locate(state, name)
    months = [record.parent.name] if record is not None else list(reversed(_months(state)))
    return [trace_folder(state) / month / each for month in months for each in _trace_names(name)
            if (trace_folder(state) / month / each).is_file()]


def _append(path, row) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def _ensure_month(state, month) -> Path:
    root = folder(state)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    marker = root / FORMAT_FILE
    if not marker.exists():
        marker.write_text(json.dumps({"format": FORMAT}) + "\n")
    (root / month).mkdir(mode=0o700, exist_ok=True)
    (trace_folder(state) / month).mkdir(mode=0o700, parents=True, exist_ok=True)
    return root / month


def _told(state, name) -> None:
    """The other processes and this one hear that jobs/``name`` came or went: its journal line (their stores read it again by
    name and find it there or gone, core/store.py) and this process's own store."""
    from covey.core.store import invalidate_directory, note_change
    folder_ = Path(state) / "jobs"
    note_change(folder_, name)
    invalidate_directory(folder_, name)


def archive_one(state, name, month, still) -> bool:
    """Move the record jobs/``name`` (core/jobs.py job_file's name) and its process record into ``month``, under the record's
    lock and the process record's, when ``still(record)`` holds for the record as it is now (the caller's checks: ended, no
    runner, old enough). Whether it moved."""
    hot = _hot(state, name)
    with resource_lock("record", hot.absolute()):
        record = _read(hot)
        if record is None or record.get("status") in NOT_ENDED or not still(record):
            return False
        target = _ensure_month(state, month)
        plain = Path(state) / "traces" / _trace_names(name)[0]
        with resource_lock("trace-store", str(plain)):
            traces = [each for each in _trace_names(name) if (Path(state) / "traces" / each).is_file()]
            _append(target / MANIFEST, {"op": "in", "name": name, "key": record.get("key"), "at": time.time(), "traces": traces,
                                        "fields": {f: record[f] for f in FIELDS if isinstance(record.get(f), (str, int))}})
            os.rename(hot, target / name)  # One rename on the same disk: the record is in one place or the other.
            for each in traces:
                try:
                    os.rename(Path(state) / "traces" / each, trace_folder(state) / month / each)
                except FileNotFoundError:
                    pass
    _forget(state)
    _told(state, name)
    return True


def _bring_back(state, name, month) -> bool:
    """Move jobs/archive/``month``/``name`` and its process record back where they were, under the record's lock and the process
    record's, its manifest line after; whether it moved (not when jobs/ has one by that name or it is no longer there). The
    caller tells the others once it is done (``_settled``): a batch reads the manifests once, not once a record."""
    hot, found = _hot(state, name), folder(state) / month / name
    with resource_lock("record", hot.absolute()):
        if hot.exists() or not found.is_file():
            return False
        plain = Path(state) / "traces" / _trace_names(name)[0]
        with resource_lock("trace-store", str(plain)):
            os.rename(found, hot)
            for each in _trace_names(name):
                source = trace_folder(state) / month / each
                if source.is_file() and not (Path(state) / "traces" / each).exists():
                    os.rename(source, Path(state) / "traces" / each)
            _append(folder(state) / month / MANIFEST, {"op": "out", "name": name, "at": time.time()})
    return True


def _settled(state, names) -> None:
    """Records ``names`` came back: this process reads the manifests again next time, every store hears of each (``_told``)."""
    if names:
        _forget(state)
    for name in names:
        _told(state, name)


def _restore_name(state, name) -> bool:
    found = locate(state, name)
    if found is None or not _bring_back(state, name, found.parent.name):
        return False
    _settled(state, [name])
    return True


def restore(state, name) -> bool:
    """Put the archived record jobs/``name`` (and its process record) back in jobs/ before it is written: a writer of
    core/jobs.py or core/trace_store.py would otherwise write a new record beside it with only its own fields. Whether one
    came back; nothing to do (one stat) when there is no archive."""
    if not _index(state) and not folder(state).is_dir():
        return False
    return _restore_name(state, name)


def revive_topic(state, topic_id) -> int:
    """The topic ``topic_id`` has a new job, or the web page draws it again (fetched back or pinned, app/web/web_ops.py
    topic_fetch, app/web/web_collect.py): bring back those of its archived records that are among its newest TURNS_KEPT, so
    jobs/ holds them as the web page draws them, and no more. A topic with TURNS_KEPT records in jobs/ already reads no
    manifest: what it has archived is older than those, and each such record brought back went out again at the next daily
    maintenance while a new turn of the topic waited behind the move under its lock (13 s typical, up to 54 s). A 代答 topic
    (not on the page) and the butler's own (in use, its newest turns never leave) bring back none. How many came back."""
    if not topic_id or not folder(state).is_dir():
        return 0
    from covey.core.store import directory_store
    data = read_object(Path(state) / "topics" / topic_id / "topic.json")  # core/topics.py topic_file; it imports core/jobs.py.
    if data.get("proxy") or butler_tracks.track_of(topic_id, data.get("chat_id")) is not None:
        return 0
    hot = [int(value) for value in directory_store(Path(state) / "jobs").field_values("job_id", topic_id=topic_id)
           if str(value).isdigit()]
    if len(hot) >= TURNS_KEPT:
        return 0
    # What this process read of the manifests, CACHE_SECONDS at most since another's move: no topic's new job parses them whole.
    archived = [(_number(fields), name, month) for name, (month, fields) in _index(state).items()
                if fields.get("topic_id") == topic_id]
    newest = sorted([*((number, "", "") for number in hot), *archived], key=lambda row: row[0], reverse=True)[:TURNS_KEPT]
    back = [name for _, name, month in newest if name and _bring_back(state, name, month)]
    _settled(state, back)
    return len(back)


def topic_records(state, topic_id) -> list[dict]:
    """The newest TURNS_KEPT archived records of the topic ``topic_id``, newest first, read where they are: a reader of a topic
    whose records left jobs/ (the butler's topic_read of a topic quiet for a month) sees its last turns, none moved back for
    it. [] without any."""
    if not topic_id:
        return []
    mine = sorted(((name, month, fields) for name, (month, fields) in _index(state).items() if fields.get("topic_id") == topic_id),
                  key=lambda row: _number(row[2]), reverse=True)
    return [found for name, month, _ in mine[:TURNS_KEPT] if (found := _read(folder(state) / month / name)) is not None]


def topics_of(state, chats) -> dict:
    """topic id -> (its chat, the last change of its archived records in epoch seconds) of every topic of ``chats`` the manifests
    hold, from the fields they keep (nothing read): a topic quiet a month whose records all left jobs/ is in no reading of jobs/,
    and the web page's 历史话题目录 (app/web/web_collect.py) lists it from here."""
    chats, found = set(chats), {}
    for _, fields in _index(state).values():
        topic, chat = fields.get("topic_id"), fields.get("chat_id")
        if isinstance(topic, str) and topic and chat in chats:
            at = _stamp(fields.get("updated_at")) or 0.0
            if topic not in found or at > found[topic][1]:
                found[topic] = (chat, at)
    return found


def changed_since(state, since) -> list[dict]:
    """The archived records whose manifest says they last changed at or after ``since`` (epoch seconds), read whole: what a
    count over a window that reaches back past jobs/ adds (app/panels/report_data.py). A record moved since the manifests
    were read, or unreadable, is left out."""
    found = []
    for name, (month, fields) in _index(state).items():
        at = _stamp(fields.get("updated_at"))
        if at is not None and at >= since:
            record = _read(folder(state) / month / name)
            if record is not None:
                found.append(record)
    return found


def change_days(state) -> set[str]:
    """The local dates (``2026-11-03``) on which an archived record last changed, from the manifests alone."""
    stamps = (_stamp(fields.get("updated_at")) for _, fields in _index(state).values())
    return {datetime.fromtimestamp(at).strftime("%Y-%m-%d") for at in stamps if at is not None}


def unarchive_all(state, say=lambda line: None) -> int:
    """Every archived record back in jobs/ (covey_maintenance.py --unarchive), before a release that does not know the archive
    runs here (scripts/deploy_bridge.sh refuses it until then). How many came back; it can be stopped and run again."""
    moved = 0
    for month in _months(state):
        try:
            with os.scandir(folder(state) / month) as entries:
                names = sorted(entry.name for entry in entries if entry.name.endswith(".json") and not entry.name.startswith("."))
        except OSError:
            continue
        for name in names:
            if _bring_back(state, name, month):
                _settled(state, [name])
                moved += 1
            else:
                say(f"没挪回 {month}/{name}：jobs/ 里已经有同名记录，或它不在了")
    return moved


def archived_count(state) -> int:
    """How many records the month folders hold (a listing of each, for the deploy check and the diagnostics)."""
    total = 0
    for month in _months(state):
        try:
            with os.scandir(folder(state) / month) as entries:
                total += sum(1 for entry in entries if entry.name.endswith(".json") and not entry.name.startswith("."))
        except OSError:
            continue
    return total


# Which records go (the maintenance rule ArchiveJobs, core/maintenance_rules.py) ------------------------------------------

def _stamp(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _number(fields) -> int:
    value = fields.get("job_id")
    return int(value) if isinstance(value, int) or (isinstance(value, str) and value.isdigit()) else 0


def changed_at(record) -> float | None:
    return _stamp(record.get("updated_at")) or _stamp(record.get("created_at"))


def month_of(record) -> str:
    """The month a record is archived under: of its last change (an ended record changes no more), local time."""
    return datetime.fromtimestamp(changed_at(record) or time.time()).strftime("%Y-%m")


def _outbox_waits(record) -> bool:
    """A saved result app/turns/outbox.py may still send (its ``due`` before the time test)."""
    return (record.get("outbox_version") == 1 and record.get("delivery_ok") is not True
            and record.get("outbox_state") not in {"paused", "delivered"})


def select(records, live, now, days_, questions, pinned=()) -> list[tuple[str, str]]:
    """(key, month) of each record to archive now, oldest first: ended, no runner of it alive (``live``: their keys), last
    changed ``days_`` days ago or more, not among the newest TURNS_KEPT of a topic with a job of the last TOPIC_DAYS days
    or pinned or fetched back on the web workbench (``pinned``), no question still waiting on it (``questions``), no result the outbox may
    still send, and the whole chain of its retries (``retry_of``) as old. Reads nothing: ``records`` are every job record,
    as the store has them."""
    cutoff, recent = now - days_ * DAY, now - TOPIC_DAYS * DAY
    waiting = {row.get("job_key") for row in questions if row.get("status", "pending") in WAITING_QUESTIONS}
    pinned_topics = frozenset(pinned or ())
    by_topic: dict = {}
    for record in records:
        by_topic.setdefault(record.get("topic_id"), []).append(record)
    kept = set()
    for topic_id, rows in by_topic.items():
        if topic_id in pinned_topics or any((changed_at(row) or now) >= recent for row in rows):
            rows = sorted(rows, key=_number, reverse=True)
            kept.update(row.get("key") for row in rows[:TURNS_KEPT])

    def goes(record):
        key, at = record.get("key"), changed_at(record)
        return (isinstance(key, str) and key and record.get("status") and record.get("status") not in NOT_ENDED
                and key not in live and at is not None and at < cutoff and key not in kept and key not in waiting
                and not _outbox_waits(record))
    # A chain of retries goes whole: auto_retry, policy_retry and revisits find "who retried me" by retry_of.
    parent = {}

    def root(key):
        while parent.get(key, key) != key:
            key = parent[key]
        return key
    for record in records:
        key, earlier = record.get("key"), record.get("retry_of")
        if isinstance(key, str) and isinstance(earlier, str) and earlier:
            parent[root(key)] = root(earlier)
    groups: dict = {}
    for record in records:
        if isinstance(record.get("key"), str):
            groups.setdefault(root(record["key"]), []).append(record)
    chosen = [record for members in groups.values() if all(goes(member) for member in members) for record in members]
    chosen.sort(key=lambda record: (changed_at(record) or 0, record["key"]))
    return [(record["key"], month_of(record)) for record in chosen]
