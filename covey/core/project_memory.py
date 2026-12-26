"""The memory of a project (docs/projects.md 专项记忆): what the owner decided and what holds for the project for good, in
``<state>/projects/<id>/memory.json``. Entries are {id, text, kind, source, at, deleted}, the format every release reads:
``kind`` one of ``KINDS``, ``source`` who wrote it, set by the path that wrote it and never by what a model says (``SOURCES``:
``lead`` the lead's project_remember and project_style, ``owner`` the owner's own words a turn quoted (app/memory_collect.py),
``owner_answer`` one question of a question card the owner answered, ``owner_fix`` the owner's 不对 on an answer the lead gave
in his place), ``deleted`` 0 or the time of a delete. A delete writes a tombstone and keeps the text (the lead's pack lists
the last 30 days of them, so it does not note again what the owner struck out); tombstones go after ``TOMB_DAYS``.

What an older release does not know lives beside the file, in ``memory-meta.json`` (entry id -> ``META_KEYS``), so its rewrite
of memory.json never drops it: where a line came from (``origin``, ``ORIGIN_KEYS``), and what the owner's corrections made of it
(``fix``: ``scope`` its conditions ``applies``, ``once`` only for that time, ``confirm`` the owner's for good, with who said
it ``asserted_by`` and wrote it ``recorded_by``, and the log of them ``fixes``). ``entries`` gives each entry with its
meta; core/memory.py ``describe`` reads the source, the level (core/turn_source.py provenance) and the layer from them.

An answered question is an entry of its own (``note_answers``): its id is the question record's token and the question's place
(``answer_id``), so the same answer is noted once, one the owner deleted is not noted again, and its origin is read from the id
when the meta has none. The question record as it was answered (every question, its options and context, every answer, the
补充说明) is kept whole in ``answers/<token>.json`` (``answer_record``): the entry's text is the line a turn carries, at most
``ANSWER_TEXT`` characters; the file is what it was cut from.

Limits: a text of at most ``TEXT`` characters (``ANSWER_TEXT`` for an answer's), ``MAX_ENTRIES`` live entries, ``MAX_BYTES`` for
the file; past one the oldest tombstone goes first, then the oldest answer (its record stays in answers/), then the lead's
oldest fact or contact, then the lead's oldest other entry, the owner's own words last, never the style line (``_victim``). A
live entry that goes is kept, with its meta, in ``memory-archive.json`` (the last ``ARCHIVE_ENTRIES``), not dropped. A file that
cannot be read is not written over; one that cannot be parsed is kept as ``<name>.bad-<time>``. ``version`` names what a turn
reads of the memory, the same for every reader (core/memory.py project_view).

Older releases kept the entries in the project record's ``memory`` field (what the card never showed). They are still read
(``entries`` merges both); a write moves them into the file and leaves the field out of the record, and nothing writes the
field again. An older release reads memory.json as it always did (a long text cut to 200) and writes it with its own limits;
it never reads or writes the meta, the archive or answers/. Every write runs under the record's own lock (core/projects.py
``update``), so the lead's tools, the owner's click on 删 and the Bridge's own notes never overwrite one another; a read takes
no lock (each file is replaced whole).

Standard library and core only: the MCP server imports core/projects.py, which this does."""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path

from covey.core import projects, turn_source
from covey.core.state import Unreadable, read_json, read_object, write_json

KINDS = ("decision", "constraint", "contact", "fact", "style")
LEGACY_KINDS = {"practice": "constraint", "pitfall": "constraint"}  # What the lead's tool called two of them before.
SOURCES = ("lead", "owner", "owner_answer", "owner_fix")  # Who wrote an entry, as the path that wrote it knows.
OWNERS = ("owner", "owner_answer", "owner_fix")  # The owner's own words (core/memory.py: 你说的); the rest is the lead's.
ANSWERS = ("owner_answer", "owner_fix")  # The owner's answers to a question: a line each, kept long, the first to go when full.
TEXT = 200
ANSWER_TEXT = 600
MAX_ENTRIES = 120
MAX_BYTES = 64 * 1024
MAX_TOMBSTONES = 20
TOMB_DAYS = 30
ARCHIVE_ENTRIES = 300
FILE = "memory.json"
META = "memory-meta.json"
ARCHIVE = "memory-archive.json"
SIDECAR = "memory-v2.json"  # Optional v2 sidecar beside memory.json (read only here).
DECISIONS = "decisions.jsonl"  # Optional decision log beside memory.json (read only here).
WATERLINE_ACTIVE_LIMIT = 50  # Active project effective-entry count threshold (strictly greater triggers warning).
WATERLINE_PAUSED_DAYS = 7  # Days paused before an unarchived project is flagged for archive review.
LEAD_WATERLINE_LIMIT = 60  # Active project effective-entry count above which the lead gets a compacting reminder.
LEAD_WATERLINE_TIERS = (100, 80)  # Upper waterline bucket boundaries (checked descending, above LEAD_WATERLINE_LIMIT).
_DECISION_ID = re.compile(r"^[0-9A-Za-z][0-9A-Za-z_\-]{0,80}$")
_INACTIVE_V2_STATUSES = frozenset({"archived", "done", "void"})
ANSWERS_DIR = "answers"
SCHEMA = 1
TOKEN = re.compile(r"[0-9a-f]{16}")  # A question record's token (app/questions.py question_path).
ANSWER_ID = re.compile(r"([0-9a-f]{16})-([1-9][0-9]{0,2})")
# Of an entry's origin: the text keys and their lengths (``index``, the question's place from 1, is a number). ``message_id``
# and ``question`` are what core/turn_source.py provenance takes as the owner's (its ORIGIN_KEYS), ``topic`` where.
ORIGIN_KEYS = {"message_id": 120, "question": 16, "item": 64, "topic": 64, "job": 120, "quote": 200}
LAYERS = ("rule", "decision", "history")  # 长期约定, 当前决定, 历史记录 (docs/web.md 三层记忆): a fix's layer.
VALID = ("active", "done", "superseded")  # Of a live entry (a tombstone's is void).
SETTLED = ("done", "superseded")  # What a revision or 整理记忆 makes of a line no longer carried.
FIXES = ("scope", "once", "confirm")  # The owner's corrections (docs/web.md memory_fix).
REVISIONS = ("edit", "retire", "supersede")  # What the lead's revise tools log in ``fixes`` too (``update``, ``supersede``, ``retire``).
WHY = 100  # Characters of the reason a revision logs.
ONCE = "只限当次"  # The conditions ``once`` gives a line.
APPLIES = 200  # Characters of the conditions.
FIXES_KEPT = 10  # Of an entry's log of corrections.
META_KEYS = ("origin", "asserted_by", "recorded_by", "layer", "applies", "valid", "superseded_by", "fixes")


def memory_path(state_dir, project_id) -> Path:
    return projects.folder(state_dir) / project_id / FILE


def meta_path(state_dir, project_id) -> Path:
    return projects.folder(state_dir) / project_id / META


def archive_path(state_dir, project_id) -> Path:
    return projects.folder(state_dir) / project_id / ARCHIVE


def answer_path(state_dir, project_id, token) -> Path:
    """Where the question record ``token`` is kept as it was answered; ValueError for a token that is not one."""
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError("问题标识无效")
    return projects.folder(state_dir) / project_id / ANSWERS_DIR / f"{token}.json"


def answer_id(token, index) -> str:
    """The id of the entry of question ``index`` (from 1) of the question record ``token``."""
    return f"{token}-{int(index)}"


def kind_of(kind) -> str:
    """``kind`` as one of ``KINDS`` (the two older names mapped, anything unknown a fact)."""
    kind = LEGACY_KINDS.get(kind, kind)
    return kind if kind in KINDS else "fact"


def clean(text, limit=TEXT) -> str:
    return " ".join(str(text or "").split())[:limit]


def _origin(value) -> dict:
    """``value`` as an origin: the keys of ``ORIGIN_KEYS`` that are short texts (a question that is a token) and ``index``; {}
    for anything else."""
    if not isinstance(value, dict):
        return {}
    out = {key: " ".join(value[key].split())[:size] for key, size in ORIGIN_KEYS.items()
           if isinstance(value.get(key), str) and value[key].strip()}
    if "question" in out and not TOKEN.fullmatch(out["question"]):
        del out["question"]
    index = value.get("index")
    if isinstance(index, int) and not isinstance(index, bool) and 0 < index < 1000:
        out["index"] = index
    return out


def _origin_of(row_id, source) -> dict:
    """The origin an answer's id says (``answer_id``), for one whose meta has none."""
    found = ANSWER_ID.fullmatch(row_id) if source == "owner_answer" else None
    return {"question": found.group(1), "index": int(found.group(2))} if found else {}


def _meta(value) -> dict:
    """``value`` as one entry's meta: the ``META_KEYS`` that are well formed (a party one of core/turn_source.py PARTIES, a
    layer one of ``LAYERS``, a validity one of ``VALID``); {} for anything else."""
    if not isinstance(value, dict):
        return {}
    out = {"origin": _origin(value.get("origin"))}
    out.update({key: value[key] for key in ("asserted_by", "recorded_by") if value.get(key) in turn_source.PARTIES})
    if value.get("layer") in LAYERS:
        out["layer"] = value["layer"]
    if value.get("valid") in VALID:
        out["valid"] = value["valid"]
    for key, size in (("applies", APPLIES), ("superseded_by", 40)):
        if isinstance(value.get(key), str) and value[key].strip():
            out[key] = clean(value[key], size)
    fixes = [fix for fix in value.get("fixes") or () if isinstance(fix, dict) and fix.get("what") in (*FIXES, *REVISIONS)]
    if fixes:
        out["fixes"] = fixes[-FIXES_KEPT:]
    return {key: value for key, value in out.items() if value}


def _entry(row, index=0):
    """``row`` of a file or of the record's list as an entry; None for one with no text."""
    if isinstance(row, str):
        text = clean(row)
        if not text:
            return None
        return {"id": "s" + hashlib.sha1(text.encode()).hexdigest()[:6], "text": text, "kind": "fact", "source": "owner",
                "at": 0, "deleted": 0}
    if not isinstance(row, dict) or not clean(row.get("text")):
        return None
    at, deleted = row.get("at"), row.get("deleted")
    entry = {"id": str(row.get("id") or f"i{index}"), "text": clean(row.get("text"), ANSWER_TEXT), "kind": kind_of(row.get("kind")),
             "source": str(row.get("source") or "lead")[:30], "at": at if isinstance(at, (int, float)) else 0,
             "deleted": deleted if isinstance(deleted, (int, float)) and not isinstance(deleted, bool) and deleted else 0}
    if row.get("redacted") is True:  # COVEY_MEMORY=1: a line from a topic with redaction on (core/memory.py); no key otherwise.
        entry["redacted"] = True
    return entry


def _shaped(data):
    rows = data.get("entries") if isinstance(data, dict) else data
    return rows if isinstance(rows, list) else None


def _read(path, shape, *, writing=False):
    """``shape(data)`` of the JSON file at ``path``; None when there is none. A read that fails is None (a reader shows
    nothing). With ``writing`` (the next step writes the file whole) a file that cannot be read raises core/state.py Unreadable
    (an OSError, its own words), so the write fails and what is in it stays; a file that is there but is not of its kind
    (``shape`` gives None) is moved aside (``<name>.bad-<time>``, one line in the log) and read as None."""
    try:
        found = shape(read_json(path))
        if found is None:
            raise ValueError("not a memory file")
        return found
    except FileNotFoundError:
        return None
    except ValueError:
        if writing:
            _set_aside(path)
        return None
    except OSError as exc:
        if writing:
            raise Unreadable(*exc.args) from exc
        return None


def _file_rows(path, *, writing=False, archive=False) -> list:
    """The entries of the memory file at ``path`` (``_read``'s rules when it cannot be read). ``archive``: the file is
    memory-archive.json, each entry with the time it went (``archived``) and its ``meta``."""
    found = []
    for index, row in enumerate(_read(path, _shaped, writing=writing) or ()):
        entry = _entry(row, index)
        if entry and archive:
            at = row.get("archived")
            entry["archived"] = at if isinstance(at, (int, float)) and not isinstance(at, bool) else 0
            if isinstance(row.get("archive_reason"), str) and row["archive_reason"].strip():
                entry["archive_reason"] = clean(row["archive_reason"], 40)
            if _meta(row.get("meta")):
                entry["meta"] = _meta(row.get("meta"))
        if entry:
            found.append(entry)
    return found


def _meta_rows(path, *, writing=False) -> dict:
    """Entry id -> its meta, of the meta file at ``path`` (``_read``'s rules when it cannot be read)."""
    def shape(data):
        rows = data.get("entries") if isinstance(data, dict) else None
        return rows if isinstance(rows, dict) else None
    found = _read(path, shape, writing=writing) or {}
    return {str(key): meta for key, meta in ((key, _meta(value)) for key, value in found.items()) if meta}


def _with_meta(state_dir, project_id, rows) -> list:
    """``rows`` each with what its meta says (``META_KEYS``); an answer with no origin there has the one its id says."""
    meta = _meta_rows(meta_path(state_dir, project_id))
    out = []
    for row in rows:
        extra = meta.get(row["id"], {})
        merged = {**row, **{key: value for key, value in extra.items() if key != "origin"}}
        origin = extra.get("origin") or _origin_of(row["id"], row["source"])
        if origin:
            merged["origin"] = origin
        out.append(merged)
    return out


def _set_aside(path) -> None:
    """A file that cannot be parsed, renamed so that what is in it is not written over."""
    aside = path.with_name(f"{path.name}.bad-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        os.replace(path, aside)
    except OSError as exc:
        raise OSError(f"{path} 解析不了，也没能改名留底：{exc}") from exc
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} project file unreadable, kept as {aside.name}", file=sys.stderr, flush=True)


def rows_at(path, *, writing=False) -> list:
    """The entries of the memory file at ``path`` (core/topic_memory.py keeps a topic's the same way); [] when there is none."""
    return _file_rows(Path(path), writing=writing)


def stored(state_dir, project_id) -> list:
    """The entries of the file alone (the maintenance rule of the memory's age reads them), the oldest first, with their meta."""
    return _with_meta(state_dir, project_id, _merge(_file_rows(memory_path(state_dir, project_id)), []))


def _legacy_rows(record) -> list:
    rows = record.get("memory") if isinstance(record, dict) else None
    return [item for item in (_entry(row, index) for index, row in enumerate(rows if isinstance(rows, list) else ())) if item]


def _merge(file_rows, legacy_rows) -> list:
    seen = {row["id"] for row in file_rows}
    merged = [*file_rows, *(row for row in legacy_rows if row["id"] not in seen)]
    return sorted(merged, key=lambda row: row["at"])  # Stable: entries of one time keep the order they came in.


def entries(state_dir, record) -> list:
    """Every entry of the project of ``record`` (live ones and tombstones), the oldest first, with their meta: the file's and,
    until a write moves them, the record's own."""
    pid = record.get("id") if isinstance(record, dict) else None
    if not projects.valid_id(pid):
        return []
    return _with_meta(state_dir, pid, _merge(_file_rows(memory_path(state_dir, pid)), _legacy_rows(record)))


def live(state_dir, record, *, style=True) -> list:
    """The entries not deleted (the style line left out with ``style=False``), the oldest first."""
    return [row for row in entries(state_dir, record) if not row["deleted"] and (style or row["kind"] != "style")]


def tombstones(state_dir, record, now=None, days=TOMB_DAYS) -> list:
    """The entries the owner or the lead deleted in the last ``days`` days, the oldest first."""
    cutoff = (time.time() if now is None else now) - days * 86400
    return [row for row in entries(state_dir, record) if row["deleted"] and row["deleted"] >= cutoff]


def dumps(rows) -> str:
    return json.dumps({"schema_version": SCHEMA, "entries": rows}, ensure_ascii=False, indent=1)


# What goes first when the memory is full, the oldest of each before the next (``_victim``): a tombstone, an answer (its question
# record stays in answers/), what the lead noted that is a fact or a contact, the rest of what the lead noted, the owner's own words.
VICTIMS = (lambda row: bool(row["deleted"]),
           lambda row: not row["deleted"] and row["source"] in ANSWERS,
           lambda row: not row["deleted"] and row["source"] not in OWNERS and row["kind"] in ("fact", "contact"),
           lambda row: not row["deleted"] and row["source"] not in OWNERS,
           lambda row: not row["deleted"])


def _victim(rows, meta=None):
    """The entry that goes when ``rows`` are past a limit: the oldest tombstone, then settled history (done/superseded),
    then answers, lead facts/contacts, other lead notes, owner's own words; never a style line. None when only style
    lines are left."""
    meta = meta or {}
    tiers = (
        VICTIMS[0],
        lambda row: not row["deleted"] and (meta.get(row["id"]) or {}).get("valid") in SETTLED,
        *VICTIMS[1:],
    )
    for test in tiers:
        found = next((row for row in rows if row["kind"] != "style" and test(row)), None)
        if found is not None:
            return found
    return None


def _fitted(rows, now, meta=None) -> tuple[list, list]:
    """(``rows`` inside the limits, the live entries that had to go): tombstones past ``TOMB_DAYS`` gone, then the oldest ones past
    ``MAX_TOMBSTONES``, then, until the count and the size fit, ``_victim`` after ``_victim``."""
    cutoff = now - TOMB_DAYS * 86400
    rows = [row for row in rows if not row["deleted"] or row["deleted"] >= cutoff]
    while sum(1 for row in rows if row["deleted"]) > MAX_TOMBSTONES:
        rows.remove(next(row for row in rows if row["deleted"]))
    gone = []
    while sum(1 for row in rows if not row["deleted"]) > MAX_ENTRIES or len(dumps(rows).encode()) > MAX_BYTES:
        victim = _victim(rows, meta)
        if victim is None:
            break
        rows.remove(victim)
        if not victim["deleted"]:
            gone.append(victim)
    return rows, gone


def _fit(rows, now, meta=None) -> list:
    return _fitted(rows, now, meta)[0]


def _keep_gone(state_dir, project_id, gone, now, meta, *, reason="") -> None:
    """The live entries a full memory or an ended project let go, at the end of memory-archive.json (the last
    ``ARCHIVE_ENTRIES`` of them) with the time they went, optional ``archive_reason``, and their meta: what was there
    is not lost when it no longer fits or the project ends. Written before the memory itself, under the same lock:
    a failure here leaves the memory as it was."""
    if not gone:
        return
    path = archive_path(state_dir, project_id)
    why = clean(reason, 40) if reason else ""
    rows = [*_file_rows(path, writing=True, archive=True),
            *({**row, "archived": now,
               **({"archive_reason": why} if why else {}),
               **({"meta": meta[row["id"]]} if meta.get(row["id"]) else {})} for row in gone)]
    write_json(path, {"schema_version": SCHEMA, "entries": rows[-ARCHIVE_ENTRIES:]}, ensure_ascii=False, indent=1)


def archived(state_dir, project_id) -> list:
    """The entries a full memory or ended project let go (``_keep_gone``), the oldest first, each with ``archived``,
    optional ``archive_reason``, and its ``meta``; [] when there are none."""
    return _file_rows(archive_path(state_dir, project_id), archive=True)


def archive_on_end(state_dir, project_id, *, reason="", now=None, require_ended=True) -> int:
    """Idempotently archive live non-style entries of an ended project into ``memory-archive.json`` under the
    project record lock. Keeps the ``style`` line and tombstones in ``memory.json`` and never touches ``answers/``.
    Writes ``memory-archive.json`` before updating ``memory.json`` and ``memory-meta.json`` so a write error never
    drops memory. Returns the number of entries newly archived (0 when already archived, invalid/missing project, or
    when ``require_ended`` is True and the project has been reopened to a non-ended state)."""
    if not projects.valid_id(project_id):
        return 0
    stamp = time.time() if now is None else now
    why = clean(reason, 40) if reason else "project_end"
    box = [0]

    def change(record):
        if require_ended and record.get("state") not in (projects.DONE, projects.CANCELLED):
            return
        path, kept = memory_path(state_dir, project_id), meta_path(state_dir, project_id)
        before = _merge(_file_rows(path, writing=True), [])
        meta_before = _meta_rows(kept, writing=True)
        rows = _merge([dict(row) for row in before], _legacy_rows(record))
        to_archive = [row for row in rows if not row["deleted"] and row["kind"] != "style"]
        remaining = [row for row in rows if row["deleted"] or row["kind"] == "style"]
        if not to_archive:
            if "memory" in record:
                if remaining != before:
                    write_json(path, {"schema_version": SCHEMA, "entries": remaining}, ensure_ascii=False, indent=1)
                record.pop("memory", None)
            return
        _keep_gone(state_dir, project_id, to_archive, stamp, meta_before, reason=why)
        write_json(path, {"schema_version": SCHEMA, "entries": remaining}, ensure_ascii=False, indent=1)
        keep_ids = {row["id"] for row in remaining}
        meta_after = {key: _meta(value) for key, value in meta_before.items() if key in keep_ids and _meta(value)}
        if meta_after != meta_before:
            write_json(kept, {"schema_version": SCHEMA, "entries": meta_after}, ensure_ascii=False, indent=1)
        record.pop("memory", None)
        box[0] = len(to_archive)

    try:
        projects.update(state_dir, project_id, change)
    except KeyError:
        return 0
    return box[0]


def restore_archived(state_dir, project_id, *, reason=None, now=None) -> int:
    """Idempotently restore end-archived entries (with their ``meta``) from ``memory-archive.json`` back into
    ``memory.json`` under the project record lock (for reopen recovery). By default (``reason=None``) restores entries
    carrying a non-empty ``archive_reason``; pass a string or collection of strings to match specific reasons.
    Skips entries whose id is already present (including tombstones) or whose (kind, text) already exists live.
    Writes ``memory.json`` and ``memory-meta.json`` before trimming ``memory-archive.json`` so a failure loses nothing.
    Returns the number of entries restored."""
    if not projects.valid_id(project_id):
        return 0
    stamp = time.time() if now is None else now
    wanted = None
    if isinstance(reason, str):
        wanted = {clean(reason, 40)}
    elif reason is not None:
        wanted = {clean(item, 40) for item in reason if item}
    box = [0]

    def matches(item) -> bool:
        tag = str(item.get("archive_reason") or "")
        if wanted is None:
            return bool(tag)
        return tag in wanted

    def change(record):
        arch_path = archive_path(state_dir, project_id)
        arch_rows = _file_rows(arch_path, writing=True, archive=True)
        if not arch_rows:
            return
        matched = [item for item in arch_rows if matches(item)]
        if not matched:
            return
        stay = [item for item in arch_rows if not matches(item)]
        path, kept = memory_path(state_dir, project_id), meta_path(state_dir, project_id)
        before = _merge(_file_rows(path, writing=True), [])
        meta_before = _meta_rows(kept, writing=True)
        rows = _merge([dict(row) for row in before], _legacy_rows(record))
        meta = {key: dict(value) for key, value in meta_before.items()}
        existing_ids = {row["id"] for row in rows}
        existing_live = {(row["kind"], row["text"]) for row in rows if not row["deleted"]}
        restored_ids = set()
        skipped = []
        for item in matched:
            if item["id"] in existing_ids or (item["kind"], item["text"]) in existing_live:
                skipped.append(item)
                continue
            restored_row = {
                "id": item["id"],
                "text": item["text"],
                "kind": item["kind"],
                "source": item["source"],
                "at": item["at"],
                "deleted": 0,
                **({"redacted": True} if item.get("redacted") is True else {}),
            }
            rows.append(restored_row)
            existing_ids.add(restored_row["id"])
            existing_live.add((restored_row["kind"], restored_row["text"]))
            item_meta = _meta(item.get("meta"))
            if item_meta:
                meta[restored_row["id"]] = item_meta
            restored_ids.add(restored_row["id"])
        if not restored_ids:
            return
        rows = _merge(rows, [])
        rows, overflow = _fitted(rows, stamp, meta)
        ids = {row["id"] for row in (*rows, *before)}
        meta_after = {key: _meta(value) for key, value in meta.items() if key in ids and _meta(value)}
        if meta_after != meta_before:
            write_json(kept, {"schema_version": SCHEMA, "entries": meta_after}, ensure_ascii=False, indent=1)
        if rows != before:
            write_json(path, {"schema_version": SCHEMA, "entries": rows}, ensure_ascii=False, indent=1)
        overflow_rows = [
            {**row, "archived": stamp, **({"meta": meta[row["id"]]} if meta.get(row["id"]) else {})}
            for row in overflow
        ]
        new_archive = [*stay, *skipped, *overflow_rows][-ARCHIVE_ENTRIES:]
        write_json(arch_path, {"schema_version": SCHEMA, "entries": new_archive}, ensure_ascii=False, indent=1)
        record.pop("memory", None)
        overflow_ids = {row["id"] for row in overflow}
        box[0] = len(restored_ids - overflow_ids)

    try:
        projects.update(state_dir, project_id, change)
    except KeyError:
        return 0
    return box[0]


def _edit(state_dir, project_id, edit, also=None, now=None):
    """Run ``edit(rows, meta)`` (it changes the merged list and the meta, entry id -> ``META_KEYS``, in place and returns what
    the caller wants) under the record's lock, then write what changed: the meta (the entries the memory still has or had),
    the entries a full memory let go (``_keep_gone``), the file; take the legacy field out of the record, and run
    ``also(record)`` on the record in the same write. KeyError for a project with no record."""
    stamp = time.time() if now is None else now
    box = []

    def change(record):
        path, kept = memory_path(state_dir, project_id), meta_path(state_dir, project_id)
        before = _merge(_file_rows(path, writing=True), [])
        meta_before = _meta_rows(kept, writing=True)
        rows = _merge([dict(row) for row in before], _legacy_rows(record))
        meta = {key: dict(value) for key, value in meta_before.items()}
        box.append(edit(rows, meta))
        rows, gone = _fitted(rows, stamp, meta)
        ids = {row["id"] for row in (*rows, *before)}
        meta = {key: _meta(value) for key, value in meta.items() if key in ids and _meta(value)}
        if meta != meta_before:
            write_json(kept, {"schema_version": SCHEMA, "entries": meta}, ensure_ascii=False, indent=1)
        _keep_gone(state_dir, project_id, gone, stamp, meta)
        if rows != before:
            write_json(path, {"schema_version": SCHEMA, "entries": rows}, ensure_ascii=False, indent=1)
        record.pop("memory", None)
        if also is not None:
            also(record)
    projects.update(state_dir, project_id, change)
    return box[0]


def seed_from(state_dir, source_project_id, target_project_id, *, entry_ids=None, include_decisions=False, now=None) -> list:
    """Copy active long-term ``rule`` entries (plus any explicitly requested ``entry_ids`` or ``include_decisions``) from
    ``source_project_id`` into ``target_project_id`` as seed memory, preserving provenance and redaction flags.
    Reads the source outside the target's lock so two project locks are never nested."""
    import shutil

    if not projects.valid_id(source_project_id) or not projects.valid_id(target_project_id) or source_project_id == target_project_id:
        return []
    source_record = projects.read_record(state_dir, source_project_id)
    if not source_record:
        return []
    wanted_ids = {str(x).strip() for x in (entry_ids or ()) if str(x).strip()}
    source_rows = live(state_dir, source_record, style=False)
    source_meta = _meta_rows(meta_path(state_dir, source_project_id))
    candidates = []
    tokens_to_copy = set()
    for row in source_rows:
        valid = "void" if row.get("deleted") else (row.get("valid") or "active")
        if valid != "active" or str(row.get("applies") or "") == ONCE:
            continue
        parties = (row.get("asserted_by"), row.get("recorded_by"))
        if all(p in turn_source.PARTIES for p in parties):
            asserted = parties[0]
        else:
            asserted = turn_source.PARTY_OWNER if str(row.get("source") or "") in OWNERS else turn_source.PARTY_LEAD
        layer = row.get("layer") or (
            "decision"
            if str(row.get("source") or "") in ANSWERS or (asserted != turn_source.PARTY_OWNER and row.get("kind") == "decision")
            else "rule"
        )
        is_owner_rule = asserted == turn_source.PARTY_OWNER and layer == "rule"
        if is_owner_rule or row["id"] in wanted_ids or (include_decisions and layer == "decision"):
            candidates.append((dict(row), dict(source_meta.get(row["id"]) or {})))
            qtok = ((source_meta.get(row["id"]) or {}).get("origin") or {}).get("question")
            if isinstance(qtok, str) and TOKEN.fullmatch(qtok):
                tokens_to_copy.add(qtok)
    if not candidates:
        return []
    for qtok in tokens_to_copy:
        try:
            src_ans = answer_path(state_dir, source_project_id, qtok)
            dst_ans = answer_path(state_dir, target_project_id, qtok)
            if src_ans.is_file() and not dst_ans.exists():
                dst_ans.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                shutil.copy2(src_ans, dst_ans)
        except (OSError, ValueError):
            pass

    def edit(rows, meta):
        existing_texts = {(r["kind"], r["text"]) for r in rows if not r["deleted"]}
        existing_ids = {r["id"] for r in rows}
        copied = []
        for src_row, src_m in candidates:
            if (src_row["kind"], src_row["text"]) in existing_texts:
                continue
            new_row = {
                "id": src_row["id"] if src_row["id"] not in existing_ids else secrets.token_hex(3),
                "kind": src_row["kind"],
                "text": src_row["text"],
                "source": src_row["source"],
                "at": src_row["at"],
                "deleted": 0,
                **({"redacted": True} if src_row.get("redacted") else {}),
            }
            rows.append(new_row)
            existing_ids.add(new_row["id"])
            existing_texts.add((new_row["kind"], new_row["text"]))
            if src_m:
                meta[new_row["id"]] = _meta(src_m)
            copied.append(new_row)
        return copied

    return _edit(state_dir, target_project_id, edit, now=now)


def add(state_dir, project_id, text, kind="fact", source="lead", *, now=None, also=None, redacted=False, origin=None) -> tuple:
    """(the entry, whether it is new): ``text`` as an entry of ``kind``. The same text of the same kind that is still
    there is the one returned, not noted twice. ``also(record)``: more to change in the project's record in the same write.
    ``redacted``: the line came from a topic with redaction on (it is only read back by such a topic, core/memory.py).
    ``source`` is one of ``SOURCES`` (any other is the lead's); ``origin`` where the line came from (``ORIGIN_KEYS``, kept in
    the meta)."""
    stamp = time.time() if now is None else now
    source = source if source in SOURCES else "lead"
    wanted = {"id": secrets.token_hex(3), "text": clean(text, ANSWER_TEXT if source in ANSWERS else TEXT), "kind": kind_of(kind),
              "source": source, "at": stamp, "deleted": 0, **({"redacted": True} if redacted else {})}
    origin = _origin(origin)
    if not wanted["text"]:
        raise ValueError("text 不能为空")

    def edit(rows, meta):
        same = next((row for row in rows if not row["deleted"]
                     and (meta.get(row["id"]) or {}).get("valid") not in SETTLED
                     and row["kind"] == wanted["kind"] and row["text"] == wanted["text"]), None)
        if same is not None:
            kept = dict(meta.get(same["id"]) or {})
            if source in OWNERS and same["source"] not in OWNERS and kept.get("asserted_by") != turn_source.PARTY_OWNER:
                kept.update(asserted_by=turn_source.PARTY_OWNER, recorded_by=turn_source.PARTY_BRIDGE,
                            **({"origin": {**dict(kept.get("origin") or {}), **origin}} if origin else {}))
                meta[same["id"]] = kept
                return {**same, **kept}, False
            return same, False
        rows.append(wanted)
        if origin:
            meta[wanted["id"]] = {"origin": origin}
        return {**wanted, **({"origin": origin} if origin else {})}, True
    return _edit(state_dir, project_id, edit, also, stamp)


def note_answers(state_dir, project_id, record, lines, *, now=None) -> list:
    """The owner's answers to one question card: the question record ``record`` (its ``token``, ``topic_id``, ``job_id``,
    ``questions``, ``answers``, ``supplement``) kept whole in answers/<token>.json the first time, and each of ``lines``
    ({index, item, text}: the question's place from 1, its id and the line a turn carries) an entry of its own, a decision of
    ``owner_answer`` whose id is ``answer_id``, its origin in the meta. An answer that is there already, or that the owner
    deleted, is not noted again. [(the entry, whether it is new)], one a line. ValueError for a record with no token."""
    stamp = time.time() if now is None else now
    token = str(record.get("token") or "")
    path = answer_path(state_dir, project_id, token)
    kept = {key: record[key] for key in ("token", "topic_id", "job_id", "job_key", "questions", "answers", "supplement",
                                         "attachments", "created_at") if key in record}
    job = str(record.get("job_key") or record.get("job_id") or "")

    def edit(rows, meta):
        if not path.exists():
            write_json(path, {"schema_version": SCHEMA, **kept, "noted_at": stamp}, ensure_ascii=False, indent=1)
        out = []
        for line in lines:
            entry_id = answer_id(token, line["index"])
            same = next((row for row in rows if row["id"] == entry_id), None)  # A tombstone too: the owner's delete stands.
            if same is not None:
                out.append((same, False))
                continue
            origin = _origin({"question": token, "item": str(line.get("item") or ""), "index": line["index"],
                              "topic": str(record.get("topic_id") or ""), "job": job})
            entry = {"id": entry_id, "text": clean(line["text"], ANSWER_TEXT), "kind": "decision", "source": "owner_answer",
                     "at": stamp, "deleted": 0}
            if entry["text"]:
                rows.append(entry)
                meta[entry_id] = {"origin": origin}
                out.append(({**entry, "origin": origin}, True))
        return out
    return _edit(state_dir, project_id, edit, None, stamp)


def fix(state_dir, project_id, entry_id, what, *, origin, applies="", now=None) -> dict:
    """The owner's correction ``what`` (``FIXES``) of the live entry ``entry_id``, in its meta: ``scope`` its conditions
    (``applies``), ``once`` a 当前决定 only for that time (``applies`` given, or ``ONCE``), ``confirm`` a 长期约定 the owner says
    holds (``asserted_by`` owner, ``recorded_by`` bridge, ``origin`` this correction's, so its level is the owner's,
    core/turn_source.py provenance). ``origin`` is where the correction came in (a ``message_id`` the Bridge took it in with);
    each is logged in ``fixes``. Only a caller that checked it is the owner's calls this (app/project_context.py fix_memory).
    The entry as ``entries`` gives it. ValueError for another ``what``, no origin, no conditions to ``scope`` with or an
    entry that is not there; KeyError for a project with no record."""
    stamp = time.time() if now is None else now
    origin, conditions = _origin(origin), clean(applies, APPLIES)
    if what not in FIXES:
        raise ValueError("纠正只有 " + "、".join(FIXES))
    if not origin.get("message_id"):
        raise ValueError("纠正要带这次操作的出处（message_id）")
    if what == "scope" and not conditions:
        raise ValueError("改适用范围要写 applies")

    def edit(rows, meta):
        row = next((row for row in rows if row["id"] == str(entry_id) and not row["deleted"] and row["kind"] != "style"), None)
        if row is None:
            return None
        entry, log = dict(meta.get(row["id"]) or {}), {"what": what, "at": stamp, "origin": origin}
        if what == "scope":
            entry["applies"] = log["applies"] = conditions
        elif what == "once":
            entry["layer"], entry["applies"] = "decision", conditions or ONCE
            log["applies"] = entry["applies"]
        else:
            log["was"] = {key: entry[key] for key in ("asserted_by", "recorded_by", "origin", "layer") if key in entry}
            entry.update(layer="rule", asserted_by=turn_source.PARTY_OWNER, recorded_by=turn_source.PARTY_BRIDGE, origin=origin)
        entry["fixes"] = [*entry.get("fixes", ()), log][-FIXES_KEPT:]
        meta[row["id"]] = entry
        return row["id"]
    found = _edit(state_dir, project_id, edit, None, stamp)
    if found is None:
        raise ValueError("这条记忆已经不在了")
    return next(row for row in stored(state_dir, project_id) if row["id"] == found)


def _revisable(rows, meta, entry_id, allow, action):
    """(the live entry ``entry_id`` of ``rows`` with its meta merged in, its row) for a revision by the lead; ValueError when it is
    not there, is the style line, is history already, or ``allow(action, entry, None)`` (the caller's policy, run under the lock)
    gives a reason."""
    row = next((row for row in rows if row["id"] == str(entry_id) and not row["deleted"] and row["kind"] != "style"), None)
    if row is None:
        raise ValueError("这条记忆已经不在了（或是风格行）")
    entry = {**row, **(meta.get(row["id"]) or {})}
    if entry.get("valid") in SETTLED:
        raise ValueError("这条已经收进历史了，不用再改")
    reason = allow(action, entry, None) if allow else ""
    if reason:
        raise ValueError(reason)
    return entry, row


def _logged(meta, row, what, stamp, origin, why, was=None) -> dict:
    """The meta of ``row`` with one more line in its ``fixes``: what was done, when, from which job, why and what it was."""
    entry = dict(meta.get(row["id"]) or {})
    log = {"what": what, "at": stamp, "origin": _origin(origin), "why": clean(why, WHY), **({"was": was} if was else {})}
    entry["fixes"] = [*entry.get("fixes", ()), {key: value for key, value in log.items() if value}][-FIXES_KEPT:]
    return entry


def _free(rows, meta, text, kind, but="") -> None:
    """ValueError when the owner deleted a line of ``kind`` with this ``text`` (it is not written back) or another live one says
    the same (merge with it instead)."""
    for row in rows:
        if row["id"] != but and row["kind"] == kind and row["text"] == text:
            if row["deleted"]:
                raise ValueError("主人删掉过这条专项记忆，不再记回去。")
            if (meta.get(row["id"]) or {}).get("valid") not in SETTLED:
                raise ValueError(f"专项记忆里已有一条一样的（{row['id']}）：要合并就用 supersede，by 写它的 id。")


def _found(state_dir, project_id, entry_id) -> dict:
    return next(row for row in entries(state_dir, projects.read_record(state_dir, project_id)) if row["id"] == entry_id)


def update(state_dir, project_id, entry_id, *, text="", kind="", why="", origin=None, allow=None, now=None) -> dict:
    """The lead's correction of its live entry ``entry_id``: a new ``text`` and/or ``kind`` (one left out stays), the line as it
    was kept in the meta's ``fixes`` (``what`` edit, ``was`` its text and kind, ``why``, ``origin``; at most ``FIXES_KEPT`` of
    them). ``allow(action, entry, other)`` is the caller's policy, run under the lock: a reason it returns is a ValueError."""
    stamp = time.time() if now is None else now
    text = clean(text) if str(text or "").strip() else ""
    kind = kind_of(kind) if kind else ""
    if not text and not kind:
        raise ValueError("要改就给 text 或 kind")

    def edit(rows, meta):
        entry, row = _revisable(rows, meta, entry_id, allow, "update")
        text_after, kind_after = text or row["text"], kind or row["kind"]
        if (text_after, kind_after) == (row["text"], row["kind"]):
            raise ValueError("和原来一样，没有改")
        _free(rows, meta, text_after, kind_after, row["id"])
        meta[row["id"]] = _logged(meta, row, "edit", stamp, origin, why, {"text": row["text"], "kind": row["kind"]})
        row.update(text=text_after, kind=kind_after, at=stamp)
        return row["id"]
    return _found(state_dir, project_id, _edit(state_dir, project_id, edit, None, stamp))


def supersede(state_dir, project_id, entry_id, *, text="", kind="", by="", why="", origin=None, allow=None, now=None) -> tuple:
    """The entry that takes the place of the live ``entry_id``, which goes to the history (``valid`` superseded, ``superseded_by``
    the new id, its text stays): ``by`` is another live entry of the project (merging two that say the same), else ``text`` (and
    ``kind``, the old one's if left out) is written as the lead's new entry in the same write."""
    stamp = time.time() if now is None else now
    text = clean(text) if str(text or "").strip() else ""
    if not by and not text:
        raise ValueError("要替代就给 text（写新条），或 by（已有的一条的 id）")
    made = _origin(origin)

    def edit(rows, meta):
        entry, row = _revisable(rows, meta, entry_id, None, "supersede")
        if by:
            if str(by) == row["id"]:
                raise ValueError("不能用它自己替代自己")
            new = next((r for r in rows if r["id"] == str(by) and not r["deleted"] and r["kind"] != "style"), None)
            if new is None or (meta.get(new["id"]) or {}).get("valid") in SETTLED:
                raise ValueError(f"by 的那条（{by}）不在专项记忆里，或已经在历史里")
            created = False
        else:
            wanted = {"id": secrets.token_hex(3), "text": text, "kind": kind_of(kind) if kind else row["kind"], "source": "lead",
                      "at": stamp, "deleted": 0}
            same = next((r for r in rows if not r["deleted"] and r["kind"] == wanted["kind"] and r["text"] == text
                         and (meta.get(r["id"]) or {}).get("valid") not in SETTLED), None)
            created = same is None
            new = wanted if created else same
            if new["id"] == row["id"]:
                raise ValueError("和原来一样，没有改：只改正文用 update")
        reason = allow("supersede", entry, {**new, **(meta.get(new["id"]) or {})}) if allow else ""
        if reason:
            raise ValueError(reason)
        if created:
            _free(rows, meta, new["text"], new["kind"])
            rows.append(new)
            if made:
                meta[new["id"]] = {"origin": made}
        old = _logged(meta, row, "supersede", stamp, origin, why, {"text": row["text"], "kind": row["kind"]})
        old.update(valid="superseded", superseded_by=new["id"])
        meta[row["id"]] = old
        return row["id"], new["id"], created
    old_id, new_id, created = _edit(state_dir, project_id, edit, None, stamp)
    return _found(state_dir, project_id, old_id), _found(state_dir, project_id, new_id), created


def retire(state_dir, project_id, entry_id, *, why="", origin=None, allow=None, now=None) -> dict:
    """The lead puts the live ``entry_id`` away into the history (``valid`` done, its text stays, a line in ``fixes`` with ``why``)."""
    stamp = time.time() if now is None else now

    def edit(rows, meta):
        entry, row = _revisable(rows, meta, entry_id, allow, "retire")
        old = _logged(meta, row, "retire", stamp, origin, why)
        old.update(valid="done")
        old.pop("superseded_by", None)
        meta[row["id"]] = old
        return row["id"]
    return _found(state_dir, project_id, _edit(state_dir, project_id, edit, None, stamp))


def answer_record(state_dir, project_id, token) -> dict:
    """The question record ``token`` as it was answered (``note_answers``), {} when it was not kept or cannot be read."""
    try:
        return read_object(answer_path(state_dir, project_id, token))
    except ValueError:
        return {}


def version(rows) -> str:
    """What a turn reads of the memory, as eight hex digits: a hash of the live entries but the style line (``rows`` as ``entries``
    gives them), with what a correction changed of them. The same for every reader of the same files; an entry added, deleted
    or corrected changes it, a tombstone going does not."""
    live = sorted((row["id"], row["kind"], row["source"], row["text"], *(str(row.get(key) or "") for key in
                   ("layer", "applies", "valid", "asserted_by", "superseded_by")))
                  for row in rows if not row["deleted"] and row["kind"] != "style")
    return hashlib.sha1(json.dumps(live, ensure_ascii=False).encode()).hexdigest()[:8]


def set_style(state_dir, project_id, text, *, now=None, also=None) -> dict:
    """The one style line of the project: ``text`` replaces the one before (the last word the owner gave)."""
    stamp = time.time() if now is None else now
    wanted = {"id": secrets.token_hex(3), "text": clean(text), "kind": "style", "source": "lead", "at": stamp, "deleted": 0}

    def edit(rows, meta):
        rows[:] = [row for row in rows if row["kind"] != "style"]
        rows.append(wanted)
        return wanted
    return _edit(state_dir, project_id, edit, also, stamp)


def delete(state_dir, project_id, entry_id, *, now=None) -> bool:
    """Whether ``entry_id`` was a live entry: it becomes a tombstone (``deleted`` is the time)."""
    stamp = time.time() if now is None else now

    def edit(rows, meta):
        row = next((row for row in rows if row["id"] == str(entry_id) and not row["deleted"]), None)
        if row is None:
            return False
        row["deleted"] = stamp
        return True
    return _edit(state_dir, project_id, edit, None, stamp)


def forget(state_dir, project_id, before) -> int:
    """How many entries (tombstones too) written before ``before`` (an epoch; one with no time is kept) the file lost: the
    maintenance rule of the memory's age. Style lines stay."""
    def edit(rows, meta):
        gone = [row for row in rows if row["kind"] != "style" and 0 < row["at"] < before]
        rows[:] = [row for row in rows if row not in gone]
        return len(gone)
    try:
        return _edit(state_dir, project_id, edit)
    except KeyError:
        return 0


def _sidecar_rows(state_dir, project_id) -> dict:
    """Read-only v2 sidecar map (entry id -> dict) from ``projects/<id>/memory-v2.json``; {} when absent or unreadable."""
    def shape(data):
        rows = data.get("entries") if isinstance(data, dict) else None
        return rows if isinstance(rows, dict) else None
    found = _read(projects.folder(state_dir) / project_id / SIDECAR, shape) or {}
    return {str(key): value for key, value in found.items() if isinstance(value, dict)}


def _active_decision_count(state_dir, project_id) -> int:
    """Read-only count of active decisions in ``projects/<id>/decisions.jsonl``; 0 when absent or unreadable."""
    path = projects.folder(state_dir) / project_id / DECISIONS
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return 0
    found = {}
    for raw in text.splitlines():
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        entry_id = str(event.get("id") or "")
        if not _DECISION_ID.match(entry_id):
            continue
        op = event.get("op")
        if op == "add" and entry_id not in found:
            found[entry_id] = dict(event)
        elif op == "set" and entry_id in found and isinstance(event.get("fields"), dict):
            found[entry_id].update(event["fields"])
    return sum(1 for row in found.values() if str(row.get("status") or "active") == "active")


def effective_count(state_dir, record, *, rows=None) -> int:
    """Read-only count of active, unarchived memory entries of ``record``: live non-style entries not settled into
    history (``SETTLED``) and not archived/done/void or mirrored in ``memory-v2.json``, plus active rows in
    ``decisions.jsonl``. Never writes any file or acquires any lock."""
    pid = record.get("id") if isinstance(record, dict) else None
    if not projects.valid_id(pid):
        return 0
    sidecar = _sidecar_rows(state_dir, pid)
    source_rows = entries(state_dir, record) if rows is None else rows
    count = 0
    for row in source_rows:
        if row["deleted"] or row["kind"] == "style":
            continue
        if row.get("valid") in SETTLED:
            continue
        side = sidecar.get(row["id"]) or {}
        if side.get("mirror_of"):
            continue
        if side.get("status") in _INACTIVE_V2_STATUSES:
            continue
        count += 1
    return count + _active_decision_count(state_dir, pid)


def waterline_bucket(count: int, *, limit: int = LEAD_WATERLINE_LIMIT) -> str:
    """Waterline tier for active-project lead compacting reminders: '' at or below ``limit`` (default 60),
    else '60+', '80+', or '100+'."""
    n = int(count or 0)
    if n <= limit:
        return ""
    for tier in LEAD_WATERLINE_TIERS:
        if n >= tier and tier > limit:
            return f"{tier}+"
    return f"{limit}+"


def _memory_bytes(state_dir, project_id) -> int:
    """Read-only total byte size of ``memory.json`` and ``decisions.jsonl`` for ``project_id``."""
    total = 0
    for path in (memory_path(state_dir, project_id), projects.folder(state_dir) / project_id / DECISIONS):
        try:
            total += path.stat().st_size
        except OSError:
            pass
    return total


def _timestamp(record) -> float:
    for key in ("updated_at", "created_at"):
        value = record.get(key) if isinstance(record, dict) else None
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            return float(value)
    return 0.0


def waterline_stamp(state_dir) -> tuple:
    """Lightweight read-only mtime stamp over project records and memory files, for ``WebSettings.stamps()``."""
    root = projects.folder(state_dir)
    try:
        entries_ = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError:
        return ()
    out = []
    for path in entries_:
        name = path.name
        if path.suffix == ".json" and projects.valid_id(path.stem):
            try:
                out.append((name, path.stat().st_mtime_ns))
            except OSError:
                pass
        elif path.is_dir() and projects.valid_id(name):
            for fname in (FILE, META, SIDECAR, DECISIONS):
                child = path / fname
                try:
                    out.append((f"{name}/{fname}", child.stat().st_mtime_ns))
                except OSError:
                    pass
    return tuple(out)


def diagnose_waterline(state_dir, *, now=None, active_limit=None, paused_days=None) -> dict:
    """Read-only waterline diagnostics across all non-cancelled projects under ``state_dir``.

    Flags two categories without modifying any project or memory file:
    1. ``over_waterline``: active projects whose effective memory count exceeds ``active_limit`` (default 50).
    2. ``needs_archive``: ``done`` projects or ``paused`` projects idle for at least ``paused_days`` (default 7)
       that still retain effective (unarchived) memory entries.
    """
    stamp = time.time() if now is None else float(now)
    limit = WATERLINE_ACTIVE_LIMIT if active_limit is None else max(0, int(active_limit))
    pause_window = float(WATERLINE_PAUSED_DAYS) if paused_days is None else max(0.0, float(paused_days))
    scanned = 0
    over_waterline = []
    needs_archive = []
    for record in projects.records(state_dir):
        pid = record.get("id") if isinstance(record, dict) else None
        if not projects.valid_id(pid):
            continue
        state = projects.state_of(record)
        if state == projects.CANCELLED:
            continue
        scanned += 1
        active_entries = effective_count(state_dir, record)
        updated_at = _timestamp(record)
        idle_seconds = max(0.0, stamp - updated_at) if updated_at > 0 else 0.0
        idle_days = round(idle_seconds / 86400.0, 1) if updated_at > 0 else 0.0
        name = " ".join(str(record.get("name") or "").split())[:60] or pid
        if state == projects.ACTIVE and active_entries > limit:
            over_waterline.append({
                "project_id": pid,
                "name": name,
                "state": state,
                "active_entries": active_entries,
                "limit": limit,
                "bytes": _memory_bytes(state_dir, pid),
                "updated_at": updated_at,
                "idle_days": idle_days,
            })
        elif active_entries > 0 and (
            state == projects.DONE
            or (state == projects.PAUSED and updated_at > 0 and idle_seconds >= pause_window * 86400.0)
        ):
            needs_archive.append({
                "project_id": pid,
                "name": name,
                "state": state,
                "reason": "done" if state == projects.DONE else "long_paused",
                "active_entries": active_entries,
                "bytes": _memory_bytes(state_dir, pid),
                "updated_at": updated_at,
                "idle_days": idle_days,
            })
    over_waterline.sort(key=lambda item: (-item["active_entries"], -item["bytes"], item["project_id"]))
    needs_archive.sort(key=lambda item: (-item["active_entries"], -item["idle_days"], item["project_id"]))
    return {
        "thresholds": {
            "active_entries": limit,
            "paused_days": pause_window,
        },
        "scanned": scanned,
        "over_waterline_count": len(over_waterline),
        "needs_archive_count": len(needs_archive),
        "flagged_count": len(over_waterline) + len(needs_archive),
        "over_waterline": over_waterline,
        "needs_archive": needs_archive,
    }
