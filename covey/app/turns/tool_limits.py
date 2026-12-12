"""What a turn may do beyond the Bridge's words, held where its Harness can (core/harness.py TOOL_LIMIT,
``HarnessCapabilities.read_only``): app/turns/runs.py puts ``limit``'s answer into the turn's context before anything of the
turn runs, and backends/claude/argv.py and backends/codex/appserver.py read it. A turn none of these applies to runs as
before.

- READ is no turn's any more: 群成员只读 (a group member's turn held to reading and searching) was taken out (T987), so a
  member's turn runs as the owner's own. The backends still hold a turn whose options say READ (core/harness.py), as they
  hold LEAD, and ``refusal`` still keeps one off a Harness that cannot, but nothing here sets it.
- PROXY: a 代答 topic's turn (core/topics.py proxy_topic). Claude Code gets Read, Grep, Glob, Bash, Edit and Write and
  none of the owner's MCP servers, and a hook that lets its shell run only lark-cli's read commands and its edit tools
  write only in the contact's notes (backends/claude/tool_guard.py, TOOL_NOTES); the other Harnesses run as before.
- CONSULT: a 协作 ask's turn (core/turn_source.py ``behavior(job).read_only``, COVEY_COLLAB=1), in its channel
  (app/collab/collab_channel.py). Claude Code gets Read, Grep and Glob and no MCP server at all, whatever the turn's options say
  (the Bridge's tools, a lead's tool list); Codex runs read-only in a private CODEX_HOME with its apps, plugins, memories
  and hooks off and none of the Bridge's tools (backends/codex/consult.py); Antigravity runs it in a scratch home with no
  MCP server, hook, rule or plugin of the owner's, an allow list of its reading tools (backends/agy/consult_hook.py), its
  deny rules and no automatic approval (backends/agy/bridge.py ``Homes``); any other Harness does not run it
  (``refusal``). Its message ends with CONSULT_NOTE.

- LEAD: a project lead's turn (app/project/project_lead.py ``held``, set there after ``limited``, not here): reading, searching and
  its Bridge tools on whichever Harness the lead runs (core/harness.py LEAD). A Harness that cannot take the Bridge's tools
  cannot run a lead and does not run its turn (``refusal``); each that can holds LEAD.

Several at once: the strictest (``limit``): CONSULT, then PROXY (a 代答 topic's own); a lead's LEAD gives way to both.

The butler's read-only first turn (LOOK, the butler or a lead judging a topic read-only) is gone (T956): the Bridge decides
a turn's limit by rules alone; a job record that still says ``read_only`` is read as any other.
"""
from __future__ import annotations

import dataclasses

from covey.core import gates
from covey.core import turn_source
from covey.core.harness import CONSULT, LEAD, PROXY, READ, TOOL_LIMIT, TOOL_NOTES
from covey.core.proxy import read_contacts
from covey.core.topics import proxy_topic, read_topic

# The end of a CONSULT turn's message (app/collab/collab_channel.py puts the ask above it).
CONSULT_NOTE = ("[Bridge 说明] 这一轮是只读咨询：只能读文件和搜索，不能改文件、不能执行命令、不能联网，"
                "不写检查点、不提问。回复就是给对方的答复：先写结论，再写依据（文件路径、哪一轮做的结论）；"
                "拿不准就说不知道或缺什么材料，不要猜。")
# Strictest first: what ``limit`` takes when several apply.
ORDER = (CONSULT, PROXY)


def consult(job) -> bool:
    """Whether ``job`` is a turn held to reading by its source (core/turn_source.py: a 协作 ask): CONSULT."""
    return job is not None and turn_source.of(job) is not None and turn_source.behavior(job).read_only


def limit(access, ctx, job) -> str:
    """The turn's limit (core/harness.py CONSULT, PROXY), '' for none; the strictest (``ORDER``) when several apply:
    see the module docstring. ``access`` is the Bridge's (app/access.py), kept for the callers."""
    found = set()
    if consult(job):
        found.add(CONSULT)
    if proxy_topic(ctx):
        found.add(PROXY)
    return next((name for name in ORDER if name in found), "")


def notes_of(ctx) -> str:
    """The notes directory of the contact whose 代答 topic ``ctx`` is ('' when it has none)."""
    try:
        contact = (read_topic(ctx).get("proxy") or {}).get("contact")
    except (OSError, ValueError, AttributeError):
        return ""
    found = next((c for c in read_contacts(ctx.state_dir) if c.get("key") == contact), {}) if contact else {}
    return str(found.get("session_dir") or "")


def limited(access, ctx, job, log=lambda _: None):
    """``ctx`` with the turn's limit in its options (a PROXY turn's with the contact's notes too); ``ctx`` itself for a
    turn without one."""
    found = limit(access, ctx, job)
    if not found:
        return ctx
    extra = {TOOL_NOTES: notes_of(ctx)} if found == PROXY else {}
    log(f"turn limit job=#{getattr(job, 'job_id', '')} limit={found}")
    return dataclasses.replace(ctx, options={**ctx.options, TOOL_LIMIT: found, **extra})


def refusal(ctx, capabilities, title) -> str:
    """Why a READ, CONSULT or LEAD turn does not run on this Harness (it cannot hold the turn to reading), '' when it may."""
    found = ctx.options.get(TOOL_LIMIT)
    if found == CONSULT and not gates.allows(capabilities, gates.CONSULT, ctx):
        return f"{title} 还不能做只读咨询，这一轮没有启动。"
    if found == LEAD and not gates.allows(capabilities, gates.LEAD, ctx):
        return (f"{title} 不能当专项负责人（用不了 Bridge 工具，也守不住只读），这一轮没有启动。"
                "可以点专项卡上的「换配置」，换成能接 Bridge 工具的 Harness。")
    if found != READ or gates.allows(capabilities, gates.READ_ONLY, ctx):
        return ""
    return (f"这一轮只能只读，{title} 做不到只读，这一轮没有启动。"
            "可以点“换配置”换到 Claude 或 Codex 的模型再发一次。")


def note(ctx) -> str:
    """What the turn's message ends with: CONSULT_NOTE for a CONSULT turn, '' otherwise."""
    return "\n\n" + CONSULT_NOTE if ctx.options.get(TOOL_LIMIT) == CONSULT else ""
