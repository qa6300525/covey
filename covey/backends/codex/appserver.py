"""One Codex turn per task over its App Server (run_appserver): open or resume the thread, start the turn, read
it to its end (backends/codex/turn.py) and close the server (backends/codex/rpc.py), with bidirectional input and
typed events.

Only the owning task controls this process. A failed transport is never replayed
automatically: the caller's checkpoint-aware retry owns that decision.
"""

from __future__ import annotations

import dataclasses
import logging
import os
import subprocess
import sys
import time

from covey.backends.codex.events import CodexEventAdapter
from covey.backends.codex.rpc import AppServer, RpcError, failed
from covey.backends.codex.turn import (
    STREAM_CUT_MAX_RETRIES,
    STREAM_CUT_RESUMED,
    STREAM_CUT_RETRY_DELAY,
    can_continue_stream_cut,
    classify_transport_failure,
    close_turn,
    is_resume_conflict,
    logged_words,
    paused_question_end,
    read_turn,
    said_words,
)
from covey.backends.codex.usage import CodexTurnUsage
from covey.backends.codex import consult, remote_exec
from covey.core import env as cenv
from covey.core.failure import said_of
from covey.core.file_lock import LOCK_ROOT_ENV, runtime_locks_enabled
from covey.core.harness import CONSULT, LEAD, LOOK, PROXY, READ, TOOL_LIMIT, JobCancelled, RunResult, split_turn
from covey.core.paths import entry_script
from covey.core.process import device_of
from covey.core.protocol import deliver_event, retry_note

OPEN_DELAYS = (1.5, 3.0)
from covey.core.reply_state import ReplyState
from covey.core.result import is_identifier
from covey.core.usage import ActiveGenerationClock


def dispatch_structured_event(callback, kind, data, rpc):
    # Input/approval handling must retain its failure semantics. Observability
    # failures, however, must never interrupt a backend turn or skip cleanup.
    return deliver_event(callback, kind, data, rpc, logging.getLogger(__name__))


class CodexReplyState(ReplyState):
    error = RpcError  # A failed save is an RpcError, as the app server's callers catch it.


# After the bridge rules: questions and sub-agents on the Codex protocol.
CODEX_INSTRUCTIONS = (
    "你通过飞书话题与用户交互。必须得到回答才能继续的问题，按检查点约定写 requires_user=true、question 和可选的 questions；"
    "桥接器会先交付完整回复，再创建问题卡片并在回答后续接。可以边做边问的非阻塞问题调用 request_user_input"
    "（不要使用 request_user_input_async），以便飞书展示。不要把未回答视为同意。提问正文支持长文本；避免在普通最终答案中假装等待工具回答。"
    "子 agent 仅执行明确的子任务；最终由主任务汇总结果。结束主任务前必须等待所有子 agent 达到最终状态并收集结果，不能把仍在运行的子 agent 留到下一轮。"
)

# A thread with the rules as its developer instructions gets the turn's context in this file of its topic, the owner's
# words alone as the message (core/harness.py split_turn).
CONTEXT_FILE = "codex-turn.md"


# A Bridge tool's call may take as long as core/butler_requests.py waits for its answer (120 seconds): Codex gives
# it longer, so the server's own answer (done, or "not answered yet: check before doing it again") comes first.
BRIDGE_TOOL_SECONDS = 150.0


# The turns held to reading (core/harness.py TOOL_LIMIT): the read-only sandbox for the thread and the turn.
READ_ONLY = (READ, LOOK, CONSULT, LEAD)


def bridge_servers(ctx, *, force_approve: bool = False):
    """The thread config entries of ``options["mcp_config"]`` (the butler's Bridge tools, core/butler.py mcp_config):
    each server of it as a stdio MCP server of this thread, beside the workspace reader. Empty for every other turn, and
    for a CONSULT one whatever its options say (a 协作 ask never gets the Bridge's tools). In the read-only sandbox (a
    project lead's turn, LEAD, or a remote-execution turn) their tools are approved: there Codex asks before an MCP tool
    runs, and with the approval policy ``never`` it refuses every one ("MCP tool call requires approval", codex-cli
    0.171.0); its commands stay held."""
    if ctx.options.get(TOOL_LIMIT) == CONSULT:
        return {}
    approve = force_approve or ctx.options.get(TOOL_LIMIT) in READ_ONLY
    config = {}
    for name, server in ((ctx.options.get("mcp_config") or {}).get("mcpServers") or {}).items():
        prefix = f"mcp_servers.{name}."
        config.update({prefix + "command": server["command"], prefix + "args": list(server.get("args") or ()),
                       prefix + "env": dict(server.get("env") or {}), prefix + "enabled": True,
                       prefix + "tool_timeout_sec": BRIDGE_TOOL_SECONDS,
                       **({prefix + "default_tools_approval_mode": "approve"} if approve else {})})
    return config
def sandbox_mode(ctx) -> str:
    """The turn's sandbox: read-only for a turn held to READ, LOOK, CONSULT or LEAD (core/harness.py TOOL_LIMIT) or a
    remote-execution turn, else the Harness's --sandbox (danger-full-access unless it says otherwise). A 代答 turn keeps
    it: in a sandbox lark-cli could not read the chats (no network, its login not refreshed)."""
    if ctx.options.get(TOOL_LIMIT) in READ_ONLY or remote_exec.remote_target(ctx) is not None:
        return "read-only"
    return str(ctx.options.get("sandbox") or "danger-full-access")


def lock_roots() -> list:
    """COVEY_LOCK_ROOT when it is set (docs/runtime-locks.md): commands in the turn take their locks there, as the
    services do, so the sandbox lets them open them. [] without (the locks are beside the files, in roots it has)."""
    root = cenv.get(LOCK_ROOT_ENV) if runtime_locks_enabled() else ""
    return [root] if root and os.path.isdir(root) else []  # The services made it: a sandbox root must be there.


def thread_params(ctx, session_id, instructions="", process=None, remote_files=None):
    """The thread/start, thread/resume or thread/fork parameters of this turn, and the session it
    forks (None unless a new topic forks one). Codex keeps the developer instructions a thread
    started with; they are sent on every turn all the same. On a device (``ctx.device``) the paths are the
    device's: its working directory, its task directory as the writable root and its copy of the workspace
    reader (``process``, the app server's ``DeviceProcess``, pushes and names it). On a remote-execution target
    (``remote_files``) the thread runs in ``read-only`` sandbox without ``bridge_workspace``, mounting only
    ``win_exec`` and ``bridge_turn_files`` (plus optional Bridge tools)."""
    if remote_files is not None:
        dev_instructions = "\n\n".join(filter(None, (
            instructions,
            CODEX_INSTRUCTIONS,
            remote_exec.remote_developer_instructions(
                remote_files.target,
                read_only=remote_files.read_only,
                checkpoint_path=remote_files.checkpoint_path,
            ),
        )))
        params = {
            **({"model": ctx.model} if ctx.model else {}),
            "cwd": str(ctx.workdir),
            "approvalPolicy": "never",
            "sandbox": "read-only",
            "config": {
                **ctx.options.get("thread_config", {}),
                **({"model_reasoning_effort": ctx.effort} if ctx.effort else {}),
                **remote_files.mcp_config_entries(),
                **bridge_servers(ctx, force_approve=True),
            },
            "developerInstructions": dev_instructions,
        }
        if ctx.options.get("model_provider"):
            params["modelProvider"] = ctx.options["model_provider"]
        fork = None if session_id else ctx.options.get("fork_session")
        if session_id or fork:
            params["threadId"] = session_id or fork
        return params, fork
    target, config_error = remote_exec.remote_resolution(ctx)
    if config_error:
        raise remote_exec.RemoteConfigError(config_error)
    if target is not None:
        raise remote_exec.RemoteConfigError("远端执行配置未注入，拒绝以本机模式构造 Codex 会话参数。")
    if device_of(ctx):
        cwd = ctx.remote_workdir
        writable = [str(process.task_dir)]
        mirror = (ctx.options.get("device_spawn") or {}).get("checkpoint") or {}
        if mirror.get("path"):  # The job's checkpoint is outside the task directory (core/devices.py checkpoint_mirror).
            writable.append(str(mirror["path"]).rpartition("/")[0])
        # The task directory's own incoming/, and where the turn's attachments were put on the device (app/device_files.py).
        roots = [str(process.task_dir) + "/incoming", *filter(None, [ctx.options.get("device_incoming")])]
        command, args = process.workspace_reader(cwd, extra_roots=roots)
    else:
        cwd = str(ctx.workdir)
        writable = [str(ctx.state_dir / "checkpoints")]
        if sandbox_mode(ctx) == "workspace-write":
            writable += lock_roots()
        command = sys.executable
        # Attachments of this topic are downloaded outside the workspace, and so is
        # the transcript a model switch hands over (app/switch_handoff.py).
        args = ["-B", str(entry_script("covey_workspace_reader.py")), "--root", str(ctx.workdir),
                "--extra-root", str(ctx.history_path.parent / "incoming_media"),
                "--extra-root", str(ctx.history_path.parent / "handoff")]
    params = {
        **({"model": ctx.model} if ctx.model else {}),
        "cwd": cwd,
        "approvalPolicy": "never",
        "sandbox": sandbox_mode(ctx),
        "config": {
            **ctx.options.get("thread_config", {}),
            **({"model_reasoning_effort": ctx.effort} if ctx.effort else {}),
            "sandbox_workspace_write.writable_roots": writable,
            "mcp_servers.bridge_workspace.command": command,
            "mcp_servers.bridge_workspace.args": args,
            "mcp_servers.bridge_workspace.enabled": True,
            **({} if device_of(ctx) else bridge_servers(ctx)),
        },
        "developerInstructions": "\n\n".join(filter(None, (instructions, CODEX_INSTRUCTIONS))),
    }
    if ctx.options.get("model_provider"):
        params["modelProvider"] = ctx.options["model_provider"]
    fork = None if session_id else ctx.options.get("fork_session")
    if session_id or fork:
        params["threadId"] = session_id or fork
    return params, fork


QUESTION_FLAG = "features.default_mode_request_user_input=true"
PROXY_FLAGS = (QUESTION_FLAG, "features.memories=false", "memories.generate_memories=false", "memories.use_memories=false")


def server_flags(ctx, *, remote: bool = False) -> list:
    """The app server's -c switches after its thread limit: the non-blocking question on, as before; a remote-execution
    turn's (``remote=True``, ``remote_exec.remote_server_flags``): all local tools, browser, hooks, plugins, memories
    and apps off without re-reading disk config; a CONSULT turn's (backends/codex/consult.py FLAGS) instead: apps,
    plugins, memories, hooks and the question off; a READ, LOOK or LEAD turn's: apps, plugins, memories
    and hooks off, the question on except for LEAD (project_ask); a 代答 turn's or a gateway model's turn's (``PROXY_FLAGS``,
    ``options["model_provider"]``): the question on and Codex's memories neither read into the turn nor made by this
    server (T1167)."""
    if remote:
        return remote_exec.remote_server_flags(ctx)
    limit = ctx.options.get(TOOL_LIMIT)
    flags = (consult.FLAGS if limit == CONSULT else consult.LEAD_FLAGS if limit == LEAD
             else consult.READING_FLAGS if limit in (READ, LOOK)
             else PROXY_FLAGS if limit == PROXY or ctx.options.get("model_provider") else (QUESTION_FLAG,))
    return [part for flag in flags for part in ("-c", flag)]


def image_paths(ctx, attachments):
    """The paths the model's ``localImage`` inputs name: the files as the Harness sees them. On a device that is the copy
    put there (``device_path``, app/device_files.py); an image that was not put there is left out, never named by the hub's
    path."""
    if device_of(ctx):
        return [item["device_path"] for item in attachments if item.get("device_path")]
    return [item["path"] for item in attachments]


def start_turn(rpc, request, ctx, prompt, session_id, *, remote: bool = False, include_images: bool = True):
    """Start the turn on the thread and check that both identities are the ones asked for."""
    read_only_policy = remote or ctx.options.get(TOOL_LIMIT) in READ_ONLY
    images = [{"type": "localImage", "path": path} for path in image_paths(ctx, request.inputs.attachments)] if include_images else []
    reply = rpc.request(
        "turn/start",
        {
            "threadId": rpc.thread_id,
            "input": [{"type": "text", "text": prompt}] + images,
            **({"model": ctx.model} if ctx.model else {}),
            **({"effort": ctx.effort} if ctx.effort else {}),
            # A read-only or remote-execution turn locks sandboxPolicy=readOnly on every turn, whatever the thread resumed with.
            **({"sandboxPolicy": {"type": "readOnly"}} if read_only_policy else {}),
        },
        timeout=60,
    )
    rpc.turn_id = reply["turn"]["id"]
    if (not is_identifier(rpc.thread_id) or not is_identifier(rpc.turn_id)
            or (session_id is not None and rpc.thread_id != session_id)):
        raise failed("identity_mismatch")


def _rpc_diag_lines(rpc, exc=None) -> list[str]:
    lines: list[str] = []
    rpc_msg = str(getattr(exc, "rpc_message", "") or "").strip() if exc is not None else ""
    if rpc_msg:
        lines.append(rpc_msg)
    if rpc is not None:
        for line in list(getattr(rpc, "error_lines", ()) or ()) + list(getattr(rpc, "stderr_tail", ()) or ()):
            if isinstance(line, str) and line.strip() and line not in lines:
                lines.append(line)
    return lines


def open_thread(rpc, request, state, observe, instructions, remote_files=None):
    """Initialize the app server and start, resume or fork the thread; check its identity."""
    ctx, session_id = request.context, request.session_id
    rpc.reply_state = state
    rpc.paused_question_proof = None
    rpc._question_request_id = None
    rpc._paused_question = None
    if callable(observe):
        observe(rpc.process)
    rpc.request("initialize", {"clientInfo": {"name": "feishu_bridge", "version": "1.0"},
                "capabilities": {"experimentalApi": True}})
    rpc.send({"method": "initialized"})
    params, fork = thread_params(ctx, session_id, instructions, rpc.process, remote_files=remote_files)
    reply = rpc.request("thread/resume" if session_id else "thread/fork" if fork else "thread/start", params, timeout=60)
    rpc.thread_id = reply["thread"]["id"]
    if (not is_identifier(rpc.thread_id) or (session_id is not None and rpc.thread_id != session_id)
            or (fork and rpc.thread_id == fork)):
        raise failed("identity_mismatch")
    request.observers.session(rpc.thread_id)
    state.invalidate()


def run_appserver(request, env, *, remote_files=None):
    ctx, session_id = request.context, request.session_id
    if remote_files is None:
        target, config_error = remote_exec.remote_resolution(ctx)
        if config_error:
            raise remote_exec.RemoteConfigError(config_error)
        if target is not None:
            raise remote_exec.RemoteConfigError("远端执行配置未注入，拒绝以本机模式启动 Codex。")
    instructions, prompt = split_turn(request, CONTEXT_FILE)
    state = CodexReplyState(ctx.options, request.inputs.run_id, request.publish)
    rpc = None
    observe, control, callback = request.observers.process, request.observers.control, request.observers.event
    def event(kind, data, owner):
        return dispatch_structured_event(callback, kind, data, owner)
    adapter = None
    started = time.monotonic()
    turn_usage = CodexTurnUsage()
    generation_clock = None
    status, code, text = "failed", "transport_error", ""
    identity = cleanup = protection = False
    turn_sent = False
    native_question = False
    paused_turn_id = ""
    legacy_exception = None
    failure_logged = False
    resume_conflict = False
    last_rpc_error = None
    try:
        # Bound before anything can fail, so that finally closes the server.
        # Pre-prompt thread initialization is side-effect-free: retry transient cold-start connection hiccups in-turn.
        argv = [
            *ctx.backend_cmd,
            "app-server",
            "--stdio",
            "-c",
            "agents.max_threads=4",
            *server_flags(ctx, remote=remote_files is not None),
        ]
        open_attempts = 0
        while True:
            rpc = AppServer(argv, ctx.workdir, env, **({"ctx": ctx} if device_of(ctx) else {}))
            rpc.no_questions = ctx.options.get(TOOL_LIMIT) == CONSULT  # A 协作 ask asks nobody (backends/codex/turn.py).
            try:
                open_thread(rpc, request, state, observe, instructions, remote_files=remote_files)
                break
            except RpcError as exc:
                last_rpc_error = exc
                diag_lines = _rpc_diag_lines(rpc, exc)
                if session_id and is_resume_conflict("\n".join(diag_lines)):
                    resume_conflict = True
                    raise
                if (exc.code == "identity_mismatch" or type(rpc) is not AppServer
                        or open_attempts >= len(OPEN_DELAYS) or request.inputs.cancel_event.is_set()):
                    raise
                open_attempts += 1
                try:
                    rpc.close()
                except Exception:
                    pass
                rpc = None
                now = time.time()
                note = retry_note(open_attempts, "启动连接临时异常", received_at=now, limit=len(OPEN_DELAYS))
                note["text"] = f"启动连接临时异常，正在自动重试（第 {open_attempts}/{len(OPEN_DELAYS)} 次）…"
                event("progress_note", note, None)
                if request.inputs.cancel_event.wait(OPEN_DELAYS[open_attempts - 1]):
                    raise JobCancelled("任务已停止") from None
        # Its own thread is never one of its subtasks (CodexEventAdapter.agents).
        adapter = CodexEventAdapter(lambda kind, data: event(kind, data, rpc), rpc.thread_id)
        generation_clock = ActiveGenerationClock()
        first_token_start = generation_clock.last
        turn_sent = True
        stream_cut_retries = 0
        turn_prompt = prompt
        prev_failure = None
        while True:
            rpc.turn_error = None
            rpc.side_effect_seen = False
            try:
                start_turn(rpc, request, ctx, turn_prompt, session_id,
                           remote=remote_files is not None, include_images=(stream_cut_retries == 0))
                identity = True
                if stream_cut_retries == 0:
                    control(rpc)
                status, code, text, native_question, paused_turn_id, finished = read_turn(
                    rpc, request, ctx, state, adapter, generation_clock, first_token_start, event, started, turn_usage, text)
            except RpcError:
                if prev_failure is not None:
                    status, code, rpc.turn_error = prev_failure
                    break
                raise
            if (stream_cut_retries < STREAM_CUT_MAX_RETRIES
                    and not request.inputs.cancel_event.is_set()
                    and can_continue_stream_cut(rpc, status, code)):
                prev_failure = (status, code, rpc.turn_error)
                stream_cut_retries += 1
                event("progress_note", {
                    "id": f"codex-stream-cut-{stream_cut_retries}",
                    "received_at": time.time(),
                    "text": "模型流式连接中途中断，正在自动无感续接一次…",
                }, rpc)
                if request.inputs.cancel_event.wait(STREAM_CUT_RETRY_DELAY):
                    raise JobCancelled("任务已停止")
                turn_prompt = STREAM_CUT_RESUMED
                continue
            break
        if finished:
            event("turn_finished", {}, rpc)
        if status == "failed" and getattr(rpc, "turn_error", None) is not None:
            # Only the run's log hears Codex's own words (app/runs.py); the card shows them too, secrets hidden (said_words).
            event("backend_failure", {"status": status, "code": code, "stage": "turn",
                                      "stderr": logged_words(rpc.turn_error)}, rpc)
            failure_logged = True
    except JobCancelled as exc:
        status, code, legacy_exception = "cancelled", "cancelled", exc
    except subprocess.TimeoutExpired:
        status, code = "timed_out", "timeout"
        legacy_exception = subprocess.TimeoutExpired("codex app-server", ctx.timeout)
    except RpcError as exc:
        last_rpc_error = exc
        if state.storage_failed:
            status, code = "failed", "storage_failed"
        elif exc.code == "transport_error" and not resume_conflict:
            rpc_msg = str(getattr(exc, "rpc_message", "") or "").strip()
            proc = getattr(rpc, "process", None) if rpc is not None else None
            rc = proc.poll() if proc is not None and callable(getattr(proc, "poll", None)) else None
            # Classify structured JSON-RPC errors or clean exit-code-0 mid-turn drops without breaking non-zero
            # crash transport_error semantics.
            if rpc_msg or (turn_sent and rc in (None, 0)):
                has_control = False
                if rpc is not None:
                    with rpc.input_lock:
                        has_control = bool(
                            getattr(rpc, "input_ids", None)
                            or getattr(rpc, "user_requests", None)
                            or getattr(rpc, "control_error", False)
                            or getattr(rpc, "pause_for_question", "")
                        )
                code = classify_transport_failure(
                    _rpc_diag_lines(rpc, exc),
                    stage="turn" if turn_sent else "open",
                    turn_sent=turn_sent,
                    side_effect_seen=bool(getattr(rpc, "side_effect_seen", False)) or has_control,
                    rpc_message=rpc_msg or str(exc),
                )
            else:
                code = exc.code
            status = "failed"
        else:
            status, code = "failed", exc.code
        if code == "identity_mismatch":
            identity = False
    except Exception:
        status, code = "failed", "storage_failed" if state.storage_failed else "protocol_error"
    finally:
        if rpc is not None:
            if adapter is not None:  # None before the thread opened: no subtasks to report.
                try:
                    adapter.publish_subtasks(time.time(), force=True)  # Display only, before trace_finished.
                except Exception:
                    pass
            status, code, cleanup, protection = close_turn(rpc, control, event, status, code)
            if status in ("failed", "timed_out") and not failure_logged:
                stderr_lines = []
                for line in list(getattr(rpc, "error_lines", ()) or ()) + list(getattr(rpc, "stderr_tail", ()) or ()):
                    if isinstance(line, str) and line.strip() and line not in stderr_lines:
                        stderr_lines.append(line)
                data = {"status": status, "code": code, "stage": "turn" if turn_sent else "open", "stderr": stderr_lines}
                if resume_conflict:
                    data["resume_conflict"] = True
                if last_rpc_error is not None:
                    if getattr(last_rpc_error, "rpc_method", ""):
                        data["rpc_method"] = last_rpc_error.rpc_method
                    if type(getattr(last_rpc_error, "rpc_code", None)) is int:
                        data["rpc_code"] = last_rpc_error.rpc_code
                proc = getattr(rpc, "process", None)
                rc = proc.poll() if proc is not None and callable(getattr(proc, "poll", None)) else None
                if type(rc) is int:
                    data["exit_code"] = rc
                event("backend_failure", data, rpc)
    sid = rpc.thread_id if rpc is not None and rpc.thread_id else (session_id if turn_sent or code == "identity_mismatch" else None)
    cancel = request.inputs.cancel_event
    if native_question and status == "completed" and not cancel.is_set():
        refused = paused_question_end(rpc, state, ctx, started, paused_turn_id, identity and cleanup and protection)
        if refused is None:
            return RunResult(text, sid, False)  # Paused question only; never a verified root final.
        status, code = refused
    if legacy_exception is not None and not state.enabled:
        raise legacy_exception
    untouched = status != "completed" and not turn_sent and code != "identity_mismatch" and not resume_conflict
    # trace_finished went out with the controls (close_turn).
    result = state.finish(text, sid, status, code, identity=identity, cleanup=cleanup, protection=protection,
                          cancel_event=cancel, session_untouched=untouched)
    said = said_words(getattr(rpc, "turn_error", None)) if rpc is not None and status == "failed" else ""
    if not said and rpc is not None and status == "failed":
        # No turn error said why (the app server ended, a protocol fault): its last error line, else its exit code.
        lines = list(getattr(rpc, "error_lines", None) or ())
        code_of = rpc.process.poll() if getattr(rpc, "process", None) is not None else None
        said = said_of(lines[-1]) if lines else (f"codex app-server {code}，退出码 {code_of}" if type(code_of) is int else "")
    extra = {}
    if said and result.is_error:
        extra["backend_said"] = said
    if resume_conflict and result.is_error:
        extra["limit"] = {**(result.limit if isinstance(result.limit, dict) else {}), "codex_resume_conflict": True}
    return dataclasses.replace(result, **extra) if extra else result
