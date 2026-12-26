"""内嵌直连 Web Terminal 网关与 PTY 生命周期 (COVEY_TERMINAL_LISTEN, default off).

Data plane stays 100% browser <-> local host over direct WebSocket (WSS behind Merlin/reverse proxy):
- Control plane (``web-inbox`` ``terminal_ticket``) only mints an in-memory 256-bit single-use ticket (30s TTL).
- Handshake enforces Origin allowlist (403 on missing/disallowed) and rejects any URL query parameters.
- First-frame auth within 3s atomically consumes the ticket before spawning/attaching a stdlib PTY session.
- Never touches ``core/locks.py`` record locks; never logs tickets, keystrokes, passwords or terminal output.
"""
from __future__ import annotations

import codecs
from collections import deque
import dataclasses
import errno
import fcntl
import json
import os
from pathlib import Path
import pty
import secrets
import selectors
import signal
import socket
import struct
import subprocess
import termios
import threading
import time
from typing import Any

from covey.core import web_terminal as core_term
from covey.core import workspaces as ws_core

_MAX_HTTP_HEAD = 8192
_MAX_WS_PAYLOAD = 256 * 1024
_DEFAULT_KILL_GRACE = 3.0


@dataclasses.dataclass
class TicketRecord:
    """In-memory single-use handshake ticket (never serialized to disk or logs)."""
    cwd: Path
    owner_open_id: str
    attach_id: str
    issued_at: float
    expires_at: float


class TicketStore:
    """Thread-safe in-memory single-use ticket store with strict TTL."""

    def __init__(self, ttl_seconds: float = core_term.TICKET_TTL_SECONDS) -> None:
        self._ttl = float(ttl_seconds)
        self._lock = threading.Lock()
        self._tickets: dict[str, TicketRecord] = {}

    def issue(self, cwd: Path, owner_open_id: str, attach_id: str = "", now: float | None = None) -> tuple[str, float]:
        ts = time.monotonic() if now is None else now
        token = secrets.token_urlsafe(32)
        exp = ts + self._ttl
        with self._lock:
            self._prune_locked(ts)
            self._tickets[token] = TicketRecord(
                cwd=cwd,
                owner_open_id=str(owner_open_id or ""),
                attach_id=str(attach_id or "").strip(),
                issued_at=ts,
                expires_at=exp,
            )
        return token, time.time() + self._ttl

    def consume(self, token: str, now: float | None = None) -> TicketRecord | None:
        key = str(token or "").strip()
        if not key:
            return None
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._prune_locked(ts)
            rec = self._tickets.pop(key, None)
        if rec is None or ts > rec.expires_at:
            return None
        return rec

    def _prune_locked(self, now: float) -> None:
        expired = [k for k, v in self._tickets.items() if now > v.expires_at]
        for k in expired:
            self._tickets.pop(k, None)


class _RateLimiter:
    """Per-source-IP sliding window counter for failed handshakes/auth."""

    def __init__(self, limit: int = 20, window_seconds: float = 60.0) -> None:
        self._limit = limit
        self._window = window_seconds
        self._lock = threading.Lock()
        self._hits: dict[str, deque[float]] = {}

    def is_limited(self, ip: str, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.get(ip)
            if not q:
                return False
            while q and ts - q[0] > self._window:
                q.popleft()
            return len(q) >= self._limit

    def record_failure(self, ip: str, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            q = self._hits.setdefault(ip, deque())
            while q and ts - q[0] > self._window:
                q.popleft()
            q.append(ts)


class WsClosed(Exception):
    """Raised when a WebSocket peer closes or drops the connection."""


class WsConn:
    """Minimal RFC 6455 server-side WebSocket connection over a blocking TCP socket."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self._send_lock = threading.Lock()
        self._closed = False
        self._buf = bytearray()

    @property
    def closed(self) -> bool:
        return self._closed

    def _read_exact(self, n: int, deadline: float | None) -> bytes:
        while len(self._buf) < n:
            if deadline is not None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("ws read timeout")
                self.sock.settimeout(rem)
            else:
                self.sock.settimeout(None)
            try:
                chunk = self.sock.recv(max(4096, n - len(self._buf)))
            except socket.timeout as exc:
                raise TimeoutError("ws read timeout") from exc
            except OSError as exc:
                raise WsClosed(str(exc)) from exc
            if not chunk:
                raise WsClosed("eof")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_message(self, timeout: float | None = None) -> tuple[int, bytes]:
        """Read one complete text/binary message (handling ping/pong/close and fragmentation)."""
        deadline = (time.monotonic() + timeout) if timeout is not None else None
        frag_op: int | None = None
        frag_data = bytearray()
        while True:
            head = self._read_exact(2, deadline)
            fin = bool(head[0] & 0x80)
            opcode = head[0] & 0x0F
            masked = bool(head[1] & 0x80)
            length = head[1] & 0x7F
            if not masked:
                self.close(1002, "unmasked client frame")
                raise WsClosed("unmasked frame")
            if length == 126:
                length = struct.unpack("!H", self._read_exact(2, deadline))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8, deadline))[0]
            if length > _MAX_WS_PAYLOAD:
                self.close(1009, "message too big")
                raise WsClosed("message too big")
            mask = self._read_exact(4, deadline)
            payload = core_term.unmask_bytes(self._read_exact(length, deadline), mask) if length else b""
            if opcode == core_term.OP_PING:
                self.send_raw(core_term.encode_ws_frame(core_term.OP_PONG, payload))
                continue
            if opcode == core_term.OP_PONG:
                continue
            if opcode == core_term.OP_CLOSE:
                self.close(1000, "")
                raise WsClosed("peer close")
            if opcode in (core_term.OP_TEXT, core_term.OP_BIN):
                if fin and frag_op is None:
                    return opcode, payload
                frag_op = opcode
                frag_data = bytearray(payload)
            elif opcode == core_term.OP_CONT:
                if frag_op is None:
                    self.close(1002, "unexpected continuation")
                    raise WsClosed("unexpected continuation")
                frag_data.extend(payload)
                if len(frag_data) > _MAX_WS_PAYLOAD:
                    self.close(1009, "message too big")
                    raise WsClosed("message too big")
                if fin:
                    op, out = frag_op, bytes(frag_data)
                    frag_op = None
                    return op, out
            else:
                self.close(1002, "unsupported opcode")
                raise WsClosed("unsupported opcode")

    def send_raw(self, frame: bytes) -> bool:
        with self._send_lock:
            if self._closed:
                return False
            try:
                self.sock.sendall(frame)
                return True
            except OSError:
                self._closed = True
                return False

    def send_json(self, obj: dict[str, Any]) -> bool:
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self.send_raw(core_term.encode_ws_frame(core_term.OP_TEXT, data))

    def send_ping(self) -> bool:
        return self.send_raw(core_term.encode_ws_frame(core_term.OP_PING, b"covey-hb"))

    def close(self, code: int = 1000, reason: str = "") -> None:
        with self._send_lock:
            if self._closed:
                return
            self._closed = True
            try:
                self.sock.sendall(core_term.encode_close_frame(code, reason))
            except OSError:
                pass
            try:
                self.sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                self.sock.close()
            except OSError:
                pass


def _signal_session(sid: int, sig: int) -> bool:
    """Send ``sig`` to the PTY process group and any child process groups in the same POSIX session."""
    hit = False
    try:
        os.killpg(sid, sig)
        hit = True
    except ProcessLookupError:
        pass
    except OSError:
        pass
    try:
        for entry in os.scandir("/proc"):
            if not entry.name.isdigit():
                continue
            pid = int(entry.name)
            try:
                if os.getsid(pid) == sid:
                    os.kill(pid, sig)
                    hit = True
            except OSError:
                continue
    except OSError:
        pass
    return hit


def _attach_ctty() -> None:
    """Make stdin (the PTY slave) the controlling terminal of the new session."""
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError:
        pass


class PtySession:
    """One POSIX PTY shell session with a 64 KiB output ring buffer and clean process-group teardown."""

    def __init__(
        self,
        session_id: str,
        cwd: Path,
        cols: int,
        rows: int,
        shell_argv: list[str] | None = None,
        ring_bytes: int = core_term.RING_BUFFER_BYTES,
        kill_grace: float = _DEFAULT_KILL_GRACE,
    ) -> None:
        self.session_id = session_id
        self.cwd = cwd
        self._ring_max = max(1024, int(ring_bytes))
        self._kill_grace = float(kill_grace)
        self._lock = threading.Lock()
        self._ring = bytearray()
        self._conn: WsConn | None = None
        self._closed = False
        self.last_activity = time.monotonic()
        self.detached_at: float | None = None
        self.idle_warned = False
        self.last_ping_at = time.monotonic()
        self.exit_code: int | None = None

        master_fd, slave_fd = pty.openpty()
        self._master_fd: int | None = master_fd
        self._set_winsize_fd(master_fd, cols, rows)

        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        argv = shell_argv if shell_argv else [core_term.default_shell(), "-i"]
        try:
            self._proc = subprocess.Popen(
                argv,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=str(cwd),
                env=env,
                start_new_session=True,
                close_fds=True,
                preexec_fn=_attach_ctty,
            )
        except Exception:
            os.close(master_fd)
            os.close(slave_fd)
            self._master_fd = None
            raise
        os.close(slave_fd)
        self.pid = self._proc.pid
        self.pgid = self._proc.pid
        self._reader = threading.Thread(target=self._read_loop, name=f"term-pty-{session_id[:8]}", daemon=True)
        self._reader.start()

    @staticmethod
    def _set_winsize_fd(fd: int, cols: int, rows: int) -> None:
        c, r = core_term.clamp_size(cols, rows)
        try:
            fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", r, c, 0, 0))
        except OSError:
            pass

    @property
    def alive(self) -> bool:
        with self._lock:
            return not self._closed and self._proc.poll() is None

    def attach(self, conn: WsConn, cols: int, rows: int) -> str:
        """Attach a WebSocket client, resize PTY, and return buffered ring text."""
        prev: WsConn | None = None
        with self._lock:
            prev = self._conn
            self._conn = conn
            self.detached_at = None
            self.last_activity = time.monotonic()
            self.idle_warned = False
            self.last_ping_at = time.monotonic()
            snapshot = self._ring.decode("utf-8", errors="replace")
            fd = self._master_fd
        if prev is not None and prev is not conn:
            prev.close(4002, "reattached elsewhere")
        if fd is not None:
            self._set_winsize_fd(fd, cols, rows)
        return snapshot

    def detach(self, conn: WsConn) -> None:
        with self._lock:
            if self._conn is conn:
                self._conn = None
                if not self._closed:
                    self.detached_at = time.monotonic()

    def write_input(self, data: str) -> bool:
        raw = data.encode("utf-8", errors="replace")
        with self._lock:
            fd = self._master_fd
            if fd is None or self._closed:
                return False
            self.last_activity = time.monotonic()
            self.idle_warned = False
        try:
            view = memoryview(raw)
            written = 0
            while written < len(view):
                n = os.write(fd, view[written:])
                if n <= 0:
                    return False
                written += n
            return True
        except OSError:
            return False

    def resize(self, cols: int, rows: int) -> None:
        with self._lock:
            fd = self._master_fd
            self.last_activity = time.monotonic()
        if fd is not None:
            self._set_winsize_fd(fd, cols, rows)

    def current_conn(self) -> WsConn | None:
        with self._lock:
            return self._conn

    def _read_loop(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")("replace")
        sel = selectors.DefaultSelector()
        fd = self._master_fd
        if fd is None:
            return
        try:
            sel.register(fd, selectors.EVENT_READ)
            while True:
                events = sel.select(timeout=0.5)
                if not events:
                    if self._closed or self._proc.poll() is not None:
                        break
                    continue
                try:
                    chunk = os.read(fd, 4096)
                except OSError as exc:
                    if exc.errno in (errno.EIO, errno.EBADF):
                        break
                    continue
                if not chunk:
                    break
                text = decoder.decode(chunk)
                with self._lock:
                    self.last_activity = time.monotonic()
                    self.idle_warned = False
                    self._ring.extend(chunk)
                    if len(self._ring) > self._ring_max:
                        del self._ring[: len(self._ring) - self._ring_max]
                    conn = self._conn
                if text and conn is not None:
                    if not conn.send_json({"type": "data", "data": text}):
                        self.detach(conn)
        finally:
            try:
                sel.close()
            except Exception:
                pass
            tail = decoder.decode(b"", final=True)
            code = self._proc.poll()
            with self._lock:
                self.exit_code = code
                conn = self._conn
                self._closed = True
            if tail and conn is not None:
                conn.send_json({"type": "data", "data": tail})
            if conn is not None:
                conn.send_json({"type": "exit", "code": code if code is not None else 0})
                conn.close(1000, "pty exited")

    def terminate(self, reason: str = "terminated") -> None:
        """Terminate the entire PTY process group (SIGHUP -> grace -> SIGKILL) and close master fd."""
        with self._lock:
            self._closed = True
            conn = self._conn
            self._conn = None
            fd = self._master_fd
            self._master_fd = None
        if conn is not None:
            conn.send_json({"type": "closed", "reason": reason})
            conn.close(1000, reason)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        _signal_session(self.pgid, signal.SIGHUP)
        deadline = time.monotonic() + self._kill_grace
        while time.monotonic() < deadline:
            if self._proc.poll() is not None and not _signal_session(self.pgid, 0):
                break
            time.sleep(0.05)
        _signal_session(self.pgid, signal.SIGKILL)
        if self._proc.poll() is None:
            try:
                self._proc.kill()
            except OSError:
                pass
        try:
            self._proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            pass
        self.exit_code = self._proc.poll()


def _http_reply(sock: socket.socket, status: int, reason: str, body: str = "") -> None:
    payload = body.encode("utf-8")
    head = (
        f"HTTP/1.1 {status} {reason}\r\n"
        f"Content-Type: text/plain; charset=utf-8\r\n"
        f"Content-Length: {len(payload)}\r\n"
        f"Cache-Control: no-store\r\n"
        f"Connection: close\r\n\r\n"
    ).encode("ascii")
    try:
        sock.sendall(head + payload)
    except OSError:
        pass


def _read_http_head(sock: socket.socket, timeout: float = 5.0) -> bytes:
    sock.settimeout(timeout)
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > _MAX_HTTP_HEAD:
            raise ValueError("header too large")
    return bytes(buf)


class TerminalGateway:
    """Standalone stdlib WebSocket + PTY gateway bound to the configured local listen address."""

    def __init__(
        self,
        config: core_term.TerminalConfig,
        tickets: TicketStore,
        log=None,
        *,
        max_sessions: int = core_term.MAX_SESSIONS,
        auth_timeout: float = core_term.AUTH_TIMEOUT_SECONDS,
        heartbeat_seconds: float = core_term.HEARTBEAT_SECONDS,
        idle_seconds: float | None = None,
        detach_seconds: float | None = None,
        kill_grace: float = _DEFAULT_KILL_GRACE,
        shell_argv: list[str] | None = None,
    ) -> None:
        self.config = config
        self.tickets = tickets
        self._log = log or (lambda _msg: None)
        self.max_sessions = max(1, int(max_sessions))
        self.auth_timeout = float(auth_timeout)
        self.heartbeat_seconds = float(heartbeat_seconds)
        self.idle_seconds = float(idle_seconds if idle_seconds is not None else config.idle_minutes * 60)
        self.detach_seconds = float(detach_seconds if detach_seconds is not None else config.detach_minutes * 60)
        self._kill_grace = float(kill_grace)
        self._shell_argv = shell_argv
        self._limiter = _RateLimiter()
        self._lock = threading.Lock()
        self._sessions: dict[str, PtySession] = {}
        self._stop = threading.Event()
        self._sock: socket.socket | None = None
        self.bound_port: int = 0

    def bind(self) -> int:
        host = self.config.bind_host or "::"
        port = self.config.bind_port
        is_v6 = ":" in host
        family = socket.AF_INET6 if is_v6 else socket.AF_INET
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if is_v6:
            try:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
            sock.bind((host, port, 0, 0))
        else:
            sock.bind((host, port))
        sock.listen(32)
        sock.settimeout(0.5)
        self._sock = sock
        self.bound_port = int(sock.getsockname()[1])
        return self.bound_port

    def serve(self, stop_event: threading.Event | None = None) -> None:
        if self._sock is None:
            self.bind()
        watchdog = threading.Thread(target=self._watchdog_loop, args=(stop_event,), name="term-watchdog", daemon=True)
        watchdog.start()
        try:
            while not self._stop.is_set() and (stop_event is None or not stop_event.is_set()):
                try:
                    client, addr = self._sock.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                peer_ip = str(addr[0]) if addr else "unknown"
                threading.Thread(
                    target=self._handle_client,
                    args=(client, peer_ip),
                    name="term-client",
                    daemon=True,
                ).start()
        finally:
            self.close()

    def active_session_ids(self) -> list[str]:
        with self._lock:
            return list(self._sessions.keys())

    def close(self) -> None:
        self._stop.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for sess in sessions:
            try:
                sess.terminate("gateway_shutdown")
            except Exception:
                pass

    def _watchdog_loop(self, stop_event: threading.Event | None) -> None:
        while not self._stop.is_set() and (stop_event is None or not stop_event.is_set()):
            self._stop.wait(1.0)
            if self._stop.is_set():
                break
            now = time.monotonic()
            to_reap: list[tuple[str, PtySession, str]] = []
            with self._lock:
                items = list(self._sessions.items())
            for sid, sess in items:
                if not sess.alive:
                    to_reap.append((sid, sess, "exited"))
                    continue
                conn = sess.current_conn()
                if sess.detached_at is not None and (now - sess.detached_at) >= self.detach_seconds:
                    to_reap.append((sid, sess, "detach_timeout"))
                    continue
                idle_for = now - sess.last_activity
                if idle_for >= self.idle_seconds:
                    to_reap.append((sid, sess, "idle_timeout"))
                    continue
                if conn is not None:
                    rem = self.idle_seconds - idle_for
                    if not sess.idle_warned and self.idle_seconds > 60 and rem <= 60:
                        sess.idle_warned = True
                        conn.send_json({"type": "idle_warning", "seconds": max(1, int(rem))})
                    if (now - sess.last_ping_at) >= self.heartbeat_seconds:
                        sess.last_ping_at = now
                        if not conn.send_ping():
                            sess.detach(conn)
            for sid, sess, reason in to_reap:
                with self._lock:
                    self._sessions.pop(sid, None)
                self._log(f"web terminal session={sid[:8]} reaped reason={reason}")
                sess.terminate(reason)

    def _handle_client(self, sock: socket.socket, peer_ip: str) -> None:
        if self._limiter.is_limited(peer_ip):
            _http_reply(sock, 429, "Too Many Requests", "Too many failed attempts\n")
            sock.close()
            return
        try:
            raw_head = _read_http_head(sock, timeout=5.0)
            method, target, headers = core_term.parse_http_request(raw_head)
        except Exception:
            self._limiter.record_failure(peer_ip)
            _http_reply(sock, 400, "Bad Request", "Malformed HTTP request\n")
            sock.close()
            return

        if method != "GET":
            _http_reply(sock, 405, "Method Not Allowed", "GET required\n")
            sock.close()
            return
        if core_term.has_forbidden_query(target):
            self._limiter.record_failure(peer_ip)
            _http_reply(sock, 400, "Bad Request", "Query parameters are forbidden\n")
            sock.close()
            return
        origin = core_term.normalize_origin(headers.get("origin", ""))
        if not origin or origin not in self.config.allowed_origins:
            self._limiter.record_failure(peer_ip)
            _http_reply(sock, 403, "Forbidden", "Forbidden origin\n")
            sock.close()
            return
        upgrade = headers.get("upgrade", "").lower()
        sec_key = headers.get("sec-websocket-key", "")
        if upgrade != "websocket" or not sec_key:
            _http_reply(sock, 426, "Upgrade Required", "WebSocket upgrade required\n")
            sock.close()
            return

        accept = core_term.ws_accept_key(sec_key)
        resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii")
        try:
            sock.sendall(resp)
        except OSError:
            sock.close()
            return

        conn = WsConn(sock)
        session: PtySession | None = None
        explicit_terminate = False
        try:
            # First-frame authentication within auth_timeout (3s)
            try:
                opcode, payload = conn.read_message(timeout=self.auth_timeout)
            except TimeoutError:
                self._limiter.record_failure(peer_ip)
                conn.send_json({"type": "error", "code": "AUTH_TIMEOUT", "message": "首帧认证超时"})
                conn.close(4001, "auth timeout")
                return
            if opcode != core_term.OP_TEXT:
                self._limiter.record_failure(peer_ip)
                conn.close(4001, "text auth required")
                return
            try:
                msg = json.loads(payload.decode("utf-8"))
            except Exception:
                self._limiter.record_failure(peer_ip)
                conn.close(4001, "invalid auth json")
                return
            if not isinstance(msg, dict) or msg.get("type") != "auth":
                self._limiter.record_failure(peer_ip)
                conn.close(4001, "auth frame required")
                return
            rec = self.tickets.consume(str(msg.get("ticket") or ""))
            if rec is None:
                self._limiter.record_failure(peer_ip)
                conn.send_json({"type": "error", "code": "AUTH_FAILED", "message": "终端票据无效、已过期或已使用"})
                conn.close(4001, "invalid ticket")
                return

            cols, rows = core_term.clamp_size(msg.get("cols"), msg.get("rows"))
            attach_id = rec.attach_id or str(msg.get("attach_id") or "").strip()
            reattached = False
            buffered = ""

            if attach_id:
                with self._lock:
                    existing = self._sessions.get(attach_id)
                if existing is not None and existing.alive:
                    session = existing
                    reattached = True
                    buffered = session.attach(conn, cols, rows)

            if session is None:
                with self._lock:
                    live_count = sum(1 for s in self._sessions.values() if s.alive)
                    if live_count >= self.max_sessions:
                        conn.send_json({
                            "type": "error",
                            "code": "MAX_SESSIONS",
                            "message": f"终端会话已达上限（{self.max_sessions} 个），请先结束旧会话",
                        })
                        conn.close(4003, "max sessions")
                        return
                    sid = secrets.token_hex(12)
                    session = PtySession(
                        sid,
                        rec.cwd,
                        cols,
                        rows,
                        shell_argv=self._shell_argv,
                        kill_grace=self._kill_grace,
                    )
                    self._sessions[sid] = session
                buffered = session.attach(conn, cols, rows)
                self._log(f"web terminal session={session.session_id[:8]} started")
            else:
                self._log(f"web terminal session={session.session_id[:8]} reattached")

            conn.send_json({
                "type": "ready",
                "session_id": session.session_id,
                "cwd": str(session.cwd),
                "reattached": reattached,
                "buffer": buffered,
                "idle_minutes": self.config.idle_minutes,
                "detach_minutes": self.config.detach_minutes,
            })

            while not self._stop.is_set() and session.alive:
                op, raw = conn.read_message(timeout=None)
                if op != core_term.OP_TEXT:
                    continue
                try:
                    pkt = json.loads(raw.decode("utf-8"))
                except Exception:
                    continue
                if not isinstance(pkt, dict):
                    continue
                ptype = pkt.get("type")
                if ptype == "input":
                    data = pkt.get("data")
                    if isinstance(data, str) and data:
                        session.write_input(data)
                elif ptype == "resize":
                    c, r = core_term.clamp_size(pkt.get("cols"), pkt.get("rows"))
                    session.resize(c, r)
                elif ptype == "ping":
                    session.last_activity = time.monotonic()
                    conn.send_json({"type": "pong", "ts": pkt.get("ts")})
                elif ptype == "terminate":
                    explicit_terminate = True
                    break
        except WsClosed:
            pass
        except Exception as exc:  # noqa: BLE001 - isolate client errors, never log payload
            self._log(f"web terminal client error: {type(exc).__name__}")
        finally:
            if session is not None:
                if explicit_terminate:
                    with self._lock:
                        self._sessions.pop(session.session_id, None)
                    self._log(f"web terminal session={session.session_id[:8]} terminated by user")
                    session.terminate("user_terminated")
                else:
                    session.detach(conn)
            conn.close(1000, "")


class WebTerminal:
    """Bridge feature adapter for optional direct-connect Web Terminal (default off)."""

    def __init__(self, runtime, env) -> None:
        self.runtime = runtime
        self.env = env
        self.tickets = TicketStore()
        self._gateway: TerminalGateway | None = None
        self._lock = threading.Lock()

    def config(self) -> core_term.TerminalConfig | None:
        return core_term.load_config()

    def enabled(self) -> bool:
        return self.config() is not None

    def threads(self):
        cfg = self.config()
        if cfg is None:
            return ()
        return (("web-terminal", lambda ctx: self.run(ctx)),)

    def run(self, _ctx=None) -> None:
        cfg = self.config()
        if cfg is None:
            return
        if not cfg.allowed_origins:
            self.runtime.log("web terminal not started: no allowed Origin configured (set COVEY_TERMINAL_ORIGINS or web.json page_url)")
            return
        gw = TerminalGateway(cfg, self.tickets, log=self.runtime.log)
        with self._lock:
            self._gateway = gw
        try:
            port = gw.bind()
            self.runtime.log(f"web terminal listening on {cfg.bind_host}:{port} origins={len(cfg.allowed_origins)}")
            gw.serve(self.runtime.shutdown)
        except OSError as exc:
            self.runtime.log(f"web terminal listen failed: {type(exc).__name__}")
        finally:
            with self._lock:
                if self._gateway is gw:
                    self._gateway = None
            gw.close()

    def close(self) -> None:
        with self._lock:
            gw = self._gateway
            self._gateway = None
        if gw is not None:
            gw.close()

    def _allowed_roots(self, ctx) -> tuple[list[Path], Path, list[dict[str, str]]]:
        roots: list[Path] = []
        ws_list: list[dict[str, str]] = []
        default_dir = Path(getattr(ctx, "default_workdir", "") or Path.home()).expanduser()
        try:
            from covey.core.state import read_json
            cfg_path = ws_core.config_path(Path(ctx.state_dir))
            raw_ws = read_json(cfg_path).get("workspaces", {}) if cfg_path.is_file() else {}
            if isinstance(raw_ws, dict):
                for name, value in raw_ws.items():
                    if not isinstance(value, str) or ":" in value.split("/", 1)[0]:
                        continue
                    p = Path(value).expanduser()
                    if p.is_dir():
                        resolved = p.resolve()
                        roots.append(resolved)
                        ws_list.append({"name": str(name), "path": str(resolved)})
        except Exception:
            pass
        if default_dir.is_dir():
            resolved_def = default_dir.resolve()
            roots.append(resolved_def)
            if not any(w["path"] == str(resolved_def) for w in ws_list):
                ws_list.insert(0, {"name": default_dir.name or "default", "path": str(resolved_def)})
        state_parent = Path(ctx.state_dir).expanduser().parent
        if state_parent.is_dir():
            roots.append(state_parent.resolve())
        home = Path.home()
        if home.is_dir():
            roots.append(home.resolve())
        return roots, default_dir, ws_list

    def capability(self, ctx) -> dict[str, Any] | None:
        """Capability dict exposed in ``settings.capabilities.terminal`` only when enabled."""
        cfg = self.config()
        if cfg is None or not cfg.allowed_origins:
            return None
        _, default_dir, ws_list = self._allowed_roots(ctx)
        return {
            "enabled": True,
            "ws_url": cfg.ws_url,
            "default_cwd": str(default_dir.resolve()) if default_dir.is_dir() else str(Path.home()),
            "workspaces": ws_list[:20],
            "idle_minutes": cfg.idle_minutes,
            "detach_minutes": cfg.detach_minutes,
            "max_sessions": core_term.MAX_SESSIONS,
        }

    def issue_ticket(self, ctx, owner_open_id: str, cwd: str = "", attach_id: str = "") -> dict[str, Any]:
        """Mint one single-use 30s ticket for the owner; never persists ticket to disk."""
        cfg = self.config()
        if cfg is None or not cfg.allowed_origins:
            raise ValueError("当前节点未开启内嵌终端（请配置 COVEY_TERMINAL_LISTEN 与 COVEY_TERMINAL_URL）")
        roots, default_dir, _ = self._allowed_roots(ctx)
        resolved_cwd = core_term.validate_cwd(cwd, roots, default_dir)
        clean_attach = str(attach_id or "").strip()
        if clean_attach and (len(clean_attach) > 64 or not clean_attach.replace("-", "").replace("_", "").isalnum()):
            raise ValueError("attach_id 格式不合法")
        token, expires_at = self.tickets.issue(resolved_cwd, owner_open_id, attach_id=clean_attach)
        return {
            "ws_url": cfg.ws_url,
            "ticket": token,
            "expires_at": int(expires_at),
            "cwd": str(resolved_cwd),
            "attach_id": clean_attach,
            "idle_minutes": cfg.idle_minutes,
            "detach_minutes": cfg.detach_minutes,
        }
