"""Bidirectional NDJSON JSON-RPC 2.0 transport for isolated plugin subprocesses.

Runs over stdin/stdout with a dedicated bounded writer thread (protecting the Bridge against deadlocks when a
plugin stops reading stdin), enforces a 4 MiB line cap on stdout, routes stderr into ``PluginLogRing``, gates
business RPCs behind ``initialize`` handshake completion, and stops plugins with three-stage process-group
cleanup (shutdown+EOF -> SIGTERM -> SIGKILL + ``cleanup_group``). Standard library only.
"""
from __future__ import annotations

import io
import json
import logging
import os
import queue
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from covey.core.plugin_logs import PluginLogRing
from covey.core.process import cleanup_group, process_identity, signal_group, spawn_process
from covey.core.state import ensure_private_dir

LOG = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 4 * 1024 * 1024
WRITE_QUEUE_SIZE = 256
DEFAULT_WRITE_TIMEOUT = 5.0
DEFAULT_READY_TIMEOUT = 30.0
DEFAULT_RPC_TIMEOUT = 60.0
SHUTDOWN_GRACE_SECONDS = 5.0
TERM_GRACE_SECONDS = 5.0
EXIT_AUTH = 3

ERR_PARSE = -32700
ERR_INVALID_REQUEST = -32600
ERR_METHOD_NOT_FOUND = -32601
ERR_INTERNAL = -32603
ERR_AUTH_EXPIRED = -32003
ERR_RATE_LIMITED = -32004
ERR_SEND_UNCERTAIN = -32005
ERR_SEND_NOT_SENT = -32006
ERR_INVALID_CONFIG = -32007
ERR_PERMISSION_DENIED = -32008
ERR_WRITE_TIMEOUT = -32098
ERR_RPC_TIMEOUT = -32099

ERROR_KINDS = {
    ERR_AUTH_EXPIRED: "auth_expired",
    ERR_RATE_LIMITED: "rate_limited",
    ERR_SEND_UNCERTAIN: "send_uncertain",
    ERR_SEND_NOT_SENT: "send_not_sent",
    ERR_INVALID_CONFIG: "invalid_config",
    ERR_PERMISSION_DENIED: "permission_denied",
}
RPC_ERROR_CODES = (
    (ERR_PARSE, "ERR_PARSE", "parse_error", "请求不是合法 JSON"),
    (ERR_INVALID_REQUEST, "ERR_INVALID_REQUEST", "invalid_request", "请求结构非法、缺少必填参数或尚未握手"),
    (ERR_METHOD_NOT_FOUND, "ERR_METHOD_NOT_FOUND", "method_not_found", "插件未实现该 RPC 方法"),
    (ERR_INTERNAL, "ERR_INTERNAL", "internal_error", "插件内部异常或子进程连接已关闭"),
    (ERR_AUTH_EXPIRED, "ERR_AUTH_EXPIRED", "auth_expired", "账号登录态失效，需要重新登录"),
    (ERR_RATE_LIMITED, "ERR_RATE_LIMITED", "rate_limited", "触发上游限流或宿主频控（可携带 retry_after_seconds）"),
    (ERR_SEND_UNCERTAIN, "ERR_SEND_UNCERTAIN", "send_uncertain", "外发结果不确定（不可盲目重试，防重复发送）"),
    (ERR_SEND_NOT_SENT, "ERR_SEND_NOT_SENT", "send_not_sent", "明确未发出（按 retryable 决定是否重试）"),
    (ERR_INVALID_CONFIG, "ERR_INVALID_CONFIG", "invalid_config", "插件配置校验未通过或参数不合法"),
    (ERR_PERMISSION_DENIED, "ERR_PERMISSION_DENIED", "permission_denied", "缺少清单声明的权限或越权操作"),
    (ERR_WRITE_TIMEOUT, "ERR_WRITE_TIMEOUT", "write_timeout", "宿主写插件 stdin 队列满或管道阻塞超时"),
    (ERR_RPC_TIMEOUT, "ERR_RPC_TIMEOUT", "rpc_timeout", "等待插件 RPC 回包超时"),
)

STRIPPED_EXACT = frozenset({
    "COVEY_TASK_DIR",
    "LARK_BRIDGE_TASK_DIR",
    "COVEY_WEB_CONFIG",
    "COVEY_EXTENSIONS",
    "COVEY_EXTENSION_PATH",
})
STRIPPED_PREFIXES = ("LARK_BRIDGE_",)
SECRET_SUFFIXES = ("_KEY", "_TOKEN", "_SECRET", "_PASSWORD")
SAFE_PASSTHROUGH = frozenset({
    "PATH",
    "LANG",
    "LANGUAGE",
    "TZ",
    "SSL_CERT_FILE",
    "SSL_CERT_DIR",
    "REQUESTS_CA_BUNDLE",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "no_proxy",
})
INJECTED_ENV_KEYS = (
    "COVEY_PLUGIN_ID",
    "COVEY_PLUGIN_VERSION",
    "COVEY_PLUGIN_PROTOCOL",
    "COVEY_PLUGIN_DIR",
    "COVEY_PLUGIN_DATA_DIR",
    "HOME",
)
_STRIPPED_EXACT = STRIPPED_EXACT
_STRIPPED_PREFIXES = STRIPPED_PREFIXES
_SECRET_SUFFIXES = SECRET_SUFFIXES
_SAFE_PASSTHROUGH = SAFE_PASSTHROUGH


class PluginRpcError(RuntimeError):
    """Structured JSON-RPC error returned by a plugin or transport guard."""

    def __init__(self, code: int, message: str, *, kind: str = "", data: dict[str, Any] | None = None):
        super().__init__(message)
        self.code = int(code)
        self.data = dict(data) if isinstance(data, dict) else {}
        data_kind = str(self.data.get("kind", ""))
        self.kind = kind if kind else (data_kind if data_kind else ERROR_KINDS.get(self.code, "rpc_error"))
        self.sent = str(self.data.get("sent") or ("unknown" if self.code == ERR_SEND_UNCERTAIN else ("no" if self.code == ERR_SEND_NOT_SENT else "")))
        retry_after = self.data.get("retry_after_seconds")
        self.retry_after_seconds = int(retry_after) if isinstance(retry_after, (int, float)) and retry_after > 0 else 0


class RpcTimeoutError(PluginRpcError):
    """Raised when writing to stdin or awaiting a plugin RPC reply times out."""


class RpcClosedError(PluginRpcError):
    """Raised when the plugin process or its NDJSON pipes are closed."""


def build_plugin_env(
    plugin_id: str,
    version: str,
    plugin_dir: Path,
    data_dir: Path,
    private_home: Path,
    base_vars: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Construct a sanitized minimal environment for a plugin subprocess (never passes secrets)."""
    source = os.environ if base_vars is None else base_vars
    child_vars: dict[str, str] = {}
    for key, value in source.items():
        if key in _STRIPPED_EXACT:
            continue
        if any(key.startswith(prefix) for prefix in _STRIPPED_PREFIXES):
            continue
        upper = key.upper()
        if any(upper.endswith(suffix) for suffix in _SECRET_SUFFIXES):
            continue
        if key in _SAFE_PASSTHROUGH or key.startswith("LC_"):
            child_vars[key] = value
    ensure_private_dir(data_dir)
    ensure_private_dir(private_home)
    child_vars["COVEY_PLUGIN_ID"] = plugin_id
    child_vars["COVEY_PLUGIN_VERSION"] = version
    child_vars["COVEY_PLUGIN_PROTOCOL"] = str(PROTOCOL_VERSION)
    child_vars["COVEY_PLUGIN_DIR"] = str(Path(plugin_dir).resolve())
    child_vars["COVEY_PLUGIN_DATA_DIR"] = str(Path(data_dir).resolve())
    child_vars["HOME"] = str(Path(private_home).resolve())
    return child_vars


class PluginRpcClient:
    """Bidirectional NDJSON JSON-RPC 2.0 client managing one plugin subprocess."""

    def __init__(
        self,
        plugin_id: str,
        log_ring: PluginLogRing | None = None,
        *,
        write_timeout: float = DEFAULT_WRITE_TIMEOUT,
        rpc_timeout: float = DEFAULT_RPC_TIMEOUT,
    ):
        self.plugin_id = plugin_id
        self.log_ring = log_ring or PluginLogRing(plugin_id)
        self.write_timeout = float(write_timeout)
        self.rpc_timeout = float(rpc_timeout)

        self.process: subprocess.Popen[bytes] | None = None
        self.identity: dict[str, Any] | None = None
        self.started_at: float = 0.0
        self.invalid_lines: int = 0
        self.oversized_lines: int = 0

        self._lock = threading.RLock()
        self._counter = 0
        self._initialized = False
        self._closed = False
        self._exit_notified = False
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._write_queue: queue.Queue[tuple[bytes | None, threading.Event, list[BaseException | None]]] = queue.Queue(
            maxsize=WRITE_QUEUE_SIZE
        )
        self._threads: list[threading.Thread] = []

        self._on_notification: Callable[[str, dict[str, Any]], None] | None = None
        self._on_request: Callable[[str, dict[str, Any]], Any] | None = None
        self._on_exit: Callable[[int | None], None] | None = None
        self._on_write_timeout: Callable[[str], None] | None = None

    def set_notification_handler(self, handler: Callable[[str, dict[str, Any]], None]) -> None:
        self._on_notification = handler

    def set_request_handler(self, handler: Callable[[str, dict[str, Any]], Any]) -> None:
        self._on_request = handler

    def set_exit_handler(self, handler: Callable[[int | None], None]) -> None:
        self._on_exit = handler

    def set_write_timeout_handler(self, handler: Callable[[str], None]) -> None:
        self._on_write_timeout = handler

    @property
    def initialized(self) -> bool:
        with self._lock:
            return self._initialized

    @property
    def is_alive(self) -> bool:
        proc = self.process
        return proc is not None and proc.poll() is None

    def start(self, argv: list[str], cwd: Path, env: Mapping[str, str]) -> subprocess.Popen[bytes]:
        """Spawn the plugin subprocess in its own session and start writer/stdout/stderr threads."""
        proc = spawn_process(
            argv,
            cwd=str(cwd),
            env=dict(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=False,
            bufsize=0,
        )
        with self._lock:
            self.process = proc
            self.identity = process_identity(proc.pid)
            self.started_at = time.monotonic()
            self._closed = False
            self._initialized = False
            self._exit_notified = False
        for target, label in (
            (self._writer_loop, f"plugin-wr-{self.plugin_id}"),
            (self._stdout_loop, f"plugin-out-{self.plugin_id}"),
            (self._stderr_loop, f"plugin-err-{self.plugin_id}"),
        ):
            thread = threading.Thread(target=target, name=label, daemon=True)
            self._threads.append(thread)
            thread.start()
        self.log_ring.append(f"启动子进程 pid={proc.pid}", source="host", level="info")
        return proc

    def initialize(self, params: dict[str, Any], timeout: float = DEFAULT_READY_TIMEOUT) -> dict[str, Any]:
        """Perform the mandatory ``initialize`` handshake before any business RPC is permitted."""
        result = self._call_raw("initialize", params, timeout=timeout, allow_uninitialized=True)
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise PluginRpcError(ERR_INTERNAL, f"插件握手返回异常: {result!r}", kind="handshake_failed")
        with self._lock:
            self._initialized = True
        self.log_ring.append(
            f"握手成功 version={result.get('version', '')} auth={result.get('auth_state', '')}",
            source="host",
            level="info",
        )
        return result

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> Any:
        """Send a JSON-RPC request and block until the plugin responds or timeout expires."""
        return self._call_raw(method, params or {}, timeout=self.rpc_timeout if timeout is None else float(timeout),
                              allow_uninitialized=False)

    def _call_raw(self, method: str, params: dict[str, Any], *, timeout: float, allow_uninitialized: bool) -> Any:
        with self._lock:
            if self._closed or self.process is None:
                raise RpcClosedError(ERR_INTERNAL, f"插件 {self.plugin_id} 进程未运行", kind="closed")
            if not allow_uninitialized and not self._initialized:
                raise PluginRpcError(ERR_INVALID_REQUEST, f"插件 {self.plugin_id} 尚未完成 initialize 握手", kind="not_initialized")
            self._counter += 1
            rid = self._counter
            wait_event = threading.Event()
            box: dict[str, Any] = {}
            self._pending[rid] = (wait_event, box)

        started = time.monotonic()
        frame = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params}
        try:
            self._enqueue_frame(frame, timeout=min(self.write_timeout, max(0.2, timeout)))
        except BaseException:
            with self._lock:
                self._pending.pop(rid, None)
            raise

        if not wait_event.wait(timeout=timeout):
            with self._lock:
                self._pending.pop(rid, None)
            elapsed_ms = int((time.monotonic() - started) * 1000)
            self.log_ring.append(f"→ {method} {elapsed_ms}ms timeout", source="host", level="warn")
            raise RpcTimeoutError(ERR_RPC_TIMEOUT, f"调用 {method} 超时（{timeout:.1f}s）", kind="rpc_timeout")

        elapsed_ms = int((time.monotonic() - started) * 1000)
        if "error" in box:
            err = box["error"]
            self.log_ring.append(f"→ {method} {elapsed_ms}ms error({err.code})", source="host", level="warn")
            raise err
        self.log_ring.append(f"→ {method} {elapsed_ms}ms ok", source="host", level="info")
        return box.get("result")

    def notify(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> None:
        """Send a one-way JSON-RPC notification without waiting for a reply."""
        frame = {"jsonrpc": "2.0", "method": method, "params": params or {}}
        self._enqueue_frame(frame, timeout=self.write_timeout if timeout is None else float(timeout))

    def _reply(self, rid: Any, result: Any = None, error: tuple[int, str, dict[str, Any] | None] | None = None) -> None:
        frame: dict[str, Any] = {"jsonrpc": "2.0", "id": rid}
        if error is not None:
            err_obj: dict[str, Any] = {"code": error[0], "message": error[1]}
            if error[2]:
                err_obj["data"] = error[2]
            frame["error"] = err_obj
        else:
            frame["result"] = {} if result is None else result
        try:
            self._enqueue_frame(frame, timeout=self.write_timeout)
        except PluginRpcError as exc:
            self.log_ring.append(f"回复插件请求 id={rid} 出错: {exc}", source="host", level="warn")

    def _enqueue_frame(self, frame: dict[str, Any], timeout: float) -> None:
        raw = (json.dumps(frame, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        if len(raw) > MAX_LINE_BYTES:
            raise PluginRpcError(ERR_INVALID_REQUEST, f"发送帧超过上限 {MAX_LINE_BYTES} 字节", kind="line_too_large")
        with self._lock:
            if self._closed or self.process is None or self.process.stdin is None:
                raise RpcClosedError(ERR_INTERNAL, f"插件 {self.plugin_id} 输入通道已关闭", kind="closed")
        done = threading.Event()
        err_box: list[BaseException | None] = [None]
        deadline = time.monotonic() + max(0.05, timeout)
        try:
            self._write_queue.put((raw, done, err_box), timeout=max(0.05, timeout))
        except queue.Full as exc:
            self._trigger_write_timeout("发送队列已满")
            raise RpcTimeoutError(ERR_WRITE_TIMEOUT, f"插件 {self.plugin_id} 发送队列已满，写入超时", kind="write_timeout") from exc
        remaining = max(0.05, deadline - time.monotonic())
        if not done.wait(timeout=remaining):
            self._trigger_write_timeout("stdin 管道写阻塞超时")
            raise RpcTimeoutError(ERR_WRITE_TIMEOUT, f"向插件 {self.plugin_id} 写入 stdin 超时（{timeout:.1f}s）", kind="write_timeout")
        if err_box[0] is not None:
            raise RpcClosedError(ERR_INTERNAL, f"向插件 {self.plugin_id} 写入失败: {err_box[0]}", kind="write_failed") from err_box[0]

    def _trigger_write_timeout(self, reason: str) -> None:
        self.log_ring.append(f"写通道保护触发: {reason}", source="host", level="error")
        handler = self._on_write_timeout
        if handler is not None:
            try:
                handler(reason)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("plugin %s write timeout handler failed: %s", self.plugin_id, exc)

    def _writer_loop(self) -> None:
        proc = self.process
        stdin = proc.stdin if proc is not None else None
        while True:
            item = self._write_queue.get()
            payload, done, err_box = item
            if payload is None:
                done.set()
                break
            try:
                if stdin is None or stdin.closed:
                    raise BrokenPipeError("stdin closed")
                stdin.write(payload)
                stdin.flush()
            except BaseException as exc:
                err_box[0] = exc
                done.set()
                break
            done.set()
        # Drain any callers still queued so nobody blocks after writer exits.
        while True:
            try:
                payload, done, err_box = self._write_queue.get_nowait()
            except queue.Empty:
                break
            if payload is not None and err_box[0] is None:
                err_box[0] = BrokenPipeError("writer stopped")
            done.set()

    def _stdout_loop(self) -> None:
        proc = self.process
        stdout = buffered(proc.stdout) if proc is not None else None
        try:
            while stdout is not None:
                chunk = stdout.readline(MAX_LINE_BYTES + 1)
                if not chunk:
                    break
                if len(chunk) > MAX_LINE_BYTES and not chunk.endswith(b"\n"):
                    self.oversized_lines += 1
                    # Drain remainder of oversized line safely without keeping it in memory.
                    while True:
                        extra = stdout.readline(65536)
                        if not extra or extra.endswith(b"\n"):
                            break
                    self.log_ring.append(f"丢弃超长协议帧（超过 {MAX_LINE_BYTES} 字节）", source="host", level="warn")
                    self._reply(None, error=(ERR_INVALID_REQUEST, "line too large", {"kind": "line_too_large"}))
                    continue
                if len(chunk) > MAX_LINE_BYTES:
                    self.oversized_lines += 1
                    self.log_ring.append(f"丢弃超长协议帧（超过 {MAX_LINE_BYTES} 字节）", source="host", level="warn")
                    self._reply(None, error=(ERR_INVALID_REQUEST, "line too large", {"kind": "line_too_large"}))
                    continue
                if not chunk.strip():
                    continue
                try:
                    row = json.loads(chunk.decode("utf-8"))
                except (UnicodeDecodeError, ValueError):
                    self.invalid_lines += 1
                    continue
                if not isinstance(row, dict):
                    self.invalid_lines += 1
                    continue
                self._dispatch_row(row)
        except Exception as exc:  # noqa: BLE001
            self.log_ring.append(f"stdout 读取异常: {type(exc).__name__}: {exc}", source="host", level="error")
        finally:
            self._handle_eof()

    def _dispatch_row(self, row: dict[str, Any]) -> None:
        has_method = isinstance(row.get("method"), str)
        has_id = "id" in row and row["id"] is not None
        if not has_method and has_id:
            self._dispatch_response(row)
            return
        if has_method and not has_id:
            handler = self._on_notification
            if handler is not None:
                params = row.get("params") if isinstance(row.get("params"), dict) else {}
                try:
                    handler(row["method"], params)
                except Exception as exc:  # noqa: BLE001
                    self.log_ring.append(f"通知处理异常 {row['method']}: {exc}", source="host", level="error")
            return
        if has_method and has_id:
            self._dispatch_incoming_request(row)

    def _dispatch_response(self, row: dict[str, Any]) -> None:
        rid = row.get("id")
        with self._lock:
            pending = self._pending.pop(rid, None)
        if pending is None:
            return
        wait_event, box = pending
        if "error" in row and isinstance(row["error"], dict):
            err = row["error"]
            code = int(err.get("code", ERR_INTERNAL))
            msg = str(err.get("message", "plugin rpc error"))
            data = err.get("data") if isinstance(err.get("data"), dict) else {}
            box["error"] = PluginRpcError(code, msg, data=data)
        else:
            box["result"] = row.get("result")
        wait_event.set()

    def _dispatch_incoming_request(self, row: dict[str, Any]) -> None:
        rid = row["id"]
        method = row["method"]
        params = row.get("params") if isinstance(row.get("params"), dict) else {}
        handler = self._on_request
        if handler is None:
            self._reply(rid, error=(ERR_METHOD_NOT_FOUND, f"method not supported: {method}", None))
            return
        try:
            result = handler(method, params)
        except PluginRpcError as exc:
            self._reply(rid, error=(exc.code, str(exc), exc.data))
        except Exception as exc:  # noqa: BLE001
            self.log_ring.append(f"处理插件请求 {method} 异常: {exc}", source="host", level="error")
            self._reply(rid, error=(ERR_INTERNAL, str(exc), {"kind": "host_error"}))
        else:
            self._reply(rid, result=result)

    def _stderr_loop(self) -> None:
        proc = self.process
        stderr = buffered(proc.stderr) if proc is not None else None
        if stderr is None:
            return
        try:
            while True:
                line = stderr.readline(16384)
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").rstrip("\r\n")
                if text:
                    self.log_ring.append(text, source="plugin", level="info")
        except Exception as exc:  # noqa: BLE001
            LOG.debug("plugin %s stderr reader ended: %s", self.plugin_id, exc)

    def _handle_eof(self) -> None:
        proc = self.process
        exit_code = None
        if proc is not None:
            try:
                exit_code = proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                exit_code = proc.poll()
        with self._lock:
            pending = list(self._pending.values())
            self._pending.clear()
            should_notify = not self._exit_notified
            self._exit_notified = True
            self._initialized = False
        for wait_event, box in pending:
            box["error"] = RpcClosedError(
                ERR_AUTH_EXPIRED if exit_code == EXIT_AUTH else ERR_INTERNAL,
                f"插件进程已退出（code={exit_code}）",
                kind="auth_expired" if exit_code == EXIT_AUTH else "process_exited",
            )
            wait_event.set()
        if should_notify:
            self.log_ring.append(f"子进程退出 code={exit_code}", source="host", level="warn" if exit_code else "info")
            if self._on_exit is not None:
                try:
                    self._on_exit(exit_code)
                except Exception as exc:  # noqa: BLE001
                    LOG.warning("plugin %s exit handler failed: %s", self.plugin_id, exc)

    def close(self, shutdown_grace: float = SHUTDOWN_GRACE_SECONDS,
              term_grace: float = TERM_GRACE_SECONDS) -> bool:
        """Three-stage process-group shutdown: shutdown+EOF -> SIGTERM -> SIGKILL + ``cleanup_group``."""
        with self._lock:
            proc = self.process
            identity = self.identity
            already = self._closed
            self._closed = True
            self._initialized = False
        if proc is None:
            return True

        # Stage 1: polite shutdown notification + stdin EOF.
        if not already and proc.poll() is None:
            try:
                raw = (json.dumps({"jsonrpc": "2.0", "method": "shutdown", "params": {}}, separators=(",", ":")) + "\n").encode("utf-8")
                done = threading.Event()
                err_box: list[BaseException | None] = [None]
                self._write_queue.put_nowait((raw, done, err_box))
                done.wait(timeout=min(1.0, shutdown_grace))
            except (queue.Full, OSError):
                pass
        try:
            self._write_queue.put_nowait((None, threading.Event(), [None]))
        except queue.Full:
            pass
        if proc.stdin is not None and not proc.stdin.closed:
            try:
                proc.stdin.close()
            except OSError:
                pass
        if proc.poll() is None and shutdown_grace > 0:
            try:
                proc.wait(timeout=shutdown_grace)
            except subprocess.TimeoutExpired:
                pass

        # Stage 2: SIGTERM whole process group.
        if proc.poll() is None:
            signal_group(proc, signal.SIGTERM)
            if term_grace > 0:
                try:
                    proc.wait(timeout=term_grace)
                except subprocess.TimeoutExpired:
                    pass

        # Stage 3: SIGKILL whole process group + reap session stragglers.
        if proc.poll() is None:
            signal_group(proc, signal.SIGKILL)
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                pass
        if identity is not None:
            cleanup_group(identity)

        for stream in (proc.stdout, proc.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except OSError:
                    pass
        self.join_threads(timeout=1.0)
        return proc.poll() is not None

    def join_threads(self, timeout: float = 1.0) -> None:
        """Wait up to ``timeout`` seconds total for reader/writer threads to exit."""
        deadline = time.monotonic() + max(0.05, timeout)
        current = threading.current_thread()
        for thread in self._threads:
            if thread is current:
                continue
            left = deadline - time.monotonic()
            if left <= 0:
                break
            thread.join(timeout=left)


def buffered(stream):
    """The read end of a plugin's pipe read through a buffer, None for none. The pipes are opened with bufsize=0 (the writer
    sends each frame whole and flushes it), and a raw pipe's readline() makes one read() per byte, each taking the GIL again:
    with the host's background loops holding it most of the time, a reply of a few KB took hundreds of ms to read. Buffered, a
    frame takes one or two reads."""
    return io.BufferedReader(stream) if stream is not None else None
