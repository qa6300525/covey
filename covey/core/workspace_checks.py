"""仓库级验收命令配置（<state>/workspace-checks.json），按真实 Git 根路径匹配验收命令、超时与主干分支。"""
from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from covey.core import devices, workspaces
from covey.core.paths import expand_user
from covey.core.state import read_json

FILE = "workspace-checks.json"
DEFAULT_TIMEOUT = 900
MIN_TIMEOUT = 10
MAX_TIMEOUT = 3600

_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,40}$")


def config_path(state_dir: str | Path) -> Path:
    return Path(state_dir) / FILE


def resolve_repo_root(workdir: str | Path) -> str:
    """Resolve the canonical main Git repository root of ``workdir`` (following linked worktree ``commondir``).

    Returns ``""`` when ``workdir`` is empty or not inside a Git repository. Never shells out to ``git`` and never takes
    any lock, so callers may use it safely on hot paths and outside ``LOCK``.
    """
    raw = str(workdir or "").strip()
    if not raw:
        return ""
    try:
        expanded = Path(expand_user(raw))
        cur = expanded.resolve() if expanded.exists() else Path(os.path.abspath(str(expanded)))
    except OSError:
        return ""
    if cur.is_file():
        cur = cur.parent
    probe = cur
    while True:
        dot_git = probe / ".git"
        if dot_git.is_dir():
            return str(probe)
        if dot_git.is_file():
            git_dir = _read_gitdir_file(dot_git, probe)
            if git_dir is not None:
                return _main_root_from_gitdir(git_dir, probe)
            return str(probe)
        if probe.parent == probe:
            return ""
        probe = probe.parent


def _read_gitdir_file(dot_git: Path, checkout_top: Path) -> Path | None:
    try:
        first = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return None
    if not first.lower().startswith("gitdir:"):
        return None
    target = first[len("gitdir:"):].strip()
    if not target:
        return None
    path = Path(target)
    if not path.is_absolute():
        path = checkout_top / path
    try:
        return path.resolve()
    except OSError:
        return None


def _main_root_from_gitdir(git_dir: Path, fallback_top: Path) -> str:
    common_file = git_dir / "commondir"
    common_dir = git_dir
    if common_file.is_file():
        try:
            rel = common_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            rel = ""
        if rel:
            cand = Path(rel)
            if not cand.is_absolute():
                cand = git_dir / cand
            try:
                common_dir = cand.resolve()
            except OSError:
                common_dir = git_dir
    if common_dir.name == ".git":
        try:
            return str(common_dir.parent.resolve())
        except OSError:
            return str(common_dir.parent)
    return str(fallback_top)


def _normalize_timeout(raw: Any) -> int:
    if isinstance(raw, bool):
        return DEFAULT_TIMEOUT
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT
    if val < MIN_TIMEOUT:
        return MIN_TIMEOUT
    if val > MAX_TIMEOUT:
        return MAX_TIMEOUT
    return val


def _normalize_entry(raw_key: str, raw_val: Any) -> dict[str, Any] | None:
    if not isinstance(raw_val, dict):
        return None
    cmd = str(raw_val.get("cmd") or "").strip()
    trunk = str(raw_val.get("trunk") or "").strip()
    if not cmd and not trunk:
        return None
    raw_ba = raw_val.get("baseline_aware", False)
    baseline_aware = raw_ba if isinstance(raw_ba, bool) else False
    return {
        "key": str(raw_key),
        "cmd": cmd,
        "timeout": _normalize_timeout(raw_val.get("timeout", DEFAULT_TIMEOUT)),
        "trunk": trunk,
        "baseline_aware": baseline_aware,
    }


def load_checks(state_dir: str | Path) -> dict[str, dict[str, Any]]:
    """Load and normalize ``<state>/workspace-checks.json``; missing or malformed files return ``{}``."""
    raw = read_json(config_path(state_dir), None)
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for key, val in raw.items():
        if not isinstance(key, str) or not key.strip():
            continue
        entry = _normalize_entry(key.strip(), val)
        if entry is not None:
            out[key.strip()] = entry
    return out


def _workspace_dirs(state_dir: str | Path) -> dict[str, str]:
    cfg = read_json(workspaces.config_path(Path(state_dir)), None)
    if not isinstance(cfg, dict):
        return {}
    mapping: dict[str, str] = {}
    for name, item in (cfg.get("workspaces") or {}).items():
        clean_name = str(name).strip()
        if not clean_name:
            continue
        if isinstance(item, str):
            val = item.strip()
            if val and not devices.is_device_value(val):
                mapping[clean_name] = val
        elif isinstance(item, dict) and isinstance(item.get("directory"), str):
            val = item["directory"].strip()
            if val and not devices.is_device_value(val):
                mapping[clean_name] = val
    return mapping


def _key_repo_root(raw_key: str, ws_dirs: dict[str, str]) -> str:
    """Resolve a ``workspace-checks.json`` key to a real Git root.

    Only registered workspace names (from ``workspace-config.json``) or explicit absolute paths (including ``~``) are
    resolved; an unresolved bare name returns ``""`` instead of falling back to ``Path.cwd()``.
    """
    if raw_key in ws_dirs:
        candidate = ws_dirs[raw_key]
    else:
        expanded_raw = expand_user(raw_key)
        if not os.path.isabs(expanded_raw):
            return ""
        candidate = expanded_raw
    expanded = expand_user(candidate)
    if not os.path.isabs(expanded):
        return ""
    root = resolve_repo_root(expanded)
    if root:
        return root
    try:
        return str(Path(expanded).resolve())
    except OSError:
        return os.path.abspath(expanded)


def match_entry(state_dir: str | Path, workdir: str | Path) -> dict[str, Any] | None:
    """Find the entry in ``workspace-checks.json`` matching the real Git root of ``workdir`` (including ``trunk``-only entries)."""
    target_root = resolve_repo_root(workdir)
    if not target_root:
        return None
    entries = load_checks(state_dir)
    if not entries:
        return None
    ws_dirs = _workspace_dirs(state_dir)
    for raw_key, entry in entries.items():
        if _key_repo_root(raw_key, ws_dirs) == target_root:
            return {**entry, "root": target_root}
    return None


def match_check(state_dir: str | Path, workdir: str | Path) -> dict[str, Any] | None:
    """Find the registered acceptance check command matching the real Git root of ``workdir``.

    Returns ``None`` when no command is registered (callers must then cap review verdict at ``static_only``).
    """
    entry = match_entry(state_dir, workdir)
    if entry is None or not entry.get("cmd"):
        return None
    return entry


def validate_commit_sha(sha: str) -> str:
    """Validate that ``sha`` is a plain 7..40-character hexadecimal Git commit SHA."""
    clean = str(sha or "").strip()
    if not _SHA_RE.fullmatch(clean):
        raise ValueError(f"非法提交号：{clean!r}")
    return clean


def format_command(cmd_template: str, *, base: str, head: str) -> str:
    """Substitute ``{base}`` and ``{head}`` safely after strict hex-SHA validation.

    Uses literal replacement instead of ``str.format`` so shell commands containing braces (e.g. awk/jq) work untouched.
    """
    template = str(cmd_template or "").strip()
    if not template:
        raise ValueError("验收命令为空")
    clean_base = validate_commit_sha(base)
    clean_head = validate_commit_sha(head)
    return template.replace("{base}", clean_base).replace("{head}", clean_head)
