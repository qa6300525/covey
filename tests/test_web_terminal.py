"""Regression tests for direct-connect Web Terminal (COVEY_TERMINAL_LISTEN, default off)."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import pty
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from covey.app import web_ops, web_settings, web_sync, web_terminal as app_term
from covey.core import web_terminal as core_term


def _encode_client_frame(opcode: int, payload: bytes = b"") -> bytes:
    """Encode a masked client-to-server RFC 6455 frame."""
    first = 0x80 | (opcode & 0x0F)
    length = len(payload)
    mask = secrets.token_bytes(4)
    if length < 126:
        head = struct.pack("!BB", first, 0x80 | length)
    elif length < 65536:
        head = struct.pack("!BBH", first, 0x80 | 126, length)
    else:
        head = struct.pack("!BBQ", first, 0x80 | 127, length)
    masked = core_term.unmask_bytes(payload, mask)
    return head + mask + masked


class _TestWsClient:
    """Minimal RFC 6455 client for local gateway integration tests (stdlib only)."""

    def __init__(self, port: int, target: str = "/ws/terminal", origin: str | None = "https://app.example.com") -> None:
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
        self.buf = bytearray()
        key = base64.b64encode(secrets.token_bytes(16)).decode("ascii")
        lines = [
            f"GET {target} HTTP/1.1",
            f"Host: 127.0.0.1:{port}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Key: {key}",
            "Sec-WebSocket-Version: 13",
        ]
        if origin is not None:
            lines.append(f"Origin: {origin}")
        req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
        self.sock.sendall(req)
        self.status_line, self.headers = self._read_http_response()

    def _read_exact(self, n: int, timeout: float = 5.0) -> bytes:
        self.sock.settimeout(timeout)
        while len(self.buf) < n:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise EOFError("socket closed")
            self.buf.extend(chunk)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _read_http_response(self) -> tuple[str, dict[str, str]]:
        self.sock.settimeout(5.0)
        while b"\r\n\r\n" not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                break
            self.buf.extend(chunk)
        idx = self.buf.find(b"\r\n\r\n")
        head = bytes(self.buf[:idx]) if idx >= 0 else bytes(self.buf)
        if idx >= 0:
            del self.buf[: idx + 4]
        lines = head.decode("iso-8859-1", errors="replace").split("\r\n")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        return (lines[0] if lines else ""), headers

    def send_json(self, obj: dict) -> None:
        raw = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.sock.sendall(_encode_client_frame(core_term.OP_TEXT, raw))

    def recv_frame(self, timeout: float = 5.0) -> tuple[int, bytes]:
        head = self._read_exact(2, timeout)
        opcode = head[0] & 0x0F
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(2, timeout))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8, timeout))[0]
        payload = self._read_exact(length, timeout) if length else b""
        return opcode, payload

    def recv_json(self, timeout: float = 5.0) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            rem = max(0.1, deadline - time.monotonic())
            op, payload = self.recv_frame(rem)
            if op == core_term.OP_PING:
                self.sock.sendall(_encode_client_frame(core_term.OP_PONG, payload))
                continue
            if op == core_term.OP_TEXT:
                return json.loads(payload.decode("utf-8"))
            if op == core_term.OP_CLOSE:
                code = struct.unpack("!H", payload[:2])[0] if len(payload) >= 2 else 1000
                raise ConnectionResetError(f"ws close {code}")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


class WebTerminalConfigTest(unittest.TestCase):
    def test_default_off_zero_threads_zero_capability(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertFalse(core_term.enabled())
            self.assertIsNone(core_term.load_config())
            rt = SimpleNamespace(log=lambda _m: None, shutdown=threading.Event())
            wt = app_term.WebTerminal(rt, SimpleNamespace())
            self.assertFalse(wt.enabled())
            self.assertEqual(wt.threads(), ())
            ctx = SimpleNamespace(state_dir=Path(tempfile.gettempdir()), default_workdir=Path(tempfile.gettempdir()))
            self.assertIsNone(wt.capability(ctx))

    def test_url_and_origin_validation(self) -> None:
        self.assertTrue(core_term.ws_url_ok("wss://devbox.example.com/ws/terminal"))
        self.assertTrue(core_term.ws_url_ok("ws://127.0.0.1:9001/ws/terminal"))
        self.assertFalse(core_term.ws_url_ok("ws://198.51.100.10:9001/ws/terminal"))
        self.assertFalse(core_term.ws_url_ok("wss://devbox.example.com/ws/terminal?ticket=1"))
        self.assertEqual(core_term.normalize_origin("https://app.example.com/app/x"), "https://app.example.com")
        self.assertEqual(core_term.normalize_origin("https://example.com:443"), "https://example.com")
        self.assertEqual(core_term.normalize_origin("https://example.com:8443/foo"), "https://example.com:8443")

    def test_cwd_validation_rejects_outside_roots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "ws"
            sub = root / "sub"
            outside = Path(td) / "outside"
            sub.mkdir(parents=True)
            outside.mkdir(parents=True)
            self.assertEqual(core_term.validate_cwd(str(sub), [root], root), sub.resolve())
            self.assertEqual(core_term.validate_cwd("", [root], root), root.resolve())
            with self.assertRaises(ValueError):
                core_term.validate_cwd(str(outside), [root], root)

    def test_ops_and_settings_respect_default_off_and_owner_gate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            ws_dir = state / "repo"
            ws_dir.mkdir()
            access = SimpleNamespace(
                owner_chat=lambda: "oc_owner",
                is_owner=lambda uid: uid == "ou_owner",
                app_id="cli_test",
            )
            rt = SimpleNamespace(
                access=access,
                owner_open_id="ou_owner",
                log=lambda _m: None,
                shutdown=threading.Event(),
            )
            app_stub = SimpleNamespace(harness=SimpleNamespace(context=SimpleNamespace(state_dir=state, profile="", default_workdir=ws_dir)))
            env_obj = SimpleNamespace(runtime=rt, state_dir=state, profile="", topics=SimpleNamespace(default="codex", apps={"codex": app_stub}), settings=None)

            # Disabled by default: terminal_ticket rejected and absent from settings
            with mock.patch.dict(os.environ, {}, clear=True):
                wt = app_term.WebTerminal(rt, env_obj)
                ops = web_ops.Ops(env_obj, web_terminal=wt)
                st, msg = ops.run({"kind": "terminal_ticket", "payload": {}})
                self.assertEqual(st, "failed")
                self.assertIn("未开启", msg)
                self.assertIn("terminal_ticket", web_sync.WebSync.EPHEMERAL_RESULT_RETRY_ERRORS)
                self.assertIn("terminal_ticket", web_sync.WebSync.FAST_INBOX_KINDS)

            # Enabled: non-owner rejected; owner gets 30s single-use ticket
            enabled_env = {
                "COVEY_TERMINAL_LISTEN": "127.0.0.1:9001",
                "COVEY_TERMINAL_URL": "wss://devbox.example.com/ws/terminal",
                "COVEY_TERMINAL_ORIGINS": "https://app.example.com",
            }
            with mock.patch.dict(os.environ, enabled_env, clear=True):
                wt = app_term.WebTerminal(rt, env_obj)
                ops = web_ops.Ops(env_obj, web_terminal=wt)
                rt.owner_open_id = "ou_stranger"
                st_no, _ = ops.run({"kind": "terminal_ticket", "payload": {"cwd": str(ws_dir)}})
                self.assertEqual(st_no, "failed")

                rt.owner_open_id = "ou_owner"
                st_ok, raw = ops.run({"kind": "terminal_ticket", "payload": {"cwd": str(ws_dir)}})
                self.assertEqual(st_ok, "done")
                issued = json.loads(raw)
                self.assertEqual(issued["ws_url"], "wss://devbox.example.com/ws/terminal")
                self.assertGreaterEqual(len(issued["ticket"]), 32)
                self.assertEqual(issued["cwd"], str(ws_dir.resolve()))
                # Settings capability present when enabled
                ws_set = web_settings.WebSettings(env_obj, web_terminal=wt)
                cap = wt.capability(ws_set.context())
                self.assertIsNotNone(cap)
                self.assertTrue(cap["enabled"])


class WebTerminalGatewayE2ETest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.cwd = Path(self.tmpdir.name).resolve()
        self.tickets = app_term.TicketStore(ttl_seconds=30.0)
        self.cfg = core_term.TerminalConfig(
            listen="127.0.0.1:0",
            bind_host="127.0.0.1",
            bind_port=0,
            ws_url="ws://127.0.0.1:0/ws/terminal",
            allowed_origins=frozenset({"https://app.example.com"}),
            idle_minutes=30,
            detach_minutes=10,
        )
        self.gw = app_term.TerminalGateway(
            self.cfg,
            self.tickets,
            max_sessions=2,
            auth_timeout=0.8,
            heartbeat_seconds=25.0,
            idle_seconds=60.0,
            detach_seconds=60.0,
            kill_grace=0.4,
            shell_argv=["/bin/sh"],
        )
        self.port = self.gw.bind()
        self.stop_ev = threading.Event()
        self.thread = threading.Thread(target=self.gw.serve, args=(self.stop_ev,), daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.stop_ev.set()
        self.gw.close()
        self.thread.join(timeout=3.0)
        self.tmpdir.cleanup()

    def test_origin_and_query_rejected_before_upgrade(self) -> None:
        # Missing Origin -> 403
        c1 = _TestWsClient(self.port, origin=None)
        self.assertIn("403", c1.status_line)
        c1.close()
        # Wrong Origin -> 403
        c2 = _TestWsClient(self.port, origin="https://evil.example.com")
        self.assertIn("403", c2.status_line)
        c2.close()
        # Ticket in query string -> 400
        c3 = _TestWsClient(self.port, target="/ws/terminal?ticket=leak", origin="https://app.example.com")
        self.assertIn("400", c3.status_line)
        c3.close()

    def test_ticket_expiry_and_reuse_rejected(self) -> None:
        # Expired ticket
        short_store = app_term.TicketStore(ttl_seconds=0.05)
        tok_exp, _ = short_store.issue(self.cwd, "ou_owner", now=100.0)
        self.assertIsNone(short_store.consume(tok_exp, now=100.1))

        # Invalid ticket via WS first frame -> AUTH_FAILED + close 4001, zero PTYs
        c = _TestWsClient(self.port)
        self.assertIn("101", c.status_line)
        c.send_json({"type": "auth", "ticket": "bogus-ticket", "cols": 80, "rows": 24})
        err = c.recv_json()
        self.assertEqual(err.get("code"), "AUTH_FAILED")
        c.close()
        self.assertEqual(self.gw.active_session_ids(), [])

        # Valid ticket consumed once, second reuse fails
        tok, _ = self.tickets.issue(self.cwd, "ou_owner")
        c1 = _TestWsClient(self.port)
        c1.send_json({"type": "auth", "ticket": tok, "cols": 80, "rows": 24})
        ready = c1.recv_json()
        self.assertEqual(ready["type"], "ready")

        c2 = _TestWsClient(self.port)
        c2.send_json({"type": "auth", "ticket": tok, "cols": 80, "rows": 24})
        err2 = c2.recv_json()
        self.assertEqual(err2.get("code"), "AUTH_FAILED")
        c2.close()
        c1.send_json({"type": "terminate"})
        c1.close()

    def test_pty_io_resize_detach_reattach_and_process_group_cleanup(self) -> None:
        tok1, _ = self.tickets.issue(self.cwd, "ou_owner")
        c1 = _TestWsClient(self.port)
        self.assertIn("101", c1.status_line)
        c1.send_json({"type": "auth", "ticket": tok1, "cols": 80, "rows": 24})
        ready = c1.recv_json()
        self.assertEqual(ready["type"], "ready")
        self.assertFalse(ready["reattached"])
        sid = ready["session_id"]

        # 1. Real PTY bidirectional I/O + spawn background sleep child to test pgid cleanup
        c1.send_json({"type": "input", "data": "sleep 60 & printf 'CHILD_PID=%s DONE_%s\\n' \"$!\" \"ALPHA\"\n"})
        collected = ""
        deadline = time.monotonic() + 5.0
        while "DONE_ALPHA" not in collected and time.monotonic() < deadline:
            msg = c1.recv_json(timeout=2.0)
            if msg.get("type") == "data":
                collected += msg["data"]
        self.assertIn("DONE_ALPHA", collected)
        child_pid = None
        for token in collected.split():
            if token.startswith("CHILD_PID="):
                raw_pid = token.split("=", 1)[1].strip()
                if raw_pid.isdigit():
                    child_pid = int(raw_pid)
        self.assertIsNotNone(child_pid)

        # 2. Real PTY resize
        c1.send_json({"type": "resize", "cols": 132, "rows": 42})
        c1.send_json({"type": "input", "data": "stty size\n"})
        size_out = ""
        deadline = time.monotonic() + 5.0
        while "42 132" not in size_out and time.monotonic() < deadline:
            msg = c1.recv_json(timeout=2.0)
            if msg.get("type") == "data":
                size_out += msg["data"]
        self.assertIn("42 132", size_out)

        # 3. Detach without terminate -> PTY stays alive; reattach with new single-use ticket replays ring buffer
        c1.close()
        time.sleep(0.2)
        self.assertIn(sid, self.gw.active_session_ids())

        tok2, _ = self.tickets.issue(self.cwd, "ou_owner", attach_id=sid)
        c2 = _TestWsClient(self.port)
        c2.send_json({"type": "auth", "ticket": tok2, "cols": 100, "rows": 30})
        ready2 = c2.recv_json()
        self.assertEqual(ready2["type"], "ready")
        self.assertTrue(ready2["reattached"])
        self.assertEqual(ready2["session_id"], sid)
        self.assertIn("DONE_ALPHA", ready2["buffer"])

        # 4. Explicit terminate kills the whole process group (including child sleep)
        c2.send_json({"type": "terminate"})
        c2.close()
        deadline = time.monotonic() + 3.0
        while sid in self.gw.active_session_ids() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertNotIn(sid, self.gw.active_session_ids())
        # Verify child process in the PTY process group is gone
        alive = True
        for _ in range(25):
            try:
                os.kill(child_pid, 0)
                time.sleep(0.05)
            except ProcessLookupError:
                alive = False
                break
        self.assertFalse(alive, f"child process {child_pid} leaked after PTY terminate")

    def test_max_sessions_enforced(self) -> None:
        clients = []
        try:
            for _ in range(2):
                tok, _ = self.tickets.issue(self.cwd, "ou_owner")
                c = _TestWsClient(self.port)
                c.send_json({"type": "auth", "ticket": tok, "cols": 80, "rows": 24})
                self.assertEqual(c.recv_json()["type"], "ready")
                clients.append(c)
            tok3, _ = self.tickets.issue(self.cwd, "ou_owner")
            c3 = _TestWsClient(self.port)
            c3.send_json({"type": "auth", "ticket": tok3, "cols": 80, "rows": 24})
            err = c3.recv_json()
            self.assertEqual(err.get("code"), "MAX_SESSIONS")
            c3.close()
        finally:
            for c in clients:
                try:
                    c.send_json({"type": "terminate"})
                except Exception:
                    pass
                c.close()

    def test_unbound_ticket_cannot_hijack_existing_session_and_owner_mismatch_rejected(self) -> None:
        tok1, _ = self.tickets.issue(self.cwd, "ou_owner")
        c1 = _TestWsClient(self.port)
        c1.send_json({"type": "auth", "ticket": tok1, "cols": 80, "rows": 24})
        ready1 = c1.recv_json()
        self.assertEqual(ready1["type"], "ready")
        sid1 = ready1["session_id"]
        c1.close()
        time.sleep(0.15)

        # 1. Unbound ticket (rec.attach_id == "") must ignore client-supplied attach_id and open a fresh session
        tok_create, _ = self.tickets.issue(self.cwd, "ou_owner", attach_id="")
        c2 = _TestWsClient(self.port)
        c2.send_json({"type": "auth", "ticket": tok_create, "attach_id": sid1, "cols": 80, "rows": 24})
        ready2 = c2.recv_json()
        self.assertEqual(ready2["type"], "ready")
        self.assertFalse(ready2["reattached"])
        self.assertNotEqual(ready2["session_id"], sid1)
        c2.send_json({"type": "terminate"})
        c2.close()

        # 2. Ticket bound to sid1 with a mismatched owner_open_id must be rejected with ATTACH_FORBIDDEN
        tok_other, _ = self.tickets.issue(self.cwd, "ou_other", attach_id=sid1)
        c3 = _TestWsClient(self.port)
        c3.send_json({"type": "auth", "ticket": tok_other, "cols": 80, "rows": 24})
        err = c3.recv_json()
        self.assertEqual(err.get("code"), "ATTACH_FORBIDDEN")
        c3.close()

    def test_reattach_requires_matching_cwd_and_cross_workspace_creates_new_session(self) -> None:
        dir_a = self.cwd / "ws_a"
        dir_b = self.cwd / "ws_b"
        dir_a.mkdir()
        dir_b.mkdir()

        # 1. Start session in ws_a and detach
        tok_a1, _ = self.tickets.issue(dir_a, "ou_owner")
        c1 = _TestWsClient(self.port)
        c1.send_json({"type": "auth", "ticket": tok_a1, "cols": 80, "rows": 24})
        ready1 = c1.recv_json()
        self.assertEqual(ready1["type"], "ready")
        sid_a = ready1["session_id"]
        self.assertEqual(Path(ready1["cwd"]).resolve(), dir_a.resolve())
        c1.close()
        time.sleep(0.15)

        # 2. Same workspace (ws_a) with matching attach_id reattaches cleanly
        tok_a2, _ = self.tickets.issue(dir_a, "ou_owner", attach_id=sid_a)
        c2 = _TestWsClient(self.port)
        c2.send_json({"type": "auth", "ticket": tok_a2, "cols": 80, "rows": 24})
        ready2 = c2.recv_json()
        self.assertEqual(ready2["type"], "ready")
        self.assertTrue(ready2["reattached"])
        self.assertEqual(ready2["session_id"], sid_a)
        c2.close()
        time.sleep(0.15)

        # 3. Different workspace (ws_b) even if carrying sid_a MUST NOT reattach to ws_a; must open new session in ws_b
        tok_b, _ = self.tickets.issue(dir_b, "ou_owner", attach_id=sid_a)
        c3 = _TestWsClient(self.port)
        c3.send_json({"type": "auth", "ticket": tok_b, "cols": 80, "rows": 24})
        ready3 = c3.recv_json()
        self.assertEqual(ready3["type"], "ready")
        self.assertFalse(ready3["reattached"])
        self.assertNotEqual(ready3["session_id"], sid_a)
        self.assertEqual(Path(ready3["cwd"]).resolve(), dir_b.resolve())
        c3.send_json({"type": "terminate"})
        c3.close()

    def test_keepalive_ping_does_not_prevent_idle_timeout_reap(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            cfg = core_term.TerminalConfig(
                listen="127.0.0.1:0",
                bind_host="127.0.0.1",
                bind_port=0,
                ws_url="ws://127.0.0.1:9001/ws/terminal",
                allowed_origins=frozenset({"https://app.example.com"}),
            )
            tickets = app_term.TicketStore(ttl_seconds=10.0)
            gw = app_term.TerminalGateway(
                cfg,
                tickets,
                max_sessions=2,
                idle_seconds=0.8,
                detach_seconds=5.0,
                heartbeat_seconds=30.0,
                kill_grace=0.2,
                shell_argv=["/bin/sh"],
            )
            port = gw.bind()
            stop_ev = threading.Event()
            srv_t = threading.Thread(target=gw.serve, args=(stop_ev,), daemon=True)
            srv_t.start()
            client: _TestWsClient | None = None
            try:
                tok, _ = tickets.issue(cwd, "ou_owner")
                client = _TestWsClient(port)
                client.send_json({"type": "auth", "ticket": tok, "cols": 80, "rows": 24})
                ready = client.recv_json()
                self.assertEqual(ready["type"], "ready")
                sid = ready["session_id"]

                # Send keepalive pings every 0.2s; pong must reply, yet idle_timeout must still reap the session.
                pongs = 0
                closed_reason = ""
                deadline = time.monotonic() + 3.5
                next_ping = time.monotonic() + 0.2
                while time.monotonic() < deadline:
                    now = time.monotonic()
                    if now >= next_ping:
                        try:
                            client.send_json({"type": "ping", "ts": int(now * 1000)})
                        except OSError:
                            break
                        next_ping = now + 0.2
                    try:
                        msg = client.recv_json(timeout=0.15)
                    except (TimeoutError, socket.timeout):
                        continue
                    except (ConnectionError, OSError):
                        break
                    if msg.get("type") == "pong":
                        pongs += 1
                    elif msg.get("type") == "closed":
                        closed_reason = str(msg.get("reason") or "")
                        break
                self.assertGreaterEqual(pongs, 2)
                self.assertEqual(closed_reason, "idle_timeout")
                self.assertNotIn(sid, gw.active_session_ids())
            finally:
                if client is not None:
                    client.close()
                stop_ev.set()
                gw.close()
                srv_t.join(timeout=3.0)


class WebTerminalHardeningTest(unittest.TestCase):
    """Regression tests for handshake bounds, non-blocking WS writes/force_close, and preexec_fn-free PTY spawn."""

    def test_slow_drip_http_head_hits_total_deadline_and_pending_limit_rejects_503(self) -> None:
        # 1. Slow-drip HTTP header (1 byte every 80ms) must hit total deadline (0.25s) instead of resetting timeout.
        s_srv, s_cli = socket.socketpair()
        stop_drip = threading.Event()

        def drip() -> None:
            try:
                for b in b"GET /ws/terminal HTTP/1.1\r\nHost: localhost\r\n":
                    if stop_drip.is_set():
                        break
                    s_cli.sendall(bytes([b]))
                    time.sleep(0.08)
            except OSError:
                pass

        t = threading.Thread(target=drip, daemon=True)
        t.start()
        t0 = time.monotonic()
        try:
            with self.assertRaises(TimeoutError):
                app_term._read_http_head(s_srv, timeout=0.25)
            elapsed = time.monotonic() - t0
            self.assertLess(elapsed, 0.8)
        finally:
            stop_drip.set()
            s_srv.close()
            s_cli.close()
            t.join(timeout=1.0)

        # 2. Gateway with max_pending=2 must reject 3rd concurrent unauthenticated connection with 503
        #    and reclaim pending slots once stalled handshakes time out.
        with tempfile.TemporaryDirectory() as td:
            cwd = Path(td)
            cfg = core_term.TerminalConfig(
                listen="127.0.0.1:0",
                bind_host="127.0.0.1",
                bind_port=0,
                ws_url="ws://127.0.0.1:9001/ws/terminal",
                allowed_origins=frozenset({"https://app.example.com"}),
            )
            tickets = app_term.TicketStore(ttl_seconds=10.0)
            gw = app_term.TerminalGateway(
                cfg,
                tickets,
                max_sessions=2,
                max_pending=2,
                handshake_timeout=0.35,
                auth_timeout=1.0,
                kill_grace=0.3,
                shell_argv=["/bin/sh"],
            )
            port = gw.bind()
            stop_ev = threading.Event()
            srv_t = threading.Thread(target=gw.serve, args=(stop_ev,), daemon=True)
            srv_t.start()
            stalled: list[socket.socket] = []
            try:
                for _ in range(2):
                    s = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                    stalled.append(s)
                time.sleep(0.08)
                s3 = socket.create_connection(("127.0.0.1", port), timeout=2.0)
                s3.settimeout(2.0)
                resp = s3.recv(1024).decode("latin1")
                s3.close()
                self.assertIn("503 Service Unavailable", resp)

                # Wait for handshake timeout to expire & verify pending slots are released cleanly
                time.sleep(0.55)
                tok, _ = tickets.issue(cwd, "ou_owner")
                ok_client = _TestWsClient(port)
                ok_client.send_json({"type": "auth", "ticket": tok, "cols": 80, "rows": 24})
                self.assertEqual(ok_client.recv_json()["type"], "ready")
                ok_client.send_json({"type": "terminate"})
                ok_client.close()
            finally:
                for s in stalled:
                    try:
                        s.close()
                    except OSError:
                        pass
                stop_ev.set()
                gw.close()
                srv_t.join(timeout=3.0)

    def test_stalled_ws_write_does_not_block_force_close_or_pty_terminate(self) -> None:
        # 1. Full TCP send buffer must fail within bounded write_timeout rather than hanging forever.
        s_srv, s_cli = socket.socketpair()
        try:
            for s in (s_srv, s_cli):
                try:
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4096)
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
                except OSError:
                    pass
            conn = app_term.WsConn(s_srv, write_timeout=0.2)
            big = b"A" * (4 * 1024 * 1024)
            t0 = time.monotonic()
            ok = conn.send_raw(big, timeout=0.2)
            elapsed = time.monotonic() - t0
            self.assertFalse(ok)
            self.assertTrue(conn.closed)
            self.assertLess(elapsed, 1.2)
        finally:
            try:
                s_srv.close()
            except OSError:
                pass
            try:
                s_cli.close()
            except OSError:
                pass

        # 2. Even if _send_lock is held by another thread, force_close() and PtySession.terminate() must not block.
        s_srv2, s_cli2 = socket.socketpair()
        conn2 = app_term.WsConn(s_srv2, write_timeout=0.2)
        conn2._send_lock.acquire()
        try:
            with tempfile.TemporaryDirectory() as td:
                sess = app_term.PtySession(
                    "sess-stalled-test",
                    Path(td),
                    80,
                    24,
                    owner_open_id="ou_owner",
                    shell_argv=["/bin/sh"],
                    kill_grace=0.3,
                )
                sess.attach(conn2, 80, 24)
                t0 = time.monotonic()
                sess.terminate("watchdog_reap")
                elapsed = time.monotonic() - t0
                self.assertLess(elapsed, 1.5)
                self.assertTrue(conn2.closed)
                self.assertFalse(sess.alive)
                self.assertIsNotNone(sess._proc.poll())
        finally:
            conn2._send_lock.release()
            conn2.force_close()
            try:
                s_cli2.close()
            except OSError:
                pass

    def test_pty_spawn_avoids_preexec_fn_and_cleans_fds_on_failure(self) -> None:
        captured: list[dict] = []
        real_popen = subprocess.Popen

        def spy_popen(*args, **kwargs):
            captured.append(dict(kwargs))
            return real_popen(*args, **kwargs)

        with tempfile.TemporaryDirectory() as td:
            with mock.patch("covey.app.web_terminal.subprocess.Popen", side_effect=spy_popen):
                sess = app_term.PtySession(
                    "sess-no-preexec",
                    Path(td),
                    90,
                    30,
                    owner_open_id="ou_owner",
                    shell_argv=["/bin/sh"],
                    kill_grace=0.3,
                )
            try:
                self.assertEqual(len(captured), 1)
                self.assertIsNone(captured[0].get("preexec_fn"))
                self.assertTrue(captured[0].get("start_new_session"))
                # Verify controlling terminal is attached cleanly (stty size succeeds)
                sess.write_input("stty size\n")
                deadline = time.monotonic() + 3.0
                out = ""
                while "30 90" not in out and time.monotonic() < deadline:
                    with sess._lock:
                        out = sess._ring.decode("utf-8", errors="replace")
                    time.sleep(0.05)
                self.assertIn("30 90", out)
            finally:
                sess.terminate("test_done")

        # Verify master_fd and slave_fd are both closed if Popen fails
        opened_fds: list[tuple[int, int]] = []
        real_openpty = pty.openpty

        def spy_openpty():
            pair = real_openpty()
            opened_fds.append(pair)
            return pair

        with tempfile.TemporaryDirectory() as td:
            with mock.patch("covey.app.web_terminal.pty.openpty", side_effect=spy_openpty), \
                 mock.patch("covey.app.web_terminal.subprocess.Popen", side_effect=OSError("spawn failed")):
                with self.assertRaises(OSError):
                    app_term.PtySession("sess-fail", Path(td), 80, 24, shell_argv=["/bin/sh"])
        self.assertEqual(len(opened_fds), 1)
        for fd in opened_fds[0]:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_ws_read_message_deadline_enforced_under_continuous_control_and_fragment_frames(self) -> None:
        # 1. Pre-buffered/continuous PONG control frames followed by a TEXT frame must NOT bypass an elapsed deadline
        #    even when recv() never hits BlockingIOError.
        s_srv, s_cli = socket.socketpair()
        pong_frame = _encode_client_frame(core_term.OP_PONG, b"keep")
        text_frame = _encode_client_frame(core_term.OP_TEXT, b'{"type":"auth"}')
        s_cli.sendall(pong_frame * 8 + text_frame)
        conn = app_term.WsConn(s_srv, write_timeout=0.2)
        try:
            with self.assertRaises(TimeoutError):
                conn.read_message(timeout=0.0)
        finally:
            conn.force_close()
            try:
                s_cli.close()
            except OSError:
                pass

        # 2. Continuous non-final small fragment frames arriving without BlockingIOError must also hit TimeoutError.
        s_srv2, s_cli2 = socket.socketpair()
        mask = b"\x01\x02\x03\x04"
        first_frag = bytes([core_term.OP_TEXT, 0x80 | 1]) + mask + bytes([ord("a") ^ mask[0]])
        cont_frag = bytes([core_term.OP_CONT, 0x80 | 1]) + mask + bytes([ord("b") ^ mask[0]])
        final_frag = bytes([0x80 | core_term.OP_CONT, 0x80 | 1]) + mask + bytes([ord("c") ^ mask[0]])
        s_cli2.sendall(first_frag + cont_frag * 16 + final_frag)
        conn2 = app_term.WsConn(s_srv2, write_timeout=0.2)
        try:
            with self.assertRaises(TimeoutError):
                conn2.read_message(timeout=0.0)
        finally:
            conn2.force_close()
            try:
                s_cli2.close()
            except OSError:
                pass

    def test_master_fd_not_closed_while_in_flight_write_holds_reference(self) -> None:
        in_write = threading.Event()
        release_write = threading.Event()
        real_write = os.write

        with tempfile.TemporaryDirectory() as td:
            sess = app_term.PtySession(
                "sess-fd-ref",
                Path(td),
                80,
                24,
                owner_open_id="ou_owner",
                shell_argv=["/bin/sh"],
                kill_grace=0.2,
            )
            master_fd = sess._master_fd
            self.assertIsNotNone(master_fd)

            def slow_write(fd: int, data):
                if fd == master_fd:
                    in_write.set()
                    release_write.wait(timeout=2.0)
                return real_write(fd, data)

            term_t = threading.Thread(target=sess.terminate, args=("fd_ref_test",), daemon=True)
            with mock.patch("covey.app.web_terminal.os.write", side_effect=slow_write):
                writer_t = threading.Thread(target=sess.write_input, args=("echo hi\n",), daemon=True)
                writer_t.start()
                self.assertTrue(in_write.wait(timeout=2.0))
                term_t.start()
                # Wait briefly while terminate runs: master_fd must remain open (not closed & reusable) while writer holds ref.
                time.sleep(0.3)
                os.fstat(master_fd)
                release_write.set()
                writer_t.join(timeout=2.0)
                term_t.join(timeout=3.0)

            # Once all references are released, sole owner closes master_fd cleanly.
            with self.assertRaises(OSError):
                os.fstat(master_fd)

    def test_rate_limiter_prunes_expired_keys_and_enforces_max_keys_cap(self) -> None:
        limiter = app_term._RateLimiter(limit=3, window_seconds=10.0, max_keys=4)
        for i in range(1, 7):
            limiter.record_failure(f"198.51.100.{i}", now=100.0 + i * 0.1)
        self.assertLessEqual(limiter.key_count(), 4)
        self.assertEqual(limiter.key_count(), 4)
        # Oldest IPs (.1, .2) evicted; newest (.6) still tracked
        limiter.record_failure("198.51.100.6", now=101.0)
        limiter.record_failure("198.51.100.6", now=102.0)
        self.assertTrue(limiter.is_limited("198.51.100.6", now=103.0))
        # After window expires, global pruning clears all empty/stale IP entries
        self.assertFalse(limiter.is_limited("198.51.100.6", now=120.0))
        self.assertEqual(limiter.key_count(), 0)

    def test_child_shell_env_strips_bridge_secrets_and_preserves_daily_ops_vars(self) -> None:
        sample_env = {
            "PATH": "/usr/bin:/bin",
            "HOME": "/workspace/demo",
            "USER": "demo",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "KRB5CCNAME": "FILE:/tmp/krb5_demo_cache",
            "COVEY_DATA_HOME": "/workspace/demo/covey-data",
            "COVEY_FEISHU_APP_SECRET": "fake-secret-1",
            "COVEY_WEB_API_KEY": "fake-key-2",
            "COVEY_NODE_TOKEN": "fake-token-3",
            "COVEY_WEB_NODE_KEYS": "fake-keys-4",
            "LARK_BRIDGE_APP_SECRET": "fake-secret-5",
            "FEISHU_APP_SECRET": "fake-secret-6",
            "ARK_API_KEY": "fake-ark-7",
        }
        cleaned = app_term._child_shell_env(sample_env)
        for kept in ("PATH", "HOME", "USER", "LANG", "LC_ALL", "KRB5CCNAME", "COVEY_DATA_HOME"):
            self.assertEqual(cleaned.get(kept), sample_env[kept])
        self.assertEqual(cleaned.get("TERM"), "xterm-256color")
        for stripped in (
            "COVEY_FEISHU_APP_SECRET",
            "COVEY_WEB_API_KEY",
            "COVEY_NODE_TOKEN",
            "COVEY_WEB_NODE_KEYS",
            "LARK_BRIDGE_APP_SECRET",
            "FEISHU_APP_SECRET",
            "ARK_API_KEY",
        ):
            self.assertNotIn(stripped, cleaned)

        # End-to-end check inside a real PTY shell process
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(
            os.environ,
            {
                "COVEY_TEST_SECRET": "must-not-leak",
                "ARK_API_KEY": "must-not-leak",
                "KRB5CCNAME": "FILE:/tmp/krb5_demo_live",
            },
        ):
            sess = app_term.PtySession(
                "sess-env-check",
                Path(td),
                80,
                24,
                owner_open_id="ou_owner",
                shell_argv=["/bin/sh"],
                kill_grace=0.3,
            )
            try:
                sess.write_input(
                    'printf "%s%s:%s|%s|%s:%s%s\\n" "ENV_" "CHK" '
                    '"$COVEY_TEST_SECRET" "$ARK_API_KEY" "$KRB5CCNAME" "E" "ND"\n'
                )
                deadline = time.monotonic() + 5.0
                matched_line = ""
                while not matched_line and time.monotonic() < deadline:
                    with sess._lock:
                        out = sess._ring.decode("utf-8", errors="replace").replace("\r\n", "\n")
                    m = re.search(r"ENV_CHK:[^\n]*:END", out)
                    if m:
                        matched_line = m.group(0)
                        break
                    time.sleep(0.05)
                self.assertEqual(matched_line, "ENV_CHK:||FILE:/tmp/krb5_demo_live:END")
            finally:
                sess.terminate("test_done")


if __name__ == "__main__":
    unittest.main()
