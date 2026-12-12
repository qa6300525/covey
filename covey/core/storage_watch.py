"""What this process saw of its disk going wrong, kept in memory for the health snapshot, the diagnostics and the alert
(app/panels/storage_alerts.py, service/doctor_words.py):

- ``note_failure``: a write refused for want of space (``full``: EDQUOT "Disk quota exceeded", ENOSPC "No space left on
  device"). Once the state directory's disk is full every record write fails, and the log said only "OSError" (T784);
- ``watched``: a lock waited for or held, a record read, a stat, listing or read of a file, a folder made private, a
  journal append or another thread's wait for it, on the state directory's disk (``"<op> <file>"``: 等锁, 持锁, 查目录,
  列目录, 查文件, 读文件, 读记录, 建目录, 写文件, 等写完), that has not ended SLOW_SECONDS after it began.
  A watcher thread (``start``: Bridge, runner) looks every LOOK_EVERY seconds at what is in flight; one past SLOW_SECONDS
  has its thread's stack logged once ("slow <what>: … s so far, at …") and kept, the newest KEPT, with how long it took
  in the end, which the watcher logs at its next look ("slow <what> ended after … s": the first line says only "2.x s so
  far"). On Linux the line also says where the kernel holds that thread ("; syscall openat; wchan rpc_wait_bit_killable;
  kernel at …", ``kernel_of``): a Python stack ends at the open() or stat() an NFS call hangs in, the kernel's says on
  what. Some kernels say wchan 0 of every sleeping thread (5.4 here: a futex wait and an NFS openat in D state alike,
  2026-12-01); the system call is read all the same. A stack whose innermost FRAMES frames are none of this code's
  (an HTTPS read under a card's lock) ends with the innermost frame that is. A process without the watcher (a test,
  a command) only keeps the in-flight table, a dict entry a step.
- ``thread_words``: the same of any thread, now (core/loops.py Worker: a step left behind as stuck).

``snapshot`` is what the last RECENT seconds kept. Standard library only: core/locks.py and core/loops.py use it.
"""
from __future__ import annotations

import collections
import errno
import os
import platform
import site
import sys
import sysconfig
import threading
import time
import traceback

FULL_ERRNOS = frozenset({errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)})
SLOW_SECONDS = 2.0
LOOK_EVERY = 0.5
KEPT = 20
RECENT = 6 * 3600  # What ``snapshot`` says: the last six hours.
FRAMES = 8  # Of a slow step's stack, the innermost frames.
WHAT_CHARS = 80
# A thread's kernel side (kernel_of): the system call it is in, its wchan, and its kernel stack, which only a process with
# CAP_SYS_ADMIN may read (/proc/<pid>/task/<tid>/stack; others get EACCES and go without). None without /proc (macOS).
LINUX = sys.platform.startswith("linux")
PROC_TASKS = "/proc/self/task"
PROC_BYTES = 8192
# The names of the system calls a thread hangs in on a network disk, or waits in, by their x86_64 numbers; another
# machine's are said by number ("#56").
SYSCALL_NAMES = {
    0: "read", 1: "write", 2: "open", 3: "close", 4: "stat", 5: "fstat", 6: "lstat", 7: "poll", 8: "lseek", 16: "ioctl",
    17: "pread64", 18: "pwrite64", 23: "select", 35: "nanosleep", 44: "sendto", 45: "recvfrom", 72: "fcntl", 73: "flock",
    74: "fsync", 75: "fdatasync", 78: "getdents", 82: "rename", 83: "mkdir", 87: "unlink", 202: "futex",
    217: "getdents64", 230: "clock_nanosleep", 232: "epoll_wait", 257: "openat", 262: "newfstatat", 264: "renameat",
    270: "pselect6", 271: "ppoll", 281: "epoll_pwait", 316: "renameat2", 332: "statx",
} if platform.machine() in ("x86_64", "AMD64") else {}

_full: dict = {}
_slow: collections.deque = collections.deque(maxlen=KEPT)
_inflight: dict = {}  # id(watched) -> [what, thread ident, started (monotonic), its row once logged]
_ended: collections.deque = collections.deque(maxlen=KEPT * 5)  # Logged rows whose step has ended, for the watcher to log.
_watcher = None
_log = None


def full(exc) -> bool:
    """Whether ``exc`` is a write refused for want of space (a quota or a full disk)."""
    return isinstance(exc, OSError) and exc.errno in FULL_ERRNOS


def note_failure(exc, where) -> bool:
    """Keep ``exc`` when it is ``full`` (the latest one, with ``where`` it came from); whether it was."""
    if not full(exc):
        return False
    filename = getattr(exc, "filename", None)
    _full.update(at=time.time(), error=exc.strerror or type(exc).__name__, where=str(where)[:WHAT_CHARS],
                 directory=os.path.dirname(str(filename))[-120:] if filename else "",
                 count=int(_full.get("count") or 0) + 1)
    return True


def reason(exc) -> str:
    """An exception for a log line, its words when it is an OSError (no path: "OSError: Disk quota exceeded"), else its
    kind alone, as before."""
    said = getattr(exc, "strerror", None) if isinstance(exc, OSError) else None
    return f"{type(exc).__name__}: {said}" if said else type(exc).__name__


class watched:
    """A step that may hang on the disk (a lock waited for or held, a record read), told to the watcher while it runs:
    ``with watched("读记录 x.json"): ...``, or ``enter``/``leave`` around a hold that spans two calls."""

    __slots__ = ("what",)

    def __init__(self, what):
        self.what = what

    def __enter__(self):
        return self.enter()

    def __exit__(self, *exc):
        self.leave()
        return False

    def enter(self):
        _inflight[id(self)] = [self.what, threading.get_ident(), time.monotonic(), None]
        return self

    def leave(self):
        entry = _inflight.pop(id(self), None)
        if entry is not None and entry[3] is not None:
            entry[3]["seconds"] = round(time.monotonic() - entry[2], 1)  # How long it took in the end.
            entry[3]["ended"] = True
            _ended.append(entry[3])  # Logged by the watcher, not here: this thread may hold a lock, the log is on the disk.


def named(path) -> str:
    """``path`` for a ``watched`` step: its folder's name (its first 12 characters: a topic's folder is a 64-character id)
    and its own, "jobs/x.json", "001275fd5387/topic.json"."""
    path = str(path).rstrip("/")
    folder, _, name = path.rpartition("/")
    folder = folder.rpartition("/")[2][:12]
    return f"{folder}/{name}" if folder else name


def kernel_of(native_id) -> dict:
    """Where the kernel holds thread ``native_id`` of this process (threading's ``native_id``, the Linux TID):
    {"syscall": the system call it is in ("openat"; not when it runs outside one), "wchan": what it sleeps in (not "0":
    not asleep, or a kernel that does not say), "kernel": its kernel stack, innermost first, "a ← b"}, each only when it
    could be read; {} off Linux, for a thread that ended, or without the right to. Never raises."""
    found = {}
    if not LINUX or not native_id:
        return found
    base = f"{PROC_TASKS}/{int(native_id)}"
    call = _proc_text(base + "/syscall").split()  # "257 0xffffff9c 0x7f… …", "running", or "-1 …" (not in one).
    if call and call[0].isdigit():
        found["syscall"] = SYSCALL_NAMES.get(int(call[0])) or f"#{call[0]}"
    wchan = _proc_text(base + "/wchan").strip()
    if wchan and wchan != "0":
        found["wchan"] = wchan[:WHAT_CHARS]
    names = []
    for line in _proc_text(base + "/stack").splitlines():  # "[<0>] rpc_wait_bit_killable+0x1e/0xa0 [sunrpc]"
        words = line.split("]", 1)[-1].split()
        name = words[0].split("+", 1)[0] if words else ""
        if name and not name.startswith("0x"):  # An older kernel ends it with "[<ffffffffffffffff>] 0xffffffffffffffff".
            names.append(name)
    if names:
        found["kernel"] = " ← ".join(names[:FRAMES])
    return found


def _proc_text(path) -> str:
    try:
        with open(path, "rb") as handle:
            return handle.read(PROC_BYTES).decode("ascii", "replace")
    except (OSError, ValueError):  # Not there (ended, not Linux), or not to be read (stack: EACCES without CAP_SYS_ADMIN).
        return ""


def kernel_words(found) -> str:
    """``kernel_of``'s for a log line: "; syscall <s>; wchan <w>; kernel at <stack>", each part only when there is one."""
    words = f"; syscall {found['syscall']}" if found.get("syscall") else ""
    words += f"; wchan {found['wchan']}" if found.get("wchan") else ""
    return words + (f"; kernel at {found['kernel']}" if found.get("kernel") else "")


def thread_words(thread) -> str:
    """Where ``thread`` (a threading.Thread) is now, for a log line: "at <its Python stack>" and, on Linux, its
    ``kernel_words``; "" for a thread that is not running. Never raises."""
    try:
        frame = sys._current_frames().get(thread.ident)
        if frame is None:
            return ""
        return f"at {stack_of(frame)}" + kernel_words(kernel_of(getattr(thread, "native_id", None)))
    except Exception:  # noqa: BLE001 - only words for a log line
        return ""


def stack_of(frame) -> str:
    """The innermost FRAMES frames of ``frame``'s stack, innermost first: "core/store.py:466 _read ← app/x.py:12 f"; when
    none of them is this code's (an HTTPS read in urllib3), then " ← … ← " and the innermost one that is."""
    if frame is None:
        return ""
    found = traceback.extract_stack(frame)
    words = " ← ".join(_frame(row) for row in reversed(found[-FRAMES:]))
    if not any(_ours(row.filename) for row in found[-FRAMES:]):
        mine = next((row for row in reversed(found[:-FRAMES]) if _ours(row.filename)), None)
        if mine is not None:
            words += " ← … ← " + _frame(mine)
    return words


def _frame(row) -> str:
    return f"{_short(row.filename)}:{row.lineno} {row.name}"


def _library_dirs() -> tuple:
    """The directories of the Python library and installed packages (stdlib, site-packages: the venv's, the base
    interpreter's, the user's): a frame from anywhere else is this deployment's code, the core's or an extension's."""
    found = set()
    for given in (None, {"base": sys.base_prefix, "platbase": sys.base_exec_prefix}):
        try:
            paths = sysconfig.get_paths(vars=given) if given else sysconfig.get_paths()
        except Exception:  # noqa: BLE001 - only for naming frames
            continue
        found.update(paths[key] for key in ("stdlib", "platstdlib", "purelib", "platlib") if paths.get(key))
    try:
        found.add(site.getusersitepackages())
    except Exception:  # noqa: BLE001
        pass
    return tuple(sorted(os.path.realpath(folder).rstrip("/") + "/" for folder in found if folder))


LIBRARY = _library_dirs()


def _ours(path) -> bool:
    """Whether a frame's file is this deployment's code, not the library's ("<frozen …>" is the library's). By its name
    alone: a realpath would stat the release's files on the network disk, from the watcher, while that disk hangs."""
    path = str(path)
    return not path.startswith("<") and not path.startswith(LIBRARY)


def _short(path) -> str:
    path = str(path)
    mark = path.rfind("/covey/")
    return path[mark + 1:] if mark >= 0 else os.path.basename(path)


def look(now=None) -> list:
    """Log and keep each step in flight past SLOW_SECONDS not told yet, and log how long each one told that has ended took;
    the rows kept (the watcher's tick)."""
    now = time.monotonic() if now is None else now
    while _ended:
        row = _ended.popleft()
        if _log is not None:
            _log(f"slow {row['what']} ended after {row['seconds']} s")
    try:
        late = [entry for entry in list(_inflight.values()) if entry[3] is None and now - entry[2] >= SLOW_SECONDS]
    except RuntimeError:  # The table changed while it was copied: the next look sees it.
        return []
    if not late:
        return []
    frames = sys._current_frames()
    natives = {thread.ident: getattr(thread, "native_id", None) for thread in threading.enumerate()}
    rows = []
    for entry in late:
        what = str(entry[0])[:WHAT_CHARS]
        op, _, file = what.partition(" ")
        row = {"at": time.time(), "what": what, "op": op, "file": file, "seconds": round(now - entry[2], 1),
               "ended": False, "stack": stack_of(frames.get(entry[1])), **kernel_of(natives.get(entry[1]))}
        entry[3] = row
        _slow.append(row)
        rows.append(row)
        if _log is not None:
            _log(f"slow {row['what']}: {row['seconds']} s so far, at {row['stack']}{kernel_words(row)}")
    return rows


def start(log) -> None:
    """Start this process's watcher thread, once; ``log``: a line to the process's log."""
    global _watcher, _log
    _log = log
    if _watcher is not None and _watcher.is_alive():
        return

    def run():
        while True:
            time.sleep(LOOK_EVERY)
            try:
                look()
            except Exception:  # noqa: BLE001 - a look that failed is the next one's to make
                pass

    _watcher = threading.Thread(target=run, daemon=True, name="storage-watch")
    _watcher.start()


def snapshot(now=None) -> dict:
    """{"full": the latest refused write, "slow": the slow steps, newest first} of the last RECENT seconds; {} when there
    is none."""
    now = time.time() if now is None else now
    found = {}
    if _full and now - _full.get("at", 0) < RECENT:
        found["full"] = dict(_full)
    slow = [dict(row) for row in reversed(_slow) if now - row["at"] < RECENT]
    if slow:
        found["slow"] = slow
    return found


def reset() -> None:
    """Forget what was kept (tests)."""
    _full.clear()
    _slow.clear()
    _inflight.clear()
    _ended.clear()
