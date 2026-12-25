"""How a turn's Claude CLI is started: its argv (stream_argv), its environment (turn_env) and where the
session's subagent transcripts are (subagents_dir). Which models its subagents run on is backends/claude/subagents.py."""

from __future__ import annotations

import contextlib
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from covey.backends.claude import redaction, subagents, tool_guard
from covey.backends.claude.sessions import ClaudeSessionStore, claude_projects_root
from covey.core import env as cenv, exec_targets
from covey.core.harness import CONSULT, LEAD, LOOK, PROXY, READ, TOOL_LIMIT, TOOL_NOTES
from covey.core.process import device_of

# No MCP server at all: the catalog's probe, and a turn held to READ, PROXY or CONSULT (none of the owner's MCP servers).
NO_MCP = ["--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}']
# A READ, CONSULT or LEAD turn's tools (core/harness.py): a project lead's (app/project_lead.py) keeps its Bridge tools.
READ_TOOLS = ("Read", "Grep", "Glob")
REMOTE_TOOLS = ("Read", "Write", "AskUserQuestion")
REMOTE_READ_ONLY_TOOLS = ("Read",)
FILE_TOOLS = ("Edit", "Write", "NotebookEdit")  # What a LOOK turn goes without: Claude Code's tools that change files.
NO_AUTO_MEMORY = "CLAUDE_CODE_DISABLE_AUTO_MEMORY"  # Claude Code's auto memory off for the one process (turn_env).
MCP_TOOL_TIMEOUT = "MCP_TOOL_TIMEOUT"  # Per-call MCP timeout in milliseconds for remote-execution turns (turn_env).
# Claude Code's own scheduled tasks (CronCreate) off for every turn (turn_env): a durable one goes into the working
# directory's .claude/scheduled_tasks.json under that directory's one scheduler lock, which the next Claude Code started in
# the directory takes over once its holder is gone (2.1.331: "recovering stale scheduler lock"); a turn's process is gone
# when the turn ends, and the topics, the butler and the leads share their directories: another turn would run a task one
# made, with its own tools and limits (T1167). Covey has its own (到点回来看, 周期任务).
NO_CRON = "CLAUDE_CODE_DISABLE_CRON"
CONTEXT_FILE = "claude-turn.md"
REMOTE_MCP_BRIDGE = Path(exec_targets.__file__).with_name("remote_mcp_bridge.py")
REMOTE_GUARD_HOOK = Path(__file__).with_name("remote_guard_hook.py")

REMOTE_RULES_TEMPLATE = """# 远端执行模式（大脑在本机 · 执行环境在 {node}）

当前话题运行在 **模型与执行机器解耦模式**：
- 推理运行在本机，**真实文件与执行环境在远端节点 `{node}`**{root_hint}；本机工作目录仅为不含代码的空占位目录。
- **严禁**调用本机命令或读写本机代码（本机工具已裁剪并由 PreToolUse 守卫硬拦截）；本机 `Read` 仅放行当前话题上下文 `claude-turn.md`、本轮检查点文件、拉回的远端文件与收到的附件；本机 `Write` 仅放行当前任务检查点。
- 所有远端操作必须经 `win_exec` MCP 工具完成：
  - `mcp__win_exec__win_info` / `win_list` / `win_read` / `win_grep`：查环境、列目录、读和搜索远端文件；
  - `mcp__win_exec__win_write` / `win_edit` / `win_exec`：修改远端文件或在远端执行命令（直接作用于远端机器，网络出错返回 `[uncertain]` 时禁止盲重试，须先只读核查远端状态）；
  - `mcp__win_exec__win_pull_file`：把远端图片或日志拉回本机临时目录后再用 `Read` 查看。
- 本话题为远端执行，Claude Code 原生「回退一步（rewind）」已禁用（文件快照仅追踪本机改动，无法撤销远端修改）。
"""

REMOTE_RULES_READ_ONLY_TEMPLATE = """# 远端只读执行模式（大脑在本机 · 只读访问 {node}）

当前话题运行在 **远端只读模式（READ / LEAD / LOOK）**：
- 推理运行在本机，**远端节点 `{node}`**{root_hint} 仅开放只读 MCP 工具（`mcp__win_exec__win_info` / `win_list` / `win_read` / `win_grep` / `win_pull_file`）。
- **严禁**任何远端或本机写入、编辑或命令执行（`win_write`、`win_edit`、`win_exec` 与本机写/命令工具均已被移除并硬拦截）。
"""


def remote_resolution(ctx):
    """Resolve ``(target, config_error)`` for ``ctx.workdir``; skips devices, CONSULT and PROXY turns."""
    if ctx is None:
        return None, ""
    options = getattr(ctx, "options", None) or {}
    limit = options.get(TOOL_LIMIT)
    if device_of(ctx) or limit in (CONSULT, PROXY):
        return None, ""
    return exec_targets.resolve(getattr(ctx, "workdir", None))


def remote_target(ctx):
    """Configured remote execution target (core/exec_targets.py) for ``ctx.workdir``, or None."""
    target, _ = remote_resolution(ctx)
    return target


def remote_read_only(ctx) -> bool:
    """Whether a remote-execution Claude Code turn is restricted to read-only tools."""
    options = getattr(ctx, "options", None) or {}
    return options.get(TOOL_LIMIT) in (READ, LEAD, LOOK)


def _write_mode_0600(path: Path, text: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        fh = os.fdopen(fd, "w", encoding="utf-8")
    except Exception:
        os.close(fd)
        raise
    with fh:
        fh.write(text)


class RemoteConfigError(RuntimeError):
    """Raised when remote-execution configuration is missing, unreadable, corrupt, or incomplete."""


class RemoteTurnFiles:
    """Per-turn temporary 0600 config files (``remote-exec.json`` and ``remote-guard.json``) for a remote Claude turn."""

    def __init__(self, ctx, target, *, checkpoint_path: str = "", read_only: bool | None = None) -> None:
        self.ctx = ctx
        self.target = target
        self.checkpoint_path = str(checkpoint_path or "")
        self.read_only = remote_read_only(ctx) if read_only is None else bool(read_only)
        self.dir: Path | None = None
        self.exec_cfg_path: Path | None = None
        self.guard_cfg_path: Path | None = None

    def __enter__(self) -> RemoteTurnFiles:
        refused = exec_targets.harness_refusal(self.target, "claude")
        if refused:
            raise RemoteConfigError(refused)
        state_dir = Path(self.ctx.state_dir)
        key = str(getattr(self.ctx, "topic_id", "") or "")
        pull_dir = state_dir / "tmp" / "remote-pull" / (key or "turn")
        base_servers = exec_targets.filter_remote_mcp_servers(
            ((self.ctx.options.get("mcp_config") or {}).get("mcpServers")) or {}
        )
        allow_servers = ["win_exec", *sorted(base_servers.keys())]
        topic_dir = Path(self.ctx.session_path).parent
        allow_read_dirs = [str(pull_dir), str(topic_dir / "incoming_media"), str(topic_dir / "handoff")]
        allow_read_files = [str(topic_dir / CONTEXT_FILE)]
        allow_write_files: list[str] = []
        if self.checkpoint_path:
            allow_read_files.append(self.checkpoint_path)
            if not self.read_only:
                allow_write_files.append(self.checkpoint_path)

        exec_cfg = {
            "relay_url": self.target.relay_url,
            "key_file": str(self.target.key_file),
            "node": self.target.node,
            "pull_dir": str(pull_dir),
            "direct_relay": self.target.direct_relay,
            "read_only": self.read_only,
        }
        guard_cfg = {
            "node": self.target.node,
            "read_only": self.read_only,
            "allow_mcp_servers": allow_servers,
            "allow_read_dirs": allow_read_dirs,
            "allow_read_files": allow_read_files,
            "allow_write_files": allow_write_files,
        }
        try:
            tmp_root = state_dir / "tmp"
            tmp_root.mkdir(parents=True, exist_ok=True)
            self.dir = Path(tempfile.mkdtemp(prefix="claude-remote-", dir=str(tmp_root)))
            os.chmod(self.dir, 0o700)
            self.exec_cfg_path = self.dir / "remote-exec.json"
            self.guard_cfg_path = self.dir / "remote-guard.json"
            _write_mode_0600(self.exec_cfg_path, json.dumps(exec_cfg, ensure_ascii=False, indent=2))
            _write_mode_0600(self.guard_cfg_path, json.dumps(guard_cfg, ensure_ascii=False, indent=2))
        except OSError as exc:
            self.close()
            raise RemoteConfigError(f"远端执行工具守卫没有写好（{type(exc).__name__}），这一轮没有启动") from None
        return self

    def close(self) -> None:
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None
            self.exec_cfg_path = None
            self.guard_cfg_path = None

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def mcp_config(self) -> dict:
        if self.exec_cfg_path is None:
            raise RuntimeError("远端执行 MCP 配置尚未准备")
        base_servers = exec_targets.filter_remote_mcp_servers(
            ((self.ctx.options.get("mcp_config") or {}).get("mcpServers")) or {}
        )
        base_servers["win_exec"] = {
            "command": sys.executable,
            "args": ["-I", "-B", str(REMOTE_MCP_BRIDGE.resolve()), str(self.exec_cfg_path)],
        }
        return {"mcpServers": base_servers}

    def hooks_settings(self) -> dict:
        if self.guard_cfg_path is None:
            raise RuntimeError("远端执行守卫配置尚未准备")
        command = shlex.join([
            sys.executable, "-I", "-B",
            str(REMOTE_GUARD_HOOK.resolve()),
            str(self.guard_cfg_path),
        ])
        return {"PreToolUse": [{"matcher": ".*", "hooks": [{"type": "command", "command": command}]}]}

    def rules_text(self) -> str:
        root_hint = f"（允许根目录 `{self.target.remote_root}`）" if self.target.remote_root else ""
        template = REMOTE_RULES_READ_ONLY_TEMPLATE if self.read_only else REMOTE_RULES_TEMPLATE
        return template.format(node=self.target.node, root_hint=root_hint)


@contextlib.contextmanager
def remote_turn_files(ctx, *, checkpoint_path: str = "", read_only: bool | None = None):
    """Yield ``(target, RemoteTurnFiles | None)`` for ``ctx``; raises ``RemoteConfigError`` on broken remote config."""
    target, config_error = remote_resolution(ctx)
    if config_error:
        raise RemoteConfigError(config_error)
    if target is None:
        yield None, None
        return
    with RemoteTurnFiles(ctx, target, checkpoint_path=checkpoint_path, read_only=read_only) as files:
        yield target, files


def stream_argv(backend, ctx, session_id=None, *, catalog=False, instructions="", remote_files=None,
                compact_debug=False):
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
        if remote_files is None:
            target, config_error = remote_resolution(ctx)
            if config_error:
                raise RemoteConfigError(config_error)
            if target is not None:
                raise RemoteConfigError(
                    f"远端执行目标 {target.node} 未注入安全配置，这一轮没有开始；不会回退到本机执行。"
                )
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
        if remote_files is not None:
            # Remote-execution turn: mount only win_exec (+ optional Bridge MCP) strictly, strip local shell/file/agent
            # built-ins, skip Explore/Bash subagents, and enforce fail-closed PreToolUse guard hook alongside redaction.
            config = remote_files.mcp_config()
            argv += [
                "--strict-mcp-config",
                "--mcp-config", json.dumps(config, ensure_ascii=False, separators=(",", ":")),
                "--allowedTools", ",".join("mcp__" + name for name in config.get("mcpServers", {})),
                "--tools", ",".join(REMOTE_READ_ONLY_TOOLS if remote_files.read_only else REMOTE_TOOLS),
            ]
            settings = redaction.settings(ctx)
            # Explicitly keep hooks enabled so host ~/.claude/settings.json cannot disable PreToolUse guard.
            settings["disableAllHooks"] = False
            settings["hooks"] = remote_files.hooks_settings()
            argv += ["--settings", json.dumps(settings, ensure_ascii=False)]
        else:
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
    if (compact_debug and sys.platform.startswith("linux") and not catalog and not device_of(ctx)
            and remote_files is None and cenv.get("COVEY_CLAUDE_COMPACT_DEBUG") == "1"):
        argv += ["--debug-file", "/dev/stderr"]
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


def turn_env(ctx, env, *, remote_target=None):
    """The environment of a turn's Claude Code: ``env`` with the session state events on. The butler's turn
    (its Bridge tools in ``ctx.options["mcp_config"]``) loads every tool with the session instead of finding them
    through tool search, as Persona's assistant does: a Bridge tool called beside that search went out with no
    arguments and was refused (the first call of topic_start and of topic_send). Its subagents' model as
    backends/claude/subagents.py says."""
    child = {**subagents.turn_env(ctx, env), "CLAUDE_CODE_EMIT_SESSION_STATE_EVENTS": "1",
             "CLAUDE_CODE_SDK_READS_SESSION_STATE": "1", NO_CRON: "1"}
    if (ctx.options.get("mcp_config") and ctx.options.get(TOOL_LIMIT) != CONSULT) or remote_target is not None:
        child["ENABLE_TOOL_SEARCH"] = "false"
    if ctx.options.get(TOOL_LIMIT) == PROXY or remote_target is not None:
        child[NO_AUTO_MEMORY] = "1"
    if remote_target is not None:
        child[MCP_TOOL_TIMEOUT] = str(int(remote_target.timeout_seconds) * 1000)
    return child
