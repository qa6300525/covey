"""Shared topic eligibility gate for 条件回看 and 长命令 (covey bg): who may schedule local checks or background commands.

A topic may use 条件回看 or 长命令 only when it lives in the owner's private chat, works locally on this machine
(an absolute ``workdir`` and ``origin.local`` not false), and is an ordinary topic or (with 话题优先 on) a project's
member topic — never the butler's family, a project's lead, a 代答 topic, a 协作 咨询通道, or a turn without its own
delivery. Standard library and core only, so both app/panels/revisits.py and bin/covey_bg.py enforce the exact same gate.
"""
from __future__ import annotations

import os
from pathlib import Path

from covey.core import collab, projects as project_records, revisit_checks as checks, topic_first, turn_source
from covey.core.butler import is_butler_topic
from covey.core.memory_words import owner_chat
from covey.core.topics import load_topic, retired_topic

UNREAD = "话题记录读不到"  # ``checks_allowed``'s one reason that may pass: a check that runs is not taken away for it.


def _proxy(state_dir, topic_id) -> bool:
    """Whether the topic is a 代答 one (True also when its topic.json cannot be read: fail closed)."""
    try:
        return bool(load_topic(Path(state_dir), topic_id).get("proxy"))
    except (OSError, ValueError):
        return True


def _is_butler_or_lead(state_dir, topic_id, chat_id) -> bool:
    """Whether ``topic_id`` is the butler's family or a project's lead, even in a CLI process without configure_state."""
    if is_butler_topic(topic_id, chat_id):
        return True
    if not state_dir:
        return False
    found = project_records.topic_project(state_dir, topic_id)
    if found is None or getattr(found, "role", None) != project_records.LEAD:
        return False
    return project_records.is_lead_topic(state_dir, topic_id, str(chat_id or "") or None)


def ordinary(state_dir, topic_id, chat_id) -> bool:
    """Whether a topic is an ordinary one: not the butler's family (its leads too), not a project's, not 代答's,
    not a 协作 咨询通道. Who may ask for a revisit is ``may_revisit``; app/panels/schedules.py's 周期任务 go by this one."""
    if (not topic_id or collab.is_channel(topic_id) or _is_butler_or_lead(state_dir, topic_id, chat_id)
            or project_records.topic_project(state_dir, topic_id) is not None):
        return False
    return not _proxy(state_dir, topic_id)


def may_revisit_member(state_dir, topic_id, chat_id) -> bool:
    """Whether a non-ordinary topic may still ask for a revisit as a project's member topic (话题优先 on)."""
    if (not topic_first.enabled() or not topic_id or collab.is_channel(topic_id)
            or _is_butler_or_lead(state_dir, topic_id, chat_id)):
        return False
    found = project_records.topic_project(state_dir, topic_id)
    return found is not None and getattr(found, "role", None) == project_records.MEMBER and not _proxy(state_dir, topic_id)


def may_revisit(state_dir, topic_id, chat_id) -> bool:
    """Whether a topic may ask for a revisit: an ordinary one (``ordinary``); with 话题优先 on also a project's member
    topic, which waits on its own line (not the lead, not the butler's family, not 代答, not a 咨询通道)."""
    return ordinary(state_dir, topic_id, chat_id) or may_revisit_member(state_dir, topic_id, chat_id)


def local_topic_refusal(state_dir, topic_id, chat_id) -> str:
    """'' when the topic belongs to the owner's private chat and works locally on this machine; else a Chinese reason.
    Never raises."""
    try:
        if not chat_id or str(chat_id) != owner_chat(state_dir):
            return "只有用户私聊里的话题能设"
        data = load_topic(Path(state_dir), topic_id)
    except (OSError, ValueError):
        return UNREAD
    origin = data.get("origin") if isinstance(data, dict) else None
    if isinstance(origin, dict) and origin.get("local") is False:
        return "不在本机干活的话题不能设"
    workdir = data.get("workdir") if isinstance(data, dict) else None
    if not isinstance(workdir, str) or not os.path.isabs(workdir.strip()):
        return "设备上的话题不能设"
    return ""


def checks_allowed(state_dir, topic_id, chat_id) -> str:
    """'' when a revisit of the topic may have a check (core/revisit_checks.py, on by default): a topic of the owner's
    private chat whose topic.json says it works on this machine; else why not, in words told to the topic. Never raises."""
    if not checks.enabled():
        return "条件回看没开"
    return local_topic_refusal(state_dir, topic_id, chat_id)


def bg_refusal(state_dir, topic_id, chat_id, job_record=None) -> str:
    """'' when the topic (and current turn, if ``job_record`` is given) may use 长命令 (covey bg); else a Chinese reason."""
    if job_record is not None and not turn_source.behavior(job_record).own_delivery:
        return "协作咨询或非本话题交付的轮次不能用长命令"
    if not topic_id:
        return "缺少当前话题，不能用长命令"
    if collab.is_channel(topic_id):
        return "协作咨询通道不能用长命令"
    if _is_butler_or_lead(state_dir, topic_id, chat_id):
        return "管家和专项负责人不能用长命令"
    if retired_topic(state_dir, topic_id):
        return "已停用的话题不能用长命令"
    local_err = local_topic_refusal(state_dir, topic_id, chat_id)
    if local_err:
        return local_err.replace("能设", "能用长命令")
    if _proxy(state_dir, topic_id):
        return "代答话题不能用长命令"
    if not may_revisit(state_dir, topic_id, chat_id):
        return "当前话题类型不能用长命令"
    return ""


def bg_runs_here(ctx) -> bool:
    """Whether ``ctx``'s turn runs its commands in the host's PID namespace, as ``covey bg`` needs (core/bg_cli.py refuses
    a sandbox of its own): not in a Codex sandbox other than danger-full-access (``options["sandbox"]``, the only Harness
    that sets it). A turn whose commands could not use it is not told of it."""
    return str((getattr(ctx, "options", None) or {}).get("sandbox") or "danger-full-access") == "danger-full-access"


def bg_hint_allowed(ctx) -> bool:
    """Whether ``ctx``'s turn should receive Harness-specific ``covey bg`` boundary hints."""
    from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT
    from covey.core.process import device_of

    options = getattr(ctx, "options", None) or {}
    if options.get(TOOL_LIMIT) in (CONSULT, LEAD, READ, PROXY) or device_of(ctx):
        return False
    state_dir = getattr(ctx, "state_dir", None)
    topic_id = str(getattr(ctx, "topic_id", "") or "")
    if not state_dir or not topic_id:
        return True
    try:
        data = load_topic(Path(state_dir), topic_id)
    except (OSError, ValueError):
        return True
    chat_id = str(data.get("chat_id") or "")
    if not chat_id:
        return not any(data.get(flag) for flag in ("main_thread", "proxy"))
    return not bg_refusal(state_dir, topic_id, chat_id)
