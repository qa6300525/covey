"""内嵌直连 Web Terminal 配置与协议工具 (docs/configuration.md, COVEY_TERMINAL_LISTEN): pure config parsing,
Origin/URL/CWD validation, and stdlib RFC 6455 framing/handshake helpers.

Default OFF: when ``COVEY_TERMINAL_LISTEN`` is unset or empty, nothing listens and the web page shows no entry.
No sockets, threads or PTYs are opened here; ``covey/app/web_terminal.py`` runs the gateway and PTY lifecycle.
"""
from __future__ import annotations

import base64
import dataclasses
import hashlib
import os
from pathlib import Path
import pwd
import struct
from urllib.parse import parse_qs, urlsplit

from covey.core import env as cenv
from covey.core.listen import parse_bind
from covey.core.web_sync import page_url as web_page_url

LISTEN_ENV = "COVEY_TERMINAL_LISTEN"
URL_ENV = "COVEY_TERMINAL_URL"
ORIGINS_ENV = "COVEY_TERMINAL_ORIGINS"
IDLE_MINUTES_ENV = "COVEY_TERMINAL_IDLE_MINUTES"
DETACH_MINUTES_ENV = "COVEY_TERMINAL_DETACH_MINUTES"

DEFAULT_IDLE_MINUTES = 30
DEFAULT_DETACH_MINUTES = 10
MIN_IDLE_MINUTES, MAX_IDLE_MINUTES = 1, 1440
MIN_DETACH_MINUTES, MAX_DETACH_MINUTES = 1, 120

TICKET_TTL_SECONDS = 30.0
AUTH_TIMEOUT_SECONDS = 3.0
HEARTBEAT_SECONDS = 25.0
RING_BUFFER_BYTES = 64 * 1024
MAX_SESSIONS = 4
MIN_COLS, MAX_COLS = 20, 500
MIN_ROWS, MAX_ROWS = 5, 200

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
FORBIDDEN_QUERY_KEYS = frozenset({"ticket", "token", "auth", "key", "secret", "password", "pass"})

OP_CONT = 0x0
OP_TEXT = 0x1
OP_BIN = 0x2
OP_CLOSE = 0x8
OP_PING = 0x9
OP_PONG = 0xA


@dataclasses.dataclass(frozen=True)
class TerminalConfig:
    """Resolved runtime configuration for the local Web Terminal gateway."""
    listen: str
    bind_host: str
    bind_port: int
    ws_url: str
    allowed_origins: frozenset[str]
    idle_minutes: int = DEFAULT_IDLE_MINUTES
    detach_minutes: int = DEFAULT_DETACH_MINUTES


def _clamp_int(raw: str, default: int, lo: int, hi: int) -> int:
    text = str(raw or "").strip()
    if not text:
        return default
    try:
        val = int(text)
    except ValueError:
        return default
    return max(lo, min(hi, val))


def normalize_origin(url: str) -> str:
    """Canonical ``scheme://host[:port]`` origin string, or '' when invalid."""
    text = str(url or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return ""
    try:
        parts = urlsplit(text)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    try:
        port = parts.port
    except ValueError:
        return ""
    default_port = 443 if scheme == "https" else 80
    if port is None or port == default_port:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def ws_url_ok(url: str) -> bool:
    """Whether ``url`` is an allowed browser target: ``wss://...`` or loopback ``ws://127.0.0.1|localhost|[::1]``."""
    text = str(url or "").strip()
    if not text or any(ch.isspace() for ch in text):
        return False
    try:
        parts = urlsplit(text)
    except ValueError:
        return False
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if not host or parts.query or parts.fragment:
        return False
    if scheme == "wss":
        return True
    if scheme == "ws" and host in ("127.0.0.1", "localhost", "::1"):
        return True
    return False


def parse_origins(raw: str, fallback_page_url: str = "") -> frozenset[str]:
    """Parse comma-separated allowed origins, falling back to ``web.json``'s ``page_url`` origin."""
    items: set[str] = set()
    for token in str(raw or "").split(","):
        norm = normalize_origin(token)
        if norm:
            items.add(norm)
    if not items and fallback_page_url:
        norm = normalize_origin(fallback_page_url)
        if norm:
            items.add(norm)
    return frozenset(items)


def load_config(environ=None, page_url_override: str | None = None) -> TerminalConfig | None:
    """Return ``TerminalConfig`` when ``COVEY_TERMINAL_LISTEN`` and valid ``COVEY_TERMINAL_URL`` are set, else None."""
    listen_raw = str(cenv.get(LISTEN_ENV, "", environ) or "").strip()
    if not listen_raw:
        return None
    ws_url = str(cenv.get(URL_ENV, "", environ) or "").strip()
    if not ws_url_ok(ws_url):
        return None
    try:
        bind_host, bind_port = parse_bind(listen_raw, environ)
    except ValueError:
        return None
    origins_raw = str(cenv.get(ORIGINS_ENV, "", environ) or "").strip()
    fallback_page = page_url_override if page_url_override is not None else web_page_url()
    allowed_origins = parse_origins(origins_raw, fallback_page)
    idle_minutes = _clamp_int(cenv.get(IDLE_MINUTES_ENV, "", environ), DEFAULT_IDLE_MINUTES, MIN_IDLE_MINUTES, MAX_IDLE_MINUTES)
    detach_minutes = _clamp_int(cenv.get(DETACH_MINUTES_ENV, "", environ), DEFAULT_DETACH_MINUTES, MIN_DETACH_MINUTES, MAX_DETACH_MINUTES)
    return TerminalConfig(
        listen=listen_raw,
        bind_host=bind_host,
        bind_port=bind_port,
        ws_url=ws_url,
        allowed_origins=allowed_origins,
        idle_minutes=idle_minutes,
        detach_minutes=detach_minutes,
    )


def enabled(environ=None) -> bool:
    """Whether Web Terminal is enabled (``COVEY_TERMINAL_LISTEN`` set and ``COVEY_TERMINAL_URL`` valid)."""
    return load_config(environ) is not None


def clamp_size(cols, rows) -> tuple[int, int]:
    """Clamp terminal dimensions to safe PTY bounds."""
    c = _clamp_int(str(cols if cols is not None else ""), 80, MIN_COLS, MAX_COLS)
    r = _clamp_int(str(rows if rows is not None else ""), 24, MIN_ROWS, MAX_ROWS)
    return c, r


def validate_cwd(requested: str, allowed_roots: list[Path], default_dir: Path) -> Path:
    """Validate and resolve requested working directory against allowed roots. Raises ValueError if disallowed."""
    roots: list[Path] = []
    for root in allowed_roots:
        try:
            resolved = Path(root).expanduser().resolve()
            if resolved.is_dir():
                roots.append(resolved)
        except OSError:
            continue
    if not roots:
        fallback = Path(default_dir).expanduser().resolve()
        if fallback.is_dir():
            roots.append(fallback)
    if not roots:
        raise ValueError("没有可用的终端工作目录")

    raw = str(requested or "").strip()
    if not raw:
        target = Path(default_dir).expanduser().resolve()
        if target.is_dir() and any(_is_within(target, r) for r in roots):
            return target
        return roots[0]

    if "\x00" in raw or len(raw) > 512:
        raise ValueError("工作目录路径不合法")
    try:
        target = Path(raw).expanduser().resolve()
    except OSError as exc:
        raise ValueError("无法解析工作目录路径") from exc
    if not target.is_dir():
        raise ValueError(f"工作目录不存在：{raw}")
    if not any(_is_within(target, r) for r in roots):
        raise ValueError("工作目录不在允许的工作区范围内")
    return target


def _is_within(path: Path, root: Path) -> bool:
    if path == root:
        return True
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def has_forbidden_query(target_path: str) -> bool:
    """True if the HTTP request target contains a query string with credentials/ticket (or any query key)."""
    parts = urlsplit(str(target_path or ""))
    if not parts.query:
        return False
    params = parse_qs(parts.query, keep_blank_values=True)
    if any(k.lower() in FORBIDDEN_QUERY_KEYS for k in params):
        return True
    return True  # Reject all query parameters on WS endpoint so credentials never enter access logs.


def parse_http_request(raw: bytes) -> tuple[str, str, dict[str, str]]:
    """Parse an HTTP/1.1 request head into (method, target, lowercased headers). Raises ValueError on bad input."""
    text = raw.decode("iso-8859-1", errors="replace")
    lines = text.split("\r\n")
    if not lines or not lines[0]:
        raise ValueError("empty request")
    parts = lines[0].split(" ")
    if len(parts) < 3:
        raise ValueError("malformed request line")
    method, target = parts[0].upper(), parts[1]
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            break
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        headers[k.strip().lower()] = v.strip()
    return method, target, headers


def ws_accept_key(sec_key: str) -> str:
    """Compute RFC 6455 Sec-WebSocket-Accept header value."""
    digest = hashlib.sha1((sec_key.strip() + WS_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_ws_frame(opcode: int, payload: bytes = b"", fin: bool = True) -> bytes:
    """Encode a server-to-client (unmasked) RFC 6455 WebSocket frame."""
    first = (0x80 if fin else 0x00) | (opcode & 0x0F)
    length = len(payload)
    if length < 126:
        header = struct.pack("!BB", first, length)
    elif length < 65536:
        header = struct.pack("!BBH", first, 126, length)
    else:
        header = struct.pack("!BBQ", first, 127, length)
    return header + payload


def encode_close_frame(code: int = 1000, reason: str = "") -> bytes:
    """Encode an RFC 6455 Close frame with status code and UTF-8 reason."""
    reason_bytes = reason.encode("utf-8", errors="replace")[:123]
    return encode_ws_frame(OP_CLOSE, struct.pack("!H", code) + reason_bytes)


def unmask_bytes(data: bytes, mask: bytes) -> bytes:
    """Apply 4-byte RFC 6455 XOR mask."""
    if not data:
        return b""
    out = bytearray(len(data))
    m0, m1, m2, m3 = mask[0], mask[1], mask[2], mask[3]
    for i, b in enumerate(data):
        r = i & 3
        out[i] = b ^ (m0 if r == 0 else m1 if r == 1 else m2 if r == 2 else m3)
    return bytes(out)


def default_shell() -> str:
    """Return a usable POSIX shell path on this machine."""
    pw_shell = ""
    try:
        pw_shell = pwd.getpwuid(os.getuid()).pw_shell or ""
    except (KeyError, AttributeError, OSError):
        pw_shell = ""
    for candidate in (pw_shell, "/bin/bash", "/bin/zsh", "/bin/sh"):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return "/bin/sh"
