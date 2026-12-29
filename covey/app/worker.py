"""Ordinary topic-job execution and local records: ``process_bridge_reply_job`` runs a turn, settles how it ended
(app/turn_settle.py) and hands its result to ``TurnDelivery`` (app/turn_delivery.py: the task card, the topic, question
forms, the card's closing state)."""
from __future__ import annotations

from covey.core.trace import task_trace
from covey.core.trace_store import save_trace
from covey.core.turn_words import SEED_NEXT, device_restarted, retry_hint

import contextlib
import copy
import datetime as _dt
import functools
import json
import subprocess
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from covey.core.diff import capture_job_diff_snapshot
from covey.core.harness import CONSULT, LEAD, LOOK, READ, TOOL_LIMIT, JobCancelled, backend_capabilities, normalize_run_result
from covey.core.redaction import is_topic_redacted
from covey.core.result import KEPT, ExecutionOutcome
from covey.core.saved_results import reruns_after_withdrawal, observe_verified_reply
from covey.app import devices as device_turns
from covey.core.jobs import (DEVICE_LOST_STATUS, RECALLED, SIGTERM_STATUS, checkpoint_file, context_for_job, job_key, quick_held,
                             topic_job_records, upsert_job_record)
from covey.core.progress import turn_seconds
from covey.core import timing, turn_source
from covey.core.metrics import mark, mark_first_output
from covey.core.longtask import SEED_PHASE, TaskMonitor
from covey.core.status_line import STARTING
from covey.cards.review import stopped_sentence
from covey.core.state import write_json
from covey.core.logs import append_private_text
from covey.core.butler import is_lead, traits, worded
from covey.app import availability, butler_reactions, butler_reply, butler_tracks, session_recovery, track_digest

_LAZY_IMPORTS = {
    "auto_retry": "covey.app.auto_retry",
    "butler_relay": "covey.app.butler_relay",
    "project_lead": "covey.app.project_lead",
}


def __getattr__(name: str):
    mod_name = _LAZY_IMPORTS.get(name)
    if mod_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib
    mod = importlib.import_module(mod_name)
    globals()[name] = mod
    return mod


def _sym(name: str):
    return globals()[name] if name in globals() else __getattr__(name)
from covey.app.turn_delivery import TurnDelivery, outgoing_markdown, show_outcome
from covey.app.turn_images import TurnImages
from covey.app.turn_settle import TurnResult, settle_turn

PROGRESS_START = "正在处理本轮消息"
STOPPED_NOTE = "已保存的结果和记录保留在本话题。"  # After "任务 #N 已停止。" (stopped_sentence).
RECALLED_NOTE = "你撤回了这条消息，任务随之停下。" + STOPPED_NOTE  # A stop by the recall (app/source_watch.py).
# After STOPPED_NOTE when the stopped turn's session was kept (app/sessions.py keeps): the next message resumes it.
STOPPED_KEPT_NOTE = KEPT
MAX_LEAD_400_IN_TURN_REBUILDS = 1  # Hard cap on in-turn fresh-session fallback for agy lead-* bare_400_exhausted.


def _is_bare_400_exhausted(result) -> bool:
    """Whether ``result`` ended as an exhausted same-session agy bare 400 (backends/agy/bridge.py)."""
    if result is None or not getattr(result, "is_error", False):
        return False
    limit = getattr(result, "limit", None)
    return isinstance(limit, dict) and limit.get("bare_400_exhausted") is True


def _has_emitted_tool_event(job, result=None) -> bool:
    """Whether this turn has emitted any tool/subagent/question event (fail-closed against re-running after
    side effects). Pure progress notes (e.g. agy-lost-1) do not count as external tool events."""
    if int(getattr(job, "tool_events_emitted", 0) or 0) > 0:
        return True
    if getattr(job, "native_question_deferred", False):
        return True
    limit = getattr(result, "limit", None)
    if isinstance(limit, dict) and limit.get("tool_events_seen") is True:
        return True
    trace = getattr(job, "tool_trace", None)
    if trace is None:
        return False
    if getattr(trace, "agents", None) or getattr(trace, "children", None):
        return True
    steps = getattr(trace, "steps", None) or {}
    for step in steps.values():
        if not isinstance(step, dict):
            return True
        if step.get("status") != "note" or step.get("agent_id"):
            return True
    return False


def _record_job_fields(ctx, job, runtime, **fields) -> None:
    if not fields or not getattr(ctx, "state_dir", None):
        return
    try:
        upsert_job_record(ctx.state_dir, job_key(job.message_id, job.job_id), **fields)
    except (OSError, ValueError) as exc:
        runtime.log(f"job #{job.job_id} metadata update skipped: {type(exc).__name__}")


def _note_cross_turn_bare_400_rebuild(ctx, job, runtime) -> None:
    """When a lead turn starts without a session because the previous turn ended with bare_400_exhausted,
    record the dedicated rebuild tag and log line (without touching background-usage.jsonl)."""
    if not getattr(ctx, "state_dir", None):
        return
    key = job_key(job.message_id, job.job_id)
    try:
        code, reason = _sym("project_lead").rebuild(
            ctx.state_dir, job.topic_id, key, getattr(job, "model", "") or getattr(ctx, "model", "")
        )
    except (OSError, ValueError):
        return
    if code != "prev_failed":
        return
    _record_job_fields(ctx, job, runtime, session_rebuild_reason=code, lead_400_rebuild={"mode": "cross_turn"})
    runtime.log(f"lead bare_400 cross-turn rebuild job=#{job.job_id} topic={job.topic_id[:12]}: {reason}")


def format_received_progress_event(event: str, received_at: float) -> str:
    timestamp = _dt.datetime.fromtimestamp(received_at).astimezone().strftime("%m-%d %H:%M:%S")
    return f"{timestamp}：{event}"


class TurnProgress:
    """The progress feed of one turn: each event goes to the job record and job-progress.jsonl; the task
    card shows the turn's trace, not these lines."""

    def __init__(self, job, ctx, *, record_job_state):
        self.job, self.ctx, self.record_job_state = job, ctx, record_job_state

    def __call__(self, event: str, force: bool = False) -> None:
        if not str(event or "").strip():
            return
        event = outgoing_markdown(event, self.ctx)
        rendered_event = format_received_progress_event(event, time.time())
        append_private_text(self.ctx.history_path.parent / "job-progress.jsonl", json.dumps(
            {"job_id": self.job.job_id, "message_id": self.job.message_id, "event": rendered_event}, ensure_ascii=False) + "\n")
        self.record_job_state(self.ctx, self.job, "running", event)
        if self.job.progress and not self.job.progress_body_cleared:
            # The queued text leaves the body with the first status line write (Cards.update_card_activity),
            # in one call: the backend starts without waiting for it (S33: 3 s), and 执行中 does not
            # come a call later (S34: 2 s). A streamed answer replaces it first.
            self.job.progress_body_cleared = self.job.body_clear_pending = True


def _start_turn(ctx, job, *, sessions, runtime, record_job_state, compaction=None, harness_name=""):
    """Mark the job started: the topic's native session pointer, a run id, an empty checkpoint and a
    trace (every backend reports structured events). Returns (revision, session_id) of the session."""
    runtime.log(f"starting reply job #{job.job_id} message_id={job.message_id}")
    timing.mark("started")
    record_job_state(ctx, job, "running", "后台 worker 已开始处理")
    revision, session_id = sessions.capture_session(ctx)
    # A project's lead keeps its session only as a cache (app/project_lead.py): rebuilt when it is old, big or on another model.
    if is_lead(job.topic_id, job.chat_id):
        if session_id:
            revision, session_id = _sym("project_lead").settle_session(ctx, job, sessions, runtime, revision, session_id)
        else:
            _note_cross_turn_bare_400_rebuild(ctx, job, runtime)
    revision, session_id = session_recovery.settle_session(
        ctx, job, sessions, runtime, revision, session_id, compaction=compaction, harness_name=harness_name
    )
    job.session_id = session_id
    job.session_touched = False
    job.bridge_run_id = str(uuid.uuid4())
    job.verified_reply = None
    job.checkpoint_path = str(checkpoint_file(ctx.state_dir, job_key(job.message_id, job.job_id)))
    write_json(Path(job.checkpoint_path), {"phase":SEED_PHASE, "completed":[],
        "artifacts":[], "external_tasks":[], "next_step":SEED_NEXT, "requires_user":False}, ensure_ascii=False)
    # Without a trace until its first event, a status line could say only "<后端> 已开始处理", with no
    # 已运行, and its progress text showed as a 执行进度 block.
    job.tool_trace = task_trace()
    job.tool_trace.checkpoint = job.checkpoint_path
    return revision, session_id


def _task_monitor(ctx, job, *, cards, runtime, record_job_state, send_text, prefix, starting=""):
    """The job's activity monitor (not started): the card's activity line, the job record, and the
    long-task questions it sends to the topic. ``starting``: the backend's name, when it says when
    its first model call starts (``model_requests``)."""
    # The images the task lists to show at once (app/turn_images.py), in the voice of its task card's writer.
    messenger = getattr(cards, "messenger", None)
    images = (TurnImages(ctx, job, messenger=messenger, voice=cards.voice, log=runtime.log)
              if messenger is not None and getattr(cards, "voice", None) is not None else None)
    live_state_path = None
    if getattr(ctx, "state_dir", None):
        rdir = Path(ctx.state_dir) / "runs" / job_key(job.message_id, job.job_id)
        if rdir.is_dir():
            live_state_path = rdir / "live-state.json"
    redacted = is_topic_redacted(getattr(ctx, "state_dir", None),
                                 getattr(job, "topic_id", "") or getattr(ctx, "topic_id", ""))
    return TaskMonitor(job, Path(job.checkpoint_path),
        lambda content: cards.update_card_activity(ctx, job, content),
        lambda **fields: record_job_state(ctx, job, "running", "任务执行中", **fields),
        lambda text, key: send_text(ctx, job.chat_id, text, f"{prefix}-question-{job.message_id}-{key}"),
        runtime.log, lambda: job.progress and cards.close_streaming_reply(ctx, job.progress),
        starting=STARTING.format(starting) if starting else "",
        state=lambda phase, asking: cards.show_running_summary(ctx, job, phase, asking),
        images=images, history=_earlier_turns(ctx, job, runtime.log),
        stuck=(lambda on: cards.show_stuck(ctx, job, on)) if callable(getattr(cards, "show_stuck", None)) else None,
        live_state_path=live_state_path, harness_name=prefix, redacted=redacted)


def _earlier_turns(ctx, job, log):
    """The 用时 of the topic's earlier turns (core/progress.py turn_seconds), read once as the turn starts, for its
    estimate; none when they cannot be read."""
    if not getattr(job, "topic_id", ""):
        return []
    try:
        return turn_seconds(topic_job_records(ctx.state_dir, job.topic_id, chat_id=job.chat_id), exclude=job.job_id)
    except (OSError, ValueError) as exc:
        log(f"earlier turns of job #{job.job_id} not read: {type(exc).__name__}")
        return []


def _generate_reply(ctx, job, session_id, progress, *, runs, record_job_state):
    """Run the turn on the backend; its first output is recorded once, every event goes to ``progress``."""
    mark(job, 'backend_requested')
    timing.mark('backend')
    job.tool_trace.started_at = job.timings['backend_requested']
    record_job_state(ctx, job, 'running', '正在启动后端')
    def backend_progress(event, force=False):
        if mark_first_output(job):
            record_job_state(ctx, job, 'running', '后端已输出首条进展')
        progress(event, force)
    return normalize_run_result(runs.generate_reply_for_worker(ctx, job, session_id, backend_progress))


def finished_before(result) -> bool:
    """The backend completed the turn before a SIGTERM reached it: the result stands and is delivered."""
    return result.outcome is not None and result.outcome.status == "completed"


def leave_interrupted(ctx, job, *, harness, runtime, record_job_state) -> None:
    """A turn a SIGTERM ended before its backend finished (``job.interrupted``, app/runner.py): no outcome,
    result or notice. Its candidate reply is withdrawn, as when the model goes on after one, so 检查并继续
    may run the task again. The record stays running and the card as it is: once this process exits the
    Bridge marks the job interrupted and shows its recovery card, as for a runner that died
    (app/detached.py ``finish_detached``, or ``recover_stale_jobs`` when the next Bridge starts)."""
    if job.verified_reply is not None and reruns_after_withdrawal(harness.spec.name, job.native_question_deferred):
        try:
            observe_verified_reply(ctx, job, harness.spec.name, None)
        except (OSError, ValueError) as exc:
            runtime.log(f"candidate reply of interrupted job #{job.job_id} kept: {type(exc).__name__}")
    if device_turns.end_of(job) == "lost":
        # The device stayed away past the patience: this runner ends too, and finish_detached registers the reap.
        record_job_state(ctx, job, "running", DEVICE_LOST_STATUS, device_state=device_turns.state_of(job))
        runtime.log(f"reply job #{job.job_id} lost its device {ctx.device}; the Bridge marks it interrupted")
        return
    record_job_state(ctx, job, "running", SIGTERM_STATUS)
    runtime.log(f"reply job #{job.job_id} interrupted by SIGTERM; the Bridge marks it interrupted")


def process_bridge_reply_job(job: Any, ctx: Any, *, harness, runtime, messenger, cards, sessions, runs, artifacts,
                             questions, steering, record_job_state) -> None:
    """Run one queued job of ``harness`` and deliver its result.

    - ``runtime``: the log; ``messenger``: text replies in the Harness's voice.
    - ``sessions``: the topic's native session pointer before and after the turn.
    - ``runs``: the turn on the backend.
    - ``cards``: the job's task card; ``artifacts``: a result too long for it, sent as a file.
    - ``questions``: a checkpoint question delivered with the result.
    - ``steering``: the job's 补充 forms and action row, closed at its end.
    - ``record_job_state``: the Harness's job-state recorder.
    """

    def send_text(ctx, chat_id, text, key, card=None, on_card=None):
        return messenger.reply(ctx, chat_id, text, key, voice=harness.voice, card=card,
                               **({"on_card": on_card} if on_card is not None else {}))

    ctx = context_for_job(ctx, job)
    if job.kind != "chat":
        record_job_state(ctx, job, "cancelled", "旧的专用任务类型已移除，不再执行")
        return
    refused = (turn_source.refusal(job, capabilities=backend_capabilities(getattr(harness, "backend", None), ctx))
               if turn_source.of(job) is not None else "")
    if refused:
        # Its Bridge ran the same check before the handoff (app/job_dispatch.py refuse_source); this runner's release
        # checks again what it runs itself: neither side runs a source it does not know as the owner's message.
        job.cancelled_before_start = True
        record_job_state(ctx, job, "cancelled", refused)
        runtime.log(f"turn source refused job=#{job.job_id} kind={turn_source.kind(job)}")
        return
    if not getattr(runtime, "in_runner", False) and getattr(ctx, "state_dir", None):
        from covey.core import run_dir
        with run_dir.enter_unprotected(ctx.state_dir, shutdown=getattr(runtime, "shutdown", None)) as allowed:
            if not allowed:
                raise run_dir.RestartGateBlockedError("服务正在自动重启恢复，请几秒后重试")
            with job.execution_lock:
                if job.cancelled_before_start:
                    return
                job.execution_started = True
            record_job_state(ctx, job, "running", "后台 worker 已开始处理")
    else:
        with job.execution_lock:
            if job.cancelled_before_start:
                return
            job.execution_started = True
    butler_reactions.begin(messenger, ctx.state_dir, ctx.profile, job, runtime.log)  # 排队中 off, OnIt on (多路并行).
    capabilities = backend_capabilities(getattr(harness, "backend", None), ctx)
    revision, session_id = _start_turn(
        ctx, job, sessions=sessions, runtime=runtime, record_job_state=record_job_state,
        compaction=getattr(runs, "compaction", None), harness_name=harness.spec.name,
    )
    timing.mark("turn")
    turn, snapshot = _run_turn(job, ctx, harness=harness, runtime=runtime, cards=cards, sessions=sessions, runs=runs,
                               record_job_state=record_job_state, send_text=send_text, capabilities=capabilities,
                               revision=revision, session_id=session_id)
    if turn.status != "waiting_user":  # A track of the butler forgets its session (app/butler_tracks.py).
        butler_tracks.release_pointer(ctx, job, harness, runtime)
    if turn.status == "interrupted":
        leave_interrupted(ctx, job, harness=harness, runtime=runtime, record_job_state=record_job_state)
        return
    _deliver_turn(job, ctx, turn, snapshot, harness=harness, runtime=runtime, messenger=messenger, cards=cards,
                  artifacts=artifacts, questions=questions, steering=steering, record_job_state=record_job_state,
                  send_text=send_text, capabilities=capabilities)
    runtime.log(f"finished reply job #{job.job_id}")


TRACE_CHARS = 4000  # Of a failed turn's traceback in the log: its last frames, where it was raised.


def failure_trace(exc, job) -> str:
    """One log entry of the exception ``exc`` that failed ``job``'s turn: its type, words and traceback, the end
    kept when long. The words of an exception never hold the turn's content here (a backend's errors name files
    and states), and the log stays on this machine."""
    text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).rstrip()
    if len(text) > TRACE_CHARS:
        text = "…" + text[-TRACE_CHARS:]
    return f"job #{job.job_id} failed with {type(exc).__name__}: {text}"


def _stop_note(job) -> str:
    """A paragraph for a stopped turn's text when the device has not confirmed the stop (its reap is pending), else ''."""
    note = device_turns.stop_note(job)
    return f"\n\n{note}" if note else ""


def _others_note(job) -> str:
    """``还有 N 件事在做。`` after a stopped turn's text when its stop counted other tracks of the butler's still going
    (app/task_controls.py ``cancel_reply_job_from_card``: the 停止 button, the 派发卡's, the stop word), else ''."""
    others = getattr(job, "stop_others", 0)
    return f"还有 {others} 件事在做。" if isinstance(others, int) and others > 0 else ""


def _turn_from_exception(exc, job, settling) -> dict:
    """The TurnResult fields of a turn the exception ``exc`` ended (its native session is never resumed then):
    a timeout fails it; a SIGTERM before the backend finished (``settling`` False) leaves it interrupted, whatever
    the backend raised as it stopped; a stop cancels it, before the backend finished whatever it raised; anything else
    fails it, its type named."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return {"status": "failed", "status_message": "任务超时",
                "final_text": worded(f"任务 #{job.job_id} 超时未完成，可在本话题{retry_hint()} 重试。", job),
                "outcome": ExecutionOutcome("timed_out", "timeout", cleanup_confirmed=True, protection_confirmed=True)}
    if job.interrupted and not settling:
        return {"status": "interrupted"}
    if isinstance(exc, device_turns.DeviceLost):
        return {"status": "interrupted"}
    if isinstance(exc, device_turns.DeviceGone):
        text = device_restarted(str(exc))
        return {"status": "failed", "status_message": text, "final_text": worded(f"任务 #{job.job_id}：{text}", job)}
    stopped = getattr(job, "cancel_event", None) is not None and job.cancel_event.is_set()
    if isinstance(exc, JobCancelled) or (stopped and not settling):
        # A stop before the backend finished cancels the turn whatever the backend raised as it stopped (its process
        # may have been stopped from outside, app/task_controls.py hard_stop_later). Like a finished card since P1: no "直接回复本话题即可继续" (repo review U10).
        if getattr(job, "cancel_requested_by", "") == RECALLED:
            return {"status": "cancelled", "status_message": "原消息已撤回，任务已停止",
                    "final_text": stopped_sentence(job.job_id) + worded(RECALLED_NOTE, job) + _stop_note(job)}
        return {"status": "cancelled", "status_message": "用户停止了任务",
                "final_text": stopped_sentence(job.job_id) + worded(STOPPED_NOTE, job) + _others_note(job) + _stop_note(job)}
    name = type(exc).__name__
    return {"status": "failed", "status_message": "任务异常（" + name + "）",
            "final_text": f"任务 #{job.job_id} 处理出错（{name}），未满足结果发布条件。"}


def _run_turn(job, ctx, *, harness, runtime, cards, sessions, runs, record_job_state, send_text, capabilities,
              revision, session_id):
    """The turn on the backend, settled (``settle_turn``) or ended by an exception (``_turn_from_exception``), its
    native session protected unless settling did it and its activity monitor stopped. (turn, the workspace's diff
    snapshot from before it, None when it did not get that far)."""
    prefix = harness.spec.idempotency_prefix
    progress = TurnProgress(job, ctx, record_job_state=record_job_state)
    turn = TurnResult()
    snapshot = None
    snapshot_box: list[Any] = [None]
    snapshot_thread: threading.Thread | None = None
    activity = None
    settling = False  # The backend finished: a SIGTERM no longer interrupts the turn (``finished_before``).
    result = None  # The backend's result, once it returned: a stopped turn's outcome says whether its session is kept.
    try:
        if job.cancel_event.is_set():
            raise JobCancelled("任务已在执行前停止")
        # Launch git baseline snapshot on a background thread concurrently with progress/monitor startup
        # (never delays 执行中), and join right before _generate_reply so the workspace baseline is captured
        # strictly before any backend tool can modify files.
        # Skip git baseline scan for remote devices, butler/project-lead dispatch turns, and read-only consult/diagnose turns.
        skip_diff = (
            bool(getattr(ctx, "device", ""))
            or traits(getattr(job, "topic_id", "") or ctx.topic_id, getattr(job, "chat_id", "")).own_turn
            or getattr(ctx, "options", {}).get(TOOL_LIMIT) in (CONSULT, LEAD, LOOK, READ)
            or bool(getattr(job, "read_only", False))
            or bool(turn_source.behavior(job).read_only)
        )
        if not skip_diff:
            def _capture_snapshot() -> None:
                try:
                    snapshot_box[0] = capture_job_diff_snapshot(ctx.workdir)
                except Exception as exc:  # noqa: BLE001 - diff snapshot is best-effort
                    runtime.log(f"diff snapshot failed: {type(exc).__name__}")
            snapshot_thread = threading.Thread(target=_capture_snapshot, daemon=True, name="job-diff-snapshot")
            snapshot_thread.start()
        progress(PROGRESS_START, True)
        timing.mark("progress")
        activity = _task_monitor(ctx, job, cards=cards, runtime=runtime, record_job_state=record_job_state,
                                 send_text=send_text, prefix=prefix,
                                 starting=harness.spec.prompt_agent_name if capabilities.model_requests else "")
        job.activity_monitor = activity
        activity.start()
        timing.mark("monitor")
        if snapshot_thread is not None:
            snapshot_thread.join(timeout=30.0)
            snapshot = snapshot_box[0]
            snapshot_thread = None
        timing.mark("snapshot")
        lead_400_rebuilds = 0
        lead_400_rebuilt_from = ""
        harness_name = getattr(getattr(harness, "spec", None), "name", "")
        lead_topic = is_lead(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", ""), getattr(job, "chat_id", ""))
        result = _generate_reply(ctx, job, session_id, progress, runs=runs, record_job_state=record_job_state)
        while (
            _is_bare_400_exhausted(result)
            and lead_topic
            and (harness_name or getattr(job, "result_backend", "")) == "agy"
            and bool(session_id)
            and not (job.cancel_event.is_set() or getattr(job, "interrupted", False))
        ):
            if lead_400_rebuilds >= MAX_LEAD_400_IN_TURN_REBUILDS:
                break
            if (
                _has_emitted_tool_event(job, result)
                or getattr(result, "public_reply", None) is not None
                or getattr(job, "verified_reply", None) is not None
            ):
                runtime.log(
                    f"lead bare_400 in-turn rebuild skipped job=#{job.job_id} topic={job.topic_id[:12]}: "
                    "tool events already emitted; deferring to cross-turn prev_failed"
                )
                break
            old_sid = session_id
            sessions.finalize_session_from_worker(
                ctx, job, session_id, getattr(result, "session_id", None), revision,
                allow_resume=False, clear_pointer=True,
            )
            revision, session_id = sessions.capture_session(ctx)
            if session_id == old_sid and callable(getattr(sessions, "clear_session", None)):
                with runtime.session_lock:
                    cleared = sessions.clear_session(ctx, revision, session_id)
                if cleared:
                    revision, session_id = sessions.capture_session(ctx)
            if session_id is not None:
                runtime.log(
                    f"lead bare_400 in-turn rebuild skipped job=#{job.job_id} topic={job.topic_id[:12]}: "
                    "session pointer changed concurrently"
                )
                break
            lead_400_rebuilds += 1
            lead_400_rebuilt_from = old_sid
            job.session_id = None
            job.session_touched = False
            job.session_dropped = False
            job.session_dropped_untouched = False
            job.native_session_claims = set()
            job.verified_reply = None
            job.verified_result_key = ""
            runtime.log(
                f"lead bare_400 in-turn rebuild job=#{job.job_id} topic={job.topic_id[:12]} "
                f"old_session={old_sid} attempt={lead_400_rebuilds}/{MAX_LEAD_400_IN_TURN_REBUILDS}"
            )
            _record_job_fields(
                ctx, job, runtime,
                session_rebuild_reason="prev_failed",
                lead_400_rebuild={"mode": "in_turn", "old_session_id": old_sid, "attempt": lead_400_rebuilds},
            )
            bridge_note = getattr(runs, "_bridge_note", None)
            if callable(bridge_note):
                try:
                    bridge_note(
                        ctx, job, "bridge-lead-400-rebuild",
                        "Antigravity 连续两次 400，已清理损坏会话并按全量状态包重建新会话重试（1/1）",
                    )
                except Exception as exc:  # noqa: BLE001 - note failure never blocks rebuild
                    runtime.log(f"lead bare_400 rebuild note failed: {type(exc).__name__}")
            job.lead_reuse_receipts = True
            try:
                result = _generate_reply(ctx, job, None, progress, runs=runs, record_job_state=record_job_state)
            finally:
                job.lead_reuse_receipts = False
        if _is_bare_400_exhausted(result):
            extra_fields: dict[str, Any] = {"bare_400_exhausted": True}
            if lead_400_rebuilds > 0:
                extra_fields["lead_400_rebuild"] = {
                    "mode": "in_turn",
                    "old_session_id": lead_400_rebuilt_from,
                    "attempt": lead_400_rebuilds,
                    "recovered": False,
                }
            _record_job_fields(ctx, job, runtime, **extra_fields)
        elif lead_400_rebuilds > 0:
            recovered = not getattr(result, "is_error", False)
            rebuild_meta: dict[str, Any] = {
                "mode": "in_turn",
                "old_session_id": lead_400_rebuilt_from,
                "attempt": lead_400_rebuilds,
                "recovered": recovered,
            }
            if getattr(result, "session_id", None):
                rebuild_meta["new_session_id"] = result.session_id
            _record_job_fields(ctx, job, runtime, lead_400_rebuild=rebuild_meta)
            runtime.log(
                f"lead bare_400 in-turn rebuild finished job=#{job.job_id} topic={job.topic_id[:12]} "
                f"recovered={recovered} new_session={getattr(result, 'session_id', None) or '-'}"
            )
        if job.interrupted and not finished_before(result):
            raise JobCancelled("任务进程收到 SIGTERM")
        device_turns.verdict(job)  # A device that stayed away or lost the task: interrupted, or failed (DeviceLost, DeviceGone).
        settling = True
        if activity is not None:
            activity.mark_settling()
        settle_turn(turn, result, ctx, job, sessions=sessions, session_id=session_id, revision=revision,
                    runtime=runtime, prefix=prefix)
        if job.cancel_event.is_set() and turn.final_text:
            turn.final_text += _stop_note(job)  # A stop the device has not confirmed yet (its reap is pending).
    except Exception as exc:  # noqa: BLE001 - isolate backend and delivery failures per job.
        turn.allow_resume = False
        for name, value in _turn_from_exception(exc, job, settling).items():
            setattr(turn, name, value)
        if turn.status == "failed" and getattr(ctx, "state_dir", None):
            try:
                err_code = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "server_fault"
                availability.observe(ctx, harness.spec.name, job.model, status="failed", error=err_code)
            except OSError:
                runtime.log("backend availability observation could not be saved")
        if not isinstance(exc, (subprocess.TimeoutExpired, JobCancelled)):
            # A backend stopped under a SIGTERM may fail in its own way.
            runtime.log(f"interrupted job #{job.job_id} ended in {type(exc).__name__}" if turn.status == "interrupted"
                        else turn.status_message)
            # Where it came from: else a task failing at its start says only "任务异常（RuntimeError）".
            runtime.log(failure_trace(exc, job))
    finally:
        if not turn.session_finalized:
            try:
                entered_sid = None if getattr(job, "session_dropped", False) else session_id
                untouched = (
                    getattr(job, "session_touched", True) is False
                    and (not getattr(job, "session_dropped", False) or getattr(job, "session_dropped_untouched", False))
                    and job.native_session_claims <= ({entered_sid} if entered_sid else set())
                )
                if untouched:
                    sessions.finalize_session_from_worker(
                        ctx, job, session_id, None, revision, allow_resume=True, clear_pointer=False
                    )
                elif (turn.status == "cancelled"
                      and sessions.keeps(ctx, job, getattr(result, "outcome", None), entered_sid, job.session_id) is True
                      and sessions.keep_session_from_worker(ctx, job, session_id, job.session_id, revision) is True):
                    # The owner stopped the turn: its session stays where the Harness resumes it (resume_interrupted).
                    turn.session_kept = True
                    turn.final_text += worded(STOPPED_KEPT_NOTE, job)
                else:
                    sessions.finalize_session_from_worker(ctx, job, session_id, job.session_id, revision, allow_resume=False)
            except Exception as exc:
                runtime.log("session protection failed: " + type(exc).__name__)
        if snapshot_thread is not None:
            snapshot_thread.join(timeout=30.0)
            snapshot = snapshot_box[0]
        if activity is not None:
            activity.stop()
    return turn, snapshot


def finalize_turn_trace(ctx, job, *, stopped: bool = False, log=None, close_updates: bool = False) -> dict | None:
    """Close ``job.tool_trace`` and persist its final snapshot regardless of whether a Feishu task card exists.

    Cardless turns (project leads, fast butler turns, pure-web turns, silent wake-ups) never reach
    ``Cards.finalize_trace``; running this on the worker's settlement path keeps the trace on disk closed with
    ``ended_at`` set and no step stuck in ``running``. Never raises so turn delivery is unaffected.
    """
    snapshot = None
    trace = getattr(job, "tool_trace", None)
    if trace is not None:
        try:
            with job.trace_lock:
                trace.finish(stopped)
                snapshot = copy.deepcopy(trace.snapshot())
                step_count = trace.work_step_count()
                next_seq = getattr(job, "trace_disk_seq", None)
                if isinstance(next_seq, int):
                    job.trace_disk_seq = next_seq + 1
                    cur_seq = job.trace_disk_seq
                else:
                    cur_seq = None
            key = job_key(job.message_id, job.job_id)
            disk_lock = getattr(job, "trace_disk_lock", None)
            with (disk_lock if disk_lock is not None else contextlib.nullcontext()):
                save_trace(ctx.state_dir, key, snapshot)
                if getattr(job, "trace_step_count", None) != step_count:
                    job.trace_step_count = step_count
                    upsert_job_record(ctx.state_dir, key, tool_step_count=step_count)
                if cur_seq is not None and isinstance(getattr(job, "trace_disk_written_seq", None), int):
                    if cur_seq > job.trace_disk_written_seq:
                        job.trace_disk_written_seq = cur_seq
                    job.trace_disk_saved_at = time.monotonic()
        except Exception as exc:  # noqa: BLE001 - trace persistence must never block turn delivery
            if log is not None:
                log(f"final trace save failed job=#{job.job_id}: {type(exc).__name__}: {exc}")
    if close_updates:
        updates = getattr(job, "trace_card_updates", None)
        if updates is not None and callable(getattr(updates, "close", None)):
            try:
                updates.close()
            except Exception as exc:  # noqa: BLE001 - best-effort queue shutdown
                if log is not None:
                    log(f"trace queue close failed job=#{job.job_id}: {type(exc).__name__}: {exc}")
    return snapshot


def quick_answer(turn) -> bool:
    """Whether ``turn`` ended as a quick answer (追问只发答案卡, docs/cards.md): done, with its saved, authorized reply
    (rule 5), all of it: a topic's follow-up whose card is still held back then sends only its answer card."""
    outcome = getattr(turn, "verified_outcome", None)
    return (turn.status == "done" and turn.verified_delivery is not None
            and getattr(outcome, "status", "") == "completed")


def _deliver_turn(job, ctx, turn, snapshot, *, harness, runtime, messenger, cards, artifacts, questions, steering,
                  record_job_state, send_text, capabilities):
    """The ended turn's outcome atop its card, its automatic retry planned, its result delivered (TurnDelivery)
    and, once it is out, the supplements the backend never read marked so."""
    # The outcome replaces 执行中 at the top at once; preparing the result (a diff takes seconds) left
    # the top blank until the answer appeared lower down. The execution ended here: the status line's 用时 is the
    # answer card's and the relay's (core/metrics.py run_seconds; TurnDelivery.deliver's mark keeps this one).
    mark(job, 'execution_finished')
    if quick_held(job) and not quick_answer(turn):
        # A topic's follow-up whose card is still held back (app/cards.py Cards.reveal) that did not just answer: its
        # card goes out now, and its failure, stop or question is said there as on any task card.
        cards.reveal_held(ctx, job, "ended")
    show_outcome(cards, ctx, job, turn.status, runtime)
    # Close and persist the trace on disk before TurnDelivery records terminal status, so cardless turns
    # (project leads, fast butler replies, pure-web and silent wake-ups) never leave running steps on disk.
    timing.cancel_phase(job, "trace_start")
    finalize_turn_trace(ctx, job, stopped=turn.status == "cancelled", log=runtime.log)
    timing.cancel_phase(job, "trace")

    retry = _sym("auto_retry").plan(harness, ctx, job, turn)
    delivery = TurnDelivery(job, ctx, turn, prefix=harness.spec.idempotency_prefix, cards=cards, runtime=runtime,
                            artifacts=artifacts, questions=questions, steering=steering,
                            record_job_state=record_job_state, send_text=send_text, retry=retry,
                            relay=functools.partial(_sym("butler_relay").after_turn, messenger=messenger, profile=ctx.profile,
                                                    voice=harness.voice),
                            react=functools.partial(butler_reactions.finish, messenger, ctx.profile, log=runtime.log),
                            ledger=track_digest.record)
    try:
        delivery.deliver(snapshot)
        butler_reply.react_end(delivery)  # A quiet butler turn: OnIt on the owner's message becomes its end (D1).
    finally:
        updates = getattr(job, "trace_card_updates", None)
        if updates is not None and callable(getattr(updates, "close", None)):
            try:
                timing.cancel_phase(job, "queue_start")
                updates.close()
                timing.cancel_phase(job, "queue")
            except Exception as exc:  # noqa: BLE001 - best-effort trace worker shutdown
                runtime.log(f"trace queue close failed job=#{job.job_id}: {type(exc).__name__}")
        job.supplements_listed = delivery.listed  # Those still held at its end too (settle_held_at_end).
        if capabilities.steer_reads:  # After the result: the scan never holds it back.
            try:
                # The turn is over: Claude reads nothing more. Supplements its card listed get no line of their own.
                steering.end_unread_steers(ctx, job, listed=delivery.listed)
            except Exception as exc:  # noqa: BLE001 - only the receipts stay as they were
                runtime.log(f"unread supplements not marked: {type(exc).__name__}")
