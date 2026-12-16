#!/usr/bin/env python3
"""Local HTTP CONNECT / forward failover proxy with health circuit-breaker and monthly backup traffic cap.

Designed for rubrics egress hardening (T386 / M513):
- Primary upstream (e.g. US residential proxy) serves normal traffic with a tight connect timeout.
- After consecutive primary failures, traffic fails over automatically to a backup upstream (e.g. gcp-sg-01).
- Backup egress bytes are persisted per calendar month; reaching ``--backup-monthly-limit-gib`` (default 80 GiB,
  safely below the 100 GiB monthly hard limit) immediately disables backup failover and reverts to primary.
- Periodic half-open TCP probes restore primary automatically once healthy.
- Never prints or logs proxy credentials or passwords.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import logging
import os
from pathlib import Path
import selectors
import socket
import socketserver
import threading
import time
from urllib.parse import urlsplit

GIB = 1024 ** 3
LOG = logging.getLogger("egress_failover_proxy")


def _parse_upstream(url: str) -> tuple[str, int, str | None]:
    """Parse ``http://[user:pass@]host:port`` into (host, port, Proxy-Authorization header or None)."""
    parsed = urlsplit(url.strip())
    host = parsed.hostname
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    if not host:
        raise ValueError("invalid upstream proxy URL")
    auth_header = None
    if parsed.username is not None:
        raw = f"{parsed.username}:{parsed.password or ''}".encode("utf-8")
        auth_header = "Basic " + base64.b64encode(raw).decode("ascii")
    return host, int(port), auth_header


def _current_month(now: float | None = None) -> str:
    ts = time.time() if now is None else now
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m")


class BackupQuotaLedger:
    """Thread-safe monthly byte counter for backup egress with atomic JSON persistence."""

    def __init__(self, path: Path | None, limit_gib: float = 80.0, *, now_fn=time.time):
        self.path = Path(path) if path is not None else None
        self.limit_bytes = max(0, int(float(limit_gib) * GIB))
        self._now = now_fn
        self._lock = threading.Lock()
        self._month = _current_month(self._now())
        self._bytes = 0
        self._last_flush = 0.0
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("month") == self._month:
                self._bytes = max(0, int(data.get("backup_bytes") or 0))
        except (OSError, ValueError, TypeError):
            pass

    def _roll_locked(self) -> None:
        cur = _current_month(self._now())
        if cur != self._month:
            self._month = cur
            self._bytes = 0

    def _flush_locked(self, *, force: bool = False) -> None:
        if self.path is None:
            return
        now = time.monotonic()
        if not force and (now - self._last_flush) < 5.0:
            return
        self._last_flush = now
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + f".{os.getpid()}.tmp")
            payload = {
                "month": self._month,
                "backup_bytes": self._bytes,
                "limit_bytes": self.limit_bytes,
                "updated_at": round(self._now(), 3),
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def allowed(self) -> bool:
        with self._lock:
            self._roll_locked()
            return self.limit_bytes > 0 and self._bytes < self.limit_bytes

    def add(self, nbytes: int) -> bool:
        """Record ``nbytes`` sent/received via backup. Returns True while still below limit."""
        if nbytes <= 0:
            return self.allowed()
        with self._lock:
            self._roll_locked()
            before = self._bytes
            self._bytes += int(nbytes)
            crossed = before < self.limit_bytes <= self._bytes
            self._flush_locked(force=crossed)
            return self._bytes < self.limit_bytes

    def snapshot(self) -> dict:
        with self._lock:
            self._roll_locked()
            return {
                "month": self._month,
                "backup_bytes": self._bytes,
                "backup_gib": round(self._bytes / GIB, 4),
                "limit_gib": round(self.limit_bytes / GIB, 2),
                "exhausted": self._bytes >= self.limit_bytes,
            }


class FailoverController:
    """Tracks primary health and decides whether new connections route to primary or backup."""

    def __init__(
        self,
        primary_url: str,
        backup_url: str | None,
        *,
        quota: BackupQuotaLedger,
        fail_threshold: int = 2,
        cooldown_seconds: float = 30.0,
        connect_timeout: float = 2.5,
        clock=time.monotonic,
    ):
        self.primary = _parse_upstream(primary_url)
        self.backup = _parse_upstream(backup_url) if backup_url else None
        self.quota = quota
        self.fail_threshold = max(1, int(fail_threshold))
        self.cooldown_seconds = max(5.0, float(cooldown_seconds))
        self.connect_timeout = max(0.5, float(connect_timeout))
        self._clock = clock
        self._lock = threading.Lock()
        self._consecutive_fails = 0
        self._circuit_open_until = 0.0
        self._primary_failures_total = 0
        self._failovers_total = 0

    def choose(self) -> tuple[str, tuple[str, int, str | None]]:
        """Return ``("primary"|"backup", (host, port, auth_header))``."""
        now = self._clock()
        with self._lock:
            if self.backup is not None and now < self._circuit_open_until and self.quota.allowed():
                return "backup", self.backup
            return "primary", self.primary

    def can_fallback(self) -> bool:
        return self.backup is not None and self.quota.allowed()

    def record_primary_ok(self) -> None:
        with self._lock:
            self._consecutive_fails = 0
            self._circuit_open_until = 0.0

    def record_primary_failure(self) -> bool:
        """Record a primary connect/handshake failure. Returns True if circuit is now open."""
        now = self._clock()
        with self._lock:
            self._consecutive_fails += 1
            self._primary_failures_total += 1
            if self._consecutive_fails >= self.fail_threshold:
                was_open = now < self._circuit_open_until
                self._circuit_open_until = now + self.cooldown_seconds
                if not was_open and self.backup is not None and self.quota.allowed():
                    self._failovers_total += 1
                    LOG.warning("primary egress circuit opened for %.0fs; routing to backup", self.cooldown_seconds)
                return True
            return False

    def probe_primary(self) -> bool:
        """Lightweight TCP probe to primary upstream; closes circuit immediately upon success."""
        host, port, _ = self.primary
        try:
            with socket.create_connection((host, port), timeout=self.connect_timeout):
                self.record_primary_ok()
                return True
        except OSError:
            return False

    def status(self) -> dict:
        now = self._clock()
        with self._lock:
            circuit_open = now < self._circuit_open_until
            return {
                "active_route": "backup" if (circuit_open and self.can_fallback()) else "primary",
                "circuit_open": circuit_open,
                "circuit_remaining_s": round(max(0.0, self._circuit_open_until - now), 1),
                "consecutive_primary_fails": self._consecutive_fails,
                "primary_failures_total": self._primary_failures_total,
                "failovers_total": self._failovers_total,
                "has_backup": self.backup is not None,
                "quota": self.quota.snapshot(),
            }


def _read_header_block(sock: socket.socket, limit: int = 65536) -> bytes:
    buf = bytearray()
    while b"\r\n\r\n" not in buf and len(buf) < limit:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _rewrite_headers(header_bytes: bytes, auth_header: str | None) -> bytes:
    """Strip incoming client Proxy-Authorization and inject upstream Proxy-Authorization if configured."""
    head, sep, rest = header_bytes.partition(b"\r\n\r\n")
    lines = head.split(b"\r\n")
    if not lines:
        return header_bytes
    kept = [lines[0]]
    for line in lines[1:]:
        if line.lower().startswith(b"proxy-authorization:"):
            continue
        kept.append(line)
    if auth_header:
        kept.append(f"Proxy-Authorization: {auth_header}".encode("ascii"))
    return b"\r\n".join(kept) + sep + rest


def _relay_bidirectional(
    client: socket.socket,
    upstream: socket.socket,
    *,
    is_backup: bool,
    quota: BackupQuotaLedger,
    idle_timeout: float = 300.0,
) -> None:
    sel = selectors.DefaultSelector()
    try:
        sel.register(client, selectors.EVENT_READ, "c2u")
        sel.register(upstream, selectors.EVENT_READ, "u2c")
        while sel.get_map():
            events = sel.select(timeout=idle_timeout)
            if not events:
                break
            for key, _ in events:
                src = key.fileobj
                dst = upstream if key.data == "c2u" else client
                try:
                    data = src.recv(65536)
                except OSError:
                    data = b""
                if not data:
                    return
                if is_backup and not quota.add(len(data)):
                    LOG.error("backup monthly quota hard cap reached; closing backup tunnel")
                    return
                try:
                    dst.sendall(data)
                except OSError:
                    return
    finally:
        sel.close()


class FailoverProxyServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr, controller: FailoverController):
        self.controller = controller
        super().__init__(addr, _ProxyHandler)


class _ProxyHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        ctrl: FailoverController = self.server.controller  # type: ignore[attr-defined]
        client: socket.socket = self.request
        client.settimeout(ctrl.connect_timeout * 4)
        initial = _read_header_block(client)
        if not initial:
            return
        first_line = initial.split(b"\r\n", 1)[0].decode("latin1", "replace")
        if first_line.startswith("GET /healthz "):
            body = json.dumps(ctrl.status(), ensure_ascii=False).encode("utf-8")
            resp = (
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode("ascii")
                + body
            )
            client.sendall(resp)
            return

        route, target = ctrl.choose()
        upstream = self._connect_upstream(ctrl, route, target, initial)
        if upstream is None and route == "primary" and ctrl.can_fallback():
            ctrl.record_primary_failure()
            route, target = "backup", ctrl.backup  # type: ignore[assignment]
            upstream = self._connect_upstream(ctrl, route, target, initial)
        if upstream is None:
            try:
                client.sendall(b"HTTP/1.1 502 Bad Gateway\r\nConnection: close\r\n\r\n")
            except OSError:
                pass
            return
        try:
            _relay_bidirectional(client, upstream, is_backup=(route == "backup"), quota=ctrl.quota)
        finally:
            try:
                upstream.close()
            except OSError:
                pass

    def _connect_upstream(
        self,
        ctrl: FailoverController,
        route: str,
        target: tuple[str, int, str | None],
        initial: bytes,
    ) -> socket.socket | None:
        host, port, auth = target
        is_connect = initial.upper().startswith(b"CONNECT ")
        try:
            sock = socket.create_connection((host, port), timeout=ctrl.connect_timeout)
            sock.settimeout(ctrl.connect_timeout * 2)
            out = _rewrite_headers(initial, auth)
            sock.sendall(out)
            if is_connect:
                resp = _read_header_block(sock)
                if not resp or b" 200 " not in resp.split(b"\r\n", 1)[0]:
                    sock.close()
                    if route == "primary":
                        ctrl.record_primary_failure()
                    return None
                if route == "backup":
                    ctrl.quota.add(len(out) + len(resp))
                self.request.sendall(resp)
            elif route == "backup":
                ctrl.quota.add(len(out))
            sock.settimeout(None)
            self.request.settimeout(None)
            if route == "primary":
                ctrl.record_primary_ok()
            return sock
        except OSError:
            if route == "primary":
                ctrl.record_primary_failure()
            return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Failover HTTP CONNECT proxy with 80 GiB backup quota guard.")
    parser.add_argument("--listen", default="127.0.0.1:33012", help="Local bind host:port")
    parser.add_argument("--primary-env", default="COVEY_EGRESS_PRIMARY_URL", help="Env var holding primary proxy URL")
    parser.add_argument("--backup-env", default="COVEY_EGRESS_BACKUP_URL", help="Env var holding backup proxy URL")
    parser.add_argument("--quota-file", required=True, help="Path to monthly backup byte counter JSON")
    parser.add_argument("--backup-monthly-limit-gib", type=float, default=80.0, help="Hard monthly backup cap in GiB")
    parser.add_argument("--fail-threshold", type=int, default=2, help="Consecutive primary failures to open circuit")
    parser.add_argument("--cooldown-seconds", type=float, default=30.0, help="Circuit open duration before half-open")
    parser.add_argument("--connect-timeout", type=float, default=2.5, help="Upstream connect timeout in seconds")
    parser.add_argument("--probe-interval", type=float, default=15.0, help="Half-open primary probe interval in seconds")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    primary_url = os.environ.get(args.primary_env, "").strip()
    backup_url = os.environ.get(args.backup_env, "").strip() or None
    if not primary_url:
        raise SystemExit(f"missing env var {args.primary_env}")
    host, _, port_s = args.listen.rpartition(":")
    quota = BackupQuotaLedger(Path(args.quota_file), limit_gib=args.backup_monthly_limit_gib)
    ctrl = FailoverController(
        primary_url, backup_url, quota=quota, fail_threshold=args.fail_threshold,
        cooldown_seconds=args.cooldown_seconds, connect_timeout=args.connect_timeout,
    )
    stop = threading.Event()

    def _probe_loop() -> None:
        while not stop.wait(args.probe_interval):
            if ctrl.status()["circuit_open"]:
                ctrl.probe_primary()

    threading.Thread(target=_probe_loop, name="egress-primary-probe", daemon=True).start()
    with FailoverProxyServer((host or "127.0.0.1", int(port_s)), ctrl) as server:
        LOG.info("egress failover proxy listening on %s (backup=%s, cap=%.1fGiB)",
                 args.listen, bool(backup_url), args.backup_monthly_limit_gib)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
