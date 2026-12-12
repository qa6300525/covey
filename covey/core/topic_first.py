"""话题优先 (COVEY_TOPIC_FIRST, on unset; 0/off/false/no: off): a topic closes its own loop and a project's lead only joins
several interlocking lines up.

What it keeps on, each read where its feature is:
- a topic's turns: the Harness's own subagents for independent read-only work, asking by what a wrong guess would cost, a
  second model's look through 协作 or the butler (core/checkpoint.py);
- a project's topics may ask for 到点回来看 like an ordinary topic (app/panels/revisits.py);
- the butler opens a project only for an end with several interlocking lines (core/butler_tool_specs.py, app/prompts.py);
- the lead's rules: lines joined up, the owner's words passed on, one kick-off card, a single line handed back as an ordinary
  topic (app/project/project_lead.py, app/project/project_tools.py);
- fewer wake-ups of a lead (app/project/project_loop.py) and 专项的问题分流 off unless COVEY_PROJECT_TRIAGE says on (core/triage.py).

Explicitly off (0/off/false/no), every one of them falls back to the legacy path. Standard library only.
"""
from __future__ import annotations

from covey.core import env as cenv
from covey.core.process_env import env_flag

SWITCH = "COVEY_TOPIC_FIRST"


def enabled(environ=None) -> bool:
    """Whether 话题优先 is on: unset or anything but 0/off/false/no (read on every call)."""
    return env_flag(SWITCH, True, environ)


def handed_value(environ=None) -> str:
    """What the Bridge hands a butler or lead MCP server as COVEY_TOPIC_FIRST (core/butler.py mcp_config): the stripped
    value when explicitly set (including 0/off so the server disables it too), else '' (both default on)."""
    raw = cenv.get(SWITCH, None, environ)
    return raw.strip() if raw is not None else ""
