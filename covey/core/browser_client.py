"""Where the 常驻浏览器 lives and the client of its socket (docs/browser.md): the Manager asks whether it runs, a topic's
browser tools (core/browser_mcp.py) send it their calls, a turn gets those tools (``mcp_server``).

The browser's home is ``<data home>/web-browser``: the login profile (``profile/``) and the profile's lock file
(PROFILE_LOCK, a whole-file ``flock`` held by whoever runs a Chromium on the profile), shared with an extension's one-shot
browser commands; the service's own files are in ``service/`` under it (socket, single-instance lock, log, ``state.json``,
screenshots). The protocol: one JSON request a line, answered by lines whose last carries ``"done": true``. Standard
library only.
"""
from __future__ import annotations

import contextlib
import json
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

from covey.core import paths
from covey.core.tool_limits_map import CONSULT, LEAD, PROXY, READ, limit as tool_limit

HOME = "web-browser"
PROFILE = "profile"
PROFILE_LOCK = "web-linux.lock"  # The name the extension's one-shot commands have used for it from the start.
SERVICE = "service"
SOCKET = "browser.sock"
MCP_SERVER = "bridge_browser"  # The turn's MCP server of the browser tools: mcp__bridge_browser__<tool> in Claude Code.
NO_BROWSER_LIMITS = frozenset({CONSULT, PROXY, READ, LEAD})
PING_SECONDS = 1  # A turn's start waits at most this long on a service that took the ping but has not answered.


class Unreachable(OSError):
    """No service took the request: nothing was asked of it."""


def home(data_home: Path | None = None) -> Path:
    return Path(data_home or paths.data_home()) / HOME


def service_dir(home_dir: Path) -> Path:
    return Path(home_dir) / SERVICE


@contextlib.contextmanager
def short(path: Path):
    """``path`` as a socket address: AF_UNIX takes ~108 bytes, so a longer one goes through its folder's descriptor."""
    path = Path(path)
    if len(os.fsencode(str(path))) < 100:
        yield str(path)
        return
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        yield f"/proc/self/fd/{fd}/{path.name}"
    finally:
        os.close(fd)


def connect(home_dir: Path, request: dict) -> socket.socket:
    """A connection to the service with ``request`` sent on it; Unreachable when none took it."""
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(5)
        with short(service_dir(home_dir) / SOCKET) as name:
            client.connect(name)
        client.sendall((json.dumps(request, ensure_ascii=False) + "\n").encode())
    except OSError as exc:
        client.close()
        raise Unreachable(f"{type(exc).__name__}: {exc}") from None
    return client


def call(home_dir: Path, request: dict, *, timeout: float = 60, on_line=None) -> dict:
    """``request`` to the service on ``home_dir``: its last line (``done`` dropped), the lines before it to ``on_line``.
    Unreachable when it was not asked; another OSError (a timeout) once it was; {} when the connection ended without a
    last line (the service went away on the way)."""
    client = connect(home_dir, request)
    with client, client.makefile("r", encoding="utf-8") as reader:
        client.settimeout(timeout)
        for line in reader:
            try:
                payload = json.loads(line)
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            if payload.pop("done", False):
                return payload
            if on_line is not None:
                on_line(payload)
    return {}


def origin_of(url) -> str:
    """The origin of a page at ``url`` as a browser sends it (``scheme://host[:port]``, lower case, no default port), '' when
    it is not an http(s) address."""
    try:
        parts = urlsplit(str(url or "").strip())
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}[parts.scheme]
    return f"{parts.scheme}://{host}" + (f":{port}" if port and port != default else "")


def ping(home_dir: Path, timeout: float = 3) -> dict:
    return call(home_dir, {"cmd": "ping"}, timeout=timeout)


def takes_tools(ctx) -> bool:
    """Whether a turn may carry the browser tools: a topic's turn on this machine that may change things (not a 协作 ask,
    代答, a read-only or a lead's turn)."""
    return not getattr(ctx, "device", "") and bool(getattr(ctx, "topic_id", "")) and tool_limit(ctx) not in NO_BROWSER_LIMITS


def mcp_server(ctx) -> dict | None:
    """The browser tools of a turn (``{command, args, env}`` of bin/covey_browser_mcp.py for its topic), or None: only a turn
    that ``takes_tools``, and only while the service runs. A Manager started from a release without it (deploys do not
    replace the Manager, docs/deploy.md) never starts one: its turns get no tools that could only fail. A service that answers
    slowly runs."""
    if not takes_tools(ctx):
        return None
    try:
        ping(home(), timeout=PING_SECONDS)
    except Unreachable:
        return None
    except OSError:
        pass
    return {"command": sys.executable,
            "args": ["-B", str(paths.entry_script("covey_browser_mcp.py")), "--home", str(home()), "--topic", ctx.topic_id],
            "env": {}}
