"""Which Harness the butler runs on (docs/butler.md 管家用哪个 Harness), and with it a project's lead (app/projects.py
step_lead, app/project_loop.py): the one the settings name (core/butler_settings.py Settings.harness) when they name one;
else Claude Code (core/butler.py HARNESS) when it is enabled here and takes the Bridge's tools (core/harness.py
bridge_tools), as before; else the first Harness in the roster's order (core/roster.py NAMES) that is enabled and takes them
(Codex, then Antigravity). A Harness the settings name that is not enabled or cannot take the tools is not replaced: the
owner chose it, and the start says so (app/butler.py harness_note).

``drawn`` is the settings as the cards draw them: an empty ``harness`` shows the one the butler runs on now. It is never
saved, so a deployment that names none follows what is enabled (Claude Code installed later takes over again).

A model and budget saved with no Harness named are Claude Code's (the 设置 card saves Claude Code as '', and a model
picked for another Harness saves that Harness with it, app/butler_panel.py ``changes``): on another Harness the butler runs
on its own default model instead (``model_of``)."""
from __future__ import annotations

import contextlib
import dataclasses
from pathlib import Path

from covey.core import butler as contract
from covey.core import butler_settings, butler_tracks
from covey.core.harness import backend_capabilities
from covey.core.jobs import topic_job_records
from covey.core.locks import LOCK, shared_file_lock
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.core.roster import NAMES
from covey.core.session_state import capture_session_state, compare_and_set_session
from covey.core.state import Unreadable, read_for_write, write_json
from covey.core.statuses import OPEN_QUESTIONS
from covey.core.store import directory_store
from covey.core.topics import topic_file
from covey.core.workspaces import load_config


def takes_tools(app) -> bool:
    """Whether ``app`` (a Harness app of the Bridge, None for one not enabled) can run the butler: it takes the Bridge's
    tools on this machine."""
    harness = getattr(app, "harness", None)
    backend = getattr(app, "backend", None)
    if app is None or harness is None or backend is None or getattr(harness, "context", None) is None:
        return False
    return bool(backend_capabilities(backend, harness.context).bridge_tools)


# The Harnesses a butler with none named falls back to after Claude Code, in this order, before the roster's others
# (Pi and DeepSeek Harness take the Bridge's tools too since T700, but a deployment that had Codex or Antigravity keeps it).
FALLBACKS = ("codex", "agy")


def default_name(apps) -> str:
    """The Harness the butler runs on when its settings name none: Claude Code when it can, else Codex, then
    Antigravity (FALLBACKS), then the first Harness of the roster's order (then any other enabled one) that can; Claude
    Code when none can (the start says it is missing)."""
    if takes_tools(apps.get(contract.HARNESS)):
        return contract.HARNESS
    order = [*FALLBACKS, *NAMES, *(name for name in apps if name not in NAMES)]
    return next((name for name in order if name != contract.HARNESS and takes_tools(apps.get(name))), contract.HARNESS)


def name_of(settings, apps) -> str:
    """The butler's Harness under ``settings`` (core/butler_settings.py Settings): theirs, or ``default_name``."""
    return settings.harness or default_name(apps)


def chosen(state_dir, apps) -> tuple:
    """(name, app) of the Harness the butler runs on now: the app None when that Harness is not enabled here or cannot
    take the Bridge's tools."""
    name = name_of(butler_settings.load(state_dir), apps)
    app = apps.get(name)
    return name, (app if takes_tools(app) else None)


def model_of(settings, name) -> tuple:
    """(model, budget) the butler runs with on the Harness ``name``: the settings', but for a fallback's (no Harness named,
    ``name`` not Claude Code: what they say is Claude Code's), its own default ('', '')."""
    if not settings.harness and name != contract.HARNESS:
        return "", ""
    return settings.model, settings.effort


def drawn(settings, apps):
    """``settings`` with an empty ``harness`` as the one the butler runs on now (``default_name``), and its model as that
    Harness runs it (``model_of``): what the 设置 card and the web page draw and compute a model choice with. Never saved:
    a change saves the fields it changed alone (and the Harness with a model, app/butler_panel.py ``changes``)."""
    if settings.harness:
        return settings
    name = default_name(apps)
    model, effort = model_of(settings, name)
    return dataclasses.replace(settings, harness=name, model=model, effort=effort)


def workspace_of(state_dir, default_workdir, settings) -> tuple:
    """(name, directory) of the workspace the butler runs in: the settings' when saved and local, else the default one."""
    from covey.core import devices
    config = load_config(state_dir, default_workdir)
    raw_val = config["workspaces"].get(settings.workspace, "")
    name = settings.workspace if (settings.workspace in config["workspaces"] and not devices.device_shaped(str(raw_val))) else config["default"]
    return name, str(Path(config["workspaces"][name]).expanduser().resolve())


def unwritten_topic(state_dir, apps) -> dict:
    """What the butler's topic.json says before its first message writes it (app/butler.py keep_topic): the Harness it runs
    on (``chosen``), the settings' model, budget and 脱敏, and their workspace. What a project's lead starts from where the
    butler has not run yet (app/projects.py step_lead). {} when no enabled Harness can run it."""
    name, app = chosen(state_dir, apps)
    if app is None:
        return {}
    settings = butler_settings.load(state_dir)
    space, workdir = workspace_of(state_dir, app.harness.context.default_workdir, settings)
    model, effort = model_of(settings, name)
    data = {"harness_id": name, "model": model, "effort": effort, "workspace_name": space, "workdir": workdir}
    if settings.redaction:
        data[REDACTION_KEY] = True
    return data


def effective(state_dir, apps) -> dict:
    """The butler's effective Harness, model, effort and redaction from main-thread.json (single source of truth for
    both the settings page and the butler page's ConfigBar). {} when no enabled Harness can run the butler."""
    name, app = chosen(state_dir, apps)
    if app is None:
        return {}
    settings = butler_settings.load(state_dir)
    model, effort = model_of(settings, name)
    return {
        "harness": name,
        "model": model,
        "effort": effort,
        "redaction": bool(settings.redaction),
    }


def waits(state_dir, topic_id: str, chat_id: str) -> bool:
    """Whether ``topic_id`` (the butler root or a parallel track) currently has a waiting_user task or an open
    question card, so its topic.json binding must not be swapped across Harnesses/workdirs until answered or stopped."""
    if not topic_id:
        return False
    state = Path(state_dir)
    chat = str(chat_id or "")
    extra = {"chat_id": chat} if chat else {}
    if topic_job_records(state, topic_id, readonly=True, status="waiting_user", **extra):
        return True
    return bool(directory_store(state / "questions").query(
        topic_id=topic_id, status=OPEN_QUESTIONS, readonly=True, **extra,
    ))


def sync_topic_binding(state_dir, apps, chat_id: str, *, runtime=None) -> bool:
    """Sync the butler's effective main-thread.json model config onto idle butler root & parallel-track topic.json
    files (never touches project lead or steward topics). When harness changes while a topic is running or waiting on a
    question, that topic is skipped and left for Butler.keep_topic once idle. Returns True if any file changed."""
    if not chat_id or not apps:
        return False
    now = effective(state_dir, apps)
    target_harness = str(now.get("harness") or "")
    target_app = apps.get(target_harness) if target_harness else None
    if target_app is None:
        return False
    target_model = str(now.get("model") or "")
    target_effort = str(now.get("effort") or "")
    target_redaction = bool(now.get("redaction"))
    jobs = getattr(runtime, "jobs", None) if runtime is not None else None
    session_lock = getattr(runtime, "session_lock", None) if runtime is not None else None

    def is_busy(tid: str) -> bool:
        if jobs is not None and jobs.in_topic(tid):
            return True
        return waits(state_dir, tid, chat_id)

    def apply_fields(saved: dict) -> tuple[dict, bool]:
        moved = str(saved.get("harness_id") or "") != target_harness
        updated = dict(saved)
        if moved:
            updated["harness_id"] = target_harness
            updated["binding_revision"] = int(updated.get("binding_revision", 1)) + 1
        updated["model"] = target_model
        updated["effort"] = target_effort
        if target_redaction:
            updated[REDACTION_KEY] = True
        else:
            updated.pop(REDACTION_KEY, None)
        return updated, moved

    changed = False
    for tid in butler_tracks.family_ids(chat_id):
        path = topic_file(state_dir, tid)
        try:
            saved = read_for_write(path)
        except Unreadable:
            continue
        if not saved:
            continue
        candidate, moved = apply_fields(saved)
        if candidate == saved or (moved and is_busy(tid)):
            continue
        with shared_file_lock(path), LOCK:
            try:
                fresh = read_for_write(path)
            except Unreadable:
                continue
            if not fresh:
                continue
            updated, moved = apply_fields(fresh)
            if updated == fresh or (moved and is_busy(tid)):
                continue
            if moved:
                pointer = path.parent / target_app.spec.session_filename
                lock_ctx = session_lock if session_lock is not None else contextlib.nullcontext()
                with lock_ctx:
                    revision, session = capture_session_state(pointer, target_app.spec.session_pattern)
                    if session:
                        compare_and_set_session(pointer, target_app.spec.session_pattern, revision, session, None)
            write_json(path, updated, ensure_ascii=False, indent=2)
            changed = True
    return changed
