"""High-level PluginManager coordinating store, secrets, markets, supervisor, auth flow and startup reconciliation.

Designed to be attached as a lazy part of the Bridge without touching ``app/unified.py`` startup in this step.
Also exposes ``PluginStaticView`` for ``task_runner=True`` processes so per-turn runners read static manifests
and ``active-skills/`` with zero child process spawns.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from pathlib import Path
import threading
from typing import Any

from covey.app.plugins.auth_flow import AuthFlowManager
from covey.app.plugins.supervisor import PluginSupervisor
from covey.core import (
    extensions,
    plugin_catalog,
    plugin_gateways,
    plugin_inject,
    plugin_manifest,
    plugin_market,
    plugin_ops,
    plugin_rpc,
    plugin_secrets,
    plugin_store,
)

LOG = logging.getLogger(__name__)

UPGRADE_OBSERVE_SECONDS = 35.0
ON_CALL_PROBE_TIMEOUT = 10.0

PluginStaticView = plugin_inject.PluginStaticView


class PluginManager:
    """Central backend coordinator for installed plugins, dual markets, multi-step login and runtime health."""

    def __init__(
        self,
        paths: plugin_store.PluginPaths,
        *,
        covey_version: str = plugin_market.DEFAULT_COVEY_VERSION,
        repo_root: Path = extensions.ROOT,
        supervisor: PluginSupervisor | None = None,
    ):
        self.paths = paths
        self.covey_version = covey_version
        self.repo_root = repo_root
        self.supervisor = supervisor or PluginSupervisor(paths, covey_version=covey_version)
        self.supervisor.set_registry_change_handler(self._emit_lifecycle)
        self.auth = AuthFlowManager(paths, self.supervisor)
        self._lifecycle_lock = threading.RLock()
        self._lifecycle_listeners: list[Callable[[str, str], None]] = []

    def add_lifecycle_listener(self, listener: Callable[[str, str], None]) -> None:
        """Register a ``(event, plugin_id)`` listener for enable/disable/uninstall/install/rollback transitions."""
        with self._lifecycle_lock:
            if listener not in self._lifecycle_listeners:
                self._lifecycle_listeners.append(listener)

    def remove_lifecycle_listener(self, listener: Callable[[str, str], None]) -> None:
        with self._lifecycle_lock:
            if listener in self._lifecycle_listeners:
                self._lifecycle_listeners.remove(listener)

    def _emit_lifecycle(self, event: str, plugin_id: str) -> None:
        with self._lifecycle_lock:
            listeners = list(self._lifecycle_listeners)
        for listener in listeners:
            try:
                listener(event, plugin_id)
            except Exception as exc:  # noqa: BLE001 - isolate lifecycle listeners from plugin operations
                LOG.warning("plugin %s lifecycle listener failed (%s): %s", plugin_id, event, exc)

    def reconcile_on_startup(self) -> dict[str, Any]:
        """Reconcile interrupted uninstalls, orphaned ops, expired previews, bundled caches, auth and runtime records."""
        plugin_store.ensure_layout(self.paths)
        uninstalls = plugin_market.reconcile_uninstalls(self.paths)
        settled_ops = plugin_ops.reconcile_ops_on_startup(self.paths)
        expired_previews = plugin_market.cleanup_expired_previews(self.paths)
        bundled_markets = plugin_market.refresh_bundled_markets(self.paths)
        self.auth.clear_temp_state_on_startup()
        reset_runtime = self.supervisor.reconcile_runtime_on_startup()
        skills = plugin_store.rebuild_active_skills(self.paths)
        return {
            "uninstalls": uninstalls,
            "settled_ops": len(settled_ops),
            "expired_previews": expired_previews,
            "refreshed_bundled_markets": sum(1 for item in bundled_markets if item.get("updated")),
            "reset_runtime": reset_runtime,
            "skills_count": len(skills["skills"]),
        }

    def start(self, background: bool = True) -> dict[str, Any]:
        """Reconcile disk state and launch enabled ``on_startup`` plugins asynchronously."""
        report = self.reconcile_on_startup()
        self.supervisor.start_all_on_startup(background=background)
        return report

    def close(self) -> dict[str, bool]:
        """Stop all running plugins cleanly within the Bridge shutdown budget."""
        return self.supervisor.stop_all()

    def preview_install(self, target: str, market_id: str = "", include_official: bool = True) -> dict[str, Any]:
        """Step 1: verify package SHA-256, manifest and permissions into a staged plan."""
        return plugin_market.preview_install(
            self.paths,
            target,
            market_id=market_id,
            covey_version=self.covey_version,
            include_official=include_official,
        )

    def _settle_op(
        self,
        op_id: str,
        outcome: tuple[str, str, str, bool] | None,
        before_finish: Callable[[], None] | None,
    ) -> None:
        """Release caller-side exclusivity before marking ``op_id`` terminal in ``ops.json``."""
        if before_finish is not None:
            before_finish()
        if outcome is not None:
            state, error, next_action, retryable = outcome
            plugin_ops.finish_op(
                self.paths,
                op_id,
                state,
                error=error,
                next_action=next_action,
                retryable=retryable,
            )

    def commit_install(
        self,
        plan_id: str,
        plan_hash: str,
        *,
        risk_acknowledged: bool = False,
        enable_after: bool = True,
        install_deps: bool = True,
        observe_seconds: float = UPGRADE_OBSERVE_SECONDS,
        op_run_id: str | None = None,
        on_step: Callable[[], None] | None = None,
        before_finish: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Step 2: commit a previewed install or upgrade with health verification and auto-rollback on upgrade."""
        stage_root = self.paths.staging_dir / plan_id
        from covey.core.state import read_object
        plan = read_object(stage_root / "plan.json")
        plugin_id = str(plan.get("plugin_id", "unknown"))
        is_upgrade = bool(plan.get("is_upgrade", False))
        kind = "upgrade" if is_upgrade else "install"
        if op_run_id is None:
            op = plugin_ops.start_op(self.paths, plugin_id, kind, ("stop", "install", "start"))
            op_id = str(op["op_run_id"])
            own_op = True
        else:
            op_id = op_run_id
            own_op = False

        outcome: tuple[str, str, str, bool] | None = None
        try:
            with self.supervisor.suspend_reconcile(plugin_id):
                was_enabled = False
                ran_before = self._running_package(plugin_id) if is_upgrade else None
                try:
                    with self.supervisor.hold_stopped(plugin_id):
                        if is_upgrade:
                            prev_rec = plugin_store.get_installed(self.paths, plugin_id)
                            was_enabled = bool(prev_rec and prev_rec.get("enabled"))
                            plugin_ops.update_step(self.paths, op_id, "stop", "running")
                            self.supervisor.stop_plugin(plugin_id)
                            plugin_ops.update_step(self.paths, op_id, "stop", "done")
                        elif own_op:
                            plugin_ops.update_step(self.paths, op_id, "stop", "skipped")

                        plugin_ops.update_step(self.paths, op_id, "install", "running")
                        if on_step is not None:
                            on_step()
                        result = plugin_market.commit_install(
                            self.paths,
                            plan_id,
                            plan_hash,
                            risk_acknowledged=risk_acknowledged,
                            enable_after=was_enabled if is_upgrade else enable_after,
                            install_deps=install_deps,
                        )
                except Exception as exc:  # noqa: BLE001
                    err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                    plugin_ops.update_step(self.paths, op_id, "install", "failed", error=err_text)
                    self._restart_after_failed_op(plugin_id, ran_before)
                    self.supervisor.record_registry_state(plugin_id)
                    outcome = ("failed", err_text, "", True)
                    raise
                plugin_ops.update_step(self.paths, op_id, "install", "done")

                record = result["record"]
                needs_login = result.get("next_action") == "auth"
                activation = str(record.get("activation", "on_call"))
                should_start = (
                    bool(record.get("enabled"))
                    and not needs_login
                    and record.get("runtime_kind") != "declarative"
                    and (is_upgrade or activation == "on_startup")
                )

                if not should_start:
                    if record.get("enabled") and record.get("runtime_kind") == "declarative":
                        managed = self.supervisor.get_managed(plugin_id)
                        with managed.lock:
                            managed.status = "running"
                            managed.auth_state = "none"
                            managed.last_error = ""
                    plugin_ops.update_step(self.paths, op_id, "start", "skipped")
                    self.supervisor.record_registry_state(plugin_id)
                    if record.get("enabled"):
                        self._emit_lifecycle("enabled", plugin_id)
                    outcome = ("succeeded", "", result.get("next_action", ""), False)
                    return {**result, "op_run_id": op_id, "rolled_back": False}

                plugin_ops.update_step(self.paths, op_id, "start", "running")
                if on_step is not None:
                    on_step()
                verified = True
                try:
                    if is_upgrade:
                        verified = self._verify_upgraded_plugin(plugin_id, activation, observe_seconds=observe_seconds)
                    else:
                        self.supervisor.start_plugin(plugin_id)
                except Exception as exc:  # noqa: BLE001
                    err_msg = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                    if is_upgrade and not (plugin_store.get_installed(self.paths, plugin_id) or {}).get("enabled"):
                        verified = False
                    else:
                        plugin_ops.update_step(self.paths, op_id, "start", "failed", error=err_msg)
                        if is_upgrade and record.get("previous_version"):
                            rb = self._auto_rollback_upgrade(plugin_id, was_enabled=was_enabled)
                            outcome = (
                                "failed",
                                f"新版本健康检查失败，已自动回滚至 {rb['current_version']}：{err_msg}",
                                "",
                                False,
                            )
                            return {
                                "ok": False,
                                "plugin_id": plugin_id,
                                "rolled_back": True,
                                "current_version": rb["current_version"],
                                "skipped_versions": rb["skipped_versions"],
                                "error": err_msg,
                                "op_run_id": op_id,
                            }
                        self.supervisor.record_registry_state(plugin_id)
                        outcome = ("failed", err_msg, "", True)
                        raise
                if not verified:
                    # The owner stopped or disabled it while the new version was being watched. That stop is
                    # theirs, not a verdict on the version: the upgrade stands, nothing is rolled back or skipped.
                    plugin_ops.update_step(self.paths, op_id, "start", "skipped")
                    self.supervisor.record_registry_state(plugin_id)
                    current = plugin_store.get_installed(self.paths, plugin_id) or record
                    if current.get("enabled"):
                        # A restart rather than a disable: the new version runs, and what binds to it hears so.
                        self._emit_lifecycle("enabled", plugin_id)
                    outcome = ("succeeded", "", result.get("next_action", ""), False)
                    return {**result, "record": current, "op_run_id": op_id, "rolled_back": False}

                plugin_ops.update_step(self.paths, op_id, "start", "done")
                self.supervisor.record_registry_state(plugin_id)
                if record.get("enabled"):
                    self._emit_lifecycle("enabled", plugin_id)
                outcome = ("succeeded", "", result.get("next_action", ""), False)
                return {**result, "op_run_id": op_id, "rolled_back": False}
        except Exception as exc:  # noqa: BLE001 - ensure op records failure if an unexpected step raises
            if outcome is None:
                err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                outcome = ("failed", err_text, "", True)
            raise
        finally:
            self._settle_op(op_id, outcome, before_finish)

    def _verify_upgraded_plugin(self, plugin_id: str, activation: str, observe_seconds: float) -> bool:
        """Start the new version and judge it. False when someone stopped it on purpose (disable, restart, shutdown)
        while it was being started or watched: no verdict then, so the caller neither rolls back nor marks it bad."""
        managed = self.supervisor.get_managed(plugin_id)
        # A crash leaves the epoch alone; every deliberate stop moves it on (supervisor.stop_plugin). Read before the
        # start so a stop during the handshake counts too.
        with managed.lock:
            epoch = managed.run_epoch

        def stopped_on_purpose() -> bool:
            with managed.lock:
                return managed.run_epoch != epoch

        if activation == "on_call":
            # Short probe for on_call upgrades: initialize + ping within 10s, then gracefully stop.
            try:
                self.supervisor.start_plugin(plugin_id)
                self.supervisor.call(plugin_id, "ping", {}, timeout=ON_CALL_PROBE_TIMEOUT)
            except Exception:
                if stopped_on_purpose():
                    return False
                raise
            finally:
                self.supervisor.stop_plugin(plugin_id)
            return True

        # Resident on_startup plugin: start and observe for observe_seconds (default 35s).
        try:
            self.supervisor.start_plugin(plugin_id)
        except Exception:
            if stopped_on_purpose():
                return False
            raise
        deadline = time.monotonic() + max(0.0, float(observe_seconds))
        while time.monotonic() < deadline:
            snap = managed.snapshot()
            if stopped_on_purpose():
                return False
            if snap["status"] in ("error", "error_paused", "incompatible") or not snap["pid_alive"]:
                raise RuntimeError(snap["last_error"] or f"升级观察期内异常退出（status={snap['status']}）")
            time.sleep(min(0.2, max(0.01, deadline - time.monotonic())))
        try:
            self.supervisor.call(plugin_id, "ping", {}, timeout=5.0)
        except Exception:
            if stopped_on_purpose():
                return False
            raise
        return True

    def _running_package(self, plugin_id: str) -> tuple[str, str] | None:
        """The (version, package hash) ``plugin_id``'s process runs now, or None when it is not running."""
        record = plugin_store.get_installed(self.paths, plugin_id)
        if record is None or not self.supervisor.get_managed(plugin_id).snapshot()["pid_alive"]:
            return None
        return str(record.get("current_version", "")), str(record.get("package_sha256", ""))

    def _restart_after_failed_op(self, plugin_id: str, ran_before: tuple[str, str] | None) -> None:
        """An upgrade, rollback or uninstall that failed before its switch: the plugin it stopped comes back up. Only
        one that was running, and only at that same package: a crash-looping one stays down with its breaker, and a
        failure after the registry already moved never starts an unverified version."""
        record = plugin_store.get_installed(self.paths, plugin_id)
        if (ran_before is None or record is None or not record.get("enabled")
                or (str(record.get("current_version", "")), str(record.get("package_sha256", ""))) != ran_before):
            return
        try:
            self.supervisor.start_plugin(plugin_id)
        except Exception as exc:  # noqa: BLE001 - the operation's own error is what the caller reports
            LOG.warning("plugin %s did not come back after a failed operation: %s", plugin_id, exc)

    def _auto_rollback_upgrade(self, plugin_id: str, was_enabled: bool) -> dict[str, Any]:
        with self.supervisor.hold_stopped(plugin_id):
            self.supervisor.stop_plugin(plugin_id)
            self.supervisor.reset_circuit(plugin_id)
            rb = plugin_market.rollback_plugin(self.paths, plugin_id, record_bad_version=True)
        record = rb["record"]
        if was_enabled and record.get("activation") == "on_startup":
            try:
                self.supervisor.start_plugin(plugin_id)
            except Exception as exc:  # noqa: BLE001
                LOG.warning("failed to restart rolled-back plugin %s: %s", plugin_id, exc)
        self.supervisor.record_registry_state(plugin_id)
        self._emit_lifecycle("rolled_back", plugin_id)
        return rb

    def rollback_plugin(
        self,
        plugin_id: str,
        *,
        record_bad_version: bool = False,
        op_run_id: str | None = None,
        on_step: Callable[[], None] | None = None,
        before_finish: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Manual single-step rollback to ``previous_version``."""
        if op_run_id is None:
            op = plugin_ops.start_op(self.paths, plugin_id, "rollback", ("stop", "install", "start"))
            op_id = str(op["op_run_id"])
        else:
            op_id = op_run_id

        outcome: tuple[str, str, str, bool] | None = None
        try:
            with self.supervisor.suspend_reconcile(plugin_id):
                ran_before = self._running_package(plugin_id)
                try:
                    with self.supervisor.hold_stopped(plugin_id):
                        plugin_ops.update_step(self.paths, op_id, "stop", "running")
                        self.supervisor.stop_plugin(plugin_id)
                        plugin_ops.update_step(self.paths, op_id, "stop", "done")
                        plugin_ops.update_step(self.paths, op_id, "install", "running")
                        if on_step is not None:
                            on_step()
                        rb = plugin_market.rollback_plugin(
                            self.paths,
                            plugin_id,
                            record_bad_version=record_bad_version,
                        )
                except Exception as exc:  # noqa: BLE001
                    err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                    plugin_ops.update_step(self.paths, op_id, "install", "failed", error=err_text)
                    self._restart_after_failed_op(plugin_id, ran_before)
                    self.supervisor.record_registry_state(plugin_id)
                    outcome = ("failed", err_text, "", True)
                    raise
                # The breaker belonged to the version rolled away from; the one back in place starts clean.
                self.supervisor.reset_circuit(plugin_id)
                plugin_ops.update_step(self.paths, op_id, "install", "done")
                record = rb["record"]
                if (
                    record.get("enabled")
                    and record.get("activation") == "on_startup"
                    and record.get("runtime_kind") != "declarative"
                ):
                    plugin_ops.update_step(self.paths, op_id, "start", "running")
                    if on_step is not None:
                        on_step()
                    try:
                        self.supervisor.start_plugin(plugin_id)
                    except Exception as exc:  # noqa: BLE001
                        err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                        plugin_ops.update_step(self.paths, op_id, "start", "failed", error=err_text)
                        self.supervisor.record_registry_state(plugin_id)
                        outcome = ("failed", err_text, "", True)
                        raise
                    plugin_ops.update_step(self.paths, op_id, "start", "done")
                else:
                    plugin_ops.update_step(self.paths, op_id, "start", "skipped")
                self.supervisor.record_registry_state(plugin_id)
                self._emit_lifecycle("rolled_back", plugin_id)
                outcome = ("succeeded", "", "", False)
                return {**rb, "op_run_id": op_id}
        except Exception as exc:  # noqa: BLE001 - ensure op records failure if an unexpected step raises
            if outcome is None:
                err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                outcome = ("failed", err_text, "", True)
            raise
        finally:
            self._settle_op(op_id, outcome, before_finish)

    def uninstall_plugin(
        self,
        plugin_id: str,
        keep_data: bool = True,
        op_run_id: str | None = None,
        on_step: Callable[[], None] | None = None,
        before_finish: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Stop subprocess, wipe secret redactor state and execute two-phase uninstall with mandatory secret shred."""
        if op_run_id is None:
            op = plugin_ops.start_op(self.paths, plugin_id, "uninstall", ("stop", "remove"))
            op_id = str(op["op_run_id"])
        else:
            op_id = op_run_id

        outcome: tuple[str, str, str, bool] | None = None
        try:
            with self.supervisor.suspend_reconcile(plugin_id):
                blockers = plugin_market.check_uninstall_blockers(self.paths, plugin_id)
                if blockers:
                    err_text = "；".join(blockers)
                    plugin_ops.update_step(self.paths, op_id, "stop", "failed", error=err_text)
                    outcome = ("failed", err_text, "", False)
                    raise plugin_market.MarketError(err_text)

                ran_before = self._running_package(plugin_id)
                try:
                    with self.supervisor.hold_stopped(plugin_id):
                        plugin_ops.update_step(self.paths, op_id, "stop", "running")
                        self.supervisor.clear_plugin(plugin_id)
                        plugin_ops.update_step(self.paths, op_id, "stop", "done")
                        plugin_ops.update_step(self.paths, op_id, "remove", "running")
                        if on_step is not None:
                            on_step()
                        result = plugin_market.uninstall_plugin(self.paths, plugin_id, keep_data=keep_data)
                except Exception as exc:  # noqa: BLE001
                    err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                    plugin_ops.update_step(self.paths, op_id, "remove", "failed", error=err_text)
                    self._restart_after_failed_op(plugin_id, ran_before)
                    self.supervisor.record_registry_state(plugin_id)
                    outcome = ("failed", err_text, "", True)
                    raise
                plugin_ops.update_step(self.paths, op_id, "remove", "done")
                self.supervisor.record_registry_state(plugin_id)
                self._emit_lifecycle("uninstalled", plugin_id)
                outcome = ("succeeded", "", "", False)
                return {**result, "op_run_id": op_id}
        except Exception as exc:  # noqa: BLE001 - ensure op records failure if an unexpected step raises
            if outcome is None:
                err_text = self.supervisor.log_ring(plugin_id).sanitize(str(exc))
                outcome = ("failed", err_text, "", True)
            raise
        finally:
            self._settle_op(op_id, outcome, before_finish)

    def enable_plugin(self, plugin_id: str) -> dict[str, Any]:
        """Hot-enable an installed v1 plugin (clearing any crash circuit breaker) and start if ``on_startup``."""
        with self.supervisor.suspend_reconcile(plugin_id):
            record = plugin_store.set_enabled(self.paths, plugin_id, True)
            plugin_store.rebuild_active_skills(self.paths)
            self.supervisor.reset_circuit(plugin_id)
            if record.get("runtime_kind") != "declarative" and record.get("activation") == "on_startup":
                snap = self.supervisor.start_plugin(plugin_id)
            else:
                managed = self.supervisor.get_managed(plugin_id)
                with managed.lock:
                    managed.status = "running" if record.get("runtime_kind") == "declarative" else "stopped"
                snap = managed.snapshot()
            self.supervisor.record_registry_state(plugin_id)
            self._emit_lifecycle("enabled", plugin_id)
            return {"ok": True, "plugin_id": plugin_id, "enabled": True, "runtime": snap}

    def disable_plugin(self, plugin_id: str) -> dict[str, Any]:
        """Hot-disable an installed v1 plugin, stopping its process group and removing active skill links."""
        with self.supervisor.suspend_reconcile(plugin_id):
            plugin_store.set_enabled(self.paths, plugin_id, False)
            snap = self.supervisor.stop_plugin(plugin_id, mark_disabled=True)
            plugin_store.rebuild_active_skills(self.paths)
            self.supervisor.record_registry_state(plugin_id)
            self._emit_lifecycle("disabled", plugin_id)
            return {"ok": True, "plugin_id": plugin_id, "enabled": False, "runtime": snap}

    def save_config(
        self,
        plugin_id: str,
        new_config: dict[str, Any],
        *,
        secret_updates: Mapping[str, str | None] | None = None,
        run_check: bool = True,
    ) -> dict[str, Any]:
        """Validate, probe via ``settings.check``, run Fail-Closed ``SetConfigClearing`` and notify live plugin. A check
        that passed with a reminder returns it as ``check_warning``; listeners hear ``configured``."""
        record = plugin_store.get_installed(self.paths, plugin_id)
        if record is None:
            raise KeyError(f"未安装插件: {plugin_id}")
        manifest = plugin_manifest.load_manifest(
            self.paths.plugin_version_dir(plugin_id, str(record["current_version"]))
        )
        managed = self.supervisor.get_managed(plugin_id)
        current_status = managed.snapshot()["status"]

        check_warning = ""
        if run_check and record.get("enabled") and manifest.settings_check.enabled and new_config is not None and current_status != "needs_setup":
            candidate_secrets = {k: v for k, v in (secret_updates or {}).items() if isinstance(v, str) and v}
            probe = self.supervisor.check_settings(plugin_id, new_config, candidate_secrets=candidate_secrets)
            if not probe["ok"]:
                return {"ok": False, "message": probe["message"], "cleared_secrets": []}
            check_warning = str(probe.get("warning") or "")

        saved, cleared = plugin_secrets.save_config_with_clearing(
            self.paths,
            plugin_id,
            manifest,
            new_config,
            secret_updates=secret_updates,
        )
        updated_secrets = plugin_secrets.read_plugin_secrets(self.paths, plugin_id) if manifest.secrets else {}
        managed.log_ring.set_secrets(updated_secrets.values())

        with managed.lock:
            client = managed.client
        if client is not None and client.is_alive and client.initialized:
            try:
                client.notify("config.update", {"config": saved, "secrets": updated_secrets})
            except plugin_rpc.PluginRpcError as exc:
                managed.log_ring.append(f"推送配置更新失败: {exc}", source="host", level="warn")
        # What reads the plugin's settings outside its process (a gateway's address, a quota source) hears it now.
        plugin_gateways.invalidate_resolve_cache(plugin_id)
        self._emit_lifecycle("configured", plugin_id)
        return {
            "ok": True,
            "config": saved,
            "cleared_secrets": cleared,
            "secrets": plugin_secrets.describe_secrets(manifest.secrets, updated_secrets),
            "check_warning": check_warning,
        }

    def list_plugins(
        self,
        env_map: dict[str, str] | None = None,
        include_official: bool = True,
        include_internal: bool = False,
    ) -> dict[str, Any]:
        """Return the installed v1 plugins with their runtime states, for the web page (no ``core_hook`` projections:
        an extension is not managed there)."""
        updates = plugin_market.check_available_updates(self.paths, include_official=include_official)
        return plugin_catalog.unified_catalog(
            self.paths,
            env_map=env_map,
            repo_root=self.repo_root,
            runtime_states=self.supervisor.all_snapshots(),
            market_updates=updates,
            covey_version=self.covey_version,
            include_internal=include_internal,
        )

    def tail_logs(self, plugin_id: str, *, after_seq: int = 0, limit: int = 200,
                  source: str = "", query: str = "") -> dict[str, Any]:
        return self.supervisor.log_ring(plugin_id).tail(after_seq=after_seq, limit=limit, source=source, query=query)

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        return self.supervisor.health_snapshot()
