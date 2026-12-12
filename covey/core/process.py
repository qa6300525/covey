"""Which processes belong to whom: identities that survive PID reuse, owned process groups,
and the per-user instance lock; a command's stdout read line by line (stream_subprocess_lines).
Stopping one the same way everywhere: a group (``stop_group``, ``kill_group``) or processes by pidfd
(``stop_pidfds``) with the graces here (``GRACE``, ``COMMAND_GRACE``, ``KILL_WAIT``); a turn's time limit
(``deadline``, ``seconds_left``, ``expired``) and its watch for a process gone quiet (``IdleWatch``).
Standard library only; the Manager, the Bridge, task runners and the event-bus watchdog all use it."""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import queue
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable

from covey.core import procfs


def log_to(path):
    """Append this process's stdout and stderr to ``path`` (0600), unless they already go to that file
    (``ensure_manager`` and the boot watchdog pass it as the Manager's output), so a Manager started by an
    older watchdog, whose code PID 1 loaded at container start, logs as well; the Bridge takes its own log
    the same way. A file that cannot be opened leaves the output where it was."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        opened = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    except OSError:
        return
    fd = fcntl.fcntl(opened, fcntl.F_DUPFD_CLOEXEC, 3)  # Above 2: an fd 1 or 2 that was closed got it.
    if opened != fd and opened > 2:
        os.close(opened)
    try:
        log = os.fstat(fd)
        for stream, number in ((sys.stdout, 1), (sys.stderr, 2)):
            with contextlib.suppress(OSError):
                if os.path.samestat(os.fstat(number), log):
                    continue
            if stream:
                stream.flush()
            os.dup2(fd, number)
    finally:
        os.close(fd)


def service_key(state: Path) -> str:
    return hashlib.sha256(str(state.expanduser().resolve()).encode()).hexdigest()[:24]


def _unix_socket_dir() -> Path:
    folder = Path(f"/tmp/covey-{os.getuid()}")
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        folder.chmod(0o700)
    return folder


class _LockedUnixSocket(socket.socket):
    """AF_UNIX socket holding a companion flock file on non-Linux systems without abstract sockets."""

    def __init__(self, lock_fd: int, sock_path: str):
        super().__init__(socket.AF_UNIX)
        self._lock_fd: int | None = lock_fd
        self._sock_path: str | None = sock_path

    def close(self):
        try:
            super().close()
        finally:
            path, self._sock_path = self._sock_path, None
            if path:
                with contextlib.suppress(OSError):
                    os.unlink(path)
            fd, self._lock_fd = self._lock_fd, None
            if fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)


def socket_address(name: str) -> str:
    """The abstract Unix socket named ``name`` on Linux, or a private filesystem Unix socket on macOS."""
    if sys.platform == "linux":
        return "\0lark-bridge-" + str(os.getuid()) + "-" + name
    folder = Path(f"/tmp/covey-{os.getuid()}")
    safe = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in name)
    candidate = str(folder / f"{safe}.sock")
    if len(candidate.encode()) > 96:
        candidate = str(folder / (hashlib.sha256(name.encode()).hexdigest()[:32] + ".sock"))
    return candidate


def instance_lock(name: str):
    if sys.platform == "linux":
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.bind(socket_address(name))
        except OSError:
            sock.close()
            return None
        return sock
    try:
        folder = _unix_socket_dir()
        if folder.stat().st_uid != os.getuid():
            return None
        addr = socket_address(name)
        lock_fd = os.open(addr + ".lock", os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(lock_fd)
        return None
    with contextlib.suppress(OSError):
        os.unlink(addr)
    sock = _LockedUnixSocket(lock_fd, addr)
    try:
        sock.bind(addr)
        with contextlib.suppress(OSError):
            os.chmod(addr, 0o600)
    except OSError:
        sock.close()
        return None
    return sock


def query(name, *, timeout=2):
    """The JSON object the health server at ``name`` answers with, or None. Here, not in app/, so that the
    Manager's checks never load the app stack."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(timeout)
        try:
            sock.connect(socket_address(name))
            chunks, size = [], 0
            while size < 65536:
                part = sock.recv(4096)
                if not part:
                    value = json.loads(b"".join(chunks))
                    return value if isinstance(value, dict) else None
                chunks.append(part)
                size += len(part)
        except (OSError, ValueError):
            pass
    return None


_SELF_IDENTITY: tuple[int, dict[str, object]] | None = None


def process_identity(pid: int):
    """What tells this live process of this user apart from a later one given the same PID: its start time,
    as the string /proc shows (runner.json and wake.json compare it so), and the boot. None when the process
    has gone, is a zombie or is another user's."""
    global _SELF_IDENTITY
    self_pid = os.getpid()
    if pid == self_pid:
        cached = _SELF_IDENTITY
        if cached is not None and cached[0] == self_pid:
            return dict(cached[1])
    row = procfs.stat_with_uid(pid)
    if row is None:
        return None
    uid, stat = row
    if stat.state == "Z":
        return None
    try:
        if uid != os.getuid():
            return None
        ident = {"pid": pid, "start_ticks": str(stat.start_ticks), "boot_id": procfs.boot_id()}
        if pid == self_pid:
            _SELF_IDENTITY = (self_pid, dict(ident))
        return ident
    except (OSError, ValueError):
        return None


def owned_state(identity) -> bool | None:
    """Tri-state ownership check: True when confirmed live and matching ``identity``, False when confirmed gone,
    zombie, another user's or a recycled PID, and None when ``ps`` transiently timed out while the kernel confirms
    a same-user process with ``pid`` still exists."""
    if not isinstance(identity, dict):
        return False
    raw_pid = identity.get("pid")
    if not isinstance(raw_pid, int) or isinstance(raw_pid, bool) or raw_pid <= 0:
        return False
    current = process_identity(raw_pid)
    if current is not None:
        return current == identity
    if not os.path.isdir("/proc"):
        try:
            os.kill(raw_pid, 0)
        except OSError:
            return False
        if procfs.is_zombie_or_gone(raw_pid) is None:
            return None
    return False


def is_owned(identity):
    return owned_state(identity) is True


def open_paths_under(root: Path) -> set[Path] | None:
    """Files or working directories in this tree in use by this user. Unknown occupancy yields None."""
    root = Path(root).resolve()
    prefix = str(root) + os.sep
    if not os.path.isdir('/proc'):
        if sys.platform != 'darwin':
            return None
        # One process snapshot for the whole tree. No +D recursion through the cache being cleaned.
        try:
            result = subprocess.run(['/usr/sbin/lsof', '-nP', '-u', str(os.getuid()), '-F0n'],
                                    capture_output=True, timeout=20, check=True)
        except (OSError, subprocess.SubprocessError):
            return None
        if result.stderr or not result.stdout.startswith(b'p'):
            return None  # Permission warnings and incomplete listings cannot establish that a path is unused.
        paths = (os.fsdecode(field[1:]) for field in result.stdout.split(b'\0') if field.startswith(b'n/'))
        return {Path(name) for name in paths if name == str(root) or name.startswith(prefix)}
    used = set()
    for proc in Path('/proc').iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            links = [proc / 'cwd', *(proc / 'fd').iterdir()]
        except OSError:
            continue  # Exited, or not ours to read.
        for link in links:
            try:
                name = os.readlink(link)
            except OSError:
                continue
            if name == str(root) or name.startswith(prefix):
                used.add(Path(name))
    return used


def paths_in_use(root: Path) -> set[Path]:
    """Direct entries used under root. An uninspectable tree counts as occupied."""
    root = Path(root).resolve()
    paths = open_paths_under(root)
    if paths is None:
        return {root}
    used = {root / p.relative_to(root).parts[0] for p in paths if p != root}
    if root in paths and not used:
        return {root}
    return used


def paths_in_commands(candidates) -> set[Path]:
    """The ``candidates`` (absolute paths) a running process of this user names on its command line, the path itself or one
    under it (``--flag=/path`` too; a relative one against the process's working directory). ``paths_in_use`` misses a
    script whose interpreter read it and closed it, and a wrapper that ``exec``ed its interpreter: a copy still running
    would look unused and be moved away."""
    wanted = {Path(os.path.normpath(str(c))) for c in candidates}
    found: set[Path] = set()
    if not wanted:
        return found
    if not os.path.isdir("/proc"):
        for line in procfs.user_argvs() or ():
            for text in line.split():
                for part in (text, text.partition("=")[2]):
                    if "/" not in part or not part.startswith(("/", "~")):
                        continue
                    named = Path(os.path.normpath(os.path.expanduser(part)))
                    found.update(c for c in wanted if named == c or named.is_relative_to(c))
        return found
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            raw = (proc / "cmdline").read_bytes()
            cwd = os.readlink(proc / "cwd")
        except OSError:
            continue  # Exited, or not ours to read.
        for arg in raw.split(b"\0"):
            text = arg.decode("utf-8", "surrogateescape")
            for part in (text, text.partition("=")[2]):
                if "/" not in part:
                    continue
                named = Path(os.path.normpath(os.path.join(cwd, os.path.expanduser(part))))
                found.update(c for c in wanted if named == c or named.is_relative_to(c))
    return found


def device_of(ctx):
    """The alias of the device ``ctx`` works on, or ``""``: a context without the field (devices are off) or with
    something that is not a string there is local."""
    value = getattr(ctx, "device", "")
    return value if isinstance(value, str) else ""


def spawn_process(argv, *, ctx=None, cwd=None, env=None, stdin=None, stdout=None, stderr=None, text=False,
                  bufsize=-1, **device):
    """The process a backend starts for a turn: ``subprocess.Popen`` in a session of its own, or, when ``ctx`` names
    a device (``ctx.device``), a ``DeviceProcess`` (core/device_link.py: the same Popen face, the process runs on
    the device). ``device`` (``run_dir``, ``checkpoint``, ``files``) is for the device only."""
    if not device_of(ctx):
        return subprocess.Popen(argv, cwd=cwd, env=env, start_new_session=True, stdin=stdin, stdout=stdout,
                                stderr=stderr, text=text, bufsize=bufsize)
    from covey.core.device_link import DeviceProcess
    return DeviceProcess(argv, ctx=ctx, cwd=cwd, env=env, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
                         bufsize=bufsize, **device)


def signal_group(process, signum):
    """Signal the private process group ``process`` leads (it was started with
    start_new_session). Nothing once it has exited or its group is gone; when the group
    cannot be signalled, the process itself. A process of a class that has its own ``signal_group`` (a device's,
    core/device_link.py) signals itself."""
    own = getattr(type(process), "signal_group", None)
    if own is not None:
        own(process, signum)
        return
    if process.poll() is not None:
        return
    try:
        os.killpg(process.pid, signum)
    except ProcessLookupError:
        return
    except OSError:
        with contextlib.suppress(OSError):
            process.send_signal(signum)


# How long a stopped process and its group get after SIGTERM, and again after SIGKILL (``stop_group``): a Harness's
# process a turn stops or leaves running (the backends' run, a closed App Server or ACP agent, a stopped agy), a
# command stream_subprocess_lines was told to stop.
GRACE = 5
# A command stopped inside a running turn, by pidfd (``stop_pidfds``: backends/claude/command_stop.py, a task's leftover
# search tools in core/task_processes.py): SIGTERM, SIGKILL after COMMAND_GRACE, then KILL_WAIT for it to go.
COMMAND_GRACE = 2.0
KILL_WAIT = 1.0


def stop_group(process, grace=GRACE):
    """Stop the private process group ``process`` leads: SIGTERM, wait ``grace`` seconds,
    then SIGKILL and wait ``grace`` again. Whether the process has exited; one that outlives
    both waits is reported, never raised."""
    for signum in (signal.SIGTERM, signal.SIGKILL):
        if process.poll() is not None:
            return True
        signal_group(process, signum)
        try:
            process.wait(timeout=grace)
            return True
        except subprocess.TimeoutExpired:
            continue
    return False


def kill_group(pid):
    """SIGKILL to the process group ``pid`` leads, or led while it is unreaped (its id is still the group's): what its
    members started goes too, whether the leader is gone or not. Nothing when the group is gone or cannot be signalled."""
    with contextlib.suppress(OSError):
        os.killpg(pid, signal.SIGKILL)


def kill_leftovers(process):
    """SIGKILL to what is left of the group ``process`` led, its leader gone or not: a command it started (a build, a
    daemon) keeps the group, often with the output pipe a reader waits on, for as long as it runs, while signal_group and
    stop_group do nothing once the leader has exited. The group's id stays the leader's pid while a member lives, so it
    names no other group. A device's process (its class has its own signal_group) is the device's to clean up."""
    if getattr(type(process), "signal_group", None) is None:
        kill_group(process.pid)


def terminate_owned(identity, timeout=15):
    if not is_owned(identity):
        return
    pid = int(identity["pid"])
    # Every service is launched in its own session. Never signal an unrelated PG.
    if os.getpgid(pid) != pid:
        raise RuntimeError("service no longer owns its process group")
    os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while is_owned(identity) and time.monotonic() < deadline:
        time.sleep(0.1)
    if is_owned(identity):
        os.killpg(pid, signal.SIGKILL)


def _owns_pgroup(pid: int) -> bool:
    try:
        return os.getpgid(pid) == pid
    except OSError:
        return False


def cleanup_group(identity):
    """Reap consumers in a departed service's original session, never by name."""
    if not identity or identity.get("boot_id") != procfs.boot_id():
        return
    pid = identity["pid"]
    if not os.path.isdir("/proc"):
        try:
            out = procfs.run_ps(["ps", "-u", str(os.getuid()), "-o", "pid=,pgid=,lstart="], timeout=5)
            min_start = int(identity["start_ticks"])
            for line in out.splitlines():
                parts = line.split()
                if len(parts) < 7 or not parts[0].isdigit() or not parts[1].isdigit():
                    continue
                other_pid, other_pgid = int(parts[0]), int(parts[1])
                if other_pgid != pid:
                    continue
                try:
                    sess = os.getsid(other_pid)
                except OSError:
                    continue
                if sess != pid:
                    continue
                start_sec = int(time.mktime(time.strptime(" ".join(parts[2:7]), "%a %b %d %H:%M:%S %Y")))
                if start_sec >= min_start:
                    os.killpg(pid, signal.SIGKILL)
                    return
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit() or (stat := procfs.stat(proc.name)) is None:
            continue
        try:
            if (proc.stat().st_uid == os.getuid() and stat.pgrp == pid and stat.session == pid
                    and stat.start_ticks >= int(identity["start_ticks"])):
                os.killpg(pid, signal.SIGKILL)
                return
        except (OSError, ValueError):
            continue


def descendant(pid, ancestor):
    for _ in range(16):
        if pid == ancestor:
            return True
        stat = procfs.stat(pid)
        if stat is None:
            return False
        pid = stat.ppid
        if pid <= 1:
            return False
    return False


def descendants(root):
    """The identities of this user's processes under ``root`` now (a Harness's commands and helpers)."""
    parents = {}
    if not os.path.isdir("/proc"):
        parents = procfs.all_ppids()
    else:
        for entry in os.scandir("/proc"):
            if entry.name.isdigit():
                row = procfs.stat(entry.name)
                if row is not None:
                    parents[int(entry.name)] = row.ppid
    found, frontier = [], [root]
    while frontier:
        parent = frontier.pop()
        for pid, ppid in parents.items():
            if ppid == parent:
                identity = process_identity(pid)
                if identity is not None:
                    found.append(identity)
                    frontier.append(pid)
    return found


def stop_left(identities, grace):
    """Stop the processes of ``identities`` still alive, each checked against its identity first (never a
    recycled PID): TERM, ``grace`` seconds, then KILL."""
    alive = [identity for identity in identities if is_owned(identity)]
    for signum in (signal.SIGTERM, signal.SIGKILL):
        for identity in alive:
            if is_owned(identity):
                try:
                    os.kill(int(identity["pid"]), signum)
                except OSError:
                    pass
        deadline = time.monotonic() + grace
        while signum == signal.SIGTERM and time.monotonic() < deadline and any(map(is_owned, alive)):
            time.sleep(0.1)


def pidfd_of(pid, start_ticks):
    """A pidfd for ``pid`` while it is still the process that started at ``start_ticks`` (procfs), never a recycled PID or
    a zombie; None once it is gone."""
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return None
    row = procfs.stat(pid)
    if row is None or row.start_ticks != start_ticks or row.state == "Z":
        os.close(fd)
        return None
    return fd


def wait_exit(fds, seconds):
    """Drop from ``fds`` (pidfd -> anything) each process that exits within ``seconds`` (its pidfd turns readable),
    its pidfd closed."""
    deadline = time.monotonic() + seconds
    while fds and (left := deadline - time.monotonic()) > 0:
        ready, _, _ = select.select(list(fds), [], [], left)
        for fd in ready:
            fds.pop(fd)
            os.close(fd)


def stop_pidfds(fds, send, *, grace=COMMAND_GRACE, kill_wait=KILL_WAIT):
    """Stop the processes of ``fds`` (pidfd -> what ``send`` takes besides it): ``send(fd, item, SIGTERM)`` to each, up to
    ``grace`` seconds for them to exit, then ``send(fd, item, SIGKILL)`` to the rest and ``kill_wait`` more (``wait_exit``).
    Those that exited are dropped from ``fds`` with their pidfds closed; the caller closes the pidfds left."""
    for signum, wait in ((signal.SIGTERM, grace), (signal.SIGKILL, kill_wait)):
        for fd, item in list(fds.items()):
            send(fd, item, signum)
        wait_exit(fds, wait)


def deadline(seconds):
    """When a turn limited to ``seconds`` from now ends (time.monotonic()); None when it has no limit (0 or less)."""
    return time.monotonic() + seconds if seconds > 0 else None


def expired(deadline, now=None):
    """Whether ``deadline`` (None: no limit) has come."""
    return deadline is not None and (time.monotonic() if now is None else now) >= deadline


def seconds_left(deadline):
    """The whole seconds a next process of a turn gets before ``deadline``, at least 1; 0 (no limit, as
    stream_subprocess_lines takes it) when there is none."""
    return 0 if deadline is None else max(1, int(deadline - time.monotonic()))


class IdleWatch:
    """The watch on a process that may go quiet and hang (a model request left open): every ``look`` seconds until
    ``stop``, ``idle(now)`` (time.monotonic()) says whether it has been quiet too long, and ``on_idle()`` then acts; the
    watch ends once that says it did (true). ``seconds`` (how long quiet is too long) 0 or less: no watch is started. A
    subclass gives ``idle`` and ``on_idle``, and its thread's ``name``."""
    name = "idle-watch"

    def __init__(self, seconds, look):
        self.seconds, self.look = seconds, look
        self.done = threading.Event()

    def start(self):
        if self.seconds > 0:
            threading.Thread(target=self.run, name=self.name, daemon=True).start()
        return self

    def idle(self, now) -> bool:
        raise NotImplementedError

    def on_idle(self) -> bool:
        raise NotImplementedError

    def run(self):
        while not self.done.wait(self.look):
            if self.idle(time.monotonic()) and not self.done.is_set() and self.on_idle():
                return

    def stop(self):
        self.done.set()


# Stopping the Bridge's event consumer processes.
def stop_process(proc: subprocess.Popen[str] | None, label: str, log: Callable[[str], None]) -> None:
    if not proc or proc.poll() is not None:
        return
    log(f"stopping {label}")
    try:
        if proc.stdin:
            proc.stdin.close()
    except OSError:
        pass
    proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)


def stop_processes(processes: Iterable[tuple[str, subprocess.Popen[str] | None]], log: Callable[[str], None]) -> None:
    for label, proc in processes:
        stop_process(proc, label, log)


class JobCancelled(Exception):
    """Raised when a user cancels a running bridge job."""


def stream_subprocess_lines(
    argv: list[str],
    *,
    stdin_text: str | None,
    timeout: int,
    on_line: Callable[[str], None],
    env: dict[str, str] | None = None,
    cwd: str | None = None,
    cancel_event: threading.Event | None = None,
    process_observer: Callable | None = None,
    ctx=None,
) -> tuple[int, str]:
    """Run ``argv`` streaming stdout lines to ``on_line``; return (rc, stderr).

    Raises ``subprocess.TimeoutExpired`` when ``timeout`` (>0) elapses. ``ctx``: the turn's context; one that names a
    device runs ``argv`` there (``spawn_process``), its stderr staying on the device (the stderr returned is empty).
    """
    if cancel_event is not None and cancel_event.is_set():
        raise JobCancelled("任务已手动停止")
    stderr_parts = deque(maxlen=2000)  # Bound memory for multi-hour subprocesses.
    timed_out = threading.Event()
    cancelled = threading.Event()
    finished = threading.Event()
    drained = threading.Event()  # Its output ended: what a timeout comes too late for.
    if device_of(ctx):
        # On a device the input is always the link's (its end is said, never inherited), and the stderr pipe ends empty
        # when the process does.
        proc = spawn_process(argv, ctx=ctx, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True)
    else:
        proc = subprocess.Popen(
            argv,
            text=True,
            stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=cwd,
            start_new_session=True,
        )
    lines_q: queue.Queue[object] = queue.Queue()
    eof_sentinel = object()
    error_sentinel = object()
    stdout_thread: threading.Thread | None = None
    stderr_thread, timer, cancel_thread = _watch_process(proc, stderr_parts, timeout, timed_out, cancel_event,
                                                         cancelled, finished, drained)
    try:
        if process_observer is not None:
            process_observer(proc)
        if stdin_text is not None:
            assert proc.stdin is not None
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        elif proc.stdin is not None:
            proc.stdin.close()  # A device's process: no input, said at once.
        assert proc.stdout is not None

        def read_stdout() -> None:
            assert proc.stdout is not None
            try:
                for raw in proc.stdout:
                    lines_q.put(raw)
            except BaseException as exc:
                if not (finished.is_set() or timed_out.is_set() or cancelled.is_set()):
                    lines_q.put((error_sentinel, exc))
            finally:
                lines_q.put(eof_sentinel)
                if finished.is_set():
                    with contextlib.suppress(OSError):
                        proc.stdout.close()

        stdout_thread = threading.Thread(target=read_stdout, daemon=True)
        stdout_thread.start()
        limit = (time.monotonic() + timeout) if timeout > 0 else None
        while True:
            if cancelled.is_set():
                stop_group(proc)
                kill_leftovers(proc)
                break
            if timed_out.is_set():
                signal_group(proc, signal.SIGKILL)
                kill_leftovers(proc)
                break
            wait_s = 0.2
            if limit is not None:
                remaining = limit - time.monotonic()
                if remaining <= 0:
                    timed_out.set()
                    signal_group(proc, signal.SIGKILL)
                    kill_leftovers(proc)
                    break
                wait_s = min(wait_s, remaining)
            try:
                item = lines_q.get(timeout=wait_s)
            except queue.Empty:
                continue
            if item is eof_sentinel:
                drained.set()
                break
            if isinstance(item, tuple) and len(item) == 2 and item[0] is error_sentinel:
                if cancelled.is_set():
                    raise JobCancelled("任务已手动停止")
                if timed_out.is_set():
                    raise subprocess.TimeoutExpired(argv, timeout)
                raise item[1]
            if cancelled.is_set() or timed_out.is_set():
                break
            line = str(item).strip()
            if line:
                on_line(line)
        if cancelled.is_set():
            raise JobCancelled("任务已手动停止")
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(argv, timeout)
        rc = proc.wait()
        stderr_thread.join(timeout=1)
        if cancelled.is_set():
            raise JobCancelled("任务已手动停止")
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(argv, timeout)
        return rc, "".join(stderr_parts)
    finally:
        _reap_process(
            proc,
            finished,
            timer,
            cancel_thread,
            stderr_thread,
            stdout_thread,
            fast_exit=timed_out.is_set() or cancelled.is_set(),
        )


def _watch_process(proc, stderr_parts, timeout, timed_out, cancel_event, cancelled, finished, drained):
    """Start the stderr reader, the timeout killer (``timeout`` > 0) and the cancel watcher
    (with ``cancel_event``); return (stderr_thread, timer, cancel_thread). Both end the command's whole group, its
    leader gone or not (kill_leftovers): a CLI that exited while a command it started holds its output open
    (agy's, dsh's) was neither stopped nor timed out until that command ended."""
    def collect_stderr() -> None:
        assert proc.stderr is not None
        for line in proc.stderr:
            stderr_parts.append(line)

    stderr_thread = threading.Thread(target=collect_stderr, daemon=True)
    stderr_thread.start()
    timer: threading.Timer | None = None
    if timeout > 0:
        def kill_for_timeout() -> None:
            if drained.is_set() and proc.poll() is not None:
                return  # Ended in time.
            timed_out.set()
            signal_group(proc, signal.SIGKILL)
            kill_leftovers(proc)

        timer = threading.Timer(timeout, kill_for_timeout)
        timer.daemon = True
        timer.start()
    cancel_thread: threading.Thread | None = None
    if cancel_event is not None:
        def terminate_for_cancel() -> None:
            while not finished.wait(0.2):
                if not cancel_event.is_set():
                    continue
                cancelled.set()
                stop_group(proc)
                kill_leftovers(proc)
                return

        cancel_thread = threading.Thread(target=terminate_for_cancel, daemon=True)
        cancel_thread.start()
    return stderr_thread, timer, cancel_thread


def _reap_process(proc, finished, timer, cancel_thread, stderr_thread, stdout_thread=None, *, fast_exit=False):
    """Stop the watchers, kill and reap the command group, and close our pipe ends."""
    finished.set()
    if timer is not None:
        timer.cancel()
    # A raising handler or observer must not leave the command group running.
    signal_group(proc, signal.SIGKILL)
    kill_leftovers(proc)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=0.5 if fast_exit else 3)
    if cancel_thread is not None:
        cancel_thread.join(timeout=0.2 if fast_exit else 1)
    # Close our pipe ends; only close stdout/stderr once their reader threads are done, never under them.
    join_wait = 0.05 if fast_exit else 1
    if stdout_thread is not None:
        stdout_thread.join(timeout=join_wait)
    stderr_thread.join(timeout=join_wait)
    for stream in (
        proc.stdin,
        None if (stdout_thread is not None and stdout_thread.is_alive()) else proc.stdout,
        None if stderr_thread.is_alive() else proc.stderr,
    ):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
