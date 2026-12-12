"""The Bridge's copy of the small files its web page and boards look at on every pass (the page's config, project and draft
records, topic.json, history.jsonl, the folders they sit in), with the 本机实时通道 on (app/turns/live.py): those reads come from
memory, and a thread of its own (``file-cache``) looks at the disk behind them.

Only inside ``reading()`` (``scoped``), on the threads that build what the page and the boards show, and only once ``enable``d:
anywhere else, and with the channel off, every function here reads the disk as its caller did before. Only the hot readers keep
what they read (the quick look, the touch, the re-read, 手上的事: ``reading(keep=True)``); the full pass, which reads every
topic's files once a minute, takes what they kept and keeps nothing new (``keep=False``), and a task's trace and checkpoint are
never kept. A file read for the first time is read there and then (as before); from then on the thread looks at it again every
HOT_EVERY seconds while it is read (COLD_EVERY otherwise, up to WHOLE_EVERY late), reads it again only when its inode, time or
size moved (a file of a folder kept listed: when the listing's inode moved), and lets it go EVICT seconds after its last use, or
sooner, the one used longest ago first, past MAX_TOTAL bytes or MAX_ENTRIES (the web page's config never). This process's own
writes (core/state.py atomic_write_bytes) go in at once. A look stuck on the disk holds up that thread only: the pages read what
it had, and the thread holds the lock the readers take only for a step on one entry or to take the list, never to go over all of
them. Nothing is written; the disk stays the record. Standard library and core/storage_watch.py only (core/state.py imports
this)."""
from __future__ import annotations

import collections
import contextlib
import copy
import errno
import functools
import itertools
import json
import logging
import os
import threading
import time
from pathlib import Path

from covey.core import storage_watch

LOG = logging.getLogger(__name__)
ERROR_LOG_INTERVAL = 60.0  # Rate-limit background refresh and write-hook warning logs.
TRANSIENT_PAUSES = (0.01, 0.03)  # Short bounded pauses for ByteFuse atomic-rename transient errors.
_ESTALE = getattr(errno, "ESTALE", 116)


def retry_transient(read_fn, retry_enoent: bool = False, pauses: tuple[float, ...] = TRANSIENT_PAUSES):
    """Run ``read_fn()`` with short bounded retries on transient ESTALE (and ENOENT when opted in)."""
    for pause in pauses:
        try:
            return read_fn()
        except OSError as exc:
            if exc.errno == _ESTALE or (retry_enoent and exc.errno == errno.ENOENT):
                time.sleep(pause)
                continue
            raise
    return read_fn()


def _short_err(exc: Exception, limit: int = 200) -> str:
    msg = str(exc)
    return msg if len(msg) <= limit else msg[:limit - 1] + "…"

HOT_EVERY = 1.0  # A file read again within HOT_FOR seconds of its last read, and lately, is looked at this often (the quick look's).
HOT_FOR = 15.0
COLD_EVERY = 60.0  # Any other, this often.
SAME_LOOK = 0.5  # Reads closer than this are one look's (a step reads one file several times): they do not make it hot.
LIST_EVERY = 120.0  # A folder is listed again when its stamp moves, and this often whatever it says.
INPLACE_CHECK_MAX = 32  # Max kept files stat-checked per relist to detect same-inode in-place edits without stat storms.
DIR_SETTLE_SECONDS = 2.0  # A folder stamp younger than this may still absorb same-tick renames.
DIR_RECHECK_SECONDS = 15.0  # Safety periodic re-verify window for unchanged settled directories outside reading().
DIR_CACHE_MAX = 512
JSON_CACHE_MAX = 4096
JSON_CACHE_BYTES = 32 << 20
EVICT = 600.0  # Forgotten this long after its last use (a pinned one never).
TICK = 0.5  # The thread's rounds: each goes over the hot ones (``Cache.hot_keys``) for what came due.
WHOLE_EVERY = 5.0  # And this often over every entry: a file looked at every COLD_EVERY is looked at this much late at most.
MAX_BYTES = 2 << 20  # A larger file's content is not kept: it is read where it is used, when its stamp moved, as before.
MAX_TOTAL = 64 << 20  # Contents kept at most, and files and folders known at most: past either, those used longest ago go,
MAX_ENTRIES = 6000  # whole (12-02 T1190: the full pass had filled 128 MiB with 16,822 files in 28 minutes, 3.2 s a round).
RELOAD_MOST = 200  # Files of a folder that changed read again in one round at most; the rest the next.
# Not kept: a task's trace and checkpoint (the 本机实时通道's copy, core/live_book.py, has a running task's; an ended one's is
# read once and kept by the page), nor a gzipped file.
SKIPPED_FOLDERS = frozenset({"traces", "checkpoints"})

_scope = threading.local()  # ``on``: None (the disk), KEEP (the copy, and keep what is read) or PEEK (the copy, keep nothing new).
KEEP, PEEK = "keep", "peek"
_cache = None  # The Cache while enabled.
_tokens = itertools.count(1)
_dir_lock = threading.Lock()
_dir_cache: collections.OrderedDict = collections.OrderedDict()  # str(folder) -> (dir_stamp, entries_tuple, listed_at, settled)
_json_lock = threading.Lock()
_json_cache: collections.OrderedDict = collections.OrderedDict()  # str(path) -> (stamp, size_bytes, parsed_dict)
_json_bytes = 0


class _Entry:
    __slots__ = ("parent", "name", "stamp", "data", "has_data", "want_data", "names", "listed_at", "checked_at", "used_at", "gap",
                 "pinned", "write_seq")

    def __init__(self, key, now):
        self.parent, self.name = os.path.split(key)  # Its folder's key and its name there, worked out once.
        self.stamp = None  # (inode, mtime_ns, size) as last seen; None: not there; a negative inode: fallback sentinel stamp.
        self.data = None  # Its bytes, when kept (has_data).
        self.has_data = False
        self.want_data = False
        self.names = None  # Of a folder listed: {name: (stamp, is_symlink, is_dir)}, a stamp (inode, 0, 0) from the listing.
        self.listed_at = 0.0
        self.checked_at = now
        self.used_at = now
        self.gap = None  # Between its last two looks' reads; None: read once so far.
        self.pinned = False  # Never let go (the web page's config, ``read_bytes(always=True)``).
        self.write_seq = 0  # Monotonic generation bumped on local writes/relists to guard concurrent updates.

    def hot(self, now):
        return self.gap is not None and self.gap < HOT_FOR and now - self.used_at < HOT_FOR


def _written(size):
    return -next(_tokens), time.time_ns(), size


def _stamp_of(path):
    """(inode, mtime_ns, size) of ``path`` (following a link, as Path.stat does), None when there is none."""
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = retry_transient(lambda: os.stat(path))
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _stamp_retry_enoent(path):
    """Like ``_stamp_of`` but also retries transient ENOENT for a path already known to exist."""
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = retry_transient(lambda: os.stat(path), retry_enoent=True)
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def _read(path, retry_enoent: bool = False):
    def once():
        with open(path, "rb") as handle:
            return handle.read()
    with storage_watch.watched("读文件 " + storage_watch.named(path)):
        return retry_transient(once, retry_enoent=retry_enoent)


def _read_with_stamp(path, retry_enoent: bool = False):
    """Read ``path`` bytes together with the opened descriptor's (inode, mtime_ns, size) without an extra path stat."""
    def once():
        with open(path, "rb") as handle:
            st = os.fstat(handle.fileno())
            return handle.read(), (st.st_ino, st.st_mtime_ns, st.st_size)
    with storage_watch.watched("读文件 " + storage_watch.named(path)):
        return retry_transient(once, retry_enoent=retry_enoent)


def _list(path):
    """{name: (stamp, is_symlink, is_dir)} of the folder's entries; None when it cannot be listed.
    Uses directory-entry inode only (zero per-file stat RPCs on network filesystems); kept files
    are checked for same-inode in-place edits in bounded batches during ``Cache._reload``."""
    def once():
        with os.scandir(path) as entries:
            found = {}
            for entry in entries:
                try:
                    stamp = (entry.inode(), 0, 0)
                except OSError:
                    stamp = None
                try:
                    link, folder = entry.is_symlink(), entry.is_dir(follow_symlinks=False)
                except OSError:
                    link = folder = False
                found[entry.name] = (stamp, link, folder)
            return found
    try:
        with storage_watch.watched("列目录 " + storage_watch.named(path)):
            return retry_transient(once)
    except OSError:
        return None


def _same_file(one, other) -> bool:
    """Whether two stamps describe the same file state: full tuple when both carry metadata, inode when one is listing-only."""
    if one is None or other is None or one[0] != other[0]:
        return False
    if (one[1] == 0 and one[2] == 0) or (other[1] == 0 and other[2] == 0):
        return True
    return one == other


def _skipped(path) -> bool:
    text = str(path)
    return text.endswith(".gz") or os.path.basename(os.path.dirname(text)) in SKIPPED_FOLDERS


class Cache:
    """What is kept: an LRU (``entries``, the one used longest ago first), whole entries let go past MAX_TOTAL bytes or
    MAX_ENTRIES files and folders, or EVICT seconds after their last use; a file in a folder that is kept listed is told
    changed by the listing (its inode), not by a stat of its own."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.lock = threading.Lock()
        self.entries = collections.OrderedDict()  # str(path) -> _Entry, the one used longest ago first
        # The kept entries of each folder (its key -> {child key: None}, in the order they came): a relisted folder goes over its
        # own (``_reload``), not over every entry under the lock (12-09: up to 6,000 a relist, the web push's readers waiting).
        self.children: dict[str, dict[str, None]] = {}
        # Those read look after look lately (``_use``): every round goes over them, the others only every WHOLE_EVERY seconds. A
        # superset of the hot ones: an entry turns hot only in ``_use``, and a round lets go of those that cooled.
        self.hot_keys: set[str] = set()
        self.total = 0
        self.stopped = threading.Event()
        self.thread = None
        self.rounds = 0
        self.round_ms = 0
        self.evicted = 0
        self.gone = 0  # Kept files whose folder's listing no longer has them.
        self.busy_since = None
        self._error_logged_at = -ERROR_LOG_INTERVAL
        self._wrote_error_logged_at = -ERROR_LOG_INTERVAL
        self._inplace_cursor: dict[str, int] = {}

    # What the readers ask (``keep``: KEEP's, a new one is kept; PEEK's take what is kept, keep nothing new) --------------

    def _use(self, key, entry, keep):
        """Note a use of ``entry`` (a KEEP reader's: the full pass's would keep every topic's file warm); the caller holds
        ``lock``."""
        if not keep:
            return
        now = self.clock()
        if now - entry.used_at > SAME_LOOK:
            entry.gap, entry.used_at = now - entry.used_at, now
            if entry.gap < HOT_FOR:
                self.hot_keys.add(key)
        self.entries.move_to_end(key)

    def _listed(self, key):
        """(the folder's kept entry, the name's row in its listing or None) when ``key``'s folder is kept listed and ``key`` is
        not a folder there; (None, None) otherwise. The caller holds ``lock``."""
        folder = self.entries.get(os.path.dirname(key))
        if folder is None or folder.names is None:
            return None, None
        row = folder.names.get(os.path.basename(key))
        if row is not None and row[2]:
            return None, None  # A folder's inode says nothing of what is in it: its own stat.
        return folder, row

    def _add(self, key):
        entry = self.entries[key] = _Entry(key, self.clock())
        self.children.setdefault(entry.parent, {})[key] = None
        return entry

    def _pop(self, key):
        """``key``'s entry taken out of ``entries`` and the indexes, None when it has none; the caller holds ``lock``."""
        entry = self.entries.pop(key, None)
        if entry is None:
            return None
        siblings = self.children.get(entry.parent)
        if siblings is not None:
            siblings.pop(key, None)
            if not siblings:
                del self.children[entry.parent]
        self.hot_keys.discard(key)
        self._inplace_cursor.pop(key, None)
        if entry.has_data and entry.data is not None:
            self.total -= len(entry.data)
        return entry

    def stamp(self, path, keep=True):
        key = str(path)
        with self.lock:
            folder, row = self._listed(key)
            if folder is not None:
                self._use(os.path.dirname(key), folder, keep)
                return None if row is None else row[0]
            entry = self.entries.get(key)
            if entry is not None:
                self._use(key, entry, keep)
                return entry.stamp
        stamp = _stamp_of(key)
        if keep:
            with self.lock:
                entry = self.entries.get(key) or self._add(key)
                entry.stamp, entry.checked_at = stamp, self.clock()
                self._evict()
        return stamp

    def read_bytes(self, path, keep=True, pin=False):
        """The file's bytes; FileNotFoundError when it is not there (as an open says)."""
        return self.read_bytes_and_stamp(path, keep=keep, pin=pin)[0]

    def read_bytes_and_stamp(self, path, keep=True, pin=False):
        """Return ``(bytes, stamp)`` captured atomically from the same lock acquisition or opened file descriptor."""
        key = str(path)
        with self.lock:
            folder, row = self._listed(key)
            entry = self.entries.get(key)
            if entry is not None and entry.has_data and (folder is None or (row is not None and _same_file(row[0], entry.stamp))):
                self._use(key, entry, keep)
                entry.pinned = entry.pinned or pin
                if entry.data is None:
                    raise FileNotFoundError(2, "No such file or directory", key)
                return entry.data, entry.stamp
            listed = folder is not None
            if listed and row is None:  # Its folder's listing says it is not there: nothing kept, nothing read.
                raise FileNotFoundError(2, "No such file or directory", key)
            stamp = row[0] if listed else None
        if not listed:
            if not keep:
                return _read_with_stamp(key)
            stamp = _stamp_of(key)
        if stamp is None:
            data = None
        else:
            data, disk_stamp = _read_with_stamp(key, retry_enoent=True)
            stamp = disk_stamp
        if keep:
            with self.lock:
                entry = self.entries.get(key) or self._add(key)
                entry.want_data, entry.pinned = True, entry.pinned or pin
                entry.stamp, entry.checked_at = stamp, self.clock()
                self._keep(entry, data)
                self._evict()
        if data is None:
            raise FileNotFoundError(2, "No such file or directory", key)
        return data, stamp

    def listing(self, folder, keep=True):
        """{name: (stamp, is_symlink, is_dir)} of the folder's entries ({} without it)."""
        key = str(folder)
        with self.lock:
            entry = self.entries.get(key)
            if entry is not None and entry.names is not None:
                self._use(key, entry, keep)
                return entry.names
        if not keep:
            return _list(key) or {}
        stamp = _stamp_of(key)
        names = (_list(key) if stamp is not None else None) or {}
        if keep:
            with self.lock:
                entry = self.entries.get(key) or self._add(key)
                entry.stamp, entry.names, entry.listed_at = stamp, names, self.clock()
                entry.checked_at = entry.listed_at
                self._evict()
        return names

    def _keep(self, entry, data, too_large=False):
        """``data`` as ``entry``'s content (None: not there), unless it is (``too_large``) too large; the caller holds ``lock``."""
        if entry.has_data and entry.data is not None:
            self.total -= len(entry.data)
        if too_large or (data is not None and len(data) > MAX_BYTES):
            entry.data, entry.has_data = None, False
            return
        entry.data, entry.has_data = data, True
        if data is not None:
            self.total += len(data)

    def _drop(self, key, evicted=True):
        """Let ``key`` go: ``evicted`` (past a limit, or idle), else its file is gone (``_reload``: counted as ``gone``)."""
        self._pop(key)
        if evicted:
            self.evicted += 1
        else:
            self.gone += 1

    def _evict(self):
        """Let go of those used longest ago, whole, while past MAX_TOTAL or MAX_ENTRIES (a pinned one goes to the end): O(1)
        each. The caller holds ``lock``."""
        guard = len(self.entries)
        while (self.total > MAX_TOTAL or len(self.entries) > MAX_ENTRIES) and guard > 0:
            guard -= 1
            key, entry = next(iter(self.entries.items()))
            if entry.pinned:
                self.entries.move_to_end(key)
                continue
            self._drop(key)

    def drop(self, path) -> None:
        """Forget a cached file entry so the next read fetches fresh data from disk."""
        with self.lock:
            self._pop(str(path))

    # This process's writes -------------------------------------------------------------------------------------------

    def wrote(self, path, data):
        """``path`` was just written whole with ``data`` (renamed in place): update its kept entry and its folder's
        listing with real disk ``os.stat`` stamps (falling back to negative sentinel stamps when stat fails or a
        concurrent write altered the file) so subsequent refresh rounds do not trigger redundant directory rescans."""
        key, folder = str(path), os.path.dirname(str(path))
        with self.lock:
            entry = self.entries.get(key)
            parent = self.entries.get(folder)
            has_entry = entry is not None
            has_parent = parent is not None and parent.names is not None
            if not has_entry and not has_parent:
                return
            entry_seq = entry.write_seq if has_entry else None
            parent_seq = parent.write_seq if has_parent else None
        payload = bytes(data)
        file_stamp = _stamp_of(key)
        real_file = file_stamp is not None and file_stamp[2] == len(payload)
        if not real_file:
            file_stamp = _written(len(payload))
        parent_stamp = _stamp_of(folder) if has_parent else None
        real_parent = parent_stamp is not None
        now = self.clock()
        with self.lock:
            cur_entry = self.entries.get(key)
            entry_stale = False
            if cur_entry is not None:
                if has_entry and cur_entry is entry and cur_entry.write_seq != entry_seq:
                    # A newer local write updated this entry while we stated outside the lock; keep the newer one.
                    entry_stale = True
                else:
                    if real_file and cur_entry.stamp == file_stamp and (not cur_entry.has_data or cur_entry.data != payload):
                        # Same disk stamp with different bytes (e.g. coarse-mtime in-place write or racing writer):
                        # mark with a sentinel stamp so stamp comparators and the next refresh reconcile from disk.
                        file_stamp = _written(len(payload))
                        real_file = False
                    cur_entry.stamp = file_stamp
                    cur_entry.write_seq += 1
                    if real_file:
                        cur_entry.checked_at = now
                    self._keep(cur_entry, payload)
            cur_parent = self.entries.get(folder)
            if cur_parent is not None and cur_parent.names is not None and not entry_stale:
                basename = os.path.basename(key)
                prev_row = cur_parent.names.get(basename)
                if real_file and prev_row is not None and prev_row[0] == file_stamp:
                    file_stamp = _written(len(payload))
                    real_file = False
                    if cur_entry is not None and self.entries.get(key) is cur_entry:
                        cur_entry.stamp = file_stamp
                names = dict(cur_parent.names)
                names[basename] = (file_stamp, False, False)
                cur_parent.names = names
                concurrent_dir = has_parent and cur_parent is parent and cur_parent.write_seq != parent_seq
                cur_parent.write_seq += 1
                if concurrent_dir:
                    if not real_parent:
                        cur_parent.stamp = _written(0)
                elif real_parent:
                    cur_parent.stamp = parent_stamp
                    cur_parent.checked_at = now
                else:
                    cur_parent.stamp = _written(0)
            self._evict()

    # The thread behind them ------------------------------------------------------------------------------------------

    def start(self, name):
        self.thread = threading.Thread(target=self.run, daemon=True, name=name)
        self.thread.start()

    def stop(self):
        self.stopped.set()
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)

    def run(self):
        whole_at = None
        while not self.stopped.wait(TICK):
            now = self.clock()
            whole = whole_at is None or now - whole_at >= WHOLE_EVERY
            if whole:
                whole_at = now
            try:
                self.round(whole)
            except Exception as exc:  # noqa: BLE001 - the next round tries again; the readers keep what they had
                now = self.clock()
                if now - self._error_logged_at >= ERROR_LOG_INTERVAL:
                    self._error_logged_at = now
                    LOG.warning("file cache refresh failed: %s: %s", type(exc).__name__, _short_err(exc))

    def round(self, whole=True):
        """One look at each one due: a folder's stat, then its listing when it moved (and its kept files read again when theirs
        moved); a file's stat, then a read when it moved. A file of a folder kept listed is not looked at on its own.
        ``whole``: every entry is gone over for what came due; else only the hot ones (``hot_keys``), as the thread's rounds
        between two whole ones (WHOLE_EVERY) do. The lock is held to let the idle ones go and to take the list, not while it
        is gone over: with thousands kept and every core busy, going over them under it kept the page's readers waiting
        (12-09, 268 of a day's stuck web pushes were waiting for it)."""
        begun = self.clock()
        with self.lock:
            while self.entries:  # The idle ones are first.
                key, entry = next(iter(self.entries.items()))
                if entry.pinned and begun - entry.used_at > EVICT:
                    self.entries.move_to_end(key)
                    break
                if begun - entry.used_at <= EVICT:
                    break
                self._drop(key)
            hot = [(key, self.entries[key]) for key in self.hot_keys]
            rows = list(self.entries.items()) if whole else hot
        # Outside the lock: an entry read here may change or go meanwhile; ``_look`` takes only what is still in ``entries``,
        # and a change seen a round late is looked at the next one.
        due, cooled = [], [key for key, entry in hot if not entry.hot(begun)]
        for key, entry in rows:
            if entry.names is None:
                folder = self.entries.get(entry.parent)
                if folder is not None and folder.names is not None:
                    row = folder.names.get(entry.name)
                    if row is None or not row[2]:  # Its folder's listing tells of it (a folder in it is looked at itself).
                        continue
            every = HOT_EVERY if entry.hot(begun) else COLD_EVERY
            if begun - entry.checked_at >= every:
                due.append((key, entry))
        if cooled:
            with self.lock:
                now = self.clock()
                for key in cooled:
                    entry = self.entries.get(key)
                    if entry is None or not entry.hot(now):  # Not one ``_use`` made hot again meanwhile.
                        self.hot_keys.discard(key)
        self.rounds += 1
        try:
            for key, entry in due:
                if self.stopped.is_set():
                    return
                self.busy_since = self.clock()
                try:
                    self._look(key, entry)
                finally:
                    self.busy_since = None
        finally:
            self.round_ms = round((self.clock() - begun) * 1000)

    def _look(self, key, entry):
        with self.lock:
            if self.entries.get(key) is not entry:
                return
            seen_seq = entry.write_seq
        stamp = _stamp_of(key)
        with self.lock:
            if self.entries.get(key) is not entry or entry.write_seq != seen_seq:
                return
            moved = stamp != entry.stamp
            want_data, listed, listed_at = entry.want_data, entry.names is not None, entry.listed_at
        data = names = None
        read = want_data and moved and stamp is not None
        if read and stamp[2] <= MAX_BYTES:
            try:
                data, stamp = _read_with_stamp(key, retry_enoent=True)
            except OSError:
                return  # Looked at again next round; the readers keep what they had.
        relist = listed and stamp is not None and (moved or self.clock() - listed_at >= LIST_EVERY)
        if relist:
            names = _list(key)
            if names is None:
                return
        with self.lock:
            if self.entries.get(key) is not entry or entry.write_seq != seen_seq:
                return
            entry.checked_at = self.clock()
            entry.stamp = stamp
            if want_data and moved:
                if stamp is None:
                    self._keep(entry, None)
                else:  # Too large now: not kept, read where it is used.
                    self._keep(entry, data, too_large=data is None)
            if listed:
                if stamp is None:
                    entry.names, entry.listed_at = {}, entry.checked_at
                    entry.write_seq += 1
                elif names is not None:
                    entry.names, entry.listed_at = names, entry.checked_at
                    entry.write_seq += 1
                    self._reload(key, names)

    def _reload(self, folder, names):
        """After a listing of ``folder``: its kept files that changed read again (RELOAD_MOST a round), those gone let go.
        For kept files whose inode did not move, a bounded rotating slice is stat-checked to detect same-inode in-place
        writes without stat-storming large directories. The caller holds ``lock``; disk I/O runs unlocked."""
        stale, gone, same_ino = [], [], []
        for key in self.children.get(folder, ()):
            entry = self.entries[key]
            if not entry.has_data:
                continue
            row = names.get(entry.name)
            if row is None:
                gone.append(key)
            elif not _same_file(row[0], entry.stamp):
                stale.append((key, entry, entry.write_seq))
            else:
                same_ino.append((key, entry, entry.stamp, entry.write_seq))
        for key in gone:
            self._drop(key, evicted=False)
        probe = []
        if same_ino:
            cursor = self._inplace_cursor.get(folder, 0) % len(same_ino)
            batch = min(INPLACE_CHECK_MAX, len(same_ino))
            probe = [same_ino[(cursor + offset) % len(same_ino)] for offset in range(batch)]
            self._inplace_cursor[folder] = (cursor + batch) % len(same_ino)
        if not stale and not probe:
            return
        self.lock.release()
        try:
            for key, entry, kept_stamp, seen_seq in probe:
                disk_stamp = _stamp_retry_enoent(key)
                if disk_stamp is not None and disk_stamp != kept_stamp:
                    stale.append((key, entry, seen_seq))
            found = []
            for key, entry, seen_seq in stale[:RELOAD_MOST]:
                try:
                    data, disk_stamp = _read_with_stamp(key, retry_enoent=True)
                    found.append((key, entry, seen_seq, disk_stamp, data))
                except OSError:
                    continue
        finally:
            self.lock.acquire()
        for key, entry, seen_seq, stamp, data in found:
            if self.entries.get(key) is entry and entry.write_seq == seen_seq:
                entry.stamp = stamp
                self._keep(entry, data)
        self._evict()

    def state(self):
        with self.lock:
            busy, kept = self.busy_since, list(self.entries.values())
            found = {"files": len(kept), "bytes": self.total, "rounds": self.rounds,
                     "busy": 0.0 if busy is None else round(self.clock() - busy, 1),
                     "round_ms": self.round_ms, "evicted": self.evicted, "gone": self.gone}
        found["pinned"] = sum(1 for entry in kept if entry.pinned)  # Counted with the lock let go, as ``round`` goes over them.
        return found


# The switch and the scope ----------------------------------------------------------------------------------------------

def enable(name="file-cache"):
    """Start keeping the files (app/turns/live.py, with the 本机实时通道 on): the Cache, its thread started."""
    global _cache
    if _cache is None:
        cache = Cache()
        cache.start(name)
        _cache = cache
    return _cache


def disable():
    global _cache
    cache, _cache = _cache, None
    if cache is not None:
        cache.stop()


def enabled() -> bool:
    return _cache is not None


@contextlib.contextmanager
def reading(keep=True):
    """Inside, this thread's reads through this module (and core/state.py read_json) come from the copy, when enabled;
    ``keep``: what is read is kept from then on (the quick look's, the touch's, 手上的事's); not: only what is kept already is
    taken from it, the rest read from the disk as before (the full pass, which reads every topic's once a minute)."""
    before = getattr(_scope, "on", None)
    _scope.on = KEEP if keep else PEEK
    try:
        yield
    finally:
        _scope.on = before


@contextlib.contextmanager
def bypass():
    """Inside, this thread reads the disk even within ``reading()``: a write's read (core/state.py read_for_write)."""
    before = getattr(_scope, "on", None)
    _scope.on = None
    try:
        yield
    finally:
        _scope.on = before


def scoped(step, keep=True):
    """``step`` run inside ``reading(keep)``: a web sync loop's step, the 手上的事 tick."""
    @functools.wraps(step)
    def run(*args, **kwargs):
        with reading(keep):
            return step(*args, **kwargs)
    return run


def active():
    """The Cache to read from on this thread now, or None (read the disk)."""
    cache = _cache
    return cache if cache is not None and getattr(_scope, "on", None) else None


def _keeping() -> bool:
    return getattr(_scope, "on", None) == KEEP


def state():
    cache = _cache
    return None if cache is None else cache.state()


# What the readers call: the copy inside ``reading()``, the disk as before outside it --------------------------------------

def stamp(path):
    """(inode, mtime_ns, size) of the file or folder at ``path``, None when there is none."""
    cache = active()
    if cache is not None and not _skipped(path):
        return cache.stamp(path, _keeping())
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = Path(path).stat()
    except OSError:
        return None
    return stat.st_ino, stat.st_mtime_ns, stat.st_size


def read_bytes(path, *, always=False):
    """The file's bytes (FileNotFoundError when there is none). ``always``: from the copy whenever it is enabled, not only inside
    ``reading()``, and never let go: a file nothing but a setting writes (the web page's config, core/web_sync.py page_url)."""
    if always and _cache is not None:
        return _cache.read_bytes(path, keep=True, pin=True)
    cache = active()
    if cache is not None and not _skipped(path):
        return cache.read_bytes(path, _keeping())
    with storage_watch.watched("读文件 " + storage_watch.named(path)):
        return Path(path).read_bytes()


def read_text(path, *, always=False) -> str:
    """The file's text: from the copy as ``read_bytes``, else ``Path.read_text()`` as its caller read it before."""
    if (always and _cache is not None) or (active() is not None and not _skipped(path)):
        return read_bytes(path, always=always).decode("utf-8")
    return Path(path).read_text()


def _listing(folder):
    """The folder's entries as {name: (stamp, is_symlink, is_dir)}: kept inside ``reading()``, None outside it."""
    cache = active()
    return None if cache is None else cache.listing(folder, _keeping())


def dir_entries(folder, suffix: str = ".json", dots: bool = False) -> list[tuple[str, int, bool, bool]]:
    """Sorted ``(name, inode, is_symlink, is_dir)`` entries of ``folder`` ending with ``suffix``.

    Inside ``reading()`` reads from the live listing cache; outside it validates ``folder``'s own
    ``(ino, mtime_ns, size)`` with a settle window and short periodic recheck so cross-process writes
    are visible immediately while unchanged hot directories avoid repeated full ``scandir`` calls."""
    found = _listing(folder)
    if found is not None:
        return [
            (name, row[0][0] if row[0] is not None else 0, bool(row[1]), bool(row[2]))
            for name, row in sorted(found.items())
            if name.endswith(suffix) and (dots or not name.startswith("."))
        ]
    key = str(folder)
    dir_stamp = _stamp_of(key)
    if dir_stamp is None:
        with _dir_lock:
            _dir_cache.pop(key, None)
        return []
    now_mono = time.monotonic()
    with _dir_lock:
        kept = _dir_cache.get(key)
        if kept is not None and kept[0] == dir_stamp and kept[3] and (now_mono - kept[2]) < DIR_RECHECK_SECONDS:
            _dir_cache.move_to_end(key)
            all_rows = kept[1]
        else:
            all_rows = None
    if all_rows is None:
        def scan():
            rows = []
            with os.scandir(key) as entries:
                for entry in entries:
                    try:
                        ino = entry.inode()
                    except OSError:
                        ino = 0
                    try:
                        link, is_dir = entry.is_symlink(), entry.is_dir(follow_symlinks=False)
                    except OSError:
                        link = is_dir = False
                    rows.append((entry.name, ino, link, is_dir))
            rows.sort(key=lambda item: item[0])
            return tuple(rows)
        try:
            with storage_watch.watched("列目录 " + storage_watch.named(folder)):
                all_rows = retry_transient(scan)
        except OSError:
            return []
        settled = (time.time() - dir_stamp[1] / 1e9) >= DIR_SETTLE_SECONDS
        with _dir_lock:
            _dir_cache[key] = (dir_stamp, all_rows, now_mono, settled)
            _dir_cache.move_to_end(key)
            while len(_dir_cache) > DIR_CACHE_MAX:
                _dir_cache.popitem(last=False)
    return [row for row in all_rows if row[0].endswith(suffix) and (dots or not row[0].startswith("."))]


def _json_cache_put(key: str, stamp, size_bytes: int, value: dict) -> None:
    global _json_bytes
    with _json_lock:
        old = _json_cache.pop(key, None)
        if old is not None:
            _json_bytes -= old[1]
        if size_bytes <= MAX_BYTES:
            _json_cache[key] = (stamp, size_bytes, value)
            _json_bytes += size_bytes
            while (len(_json_cache) > JSON_CACHE_MAX or _json_bytes > JSON_CACHE_BYTES) and _json_cache:
                _, dropped = _json_cache.popitem(last=False)
                _json_bytes -= dropped[1]


def _json_cache_evict(key: str) -> None:
    global _json_bytes
    with _json_lock:
        old = _json_cache.pop(key, None)
        if old is not None:
            _json_bytes -= old[1]


def read_object_cached(path, copy_result: bool = True) -> dict:
    """Read a JSON object with multi-process safe ``(ino, mtime_ns, size)`` validation and parsed-dict caching.

    Returns ``{}`` when absent, unreadable, or not a JSON object. Callers that never mutate the returned dict
    may pass ``copy_result=False`` to avoid both re-parsing and deep-copying."""
    key = str(path)
    cache = active()
    if cache is not None and not _skipped(path):
        try:
            raw, stamp = cache.read_bytes_and_stamp(path, _keeping())
        except OSError:
            _json_cache_evict(key)
            return {}
        if stamp is not None:
            hit = None
            with _json_lock:
                kept = _json_cache.get(key)
                if kept is not None and kept[0] == stamp:
                    _json_cache.move_to_end(key)
                    hit = kept[2]
            if hit is not None:
                return copy.deepcopy(hit) if copy_result else hit
        try:
            parsed = json.loads(raw)
        except ValueError:
            _json_cache_evict(key)
            return {}
        if not isinstance(parsed, dict):
            _json_cache_evict(key)
            return {}
        if stamp is not None:
            _json_cache_put(key, stamp, len(raw), parsed)
        return copy.deepcopy(parsed) if copy_result else parsed

    with _json_lock:
        kept = _json_cache.get(key)
        seen_before = kept is not None
    stamp = _stamp_retry_enoent(key) if seen_before else _stamp_of(key)
    if stamp is None:
        if seen_before:
            _json_cache_evict(key)
        return {}
    if kept is not None and kept[0] == stamp:
        hit = None
        with _json_lock:
            cur = _json_cache.get(key)
            if cur is not None and cur[0] == stamp:
                _json_cache.move_to_end(key)
                hit = cur[2]
        if hit is not None:
            return copy.deepcopy(hit) if copy_result else hit
    try:
        raw, disk_stamp = _read_with_stamp(key, retry_enoent=True)
        parsed = json.loads(raw)
    except (OSError, ValueError):
        _json_cache_evict(key)
        return {}
    if not isinstance(parsed, dict):
        _json_cache_evict(key)
        return {}
    _json_cache_put(key, disk_stamp, len(raw), parsed)
    return copy.deepcopy(parsed) if copy_result else parsed


def names(folder, suffix=".json", dots=True) -> list:
    """The sorted names of the folder's entries ending in ``suffix`` ([] without it); ``dots``: with those starting with a dot, as
    Path.glob('*.json') gives them."""
    return [row[0] for row in dir_entries(folder, suffix, dots=dots)]


def paths(folder, pattern="*.json") -> list:
    """``sorted(Path(folder).glob(pattern))`` for a ``*<suffix>`` pattern: from the folder's listing inside ``reading()``."""
    if active() is None:
        return sorted(Path(folder).glob(pattern))
    if not pattern.startswith("*") or any(ch in pattern[1:] for ch in "*?["):
        return sorted(Path(folder).glob(pattern))
    return [Path(folder) / name for name in names(folder, pattern[1:])]


def stamps(folder, suffix=".json", dots=False) -> dict:
    """{name: (inode, 0, 0)} of the folder's files ending in ``suffix`` (none starting with a dot unless ``dots``),
    {} without the folder, backed by the multi-process safe directory listing cache."""
    return {name: (ino, 0, 0) for name, ino, _, _ in dir_entries(folder, suffix, dots=dots) if ino}


def is_symlink(path) -> bool:
    """Path(path).is_symlink(), from its folder's listing inside ``reading()``."""
    found = _listing(os.path.dirname(str(path)))
    if found is not None:
        row = found.get(os.path.basename(str(path)))
        return bool(row and row[1])
    return Path(path).is_symlink()


def wrote(path, data) -> None:
    """core/state.py atomic_write_bytes' hook: this process wrote ``path`` whole. Invalidates local stat/dir caches
    unconditionally and updates the live cache when enabled; never raises."""
    key = str(path)
    _json_cache_evict(key)
    with _dir_lock:
        _dir_cache.pop(os.path.dirname(key), None)
    cache = _cache
    if cache is None:
        return
    try:
        cache.wrote(path, data)
    except Exception as exc:  # noqa: BLE001 - the copy never fails a write
        now = cache.clock()
        if now - cache._wrote_error_logged_at >= ERROR_LOG_INTERVAL:
            cache._wrote_error_logged_at = now
            LOG.warning("file cache wrote hook failed for %s: %s: %s", os.path.basename(key),
                        type(exc).__name__, _short_err(exc))


def drop(path) -> None:
    """Forget ``path``'s cached copy so the next read goes straight to disk."""
    key = str(path)
    _json_cache_evict(key)
    with _dir_lock:
        _dir_cache.pop(os.path.dirname(key), None)
    cache = _cache
    if cache is not None:
        cache.drop(path)


def drop_dir(folder) -> None:
    """Forget a folder's cached directory listing."""
    with _dir_lock:
        _dir_cache.pop(str(folder), None)


def reset():
    """Tests: no copy, no scope, empty stat/dir caches."""
    global _json_bytes
    disable()
    _scope.on = None
    with _dir_lock:
        _dir_cache.clear()
    with _json_lock:
        _json_cache.clear()
        _json_bytes = 0
