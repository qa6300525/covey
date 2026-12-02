"""How a turn's Claude CLI is started: its argv (stream_argv), its environment (turn_env) and where the
session's subagent transcripts are (subagents_dir). Which models its subagents run on is backends/claude/subagents.py."""

from __future__ import annotations

import json

from covey.backends.claude import redaction, subagents, tool_guard
from covey.backends.claude.sessions import ClaudeSessionStore, claude_projects_root
from covey.core.harness import CONSULT, LEAD, LOOK, PROXY, READ, TOOL_LIMIT, TOOL_NOTES

# No MCP server at all: the catalog's probe, and a turn held to READ, PROXY or CONSULT (none of the owner's MCP servers).
NO_MCP = ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
# A READ, CONSULT or LEAD turn's tools (core/harness.py): a project lead's (app/project_lead.py) keeps its Bridge tools.
READ_TOOLS = ("Read", "Grep", "Glob")
FILE_TOOLS = ("Edit", "Write", "NotebookEdit")  # What a LOOK turn goes without: Claude Code's tools that change files.
NO_AUTO_MEMORY = "CLAUDE_CODE_DISABLE_AUTO_MEMORY"  # Claude Code's auto memory off for the one process (turn_env).
# Claude Code's own scheduled tasks (CronCreate) off for every turn (turn_env): a durable one goes into the working
# directory's .claude/scheduled_tasks.json under that directory's one scheduler lock, which the next Claude Code started in
# the directory takes over once its holder is gone (2.1.331: "recovering stale scheduler lock"); a turn's process is gone
# when the turn ends, and the topics, the butler and the leads share their directories: another turn would run a task one
# made, with its own tools and limits (T1167). Covey has its own (到点回来看, 周期任务).
NO_CRON = "CLAUDE_CODE_DISABLE_CRON"


def stream_argv(backend, ctx, session_id=None, *, catalog=False, instructions=""):
    argv = [
        *ctx.backend_cmd,
        "-p",
        "--input-format",
        "stream-json",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--replay-user-messages",
        "--permission-prompt-tool",
        "stdio",
    ]
    if catalog:
        # Catalog discovery submits no prompt and loads no project MCP servers,
        # tools or hooks. The regular runtime keeps the user's CLI configuration.
        argv += [
            *NO_MCP,
            "--settings",
            '{"disableAllHooks":true}',
            "--tools",
            "",
        ]
    else:
        if session_id:
            argv += ["--resume", session_id]
            if ctx.options.get("resume_at"):
                # ↩️ 回退: the session's chain up to this entry only; the turn hangs its messages under it.
                argv += ["--resume-session-at", ctx.options["resume_at"]]
        elif ctx.options.get("fork_session"):
            argv += ["--resume", ctx.options["fork_session"]]
            if ctx.options.get("fork_at"):
                # A track of the butler (core/butler_tracks.py): the fork's chain ends at this entry, so a turn of
                # the source that is still running (its question already written) is not carried over.
                argv += ["--resume-session-at", ctx.options["fork_at"]]
            argv += ["--fork-session"]
        if instructions:
            # On every invocation; a resumed session keeps its first one's (app/sessions.py marks those).
            argv += ["--append-system-prompt", instructions]
        if ctx.model:
            argv += ["--model", ctx.model]
        if ctx.effort:
            argv += ["--effort", ctx.effort]
        if ctx.skip_permissions:
            argv += ["--dangerously-skip-permissions"]
        limit = ctx.options.get(TOOL_LIMIT)
        if ctx.options.get("mcp_config") and limit != CONSULT:
            # The butler's turn (the app sets it): its Bridge tools beside the user's own MCP servers, each
            # allowed without asking. Every other run has none of this.
            config = ctx.options["mcp_config"]
            argv += ["--mcp-config", json.dumps(config, ensure_ascii=False, separators=(",", ":")),
                     "--allowedTools", ",".join("mcp__" + name for name in config.get("mcpServers", {}))]
        if limit == CONSULT:
            # A 协作 ask (core/harness.py CONSULT): Read, Grep and Glob and no MCP server at all, whatever the options
            # carry (the Bridge's tools, a lead's tool list): what the turn was given before it was held to this is dropped
            # here, the last word before the CLI starts. No shell, so no write and no network; no AskUserQuestion either.
            argv += ["--tools", ",".join(READ_TOOLS), *NO_MCP]
        elif limit in (READ, PROXY):
            # Its tools narrowed (core/harness.py TOOL_LIMIT), with none of the owner's MCP servers; a turn with Bridge
            # tools of its own (the butler's, a lead's) is never one of these.
            argv += ["--tools", ",".join(READ_TOOLS if limit == READ else tool_guard.TOOLS)]
            argv += [] if ctx.options.get("mcp_config") else NO_MCP
        elif limit == LOOK:
            # No tool that changes files, in its subagents too; its shell stays for read-only commands.
            argv += ["--disallowedTools", ",".join(FILE_TOOLS)]
        elif limit == LEAD:
            # A project's lead (core/harness.py LEAD, app/project_lead.py): Claude Code's own tools narrowed to reading; the
            # MCP tools above (its Bridge tools) are not among the built-in ones --tools names, so they stay.
            argv += ["--tools", ",".join(READ_TOOLS)]
        # Its subagents' read-only Explore on Haiku (backends/claude/subagents.py), unless the setting says "same" or
        # the app sets the subagents' model (a retry after a refusal).
        argv += subagents.argv(ctx)
        # One --settings: a redacted topic's turn, its compaction included, talks to the model through the term relay;
        # a 代答 turn's shell and edit tools go through its PreToolUse hook (backends/claude/tool_guard.py).
        settings = redaction.settings(ctx)
        if limit == PROXY:
            settings["hooks"] = tool_guard.settings(ctx.options.get(TOOL_NOTES, ""))
        argv += ["--settings", json.dumps(settings, ensure_ascii=False)] if settings else []
    return backend.wrap_argv(argv, ctx)


def subagents_dir(ctx, session_id, env):
    """The directory of the session's subagent transcripts; None before the session is known or while
    no subagent has written one."""
    if not session_id:
        return None
    # Under either of the workdir's directories, the session's transcript there or not.
    for directory in ClaudeSessionStore(claude_projects_root(env)).project_dirs(ctx.workdir):
        candidate = directory / session_id / "subagents"
        if candidate.is_dir():
            return candidate
    return None


def turn_env(ctx, env):
    """The environment of a turn's Claude Code: ``env`` with the session state events on. The butler's turn
    (its Bridge tools in ``ctx.options["mcp_config"]``) loads every tool with the session instead of finding them
    through tool search, as Persona's assistant does: a Bridge tool called beside that search went out with no
    arguments and was refused (the first call of topic_start and of topic_send). Its subagents' model as
    backends/claude/subagents.py says."""
    child = {**subagents.turn_env(ctx, env), "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
             "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1", NO_CRON: "1"}
    if ctx.options.get("mcp_config") and ctx.options.get(TOOL_LIMIT) != CONSULT:
        child["ENABLE_TOOL_SEARCH"] = "false"
    if ctx.options.get(TOOL_LIMIT) == PROXY:
        child[NO_AUTO_MEMORY] = "1"
    return child
