"""A turn's tool limit and what each one holds it to, in one table for every backend: a backend asks here which group a
turn is in and only says it in its own switches (Claude Code's --tools and MCP servers, Codex's sandbox and -c switches,
DeepSeek Harness's permission preset).

What a turn may do, where its Harness can hold it to that (``HarnessCapabilities.read_only``): a context's
``options[TOOL_LIMIT]``, set by app/turns/runs.py from app/turns/tool_limits.py's ``limit``, absent for a turn as before.
READ: reading and searching only (the hold of 群成员只读, taken out: nothing sets it now, the backends hold it as they hold
LEAD); PROXY: a 代答 topic's turn (reading, searching, lark-cli's read commands, writing the contact's notes); CONSULT: a
协作 ask's turn (core/turn_source.py ASK): reading and searching only, none of the owner's MCP servers and none of the
Bridge's tools whatever the turn's options say, no shell, no network, no question, no checkpoint (Codex: its read-only
sandbox in a private CODEX_HOME). LEAD: a project lead's turn (app/project/project_lead.py lead_turn): reading and
searching and its Bridge tools, no file change and no command that changes anything (Claude Code: Read, Grep and Glob;
Codex: its read-only sandbox, the Bridge's tools approved; Antigravity: deny rules for commands, file writes and URL
reads; DeepSeek Harness: its read-only permission preset, no approval asked). core/harness.py names them too, where the
app and the backends have always imported them from. Standard library only.
"""
from __future__ import annotations

TOOL_LIMIT = "tool_limit"
READ, PROXY, CONSULT, LEAD = "read", "proxy", "consult", "lead"
# Held to reading and searching, nothing changed: Claude Code's reading tools alone, Codex's read-only sandbox for the
# thread and the turn, Antigravity's deny settings. Not PROXY: a 代答 turn runs lark-cli and writes the contact's notes.
READING = (READ, CONSULT, LEAD)
# The turns without a shell that could run `covey device`: the device channel's reading tools are their workspace
# server's (core/device_tools.py). Not CONSULT: a 协作 ask gets none of the Bridge's tools.
DEVICE_TOOLS = (LEAD, READ)


def limit(ctx):
    """The turn's tool limit (one of the four), None for a turn as before."""
    return ctx.options.get(TOOL_LIMIT)


def reading(ctx) -> bool:
    """Whether the turn is held to reading and searching (``READING``)."""
    return limit(ctx) in READING


def bridge_tools(ctx) -> bool:
    """Whether the turn keeps the Bridge's tools its options carry (``options["mcp_config"]``: the butler's, a lead's):
    every turn but a 协作 ask's (CONSULT), whatever its options say."""
    return limit(ctx) != CONSULT


def by_limit(ctx, table, default=None):
    """What ``table`` (tool limit -> a backend's value for it) has for the turn's limit; ``default`` for a turn with
    none or with one the table does not name."""
    return table.get(limit(ctx), default)
