#!/usr/bin/env python3
"""Shared durable job-state helpers for the Feishu bridge scripts."""

from __future__ import annotations

import json
import re
import threading
import time
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

from covey.core import file_cache, limits, look
from covey.core.state import ensure_private_dir, utc_now_iso, write_json
from covey.core.locks import resource_lock
from covey.core.metrics import durations
from covey.core.statuses import ENDED, NOT_ENDED, OPEN_QUESTIONS, RUNNING, merge_job_record
from covey.core.store import directory_store, transition_question

JOB_STOP_ACTION_KIND = "bridge_job_stop"
# A stop's ``by`` (the click's value) when the owner recalled the message the task came from (app/steer/source_watch.py):
# its record's cancel_requested_by and the wording of its card say that instead of a click.
RECALLED = "recall"
# A stop's source when someone other than the owner clicked 停止 on the task's card or its 派发卡 in an open group
# (app/access.py is_owner; app/clicks/task_controls.py): not his stop, so 停住了 (core/look.py OWNER_STOPS). The record
# keeps who clicked as ``cancel_requested_by_id``.
MEMBER = "member"
# Timing stages (core/metrics.py) marked once a backend was asked to run the job.
RUN_STAGES = ("backend_requested", "backend_started")


@dataclass
class RunState:
    """Ephemeral controls are never serialized into durable job records."""
    backend_control: Any = field(default=None, repr=False)
    trace_lock: Any = field(default_factory=threading.RLock, repr=False)
    answer_finalized: bool = False


EXTRA = {"extra": True}


def _state(default=None, *, factory=None):
    """State a job gains while it is queued, run and shown, declared so no reader needs a default.
    Before it was declared it was set ad hoc, so handoff and queued files carry it in "extras", and
    only once it differs from this default (`app.detached.dump_job`)."""
    if factory is not None:
        return field(default_factory=factory, init=False, repr=False, metadata=EXTRA)
    return field(default=default, init=False, repr=False, metadata=EXTRA)


@dataclass
class BridgeReplyJob:
    runtime: RunState = field(default_factory=RunState, init=False, repr=False)
    job_id: int
    user_text: str
    chat_id: str
    message_id: str
    timeout: int
    model: str = ""
    effort: str = ""
    prompt_text: str | None = None
    kind: str = "chat"
    workspace_name: str | None = None
    workdir: Path | None = None
    history_path: Path | None = None
    session_path: Path | None = None
    sessions_dir: Path | None = None
    session_id: str | None = None
    diff_artifact_path: str = ""
    diff_json_path: str = ""
    # Archived pre-polish reply path and polish flag (app/turns/reply_polish.py); saved only when set.
    raw_reply_artifact_path: str = _state("")
    polished_reply: bool = _state(False)
    recent_questions: list[str] = field(default_factory=list)
    # History as seen at enqueue time. The worker must build prompts from this
    # snapshot, not from a fresh read: with a queue backlog, re-reading would
    # leak later messages into an earlier job's prompt.
    history_snapshot: list[dict[str, Any]] | None = None
    progress: Any | None = None
    stream_replacements: int = 0
    last_card_error: str = ""
    cancel_event: threading.Event = field(default_factory=threading.Event, repr=False)
    cancel_requested_at: str = ""
    cancel_requested_by: str = ""
    # The open_id of the group member whose click stopped it (``cancel_requested_by`` MEMBER); '' for any other stop.
    # Saved, and in a record, only when set: an older release reads it as nothing.
    cancel_requested_by_id: str = _state("")
    # Why whoever stopped it said they did (a project lead's project_topic_stop, the butler's topic_stop: their ``why``),
    # one line; '' when they said nothing. Saved, and in a record, only when set, as the stopper's id is.
    cancel_why: str = _state("")
    # How many other tracks of the butler's went on when the stop came (app/clicks/task_controls.py): the stopped text says it.
    stop_others: int = _state(0)
    topic_id: str = ""
    reply_to_message_id: str = ""
    checkpoint_path: str = ""
    recovery_context: dict | None = None
    auto_retry: int = 0  # The n-th automatic retry after a rate limit in a chain (app/turns/auto_retry.py); 0 for others.
    auto_continue: int = 0  # The same after an incomplete turn; the chain carries both counts.
    auto_resume: int = 0  # The same after a restart interrupted the turn (auto_retry.RESTARTED).
    # The same after a passing server fault (auto_retry.SERVER_FAULT), and the automatic retries in a row at a limit's reset
    # that made no progress (auto_retry.MAX_IDLE). Declared state: an older release's job files and runners leave them alone.
    auto_fault: int = _state(0)
    auto_idle: int = _state(0)
    auto_quota: int = _state(0)  # The same after a spent quota retried at its reset (auto_retry.QUOTA).
    # The whole chain's rate-limit and server-fault retries so far, which nothing starts over, and when the first was
    # planned (auto_retry.CHAIN_RETRIES, CHAIN_SECONDS). Declared state too; a retry's record gets them when it is queued.
    auto_total: int = _state(0)
    auto_since: float = _state(0.0)
    backend_process: Any = field(default=None, repr=False)
    execution_lock: Any = field(default_factory=threading.Lock, repr=False)
    execution_started: bool = False
    cancelled_before_start: bool = False
    model_settings_snapshot: bool = False
    harness_id: str = ""
    binding_revision: int = 0
    timings: dict = field(default_factory=dict)
    title: str = ""  # Card title when the request text is not a good one (an answer carrying its questions).
    # Bound when the queued card is created; never retarget an old card to an older task.
    # None is a legacy/unbound job; 0 means there was no preceding task.
    steer_target_job_id: int | None = None
    # Cross-channel reply routing metadata for external plain-text channels; saved only when non-empty.
    reply_channel: str = _state("")
    reply_account: str = _state("")
    reply_chat_id: str = _state("")
    reply_peer_id: str = _state("")
    raw_message_id: str = _state("")
    # Persisted polished reply text and source fingerprint so out-of-process redelivery preserves polish.
    polished_final_text: str = _state("")
    polished_source_fingerprint: str = _state("")
    # The device the job runs on and the directory on it (core/devices.py; BridgeContext has the same two): '' on this
    # machine. Saved, and in a record, only when set, so a record without them reads as before and an old release
    # reading one that has them fails on the stand-in ``workdir`` (which never exists) rather than running here.
    device: str = _state("")
    remote_workdir: str = _state("")
    # Submission and execution.
    harness_capabilities: Any = _state()
    bridge_run_id: str | None = _state()
    detached_run_dir: Any = _state()
    early_runner: Any = _state()  # Started before its handoff (app/turns/detached.py prestart_runner); never saved.
    runner_relaunched: bool = _state(False)
    # Not before this time.time() (core/scheduler.py): a butler turn waiting for the owner's words
    # (app/butler/butler.py). Never saved: a restart starts it.
    start_held_until: float = _state(0.0)
    # The owner's words that joined such a turn's request while it waited (app/steer/steering.py merge_before_start), one
    # per line: its "你问" block shows them, not the forward or link that started it (app/turns/answer_cards.py asked).
    asked_text: str = _state("")
    # A butler turn of the 话题区 layout whose card is held back until it has run butler.CARD_AFTER seconds
    # (core/placement.py Row.quiet; app/clicks/cards.py Cards.reveal), a project's lead's for good (Row.task_card); False once
    # it has one, or for any other job. Saved: the task runner sends the card.
    card_deferred: bool = _state(False)
    # The 专项卡 a project's lead's held card replies to, in that card's thread, once the task runner sends it for a turn the
    # owner is in (COVEY_LEAD_THREAD, core/placement.py thread_card; app/clicks/task_card.py card_target). '' for every other job.
    card_reply_to: str = _state("")
    # A topic's follow-up whose card is held back as well (app/submission.py quick_hold, docs/cards.md 追问只发答案卡):
    # until it has run this many seconds, made its first step or asks (app/clicks/cards.py Cards.reveal); one that answers
    # before sends only its answer card (``quick_held``). 0 for every other job (a held butler turn waits
    # butler.CARD_AFTER). Saved, with card_deferred: the task runner sends the card.
    card_after: float = _state(0.0)
    # The owner's message a retry or resume of such a turn reacts on and links in its 你问 block (app/clicks/task_controls.py
    # requeue): its own message id is the retry's, not a Feishu one. '' for every other job. Saved: its task runner reacts.
    reaction_message: str = _state("")
    # The message a topic's turn answers when its card is not under it (a reply quoting a relay or a question card's copy at
    # the chat's top level, 引用直达; app/butler_reactions.py top_message): its reactions say how the turn stands. Kept by
    # a retry, a requeued supplement, an answer's continuation and a held note's turn of that message. '' for every other
    # job (the butler's reactions go by ``reaction_message``). Saved, and in a record, only when set: its task runner
    # reacts; an older release reads it as nothing.
    top_message: str = _state("")
    # A retry on an older model after an official safety refusal (app/turns/policy_retry.py): {"of": the refused job's key,
    # "category", "model"}; its subagents run on that model too (context_for_job), and it never retries again. {} for
    # every other job. Saved: its task runner reads it.
    policy_retry: dict = _state(factory=dict)
    # 轮次来源 (core/turn_source.py): what started the turn, written by the Bridge only; {} for every job of the owner's,
    # the butler's and the Bridge's own as before (LEGACY). Saved, and in a record, only when set: a job of a source this
    # release does not run is never run as the owner's message (app/turns/job_dispatch.py, app/turns/worker.py).
    turn_source: dict = _state(factory=dict)
    # Structured handoff metadata written on butler/lead/handover/talk dispatches (write-only; existing readers stay as-is).
    handoff: dict = _state(factory=dict)
    # Persistent room-routing handoff reference ({kind, from_room, to_room, from_job_key?, source_message_id?}) synced to turns.data.
    handoff_ref: dict = _state(factory=dict)
    # Project id frozen at enqueue time ("" for independent/butler turns; None on legacy records without a snapshot).
    turn_project_key: str | None = _state(None)
    interrupted: bool = _state(False)  # Its task runner took a SIGTERM (app/turns/runner.py interrupt), not a stop.
    result_backend: str = _state("")
    last_backend_control: Any = _state()
    backend_retry: dict = _state(factory=dict)
    # The backend's command waits for a free seat at its gateway (core/protocol.py queue_note): the status line's.
    backend_queue: dict = _state(factory=dict)
    # What the link to the device says of this turn's process (core/device_link.py details(): state, seconds down, the
    # patience, ...), read by the activity monitor each tick (core/longtask.py) and saved in the record only for a turn on
    # a device (as ``device_state``). {} on this machine.
    device_state: dict = _state(factory=dict)
    # The turn's progress as the activity monitor last worked it out (core/progress.py progress, with ``at`` its time),
    # for 任务详情 (cards/streaming.py progress_lines). {} before its first tick.
    turn_progress: dict = _state(factory=dict)
    native_session_claims: set = _state(factory=set)
    # The topic's conversation this turn did not go on with, its account being out ({"from", "why"}; app/turns/sessions.py
    # relay): the turn starts a new one, handed what the topic did. {} when it goes on as usual.
    session_relay: dict = _state(factory=dict)
    verified_reply: Any = _state()
    verified_result_key: str | None = _state()
    # Questions.
    native_question_active: bool = _state(False)
    native_question_deferred: bool = _state(False)
    paused_question_delivery: Any = _state()
    checkpoint_question_deferred: bool = _state(False)
    checkpoint_question_error: str = _state("")
    checkpoint_question_registration_pending: bool = _state(False)
    # The turn's card was sent back to it once (core/question_gate.py): {"reasons", "how"} (app/turns/question_bounce.py,
    # app/questions/native_questions.py); {} while it was not.
    question_bounce: dict = _state(factory=dict)
    fresh_session: bool = _state(False)  # The turn started a new native session (app/turns/runs.py generate_reply_for_worker).
    # Supplements held until the task can take them.
    held_lock: Any = _state(factory=threading.RLock)
    held_steers: dict = _state(factory=dict)
    # The task card did not go out (app/clicks/cards.py create_streaming_reply): its task sends it again while it runs
    # (Cards.resend_missing), ``card_resends`` times so far, not before ``card_resend_after`` (time.monotonic()).
    card_missing: bool = _state(False)
    card_resends: int = _state(0)
    card_resend_after: float = _state(0.0)
    # A stopped or refused butler turn's card listed its supplements (app/butler/butler_reply.py show_dropped).
    supplements_listed: bool = _state(False)
    # The butler turn's tool reminder the Bridge sends on a Harness that does not send its own (app/clicks/interaction.py
    # ``count_for_nudge``, W2-A): {"seen": the main task's tool step ids counted, "calls": those not the Bridge's,
    # "sent": True once sent}. Not saved: the process that holds the backend counts its own events.
    tool_nudge: dict = _state(factory=dict)
    # 同时做几件事: the family's other tasks under way when this butler turn started, [[number, request], ...] (app/butler/butler.py
    # ``note_alongside``, saved on the record too), for the line under its answer card's row (cards/ui.py alongside_line).
    parallel_with: list = _state(factory=list)
    held_thread: Any = _state()
    steer_forms: list = _state(factory=list)
    # The task card and its process view.
    topic_label: str = _state("")
    model_label: str = _state("")  # The model as the model selects name it (Claude · Sonnet 5.5); "" when not listed.
    # Who speaks on a slim task card, its first row (app/clicks/cards.py speaker_facts): {"who", "avatar"}; None for any other.
    card_speaker: dict | None = _state()
    card_updates: Any = _state()
    progress_body_cleared: bool = _state(False)
    body_clear_pending: bool = _state(False)  # The first status line write clears the body too (Cards).
    action_controls_removed: bool = _state(False)
    artifact_controls_attached: bool = _state(False)
    topic_controls_attached: bool = _state(False)  # 换配置 and 回退 (app/launch/switch_handoff.py).
    switch_controls_attached: bool = _state(False)
    export_controls_attached: bool = _state(False)
    interactive_card_id: str | None = _state()
    interactive_elements: set = _state(factory=set)
    activity_monitor: Any = _state()
    tool_trace: Any = _state()
    agents: dict = _state(factory=dict)
    trace_card_updates: Any = _state()
    trace_step_count: int | None = _state()
    trace_rendered_card: Any = _state()
    trace_rendered_panel: Any = _state()
    # Who sent the message that started it (the owner or a group member); "" for any other job.
    sender_id: str = ""
    # The work mode it was submitted with (core/defaults.WORK_MODES); "" for the default, as before modes.
    work_mode: str = ""

    @property
    def backend_control(self):
        return self.runtime.backend_control

    @backend_control.setter
    def backend_control(self, value):
        self.runtime.backend_control = value

    @property
    def trace_lock(self):
        return self.runtime.trace_lock

    @trace_lock.setter
    def trace_lock(self, value):
        self.runtime.trace_lock = value

    @property
    def answer_finalized(self):
        return self.runtime.answer_finalized

    @answer_finalized.setter
    def answer_finalized(self, value):
        self.runtime.answer_finalized = value


def carry_device(job, ctx):
    """``job`` runs where ``ctx`` does: its device and the directory on it (nothing for a context on this machine, so a
    job there is built, saved and read as before devices existed). Returns ``job``."""
    if getattr(ctx, "device", ""):
        job.device, job.remote_workdir = ctx.device, ctx.remote_workdir
    return job


def context_for_job(ctx, job):
    """The context ``job`` runs and reports in: its topic, workspace, session files and the model
    settings it was submitted with, over the Harness's base ``ctx``."""
    return dataclasses.replace(
        ctx,
        model=job.model if job.model_settings_snapshot else (job.model or ctx.model),
        effort=job.effort if job.model_settings_snapshot or job.model else ctx.effort,
        work_mode=job.work_mode if job.model_settings_snapshot or job.model else ctx.work_mode,
        topic_id=job.topic_id,
        reply_to_message_id=job.reply_to_message_id,
        workspace_name=job.workspace_name or ctx.workspace_name,
        workdir=job.workdir or ctx.workdir,
        **({"device": getattr(job, "device", ""), "remote_workdir": getattr(job, "remote_workdir", "")}
           if job.workdir else {}),
        history_path=job.history_path or ctx.history_path,
        session_path=job.session_path or ctx.session_path,
        sessions_dir=job.sessions_dir or ctx.sessions_dir,
        **({"channel": job.reply_channel} if getattr(job, "reply_channel", "") else {}),
        **({"account_id": job.reply_account} if getattr(job, "reply_account", "") else {}),
        options=_job_options(ctx, job),
    )


def _job_options(ctx, job):
    options = ctx.options
    if job.topic_id and job.binding_revision:
        # Controls drawn for this job (换配置, a question's card) name the binding it ran under,
        # not the app's default revision 1, which a switched topic would refuse as stale.
        options = {**options, "binding_revision": job.binding_revision}
    model = (getattr(job, "policy_retry", None) or {}).get("model")
    if model:
        # A retry after a safety refusal: its subagents run on its older model, not CLAUDE_CODE_SUBAGENT_MODEL's.
        options = {**options, "subagent_model": model}
    if getattr(job, "raw_message_id", ""):
        options = {**options, "raw_message_id": job.raw_message_id}
    return options


def saved_job(record, chat_id, topic_id, reply_to_message_id, **fields):
    """The finished job of `record`, rebuilt only to redeliver what it saved; it never runs."""
    job = BridgeReplyJob(job_id=record["job_id"], user_text="", chat_id=chat_id, message_id=record["key"], timeout=0,
                         topic_id=topic_id, reply_to_message_id=reply_to_message_id)
    for ch_field in ("reply_channel", "reply_account", "reply_chat_id", "reply_peer_id", "raw_message_id"):
        if record.get(ch_field):
            setattr(job, ch_field, str(record[ch_field]))
    for name, value in fields.items():
        setattr(job, name, value)
    return job


def safe_slug(value: str, fallback: str = "job") -> str:
    slug = re.sub(r"[^A-Za-z0-9_.-]", "-", value).strip(".-")
    return (slug or fallback)[:140]


def _lock_for_path(path: Path) -> threading.RLock:
    return resource_lock("record", path.absolute())


_MADE_FOLDERS = set()  # The jobs folders this process made sure of (``jobs_dir``).


def jobs_dir(state_dir: Path) -> Path:
    """<state>/jobs, made (private, 0700) the first time this process reads or writes the records, not with a mkdir and a chmod
    on the network disk every time. Reads did that about a hundred times a second for the web page's quick look (2026-12-01),
    and each record write did it twice: the chmod waits for the folder's lock, which a listing of its 14,000 records holds for
    seconds (2026-12-12: marking the answered task continued took 33 s). A record written after the folder was removed makes
    it again (core/state.py write_private_text ``remake``, the lock's folder in core/locks.py)."""
    path = state_dir / "jobs"
    if path not in _MADE_FOLDERS:
        ensure_private_dir(path)
        _MADE_FOLDERS.add(path)
    return path


def records_dir(state_dir: Path) -> Path:
    """<state>/jobs for a read of the records: ``jobs_dir``, by the name its readers use."""
    return jobs_dir(state_dir)


def job_key(message_id: str, job_id: int | str) -> str:
    return safe_slug(message_id or str(job_id))


def job_stop_action_value(job: Any) -> dict[str, str]:
    return {
        "kind": JOB_STOP_ACTION_KIND,
        "job_id": str(getattr(job, "job_id", "") or ""),
        "message_id": str(getattr(job, "message_id", "") or ""),
    }


# Who asked a job to stop, kept as its record's ``cancel_requested_by`` (core/look.py OWNER_STOPS reads it): the
# owner's click on its card ("card"), his stop word to the butler, his stop on the web page or on a project's card, his
# recall of the task's message (RECALLED); a group member's click on its card (MEMBER); a project's lead or its budget
# guard; 代答 stopping a batch it replaces.
STOP_SOURCES = frozenset({"card", "word", "web", "project", "lead", "guard", "proxy", RECALLED, MEMBER})


def owner_stopped(record) -> bool:
    """Whether ``record`` (a job record or a job) was stopped by the owner himself: its ``cancel_requested_by`` is one of
    his (his card's 停止 "card"; his stop word, said to the butler or by the butler for him, ``by`` "word", which a
    stopped topic's question records also carry as ``cancel_reason`` "butler_stop"; his stop on the web page "web", on a
    project's card "project", his recall of the task's message "recall"), or it has none and was taken out of the queue or merged into a running task as a
    supplement (``never_started``, ``merged_into_job_id``: only his click or his message does that). A group member's
    click (MEMBER), the lead's, the guard's and 代答's stops (STOP_SOURCES), the Bridge's own (a timeout, a failure, an
    interruption: none named) and a record that says nothing are not. The one reading of who stopped a task
    (core/look.py OWNER_STOPS is its table): the butler's relay of a stop (app/butler/butler_relay.py) and the stop
    notices share it. Never raises."""
    if not isinstance(record, dict):
        record = {key: getattr(record, key, "") for key in ("cancel_requested_by", "cancel_reason", "never_started",
                                                            "merged_into_job_id")}
    if record.get("cancel_reason") == "butler_stop":
        return True  # The butler stopped it for the owner, on his word.
    return look.owner_stopped(record) is True


def parse_job_stop_action_value(raw: Any) -> dict[str, str] | None:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict) or raw.get("kind") != JOB_STOP_ACTION_KIND:
        return None
    job_id = str(raw.get("job_id") or "").strip()
    message_id = str(raw.get("message_id") or "").strip()
    if not job_id.isdigit() or int(job_id) <= 0:
        return None
    if len(message_id) > 180:
        return None
    action = {"kind": JOB_STOP_ACTION_KIND, "job_id": job_id, "message_id": message_id}
    others = str(raw.get("others") or "").strip()
    if others.isdigit() and int(others) > 0:
        action["others"] = others  # A stop word of the butler's tracks: how many other tracks are still going.
    if raw.get("by") in STOP_SOURCES:
        action["by"] = raw["by"]  # Who stopped it, when not a click on the task card (STOP_SOURCES).
    why = " ".join(str(raw.get("why") or "").split())
    if len(why) > limits.STOP_WHY_CHARS:
        why = why[:limits.STOP_WHY_CHARS - 1] + "…"
    if why:
        action["why"] = why  # Why it was stopped, as the lead's or the butler's stop said (ReplyJob.cancel_why).
    if raw.get("guess") == "1":
        action["guess"] = "1"  # A stop word that quoted no task: the newest was stopped (app/butler/butler_tracks.py).
    return action


def job_file(state_dir: Path, key: str) -> Path:
    """Where ``key``'s record is, computed only; ``job_path`` also creates jobs/ (private) for a writer."""
    return Path(state_dir) / "jobs" / f"{safe_slug(key)}.json"


def job_path(state_dir: Path, key: str) -> Path:
    jobs_dir(state_dir)
    return job_file(state_dir, key)


def checkpoint_file(state_dir, key: str) -> Path:
    """The checkpoint file of the task ``key`` (its job key): ``<state>/checkpoints/<key>.json``, where app/turns/worker.py seeds it at the
    turn's start and a lead's ``project_ask`` (app/project/project_tools.py) writes its questions."""
    return Path(state_dir) / "checkpoints" / (str(key) + ".json")


def read_job_record(path: Path, archived: bool = True) -> dict[str, Any] | None:
    """The record in ``path``, None when it is not there or not a JSON object. A jobs/ record that is not there is looked for
    in the archive (core/job_archive.py, 按月归档) unless ``archived`` is False: a writer's read, which puts it back first."""
    if archived:
        cached = file_cache.read_object_cached(path, copy_result=True)
        if cached:
            return cached
        if file_cache.stamp(path) is None:
            from covey.core import job_archive
            return job_archive.read_archived(path)
    try:
        text = file_cache.retry_transient(lambda: path.read_text(encoding="utf-8"))
        payload = json.loads(text)
    except FileNotFoundError:
        if not archived:
            return None
        from covey.core import job_archive
        return job_archive.read_archived(path)
    except (OSError, ValueError):  # Not JSON, or not UTF-8 (UnicodeDecodeError).
        return None
    return payload if isinstance(payload, dict) else None


def _current(state_dir: Path, key: str, path: Path) -> dict[str, Any] | None:
    """A writer's read of ``key``'s record, under its lock: an archived one is put back in jobs/ first (core/job_archive.py
    restore), so the write is to the record, never to a new one beside it with only the writer's fields."""
    current = read_job_record(path, archived=False)
    if current is None and not path.exists():
        from covey.core import job_archive
        if job_archive.restore(state_dir, path.name):
            current = read_job_record(path, archived=False)
    return current


def upsert_job_record(state_dir: Path, key: str, **fields: Any) -> dict[str, Any]:
    path = job_path(state_dir, key)
    with _lock_for_path(path):
        existing = _current(state_dir, key, path)
        current = existing or {}
        now = utc_now_iso()
        record = merge_job_record(current, {**fields, "key": key, "updated_at": now})
        rejected = (
            'status' in fields
            and bool(current.get('status'))
            and record.get('status') != fields['status']
            and not fields.get('policy_guard_finalized')
        )
        if 'timings' in fields and not rejected:
            record['timings'] = {**fields['timings'], **current.get('timings', {})}
            record['latency_ms'] = durations(record['timings'])
        record.setdefault("created_at", now)
        write_json(path, record, ensure_ascii=False, indent=2, sort_keys=True, trailing_newline=True)
    return record


# Fields no code reads back once a job has ended (S41): the history its prompt was built from (40% of
# jobs/ by bytes; read only from a record waiting for a workspace), its recent questions, its recovery audit;
# and fields no release writes or reads any more (none of the live releases names them),
# left by the diff documents, the topic-only recovery card, the narrative card's trial and an input-token note.
FINISHED_UNREAD_FIELDS = ("history_snapshot", "recent_questions", "recovery_audit", "diff_doc_error", "diff_doc_id",
                          "diff_doc_url", "diff_status", "topic_only", "card_style", "input_tokens_source")


def slim_finished_job_record(state_dir: Path, key: str) -> bool:
    """Drop FINISHED_UNREAD_FIELDS from the record of a job that has ended, under its lock. Not an
    update: updated_at and every other field stay as they were. Whether the record was rewritten."""
    path = job_path(state_dir, key)
    with _lock_for_path(path):
        current = read_job_record(path, archived=False)  # An archived record was slimmed before it went.
        if (current is None or not current.get("status") or current["status"] in NOT_ENDED
                or not any(name in current for name in FINISHED_UNREAD_FIELDS)):
            return False
        slim = {name: value for name, value in current.items() if name not in FINISHED_UNREAD_FIELDS}
        write_json(path, slim, ensure_ascii=False, indent=2, sort_keys=True, trailing_newline=True)
        return True


def housekeep_job_record(state_dir: Path, key: str, *, when: Any = None, restore: bool = True,
                         **fields: Any) -> dict[str, Any] | None:
    """The one write of a job record that is no move of the job: maintenance, the Bridge's bookkeeping (a card's sequence)
    and the closers that end what nobody acts on (a week-old wait, a frozen topic's). ``fields`` merged as
    ``upsert_job_record`` merges them (the status guard of merge_job_record, ``revision`` +1 for the readers keyed on it)
    under the record's lock, only while ``when(record)`` holds (None: always), but ``updated_at`` stays as it was: the 看板,
    手上的事, the web page's 30-day window and its order read it as the job's last move, and maintenance stamping it put 84
    month-old topics back on the page (2026-12-02 T1155). An archived record is put back first (core/job_archive.py
    restore, a rename: its times kept) unless ``restore`` is False; a record is never made here.
    The record written, None when there was none or ``when`` refused it (tests/test_business_times.py holds the
    background to it)."""
    path = job_path(state_dir, key)
    with _lock_for_path(path):
        current = _current(state_dir, key, path) if restore else read_job_record(path, archived=False)
        if current is None or (when is not None and not when(current)):
            return None
        record = merge_job_record(current, {**fields, "key": key})
        if "updated_at" in current:
            record["updated_at"] = current["updated_at"]
        write_json(path, record, ensure_ascii=False, indent=2, sort_keys=True, trailing_newline=True)
        return record


def repoint_job_checkpoint(state_dir: Path, key: str, checkpoint: Path) -> bool:
    """Point the record of ``key`` at its checkpoint's new file (maintenance gzipped it): ``housekeep_job_record``, so its
    updated_at stays (T1155). Not an archived one: maintenance compresses only those in jobs/. Whether the record was
    rewritten (False: no record)."""
    return housekeep_job_record(state_dir, key, restore=False, checkpoint_path=str(checkpoint)) is not None


def update_job_record_if(state_dir: Path, key: str, check: Any, **fields: Any) -> dict[str, Any] | None:
    """upsert_job_record only when ``check`` accepts the current record, under its lock: the
    updated record, or None when there is no record or ``check`` refused it."""
    path = job_path(state_dir, key)
    with _lock_for_path(path):
        current = _current(state_dir, key, path)
        if current is None or not check(current):
            return None
        return upsert_job_record(state_dir, key, **fields)


def transition_job_record(state_dir: Path, key: str, expected, **fields: Any) -> dict[str, Any] | None:
    """``upsert_job_record`` only while the record's status is one of ``expected``; None otherwise."""
    return update_job_record_if(state_dir, key, lambda current: current.get("status") in expected, **fields)


def record_bridge_job_state(
    *,
    state_dir: Path,
    backend: str,
    job: Any,
    status: str,
    status_message: str = "",
    workspace_name: str = "",
    workdir: Path | str | None = None,
    history_path: Path | str | None = None,
    session_path: Path | str | None = None,
    sessions_dir: Path | str | None = None,
    **fields: Any,
) -> None:
    progress = getattr(job, "progress", None)
    job_id = getattr(job, "job_id", "")
    message_id = str(getattr(job, "message_id", "") or "")
    payload: dict[str, Any] = {
        "timings": dict(getattr(job, 'timings', {})),
        "model": getattr(job, "model", ""),
        "effort": getattr(job, "effort", ""),
        "model_settings_snapshot": bool(getattr(job, "model_settings_snapshot", False)),
        "backend": backend,
        "harness_id": getattr(job, "harness_id", "") or backend,
        "binding_revision": getattr(job, "binding_revision", 0),
        "job_id": job_id,
        "message_id": message_id,
        "chat_id": str(getattr(job, "chat_id", "") or ""),
        "topic_id": getattr(job, "topic_id", ""),
        "reply_to_message_id": getattr(job, "reply_to_message_id", ""),
        "user_text": str(getattr(job, "user_text", "") or ""),
        "checkpoint_path": getattr(job, "checkpoint_path", ""),
        "recovery_context": getattr(job, "recovery_context", None),
        "prompt_text": str(getattr(job, "prompt_text", "") or ""),
        "steer_target_job_id": getattr(job, "steer_target_job_id", None),
        "kind": str(getattr(job, "kind", "") or "chat"),
        "workspace_name": str(getattr(job, "workspace_name", "") or workspace_name),
        "workdir": str(getattr(job, "workdir", None) or workdir or ""),
        "status": status,
        "status_message": status_message,
        "card_id": str(getattr(progress, "card_id", "") or "") if progress else "",
        "card_message_id": str(getattr(progress, "message_id", "") or "") if progress else "",
        "last_card_error": str(getattr(job, "last_card_error", "") or ""),
        "session_id": str(getattr(job, "session_id", "") or ""),
        "diff_artifact_path": str(getattr(job, "diff_artifact_path", "") or ""),
        "diff_json_path": str(getattr(job, "diff_json_path", "") or ""),
        "history_path": str(getattr(job, "history_path", None) or history_path or ""),
        "session_path": str(getattr(job, "session_path", None) or session_path or ""),
        "stream_replacements": int(getattr(job, "stream_replacements", 0) or 0),
        "cancel_requested_at": str(getattr(job, "cancel_requested_at", "") or ""),
        "cancel_requested_by": str(getattr(job, "cancel_requested_by", "") or ""),
    }
    if progress:
        # A running total over the job's cards; with no card left, the last saved total stays.
        payload["card_update_failures"] = int(getattr(progress, "failures_total", 0) or 0)
    recent_questions = getattr(job, "recent_questions", None)
    if recent_questions:
        payload["recent_questions"] = list(recent_questions)
    if getattr(job, "sender_id", ""):
        payload["sender_id"] = job.sender_id
    if getattr(job, "cancel_requested_by_id", ""):
        payload["cancel_requested_by_id"] = job.cancel_requested_by_id  # A group member's stop (MEMBER): who clicked.
    if getattr(job, "cancel_why", ""):
        payload["cancel_why"] = job.cancel_why  # Why the lead or the butler stopped it (core/look.py CHOSEN_STOPS reads who).
    if getattr(job, "work_mode", ""):
        payload["work_mode"] = job.work_mode
    if getattr(job, "device", ""):
        payload["device"], payload["remote_workdir"] = job.device, str(getattr(job, "remote_workdir", "") or "")
    if getattr(job, "policy_retry", None):
        payload["policy_retry"] = dict(job.policy_retry)  # Never retried again (app/turns/policy_retry.py eligible).
    if getattr(job, "turn_source", None):
        payload["turn_source"] = job.turn_source  # So does a record's reader (core/turn_source.py of).
    if getattr(job, "handoff", None):
        payload["handoff"] = dict(job.handoff)
    if getattr(job, "handoff_ref", None):
        payload["handoff_ref"] = dict(job.handoff_ref)
    if getattr(job, "turn_project_key", None) is not None:
        payload["turn_project_key"] = str(job.turn_project_key)
    if getattr(job, "top_message", ""):
        payload["top_message"] = job.top_message  # A retry and a recovery card react there (app/clicks/task_controls.py).
    if getattr(job, "raw_reply_artifact_path", ""):
        payload["raw_reply_artifact_path"] = str(job.raw_reply_artifact_path)
    if getattr(job, "polished_reply", False):
        payload["polished_reply"] = True
    if getattr(job, "polished_final_text", ""):
        payload["polished_final_text"] = str(job.polished_final_text)
    if getattr(job, "polished_source_fingerprint", ""):
        payload["polished_source_fingerprint"] = str(job.polished_source_fingerprint)
    for ch_field in ("reply_channel", "reply_account", "reply_chat_id", "reply_peer_id", "raw_message_id"):
        val = str(getattr(job, ch_field, "") or "").strip()
        if val:
            payload[ch_field] = val
    resolved_sessions_dir = getattr(job, "sessions_dir", None) or sessions_dir
    if resolved_sessions_dir:
        payload["sessions_dir"] = str(resolved_sessions_dir)
    if status == "cancelled" and getattr(job, "cancelled_before_start", False):
        payload["never_started"] = True  # Cancelled while queued, or merged into another task.
    payload.update(fields)
    upsert_job_record(state_dir, job_key(message_id, job_id), **payload)


def never_started(record: dict[str, Any]) -> bool:
    """A job no backend ran: a launch card's message (waiting, or closed without 开始任务), or one
    cancelled while queued or merged into another task as a supplement. Its ``backend`` is only the
    route it waited on (a launch card's is the default Harness), so per-backend counts of tasks and
    outcomes leave it out. The Bridge writes ``never_started`` when it closes such a job; an older
    record counts when it has no run stage, execution status or session."""
    if record.get("status") not in {"waiting_workspace", "cancelled"}:
        return False
    if record.get("never_started") is True:
        return True
    # A waiting launch card's record has no never_started yet (the Bridge writes it when it closes one), so it is
    # told by what it lacks, like a cancelled record closed before the field (c9b9e73).
    timings = record.get("timings")
    ran = isinstance(timings, dict) and any(stage in timings for stage in RUN_STAGES)
    return not (ran or record.get("execution_status") or record.get("session_id"))


def stopped_by_owner(records) -> dict[str, Any] | None:
    """The latest task of one topic's job ``records`` when the owner stopped it himself (``owner_stopped``), else None: the
    one reading of 用户停的话题, which nothing of the Bridge's or an agent's wakes on its own (T990: a project's lead hands it
    no work, app/project/project_tools.py project_topic_send; 协作 does not ask it, app/collab/collab_checks.py receiver_now; its 到点回来看
    does not fire, app/panels/revisits.py). Whoever started the task (the owner, the butler, a lead) does not matter, who stopped it
    does. The topic's tasks are those ended or being stopped that a backend ran, and those cancelled while queued that say
    who cancelled them (app/clicks/task_controls.py; an older record of one says nobody and is left out, as a launch card's and a
    supplement merged into a running task are). A 协作 ask runs in a channel of its own (core/collab.py channel_id), never
    among the topic's records."""
    tasks = []
    for record in records or ():
        if not isinstance(record, dict) or record.get("merged_into_job_id"):
            continue
        if record.get("status") not in ENDED and record.get("status") != "cancel_requested":
            continue
        if never_started(record) and not record.get("cancel_requested_by"):
            continue
        tasks.append(record)
    if not tasks:
        return None
    latest = max(tasks, key=lambda record: int(record.get("job_id") or 0) if str(record.get("job_id") or "").isdigit() else 0)
    return latest if latest.get("status") in ("cancelled", "cancel_requested") and owner_stopped(latest) else None


def newest_turn(records) -> dict[str, Any] | None:
    """The newest turn among one topic's job ``records`` (the largest job number), None for none. A message merged
    into the running turn as its supplement (``merged_into_job_id``, app/steer/steering.py) and a job the Bridge
    cancelled before any backend ran it (taken out of the queue, a launch card closed: ``never_started``) are records
    of the topic but no turn of it: numbered after the turn they went into or waited behind, they would speak for the
    topic (a turn waiting for the owner read as stopped). Only the field is read, as app/collab/collab_flow.py follow
    reads it: a stopped turn whose record has no run stage is still a turn. Who stopped the topic is
    ``stopped_by_owner``'s reading, not this one."""
    turns = [record for record in records or ()
             if not record.get("merged_into_job_id") and not record.get("never_started")]
    return max(turns, default=None,
               key=lambda record: int(record.get("job_id") or 0) if str(record.get("job_id") or "").isdigit() else 0)


def list_job_records(state_dir: Path, limit: int = 20) -> list[dict[str, Any]]:
    records = select_job_records(state_dir, None)
    return records[:limit] if limit > 0 else records


def select_job_records(state_dir: Path, where, *, log=None, narrow=None, readonly=False,
                       **filters) -> list[dict[str, Any]]:
    """The job records ``where(record)`` accepts (None: all), newest first as list_job_records orders
    them. ``where`` sees the cached record and must not change it; only the accepted ones are copied,
    so a loop that runs every few seconds does not copy all of them (live 774: ~0.3 s).
    A record ``where`` raises on is left out; ``log`` hears of it once (JsonDirectoryStore.query).
    ``filters`` narrow by indexed fields first (status=RUNNING): only those records are read. ``narrow`` also, by a
    test of the indexed and carried fields (core/store.py CARRIED: ``updated_at``) that ``where`` implies.
    ``readonly``: the cached records, not copies, for a caller that changes nothing in them (JsonDirectoryStore.query)."""
    records = [record for _, record in directory_store(jobs_dir(state_dir)).query(where, log=log, narrow=narrow,
                                                                                 readonly=readonly, **filters)]
    records.sort(key=lambda item: (str(item.get("updated_at") or item.get("created_at") or ""),
                                  int(item.get("job_id") or 0)), reverse=True)
    return records


def running_job_records(state_dir: Path) -> list[dict[str, Any]]:
    """The jobs in RUNNING, newest first; only those records are read (repo review R4: at start
    and in a deploy's status every record was, 2.6 s for 1185 on NFS)."""
    return select_job_records(state_dir, None, status=frozenset(RUNNING))


def max_job_id(state_dir: Path) -> int:
    """The largest job number of any record, 0 without one; from the index, no record is read. Archived ones count
    (core/job_archive.py): a number is never given twice."""
    from covey.core import job_archive
    return max(directory_store(jobs_dir(state_dir)).max_field("job_id"), job_archive.max_job_id(state_dir))


def topic_job_records(state_dir: Path, topic_id: str, readonly=False, **filters) -> list[dict[str, Any]]:
    """One topic's job records, narrowed by indexed fields (chat_id, job_id, status). Copies only
    those: a full list copies every record, about 0.3 s for the live 774. ``readonly``: the cached records, not
    copies, for a caller that changes nothing in them (JsonDirectoryStore.query)."""
    return [record for _, record in directory_store(jobs_dir(state_dir)).query(topic_id=topic_id, readonly=readonly,
                                                                               **filters)]


def topic_turns(state_dir: Path, topic_id: str, oldest_first: bool = False, **filters) -> Iterator[dict[str, Any]]:
    """Every job record of the topic ``topic_id``, in jobs/ or in the archive (core/job_archive.py), by job number, newest
    first (``oldest_first``: oldest first). jobs/ is as this process's store holds it, the archive as its manifests say; a
    record in both (moved back a moment ago) is taken from jobs/. A reader of a topic's earlier turns (the one before, the
    first one, the last of a session) uses this, not ``topic_job_records``: jobs/ alone lacks every turn of a topic quiet a
    month. ``filters``: fields the manifests keep too (chat_id, status, job_id), a value or a set of them. An archived record
    is read only when the iteration gets to it: ``next`` or ``islice`` over this reads no more of them than it takes."""
    from covey.core import job_archive
    if not topic_id:
        return
    hot = {path.name: record for path, record in directory_store(records_dir(state_dir)).query(topic_id=topic_id, **filters)}
    rows = [(job_archive.job_number(record), name, record) for name, record in hot.items()]
    rows += [row for row in job_archive.topic_entries(state_dir, topic_id, **filters) if row[1] not in hot]
    rows.sort(key=lambda row: row[0], reverse=not oldest_first)
    for _, name, held in rows:
        record = held if isinstance(held, dict) else job_archive.read_entry(state_dir, name, held)
        if record is not None:
            yield record


def topic_window(state_dir: Path, topic_id: str, **filters) -> list[dict[str, Any]]:
    """The topic's records the web page draws, oldest first: all jobs/ has of it, as the store keeps them (not copies: the caller
    changes nothing in them), and when that is fewer than job_archive.TURNS_KEPT, the newest archived ones up to that many, read
    where they are (core/job_archive.py). A topic back after a month has its earlier turns there: the page draws them with their
    records, none moved back for it. ``filters`` as for ``topic_turns``."""
    from covey.core import job_archive
    hot = {path.name: record for path, record in directory_store(records_dir(state_dir)).query(topic_id=topic_id, readonly=True,
                                                                                                **filters)}
    room = job_archive.TURNS_KEPT - len(hot)
    rows = sorted((row for row in job_archive.topic_entries(state_dir, topic_id, **filters) if row[1] not in hot),
                  key=lambda row: row[0], reverse=True)[:max(room, 0)]
    archived = [found for _, name, month in rows if (found := job_archive.read_entry(state_dir, name, month)) is not None]
    return sorted([*hot.values(), *archived], key=job_archive.job_number)


def find_job_record(state_dir: Path, ref: str) -> dict[str, Any] | None:
    ref = ref.strip()
    if not ref:
        return None
    normalized = ref[1:] if ref.startswith("#") else ref
    direct = read_job_record(job_file(state_dir, normalized))
    if direct and normalized in {str(direct.get("key", "")), str(direct.get("message_id", "")), str(direct.get("job_id", ""))}:
        return direct
    if normalized.isdigit():
        store = directory_store(jobs_dir(state_dir))
        records = store.query(job_id=int(normalized))
        if not records:
            records = store.query(job_id=normalized)
        if records:
            return records[0][1]
        from covey.core import job_archive
        return job_archive.find_by_number(state_dir, normalized)

    return None


# The status line a task runner leaves on a turn a SIGTERM ended (app/turns/worker.py leave_interrupted).
SIGTERM_STATUS = "任务进程收到 SIGTERM，后端已停止，等待标为中断"
# The same for a turn whose device stayed away past the patience (app/turns/worker.py leave_interrupted): ``interrupted_by`` becomes
# "device_lost", which app/turns/auto_retry.py does not continue by itself (the device may be gone for good).
DEVICE_LOST_STATUS = "设备失联超过耐心值，后端已放弃，等待标为中断"


def interrupted_fields(record: dict[str, Any], status_message: str, cause: str = "") -> dict[str, Any]:
    """The fields that mark ``record``, a job whose runner ended before it finished, interrupted. A runner
    may have ended while it sent "任务 #N 已停止": an older release read a SIGTERM (a container's
    shutdown sends every process one) as the stop button. That text is the Bridge's, not a result: it is
    dropped, so the recovery card offers 检查并继续 instead of 重新投递结果, which resent it and left the task
    stopped for good. Kept when the user did stop the task, or for an official refusal.
    ``cause``: "restart" (found unfinished when a Bridge started) or "sigterm" (its runner got one), the
    interruptions app/turns/auto_retry.py continues once by itself; "" for a runner that ended otherwise."""
    fields = {"status": "interrupted", "interrupted_at": utc_now_iso(), "status_message": status_message,
              **({"interrupted_by": cause} if cause else {})}
    if (record.get("execution_status") == "cancelled" and record.get("delivery_ok") is False
            and record.get("verified_reply_authorized") is not True and not record.get("cancel_requested_by")
            and not record.get("policy_stop") and not record.get("policy_guard_requested")):
        fields.update(final_text=None, delivery_ok=None)
    return fields


def settle_ended_job_questions(state_dir, job_record, *, reason="job_ended", keep_recoverable_checkpoint=True) -> list:
    """Close hanging pending or uncertain questions owned by a job that already reached an ended state.

    Preserves recoverable deferred checkpoint questions on ``failed`` jobs while redelivery can still
    re-open them; promotes ``uncertain`` answers whose continuation job already exists to ``answered``.
    """
    if not isinstance(job_record, dict) or job_record.get("status") not in ENDED:
        return []
    state = Path(state_dir)
    topic_id = job_record.get("topic_id")
    if not topic_id:
        return []
    status = job_record.get("status")
    recoverable_failed = (
        keep_recoverable_checkpoint
        and status == "failed"
        and not job_record.get("checkpoint_question_stopped")
        and job_record.get("delivery_error") != "audit_rejected"
        and not job_record.get("retried_by")
    )
    key, number = job_record.get("key"), job_record.get("job_id")
    rows = directory_store(state / "questions").query(topic_id=topic_id, status=OPEN_QUESTIONS)
    settled = []
    for path, row in rows:
        q_key = row.get("job_key")
        mine = (q_key == key) if (key and q_key) else (number is not None and row.get("job_id") == number)
        if not mine:
            continue
        qstatus = row.get("status", "pending")
        if qstatus == "submitting":
            continue
        if recoverable_failed and qstatus == "pending" and row.get("body_delivery_required") and row.get("display_pending"):
            continue
        if qstatus == "uncertain" and row.get("token"):
            queued = find_job_record(state, "answer-" + str(row["token"]))
            if queued:
                updated = transition_question(path, {"uncertain"}, status="answered", delivery_state="queued",
                                              continuation_job_id=queued.get("job_id"))
                if updated is not None:
                    settled.append(updated)
                continue
        updated = transition_question(path, {"pending", "uncertain"}, status="cancelled", cancel_reason=reason,
                                      cancelled_at=time.time())
        if updated is not None:
            settled.append(updated)
    return settled


def recover_stale_jobs(state_dir: Path, backend: str, keep=frozenset()) -> list[dict[str, Any]]:
    """Mark jobs a previous process left unfinished as interrupted; `keep` names jobs still running elsewhere."""
    recovered: list[dict[str, Any]] = []
    for record in running_job_records(state_dir):
        if record.get("backend") != backend or record.get("key") in keep:
            continue
        if str(record.get("status") or "") not in RUNNING:
            continue
        key = str(record.get("key") or "")
        if not key:
            continue
        updated = upsert_job_record(state_dir, key, **interrupted_fields(
            record, "bridge restarted before this job reached a terminal state", "restart"))
        recovered.append(updated)
    return recovered


def context_for_record(base: Any, record: dict[str, Any], reply_to: str | None = None) -> Any:
    """``base`` (a Harness's context) for the topic of the job record ``record``: its topic, working directory,
    history and session paths. ``reply_to``: the message replies go under, else the record's
    ``reply_to_message_id`` (a KeyError when it has none). Raises KeyError for a record without those fields."""
    opts = dict(getattr(base, "options", None) or {})
    if record.get("raw_message_id"):
        opts["raw_message_id"] = str(record["raw_message_id"])
    return dataclasses.replace(
        base, topic_id=record["topic_id"],
        reply_to_message_id=record["reply_to_message_id"] if reply_to is None else reply_to,
        workdir=Path(record["workdir"]), history_path=Path(record["history_path"]),
        session_path=Path(record["session_path"]),
        device=str(record.get("device") or ""), remote_workdir=str(record.get("remote_workdir") or ""),
        **({"channel": str(record["reply_channel"])} if record.get("reply_channel") else {}),
        **({"account_id": str(record["reply_account"])} if record.get("reply_account") else {}),
        options=opts)


def harness_of(job_or_record: Any, fallback: str = "") -> str:
    """The Harness a job (``harness_id``) or a job record (``backend``) ran on; ``fallback`` when it names none.
    The fields keep their names (rule 10)."""
    if isinstance(job_or_record, dict):
        return str(job_or_record.get("backend") or "") or fallback
    return getattr(job_or_record, "harness_id", "") or fallback


def quick_held(job) -> bool:
    """Whether ``job``'s task card is still held back as a topic's follow-up's (``card_after``): a turn that ends as a
    quick answer then sends only its answer card (app/turns/worker.py); any other end, a question or an answer that did not
    go out sends the card first (app/clicks/cards.py Cards.reveal_held)."""
    after = getattr(job, "card_after", 0)
    return (getattr(job, "card_deferred", False) is True and isinstance(after, (int, float)) and after > 0
            and not getattr(job, "progress", None))


def job_field(job, name):
    """``name`` of ``job``, a job or its record (a mapping): '' for None or a missing one."""
    from collections.abc import Mapping

    value = job.get(name) if isinstance(job, Mapping) else getattr(job, name, None)
    return "" if value is None else value
