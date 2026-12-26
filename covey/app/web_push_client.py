"""网页工作台同步的客户端 (app/web_sync.py): the page's /openapi over HTTP (``Client``, ``WebError``) and the thread a push step runs in, left behind when it
is stuck (``Worker``, ``Stuck``). No records are read here."""

from __future__ import annotations

import collections
import email.utils
import gzip
import http.client
import os
import queue
import random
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
MAX_CONCURRENT_REQUESTS = 4  # Bounded remote concurrency for push/ack/live/image/file requests (preserves T378 throughput without flooding BFF).
MAX_LONG_POLL_REQUESTS = 2  # Isolated concurrency slot for GET /sync/inbox long-poll so push bursts and inbox never starve each other.
LIGHT_RETRY_MIN_WAIT = 0.15  # Jittered backoff (s) before 1 light retry on read-only GET /sync/inbox or idempotent POST /sync/ack.
LIGHT_RETRY_MAX_WAIT = 0.45
RATE_LIMIT_BASE_WAIT = 1.0  # Base backoff (s) on HTTP 429 when server omits Retry-After.
RATE_LIMIT_MAX_WAIT = 15.0  # Cap (s) for HTTP 429 Retry-After parsing / calculation.
SHARED_COOLDOWN_MAX = 10.0  # Hard upper cap (s) on shared _cooldown_until so bursts never stall inbox/steer indefinitely.
TRANSPORT_COOLDOWN_BASE = 0.5  # Shared jittered pacing base (s) after OSError/TimeoutError or semaphore wait timeout.
TRANSPORT_COOLDOWN_MAX = 8.0  # Cap (s) for transport/timeout shared cooldown (bounded below SHARED_COOLDOWN_MAX).
INBOX_COOLDOWN_MAX_WAIT = 4.0  # Cap (s) on GET /sync/inbox cooldown wait during shared 429/timeout congestion.
LIGHT_RETRY_429_MAX_WAIT = 4.0  # Cap (s) for single inline light retry on HTTP 429 so Worker steps never falsely hit Stuck.
TRANSIENT_COOLDOWN_BASE = 0.25  # Shared jittered pacing base (s) after consecutive remote 5xx responses on push/regular slots.
TRANSIENT_COOLDOWN_MAX = 4.0  # Cap (s) for shared 5xx pacing on push/regular slots.
TRANSIENT_HTTP_STATUSES = frozenset({500, 502, 503, 504})
AUTH_RESET_STATUSES = frozenset({401, 403})  # Only auth failures invalidate the cached web config.
LIGHT_RETRY_NETWORK_ERRORS = frozenset({
    "TimeoutError",
    "ConnectionResetError",
    "ConnectionAbortedError",
    "BrokenPipeError",
    "ConnectionRefusedError",
    "RemoteDisconnected",
    "BadStatusLine",
    "IncompleteRead",
    "SSLEOFError",
    "SSLZeroReturnError",
    "SSLError",
    "OSError",
    "URLError",
    "gaierror",
})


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


def parse_retry_after(raw: str | None, *, now_wall: float | None = None) -> float | None:
    """Parse an HTTP Retry-After header (delta-seconds or HTTP-date) into non-negative seconds; None if absent/invalid."""
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        seconds = None
    if seconds is not None:
        return max(0.0, seconds) if seconds == seconds else None
    try:
        dt = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if dt is None:
        return None
    now = time.time() if now_wall is None else float(now_wall)
    try:
        ts = dt.timestamp()
    except (OSError, OverflowError, ValueError):
        return None
    return max(0.0, ts - now)


class WebError(Exception):
    """A request the page did not take: its HTTP status, or the connection."""

    def __init__(self, text, status=0, *, retry_after: float | None = None) -> None:
        super().__init__(text)
        self.status = status
        self.retry_after = retry_after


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
    every CHECK_SECONDS) or the page refused auth (401/403: a replaced key), not opened again every 10 seconds:
    an NFS open that hung held the push for minutes (2026-11-23 T673)."""

    def __init__(
        self,
        *,
        max_concurrent: int = MAX_CONCURRENT_REQUESTS,
        max_long_poll: int = MAX_LONG_POLL_REQUESTS,
        shutdown: threading.Event | None = None,
        clock=None,
    ) -> None:
        self._default_opener = self.opener = http_upstream.opener()
        self._pool_lock = threading.Lock()
        self._config_lock = threading.Lock()
        self._throttle_lock = threading.Lock()
        self._clock = clock
        self._pool: dict[tuple[str, str, int], collections.deque[tuple[http.client.HTTPConnection, float]]] = {}
        self._gzip_disabled: set[str] = set()  # base_url values whose server returned HTTP 415 or dropped gzipped requests
        self._gzip_supported: set[str] = set()  # base_url values proven to accept Content-Encoding: gzip
        self._max_concurrent = max(1, int(max_concurrent))
        self._max_long_poll = max(1, int(max_long_poll))
        self._remote_sem = threading.BoundedSemaphore(self._max_concurrent)
        self._long_poll_sem = threading.BoundedSemaphore(self._max_long_poll)
        self._cooldown_until = 0.0
        self._inbox_cooldown_until = 0.0
        self._rate_limit_streak = 0
        self._transient_streak = 0
        self._transport_streak = 0
        self._closed = threading.Event()
        self._shutdown = shutdown
        self.stats: dict[str, int] = {
            "inflight": 0,
            "peak_inflight": 0,
            "long_poll_inflight": 0,
            "peak_long_poll_inflight": 0,
            "throttled_waits": 0,
            "light_retries_ok": 0,
            "light_retries_failed": 0,
            "rate_limited": 0,
            "transport_errors": 0,
            "semaphore_timeouts": 0,
        }
        self.loaded, self.config, self.stamp = 0.0, None, None
        self._refusals = 0

    def _now(self) -> float:
        return time.monotonic() if self._clock is None else float(self._clock())

    def _https_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPSConnection:
        return http.client.HTTPSConnection(host, port, timeout=timeout)

    def _http_connection(self, host: str, port: int, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def close(self) -> None:
        """Close all pooled persistent HTTP/HTTPS connections and wake any waiting backoff sleepers."""
        self._closed.set()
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

    def _is_closed(self) -> bool:
        return self._closed.is_set() or (self._shutdown is not None and self._shutdown.is_set())

    def _wait(self, seconds: float) -> bool:
        """Sleep up to ``seconds`` without calling ``shutdown.wait`` (which tests may patch for loop backoff checks).
        Returns True if the client closed or shutdown was signaled before the delay elapsed."""
        remaining = max(0.0, float(seconds))
        if remaining <= 0.0:
            return self._is_closed()
        if self._shutdown is None:
            return self._closed.wait(remaining)
        deadline = time.monotonic() + remaining
        while True:
            if self._is_closed():
                return True
            left = deadline - time.monotonic()
            if left <= 0.0:
                return self._is_closed()
            if self._closed.wait(min(0.05, left)):
                return True

    @staticmethod
    def _is_long_poll(method: str, path: str) -> bool:
        return method == "GET" and path.startswith("/sync/inbox")

    @staticmethod
    def _is_light_retryable_endpoint(method: str, path: str) -> bool:
        """Only read-only GET /sync/inbox and explicitly idempotent POST /sync/ack retry once inside Client.
        POST /sync/upsert owns its own retry + TransientLog in WebSync._post_upsert (avoiding double retries).
        All other non-idempotent writes NEVER auto-retry (AGENTS.md Rule 1)."""
        if method == "GET" and path.startswith("/sync/inbox"):
            return True
        if method == "POST" and path == "/sync/ack":
            return True
        return False

    @staticmethod
    def _is_retryable_error(exc: WebError) -> bool:
        if exc.status == 429 or exc.status in TRANSIENT_HTTP_STATUSES:
            return True
        if exc.status != 0:
            return False
        return str(exc).strip() in LIGHT_RETRY_NETWORK_ERRORS

    @staticmethod
    def _compute_429_delay(retry_after: float | None, streak: int) -> float:
        if retry_after is not None:
            base = min(RATE_LIMIT_MAX_WAIT, max(0.2, float(retry_after)))
            return min(RATE_LIMIT_MAX_WAIT, base + random.uniform(0.0, 0.25))
        base = min(RATE_LIMIT_MAX_WAIT, RATE_LIMIT_BASE_WAIT * (2 ** min(max(streak - 1, 0), 4)))
        return min(RATE_LIMIT_MAX_WAIT, random.uniform(base * 0.75, base * 1.25))

    @staticmethod
    def _compute_5xx_cooldown(streak: int) -> float:
        base = min(TRANSIENT_COOLDOWN_MAX, TRANSIENT_COOLDOWN_BASE * (2 ** min(max(streak - 2, 0), 4)))
        return min(TRANSIENT_COOLDOWN_MAX, random.uniform(base * 0.75, base * 1.25))

    @staticmethod
    def _compute_transport_cooldown(streak: int) -> float:
        cap = min(TRANSPORT_COOLDOWN_MAX, SHARED_COOLDOWN_MAX)
        base = min(cap, TRANSPORT_COOLDOWN_BASE * (2 ** min(max(streak - 1, 0), 4)))
        return min(cap, random.uniform(base * 0.75, base * 1.25))

    @staticmethod
    def _light_retry_delay(exc: WebError) -> float:
        if exc.status == 429:
            if exc.retry_after is not None:
                return min(LIGHT_RETRY_429_MAX_WAIT, max(LIGHT_RETRY_MIN_WAIT, exc.retry_after) + random.uniform(0.0, 0.2))
            return random.uniform(0.4, 1.0)
        return random.uniform(LIGHT_RETRY_MIN_WAIT, LIGHT_RETRY_MAX_WAIT)

    def _set_cooldown(self, delay: float, *, affect_inbox: bool = False) -> float:
        """Advance shared cooldown window while enforcing SHARED_COOLDOWN_MAX / INBOX_COOLDOWN_MAX_WAIT upper caps."""
        now = self._now()
        cap = max(0.0, float(SHARED_COOLDOWN_MAX))
        clamped = min(cap, max(0.0, float(delay)))
        if clamped <= 0.0:
            return 0.0
        target = now + clamped
        cap_until = now + cap
        with self._throttle_lock:
            self._cooldown_until = min(cap_until, max(self._cooldown_until, target))
            if affect_inbox:
                inbox_cap = min(cap, max(0.0, float(INBOX_COOLDOWN_MAX_WAIT)))
                if inbox_cap > 0.0:
                    inbox_target = now + min(clamped, inbox_cap)
                    inbox_cap_until = now + inbox_cap
                    self._inbox_cooldown_until = min(inbox_cap_until, max(self._inbox_cooldown_until, inbox_target))
        return clamped

    def cooldown_remaining(self, *, now: float | None = None) -> float:
        """Remaining seconds in the shared congestion cooldown window."""
        cur = self._now() if now is None else float(now)
        with self._throttle_lock:
            rem = max(0.0, self._cooldown_until - cur)
        return min(rem, max(0.0, float(SHARED_COOLDOWN_MAX)))

    def inbox_cooldown_remaining(self, *, now: float | None = None) -> float:
        """Remaining seconds of bounded shared 429/timeout cooldown applicable to GET /sync/inbox."""
        cur = self._now() if now is None else float(now)
        with self._throttle_lock:
            rem = max(0.0, self._inbox_cooldown_until - cur)
        return min(rem, max(0.0, float(INBOX_COOLDOWN_MAX_WAIT)))

    def in_burst(self) -> bool:
        """True when Client is currently inside a consecutive 429/transport/5xx failure burst (or half-life tail)."""
        with self._throttle_lock:
            return (
                self._rate_limit_streak >= 2
                or self._transport_streak >= 2
                or self._transient_streak >= 2
            )

    def is_congested(self, *, now: float | None = None) -> bool:
        """True when either a shared cooldown is active or Client is in a consecutive failure burst."""
        cur = self._now() if now is None else float(now)
        with self._throttle_lock:
            return (
                self._cooldown_until > cur
                or self._rate_limit_streak >= 2
                or self._transport_streak >= 2
                or self._transient_streak >= 2
            )

    def _wait_for_cooldown(self, max_wait: float) -> None:
        remaining = self.cooldown_remaining()
        if remaining <= 0.0:
            return
        wait = min(remaining, max(0.0, float(max_wait)))
        if wait <= 0.0:
            return
        with self._throttle_lock:
            self.stats["throttled_waits"] += 1
        self._wait(wait)

    def _note_success(self, *, is_long_poll: bool) -> None:
        """Half-life decay on HTTP 200 so a single lucky response never wipes out a sustained burst streak."""
        with self._throttle_lock:
            self._rate_limit_streak //= 2
            self._transport_streak //= 2
            if not is_long_poll:
                self._transient_streak //= 2

    def _note_transport_failure(self, *, is_semaphore_timeout: bool = False) -> None:
        """Record transport OSError/TimeoutError or semaphore saturation into bounded shared cooldown."""
        with self._throttle_lock:
            self._transport_streak += 1
            streak = self._transport_streak
            self.stats["transport_errors"] += 1
            if is_semaphore_timeout:
                self.stats["semaphore_timeouts"] += 1
        delay = self._compute_transport_cooldown(streak)
        self._set_cooldown(delay, affect_inbox=True)

    def _note_http_failure(self, status: int, retry_after: float | None, *, is_long_poll: bool) -> None:
        if status == 429:
            with self._throttle_lock:
                self._rate_limit_streak += 1
                streak = self._rate_limit_streak
                self.stats["rate_limited"] += 1
            delay = self._compute_429_delay(retry_after, streak)
            self._set_cooldown(delay, affect_inbox=True)
            return
        if status in TRANSIENT_HTTP_STATUSES and not is_long_poll:
            with self._throttle_lock:
                self._transient_streak += 1
                streak = self._transient_streak
            if streak >= 2:
                delay = self._compute_5xx_cooldown(streak)
                self._set_cooldown(delay, affect_inbox=False)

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
        with self._config_lock:
            old, known, refusals = self.config, self.stamp, self._refusals
            if old is not None and now - self.loaded <= CHECK_SECONDS:
                return old
        stamp = config_stamp()
        config = web_sync.load_config() if old is None or stamp != known else old
        with self._config_lock:
            if self.config is not None and (self._refusals != refusals or self.config is not old):
                return self.config  # Another thread put a newer one there, or auth failed, as this read went on.
            self.config, self.loaded, self.stamp = config, now, stamp
        return config

    def known(self, name, default):
        """The config's ``name`` (push_seconds, poll_seconds) as last read, ``default`` before the first read: no file is touched,
        for the loops' own threads, which no stuck check watches (WebSync.loop)."""
        with self._config_lock:
            cached = self.config
        return getattr(cached, name, default) if cached is not None else default

    def _request_once(
        self,
        method: str,
        path: str,
        body=None,
        *,
        timeout: float = TIMEOUT,
        is_long_poll: bool = False,
    ) -> dict:
        try:
            config = self.settings()
        except ValueError as exc:
            raise WebError(f"config: {exc}") from None
        if body is None:
            raw_data = None
        else:
            raw_data = fast_json.dumps_bytes(body)
            # 外边界兜底：item() 已在构造时剥过 NUL，但 /sync/ack 的 message 等载荷不走 item()。
            # JSON 把真实 NUL 编成 b"\\u0000"，PostgreSQL jsonb 拒绝它（22P05 → HTTP 500），这里再剥一次。
            # strip_nul 只在确实含真实 NUL 时重建对象；文本里原本就是六个字符 ``\u0000`` 时原样保留，
            # cleaned is body 为真，不再多做一次序列化。
            if b"\\u0000" in raw_data:
                cleaned = web_sync.strip_nul(body)
                if cleaned is not body:
                    raw_data = fast_json.dumps_bytes(cleaned)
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
        sem = self._long_poll_sem if is_long_poll else self._remote_sem
        acquire_timeout = max(0.5, float(timeout))
        if not sem.acquire(timeout=acquire_timeout):
            self._note_transport_failure(is_semaphore_timeout=True)
            raise WebError("TimeoutError")
        inflight_key = "long_poll_inflight" if is_long_poll else "inflight"
        peak_key = "peak_long_poll_inflight" if is_long_poll else "peak_inflight"
        with self._throttle_lock:
            cur = self.stats[inflight_key] + 1
            self.stats[inflight_key] = cur
            if cur > self.stats[peak_key]:
                self.stats[peak_key] = cur
        transport_err: str | None = None
        status = 0
        raw = b""
        resp_headers: dict[str, str] = {}
        try:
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
                transport_err = type(exc).__name__
        finally:
            with self._throttle_lock:
                self.stats[inflight_key] = max(0, self.stats[inflight_key] - 1)
            sem.release()
        if transport_err is not None:
            self._note_transport_failure()
            raise WebError(transport_err)
        if raw and "gzip" in str(resp_headers.get("content-encoding") or "").lower():
            try:
                raw = gzip.decompress(raw)
            except OSError:
                pass
        if status >= 300:
            retry_after = parse_retry_after(resp_headers.get("retry-after")) if status in (429, 503) else None
            if status in AUTH_RESET_STATUSES:
                with self._config_lock:
                    self.loaded, self.stamp, self._refusals = 0.0, None, self._refusals + 1  # Auth rejected: reload config/key on the next request.
            self._note_http_failure(status, retry_after, is_long_poll=is_long_poll)
            raise WebError(f"http {status}", status, retry_after=retry_after)
        self._note_success(is_long_poll=is_long_poll)
        try:
            value = fast_json.loads(raw) if raw else {}
        except ValueError:
            raise WebError("answer is not JSON", status) from None
        return value if isinstance(value, dict) else {}

    def request(self, method, path, body=None, *, timeout=TIMEOUT, retry: bool | None = None) -> dict:
        is_long_poll = self._is_long_poll(method, path)
        allow_retry = self._is_light_retryable_endpoint(method, path) if retry is None else bool(retry)
        congested_before = self.is_congested()
        max_attempts = 2 if (allow_retry and not congested_before) else 1
        last_exc: WebError | None = None
        for attempt in range(max_attempts):
            if attempt > 0 and last_exc is not None:
                if (
                    last_exc.status == 429
                    and last_exc.retry_after is not None
                    and last_exc.retry_after > LIGHT_RETRY_429_MAX_WAIT
                ):
                    with self._throttle_lock:
                        self.stats["light_retries_failed"] += 1
                    raise last_exc
                delay = self._light_retry_delay(last_exc)
                if self._wait(delay):
                    raise last_exc
            if not is_long_poll:
                self._wait_for_cooldown(max_wait=min(float(timeout) * 0.5, SHARED_COOLDOWN_MAX))
            try:
                answer = self._request_once(
                    method,
                    path,
                    body=body,
                    timeout=timeout,
                    is_long_poll=is_long_poll,
                )
            except WebError as exc:
                last_exc = exc
                if attempt + 1 < max_attempts and self._is_retryable_error(exc) and not self.in_burst():
                    continue
                if attempt > 0:
                    with self._throttle_lock:
                        self.stats["light_retries_failed"] += 1
                raise
            if attempt > 0:
                with self._throttle_lock:
                    self.stats["light_retries_ok"] += 1
            return answer
        assert last_exc is not None
        raise last_exc
