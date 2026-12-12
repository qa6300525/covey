"""Dual static plugin markets (``covey-plugins.json``), SHA-256 verification, two-step install, rollback and uninstall.

Supports the built-in open-source official market plus private/custom static indexes configured in
``<COVEY_DATA_HOME>/plugins/markets.json`` or declared by an enabled extension's ``plugin_markets`` setting.
Enforces SHA-256 integrity, Zip-Slip/symlink-free extraction, 10-field index-to-package manifest matching,
upgrade schema checks, dual-version single-step rollback and two-phase uninstall with mandatory secret shredding.
Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import platform
import posixpath
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

from covey.core import extensions, gateways, paths as core_paths, plugin_manifest, plugin_schema, plugin_secrets, plugin_store
from covey.core.file_lock import file_lock
from covey.core.state import (
    atomic_write_bytes,
    ensure_private_dir,
    epoch_seconds,
    read_for_write,
    read_object,
    utc_now_iso,
    write_json,
)

LOG = logging.getLogger(__name__)

INDEX_VERSION = 1
INDEX_FILENAME = "covey-plugins.json"
OFFICIAL_MARKET_ID = "covey-official"
OFFICIAL_MARKET_NAME = "Covey 官方插件目录"
OFFICIAL_MARKET_URL = "https://raw.githubusercontent.com/ericxk/covey/main/plugins/market/covey-plugins.json"
OFFICIAL_MARKET_FALLBACK_URL = "bundled://core/plugins/market/covey-plugins.json"

MAX_INDEX_BYTES = 2 * 1024 * 1024
INDEX_TIMEOUT_SECONDS = 15
MAX_INDEX_PLUGINS = 200
MAX_PACKAGE_BYTES = 100 * 1024 * 1024
MAX_UNPACKED_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 4096
PREVIEW_TTL_SECONDS = 600
VENV_INSTALL_TIMEOUT = 300
# Written into a plugin venv as the last step of its build; a venv without it is a leftover to rebuild.
VENV_READY_MARKER = ".covey-venv-ready"
DEFAULT_COVEY_VERSION = plugin_manifest.DEFAULT_COVEY_VERSION

TRUST_TIERS = ("official", "private", "custom", "local")
TRUST_PRIORITY = {"official": 0, "private": 1, "custom": 2, "local": 3}
_SHA256_RE_LEN = 64


class MarketError(RuntimeError):
    """Raised on static market fetch, verification, preview, commit, rollback or uninstall errors."""


class _SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Forbid https->http downgrade redirects and strip Authorization header on cross-host redirects."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        old_parts = urlsplit(req.full_url)
        new_parts = urlsplit(newurl)
        if old_parts.scheme == "https" and new_parts.scheme != "https":
            raise MarketError(f"禁止从 HTTPS 降级重定向到 {new_parts.scheme}://")
        if new_parts.scheme not in ("https",):
            raise MarketError(f"重定向目标协议不受支持: {new_parts.scheme}://")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and new_parts.netloc.lower() != old_parts.netloc.lower():
            redirected.remove_header("Authorization")
        return redirected


def current_platform() -> str:
    """Return canonical platform tag such as ``linux-amd64``, ``linux-arm64`` or ``darwin-arm64``."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch_map = {
        "x86_64": "amd64",
        "amd64": "amd64",
        "aarch64": "arm64",
        "arm64": "arm64",
    }
    return f"{system}-{arch_map.get(machine, machine)}"


def _unquote_stable(text: str) -> str:
    cur = text
    for _ in range(3):
        nxt = unquote(cur)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _parse_bundled_url(url: str) -> tuple[str, str, tuple[str, ...]]:
    """Validate and split a read-only ``bundled://core/...`` or ``bundled://ext/<pkg>/...`` address."""
    cleaned = str(url or "").strip()
    parts = urlsplit(cleaned)
    if parts.scheme != "bundled":
        raise MarketError(f"不是合法的 bundled:// 地址: {cleaned!r}")
    if parts.query or parts.fragment or parts.username is not None or parts.password is not None or parts.port is not None:
        raise MarketError(f"bundled:// 地址不允许携带查询串、锚点或认证信息: {cleaned!r}")
    scope = parts.netloc
    if scope not in ("core", "ext"):
        raise MarketError(f"bundled:// 仅支持 core 或 ext 作用域，拒绝: {cleaned!r}")
    raw_path = parts.path
    if not raw_path.startswith("/") or "\\" in raw_path or "\x00" in raw_path:
        raise MarketError(f"bundled:// 路径格式非法: {cleaned!r}")
    decoded_full = _unquote_stable(raw_path)
    if "\\" in decoded_full or "\x00" in decoded_full:
        raise MarketError(f"bundled:// 路径包含非法字符: {cleaned!r}")
    raw_segments = raw_path[1:].split("/")
    segments: list[str] = []
    for raw_seg in raw_segments:
        seg = _unquote_stable(raw_seg)
        if not seg or seg in (".", "..") or "/" in seg or "\\" in seg or "\x00" in seg:
            raise MarketError(f"bundled:// 路径包含非法段或路径穿越: {cleaned!r}")
        segments.append(seg)
    if scope == "core":
        if not segments:
            raise MarketError(f"bundled://core/ 缺少相对路径: {cleaned!r}")
        return ("core", "", tuple(segments))
    if len(segments) < 2:
        raise MarketError(f"bundled://ext/ 必须包含扩展包名与相对路径: {cleaned!r}")
    pkg_name = segments[0]
    if not extensions.PACKAGE_NAME.fullmatch(pkg_name):
        raise MarketError(f"bundled://ext/ 扩展包名非法: {pkg_name!r}")
    return ("ext", pkg_name, tuple(segments[1:]))


def resolve_bundled_path(url: str) -> Path:
    """Resolve a read-only ``bundled://`` URL to an in-bounds, symlink-free file under the active release or extension."""
    scope, pkg_name, rel_parts = _parse_bundled_url(url)
    core_root = core_paths.tool_root().resolve()
    if scope == "core":
        base_dir = core_root
    else:
        enabled_pkgs = extensions.enabled(root=core_root)
        if pkg_name not in enabled_pkgs:
            raise MarketError(f"扩展包未启用，拒绝读取随发版资源: {pkg_name}")
        ext_dir: Path | None = None
        for directory in extensions.search_path(root=core_root):
            candidate = Path(directory).joinpath(*pkg_name.split("."))
            if candidate.is_dir():
                ext_dir = candidate
                break
        if ext_dir is None:
            raise MarketError(f"找不到已启用扩展包目录: {pkg_name}")
        base_dir = ext_dir.resolve()

    cur = base_dir
    for part in rel_parts:
        cur = cur / part
        if cur.is_symlink():
            raise MarketError(f"bundled:// 路径禁止符号链接: {url!r}")
    resolved = cur.resolve()
    if not resolved.is_relative_to(base_dir):
        raise MarketError(f"bundled:// 路径越界: {url!r}")
    if not resolved.is_file():
        raise MarketError(f"bundled:// 目标文件不存在: {url!r}")
    return resolved


def validate_market_url(url: str, allow_file: bool = True, allow_bundled: bool = True) -> str:
    """Validate that a static market or package URL uses ``https://``, ``bundled://`` or (when allowed) ``file://``."""
    cleaned = str(url or "").strip()
    parts = urlsplit(cleaned)
    if parts.scheme == "https" and parts.netloc:
        return cleaned
    if allow_file and parts.scheme == "file" and parts.path:
        return cleaned
    if allow_bundled and parts.scheme == "bundled":
        _parse_bundled_url(cleaned)
        return cleaned
    raise MarketError(f"市场或包地址仅允许 https://、bundled://（本地调试允许 file://），拒绝: {cleaned!r}")


def validate_package_url(url: str, allow_file: bool = True, allow_bundled: bool = True) -> str:
    """Validate an absolute package URL or a safe relative path (e.g. ``packages/foo-1.0.0.tar.gz``)."""
    cleaned = str(url or "").strip()
    if not cleaned or "\x00" in cleaned or "\\" in cleaned:
        raise MarketError(f"安装包地址非法: {cleaned!r}")
    parts = urlsplit(cleaned)
    if parts.scheme:
        return validate_market_url(cleaned, allow_file=allow_file, allow_bundled=allow_bundled)
    if parts.netloc:
        raise MarketError(f"安装包相对路径禁止携带协议相对主机: {cleaned!r}")
    if parts.query or parts.fragment:
        raise MarketError(f"安装包相对路径不允许查询串或锚点: {cleaned!r}")
    raw_path = parts.path
    decoded_full = _unquote_stable(raw_path)
    if (
        not raw_path
        or raw_path.startswith("/")
        or raw_path.endswith("/")
        or decoded_full.startswith("/")
        or decoded_full.endswith("/")
        or "\\" in decoded_full
        or "\x00" in decoded_full
    ):
        raise MarketError(f"安装包相对路径格式非法: {cleaned!r}")
    raw_segments = raw_path.split("/")
    meaningful: list[str] = []
    for raw_seg in raw_segments:
        seg = _unquote_stable(raw_seg)
        if not seg or seg == ".." or "/" in seg or "\\" in seg or "\x00" in seg:
            raise MarketError(f"安装包相对路径包含非法段或路径穿越: {cleaned!r}")
        if seg != ".":
            meaningful.append(seg)
    if not meaningful or _unquote_stable(raw_segments[-1]) == ".":
        raise MarketError(f"安装包相对路径必须指向具体文件: {cleaned!r}")
    return cleaned


def resolve_package_url(pkg_url: str, index_url: str = "") -> str:
    """Resolve ``pkg_url`` against ``index_url`` via ``urljoin``, guarding against traversal and protocol downgrade."""
    cleaned_pkg = validate_package_url(pkg_url, allow_file=True, allow_bundled=True)
    pkg_parts = urlsplit(cleaned_pkg)
    cleaned_idx = ""
    idx_parts = None
    idx_scheme = ""
    if index_url:
        cleaned_idx = validate_market_url(index_url, allow_file=True, allow_bundled=True)
        idx_parts = urlsplit(cleaned_idx)
        idx_scheme = idx_parts.scheme

    if not pkg_parts.scheme:
        if not cleaned_idx or idx_parts is None:
            raise MarketError("安装包使用相对路径，但市场缓存缺少索引来源地址，请重新刷新市场")
        if idx_scheme == "bundled":
            pseudo_idx = urlunsplit(("https", idx_parts.netloc, idx_parts.path, "", ""))
            joined = urljoin(pseudo_idx, cleaned_pkg)
            j_parts = urlsplit(joined)
            resolved_url = urlunsplit(("bundled", j_parts.netloc, j_parts.path, "", ""))
        else:
            resolved_url = urljoin(cleaned_idx, cleaned_pkg)
        validate_market_url(resolved_url, allow_file=True, allow_bundled=True)
        res_parts = urlsplit(resolved_url)
        if res_parts.scheme != idx_scheme:
            raise MarketError(f"相对包地址解析后协议变更（{idx_scheme} -> {res_parts.scheme}），已拒绝")
        if res_parts.netloc.lower() != idx_parts.netloc.lower():
            raise MarketError(f"相对包地址解析后越出索引主机（{idx_parts.netloc} -> {res_parts.netloc}），已拒绝")
        idx_dir = posixpath.dirname(_unquote_stable(idx_parts.path))
        base_prefix = idx_dir.rstrip("/") + "/"
        res_norm = posixpath.normpath(_unquote_stable(res_parts.path))
        if not res_norm.startswith(base_prefix) or res_norm == idx_dir.rstrip("/"):
            raise MarketError(f"相对包地址发生路径穿越（越出索引目录 {idx_dir}）: {cleaned_pkg!r}")
        if idx_scheme == "bundled":
            if _parse_bundled_url(resolved_url)[:2] != _parse_bundled_url(cleaned_idx)[:2]:
                raise MarketError(f"相对包地址越出随发版作用域: {cleaned_pkg!r}")
        elif idx_scheme == "file":
            idx_local_dir = Path(unquote(idx_parts.path)).resolve().parent
            res_local_path = Path(unquote(res_parts.path)).resolve()
            if not res_local_path.is_relative_to(idx_local_dir):
                raise MarketError(f"相对包地址解析后越出本地索引目录: {cleaned_pkg!r}")
        return resolved_url

    pkg_scheme = pkg_parts.scheme
    if idx_scheme == "https" and pkg_scheme != "https":
        raise MarketError(f"HTTPS 市场索引禁止指向非 HTTPS 安装包（{pkg_scheme}://），已拒绝")
    if idx_scheme == "bundled":
        if pkg_scheme not in ("bundled", "https"):
            raise MarketError(f"随发版市场索引禁止降级到 {pkg_scheme}:// 安装包，已拒绝")
        if pkg_scheme == "bundled" and _parse_bundled_url(cleaned_pkg)[:2] != _parse_bundled_url(cleaned_idx)[:2]:
            raise MarketError(f"随发版市场索引禁止跨作用域引用包地址: {cleaned_pkg!r}")
    elif idx_scheme == "file" and pkg_scheme not in ("file", "https"):
        raise MarketError(f"本地市场索引仅允许 file:// 或 https:// 安装包，拒绝 {pkg_scheme}://")
    return cleaned_pkg


def _read_regular_file_nofollow(path: Path, max_bytes: int, label: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise MarketError(f"读取{label}出错（{path.name}）: {exc}") from exc
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise MarketError(f"{label}不是普通文件（{path.name}）")
        if st.st_size > max_bytes:
            raise MarketError(f"{label}超过体积上限 {max_bytes} 字节")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    except MarketError:
        raise
    except OSError as exc:
        raise MarketError(f"读取{label}出错（{path.name}）: {exc}") from exc
    finally:
        if fd >= 0:
            os.close(fd)
    if len(data) > max_bytes:
        raise MarketError(f"{label}超过体积上限 {max_bytes} 字节")
    return data


def _stream_fetch_bytes(url: str, *, max_bytes: int, timeout: int, auth_token: str = "") -> bytes:
    cleaned = validate_market_url(url, allow_file=True, allow_bundled=True)
    parts = urlsplit(cleaned)
    if parts.scheme == "bundled":
        bundled_path = resolve_bundled_path(cleaned)
        return _read_regular_file_nofollow(bundled_path, max_bytes, "随发版文件")
    if parts.scheme == "file":
        local_path = Path(unquote(parts.path))
        try:
            size = local_path.stat().st_size
            if size > max_bytes:
                raise MarketError(f"本地文件超过体积上限 {max_bytes} 字节")
            return local_path.read_bytes()
        except OSError as exc:
            raise MarketError(f"读取本地文件失败（{local_path.name}）: {exc}") from exc

    headers = {"User-Agent": "covey-plugin-market/1", "Accept": "application/json,application/octet-stream"}
    if auth_token:
        headers["Authorization"] = f"Bearer {auth_token}"
    req = urllib.request.Request(cleaned, headers=headers)
    opener = urllib.request.build_opener(_SafeRedirectHandler())
    try:
        with opener.open(req, timeout=timeout) as resp:
            chunks: list[bytes] = []
            total = 0
            while True:
                block = resp.read(65536)
                if not block:
                    break
                total += len(block)
                if total > max_bytes:
                    raise MarketError(f"下载内容超过体积上限 {max_bytes} 字节")
                chunks.append(block)
            return b"".join(chunks)
    except MarketError:
        raise
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise MarketError(f"拉取 {cleaned} 出错: {exc}") from exc


def _extension_declared_markets() -> list[dict[str, Any]]:
    raw = extensions.setting("plugin_markets", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except ValueError as exc:
        LOG.warning("extension plugin_markets setting is not valid JSON: %s", exc)
        return []
    if not isinstance(parsed, list):
        return []
    out: list[dict[str, Any]] = []
    for item in parsed:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id", "")).strip()
        url = str(item.get("url", "")).strip()
        if not plugin_manifest.validate_plugin_id(mid) or not url:
            continue
        fallback_url = str(item.get("fallback_url", "")).strip()
        if fallback_url:
            try:
                fallback_url = validate_market_url(fallback_url, allow_file=True, allow_bundled=True)
            except MarketError as exc:
                LOG.warning("extension market %s has invalid fallback_url: %s", mid, exc)
                fallback_url = ""
        tier = str(item.get("trust_tier", "private"))
        out.append({
            "id": mid,
            "name": str(item.get("name", mid)),
            "url": url,
            "fallback_url": fallback_url,
            "trust_tier": tier if tier in TRUST_TIERS else "private",
            "token_file": str(item.get("token_file", "")),
            "enabled": bool(item.get("enabled", True)),
            "builtin": False,
        })
    return out


def configured_markets(paths: plugin_store.PluginPaths, include_official: bool = True) -> list[dict[str, Any]]:
    """Return effective static market sources: built-in official + extension-declared + ``markets.json``."""
    by_id: dict[str, dict[str, Any]] = {}
    if include_official:
        by_id[OFFICIAL_MARKET_ID] = {
            "id": OFFICIAL_MARKET_ID,
            "name": OFFICIAL_MARKET_NAME,
            "url": OFFICIAL_MARKET_URL,
            "fallback_url": OFFICIAL_MARKET_FALLBACK_URL,
            "trust_tier": "official",
            "token_file": "",
            "enabled": True,
            "builtin": True,
        }
    for entry in _extension_declared_markets():
        by_id[entry["id"]] = entry
    for entry in plugin_store.read_markets(paths):
        mid = str(entry.get("id", "")).strip()
        if mid:
            merged = dict(entry)
            merged.setdefault("fallback_url", "")
            merged["builtin"] = mid == OFFICIAL_MARKET_ID
            by_id[mid] = merged
    markets = list(by_id.values())
    markets.sort(key=lambda m: (TRUST_PRIORITY.get(str(m.get("trust_tier", "custom")), 9), str(m.get("id", ""))))
    return markets[: plugin_store.MAX_MARKETS]


def add_market_source(
    paths: plugin_store.PluginPaths,
    market_id: str,
    url: str,
    *,
    name: str = "",
    trust_tier: str = "custom",
    token_file: str = "",
    fallback_url: str = "",
) -> dict[str, Any]:
    """Validate and add a static market source to ``markets.json``."""
    if not plugin_manifest.validate_plugin_id(market_id):
        raise MarketError(f"市场源 ID 不合法: {market_id!r}")
    if trust_tier not in TRUST_TIERS:
        raise MarketError(f"不支持的信任等级: {trust_tier!r}")
    cleaned_url = validate_market_url(url, allow_file=True, allow_bundled=True)
    cleaned_fallback = ""
    if str(fallback_url or "").strip():
        cleaned_fallback = validate_market_url(fallback_url, allow_file=True, allow_bundled=True)
    if token_file:
        plugin_secrets.read_external_token_file(Path(token_file))
    entry = {
        "id": market_id,
        "name": name.strip() or market_id,
        "url": cleaned_url,
        "fallback_url": cleaned_fallback,
        "trust_tier": trust_tier,
        "token_file": str(Path(token_file).expanduser().resolve()) if token_file else "",
        "enabled": True,
        "added_at": utc_now_iso(),
    }
    plugin_store.upsert_market(paths, entry)
    return entry


def remove_market_source(paths: plugin_store.PluginPaths, market_id: str) -> bool:
    """Remove a user-configured market source and its cached index file."""
    if market_id == OFFICIAL_MARKET_ID:
        raise MarketError("内置开源官方市场源不可删除")
    removed = plugin_store.remove_market(paths, market_id)
    cache_file = paths.market_cache_dir / f"{market_id}.json"
    if cache_file.exists():
        cache_file.unlink(missing_ok=True)
    return removed


def parse_market_index(raw: bytes, expected_market_id: str = "", source_url: str = "") -> dict[str, Any]:
    """Validate a static ``covey-plugins.json`` v1 index payload."""
    if len(raw) > MAX_INDEX_BYTES:
        raise MarketError(f"市场索引体积超过上限 {MAX_INDEX_BYTES} 字节")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise MarketError(f"市场索引 JSON 解析失败: {exc}") from exc
    if not isinstance(data, dict):
        raise MarketError("市场索引根节点必须是对象")
    if data.get("index_version") != INDEX_VERSION or isinstance(data.get("index_version"), bool):
        raise MarketError(f"不支持的市场索引版本: {data.get('index_version')!r}")
    market_id = str(data.get("market_id", "")).strip()
    if not plugin_manifest.validate_plugin_id(market_id):
        raise MarketError(f"索引 market_id 不合法: {market_id!r}")
    if expected_market_id and market_id != expected_market_id:
        raise MarketError(f"索引 market_id 不匹配：期望 {expected_market_id}，实际 {market_id}")
    tier = str(data.get("trust_tier", "custom"))
    if tier not in TRUST_TIERS:
        raise MarketError(f"索引 trust_tier 不合法: {tier!r}")
    plugins_raw = data.get("plugins")
    if not isinstance(plugins_raw, list):
        raise MarketError("索引 plugins 字段必须是数组")
    if len(plugins_raw) > MAX_INDEX_PLUGINS:
        raise MarketError(f"单份市场索引插件数超过上限 {MAX_INDEX_PLUGINS}")

    seen_ids: set[str] = set()
    normalized_plugins: list[dict[str, Any]] = []
    for idx, entry in enumerate(plugins_raw):
        if not isinstance(entry, dict):
            raise MarketError(f"索引 plugins[{idx}] 必须是对象")
        pid = str(entry.get("id", "")).strip()
        if not plugin_manifest.validate_plugin_id(pid):
            raise MarketError(f"索引 plugins[{idx}].id 不合法: {pid!r}")
        if pid in seen_ids:
            raise MarketError(f"索引包含重复插件 ID: {pid}")
        seen_ids.add(pid)
        manifest_raw = entry.get("manifest")
        try:
            parsed_manifest = plugin_manifest.parse_manifest_dict(manifest_raw, allow_core_hook=False)
        except plugin_manifest.ManifestError as exc:
            raise MarketError(f"索引插件 {pid} 清单无效: {exc}") from exc
        if parsed_manifest.id != pid:
            raise MarketError(f"索引插件 {pid} 与内嵌 manifest.id={parsed_manifest.id} 不一致")
        packages = entry.get("packages")
        if not isinstance(packages, list) or not packages:
            raise MarketError(f"索引插件 {pid} 必须提供至少一个包记录")
        norm_pkgs: list[dict[str, Any]] = []
        for p_idx, pkg in enumerate(packages):
            if not isinstance(pkg, dict):
                raise MarketError(f"索引插件 {pid} packages[{p_idx}] 必须是对象")
            plats = pkg.get("platforms")
            if not isinstance(plats, list) or not plats or not all(isinstance(p, str) and p.strip() for p in plats):
                raise MarketError(f"索引插件 {pid} packages[{p_idx}].platforms 必须是非空字符串列表")
            pkg_url = validate_package_url(str(pkg.get("url", "")), allow_file=True, allow_bundled=True)
            if source_url:
                resolve_package_url(pkg_url, source_url)
            sha = str(pkg.get("sha256", "")).strip().lower()
            if len(sha) != _SHA256_RE_LEN or any(ch not in "0123456789abcdef" for ch in sha):
                raise MarketError(f"索引插件 {pid} packages[{p_idx}].sha256 必须是 64 位十六进制")
            size = pkg.get("size_bytes")
            if isinstance(size, bool) or not isinstance(size, int) or size <= 0 or size > MAX_PACKAGE_BYTES:
                raise MarketError(f"索引插件 {pid} packages[{p_idx}].size_bytes 超出允许范围")
            norm_pkgs.append({
                "platforms": list(plats),
                "url": pkg_url,
                "sha256": sha,
                "size_bytes": size,
            })
        normalized_plugins.append({
            "id": pid,
            "category": str(entry.get("category", "tool")),
            "tags": [str(t) for t in (entry.get("tags") or ()) if isinstance(t, str)],
            "featured": bool(entry.get("featured", False)),
            "manifest": parsed_manifest.to_dict(),
            "packages": norm_pkgs,
        })

    return {
        "index_version": INDEX_VERSION,
        "market_id": market_id,
        "name": str(data.get("name", market_id)),
        "trust_tier": tier,
        "updated_at": str(data.get("updated_at", "")),
        "plugins": normalized_plugins,
    }


def _fetch_and_parse_index(source_url: str, market_id: str, auth_token: str) -> dict[str, Any]:
    raw = _stream_fetch_bytes(
        source_url,
        max_bytes=MAX_INDEX_BYTES,
        timeout=INDEX_TIMEOUT_SECONDS,
        auth_token=auth_token,
    )
    parsed = parse_market_index(raw, expected_market_id=market_id, source_url=source_url)
    parsed["synced_at"] = utc_now_iso()
    parsed["source_url"] = source_url
    return parsed


def _write_market_cache(paths: plugin_store.PluginPaths, market_id: str, cache_file: Path, parsed: dict[str, Any]) -> None:
    lock_path = paths.market_cache_dir / f"{market_id}.lock"
    with file_lock(lock_path):
        atomic_write_bytes(
            cache_file,
            (json.dumps(parsed, ensure_ascii=False, indent=2) + "\n").encode("utf-8"),
            notify=False,
        )


def fetch_static_bytes(url: str, *, max_bytes: int, timeout: int, auth_token: str = "") -> bytes:
    """Fetch bounded static bytes from ``https://``, ``bundled://`` or ``file://`` via the market's transport rules."""
    return _stream_fetch_bytes(url, max_bytes=max_bytes, timeout=timeout, auth_token=auth_token)


def fetch_market_index_readonly(market: dict[str, Any]) -> dict[str, Any]:
    """Fetch and validate one market index in memory without touching ``markets.json`` or on-disk cache."""
    market_id = str(market["id"])
    primary_url = str(market["url"])
    fallback_url = str(market.get("fallback_url", "")).strip()
    token = ""
    if market.get("token_file"):
        token = plugin_secrets.read_external_token_file(Path(str(market["token_file"])))
    try:
        parsed = _fetch_and_parse_index(primary_url, market_id, token)
    except MarketError as exc:
        if not fallback_url:
            raise
        p_parts = urlsplit(primary_url)
        fb_parts = urlsplit(fallback_url)
        fb_token = (
            token
            if p_parts.scheme == "https"
            and fb_parts.scheme == "https"
            and p_parts.netloc.lower() == fb_parts.netloc.lower()
            else ""
        )
        try:
            parsed = _fetch_and_parse_index(fallback_url, market_id, fb_token)
            parsed["fallback_used"] = True
        except MarketError as fb_exc:
            raise MarketError(f"主地址出错（{exc}）；备选地址出错（{fb_exc}）") from fb_exc
    parsed["trust_tier"] = str(market.get("trust_tier", parsed.get("trust_tier", "custom")))
    return parsed


def _index_content_digest(index: dict[str, Any] | None) -> str:
    """Stable SHA-256 of an index payload ignoring volatile sync metadata."""
    if not isinstance(index, dict):
        return ""
    stripped = {
        k: v
        for k, v in index.items()
        if k not in ("synced_at", "source_url", "fallback_used")
    }
    raw = json.dumps(stripped, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _should_replace_cached_with_fallback(
    cached: dict[str, Any] | None,
    fallback_index: dict[str, Any],
    fallback_url: str,
) -> bool:
    """Decide whether a freshly read bundled/fallback index should replace an existing on-disk cache."""
    if not isinstance(cached, dict) or not isinstance(cached.get("plugins"), list):
        return True
    cached_src = str(cached.get("source_url", ""))
    if bool(cached.get("fallback_used")) or cached_src == fallback_url or cached_src.startswith("bundled://"):
        return True
    fb_ts = epoch_seconds(fallback_index.get("updated_at"))
    cached_ts = epoch_seconds(cached.get("updated_at"))
    if fb_ts is not None and (cached_ts is None or fb_ts > cached_ts):
        return True
    return False


def refresh_market(paths: plugin_store.PluginPaths, market: dict[str, Any]) -> dict[str, Any]:
    """Fetch and cache one static market index, falling back to offline cache or optional ``fallback_url``."""
    market_id = str(market["id"])
    primary_url = str(market["url"])
    fallback_url = str(market.get("fallback_url", "")).strip()
    cache_file = paths.market_cache_dir / f"{market_id}.json"
    ensure_private_dir(paths.market_cache_dir)
    token = ""
    if market.get("token_file"):
        token = plugin_secrets.read_external_token_file(Path(str(market["token_file"])))
    try:
        parsed = _fetch_and_parse_index(primary_url, market_id, token)
        _write_market_cache(paths, market_id, cache_file, parsed)
        return {
            "ok": True,
            "market_id": market_id,
            "offline_cache": False,
            "fallback_used": False,
            "index": parsed,
            "error": "",
        }
    except MarketError as exc:
        cached: dict[str, Any] | None = None
        cache_err = ""
        try:
            raw_cached = read_for_write(cache_file, expect=dict)
            if raw_cached and isinstance(raw_cached.get("plugins"), list):
                cached = raw_cached
        except OSError as cache_exc:
            cache_err = str(cache_exc)
            LOG.warning("market %s cache unreadable during fallback check: %s", market_id, cache_exc)

        if fallback_url:
            p_parts = urlsplit(primary_url)
            fb_parts = urlsplit(fallback_url)
            fb_token = (
                token
                if p_parts.scheme == "https"
                and fb_parts.scheme == "https"
                and p_parts.netloc.lower() == fb_parts.netloc.lower()
                else ""
            )
            try:
                fb_parsed = _fetch_and_parse_index(fallback_url, market_id, fb_token)
                fb_parsed["fallback_used"] = True
            except MarketError as fb_exc:
                if cached is not None:
                    return {
                        "ok": True,
                        "market_id": market_id,
                        "offline_cache": True,
                        "fallback_used": False,
                        "index": cached,
                        "error": str(exc),
                    }
                detail = f"主地址出错（{exc}）；备选地址出错（{fb_exc}）"
                if cache_err:
                    detail += f"；本地缓存不可读（{cache_err}）"
                return {
                    "ok": False,
                    "market_id": market_id,
                    "offline_cache": False,
                    "fallback_used": False,
                    "index": None,
                    "error": detail,
                }
            if _should_replace_cached_with_fallback(cached, fb_parsed, fallback_url):
                if cached is None or _index_content_digest(cached) != _index_content_digest(fb_parsed):
                    _write_market_cache(paths, market_id, cache_file, fb_parsed)
                LOG.info("market %s primary fetch failed (%s); fell back to %s", market_id, exc, fallback_url)
                return {
                    "ok": True,
                    "market_id": market_id,
                    "offline_cache": False,
                    "fallback_used": True,
                    "index": fb_parsed,
                    "error": "",
                    "primary_error": str(exc),
                }
            return {
                "ok": True,
                "market_id": market_id,
                "offline_cache": True,
                "fallback_used": False,
                "index": cached,
                "error": str(exc),
            }

        if cached is not None:
            return {
                "ok": True,
                "market_id": market_id,
                "offline_cache": True,
                "fallback_used": False,
                "index": cached,
                "error": str(exc),
            }
        if cache_err:
            return {
                "ok": False,
                "market_id": market_id,
                "offline_cache": False,
                "fallback_used": False,
                "index": None,
                "error": f"主地址出错（{exc}）；本地缓存不可读（{cache_err}）",
            }
        return {
            "ok": False,
            "market_id": market_id,
            "offline_cache": False,
            "fallback_used": False,
            "index": None,
            "error": str(exc),
        }


def refresh_bundled_markets(
    paths: plugin_store.PluginPaths,
    include_official: bool = True,
) -> list[dict[str, Any]]:
    """Locally refresh ``bundled://`` market caches on startup without issuing any network requests."""
    ensure_private_dir(paths.market_cache_dir)
    results: list[dict[str, Any]] = []
    for market in configured_markets(paths, include_official=include_official):
        if not market.get("enabled", True):
            continue
        market_id = str(market.get("id") or "")
        primary_url = str(market.get("url") or "").strip()
        fallback_url = str(market.get("fallback_url") or "").strip()
        if not market_id:
            continue
        is_primary_bundled = primary_url.startswith("bundled://")
        is_fallback_bundled = (not is_primary_bundled) and fallback_url.startswith("bundled://")
        if not is_primary_bundled and not is_fallback_bundled:
            continue
        cache_file = paths.market_cache_dir / f"{market_id}.json"
        target_url = primary_url if is_primary_bundled else fallback_url
        try:
            cached: dict[str, Any] | None = None
            try:
                raw_cached = read_for_write(cache_file, expect=dict)
                if raw_cached and isinstance(raw_cached.get("plugins"), list):
                    cached = raw_cached
            except OSError as cache_exc:
                LOG.warning("market %s cache unreadable during bundled refresh: %s", market_id, cache_exc)

            parsed = _fetch_and_parse_index(target_url, market_id, "")
            if is_fallback_bundled:
                parsed["fallback_used"] = True
                if not _should_replace_cached_with_fallback(cached, parsed, fallback_url):
                    results.append({"market_id": market_id, "ok": True, "updated": False, "fallback_used": False})
                    continue
            changed = cached is None or _index_content_digest(cached) != _index_content_digest(parsed)
            if changed:
                _write_market_cache(paths, market_id, cache_file, parsed)
            results.append(
                {
                    "market_id": market_id,
                    "ok": True,
                    "updated": changed,
                    "fallback_used": is_fallback_bundled,
                }
            )
        except Exception as exc:  # noqa: BLE001 - isolate broken bundled market from Bridge startup
            LOG.warning("bundled market %s refresh failed (%s): %s", market_id, target_url, exc)
            results.append({"market_id": market_id, "ok": False, "updated": False, "error": str(exc)})
    return results


def refresh_all_markets(paths: plugin_store.PluginPaths, market_id: str = "",
                        include_official: bool = True) -> list[dict[str, Any]]:
    """Refresh all enabled markets (or a single ``market_id``) and return per-market status."""
    markets = [m for m in configured_markets(paths, include_official=include_official) if m.get("enabled", True)]
    if market_id:
        markets = [m for m in markets if m["id"] == market_id]
        if not markets:
            raise MarketError(f"未找到市场源: {market_id}")
    return [refresh_market(paths, m) for m in markets]


def load_cached_indexes(paths: plugin_store.PluginPaths, include_official: bool = True) -> list[dict[str, Any]]:
    """Read validated cached indexes for all configured markets in trust-priority order."""
    out: list[dict[str, Any]] = []
    for market in configured_markets(paths, include_official=include_official):
        if not market.get("enabled", True):
            continue
        cache_file = paths.market_cache_dir / f"{market['id']}.json"
        cached = read_object(cache_file)
        if cached and isinstance(cached.get("plugins"), list):
            cached["trust_tier"] = str(market.get("trust_tier", cached.get("trust_tier", "custom")))
            out.append(cached)
    return out


def browse_catalog(paths: plugin_store.PluginPaths, include_official: bool = True) -> dict[str, Any]:
    """Aggregate cached market indexes without silent overwrite; mark cross-market duplicate IDs."""
    indexes = load_cached_indexes(paths, include_official=include_official)
    installed = plugin_store.read_registry(paths)
    by_id: dict[str, dict[str, Any]] = {}
    conflicts: dict[str, list[str]] = {}

    for index in indexes:
        mid = str(index.get("market_id", ""))
        tier = str(index.get("trust_tier", "custom"))
        for entry in index.get("plugins", []):
            pid = str(entry.get("id", ""))
            manifest = entry.get("manifest") or {}
            if pid in by_id:
                conflicts.setdefault(pid, [by_id[pid]["market_id"]]).append(mid)
                by_id[pid]["conflicts"] = list(conflicts[pid])
                continue
            inst = installed.get(pid)
            inst_ver = str(inst.get("current_version", "")) if isinstance(inst, dict) else ""
            inst_origin = str(inst.get("origin_market_id", "")) if isinstance(inst, dict) else ""
            skipped = set(inst.get("skipped_versions") or ()) if isinstance(inst, dict) else set()
            ver = str(manifest.get("version", ""))
            upgradable = False
            if inst_ver and inst_origin == mid and ver and ver not in skipped:
                try:
                    upgradable = plugin_manifest.compare_semver(ver, inst_ver) > 0
                except ValueError:
                    upgradable = False
            by_id[pid] = {
                "id": pid,
                "name": str(manifest.get("name", pid)),
                "description": str(manifest.get("description", "")),
                "version": ver,
                "category": str(entry.get("category", "tool")),
                "tags": list(entry.get("tags") or ()),
                "featured": bool(entry.get("featured", False)),
                "market_id": mid,
                "trust_tier": tier,
                "official_protocol": bool(manifest.get("official_protocol", True)),
                "installed_version": inst_ver,
                "upgradable": upgradable,
                "conflicts": [],
            }
    return {
        "plugins": list(by_id.values()),
        "conflicts": conflicts,
        "market_count": len(indexes),
    }


def _mcp_server_fingerprints(manifest: plugin_manifest.Manifest) -> dict[str, dict[str, Any]]:
    servers = manifest.contributes().get("mcp_servers")
    if not isinstance(servers, list):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in servers:
        if not isinstance(row, dict):
            continue
        sid = str(row.get("id", "")).strip()
        if not sid:
            continue
        out[sid] = {
            "transport": str(row.get("transport", "stdio")),
            "command": str(row.get("command", "")),
            "args": list(row.get("args") or ()),
            "env_keys": list(row.get("env_keys") or ()),
        }
    return out


def _acp_agent_fingerprint(manifest: plugin_manifest.Manifest) -> dict[str, Any] | None:
    spec = manifest.acp_agent
    if spec is None:
        return None
    return {
        "id": spec.id,
        "entry": spec.entry,
        "args": list(spec.args),
        "approve_args": list(spec.approve_args),
        "model_args": list(spec.model_args),
        "models_command": list(spec.models_command),
        "env_from_config": [list(pair) for pair in spec.env_from_config],
        "permission": spec.permission,
        "verified": list(spec.verified),
    }


def _quota_source_fingerprint(manifest: plugin_manifest.Manifest) -> dict[str, Any] | None:
    spec = manifest.quota_source
    if spec is None:
        return None
    return {
        "id": spec.id,
        "command": spec.command,
        "args": list(spec.args),
        "env_from_config": [list(pair) for pair in spec.env_from_config],
    }


def _settings_check_fingerprint(manifest: plugin_manifest.Manifest) -> dict[str, Any] | None:
    spec = manifest.settings_check
    if not spec.command:
        return None
    return {
        "command": spec.command,
        "args": list(spec.args),
        "env_from_config": [list(pair) for pair in spec.env_from_config],
    }


def _model_gateway_fingerprints(manifest: plugin_manifest.Manifest) -> dict[str, dict[str, Any]]:
    """What a gateway runs or takes over: its adapter command, and for a ``turn_relay`` the turns it captures."""
    out: dict[str, dict[str, Any]] = {}
    for spec in manifest.model_gateways:
        adapter = spec.adapter
        out[spec.id] = {
            "mode": spec.mode,
            "adapter": None if adapter is None else {
                "command": adapter.command,
                "args": list(adapter.args),
                "supports": list(adapter.supports),
            },
            "env_from_config": [list(pair) for pair in spec.env_from_config],
            "turn_env": [list(pair) for pair in spec.turn_env],
            "activate_when": None if spec.activate_when is None else {
                "config_files": list(spec.activate_when.config_files),
                "wrapper_gateway_status": spec.activate_when.wrapper_gateway_status,
                "prefix": spec.activate_when.prefix,
            },
            # A turn relay's few fields say where Claude Code turns go; a plain gateway's are its model catalog.
            "relay": spec.fields() if spec.mode == "turn_relay" else None,
        }
    return out


def diff_manifest_commands(
    old_manifest: plugin_manifest.Manifest | None,
    new_manifest: plugin_manifest.Manifest,
) -> dict[str, Any]:
    """Detect command or launch-argument changes across ``runtime.entry``, ``mcp_servers``, ``acp_agent``,
    ``quota_source``, ``settings_check`` and ``model_gateways`` during an upgrade so callers force explicit risk
    review."""
    if old_manifest is None:
        return {
            "changed": False,
            "runtime_entry_changed": False,
            "mcp_servers_changed": False,
            "acp_agent_changed": False,
            "quota_source_changed": False,
            "settings_check_changed": False,
            "model_gateways_changed": False,
            "changes": [],
            "summary": [],
        }

    changes: list[dict[str, Any]] = []
    old_rt = {"kind": old_manifest.runtime.kind, "entry": list(old_manifest.runtime.entry)} if old_manifest.runtime else None
    new_rt = {"kind": new_manifest.runtime.kind, "entry": list(new_manifest.runtime.entry)} if new_manifest.runtime else None
    runtime_changed = old_rt != new_rt
    if runtime_changed:
        changes.append({
            "scope": "runtime.entry",
            "before": old_rt,
            "after": new_rt,
            "summary": "插件运行入口命令（runtime.entry）发生变更，请复核启动参数",
        })

    old_mcps = _mcp_server_fingerprints(old_manifest)
    new_mcps = _mcp_server_fingerprints(new_manifest)
    mcp_changed = old_mcps != new_mcps
    if mcp_changed:
        for sid in sorted(set(old_mcps) | set(new_mcps)):
            before_srv = old_mcps.get(sid)
            after_srv = new_mcps.get(sid)
            if before_srv != after_srv:
                action = "新增" if before_srv is None else ("移除" if after_srv is None else "变更")
                changes.append({
                    "scope": "mcp_servers",
                    "id": sid,
                    "before": before_srv,
                    "after": after_srv,
                    "summary": f"MCP 工具命令（mcp_servers.{sid}）发生{action}，请复核执行参数",
                })

    old_acp = _acp_agent_fingerprint(old_manifest)
    new_acp = _acp_agent_fingerprint(new_manifest)
    acp_changed = old_acp != new_acp
    if acp_changed:
        action = "新增" if old_acp is None else ("移除" if new_acp is None else "变更")
        changes.append({
            "scope": "acp_agent",
            "before": old_acp,
            "after": new_acp,
            "summary": f"ACP Agent 启动命令或参数（acp_agent）发生{action}，请复核执行入口与权限",
        })

    old_qs = _quota_source_fingerprint(old_manifest)
    new_qs = _quota_source_fingerprint(new_manifest)
    qs_changed = old_qs != new_qs
    if qs_changed:
        action = "新增" if old_qs is None else ("移除" if new_qs is None else "变更")
        changes.append({
            "scope": "quota_source",
            "before": old_qs,
            "after": new_qs,
            "summary": f"额度探针命令（quota_source）发生{action}，请复核执行参数",
        })

    old_sc = _settings_check_fingerprint(old_manifest)
    new_sc = _settings_check_fingerprint(new_manifest)
    sc_changed = old_sc != new_sc
    if sc_changed:
        action = "新增" if old_sc is None else ("移除" if new_sc is None else "变更")
        changes.append({
            "scope": "settings_check",
            "before": old_sc,
            "after": new_sc,
            "summary": f"配置校验命令（settings_check）发生{action}，请复核执行参数",
        })

    old_gws = _model_gateway_fingerprints(old_manifest)
    new_gws = _model_gateway_fingerprints(new_manifest)
    gw_changed = old_gws != new_gws
    for gid in sorted(set(old_gws) | set(new_gws)):
        before_gw = old_gws.get(gid)
        after_gw = new_gws.get(gid)
        if before_gw != after_gw:
            action = "新增" if before_gw is None else ("移除" if after_gw is None else "变更")
            changes.append({
                "scope": "model_gateways",
                "id": gid,
                "before": before_gw,
                "after": after_gw,
                "summary": f"模型网关（model_gateways.{gid}）的适配命令或接管对话的方式发生{action}，请复核",
            })

    return {
        "changed": bool(changes),
        "runtime_entry_changed": runtime_changed,
        "mcp_servers_changed": mcp_changed,
        "acp_agent_changed": acp_changed,
        "quota_source_changed": qs_changed,
        "settings_check_changed": sc_changed,
        "model_gateways_changed": gw_changed,
        "changes": changes,
        "summary": [item["summary"] for item in changes],
    }


def check_available_updates(paths: plugin_store.PluginPaths, include_official: bool = True) -> dict[str, dict[str, Any]]:
    """Compute available upgrades for installed plugins, strictly locked to each plugin's ``origin_market_id``."""
    indexes = {str(idx.get("market_id", "")): idx for idx in load_cached_indexes(paths, include_official=include_official)}
    installed = plugin_store.read_registry(paths)
    updates: dict[str, dict[str, Any]] = {}
    for pid, record in installed.items():
        origin_mid = str(record.get("origin_market_id", ""))
        cur_ver = str(record.get("current_version", ""))
        if not origin_mid or not cur_ver or origin_mid not in indexes:
            continue
        skipped = set(record.get("skipped_versions") or ())
        old_manifest: plugin_manifest.Manifest | None = None
        old_dir = paths.plugin_version_dir(pid, cur_ver)
        if (old_dir / plugin_manifest.MANIFEST_FILENAME).is_file():
            try:
                old_manifest = plugin_manifest.load_manifest(old_dir)
            except plugin_manifest.ManifestError:
                old_manifest = None
        for entry in indexes[origin_mid].get("plugins", []):
            if entry.get("id") != pid:
                continue
            cand_manifest = entry.get("manifest") or {}
            cand_ver = str(cand_manifest.get("version", ""))
            try:
                if plugin_manifest.compare_semver(cand_ver, cur_ver) <= 0:
                    continue
            except ValueError:
                continue
            if cand_ver in skipped:
                updates[pid] = {"version": cand_ver, "market_id": origin_mid, "upgrade_state": "skipped"}
                continue
            old_digest = str(record.get("permissions_digest", ""))
            cand_contributes = cand_manifest.get("contributes") if isinstance(cand_manifest.get("contributes"), dict) else {}
            cand_wb = cand_contributes.get("workbench") if isinstance(cand_contributes.get("workbench"), list) else None
            new_digest = plugin_manifest.permissions_digest(cand_manifest.get("permissions") or {}, workbench=cand_wb)
            cmd_changed = False
            if old_manifest is not None:
                try:
                    parsed_cand = plugin_manifest.parse_manifest_dict(cand_manifest, allow_core_hook=False)
                    cmd_changed = bool(diff_manifest_commands(old_manifest, parsed_cand)["changed"])
                except plugin_manifest.ManifestError:
                    cmd_changed = False
            needs_review = bool((old_digest and new_digest != old_digest) or cmd_changed)
            state = "needs_permission" if needs_review else "available"
            updates[pid] = {"version": cand_ver, "market_id": origin_mid, "upgrade_state": state}
            break
    return updates


# --- Safe archive extraction ---


def _check_member_path(name: str) -> Path:
    if not name or "\x00" in name or "\\" in name:
        raise MarketError(f"压缩包包含非法路径: {name!r}")
    if name.startswith("/"):
        raise MarketError(f"压缩包禁止绝对路径: {name!r}")
    rel = Path(name)
    if any(part == ".." for part in rel.parts):
        raise MarketError(f"压缩包包含路径穿越（..）: {name!r}")
    return rel


def safe_extract_archive(archive_path: Path, dest_dir: Path) -> Path:
    """Extract a ``.tar.gz``/``.tar`` or ``.zip`` plugin package safely, rejecting traversal, links and setuid bits."""
    dest = Path(dest_dir).resolve()
    ensure_private_dir(dest)
    name_low = archive_path.name.lower()
    total_bytes = 0
    member_count = 0

    if name_low.endswith(".zip"):
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                for info in zf.infolist():
                    member_count += 1
                    if member_count > MAX_ARCHIVE_MEMBERS:
                        raise MarketError(f"压缩包文件数超过上限 {MAX_ARCHIVE_MEMBERS}")
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        raise MarketError(f"压缩包禁止符号链接: {info.filename!r}")
                    if mode & (stat.S_ISUID | stat.S_ISGID):
                        raise MarketError(f"压缩包禁止特殊权限位（setuid/setgid）: {info.filename!r}")
                    if info.is_dir():
                        rel = _check_member_path(info.filename.rstrip("/"))
                        target = (dest / rel).resolve()
                        if not target.is_relative_to(dest):
                            raise MarketError(f"解压目标越界: {info.filename!r}")
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    rel = _check_member_path(info.filename)
                    target = (dest / rel).resolve()
                    if not target.is_relative_to(dest):
                        raise MarketError(f"解压目标越界: {info.filename!r}")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as out:
                        while True:
                            buf = src.read(65536)
                            if not buf:
                                break
                            total_bytes += len(buf)
                            if total_bytes > MAX_UNPACKED_BYTES:
                                raise MarketError(f"解压总大小超过上限 {MAX_UNPACKED_BYTES} 字节")
                            out.write(buf)
                    clean_mode = (mode & 0o777) if mode else 0o600
                    os.chmod(target, clean_mode & 0o700 if (clean_mode & 0o100) else 0o600)
        except zipfile.BadZipFile as exc:
            raise MarketError(f"ZIP 压缩包损坏: {exc}") from exc
    elif name_low.endswith((".tar.gz", ".tgz", ".tar")):
        try:
            with tarfile.open(archive_path, "r:*") as tf:
                for member in tf.getmembers():
                    member_count += 1
                    if member_count > MAX_ARCHIVE_MEMBERS:
                        raise MarketError(f"压缩包文件数超过上限 {MAX_ARCHIVE_MEMBERS}")
                    if member.issym() or member.islnk():
                        raise MarketError(f"压缩包禁止符号链接或硬链接: {member.name!r}")
                    if member.isdev() or member.isfifo() or member.ischr() or member.isblk():
                        raise MarketError(f"压缩包禁止设备文件或特殊节点: {member.name!r}")
                    if member.mode & (stat.S_ISUID | stat.S_ISGID):
                        raise MarketError(f"压缩包禁止特殊权限位（setuid/setgid）: {member.name!r}")
                    cleaned = member.name.lstrip("./") if member.name.startswith("./") else member.name
                    if not cleaned or cleaned == ".":
                        continue
                    rel = _check_member_path(cleaned.rstrip("/") if member.isdir() else cleaned)
                    target = (dest / rel).resolve()
                    if not target.is_relative_to(dest):
                        raise MarketError(f"解压目标越界: {member.name!r}")
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    elif member.isfile():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        src = tf.extractfile(member)
                        if src is None:
                            continue
                        with src, target.open("wb") as out:
                            while True:
                                buf = src.read(65536)
                                if not buf:
                                    break
                                total_bytes += len(buf)
                                if total_bytes > MAX_UNPACKED_BYTES:
                                    raise MarketError(f"解压总大小超过上限 {MAX_UNPACKED_BYTES} 字节")
                                out.write(buf)
                        os.chmod(target, 0o700 if (member.mode & 0o100) else 0o600)
        except tarfile.TarError as exc:
            raise MarketError(f"TAR 压缩包损坏: {exc}") from exc
    else:
        raise MarketError(f"不支持的压缩包格式（仅支持 .tar.gz/.tgz/.tar/.zip）: {archive_path.name}")

    # Unwrap single top-level folder when covey-plugin.json lives one level down.
    if not (dest / plugin_manifest.MANIFEST_FILENAME).is_file():
        entries = [p for p in dest.iterdir() if not p.name.startswith(".")]
        if len(entries) == 1 and entries[0].is_dir() and (entries[0] / plugin_manifest.MANIFEST_FILENAME).is_file():
            wrapper = entries[0]
            for child in list(wrapper.iterdir()):
                os.replace(child, dest / child.name)
            wrapper.rmdir()
    return dest


def _copy_local_dir(src_dir: Path, dest_dir: Path) -> str:
    """Copy a local plugin directory safely into staging (no symlinks escaping src) and return a content SHA-256."""
    src = src_dir.resolve()
    dest = dest_dir.resolve()
    ensure_private_dir(dest)
    hasher = hashlib.sha256()
    count = 0
    total = 0
    for root, dirs, files in os.walk(src):
        dirs[:] = sorted(d for d in dirs if d not in (".git", "__pycache__", ".venv", "node_modules"))
        rel_root = Path(root).relative_to(src)
        for fname in sorted(files):
            count += 1
            if count > MAX_ARCHIVE_MEMBERS:
                raise MarketError(f"本地插件目录文件数超过上限 {MAX_ARCHIVE_MEMBERS}")
            fpath = Path(root) / fname
            if fpath.is_symlink():
                raise MarketError(f"本地插件目录禁止符号链接: {fpath.name}")
            data = fpath.read_bytes()
            total += len(data)
            if total > MAX_UNPACKED_BYTES:
                raise MarketError(f"本地插件目录体积超过上限 {MAX_UNPACKED_BYTES} 字节")
            rel_file = rel_root / fname
            hasher.update(rel_file.as_posix().encode("utf-8") + b"\x00")
            hasher.update(data)
            target = dest / rel_file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if os.access(fpath, os.X_OK):
                os.chmod(target, 0o700)
            else:
                os.chmod(target, 0o600)
    return hasher.hexdigest()


# --- Staging cleanup ---


def cleanup_expired_previews(paths: plugin_store.PluginPaths, now: float | None = None) -> int:
    """Delete preview staging directories older than ``PREVIEW_TTL_SECONDS``."""
    if not paths.staging_dir.is_dir():
        return 0
    now_ts = time.time() if now is None else now
    removed = 0
    for child in sorted(paths.staging_dir.iterdir()):
        if not child.name.startswith("preview-") or not child.is_dir():
            continue
        try:
            plan = json.loads((child / "plan.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            plan = {}
        expires_at = plan.get("expires_at_ts") if isinstance(plan, dict) else None
        stale = (isinstance(expires_at, (int, float)) and now_ts >= expires_at) or (
            expires_at is None and now_ts - child.stat().st_mtime > PREVIEW_TTL_SECONDS
        )
        if stale:
            shutil.rmtree(child, ignore_errors=True)
            removed += 1
    return removed


# --- Two-step Preview -> Commit ---


def _select_package(packages: list[dict[str, Any]], host_platform: str) -> dict[str, Any]:
    for pkg in packages:
        if host_platform in pkg.get("platforms", ()):
            return pkg
    for pkg in packages:
        if "any" in pkg.get("platforms", ()):
            return pkg
    raise MarketError(f"该插件没有适配当前平台 {host_platform} 的安装包")


def _find_market_entry(
    paths: plugin_store.PluginPaths,
    plugin_id: str,
    market_id: str,
    include_official: bool,
    extra_indexes: list[dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    indexes = load_cached_indexes(paths, include_official=include_official)
    if extra_indexes:
        by_mid = {str(idx.get("market_id", "")): idx for idx in indexes if idx.get("market_id")}
        for extra in extra_indexes:
            mid = str(extra.get("market_id", "")).strip()
            if mid:
                by_mid[mid] = extra
        indexes = sorted(
            by_mid.values(),
            key=lambda idx: (TRUST_PRIORITY.get(str(idx.get("trust_tier", "custom")), 9), str(idx.get("market_id", ""))),
        )
    if market_id:
        indexes = [idx for idx in indexes if idx.get("market_id") == market_id]
    matches: list[tuple[dict[str, Any], dict[str, Any]]] = []
    for idx in indexes:
        for entry in idx.get("plugins", []):
            if entry.get("id") == plugin_id:
                matches.append((idx, entry))
    if not matches:
        raise MarketError(f"在已刷新市场索引中找不到插件 {plugin_id}（可先执行 market refresh）")
    if len(matches) > 1 and not market_id:
        source_ids = ", ".join(m[0]["market_id"] for m in matches)
        raise MarketError(f"插件 {plugin_id} 同时存在于多个市场（{source_ids}），请显式指定 --market")
    return matches[0]


def preview_install(
    paths: plugin_store.PluginPaths,
    target: str,
    *,
    market_id: str = "",
    covey_version: str = DEFAULT_COVEY_VERSION,
    include_official: bool = True,
    extra_indexes: list[dict[str, Any]] | None = None,
    preserve_origin: bool = True,
) -> dict[str, Any]:
    """Step 1 (side-effect free): download/verify SHA-256, unpack to staging, verify manifest and compute diff."""
    plugin_store.ensure_layout(paths)
    cleanup_expired_previews(paths)

    plan_id = f"preview-{secrets.token_hex(12)}"
    stage_root = paths.staging_dir / plan_id
    pkg_dir = stage_root / "package"
    ensure_private_dir(stage_root)
    ensure_private_dir(pkg_dir)

    target_path = Path(target).expanduser()
    is_local = target_path.exists()
    index_manifest: plugin_manifest.Manifest | None = None
    origin_market_id = ""
    trust_tier = "local"
    pkg_sha256 = ""

    try:
        if is_local:
            if target_path.is_dir():
                pkg_sha256 = _copy_local_dir(target_path, pkg_dir)
            elif target_path.is_file():
                raw_archive = target_path.read_bytes()
                if len(raw_archive) > MAX_PACKAGE_BYTES:
                    raise MarketError(f"本地安装包超过上限 {MAX_PACKAGE_BYTES} 字节")
                pkg_sha256 = hashlib.sha256(raw_archive).hexdigest()
                safe_extract_archive(target_path, pkg_dir)
            else:
                raise MarketError(f"不支持的本地路径: {target}")
        else:
            existing = plugin_store.get_installed(paths, target) if plugin_manifest.validate_plugin_id(target) else None
            effective_market = market_id
            if existing is not None and existing.get("origin_market_id"):
                locked_market = str(existing["origin_market_id"])
                if effective_market and effective_market != locked_market:
                    raise MarketError(
                        f"插件 {target} 已锁定来源市场 {locked_market}，禁止从其他市场 {effective_market} 跨源升级"
                    )
                effective_market = locked_market

            idx, entry = _find_market_entry(paths, target, effective_market, include_official, extra_indexes=extra_indexes)
            origin_market_id = str(idx["market_id"])
            trust_tier = str(idx.get("trust_tier", "custom"))
            index_manifest = plugin_manifest.parse_manifest_dict(entry["manifest"], allow_core_hook=False)
            pkg = _select_package(entry["packages"], current_platform())
            resolved_pkg_url = resolve_package_url(str(pkg["url"]), str(idx.get("source_url", "")))
            # Never forward private market auth token to package download URLs.
            archive_bytes = _stream_fetch_bytes(
                resolved_pkg_url,
                max_bytes=min(MAX_PACKAGE_BYTES, int(pkg["size_bytes"]) + 1024),
                timeout=60,
                auth_token="",
            )
            actual_sha = hashlib.sha256(archive_bytes).hexdigest()
            if actual_sha != pkg["sha256"]:
                raise MarketError(
                    f"安装包 SHA-256 校验失败：期望 {pkg['sha256'][:12]}…，实际 {actual_sha[:12]}…"
                )
            pkg_sha256 = actual_sha
            suffix = ".zip" if urlsplit(resolved_pkg_url).path.lower().endswith(".zip") else ".tar.gz"
            archive_file = stage_root / f"download{suffix}"
            archive_file.write_bytes(archive_bytes)
            try:
                safe_extract_archive(archive_file, pkg_dir)
            finally:
                archive_file.unlink(missing_ok=True)

        pkg_manifest = plugin_manifest.load_manifest(pkg_dir, allow_core_hook=False)
        if index_manifest is not None:
            mismatches = plugin_manifest.manifest_matches_index(pkg_manifest, index_manifest)
            if mismatches:
                raise MarketError("包内 covey-plugin.json 与市场索引不一致：" + "；".join(mismatches))

        compat_issues = [*plugin_manifest.check_compatibility(pkg_manifest, covey_version=covey_version),
                         *gateways.manifest_problems(pkg_manifest)]
        if compat_issues:
            raise MarketError("；".join(compat_issues))

        existing = plugin_store.get_installed(paths, pkg_manifest.id)
        is_upgrade = existing is not None
        previous_version = str(existing.get("current_version", "")) if existing is not None else ""
        origin_preserved = False
        plan_source = trust_tier
        if is_local:
            try:
                origin_market_id, plan_source, origin_preserved = plugin_store.resolve_local_origin(
                    existing,
                    requested_market_id=market_id,
                    preserve_existing=preserve_origin,
                )
            except ValueError as exc:
                raise MarketError(str(exc)) from exc
            if origin_market_id and plan_source == "local":
                matched_mkt = next(
                    (m for m in configured_markets(paths, include_official=include_official) if m.get("id") == origin_market_id),
                    None,
                )
                if matched_mkt is not None:
                    plan_source = str(matched_mkt.get("trust_tier") or "local")
        elif is_upgrade and existing is not None:
            locked_origin = str(existing.get("origin_market_id", ""))
            if locked_origin and locked_origin != origin_market_id:
                raise MarketError(f"插件 {pkg_manifest.id} 已锁定市场源 {locked_origin}，拒绝跨源升级")

        old_manifest: plugin_manifest.Manifest | None = None
        old_perms: dict[str, Any] | None = None
        config_conflicts: list[str] = []
        config_pruned: list[str] = []
        if is_upgrade and previous_version:
            old_dir = paths.plugin_version_dir(pkg_manifest.id, previous_version)
            if (old_dir / plugin_manifest.MANIFEST_FILENAME).is_file():
                try:
                    old_manifest = plugin_manifest.load_manifest(old_dir)
                    old_perms = old_manifest.permissions.to_dict()
                except plugin_manifest.ManifestError:
                    old_manifest = None
                    old_perms = None
            old_cfg = plugin_store.read_config(paths, pkg_manifest.id)
            config_conflicts = plugin_schema.check_saved(old_cfg, pkg_manifest.configuration())
            if config_conflicts:
                raise MarketError("现有配置与新版 Schema 不兼容，已阻止升级：" + "；".join(config_conflicts))
            _, pruned_entries = plugin_schema.prune_undeclared(old_cfg, pkg_manifest.configuration())
            config_pruned = [".".join(entry["path"]) for entry in pruned_entries]

        perm_diff = plugin_manifest.diff_permissions(
            old_perms,
            pkg_manifest.permissions.to_dict(),
            old_workbench=old_manifest.workbench if old_manifest is not None else None,
            new_workbench=pkg_manifest.workbench,
        )
        cmd_diff = diff_manifest_commands(old_manifest, pkg_manifest)
        perm_diff["commands_changed"] = cmd_diff["changed"]
        perm_diff["command_changes"] = cmd_diff["changes"]
        perm_diff["command_summary"] = cmd_diff["summary"]
        plan_warnings = list(pkg_manifest.warnings)
        if origin_preserved:
            plan_warnings.append(
                f"本地安装将保留原市场源 {origin_market_id}，后续仍可接收同源更新（如需解除绑定请传 --market local）"
            )
        elif is_local and existing is not None and str(existing.get("origin_market_id", "")).strip():
            plan_warnings.append(
                f"已解除原市场源 {existing['origin_market_id']} 绑定，后续将不再接收该市场更新"
            )
        if config_pruned:
            shown = "、".join(config_pruned[:4]) + (" 等" if len(config_pruned) > 4 else "")
            plan_warnings.insert(
                0,
                f"新版不再使用 {len(config_pruned)} 个旧配置项（{shown}），升级时会清掉，回滚到 v{previous_version} 时原样恢复",
            )
        if cmd_diff["changed"]:
            perm_diff["expanded"] = True
            existing_summary = set(perm_diff.get("added_summary") or ())
            for line in cmd_diff["summary"]:
                if line not in existing_summary:
                    perm_diff["added_summary"].append(line)
                    existing_summary.add(line)
            plan_warnings.append("新版变更了插件执行命令或启动参数，请复核差异后再确认升级")

        requires_risk_ack = bool(
            (not pkg_manifest.official_protocol)
            or perm_diff["expanded"]
            or cmd_diff["changed"]
            or trust_tier in ("custom", "local")
        )
        now_ts = time.time()
        expires_ts = now_ts + PREVIEW_TTL_SECONDS
        expires_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(expires_ts))
        hash_input = json.dumps(
            {
                "plugin_id": pkg_manifest.id,
                "version": pkg_manifest.version,
                "sha256": pkg_sha256,
                "permissions_digest": pkg_manifest.permissions_digest,
                "is_upgrade": is_upgrade,
                "expires_at": expires_at,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        plan_hash = hashlib.sha256(hash_input).hexdigest()

        plan = {
            "plan_id": plan_id,
            "plan_hash": plan_hash,
            "plugin_id": pkg_manifest.id,
            "name": pkg_manifest.name,
            "version": pkg_manifest.version,
            "is_upgrade": is_upgrade,
            "previous_version": previous_version,
            "origin_market_id": origin_market_id,
            "origin_preserved": origin_preserved,
            "source": plan_source,
            "trust_tier": trust_tier,
            "sha256": pkg_sha256,
            "official_protocol": pkg_manifest.official_protocol,
            "risk_notice": pkg_manifest.risk_notice,
            "requires_risk_ack": requires_risk_ack,
            "permissions": pkg_manifest.permissions.to_dict(),
            "permissions_digest": pkg_manifest.permissions_digest,
            "permissions_diff": perm_diff,
            "command_diff": cmd_diff,
            "config_conflicts": config_conflicts,
            "config_pruned": config_pruned,
            "requires_restart": False,
            "requires_login_after_install": bool(pkg_manifest.auth and pkg_manifest.auth.requires_login_after_install),
            "runtime_kind": pkg_manifest.runtime.kind if pkg_manifest.runtime is not None else "declarative",
            "activation": pkg_manifest.runtime.activation if pkg_manifest.runtime is not None else "declarative",
            "warnings": plan_warnings,
            "created_at": utc_now_iso(),
            "expires_at": expires_at,
            "expires_at_ts": expires_ts,
        }
        write_json(stage_root / "plan.json", plan, ensure_ascii=False, indent=2)
        return plan
    except BaseException:
        shutil.rmtree(stage_root, ignore_errors=True)
        raise


def _prepare_runtime(install_root: Path, pkg_dir: Path, manifest: plugin_manifest.Manifest) -> str:
    """Prepare isolated runtime environment (venv / executable bit / frozen node deps); return venv dir name."""
    rt = manifest.runtime
    if rt is None:
        return ""
    if rt.kind == "binary":
        entry_rel = rt.entry[0]
        entry_path = (pkg_dir / entry_rel).resolve()
        if entry_path.is_relative_to(pkg_dir.resolve()) and entry_path.is_file():
            os.chmod(entry_path, 0o700)
        return ""

    if rt.kind == "node_cli":
        node_bin = shutil.which("node")
        if not node_bin:
            raise MarketError("未找到 node 运行时，无法安装 node_cli 插件")
        if (pkg_dir / "package-lock.json").is_file():
            npm_bin = shutil.which("npm")
            if not npm_bin:
                raise MarketError("未找到 npm，无法安装 node_cli 插件冻结依赖")
            done = subprocess.run(
                [npm_bin, "ci", "--ignore-scripts"],
                cwd=str(pkg_dir),
                capture_output=True,
                text=True,
                timeout=VENV_INSTALL_TIMEOUT,
            )
            if done.returncode != 0:
                msg = done.stderr.strip()
                raise MarketError(f"npm ci 出错: {msg[:240]}…" if len(msg) > 240 else f"npm ci 出错: {msg}")
        return ""

    if rt.kind == "python_venv":
        req_bytes = b""
        req_file: Path | None = None
        if rt.requirements:
            req_file = (pkg_dir / rt.requirements).resolve()
            if not req_file.is_relative_to(pkg_dir.resolve()) or not req_file.is_file():
                raise MarketError(f"找不到声明的依赖清单: {rt.requirements}")
            req_bytes = req_file.read_bytes()
        has_deps = any(
            line.strip() and not line.strip().startswith("#")
            for line in req_bytes.decode("utf-8", errors="replace").splitlines()
        )
        if not has_deps and "${plugin_venv}" not in manifest.raw_json:
            return ""
        req_sha12 = hashlib.sha256(req_bytes).hexdigest()[:12]
        venv_name = f"venv-{req_sha12}"
        venv_dir = install_root / venv_name
        # Only a build that ran to the end leaves the marker. A venv cut short by a pip timeout or a Bridge restart
        # already has ``bin/python`` but not all its packages: it is rebuilt from scratch, never reused.
        if (venv_dir / VENV_READY_MARKER).is_file() and (venv_dir / "bin" / "python").is_file():
            return venv_name

        ensure_private_dir(install_root)
        if venv_dir.exists():
            shutil.rmtree(venv_dir)
        try:
            _build_venv(venv_dir, req_file if req_bytes.strip() else None)
            (venv_dir / VENV_READY_MARKER).write_text(req_sha12 + "\n", encoding="utf-8")
        except BaseException:
            shutil.rmtree(venv_dir, ignore_errors=True)
            raise
        os.chmod(venv_dir, 0o700)
        return venv_name
    return ""


def _run_venv_step(argv: list[str], label: str) -> None:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=VENV_INSTALL_TIMEOUT)
    except subprocess.TimeoutExpired as exc:
        raise MarketError(f"{label}：{VENV_INSTALL_TIMEOUT} 秒内没有跑完") from exc
    if done.returncode != 0:
        msg = done.stderr.strip()
        raise MarketError(f"{label}: {msg[:240]}…" if len(msg) > 240 else f"{label}: {msg}")


def _build_venv(venv_dir: Path, req_file: Path | None) -> None:
    """Create ``venv_dir`` and install ``req_file`` into it, with ``uv`` when it is on PATH, else ``venv`` and ``pip``."""
    uv_bin = shutil.which("uv")
    if uv_bin:
        _run_venv_step([uv_bin, "venv", "--python", sys.executable, str(venv_dir)], "创建独立 venv 出错")
        if req_file is not None:
            _run_venv_step(
                [uv_bin, "pip", "install", "--python", str(venv_dir / "bin" / "python"), "-r", str(req_file)],
                "安装插件 Python 依赖失败",
            )
        return
    _run_venv_step([sys.executable, "-m", "venv", str(venv_dir)], "创建独立 venv 出错")
    if req_file is not None:
        _run_venv_step([str(venv_dir / "bin" / "pip"), "install", "-r", str(req_file)], "安装插件 Python 依赖失败")


def _prune_old_versions(install_root: Path, keep_versions: set[str], keep_venvs: set[str]) -> None:
    if not install_root.is_dir():
        return
    for child in sorted(install_root.iterdir()):
        if child.name.startswith("venv-"):
            if child.name not in keep_venvs:
                shutil.rmtree(child, ignore_errors=True)
        elif child.name not in keep_versions:
            shutil.rmtree(child, ignore_errors=True)


def commit_install(
    paths: plugin_store.PluginPaths,
    plan_id: str,
    plan_hash: str,
    *,
    risk_acknowledged: bool = False,
    enable_after: bool = True,
    install_deps: bool = True,
) -> dict[str, Any]:
    """Step 2: verify ``plan_hash`` and risk ack, prepare runtime, place atomically and update ``registry.json``."""
    stage_root = (paths.staging_dir / plan_id).resolve()
    if not stage_root.is_relative_to(paths.staging_dir.resolve()) or not stage_root.is_dir():
        raise MarketError(f"预览计划不存在或已过期: {plan_id}")
    plan = read_object(stage_root / "plan.json")
    if not plan or plan.get("plan_hash") != plan_hash:
        raise MarketError("安装计划哈希校验不匹配，请重新预览确认")
    if time.time() >= float(plan.get("expires_at_ts", 0)):
        shutil.rmtree(stage_root, ignore_errors=True)
        raise MarketError("安装预览已超过 10 分钟有效期，请重新预览")
    if plan.get("requires_risk_ack") and not risk_acknowledged:
        raise MarketError("该操作涉及非官方协议、第三方来源、权限扩张或执行命令变更，必须显式确认风险后才能继续")

    pkg_dir = stage_root / "package"
    manifest = plugin_manifest.load_manifest(pkg_dir, allow_core_hook=False)
    plugin_id = manifest.id
    version = manifest.version
    install_root = paths.plugin_install_root(plugin_id)
    ensure_private_dir(install_root)

    venv_name = _prepare_runtime(install_root, pkg_dir, manifest) if install_deps else ""
    (pkg_dir / ".sha256-verified").write_text(str(plan["sha256"]) + "\n", encoding="utf-8")

    dest_version_dir = paths.plugin_version_dir(plugin_id, version)
    if dest_version_dir.exists():
        shutil.rmtree(dest_version_dir)
    os.replace(pkg_dir, dest_version_dir)

    existing = plugin_store.get_installed(paths, plugin_id)
    prev_version = ""
    prev_origin = ""
    prev_source = ""
    prev_digest = ""
    prev_venv = ""
    prev_sha256 = ""
    installed_at = utc_now_iso()
    skipped_versions: list[str] = []
    # Saved settings the new schema no longer declares are dropped at the switch; the removed entries are kept in
    # the registry record (``pruned_config``) so a one-step rollback can put them back.
    pruned_now: list[dict[str, Any]] = []
    pruned_config: list[dict[str, Any]] = []
    if existing is not None:
        installed_at = str(existing.get("installed_at", installed_at))
        skipped_versions = [v for v in (existing.get("skipped_versions") or ()) if v != version]
        _, pruned_now = plugin_schema.prune_undeclared(plugin_store.read_config(paths, plugin_id), manifest.configuration())
        old_ver = str(existing.get("current_version", ""))
        if old_ver and old_ver != version:
            prev_version = old_ver
            prev_origin = str(existing.get("origin_market_id", ""))
            prev_source = str(existing.get("source", ""))
            prev_digest = str(existing.get("permissions_digest", ""))
            prev_venv = str(existing.get("venv_name", ""))
            prev_sha256 = str(existing.get("package_sha256", ""))
            pruned_config = pruned_now
        else:
            prev_version = str(existing.get("previous_version", ""))
            prev_origin = str(existing.get("previous_origin_market_id", ""))
            prev_source = str(existing.get("previous_source", ""))
            prev_digest = str(existing.get("previous_permissions_digest", ""))
            prev_venv = str(existing.get("previous_venv_name", ""))
            prev_sha256 = str(existing.get("previous_package_sha256", ""))
            pruned_config = [*(existing.get("pruned_config") or ()), *pruned_now]

    needs_login = bool(manifest.auth and manifest.auth.requires_login_after_install)
    record = {
        "id": plugin_id,
        "name": manifest.name,
        "current_version": version,
        "previous_version": prev_version,
        "origin_market_id": str(plan.get("origin_market_id", "")),
        "previous_origin_market_id": prev_origin,
        "source": str(plan.get("source", "local")),
        "previous_source": prev_source,
        "enabled": bool(enable_after),
        "installed_at": installed_at,
        "permissions_digest": manifest.permissions_digest,
        "previous_permissions_digest": prev_digest,
        "venv_name": venv_name,
        "previous_venv_name": prev_venv,
        # A same-version reinstall changes only this (or ``venv_name``): the supervisor restarts on it.
        "package_sha256": str(plan["sha256"]),
        "previous_package_sha256": prev_sha256,
        "skipped_versions": skipped_versions,
        "runtime_kind": manifest.runtime.kind if manifest.runtime is not None else "declarative",
        "activation": manifest.runtime.activation if manifest.runtime is not None else "declarative",
        "official_protocol": manifest.official_protocol,
        "pruned_config": pruned_config,
    }
    # The registry keeps the backup before the config loses those keys, so a crash in between never loses them.
    saved = plugin_store.upsert_installed(paths, plugin_id, record)
    if pruned_now:
        new_schema = manifest.configuration()
        plugin_store.update_config(paths, plugin_id, lambda current: plugin_schema.prune_undeclared(current, new_schema)[0])

    # Keep only {current_version, previous_version} and their referenced venvs.
    keep_versions = {v for v in (version, prev_version) if v}
    keep_venvs = {v for v in (venv_name, prev_venv) if v}
    _prune_old_versions(install_root, keep_versions, keep_venvs)

    # Seed defaults on fresh install without clobbering existing config.
    if existing is None and manifest.configuration() is not None and not paths.plugin_config_file(plugin_id).exists():
        defaults = plugin_schema.extract_defaults(manifest.configuration())
        if defaults:
            plugin_store.write_config(paths, plugin_id, defaults)

    plugin_store.rebuild_active_skills(paths)
    shutil.rmtree(stage_root, ignore_errors=True)
    return {
        "ok": True,
        "plugin_id": plugin_id,
        "version": version,
        "previous_version": prev_version,
        "origin_market_id": saved["origin_market_id"],
        "origin_preserved": bool(plan.get("origin_preserved", False)),
        "record": saved,
        "next_action": "auth" if needs_login else "",
        "config_pruned": [".".join(entry["path"]) for entry in pruned_now],
    }


# --- Single-step rollback ---


def rollback_plugin(paths: plugin_store.PluginPaths, plugin_id: str,
                    record_bad_version: bool = False) -> dict[str, Any]:
    """Roll back ``plugin_id`` one step to ``previous_version``, restoring origin market, permissions digest and the
    saved settings the upgrade pruned."""
    existing = plugin_store.get_installed(paths, plugin_id)
    if existing is None:
        raise MarketError(f"未安装插件: {plugin_id}")
    prev_version = str(existing.get("previous_version", "")).strip()
    if not prev_version:
        raise MarketError(f"插件 {plugin_id} 没有可回滚的上一版本")
    prev_dir = paths.plugin_version_dir(plugin_id, prev_version)
    if not (prev_dir / plugin_manifest.MANIFEST_FILENAME).is_file():
        raise MarketError(f"上一版本目录已缺失或损坏: {prev_version}")

    bad_version = str(existing.get("current_version", ""))
    prev_manifest = plugin_manifest.load_manifest(prev_dir, allow_core_hook=False)
    skipped = list(existing.get("skipped_versions") or ())
    if record_bad_version and bad_version and bad_version not in skipped:
        skipped.append(bad_version)

    # Put back the settings the upgrade pruned before the registry forgets them, so a failure here leaves the
    # backup in place for the next try.
    pruned_config = list(existing.get("pruned_config") or ())
    if pruned_config:
        plugin_store.update_config(paths, plugin_id, lambda current: plugin_schema.restore_pruned(current, pruned_config))

    restored = dict(existing)
    restored["pruned_config"] = []
    restored["current_version"] = prev_version
    restored["previous_version"] = ""
    restored["origin_market_id"] = str(existing.get("previous_origin_market_id", existing.get("origin_market_id", "")))
    restored["previous_origin_market_id"] = ""
    if existing.get("previous_source"):
        restored["source"] = str(existing["previous_source"])
    restored["previous_source"] = ""
    restored["permissions_digest"] = str(existing.get("previous_permissions_digest") or prev_manifest.permissions_digest)
    restored["previous_permissions_digest"] = ""
    restored["venv_name"] = str(existing.get("previous_venv_name", ""))
    restored["previous_venv_name"] = ""
    restored["package_sha256"] = str(existing.get("previous_package_sha256", ""))
    restored["previous_package_sha256"] = ""
    restored["skipped_versions"] = skipped
    restored["name"] = prev_manifest.name
    restored["official_protocol"] = prev_manifest.official_protocol
    # How the supervisor runs it follows the version: an upgrade that moved it to on_startup (or to a declarative
    # package) must not leave the rolled-back version started the new way.
    restored["runtime_kind"] = prev_manifest.runtime.kind if prev_manifest.runtime is not None else "declarative"
    restored["activation"] = prev_manifest.runtime.activation if prev_manifest.runtime is not None else "declarative"
    saved = plugin_store.upsert_installed(paths, plugin_id, restored)
    plugin_store.rebuild_active_skills(paths)
    return {
        "ok": True,
        "plugin_id": plugin_id,
        "rolled_back_from": bad_version,
        "current_version": prev_version,
        "skipped_versions": skipped,
        "record": saved,
        "config_restored": [".".join(entry["path"]) for entry in pruned_config],
    }


# --- Two-phase uninstall (mandatory secret shred + crash recovery) ---


def check_uninstall_blockers(paths: plugin_store.PluginPaths, plugin_id: str) -> list[str]:
    """Return blocking dependent plugins if ``plugin_id`` owns a connection still shared with others."""
    installed = set(plugin_store.read_registry(paths))
    owned, _ = plugin_store.connections_for_plugin(paths, plugin_id)
    blockers: list[str] = []
    for conn in owned:
        dependents = [p for p in (conn.get("shared_with") or ()) if p in installed and p != plugin_id]
        if dependents:
            blockers.append(
                f"账号连接 {conn['id']} 仍被已装插件 {', '.join(dependents)} 共享，请先卸载或解绑依赖插件"
            )
    return blockers


def prepare_uninstall(paths: plugin_store.PluginPaths, plugin_id: str, keep_data: bool = True) -> Path:
    """Phase 1 of uninstall: check connection blockers, write ``uninstall.json`` and stage installed tree."""
    existing = plugin_store.get_installed(paths, plugin_id)
    if existing is None:
        raise MarketError(f"未安装插件: {plugin_id}")
    blockers = check_uninstall_blockers(paths, plugin_id)
    if blockers:
        raise MarketError("；".join(blockers))

    plugin_store.ensure_layout(paths)
    owned, shared = plugin_store.connections_for_plugin(paths, plugin_id)
    stage_dir = paths.staging_dir / f"uninstall-{plugin_id}-{int(time.time() * 1000)}"
    ensure_private_dir(stage_dir)
    install_root = paths.plugin_install_root(plugin_id)
    marker = {
        "plugin_id": plugin_id,
        "keep_data": bool(keep_data),
        "stage": "prepared",
        "installed_dir": str(install_root),
        "secret_file": str(paths.plugin_secret_file(plugin_id)),
        "owned_connections": [c["id"] for c in owned],
        "shared_connections": [c["id"] for c in shared],
        "created_at": utc_now_iso(),
    }
    write_json(stage_dir / "uninstall.json", marker, ensure_ascii=False, indent=2)
    if install_root.exists():
        os.replace(install_root, stage_dir / "installed")
    return stage_dir


def commit_uninstall(paths: plugin_store.PluginPaths, stage_dir: Path) -> dict[str, Any]:
    """Phase 2 of uninstall: remove registry entry, shred all owned secrets unconditionally, clean staging."""
    marker_path = stage_dir / "uninstall.json"
    try:
        marker = read_for_write(marker_path, expect=dict)
    except OSError as exc:
        raise MarketError(f"卸载暂存标记损坏: {exc}") from exc
    if not marker or not marker.get("plugin_id"):
        raise MarketError(f"卸载暂存标记损坏: {stage_dir}")
    plugin_id = str(marker["plugin_id"])
    keep_data = bool(marker.get("keep_data", True))

    # The decision is saved before anything is deleted: a crash from here on finishes the uninstall at the next
    # start (``reconcile_uninstalls``) instead of moving the code back without a registry entry or secrets.
    marker["stage"] = "committed"
    marker["committed_at"] = utc_now_iso()
    write_json(marker_path, marker, ensure_ascii=False, indent=2)

    plugin_store.remove_installed(paths, plugin_id)
    # Mandatory secret purge regardless of keep_data.
    secrets_cleared = plugin_secrets.shred_plugin_secrets(paths, plugin_id)
    for conn_id in marker.get("shared_connections") or ():
        plugin_store.unshare_connection(paths, str(conn_id), plugin_id)
    for conn_id in marker.get("owned_connections") or ():
        plugin_secrets.shred_connection_secrets(paths, str(conn_id))
        plugin_store.remove_connection(paths, str(conn_id))

    shutil.rmtree(stage_dir, ignore_errors=True)
    if not keep_data:
        shutil.rmtree(paths.plugin_data_dir(plugin_id), ignore_errors=True)
        plugin_store.delete_config(paths, plugin_id)

    plugin_store.rebuild_active_skills(paths)
    return {
        "ok": True,
        "plugin_id": plugin_id,
        "keep_data": keep_data,
        "secrets_cleared": secrets_cleared,
    }


def uninstall_plugin(paths: plugin_store.PluginPaths, plugin_id: str, keep_data: bool = True) -> dict[str, Any]:
    """Execute full two-phase uninstall for ``plugin_id``."""
    stage_dir = prepare_uninstall(paths, plugin_id, keep_data=keep_data)
    return commit_uninstall(paths, stage_dir)


def reconcile_uninstalls(paths: plugin_store.PluginPaths) -> list[dict[str, Any]]:
    """Recover interrupted two-phase uninstalls left in ``staging/uninstall-*`` on startup."""
    if not paths.staging_dir.is_dir():
        return []
    actions: list[dict[str, Any]] = []
    for child in sorted(paths.staging_dir.iterdir()):
        if not child.name.startswith("uninstall-") or not child.is_dir():
            continue
        marker = read_object(child / "uninstall.json")
        plugin_id = str(marker.get("plugin_id", ""))
        stage = str(marker.get("stage", ""))
        if not plugin_id:
            shutil.rmtree(child, ignore_errors=True)
            continue
        if stage == "committed":
            plugin_store.remove_installed(paths, plugin_id)
            plugin_secrets.shred_plugin_secrets(paths, plugin_id)
            for conn_id in marker.get("shared_connections") or ():
                plugin_store.unshare_connection(paths, str(conn_id), plugin_id)
            for conn_id in marker.get("owned_connections") or ():
                plugin_secrets.shred_connection_secrets(paths, str(conn_id))
                plugin_store.remove_connection(paths, str(conn_id))
            if not bool(marker.get("keep_data", True)):
                shutil.rmtree(paths.plugin_data_dir(plugin_id), ignore_errors=True)
                plugin_store.delete_config(paths, plugin_id)
            shutil.rmtree(child, ignore_errors=True)
            actions.append({"plugin_id": plugin_id, "action": "completed_cleanup"})
        elif stage == "prepared":
            staged_installed = child / "installed"
            target = paths.plugin_install_root(plugin_id)
            if staged_installed.exists() and not target.exists():
                ensure_private_dir(target.parent)
                os.replace(staged_installed, target)
            shutil.rmtree(child, ignore_errors=True)
            actions.append({"plugin_id": plugin_id, "action": "restored_prepared"})
    if actions:
        plugin_store.rebuild_active_skills(paths)
    return actions
