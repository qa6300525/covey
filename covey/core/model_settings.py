"""Persisted model defaults with per-job configuration snapshots."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import shutil
import threading
from pathlib import Path

from covey.core.providers import retired_provider, retired_provider_notice
from covey.core.topics import read_topic, workspace_locked
from covey.core.state import read_json


try:
    import tomllib
except ModuleNotFoundError:
    from covey.core import toml_compat as tomllib


def _catalog_file(root: Path) -> Path | None:
    """Resolve ``model_catalog_json`` from ``<root>/config.toml`` when configured (e.g. Magpie)."""
    cfg = root / "config.toml"
    try:
        data = tomllib.loads(cfg.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return None
    raw = data.get("model_catalog_json")
    if not isinstance(raw, str) or not raw.strip():
        return None
    path = Path(raw.strip()).expanduser()
    return path if path.is_absolute() else (root / path)


def _read_catalog_rows(path: Path) -> dict:
    try:
        cache = read_json(path)
    except (ValueError, OSError):
        return {}
    rows = cache.get("models", []) if isinstance(cache, dict) else []
    if not isinstance(rows, list):
        return {}
    return {row["slug"]: row for row in rows if isinstance(row, dict) and row.get("visibility") == "list"
            and isinstance(row.get("slug"), str) and row["slug"]}


_CODEX_FP_LOCK = threading.Lock()
_CODEX_FP_CACHE: dict[str, tuple[tuple[int, int], tuple]] = {}
_INTERPRETERS = frozenset({"python", "python3", "node", "nodejs", "bash", "sh", "zsh", "dash", "ruby", "perl"})


def _is_interpreter(command: str) -> bool:
    base = Path(command).name.lower()
    return base in _INTERPRETERS or base.startswith("python3.") or base.startswith("python2.")


def _file_mark(path: str) -> tuple[str, int, int] | None:
    try:
        real = os.path.realpath(path)
        st = os.stat(real)
    except OSError:
        return None
    return real, st.st_mtime_ns, st.st_size


def binary_fingerprint(command: str):
    """Stat-only fingerprint of a CLI binary resolved on PATH; changes when the binary is upgraded."""
    if not command:
        return None
    found = shutil.which(command)
    if not found:
        return None
    return _file_mark(found)


def command_fingerprint(argv):
    """Stat-only fingerprint of a Harness command argv: resolves the executable and, for script interpreters, the
    target script file so custom ``--*-cmd`` binaries and wrapper scripts wake catalog refresh reliably."""
    if not argv:
        return None
    parts = [str(part) for part in ([argv] if isinstance(argv, (str, Path)) else argv) if str(part)]
    if not parts:
        return None
    index = 0
    if Path(parts[0]).name == "env":
        index = 1
        while index < len(parts) and (parts[index].startswith("-") or "=" in parts[index]):
            index += 1
        if index >= len(parts):
            return None
    exe = parts[index]
    bin_fp = binary_fingerprint(exe)
    if bin_fp is None:
        candidate = os.path.expanduser(exe)
        if (os.sep in candidate or (os.altsep and os.altsep in candidate)) and os.path.isfile(candidate):
            bin_fp = _file_mark(candidate)
    if bin_fp is None:
        return None
    if not (_is_interpreter(exe) or _is_interpreter(bin_fp[0])):
        return bin_fp
    for token in parts[index + 1:]:
        if token in ("-c", "-m", "-e"):
            break
        if token.startswith("-"):
            continue
        candidate = os.path.expanduser(token)
        if os.path.isfile(candidate):
            script_fp = _file_mark(candidate)
            if script_fp is not None:
                return bin_fp, script_fp
        break
    return bin_fp


def codex_home(root=None) -> Path:
    if root is not None:
        return Path(root)
    home = os.environ.get("CODEX_HOME", "").strip()
    return Path(home).expanduser() if home else Path.home() / ".codex"


def codex_cache_version(root=None) -> str:
    """``client_version`` recorded inside ``models_cache.json``, or '' when absent/unreadable."""
    try:
        cache = read_json(codex_home(root) / "models_cache.json")
    except (ValueError, OSError):
        return ""
    ver = cache.get("client_version", "") if isinstance(cache, dict) else ""
    return ver.strip() if isinstance(ver, str) else ""


def codex_cache_fingerprint(root=None):
    """Semantic fingerprint of Codex's ``models_cache.json`` (stat fast-path; ignores ``fetched_at`` churn)."""
    path = codex_home(root) / "models_cache.json"
    try:
        st = os.stat(path)
    except OSError:
        return None
    stat_key = (st.st_mtime_ns, st.st_size)
    cache_key = str(path)
    with _CODEX_FP_LOCK:
        hit = _CODEX_FP_CACHE.get(cache_key)
        if hit is not None and hit[0] == stat_key:
            return hit[1]
    try:
        data = read_json(path)
    except (ValueError, OSError):
        return ("raw", stat_key)
    if not isinstance(data, dict):
        return ("raw", stat_key)
    ver = data.get("client_version")
    client_version = ver.strip() if isinstance(ver, str) else ""
    rows = data.get("models")
    visible = []
    if isinstance(rows, list):
        for row in rows:
            if not isinstance(row, dict) or row.get("visibility") != "list":
                continue
            slug = row.get("slug")
            if not isinstance(slug, str) or not slug:
                continue
            raw_levels = row.get("supported_reasoning_levels")
            levels = [
                item["effort"]
                for item in (raw_levels if isinstance(raw_levels, list) else ())
                if isinstance(item, dict) and isinstance(item.get("effort"), str) and item["effort"]
            ]
            visible.append((
                slug,
                str(row.get("display_name") or ""),
                str(row.get("default_reasoning_level") or ""),
                levels,
            ))
    payload = json.dumps({"v": client_version, "m": visible}, ensure_ascii=False, separators=(",", ":"))
    semantic = ("semantic", client_version, hashlib.sha256(payload.encode("utf-8")).hexdigest())
    with _CODEX_FP_LOCK:
        if len(_CODEX_FP_CACHE) >= 64:
            _CODEX_FP_CACHE.clear()
        _CODEX_FP_CACHE[cache_key] = (stat_key, semantic)
    return semantic


def model_catalog(root=None):
    """Codex's visible models by slug, from ``model_catalog_json`` in ``config.toml`` (when set, e.g. Magpie)
    and ``models_cache.json`` under ``root`` (default ``$CODEX_HOME``, else ``~/.codex``; a device's turn passes
    the copy of the device's own, core/devices.py ``codex_root``)."""
    root = codex_home(root)
    found = _read_catalog_rows(root / "models_cache.json")
    extra_path = _catalog_file(root)
    if extra_path is not None:
        extra = _read_catalog_rows(extra_path)
        if extra:
            found = {**extra, **{k: v for k, v in found.items() if k not in extra}}
    return found


def settings_path(ctx):
    return Path(ctx.options.get("model_settings_path") or ctx.state_dir / "model-settings.json")


def _saved_settings(ctx):
    try:
        data = read_json(settings_path(ctx))
        if isinstance(data["model"], str) and isinstance(data["effort"], str):
            return data["model"], data["effort"]
    except (ValueError, OSError, KeyError, TypeError):
        pass
    return None


def settings(ctx):
    saved = _saved_settings(ctx)
    return saved if saved is not None else (ctx.model, ctx.effort)


def recorded_work_mode(record):
    """A record's work mode; a record from before modes, or of the default mode, has none."""
    mode = record.get("work_mode", "")
    return mode if isinstance(mode, str) else ""


def recorded_model_settings(ctx, record):
    """Preserve explicit defaults while retaining the legacy missing-model rule."""
    model, effort = record.get("model"), record.get("effort")
    explicit = record.get("model_settings_snapshot") is True
    if explicit:
        if not isinstance(model, str) or not isinstance(effort, str):
            raise ValueError("任务的模型参数快照缺失或损坏，已拒绝使用当前设置替代")
        return model, effort, True
    if isinstance(model, str) and model:
        return model, effort if isinstance(effort, str) else ctx.effort, True
    # Old manually constructed jobs used an empty model to mean "use context".
    return ctx.model, ctx.effort, False


def strict_recorded_model_settings(record, *, native_default_model=True):
    """Read original settings for an explicit retry or question continuation."""
    model, effort = record.get("model"), record.get("effort")
    if (not isinstance(model, str) or not isinstance(effort, str)
            or (not model and (not native_default_model or record.get("model_settings_snapshot") is not True))):
        raise ValueError("原任务的模型参数快照缺失或损坏，未启动任务；请核查原任务后另开独立任务")
    return model, effort


class ModelSettings:
    """One Harness's model and effort: its saved defaults, a topic's snapshot over them,
    and what a new job runs with. ``harness``: whose backend, catalog and settings file."""

    def __init__(self, harness) -> None:
        self.harness = harness

    def backend_model_catalog(self, ctx):
        provider = getattr(self.harness.backend, "model_catalog", None)
        if callable(provider):
            return provider(ctx)
        # Other backends must never inherit Codex's model directory.
        return model_catalog() if self.harness.spec.name == "codex" else {}

    def configured_context(self, ctx):
        """The model and effort a job here runs with. Each Harness keeps its own defaults
        (model-settings/<harness>.json); a topic's snapshot overrides them. A topic without
        one (from before snapshots) runs on its Harness's current defaults."""
        ctx = dataclasses.replace(ctx, options={**ctx.options, "model_settings_path": str(
            self.harness.model_settings_path(ctx.state_dir))})
        if self.harness.spec.name == "codex" or callable(getattr(self.harness.backend, "model_catalog", None)):
            model, effort = settings(ctx)
            ctx = dataclasses.replace(ctx, model=model, effort=effort)
        if not ctx.topic_id:
            return ctx
        # Without LOCK: topic.json is replaced whole, so this reads one version, and every route of a message or a click
        # comes here (a read hung on the network disk under LOCK held up all of them, T680).
        data = read_topic(ctx)
        if not data.get("model_settings_snapshot"):
            return ctx
        if not isinstance(data.get("model"), str) or not isinstance(data.get("effort"), str):
            raise ValueError("本话题模型配置损坏，未使用其他话题的设置替代")
        return dataclasses.replace(ctx, model=data["model"], effort=data["effort"], work_mode=recorded_work_mode(data))

    def prepare_submission_context(self, ctx):
        """Resolve a native default only for new jobs, not for control commands. A topic
        without its three selections waits for them as it is. The backend's startup check runs
        on the worker before the job (it can take a minute); a check that failed just now
        refuses the job here, before it is queued."""
        if not workspace_locked(ctx):
            return ctx  # Initial messages wait for all three selections.
        removed = retired_provider(ctx.model)
        if removed:
            raise ValueError(retired_provider_notice(removed))
        self.harness.refuse_while_unavailable()
        normalizer = getattr(self.harness.backend, "normalize_model_settings", None)
        if not ctx.model and callable(normalizer):
            model, effort = normalizer(ctx, ctx.model, ctx.effort)
            return dataclasses.replace(ctx, model=model, effort=effort)
        model, effort = self.effort_preset(ctx, ctx.model, ctx.effort)
        if (model, effort) != (ctx.model, ctx.effort):
            return dataclasses.replace(ctx, model=model, effort=effort)
        return ctx

    def effort_preset(self, ctx, model, effort):
        """Where each budget is its own provider (a backend's ``preset_for_effort``), a new job runs the provider of its budget."""
        switch = getattr(self.harness.backend, "preset_for_effort", None)
        return switch(ctx, model, effort) if callable(switch) and model and effort else (model, effort)
