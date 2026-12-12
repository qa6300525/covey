"""Process records on disk: one append-only file per task, outside the job record.

Each line holds only what changed since the line before it: steps (and child
steps) that were added or updated, and summary fields that changed. Replaying
the lines rebuilds the snapshot, so a task that runs for days appends a few
hundred bytes per update instead of rewriting a growing record. The writer
compacts the file to one full line when it holds several times the live data.
Daily maintenance gzips the file of a task finished long ago (``compress_trace``);
``load_trace`` reads either form.
"""
from __future__ import annotations

import gzip
import json
import os
import stat
import tempfile
import threading
from pathlib import Path

from covey.core import file_cache, live_channel, storage_watch
from covey.core.locks import resource_lock
from covey.core.state import write_private_text
from covey.core.logs import append_private_text
from covey.core.jobs import job_file

COMPACT_RATIO = 4
COMPACT_MIN_BYTES = 256 * 1024

_written: dict[str, dict] = {}
_offsets: dict[str, int | None] = {}  # Where this process's next line of each file goes (the 本机实时通道's [start, end)).
_guard = threading.Lock()


def trace_path(state_dir: Path, key: str) -> Path:
    return Path(state_dir) / "traces" / (job_file(state_dir, key).stem + ".jsonl")


def _flatten(snapshot: dict, prefix: tuple = ()) -> dict:
    flat = {}
    for name, value in snapshot.items():
        if name == "steps":
            for sid, step in (value or {}).items():
                flat[prefix + ("s", sid)] = step
        elif name == "children":
            for cid, child in (value or {}).items():
                flat.update(_flatten(child, prefix + ("c", cid)))
        elif name != "step_order":  # Derived from the order steps first appear.
            flat[prefix + ("f", name)] = value
    return flat


def _unflatten(flat: dict) -> dict:
    root: dict = {}
    for path, value in flat.items():
        node = root
        rest = list(path)
        while rest[0] == "c":
            node = node.setdefault("children", {}).setdefault(rest[1], {})
            rest = rest[2:]
        if rest[0] == "s":
            node.setdefault("steps", {})[rest[1]] = value
        else:
            node[rest[1]] = value

    def finish(node):
        node.setdefault("steps", {})
        node["step_order"] = list(node["steps"])
        for child in node.get("children", {}).values():
            finish(child)
        return node
    return finish(root)


def _encode(flat: dict) -> dict:
    return {json.dumps(path, ensure_ascii=False): json.dumps(value, ensure_ascii=False, sort_keys=True)
            for path, value in flat.items()}


def _gzipped(path: Path) -> Path:
    return path.with_name(path.name + ".gz")


def _replay(path: Path, sized=False):
    """The flat snapshot the file's lines make; with ``sized``, (it, how many bytes were read): where the next line goes."""
    try:
        with storage_watch.watched("读文件 " + storage_watch.named(path)):  # The web page reads a task's on the network disk.
            if path.suffix == ".gz":
                with gzip.open(path, "rt", encoding="utf-8") as handle:
                    text, size = handle.read(), None
            else:
                data = file_cache.read_bytes(path)  # From memory on the web page's threads with the 本机实时通道 on.
                text, size = data.decode("utf-8"), len(data)
    except (OSError, EOFError):
        return ({}, None) if sized else {}
    flat = apply_lines({}, text.splitlines())
    return (flat, size) if sized else flat


def apply_lines(flat: dict, lines) -> dict:
    """``flat`` with the file's ``lines`` replayed onto it, in order (also the Bridge's copy, core/live_book.py)."""
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue  # A torn last line from a crash; earlier lines stay valid.
        if not isinstance(entry, dict):
            continue
        if entry.get("full"):
            flat = {}
        for key, value in entry.get("set", []):
            flat[tuple(key)] = value
        for key in entry.get("del", []):
            flat.pop(tuple(key), None)
    return flat


def snapshot_of(flat: dict) -> dict:
    """The snapshot a flat one stands for, as load_trace gives it."""
    return _unflatten(flat)


def read_range(state_dir: Path, key: str, start: int, end: int) -> bytes | None:
    """Bytes ``start``..``end`` of task ``key``'s trace file: what the Bridge's copy missed (core/live_book.py); None when
    the file does not have them."""
    path = trace_path(state_dir, key)
    try:
        with storage_watch.watched("读文件 " + storage_watch.named(path)), open(path, "rb") as handle:
            handle.seek(start)
            data = handle.read(end - start)
    except OSError:
        return None
    return data if len(data) == end - start else None


def save_trace(state_dir: Path, key: str, snapshot: dict) -> None:
    """Append what changed since the last save of this task's process record."""
    path = trace_path(state_dir, key)
    with _guard:
        known = str(path) in _written
    if not known and not path.exists() and not _gzipped(path).exists():
        # A job archived (core/job_archive.py) comes back with its process record before one more line is written; before
        # the writer's lock, which an archiving takes after the record's.
        from covey.core import job_archive
        job_archive.restore(state_dir, job_file(state_dir, key).name)
    with resource_lock("trace-store", str(path)):
        flat = _flatten(snapshot)
        encoded = _encode(flat)
        with _guard:
            previous, offset = _written.get(str(path)), _offsets.get(str(path))
        full = previous is None
        if full and path.exists():
            # Another process (an earlier bridge or task runner) wrote it: continue from the file.
            replayed, offset = _replay(path, sized=True)
            previous = _encode(replayed)
            full = False
        elif full:
            offset = 0
        previous = previous or {}
        changed = [[list(item), value] for (item, value), k in zip(flat.items(), encoded)
                   if previous.get(k) != encoded[k]]
        removed = [json.loads(k) for k in previous if k not in encoded]
        added = None  # (start, end, bytes) of the line appended, when where it went is known
        if changed or removed or full:
            line = {"v": 1, "set": changed, **({"del": removed} if removed else {}), **({"full": True} if full else {})}
            text = json.dumps(line, ensure_ascii=False) + "\n"
            append_private_text(path, text)
            data = text.encode("utf-8")
            added = None if offset is None else (offset, offset + len(data), data)
            offset = None if offset is None else offset + len(data)
        with _guard:
            _written[str(path)] = encoded
            _offsets[str(path)] = offset
        try:
            size = path.stat().st_size
        except OSError:
            size = None
        if added is not None and size in (None, added[1]):
            live_channel.traced(state_dir, path.stem, added[0], added[1], False, added[2])
        elif added is not None:  # Another writer's lines in between: the Bridge reads the gap from the file.
            with _guard:
                _offsets[str(path)] = size
        if size is None:
            return
        live = sum(len(k) + len(v) for k, v in encoded.items())
        if size > COMPACT_MIN_BYTES and size > COMPACT_RATIO * live:
            text = json.dumps({"v": 1, "full": True, "set": [[list(k), v] for k, v in flat.items()]}, ensure_ascii=False) + "\n"
            write_private_text(path, text)
            data = text.encode("utf-8")
            with _guard:
                _offsets[str(path)] = len(data)
            live_channel.traced(state_dir, path.stem, 0, len(data), True, data)


def _saved(path: Path) -> dict:
    """What the task's file holds, plain or gzipped; {} without one."""
    for candidate in (path, _gzipped(path)):
        there = file_cache.stamp(candidate) is not None  # A stat, watched; kept on the page's threads (core/file_cache.py).
        if there:
            flat = _replay(candidate)
            if flat:
                return flat
    return {}


def _archived(state_dir: Path, key: str) -> dict:
    """What the archived process record of task ``key`` holds (core/job_archive.py), {} without one."""
    from covey.core import job_archive
    for path in job_archive.trace_paths(state_dir, job_file(state_dir, key).name):
        flat = _replay(path)
        if flat:
            return flat
    return {}


def load_trace(state_dir: Path, record: dict) -> dict | None:
    """The task's process snapshot: its own file (gzipped once the task is long finished), or the archived one."""
    key = str(record["key"]) if record.get("key") else ""
    flat = (_saved(trace_path(state_dir, key)) or _archived(state_dir, key)) if key else {}
    return _unflatten(flat) if flat else None


def has_trace(state_dir: Path, key: str) -> bool:
    """Whether load_trace finds the process snapshot of task ``key`` in its file."""
    return bool(_saved(trace_path(state_dir, key)) or _archived(state_dir, key))


def compress_trace(state_dir: Path, key: str, *, older_than: float, finished) -> int:
    """Replace a finished task's ``traces/<key>.jsonl`` by ``<key>.jsonl.gz``; the bytes saved, 0
    when skipped. Under the writer's lock, and only while the file is unchanged since
    ``older_than`` and ``finished()`` (its task is not active, no task runner of it alive) holds.
    The gzip is synced and renamed into place before the plain file goes, so a reader always
    finds one complete form. Another process appending meanwhile keeps the plain file."""
    path = trace_path(state_dir, key)
    with resource_lock("trace-store", str(path)):
        try:
            before = os.lstat(path)
        except FileNotFoundError:
            return 0
        if not stat.S_ISREG(before.st_mode) or before.st_mtime >= older_than or not finished():
            return 0
        target = _gzipped(path)
        fd, temporary = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=path.parent)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as raw:
                with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as out:
                    out.write(path.read_bytes())
                raw.flush()
                os.fsync(raw.fileno())
            after = os.lstat(path)
            if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
                return 0
            os.replace(temporary, target)
        finally:
            Path(temporary).unlink(missing_ok=True)
        folder = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)
        path.unlink()
        forget(state_dir, key)  # A later save here starts a new file with a full line.
        return before.st_size - target.stat().st_size


def forget(state_dir: Path, key: str) -> None:
    """Drop the in-memory view, e.g. when another process takes over writing."""
    with _guard:
        _written.pop(str(trace_path(state_dir, key)), None)
        _offsets.pop(str(trace_path(state_dir, key)), None)

