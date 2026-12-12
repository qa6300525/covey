"""One job's turn of agy processes over stream-json (``run_stream``): the first with the prompt, the next ones going on
in the same conversation after a supplement, a hung model request, a model request lost to a NOT_FOUND or to an
INVALID_ARGUMENT with no reason or, in another environment, a failure."""
from __future__ import annotations

import logging
from pathlib import Path
import time

from covey.backends.agy import compaction as agy_compaction
from covey.backends.agy.control import AgyControl, StallWatch, stall_seconds
from covey.backends.agy.errors import (LONG_RESET, UNSAID, error_id, error_words, failed_turn, is_transient_model_map,
                                       lost_midway, outcome, said_words, stderr_lines)
from covey.core.limit_reset import reset_after
from covey.backends.agy.events import AntigravityEventAdapter, StreamRows
from covey.backends.agy.input_watch import InputWatch
from covey.backends.agy.transcript import NoteWatch
from covey.backends.agy.words import (LOST_NOTE, LOST_RESUMED, LOST_WHAT, MAP_RESUMED, STALL_NOTE, STALL_SAID,
                                      STALL_SAID_ONCE, SWITCH_NOTE, next_words, quiet_words, resume_argv, stall_words,
                                      user_line)
from covey.core import home as covey_home, turn_outcome
from covey.core.process import deadline as turn_deadline, device_of, seconds_left, stream_subprocess_lines
from covey.core.reply_state import ReplyState

# A process that failed as one of these may go on in another environment, when the agy_turn hook gives one (``switch``).
SWITCHED = ("quota_exhausted", "rate_limited", "authentication_error")
MAX_SWITCHES = 3  # How many times one turn goes on in another environment.
MAX_STALLS = 2  # Hung requests of one turn that go on in the same conversation; the next one fails it as server_fault.
MAX_MAP_RETRIES = 1  # Automatic short retry for transient AGY model-mapping lookup misses.
# Model requests of one turn lost to a NOT_FOUND or an INVALID_ARGUMENT with no reason (errors.py lost_midway) that go on
# in the same conversation; the next one fails the turn: a NOT_FOUND as server_fault, which app/turns/auto_retry.py
# retries later, a bare 400 as root_failed, never retried (each retry would send the whole context again). agy retries
# none itself (its AGY_ERROR says retryable false), and a conversation woken again after one went on (2026-12-09: 9
# turns failed on a NOT_FOUND, each run again went through).
MAX_LOST = 1
MAP_RETRY_DELAY = 1.5


def run_stream(request, argv, stdin, env, switch=None):
    """One job's turn: agy processes, the first with the prompt, each next one resuming the same conversation with
    the supplements that stopped the one before (AgyControl), or, after one that failed as SWITCHED, in the environment
    ``switch`` gives for the failure (the agy_turn hook's ``(env, note)``; None: the turn fails as it did)."""
    ctx, expected_session = request.context, request.session_id
    state = ReplyState({"harness_label": "Antigravity", **ctx.options}, request.inputs.run_id, request.publish)
    adapter = AntigravityEventAdapter(lambda kind, data: request.emit(kind, data, None))
    control = AgyControl(lambda kind, data: request.emit(kind, data, control), device=bool(device_of(ctx)))
    adapter.control = control
    cancel_event = request.inputs.cancel_event
    deadline = turn_deadline(ctx.timeout)
    rows = StreamRows(request, adapter, expected_session, control)
    rc, stderr = None, ""
    status, code, text = "failed", "root_incomplete", ""
    switches = 0
    map_retries = 0
    lost = 0
    # A process on a device is not this machine's to stop (AgyControl): no StallWatch there.
    stall, stalls, hung = (0.0 if device_of(ctx) else stall_seconds()), 0, False
    start = covey_home.external_cwd(ctx)  # Its workdir, or a topic's outputs directory (``external_cwd``).
    try:
        request.observers.control(control)
    except Exception:
        pass
    try:
        state.invalidate()
        if ctx.options.get("compact_first") and expected_session:
            # A compaction the butler's idle one did not take in time: before the turn, in its environment.
            agy_compaction.compact_before_turn(ctx, argv, env, expected_session, adapter.steps,
                                               add_usage=lambda usage: adapter.add_usage(usage, context=False),
                                               cancel_event=cancel_event, process_observer=request.observers.process)
        while True:
            left = seconds_left(deadline)
            # Where this process keeps its conversations (its HOME, the account the agy_turn hook gave it): a tool step's
            # summary is read there (tool_summary); a device's are on the device.
            adapter.home = None if device_of(ctx) else (env or {}).get("HOME") or str(Path.home())
            adapter.fresh = rows.expected_session is None  # Not resuming a conversation: its result.usage is the turn's.
            watch = StallWatch(control, rows, stall).start()
            # What the model says while a background command holds the stream back, read from its transcript.
            notes = NoteWatch(adapter, rows).start()
            # A command that waits for keyboard input nobody can type would hold the stream back for good.
            inputs = InputWatch(adapter, rows).start()
            try:
                rc, stderr = stream_subprocess_lines(argv, stdin_text=stdin, timeout=left, on_line=rows.on_line,
                                                     env=env, cwd=start, cancel_event=cancel_event,
                                                     process_observer=rows.observe, ctx=ctx)
            finally:
                watch.stop()
                notes.stop()
                inputs.stop()
            message, event_ids = control.take()
            stalled = control.take_stall()
            if cancel_event.is_set() or rows.invalid or control.closing:
                break
            if stalled:
                # Its model request hung: the same conversation goes on (with the supplements held), or the turn fails.
                if stalls >= MAX_STALLS or (message and "user_input" not in rows.kinds.values()):
                    hung = True
                    break
                stalls += 1
                argv, stdin = stall_words(rows, argv, stdin, stall, message)
                rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                  resumed=rows.resumed or rows.sid is not None)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-stall-{stalls}", "received_at": now,
                                               "text": STALL_NOTE.format(quiet=quiet_words(stall), n=stalls)})
                for event_id in event_ids:
                    control.emit("steer_read", {"event_id": event_id})
                continue
            if message and rows.sid is None:
                break
            if message:
                # Stopped for a supplement (or one came as it ended): the same conversation goes on with it.
                argv, stdin = resume_argv(argv, rows.sid), user_line(message)
                rows = StreamRows(request, adapter, rows.sid, control, resumed=True)
                adapter.stopped(time.time())
                for event_id in event_ids:
                    control.emit("steer_read", {"event_id": event_id})
                continue
            status, code = outcome(rows, rc, stderr, cancel_event)
            map_words = error_words(rows, stderr) or "\n".join(stderr_lines(stderr))
            if (status == "failed" and code in ("model_unavailable", "process_exit", "root_failed", "root_incomplete")
                    and map_retries < MAX_MAP_RETRIES and not cancel_event.is_set() and not control.closing
                    and is_transient_model_map(map_words)):
                map_retries += 1
                if cancel_event.wait(MAP_RETRY_DELAY):
                    break
                # In the conversation the failed process opened or resumed, as after a stall: a new one would fail
                # session_guard (two roots in one turn), and resumed=False would book its history's tokens as this turn's.
                argv, stdin = next_words(rows, argv, stdin, MAP_RESUMED)
                rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                                  resumed=rows.resumed or rows.sid is not None)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-model-map-{map_retries}", "received_at": now,
                                               "text": "Antigravity 偶发丢模型映射，正在自动重试一次"})
                continue
            what = (lost_midway(rows, stderr) if status == "failed" and (code == "server_fault" or code in UNSAID)
                    and lost < MAX_LOST and not cancel_event.is_set() and not control.closing else "")
            if what:
                lost, said = lost + 1, LOST_WHAT[what]
                argv, stdin = next_words(rows, argv, stdin, LOST_RESUMED.format(what=said))
                rows = StreamRows(request, adapter, rows.sid, control, resumed=True)
                now = time.time()
                adapter.stopped(now)
                adapter.emit("progress_note", {"id": f"agy-lost-{lost}", "text": LOST_NOTE.format(what=said),
                                               "received_at": now})
                continue
            if switch is None or switches >= MAX_SWITCHES or status != "failed" or code not in SWITCHED:
                break
            try:
                found = switch({"code": code, "error": str((rows.result or {}).get("error") or ""),
                                "stderr": stderr_lines(stderr), "model": ctx.model, "conversation": rows.sid or ""})
            except Exception:
                logging.getLogger(__name__).warning("agy_turn switch failed", exc_info=True)
                found = None
            if found is None or cancel_event.is_set() or control.closing:
                break
            env, note = found
            switches += 1
            # The same conversation goes on in the other environment.
            argv, stdin = next_words(rows, argv, stdin)
            rows = StreamRows(request, adapter, rows.sid or rows.expected_session, control,
                              resumed=rows.resumed or rows.sid is not None)
            now = time.time()
            adapter.stopped(now)
            adapter.emit("progress_note", {"id": f"agy-switch-{switches}", "text": str(note or SWITCH_NOTE)[:300],
                                           "received_at": now})
        status, code = outcome(rows, rc, stderr, cancel_event)
        if hung and status != "completed" and not cancel_event.is_set():
            status, code = "failed", "server_fault"  # app/turns/auto_retry.py tries again later.
        if status == "completed":
            text = rows.reply()
            state.preserve(rows.sid, ("antigravity-stream", rows.sid, state.run_id), ("final:" + state.run_id,), text)
    except Exception as exc:  # A stop or the time limit (raised as before when there is no verified reply), the process failing.
        status, code = turn_outcome.ended(exc, state, status, rc=rc, label="agy", timeout=ctx.timeout)
    finally:
        with control.lock:
            control.closing, control.ready = True, False
        # Only an exceptional exit leaves the process unreaped; signal its private group.
        process = rows.process
        forced_cleanup = turn_outcome.reap(process)
        try:
            request.observers.control(None)
        except Exception:
            pass
    if status != "completed":
        try:
            request.emit("backend_failure", turn_outcome.failure_data(status, code, rc=rc, stderr=stderr_lines(stderr)), None)
        except Exception:
            pass
    cleanup = turn_outcome.cleaned_up(process, rc, forced_cleanup)
    now = time.time()
    words = error_words(rows, stderr) if status == "failed" else ""
    if status == "failed" and code == "authentication_error" and not words:
        words = "\n".join(stderr_lines(stderr))
    reset = reset_after(words, now) if code in ("rate_limited", "quota_exhausted") else None
    if reset is not None and reset - now > LONG_RESET:
        # "Individual quota reached … Resets in 157h33m41s" (T872): back in days, not minutes; retried every few minutes
        # as a passing limit it was, each failing. Spent, it is retried only at a reset within app/turns/auto_retry.py's wait.
        code = "quota_exhausted"
    result = state.finish(text, rows.sid or expected_session, status, code,
                          identity=bool(rows.sid and rows.result is not None and not rows.invalid),
                          cleanup=cleanup,
                          cancel_event=cancel_event, emit=request.emit)
    said = ("" if status != "failed" else said_words(rows, stderr, rc) if not (hung and code == "server_fault")
            else STALL_SAID.format(n=stalls + 1, quiet=quiet_words(stall)) if stalls
            else STALL_SAID_ONCE.format(quiet=quiet_words(stall)))
    return failed_turn(result, ctx, code, words, reset, now, said, error_id(stderr) if status == "failed" else "")
