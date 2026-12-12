"""A process's /proc/<pid>/stat and this boot's id, read one way for every reader in the package. Standard library
only. The boot watchdog (service/boot.py), the memory watchdog (service/memguard.py) and an extension's runtime supervisor
(an extension's supervisor) keep their own readers: each of them runs without the rest of the package."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
import time

_HAS_PROC = os.path.isdir("/proc")
_BOOT_ID: str | None = None
_PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_C_ENV = {**os.environ, "LC_ALL": "C"}
_REAL_POPEN = subprocess.Popen


def _exec_ps(cmd: list[str], timeout: float = 5) -> str:
    """Run ``ps`` in its own session via the real ``Popen`` captured at import: immune to process-group SIGTERM
    during Bridge/Manager rollovers and to unit tests mocking ``subprocess.Popen``."""
    with _REAL_POPEN(cmd, env=_C_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                     stderr=subprocess.DEVNULL, text=True, start_new_session=True) as proc:
        try:
            out, _ = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        if proc.returncode != 0:
            raise subprocess.CalledProcessError(proc.returncode, cmd, output=out)
        return out


run_ps = _exec_ps


@dataclass(frozen=True)
class Stat:
    """What the Bridge reads of /proc/<pid>/stat: the command name (comm, between the first "(" and the last
    ")") and fields 3 to 6, 22 and 24 of proc(5)."""
    name: str
    state: str
    ppid: int
    pgrp: int
    session: int
    start_ticks: int
    rss_pages: int


def _pid_exists(pid_int: int) -> bool:
    """Fast kernel check (signal 0) before spawning external ``ps`` on macOS."""
    if pid_int <= 0:
        return False
    try:
        os.kill(pid_int, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _run_darwin_ps(cmd: list[str], pid_int: int) -> str | None:
    """Run ``ps`` for ``pid_int``, retrying once if ``ps`` transiently times out or fails to fork while ``pid_int`` lives."""
    for attempt, timeout in ((0, 5), (1, 8)):
        if not _pid_exists(pid_int):
            return None
        try:
            return _exec_ps(cmd, timeout=timeout).strip()
        except (subprocess.TimeoutExpired, BlockingIOError):
            if attempt == 0 and _pid_exists(pid_int):
                time.sleep(0.05)
                continue
            return None
        except (OSError, subprocess.SubprocessError):
            return None
    return None


_DARWIN_LIBPROC = None
_DARWIN_PROC_INIT = False
_PROC_PIDTBSDINFO = 3
_PROC_PIDTASKINFO = 4
_DARWIN_STATE_MAP = {1: "I", 2: "R", 3: "S", 4: "T", 5: "Z"}


class _ProcBsdInfo(ctypes.Structure):
    _fields_ = [
        ("pbi_flags", ctypes.c_uint32),
        ("pbi_status", ctypes.c_uint32),
        ("pbi_xstatus", ctypes.c_uint32),
        ("pbi_pid", ctypes.c_uint32),
        ("pbi_ppid", ctypes.c_uint32),
        ("pbi_uid", ctypes.c_uint32),
        ("pbi_gid", ctypes.c_uint32),
        ("pbi_ruid", ctypes.c_uint32),
        ("pbi_rgid", ctypes.c_uint32),
        ("pbi_svuid", ctypes.c_uint32),
        ("pbi_svgid", ctypes.c_uint32),
        ("rfu_1", ctypes.c_uint32),
        ("pbi_comm", ctypes.c_char * 16),
        ("pbi_name", ctypes.c_char * 32),
        ("pbi_nfiles", ctypes.c_uint32),
        ("pbi_pgid", ctypes.c_uint32),
        ("pbi_pjobc", ctypes.c_uint32),
        ("e_tdev", ctypes.c_uint32),
        ("e_tpgid", ctypes.c_uint32),
        ("pbi_nice", ctypes.c_int32),
        ("pbi_start_tvsec", ctypes.c_uint64),
        ("pbi_start_tvusec", ctypes.c_uint64),
    ]


class _ProcTaskInfo(ctypes.Structure):
    _fields_ = [
        ("pti_virtual_size", ctypes.c_uint64),
        ("pti_resident_size", ctypes.c_uint64),
        ("pti_total_user", ctypes.c_uint64),
        ("pti_total_system", ctypes.c_uint64),
        ("pti_threads_user", ctypes.c_uint64),
        ("pti_threads_system", ctypes.c_uint64),
        ("pti_policy", ctypes.c_int32),
        ("pti_faults", ctypes.c_int32),
        ("pti_pageins", ctypes.c_int32),
        ("pti_cow_faults", ctypes.c_int32),
        ("pti_messages_sent", ctypes.c_int32),
        ("pti_messages_received", ctypes.c_int32),
        ("pti_syscalls_mach", ctypes.c_int32),
        ("pti_syscalls_unix", ctypes.c_int32),
        ("pti_csw", ctypes.c_int32),
        ("pti_threadnum", ctypes.c_int32),
        ("pti_numrunning", ctypes.c_int32),
        ("pti_priority", ctypes.c_int32),
    ]


def _get_darwin_libproc():
    global _DARWIN_LIBPROC, _DARWIN_PROC_INIT
    if _DARWIN_PROC_INIT:
        return _DARWIN_LIBPROC
    _DARWIN_PROC_INIT = True
    if sys.platform != "darwin":
        return None
    try:
        lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidinfo.restype = ctypes.c_int
        _DARWIN_LIBPROC = lib
    except (OSError, AttributeError):
        _DARWIN_LIBPROC = None
    return _DARWIN_LIBPROC


def _darwin_libproc_row(pid_int: int) -> tuple[int, Stat] | None:
    """Read (uid, Stat) directly from macOS kernel via libproc proc_pidinfo without spawning ``ps``."""
    lib = _get_darwin_libproc()
    if lib is None:
        return None
    bsd = _ProcBsdInfo()
    sz = ctypes.sizeof(bsd)
    ret = lib.proc_pidinfo(pid_int, _PROC_PIDTBSDINFO, 0, ctypes.byref(bsd), sz)
    if ret != sz:
        return None
    state = _DARWIN_STATE_MAP.get(bsd.pbi_status, "S")
    raw_name = bsd.pbi_name or bsd.pbi_comm
    comm = raw_name.decode("utf-8", "replace").strip()
    rss_pages = 0
    task = _ProcTaskInfo()
    tsz = ctypes.sizeof(task)
    if lib.proc_pidinfo(pid_int, _PROC_PIDTASKINFO, 0, ctypes.byref(task), tsz) == tsz:
        rss_pages = int(task.pti_resident_size) // _PAGE_SIZE
    try:
        sess = os.getsid(pid_int)
    except OSError:
        sess = int(bsd.pbi_pgid)
    return int(bsd.pbi_uid), Stat(comm, state, int(bsd.pbi_ppid), int(bsd.pbi_pgid), sess, int(bsd.pbi_start_tvsec), rss_pages)


def is_zombie_or_gone(pid) -> bool | None:
    """On non-/proc systems, True if ``pid`` is gone or a zombie, False if alive, None if ``ps`` transiently timed out."""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return True
    if not _pid_exists(pid_int):
        return True
    if _HAS_PROC:
        found = stat(pid_int)
        return True if found is None else found.state == "Z"
    row = _darwin_libproc_row(pid_int)
    if row is not None:
        return row[1].state == "Z"
    try:
        out = _exec_ps(["ps", "-ww", "-o", "state=", "-p", str(pid_int)], timeout=5).strip()
    except (subprocess.TimeoutExpired, OSError):
        return None if _pid_exists(pid_int) else True
    except subprocess.SubprocessError:
        return True if not _pid_exists(pid_int) else None
    if not out:
        return True if not _pid_exists(pid_int) else None
    return out[:1] == "Z"


def user_argvs() -> list[str] | None:
    """Command lines of live processes owned by ``os.getuid()`` on non-/proc systems, or None if unavailable."""
    try:
        out = _exec_ps(["ps", "-axww", "-o", "uid=,args="], timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    uid = os.getuid()
    lines: list[str] = []
    for raw in out.splitlines():
        parts = raw.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit() and int(parts[0]) == uid:
            lines.append(parts[1])
    return lines


def _darwin_ps_row(pid):
    try:
        pid_int = int(pid)
        if not _pid_exists(pid_int):
            return None
        fast = _darwin_libproc_row(pid_int)
        if fast is not None:
            return fast
        out = _run_darwin_ps(["ps", "-ww", "-o", "uid=,state=,ppid=,pgid=,rss=,lstart=,comm=", "-p", str(pid_int)], pid_int)
        if not out:
            return None
        parts = out.split(None, 10)
        if len(parts) < 11:
            return None
        uid = int(parts[0])
        state = parts[1][:1]
        ppid = int(parts[2])
        pgrp = int(parts[3])
        rss_kb = int(parts[4])
        lstart = " ".join(parts[5:10])
        comm = os.path.basename(parts[10].strip())
        start_sec = int(time.mktime(time.strptime(lstart, "%a %b %d %H:%M:%S %Y")))
        try:
            sess = os.getsid(pid_int)
        except OSError:
            sess = pgrp
        return uid, Stat(comm, state, ppid, pgrp, sess, start_sec, (rss_kb * 1024) // _PAGE_SIZE)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def stat_with_uid(pid) -> tuple[int, Stat] | None:
    """``(uid, stat)`` of ``pid`` in a single lookup; None when gone or unreadable."""
    if not _HAS_PROC:
        return _darwin_ps_row(pid)
    found = stat(pid)
    if found is None:
        return None
    uid = pid_uid(pid)
    return None if uid is None else (uid, found)


def stat(pid) -> Stat | None:
    """``pid``'s stat; None when the process has gone or its stat cannot be read, decoded or parsed."""
    if not _HAS_PROC:
        row = _darwin_ps_row(pid)
        return None if row is None else row[1]
    try:
        raw = (Path("/proc") / str(pid) / "stat").read_text()
        fields = raw[raw.rindex(")") + 1:].split()
        return Stat(raw[raw.index("(") + 1:raw.rindex(")")], fields[0], int(fields[1]), int(fields[2]),
                    int(fields[3]), int(fields[19]), int(fields[21]))
    except (OSError, ValueError, IndexError):
        return None


def pid_uid(pid) -> int | None:
    """Owner UID of ``pid``, or None when it cannot be read."""
    if not _HAS_PROC:
        row = _darwin_ps_row(pid)
        return None if row is None else row[0]
    try:
        return (Path("/proc") / str(pid)).stat().st_uid
    except OSError:
        return None


def pid_args(pid) -> str | None:
    """Command line of ``pid`` as a string, or None when it cannot be read."""
    if not _HAS_PROC:
        try:
            pid_int = int(pid)
        except (TypeError, ValueError):
            return None
        if not _pid_exists(pid_int):
            return None
        out = _run_darwin_ps(["ps", "-ww", "-o", "args=", "-p", str(pid_int)], pid_int)
        return out or None
    try:
        return (Path("/proc") / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return None


def pid_environ(pid) -> dict[str, str] | None:
    """The environment ``pid`` started with, or None when it cannot be read: /proc/<pid>/environ, on macOS what ``ps -E``
    reads (sysctl KERN_PROCARGS2). macOS hides it for Apple's own binaries (/bin/bash, /usr/bin/python3): None for them."""
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    if _HAS_PROC:
        try:
            raw = (Path("/proc") / str(pid_int) / "environ").read_bytes()
        except OSError:
            return None
        items = raw.split(b"\0")
    else:
        items = _darwin_environ(pid_int)
        if not items:
            return None
    return dict(item.decode("utf-8", "replace").split("=", 1) for item in items if b"=" in item)


def _darwin_environ(pid: int) -> list[bytes]:
    """The environment strings of ``pid`` on macOS; [] when they cannot be read."""
    return _darwin_procargs(pid)[1]


def darwin_argv(pid) -> list[bytes] | None:
    """``pid``'s argv on macOS as it was given (a newline stays one, where ``ps`` prints ``?``), None when it cannot be read.
    macOS shows it for every process of this user, Apple's own binaries too."""
    try:
        argv = _darwin_procargs(int(pid))[0]
    except (TypeError, ValueError):
        return None
    return argv or None


def _darwin_procargs(pid: int) -> tuple[list[bytes], list[bytes]]:
    """(argv, environment) of KERN_PROCARGS2 — argc, the executable's path, argv, then the environment, each NUL-ended —
    ([], []) when it cannot be read."""
    import ctypes

    try:
        libc = ctypes.CDLL(None, use_errno=True)
        argmax, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        if libc.sysctl((ctypes.c_int * 2)(1, 8), 2, ctypes.byref(argmax), ctypes.byref(size), None, 0) != 0:  # KERN_ARGMAX
            return [], []
        buf, size = ctypes.create_string_buffer(argmax.value), ctypes.c_size_t(argmax.value)
        if libc.sysctl((ctypes.c_int * 3)(1, 49, pid), 3, buf, ctypes.byref(size), None, 0) != 0:  # KERN_PROCARGS2
            return [], []
    except (OSError, AttributeError, ValueError):
        return [], []
    raw = buf.raw[:size.value]
    if len(raw) < 4:
        return [], []
    argc = int.from_bytes(raw[:4], "little")
    parts = raw[4:].partition(b"\0")[2].lstrip(b"\0").split(b"\0")
    return parts[:argc], [part for part in parts[argc:] if part]


def all_ppids() -> dict[int, int]:
    """Mapping of pid -> ppid for live processes."""
    parents: dict[int, int] = {}
    if not _HAS_PROC:
        try:
            out = _exec_ps(["ps", "-axo", "pid=,ppid="], timeout=5)
            for line in out.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    parents[int(parts[0])] = int(parts[1])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return parents
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            row = stat(entry.name)
            if row is not None:
                parents[int(entry.name)] = row.ppid
    return parents


def cpu_time_ms(pid) -> int | None:
    """Cumulative CPU time (user + sys) of ``pid`` in milliseconds, or None when gone or unreadable."""
    if _HAS_PROC:
        try:
            raw = (Path("/proc") / str(pid) / "stat").read_text()
            fields = raw[raw.rindex(")") + 1:].split()
            hz = os.sysconf("SC_CLK_TCK") if hasattr(os, "sysconf") else 100
            return (int(fields[11]) + int(fields[12])) * 1000 // max(1, hz)
        except (OSError, ValueError, IndexError):
            return None
    try:
        pid_int = int(pid)
    except (TypeError, ValueError):
        return None
    out = _run_darwin_ps(["ps", "-ww", "-o", "cputime=", "-p", str(pid_int)], pid_int)
    if not out:
        return None
    try:
        days_part, _, clock_part = out.rpartition("-")
        days = int(days_part) if days_part else 0
        pieces = clock_part.split(":")
        secs = float(pieces[-1])
        mins = int(pieces[-2]) if len(pieces) >= 2 else 0
        hours = int(pieces[-3]) if len(pieces) >= 3 else 0
        return int((((days * 24 + hours) * 60 + mins) * 60 + secs) * 1000)
    except (ValueError, IndexError):
        return None


def _darwin_sysctl_str(name: bytes) -> str | None:
    lib = _get_darwin_libproc()
    if lib is None:
        return None
    try:
        buf = ctypes.create_string_buffer(128)
        size = ctypes.c_size_t(len(buf))
        if lib.sysctlbyname(name, buf, ctypes.byref(size), None, 0) == 0 and size.value > 0:
            return buf.value.decode("utf-8", "replace").strip()
    except (OSError, AttributeError):
        return None
    return None


def boot_id() -> str:
    """This boot's id. Raises OSError when it cannot be read."""
    if _HAS_PROC:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    global _BOOT_ID
    if _BOOT_ID is None:
        value = _darwin_sysctl_str(b"kern.bootsessionuuid")
        if not value:
            try:
                value = _exec_ps(["sysctl", "-n", "kern.bootsessionuuid"], timeout=5).strip()
            except (OSError, subprocess.SubprocessError) as exc:
                raise OSError(f"kern.bootsessionuuid unavailable: {exc}") from None
        if not value:
            raise OSError("kern.bootsessionuuid empty")
        _BOOT_ID = value
    return _BOOT_ID


def proc_info(pid) -> tuple[str, int, str] | None:
    """(state letter, process group, start marker) of ``pid``, or None when there is none.

    Matches core/device_shim.py (which runs standalone on remote devices and cannot import covey).
    """
    info = stat(pid)
    if info is not None:
        return info.state, info.pgrp, str(info.start_ticks)
    if os.path.isdir("/proc/self"):
        return None  # Linux: the process is gone.
    try:
        out = subprocess.run(["ps", "-o", "state=,pgid=,lstart=", "-p", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=5).stdout.decode("utf-8", "replace").split(None, 2)
        return out[0], int(out[1]), out[2].strip()
    except (OSError, subprocess.SubprocessError, IndexError, ValueError):
        return None


def process_alive(pid, start=None) -> bool:
    """Whether ``pid`` runs (a zombie does not count) and, given ``start``, is still the process that began then."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    info = proc_info(pid)
    return bool(info) and info[0][:1] not in "ZX" and (start is None or info[2] == str(start))


# The number of read(2) in /proc/<pid>/syscall, by machine: x86_64's own table, and the generic one arm64 uses.
READ_SYSCALL = {"x86_64": 0, "amd64": 0, "aarch64": 63, "arm64": 63}


def terminal_read(pid, number) -> tuple[str, int] | None:
    """``(terminal, read count)`` while ``pid`` sits in a read(2) (syscall ``number``, ``READ_SYSCALL``) of a terminal
    (``/dev/pts/*`` or ``/dev/tty*``), the count being the reads it has finished (``syscr`` of /proc/<pid>/io): the same
    pair a while later means it has waited all along. None for any other process, one that is running, gone or not
    readable (another user's)."""
    base = Path("/proc") / str(pid)
    try:
        fields = (base / "syscall").read_text().split()
        if len(fields) < 2 or fields[0] != str(number):
            return None
        terminal = os.readlink(base / "fd" / str(int(fields[1], 16)))
        if not terminal.startswith(("/dev/pts/", "/dev/tty")):
            return None
        counts = dict(line.split(":", 1) for line in (base / "io").read_text().splitlines() if ":" in line)
        return terminal, int(counts["syscr"])
    except (OSError, ValueError, KeyError):
        return None
