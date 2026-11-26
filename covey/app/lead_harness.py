"""What Harness, model and budget a project's lead runs with (docs/projects.md 负责人用哪个 Harness), COVEY_PROJECTS=1.

A new lead (app/projects.py step_lead) takes, in this order, the first of these that can run it: what the butler's call
named for it (topic_start with ``project`` true and a ``harness`` or ``model``, kept in the record's origin as ``lead``),
the settings' (core/butler_settings.py LeadModel, the 设置 card's 专项负责人), else the butler's own (its topic.json, else
what its first message would write). A Harness can run a lead when it is enabled here, takes the Bridge's tools
(core/harness.py bridge_tools: the lead's tools, and the read-only hold app/tool_limits.py puts on its turn) and, where the
butler redacts, redacts too: the lead's 脱敏 is the butler's, and a turn that would go out unredacted does not start.

A lead that is there keeps its own until the owner changes it: 换配置 on the 专项卡 (app/harness_switch.py) or on the web page
(app/web_switch.py), both of which offer only the menu's models ``can_lead`` allows, and a workspace the lead keeps.
"""
from __future__ import annotations

from pathlib import Path

from covey.core import projects
from covey.core.harness import backend_capabilities
from covey.core.menu_choice import butler_harnesses
from covey.core.redaction import TOPIC_KEY as REDACTION_KEY
from covey.core.text import cut
from covey.core.topics import load_topic

# Said where a model cannot run a lead: on the 换配置 card, by the web page's switch, to the butler's topic_start.
CANNOT_LEAD = "负责人只能用能接 Bridge 工具的 Harness（和管家能选的一样），它要用这些工具派话题，并在上面守住只读"
CANNOT_REDACT = "管家开着敏感词脱敏，负责人也脱敏：只能选能脱敏的模型（Claude）"


def can_lead(entry, redacting=False) -> bool:
    """Whether the menu entry ``entry`` (app/launch_models.py available_models) is a model a lead can run on: its Harness
    takes the Bridge's tools, and with ``redacting`` it redacts too."""
    return bool(entry) and bool(entry.get("bridge_tools")) and (bool(entry.get("redaction")) or not redacting)


def lead_choices(choices, redacting=False) -> dict:
    """``choices`` (the model menu) left with the models a lead can run on (``can_lead``), in their order."""
    return {key: entry for key, entry in choices.items() if can_lead(entry, redacting)}


def lead_harnesses(choices, redacting=False) -> dict:
    """{name: title} of the Harnesses on the menu a lead can run on, in menu order: the butler's own list, since both need
    the Bridge's tools (core/menu_choice.py butler_harnesses)."""
    return butler_harnesses(choices, redacting=redacting)


def runs_lead(app, redacting=False) -> bool:
    """Whether the Harness app ``app`` (None: not enabled here) can run a lead: it takes the Bridge's tools on this
    machine and, with ``redacting``, it redacts."""
    harness = getattr(app, "harness", None)
    if app is None or harness is None:
        return False
    capabilities = backend_capabilities(app.backend, harness.context)
    return bool(capabilities.bridge_tools) and (bool(capabilities.redaction) or not redacting)


def refusal(apps, name, redacting=False) -> str:
    """Why the Harness ``name`` cannot run a lead here, '' when it can (``runs_lead``)."""
    app = apps.get(name)
    if app is None:
        return f"本机器人没有启用 {name}"
    if not runs_lead(app):
        return CANNOT_LEAD
    if not runs_lead(app, redacting):
        return CANNOT_REDACT
    return ""


def wanted_of(value) -> dict:
    """{harness, model, effort} of a choice saved for a lead (the record's origin ``lead``, or the settings' LeadModel as a
    mapping), the texts stripped; {} when it names no Harness."""
    if hasattr(value, "harness"):
        value = {"harness": value.harness, "model": value.model, "effort": value.effort}
    if not isinstance(value, dict):
        return {}
    found = {key: value.get(key).strip() if isinstance(value.get(key), str) else "" for key in ("harness", "model", "effort")}
    return found if found["harness"] else {}


def binding(apps, root, call=None, settings=None) -> dict:
    """{harness_id, model, effort, source} a new lead runs with: ``call`` (what the butler's call named for it), else
    ``settings`` (the settings' LeadModel), each as ``wanted_of`` reads it and taken only while its Harness can run a lead
    where the butler's topic.json ``root`` redacts or not (``runs_lead``); else ``root``'s own, the butler's. ``source``
    says which: "call", "settings" or "butler"."""
    redacting = root.get(REDACTION_KEY) is True
    for source, choice in (("call", wanted_of(call)), ("settings", wanted_of(settings))):
        if choice and runs_lead(apps.get(choice["harness"]), redacting):
            return {"harness_id": choice["harness"], "model": choice["model"], "effort": choice["effort"], "source": source}
    return {"harness_id": str(root.get("harness_id") or ""), "model": str(root.get("model") or ""),
            "effort": str(root.get("effort") or ""), "source": "butler"}


def target(topics, state_dir, topic_id, chat, project=None, *, allow_alias: bool = False):
    """(app, context, topic.json, project record) of a project's lead ``topic_id`` in ``chat``, for a 换配置 of it (the 专项卡's,
    app/harness_switch.py, or the web page's, app/web_switch.py): the context that of the 专项卡's message, which routes to the
    lead (a reply to it is the lead's, quoting it at the chat's top level). When ``allow_alias`` is True (web_switch.py) and
    the project was opened quietly from the web without a Feishu card message, falls back to ``project-lead-<id>`` alias."""
    state = Path(state_dir)
    record = projects.lead_record(state, str(topic_id or ""), chat or None)
    if not record or (project is not None and record.get("id") != project) or record.get("chat_id") != chat:
        return None
    message = projects.card_message(record)
    if not message:
        if not allow_alias:
            return None
        from covey.core.topics import move_topic_message
        message = projects.LEAD_ALIAS_PREFIX + str(record["id"])
        move_topic_message(state, str(topic_id), chat, message)
    try:
        topic = load_topic(state, topic_id)
    except (OSError, ValueError):
        return None
    app = topics.apps.get(topic.get("harness_id"))
    if app is None:
        return None
    context = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
    return (app, context, topic, record) if context.topic_id == topic_id else None


def named(record) -> dict:
    """{project_id, name} of the project ``record`` as a 换配置 record keeps it (app/harness_switch.py ``lead``): its words
    name the project."""
    return {"project_id": str(record.get("id") or ""), "name": cut(str(record.get("name") or ""), 30)}
