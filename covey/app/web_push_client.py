"""网页工作台同步的客户端 (app/web_sync.py): the page's /openapi over HTTP (``Client``, ``WebError``) and the thread a push step runs in, left behind when it
is stuck (``Worker``, ``Stuck``). No records are read here."""

from __future__ import annotations

import collections
import gzip
import http.client
import os
import queue
import select
import threading
import time
import urllib.parse
import urllib.request

from covey.core import env as cenv
from covey.core import fast_json, http_upstream, web_sync

TIMEOUT = 20
CHECK_SECONDS = 10  # How often the config file's stat is looked at (Client.settings).
KEEPALIVE_IDLE_SECONDS = 120.0  # Max idle reuse age for a persistent HTTP/HTTPS socket before opening a fresh one.
POOL_MAX_PER_KEY = 8  # Shared keep-alive connections cached per (scheme, host, port).
GZIP_REQUEST_MIN_BYTES = 2048  # Compress outgoing JSON bodies at or above 2 KiB; auto-downgrade on HTTP 415.


def _no_proxy_bypass(host: str) -> bool:
    """Merge both NO_PROXY and no_proxy (urllib only inspects one spelling when both are set)."""
    host_l = (host or "").strip().lower().strip("[]")
    if not host_l:
        return False
    entries = []
    for raw in (os.environ.get("NO_PROXY") or "", os.environ.get("no_proxy") or ""):
        if raw:
            entries.extend(part.strip().lower() for part in raw.split(",") if part.strip())
    for pat in entries:
        if pat == "*":
            return True
        if pat.startswith("*."):
            suffix = pat[1:]  # ".example.com"
            if host_l.endswith(suffix) or host_l == suffix[1:]:
                return True
        elif pat.startswith("."):
            if host_l.endswith(pat) or host_l == pat[1:]:
                return True
        elif host_l == pat or host_l.endswith("." + pat):
            return True
    return False


def _uses_https_proxy(host: str) -> bool:
    proxies = urllib.request.getproxies()
    if not (proxies.get("https") or proxies.get("all")):
        return False
    if _no_proxy_bypass(host):
        return False
    return not urllib.request.proxy_bypass(host)


def _uses_http_proxy(host: str) -> bool:
    if (host or "").strip().lower() in ("127.0.0.1", "localhost", "::1"):
        return False
    proxies = urllib.request.getproxies()
    if not (proxies.get("http") or proxies.get("all")):
        return False
    if _no_proxy_bypass(host):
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
        self._pool_lock = threading.Lock()
        self._pool: dict[tuple[str, str, int], collections.deque[tuple[http.client.HTTPConnection, float]]] = {}
        self._gzip_disabled: set[str] = set()  # base_url values whose server returned HTTP 415 or dropped gzipped requests
        self._gzip_supported: set[str] = set()  # base_url values proven to accept Content-Encoding: gzip
        self.loaded, self.config, self.stamp = 0.0, None, None

    def _https_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(host, port, timeout=timeout)

    def _http_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def close(self) -> None:
        """Close all pooled persistent HTTP/HTTPS connections."""
        with self._pool_lock:
            buckets = list(self._pool.values())
            self._pool.clear()
        for dq in buckets:
            while dq:
                conn, _ = dq.popleft()
                try:
                    conn.close()
                except OSError:
                    pass

    def _borrow_connection(self, key: tuple[str, str, int]) -> http.client.HTTPConnection | None:
        now = time.monotonic()
        stale: list[http.client.HTTPConnection] = []
        chosen: http.client.HTTPConnection | None = None
        with self._pool_lock:
            dq = self._pool.get(key)
            while dq:
                cand, last_used = dq.pop()  # LIFO: prefer the freshest warm socket
                if cand.sock is not None and (now - last_used) <= KEEPALIVE_IDLE_SECONDS and not _socket_eof(cand.sock):
                    chosen = cand
                    break
                stale.append(cand)
        for cand in stale:
            try:
                cand.close()
            except OSError:
                pass
        return chosen

    def _return_connection(self, key: tuple[str, str, int], conn: http.client.HTTPConnection) -> None:
        dropped: http.client.HTTPConnection | None = None
        with self._pool_lock:
            dq = self._pool.setdefault(key, collections.deque())
            dq.append((conn, time.monotonic()))
            while len(dq) > POOL_MAX_PER_KEY:
                dropped, _ = dq.popleft()
        if dropped is not None:
            try:
                dropped.close()
            except OSError:
                pass

    def _request_keepalive(
        self, scheme: str, method: str, url: str, data: bytes | None, headers: dict[str, str], timeout: float,
    ) -> tuple[int, bytes, dict[str, str]]:
        parts = urllib.parse.urlsplit(url)
        host = parts.hostname or ""
        port = parts.port or (443 if scheme == "https" else 80)
        target = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        key = (scheme, host, port)
        conn = self._borrow_connection(key)
        reused = conn is not None
        req_headers = {**headers, "Connection": "keep-alive"}
        req_body = b"" if data is None and method in ("POST", "PUT", "PATCH") else data

        def _make() -> http.client.HTTPConnection:
            return self._https_connection(host, port, timeout) if scheme == "https" else self._http_connection(host, port, timeout)

        def _once(active: http.client.HTTPConnection) -> tuple[int, bytes, dict[str, str]]:
            if active.timeout != timeout:
                active.timeout = timeout
                if active.sock is not None:
                    active.sock.settimeout(timeout)
            active.request(method, target, body=req_body, headers=req_headers)
            resp = active.getresponse()
            raw_bytes = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()} if hasattr(resp, "getheaders") else {}
            conn_hdr = str(resp.getheader("Connection") or "").lower()
            if resp.will_close or "close" in conn_hdr or resp.status >= 300:
                active.close()
            else:
                self._return_connection(key, active)
            return resp.status, raw_bytes, resp_headers

        if conn is None:
            conn = _make()
        try:
            return _once(conn)
        except (OSError, http.client.HTTPException) as exc:
            try:
                conn.close()
            except OSError:
                pass
            if reused and method == "GET":
                fresh = _make()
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

    def _request_https_keepalive(
        self, method: str, url: str, data: bytes | None, headers: dict[str, str], timeout: float,
    ) -> tuple[int, bytes]:
        status, raw, _ = self._request_keepalive("https", method, url, data, headers, timeout)
        return status, raw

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
        raw_data = None if body is None else fast_json.dumps_bytes(body)
        base_headers = {"Authorization": "Bearer " + config.key, "Accept-Encoding": "gzip"}
        if raw_data is not None:
            base_headers["Content-Type"] = "application/json"
        full_url = config.base_url + path
        parsed = urllib.parse.urlsplit(full_url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname or ""
        is_direct = bool(getattr(config, "direct", False))
        use_keepalive = (
            self.opener is self._default_opener
            and bool(host)
            and (
                (scheme == "https" and (is_direct or not _uses_https_proxy(host)))
                or (scheme == "http" and (is_direct or not _uses_http_proxy(host)))
            )
        )

        def _send(payload: bytes | None, extra_headers: dict[str, str]) -> tuple[int, bytes, dict[str, str]]:
            hdrs = {**base_headers, **extra_headers}
            if use_keepalive:
                return self._request_keepalive(scheme, method, full_url, payload, hdrs, timeout)
            st, response = http_upstream.send(self.opener, method, full_url, payload, hdrs, timeout)
            rh = {k.lower(): v for k, v in response.headers.items()} if hasattr(response, "headers") and response.headers else {}
            return st, response.read(), rh

        with self._pool_lock:
            gzip_disabled = config.base_url in self._gzip_disabled
        compressed = (
            raw_data is not None
            and len(raw_data) >= GZIP_REQUEST_MIN_BYTES
            and not gzip_disabled
        )
        try:
            if compressed:
                gz_data = gzip.compress(raw_data, compresslevel=6)
                try:
                    status, raw, resp_headers = _send(gz_data, {"Content-Encoding": "gzip"})
                except OSError as gz_exc:
                    with self._pool_lock:
                        known_supported = config.base_url in self._gzip_supported
                    if not known_supported and type(gz_exc).__name__ == "RemoteDisconnected":
                        # Retry once as raw JSON without permanently blacklisting gzip (transient idle-socket drop).
                        status, raw, resp_headers = _send(raw_data, {})
                    else:
                        raise
                else:
                    if status == 415:
                        with self._pool_lock:
                            self._gzip_disabled.add(config.base_url)
                        status, raw, resp_headers = _send(raw_data, {})
                    elif status < 300:
                        with self._pool_lock:
                            self._gzip_supported.add(config.base_url)
            else:
                status, raw, resp_headers = _send(raw_data, {})
        except OSError as exc:
            raise WebError(type(exc).__name__) from None
        if raw and "gzip" in str(resp_headers.get("content-encoding") or "").lower():
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        if status >= 300:
            self.loaded, self.stamp = 0.0, None  # The config or its key may have been fixed meanwhile: read it again.
            raise WebError(f"http {status}", status)
        try:
            value = fast_json.loads(raw) if raw else {}
        except ValueError:
            raise WebError("answer is not JSON", status) from None
        return value if isinstance(value, dict) else {}
