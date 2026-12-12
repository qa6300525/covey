"""Indexed JSON records with legacy-compatible reads and isolated invalid files."""
from __future__ import annotations

import atexit
import copy
import itertools
import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from covey.core import file_cache, storage_watch, timing
from covey.core.locks import resource_lock
from covey.core.statuses import NOT_ENDED, OPEN_QUESTIONS, QUESTION_TRANSITIONS
from covey.core.state import atomic_write_bytes, write_json

FRESH_SECONDS = 1.0  # A scan older than this is redone whatever the directory says.
SETTLE_SECONDS = 2.0  # Non-journaled directory mtime younger than this may still absorb same-tick renames.
UNCHANGED_RESCAN_SECONDS = 15.0  # Periodic recheck interval for settled unchanged non-journaled directories.
# A scan reads this many files at a time. On NAS, 927 job records read one by one took 2.0-2.3 s for a
# new process (a task runner's first query) and 0.65 s eight at a time; their stats 0.2 s and 0.03 s (S35).
SCAN_THREADS = 8
# Writers note each record they write in its directory's journal (note_change, from write_private_text),
# so a store catches up from the names added since its last look instead of listing the directory:
# with ~1000 job records a changed directory's listing took about 100 ms on NFS, the new lines 1-3 ms (S45).
JOURNAL = ".journal"  # Not *.json: Path.glob('*.json') matches dot files too.
JOURNALED = frozenset({"jobs", "questions", "held-notes"})
# A full listing still runs every 600 s (with .index saved every 300 s) for writes the journal missed,
# and missed journal appends write RELIST so readers catch up right away instead of waiting for LIST_SECONDS.
# Only a process that saves .index (the Bridge) lists for that; the others take a newer .index instead (_swept).
LIST_SECONDS = 600.0
INDEX_SECONDS = 300.0
RELIST = "!"
MARK_MISSES = True
# The notes are appended by one thread of each process (_Notes), not by the writer, which returns once its record is
# on the disk: an append opens the journal with O_CREAT, which waits for the folder's lock while another process lists
# the folder, and with 14,000 job records on NFS that held the answer to a question 76 s (2026-12-11) and 33 s
# (2026-12-12) before its follow-up was queued. A folder's notes waiting meanwhile go in one append, in the order
# written. Past PENDING_MAX of them in one folder they are dropped for a RELIST, as a failed append is.
PENDING_MAX = 10000
# How long a handoff to another process waits for this one's notes (flush_notes): a task runner's done.json and its
# exit, any process's exit. A process killed before its notes are written leaves those records to the next listing.
FLUSH_SECONDS = 5.0
_missed = set()  # The folders (str) where a note of this process failed or was dropped and no RELIST was written since.


class _Notes:
    """This process's journal notes not yet appended, and the one thread that appends them (note_change), there while
    there are some."""

    def __init__(self):
        self.cond = threading.Condition()  # Guards what is here, and _missed.
        self.pending: dict[str, tuple[Path, dict[str, None]]] = {}  # Folder (str) -> (folder, its names in order).
        self.flying: dict[str, tuple[str, ...]] = {}  # Folder (str) -> the names of the append under way.
        self.noted = 0  # Notes taken so far.
        self.written = 0  # The notes up to this one are appended, or left to a RELIST.
        self.running = False  # A run (_run) is appending; it ends once nothing is left, and the next note starts one.

    def add(self, folder: Path, name: str):
        key = str(folder.absolute())
        with self.cond:
            entry = self.pending.get(key)
            if entry is None:
                entry = self.pending[key] = (folder, {})
            names = entry[1]
            if len(names) >= PENDING_MAX and name not in names:
                names.clear()  # Too far behind the disk: the readers list the folder instead.
                if MARK_MISSES:
                    _missed.add(key)
            names[name] = None
            self.noted += 1
            if self.running:
                return
            self.running = True
        try:
            threading.Thread(target=self._run, daemon=True, name="store-journal").start()
        except RuntimeError:  # No new thread (the interpreter is shutting down): this writer appends, as before.
            self._run()

    def _run(self):
        try:
            while self._round():
                pass
        except BaseException:
            with self.cond:
                self.running = False  # The next note starts another run.
            raise

    def _round(self) -> bool:
        """Append one batch of what is noted; False, with ``running`` cleared in the same hold of ``cond``, when nothing is
        left: a note after that starts another run."""
        with self.cond:
            if not self.pending:
                self.running = False
                return False
            batch, self.pending, upto = self.pending, {}, self.noted
            self.flying = {key: tuple(names) for key, (_, names) in batch.items()}
        try:
            for key, (folder, _) in batch.items():
                self._append(folder, key, self.flying[key])
        finally:  # Also when one raised (its folder is marked): a flush never waits on it for ever.
            with self.cond:
                self.flying = {}
                self.written = max(self.written, upto)
                self.cond.notify_all()
        return True

    def unwritten(self, folder: Path) -> set:
        """The names this process noted in ``folder`` that the journal may not have yet: a store of this process reads
        them again with the journal's new lines, as another process will once they are appended."""
        key = str(folder.absolute())
        with self.cond:
            entry = self.pending.get(key)
            return set(self.flying.get(key, ())) | (set(entry[1]) if entry is not None else set())

    def _append(self, folder: Path, key: str, names: tuple[str, ...]):
        with self.cond:  # Taken now: a note dropped while this append runs marks the folder again, for the next one.
            missed = MARK_MISSES and key in _missed
            _missed.discard(key)
        payload = ((RELIST + "\n" if missed else "") + "".join(f"{item}\n" for item in names)).encode()
        ok = False
        try:
            # Opened without O_CREAT while it is there: an O_CREAT open takes the folder's lock, which a listing of the
            # folder on this machine holds for as long as it takes (7-28 s for 14,000 job records on NFS).
            with storage_watch.watched(f"写文件 {folder.name}/{JOURNAL}"):
                try:
                    fd = os.open(folder / JOURNAL, os.O_WRONLY | os.O_APPEND)
                except FileNotFoundError:
                    fd = os.open(folder / JOURNAL, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                try:
                    os.write(fd, payload)
                finally:
                    os.close(fd)
            ok = True
        except OSError:
            pass  # Marked below: this process's next note of the folder writes RELIST, and readers list it then.
        finally:
            if not ok and MARK_MISSES:
                with self.cond:
                    _missed.add(key)

    def flush(self, timeout: float) -> bool:
        """Wait at most ``timeout`` seconds for the notes taken so far; whether they are written."""
        with self.cond:
            upto = self.noted
            if self.written >= upto:
                return True
            with storage_watch.watched(f"等写完 {JOURNAL}"):
                return self.cond.wait_for(lambda: self.written >= upto, timeout)


_notes = _Notes()
os.register_at_fork(after_in_child=_notes.__init__)  # A forked child has no notes or thread: its parent appends them.
atexit.register(lambda: _notes.flush(FLUSH_SECONDS))


def _outbox_pending(record) -> bool:
    """Whether ``record`` may be due for saved-result redelivery (independent of wall-clock ``outbox_next_at``)."""
    if record.get("outbox_version") != 1:
        return False
    if record.get("outbox_state") in ("paused", "delivered"):
        return False
    if record.get("delivery_ok") is True and not (
        record.get("execution_status") == "waiting_user" and record.get("question_delivery_ok") is not True
    ):
        return False
    if not record.get("paused_question_delivery") and (
        record.get("verified_reply_authorized") is not True
        or record.get("verified_reply_state") != "authorized"
    ):
        return False
    return True


# Lightweight in-memory active subsets per folder (built on load, maintained on record updates; never persisted in .index).
ACTIVE_SETS = {
    "jobs": {
        "outbox_pending": _outbox_pending,
        "policy_retry_active": lambda record: record.get("policy_retry_state") in ("pending", "submitting"),
    },
}
INDEX = ".index"  # JsonDirectoryStore.save_index; not *.json either.
LEGACY_INDEXED = ('topic_id', 'chat_id', 'job_id', 'status', 'request_id')  # Fields older .index files carried before ``indexed`` was saved.
INDEXED = (*LEGACY_INDEXED, 'auto_retry_state')  # The fields a query can filter on.
# Fields kept beside INDEXED (in .index too) for ``narrow``, a query's cheap test on them before any record is read;
# no index entry is made of them. An .index of a release before them has none: ``narrow`` is then told so (None).
CARRIED = ('updated_at',)
# A file two threads read at about the same time, with different results, is read once more, so the later read stays;
# this many times at most, then the next look reads it (JsonDirectoryStore._fetch).
ROUNDS = 3
# A catch-up under way is waited for until it is this old (one takes milliseconds from the journal, a listing of a large
# directory on NFS a few hundred); a reader that finds one older answers from the last catch-up instead (T677).
PATIENCE = 1.0
# The records of a folder that another process may be writing now, by their INDEXED fields: a task's record, which its runner
# moves on (queued → running → its end). A reader left behind by a stuck catch-up knows only this process's writes, so for
# minutes the web page took a task its runner had started for queued (排队, out of 在做) and the butler said so (2026-12-01
# T1133: the jobs catch-up stuck 20:39-20:46 and 20:47-20:49). While one is stuck these are read again by name, on a thread
# of their own, at most every LIVE_EVERY seconds (JsonDirectoryStore._keep_live).
LIVE = {
    "jobs": lambda fields: fields.get("status") in NOT_ENDED,
    "questions": lambda fields: fields.get("status", "pending") in OPEN_QUESTIONS | {"set_aside"},
}
LIVE_EVERY = 1.0
# The Bridge with the 本机实时通道 (core/live_channel.py) on: its stores of JOURNALED folders ``follow`` the disk on a
# thread of their own, every FOLLOW_SECONDS (FRESH_SECONDS: another process's write that does not come by the channel
# shows as soon as before), and its queries answer from memory, which the channel and this process's writes keep
# (``apply``). A record put in that way stays until a read of the disk is as new (its ``revision``), or, without one,
# PIN_SECONDS: past the NFS client's attribute cache (acdirmax=30), within which a read may find the file as it was.
FOLLOW_SECONDS = FRESH_SECONDS
PIN_SECONDS = 45.0
EARLY_MAX = 10000  # Records ``apply`` keeps for a store's first catch-up (the Bridge's start); later ones wait for the disk.
_scope = threading.local()
_listeners = []  # Called with (folder name, record name) after each note_change of this process (listen).


class Busy(Exception):
    """A store was not free within the ``bounded`` time of the asking thread: another thread holds its lock, or is in
    the catch-up the query must wait for (JsonDirectoryStore._look: the first one, or reading records the query needs),
    which may be stuck on the network disk (an NFS open of the journal hung for minutes, 2026-11-23 T673)."""


@contextmanager
def bounded(seconds):
    """Inside, a query, count or max_field of this thread waits at most ``seconds`` for a store and raises Busy instead
    of waiting on: for its lock, or for another thread's catch-up when there is nothing yet to answer from or the query
    needs records known only by their fields. For a reader that must not hang behind another thread's stuck scan (the
    web page's push, app/web/web_sync.py). Outside it, and on other threads, such a query waits as long as it takes."""
    before = getattr(_scope, "wait", None)
    _scope.wait = seconds
    try:
        yield
    finally:
        _scope.wait = before


def listen(callback):
    """``callback(folder name, record name)`` after each record this process writes in a journaled folder (note_change):
    a reader that wants to look at once, not at its next poll. It must return at once (it runs in the writer's thread,
    maybe under the record's lock): set an event, nothing more. Without one, nothing changes."""
    if callback not in _listeners:
        _listeners.append(callback)


def unlisten(callback):
    if callback in _listeners:
        _listeners.remove(callback)


def note_change(folder, name):
    """A writer's note that it wrote record ``name`` in ``folder``, for the folders that keep a journal: appended by this
    process's journal thread (_Notes), not waited for; the listeners hear of it at once. If an append fails, readers
    catch up at the next listing or once this process's next note writes RELIST."""
    folder = Path(folder)
    if folder.name not in JOURNALED:
        return
    _notes.add(folder, name)
    notify(folder.name, name)


def flush_notes(timeout=FLUSH_SECONDS) -> bool:
    """Wait at most ``timeout`` seconds until the journal has this process's notes so far: before a handoff after which
    another process looks for those records by the journal (a task runner's done.json). Whether it has them."""
    return _notes.flush(timeout)


def notify(folder, name):
    """Tell the listeners (``listen``) that record ``name`` of folder ``folder`` (its name) changed: this process wrote it
    (note_change), or the 本机实时通道 brought another process's write (JsonDirectoryStore.apply, app/turns/live.py)."""
    for callback in tuple(_listeners):
        try:
            callback(folder, name)
        except Exception:  # noqa: BLE001 - a listener never fails a write
            pass


def _record_name(name):
    """A record file's name: ``*.json``, not a dot file (a writer's temp file, the journal), no path."""
    return name.endswith('.json') and not name.startswith('.') and '/' not in name


@contextmanager
def one_scan():
    """One message or click: inside, each store is checked as usual on its first query (or answered from the last
    catch-up while another thread's is stuck, JsonDirectoryStore._look), and later
    queries rescan only when that scan is over FRESH_SECONDS old, not on every change of the
    directory; a record this process writes meanwhile is re-read by name. Another process's write
    shows within FRESH_SECONDS, as it may anyway with coarse directory timestamps. The 870 job
    files cost 0.13-0.2 s a scan on NAS, several times per message before. Outside
    the block, and on other threads, nothing changes."""
    if getattr(_scope, "checked", None) is not None:
        yield
        return
    _scope.checked = set()
    try:
        yield
    finally:
        _scope.checked = None


class JsonDirectoryStore:
    """One directory of JSON records, known to this process: each record's indexed fields (INDEXED)
    always, the whole record once a query needed it. A new process learns the fields from .index
    (saved by the Bridge, save_index) and the journal since, so it reads only the records it asks
    for; without .index it reads them all, as a long-lived Bridge does anyway.

    No read of the disk holds ``lock``, which guards what is in memory: an NFS open of the journal hung for minutes
    under it, and every reader and writer of the records with it (T673, T677). One thread at a time catches up or
    reads the records a query needs (``refreshing``) and puts what it read in under ``lock``. The others wait for it,
    as before, until it is PATIENCE old, then answer from the last catch-up, with this process's own writes since read
    again by name. A query waits on only when there is nothing to answer from yet (a new process's first catch-up),
    it needs a record known only by its fields, or a write was not named."""

    def __init__(self, directory):
        self.directory = Path(directory)
        self.lock = threading.RLock()  # What is in memory; never held while the disk is read.
        self.refreshing = threading.RLock()  # The one thread catching up (_check) or reading records a query needs.
        self.since = 0.0  # When the thread holding ``refreshing`` took it.
        self.known = False  # A catch-up has ended: a query can answer from it while another one is under way.
        self.marks = itertools.count(1)  # Taken around each read and at each write: their order across threads.
        self.signature = None
        self.settled = False
        self.checked_at = 0.0
        self._fingerprints = {}  # name -> (ino, mtime_ns, size), updated in place under ``lock``.
        self._records = {}  # name -> the whole record, updated in place under ``lock``.
        self._entries = {}  # name -> immutable (fingerprint, record) pair for lock-free single-file ``_read``.
        self.fields = {}  # name -> its INDEXED fields, for every record known.
        self.inodes = {}  # name -> inode number of the file the fields came from.
        self.seen = {}  # name -> (first, last) marks of the read its entry comes from; a gone file's while needed.
        self.journaled = self.directory.name in JOURNALED
        self.journal = None  # (inode, offset) of the journal read up to; None: list instead.
        self.listed_at = 0.0
        self.seeded = False  # .index tried (_seed).
        self.index_at = 0.0  # ``saved_at`` of the .index taken last (_seed, _swept), or saved last (save_index).
        self.index_file = None  # (inode, mtime_ns) of the .index file read last: _swept reads no other one twice.
        self.keeps_index = False  # This process saves .index (save_index): it lists the folder itself, never takes one.
        self.indexed_fields = frozenset(INDEXED)  # Which INDEXED fields every entry in ``fields`` reflects.
        self.seeded_missing = set()  # Names seeded from an older .index lacking a new INDEXED field, not yet read from disk.
        self.active_predicates = ACTIVE_SETS.get(self.directory.name, {})
        self.active = {key: set() for key in self.active_predicates}  # Active key -> matching record file names.
        self.active_unknown = set()  # Names seeded from .index whose full records have not yet been inspected for ``active``.
        self.version, self.saved, self.saved_at = 0, -1, 0.0
        self.index = {}  # (field, value) -> the names whose INDEXED ``field`` is ``value``; kept as ``fields`` move (_index_one).
        self.changes = 0  # Counts the changes of the records in memory, for ``touched``.
        self.touched = {}  # name -> ``changes`` when its record in memory last changed, came or became invalid (``stamp``).
        self.invalid = set()
        self.refused = set()  # (name, fingerprint) of the records a ``where`` raised on, already logged.
        self.written = {}  # name -> mark of this process's write of it not yet read back; None: unknown, list again.
        self.blind = 0  # The mark of the latest write while ``written`` is None.
        self.flying = 0  # Reads under way (_fetch): a gone file's marks are kept while one is.
        self.live = LIVE.get(self.directory.name)  # Which records another process may be writing now (LIVE), None: none.
        self.live_at = 0.0  # When _keep_live last started a read of them.
        self.live_thread = None  # That read's thread.
        self.following = False  # Queries answer from memory; the disk is caught up on ``follow``'s thread (FOLLOW_SECONDS).
        self.follow_thread = None
        self.follow_every = FOLLOW_SECONDS
        self.kick = threading.Event()  # Catch up now: a write this process could not name (invalidate_directory).
        self.busy_since = None  # When the follow thread's catch-up under way began; None: none is.
        self.caught_up_at = 0.0  # When the follow thread's last catch-up ended.
        self.ahead = {}  # name -> (revision, mono, put at) of a record ``apply`` put in, until a read of the disk is as new.
        self.early = []  # What ``apply`` got before the first catch-up, put in once it is over.
        self.applied = self.stale = 0  # Records ``apply`` put in, and those it found older than what it had.

    @property
    def cache(self):
        return self._fingerprints, self._records

    @property
    def records(self):
        """name -> the whole record, once read."""
        return self._records

    @property
    def fingerprints(self):
        return self._fingerprints

    def _update_active(self, name, record):
        """Maintain in-memory active subsets for ``name``; caller holds ``lock``."""
        self.active_unknown.discard(name)
        if not self.active_predicates:
            return
        if record is None:
            for members in self.active.values():
                members.discard(name)
            return
        for key, predicate in self.active_predicates.items():
            try:
                matched = bool(predicate(record))
            except Exception:  # noqa: BLE001 - keep malformed records eligible so query's where logs and skips them
                matched = True
            if matched:
                self.active[key].add(name)
            else:
                self.active[key].discard(name)

    def _hydrate_active(self, active, filters=None):
        """Read records seeded from .index whose active-subset membership is not yet known."""
        if active is None or active not in self.active:
            return
        with self._held():
            if not self.active_unknown:
                return
            need = self.active_unknown & self._selected(filters) if filters else set(self.active_unknown)
            paths = [self.directory / name for name in sorted(need) if name not in self._records and name in self.fields]
        if paths:
            with self._leading(wait=True):
                with self._held():
                    paths = [path for path in paths if path.name not in self._records and path.name in self.fields]
                self._fetch(paths)

    def query(self, where=None, *, log=None, narrow=None, readonly=False, active=None, **filters):
        """(path, a copy of the record) per record matching the indexed ``filters``, optional in-memory
        ``active`` subset name, and, when given, ``where(record)``. A filter's value is one value, or a set
        (frozenset) of them: any of those (status=RUNNING). ``where`` sees the cached record (it must not change it),
        so only the records it accepts are copied. A record ``where`` raises on (a field of the wrong type) is
        left out, and ``log`` gets one line for it until the file changes: one bad record must not
        stop a loop over the others. Inside one_scan() a repeated query reuses the scan. Only the
        records the filters select are read, if not read before. ``narrow(fields)``, when given, tests a record's
        INDEXED and CARRIED fields (a dict of those it has and the store knows: one from an .index before CARRIED
        has none of them) and must be true for every record ``where`` would accept; a record it is false for is not
        read at all. It must say True when a field it needs is missing. ``narrow``, ``where``, ``log`` and the copies
        run with no lock of the store held.

        ``readonly``: the cached records themselves instead of copies, for a reader that only reads them, as ``where``
        does: the board's read every few seconds copied the last three days' 1600 job records (17 MB) in 0.3 s of the
        one interpreter lock. The caller and whatever it hands them to must change nothing in them, nested lists and
        dicts included. What is in memory is never changed in place either (``_merge`` and ``_put`` put a record in
        whole), so a record so read stays as it was read while other threads write."""
        if active is not None and active not in self.active:
            raise ValueError(f"unknown active index: {active}")
        self._look(time.monotonic())
        self._hydrate_active(active, filters)
        rows, missing = self._rows(filters, narrow, active=active)
        if missing:  # Known only by their fields (from .index): read by one thread at a time.
            with self._leading(wait=True):
                with self._held():  # Less those another thread read while this one waited.
                    missing = [path for path in missing if path.name not in self._records and path.name in self.fields]
                self._fetch(missing)
            rows, _ = self._rows(filters, narrow, active=active)
        return [(self.directory / name, record if readonly else copy.deepcopy(record)) for name, record in rows
                if where is None or self._accepts(where, name, record, log)]

    def lookup(self, **filters):
        """``query(**filters)`` (no ``where``) without a catch-up when what is in memory already names the records they select
        (a click's job, app/clicks/card_routing.py job_route): each one it names read again by its name, a stat and a read
        of a file that changed (as ``_reread``), never the listing of the directory a catch-up does every LIST_SECONDS (4-6 s
        on the network disk, T1130). As ``query`` when nothing in memory names one (no catch-up yet in this process, a
        record written since the last one), none it names is there any more, or the store follows the disk (``follow``:
        ``query`` reads none then)."""
        with self._held():
            names = (sorted(self._selected(filters))
                     if filters and self.known and not self.following
                     and (not self.seeded_missing or all(key in self.indexed_fields for key in filters)) else [])
        if names:
            self._fetch([self.directory / name for name in names], again=True)
            rows, _ = self._rows(filters, None)
            if rows:
                return [(self.directory / name, copy.deepcopy(record)) for name, record in rows]
        return self.query(**filters)

    def _rows(self, filters, narrow, active=None):
        """((name, the cached record) of each record ``filters``, ``active`` and ``narrow`` select, in name order;
        the paths of those known only by their fields), from what is in memory: ``narrow`` runs with no lock held."""
        with self._held():
            selected = self._selected(filters, active=active)
            if not selected:
                return [], []
            if narrow is None:
                names = sorted(selected)
                return ([(name, self._records[name]) for name in names if name in self._records],
                        [self.directory / name for name in names if name not in self._records])
            fields = {name: self.fields[name] for name in selected}
        names = sorted(name for name, each in fields.items() if self._narrows(narrow, each))
        with self._held():
            return ([(name, self._records[name]) for name in names if name in self._records],
                    [self.directory / name for name in names if name not in self._records])

    def _hydrate_unindexed(self, keys, filters=None):
        """Read records seeded from an older .index that lacked any field in ``keys``, narrowed by already-indexed ``filters``."""
        with self._held():
            if not self.seeded_missing or all(key in self.indexed_fields for key in keys):
                return
            known = {k: v for k, v in (filters or {}).items() if k in self.indexed_fields}
            need = self.seeded_missing & self._selected(known) if known else set(self.seeded_missing)
            paths = [self.directory / name for name in sorted(need) if name not in self.records and name in self.fields]
        if paths:
            with self._leading(wait=True):
                with self._held():
                    records = self.records
                    paths = [path for path in paths if path.name not in records and path.name in self.fields]
                self._fetch(paths)

    def count(self, **filters):
        """How many records the indexed ``filters`` (as query's) select, from the fields alone: none is read or copied."""
        self._look(time.monotonic())
        self._hydrate_unindexed(filters, filters)
        with self._held():
            return len(self._selected(filters))

    def stamp(self, **filters) -> tuple:
        """What changes whenever a record the indexed ``filters`` select is changed, comes or goes: (how many they select,
        the latest of their ``touched`` marks), from what is in memory: none is read or copied. A reader that would
        draw the same thing again from the same records (app/project/project_cards.py, every second) skips while it stays.
        A record that enters the selection has changed (its fields did), so it brings a newer change; one that leaves it
        lowers the count unless one enters."""
        self._look(time.monotonic())
        self._hydrate_unindexed(filters, filters)
        with self._held():
            names = self._selected(filters)
            return len(names), max((self.touched.get(name, 0) for name in names), default=0)

    def field_values(self, field, **filters) -> set:
        """Distinct values of indexed/carried ``field`` among records matching ``filters``, without copying records."""
        self._look(time.monotonic())
        self._hydrate_unindexed((field, *filters), filters)
        with self._held():
            return {
                val for name in self._selected(filters)
                if (val := self.fields.get(name, {}).get(field)) is not None
            }

    def _take(self, lock, within=None):
        """``lock`` acquired: waited for as long as it takes, or (inside ``bounded``) at most that long: Busy then.
        ``within`` seconds, when given: False when not acquired by then, or by the end of ``bounded``'s wait."""
        wait = getattr(_scope, "wait", None)
        if within is not None:
            return lock.acquire(timeout=max(0.0, within if wait is None else min(within, wait)))
        if wait is None:
            lock.acquire()
        elif not lock.acquire(timeout=max(0.0, wait)):
            raise Busy(self.directory.name)
        return True

    @contextmanager
    def _held(self):
        """The store's lock, waited for as long as it takes, or (inside ``bounded``) at most that long: Busy then."""
        self._take(self.lock)
        try:
            yield
        finally:
            self.lock.release()

    @contextmanager
    def _leading(self, wait, within=None):
        """``refreshing``: whether this thread holds it inside. ``wait``: as long as it takes, or (inside ``bounded``)
        at most that long, Busy then, or at most ``within`` seconds when given; otherwise only when no other thread
        holds it."""
        if not (self._take(self.refreshing, within) if wait else self.refreshing.acquire(blocking=False)):
            yield False
            return
        self.since = time.monotonic()
        try:
            yield True
        finally:
            self.refreshing.release()

    def _selected(self, filters, active=None):
        """The names of the records whose indexed fields (and optional ``active`` subset) match ``filters``, as a fresh
        set. Taken from the smallest set first so selective queries touch only their own records."""
        found = []
        if active is not None:
            names = self.active[active] | self.active_unknown if self.active_unknown else self.active[active]
            if not names:
                return set()
            if not filters:
                return set(names)
            found.append(names)
        elif not filters:
            return set(self.fields)
        for key, value in filters.items():
            if isinstance(value, (set, frozenset)):
                if not value:
                    return set()
                names = set().union(*(self.index.get((key, one), ()) for one in value))
            else:
                names = self.index.get((key, value), ())
            if self.seeded_missing and key not in self.indexed_fields:
                names = set(names) | self.seeded_missing
            if not names:
                return set()
            found.append(names)
        found.sort(key=len)
        names = set(found[0])
        for other in found[1:]:
            names &= other
        return names

    def _missing(self, names):
        """The paths of the records among ``names`` known only by their fields (from .index)."""
        records = self.records
        return [self.directory / name for name in names if name not in records and name in self.fields]

    def max_field(self, field):
        """The largest whole number in indexed ``field`` (one of INDEXED) over the records, 0 when none:
        from the fields alone, no record is read (the Bridge's first job number at start, repo review R4)."""
        self._look(time.monotonic())
        self._hydrate_unindexed((field,))
        with self._held():
            return max((int(value) for fields in self.fields.values() if (value := fields.get(field)) is not None
                        and (isinstance(value, int) or value.isdigit())), default=0)

    def _look(self, asked):
        """Catch up for a query asked at ``asked``; inside one_scan() a fresh scan is reused. Another thread's catch-up
        under way is waited for, as before, until it is PATIENCE old; one older (stuck on the disk) is left behind:
        the query answers from the last catch-up, with this process's writes since read again by name. It waits on
        when there is nothing to answer from yet or a write it cannot name (``written`` None). Following (``follow``),
        it reads no disk once the first catch-up is over: the follow thread catches up, and a stuck one has the records
        another process may be writing read again by name (``_keep_live``), as a left-behind query does."""
        if self.following:
            with self._held():
                ready, busy = self.known, self.busy_since
            if ready:
                if busy is not None and time.monotonic() - busy > PATIENCE:
                    self._keep_live()
                return
        checked = getattr(_scope, "checked", None)
        with self._held():
            reuse = (checked is not None and self in checked and self.written is not None
                     and time.monotonic() - self.checked_at <= FRESH_SECONDS)
            mine = list(self.written) if reuse else None
        if reuse:
            self._reread(mine)
            return
        with self._leading(wait=False) as leading:
            if leading:
                self._check(self._waited(asked))
        if not leading:
            with self._held():
                behind = self.known and self.written is not None
            with self._leading(wait=True, within=self._patience() if behind else None) as leading:
                if leading:
                    self._check(self._waited(asked))
            if not leading:  # Left behind: answer from the last catch-up and this process's writes since.
                with self._held():
                    mine, since = (None if self.written is None else list(self.written)), self.since
                if mine is not None:
                    timing.add("behind", f"{self.directory.name}:{round((time.monotonic() - since) * 1000)}")
                    self._reread(mine)
                    self._keep_live()
                    return
                with self._leading(wait=True):  # A write it cannot name came meanwhile: wait for the catch-up.
                    self._check(self._waited(asked))
        if checked is not None:
            checked.add(self)

    def _keep_live(self):
        """Left behind by a stuck catch-up (``_look``): the records another process may be writing now (LIVE: a task's, its
        runner's) read again by name on a thread of their own, a stat each and a read of those that changed (the index redone
        only when their fields did), so the queries after it see them move on. One such read at a time, at most every
        LIVE_EVERY seconds; no query waits for it, as it may hang on the disk as the catch-up did. A record another process
        made meanwhile still waits for the catch-up."""
        if self.live is None:
            return
        now = time.monotonic()
        with self._held():
            if now - self.live_at < LIVE_EVERY or (self.live_thread is not None and self.live_thread.is_alive()):
                return
            names = [name for name, fields in self.fields.items() if self._narrows(self.live, fields)]
            if not names:
                return
            self.live_at = now
            paths = [self.directory / name for name in names]
            self.live_thread = thread = threading.Thread(target=lambda: self._fetch(paths, again=True), daemon=True,
                                                         name=f"store-live-{self.directory.name}")
        thread.start()

    def _patience(self):
        """How much longer the catch-up under way is waited for: until it is PATIENCE old."""
        return max(0.0, PATIENCE - (time.monotonic() - self.since))

    def _waited(self, asked):
        """Now, noting the wait since ``asked`` when there was one: behind another thread's scan, wait=jobs:850 (S41)."""
        now = time.monotonic()
        if now - asked > 0.005:
            timing.add("wait", f"{self.directory.name}:{round((now - asked) * 1000)}")
        return now

    def catch_up(self):
        """Know the directory as it is now, reading no record that has not changed since .index: a new
        process's head start (app/turns/runner.py warm_records). A query meanwhile waits for it when it has nothing else
        to answer from or needs a record it reads."""
        with self._leading(wait=True):
            self._check(time.monotonic())

    def warm(self):
        """``catch_up`` and read every record known only by its fields: the head start of a process about to read them
        all (the Bridge's start, app/unified.py warm_records). A query that needs a record meanwhile waits for it, as
        for any scan; a count, or a query over records already read, answers from the fields it caught up."""
        with self._leading(wait=True):
            self._check(time.monotonic())
            with self._held():
                missing = self._missing(self.fields)
            self._fetch(missing)

    def _check(self, now):
        """Catch up when the directory changed or the last look is over FRESH_SECONDS old: from the
        journal's new lines when it can (_from_journal), else by listing the directory. The caller holds
        ``refreshing``, not ``lock``: the disk is read without it, and what was read goes in under it, this process's
        writes meanwhile kept to be read again (``written``)."""
        if not self.seeded:
            self._seed(now)
        try:
            with storage_watch.watched("查目录 " + self.directory.name):
                stat = file_cache.retry_transient(self.directory.stat)
            signature = (stat.st_ino, stat.st_mtime_ns)
        except FileNotFoundError:
            signature = None
        with self._held():
            if signature == self.signature and now - self.checked_at <= FRESH_SECONDS:
                return
            if (not self.journaled and signature is not None and signature == self.signature
                    and self.settled and self.written == {} and now - self.listed_at < UNCHANGED_RESCAN_SECONDS):
                self.checked_at = now
                return
            self.checked_at = now
            before, journal, listed_at = self.signature, self.journal, self.listed_at
            written = None if self.written is None else set(self.written)

        def settle():
            if self.signature is before:  # Not written by this process meanwhile (invalidate_directory).
                self.signature = signature
            self.known = True
            early, self.early = self.early, []
            for name, record, rev, mono in early:  # What came by the channel meanwhile, unless the disk is as new.
                self._put(name, record, rev, mono)
        found = self._from_journal(now, journal, written, listed_at)
        if found is not None:
            names, position, swept = found

            def caught_up():
                self.journal = position
                if swept is not None:  # As if listed when the .index taken was saved, as _seed takes one.
                    self.listed_at, self.index_at = now - max(0.0, time.time() - swept), max(self.index_at, swept)
                settle()
            self._fetch([self.directory / name for name in names], again=True, always=bool(names), settle=caught_up)
            timing.add("journal" if swept is None else "swept",
                       f"{self.directory.name}:{round((time.monotonic() - now) * 1000)}")
            return
        # A rescan reads only the files whose inode changed: every writer replaces a record whole
        # (write_private_text renames a new file over it), and this NAS never reuses an inode
        # (300 rewrites, S39). On NFS a stat per file cost 0.3-0.9 s for 976 job records, as
        # each one went to the server once the directory had changed; the listing 1.3 ms.
        position = self._journal_end()
        first = next(self.marks)
        inodes = self._list()
        last = next(self.marks)
        with self.lock:
            changed = [self.directory / name for name, inode in inodes.items()
                       if self.inodes.get(name) != inode or (name not in self.fields and name not in self.invalid)]
            gone = [(name, first, last, None, None, False) for name in set(self.fields) | self.invalid
                    if name not in inodes]

        def listed():
            self.listed_at, self.journal = now, position
            self.settled = signature is not None and (time.time() - signature[1] / 1e9) >= SETTLE_SECONDS
            if self.written is None and self.blind < first:  # Every write it could not name was before the listing.
                self.written = {}
            if self.flying == 1:  # No other read under way: no read older than a gone file's is left to drop.
                self.seen = {name: marks for name, marks in self.seen.items() if name in self.fields or name in self.invalid}
            settle()
        self._fetch(changed, made=gone, always=True, settle=listed)
        # Which phase of a flow paid for a rescan, and how much: scan=jobs:254 (S39).
        timing.add("scan", f"{self.directory.name}:{round((time.monotonic() - now) * 1000)}")

    def _seed(self, now):
        """Start from .index: every record's fields and inode, and the journal position they reflect.
        The journal since then (or a listing, should it have been replaced) brings them up to date."""
        with self._held():
            self.seeded = True
            if not self.journaled or self.fields or self.invalid:
                return
        try:
            saved, self.index_file = self._index_file()
            position = tuple(saved["journal"])
            entries = {name: (int(inode), dict(fields)) for name, (inode, fields) in saved["entries"].items()
                       if _record_name(name)}
            saved_at = float(saved["saved_at"])
            age = max(0.0, time.time() - saved_at)
            position = (int(position[0]), int(position[1]))
            raw_indexed = saved.get("indexed")
            seeded_indexed = (frozenset(field for field in raw_indexed if field in INDEXED)
                              if isinstance(raw_indexed, list) else frozenset(LEGACY_INDEXED))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            return
        with self.lock:
            if self.fields or self.invalid:
                return
            self.fields = {name: fields for name, (_, fields) in entries.items()}
            self.inodes = {name: inode for name, (inode, _) in entries.items()}
            self.journal, self.listed_at, self.index_at = position, now - age, saved_at
            self.index = _built(self.fields)
            self.active = {key: set() for key in self.active_predicates}
            self.active_unknown = set(self.fields) if self.active_predicates else set()
            if seeded_indexed >= frozenset(INDEXED) or not self.fields:
                self.indexed_fields = frozenset(INDEXED)
                self.seeded_missing = set()
            else:
                self.indexed_fields = seeded_indexed
                self.seeded_missing = set(self.fields)
            self.version += 1

    def save_index(self, every=None):
        """Write .index when something changed since the last one, at most every ``every`` seconds (INDEX_SECONDS
        unless given); the Bridge does, for the processes it starts (_seed). Whether it wrote one."""
        every = INDEX_SECONDS if every is None else every
        with self.lock:
            self.keeps_index = True
            now = time.monotonic()
            if (not self.journaled or self.journal is None or self.written is None or self.version == self.saved
                    or now - self.saved_at < every):
                return False
            # The fields as of self.journal, plus this process's writes not yet read back: those are in
            # the journal after it, read again by whoever starts from this.
            saved = {"saved_at": time.time(), "journal": list(self.journal),
                     "indexed": sorted(self.indexed_fields),
                     "entries": {name: [self.inodes[name], fields] for name, fields in self.fields.items()
                                 if name in self.inodes}}
            version = self.version
            self.saved_at, self.index_at = now, saved["saved_at"]
        text = json.dumps(saved, ensure_ascii=False, separators=(",", ":"))
        atomic_write_bytes(self.directory / INDEX, text.encode("utf-8"), prefix=INDEX + ".", notify=False)
        with self.lock:
            self.saved = max(self.saved, version)
        return True

    def _list(self):
        """Name -> inode number of each record file (_record_name), without a stat per file."""
        def scan():
            with os.scandir(self.directory) as entries:
                return {e.name: e.inode() for e in entries if _record_name(e.name)}
        try:
            with storage_watch.watched("列目录 " + self.directory.name):
                return file_cache.retry_transient(scan)
        except OSError:
            return {}

    def _journal_end(self):
        """(inode, size) of the journal, taken before a listing: what is noted after it is read next."""
        if not self.journaled:
            return None
        try:
            with storage_watch.watched(f"查文件 {self.directory.name}/{JOURNAL}"):
                stat = os.stat(self.directory / JOURNAL)
        except OSError:
            return None
        return stat.st_ino, stat.st_size

    def _from_journal(self, now, position, written, listed_at):
        """(names, position, swept): the records written since ``position`` (where the journal was read up to), from the
        journal's new lines and this process's own writes (``written``), where it is read up to now, and, once
        LIST_SECONDS passed, the ``saved_at`` of the newer .index whose changes (_swept) are among the names (None
        before). None when the directory must be listed instead: no journal (yet), LIST_SECONDS passed and no newer
        .index of this journal to take, or the journal was replaced or cut. Reads the disk: never under ``lock``."""
        if position is None or written is None:
            return None
        # Before the journal is read: a note appended meanwhile is either among these or in the lines read.
        unwritten = _notes.unwritten(self.directory)
        inode, offset = position
        swept = None
        if now - listed_at > LIST_SECONDS:
            swept = self._swept(inode)
            # One that took .index and keeps none lists only once no newer one came for longer than the Bridge takes to
            # list and save one (an idle Bridge saves one after each listing alone); one that never took one, as before.
            borrowed = not self.keeps_index and self.index_at > 0
            if swept is None and (not borrowed or now - listed_at > LIST_SECONDS + INDEX_SECONDS):
                return None
        path = self.directory / JOURNAL
        try:
            with storage_watch.watched(f"查文件 {self.directory.name}/{JOURNAL}"):
                stat = file_cache.retry_transient(lambda: os.stat(path))
            if stat.st_ino != inode or stat.st_size < offset:
                return None
            data = b""
            if stat.st_size > offset:
                def read_tail():
                    with open(path, "rb") as handle:
                        if os.fstat(handle.fileno()).st_ino != inode:  # Replaced since the stat.
                            return None
                        handle.seek(offset)
                        return handle.read(stat.st_size - offset)
                with storage_watch.watched(f"读文件 {self.directory.name}/{JOURNAL}"):
                    data = file_cache.retry_transient(read_tail)
                if data is None:
                    return None
        except OSError:
            return None
        end = data.rfind(b"\n") + 1  # A line still being appended is read next time, whole.
        lines = data[:end].decode("utf-8", "replace").splitlines()
        if RELIST in lines:  # A writer's note failed before this line: what it missed is found by a listing.
            return None
        names = {name for name in lines if _record_name(name)} | written | unwritten
        if swept is None:
            return names, (inode, offset + end), None
        return names | swept[0], (inode, offset + end), swept[1]

    def _swept(self, inode):
        """(names, saved_at) from a .index newer than the one this store took last, of the journal ``inode``: the records
        whose inode there differs from the one known here, or that it has and this store does not know, or that this
        store knows and it has not; read again by name, they bring this store as far as the listing behind that .index.
        None when there is none newer, or this process keeps .index itself: then it lists the folder. A task runner
        listed jobs/ every LIST_SECONDS, at its first query that late: with 14,000 records on NFS, 7-28 s holding the
        folder's lock (2026-12-12); a newer .index from the Bridge, which lists every LIST_SECONDS, is 3.5 MB, ~40 ms."""
        with self._held():
            if self.keeps_index:
                return None
            taken, read = self.index_at, self.index_file
        try:
            with storage_watch.watched(f"查文件 {self.directory.name}/{INDEX}"):
                stat = os.stat(self.directory / INDEX)
            if (stat.st_ino, stat.st_mtime_ns) == read:  # The one read last: a stat, not 3.5 MB, each query meanwhile.
                return None
            saved, self.index_file = self._index_file()
            saved_at = float(saved["saved_at"])
            if saved_at <= taken or int(saved["journal"][0]) != inode:
                return None
            entries = {name: int(entry[0]) for name, entry in saved["entries"].items() if _record_name(name)}
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            return None
        with self._held():
            names = {name for name, ino in entries.items() if self.inodes.get(name) != ino}
            names.update(name for name in self.fields if name not in entries)
            names.update(name for name in self.invalid if name not in entries)
        return names, saved_at

    def _index_file(self):
        """(what .index holds, (inode, mtime_ns) of the file read)."""
        with storage_watch.watched(f"读文件 {self.directory.name}/{INDEX}"):
            with open(self.directory / INDEX, "rb") as handle:
                stat = os.fstat(handle.fileno())
                return json.loads(handle.read()), (stat.st_ino, stat.st_mtime_ns)

    def _reread(self, names):
        """Re-read only ``names`` (written since they were read); the rest stays."""
        if names:
            self._fetch([self.directory / name for name in names], again=True, always=True)

    def _fetch(self, paths, *, again=False, made=(), always=False, settle=None):
        """Read ``paths`` without ``lock`` (_observe) and put what was read in under it (_merge) with ``made`` (what a
        listing found gone), then ``settle()`` in the same hold; the index is redone when ``always`` or a record's
        fields changed. A file another thread read at about the same time with another result is read once more,
        so that the later read stays: ROUNDS times at most, then the next look reads it (_doubt) and ``settle`` is left
        undone, so the catch-up counts as not done (the journal is not taken as read past it). The index moves with the
        records whose fields changed alone (``_reindex``)."""
        with self._held():
            self.flying += 1
        try:
            seen = list(made)
            for left in reversed(range(ROUNDS)):
                seen += self._observe(paths, again)
                with self.lock:  # What was read goes in: not given up for a ``bounded`` wait.
                    moved, doubts = self._merge(seen)
                    if not doubts or not left:
                        for name in doubts:
                            self._doubt(name)
                        if settle is not None and not doubts:  # Unsettled: the next catch-up reads the same again.
                            settle()
                        if always or moved:
                            self._reindex(moved)
                        return
                    if moved:
                        self._reindex(moved)
                paths, again, seen = [self.directory / name for name in doubts], True, []
        finally:
            with self.lock:
                self.flying -= 1

    def _observe(self, paths, again=False):
        """What each of ``paths`` holds now, read without ``lock``: (name, first, last, fingerprint, record, there),
        ``first`` and ``last`` marks taken before and after the read, which place it among other threads' reads and
        this process's writes. ``again``: a reread of what was written, where a file that is not there is gone;
        otherwise one that cannot be read is invalid, as a scan takes it."""
        paths = list(paths)
        if len(paths) > SCAN_THREADS:
            with ThreadPoolExecutor(SCAN_THREADS, thread_name_prefix='store-scan') as pool:
                return list(pool.map(lambda path: self._sample(path, again), paths))
        return [self._sample(path, again) for path in paths]

    def _sample(self, path, again):
        first = next(self.marks)
        if again:
            if path.suffix != '.json':
                return path.name, first, next(self.marks), None, None, False
            if not self._there(path):
                # Guard against a brief ByteFuse rename window for a previously known record.
                if path.name in self.records:
                    time.sleep(file_cache.TRANSIENT_PAUSES[0])
                    if self._there(path):
                        name, fingerprint, record = self._read(path)
                        return name, first, next(self.marks), fingerprint, record, True
                return path.name, first, next(self.marks), None, None, False
        name, fingerprint, record = self._read(path)
        return name, first, next(self.marks), fingerprint, record, True

    @staticmethod
    def _there(path):
        """``path.exists()``, watched (core/storage_watch.py): a stat on NFS can hang as an open does."""
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            return path.exists()

    def _merge(self, seen):
        """Put ``seen`` (_observe) in, under ``lock``: (``moved``, the names to read again). A
        read begun after the one an entry comes from replaces it; one that ended before that one began is dropped (the
        file was read later); one at about the same time that found the file otherwise is read again. A write of this
        process counts as read back once a read begun after it is in (``written``). ``moved``: name -> its INDEXED fields
        before (None: not known) of each record whose fields changed, for ``_reindex``."""
        if not seen:
            return {}, []
        fingerprints, records, entries = self._fingerprints, self._records, self._entries
        moved, doubts = {}, []
        for name, first, last, fingerprint, record, there in seen:
            was = self.seen.get(name)
            if was is not None and first <= was[1]:  # Not begun after the read the entry comes from.
                held = name in fingerprints or name in self.fields or name in self.invalid
                if last >= was[0] and (there, fingerprint) != (held, fingerprints.get(name)):
                    doubts.append(name)
                continue
            if name in self.ahead and not self._disk_wins(name, there, record, records):
                if there and fingerprint is not None:  # The file as it was: its next change is read again.
                    fingerprints[name] = fingerprint
                    self.inodes[name] = fingerprint[0]
                    kept = records.get(name)
                    if kept is not None:
                        entries[name] = (fingerprint, kept)
                continue
            self.ahead.pop(name, None)
            self.seen[name] = (first, last)
            self.seeded_missing.discard(name)
            before, old = self.fields.get(name), records.get(name)
            if there and fingerprint is not None:
                fingerprints[name] = fingerprint
                self.inodes[name] = fingerprint[0]
            else:
                fingerprints.pop(name, None)
                self.inodes.pop(name, None)
            if not there:
                records.pop(name, None)
                entries.pop(name, None)
                self.fields.pop(name, None)
                self.invalid.discard(name)
                self._update_active(name, None)
            elif record is None:
                records.pop(name, None)
                entries.pop(name, None)
                self.fields.pop(name, None)
                self.invalid.add(name)
                self._update_active(name, None)
            else:
                records[name] = record
                if fingerprint is not None:
                    entries[name] = (fingerprint, record)
                else:
                    entries.pop(name, None)
                self.fields[name] = _fields_of(record)
                self.invalid.discard(name)
                self._update_active(name, record)
            if self.fields.get(name) != before:
                moved.setdefault(name, before)  # The first ``before``: the index holds it until _reindex.
            if records.get(name) is not old:
                self._touch(name, there)
        if not self.seeded_missing and self.indexed_fields != frozenset(INDEXED):
            self.indexed_fields = frozenset(INDEXED)
            self.version += 1
        if self.written:
            for name in [name for name, mark in self.written.items() if self.seen.get(name, (0, 0))[0] > mark]:
                del self.written[name]
        return moved, doubts

    def _touch(self, name, there=True):
        """``name``'s record in memory changed (``stamp``); one gone is forgotten, its count of the selection says it.
        The caller holds ``lock``."""
        self.changes += 1
        if there:
            self.touched[name] = self.changes
        else:
            self.touched.pop(name, None)

    # The 本机实时通道 (core/live_channel.py, app/turns/live.py): records put in as written, and the disk followed behind ----------

    def apply(self, name, data, *, rev=None, mono=None, origin="live"):
        """Record ``name`` as just written on the disk (its bytes, or the record), put in without a read of the disk:
        another process's write the 本机实时通道 brought (``origin`` "live": the listeners hear of it, as of this
        process's own writes) or this process's own ("local", the Bridge's: note_change told them). Not when it is older
        than what is here: by its ``revision`` (``rev``, else the record's), else by ``mono`` (core/live_channel.py: taken
        under the writer's record lock). Before the first catch-up it waits for it (EARLY_MAX at most). Whether it went in."""
        if not _record_name(name):
            return False
        record = data
        if not isinstance(record, dict):
            try:
                record = json.loads(data)
            except (ValueError, TypeError):
                return False
            if not isinstance(record, dict):
                return False
        if rev is None and _whole(record.get("revision")):
            rev = record["revision"]
        with self.lock:  # Held for no read of the disk.
            if not self.known:
                if len(self.early) < EARLY_MAX:
                    self.early.append((name, record, rev, mono))
                return False
            taken = self._put(name, record, rev, mono)
        if taken and origin == "live":
            notify(self.directory.name, name)
        return taken

    def _put(self, name, record, rev, mono):
        """``record`` in as ``name``'s, unless it is older than the one here (``apply``); the caller holds ``lock``."""
        held = self.ahead.get(name)
        current = self.records.get(name)
        here = held[0] if held is not None else (current.get("revision") if current is not None else None)
        if _whole(rev) and _whole(here):
            newer = rev > here or (rev == here and (held is None or mono is None or held[1] is None or mono > held[1]))
        elif rev is None and held is not None and mono is not None and held[1] is not None:
            newer = mono > held[1]
        else:
            newer = True
        if not newer:
            self.stale += 1
            return False
        mark = next(self.marks)  # A read begun before it is older: _merge drops it, or reads the file again.
        self._records[name] = record
        fp = self._fingerprints.get(name)
        if fp is not None:
            self._entries[name] = (fp, record)
        else:
            self._entries.pop(name, None)
        before, after = self.fields.get(name), _fields_of(record)
        self.fields[name] = after
        self.invalid.discard(name)
        self.seeded_missing.discard(name)
        self._update_active(name, record)
        if not self.seeded_missing and self.indexed_fields != frozenset(INDEXED):
            self.indexed_fields = frozenset(INDEXED)
            self.version += 1
        self.seen[name] = (mark, mark)
        self.ahead[name] = (rev, mono, time.monotonic())
        self._touch(name)
        if before != after:
            self._index_one(name, before, after)
            self.version += 1
        self.applied += 1
        return True

    def _disk_wins(self, name, there, record, records):
        """Whether a read of the disk replaces what ``apply`` put in as ``name``'s: one as new by its revision; without
        one, the same record or PIN_SECONDS after (a file not there, or not readable, also only then)."""
        rev, _, at = self.ahead[name]
        if there and record is not None:
            disk = record.get("revision")
            if _whole(disk) and _whole(rev):
                return disk >= rev
            if rev is not None:
                return True
            if record == records.get(name):
                return True
        return time.monotonic() - at > PIN_SECONDS

    def _index_one(self, name, before, after):
        """The index with ``name``'s INDEXED fields moved from ``before`` to ``after`` (None: not known), not redone for
        every record: the channel brings a running task's record every few seconds. The caller holds ``lock``."""
        for field, value in (before or {}).items():
            if field in CARRIED:
                continue
            names = self.index.get((field, value))
            if names is not None:
                names.discard(name)
                if not names:
                    del self.index[(field, value)]
        for field, value in (after or {}).items():
            if field not in CARRIED:
                self.index.setdefault((field, value), set()).add(name)

    def follow(self, every=FOLLOW_SECONDS):
        """From now on queries read no disk once the first catch-up is over, and a thread of its own catches up every
        ``every`` seconds (or at once, ``kick``): the Bridge with the 本机实时通道 on (app/turns/live.py). A catch-up stuck on the
        disk holds up that thread only."""
        with self.lock:
            if self.following:
                return
            self.following, self.follow_every = True, every
            self.follow_thread = thread = threading.Thread(target=self._follow, daemon=True,
                                                           name=f"store-follow-{self.directory.name}")
        self.kick.set()  # Its first catch-up at once.
        thread.start()

    def unfollow(self):
        """Back to catching up in the queries, as without the channel; the follow thread ends after its catch-up."""
        with self.lock:
            self.following = False
            thread, self.follow_thread = self.follow_thread, None
        self.kick.set()
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1)  # Not longer: one stuck on the disk ends when the disk answers.

    def _follow(self):
        while True:
            self.kick.wait(self.follow_every)
            self.kick.clear()
            with self.lock:
                if not self.following:
                    return
            try:
                with self._leading(wait=True):
                    self.busy_since = time.monotonic()
                    try:
                        self._check(self.busy_since)
                    finally:
                        self.busy_since, self.caught_up_at = None, time.monotonic()
            except Exception:  # noqa: BLE001 - the next round tries again; queries answer from memory meanwhile
                pass

    def follow_state(self) -> dict:
        """What the diagnostics say of a following store: how long its catch-up has been under way (0 when none is),
        since its last one ended, and the records ``apply`` put in or found older."""
        now = time.monotonic()
        with self.lock:
            busy = self.busy_since
            return {"following": self.following, "busy": 0.0 if busy is None else now - busy,
                    "since": now - self.caught_up_at if self.caught_up_at else None,
                    "applied": self.applied, "stale": self.stale, "ahead": len(self.ahead)}

    def _doubt(self, name):
        """Read ``name`` again at the next look: reads of it at about the same time disagreed ROUNDS times over."""
        if self.written is not None:
            self.written[name] = next(self.marks)
        self.signature = object()

    def _read(self, path):
        """(name, fingerprint, record) of one file; the record this store has when the file is unchanged,
        None when it cannot be read or is not an object. Reads only: the scans run it in parallel."""
        entry = self._entries.get(path.name)
        known = entry is not None or path.name in self._records
        try:
            with storage_watch.watched("查文件 " + storage_watch.named(path)):
                st = file_cache.retry_transient(path.stat, retry_enoent=known)
        except OSError:
            return path.name, None, None
        fingerprint = (st.st_ino, st.st_mtime_ns, st.st_size)
        if entry is not None and entry[0] == fingerprint:  # A failed read is tried again.
            return path.name, fingerprint, entry[1]
        try:
            with storage_watch.watched("读记录 " + storage_watch.named(path)):
                text = file_cache.retry_transient(path.read_text, retry_enoent=True)
                value = json.loads(text)
        except (OSError, ValueError):
            return path.name, fingerprint, None
        return path.name, fingerprint, value if isinstance(value, dict) else None

    def _reindex(self, moved):
        """The index brought up to the fields of the records in ``moved`` (_merge's), only those: rebuilt whole it took
        20 ms for 12000 job records, under ``lock``, on every catch-up that read one. It stays what ``_built`` makes of
        ``fields``. A new ``version`` (save_index) either way. The caller holds ``lock``."""
        for name, before in moved.items():
            self._index_one(name, before, self.fields.get(name))
        self.version += 1
        self.refused = {seen for seen in self.refused if self.fingerprints.get(seen[0]) == seen[1]}

    @staticmethod
    def _narrows(narrow, fields):
        try:
            return bool(narrow(fields))
        except Exception:  # noqa: BLE001 - a test that cannot tell leaves the record to ``where``, as without it
            return True

    def _accepts(self, where, name, record, log):
        try:
            return where(record)
        except Exception as exc:  # noqa: BLE001 - a malformed record is skipped, never the whole query
            with self.lock:
                seen = (name, self.fingerprints.get(name))
                if log is None or seen in self.refused:
                    return False
                self.refused.add(seen)
            log(f"record {self.directory.name}/{name} skipped: {type(exc).__name__}")
            return False


_stores = {}
_guard = threading.Lock()


def _built(fields):
    """The whole index of ``fields`` (name -> INDEXED and CARRIED fields): (field, value) -> names, CARRIED left out."""
    index = {}
    for name, each in fields.items():
        for field, value in each.items():
            if field not in CARRIED:
                index.setdefault((field, value), set()).add(name)
    return index


def _whole(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _fields_of(record):
    """A record's INDEXED and CARRIED fields, as the store keeps them."""
    return {field: record[field] for field in INDEXED + CARRIED if isinstance(record.get(field), (str, int))}


def save_indexes(state_dir):
    """.index of each record directory this process has looked at (JsonDirectoryStore.save_index): the
    Bridge's, for the task runners it starts."""
    for name in sorted(JOURNALED):
        with _guard:
            store = _stores.get(str((Path(state_dir) / name).absolute()))
        if store is not None:
            store.save_index()


def directory_store(path):
    key = str(Path(path).absolute())
    with _guard:
        if key not in _stores:
            _stores[key] = JsonDirectoryStore(path)
        return _stores[key]


def update_question(path, change, *, expected=None):
    """The question record at ``path`` as ``change`` leaves it, under the record's lock: ``change`` gets a
    copy and returns the record to save, or None to leave it. A status moves only along
    QUESTION_TRANSITIONS. Written only when it changed, with the next revision (a record from before
    revisions stays without one): an untouched file keeps its mtime, which maintenance reads as the
    topic's last activity. The record, or None when its status is not in ``expected`` or ``change``
    left it. Never hold this lock while sending it."""
    path = Path(path)
    with resource_lock('question', path):
        before = json.loads(file_cache.retry_transient(path.read_text, retry_enoent=True))
        if expected is not None and before.get('status') not in expected:
            return None
        after = change(copy.deepcopy(before))
        if after is None:
            return None
        old, new = before.get('status', 'pending'), after.get('status', 'pending')
        if old != new and new not in QUESTION_TRANSITIONS.get(old, set()):
            raise ValueError(f'无效的问题状态转换：{old} → {new}')
        if old != new:
            _stamp_settled(before, after, new)
        if after != before:
            if 'revision' in after:
                after['revision'] = int(after['revision']) + 1
            write_json(path, after, ensure_ascii=False)
        return after


# The time a question stopped waiting, written as its status moves there unless the change wrote it itself: an answer's
# when it is submitted (an uncertain one answered later keeps it), a cancellation's or a fold's when it happens. The
# records have no other time of it (the web page's 专项报告 drew every closed question as waiting until now).
SETTLED_STAMPS = {'submitting': 'answered_at', 'answered': 'answered_at', 'cancelled': 'cancelled_at', 'superseded': 'cancelled_at',
                  'set_aside': 'answered_at'}  # 不处理: it stops waiting then (撤销 drops the stamp with the rest).


def _stamp_settled(before, after, new):
    field = SETTLED_STAMPS.get(new)
    if not field or after.get(field) != before.get(field):
        return
    if new == 'answered' and after.get(field):
        return
    after[field] = time.time()


def transition_question(path, expected=None, **changes):
    """Compare-and-set a durable intent. Never hold this lock while sending it."""
    def change(record):
        if record.get("delivery_state") == "delivered" and changes.get("delivery_state") == "awaiting_ack":
            changes["delivery_state"] = "delivered"
        record.update(changes)
        record['schema_version'] = 1
        record.setdefault('revision', 0)
        return record
    return update_question(path, change, expected=expected)


def invalidate_directory(path, name=None):
    """This process wrote ``name`` in ``path`` (None: something there). The next query rescans,
    except inside one_scan(), where it re-reads ``name`` alone. Without a name, a query also waits for another
    thread's catch-up under way, however long: it cannot read back what it does not know (JsonDirectoryStore._look)."""
    # Filesystem directory timestamps may be coarser than successive writes.
    with _guard:
        store = _stores.get(str(Path(path).absolute()))
    if store is not None:
        with store.lock:  # Held for no read of the disk: another thread's catch-up stuck on one does not hold this up.
            store.signature = object()
            store.settled = False
            mark = next(store.marks)
            if name is None or store.written is None:
                store.written, store.blind = None, mark
            else:
                store.written[name] = mark
            following = store.following
        if following:  # Its queries do not catch up: the follow thread does, now.
            store.kick.set()
