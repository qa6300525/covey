"""The 本机实时通道 (docs/runtime-locks.md): what a task runner writes reaches the Bridge's memory as it is written, over a
Unix datagram socket beside the runtime locks, so the Bridge's readers need not read it back from the network disk.

On only with COVEY_LIVE_CHANNEL=1 where COVEY_LOCK_ROOT is set (one writing host); otherwise nothing here runs. Each
message is a hint sent after its write is on the disk, which stays the record: one lost, late or refused leaves the
Bridge to catch up from the disk as before. Sending never waits (MSG_DONTWAIT); a socket that is full or gone keeps the
newest of each record for the next send. Standard library, core/env.py and core/file_lock.py only, and neither of those
imports this (an extension's isolated interpreter imports them: AGENTS.md rule 7)."""
from __future__ import annotations

import collections
import contextlib
import errno
import hashlib
import itertools
import json
import os
import re
import socket
import stat
import struct
import threading
import time
from pathlib import Path

import covey.core.env as cenv
from covey.core import file_lock

MAGIC = b"CVL1\n"  # Then one line of JSON (the header), then the body as it is.
VERSION = 1
FOLDERS = frozenset({"jobs", "questions", "held-notes"})  # core/store.py JOURNALED: the records sent as written.
RUN_SIGNALS = frozenset({"done", "exit", "request"})
HELLO_REASONS = frozenset({"start", "restarted"})
CHUNK = 60 * 1024  # A datagram at most: far under the default send buffer (224 KiB), so one never fills it.
PART_ROOM = 256  # Of a part's datagram, for its header.
MAX_PACKET = 4 << 20  # A message in parts at most; a larger one is not sent.
PART_TTL = 2.0  # A message whose parts are not all in this long after its first is dropped.
SNDBUF = 1 << 20
RCVBUF = 8 << 20  # Room for what comes while the Bridge's start reads the records (3-4 s for 5,900 jobs, T648).
PENDING_MAX = 256  # Messages kept for the next send while the socket is full or gone, the newest of each record.
KEPT_MAX = 64  # Records and checkpoints a runner sent, sent again when a restarted Bridge asks (resync).
BACKOFF = 1.0  # After the Bridge was not there, no try for this long: only the kept messages change.
GIVE_UP = 20  # Unexpected send errors in a row before a process sends no more.
SHORT = 100  # A longer socket path goes through its folder's descriptor (AF_UNIX takes ~108 bytes).
KEY = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,199}")  # A job key (core/jobs.py safe_slug) or a record's stem.
SENT, HOLD, DROP = "sent", "hold", "drop"


def enabled(environ=None) -> bool:
    """Enabled whenever COVEY_LOCK_ROOT is set (one writing host)."""
    return cenv.has(file_lock.LOCK_ROOT_ENV, environ)


def state_key(state_dir) -> str:
    """The state directory's name in the socket's (core/process.py service_key's): one Bridge per state directory."""
    return hashlib.sha256(str(Path(state_dir).expanduser().resolve()).encode()).hexdigest()[:24]


def address(state_dir, key=None) -> Path:
    """The Bridge's socket for ``state_dir``: ``<COVEY_LOCK_ROOT>/live-<key>.sock``."""
    return Path(cenv.get(file_lock.LOCK_ROOT_ENV)) / f"live-{key or state_key(state_dir)}.sock"


@contextlib.contextmanager
def reachable(path):
    """``path`` as a socket address: itself, or past SHORT bytes ``/proc/self/fd/<its folder>/<name>`` while inside."""
    path = Path(path)
    if len(os.fsencode(str(path))) < SHORT or not hasattr(os, "O_PATH") or not os.path.isdir("/proc/self/fd"):
        yield str(path)
        return
    fd = os.open(path.parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        yield f"/proc/self/fd/{fd}/{path.name}"
    finally:
        os.close(fd)


def record_name(name) -> bool:
    """A record file's name (core/store.py _record_name): ``*.json``, not a dot file, no path."""
    return isinstance(name, str) and name.endswith(".json") and not name.startswith(".") and "/" not in name


def job_key(value) -> bool:
    return isinstance(value, str) and KEY.fullmatch(value) is not None


def _int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def pack(header: dict, body: bytes = b"") -> bytes:
    return MAGIC + json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n" + bytes(body)


def unpack(data: bytes):
    """(header, body) of a datagram or a whole message; ValueError when it is not one."""
    if not data.startswith(MAGIC):
        raise ValueError("magic")
    end = data.find(b"\n", len(MAGIC))
    if end < 0:
        raise ValueError("header")
    header = json.loads(data[len(MAGIC):end].decode("utf-8"))
    if not isinstance(header, dict):
        raise ValueError("header")
    return header, data[end + 1:]


def split(packet: bytes, group: int) -> list:
    """The datagrams of one message: itself, or parts of at most CHUNK bytes (``t`` part, ``id``, ``i``, ``of``)."""
    if len(packet) <= CHUNK:
        return [packet]
    step = CHUNK - PART_ROOM
    count = -(-len(packet) // step)
    return [pack({"v": VERSION, "t": "part", "id": group, "i": index, "of": count}, packet[index * step:(index + 1) * step])
            for index in range(count)]


def refused(header: dict, key: str) -> str:
    """Why a whole message is not taken ('' when it is): its version, its state directory, its type and fields."""
    if header.get("v") != VERSION:
        return "version"
    if header.get("k") != key:
        return "key"
    if not all(_int(header.get(name)) for name in ("n", "m", "p")):
        return "header"
    kind = header.get("t")
    if kind == "rec":
        rev = header.get("rev")
        ok = header.get("f") in FOLDERS and record_name(header.get("r")) and (rev is None or _int(rev))
    elif kind == "trace":
        start, end = header.get("s"), header.get("e")
        ok = (job_key(header.get("key")) and _int(start) and _int(end) and 0 <= start <= end
              and isinstance(header.get("full"), bool))
    elif kind == "cp":
        path = header.get("path")
        ok = job_key(header.get("key")) and isinstance(path, str) and os.path.isabs(path)
    elif kind == "run":
        ok = job_key(header.get("key")) and header.get("what") in RUN_SIGNALS
    elif kind == "hello":
        ok = job_key(header.get("key")) and header.get("why") in HELLO_REASONS and isinstance(header.get("rel", ""), str)
    else:
        return "type"
    return "" if ok else kind


class Assembler:
    """A message sent in parts, put together again: per sender and group, within PART_TTL, MAX_PACKET at most."""

    def __init__(self, clock=time.monotonic):
        self.clock = clock
        self.groups = {}  # (pid, id) -> [deadline, of, {i: bytes}, size]

    def add(self, pid, header, body):
        """The whole message once its last part is in, else None; ValueError for a part that cannot be one."""
        group, index, count = header.get("id"), header.get("i"), header.get("of")
        if not (_int(group) and _int(index) and _int(count) and 0 <= index < count <= MAX_PACKET // (CHUNK - PART_ROOM) + 1):
            raise ValueError("part")
        now = self.clock()
        for name in [name for name, entry in self.groups.items() if entry[0] < now]:
            del self.groups[name]
        entry = self.groups.setdefault((pid, group), [now + PART_TTL, count, {}, 0])
        if entry[1] != count:
            del self.groups[(pid, group)]
            raise ValueError("part")
        if index not in entry[2]:
            entry[2][index] = body
            entry[3] += len(body)
        if entry[3] > MAX_PACKET:
            del self.groups[(pid, group)]
            raise ValueError("size")
        if len(entry[2]) < count:
            return None
        del self.groups[(pid, group)]
        return b"".join(entry[2][each] for each in range(count))


def _states(state_dir) -> frozenset:
    """The spellings a write's folder may have of ``state_dir``: as given (absolute) and resolved, read once."""
    return frozenset({os.path.abspath(str(state_dir)), str(Path(state_dir).resolve())})


class Sender:
    """A process's side: each message to the Bridge's socket at once and never waiting. A message that does not go
    (the socket full, the Bridge restarting or of an older release) is kept, the newest of each record, and goes
    first at the next send or at ``flush``; one without a slot (a trace's line) is dropped: the Bridge sees the gap."""

    def __init__(self, state_dir, *, path=None, clock=time.monotonic, log=None):
        self.states = _states(state_dir)
        self.key = state_key(state_dir)
        self.path = Path(path) if path is not None else address(state_dir, self.key)
        self.clock, self.log = clock, log
        self.lock = threading.Lock()  # Only around the kept messages and the socket's calls; never around a wait.
        self.sock = None
        self.folder_fd = None  # For a path past SHORT: /proc/self/fd/<it>/<name>.
        self.serial = itertools.count(1)
        self.groups = itertools.count(1)
        self.pending = collections.OrderedDict()  # slot -> packet not sent yet
        self.kept = collections.OrderedDict()  # slot -> (header, body) of the records and checkpoints sent: resync
        self.dropped = 0
        self.sent = 0
        self.failures = 0
        self.absent = False  # The last try found no Bridge there.
        self.quiet_until = 0.0
        self.off = False

    # What a process sends ----------------------------------------------------------------------------------------

    def record(self, folder, name, data, mono, parsed=None):
        rev = None
        if isinstance(parsed, dict):
            if _int(parsed.get("revision")):
                rev = parsed["revision"]
        else:
            try:
                value = json.loads(data)
                if isinstance(value, dict) and _int(value.get("revision")):
                    rev = value["revision"]
            except (ValueError, UnicodeDecodeError):
                return
        self.send({"t": "rec", "f": folder, "r": name, "rev": rev, "m": mono}, data, slot=("rec", folder, name), keep=True)

    def trace(self, key, start, end, full, line, mono=None):
        header = {"t": "trace", "key": key, "s": start, "e": end, "full": bool(full), "m": mono or time.monotonic_ns()}
        self.send(header, line, slot=("trace", key) if full else None)

    def checkpoint(self, key, path, stamp, body, mono=None):
        header = {"t": "cp", "key": key, "path": str(path), "st": list(stamp) if stamp else None,
                  "m": mono or time.monotonic_ns()}
        self.send(header, body, slot=("cp", key), keep=True)

    def run(self, key, what):
        self.send({"t": "run", "key": key, "what": what, "m": time.monotonic_ns()}, b"", slot=("run", key, what))

    def hello(self, key, release, why):
        self.send({"t": "hello", "key": key, "rel": str(release or ""), "why": why, "m": time.monotonic_ns()}, b"",
                  slot=("hello", key))

    def resync(self, key):
        """Again what this process last sent of each record and checkpoint, for a Bridge that started since (the inbox's
        bridge_restarted): its memory is as new as this process's writes at once."""
        self.hello(key, "", "restarted")
        with self.lock:
            kept = list(self.kept.items())
        for slot, (header, body) in kept:
            self.send(dict(header), body, slot=slot)

    # How it goes ---------------------------------------------------------------------------------------------------

    def send(self, header, body=b"", slot=None, keep=False) -> bool:
        """Whether ``header`` and ``body`` went now. Never raises, never waits."""
        if self.off:
            return False
        try:
            header = {"v": VERSION, "k": self.key, "p": os.getpid(), "n": next(self.serial), "d": self.dropped, **header}
            packet = pack(header, body)
            if len(packet) > MAX_PACKET:
                self.dropped += 1
                return False
            with self.lock:
                if keep and slot is not None:
                    self.kept.pop(slot, None)
                    self.kept[slot] = ({k: v for k, v in header.items() if k not in ("v", "k", "p", "n", "d")}, bytes(body))
                    while len(self.kept) > KEPT_MAX:
                        self.kept.popitem(last=False)
                if self.clock() < self.quiet_until or not self._drain():
                    self._hold(slot, packet)
                    return False
                outcome = self._try(packet)
                if outcome == HOLD:
                    self._hold(slot, packet)
                return outcome == SENT
        except Exception:  # noqa: BLE001 - a hint never fails its write
            return False

    def flush(self, timeout=0.5) -> bool:
        """The kept messages sent, waiting ``timeout`` seconds at most (a runner's last moment): True when none is left.
        Gives up at once when no Bridge is there."""
        deadline = time.monotonic() + max(0.0, timeout)
        while True:
            with self.lock:
                if self.off or not self.pending:
                    return not self.pending
                self.quiet_until = 0.0
                if self._drain():
                    return True
                if self.absent:
                    return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def close(self):
        with self.lock:
            for fd in (self.folder_fd,):
                if fd is not None:
                    os.close(fd)
            self.folder_fd = None
            if self.sock is not None:
                self.sock.close()
            self.sock = None

    def _hold(self, slot, packet):
        if slot is None:
            self.dropped += 1
            return
        self.pending.pop(slot, None)
        self.pending[slot] = packet
        while len(self.pending) > PENDING_MAX:
            self.pending.popitem(last=False)
            self.dropped += 1

    def _drain(self) -> bool:
        """The kept messages, oldest first, while they go: whether none is left. The caller holds ``lock``."""
        while self.pending:
            slot, packet = next(iter(self.pending.items()))
            outcome = self._try(packet)
            if outcome == HOLD:
                return False
            del self.pending[slot]
        return True

    def _target(self) -> str:
        if len(os.fsencode(str(self.path))) < SHORT or not hasattr(os, "O_PATH") or not os.path.isdir("/proc/self/fd"):
            return str(self.path)
        if self.folder_fd is None:
            self.folder_fd = os.open(self.path.parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
        return f"/proc/self/fd/{self.folder_fd}/{self.path.name}"

    def _try(self, packet) -> str:
        """One message's datagrams, now: SENT, HOLD (try again later) or DROP. The caller holds ``lock``."""
        try:
            if self.sock is None:
                flags = socket.SOCK_DGRAM | getattr(socket, "SOCK_NONBLOCK", 0) | getattr(socket, "SOCK_CLOEXEC", 0)
                self.sock = socket.socket(socket.AF_UNIX, flags)
                if not hasattr(socket, "SOCK_NONBLOCK"):
                    self.sock.setblocking(False)
                try:
                    self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, SNDBUF)
                except OSError:
                    pass
            target = self._target()
            for data in split(packet, next(self.groups)):
                self.sock.sendto(data, socket.MSG_DONTWAIT, target)
        except OSError as exc:
            if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK, errno.ENOBUFS):
                self.absent = False
                return HOLD
            if exc.errno in (errno.ENOENT, errno.ECONNREFUSED, errno.ENOTCONN, errno.ENOTDIR):
                self.absent, self.quiet_until = True, self.clock() + BACKOFF
                return HOLD
            if exc.errno == errno.EMSGSIZE:
                self.dropped += 1
                return DROP
            self.failures += 1
            if self.failures >= GIVE_UP:
                self.off = True
                if self.log is not None:
                    self.log(f"本机实时通道：连续 {self.failures} 次发送出错（{type(exc).__name__}），这个进程不再发")
            return HOLD
        self.failures, self.absent = 0, False
        self.sent += 1
        return SENT


class Receiver:
    """The Bridge's side: its socket in COVEY_LOCK_ROOT (0600 in the 0700 directory core/file_lock.py checks), and the
    messages that come, put together and checked; those refused are counted by reason, never returned."""

    def __init__(self, state_dir, *, path=None, clock=time.monotonic):
        self.key = state_key(state_dir)
        self.path = Path(path) if path is not None else address(state_dir, self.key)
        self.assembler = Assembler(clock)
        self.refused = collections.Counter()
        self.sock = None
        self.inode = None

    def bind(self):
        """Make the socket; ValueError when the directory or what is at the path is not fit (nothing is changed then)."""
        root = cenv.get(file_lock.LOCK_ROOT_ENV)
        if root and Path(root) == self.path.parent:
            os.close(file_lock.open_root())  # Checked, and made when missing, as for a lock (docs/runtime-locks.md).
        folder_fd = os.open(self.path.parent, getattr(os, "O_PATH", os.O_RDONLY) | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            folder = os.fstat(folder_fd)
            if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.geteuid() or stat.S_IMODE(folder.st_mode) & 0o077:
                raise ValueError("the live channel's directory must be private (0700) and this user's")
            name = self.path.name
            target = (str(self.path)
                      if len(os.fsencode(str(self.path))) < SHORT or not os.path.isdir("/proc/self/fd")
                      else f"/proc/self/fd/{folder_fd}/{name}")
            try:
                info = os.lstat(target)
            except FileNotFoundError:
                pass
            else:
                if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
                    raise ValueError("something that is not this user's socket is at the live channel's path")
                os.unlink(target)  # Left by a Bridge that died: the instance lock says none runs.
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | getattr(socket, "SOCK_CLOEXEC", 0))
            try:
                sock.bind(target)
                os.chmod(target, 0o600)
                if os.name == "posix" and os.path.isdir("/proc"):
                    sock.setsockopt(socket.SOL_SOCKET, getattr(socket, "SO_PASSCRED", 16), 1)
                try:
                    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RCVBUF)
                except OSError:
                    pass
                self.inode = os.lstat(target).st_ino
            except BaseException:
                sock.close()
                raise
            self.sock = sock
        finally:
            os.close(folder_fd)
        return self

    def receive(self, timeout=None):
        """The next whole message taken: (header, body, sender's pid); None when none came within ``timeout``."""
        deadline = None if timeout is None else time.monotonic() + timeout
        space = socket.CMSG_SPACE(struct.calcsize("iII"))
        while True:
            left = None if deadline is None else max(0.0, deadline - time.monotonic())
            self.sock.settimeout(left)
            try:
                data, ancillary, flags, _ = self.sock.recvmsg(CHUNK + 4096, space)
            except (socket.timeout, BlockingIOError):
                return None
            pid, uid = _credentials(ancillary)
            if uid is not None and uid != os.geteuid():
                self.refused["uid"] += 1
                continue
            if not data:  # wake()
                return None
            if flags & getattr(socket, "MSG_TRUNC", 0x20):
                self.refused["size"] += 1
                continue
            try:
                header, body = unpack(data)
                if header.get("t") == "part":
                    whole = self.assembler.add(pid, header, body)
                    if whole is None:
                        continue
                    header, body = unpack(whole)
            except (ValueError, UnicodeDecodeError) as exc:
                self.refused[str(exc) if str(exc) in ("part", "size") else "format"] += 1
                continue
            reason = refused(header, self.key)
            if reason:
                self.refused[reason] += 1
                continue
            return header, body, pid if pid is not None else header.get("p")

    def wake(self):
        """A thread waiting in ``receive`` returns (with nothing taken): a datagram to this socket that is no message."""
        try:
            with reachable(self.path) as target, socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as poke:
                poke.sendto(b"", socket.MSG_DONTWAIT, target)
        except OSError:
            pass

    def close(self):
        """The socket closed and, when it is still this one's, its file removed."""
        sock, self.sock = self.sock, None
        if sock is None:
            return
        sock.close()
        try:
            with reachable(self.path) as target:
                if os.lstat(target).st_ino == self.inode:
                    os.unlink(target)
        except OSError:
            pass


def _credentials(ancillary):
    """(pid, uid) the kernel says sent a datagram (SCM_CREDENTIALS, SO_PASSCRED), (None, None) without them."""
    kind = getattr(socket, "SCM_CREDENTIALS", 2)
    for level, ctype, data in ancillary:
        if level == socket.SOL_SOCKET and ctype == kind and len(data) >= struct.calcsize("iII"):
            pid, uid, _ = struct.unpack("iII", data[:struct.calcsize("iII")])
            return pid, uid
    return None, None


# A process's role ----------------------------------------------------------------------------------------------------
# The Bridge's own writes go to its memory (``serve_local``), a task runner's to the Bridge (``connect``); any other
# process (a command, a test) has neither and ``wrote`` returns at once.

_sender = None
_local = None  # (states, record(folder, name, data, mono), trace(key, start, end, full, line) or None) of the Bridge.


def connect(state_dir, *, log=None):
    """This process (a task runner) sends its writes to the Bridge of ``state_dir`` from now on, when the channel is on:
    the Sender, or None."""
    global _sender
    if not enabled():
        return None
    try:
        sender = Sender(state_dir, log=log)
    except (OSError, ValueError):
        return None
    _sender = sender
    return sender


def serve_local(state_dir, callback, traces=None):
    """This process (the Bridge) hands its own record writes in ``state_dir`` to ``callback(folder, name, data, mono)``,
    and the lines it adds to a task's trace to ``traces(key, start, end, full, line)``."""
    global _local
    _local = (_states(state_dir), callback, traces)


def wrote(folder, name, data, *, mono=None, record=None):
    """core/state.py atomic_write_bytes' hook, once ``name`` is written in ``folder`` (renamed in place): to the
    Bridge's memory or to the Bridge, for the records of FOLDERS; nothing in any other process. Never raises."""
    local, sender = _local, _sender
    if local is None and sender is None:
        return
    try:
        folder = os.path.abspath(str(folder))
        base = os.path.basename(folder)
        if base not in FOLDERS:
            return
        parent = os.path.dirname(folder)
        stamp = time.monotonic_ns() if mono is None else mono  # Captured under the writer's lock to preserve write order.
        if local is not None and parent in local[0]:
            local[1](base, name, record if isinstance(record, dict) else bytes(data), stamp)
        elif sender is not None and parent in sender.states:
            if isinstance(record, dict):
                sender.record(base, name, bytes(data), stamp, parsed=record)
            else:
                sender.record(base, name, bytes(data), stamp)
    except Exception:  # noqa: BLE001 - a hint never fails its write
        pass


def traced(state_dir, key, start, end, full, line):
    """core/trace_store.py save_trace's hook: bytes ``start``..``end`` of task ``key``'s trace file are ``line`` (the whole
    file when ``full``): to the Bridge's memory or to the Bridge. Never raises."""
    local, sender = _local, _sender
    if local is None and sender is None:
        return
    try:
        state = os.path.abspath(str(state_dir))
        if local is not None and local[2] is not None and state in local[0]:
            local[2](key, start, end, full, bytes(line))
        elif sender is not None and state in sender.states:
            sender.trace(key, start, end, full, bytes(line))
    except Exception:  # noqa: BLE001 - a hint never fails its write
        pass


def local_active() -> bool:
    """Whether this process registers a local in-memory receiver (the Bridge)."""
    return _local is not None


def sender():
    return _sender


def reset():
    """No role any more (tests; a process that stops sending)."""
    global _sender, _local
    if _sender is not None:
        _sender.close()
    _sender = _local = None
