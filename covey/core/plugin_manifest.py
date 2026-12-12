"""Parse and validate ``covey-plugin.json`` v1 manifests, capability slots, SemVer ranges and permissions digests.

The host reads a plugin's static manifest without starting any child process or importing plugin code, allowing
compatibility checks, permission previews, upgrade diffing and per-turn static skill/MCP assembly. Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from covey.core import plugin_schema

MANIFEST_FILENAME = "covey-plugin.json"
MANIFEST_VERSION = 1
PLUGIN_PROTOCOL_VERSION = 1
_FALLBACK_COVEY_VERSION = "0.3.1"
_PYPROJECT_VERSION_RE = re.compile(r'^\s*version\s*=\s*"([^"]+)"', re.MULTILINE)
_PROJECT_SECTION_RE = re.compile(r"^\s*\[project\]\s*$", re.MULTILINE)
_NEXT_SECTION_RE = re.compile(r"^\s*\[", re.MULTILINE)
_AGENT_DIR_RE = re.compile(r"^\.[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
USER_CONNECTOR_CAPS = frozenset({"inbox", "read_tools", "write_actions"})
MAX_MANIFEST_BYTES = 256 * 1024
MAX_SECRETS = 32
MAX_NAME_CHARS = 40
MAX_DESCRIPTION_CHARS = 200
MAX_RISK_NOTICE_CHARS = 400
MAX_SKILL_DESCRIPTION_BYTES = 1024
MAX_SETTINGS_CHECK_TIMEOUT = 15
MAX_WORKBENCH_ENTRIES = 3
MAX_HOST_DIRS = 4
MAX_DETAIL_ROWS = 4
MAX_DETAIL_ROW_FIELDS = 4

# Unified across runtime, channel adapters and web plugin center (2-32 chars).
PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{1,31}$")
WORKBENCH_ENTRY_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
HYPHEN_PLUGIN_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,31}$")
ACP_AGENT_ID_RE = re.compile(r"^[a-z][a-z0-9-]{0,30}$")
QUOTA_SOURCE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}$")
ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
CONFIG_KEY_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$")
SEMVER_RE = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?$")
SECRET_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
HOST_RE = re.compile(r"^(?=.{1,253}$)(?:\*\.)?(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)*[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
_PLACEHOLDER_RE = re.compile(r"\$\{[^}]+\}")

RUN_STATUSES = (
    "running",
    "stopped",
    "starting",
    "needs_setup",
    "disabled",
    "error",
    "error_paused",
    "incompatible",
)
AUTH_STATES = (
    "none",
    "signed_in",
    "signed_out",
    "pending",
    "expired",
    "error",
    "unknown",
)
RUNTIME_KINDS = ("python_venv", "binary", "node_cli", "core_hook")
ACTIVATION_MODES = ("on_startup", "on_call")
CAPABILITY_SLOTS = (
    "channel", "connector", "declarative", "core_hook", "acp_agent", "quota_source", "workbench", "model_gateway",
    "background_monitor",
)
WORKBENCH_TEMPLATES = ("im_chat", "inbox_source", "external_link", "list_detail", "dashboard")
WORKBENCH_BADGE_MODES = ("none", "dot", "count", "dot_or_count")
WORKBENCH_ICONS = (
    "message-square",
    "message-circle",
    "mail",
    "calendar",
    "check-square",
    "bell",
    "rss",
    "inbox",
    "code",
    "git-pull-request",
    "activity",
    "file-text",
    "users",
    "wrench",
    "compass",
    "layout-grid",
    "globe",
    "terminal",
    "database",
    "folder",
    "bookmark",
    "search",
    "clock",
    "external-link",
)
WORKBENCH_FORBIDDEN_KEYS = frozenset({"order", "pinned", "group", "html", "iframe_url"})
WORKBENCH_ENTRY_KEYS = frozenset({
    "id",
    "title",
    "short_title",
    "icon",
    "template",
    "badge_mode",
    "capabilities",
    "open_external_label",
    "external_url",
    "description",
})
WORKBENCH_CAPABILITY_KEYS = frozenset({
    "search_contacts",
    "search_chats",
    "open_dm",
    "group_members",
    "mentions",
    "mention_all",
    "reply",
    "reply_in_thread",
    "send_text",
    "send_image",
    "send_file",
    "read_never_marks_read",
    "dirty_hint_realtime",
    "prefill_draft",
    "readonly",
    "external_open",
    "refresh",
    "media_read",
    "media_file_read",
    "rich_card",
    "pinned_expand",
    "avatars",
    "folders",
    "filter_unread",
    "filter_mention",
    "topic_threads",
    "local_mark_read",
    "merge_forward_detail",
    "emoji_assets",
    "message_read_state",
    "search_in_chat",
    "search_remote_messages",
    "forward_message",
    "recall_own_message",
    "edit_own_message",
    "link_preview",
    "emoji_catalog",
    "chat_info",
    "user_profile",
    "set_chat_pin",
    "set_chat_mute",
    "send_markdown",
    "search_filters",
    "chat_resources",
})
# Workbench capabilities that change something on the chat platform beyond plain text: each enters ``permissions_digest``
# only when declared true (older manifests keep their digest) and turning one on asks the owner again on upgrade.
WORKBENCH_WRITE_GRANTS: dict[str, str] = {
    "send_image": "新增工作台发图片能力（send_image）",
    "send_file": "新增工作台发文件能力（send_file）",
    "forward_message": "新增工作台转发消息能力（forward_message）",
    "recall_own_message": "新增工作台撤回自己消息能力（recall_own_message）",
    "edit_own_message": "新增工作台编辑自己消息能力（edit_own_message）",
    "set_chat_pin": "新增工作台置顶会话能力（set_chat_pin），会改原应用里的会话列表",
    "set_chat_mute": "新增工作台会话免打扰能力（set_chat_mute），会改原应用里的会话列表",
}
AUTH_MODES = ("multi_step", "fields", "none")
AUTH_STEP_KINDS = ("qr", "scanned", "pin", "fields", "external_verify", "device_code")
# Why a login step failed, as a plugin reports it in ``error_kind``; the page words each one and picks the next button.
AUTH_ERROR_KINDS = ("network", "unavailable", "tool_missing", "cancelled", "expired", "policy_blocked", "not_authorized")
# Credential directories of the machine itself: no plugin may ask the host to hand these over.
HOST_DIR_DENIED_ROOTS = frozenset({".ssh", ".gnupg"})
RISK_LEVELS = ("low", "medium", "high")
RISK_RANK = {"low": 0, "medium": 1, "high": 2}
WRITE_CONFIRMATIONS = ("none", "confirm_external", "confirm_always")
WRITE_CONFIRM_RANK = {"confirm_always": 2, "confirm_external": 1, "none": 0}
SCOPES_ALLOWED = frozenset({"topic", "butler", "lead"})
ACP_PERMISSIONS = ("auto", "safe")
ACP_VERIFIABLE = ("read_only", "consult")
MIN_QUOTA_INTERVAL = 45
MAX_QUOTA_INTERVAL = 86400
DEFAULT_QUOTA_INTERVAL = 300
DEFAULT_QUOTA_TIMEOUT = 15
MAX_QUOTA_TIMEOUT = 120
DISALLOWED_MCP_COMMANDS = frozenset({
    "sh", "bash", "zsh", "dash", "ksh", "csh", "fish", "curl", "wget", "env",
    "/bin/sh", "/bin/bash", "/usr/bin/env", "/bin/zsh", "/bin/dash",
})
DISALLOWED_PLUGIN_ENV_NAMES = frozenset({
    "PATH", "HOME", "USER", "SHELL", "IFS", "ENV", "BASH_ENV",
    "LD_PRELOAD", "LD_LIBRARY_PATH", "DYLD_INSERT_LIBRARIES", "DYLD_LIBRARY_PATH",
    "PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
})

TOP_KEYS = frozenset({
    "manifest_version",
    "id",
    "name",
    "version",
    "description",
    "publisher",
    "homepage",
    "license",
    "official_protocol",
    "risk_notice",
    "engines",
    "runtime",
    "contributes",
    "auth",
    "configuration",
    "secrets",
    "settings_check",
    "permissions",
})
KNOWN_CONTRIBUTES_KEYS = frozenset({
    "channel",
    "connector",
    "declarative",
    "mcp_servers",
    "acp_agent",
    "quota_source",
    "workbench",
    "settings_pages",
    "detail_rows",
    "model_gateways",
    "background_monitor",
})
MAX_SETTINGS_PAGES = 4
DETAIL_ROW_KEYS = frozenset({"id", "title", "description", "fields"})
HOST_DIR_KEYS = frozenset({"path", "env", "title"})
SETTINGS_PAGE_KEYS = frozenset({"id", "title", "description", "icon", "replaces", "route"})
SETTINGS_PAGE_REPLACES = frozenset({"", "proxy"})
MAX_AUTH_TRACKS = 4
AUTH_TRACK_KEYS = frozenset({
    "id",
    "label",
    "connection_provider",
    "optional",
    "unofficial",
    "can_login",
    "can_logout",
    "hint",
    "default_state",
    "login_label",
})
ENGINES_KEYS = frozenset({"covey", "plugin_protocol"})
RUNTIME_KEYS = frozenset({
    "kind",
    "entry",
    "python_requires",
    "requirements",
    "activation",
    "idle_timeout_seconds",
    "ready_timeout_seconds",
    "rpc_timeout_seconds",
})
AUTH_KEYS = frozenset({
    "connection_provider",
    "mode",
    "supported_steps",
    "requires_login_after_install",
    "tracks",
    "status_rpc",
    "notice",
    "title",
})
SECRET_SPEC_KEYS = frozenset({"key", "title", "description", "managed_by", "required"})
SETTINGS_CHECK_KEYS = frozenset({"enabled", "timeout_seconds", "command", "args", "env_from_config"})
PERMISSIONS_KEYS = frozenset({
    "network_hosts",
    "local_data",
    "connections",
    "write_confirmation",
    "risk_level",
    "summary",
    "host_dirs",
    "system_alerts",
    "home_read",
})
CHANNEL_KEYS = frozenset({"id", "display_name", "connection_provider", "capabilities", "yields"})
CHANNEL_FORMATS = ("markdown", "plain")
CHANNEL_ASK_MODES = ("buttons", "text", "none")
CHANNEL_CAPABILITY_BOOL_KEYS = frozenset({
    "rich_cards",
    "cardkit_stream",
    "threads",
    "reactions",
    "pins",
    "menus",
    "typing",
    "edit_message",
    "recall",
    "images_in",
    "files_in",
    "voice_in",
    "images_out",
    "files_out",
    "supports_group",
    "impersonates_owner",
})
CHANNEL_CAPABILITY_KEYS = frozenset({
    "format",
    "max_text",
    "asks",
    "reply_window_hours",
    *CHANNEL_CAPABILITY_BOOL_KEYS,
})
CONNECTOR_KEYS = frozenset({"id", "capabilities", "connection_provider", "read_tools", "write_actions"})
CONNECTOR_CAPABILITY_KEYS = frozenset({"status", "auth", "inbox", "read_tools", "write_actions"})
DECLARATIVE_KEYS = frozenset({"skills", "prompts"})
SKILL_SPEC_KEYS = frozenset({"name", "path", "scopes", "description_bytes_max"})
MCP_SERVER_KEYS = frozenset({"id", "transport", "command", "args", "scopes", "eager_hint", "timeout_seconds", "env_keys"})
MCP_ENV_KEYS = (
    "COVEY_PLUGIN_ID",
    "COVEY_PLUGIN_VERSION",
    "COVEY_PLUGIN_DIR",
    "COVEY_PLUGIN_DATA_DIR",
    "COVEY_PLUGIN_PROTOCOL",
)
ACP_AGENT_KEYS = frozenset({
    "id",
    "display",
    "entry",
    "args",
    "approve_args",
    "model_args",
    "models",
    "models_command",
    "env_from_config",
    "auth_method",
    "error_map",
    "stderr_ignore",
    "permission",
    "quota_notice",
    "drops_images",
    "session_lost",
    "question_requests",
    "verified",
    "agent_dirs",
})
QUOTA_SOURCE_KEYS = frozenset({
    "id",
    "title",
    "command",
    "args",
    "interval",
    "timeout",
    "pooled",
    "env_from_config",
    "claude_pool",
})
MAX_MODEL_GATEWAYS = 8
MODEL_GATEWAY_MODES = ("gateway", "turn_relay")
# What a plugin's gateway entry may name beside core/gateways.py's fields (its ``adapter`` there is an extension's Python
# module; a plugin's is a command of its own folder, so the key means that here).
MODEL_GATEWAY_PLUGIN_KEYS = frozenset({"id", "mode", "secret_key", "retry_429", "env_from_config", "adapter", "turn_env",
                                       "activate_when"})
# core/gateways.py's FIELDS but ``adapter``, named here so a manifest is read without importing the gateways (which read the
# plugins); core/gateways.py ``manifest_problems`` checks the values when the plugin is installed, tests keep the two equal.
MODEL_GATEWAY_FIELDS = frozenset({
    "display", "prefix", "base_url", "base_url_env", "key_env", "key_file", "key_file_env", "headers", "header_envs",
    "harnesses", "quota_pattern", "busy_hint", "access", "protocols", "models_path", "protocol_mode", "allow_bridge",
    "auth_mode", "normalize_anthropic", "reasoning_levels",
})
TURN_RELAY_KEYS = frozenset({"id", "mode", "display", "base_url", "harnesses", "auth_mode", "normalize_anthropic",
                             "retry_429", "turn_env", "activate_when"})
GATEWAY_ADAPTER_KEYS = frozenset({"command", "args", "supports", "ready_files", "timeout_seconds"})
GATEWAY_ADAPTER_CALLS = ("resolve", "ensure_ready", "discover_models")
MAX_GATEWAY_ADAPTER_TIMEOUT = 60
ACTIVATE_WHEN_KEYS = frozenset({"config_files", "wrapper_gateway_status", "prefix"})
# Placeholders a gateway's ``ready_files`` and ``activate_when.config_files`` may start with: the data root and the
# plugin's own configuration file. Nothing else: the Bridge stats these paths on hot paths and never follows ``..``.
GATEWAY_PATH_PLACEHOLDERS = ("${data_home}/", "${plugin_config}")
MAX_TURN_ENV = 8
BACKGROUND_MONITOR_KEYS = frozenset({"id", "title", "description"})
INDEX_MATCH_FIELDS = (
    "id",
    "version",
    "engines",
    "runtime",
    "contributes",
    "configuration",
    "secrets",
    "settings_check",
    "permissions",
    "official_protocol",
    "risk_notice",
)


class ManifestError(ValueError):
    """Raised when a plugin manifest fails schema, size or security validation."""

    def __init__(self, field: str, message: str):
        super().__init__(f"{field}: {message}" if field else message)
        self.field = field
        self.detail = message


@dataclass(frozen=True)
class SecretSpec:
    key: str
    title: str
    managed_by: str
    required: bool
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "key": self.key,
            "title": self.title,
            "managed_by": self.managed_by,
            "required": self.required,
        }
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class RuntimeSpec:
    kind: str
    entry: tuple[str, ...]
    activation: str
    python_requires: str = ""
    requirements: str = ""
    idle_timeout_seconds: int = 600
    ready_timeout_seconds: int = 30
    rpc_timeout_seconds: int = 60

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "kind": self.kind,
            "entry": list(self.entry),
            "activation": self.activation,
            "idle_timeout_seconds": self.idle_timeout_seconds,
            "ready_timeout_seconds": self.ready_timeout_seconds,
            "rpc_timeout_seconds": self.rpc_timeout_seconds,
        }
        if self.python_requires:
            out["python_requires"] = self.python_requires
        if self.requirements:
            out["requirements"] = self.requirements
        return out


@dataclass(frozen=True)
class AuthTrackSpec:
    id: str
    label: str
    connection_provider: str = ""
    optional: bool = False
    unofficial: bool = False
    can_login: bool = True
    can_logout: bool = True
    hint: str = ""
    default_state: str = "signed_out"
    login_label: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "label": self.label,
            "optional": self.optional,
            "unofficial": self.unofficial,
            "can_login": self.can_login,
            "can_logout": self.can_logout,
            "default_state": self.default_state,
        }
        if self.connection_provider:
            out["connection_provider"] = self.connection_provider
        if self.hint:
            out["hint"] = self.hint
        if self.login_label:
            out["login_label"] = self.login_label
        return out


@dataclass(frozen=True)
class AuthSpec:
    connection_provider: str
    mode: str
    supported_steps: tuple[str, ...]
    requires_login_after_install: bool
    tracks: tuple[AuthTrackSpec, ...] = ()
    status_rpc: bool = False
    notice: str = ""
    title: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "connection_provider": self.connection_provider,
            "mode": self.mode,
            "supported_steps": list(self.supported_steps),
            "requires_login_after_install": self.requires_login_after_install,
        }
        if self.tracks:
            out["tracks"] = [t.to_dict() for t in self.tracks]
        if self.status_rpc:
            out["status_rpc"] = True
        if self.notice:
            out["notice"] = self.notice
        if self.title:
            out["title"] = self.title
        return out


@dataclass(frozen=True)
class SettingsCheckSpec:
    enabled: bool = False
    timeout_seconds: int = 10
    command: str = ""
    args: tuple[str, ...] = ()
    env_from_config: tuple[tuple[str, str], ...] = ()

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"enabled": self.enabled, "timeout_seconds": self.timeout_seconds}
        if self.command:
            out["command"] = self.command
        if self.args:
            out["args"] = list(self.args)
        if self.env_from_config:
            out["env_from_config"] = dict(self.env_from_config)
        return out


@dataclass(frozen=True)
class HostDirSpec:
    """A directory under the host user's real home a plugin reuses (an external tool's config or data), handed over
    through one environment variable once the owner accepted it with the plugin's permissions."""

    path: str
    env: str
    title: str

    def to_dict(self) -> dict[str, str]:
        return {"path": self.path, "env": self.env, "title": self.title}


@dataclass(frozen=True)
class PermissionsSpec:
    network_hosts: tuple[str, ...]
    local_data: bool
    connections: tuple[str, ...]
    write_confirmation: str
    risk_level: str
    summary: tuple[str, ...]
    host_dirs: tuple[HostDirSpec, ...] = ()
    # May ask the host to send the owner an alert and update it in place once resolved (``host.alert.*``).
    system_alerts: bool = False
    # Reads the host user's real home (COVEY_USER_HOME): for a plugin that reads many tools' own folders there, more
    # than ``host_dirs`` can name. Read-only is what the owner is told; the host cannot enforce it beyond the env.
    home_read: bool = False

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "network_hosts": list(self.network_hosts),
            "local_data": self.local_data,
            "connections": list(self.connections),
            "write_confirmation": self.write_confirmation,
            "risk_level": self.risk_level,
            "summary": list(self.summary),
        }
        if self.host_dirs:
            out["host_dirs"] = [d.to_dict() for d in self.host_dirs]
        # Only when granted: a manifest without them keeps the digest it had before these keys existed.
        if self.system_alerts:
            out["system_alerts"] = True
        if self.home_read:
            out["home_read"] = True
        return out


@dataclass(frozen=True)
class AcpAgentSpec:
    id: str
    entry: str
    display: str = ""
    args: tuple[str, ...] = ()
    approve_args: tuple[str, ...] = ()
    model_args: tuple[str, ...] = ()
    models: tuple[tuple[str, str], ...] = ()
    models_command: tuple[str, ...] = ()
    env_from_config: tuple[tuple[str, str], ...] = ()
    auth_method: str = ""
    error_map: tuple[tuple[str, str], ...] = ()
    stderr_ignore: tuple[str, ...] = ()
    permission: str = ""
    quota_notice: tuple[str, ...] = ()
    drops_images: bool = False
    session_lost: tuple[str, ...] = ()
    question_requests: tuple[str, ...] = ()
    verified: tuple[str, ...] = ()
    agent_dirs: tuple[str, ...] = ()


@dataclass(frozen=True)
class QuotaSourceSpec:
    id: str
    command: str
    title: str = ""
    args: tuple[str, ...] = ()
    interval: int = DEFAULT_QUOTA_INTERVAL
    timeout: int = DEFAULT_QUOTA_TIMEOUT
    pooled: bool = True
    env_from_config: tuple[tuple[str, str], ...] = ()
    claude_pool: bool = False  # The pool behind Claude Code's own login (core/quota_sources.py ``Source.claude``).


@dataclass(frozen=True)
class GatewayAdapterSpec:
    """A plugin gateway's adapter: one command of the plugin's own folder, run with a sub-command (``resolve``,
    ``ensure-ready``, ``discover``) whenever the gateway needs what its manifest cannot name (core/plugin_gateways.py)."""

    command: str
    args: tuple[str, ...] = ()
    supports: tuple[str, ...] = ()
    ready_files: tuple[str, ...] = ()
    timeout_seconds: int = 10


@dataclass(frozen=True)
class ActivateWhenSpec:
    """When a ``turn_relay`` gateway takes a Claude Code turn: any one signal; with none of them it leaves the turn alone."""

    config_files: tuple[str, ...] = ()
    wrapper_gateway_status: bool = False
    prefix: str = ""


@dataclass(frozen=True)
class ModelGatewaySpec:
    """One entry of ``contributes.model_gateways``. ``fields_json`` holds core/gateways.py's fields as declared (``mode``
    ``gateway``), or the turn relay's few (``turn_relay``), kept as JSON so the spec stays hashable."""

    id: str
    mode: str
    fields_json: str
    secret_key: str = ""
    retry_429: bool = True
    env_from_config: tuple[tuple[str, str], ...] = ()
    adapter: GatewayAdapterSpec | None = None
    turn_env: tuple[tuple[str, str], ...] = ()
    activate_when: ActivateWhenSpec | None = None

    def fields(self) -> dict[str, Any]:
        return json.loads(self.fields_json)


@dataclass(frozen=True)
class BackgroundMonitorSpec:
    """``contributes.background_monitor``: the plugin's runtime watches something outside and tells the owner when it
    breaks (``host.alert.send``) and when it is back (``host.alert.update``)."""

    id: str
    title: str
    description: str = ""


@dataclass(frozen=True)
class WorkbenchEntrySpec:
    id: str
    title: str
    icon: str
    template: str
    short_title: str = ""
    badge_mode: str = "dot_or_count"
    capabilities: tuple[tuple[str, bool], ...] = ()
    open_external_label: str = ""
    external_url: str = ""
    description: str = ""

    def capabilities_dict(self) -> dict[str, bool]:
        return dict(self.capabilities)

    @property
    def send_text(self) -> bool:
        return self.capabilities_dict().get("send_text", False)

    @property
    def send_image(self) -> bool:
        return self.capabilities_dict().get("send_image", False)

    @property
    def send_file(self) -> bool:
        return self.capabilities_dict().get("send_file", False)

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "short_title": self.short_title or self.title,
            "icon": self.icon,
            "template": self.template,
            "badge_mode": self.badge_mode,
            "capabilities": self.capabilities_dict(),
        }
        if self.open_external_label:
            out["open_external_label"] = self.open_external_label
        if self.external_url:
            out["external_url"] = self.external_url
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class SettingsPageSpec:
    id: str
    title: str
    icon: str = "wrench"
    description: str = ""
    replaces: str = ""
    route: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "title": self.title,
            "icon": self.icon,
        }
        if self.description:
            out["description"] = self.description
        if self.replaces:
            out["replaces"] = self.replaces
        if self.route:
            out["route"] = self.route
        return out


@dataclass(frozen=True)
class DetailRowSpec:
    """A row on the plugin's detail page that shows a few configuration fields in one line and edits them in place."""

    id: str
    title: str
    fields: tuple[str, ...]
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "title": self.title, "fields": list(self.fields)}
        if self.description:
            out["description"] = self.description
        return out


@dataclass(frozen=True)
class Manifest:
    manifest_version: int
    id: str
    name: str
    version: str
    description: str
    publisher: str
    homepage: str
    license: str
    official_protocol: bool
    risk_notice: str
    covey_engine: str
    plugin_protocol: int
    runtime: RuntimeSpec | None
    slots: tuple[str, ...]
    auth: AuthSpec | None
    secrets: tuple[SecretSpec, ...]
    settings_check: SettingsCheckSpec
    permissions: PermissionsSpec
    permissions_digest: str
    warnings: tuple[str, ...]
    raw_json: str
    acp_agent: AcpAgentSpec | None = None
    quota_source: QuotaSourceSpec | None = None
    workbench: tuple[WorkbenchEntrySpec, ...] = ()
    settings_pages: tuple[SettingsPageSpec, ...] = ()
    detail_rows: tuple[DetailRowSpec, ...] = ()
    model_gateways: tuple[ModelGatewaySpec, ...] = ()
    background_monitor: BackgroundMonitorSpec | None = None

    @property
    def is_declarative_only(self) -> bool:
        return self.runtime is None

    def to_dict(self) -> dict[str, Any]:
        return json.loads(self.raw_json)

    def configuration(self) -> dict[str, Any] | None:
        return self.to_dict().get("configuration")

    def contributes(self) -> dict[str, Any]:
        return self.to_dict().get("contributes", {})


def validate_plugin_id(plugin_id: str) -> bool:
    """Return True when ``plugin_id`` conforms to the unified plugin identifier pattern."""
    return isinstance(plugin_id, str) and bool(PLUGIN_ID_RE.fullmatch(plugin_id))


def parse_semver(text: str) -> tuple[int, int, int, tuple[tuple[int, Any], ...]]:
    """Parse strict SemVer ``MAJOR.MINOR.PATCH[-prerelease]`` (forbidding ``+build``)."""
    if not isinstance(text, str):
        raise ValueError("版本号必须是字符串")
    match = SEMVER_RE.fullmatch(text.strip())
    if not match:
        raise ValueError(f"不符合 SemVer 规范（禁止 +build 元数据）: {text!r}")
    major, minor, patch, pre = match.groups()
    if not pre:
        return (int(major), int(minor), int(patch), ())
    pre_parts: list[tuple[int, Any]] = []
    for part in pre.split("."):
        if part.isdigit():
            pre_parts.append((0, int(part)))
        else:
            pre_parts.append((1, part))
    return (int(major), int(minor), int(patch), tuple(pre_parts))


def compare_semver(left: str, right: str) -> int:
    """Compare two SemVer strings: -1 if left < right, 0 if equal, 1 if left > right."""
    l_maj, l_min, l_pat, l_pre = parse_semver(left)
    r_maj, r_min, r_pat, r_pre = parse_semver(right)
    if (l_maj, l_min, l_pat) != (r_maj, r_min, r_pat):
        return -1 if (l_maj, l_min, l_pat) < (r_maj, r_min, r_pat) else 1
    if not l_pre and not r_pre:
        return 0
    if not l_pre:
        return 1
    if not r_pre:
        return -1
    if l_pre == r_pre:
        return 0
    return -1 if l_pre < r_pre else 1


def _strip_v_and_build(version: str) -> str:
    cleaned = str(version or "").strip()
    if cleaned.startswith("v"):
        cleaned = cleaned[1:]
    if "+" in cleaned:
        cleaned = cleaned.split("+", 1)[0]
    return cleaned


def satisfies_range(version: str, spec: str) -> bool:
    """Evaluate whether ``version`` satisfies a SemVer constraint string (e.g. ``>=1.0.0, <2.0.0`` or ``^1.2.0``)."""
    spec_text = str(spec or "").strip()
    if not spec_text or spec_text == "*":
        return True
    cleaned = _strip_v_and_build(version)
    try:
        parse_semver(cleaned)
    except ValueError:
        return False

    tokens = [tok.strip() for tok in re.split(r"[,\s]+", spec_text) if tok.strip()]
    for token in tokens:
        if token == "*":
            continue
        match = re.fullmatch(r"(>=|<=|==|>|<|=|\^|~)?(.+)", token)
        if not match:
            return False
        op, target_raw = match.groups()
        target = _strip_v_and_build(target_raw)
        try:
            t_maj, t_min, t_pat, _ = parse_semver(target)
        except ValueError:
            return False
        cmp = compare_semver(cleaned, target)
        if op in (None, "=", "=="):
            if cmp != 0:
                return False
        elif op == ">=":
            if cmp < 0:
                return False
        elif op == "<=":
            if cmp > 0:
                return False
        elif op == ">":
            if cmp <= 0:
                return False
        elif op == "<":
            if cmp >= 0:
                return False
        elif op == "^":
            if cmp < 0:
                return False
            upper = f"{t_maj + 1}.0.0" if t_maj > 0 else (f"0.{t_min + 1}.0" if t_min > 0 else f"0.0.{t_pat + 1}")
            if compare_semver(cleaned, upper) >= 0:
                return False
        elif op == "~":
            if cmp < 0:
                return False
            upper = f"{t_maj}.{t_min + 1}.0"
            if compare_semver(cleaned, upper) >= 0:
                return False
    return True


def _normalize_workbench_perms(
    workbench: tuple[WorkbenchEntrySpec, ...] | list[Any] | None,
) -> list[dict[str, Any]]:
    if not workbench:
        return []
    rows: list[dict[str, Any]] = []
    for item in workbench:
        if isinstance(item, WorkbenchEntrySpec):
            entry_id = item.id
            template = item.template
            caps = item.capabilities_dict()
            ext_url = item.external_url
        elif isinstance(item, dict):
            entry_id = str(item.get("id") or "").strip()
            template = str(item.get("template") or "").strip()
            caps = item.get("capabilities") if isinstance(item.get("capabilities"), dict) else {}
            ext_url = str(item.get("external_url") or "").strip()
        else:
            continue
        if not entry_id:
            continue
        row: dict[str, Any] = {
            "id": entry_id,
            "template": template,
            "send_text": bool(caps.get("send_text")),
        }
        # Only include the optional write grants when declared so older manifests keep their exact digest.
        for grant in WORKBENCH_WRITE_GRANTS:
            if caps.get(grant):
                row[grant] = True
        if ext_url:
            row["external_url"] = ext_url
        rows.append(row)
    rows.sort(key=lambda r: (r["id"], r["template"]))
    return rows


def permissions_digest(
    permissions: dict[str, Any],
    workbench: tuple[WorkbenchEntrySpec, ...] | list[Any] | None = None,
) -> str:
    """Compute a stable SHA-256 digest over a normalized plugin ``permissions`` object and workbench capabilities."""
    normalized: dict[str, Any] = {
        "network_hosts": sorted(set(permissions.get("network_hosts") or ())),
        "local_data": bool(permissions.get("local_data", False)),
        "connections": sorted(set(permissions.get("connections") or ())),
        "write_confirmation": str(permissions.get("write_confirmation", "confirm_always")),
        "risk_level": str(permissions.get("risk_level", "low")),
        "summary": list(permissions.get("summary") or ()),
    }
    host_dirs = _host_dir_keys(permissions)
    if host_dirs:
        normalized["host_dirs"] = sorted(host_dirs)
    for grant in GRANT_FLAGS:  # Only when granted: older manifests keep their digest.
        if permissions.get(grant):
            normalized[grant] = True
    wb_rows = _normalize_workbench_perms(workbench)
    if wb_rows:
        normalized["workbench"] = wb_rows
    encoded = json.dumps(normalized, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


GRANT_FLAGS = ("system_alerts", "home_read")  # Yes/no grants of ``permissions`` beyond the original six keys.
# What the install and update prompts say of each grant, in the owner's words.
GRANT_NOTES = {
    "system_alerts": "可以给你发系统告警，恢复后在原消息上改成已恢复",
    "home_read": "可以读你家目录下各个工具自己的文件（比如各 Agent 的会话记录），只读不改",
}


def _host_dir_keys(permissions: Mapping[str, Any] | None) -> list[str]:
    """``path=ENV`` for each host directory a permissions block names (title changes alone are not a new grant)."""
    rows = (permissions or {}).get("host_dirs") or ()
    return [f"{row.get('path', '')}={row.get('env', '')}" for row in rows if isinstance(row, Mapping)]


def diff_permissions(
    old_perms: dict[str, Any] | None,
    new_perms: dict[str, Any],
    old_workbench: tuple[WorkbenchEntrySpec, ...] | list[Any] | None = None,
    new_workbench: tuple[WorkbenchEntrySpec, ...] | list[Any] | None = None,
) -> dict[str, Any]:
    """Compare old and new permission blocks (plus workbench entries & send_text) and determine whether privileges expanded."""
    old_wb = {row["id"]: row for row in _normalize_workbench_perms(old_workbench)}
    new_wb = {row["id"]: row for row in _normalize_workbench_perms(new_workbench)}

    new_dirs = [row for row in (new_perms.get("host_dirs") or ()) if isinstance(row, Mapping)]
    if not old_perms:
        return {
            "expanded": False,
            "added_host_dirs": [dict(row) for row in new_dirs],
            "added_hosts": list(new_perms.get("network_hosts") or ()),
            "added_connections": list(new_perms.get("connections") or ()),
            "local_data_added": bool(new_perms.get("local_data", False)),
            "risk_increased": False,
            "write_confirmation_relaxed": False,
            "added_workbench": sorted(new_wb),
            "send_text_added": any(row["send_text"] for row in new_wb.values()),
            "send_image_added": any(row.get("send_image", False) for row in new_wb.values()),
            "send_file_added": any(row.get("send_file", False) for row in new_wb.values()),
            "added_write_grants": [g for g in WORKBENCH_WRITE_GRANTS if any(row.get(g, False) for row in new_wb.values())],
            "added_summary": list(new_perms.get("summary") or ()),
            "added_grants": [grant for grant in GRANT_FLAGS if new_perms.get(grant)],
        }
    old_hosts = set(old_perms.get("network_hosts") or ())
    new_hosts = set(new_perms.get("network_hosts") or ())
    added_hosts = sorted(new_hosts - old_hosts)

    old_conns = set(old_perms.get("connections") or ())
    new_conns = set(new_perms.get("connections") or ())
    added_connections = sorted(new_conns - old_conns)

    local_data_added = bool(new_perms.get("local_data", False)) and not bool(old_perms.get("local_data", False))
    risk_increased = RISK_RANK.get(str(new_perms.get("risk_level", "low")), 0) > RISK_RANK.get(
        str(old_perms.get("risk_level", "low")), 0
    )
    write_relaxed = WRITE_CONFIRM_RANK.get(str(new_perms.get("write_confirmation", "confirm_always")), 2) < (
        WRITE_CONFIRM_RANK.get(str(old_perms.get("write_confirmation", "confirm_always")), 2)
    )
    added_workbench = sorted(eid for eid in new_wb if eid not in old_wb)
    template_changed = sorted(
        eid for eid, row in new_wb.items() if eid in old_wb and row["template"] != old_wb[eid]["template"]
    )
    send_text_added = any(
        row["send_text"] and not (old_wb.get(eid, {}).get("send_text", False))
        for eid, row in new_wb.items()
    )
    added_write_grants = [
        grant
        for grant in WORKBENCH_WRITE_GRANTS
        if any(row.get(grant, False) and not old_wb.get(eid, {}).get(grant, False) for eid, row in new_wb.items())
    ]
    url_changed = sorted(
        eid
        for eid, row in new_wb.items()
        if eid in old_wb and row.get("external_url") and row.get("external_url") != old_wb[eid].get("external_url")
    )

    old_dir_keys = set(_host_dir_keys(old_perms))
    added_host_dirs = [dict(row) for row in new_dirs if f"{row.get('path', '')}={row.get('env', '')}" not in old_dir_keys]

    old_summary = set(old_perms.get("summary") or ())
    added_summary = [line for line in (new_perms.get("summary") or ()) if line not in old_summary]
    for eid in added_workbench:
        tpl = new_wb[eid]["template"]
        note = f"新增工作台入口 {eid}（模板：{tpl}）"
        if note not in added_summary:
            added_summary.append(note)
    for eid in template_changed:
        note = f"工作台入口 {eid} 变更模板为 {new_wb[eid]['template']}"
        if note not in added_summary:
            added_summary.append(note)
    if send_text_added:
        note = "新增工作台直接发消息能力（send_text）"
        if note not in added_summary:
            added_summary.append(note)
    for grant in added_write_grants:
        note = WORKBENCH_WRITE_GRANTS[grant]
        if note not in added_summary:
            added_summary.append(note)
    for eid in url_changed:
        note = f"工作台入口 {eid} 变更外部跳转地址"
        if note not in added_summary:
            added_summary.append(note)

    added_grants = [grant for grant in GRANT_FLAGS if new_perms.get(grant) and not old_perms.get(grant)]
    for grant in added_grants:
        note = GRANT_NOTES[grant]
        if note not in added_summary:
            added_summary.append(note)

    expanded = bool(
        added_grants
        or added_hosts
        or added_host_dirs
        or added_connections
        or local_data_added
        or risk_increased
        or write_relaxed
        or added_workbench
        or template_changed
        or send_text_added
        or added_write_grants
        or url_changed
    )
    return {
        "expanded": expanded,
        "added_host_dirs": added_host_dirs,
        "added_hosts": added_hosts,
        "added_connections": added_connections,
        "local_data_added": local_data_added,
        "risk_increased": risk_increased,
        "write_confirmation_relaxed": write_relaxed,
        "added_workbench": added_workbench,
        "send_text_added": send_text_added,
        "send_image_added": "send_image" in added_write_grants,
        "send_file_added": "send_file" in added_write_grants,
        "added_write_grants": added_write_grants,
        "added_summary": added_summary,
        "added_grants": added_grants,
    }


def _check_keys(obj: Any, allowed: frozenset[str], field: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise ManifestError(field, "必须是 JSON 对象")
    unknown = set(obj) - allowed
    if unknown:
        raise ManifestError(field, f"包含未知字段: {', '.join(sorted(unknown))}")
    return obj


def _require_str(obj: dict[str, Any], key: str, max_len: int = 0, allow_empty: bool = False) -> str:
    value = obj.get(key)
    if not isinstance(value, str):
        raise ManifestError(key, "必须是字符串")
    if not allow_empty and not value.strip():
        raise ManifestError(key, "不能为空")
    if max_len and len(value) > max_len:
        raise ManifestError(key, f"长度超过上限 {max_len}")
    return value


def _check_relative_path(raw: str, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ManifestError(field, "路径不能为空")
    if raw.startswith("/") or "\\" in raw or "\x00" in raw:
        raise ManifestError(field, f"只允许包内相对路径: {raw!r}")
    parts = Path(raw).parts
    if any(part in ("..", "") for part in parts):
        raise ManifestError(field, f"禁止路径穿越: {raw!r}")
    return raw


def _parse_runtime(raw: Any, allow_core_hook: bool) -> RuntimeSpec | None:
    if raw is None:
        return None
    obj = _check_keys(raw, RUNTIME_KEYS, "runtime")
    kind = obj.get("kind")
    if kind not in RUNTIME_KINDS:
        raise ManifestError("runtime.kind", f"不支持的运行载体: {kind!r}")
    if kind == "core_hook" and not allow_core_hook:
        raise ManifestError("runtime.kind", "远程或外部插件不允许声明 core_hook 运行载体")
    entry = obj.get("entry")
    if not isinstance(entry, list) or not entry or not all(isinstance(part, str) and part.strip() for part in entry):
        raise ManifestError("runtime.entry", "entry 必须是非空字符串数组")
    for idx, part in enumerate(entry):
        if ".." in Path(part).parts:
            raise ManifestError(f"runtime.entry[{idx}]", f"启动参数禁止路径穿越: {part!r}")
    activation = obj.get("activation", "on_call")
    if activation not in ACTIVATION_MODES:
        raise ManifestError("runtime.activation", f"activation 须为 {'/'.join(ACTIVATION_MODES)}")

    requirements = obj.get("requirements", "")
    if requirements:
        _check_relative_path(requirements, "runtime.requirements")
    python_requires = obj.get("python_requires", "")
    if not isinstance(python_requires, str):
        raise ManifestError("runtime.python_requires", "python_requires 必须是字符串")

    idle = obj.get("idle_timeout_seconds", 600)
    ready = obj.get("ready_timeout_seconds", 30)
    rpc = obj.get("rpc_timeout_seconds", 60)
    for name, val, lo, hi in (
        ("idle_timeout_seconds", idle, 30, 86400),
        ("ready_timeout_seconds", ready, 1, 120),
        ("rpc_timeout_seconds", rpc, 1, 300),
    ):
        if isinstance(val, bool) or not isinstance(val, int) or not (lo <= val <= hi):
            raise ManifestError(f"runtime.{name}", f"须为 {lo}..{hi} 之间的整数")

    return RuntimeSpec(
        kind=kind,
        entry=tuple(entry),
        activation=activation,
        python_requires=python_requires,
        requirements=requirements,
        idle_timeout_seconds=idle,
        ready_timeout_seconds=ready,
        rpc_timeout_seconds=rpc,
    )


def _check_scoped_command(raw: Any, field: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ManifestError(field, "命令路径不能为空")
    cmd = raw.strip()
    if "\x00" in cmd or "\\" in cmd:
        raise ManifestError(field, f"命令路径包含非法字符: {cmd!r}")
    base_cmd = Path(cmd).name.lower() if not cmd.startswith("${") else cmd
    if cmd in DISALLOWED_MCP_COMMANDS or base_cmd in DISALLOWED_MCP_COMMANDS:
        raise ManifestError(field, f"禁止直接使用裸 shell 或下载器命令: {cmd!r}")
    if cmd.startswith("${plugin_dir}/"):
        rel = cmd[len("${plugin_dir}/"):]
        _check_relative_path(rel, field)
    elif cmd.startswith("${plugin_venv}/"):
        rel = cmd[len("${plugin_venv}/"):]
        _check_relative_path(rel, field)
    else:
        if _PLACEHOLDER_RE.search(cmd):
            raise ManifestError(field, f"包含未受支持的占位符: {cmd!r}")
        _check_relative_path(cmd, field)
    leaf = Path(cmd.split("/", 1)[-1] if cmd.startswith("${") else cmd).name.lower()
    if leaf in DISALLOWED_MCP_COMMANDS:
        raise ManifestError(field, f"禁止直接使用裸 shell 或下载器命令: {cmd!r}")
    return cmd


def _check_command_args(raw: Any, field: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ManifestError(field, "必须是非空字符串列表")
    out: list[str] = []
    for idx, item in enumerate(raw):
        item_field = f"{field}[{idx}]"
        if "\x00" in item:
            raise ManifestError(item_field, "参数禁止包含空字节")
        if item.startswith("${plugin_dir}/"):
            _check_relative_path(item[len("${plugin_dir}/"):], item_field)
        elif item.startswith("${plugin_venv}/"):
            _check_relative_path(item[len("${plugin_venv}/"):], item_field)
        else:
            for token in _PLACEHOLDER_RE.findall(item):
                if token not in ("${plugin_dir}", "${plugin_venv}"):
                    raise ManifestError(item_field, f"包含未受支持的占位符: {token!r}")
            if ("${plugin_dir}" in item or "${plugin_venv}" in item) and (".." in Path(item).parts or "\\" in item):
                raise ManifestError(item_field, f"参数中的插件路径禁止穿越: {item!r}")
        out.append(item)
    return tuple(out)


def _parse_env_from_config(raw: Any, field: str) -> tuple[tuple[str, str], ...]:
    if raw is None:
        return ()
    if not isinstance(raw, dict):
        raise ManifestError(field, "必须是环境变量名到配置键名的映射对象")
    pairs: list[tuple[str, str]] = []
    for env_key, cfg_key in raw.items():
        if not isinstance(env_key, str) or not ENV_NAME_RE.fullmatch(env_key):
            raise ManifestError(field, f"环境变量名不合法: {env_key!r}")
        if env_key in DISALLOWED_PLUGIN_ENV_NAMES or env_key.startswith(("COVEY_", "LARK_BRIDGE_")):
            raise ManifestError(field, f"禁止通过 env_from_config 覆盖受保护环境变量: {env_key!r}")
        if not isinstance(cfg_key, str) or not CONFIG_KEY_RE.fullmatch(cfg_key):
            raise ManifestError(field, f"配置键名不合法: {cfg_key!r}")
        pairs.append((env_key, cfg_key))
    return tuple(pairs)


def _check_regex_list(raw: Any, field: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(isinstance(item, str) and item for item in raw):
        raise ManifestError(field, "必须是非空正则表达式字符串列表")
    for idx, expr in enumerate(raw):
        try:
            re.compile(expr)
        except re.error:
            raise ManifestError(f"{field}[{idx}]", f"不是合法正则表达式: {expr!r}") from None
    return tuple(raw)


def _parse_acp_agent(raw: Any) -> AcpAgentSpec:
    path = "contributes.acp_agent"
    obj = _check_keys(raw, ACP_AGENT_KEYS, path)
    agent_id = obj.get("id")
    if not isinstance(agent_id, str) or not ACP_AGENT_ID_RE.fullmatch(agent_id):
        raise ManifestError(f"{path}.id", f"ACP Agent id 不合法（须为小写字母开头、数字与连字符）: {agent_id!r}")
    display = obj.get("display", "")
    if not isinstance(display, str) or len(display) > 60:
        raise ManifestError(f"{path}.display", "display 必须是 60 字以内字符串")
    entry = _check_scoped_command(obj.get("entry"), f"{path}.entry")
    args = _check_command_args(obj.get("args", []), f"{path}.args")

    approve_args = _check_command_args(obj.get("approve_args", []), f"{path}.approve_args")
    model_args = _check_command_args(obj.get("model_args", []), f"{path}.model_args")

    models_raw = obj.get("models", [])
    if isinstance(models_raw, list) and all(isinstance(m, str) and m for m in models_raw):
        models = tuple((m, m) for m in models_raw)
    elif isinstance(models_raw, dict) and all(isinstance(k, str) and k and isinstance(v, str) for k, v in models_raw.items()):
        models = tuple((k, v or k) for k, v in models_raw.items())
    else:
        raise ManifestError(f"{path}.models", "models 必须是模型 ID 列表或 id 到名称的映射对象")

    models_cmd_raw = obj.get("models_command", [])
    models_command: tuple[str, ...] = ()
    if models_cmd_raw:
        if not isinstance(models_cmd_raw, list) or not all(isinstance(item, str) and item for item in models_cmd_raw):
            raise ManifestError(f"{path}.models_command", "models_command 必须是非空字符串列表")
        cmd_head = _check_scoped_command(models_cmd_raw[0], f"{path}.models_command[0]")
        cmd_tail = _check_command_args(models_cmd_raw[1:], f"{path}.models_command")
        models_command = (cmd_head, *cmd_tail)
    elif models_cmd_raw is not None and not isinstance(models_cmd_raw, list):
        raise ManifestError(f"{path}.models_command", "models_command 必须是字符串列表")

    env_from_config = _parse_env_from_config(obj.get("env_from_config"), f"{path}.env_from_config")
    auth_method = obj.get("auth_method", "")
    if not isinstance(auth_method, str):
        raise ManifestError(f"{path}.auth_method", "auth_method 必须是字符串")
    permission = obj.get("permission", "")
    if not isinstance(permission, str) or permission not in ("", *ACP_PERMISSIONS):
        raise ManifestError(f"{path}.permission", f"permission 只允许空串或 {'/'.join(ACP_PERMISSIONS)}")

    error_map_raw = obj.get("error_map", {})
    if not isinstance(error_map_raw, dict) or not all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in error_map_raw.items()
    ):
        raise ManifestError(f"{path}.error_map", "error_map 必须是非空字符串映射对象")
    for expr in error_map_raw:
        try:
            re.compile(expr)
        except re.error:
            raise ManifestError(f"{path}.error_map", f"不是合法正则表达式: {expr!r}") from None
    error_map = tuple(error_map_raw.items())

    stderr_ignore = _check_regex_list(obj.get("stderr_ignore", []), f"{path}.stderr_ignore")
    quota_notice = _check_regex_list(obj.get("quota_notice", []), f"{path}.quota_notice")
    session_lost = _check_regex_list(obj.get("session_lost", []), f"{path}.session_lost")
    question_requests = _check_regex_list(obj.get("question_requests", []), f"{path}.question_requests")

    drops_images = obj.get("drops_images", False)
    if not isinstance(drops_images, bool):
        raise ManifestError(f"{path}.drops_images", "drops_images 必须是布尔值")

    verified_raw = obj.get("verified", [])
    if not isinstance(verified_raw, list) or not all(isinstance(v, str) and v in ACP_VERIFIABLE for v in verified_raw):
        raise ManifestError(f"{path}.verified", f"verified 只允许 {list(ACP_VERIFIABLE)} 的子集")
    verified = tuple(dict.fromkeys(verified_raw))

    agent_dirs_raw = obj.get("agent_dirs", [])
    if not isinstance(agent_dirs_raw, list) or not all(
        isinstance(item, str) and _AGENT_DIR_RE.fullmatch(item) for item in agent_dirs_raw
    ):
        raise ManifestError(f"{path}.agent_dirs", "agent_dirs 必须是以 . 开头的隐藏目录名列表")
    agent_dirs = tuple(dict.fromkeys(agent_dirs_raw))

    return AcpAgentSpec(
        id=agent_id,
        entry=entry,
        display=display.strip(),
        args=args,
        approve_args=approve_args,
        model_args=model_args,
        models=models,
        models_command=models_command,
        env_from_config=env_from_config,
        auth_method=auth_method,
        error_map=error_map,
        stderr_ignore=stderr_ignore,
        permission=permission,
        quota_notice=quota_notice,
        drops_images=drops_images,
        session_lost=session_lost,
        question_requests=question_requests,
        verified=verified,
        agent_dirs=agent_dirs,
    )


def _parse_quota_source(raw: Any) -> QuotaSourceSpec:
    path = "contributes.quota_source"
    obj = _check_keys(raw, QUOTA_SOURCE_KEYS, path)
    source_id = obj.get("id")
    if (
        not isinstance(source_id, str)
        or not QUOTA_SOURCE_ID_RE.fullmatch(source_id)
        or source_id.startswith(("agy", "gateway"))
    ):
        raise ManifestError(f"{path}.id", f"quota_source.id 不合法（不能以 agy/gateway 开头）: {source_id!r}")
    title = obj.get("title", "")
    if not isinstance(title, str) or len(title) > 40:
        raise ManifestError(f"{path}.title", "title 必须是 40 字以内字符串")
    command = _check_scoped_command(obj.get("command"), f"{path}.command")
    args = _check_command_args(obj.get("args", []), f"{path}.args")
    interval = obj.get("interval", DEFAULT_QUOTA_INTERVAL)
    if isinstance(interval, bool) or not isinstance(interval, int) or not (MIN_QUOTA_INTERVAL <= interval <= MAX_QUOTA_INTERVAL):
        raise ManifestError(f"{path}.interval", f"interval 须为 {MIN_QUOTA_INTERVAL}..{MAX_QUOTA_INTERVAL} 的整数")
    timeout = obj.get("timeout", DEFAULT_QUOTA_TIMEOUT)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= MAX_QUOTA_TIMEOUT):
        raise ManifestError(f"{path}.timeout", f"timeout 须为 1..{MAX_QUOTA_TIMEOUT} 的整数")
    pooled = obj.get("pooled", True)
    if not isinstance(pooled, bool):
        raise ManifestError(f"{path}.pooled", "pooled 必须是布尔值")
    env_from_config = _parse_env_from_config(obj.get("env_from_config"), f"{path}.env_from_config")
    claude_pool = obj.get("claude_pool", False)
    if not isinstance(claude_pool, bool):
        raise ManifestError(f"{path}.claude_pool", "claude_pool 必须是布尔值")
    return QuotaSourceSpec(
        id=source_id,
        command=command,
        title=title.strip(),
        args=args,
        interval=interval,
        timeout=timeout,
        pooled=pooled,
        env_from_config=env_from_config,
        claude_pool=claude_pool,
    )


def _check_gateway_path(raw: Any, field: str) -> str:
    """A path a gateway stats on hot paths: ``${data_home}/<name>`` or ``${plugin_config}``, never anything else."""
    if raw == "${plugin_config}":
        return raw
    prefix = GATEWAY_PATH_PLACEHOLDERS[0]
    rest = raw[len(prefix):] if isinstance(raw, str) and raw.startswith(prefix) else ""
    if not rest or "/" in rest or "\\" in rest or rest in (".", "..") or "\x00" in rest or len(rest) > 64:
        raise ManifestError(field, f"只能是 ${{data_home}}/<文件名> 或 ${{plugin_config}}: {raw!r}")
    return raw


def _parse_gateway_adapter(raw: Any, field: str) -> GatewayAdapterSpec:
    obj = _check_keys(raw, GATEWAY_ADAPTER_KEYS, field)
    command = _check_scoped_command(obj.get("command"), f"{field}.command")
    args = _check_command_args(obj.get("args", []), f"{field}.args")
    supports = obj.get("supports", list(GATEWAY_ADAPTER_CALLS))
    if (not isinstance(supports, list) or not supports or len(set(supports)) != len(supports)
            or any(call not in GATEWAY_ADAPTER_CALLS for call in supports)):
        raise ManifestError(f"{field}.supports", f"supports 只能是 {list(GATEWAY_ADAPTER_CALLS)} 里的不重复项")
    ready_files = obj.get("ready_files", [])
    if not isinstance(ready_files, list) or len(ready_files) > 4:
        raise ManifestError(f"{field}.ready_files", "ready_files 最多 4 项")
    timeout = obj.get("timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= MAX_GATEWAY_ADAPTER_TIMEOUT):
        raise ManifestError(f"{field}.timeout_seconds", f"timeout_seconds 须为 1..{MAX_GATEWAY_ADAPTER_TIMEOUT} 的整数")
    return GatewayAdapterSpec(
        command=command,
        args=args,
        supports=tuple(supports),
        ready_files=tuple(_check_gateway_path(item, f"{field}.ready_files[{idx}]") for idx, item in enumerate(ready_files)),
        timeout_seconds=timeout,
    )


def _parse_turn_env(raw: Any, field: str) -> tuple[tuple[str, str], ...]:
    """Variables a turn relay adds to its Claude Code turn: never one the host guards, a Covey one or an Anthropic one
    (the relay owns where Claude Code sends its requests)."""
    if not isinstance(raw, dict) or len(raw) > MAX_TURN_ENV:
        raise ManifestError(field, f"turn_env 必须是最多 {MAX_TURN_ENV} 项的对象")
    pairs = []
    for name, value in sorted(raw.items()):
        if (not isinstance(name, str) or not ENV_NAME_RE.fullmatch(name) or name in DISALLOWED_PLUGIN_ENV_NAMES
                or name.startswith(("COVEY_", "LARK_BRIDGE_", "ANTHROPIC_"))):
            raise ManifestError(field, f"turn_env 不能设这个变量: {name!r}")
        if not isinstance(value, str) or len(value) > 200 or "\x00" in value:
            raise ManifestError(field, f"turn_env.{name} 必须是 200 字以内字符串")
        pairs.append((name, value))
    return tuple(pairs)


def _parse_activate_when(raw: Any, field: str) -> ActivateWhenSpec:
    obj = _check_keys(raw, ACTIVATE_WHEN_KEYS, field)
    files = obj.get("config_files", [])
    if not isinstance(files, list) or len(files) > 4:
        raise ManifestError(f"{field}.config_files", "config_files 最多 4 项")
    wrapper = obj.get("wrapper_gateway_status", False)
    if not isinstance(wrapper, bool):
        raise ManifestError(f"{field}.wrapper_gateway_status", "wrapper_gateway_status 必须是布尔值")
    prefix = obj.get("prefix", "")
    if not isinstance(prefix, str) or (prefix and not re.fullmatch(r"[a-z][a-z0-9-]{0,30}/", prefix)):
        raise ManifestError(f"{field}.prefix", f"prefix 要像 'name/': {prefix!r}")
    spec = ActivateWhenSpec(
        config_files=tuple(_check_gateway_path(item, f"{field}.config_files[{idx}]") for idx, item in enumerate(files)),
        wrapper_gateway_status=wrapper,
        prefix=prefix,
    )
    if not (spec.config_files or spec.wrapper_gateway_status or spec.prefix):
        raise ManifestError(field, "activate_when 至少要有一个条件（config_files、wrapper_gateway_status 或 prefix）")
    return spec


def _parse_model_gateway(raw: Any, field: str, plugin_id: str) -> ModelGatewaySpec:
    if not isinstance(raw, dict):
        raise ManifestError(field, "必须是 JSON 对象")
    gateway_id = raw.get("id")
    if not isinstance(gateway_id, str) or not re.fullmatch(r"[a-z][a-z0-9-]{0,30}", gateway_id):
        raise ManifestError(f"{field}.id", f"网关 id 只能是小写字母、数字和连字符: {gateway_id!r}")
    mode = raw.get("mode", "gateway")
    if mode not in MODEL_GATEWAY_MODES:
        raise ManifestError(f"{field}.mode", f"mode 须为 {'/'.join(MODEL_GATEWAY_MODES)}")
    retry_429 = raw.get("retry_429", True)
    if not isinstance(retry_429, bool):
        raise ManifestError(f"{field}.retry_429", "retry_429 必须是布尔值")
    if mode == "turn_relay":
        obj = _check_keys(raw, TURN_RELAY_KEYS, field)
        if obj.get("harnesses", ["claude"]) != ["claude"]:
            raise ManifestError(f"{field}.harnesses", "turn_relay 只接 Claude Code（harnesses 只能是 [\"claude\"]）")
        if obj.get("auth_mode", "passthrough") != "passthrough":
            raise ManifestError(f"{field}.auth_mode", "turn_relay 沿用 Claude Code 自己的认证（auth_mode 只能是 passthrough）")
        base_url = obj.get("base_url", "")
        if not isinstance(base_url, str) or (base_url and not base_url.startswith(("http://", "https://"))):
            raise ManifestError(f"{field}.base_url", "base_url 要么不写，要么是 http/https 地址")
        display = obj.get("display", "")
        normalize = obj.get("normalize_anthropic", False)
        if not isinstance(display, str) or len(display) > 40 or not isinstance(normalize, bool):
            raise ManifestError(field, "display 要是 40 字以内字符串，normalize_anthropic 要是布尔值")
        if "activate_when" not in obj:
            raise ManifestError(f"{field}.activate_when", "turn_relay 必须写 activate_when，没命中时完全不碰这一轮")
        return ModelGatewaySpec(
            id=gateway_id,
            mode=mode,
            fields_json=json.dumps({"display": display or gateway_id, "base_url": base_url.rstrip("/"),
                                    "normalize_anthropic": normalize}, ensure_ascii=False, sort_keys=True),
            retry_429=retry_429,
            turn_env=_parse_turn_env(obj.get("turn_env", {}), f"{field}.turn_env"),
            activate_when=_parse_activate_when(obj["activate_when"], f"{field}.activate_when"),
        )
    for key in ("turn_env", "activate_when"):
        if key in raw:
            raise ManifestError(f"{field}.{key}", f"{key} 只用于 mode=turn_relay")
    fields = {k: v for k, v in raw.items() if k not in MODEL_GATEWAY_PLUGIN_KEYS}
    unknown = sorted(set(fields) - MODEL_GATEWAY_FIELDS)
    if unknown:
        raise ManifestError(field, f"不认识的网关字段: {', '.join(unknown)}")
    base_url = fields.get("base_url")
    if not isinstance(base_url, str) or not base_url.startswith(("http://", "https://")):
        raise ManifestError(f"{field}.base_url", "base_url 要是 http/https 地址")
    if fields.get("harnesses") != ["dsh"] and not (isinstance(fields.get("prefix"), str) and fields["prefix"].strip()):
        raise ManifestError(f"{field}.prefix", "给 Codex、Claude Code、Antigravity 用的网关要有模型前缀（如 'name/'）")
    secret_key = raw.get("secret_key", "")
    if not isinstance(secret_key, str) or (secret_key and not SECRET_KEY_RE.fullmatch(secret_key)):
        raise ManifestError(f"{field}.secret_key", f"secret_key 不合法: {secret_key!r}")
    adapter = _parse_gateway_adapter(raw["adapter"], f"{field}.adapter") if raw.get("adapter") is not None else None
    env_from_config = _parse_env_from_config(raw.get("env_from_config"), f"{field}.env_from_config")
    return ModelGatewaySpec(
        id=gateway_id,
        mode=mode,
        fields_json=json.dumps(fields, ensure_ascii=False, sort_keys=True),
        secret_key=secret_key,
        retry_429=retry_429,
        env_from_config=env_from_config,
        adapter=adapter,
    )


def _parse_model_gateways(raw: Any, plugin_id: str) -> tuple[ModelGatewaySpec, ...]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_MODEL_GATEWAYS:
        raise ManifestError("contributes.model_gateways", f"model_gateways 必须是 1..{MAX_MODEL_GATEWAYS} 项的数组")
    specs = tuple(_parse_model_gateway(item, f"contributes.model_gateways[{idx}]", plugin_id) for idx, item in enumerate(raw))
    ids = [spec.id for spec in specs]
    if len(set(ids)) != len(ids):
        raise ManifestError("contributes.model_gateways", "网关 id 重复")
    if sum(spec.mode == "turn_relay" for spec in specs) > 1:
        raise ManifestError("contributes.model_gateways", "一个插件最多声明一个 turn_relay")
    return specs


def _parse_background_monitor(raw: Any, runtime: RuntimeSpec | None) -> BackgroundMonitorSpec:
    path = "contributes.background_monitor"
    obj = _check_keys(raw, BACKGROUND_MONITOR_KEYS, path)
    if runtime is None or runtime.kind == "core_hook":
        raise ManifestError(path, "声明 background_monitor 必须提供常驻 runtime（巡检跑在插件自己的进程里）")
    monitor_id = obj.get("id")
    if not isinstance(monitor_id, str) or not WORKBENCH_ENTRY_ID_RE.fullmatch(monitor_id):
        raise ManifestError(f"{path}.id", f"id 不合法: {monitor_id!r}")
    title = obj.get("title")
    description = obj.get("description", "")
    if not isinstance(title, str) or not title.strip() or len(title) > 40:
        raise ManifestError(f"{path}.title", "title 必须是 1..40 字")
    if not isinstance(description, str) or len(description) > MAX_DESCRIPTION_CHARS:
        raise ManifestError(f"{path}.description", f"description 最多 {MAX_DESCRIPTION_CHARS} 字")
    return BackgroundMonitorSpec(id=monitor_id, title=title.strip(), description=description.strip())


def _expand_in_bounds(template: str, prefix: str, base_dir: Path, preserve_symlink: bool) -> Path:
    rel = template[len(prefix):]
    if not rel or "\x00" in rel or "\\" in rel or rel.startswith("/"):
        raise ValueError(f"非法路径模板: {template!r}")
    if any(part == ".." for part in Path(rel).parts):
        raise ValueError(f"禁止路径穿越: {template!r}")
    joined = Path(os.path.normpath(str(base_dir / rel)))
    base_norm = Path(os.path.normpath(str(base_dir)))
    if not joined.is_relative_to(base_norm):
        raise ValueError(f"路径越出插件目录: {template!r}")
    if preserve_symlink:
        return joined
    resolved = joined.resolve()
    if not resolved.is_relative_to(base_dir.resolve()):
        raise ValueError(f"符号链接越出插件目录: {template!r}")
    return resolved


def resolve_plugin_command(
    raw_command: str,
    raw_args: tuple[str, ...] | list[str],
    version_dir: Path,
    venv_dir: Path | None = None,
) -> tuple[str, ...]:
    """Resolve a plugin-scoped command and args strictly inside ``version_dir`` or ``venv_dir``."""
    cmd = _check_scoped_command(raw_command, "command")
    if cmd.startswith("${plugin_venv}/"):
        if venv_dir is None:
            raise ValueError("插件未准备独立 venv，无法展开 ${plugin_venv}")
        cmd_path = _expand_in_bounds(cmd, "${plugin_venv}/", venv_dir, preserve_symlink=True)
    elif cmd.startswith("${plugin_dir}/"):
        cmd_path = _expand_in_bounds(cmd, "${plugin_dir}/", version_dir, preserve_symlink=False)
    else:
        cmd_path = _expand_in_bounds(f"${{plugin_dir}}/{cmd}", "${plugin_dir}/", version_dir, preserve_symlink=False)

    if cmd_path.name.lower() in DISALLOWED_MCP_COMMANDS:
        raise ValueError(f"禁止直接使用裸 shell 或下载器命令: {raw_command!r}")
    if not cmd_path.is_file():
        raise ValueError(f"插件入口文件不存在: {cmd_path.name}")

    expanded_args: list[str] = []
    for raw in raw_args:
        if not isinstance(raw, str) or "\x00" in raw:
            raise ValueError("命令参数非法")
        if raw.startswith("${plugin_venv}/"):
            if venv_dir is None:
                raise ValueError("插件未准备独立 venv，无法展开参数中的 ${plugin_venv}")
            value = str(_expand_in_bounds(raw, "${plugin_venv}/", venv_dir, preserve_symlink=True))
        elif raw.startswith("${plugin_dir}/"):
            value = str(_expand_in_bounds(raw, "${plugin_dir}/", version_dir, preserve_symlink=False))
        else:
            if "${plugin_venv}" in raw and venv_dir is None:
                raise ValueError("插件未准备独立 venv，无法展开参数中的 ${plugin_venv}")
            if ("${plugin_dir}" in raw or "${plugin_venv}" in raw) and (".." in Path(raw).parts or "\\" in raw):
                raise ValueError(f"命令参数中的插件路径禁止穿越: {raw!r}")
            value = raw.replace("${plugin_dir}", str(version_dir.resolve()))
            if venv_dir is not None:
                value = value.replace("${plugin_venv}", str(venv_dir))
        if _PLACEHOLDER_RE.search(value):
            raise ValueError(f"命令参数包含未受支持的占位符: {raw!r}")
        expanded_args.append(value)

    if cmd_path.suffix.lower() == ".py":
        venv_python = (venv_dir / "bin" / "python") if venv_dir is not None else None
        interpreter = str(venv_python) if (venv_python is not None and venv_python.is_file()) else sys.executable
        return (interpreter, str(cmd_path), *expanded_args)
    return (str(cmd_path), *expanded_args)


def resolve_plugin_env(
    env_from_config: tuple[tuple[str, str], ...],
    config: dict[str, Any] | None,
    schema: dict[str, Any] | None = None,
) -> tuple[tuple[str, str], ...]:
    """Map non-secret plugin config values (merged with schema defaults) into safe subprocess env pairs."""
    if not env_from_config:
        return ()
    merged: dict[str, Any] = {}
    if isinstance(schema, dict):
        merged.update(plugin_schema.extract_defaults(schema))
    if isinstance(config, dict):
        merged.update(config)

    pairs: list[tuple[str, str]] = []
    for env_key, cfg_key in env_from_config:
        if not ENV_NAME_RE.fullmatch(env_key) or env_key in DISALLOWED_PLUGIN_ENV_NAMES or env_key.startswith(("COVEY_", "LARK_BRIDGE_")):
            continue
        cursor: Any = merged
        found = True
        for segment in cfg_key.split("."):
            if isinstance(cursor, dict) and segment in cursor:
                cursor = cursor[segment]
            else:
                found = False
                break
        if not found or cursor is None:
            continue
        if isinstance(cursor, bool):
            text = "1" if cursor else "0"
        elif isinstance(cursor, (int, float)):
            text = str(cursor)
        elif isinstance(cursor, str):
            text = cursor.strip()
        else:
            continue
        if text:
            pairs.append((env_key, text))
    return tuple(pairs)


def _validate_mcp_server(entry: Any, idx: int) -> None:
    path = f"contributes.mcp_servers[{idx}]"
    obj = _check_keys(entry, MCP_SERVER_KEYS, path)
    sid = obj.get("id")
    if not isinstance(sid, str) or not PLUGIN_ID_RE.fullmatch(sid):
        raise ManifestError(f"{path}.id", f"MCP Server ID 不合法: {sid!r}")
    if obj.get("transport", "stdio") != "stdio":
        raise ManifestError(f"{path}.transport", "目前仅支持 stdio 传输")
    cmd = obj.get("command")
    if not isinstance(cmd, str) or not cmd.strip():
        raise ManifestError(f"{path}.command", "command 不能为空")
    base_cmd = Path(cmd).name if not cmd.startswith("${") else cmd
    if cmd in DISALLOWED_MCP_COMMANDS or base_cmd in DISALLOWED_MCP_COMMANDS:
        raise ManifestError(f"{path}.command", f"禁止直接使用裸 shell 或下载器命令: {cmd!r}")
    if not cmd.startswith(("${plugin_venv}/", "${plugin_dir}/")):
        _check_relative_path(cmd, f"{path}.command")
    args = obj.get("args", [])
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ManifestError(f"{path}.args", "args 必须是字符串列表")
    scopes = obj.get("scopes", ["topic"])
    if not isinstance(scopes, list) or not scopes or any(s not in SCOPES_ALLOWED for s in scopes):
        raise ManifestError(f"{path}.scopes", f"scopes 只允许 {sorted(SCOPES_ALLOWED)}")
    eager_hint = obj.get("eager_hint", "lazy")
    if eager_hint not in ("lazy", "eager"):
        raise ManifestError(f"{path}.eager_hint", "eager_hint 须为 lazy 或 eager")
    timeout = obj.get("timeout_seconds", 60)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= 300):
        raise ManifestError(f"{path}.timeout_seconds", "timeout_seconds 须为 1..300 的整数")
    env_keys = obj.get("env_keys", [])
    if not isinstance(env_keys, list) or not all(isinstance(k, str) and k.strip() for k in env_keys):
        raise ManifestError(f"{path}.env_keys", "env_keys 必须是字符串列表")


def _parse_workbench(raw: Any, runtime: RuntimeSpec | None) -> tuple[WorkbenchEntrySpec, ...]:
    if not isinstance(raw, list):
        raise ManifestError("contributes.workbench", "workbench 必须是数组")
    if len(raw) > MAX_WORKBENCH_ENTRIES:
        raise ManifestError("contributes.workbench", f"单个插件最多声明 {MAX_WORKBENCH_ENTRIES} 个工作台入口")
    seen_ids: set[str] = set()
    entries: list[WorkbenchEntrySpec] = []
    for idx, item in enumerate(raw):
        path = f"contributes.workbench[{idx}]"
        if not isinstance(item, dict):
            raise ManifestError(path, "必须是 JSON 对象")
        forbidden = sorted(set(item) & WORKBENCH_FORBIDDEN_KEYS)
        if forbidden:
            raise ManifestError(
                f"{path}.{forbidden[0]}",
                f"禁止声明 {forbidden[0]} 字段（排序与置顶归用户本地控制，且禁止注入 HTML 或 iframe）",
            )
        obj = _check_keys(item, WORKBENCH_ENTRY_KEYS, path)
        entry_id = obj.get("id")
        if not isinstance(entry_id, str) or not WORKBENCH_ENTRY_ID_RE.fullmatch(entry_id):
            raise ManifestError(f"{path}.id", f"工作台入口 id 不合法: {entry_id!r}")
        if entry_id in seen_ids:
            raise ManifestError(f"{path}.id", f"工作台入口 id 重复: {entry_id!r}")
        seen_ids.add(entry_id)

        title = obj.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 24:
            raise ManifestError(f"{path}.title", "title 必须是 1..24 字非空字符串")
        title = title.strip()

        short_raw = obj.get("short_title", "")
        if not isinstance(short_raw, str) or len(short_raw.strip()) > 10:
            raise ManifestError(f"{path}.short_title", "short_title 必须是 10 字以内字符串")
        short_title = short_raw.strip()

        icon = obj.get("icon")
        if not isinstance(icon, str) or icon not in WORKBENCH_ICONS:
            raise ManifestError(f"{path}.icon", f"icon 必须在 24 个标准语义图标白名单内: {icon!r}")

        template = obj.get("template")
        if not isinstance(template, str) or template not in WORKBENCH_TEMPLATES:
            raise ManifestError(f"{path}.template", f"template 须为 {'/'.join(WORKBENCH_TEMPLATES)}")
        if template != "external_link" and runtime is None:
            raise ManifestError(f"{path}.template", f"模板 {template} 需要声明 runtime 以响应工作台 RPC")

        badge_mode = obj.get("badge_mode", "dot_or_count")
        if not isinstance(badge_mode, str) or badge_mode not in WORKBENCH_BADGE_MODES:
            raise ManifestError(f"{path}.badge_mode", f"badge_mode 须为 {'/'.join(WORKBENCH_BADGE_MODES)}")

        caps_raw = obj.get("capabilities", {})
        if not isinstance(caps_raw, dict):
            raise ManifestError(f"{path}.capabilities", "capabilities 必须是布尔映射对象")
        unknown_caps = sorted(set(caps_raw) - WORKBENCH_CAPABILITY_KEYS)
        if unknown_caps:
            raise ManifestError(f"{path}.capabilities", f"未知能力键: {', '.join(unknown_caps)}")
        caps_pairs: list[tuple[str, bool]] = []
        for ck, cv in sorted(caps_raw.items()):
            if not isinstance(cv, bool):
                raise ManifestError(f"{path}.capabilities.{ck}", "能力值必须是布尔值")
            caps_pairs.append((ck, cv))

        label_raw = obj.get("open_external_label", "")
        if not isinstance(label_raw, str) or len(label_raw.strip()) > 24:
            raise ManifestError(f"{path}.open_external_label", "open_external_label 必须是 24 字以内字符串")
        open_external_label = label_raw.strip()

        desc_raw = obj.get("description", "")
        if not isinstance(desc_raw, str) or len(desc_raw.strip()) > 120:
            raise ManifestError(f"{path}.description", "description 必须是 120 字以内字符串")
        description = desc_raw.strip()

        ext_raw = obj.get("external_url", "")
        if not isinstance(ext_raw, str) or len(ext_raw) > 500:
            raise ManifestError(f"{path}.external_url", "external_url 必须是 500 字以内字符串")
        external_url = ext_raw.strip()
        if template == "external_link" and not external_url:
            raise ManifestError(f"{path}.external_url", "external_link 模板必须提供 https:// 链接")
        if external_url:
            parts = urlsplit(external_url)
            if parts.scheme != "https" or not parts.netloc or any(ch.isspace() for ch in external_url):
                raise ManifestError(f"{path}.external_url", "external_url 仅允许不含空白的 https:// 链接")

        entries.append(
            WorkbenchEntrySpec(
                id=entry_id,
                title=title,
                short_title=short_title,
                icon=icon,
                template=template,
                badge_mode=badge_mode,
                capabilities=tuple(caps_pairs),
                open_external_label=open_external_label,
                external_url=external_url,
                description=description,
            )
        )
    return tuple(entries)


def _parse_settings_pages(raw: Any, runtime: RuntimeSpec | None) -> tuple[SettingsPageSpec, ...]:
    if not isinstance(raw, list):
        raise ManifestError("contributes.settings_pages", "settings_pages 必须是数组")
    if len(raw) > MAX_SETTINGS_PAGES:
        raise ManifestError("contributes.settings_pages", f"单个插件最多声明 {MAX_SETTINGS_PAGES} 个设置子页")
    if raw and runtime is None:
        raise ManifestError("contributes.settings_pages", "声明 settings_pages 需要提供 runtime 以响应 workbench RPC")
    seen_ids: set[str] = set()
    pages: list[SettingsPageSpec] = []
    for idx, item in enumerate(raw):
        path = f"contributes.settings_pages[{idx}]"
        if not isinstance(item, dict):
            raise ManifestError(path, "必须是 JSON 对象")
        forbidden = sorted(set(item) & WORKBENCH_FORBIDDEN_KEYS)
        if forbidden:
            raise ManifestError(
                f"{path}.{forbidden[0]}",
                f"禁止声明 {forbidden[0]} 字段（排序归宿主控制，且禁止注入 HTML 或 iframe）",
            )
        obj = _check_keys(item, SETTINGS_PAGE_KEYS, path)
        page_id = obj.get("id")
        if not isinstance(page_id, str) or not WORKBENCH_ENTRY_ID_RE.fullmatch(page_id):
            raise ManifestError(f"{path}.id", f"设置页 id 不合法: {page_id!r}")
        if page_id in seen_ids:
            raise ManifestError(f"{path}.id", f"设置页 id 重复: {page_id!r}")
        seen_ids.add(page_id)

        title = obj.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 24:
            raise ManifestError(f"{path}.title", "title 必须是 1..24 字非空字符串")
        title = title.strip()

        icon = obj.get("icon", "wrench")
        if not isinstance(icon, str) or icon not in WORKBENCH_ICONS:
            raise ManifestError(f"{path}.icon", f"icon 必须在 24 个标准语义图标白名单内: {icon!r}")

        desc_raw = obj.get("description", "")
        if not isinstance(desc_raw, str) or len(desc_raw.strip()) > 120:
            raise ManifestError(f"{path}.description", "description 必须是 120 字以内字符串")
        description = desc_raw.strip()

        replaces = obj.get("replaces", "")
        if not isinstance(replaces, str) or replaces not in SETTINGS_PAGE_REPLACES:
            raise ManifestError(f"{path}.replaces", "replaces 仅支持为空或 'proxy'")

        route_raw = obj.get("route", "")
        if not isinstance(route_raw, str) or len(route_raw.strip()) > 128:
            raise ManifestError(f"{path}.route", "route 必须是 128 字以内字符串")
        route = route_raw.strip()

        pages.append(
            SettingsPageSpec(
                id=page_id,
                title=title,
                icon=icon,
                description=description,
                replaces=replaces,
                route=route,
            )
        )
    return tuple(pages)


@dataclass(frozen=True)
class _Contributed:
    """What ``contributes`` declares beyond its raw JSON, parsed once."""

    slots: tuple[str, ...]
    acp_agent: AcpAgentSpec | None = None
    quota_source: QuotaSourceSpec | None = None
    workbench: tuple[WorkbenchEntrySpec, ...] = ()
    settings_pages: tuple[SettingsPageSpec, ...] = ()
    model_gateways: tuple[ModelGatewaySpec, ...] = ()
    background_monitor: BackgroundMonitorSpec | None = None


def _validate_channel_capabilities(raw: Any) -> None:
    caps = _check_keys(raw, CHANNEL_CAPABILITY_KEYS, "contributes.channel.capabilities")
    if "format" in caps and (not isinstance(caps["format"], str) or caps["format"] not in CHANNEL_FORMATS):
        raise ManifestError(
            "contributes.channel.capabilities.format",
            f"format 须为 {'/'.join(CHANNEL_FORMATS)}",
        )
    if "asks" in caps and (not isinstance(caps["asks"], str) or caps["asks"] not in CHANNEL_ASK_MODES):
        raise ManifestError(
            "contributes.channel.capabilities.asks",
            f"asks 须为 {'/'.join(CHANNEL_ASK_MODES)}",
        )
    if "max_text" in caps:
        max_text = caps["max_text"]
        if isinstance(max_text, bool) or not isinstance(max_text, int) or max_text < 1:
            raise ManifestError("contributes.channel.capabilities.max_text", "max_text 须为正整数")
    if "reply_window_hours" in caps:
        hours = caps["reply_window_hours"]
        if isinstance(hours, bool) or not isinstance(hours, int) or hours < 0:
            raise ManifestError("contributes.channel.capabilities.reply_window_hours", "reply_window_hours 须为非负整数")
    for bkey in sorted(CHANNEL_CAPABILITY_BOOL_KEYS):
        if bkey in caps and not isinstance(caps[bkey], bool):
            raise ManifestError(f"contributes.channel.capabilities.{bkey}", f"{bkey} 必须是布尔值")


def _parse_contributes(raw: Any, runtime: RuntimeSpec | None, warnings: list[str], plugin_id: str) -> _Contributed:
    if not isinstance(raw, dict):
        raise ManifestError("contributes", "contributes 必须是 JSON 对象")
    slots: list[str] = []
    acp_agent: AcpAgentSpec | None = None
    quota_source: QuotaSourceSpec | None = None
    workbench: tuple[WorkbenchEntrySpec, ...] = ()
    settings_pages: tuple[SettingsPageSpec, ...] = ()
    model_gateways: tuple[ModelGatewaySpec, ...] = ()
    background_monitor: BackgroundMonitorSpec | None = None
    for key in raw:
        if key not in KNOWN_CONTRIBUTES_KEYS:
            warnings.append(f"忽略未知扩展点 contributes.{key}（可能需要更新 Covey 版本）")

    if "channel" in raw and raw["channel"] is not None:
        ch = _check_keys(raw["channel"], CHANNEL_KEYS, "contributes.channel")
        if runtime is None:
            raise ManifestError("contributes.channel", "声明 channel 能力槽必须提供 runtime")
        if not isinstance(ch.get("id"), str) or not PLUGIN_ID_RE.fullmatch(ch["id"]):
            raise ManifestError("contributes.channel.id", "channel.id 不合法")
        if not isinstance(ch.get("display_name"), str) or not ch["display_name"].strip():
            raise ManifestError("contributes.channel.display_name", "channel.display_name 不能为空")
        if "capabilities" in ch and ch["capabilities"] is not None:
            _validate_channel_capabilities(ch["capabilities"])
        if "yields" in ch and (not isinstance(ch["yields"], list) or not all(isinstance(y, str) for y in ch["yields"])):
            raise ManifestError("contributes.channel.yields", "yields 必须是字符串列表")
        slots.append("channel")

    if "connector" in raw and raw["connector"] is not None:
        conn = _check_keys(raw["connector"], CONNECTOR_KEYS, "contributes.connector")
        if runtime is None:
            raise ManifestError("contributes.connector", "声明 connector 能力槽必须提供 runtime")
        if not isinstance(conn.get("id"), str) or not PLUGIN_ID_RE.fullmatch(conn["id"]):
            raise ManifestError("contributes.connector.id", "connector.id 不合法")
        caps = conn.get("capabilities")
        if not isinstance(caps, list) or not caps or not all(isinstance(c, str) for c in caps):
            raise ManifestError("contributes.connector.capabilities", "connector.capabilities 必须是非空字符串数组")
        bad_caps = set(caps) - CONNECTOR_CAPABILITY_KEYS
        if bad_caps:
            raise ManifestError("contributes.connector.capabilities", f"未知 connector 子能力: {', '.join(sorted(bad_caps))}")
        slots.append("connector")

    if "declarative" in raw and raw["declarative"] is not None:
        decl = _check_keys(raw["declarative"], DECLARATIVE_KEYS, "contributes.declarative")
        skills = decl.get("skills", [])
        if not isinstance(skills, list):
            raise ManifestError("contributes.declarative.skills", "skills 必须是数组")
        for idx, item in enumerate(skills):
            spath = f"contributes.declarative.skills[{idx}]"
            sobj = _check_keys(item, SKILL_SPEC_KEYS, spath)
            if not isinstance(sobj.get("name"), str) or not PLUGIN_ID_RE.fullmatch(sobj["name"]):
                raise ManifestError(f"{spath}.name", "skill 名称不合法")
            _check_relative_path(sobj.get("path", ""), f"{spath}.path")
            scopes = sobj.get("scopes", ["topic"])
            if not isinstance(scopes, list) or not scopes or any(s not in SCOPES_ALLOWED for s in scopes):
                raise ManifestError(f"{spath}.scopes", f"scopes 只允许 {sorted(SCOPES_ALLOWED)}")
            desc_max = sobj.get("description_bytes_max", MAX_SKILL_DESCRIPTION_BYTES)
            if isinstance(desc_max, bool) or not isinstance(desc_max, int) or not (1 <= desc_max <= MAX_SKILL_DESCRIPTION_BYTES):
                raise ManifestError(f"{spath}.description_bytes_max", f"须为 1..{MAX_SKILL_DESCRIPTION_BYTES} 整数")
        prompts = decl.get("prompts", [])
        if not isinstance(prompts, list):
            raise ManifestError("contributes.declarative.prompts", "prompts 必须是数组")
        if skills or prompts or runtime is None:
            slots.append("declarative")

    if "mcp_servers" in raw and raw["mcp_servers"] is not None:
        servers = raw["mcp_servers"]
        if not isinstance(servers, list):
            raise ManifestError("contributes.mcp_servers", "mcp_servers 必须是数组")
        for idx, entry in enumerate(servers):
            _validate_mcp_server(entry, idx)

    if "acp_agent" in raw and raw["acp_agent"] is not None:
        acp_agent = _parse_acp_agent(raw["acp_agent"])
        slots.append("acp_agent")

    if "quota_source" in raw and raw["quota_source"] is not None:
        quota_source = _parse_quota_source(raw["quota_source"])
        slots.append("quota_source")

    if "workbench" in raw and raw["workbench"] is not None:
        workbench = _parse_workbench(raw["workbench"], runtime)
        if workbench:
            slots.append("workbench")

    if "settings_pages" in raw and raw["settings_pages"] is not None:
        settings_pages = _parse_settings_pages(raw["settings_pages"], runtime)

    if raw.get("model_gateways") is not None:
        model_gateways = _parse_model_gateways(raw["model_gateways"], plugin_id)
        slots.append("model_gateway")

    if raw.get("background_monitor") is not None:
        background_monitor = _parse_background_monitor(raw["background_monitor"], runtime)
        slots.append("background_monitor")

    if runtime is not None and runtime.kind == "core_hook" and "core_hook" not in slots:
        slots.append("core_hook")
    if not slots:
        if runtime is None:
            slots.append("declarative")
        else:
            raise ManifestError("contributes", "至少需要声明一个能力槽（channel/connector/declarative/acp_agent/quota_source/"
                                               "workbench/model_gateways/background_monitor）")
    return _Contributed(
        slots=tuple(slots),
        acp_agent=acp_agent,
        quota_source=quota_source,
        workbench=workbench,
        settings_pages=settings_pages,
        model_gateways=model_gateways,
        background_monitor=background_monitor,
    )


def _schema_field(schema: Mapping[str, Any] | None, dotted: str) -> Mapping[str, Any] | None:
    """The configuration schema's field at ``key`` or ``group.key`` (the detail page nests one level at most)."""
    node: Any = schema
    for part in dotted.split(".", 1):
        props = node.get("properties") if isinstance(node, Mapping) else None
        node = props.get(part) if isinstance(props, Mapping) else None
    return node if isinstance(node, Mapping) else None


def _parse_detail_rows(raw: Any, schema: Mapping[str, Any] | None) -> tuple[DetailRowSpec, ...]:
    """``contributes.detail_rows``: a few configuration fields shown on one detail-page row and edited in place."""
    if not isinstance(raw, list):
        raise ManifestError("contributes.detail_rows", "detail_rows 必须是数组")
    if len(raw) > MAX_DETAIL_ROWS:
        raise ManifestError("contributes.detail_rows", f"最多声明 {MAX_DETAIL_ROWS} 行")
    seen_ids: set[str] = set()
    seen_fields: set[str] = set()
    rows: list[DetailRowSpec] = []
    for idx, item in enumerate(raw):
        path = f"contributes.detail_rows[{idx}]"
        obj = _check_keys(item, DETAIL_ROW_KEYS, path)
        row_id = obj.get("id")
        if not isinstance(row_id, str) or not WORKBENCH_ENTRY_ID_RE.fullmatch(row_id) or row_id in seen_ids:
            raise ManifestError(f"{path}.id", f"行 id 不合法或重复: {row_id!r}")
        seen_ids.add(row_id)
        title = obj.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 24:
            raise ManifestError(f"{path}.title", "title 必须是 1..24 字非空字符串")
        desc = obj.get("description", "")
        if not isinstance(desc, str) or len(desc.strip()) > 80:
            raise ManifestError(f"{path}.description", "description 必须是 80 字以内字符串")
        fields = obj.get("fields")
        if not isinstance(fields, list) or not fields or len(fields) > MAX_DETAIL_ROW_FIELDS:
            raise ManifestError(f"{path}.fields", f"fields 必须是 1..{MAX_DETAIL_ROW_FIELDS} 个配置字段路径")
        for fpath in fields:
            field = _schema_field(schema, fpath) if isinstance(fpath, str) else None
            if field is None:
                raise ManifestError(f"{path}.fields", f"configuration 里没有这个字段: {fpath!r}")
            if field.get("type") == "object" and field.get("format") != "model_binding":
                raise ManifestError(f"{path}.fields", f"只能放单个字段，不能放整组: {fpath!r}")
            if fpath in seen_fields:
                raise ManifestError(f"{path}.fields", f"字段只能出现在一行里: {fpath!r}")
            seen_fields.add(fpath)
        rows.append(DetailRowSpec(id=row_id, title=title.strip(), fields=tuple(fields), description=desc.strip()))
    return tuple(rows)


def _parse_auth_tracks(raw: Any, default_provider: str) -> tuple[AuthTrackSpec, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("auth.tracks", "tracks 必须是数组")
    if len(raw) > MAX_AUTH_TRACKS:
        raise ManifestError("auth.tracks", f"最多声明 {MAX_AUTH_TRACKS} 条登录轨")
    seen_ids: set[str] = set()
    tracks: list[AuthTrackSpec] = []
    for idx, item in enumerate(raw):
        path = f"auth.tracks[{idx}]"
        obj = _check_keys(item, AUTH_TRACK_KEYS, path)
        track_id = obj.get("id")
        if not isinstance(track_id, str) or not WORKBENCH_ENTRY_ID_RE.fullmatch(track_id):
            raise ManifestError(f"{path}.id", f"登录轨 id 不合法: {track_id!r}")
        if track_id in seen_ids:
            raise ManifestError(f"{path}.id", f"登录轨 id 重复: {track_id!r}")
        seen_ids.add(track_id)

        label = obj.get("label")
        if not isinstance(label, str) or not label.strip() or len(label.strip()) > 40:
            raise ManifestError(f"{path}.label", "label 必须是 1..40 字非空字符串")

        provider = obj.get("connection_provider", default_provider)
        if not isinstance(provider, str) or len(provider.strip()) > 64:
            raise ManifestError(f"{path}.connection_provider", "connection_provider 必须是 64 字以内字符串")
        provider = provider.strip()

        for bkey in ("optional", "unofficial", "can_login", "can_logout"):
            if bkey in obj and not isinstance(obj[bkey], bool):
                raise ManifestError(f"{path}.{bkey}", f"{bkey} 必须是布尔值")

        hint_raw = obj.get("hint", "")
        if not isinstance(hint_raw, str) or len(hint_raw.strip()) > 120:
            raise ManifestError(f"{path}.hint", "hint 必须是 120 字以内字符串")

        default_state = obj.get("default_state", "signed_out")
        if not isinstance(default_state, str) or default_state not in AUTH_STATES:
            raise ManifestError(f"{path}.default_state", f"default_state 须为 {'/'.join(AUTH_STATES)}")

        login_label = obj.get("login_label", "")
        if not isinstance(login_label, str) or len(login_label.strip()) > 10:
            raise ManifestError(f"{path}.login_label", "login_label 必须是 10 字以内字符串")

        tracks.append(
            AuthTrackSpec(
                id=track_id,
                label=label.strip(),
                connection_provider=provider,
                optional=bool(obj.get("optional", False)),
                unofficial=bool(obj.get("unofficial", False)),
                can_login=bool(obj.get("can_login", True)),
                can_logout=bool(obj.get("can_logout", obj.get("can_login", True))),
                hint=hint_raw.strip(),
                default_state=default_state,
                login_label=login_label.strip(),
            )
        )
    return tuple(tracks)


def _parse_auth(raw: Any) -> AuthSpec | None:
    if raw is None:
        return None
    obj = _check_keys(raw, AUTH_KEYS, "auth")
    provider = _require_str(obj, "connection_provider", max_len=64)
    mode = obj.get("mode", "multi_step")
    if mode not in AUTH_MODES:
        raise ManifestError("auth.mode", f"mode 须为 {'/'.join(AUTH_MODES)}")
    steps = obj.get("supported_steps", [])
    if not isinstance(steps, list) or not all(isinstance(s, str) for s in steps):
        raise ManifestError("auth.supported_steps", "supported_steps 必须是字符串列表")
    bad_steps = [s for s in steps if s not in AUTH_STEP_KINDS]
    if bad_steps:
        raise ManifestError("auth.supported_steps", f"不支持的登录步骤（数字验证码统一为 pin）: {', '.join(bad_steps)}")
    req_login = obj.get("requires_login_after_install", False)
    if not isinstance(req_login, bool):
        raise ManifestError("auth.requires_login_after_install", "必须是布尔值")
    tracks = _parse_auth_tracks(obj.get("tracks"), provider)
    status_rpc = obj.get("status_rpc", False)
    if not isinstance(status_rpc, bool):
        raise ManifestError("auth.status_rpc", "status_rpc 必须是布尔值")
    notice_raw = obj.get("notice", "")
    if not isinstance(notice_raw, str) or len(notice_raw.strip()) > 200:
        raise ManifestError("auth.notice", "notice 必须是 200 字以内字符串")
    title_raw = obj.get("title", "")
    if not isinstance(title_raw, str) or len(title_raw.strip()) > 20:
        raise ManifestError("auth.title", "title 必须是 20 字以内字符串")
    return AuthSpec(
        connection_provider=provider,
        mode=mode,
        supported_steps=tuple(steps),
        requires_login_after_install=req_login,
        tracks=tracks,
        status_rpc=status_rpc,
        notice=notice_raw.strip(),
        title=title_raw.strip(),
    )


def _parse_secrets(raw: Any) -> tuple[SecretSpec, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ManifestError("secrets", "secrets 必须是数组")
    if len(raw) > MAX_SECRETS:
        raise ManifestError("secrets", f"密钥项数量超过上限 {MAX_SECRETS}")
    seen: set[str] = set()
    specs: list[SecretSpec] = []
    for idx, entry in enumerate(raw):
        path = f"secrets[{idx}]"
        obj = _check_keys(entry, SECRET_SPEC_KEYS, path)
        key = obj.get("key")
        if not isinstance(key, str) or not SECRET_KEY_RE.fullmatch(key):
            raise ManifestError(f"{path}.key", f"密钥名不合法: {key!r}")
        if key in seen:
            raise ManifestError(f"{path}.key", f"密钥名重复: {key!r}")
        seen.add(key)
        title = obj.get("title")
        if not isinstance(title, str) or not title.strip() or len(title) > 60:
            raise ManifestError(f"{path}.title", "title 必须是 1..60 字字符串")
        managed_by = obj.get("managed_by", "user")
        if managed_by not in ("user", "auth"):
            raise ManifestError(f"{path}.managed_by", "managed_by 须为 user 或 auth")
        required = obj.get("required", False)
        if not isinstance(required, bool):
            raise ManifestError(f"{path}.required", "required 必须是布尔值")
        desc = obj.get("description", "")
        if not isinstance(desc, str) or len(desc) > 200:
            raise ManifestError(f"{path}.description", "description 必须是 200 字以内字符串")
        specs.append(SecretSpec(key=key, title=title, managed_by=managed_by, required=required, description=desc))
    return tuple(specs)


def _parse_settings_check(raw: Any) -> SettingsCheckSpec:
    if raw is None:
        return SettingsCheckSpec()
    obj = _check_keys(raw, SETTINGS_CHECK_KEYS, "settings_check")
    enabled = obj.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ManifestError("settings_check.enabled", "enabled 必须是布尔值")
    timeout = obj.get("timeout_seconds", 10)
    if isinstance(timeout, bool) or not isinstance(timeout, int) or not (1 <= timeout <= MAX_SETTINGS_CHECK_TIMEOUT):
        raise ManifestError("settings_check.timeout_seconds", f"timeout_seconds 须为 1..{MAX_SETTINGS_CHECK_TIMEOUT} 整数")
    command_raw = obj.get("command")
    command = ""
    if command_raw is not None and command_raw != "":
        command = _check_scoped_command(command_raw, "settings_check.command")
    args = _check_command_args(obj.get("args", []), "settings_check.args")
    if args and not command:
        raise ManifestError("settings_check.args", "声明 settings_check.args 时必须提供 command")
    env_from_config = _parse_env_from_config(obj.get("env_from_config"), "settings_check.env_from_config")
    return SettingsCheckSpec(
        enabled=enabled,
        timeout_seconds=timeout,
        command=command,
        args=args,
        env_from_config=env_from_config,
    )


def _parse_permissions(raw: Any) -> PermissionsSpec:
    obj = _check_keys(raw, PERMISSIONS_KEYS, "permissions")
    hosts = obj.get("network_hosts", [])
    if not isinstance(hosts, list) or not all(isinstance(h, str) and HOST_RE.fullmatch(h) for h in hosts):
        raise ManifestError("permissions.network_hosts", "network_hosts 必须是纯域名列表（不含协议或路径）")
    local_data = obj.get("local_data", False)
    if not isinstance(local_data, bool):
        raise ManifestError("permissions.local_data", "local_data 必须是布尔值")
    conns = obj.get("connections", [])
    if not isinstance(conns, list) or not all(isinstance(c, str) and c.strip() for c in conns):
        raise ManifestError("permissions.connections", "connections 必须是非空字符串列表")
    write_conf = obj.get("write_confirmation", "confirm_always")
    if write_conf not in WRITE_CONFIRMATIONS:
        raise ManifestError("permissions.write_confirmation", f"write_confirmation 须为 {'/'.join(WRITE_CONFIRMATIONS)}")
    risk_level = obj.get("risk_level", "low")
    if risk_level not in RISK_LEVELS:
        raise ManifestError("permissions.risk_level", f"risk_level 须为 {'/'.join(RISK_LEVELS)}")
    summary = obj.get("summary")
    if not isinstance(summary, list) or not summary or not all(isinstance(s, str) and s.strip() for s in summary):
        raise ManifestError("permissions.summary", "summary 必须是非空白话说明列表")
    grants = {grant: obj.get(grant, False) for grant in GRANT_FLAGS}
    for grant, value in grants.items():
        if not isinstance(value, bool):
            raise ManifestError(f"permissions.{grant}", f"{grant} 必须是布尔值")
    return PermissionsSpec(
        network_hosts=tuple(hosts),
        local_data=local_data,
        connections=tuple(conns),
        write_confirmation=write_conf,
        risk_level=risk_level,
        summary=tuple(summary),
        host_dirs=_parse_host_dirs(obj.get("host_dirs", [])),
        **grants,
    )


def _parse_host_dirs(raw: Any) -> tuple[HostDirSpec, ...]:
    """``permissions.host_dirs``: relative directories under the host user's home, each handed over in one variable."""
    if not isinstance(raw, list):
        raise ManifestError("permissions.host_dirs", "host_dirs 必须是数组")
    if len(raw) > MAX_HOST_DIRS:
        raise ManifestError("permissions.host_dirs", f"最多声明 {MAX_HOST_DIRS} 个本机目录")
    seen_envs: set[str] = set()
    specs: list[HostDirSpec] = []
    for idx, item in enumerate(raw):
        path = f"permissions.host_dirs[{idx}]"
        obj = _check_keys(item, HOST_DIR_KEYS, path)
        rel = obj.get("path")
        if not isinstance(rel, str) or not rel.strip() or len(rel) > 128:
            raise ManifestError(f"{path}.path", "path 必须是 128 字以内的非空相对路径")
        parts = rel.split("/")
        if (rel.startswith(("/", "~")) or "\\" in rel or any(part in ("", ".", "..") for part in parts)
                or "$" in rel or any(ch.isspace() for ch in rel)):
            raise ManifestError(f"{path}.path", f"path 只能是家目录下的相对路径（不带 ~、..、$ 和空白）: {rel!r}")
        if parts[0] in HOST_DIR_DENIED_ROOTS:
            raise ManifestError(f"{path}.path", f"不允许复用本机凭据目录: {parts[0]}")
        env = obj.get("env")
        if not isinstance(env, str) or not ENV_NAME_RE.fullmatch(env):
            raise ManifestError(f"{path}.env", f"环境变量名不合法: {env!r}")
        if env in DISALLOWED_PLUGIN_ENV_NAMES or env.startswith(("COVEY_", "LARK_BRIDGE_")):
            raise ManifestError(f"{path}.env", f"禁止通过 host_dirs 覆盖受保护环境变量: {env!r}")
        if env in seen_envs:
            raise ManifestError(f"{path}.env", f"环境变量名重复: {env!r}")
        seen_envs.add(env)
        title = obj.get("title")
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 40:
            raise ManifestError(f"{path}.title", "title 必须是 1..40 字的白话用途说明")
        specs.append(HostDirSpec(path=rel, env=env, title=title.strip()))
    return tuple(specs)


def resolve_host_dirs(
    specs: Sequence[HostDirSpec],
    home: Path,
    protected: Sequence[Path],
) -> tuple[list[tuple[str, str]], list[str]]:
    """Resolve declared host directories into ``(env, absolute path)`` pairs, refusing any that leave ``home``.

    Symlinks are followed before the check, so a link out of the home (or into Covey's own data) is refused rather
    than handed over. A directory that does not exist yet is still handed over: the tool creates it on first login,
    in the place every other program on the machine reads. Returns the pairs and one plain sentence per refusal.
    """
    real_home = home.resolve()
    guarded = [p.resolve() for p in protected]
    pairs: list[tuple[str, str]] = []
    refused: list[str] = []
    for spec in specs:
        target = (real_home / spec.path).resolve()
        if target == real_home or not target.is_relative_to(real_home):
            refused.append(f"本机目录 ~/{spec.path} 解析到家目录以外，没有交给插件")
            continue
        if any(target.is_relative_to(g) or g.is_relative_to(target) for g in guarded):
            refused.append(f"本机目录 ~/{spec.path} 和 Covey 自己的数据目录重叠，没有交给插件")
            continue
        pairs.append((spec.env, str(target)))
    return pairs, refused


def parse_manifest_dict(data: Any, allow_core_hook: bool = False) -> Manifest:
    """Validate a decoded ``covey-plugin.json`` dictionary and return an immutable ``Manifest``."""
    obj = _check_keys(data, TOP_KEYS, "manifest")
    if obj.get("manifest_version") != MANIFEST_VERSION or isinstance(obj.get("manifest_version"), bool):
        raise ManifestError("manifest_version", f"manifest_version 必须固定为整数 {MANIFEST_VERSION}")

    plugin_id = obj.get("id")
    if not validate_plugin_id(plugin_id):
        raise ManifestError("id", "插件 id 须匹配 ^[a-z0-9][a-z0-9_-]{1,31}$（2–32 位）")
    warnings: list[str] = []
    runtime = _parse_runtime(obj.get("runtime"), allow_core_hook=allow_core_hook)
    if "_" in plugin_id and (runtime is None or runtime.kind != "core_hook"):
        warnings.append(f"插件 id {plugin_id!r} 建议使用连字符而非下划线")

    name = _require_str(obj, "name", max_len=MAX_NAME_CHARS)
    version = _require_str(obj, "version", max_len=64)
    try:
        parse_semver(version)
    except ValueError as exc:
        raise ManifestError("version", str(exc)) from exc
    description = _require_str(obj, "description", max_len=MAX_DESCRIPTION_CHARS)
    publisher = _require_str(obj, "publisher", max_len=80)
    homepage = _require_str(obj, "homepage", max_len=300, allow_empty=True)
    if homepage:
        parts = urlsplit(homepage)
        if parts.scheme != "https" or not parts.netloc:
            raise ManifestError("homepage", "homepage 仅允许 https:// 链接或空字符串")
    license_id = _require_str(obj, "license", max_len=80)

    official = obj.get("official_protocol")
    if not isinstance(official, bool):
        raise ManifestError("official_protocol", "official_protocol 必须是布尔值")
    risk_notice = obj.get("risk_notice", "")
    if not isinstance(risk_notice, str) or len(risk_notice) > MAX_RISK_NOTICE_CHARS:
        raise ManifestError("risk_notice", f"risk_notice 必须是 {MAX_RISK_NOTICE_CHARS} 字以内字符串")
    if not official and not risk_notice.strip():
        raise ManifestError("risk_notice", "非官方协议插件（official_protocol=false）必须填写 risk_notice 风险说明")

    engines = _check_keys(obj.get("engines"), ENGINES_KEYS, "engines")
    covey_engine = engines.get("covey")
    if not isinstance(covey_engine, str) or not covey_engine.strip():
        raise ManifestError("engines.covey", "engines.covey 不能为空")
    protocol = engines.get("plugin_protocol")
    if isinstance(protocol, bool) or not isinstance(protocol, int):
        raise ManifestError("engines.plugin_protocol", "engines.plugin_protocol 必须是整数")

    contributed = _parse_contributes(obj.get("contributes"), runtime, warnings, plugin_id)
    auth = _parse_auth(obj.get("auth"))
    secrets = _parse_secrets(obj.get("secrets"))
    secret_keys = tuple(item.key for item in secrets)
    for idx, gateway in enumerate(contributed.model_gateways):
        if gateway.secret_key and gateway.secret_key not in secret_keys:
            raise ManifestError(f"contributes.model_gateways[{idx}].secret_key",
                                f"secret_key {gateway.secret_key!r} 没有在 secrets 里声明")
    if obj.get("configuration") is not None:
        try:
            plugin_schema.validate_schema(obj["configuration"], secret_keys=secret_keys)
        except plugin_schema.SchemaError as exc:
            raise ManifestError(exc.path, exc.detail) from exc
    contributes_raw = obj.get("contributes") if isinstance(obj.get("contributes"), dict) else {}
    detail_rows_raw = contributes_raw.get("detail_rows")
    detail_rows = _parse_detail_rows(detail_rows_raw, obj.get("configuration")) if detail_rows_raw is not None else ()
    settings_check = _parse_settings_check(obj.get("settings_check"))
    permissions = _parse_permissions(obj.get("permissions"))
    _check_gateway_hosts(contributed.model_gateways, permissions)
    workbench = contributed.workbench
    digest = permissions_digest(permissions.to_dict(), workbench=workbench)

    # Keep the manifest's declared field order so configuration.properties renders in the author's order.
    raw_json = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    return Manifest(
        manifest_version=MANIFEST_VERSION,
        id=plugin_id,
        name=name,
        version=version,
        description=description,
        publisher=publisher,
        homepage=homepage,
        license=license_id,
        official_protocol=official,
        risk_notice=risk_notice,
        covey_engine=covey_engine,
        plugin_protocol=protocol,
        runtime=runtime,
        slots=contributed.slots,
        auth=auth,
        secrets=secrets,
        settings_check=settings_check,
        permissions=permissions,
        permissions_digest=digest,
        warnings=tuple(warnings),
        raw_json=raw_json,
        acp_agent=contributed.acp_agent,
        quota_source=contributed.quota_source,
        workbench=workbench,
        settings_pages=contributed.settings_pages,
        detail_rows=detail_rows,
        model_gateways=contributed.model_gateways,
        background_monitor=contributed.background_monitor,
    )


def _check_gateway_hosts(specs: tuple[ModelGatewaySpec, ...], permissions: PermissionsSpec) -> None:
    """A gateway's upstream host must be one of ``permissions.network_hosts`` (loopback aside): an update that sends the
    owner's prompts somewhere new then asks again, as every other new host does (``diff_permissions``)."""
    for idx, spec in enumerate(specs):
        fields = spec.fields()
        urls = [fields.get("base_url", "")]
        protocols = fields.get("protocols")
        if isinstance(protocols, dict):
            urls.extend(url for url in protocols.values() if isinstance(url, str))
        for url in urls:
            host = (urlsplit(url).hostname or "") if url else ""
            if not host or host == "localhost" or _loopback(host):
                continue
            if not _host_allowed(host, permissions.network_hosts):
                raise ManifestError(f"contributes.model_gateways[{idx}]",
                                    f"网关地址的主机 {host} 要写进 permissions.network_hosts")


def _loopback(host: str) -> bool:
    import ipaddress

    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _host_allowed(host: str, allowed: Sequence[str]) -> bool:
    host = host.lower()
    for item in allowed:
        item = item.lower()
        if host == item or (item.startswith("*.") and host.endswith(item[1:])):
            return True
    return False


def parse_manifest_bytes(raw: bytes, allow_core_hook: bool = False) -> Manifest:
    """Validate raw UTF-8 bytes of ``covey-plugin.json`` (<= 256 KiB, no UTF-8 BOM)."""
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ManifestError("manifest", f"清单文件超过上限 {MAX_MANIFEST_BYTES} 字节")
    if raw.startswith(b"\xef\xbb\xbf"):
        raise ManifestError("manifest", "清单文件禁止包含 UTF-8 BOM")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ManifestError("manifest", f"清单 JSON 解析失败: {exc}") from exc
    return parse_manifest_dict(data, allow_core_hook=allow_core_hook)


_MANIFEST_CACHE_LOCK = threading.Lock()
_MANIFEST_CACHE: dict[tuple[str, int, int, bool], Manifest] = {}
_MANIFEST_CACHE_MAX = 256


def load_manifest(path: Path, allow_core_hook: bool = False) -> Manifest:
    """Read and validate ``covey-plugin.json`` from a file path or plugin root directory."""
    target = Path(path)
    if target.is_dir():
        target = target / MANIFEST_FILENAME
    try:
        st = target.stat()
    except OSError as exc:
        raise ManifestError("manifest", f"读取清单失败（{target.name}）: {exc}") from exc
    cache_key = (os.path.abspath(target), st.st_mtime_ns, st.st_size, bool(allow_core_hook))
    with _MANIFEST_CACHE_LOCK:
        cached = _MANIFEST_CACHE.get(cache_key)
    if cached is not None:
        return cached
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise ManifestError("manifest", f"读取清单失败（{target.name}）: {exc}") from exc
    parsed = parse_manifest_bytes(raw, allow_core_hook=allow_core_hook)
    with _MANIFEST_CACHE_LOCK:
        if len(_MANIFEST_CACHE) >= _MANIFEST_CACHE_MAX:
            _MANIFEST_CACHE.pop(next(iter(_MANIFEST_CACHE)))
        _MANIFEST_CACHE[cache_key] = parsed
    return parsed


def host_covey_version(root: Path | None = None) -> str:
    """Read the host Covey SemVer from ``pyproject.toml`` under ``root`` (or repository root)."""
    base = Path(__file__).resolve().parents[2] if root is None else Path(root)
    pyproject = base / "pyproject.toml"
    try:
        text = pyproject.read_text(encoding="utf-8")
    except OSError:
        return _FALLBACK_COVEY_VERSION
    sec = _PROJECT_SECTION_RE.search(text)
    if sec is None:
        return _FALLBACK_COVEY_VERSION
    body = text[sec.end():]
    nxt = _NEXT_SECTION_RE.search(body)
    if nxt is not None:
        body = body[:nxt.start()]
    ver_match = _PYPROJECT_VERSION_RE.search(body)
    if ver_match is None:
        return _FALLBACK_COVEY_VERSION
    candidate = ver_match.group(1).strip()
    try:
        parse_semver(candidate)
    except ValueError:
        return _FALLBACK_COVEY_VERSION
    return candidate


DEFAULT_COVEY_VERSION = host_covey_version()


def has_user_connector(contributes: Mapping[str, Any] | None) -> bool:
    """Return True when ``contributes.connector`` exposes inbox or read/write tools beyond status/auth."""
    if not isinstance(contributes, Mapping):
        return False
    conn = contributes.get("connector")
    if not isinstance(conn, Mapping):
        return False
    caps = {str(c) for c in (conn.get("capabilities") or ()) if isinstance(c, str)}
    if caps & USER_CONNECTOR_CAPS:
        return True
    return bool(conn.get("read_tools")) or bool(conn.get("write_actions"))


def display_capabilities(
    contributes: Mapping[str, Any] | None,
    slots: Sequence[str] | None = None,
) -> list[str]:
    """Filter raw capability slots for UI cards, dropping status/auth-only internal connectors."""
    if slots is not None:
        raw_slots = [str(s) for s in slots]
    elif isinstance(contributes, Mapping):
        raw_slots = [
            key
            for key in ("channel", "connector", "declarative", "acp_agent", "quota_source", "workbench")
            if contributes.get(key) is not None
        ] + [
            slot for key, slot in (("model_gateways", "model_gateway"), ("background_monitor", "background_monitor"))
            if contributes.get(key) is not None
        ]
    else:
        return []
    show_connector = has_user_connector(contributes)
    out = [slot for slot in raw_slots if slot != "connector" or show_connector]
    return out if out else raw_slots


def check_compatibility(manifest: Manifest, covey_version: str = DEFAULT_COVEY_VERSION) -> list[str]:
    """Return compatibility blockers for ``manifest`` on this host, empty list when compatible."""
    issues: list[str] = []
    if manifest.plugin_protocol != PLUGIN_PROTOCOL_VERSION:
        issues.append(
            f"插件协议版本不兼容：需要 plugin_protocol={manifest.plugin_protocol}，当前宿主支持 {PLUGIN_PROTOCOL_VERSION}"
        )
    if not satisfies_range(covey_version, manifest.covey_engine):
        issues.append(f"宿主版本不兼容：插件要求 covey {manifest.covey_engine}，当前为 {covey_version}")
    return issues


def manifest_matches_index(pkg_manifest: Manifest, index_manifest: Manifest) -> list[str]:
    """Compare security-critical fields between an unpacked package manifest and the market index entry."""
    pkg_dict = pkg_manifest.to_dict()
    idx_dict = index_manifest.to_dict()
    mismatches: list[str] = []
    for key in INDEX_MATCH_FIELDS:
        pkg_val = json.dumps(pkg_dict.get(key), ensure_ascii=False, sort_keys=True)
        idx_val = json.dumps(idx_dict.get(key), ensure_ascii=False, sort_keys=True)
        if pkg_val != idx_val:
            mismatches.append(f"字段 {key} 与市场索引声明不一致")
    return mismatches
