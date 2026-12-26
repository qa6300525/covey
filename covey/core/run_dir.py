"""The run directory of a job handed to a task runner, ``<state>/runs/<job>/`` (app/detached.py).

Every release's Bridge and task runner read and write these names, so they are defined here once and
never change. The Bridge writes handoff.json (the job and its arguments), runner.json (the runner's
process identity, written again by the runner) and inbox/ (clicks, supplements and answers it
forwards); the runner writes wake.json (where to signal an inbox write), acks/ (its answers to the
inbox), requests/ (continuations it asks for), done.json (its job has ended, uploads may remain) and
exit.json, and the Bridge answers its requests in replies/. Each message is one JSON file named by its
op id, ``<time_ns>-<hex8>``, read once, oldest first. A job waiting for its turn is kept in
``<state>/queued/<job>.json``.
"""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import logging
import os
import re
import secrets
import signal
import threading
import time
from pathlib import Path

from covey.core import timing
from covey.core.file_lock import open_lock
from covey.core.jobs import job_path, running_job_records
from covey.core.locks import direct_file_lock
from covey.core.statuses import RUNNING
from covey.core.process import owned_state, process_identity
from covey.core.state import claim_once, read_json, write_json

_log = logging.getLogger(__name__)

RUNS = "runs"
QUEUED = "queued"
HANDOFF = "handoff.json"
RUNNER = "runner.json"
WAKE = "wake.json"
STOP_WAKE = "stop-signal.json"
DONE = "done.json"
EXIT = "exit.json"
LOG = "runner.log"
INBOX = "inbox"
ACKS = "acks"
REQUESTS = "requests"
REPLIES = "replies"
TAKING = ".taking"  # The suffix of a message its reader has claimed (``take``).
WITHDRAWN = ".withdrawn"  # And of one its sender took back (``withdraw``).
OP = re.compile(r"[0-9]+-[0-9a-f]+")
# A read of a run directory's file that fails (OSError, or JSON cut short: ValueError) while the directory is there is
# made again after each of these pauses (read_steady): on ByteFuse a read of runner.json that met another process
# replacing it failed for a moment, and the Bridge took the runner it had just handed a job for dead and started a
# second one for the same job (T740). A directory that is not there is not waited for.
READ_PAUSES = (0.01, 0.04)
# A task runner holds its run directory's lock (flock on runner.lock, through core/file_lock.py open_lock, so in
# COVEY_LOCK_ROOT when that is set) from taking its handoff to its exit, and the OS lets go of it when the runner ends
# however it ends. A second runner of the same job finds it held and runs nothing (hold_run_lock); the Bridge asks it
# last in runner_here, so a runner whose runner.json and wake.json cannot be read for a while is still alive to it
# (T814: a Bridge that took a live runner for gone started a second one, and both wrote the job's card). Runners of
# releases before it hold no lock: for them the two files alone answer, as before.
RUN_LOCK = "runner.lock"
# How long a runner tries for the lock before it leaves the job to the one that holds it. A Bridge's look at the lock
# (run_lock_held) holds it for a moment only; a runner that has the job holds it for the whole job.
RUN_LOCK_WAIT = 3.0
_BUSY = {errno.EAGAIN, errno.EWOULDBLOCK, errno.EACCES}
_held: dict = {}  # The run directories whose lock this process holds (absolute path -> descriptor).
# The signal that a runner's inbox has something (wake_runner): read now, not at the next look.
WAKE_SIGNAL = signal.SIGUSR1
# Emergency in-memory stop signal when the inbox disk path is stalled; sent only when STOP_WAKE (or legacy wake.json) advertises STOP_SIGNAL_CAP.
STOP_SIGNAL = signal.SIGUSR2
STOP_SIGNAL_CAP = "stop_signal"


def _stem(state_dir: Path, key: str) -> str:
    return job_path(Path(state_dir), key).stem


def run_dir(state_dir: Path, key: str) -> Path:
    """Absolute: a runner's argv names its run directory so (runner_alive)."""
    return (Path(state_dir) / RUNS / _stem(state_dir, key)).absolute()


def queued_path(state_dir: Path, key: str) -> Path:
    return Path(state_dir) / QUEUED / (_stem(state_dir, key) + ".json")


def read_steady(path: Path):
    """``read_json(path)``, made again after each of READ_PAUSES while it fails and ``path``'s directory is there; what the
    last one raised is raised."""
    path = Path(path)
    for pause in READ_PAUSES:
        try:
            return read_json(path)
        except (OSError, ValueError):
            if not path.parent.is_dir():
                raise
        time.sleep(pause)
    return read_json(path)


def runner_info(directory: Path) -> dict | None:
    """What runner.json says (read_steady); None when it cannot be read."""
    try:
        return read_steady(Path(directory) / RUNNER)
    except (OSError, ValueError):
        return None


_VERIFIED_RUNNERS: set[tuple[int, str, str, str]] = set()


def names_alive(directory: Path, info) -> bool:
    """``info`` (runner.json's, or wake.json's) names a live process of this user, by its pid, start time and boot,
    that has ``directory`` as one argument."""
    pid = info.get("pid") if isinstance(info, dict) else None
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    abs_dir = str(Path(directory).absolute())
    if not os.path.isdir("/proc"):
        cache_key = (pid, str(info.get("start_ticks") or ""), str(info.get("boot_id") or ""), abs_dir)
        try:
            os.kill(pid, 0)
        except OSError:
            _VERIFIED_RUNNERS.discard(cache_key)
            return False
        identity = process_identity(pid)
        if not identity:
            if cache_key in _VERIFIED_RUNNERS:
                from covey.core import procfs
                if procfs.is_zombie_or_gone(pid) is None:
                    return True
                _VERIFIED_RUNNERS.discard(cache_key)
            return False
        if any(identity.get(k) != info.get(k) for k in ("start_ticks", "boot_id")):
            _VERIFIED_RUNNERS.discard(cache_key)
            return False
        if cache_key in _VERIFIED_RUNNERS:
            return True
        from covey.core import procfs
        args = procfs.pid_args(pid)
        if not (args and abs_dir in args):
            return False
        if len(_VERIFIED_RUNNERS) >= 512:
            _VERIFIED_RUNNERS.clear()
        _VERIFIED_RUNNERS.add(cache_key)
        return True
    identity = process_identity(pid)
    if not identity or any(identity.get(k) != info.get(k) for k in ("start_ticks", "boot_id")):
        return False
    try:
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return abs_dir.encode() in argv


def runner_alive(directory: Path) -> bool:
    """The task runner recorded in this run directory's runner.json (read as runner_info does) is still the same live process."""
    return names_alive(directory, runner_info(directory))


def runner_here(directory: Path, *, patient: bool = True) -> bool:
    """A live task runner holds ``directory``: the one its runner.json names (runner_alive), else the one its wake.json does
    (a runner writes its identity there once it serves its inbox, app/runner_ipc.py accept_wake), read once, else one
    holds its run lock (run_lock_held). Asked where a wrong no starts a second runner of a job or settles a live one's
    (app/detached.py, app/runner_spawn.py start_runner, app/runner_ipc.py runner_for): two files and a lock, so a read of
    the files that fails still leaves the lock, which no file read decides. ``patient`` False: runner.json is read once
    too, for a directory where its absence is the rule (a prestarted runner's, before its handoff)."""
    info = runner_info(directory) if patient else _read_once(Path(directory) / RUNNER)
    return (names_alive(directory, info) or names_alive(directory, _read_once(Path(directory) / WAKE))
            or run_lock_held(directory))


def runner_gone(directory: Path) -> bool:
    """The task runner ``directory`` names has ended: runner.json, else wake.json, names one, and runner_here says none
    holds the directory now. False when neither names one: nothing says there was a runner to end, and a wrong yes refuses
    words a runner would have taken."""
    info = runner_info(directory) or _read_once(Path(directory) / WAKE)  # Waited for here: not once more below.
    return bool(info) and not (names_alive(directory, info) or runner_here(directory, patient=False))


def hold_run_lock(directory: Path, wait: float | None = None):
    """In a task runner that has its handoff, before it writes anything of the job: take ``directory``'s run lock and hold
    it until release_run_lock (or the process's end). True when held; False when another process held it all ``wait``
    seconds (RUN_LOCK_WAIT): a runner of this job runs it, and this one must run nothing and change nothing there; None
    when no lock can be taken there (its file cannot be made, or the filesystem refuses locks), and the runner goes on as
    runners did before the lock."""
    key = str(Path(directory).absolute())
    if key in _held:
        return True
    try:
        fd = open_lock(Path(key) / RUN_LOCK)
    except (OSError, ValueError):
        return None
    deadline = time.monotonic() + (RUN_LOCK_WAIT if wait is None else wait)
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if exc.errno in _BUSY and time.monotonic() < deadline:
                time.sleep(0.02)
                continue
            os.close(fd)
            return False if exc.errno in _BUSY else None
        _held[key] = fd
        return True


def release_run_lock(directory: Path) -> None:
    """The runner is done with ``directory``: its run lock goes (the process's end would let go of it as well)."""
    fd = _held.pop(str(Path(directory).absolute()), None)
    if fd is not None:
        os.close(fd)


def run_lock_held(directory: Path) -> bool:
    """A task runner holds ``directory``'s run lock (hold_run_lock): True when this process does, or another refuses it a
    shared lock now. False when no lock file is there (no runner of a release with the lock was started there) or it
    cannot be asked. This process never opens a lock it holds: on NFS a lock is the process's, and closing another
    descriptor of the file would let go of it."""
    key = str(Path(directory).absolute())
    if key in _held:
        return True
    try:
        fd = open_lock(Path(key) / RUN_LOCK, create=False)
    except (OSError, ValueError):
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError as exc:
        return exc.errno in _BUSY
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def _read_once(path: Path):
    try:
        return read_json(path)
    except (OSError, ValueError):
        return None


def argv_dirs(root: Path) -> set[str] | None:
    """The names ``n`` for which a process of this user has ``<root>/n`` as one whole argument: the only run
    directories runner_alive can say yes to, as it looks for the directory in the argv of the process its
    runner.json names (that process must be this user's). One read of /proc per process and none under ``root``:
    reading every runner.json took 3-8 s on NAS for 1700 run directories, several times at each start (T648).
    None when /proc cannot be listed (no procfs): then every directory is asked."""
    prefix = str(Path(root).absolute()).encode() + b"/"
    try:
        pids = [name for name in os.listdir("/proc") if name.isdigit()]
    except FileNotFoundError:
        from covey.core import procfs
        argvs = procfs.user_argvs()
        if argvs is None:
            return None
        str_prefix = str(Path(root).absolute()) + "/"
        names = set()
        for line in argvs:
            pos = 0
            while (idx := line.find(str_prefix, pos)) != -1:
                if idx == 0 or line[idx - 1].isspace() or line[idx - 1] in ("=", '"', "'"):
                    rest = line[idx + len(str_prefix):]
                    name = rest.split(None, 1)[0].rstrip("\"'") if rest and not rest[0].isspace() else ""
                    if name and "/" not in name:
                        names.add(name)
                pos = idx + len(str_prefix)
        return names
    except OSError:
        return None
    uid, names = os.getuid(), set()
    for pid in pids:
        try:
            if os.stat(f"/proc/{pid}").st_uid != uid:
                continue
            with open(f"/proc/{pid}/cmdline", "rb") as file:
                argv = file.read().split(b"\0")
        except OSError:
            continue
        for arg in argv:
            name = arg[len(prefix):] if arg.startswith(prefix) else b""
            if name and b"/" not in name:
                names.add(name.decode(errors="surrogateescape"))
    return names


def _asked(root: Path, alive) -> list[Path]:
    """The entries of ``root`` to ask ``alive`` about: with runner_alive or runner_here only those argv_dirs names (a
    runner that holds a run lock has its run directory in its argv too), by name; with another test (a caller's or a
    test's), every one, as before argv_dirs."""
    named = argv_dirs(root) if alive in (runner_alive, runner_here) else None
    if named is not None:
        return [root / name for name in sorted(named)]
    return sorted(root.iterdir()) if root.is_dir() else []


def live_dirs(state_dir: Path, alive=runner_alive) -> list[Path]:
    """The run directories whose task runner is alive (``alive``; the Bridge's start asks runner_here), absolute, by name:
    those a Bridge adopts at its start."""
    return [directory for directory in (entry.absolute() for entry in _asked(Path(state_dir) / RUNS, alive))
            if directory.is_dir() and alive(directory)]


def live_keys(state_dir: Path, alive=runner_alive) -> set:
    """Job keys whose task runner is alive, whichever bridge started it."""
    keys = set()
    for directory in _asked(Path(state_dir) / RUNS, alive):
        info = runner_info(directory)
        if info and info.get("key") and alive(directory):
            keys.add(info["key"])
    return keys



def restart_blockers(state_dir: Path, live: set) -> list:
    """Unfinished jobs a bridge restart would interrupt now: those without a live task
    runner (``live``, from live_keys), other than queued jobs saved for the next bridge.
    Empty means a deploy can go ahead."""
    blockers = []
    for record in running_job_records(Path(state_dir)):
        key = str(record.get("key") or "")
        if record.get("status") not in RUNNING or key in live:
            continue
        if record.get("status") == "queued" and key and queued_path(state_dir, key).exists():
            continue
        if record.get("status") == "cancel_requested":
            continue  # Stopped, and no runner has it: a restart interrupts nothing (one never started).
        blockers.append({"key": key, "job_id": record.get("job_id"), "status": record.get("status")})
    return blockers


RESTART_GATE = "restart-gate.json"
RESTART_GATE_TTL = 60.0
RESTART_GATE_WAIT = 10.0

PENDING_INTENTS = "pending-intents"
INTENT_MAX_AGE = 180.0
UNCERTAIN_RETENTION = 7 * 86400.0


class UncertainIntentError(RuntimeError):
    """Raised when an admission/send key already has an uncertain prior attempt (never auto-resent)."""


class RestartGateBlockedError(RuntimeError):
    """Raised when an entry is blocked by an active Manager restart gate before external I/O starts."""


class RestartGateBlockedValueError(RestartGateBlockedError, ValueError):
    """RestartGateBlockedError that also satisfies ValueError callers (e.g. card click toast handlers)."""


_active_intents = threading.local()


def _intent_stack() -> list["InflightIntent"]:
    stack = getattr(_active_intents, "stack", None)
    if stack is None:
        stack = []
        _active_intents.stack = stack
    return stack


@contextlib.contextmanager
def track_intent(intent: "InflightIntent | None"):
    """Track an active ``InflightIntent`` on this thread so nested ``mark_io_started()`` propagates outward."""
    if intent is None:
        yield None
        return
    stack = _intent_stack()
    stack.append(intent)
    try:
        yield intent
    finally:
        for idx in range(len(stack) - 1, -1, -1):
            if stack[idx] is intent:
                stack.pop(idx)
                break


def pending_intents_dir(state_dir: Path) -> Path:
    return Path(state_dir) / PENDING_INTENTS


def pending_intent_path(state_dir: Path, kind: str, key: str) -> Path:
    digest = hashlib.sha256(f"{kind}\0{key}".encode("utf-8", errors="replace")).hexdigest()[:32]
    return pending_intents_dir(state_dir) / f"{digest}.json"


class InflightIntent:
    """Handle for one in-flight Bridge admission/send operation recorded under ``<state>/pending-intents/``.

    Written inside ``restart_gate_lock`` before external Feishu/runner I/O begins so Manager's
    ``restart_refusals`` always sees in-flight work even outside the lock. If the process exits before
    ``commit()``/``abort()`` (e.g. before a Feishu card acknowledgement returns), the next Bridge
    reconciles the dead ``submitting`` record to ``status="uncertain"`` (``auto_resend=False``).
    """

    def __init__(self, path: Path | None, *, state_dir: Path | None, kind: str, key: str,
                 record: dict | None = None, claim_path: Path | None = None) -> None:
        self.path = path
        self.state_dir = Path(state_dir) if state_dir is not None else None
        self.kind = kind
        self.key = str(key)
        self.record = dict(record) if isinstance(record, dict) else {}
        self.claim_path = Path(claim_path) if claim_path is not None else None
        self.io_started = False
        self.settled = False
        self.handed_off = False

    def _mark_self_io_started(self, **meta) -> None:
        self.io_started = True
        if self.path is None or self.settled:
            return
        now = time.time()
        self.record["io_started"] = True
        self.record["updated_at"] = now
        if meta:
            merged = dict(self.record.get("meta") or {})
            merged.update(meta)
            self.record["meta"] = merged
        try:
            write_json(self.path, self.record, ensure_ascii=False)
        except OSError:
            pass

    def mark_io_started(self, **meta) -> None:
        """Record that an external side effect (e.g. Feishu card/message API or runner send) is starting."""
        self._mark_self_io_started(**meta)
        for outer in list(_intent_stack()):
            if outer is not self and not outer.settled and not outer.io_started:
                outer._mark_self_io_started()

    def handoff(self) -> "InflightIntent":
        """Keep this ``submitting`` intent alive on disk across an async hop (e.g. ``after_ack``)."""
        self.handed_off = True
        return self

    def commit(self) -> None:
        """Remove this intent once durable target state is safely persisted on disk."""
        if self.settled:
            return
        self.settled = True
        if self.path is not None:
            try:
                self.path.unlink(missing_ok=True)
            except OSError:
                pass

    def abort(self) -> None:
        """Remove this intent after a clean failure where nothing could have landed (or card/record settled)."""
        self.commit()

    def rollback_claim(self) -> bool:
        """Undo a pre-I/O dedup claim and abort this intent so a restart-deferred event can replay cleanly.

        Refuses to remove the claim once ``io_started`` is True so an uncertain external send never replays.
        """
        if self.io_started:
            return False
        if self.claim_path is not None:
            try:
                self.claim_path.unlink(missing_ok=True)
            except OSError:
                pass
        self.abort()
        return True

    def mark_uncertain(self, reason: str = "") -> None:
        """Keep this intent on disk as ``status="uncertain"`` (``auto_resend=False``) — never auto-resent."""
        if self.settled:
            return
        self.settled = True
        if self.path is None:
            return
        now = time.time()
        self.record.update(
            status="uncertain",
            io_started=bool(self.io_started or self.record.get("io_started")),
            auto_resend=False,
            uncertain_at=now,
            updated_at=now,
            reason=str(reason or "interrupted_before_ack")[:200],
        )
        try:
            write_json(self.path, self.record, ensure_ascii=False)
        except OSError:
            pass


def begin_inflight_intent(state_dir: Path | None, *, kind: str, key: str, detail: str = "",
                          meta: dict | None = None, shutdown=None, wait: float | None = None,
                          allow_uncertain: bool = False) -> InflightIntent | None:
    """Atomically check ``restart_gate_active`` and record a ``submitting`` intent under ``restart_gate_lock``.

    Returns an ``InflightIntent`` handle after releasing ``restart_gate_lock`` (so Feishu I/O runs outside
    the lock while remaining visible to Manager's ``restart_refusals``), or ``None`` if a restart gate stayed
    sealed past ``wait`` / ``shutdown``. Raises ``UncertainIntentError`` if the same ``(kind, key)`` already
    has an unconfirmed prior attempt (never auto-resent).
    """
    if state_dir is None:
        return InflightIntent(None, state_dir=None, kind=kind, key=key)
    base = Path(state_dir)
    timeout = RESTART_GATE_WAIT if wait is None else float(wait)
    deadline = time.monotonic() + max(0.0, timeout)
    path = pending_intent_path(base, kind, str(key))
    while True:
        lock = _acquire_gate_lock(base)
        if lock is None:
            return InflightIntent(None, state_dir=base, kind=kind, key=key)
        try:
            if not restart_gate_active(base):
                existing = read_json(path, None)
                if isinstance(existing, dict) and not allow_uncertain:
                    st = existing.get("status")
                    if st == "uncertain":
                        raise UncertainIntentError(f"{kind} {key} 上次发送结果不确定，不会自动重发")
                    if st == "submitting":
                        proc = existing.get("process")
                        if not isinstance(proc, dict) or owned_state(proc) is False:
                            now = time.time()
                            existing.update(status="uncertain", auto_resend=False, uncertain_at=now,
                                            updated_at=now, reason="exited_before_ack")
                            write_json(path, existing, ensure_ascii=False)
                            raise UncertainIntentError(f"{kind} {key} 上次在确认前退出，结果不确定，不会自动重发")
                now = time.time()
                record = {
                    "schema_version": 1,
                    "id": path.stem,
                    "kind": str(kind),
                    "key": str(key),
                    "detail": str(detail or f"{kind} {key}")[:160],
                    "status": "submitting",
                    "io_started": False,
                    "auto_resend": False,
                    "created_at": now,
                    "updated_at": now,
                    "process": process_identity(os.getpid()),
                    **({"meta": dict(meta)} if meta else {}),
                }
                write_json(path, record, ensure_ascii=False)
                return InflightIntent(path, state_dir=base, kind=kind, key=key, record=record)
        finally:
            lock.__exit__(None, None, None)
        if shutdown is not None and shutdown.is_set():
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return None
        pause = min(0.05, remaining)
        if shutdown is not None:
            if shutdown.wait(pause):
                return None
        else:
            time.sleep(pause)


def claim_inbound_intent(state_dir: Path | None, claim_dir: Path, claim_name: str, *,
                         kind: str = "inbound", key: str = "", detail: str = "",
                         shutdown=None, wait: float | None = None) -> tuple[str, InflightIntent | None]:
    """Atomically check ``restart_gate_active``, write a dedup marker (``claim_once``), and register a
    ``submitting`` intent under ``restart_gate_lock``.

    Returns:
      - ``("blocked", None)`` when the restart gate stayed sealed (no dedup marker written).
      - ``("duplicate", None)`` when ``claim_name`` was already claimed.
      - ``("claimed", intent)`` when the dedup marker and ``submitting`` intent are both on disk so
        Manager's ``restart_refusals`` immediately sees in-flight work the moment the lock is released.
    """
    claim_path = (Path(claim_dir) / claim_name) if claim_name else None
    if state_dir is None:
        if claim_name and not claim_once(Path(claim_dir), claim_name):
            return ("duplicate", None)
        return ("claimed", InflightIntent(None, state_dir=None, kind=kind, key=key or claim_name, claim_path=claim_path))
    base = Path(state_dir)
    timeout = RESTART_GATE_WAIT if wait is None else float(wait)
    deadline = time.monotonic() + max(0.0, timeout)
    intent_key = str(key or claim_name or f"anon-{time.time_ns()}")
    path = pending_intent_path(base, kind, intent_key)
    while True:
        lock = _acquire_gate_lock(base)
        if lock is None:
            if claim_name and not claim_once(Path(claim_dir), claim_name):
                return ("duplicate", None)
            return ("claimed", InflightIntent(None, state_dir=base, kind=kind, key=intent_key, claim_path=claim_path))
        try:
            if not restart_gate_active(base):
                if claim_name and not claim_once(Path(claim_dir), claim_name):
                    return ("duplicate", None)
                now = time.time()
                record = {
                    "schema_version": 1,
                    "id": path.stem,
                    "kind": str(kind),
                    "key": intent_key,
                    "detail": str(detail or f"{kind} {intent_key}")[:160],
                    "status": "submitting",
                    "io_started": False,
                    "auto_resend": False,
                    "created_at": now,
                    "updated_at": now,
                    "process": process_identity(os.getpid()),
                }
                try:
                    write_json(path, record, ensure_ascii=False)
                except OSError:
                    if claim_path is not None:
                        try:
                            claim_path.unlink(missing_ok=True)
                        except OSError:
                            pass
                    raise
                return ("claimed", InflightIntent(path, state_dir=base, kind=kind, key=intent_key,
                                                  record=record, claim_path=claim_path))
        finally:
            lock.__exit__(None, None, None)
        if shutdown is not None and shutdown.is_set():
            return ("blocked", None)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ("blocked", None)
        pause = min(0.05, remaining)
        if shutdown is not None:
            if shutdown.wait(pause):
                return ("blocked", None)
        else:
            time.sleep(pause)


@contextlib.contextmanager
def inflight_intent(state_dir: Path | None, *, kind: str, key: str, detail: str = "",
                    meta: dict | None = None, shutdown=None, wait: float | None = None,
                    allow_uncertain: bool = False):
    """Context manager wrapping ``begin_inflight_intent``.

    Yields ``InflightIntent`` (or ``None`` when blocked by an active restart gate). If an exception unwinds
    after ``mark_io_started()`` without ``commit()``/``abort()``/``handoff()``, marks the intent ``uncertain``
    instead of deleting it; otherwise cleans up on exit unless handed off.
    """
    intent = begin_inflight_intent(
        state_dir, kind=kind, key=key, detail=detail, meta=meta,
        shutdown=shutdown, wait=wait, allow_uncertain=allow_uncertain,
    )
    try:
        with track_intent(intent):
            yield intent
    except BaseException as exc:
        if intent is not None and not intent.settled and not intent.handed_off:
            if intent.io_started:
                intent.mark_uncertain(reason=type(exc).__name__)
            else:
                intent.abort()
        raise
    else:
        if intent is not None and not intent.settled and not intent.handed_off:
            intent.commit()


def pending_intent_refusals(state_dir: Path, *, now: float | None = None) -> list[str]:
    """In-flight ``submitting`` intents owned by a live (or transiently indeterminate) Bridge process."""
    folder = pending_intents_dir(Path(state_dir))
    if not folder.is_dir():
        return []
    stamp = time.time() if now is None else float(now)
    refusals: list[str] = []
    for path in sorted(folder.glob("*.json")):
        record = read_json(path, None)
        if not isinstance(record, dict) or record.get("status") != "submitting":
            continue
        proc = record.get("process")
        alive = owned_state(proc) if isinstance(proc, dict) else False
        try:
            updated = float(record.get("updated_at") or record.get("created_at") or 0)
        except (TypeError, ValueError):
            updated = 0.0
        age = max(0.0, stamp - updated) if updated > 0 else INTENT_MAX_AGE + 1.0
        if alive is True or (alive is None and age <= INTENT_MAX_AGE):
            kind = str(record.get("kind") or "op")
            key = str(record.get("key") or path.stem)[:24]
            refusals.append(f"in-flight {kind} ({key}) is submitting and would be interrupted")
    return refusals


def reconcile_pending_intents(state_dir: Path, *, now: float | None = None) -> list[dict]:
    """Reconcile orphaned ``submitting`` intents left by an exited Bridge into ``uncertain`` (never auto-resent).

    Also transitions any associated ``owner-send/<draft_id>.json`` left in ``sending`` to ``uncertain`` so
    an interrupted owner-identity send never stays stuck in ``sending`` or auto-resends.
    """
    base = Path(state_dir)
    folder = pending_intents_dir(base)
    if not folder.is_dir():
        return []
    stamp = time.time() if now is None else float(now)
    reconciled: list[dict] = []
    for path in sorted(folder.glob("*.json")):
        record = read_json(path, None)
        if not isinstance(record, dict):
            continue
        status = record.get("status")
        if status == "submitting":
            proc = record.get("process")
            if isinstance(proc, dict) and owned_state(proc) is not False:
                continue
            record.update(
                status="uncertain",
                auto_resend=False,
                uncertain_at=stamp,
                updated_at=stamp,
                reason="exited_before_ack",
            )
            try:
                write_json(path, record, ensure_ascii=False)
            except OSError:
                continue
            reconciled.append(dict(record))
            if record.get("kind") == "owner_send":
                draft_id = str((record.get("meta") or {}).get("draft_id") or "")
                if draft_id:
                    draft_path = base / "owner-send" / f"{draft_id}.json"
                    draft = read_json(draft_path, None)
                    if isinstance(draft, dict) and draft.get("status") == "sending":
                        draft.update(status="uncertain", reason="服务在发送结果确认前退出，未自动重发",
                                     updated_at=stamp)
                        try:
                            write_json(draft_path, draft, ensure_ascii=False)
                        except OSError:
                            pass
        elif status == "uncertain":
            try:
                at = float(record.get("uncertain_at") or record.get("updated_at") or 0)
            except (TypeError, ValueError):
                at = 0.0
            if at > 0 and stamp - at > UNCERTAIN_RETENTION:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
    return reconciled


def restart_gate_path(state_dir: Path) -> Path:
    return Path(state_dir) / RESTART_GATE


def restart_gate_lock(state_dir: Path):
    """Cross-process lock ordering Manager's restart-gate open/recheck against Bridge's unprotected transitions.

    Uses ``direct_file_lock`` directly inside ``state_dir`` (ignoring COVEY_LOCK_ROOT) so Manager and Bridge
    always lock the exact same inode even when their environments differ (e.g. launchd vs service manifest).
    """
    return direct_file_lock(restart_gate_path(state_dir))


def restart_gate_active(state_dir: Path, *, now: float | None = None) -> bool:
    """Whether a live Manager has sealed ``state_dir`` against new unprotected work for an imminent restart.

    Uses tri-state ``owned_state``: keeps the gate sealed when Manager is confirmed alive (True) OR when
    process-identity lookup is transiently unavailable while the same-UID PID still exists (None). Only
    removes the gate early when the Manager is confirmed gone/recycled (False) or after ``expires_at``.
    """
    path = restart_gate_path(state_dir)
    record = read_json(path, None)
    if not isinstance(record, dict):
        return False
    stamp = time.time() if now is None else float(now)
    try:
        expires_at = float(record.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires_at = 0.0
    proc = record.get("process")
    if stamp < expires_at and isinstance(proc, dict) and owned_state(proc) is not False:
        return True
    # Confirmed dead/recycled Manager or expired TTL: remove abandoned gate so Bridge never deadlocks.
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass
    return False


@contextlib.contextmanager
def restart_gate(state_dir: Path, *, reason: str = "", ttl: float = RESTART_GATE_TTL):
    """Seal ``state_dir`` against new unprotected work while Manager re-checks idle and stops Bridge."""
    path = restart_gate_path(state_dir)
    now = time.time()
    payload = {
        "schema_version": 1,
        "reason": str(reason or ""),
        "at": now,
        "expires_at": now + max(1.0, float(ttl)),
        "process": process_identity(os.getpid()),
    }
    with restart_gate_lock(state_dir):
        write_json(path, payload, ensure_ascii=False)
    try:
        yield path
    finally:
        with restart_gate_lock(state_dir):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


def _acquire_gate_lock(state_dir: Path):
    """Acquire ``restart_gate_lock(state_dir)``; returns the held lock, or None only when ``state_dir``
    itself does not exist and cannot be created (e.g. unwritable placeholder paths in isolated unit tests,
    where no Manager restart gate can exist either)."""
    base = Path(state_dir)
    existed = base.exists()
    lock = restart_gate_lock(base)
    try:
        lock.__enter__()
    except OSError:
        if not existed and not base.exists():
            return None
        raise
    return lock


def await_restart_gate(state_dir: Path, *, shutdown=None, wait: float | None = None) -> bool:
    """Wait until no restart gate is active before performing user-visible side effects (like sending a task card).

    Returns True once the gate is clear, or False if ``shutdown`` is set or ``wait`` seconds elapse while still
    sealed. Does not keep the lock held after returning; callers still guard their disk write with ``enter_unprotected``.
    """
    timeout = RESTART_GATE_WAIT if wait is None else float(wait)
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        lock = _acquire_gate_lock(state_dir)
        if lock is None:
            return True
        try:
            if not restart_gate_active(state_dir):
                return True
        finally:
            lock.__exit__(None, None, None)
        if shutdown is not None and shutdown.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        pause = min(0.05, remaining)
        if shutdown is not None:
            if shutdown.wait(pause):
                return False
        else:
            time.sleep(pause)


@contextlib.contextmanager
def enter_unprotected(state_dir: Path, *, shutdown=None, wait: float | None = None):
    """Serialize an unprotected Bridge state transition against Manager's restart gate.

    Yields True while holding ``restart_gate_lock(state_dir)`` when no restart gate is active; the caller
    writes the state that ``restart_refusals`` observes before leaving the block. When a gate is active,
    waits until it clears (aborted restart), ``shutdown`` is set, or ``wait`` seconds elapse, yielding False
    without holding the lock if the transition must be deferred.
    """
    timeout = RESTART_GATE_WAIT if wait is None else float(wait)
    deadline = time.monotonic() + max(0.0, timeout)
    lock = None
    while True:
        lock = _acquire_gate_lock(state_dir)
        if lock is None:
            break
        try:
            if not restart_gate_active(state_dir):
                break
        except BaseException:
            lock.__exit__(None, None, None)
            raise
        lock.__exit__(None, None, None)
        if shutdown is not None and shutdown.is_set():
            yield False
            return
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            yield False
            return
        pause = min(0.05, remaining)
        if shutdown is not None:
            if shutdown.wait(pause):
                yield False
                return
        else:
            time.sleep(pause)
    try:
        yield True
    finally:
        if lock is not None:
            lock.__exit__(None, None, None)


def new_op() -> str:
    return f"{time.time_ns()}-{secrets.token_hex(4)}"


def op_time(op) -> int | None:
    """When the op id ``op`` was made (time_ns); None when it names no time."""
    written = str(op or "").split("-", 1)[0]
    return int(written) if written.isdigit() else None


def post(folder: Path, payload: dict) -> str:
    """Write ``payload`` to ``folder`` as a new message; its op id."""
    op = new_op()
    write_json(Path(folder) / (op + ".json"), {**payload, "id": op}, ensure_ascii=False)
    return op


def ack(directory: Path, op: str, ok: bool, error: str = "", folder: str = ACKS, **extra) -> None:
    """Answer message ``op``: in acks/ for the inbox, in replies/ for a request."""
    write_json(Path(directory) / folder / (op + ".json"), {"ok": ok, "error": error, **extra}, ensure_ascii=False)


def await_reply(path: Path, deadline: float) -> dict | None:
    """The answer at ``path``, removed once read; None when none came by ``deadline`` (time.monotonic)."""
    while time.monotonic() < deadline:
        try:
            result = read_json(path)
        except (OSError, ValueError):
            time.sleep(0.1)
            continue
        path.unlink(missing_ok=True)
        return result
    return None


def take(folder: Path):
    """Each message once, oldest first. A message is claimed by a rename before it is read: two readers at once (the runner's
    inbox thread and its last look, or the Bridge reading what an ended runner left) never both have it, nor does a reader
    have one its sender took back (``withdraw``). A torn one is put back for the next look. An error of the disk (ESTALE, EIO on a
    network one) is that message's alone: the others are still taken, and the reader goes on. One that cannot be put back stays
    claimed: nobody takes it, and what became of it is not known (``withdraw``), as when a reader died with it."""
    try:
        paths = sorted(Path(folder).glob("*.json"))
    except OSError as exc:
        _log.warning("messages not listed in %s: %r", folder, exc)
        return
    for path in paths:
        claimed = path.with_suffix(TAKING)
        try:
            os.replace(path, claimed)
        except FileNotFoundError:
            continue  # Another reader or its sender had it first.
        except OSError as exc:
            _log.warning("message %s not claimed: %r", path.stem, exc)
            continue
        try:
            payload = read_json(claimed)
        except (OSError, ValueError) as exc:
            try:
                os.replace(claimed, path)
            except OSError as back:
                _log.warning("message %s not read (%r) and not put back: %r", path.stem, exc, back)
            continue
        try:
            claimed.unlink(missing_ok=True)
        except OSError as exc:  # Left there it is not taken again: no reader looks at a claimed one.
            _log.warning("message %s taken, its file not removed: %r", path.stem, exc)
        yield payload


def withdraw(directory: Path, op: str) -> bool:
    """Take inbox message ``op`` back: True when no reader had claimed it and none can now, so it certainly was not taken.
    Only once the runner has ended or written exit.json: one of a release before ``take`` claimed messages reads a message
    before it removes it. False when it was claimed, or cannot be renamed: what became of it is not known here. It stays
    there under another name, so asked again (the Bridge stopped before it noted the answer) the answer is the same."""
    path = Path(directory) / INBOX / (op + ".json")
    back = path.with_suffix(WITHDRAWN)
    try:
        os.replace(path, back)
    except OSError:
        return back.exists()
    return True


def _same_identity(pid: int, named: dict) -> bool:
    identity = process_identity(pid)
    return bool(identity) and all(identity.get(k) == named.get(k) for k in ("pid", "start_ticks", "boot_id"))


def _send_verified_signal(pid: int, named: dict, sig: signal.Signals) -> bool:
    if hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"):
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            return False
        try:
            if not _same_identity(pid, named):
                return False
            signal.pidfd_send_signal(fd, sig)
            return True
        except OSError:
            return False
        finally:
            os.close(fd)
    try:
        if not _same_identity(pid, named):
            return False
        os.kill(pid, sig)
        return True
    except OSError:
        return False


def wake_runner(directory: Path) -> bool:
    """Have the runner read its inbox now, not at its next look (every 0.3 s: 0.25 s a forwarded
    click, S37). Only a runner whose wake.json names it alive, and through a pidfd opened before that
    check on Linux (or identity-checked os.kill on macOS), so a pid reused meanwhile is never signalled.
    Whether the signal went."""
    try:
        named = read_json(Path(directory) / WAKE)
        if not isinstance(named, dict):
            return False
        pid = int(named["pid"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return _send_verified_signal(pid, named, WAKE_SIGNAL)


def signal_stop(directory: Path) -> bool:
    """Send STOP_SIGNAL to a live runner that explicitly advertised ``stop_signal: true`` in stop-signal.json
    (falling back to wake.json for forward/upstream compatibility).

    Older runners have no SIGUSR2 handler (default action terminates the process immediately without
    stopping child process groups cleanly), so never signal when the capability flag is absent.
    Keeping ``wake.json`` strictly equal to ``process_identity(pid)`` preserves SIGUSR1 wake-up
    compatibility with older Bridges (e.g. 4dec40b02) that compare ``process_identity(pid) != named``.
    """
    named = None
    for filename in (STOP_WAKE, WAKE):
        try:
            doc = read_json(Path(directory) / filename)
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get(STOP_SIGNAL_CAP) is True:
            named = doc
            break
    if named is None:
        return False
    try:
        pid = int(named["pid"])
    except (ValueError, KeyError, TypeError):
        return False
    return _send_verified_signal(pid, named, STOP_SIGNAL)


def write_inbox(directory: Path, payload: dict) -> str:
    """Give the runner of ``directory`` the message ``payload`` and wake it; the message's op id."""
    op = post(Path(directory) / INBOX, payload)
    timing.mark("inbox")
    wake_runner(directory)
    timing.mark("wake")
    return op


def send_click(directory: Path, event: dict) -> str:
    """Give the runner of ``directory`` a card click event through its inbox."""
    return write_inbox(directory, {"kind": "card_event", "event": event})


def mark_done(directory: Path, status: str) -> None:
    """In a task runner: its job has ended and its card's last writes are done; only uploads are left
    (done.json). Older bridges ignore it and wait for exit.json, as before."""
    try:
        write_json(Path(directory) / DONE, {"status": status, "done_at": time.time()})
    except OSError:
        pass  # The bridge waits for the exit instead.


def mark_exit(directory: Path, status: str) -> None:
    """In a task runner, last: how it ended (exit.json)."""
    write_json(Path(directory) / EXIT, {"status": status, "finished_at": time.time()})


def read_exit(directory: Path) -> dict:
    """What exit.json says; empty when the runner left none."""
    try:
        return read_json(Path(directory) / EXIT)
    except (OSError, ValueError):
        return {}
