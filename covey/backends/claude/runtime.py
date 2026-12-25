"""One turn of the Claude CLI over its JSONL transport, following the official Agent SDK protocol (run_stream):
start it, send the prompt, read its rows until the turn settles, close it; and the idle compaction (compact_only).

Control requests and user inputs are written once. This module never replays a
write after a timeout, resumes an interrupted session, or reads historical text.
The process and its transport are backends/claude/process.py, the control side
backends/claude/control.py, the argv and environment backends/claude/argv.py.
"""

from __future__ import annotations

import contextlib
import dataclasses
import subprocess
import time
import uuid

from covey.backends.claude import redaction
from covey.backends.claude.argv import (CONTEXT_FILE, RemoteConfigError, remote_turn_files, stream_argv,
                                        subagents_dir, turn_env)
from covey.backends.claude.compaction import compact_before_turn, save_compaction
from covey.backends.claude.completion import ClaudeReplyState, result_failure
from covey.backends.claude.control import ClaudeControl
from covey.backends.claude.events import COMPACT_SLOT, ClaudeEventAdapter
from covey.backends.claude.hooks import TurnHooks
from covey.backends.claude.process import (ClaudeProcess, IMAGE_FRAME, failure_event, said_words,
                                            save_transport_details, transport_error, transport_failure_details)
from covey.core.attachments import MAX_IMAGE_BYTES, read_images
from covey.core.completion import CompletionBudget
from covey.core import env as cenv
from covey.core.failure import said_of
from covey.core.harness import JobCancelled, turn_context_note
from covey.core.state import write_private_text
from covey.core.model_policy import policy_where, stop_detail, tolerated_line

# Seconds the CLI has to exit once its output ends; still running then, the run failed (process_exit).
EXIT_AFTER_EOF = 3


def image_content(attachments, prompt):
    content = [{"type": "text", "text": prompt}]
    total = len(prompt.encode())
    for mime, encoded in read_images(attachments, limit=MAX_IMAGE_BYTES):
        total += len(encoded)
        if total > IMAGE_FRAME:
            raise ValueError("Claude attachments exceed request size limit")
        content.append({"type": "image", "source": {"type": "base64", "media_type": mime, "data": encoded}})
    return content


def accept_row(row, state, control, adapter, waiting, process, replied, closing_deadline):
    """One row of the root session under the control lock: state, controls and trace take it; a
    settled or failed root closes input. (replied, closing_deadline) as they are after it."""
    with control.control_lock:
        accepted = state.accept(row)
        if state.identity_error:
            raise ValueError("Claude session identity mismatch")
        if state.policy_event:
            # Do not let a later permission, tool, final answer or idle event undo this stop.
            control.accepting_steer = False
            control.closing = True
            process.end_input()
            return replied, closing_deadline
        if accepted and row.get("type") == "user" and state.acknowledged and closing_deadline is None:
            control.accepting_steer = True
        control.accept(row)
        if accepted:
            adapter.accept(row)
        elif row.get("parent_tool_use_id") is not None and row.get("session_id") == state.session_id:
            adapter.accept(row)
        if state.result is not None and state.result is not replied:
            replied = state.result
            waiting.renew()
        if control.control_error:
            raise transport_error("input_delivery_uncertain")
        failed = state.result is not None and result_failure(state.result)[0] != "completed"
        if closing_deadline is not None and not control.closing and not failed:
            closing_deadline = None  # The CLI took up the queued supplement (its replay dropped the result).
        if closing_deadline is None and (
            failed or (state.settled() and not control.user_requests and not control.answered)
        ):
            if failed and set(state.inputs) != state.acknowledged:
                # A supplement sent before the turn failed waits in the CLI, which starts a turn for it
                # right after; closing input now cut that turn off 10 s later as a
                # settle_timeout. Input stays open for the settle wait; a replay in it lets the turn run on.
                return replied, time.monotonic() + 10
            if not failed:
                state.capture()
            control.accepting_steer = False
            control.closing = True
            process.end_input()
            closing_deadline = time.monotonic() + 10
    return replied, closing_deadline


def settle_failure(state, control, keep_last_reply):
    """Input is closed and the CLI has not exited within the settle wait. (failure, stopped) for
    ClaudeReplyState.finish: a failed root result keeps its own class (an API error such as a rate
    limit); a settled complete one is the turn's answer, and the CLI is only stopped; a complete
    reply with only background tasks left is kept, sent with the settle notice; with no result,
    settle_timeout."""
    with control.control_lock:
        if state.result is not None:
            status, code = result_failure(state.result)
            if status != "completed":
                return (status, code), False
            if state.settled() and not control.user_requests and not control.answered:
                state.capture()
                return None, True
    keep_last_reply()
    return ("timed_out", "settle_timeout"), False


CLAUDE_STALL_SWITCH = "COVEY_CLAUDE_STALL_MINUTES"


def _claude_stall_seconds() -> float:
    raw = str(cenv.get(CLAUDE_STALL_SWITCH, "") or "").strip()
    try:
        mins = int(raw) if raw else 0
    except ValueError:
        mins = 0
    return float(mins * 60) if 0 < mins <= 1440 else 0.0


def _compact_timeout_seconds():
    raw = str(cenv.get("COVEY_CLAUDE_COMPACT_TIMEOUT_MINUTES", "") or "")
    try:
        minutes = int(raw)
    except ValueError:
        minutes = 10
    return (minutes if 0 < minutes <= 1440 else 10) * 60


def read_rows(process, state, control, adapter, waiting, flush_events, keep_last_reply, compact_diagnostic=None):
    """Read the CLI's rows until its output ends, the settle wait after the root result runs out
    or the completion budget expires: (rc, failure, stopped). Stops, timeouts and stream or
    transport errors raise to run_stream."""
    rc, failure, stopped = None, None, False
    replied = closing_deadline = None
    stall_sec = _claude_stall_seconds()
    compact_seconds = _compact_timeout_seconds()
    last_row_at = time.monotonic()
    while True:
        if control.control_error:
            raise transport_error("input_delivery_uncertain")
        row = process.receive()
        if row is not None:
            last_row_at = time.monotonic()
            kind = row.get("type")
            if kind == "bridge_error":
                raise ValueError("Invalid Claude JSON stream")
            if kind == "bridge_eof":
                try:
                    rc = process.process.wait(timeout=EXIT_AFTER_EOF)
                except subprocess.TimeoutExpired:
                    # Output ended but the CLI did not exit: not a task timeout. close() reaps it.
                    failure = ("failed", "process_exit")
                break
            if kind == "control_request" and adapter.compact_started is not None:
                payload = row.get("request")
                subtype = payload.get("subtype") if isinstance(payload, dict) else None
                adapter.compact_controls.add(subtype if subtype in ("can_use_tool", "hook_callback") else "other")
            replied, closing_deadline = accept_row(row, state, control, adapter, waiting, process, replied,
                                                   closing_deadline)
            if (compact_diagnostic and adapter.compact_finished is not None
                    and not (kind == "system" and row.get("subtype") == "status"
                             and row.get("compact_result") == "success")):
                compact_diagnostic(*adapter.compact_finished)
                adapter.compact_finished = None
            if state.policy_event:
                failure = ("cancelled", "policy_" + state.policy_event["kind"])
                process.policy_stop = True
                break  # close_stream stops this task's private process group before UI delivery.
            flush_events()
        elif stall_sec > 0 and adapter.compact_started is None and closing_deadline is None and state.result is None:
            has_active_work = bool(getattr(adapter, "foreground_commands", None) or getattr(adapter, "commands", None))
            if not has_active_work and (time.monotonic() - last_row_at) >= stall_sec:
                failure = ("failed", "server_fault")
                stopped = True
                break
        if adapter.compact_started is not None and time.monotonic() - adapter.compact_started >= compact_seconds:
            adapter.steps.close_slot(COMPACT_SLOT, False, time.time(), "Claude Code 轮内压缩超时")
            adapter.end_compaction("timeout")
            flush_events()
            return rc, ("failed", "claude_compaction_timeout"), True
        if closing_deadline is not None and time.monotonic() >= closing_deadline:
            failure, stopped = settle_failure(state, control, keep_last_reply)
            break
        if waiting.expired():
            failure = ("timed_out", "background_timeout" if keep_last_reply() else "settle_timeout")
            break
    return rc, failure, stopped


def close_stream(request, process, control, emit, flush_events, failure, rc):
    """Stop steering and close the questions, then close the CLI: (failure, cleanup, rc)."""
    cleanup = True
    if control is not None:
        with control.control_lock:
            control.accepting_steer = False
            control.closing = True
        try:
            emit("cancel_questions", {})
            flush_events()
        except Exception:
            failure = failure or ("failed", "storage_failed")
    if process is not None:
        try:
            if failure == ("failed", "claude_compaction_timeout"):
                process.require_group_cleanup = True
            cleanup = process.close()
            rc = process.process.poll() if rc is None else rc
        except (OSError, subprocess.TimeoutExpired):
            cleanup = False
    request.observers.control(None)
    return failure, cleanup, rc


def settle_subtasks(adapter, ctx, session_id, env):
    """Subagent usage from the session's transcripts, read once the CLI has exited; display-only."""
    try:
        directory = None
        if session_id and adapter.usage.start is not None and (adapter.subtasks.messages or adapter.subtasks.calls):
            directory = subagents_dir(ctx, session_id, env)
        adapter.subtasks.settle(directory, adapter.usage.start)
    except Exception:
        return


def system_prompt(request, *, remote_rules: str = "") -> str:
    """What ``--append-system-prompt`` adds: the rules and the line naming the turn's context file; '' without rules."""
    base = ""
    if request.instructions:
        base = request.instructions + "\n\n" + turn_context_note(request.context.session_path.parent / CONTEXT_FILE)
    if remote_rules:
        return (base.rstrip("\n") + "\n\n" + remote_rules) if base else remote_rules
    return base


class _Uncounted:
    """No turn's usage: an idle compaction's request is counted nowhere."""

    @staticmethod
    def update(*args, **kwargs):
        return None


def compact_only(backend, request, env):
    """``compact_before_turn`` with no turn after it (the butler's idle compaction, app/idle_compaction.py): the
    claude process the turn would start (its argv, environment and, in ``request.context``, the term relay of a
    redacted topic), its step and events dropped. Whether the session was compacted; ``request.inputs.cancel_event``
    stops it (JobCancelled), as the task's deadline does."""
    ctx = request.context
    with remote_turn_files(ctx, read_only=True) as (target, remote_files):
        child = turn_env(ctx, env, remote_target=target)
        rules = remote_files.rules_text() if remote_files is not None else ""

        def spawn():
            return ClaudeProcess(
                stream_argv(backend, ctx, request.session_id, instructions=system_prompt(request, remote_rules=rules),
                            remote_files=remote_files, compact_debug=True),
                ctx, child, cancel=request.inputs.cancel_event, observe=request.observers.process,
            )
        return compact_before_turn(request, env, spawn, lambda kind, data: None, lambda: None, _Uncounted())


def run_stream(backend, request, env):
    ctx, prompt, session_id = request.context, request.prompt, request.session_id
    state = ClaudeReplyState(ctx, session_id, run_id=request.inputs.run_id, publish=request.publish,
                             on_session=request.observers.session)
    process = control = None
    rc, failure, stopped = None, None, False
    transport_details, stage = None, "spawn"
    pending_events = []

    def emit(kind, data):
        pending_events.append((kind, data))

    def flush_events():
        # Shared question persistence takes its resource lock before the
        # control lock. Dispatch outside the latter to avoid lock inversion
        # when a card retry or answer races with an incoming CLI event.
        events, pending_events[:] = pending_events[:], []
        for kind, data in events:
            request.emit(kind, data, control)

    def keep_last_reply():
        """Stopped or out of time while only background tasks ran: the last complete reply
        is still this round's answer, so it is sent rather than dropped."""
        if control is None:
            return False
        with control.control_lock:
            if state.idle_after_reply() and not control.user_requests and not control.answered:
                state.capture()
                return True
        return False

    adapter = ClaudeEventAdapter(emit)

    def compact_diagnostic(started, reason, meta):
        since = round(started * 10**9)
        save_compaction(request, "within-turn", reason, started, meta=meta, controls=adapter.compact_controls,
                        timings=[sample for stamp, sample in tuple(getattr(process, "compact_timings", ())) if stamp >= since])
        adapter.compact_controls.clear()

    tolerated = []  # Where the subagent's refusal let through was (core/model_policy.py policy_where).

    def on_policy(signal, let_through):
        """A refusal as it comes (ClaudeReplyState.accept): a subagent's first is a 执行过程 line and the record's
        (``policy_tolerated``, app/interaction.py); one that stops the turn gets its words for the stop."""
        try:
            where = adapter.policy_where(signal)
        except Exception:  # noqa: BLE001 - words only: the stop or the let-through stands without them
            where = policy_where(signal.get("scope"))
        if let_through:
            tolerated.append(where)
            emit("policy_tolerated", {"event": dict(signal), "where": where, "text": tolerated_line(signal, where)})
        else:
            state.policy_detail = stop_detail(signal, where, tolerated[0] if tolerated else "")
    state.on_policy = on_policy
    # An ended subagent's transcript is read while the turn runs (repo review S1), from the session's store.
    adapter.subtasks.locate = lambda: (subagents_dir(ctx, state.session_id, env), adapter.usage.start)
    child_env = turn_env(ctx, env)
    remote_files = None
    remote_rules = ""
    remote_error = ""
    remote_stack = contextlib.ExitStack()

    session_touched = False

    def spawn():
        return ClaudeProcess(
            stream_argv(backend, ctx, session_id, instructions=system_prompt(request, remote_rules=remote_rules),
                        remote_files=remote_files, compact_debug=True),
            ctx, child_env, cancel=request.inputs.cancel_event, observe=request.observers.process,
        )

    def spawn_for_compact():
        nonlocal session_touched
        session_touched = True
        return spawn()

    try:
        checkpoint_path = request.inputs.checkpoint_path if request.inputs else ""
        target, remote_files = remote_stack.enter_context(remote_turn_files(ctx, checkpoint_path=checkpoint_path))
        if target is not None:
            child_env = turn_env(ctx, env, remote_target=target)
            remote_rules = remote_files.rules_text()
        compact_before_turn(request, env, spawn_for_compact, emit, flush_events, adapter.usage)
        process = spawn()
        stage = "initialize"
        hooks = TurnHooks(ctx)  # The subagents' rules, the Bridge's tools refused to them, the butler's one reminder.
        process.initialize(hooks.registration())
        control = ClaudeControl(process, state, emit, hooks)
        control.foreground = adapter.foreground_commands
        for row in process.prelude:
            state.accept(row)
        request.observers.control(control)
        stage = "build_input"
        if request.user_message is not None:
            write_private_text(ctx.session_path.parent / CONTEXT_FILE, prompt)
        content = image_content(request.inputs.attachments, prompt if request.user_message is None else request.user_message)
        adapter.usage.arm(time.time())
        stage = "send_input"
        session_touched = True
        control.prompt_id = str(uuid.uuid4())
        control.send_user(content, control.prompt_id)
        emit("model_request", {})
        stage = "receive_events"
        # Background tasks may run for days: no default limit, only the task timeout or a
        # configured one. Each root reply restarts a configured wait.
        waiting = CompletionBudget(process.deadline, ctx.options.get("completion_wait_seconds"),
                                   total_seconds=ctx.options.get("completion_total_seconds"), default_wait=None)
        rc, failure, stopped = read_rows(process, state, control, adapter, waiting, flush_events, keep_last_reply,
                                         compact_diagnostic)
    except JobCancelled:
        keep_last_reply()
        failure = ("cancelled", "cancelled")
    except subprocess.TimeoutExpired:
        failure = ("timed_out", "background_timeout" if keep_last_reply() else "timeout")
    except ValueError:
        failure = ("failed", "protocol_error")
    except RemoteConfigError as exc:
        failure = ("failed", "workdir_missing")
        remote_error = str(exc)
    except (OSError, RuntimeError) as exc:
        failure = ("failed", "transport_error")
        transport_details = transport_failure_details(exc, stage, process)
    finally:
        failure, cleanup, rc = close_stream(request, process, control, emit, flush_events, failure, rc)
        remote_stack.close()
    if adapter.compact_started is not None:
        adapter.end_compaction("interrupted")
    if adapter.compact_finished is not None:
        compact_diagnostic(*adapter.compact_finished)
    compact_timed_out = failure is not None and failure[1] == "claude_compaction_timeout"
    if compact_timed_out:
        state.candidate = None
        state.result = None
    result = state.finish(rc, cleanup=cleanup, failure=failure, stopped=stopped, session_untouched=not session_touched)
    if remote_error and result.is_error and not result.backend_said:
        result = dataclasses.replace(result, backend_said=remote_error)
    if (not compact_timed_out and result.is_error and not result.backend_said
            and result.outcome is not None and result.outcome.status == "failed"):
        # No result row said why (a transport failure, an exit): the CLI's stderr or the transport's reason does (T872).
        said = said_of(said_words(process, transport_details, stage, rc))
        if said:
            result = dataclasses.replace(result, backend_said=said)
    save_transport_details(state, transport_details)
    diagnosis = failure_event(result.outcome, transport_details, stage, None if compact_timed_out else process, rc,
                              fallback_said=result.backend_said, env=child_env)
    if diagnosis is not None:
        emit("backend_failure", diagnosis)
    settle_subtasks(adapter, ctx, state.session_id, env)
    redacted = redaction.turn_event(ctx)
    if redacted is not None:
        emit("redaction", redacted)
    emit("trace_finished", {})
    flush_events()
    return result
