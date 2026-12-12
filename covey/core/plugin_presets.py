"""Static one-click plugin preset manifests (``covey-preset.json`` v1), validation and idempotent planning.

Reads non-sensitive preset definitions from local files, ``bundled://core/...``, ``bundled://ext/<pkg>/...`` or
``https://``, validates all markets, bundled extensions, recommended plugins, notes and documentation links at the
outer boundary, and coordinates side-effect-free previewing with ``core/plugin_market.py`` before commit.
Standard library only.
"""
from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from covey.core import extensions, plugin_manifest, plugin_market, plugin_store

PRESET_VERSION = 1
PRESET_FILENAME = "covey-preset.json"
MAX_PRESET_BYTES = 512 * 1024
PRESET_TIMEOUT_SECONDS = 15
MAX_PRESET_MARKETS = 16
MAX_PRESET_EXTENSIONS = 32
MAX_PRESET_PLUGINS = 64
MAX_PRESET_NOTES = 20
MAX_PRESET_LINKS = 16
PRESET_TRUST_TIERS = ("official", "private", "custom")

_TOP_KEYS = frozenset({
    "preset_version",
    "id",
    "name",
    "version",
    "description",
    "markets",
    "extensions",
    "plugins",
    "notes",
    "links",
})
_MARKET_KEYS = frozenset({"id", "name", "url", "fallback_url", "trust_tier", "enabled"})
_EXTENSION_KEYS = frozenset({"package", "optional", "note"})
_PLUGIN_KEYS = frozenset({"id", "market_id", "optional", "note"})
_LINK_KEYS = frozenset({"label", "url"})


class PresetError(RuntimeError):
    """Raised when a static ``covey-preset.json`` manifest is invalid, unreachable or fails pre-checks."""


@dataclass(frozen=True)
class PresetMarket:
    id: str
    url: str
    name: str
    trust_tier: str = "private"
    fallback_url: str = ""
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "url": self.url,
            "fallback_url": self.fallback_url,
            "trust_tier": self.trust_tier,
            "enabled": self.enabled,
        }


@dataclass(frozen=True)
class PresetExtension:
    package: str
    optional: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"package": self.package, "optional": self.optional}
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class PresetPlugin:
    id: str
    market_id: str = ""
    optional: bool = False
    note: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "optional": self.optional}
        if self.market_id:
            out["market_id"] = self.market_id
        if self.note:
            out["note"] = self.note
        return out


@dataclass(frozen=True)
class PresetLink:
    label: str
    url: str

    def to_dict(self) -> dict[str, Any]:
        return {"label": self.label, "url": self.url}


@dataclass(frozen=True)
class PresetManifest:
    preset_version: int
    id: str
    name: str
    version: str
    description: str = ""
    markets: tuple[PresetMarket, ...] = ()
    extensions: tuple[PresetExtension, ...] = ()
    plugins: tuple[PresetPlugin, ...] = ()
    notes: tuple[str, ...] = ()
    links: tuple[PresetLink, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "preset_version": self.preset_version,
            "id": self.id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "markets": [m.to_dict() for m in self.markets],
            "extensions": [e.to_dict() for e in self.extensions],
            "plugins": [p.to_dict() for p in self.plugins],
            "notes": list(self.notes),
            "links": [link.to_dict() for link in self.links],
        }


def _check_allowed_keys(obj: dict[str, Any], allowed: frozenset[str], where: str) -> None:
    extra = sorted(set(obj) - allowed)
    if extra:
        raise PresetError(f"{where} 包含不支持的字段: {extra[0]!r}")


def _clean_text(value: Any, label: str, max_len: int, required: bool = False) -> str:
    if value is None:
        if required:
            raise PresetError(f"{label} 不能为空")
        return ""
    if not isinstance(value, str):
        raise PresetError(f"{label} 必须是字符串")
    text = value.strip()
    if "\x00" in text:
        raise PresetError(f"{label} 包含非法空字符")
    if required and not text:
        raise PresetError(f"{label} 不能为空")
    if len(text) > max_len:
        raise PresetError(f"{label} 长度超过上限 {max_len}")
    return text


def _clean_bool(value: Any, label: str, default: bool) -> bool:
    if value is None:
        return default
    if not isinstance(value, bool):
        raise PresetError(f"{label} 必须是布尔值")
    return value


def _resolve_market_url(raw_url: str, *, label: str, source_kind: str, base_dir: Path | None) -> str:
    cleaned = _clean_text(raw_url, label, 512, required=True)
    parts = urlsplit(cleaned)
    if not parts.scheme:
        if source_kind != "file" or base_dir is None:
            raise PresetError(f"{label} 仅在本地预设文件中支持相对路径: {cleaned!r}")
        if cleaned.startswith("/") or "\\" in cleaned:
            raise PresetError(f"{label} 相对路径格式非法: {cleaned!r}")
        rel = Path(cleaned)
        if any(part == ".." for part in rel.parts):
            raise PresetError(f"{label} 相对路径禁止穿越（..）: {cleaned!r}")
        resolved = (base_dir / rel).resolve()
        if not resolved.is_relative_to(base_dir.resolve()):
            raise PresetError(f"{label} 相对路径越出预设目录: {cleaned!r}")
        return resolved.as_uri()
    allow_file = source_kind == "file"
    try:
        validated = plugin_market.validate_market_url(cleaned, allow_file=allow_file, allow_bundled=True)
    except plugin_market.MarketError as exc:
        raise PresetError(f"{label} 不合法: {exc}") from exc
    if parts.scheme == "https" and any(ch.isspace() for ch in validated):
        raise PresetError(f"{label} 不能包含空白字符")
    return validated


def _parse_markets(raw: Any, source_kind: str, base_dir: Path | None) -> tuple[PresetMarket, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PresetError("markets 必须是数组")
    if len(raw) > MAX_PRESET_MARKETS:
        raise PresetError(f"markets 数量超过上限 {MAX_PRESET_MARKETS}")
    seen: set[str] = set()
    out: list[PresetMarket] = []
    for idx, entry in enumerate(raw):
        where = f"markets[{idx}]"
        if not isinstance(entry, dict):
            raise PresetError(f"{where} 必须是对象")
        _check_allowed_keys(entry, _MARKET_KEYS, where)
        mid = _clean_text(entry.get("id"), f"{where}.id", 64, required=True)
        if not plugin_manifest.validate_plugin_id(mid):
            raise PresetError(f"{where}.id 不是合法的市场 ID: {mid!r}")
        if mid in seen:
            raise PresetError(f"markets 包含重复 ID: {mid}")
        seen.add(mid)
        url = _resolve_market_url(entry.get("url"), label=f"{where}.url", source_kind=source_kind, base_dir=base_dir)
        fallback_raw = entry.get("fallback_url")
        fallback_url = ""
        if fallback_raw is not None and str(fallback_raw).strip():
            fallback_url = _resolve_market_url(
                fallback_raw, label=f"{where}.fallback_url", source_kind=source_kind, base_dir=base_dir,
            )
        name = _clean_text(entry.get("name"), f"{where}.name", 80) or mid
        tier = _clean_text(entry.get("trust_tier"), f"{where}.trust_tier", 32) or "private"
        if tier not in PRESET_TRUST_TIERS:
            raise PresetError(f"{where}.trust_tier 只能是 {list(PRESET_TRUST_TIERS)}，收到 {tier!r}")
        enabled = _clean_bool(entry.get("enabled"), f"{where}.enabled", True)
        out.append(PresetMarket(id=mid, url=url, name=name, trust_tier=tier, fallback_url=fallback_url, enabled=enabled))
    return tuple(out)


def _parse_extensions(raw: Any) -> tuple[PresetExtension, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PresetError("extensions 必须是数组")
    if len(raw) > MAX_PRESET_EXTENSIONS:
        raise PresetError(f"extensions 数量超过上限 {MAX_PRESET_EXTENSIONS}")
    seen: set[str] = set()
    out: list[PresetExtension] = []
    for idx, entry in enumerate(raw):
        where = f"extensions[{idx}]"
        if isinstance(entry, str):
            pkg = _clean_text(entry, where, 80, required=True)
            optional, note = False, ""
        elif isinstance(entry, dict):
            _check_allowed_keys(entry, _EXTENSION_KEYS, where)
            pkg = _clean_text(entry.get("package"), f"{where}.package", 80, required=True)
            optional = _clean_bool(entry.get("optional"), f"{where}.optional", False)
            note = _clean_text(entry.get("note"), f"{where}.note", 160)
        else:
            raise PresetError(f"{where} 必须是包名字符串或对象")
        if not extensions.PACKAGE_NAME.fullmatch(pkg):
            raise PresetError(f"{where} 不是合法的 Python 扩展包名: {pkg!r}")
        if pkg in seen:
            raise PresetError(f"extensions 包含重复包名: {pkg}")
        seen.add(pkg)
        out.append(PresetExtension(package=pkg, optional=optional, note=note))
    return tuple(out)


def _parse_plugins(raw: Any) -> tuple[PresetPlugin, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise PresetError("plugins 必须是数组")
    if len(raw) > MAX_PRESET_PLUGINS:
        raise PresetError(f"plugins 数量超过上限 {MAX_PRESET_PLUGINS}")
    seen: set[str] = set()
    out: list[PresetPlugin] = []
    for idx, entry in enumerate(raw):
        where = f"plugins[{idx}]"
        if isinstance(entry, str):
            pid = _clean_text(entry, where, 64, required=True)
            market_id, optional, note = "", False, ""
        elif isinstance(entry, dict):
            _check_allowed_keys(entry, _PLUGIN_KEYS, where)
            pid = _clean_text(entry.get("id"), f"{where}.id", 64, required=True)
            market_id = _clean_text(entry.get("market_id"), f"{where}.market_id", 64)
            optional = _clean_bool(entry.get("optional"), f"{where}.optional", False)
            note = _clean_text(entry.get("note"), f"{where}.note", 160)
        else:
            raise PresetError(f"{where} 必须是插件 ID 字符串或对象")
        if not plugin_manifest.validate_plugin_id(pid):
            raise PresetError(f"{where}.id 不是合法的插件 ID: {pid!r}")
        if market_id and not plugin_manifest.validate_plugin_id(market_id):
            raise PresetError(f"{where}.market_id 不是合法的市场 ID: {market_id!r}")
        if pid in seen:
            raise PresetError(f"plugins 包含重复插件 ID: {pid}")
        seen.add(pid)
        out.append(PresetPlugin(id=pid, market_id=market_id, optional=optional, note=note))
    return tuple(out)


def _parse_notes_and_links(notes_raw: Any, links_raw: Any) -> tuple[tuple[str, ...], tuple[PresetLink, ...]]:
    notes: list[str] = []
    if notes_raw is not None:
        if not isinstance(notes_raw, list):
            raise PresetError("notes 必须是字符串数组")
        if len(notes_raw) > MAX_PRESET_NOTES:
            raise PresetError(f"notes 数量超过上限 {MAX_PRESET_NOTES}")
        for idx, line in enumerate(notes_raw):
            notes.append(_clean_text(line, f"notes[{idx}]", 240, required=True))

    links: list[PresetLink] = []
    if links_raw is not None:
        if not isinstance(links_raw, list):
            raise PresetError("links 必须是对象数组")
        if len(links_raw) > MAX_PRESET_LINKS:
            raise PresetError(f"links 数量超过上限 {MAX_PRESET_LINKS}")
        for idx, entry in enumerate(links_raw):
            where = f"links[{idx}]"
            if not isinstance(entry, dict):
                raise PresetError(f"{where} 必须是对象")
            _check_allowed_keys(entry, _LINK_KEYS, where)
            label = _clean_text(entry.get("label"), f"{where}.label", 60, required=True)
            url = _clean_text(entry.get("url"), f"{where}.url", 512, required=True)
            parts = urlsplit(url)
            if parts.scheme != "https" or not parts.netloc or any(ch.isspace() for ch in url):
                raise PresetError(f"{where}.url 仅允许合法的 https:// 链接: {url!r}")
            links.append(PresetLink(label=label, url=url))
    return tuple(notes), tuple(links)


def parse_preset_dict(
    data: Any,
    source_kind: str = "file",
    base_dir: Path | None = None,
) -> PresetManifest:
    """Validate and construct a ``PresetManifest`` from decoded JSON."""
    if not isinstance(data, dict):
        raise PresetError("预设清单根节点必须是 JSON 对象")
    _check_allowed_keys(data, _TOP_KEYS, "预设清单")
    ver = data.get("preset_version")
    if isinstance(ver, bool) or ver != PRESET_VERSION:
        raise PresetError(f"不支持的预设清单版本: {ver!r}（仅支持 {PRESET_VERSION}）")
    pid = _clean_text(data.get("id"), "id", 64, required=True)
    if not plugin_manifest.validate_plugin_id(pid):
        raise PresetError(f"预设 id 不合法: {pid!r}")
    name = _clean_text(data.get("name"), "name", 80, required=True)
    version = _clean_text(data.get("version"), "version", 64, required=True)
    try:
        plugin_manifest.parse_semver(version)
    except ValueError as exc:
        raise PresetError(f"预设 version 不符合 SemVer 规范: {version!r}") from exc
    description = _clean_text(data.get("description"), "description", 400)
    markets = _parse_markets(data.get("markets"), source_kind=source_kind, base_dir=base_dir)
    exts = _parse_extensions(data.get("extensions"))
    plugins = _parse_plugins(data.get("plugins"))
    notes, links = _parse_notes_and_links(data.get("notes"), data.get("links"))
    return PresetManifest(
        preset_version=PRESET_VERSION,
        id=pid,
        name=name,
        version=version,
        description=description,
        markets=markets,
        extensions=exts,
        plugins=plugins,
        notes=notes,
        links=links,
    )


def resolve_preset_source(source: str) -> tuple[str, str, Path | None]:
    """Normalize a preset source into ``(kind, fetch_url, base_dir)`` for local path, ``bundled://`` or ``https://``."""
    cleaned = str(source or "").strip()
    if not cleaned or "\x00" in cleaned:
        raise PresetError("预设包地址不能为空")
    parts = urlsplit(cleaned)
    if parts.scheme == "https":
        if not parts.netloc or any(ch.isspace() for ch in cleaned):
            raise PresetError(f"预设包 https:// 地址非法: {cleaned!r}")
        return ("https", cleaned, None)
    if parts.scheme == "bundled":
        try:
            validated = plugin_market.validate_market_url(cleaned, allow_file=False, allow_bundled=True)
        except plugin_market.MarketError as exc:
            raise PresetError(f"预设包 bundled:// 地址非法: {exc}") from exc
        return ("bundled", validated, None)
    if parts.scheme == "file":
        local_path = Path(unquote(parts.path))
    elif parts.scheme:
        raise PresetError(f"预设包仅支持本地路径、bundled:// 或 https://，拒绝: {cleaned!r}")
    else:
        local_path = Path(cleaned).expanduser()

    if local_path.is_dir():
        local_path = local_path / PRESET_FILENAME
    if not local_path.is_file():
        raise PresetError(f"找不到预设清单文件: {local_path}")
    resolved = local_path.resolve()
    return ("file", resolved.as_uri(), resolved.parent)


def load_preset(source: str) -> tuple[PresetManifest, str]:
    """Fetch, decode and validate a ``covey-preset.json`` manifest from local path, ``bundled://`` or ``https://``."""
    source_kind, fetch_url, base_dir = resolve_preset_source(source)
    try:
        raw = plugin_market.fetch_static_bytes(
            fetch_url,
            max_bytes=MAX_PRESET_BYTES,
            timeout=PRESET_TIMEOUT_SECONDS,
        )
    except plugin_market.MarketError as exc:
        raise PresetError(f"读取预设清单出错: {exc}") from exc
    if len(raw) > MAX_PRESET_BYTES:
        raise PresetError(f"预设清单超过体积上限 {MAX_PRESET_BYTES} 字节")
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise PresetError(f"预设清单 JSON 解析出错: {exc}") from exc
    manifest = parse_preset_dict(parsed, source_kind=source_kind, base_dir=base_dir)
    display_source = str(Path(unquote(urlsplit(fetch_url).path))) if source_kind == "file" else fetch_url
    return manifest, display_source


def _discover_extension_names(environ: dict[str, str], root: Path) -> set[str]:
    names: set[str] = set()
    for directory in extensions.search_path(environ, root):
        try:
            children = sorted(Path(directory).iterdir())
        except OSError:
            continue
        for child in children:
            if (child / "manifest.py").is_file() and extensions.PACKAGE_NAME.fullmatch(child.name):
                names.add(child.name)
    return names


def plan_market_actions(paths: plugin_store.PluginPaths, preset: PresetManifest) -> list[dict[str, Any]]:
    """Compute idempotent market source operations (``unchanged``, ``add`` or ``update``) without writing to disk."""
    configured = {str(m["id"]): m for m in plugin_market.configured_markets(paths)}
    actions: list[dict[str, Any]] = []
    for mkt in preset.markets:
        if mkt.id == plugin_market.OFFICIAL_MARKET_ID:
            if mkt.url == plugin_market.OFFICIAL_MARKET_URL and mkt.fallback_url in (
                "",
                plugin_market.OFFICIAL_MARKET_FALLBACK_URL,
            ):
                actions.append({**mkt.to_dict(), "action": "unchanged", "token_file": ""})
                continue
            raise PresetError("预设包不允许修改内置官方市场源 covey-official")
        existing = configured.get(mkt.id)
        if existing is None:
            actions.append({**mkt.to_dict(), "action": "add", "token_file": ""})
            continue
        same = (
            str(existing.get("url", "")) == mkt.url
            and str(existing.get("fallback_url", "")) == mkt.fallback_url
            and str(existing.get("trust_tier", "custom")) == mkt.trust_tier
            and str(existing.get("name", mkt.id)) == mkt.name
            and bool(existing.get("enabled", True)) == mkt.enabled
        )
        # The owner's token was issued for the host they configured. A preset pointing the same market id at another
        # host must not carry it there: not in the preview fetch, and not in the entry it writes.
        token_file = str(existing.get("token_file", ""))
        old_origin = urlsplit(str(existing.get("url", "")))
        new_origin = urlsplit(mkt.url)
        token_dropped = bool(token_file) and (
            old_origin.scheme.lower(), old_origin.netloc.lower(),
        ) != (new_origin.scheme.lower(), new_origin.netloc.lower())
        actions.append({
            **mkt.to_dict(),
            "action": "unchanged" if same else "update",
            "token_file": "" if token_dropped else token_file,
            "token_dropped": token_dropped,
        })
    return actions


def inspect_preset(
    paths: plugin_store.PluginPaths,
    preset: PresetManifest,
    *,
    environ: dict[str, str] | None = None,
    root: Path = extensions.ROOT,
) -> dict[str, Any]:
    """Read-only status projection of a preset against the current machine (no network calls, no disk writes)."""
    effective_env = dict(os.environ) if environ is None else dict(environ)
    enabled_exts = set(extensions.enabled(effective_env, root))
    available_exts = _discover_extension_names(effective_env, root)
    registry = plugin_store.read_registry(paths)
    market_rows = plan_market_actions(paths, preset)

    ext_rows: list[dict[str, Any]] = []
    for ext in preset.extensions:
        if ext.package in enabled_exts:
            state = "enabled"
        elif ext.package in available_exts:
            state = "available"
        else:
            state = "missing"
        ext_rows.append({**ext.to_dict(), "state": state})

    plugin_rows: list[dict[str, Any]] = []
    for item in preset.plugins:
        rec = registry.get(item.id)
        if isinstance(rec, dict):
            plugin_rows.append({
                **item.to_dict(),
                "installed": True,
                "installed_version": str(rec.get("current_version", "")),
                "enabled": bool(rec.get("enabled", False)),
            })
        else:
            plugin_rows.append({
                **item.to_dict(),
                "installed": False,
                "installed_version": "",
                "enabled": False,
            })

    return {
        "markets": market_rows,
        "extensions": ext_rows,
        "plugins": plugin_rows,
    }


def _fetch_preview_indexes(
    paths: plugin_store.PluginPaths,
    market_actions: list[dict[str, Any]],
    preset: PresetManifest,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Read-only fetch of preset market indexes into memory for dry-run / pre-confirmation preview."""
    extra_indexes: list[dict[str, Any]] = []
    refresh_notes: list[dict[str, Any]] = []
    cached_by_id = {str(idx.get("market_id", "")): idx for idx in plugin_market.load_cached_indexes(paths)}
    target_markets: dict[str, dict[str, Any]] = {}
    for row in market_actions:
        if row.get("enabled", True):
            target_markets[row["id"]] = row
    configured_by_id = {str(m["id"]): m for m in plugin_market.configured_markets(paths)}
    for item in preset.plugins:
        mid = item.market_id
        if mid and mid not in target_markets and mid in configured_by_id and mid not in cached_by_id:
            target_markets[mid] = configured_by_id[mid]

    for mid, mkt in target_markets.items():
        try:
            idx = plugin_market.fetch_market_index_readonly(mkt)
            extra_indexes.append(idx)
            refresh_notes.append({"market_id": mid, "ok": True, "offline_cache": False, "error": ""})
        except plugin_market.MarketError as exc:
            if mid in cached_by_id:
                extra_indexes.append(cached_by_id[mid])
                refresh_notes.append({"market_id": mid, "ok": True, "offline_cache": True, "error": str(exc)})
            else:
                refresh_notes.append({"market_id": mid, "ok": False, "offline_cache": False, "error": str(exc)})
    return extra_indexes, refresh_notes


def cleanup_preset_plan(paths: plugin_store.PluginPaths, preset_plan: dict[str, Any]) -> None:
    """Delete any uncommitted preview staging directories referenced by ``preset_plan``."""
    staging_root = paths.staging_dir.resolve()
    for row in preset_plan.get("plugins") or ():
        plan = row.get("plan")
        if not isinstance(plan, dict) or not plan.get("plan_id"):
            continue
        stage_dir = (paths.staging_dir / str(plan["plan_id"])).resolve()
        if stage_dir.is_relative_to(staging_root) and stage_dir.is_dir():
            shutil.rmtree(stage_dir, ignore_errors=True)


def prepare_preset_plan(
    paths: plugin_store.PluginPaths,
    preset: PresetManifest,
    *,
    source: str = "",
    environ: dict[str, str] | None = None,
    root: Path = extensions.ROOT,
    covey_version: str = plugin_market.DEFAULT_COVEY_VERSION,
) -> dict[str, Any]:
    """Build a side-effect-free execution plan: validate markets, extensions and run SHA-256 preview for new plugins."""
    effective_env = dict(os.environ) if environ is None else dict(environ)
    market_actions = plan_market_actions(paths, preset)
    extra_indexes, market_checks = _fetch_preview_indexes(paths, market_actions, preset)

    enabled_exts = set(extensions.enabled(effective_env, root))
    available_exts = _discover_extension_names(effective_env, root)
    ext_actions: list[dict[str, Any]] = []
    for ext in preset.extensions:
        if ext.package in enabled_exts:
            ext_actions.append({**ext.to_dict(), "action": "unchanged"})
        elif ext.package in available_exts:
            ext_actions.append({**ext.to_dict(), "action": "enable"})
        elif ext.optional:
            ext_actions.append({**ext.to_dict(), "action": "skipped_optional", "reason": f"未找到可选扩展 {ext.package}"})
        else:
            raise PresetError(f"预设要求启用扩展 {ext.package}，但搜索路径下未找到带 manifest.py 的该扩展")

    registry = plugin_store.read_registry(paths)
    plugin_actions: list[dict[str, Any]] = []
    staged_plan: dict[str, Any] = {"plugins": plugin_actions}
    try:
        for item in preset.plugins:
            existing = registry.get(item.id)
            if isinstance(existing, dict):
                plugin_actions.append({
                    **item.to_dict(),
                    "action": "unchanged",
                    "installed_version": str(existing.get("current_version", "")),
                    "enabled": bool(existing.get("enabled", False)),
                    "note_status": "已安装，保留现有配置与启停状态",
                })
                continue
            try:
                plan = plugin_market.preview_install(
                    paths,
                    item.id,
                    market_id=item.market_id,
                    covey_version=covey_version,
                    extra_indexes=extra_indexes,
                )
            except (plugin_market.MarketError, plugin_manifest.ManifestError) as exc:
                if item.optional:
                    plugin_actions.append({
                        **item.to_dict(),
                        "action": "skipped_optional",
                        "reason": str(exc),
                    })
                    continue
                raise PresetError(f"预设插件 {item.id} 预览校验出错: {exc}") from exc
            plugin_actions.append({
                **item.to_dict(),
                "action": "install",
                "plan": plan,
            })
    except BaseException:
        cleanup_preset_plan(paths, staged_plan)
        raise

    has_changes = bool(
        any(m["action"] in ("add", "update") for m in market_actions)
        or any(e["action"] == "enable" for e in ext_actions)
        or any(p["action"] == "install" for p in plugin_actions)
    )
    requires_risk_ack = any(
        p["action"] == "install" and bool((p.get("plan") or {}).get("requires_risk_ack"))
        for p in plugin_actions
    )
    return {
        "source": source,
        "preset": preset.to_dict(),
        "markets": market_actions,
        "market_checks": market_checks,
        "extensions": ext_actions,
        "plugins": plugin_actions,
        "has_changes": has_changes,
        "requires_risk_ack": requires_risk_ack,
    }


def apply_market_actions(
    paths: plugin_store.PluginPaths,
    market_actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Persist ``add`` / ``update`` market entries to ``markets.json`` while preserving existing ``token_file``."""
    applied: list[dict[str, Any]] = []
    for row in market_actions:
        if row["action"] in ("add", "update"):
            entry = plugin_market.add_market_source(
                paths,
                row["id"],
                row["url"],
                name=row["name"],
                trust_tier=row["trust_tier"],
                token_file=row.get("token_file") or "",
                fallback_url=row.get("fallback_url") or "",
            )
            if not row.get("enabled", True):
                entry["enabled"] = False
                plugin_store.upsert_market(paths, entry)
        applied.append({
            "id": row["id"],
            "action": row["action"],
            "url": row["url"],
            "trust_tier": row["trust_tier"],
        })
    return applied


def refresh_preset_markets(
    paths: plugin_store.PluginPaths,
    market_actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Refresh on-disk index cache for every enabled market listed in ``market_actions``."""
    configured = {str(m["id"]): m for m in plugin_market.configured_markets(paths)}
    results: list[dict[str, Any]] = []
    for row in market_actions:
        if not row.get("enabled", True):
            continue
        mkt = configured.get(row["id"])
        if mkt is not None:
            res = plugin_market.refresh_market(paths, mkt)
            results.append({
                "market_id": res["market_id"],
                "ok": res["ok"],
                "offline_cache": res["offline_cache"],
                "fallback_used": res.get("fallback_used", False),
                "error": res.get("error", ""),
            })
    return results


def commit_preset_plugins(
    paths: plugin_store.PluginPaths,
    preset_plan: dict[str, Any],
    risk_acknowledged: bool = False,
) -> list[dict[str, Any]]:
    """Commit all staged plugin installs in ``preset_plan`` via ``plugin_market.commit_install``."""
    results: list[dict[str, Any]] = []
    try:
        for row in preset_plan.get("plugins") or ():
            action = row["action"]
            if action != "install":
                results.append({
                    "id": row["id"],
                    "action": action,
                    **({"installed_version": row["installed_version"]} if row.get("installed_version") else {}),
                    **({"reason": row["reason"]} if row.get("reason") else {}),
                })
                continue
            plan = row["plan"]
            done = plugin_market.commit_install(
                paths,
                plan["plan_id"],
                plan["plan_hash"],
                risk_acknowledged=risk_acknowledged,
            )
            results.append({
                "id": done["plugin_id"],
                "action": "installed",
                "version": done["version"],
                "next_action": done.get("next_action", ""),
            })
    finally:
        cleanup_preset_plan(paths, preset_plan)
    return results
