"""Requests a local relay or gateway sends on to its upstream (an extension's Claude Code relay, backends/acme,
an extension's model catalog read), and the answer it passes back.

They never follow a redirect: a token, key or body only goes to the address it was meant for, and a 3xx is an
answer like any other error status.
"""
from __future__ import annotations

import threading
import time

# urllib.request (with ssl and the mail parser behind it) is imported on the first request, not with the module:
# a task runner builds every Harness's backend, which imports this, and rarely sends one.


class _Opener:
    """An opener that never follows a redirect, built on first use; through the environment's proxy unless ``direct``."""

    def __init__(self, direct):
        self.direct = direct
        self.built = None
        self.lock = threading.Lock()

    def open(self, *args, **kwargs):
        if self.built is None:
            with self.lock:
                if self.built is None:
                    import urllib.request

                    class _NoRedirect(urllib.request.HTTPRedirectHandler):
                        def redirect_request(self, *args, **kwargs):
                            return None

                    self.built = urllib.request.build_opener(
                        *([urllib.request.ProxyHandler({})] if self.direct else []), _NoRedirect())
        return self.built.open(*args, **kwargs)


def opener(*, direct=False):
    """An opener that never follows a redirect; through the environment's proxy unless ``direct``."""
    return _Opener(direct)


def send(opener, method, url, body, headers, timeout):
    """(status, response) of one request; an error status is a response like any other. OSError when no
    answer came."""
    import urllib.error
    import urllib.request
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        response = exc
    return (response.status if hasattr(response, "status") else response.code), response


class KeepAlive:
    """HTTPS requests over kept connections, idle ones pooled by host and taken by whichever thread asks next (the web page's
    operations run in short-lived lane threads), through the environment's proxy (a CONNECT tunnel) unless the host is one it
    bypasses, so a client that asks every half second does not shake hands each time: 2026-11-25 T765, the web page's /openapi
    from the dev machine, a new connection p50 203 ms (one of ten 1405 ms), a kept one 137 ms. Never follows a redirect, as
    ``opener``. A request that fails because a kept connection was closed while idle is sent once more on a new one; the callers'
    requests are idempotent (the web page's inbox, ack and upsert)."""

    IDLE = 4  # Idle connections kept per host.
    IDLE_SECONDS = 45.0  # Discard idle connections older than this before reuse (below typical 60 s gateway/proxy timeouts).
    RETRY_WAIT = 0.25  # Brief pause before retrying a transient drop on a fresh connection.

    def __init__(self, factory=None, direct=False, clock=time.monotonic, sleep=time.sleep):
        self.lock = threading.Lock()
        self.idle = {}  # (host, port) -> [(connection, returned_at)], the newest last
        self.factory = factory  # (host, port, timeout) -> a connection; None: HTTPS, through the proxy as above (tests pass plain HTTP).
        self.direct = direct  # Never through the environment's proxy.
        self.clock = clock
        self.sleep = sleep
        self._ssl = None
        self._local = threading.local()

    @property
    def last_retry_after(self) -> str | None:
        return getattr(self._local, "retry_after", None)

    def send(self, method, url, body, headers, timeout):
        """(status, body bytes) of one request. OSError when no answer came."""
        import http.client
        import ssl
        from urllib.parse import urlsplit
        self._local.retry_after = None
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        key = (parts.hostname, parts.port or 443)
        # Stale keep-alive or mid-flight peer/proxy drops (SSLEOFError and SSLZeroReturnError inherit from OSError,
        # not ConnectionError). ConnectionRefusedError and TimeoutError are not retried here.
        dropped = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError,
                   ssl.SSLEOFError, ssl.SSLZeroReturnError,
                   http.client.BadStatusLine, http.client.CannotSendRequest,
                   http.client.IncompleteRead, http.client.ResponseNotReady)
        for attempt in (0, 1):
            # A retry always opens a fresh connection instead of pulling another possibly-stale socket from the pool.
            conn, used = self.take(key, timeout) if attempt == 0 else (self.connect(key, timeout), False)
            try:
                conn.timeout = timeout
                if conn.sock is not None:
                    conn.sock.settimeout(timeout)
                conn.request(method, path, body=body, headers=headers)
                response = conn.getresponse()
                data = response.read()
            except (OSError, http.client.HTTPException) as exc:
                self.discard(conn)
                if attempt == 0 and isinstance(exc, dropped):
                    if used:
                        self.drop_idle(key)  # The newest idle socket was already closed; older pooled ones are stale too.
                    else:
                        self.sleep(self.RETRY_WAIT)
                    continue
                raise exc if isinstance(exc, OSError) else OSError(type(exc).__name__) from exc
            if response.will_close:
                self.discard(conn)
            else:
                self.give_back(key, conn)
            response_headers = getattr(response, "headers", None)
            self._local.retry_after = response_headers.get("Retry-After") if response_headers is not None else None
            return response.status, data
        raise OSError("no answer")  # Not reached: the second attempt returns or raises.

    def take(self, key, timeout):
        """(an idle connection to ``key`` or a new one, whether it has carried a request already)."""
        now, picked, stale = self.clock(), None, []
        with self.lock:
            pool = self.idle.get(key)
            while pool:
                conn, returned = pool.pop()
                if now - returned < self.IDLE_SECONDS:
                    picked = conn
                    break
                stale.append(conn)
            if pool is not None and not pool:
                self.idle.pop(key, None)
        for each in stale:
            self.discard(each)
        if picked is not None:
            return picked, True
        return self.connect(key, timeout), False

    def give_back(self, key, conn):
        now = self.clock()
        with self.lock:
            pool = self.idle.setdefault(key, [])
            pool.append((conn, now))
            extra = pool[:-self.IDLE] if len(pool) > self.IDLE else []
            del pool[:len(extra)]
        for each, _ in extra:
            self.discard(each)

    def drop_idle(self, key):
        with self.lock:
            stale = self.idle.pop(key, [])
        for conn, _ in stale:
            self.discard(conn)

    def connect(self, key, timeout):
        import http.client
        import ssl
        import urllib.request
        host, port = key
        if self.factory is not None:
            return self.factory(host, port, timeout)
        with self.lock:
            if self._ssl is None:
                self._ssl = ssl.create_default_context()
            context = self._ssl
        proxy = None if self.direct else urllib.request.getproxies().get("https")
        if proxy and not urllib.request.proxy_bypass(host):
            from urllib.parse import unquote, urlsplit
            p = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
            conn = http.client.HTTPSConnection(p.hostname, p.port or 80, timeout=timeout, context=context)
            tunnel = {}
            if p.username:
                import base64
                pair = f"{unquote(p.username)}:{unquote(p.password or '')}".encode()
                tunnel["Proxy-Authorization"] = "Basic " + base64.b64encode(pair).decode()
            conn.set_tunnel(host, port, headers=tunnel)
            return conn
        return http.client.HTTPSConnection(host, port, timeout=timeout, context=context)

    @staticmethod
    def discard(conn):
        try:
            conn.close()
        except OSError:
            pass

    def close(self):
        """Every idle connection closed."""
        with self.lock:
            pools, self.idle = self.idle, {}
        for pool in pools.values():
            for conn, _ in pool:
                self.discard(conn)


def copy_headers(handler, response, drop):
    """``response``'s headers in their order, but those whose lower-case name is in ``drop``, sent on ``handler``."""
    for key, value in response.headers.items():
        if key.lower() not in drop:
            handler.send_header(key, value)


def pipe(handler, response, *, held=b"", transform=None):
    """``held``, then the rest of ``response`` as it arrives, written to ``handler`` and flushed piece by piece.
    With ``transform`` (``feed(chunk)``, ``close()``), what it makes of each piece and, last, its ``close()``."""
    if held:
        handler.wfile.write(held)
        handler.wfile.flush()
    while True:
        chunk = response.read1(65536)
        if not chunk:
            break
        out = transform.feed(chunk) if transform else chunk
        if out:
            handler.wfile.write(out)
            handler.wfile.flush()
    if transform:
        handler.wfile.write(transform.close())
        handler.wfile.flush()
