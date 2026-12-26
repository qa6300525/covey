#!/usr/bin/env python3
"""The Claude Code Harness: its spec and backend.

All bridge behavior lives in the components of ``covey.app.app``; this file
only describes the Claude Code Harness: every turn runs ``claude -p`` with stream-json
input and output in ``--workdir`` (``backends/claude/runtime.py``), multi-turn
continuity via ``--resume <session_id>``; an ordinary topic's rules are appended to Claude Code's own system prompt
(``system_instructions``, ``--append-system-prompt``; the CLI keeps a session's first one until it compacts), the turn's
context in a file of the topic and the owner's words alone as the message (app/runs.py); a resumed
session compacted before the turn when asked (``backends/claude/compaction.py``); a topic that chose
redaction through its term relay (``backends/claude/redaction.py``). A topic on a removed provider's model
(core/providers.py RETIRED_PREFIXES) is refused before Claude Code starts.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import shlex
from typing import Any

from covey.core import exec_targets, extensions, gateways
from covey.core.harness import BackendRuntime, HarnessCapabilities, HARNESS_REGISTRY, for_device

from covey.core.process import device_of
from covey.core.process_env import child_process_env, process_device
from covey.core.harness import BackendConfig, BridgeContext, HarnessSpec, RunRequest, RunResult, UUID_RE
from covey.backends.claude.argv import remote_read_only, remote_resolution, remote_target
from covey.backends.claude.models import model_catalog
from covey.backends.claude import gateway as claude_gateway, redaction, rewind
from covey.core.providers import retired_provider, retired_provider_notice

STATE_DIR_NAME = "claude-lark-bridge"

# Literal defaults: the LARK_CLAUDE_BRIDGE_* variables that set them are no longer read (core/ignored_env.py).
DEFAULT_MODEL = "opus"
DEFAULT_EFFORT = "xhigh"
DEFAULT_CLAUDE_CMD = "claude"
# prompt_notes of a topic that chose redaction (backends/claude/redaction.py).
REDACTION_NOTE = ("这段对话里有些名字在发给你之前换成了替身，其中一些是 RX 加 8 位十六进制数。替身照原样写，路径和代码里也一样；"
                  "不要猜，也不要问它代表什么。")
DEFAULT_CLAUDE_TIMEOUT = 0
SKIP_PERMISSIONS_DEFAULT = True
LOGIN_SHELL_DEFAULT = False
# Claude Code compacts its context when it nears this many tokens instead of near the model's window.
AUTO_COMPACT_ENV = "CLAUDE_CODE_AUTO_COMPACT_WINDOW"
# With this set, Claude Code behind a gateway (ANTHROPIC_BASE_URL) also lists the gateway's /v1/models
# (claude-opus-5, …) after its four tier aliases; it reads them from its cache and refreshes the
# cache in the background (2.1.310). Without a gateway it does nothing (the launch card had no Opus 5).
GATEWAY_MODELS_ENV = "CLAUDE_CODE_ENABLE_GATEWAY_MODEL_DISCOVERY"

CLAUDE_SPEC = HarnessSpec(
    name="claude",
    title="Claude Code",
    prompt_agent_name="Claude Code",
    idempotency_prefix="claude-lark",
    env_prefix="LARK_CLAUDE_BRIDGE",
    state_dir_name=STATE_DIR_NAME,
    session_filename="claude_session_id",
    session_pattern=UUID_RE,
    default_profile=None,  # Always the Bridge's --profile (app/unified.py).
)


class ClaudeBackend(BackendRuntime):
    def add_cli_args(self, parser: Any) -> None:
        # Public config contract: a deployment can explicitly name the only supported transport.
        parser.add_argument("--claude-transport", choices=["stream-json"], default="stream-json")
        parser.add_argument("--model", default=DEFAULT_MODEL, help="claude --model (default: opus)")
        parser.add_argument(
            "--effort",
            default=DEFAULT_EFFORT,
            help="claude --effort: low|medium|high|xhigh|max|ultracode (default: xhigh)",
        )
        parser.add_argument("--claude-cmd", default=DEFAULT_CLAUDE_CMD, help="claude executable / wrapper command")
        parser.add_argument(
            "--claude-timeout",
            type=int,
            default=DEFAULT_CLAUDE_TIMEOUT,
            help="max seconds per background claude job; <=0 disables the timeout",
        )
        parser.add_argument(
            "--no-skip-permissions",
            action="store_true",
            help="do NOT pass --dangerously-skip-permissions to claude",
        )
        parser.add_argument(
            "--claude-login-shell",
            action="store_true",
            default=LOGIN_SHELL_DEFAULT,
            help="start claude through `bash -ic`, for an environment that interactive shell setup provides; "
                 "the command must still be on the Bridge's PATH or absolute, since the preflight checks do not "
                 "go through that shell (default: off)",
        )
        parser.add_argument(
            "--claude-auto-compact-window",
            type=_token_count,
            metavar="TOKENS",
            help=f"set {AUTO_COMPACT_ENV} for the claude child (default: unset, its environment is left as is)",
        )
        parser.add_argument(
            "--claude-compact-between-turns",
            type=_token_count,
            metavar="TOKENS",
            help="compact a resumed session before the turn when its context at the end of the last turn "
                 "reached TOKENS (default: only when the Bridge asks, as the butler's threshold does)",
        )

    def build_config(self, args: Any) -> BackendConfig:
        options = {"transport": "stream-json"}
        if args.claude_auto_compact_window:
            options["auto_compact_window"] = args.claude_auto_compact_window
        if args.claude_compact_between_turns:
            options["compact_between_turns"] = args.claude_compact_between_turns
        if args.claude_login_shell:
            options["login_shell"] = True
        return BackendConfig(
            model=args.model,
            effort=args.effort,
            timeout=args.claude_timeout,
            backend_cmd=shlex.split(args.claude_cmd),
            skip_permissions=not args.no_skip_permissions and SKIP_PERMISSIONS_DEFAULT,
            options=options,
        )

    def child_env(self, ctx: BridgeContext) -> dict[str, str]:
        """The Bridge's environment for a claude child, with the gateway's models unless the Bridge's
        environment names its own value; the compaction window only when configured."""
        env = child_process_env(ctx.workdir, device=process_device(ctx))
        env.setdefault(GATEWAY_MODELS_ENV, "1")
        target, config_error = remote_resolution(ctx)
        if target is None and not config_error:
            # Every local turn backs up the files it edits, so ↩️ 回退 can put them back (backends/claude/rewind.py).
            env.setdefault(rewind.FILE_CHECKPOINTS_ENV, "1")
        window = ctx.options.get("auto_compact_window")
        if window:
            env[AUTO_COMPACT_ENV] = str(window)
        return env

    def start_refusal(self, ctx: BridgeContext):
        """Refuse a remote-execution turn before Claude Code starts when config is broken, harness is disallowed, or node is offline."""
        if device_of(ctx):
            return None
        target, config_error = remote_resolution(ctx)
        if config_error:
            return ("workdir_missing", config_error, 0.0)
        if target is not None:
            refused = exec_targets.harness_refusal(target, "claude")
            if refused:
                return ("workdir_missing", refused, 0.0)
            ok, reason, code = exec_targets.probe_online_detail(target)
            if not ok:
                return (code or exec_targets.classify_probe_error(reason), reason, 0.0)
        return None

    def wrap_argv(self, argv: list[str], ctx: BridgeContext) -> list[str]:
        if device_of(ctx):  # The device's login shell is the spawn request's ``shell`` (core/device_link.py).
            return argv
        if not ctx.options.get("login_shell"):
            return argv
        return ["bash", "-ic", shlex.join(argv)]

    def capabilities(self, ctx):
        from covey.backends.claude.process import IMAGE_FRAME
        from covey.core.attachments import MAX_IMAGE_BYTES
        target, config_error = remote_resolution(ctx)
        remote_active = target is not None or bool(config_error)
        return for_device(HarnessCapabilities(questions=True, image_bytes=MAX_IMAGE_BYTES, image_frame=IMAGE_FRAME, steering=True,
            native_fork=True, rate_limit_retry=True, incomplete_retry=True, fault_retry=True, steer_reads=True, compaction=True,
            command_stop=True, turn_export=True, redaction=True, rewind=not remote_active, bridge_tools=True, read_only=True,
            # 协作 asks held to CONSULT in a fork (C8 on the installed CLI: tests/test_collab_c8.py).
            collab=True,
            # The rules at system level and the owner's words alone as the message, for an ordinary topic (app/runs.py).
            system_instructions=True,
            # A stopped or rate-limited turn resumes in its own session (--resume after stdin closed and a SIGTERM, 2.1.332).
            resume_interrupted=True), ctx)

    def catalog_fingerprint(self, ctx):
        """Stat-only fingerprint of the configured Claude CLI command and user settings file."""
        if device_of(ctx):
            return None
        from covey.core import claude_retention
        from covey.core.model_settings import command_fingerprint
        cmd_fp = command_fingerprint(getattr(ctx, "backend_cmd", None) or ("claude",))
        settings_path = claude_retention.settings_path()
        try:
            st = settings_path.stat()
            settings_fp = (st.st_mtime_ns, st.st_size)
        except OSError:
            settings_fp = None
        return cmd_fp, settings_fp

    def model_catalog(self, ctx):
        native = model_catalog(self, ctx, self.child_env(ctx))
        return _merge_native_first(native, claude_gateway.cached(ctx))

    def refresh_model_catalog(self, ctx):
        native = model_catalog(self, ctx, self.child_env(ctx), refresh=True)
        return _merge_native_first(native, claude_gateway.refresh(ctx))

    def normalize_model_settings(self, ctx, model, effort):
        if not model:
            return model, effort
        catalog = self.model_catalog(ctx)
        if model not in catalog:
            raise ValueError("模型已不在 Claude 目录中；请在主聊天发送新消息，在启动卡上选择其他模型")
        levels = {item["effort"] for item in catalog[model]["supported_reasoning_levels"]}
        if effort and not levels and gateways.for_model("claude", model) is not None:
            return model, ""
        if effort and effort not in levels:
            raise ValueError("该 Claude 模型不支持此推理档位")
        return model, effort

    def retired_gateway(self, ctx):
        """Whether the topic's model is a "<gateway>/<model>" id not on the account's menu (a gateway model removed
        since the topic chose it), whose id would otherwise go to the account's Claude Code. One belonging to an
        active configured Claude gateway or listed under a prefixed id on the account's gateway runs; when the menu
        cannot be read, Claude Code says."""
        model = str(ctx.model or "")
        if "/" not in model:
            return False
        if gateways.for_model("claude", model) is not None:
            return False
        try:
            catalog = self.model_catalog(ctx)
            bare = model.split("[", 1)[0]
            return model not in catalog and bare not in catalog and f"{bare}[1m]" not in catalog
        except (RuntimeError, OSError, ValueError):
            return False

    def run(self, request: RunRequest) -> RunResult:
        request.check_cancelled()
        # Also a job submitted before the provider was removed (core/model_settings.py refuses new ones).
        removed = retired_provider(request.context.model)
        if removed:
            raise ValueError(retired_provider_notice(removed))
        if self.retired_gateway(request.context):
            raise ValueError("本话题的模型所在网关已下线，不能再用它；请点任务卡上的“换配置”选择其他模型")
        return redacted_stream(self, request, self.child_env(request.context))

    def compact_session(self, request: RunRequest) -> bool:
        """``/compact`` on ``request.session_id`` and nothing else (the butler's idle compaction): the turn's
        environment and, for a redacted topic, its term relay (backends/claude/runtime.py compact_only)."""
        from covey.backends.claude.runtime import compact_only
        if device_of(request.context):
            return False  # The session is on a device: its file is not ours to read (compact_before_turn).
        ctx, env = request.context, self.child_env(request.context)
        want_redact = redaction.wanted(ctx)
        with _extension_turn(ctx, env, run_id=request.inputs.run_id) as (ctx, env):
            with claude_gateway.turn(ctx, env, request=request) as (ctx, env):
                request = dataclasses.replace(request, context=ctx)
                if not want_redact:
                    return compact_only(self, request, env)
                with redaction.turn(ctx, env, run_id=request.inputs.run_id) as (ctx, env):
                    return compact_only(self, dataclasses.replace(request, context=ctx), env)

    def handoff_summary(self, ctx, session_id, prompt, *, redact, cancel=None, run_id=""):
        """(text, outcome) of a handoff summary on a fork of ``session_id`` (backends/claude/handoff.py), for the
        first run after 🔁 换配置 away from this session (app/switch_handoff.py). ``redact``: the session's turns went
        through the term relay; then, or when ``ctx``'s topic has 敏感词脱敏 on now, so does the summary call. It is
        not sent when the relay cannot run or the topic's setting cannot be read. ``run_id``: its row in the relay's
        counts, apart from the turns'."""
        from covey.backends.claude.handoff import summarize
        env = self.child_env(ctx)
        try:
            want_redact = redact or redaction.wanted(ctx)
            with _extension_turn(ctx, env, run_id=run_id) as (ctx, env):
                with claude_gateway.turn(ctx, env) as (ctx, env):
                    if not want_redact:
                        return summarize(self, ctx, session_id, prompt, env, cancel=cancel)
                    with redaction.turn(ctx, env, run_id=run_id) as (ctx, env):
                        return summarize(self, ctx, session_id, prompt, env, cancel=cancel)
        except redaction.Unavailable:
            return "", "敏感词中继不可用，没有发送"
        except ValueError as exc:
            return "", "出错（" + str(exc).split("；")[0].split("。")[0][:60] + "）"

    def export_turn(self, ctx, session_id, since, until):
        """The turn's requests and responses from Claude Code's session records (backends/claude/export.py)."""
        from covey.backends.claude.export import export_turn
        return export_turn(ctx, session_id, since, until, self.child_env(ctx))

    def subagent_report(self, ctx, session_id, since):
        """Each subagent of the session's turn from ``since``: its description, end and last text (backends/claude/subagent_report.py)."""
        from covey.backends.claude.subagent_report import report
        return report(ctx, session_id, since, self.child_env(ctx))

    def rewind_point(self, ctx, session_id, prompt_uuid):
        """Where dropping the turn ``prompt_uuid`` began leaves the session (backends/claude/rewind.py)."""
        return rewind.rewind_point(ctx, session_id, prompt_uuid, self.child_env(ctx))

    def rewind_files(self, ctx, session_id, prompt_uuid):
        """Put back the files that turn's edit tools changed."""
        return rewind.rewind_files(self, ctx, session_id, prompt_uuid, self.child_env(ctx))

    def prompt_runtime_note(self, ctx: BridgeContext) -> str:
        target = remote_target(ctx)
        if target is not None:
            root_note = f"（根目录 {target.remote_root}）" if target.remote_root else ""
            if remote_read_only(ctx):
                return (f"Claude Code 远端只读模式：模型运行在本机，仅允许通过 win_exec MCP 只读访问节点 {target.node}{root_note}；"
                        "远端写入/命令与本机写/命令工具均已被移除并硬拦截，不支持回退一步")
            return (f"Claude Code 远端执行模式：模型运行在本机，所有远端代码读写与命令通过 win_exec MCP 发往节点 {target.node}{root_note}；"
                    "本机工作区为空占位目录，本机命令与非白名单文件读写已被守卫硬拦截；本话题不支持回退一步（文件快照仅追踪本机改动）")
        if ctx.skip_permissions:
            return "Claude Code 权限模式：bypass（--dangerously-skip-permissions）"
        # backends/claude/control.py answers the root AskUserQuestion and denies anything else.
        return "Claude Code 权限模式：default，桥接器只回答 AskUserQuestion，其他权限请求一律拒绝"

    def prompt_notes(self, ctx: BridgeContext) -> tuple[str, ...]:
        return self._completion_notes(ctx) + (REDACTION_NOTE,) * _redacted_topic(ctx)

    def _completion_notes(self, ctx: BridgeContext) -> tuple[str, ...]:
        wait, total = ctx.options.get("completion_wait_seconds"), ctx.options.get("completion_total_seconds")
        limits = ([f"每次回复后 {_duration(wait)}"] if wait else []) + (
            [f"第一次回复后 {_duration(total)}"] if total else []) + (
            [f"任务超时（{_duration(ctx.timeout)}）"] if ctx.timeout > 0 else [])
        # A reply that only says "still waiting" would stand as the answer once the work has ended.
        last_reply = ("你的最后一条回复就是用户留下的答案，所以每条回复都要能单独成立；"
                      "答案要用到后台工作的结果时，等它出来再结束这一轮。")
        if not limits:
            return ("回复之后还在跑的后台命令或 Agent 会让这个任务一直开着，直到它们结束，没有时限，在那之前用户看到的都是在做。"
                    "只为会自己结束的事（等待、构建、检查）开后台任务，用不上了就停掉，不要在后台留下服务或 `tail -f`。"
                    + last_reply,)
        return ("回复之后还在跑的后台命令或 Agent 会让这个任务一直开着。"
                f"桥接器最多等到{'或'.join(limits)}；之后停掉 Claude 和这些任务，把你最后一条完整的回复连同一条说明发出去。"
                "不要开预计会超过这个时间的后台等待，改在回复里说用户什么时候再问。" + last_reply,)

    def startup_lines(self, ctx: BridgeContext) -> list[str]:
        window, between = ctx.options.get("auto_compact_window"), ctx.options.get("compact_between_turns")
        return [
            f"claude_cmd={ctx.backend_cmd} model={ctx.model or '(default)'} "
            f"effort={ctx.effort or '(default)'} skip_permissions={ctx.skip_permissions} "
            f"login_shell={bool(ctx.options.get('login_shell'))} transport=stream-json"
            + (f" auto_compact_window={window}" if window else "")
            + (f" compact_between_turns={between}" if between else "")
        ]

    def on_startup(self, ctx: BridgeContext) -> None:
        return None


@contextlib.contextmanager
def _extension_turn(ctx, env, *, run_id=""):
    """Optional extension hook around a Claude Code turn (core/extensions.py ``claude_turn``)."""
    hook = extensions.hook("claude_turn")
    if hook is None:
        yield ctx, env
        return
    with hook.turn(ctx, env, run_id=run_id) as wrapped:
        yield wrapped


def redacted_stream(backend, request, env):
    """``run_stream`` for the turn; through the term relay when the topic chose redaction. A turn that
    cannot be redacted fails before Claude Code starts, with the reason on the card."""
    from covey.backends.claude.runtime import run_stream
    ctx = request.context
    try:
        want_redact = redaction.wanted(ctx)
        with _extension_turn(ctx, env, run_id=request.inputs.run_id) as (ctx, env):
            with claude_gateway.turn(ctx, env, request=request) as (ctx, env):
                request = dataclasses.replace(request, context=ctx)
                if not want_redact:
                    return run_stream(backend, request, env)
                with redaction.turn(ctx, env, run_id=request.inputs.run_id) as (ctx, env):
                    return run_stream(backend, dataclasses.replace(request, context=ctx), env)
    except redaction.Unavailable as exc:
        return redaction.unavailable_result(request, exc)


def _redacted_topic(ctx):
    try:
        return redaction.wanted(ctx)
    except ValueError:
        return False  # The turn itself fails and says why.


def _token_count(value: str) -> int:
    try:
        tokens = int(value)
    except ValueError:
        tokens = 0
    if tokens <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive number of tokens, got {value!r}")
    return tokens


def _merge_native_first(native: dict, gw: dict) -> dict:
    """Keep Claude's native catalog rows ahead of unified gateway rows without letting gateway slugs shadow native ones."""
    if not gw:
        return native
    merged = dict(native)
    for slug, row in gw.items():
        merged.setdefault(slug, row)
    return merged


def _duration(seconds):
    seconds = int(seconds)
    if seconds % 3600 == 0:
        return f"{seconds // 3600} 小时"
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds} 秒"


HARNESS_REGISTRY.register("claude", ClaudeBackend)
