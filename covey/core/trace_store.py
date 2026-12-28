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

from collections import OrderedDict
import gzip
import json
import os
import stat
import tempfile
import threading
import zlib
from pathlib import Path

from covey.core import fast_json
from covey.core.locks import resource_lock
from covey.core.protocol import STEP_TITLES
from covey.core.state import write_private_text
from covey.core.logs import append_private_text
from covey.core.jobs import job_file

COMPACT_RATIO = 4
COMPACT_MIN_BYTES = 256 * 1024
WRITTEN_CACHE_MAX = 128
READ_CACHE_MAX = 256
GZ_CACHE_MAX = 128

_written: OrderedDict[str, dict] = OrderedDict()
# Plain trace incremental read cache: path_str -> (st_ino, byte_offset, flat_dict).
_read_cache: OrderedDict[str, tuple[int, int, dict]] = OrderedDict()
# Gzipped archived trace cache: path_str -> ((st_ino, st_mtime_ns, st_size), flat_dict).
_gz_cache: OrderedDict[str, tuple[tuple[int, int, int], dict]] = OrderedDict()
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
            node.setdefault("steps", {})[rest[1]] = dict(value) if isinstance(value, dict) else value
        else:
            node[rest[1]] = dict(value) if isinstance(value, dict) else (list(value) if isinstance(value, list) else value)

    def finish(node):
        node.setdefault("steps", {})
        node["step_order"] = list(node["steps"])
        for child in node.get("children", {}).values():
            finish(child)
        return node
    return finish(root)


def _encode(flat: dict) -> dict:
    return {fast_json.dumps_str(path): fast_json.dumps_str(value, sort_keys=True)
            for path, value in flat.items()}


def _gzipped(path: Path) -> Path:
    return path.with_name(path.name + ".gz")


def _apply_lines(flat: dict, lines, *, strict=False) -> dict:
    for raw_line in lines:
        if not raw_line:
            continue
        try:
            entry = fast_json.loads(raw_line)
        except ValueError:
            if strict:
                raise
            continue  # A torn last line from a crash; earlier lines stay valid.
        if strict and (not isinstance(entry, dict) or not isinstance(entry.get("set"), list)):
            raise ValueError("invalid trace event")
        if not isinstance(entry, dict):
            continue
        if entry.get("full"):
            flat = {}
        for key, value in entry.get("set", ()):
            flat[tuple(key)] = value
        for key in entry.get("del", ()):
            flat.pop(tuple(key), None)
    return flat


def _replay(path: Path, *, strict=False) -> dict:
    if strict:
        # A tolerant reader may have cached a damaged prefix. Read the file itself for a
        # compaction decision, including the last line and the gzip integrity trailer.
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(path, "rb") as handle:
                flat = _apply_lines({}, handle, strict=True)
        except (EOFError, zlib.error, TypeError, IndexError) as exc:
            raise ValueError("invalid trace stream") from exc
        return flat
    cache_key = str(path)
    if path.suffix == ".gz":
        try:
            st = path.stat()
        except OSError:
            return {}
        stamp = (st.st_ino, st.st_mtime_ns, st.st_size)
        with _guard:
            cached = _gz_cache.get(cache_key)
            if cached is not None and cached[0] == stamp:
                _gz_cache.move_to_end(cache_key)
                return cached[1]
        try:
            with gzip.open(path, "rb") as handle:
                raw = handle.read()
        except (OSError, EOFError):
            return {}
        flat = _apply_lines({}, raw.splitlines())
        with _guard:
            _gz_cache[cache_key] = (stamp, flat)
            _gz_cache.move_to_end(cache_key)
            while len(_gz_cache) > GZ_CACHE_MAX:
                _gz_cache.popitem(last=False)
        return flat

    # Open first and fstat the open descriptor so concurrent atomic compaction (inode swap) cannot
    # produce a TOCTOU mismatch between cached (ino, offset) and the file actually read.
    base_flat: dict | None = None
    offset = 0
    try:
        with open(path, "rb") as handle:
            st = os.fstat(handle.fileno())
            ino, size = st.st_ino, st.st_size
            with _guard:
                cached_plain = _read_cache.get(cache_key)
                if cached_plain is not None and cached_plain[0] == ino:
                    if cached_plain[1] == size:
                        _read_cache.move_to_end(cache_key)
                        return cached_plain[2]
                    if size > cached_plain[1]:
                        offset = cached_plain[1]
                        base_flat = dict(cached_plain[2])
            if offset > 0:
                handle.seek(offset)
            chunk = handle.read()
    except OSError:
        return {}

    if base_flat is None:
        base_flat = {}
        offset = 0

    # Only advance cached byte offset through complete newline-terminated lines so a concurrent writer
    # mid-append never causes us to skip a line on the next incremental read.
    last_nl = chunk.rfind(b"\n")
    if last_nl >= 0:
        complete = chunk[:last_nl + 1]
        tail = chunk[last_nl + 1:]
        flat = _apply_lines(base_flat, complete.splitlines())
        new_offset = offset + len(complete)
    else:
        flat = base_flat
        tail = chunk
        new_offset = offset

    with _guard:
        _read_cache[cache_key] = (ino, new_offset, flat)
        _read_cache.move_to_end(cache_key)
        while len(_read_cache) > READ_CACHE_MAX:
            _read_cache.popitem(last=False)

    if tail:
        return _apply_lines(dict(flat), [tail])
    return flat


def save_trace(state_dir: Path, key: str, snapshot: dict) -> None:
    """Append what changed since the last save of this task's process record."""
    path = trace_path(state_dir, key)
    with resource_lock("trace-store", str(path)):
        flat = _flatten(snapshot)
        encoded = _encode(flat)
        with _guard:
            previous = _written.get(str(path))
            if previous is not None:
                _written.move_to_end(str(path))
        full = previous is None
        if full and path.exists():
            # Another process (an earlier bridge or task runner) wrote it: continue from the file.
            previous = _encode(_replay(path))
            full = False
        previous = previous or {}
        changed = [[list(item), value] for (item, value), k in zip(flat.items(), encoded)
                   if previous.get(k) != encoded[k]]
        removed = [fast_json.loads(k) for k in previous if k not in encoded]
        if changed or removed or full:
            line = {"v": 1, "set": changed, **({"del": removed} if removed else {}), **({"full": True} if full else {})}
            append_private_text(path, json.dumps(line, ensure_ascii=False) + "\n")
        with _guard:
            _written[str(path)] = encoded
            _written.move_to_end(str(path))
            while len(_written) > WRITTEN_CACHE_MAX:
                _written.popitem(last=False)
        try:
            size = path.stat().st_size
        except OSError:
            return
        live = sum(len(k) + len(v) for k, v in encoded.items())
        if size > COMPACT_MIN_BYTES and size > COMPACT_RATIO * live:
            write_private_text(path, json.dumps({"v": 1, "full": True,
                "set": [[list(k), v] for k, v in flat.items()]}, ensure_ascii=False) + "\n")


def _saved(path: Path, *, strict=False) -> dict:
    """What the task's file holds, plain or gzipped; {} without one."""
    for candidate in (path, _gzipped(path)):
        try:
            flat = _replay(candidate, strict=strict)
        except FileNotFoundError:
            continue  # No trace is normal. Other errors propagate in strict mode.
        if flat:
            return flat
    return {}


def load_trace(state_dir: Path, record: dict, *, strict=False) -> dict | None:
    """The task's process snapshot: its own file (gzipped once the task is long finished)."""
    flat = _saved(trace_path(state_dir, str(record["key"])), strict=strict) if record.get("key") else {}
    try:
        if not flat:
            return None
        snapshot = _unflatten(flat)
        # Old agy command receipts registered the root as an unreported child. Only
        # change the reconstructed view, never the journal or the incremental cache.
        sid = record.get("session_id")
        if (record.get("harness_id") or record.get("backend")) == "agy" and sid and sid in snapshot.get("agents", {}):
            snapshot["agents"].pop(sid)
            snapshot.get("children", {}).pop(sid, None)
            if snapshot["steps"].pop("agent-" + sid, None) is not None:
                snapshot["step_order"] = list(snapshot["steps"])
                snapshot["total"] = len(snapshot["steps"])
            usage = snapshot.get("subtask_usage") or {}
            if type(usage.get("unreported")) is int and usage["unreported"] > 0:
                usage["unreported"] -= 1
        return snapshot
    except (AttributeError, IndexError, TypeError) as exc:
        if strict:
            raise ValueError("invalid trace path") from exc
        return None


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
    path = trace_path(state_dir, key)
    with _guard:
        _written.pop(str(path), None)
        _read_cache.pop(str(path), None)
        _gz_cache.pop(str(_gzipped(path)), None)


COMPACTION_STEP_NAMES = frozenset({"context_compaction", STEP_TITLES.get("context_compaction", "压缩上下文")})


def has_compaction_step(state_dir: Path | str, record: dict, *, default_on_error: bool = False) -> bool:
    """Whether ``record``'s persisted process trace contains a context-compaction step.

    ``ToolTrace.apply_normalized`` stores ``STEP_TITLES['context_compaction']`` in ``step['title']`` rather than
    ``step['name']``, so match both ``title`` and legacy/raw ``name``."""
    try:
        steps = (load_trace(Path(state_dir), record, strict=default_on_error) or {}).get("steps") or {}
    except (OSError, ValueError):
        return default_on_error
    rows = steps.values() if isinstance(steps, dict) else steps
    return any(isinstance(step, dict)
               and (step.get("title") in COMPACTION_STEP_NAMES or step.get("name") in COMPACTION_STEP_NAMES)
               for step in rows)


