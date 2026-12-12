"""Persisted model defaults with per-job configuration snapshots."""

from __future__ import annotations

import dataclasses
import logging
import os
import shutil
import threading
from pathlib import Path

from covey.core import budgets
from covey.core.topics import read_topic, workspace_locked
from covey.core.state import read_json

LOG = logging.getLogger(__name__)
_IGNORED_LOCK = threading.Lock()
_IGNORED_LOGGED: set[str] = set()


def binary_fingerprint(command: str):
    """Stat-only fingerprint of a CLI binary resolved on PATH; changes when the binary is upgraded."""
    if not command:
        return None
    found = shutil.which(command)
    if not found:
        return None
    try:
        real = os.path.realpath(found)
        st = os.stat(real)
    except OSError:
        return None
    return real, st.st_mtime_ns, st.st_size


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
    """Stat-only fingerprint of Codex's ``models_cache.json``."""
    try:
        st = os.stat(codex_home(root) / "models_cache.json")
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size


def model_catalog(root=None):
    """Codex's visible models by slug, from ``models_cache.json`` under ``root`` (default ``$CODEX_HOME``, else
    ``~/.codex``; a device's turn passes the copy of the device's own, core/devices.py ``codex_root``)."""
    try:
        cache = read_json(codex_home(root) / "models_cache.json")
    except (ValueError, OSError):
        return {}
    rows = cache.get("models", []) if isinstance(cache, dict) else []
    if not isinstance(rows, list):
        return {}
    return {row["slug"]: row for row in rows if isinstance(row, dict) and row.get("visibility") == "list"
            and isinstance(row.get("slug"), str) and row["slug"]}


def settings_path(ctx):
    return Path(ctx.options.get("model_settings_path") or ctx.state_dir / "model-settings.json")


def _note_ignored_legacy(path: Path) -> None:
    """Log once per process when a retired on-disk model-settings file is still present."""
    key = str(path)
    with _IGNORED_LOCK:
        if key in _IGNORED_LOGGED:
            return
    try:
        if not path.exists():
            return
    except OSError:
        return
    with _IGNORED_LOCK:
        if key in _IGNORED_LOGGED:
            return
        _IGNORED_LOGGED.add(key)
    LOG.warning("legacy model settings file ignored: %s (using runtime defaults and topic snapshot)", path)


def settings(ctx):
    _note_ignored_legacy(settings_path(ctx))
    return ctx.model, ctx.effort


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
        """The model and effort a job here runs with. Legacy on-disk model-settings files are
        ignored (with a one-time warning when present); a topic's snapshot overrides the Harness's
        configured defaults. A topic without a snapshot runs on the Harness's current defaults."""
        legacy = self.harness.model_settings_path(ctx.state_dir)
        ctx = dataclasses.replace(ctx, options={**ctx.options, "model_settings_path": str(legacy)})
        _note_ignored_legacy(legacy)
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
        # A topic on a removed provider's model is frozen (core/migrate.py retired-topics): its message never comes here.
        self.harness.refuse_while_unavailable()
        saved = "" if ctx.effort == "default" else ctx.effort
        # A saved budget the model no longer lists (a topic bound before its catalog changed) runs at the level every card
        # draws for it (core/budgets.py), so an older topic goes on instead of being refused by its backend below.
        effort = budgets.lookup(ctx.state_dir, self.harness.spec.name, ctx.model).runs(saved)
        # A level the model no longer lists says so in bridge.log (none saved taking the default is the usual case).
        if saved and saved not in budgets.RETIRED_OPTIONS and effort != saved:
            LOG.warning("model settings budget %s/%s: saved %r runs as %r", self.harness.spec.name, ctx.model, saved, effort)
        if effort != ctx.effort:
            ctx = dataclasses.replace(ctx, effort=effort)
        normalizer = getattr(self.harness.backend, "normalize_model_settings", None)
        missing_model = not ctx.model or ctx.model == "default"
        missing_effort = not ctx.effort and getattr(self.harness.backend, "resolve_empty_effort_on_submit", False)
        if (missing_model or missing_effort) and callable(normalizer):
            model, effort = normalizer(ctx, ctx.model, ctx.effort)
            return dataclasses.replace(ctx, model=model, effort=effort)
        model, effort = self.effort_preset(ctx, ctx.model, ctx.effort)
        if callable(normalizer) and getattr(self.harness.backend, "normalize_non_empty_on_submit", True):
            try:
                model, effort = normalizer(ctx, model, effort)
            except (RuntimeError, OSError) as exc:
                LOG.warning("model settings normalize skipped for %s/%s: %s", self.harness.spec.name, model, type(exc).__name__)
        if (model, effort) != (ctx.model, ctx.effort):
            return dataclasses.replace(ctx, model=model, effort=effort)
        return ctx

    def effort_preset(self, ctx, model, effort):
        """Where each budget is its own provider (a backend's ``preset_for_effort``), a new job runs the provider of its budget."""
        switch = getattr(self.harness.backend, "preset_for_effort", None)
        return switch(ctx, model, effort) if callable(switch) and model and effort else (model, effort)
