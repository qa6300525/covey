"""DeepSeek Harness (dsh): a model gateway's Anthropic Messages models over dsh's headless profile.

One turn is one ``dsh --profile headless --json`` process. A private patch
overlay declares the Acme route and the chosen model; the personal SK
reaches dsh only through its environment. ``--session-id`` continues the
topic's native session. The headless profile has no question tool, so a task
asks through the checkpoint file like every other Harness.
"""
from __future__ import annotations

import contextlib
import dataclasses
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import time

from covey.core import env as cenv, home, plugin_inject
from covey.backends.gateway import connection
from covey.backends.gateway.catalog import PLACEHOLDER_KEY, gateway_relay, with_loopback_no_proxy
from covey.core import gates, gateways
from covey.core import turn_outcome
from covey.core.failure import said_of
from covey.core.failure_rules import Rules, rule
from covey.core.harness import BackendConfig, BackendRuntime, HARNESS_REGISTRY, HarnessCapabilities, HarnessSpec, LEAD
from covey.core.process import stream_subprocess_lines
from covey.core.process_env import child_process_env
from covey.core.reply_state import ReplyState
from covey.core.result import MAX_REPLY_BYTES
from covey.core.state import ensure_private_dir
from covey.core.steps import AnswerNotes, Steps
from covey.core.text import tool_detail
from covey.core.tool_limits_map import limit as tool_limit
from covey.core.usage import TurnTokens

SESSION_RE = re.compile(r"session-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
# The dsh provider route is the gateway's name; dsh's own routes are deepseek-official and the pi-ai catalog.
NO_GATEWAY = "没有配置给 dsh 用的模型网关（扩展的 GATEWAYS 或 harnesses.json 的 gateways），DeepSeek Harness 不可用"
# Native error codes the model service reports in turn_end (dsh 0.2.2's LLM_FAILURE_CODES, @deepseek-ai/dsh-llm). A
# 401 or 403 is AUTH there, a gateway's spent daily quota too (headless_outcome tells that one by its words).
AUTH_CODES = frozenset({"MISSING_CREDENTIAL", "INVALID_CREDENTIAL", "AUTH", "ACCOUNT_SIGN_IN_REQUIRED",
                        "ACCOUNT_TOKEN_INVALID"})
# QUOTA is dsh's "exhausted account quota or balance" (terminal wording only, isQuotaExceededError): no retry helps.
SPENT_CODES = frozenset({"QUOTA", "ACCOUNT_QUOTA"})
LIMIT_CODES = frozenset({"RATE_LIMIT"})
# A passing server fault: a 5xx, a timeout, a dropped stream or connection (dsh offers each to its retry policy).
# CONTENT_REFUSED (a safety refusal), UNKNOWN_MODEL, INVALID_REQUEST and the rest are none: never retried.
FAULT_CODES = frozenset({"SERVER", "TIMEOUT", "TRANSPORT", "STREAM_CLOSED"})
# dsh's native code of a failed turn (turn_end.error.code) in Covey's failure codes (core/failure_rules.py), the first row
# that matches: a spent balance, a login, a limit, a passing server fault. A login code whose words are a gateway's spent
# daily quota is that quota (``headless_outcome``, as Codex's 403: backends/codex/turn.py).
CODES = Rules((rule("quota_exhausted", typed=SPENT_CODES), rule("authentication_error", typed=AUTH_CODES),
               rule("rate_limited", typed=LIMIT_CODES), rule("server_fault", typed=FAULT_CODES)))
# A stderr line that names an error. dsh is a Node program: an uncaught one (a DSH_HOME it cannot create, say) prints
# "Error: ENOENT: …" between the source excerpt and the stack, and ends with Node's version line, so its last line says
# nothing of why.
ERROR_LINE = re.compile(r"\s*\w*error\b", re.I)


def native_home():
    return Path(os.environ.get("DSH_HOME") or Path.home() / ".dsh").expanduser()


DSH_SPEC = HarnessSpec(
    name="dsh", title="DeepSeek Harness", prompt_agent_name="DeepSeek Harness (dsh)",
    idempotency_prefix="dsh-lark", env_prefix="LARK_DSH_BRIDGE", state_dir_name="dsh-lark-bridge",
    session_filename="dsh_session_id", session_pattern=SESSION_RE,
    default_profile=cenv.get("COVEY_PROFILE", "").strip() or None)  # The Codex Harness's profile.


class DshSessionStore:
    def sessions_dir(self, workdir):
        return native_home() / "sessions"

    def transcript(self, workdir, session_id):
        # sessions/<encoded cwd>/<session id>/
        return next(iter(sorted(self.sessions_dir(workdir).glob(f"*/{session_id}"))), None)


# The Bridge's tool calls wait up to 120 seconds for the Bridge's answer (core/butler_requests.py): an MCP call outlives it.
MCP_CALL_TIMEOUT_MS = 150_000
MCP_PLUGIN = "@deepseek-ai/dsh-mcp-client"
# A project lead's turn (core/harness.py LEAD): dsh's own read-only permission preset, and no approval to ask for (a
# headless run has nobody to ask). Reads, searches and the Bridge's MCP tools stay; writes and commands that write are refused.
LEAD_ARGS = ("--permission-mode", "read-only", "--approval-policy", "never")


def lead_turn(ctx):
    return tool_limit(ctx) == LEAD


def mcp_rows(mcp_config, plugin_meta=None):
    """One ``@deepseek-ai/dsh-mcp-client`` row (for a patch ``insert``) per server of ``options["mcp_config"]`` (core
    Bridge tools first, then allowed plugin stdio MCPs); tools are named ``mcp__<server>__<tool>`` as on Claude Code."""
    rows = []
    servers = (mcp_config or {}).get("mcpServers") if isinstance(mcp_config, dict) else None
    meta = plugin_meta if isinstance(plugin_meta, dict) else {}
    ordered = plugin_inject.ordered_mcp_servers(servers, meta) if isinstance(servers, dict) else {}
    for name, server in ordered.items():
        if not isinstance(server, dict) or not server.get("command"):
            continue
        info = meta.get(name) if isinstance(meta.get(name), dict) else None
        timeout_ms = int(info.get("timeout_seconds") or 0) * 1000 if info else 0
        config = {"serverName": name, "transport": "stdio", "command": server["command"],
                  "args": list(server.get("args") or []), "toolCallTimeoutMs": timeout_ms or MCP_CALL_TIMEOUT_MS}
        if server.get("env"):
            config["env"] = dict(server["env"])
        rows.append({"id": "mcp-" + name, "name": MCP_PLUGIN, "config": config})
    return rows


# dsh's system-prompt config is replaced whole by a patch, so its headless persona line goes back in with the rules
# (dsh 0.2.2-rc.5, measured 11-28: a suffix alone dropped it). ``{{name}}`` is a prompt variable there and an unknown one
# fails the turn before any request, so the rules' own braces are broken apart (``persona_suffix``).
PERSONA_PREFIX = "You are a coding agent powered by the {{model}} model."


def persona_suffix(text) -> str:
    """``text`` (the bridge rules) as dsh's personaSuffix: no ``{{`` left in it."""
    return str(text or "").replace("{{", "{ {").replace("}}", "} }")


def route_patch(gateway, catalog, model, effort, mcp_config=None, instructions="", plugin_meta=None,
                *, base_url="", api_key_env="", headers=None):
    """The patch overlay: the gateway's route with every dsh model, the task's model as the default, the Bridge's
    tools when the turn has them, and the bridge rules (``instructions``) at the end of the system prompt, put in again
    at every turn (app/memory/rules_sent.py)."""
    models = []
    for name, row in catalog.items():
        levels = [r["effort"] for r in row["supported_reasoning_levels"]]
        entry = {"id": name, "name": row["display_name"], "reasoningEfforts": {e: e for e in levels} if levels else False}
        if levels:
            # The gateway reads the level from output_config.effort, sent with adaptive thinking.
            entry["compat"] = {"forceAdaptiveThinking": True}
        models.append(entry)
    target_url = base_url or (gateway.url_for(connection.MESSAGES) if hasattr(gateway, "url_for") else gateway.url())
    key_env = api_key_env or gateway.key_env or "COVEY_GATEWAY_RELAY_KEY"
    hdrs = gateway.header_dict() if headers is None else headers
    return [
        {"id": "llm-pi-ai", "config": {"providers": {gateway.name: {
            "displayName": gateway.display, "api": connection.MESSAGES, "baseURL": target_url,
            "apiKeyEnv": key_env, "headers": hdrs, "models": models,
            # A 429 usually means the upstream is busy: retry it for minutes, not seconds.
            "retryPolicy": connection.RETRY_POLICY}}}},
        {"id": "agent-default-model", "config": {"provider": gateway.name, "model": model,
                                                 **({"reasoningEffort": effort} if effort else {})}},
        {"id": "session-title-llm", "disabled": True},  # No extra model request for a title nobody shows.
        *([{"insert": rows}] if (rows := mcp_rows(mcp_config, plugin_meta=plugin_meta)) else []),  # A new row is an insert; a bare id is "not found".
        *([{"id": "system-prompt", "config": {"personaPrefix": PERSONA_PREFIX,
                                               "personaSuffix": persona_suffix(instructions)}}] if instructions else []),
    ]


DETAIL_KEYS = ("command", "path", "file_path", "pattern", "query", "url")  # A step's detail, the first it has.


class DshEventAdapter:
    """``--json`` rows to public Harness events. Reasoning (``thinking``) is never published."""
    def __init__(self, emit):
        self.emit = emit
        self.steps = Steps(emit)
        self.notes = AnswerNotes(emit)
        self.texts = 0
        self.tokens = TurnTokens()
        # Generation time per step: from step_start to the step's first committed row.
        # dsh commits thinking, text and tool calls together when the model finishes;
        # tools run after that, before step_end, so their time is excluded.
        self.step_started = self.step_generated = None

    @property
    def tools(self):
        return self.steps.steps

    def accept(self, row, now):
        kind = row.get("type")
        if kind in {"thinking", "text", "tool_call"} and self.step_started is not None and self.step_generated is None:
            self.step_generated = now
        if kind == "status" and row.get("phase") == "step_start":
            self.step_started, self.step_generated = now, None
        elif kind == "tool_call" and isinstance(row.get("callId"), str) and row["callId"]:
            self.notes.to_notes(now)
            self.steps.start(row["callId"], str(row.get("tool") or "tool").lower(),
                             tool_detail(row.get("input"), DETAIL_KEYS)[:500], now)
        elif kind == "tool_result" and row.get("callId") in self.steps:
            self.steps.finish(row["callId"], row.get("status") == "completed", now)
        elif kind == "text" and isinstance(row.get("text"), str) and row["text"].strip():
            self.texts += 1
            self.notes.text("text-" + str(self.texts), row["text"])
        elif kind == "status" and row.get("phase") == "step_end" and isinstance(row.get("usage"), dict):
            usage = row["usage"]
            counts = {name: usage.get(field) for name, field in (("output", "outputTokens"), ("input", "inputTokens"),
                      ("read", "cacheReadTokens"), ("write", "cacheWriteTokens"))}
            seconds = None if self.step_started is None else max(0.0, (self.step_generated or now) - self.step_started)
            if not self.tokens.add(*counts.values(), seconds=seconds):  # No rate check, no context (as before).
                return
            self.step_started = self.step_generated = None
            # inputTokens is the uncached part; cache reads and writes are reported beside it. The step's request is the
            # context the next one starts from (as Claude's and Antigravity's ``context_tokens``: its input with the cache
            # and its output). No ``context_window``: the gateway's model directory has none (docs/harnesses.md).
            size = sum(value for value in counts.values() if type(value) is int and value > 0)
            self.emit("token_usage", self.tokens.payload(**({"context_tokens": size} if size > 0 else {})))


class DshBackend(BackendRuntime):
    def add_cli_args(self, parser):
        parser.add_argument("--dsh-cmd", default="dsh")
        parser.add_argument("--dsh-timeout", type=int, default=0)
        parser.add_argument("--model", default="ali-deepseek-v4.1-flash")
        parser.add_argument("--reasoning-effort", default="high")

    def build_config(self, args):
        return BackendConfig(args.model, args.reasoning_effort, args.dsh_timeout, shlex.split(args.dsh_cmd), True,
                             {"harness_id": "dsh"})

    def capabilities(self, ctx):
        # What headless_outcome tells apart. No native_fork: ``--session-id`` only goes on with a session (so no
        # 交接摘要 either, app/launch/switch_handoff.py).
        # The bridge rules in the patch's system-prompt personaSuffix, put in again at every turn (``route_patch``).
        return HarnessCapabilities(bridge_tools=True, retry=frozenset({gates.RATE_LIMITED, gates.SERVER_FAULT}),
                                   system_rules=gates.TURN)

    @staticmethod
    def gateway():
        found = gateways.dsh_gateway()
        if found is None:
            raise ValueError(NO_GATEWAY)
        return found

    def model_catalog(self, ctx):
        found = gateways.dsh_gateway()
        return connection.catalog_for_harness(found, ctx.state_dir, "dsh", refresh=False) if found else {}

    def refresh_model_catalog(self, ctx):
        found = self.gateway()
        catalog = connection.catalog_for_harness(found, ctx.state_dir, "dsh", refresh=True)
        if not catalog:
            raise ValueError(f"{found.display} 当前没有 dsh 可用的模型")
        return catalog

    # normalize_model_settings calls connection.check_model (up to 20s HTTP fetch on cache miss); keep non-empty model
    # validation on the worker path (run() calls check_model) so message submission never blocks.
    normalize_non_empty_on_submit = False

    def normalize_model_settings(self, ctx, model, effort):
        found = self.gateway()
        if not model:
            raise ValueError(f"dsh 必须选择 {found.display} 模型")
        proto, _bridged = found.wire_for("dsh")
        connection.check_model(found, ctx.state_dir, proto, model, effort)
        return model, effort

    def environment(self, ctx, relay_key_env="", relay_key_value=""):
        base = {**child_process_env(ctx.workdir), **home.env(ctx)}
        if relay_key_env:
            env = with_loopback_no_proxy({**base, relay_key_env: relay_key_value})
        else:
            env = connection.child_env(self.gateway(), base)
        # Full access matches Codex's default; dsh's headless approvals have nobody to ask. A lead's turn is read-only.
        env.update(DSH_HOME=str(native_home()), DSH_PERMISSION_MODE="read-only" if lead_turn(ctx) else "danger-full-access",
                   DSH_TELEMETRY_MODE="DISABLED")
        return env

    def run(self, request):
        request.check_cancelled()
        ctx, session_id = request.context, request.session_id
        found = self.gateway()
        proto, needs_bridge = found.wire_for("dsh")
        catalog = connection.check_model(found, ctx.state_dir, proto, ctx.model, ctx.effort)
        use_relay = needs_bridge or found.auth_mode == "relay_lazy" or found.normalize_anthropic
        tmp = ctx.state_dir / "tmp"
        ensure_private_dir(tmp)
        patch = ""
        try:
            with contextlib.ExitStack() as stack:
                if use_relay:
                    base_env = {**child_process_env(ctx.workdir), **home.env(ctx)}
                    server, _specs = stack.enter_context(
                        gateway_relay(request, found, ctx.state_dir, "dsh", model=ctx.model, effort=ctx.effort, env=base_env)
                    )
                    key_env = found.key_env or "COVEY_GATEWAY_RELAY_KEY"
                    env = self.environment(ctx, relay_key_env=key_env, relay_key_value=PLACEHOLDER_KEY)
                    patch_rows = route_patch(
                        found, catalog, ctx.model, ctx.effort,
                        plugin_inject.effective_mcp_config(ctx),
                        request.instructions,
                        plugin_meta=ctx.options.get(plugin_inject.MCP_META_OPTION),
                        base_url=server.base_url,
                        api_key_env=key_env,
                        headers={},
                    )
                else:
                    env = self.environment(ctx)
                    patch_rows = route_patch(
                        found, catalog, ctx.model, ctx.effort,
                        plugin_inject.effective_mcp_config(ctx),
                        request.instructions,
                        plugin_meta=ctx.options.get(plugin_inject.MCP_META_OPTION),
                    )
                fd, patch = tempfile.mkstemp(prefix="dsh-patch-", suffix=".yml", dir=str(tmp))
                with os.fdopen(fd, "w") as handle:  # JSON is YAML; mkstemp already made it owner-only.
                    json.dump(patch_rows, handle)
                argv = [*ctx.backend_cmd, "--profile", "headless", "--patch", patch, "--json",
                        *(LEAD_ARGS if lead_turn(ctx) else ()),
                        *(["--session-id", session_id] if session_id else []), "-"]
                options = {**ctx.options, "harness_id": "dsh", "harness_label": "dsh",
                           "error_texts": {**ctx.options.get("error_texts", {}), "rate_limited": connection.busy_text(found)}}
                return run_headless(dataclasses.replace(request, context=dataclasses.replace(ctx, options=options)), argv, env)
        finally:
            if patch:
                try:
                    os.unlink(patch)
                except OSError:
                    pass

    def prompt_runtime_note(self, ctx):
        if lead_turn(ctx):
            return ("dsh 权限模式：read-only：写文件和会改东西的命令都会被拒（这台机器没有可用的沙箱时 bash 整个不能用），"
                    "读文件、搜索和 Bridge 工具照常")
        return "dsh 权限模式：danger-full-access"

    def startup_lines(self, ctx):
        return [f"dsh_cmd={ctx.backend_cmd} model={ctx.model} reasoning_effort={ctx.effort} home={native_home()}"]

    def on_startup(self, ctx):
        ensure_private_dir(ctx.state_dir / "tmp")


class HeadlessRows:
    """What one headless run printed, fed line by line by the shared reader."""

    def __init__(self, request, adapter, expected_session):
        self.request, self.adapter, self.expected_session = request, adapter, expected_session
        self.session_observer = request.observers.session
        self.sid, self.final, self.reason = None, None, None
        self.started = self.invalid = self.driver_error = False
        self.said = ""  # dsh's own message of a failure: a runner error row's, else its turn_end error's.
        self.process = None

    def observe(self, p):
        self.process = p
        try:
            self.request.observers.process(p)
        except Exception:
            pass

    def on_line(self, line):
        # Never raise here: the shared reader still owns draining and reaping the process.
        try:
            row = json.loads(line)
        except ValueError:
            self.invalid = True
            return
        if not isinstance(row, dict):
            self.invalid = True
            return
        kind = row.get("type")
        if kind == "error":
            self.driver_error = True  # A runner failure outside a turn; may precede the session row.
            self.said = str(row.get("message") or "")
            return
        if kind == "session":
            value = row.get("sessionId")
            if (self.sid is not None or not isinstance(value, str) or not SESSION_RE.fullmatch(value)
                    or (self.expected_session is not None and value != self.expected_session)):
                self.invalid = True
                return
            self.sid = value
            if self.session_observer:
                try:
                    self.session_observer(self.sid)
                except Exception:
                    pass
            return
        if self.sid is None or self.final is not None:
            self.invalid = True
            return
        if kind == "status" and row.get("phase") == "turn_start":
            self.started = True
        elif kind == "status" and row.get("phase") == "turn_end":
            self.reason = row.get("reason") if isinstance(row.get("reason"), dict) else {}
            error = self.reason.get("error")
            if isinstance(error, dict) and error.get("message") and not self.said:
                self.said = str(error["message"])
        elif kind == "final":
            self.final = row.get("text") if isinstance(row.get("text"), str) else ""
        try:
            self.adapter.accept(row, time.time())
        except Exception:
            pass  # Observability never decides the outcome.


def headless_outcome(rows, rc, cancel_event):
    """(status, code) of a run whose output the reader has drained; ("completed", "") when
    ``rows.final`` is the reply. ``rate_limited`` and ``server_fault`` are what app/turns/auto_retry.py retries."""
    error = (rows.reason or {}).get("error")
    native = error.get("code") if isinstance(error, dict) else None
    if rows.invalid:
        return "failed", "protocol_error"
    code = CODES.first("", native)
    if code == "authentication_error" and gateways.quota_text(str(error.get("message") or "")):
        code = "quota_exhausted"
    if code in ("rate_limited", "server_fault") and cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"  # The stop's own end (a cut stream, a closed connection): no fault.
    if code:
        return "failed", code
    if type(rc) is not int or rc != 0 or rows.driver_error:
        return "failed", "process_exit" if rows.reason is None else "root_failed"
    if not (rows.sid and rows.started and rows.reason is not None and rows.final is not None):
        return "failed", "root_incomplete"
    if rows.reason.get("kind") != "completed":
        return "failed", "root_failed"
    if cancel_event is not None and cancel_event.is_set():
        return "cancelled", "cancelled"
    if not rows.final.strip() or len(rows.final.encode("utf-8")) > MAX_REPLY_BYTES:
        return "failed", "output_missing"
    return "completed", ""


def said_words(rows, stderr, rc) -> str:
    """What dsh said of a failed turn (RunResult.backend_said, shown in the failure card's 技术详情 after
    core/failure.py said_of): its own error message, else the last stderr line that names an error (``ERROR_LINE``),
    else its last line of stderr, else its exit code."""
    said = rows.said
    if not said:
        lines = [line.strip() for line in str(stderr or "").splitlines() if line.strip()]
        said = next((line for line in reversed(lines) if ERROR_LINE.match(line)), lines[-1] if lines else "")
    if not said and type(rc) is int and rc:
        said = f"dsh 退出码 {rc}"
    return said_of(said)


def run_headless(request, argv, env):
    ctx, prompt, expected_session = request.context, request.prompt, request.session_id
    state = ReplyState({"harness_label": DSH_SPEC.title, **ctx.options}, request.inputs.run_id, request.publish)
    adapter = DshEventAdapter(lambda kind, data: request.emit(kind, data, None))
    rows = HeadlessRows(request, adapter, expected_session)
    cancel_event = request.inputs.cancel_event
    rc, stderr = None, ""
    status, code, text = "failed", "root_incomplete", ""
    try:
        state.invalidate()
        rc, stderr = stream_subprocess_lines(argv, stdin_text=prompt, timeout=ctx.timeout, on_line=rows.on_line, env=env,
                                        cwd=str(ctx.workdir), cancel_event=cancel_event, process_observer=rows.observe)
        outcome = headless_outcome(rows, rc, cancel_event)
        if outcome[0] == "completed":
            text = rows.final.strip()
            state.preserve(rows.sid, ("dsh-headless", rows.sid, state.run_id), ("final:" + state.run_id,), text)
        status, code = outcome
    except Exception as exc:  # A stop or the time limit (raised as before when there is no verified reply), the process failing.
        status, code = turn_outcome.ended(exc, state, status, rc=rc, label="dsh headless", timeout=ctx.timeout)
    finally:
        # Only an exceptional exit leaves the process unreaped; signal its private group.
        process = rows.process
        forced_cleanup = turn_outcome.reap(process)
    result = state.finish(text, rows.sid or expected_session, status, code,
                          identity=bool(rows.sid and rows.started and not rows.invalid),
                          cleanup=turn_outcome.cleaned_up(process, rc, forced_cleanup),
                          cancel_event=cancel_event, emit=request.emit)
    # Without these words a dsh that died at start-up (a missing DSH_HOME) showed only 工作进程异常退出 on its card.
    return turn_outcome.with_said(result, said_words(rows, stderr, rc) if status == "failed" else "")


HARNESS_REGISTRY.register("dsh", DshBackend)
