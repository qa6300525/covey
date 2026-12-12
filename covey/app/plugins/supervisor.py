"""Subprocess supervisor for isolated Covey plugins: lifecycle, idle reclaim, heartbeat and crash circuit breaker.

Maintains one ``ManagedPlugin`` state machine per installed subprocess plugin with orthogonal 8-state runtime
status (``running|stopped|starting|needs_setup|disabled|error|error_paused|incompatible``) and ``auth_state``.
Supports ``on_startup`` resident daemons, ``on_call`` demand-started processes with 10-minute idle reclamation,
30-second heartbeat probes with 3-strike kill, exponential backoff (2..300s) with 60-second healthy reset,
5-crashes-in-10-minutes circuit breaking, rate-limited ``settings.check`` and parallel 12-second shutdown.
"""
from __future__ import annotations

import collections
import contextlib
import json
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from covey.core import plugin_logs, plugin_manifest, plugin_ops, plugin_rpc, plugin_secrets, plugin_store
from covey.core.file_lock import file_lock
from covey.core.process import is_owned, kill_group, process_identity
from covey.core.state import ensure_private_dir, read_for_write, update_json, utc_now_iso

LOG = logging.getLogger(__name__)

BACKOFF_SCHEDULE = (2, 4, 8, 16, 32, 64, 128, 300)
HEALTHY_RESET_SECONDS = 60.0
CRASH_WINDOW_SECONDS = 600.0
CIRCUIT_BREAK_CRASHES = 5
PING_INTERVAL_SECONDS = 30.0
PING_TIMEOUT_SECONDS = 5.0
STRIKES_TO_KILL = 3
SETTINGS_CHECK_WINDOW_SECONDS = 60.0
SETTINGS_CHECK_MAX_PER_MIN = 6
DEFAULT_RATE_LIMIT_COOLDOWN = 900.0
AUTH_ALERT_COOLDOWN_SECONDS = 3600.0
STOP_MAX_WORKERS = 8
STOP_TOTAL_TIMEOUT = 12.0
MAX_SETTINGS_CHECK_BYTES = 64 * 1024
_REGISTRY_ENTRY_FIELDS = tuple[bool, str, str, str, str, str]

# Canonical host <-> plugin RPC and notification catalogs owned by the supervisor / auth / alert layers.
HOST_TO_PLUGIN_RPCS: dict[str, str] = {
    "initialize": "强制握手，下发协议版本、数据目录、配置、密钥与连接凭据",
    "ping": "宿主每 30 秒心跳探活（超时 5 秒，连续 3 次无响应重拉）",
    "settings.check": "校验候选配置与密钥连通性（每分钟上限 6 次，超时上限 15 秒）",
    "connector.status": "查询连接器状态与多轨登录态",
    "auth.start": "启动多步登录（返回 qr/pin/fields/external_verify/device_code）",
    "auth.poll": "轮询当前登录步骤进度",
    "auth.submit": "提交验证码或表单字段",
    "auth.cancel": "取消当前未结束的登录会话",
    "auth.logout": "退出指定连接或登录轨并清理本机会话缓存",
}
HOST_TO_PLUGIN_NOTIFICATIONS: dict[str, str] = {
    "config.update": "用户在网页或命令行保存配置后推送最新配置与密钥",
    "connection.resumed": "共享连接重登后下发新代际号与新凭据",
    "shutdown": "请求插件优雅收尾并退出（随后关闭 stdin，5 秒宽限）",
}
PLUGIN_TO_HOST_RPCS: dict[str, str] = {
    "host.alert.send": "后台监控插件向使用者发告警（需 permissions.system_alerts，每分钟上限 6 条）",
    "host.alert.update": "原地更新已发送告警状态（如恢复为 resolved）",
}
PLUGIN_TO_HOST_NOTIFICATIONS: dict[str, str] = {
    "plugin.status": "上报插件自检状态（ok/degraded/error）、摘要与关注标记",
    "gateways.dirty": "模型网关插件后台探活或目录有变化后请宿主马上重读它的网关与启动卡（同一插件 5 秒内多次合并为一次）",
}


def _not_started(message: str) -> plugin_rpc.PluginRpcError:
    """A call that never reached the plugin because it could not be started: nothing was written, safe to retry."""
    return plugin_rpc.PluginRpcError(plugin_rpc.ERR_SEND_NOT_SENT, message, kind="not_started",
                                     data={"sent": "no", "retryable": True})


def _registry_entry_state(record: dict[str, Any]) -> _REGISTRY_ENTRY_FIELDS:
    # The package hash and venv tell a same-version reinstall apart: its process runs code that was just replaced.
    return (
        bool(record.get("enabled", False)),
        str(record.get("current_version", "")),
        str(record.get("runtime_kind", "")),
        str(record.get("activation", "")),
        str(record.get("package_sha256", "")),
        str(record.get("venv_name", "")),
    )


def _normalize_auth_state(raw: str, has_auth: bool) -> str:
    value = str(raw or "").strip()
    mapping = {
        "ready": "signed_in",
        "authenticated": "signed_in",
        "needs_auth": "signed_out",
        "unauthenticated": "signed_out",
        "auth_expired": "expired",
        "logging_in": "pending",
    }
    mapped = mapping.get(value, value)
    if mapped in plugin_manifest.AUTH_STATES:
        return mapped
    return "signed_out" if has_auth else "none"


def build_plugin_argv(paths: plugin_store.PluginPaths, plugin_id: str, record: dict[str, Any],
                      manifest: plugin_manifest.Manifest) -> tuple[list[str], Path]:
    """Resolve the executable argv and working directory for a subprocess plugin."""
    if manifest.runtime is None:
        raise ValueError(f"纯声明式插件 {plugin_id} 没有可启动子进程")
    version = str(record.get("current_version", "")).strip()
    version_dir = paths.plugin_version_dir(plugin_id, version).resolve()
    rt = manifest.runtime
    entry = list(rt.entry)
    if rt.kind == "python_venv":
        venv_name = str(record.get("venv_name", "")).strip()
        venv_python = (paths.plugin_install_root(plugin_id) / venv_name / "bin" / "python") if venv_name else None
        python_bin = str(venv_python) if (venv_python is not None and venv_python.is_file()) else sys.executable
        if entry[0] in ("python", "python3"):
            entry = [python_bin, *entry[1:]]
        else:
            entry = [python_bin, "-I", *entry]
        if "-I" not in entry[1:3]:
            entry.insert(1, "-I")
        return entry, version_dir
    if rt.kind == "binary":
        binary = (version_dir / entry[0]).resolve()
        if not binary.is_relative_to(version_dir) or not binary.is_file():
            raise FileNotFoundError(f"找不到插件可执行文件: {entry[0]}")
        return [str(binary), *entry[1:]], version_dir
    if rt.kind == "node_cli":
        node_bin = shutil.which("node") or "node"
        if entry[0] == "node":
            entry = [node_bin, *entry[1:]]
        else:
            entry = [node_bin, *entry]
        return entry, version_dir
    raise ValueError(f"不支持由子进程监督器拉起的载体类型: {rt.kind}")


class ManagedPlugin:
    """Runtime state machine for one installed subprocess plugin."""

    def __init__(self, plugin_id: str, paths: plugin_store.PluginPaths):
        self.plugin_id = plugin_id
        self.paths = paths
        self.lock = threading.RLock()
        self.log_ring = plugin_logs.PluginLogRing(plugin_id, log_path=paths.plugin_log_file(plugin_id))

        self.status: str = "stopped"
        self.auth_state: str = "none"
        self.degraded: bool = False
        self.circuit_open: bool = False
        self.last_error: str = ""
        self.rate_limit_until: float = 0.0
        self.next_restart_at: float = 0.0
        self.last_activity_mono: float = 0.0
        self.last_ping_mono: float = 0.0
        self.started_mono: float = 0.0
        self.started_at: float = 0.0
        self.updated_at: str = ""
        self.in_flight: int = 0
        self.strikes: int = 0
        self.backoff_index: int = 0
        self.crash_times: collections.deque[float] = collections.deque()
        self.settings_check_times: collections.deque[float] = collections.deque()
        self.stopping_intentionally: bool = False
        self.client: plugin_rpc.PluginRpcClient | None = None
        # One start at a time: while ``starting`` the spawn and handshake run outside ``lock`` and other callers wait
        # on ``start_done`` for its result instead of spawning a second process. Every stop moves ``run_epoch`` on
        # and closes ``pending_client``, so a handshake a stop overtook is thrown away rather than brought back.
        self.starting: bool = False
        self.start_done = threading.Condition(self.lock)
        self.run_epoch: int = 0
        self.start_epoch: int = 0
        self.pending_client: plugin_rpc.PluginRpcClient | None = None
        self.manifest: plugin_manifest.Manifest | None = None
        self.record: dict[str, Any] = {}
        # What the plugin last said of itself (``plugin.status``): {"state", "summary", "attention"}, {} until it says.
        self.report: dict[str, Any] = {}

    def prune_crashes(self, now: float) -> int:
        cutoff = now - CRASH_WINDOW_SECONDS
        while self.crash_times and self.crash_times[0] < cutoff:
            self.crash_times.popleft()
        return len(self.crash_times)

    def _touch(self) -> None:
        self.updated_at = utc_now_iso()

    def snapshot(self, now: float | None = None) -> dict[str, Any]:
        ts = time.monotonic() if now is None else now
        with self.lock:
            crashes = self.prune_crashes(ts)
            pid_alive = bool(self.client is not None and self.client.is_alive)
            uptime = int(max(0.0, ts - self.started_mono)) if (pid_alive and self.started_mono > 0) else 0
            started_at = int(self.started_at) if (pid_alive and self.started_at > 0) else 0
            return {
                "plugin_id": self.plugin_id,
                "status": self.status,
                "auth_state": self.auth_state,
                "degraded": self.degraded,
                "circuit_open": self.circuit_open,
                "crash_count_10m": crashes,
                "last_error": self.last_error,
                "pid_alive": pid_alive,
                "started_at": started_at,
                "uptime_sec": uptime,
                "in_flight": self.in_flight,
                "rate_limited": ts < self.rate_limit_until,
                "report": dict(self.report),
                "updated_at": self.updated_at,
            }


class PluginSupervisor:
    """Supervises all installed subprocess plugins for a Bridge instance."""

    def __init__(
        self,
        paths: plugin_store.PluginPaths,
        *,
        covey_version: str = plugin_manifest.DEFAULT_COVEY_VERSION,
        tick_interval: float = 5.0,
        ping_interval: float = PING_INTERVAL_SECONDS,
        ping_timeout: float = PING_TIMEOUT_SECONDS,
        healthy_reset_seconds: float = HEALTHY_RESET_SECONDS,
        crash_window_seconds: float = CRASH_WINDOW_SECONDS,
        circuit_break_crashes: int = CIRCUIT_BREAK_CRASHES,
        backoff_schedule: tuple[int | float, ...] = BACKOFF_SCHEDULE,
    ):
        self.paths = paths
        self.covey_version = covey_version
        self.tick_interval = float(tick_interval)
        self.ping_interval = float(ping_interval)
        self.ping_timeout = float(ping_timeout)
        self.healthy_reset_seconds = float(healthy_reset_seconds)
        self.crash_window_seconds = float(crash_window_seconds)
        self.circuit_break_crashes = int(circuit_break_crashes)
        self.backoff_schedule = tuple(backoff_schedule)

        self._lock = threading.RLock()
        self._plugins: dict[str, ManagedPlugin] = {}
        self._recent_clients: list[plugin_rpc.PluginRpcClient] = []
        self._closed = False
        self._stop_event = threading.Event()
        self._monitor_thread: threading.Thread | None = None
        self._notification_handler: Callable[[str, str, dict[str, Any]], None] | None = None
        self._notification_listeners: list[Callable[[str, str, dict[str, Any]], None]] = []
        self._request_handler: Callable[[str, str, dict[str, Any]], Any] | None = None
        self._alert_handler: Callable[[str, str, str], None] | None = None
        self._registry_change_handler: Callable[[str, str], None] | None = None
        self._in_progress_ops: dict[str, int] = {}
        self._held_stopped: dict[str, int] = {}
        self._persist_lock = threading.Lock()
        self._runtime_write_lock = threading.Lock()
        self._persist_wanted = False
        self._persist_thread: threading.Thread | None = None
        self._registry_sig: tuple[int, int, int] | None = None
        self._known_registry: dict[str, _REGISTRY_ENTRY_FIELDS] = {}
        self._snapshot_registry_baseline()

    def set_registry_change_handler(self, handler: Callable[[str, str], None] | None) -> None:
        self._registry_change_handler = handler

    @contextlib.contextmanager
    def suspend_reconcile(self, plugin_id: str) -> Iterator[None]:
        """Pause ``tick_once`` registry reconciliation for ``plugin_id`` while an in-process op runs."""
        with self._lock:
            self._in_progress_ops[plugin_id] = self._in_progress_ops.get(plugin_id, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                remaining = self._in_progress_ops.get(plugin_id, 0) - 1
                if remaining <= 0:
                    self._in_progress_ops.pop(plugin_id, None)
                else:
                    self._in_progress_ops[plugin_id] = remaining

    @contextlib.contextmanager
    def hold_stopped(self, plugin_id: str) -> Iterator[None]:
        """Refuse to start ``plugin_id`` while its files are replaced or removed (upgrade, rollback, uninstall): a call
        that arrives meanwhile must not bring the old code back up between the stop and the switch."""
        with self._lock:
            self._held_stopped[plugin_id] = self._held_stopped.get(plugin_id, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                remaining = self._held_stopped.get(plugin_id, 0) - 1
                if remaining > 0:
                    self._held_stopped[plugin_id] = remaining
                else:
                    self._held_stopped.pop(plugin_id, None)

    def _read_registry_stat(self) -> tuple[int, int, int] | None:
        try:
            st = self.paths.registry_file.stat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            LOG.warning("failed to stat plugin registry %s: %s", self.paths.registry_file, exc)
            raise
        return (st.st_ino, st.st_mtime_ns, st.st_size)

    def _snapshot_registry_baseline(self) -> None:
        try:
            sig = self._read_registry_stat()
            if sig is None:
                raw_plugins: dict[str, Any] = {}
            else:
                data = read_for_write(self.paths.registry_file, expect=dict)
                plugins_obj = data.get("plugins") if isinstance(data, dict) else {}
                raw_plugins = plugins_obj if isinstance(plugins_obj, dict) else {}
        except OSError as exc:
            LOG.warning("unable to snapshot initial plugin registry: %s", exc)
            return
        with self._lock:
            self._registry_sig = sig
            self._known_registry = {
                str(pid): _registry_entry_state(rec)
                for pid, rec in raw_plugins.items()
                if isinstance(rec, dict)
            }

    def record_registry_state(self, plugin_id: str) -> None:
        """Sync ``plugin_id``'s known registry state after an in-process lifecycle transition."""
        try:
            sig = self._read_registry_stat()
            record = plugin_store.get_installed(self.paths, plugin_id)
        except OSError as exc:
            LOG.warning("failed to sync registry state for %s: %s", plugin_id, exc)
            return
        with self._lock:
            if record is None:
                self._known_registry.pop(plugin_id, None)
            else:
                self._known_registry[plugin_id] = _registry_entry_state(record)
            if not self._in_progress_ops:
                self._registry_sig = sig

    def set_notification_handler(self, handler: Callable[[str, str, dict[str, Any]], None]) -> None:
        self._notification_handler = handler

    def add_notification_listener(self, handler: Callable[[str, str, dict[str, Any]], None]) -> None:
        with self._lock:
            if handler not in self._notification_listeners:
                self._notification_listeners.append(handler)

    def remove_notification_listener(self, handler: Callable[[str, str, dict[str, Any]], None]) -> None:
        with self._lock:
            if handler in self._notification_listeners:
                self._notification_listeners.remove(handler)

    def set_request_handler(self, handler: Callable[[str, str, dict[str, Any]], Any]) -> None:
        self._request_handler = handler

    def set_alert_handler(self, handler: Callable[[str, str, str], None]) -> None:
        self._alert_handler = handler

    def get_managed(self, plugin_id: str) -> ManagedPlugin:
        with self._lock:
            managed = self._plugins.get(plugin_id)
            if managed is None:
                managed = ManagedPlugin(plugin_id, self.paths)
                self._plugins[plugin_id] = managed
            return managed

    def log_ring(self, plugin_id: str) -> plugin_logs.PluginLogRing:
        return self.get_managed(plugin_id).log_ring

    def _emit_alert(self, plugin_id: str, kind: str, message: str) -> None:
        handler = self._alert_handler
        if handler is None:
            return
        try:
            handler(plugin_id, kind, message)
        except Exception as exc:  # noqa: BLE001
            LOG.warning("plugin %s alert handler failed (%s): %s", plugin_id, kind, exc)

    def _persist_runtime(self) -> None:
        if self._closed:
            return
        lock_path = self.paths.runtime_file.with_name("runtime.lock")
        snap = self.all_snapshots()
        owner = process_identity(os.getpid())

        def apply(_old: dict[str, Any]) -> dict[str, Any]:
            return {
                "schema_version": 1,
                "owner": owner,
                "updated_at": utc_now_iso(),
                "plugins": snap,
            }

        try:
            ensure_private_dir(self.paths.instance_dir)
            # This process's threads take turns here before the flock: on a network disk a flock that meets another
            # holder is retried on a backoff of seconds, where this lock hands over at once.
            with self._runtime_write_lock, file_lock(lock_path):
                update_json(self.paths.runtime_file, apply, ensure_ascii=False, indent=2)
        except OSError as exc:
            LOG.warning("failed to persist plugin runtime snapshot: %s", exc)

    def _persist_runtime_later(self) -> None:
        """``_persist_runtime`` off the calling thread, for a plugin's ``channel.status`` and ``plugin.status``: those run on its stdout
        reader, and a write that waited on the network disk held every RPC answer of that plugin behind it. The status itself is
        already in memory; asks while a write is going coalesce into one more write of the newest snapshot."""
        with self._persist_lock:
            self._persist_wanted = True
            if self._persist_thread is not None:
                return
            thread = threading.Thread(target=self._persist_pending, name="plugin-runtime-persist", daemon=True)
            self._persist_thread = thread
        thread.start()

    def _persist_pending(self) -> None:
        while True:
            with self._persist_lock:
                if not self._persist_wanted:
                    self._persist_thread = None
                    return
                self._persist_wanted = False
            try:
                self._persist_runtime()
            except Exception as exc:  # noqa: BLE001 - a failed snapshot write must not kill the writer thread
                LOG.warning("failed to persist plugin runtime snapshot: %s: %s", type(exc).__name__, exc)

    def reconcile_runtime_on_startup(self) -> int:
        """Reset stale ``running``/``starting`` runtime records left by a previous dead Bridge process."""
        if not self.paths.runtime_file.exists():
            return 0
        ensure_private_dir(self.paths.instance_dir)
        lock_path = self.paths.runtime_file.with_name("runtime.lock")
        reset_count = [0]

        def apply(data: dict[str, Any]) -> dict[str, Any]:
            if is_owned(data.get("owner")):
                return data
            plugins = data.get("plugins")
            if not isinstance(plugins, dict):
                return {"schema_version": 1, "owner": process_identity(os.getpid()), "updated_at": utc_now_iso(), "plugins": {}}
            updated: dict[str, Any] = {}
            for pid, entry in plugins.items():
                if not isinstance(entry, dict):
                    continue
                copy = dict(entry)
                if copy.get("status") in ("running", "starting"):
                    copy["status"] = "stopped"
                    copy["pid_alive"] = False
                    copy["started_at"] = 0
                    copy["uptime_sec"] = 0
                    copy["in_flight"] = 0
                    reset_count[0] += 1
                updated[pid] = copy
            return {
                "schema_version": 1,
                "owner": process_identity(os.getpid()),
                "updated_at": utc_now_iso(),
                "plugins": updated,
            }

        with file_lock(lock_path):
            update_json(self.paths.runtime_file, apply, ensure_ascii=False, indent=2)
        return reset_count[0]

    def _load_plugin_meta(self, plugin_id: str) -> tuple[dict[str, Any], plugin_manifest.Manifest]:
        record = plugin_store.get_installed(self.paths, plugin_id)
        if record is None:
            raise KeyError(f"插件未安装: {plugin_id}")
        version = str(record.get("current_version", "")).strip()
        version_dir = self.paths.plugin_version_dir(plugin_id, version)
        manifest = plugin_manifest.load_manifest(version_dir, allow_core_hook=False)
        return record, manifest

    def _collect_secrets_and_connections(self, plugin_id: str, manifest: plugin_manifest.Manifest) -> tuple[dict[str, str], dict[str, Any]]:
        secrets_map: dict[str, str] = {}
        if manifest.secrets:
            secrets_map = plugin_secrets.read_plugin_secrets(self.paths, plugin_id)
        connections_payload: dict[str, Any] = {}
        owned, shared = plugin_store.connections_for_plugin(self.paths, plugin_id)
        for conn in owned + shared:
            cid = str(conn["id"])
            conn_secrets = plugin_secrets.read_connection_secrets(self.paths, cid)
            connections_payload[cid] = {
                "id": cid,
                "provider": conn.get("provider", ""),
                "auth_state": conn.get("auth_state", "signed_out"),
                "auth_epoch": int(conn.get("auth_epoch", 0)),
                "is_owner": conn.get("owner_plugin_id") == plugin_id,
                "credentials": conn_secrets,
            }
        return secrets_map, connections_payload

    def _refresh_redactor(self, managed: ManagedPlugin, secrets_map: dict[str, str],
                          connections_payload: dict[str, Any]) -> None:
        """Refresh the plugin's own secrets and each given connection's; connections not given keep theirs."""
        managed.log_ring.set_secrets(secrets_map.values())
        for cid, conn in connections_payload.items():
            creds = conn.get("credentials") if isinstance(conn, dict) else None
            managed.log_ring.set_secrets(creds.values() if isinstance(creds, dict) else (), scope=f"connection:{cid}")

    def _host_dir_env(self, managed: ManagedPlugin, manifest: plugin_manifest.Manifest) -> dict[str, str]:
        """The host directories the plugin declared (``permissions.host_dirs``), checked to stay inside the real home."""
        if not manifest.permissions.host_dirs:
            return {}
        protected = [self.paths.data_home, *([self.paths.state_dir] if self.paths.state_dir is not None else [])]
        pairs, refused = plugin_manifest.resolve_host_dirs(manifest.permissions.host_dirs, Path.home(), protected)
        for line in refused:
            managed.log_ring.append(line, source="host", level="warn")
        return dict(pairs)

    def start_plugin(self, plugin_id: str, allow_disabled: bool = False) -> dict[str, Any]:
        """Spawn and handshake one subprocess plugin; updates its 8-state runtime machine. One start per plugin runs at
        a time: a caller that finds one going waits for it and shares its result."""
        managed = self.get_managed(plugin_id)
        persist = False
        # The runtime file is written only after the lock is let go: writing it reads every plugin's state, and doing
        # that while holding this plugin's lock deadlocks against another plugin starting at the same moment.
        try:
            with managed.lock:
                waited_epoch: int | None = None
                while managed.starting:
                    waited_epoch = managed.start_epoch
                    managed.start_done.wait()
                if managed.client is not None and managed.client.is_alive and managed.client.initialized:
                    return managed.snapshot()
                if waited_epoch is not None and managed.run_epoch == waited_epoch:
                    # The start waited on failed by itself: its outcome stands, no second spawn behind it. One a stop
                    # overtook says nothing about this call, which goes on to the checks below like any other.
                    raise _not_started(managed.last_error or f"插件 {plugin_id} 没有启动起来（status={managed.status}）")
                if plugin_id in self._held_stopped:
                    raise _not_started(f"插件 {plugin_id} 正在升级、回滚或卸载，完成前不启动")
                persist = True
                try:
                    record, manifest = self._load_plugin_meta(plugin_id)
                except (KeyError, plugin_manifest.ManifestError, OSError) as exc:
                    managed.status = "error"
                    managed.last_error = managed.log_ring.sanitize(str(exc))
                    raise

                managed.record = record
                managed.manifest = manifest
                compat = plugin_manifest.check_compatibility(manifest, covey_version=self.covey_version)
                if compat:
                    managed.status = "incompatible"
                    managed.last_error = compat[0]
                    raise RuntimeError(compat[0])
                if not allow_disabled and not record.get("enabled", False):
                    managed.status = "disabled"
                    raise RuntimeError(f"插件 {plugin_id} 已停用")
                if manifest.is_declarative_only:
                    managed.status = "running"
                    managed.auth_state = "none"
                    managed.last_error = ""
                    return managed.snapshot()
                if managed.circuit_open:
                    managed.status = "error_paused"
                    raise RuntimeError(f"插件 {plugin_id} 处于连续崩溃熔断暂停态，请先恢复或修复配置")

                managed.status = "starting"
                managed.stopping_intentionally = False
                managed.last_error = ""
                managed.strikes = 0
                managed.starting = True
                epoch = managed.run_epoch
                managed.start_epoch = epoch
        finally:
            if persist:
                self._persist_runtime()

        # Prepare process outside per-plugin lock so slow I/O does not block reads.
        client: plugin_rpc.PluginRpcClient | None = None
        try:
            argv, cwd = build_plugin_argv(self.paths, plugin_id, record, manifest)
            data_dir = self.paths.plugin_data_dir(plugin_id)
            private_home = data_dir / ".home"
            child_env = plugin_rpc.build_plugin_env(
                plugin_id,
                manifest.version,
                cwd,
                data_dir,
                private_home,
            )
            child_env.update(self._host_dir_env(managed, manifest))
            if manifest.permissions.home_read:
                # The owner granted it at install (core/plugin_manifest.py GRANT_NOTES): HOME stays the plugin's own,
                # the real one is named beside it.
                child_env["COVEY_USER_HOME"] = str(Path.home())
            config = plugin_store.read_config(self.paths, plugin_id)
            secrets_map, connections_payload = self._collect_secrets_and_connections(plugin_id, manifest)
            self._refresh_redactor(managed, secrets_map, connections_payload)

            rt = manifest.runtime
            assert rt is not None
            client = plugin_rpc.PluginRpcClient(
                plugin_id,
                log_ring=managed.log_ring,
                rpc_timeout=float(rt.rpc_timeout_seconds),
            )
            with managed.lock:
                # A stop, an upgrade hold or a Bridge shutdown that came while this start read its settings: no spawn.
                if managed.run_epoch != epoch or plugin_id in self._held_stopped:
                    raise _not_started(f"插件 {plugin_id} 在启动准备期间被停用、卸载或开始换版本，没有起进程")
                managed.pending_client = client
            client.set_notification_handler(lambda method, params: self._on_notification(plugin_id, method, params))
            client.set_request_handler(lambda method, params: self._on_request(plugin_id, method, params))
            client.set_exit_handler(lambda code: self._on_process_exit(plugin_id, client, code))
            client.set_write_timeout_handler(lambda reason: self._record_strike(plugin_id, reason))

            client.start(argv, cwd=cwd, env=child_env)
            init_params = {
                "protocol": plugin_rpc.PROTOCOL_VERSION,
                "plugin_id": plugin_id,
                "version": manifest.version,
                "data_dir": str(data_dir.resolve()),
                "config": config,
                "secrets": secrets_map,
                "connections": connections_payload,
                "host_capabilities": {"alerts": manifest.permissions.system_alerts},
            }
            if manifest.permissions.local_data:
                # A plugin that keeps local data may read Covey's own records beside it (the tasks it counts, say):
                # where they are, read-only by agreement; host_dirs can never name these folders.
                init_params["data_home"] = str(Path(self.paths.data_home).resolve())
                if self.paths.state_dir is not None:
                    init_params["state_dir"] = str(Path(self.paths.state_dir).resolve())
            init_resp = client.initialize(init_params, timeout=float(rt.ready_timeout_seconds))
        except BaseException as exc:
            try:
                if client is not None:
                    client.close(shutdown_grace=1.0, term_grace=1.0)
            except Exception as close_exc:  # noqa: BLE001 - the start's own error is the one that propagates
                LOG.warning("plugin %s: closing a failed start raised %s: %s", plugin_id, type(close_exc).__name__,
                            close_exc)
            sanitized = managed.log_ring.sanitize(str(exc))
            with managed.lock:
                managed.starting = False
                managed.pending_client = None
                # A stop during the handshake killed it on purpose: that is not a crash to back off from.
                if managed.run_epoch == epoch:
                    managed.client = None
                    managed.started_at = 0.0
                    managed.last_error = sanitized
                    self._record_crash_locked(managed, sanitized)
                managed.start_done.notify_all()
            self._persist_runtime()
            raise

        now = time.monotonic()
        auth_state = _normalize_auth_state(str(init_resp.get("auth_state", "")), manifest.auth is not None)
        with managed.lock:
            overtaken = managed.run_epoch != epoch or plugin_id in self._held_stopped
            if not overtaken:
                managed.starting = False
                managed.pending_client = None
                managed.client = client
                managed.started_mono = now
                managed.started_at = time.time()
                managed.last_activity_mono = now
                managed.last_ping_mono = now
                managed.strikes = 0
                managed.degraded = False
                if managed.stopping_intentionally:
                    # It reported its login gone while still handshaking (``_handle_auth_expired``): it stays stood
                    # down until a re-login, like a running plugin that says so.
                    managed.status = "needs_setup"
                else:
                    managed.auth_state = auth_state
                    managed.status = "running"
                    managed.last_error = ""
                if not client.is_alive:
                    # Gone between the handshake and here: its exit handler found no client of ours and stood aside.
                    managed.client = None
                    self._record_crash_locked(managed, "插件握手后立即退出")
                managed._touch()
                snap = managed.snapshot(now)
                managed.start_done.notify_all()
        if overtaken:
            # Closed before the waiters wake, so a start one of them makes next never runs beside this process.
            try:
                client.close(shutdown_grace=1.0, term_grace=1.0)
            finally:
                with managed.lock:
                    managed.starting = False
                    managed.pending_client = None
                    managed.start_done.notify_all()
            raise _not_started(f"插件 {plugin_id} 在启动握手期间被停用、卸载或开始换版本，已关掉刚起的进程")
        with self._lock:
            self._recent_clients.append(client)
            if len(self._recent_clients) > 64:
                self._recent_clients = self._recent_clients[-32:]
        self._persist_runtime()
        return snap

    def stop_plugin(self, plugin_id: str, *, mark_disabled: bool = False,
                    shutdown_grace: float = plugin_rpc.SHUTDOWN_GRACE_SECONDS,
                    term_grace: float = plugin_rpc.TERM_GRACE_SECONDS) -> dict[str, Any]:
        """Gracefully stop one plugin via 3-stage process-group cleanup."""
        managed = self.get_managed(plugin_id)
        with managed.lock:
            managed.run_epoch += 1
            managed.stopping_intentionally = True
            client = managed.client
            pending = managed.pending_client
            managed.client = None
            managed.started_at = 0.0
            managed.next_restart_at = 0.0
            managed.strikes = 0
            managed.status = "disabled" if mark_disabled else "stopped"
            managed._touch()
        if client is not None:
            client.close(shutdown_grace=shutdown_grace, term_grace=term_grace)
        if pending is not None:
            # A start still in its handshake: kill it now; that start sees the new epoch and gives up.
            pending.close(shutdown_grace=1.0, term_grace=1.0)
        self._persist_runtime()
        return managed.snapshot()

    def ensure_started(self, plugin_id: str, allow_disabled: bool = False) -> ManagedPlugin:
        """Demand-start an ``on_call`` (or stopped ``on_startup``) plugin and return its ``ManagedPlugin``."""
        managed = self.get_managed(plugin_id)
        with managed.lock:
            alive = managed.client is not None and managed.client.is_alive and managed.client.initialized
        if not alive:
            self.start_plugin(plugin_id, allow_disabled=allow_disabled)
        return managed

    def call(self, plugin_id: str, method: str, params: dict[str, Any] | None = None, *,
             timeout: float | None = None, allow_disabled: bool = False, is_write: bool = False) -> Any:
        """Invoke an RPC method on ``plugin_id``, demand-starting ``on_call`` plugins and tracking activity."""
        managed = self.ensure_started(plugin_id, allow_disabled=allow_disabled)
        now = time.monotonic()
        with managed.lock:
            if is_write and now < managed.rate_limit_until:
                wait_left = int(managed.rate_limit_until - now)
                raise plugin_rpc.PluginRpcError(
                    plugin_rpc.ERR_RATE_LIMITED,
                    f"插件 {plugin_id} 处于限流/风控冷却中（剩余约 {wait_left} 秒），写动作暂不可用",
                    kind="rate_limited",
                    data={"retry_after_seconds": wait_left},
                )
            client = managed.client
            if client is None:
                raise plugin_rpc.RpcClosedError(plugin_rpc.ERR_INTERNAL, f"插件 {plugin_id} 未运行", kind="closed")
            managed.in_flight += 1
            managed.last_activity_mono = now
        try:
            result = client.call(method, params or {}, timeout=timeout)
            with managed.lock:
                managed.strikes = 0
                managed.last_activity_mono = time.monotonic()
            return result
        except plugin_rpc.RpcTimeoutError as exc:
            self._record_strike(plugin_id, str(exc))
            raise
        except plugin_rpc.PluginRpcError as exc:
            self._handle_rpc_error(managed, exc)
            raise
        finally:
            with managed.lock:
                managed.in_flight = max(0, managed.in_flight - 1)
                managed.last_activity_mono = time.monotonic()

    def _handle_rpc_error(self, managed: ManagedPlugin, exc: plugin_rpc.PluginRpcError) -> None:
        if exc.code == plugin_rpc.ERR_AUTH_EXPIRED or exc.kind == "auth_expired":
            self._handle_auth_expired(managed, str(exc))
        elif exc.code == plugin_rpc.ERR_RATE_LIMITED or exc.kind in ("rate_limited", "risk_control"):
            cooldown = float(exc.retry_after_seconds or DEFAULT_RATE_LIMIT_COOLDOWN)
            with managed.lock:
                managed.degraded = True
                managed.rate_limit_until = time.monotonic() + cooldown
                managed.last_error = managed.log_ring.sanitize(str(exc))
                managed._touch()
            managed.log_ring.append(f"触发限流/风控冷却 {int(cooldown)}s，暂停写动作", source="host", level="warn")
            self._persist_runtime()

    def _handle_auth_expired(self, managed: ManagedPlugin, reason: str) -> None:
        clean_reason = managed.log_ring.sanitize(reason)
        managed.log_ring.append(f"登录态失效，停止自动重连并保留用户配置: {clean_reason}", source="host", level="warn")
        self._mark_connections_expired_and_alert(managed.plugin_id, clean_reason)
        with managed.lock:
            managed.next_restart_at = 0.0
            managed.last_error = clean_reason
            managed.stopping_intentionally = True
            if managed.status == "running":
                managed.status = "needs_setup"
            managed.auth_state = "expired"
            managed._touch()
        self._persist_runtime()

    def _mark_connections_expired_and_alert(self, plugin_id: str, reason: str) -> None:
        owned, _ = plugin_store.connections_for_plugin(self.paths, plugin_id)
        if not owned:
            self._emit_alert(plugin_id, "auth_expired", f"插件 {plugin_id} 登录已失效，请重新登录（配置已保留）")
            return
        now_ts = time.time()
        for conn in owned:
            cid = str(conn["id"])
            plugin_store.set_connection_auth_state(self.paths, cid, "expired")
            epoch = int(conn.get("auth_epoch", 0))
            last_alert_epoch = int(conn.get("last_alert_epoch", -1))
            last_alert_iso = str(conn.get("last_alert_at", ""))
            cooldown_ok = True
            if last_alert_iso:
                from covey.core.state import epoch_seconds
                last_ts = epoch_seconds(last_alert_iso)
                if last_ts is not None and (now_ts - last_ts) < AUTH_ALERT_COOLDOWN_SECONDS:
                    cooldown_ok = False
            if last_alert_epoch < epoch and cooldown_ok:
                plugin_store.mark_connection_alerted(self.paths, cid, epoch)
                self._emit_alert(
                    plugin_id,
                    "auth_expired",
                    f"账号连接 {conn.get('display_name') or cid} 登录态已失效，请重新登录（所有配置已保留）: {reason}",
                )

    def _record_strike(self, plugin_id: str, reason: str) -> None:
        managed = self.get_managed(plugin_id)
        should_kill = False
        with managed.lock:
            managed.strikes += 1
            count = managed.strikes
            client = managed.client
            if count >= STRIKES_TO_KILL and client is not None:
                should_kill = True
                managed.client = None
        managed.log_ring.append(f"健康打击 {count}/{STRIKES_TO_KILL}: {reason}", source="host", level="warn")
        if should_kill and client is not None:
            managed.log_ring.append("连续 3 次健康打击，触发强杀并计入崩溃重启", source="host", level="error")
            client.close(shutdown_grace=1.0, term_grace=1.0)
            with managed.lock:
                self._record_crash_locked(managed, f"连续 {STRIKES_TO_KILL} 次超时强杀: {reason}")
            self._persist_runtime()

    def _record_crash_locked(self, managed: ManagedPlugin, reason: str) -> None:
        now = time.monotonic()
        managed.started_at = 0.0
        managed.crash_times.append(now)
        cutoff = now - self.crash_window_seconds
        while managed.crash_times and managed.crash_times[0] < cutoff:
            managed.crash_times.popleft()
        managed.last_error = managed.log_ring.sanitize(reason)
        managed._touch()
        if len(managed.crash_times) >= self.circuit_break_crashes:
            managed.circuit_open = True
            managed.status = "error_paused"
            managed.next_restart_at = 0.0
            managed.log_ring.append(
                f"10 分钟内连续崩溃 {len(managed.crash_times)} 次，已自动熔断暂停",
                source="host",
                level="error",
            )
            self._emit_alert(
                managed.plugin_id,
                "circuit_open",
                f"插件 {managed.plugin_id} 在 10 分钟内连续崩溃 {len(managed.crash_times)} 次已自动熔断暂停：{managed.last_error}",
            )
            return
        delay = float(self.backoff_schedule[min(managed.backoff_index, len(self.backoff_schedule) - 1)])
        managed.backoff_index = min(managed.backoff_index + 1, len(self.backoff_schedule) - 1)
        managed.status = "error"
        managed.next_restart_at = now + delay
        managed.log_ring.append(f"将在 {delay:.0f}s 后退避重启", source="host", level="warn")

    def _on_process_exit(self, plugin_id: str, client: plugin_rpc.PluginRpcClient, exit_code: int | None) -> None:
        managed = self.get_managed(plugin_id)
        with managed.lock:
            if managed.client is not client:
                return
            managed.client = None
            managed.started_at = 0.0
            intentional = managed.stopping_intentionally
            managed.stopping_intentionally = False
            managed._touch()
        if intentional:
            self._persist_runtime()
            return
        if exit_code == plugin_rpc.EXIT_AUTH:
            self._handle_auth_expired(managed, "插件以退出码 3 报告登录态失效")
            return
        with managed.lock:
            self._record_crash_locked(managed, f"插件异常退出（code={exit_code}）")
        self._persist_runtime()

    def _on_notification(self, plugin_id: str, method: str, params: dict[str, Any]) -> None:
        managed = self.get_managed(plugin_id)
        with managed.lock:
            managed.last_activity_mono = time.monotonic()
        if method == "channel.status":
            state = str(params.get("state", ""))
            detail = str(params.get("detail", ""))
            if state == "needs_auth":
                self._handle_auth_expired(managed, detail or "渠道报告登录态失效")
            elif state == "rate_limited":
                retry_after = float(params.get("retry_after_seconds") or DEFAULT_RATE_LIMIT_COOLDOWN)
                with managed.lock:
                    managed.degraded = True
                    managed.rate_limit_until = time.monotonic() + retry_after
                    managed.last_error = managed.log_ring.sanitize(detail)
                    managed._touch()
                self._persist_runtime_later()
            elif state == "connected":
                with managed.lock:
                    managed.degraded = False
                    managed.rate_limit_until = 0.0
                    managed.last_error = ""
                    managed._touch()
                self._persist_runtime_later()
        elif method == "plugin.status":
            # What a background plugin says of what it watches: shown on its row (status line, red dot) until it says again.
            state = str(params.get("state", ""))
            if state in ("ok", "degraded", "error"):
                summary = managed.log_ring.sanitize(str(params.get("summary") or ""))
                with managed.lock:
                    managed.report = {
                        "state": state,
                        "summary": summary if len(summary) <= 120 else summary[:119] + "…",
                        "attention": params.get("attention") is True or state == "error",
                    }
                    managed._touch()
                self._persist_runtime_later()
        handler = self._notification_handler
        if handler is not None:
            handler(plugin_id, method, params)
        with self._lock:
            listeners = list(self._notification_listeners)
        for listener in listeners:
            try:
                listener(plugin_id, method, params)
            except Exception as exc:  # noqa: BLE001 - isolate plugin notification listener failures
                LOG.warning("plugin %s notification listener failed (%s): %s", plugin_id, method, exc)

    def _on_request(self, plugin_id: str, method: str, params: dict[str, Any]) -> Any:
        managed = self.get_managed(plugin_id)
        with managed.lock:
            managed.last_activity_mono = time.monotonic()
        handler = self._request_handler
        if handler is None:
            raise plugin_rpc.PluginRpcError(plugin_rpc.ERR_METHOD_NOT_FOUND, f"host method not supported: {method}")
        return handler(plugin_id, method, params)

    def reset_circuit(self, plugin_id: str) -> dict[str, Any]:
        """Clear circuit breaker and backoff counters so a user can restart a paused plugin."""
        managed = self.get_managed(plugin_id)
        with managed.lock:
            managed.circuit_open = False
            managed.crash_times.clear()
            managed.backoff_index = 0
            managed.strikes = 0
            managed.next_restart_at = 0.0
            if managed.status == "error_paused":
                managed.status = "stopped"
            managed._touch()
        self._persist_runtime()
        return managed.snapshot()

    def _check_declarative_settings(
        self,
        plugin_id: str,
        record: dict[str, Any],
        manifest: plugin_manifest.Manifest,
        managed: ManagedPlugin,
        candidate_config: dict[str, Any],
        candidate_secrets: dict[str, str] | None,
        timeout: float,
        extra_secrets: list[str],
    ) -> dict[str, Any]:
        spec = manifest.settings_check
        cmd = spec.command
        args = spec.args
        env_mapping = spec.env_from_config
        if not cmd:
            if manifest.acp_agent is not None:
                cmd = manifest.acp_agent.entry
                args = ("--check",)
                env_mapping = manifest.acp_agent.env_from_config
            elif manifest.quota_source is not None:
                cmd = manifest.quota_source.command
                args = ("--check",)
                env_mapping = manifest.quota_source.env_from_config
            else:
                return {"ok": True, "skipped": True, "message": ""}

        version = str(record.get("current_version", "")).strip()
        version_dir = self.paths.plugin_version_dir(plugin_id, version).resolve()
        venv_name = str(record.get("venv_name", "")).strip()
        venv_dir: Path | None = None
        if venv_name and "/" not in venv_name and "\\" not in venv_name and ".." not in Path(venv_name).parts:
            install_root = self.paths.plugin_install_root(plugin_id).resolve()
            candidate_venv = (install_root / venv_name).resolve()
            if candidate_venv.is_relative_to(install_root) and candidate_venv.is_dir():
                venv_dir = candidate_venv

        try:
            argv = plugin_manifest.resolve_plugin_command(cmd, args, version_dir, venv_dir)
        except (ValueError, plugin_manifest.ManifestError, OSError) as exc:
            clean = managed.log_ring.sanitize(f"无法解析配置校验命令: {exc}", extra_secrets=extra_secrets)
            return {"ok": False, "skipped": False, "message": clean}

        env_pairs = plugin_manifest.resolve_plugin_env(env_mapping, candidate_config, manifest.configuration())
        child_env = {**os.environ, **dict(env_pairs)}
        payload_bytes = json.dumps(
            {"config": candidate_config, "secrets": candidate_secrets or {}},
            ensure_ascii=False,
        ).encode("utf-8")
        try:
            proc = subprocess.Popen(
                list(argv),
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                start_new_session=True,
                cwd=str(version_dir),
                env=child_env,
            )
        except OSError as exc:
            clean = managed.log_ring.sanitize(f"无法启动配置校验进程: {exc}", extra_secrets=extra_secrets)
            return {"ok": False, "skipped": False, "message": clean}

        try:
            raw_out, raw_err = proc.communicate(input=payload_bytes, timeout=timeout)
        except subprocess.TimeoutExpired:
            kill_group(proc.pid)
            proc.communicate()
            return {"ok": False, "skipped": False, "message": f"配置校验超过 {int(timeout)} 秒未返回结果"}

        out_text = raw_out[:MAX_SETTINGS_CHECK_BYTES].decode("utf-8", errors="replace").strip()
        err_text = raw_err[:MAX_SETTINGS_CHECK_BYTES].decode("utf-8", errors="replace").strip()
        parsed: Any = None
        if out_text:
            try:
                parsed = json.loads(out_text)
            except ValueError:
                for line in reversed(out_text.splitlines()):
                    stripped = line.strip()
                    if not stripped:
                        continue
                    try:
                        parsed = json.loads(stripped)
                        break
                    except ValueError:
                        continue

        if isinstance(parsed, dict) and isinstance(parsed.get("ok"), bool):
            ok = parsed["ok"] is True and str(parsed.get("status", "")).lower() != "error"
            msg = str(parsed.get("message", "") or "").strip()
            warning = str(parsed.get("warning", "") or "").strip()
            if warning and warning not in msg:
                msg = f"{msg}（{warning}）" if msg else warning
            if not ok and not msg:
                msg = "配置校验未通过"
            return {
                "ok": ok,
                "skipped": False,
                "message": managed.log_ring.sanitize(msg, extra_secrets=extra_secrets),
                "warning": managed.log_ring.sanitize(warning, extra_secrets=extra_secrets) if warning else "",
            }

        if proc.returncode == 0:
            return {"ok": False, "skipped": False, "message": "配置校验返回格式错误"}
        detail = err_text.splitlines()[-1] if err_text else (out_text.splitlines()[-1] if out_text else "")
        raw_msg = detail or f"配置校验失败（退出码 {proc.returncode}）"
        return {"ok": False, "skipped": False, "message": managed.log_ring.sanitize(raw_msg, extra_secrets=extra_secrets)}

    def check_settings(
        self,
        plugin_id: str,
        candidate_config: dict[str, Any],
        candidate_secrets: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Run rate-limited (6/min, <=15s timeout) ``settings.check`` RPC or short-lived probe with redacted feedback."""
        managed = self.get_managed(plugin_id)
        record, manifest = self._load_plugin_meta(plugin_id)
        if not manifest.settings_check.enabled:
            return {"ok": True, "skipped": True, "message": ""}
        if (
            manifest.is_declarative_only
            and not manifest.settings_check.command
            and manifest.acp_agent is None
            and manifest.quota_source is None
        ):
            return {"ok": True, "skipped": True, "message": ""}
        now = time.monotonic()
        with managed.lock:
            cutoff = now - SETTINGS_CHECK_WINDOW_SECONDS
            while managed.settings_check_times and managed.settings_check_times[0] < cutoff:
                managed.settings_check_times.popleft()
            if len(managed.settings_check_times) >= SETTINGS_CHECK_MAX_PER_MIN:
                raise plugin_rpc.PluginRpcError(
                    plugin_rpc.ERR_RATE_LIMITED,
                    f"配置连通性校验过于频繁（每分钟上限 {SETTINGS_CHECK_MAX_PER_MIN} 次），请稍后再试",
                    kind="rate_limited",
                )
            managed.settings_check_times.append(now)

        extra_secrets: list[str] = [v for v in (candidate_secrets or {}).values() if isinstance(v, str)]
        timeout = float(min(manifest.settings_check.timeout_seconds, plugin_manifest.MAX_SETTINGS_CHECK_TIMEOUT))
        if manifest.is_declarative_only:
            return self._check_declarative_settings(
                plugin_id,
                record,
                manifest,
                managed,
                candidate_config,
                candidate_secrets,
                timeout,
                extra_secrets,
            )
        try:
            resp = self.call(
                plugin_id,
                "settings.check",
                {"config": candidate_config, "secrets": candidate_secrets or {}},
                timeout=timeout,
            )
        except plugin_rpc.PluginRpcError as exc:
            clean = managed.log_ring.sanitize(str(exc), extra_secrets=extra_secrets)
            return {"ok": False, "skipped": False, "message": clean}

        if isinstance(resp, dict) and resp.get("ok") is True:
            # A check that passed with a reminder (``warning``): the owner reads it beside 已保存, it is not dropped.
            warning = str(resp.get("warning") or "").strip()
            return {
                "ok": True,
                "skipped": False,
                "message": managed.log_ring.sanitize(str(resp.get("message", "")), extra_secrets=extra_secrets),
                "warning": managed.log_ring.sanitize(warning, extra_secrets=extra_secrets) if warning else "",
            }
        raw_msg = str(resp.get("message", "配置校验未通过")) if isinstance(resp, dict) else "配置校验返回格式错误"
        return {"ok": False, "skipped": False, "message": managed.log_ring.sanitize(raw_msg, extra_secrets=extra_secrets)}

    def broadcast_connection_resumed(self, connection_id: str) -> list[str]:
        """Notify the owner and shared plugins that ``connection_id`` has been re-authenticated."""
        conn = plugin_store.get_connection(self.paths, connection_id)
        if conn is None:
            return []
        targets = [str(conn["owner_plugin_id"]), *[str(p) for p in (conn.get("shared_with") or ())]]
        notified: list[str] = []
        conn_secrets = plugin_secrets.read_connection_secrets(self.paths, connection_id)
        for pid in dict.fromkeys(targets):
            managed = self.get_managed(pid)
            with managed.lock:
                managed.auth_state = "signed_in"
                managed.backoff_index = 0
                managed.crash_times.clear()
                managed.circuit_open = False
                client = managed.client
                manifest = managed.manifest
                if managed.status == "needs_setup":
                    # Login expiry stood the plugin down on purpose (no restart, no heartbeat); signed in again,
                    # a crash from here on is a crash again.
                    managed.stopping_intentionally = False
                    alive = client is not None and client.is_alive and client.initialized
                    managed.status = "running" if alive else "stopped"
                managed._touch()
            if manifest is not None:
                secrets_map = plugin_secrets.read_plugin_secrets(self.paths, pid) if manifest.secrets else {}
                self._refresh_redactor(managed, secrets_map, {connection_id: {"credentials": conn_secrets}})
            if client is not None and client.is_alive and client.initialized:
                try:
                    client.notify(
                        "connection.resumed",
                        {
                            "connection_id": connection_id,
                            "provider": conn.get("provider", ""),
                            "auth_epoch": int(conn.get("auth_epoch", 0)),
                            "credentials": conn_secrets,
                        },
                    )
                    notified.append(pid)
                except plugin_rpc.PluginRpcError as exc:
                    managed.log_ring.append(f"推送重登恢复事件失败: {exc}", source="host", level="warn")
            else:
                record = plugin_store.get_installed(self.paths, pid)
                if record is not None and record.get("enabled") and record.get("activation") == "on_startup":
                    try:
                        self.start_plugin(pid)
                        notified.append(pid)
                    except Exception as exc:  # noqa: BLE001
                        managed.log_ring.append(f"重登后自动唤醒失败: {exc}", source="host", level="warn")
        self._persist_runtime()
        return notified

    def _reconcile_registry_changes(self) -> None:
        """Detect out-of-process edits to ``registry.json`` (e.g. CLI install/disable/uninstall) and reconcile."""
        try:
            sig = self._read_registry_stat()
        except OSError:
            return
        with self._lock:
            if sig == self._registry_sig:
                return
            known = dict(self._known_registry)
            busy_in_proc = set(self._in_progress_ops)

        if sig is None:
            raw_plugins: dict[str, Any] = {}
        else:
            try:
                data = read_for_write(self.paths.registry_file, expect=dict)
            except OSError as exc:
                LOG.warning("registry.json unreadable during reconcile; skipping tick: %s", exc)
                return
            plugins_obj = data.get("plugins") if isinstance(data, dict) else None
            if plugins_obj is None:
                raw_plugins = {}
            elif isinstance(plugins_obj, dict):
                raw_plugins = plugins_obj
            else:
                LOG.warning("registry.json plugins field invalid during reconcile; skipping tick")
                return

        current_map: dict[str, _REGISTRY_ENTRY_FIELDS] = {
            str(pid): _registry_entry_state(rec)
            for pid, rec in raw_plugins.items()
            if isinstance(rec, dict)
        }
        try:
            active_op_pids = {
                str(op.get("plugin_id") or "")
                for op in plugin_ops.list_ops(self.paths)
                if op.get("state") == "running"
            }
        except OSError as exc:
            LOG.warning("failed to inspect ops.json during reconcile: %s", exc)
            active_op_pids = set()

        events: list[tuple[str, str]] = []
        skipped_busy = False
        changed_runtime = False

        for pid in sorted(set(known) | set(current_map)):
            old = known.get(pid)
            new = current_map.get(pid)
            if old == new:
                continue
            with self._lock:
                if pid in self._in_progress_ops or pid in busy_in_proc or pid in active_op_pids:
                    skipped_busy = True
                    continue

            if new is None:
                self.clear_plugin(pid)
                known.pop(pid, None)
                events.append(("uninstalled", pid))
                changed_runtime = True
                continue

            new_enabled, _, new_rt_kind, new_activation, _, _ = new
            if old is not None and old[0] and not new_enabled:
                self.stop_plugin(pid, mark_disabled=True)
                known[pid] = new
                events.append(("disabled", pid))
                changed_runtime = True
                continue

            if not new_enabled:
                managed = self.get_managed(pid)
                with managed.lock:
                    managed.status = "disabled"
                    managed._touch()
                known[pid] = new
                changed_runtime = True
                continue

            # Newly installed+enabled, re-enabled, or version/runtime changed while enabled.
            if old is not None and old[0]:
                self.stop_plugin(pid)
            self.reset_circuit(pid)
            if new_rt_kind == "declarative":
                managed = self.get_managed(pid)
                with managed.lock:
                    managed.status = "running"
                    managed.auth_state = "none"
                    managed.last_error = ""
                    managed._touch()
            elif new_activation == "on_startup":
                try:
                    self.start_plugin(pid)
                except Exception as exc:  # noqa: BLE001 - isolate broken external install
                    LOG.warning("registry reconcile failed to start plugin %s: %s", pid, exc)
            else:
                managed = self.get_managed(pid)
                with managed.lock:
                    managed.status = "stopped"
                    managed._touch()
            known[pid] = new
            events.append(("enabled", pid))
            changed_runtime = True

        with self._lock:
            self._known_registry = known
            if not skipped_busy:
                self._registry_sig = sig
        if changed_runtime:
            self._persist_runtime()

        handler = self._registry_change_handler
        if handler is not None:
            for event, pid in events:
                try:
                    handler(event, pid)
                except Exception as exc:  # noqa: BLE001 - isolate lifecycle listener errors
                    LOG.warning("registry change handler failed for %s (%s): %s", pid, event, exc)

    def tick_once(self, now: float | None = None) -> None:
        """Run one supervisor maintenance pass: registry reconcile, healthy reset, idle reclaim, heartbeat and backoff."""
        self._reconcile_registry_changes()
        ts = time.monotonic() if now is None else now
        with self._lock:
            managed_list = list(self._plugins.values())

        for managed in managed_list:
            with managed.lock:
                client = managed.client
                manifest = managed.manifest
                status = managed.status
                in_flight = managed.in_flight
                started_mono = managed.started_mono
                last_act = managed.last_activity_mono
                last_ping = managed.last_ping_mono
                next_restart = managed.next_restart_at
                circuit_open = managed.circuit_open
                auth_state = managed.auth_state

            # 1. Reset crash backoff after 60s of healthy uptime.
            if client is not None and client.is_alive and status == "running":
                if started_mono > 0 and (ts - started_mono) >= self.healthy_reset_seconds:
                    with managed.lock:
                        if managed.backoff_index > 0 or managed.crash_times:
                            managed.backoff_index = 0
                            managed.crash_times.clear()

            # 2. Idle reclaim for on_call plugins (default 600s).
            if (client is not None and client.is_alive and manifest is not None and manifest.runtime is not None
                    and manifest.runtime.activation == "on_call" and in_flight == 0):
                idle_limit = float(manifest.runtime.idle_timeout_seconds)
                if (ts - last_act) >= idle_limit:
                    managed.log_ring.append(f"空闲达 {int(idle_limit)}s，按需回收子进程", source="host", level="info")
                    self.stop_plugin(managed.plugin_id)
                    continue

            # 3. Periodic ping heartbeat for running plugins.
            if client is not None and client.is_alive and status == "running" and (ts - last_ping) >= self.ping_interval:
                with managed.lock:
                    managed.last_ping_mono = ts
                try:
                    client.call("ping", {}, timeout=self.ping_timeout)
                    with managed.lock:
                        managed.strikes = 0
                except plugin_rpc.RpcTimeoutError as exc:
                    self._record_strike(managed.plugin_id, str(exc))
                except plugin_rpc.PluginRpcError as exc:
                    managed.log_ring.append(f"ping 出错: {exc}", source="host", level="warn")

            # 4. Backoff restart for crashed on_startup plugins.
            if (client is None and status == "error" and not circuit_open and auth_state != "expired"
                    and next_restart > 0 and ts >= next_restart):
                record = plugin_store.get_installed(self.paths, managed.plugin_id)
                if record is not None and record.get("enabled") and record.get("activation") == "on_startup":
                    try:
                        self.start_plugin(managed.plugin_id)
                    except Exception as exc:  # noqa: BLE001
                        LOG.debug("plugin %s backoff restart failed: %s", managed.plugin_id, exc)

    def start_background_monitor(self) -> None:
        """Start the daemon thread that runs ``tick_once`` periodically."""
        with self._lock:
            if self._monitor_thread is not None and self._monitor_thread.is_alive():
                return
            self._stop_event.clear()
            thread = threading.Thread(target=self._monitor_loop, name="plugin-supervisor", daemon=True)
            self._monitor_thread = thread
            thread.start()

    def _monitor_loop(self) -> None:
        while not self._stop_event.wait(timeout=self.tick_interval):
            try:
                self.tick_once()
            except Exception as exc:  # noqa: BLE001
                LOG.warning("plugin supervisor tick failed: %s", exc)

    def start_all_on_startup(self, background: bool = True) -> None:
        """Start all enabled ``on_startup`` plugins asynchronously so Bridge startup is never blocked."""
        self._snapshot_registry_baseline()
        self.start_background_monitor()

        def launch_all() -> None:
            for plugin_id, record in sorted(plugin_store.read_registry(self.paths).items()):
                if not record.get("enabled"):
                    managed = self.get_managed(plugin_id)
                    with managed.lock:
                        managed.status = "disabled"
                        managed._touch()
                    continue
                if record.get("activation") == "on_startup":
                    try:
                        self.start_plugin(plugin_id)
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("on_startup plugin %s failed to start: %s", plugin_id, exc)
                else:
                    managed = self.get_managed(plugin_id)
                    with managed.lock:
                        managed.status = "running" if record.get("runtime_kind") == "declarative" else "stopped"
                        managed._touch()
            self._persist_runtime()

        if background:
            threading.Thread(target=launch_all, name="plugin-startup", daemon=True).start()
        else:
            launch_all()

    def stop_all(self, max_workers: int = STOP_MAX_WORKERS, total_timeout: float = STOP_TOTAL_TIMEOUT) -> dict[str, bool]:
        """Stop all running plugins in parallel (bounded by ``max_workers`` and ``total_timeout``)."""
        self._stop_event.set()
        with self._lock:
            running_ids = [
                pid for pid, m in self._plugins.items()
                if (m.client is not None and m.client.is_alive) or m.starting
            ]
            recent = list(self._recent_clients)
            self._recent_clients.clear()
        results: dict[str, bool] = {}
        deadline = time.monotonic() + total_timeout
        if running_ids:
            workers = max(1, min(max_workers, len(running_ids)))
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = {
                    pool.submit(self.stop_plugin, pid, shutdown_grace=min(5.0, total_timeout / 2),
                                term_grace=min(5.0, total_timeout / 2)): pid
                    for pid in running_ids
                }
                for fut, pid in futures.items():
                    left = max(0.1, deadline - time.monotonic())
                    try:
                        fut.result(timeout=left)
                        results[pid] = True
                    except Exception as exc:  # noqa: BLE001
                        LOG.warning("failed stopping plugin %s within budget: %s", pid, exc)
                        results[pid] = False
        for client in recent:
            left = deadline - time.monotonic()
            if left <= 0:
                break
            client.join_threads(timeout=min(1.0, left))
        # The stopped plugins' last lines on disk within what is left of the budget; the process's exit waits again.
        plugin_logs.flush(min(plugin_logs.FLUSH_SECONDS, max(0.0, deadline - time.monotonic())))
        self._persist_runtime()
        self._closed = True
        return results

    def all_snapshots(self) -> dict[str, dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            items = list(self._plugins.items())
        return {pid: managed.snapshot(now) for pid, managed in items}

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        """Compact bounded health dict for ``app/health.py`` (never downgrades core Bridge status)."""
        out: dict[str, dict[str, Any]] = {}
        for pid, snap in self.all_snapshots().items():
            err = str(snap.get("last_error", ""))
            short_err = (err[:117] + "…") if len(err) > 120 else err
            out[pid] = {
                "state": snap["status"],
                "auth_state": snap["auth_state"],
                "failures": snap["crash_count_10m"],
                "circuit_open": snap["circuit_open"],
                "last_error_short": short_err,
            }
        return out

    def clear_plugin(self, plugin_id: str) -> None:
        """Stop, clear secret redactor fingerprints and remove in-memory state for an uninstalled plugin."""
        self.stop_plugin(plugin_id)
        with self._lock:
            managed = self._plugins.pop(plugin_id, None)
        if managed is not None:
            managed.log_ring.clear_secrets()
        self._persist_runtime()


def list_active_pids(supervisor: PluginSupervisor) -> list[int]:
    """Return live child PIDs managed by ``supervisor`` (useful for diagnostics and tests)."""
    pids: list[int] = []
    with supervisor._lock:
        for managed in supervisor._plugins.values():
            if managed.client is not None and managed.client.process is not None and managed.client.is_alive:
                pids.append(managed.client.process.pid)
    return pids
