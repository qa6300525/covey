"""Per-plugin 2000-line memory ring logs with dual-layer redaction and rotating ``0o600`` disk storage.

Every stderr line and host lifecycle event passes through two redaction layers (generic token/cookie/header
patterns plus exact known-secret stripping in raw, URL-encoded and Base64 forms) and explicit 4096-byte UTF-8
truncation before entering the ring buffer or disk log.

The disk log is written by one writer thread of the process, never by the thread that appends: an append comes after
each RPC of a plugin (``→ method 13ms ok``), under the ring's lock, which ``sanitize`` takes too for every reply that
plugin gives. Written there, one append the network disk held for seconds held every operation of that plugin behind it.
At most QUEUE_LINES lines (all plugins together) wait for the disk; past it a line stays in the ring only, is counted,
and the count goes to the plugin's file (and the process log) once the writer catches up. A ring makes its log folder
once (and again when the folder is gone); a write that fails is logged once a failure, its lines stay in the ring.
``flush`` waits for the lines appended before it: the plugins' stop calls it, and the process's exit waits at most
FLUSH_SECONDS. Standard library only.
"""
from __future__ import annotations

import atexit
import base64
import collections
import logging
import os
import re
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote

from covey.core import text as core_text
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

DEFAULT_MAX_LINES = 2000
MAX_LINE_BYTES = 4096
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TAIL_BYTES = 128 * 1024
MIN_SECRET_FINGERPRINT_LEN = 6
REDACTED = "[已隐藏]"
QUEUE_LINES = 4096  # Lines waiting for the disk at most, all plugins together (each at most MAX_LINE_BYTES).
FLUSH_SECONDS = 5.0  # How long the process's exit waits for the lines still waiting.
_OPEN_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC

_cond = threading.Condition()
_pending: collections.deque = collections.deque()  # (ring, entry) in the order appended, for the writer thread.
_dropping: set = set()  # Rings with lines dropped since the writer last took the queue.
_queued = 0  # Lines put in the queue by this process, and of them through the writer (written or failed): ``flush``.
_written = 0
_writer_pid = None  # The process the writer thread runs in (a forked child starts its own).

# Extends core/text.py redact() for web cookies, auth headers, sessions and verification codes.
_EXTRA_SECRET_RE = re.compile(
    r"""(?P<prefix>(?:set-cookie|cookie|authorization|x-api-key|access[_-]?token|refresh[_-]?token|"""
    r"""bot[_-]?token|web[_-]?session|session(?:[_-]?id)?|passport_web_did|frontier_ticket|"""
    r"""verify[_-]?code|pin_?code)["']?\s*[=:]\s*)"""
    r"""(?P<value>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[^\s,;]+)""",
    re.IGNORECASE,
)


def _utf8_truncate(text: str, max_bytes: int = MAX_LINE_BYTES) -> str:
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    suffix = f"…[已截断，原长 {len(raw)} B]"
    budget = max(16, max_bytes - len(suffix.encode("utf-8")))
    cut = raw[:budget].decode("utf-8", errors="ignore")
    return cut + suffix


def _build_fingerprints(values: Iterable[str]) -> tuple[str, ...]:
    variants: set[str] = set()
    for raw in values:
        if not isinstance(raw, str) or len(raw) < MIN_SECRET_FINGERPRINT_LEN:
            continue
        variants.add(raw)
        encoded_url = quote(raw, safe="")
        if len(encoded_url) >= MIN_SECRET_FINGERPRINT_LEN:
            variants.add(encoded_url)
        encoded_b64 = base64.b64encode(raw.encode("utf-8")).decode("ascii")
        if len(encoded_b64) >= MIN_SECRET_FINGERPRINT_LEN:
            variants.add(encoded_b64)
    return tuple(sorted(variants, key=len, reverse=True))


def redact_text(value: str, known_secrets: Iterable[str] = ()) -> str:
    """Apply both generic secret-pattern redaction and exact known-secret stripping."""
    text = "" if value is None else str(value)
    text = core_text.redact(text)
    text = _EXTRA_SECRET_RE.sub(lambda m: m.group("prefix") + REDACTED, text)
    for token in _build_fingerprints(known_secrets):
        if token in text:
            text = text.replace(token, REDACTED)
    return text


class PluginLogRing:
    """Bounded 2000-line in-memory ring buffer paired with a rotating ``0o600`` log file."""

    def __init__(self, plugin_id: str, log_path: Path | None = None, *,
                 max_lines: int = DEFAULT_MAX_LINES, max_file_bytes: int = MAX_FILE_BYTES):
        self.plugin_id = plugin_id
        self.log_path = Path(log_path) if log_path is not None else None
        self.max_lines = max(1, int(max_lines))
        self.max_file_bytes = max(4096, int(max_file_bytes))
        self._lock = threading.RLock()
        self._ring: collections.deque[dict[str, Any]] = collections.deque(maxlen=self.max_lines)
        self._seq = 0
        self._scoped_secrets: dict[str, tuple[str, ...]] = {}
        self._fingerprints: tuple[str, ...] = ()
        self._dropped = 0  # Lines not queued for the disk (the queue full) since the writer last took the count; under _cond.
        self._folder_made = False  # Writer thread only: the log folder was made, and whether the last write failed.
        self._failing = False

    def set_secrets(self, values: Iterable[str], scope: str = "plugin") -> None:
        """Replace the known secrets of one ``scope`` and keep the others: ``plugin`` is the plugin's own secrets,
        ``connection:<id>`` one account connection's credentials. Saving settings or one connection logging in again
        refreshes its own part without dropping the redaction of the rest."""
        kept = tuple(v for v in values if isinstance(v, str))
        with self._lock:
            self._scoped_secrets[scope] = kept
            self._fingerprints = _build_fingerprints(v for group in self._scoped_secrets.values() for v in group)

    def clear_secrets(self) -> None:
        """Drop all secret fingerprints from memory (e.g. on plugin uninstall)."""
        with self._lock:
            self._scoped_secrets = {}
            self._fingerprints = ()

    def sanitize(self, text: str, extra_secrets: Iterable[str] = ()) -> str:
        """Redact a message or error string with current known secrets plus optional extra secrets."""
        with self._lock:
            fingerprints = self._fingerprints
        cleaned = core_text.redact("" if text is None else str(text))
        cleaned = _EXTRA_SECRET_RE.sub(lambda m: m.group("prefix") + REDACTED, cleaned)
        extra = _build_fingerprints(extra_secrets) if extra_secrets else ()
        combined = fingerprints if not extra else tuple(sorted(set(fingerprints) | set(extra), key=len, reverse=True))
        for token in combined:
            if token in cleaned:
                cleaned = cleaned.replace(token, REDACTED)
        return cleaned

    def strip_known(self, text: str) -> str:
        """``text`` with only the plugin's own registered secrets hidden, none of the generic patterns: for words people wrote in a
        chat, where ``token=`` or ``Bearer`` is ordinary prose or a code span, and the patterns would eat its closing backtick."""
        with self._lock:
            fingerprints = self._fingerprints
        cleaned = "" if text is None else str(text)
        for token in fingerprints:
            if token in cleaned:
                cleaned = cleaned.replace(token, REDACTED)
        return cleaned

    def append(self, text: str, source: str = "plugin", level: str = "info") -> dict[str, Any]:
        """Redact, truncate, store in the ring buffer and queue for the rotating ``0o600`` log file (the module says when it
        is written)."""
        clean_source = source if source in ("plugin", "host") else "plugin"
        clean_level = level if level in ("info", "warn", "error") else "info"
        one_line = ("" if text is None else str(text)).replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
        sanitized = _utf8_truncate(self.sanitize(one_line), MAX_LINE_BYTES)
        now = time.time()
        with self._lock:
            self._seq += 1
            entry = {
                "seq": self._seq,
                "ts": round(now, 3),
                "source": clean_source,
                "level": clean_level,
                "text": sanitized,
            }
            self._ring.append(entry)
            if self.log_path is not None:
                _queue(self, entry)  # Under the lock: the file keeps the ring's order.
            return dict(entry)

    def _write(self, entries: list[dict[str, Any]], dropped: int) -> None:
        """On the writer thread: ``entries`` appended to the log file, then a line saying ``dropped`` were left out."""
        assert self.log_path is not None
        lines = [_disk_line(e["ts"], f"{e['source']}:{e['level']}", e["text"]) for e in entries]
        if dropped:
            lines.append(_disk_line(time.time(), "host:warn", f"写盘跟不上，这里少记了 {dropped} 行"))
            LOG.warning("plugin %s: %d log lines not written, the disk is behind", self.plugin_id, dropped)
        fd = -1
        try:
            fd = self._open()
            size = os.fstat(fd).st_size
            chunk: list[bytes] = []
            for line in lines:
                if size >= self.max_file_bytes:
                    if chunk:
                        os.write(fd, b"".join(chunk))
                        chunk = []
                    os.close(fd)
                    fd = -1
                    os.replace(self.log_path, self.log_path.with_name(self.log_path.name + ".1"))
                    fd = self._open()
                    size = 0
                chunk.append(line)
                size += len(line)
            if chunk:
                os.write(fd, b"".join(chunk))
        except OSError as exc:
            if not self._failing:
                LOG.warning("plugin %s: log file not written (%s), %d lines kept in memory only; said once until a write goes "
                            "through", self.plugin_id, type(exc).__name__, len(lines))
            self._failing = True
            return
        finally:
            if fd >= 0:
                os.close(fd)
        self._failing = False

    def _open(self) -> int:
        """The log file opened for appending, ``0o600`` (its folder made at the first open, and again once it is gone)."""
        assert self.log_path is not None
        if not self._folder_made:
            ensure_private_dir(self.log_path.parent)
            self._folder_made = True
        try:
            fd = os.open(self.log_path, _OPEN_FLAGS, 0o600)
        except FileNotFoundError:
            ensure_private_dir(self.log_path.parent)
            fd = os.open(self.log_path, _OPEN_FLAGS, 0o600)
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            os.close(fd)
            raise
        return fd

    def tail(self, *, after_seq: int = 0, limit: int = 200, source: str = "", query: str = "") -> dict[str, Any]:
        """Return bounded log entries after ``after_seq`` (capped at ``limit`` lines and 128 KiB)."""
        cap = max(1, min(int(limit), self.max_lines))
        needle = str(query or "").strip().lower()
        with self._lock:
            items = list(self._ring)
            last_seq = self._seq
        filtered: list[dict[str, Any]] = []
        for entry in items:
            if entry["seq"] <= after_seq:
                continue
            if source and entry["source"] != source:
                continue
            if needle and needle not in entry["text"].lower():
                continue
            filtered.append(dict(entry))
        if len(filtered) > cap:
            filtered = filtered[-cap:]
            truncated = True
        else:
            truncated = False

        # Enforce 128 KiB serialized response budget while keeping newest lines.
        kept: list[dict[str, Any]] = []
        used = 0
        for entry in reversed(filtered):
            cost = len(entry["text"].encode("utf-8")) + 80
            if kept and used + cost > MAX_TAIL_BYTES:
                truncated = True
                break
            kept.append(entry)
            used += cost
        kept.reverse()
        return {
            "plugin_id": self.plugin_id,
            "lines": kept,
            "last_seq": last_seq,
            "total_buffered": len(items),
            "truncated": truncated,
        }


def _disk_line(ts: float, tag: str, text: str) -> bytes:
    return f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))} [{tag}] {text}\n".encode("utf-8")


def _queue(ring: PluginLogRing, entry: dict[str, Any]) -> None:
    """``entry`` of ``ring`` handed to the writer thread (started here the first time in a process); counted as dropped when
    QUEUE_LINES are already waiting."""
    global _queued, _written, _writer_pid
    with _cond:
        if _writer_pid != os.getpid():  # The first line, or a forked child: its parent's thread and lines are not its own.
            _writer_pid = os.getpid()
            _pending.clear()
            _dropping.clear()
            _written = _queued
            threading.Thread(target=_write_loop, name="plugin-log-writer", daemon=True).start()
        if len(_pending) >= QUEUE_LINES:
            ring._dropped += 1
            _dropping.add(ring)
            return
        _pending.append((ring, entry))
        _queued += 1
        _cond.notify_all()


def _write_loop() -> None:
    """The writer thread: takes all that waits, writes each ring's lines in one open, and says how many went through."""
    global _written
    while True:
        with _cond:
            while not _pending:
                _cond.wait()
            batch = list(_pending)
            _pending.clear()
            dropped = {ring: ring._dropped for ring in _dropping}  # All after the lines taken: the queue was full.
            for ring in _dropping:
                ring._dropped = 0
            _dropping.clear()
        by_ring: dict[PluginLogRing, list[dict[str, Any]]] = {}
        for ring, entry in batch:
            by_ring.setdefault(ring, []).append(entry)
        for ring in dropped:
            by_ring.setdefault(ring, [])
        for ring, entries in by_ring.items():
            try:
                ring._write(entries, dropped.get(ring, 0))
            except Exception:  # noqa: BLE001 - one ring's fault must not end the writer of every plugin
                LOG.exception("plugin %s: writing its log failed", ring.plugin_id)
        with _cond:
            _written += len(batch)
            _cond.notify_all()


def flush(timeout: float = FLUSH_SECONDS) -> bool:
    """Wait until the lines appended in this process before the call are through the writer (written, or their write
    failed); False when ``timeout`` seconds were not enough (the disk is stuck)."""
    deadline = time.monotonic() + timeout
    with _cond:
        if _writer_pid != os.getpid():  # Nothing appended in this process (a forked child's counts are its parent's).
            return True
        target = _queued
        while _written < target:
            left = deadline - time.monotonic()
            if left <= 0:
                return False
            _cond.wait(left)
    return True


def _flush_at_exit() -> None:
    if not flush(FLUSH_SECONDS):
        with _cond:
            left = _queued - _written
        LOG.warning("plugin logs: %d lines not on disk at exit, the disk did not take them in %.0f s", left, FLUSH_SECONDS)


atexit.register(_flush_at_exit)


def read_disk_tail(log_path: Path, limit: int = 200) -> list[str]:
    """Read the last ``limit`` lines from a plugin's persisted redacted disk log."""
    cap = max(1, min(int(limit), DEFAULT_MAX_LINES))
    target = Path(log_path)
    if not target.is_file():
        return []
    ring: collections.deque[str] = collections.deque(maxlen=cap)
    try:
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                ring.append(line.rstrip("\r\n"))
    except OSError:
        return []
    return list(ring)
