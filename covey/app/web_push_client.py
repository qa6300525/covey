"""网页工作台同步的客户端 (app/web_sync.py): the page's /openapi over HTTP (``Client``, ``WebError``) and the thread a push step runs in, left behind when it
is stuck (``Worker``, ``Stuck``). No records are read here."""

from __future__ import annotations

import http.client
import json
import os
import queue
import select
import threading
import time
import urllib.parse
import urllib.request

from covey.core import env as cenv
from covey.core import http_upstream, web_sync

TIMEOUT = 20
CHECK_SECONDS = 10  # How often the config file's stat is looked at (Client.settings).
KEEPALIVE_IDLE_SECONDS = 45.0  # Max idle reuse age for a persistent HTTPS socket before opening a fresh one.


def _uses_https_proxy(host: str) -> bool:
    proxies = urllib.request.getproxies()
    if not (proxies.get("https") or proxies.get("all")):
        return False
    return not urllib.request.proxy_bypass(host)


def _socket_eof(sock) -> bool:
    """True when an idle HTTP/1.1 client socket is already readable (peer sent FIN/RST or TLS close_notify)."""
    if sock is None:
        return True
    try:
        readable, _, _ = select.select([sock], [], [], 0.0)
        return bool(readable)
    except (OSError, ValueError):
        return True


def config_stamp():
    """The stat of the config file COVEY_WEB_CONFIG names; None when it cannot be had."""
    path = str(cenv.get(web_sync.CONFIG_ENV, "") or "").strip()
    try:
        stat = os.stat(path) if path else None
    except OSError:
        return None
    return (stat.st_ino, stat.st_mtime_ns, stat.st_size) if stat else None


class WebError(Exception):
    """A request the page did not take: its HTTP status, or the connection."""

    def __init__(self, text, status=0) -> None:
        super().__init__(text)
        self.status = status


class Stuck(Exception):
    """A step that did not end within its time."""


class Worker:
    """A thread that runs the steps it is handed, one at a time. A step stuck in a system call is left to it: the caller hands the
    next steps to a new Worker, and this thread ends when the stuck step does."""

    def __init__(self, name) -> None:
        self.steps, self.ends = queue.Queue(), queue.Queue()
        self.thread = threading.Thread(target=self.run, name=name, daemon=True)
        self.thread.start()

    def run(self) -> None:
        while True:
            step = self.steps.get()
            if step is None:
                return
            try:
                self.ends.put((step(), None))
            except Exception as exc:  # noqa: BLE001 - raised in the caller's thread
                self.ends.put((None, exc))

    def call(self, step, seconds, moved=None):
        """``step``'s value (its exception is raised here). Stuck when it has not ended ``seconds`` after it began, or, with ``moved`` (the
        monotonic time of the step's last progress), ``seconds`` after its last progress: a long first push that keeps sending is not stuck.
        ``seconds`` may be a function, asked again each time the wait runs out: a step's allowance can grow while it runs (WebSync.loop
        gives one waiting on the page's answer the request's own TIMEOUT)."""
        allowance = seconds if callable(seconds) else (lambda: seconds)
        self.steps.put(step)
        last = time.monotonic()
        while True:
            try:
                value, exc = self.ends.get(timeout=max(0.0, last + allowance() - time.monotonic()))
                break
            except queue.Empty:
                newer = moved() if moved is not None else 0.0
                if newer > last:
                    last = newer
                    continue
                if time.monotonic() < last + allowance():
                    continue  # Its allowance grew meanwhile.
                self.steps.put(None)
                raise Stuck from None
        if exc is not None:
            raise exc
        return value


class Client:
    """The page's /openapi, with the key of the config's key_file. The config is read again when its file changed (a stat at most
    every CHECK_SECONDS) or the page refused a request (a replaced key, a fixed address), not opened again every 10 seconds:
    an NFS open that hung held the push for minutes (2026-11-23 T673)."""

    def __init__(self) -> None:
        self._default_opener = self.opener = http_upstream.opener()
        self._local = threading.local()
        self.loaded, self.config, self.stamp = 0.0, None, None

    def _https_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(host, port, timeout=timeout)

    def close(self) -> None:
        """Close persistent HTTPS connections cached on the calling thread."""
        conns = getattr(self._local, "conns", None)
        if not conns:
            return
        for conn, _ in list(conns.values()):
            try:
                conn.close()
            except OSError:
                pass
        conns.clear()

    def _request_https_keepalive(
        self, method: str, url: str, data: bytes | None, headers: dict[str, str], timeout: float,
    ) -> tuple[int, bytes]:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or 443
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        key = (host, port)
        conns: dict[tuple[str, int], tuple[http.client.HTTPSConnection, float]] | None = getattr(self._local, "conns", None)
        if conns is None:
            conns = {}
            self._local.conns = conns
        cached = conns.pop(key, None)
        conn: http.client.HTTPSConnection | None = None
        if cached is not None:
            cand, last_used = cached
            if cand.sock is not None and (time.monotonic() - last_used) <= KEEPALIVE_IDLE_SECONDS and not _socket_eof(cand.sock):
                conn = cand
            else:
                try:
                    cand.close()
                except OSError:
                    pass
        reused = conn is not None
        req_headers = {**headers, "Connection": "keep-alive"}
        req_body = b"" if data is None and method in ("POST", "PUT", "PATCH") else data

        def _once(active: http.client.HTTPSConnection) -> tuple[int, bytes]:
            if active.timeout != timeout:
                active.timeout = timeout
                if active.sock is not None:
                    active.sock.settimeout(timeout)
            active.request(method, target, body=req_body, headers=req_headers)
            resp = active.getresponse()
            raw_bytes = resp.read()
            conn_hdr = str(resp.getheader("Connection") or "").lower()
            if resp.will_close or "close" in conn_hdr or resp.status >= 300:
                active.close()
            else:
                conns[key] = (active, time.monotonic())
            return resp.status, raw_bytes

        if conn is None:
            conn = self._https_connection(host, port, timeout)
        try:
            return _once(conn)
        except (OSError, http.client.HTTPException) as exc:
            try:
                conn.close()
            except OSError:
                pass
            if reused and method == "GET":
                fresh = self._https_connection(host, port, timeout)
                try:
                    return _once(fresh)
                except (OSError, http.client.HTTPException) as retry_exc:
                    try:
                        fresh.close()
                    except OSError:
                        pass
                    if isinstance(retry_exc, OSError):
                        raise
                    raise OSError(type(retry_exc).__name__) from retry_exc
            if isinstance(exc, OSError):
                raise
            raise OSError(type(exc).__name__) from exc

    def settings(self) -> web_sync.Config:
        now = time.monotonic()
        if self.config is None or now - self.loaded > CHECK_SECONDS:
            stamp = config_stamp()
            if self.config is None or stamp != self.stamp:
                self.config, self.stamp = web_sync.load_config(), stamp
            self.loaded = now
        return self.config

    def known(self, name, default):
        """The config's ``name`` (push_seconds, poll_seconds) as last read, ``default`` before the first read: no file is touched,
        for the loops' own threads, which no stuck check watches (WebSync.loop)."""
        return getattr(self.config, name, default) if self.config is not None else default

    def request(self, method, path, body=None, *, timeout=TIMEOUT) -> dict:
        try:
            config = self.settings()
        except ValueError as exc:
            raise WebError(f"config: {exc}") from None
        data = None if body is None else json.dumps(body, ensure_ascii=False).encode()
        headers = {"Authorization": "Bearer " + config.key, **({"Content-Type": "application/json"} if data is not None else {})}
        full_url = config.base_url + path
        host = urllib.parse.urlsplit(full_url).hostname or ""
        use_keepalive = (
            self.opener is self._default_opener
            and full_url.startswith("https://")
            and bool(host)
            and not _uses_https_proxy(host)
        )
        try:
            if use_keepalive:
                status, raw = self._request_https_keepalive(method, full_url, data, headers, timeout)
            else:
                status, response = http_upstream.send(self.opener, method, full_url, data, headers, timeout)
                raw = response.read()
        except OSError as exc:
            raise WebError(type(exc).__name__) from None
        if status >= 300:
            self.loaded, self.stamp = 0.0, None  # The config or its key may have been fixed meanwhile: read it again.
            raise WebError(f"http {status}", status)
        try:
            value = json.loads(raw or b"{}")
        except ValueError:
            raise WebError("answer is not JSON", status) from None
        return value if isinstance(value, dict) else {}
