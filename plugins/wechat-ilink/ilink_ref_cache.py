"""Bounded SQLite cache of recent WeChat messages for quote restoration and ``[Txx]`` topic lookup."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import sqlite3
import threading
import time

DEFAULT_MAX_ROWS = 1000
SNIPPET_MAX_CHARS = 300
_TOPIC_TAG_RE = re.compile(r"(?:\[(T\d+)\]|【(T\d+)(?:\s|】))", re.IGNORECASE)


@dataclass(frozen=True)
class CachedRef:
    """One cached inbound or outbound message reference."""

    ref_key: str
    msg_id: str
    svr_id: str
    client_id: str
    direction: str
    topic_tag: str
    snippet: str
    created_at: float


def extract_topic_tag(text: str) -> str:
    """Extract the first ``[T12]`` or ``【T12 ...】`` topic label from ``text``, or '' if absent."""
    match = _TOPIC_TAG_RE.search(str(text or ""))
    if not match:
        return ""
    raw = match.group(1) if match.group(1) else match.group(2)
    return str(raw or "").upper()


def _clip_snippet(text: str) -> str:
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= SNIPPET_MAX_CHARS:
        return cleaned
    return cleaned[: SNIPPET_MAX_CHARS - 1] + "…"


class RefCache:
    """Thread-safe bounded SQLite store (``ref_cache.sqlite``) holding up to 1000 recent messages."""

    def __init__(self, db_path: Path, max_rows: int = DEFAULT_MAX_ROWS):
        self.db_path = Path(db_path)
        self.max_rows = max(10, int(max_rows))
        self._lock = threading.RLock()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS ref_messages (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                ref_key TEXT UNIQUE NOT NULL,
                msg_id TEXT NOT NULL DEFAULT '',
                svr_id TEXT NOT NULL DEFAULT '',
                client_id TEXT NOT NULL DEFAULT '',
                direction TEXT NOT NULL DEFAULT 'in',
                topic_tag TEXT NOT NULL DEFAULT '',
                snippet TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL
            )
            """
        )
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ref_msg_id ON ref_messages(msg_id)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ref_svr_id ON ref_messages(svr_id)")
        self._conn.execute("CREATE INDEX IF NOT EXISTS idx_ref_client_id ON ref_messages(client_id)")
        self._conn.commit()
        if self.db_path.exists():
            os.chmod(self.db_path, 0o600)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def record(
        self,
        *,
        msg_id: str = "",
        svr_id: str = "",
        client_id: str = "",
        direction: str = "in",
        text: str = "",
        topic_tag: str = "",
        created_at: float | None = None,
    ) -> CachedRef | None:
        """Persist one message summary and prune oldest rows beyond ``max_rows``."""
        mid = str(msg_id or "").strip()
        sid = str(svr_id or "").strip()
        cid = str(client_id or "").strip()
        ref_key = mid or sid or cid
        if not ref_key:
            return None
        snippet = _clip_snippet(text)
        tag = str(topic_tag or "").strip().upper() or extract_topic_tag(text)
        ts = time.time() if created_at is None else float(created_at)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ref_messages (ref_key, msg_id, svr_id, client_id, direction, topic_tag, snippet, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ref_key) DO UPDATE SET
                    msg_id = CASE WHEN excluded.msg_id != '' THEN excluded.msg_id ELSE ref_messages.msg_id END,
                    svr_id = CASE WHEN excluded.svr_id != '' THEN excluded.svr_id ELSE ref_messages.svr_id END,
                    client_id = CASE WHEN excluded.client_id != '' THEN excluded.client_id ELSE ref_messages.client_id END,
                    topic_tag = CASE WHEN excluded.topic_tag != '' THEN excluded.topic_tag ELSE ref_messages.topic_tag END,
                    snippet = CASE WHEN excluded.snippet != '' THEN excluded.snippet ELSE ref_messages.snippet END,
                    created_at = excluded.created_at
                """,
                (ref_key, mid, sid, cid, direction, tag, snippet, ts),
            )
            self._conn.execute(
                """
                DELETE FROM ref_messages
                WHERE seq NOT IN (
                    SELECT seq FROM ref_messages ORDER BY seq DESC LIMIT ?
                )
                """,
                (self.max_rows,),
            )
            self._conn.commit()
        return CachedRef(
            ref_key=ref_key,
            msg_id=mid,
            svr_id=sid,
            client_id=cid,
            direction=direction,
            topic_tag=tag,
            snippet=snippet,
            created_at=ts,
        )

    def lookup(self, *candidate_ids: str) -> CachedRef | None:
        """Look up the newest cached message matching any of ``candidate_ids``."""
        cleaned = [str(item or "").strip() for item in candidate_ids if str(item or "").strip()]
        if not cleaned:
            return None
        with self._lock:
            for cid in cleaned:
                row = self._conn.execute(
                    """
                    SELECT ref_key, msg_id, svr_id, client_id, direction, topic_tag, snippet, created_at
                    FROM ref_messages
                    WHERE ref_key = ? OR msg_id = ? OR svr_id = ? OR client_id = ?
                    ORDER BY seq DESC
                    LIMIT 1
                    """,
                    (cid, cid, cid, cid),
                ).fetchone()
                if row is not None:
                    return CachedRef(
                        ref_key=row[0],
                        msg_id=row[1],
                        svr_id=row[2],
                        client_id=row[3],
                        direction=row[4],
                        topic_tag=row[5],
                        snippet=row[6],
                        created_at=float(row[7]),
                    )
        return None

    def restore_quote(self, inline_quote: str, ref_ids: tuple[str, ...]) -> tuple[str, str]:
        """Restore quote text and topic tag using inline ``ref_msg`` plus ``ref_cache.sqlite``."""
        cleaned_inline = str(inline_quote or "").strip()
        inline_tag = extract_topic_tag(cleaned_inline)
        cached = self.lookup(*ref_ids)
        if cached is None:
            return cleaned_inline, inline_tag
        topic_tag = inline_tag or cached.topic_tag
        body = (
            cached.snippet
            if cached.snippet and (not cleaned_inline or len(cached.snippet) > len(cleaned_inline))
            else cleaned_inline
        )
        if topic_tag and not extract_topic_tag(body):
            body = f"[{topic_tag}] {body}".strip()
        return body, topic_tag

    def count(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) FROM ref_messages").fetchone()
            return int(row[0]) if row else 0
