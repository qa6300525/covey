"""Logs of a state directory: appending private lines, rotating a live log by size (rotate_live, keep_log) and
a bounded line log (line_log)."""

from __future__ import annotations

import contextlib
import errno
import os
import sys
import threading
import time
from pathlib import Path

from covey.core.file_lock import file_lock
from covey.core.state import PRIVATE_DIR_MODE, PRIVATE_FILE_MODE, ensure_private_dir


# bridge.log and the Manager's logs go by size alone, never at a start (repo review E3: rotated at each of
# about 14 starts a day, 4 copies held 10 hours). bridge.log grew about 2 MB a day in 2026-10: 10 files of
# 10 MiB hold weeks of it, and still 3 days at 30 MB a day.
LOG_BYTES = 10 * 1024 * 1024


LOG_KEEP = 9
HEAL_COOLDOWN_SECONDS = 300.0  # Minimum seconds between self-heal renames for one line_log path.
FULL_ERRNOS = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})

_line_log_heal_lock = threading.Lock()
_line_log_healed_at: dict[str, float] = {}


def is_storage_full(exc) -> bool:
    """Whether ``exc`` is a write refused for want of space (a quota or a full disk)."""
    return isinstance(exc, OSError) and exc.errno in FULL_ERRNOS


def storage_error_reason(exc) -> str:
    """Short OSError description without leaking full local paths."""
    if isinstance(exc, OSError):
        detail = exc.strerror or str(exc)
        return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__
    return type(exc).__name__


def rotate_stream_log(path: Path, max_bytes=LOG_BYTES, keep=LOG_KEEP) -> bool:
    """Rotate a single-process log by renaming it aside, opening a fresh inode (0600) and rebinding
    any stdout/stderr descriptor that currently points to the rotated inode. Avoids copytruncate so a
    network-filesystem inode with stale writeback errors is replaced cleanly on rotation."""
    target = Path(path)
    fd = -1
    try:
        try:
            current = os.stat(target)
        except FileNotFoundError:
            return False
        if current.st_size < max_bytes:
            return False
        bound: list[tuple[object, int]] = []
        for stream, number in ((sys.stdout, 1), (sys.stderr, 2)):
            with contextlib.suppress(OSError):
                if os.path.samestat(os.fstat(number), current):
                    bound.append((stream, number))
        for number in range(keep, 1, -1):
            previous = Path(f"{target}.{number - 1}")
            with contextlib.suppress(FileNotFoundError):
                os.replace(previous, Path(f"{target}.{number}"))
        os.replace(target, Path(f"{target}.1"))
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
        for stream, number in bound:
            if stream:
                with contextlib.suppress(OSError, ValueError):
                    stream.flush()
            os.dup2(fd, number)
        return True
    finally:
        if fd >= 0:
            closing, fd = fd, -1
            with contextlib.suppress(OSError):
                os.close(closing)


def keep_log(path: Path, stop: threading.Event, every=60):
    """Rotate ``path`` by size (``rotate_stream_log``) now and every ``every`` seconds until ``stop`` is set."""
    target = Path(path)
    while True:
        try:
            rotate_stream_log(target, LOG_BYTES, LOG_KEEP)
        except OSError:
            pass  # The next check tries again; a log never stops its writer.
        if stop.wait(every):
            return


def rotate_live(path: Path, max_bytes=10 * 1024 * 1024, keep=4):
    """Bound redirected logs without replacing the inode held by adopted children.

    Like logrotate copytruncate, a small concurrent-write window can lose log
    lines. Durable task/results records never use this best-effort log path.
    """
    target = Path(path)
    if not target.is_file() or target.stat().st_size < max_bytes:
        return False
    with target.open('r+b') as source, file_lock(target, source=source):
        if os.fstat(source.fileno()).st_size < max_bytes:
            return False
        for number in range(keep, 1, -1):
            previous = Path(str(target) + f'.{number - 1}')
            if previous.exists():
                previous.replace(Path(str(target) + f'.{number}'))
        destination = Path(str(target) + '.1')
        fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        # Snapshot a bounded prefix; an active writer cannot keep the copy alive.
        remaining = os.fstat(source.fileno()).st_size
        with os.fdopen(fd, 'wb') as out:
            while remaining:
                block = source.read(min(remaining, 1024 * 1024))
                if not block:
                    break
                out.write(block)
                remaining -= len(block)
        source.truncate(0)
    return True


def append_private_text(path: Path, content: str) -> None:
    ensure_private_dir(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, PRIVATE_FILE_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(content)


def _append_line_bytes(path: Path, data: bytes) -> tuple[tuple[int, int] | None, OSError | None]:
    """Open ``path`` (0600, append, cloexec), write ``data`` and close the descriptor once.

    Returns ``(file_id, None)`` on success, or ``(file_id, exc)`` when writing or closing raises ``OSError``.
    ``os.open`` errors propagate directly so callers know no existing inode was opened.
    """
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, PRIVATE_FILE_MODE)
    file_id: tuple[int, int] | None = None
    with contextlib.suppress(OSError):
        current = os.fstat(fd)
        file_id = (current.st_dev, current.st_ino)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise OSError(errno.EIO, "short write", str(path))
            view = view[written:]
    except OSError as write_exc:
        if fd >= 0:
            closing, fd = fd, -1
            with contextlib.suppress(OSError):
                os.close(closing)
        return file_id, write_exc
    except BaseException:
        if fd >= 0:
            closing, fd = fd, -1
            with contextlib.suppress(OSError):
                os.close(closing)
        raise
    closing, fd = fd, -1
    try:
        os.close(closing)
    except OSError as close_exc:
        return file_id, close_exc
    return file_id, None


def _heal_line_log_inode(path: Path, failed_id: tuple[int, int] | None) -> bool:
    """Rename a poisoned line_log inode aside under per-path cooldown so the caller can retry once on a fresh inode.

    Returns True when retrying on ``path`` is warranted (this call archived the poisoned inode, or a concurrent writer
    already replaced ``path`` with a different inode); False when cooldown blocks renaming or renaming fails.
    """
    key = os.path.abspath(path)
    with _line_log_heal_lock:
        try:
            current = os.stat(path)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if failed_id is not None and (current.st_dev, current.st_ino) != failed_id:
            return True
        now = time.monotonic()
        last = _line_log_healed_at.get(key)
        if last is not None and now - last < HEAL_COOLDOWN_SECONDS:
            return False
        stamp = time.strftime("%Y%m%d-%H%M%S")
        archive = path.with_name(f"{path.name}.quota-{stamp}")
        if archive.exists():
            pid = os.getpid()
            for seq in range(1, 100):
                suffix = f"-{pid}" if seq == 1 else f"-{pid}-{seq}"
                candidate = path.with_name(f"{path.name}.quota-{stamp}{suffix}")
                if not candidate.exists():
                    archive = candidate
                    break
            else:
                archive = path.with_name(f"{path.name}.quota-{stamp}-{pid}")
        _line_log_healed_at[key] = now
        try:
            os.replace(path, archive)
        except FileNotFoundError:
            return True
        except OSError:
            return False
        return True


def line_log(path: Path, *, max_bytes, keep=1, live=False):
    """A ``log(line)`` that appends ``line`` to ``path`` (0600) after the local time; an OSError is dropped, as a
    log never stops its writer. Past ``max_bytes`` the file goes to ``path.1`` (``keep`` older files): renamed
    once it is larger, or with ``live``, for a file another process may hold open, copied and truncated once it
    is as large (``rotate_live``). When writing or closing hits ``EDQUOT``/``ENOSPC``, ``path`` is renamed aside
    under per-path cooldown and retried once on a fresh inode."""
    path = Path(path)

    def log(line):
        try:
            if live:
                rotate_live(path, max_bytes=max_bytes, keep=keep)
                ensure_private_dir(path.parent)
            else:
                path.parent.mkdir(mode=PRIVATE_DIR_MODE, parents=True, exist_ok=True)
                if path.exists() and path.stat().st_size > max_bytes:
                    for number in range(keep, 1, -1):
                        previous = Path(f"{path}.{number - 1}")
                        if previous.exists():
                            os.replace(previous, f"{path}.{number}")
                    os.replace(path, f"{path}.1")
            data = (time.strftime("%Y-%m-%d %H:%M:%S ") + line + "\n").encode("utf-8")
            file_id, write_exc = _append_line_bytes(path, data)
            if write_exc is None:
                return
            if is_storage_full(write_exc) and _heal_line_log_inode(path, file_id):
                _append_line_bytes(path, data)
        except OSError:
            pass
    return log
