"""What Harness, model and thinking budget a topic the butler opens runs with (docs/butler.md 开话题): ``resolve`` takes
each field from the call, else the settings' 新话题 defaults, else the chat's last 开始任务, else the Bridge's own, and
says which of them it was (``sources``). It reads the menu app/launch_models.py ``available_models`` lists and the last
launch app/launch/launch.py ``launch_defaults`` saved, and turns a budget the way 开始任务 does (core/menu_choice.py,
app/launch_models.py ``run_choice``); it does not draw a card (app/launch/preselection.py is the launch card's own order of
preference). Used by the butler's topic tools (app/butler/butler_topics.py) and the web page's 设置 preview (app/web/web_rules.py).

What it finds always names the model and the budget where the menu can (T718): a topic the butler or a project's lead
opens never runs "whatever the Harness picks" (agy without --model, Claude Code's "Default (recommended)"), nor a
budget nobody named (模型原生默认), so its cards say which model and budget it runs.
"""
from __future__ import annotations

from pathlib import Path

from covey.app.butler.butler_env import arg_text
from covey.app.launch.launch import launch_defaults
from covey.app.launch_models import available_models, run_choice
from covey.core import budgets
from covey.core.defaults import EFFORT_ORDER, ORCHESTRATION_MODES, RECOMMENDED
from covey.core.menu_choice import NATIVE, budget_effort, explicit, find_choice
from covey.core.roster import NAMES

# Where a field topic_start opens with came from, in the order resolve looks.
CALL, SETTINGS, LAST, BRIDGE = "call", "settings", "last", "bridge"
# 轻量档 (T1213, topic_start's ``light``): a budget lowered for a quick read-only check, never one the call named.
LIGHT = "light"
LIGHT_FLOOR = "low"  # The lowest budget 轻量档 picks: none and minimal may turn a model's tools off.


def light_effort(choice, effort) -> str:
    """The budget 轻量档 runs ``choice`` with instead of ``effort``: the lowest of its registered levels (core/budgets.py)
    from LIGHT_FLOOR up (no orchestration mode), only when it is lower than ``effort`` and a budget-preset model has a
    preset of it; '' else (a model without levels, one already at its lowest)."""
    if not isinstance(choice, dict):
        return ""
    floor = EFFORT_ORDER.index(LIGHT_FLOOR)
    presets = choice.get("presets")  # A budget-preset model runs only the levels it has a preset of.
    lowest = next((level for level in budgets.of(choice).levels if level in EFFORT_ORDER
                   and EFFORT_ORDER.index(level) >= floor and level not in ORCHESTRATION_MODES
                   and (presets is None or level in presets)), "")
    if not lowest or (effort in EFFORT_ORDER and EFFORT_ORDER.index(effort) <= EFFORT_ORDER.index(lowest)):
        return ""
    return lowest


def last_launch(state_dir, chat):
    """(Harness, menu key, budget option) of the chat's last 开始任务 (app/launch/launch.py launch_defaults: what the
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


def harness_id(topics, value):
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


def resolve(topics, state_dir, chat, defaults, args=None, choices=None):
    """The Harness, model and budget a topic the butler opens runs with, each field on its own (a
    Harness alone in the settings had dropped the last launch's model): the call's value, else the settings'
    default (core/butler_settings.py TopicDefaults; its model and budget only for its Harness), else the
    chat's last 开始任务 (its model and budget only for its Harness), else the Bridge's own default. A model none of
    them names (the Bridge's own is '' on Antigravity, which then runs its saved
    /model; or Claude Code's NATIVE "Default (recommended)") is the Harness's first model on the menu that names
    itself (core/menu_choice.py explicit: what those defaults ran, Gemini 4 Neon and Opus 5.5 on 11-24); a budget
    none of them names ('' or 模型原生默认) is the model's default, and one it does not list the level it runs (both
    core/budgets.py, as every card draws them), so every topic it opens names both (T718). A model without levels
    keeps '' (模型自动管理). A dict, ``sources`` saying where each came from (CALL, SETTINGS, LAST or BRIDGE); a str saying why
    not. ``choices``: available_models, when the caller has it. ``light`` true in ``args`` (轻量档, T1213): a call that
    names no Harness, model or budget runs on ``light_effort`` (``sources`` says LIGHT; the dict's ``light`` says whether
    it was lowered)."""
    args = args or {}
    last = last_launch(state_dir, chat)
    own = defaults.harness.lower()
    sources, name = {}, ""
    for value, source in ((harness_id(topics, arg_text(args.get("harness"))), CALL), (own, SETTINGS),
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
    resolver = getattr(app.backend, "resolve_default_settings", None)
    if model in ("", NATIVE) or (sources.get("model") == BRIDGE and listed and not key):
        # Whatever the Harness picks itself — or a stale bridge default gone from the live catalog — falls back to the
        # Harness's first explicit catalog model.
        named = next(iter(explicit(listed)), "")
        if named:
            key, model = named, named.partition(":")[2]
        elif callable(resolver):
            model = resolver(base, model, "")[0]
            found = find_choice(choices, f"{name}:{model}") if model else None
            if found and found[0] in listed:
                key = found[0]
    choice = choices.get(key)
    registered = budgets.of(choice)
    asked = arg_text(args.get("effort"))
    if asked and asked != "default" and choice and registered.levels and asked not in registered.levels:
        return f"{model or '这个模型'} 没有思考预算「{asked}」，可选：{'、'.join(registered.levels)}。"
    # A budget the settings or the last launch saved with another model goes with this one only where it offers it; one
    # saved with this very model is its own (drawn and run as the level it runs, below).
    effort = ""
    for value, source, saved_with in ((asked, CALL, key), (defaults.effort if own else "", SETTINGS,
                                                           f"{name}:{defaults.model}" if own and defaults.model else ""),
                                      (last[2] if follows else "", LAST, last[1] if follows else "")):
        if value and (saved_with == key or not registered.levels or value in registered.levels
                      or value in budgets.RETIRED_OPTIONS):
            effort, sources["effort"] = value, source
            break
    else:
        sources["effort"] = BRIDGE
    if choice:
        # A budget its cards can name (T718), as every card draws a saved one (core/budgets.py): the level it runs, the
        # model's default for none (or 推荐, 模型原生默认 saved before); '' on a model without levels (模型自动管理).
        effort = registered.runs(effort)
    else:
        # A model not on the menu: the Harness says what it runs.
        effort = "" if effort in budgets.RETIRED_OPTIONS else effort or base.effort
        if not effort and callable(resolver):
            effort = resolver(base, model, "")[1]
    # 轻量档: a quick read-only check the owner named no Harness, model or budget for runs lighter (``light_effort``).
    light = ""
    if args.get("light") is True and CALL not in sources.values():
        light = light_effort(choice, effort)
        if light:
            effort, sources["effort"] = light, LIGHT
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
    return {"harness": name, "app": app, "base": base, "model": model, "label": label,
            "model_key": key or next(iter(listed), ""), "effort": effort, "sources": sources, "light": bool(light)}
