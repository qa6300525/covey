"""SQLite WAL + FTS5 trigram full-text index for butler_search: sub-millisecond turn and checkpoint lookup."""
from __future__ import annotations

import atexit
from collections import OrderedDict
import os
from pathlib import Path
import sqlite3
import threading
from typing import Any

from covey.core import fast_json
from covey.core.statuses import ENDED

DB_FILENAME = ".search-fts.sqlite3"
_MAX_CONNS = 16
_POOL_LOCK = threading.Lock()
_POOL: OrderedDict[tuple[int, int, str], sqlite3.Connection] = OrderedDict()


def _safe_close(conn: sqlite3.Connection) -> None:
    try:
        conn.close()
    except sqlite3.Error:
        pass


def close_all() -> None:
    with _POOL_LOCK:
        conns = list(_POOL.values())
        _POOL.clear()
    for conn in conns:
        _safe_close(conn)


atexit.register(close_all)

_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
PRAGMA busy_timeout = 3000;
CREATE TABLE IF NOT EXISTS turn_docs (
    doc_key TEXT PRIMARY KEY,
    chat_id TEXT NOT NULL,
    topic_id TEXT NOT NULL,
    job_id INTEGER NOT NULL,
    sig TEXT NOT NULL,
    cp_path TEXT NOT NULL,
    cp_json BLOB NOT NULL,
    lower_body TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_turn_docs_chat ON turn_docs(chat_id);
CREATE VIRTUAL TABLE IF NOT EXISTS turn_fts USING fts5(
    doc_key UNINDEXED,
    chat_id UNINDEXED,
    body,
    tokenize='trigram'
);
"""


def _connect(state_dir: Path | str) -> sqlite3.Connection | None:
    root = Path(state_dir)
    if not root.is_dir():
        return None
    db_path = root / DB_FILENAME
    path_str = str(db_path.absolute())
    pid = os.getpid()
    tid = threading.get_ident()
    key = (pid, tid, path_str)
    to_close: list[sqlite3.Connection] = []
    with _POOL_LOCK:
        conn = _POOL.get(key)
        if conn is not None:
            if db_path.exists():
                _POOL.move_to_end(key)
                return conn
            _POOL.pop(key, None)
            to_close.append(conn)
    for c in to_close:
        _safe_close(c)
    to_close = []
    conn: sqlite3.Connection | None = None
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
            for k in list(_POOL):
                if k[0] != pid or k[1] not in alive_tids:
                    to_close.append(_POOL.pop(k))
            prev = _POOL.get(key)
            if prev is not None and prev is not conn:
                to_close.append(prev)
            _POOL[key] = conn
            while len(_POOL) > _MAX_CONNS:
                _, old_conn = _POOL.popitem(last=False)
                if old_conn is not conn:
                    to_close.append(old_conn)
        for c in to_close:
            _safe_close(c)
        return conn
    except (OSError, sqlite3.Error):
        if conn is not None:
            _safe_close(conn)
        return None


def doc_key_of(record: dict[str, Any]) -> str:
    return f"{record.get('topic_id') or ''}:{record.get('job_id') or 0}"


def existing_doc_keys(state_dir: Path | str, chat_id: str) -> set[str] | None:
    """Return all doc_keys already indexed in SQLite for ``chat_id``, or None if SQLite is unavailable."""
    conn = _connect(state_dir)
    if conn is None:
        return None
    try:
        return {r[0] for r in conn.execute("SELECT doc_key FROM turn_docs WHERE chat_id = ?", (chat_id,)).fetchall()}
    except sqlite3.Error:
        return None


def indexed_checkpoint_count(state_dir: Path | str, chat_id: str) -> int | None:
    """Count indexed ended turns with a checkpoint path in SQLite for ``chat_id``, or None on error."""
    conn = _connect(state_dir)
    if conn is None:
        return None
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM turn_docs WHERE chat_id = ? AND cp_path != ''",
            (chat_id,),
        ).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return None


def _turn_sig(record: dict[str, Any]) -> str:
    ut = str(record.get("user_text") or record.get("prompt_text") or "")
    ft = str(record.get("final_text") or "")
    sm = str(record.get("status_message") or "")
    cp = str(record.get("checkpoint_path") or "")
    return f"{len(ut)}:{ut[:24]}:{len(ft)}:{ft[:24]}:{len(sm)}:{cp}"


def sync_ended_turns(
    state_dir: Path | str,
    chat_id: str,
    turns: list[dict[str, Any]],
    checkpoints_mem: dict[str, dict],
    fields_fn,
    checkpoint_fn,
    *,
    load_checkpoints: bool = False,
    shutdown=None,
) -> bool:
    """Ensure all ended turns of ``chat_id`` are indexed in SQLite WAL + FTS5; optionally hydrate ``checkpoints_mem``."""
    conn = _connect(state_dir)
    if conn is None:
        return False
    try:
        if load_checkpoints:
            cursor = conn.execute(
                "SELECT doc_key, sig, cp_path, cp_json FROM turn_docs WHERE chat_id = ?",
                (chat_id,),
            )
            existing: dict[str, str] = {}
            for dkey, sig, cp_path, cp_json in cursor:
                existing[dkey] = sig
                if cp_path and cp_path not in checkpoints_mem and cp_json:
                    try:
                        parsed = fast_json.loads(cp_json)
                        if isinstance(parsed, dict):
                            checkpoints_mem[cp_path] = parsed
                    except ValueError:
                        pass
        else:
            existing = dict(conn.execute("SELECT doc_key, sig FROM turn_docs WHERE chat_id = ?", (chat_id,)).fetchall())

        to_upsert: list[tuple[str, str, str, int, str, str, bytes, str, str]] = []
        to_replace_keys: list[str] = []
        for record in turns:
            if shutdown is not None and shutdown.is_set():
                break
            if record.get("status") not in ENDED:
                continue
            dkey = doc_key_of(record)
            sig = _turn_sig(record)
            if existing.get(dkey) == sig:
                continue
            if dkey in existing:
                to_replace_keys.append(dkey)
            cp_path = str(record.get("checkpoint_path") or "")
            cp_data = checkpoint_fn(record) if cp_path else {}
            cp_bytes = fast_json.dumps_bytes(cp_data) if cp_path else b""
            extracted = fields_fn(record)
            all_text = "\n".join(text for _, text, _ in extracted)
            to_upsert.append((
                dkey,
                chat_id,
                str(record.get("topic_id") or ""),
                int(record.get("job_id") or 0) if str(record.get("job_id") or "").isdigit() or isinstance(record.get("job_id"), int) else 0,
                sig,
                cp_path,
                cp_bytes,
                all_text.lower(),
                all_text,
            ))
        if to_upsert:
            conn.execute("BEGIN IMMEDIATE")
            try:
                for dkey in to_replace_keys:
                    conn.execute("DELETE FROM turn_fts WHERE doc_key = ?", (dkey,))
                conn.executemany(
                    "INSERT OR REPLACE INTO turn_docs (doc_key, chat_id, topic_id, job_id, sig, cp_path, cp_json, lower_body) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    [(dk, cid, tid, jid, s, cpp, sqlite3.Binary(cpb), lb) for dk, cid, tid, jid, s, cpp, cpb, lb, _ in to_upsert],
                )
                conn.executemany(
                    "INSERT INTO turn_fts (doc_key, chat_id, body) VALUES (?, ?, ?)",
                    [(dk, cid, lb) for dk, cid, _, _, _, _, _, lb, _ in to_upsert],
                )
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        return True
    except sqlite3.Error:
        return False


def _clue_probe(clue, token_prefix_len: int = 8) -> str:
    """Return a mandatory substring that every valid full or partial match of ``clue`` contains."""
    if clue.kind == "token":
        return clue.needle[:token_prefix_len]
    if clue.kind == "path":
        return clue.tail if clue.tail else clue.needle
    return clue.needle


def query_candidate_keys(
    state_dir: Path | str,
    chat_id: str,
    turns: list[dict[str, Any]],
    clues: list[Any],
    checkpoints_mem: dict[str, dict],
    fields_fn,
    checkpoint_fn,
    *,
    token_prefix_len: int = 8,
) -> tuple[set[str] | None, dict[str, dict]]:
    """Return ``(candidate_doc_keys, hydrated_checkpoints)`` using FTS5 trigram (>=3 chars) + C instr (<3 chars), or ``(None, {})`` on fallback."""
    if not sync_ended_turns(state_dir, chat_id, turns, checkpoints_mem, fields_fn, checkpoint_fn, load_checkpoints=False):
        return None, {}
    conn = _connect(state_dir)
    if conn is None:
        return None, {}
    matched_keys: set[str] = set()
    try:
        fts_phrases: list[str] = []
        short_needles: list[str] = []
        for one in clues:
            probe = _clue_probe(one, token_prefix_len).lower()
            if not probe:
                return None, {}
            if len(probe) >= 3:
                escaped = '"' + probe.replace('"', '""') + '"'
                if escaped not in fts_phrases:
                    fts_phrases.append(escaped)
            else:
                if probe not in short_needles:
                    short_needles.append(probe)
        if fts_phrases:
            fts_expr = " OR ".join(fts_phrases)
            rows = conn.execute(
                "SELECT doc_key FROM turn_fts WHERE body MATCH ? AND chat_id = ?",
                (fts_expr, chat_id),
            ).fetchall()
            matched_keys.update(r[0] for r in rows)
        for low in short_needles:
            rows = conn.execute(
                "SELECT doc_key FROM turn_docs WHERE chat_id = ? AND instr(lower_body, ?) > 0",
                (chat_id, low),
            ).fetchall()
            matched_keys.update(r[0] for r in rows)
        hydrated: dict[str, dict] = {}
        if matched_keys:
            keys_list = list(matched_keys)
            for i in range(0, len(keys_list), 400):
                batch = keys_list[i:i + 400]
                marks = ",".join("?" for _ in batch)
                for cp_path, cp_json in conn.execute(
                    f"SELECT cp_path, cp_json FROM turn_docs WHERE doc_key IN ({marks}) AND cp_path != ''",
                    batch,
                ):
                    if cp_path not in checkpoints_mem and cp_json:
                        try:
                            parsed = fast_json.loads(cp_json)
                            if isinstance(parsed, dict):
                                hydrated[cp_path] = parsed
                        except ValueError:
                            pass
        return matched_keys, hydrated
    except sqlite3.Error:
        return None, {}
