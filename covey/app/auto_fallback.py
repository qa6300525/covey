"""Configurable automatic model fallback after repeated resource-unavailability failures.

Disabled by default (``COVEY_AUTO_FALLBACK=0``): when off, retries and failures behave exactly as before.
When enabled, a turn that ends without a reply due to quota exhaustion or model resource unavailability
(``RESOURCE_CODES``) retries up to ``COVEY_AUTO_FALLBACK_RETRIES`` times (default 3) on its current binding;
if it still fails after those retries, the Bridge switches the topic to the configured fallback Harness,
model and budget via ``binding.switch_topic`` and queues a continuation turn on the new binding so context
carries over through ``switch_handoff`` and ``recovery_context``.

Redaction and permission limits (read-only groups, project leads, device workspace declarations) are never
relaxed: an incompatible target cancels the fallback with an explicit reason. A turn already started by
automatic fallback never triggers another automatic fallback or retry loop.
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.app import binding, lead_harness
from covey.app.launch_models import available_models, run_choice
from covey.core import devices, env as cenv, projects
from covey.core.harness import backend_capabilities
from covey.core.redaction import topic_redaction

ENABLED_ENV = "COVEY_AUTO_FALLBACK"
RETRIES_ENV = "COVEY_AUTO_FALLBACK_RETRIES"
HARNESS_ENV = "COVEY_AUTO_FALLBACK_HARNESS"
MODEL_ENV = "COVEY_AUTO_FALLBACK_MODEL"
EFFORT_ENV = "COVEY_AUTO_FALLBACK_EFFORT"

DEFAULT_RETRIES = 3
# Failures with explicit evidence of exhausted quota or unavailable model capacity (never ordinary 5xx /
# server_fault, code errors, policy refusals, authentication/region/workdir errors, or unknown outcomes).
RESOURCE_CODES = frozenset({"rate_limited", "quota_exhausted", "model_unavailable"})
_TRUTHY = frozenset({"1", "true", "yes", "on"})


@dataclasses.dataclass(frozen=True)
class FallbackConfig:
    enabled: bool
    retries: int
    harness: str
    model: str
    effort: str

    @property
    def target_label(self) -> str:
        parts = [self.harness]
        if self.model:
            parts.append(self.model)
        if self.effort:
            parts.append(self.effort)
        return " · ".join(parts) if parts[0] else ""


def _parse_retries(raw) -> int:
    text = str(raw if raw is not None else "").strip()
    if not text:
        return DEFAULT_RETRIES
    try:
        value = int(text)
    except ValueError:
        return DEFAULT_RETRIES
    return value if value >= 0 else DEFAULT_RETRIES


def _env_config() -> FallbackConfig:
    """Read the default automatic-fallback configuration from environment variables."""
    enabled = str(cenv.get(ENABLED_ENV, "0")).strip().lower() in _TRUTHY
    retries = _parse_retries(cenv.get(RETRIES_ENV, str(DEFAULT_RETRIES)))
    harness = str(cenv.get(HARNESS_ENV, "")).strip()
    model = str(cenv.get(MODEL_ENV, "")).strip()
    effort = str(cenv.get(EFFORT_ENV, "")).strip()
    return FallbackConfig(enabled=enabled, retries=retries, harness=harness, model=model, effort=effort)


def config(state_dir=None) -> FallbackConfig:
    """Read the current automatic-fallback configuration, preferring saved settings in ``state_dir`` over env defaults."""
    base = _env_config()
    if state_dir is None:
        return base
    try:
        from covey.core import butler_settings
        saved = butler_settings.load(state_dir).auto_fallback
    except Exception:  # noqa: BLE001 - fall back to env defaults on unreadable settings
        return base
    if saved.enabled is None:
        return base
    retries = saved.retries if saved.retries is not None else base.retries
    return FallbackConfig(
        enabled=saved.enabled,
        retries=retries,
        harness=saved.harness,
        model=saved.model,
        effort=saved.effort,
    )


def enabled(state_dir=None) -> bool:
    """Whether automatic model fallback on resource unavailability is enabled."""
    return config(state_dir).enabled


def same_binding(harness_id: str, model: str, effort: str, cfg: FallbackConfig) -> bool:
    """Whether the current binding already matches the configured fallback target."""
    if not cfg.harness or harness_id != cfg.harness:
        return False
    cur_model = str(model or "").strip()
    cur_effort = str(effort or "").strip()
    if cfg.model and cur_model != cfg.model:
        # Handle combined slug form (e.g. gemini-4-neon-medium vs gemini-4-neon + medium).
        if not (cfg.effort and cur_model == f"{cfg.model}-{cfg.effort}" and not cur_effort):
            return False
    if cfg.effort and cur_effort != cfg.effort:
        if not (cfg.model and cur_model == f"{cfg.model}-{cfg.effort}" and not cur_effort):
            return False
    return True


def resolve_target_model(gateway, new_app, target, cfg: FallbackConfig):
    """Validate and normalize (model, effort, label) against ``new_app``'s catalog and backend rules.

    Raises ValueError with a clear user-facing reason when the target model or budget is incompatible.
    """
    harness = cfg.harness
    model, effort = cfg.model, cfg.effort
    choices = available_models(gateway, target)
    harness_choices = {k: v for k, v in choices.items() if v.get("harness") == harness}

    if harness_choices:
        choice = harness_choices.get(f"{harness}:{model}") if model else None
        # Support combined slug (e.g. agy gemini-4-neon-medium) only if it maps cleanly to a known entry + level.
        if choice is None and model and not effort and "-" in model:
            base, _, suffix = model.rpartition("-")
            candidate = harness_choices.get(f"{harness}:{base}")
            if candidate and suffix in (candidate.get("levels") or ()):
                choice, model, effort = candidate, base, suffix
        if model and choice is None:
            raise ValueError(f"备用模型 {model} 不在 {new_app.spec.title} 当前可用模型目录中")
        if choice is not None:
            levels = list(choice.get("levels") or ())
            if effort and levels and effort not in levels:
                raise ValueError(f"备用模型 {choice.get('label') or model} 不支持思考预算 {effort}（可选：{' / '.join(levels)}）")
            if effort and not levels and choice.get("presets") is None:
                # Let backend normalization decide whether this model accepts an explicit effort.
                pass
            model, effort = run_choice(choice, effort) if choice.get("presets") is not None else (choice["model"], effort)
            label = choice.get("label") or f"{new_app.spec.title} · {model}"
            if effort:
                label = f"{label} · 思考预算 {effort}"
        else:
            label = f"{new_app.spec.title} · 默认模型"
    else:
        label = f"{new_app.spec.title} · {model or '默认模型'}" + (f" · 思考预算 {effort}" if effort else "")

    normalize = getattr(new_app.backend, "normalize_model_settings", None)
    if callable(normalize):
        model, effort = normalize(new_app.harness.context, model, effort)
    return model, effort, label


def check_compatibility(gateway, ctx, topic, record, cfg: FallbackConfig):
    """Verify all safety, permission, device and catalog constraints before switching.

    Returns ``(new_app, model, effort, label)`` or raises ``ValueError`` explaining why fallback is refused.
    """
    if not cfg.enabled:
        raise ValueError("自动换模型配置已关闭")
    if not cfg.harness:
        raise ValueError(f"未配置备用 Harness（{HARNESS_ENV}）")
    if record.get("auto_fallback"):
        raise ValueError("当前任务已由自动换模型触发，不再循环切换")
    new_app = gateway.apps.get(cfg.harness)
    if new_app is None:
        raise ValueError(f"备用 Harness「{cfg.harness}」未启用或不可用")

    topic_id = str(record.get("topic_id") or topic.get("topic_id") or "")
    chat_id = str(record.get("chat_id") or topic.get("chat_id") or "")
    from covey.core import butler
    if butler.is_butler_topic(topic_id, chat_id):
        raise ValueError("管家话题不参与自动切备，请在设置里调整管家模型")
    new_caps = backend_capabilities(new_app.backend, new_app.harness.context)

    # Never disable redaction to accommodate a fallback model.
    try:
        redacting = topic_redaction(ctx.state_dir, topic_id)
    except ValueError as exc:
        raise ValueError("无法读取本话题的敏感词脱敏设置，未自动切换") from exc
    if redacting and not new_caps.redaction:
        raise ValueError(f"本话题开着敏感词脱敏，备用 Harness「{new_app.spec.title}」不支持脱敏，未自动切换")

    # Never relax project lead tool/read-only requirements.
    if projects.is_lead_topic(Path(ctx.state_dir), topic_id, chat_id or None):
        if not lead_harness.can_lead({"bridge_tools": new_caps.bridge_tools}):
            raise ValueError(f"本话题是专项负责人，备用 Harness「{new_app.spec.title}」不支持 Bridge 工具与只读约束，未自动切换")

    # Never relax read-only group member restrictions.
    sender_id = str(record.get("sender_id") or "")
    if gateway.runtime.access.read_only(chat_id, sender_id) and not new_caps.read_only:
        raise ValueError(f"这个群设成了群成员只读，备用 Harness「{new_app.spec.title}」无法保证只读，未自动切换")

    # Respect device workspace harness declarations.
    workdir = str(topic.get("workdir") or "")
    if devices.is_device_value(workdir):
        refused = devices.undeclared_refusal(workdir.split(":", 1)[0], cfg.harness, new_app.spec.title)
        if refused:
            raise ValueError(refused.replace("任务尚未启动", "未自动切换备用模型"))

    model, effort, label = resolve_target_model(gateway, new_app, new_app.harness.context, cfg)
    if same_binding(str(topic.get("harness_id") or ""), str(topic.get("model") or ""), str(topic.get("effort") or ""),
                    dataclasses.replace(cfg, model=model, effort=effort)):
        raise ValueError(f"当前话题已在使用目标备用配置（{label}），不再重复切换")

    return new_app, model, effort, label


def switch_to_fallback(gateway, target, chat_id, topic, record, cfg: FallbackConfig, model: str, effort: str, label: str):
    """Perform the topic rebind through ``binding.switch_topic`` and return ``fallback_info``."""
    form = {"harness_id": topic["harness_id"], "binding_revision": topic.get("binding_revision", 1),
            "job_id": record.get("job_id")}
    outgoing, incoming = binding.switch_topic(gateway, target, chat_id, form, cfg.harness, model, effort,
                                              work_mode="", place=None, redaction=None, reason="auto_fallback")
    return {
        "of": record["key"],
        "from": {"harness_id": outgoing["harness_id"], "model": outgoing["model"], "effort": outgoing["effort"]},
        "to": {"harness_id": incoming["harness_id"], "model": incoming["model"], "effort": incoming["effort"]},
        "label": label,
    }


def _side_label(side: dict, choices: dict | None = None) -> tuple[str, str, str]:
    """Read-only formatting of a switch ``from``/``to`` side -> ``(menu_key, effort, readable_label)``."""
    from covey.core.menu_choice import preset_choice
    from covey.core.model_names import model_name

    harness = str(side.get("harness_id") or "").strip()
    model = str(side.get("model") or "").strip()
    effort = str(side.get("effort") or "").strip()
    menu_key, menu_effort = preset_choice(choices or {}, harness, model) or (f"{harness}:{model}" if harness else model, effort)
    entry = (choices or {}).get(menu_key) if isinstance(choices, dict) else None
    if isinstance(entry, dict) and entry.get("label"):
        label = str(entry["label"])
    else:
        title = str(side.get("title") or harness or "").strip()
        nice = model_name(model) or model or "默认模型"
        label = f"{title} · {nice}" if title else nice
    return menu_key, menu_effort, label


def settings_status(state_dir=None) -> dict:
    """Summary of current automatic-fallback configuration for Settings display & editing."""
    source = "env"
    if state_dir is not None:
        try:
            from covey.core import butler_settings
            if butler_settings.load(state_dir).auto_fallback.enabled is not None:
                source = "settings"
        except Exception:  # noqa: BLE001
            source = "env"
    cfg = config(state_dir)
    return {
        "enabled": cfg.enabled,
        "retries": cfg.retries,
        "harness": cfg.harness,
        "model": cfg.model,
        "effort": cfg.effort,
        "target_label": cfg.target_label,
        "editable": True,
        "source": source,
    }


def topic_fallback_status(topic: dict | None, choices: dict | None = None) -> dict | None:
    """Read-only auto-fallback visibility for a topic: exposes only whether the topic is currently on an
    auto-fallback binding and the original model before fallback (for UI banner + one-click revert via switch)."""
    if not isinstance(topic, dict):
        return None
    switches = topic.get("switches")
    if not isinstance(switches, list) or not switches:
        return None
    last = switches[-1]
    if not isinstance(last, dict) or last.get("reason") != "auto_fallback":
        return None
    origin = last.get("from")
    target = last.get("to")
    if not isinstance(origin, dict) or not isinstance(target, dict):
        return None
    if str(topic.get("harness_id") or "") != str(target.get("harness_id") or ""):
        return None
    if str(topic.get("model") or "") != str(target.get("model") or ""):
        return None
    origin_model, origin_effort, origin_label = _side_label(origin, choices)
    _, _, current_label = _side_label(target, choices)
    if not origin_model:
        return None
    out = {
        "active": True,
        "origin_model": origin_model,
        "origin_effort": origin_effort,
        "origin_work_mode": str(origin.get("work_mode") or ""),
        "origin_label": origin_label,
        "current_label": current_label,
    }
    if isinstance(last.get("at"), (int, float)) and not isinstance(last.get("at"), bool):
        out["at"] = float(last["at"])
    return out
