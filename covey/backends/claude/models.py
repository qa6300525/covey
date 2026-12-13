"""Public model metadata from the Claude initialization response, never account data."""

from __future__ import annotations

import dataclasses
import logging
import re
import subprocess
import threading
import time
from pathlib import Path

from covey.backends.claude.argv import stream_argv
from covey.backends.claude.process import ClaudeProcess
from covey.backends.claude.sessions import claude_projects_root
from covey.core.defaults import ULTRACODE, ULTRACODE_RUNS_AS
from covey.core.state import read_json, write_json

LOG = logging.getLogger(__name__)
_LOCK = threading.RLock()
_CACHE = {}
EFFORTS = frozenset({"low", "medium", "high", "xhigh", "max", ULTRACODE})
_CONTEXT_TAG_RE = re.compile(r"\[[^\]]*\]$")


def _strip_context_tag(slug: str) -> str:
    return _CONTEXT_TAG_RE.sub("", str(slug or "").strip())


def _parse_capability_efforts(raw_caps: str) -> dict[str, list[str]]:
    """Parse ``CLAUDE_CODE_MODEL_CAPABILITIES`` (``slug=effort,xhigh_effort,max_effort;...``) into effort lists."""
    parsed: dict[str, list[str]] = {}
    for entry in str(raw_caps or "").split(";"):
        slug, sep, flags_raw = entry.strip().partition("=")
        slug = slug.strip()
        if not sep or not slug:
            continue
        flags = {f.strip() for f in flags_raw.split(",") if f.strip()}
        if "effort" not in flags:
            continue
        levels = ["low", "medium", "high"]
        if "xhigh_effort" in flags:
            levels.append("xhigh")
        if "max_effort" in flags:
            levels.append("max")
        parsed[slug] = levels_with_ultracode(levels)
        parsed[_strip_context_tag(slug)] = parsed[slug]
    return parsed


def merge_picker_settings(catalog: dict, env: dict | None = None) -> dict:
    """Enrich ``catalog`` with channel labels and missing models from ``~/.claude/settings.json``'s ``modelPicker``."""
    settings_file = claude_projects_root(env).parent / "settings.json"
    try:
        settings = read_json(settings_file)
    except (OSError, ValueError):
        return catalog
    if not isinstance(settings, dict):
        return catalog
    picker = settings.get("modelPicker")
    options = picker.get("options") if isinstance(picker, dict) else None
    if not isinstance(options, list) or not options:
        return catalog
    settings_env = settings.get("env") if isinstance(settings.get("env"), dict) else {}
    cap_efforts = _parse_capability_efforts(settings_env.get("CLAUDE_CODE_MODEL_CAPABILITIES", ""))
    updated = dict(catalog)
    ordered_keys: list[str] = []
    for opt in options:
        if not isinstance(opt, dict):
            continue
        raw_slug = str(opt.get("model") or "").strip()
        if not raw_slug:
            continue
        bare_slug = _strip_context_tag(raw_slug)
        label = str(opt.get("label") or "").strip()
        desc = str(opt.get("description") or "").strip()
        target_slug = bare_slug if bare_slug in updated else (raw_slug if raw_slug in updated else bare_slug)
        existing = updated.get(target_slug)
        if existing is not None:
            updated[target_slug] = {
                **existing,
                "display_name": label or existing.get("display_name") or target_slug,
                **({"description": desc} if desc else {}),
            }
        else:
            levels = cap_efforts.get(raw_slug) or cap_efforts.get(bare_slug) or []
            updated[target_slug] = catalog_row(target_slug, label or target_slug, desc, levels, "")
        if target_slug not in ordered_keys:
            ordered_keys.append(target_slug)
    # Place non-picker entries first/after cleanly while keeping picker options in their configured order.
    result: dict = {}
    for k, v in updated.items():
        if "/" not in k and k not in ordered_keys:
            result[k] = v
    for k in ordered_keys:
        if k in updated:
            result[k] = updated[k]
    for k, v in updated.items():
        if k not in result:
            result[k] = v
    return result


def levels_with_ultracode(efforts):
    """``efforts`` with ``ultracode`` added where ``xhigh`` is offered, as on Claude Code's own models."""
    efforts = list(efforts)
    return efforts + [ULTRACODE] if ULTRACODE_RUNS_AS in efforts and ULTRACODE not in efforts else efforts


def catalog_row(slug, display_name, description, efforts, default):
    """One model of Claude's list."""
    return {"slug": slug, "display_name": display_name, "description": description, "visibility": "list",
            "supported_reasoning_levels": [{"effort": effort} for effort in levels_with_ultracode(efforts)],
            "default_reasoning_level": default}


# Claude Code lists a gateway's models (claude-opus-5, …) from one cache filed under the base URL it was
# fetched from, refreshed in the background, so a probe after another Claude Code fetched it from another base URL
# comes back without any of them (Opus 5 left the launch and 换配置 menus for minutes; redacted turns did that
# through their relay until they stopped fetching it). The last list that had
# them stands in for this long.
GATEWAY_KEEP = 24 * 3600


def keep_gateway_models(ctx, catalog, now=None):
    """``catalog`` with the gateway's models of the last probe that listed them, when this one lists none and
    that one was less than GATEWAY_KEEP ago; a probe that lists them is remembered. The gateway's models are the
    full model ids (claude-opus-5, or <gateway>/<model> where a gateway prefixes them); Claude Code's own entries
    are its tier aliases (default, opus, sonnet, haiku, fable)."""
    now = time.time() if now is None else now
    path = Path(ctx.state_dir) / "native-models" / "claude-gateway.json"
    rows = {slug: row for slug, row in catalog.items() if "/" in slug or "-" in slug}
    if rows:
        write_json(path, {"at": now, "models": rows}, ensure_ascii=False)
        return catalog
    try:
        saved = read_json(path)
        if 0 <= now - saved["at"] <= GATEWAY_KEEP and isinstance(saved["models"], dict):
            return {**catalog, **saved["models"]}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return catalog


def normalize_catalog(info):
    rows = info.get("models")
    if not isinstance(rows, list) or not rows:
        raise ValueError("Claude 没有返回可用模型目录，请检查 CLI 版本和授权")
    catalog = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("value"), str) or not row["value"].strip():
            raise ValueError("Claude 模型目录格式无效")
        slug = row["value"]
        if slug in catalog:
            raise ValueError("Claude 模型目录包含重复标识")
        raw = row.get("supportedEffortLevels", [])
        if not isinstance(raw, list) or any(not isinstance(x, str) or x not in EFFORTS for x in raw):
            raise ValueError("Claude 推理档位格式无效")
        levels = list(dict.fromkeys(raw)) if row.get("supportsEffort") is True else []
        catalog[slug] = catalog_row(slug, str(row.get("displayName") or slug), str(row.get("description") or ""),
                                    levels, "")  # Do not invent a model's default effort.
    return catalog


def saved_native_models(ctx):
    """Claude Code's own native models (its tier aliases without '/' or '-', complementary to ``keep_gateway_models``)
    from the launch list last written (``launch-models/claude.json``), as catalog rows; {} when unavailable."""
    state_dir = getattr(ctx, "state_dir", None)
    if not state_dir:
        return {}
    try:
        saved = read_json(Path(state_dir) / "launch-models" / "claude.json")["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {
        slug: catalog_row(slug, row.get("display_name") or slug, "", row.get("levels") or (), row.get("default") or "")
        for slug, row in saved.items()
        if isinstance(row, dict) and "/" not in slug and "-" not in slug
    }


def model_catalog(backend, ctx, env, *, refresh=False):
    key = (str(ctx.state_dir), str(ctx.workdir), tuple(ctx.backend_cmd))
    with _LOCK:
        cached = _CACHE.get(key)
        if not refresh and cached and time.monotonic() - cached[0] < 60:
            return {
                k: {**v, "supported_reasoning_levels": [dict(x) for x in v["supported_reasoning_levels"]]}
                for k, v in cached[1].items()
            }
        _CACHE.pop(key, None)
        # A fresh context prevents catalog controls from claiming a task's SID
        # or process. Bounded initialization does not submit a model request.
        # The launch-catalog thread (``refresh``) waits longer: at load ~420 Claude Code took over 30 s to answer
        # (the launch card lost its Claude models).
        # It keeps only --claude-login-shell: the probe starts claude as the turns do.
        probe = dataclasses.replace(ctx, timeout=60 if refresh else 30,
                                    options={"login_shell": True} if ctx.options.get("login_shell") else {})
        process = ClaudeProcess(stream_argv(backend, probe, catalog=True), probe, env)
        try:
            catalog = keep_gateway_models(probe, merge_picker_settings(normalize_catalog(process.initialize()), env))
        except subprocess.TimeoutExpired as exc:
            saved_native = saved_native_models(probe)
            if not saved_native:
                raise RuntimeError("Claude 模型目录查询超时，请稍后刷新") from exc
            LOG.warning("Claude model catalog probe timed out; keeping %d saved native model(s)", len(saved_native))
            catalog = keep_gateway_models(probe, merge_picker_settings(saved_native, env))
        finally:
            if not process.close():
                raise RuntimeError("Claude 模型目录进程清理未确认")
        _CACHE[key] = (time.monotonic(), catalog)
        return {
            k: {**v, "supported_reasoning_levels": [dict(x) for x in v["supported_reasoning_levels"]]}
            for k, v in catalog.items()
        }
