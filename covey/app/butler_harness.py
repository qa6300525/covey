"""Which Harness the butler runs on (docs/butler.md 管家用哪个 Harness), and with it a project's lead (app/project/projects.py
step_lead, app/project/project_loop.py): the one the settings name (core/butler_settings.py Settings.harness) when they name one;
else the first of the roster's butler order (core/roster.py BUTLER_ORDER: Claude Code, Codex, Antigravity, then the others)
that is enabled here and takes the Bridge's tools (core/gates.py BUTLER). A Harness the settings name that is not enabled
or cannot take the tools is not replaced: the owner chose it, and the start says so (app/butler/butler.py harness_note).

``drawn`` is the settings as the cards draw them: an empty ``harness`` shows the one the butler runs on now. It is never
saved, so a deployment that names none follows what is enabled (Claude Code installed later takes over again).

A model and budget saved with no Harness named are the Harness's they were picked for (``model_harness``: the settings
save the first of the order as '' and name it there, and a model picked for another Harness saves that Harness with it,
app/web/web_rules.py ``changes``); a file from before ``model_harness`` says nothing, and its model is the first of the
order's (core/butler.py HARNESS), as it always was. On another Harness the butler runs on its own default model instead
(``model_of``)."""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.core import butler as contract
from covey.core import butler_settings, devices, gates, scheduler_failover
from covey.core.harness import backend_capabilities
from covey.core.roster import BUTLER_ORDER
from covey.core.workspaces import load_config


def takes_tools(app) -> bool:
    """Whether ``app`` (a Harness app of the Bridge, None for one not enabled) can run the butler: it takes the Bridge's
    tools on this machine."""
    harness = getattr(app, "harness", None)
    if app is None or harness is None:
        return False
    return gates.allows(backend_capabilities(app.backend, harness.context), gates.BUTLER, harness.context)


def preferred() -> str:
    """The first of the roster's butler order (core/roster.py BUTLER_ORDER): the one the settings save as ''."""
    return contract.HARNESS


def default_name(apps) -> str:
    """The Harness the butler runs on when its settings name none: the first of the roster's butler order
    (core/roster.py BUTLER_ORDER: Claude Code, Codex, Antigravity, then the roster's others; then any other enabled one)
    that can; the first of that order when none can (the start says it is missing)."""
    order = [*BUTLER_ORDER, *(name for name in apps if name not in BUTLER_ORDER)]
    return next((name for name in order if takes_tools(apps.get(name))), contract.HARNESS)


def name_of(settings, apps) -> str:
    """The butler's Harness under ``settings`` (core/butler_settings.py Settings): theirs, or ``default_name``."""
    return settings.harness or default_name(apps)


def chosen(state_dir, apps) -> tuple:
    """(name, app) of the Harness the butler runs on now (including active scheduler failover): the app None when that
    Harness is not enabled here or cannot take the Bridge's tools."""
    eff = effective(state_dir, apps)
    if eff:
        return eff["harness"], apps.get(eff["harness"])
    name = name_of(butler_settings.load(state_dir), apps)
    app = apps.get(name)
    return name, (app if takes_tools(app) else None)


def _saved_model_of(settings, name) -> tuple:
    """Raw (model, budget) saved in settings for Harness ``name`` (empty on any other Harness)."""
    owner = settings.harness or getattr(settings, "model_harness", "") or contract.HARNESS
    if name != owner:
        return "", ""
    return settings.model, settings.effort


def resolve_model(app, model, effort, state_dir=None) -> tuple:
    """Resolve omitted (model, effort) through ``app.backend.resolve_default_settings`` when provided."""
    model = str(model or "")
    effort = str(effort or "")
    if app is None or (model not in ("", "default") and effort not in ("", "default")):
        return model, effort
    resolver = getattr(getattr(app, "backend", None), "resolve_default_settings", None)
    if not callable(resolver):
        return model, effort
    ctx = getattr(getattr(app, "harness", None), "context", None)
    if state_dir is not None and ctx is not None and dataclasses.is_dataclass(ctx):
        ctx = dataclasses.replace(ctx, state_dir=Path(state_dir))
    return resolver(ctx, model, effort)


def model_of(settings, name, app=None, state_dir=None) -> tuple:
    """(model, budget) the butler runs with on the Harness ``name``: the settings', but on a Harness other than the one
    they were picked for (``harness``, else ``model_harness``, else the first of the butler order: a file from before
    ``model_harness``), its own default; when ``app`` is given and its backend declares explicit default resolution
    (Claude Code), omitted model/budget resolve to the configured main model and matching effort."""
    model, effort = _saved_model_of(settings, name)
    return resolve_model(app, model, effort, state_dir=state_dir)


def configured(state_dir, apps) -> dict:
    """Primary {harness, model, effort} configured in main-thread.json (ignoring any active failover)."""
    settings = butler_settings.load(state_dir)
    name = name_of(settings, apps)
    app = apps.get(name)
    if not takes_tools(app):
        return {}
    model, effort = model_of(settings, name, app=app, state_dir=state_dir)
    return {"harness": name, "model": model, "effort": effort}


def backup_configured(state_dir, apps) -> dict:
    """Optional backup {harness, model, effort} configured in main-thread.json ({} when disabled or unusable)."""
    settings = butler_settings.load(state_dir)
    fb = settings.fallback
    if not fb.harness:
        return {}
    app = apps.get(fb.harness)
    if not takes_tools(app):
        return {}
    model, effort = resolve_model(app, fb.model, fb.effort, state_dir=state_dir)
    return {"harness": fb.harness, "model": model, "effort": effort}


def effective(state_dir, apps) -> dict:
    """Effective scheduler {harness, model, effort, backup} for the butler and following leads.

    Returns the active backup choice when scheduler failover is active and its Harness takes Bridge tools; otherwise
    returns the configured primary choice.
    """
    primary = configured(state_dir, apps)
    if not primary:
        return {}
    backup = backup_configured(state_dir, apps)
    failover = scheduler_failover.active(state_dir, primary, backup=backup)
    if failover is not None:
        fb = failover.get("backup") if isinstance(failover.get("backup"), dict) else {}
        fb_harness = str(fb.get("harness") or "").strip()
        fb_app = apps.get(fb_harness)
        if takes_tools(fb_app):
            model, effort = resolve_model(fb_app, fb.get("model") or "", fb.get("effort") or "", state_dir=state_dir)
            return {"harness": fb_harness, "model": model, "effort": effort, "backup": True}
    return {**primary, "backup": False}


def current(state_dir, apps) -> dict:
    """{harness, model, effort} the butler runs on now (respecting active scheduler failover), the one setting a
    project's lead runs on too (app/project/lead_harness.py follow). {} when no enabled Harness can run it."""
    eff = effective(state_dir, apps)
    if not eff:
        return {}
    return {"harness": eff["harness"], "model": eff["model"], "effort": eff["effort"]}


def drawn(settings, apps):
    """``settings`` with an empty ``harness`` as the one the butler runs on now (``default_name``), and its model as that
    Harness runs it (``_saved_model_of``): what the web page's 设置 draws and computes a model choice with. Never saved:
    a change saves the fields it changed alone (and the Harness with a model, app/web/web_rules.py ``changes``)."""
    if settings.harness:
        return settings
    name = default_name(apps)
    model, effort = _saved_model_of(settings, name)
    return dataclasses.replace(settings, harness=name, model=model, effort=effort)


def workspace_of(state_dir, default_workdir, settings) -> tuple:
    """(name, directory) of where a butler (or a lead) that has not run yet starts: the workspace an older release's
    settings saved, while it is listed still; else the home, the service's ``--workdir`` (``default_workdir``,
    docs/configuration.md 主目录与常用路径), under the name the workspace list gives that directory (its own name when the
    list has none). One that runs already keeps its directory (app/butler/butler.py keep_topic)."""
    config = load_config(state_dir, default_workdir)
    if settings.workspace in config["workspaces"] and not devices.is_device_value(config["workspaces"][settings.workspace]):
        return settings.workspace, str(Path(config["workspaces"][settings.workspace]).expanduser().resolve())
    home = Path(default_workdir).expanduser().resolve()
    name = next((space for space, where in config["workspaces"].items()
                 if not devices.is_device_value(where) and Path(where).expanduser().resolve() == home), home.name)
    return name, str(home)


def unwritten_topic(state_dir, apps) -> dict:
    """What the butler's topic.json says before its first message writes it (app/butler/butler.py keep_topic): the Harness it runs
    on (``chosen``), the settings' model and budget, and their workspace. What a project's lead starts from where the
    butler has not run yet (app/project/projects.py step_lead). {} when no enabled Harness can run it."""
    eff = effective(state_dir, apps)
    if not eff:
        return {}
    name, app = eff["harness"], apps.get(eff["harness"])
    if app is None:
        return {}
    settings = butler_settings.load(state_dir)
    space, workdir = workspace_of(state_dir, app.harness.context.default_workdir, settings)
    return {"harness_id": name, "model": eff["model"], "effort": eff["effort"], "workspace_name": space, "workdir": workdir}
