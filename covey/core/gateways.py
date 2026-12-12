"""模型网关的配置：一个网关是按协议面描述的 HTTP 模型上游（OpenAI Responses / Anthropic Messages / Gemini GenAI），可以有多个。

来源三处，核心不写任何一家的地址：扩展 manifest 的 ``GATEWAYS``（core/extensions.py）、harnesses.json 顶层的
``gateways``（Bridge 启动时 ``configure``，给自己部署的人配自己的网关）和已启用插件的 ``contributes.model_gateways``
（core/plugin_gateways.py，装上、停用、改配置不用重启）。名字或前缀撞了，前面的优先：harnesses.json 的不能覆盖扩展的，
插件的撞了就跳过并记一行日志，不拦 Bridge 启动。
多供应商 Harness（codex、claude、agy）的模型 id 带网关前缀（``acme/gpt-6-astra``）；dsh 首选网关模型不带前缀。
留空 ``harnesses`` 时按声明的 ``protocols`` 与 ``allow_bridge`` 自动推导兼容的 Harness。
这里只存配置、不联网（联网、协议桥与目录缓存在 backends/gateway/）；只用标准库。
"""
from __future__ import annotations

import importlib
import logging
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path

from covey.core import plugin_gateways
from covey.core.extensions import ExtensionError, manifests
from covey.core.plugin_gateways import PluginLink

LOG = logging.getLogger(__name__)

GATEWAY_HARNESSES = ("codex", "claude", "agy", "dsh")  # 网关能接的 Harness。
LEGACY_GATEWAY_HARNESSES = ("codex", "dsh")  # 早期版本支持的网关 Harness，用于回滚兼容清理。
# 已下线的 Harness（Pi）：旧的扩展 manifest 和 harnesses.json 的 harnesses 里还写着它，照常解析，忽略它。
RETIRED_GATEWAY_HARNESSES = ("pi",)

PROTO_RESPONSES = "openai-responses"
PROTO_MESSAGES = "anthropic-messages"
PROTO_GENAI = "genai"
PROTOCOLS = (PROTO_RESPONSES, PROTO_MESSAGES, PROTO_GENAI)
DEFAULT_PROTOCOLS = (PROTO_RESPONSES, PROTO_MESSAGES)
PROTOCOL_ALIASES = {
    "anthropic": PROTO_MESSAGES,
    "responses": PROTO_RESPONSES,
    "gemini": PROTO_GENAI,
    "gemini-v1beta": PROTO_GENAI,
}
PROTOCOL_MODES = ("field", "default")
AUTH_MODES = ("env", "relay_lazy")
# 网关能声明的推理档位，和协议桥的 VALID_EFFORTS（backends/gateway/bridges.py）同一套。
REASONING_LEVELS = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

NAME = re.compile(r"[a-z][a-z0-9-]{0,30}")
ADAPTER_REF = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")

LEGACY_FIELDS = frozenset({
    "display", "prefix", "base_url", "base_url_env", "key_env", "key_file", "key_file_env",
    "headers", "header_envs", "harnesses", "quota_pattern", "busy_hint", "access",
})
EXTENDED_FIELDS = frozenset({
    "protocols", "models_path", "protocol_mode", "allow_bridge", "auth_mode", "adapter", "normalize_anthropic",
    "reasoning_levels",
})
FIELDS = LEGACY_FIELDS | EXTENDED_FIELDS


def normalize_protocol(raw: str) -> str:
    """Canonicalize a gateway wire protocol name or alias; returns '' for unknown/non-string input."""
    if not isinstance(raw, str):
        return ""
    key = raw.strip().lower()
    if not key:
        return ""
    mapped = PROTOCOL_ALIASES.get(key, key)
    return mapped if mapped in PROTOCOLS else ""


def wire_for_protocols(protocols: tuple[str, ...], harness: str, allow_bridge: bool = True) -> tuple[str, bool]:
    """Return ``(upstream_protocol, needs_bridge)`` for ``harness`` given upstream ``protocols``; ``('', False)`` if unsupported."""
    if harness == "codex":
        return (PROTO_RESPONSES, False) if PROTO_RESPONSES in protocols else ("", False)
    if harness in ("claude", "dsh"):
        if PROTO_MESSAGES in protocols:
            return (PROTO_MESSAGES, False)
        if allow_bridge and PROTO_RESPONSES in protocols:
            return (PROTO_RESPONSES, True)
        return ("", False)
    if harness == "agy":
        if PROTO_GENAI in protocols:
            return (PROTO_GENAI, False)
        if allow_bridge and PROTO_RESPONSES in protocols:
            return (PROTO_RESPONSES, True)
        return ("", False)
    return ("", False)


def derive_harnesses(protocols: tuple[str, ...], allow_bridge: bool = True) -> tuple[str, ...]:
    """Derive compatible Harnesses from declared upstream ``protocols`` and ``allow_bridge``."""
    return tuple(h for h in GATEWAY_HARNESSES if wire_for_protocols(protocols, h, allow_bridge)[0])


@dataclass(frozen=True)
class Gateway:
    name: str  # 状态目录名、Codex 里的 provider 名、模型目录缓存名。
    display: str  # 卡上的名字。
    base_url: str
    key_env: str = ""  # 密钥进子进程用的环境变量名；relay_lazy 且配有 key_file/adapter 时可留空。
    prefix: str = ""  # 多供应商 Harness 上模型 id 的前缀；仅 dsh 用的网关可以留空。
    base_url_env: str = ""  # 设了就覆盖 base_url。
    key_file: str = ""  # 没有环境变量时读的文件；相对路径在 XDG 配置目录下，默认 harness-bridge/<name>-api-key。
    key_file_env: str = ""
    headers: tuple = ()  # ((名, 值), …) 每个请求都带。
    header_envs: tuple = ()  # ((头名, 环境变量), …) 环境变量非空时覆盖头的值。
    harnesses: tuple = GATEWAY_HARNESSES
    quota_pattern: str = ""  # 403 响应里表示“额度用完”的正则（空则没有这种 403）。
    busy_hint: str = ""  # 繁忙失败卡的末句，例如指向用量页面。
    access: str = ""  # 供应商表里“密钥在哪”。
    protocols: tuple = DEFAULT_PROTOCOLS  # 声明暴露的协议面，如 ("openai-responses", "anthropic-messages")。
    protocol_urls: tuple = ()  # ((协议名, 端点 URL), …) 按协议分端点时覆盖 base_url。
    models_path: str = "/v1/models"  # 模型目录路径（"/v1/models"、"/models" 或 "" 不拉取）。
    protocol_mode: str = "field"  # "field" 按行内 protocol 过滤；"default" 缺省行按声明协议全收。
    allow_bridge: bool = True  # 允许核心用内置协议桥把 openai-responses 翻译给 claude/agy/dsh。
    auth_mode: str = "env"  # "env" 传统环境变量直传；"relay_lazy" 本地回环中继惰性读密钥。
    adapter: str = ""  # 可选扩展适配器模块路径（承载冷启动、运行时才知道的地址、非标发现或 ID 还原）。
    normalize_anthropic: bool = False  # 可选标准 Anthropic 请求协议归一（sdk-cli -> cli）。
    # 每个模型都接受的推理档位。有的网关目录不写档位或只写一部分，上游其实都收；声明了就和目录给的合起来列。
    reasoning_levels: tuple = ()
    plugin: PluginLink | None = None  # 插件声明的网关才有（core/plugin_gateways.py）。
    retry_429: bool = True  # False：上游的 429 原样交回，不在本机重试（有的网关明令禁止重试）。

    @property
    def missing_key(self):
        if self.plugin is not None and self.plugin.secret_key:
            return f"{self.display} 个人密钥未配置：到网页「设置 → 插件」打开它的详情页填上"
        relative = self.key_file or f"harness-bridge/{self.name}-api-key"
        shown = relative if relative.startswith(("/", "~")) else "~/.config/" + relative
        if self.key_env:
            return f"{self.display} 个人密钥未配置：写入 {shown}（权限 600）或设置 {self.key_env}"
        return f"{self.display} 个人密钥未配置：写入 {shown}（权限 600）"

    @property
    def has_adapter(self) -> bool:
        """An extension's adapter module or a plugin's adapter command."""
        return bool(self.adapter or (self.plugin is not None and self.plugin.adapter))

    def env_value(self, name: str) -> str:
        """Variable ``name`` for this gateway: the Bridge's environment, else its plugin's configuration under that name."""
        if not name:
            return ""
        value = os.environ.get(name, "").strip()
        if value or self.plugin is None:
            return value
        return dict(self.plugin.env).get(name, "").strip()

    def url(self):
        return (self.env_value(self.base_url_env) or self.base_url).rstrip("/")

    def url_for(self, protocol: str = "") -> str:
        """Base URL for ``protocol``: env override wins, then per-protocol endpoint if declared, else ``base_url``."""
        env_url = self.env_value(self.base_url_env)
        if env_url:
            return env_url.rstrip("/")
        norm = normalize_protocol(protocol) if protocol else ""
        if norm:
            for proto, endpoint in self.protocol_urls:
                if proto == norm and endpoint:
                    return endpoint.rstrip("/")
        return self.base_url.rstrip("/")

    def wire_for(self, harness: str) -> tuple[str, bool]:
        """Return ``(upstream_protocol, needs_bridge)`` for ``harness`` on this gateway."""
        return wire_for_protocols(self.protocols, harness, self.allow_bridge)

    def header_dict(self):
        merged = dict(self.headers)
        for header, variable in self.header_envs:
            merged[header] = self.env_value(variable) or merged.get(header, "")
        return merged

    def key_path(self):
        configured = self.env_value(self.key_file_env)
        if configured:
            return Path(configured).expanduser()
        relative = self.key_file or f"harness-bridge/{self.name}-api-key"
        if relative.startswith(("/", "~")):
            return Path(relative).expanduser()
        config = os.environ.get("XDG_CONFIG_HOME", "").strip()
        return (Path(config).expanduser() if config else Path.home() / ".config") / relative

    def quota_text(self, message):
        return bool(self.quota_pattern and re.search(self.quota_pattern, str(message), re.IGNORECASE))

    def busy_note(self):
        return self.display + BUSY_SUFFIX


def _parse_protocols(raw, bad) -> tuple[tuple[str, ...], tuple[tuple[str, str], ...]]:
    """Parse ``protocols`` (list of names or dict mapping name -> optional endpoint URL)."""
    if raw is None:
        return DEFAULT_PROTOCOLS, ()
    if isinstance(raw, dict):
        if not raw:
            raise bad("protocols must not be empty")
        protos, urls = [], []
        for key, endpoint in raw.items():
            norm = normalize_protocol(key)
            if not norm:
                raise bad(f"unknown protocol {key!r}; expected one of {list(PROTOCOLS)}")
            if norm in protos:
                raise bad(f"duplicate protocol {norm!r}")
            if not isinstance(endpoint, str):
                raise bad(f"protocol {key!r} endpoint must be a string")
            clean_url = endpoint.strip().rstrip("/")
            if clean_url and not clean_url.startswith(("http://", "https://")):
                raise bad(f"protocol {key!r} endpoint must be empty or an http/https URL")
            protos.append(norm)
            if clean_url:
                urls.append((norm, clean_url))
        return tuple(protos), tuple(urls)
    if isinstance(raw, (list, tuple)):
        if not raw:
            raise bad("protocols must not be empty")
        protos = []
        for item in raw:
            norm = normalize_protocol(item)
            if not norm:
                raise bad(f"unknown protocol {item!r}; expected one of {list(PROTOCOLS)}")
            if norm in protos:
                raise bad(f"duplicate protocol {norm!r}")
            protos.append(norm)
        return tuple(protos), ()
    raise bad("protocols must be a non-empty list or object mapping protocol to URL")


def _parse_harnesses(raw, protocols: tuple[str, ...], allow_bridge: bool, strict: bool, name: str, bad) -> tuple[str, ...]:
    """Parse explicit ``harnesses`` or derive them from ``protocols`` when omitted/empty."""
    if raw is None or (isinstance(raw, (list, tuple)) and len(raw) == 0):
        return derive_harnesses(protocols, allow_bridge)
    if not isinstance(raw, (list, tuple)) or any(not isinstance(h, str) for h in raw):
        raise bad(f"harnesses must be a list from {list(GATEWAY_HARNESSES)}")
    if len(set(raw)) != len(raw):
        raise bad("harnesses must not contain duplicates")
    known = GATEWAY_HARNESSES + RETIRED_GATEWAY_HARNESSES
    unknown = [h for h in raw if h not in known]
    if unknown:
        if strict:
            raise bad(f"harnesses must be from {list(GATEWAY_HARNESSES)}")
        LOG.warning("gateway %r: ignoring unknown harness(es) %s (forward compatibility)", name, ", ".join(unknown))
    active = tuple(h for h in raw if h in GATEWAY_HARNESSES)
    for h in active:
        if not wire_for_protocols(protocols, h, allow_bridge)[0]:
            raise bad(f"harness {h!r} is incompatible with protocols {list(protocols)} (allow_bridge={allow_bridge})")
    return active


def parse(name, fields, where, strict=True, plugin=None, retry_429=True):
    """A Gateway from its manifest or harnesses.json entry, checked for shape; ``where`` names it in errors.

    When ``strict`` is False (forward-compatible config loading), unknown extra fields or future Harness names
    are logged and ignored so rolling back from a newer config schema does not break Bridge startup. ``plugin``: the
    PluginLink of a plugin's gateway, whose sealed secret or adapter command counts as where its key comes from.
    """
    def bad(why):
        return ExtensionError(where, f"gateway {name!r}: {why}") if where else ValueError(f"gateway {name!r}: {why}")

    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise bad("the name must be lower-case letters, digits and hyphens")
    if not isinstance(fields, dict):
        raise bad(f"must be a dict with the fields {sorted(FIELDS)}")
    unknown_fields = sorted(set(fields) - FIELDS)
    if unknown_fields:
        if strict:
            raise bad(f"must be a dict with the fields {sorted(FIELDS)}")
        LOG.warning("gateway %r: ignoring unknown field(s) %s (forward compatibility)", name, ", ".join(unknown_fields))

    str_keys = (
        "display", "prefix", "base_url", "base_url_env", "key_env", "key_file",
        "key_file_env", "quota_pattern", "busy_hint", "access", "adapter",
    )
    texts = {k: fields.get(k, "") for k in str_keys}
    if not all(isinstance(v, str) for v in texts.values()):
        raise bad("its string fields must be strings")
    if not texts["base_url"].startswith(("http://", "https://")):
        raise bad("needs base_url (http or https)")

    models_path = fields.get("models_path", "/v1/models")
    if not isinstance(models_path, str) or (models_path and not models_path.startswith("/")):
        raise bad("models_path must be empty or start with '/'")

    protocol_mode = fields.get("protocol_mode", "field")
    if not isinstance(protocol_mode, str) or protocol_mode not in PROTOCOL_MODES:
        raise bad(f"protocol_mode must be one of {list(PROTOCOL_MODES)}")

    allow_bridge = fields.get("allow_bridge", True)
    if not isinstance(allow_bridge, bool):
        raise bad("allow_bridge must be a boolean")

    normalize_anthropic = fields.get("normalize_anthropic", False)
    if not isinstance(normalize_anthropic, bool):
        raise bad("normalize_anthropic must be a boolean")

    reasoning_levels = fields.get("reasoning_levels", [])
    if not isinstance(reasoning_levels, list) or not all(level in REASONING_LEVELS for level in reasoning_levels):
        raise bad(f"reasoning_levels must be a list of {list(REASONING_LEVELS)}")

    lazy_sources = texts["key_file"] or texts["key_file_env"] or texts["adapter"] or (
        plugin is not None and (plugin.secret_key or plugin.adapter))
    default_auth = "env" if texts["key_env"] or not lazy_sources else "relay_lazy"
    auth_mode = fields.get("auth_mode", default_auth)
    if not isinstance(auth_mode, str) or auth_mode not in AUTH_MODES:
        raise bad(f"auth_mode must be one of {list(AUTH_MODES)}")

    if auth_mode == "env" and not texts["key_env"]:
        raise bad("needs base_url (http or https) and key_env")
    if auth_mode == "relay_lazy" and not (texts["key_env"] or lazy_sources):
        raise bad("relay_lazy auth_mode needs key_env, key_file, key_file_env, secret_key or adapter")

    if texts["adapter"] and not ADAPTER_REF.fullmatch(texts["adapter"]):
        raise bad("adapter must be a dotted Python module path")

    protocols, protocol_urls = _parse_protocols(fields.get("protocols"), bad)

    pairs = {}
    for key in ("headers", "header_envs"):
        value = fields.get(key, {})
        if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
            raise bad(f"{key} must map strings to strings")
        pairs[key] = tuple(value.items())

    harnesses = _parse_harnesses(fields.get("harnesses"), protocols, allow_bridge, strict, name, bad)
    if any(h != "dsh" for h in harnesses) and not texts["prefix"]:
        raise bad("a gateway for codex/claude/agy needs a model prefix such as 'name/'")
    if texts["quota_pattern"]:
        try:
            re.compile(texts["quota_pattern"])
        except re.error:
            raise bad("quota_pattern is not a regular expression") from None

    display = texts.pop("display") or name
    return Gateway(
        name=name,
        display=display,
        harnesses=harnesses,
        headers=pairs["headers"],
        header_envs=pairs["header_envs"],
        protocols=protocols,
        protocol_urls=protocol_urls,
        models_path=models_path,
        protocol_mode=protocol_mode,
        allow_bridge=allow_bridge,
        auth_mode=auth_mode,
        normalize_anthropic=normalize_anthropic,
        reasoning_levels=tuple(level for level in REASONING_LEVELS if level in reasoning_levels),
        plugin=plugin,
        retry_429=retry_429,
        **texts,
    )


def rollback_safe_config(rows: dict) -> tuple[dict, list[str]]:
    """Strip extended fields and clamp harnesses to legacy ``('codex', 'dsh')`` for safe downgrade to pre-unified releases.

    Returns ``(legacy_rows, notes)`` describing any removed extended fields or clamped entries so callers can review
    changes before rolling back ``harnesses.json``.
    """
    if not isinstance(rows, dict):
        raise ValueError("gateways config must be an object")
    safe: dict = {}
    notes: list[str] = []
    for name, fields in rows.items():
        if not isinstance(fields, dict):
            continue
        cleaned = {k: v for k, v in fields.items() if k in LEGACY_FIELDS}
        dropped = sorted(set(fields) - LEGACY_FIELDS)
        if dropped:
            notes.append(f"{name}: removed extended fields {', '.join(dropped)}")
        raw_h = cleaned.get("harnesses")
        if isinstance(raw_h, list):
            kept = [h for h in raw_h if h in LEGACY_GATEWAY_HARNESSES]
            if kept != raw_h:
                notes.append(f"{name}: clamped harnesses {raw_h} -> {kept}")
            if not kept:
                notes.append(f"{name}: omitted because no legacy harness remains")
                continue
            cleaned["harnesses"] = kept
        if not cleaned.get("key_env"):
            notes.append(f"{name}: omitted because legacy release requires key_env")
            continue
        safe[name] = cleaned
    return safe, notes


_configured: dict = {}  # harnesses.json 的 gateways，Bridge 启动时 configure。


def configure(rows, strict=False) -> None:
    """Take harnesses.json's ``gateways`` (name -> fields; None for none); a bad entry raises ValueError.

    Defaults to ``strict=False`` so unknown fields from newer releases are logged and skipped instead of crashing
    startup after a rollback.
    """
    if rows is None:
        rows = {}
    if not isinstance(rows, dict):
        raise ValueError("harnesses.json gateways must be an object")
    found = {name: parse(name, fields, "", strict=strict) for name, fields in rows.items()}
    _configured.clear()
    _configured.update(found)
    forget()


def _merge(found):
    """name -> Gateway: the extensions' first, then the configured; a repeated name, or a prefix a Harness
    already has, raises (ExtensionError for an extension's)."""
    gateways, owners = {}, {}
    for source, items in found:
        for name, gateway in items:
            where = ExtensionError if source else ValueError
            clash = None
            if name in gateways:
                clash = f"gateway name {name!r} is already defined by {owners[name]}"
            for other in gateways.values():
                if (gateway.prefix and gateway.prefix == other.prefix
                        and (set(gateway.harnesses) & set(other.harnesses)) - {"dsh"}):
                    clash = f"gateway prefix {gateway.prefix!r} is already used by {other.name!r}"
            if clash:
                raise where(source, clash) if source else where(clash)
            gateways[name] = gateway
            owners[name] = source or "harnesses.json"
    return gateways


_cached: list = []  # [(the plugins' gateways it was built with, every gateway)].


def forget() -> None:
    """Drop the merged list (``configure`` and the tests that change the enabled extensions)."""
    _cached.clear()


def all_gateways() -> tuple:
    """Every gateway, in order: the enabled extensions', then harnesses.json's, then the enabled plugins'. Built again
    when the plugins' change (core/plugin_gateways.py keeps theirs until a plugin file changes: the same tuple till then)."""
    contributed = plugin_gateways.contributed()
    if not _cached or _cached[0][0] is not contributed:
        _cached[:] = [(contributed, _load(_parsed(contributed)))]
    return _cached[0][1]


def _parsed(contributed) -> tuple:
    """The plugins' gateway entries as Gateways; one that does not parse is left out and logged (its plugin's fault, not
    the Bridge's)."""
    found = []
    for entry in contributed:
        try:
            found.append(parse(entry.name, entry.fields(), "", strict=False, plugin=entry.link, retry_429=entry.retry_429))
        except ValueError as exc:
            LOG.warning("gateway %r of plugin %s left out: %s", entry.name, entry.link.plugin_id, exc)
    return tuple(found)


def manifest_problems(manifest) -> list:
    """What would keep a plugin manifest's gateways (``contributes.model_gateways``) out of the table, checked as the
    table will parse them: one line each, [] when none. Asked when a plugin is installed or validated."""
    problems = []
    for spec in manifest.model_gateways:
        if spec.mode != "gateway":
            continue
        link = PluginLink(plugin_id=manifest.id, secret_key=spec.secret_key, adapter=("adapter",) if spec.adapter else ())
        try:
            parse(spec.id, spec.fields(), "", strict=True, plugin=link, retry_429=spec.retry_429)
        except ValueError as exc:
            problems.append(f"模型网关 {spec.id} 的声明不对：{exc}")
    return problems


def _load(contributed=()) -> tuple:
    found = [(extension.package, [(n, parse(n, f, extension.package, strict=False)) for n, f in extension.gateways.items()])
             for extension in manifests()]
    found.append(("", list(_configured.items())))
    merged = _merge(found)
    for gateway in contributed:
        # A plugin never stops the Bridge: one whose name or prefix another source already has is left out, said once.
        clash = gateway.name in merged or any(
            gateway.prefix and gateway.prefix == other.prefix and (set(gateway.harnesses) & set(other.harnesses)) - {"dsh"}
            for other in merged.values())
        if clash:
            LOG.warning("gateway %r of plugin %s left out: its name or prefix is already taken", gateway.name,
                        gateway.plugin.plugin_id if gateway.plugin else "?")
            continue
        merged[gateway.name] = gateway
    return tuple(merged.values())


def named(name):
    return next((g for g in all_gateways() if g.name == name), None)


def for_harness(harness) -> tuple:
    return tuple(g for g in all_gateways() if harness in g.harnesses)


def for_model(harness, model, among=None):
    """The gateway ``model`` of ``harness`` belongs to by its prefix (codex/claude/agy), else None. dsh's ids carry no
    prefix: ``for_harness("dsh")`` is its gateway list. ``among``: ``for_harness(harness)`` as a caller asking for a whole
    catalog looked it up once (each lookup asks the plugin cache, core/plugin_gateways.py)."""
    if harness == "dsh":
        return None
    return next((g for g in (for_harness(harness) if among is None else among)
                 if g.prefix and str(model or "").startswith(g.prefix)), None)


def dsh_gateway():
    """The gateway dsh runs on: the first one that declares it; None means dsh is not available."""
    return next(iter(for_harness("dsh")), None)


def quota_text(message) -> bool:
    """A 403's message that is a spent quota of any gateway (not a refused identity)."""
    return any(g.quota_text(message) for g in all_gateways())


@dataclass(frozen=True)
class QuotaShare:
    """harnesses.json 顶层 ``gateway_quotas`` 里一个网关的一项（core/quota_hold.py 读）。"""
    shared: tuple = ()  # 别的线路的模型前缀，和这个网关用同一份额度（同一把密钥）：额度用完时一起拦。
    # 额度用完时卡上建议换到的：以 / 结尾的是模型前缀（名字从模型目录读），"" 是 Harness 账号自带的模型（不带
    # 前缀），其余原样列出（例如另一个 Harness "Claude"）。
    instead: tuple = ()


_quotas: dict = {}  # 网关名 -> QuotaShare，Bridge 和任务进程启动时 configure_quotas。


def configure_quotas(rows) -> None:
    """Take harnesses.json's ``gateway_quotas`` (gateway name -> {shared, instead}; None for none); a bad entry raises
    ValueError. A name no gateway has is kept: the gateway may come from an extension enabled later."""
    if rows is None:
        rows = {}
    if not isinstance(rows, dict):
        raise ValueError("harnesses.json gateway_quotas must be an object")
    found = {}
    for name, fields in rows.items():
        if not isinstance(fields, dict) or set(fields) - {"shared", "instead"}:
            raise ValueError(f"gateway_quotas {name!r}: must be an object with the fields shared, instead")
        lists = {key: fields.get(key, []) for key in ("shared", "instead")}
        if not all(isinstance(value, list) and all(isinstance(item, str) for item in value) for value in lists.values()):
            raise ValueError(f"gateway_quotas {name!r}: shared and instead are lists of strings")
        if not all(item.endswith("/") for item in lists["shared"]):
            raise ValueError(f"gateway_quotas {name!r}: shared lists model prefixes such as 'name/'")
        found[name] = QuotaShare(tuple(lists["shared"]), tuple(lists["instead"]))
    _quotas.clear()
    _quotas.update(found)


def quota_share(name) -> QuotaShare:
    return _quotas.get(name) or QuotaShare()


def quota_gateway(harness, model):
    """The gateway whose spent quota a turn of ``harness`` on ``model`` draws on, or None: any gateway Harness's model
    (by prefix) or a route sharing its quota (``gateway_quotas`` shared), or a dsh turn's gateway."""
    if harness == "dsh":
        return dsh_gateway()
    if harness not in GATEWAY_HARNESSES:
        return None
    found = for_model(harness, model)
    if found is not None:
        return found
    model_str = str(model or "")
    return next((g for g in for_harness(harness) if any(model_str.startswith(p) for p in quota_share(g.name).shared)), None)


BUSY_SUFFIX = " 繁忙记录"  # 网关繁忙记录的标题 "<显示名> 繁忙记录"（Gateway.busy_note）；旧记录里的标题照此认。


def is_busy_note(title) -> bool:
    return isinstance(title, str) and title.endswith(BUSY_SUFFIX)


def adapter_module(gateway):
    """The hooks of ``gateway``'s adapter: an extension's module (``gateway.adapter``, imported), a plugin's adapter
    command (core/plugin_gateways.py ``command_adapter``: the same hooks, each one run of the command), else None;
    raises ValueError on import failure."""
    if gateway.plugin is not None and gateway.plugin.adapter:
        return plugin_gateways.command_adapter(gateway, api_key)
    if not gateway.adapter:
        return None
    try:
        return importlib.import_module(gateway.adapter)
    except Exception as exc:
        raise ValueError(f"{gateway.display} 适配器模块无法加载（{gateway.adapter}: {type(exc).__name__}）") from exc


def upstream_url(gateway, protocol: str = "", env=None) -> str:
    """Where ``gateway`` serves ``protocol`` right now.

    A deployment's ``base_url_env`` override wins. Otherwise an adapter may define ``base_url(gateway, env, protocol)``
    for an address the manifest cannot name, only known at run time (say a route id that differs per machine); it gets
    the canonical protocol name and returns '' to keep the declared address. Last come ``protocol_urls`` and
    ``base_url`` (``Gateway.url_for``). The hook's errors (ValueError for "not set up") reach the caller as they are.
    """
    override = gateway.env_value(gateway.base_url_env)
    hook = None if override else getattr(adapter_module(gateway), "base_url", None)
    if callable(hook):
        url = hook(gateway, env, normalize_protocol(protocol))
        if not isinstance(url, str):
            raise ValueError(f"{gateway.display} 适配器给出的地址无效")
        if url.strip():
            return url.strip().rstrip("/")
    return gateway.url_for(protocol)


def api_key(gateway, environ=None):
    """The SK from the gateway's key variable, else its plugin's sealed secret, else its owner-only key file; "" when
    none of them has one."""
    value = (os.environ if environ is None else environ).get(gateway.key_env, "").strip() if gateway.key_env else ""
    if value:
        return value
    if gateway.plugin is not None and gateway.plugin.secret_key:
        value = plugin_gateways.plugin_secret(gateway)
        if value:
            return value
    path = gateway.key_path()
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return ""
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError(f"{gateway.display} 密钥文件必须是本人所有、权限 600 的普通文件：{path}")
        return handle.read(4096).decode("utf-8", "replace").strip()


def ready(gateway, environ=None) -> bool:
    """Whether ``gateway`` has usable credentials (or an adapter that reports ready) without probing upstream."""
    if gateway.has_adapter:
        try:
            mod = adapter_module(gateway)
        except ValueError as exc:
            LOG.warning("gateway %r adapter unavailable during readiness check: %s", gateway.name, exc)
            return False
        check = getattr(mod, "is_ready", None)
        if callable(check):
            try:
                return bool(check(gateway, environ))
            except Exception as exc:
                LOG.warning("gateway %r adapter is_ready failed: %s", gateway.name, exc)
                return False
        loader = getattr(mod, "token_loader", None)
        if callable(loader):
            try:
                return bool(str(loader(gateway, environ)() or "").strip())
            except Exception as exc:
                LOG.warning("gateway %r adapter token_loader failed: %s", gateway.name, exc)
                return False
    try:
        return bool(api_key(gateway, environ))
    except ValueError:
        return False
