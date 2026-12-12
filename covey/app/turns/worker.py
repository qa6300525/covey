"""Ordinary topic-job execution and local records: ``process_bridge_reply_job`` runs a turn, settles how it ended
(app/turns/turn_settle.py) and hands its result to ``TurnDelivery`` (app/turns/turn_delivery.py: the task card, the topic, question
forms, the card's closing state)."""
from __future__ import annotations

from covey.core.trace import task_trace
from covey.core.turn_words import SEED_NEXT, device_restarted, retry_hint, stop_line

import contextlib
import dataclasses
import datetime as _dt
import functools
import json
import subprocess
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

from covey.core.diff import capture_job_diff_snapshot
from covey.core.harness import JobCancelled, backend_capabilities, normalize_run_result
from covey.core.saved_results import reruns_after_withdrawal, observe_verified_reply
from covey.app.nodes import devices as device_turns
from covey.core.jobs import (DEVICE_LOST_STATUS, checkpoint_file, RECALLED, SIGTERM_STATUS, context_for_job, job_key,
                             owner_stopped, quick_held, topic_job_records)
from covey.core.progress import turn_seconds
from covey.core import browser_client, fact_check, loop_guard, timing, topic_repos, turn_source
from covey.core.limit_reset import is_session_unresumable
from covey.core.result import ExecutionOutcome
from covey.core.metrics import mark, mark_first_output
from covey.core.longtask import SEED_PHASE, TaskMonitor
from covey.core.status_line import STARTING
from covey.cards.review import stopped_sentence
from covey.core.state import write_json
from covey.core.logs import append_private_text
from covey.core.butler import worded
from covey.app import butler_reactions
from covey.app.channels.plain_presenter import TypingPulse, is_external_channel, resolve_plain_channel
from covey.app.panels import bg_commands, quota_return, revisits
from covey.app.turns import auto_retry, context_summary, live, policy_retry, repos_turn, saved_send
from covey.app.butler import butler_relay, butler_reply, butler_tracks, track_digest, unstick
from covey.app.project import project_lead
from covey.app.memory import rules_sent
from covey.app.turns.turn_delivery import TurnDelivery, show_outcome
from covey.app.turns.browser_waits import BrowserWaits
from covey.app.turns.turn_images import TurnImages
from covey.app.turns.turn_settle import TurnResult, settle_turn

PROGRESS_START = "正在处理本轮消息"
STOPPED_NOTE = "已保存的结果和记录保留在本话题。"  # After "任务 #N 已停止。" (stopped_sentence).
RECALLED_NOTE = "你撤回了这条消息，任务随之停下。" + STOPPED_NOTE  # A stop by the recall (app/steer/source_watch.py).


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
        rendered_event = format_received_progress_event(event, time.time())
        append_private_text(self.ctx.history_path.parent / "job-progress.jsonl", json.dumps(
            {"job_id": self.job.job_id, "message_id": self.job.message_id, "event": rendered_event}, ensure_ascii=False) + "\n")
        if not self.job.cancel_event.is_set():
            # Stopping, the record keeps the stop's status and words (``keep_stop``), not the backend's last event.
            self.record_job_state(self.ctx, self.job, "running", event)
        if self.job.progress and not self.job.progress_body_cleared:
            # The queued text leaves the body with the first status line write (Cards.update_card_activity),
            # in one call: the backend starts without waiting for it (S33: 3 s), and 执行中 does not
            # come a call later (S34: 2 s). A streamed answer replaces it first.
            self.job.progress_body_cleared = self.job.body_clear_pending = True


def _start_turn(ctx, job, *, sessions, runtime, record_job_state):
    """Mark the job started: the topic's native session pointer, a run id, an empty checkpoint and a
    trace (every backend reports structured events). Returns (revision, session_id) of the session."""
    runtime.log(f"starting reply job #{job.job_id} message_id={job.message_id}")
    timing.mark("started")
    record_job_state(ctx, job, "running", "后台 worker 已开始处理")
    revision, session_id = sessions.capture_session(ctx)
    # A project's lead leaves compaction to its Harness CLI like an ordinary topic and rebuilds after 24h idle or a model change.
    revision, session_id = project_lead.settle_session(ctx, job, sessions, runtime, revision, session_id)
    # A track of the butler goes on in a session kept for a reply to its answer, or forks again past it (app/butler/butler_tracks.py).
    revision, session_id = butler_tracks.settle_session(ctx, job, sessions, runtime, revision, session_id)
    # A conversation goes on only on the account it began on: that account out, a new one with a handoff (T1208).
    if session_id:
        revision, session_id = sessions.relay(ctx, job, revision, session_id)
    job.session_id = session_id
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


def _task_monitor(ctx, job, *, cards, runtime, record_job_state, send_text, prefix, starting="", interaction=None):
    """The job's activity monitor (not started): the card's activity line, the job record, and the
    long-task questions it sends to the topic. ``starting``: the backend's name, when it says when
    its first model call starts (``model_requests``). ``interaction``: the Harness's app/clicks/interaction.py Interaction, for
    the reminder of a turn that asked for a revisit and runs on (app/panels/revisits.py Linger); None: no reminder."""
    # The images the task lists to show at once (app/turns/turn_images.py), in the voice of its task card's writer.
    messenger = getattr(cards, "messenger", None)
    images = (TurnImages(ctx, job, messenger=messenger, voice=cards.voice, log=runtime.log,
                         access=getattr(runtime, "access", None))
              if messenger is not None and getattr(cards, "voice", None) is not None else None)
    lingering = revisits.linger(ctx, job, interaction, runtime.log)
    # 请人接手提醒 (app/turns/browser_waits.py): the topic's page of the 常驻浏览器 waiting for the owner, told in its thread.
    # The card's preview is written in one place (``preview``): 等你 while a model's question or the page waits.
    said = {"phase": "", "asking": False}  # What the monitor last said.

    def shown():
        return cards.show_running_summary(ctx, job, said["phase"], said["asking"] or bool(waits is not None and waits.on))

    def preview(phase, asking):
        said["phase"], said["asking"] = phase, asking
        return shown()

    waits = (BrowserWaits(ctx, job, images=images, log=runtime.log, waiting=lambda on: shown())
             if images is not None and browser_client.takes_tools(ctx) else None)

    def watch(facts):
        unstick.check(ctx, job, facts, reply=_waiting_line(cards), log=runtime.log)
        if lingering is not None:
            lingering.check(facts)
        if waits is not None:
            waits.check()

    return TaskMonitor(job, Path(job.checkpoint_path),
        lambda content: cards.update_card_activity(ctx, job, content),
        lambda **fields: record_job_state(ctx, job, "running", "任务执行中", **fields),
        lambda text, key: send_text(ctx, job.chat_id, text, f"{prefix}-question-{job.message_id}-{key}"),
        runtime.log, lambda: cards.leave_streaming(ctx, job),
        starting=STARTING.format(starting) if starting else "",
        state=preview,
        images=images, history=_earlier_turns(ctx, job, runtime.log),
        stuck=(lambda on: cards.show_stuck(ctx, job, on)) if callable(getattr(cards, "show_stuck", None)) else None,
        watch=watch)


def _waiting_line(cards):
    """``reply(ctx, chat_id, message_id, text)`` for app/butler/unstick.py: a line under a message that waits behind a quiet
    butler turn, in the voice of the task card's writer; None without a messenger."""
    messenger, voice = getattr(cards, "messenger", None), getattr(cards, "voice", None)
    if messenger is None or voice is None:
        return None
    return lambda ctx, chat_id, mid, text: messenger.reply(dataclasses.replace(ctx, reply_to_message_id=mid), chat_id, text,
                                                           voice.key("hung-wait", mid), voice=voice)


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


NON_UNRESUMABLE_CODES = frozenset({
    "cancelled", "rate_limited", "quota_exhausted", "authentication_error", "policy_refusal",
    "policy_fallback", "server_fault", "timeout", "background_timeout", "workdir_missing", "read_only_refused",
})


def _should_reopen_unresumable(job, session_id, result) -> bool:
    """Whether a failed resumed turn hit a high-confidence unresumable native session with zero side effects."""
    if not session_id or getattr(job, "session_relay", None) or not result.is_error or result.public_reply is not None:
        return False
    if job.cancel_event.is_set() or job.interrupted or getattr(job.tool_trace, "total", 0) > 0:
        return False
    outcome = result.outcome
    if outcome is not None and outcome.error_code in NON_UNRESUMABLE_CODES:
        return False
    words = " ".join(filter(None, (
        getattr(result, "backend_said", ""),
        getattr(result, "failure_detail", ""),
        getattr(result, "text", ""),
    )))
    return is_session_unresumable(words)


def _generate_reply(ctx, job, session_id, progress, *, runs, record_job_state):
    """Run the turn on the backend; its first output is recorded once, every event goes to ``progress``. Not once
    the turn is stopping: then no backend starts and nothing says it does (JobCancelled)."""
    stop_before_backend(job)
    mark(job, 'backend_requested')
    timing.mark('backend')
    job.tool_trace.started_at = job.timings['backend_requested']
    record_job_state(ctx, job, 'running', '正在启动后端')
    def backend_progress(event, force=False):
        if mark_first_output(job) and not job.cancel_event.is_set():
            record_job_state(ctx, job, 'running', '后端已输出首条进展')
        progress(event, force)
    return normalize_run_result(runs.generate_reply_for_worker(ctx, job, session_id, backend_progress))


def stop_before_backend(job) -> None:
    """JobCancelled when ``job`` is stopping (its ``cancel_event``: the stop button, a recall, a SIGTERM, the Bridge's
    hung or loop stop), checked at each step before its backend starts. A stop clicked during the diff snapshot (git
    over the topic's repositories, 10 s on the network disk) once still started the backend 5 s later."""
    if job.cancel_event.is_set():
        raise JobCancelled("任务已在执行前停止")


def keep_stop(record_job_state):
    """``record_job_state`` for a turn's own writes: once its stop was asked (app/clicks/task_controls.py, which records
    cancel_requested and sets ``cancel_requested_at``), a "running" write keeps cancel_requested, which nothing goes
    back from (core/statuses.py JOB_TRANSITIONS), and its other fields still go in (the delivery's 正在发送本轮结果
    with the stopped turn's text). Written as "running", the record refused it whole and logged an illegal transition.
    A SIGTERM's or the Bridge's own stop records nothing of its own: their "running" writes stay as they are."""
    def record(ctx, job, status, *args, **fields):
        if status == "running" and job.cancel_requested_at and job.cancel_event.is_set():
            status = "cancel_requested"
        return record_job_state(ctx, job, status, *args, **fields)
    return record


def finished_before(result) -> bool:
    """The backend completed the turn before a SIGTERM reached it: the result stands and is delivered."""
    return result.outcome is not None and result.outcome.status == "completed"


def leave_interrupted(ctx, job, *, harness, runtime, record_job_state) -> None:
    """A turn a SIGTERM ended before its backend finished (``job.interrupted``, app/turns/runner.py): no outcome,
    result or notice. Its candidate reply is withdrawn, as when the model goes on after one, so 检查并继续
    may run the task again. The record stays running and the card as it is: once this process exits the
    Bridge marks the job interrupted and shows its recovery card, as for a runner that died
    (app/turns/detached.py ``finish_detached``, or ``recover_stale_jobs`` when the next Bridge starts)."""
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
    record_job_state = keep_stop(record_job_state)
    if job.kind != "chat":
        record_job_state(ctx, job, "cancelled", "旧的专用任务类型已移除，不再执行")
        return
    refused = (turn_source.refusal(job, capabilities=backend_capabilities(getattr(harness, "backend", None), ctx))
               if turn_source.of(job) is not None else "")
    if refused:
        # Its Bridge ran the same check before the handoff (app/turns/job_dispatch.py refuse_source); this runner's release
        # checks again what it runs itself: neither side runs a source it does not know as the owner's message.
        job.cancelled_before_start = True
        record_job_state(ctx, job, "cancelled", refused)
        runtime.log(f"turn source refused job=#{job.job_id} kind={turn_source.kind(job)}")
        return
    with job.execution_lock:
        if job.cancelled_before_start:
            return
        job.execution_started = True
    access = getattr(runtime, 'access', None)
    external = bool(is_external_channel(job, ctx))
    plain_route = resolve_plain_channel(runtime, job, ctx)
    feishu_ok = (not external) and (True if access is None or not hasattr(access, 'feishu_deliverable')
                                    else access.feishu_deliverable(job.chat_id))
    if feishu_ok and butler_reactions.needs_begin(job):
        butler_reactions.begin(messenger, ctx.state_dir, ctx.profile, job, runtime.log)  # 排队中 off, OnIt on (多路并行).
    capabilities = backend_capabilities(getattr(harness, "backend", None), ctx)
    revision, session_id = _start_turn(ctx, job, sessions=sessions, runtime=runtime, record_job_state=record_job_state)
    timing.mark("turn")
    typing_ctx = TypingPulse(plain_route[0], plain_route[1]) if plain_route is not None else contextlib.nullcontext()
    with typing_ctx:
        turn, snapshot = _run_turn(job, ctx, harness=harness, runtime=runtime, cards=cards, sessions=sessions, runs=runs,
                                   record_job_state=record_job_state, send_text=send_text, capabilities=capabilities,
                                   revision=revision, session_id=session_id)
    # What the turn's session now has of the rules and of a lead's pack: only after a turn that ended well (app/memory/rules_sent.py).
    rules_sent.settle(ctx, job, turn.status, runtime.log)
    if turn.status in ("done", "waiting_user"):
        context_summary.settle(ctx, job, harness, runtime.log)
        fact_check.settle(ctx, job, turn.final_text, runtime.log)  # What the reply names, looked at without a model.
        project_lead.pack_settle(ctx, job, runtime.log)
    if turn.status != "waiting_user":  # A track of the butler keeps its session a while, or forgets it (app/butler/butler_tracks.py).
        butler_tracks.release_pointer(ctx, job, harness, runtime, status=turn.status)
    if turn.status == "interrupted":
        settle_repos(ctx, job, runtime)
        leave_interrupted(ctx, job, harness=harness, runtime=runtime, record_job_state=record_job_state)
        return
    _deliver_turn(job, ctx, turn, snapshot, harness=harness, runtime=runtime, messenger=messenger, cards=cards,
                  artifacts=artifacts, questions=questions, steering=steering, record_job_state=record_job_state,
                  send_text=send_text, capabilities=capabilities)
    runtime.log(f"finished reply job #{job.job_id}")


def settle_repos(ctx, job, runtime, *, later=False, stopped=False):
    """Once the turn has ended, before its result is recorded and sent (the topic's next turn may start as soon as it
    is): the repositories it used into its topic, and the repo map (app/turns/repos_turn.py ``settle``), then the devices it
    used (``settle_devices``; ``stopped``: the owner stopped the turn): at once, or with ``later`` by the function
    returned, called once the answer is out (``noted_later``). A failure here is logged and changes nothing of the turn."""
    task_dir = topic_repos.task_dir_of(ctx.state_dir, job)
    notes = []
    try:
        notes.append(repos_turn.settle(ctx, job, task_dir, later=later))
    except Exception as exc:  # noqa: BLE001 - the turn is over; only its repositories stay as they were
        runtime.log(f"repositories of job #{job.job_id} not settled: {type(exc).__name__}")
    try:
        notes.append(repos_turn.settle_devices(ctx, job, task_dir, later=later, stopped=stopped, log=runtime.log))
    except Exception as exc:  # noqa: BLE001 - the turn is over; only its devices' record stays as it was
        runtime.log(f"devices of job #{job.job_id} not settled: {type(exc).__name__}")
    notes = [note for note in notes if note is not None]
    if not notes:
        return None
    if len(notes) == 1:
        return notes[0]

    def both() -> None:  # Each on its own: a failed reap leaves the repo map noted, and the other way round.
        for note in notes:
            noted_later(note, job, runtime)
    return both


def noted_later(note, job, runtime) -> None:
    """``settle_repos``'s ``later`` function, after the answer is out; never raises."""
    if note is None:
        return
    try:
        note()
    except Exception as exc:  # noqa: BLE001 - only the repo map's last use stays as it was
        runtime.log(f"repo map of job #{job.job_id} not noted: {type(exc).__name__}")


def _write_repos(ctx, job) -> list:
    """(name, directory) of each repository ``job``'s topic writes to: the diff's other snapshots (core/diff.py)."""
    try:
        return repos_turn.write_dirs(ctx, job)
    except Exception:  # noqa: BLE001 - no other snapshots: the turn runs as before
        return []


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
    (app/clicks/task_controls.py ``cancel_reply_job_from_card``: the 停止 button, the 派发卡's, the stop word), else ''."""
    others = getattr(job, "stop_others", 0)
    return f"还有 {others} 件事在做。" if isinstance(others, int) and others > 0 else ""


def _turn_from_exception(exc, job, settling) -> dict:
    """The TurnResult fields of a turn the exception ``exc`` ended (its native session is never resumed then):
    a timeout fails it; a SIGTERM before the backend finished (``settling`` False) leaves it interrupted, whatever
    the backend raised as it stopped; a stop cancels it, before the backend finished whatever it raised; anything else
    fails it, its type named."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return {"status": "failed", "status_message": "任务超时",
                "final_text": worded(f"任务 #{job.job_id} 超时未完成，可在本话题{retry_hint()} 重试。", job)}
    if job.interrupted and not settling:
        return {"status": "interrupted"}
    if isinstance(exc, device_turns.DeviceLost):
        return {"status": "interrupted"}
    if isinstance(exc, device_turns.DeviceGone):
        text = device_restarted(str(exc))
        return {"status": "failed", "status_message": text, "final_text": worded(f"任务 #{job.job_id}：{text}", job)}
    stopped = getattr(job, "cancel_event", None) is not None and job.cancel_event.is_set()
    if getattr(job, "hung_stop", None) and (isinstance(exc, JobCancelled) or (stopped and not settling)):
        # Stopped by the Bridge, not the owner: its model request hung while his next words waited (app/butler/unstick.py).
        text = unstick.stopped_text(job)
        return {"status": "failed", "status_message": unstick.HUNG_STATUS,
                "final_text": worded(f"任务 #{job.job_id}：{text}", job)}
    if getattr(job, "loop_stop", None) and (isinstance(exc, JobCancelled) or (stopped and not settling)):
        # Stopped by the Bridge, not the owner: rapid auto-compactions or repeated identical failed steps (core/loop_guard.py).
        text = loop_guard.stopped_text(job)
        return {"status": "failed", "status_message": loop_guard.LOOP_STATUS,
                "final_text": worded(f"任务 #{job.job_id}：{text}", job),
                "outcome": ExecutionOutcome("failed", "runaway_loop"),
                "failure_detail": str(job.loop_stop.get("detail") or "")}
    if isinstance(exc, JobCancelled) or (stopped and not settling):
        # A stop before the backend finished cancels the turn whatever the backend raised as it stopped (its process
        # may have been stopped from outside, app/clicks/task_controls.py hard_stop_later). Like a finished card since P1: no "直接回复本话题即可继续" (repo review U10).
        if getattr(job, "cancel_requested_by", "") == RECALLED:
            return {"status": "cancelled", "status_message": "原消息已撤回，任务已停止",
                    "final_text": stopped_sentence(job.job_id) + worded(RECALLED_NOTE, job) + _stop_note(job)}
        return {"status": "cancelled", "status_message": stop_line(getattr(job, "cancel_requested_by", ""),
                                                                    getattr(job, "cancel_why", "")),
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
    activity = None
    watch = None
    settling = False  # The backend finished: a SIGTERM no longer interrupts the turn (``finished_before``).
    try:
        stop_before_backend(job)
        progress(PROGRESS_START, True)
        timing.mark("progress")
        activity = _task_monitor(ctx, job, cards=cards, runtime=runtime, record_job_state=record_job_state,
                                 send_text=send_text, prefix=prefix,
                                 starting=harness.spec.prompt_agent_name if capabilities.model_requests else "",
                                 interaction=getattr(runs, "interaction", None))
        job.activity_monitor = activity
        activity.start()
        watch = live.watch_checkpoint(ctx, job)  # Its checkpoint to the Bridge as it changes, with the 本机实时通道 on.
        timing.mark("monitor")
        # After the monitor starts: 执行中 does not wait for git (0.2-0.35 s, S34); the backend does.
        # A device's directory is not on this machine: git here would answer "no changes" (also skips finalize_job_diff).
        stop_before_backend(job)
        taken = None if getattr(ctx, "device", "") else capture_job_diff_snapshot(
            ctx.workdir, repos=_write_repos(ctx, job), stop=job.cancel_event)
        timing.mark("snapshot")
        # Stopped meanwhile: the backend never runs, so there is no diff to make (its git calls would only slow the stop).
        stop_before_backend(job)
        snapshot = taken
        result = _generate_reply(ctx, job, session_id, progress, runs=runs, record_job_state=record_job_state)
        if _should_reopen_unresumable(job, session_id, result):
            old_sid = session_id
            runtime.log(f"native session unresumable job=#{job.job_id} sid={old_sid}: reopening fresh with summary")
            sessions.finalize_session_from_worker(ctx, job, old_sid, result.session_id, revision,
                                                  allow_resume=False, clear_pointer=True)
            revision, session_id = sessions.capture_session(ctx)
            job.native_session_claims = set()
            job.session_id = session_id
            job.verified_reply = None
            job.verified_result_key = ""
            job.session_relay = {"from": old_sid, "why": "原原生会话已不可续接", "mode": "unresumable"}
            progress("原会话已不可续接，正在携带简明摘要新开一轮继续处理", True)
            result = _generate_reply(ctx, job, None, progress, runs=runs, record_job_state=record_job_state)
        if job.interrupted and not finished_before(result):
            raise JobCancelled("任务进程收到 SIGTERM")
        device_turns.verdict(job)  # A device that stayed away or lost the task: interrupted, or failed (DeviceLost, DeviceGone).
        settling = True
        settle_turn(turn, result, ctx, job, sessions=sessions, session_id=session_id, revision=revision,
                    runtime=runtime, prefix=prefix)
        if job.cancel_event.is_set() and turn.final_text:
            turn.final_text += _stop_note(job)  # A stop the device has not confirmed yet (its reap is pending).
    except Exception as exc:  # noqa: BLE001 - isolate backend and delivery failures per job.
        turn.allow_resume = False
        for name, value in _turn_from_exception(exc, job, settling).items():
            setattr(turn, name, value)
        if (turn.status == "cancelled" and turn.final_text and owner_stopped(job)
                and not getattr(job, "hung_stop", None) and not getattr(job, "loop_stop", None)):
            bg_note = bg_commands.remaining_stop_note(
                ctx.state_dir, job.topic_id, topic_repos.task_dir_of(ctx.state_dir, job))
            if bg_note:
                turn.final_text += bg_note
        if not isinstance(exc, (subprocess.TimeoutExpired, JobCancelled)):
            # A backend stopped under a SIGTERM may fail in its own way.
            runtime.log(f"interrupted job #{job.job_id} ended in {type(exc).__name__}" if turn.status == "interrupted"
                        else turn.status_message)
            # Where it came from: else a task failing at its start says only "任务异常（RuntimeError）".
            runtime.log(failure_trace(exc, job))
    finally:
        if not turn.session_finalized:
            try:
                sessions.finalize_session_from_worker(ctx, job, session_id, job.session_id, revision, allow_resume=False)
            except Exception as exc:
                runtime.log("session protection failed: " + type(exc).__name__)
        if activity is not None:
            activity.stop()
        if watch is not None:
            watch.stop()
    return turn, snapshot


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
    access = getattr(runtime, 'access', None)
    external = bool(is_external_channel(job, ctx))
    feishu_ok = (not external) and (True if access is None or not hasattr(access, 'feishu_deliverable')
                                    else access.feishu_deliverable(job.chat_id))
    if feishu_ok and quick_held(job) and not quick_answer(turn):
        # A topic's follow-up whose card is still held back (app/clicks/cards.py Cards.reveal) that did not just answer: its
        # card goes out now, and its failure, stop or question is said there as on any task card.
        cards.reveal_held(ctx, job, "ended")
    if feishu_ok:
        show_outcome(cards, ctx, job, turn.status, runtime)
    # After the outcome is up, before the job is recorded finished.
    later = settle_repos(ctx, job, runtime, later=True, stopped=turn.status == "cancelled")

    try:
        retry, capped = auto_retry.plan_and_cap(harness, ctx, job, turn)
        quota_return.register(ctx, job, turn, retry)  # A spent quota too far off to wait for: told of when it is back.
        promised = None
        try:
            # A refusal of cyber or bio: one retry on an older model, said in the stopped turn's text (app/turns/policy_retry.py).
            promised = policy_retry.at_stop(ctx, job, turn)
        except (OSError, ValueError) as exc:
            runtime.log(f"policy retry of job #{job.job_id} not scheduled: {type(exc).__name__}")
        delivery = TurnDelivery(job, ctx, turn, prefix=harness.spec.idempotency_prefix, cards=cards, runtime=runtime,
                                artifacts=artifacts, questions=questions, steering=steering,
                                record_job_state=record_job_state, send_text=send_text, retry=retry, capped=capped,
                                relay=functools.partial(butler_relay.after_turn, messenger=messenger, profile=ctx.profile,
                                                        voice=harness.voice),
                                react=functools.partial(butler_reactions.finish, messenger, ctx.profile, log=runtime.log),
                                ledger=track_digest.record, retry_promised=promised is not None)
    except BaseException:
        noted_later(later, job, runtime)  # Nothing goes out after all: the repo map is noted now.
        raise
    try:
        delivery.deliver(snapshot)
        if feishu_ok:
            butler_reply.react_end(delivery)  # A quiet butler turn: OnIt on the owner's message becomes its end (D1).
        else:
            saved_send.settle_plain_reaction(
                runtime, ctx, job, status=turn.status, refused=delivery.refused(),
            )
    finally:
        noted_later(later, job, runtime)  # The repo map's file lock after the answer card, not before it.
        job.supplements_listed = delivery.listed  # Those still held at its end too (settle_held_at_end).
        if capabilities.steer_reads:  # After the result: the scan never holds it back.
            try:
                # The turn is over: Claude reads nothing more. Supplements its card listed get no line of their own.
                steering.end_unread_steers(ctx, job, listed=delivery.listed)
            except Exception as exc:  # noqa: BLE001 - only the receipts stay as they were
                runtime.log(f"unread supplements not marked: {type(exc).__name__}")
