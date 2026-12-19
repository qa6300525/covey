"""Stdio MCP server bridging supported Harnesses to a remote executor via HTTP Keep-Alive relay.

Run as a standalone subprocess by a Harness (Antigravity, Claude Code, etc.):
``python3 -I -B remote_mcp_bridge.py <config.json>``. Reads its connection settings (``relay_url``, ``key_file``,
``node``, ``pull_dir``, ``direct_relay``, ``read_only``) from the 0600 JSON file passed as ``sys.argv[1]`` so no extra
environment variables or CLI flags are needed. Enforces strict no-retry semantics on non-idempotent write/exec
submissions (Rule 6): failures raise ``UncertainWriteError`` with ``[uncertain]`` instead of replaying. Standard
library only.
"""
from __future__ import annotations

import base64
import http.client
import json
import re
import select
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "win_exec", "title": "Remote Executor", "version": "0.2.0"}
PARSE_ERROR, INVALID_REQUEST, NO_METHOD, INVALID_PARAMS = -32700, -32600, -32601, -32602

TOOLS: list[dict[str, Any]] = [
    {
        "name": "win_info",
        "description": "查询远端执行机的环境信息、允许操作的工程根目录及别名映射、已安装的开发工具（git/python/node/adb/pico-cli/Unity/dotnet 等），可选检查 ADB 设备。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "check_adb": {"type": "boolean", "description": "是否顺带执行 adb devices -l 检查已连接的设备"},
            },
        },
    },
    {
        "name": "win_list",
        "description": "列出远端允许根目录下的目录内容（默认跳过构建与缓存目录）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "相对默认根目录或允许根目录内的绝对路径，省略则列出默认根目录"},
                "recursive": {"type": "boolean", "description": "是否递归列出子目录，默认 false"},
                "max_depth": {"type": "integer", "description": "递归最大深度（1-8），默认 3"},
                "max_entries": {"type": "integer", "description": "最多返回条目数，默认 200"},
                "glob": {"type": "string", "description": "文件名通配过滤，例如 *.py 或 *.cs"},
                "include_ignored": {"type": "boolean", "description": "是否包含默认忽略的构建/缓存目录"},
            },
        },
    },
    {
        "name": "win_read",
        "description": "按行号读取远端文本文件（自动兼容 UTF-8/BOM/GBK）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目标文件路径（相对默认根目录或绝对路径）"},
                "start_line": {"type": "integer", "description": "起始行号（1-based），默认 1"},
                "end_line": {"type": "integer", "description": "结束行号（含），单次最多 800 行"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "win_write",
        "description": "在远端创建或覆盖文本文件（自动建父目录、原子替换）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目标文件路径"},
                "content": {"type": "string", "description": "完整文件内容"},
                "overwrite": {"type": "boolean", "description": "文件已存在时是否覆盖，默认 true"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "win_edit",
        "description": "精准局部替换远端文件内容并返回 unified diff；要求 target 精确匹配。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "目标文件路径"},
                "target": {"type": "string", "description": "要替换的原文本（精确匹配）"},
                "replacement": {"type": "string", "description": "替换后的新文本"},
                "replace_all": {"type": "boolean", "description": "是否替换所有匹配项，默认 false"},
            },
            "required": ["path", "target", "replacement"],
        },
    },
    {
        "name": "win_grep",
        "description": "在远端目录或文件中搜索文本/正则（默认跳过构建缓存目录）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "搜索关键字或正则表达式"},
                "path": {"type": "string", "description": "搜索目录或文件，默认根目录"},
                "regex": {"type": "boolean", "description": "是否按正则匹配，默认 false"},
                "ignore_case": {"type": "boolean", "description": "是否忽略大小写，默认 false"},
                "glob": {"type": "string", "description": "文件名过滤，例如 *.py"},
                "max_matches": {"type": "integer", "description": "最多返回条数，默认 80"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "win_exec",
        "description": "在远端执行命令（macOS 下为 zsh/sh，Linux 下为 bash/sh，Windows 下为 PowerShell/CMD），返回退出码、stdout 和 stderr。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "要执行的命令行"},
                "cwd": {"type": "string", "description": "工作目录（默认根目录）"},
                "timeout_sec": {"type": "integer", "description": "超时秒数（默认 60，最大 600）"},
                "shell": {"type": "string", "enum": ["auto", "zsh", "bash", "sh", "powershell", "cmd"], "description": "使用的 shell，默认 auto"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "win_pull_file",
        "description": "把远端文件（如截图 PNG、日志）分片拉回本机临时目录，并返回本机路径供只读工具（如 read_file / Read）查看。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "远端文件路径"},
                "max_total_mb": {"type": "number", "description": "允许拉回的最大文件体积（MB），默认 10"},
            },
            "required": ["path"],
        },
    },
]

TOOL_NAMES = frozenset(t["name"] for t in TOOLS)
READ_ONLY_TOOLS = frozenset({"win_info", "win_list", "win_read", "win_grep", "win_pull_file"})
WRITE_TOOLS = frozenset({"win_write", "win_edit", "win_exec"})
_DIRECT_OPENER: urllib.request.OpenerDirector | None = None
_SSL_CONTEXT: ssl.SSLContext | None = None


def _direct_opener() -> urllib.request.OpenerDirector:
    global _DIRECT_OPENER
    if _DIRECT_OPENER is None:
        _DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return _DIRECT_OPENER


def _ssl_context() -> ssl.SSLContext:
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        _SSL_CONTEXT = ssl.create_default_context()
    return _SSL_CONTEXT


class UncertainWriteError(RuntimeError):
    """Raised when a non-idempotent remote write/exec submission outcome is unknown (never auto-retried)."""


def _retry_after_seconds(raw: str | None, default_delay: float, *, max_delay: float = 5.0) -> float:
    if raw is None:
        return default_delay
    try:
        sec = float(str(raw).strip())
    except (TypeError, ValueError):
        return default_delay
    if sec <= 0:
        return default_delay
    return min(max(default_delay, sec), max_delay)


def is_read_only_tool(tool: str) -> bool:
    return tool in READ_ONLY_TOOLS


def _should_bypass_proxy(url: str, mode: str = "auto") -> bool:
    flag = (mode or "auto").strip().lower()
    if flag in ("1", "true", "yes"):
        return True
    if flag in ("0", "false", "no"):
        return False
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host in ("127.0.0.1", "localhost", "::1") or host.endswith(".feishuapp.com")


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


def _resolve_http_proxy(url: str, direct_mode: str) -> tuple[str, str, int] | None:
    if _should_bypass_proxy(url, direct_mode):
        return None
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
    """Thread-safe HTTP/HTTPS Keep-Alive pool with strict no-retry write semantics."""

    def __init__(self, *, idle_ttl: float = 45.0, max_idle_per_key: int = 4, direct_mode: str = "auto") -> None:
        self.idle_ttl = idle_ttl
        self.max_idle_per_key = max_idle_per_key
        self.direct_mode = direct_mode
        self._lock = threading.Lock()
        self._idle: dict[tuple[Any, ...], list[tuple[http.client.HTTPConnection, float]]] = {}

    def _checkout(self, key: tuple[Any, ...], factory: Any, timeout: float) -> tuple[http.client.HTTPConnection, bool]:
        now = time.monotonic()
        while True:
            with self._lock:
                bucket = self._idle.get(key)
                item = bucket.pop() if bucket else None
            if item is None:
                return factory(timeout), False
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
        retries: int = 2,
        *,
        idempotent: bool = True,
    ) -> dict[str, Any]:
        effective_retries = retries if idempotent else 0
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme.lower()
        host = parsed.hostname
        if scheme not in ("http", "https") or not host:
            raise ValueError(f"不支持的 URL: {url}")
        port = parsed.port or (443 if scheme == "https" else 80)
        bypass = _should_bypass_proxy(url, self.direct_mode)
        proxy = _resolve_http_proxy(url, self.direct_mode)
        if (not bypass and proxy is None
                and (urllib.request.getproxies().get(scheme) or urllib.request.getproxies().get("all"))
                and not urllib.request.proxy_bypass(host)):
            return _urllib_json(method, url, key, body, timeout, effective_retries,
                                idempotent=idempotent, direct_mode=self.direct_mode)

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
                        p_host, p_port, timeout=t, context=_ssl_context()
                    )
                    c.set_tunnel(host, port)
                    return c
                if p_scheme == "https":
                    return http.client.HTTPSConnection(p_host, p_port, timeout=t, context=_ssl_context())
                return http.client.HTTPConnection(p_host, p_port, timeout=t)
            if scheme == "https":
                return http.client.HTTPSConnection(host, port, timeout=t, context=_ssl_context())
            return http.client.HTTPConnection(host, port, timeout=t)

        stale_retries = 1 if idempotent else 0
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
                if (not resp.will_close) and (conn.sock is not None):
                    self._checkin(pool_key, conn)
                else:
                    self._safe_close(conn)

                if 200 <= status < 300:
                    return json.loads(raw.decode("utf-8") or "{}")
                detail = raw.decode("utf-8", errors="replace")[:400]
                if status == 429:
                    if idempotent and attempt < effective_retries:
                        attempt += 1
                        time.sleep(_retry_after_seconds(resp.getheader("Retry-After"), 0.5 * attempt))
                        continue
                    raise RuntimeError(f"Relay 中转限流（HTTP 429），请稍后重试: {detail}") from None
                if status >= 500:
                    if idempotent and attempt < effective_retries:
                        attempt += 1
                        time.sleep(0.5 * attempt)
                        continue
                    if not idempotent:
                        raise UncertainWriteError(f"Relay HTTP {status}（状态不明，已禁止自动重试）: {detail}") from None
                raise RuntimeError(f"Relay HTTP {status}: {detail}") from None
            except (
                http.client.RemoteDisconnected,
                http.client.BadStatusLine,
                http.client.CannotSendRequest,
                BrokenPipeError,
                ConnectionResetError,
            ) as exc:
                self._safe_close(conn)
                if idempotent and reused and stale_retries > 0:
                    stale_retries -= 1
                    continue
                if idempotent and attempt < effective_retries:
                    attempt += 1
                    time.sleep(0.5 * attempt)
                    continue
                if not idempotent:
                    raise UncertainWriteError(f"Relay 网络断连（状态不明，已禁止自动重试）: {exc}") from None
                raise RuntimeError(f"Relay 网络错误: {exc}") from None
            except TimeoutError as exc:
                self._safe_close(conn)
                if idempotent and attempt < effective_retries:
                    attempt += 1
                    time.sleep(0.5 * attempt)
                    continue
                if not idempotent:
                    raise UncertainWriteError(f"Relay 中转请求超时（状态不明，已禁止自动重试）: {exc}") from None
                raise TimeoutError(f"Relay 中转请求超时: {exc}") from None
            except (http.client.HTTPException, OSError) as exc:
                self._safe_close(conn)
                if idempotent and attempt < effective_retries:
                    attempt += 1
                    time.sleep(0.5 * attempt)
                    continue
                if not idempotent:
                    raise UncertainWriteError(f"Relay 网络异常（状态不明，已禁止自动重试）: {exc}") from None
                raise RuntimeError(f"Relay 网络错误: {exc}") from None
            except RuntimeError:
                raise
            except Exception as exc:
                self._safe_close(conn)
                if not idempotent:
                    raise UncertainWriteError(f"Relay 未知异常（状态不明，已禁止自动重试）: {exc}") from None
                raise RuntimeError(f"Relay 网络错误: {exc}") from None


def _urllib_json(
    method: str,
    url: str,
    key: str,
    body: dict[str, Any] | None = None,
    timeout: float = 35.0,
    retries: int = 2,
    *,
    idempotent: bool = True,
    direct_mode: str = "auto",
) -> dict[str, Any]:
    effective_retries = retries if idempotent else 0
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    opener = _direct_opener() if _should_bypass_proxy(url, direct_mode) else None

    last_err: Exception | None = None
    for attempt in range(effective_retries + 1):
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            ctx = opener.open(req, timeout=timeout) if opener is not None else urllib.request.urlopen(req, timeout=timeout)
            with ctx as resp:
                return json.loads(resp.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            detail = ""
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            if exc.code == 429:
                if idempotent and attempt < effective_retries:
                    hdr = exc.headers.get("Retry-After") if exc.headers is not None else None
                    time.sleep(_retry_after_seconds(hdr, 0.5 * (attempt + 1)))
                    continue
                raise RuntimeError(f"Relay 中转限流（HTTP 429），请稍后重试: {detail}") from None
            if exc.code >= 500:
                if idempotent and attempt < effective_retries:
                    time.sleep(0.5 * (attempt + 1))
                    continue
                if not idempotent:
                    raise UncertainWriteError(f"Relay HTTP {exc.code}（状态不明，已禁止自动重试）: {detail}") from None
            raise RuntimeError(f"Relay HTTP {exc.code}: {detail}") from None
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            last_err = exc
            if idempotent and attempt < effective_retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            reason = getattr(exc, "reason", exc)
            is_timeout = isinstance(exc, TimeoutError) or isinstance(reason, TimeoutError) or "timed out" in str(reason).lower()
            if not idempotent:
                if is_timeout:
                    raise UncertainWriteError(f"Relay 中转请求超时（状态不明，已禁止自动重试）: {reason}") from None
                raise UncertainWriteError(f"Relay 网络异常（状态不明，已禁止自动重试）: {reason}") from None
            if is_timeout:
                raise TimeoutError(f"Relay 中转请求超时: {reason}") from None
            raise RuntimeError(f"Relay 网络错误: {reason}") from None
    raise RuntimeError(f"Relay 网络错误: {last_err}")


class RelayBridge:
    def __init__(self, base_url: str, key: str, node: str, pull_dir: Path, *, direct_mode: str = "auto") -> None:
        self.base_url = base_url.rstrip("/")
        self.key = key
        self.node = node
        self.pull_dir = pull_dir
        self.pool = KeepAlivePool(direct_mode=direct_mode)

    def close(self) -> None:
        self.pool.close_all()

    def invoke_remote(
        self,
        tool: str,
        args: dict[str, Any],
        total_timeout: float = 150.0,
        *,
        strict_timeout: bool = False,
    ) -> dict[str, Any]:
        if strict_timeout:
            total_timeout = max(3.0, float(total_timeout))
            req_timeout = max(5, int(total_timeout))
        else:
            req_timeout = int(args.get("timeout_sec", 60)) + 30 if tool == "win_exec" else 90
            total_timeout = max(total_timeout, float(req_timeout) + 15.0)
        read_only = is_read_only_tool(tool)
        enq_http_timeout = min(20.0, max(5.0, total_timeout)) if strict_timeout else 20.0
        try:
            enq = self.pool.request_json(
                "POST",
                f"{self.base_url}/sync/exec/call",
                self.key,
                {"node": self.node, "tool": tool, "args": args, "timeout_sec": req_timeout},
                timeout=enq_http_timeout,
                retries=2 if read_only else 0,
                idempotent=read_only,
            )
        except UncertainWriteError as exc:
            raise UncertainWriteError(
                f"[uncertain] 写操作 {tool} 提交结果不明，已禁止自动重试（{exc}）；请先只读核查远端状态再决定是否重做。"
            ) from None
        call_id = str(enq.get("call_id") or "").strip() if isinstance(enq, dict) else ""
        if not call_id:
            if not read_only:
                raise UncertainWriteError(
                    f"[uncertain] 写操作 {tool} 已提交但中转未返回调用编号（call_id），结果未知且已禁止自动重试；"
                    "请先只读核查远端状态再决定是否重做。"
                )
            raise RuntimeError(f"中转未返回 call_id: {enq}")

        deadline = time.monotonic() + total_timeout
        while True:
            rem = deadline - time.monotonic()
            if rem <= 0:
                cancel_ok = False
                cancel_err = ""
                try:
                    cancel_res = self.pool.request_json(
                        "POST",
                        f"{self.base_url}/sync/exec/cancel",
                        self.key,
                        {"call_id": call_id},
                        timeout=5.0,
                        retries=1,
                        idempotent=True,
                    )
                    cancel_ok = bool(cancel_res.get("ok", True)) if isinstance(cancel_res, dict) else False
                except Exception as exc:
                    cancel_err = str(exc)
                if not read_only:
                    cancel_note = (f"且取消请求失败（{cancel_err}）" if cancel_err
                                   else ("且取消未确认" if not cancel_ok else "（已发送取消，但执行前是否已生效不可确认）"))
                    raise UncertainWriteError(
                        f"[uncertain] 写操作 {tool}（call_id={call_id}）等待超时（{int(total_timeout)}s）{cancel_note}，"
                        "结果未知且已禁止自动重试；请先只读核查远端状态再决定是否重做。"
                    )
                raise TimeoutError(
                    f"等待远端节点 {self.node} 执行 {tool}（call_id={call_id}）超时（{int(total_timeout)}s）；请确认远端执行端在线。"
                )
            wait_ms = int(min(25.0, rem) * 1000)
            try:
                res = self.pool.request_json(
                    "GET",
                    f"{self.base_url}/sync/exec/result?call_id={urllib.parse.quote(call_id)}&wait_ms={wait_ms}",
                    self.key,
                    timeout=(wait_ms / 1000.0) + 15.0,
                    retries=2,
                    idempotent=True,
                )
            except Exception as exc:
                if not read_only:
                    raise UncertainWriteError(
                        f"[uncertain] 写操作 {tool}（call_id={call_id}）已提交但查询执行结果失败（{exc}），"
                        "结果未知且未重新提交；请先只读核查远端状态再决定是否重做。"
                    ) from None
                raise
            if not isinstance(res, dict):
                if not read_only:
                    raise UncertainWriteError(
                        f"[uncertain] 写操作 {tool}（call_id={call_id}）查询结果格式异常，"
                        "结果未知且未重新提交；请先只读核查远端状态再决定是否重做。"
                    )
                raise RuntimeError(f"远端执行结果格式异常（call_id={call_id}）")
            status = str(res.get("status") or "")
            if status == "done":
                return res.get("result") if isinstance(res.get("result"), dict) else {"value": res.get("result")}
            if status in ("expired", "cancelled"):
                detail = str(res.get("error") or "").strip()
                extra = f"（{detail}）" if detail else ""
                if not read_only:
                    label = "已过期（expired）" if status == "expired" else "已取消（cancelled）"
                    raise UncertainWriteError(
                        f"[uncertain] 写操作 {tool}（call_id={call_id}）在中转返回 {label}{extra}，"
                        "无法确认远端是否已执行写入，结果未知且已禁止自动重试；请先只读核查远端状态再决定是否重做。"
                    )
                raise RuntimeError(detail or f"远端执行失败（{status}）")
            if status == "error":
                raise RuntimeError(str(res.get("error") or f"远端执行失败（{status}）"))

    def pull_file_to_mac(self, args: dict[str, Any]) -> dict[str, Any]:
        remote_path = str(args.get("path") or "").strip()
        if not remote_path:
            raise ValueError("path 不能为空")
        max_bytes_total = int(float(args.get("max_total_mb", 10.0)) * 1024 * 1024)
        self.pull_dir.mkdir(parents=True, exist_ok=True)

        offset = 0
        chunks: list[bytes] = []
        filename = "pulled.bin"
        while True:
            part = self.invoke_remote("win_pull_file", {"path": remote_path, "offset": offset})
            total_size = int(part.get("total_size", 0))
            if total_size > max_bytes_total:
                raise ValueError(f"文件体积 {total_size} 字节超过上限 {max_bytes_total} 字节")
            filename = str(part.get("filename") or filename)
            data = base64.b64decode(str(part.get("data_b64") or ""))
            chunks.append(data)
            offset = int(part.get("next_offset", offset + len(data)))
            if part.get("eof") or not data:
                break

        safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", filename).strip("._") or "pulled.bin"
        local_path = self.pull_dir / f"{int(time.time())}_{safe_name}"
        local_path.write_bytes(b"".join(chunks))
        return {
            "remote_path": remote_path,
            "local_path": str(local_path),
            "local_mac_path": str(local_path),
            "bytes": sum(len(c) for c in chunks),
            "note": "文件已拉回本机临时目录，可直接用只读工具（read_file / Read）查看。",
        }

    pull_file_to_local = pull_file_to_mac


class McpServer:
    def __init__(self, bridge: RelayBridge, *, read_only: bool = True) -> None:
        if not isinstance(read_only, bool):
            raise ValueError("read_only 必须是布尔值")
        self.bridge = bridge
        self.read_only = read_only

    def listed_tools(self) -> list[dict[str, Any]]:
        if self.read_only:
            return [t for t in TOOLS if t["name"] in READ_ONLY_TOOLS]
        return list(TOOLS)

    def call_tool(self, params: dict[str, Any]) -> dict[str, Any]:
        name = str(params.get("name") or "")
        args = params.get("arguments")
        args = {} if args is None else args
        if name not in TOOL_NAMES:
            return {"content": [{"type": "text", "text": f"未知工具：{name}"}], "isError": True}
        if self.read_only and not is_read_only_tool(name):
            return {"content": [{"type": "text", "text": f"当前处于只读模式，禁止调用远端写入/命令工具：{name}"}], "isError": True}
        if not isinstance(args, dict):
            return {"content": [{"type": "text", "text": "arguments 必须是对象"}], "isError": True}
        try:
            data = self.bridge.pull_file_to_mac(args) if name == "win_pull_file" else self.bridge.invoke_remote(name, args)
            return {"content": [{"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}], "isError": False}
        except UncertainWriteError as exc:
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}
        except Exception as exc:
            return {"content": [{"type": "text", "text": f"调用失败：{exc}"}], "isError": True}

    def handle(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            return {"jsonrpc": "2.0", "id": message.get("id") if isinstance(message, dict) else None,
                    "error": {"code": INVALID_REQUEST, "message": "invalid request"}}
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if "id" not in message or not isinstance(method, str):
            return None
        req_id = message.get("id")
        if method == "initialize":
            asked = params.get("protocolVersion")
            return {"jsonrpc": "2.0", "id": req_id, "result": {
                "protocolVersion": asked if asked in PROTOCOLS else PROTOCOLS[0],
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            }}
        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}
        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": self.listed_tools()}}
        if method == "tools/call":
            if not isinstance(params.get("name"), str):
                return {"jsonrpc": "2.0", "id": req_id, "error": {"code": INVALID_PARAMS, "message": "missing tool name"}}
            return {"jsonrpc": "2.0", "id": req_id, "result": self.call_tool(params)}
        return {"jsonrpc": "2.0", "id": req_id, "error": {"code": NO_METHOD, "message": f"method not found: {method}"}}


def serve_stdio(server: McpServer) -> None:
    lock = threading.Lock()
    threads: list[threading.Thread] = []

    def send(resp: dict[str, Any] | None) -> None:
        if resp is None:
            return
        line = json.dumps(resp, ensure_ascii=False) + "\n"
        with lock:
            sys.stdout.write(line)
            sys.stdout.flush()

    def handle_one(msg: Any) -> None:
        try:
            send(server.handle(msg))
        except Exception as exc:
            send({"jsonrpc": "2.0", "id": msg.get("id") if isinstance(msg, dict) else None,
                  "error": {"code": -32603, "message": f"internal error: {type(exc).__name__}"}})

    for raw_line in sys.stdin:
        if not raw_line.strip():
            continue
        try:
            msg = json.loads(raw_line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": PARSE_ERROR, "message": "parse error"}})
            continue
        if isinstance(msg, dict) and msg.get("method") == "tools/call" and "id" in msg:
            t = threading.Thread(target=handle_one, args=(msg,), daemon=True)
            t.start()
            threads.append(t)
        else:
            handle_one(msg)
    for t in threads:
        t.join(timeout=30)


def parse_config(cfg: Any) -> dict[str, Any]:
    """Validate remote_mcp_bridge JSON config; fails closed when ``read_only`` is missing or non-bool."""
    if not isinstance(cfg, dict):
        raise ValueError("配置必须是 JSON 对象")
    relay_url = str(cfg.get("relay_url") or "").strip()
    key_file = str(cfg.get("key_file") or "").strip()
    node = str(cfg.get("node") or "").strip()
    if not relay_url or not key_file or not node:
        raise ValueError("缺少 relay_url / key_file / node")
    if "read_only" not in cfg or not isinstance(cfg["read_only"], bool):
        raise ValueError("缺少有效的布尔类型 read_only 权限字段")
    return {
        "relay_url": relay_url,
        "key_file": key_file,
        "node": node,
        "pull_dir": Path(str(cfg.get("pull_dir") or "/tmp/covey-remote-pull")),
        "direct_relay": str(cfg.get("direct_relay") or "auto"),
        "read_only": cfg["read_only"],
    }


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if not args:
        sys.stderr.write("Missing remote_mcp_bridge config path\n")
        return 2
    try:
        raw_cfg = json.loads(Path(args[0]).read_text(encoding="utf-8-sig"))
        parsed = parse_config(raw_cfg)
        key = Path(parsed["key_file"]).expanduser().read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"Invalid remote_mcp_bridge config: {exc}\n")
        return 2
    if not key:
        sys.stderr.write("Empty remote_mcp_bridge key file\n")
        return 2
    bridge = RelayBridge(
        parsed["relay_url"],
        key,
        parsed["node"],
        parsed["pull_dir"],
        direct_mode=parsed["direct_relay"],
    )
    try:
        serve_stdio(McpServer(bridge, read_only=parsed["read_only"]))
    finally:
        bridge.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
