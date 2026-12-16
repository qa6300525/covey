#!/usr/bin/env python3
"""Cross-platform single-file remote execution agent (macOS / Linux / Windows).

Zero external dependencies (Python 3.9+ stdlib only). Symmetrically serves both
a macOS execution host (when Linux/rubrics runs the primary Covey Bridge) and a
Linux/Windows execution host (when macOS runs the primary Covey Bridge).

Usage:
    python3 scripts/remote_exec_agent.py --config /path/to/web.json --node mac --roots-file /path/to/roots.json
    python3 scripts/remote_exec_agent.py --config /path/to/web.json --node rubrics --root repo=/home/user/repos/covey

Connects outbound via HTTP/HTTPS Keep-Alive to the relay (`/sync/exec/*`),
dispatches read-only tools onto a 4-worker concurrent pool, and serializes
write/exec tools with per-root mutex locks to eliminate head-of-line blocking.
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import dataclasses
import difflib
import fnmatch
import hashlib
import http.client
import json
import os
import platform
import re
import select
import shutil
import signal
import socket
import ssl
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

AGENT_VERSION = "0.4.0"
DEFAULT_POLL_WAIT_MS = 25000
HEARTBEAT_INTERVAL = 20.0
DEFAULT_READ_WORKERS = 4
MAX_READ_WORKERS = 16
MAX_WRITE_WORKERS = 8
MAX_TEXT_OUTPUT = 180_000  # Keep full JSON comfortably below relay 1 MiB limit.
MAX_READ_LINES = 800
MAX_LIST_ENTRIES = 500
MAX_GREP_MATCHES = 200
MAX_PULL_CHUNK = 384 * 1024  # 384 KiB raw -> ~512 KiB base64.
MAX_PUSH_TOTAL_BYTES = 20 * 1024 * 1024  # 20 MiB cap for remote-open temporary cache sync.
MAX_OPEN_CACHE_ENTRIES = 100
OPEN_CACHE_TTL_SEC = 24 * 3600
DEFAULT_EXEC_TIMEOUT = 60
MAX_EXEC_TIMEOUT = 600

READ_ONLY_TOOLS = frozenset({"win_info", "win_list", "win_read", "win_grep", "win_pull_file"})
WRITE_TOOLS = frozenset({"win_write", "win_edit", "win_exec", "win_open", "win_push_file"})

DEFAULT_IGNORE_DIRS = frozenset({
    ".git", ".svn", ".hg", ".vs", ".idea", ".gradle", ".cxx",
    "Library", "Temp", "Obj", "Logs", "Build", "Builds", "UserSettings",
    "MemoryCaptures", "Recordings", "node_modules", "__pycache__",
    ".venv", "venv", "bin", "obj", "target", "dist",
})

SENSITIVE_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".kube", "keychains"})
SENSITIVE_BASENAMES = frozenset({
    "web-openapi.key", "auth.json", "credentials.json", "secrets.json",
    "token.json", "key.json", ".netrc", ".npmrc", ".pypirc",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
})
SENSITIVE_PREFIXES = (".env",)
SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx"})
DANGEROUS_OPEN_SUFFIXES = frozenset({
    ".app", ".command", ".pkg", ".dmg", ".workflow", ".scpt", ".applescript", ".terminal",
    ".sh", ".zsh", ".bash", ".bat", ".cmd", ".exe", ".msi", ".ps1", ".vbs",
})
_CACHE_KEY_RE = re.compile(r"^[0-9a-f]{16,64}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

_ALIAS_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_POSIX_SHELLS = ("zsh", "bash", "sh")


@dataclasses.dataclass(frozen=True)
class RootEntry:
    """One allowed execution root with an optional human/model alias."""

    alias: str
    path: Path
    note: str = ""


def _unique_alias(preferred: str, used: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_.-]+", "-", preferred.strip()).strip("-.") or "root"
    if base not in used:
        return base
    idx = 2
    while f"{base}-{idx}" in used:
        idx += 1
    return f"{base}-{idx}"


def _parse_root_spec(raw: str) -> tuple[str, str]:
    text = raw.strip()
    if "=" in text:
        left, right = text.split("=", 1)
        if left.strip() and right.strip() and _ALIAS_NAME_RE.match(left.strip()):
            return left.strip(), right.strip()
    return "", text


def load_roots_config(
    roots_file: str | None = None,
    cli_roots: list[str] | None = None,
) -> tuple[list[RootEntry], str]:
    """Load allowed root entries and default alias from ``--roots-file`` and ``--root`` flags."""
    raw_items: list[tuple[str, str, str]] = []
    default_hint = ""

    if roots_file:
        cfg_path = Path(roots_file).expanduser()
        data = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
        if isinstance(data, list):
            for item in data:
                if isinstance(item, str) and item.strip():
                    alias, p = _parse_root_spec(item)
                    raw_items.append((alias, p, ""))
                elif isinstance(item, dict):
                    p = str(item.get("path") or "").strip()
                    if not p:
                        continue
                    raw_items.append((
                        str(item.get("alias") or item.get("name") or "").strip(),
                        p,
                        str(item.get("note") or item.get("description") or "").strip(),
                    ))
        elif isinstance(data, dict):
            default_hint = str(data.get("default") or data.get("default_root") or "").strip()
            if "roots" in data:
                roots_node = data["roots"]
                if isinstance(roots_node, list):
                    for item in roots_node:
                        if isinstance(item, str) and item.strip():
                            alias, p = _parse_root_spec(item)
                            raw_items.append((alias, p, ""))
                        elif isinstance(item, dict):
                            p = str(item.get("path") or "").strip()
                            if not p:
                                continue
                            raw_items.append((
                                str(item.get("alias") or item.get("name") or "").strip(),
                                p,
                                str(item.get("note") or item.get("description") or "").strip(),
                            ))
                elif isinstance(roots_node, dict):
                    for alias, val in roots_node.items():
                        if isinstance(val, str) and val.strip():
                            raw_items.append((str(alias).strip(), val.strip(), ""))
                        elif isinstance(val, dict) and str(val.get("path") or "").strip():
                            raw_items.append((
                                str(alias).strip(),
                                str(val["path"]).strip(),
                                str(val.get("note") or val.get("description") or "").strip(),
                            ))
                else:
                    raise ValueError("roots-file 的 roots 字段必须是列表或对象")
            else:
                for alias, val in data.items():
                    if alias in ("default", "default_root", "version"):
                        continue
                    if isinstance(val, str) and val.strip():
                        raw_items.append((str(alias).strip(), val.strip(), ""))
                    elif isinstance(val, dict) and str(val.get("path") or "").strip():
                        raw_items.append((
                            str(alias).strip(),
                            str(val["path"]).strip(),
                            str(val.get("note") or val.get("description") or "").strip(),
                        ))
        else:
            raise ValueError("roots-file 顶层必须是 JSON 对象或数组")

    for spec in cli_roots or []:
        if not spec or not spec.strip():
            continue
        alias, p = _parse_root_spec(spec)
        raw_items.append((alias, p, ""))

    if not raw_items:
        cwd = Path.cwd().resolve()
        return [RootEntry(alias=_unique_alias(cwd.name or "default", set()), path=cwd)], ""

    entries: list[RootEntry] = []
    by_norm: dict[str, int] = {}
    used_aliases: set[str] = set()

    for raw_alias, raw_path, note in raw_items:
        resolved = Path(raw_path).expanduser().resolve(strict=False)
        norm = os.path.normcase(str(resolved))
        if norm in by_norm:
            idx = by_norm[norm]
            existing = entries[idx]
            if raw_alias and raw_alias != existing.alias and raw_alias not in used_aliases:
                used_aliases.discard(existing.alias)
                used_aliases.add(raw_alias)
                entries[idx] = RootEntry(alias=raw_alias, path=existing.path, note=note or existing.note)
            elif note and not existing.note:
                entries[idx] = RootEntry(alias=existing.alias, path=existing.path, note=note)
            continue
        if raw_alias and not _ALIAS_NAME_RE.match(raw_alias):
            raise ValueError(f"非法的根目录别名：{raw_alias!r}")
        if raw_alias and raw_alias in used_aliases:
            raise ValueError(f"根目录别名重复：{raw_alias!r}")
        alias = raw_alias or _unique_alias(resolved.name or "root", used_aliases)
        used_aliases.add(alias)
        by_norm[norm] = len(entries)
        entries.append(RootEntry(alias=alias, path=resolved, note=note))

    return entries, default_hint


def build_exec_env(base_env: dict[str, str] | None = None, *, system_name: str | None = None) -> dict[str, str]:
    """Build subprocess environment with cross-platform PATH enrichment (macOS Homebrew / POSIX ~/.local/bin)."""
    env = dict(os.environ if base_env is None else base_env)
    env.setdefault("PYTHONIOENCODING", "utf-8")
    sys_name = system_name or platform.system()
    if sys_name == "Windows":
        return env

    home = Path(env.get("HOME") or Path.home())
    if sys_name == "Darwin":
        prefix_dirs = [
            "/opt/homebrew/bin",
            "/opt/homebrew/sbin",
            "/usr/local/bin",
            str(home / ".local" / "bin"),
        ]
    else:
        prefix_dirs = [
            str(home / ".local" / "bin"),
            "/usr/local/bin",
        ]
    existing = [p for p in env.get("PATH", "").split(os.pathsep) if p]
    merged: list[str] = []
    seen: set[str] = set()
    for part in [*prefix_dirs, *existing]:
        if part not in seen:
            seen.add(part)
            merged.append(part)
    env["PATH"] = os.pathsep.join(merged)
    return env


def load_relay_settings(
    config_path: str | None,
    relay_url: str | None,
    key_file: str | None,
    node_override: str | None,
) -> tuple[str, str, str]:
    """Return (base_url_for_node, bearer_key, node_name). Never logs the key."""
    base_url = (relay_url or "").strip().rstrip("/")
    kf = (key_file or "").strip()
    if config_path:
        cfg_p = Path(config_path).expanduser()
        data = json.loads(cfg_p.read_text(encoding="utf-8-sig"))
        if not base_url:
            base_url = str(data.get("base_url") or "").strip().rstrip("/")
        if not kf:
            raw_kf = str(data.get("key_file") or "").strip()
            if raw_kf:
                kf_path = Path(raw_kf).expanduser()
                if not kf_path.is_absolute():
                    kf_path = cfg_p.parent / kf_path
                kf = str(kf_path)
    if not base_url:
        raise ValueError("缺少 relay 地址：请传 --config <web.json> 或 --relay-url")
    if not kf:
        raise ValueError("缺少密钥文件：请传 --config <web.json> 或 --key-file")
    key = Path(kf).expanduser().read_text(encoding="utf-8-sig").strip()
    if not key:
        raise ValueError(f"密钥文件为空：{kf}")

    m = re.search(r"/node/([a-z0-9][a-z0-9_-]{0,31})$", base_url, re.I)
    if m:
        node = (node_override or m.group(1)).strip().lower()
        if node != m.group(1).lower():
            base_url = base_url[: m.start()] + f"/node/{node}"
    else:
        node = (node_override or socket.gethostname()).strip().lower()
        node = re.sub(r"[^a-z0-9_-]+", "-", node).strip("-")[:32] or "remote-node"
        base_url = f"{base_url}/node/{node}"
    return base_url, key, node


_SSL_CONTEXT = ssl.create_default_context()


def _is_conn_stale(conn: http.client.HTTPConnection) -> bool:
    sock = conn.sock
    if sock is None:
        return True
    try:
        pending = getattr(sock, "pending", None)
        if callable(pending) and pending() > 0:
            return True
        readable, _, errored = select.select([sock], [], [sock], 0.0)
        return bool(readable or errored)
    except Exception:
        return True


def _resolve_http_proxy(url: str) -> tuple[str, str, int] | None:
    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    host = parsed.hostname or ""
    if urllib.request.proxy_bypass(host):
        return None
    proxies = urllib.request.getproxies()
    raw = proxies.get(scheme) or proxies.get("all")
    if not raw:
        return None
    p = urllib.parse.urlsplit(raw if "://" in raw else f"http://{raw}")
    if p.scheme.lower() not in ("http", "https") or not p.hostname:
        return None
    port = p.port or (443 if p.scheme.lower() == "https" else 80)
    return p.scheme.lower(), p.hostname, port


class KeepAlivePool:
    """Zero-dependency thread-safe HTTP/HTTPS Keep-Alive connection pool (stdlib only)."""

    def __init__(self, *, idle_ttl: float = 45.0, max_idle_per_key: int = 8) -> None:
        self.idle_ttl = idle_ttl
        self.max_idle_per_key = max_idle_per_key
        self._lock = threading.Lock()
        self._idle: dict[tuple[Any, ...], list[tuple[http.client.HTTPConnection, float]]] = {}

    def _checkout(
        self,
        key: tuple[Any, ...],
        factory: Any,
        timeout: float,
    ) -> tuple[http.client.HTTPConnection, bool]:
        now = time.monotonic()
        while True:
            with self._lock:
                bucket = self._idle.get(key)
                item = bucket.pop() if bucket else None
            if item is None:
                conn = factory(timeout)
                return conn, False
            conn, last_used = item
            if (now - last_used) > self.idle_ttl or _is_conn_stale(conn):
                self._safe_close(conn)
                continue
            conn.timeout = timeout
            if conn.sock is not None:
                try:
                    conn.sock.settimeout(timeout)
                except OSError:
                    self._safe_close(conn)
                    continue
            return conn, True

    def _checkin(self, key: tuple[Any, ...], conn: http.client.HTTPConnection) -> None:
        if conn.sock is None:
            self._safe_close(conn)
            return
        with self._lock:
            bucket = self._idle.setdefault(key, [])
            if len(bucket) >= self.max_idle_per_key:
                self._safe_close(conn)
                return
            bucket.append((conn, time.monotonic()))

    @staticmethod
    def _safe_close(conn: http.client.HTTPConnection) -> None:
        try:
            conn.close()
        except Exception:
            pass

    def close_all(self) -> None:
        with self._lock:
            buckets = list(self._idle.values())
            self._idle.clear()
        for bucket in buckets:
            for conn, _ in bucket:
                self._safe_close(conn)

    def request_json(
        self,
        method: str,
        url: str,
        key: str,
        body: dict[str, Any] | None = None,
        timeout: float = 35.0,
        retries: int = 1,
    ) -> dict[str, Any]:
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        if scheme not in ("http", "https") or not host:
            raise ValueError(f"不支持的 URL: {url}")
        port = parsed.port or (443 if scheme == "https" else 80)
        proxy = _resolve_http_proxy(url)
        if proxy is None and (
            urllib.request.getproxies().get(scheme) or urllib.request.getproxies().get("all")
        ) and not urllib.request.proxy_bypass(host):
            return _urllib_json(method, url, key, body, timeout)

        data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "Connection": "keep-alive",
        }
        if data is not None:
            headers["Content-Type"] = "application/json"

        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        req_target = url if (proxy is not None and scheme == "http") else path
        pool_key = (scheme, host, port, proxy)

        def make_conn(t: float) -> http.client.HTTPConnection:
            if proxy is not None:
                p_scheme, p_host, p_port = proxy
                if scheme == "https":
                    c: http.client.HTTPConnection = http.client.HTTPSConnection(
                        p_host, p_port, timeout=t, context=_SSL_CONTEXT
                    )
                    c.set_tunnel(host, port)
                    return c
                if p_scheme == "https":
                    return http.client.HTTPSConnection(p_host, p_port, timeout=t, context=_SSL_CONTEXT)
                return http.client.HTTPConnection(p_host, p_port, timeout=t)
            if scheme == "https":
                return http.client.HTTPSConnection(host, port, timeout=t, context=_SSL_CONTEXT)
            return http.client.HTTPConnection(host, port, timeout=t)

        last_err: Exception | None = None
        stale_retries = 1
        attempt = 0
        while True:
            conn, reused = self._checkout(pool_key, make_conn, timeout)
            try:
                if not reused:
                    conn.connect()
                    if conn.sock is not None:
                        try:
                            conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                        except OSError:
                            pass
                conn.request(method, req_target, body=data, headers=headers)
                resp = conn.getresponse()
                raw = resp.read()
                status = resp.status
                can_reuse = (not resp.will_close) and (conn.sock is not None)
                if can_reuse:
                    self._checkin(pool_key, conn)
                else:
                    self._safe_close(conn)

                if 200 <= status < 300:
                    return json.loads(raw.decode("utf-8") or "{}")
                detail = raw.decode("utf-8", errors="replace")[:400]
                if status >= 500 and attempt < retries:
                    attempt += 1
                    time.sleep(0.5 * attempt)
                    continue
                raise RuntimeError(f"HTTP {status}: {detail}") from None
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                self._safe_close(conn)
                last_err = exc
                if reused and stale_retries > 0:
                    stale_retries -= 1
                    continue
                if attempt < retries:
                    attempt += 1
                    time.sleep(0.5 * attempt)
                    continue
                raise RuntimeError(f"网络错误: {exc}") from None
            except (http.client.HTTPException, TimeoutError, OSError) as exc:
                self._safe_close(conn)
                last_err = exc
                if attempt < retries:
                    attempt += 1
                    time.sleep(0.5 * attempt)
                    continue
                raise RuntimeError(f"网络错误: {exc}") from None
            except RuntimeError:
                raise
            except Exception as exc:
                self._safe_close(conn)
                raise RuntimeError(f"网络错误: {exc}") from None
        raise RuntimeError(f"网络错误: {last_err}")


def _urllib_json(
    method: str,
    url: str,
    key: str,
    body: dict[str, Any] | None = None,
    timeout: float = 35.0,
) -> dict[str, Any]:
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read().decode("utf-8", errors="replace")[:400]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {exc.code}: {detail}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"网络错误: {exc.reason}") from None


_DEFAULT_POOL = KeepAlivePool()


def http_json(
    method: str,
    url: str,
    key: str,
    body: dict[str, Any] | None = None,
    timeout: float = 35.0,
    retries: int = 1,
    pool: KeepAlivePool | None = None,
) -> dict[str, Any]:
    return (pool or _DEFAULT_POOL).request_json(
        method, url, key, body=body, timeout=timeout, retries=retries
    )


def truncate_text(text: str, limit: int = MAX_TEXT_OUTPUT) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.65)
    tail = limit - head - 80
    omitted = len(text) - head - max(tail, 0)
    cut = f"{text[:head]}\n\n... [已省略 {omitted} 字符以适配中转体积上限] ...\n\n{text[-tail:] if tail > 0 else ''}"
    return cut, True


def is_sensitive_path(path: Path) -> bool:
    name = path.name.lower()
    if name in SENSITIVE_BASENAMES:
        return True
    if any(name == p or name.startswith(p + ".") for p in SENSITIVE_PREFIXES):
        return True
    if path.suffix.lower() in SENSITIVE_SUFFIXES:
        return True
    parts_lower = {p.lower() for p in path.parts}
    if parts_lower & SENSITIVE_DIRS:
        return True
    norm = str(path).replace("\\", "/").lower()
    if "/covey-data/secrets/" in norm or norm.endswith("/covey-data/secrets"):
        return True
    return False


def _sanitize_cache_filename(raw: str) -> str:
    base = Path(str(raw or "").replace("\\", "/")).name.strip()
    if not base or base in (".", "..") or "\0" in base:
        raise ValueError("非法的缓存文件名")
    if is_sensitive_path(Path(base)):
        raise PermissionError(f"拒绝缓存或打开敏感文件名：{base}")
    cleaned = re.sub(r"[\x00-\x1f/\\<>:\"|?*]+", "_", base).strip(" .")
    if not cleaned or cleaned in (".", ".."):
        raise ValueError("非法的缓存文件名")
    if len(cleaned) > 180:
        stem, dot, ext = cleaned.rpartition(".")
        if dot and len(ext) <= 16:
            cleaned = stem[: 180 - len(ext) - 1] + "." + ext
        else:
            cleaned = cleaned[:180]
    if is_sensitive_path(Path(cleaned)):
        raise PermissionError(f"拒绝缓存或打开敏感文件名：{cleaned}")
    return cleaned


class WorkspaceExecutor:
    """Executes tool calls inside allowed roots with alias mapping and per-root write locks."""

    def __init__(
        self,
        roots: list[str] | list[RootEntry],
        *,
        default_root: str = "",
        allow_outside: bool = False,
        allow_sensitive: bool = False,
        read_workers: int = DEFAULT_READ_WORKERS,
        open_cache_dir: str | Path | None = None,
    ) -> None:
        if roots and isinstance(roots[0], RootEntry):
            entries = list(roots)  # type: ignore[arg-type]
        else:
            entries, _ = load_roots_config(cli_roots=[str(r) for r in roots])
        self.root_entries: list[RootEntry] = entries
        self.roots: list[Path] = [e.path for e in entries]
        self.root_aliases: dict[str, Path] = {e.alias: e.path for e in entries}
        self.default_root: Path = self._select_default_root(default_root)
        self.allow_outside = allow_outside
        self.allow_sensitive = allow_sensitive
        self.read_workers = max(1, min(int(read_workers), MAX_READ_WORKERS))
        cache_base = Path(open_cache_dir).expanduser() if open_cache_dir else (Path(tempfile.gettempdir()) / "covey-remote-open")
        self.open_cache_dir: Path = cache_base.resolve(strict=False)
        self._locks_guard = threading.Lock()
        self._root_locks: dict[str, threading.Lock] = {
            os.path.normcase(str(r)): threading.Lock() for r in self.roots
        }
        self._outside_lock = threading.Lock()

    def _select_default_root(self, hint: str) -> Path:
        if hint:
            if hint in self.root_aliases:
                return self.root_aliases[hint]
            resolved = Path(hint).expanduser().resolve(strict=False)
            norm = os.path.normcase(str(resolved))
            for root in self.roots:
                if os.path.normcase(str(root)) == norm:
                    return root
        return self.roots[0]

    def _expand_alias(self, text: str) -> Path | None:
        if text.startswith("@"):
            body = text[1:]
            head, sep, tail = re.split(r"([/\\])", body, maxsplit=1) if re.search(r"[/\\]", body) else (body, "", "")
            if head in self.root_aliases:
                base = self.root_aliases[head]
                if not tail:
                    return base
                rel = tail.replace("\\", os.sep) if os.sep == "/" else tail.replace("/", os.sep)
                return base / rel.lstrip("/\\")
        if ":" in text:
            head, tail = text.split(":", 1)
            # Never confuse Windows drive letters like C:\foo with aliases.
            if len(head) > 1 and head in self.root_aliases:
                base = self.root_aliases[head]
                rel = tail.lstrip("/\\")
                if not rel:
                    return base
                rel = rel.replace("\\", os.sep) if os.sep == "/" else rel.replace("/", os.sep)
                return base / rel
        return None

    def resolve_path(self, raw: str | None, *, must_exist: bool = False) -> Path:
        text = (raw or "").strip()
        if not text or text == ".":
            candidate = self.default_root
        else:
            aliased = self._expand_alias(text)
            if aliased is not None:
                candidate = aliased
            else:
                cleaned = text.replace("\\", os.sep) if os.sep == "/" else text.replace("/", os.sep)
                p = Path(cleaned).expanduser()
                candidate = p if p.is_absolute() else (self.default_root / p)
        try:
            resolved = candidate.resolve(strict=False)
        except OSError:
            resolved = Path(os.path.abspath(str(candidate)))

        if not self.allow_outside:
            norm_res = os.path.normcase(str(resolved))
            ok = any(
                norm_res == os.path.normcase(str(root))
                or norm_res.startswith(os.path.normcase(str(root)).rstrip(os.sep) + os.sep)
                for root in self.roots
            )
            if not ok:
                allowed_str = ", ".join(f"{e.alias}={e.path}" for e in self.root_entries)
                raise ValueError(f"路径越界拒绝访问：{resolved}（允许目录：{allowed_str}）")
        if must_exist and not resolved.exists():
            raise FileNotFoundError(f"路径不存在：{resolved}")
        return resolved

    def root_lock_key(self, tool: str, args: dict[str, Any]) -> str:
        """Return the normalized root key whose write lock serializes ``tool``."""
        if tool == "win_push_file":
            ck = str(args.get("cache_key") or "").strip().lower()
            return f"__open_cache__:{ck or 'default'}"
        raw_target = args.get("cwd") if tool == "win_exec" else args.get("path")
        try:
            target = self.resolve_path(raw_target, must_exist=False)
        except Exception:
            return os.path.normcase(str(self.default_root))
        norm_target = os.path.normcase(str(target))
        matched = ""
        for root in self.roots:
            norm_root = os.path.normcase(str(root))
            prefix = norm_root.rstrip(os.sep) + os.sep
            if norm_target == norm_root or norm_target.startswith(prefix):
                if len(norm_root) > len(matched):
                    matched = norm_root
        return matched or "__outside__"

    def _lock_for_key(self, key: str) -> threading.Lock:
        if key == "__outside__":
            return self._outside_lock
        with self._locks_guard:
            lock = self._root_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._root_locks[key] = lock
            return lock

    def execute_locked(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        """Run read-only tools concurrently without blocking; serialize write/exec tools per root."""
        clean_args = args or {}
        if tool in WRITE_TOOLS:
            lock = self._lock_for_key(self.root_lock_key(tool, clean_args))
            with lock:
                return self.dispatch(tool, clean_args)
        return self.dispatch(tool, clean_args)

    def _check_sensitive(self, path: Path) -> None:
        if not self.allow_sensitive and is_sensitive_path(path):
            raise PermissionError(f"拒绝访问敏感文件：{path.name}")

    def _read_text_auto(self, path: Path) -> tuple[str, str]:
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "utf-8", "gb18030", "latin-1"):
            try:
                return raw.decode(enc), enc
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), "utf-8(replace)"

    def detect_tools(self) -> dict[str, str | None]:
        env = build_exec_env()
        search_path = env.get("PATH")
        candidates = {
            "adb": ["adb"],
            "pico-cli": ["pico-cli"],
            "git": ["git"],
            "python": ["python3", "python"],
            "dotnet": ["dotnet"],
            "node": ["node"],
            "zsh": ["zsh"],
            "bash": ["bash"],
            "brew": ["brew"],
            "powershell": ["pwsh", "powershell"],
            "gradle": ["gradle"],
        }
        found: dict[str, str | None] = {}
        for label, names in candidates.items():
            hit = None
            for n in names:
                hit = shutil.which(n, path=search_path)
                if hit:
                    break
            found[label] = hit
        unity = shutil.which("Unity", path=search_path) or shutil.which("Unity.exe", path=search_path)
        if not unity and platform.system() == "Windows":
            hub_dir = Path(r"C:\Program Files\Unity\Hub\Editor")
            if hub_dir.is_dir():
                versions = sorted(hub_dir.iterdir(), reverse=True)
                for v in versions:
                    exe = v / "Editor" / "Unity.exe"
                    if exe.is_file():
                        unity = str(exe)
                        break
        found["unity"] = unity
        return found

    def dispatch(self, tool: str, args: dict[str, Any]) -> dict[str, Any]:
        handlers = {
            "win_info": self.tool_info,
            "win_list": self.tool_list,
            "win_read": self.tool_read,
            "win_write": self.tool_write,
            "win_edit": self.tool_edit,
            "win_grep": self.tool_grep,
            "win_exec": self.tool_exec,
            "win_pull_file": self.tool_pull_file,
            "win_open": self.tool_open,
            "win_push_file": self.tool_push_file,
        }
        fn = handlers.get(tool)
        if fn is None:
            raise ValueError(f"不支持的远端工具：{tool}")
        return fn(args or {})

    def tool_info(self, args: dict[str, Any]) -> dict[str, Any]:
        default_norm = os.path.normcase(str(self.default_root))
        info: dict[str, Any] = {
            "agent_version": AGENT_VERSION,
            "os": platform.system(),
            "os_release": platform.release(),
            "machine": platform.machine(),
            "hostname": socket.gethostname(),
            "python": platform.python_version(),
            "default_root": str(self.default_root),
            "roots": [str(r) for r in self.roots],
            "root_aliases": {alias: str(path) for alias, path in self.root_aliases.items()},
            "root_entries": [
                {
                    "alias": e.alias,
                    "path": str(e.path),
                    "default": os.path.normcase(str(e.path)) == default_norm,
                    **({"note": e.note} if e.note else {}),
                }
                for e in self.root_entries
            ],
            "concurrency": {
                "read_workers": self.read_workers,
                "write_lock_granularity": "root",
            },
            "capabilities": ["win_open", "win_push_file"],
            "tools": self.detect_tools(),
        }
        if args.get("check_adb"):
            adb_bin = info["tools"].get("adb")
            if adb_bin:
                try:
                    p = subprocess.run(
                        [adb_bin, "devices", "-l"],
                        capture_output=True,
                        text=True,
                        timeout=10,
                    )
                    info["adb_devices"] = (p.stdout or p.stderr or "").strip()
                except Exception as exc:
                    info["adb_devices"] = f"adb 检测失败: {exc}"
            else:
                info["adb_devices"] = "未检测到 adb"
        return info

    def tool_list(self, args: dict[str, Any]) -> dict[str, Any]:
        base = self.resolve_path(args.get("path"), must_exist=True)
        if not base.is_dir():
            raise ValueError(f"不是目录：{base}")
        recursive = bool(args.get("recursive", False))
        max_depth = max(1, min(int(args.get("max_depth", 3)), 8))
        max_entries = max(1, min(int(args.get("max_entries", 200)), MAX_LIST_ENTRIES))
        include_ignored = bool(args.get("include_ignored", False))
        glob_pat = str(args.get("glob") or "").strip()

        entries: list[dict[str, Any]] = []
        truncated = False
        skipped_dirs: list[str] = []

        def walk(curr: Path, depth: int) -> None:
            nonlocal truncated
            if len(entries) >= max_entries:
                truncated = True
                return
            try:
                children = sorted(curr.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return
            for child in children:
                if len(entries) >= max_entries:
                    truncated = True
                    return
                is_dir = child.is_dir()
                if is_dir and not include_ignored and child.name in DEFAULT_IGNORE_DIRS:
                    if depth == 0:
                        skipped_dirs.append(child.name)
                    continue
                rel = str(child.relative_to(base)).replace("\\", "/")
                if not glob_pat or fnmatch.fnmatch(child.name, glob_pat) or (is_dir and recursive):
                    if not glob_pat or not is_dir or fnmatch.fnmatch(child.name, glob_pat):
                        size = None
                        if not is_dir:
                            try:
                                size = child.stat().st_size
                            except OSError:
                                pass
                        entries.append({
                            "path": rel,
                            "type": "dir" if is_dir else "file",
                            **({"size": size} if size is not None else {}),
                        })
                if is_dir and recursive and depth + 1 < max_depth:
                    walk(child, depth + 1)

        walk(base, 0)
        return {
            "root": str(base),
            "count": len(entries),
            "truncated": truncated,
            "skipped_dirs": skipped_dirs,
            "entries": entries,
        }

    def tool_read(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve_path(args.get("path"), must_exist=True)
        if not path.is_file():
            raise ValueError(f"不是文件：{path}")
        self._check_sensitive(path)
        text, enc = self._read_text_auto(path)
        lines = text.splitlines()
        total = len(lines)
        start = max(1, int(args.get("start_line", 1)))
        end_req = args.get("end_line")
        end = total if end_req is None else min(total, max(start, int(end_req)))
        if end - start + 1 > MAX_READ_LINES:
            end = start + MAX_READ_LINES - 1
        numbered = [f"{i}: {lines[i - 1]}" for i in range(start, end + 1)]
        content, cut = truncate_text("\n".join(numbered), MAX_TEXT_OUTPUT)
        return {
            "path": str(path),
            "encoding": enc,
            "total_lines": total,
            "start_line": start,
            "end_line": end,
            "truncated": cut or end < total,
            "content": content,
        }

    def tool_write(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve_path(args.get("path"), must_exist=False)
        self._check_sensitive(path)
        content = args.get("content")
        if not isinstance(content, str):
            raise ValueError("content 必须是字符串")
        overwrite = bool(args.get("overwrite", True))
        if path.exists() and not overwrite:
            raise FileExistsError(f"文件已存在且 overwrite=false：{path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".remexec-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(content)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise
        return {
            "path": str(path),
            "bytes": len(content.encode("utf-8")),
            "lines": len(content.splitlines()),
        }

    def tool_edit(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve_path(args.get("path"), must_exist=True)
        if not path.is_file():
            raise ValueError(f"不是文件：{path}")
        self._check_sensitive(path)
        target = args.get("target")
        replacement = args.get("replacement")
        if not isinstance(target, str) or not target:
            raise ValueError("target 必须是非空字符串")
        if not isinstance(replacement, str):
            raise ValueError("replacement 必须是字符串")
        replace_all = bool(args.get("replace_all", False))

        old_text, _ = self._read_text_auto(path)
        count = old_text.count(target)
        if count == 0:
            raise ValueError(f"未在文件中找到完全匹配的 target：{path}")
        if count > 1 and not replace_all:
            raise ValueError(f"target 在文件中匹配到 {count} 处，请提供更长上下文或设 replace_all=true")

        new_text = old_text.replace(target, replacement) if replace_all else old_text.replace(target, replacement, 1)
        fd, tmp_name = tempfile.mkstemp(prefix=".remexec-", dir=str(path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                f.write(new_text)
            os.replace(tmp_name, path)
        except Exception:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
            raise

        diff_lines = list(
            difflib.unified_diff(
                old_text.splitlines(keepends=True),
                new_text.splitlines(keepends=True),
                fromfile=f"a/{path.name}",
                tofile=f"b/{path.name}",
                n=2,
            )
        )
        diff_text, _ = truncate_text("".join(diff_lines), 32_000)
        return {
            "path": str(path),
            "replacements": count if replace_all else 1,
            "diff": diff_text,
        }

    def tool_grep(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "")
        if not query:
            raise ValueError("query 不能为空")
        base = self.resolve_path(args.get("path"), must_exist=True)
        use_regex = bool(args.get("regex", False))
        ignore_case = bool(args.get("ignore_case", False))
        glob_pat = str(args.get("glob") or "").strip()
        max_matches = max(1, min(int(args.get("max_matches", 80)), MAX_GREP_MATCHES))
        include_ignored = bool(args.get("include_ignored", False))

        flags = re.IGNORECASE if ignore_case else 0
        pattern = re.compile(query if use_regex else re.escape(query), flags)

        matches: list[dict[str, Any]] = []
        scanned_files = 0
        truncated = False

        def search_file(fp: Path) -> None:
            nonlocal scanned_files, truncated
            if len(matches) >= max_matches:
                truncated = True
                return
            if not self.allow_sensitive and is_sensitive_path(fp):
                return
            try:
                if fp.stat().st_size > 2 * 1024 * 1024:
                    return
                raw = fp.read_bytes()
                if b"\x00" in raw[:4096]:
                    return
                text = raw.decode("utf-8-sig", errors="replace")
            except OSError:
                return
            scanned_files += 1
            rel = str(fp.relative_to(base) if base.is_dir() else fp.name).replace("\\", "/")
            for idx, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    matches.append({"file": rel, "line": idx, "text": line[:300]})
                    if len(matches) >= max_matches:
                        truncated = True
                        return

        if base.is_file():
            search_file(base)
        else:
            for root_dir, dirs, files in os.walk(base):
                if not include_ignored:
                    dirs[:] = [d for d in sorted(dirs) if d not in DEFAULT_IGNORE_DIRS]
                else:
                    dirs.sort()
                for fname in sorted(files):
                    if glob_pat and not fnmatch.fnmatch(fname, glob_pat):
                        continue
                    search_file(Path(root_dir) / fname)
                    if truncated:
                        break
                if truncated:
                    break

        return {
            "root": str(base),
            "scanned_files": scanned_files,
            "count": len(matches),
            "truncated": truncated,
            "matches": matches,
        }

    @staticmethod
    def _resolve_shell_argv(command: str, shell_pref: str, env: dict[str, str], sys_name: str) -> list[str]:
        if sys_name == "Windows":
            if shell_pref == "cmd":
                return ["cmd.exe", "/d", "/s", "/c", command]
            ps = shutil.which("pwsh", path=env.get("PATH")) or shutil.which("powershell", path=env.get("PATH")) or "powershell.exe"
            wrapped = (
                "[Console]::InputEncoding = [System.Text.Encoding]::UTF8; "
                "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                "$OutputEncoding = [System.Text.Encoding]::UTF8; "
                + command
            )
            return [ps, "-NoProfile", "-NonInteractive", "-Command", wrapped]

        search_path = env.get("PATH")
        if shell_pref in _POSIX_SHELLS:
            chosen = f"/bin/{shell_pref}" if Path(f"/bin/{shell_pref}").is_file() else shutil.which(shell_pref, path=search_path)
            if chosen:
                return [chosen, "-c", command]
        if sys_name == "Darwin":
            if Path("/bin/zsh").is_file():
                return ["/bin/zsh", "-c", command]
            zsh = shutil.which("zsh", path=search_path)
            if zsh:
                return [zsh, "-c", command]
        else:
            if Path("/bin/bash").is_file():
                return ["/bin/bash", "-c", command]
            bash = shutil.which("bash", path=search_path)
            if bash:
                return [bash, "-c", command]
        return ["/bin/sh", "-c", command]

    def tool_exec(self, args: dict[str, Any]) -> dict[str, Any]:
        command = str(args.get("command") or "").strip()
        if not command:
            raise ValueError("command 不能为空")
        cwd = self.resolve_path(args.get("cwd"), must_exist=True)
        if not cwd.is_dir():
            raise ValueError(f"cwd 不是目录：{cwd}")
        timeout_sec = max(1, min(int(args.get("timeout_sec", DEFAULT_EXEC_TIMEOUT)), MAX_EXEC_TIMEOUT))
        shell_pref = str(args.get("shell") or "auto").strip().lower()

        sys_name = platform.system()
        is_win = sys_name == "Windows"
        env = build_exec_env(system_name=sys_name)
        argv = self._resolve_shell_argv(command, shell_pref, env, sys_name)
        started = time.monotonic()

        popen_kwargs: dict[str, Any] = {
            "cwd": str(cwd),
            "env": env,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
        }
        if is_win:
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        else:
            popen_kwargs["start_new_session"] = True

        proc = subprocess.Popen(argv, **popen_kwargs)
        timed_out = False
        try:
            out_b, err_b = proc.communicate(timeout=timeout_sec)
        except subprocess.TimeoutExpired:
            timed_out = True
            self._kill_tree(proc, is_win)
            try:
                out_b, err_b = proc.communicate(timeout=5)
            except Exception:
                out_b, err_b = b"", b""

        elapsed = round(time.monotonic() - started, 3)
        stdout, out_cut = truncate_text(out_b.decode("utf-8", errors="replace"), MAX_TEXT_OUTPUT // 2)
        stderr, err_cut = truncate_text(err_b.decode("utf-8", errors="replace"), MAX_TEXT_OUTPUT // 3)
        return {
            "cwd": str(cwd),
            "shell": argv[0],
            "exit_code": proc.returncode,
            "timed_out": timed_out,
            "elapsed_sec": elapsed,
            "truncated": out_cut or err_cut,
            "stdout": stdout,
            "stderr": stderr,
        }

    @staticmethod
    def _kill_tree(proc: subprocess.Popen[bytes], is_win: bool) -> None:
        try:
            if is_win:
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    capture_output=True,
                    timeout=5,
                )
            else:
                pgid = os.getpgid(proc.pid)
                try:
                    os.killpg(pgid, signal.SIGTERM)
                except ProcessLookupError:
                    return
                deadline = time.monotonic() + 0.5
                while time.monotonic() < deadline:
                    if proc.poll() is not None:
                        break
                    time.sleep(0.05)
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def tool_pull_file(self, args: dict[str, Any]) -> dict[str, Any]:
        path = self.resolve_path(args.get("path"), must_exist=True)
        if not path.is_file():
            raise ValueError(f"不是文件：{path}")
        self._check_sensitive(path)
        total = path.stat().st_size
        offset = max(0, int(args.get("offset", 0)))
        max_bytes = max(1024, min(int(args.get("max_bytes", MAX_PULL_CHUNK)), MAX_PULL_CHUNK))
        with path.open("rb") as f:
            f.seek(offset)
            chunk = f.read(max_bytes)
        next_offset = offset + len(chunk)
        return {
            "path": str(path),
            "filename": path.name,
            "total_size": total,
            "offset": offset,
            "length": len(chunk),
            "next_offset": next_offset,
            "eof": next_offset >= total,
            "data_b64": base64.b64encode(chunk).decode("ascii"),
        }

    @staticmethod
    def _launch_local_open(target: Path, *, reveal: bool) -> None:
        """Launch the OS default opener without a shell (zero command injection surface)."""
        sys_name = platform.system()
        if sys_name == "Darwin":
            cmd = ["open", "-R", str(target)] if reveal else ["open", str(target)]
            subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
        if sys_name == "Windows":
            if reveal:
                subprocess.Popen(["explorer", f"/select,{target}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                os.startfile(str(target))  # type: ignore[attr-defined]
            return
        opener = shutil.which("xdg-open")
        if not opener:
            raise RuntimeError("当前系统缺少 xdg-open，无法打开文件")
        dest = target.parent if (reveal and target.is_file()) else target
        subprocess.Popen([opener, str(dest)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    @staticmethod
    def _file_sha256(path: Path, *, max_bytes: int = 32 * 1024 * 1024) -> str | None:
        try:
            if path.stat().st_size > max_bytes:
                return None
            h = hashlib.sha256()
            with path.open("rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    h.update(block)
            return h.hexdigest()
        except OSError:
            return None

    def _prune_open_cache(self) -> None:
        if not self.open_cache_dir.is_dir():
            return
        now = time.time()
        entries: list[tuple[float, Path]] = []
        try:
            for child in self.open_cache_dir.iterdir():
                try:
                    mtime = child.stat().st_mtime
                except OSError:
                    continue
                if now - mtime > OPEN_CACHE_TTL_SEC:
                    shutil.rmtree(child, ignore_errors=True)
                else:
                    entries.append((mtime, child))
            if len(entries) > MAX_OPEN_CACHE_ENTRIES:
                entries.sort(key=lambda item: item[0])
                for _, victim in entries[: len(entries) - MAX_OPEN_CACHE_ENTRIES]:
                    shutil.rmtree(victim, ignore_errors=True)
        except OSError:
            pass

    def tool_open(self, args: dict[str, Any]) -> dict[str, Any]:
        """Safely open or reveal a whitelisted path on this host (no shell, blocks sensitive/dangerous files)."""
        raw_path = str(args.get("path") or "").strip()
        if not raw_path:
            raise ValueError("path 不能为空")
        reveal = bool(args.get("reveal", False))
        allow_missing = bool(args.get("allow_missing", False))
        require_sha = str(args.get("require_sha256") or "").strip().lower()
        if require_sha and not _SHA256_RE.match(require_sha):
            raise ValueError("require_sha256 格式不合法")

        resolved = self.resolve_path(raw_path, must_exist=False)
        self._check_sensitive(resolved)
        if not resolved.exists():
            if allow_missing:
                return {"opened": False, "reason": "not_found", "path": str(resolved), "name": resolved.name}
            raise FileNotFoundError(f"路径不存在：{resolved}")
        if not reveal and resolved.is_file() and resolved.suffix.lower() in DANGEROUS_OPEN_SUFFIXES:
            raise PermissionError(f"出于安全原因，禁止远端直接打开可执行或脚本文件：{resolved.name}（可选择在访达显示）")
        if require_sha and resolved.is_file():
            actual = self._file_sha256(resolved)
            if actual != require_sha:
                return {
                    "opened": False,
                    "reason": "hash_mismatch",
                    "path": str(resolved),
                    "name": resolved.name,
                }
        self._launch_local_open(resolved, reveal=reveal)
        return {
            "opened": True,
            "path": str(resolved),
            "name": resolved.name,
            "reveal": reveal,
        }

    def tool_push_file(self, args: dict[str, Any]) -> dict[str, Any]:
        """Receive a chunked file into the isolated remote-open cache directory and optionally open it."""
        cache_key = str(args.get("cache_key") or "").strip().lower()
        if not _CACHE_KEY_RE.match(cache_key):
            raise ValueError("cache_key 格式不合法")
        safe_name = _sanitize_cache_filename(str(args.get("filename") or ""))
        total_size = int(args.get("total_size", -1))
        if total_size < 0 or total_size > MAX_PUSH_TOTAL_BYTES:
            raise ValueError(f"文件体积超出允许上限（最大 {MAX_PUSH_TOTAL_BYTES // (1024 * 1024)} MB）")
        offset = int(args.get("offset", 0))
        if offset < 0 or offset > total_size:
            raise ValueError("非法的分片偏移量 offset")
        eof = bool(args.get("eof", False))
        open_after = bool(args.get("open_after", False))
        reveal = bool(args.get("reveal", False))
        if open_after and not reveal and Path(safe_name).suffix.lower() in DANGEROUS_OPEN_SUFFIXES:
            raise PermissionError(f"出于安全原因，禁止远端缓存并直接运行脚本或安装包：{safe_name}（可选择在访达显示）")

        raw_b64 = args.get("data_b64")
        if not isinstance(raw_b64, str):
            raise ValueError("data_b64 必须是字符串")
        try:
            chunk = base64.b64decode(raw_b64, validate=True)
        except Exception as exc:
            raise ValueError(f"data_b64 解码失败：{exc}") from None
        if len(chunk) > MAX_PULL_CHUNK:
            raise ValueError(f"单个分片超过上限（{MAX_PULL_CHUNK} 字节）")
        if offset + len(chunk) > total_size:
            raise ValueError("分片写入超出声明的 total_size")

        self.open_cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.open_cache_dir, 0o700)
        except OSError:
            pass
        if offset == 0:
            self._prune_open_cache()

        slot_dir = (self.open_cache_dir / cache_key).resolve(strict=False)
        if slot_dir.parent != self.open_cache_dir:
            raise ValueError("非法的缓存目录路径")
        slot_dir.mkdir(parents=True, exist_ok=True)
        part_path = slot_dir / f".{safe_name}.part"
        dest_path = (slot_dir / safe_name).resolve(strict=False)
        if dest_path.parent != slot_dir:
            raise ValueError("非法的缓存目标路径")

        if offset == 0:
            with part_path.open("wb") as fh:
                fh.write(chunk)
        else:
            if not part_path.is_file():
                raise ValueError("续传分片失败：临时分片文件不存在")
            cur_size = part_path.stat().st_size
            if cur_size != offset:
                raise ValueError(f"分片偏移量不匹配（期望 {cur_size}，收到 {offset}）")
            with part_path.open("ab") as fh:
                fh.write(chunk)

        next_offset = offset + len(chunk)
        opened = False
        if eof:
            if next_offset != total_size:
                raise ValueError(f"分片总字节数不完整（收到 {next_offset}，声明 {total_size}）")
            os.replace(part_path, dest_path)
            try:
                os.utime(slot_dir, None)
            except OSError:
                pass
            if open_after:
                self._launch_local_open(dest_path, reveal=reveal)
                opened = True

        return {
            "cached_path": str(dest_path),
            "filename": safe_name,
            "next_offset": next_offset,
            "eof": eof,
            "opened": opened,
            "reveal": reveal,
        }


def run_agent(
    base_url: str,
    key: str,
    node: str,
    executor: WorkspaceExecutor,
    *,
    poll_wait_ms: int = DEFAULT_POLL_WAIT_MS,
    read_workers: int | None = None,
    write_workers: int | None = None,
    stop_event: threading.Event | None = None,
) -> None:
    stop = stop_event or threading.Event()
    ro_workers = max(1, min(int(read_workers or executor.read_workers or DEFAULT_READ_WORKERS), MAX_READ_WORKERS))
    rw_workers = max(2, min(int(write_workers or len(executor.roots) or 2), MAX_WRITE_WORKERS))
    pool = KeepAlivePool(max_idle_per_key=max(8, ro_workers + rw_workers + 2))
    detected = executor.detect_tools()
    hb_payload = {
        "agent_version": AGENT_VERSION,
        "os": platform.system(),
        "hostname": socket.gethostname(),
        "default_root": str(executor.default_root),
        "roots": [str(r) for r in executor.roots],
        "root_aliases": {alias: str(path) for alias, path in executor.root_aliases.items()},
        "tools": [k for k, v in detected.items() if v],
        "capabilities": ["win_open", "win_push_file"],
        "concurrency": {"read_workers": ro_workers, "write_workers": rw_workers, "write_lock": "per-root"},
    }

    def log(msg: str) -> None:
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] [remote-agent:{node}] {msg}", flush=True)

    hb_ok_logged = False

    def send_heartbeat() -> None:
        nonlocal hb_ok_logged
        try:
            http_json("POST", f"{base_url}/sync/exec/heartbeat", key, hb_payload, timeout=15, retries=1, pool=pool)
            if not hb_ok_logged:
                hb_ok_logged = True
                log(f"已连上中转并上报心跳成功！已探测工具={hb_payload['tools']}")
        except Exception as exc:
            hb_ok_logged = False
            log(f"心跳失败: {exc}")

    def hb_loop() -> None:
        while not stop.is_set():
            send_heartbeat()
            stop.wait(HEARTBEAT_INTERVAL)

    log(
        f"启动中 -> relay={base_url} roots={hb_payload['root_aliases']} "
        f"read_workers={ro_workers} write_workers={rw_workers}"
    )
    hb_thread = threading.Thread(target=hb_loop, name="remote-agent-hb", daemon=True)
    hb_thread.start()

    inflight = threading.Semaphore(ro_workers + rw_workers + 4)
    read_pool = concurrent.futures.ThreadPoolExecutor(max_workers=ro_workers, thread_name_prefix="exec-ro")
    write_pool = concurrent.futures.ThreadPoolExecutor(max_workers=rw_workers, thread_name_prefix="exec-rw")

    def handle_call(call_id: str, tool: str, args: dict[str, Any]) -> None:
        started = time.monotonic()
        try:
            try:
                result = executor.execute_locked(tool, args)
                payload = {"call_id": call_id, "ok": True, "result": result, "error": ""}
            except Exception as exc:
                payload = {"call_id": call_id, "ok": False, "result": None, "error": f"{type(exc).__name__}: {exc}"}
            elapsed = round(time.monotonic() - started, 2)
            try:
                http_json("POST", f"{base_url}/sync/exec/result", key, payload, timeout=30, retries=2, pool=pool)
                status = "OK" if payload["ok"] else f"ERR({payload['error'][:80]})"
                log(f"完成调用 {call_id[:12]} tool={tool} {status} ({elapsed}s)")
            except Exception as post_exc:
                log(f"回传结果失败 {call_id[:12]}: {post_exc}")
        finally:
            inflight.release()

    backoff = 1.0
    try:
        while not stop.is_set():
            try:
                if not inflight.acquire(timeout=0.5):
                    continue
                try:
                    resp = http_json(
                        "GET",
                        f"{base_url}/sync/exec/poll?wait_ms={poll_wait_ms}",
                        key,
                        timeout=(poll_wait_ms / 1000.0) + 15.0,
                        retries=0,
                        pool=pool,
                    )
                except Exception:
                    inflight.release()
                    raise
                backoff = 1.0
                call = resp.get("call")
                if not call:
                    inflight.release()
                    continue
                call_id = str(call.get("call_id") or "")
                tool = str(call.get("tool") or "")
                args = call.get("args") if isinstance(call.get("args"), dict) else {}
                log(f"收到调用 {call_id[:12]} tool={tool}")
                target_pool = read_pool if tool in READ_ONLY_TOOLS else write_pool
                try:
                    target_pool.submit(handle_call, call_id, tool, args)
                except RuntimeError:
                    inflight.release()
                    raise
            except Exception as exc:
                if stop.is_set():
                    break
                log(f"轮询异常（{backoff:.0f}s 后重试）: {exc}")
                stop.wait(backoff)
                backoff = min(backoff * 2.0, 30.0)
    finally:
        read_pool.shutdown(wait=True)
        write_pool.shutdown(wait=True)
        pool.close_all()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Covey 跨平台远程执行端（单文件、零依赖，支持 macOS/Linux/Windows）")
    parser.add_argument("--config", help="Covey web.json 路径（复用其中的 base_url 和 key_file）")
    parser.add_argument("--relay-url", help="中转根地址，例如 https://example.com/app/<id>/openapi/node/mac")
    parser.add_argument("--key-file", help="OpenAPI 密钥文件路径")
    parser.add_argument("--node", help="节点名（覆盖 base_url 中的节点名，如 mac / rubrics / win-pc）")
    parser.add_argument("--roots-file", help="JSON 白名单配置文件（支持多目录与别名映射）")
    parser.add_argument("--root", action="append", default=[], help="允许操作的根目录（可多次指定，支持 alias=/path）")
    parser.add_argument("--default-root", default="", help="默认根目录别名或路径")
    parser.add_argument("--read-workers", type=int, default=DEFAULT_READ_WORKERS, help="只读工具并发线程池大小（默认 4）")
    parser.add_argument("--allow-outside", action="store_true", help="允许访问白名单以外的路径（谨慎开启）")
    parser.add_argument("--allow-sensitive", action="store_true", help="允许读写敏感文件名（默认拒绝）")
    parser.add_argument("--poll-wait-ms", type=int, default=DEFAULT_POLL_WAIT_MS, help="长轮询等待毫秒数")
    args = parser.parse_args(argv)

    base_url, key, node = load_relay_settings(args.config, args.relay_url, args.key_file, args.node)
    entries, file_default = load_roots_config(args.roots_file, args.root)
    executor = WorkspaceExecutor(
        entries,
        default_root=args.default_root or file_default,
        allow_outside=args.allow_outside,
        allow_sensitive=args.allow_sensitive,
        read_workers=args.read_workers,
    )
    stop = threading.Event()
    try:
        run_agent(
            base_url,
            key,
            node,
            executor,
            poll_wait_ms=args.poll_wait_ms,
            read_workers=args.read_workers,
            stop_event=stop,
        )
    except KeyboardInterrupt:
        stop.set()
        print("\n已停止 remote-exec-agent。", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
