"""Detect and archive legacy manual plugin copies and duplicate user-level skills into a reversible backup."""
from __future__ import annotations

import json
import logging
import os
import shutil
import time
from pathlib import Path
from typing import Any

from covey.core import extensions, plugin_manifest, plugin_store
from covey.core.process import paths_in_commands, paths_in_use
from covey.core.state import ensure_private_dir, utc_now_iso, write_json

LOG = logging.getLogger(__name__)

# Standard Harness user-level skill directories scanned for manual duplicates of plugin-managed skills.
SKILL_ROOTS = (
    ("claude", ".claude/skills"),
    ("codex", ".codex/skills"),
    ("gemini", ".gemini/skills"),
    ("agents", ".agents/skills"),
)
PLUGIN_MIGRATION_FILE = "legacy-migration.json"
EXTENSION_MIGRATION_FILE = "legacy-migrations.json"
# Home paths a migration declaration may never name, nor anything inside or above them: login keys and tokens, and
# the Harness homes holding their logins. A plugin's declaration is the plugin author's word, not the owner's.
PROTECTED_HOME_PATHS = (
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".netrc", ".git-credentials", ".pgpass", ".npmrc",
    ".pypirc", ".password-store", ".config/gcloud", ".config/gh", ".local/share/keyrings",
    ".claude", ".claude.json", ".codex", ".gemini", ".agents",
)


def _protected_reason(candidate: Path, home: Path, data_home: Path) -> str:
    """Why ``candidate`` must not be moved, or "" when it may: credentials, Harness homes and Covey's managed tree."""
    def touches(guarded: Path) -> bool:
        return candidate == guarded or candidate.is_relative_to(guarded) or guarded.is_relative_to(candidate)

    for rel in PROTECTED_HOME_PATHS:
        if touches(home / rel):
            return f"涉及凭据或 Harness 登录目录 ~/{rel}"
    plugins_root = data_home / "plugins"
    if touches(plugins_root):
        return "涉及插件托管目录（含已装插件、注册表和凭据）"
    if data_home.is_relative_to(candidate):
        return "会连带移走 Covey 数据目录"
    return ""


def _resolve_declared_path(raw: str, home: Path, data_home: Path, source: str) -> Path:
    text = str(raw or "").strip()
    if not text or "\x00" in text:
        raise ValueError(f"{source}: 迁移路径不能为空或包含空字节")
    if text.startswith("~/"):
        rel = text[2:]
        if ".." in Path(rel).parts or rel.startswith("/"):
            raise ValueError(f"{source}: 迁移路径禁止越界: {text!r}")
        candidate = Path(os.path.normpath(str(home / rel)))
        if candidate == home or not candidate.is_relative_to(home):
            raise ValueError(f"{source}: 迁移路径越出用户家目录: {text!r}")
        reason = _protected_reason(candidate, home, data_home)
        if reason:
            raise ValueError(f"{source}: 迁移路径{reason}，不允许归档: {text!r}")
        return candidate
    if text.startswith("${data_home}/"):
        rel = text[len("${data_home}/"):]
        if ".." in Path(rel).parts or rel.startswith("/"):
            raise ValueError(f"{source}: 迁移路径禁止越界: {text!r}")
        candidate = Path(os.path.normpath(str(data_home / rel)))
        if candidate == data_home or not candidate.is_relative_to(data_home):
            raise ValueError(f"{source}: 迁移路径越出数据目录: {text!r}")
        reason = _protected_reason(candidate, home, data_home)
        if reason:
            raise ValueError(f"{source}: 迁移路径{reason}，不允许归档: {text!r}")
        return candidate
    raise ValueError(f"{source}: 仅允许以 ~/ 或 ${{data_home}}/ 开头的相对迁移路径: {text!r}")


def _parse_declaration_payload(data: Any, source: str) -> list[dict[str, Any]]:
    items = data if isinstance(data, list) else [data] if isinstance(data, dict) else None
    if items is None:
        raise ValueError(f"{source}: 迁移声明必须是 JSON 对象或对象数组")
    parsed: list[dict[str, Any]] = []
    for idx, row in enumerate(items):
        if not isinstance(row, dict):
            raise ValueError(f"{source}[{idx}]: 迁移声明项必须是 JSON 对象")
        skills = row.get("skills", [])
        if not isinstance(skills, list) or not all(isinstance(s, str) and s.strip() for s in skills):
            raise ValueError(f"{source}[{idx}].skills 必须是非空字符串列表")
        paths_raw = row.get("paths", [])
        if not isinstance(paths_raw, list):
            raise ValueError(f"{source}[{idx}].paths 必须是数组")
        norm_paths: list[dict[str, str]] = []
        for entry in paths_raw:
            if isinstance(entry, str) and entry.strip():
                norm_paths.append({"path": entry.strip(), "label": ""})
            elif isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"].strip():
                norm_paths.append({"path": entry["path"].strip(), "label": str(entry.get("label", "")).strip()})
            else:
                raise ValueError(f"{source}[{idx}].paths 包含无效项: {entry!r}")
        hints_raw = row.get("process_hints", [])
        if not isinstance(hints_raw, list):
            raise ValueError(f"{source}[{idx}].process_hints 必须是数组")
        norm_hints: list[dict[str, str]] = []
        for hint in hints_raw:
            if isinstance(hint, dict) and isinstance(hint.get("pattern"), str) and hint["pattern"].strip():
                norm_hints.append({
                    "pattern": hint["pattern"].strip(),
                    "note": str(hint.get("note", "")).strip(),
                })
        parsed.append({
            "source": str(row.get("id") or source),
            "skills": [s.strip() for s in skills],
            "paths": norm_paths,
            "process_hints": norm_hints,
        })
    return parsed


def _load_json_declarations(path: Path, source: str) -> list[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"读取迁移声明出错 ({source}): {exc}") from exc
    return _parse_declaration_payload(data, source)


def validate_migration_file(path: Path) -> list[dict[str, Any]]:
    """Validate a plugin ``legacy-migration.json`` schema and check every declared path stays within boundaries."""
    declarations = _load_json_declarations(path, path.name)
    dummy_home = Path("/home/user")
    dummy_data = dummy_home / ".covey"
    for item in declarations:
        source = str(item.get("source") or path.name)
        for entry in item.get("paths") or ():
            _resolve_declared_path(entry["path"], dummy_home, dummy_data, source)
    return declarations


def _gather_declarations(
    paths: plugin_store.PluginPaths,
    manifests: tuple[Path, ...] | list[Path],
    environ: dict[str, str] | None,
    root: Path,
) -> tuple[list[dict[str, str]], list[dict[str, Any]], list[str]]:
    """Collect (installed_plugin_skills, explicit_declarations, warnings) from installed plugins, extensions and CLI."""
    plugin_skills: list[dict[str, str]] = []
    declarations: list[dict[str, Any]] = []
    warnings: list[str] = []

    for pid, record in sorted(plugin_store.read_registry(paths).items()):
        version = str(record.get("current_version", "")).strip()
        if not version:
            continue
        vdir = paths.plugin_version_dir(pid, version).resolve()
        if not (vdir / plugin_manifest.MANIFEST_FILENAME).is_file():
            continue
        try:
            manifest = plugin_manifest.load_manifest(vdir)
        except plugin_manifest.ManifestError as exc:
            warnings.append(f"跳过清单损坏的已装插件 {pid}: {exc}")
            continue
        decl = manifest.contributes().get("declarative") or {}
        for skill in decl.get("skills") or ():
            sname = str(skill.get("name", "")).strip()
            if sname:
                plugin_skills.append({"plugin_id": pid, "name": sname})
        mig_file = vdir / PLUGIN_MIGRATION_FILE
        if mig_file.is_file():
            try:
                declarations.extend(_load_json_declarations(mig_file, f"plugin:{pid}"))
            except ValueError as exc:
                warnings.append(str(exc))

    try:
        loaded_exts = extensions.load(environ, root)
    except extensions.ExtensionError as exc:
        warnings.append(f"读取已启用扩展迁移声明时跳过异常扩展: {exc}")
        loaded_exts = ()
    ext_dirs = {d.name: d for d in extensions.package_dirs(environ, root)}
    for ext in loaded_exts:
        setting_val = str(ext.settings.get("legacy_migrations", "")).strip()
        ext_dir = ext_dirs.get(ext.package)
        if setting_val:
            if setting_val.startswith(("{", "[")):
                try:
                    declarations.extend(_parse_declaration_payload(json.loads(setting_val), f"ext:{ext.package}"))
                except ValueError as exc:
                    warnings.append(str(exc))
            elif ext_dir is not None:
                target = (ext_dir / setting_val).resolve()
                if target.is_relative_to(ext_dir.resolve()) and target.is_file():
                    try:
                        declarations.extend(_load_json_declarations(target, f"ext:{ext.package}"))
                    except ValueError as exc:
                        warnings.append(str(exc))
        elif ext_dir is not None and (ext_dir / EXTENSION_MIGRATION_FILE).is_file():
            try:
                declarations.extend(_load_json_declarations(ext_dir / EXTENSION_MIGRATION_FILE, f"ext:{ext.package}"))
            except ValueError as exc:
                warnings.append(str(exc))

    for extra_path in manifests:
        resolved = Path(extra_path).expanduser().resolve()
        declarations.extend(_load_json_declarations(resolved, str(resolved)))

    return plugin_skills, declarations, warnings


def _is_managed_symlink(path: Path, plugins_root: Path) -> bool:
    if not path.is_symlink():
        return False
    try:
        return path.resolve().is_relative_to(plugins_root.resolve())
    except OSError:
        return False


def _matching_user_processes(patterns: list[dict[str, str]]) -> list[str]:
    if not patterns:
        return []
    uid = os.getuid()
    self_pid = os.getpid()
    proc_root = Path("/proc")
    if not proc_root.is_dir():
        return []
    hits: list[str] = []
    seen_patterns: set[str] = set()
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == self_pid:
            continue
        try:
            if entry.stat().st_uid != uid:
                continue
            raw_cmd = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        cmdline = raw_cmd.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
        if not cmdline:
            continue
        for hint in patterns:
            pat = hint["pattern"]
            if pat in cmdline and pat not in seen_patterns:
                seen_patterns.add(pat)
                note = hint["note"] or f"检测到旧后台进程仍在运行（pid={pid}，匹配 {pat}），请先手动停止"
                hits.append(f"{note}（pid={pid}）")
    return hits


def plan_legacy_migration(
    paths: plugin_store.PluginPaths,
    home_dir: Path | None = None,
    manifests: tuple[Path, ...] | list[Path] = (),
    environ: dict[str, str] | None = None,
    root: Path = extensions.ROOT,
) -> dict[str, Any]:
    """Read-only scan of duplicate user-level skills and declared legacy manual copies."""
    home = Path(home_dir or Path.home()).expanduser().resolve()
    data_home = paths.data_home.resolve()
    plugins_root = paths.root.resolve()
    plugin_skills, declarations, warnings = _gather_declarations(paths, manifests, environ, root)

    candidates: dict[str, dict[str, Any]] = {}

    def record_skill(skill_name: str, kind: str, source: str, label: str) -> None:
        if not skill_name or "/" in skill_name or "\\" in skill_name or skill_name in (".", ".."):
            return
        for harness_tag, rel_dir in SKILL_ROOTS:
            target = home / rel_dir / skill_name
            if not os.path.lexists(target):
                continue
            if _is_managed_symlink(target, plugins_root):
                continue
            key = os.path.normpath(str(target))
            candidates.setdefault(key, {
                "path": key,
                "kind": kind,
                "harness": harness_tag,
                "skill_name": skill_name,
                "source": source,
                "label": label,
                "is_symlink": target.is_symlink(),
                "is_dir": target.is_dir() and not target.is_symlink(),
            })

    for row in plugin_skills:
        record_skill(
            row["name"],
            kind="duplicate_skill",
            source=f"plugin:{row['plugin_id']}",
            label=f"与已装插件 {row['plugin_id']} 重复的手工技能副本",
        )

    process_hints: list[dict[str, str]] = []
    for decl in declarations:
        src = decl["source"]
        for skill_name in decl["skills"]:
            record_skill(skill_name, kind="declared_skill", source=src, label=f"声明的旧手工技能（来源 {src}）")
        for path_item in decl["paths"]:
            target = _resolve_declared_path(path_item["path"], home, data_home, src)
            if not os.path.lexists(target):
                continue
            if _is_managed_symlink(target, plugins_root):
                continue
            key = os.path.normpath(str(target))
            candidates.setdefault(key, {
                "path": key,
                "kind": "declared_path",
                "harness": "",
                "skill_name": "",
                "source": src,
                "label": path_item["label"] or f"声明的旧手工路径（来源 {src}）",
                "is_symlink": target.is_symlink(),
                "is_dir": target.is_dir() and not target.is_symlink(),
            })
        process_hints.extend(decl["process_hints"])

    in_use_cache: dict[Path, set[Path]] = {}
    # A running copy may hold none of its files open (an interpreter closes the script it read): its command line names it.
    named = paths_in_commands(Path(key) for key in candidates)
    items: list[dict[str, Any]] = []
    for key in sorted(candidates):
        row = dict(candidates[key])
        target = Path(key)
        parent = target.parent
        if parent not in in_use_cache:
            in_use_cache[parent] = paths_in_use(parent) if parent.is_dir() else set()
        row["in_use"] = (not row["is_symlink"]) and (target in in_use_cache[parent] or target in named)
        if row["in_use"]:
            warnings.append(f"路径正被进程占用，执行迁移时将跳过: {key}")
        items.append(row)

    warnings.extend(_matching_user_processes(process_hints))
    lines = [f"旧手工副本迁移预演：发现 {len(items)} 处待归档项（只读，未改动磁盘）"]
    for item in items:
        busy = " [占用中，将跳过]" if item["in_use"] else ""
        lines.append(f"  - [{item['kind']}] {item['path']} — {item['label']}{busy}")
    if not items:
        lines.append("  未发现与已装插件重复的手工技能或声明的旧路径。")
    if warnings:
        lines.append("注意事项：")
        lines.extend(f"  - {w}" for w in warnings)
    return {
        "ok": True,
        "dry_run": True,
        "has_changes": bool(items),
        "items": items,
        "warnings": warnings,
        "message": "\n".join(lines),
    }


def _backup_relative(path: Path, home: Path, data_home: Path) -> Path:
    if path.is_relative_to(home):
        return Path("home") / path.relative_to(home)
    if path.is_relative_to(data_home):
        return Path("data") / path.relative_to(data_home)
    return Path("other") / path.name


def apply_legacy_migration(
    paths: plugin_store.PluginPaths,
    home_dir: Path | None = None,
    manifests: tuple[Path, ...] | list[Path] = (),
    backup_dir: Path | None = None,
    environ: dict[str, str] | None = None,
    root: Path = extensions.ROOT,
) -> dict[str, Any]:
    """Archive legacy manual copies and duplicate skills into a reversible backup directory."""
    home = Path(home_dir or Path.home()).expanduser().resolve()
    data_home = paths.data_home.resolve()
    plan = plan_legacy_migration(paths, home_dir=home, manifests=manifests, environ=environ, root=root)
    if not plan["items"]:
        return {
            "ok": True,
            "changed": False,
            "backup_dir": "",
            "moved": [],
            "skipped": [],
            "warnings": plan["warnings"],
            "message": "未发现需要归档迁移的旧手工副本。",
        }

    stamp = time.strftime("%Y%m%d-%H%M%S")
    archive_root = (
        Path(backup_dir).expanduser().resolve()
        if backup_dir is not None
        else (paths.root / "legacy-backup" / stamp).resolve()
    )
    ensure_private_dir(archive_root)

    moved: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    warnings = list(plan["warnings"])

    for item in plan["items"]:
        src = Path(item["path"])
        if item["in_use"]:
            skipped.append({**item, "reason": "路径正被进程占用"})
            continue
        if not os.path.lexists(src):
            skipped.append({**item, "reason": "路径已不存在"})
            continue
        entry: dict[str, Any] = {
            "original_path": str(src),
            "kind": item["kind"],
            "source": item["source"],
            "label": item["label"],
            "is_symlink": item["is_symlink"],
            "moved_at": utc_now_iso(),
        }
        if item["is_symlink"]:
            try:
                entry["symlink_target"] = os.readlink(src)
                src.unlink()
                entry["backup_path"] = ""
                moved.append(entry)
            except OSError as exc:
                LOG.warning("failed to remove legacy symlink %s: %s", src, exc)
                skipped.append({**item, "reason": str(exc)})
                warnings.append(f"移除旧软链接出错 {src}: {exc}")
            continue

        rel_dst = _backup_relative(src, home, data_home)
        dst = archive_root / rel_dst
        if os.path.lexists(dst):
            dst = archive_root / rel_dst.parent / f"{rel_dst.name}.{int(time.time() * 1000)}"
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(src), str(dst))
            entry["backup_path"] = str(dst)
            moved.append(entry)
        except OSError as exc:
            LOG.warning("failed to archive legacy path %s -> %s: %s", src, dst, exc)
            skipped.append({**item, "reason": str(exc)})
            warnings.append(f"归档旧路径出错 {src}: {exc}")

    manifest_out = {
        "schema_version": 1,
        "created_at": utc_now_iso(),
        "backup_dir": str(archive_root),
        "moved": moved,
        "skipped": skipped,
    }
    write_json(archive_root / "manifest.json", manifest_out, ensure_ascii=False, indent=2)

    if moved and plugin_store.read_registry(paths):
        plugin_store.rebuild_active_skills(paths)

    lines = [f"旧手工副本归档完成：已归档 {len(moved)} 处，跳过 {len(skipped)} 处"]
    if moved:
        lines.append(f"可逆备份目录：{archive_root}（含 manifest.json 记录原路径）")
        for row in moved:
            lines.append(f"  - {row['original_path']} -> {row['backup_path'] or '已移除旧软链接'}")
    if skipped:
        lines.append("已跳过：")
        for row in skipped:
            lines.append(f"  - {row['path']}（{row['reason']}）")
    if warnings:
        lines.append("注意事项：")
        lines.extend(f"  - {w}" for w in warnings)
    return {
        "ok": True,
        "changed": bool(moved),
        "backup_dir": str(archive_root),
        "moved": moved,
        "skipped": skipped,
        "warnings": warnings,
        "message": "\n".join(lines),
    }
