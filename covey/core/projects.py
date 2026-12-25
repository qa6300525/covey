"""专项 (docs/architecture.md 专项, phase 2, in development, off by default): a long job the butler hands to
one lead topic (the 负责人) that dispatches and follows several member topics. This module is the foundation and nothing
else: the record <state>/projects/<id>.json, its state machine (``PROJECT_TRANSITIONS``), the lead topic's id and the
topic.json ``project`` field ({id, role}) that says a topic is a project's lead or one of its members. No entry builds a
record yet (upgrade, the card and the lead's runs are later packages); with COVEY_PROJECTS unset every predicate here
is False and ``cells`` is empty, so nothing else in the product changes.

Roles: a ``lead`` topic belongs to the butler's family (core/butler.py ``is_butler_topic`` counts it, ``is_butler_root``
does not; its Traits row is LEAD); a member topic (``role`` "thread" on disk, ``MEMBER`` in the code) is an ordinary topic that core/placement.py gives
its own role (project_member). The lead's topic id comes from the chat and the project (``lead_topic_id``), so it is never a
message's alias and no event routes to it by accident.

Fields written for phase 3 and read by nothing now: ``leader``, ``claims``, ``agreements``, ``place``.

Standard library and core only: the MCP server imports core/butler.py, which imports this."""
from __future__ import annotations

import contextlib
import copy
import hashlib
import math
import re
import threading
import time
import uuid
from collections import namedtuple
from pathlib import Path

from covey.core import env as cenv, lanes
from covey.core.locks import resource_lock
from covey.core import state as cstate
from covey.core.state import keyed_json_path, read_object, write_json

ENV = "COVEY_PROJECTS"  # ``1``: on; anything else, unset too: off.
FOLDER = "projects"
SCHEMA = 1

ACTIVE, PAUSED, DONE, CANCELLED = "active", "paused", "done", "cancelled"
MERGED = "merged"  # state_reason of a project 整理专项 merged into another (cancelled; its topics are the other's now).
DOWNGRADED = "downgraded"  # The record's state_reason of a project the owner turned back (its state is cancelled).
# Rule 4: the only way a project's state moves. cancelled is final; done goes back to active only when the owner speaks
# in the project again (app/project_loop.py reopen).
PROJECT_TRANSITIONS = {ACTIVE: {PAUSED, DONE, CANCELLED}, PAUSED: {ACTIVE, DONE, CANCELLED}, DONE: {ACTIVE}, CANCELLED: set()}
STATES = frozenset(PROJECT_TRANSITIONS)

LEAD, MEMBER = "lead", "thread"  # topic.json project.role. A project topic is a ``member`` in the code; its role stays "thread" on disk, as an older release's task runner reads it.
ROLES = (LEAD, MEMBER)

# The defaults for the guards of a later package (the lead's runs, the loop): not read here.
DEFAULT_WAKES = 30  # Wake-ups in a row with no one stepping in.
# Projects active at the same time: a guard against a runaway, not a quota for the owner to manage. A new project at the
# limit first folds the quietest one away (app/project_loop.py make_room); a folded or stopped one does not count.
MAX_ACTIVE = 50

NAME_CHARS = 60
GOAL_CHARS = 2000
ID_RE = re.compile(r"[0-9a-z]{6,32}")
TOPIC_RE = re.compile(r"[0-9a-f]{16,128}")


def enabled() -> bool:
    """Whether COVEY_PROJECTS=1 (only ``1``; read on every call). The predicates below are all False without it."""
    return str(cenv.get(ENV, "")).strip() == "1"


MEMORY_ENV = "COVEY_PROJECT_MEMORY"  # ``1``: the project's memory and library reach its topics, the lead and the card's 资料库 (docs/butler.md).


def memory_enabled() -> bool:
    """Whether COVEY_PROJECTS=1 and COVEY_PROJECT_MEMORY=1 (read on every call). Off: the memory is still one place
    (core/project_memory.py), but nothing is put into a topic's turn, no answer is noted and no library is kept."""
    return enabled() and str(cenv.get(MEMORY_ENV, "")).strip() == "1"


def valid_id(project_id) -> bool:
    return isinstance(project_id, str) and ID_RE.fullmatch(project_id) is not None


def new_id() -> str:
    """A fresh project id: 12 hex digits."""
    return uuid.uuid4().hex[:12]


def lead_topic_id(chat_id, project_id) -> str:
    """The topic id of project ``project_id``'s lead in ``chat_id``: hex like every topic id (app/topics.py Topics.target
    takes [0-9a-f]{16,128} only), and no message's alias. The digest's input names the kind, so it cannot meet the
    butler's (core/butler_tracks.py) or a track's. Stable: the same chat and project always give the same id."""
    return hashlib.sha256(f"project-lead\0{project_id}\0{chat_id or ''}".encode()).hexdigest()[:32]


# The record.

def folder(state_dir) -> Path:
    return Path(state_dir) / FOLDER


def record_path(state_dir, project_id) -> Path:
    if not valid_id(project_id):
        raise ValueError(f"project id {project_id!r} is not 6 to 32 of 0-9a-z")
    return keyed_json_path(state_dir, FOLDER, project_id)


def new_record(*, chat_id, name, goal="", project_id=None, origin=None, now=None, lane="", workspace="") -> dict:
    """A fresh active record of a project in ``chat_id``. ``origin`` says how it began (a mapping, e.g. the dispatch card
    it grew from); ``steps`` is for the upgrade to tick off what it has done (idempotence), ``card`` for the project's
    card (sequence continues across writes, core/card_sequence.py)."""
    project_id = project_id or new_id()
    if not valid_id(project_id):
        raise ValueError(f"project id {project_id!r} is not 6 to 32 of 0-9a-z")
    stamp = time.time() if now is None else now
    record = {
        "schema_version": SCHEMA, "id": project_id, "chat_id": str(chat_id or ""),
        "name": " ".join(str(name or "").split())[:NAME_CHARS], "goal": str(goal or "")[:GOAL_CHARS],
        "state": ACTIVE, "state_reason": "", "lead_topic_id": lead_topic_id(chat_id, project_id), "threads": [],
        "origin": dict(origin) if isinstance(origin, dict) else {}, "steps": {},
        "card": {"card_id": "", "message_id": "", "sequence": 0},
        "created_at": stamp, "updated_at": stamp,
        # For phase 3 (docs/architecture.md 专项); nothing reads them yet.
        "leader": {"kind": "temp", "profile": None}, "claims": [], "agreements": [],
        "place": {"chat_id": str(chat_id or "")},
    }
    norm_lane = lanes.normalize(lane)
    if norm_lane:
        record["lane"] = norm_lane
    norm_ws = " ".join(str(workspace or "").split())[:80]
    if norm_ws:
        record["workspace"] = norm_ws
    return record


def default_workspace(state_dir, record) -> str:
    """Default workspace name for ``record``: explicit ``record['workspace']`` > origin topic's ``workspace_name`` >
    ``origin['workspace']``; '' when none is set."""
    if not isinstance(record, dict):
        return ""
    explicit = str(record.get("workspace") or "").strip()
    if explicit:
        return explicit
    origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
    topic_id = str(origin.get("topic_id") or "").strip()
    if topic_id and TOPIC_RE.fullmatch(topic_id):
        source = read_object(Path(state_dir) / "topics" / topic_id / "topic.json")
        source_ws = str(source.get("workspace_name") or "").strip()
        if source_ws:
            return source_ws
    return str(origin.get("workspace") or "").strip()


def member_workspaces(state_dir, record) -> list[str]:
    """Distinct workspace names used by ``record``'s member topics (live from ``topic.json``, ordered by frequency desc)."""
    if not isinstance(record, dict):
        return []
    counts: dict[str, int] = {}
    order: list[str] = []
    for topic_id in record.get("threads") or ():
        if not isinstance(topic_id, str) or not TOPIC_RE.fullmatch(topic_id):
            continue
        ws = str(read_object(Path(state_dir) / "topics" / topic_id / "topic.json").get("workspace_name") or "").strip()
        if not ws:
            continue
        if ws not in counts:
            order.append(ws)
        counts[ws] = counts.get(ws, 0) + 1
    return sorted(order, key=lambda name: (-counts[name], order.index(name)))


def state_of(record) -> str:
    """``record``'s state; ACTIVE for a record that names none."""
    return str(record.get("state") or ACTIVE)


def transition(record, to) -> dict:
    """``record`` moved to state ``to`` when ``PROJECT_TRANSITIONS`` allows it; ValueError when it does not."""
    state = record.get("state") or ACTIVE
    if to not in PROJECT_TRANSITIONS.get(state, ()):
        raise ValueError(f"project state {state} -> {to} is not allowed")
    record["state"] = to
    return record


def _lock(path):
    # "record" is a shared (cross-process) namespace: the Bridge of an old and a new release may overlap while a deploy
    # runs. Held around reading and writing the one file only: no network call, no other lock (rule 1).
    return resource_lock("record", path)


@contextlib.contextmanager
def lock_records(state_dir, *project_ids):
    """Hold the record locks of ``project_ids`` in sorted order (the same lock as ``update`` and ``project_end.end``).
    Never hold across network calls (AGENTS rule 1). Callers take ``topic_lock`` before this."""
    ordered = sorted({pid for pid in project_ids if valid_id(pid)})
    with contextlib.ExitStack() as stack:
        for pid in ordered:
            stack.enter_context(_lock(record_path(state_dir, pid)))
        yield


def read_record(state_dir, project_id) -> dict:
    """The record of ``project_id``; {} when there is none or it cannot be read (or the id is not one)."""
    if not valid_id(project_id):
        return {}
    return read_object(record_path(state_dir, project_id))


_RECORDS_LOCK = threading.Lock()
_RECORDS_CACHE: dict[str, tuple[tuple[int, int, int], dict[str, tuple[tuple[int, int, int], dict]], bool]] = {}


def _invalidate_records_cache(state_dir) -> None:
    cache_key = str(folder(state_dir))
    with _RECORDS_LOCK:
        _RECORDS_CACHE.pop(cache_key, None)


def records(state_dir, chat_id=None) -> list:
    """Every record (of ``chat_id`` alone, when given), the oldest first. One that cannot be read is left out."""
    import os
    from covey.core.store import copy_json

    root = folder(state_dir)
    try:
        dir_st = os.stat(root)
    except OSError:
        return []
    dir_stamp = (dir_st.st_ino, dir_st.st_mtime_ns, dir_st.st_size)
    cache_key = str(root)
    with _RECORDS_LOCK:
        cached = _RECORDS_CACHE.get(cache_key)
    if cached is not None and cached[0] == dir_stamp and cached[2]:
        new_files = cached[1]
    else:
        prev_files = cached[1] if cached is not None else {}
        # Refresh file list and per-file stamps; only re-read JSON files whose (ino, mtime_ns, size) changed.
        try:
            entries = []
            with os.scandir(root) as it:
                for entry in it:
                    name = entry.name
                    if not name.endswith(".json") or entry.is_symlink():
                        continue
                    stem = name[:-5]
                    if not valid_id(stem):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    entries.append((stem, Path(entry.path), (st.st_ino, st.st_mtime_ns, st.st_size)))
        except OSError:
            return []
        new_files: dict[str, tuple[tuple[int, int, int], dict]] = {}
        had_unreadable = False
        for stem, path, fstamp in entries:
            hit = prev_files.get(stem)
            if hit is not None and hit[0] == fstamp:
                record = hit[1]
            else:
                record = read_object(path)
            if record.get("id") == stem:
                new_files[stem] = (fstamp, record)
            else:
                had_unreadable = True
        with _RECORDS_LOCK:
            if len(_RECORDS_CACHE) >= 32 and cache_key not in _RECORDS_CACHE:
                _RECORDS_CACHE.clear()
            _RECORDS_CACHE[cache_key] = (dir_stamp, new_files, not had_unreadable)
    found = [
        copy_json(record)
        for stem, (_, record) in new_files.items()
        if record.get("id") == stem and (chat_id is None or record.get("chat_id") == chat_id)
    ]
    return sorted(found, key=lambda record: (record.get("created_at") or 0, record["id"]))


class Unreadable(cstate.Unreadable, KeyError):
    """A 专项 record that is there but cannot be read now (core/state.py Unreadable: nothing is written over it). Also a
    KeyError, as ``update`` raised for such a record before, so a caller that stops at a missing record stops at this."""


def _for_write(path) -> dict:
    """The record at ``path`` read under its lock for a write: {} without a file; Unreadable when it cannot be read."""
    try:
        return cstate.read_for_write(path)
    except cstate.Unreadable as exc:
        raise Unreadable(*exc.args) from exc


def create(state_dir, record) -> tuple:
    """(the record on disk, whether this call wrote it): written only when there is none under its id, so a repeated
    call (the upgrade runs its steps again after a restart) finds the first one. Unreadable (nothing written) when there
    is a file under its id that cannot be read now: it was written over."""
    path = record_path(state_dir, record["id"])
    with _lock(path):
        saved = _for_write(path)
        if saved.get("id") == record["id"]:
            return saved, False
        write_json(path, record, ensure_ascii=False, indent=2)
        _invalidate_records_cache(state_dir)
        return record, True


def update(state_dir, project_id, change, *, touch=True) -> dict:
    """Read the record, let ``change(record)`` edit it in place (no I/O in it: the lock is held), write it, return it.
    KeyError for a record that does not exist. A change of ``state`` must be one ``PROJECT_TRANSITIONS`` allows (ValueError,
    nothing written); ``touch=False`` preserves activity time for grouping. No write for an unchanged record. Unreadable
    (a KeyError too, nothing written) for a record that is there and cannot be read now."""
    path = record_path(state_dir, project_id)
    with _lock(path):
        record = _for_write(path)
        if record.get("id") != project_id:
            raise KeyError(project_id)
        before = copy.deepcopy(record)
        state = record.get("state") or ACTIVE
        change(record)
        after = record.get("state") or ACTIVE
        if "coordinating" in record and (record.get("expired") or after in (DONE, CANCELLED)):
            # A restore or reopen must not renew a delegation or turn a steward into an ordinary lead.
            record["coordinating"] = {}
        if after != state:
            record["state"] = state
            transition(record, after)
        if record == before:
            return record
        if touch:
            record["updated_at"] = time.time()
        write_json(path, record, ensure_ascii=False, indent=2)
        _invalidate_records_cache(state_dir)
        return record


def set_state(state_dir, project_id, to, reason="") -> dict:
    """``update`` of the state alone: ``to`` with ``reason`` (kept in ``state_reason``)."""
    def change(record):
        record["state"], record["state_reason"] = to, str(reason or "")[:200]
    return update(state_dir, project_id, change)


TOKEN_JOBS_KEPT = 300  # Task keys a record remembers it has counted in ``tokens_used`` (``token_jobs``, app/project_loop.py).


def add_member(state_dir, project_id, topic_id, now=None) -> dict:
    """``topic_id`` in the record's ``threads`` (the member topics; the name stays on disk), once (the list keeps the order they came in),
    and when it came in: ``joined`` {topic id: epoch seconds}. The 专项卡's token (``tokens_used``, app/project_loop.py) counts a
    member's tasks that end from then on; the web page's 专项报告 counts its turns from the same time (data contract v13)."""
    if not isinstance(topic_id, str) or not TOPIC_RE.fullmatch(topic_id):
        raise ValueError(f"topic id {topic_id!r} is not a topic id")

    def change(record):
        threads = record.get("threads")
        if not isinstance(threads, list):
            threads = record["threads"] = []
        if topic_id not in threads:
            threads.append(topic_id)
            joined = record.get("joined") if isinstance(record.get("joined"), dict) else {}
            record["joined"] = {**joined, topic_id: round(time.time() if now is None else now, 3)}
    return update(state_dir, project_id, change)


def joined_at(record, topic_id):
    """When ``topic_id`` came into the project of ``record`` (epoch seconds), None when the record does not say."""
    joined = record.get("joined") if isinstance(record, dict) else None
    value = joined.get(topic_id) if isinstance(joined, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0 else None


JOINS_KEPT = 30  # Entries of a record's ``joins``, the 归入记录 on the project's card.
# Who took a topic in: the direct start, the judge, the 话题要点 rule, the lead's send, the butler's project_send, the owner on the
# web page (app/web_ops.py project_join).
JOIN_BY = ("start", "tidy", "rule", "lead", "butler", "owner")


def log_join(state_dir, project_id, topic_id, by, why="", now=None) -> dict:
    """One line of the record's ``joins`` (the 归入记录 on its card): who took ``topic_id`` in (JOIN_BY), why, when."""
    entry = {"topic": topic_id, "by": by if by in JOIN_BY else "tidy", "why": " ".join(str(why or "").split())[:120],
             "at": round(time.time() if now is None else now, 3)}

    def change(record):
        joins = [item for item in record.get("joins") or () if isinstance(item, dict) and item.get("topic") != topic_id]
        record["joins"] = [*joins, entry][-JOINS_KEPT:]
    return update(state_dir, project_id, change)


def log_leave(state_dir, project_id, topic_id, now=None, *, went="", by="owner") -> dict:
    """The 归入记录 line of ``topic_id`` marked 已移出 (it stays on the card). ``went`` (optional): where it moved
    (e.g. ``已移去专项「B」``); when no prior join row exists (a topic started inside the project) and ``went`` is given,
    a row with both ``at`` and ``left_at`` is appended so the project's 归入记录 still records where it went."""
    stamp = round(time.time() if now is None else now, 3)
    note = " ".join(str(went or "").split())[:120]

    def change(record):
        matched = False
        for item in record.get("joins") or ():
            if isinstance(item, dict) and item.get("topic") == topic_id and not item.get("left_at"):
                item["left_at"] = stamp
                if note:
                    item["left_why"] = note
                matched = True
        if not matched and note:
            joins = [item for item in record.get("joins") or () if isinstance(item, dict)]
            joins.append({"topic": topic_id, "by": by if by in JOIN_BY else "owner", "why": "", "at": stamp,
                          "left_at": stamp, "left_why": note})
            record["joins"] = joins[-JOINS_KEPT:]
    return update(state_dir, project_id, change)


def remove_member(state_dir, project_id, topic_id) -> dict:
    """``topic_id`` out of the record's ``threads`` (移出 of 整理专项, app/project_members.py leave_topic); the record as it is when it
    was not there."""
    def change(record):
        threads = record.get("threads")
        if isinstance(threads, list) and topic_id in threads:
            record["threads"] = [topic for topic in threads if topic != topic_id]
    return update(state_dir, project_id, change)


def lead_record(state_dir, topic_id, chat_id=None) -> dict:
    """The record of the project whose lead topic is ``topic_id`` ({} for any other topic, and without COVEY_PROJECTS):
    what the board's cell of a project (``cells``) and a click on its card (app/project_cards.py) are looked up by."""
    if not is_lead_topic(state_dir, topic_id, chat_id):
        return {}
    found = topic_project(state_dir, topic_id)
    return read_record(state_dir, found.id) if found is not None else {}


def card_message(record) -> str:
    """The message id of the project's card ('' while it has none): the board pins it (app/pins.py aimed)."""
    card = record.get("card") if isinstance(record, dict) else None
    message = card.get("message_id") if isinstance(card, dict) else ""
    return message if isinstance(message, str) else ""


def update_card(state_dir, project_id, **fields) -> dict:
    """``update`` of the record's ``card`` alone: ``fields`` merged into it (``card_id``, ``message_id``, ``sequence``, and
    what app/project_cards.py keeps there), a field given as None removed."""
    def change(record):
        card = record.get("card") if isinstance(record.get("card"), dict) else {}
        card = {**{"card_id": "", "message_id": "", "sequence": 0}, **card}
        for key, value in fields.items():
            if value is None:
                card.pop(key, None)
            else:
                card[key] = value
        record["card"] = card
    return update(state_dir, project_id, change)


def cells(state_dir, chat_id) -> dict:
    """member topic id -> its project's lead topic id, for ``chat_id``'s projects that are not cancelled (a cancelled
    one's members are ordinary topics again): the board's cell of a member is its lead's (core/board_read.py groups).
    {} without COVEY_PROJECTS, reading nothing."""
    if not enabled() or not state_dir:
        return {}
    found = {}
    for record in records(state_dir, chat_id):
        if record.get("state") == CANCELLED or not valid_id(record.get("id")):
            continue
        lead = lead_topic_id(chat_id, record["id"])
        for topic_id in record.get("threads") or ():
            if isinstance(topic_id, str) and topic_id and topic_id != lead:
                found.setdefault(topic_id, lead)
    return found


# topic.json's ``project`` field, read by a stat and kept until the file changes.

TopicProject = namedtuple("TopicProject", "id role chat_id")
_CACHE_MAX = 8192
_cache: dict = {}  # (state dir, topic id) -> (the file's stamp, TopicProject or None)
_cache_lock = threading.Lock()


def topic_file(state_dir, topic_id) -> Path:
    """<state>/topics/<topic_id>/topic.json (core/topics.py topic_file: a test keeps the two the same)."""
    return Path(state_dir) / "topics" / topic_id / "topic.json"


def project_field(project_id, role) -> dict:
    """The value of topic.json's ``project``."""
    if not valid_id(project_id) or role not in ROLES:
        raise ValueError(f"not a project field: {project_id!r} {role!r}")
    return {"id": project_id, "role": role}


def topic_project(state_dir, topic_id):
    """``TopicProject`` of the topic whose topic.json has a well formed ``project`` field, else None (no file, no field,
    a field that is not {id, role}). One stat a call: the file is read again only once its mtime, size or inode changed
    (every write replaces the file, so the inode moves). Not gated by COVEY_PROJECTS: the predicates are."""
    if not state_dir or not isinstance(topic_id, str) or not topic_id or "/" in topic_id:
        return None
    path = topic_file(state_dir, topic_id)
    key = (str(state_dir), topic_id)
    try:
        stat = path.stat()
    except OSError:
        with _cache_lock:
            _cache.pop(key, None)
        return None
    stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
    with _cache_lock:
        kept = _cache.get(key)
    if kept is not None and kept[0] == stamp:
        return kept[1]
    data = read_object(path)
    field = data.get("project")
    found = None
    if isinstance(field, dict) and valid_id(field.get("id")) and field.get("role") in ROLES:
        found = TopicProject(field["id"], field["role"], str(data.get("chat_id") or ""))
    with _cache_lock:
        if len(_cache) >= _CACHE_MAX:
            _cache.clear()
        _cache[key] = (stamp, found)
    return found


def is_lead_topic(state_dir, topic_id, chat_id=None) -> bool:
    """Whether ``topic_id`` is a project's lead topic: COVEY_PROJECTS on, its topic.json says ``project.role`` lead, and
    its id is the lead's of that project in its chat (``lead_topic_id``; ``chat_id`` when given, else the file's), so
    a topic.json copied into another chat's topic is none. False when anything is missing."""
    if not enabled():
        return False
    found = topic_project(state_dir, topic_id)
    return (found is not None and found.role == LEAD
            and lead_topic_id(chat_id or found.chat_id, found.id) == topic_id)


def is_member_topic(state_dir, topic_id) -> bool:
    """Whether ``topic_id`` is one of a project's members: COVEY_PROJECTS on and its topic.json says ``project.role``
    thread (what the code calls MEMBER)."""
    if not enabled():
        return False
    found = topic_project(state_dir, topic_id)
    return found is not None and found.role == MEMBER


def active_member(state_dir, topic_id, chat_id="") -> dict:
    """The active project record when ``topic_id`` is a member topic of an active, non-expired project in ``chat_id``;
    {} otherwise: the project whose lead takes each turn of the topic on from its receipt (app/project_loop.py end_receipt)."""
    if not topic_id or not state_dir or not enabled():
        return {}
    state = Path(state_dir)
    found = topic_project(state, str(topic_id))
    if found is None or found.role != MEMBER:
        return {}
    record = read_record(state, found.id)
    if not record or record.get("state") != ACTIVE or record.get("expired"):
        return {}
    if chat_id and str(record.get("chat_id") or "") not in ("", str(chat_id)):
        return {}
    return record


def active_count(state_dir) -> int:
    """How many projects are on right now (``ACTIVE``; a stopped or folded one, ``PAUSED``, uses no turns and does not
    count): the limit is ``MAX_ACTIVE``. Read-only: a new project asks it, through app/project_loop.py make_room, before
    it is written. 0 without COVEY_PROJECTS."""
    if not enabled() or not state_dir:
        return 0
    return sum(1 for record in records(state_dir) if not record.get("expired") and (record.get("state") or ACTIVE) == ACTIVE)


# Continuing runs and their guards (phase 2's P2-6, app/project_loop.py): the switches, the owner's numbers, the id of a
# wake-up turn and the words of a stop. Pure, and nothing here reads a record.

AUTOWAKE_ENV = "COVEY_PROJECT_AUTOWAKE"  # ``1``: every receipt wakes the lead; else only a project's first one (start) does.
BUDGET_ENV = "COVEY_PROJECT_BUDGET"  # One project's token budget; none (no ``tokens`` pause) when unset or not a positive integer.
# The older name: TOKEN in it makes the service manifest take it for a secret (service/manager.py SECRET_NAME), so a
# ``launch`` dropped it without a word; still read when BUDGET_ENV is unset (a Manager started with it in its own environment).
TOKENS_ENV = "COVEY_PROJECT_TOKENS"
WAKE_PREFIX = "lead-"  # A wake-up turn's message id is ``lead-<project id>-<n>`` (``wake_id``).
MAX_WAKES_HOUR = 12  # Wake-ups in the last hour, whoever stepped in or not.
STALL_SECONDS = 30 * 60  # Idle this long: one reminder; as long again with nothing moving: the project is paused.
# state_reason of a project a guard stopped, and what the owner's own turn may start again (a click on 停止专项 too).
GUARD_REASONS = ("tokens", "wakes", "stalled")
OWNER_STOP = "主人停止"
IDLE = "idle"  # state_reason of a project folded away for want of work (PAUSED + this; the owner's word or new work opens it again).
RESUMABLE = (*GUARD_REASONS, OWNER_STOP, IDLE)
REASON_WORDS = {"tokens": "token 用完了", "wakes": "连续唤醒次数到上限", "stalled": "很久没有动静"}


ASK_ENV = "COVEY_PROJECT_ASK"  # ``1``: a project a guard paused sends the owner a card (继续 / 收尾 / 停); else it only shows 停住.
STALL_ENV = "COVEY_PROJECT_STALL_SECONDS"  # Seconds of idle for one reminder (and as long again for the pause); STALL_SECONDS when unset.
STYLE_KEEP_ENV = "COVEY_PROJECT_STYLE_KEEP"  # ``1``: a new project starts with the style last set on any project.


def ask_enabled() -> bool:
    """Whether COVEY_PROJECT_ASK=1 (and COVEY_PROJECTS=1): a guard's pause is put to the owner on a card of its own."""
    return enabled() and str(cenv.get(ASK_ENV, "")).strip() == "1"


def style_keep_enabled() -> bool:
    """Whether COVEY_PROJECT_STYLE_KEEP=1 (and COVEY_PROJECTS=1): the style set last is the next project's start."""
    return enabled() and str(cenv.get(STYLE_KEEP_ENV, "")).strip() == "1"


def stall_seconds() -> int:
    """How long a project may be idle before the lead is reminded (and as long again before it is paused):
    COVEY_PROJECT_STALL_SECONDS, else STALL_SECONDS (also for a value that is not a positive integer)."""
    try:
        value = int(str(cenv.get(STALL_ENV, "")).strip())
    except ValueError:
        return STALL_SECONDS
    return value if value > 0 else STALL_SECONDS


IDLE_ENV = "COVEY_PROJECT_IDLE_DAYS"  # Days a project may have nothing to do (and the owner not mention it) before it is folded away.
DEFAULT_IDLE_DAYS = 7


def idle_days():
    """COVEY_PROJECT_IDLE_DAYS, else DEFAULT_IDLE_DAYS (also for a value that is not a positive number). A fraction is fine:
    0.001 is about 86 seconds, for trying the fold out; a whole number comes back as an int."""
    try:
        value = float(str(cenv.get(IDLE_ENV, "")).strip())
    except ValueError:
        return DEFAULT_IDLE_DAYS
    if not 0 < value < 36500:  # Also NaN and infinity.
        return DEFAULT_IDLE_DAYS
    return int(value) if value == int(value) else value


def idle_seconds() -> float:
    return idle_days() * 86400



def folded(record) -> bool:
    """Whether ``record`` is a project folded away for being idle (paused with the reason ``IDLE``)."""
    return isinstance(record, dict) and record.get("state") == PAUSED and record.get("state_reason") == IDLE


def count_words(number) -> str:
    """A token count as the owner says it: 1000 万, 2.5 亿, 8000."""
    number = int(number)
    for unit, word in ((10 ** 8, "亿"), (10 ** 4, "万")):
        if number >= unit:
            value = number / unit
            return f"{int(value) if value == int(value) else round(value, 1)} {word}"
    return str(number)


def autowake_enabled() -> bool:
    """Whether every kind of receipt wakes the lead (COVEY_PROJECTS=1 and COVEY_PROJECT_AUTOWAKE=1)."""
    return enabled() and str(cenv.get(AUTOWAKE_ENV, "")).strip() == "1"


def token_limit() -> int:
    """One project's token budget: COVEY_PROJECT_BUDGET, else the older COVEY_PROJECT_TOKENS; 0, no budget, when neither is a
    positive integer (a project is not paused for its tokens unless a deployment asks for it)."""
    raw = str(cenv.get(BUDGET_ENV, "") or "").strip() or str(cenv.get(TOKENS_ENV, "") or "").strip()
    try:
        value = int(raw)
    except ValueError:
        return 0
    return max(value, 0)


def wake_id(project_id, number) -> str:
    """The message id of project ``project_id``'s ``number``-th wake-up turn."""
    return f"{WAKE_PREFIX}{project_id}-{int(number)}"


def is_wake(message_id) -> bool:
    """Whether a job's message id is a wake-up turn's (the Bridge woke the lead, the owner did not speak)."""
    return isinstance(message_id, str) and message_id.startswith(WAKE_PREFIX)


# A lead's job record: the owner's words went into this wake-up turn as it ran (a supplement: his message in the lead's
# topic, the butler's project_send, the web page; app/project_loop.py owner_steered), so the turn is his, not the
# Bridge's alone. ``woken`` reads it.
OWNER_PRESENT = "owner_present"


def wake_turn(job) -> bool:
    """Whether ``job`` (a job or its record) is a lead's wake-up turn: its message id is a wake-up's (``is_wake``)
    or its ``turn_source`` says ``wake``."""
    from collections.abc import Mapping

    from covey.core import turn_source

    if turn_source.of(job) is not None and turn_source.kind(job) == "wake":
        return True
    get = job.get if isinstance(job, Mapping) else lambda name: getattr(job, name, None)
    return is_wake(get("message_id"))


def woken(job) -> bool:
    """Whether ``job`` (a job or its record) is a wake-up turn the owner was not in: a wake-up (``wake_turn``),
    none of his words went into it (``OWNER_PRESENT``), and it carries no message of his."""
    from collections.abc import Mapping

    from covey.core import turn_source

    get = job.get if isinstance(job, Mapping) else lambda name: getattr(job, name, None)
    if not wake_turn(job) or get(OWNER_PRESENT) is True:
        return False
    return not turn_source.origin(job).get("message_id")


LEAD_ALIAS_PREFIX = "project-lead-"  # The alias the butler's project_send addresses a lead by (app/butler_projects.py lead_target).


def own_message(message_id) -> bool:
    """Whether ``message_id`` is one the Bridge made up for a project's lead, a wake-up turn's (``wake_id``) or the alias
    the butler's ``project_send`` hands it a message under: Feishu has no such message, so no reply quotes it (core/topics.py
    context_for_topic) and no "你问" block shows its words (app/answer_cards.py asked)."""
    return isinstance(message_id, str) and message_id.startswith((WAKE_PREFIX, LEAD_ALIAS_PREFIX))


def pause_tone(record) -> str:
    """The core/look.py STATES key of a paused project's own state, '' for one not paused: ``idle`` folded away for want
    of work (收起), ``cancelled`` stopped by the owner (已停止: 停止专项, 停 on the pause card), ``stopped`` (停住了) a
    guard's pause (GUARD_REASONS), and a reason this release does not know, which is not known to be the owner's (as
    core/look.py tone reads a stop without its source)."""
    if not isinstance(record, dict) or record.get("state") != PAUSED:
        return ""
    reason = record.get("state_reason")
    return "idle" if reason == IDLE else "cancelled" if reason == OWNER_STOP else "stopped"


def halted(record) -> bool:
    """Whether ``record`` is a project paused as 停住了 (``pause_tone``: a guard's pause, ``GUARD_REASONS``): what asks for
    the owner (docs/ui.md 2.2: 护栏停住的专项是“停住了”的红) and what 继续 starts again (app/project_loop.py resume)."""
    return pause_tone(record) == "stopped"


def stop_reason(record) -> str:
    """Why a guard paused ``record``, in the owner's words ("token 用完了"); '' for any other record."""
    return REASON_WORDS.get(record.get("state_reason"), "") if halted(record) else ""


def reason_words(record) -> str:
    """What the card says of a project a guard paused ('' for any other record): 停住了 and the guard's words."""
    words = stop_reason(record)
    return f"停住了 · {words}" if words else ""


PIN_SKEW = 60.0  # An ``at`` brought back by an unpin's 撤销 may be this far ahead of the Bridge's clock, no further.


def _pin_seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def pinned_at(record):
    """When ``record`` was pinned (epoch seconds), or None when it is not pinned."""
    return _pin_seconds(record.get("pinned_at")) if isinstance(record, dict) else None


def is_pinned(record) -> bool:
    """Whether ``record`` is pinned (kept at the top and exempted from automatic idle folding / 更早的专项)."""
    return pinned_at(record) is not None


def set_pin(state_dir, project_id, pinned, at=None, now=None) -> tuple:
    """Pin (``pinned``) or unpin ``project_id``; returns ``(record, changed)``. A pin keeps the ``pinned_at`` it already
    has; a new pin uses ``at`` when given and valid (an unpin's 撤销 bringing its old position back), else ``now``."""
    stamp = time.time() if now is None else now
    wanted = _pin_seconds(at)
    if wanted is not None and wanted > stamp + PIN_SKEW:
        wanted = None
    changed = []

    def change(record):
        current = pinned_at(record)
        if pinned:
            if current is None:
                record["pinned_at"] = round(wanted if wanted is not None else stamp, 3)
                changed.append(True)
        elif "pinned_at" in record:
            record.pop("pinned_at", None)
            changed.append(True)

    saved = update(state_dir, project_id, change)
    return saved, bool(changed)


def lane_of(record) -> str:
    """The persisted lane of ``record`` (``'main'`` or ``'side'``), or ``''`` when unset (legacy records)."""
    return lanes.normalize(record.get("lane")) if isinstance(record, dict) else ""


def effective_lane(record) -> str:
    """The effective lane of ``record``: its persisted lane, defaulting to ``'side'`` for unset/legacy records."""
    return lane_of(record) or lanes.SIDE


def coordination_lane(state_dir, record) -> str:
    """A main commitment must never wait for the next patrol to escape side-lane silence."""
    for pid in record["coordinating"]:
        target = read_record(state_dir, pid)
        if (target.get("chat_id") == record["chat_id"] and not target.get("expired")
                and effective_lane(target) == lanes.MAIN):
            return lanes.MAIN
    return lanes.SIDE


def set_lane(state_dir, project_id, lane) -> tuple:
    """Persist ``lane`` (``'main'`` / ``'side'``) on ``project_id``; returns ``(record, changed)``."""
    wanted = lanes.normalize(lane)
    if not wanted:
        raise ValueError(f"invalid project lane {lane!r}: expected 'main' or 'side'")
    changed = []

    def change(record):
        if lane_of(record) != wanted:
            record["lane"] = wanted
            changed.append(True)

    saved = update(state_dir, project_id, change)
    return saved, bool(changed)


def lane_counts(state_dir, chat_id=None) -> dict:
    """Count active projects by effective lane (``{'main': int, 'side': int, 'total': int}``)."""
    main_count = 0
    side_count = 0
    for record in records(state_dir, chat_id):
        if state_of(record) != ACTIVE:
            continue
        if effective_lane(record) == lanes.MAIN:
            main_count += 1
        else:
            side_count += 1
    return {lanes.MAIN: main_count, lanes.SIDE: side_count, "total": main_count + side_count}
