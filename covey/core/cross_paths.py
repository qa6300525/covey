"""Bidirectional cross-host path mapping, remote executor lookup, and shared file-access security checks.

Reads an optional explicit ``COVEY_PATH_MAP`` JSON file (or auto-discovers ``<data_home>/staging/path-map.json`` and
``<data_home>/path-map.json`` when present) and merges ``exec_targets.json`` ``remote_root <-> workdir`` entries.
Zero external dependencies (stdlib plus ``core/env``, ``core/paths``, ``core/exec_targets``). When neither a path-map
nor ``COVEY_EXEC_TARGETS`` is configured, mapping helpers return ``None`` and leave default single-host behavior
unchanged.
"""
from __future__ import annotations

import dataclasses
import json
import os
import platform
from pathlib import Path
from typing import Mapping

import covey.core.env as cenv
from covey.core import exec_targets
from covey.core.paths import data_home

PATH_MAP_ENV = "COVEY_PATH_MAP"

SENSITIVE_DIRS = frozenset({".ssh", ".gnupg", ".aws", ".kube", "keychains"})
SENSITIVE_NAMES = frozenset({
    ".netrc", ".npmrc", ".pypirc",
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa",
    "web-openapi.key", "credentials.json", "secrets.json", "auth.json",
    "token.json", "key.json",
})
SENSITIVE_SUFFIXES = frozenset({".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx"})

# Extensions that must never be auto-executed via remote open/cache push (reveal in Finder only).
DANGEROUS_OPEN_SUFFIXES = frozenset({
    ".app", ".command", ".pkg", ".dmg", ".workflow", ".scpt", ".applescript", ".terminal",
    ".sh", ".zsh", ".bash", ".bat", ".cmd", ".exe", ".msi", ".ps1", ".vbs",
})


def _clean_prefix(raw: str) -> str:
    text = str(raw or "").strip()
    if len(text) > 1:
        text = text.rstrip("/")
    return text


def _path_parts_lower(raw: str | Path) -> tuple[set[str], str, str]:
    text = str(raw or "").strip()
    p = Path(text)
    parts = {part.lower() for part in p.parts}
    name = p.name.lower()
    suffix = p.suffix.lower()
    return parts, name, suffix


def is_sensitive_path(path: str | Path, *, data_home_dir: Path | None = None) -> bool:
    """Return True if ``path`` points to credentials, keys, env secrets, or ``<data_home>/secrets``."""
    raw_text = str(path or "").strip()
    if not raw_text:
        return False
    parts_lower, name_lower, suffix_lower = _path_parts_lower(raw_text)
    if (
        parts_lower & SENSITIVE_DIRS
        or name_lower in SENSITIVE_NAMES
        or name_lower == ".env"
        or name_lower.startswith(".env.")
        or suffix_lower in SENSITIVE_SUFFIXES
    ):
        return True
    # Block <COVEY_DATA_HOME>/secrets subtree regardless of filename.
    try:
        dh = (data_home_dir or data_home()).resolve(strict=False)
        secrets_dir = dh / "secrets"
        candidate = Path(raw_text).expanduser().resolve(strict=False)
        if candidate == secrets_dir or secrets_dir in candidate.parents:
            return True
    except OSError:
        pass
    # Also catch unmapped remote paths ending under covey-data/secrets/...
    norm = raw_text.replace("\\", "/").lower()
    if "/covey-data/secrets/" in norm or norm.endswith("/covey-data/secrets"):
        return True
    return False


def is_dangerous_open_ext(path: str | Path) -> bool:
    """Return True for executable/script/installer suffixes that must not auto-launch remotely."""
    return Path(str(path or "")).suffix.lower() in DANGEROUS_OPEN_SUFFIXES


def current_host_side(system_name: str | None = None) -> str:
    """Return 'mac' on macOS, 'rubrics' on Linux/other POSIX hosts."""
    sys_name = (system_name or platform.system()).strip().lower()
    return "mac" if sys_name == "darwin" else "rubrics"


@dataclasses.dataclass(frozen=True)
class PathPair:
    """One prefix mapping between a remote node path and a local host path."""

    remote_node: str
    remote_prefix: str
    local_prefix: str
    explicit: bool = True


@dataclasses.dataclass(frozen=True)
class CrossPathTable:
    """Bidirectional prefix table built from path-map.json and exec_targets.json."""

    host_side: str
    remote_node: str
    remote_home: str
    local_home: str
    pairs: tuple[PathPair, ...]

    def _ordered_by_remote(self, node: str | None = None) -> list[PathPair]:
        items = [p for p in self.pairs if not node or p.remote_node.lower() == node.lower()]
        return sorted(items, key=lambda p: len(p.remote_prefix), reverse=True)

    def _ordered_by_local(self, node: str | None = None, *, explicit_only: bool = False) -> list[PathPair]:
        items = [
            p for p in self.pairs
            if (not node or p.remote_node.lower() == node.lower())
            and (not explicit_only or p.explicit)
        ]
        return sorted(items, key=lambda p: len(p.local_prefix), reverse=True)

    def map_to_local(self, raw_path: str, *, node: str | None = None) -> Path | None:
        """Map a remote path prefix (longest match) to a local ``Path``."""
        text = _clean_prefix(raw_path)
        if not text:
            return None
        for pair in self._ordered_by_remote(node):
            rp = pair.remote_prefix
            if text == rp:
                return Path(pair.local_prefix)
            if text.startswith(rp + "/"):
                rel = text[len(rp) + 1:]
                return Path(pair.local_prefix) / rel
        return None

    def map_to_remote(
        self,
        local_path: str | Path,
        *,
        node: str | None = None,
        explicit_only: bool = False,
    ) -> tuple[str, str] | None:
        """Map a local path prefix (longest match) to ``(remote_node, remote_path)``."""
        text = _clean_prefix(str(local_path or ""))
        if not text:
            return None
        for pair in self._ordered_by_local(node, explicit_only=explicit_only):
            lp = pair.local_prefix
            if text == lp:
                return pair.remote_node, pair.remote_prefix
            if text.startswith(lp + "/"):
                rel = text[len(lp) + 1:]
                return pair.remote_node, f"{pair.remote_prefix}/{rel}"
        return None

    def infer_remote_node(self, raw_path: str) -> str | None:
        """Return the remote node name if ``raw_path`` looks like a remote-host path."""
        text = _clean_prefix(raw_path)
        if not text:
            return None
        for pair in self._ordered_by_remote():
            rp = pair.remote_prefix
            if text == rp or text.startswith(rp + "/"):
                return pair.remote_node
        if self.remote_home and (text == self.remote_home or text.startswith(self.remote_home + "/")):
            return self.remote_node
        if self.host_side != "mac" and text.startswith("/Users/"):
            return self.remote_node or "mac"
        if self.host_side == "mac" and text.startswith("/home/"):
            return self.remote_node or "rubrics"
        return None


def discover_path_map_file(environ: Mapping[str, str] | None = None) -> Path | None:
    """Locate the path-map JSON file from ``COVEY_PATH_MAP`` or default data_home locations."""
    env = os.environ if environ is None else environ
    explicit = cenv.get(PATH_MAP_ENV, "", env).strip()
    if explicit:
        if explicit.lower() in {"0", "false", "no", "off"}:
            return None
        p = Path(explicit).expanduser().resolve(strict=False)
        return p if p.is_file() else None
    try:
        dh = data_home()
    except OSError:
        return None
    for candidate in (dh / "staging" / "path-map.json", dh / "path-map.json"):
        if candidate.is_file():
            return candidate
    return None


def load_cross_path_table(
    environ: Mapping[str, str] | None = None,
    *,
    system_name: str | None = None,
) -> CrossPathTable:
    """Build the bidirectional mapping table for the current host (Mac or Linux/rubrics)."""
    side = current_host_side(system_name)
    other = "rubrics" if side == "mac" else "mac"
    remote_node = other
    remote_home = ""
    local_home = ""
    pairs: list[PathPair] = []
    seen: set[tuple[str, str, str]] = set()

    def add_pair(node: str, r_pref: str, l_pref: str, *, explicit: bool = True) -> None:
        rn = str(node or "").strip().lower()
        rp = _clean_prefix(r_pref)
        lp = _clean_prefix(l_pref)
        if not rn or not rp or not lp:
            return
        key = (rn, rp, lp)
        if key in seen:
            return
        seen.add(key)
        pairs.append(PathPair(remote_node=rn, remote_prefix=rp, local_prefix=lp, explicit=explicit))

    pm_file = discover_path_map_file(environ)
    if pm_file is not None:
        try:
            data = json.loads(pm_file.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            data = None
        if isinstance(data, dict):
            local_meta = data.get(side) if isinstance(data.get(side), dict) else {}
            remote_meta = data.get(other) if isinstance(data.get(other), dict) else {}
            remote_node = str(remote_meta.get("node_name") or other).strip().lower() or other
            remote_home = _clean_prefix(str(remote_meta.get("home_dir") or ""))
            local_home = _clean_prefix(str(local_meta.get("home_dir") or ""))
            raw_pairs = data.get("path_pairs")
            if isinstance(raw_pairs, list):
                for item in raw_pairs:
                    if not isinstance(item, dict):
                        continue
                    add_pair(remote_node, str(item.get(other) or ""), str(item.get(side) or ""))
            for key in ("state_dir", "data_home", "home_dir"):
                add_pair(remote_node, str(remote_meta.get(key) or ""), str(local_meta.get(key) or ""), explicit=False)

    # Merge remote_root <-> workdir pairs declared in exec_targets.json (when enabled).
    if exec_targets.enabled(environ):
        loaded = exec_targets.load_result(environ)
        for target in loaded.targets.values():
            if target.config_error or not target.node:
                continue
            if target.remote_root and target.workdir:
                # Only treat POSIX remote_root as prefix-mappable on POSIX hosts; keep Windows paths distinct.
                rr = _clean_prefix(target.remote_root)
                if rr.startswith("/"):
                    add_pair(target.node, rr, str(target.workdir))

    return CrossPathTable(
        host_side=side,
        remote_node=remote_node,
        remote_home=remote_home,
        local_home=local_home,
        pairs=tuple(pairs),
    )


def is_remote_placeholder_dir(path: str | Path, environ: Mapping[str, str] | None = None) -> exec_targets.ExecTarget | None:
    """Return the ``ExecTarget`` if ``path`` equals or lies inside a configured remote placeholder ``workdir``."""
    if not exec_targets.enabled(environ):
        return None
    try:
        resolved = Path(path).expanduser().resolve(strict=False)
    except OSError:
        return None
    loaded = exec_targets.load_result(environ)
    for target in loaded.targets.values():
        if target.config_error or not target.remote_root:
            continue
        if resolved == target.workdir or target.workdir in resolved.parents:
            return target
    return None


def find_remote_target(
    node_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    *,
    system_name: str | None = None,
) -> exec_targets.ExecTarget | None:
    """Return a valid configured ``ExecTarget`` for ``node_name`` (defaults to opposite host node)."""
    if not exec_targets.enabled(environ):
        return None
    loaded = exec_targets.load_result(environ)
    if loaded.error or not loaded.targets:
        return None
    wanted = (node_name or ("rubrics" if current_host_side(system_name) == "mac" else "mac")).strip().lower()
    fallback: exec_targets.ExecTarget | None = None
    for target in loaded.targets.values():
        if target.config_error or not target.relay_url or not target.key_file:
            continue
        if target.node.strip().lower() == wanted:
            # Prefer a general node target without narrow remote_root if available, else first valid match.
            if not target.remote_root:
                return target
            if fallback is None:
                fallback = target
    return fallback
