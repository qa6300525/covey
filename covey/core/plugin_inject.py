"""Pure-stdlib per-turn static plugin skill and stdio MCP injector with multi-Harness budget guards.

Reads installed enabled plugins via ``PluginStaticView`` (zero child process spawns, safe inside
``task_runner=True``) and ``<COVEY_DATA_HOME>/plugins/active-skills/``, expands ``${plugin_dir}`` /
``${plugin_venv}`` to absolute paths, blocks bare shell commands statically, gates restricted turns
(``CONSULT`` / ``PROXY`` / ``READ``) and filters entries by turn scope (``topic`` / ``butler`` / ``lead``).
Standard library only.
"""
from __future__ import annotations

import copy
import dataclasses
import hashlib
import logging
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from covey.core import plugin_cache, plugin_manifest, plugin_store
from covey.core.browser_client import MCP_SERVER as BROWSER_SERVER
from covey.core.butler import MCP_SERVER
from covey.core.file_lock import file_lock
from covey.core.state import read_object
from covey.core.tool_limits_map import CONSULT, LEAD, PROXY, READ, limit as tool_limit

LOG = logging.getLogger(__name__)

# Antigravity budget cap for all plugin MCP tools combined on an ordinary topic turn (leaves 7 KB buffer).
PLUGIN_EAGER_BYTES = 8000
# Warning threshold for a single plugin MCP server's total tool description + schema bytes.
PLUGIN_TOOLS_WARN_BYTES = 4000
# Core Bridge MCP server names that always precede plugin MCP servers and keep priority, in their order: the butler's and
# a lead's tools, the devices' reading tools, a topic's browser tools (core/browser_client.py).
CORE_ORDER = (MCP_SERVER, "bridge_workspace", BROWSER_SERVER)
CORE_MCP_SERVERS = frozenset(CORE_ORDER)
# Tool limits where plugin MCP and skill injection are strictly blocked.
BLOCKED_TOOL_LIMITS = frozenset({CONSULT, PROXY, READ})

SCOPE_TOPIC = "topic"
SCOPE_BUTLER = "butler"
SCOPE_LEAD = "lead"
VALID_SCOPES = frozenset({SCOPE_TOPIC, SCOPE_BUTLER, SCOPE_LEAD})
# Coordinator roles (butler and project lead) only triage and dispatch work; never inject plugin skills into them.
COORDINATOR_SCOPES = frozenset({SCOPE_BUTLER, SCOPE_LEAD})

# Subdirectory under a workspace's ``.skills/`` reserved for managed plugin skill symlinks.
PLUGIN_SKILLS_SUBDIR = "_covey_plugins"

# Keys written into ``ctx.options`` for downstream Harness adapters.
MCP_META_OPTION = "plugin_mcp_meta"
SKILLS_DIR_OPTION = "plugin_skills_dir"
SKILLS_OPTION = "plugin_skills"
TURN_SCOPE_OPTION = "plugin_turn_scope"

# Matches strict Harness MCP server name validation ([A-Za-z0-9_-]{1,32}).
SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_PLACEHOLDER_RE = re.compile(r"\$\{[^}]+\}")
_DISALLOWED_BASENAMES = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "fish", "curl", "wget", "env",
})
_UNHEALTHY_AUTH_STATES = frozenset({"expired", "error"})
_SYSTEM_HOME_ROOTS = frozenset({"/", "/root", "/tmp", "/var/tmp", "/dev/shm", "/usr", "/etc", "/bin"})


class PluginStaticView:
    """Zero-process read-only view of installed plugins and ``active-skills/`` for ``task_runner=True``."""

    def __init__(self, paths: plugin_store.PluginPaths):
        self.paths = paths

    def enabled_entries(self) -> list[tuple[dict[str, Any], Path, plugin_manifest.Manifest]]:
        """Return ``(registry_record, resolved_version_dir, manifest)`` for every enabled v1 plugin. Read at every turn's start:
        built again only when a plugin file changed (core/plugin_cache.py), each record handed out as a copy."""
        kept = plugin_cache.kept(("enabled_entries", self.paths), self._enabled_entries)
        return [(copy.deepcopy(record), version_dir, manifest) for record, version_dir, manifest in kept]

    def _enabled_entries(self) -> tuple[tuple[dict[str, Any], Path, plugin_manifest.Manifest], ...]:
        out: list[tuple[dict[str, Any], Path, plugin_manifest.Manifest]] = []
        for plugin_id, record in sorted(plugin_store.read_registry(self.paths).items()):
            if not isinstance(record, dict) or not record.get("enabled"):
                continue
            version = str(record.get("current_version", "")).strip()
            if not version:
                continue
            version_dir = self.paths.plugin_version_dir(plugin_id, version).resolve()
            try:
                manifest = plugin_store.installed_manifest(version_dir)
            except plugin_manifest.ManifestError as exc:
                LOG.warning("skipping unreadable manifest for %s: %s", plugin_id, exc)
                continue
            if manifest is not None:
                out.append((record, version_dir, manifest))
        return tuple(out)

    def enabled_manifests(self) -> list[plugin_manifest.Manifest]:
        """Load static ``covey-plugin.json`` manifests for all enabled plugins without spawning any process."""
        return [manifest for _, _, manifest in self.enabled_entries()]

    def runtime_snapshots(self) -> dict[str, dict[str, Any]]:
        """Read persisted per-plugin runtime snapshots from ``runtime.json`` (read-only, no subprocesses)."""
        data = read_object(self.paths.runtime_file)
        plugins = data.get("plugins")
        if not isinstance(plugins, dict):
            return {}
        return {str(pid): dict(row) for pid, row in plugins.items() if isinstance(row, dict)}

    def active_skills_dir(self) -> Path:
        return self.paths.active_skills_dir

    def health_snapshot(self) -> dict[str, dict[str, Any]]:
        """Read-only empty health snapshot before ``PluginManager`` starts (or inside ``task_runner=True``)."""
        return {}


@dataclass(frozen=True)
class PluginSkillEntry:
    plugin_id: str
    name: str
    link_name: str
    source_dir: Path
    active_link: Path
    scopes: tuple[str, ...]
    description_bytes: int

    def option_dict(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "name": self.name,
            "link": self.link_name,
            "path": str(self.source_dir),
            "active_link": str(self.active_link),
            "scopes": list(self.scopes),
        }


@dataclass(frozen=True)
class PluginMcpEntry:
    name: str
    plugin_id: str
    server_id: str
    command: str
    args: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    scopes: tuple[str, ...]
    eager_hint: str
    timeout_seconds: int
    healthy: bool
    runtime_status: str

    def env_dict(self) -> dict[str, str]:
        return dict(self.env)

    def mcp_config_entry(self) -> dict[str, Any]:
        """Standard 3-key stdio MCP server entry accepted by strict Harness schemas."""
        return {
            "command": self.command,
            "args": list(self.args),
            "env": dict(self.env),
        }

    def meta_entry(self) -> dict[str, Any]:
        return {
            "plugin_id": self.plugin_id,
            "server_id": self.server_id,
            "eager_hint": self.eager_hint,
            "timeout_seconds": self.timeout_seconds,
            "healthy": self.healthy,
            "runtime_status": self.runtime_status,
        }


@dataclass(frozen=True)
class TurnPluginBundle:
    scope: str
    tool_limit: str
    mcp_blocked: bool
    skills_blocked: bool
    active_skills_dir: Path | None
    skills: tuple[PluginSkillEntry, ...]
    mcp_servers: tuple[PluginMcpEntry, ...]
    warnings: tuple[str, ...]


def resolve_turn_scope(ctx, is_butler: bool = False, is_lead: bool = False) -> str:
    """Resolve the plugin scope (``topic``, ``butler`` or ``lead``) for a turn."""
    if is_lead or tool_limit(ctx) == LEAD:
        return SCOPE_LEAD
    if is_butler:
        return SCOPE_BUTLER
    return SCOPE_TOPIC


def is_plugin_healthy(
    record: Mapping[str, Any],
    manifest: plugin_manifest.Manifest,
    runtime_entry: Mapping[str, Any] | None,
) -> tuple[bool, str]:
    """Check whether a plugin's runtime state is healthy enough for fail-closed MCP mounting."""
    if not record.get("enabled", False):
        return False, "disabled"
    rt_spec = manifest.runtime
    activation = rt_spec.activation if rt_spec is not None else "declarative"
    if isinstance(runtime_entry, Mapping) and runtime_entry:
        if bool(runtime_entry.get("circuit_open", False)):
            return False, "error_paused"
        auth_state = str(runtime_entry.get("auth_state", ""))
        if auth_state in _UNHEALTHY_AUTH_STATES:
            return False, f"auth_{auth_state}"
        status = str(runtime_entry.get("status", "")).strip()
        if status in ("running", "ready"):
            return True, status
        if status == "stopped" and activation in ("on_call", "declarative"):
            return True, "stopped"
        return False, status or "unhealthy"
    if rt_spec is None:
        return True, "declarative"
    if activation == "on_call":
        return True, "stopped"
    return False, "stopped"


def _resolve_venv_dir(paths: plugin_store.PluginPaths, plugin_id: str, record: Mapping[str, Any]) -> Path | None:
    venv_name = str(record.get("venv_name", "")).strip()
    if not venv_name or "/" in venv_name or "\\" in venv_name or ".." in Path(venv_name).parts:
        return None
    install_root = paths.plugin_install_root(plugin_id).resolve()
    candidate = (install_root / venv_name).resolve()
    if not candidate.is_relative_to(install_root) or not candidate.is_dir():
        return None
    return candidate


def _check_no_shell_command(raw_command: str, expanded_command: str) -> str:
    for candidate in (raw_command, expanded_command):
        if candidate in plugin_manifest.DISALLOWED_MCP_COMMANDS:
            return f"禁止裸 shell 或下载器命令: {raw_command!r}"
        base = Path(candidate).name.lower()
        if base in _DISALLOWED_BASENAMES:
            return f"禁止裸 shell 或下载器命令: {raw_command!r}"
    return ""


def _expand_scoped_path(template: str, prefix: str, base_dir: Path, preserve_symlink: bool) -> tuple[str, str]:
    rel = template[len(prefix):]
    if not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        return "", f"非法路径模板: {template!r}"
    if any(part == ".." for part in Path(rel).parts):
        return "", f"禁止路径穿越: {template!r}"
    joined = Path(os.path.normpath(str(base_dir / rel)))
    base_norm = Path(os.path.normpath(str(base_dir)))
    if not joined.is_relative_to(base_norm):
        return "", f"路径越出插件目录: {template!r}"
    if not preserve_symlink:
        resolved = joined.resolve()
        if not resolved.is_relative_to(base_dir.resolve()):
            return "", f"符号链接越出插件目录: {template!r}"
        return str(resolved), ""
    return str(joined), ""


def validate_and_expand_mcp_command(
    raw_command: str,
    version_dir: Path,
    venv_dir: Path | None,
) -> tuple[str, str]:
    """Expand ``${plugin_dir}``/``${plugin_venv}`` to an absolute path and statically block bare shell commands."""
    if not isinstance(raw_command, str) or not raw_command.strip() or "\x00" in raw_command:
        return "", "MCP command 不能为空或包含空字节"
    cmd = raw_command.strip()
    shell_err = _check_no_shell_command(cmd, cmd)
    if shell_err:
        return "", shell_err

    if cmd.startswith("${plugin_venv}/"):
        if venv_dir is None:
            return "", "插件未准备独立 venv，无法展开 ${plugin_venv}"
        # Keep the venv interpreter symlink path intact so Python detects its virtual environment from argv[0].
        expanded, err = _expand_scoped_path(cmd, "${plugin_venv}/", venv_dir, preserve_symlink=True)
    elif cmd.startswith("${plugin_dir}/"):
        expanded, err = _expand_scoped_path(cmd, "${plugin_dir}/", version_dir, preserve_symlink=False)
    elif cmd.startswith("/"):
        return "", f"禁止直接声明插件目录外的绝对命令: {cmd!r}"
    elif _PLACEHOLDER_RE.search(cmd):
        return "", f"包含未受支持的占位符: {cmd!r}"
    else:
        expanded, err = _expand_scoped_path(f"${{plugin_dir}}/{cmd}", "${plugin_dir}/", version_dir, preserve_symlink=False)

    if err:
        return "", err
    if _PLACEHOLDER_RE.search(expanded):
        return "", f"存在未展开占位符: {cmd!r}"
    shell_err = _check_no_shell_command(cmd, expanded)
    if shell_err:
        return "", shell_err
    if not os.path.isabs(expanded) or not os.path.isfile(expanded):
        return "", f"MCP 可执行文件不存在: {expanded}"
    return expanded, ""


def expand_mcp_args(
    raw_args: list[str],
    version_dir: Path,
    venv_dir: Path | None,
) -> tuple[tuple[str, ...], str]:
    """Expand ``${plugin_dir}`` and ``${plugin_venv}`` inside MCP server argv entries safely."""
    expanded_args: list[str] = []
    for raw in raw_args:
        if not isinstance(raw, str) or "\x00" in raw:
            return (), "MCP args 包含非法参数"
        if raw.startswith("${plugin_venv}/"):
            if venv_dir is None:
                return (), "插件未准备独立 venv，无法展开参数中的 ${plugin_venv}"
            value, err = _expand_scoped_path(raw, "${plugin_venv}/", venv_dir, preserve_symlink=True)
            if err:
                return (), err
        elif raw.startswith("${plugin_dir}/"):
            value, err = _expand_scoped_path(raw, "${plugin_dir}/", version_dir, preserve_symlink=False)
            if err:
                return (), err
        else:
            if "${plugin_venv}" in raw and venv_dir is None:
                return (), "插件未准备独立 venv，无法展开参数中的 ${plugin_venv}"
            value = raw.replace("${plugin_dir}", str(version_dir))
            if venv_dir is not None:
                value = value.replace("${plugin_venv}", str(venv_dir))
        if _PLACEHOLDER_RE.search(value):
            return (), f"MCP 参数包含未受支持的占位符: {raw!r}"
        expanded_args.append(value)
    return tuple(expanded_args), ""


def build_mcp_env(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    manifest: plugin_manifest.Manifest,
    version_dir: Path,
    env_keys: list[str],
) -> tuple[tuple[str, str], ...]:
    """Build the minimal non-secret environment mapping requested by ``mcp_servers[].env_keys``."""
    values = {
        "COVEY_PLUGIN_ID": plugin_id,
        "COVEY_PLUGIN_VERSION": manifest.version,
        "COVEY_PLUGIN_DIR": str(version_dir),
        "COVEY_PLUGIN_DATA_DIR": str(paths.plugin_data_dir(plugin_id).resolve()),
        "COVEY_PLUGIN_PROTOCOL": str(plugin_manifest.PLUGIN_PROTOCOL_VERSION),
    }
    allowed = {key: values[key] for key in plugin_manifest.MCP_ENV_KEYS}
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for key in env_keys:
        if key in allowed and key not in seen:
            pairs.append((key, allowed[key]))
            seen.add(key)
    return tuple(pairs)


def mcp_server_name(plugin_id: str, server_id: str, used: set[str]) -> str:
    """Derive a deterministic, unique, strict-schema (<=32 chars) MCP server name that never collides with core."""
    raw = server_id if server_id == plugin_id or server_id.startswith(f"{plugin_id}-") else f"{plugin_id}-{server_id}"
    cleaned = re.sub(r"[^A-Za-z0-9_-]", "-", raw).strip("-") or "plugin"
    if cleaned in CORE_MCP_SERVERS:
        cleaned = f"p-{cleaned}"
    digest = hashlib.sha256(f"{plugin_id}/{server_id}".encode("utf-8")).hexdigest()[:8]
    max_len = 32
    prefix_limit = max_len - 1 - len(digest)
    if len(cleaned) > max_len:
        cleaned = f"{cleaned[:prefix_limit].rstrip('-_')}-{digest}"
    candidate = cleaned
    counter = 0
    while candidate in used or candidate in CORE_MCP_SERVERS or not SERVER_NAME_RE.fullmatch(candidate):
        counter += 1
        tag = digest if counter == 1 else f"{digest[:6]}{counter:02d}"
        candidate = f"{cleaned[:prefix_limit].rstrip('-_')}-{tag}"
    used.add(candidate)
    return candidate


def _collect_plugin_skills(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    version_dir: Path,
    manifest: plugin_manifest.Manifest,
    scope: str,
    warnings: list[str],
) -> list[PluginSkillEntry]:
    decl = manifest.contributes().get("declarative")
    if not isinstance(decl, dict):
        return []
    out: list[PluginSkillEntry] = []
    for item in decl.get("skills") or ():
        if not isinstance(item, dict):
            continue
        scopes = tuple(str(s) for s in (item.get("scopes") or (SCOPE_TOPIC,)) if str(s) in VALID_SCOPES)
        if scope not in scopes:
            continue
        skill_name = str(item.get("name", "")).strip()
        rel_path = str(item.get("path", "")).strip()
        if not skill_name or not rel_path:
            continue
        target = (version_dir / rel_path).resolve()
        if not target.is_relative_to(version_dir) or not (target / "SKILL.md").is_file():
            warnings.append(f"{plugin_id}/{skill_name}: 技能目录无效或缺少 SKILL.md，已跳过")
            continue
        link_name = f"{plugin_id}-{skill_name}"
        active_link = paths.active_skills_dir / link_name
        desc_bytes = plugin_store._skill_description_bytes(target / "SKILL.md")
        out.append(
            PluginSkillEntry(
                plugin_id=plugin_id,
                name=skill_name,
                link_name=link_name,
                source_dir=target,
                active_link=active_link,
                scopes=scopes,
                description_bytes=desc_bytes,
            )
        )
    return out


def _collect_plugin_mcps(
    paths: plugin_store.PluginPaths,
    record: Mapping[str, Any],
    version_dir: Path,
    manifest: plugin_manifest.Manifest,
    scope: str,
    runtime_entry: Mapping[str, Any] | None,
    used_names: set[str],
    warnings: list[str],
) -> list[PluginMcpEntry]:
    servers = manifest.contributes().get("mcp_servers")
    if not isinstance(servers, list) or not servers:
        return []
    venv_dir = _resolve_venv_dir(paths, manifest.id, record)
    healthy, runtime_status = is_plugin_healthy(record, manifest, runtime_entry)
    out: list[PluginMcpEntry] = []
    for raw in servers:
        if not isinstance(raw, dict):
            continue
        if raw.get("transport", "stdio") != "stdio":
            warnings.append(f"{manifest.id}/{raw.get('id', '?')}: 跳过非 stdio MCP")
            continue
        scopes = tuple(str(s) for s in (raw.get("scopes") or (SCOPE_TOPIC,)) if str(s) in VALID_SCOPES)
        if scope not in scopes:
            continue
        server_id = str(raw.get("id", "")).strip()
        if not server_id:
            continue
        command, cmd_err = validate_and_expand_mcp_command(str(raw.get("command", "")), version_dir, venv_dir)
        if cmd_err:
            warnings.append(f"{manifest.id}/{server_id}: {cmd_err}")
            continue
        args, args_err = expand_mcp_args(list(raw.get("args") or ()), version_dir, venv_dir)
        if args_err:
            warnings.append(f"{manifest.id}/{server_id}: {args_err}")
            continue
        env_pairs = build_mcp_env(paths, manifest.id, manifest, version_dir, list(raw.get("env_keys") or ()))
        eager_hint = "eager" if raw.get("eager_hint") == "eager" else "lazy"
        timeout = int(raw.get("timeout_seconds", 60)) if type(raw.get("timeout_seconds", 60)) is int else 60
        timeout = max(1, min(300, timeout))
        name = mcp_server_name(manifest.id, server_id, used_names)
        out.append(
            PluginMcpEntry(
                name=name,
                plugin_id=manifest.id,
                server_id=server_id,
                command=command,
                args=args,
                env=env_pairs,
                scopes=scopes,
                eager_hint=eager_hint,
                timeout_seconds=timeout,
                healthy=healthy,
                runtime_status=runtime_status,
            )
        )
    return out


def prepare_turn(
    ctx,
    paths: plugin_store.PluginPaths | None = None,
    view: PluginStaticView | None = None,
    *,
    is_butler: bool = False,
    is_lead: bool = False,
) -> TurnPluginBundle:
    """Assemble static plugin skills and validated stdio MCP servers for one turn (zero subprocess spawns)."""
    limit = tool_limit(ctx) or ""
    scope = resolve_turn_scope(ctx, is_butler=is_butler, is_lead=is_lead)
    mcp_blocked = limit in BLOCKED_TOOL_LIMITS
    skills_blocked = limit in BLOCKED_TOOL_LIMITS or scope in COORDINATOR_SCOPES

    # Local hub plugin paths do not exist on remote devices.
    if getattr(ctx, "device", ""):
        return TurnPluginBundle(scope, limit, True, True, None, (), (), ())
    if mcp_blocked and skills_blocked:
        return TurnPluginBundle(scope, limit, True, True, None, (), (), ())

    effective_view = view
    if effective_view is None:
        resolved = paths or plugin_store.resolve_paths(state_dir=getattr(ctx, "state_dir", None))
        effective_view = PluginStaticView(resolved)
    effective_paths = effective_view.paths

    entries = effective_view.enabled_entries()
    if not entries:
        return TurnPluginBundle(scope, limit, mcp_blocked, skills_blocked, None, (), (), ())

    runtime_map = effective_view.runtime_snapshots()
    skills: list[PluginSkillEntry] = []
    mcps: list[PluginMcpEntry] = []
    warnings: list[str] = []
    used_names: set[str] = set(CORE_MCP_SERVERS)

    for record, version_dir, manifest in entries:
        if not skills_blocked:
            skills.extend(_collect_plugin_skills(effective_paths, manifest.id, version_dir, manifest, scope, warnings))
        if not mcp_blocked:
            mcps.extend(
                _collect_plugin_mcps(
                    effective_paths,
                    record,
                    version_dir,
                    manifest,
                    scope,
                    runtime_map.get(manifest.id),
                    used_names,
                    warnings,
                )
            )

    active_dir = effective_view.active_skills_dir()
    return TurnPluginBundle(
        scope=scope,
        tool_limit=limit,
        mcp_blocked=mcp_blocked,
        skills_blocked=skills_blocked,
        active_skills_dir=active_dir if active_dir.is_dir() else None,
        skills=tuple(skills),
        mcp_servers=tuple(mcps),
        warnings=tuple(warnings),
    )


def ordered_mcp_servers(
    servers: Mapping[str, Any],
    plugin_meta: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return ``servers`` ordered with core Bridge servers first and plugin MCP servers strictly last."""
    meta = plugin_meta if isinstance(plugin_meta, Mapping) else {}
    ordered: dict[str, Any] = {}
    for core_name in CORE_ORDER:
        if core_name in servers:
            ordered[core_name] = servers[core_name]
    for name, value in servers.items():
        if name not in ordered and name not in meta:
            ordered[name] = value
    for name, value in servers.items():
        if name not in ordered:
            ordered[name] = value
    return ordered


def effective_mcp_config(ctx) -> dict[str, Any] | None:
    """Return the turn's effective ``mcp_config`` with restricted-turn stripping and core-first ordering."""
    options = getattr(ctx, "options", None)
    if not isinstance(options, Mapping):
        return None
    limit = tool_limit(ctx)
    if limit == CONSULT:
        return None
    raw = options.get("mcp_config")
    if not isinstance(raw, Mapping):
        return None
    servers = raw.get("mcpServers")
    if not isinstance(servers, Mapping) or not servers:
        return None
    meta = options.get(MCP_META_OPTION)
    plugin_meta = meta if isinstance(meta, Mapping) else {}
    filtered = {
        name: spec
        for name, spec in servers.items()
        if not (limit in BLOCKED_TOOL_LIMITS and name in plugin_meta)
    }
    if not filtered:
        return None
    return {**raw, "mcpServers": ordered_mcp_servers(filtered, plugin_meta)}


def apply_to_context(ctx, bundle: TurnPluginBundle):
    """Merge ``bundle`` into ``ctx.options`` without disturbing turns that have no active plugins."""
    options = dict(ctx.options)
    changed = False

    if bundle.mcp_blocked:
        old_meta = options.pop(MCP_META_OPTION, None)
        if old_meta is not None:
            changed = True
        if isinstance(old_meta, Mapping) and isinstance(options.get("mcp_config"), Mapping):
            raw_cfg = options["mcp_config"]
            raw_servers = raw_cfg.get("mcpServers")
            if isinstance(raw_servers, Mapping):
                kept = {k: v for k, v in raw_servers.items() if k not in old_meta}
                if len(kept) != len(raw_servers):
                    changed = True
                    if kept:
                        options["mcp_config"] = {**raw_cfg, "mcpServers": kept}
                    else:
                        options.pop("mcp_config", None)
    elif bundle.mcp_servers:
        existing_cfg = options.get("mcp_config")
        existing_servers = dict(existing_cfg.get("mcpServers") or {}) if isinstance(existing_cfg, Mapping) else {}
        plugin_meta = dict(options.get(MCP_META_OPTION) or {}) if isinstance(options.get(MCP_META_OPTION), Mapping) else {}
        for entry in bundle.mcp_servers:
            if entry.name in existing_servers and entry.name not in plugin_meta:
                continue
            existing_servers[entry.name] = entry.mcp_config_entry()
            plugin_meta[entry.name] = entry.meta_entry()
        merged = ordered_mcp_servers(existing_servers, plugin_meta)
        base_cfg = dict(existing_cfg) if isinstance(existing_cfg, Mapping) else {}
        base_cfg["mcpServers"] = merged
        options["mcp_config"] = base_cfg
        options[MCP_META_OPTION] = plugin_meta
        options[TURN_SCOPE_OPTION] = bundle.scope
        changed = True

    if bundle.skills_blocked:
        for key in (SKILLS_OPTION, SKILLS_DIR_OPTION):
            if key in options:
                options.pop(key, None)
                changed = True
    elif bundle.skills:
        options[SKILLS_OPTION] = [item.option_dict() for item in bundle.skills]
        if bundle.active_skills_dir is not None:
            options[SKILLS_DIR_OPTION] = str(bundle.active_skills_dir)
        options[TURN_SCOPE_OPTION] = bundle.scope
        changed = True

    return dataclasses.replace(ctx, options=options) if changed else ctx


def _is_safe_workspace_for_skills(workdir: Path) -> bool:
    try:
        resolved = workdir.resolve()
    except OSError:
        return False
    where = str(resolved)
    if where in _SYSTEM_HOME_ROOTS:
        return False
    try:
        if resolved == Path.home().resolve():
            return False
    except OSError:
        pass
    skills_dir = resolved / ".skills"
    if not skills_dir.is_dir() or skills_dir.is_symlink():
        return False
    return (
        (resolved / ".covey-home").is_file()
        or (resolved / ".claude" / "skills").exists()
        or (resolved / ".agents" / "skills").exists()
    )


def sync_workspace_plugin_skills(
    workdir: Path,
    bundle: TurnPluginBundle,
    external: bool = False,
) -> tuple[bool, tuple[PluginSkillEntry, ...]]:
    """Sync topic-scoped plugin skill symlinks into ``<workdir>/.skills/_covey_plugins/`` without touching user home.

    Returns ``(workspace_projected, unprojected_skills)``. Never creates ``.skills/`` in a taken-over directory that
    lacks one, and never modifies ``~/.claude/skills``, ``~/.codex/skills`` or ``~/.agents/skills``.
    """
    if external or bundle.skills_blocked:
        return False, ()
    if not _is_safe_workspace_for_skills(workdir):
        return False, bundle.skills

    skills_root = workdir.resolve() / ".skills"
    managed_dir = skills_root / PLUGIN_SKILLS_SUBDIR
    if managed_dir.is_symlink():
        return False, bundle.skills

    # Only project topic-scoped skills into the shared workspace .skills/ directory so concurrent butler/lead
    # turns neither overwrite topic skills nor leak butler-only skills into ordinary topics.
    topic_skills = tuple(item for item in bundle.skills if SCOPE_TOPIC in item.scopes)
    extra_skills = tuple(item for item in bundle.skills if SCOPE_TOPIC not in item.scopes)
    if not topic_skills:
        if bundle.scope == SCOPE_TOPIC and managed_dir.is_dir():
            lock_path = skills_root / f".{PLUGIN_SKILLS_SUBDIR}.lock"
            try:
                with file_lock(lock_path):
                    if managed_dir.is_dir() and not managed_dir.is_symlink():
                        shutil.rmtree(managed_dir, ignore_errors=True)
            except OSError as exc:
                LOG.warning("failed to clean stale plugin skills dir %s: %s", managed_dir, exc)
        return False, extra_skills

    lock_path = skills_root / f".{PLUGIN_SKILLS_SUBDIR}.lock"
    try:
        with file_lock(lock_path):
            stage_dir = Path(tempfile.mkdtemp(prefix=f".{PLUGIN_SKILLS_SUBDIR}.", dir=skills_root))
            os.chmod(stage_dir, 0o700)
            try:
                for item in topic_skills:
                    target = item.active_link if item.active_link.exists() else item.source_dir
                    os.symlink(target, stage_dir / item.link_name)
                backup = skills_root / f".{PLUGIN_SKILLS_SUBDIR}-old.{os.getpid()}"
                if backup.exists() or backup.is_symlink():
                    shutil.rmtree(backup, ignore_errors=True)
                if managed_dir.exists():
                    os.replace(managed_dir, backup)
                os.replace(stage_dir, managed_dir)
                if backup.exists() or backup.is_symlink():
                    shutil.rmtree(backup, ignore_errors=True)
            except BaseException:
                shutil.rmtree(stage_dir, ignore_errors=True)
                raise
    except OSError as exc:
        LOG.warning("failed to project plugin skills into %s: %s", managed_dir, exc)
        return False, bundle.skills
    return True, extra_skills


def skills_prompt_note(skills: tuple[PluginSkillEntry, ...]) -> str:
    """Compact single-turn skill path guidance when workspace ``.skills/`` projection is unavailable or partial."""
    if not skills:
        return ""
    lines = ["[已启用的插件技能（需要时按路径读取对应 SKILL.md）]"]
    for item in skills:
        skill_path = (item.active_link if item.active_link.exists() else item.source_dir) / "SKILL.md"
        lines.append(f"- {item.plugin_id}/{item.name}：`{skill_path}`")
    return "\n".join(lines)


def turn_skill_links(ctx) -> tuple[tuple[str, Path], ...]:
    """Return ``(link_name, target_dir)`` pairs for isolated-home Harnesses (empty on restricted/coordinator/device turns)."""
    options = getattr(ctx, "options", None)
    if not isinstance(options, Mapping) or getattr(ctx, "device", ""):
        return ()
    limit = tool_limit(ctx)
    if limit in BLOCKED_TOOL_LIMITS or limit == LEAD:
        return ()
    if str(options.get(TURN_SCOPE_OPTION) or "") in COORDINATOR_SCOPES:
        return ()
    raw_cfg = options.get("mcp_config")
    raw_servers = raw_cfg.get("mcpServers") if isinstance(raw_cfg, Mapping) else None
    if isinstance(raw_servers, Mapping) and MCP_SERVER in raw_servers:
        return ()
    return _skill_links_from_options(options)


agy_skill_links = turn_skill_links


def _skill_links_from_options(options: Mapping[str, Any]) -> tuple[tuple[str, Path], ...]:
    pairs: list[tuple[str, Path]] = []
    seen: set[str] = set()
    items = options.get(SKILLS_OPTION)
    if isinstance(items, (list, tuple)):
        for item in items:
            if not isinstance(item, Mapping):
                continue
            link_name = str(item.get("link", "")).strip()
            raw_path = str(item.get("path", "")).strip()
            if not link_name or "/" in link_name or "\\" in link_name or ".." in Path(link_name).parts or link_name in seen:
                continue
            if not raw_path or not os.path.isabs(raw_path):
                continue
            target = Path(raw_path)
            if target.is_dir() and (target / "SKILL.md").is_file():
                pairs.append((link_name, target))
                seen.add(link_name)
        return tuple(pairs)

    raw_dir = options.get(SKILLS_DIR_OPTION)
    if isinstance(raw_dir, str) and raw_dir and os.path.isabs(raw_dir):
        skills_dir = Path(raw_dir)
        if skills_dir.is_dir():
            for child in sorted(skills_dir.iterdir()):
                name = child.name
                if name.startswith(".") or name in seen:
                    continue
                if child.is_dir() and (child / "SKILL.md").is_file():
                    pairs.append((name, child.resolve()))
                    seen.add(name)
    return tuple(pairs)


def select_bounded_mcp_servers(
    options: Mapping[str, Any],
    limit_count: int = 4,
) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Filter and trim MCP servers for strict bounded Harnesses (core priority, healthy-only, absolute stdio, <= ``limit_count``)."""
    limit = options.get("tool_limit")
    if limit in (READ, CONSULT):
        return {}, []
    raw_cfg = options.get("mcp_config")
    if not isinstance(raw_cfg, Mapping):
        return {}, []
    raw_servers = raw_cfg.get("mcpServers")
    if not isinstance(raw_servers, Mapping) or not raw_servers:
        return {}, []
    meta = options.get(MCP_META_OPTION)
    plugin_meta = meta if isinstance(meta, Mapping) else {}

    ordered = ordered_mcp_servers(raw_servers, plugin_meta)
    selected: dict[str, dict[str, Any]] = {}
    skipped: list[str] = []

    for name, server in ordered.items():
        if not isinstance(name, str) or not SERVER_NAME_RE.fullmatch(name) or not isinstance(server, Mapping):
            skipped.append(f"{name}: 配置格式无效")
            continue
        is_plugin = name in plugin_meta
        if is_plugin and limit == PROXY:
            skipped.append(f"{name}: 代答轮禁止插件 MCP")
            continue
        if is_plugin:
            info = plugin_meta.get(name) if isinstance(plugin_meta.get(name), Mapping) else {}
            if not bool(info.get("healthy", False)):
                skipped.append(f"{name}: 插件未处于健康态（{info.get('runtime_status', 'unhealthy')}）")
                continue
        cmd = server.get("command")
        if not isinstance(cmd, str) or not os.path.isabs(cmd):
            skipped.append(f"{name}: command 不是绝对路径")
            continue
        if _check_no_shell_command(cmd, cmd):
            skipped.append(f"{name}: 禁止裸 shell 命令")
            continue
        if is_plugin and not os.path.isfile(cmd):
            skipped.append(f"{name}: 可执行文件不存在")
            continue
        args = server.get("args", [])
        env = server.get("env", {})
        if (not isinstance(args, list) or not all(isinstance(a, str) for a in args)
                or not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
            skipped.append(f"{name}: args 或 env 格式无效")
            continue
        if len(selected) >= limit_count:
            skipped.append(f"{name}: 超过 MCP 数量上限 {limit_count}")
            continue
        entry: dict[str, Any] = {"command": cmd}
        if is_plugin or "args" in server:
            entry["args"] = list(args)
        if is_plugin or "env" in server:
            entry["env"] = dict(env)
        selected[name] = entry

    return selected, skipped
