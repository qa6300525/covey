"""SQLite WAL-mode cache for JsonDirectoryStore: single-file C-engine storage and batch reads of JSON records."""
from __future__ import annotations

import atexit
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any

from covey.core import fast_json

DB_FILENAME = ".store.sqlite3"
_MAX_CONNS = 24
_CHUNK = 400
_POOL_LOCK = threading.Lock()
_POOL: dict[tuple[int, int, str], sqlite3.Connection] = {}
_TLS = threading.local()


def _safe_close(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except sqlite3.Error:
        pass


def close_all() -> None:
    with _POOL_LOCK:
        conns = list(_POOL.values())
        _POOL.clear()
    tls_conns = getattr(_TLS, "conns", None)
    if isinstance(tls_conns, dict):
        tls_conns.clear()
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


def _connect(directory: Path) -> sqlite3.Connection | None:
    if not directory.is_dir():
        return None
    db_path = directory / DB_FILENAME
    path_str = str(db_path.absolute())
    pid = os.getpid()
    tid = threading.get_ident()
    key = (pid, tid, path_str)

    # Fast path: thread-local connection (never evicted or closed by another live thread).
    tls_conns: dict[str, tuple[int, sqlite3.Connection]] | None = getattr(_TLS, "conns", None)
    if tls_conns is None:
        tls_conns = {}
        _TLS.conns = tls_conns
    cached = tls_conns.get(path_str)
    if cached is not None:
        cached_pid, cached_conn = cached
        if cached_pid == pid and db_path.exists():
            # Verify not closed by close_all() from another thread.
            with _POOL_LOCK:
                if _POOL.get(key) is cached_conn:
                    return cached_conn
        tls_conns.pop(path_str, None)
        with _POOL_LOCK:
            if _POOL.get(key) is cached_conn:
                _POOL.pop(key, None)
        _safe_close(cached_conn)

    conn: sqlite3.Connection | None = None
    to_close: list[sqlite3.Connection] = []
    try:
        created = not db_path.exists()
        conn = sqlite3.connect(str(db_path), timeout=3.0, isolation_level=None, check_same_thread=False)
        if created:
            try:
                os.chmod(db_path, 0o600)
            except OSError:
                pass
        conn.executescript(_SCHEMA)
        alive_tids = {t.ident for t in threading.enumerate() if t.ident is not None}
        with _POOL_LOCK:
            # Only reap connections belonging to exited threads or old PIDs; never evict a live thread's connection.
            for k in list(_POOL):
                if k[0] != pid or k[1] not in alive_tids:
                    to_close.append(_POOL.pop(k))
            prev = _POOL.get(key)
            if prev is not None and prev is not conn:
                to_close.append(prev)
            _POOL[key] = conn
        tls_conns[path_str] = (pid, conn)
        for c in to_close:
            _safe_close(c)
        return conn
    except (OSError, sqlite3.Error):
        if conn is not None:
            _safe_close(conn)
        return None


def put_record(directory: Path, name: str, inode: int, mtime_ns: int, size: int, payload: bytes) -> None:
    """Write-through one atomic JSON record into the directory's SQLite WAL cache."""
    conn = _connect(directory)
    if conn is None:
        return
    try:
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
    conn = _connect(directory)
    if conn is None:
        return
    try:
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
    conn = _connect(directory)
    if conn is None:
        return
    try:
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
    db_path = directory / DB_FILENAME
    if not db_path.exists():
        return {}
    conn = _connect(directory)
    if conn is None:
        return {}
    hits: dict[str, dict[str, Any]] = {}
    names = list(wanted)
    try:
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
