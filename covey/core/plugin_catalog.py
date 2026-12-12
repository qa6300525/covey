"""Unified read-only plugin catalog projecting new plugins and legacy ``core_hook`` extensions.

Combines installed v1 plugins from ``<COVEY_DATA_HOME>/plugins/registry.json`` with legacy Python extensions
discovered via ``core/extensions.py`` (``covey_internal``, ``covey_flux``, personal git extensions) into one
consistent descriptor structure with orthogonal 8-state ``status`` and ``auth_state`` plus UI action flags.
Standard library only.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Any

from covey.core import extensions, gateways, plugin_cache, plugin_manifest, plugin_secrets, plugin_store
from covey.core.state import read_object

_ATTENTION_STATUSES = frozenset({"needs_setup", "error", "error_paused", "incompatible"})
_ATTENTION_AUTH = frozenset({"expired", "error"})
_STATUS_RUNNING = "running"
_STATUS_DISABLED = "disabled"
_STATUS_STOPPED = "stopped"
_STATUS_NEEDS_SETUP = "needs_setup"
_STATUS_INCOMPATIBLE = "incompatible"

_SECRET_CACHE_LOCK = threading.Lock()
_SECRET_CACHE_MAX = 512
_SECRET_UNREAD = object()
# (enc_path, master_path) -> (enc_sig, master_sig, configured_keys, hint_by_key); never stores plaintext.
_SECRET_CACHE: dict[tuple[str, str], tuple[Any, Any, frozenset[str], dict[str, str]]] = {}


def cached_manifest(version_dir: Path) -> plugin_manifest.Manifest | None:
    """Return the parsed manifest for ``version_dir``, cached via ``core/plugin_cache.py`` on its file stamp."""
    target = Path(version_dir)
    return plugin_cache.kept(("installed_manifest", str(target)), lambda: plugin_store.installed_manifest(target))


def _secret_lstat(path: Path) -> Any:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    except OSError:
        return _SECRET_UNREAD
    return (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_mode, st.st_uid, st.st_nlink)


def invalidate_secret_cache(paths: plugin_store.PluginPaths, plugin_id: str) -> None:
    """Drop the non-plaintext secret key/hint cache entry for ``plugin_id``."""
    cache_key = (str(paths.plugin_secret_file(plugin_id)), str(paths.master_key_file))
    with _SECRET_CACHE_LOCK:
        _SECRET_CACHE.pop(cache_key, None)


def _cached_secret_summary(paths: plugin_store.PluginPaths, plugin_id: str) -> tuple[frozenset[str], dict[str, str]]:
    """Return ``(configured_keys, hints)`` for ``plugin_id``, re-decrypting only when file/key lstat moves."""
    enc_path = paths.plugin_secret_file(plugin_id)
    master_path = paths.master_key_file
    cache_key = (str(enc_path), str(master_path))
    enc_sig = _secret_lstat(enc_path)
    master_sig = _secret_lstat(master_path)
    if enc_sig is not _SECRET_UNREAD and master_sig is not _SECRET_UNREAD:
        with _SECRET_CACHE_LOCK:
            hit = _SECRET_CACHE.get(cache_key)
            if hit is not None and hit[0] == enc_sig and hit[1] == master_sig:
                return hit[2], hit[3]
    try:
        stored = plugin_secrets.read_plugin_secrets(paths, plugin_id)
    except plugin_secrets.CredentialError:
        with _SECRET_CACHE_LOCK:
            _SECRET_CACHE.pop(cache_key, None)
        raise
    keys = frozenset(k for k, v in stored.items() if isinstance(v, str) and v)
    hints = {k: plugin_secrets.secret_hint(v) for k, v in stored.items() if isinstance(v, str) and v}
    if enc_sig is not _SECRET_UNREAD and master_sig is not _SECRET_UNREAD:
        with _SECRET_CACHE_LOCK:
            _SECRET_CACHE.pop(cache_key, None)
            _SECRET_CACHE[cache_key] = (enc_sig, master_sig, keys, hints)
            while len(_SECRET_CACHE) > _SECRET_CACHE_MAX:
                _SECRET_CACHE.pop(next(iter(_SECRET_CACHE)))
    return keys, hints


def _discover_legacy_packages(env_map: dict[str, str], root: Path) -> dict[str, Path]:
    found: dict[str, Path] = {}
    for directory in extensions.search_path(env_map, root):
        try:
            children = sorted(Path(directory).iterdir())
        except OSError:
            continue
        for child in children:
            if (child / "manifest.py").is_file() and extensions.PACKAGE_NAME.fullmatch(child.name):
                found.setdefault(child.name, child)
    return found


def _readme_summary(directory: Path) -> str:
    try:
        lines = (directory / "README.md").read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        text = line.strip().lstrip("#").strip()
        if text:
            return text[:77] + "…" if len(text) > 80 else text
    return ""


def _legacy_origin(pkg_dir: Path | None, root: Path) -> str:
    if pkg_dir is None:
        return "release_bundled"
    resolved = pkg_dir.resolve()
    release_ext = (root / extensions.DEFAULT_DIR).resolve()
    if resolved.is_relative_to(release_ext):
        return "release_bundled"
    return "personal_git"


def project_core_hooks(
    env_map: dict[str, str] | None = None,
    root: Path = extensions.ROOT,
    include_internal: bool = False,
) -> list[dict[str, Any]]:
    """Project legacy ``extensions/`` packages (``covey_internal``, ``covey_flux``, etc.) as ``core_hook`` descriptors."""
    effective = dict(os.environ) if env_map is None else dict(env_map)
    overridden = extensions.cenv.has(extensions.ENABLED_ENV, effective)
    enabled_list = extensions.enabled(effective, root)
    chose_on, chose_off = extensions.choices(effective, root)
    present = _discover_legacy_packages(effective, root)

    names = list(present) + [pkg for pkg in enabled_list if pkg not in present]
    descriptors: list[dict[str, Any]] = []
    if present:
        extensions.prepare_path(extensions.search_path(effective, root))

    for package in names:
        pkg_dir = present.get(package)
        is_enabled = package in enabled_list
        origin = _legacy_origin(pkg_dir, root)
        choice_source = (
            "COVEY_EXTENSIONS"
            if overridden
            else "数据根启用"
            if package in chose_on
            else "数据根停用"
            if package in chose_off
            else "release 默认"
            if is_enabled
            else "未启用"
        )
        details: dict[str, Any] = {
            "harnesses": [],
            "providers": [],
            "gateways": [],
            "hooks": [],
            "settings": [],
            "card_kinds": [],
            "has_features": bool(pkg_dir and (pkg_dir / "features.py").is_file()),
            "has_setup_hook": bool(
                pkg_dir and ((pkg_dir / "scripts" / "setup_hook.sh").is_file() or (pkg_dir / "setup_hook.sh").is_file())
            ),
            "choice_source": choice_source,
            "path": str(pkg_dir) if pkg_dir is not None else "",
        }
        load_error = ""
        visibility = "user"
        ext_title = ""
        ext_summary = ""
        if pkg_dir is not None:
            try:
                ext = extensions.read(package)
                visibility = ext.visibility
                ext_title = ext.title
                ext_summary = ext.summary
                details["harnesses"] = [
                    {"key": name, "title": str(fields.get("title") or "").strip()}
                    for name, fields in sorted(ext.harnesses.items())
                    if isinstance(fields, dict)
                ]
                gateway_owned: set[tuple[str, str]] = set()
                gateway_rows = []
                gateway_details = []
                for name, fields in sorted(ext.gateways.items()):
                    if not isinstance(fields, dict):
                        continue
                    display = str(fields.get("display") or name).strip()
                    gateway_rows.append({"key": name, "display": display})
                    try:
                        parsed_gw = gateways.parse(name, fields, package, strict=False)
                    except (extensions.ExtensionError, ValueError):
                        parsed_gw = None
                    if parsed_gw is not None:
                        for h_name in parsed_gw.harnesses:
                            if parsed_gw.prefix:
                                gateway_owned.add((h_name, parsed_gw.prefix))
                        gateway_details.append({
                            "key": parsed_gw.name,
                            "display": parsed_gw.display,
                            "protocols": list(parsed_gw.protocols),
                            "harnesses": list(parsed_gw.harnesses),
                            "allow_bridge": parsed_gw.allow_bridge,
                            "auth_mode": parsed_gw.auth_mode,
                        })
                details["gateways"] = gateway_rows
                if gateway_details:
                    details["gateway_details"] = gateway_details
                details["providers"] = [
                    {
                        "key": str(p.get("key", "")),
                        "name": str(p.get("name", "")),
                        "harness": str(p.get("harness", "")),
                        "prefix": str(p.get("prefix", "")),
                    }
                    for p in ext.providers
                    if isinstance(p, dict)
                    and str(p.get("prefix") or "").strip()
                    and (str(p.get("harness", "")), str(p.get("prefix", ""))) not in gateway_owned
                ]
                details["hooks"] = sorted(ext.hooks)
                details["settings"] = sorted(ext.settings)
                details["card_kinds"] = sorted(ext.card_kinds)
            except extensions.ExtensionError as exc:
                load_error = str(exc)

        if not include_internal and visibility == "internal":
            continue

        is_env_adapter = visibility == "environment"
        run_status = "error" if load_error else (_STATUS_RUNNING if is_enabled else _STATUS_DISABLED)
        disabled_reasons: dict[str, str] = {
            "upgrade": "随系统版本一起更新，无法单独升级",
            "rollback": "随系统版本一起回退，无法单独回滚",
            "uninstall": "随系统版本提供，无法单独卸载",
        }
        if is_env_adapter:
            disabled_reasons["toggle"] = "随当前运行环境托管，不可在网页在线停用"
        elif overridden:
            disabled_reasons["toggle"] = f"当前受 {extensions.ENABLED_ENV} 覆盖，无法直接切换"

        summary_text = (
            (ext_summary[:77] + "…" if len(ext_summary) > 80 else ext_summary)
            if ext_summary
            else (_readme_summary(pkg_dir) if pkg_dir is not None else "内置兼容扩展")
        )
        capabilities = ["core_hook", "environment_adapter"] if is_env_adapter else ["core_hook"]
        default_note = (
            ""
            if is_enabled
            else ("已停用（需重启恢复）" if is_env_adapter else "已停用（重启后生效）")
        )
        descriptors.append({
            "id": package,
            "name": ext_title or package,
            "summary": summary_text,
            "visibility": visibility,
            "version": "bundled",
            "previous_version": "",
            "source": "builtin" if origin == "release_bundled" else "local",
            "origin": origin,
            "market_id": "",
            "runtime_kind": "core_hook",
            "activation": "on_startup",
            "capabilities": capabilities,
            "core_hook_details": details,
            "enabled": is_enabled,
            "requires_restart": True,
            "status": run_status,
            "status_note": load_error or default_note,
            "auth_state": "none",
            "auth_account": "",
            "official_protocol": True,
            "unofficial": False,
            "risk_notice": "",
            "upgradable_to": "",
            "upgrade_state": "",
            "attention": bool(load_error),
            "has_inbox": False,
            "capabilities_ui": {
                "can_toggle": (not overridden) and (not is_env_adapter),
                "can_upgrade": False,
                "can_rollback": False,
                "can_uninstall": False,
                "disabled_reasons": disabled_reasons,
            },
        })
    return descriptors


def _compute_needs_setup(manifest: plugin_manifest.Manifest, config: dict[str, Any],
                         secret_keys_set: set[str], auth_state: str) -> tuple[bool, str]:
    schema = manifest.configuration()
    if schema:
        for req_key in schema.get("required", ()):
            val = config.get(req_key)
            if val is None or val == "":
                return True, f"缺少必填配置项 {req_key}"
    for secret in manifest.secrets:
        if secret.required and secret.key not in secret_keys_set:
            return True, f"缺少必填密钥 {secret.title}"
    if manifest.auth and manifest.auth.requires_login_after_install and auth_state in ("signed_out", "expired"):
        return True, "待完成账号登录"
    return False, ""


def _resolve_connection_auth(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    manifest: plugin_manifest.Manifest,
    connections: dict[str, dict[str, Any]] | None = None,
) -> tuple[str, str]:
    if manifest.auth is None:
        return "none", ""
    provider = manifest.auth.connection_provider
    conns = plugin_store.read_connections(paths) if connections is None else connections
    for entry in conns.values():
        if entry.get("provider") != provider:
            continue
        if entry.get("owner_plugin_id") == plugin_id or plugin_id in (entry.get("shared_with") or ()):
            state = str(entry.get("auth_state", "signed_out"))
            display = str(entry.get("display_name", ""))
            account = display if display else str(entry.get("account_id", ""))
            return (state if state in plugin_manifest.AUTH_STATES else "unknown"), account
    return "signed_out", ""


def project_installed_plugins(
    paths: plugin_store.PluginPaths,
    *,
    runtime_states: dict[str, dict[str, Any]] | None = None,
    market_updates: dict[str, dict[str, Any]] | None = None,
    covey_version: str = plugin_manifest.DEFAULT_COVEY_VERSION,
    registry: dict[str, dict[str, Any]] | None = None,
    connections: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Project installed v1 plugins from ``registry.json`` merged with runtime, auth and update metadata."""
    reg = plugin_store.read_registry(paths) if registry is None else registry
    persisted_rt = read_object(paths.runtime_file).get("plugins") if runtime_states is None else runtime_states
    rt_map = persisted_rt if isinstance(persisted_rt, dict) else {}
    updates = market_updates or {}
    conns = connections
    items: list[dict[str, Any]] = []

    for plugin_id, record in sorted(reg.items()):
        version = str(record.get("current_version", "")).strip()
        version_dir = paths.plugin_version_dir(plugin_id, version) if version else None
        manifest = None
        compat_issues: list[str] = []
        manifest_err = ""
        if version_dir is not None:
            try:
                manifest = cached_manifest(version_dir)
            except plugin_manifest.ManifestError as exc:
                manifest_err = str(exc)
            if manifest is not None:
                compat_issues = plugin_manifest.check_compatibility(manifest, covey_version=covey_version)
            elif not manifest_err:
                manifest_err = "缺少已安装版本的 covey-plugin.json"
        else:
            manifest_err = "缺少已安装版本的 covey-plugin.json"

        enabled = bool(record.get("enabled", False))
        rt = rt_map.get(plugin_id) if isinstance(rt_map.get(plugin_id), dict) else {}
        config = plugin_store.read_config(paths, plugin_id)

        secret_meta: list[dict[str, Any]] = []
        secret_keys_set: set[str] = set()
        if manifest is not None and manifest.secrets:
            try:
                cached_keys, cached_hints = _cached_secret_summary(paths, plugin_id)
                secret_keys_set = set(cached_keys)
                secret_meta = [
                    {
                        "key": spec.key,
                        "title": spec.title,
                        "managed_by": spec.managed_by,
                        "required": spec.required,
                        "set": spec.key in cached_keys,
                        "hint": cached_hints.get(spec.key, ""),
                    }
                    for spec in manifest.secrets
                ]
            except plugin_secrets.CredentialError as exc:
                manifest_err = manifest_err or str(exc)

        if manifest is not None and manifest.auth is not None:
            if conns is None:
                conns = plugin_store.read_connections(paths)
            conn_auth, auth_account = _resolve_connection_auth(paths, plugin_id, manifest, connections=conns)
        else:
            conn_auth, auth_account = "none", ""
        rt_auth = str(rt.get("auth_state", ""))
        auth_state = rt_auth if rt_auth in plugin_manifest.AUTH_STATES and rt_auth != "none" else conn_auth

        report = rt.get("report") if isinstance(rt.get("report"), dict) else {}
        status_note = str(rt.get("last_error", "") or manifest_err or (report.get("summary") if enabled else "") or "")
        if manifest_err:
            run_status = "error"
        elif compat_issues:
            run_status = _STATUS_INCOMPATIBLE
            status_note = compat_issues[0]
        elif not enabled:
            run_status = _STATUS_DISABLED
        else:
            needs_setup, setup_reason = _compute_needs_setup(manifest, config, secret_keys_set, auth_state) if manifest else (False, "")
            live_status = str(rt.get("status", ""))
            if live_status in plugin_manifest.RUN_STATUSES:
                run_status = live_status
            elif needs_setup:
                run_status = _STATUS_NEEDS_SETUP
                status_note = status_note or setup_reason
            elif manifest is not None and manifest.is_declarative_only:
                run_status = _STATUS_RUNNING
            else:
                run_status = _STATUS_STOPPED

        update_info = updates.get(plugin_id) or {}
        upgradable_to = str(update_info.get("version", ""))
        upgrade_state = str(update_info.get("upgrade_state", ""))
        previous_version = str(record.get("previous_version", ""))
        disabled_reasons: dict[str, str] = {}
        if not upgradable_to:
            disabled_reasons["upgrade"] = "已是最新版本"
        if not previous_version:
            disabled_reasons["rollback"] = "没有可回滚的上一版本"

        contributes = manifest.contributes() if manifest is not None else {}
        conn_slot = contributes.get("connector") if isinstance(contributes.get("connector"), dict) else {}
        wb_specs = manifest.workbench if manifest is not None else ()
        workbench_rows = [
            {
                "entry_id": spec.id,
                "title": spec.title,
                "short_title": spec.short_title or spec.title,
                "icon": spec.icon,
                "template": spec.template,
                "badge_mode": spec.badge_mode,
                "capabilities": spec.capabilities_dict(),
                **({"open_external_label": spec.open_external_label} if spec.open_external_label else {}),
                **({"external_url": spec.external_url} if spec.external_url else {}),
                **({"description": spec.description} if spec.description else {}),
            }
            for spec in wb_specs
        ]
        has_inbox = ("inbox" in (conn_slot.get("capabilities") or ())) or any(
            spec.template == "inbox_source" for spec in wb_specs
        )
        attention = (
            run_status in _ATTENTION_STATUSES
            or auth_state in _ATTENTION_AUTH
            or upgrade_state == "needs_permission"
            or (enabled and report.get("attention") is True)
        )
        item_row: dict[str, Any] = {
            "id": plugin_id,
            "name": manifest.name if manifest is not None else str(record.get("name", plugin_id)),
            "summary": manifest.description[:77] + "…" if manifest is not None and len(manifest.description) > 80 else (manifest.description if manifest is not None else ""),
            "visibility": "user",
            "version": version,
            "previous_version": previous_version,
            "source": str(record.get("source", "local")),
            "origin": str(record.get("source", "local")),
            "market_id": str(record.get("origin_market_id", "")),
            "runtime_kind": manifest.runtime.kind if manifest is not None and manifest.runtime is not None else "declarative",
            "activation": manifest.runtime.activation if manifest is not None and manifest.runtime is not None else "declarative",
            "capabilities": plugin_manifest.display_capabilities(contributes, manifest.slots) if manifest is not None else [],
            "enabled": enabled,
            "requires_restart": False,
            "status": run_status,
            "status_note": status_note[:117] + "…" if len(status_note) > 120 else status_note,
            "auth_state": auth_state,
            "auth_account": auth_account,
            "official_protocol": manifest.official_protocol if manifest is not None else bool(record.get("official_protocol", True)),
            "unofficial": not (manifest.official_protocol if manifest is not None else bool(record.get("official_protocol", True))),
            "risk_notice": manifest.risk_notice if manifest is not None else "",
            "upgradable_to": upgradable_to,
            "upgrade_state": upgrade_state,
            "attention": attention,
            "has_inbox": has_inbox,
            "crash_count_10m": int(rt.get("crash_count_10m", 0)),
            "pid_alive": bool(rt.get("pid_alive", False)),
            "started_at": int(rt.get("started_at", 0)),
            "uptime_sec": int(rt.get("uptime_sec", 0)),
            "secrets": secret_meta,
            "config": config,
            "capabilities_ui": {
                "can_toggle": True,
                "can_upgrade": bool(upgradable_to),
                "can_rollback": bool(previous_version),
                "can_uninstall": True,
                "disabled_reasons": disabled_reasons,
            },
        }
        if workbench_rows:
            item_row["workbench"] = workbench_rows
        items.append(item_row)
    return items


def unified_catalog(
    paths: plugin_store.PluginPaths,
    *,
    env_map: dict[str, str] | None = None,
    repo_root: Path = extensions.ROOT,
    runtime_states: dict[str, dict[str, Any]] | None = None,
    market_updates: dict[str, dict[str, Any]] | None = None,
    covey_version: str = plugin_manifest.DEFAULT_COVEY_VERSION,
    include_internal: bool = False,
    include_core_hooks: bool = False,
    registry: dict[str, dict[str, Any]] | None = None,
    connections: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return the installed v1 plugins, with the projected ``core_hook`` extensions only when ``include_core_hooks``: the
    web page's plugin list shows plugins alone (what a team adds lives in its market), the command line's ``list`` and
    ``status`` ask for both."""
    installed = project_installed_plugins(
        paths,
        runtime_states=runtime_states,
        market_updates=market_updates,
        covey_version=covey_version,
        registry=registry,
        connections=connections,
    )
    hooks = (project_core_hooks(env_map=env_map, root=repo_root, include_internal=include_internal)
             if include_core_hooks else [])
    installed_ids = {item["id"] for item in installed}
    merged = installed + [item for item in hooks if item["id"] not in installed_ids]
    attention_count = sum(1 for item in merged if item.get("attention"))
    return {
        "items": merged,
        "attention_count": attention_count,
        "installed_count": len(installed),
        "core_hook_count": len(hooks),
    }
