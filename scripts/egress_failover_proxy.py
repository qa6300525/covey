#!/usr/bin/env python3
"""Local HTTP CONNECT / forward failover proxy with health circuit-breaker and monthly backup traffic cap.

Designed for rubrics egress hardening (T386 / H1):
- Primary upstream (e.g. US residential proxy) serves normal traffic with a tight connect timeout.
- After ``--fail-threshold`` (default 2) consecutive real primary failures, the circuit opens for
  ``--cooldown-seconds`` (default 60s) and routes traffic to a backup upstream (e.g. gcp-sg-01).
- Backup egress bytes are persisted per calendar month; crossing ``--backup-warn-gib`` (default 60 GiB)
  logs a persisted warning, and reaching ``--backup-monthly-limit-gib`` (default 80 GiB, safely below
  the 100 GiB monthly hard limit) immediately closes the backup tunnel and reverts to primary.
- Only after cooldown expires, a real end-to-end HTTPS CONNECT (+ TLS handshake) probe through the
  primary upstream to ``--probe-target`` (default ``daily-cloudcode-pa.googleapis.com:443``, 3s timeout)
  restores primary; failed probes extend cooldown another 60s without flapping.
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
import ssl
import threading
import time
from urllib.parse import urlsplit

GIB = 1024 ** 3
DEFAULT_FAIL_THRESHOLD = 2
DEFAULT_COOLDOWN_SECONDS = 60.0
DEFAULT_CONNECT_TIMEOUT = 2.5
DEFAULT_BACKUP_WARN_GIB = 60.0
DEFAULT_BACKUP_LIMIT_GIB = 80.0
DEFAULT_PROBE_TARGET = "daily-cloudcode-pa.googleapis.com:443"
DEFAULT_PROBE_TIMEOUT = 3.0
DEFAULT_PROBE_INTERVAL = 5.0
_PROXY_FAILURE_STATUSES = frozenset({502, 503, 504})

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


def _parse_host_port(target: str, default_port: int = 443) -> tuple[str, int]:
    """Parse ``host[:port]`` (or ``[ipv6]:port``) for HTTPS CONNECT probing."""
    text = (target or "").strip()
    if not text:
        raise ValueError("empty probe target")
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise ValueError("invalid IPv6 probe target")
        host = text[1:end]
        rest = text[end + 1:]
        port = int(rest[1:]) if rest.startswith(":") else default_port
        return host, port
    if ":" in text:
        host, _, port_s = text.rpartition(":")
        if host and port_s.isdigit():
            return host, int(port_s)
    return text, default_port


def _parse_http_status(resp: bytes) -> int | None:
    """Return HTTP status code from the first response line, or None if malformed."""
    if not resp:
        return None
    first = resp.split(b"\r\n", 1)[0]
    parts = first.split(b" ", 2)
    if len(parts) < 2 or not parts[0].upper().startswith(b"HTTP/") or not parts[1].isdigit():
        return None
    return int(parts[1])


def _current_month(now: float | None = None) -> str:
    ts = time.time() if now is None else now
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m")


class BackupQuotaLedger:
    """Thread-safe monthly byte counter for backup egress with 60 GiB warning & 80 GiB hard cap."""

    def __init__(
        self,
        path: Path | None,
        limit_gib: float = DEFAULT_BACKUP_LIMIT_GIB,
        *,
        warn_gib: float | None = None,
        now_fn=time.time,
    ):
        self.path = Path(path) if path is not None else None
        self.limit_bytes = max(0, int(float(limit_gib) * GIB))
        if warn_gib is None:
            warn_val = min(DEFAULT_BACKUP_WARN_GIB, float(limit_gib) * 0.75)
        else:
            warn_val = float(warn_gib)
        self.warn_bytes = max(0, int(warn_val * GIB))
        self._now = now_fn
        self._lock = threading.Lock()
        self._month = _current_month(self._now())
        self._bytes = 0
        self._warned = False
        self._last_flush = 0.0
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.exists():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data.get("month") == self._month:
                self._bytes = max(0, int(data.get("backup_bytes") or 0))
                self._warned = bool(
                    data.get("warn_reached")
                    or (self.warn_bytes > 0 and self._bytes >= self.warn_bytes)
                )
        except (OSError, ValueError, TypeError):
            pass

    def _roll_locked(self) -> None:
        cur = _current_month(self._now())
        if cur != self._month:
            self._month = cur
            self._bytes = 0
            self._warned = False
            self._flush_locked(force=True)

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
                "backup_gib": round(self._bytes / GIB, 4),
                "warn_bytes": self.warn_bytes,
                "warn_gib": round(self.warn_bytes / GIB, 4),
                "warn_reached": self.warn_bytes > 0 and self._bytes >= self.warn_bytes,
                "limit_bytes": self.limit_bytes,
                "limit_gib": round(self.limit_bytes / GIB, 4),
                "exhausted": self.limit_bytes <= 0 or self._bytes >= self.limit_bytes,
                "updated_at": round(self._now(), 3),
            }
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def flush(self) -> None:
        with self._lock:
            self._roll_locked()
            self._flush_locked(force=True)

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
            crossed_warn = self.warn_bytes > 0 and not self._warned and self._bytes >= self.warn_bytes
            if crossed_warn:
                self._warned = True
                LOG.warning(
                    "backup egress monthly warning threshold reached: %.4f / %.4f GiB (hard cap %.4f GiB)",
                    self._bytes / GIB,
                    self.warn_bytes / GIB,
                    self.limit_bytes / GIB,
                )
            crossed_limit = self.limit_bytes > 0 and before < self.limit_bytes <= self._bytes
            if crossed_limit:
                LOG.error(
                    "backup egress monthly hard cap reached: %.4f / %.4f GiB; disabling backup failover",
                    self._bytes / GIB,
                    self.limit_bytes / GIB,
                )
            self._flush_locked(force=crossed_warn or crossed_limit)
            return self.limit_bytes > 0 and self._bytes < self.limit_bytes

    def snapshot(self) -> dict:
        with self._lock:
            self._roll_locked()
            return {
                "month": self._month,
                "backup_bytes": self._bytes,
                "backup_gib": round(self._bytes / GIB, 4),
                "warn_gib": round(self.warn_bytes / GIB, 4),
                "warn_reached": self.warn_bytes > 0 and self._bytes >= self.warn_bytes,
                "limit_gib": round(self.limit_bytes / GIB, 4),
                "exhausted": self.limit_bytes <= 0 or self._bytes >= self.limit_bytes,
            }


class FailoverController:
    """Tracks primary health and decides whether new connections route to primary or backup."""

    def __init__(
        self,
        primary_url: str,
        backup_url: str | None,
        *,
        quota: BackupQuotaLedger,
        fail_threshold: int = DEFAULT_FAIL_THRESHOLD,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        connect_timeout: float = DEFAULT_CONNECT_TIMEOUT,
        probe_target: str = DEFAULT_PROBE_TARGET,
        probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
        probe_tls: bool = True,
        clock=time.monotonic,
    ):
        self.primary = _parse_upstream(primary_url)
        self.backup = _parse_upstream(backup_url) if backup_url else None
        self.quota = quota
        self.fail_threshold = max(1, int(fail_threshold))
        self.cooldown_seconds = max(5.0, float(cooldown_seconds))
        self.connect_timeout = max(0.5, float(connect_timeout))
        self.probe_target = _parse_host_port(probe_target)
        self.probe_timeout = max(0.5, float(probe_timeout))
        self.probe_tls = bool(probe_tls)
        self._clock = clock
        self._lock = threading.Lock()
        self._consecutive_fails = 0
        self._circuit_open = False
        self._circuit_open_until = 0.0
        self._primary_failures_total = 0
        self._failovers_total = 0
        self._probe_failures_total = 0
        self._probe_successes_total = 0
        self._last_probe_ok: bool | None = None

    def choose(self) -> tuple[str, tuple[str, int, str | None]]:
        """Return ``("primary"|"backup", (host, port, auth_header))``."""
        with self._lock:
            if self._circuit_open and self.backup is not None and self.quota.allowed():
                return "backup", self.backup
            return "primary", self.primary

    def can_fallback(self) -> bool:
        return self.backup is not None and self.quota.allowed()

    def needs_probe(self) -> bool:
        """True only when circuit is open AND cooldown has elapsed (ready for half-open probe)."""
        now = self._clock()
        with self._lock:
            return self._circuit_open and now >= self._circuit_open_until

    def record_primary_ok(self) -> None:
        with self._lock:
            was_open = self._circuit_open
            self._consecutive_fails = 0
            self._circuit_open = False
            self._circuit_open_until = 0.0
        if was_open:
            LOG.info("primary egress recovered; circuit closed")

    def record_primary_failure(self) -> bool:
        """Record a single primary connect/handshake/response failure. Returns True if circuit is open."""
        now = self._clock()
        opened_now = False
        with self._lock:
            self._consecutive_fails += 1
            self._primary_failures_total += 1
            if self._consecutive_fails >= self.fail_threshold:
                was_open = self._circuit_open
                self._circuit_open = True
                self._circuit_open_until = now + self.cooldown_seconds
                if not was_open and self.backup is not None and self.quota.allowed():
                    self._failovers_total += 1
                    opened_now = True
                is_open = True
            else:
                is_open = self._circuit_open
            fails = self._consecutive_fails
        if opened_now:
            LOG.warning(
                "primary egress circuit opened for %.0fs after %d consecutive failures; routing to backup",
                self.cooldown_seconds,
                fails,
            )
        return is_open

    def probe_primary(self) -> bool:
        """End-to-end HTTPS CONNECT (+ optional TLS handshake) probe via primary upstream.

        Closes the circuit only when primary genuinely establishes an HTTPS tunnel to ``probe_target``
        within ``probe_timeout``. On failure while the circuit is open, extends cooldown by another
        ``cooldown_seconds`` to prevent rapid flapping.
        """
        host, port, auth = self.primary
        target_host, target_port = self.probe_target
        deadline = time.monotonic() + self.probe_timeout
        sock: socket.socket | None = None
        tls_sock: socket.socket | None = None
        try:
            rem = max(0.1, deadline - time.monotonic())
            sock = socket.create_connection((host, port), timeout=rem)
            rem = deadline - time.monotonic()
            if rem <= 0.05:
                raise TimeoutError("primary probe deadline exceeded after connect")
            sock.settimeout(rem)
            lines = [
                f"CONNECT {target_host}:{target_port} HTTP/1.1",
                f"Host: {target_host}:{target_port}",
            ]
            if auth:
                lines.append(f"Proxy-Authorization: {auth}")
            req = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
            sock.sendall(req)
            resp = _read_header_block(sock)
            if _parse_http_status(resp) != 200:
                raise OSError("primary probe CONNECT rejected")
            if self.probe_tls:
                rem = deadline - time.monotonic()
                if rem <= 0.05:
                    raise TimeoutError("primary probe deadline exceeded before TLS")
                sock.settimeout(rem)
                ctx = ssl.create_default_context()
                tls_sock = ctx.wrap_socket(sock, server_hostname=target_host)
                sock = None
            with self._lock:
                self._probe_successes_total += 1
                self._last_probe_ok = True
            self.record_primary_ok()
            return True
        except (OSError, ssl.SSLError, TimeoutError):
            now = self._clock()
            with self._lock:
                self._probe_failures_total += 1
                self._last_probe_ok = False
                if self._circuit_open:
                    self._circuit_open_until = now + self.cooldown_seconds
            LOG.warning(
                "primary egress HTTPS probe failed (%s:%d); extending cooldown %.0fs",
                target_host,
                target_port,
                self.cooldown_seconds,
            )
            return False
        finally:
            for s in (tls_sock, sock):
                if s is not None:
                    try:
                        s.close()
                    except OSError:
                        pass

    def maybe_probe_primary(self) -> bool:
        """Probe primary only once the cooldown window has elapsed."""
        if not self.needs_probe():
            return False
        return self.probe_primary()

    def status(self) -> dict:
        now = self._clock()
        with self._lock:
            circuit_open = self._circuit_open
            remaining = round(max(0.0, self._circuit_open_until - now), 1) if circuit_open else 0.0
            if not circuit_open:
                state = "closed"
            elif now < self._circuit_open_until:
                state = "open"
            else:
                state = "half_open"
            target_host, target_port = self.probe_target
            return {
                "active_route": "backup" if (circuit_open and self.can_fallback()) else "primary",
                "circuit_open": circuit_open,
                "circuit_state": state,
                "circuit_remaining_s": remaining,
                "consecutive_primary_fails": self._consecutive_fails,
                "primary_failures_total": self._primary_failures_total,
                "failovers_total": self._failovers_total,
                "fail_threshold": self.fail_threshold,
                "cooldown_seconds": self.cooldown_seconds,
                "probe_target": f"{target_host}:{target_port}",
                "probe_tls": self.probe_tls,
                "probe_successes_total": self._probe_successes_total,
                "probe_failures_total": self._probe_failures_total,
                "last_probe_ok": self._last_probe_ok,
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
            # Primary failure was already recorded strictly once inside _connect_upstream.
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
        sock: socket.socket | None = None
        try:
            sock = socket.create_connection((host, port), timeout=ctrl.connect_timeout)
            sock.settimeout(ctrl.connect_timeout * 2)
            out = _rewrite_headers(initial, auth)
            sock.sendall(out)
            resp = _read_header_block(sock)
            status = _parse_http_status(resp)
            if is_connect:
                ok = status == 200 and b"\r\n\r\n" in resp
            else:
                ok = (
                    b"\r\n\r\n" in resp
                    and status is not None
                    and status not in _PROXY_FAILURE_STATUSES
                )
            if not ok:
                sock.close()
                sock = None
                if route == "primary":
                    ctrl.record_primary_failure()
                return None
            if route == "backup":
                if not ctrl.quota.add(len(out) + len(resp)):
                    LOG.error("backup monthly quota hard cap reached during upstream handshake")
                    sock.close()
                    sock = None
                    return None
            if route == "primary":
                ctrl.record_primary_ok()
            sock.settimeout(None)
            self.request.settimeout(None)
        except OSError:
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass
            if route == "primary":
                ctrl.record_primary_failure()
            return None

        try:
            self.request.sendall(resp)
        except OSError:
            try:
                sock.close()
            except OSError:
                pass
            return None
        return sock


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Failover HTTP CONNECT proxy with 80 GiB backup quota guard.")
    parser.add_argument("--listen", default="127.0.0.1:33012", help="Local bind host:port")
    parser.add_argument("--primary-env", default="COVEY_EGRESS_PRIMARY_URL", help="Env var holding primary proxy URL")
    parser.add_argument("--backup-env", default="COVEY_EGRESS_BACKUP_URL", help="Env var holding backup proxy URL")
    parser.add_argument("--quota-file", required=True, help="Path to monthly backup byte counter JSON")
    parser.add_argument("--backup-warn-gib", type=float, default=DEFAULT_BACKUP_WARN_GIB,
                        help="Monthly backup warning threshold in GiB (default 60)")
    parser.add_argument("--backup-monthly-limit-gib", type=float, default=DEFAULT_BACKUP_LIMIT_GIB,
                        help="Hard monthly backup cap in GiB (default 80)")
    parser.add_argument("--fail-threshold", type=int, default=DEFAULT_FAIL_THRESHOLD,
                        help="Consecutive primary failures to open circuit (default 2)")
    parser.add_argument("--cooldown-seconds", type=float, default=DEFAULT_COOLDOWN_SECONDS,
                        help="Circuit open cooldown before HTTPS probe recovery (default 60s)")
    parser.add_argument("--connect-timeout", type=float, default=DEFAULT_CONNECT_TIMEOUT,
                        help="Upstream connect timeout in seconds")
    parser.add_argument("--probe-target", default=DEFAULT_PROBE_TARGET,
                        help="host:port for end-to-end HTTPS CONNECT primary recovery probe")
    parser.add_argument("--probe-timeout", type=float, default=DEFAULT_PROBE_TIMEOUT,
                        help="End-to-end primary recovery probe timeout in seconds (default 3s)")
    parser.add_argument("--no-probe-tls", action="store_true",
                        help="Skip TLS handshake inside CONNECT probe (for local non-TLS test harnesses)")
    parser.add_argument("--probe-interval", type=float, default=DEFAULT_PROBE_INTERVAL,
                        help="Poll interval in seconds to check whether cooldown has elapsed (default 5s)")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    primary_url = os.environ.get(args.primary_env, "").strip()
    backup_url = os.environ.get(args.backup_env, "").strip() or None
    if not primary_url:
        raise SystemExit(f"missing env var {args.primary_env}")
    host, _, port_s = args.listen.rpartition(":")
    quota = BackupQuotaLedger(
        Path(args.quota_file),
        limit_gib=args.backup_monthly_limit_gib,
        warn_gib=args.backup_warn_gib,
    )
    ctrl = FailoverController(
        primary_url,
        backup_url,
        quota=quota,
        fail_threshold=args.fail_threshold,
        cooldown_seconds=args.cooldown_seconds,
        connect_timeout=args.connect_timeout,
        probe_target=args.probe_target,
        probe_timeout=args.probe_timeout,
        probe_tls=not args.no_probe_tls,
    )
    stop = threading.Event()

    def _probe_loop() -> None:
        while not stop.wait(max(0.2, float(args.probe_interval))):
            ctrl.maybe_probe_primary()

    threading.Thread(target=_probe_loop, name="egress-primary-probe", daemon=True).start()
    with FailoverProxyServer((host or "127.0.0.1", int(port_s)), ctrl) as server:
        LOG.info(
            "egress failover proxy listening on %s (backup=%s, warn=%.1fGiB, cap=%.1fGiB, cooldown=%.0fs, probe=%s)",
            args.listen,
            bool(backup_url),
            args.backup_warn_gib,
            args.backup_monthly_limit_gib,
            args.cooldown_seconds,
            args.probe_target,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            quota.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
