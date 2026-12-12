"""长命令 (covey bg): data contract, safe file readers, process-group verification and per-topic records.

A 长命令 is a local command started by a topic turn that outlives the turn and wakes the topic when it exits. Model-side
writes stay inside the turn's run directory (``<task_dir>/bg/<id>/``: ``bg.json``, ``pgid``, ``exit.json``, ``seen.json``,
``stop.json``) and are read through a fail-closed safe-read barrier (``O_NOFOLLOW | O_NONBLOCK``, ``S_ISREG``, 16 KiB cap).
Bridge-owned topic records live at ``<state_dir>/bg/<topic_id>.json`` under ``resource_lock("bg", topic_id)``.
Standard library and core only.
"""
from __future__ import annotations

import dataclasses
import errno
import json
import logging
import os
import re
import secrets
import signal
import stat
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from covey.core import file_cache, procfs, run_dir, storage_watch
from covey.core.locks import resource_lock
from covey.core.state import ensure_private_dir, read_for_write, read_object, write_json
from covey.core.task_processes import OLD_TASK_DIR_ENV, TASK_DIR_ENV

LOG = logging.getLogger(__name__)

FOLDER = "bg"
WAKE_PREFIX = "bg-wake-"
BG_FILE = "bg.json"
PGID_FILE = "pgid"
EXIT_FILE = "exit.json"
SEEN_FILE = "seen.json"
STOP_FILE = "stop.json"
UNWATCH_FILE = "unwatch.json"
DEFAULT_LOG = "out.log"
DEFAULT_TIMEOUT_HOOK = 3600  # Default periodic timeout check-in reminder (seconds; 0 disables, never kills).

# Wake kinds carried in BgCommand.wake_kind to separate terminal exit wakes from non-terminal timeout reminders.
WAKE_EXIT = "exit"
WAKE_HOOK = "hook"
WAKE_KINDS = frozenset({"", WAKE_EXIT, WAKE_HOOK})

MAX_JSON_BYTES = 16 * 1024  # 16 KiB cap on model-writable JSON files.
MAX_PGID_BYTES = 128
STOP_GRACE = 10.0  # Seconds after SIGTERM before escalating to SIGKILL.
KILL_WAIT = 2.0
FAST_FAIL_SECONDS = 3.0
READ_PAUSES = run_dir.READ_PAUSES  # Reuse core/run_dir.py steady-read pauses for network-disk visibility.
ID_RE = re.compile(r"^bg-[0-9a-f]{6,16}$")

_OPEN_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_NOFOLLOW", 0)
    | getattr(os, "O_NONBLOCK", 0)
    | getattr(os, "O_CLOEXEC", 0)
)

# Command kinds: managed (started by covey bg start with bash wrapper) vs watch (external PID, no stop signal).
KIND_MANAGED = "managed"
KIND_WATCH = "watch"
KINDS = frozenset({KIND_MANAGED, KIND_WATCH})

# Safe-read outcomes for model-writable files.
READ_OK = "ok"
READ_MISSING = "missing"
READ_SYMLINK = "symlink"
READ_NOT_REGULAR = "not_regular"
READ_TOO_LARGE = "too_large"
READ_INVALID = "invalid"
READ_IO_ERROR = "io_error"
UNSAFE_READ_STATUSES = frozenset({READ_SYMLINK, READ_NOT_REGULAR, READ_TOO_LARGE})

# Lifecycle states: fail-closed distinction between clean exit, abnormal disappearance, and user/model stop.
STATE_RUNNING = "running"
STATE_EXITED = "exited"
STATE_ABNORMAL = "abnormal"
STATE_STOPPED = "stopped"
STATES = frozenset({STATE_RUNNING, STATE_EXITED, STATE_ABNORMAL, STATE_STOPPED})
ENDED_STATES = frozenset({STATE_EXITED, STATE_ABNORMAL, STATE_STOPPED})

# Fail-closed end reasons: a vanished managed process without a valid exit.json never collapses to rc=0 / END_OK.
END_OK = "ok"
END_NONZERO = "nonzero"
END_WATCH_GONE = "watch_gone"
END_STOPPED = "stopped"
END_REBOOTED = "rebooted"
END_WRAPPER_KILLED = "wrapper_killed"
END_EXIT_UNSAFE = "exit_unsafe"
END_EXIT_CORRUPT = "exit_corrupt"
ABNORMAL_REASONS = frozenset({END_REBOOTED, END_WRAPPER_KILLED, END_EXIT_UNSAFE, END_EXIT_CORRUPT})
END_REASONS = frozenset({END_OK, END_NONZERO, END_WATCH_GONE, END_STOPPED, *ABNORMAL_REASONS})

END_REASON_WORDS = {
    END_OK: "退出码 0",
    END_NONZERO: "非零退出",
    END_WATCH_GONE: "外部进程已结束（无退出码）",
    END_STOPPED: "已停止",
    END_REBOOTED: "机器重启过，命令已经不在了",
    END_WRAPPER_KILLED: "没有留下退出码（外层进程被强杀）",
    END_EXIT_UNSAFE: "退出记录不合规（软链、特殊文件或超限）",
    END_EXIT_CORRUPT: "退出记录损坏或无法解析",
}


@dataclass(frozen=True)
class SafeRead:
    """Outcome of reading a bounded regular file without following symlinks or blocking on FIFOs."""

    status: str
    raw: bytes = b""
    error: str = ""


@dataclass(frozen=True)
class ExitInfo:
    """Parsed exit record written by the bash wrapper on command completion."""

    rc: int
    ended_at: float


@dataclass(frozen=True)
class ExitRead:
    """Structured result of reading ``exit.json``."""

    status: str
    info: ExitInfo | None = None
    error: str = ""


@dataclass(frozen=True)
class BgCommand:
    """Canonical record of one 长命令, stored both in per-turn ``bg.json`` and Bridge's ``<state>/bg/<topic>.json``."""

    id: str
    kind: str
    label: str
    command: tuple[str, ...]
    command_text: str
    cwd: str
    log_path: str
    task_dir: str
    pid: int
    start_ticks: str
    boot_id: str
    pgid: int
    started_at: float
    state: str = STATE_RUNNING
    rc: int | None = None
    ended_at: float | None = None
    end_reason: str = ""
    seen: bool = False
    stopped: bool = False
    wake_message_id: str = ""
    wake_tries: int = 0
    wake_fired_at: float | None = None
    wake_after: float | None = None
    wake_kind: str = ""
    timeout_hook_seconds: int = 0
    hook_count: int = 0
    last_hook_at: float | None = None
    hook_due_at: float | None = None

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "id": self.id,
            "kind": self.kind,
            "label": self.label,
            "command": list(self.command),
            "command_text": self.command_text,
            "cwd": self.cwd,
            "log_path": self.log_path,
            "task_dir": self.task_dir,
            "pid": self.pid,
            "start_ticks": self.start_ticks,
            "boot_id": self.boot_id,
            "pgid": self.pgid,
            "started_at": self.started_at,
            "state": self.state,
            "rc": self.rc,
            "ended_at": self.ended_at,
            "end_reason": self.end_reason,
            "seen": self.seen,
            "stopped": self.stopped,
            "wake_message_id": self.wake_message_id,
            "wake_tries": self.wake_tries,
            "wake_fired_at": self.wake_fired_at,
            "wake_after": self.wake_after,
            "wake_kind": self.wake_kind,
            "timeout_hook_seconds": self.timeout_hook_seconds,
            "hook_count": self.hook_count,
            "last_hook_at": self.last_hook_at,
            "hook_due_at": self.hook_due_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> BgCommand | None:
        if not isinstance(data, dict):
            return None
        bg_id = data.get("id")
        kind = data.get("kind")
        pid = data.get("pid")
        start_ticks = data.get("start_ticks")
        boot_id = data.get("boot_id")
        started_at = data.get("started_at")
        if (not valid_id(bg_id) or kind not in KINDS
                or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0
                or not isinstance(start_ticks, str) or not start_ticks.strip()
                or not isinstance(boot_id, str) or not boot_id.strip()
                or isinstance(started_at, bool) or not isinstance(started_at, (int, float))):
            return None
        raw_cmd = data.get("command")
        if raw_cmd is None:
            cmd_tuple: tuple[str, ...] = ()
        elif isinstance(raw_cmd, list) and all(isinstance(part, str) for part in raw_cmd):
            cmd_tuple = tuple(raw_cmd)
        else:
            return None
        pgid = data.get("pgid", 0)
        if isinstance(pgid, bool) or not isinstance(pgid, int) or pgid < 0:
            pgid = 0
        state = data.get("state", STATE_RUNNING)
        if state not in STATES:
            return None
        rc = data.get("rc")
        if rc is not None and (isinstance(rc, bool) or not isinstance(rc, int)):
            return None
        ended_at = data.get("ended_at")
        if ended_at is not None and (isinstance(ended_at, bool) or not isinstance(ended_at, (int, float))):
            ended_at = None
        end_reason = str(data.get("end_reason") or "")
        if end_reason and end_reason not in END_REASONS:
            return None
        wake_tries = data.get("wake_tries", 0)
        if isinstance(wake_tries, bool) or not isinstance(wake_tries, int) or wake_tries < 0:
            wake_tries = 0
        wake_fired_at = data.get("wake_fired_at")
        if wake_fired_at is not None and (isinstance(wake_fired_at, bool) or not isinstance(wake_fired_at, (int, float))):
            wake_fired_at = None
        wake_after = data.get("wake_after")
        if wake_after is not None and (isinstance(wake_after, bool) or not isinstance(wake_after, (int, float))):
            wake_after = None
        wake_kind = str(data.get("wake_kind") or "")
        if wake_kind not in WAKE_KINDS:
            wake_kind = ""
        timeout_hook_seconds = data.get("timeout_hook_seconds", 0)
        if isinstance(timeout_hook_seconds, bool) or not isinstance(timeout_hook_seconds, int) or timeout_hook_seconds < 0:
            timeout_hook_seconds = 0
        hook_count = data.get("hook_count", 0)
        if isinstance(hook_count, bool) or not isinstance(hook_count, int) or hook_count < 0:
            hook_count = 0
        last_hook_at = data.get("last_hook_at")
        if last_hook_at is not None and (isinstance(last_hook_at, bool) or not isinstance(last_hook_at, (int, float))):
            last_hook_at = None
        hook_due_at = data.get("hook_due_at")
        if hook_due_at is not None and (isinstance(hook_due_at, bool) or not isinstance(hook_due_at, (int, float))):
            hook_due_at = None
        return cls(
            id=str(bg_id),
            kind=str(kind),
            label=str(data.get("label") or ""),
            command=cmd_tuple,
            command_text=str(data.get("command_text") or ""),
            cwd=str(data.get("cwd") or ""),
            log_path=str(data.get("log_path") or ""),
            task_dir=str(data.get("task_dir") or ""),
            pid=pid,
            start_ticks=start_ticks.strip(),
            boot_id=boot_id.strip(),
            pgid=pgid,
            started_at=float(started_at),
            state=state,
            rc=rc,
            ended_at=float(ended_at) if ended_at is not None else None,
            end_reason=end_reason,
            seen=bool(data.get("seen", False)),
            stopped=bool(data.get("stopped", False)),
            wake_message_id=str(data.get("wake_message_id") or ""),
            wake_tries=wake_tries,
            wake_fired_at=float(wake_fired_at) if wake_fired_at is not None else None,
            wake_after=float(wake_after) if wake_after is not None else None,
            wake_kind=wake_kind,
            timeout_hook_seconds=timeout_hook_seconds,
            hook_count=hook_count,
            last_hook_at=float(last_hook_at) if last_hook_at is not None else None,
            hook_due_at=float(hook_due_at) if hook_due_at is not None else None,
        )


@dataclass(frozen=True)
class MetaRead:
    """Structured result of reading ``bg.json``."""

    status: str
    item: BgCommand | None = None
    error: str = ""


@dataclass(frozen=True)
class SeenMark:
    """Per-turn marker indicating the launching turn already observed this command's exit."""

    id: str
    seen_at: float
    rc: int | None = None


@dataclass(frozen=True)
class StopMark:
    """Per-turn marker recording a stop action or pending Bridge-side stop request."""

    id: str
    requested_at: float
    stopped: bool
    pending_bridge: bool
    note: str = ""


@dataclass(frozen=True)
class UnwatchMark:
    """Per-turn marker cancelling supervision of an external ``watch`` process without signalling it."""

    id: str
    unwatched_at: float


@dataclass(frozen=True)
class TurnBgSnapshot:
    """Everything a single turn wrote under ``<task_dir>/bg/``."""

    started: tuple[BgCommand, ...] = ()
    seen_ids: tuple[str, ...] = ()
    stop_marks: tuple[StopMark, ...] = ()
    unwatched_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class TopicBgRecord:
    """Bridge-owned record for one topic at ``<state_dir>/bg/<topic_id>.json``."""

    topic_id: str
    chat_id: str = ""
    items: tuple[BgCommand, ...] = ()
    updated_at: float = 0.0

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "topic_id": self.topic_id,
            "chat_id": self.chat_id,
            "updated_at": self.updated_at,
            "items": [item.to_dict() for item in self.items],
        }


@dataclass(frozen=True)
class LogActivity:
    """Metadata of a log file obtained purely via ``os.stat`` (never reading file contents)."""

    exists: bool
    size_bytes: int = 0
    mtime: float | None = None
    age_seconds: float | None = None


@dataclass(frozen=True)
class StopVerification:
    """Result of the 4-point safety verification before signalling a command process group."""

    ok: bool
    pgid: int = 0
    already_exited: bool = False
    permission_denied: bool = False
    reason: str = ""


@dataclass(frozen=True)
class StopOutcome:
    """Result of sending SIGTERM / SIGKILL to a verified command process group."""

    stopped: bool
    forced: bool = False
    already_exited: bool = False
    permission_denied: bool = False
    error: str = ""


def valid_id(value) -> bool:
    """Whether ``value`` is a well-formed 长命令 id (``bg-<hex>``)."""
    return isinstance(value, str) and ID_RE.fullmatch(value) is not None


def wake_message_id(topic_id: str, stamp: float, tries: int, tag: str = "") -> str:
    """Synthetic message id for a Bridge wake turn carrying completed 长命令 of ``topic_id``."""
    head = str(topic_id)[:12]
    suffix = f"-{tag}" if tag else ""
    return f"{WAKE_PREFIX}{head}{suffix}-{int(stamp)}-{int(tries)}"


def is_bg_wake(message) -> bool:
    """Whether ``message`` is a Bridge synthetic message id for a 长命令 wake turn."""
    return isinstance(message, str) and message.startswith(WAKE_PREFIX)


def run_bg_root(task_dir: Path | str) -> Path:
    """``<task_dir>/bg``."""
    return Path(task_dir) / FOLDER


def run_bg_dir(task_dir: Path | str, bg_id: str) -> Path:
    """``<task_dir>/bg/<bg_id>`` after validating ``bg_id``."""
    if not valid_id(bg_id):
        raise ValueError(f"invalid bg id: {bg_id!r}")
    return run_bg_root(task_dir) / bg_id


def new_id(task_dir: Path | str | None = None) -> str:
    """Generate a unique ``bg-<6hex>`` identifier not colliding with existing entries in ``task_dir``."""
    root = run_bg_root(task_dir) if task_dir else None
    for _ in range(32):
        candidate = f"bg-{secrets.token_hex(3)}"
        if root is None or not (root / candidate).exists():
            return candidate
    return f"bg-{secrets.token_hex(6)}"


def read_safe_bytes(path: Path | str, max_bytes: int = MAX_JSON_BYTES, label: str = "bg file") -> SafeRead:
    """Safely read raw bytes from a model-writable file without following symlinks or blocking on FIFOs.

    Opens with ``O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC``, confirms ``S_ISREG`` on the opened descriptor, and enforces
    ``max_bytes``. Missing files return ``READ_MISSING`` silently; unsafe files and I/O errors log a warning and return
    an explicit status.
    """
    target = Path(path)
    with storage_watch.watched("读文件 " + storage_watch.named(target)):
        try:
            fd = os.open(target, _OPEN_FLAGS)
        except FileNotFoundError:
            return SafeRead(READ_MISSING)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                LOG.warning("%s refused (symlink): %s", label, target.name)
                return SafeRead(READ_SYMLINK, error="symlink")
            LOG.warning("%s open failed (%s): %s", label, type(exc).__name__, target.name)
            return SafeRead(READ_IO_ERROR, error=type(exc).__name__)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode):
                LOG.warning("%s refused (not regular file): %s", label, target.name)
                os.close(fd)
                return SafeRead(READ_NOT_REGULAR, error="not regular file")
            if info.st_size > max_bytes:
                LOG.warning("%s refused (too large: %d > %d bytes): %s", label, info.st_size, max_bytes, target.name)
                os.close(fd)
                return SafeRead(READ_TOO_LARGE, error=f"size {info.st_size} > {max_bytes}")
        except OSError as exc:
            os.close(fd)
            LOG.warning("%s stat failed (%s): %s", label, type(exc).__name__, target.name)
            return SafeRead(READ_IO_ERROR, error=type(exc).__name__)
        except BaseException:
            os.close(fd)
            raise
        try:
            with os.fdopen(fd, "rb") as handle:
                raw = handle.read(max_bytes + 1)
        except OSError as exc:
            LOG.warning("%s read failed (%s): %s", label, type(exc).__name__, target.name)
            return SafeRead(READ_IO_ERROR, error=type(exc).__name__)
    if len(raw) > max_bytes:
        LOG.warning("%s refused (too large > %d bytes): %s", label, max_bytes, target.name)
        return SafeRead(READ_TOO_LARGE, error=f"size > {max_bytes}")
    return SafeRead(READ_OK, raw=raw)


def _read_safe_object(path: Path | str, max_bytes: int = MAX_JSON_BYTES, label: str = "bg json") -> tuple[str, dict | None, str]:
    """Read a bounded JSON object safely; returns ``(status, dict_or_none, error)``."""
    found = read_safe_bytes(path, max_bytes=max_bytes, label=label)
    if found.status != READ_OK:
        return found.status, None, found.error
    try:
        parsed = json.loads(found.raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        LOG.warning("%s parse failed (%s): %s", label, type(exc).__name__, Path(path).name)
        return READ_INVALID, None, type(exc).__name__
    if not isinstance(parsed, dict):
        LOG.warning("%s refused (not json object): %s", label, Path(path).name)
        return READ_INVALID, None, "not json object"
    return READ_OK, parsed, ""


def write_bg_meta(bg_dir: Path, item: BgCommand) -> Path:
    """Atomically write ``<bg_dir>/bg.json``."""
    ensure_private_dir(Path(bg_dir))
    target = Path(bg_dir) / BG_FILE
    write_json(target, item.to_dict(), ensure_ascii=False)
    return target


def read_bg_meta(bg_dir: Path | str) -> MetaRead:
    """Safely read and validate ``<bg_dir>/bg.json``."""
    status, data, error = _read_safe_object(Path(bg_dir) / BG_FILE, MAX_JSON_BYTES, "bg.json")
    if status != READ_OK or data is None:
        return MetaRead(status, None, error)
    item = BgCommand.from_dict(data)
    if item is None:
        LOG.warning("bg.json refused (invalid schema): %s", Path(bg_dir).name)
        return MetaRead(READ_INVALID, None, "invalid schema")
    return MetaRead(READ_OK, item)


def read_pgid(bg_dir: Path | str) -> int:
    """Safely read the command's own process group id from ``<bg_dir>/pgid``; 0 when absent or invalid."""
    found = read_safe_bytes(Path(bg_dir) / PGID_FILE, MAX_PGID_BYTES, "pgid")
    if found.status != READ_OK:
        return 0
    try:
        value = int(found.raw.decode("utf-8").strip())
    except (UnicodeDecodeError, ValueError):
        LOG.warning("pgid parse failed: %s", Path(bg_dir).name)
        return 0
    return value if value > 0 else 0


def read_exit(bg_dir: Path | str) -> ExitRead:
    """Safely read and validate ``<bg_dir>/exit.json``."""
    status, data, error = _read_safe_object(Path(bg_dir) / EXIT_FILE, MAX_JSON_BYTES, "exit.json")
    if status != READ_OK or data is None:
        return ExitRead(status, None, error)
    rc = data.get("rc")
    ended_at = data.get("ended_at")
    if isinstance(rc, bool) or not isinstance(rc, int):
        LOG.warning("exit.json refused (invalid rc): %s", Path(bg_dir).name)
        return ExitRead(READ_INVALID, None, "invalid rc")
    if ended_at is None:
        ended_ts = 0.0
    elif isinstance(ended_at, bool) or not isinstance(ended_at, (int, float)):
        LOG.warning("exit.json refused (invalid ended_at): %s", Path(bg_dir).name)
        return ExitRead(READ_INVALID, None, "invalid ended_at")
    else:
        ended_ts = float(ended_at)
    return ExitRead(READ_OK, ExitInfo(rc=rc, ended_at=ended_ts))


def read_exit_steady(bg_dir: Path | str) -> ExitRead:
    """``read_exit`` with brief retries for transient visibility delays while ``bg_dir`` exists."""
    folder = Path(bg_dir)
    result = read_exit(folder)
    for pause in READ_PAUSES:
        if result.status == READ_OK or result.status in UNSAFE_READ_STATUSES or not folder.is_dir():
            return result
        time.sleep(pause)
        result = read_exit(folder)
    return result


def write_seen_mark(task_dir: Path | str, bg_id: str, rc: int | None = None) -> Path:
    """Record inside the current turn's run directory that this turn already saw ``bg_id`` exit."""
    folder = run_bg_dir(task_dir, bg_id)
    ensure_private_dir(folder)
    target = folder / SEEN_FILE
    payload = {"schema_version": 1, "id": bg_id, "seen_at": time.time(), "rc": rc}
    write_json(target, payload, ensure_ascii=False)
    return target


def read_seen_mark(bg_dir: Path | str) -> SeenMark | None:
    """Safely read ``<bg_dir>/seen.json``; None when absent or invalid."""
    status, data, _ = _read_safe_object(Path(bg_dir) / SEEN_FILE, MAX_JSON_BYTES, "seen.json")
    if status != READ_OK or data is None:
        return None
    bg_id = data.get("id")
    seen_at = data.get("seen_at")
    rc = data.get("rc")
    if (not valid_id(bg_id) or isinstance(seen_at, bool) or not isinstance(seen_at, (int, float))
            or (rc is not None and (isinstance(rc, bool) or not isinstance(rc, int)))):
        LOG.warning("seen.json refused (invalid schema): %s", Path(bg_dir).name)
        return None
    return SeenMark(id=str(bg_id), seen_at=float(seen_at), rc=rc)


def write_stop_mark(task_dir: Path | str, bg_id: str, stopped: bool, pending_bridge: bool, note: str = "") -> Path:
    """Record inside the current turn's run directory that ``bg_id`` was stopped or requested for Bridge-side stop."""
    folder = run_bg_dir(task_dir, bg_id)
    ensure_private_dir(folder)
    target = folder / STOP_FILE
    payload = {
        "schema_version": 1,
        "id": bg_id,
        "requested_at": time.time(),
        "stopped": bool(stopped),
        "pending_bridge": bool(pending_bridge),
        "note": str(note or ""),
    }
    write_json(target, payload, ensure_ascii=False)
    return target


def read_stop_mark(bg_dir: Path | str) -> StopMark | None:
    """Safely read ``<bg_dir>/stop.json``; None when absent or invalid."""
    status, data, _ = _read_safe_object(Path(bg_dir) / STOP_FILE, MAX_JSON_BYTES, "stop.json")
    if status != READ_OK or data is None:
        return None
    bg_id = data.get("id")
    requested_at = data.get("requested_at")
    if not valid_id(bg_id) or isinstance(requested_at, bool) or not isinstance(requested_at, (int, float)):
        LOG.warning("stop.json refused (invalid schema): %s", Path(bg_dir).name)
        return None
    return StopMark(
        id=str(bg_id),
        requested_at=float(requested_at),
        stopped=bool(data.get("stopped", False)),
        pending_bridge=bool(data.get("pending_bridge", False)),
        note=str(data.get("note") or ""),
    )


def write_unwatch_mark(task_dir: Path | str, bg_id: str) -> Path:
    """Record inside the current turn's run directory that external watch ``bg_id`` was cancelled without signalling."""
    folder = run_bg_dir(task_dir, bg_id)
    ensure_private_dir(folder)
    target = folder / UNWATCH_FILE
    payload = {"schema_version": 1, "id": bg_id, "unwatched_at": time.time()}
    write_json(target, payload, ensure_ascii=False)
    return target


def read_unwatch_mark(bg_dir: Path | str) -> UnwatchMark | None:
    """Safely read ``<bg_dir>/unwatch.json``; None when absent or invalid."""
    status, data, _ = _read_safe_object(Path(bg_dir) / UNWATCH_FILE, MAX_JSON_BYTES, "unwatch.json")
    if status != READ_OK or data is None:
        return None
    bg_id = data.get("id")
    unwatched_at = data.get("unwatched_at")
    if not valid_id(bg_id) or isinstance(unwatched_at, bool) or not isinstance(unwatched_at, (int, float)):
        LOG.warning("unwatch.json refused (invalid schema): %s", Path(bg_dir).name)
        return None
    return UnwatchMark(id=str(bg_id), unwatched_at=float(unwatched_at))


def scan_turn_bg(task_dir: Path | str) -> TurnBgSnapshot:
    """Safely scan ``<task_dir>/bg/*/`` for newly started commands, seen marks, stop marks and unwatch marks."""
    root = run_bg_root(task_dir)
    if root.is_symlink():
        LOG.warning("turn bg root refused (symlink): %s", root)
        return TurnBgSnapshot()
    if not root.is_dir():
        return TurnBgSnapshot()
    started: list[BgCommand] = []
    seen_ids: list[str] = []
    stop_marks: list[StopMark] = []
    unwatched_ids: list[str] = []
    try:
        entries = sorted(os.scandir(root), key=lambda entry: entry.name)
    except OSError as exc:
        LOG.warning("turn bg scan failed (%s): %s", type(exc).__name__, root)
        return TurnBgSnapshot()
    for entry in entries:
        if not valid_id(entry.name) or not entry.is_dir(follow_symlinks=False):
            continue
        folder = Path(entry.path)
        meta = read_bg_meta(folder)
        if meta.status == READ_OK and meta.item is not None:
            if meta.item.id == entry.name:
                item = meta.item
                if item.kind == KIND_MANAGED and item.pgid <= 0:
                    pgid = read_pgid(folder)
                    if pgid > 0:
                        item = dataclasses.replace(item, pgid=pgid)
                started.append(item)
            else:
                LOG.warning("bg.json id mismatch: dir=%s id=%s", entry.name, meta.item.id)
        seen = read_seen_mark(folder)
        if seen is not None and seen.id == entry.name:
            seen_ids.append(seen.id)
        stop = read_stop_mark(folder)
        if stop is not None and stop.id == entry.name:
            stop_marks.append(stop)
        unwatch = read_unwatch_mark(folder)
        if unwatch is not None and unwatch.id == entry.name:
            unwatched_ids.append(unwatch.id)
    return TurnBgSnapshot(started=tuple(started), seen_ids=tuple(seen_ids),
                          stop_marks=tuple(stop_marks), unwatched_ids=tuple(unwatched_ids))


def classify_exit(kind: str, exit_read: ExitRead, rebooted: bool = False) -> tuple[str, str, int | None, float | None]:
    """Fail-closed classification of a vanished command: returns ``(state, end_reason, rc, ended_at)``.

    A vanished managed command whose ``exit.json`` is missing, unsafe, oversized, or corrupted ALWAYS resolves to
    ``STATE_ABNORMAL`` with ``rc=None`` and an explicit abnormal reason — never ``rc=0``.
    """
    if rebooted:
        return STATE_ABNORMAL, END_REBOOTED, None, None
    if kind == KIND_WATCH:
        return STATE_EXITED, END_WATCH_GONE, None, None
    if exit_read.status == READ_OK and exit_read.info is not None:
        rc = exit_read.info.rc
        ended_at = exit_read.info.ended_at or None
        return STATE_EXITED, (END_OK if rc == 0 else END_NONZERO), rc, ended_at
    if exit_read.status == READ_MISSING:
        return STATE_ABNORMAL, END_WRAPPER_KILLED, None, None
    if exit_read.status in UNSAFE_READ_STATUSES:
        return STATE_ABNORMAL, END_EXIT_UNSAFE, None, None
    return STATE_ABNORMAL, END_EXIT_CORRUPT, None, None


def likely_signal(rc: int | None) -> int | None:
    """Best-effort signal number from a bash ``$?`` exit code (129..192 -> ``rc - 128``), else None."""
    if rc is None or isinstance(rc, bool) or not (129 <= rc <= 192):
        return None
    return rc - 128


def describe_end(state: str, end_reason: str, rc: int | None) -> str:
    """Short Chinese status phrase for a 长命令 state/end_reason/rc."""
    if state == STATE_RUNNING:
        return "在跑"
    if state == STATE_STOPPED or end_reason == END_STOPPED:
        return "已停止"
    if state == STATE_ABNORMAL:
        return f"异常结束（{END_REASON_WORDS.get(end_reason, '未留下有效退出记录')}）"
    if end_reason == END_WATCH_GONE:
        return END_REASON_WORDS[END_WATCH_GONE]
    if rc is not None:
        sig = likely_signal(rc)
        if sig is not None:
            return f"退出码 {rc}（多半是被信号 {sig} 杀掉）"
        return f"退出码 {rc}"
    return END_REASON_WORDS.get(end_reason, "已结束")


def topic_path(state_dir: Path | str, topic_id: str) -> Path:
    """Bridge-owned record path ``<state_dir>/bg/<topic_id>.json``."""
    return Path(state_dir) / FOLDER / f"{topic_id}.json"


def _parse_topic_record(topic_id: str, data: dict) -> TopicBgRecord:
    if not data or data.get("topic_id") != topic_id:
        return TopicBgRecord(topic_id=str(topic_id))
    raw_items = data.get("items")
    parsed: list[BgCommand] = []
    if isinstance(raw_items, list):
        for entry in raw_items:
            item = BgCommand.from_dict(entry)
            if item is not None:
                parsed.append(item)
    updated_at = data.get("updated_at")
    ts = float(updated_at) if isinstance(updated_at, (int, float)) and not isinstance(updated_at, bool) else 0.0
    return TopicBgRecord(topic_id=str(topic_id), chat_id=str(data.get("chat_id") or ""),
                         items=tuple(parsed), updated_at=ts)


def read_topic_record(state_dir: Path | str, topic_id: str) -> TopicBgRecord:
    """Read ``<state_dir>/bg/<topic_id>.json``; returns an empty record when absent or unreadable."""
    return _parse_topic_record(str(topic_id), read_object(topic_path(state_dir, topic_id)))


def all_topic_records(state_dir: Path | str) -> list[TopicBgRecord]:
    """Read every topic's 长命令 record under ``<state_dir>/bg/``."""
    folder = Path(state_dir) / FOLDER
    try:
        names = [Path(name).stem for name in file_cache.names(folder)]
    except OSError:
        return []
    found = [record for record in (read_topic_record(state_dir, name) for name in names) if record.items]
    return sorted(found, key=lambda rec: min(item.started_at for item in rec.items))


def change_topic_record(state_dir: Path | str, topic_id: str, edit) -> TopicBgRecord | None:
    """Atomically update ``<state_dir>/bg/<topic_id>.json`` under ``resource_lock("bg", topic_id)``.

    Reads via ``read_for_write`` so an unreadable file on disk refuses to overwrite existing records.
    ``edit(current_record)`` returns a ``TopicBgRecord`` to write, or ``None`` (or empty ``items``) to remove the file.
    """
    target = topic_path(state_dir, topic_id)
    with resource_lock("bg", topic_id):
        current = _parse_topic_record(str(topic_id), read_for_write(target))
        updated = edit(current)
        if updated is None or not updated.items:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
            return None
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = dataclasses.replace(updated, updated_at=time.time()).to_dict()
        write_json(target, payload, ensure_ascii=False)
        return updated


def log_activity(path: Path | str, now: float | None = None) -> LogActivity:
    """Inspect a log file's size and last-write age using ONLY ``os.stat`` (never opens or reads log contents)."""
    if not path or not str(path).strip():
        return LogActivity(exists=False)
    try:
        info = os.stat(path)
    except OSError:
        return LogActivity(exists=False)
    if not stat.S_ISREG(info.st_mode):
        return LogActivity(exists=False)
    now_ts = time.time() if now is None else float(now)
    return LogActivity(exists=True, size_bytes=info.st_size, mtime=info.st_mtime, age_seconds=max(0.0, now_ts - info.st_mtime))


def format_size(size_bytes: int) -> str:
    """Human-readable byte size (e.g. ``12.3 MB``)."""
    size = max(0, int(size_bytes))
    if size < 1024:
        return f"{size} B"
    value = float(size)
    for unit in ("KB", "MB", "GB", "TB"):
        value /= 1024.0
        if value < 1024.0 or unit == "TB":
            return f"{value:.1f} {unit}"
    return f"{size} B"


def format_age(age_seconds: float | None) -> str:
    """Human-readable elapsed age in Chinese (e.g. ``18 分钟前``)."""
    if age_seconds is None:
        return "未知"
    secs = max(0, int(age_seconds))
    if secs < 5:
        return "刚刚"
    if secs < 60:
        return f"{secs} 秒前"
    if secs < 3600:
        return f"{secs // 60} 分钟前"
    if secs < 86400:
        return f"{secs // 3600} 小时前"
    return f"{secs // 86400} 天前"


def format_log_activity(activity: LogActivity) -> str:
    """One-line Chinese summary of a log file's stat metadata."""
    if not activity.exists:
        return "日志文件不存在"
    return f"{format_size(activity.size_bytes)}，最后写入 {format_age(activity.age_seconds)}"


def probe_identity(item: BgCommand, current_boot: str | None = None) -> tuple[bool, bool]:
    """Check whether ``item``'s recorded process identity is still alive on this boot: returns ``(alive, rebooted)``."""
    try:
        boot = procfs.boot_id() if current_boot is None else current_boot
    except OSError:
        boot = ""
    if item.boot_id and boot and item.boot_id != boot:
        return False, True
    info = procfs.stat(item.pid)
    if info is None or info.state == "Z" or str(info.start_ticks) != item.start_ticks:
        return False, False
    try:
        if os.stat(f"/proc/{item.pid}").st_uid != os.getuid():
            return False, False
    except OSError:
        return False, False
    return True, False


def refresh_item(item: BgCommand, current_boot: str | None = None) -> BgCommand:
    """Refresh a running ``BgCommand`` against ``/proc`` and its ``exit.json`` (fail-closed)."""
    if item.state != STATE_RUNNING:
        return item
    alive, rebooted = probe_identity(item, current_boot)
    if alive:
        if item.kind == KIND_MANAGED and item.pgid <= 0 and item.task_dir:
            pgid = read_pgid(run_bg_dir(item.task_dir, item.id))
            if pgid > 0:
                return dataclasses.replace(item, pgid=pgid)
        return item
    if item.kind == KIND_WATCH:
        state, reason, rc, ended_at = classify_exit(KIND_WATCH, ExitRead(READ_MISSING), rebooted=rebooted)
        return dataclasses.replace(item, state=state, end_reason=reason, rc=rc, ended_at=ended_at)
    exit_read = read_exit_steady(run_bg_dir(item.task_dir, item.id)) if item.task_dir else ExitRead(READ_MISSING)
    state, reason, rc, ended_at = classify_exit(KIND_MANAGED, exit_read, rebooted=rebooted)
    return dataclasses.replace(item, state=state, end_reason=reason, rc=rc, ended_at=ended_at)


def normalize_task_dir(path: Path | str) -> Path:
    """Canonical path for comparing ``runs/<key>`` directories across symlinks and relative forms."""
    target = Path(path)
    try:
        return target.resolve()
    except OSError:
        return target.absolute()


def active_turn_commands(task_dir: Path | str, current_boot: str | None = None) -> list[BgCommand]:
    """Running 长命令 started in ``task_dir`` that were not seen/stopped/unwatched and whose identity is still alive."""
    snap = scan_turn_bg(task_dir)
    if not snap.started:
        return []
    seen_set = set(snap.seen_ids)
    stopped_set = {mark.id for mark in snap.stop_marks if mark.stopped or mark.pending_bridge}
    unwatched_set = set(snap.unwatched_ids)
    try:
        boot = procfs.boot_id() if current_boot is None else current_boot
    except OSError:
        boot = ""
    active: list[BgCommand] = []
    for item in snap.started:
        if (item.state != STATE_RUNNING or item.seen or item.stopped
                or item.id in seen_set or item.id in stopped_set or item.id in unwatched_set):
            continue
        alive, _ = probe_identity(item, boot)
        if alive:
            active.append(item)
    return active


def managed_sessions(items: Iterable[BgCommand]) -> set[int]:
    """Session IDs (wrapper PID == SID) of live managed 长命令 in ``items``, for leftover-scan exclusion."""
    sessions: set[int] = set()
    for item in items:
        if item.kind != KIND_MANAGED:
            continue
        info = procfs.stat(item.pid)
        if info is not None and info.state != "Z" and info.session == item.pid:
            sessions.add(item.pid)
    return sessions


def watched_pids(items: Iterable[BgCommand]) -> set[int]:
    """Verified PIDs of live external ``watch`` commands in ``items``, for leftover-scan exclusion."""
    pids: set[int] = set()
    for item in items:
        if item.kind != KIND_WATCH:
            continue
        info = procfs.stat(item.pid)
        if info is not None and info.state != "Z" and str(info.start_ticks) == item.start_ticks:
            pids.add(item.pid)
    return pids


def active_run_dirs(state_dir: Path | str) -> set[Path]:
    """Canonical ``runs/<key>`` directories referenced by at least one running 长命令 in Bridge's topic records."""
    protected: set[Path] = set()
    for record in all_topic_records(state_dir):
        for item in record.items:
            if item.state == STATE_RUNNING and not item.seen and not item.stopped and item.task_dir:
                protected.add(normalize_task_dir(item.task_dir))
    return protected


def _group_members(pgid: int) -> list[tuple[int, procfs.Stat]]:
    """Live non-zombie processes of this user currently belonging to process group ``pgid``."""
    uid = os.getuid()
    members: list[tuple[int, procfs.Stat]] = []
    try:
        entries = list(os.scandir("/proc"))
    except OSError:
        return members
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        info = procfs.stat(pid)
        if info is None or info.state == "Z" or info.pgrp != pgid:
            continue
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
        except OSError:
            continue
        members.append((pid, info))
    return members


def verify_stop_target(item: BgCommand) -> StopVerification:
    """Verify all 4 ownership invariants before signalling ``item``'s command process group.

    1. ``item`` is managed (never signal external ``watch`` processes).
    2. Wrapper process identity (``pid``, ``start_ticks``, ``boot_id``, uid) matches and is live.
    3. Wrapper process is a session leader (``session == pid``) and its ``/proc/<pid>/environ`` carries
       ``COVEY_TASK_DIR=<item.task_dir>``.
    4. Target command ``pgid`` is distinct from wrapper/caller and every live process in ``pgid`` belongs to wrapper's
       session.
    """
    if item.kind != KIND_MANAGED:
        return StopVerification(ok=False, reason="外部进程（watch）不提供停掉信号")
    alive, rebooted = probe_identity(item)
    if not alive:
        return StopVerification(ok=False, already_exited=True,
                                reason="机器已重启，进程已不在" if rebooted else "进程已结束")
    wrapper = procfs.stat(item.pid)
    if wrapper is None or wrapper.state == "Z":
        return StopVerification(ok=False, already_exited=True, reason="进程已结束")
    if wrapper.session != item.pid:
        return StopVerification(ok=False, reason="外层进程不是会话首进程，拒绝发信号")
    if not item.task_dir:
        return StopVerification(ok=False, reason="记录缺少运行目录，拒绝发信号")
    try:
        raw_env = Path(f"/proc/{item.pid}/environ").read_bytes()
    except PermissionError:
        return StopVerification(ok=False, permission_denied=True, reason="当前权限无法读取跨轮进程环境")
    except FileNotFoundError:
        return StopVerification(ok=False, already_exited=True, reason="进程已结束")
    except OSError as exc:
        return StopVerification(ok=False, reason=f"读取进程环境异常（{type(exc).__name__}）")
    expected_dir = str(Path(item.task_dir).absolute())
    markers = {f"{name}={expected_dir}".encode() for name in (TASK_DIR_ENV, OLD_TASK_DIR_ENV)}
    if not markers.intersection(raw_env.split(b"\0")):
        return StopVerification(ok=False, reason="外层进程环境变量与运行目录不匹配，拒绝发信号")
    pgid = item.pgid or read_pgid(run_bg_dir(item.task_dir, item.id))
    if pgid <= 0:
        return StopVerification(ok=False, reason="未找到命令进程组号")
    if pgid == item.pid or pgid == os.getpgrp():
        return StopVerification(ok=False, reason="目标进程组号异常，拒绝发信号")
    members = _group_members(pgid)
    if not members:
        return StopVerification(ok=False, already_exited=True, reason="命令进程组已结束")
    if any(info.session != item.pid for _, info in members):
        return StopVerification(ok=False, reason="目标进程组不属于该长命令会话，拒绝发信号")
    return StopVerification(ok=True, pgid=pgid)


def stop_process_group(pgid: int, session_id: int, grace: float = STOP_GRACE) -> StopOutcome:
    """Stop command process group ``pgid`` within ``session_id``: SIGTERM, wait up to ``grace`` s, then SIGKILL."""
    def still_in_session() -> bool:
        return any(info.session == session_id for _, info in _group_members(pgid))

    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        return StopOutcome(stopped=True, already_exited=True)
    except PermissionError:
        return StopOutcome(stopped=False, permission_denied=True, error="permission denied")
    except OSError as exc:
        return StopOutcome(stopped=False, error=f"{type(exc).__name__}: {exc}")

    deadline = time.monotonic() + max(0.0, float(grace))
    while time.monotonic() < deadline:
        if not still_in_session():
            return StopOutcome(stopped=True, forced=False)
        time.sleep(0.1)

    if not still_in_session():
        return StopOutcome(stopped=True, forced=False)

    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        return StopOutcome(stopped=True, forced=False)
    except PermissionError:
        return StopOutcome(stopped=False, permission_denied=True, error="permission denied")
    except OSError as exc:
        return StopOutcome(stopped=False, error=f"{type(exc).__name__}: {exc}")

    kill_deadline = time.monotonic() + KILL_WAIT
    while time.monotonic() < kill_deadline:
        if not still_in_session():
            return StopOutcome(stopped=True, forced=True)
        time.sleep(0.05)
    return StopOutcome(stopped=not still_in_session(), forced=True)
