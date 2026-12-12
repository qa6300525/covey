#!/usr/bin/env python3
"""Package Covey v1 plugins into deterministic ``.tar.gz`` archives and generate ``covey-plugins.json``.

Standard library only. Validates every plugin's ``covey-plugin.json`` against ``covey.core.plugin_manifest``,
builds reproducible symlink-free ``.tar.gz`` archives, computes SHA-256 digests and byte sizes, verifies
round-trip extraction plus 11-field index-to-package manifest equality, and writes or updates a v1 static
market index ready for official publication or local ``file://`` one-click installation tests.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
from typing import Any
from urllib.parse import unquote, urlsplit

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from covey.core import plugin_manifest, plugin_market  # noqa: E402
from covey.core.state import utc_now_iso  # noqa: E402

SKIP_DIR_NAMES = frozenset({".git", "__pycache__", ".venv", "venv", "node_modules", ".pytest_cache", ".mypy_cache"})
SKIP_FILE_SUFFIXES = frozenset({".pyc", ".pyo"})
# What a plugin's own folder keeps for its repository and never ships: its isolated tests and the market's listing data
# (the market index is built from it). Only at the plugin's top level: a ``tests`` folder deeper down is the plugin's own.
SKIP_ROOT_DIRS = frozenset({"tests"})
SKIP_ROOT_FILES = frozenset({"market-meta.json"})


@dataclass(frozen=True)
class PackedPlugin:
    """Result of packaging and verifying one v1 plugin directory."""

    plugin_id: str
    version: str
    archive_path: Path
    sha256: str
    size_bytes: int
    manifest_raw_json: str

    def manifest_dict(self) -> dict[str, Any]:
        return json.loads(self.manifest_raw_json)


def _collect_source_files(plugin_dir: Path) -> list[tuple[Path, Path]]:
    root = plugin_dir.resolve()
    if not root.is_dir():
        raise ValueError(f"插件源目录不存在: {plugin_dir}")
    collected: list[tuple[Path, Path]] = []
    total_bytes = 0
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        at_top = current == root
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIR_NAMES and not d.startswith(".")
                             and not (at_top and d in SKIP_ROOT_DIRS))
        for dname in dirnames:
            if (current / dname).is_symlink():
                raise ValueError(f"插件目录禁止包含符号链接目录: {current / dname}")
        for fname in sorted(filenames):
            if fname.startswith(".") or Path(fname).suffix.lower() in SKIP_FILE_SUFFIXES or (at_top and fname in SKIP_ROOT_FILES):
                continue
            fpath = current / fname
            if fpath.is_symlink():
                raise ValueError(f"插件目录禁止包含符号链接文件: {fpath.name}")
            if not fpath.is_file():
                raise ValueError(f"插件目录包含非法特殊节点: {fpath.name}")
            size = fpath.stat().st_size
            total_bytes += size
            if total_bytes > plugin_market.MAX_UNPACKED_BYTES:
                raise ValueError(f"插件文件总大小超过上限 {plugin_market.MAX_UNPACKED_BYTES} 字节")
            rel = fpath.relative_to(root)
            collected.append((fpath, rel))
            if len(collected) > plugin_market.MAX_ARCHIVE_MEMBERS:
                raise ValueError(f"插件文件数超过上限 {plugin_market.MAX_ARCHIVE_MEMBERS}")
    collected.sort(key=lambda pair: pair[1].as_posix())
    return collected


def _write_reproducible_tar_gz(archive_path: Path, top_folder: str, files: list[tuple[Path, Path]]) -> tuple[str, int]:
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w", format=tarfile.PAX_FORMAT) as tf:
        for fpath, rel in files:
            raw = fpath.read_bytes()
            info = tarfile.TarInfo(name=f"{top_folder}/{rel.as_posix()}")
            info.size = len(raw)
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mode = 0o755 if os.access(fpath, os.X_OK) else 0o644
            tf.addfile(info, io.BytesIO(raw))

    gz_buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=gz_buf, compresslevel=9, mtime=0) as gz:
        gz.write(tar_buf.getvalue())
    archive_bytes = gz_buf.getvalue()
    if len(archive_bytes) > plugin_market.MAX_PACKAGE_BYTES:
        raise ValueError(f"打包后压缩包大小超过上限 {plugin_market.MAX_PACKAGE_BYTES} 字节")

    archive_path.parent.mkdir(parents=True, exist_ok=True)
    archive_path.write_bytes(archive_bytes)
    return hashlib.sha256(archive_bytes).hexdigest(), len(archive_bytes)


def pack_plugin_dir(plugin_dir: Path, out_dir: Path) -> PackedPlugin:
    """Validate, pack, and round-trip verify one Covey v1 plugin directory."""
    src = Path(plugin_dir).resolve()
    manifest_file = src / plugin_manifest.MANIFEST_FILENAME
    if not manifest_file.is_file():
        raise ValueError(f"找不到插件清单 {plugin_manifest.MANIFEST_FILENAME}: {src}")

    raw_bytes = manifest_file.read_bytes()
    parsed = plugin_manifest.parse_manifest_bytes(raw_bytes, allow_core_hook=False)
    files = _collect_source_files(src)

    top_folder = f"{parsed.id}-{parsed.version}"
    archive_path = Path(out_dir).resolve() / f"{top_folder}.tar.gz"
    sha256, size_bytes = _write_reproducible_tar_gz(archive_path, top_folder, files)

    # Round-trip verification via plugin_market.safe_extract_archive and 11-field index equality check.
    with tempfile.TemporaryDirectory(prefix="covey-pack-verify-") as tmp:
        unpacked_dir = plugin_market.safe_extract_archive(archive_path, Path(tmp) / "unpacked")
        unpacked_manifest = plugin_manifest.load_manifest(unpacked_dir, allow_core_hook=False)
        mismatches = plugin_manifest.manifest_matches_index(unpacked_manifest, parsed)
        if mismatches:
            raise ValueError("打包自检发现 11 字段清单不一致: " + "；".join(mismatches))

    return PackedPlugin(
        plugin_id=parsed.id,
        version=parsed.version,
        archive_path=archive_path,
        sha256=sha256,
        size_bytes=size_bytes,
        manifest_raw_json=raw_bytes.decode("utf-8"),
    )


def _infer_category(manifest_dict: dict[str, Any]) -> str:
    contributes = manifest_dict.get("contributes")
    if isinstance(contributes, dict):
        if contributes.get("channel") is not None:
            return "channel"
        if contributes.get("connector") is not None:
            return "connector"
    return "tool"


def build_market_index(
    packed: list[PackedPlugin],
    *,
    market_id: str = plugin_market.OFFICIAL_MARKET_ID,
    market_name: str = plugin_market.OFFICIAL_MARKET_NAME,
    trust_tier: str = "official",
    base_url: str = "",
    platforms: list[str] | tuple[str, ...] = ("any",),
    category_overrides: dict[str, str] | None = None,
    tags_map: dict[str, list[str]] | None = None,
    featured_ids: set[str] | frozenset[str] = frozenset(),
    existing_index: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Assemble and validate a v1 ``covey-plugins.json`` static index from ``packed`` plugins."""
    plat_list = [str(p).strip() for p in platforms if str(p).strip()] or ["any"]
    by_id: dict[str, dict[str, Any]] = {}
    if isinstance(existing_index, dict) and isinstance(existing_index.get("plugins"), list):
        for old in existing_index["plugins"]:
            if isinstance(old, dict) and isinstance(old.get("id"), str):
                by_id[old["id"]] = dict(old)

    clean_base = str(base_url or "").strip().rstrip("/")
    for item in packed:
        manifest_dict = item.manifest_dict()
        if clean_base == ".":
            pkg_url = item.archive_path.name
        elif clean_base:
            pkg_url = f"{clean_base}/{item.archive_path.name}"
        else:
            pkg_url = item.archive_path.resolve().as_uri()
        plugin_market.validate_package_url(pkg_url, allow_file=True, allow_bundled=True)
        cat = (category_overrides or {}).get(item.plugin_id) or _infer_category(manifest_dict)
        tag_list = list((tags_map or {}).get(item.plugin_id) or ())
        by_id[item.plugin_id] = {
            "id": item.plugin_id,
            "category": cat,
            "tags": tag_list,
            "featured": item.plugin_id in featured_ids,
            "manifest": manifest_dict,
            "packages": [
                {
                    "platforms": list(plat_list),
                    "url": pkg_url,
                    "sha256": item.sha256,
                    "size_bytes": item.size_bytes,
                }
            ],
        }

    index_obj = {
        "index_version": plugin_market.INDEX_VERSION,
        "market_id": market_id,
        "name": market_name,
        "trust_tier": trust_tier,
        "updated_at": utc_now_iso(),
        "plugins": [by_id[pid] for pid in sorted(by_id)],
    }
    encoded = (json.dumps(index_obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    plugin_market.parse_market_index(encoded, expected_market_id=market_id)
    return index_obj


def verify_index_against_packages(index_path: Path, package_dir: Path | None = None) -> list[str]:
    """Verify a ``covey-plugins.json`` file's schema, SHA-256 digests, and 11-field manifest match."""
    idx_resolved = Path(index_path).resolve()
    raw = idx_resolved.read_bytes()
    parsed = plugin_market.parse_market_index(raw)
    idx_uri = idx_resolved.as_uri()
    verified: list[str] = []
    for entry in parsed["plugins"]:
        pid = entry["id"]
        idx_manifest = plugin_manifest.parse_manifest_dict(entry["manifest"], allow_core_hook=False)
        for pkg in entry["packages"]:
            url = str(pkg["url"])
            parts = urlsplit(url)
            archive_file: Path | None = None
            if not parts.scheme:
                resolved_uri = plugin_market.resolve_package_url(url, idx_uri)
                rel_candidate = Path(unquote(urlsplit(resolved_uri).path))
                if rel_candidate.is_file():
                    archive_file = rel_candidate
            if archive_file is None and package_dir is not None:
                candidate = Path(package_dir) / Path(url.split("?", 1)[0]).name
                if candidate.is_file():
                    archive_file = candidate
            if archive_file is None and parts.scheme == "file":
                archive_file = Path(unquote(parts.path))
            if archive_file is None and parts.scheme == "bundled":
                archive_file = plugin_market.resolve_bundled_path(url)
            if archive_file is None or not archive_file.is_file():
                raise ValueError(f"找不到插件 {pid} 的安装包文件用于校验: {url}")
            blob = archive_file.read_bytes()
            actual_sha = hashlib.sha256(blob).hexdigest()
            if actual_sha != pkg["sha256"]:
                raise ValueError(f"插件 {pid} SHA-256 校验失败: 期望 {pkg['sha256'][:12]}… 实际 {actual_sha[:12]}…")
            if len(blob) != pkg["size_bytes"]:
                raise ValueError(f"插件 {pid} size_bytes 不一致: 期望 {pkg['size_bytes']} 实际 {len(blob)}")
            with tempfile.TemporaryDirectory(prefix="covey-idx-verify-") as tmp:
                unpacked = plugin_market.safe_extract_archive(archive_file, Path(tmp) / "pkg")
                pkg_manifest = plugin_manifest.load_manifest(unpacked, allow_core_hook=False)
                mismatches = plugin_manifest.manifest_matches_index(pkg_manifest, idx_manifest)
                if mismatches:
                    raise ValueError(f"插件 {pid} 11 字段校验未通过: " + "；".join(mismatches))
            verified.append(f"{pid}@{idx_manifest.version} ({actual_sha[:12]}…)")
    return verified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pack Covey v1 plugins and build covey-plugins.json static index")
    parser.add_argument("plugin_dirs", nargs="*", help="Plugin source directories containing covey-plugin.json")
    parser.add_argument("--out-dir", default="dist/plugins", help="Output directory for .tar.gz archives and index")
    parser.add_argument("--index-out", default="", help="Explicit path for covey-plugins.json (default: <out-dir>/covey-plugins.json)")
    parser.add_argument("--merge-index", default="", help="Existing covey-plugins.json to merge updated plugins into")
    parser.add_argument(
        "--base-url",
        default="",
        help="Base https://, file://, bundled:// or relative path prefix (e.g. packages) for package archives",
    )
    parser.add_argument("--market-id", default=plugin_market.OFFICIAL_MARKET_ID, help="Static index market_id")
    parser.add_argument("--market-name", default=plugin_market.OFFICIAL_MARKET_NAME, help="Display name of the market")
    parser.add_argument("--trust-tier", default="official", choices=plugin_market.TRUST_TIERS, help="Market trust tier")
    parser.add_argument("--platforms", default="any", help="Comma-separated platform tags (default: any)")
    parser.add_argument("--category", default="", help="Override category for packaged plugins")
    parser.add_argument("--tags", default="", help="Comma-separated tags applied to packaged plugins")
    parser.add_argument("--featured", action="store_true", help="Mark packaged plugins as featured")
    parser.add_argument("--verify-index", default="", help="Verify an existing covey-plugins.json against local packages")
    parser.add_argument("--packages-dir", default="", help="Local directory containing .tar.gz archives for --verify-index")
    args = parser.parse_args(argv)

    if args.verify_index:
        pkg_dir = Path(args.packages_dir).resolve() if args.packages_dir else None
        checked = verify_index_against_packages(Path(args.verify_index).resolve(), package_dir=pkg_dir)
        for line in checked:
            print(f"VERIFIED {line}")
        return 0

    if not args.plugin_dirs:
        parser.error("请至少提供一个插件目录（或使用 --verify-index）")

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    packed = [pack_plugin_dir(Path(raw), out_dir) for raw in args.plugin_dirs]

    existing: dict[str, Any] | None = None
    if args.merge_index:
        merge_path = Path(args.merge_index).resolve()
        if merge_path.is_file():
            existing = json.loads(merge_path.read_text(encoding="utf-8"))

    plat_list = [p.strip() for p in args.platforms.split(",") if p.strip()]
    tag_list = [t.strip() for t in args.tags.split(",") if t.strip()]
    cat_overrides = {item.plugin_id: args.category.strip() for item in packed} if args.category.strip() else {}
    tags_map = {item.plugin_id: tag_list for item in packed} if tag_list else {}
    featured_ids = {item.plugin_id for item in packed} if args.featured else set()

    index_obj = build_market_index(
        packed,
        market_id=args.market_id,
        market_name=args.market_name,
        trust_tier=args.trust_tier,
        base_url=args.base_url,
        platforms=plat_list,
        category_overrides=cat_overrides,
        tags_map=tags_map,
        featured_ids=featured_ids,
        existing_index=existing,
    )
    index_path = Path(args.index_out).resolve() if args.index_out else (out_dir / plugin_market.INDEX_FILENAME)
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index_obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    verified = verify_index_against_packages(index_path, package_dir=out_dir)
    for line in verified:
        print(f"PACKED {line}")
    print(f"INDEX {index_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
