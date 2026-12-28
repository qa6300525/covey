"""Indexed JSON records with legacy-compatible reads and isolated invalid files."""
from __future__ import annotations

import atexit
import copy
import itertools
import json
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path

from covey.core import env as cenv, fast_json, sqlite_cache, timing
from covey.core.locks import resource_lock
from covey.core.statuses import QUESTION_TRANSITIONS
from covey.core.state import atomic_write_bytes

FRESH_SECONDS = 1.0  # A scan older than this is redone whatever the directory says.
# A scan reads this many files at a time. On NAS, 927 job records read one by one took 2.0-2.3 s for a
# new process (a task runner's first query) and 0.65 s eight at a time; their stats 0.2 s and 0.03 s (S35).
SCAN_THREADS = 8
# Writers note each record they write in its directory's journal (note_change, from write_private_text),
# so a store catches up from the names added since its last look instead of listing the directory:
# with ~1000 job records a changed directory's listing took about 100 ms on NFS, the new lines 1-3 ms (S45).
JOURNAL = ".journal"  # Not *.json: Path.glob('*.json') matches dot files too.
JOURNAL_MAX_BYTES = 1024 * 1024  # Rotate .journal atomically once it reaches 1 MiB.
JOURNALED = frozenset({"jobs", "questions", "held-notes"})
LIST_SECONDS = 60.0  # A full listing still runs this often: for a write the journal missed (a hand edit).
# Only a process that saves .index (the Bridge) lists for that; the others take a newer .index instead (_swept).
INDEX_SECONDS = 30.0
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
INDEX = ".index"  # JsonDirectoryStore.save_index; not *.json either.
INDEXED = ('topic_id', 'chat_id', 'job_id', 'status', 'request_id')  # The fields a query can filter on.
# Fields kept beside INDEXED (in .index too) for ``narrow``, a query's cheap test on them before any record is read;
# no index entry is made of them. An .index of a release before them has none: ``narrow`` is then told so (None).
CARRIED = (
    'updated_at',
    'created_at',
    'ended_at',
    'delivered_at',
    'harness',
    'harness_id',
    'workspace_name',
    'outbox_version',
    'outbox_state',
    'delivery_ok',
    'execution_status',
    'question_delivery_ok',
    'auto_retry_state',
    'policy_retry_state',
)
_IMMUTABLE_JSON = (str, int, float, bool, type(None))
_ORIG_DEEPCOPY = copy.deepcopy


def copy_json(value):
    """Fast structural copy for JSON-decoded records (avoids Python copy.deepcopy memo overhead on primitives)."""
    value_type = type(value)
    if value_type is dict:
        return {k: copy_json(v) for k, v in value.items()}
    if value_type is list:
        return [copy_json(v) for v in value]
    if value_type in _IMMUTABLE_JSON:
        return value
    return copy.deepcopy(value)
RECORDS_LRU_MAX = 16384  # Default in-memory full-record LRU cap (COVEY_STORE_LRU_MAX overrides); avoids thrashing on active chats.


def _default_lru_max() -> int:
    raw = str(cenv.get("COVEY_STORE_LRU_MAX", "") or "").strip()
    if raw:
        try:
            val = int(raw)
            if val > 0:
                return max(64, min(262144, val))
        except ValueError:
            pass
    return RECORDS_LRU_MAX
# A file two threads read at about the same time, with different results, is read once more, so the later read stays;
# this many times at most, then the next look reads it (JsonDirectoryStore._fetch).
ROUNDS = 3
# A catch-up under way is waited for until it is this old (one takes milliseconds from the journal, a listing of a large
# directory on NFS a few hundred); a reader that finds one older answers from the last catch-up instead (T677).
PATIENCE = 1.0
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
    web page's push, app/web_sync.py). Outside it, and on other threads, such a query waits as long as it takes."""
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


def _rotate_journal(folder: Path, name: str) -> None:
    """Atomically replace an oversized .journal with a fresh file containing ``name`` (new inode forces a safe rescan)."""
    tmp_name = ""
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=JOURNAL + ".", suffix=".tmp", dir=folder)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        try:
            os.write(fd, (name + "\n").encode())
        finally:
            os.close(fd)
        Path(tmp_name).replace(folder / JOURNAL)
    except OSError:
        if tmp_name:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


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
        rotate = False
        try:
            # Opened without O_CREAT while it is there: an O_CREAT open takes the folder's lock, which a listing of the
            # folder on this machine holds for as long as it takes (7-28 s for 14,000 job records on NFS).
            try:
                fd = os.open(folder / JOURNAL, os.O_WRONLY | os.O_APPEND)
            except FileNotFoundError:
                fd = os.open(folder / JOURNAL, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            try:
                os.write(fd, payload)
                if JOURNAL_MAX_BYTES > 0 and os.fstat(fd).st_size >= JOURNAL_MAX_BYTES:
                    rotate = True
            finally:
                os.close(fd)
            if rotate and names:
                _rotate_journal(folder, names[-1])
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
            return self.cond.wait_for(lambda: self.written >= upto, timeout)


_notes = _Notes()
os.register_at_fork(after_in_child=_notes.__init__)  # A forked child has no notes or thread: its parent appends them.
atexit.register(lambda: _notes.flush(FLUSH_SECONDS))


def note_change(folder, name):
    """A writer's note that it wrote record ``name`` in ``folder``, for the folders that keep a journal: appended by this
    process's journal thread (_Notes), not waited for; the listeners hear of it at once. If an append fails, readers
    catch up at the next listing or once this process's next note writes RELIST."""
    folder = Path(folder)
    if folder.name not in JOURNALED:
        return
    _notes.add(folder, name)
    for callback in tuple(_listeners):
        try:
            callback(folder.name, name)
        except Exception:  # noqa: BLE001 - a listener never fails a write
            pass


def flush_notes(timeout=FLUSH_SECONDS) -> bool:
    """Wait at most ``timeout`` seconds until the journal has this process's notes so far: before a handoff after which
    another process looks for those records by the journal (a task runner's done.json). Whether it has them."""
    return _notes.flush(timeout)


_ORIG_JSON_LOADS = json.loads


def is_record_name(name):
    """A record file's name: ``*.json``, not a dot file (a writer's temp file, the journal), no path."""
    return name.endswith('.json') and not name.startswith('.') and '/' not in name


_record_name = is_record_name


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
        self.checked_at = 0.0
        self.cache = ({}, {})  # (fingerprints, records), replaced whole under ``lock``: _read takes it without.
        self.max_records = _default_lru_max()
        self.fields = {}  # name -> its INDEXED fields, for every record known.
        self.inodes = {}  # name -> inode number of the file the fields came from.
        self.seen = {}  # name -> (first, last) marks of the read its entry comes from; a gone file's while needed.
        self.journaled = self.directory.name in JOURNALED
        self.journal = None  # (inode, offset) of the journal read up to; None: list instead.
        self.listed_at = 0.0
        self.seeded = False  # .index tried (_seed).
        self.index_at = 0.0  # ``saved_at`` of the .index taken last (_seed, _swept), or saved last (save_index).
        self.index_file = None  # (inode, mtime_ns) of the .index file read last: _swept reads no other one twice.
        self.index_carried = frozenset(CARRIED)  # Which CARRIED fields are guaranteed complete in self.fields.
        self._stale_carried = set()  # Record names seeded from an older .index lacking newer CARRIED fields.
        self.keeps_index = False  # This process saves .index (save_index): it lists the folder itself, never takes one.
        self.version, self.saved, self.saved_at = 0, -1, 0.0
        self.index = {}
        self.invalid = set()
        self.refused = set()  # (name, fingerprint) of the records a ``where`` raised on, already logged.
        self.written = {}  # name -> mark of this process's write of it not yet read back; None: unknown, list again.
        self.blind = 0  # The mark of the latest write while ``written`` is None.
        self.flying = 0  # Reads under way (_fetch): a gone file's marks are kept while one is.

    @property
    def records(self):
        """name -> the whole record, once read."""
        return self.cache[1]

    @property
    def fingerprints(self):
        return self.cache[0]

    def set_max_records(self, limit: int) -> None:
        """Adjust this store's in-memory full-record LRU cap and trim excess entries immediately."""
        cap = max(1, int(limit))
        with self.lock:
            self.max_records = cap
            fingerprints, records = self.cache
            if len(records) > cap:
                fingerprints, records = dict(fingerprints), dict(records)
                self._trim_records_locked(fingerprints, records)
                self.cache = (fingerprints, records)

    def _trim_records_locked(self, fingerprints: dict, records: dict) -> None:
        cap = self.max_records
        if cap is None or len(records) <= cap:
            return
        excess = len(records) - cap
        for old in list(itertools.islice(records, excess)):
            records.pop(old, None)
            fingerprints.pop(old, None)

    def carries(self, *fields) -> bool:
        """Whether ``fields`` are guaranteed present (when set on disk) in ``self.fields``."""
        self._look(time.monotonic())
        with self._held():
            return all(field in self.index_carried for field in fields)

    def indexed_fields(self, **filters):
        """[(name, dict(fields))] for records matching indexed ``filters``, using .index metadata without reading JSON files."""
        self._look(time.monotonic())
        with self._held():
            return [(name, dict(self.fields[name])) for name in sorted(self._selected(filters))]

    def query(self, where=None, *, log=None, narrow=None, columns=None, readonly=False, **filters):
        """(path, a copy of the record) per record matching the indexed ``filters`` and, when given,
        ``where(record)``. A filter's value is one value, or a set (frozenset) of them: any of those
        (status=RUNNING). ``where`` sees the cached record (it must not change it), so only the
        records it accepts are copied. A record ``where`` raises on (a field of the wrong type) is
        left out, and ``log`` gets one line for it until the file changes: one bad record must not
        stop a loop over the others. Inside one_scan() a repeated query reuses the scan. Only the
        records the filters select are read, if not read before. ``narrow(fields)``, when given, tests a record's
        INDEXED and CARRIED fields (a dict of those it has and the store knows: one from an .index before CARRIED
        has none of them) and must be true for every record ``where`` would accept; a record it is false for is not
        read at all. It must say True when a field it needs is missing. ``narrow``, ``where``, ``log`` and the copies
        run with no lock of the store held."""
        self._look(time.monotonic())
        rows, missing = self._rows(filters, narrow)
        if missing:  # Known only by their fields (from .index): read by one thread at a time.
            pre_cached = dict(rows)
            fetched = {}
            with self._leading(wait=True):
                with self._held():  # Less those another thread read while this one waited.
                    records = self.records
                    still_missing = []
                    for path in missing:
                        if path.name in records:
                            pre_cached[path.name] = records[path.name]
                        elif path.name in self.fields:
                            still_missing.append(path)
                fetched = self._fetch(still_missing)
            cached_rows, remaining = self._rows(filters, narrow)
            if remaining:
                by_name = dict(cached_rows)
                for path in remaining:
                    rec = fetched.get(path.name)
                    if rec is None:
                        rec = pre_cached.get(path.name)
                    if rec is not None:
                        by_name[path.name] = rec
                rows = [(name, by_name[name]) for name in sorted(by_name)]
            else:
                rows = cached_rows
        def detached(record):
            # Project before copying: omitted traces and nested step histories never get traversed.
            if columns is not None:
                projected = {key: record[key] for key in columns if key in record}
                if readonly:
                    return projected
                record = projected
            elif readonly:
                return record
            return copy_json(record) if copy.deepcopy is _ORIG_DEEPCOPY else copy.deepcopy(record)

        return [(self.directory / name, detached(record)) for name, record in rows
                if where is None or self._accepts(where, name, record, log)]

    def values(self, field, **filters):
        """Distinct nonempty indexed values in the filtered records, from the index alone."""
        if field not in INDEXED:
            raise ValueError('values requires an indexed field')
        self._look(time.monotonic())
        with self._held():
            return {value for name in self._selected(filters) if (value := self.fields[name].get(field))}

    def _rows(self, filters, narrow):
        """((name, the cached record) of each record ``filters`` and ``narrow`` select, in name order; the paths of those
        known only by their fields), from one look at what is in memory: its records are replaced whole, never
        changed, so ``narrow`` runs on them after the lock is let go."""
        with self._held():
            fields = {name: self.fields[name] for name in self._selected(filters)}
            records = self.records
        names = sorted(name for name, each in fields.items() if narrow is None or self._narrows(narrow, each))
        return ([(name, records[name]) for name in names if name in records],
                [self.directory / name for name in names if name not in records])

    def count(self, **filters):
        """How many records the indexed ``filters`` (as query's) select, from the fields alone: none is read or copied."""
        self._look(time.monotonic())
        with self._held():
            return len(self._selected(filters))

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

    def _selected(self, filters):
        """The names of the records whose indexed fields match ``filters``."""
        if not filters:
            return set(self.fields)
        buckets = []
        for key, value in filters.items():
            if isinstance(value, (set, frozenset)):
                if not value:
                    return set()
                parts = [b for one in value if (b := self.index.get((key, one)))]
                if not parts:
                    return set()
                buckets.append(set().union(*parts) if len(parts) > 1 else parts[0])
            else:
                bucket = self.index.get((key, value))
                if not bucket:
                    return set()
                buckets.append(bucket)
        buckets.sort(key=len)
        names = set(buckets[0])
        for bucket in buckets[1:]:
            names &= bucket
            if not names:
                break
        return names

    def _missing(self, names):
        """The paths of the records among ``names`` known only by their fields (from .index)."""
        records = self.records
        return [self.directory / name for name in names if name not in records and name in self.fields]

    def max_field(self, field):
        """The largest whole number in indexed ``field`` (one of INDEXED) over the records, 0 when none:
        from the fields alone, no record is read (the Bridge's first job number at start, repo review R4)."""
        self._look(time.monotonic())
        with self._held():
            return max((int(value) for fields in self.fields.values() if (value := fields.get(field)) is not None
                        and (isinstance(value, int) or value.isdigit())), default=0)

    def _look(self, asked):
        """Catch up for a query asked at ``asked``; inside one_scan() a fresh scan is reused. Another thread's catch-up
        under way is waited for, as before, until it is PATIENCE old; one older (stuck on the disk) is left behind:
        the query answers from the last catch-up, with this process's writes since read again by name. It waits on
        when there is nothing to answer from yet or a write it cannot name (``written`` None)."""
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
                    return
                with self._leading(wait=True):  # A write it cannot name came meanwhile: wait for the catch-up.
                    self._check(self._waited(asked))
        if checked is not None:
            checked.add(self)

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
        process's head start (app/runner.py warm_records). A query meanwhile waits for it when it has nothing else
        to answer from or needs a record it reads."""
        with self._leading(wait=True):
            self._check(time.monotonic())

    def warm(self):
        """``catch_up`` index metadata (from .index and .journal) without eagerly loading all full records into RAM.
        Cold records are loaded on demand from SQLite/disk and kept under ``self.max_records``."""
        self.catch_up()

    def _check(self, now):
        """Catch up when the directory changed or the last look is over FRESH_SECONDS old: from the
        journal's new lines when it can (_from_journal), else by listing the directory. The caller holds
        ``refreshing``, not ``lock``: the disk is read without it, and what was read goes in under it, this process's
        writes meanwhile kept to be read again (``written``)."""
        if not self.seeded:
            self._seed(now)
        try:
            stat = self.directory.stat()
            signature = (stat.st_ino, stat.st_mtime_ns)
        except FileNotFoundError:
            signature = None
        with self._held():
            if signature == self.signature and now - self.checked_at <= FRESH_SECONDS:
                return
            self.checked_at = now
            before, journal, listed_at = self.signature, self.journal, self.listed_at
            written = None if self.written is None else set(self.written)

        def settle():
            if self.signature is before:  # Not written by this process meanwhile (invalidate_directory).
                self.signature = signature
            self.known = True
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
        if gone and self.journaled:
            sqlite_cache.delete_many(self.directory, [row[0] for row in gone])

        def listed():
            self.listed_at, self.journal = now, position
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
            saved_carried = saved.get("carried")
            carried = frozenset(saved_carried) if isinstance(saved_carried, list) else frozenset()
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            return
        with self.lock:
            if self.fields or self.invalid:
                return
            self.fields = {name: fields for name, (_, fields) in entries.items()}
            self.inodes = {name: inode for name, (inode, _) in entries.items()}
            self.journal, self.listed_at, self.index_at = position, now - age, saved_at
            self.index_carried = carried
            self._stale_carried = set(entries) if not frozenset(CARRIED).issubset(carried) else set()
            self._reindex()

    def save_index(self, every=INDEX_SECONDS):
        """Write .index when something changed since the last one, at most every ``every`` seconds; the
        Bridge does, for the processes it starts (_seed). Whether it wrote one."""
        with self.lock:
            self.keeps_index = True
            now = time.monotonic()
            if (not self.journaled or self.journal is None or self.written is None or self.version == self.saved
                    or now - self.saved_at < every):
                return False
            # The fields as of self.journal, plus this process's writes not yet read back: those are in
            # the journal after it, read again by whoever starts from this.
            saved = {"saved_at": time.time(), "journal": list(self.journal),
                     "carried": sorted(self.index_carried),
                     "entries": {name: [self.inodes[name], fields] for name, fields in self.fields.items()
                                 if name in self.inodes}}
            version = self.version
            self.saved_at, self.index_at = now, saved["saved_at"]
        raw = fast_json.dumps_bytes(saved)
        atomic_write_bytes(self.directory / INDEX, raw, prefix=INDEX + ".", notify=False)
        with self.lock:
            self.saved = max(self.saved, version)
        return True

    def _list(self):
        """Name -> inode number of each record file (_record_name), without a stat per file."""
        try:
            with os.scandir(self.directory) as entries:
                return {e.name: e.inode() for e in entries if _record_name(e.name)}
        except OSError:
            return {}

    def _journal_end(self):
        """(inode, size) of the journal, taken before a listing: what is noted after it is read next."""
        if not self.journaled:
            return None
        try:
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
            stat = os.stat(path)
            if stat.st_ino != inode or stat.st_size < offset:
                return None
            data = b""
            if stat.st_size > offset:
                with open(path, "rb") as handle:
                    if os.fstat(handle.fileno()).st_ino != inode:  # Replaced since the stat.
                        return None
                    handle.seek(offset)
                    data = handle.read(stat.st_size - offset)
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
        None when there is none newer, or this process keeps .index itself: then it lists the folder."""
        with self._held():
            if self.keeps_index:
                return None
            taken, read = self.index_at, self.index_file
        try:
            stat = os.stat(self.directory / INDEX)
            if (stat.st_ino, stat.st_mtime_ns) == read:  # The one read last: a stat, not the whole file, each query meanwhile.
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
        with open(self.directory / INDEX, "rb") as handle:
            stat = os.fstat(handle.fileno())
            return fast_json.loads(handle.read()), (stat.st_ino, stat.st_mtime_ns)

    def _reread(self, names):
        """Re-read only ``names`` (written since they were read); the rest stays."""
        if names:
            self._fetch([self.directory / name for name in names], again=True, always=True)

    def _fetch(self, paths, *, again=False, made=(), always=False, settle=None):
        """Read ``paths`` without ``lock`` (_observe) and put what was read in under it (_merge) with ``made`` (what a
        listing found gone), then ``settle()`` in the same hold; the index is redone when ``always`` or a record's
        fields changed. A file another thread read at about the same time with another result is read once more,
        so that the later read stays: ROUNDS times at most, then the next look reads it (_doubt) and ``settle`` is left
        undone, so the catch-up counts as not done (the journal is not taken as read past it)."""
        with self._held():
            self.flying += 1
        fetched = {}
        try:
            seen = list(made)
            for left in reversed(range(ROUNDS)):
                observed = self._observe(paths, again)
                for name, _, _, _, record, there in observed:
                    if there and record is not None:
                        fetched[name] = record
                    elif not there or record is None:
                        fetched.pop(name, None)
                seen += observed
                with self.lock:  # What was read goes in: not given up for a ``bounded`` wait.
                    changed, doubts = self._merge(seen)
                    if not doubts or not left:
                        for name in doubts:
                            self._doubt(name)
                        if settle is not None and not doubts:  # Unsettled: the next catch-up reads the same again.
                            settle()
                        return fetched
                paths, again, seen = [self.directory / name for name in doubts], True, []
        finally:
            with self.lock:
                self.flying -= 1
        return fetched

    def _observe(self, paths, again=False):
        """What each of ``paths`` holds now, read without ``lock``: (name, first, last, fingerprint, record, there),
        ``first`` and ``last`` marks taken before and after the read, which place it among other threads' reads and
        this process's writes. ``again``: a reread of what was written, where a file that is not there is gone;
        otherwise one that cannot be read is invalid, as a scan takes it."""
        paths = list(paths)
        if not paths:
            return []
        if self.journaled and type(self)._read is _ORIG_STORE_READ and json.loads is _ORIG_JSON_LOADS:
            return self._observe_sqlite(paths, again)
        if len(paths) > SCAN_THREADS:
            with ThreadPoolExecutor(SCAN_THREADS, thread_name_prefix='store-scan') as pool:
                return list(pool.map(lambda path: self._sample(path, again), paths))
        return [self._sample(path, again) for path in paths]

    def _observe_sqlite(self, paths, again=False):
        """Batch-read journaled records via SQLite WAL + orjson, verifying (inode, mtime_ns, size) against stat()."""
        fingerprints, records = self.cache
        pending: list[tuple[Path, int, tuple[int, int, int] | None, dict | None, bool]] = []
        wanted: dict[str, tuple[int, int, int]] = {}
        gone_names: list[str] = []
        for path in paths:
            first = next(self.marks)
            if path.suffix != '.json':
                if again:
                    pending.append((path, first, None, None, False))
                else:
                    pending.append((path, first, None, None, True))
                continue
            try:
                st = path.stat()
            except OSError:
                if again:
                    gone_names.append(path.name)
                    pending.append((path, first, None, None, False))
                else:
                    pending.append((path, first, None, None, True))
                continue
            fp = (st.st_ino, st.st_mtime_ns, st.st_size)
            if fingerprints.get(path.name) == fp and path.name in records:
                pending.append((path, first, fp, records[path.name], True))
            else:
                wanted[path.name] = fp
                pending.append((path, first, fp, None, True))
        if gone_names:
            sqlite_cache.delete_many(self.directory, gone_names)
        db_hits = sqlite_cache.get_many(self.directory, wanted) if wanted else {}
        to_backfill: list[tuple[str, int, int, int, bytes]] = []
        out = []
        for path, first, fp, mem_rec, there in pending:
            if not there or fp is None:
                out.append((path.name, first, next(self.marks), None, None, there))
                continue
            if mem_rec is not None:
                out.append((path.name, first, next(self.marks), fp, mem_rec, True))
                continue
            hit = db_hits.get(path.name)
            if hit is not None:
                out.append((path.name, first, next(self.marks), fp, hit, True))
                continue
            try:
                raw = path.read_bytes()
                value = fast_json.loads(raw)
            except (OSError, ValueError):
                out.append((path.name, first, next(self.marks), fp, None, True))
                continue
            if isinstance(value, dict):
                to_backfill.append((path.name, fp[0], fp[1], fp[2], raw))
                out.append((path.name, first, next(self.marks), fp, value, True))
            else:
                out.append((path.name, first, next(self.marks), fp, None, True))
        if to_backfill:
            sqlite_cache.put_many(self.directory, to_backfill)
        return out

    def _sample(self, path, again):
        first = next(self.marks)
        if again and not (path.suffix == '.json' and path.exists()):  # What the scan's glob would find.
            return path.name, first, next(self.marks), None, None, False
        name, fingerprint, record = self._read(path)
        return name, first, next(self.marks), fingerprint, record, True

    def _merge(self, seen):
        """Put ``seen`` (_observe) in, under ``lock``: (whether a record's fields changed, the names to read again). A
        read begun after the one an entry comes from replaces it; one that ended before that one began is dropped (the
        file was read later); one at about the same time that found the file otherwise is read again. A write of this
        process counts as read back once a read begun after it is in (``written``)."""
        if not seen:
            return False, []
        fingerprints, records = self.fingerprints, self.records
        copied = False
        changed, doubts = False, []
        for name, first, last, fingerprint, record, there in seen:
            was = self.seen.get(name)
            if was is not None and first <= was[1]:  # Not begun after the read the entry comes from.
                held = name in fingerprints or name in self.fields or name in self.invalid
                if last >= was[0] and (there, fingerprint) != (held, fingerprints.get(name)):
                    doubts.append(name)
                continue
            if not copied:
                fingerprints, records = dict(fingerprints), dict(records)
                copied = True
            self.seen[name] = (first, last)
            before = self.fields.get(name)
            if there and fingerprint is not None:
                fingerprints[name] = fingerprint
                self.inodes[name] = fingerprint[0]
            else:
                fingerprints.pop(name, None)
                self.inodes.pop(name, None)
            if not there:
                records.pop(name, None)
                self.fields.pop(name, None)
                self.invalid.discard(name)
            elif record is None:
                records.pop(name, None)
                self.fields.pop(name, None)
                self.invalid.add(name)
            else:
                records.pop(name, None)
                records[name] = record
                self.fields[name] = {field: record[field] for field in INDEXED + CARRIED
                                     if isinstance(record.get(field), (str, int))}
                self.invalid.discard(name)
            after = self.fields.get(name)
            if self._stale_carried:
                self._stale_carried.discard(name)
            if after != before:
                self._update_index_entry(name, before, after)
                changed = True
        if self._stale_carried:
            self._stale_carried.intersection_update(self.fields)
        if not self._stale_carried and not frozenset(CARRIED).issubset(self.index_carried):
            self.index_carried = frozenset(CARRIED)
            changed = True
        if copied:
            self._trim_records_locked(fingerprints, records)
            self.cache = (fingerprints, records)
            if self.refused:
                self.refused = {item for item in self.refused if fingerprints.get(item[0]) == item[1]}
        if changed:
            self.version += 1
        if self.written:
            for name in [name for name, mark in self.written.items() if self.seen.get(name, (0, 0))[0] > mark]:
                del self.written[name]
        return changed, doubts

    def _update_index_entry(self, name, before, after):
        """Incrementally update ``self.index`` for a single record whose fields changed from ``before`` to ``after``."""
        if before:
            for field, value in before.items():
                if field in CARRIED:
                    continue
                bucket = self.index.get((field, value))
                if bucket is not None:
                    bucket.discard(name)
                    if not bucket:
                        del self.index[(field, value)]
        if after:
            for field, value in after.items():
                if field in CARRIED:
                    continue
                self.index.setdefault((field, value), set()).add(name)

    def _doubt(self, name):
        """Read ``name`` again at the next look: reads of it at about the same time disagreed ROUNDS times over."""
        if self.written is not None:
            self.written[name] = next(self.marks)
        self.signature = object()

    def _read(self, path):
        """(name, fingerprint, record) of one file; the record this store has when the file is unchanged,
        None when it cannot be read or is not an object. Reads only: the scans run it in parallel."""
        try:
            st = path.stat()
        except OSError:
            return path.name, None, None
        fingerprint = (st.st_ino, st.st_mtime_ns, st.st_size)
        fingerprints, records = self.cache  # One pair, as it runs without the lock.
        if fingerprints.get(path.name) == fingerprint and path.name in records:  # A failed read is tried again.
            return path.name, fingerprint, records[path.name]
        try:
            value = fast_json.loads(path.read_bytes()) if json.loads is _ORIG_JSON_LOADS else json.loads(path.read_text())
        except (OSError, ValueError):
            return path.name, fingerprint, None
        return path.name, fingerprint, value if isinstance(value, dict) else None

    def _reindex(self):
        index = {}
        for name, fields in self.fields.items():
            for field, value in fields.items():
                if field in CARRIED:
                    continue
                index.setdefault((field, value), set()).add(name)
        self.index = index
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


_ORIG_STORE_READ = JsonDirectoryStore._read
_stores = {}
_guard = threading.Lock()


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
    from covey.core.state import write_private_text
    path = Path(path)
    with resource_lock('question', path):
        before = fast_json.loads(path.read_bytes())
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
            write_private_text(path, fast_json.dumps_str(after))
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


CONFIRMED_DELIVERY_STATES = frozenset({"delivered", "queued", "running", "done"})


def transition_question(path, expected=None, **changes):
    """Compare-and-set a durable intent. Never hold this lock while sending it."""
    def change(record):
        if record.get("delivery_cancelled") is True or record.get("delivery_state") == "cancelled":
            if changes.get("delivery_state") in {"awaiting_ack", "delivered"}:
                changes["delivery_state"] = "cancelled"
        elif record.get("delivery_state") in CONFIRMED_DELIVERY_STATES:
            if changes.get("delivery_state") in {"awaiting_ack", "cancelled"}:
                changes["delivery_state"] = record["delivery_state"]
            if changes.get("delivery_cancelled") is True:
                changes.pop("delivery_cancelled", None)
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
            mark = next(store.marks)
            if name is None or store.written is None:
                store.written, store.blind = None, mark
            else:
                store.written[name] = mark
