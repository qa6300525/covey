#!/usr/bin/env python3
"""The Claude Code Harness: its spec and backend.

All bridge behavior lives in the components of ``covey.app.app``; this file
only describes the Claude Code Harness: every turn runs ``claude -p`` with stream-json
input and output in ``--workdir`` (``backends/claude/runtime.py``), multi-turn
continuity via ``--resume <session_id>``; the bridge rules travel at the system level, appended to Claude Code's own
system prompt on every invocation (``system_instructions``, app/memory/rules_sent.py); a resumed
session compacted before the turn when asked (``backends/claude/compaction.py``). A topic on a removed provider's model
(core/providers.py RETIRED_PREFIXES) is refused before Claude Code starts.
"""

from __future__ import annotations

import argparse
import contextlib
import dataclasses
import logging
import shlex
import time
from pathlib import Path
from typing import Any

from covey.core import exec_targets, extensions, gates, gateways, home, topic_wake
from covey.core.budgets import default_level
from covey.core.harness import BackendRuntime, HarnessCapabilities, HARNESS_REGISTRY, for_device

from covey.core.process import device_of
from covey.core.process_env import child_process_env, process_device
from covey.core.harness import COORDINATOR, BackendConfig, BridgeContext, HarnessSpec, RunRequest, RunResult, UUID_RE
from covey.core.state import read_json
from covey.backends.claude.models import (
    GATEWAY_ONLY_EFFORTS,
    cached_catalog as memory_cached_catalog,
    gateway_models,
    model_catalog,
    saved_native_models,
    with_extension_models,
)
from covey.backends.claude import rewind, upstream
from covey.backends.claude.argv import TURN_HOOKS, merge_hooks, remote_read_only, remote_resolution, remote_target
from covey.backends.gateway.catalog import PLACEHOLDER_KEY, gateway_relay, with_loopback_no_proxy
from covey.core.providers import missing_gateway, provider_of, retired_provider, retired_provider_notice

LOG = logging.getLogger(__name__)
HIDDEN_MODEL_PREFIXES = ("claude-sonnet-", "claude-haiku-", "claude-opus-4-")
LAUNCH_CATALOG_TTL = 3600

STATE_DIR_NAME = "claude-lark-bridge"

# Literal defaults: the LARK_CLAUDE_BRIDGE_* variables that set them are no longer read (core/ignored_env.py).
DEFAULT_MODEL = "claude-fable-5"
DEFAULT_EFFORT = "xhigh"
DEFAULT_CLAUDE_CMD = "claude"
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


def _catalog_levels(row) -> list[str]:
    """Extract ordered effort level names from a Claude live or cached launch catalog row."""
    if not isinstance(row, dict):
        return []
    supported = row.get("supported_reasoning_levels")
    if isinstance(supported, list):
        return [item["effort"] for item in supported if isinstance(item, dict) and isinstance(item.get("effort"), str) and item["effort"]]
    levels = row.get("levels")
    return [level for level in levels if isinstance(level, str) and level] if isinstance(levels, list) else []


def _pick_catalog_model(catalog: dict, want_model: str) -> str:
    """Pick ``want_model`` if it is in ``catalog``; else the first explicit visible Claude model."""
    if want_model and want_model != "default" and want_model in catalog:
        return want_model
    candidates = [slug for slug in catalog if isinstance(slug, str) and slug and slug != "default" and not retired_provider(slug)]
    visible = [slug for slug in candidates if not slug.rsplit("/", 1)[-1].startswith(HIDDEN_MODEL_PREFIXES)]
    if visible:
        return visible[0]
    if candidates:
        return candidates[0]
    return want_model


def resolve_settings(model, effort, *, default_model=DEFAULT_MODEL, default_effort=DEFAULT_EFFORT,
                     catalog=None, strict=False) -> tuple[str, str]:
    """Resolve omitted Claude model/effort to configured defaults validated against ``catalog``."""
    raw_model = model.strip() if isinstance(model, str) else ""
    if raw_model == "default":
        raw_model = ""
    raw_effort = effort.strip() if isinstance(effort, str) else ""
    if raw_effort == "default":
        raw_effort = ""
    want_model = default_model.strip() if isinstance(default_model, str) else ""
    if want_model in ("", "default"):
        want_model = DEFAULT_MODEL
    want_effort = default_effort.strip() if isinstance(default_effort, str) else ""
    if want_effort in ("", "default"):
        want_effort = DEFAULT_EFFORT
    if catalog:
        if raw_model:
            if strict and raw_model not in catalog:
                raise ValueError("模型已不在 Claude 目录中；请在主聊天发送新消息，在启动卡上选择其他模型")
            chosen_model = raw_model
        else:
            chosen_model = _pick_catalog_model(catalog, want_model)
        if chosen_model in catalog:
            levels = _catalog_levels(catalog[chosen_model])
            if raw_effort:
                if strict and raw_effort not in levels:
                    raise ValueError(f"Claude 模型 {chosen_model} 不支持推理档位 {raw_effort}"
                                     f"（它可选：{'、'.join(levels) or '无'}），请换模型或档位后再发")
                return chosen_model, raw_effort
            # None given: the Bridge's --effort where the model has it, else its registered default (core/budgets.py).
            return chosen_model, want_effort if want_effort in levels else default_level(levels)
        if raw_effort:
            return chosen_model, raw_effort
        return chosen_model, ("" if "haiku" in chosen_model.lower() else want_effort)
    chosen_model = raw_model or want_model
    if raw_effort:
        return chosen_model, raw_effort
    return chosen_model, ("" if raw_model and "haiku" in chosen_model.lower() else want_effort)


def launch_cached_catalog(state_dir) -> dict:
    """Read fresh cached ``<state_dir>/launch-models/claude.json`` without spawning a CLI probe."""
    if not state_dir:
        return {}
    try:
        cached = read_json(Path(state_dir) / "launch-models" / "claude.json")
        updated_at = float(cached["updated_at"])
        models = cached["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    if not isinstance(models, dict) or not (0 <= time.time() - updated_at <= LAUNCH_CATALOG_TTL):
        return {}
    return models


class ClaudeBackend(BackendRuntime):
    default_model = DEFAULT_MODEL
    default_effort = DEFAULT_EFFORT
    # normalize_model_settings probes the live claude CLI when its 60s cache misses (up to 30s), so skip it on the
    # synchronous message-consumer path for already-bound non-empty models; omitted model/effort still resolves defaults.
    normalize_non_empty_on_submit = False
    resolve_empty_effort_on_submit = True

    def add_cli_args(self, parser: Any) -> None:
        # compat(ab0ce25): options that no longer do anything, kept so a harnesses.json written before still
        # parses: --claude-transport, whose one-shot cli transport went in ab0ce25 (only stream-json is accepted),
        # and the TRAE provider's --traex-ppe-env (0fec8a0) and --traex-site (4ed3b95), unlisted, which went with
        # it; retire when no harnesses.json passes one (compat_report: removed-options)
        parser.add_argument("--claude-transport", choices=["stream-json"], default="stream-json")
        parser.add_argument("--traex-ppe-env", help=argparse.SUPPRESS)
        parser.add_argument("--traex-site", help=argparse.SUPPRESS)
        # --claude-profiles went with the Claude gateway profiles: this machine's own Claude Code
        # login is what runs; its value is ignored and startup logs one line (same check as the options above)
        parser.add_argument("--claude-profiles", help=argparse.SUPPRESS)
        parser.add_argument("--model", default=DEFAULT_MODEL, help="claude --model (default: claude-fable-5)")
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
        if args.claude_profiles:
            options["ignored_claude_profiles"] = True
        model = (args.model or "").strip() or DEFAULT_MODEL
        effort = (args.effort or "").strip() or DEFAULT_EFFORT
        self.default_model = model
        self.default_effort = effort
        return BackendConfig(
            model=model,
            effort=effort,
            timeout=args.claude_timeout,
            backend_cmd=shlex.split(args.claude_cmd),
            skip_permissions=not args.no_skip_permissions and SKIP_PERMISSIONS_DEFAULT,
            options=options,
        )

    def child_env(self, ctx: BridgeContext) -> dict[str, str]:
        """The Bridge's environment for a claude child, with the gateway's models unless the Bridge's
        environment names its own value; the compaction window only when configured."""
        env = child_process_env(ctx.workdir, device=process_device(ctx))
        env.update(home.env(ctx))  # COVEY_HOME, COVEY_TOPIC, COVEY_STATE and <数据根>/bin on PATH (core/home.py).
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
            ok, reason = exec_targets.probe_online(target)
            if not ok:
                return ("workdir_missing", reason, 0.0)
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
        provided = {gates.STOP_COMMAND, gates.HANDOFF_SUMMARY, gates.SUBAGENT_REPORT,
                    gates.COMPACT_SESSION, gates.POLICY_SIGNALS, gates.QUOTA_REFINE, gates.ONE_SHOT}
        if not remote_active:
            provided.add(gates.FORK_AT)
        return for_device(HarnessCapabilities(
            # question_mode, question_tool: backends/claude/control.py answers the root's AskUserQuestion, its turn open.
            question_mode=gates.LIVE, question_tool="AskUserQuestion", steer=gates.LIVE, steer_reads=True,
            # The bridge rules by --append-system-prompt on every invocation: a session keeps its first one's, a compaction
            # renders them again from the invocation's own (Claude Code 2.1.331, app/memory/rules_sent.py).
            system_rules=gates.COMPACTION, retry=frozenset(gates.RETRIES),
            # 协作 asks held to CONSULT in a fork (C8 on the installed CLI: tests/test_collab_c8.py).
            consult=True, read_only=True, bridge_tools=True, native_fork=True, rewind=not remote_active, session_files=True,
            compaction=True,
            # tool_budget: TurnHooks' PostToolUse reminds the butler, its PreToolUse refuses past the budget.
            tool_budget=gates.HOOK, images=(MAX_IMAGE_BYTES, IMAGE_FRAME),
            # stop_command: ClaudeControl.stop_command (backends/claude/command_stop.py); fork_at: rewind_point and
            # resume_at fork a session at one of its prompts (backends/claude/rewind.py); policy_signals: its explicit
            # upstream safety signals (backends/claude/policy.py); quota_refine: a failure read with its login's quota
            # snapshot (app/turns/quota_failure.py); one_shot: the Bridge's own one-shot of it (app/butler/track_judge.py).
            provides=frozenset(provided)), ctx)

    def _catalog_with_extras(self, ctx, refresh: bool = False):
        try:
            native = model_catalog(self, ctx, self.child_env(ctx), refresh=refresh)
        except (RuntimeError, ValueError, OSError) as error:
            extra = with_extension_models(gateway_models(ctx, refresh=refresh))
            if not extra:
                raise
            # A probe that timed out or was not cleaned up (RuntimeError) says nothing of Claude Code's own models: the
            # last saved list's stay beside the gateway's, as backends/agy/bridge.py keeps agy's. Written back without
            # them, the launch card lost them until the next probe came through, and its default fell to the first
            # gateway model. Another failure (no CLI, a refused login) drops them as before.
            kept = saved_native_models(ctx) if isinstance(error, RuntimeError) else {}
            LOG.warning("claude model catalog probe failed (%s); listing %d saved native and %d gateway/extension models",
                        error, len(kept), len(extra))
            return {**kept, **extra}
        merged = dict(native)
        for slug, row in gateway_models(ctx, refresh=refresh).items():
            merged.setdefault(slug, row)
        return with_extension_models(merged)

    def catalog_fingerprint(self, ctx):
        """Stat-only fingerprint of the local Claude CLI binary; changes wake catalog refresh."""
        if device_of(ctx):
            return None
        from covey.core.model_settings import binary_fingerprint
        return binary_fingerprint("claude")

    def model_catalog(self, ctx):
        return self._catalog_with_extras(ctx, refresh=False)

    def refresh_model_catalog(self, ctx):
        return self._catalog_with_extras(ctx, refresh=True)

    def cached_catalog(self, ctx):
        """Return warm in-memory or cached launch catalog without spawning a Claude CLI probe."""
        warm = memory_cached_catalog(ctx)
        base = warm if warm else launch_cached_catalog(getattr(ctx, "state_dir", None))
        gw = gateway_models(ctx, refresh=False)
        if not gw:
            return base
        return {**gw, **base}

    def _configured_defaults(self, ctx=None, prefer_ctx=False) -> tuple[str, str]:
        want_model = (getattr(ctx, "model", "") or "").strip() if prefer_ctx and ctx is not None else ""
        if want_model in ("", "default"):
            want_model = (self.default_model or "").strip()
        if want_model in ("", "default"):
            want_model = DEFAULT_MODEL
        want_effort = (getattr(ctx, "effort", "") or "").strip() if prefer_ctx and ctx is not None else ""
        if want_effort in ("", "default"):
            want_effort = (self.default_effort or "").strip()
        if want_effort in ("", "default"):
            want_effort = DEFAULT_EFFORT
        return want_model, want_effort

    def resolve_default_settings(self, ctx, model="", effort="") -> tuple[str, str]:
        """Resolve omitted model/effort using configured defaults and non-blocking cached catalog."""
        want_model, want_effort = self._configured_defaults(ctx, prefer_ctx=True)
        catalog = self.cached_catalog(ctx) if ctx is not None else {}
        return resolve_settings(model, effort, default_model=want_model, default_effort=want_effort,
                                catalog=catalog, strict=False)

    def resolve_argv_settings(self, ctx) -> tuple[str, str]:
        """Ensure a Claude turn always passes an explicit model and CLI-supported effort."""
        want_model, want_effort = self._configured_defaults(ctx, prefer_ctx=False)
        catalog = self.cached_catalog(ctx) if ctx is not None else {}
        model, effort = resolve_settings(getattr(ctx, "model", ""), getattr(ctx, "effort", ""),
                                         default_model=want_model, default_effort=want_effort,
                                         catalog=catalog, strict=False)
        if effort in GATEWAY_ONLY_EFFORTS and (
            ctx.options.get("claude_provider_handled") or gateways.for_model("claude", getattr(ctx, "model", "")) is not None
        ):
            # Claude CLI --effort rejects none/minimal; the local gateway bridge enforces it on upstream requests.
            return model, ""
        return model, effort

    def normalize_model_settings(self, ctx, model, effort):
        raw_model = model.strip() if isinstance(model, str) else ""
        raw_effort = effort.strip() if isinstance(effort, str) else ""
        omitted = raw_model in ("", "default") or raw_effort in ("", "default")
        want_model, want_effort = self._configured_defaults(ctx, prefer_ctx=False)
        try:
            catalog = self.model_catalog(ctx)
        except (RuntimeError, OSError) as exc:
            if not omitted:
                raise
            cached = self.cached_catalog(ctx)
            LOG.warning("claude live catalog unavailable while resolving defaults (%s); using %s",
                        type(exc).__name__, "cached catalog" if cached else "configured defaults")
            return resolve_settings(raw_model, raw_effort, default_model=want_model, default_effort=want_effort,
                                    catalog=cached, strict=bool(cached and raw_model not in ("", "default")))
        return resolve_settings(raw_model, raw_effort, default_model=want_model, default_effort=want_effort,
                                catalog=catalog, strict=True)

    def retired_gateway(self, ctx):
        """Whether the topic's model is a "<gateway>/<model>" id not on the account's menu (a gateway model removed
        since the topic chose it), whose id would otherwise go to the account's Claude Code. One the account's
        gateway lists under a prefixed id (such as claude/claude-opus-5, e8c34ee) runs; for a declared extension
        provider, an empty model list under its prefix (e.g. local bridge stopped or timed out) is not treated as
        retired so the turn surfaces the provider's own error; when the menu cannot be read, Claude Code says."""
        model = str(ctx.model or "")
        if "/" not in model:
            return False
        provider = provider_of("claude", model)
        try:
            catalog = self.model_catalog(ctx)
        except (RuntimeError, OSError, ValueError):
            return False
        if provider is not None and provider.prefix:
            same_provider = [slug for slug in catalog if slug.startswith(provider.prefix)]
            return bool(same_provider) and model not in catalog
        return model not in catalog

    def run(self, request: RunRequest) -> RunResult:
        request.check_cancelled()
        # Also a job submitted before the provider was removed (core/model_settings.py refuses new ones).
        removed = retired_provider(request.context.model)
        if removed:
            raise ValueError(retired_provider_notice(removed))
        if self.retired_gateway(request.context):
            raise ValueError(missing_gateway("claude", request.context.model)
                             or "本话题的模型所在网关已下线，不能再用它；请点任务卡上的“换配置”选择其他模型")
        return extension_stream(self, request, self.child_env(request.context))

    def compact_session(self, request: RunRequest) -> bool:
        """``/compact`` on ``request.session_id`` and nothing else (the butler's idle compaction), in the turn's
        environment and inside the extensions' ``claude_turn`` hooks (backends/claude/runtime.py compact_only)."""
        from covey.backends.claude.runtime import compact_only
        if device_of(request.context):
            return False  # The session is on a device: its file is not ours to read (compact_before_turn).
        ctx, env = request.context, self.child_env(request.context)
        with _extension_turn(ctx, env, run_id=request.inputs.run_id, request=request) as (ctx, env):
            return compact_only(self, dataclasses.replace(request, context=ctx), env)

    def handoff_summary(self, ctx, session_id, prompt, *, cancel=None, run_id=""):
        """(text, outcome) of a handoff summary on a fork of ``session_id`` (backends/claude/handoff.py), for the
        first run after 🔁 换配置 away from this session (app/launch/switch_handoff.py), inside the extensions'
        ``claude_turn`` hooks as a turn is."""
        from covey.backends.claude.handoff import summarize
        # The same refusals as ``run``: a removed provider's or gateway's model is never asked, not even for a summary.
        removed = retired_provider(ctx.model)
        if removed:
            return "", f"原来的模型来自已下线的供应商「{removed}」，没有发送"
        if self.retired_gateway(ctx):
            return "", "原来的模型所在网关已下线，没有发送"
        env = self.child_env(ctx)
        with _extension_turn(ctx, env, run_id=run_id) as (ctx, env):
            return summarize(self, ctx, session_id, prompt, env, cancel=cancel)

    @contextlib.contextmanager
    def one_shot(self, ctx, env, *, run_id=""):
        """(ctx, env, settings) for one question to a Claude Code started by the Bridge outside a turn (the 辅助模型's
        one-shot, app/butler/track_judge.py): the extensions' ``claude_turn`` hooks around it as around a turn
        (``_extension_turn``; covey-internal's protocol-normalization relay, COVEY_CLAUDE_CLI_NORMALIZE=1, is one: a
        machine that reaches its model only through it would have every background question refused upstream without
        it), and ``settings`` its ``--settings``: no hook of the user's (``disableAllHooks``) and, when a hook gave the
        turn a relay (backends/claude/upstream.py SETTINGS_ENV: its ANTHROPIC_BASE_URL), what points Claude Code at it.
        The hooks' own Claude Code hooks (TURN_HOOKS) are not taken: the question runs none. Whatever the hooks started
        ends when the block does."""
        with _extension_turn(ctx, env, run_id=run_id) as (ctx, env):
            yield ctx, env, {"disableAllHooks": True, **upstream.settings(ctx)}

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
        # How long background commands keep a turn open is a topic's matter: the butler and a read-only lead start none.
        return () if ctx.options.get(COORDINATOR) else self._completion_notes(ctx)

    def _completion_notes(self, ctx: BridgeContext) -> tuple[str, ...]:
        wait, total = ctx.options.get("completion_wait_seconds"), ctx.options.get("completion_total_seconds")
        limits = ([f"每次回复后 {_duration(wait)}"] if wait else []) + (
            [f"第一次回复后 {_duration(total)}"] if total else []) + (
            [f"任务超时（{_duration(ctx.timeout)}）"] if ctx.timeout > 0 else [])
        # A reply that only says "still waiting" would stand as the answer once the work has ended.
        last_reply = ("你的最后一条回复就是用户留下的答案，所以每条回复都要能单独成立；"
                      "答案要用到本轮后台工作的结果时，等它出来再结束这一轮。")
        bg_boundary = ("本机长命令不要用 run_in_background 或 Monitor 挂着这一轮（用 covey bg start）。"
                       if topic_wake.bg_hint_allowed(ctx) else "")
        if not limits:
            return ("回复之后还在跑的后台命令或 Agent 会让这个任务一直开着，直到它们结束，没有时限，在那之前用户看到的都是在做。"
                    + bg_boundary
                    + "只为本轮内会自己结束的事（等待、检查）开后台任务，用不上了就停掉，不要在后台留下服务或 `tail -f`。"
                    + last_reply,)
        return ("回复之后还在跑的后台命令或 Agent 会让这个任务一直开着。"
                f"桥接器最多等到{'或'.join(limits)}；之后停掉 Claude 和这些任务，把你最后一条完整的回复连同一条说明发出去。"
                + bg_boundary
                + "不要开预计会超过这个时间的后台等待，改在回复里说用户什么时候再问。" + last_reply,)

    def startup_lines(self, ctx: BridgeContext) -> list[str]:
        window, between = ctx.options.get("auto_compact_window"), ctx.options.get("compact_between_turns")
        return [
            f"claude_cmd={ctx.backend_cmd} model={ctx.model or '(default)'} "
            f"effort={ctx.effort or '(default)'} skip_permissions={ctx.skip_permissions} "
            f"login_shell={bool(ctx.options.get('login_shell'))} transport=stream-json"
            + (f" auto_compact_window={window}" if window else "")
            + (f" compact_between_turns={between}" if between else "")
        ] + (["--claude-profiles is no longer used (Claude gateway profiles were removed; this machine's own Claude "
              "Code login runs); its value is ignored"] if ctx.options.get("ignored_claude_profiles") else [])

    def on_startup(self, ctx: BridgeContext) -> None:
        return None




@contextlib.contextmanager
def _gateway_turn(ctx, env, request=None):
    """Route a unified ``core/gateways.py`` Claude model through a per-turn loopback relay or Responses bridge."""
    if device_of(ctx):
        yield ctx, env
        return
    gateway = gateways.for_model("claude", ctx.model)
    if gateway is None:
        yield ctx, env
        return
    bare_model = ctx.model[len(gateway.prefix):]
    with gateway_relay(request, gateway, getattr(ctx, "state_dir", None), "claude",
                       model=bare_model, effort=ctx.effort, env=env) as (server, _specs):
        next_env = with_loopback_no_proxy(dict(env))
        next_env.update({
            "ANTHROPIC_BASE_URL": server.base_url,
            "ANTHROPIC_AUTH_TOKEN": PLACEHOLDER_KEY,
            "ANTHROPIC_API_KEY": "",
            GATEWAY_MODELS_ENV: "0",
        })
        next_options = {**dict(ctx.options), "subagent_model": bare_model, "claude_provider_handled": True}
        yield dataclasses.replace(ctx, model=bare_model, options=next_options), next_env


@contextlib.contextmanager
def _extension_turn(ctx, env, *, run_id="", request=None):
    """Unified gateway routing, an enabled plugin's turn relay (backends/claude/turn_relay.py) and optional extension
    hooks around a Claude Code turn (core/extensions.py ``claude_turn``): unified gateway runs outermost so
    ``claude_provider_handled`` lets relay hooks skip wrapping it, then every enabled package's hook nests in enable order. The Claude Code hooks each puts under argv.TURN_HOOKS are
    merged by event in the same order, so no package's replace another's."""
    from covey.backends.claude.turn_relay import plugin_turn

    given = [ctx.options.get(TURN_HOOKS)]
    with contextlib.ExitStack() as stack:
        ctx, env = stack.enter_context(_gateway_turn(ctx, env, request=request))
        # A plugin's turn relay (core/plugin_gateways.py) next: it leaves a gateway's turn alone (claude_provider_handled).
        ctx, env = stack.enter_context(plugin_turn(ctx, env))
        for package, hook in extensions.hooks("claude_turn"):
            if TURN_HOOKS in ctx.options:
                ctx = dataclasses.replace(ctx, options={k: v for k, v in ctx.options.items() if k != TURN_HOOKS})
            ctx, env = stack.enter_context(hook.turn(ctx, env, run_id=run_id))
            try:
                given.append(merge_hooks(ctx.options.get(TURN_HOOKS)))
            except ValueError as error:
                raise extensions.ExtensionError(package, str(error)) from None
        merged = merge_hooks(*given)
        if merged:
            ctx = dataclasses.replace(ctx, options={**ctx.options, TURN_HOOKS: merged})
        yield ctx, env


def extension_stream(backend, request, env):
    """``run_stream`` for the turn, inside unified gateway routing and extensions' ``claude_turn`` hooks."""
    from covey.backends.claude.runtime import run_stream
    with _extension_turn(request.context, env, run_id=request.inputs.run_id, request=request) as (ctx, env):
        return run_stream(backend, dataclasses.replace(request, context=ctx), env)


def _token_count(value: str) -> int:
    try:
        tokens = int(value)
    except ValueError:
        tokens = 0
    if tokens <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive number of tokens, got {value!r}")
    return tokens


def _duration(seconds):
    seconds = int(seconds)
    if seconds % 3600 == 0:
        return f"{seconds // 3600} 小时"
    if seconds % 60 == 0:
        return f"{seconds // 60} 分钟"
    return f"{seconds} 秒"


HARNESS_REGISTRY.register("claude", ClaudeBackend)
