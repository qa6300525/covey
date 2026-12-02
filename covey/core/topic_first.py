"""话题优先 (COVEY_TOPIC_FIRST=1, off unset; T993): the first phase of making a topic close its own loop and a project's lead
only the one who joins several interlocking lines up, behind one switch while it runs on the owner's deployment first.

What it turns on, each read where its feature is:
- a topic's turns: the Harness's own subagents for independent read-only work, asking by what a wrong guess would cost, a
  second model's look through 协作 or the butler (core/checkpoint.py);
- a project's topics may ask for 到点回来看 like an ordinary topic (app/revisits.py);
- the butler opens a project only for an end with several interlocking lines (core/butler_tool_specs.py, app/prompts.py);
- the lead's rules: lines joined up, the owner's words passed on, one kick-off card, a single line handed back as an ordinary
  topic (app/project_lead.py, app/project_tools.py);
- fewer wake-ups of a lead (app/project_loop.py) and 专项的问题分流 off unless COVEY_PROJECT_TRIAGE says on (core/triage.py).

Off (unset, 0/off/false/no), every one of them is as it was before. Standard library only.
"""
from __future__ import annotations

from covey.core.process_env import env_flag

SWITCH = "COVEY_TOPIC_FIRST"


def enabled(environ=None) -> bool:
    """Whether 话题优先 is on: COVEY_TOPIC_FIRST set to anything but 0/off/false/no (unset is off; read on every call)."""
    return env_flag(SWITCH, False, environ)
