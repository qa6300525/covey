"""SQLite WAL-mode cache for JsonDirectoryStore: host-local cache storage and bounded LRU connection pool."""
from __future__ import annotations

import atexit
from collections import OrderedDict
from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
from typing import Any

import covey.core.env as cenv
from covey.core import fast_json

DB_FILENAME = ".store.sqlite3"
_MAX_CONNS = 24
_CHUNK = 400
_DB_PATH_CACHE_MAX = 256
_REAP_EVERY = 64
_POOL_LOCK = threading.Lock()
_POOL: OrderedDict[tuple[int, int, str], sqlite3.Connection] = OrderedDict()
_POOL_INOS: dict[tuple[int, int, str], int | None] = {}  # key -> inode recorded at open for periodic unlink checks
_IDLE_KEYS: set[tuple[int, int, str]] = set()
_CACHE_ROOT_CACHE: tuple[str, Path] | None = None
_DB_PATH_CACHE: OrderedDict[tuple[str, str], Path] = OrderedDict()
_RELEASE_TICKS = 0


def _safe_close(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except sqlite3.Error:
        pass


def close_all() -> None:
    global _CACHE_ROOT_CACHE, _RELEASE_TICKS
    with _POOL_LOCK:
        conns = list(_POOL.values())
        _POOL.clear()
        _POOL_INOS.clear()
        _IDLE_KEYS.clear()
        _CACHE_ROOT_CACHE = None
        _DB_PATH_CACHE.clear()
        _RELEASE_TICKS = 0
    for conn in conns:
        _safe_close(conn)


atexit.register(close_all)

_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
PRAGMA busy_timeout = 3000;
CREATE TABLE IF NOT EXISTS records (
    name TEXT PRIMARY KEY,
    inode INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    size INTEGER NOT NULL,
    payload BLOB NOT NULL
) WITHOUT ROWID;
"""


def _ensure_private_cache_dir(root: Path) -> Path:
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        st = root.stat()
        if st.st_uid != os.geteuid():
            fallback = Path(tempfile.gettempdir()) / f"covey-sqlite-cache-{os.geteuid()}-{os.getpid()}"
            fallback.mkdir(mode=0o700, parents=True, exist_ok=True)
            try:
                fallback.chmod(0o700)
            except OSError:
                pass
            return fallback
        root.chmod(0o700)
    except OSError:
        pass
    return root


def _cache_root() -> Path:
    """Host-local cache directory for SQLite acceleration files, keeping state_dir pure atomic JSON."""
    global _CACHE_ROOT_CACHE
    lock_root = str(cenv.get("COVEY_LOCK_ROOT", "") or "").strip()
    cached = _CACHE_ROOT_CACHE
    if cached is not None and cached[0] == lock_root:
        return cached[1]
    if lock_root:
        candidate = Path(lock_root)
        if candidate.is_absolute() and ".." not in candidate.parts and len(candidate.parts) >= 2:
            root = _ensure_private_cache_dir(candidate / "sqlite-cache")
            _CACHE_ROOT_CACHE = (lock_root, root)
            return root
    root = _ensure_private_cache_dir(Path(tempfile.gettempdir()) / f"covey-sqlite-cache-{os.geteuid()}")
    _CACHE_ROOT_CACHE = (lock_root, root)
    return root


def db_path(directory: Path) -> Path:
    """Host-local SQLite cache file path isolated by hash of ``directory``."""
    root = _cache_root()
    cache_key = (str(root), str(directory))
    with _POOL_LOCK:
        cached = _DB_PATH_CACHE.get(cache_key)
        if cached is not None:
            _DB_PATH_CACHE.move_to_end(cache_key)
            return cached
    try:
        resolved = Path(directory).resolve()
    except OSError:
        resolved = Path(directory).absolute()
    digest = hashlib.sha256(os.fsencode(resolved)).hexdigest()[:32]
    target = root / f"{digest}.sqlite3"
    with _POOL_LOCK:
        _DB_PATH_CACHE[cache_key] = target
        _DB_PATH_CACHE.move_to_end(cache_key)
        while len(_DB_PATH_CACHE) > _DB_PATH_CACHE_MAX:
            _DB_PATH_CACHE.popitem(last=False)
    return target


def _open_db(target_db: Path) -> sqlite3.Connection | None:
    conn: sqlite3.Connection | None = None
    try:
        target_db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        created = not target_db.exists()
        conn = sqlite3.connect(str(target_db), timeout=3.0, isolation_level=None, check_same_thread=False)
        if created:
            try:
                os.chmod(target_db, 0o600)
            except OSError:
                pass
        conn.executescript(_SCHEMA)
        return conn
    except (OSError, sqlite3.Error):
        if conn is not None:
            _safe_close(conn)
        return None


def _evict_locked(pid: int, tid: int, alive_tids: set[int], to_close: list[sqlite3.Connection], *, limit: int,
                  check_files: bool = False) -> None:
    """Reap dead-thread/old-PID (and optionally unlinked/replaced) connections and enforce ``limit``."""
    for k in list(_POOL):
        stale = k[0] != pid or k[1] not in alive_tids
        if not stale and check_files and k in _IDLE_KEYS:
            recorded_ino = _POOL_INOS.get(k)
            try:
                cur_ino = os.stat(k[2]).st_ino
                if recorded_ino is not None and cur_ino != recorded_ino:
                    stale = True
            except OSError:
                stale = True
        if stale:
            _IDLE_KEYS.discard(k)
            _POOL_INOS.pop(k, None)
            to_close.append(_POOL.pop(k))
    if len(_POOL) <= limit:
        return
    for k in list(_POOL):
        if len(_POOL) <= limit:
            break
        if k[1] == tid or k in _IDLE_KEYS:
            _IDLE_KEYS.discard(k)
            _POOL_INOS.pop(k, None)
            to_close.append(_POOL.pop(k))


@contextmanager
def _checkout(directory: Path, *, create: bool = True):
    """Borrow a SQLite connection for ``directory`` and return it to the bounded LRU pool on exit."""
    global _RELEASE_TICKS
    target_db = db_path(directory)
    path_str = str(target_db)
    pid = os.getpid()
    tid = threading.get_ident()
    key = (pid, tid, path_str)

    conn: sqlite3.Connection | None = None
    conn_ino: int | None = None
    to_close: list[sqlite3.Connection] = []
    with _POOL_LOCK:
        # Prefer own thread's cached connection, then any idle connection for the same db path.
        if key in _POOL:
            conn = _POOL.pop(key)
            conn_ino = _POOL_INOS.pop(key, None)
            _IDLE_KEYS.discard(key)
        else:
            for k in list(_IDLE_KEYS):
                if k[0] == pid and k[2] == path_str and k in _POOL:
                    conn = _POOL.pop(k)
                    conn_ino = _POOL_INOS.pop(k, None)
                    _IDLE_KEYS.discard(k)
                    break

    if conn is None:
        if not directory.is_dir():
            yield None
            return
        if not create and not target_db.exists():
            yield None
            return
        conn = _open_db(target_db)
        if conn is not None:
            try:
                conn_ino = target_db.stat().st_ino
            except OSError:
                conn_ino = None
    if conn is None:
        yield None
        return

    broken = False
    try:
        yield conn
    except sqlite3.Error:
        broken = True
        raise
    finally:
        if broken:
            _safe_close(conn)
        else:
            need_reap = False
            with _POOL_LOCK:
                prev = _POOL.pop(key, None)
                if prev is not None and prev is not conn:
                    _IDLE_KEYS.discard(key)
                    to_close.append(prev)
                _POOL[key] = conn
                _POOL_INOS[key] = conn_ino
                _POOL.move_to_end(key)
                _IDLE_KEYS.add(key)
                _RELEASE_TICKS += 1
                periodic = _RELEASE_TICKS % _REAP_EVERY == 0
                need_reap = len(_POOL) > _MAX_CONNS or periodic
            if need_reap:
                alive_tids = {t.ident for t in threading.enumerate() if t.ident is not None}
                with _POOL_LOCK:
                    _evict_locked(pid, tid, alive_tids, to_close, limit=_MAX_CONNS, check_files=periodic)
            for c in to_close:
                _safe_close(c)


def _connect(directory: Path) -> sqlite3.Connection | None:
    """Return a SQLite connection for ``directory`` while keeping ``_POOL`` bounded by ``_MAX_CONNS``."""
    if not directory.is_dir():
        return None
    target_db = db_path(directory)
    path_str = str(target_db)
    pid = os.getpid()
    tid = threading.get_ident()
    key = (pid, tid, path_str)

    to_close: list[sqlite3.Connection] = []
    with _POOL_LOCK:
        existing = _POOL.get(key)
        if existing is not None:
            if target_db.exists():
                _POOL.move_to_end(key)
                _IDLE_KEYS.discard(key)
                return existing
            _POOL.pop(key, None)
            _IDLE_KEYS.discard(key)
            to_close.append(existing)
    for c in to_close:
        _safe_close(c)
    to_close.clear()

    conn = _open_db(target_db)
    if conn is None:
        return None
    alive_tids = {t.ident for t in threading.enumerate() if t.ident is not None}
    with _POOL_LOCK:
        _evict_locked(pid, tid, alive_tids, to_close, limit=max(0, _MAX_CONNS - 1))
        prev = _POOL.pop(key, None)
        if prev is not None and prev is not conn:
            _IDLE_KEYS.discard(key)
            to_close.append(prev)
        if len(_POOL) < _MAX_CONNS:
            _POOL[key] = conn
            _POOL.move_to_end(key)
            _IDLE_KEYS.discard(key)
        # Else: all _MAX_CONNS slots are held by other live direct callers; return overflow conn unpooled
        # so live threads are never disrupted and CPython closes it on GC when the caller drops it.
    for c in to_close:
        _safe_close(c)
    return conn


def put_record(directory: Path, name: str, inode: int, mtime_ns: int, size: int, payload: bytes) -> None:
    """Write-through one atomic JSON record into the directory's host-local SQLite WAL cache."""
    try:
        with _checkout(directory) as conn:
            if conn is None:
                return
            conn.execute(
                "INSERT OR REPLACE INTO records (name, inode, mtime_ns, size, payload) VALUES (?, ?, ?, ?, ?)",
                (name, inode, mtime_ns, size, sqlite3.Binary(payload)),
            )
    except sqlite3.Error:
        return


def put_many(directory: Path, rows: list[tuple[str, int, int, int, bytes]]) -> None:
    """Batch-insert or replace multiple records in one WAL transaction."""
    if not rows:
        return
    try:
        with _checkout(directory) as conn:
            if conn is None:
                return
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.executemany(
                    "INSERT OR REPLACE INTO records (name, inode, mtime_ns, size, payload) VALUES (?, ?, ?, ?, ?)",
                    [(name, ino, mtime, sz, sqlite3.Binary(raw)) for name, ino, mtime, sz, raw in rows],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    except sqlite3.Error:
        return


def delete_many(directory: Path, names: list[str]) -> None:
    """Remove deleted record names from the SQLite WAL cache."""
    if not names:
        return
    try:
        with _checkout(directory, create=False) as conn:
            if conn is None:
                return
            for i in range(0, len(names), _CHUNK):
                batch = names[i:i + _CHUNK]
                marks = ",".join("?" for _ in batch)
                conn.execute(f"DELETE FROM records WHERE name IN ({marks})", batch)
    except sqlite3.Error:
        return


def get_many(directory: Path, wanted: dict[str, tuple[int, int, int]]) -> dict[str, dict[str, Any]]:
    """Batch-fetch and parse cached dict records whose (inode, mtime_ns, size) match ``wanted``."""
    if not wanted:
        return {}
    hits: dict[str, dict[str, Any]] = {}
    names = list(wanted)
    try:
        with _checkout(directory, create=False) as conn:
            if conn is None:
                return {}
            for i in range(0, len(names), _CHUNK):
                batch = names[i:i + _CHUNK]
                marks = ",".join("?" for _ in batch)
                cursor = conn.execute(
                    f"SELECT name, inode, mtime_ns, size, payload FROM records WHERE name IN ({marks})",
                    batch,
                )
                for name, ino, mtime, sz, payload in cursor:
                    if wanted.get(name) != (ino, mtime, sz):
                        continue
                    try:
                        parsed = fast_json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(parsed, dict):
                        hits[name] = parsed
    except sqlite3.Error:
        return hits
    return hits
