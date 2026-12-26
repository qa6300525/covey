"""A topic's history: appending a turn's rows (append_history), reading the latest ones and rounds
(recent_history, recent_rounds), dropping and restoring the last round for a rewind, with per-history
isolation, newest-first reads and an exclusive maintenance gate."""
from __future__ import annotations

import datetime as _dt
import functools
import gzip
import itertools
import threading
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

from covey.core import fast_json
from covey.core.locks import resource_lock, shared_file_lock
from covey.core.logs import append_private_text
from covey.core.state import atomic_write_bytes, write_private_text

FULL_TEXT_DIR = "messages"


class MaintenanceGate:
    def __init__(self):
        self.condition = threading.Condition()
        self.readers = 0
        self.writer = False
        self.waiting_writers = 0

    @contextmanager
    def shared(self):
        with self.condition:
            self.condition.wait_for(lambda: not self.writer and not self.waiting_writers)
            self.readers += 1
        try:
            yield
        finally:
            with self.condition:
                self.readers -= 1
                self.condition.notify_all()

    def __enter__(self):
        with self.condition:
            self.waiting_writers += 1
            self.condition.wait_for(lambda: not self.writer and not self.readers)
            self.waiting_writers -= 1
            self.writer = True
        return self

    def __exit__(self, *args):
        with self.condition:
            self.writer = False
            self.condition.notify_all()


HISTORY_LOCK = MaintenanceGate()


def history_locked(fn):
    @functools.wraps(fn)
    def wrapped(path, *args, **kwargs):
        with HISTORY_LOCK.shared(), resource_lock('history', Path(path).absolute()), shared_file_lock(path):
            return fn(path, *args, **kwargs)
    return wrapped


def history_files(path):
    archive = path.parent / (path.name + '.archive')
    files = {}
    if archive.exists():
        for p in archive.iterdir():
            if p.is_file() and not p.is_symlink() and (p.name.endswith('.jsonl') or p.name.endswith('.jsonl.gz')):
                key = p.name.removesuffix('.gz')
                if key not in files or p.suffix == '.gz':
                    files[key] = p
    return [*(files[k] for k in sorted(files)), path]


def reverse_lines(path):
    if path.suffix == '.gz':
        # Only reached when more rows are needed than newer segments contain.
        with gzip.open(path, 'rt', encoding='utf-8', errors='replace') as f:
            yield from reversed(f.readlines())
        return
    with path.open('rb') as f:
        offset = f.seek(0, 2)
        tail = b''
        while offset:
            length = min(offset, 8192)
            offset -= length
            f.seek(offset)
            chunks = (f.read(length) + tail).split(b'\n')
            tail = chunks[0]
            for chunk in reversed(chunks[1:]):
                if chunk:
                    yield chunk.decode('utf-8', errors='replace')
        if tail:
            yield tail.decode('utf-8', errors='replace')


def history_lines(path: Path, newest_first=False):
    """Yield lines from archived and active history files without holding locks across ``yield``."""
    abs_path = path.absolute()
    with HISTORY_LOCK.shared(), resource_lock('history', abs_path):
        files = history_files(path)
    order = list(reversed(files)) if newest_first else list(files)
    for p in order:
        with HISTORY_LOCK.shared(), resource_lock('history', abs_path):
            if not p.exists():
                continue
            if newest_first:
                chunk = list(reverse_lines(p))
            else:
                opener = gzip.open if p.suffix == '.gz' else open
                with opener(p, 'rt', encoding='utf-8', errors='replace') as handle:
                    chunk = handle.readlines()
        yield from chunk


def user_line_known(path: Path, message_ids, rows: int = 50) -> bool:
    """Whether one of the newest ``rows`` lines of the history is a user's of one of ``message_ids``. Read from the end: the
    archived segments (.jsonl.gz) are not unpacked while the newer lines are enough."""
    with closing(history_lines(path, newest_first=True)) as lines:  # Closed early, it lets go of the history's lock.
        for line in itertools.islice(lines, rows):
            try:
                row = fast_json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get("role") == "user" and str(row.get("message_id") or "") in message_ids:
                return True
    return False


CHAT_ROLES = ("user", "assistant")


def _chat_row(line: str | bytes) -> dict[str, Any] | None:
    try:
        row = fast_json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) and row.get("role") in CHAT_ROLES else None


class NotThatRole(ValueError):
    """``cut_history``'s row is not of the role it was asked for: nothing was cut."""


def cut_history(path: Path, seq: int, *, role: str = "") -> tuple[list[dict[str, Any]], dict[str, Any], int]:
    """Cut the history ``path`` before its ``seq``-th user or assistant row (from 1, the archived ones first, as
    ``history_lines`` reads them), under the history's lock: the main file keeps every row before it, of every kind,
    as it was written; the archive (``<file>.archive/``) is not touched. (the user and assistant rows before it, the
    row at ``seq``, how many user and assistant rows went from it on). ValueError when there is no such row, or it is
    in the archive; NotThatRole, nothing cut, when ``role`` is given and the row is not of it.

    Before (app/web_local_ops.py edit_resend, T86 体检第 3 条) the cut read the archive and the main file without the lock,
    wrote both back into the main file with the archive left in place (its rows read twice from then on), dropped the
    rows of other kinds and put an empty line between every two."""
    with HISTORY_LOCK.shared(), resource_lock('history', path.absolute()), shared_file_lock(path):
        kept: list[dict[str, Any]] = []
        for part in history_files(path)[:-1]:
            opener = gzip.open if part.suffix == '.gz' else open
            with opener(part, 'rt', encoding='utf-8', errors='replace') as handle:
                kept.extend(row for row in map(_chat_row, handle) if row is not None)
        if seq <= len(kept):
            raise ValueError("要改的消息已经归档，不能回退到那里")
        try:
            with path.open('rb') as handle:
                lines = handle.readlines()
        except FileNotFoundError:
            lines = []
        count, cut, target, after = len(kept), None, None, 0
        for index, line in enumerate(lines):
            row = _chat_row(line)
            if row is None:
                continue
            count += 1
            if cut is None and count == seq:
                cut, target = index, row
            if cut is None:
                kept.append(row)
            else:
                after += 1
        if cut is None:
            raise ValueError("找不到要修改的历史消息（可能已被更新或回退）")
        if role and target.get("role") != role:
            raise NotThatRole(f"the row is {target.get('role')}'s, not {role}'s")
        atomic_write_bytes(path, b''.join(lines[:cut]))
        return kept, target, after


@history_locked
def append_history(path: Path, role: str, content: str, event: dict[str, Any] | None = None) -> None:
    record: dict[str, Any] = {
        "time": _dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "role": role,
        "content": content,
    }
    if event:
        for key in (
            "display_content",
            "chat_id",
            "chat_type",
            "message_id",
            "event_id",
            "sender_id",
            "sender_type",
            "message_type",
            "root_id",
            "parent_id",
            "thread_id",
            "create_time",
            "update_time",
            "timestamp",
            "type",
            "mentions",
            "sender",
            "user_agent",
            "job_id",
            "source_op",
        ):
            value = event.get(key)
            if value not in (None, "", [], {}):
                record[key] = value
    append_private_text(path, fast_json.dumps_str(record) + "\n")


def append_user_once(path: Path, message_ids, content: str, event: dict[str, Any]) -> bool:
    """``append_history`` of the user's line ``content``, unless one of the newest lines is already of one of ``message_ids``
    (``user_line_known``); whether it was written. Of two threads that come with the same words one writes: the look and the
    write are under a lock of their own, not the history's (a thread inside HISTORY_LOCK's ``shared`` must not enter it again:
    a compression waiting for it would hold both for ever)."""
    with resource_lock("user-line", Path(path).absolute()):
        if user_line_known(path, message_ids):
            return False
        append_history(path, "user", content, event)
        return True


def recent_history(path: Path, limit: int = 12) -> list[dict[str, Any]]:
    rows = []
    try:
        # Explicit close releases the per-history lock even on an early break.
        with closing(history_lines(path, newest_first=True)) as lines:
            for line in lines:
                try:
                    item = fast_json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("type") in {"session_reset", "session_resume"}:
                    break
                rows.append(item)
                if limit > 0 and len(rows) >= limit:
                    break
    except OSError:
        return []
    return list(reversed(rows))


def recent_rounds(path: Path, rounds: int) -> list[dict[str, Any]]:
    """The last `rounds` rounds (each ends with an assistant reply), plus any newer user rows."""
    rows, replies = [], 0
    try:
        with closing(history_lines(path, newest_first=True)) as lines:
            for line in lines:
                try:
                    item = fast_json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict):
                    continue
                if item.get("type") in {"session_reset", "session_resume"}:
                    break
                if item.get("role") == "assistant":
                    if replies == rounds:
                        break
                    replies += 1
                rows.append(item)
    except OSError:
        return []
    return list(reversed(rows))


@history_locked
def drop_last_round(path: Path) -> list[str]:
    """Take the last round (its user rows and the replies after them) out of the topic history, for ↩️ 回退;
    the lines taken, to put back with restore_rounds. Only the current file: a round is never split by a rotation
    that happened while it ran, and the older rounds stay where they are."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except OSError:
        return []

    def kind(line):
        try:
            item = fast_json.loads(line)
        except ValueError:
            return "skip"
        if not isinstance(item, dict):
            return "skip"
        if item.get("type") in {"session_reset", "session_resume"}:
            return "boundary"
        r = item.get("role")
        return r if r in ("user", "assistant") else "skip"
    scan = len(lines)
    while scan and kind(lines[scan - 1]) == "skip":
        scan -= 1
    if not scan or kind(lines[scan - 1]) == "boundary":
        return []
    cut = scan
    while cut and kind(lines[cut - 1]) == "assistant":
        cut -= 1
    peek = cut
    while peek and kind(lines[peek - 1]) == "skip":
        peek -= 1
    if peek and kind(lines[peek - 1]) == "user":
        cut = peek
    while cut and kind(lines[cut - 1]) == "user":
        cut -= 1
    dropped = lines[cut:]
    if dropped:
        write_private_text(path, "".join(lines[:cut]))
    return dropped


@history_locked
def restore_rounds(path: Path, lines: list[str]) -> None:
    """Put back what drop_last_round took (撤销回退)."""
    if lines:
        append_private_text(path, "".join(lines))
