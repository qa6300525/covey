"""Which processes belong to whom: identities that survive PID reuse, owned process groups,
and the per-user instance lock; a command's stdout read line by line (stream_subprocess_lines).
Standard library only; the Manager, the Bridge, task runners and the event-bus watchdog all use it."""
from __future__ import annotations

import contextlib
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import queue
import signal
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Callable, Iterable

from covey.core import procfs

_FULL_ERRNOS = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})


def _is_storage_full(exc) -> bool:
    return isinstance(exc, OSError) and exc.errno in _FULL_ERRNOS


@contextlib.contextmanager
def open_log_fd(path: Path | str, cloexec: bool = True):
    """Open ``path`` (0600, append) for a child process's stdout/stderr, falling back to DEVNULL on OSError
    and swallowing OSError on close so a bad disk or poisoned inode never breaks process startup."""
    target = Path(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | (os.O_CLOEXEC if cloexec else 0)
    fd = -1
    try:
        target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(target, flags, 0o600)
    except OSError:
        yield subprocess.DEVNULL
        return
    try:
        yield fd
    finally:
        if fd >= 0:
            closing, fd = fd, -1
            with contextlib.suppress(OSError):
                os.close(closing)


def log_to(path):
    """Append this process's stdout and stderr to ``path`` (0600), unless they already go to that file
    (``ensure_manager`` and the boot watchdog pass it as the Manager's output), so a Manager started by an
    older watchdog, whose code PID 1 loaded at container start, logs as well; the Bridge takes its own log
    the same way. A file that cannot be opened or closed cleanly tries once on a fresh inode after a space/quota
    close error, else leaves the output where it was."""
    target = Path(path)
    for attempt in range(2):
        opened = fd = -1
        retry_fresh = False
        try:
            target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            opened = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            fd = fcntl.fcntl(opened, fcntl.F_DUPFD_CLOEXEC, 3)  # Above 2: an fd 1 or 2 that was closed got it.
            if opened != fd and opened > 2:
                closing, opened = opened, -1
                try:
                    os.close(closing)
                except OSError as close_exc:
                    if attempt == 0 and _is_storage_full(close_exc):
                        retry_fresh = True
                    else:
                        return
            else:
                opened = -1  # Same descriptor or <= 2 (rebound by dup2 below).
            if not retry_fresh:
                log = os.fstat(fd)
                for stream, number in ((sys.stdout, 1), (sys.stderr, 2)):
                    with contextlib.suppress(OSError):
                        if os.path.samestat(os.fstat(number), log):
                            continue
                    if stream:
                        with contextlib.suppress(OSError, ValueError):
                            stream.flush()
                    os.dup2(fd, number)
                closing, fd = fd, -1
                try:
                    os.close(closing)
                except OSError as close_exc:
                    if attempt == 0 and _is_storage_full(close_exc):
                        retry_fresh = True
                    else:
                        return
                else:
                    return
        except OSError:
            return
        finally:
            if fd >= 0:
                closing, fd = fd, -1
                with contextlib.suppress(OSError):
                    os.close(closing)
            if opened > 2:
                closing, opened = opened, -1
                with contextlib.suppress(OSError):
                    os.close(closing)
        if not retry_fresh:
            return
        try:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            archive = target.with_name(f"{target.name}.quota-{stamp}")
            if archive.exists():
                archive = target.with_name(f"{target.name}.quota-{stamp}-{os.getpid()}")
            os.replace(target, archive)
        except OSError:
            return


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
    try:
        entries = list(Path('/proc').iterdir())
    except OSError:
        return None
    for proc in entries:
        if not proc.name.isdigit():
            continue
        try:
            if proc.stat().st_uid != os.getuid():
                continue
            links = [proc / 'cwd', *(proc / 'fd').iterdir()]
        except OSError:
            continue  # Exited, or not ours to read (e.g. PermissionError on Linux /proc).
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


def stop_group(process, grace):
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
    """SIGKILL to the process group ``pid`` leads; nothing once it is gone."""
    with contextlib.suppress(ProcessLookupError, OSError):
        os.killpg(pid, signal.SIGKILL)


def kill_leftovers(process):
    """SIGKILL to what is left of the group ``process`` led, its leader gone or not: a command it started (a build, a
    daemon) keeps the group, often with the output pipe a reader waits on, for as long as it runs, while signal_group and
    stop_group do nothing once the leader has exited. The group's id stays the leader's pid while a member lives, so it
    names no other group. A device's process (its class has its own signal_group) is the device's to clean up."""
    if getattr(type(process), "signal_group", None) is None:
        pid = getattr(process, "pid", None)
        if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
            kill_group(pid)


def terminate_owned(identity, timeout=15):
    if not is_owned(identity):
        return
    pid = int(identity["pid"])
    # Every service is launched in its own session. Never signal an unrelated PG.
    if os.getpgid(pid) != pid:
        raise RuntimeError("service no longer owns its process group")
    os.killpg(pid, signal.SIGTERM)
    deadline = time.monotonic() + timeout
    while owned_state(identity) is not False and time.monotonic() < deadline:
        time.sleep(0.1)
    state = owned_state(identity)
    if state is True or (state is None and _owns_pgroup(pid)):
        with contextlib.suppress(ProcessLookupError):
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


def cleanup_group_confirmed(identity, timeout=2.0) -> bool:
    """Kill the original private group and verify no live member remains."""
    try:
        if not identity or not identity.get("boot_id") or identity["boot_id"] != procfs.boot_id():
            return False
        pgid = identity["pid"]
        started = int(identity["start_ticks"])
        if type(pgid) is not int or pgid <= 1 or started <= 0:
            return False
        deadline = time.monotonic() + timeout
        if not os.path.isdir("/proc/self"):
            # On POSIX without procfs, only the kernel's absence check confirms cleanup.
            cleanup_group(identity)
        while time.monotonic() < deadline:
            try:
                os.killpg(pgid, 0)
            except ProcessLookupError:
                return True
            if os.path.isdir("/proc/self"):
                matched = live = False
                for entry in Path("/proc").iterdir():
                    if time.monotonic() >= deadline:
                        return False
                    if not entry.name.isdigit():
                        continue
                    pid = int(entry.name)
                    row = procfs.stat(pid)
                    if row is None:
                        try:
                            if os.getpgid(pid) == pgid:
                                return False
                        except ProcessLookupError:
                            pass
                        continue
                    if row.pgrp != pgid:
                        continue
                    if (row.session != pgid or row.start_ticks < started
                            or (pid == pgid and row.start_ticks != started)
                            or procfs.pid_uid(pid) != os.getuid()):
                        # An unrelated or unverified group must never be signalled.
                        return False
                    matched = True
                    live |= row.state not in {"Z", "X"}
                if matched and not live:
                    return True
                if live:
                    try:
                        os.killpg(pgid, signal.SIGKILL)
                    except ProcessLookupError:
                        return True
            time.sleep(0.02)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return False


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


def _signal_process_group(process, signum) -> None:
    """Signal ``process``'s session/process group even after the group leader has exited (surviving grandchildren)."""
    own = getattr(type(process), "signal_group", None)
    if own is not None:
        own(process, signum)
        return
    pid = getattr(process, "pid", None)
    if isinstance(pid, int) and not isinstance(pid, bool) and pid > 0:
        try:
            os.killpg(pid, signum)
            return
        except ProcessLookupError:
            return
        except OSError:
            pass
    if process.poll() is None:
        with contextlib.suppress(OSError):
            process.send_signal(signum)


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
    stdin_thread: threading.Thread | None = None
    stdin_error: list[Exception] = []
    stderr_thread, timer, cancel_thread = _watch_process(proc, stderr_parts, timeout, timed_out, cancel_event,
                                                         cancelled, finished, drained)
    try:
        if process_observer is not None:
            process_observer(proc)
        if stdin_text is not None and not device_of(ctx):
            stdin_thread = _feed_stdin(proc, stdin_text, stdin_error)
        elif stdin_text is not None:
            # A device's input is frames on its link, never a pipe that fills: written here, its failure raised here.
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
        deadline = (time.monotonic() + timeout) if timeout > 0 else None
        while True:
            if cancelled.is_set():
                stop_group(proc, 5)
                kill_leftovers(proc)
                break
            if timed_out.is_set():
                signal_group(proc, signal.SIGKILL)
                kill_leftovers(proc)
                break
            wait_s = 0.2
            if deadline is not None:
                remaining = deadline - time.monotonic()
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
        if stdin_thread is not None:
            stdin_thread.join(timeout=1)
        stderr_thread.join(timeout=1)
        if cancelled.is_set():
            raise JobCancelled("任务已手动停止")
        if timed_out.is_set():
            raise subprocess.TimeoutExpired(argv, timeout)
        if stdin_error:
            raise stdin_error[0]
        return rc, "".join(stderr_parts)
    finally:
        _reap_process(
            proc,
            finished,
            timer,
            cancel_thread,
            stderr_thread,
            stdout_thread,
            stdin_thread=stdin_thread,
            fast_exit=timed_out.is_set() or cancelled.is_set(),
        )


def _feed_stdin(proc, text, errors):
    """Start writing ``text`` to the process's stdin and closing it, in a thread of its own; return the thread. Written
    while its stdout is read: a pipe holds 8 KB on a machine whose user is over its pipe quota, so a process that says
    more than that before it reads its input would wait on us as we waited on it. One that exits before reading it all
    (a CLI refusing its arguments or its login at start) breaks the pipe: why is in its exit code and stderr, as
    subprocess.communicate has it. Any other failure goes to ``errors`` (raised once the process is reaped) and kills
    its group, so the read of its stdout ends."""
    def feed() -> None:
        try:
            proc.stdin.write(text)
            proc.stdin.close()
        except BrokenPipeError:
            with contextlib.suppress(OSError):
                proc.stdin.close()
        except Exception as exc:  # noqa: BLE001 - raised by stream_subprocess_lines
            errors.append(exc)
            signal_group(proc, signal.SIGKILL)
            kill_leftovers(proc)
            with contextlib.suppress(OSError):
                proc.stdin.close()

    assert proc.stdin is not None
    thread = threading.Thread(target=feed, name="stdin-feed", daemon=True)
    thread.start()
    return thread


def _watch_process(proc, stderr_parts, timeout, timed_out, cancel_event, cancelled, finished, drained=None):
    """Start the stderr reader, the timeout killer (``timeout`` > 0) and the cancel watcher
    (with ``cancel_event``); return (stderr_thread, timer, cancel_thread). Both end the command's whole group, its
    leader gone or not (kill_leftovers): a CLI that exited while a command it started holds its output open
    (agy's, dsh's) was neither stopped nor timed out until that command ended."""
    def collect_stderr() -> None:
        assert proc.stderr is not None
        try:
            for line in proc.stderr:
                stderr_parts.append(line)
        except (OSError, ValueError) as exc:
            if isinstance(exc, UnicodeDecodeError) or not (finished.is_set() or timed_out.is_set() or cancelled.is_set()):
                raise
        finally:
            if finished.is_set():
                with contextlib.suppress(OSError):
                    proc.stderr.close()

    stderr_thread = threading.Thread(target=collect_stderr, daemon=True)
    stderr_thread.start()
    timer: threading.Timer | None = None
    if timeout > 0:
        def kill_for_timeout() -> None:
            if finished.is_set() or (drained is not None and drained.is_set() and proc.poll() is not None):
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
                stop_group(proc, 5)
                kill_leftovers(proc)
                return

        cancel_thread = threading.Thread(target=terminate_for_cancel, daemon=True)
        cancel_thread.start()
    return stderr_thread, timer, cancel_thread


def _reap_process(proc, finished, timer, cancel_thread, stderr_thread, stdout_thread=None, *,
                  stdin_thread=None, fast_exit: bool = False):
    """Stop the watchers, kill and reap the command group, and close our pipe ends."""
    finished.set()
    if timer is not None:
        timer.cancel()
    # A raising handler or observer must not leave the command group running (including grandchildren).
    signal_group(proc, signal.SIGKILL)
    kill_leftovers(proc)
    with contextlib.suppress(subprocess.TimeoutExpired):
        proc.wait(timeout=3)
    if proc.poll() is None and callable(getattr(proc, "reap", None)):
        with contextlib.suppress(Exception):
            proc.reap(grace=1.0)
    if cancel_thread is not None:
        cancel_thread.join(timeout=0.3 if fast_exit else 1.0)
    # Close our pipe ends; stdin/stdout/stderr only once their threads are done, never under them (stdin's may still
    # wait on a pipe a command the process started holds).
    join_deadline = time.monotonic() + (0.25 if fast_exit else 1.0)
    for worker in (stdin_thread, stdout_thread, stderr_thread):
        if worker is not None and worker.is_alive():
            worker.join(timeout=max(0.0, join_deadline - time.monotonic()))
    stdin_stream = None if (stdin_thread is not None and stdin_thread.is_alive()) else proc.stdin
    stdout_stream = None if (stdout_thread is not None and stdout_thread.is_alive()) else proc.stdout
    stderr_stream = None if stderr_thread.is_alive() else proc.stderr
    for stream in (stdin_stream, stdout_stream, stderr_stream):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()
    if callable(getattr(proc, "reap", None)) and callable(getattr(proc, "close", None)):
        with contextlib.suppress(Exception):
            proc.close()
