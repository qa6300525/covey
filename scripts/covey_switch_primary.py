#!/usr/bin/env python3
"""Bidirectional lossless primary-switch toolkit for Covey (mac <-> rubrics).

Zero external dependencies (Python 3.10+ stdlib only). Supports:
  - ``plan``: dry-run inventory of files to copy, skip, and rewrite
  - ``sync``: lossless state sync (covering backup.py omissions, excluding caches/locks/secrets) + reversible path rewrite
  - ``rewrite``: in-place reversible path rewrite on an already-synced state directory
  - ``verify``: 5 automated cutover verification checks (files/hashes, dirty-path scan, toolchain/creds, relay nodes, doctor/cgroup)

Example:
    python3 scripts/covey_switch_primary.py sync \\
      --source /Users/user/covey-data/harness-cli_demo \\
      --target /tmp/staging-rubrics \\
      --path-map scripts/remote_exec_templates/path-map.example.json \\
      --direction mac-to-rubrics --dry-run
"""
from __future__ import annotations

import argparse
import dataclasses
import fcntl
import fnmatch
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DIRECTIONS = ("mac-to-rubrics", "rubrics-to-mac")
MIN_CODEX_VERSION = (0, 177, 0)
_CODEX_VER_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")

# Core state directories + backup.py omissions (schedules, revisits, main-thread) + full conversation/card/diff/subagent state.
# Note: cross-host native CLI session guard dirs (native-session-guards, system-rules-sessions) are intentionally excluded
# and purged on target so migrated topics/butler/leads cleanly resume via history.jsonl & handoff digests without session_id errors.
SYNC_DIRS = (
    "topics",
    "jobs",
    "projects",
    "memory",
    "knowledge",
    "rules",
    "questions",
    "held-notes",
    "checkpoints",
    "verified-results",
    "result-files",
    "answer-cards",
    "fold-cards",
    "job-diffs",
    "councils",
    "butler-asks",
    "collab",
    "artifact-drive",
    "artifact-deliveries",
    "interaction-deliveries",
    "delivery-receipts",
    "traces",
    "queued",
    "groups",
    "status-cards",
    "browse-cards",
    "launch-defaults",
    "launch-forms",
    "model-settings",
    "workspace-managers",
    "backend-health",
    "subagents",
    "usage-report",
    "proxy/contacts",
    "web/launches",
    # Omitted by core/backup.py but mandatory for lossless primary switch:
    "schedules",
    "revisits",
    "main-thread",
)

# Top-level and targeted files (including backup.py omissions and web ledgers only).
SYNC_FILES = (
    "main-thread.json",
    "principles.json",
    "bot-identity.json",
    "owner-identity.json",
    "owner-chat.json",
    "migrations.json",
    "launch-defaults.json",
    "model-usage.json",
    "pinned-overview.json",
    "pinned-topics.json",
    "board-priority.json",
    "topic-seen.json",
    "topic-pins.json",
    "topic-links.json",
    "project-slash.json",
    "avatars.json",
    "assist-state.json",
    "digest.json",
    "welcome.json",
    "top-notices.json",
    "memory-candidates.json",
    "memory-reviewed.json",
    "path-observations.json",
    "workspace-config.json",
    "session_index.jsonl",
    "repos.json",
    "home.json",
    "proxy/settings.json",
    "proxy/style.md",
    "proxy/owner-context.md",
    "redaction/config.json",
    # Omitted by core/backup.py but mandatory for lossless primary switch:
    "scheduled-topics.json",
    "scheduled-topics-state.json",
    "owner-ledger.json",
    # Essential web ledgers only (excludes 90k+ small cache files and web/repo/):
    "web/sent.json",
    "web/inbox.json",
    "web/inbox.jsonl",
    "web/fetched.json",
    "web/logins.json",
    "web/archived.json",
    "web/ended.json",
    "web/images.json",
)

SYNC_TOP_LEVEL_GLOBS = ("pinned-*.json", "memory-*.json")

# Strictly excluded directories/files (never synced; verified absent from target).
FORBIDDEN_TOP_DIRS = frozenset({
    "tmp",
    "backups",
    "worktrees",
    "runs",
    "cards",
    ".locks",
    "event-spool",
    "turn-ends",
    "inbound-messages",
    "pending-intents",
    "devices",
    "nodes",
    "bg",
    "launch",
    "scheduler",
})

FORBIDDEN_SUBPATHS = frozenset({
    "proxy/web",
    "proxy/send-as-user",
    "scheduler/worker-failover.json",
    "launch/native-models",
    "subagents/runs",
    "web/repo",
})

FORBIDDEN_FILE_PATTERNS = (
    "bridge.pid",
    "*.log",
    "*.log.*",
    "home-switch.*",
    ".search-fts.sqlite3*",
    ".cache.sqlite3*",
    "*.key",
    "*.pem",
    ".*.tmp",
    "*.tmp",
    "._*",
    ".DS_Store",
)

ALLOWED_WEB_FILES = frozenset({
    "web/sent.json",
    "web/inbox.json",
    "web/inbox.jsonl",
    "web/fetched.json",
    "web/logins.json",
    "web/archived.json",
    "web/ended.json",
    "web/images.json",
})

ALLOWED_WEB_DIRS = frozenset({
    "web/launches",
})

CROSS_HOST_SESSION_DIRS = frozenset({
    "native-session-guards",
    "system-rules-sessions",
})

CROSS_HOST_TOPIC_DROP_FILES = frozenset({
    "rewind-next.json",
    "compaction-next.json",
})

STATIC_HASH_EXCLUDED_REWRITE_PREFIXES = (
    "memory/",
    "knowledge/",
    "traces/",
    "verified-results/",
    "result-files/",
)

DEFAULT_PRESERVE_KEYS = frozenset({"remote_root", "source_state"})


@dataclasses.dataclass(frozen=True)
class PathRule:
    src: str
    dst: str
    pattern: re.Pattern[str]


@dataclasses.dataclass(frozen=True)
class PathMap:
    mac_meta: dict[str, str]
    rubrics_meta: dict[str, str]
    pairs: tuple[tuple[str, str], ...]  # (mac_prefix, rubrics_prefix)
    preserve_keys: frozenset[str]

    def directed_rules(self, direction: str) -> tuple[PathRule, ...]:
        if direction not in DIRECTIONS:
            raise ValueError(f"不支持的切换方向：{direction}（可选：{', '.join(DIRECTIONS)}）")
        raw_pairs: list[tuple[str, str]] = []
        if direction == "mac-to-rubrics":
            raw_pairs = [(m, r) for m, r in self.pairs]
        else:
            raw_pairs = [(r, m) for m, r in self.pairs]
        # Longest source prefix first so specific repository paths always win over parent home paths.
        ordered = sorted(raw_pairs, key=lambda item: len(item[0]), reverse=True)
        rules: list[PathRule] = []
        for src, dst in ordered:
            # Match full path or path embedded in CLI/prompt text on safe boundaries.
            pat = re.compile(
                r"(?<![A-Za-z0-9_./-])" + re.escape(src) + r"(?=$|[/\s\"'`)\],;:])"
            )
            rules.append(PathRule(src=src, dst=dst, pattern=pat))
        return tuple(rules)

    def source_root_prefixes(self, direction: str) -> tuple[str, ...]:
        meta = self.mac_meta if direction == "mac-to-rubrics" else self.rubrics_meta
        found: list[str] = []
        for key in ("state_dir", "data_home", "home_dir"):
            val = _clean_prefix(meta.get(key, ""))
            if val and val not in found:
                found.append(val)
        for m, r in self.pairs:
            p = m if direction == "mac-to-rubrics" else r
            if p not in found:
                found.append(p)
        return tuple(sorted(found, key=len, reverse=True))


def _clean_prefix(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def load_path_map(path: Path) -> PathMap:
    """Load and validate a strictly bijective bidirectional path-map JSON."""
    data = json.loads(Path(path).expanduser().read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("path-map 顶层必须是 JSON 对象")
    mac_meta = data.get("mac") if isinstance(data.get("mac"), dict) else {}
    rubrics_meta = data.get("rubrics") if isinstance(data.get("rubrics"), dict) else {}

    pair_list: list[tuple[str, str]] = []
    seen_mac: dict[str, str] = {}
    seen_rubrics: dict[str, str] = {}

    def register(m_raw: str, r_raw: str, label: str) -> None:
        m = _clean_prefix(m_raw)
        r = _clean_prefix(r_raw)
        if not m or not r:
            raise ValueError(f"path-map 映射项 {label} 缺少 mac 或 rubrics 路径")
        if m in seen_mac:
            if seen_mac[m] != r:
                raise ValueError(f"path-map 冲突：mac 路径 {m} 同时映射到 {seen_mac[m]} 与 {r}（破坏双向可逆性）")
            return
        if r in seen_rubrics:
            if seen_rubrics[r] != m:
                raise ValueError(f"path-map 冲突：rubrics 路径 {r} 同时映射到 {seen_rubrics[r]} 与 {m}（破坏双向可逆性）")
            return
        seen_mac[m] = r
        seen_rubrics[r] = m
        pair_list.append((m, r))

    raw_pairs = data.get("path_pairs")
    if raw_pairs is not None:
        if not isinstance(raw_pairs, list):
            raise ValueError("path-map 的 path_pairs 必须是数组")
        for idx, item in enumerate(raw_pairs):
            if not isinstance(item, dict):
                raise ValueError(f"path_pairs[{idx}] 必须是对象")
            register(str(item.get("mac") or ""), str(item.get("rubrics") or ""), f"path_pairs[{idx}]")

    # Derive implicit bijective pairs from mac/rubrics top-level roots if present.
    for key in ("state_dir", "data_home", "home_dir"):
        m_val = _clean_prefix(str(mac_meta.get(key) or ""))
        r_val = _clean_prefix(str(rubrics_meta.get(key) or ""))
        if m_val and r_val:
            register(m_val, r_val, key)

    if not pair_list:
        raise ValueError("path-map 至少需要一对有效的 mac <-> rubrics 路径映射")

    extra_preserve = data.get("preserve_keys") or []
    preserve = frozenset(DEFAULT_PRESERVE_KEYS | {str(k) for k in extra_preserve if str(k).strip()})
    return PathMap(
        mac_meta={str(k): str(v) for k, v in mac_meta.items()},
        rubrics_meta={str(k): str(v) for k, v in rubrics_meta.items()},
        pairs=tuple(pair_list),
        preserve_keys=preserve,
    )


def rewrite_string(text: str, rules: tuple[PathRule, ...]) -> tuple[str, int]:
    """Apply directed path rules to a string using single-pass non-cascading replacement."""
    if not text or not rules:
        return text, 0
    # Combined alternation ordered longest-first ensures single-pass replacement with zero chaining corruption.
    combined = re.compile(
        "|".join(f"(?P<r{i}>{rule.pattern.pattern})" for i, rule in enumerate(rules))
    )
    count = 0

    def repl(match: re.Match[str]) -> str:
        nonlocal count
        count += 1
        idx = int(match.lastgroup[1:])  # type: ignore[index]
        return rules[idx].dst

    out = combined.sub(repl, text)
    return out, count


def rewrite_json_value(
    value: Any,
    rules: tuple[PathRule, ...],
    preserve_keys: frozenset[str],
) -> tuple[Any, int]:
    """Recursively rewrite path strings inside parsed JSON, skipping keys in ``preserve_keys``."""
    if isinstance(value, str):
        return rewrite_string(value, rules)
    if isinstance(value, list):
        total = 0
        out_list = []
        for item in value:
            new_item, n = rewrite_json_value(item, rules, preserve_keys)
            total += n
            out_list.append(new_item)
        return out_list, total
    if isinstance(value, dict):
        total = 0
        out_dict = {}
        for k, v in value.items():
            if k in preserve_keys:
                out_dict[k] = v
                continue
            new_k = k
            if isinstance(k, str) and ("/" in k or "\\" in k):
                new_k, kn = rewrite_string(k, rules)
                total += kn
            new_v, n = rewrite_json_value(v, rules, preserve_keys)
            total += n
            out_dict[new_k] = new_v
        return out_dict, total
    return value, 0


def _is_native_session_pointer_name(name: str) -> bool:
    """Whether a filename is a host-local native CLI session pointer (or its revision/lock sidecar)."""
    base = name
    for suffix in (".revision", ".lock"):
        if base.endswith(suffix):
            base = base[: -len(suffix)]
            break
    return base.endswith("_session_id") or base == "maso_session"


def is_cross_host_session_rel(rel: str) -> bool:
    """Whether relative POSIX path is a host-local native CLI session pointer/guard unsafe across hosts.

    Codex (thread/resume), Claude (--resume), and Antigravity (--conversation) all fail with
    ``session_untouched=True`` when given a session_id whose native store does not exist on the new host,
    preventing automatic pointer clearing. Dropping these host-local pointers while preserving 100% of
    ``history.jsonl``, ``jobs/``, ``checkpoints/``, and ``topic.json`` activates Covey's built-in recovery
    (recent history injection + transcript/digest handoff + full butler/lead snapshots).
    """
    clean = rel.replace("\\", "/").strip("/")
    if not clean:
        return False
    parts = clean.split("/")
    if parts[0] in CROSS_HOST_SESSION_DIRS:
        return True
    if len(parts) == 1 and _is_native_session_pointer_name(parts[0]):
        return True
    if parts[0] == "topics" and len(parts) == 3:
        if _is_native_session_pointer_name(parts[2]) or parts[2] in CROSS_HOST_TOPIC_DROP_FILES:
            return True
    if parts[0] == "topics" and len(parts) == 4 and parts[2] == "handoff" and parts[3] == "rollover.json":
        return True
    return False


def is_forbidden_rel(rel: str) -> bool:
    """Whether relative POSIX path inside state_dir is strictly forbidden from migration."""
    clean = rel.replace("\\", "/").lstrip("/")
    if not clean:
        return True
    parts = clean.split("/")
    if parts[0] in FORBIDDEN_TOP_DIRS:
        return True
    if ".locks" in parts:
        return True
    for sub in FORBIDDEN_SUBPATHS:
        if clean == sub or clean.startswith(sub + "/"):
            return True
    if parts[0] == "web" and len(parts) > 1:
        in_allowed_dir = any(clean == d or clean.startswith(d + "/") for d in ALLOWED_WEB_DIRS)
        if clean not in ALLOWED_WEB_FILES and not in_allowed_dir:
            return True
    name = parts[-1]
    for pat in FORBIDDEN_FILE_PATTERNS:
        if fnmatch.fnmatch(name, pat):
            return True
    return False


def is_rewritable_rel(rel: str) -> bool:
    """Whether a synced relative POSIX path is an active structured JSON file subject to path rewriting."""
    clean = rel.replace("\\", "/").lstrip("/")
    if not clean.endswith(".json"):
        return False
    if clean == "principles.json":
        return False
    if any(clean.startswith(pref) for pref in STATIC_HASH_EXCLUDED_REWRITE_PREFIXES):
        return False
    parts = clean.split("/")
    # Keep project library files verbatim (binary/doc attachments).
    if len(parts) >= 3 and parts[0] == "projects" and parts[2] == "library":
        return False
    if len(parts) == 1:
        return True
    if parts[0] == "topics":
        return len(parts) == 3 and parts[2] == "topic.json"
    if parts[0] in (
        "projects", "schedules", "revisits", "main-thread",
        "launch-defaults", "launch-forms", "workspace-managers",
        "checkpoints", "jobs", "questions", "web",
    ):
        return True
    return False


def collect_sync_files(source: Path) -> tuple[list[str], list[str]]:
    """Return ``(included_rels, excluded_samples)`` for ``source`` state directory."""
    source = source.resolve()
    included: set[str] = set()
    excluded: set[str] = set()

    # 1) Explicit files
    for rel in SYNC_FILES:
        fp = source / rel
        if fp.is_file() and not fp.is_symlink() and not is_forbidden_rel(rel) and not is_cross_host_session_rel(rel):
            included.add(rel)

    # 2) Top-level glob files (pinned-*.json, memory-*.json)
    if source.is_dir():
        for child in sorted(source.iterdir()):
            rel = child.name
            if child.is_file() and not child.is_symlink():
                if (
                    any(fnmatch.fnmatch(rel, pat) for pat in SYNC_TOP_LEVEL_GLOBS)
                    and not is_forbidden_rel(rel)
                    and not is_cross_host_session_rel(rel)
                ):
                    included.add(rel)
                elif rel not in included:
                    excluded.add(rel)
            elif child.is_dir() and rel not in SYNC_DIRS and rel != "proxy" and rel != "redaction" and rel != "web":
                excluded.add(rel + "/")

    # 3) Explicit directories (walk recursively, including projects/*/library/)
    for d_rel in SYNC_DIRS:
        base = source / d_rel
        if not base.is_dir() or base.is_symlink():
            continue
        for folder, dirs, files in os.walk(base):
            rel_folder = Path(folder).relative_to(source).as_posix()
            kept_dirs = []
            for d in sorted(dirs):
                cand = f"{rel_folder}/{d}" if rel_folder != "." else d
                if is_forbidden_rel(cand) or is_cross_host_session_rel(cand) or (Path(folder) / d).is_symlink():
                    excluded.add(cand + "/")
                else:
                    kept_dirs.append(d)
            dirs[:] = kept_dirs
            for fname in sorted(files):
                fpath = Path(folder) / fname
                cand = f"{rel_folder}/{fname}" if rel_folder != "." else fname
                if fpath.is_symlink() or not fpath.is_file() or is_forbidden_rel(cand) or is_cross_host_session_rel(cand):
                    excluded.add(cand)
                else:
                    included.add(cand)

    # 4) Record excluded items under web/ (caches, repo/, keys)
    web_dir = source / "web"
    if web_dir.is_dir() and not web_dir.is_symlink():
        for child in sorted(web_dir.iterdir()):
            rel_plain = f"web/{child.name}"
            rel = rel_plain + ("/" if child.is_dir() else "")
            if rel_plain not in ALLOWED_WEB_FILES and rel_plain not in ALLOWED_WEB_DIRS:
                excluded.add(rel)

    return sorted(included), sorted(excluded)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_bytes(dest: Path, data: bytes) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".switch-", dir=str(dest.parent))
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, dest)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _copy_state_file(src: Path, dst: Path) -> int:
    raw = src.read_bytes()
    if src.suffix == ".jsonl" and raw and not raw.endswith(b"\n"):
        cut = raw.rfind(b"\n")
        raw = raw[: cut + 1] if cut >= 0 else raw
    _atomic_write_bytes(dst, raw)
    return len(raw)


def rewrite_directory(
    target: Path,
    pmap: PathMap,
    direction: str,
    *,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Rewrite active JSON files under ``target`` according to ``pmap`` and ``direction``."""
    rules = pmap.directed_rules(direction)
    target = target.resolve()
    scanned = 0
    changed_files: list[dict[str, Any]] = []
    total_replacements = 0
    parse_errors: list[str] = []

    for folder, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d != ".locks" and d not in FORBIDDEN_TOP_DIRS)
        rel_folder = Path(folder).relative_to(target).as_posix()
        for fname in sorted(files):
            rel = fname if rel_folder == "." else f"{rel_folder}/{fname}"
            if not is_rewritable_rel(rel):
                continue
            scanned += 1
            fp = Path(folder) / fname
            try:
                raw_text = fp.read_text(encoding="utf-8-sig")
                parsed = json.loads(raw_text)
            except (OSError, ValueError) as exc:
                parse_errors.append(f"{rel}: {type(exc).__name__}")
                continue
            updated, count = rewrite_json_value(parsed, rules, pmap.preserve_keys)
            if count > 0:
                total_replacements += count
                changed_files.append({"file": rel, "replacements": count})
                if not dry_run:
                    serialized = json.dumps(updated, ensure_ascii=False, indent=2) + "\n"
                    _atomic_write_bytes(fp, serialized.encode("utf-8"))

    return {
        "direction": direction,
        "dry_run": dry_run,
        "scanned_json": scanned,
        "rewritten_files": len(changed_files),
        "total_replacements": total_replacements,
        "changed": changed_files,
        "parse_errors": parse_errors,
    }


def plan_sync(source: Path, target: Path, pmap: PathMap, direction: str) -> dict[str, Any]:
    """Compute a dry-run migration plan without modifying any file."""
    included, excluded = collect_sync_files(source)
    rules = pmap.directed_rules(direction)
    total_bytes = 0
    rewrite_preview: list[dict[str, Any]] = []
    for rel in included:
        fp = source / rel
        try:
            total_bytes += fp.stat().st_size
        except OSError:
            pass
        if is_rewritable_rel(rel):
            try:
                parsed = json.loads(fp.read_text(encoding="utf-8-sig"))
                _, count = rewrite_json_value(parsed, rules, pmap.preserve_keys)
                if count > 0:
                    rewrite_preview.append({"file": rel, "replacements": count})
            except (OSError, ValueError):
                pass
    return {
        "direction": direction,
        "source": str(source.resolve()),
        "target": str(target.resolve()),
        "included_count": len(included),
        "included_bytes": total_bytes,
        "excluded_count": len(excluded),
        "excluded_sample": excluded[:30],
        "rewritable_hits": len(rewrite_preview),
        "rewrite_preview": rewrite_preview,
    }


def sanitize_cross_host_sessions(target: Path, *, dry_run: bool = False) -> dict[str, Any]:
    """Remove host-local native CLI session pointers/guards on ``target`` without touching history or records."""
    target = target.resolve()
    removed_files: list[str] = []
    removed_dirs: list[str] = []
    cleared_fork_sessions: list[str] = []

    if target.is_dir():
        for d_name in sorted(CROSS_HOST_SESSION_DIRS):
            d_path = target / d_name
            if d_path.exists():
                removed_dirs.append(d_name)
                if not dry_run:
                    if d_path.is_dir() and not d_path.is_symlink():
                        shutil.rmtree(d_path)
                    else:
                        d_path.unlink(missing_ok=True)

        for folder, dirs, files in os.walk(target):
            dirs[:] = sorted(d for d in dirs if d != ".locks" and d not in FORBIDDEN_TOP_DIRS)
            rel_folder = Path(folder).relative_to(target).as_posix()
            for fname in sorted(files):
                rel = fname if rel_folder == "." else f"{rel_folder}/{fname}"
                if is_cross_host_session_rel(rel):
                    removed_files.append(rel)
                    if not dry_run:
                        (Path(folder) / fname).unlink(missing_ok=True)

        topics_dir = target / "topics"
        if topics_dir.is_dir():
            for tf in sorted(topics_dir.glob("*/topic.json")):
                try:
                    parsed = json.loads(tf.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError):
                    continue
                ff = parsed.get("forked_from") if isinstance(parsed, dict) else None
                if isinstance(ff, dict) and ff.get("session_id"):
                    rel = tf.relative_to(target).as_posix()
                    cleared_fork_sessions.append(rel)
                    if not dry_run:
                        ff["session_id"] = ""
                        serialized = json.dumps(parsed, ensure_ascii=False, indent=2) + "\n"
                        _atomic_write_bytes(tf, serialized.encode("utf-8"))

    return {
        "removed_files_count": len(removed_files),
        "removed_dirs": removed_dirs,
        "cleared_fork_sessions": cleared_fork_sessions,
    }


def run_sync(
    source: Path,
    target: Path,
    pmap: PathMap,
    direction: str,
    *,
    dry_run: bool = False,
    clean_target: bool = False,
) -> dict[str, Any]:
    """Copy allowed state from ``source`` to ``target`` and apply reversible path rewriting."""
    if dry_run:
        plan = plan_sync(source, target, pmap, direction)
        plan["dry_run"] = True
        return plan

    source = source.resolve()
    target = target.resolve()
    if source == target:
        raise ValueError("source 与 target 不能是同一个目录")

    included, excluded = collect_sync_files(source)
    if clean_target and target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)

    copied_bytes = 0
    for rel in included:
        copied_bytes += _copy_state_file(source / rel, target / rel)

    rewrite_report = rewrite_directory(target, pmap, direction, dry_run=False)
    session_reset = sanitize_cross_host_sessions(target, dry_run=False)
    return {
        "direction": direction,
        "dry_run": False,
        "source": str(source),
        "target": str(target),
        "copied_files": len(included),
        "copied_bytes": copied_bytes,
        "excluded_count": len(excluded),
        "rewrite": rewrite_report,
        "cross_host_sessions_cleared": session_reset,
    }


def _scan_dirty_json_value(
    value: Any,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
    preserve_keys: frozenset[str],
    pointer: str = "$",
) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    if isinstance(value, str):
        for prefix, pat in patterns:
            if pat.search(value):
                hits.append({"pointer": pointer, "prefix": prefix, "sample": value[:160]})
                break
    elif isinstance(value, list):
        for idx, item in enumerate(value):
            hits.extend(_scan_dirty_json_value(item, patterns, preserve_keys, f"{pointer}[{idx}]"))
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in preserve_keys:
                continue
            if isinstance(k, str) and ("/" in k or "\\" in k):
                for prefix, pat in patterns:
                    if pat.search(k):
                        hits.append({"pointer": f"{pointer}[key:{k[:80]}]", "prefix": prefix, "sample": k[:160]})
                        break
            hits.extend(_scan_dirty_json_value(v, patterns, preserve_keys, f"{pointer}.{k}"))
    return hits


def check_1_files_and_hashes(source: Path, target: Path) -> dict[str, Any]:
    """Check 1: verify file counts, SHA-256 of unrewritten files, zero forbidden/session leftovers, and memory hashes."""
    source = source.resolve()
    target = target.resolve()
    expected_rels, _ = collect_sync_files(source)
    missing: list[str] = []
    hash_mismatches: list[str] = []
    verified_static = 0
    verified_rewritable = 0

    for rel in expected_rels:
        dst = target / rel
        if not dst.is_file():
            missing.append(rel)
            continue
        if is_rewritable_rel(rel):
            verified_rewritable += 1
        else:
            src_hash = _sha256_file(source / rel)
            dst_hash = _sha256_file(dst)
            if src_hash != dst_hash:
                hash_mismatches.append(rel)
            else:
                verified_static += 1

    forbidden_found: list[str] = []
    stale_session_pointers: list[str] = []
    if target.is_dir():
        for folder, dirs, files in os.walk(target):
            rel_folder = Path(folder).relative_to(target).as_posix()
            for d in list(dirs):
                cand = d if rel_folder == "." else f"{rel_folder}/{d}"
                if is_forbidden_rel(cand):
                    forbidden_found.append(cand + "/")
                    dirs.remove(d)
                elif is_cross_host_session_rel(cand):
                    stale_session_pointers.append(cand + "/")
                    dirs.remove(d)
            for fname in files:
                cand = fname if rel_folder == "." else f"{rel_folder}/{fname}"
                if is_forbidden_rel(cand):
                    forbidden_found.append(cand)
                elif is_cross_host_session_rel(cand):
                    stale_session_pointers.append(cand)

    src_topics = len([p for p in (source / "topics").iterdir() if p.is_dir() and p.name != ".locks"]) if (source / "topics").is_dir() else 0
    dst_topics = len([p for p in (target / "topics").iterdir() if p.is_dir() and p.name != ".locks"]) if (target / "topics").is_dir() else 0
    src_projects = len([p for p in (source / "projects").glob("*.json")]) if (source / "projects").is_dir() else 0
    dst_projects = len([p for p in (target / "projects").glob("*.json")]) if (target / "projects").is_dir() else 0
    src_histories = len(list((source / "topics").glob("*/history.jsonl"))) if (source / "topics").is_dir() else 0
    dst_histories = len(list((target / "topics").glob("*/history.jsonl"))) if (target / "topics").is_dir() else 0

    memory_sha256: dict[str, dict[str, Any]] = {}
    for m_rel in ("memory/global.json", "principles.json"):
        s_fp = source / m_rel
        d_fp = target / m_rel
        if s_fp.is_file():
            s_h = _sha256_file(s_fp)
            d_h = _sha256_file(d_fp) if d_fp.is_file() else ""
            memory_sha256[m_rel] = {"source": s_h, "target": d_h, "match": s_h == d_h}

    ok = (
        not missing
        and not hash_mismatches
        and not forbidden_found
        and not stale_session_pointers
        and src_topics == dst_topics
        and src_projects == dst_projects
        and src_histories == dst_histories
        and all(item["match"] for item in memory_sha256.values())
    )
    return {
        "ok": ok,
        "expected_files": len(expected_rels),
        "verified_static_sha256": verified_static,
        "verified_rewritable_present": verified_rewritable,
        "topics": {"source": src_topics, "target": dst_topics},
        "history_jsonl": {"source": src_histories, "target": dst_histories},
        "projects": {"source": src_projects, "target": dst_projects},
        "memory_sha256": memory_sha256,
        "missing": missing[:30],
        "hash_mismatches": hash_mismatches[:30],
        "forbidden_found": forbidden_found[:30],
        "stale_session_pointers_found": stale_session_pointers[:30],
    }


def check_2_dirty_paths(target: Path, pmap: PathMap, direction: str) -> dict[str, Any]:
    """Check 2: scan active JSON configs under ``target`` for leftover source-host paths."""
    target = target.resolve()
    prefixes = pmap.source_root_prefixes(direction)
    patterns = tuple(
        (pref, re.compile(r"(?<![A-Za-z0-9_./-])" + re.escape(pref) + r"(?=$|[/\s\"'`)\],;:])"))
        for pref in prefixes
    )
    dirty: list[dict[str, Any]] = []
    scanned = 0
    for folder, dirs, files in os.walk(target):
        dirs[:] = sorted(d for d in dirs if d != ".locks" and d not in FORBIDDEN_TOP_DIRS)
        rel_folder = Path(folder).relative_to(target).as_posix()
        for fname in sorted(files):
            rel = fname if rel_folder == "." else f"{rel_folder}/{fname}"
            if not is_rewritable_rel(rel):
                continue
            scanned += 1
            try:
                parsed = json.loads((Path(folder) / fname).read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                dirty.append({"file": rel, "error": f"JSON parse error: {type(exc).__name__}"})
                continue
            hits = _scan_dirty_json_value(parsed, patterns, pmap.preserve_keys)
            if hits:
                dirty.append({"file": rel, "hits": hits[:10]})
    return {
        "ok": len(dirty) == 0,
        "direction": direction,
        "scanned_json": scanned,
        "checked_source_prefixes": list(prefixes),
        "dirty_count": len(dirty),
        "dirty": dirty[:30],
    }


def check_3_toolchain_and_creds(
    *,
    lock_root: Path | None = None,
    codex_bin: str = "codex",
    agy_bin: str = "agy",
    require_agy: bool = False,
    skip: bool = False,
) -> dict[str, Any]:
    """Check 3: validate Python deps (lark_oapi/cryptography), codex>=0.177.0, optional agy, and lock root."""
    if skip:
        return {"ok": True, "skipped": True, "reason": "--skip-runtime"}

    details: dict[str, Any] = {}
    problems: list[str] = []

    for mod_name in ("lark_oapi", "cryptography"):
        present = importlib.util.find_spec(mod_name) is not None
        details[mod_name] = present
        if not present:
            problems.append(f"缺少 Python 依赖 {mod_name}")

    # Codex version >= 0.177.0
    codex_path = shutil.which(codex_bin)
    if not codex_path:
        details["codex"] = "missing"
        problems.append("未找到 codex CLI")
    else:
        try:
            proc = subprocess.run([codex_path, "--version"], capture_output=True, text=True, timeout=5)
            out = (proc.stdout or proc.stderr or "").strip()
            m = _CODEX_VER_RE.search(out)
            ver = tuple(int(g) for g in m.groups()) if m else None
            details["codex"] = out
            if ver is None or ver < MIN_CODEX_VERSION:
                problems.append(f"codex 版本过低（{out}，要求 >= 0.177.0）")
        except Exception as exc:
            details["codex"] = str(exc)
            problems.append(f"codex 版本检测失败：{exc}")

    # Optional agy login --status
    if require_agy:
        agy_path = shutil.which(agy_bin)
        if not agy_path:
            details["agy"] = "missing"
            problems.append("未找到 agy CLI")
        else:
            try:
                proc = subprocess.run([agy_path, "login", "--status"], capture_output=True, text=True, timeout=10)
                details["agy"] = {"returncode": proc.returncode, "output": (proc.stdout or proc.stderr or "").strip()[:200]}
                if proc.returncode != 0:
                    problems.append("agy 登录状态异常")
            except Exception as exc:
                details["agy"] = str(exc)
                problems.append(f"agy 状态检测失败：{exc}")

    # Lock root writability & flock check
    if lock_root is not None:
        try:
            lock_root.mkdir(parents=True, exist_ok=True, mode=0o700)
            probe = lock_root / ".switch-verify.lock"
            with probe.open("wb") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            probe.unlink(missing_ok=True)
            details["lock_root"] = str(lock_root)
        except OSError as exc:
            details["lock_root"] = str(exc)
            problems.append(f"锁目录不可用（{lock_root}: {exc}）")

    return {"ok": len(problems) == 0, "skipped": False, "details": details, "problems": problems}


def check_4_relay_nodes(
    *,
    relay_url: str = "",
    key_file: Path | None = None,
    web_config: Path | None = None,
    retired_node: str = "",
    timeout: float = 10.0,
    skip: bool = False,
) -> dict[str, Any]:
    """Check 4: call GET /sync/nodes on relay to verify retired peer node is gone."""
    if skip:
        return {"ok": True, "skipped": True, "reason": "--skip-relay"}

    base = relay_url.strip().rstrip("/")
    kf = key_file
    direct = False
    if web_config is not None and web_config.is_file():
        cfg = json.loads(web_config.read_text(encoding="utf-8-sig"))
        if not base:
            base = str(cfg.get("base_url") or "").strip().rstrip("/")
        if kf is None and cfg.get("key_file"):
            raw_kf = Path(str(cfg["key_file"])).expanduser()
            kf = raw_kf if raw_kf.is_absolute() else (web_config.parent / raw_kf)
        direct = bool(cfg.get("direct"))
    if not base or kf is None:
        return {"ok": False, "skipped": False, "error": "缺少 relay_url 或 key_file（可传 --web-config 或 --skip-relay）"}

    key = kf.read_text(encoding="utf-8-sig").strip()
    url = f"{base}/sync/nodes"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
        method="GET",
    )
    try:
        if direct:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            resp_ctx = opener.open(req, timeout=timeout)
        else:
            try:
                resp_ctx = urllib.request.urlopen(req, timeout=timeout)
            except urllib.error.HTTPError as http_exc:
                if http_exc.code == 407:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    resp_ctx = opener.open(req, timeout=timeout)
                else:
                    raise
        with resp_ctx as resp:
            data = json.loads(resp.read().decode("utf-8") or "{}")
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return {"ok": False, "skipped": False, "url": url, "error": str(exc)}

    raw_nodes = data.get("nodes") if isinstance(data, dict) else []
    names: list[str] = []
    if isinstance(raw_nodes, list):
        for item in raw_nodes:
            if isinstance(item, str):
                names.append(item.strip().lower())
            elif isinstance(item, dict):
                n = str(item.get("node") or item.get("name") or "").strip().lower()
                if n:
                    names.append(n)

    retired = retired_node.strip().lower()
    retired_present = bool(retired and retired in names)
    return {
        "ok": not retired_present,
        "skipped": False,
        "url": url,
        "nodes": names,
        "retired_node": retired,
        "retired_present": retired_present,
    }


def check_5_runtime_and_doctor(
    *,
    doctor_cmd: list[str] | None = None,
    cgroup_mem_dir: Path | None = None,
    skip: bool = False,
) -> dict[str, Any]:
    """Check 5: run covey_doctor --runtime-only and inspect cgroup memory / oom_kill if present."""
    if skip:
        return {"ok": True, "skipped": True, "reason": "--skip-runtime"}

    problems: list[str] = []
    details: dict[str, Any] = {}

    if doctor_cmd:
        try:
            proc = subprocess.run(doctor_cmd, capture_output=True, text=True, timeout=30)
            details["doctor_rc"] = proc.returncode
            details["doctor_tail"] = (proc.stdout or proc.stderr or "").strip()[-400:]
            if proc.returncode != 0:
                problems.append(f"doctor 退出码非 0（{proc.returncode}）")
        except Exception as exc:
            details["doctor_error"] = str(exc)
            problems.append(f"doctor 执行失败：{exc}")

    mem_dir = cgroup_mem_dir or Path("/sys/fs/cgroup/memory")
    usage_file = mem_dir / "memory.usage_in_bytes"
    limit_file = mem_dir / "memory.limit_in_bytes"
    oom_file = mem_dir / "memory.oom_control"
    if usage_file.is_file() and limit_file.is_file():
        try:
            usage = int(usage_file.read_text(encoding="utf-8").strip())
            limit = int(limit_file.read_text(encoding="utf-8").strip())
            oom_kills = 0
            if oom_file.is_file():
                for line in oom_file.read_text(encoding="utf-8").splitlines():
                    if line.startswith("oom_kill"):
                        oom_kills = int(line.split()[-1])
            ratio = round(usage / limit, 4) if limit > 0 else 0.0
            details["cgroup"] = {
                "usage_bytes": usage,
                "limit_bytes": limit,
                "ratio": ratio,
                "oom_kill": oom_kills,
            }
            if oom_kills > 0:
                problems.append(f"cgroup oom_kill={oom_kills}（要求为 0）")
            if limit > 0 and ratio >= 0.85:
                problems.append(f"cgroup 内存水位过高（{ratio:.1%} >= 85%）")
        except (OSError, ValueError) as exc:
            details["cgroup_error"] = str(exc)

    return {"ok": len(problems) == 0, "skipped": False, "details": details, "problems": problems}


def run_verify(
    source: Path,
    target: Path,
    pmap: PathMap,
    direction: str,
    *,
    relay_url: str = "",
    key_file: Path | None = None,
    web_config: Path | None = None,
    retired_node: str = "",
    lock_root: Path | None = None,
    doctor_cmd: list[str] | None = None,
    cgroup_mem_dir: Path | None = None,
    require_agy: bool = False,
    skip_runtime: bool = False,
    skip_relay: bool = False,
) -> dict[str, Any]:
    """Run all 5 cutover verification checks and return an aggregate structured report."""
    c1 = check_1_files_and_hashes(source, target)
    c2 = check_2_dirty_paths(target, pmap, direction)
    c3 = check_3_toolchain_and_creds(
        lock_root=lock_root,
        require_agy=require_agy,
        skip=skip_runtime,
    )
    c4 = check_4_relay_nodes(
        relay_url=relay_url,
        key_file=key_file,
        web_config=web_config,
        retired_node=retired_node,
        skip=skip_relay,
    )
    c5 = check_5_runtime_and_doctor(
        doctor_cmd=doctor_cmd,
        cgroup_mem_dir=cgroup_mem_dir,
        skip=skip_runtime,
    )
    checks = {
        "1_files_and_hashes": c1,
        "2_dirty_paths": c2,
        "3_toolchain_and_creds": c3,
        "4_relay_nodes": c4,
        "5_runtime_and_doctor": c5,
    }
    overall = all(bool(item.get("ok")) for item in checks.values())
    return {"ok": overall, "direction": direction, "checks": checks}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Covey 双向无损切主、路径可逆改写与 5 项校验工具")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name in ("plan", "sync"):
        p = sub.add_parser(name, help="预览同步计划" if name == "plan" else "执行状态同步与路径改写")
        p.add_argument("--source", required=True, help="源主节点状态目录")
        p.add_argument("--target", required=True, help="目标主节点状态目录")
        p.add_argument("--path-map", required=True, help="显式双向路径映射表 JSON")
        p.add_argument("--direction", required=True, choices=DIRECTIONS, help="切换方向")
        if name == "sync":
            p.add_argument("--dry-run", action="store_true", help="仅演练输出计划，不写入目标目录")
            p.add_argument("--clean-target", action="store_true", help="同步前清空已存在的目标目录")

    rw = sub.add_parser("rewrite", help="仅对目标状态目录执行原地双向可逆路径改写")
    rw.add_argument("--target", required=True, help="目标状态目录")
    rw.add_argument("--path-map", required=True, help="显式双向路径映射表 JSON")
    rw.add_argument("--direction", required=True, choices=DIRECTIONS, help="切换方向")
    rw.add_argument("--dry-run", action="store_true", help="仅预览改写，不写回文件")

    vf = sub.add_parser("verify", help="执行 5 项自动化割接校验")
    vf.add_argument("--source", required=True, help="源主节点状态目录")
    vf.add_argument("--target", required=True, help="目标主节点状态目录")
    vf.add_argument("--path-map", required=True, help="显式双向路径映射表 JSON")
    vf.add_argument("--direction", required=True, choices=DIRECTIONS, help="切换方向")
    vf.add_argument("--relay-url", default="", help="中转根地址（Check 4）")
    vf.add_argument("--relay-key-file", default="", help="中转 OpenAPI 密钥文件（Check 4）")
    vf.add_argument("--web-config", default="", help="Covey web.json（Check 4 替代 --relay-url/--relay-key-file）")
    vf.add_argument("--retired-node", default="", help="应已清零的旧副节点名（如 rubrics）")
    vf.add_argument("--lock-root", default="", help="锁目录路径（Check 3 可写锁验证）")
    vf.add_argument("--doctor-script", default="", help="bin/covey_doctor.py 路径（Check 5）")
    vf.add_argument("--cgroup-dir", default="", help="cgroup 内存目录（默认 /sys/fs/cgroup/memory）")
    vf.add_argument("--require-agy", action="store_true", help="Check 3 要求 agy login --status 通过")
    vf.add_argument("--skip-runtime", action="store_true", help="离线演练模式：跳过 Check 3 与 Check 5")
    vf.add_argument("--skip-relay", action="store_true", help="离线演练模式：跳过 Check 4")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    pmap = load_path_map(Path(args.path_map))

    if args.cmd == "plan":
        report = plan_sync(Path(args.source), Path(args.target), pmap, args.direction)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "sync":
        report = run_sync(
            Path(args.source),
            Path(args.target),
            pmap,
            args.direction,
            dry_run=args.dry_run,
            clean_target=args.clean_target,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "rewrite":
        report = rewrite_directory(Path(args.target), pmap, args.direction, dry_run=args.dry_run)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if not report["parse_errors"] else 1

    if args.cmd == "verify":
        doctor_cmd = [sys.executable, "-B", args.doctor_script, "--runtime-only"] if args.doctor_script else None
        report = run_verify(
            Path(args.source),
            Path(args.target),
            pmap,
            args.direction,
            relay_url=args.relay_url,
            key_file=Path(args.relay_key_file) if args.relay_key_file else None,
            web_config=Path(args.web_config) if args.web_config else None,
            retired_node=args.retired_node,
            lock_root=Path(args.lock_root) if args.lock_root else None,
            doctor_cmd=doctor_cmd,
            cgroup_mem_dir=Path(args.cgroup_dir) if args.cgroup_dir else None,
            require_agy=args.require_agy,
            skip_runtime=args.skip_runtime,
            skip_relay=args.skip_relay,
        )
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0 if report["ok"] else 1

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
