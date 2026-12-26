"""What Harness, model and thinking budget a topic the butler opens runs with (docs/butler.md 开话题): ``resolve`` takes
each field from the call, else the 设置 card's 新话题 defaults, else the chat's last 开始任务, else the Bridge's own, and
says which of them it was (``sources``). It reads the menu app/launch_models.py ``available_models`` lists and the last
launch app/launch.py ``launch_defaults`` saved, and turns a budget the way 开始任务 does (core/menu_choice.py,
app/launch_models.py ``run_choice``); it does not draw a card (app/preselection.py is the launch card's own order of
preference). Used by the butler's topic tools (app/butler_topics.py) and the 管家 card's preview (app/butler_panel.py).

What it finds always names the model and the budget where the menu can (T718): a topic the butler or a project's lead
opens never runs "whatever the Harness picks" (agy without --model, Claude Code's "Default (recommended)"), nor a
budget nobody named (模型原生默认), so its cards say which model and budget it runs.
"""
from __future__ import annotations

import logging
from pathlib import Path

from covey.app.butler_env import arg_text
from covey.app.harnesses import filter_listed_fallbacks
from covey.app.launch import launch_defaults
from covey.app.launch_models import available_models, run_choice
from covey.core import model_health
from covey.core.defaults import RECOMMENDED
from covey.core.menu_choice import NATIVE, budget_effort, explicit, find_choice, plain_budget
from covey.core.roster import NAMES

# Where a field topic_start opens with came from, in the order resolve looks.
CALL, SETTINGS, LAST, BRIDGE = "call", "settings", "last", "bridge"
PROBE_TIMEOUT = 20
MAX_PROBE_FALLBACKS = 3


def _check_availability(topics, state_dir, harness: str, model: str, *, probe: bool) -> tuple[bool, str, int]:
    """Return ``(ok, error_code, cooldown_remaining)`` for ``(harness, model)``.

    - Fresh healthy observation (within HEALTHY_RECENT_SECONDS): available immediately (0 ms).
    - Active cooldown or recent degraded failure: unavailable immediately (0 ms).
    - Unknown / stale / half-open: when ``probe`` is True, actively verify via ``model_probe.probe_one``.
    """
    info = model_health.model_state(state_dir, harness, model)
    hstate = info.get("health_state")
    if hstate == "healthy" and not info.get("stale"):
        return True, "", 0
    if hstate in ("cooldown", "degraded"):
        return False, str(info.get("error") or ""), int(info.get("cooldown_remaining") or 0)
    if not probe:
        return True, "", 0
    from covey.app import model_probe
    try:
        res = model_probe.probe_one(topics, state_dir, harness, model, timeout=PROBE_TIMEOUT)
    except Exception as exc:  # isolate probe failures
        logging.getLogger(__name__).warning("model availability probe failed: %s", type(exc).__name__)
        return False, "server_fault", int(model_health.cooldown_duration("server_fault"))
    if res.get("ok"):
        return True, "", 0
    err = str(res.get("error") or "server_fault")
    return False, err, int(model_health.cooldown_duration(err))


def last_launch(state_dir, chat):
    """(Harness, menu key, budget option) of the chat's last 开始任务 (app/launch.py launch_defaults: what the
    launch card preselects), or None."""
    try:
        saved = launch_defaults(Path(state_dir), chat) if chat else None
    except (OSError, ValueError):
        return None  # No launch yet, here or anywhere.
    if not isinstance(saved, dict):
        return None
    key = str(saved.get("model_choice") or "")
    harness, _, model = key.partition(":")
    if not harness or not model:
        return None
    return harness, key, saved["effort"] if isinstance(saved.get("effort"), str) else ""


def _named(choices, listed, name, model):
    """The menu key of ``model`` as a call or the settings name it (its id or its menu name); None."""
    found = find_choice(choices, f"{name}:{model}")
    if found:
        return found[0]
    return next((k for k, entry in listed.items()
                 if model.lower() in (str(entry.get("display_name") or "").lower(),
                                      str(entry.get("label") or "").lower())), None)


def _plain(text):
    """``text`` lower-cased without spaces and hyphens: "Claude Code", "claude-code" and "claudecode" are one."""
    return "".join(ch for ch in text.lower() if ch not in " -_\t")


def _harness_id(topics, value):
    """The Harness id a call's ``harness`` names: an id, or a Harness's display name (``spec.title``, "Claude Code")
    compared without case, spaces and hyphens. A value naming none comes back lower-cased, for the refusal."""
    lowered = value.lower()
    if lowered in NAMES or not lowered:
        return lowered
    plain = _plain(value)
    for name, app in topics.apps.items():
        if plain in (_plain(name), _plain(app.spec.title)):
            return name
    return lowered


def resolve(topics, state_dir, chat, defaults, args=None, choices=None, *, probe=False):
    """The Harness, model and budget a topic the butler opens runs with, each field on its own (a
    Harness alone in the settings had dropped the last launch's model): the call's value, else the settings'
    default (core/butler_settings.py TopicDefaults; its model and budget only for its Harness), else the
    chat's last 开始任务 (its model and budget only for its Harness, a budget only one the model offers), else the
    Bridge's own default. A model none of them names (the Bridge's own is '' on Antigravity, which then runs its saved
    /model; or Claude Code's NATIVE "Default (recommended)") is the Harness's first model on the menu that names
    itself (core/menu_choice.py explicit: what those defaults ran, Gemini 4 Neon and Opus 5.5 on 11-24); a budget
    none of them names ('' or 模型原生默认) is the one the 设置 card saves for the model (plain_budget: 推荐, else the
    highest without orchestration), so every topic it opens names both (T718). A model without levels keeps ''
    (模型自动管理). A dict, ``sources`` saying where each came from (CALL, SETTINGS, LAST or BRIDGE); a str saying why
    not. ``choices``: available_models, when the caller has it."""
    args = args or {}
    last = last_launch(state_dir, chat)
    own = defaults.harness.lower()
    sources, name = {}, ""
    for value, source in ((_harness_id(topics, arg_text(args.get("harness"))), CALL), (own, SETTINGS),
                          (last[0] if last else "", LAST), (topics.default, BRIDGE)):
        if value:
            name, sources["harness"] = value, source
            break
    if name not in NAMES or name not in topics.apps:
        known = "、".join(topics.apps)
        return (f"没有 Harness「{name}」，可选：{known}。" if name not in NAMES
                else f"本机器人没有启用 {name}，可选：{known}。")
    app = topics.apps[name]
    base = app.models.configured_context(app.harness.context)
    choices = available_models(topics, base) if choices is None else choices
    listed = {key: entry for key, entry in choices.items() if entry.get("harness", key.partition(":")[0]) == name}
    follows = last is not None and last[0] == name
    own = own == name  # The settings' model and budget belong to the settings' Harness.
    model = key = ""
    for value, source in ((arg_text(args.get("model")), CALL), (defaults.model if own else "", SETTINGS)):
        if not value:
            continue
        key = _named(choices, listed, name, value) or ""
        if not key and listed:
            names = "、".join(k.partition(":")[2] for k in list(listed)[:12])
            return f"{app.spec.title} 没有模型「{value}」，可选：{names}。"
        model, sources["model"] = (key.partition(":")[2] if key else value), source
        break
    if not model and follows:
        found = find_choice(choices, last[1])  # A model gone from the menu since: the Bridge's.
        if found and found[0] in listed:
            key = found[0]
            model, sources["model"] = key.partition(":")[2], LAST
    if not model:
        model, sources["model"] = base.model, BRIDGE
    if not key and model:
        found = find_choice(choices, f"{name}:{model}")
        if found and found[0] in listed:
            key = found[0]
    backend = getattr(app, "backend", None)
    resolver = getattr(backend, "resolve_default_settings", None)
    if model in ("", NATIVE):
        # Whatever the Harness picks itself is no model its cards can name (T716 read 默认模型 on Antigravity):
        # fall back to the Harness's first explicit catalog model (menu first, else resolver / local catalog).
        named = next(iter(explicit(listed)), "")
        if named:
            key, model = named, named.partition(":")[2]
        elif callable(resolver):
            resolved_model = resolver(base, "" if sources.get("model") == BRIDGE else model, "")[0]
            if resolved_model:
                model = resolved_model
                found = find_choice(choices, f"{name}:{model}")
                if found and found[0] in listed:
                    key = found[0]
        else:
            catalog_fn = getattr(backend, "model_catalog", None)
            if callable(catalog_fn):
                try:
                    cached = catalog_fn(base) or {}
                except Exception:  # noqa: BLE001
                    cached = {}
                if isinstance(cached, dict) and cached:
                    first_id = next((m for m in cached if m and m != NATIVE), "")
                    if first_id:
                        model = first_id
                        found = find_choice(choices, f"{name}:{model}")
                        if found and found[0] in listed:
                            key = found[0]
    choice = choices.get(key)
    fallback_from = None
    if model:
        ok, err, rem = _check_availability(topics, state_dir, name, model, probe=probe)
        if not ok:
            first_map = {
                h: tuple((getattr(a.harness.context, "options", None) or {}).get("models_first") or ())
                for h, a in topics.apps.items()
            }
            fb_list = filter_listed_fallbacks(
                state_dir,
                name,
                tuple((getattr(app.harness.context, "options", None) or {}).get("fallback_models") or ()),
                log=getattr(getattr(topics, "runtime", None), "log", None),
            )
            candidates = model_health.ordered_fallbacks(
                state_dir,
                name,
                model,
                choices,
                models_first=first_map,
                fallback_list=fb_list,
                same_harness_only=(sources.get("harness") == CALL),
            )
            picked = None
            probed_count = 0
            for fb_harness, fb_model, fb_key, fb_entry in candidates:
                cand_info = model_health.model_state(state_dir, fb_harness, fb_model)
                cand_state = cand_info.get("health_state")
                if cand_state == "healthy" and not cand_info.get("stale"):
                    picked = (fb_harness, fb_model, fb_key, fb_entry)
                    break
                if cand_state in ("cooldown", "degraded"):
                    continue
                if not probe:
                    picked = (fb_harness, fb_model, fb_key, fb_entry)
                    break
                if probed_count >= MAX_PROBE_FALLBACKS:
                    continue
                probed_count += 1
                fb_ok, _, _ = _check_availability(topics, state_dir, fb_harness, fb_model, probe=True)
                if fb_ok:
                    picked = (fb_harness, fb_model, fb_key, fb_entry)
                    break
            if picked is not None:
                fb_harness, fb_model, fb_key, fb_entry = picked
                fallback_from = {
                    "harness": name,
                    "model": model,
                    "error": err,
                    "remaining": rem,
                    "probed": bool(probe),
                }
                name = fb_harness
                app = topics.apps[name]
                base = app.models.configured_context(app.harness.context)
                listed = {k: entry for k, entry in choices.items() if entry.get("harness", k.partition(":")[0]) == name}
                model, key, choice = fb_model, fb_key, fb_entry
                follows = last is not None and last[0] == name
                own = defaults.harness.lower() == name
            else:
                why_unavail = model_health.error_label(err)
                return f"没有开话题：模型 {name}:{model} 当前不可用（{why_unavail}），且备选模型检测也未通过，请换一个可用模型后再开。"
    levels = (choice or {}).get("levels") or []
    asked = arg_text(args.get("effort"))
    if asked and asked != "default" and levels and asked not in levels:
        return f"{model or '这个模型'} 没有思考预算「{asked}」，可选：{'、'.join(levels)}。"

    def offered(option):
        """A budget the launch card offers the model (core/menu_choice.py effort_options): a level, 推荐, 默认."""
        return not levels or option in levels or option == "default" or (option == RECOMMENDED and bool(choice))

    effort = ""
    for value, source in ((asked, CALL), (defaults.effort if own else "", SETTINGS),
                          (last[2] if follows else "", LAST)):
        if value and offered(value):
            effort, sources["effort"] = value, source
            break
    else:
        effort, sources["effort"] = base.effort, BRIDGE
    # "default" is the model's own default budget, 推荐 the launch card's recommended one.
    effort = "" if effort == "default" else budget_effort(choice, effort) if effort == RECOMMENDED else effort
    if not effort and choice and choice.get("levels"):
        effort = plain_budget(choice)  # A budget its cards can name, not the model's own unnamed one (T718).
    label = str((choice or {}).get("display_name") or model)
    # As 开始任务 does: a budget-preset model runs as the preset of its budget. One with budget presets only has no plain
    # preset, so a call that names no budget gets the card's own preselection.
    if choice:
        if not asked and choice.get("presets") is not None and effort not in choice["presets"]:
            effort = budget_effort(choice, RECOMMENDED)
        try:
            model, effort = run_choice(choice, effort)
        except ValueError as exc:
            return f"{model}：{exc}。"
    # The launch card offers only its menu: a model not on it preselects the Harness's first entry there.
    result = {"harness": name, "app": app, "base": base, "model": model, "label": label,
              "model_key": key or next(iter(listed), ""), "effort": effort, "sources": sources}
    if fallback_from is not None:
        result["fallback_from"] = fallback_from
    return result
