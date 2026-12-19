"""Automatic 检查并继续 after a turn that ended without a reply as one of KINDS: a model rate limit
(on Harnesses that declare ``rate_limit_retry``), an incomplete end (``incomplete_retry``), or a restart
that interrupted it (any Harness: RESTARTED, plan_restart).

A rate-limited turn is retried up to six times (60 s to an hour apart, about 2-3 hours in all), one a passing
server fault (SERVER_FAULT: 529, 5xx, a dropped connection) three times (30 s to 5 minutes), an incomplete or
interrupted one once, ``delays`` seconds after each failure plus 0-30 s of jitter (so topics stopped together do not
retry together). When Claude Code said when a limit resets (core/limit_reset.py, within MAX_RESET_WAIT) the retry is
at the reset plus a minute instead. Each kind counts its own retries along a chain (the job's ``auto_retry``,
``auto_fault``, ``auto_continue`` and ``auto_resume``; a retry's job carries them on), so they add up and never
multiply. A retry turn that made progress (``made_progress``) starts the chain's counts again, so a long round is not
cut off by an old count; MAX_IDLE retries in a row at a reset with no progress stop the chain (the failure card
stays). COVEY_AUTO_RETRY_LONG=0 gives back the old ladder (two tries, no fault kind, no reset, no jitter). The worker that delivered the failure, or the Bridge that marked the task interrupted (a
restart found it unfinished, or its task runner got a SIGTERM), writes the schedule into that job's
record (``auto_retry_state`` "pending", ``auto_retry_at``, ``auto_retry_attempt``, ``auto_retry_kind``;
a known kind is required; ``auto_retry_reset_at``, ``auto_retry_progress``, ``auto_retry_idle``);
the Bridge's outbox loop runs ``tick``, which fires it through TaskControls.retry_topic, the
path of the button, so a restart keeps it. The state then moves on, under the record lock, to
"submitting" and "queued", or to "cancelled" (``auto_retry_note`` says why), or to "uncertain"
when a submit raised or a Bridge stopped during it: an uncertain one never runs again (AUTO_RETRY_TRANSITIONS).
Clicking 检查并继续 or 停止自动重试, a newer job in the topic, or a model switch cancels it.
Older Bridges and task runners ignore these keys; one of 74023f9 runs an incomplete one as its first
rate-limit retry, and one that does not know ``server_fault`` shows such a failure as an unfinished one.
"""
from __future__ import annotations

import dataclasses
import datetime as _dt
from pathlib import Path
import random
import time
from typing import NamedTuple

from covey.app import auto_fallback
from covey.app.outbox import REDELIVER_LABEL, REDELIVER_NOTE, RETRY_NOTE, retry_label
from covey.cards.recovery import (FOLLOW_UP_NOTES, FOLLOW_UPS, OTHER_HARNESS, REPORT_NOTE, SWITCH_MODEL,
                                  failure_details, interrupted_summary, result_actions, result_note, retry_status, switch_route)
from covey.core import env as cenv
from covey.core import failure, turn_source
from covey.core.harness import backend_capabilities
from covey.core.jobs import find_job_record, job_key, select_job_records, update_job_record_if
from covey.core.metrics import run_seconds
from covey.core.result import INCOMPLETE_STATUS, STATUS_MESSAGES
from covey.core.saved_results import has_saved_reply
from covey.core.topics import (context_for_topic, message_topic, move_topic_message, read_topic,
                               remember_topic_message, synthetic_message, topic_label)

CANCEL_KIND = "bridge_job_retry_cancel"
RATE_LIMITED, INCOMPLETE, RESTARTED, SERVER_FAULT = "rate_limited", "incomplete", "restarted", "server_fault"
REMOTE_RELAY_TRANSIENT, REMOTE_RELAY_RATE_LIMITED, TIMEOUT = (
    "remote_relay_transient", "remote_relay_rate_limited", "timeout"
)
RESOURCE_UNAVAILABLE, AUTO_FALLBACK = "resource_unavailable", "auto_fallback"
RESOURCE_COUNTS = ("auto_retry", "auto_resource")
SWITCH = "COVEY_AUTO_RETRY_LONG"
JITTER = 30  # Seconds at most added to every scheduled retry.
RESET_AFTER = 60  # A retry at a limit's reset goes this long after it (and the jitter).
MAX_RESET_WAIT = 6 * 3600  # A reset further off than this is not waited for on the clock: the ladder is.
MAX_IDLE = 3  # Retries at a reset in a row that made no progress, after which the chain stops.
PROGRESS_STEPS, PROGRESS_SECONDS = 3, 60  # What a retry turn did to have made progress: tool steps, and that it ran.
LONG_KINDS = (RATE_LIMITED, SERVER_FAULT)  # The kinds a retry that made progress starts over.
IDLE = "auto_idle"  # The job field counting the retries in a row that made no progress.


@dataclasses.dataclass(frozen=True)
class Kind:
    """A failure retried automatically, and how its card and record say so."""

    outcome: tuple  # The (status, error_code) of the turn's ExecutionOutcome.
    capability: str  # The HarnessCapabilities flag of the Harnesses it applies to; "" for every Harness.
    count: str  # The job field counting this kind's retries along a chain.
    delays: tuple  # Seconds before the first, the second, ... retry of a chain.
    reason: str  # What its status lines start with.
    action: str  # What the retry does, as they say it.
    failed_status: str  # The record's status line with no retry pending: turn_settle._settle_status's (core/result.py).
    moved: str  # How the failed task's card says its task went on.
    counted: bool = True  # Whether its status lines say "第 n/N 次" (not for a ladder a retry that made progress starts over).
    legacy: tuple = ()  # Its delays with COVEY_AUTO_RETRY_LONG=0, () for a kind that did not exist then.


KINDS = {
    RATE_LIMITED: Kind(("failed", "rate_limited"), "rate_limit_retry", "auto_retry", (60, 180, 600, 1800, 3600, 3600),
                       "模型服务限流", "自动重试", STATUS_MESSAGES["rate_limited"], "限流后自动重试", False, (60, 180)),
    # A 529, a 5xx or a dropped connection the Harness's own retries gave up on: gone in minutes, if at all.
    SERVER_FAULT: Kind(("failed", "server_fault"), "fault_retry", "auto_fault", (30, 120, 300), "模型服务临时故障",
                       "自动重试", STATUS_MESSAGES["server_fault"], "临时故障后自动重试"),
    # Claude's main task ended while subtasks or later work had not: 10 of 31 failures in 9 days (2026-10).
    INCOMPLETE: Kind(("timed_out", "settle_timeout"), "incomplete_retry", "auto_continue", (60,), "本轮未全部完成",
                     "自动检查并继续", INCOMPLETE_STATUS, "未全部完成后自动检查并继续"),
    # A restart (a container restart leaves a turn unfinished) or a SIGTERM to the task
    # runner ended the turn: once, after the Bridge is up again.
    RESTARTED: Kind(("interrupted", "restart"), "", "auto_resume", (60,), "本轮被重启打断", "自动检查并继续",
                    "interrupted by a restart or SIGTERM before this job reached a terminal state", "重启后自动检查并继续"),
    # Quota exhaustion or explicit model unavailability when COVEY_AUTO_FALLBACK is enabled.
    RESOURCE_UNAVAILABLE: Kind(("failed", "quota_exhausted"), "", "auto_resource", (60, 180, 300), "模型资源不可用",
                               "自动重试", STATUS_MESSAGES["quota_exhausted"], "资源不可用后自动重试"),
    # Automatic switch to the configured fallback model after resource retries are exhausted.
    AUTO_FALLBACK: Kind(("failed", "auto_fallback"), "", "auto_resource", (0,), "模型资源不可用",
                        "自动切换备用模型", STATUS_MESSAGES["quota_exhausted"], "资源不足后自动换模型", False),
    # Transient remote-execution relay network/TLS/timeout/5xx glitch before the backend starts.
    # Note: remote_offline is intentionally NOT in KINDS (never blindly auto-retried while the node is offline).
    REMOTE_RELAY_TRANSIENT: Kind(("failed", "remote_relay_transient"), "", "auto_remote_relay", (15, 45),
                                 "远端执行中转临时抖动", "自动重试", STATUS_MESSAGES["remote_relay_transient"],
                                 "中转恢复后自动重试"),
    # Transient remote-execution relay HTTP 429 rate limit before the backend starts (gentler backoff).
    REMOTE_RELAY_RATE_LIMITED: Kind(("failed", "remote_relay_rate_limited"), "", "auto_remote_relay", (30, 90),
                                    "远端执行中转限流", "自动重试", STATUS_MESSAGES["remote_relay_rate_limited"],
                                    "中转限流恢复后自动重试"),
    # Zero-progress wall-clock timeout: allow one automatic retry when no tool step or reply happened.
    TIMEOUT: Kind(("timed_out", "timeout"), "", "auto_timeout", (30,), "本轮零进展超时", "自动重试", "任务超时",
                  "零进展超时后自动重试"),
}
CANCELLED = {
    "stopped": "自动重试已停止。需要时点“检查并继续”。",
    "new_message": "本话题有了新任务，自动重试已取消。",
    "model_switch": "本话题已换配置，自动重试已取消。",
    "unavailable": "自动重试没有执行：本话题或它的 Harness 已不可用。",
    "incompatible": "自动切换备用模型未执行：目标备用配置与本话题不兼容。",
    "refused": "自动重试没有执行。需要时点“检查并继续”。",
    "uncertain": "自动重试没有确认是否已提交，不会再自动重试；请先查看本话题，需要时再点“检查并继续”。",
}


# Where a scheduled retry's auto_retry_state ("pending": plan with worker's schedule_fields, schedule_restart) may
# go, each step through advance under the record lock. The one other change: a policy stop cancels it from any
# state (worker, policy_guard, core/statuses.py merge_job_record).
AUTO_RETRY_TRANSITIONS = {
    "pending": ("submitting", "cancelled"),
    "submitting": ("queued", "uncertain", "cancelled"),
}


class Planned(NamedTuple):
    """The automatic retry a finished turn gets. ``reset_at``: the limit's reset it waits for (0: none known);
    ``progress``: the turn made progress, so the chain's counts start over; ``idle``: retries in a row at a reset
    that made none, this turn's too."""

    due_at: float
    attempt: int
    kind: str = RATE_LIMITED
    reset_at: float = 0.0
    progress: bool = False
    idle: int = 0


def long_ladder() -> bool:
    """Whether the long ladder, the fault kind, the resets and the jitter are on (COVEY_AUTO_RETRY_LONG, on unless 0)."""
    return str(cenv.get(SWITCH, "1")).strip() != "0"


def delays_of(kind):
    """Seconds before the first, the second, ... retry of ``kind``'s chain."""
    spec = KINDS[kind]
    return spec.delays if long_ladder() or not spec.legacy else spec.legacy


def jitter() -> float:
    return random.uniform(0, JITTER) if long_ladder() else 0.0


def retry_total(kind, state_dir=None) -> int | None:
    """Total retries shown for ``kind`` (None when uncounted or immediate fallback)."""
    spec = KINDS[kind]
    if kind == AUTO_FALLBACK:
        return None
    if kind in (RATE_LIMITED, RESOURCE_UNAVAILABLE) and auto_fallback.enabled(state_dir):
        total = auto_fallback.config(state_dir).retries
        return total if total > 0 else None
    return len(delays_of(kind)) if spec.counted or not long_ladder() else None


def count_words(kind, attempt, state_dir=None):
    """"（第 1/3 次）" for a kind that counts, else ""."""
    total = retry_total(kind, state_dir=state_dir)
    return f"（第 {attempt}/{total} 次）" if total is not None else ""


def made_progress(job, now=None) -> bool:
    """Whether the turn of ``job`` did real work before it ended: at least PROGRESS_STEPS tool steps and PROGRESS_SECONDS
    of running. A turn the limit refused at once, or one stuck in a server's own retries, has neither."""
    trace = getattr(job, "tool_trace", None)
    steps = getattr(trace, "total", 0)
    ran = run_seconds(getattr(job, "timings", None), None, now) or 0
    return isinstance(steps, int) and steps >= PROGRESS_STEPS and ran >= PROGRESS_SECONDS


def pending(record):
    return record.get("auto_retry_state") == "pending" and bool(kind_of(record))


def kind_of(record):
    """The scheduled retry kind. Invalid records have no executable retry."""
    kind = record.get("auto_retry_kind")
    return kind if isinstance(kind, str) and kind in KINDS else ""


def applies(app, ctx, kind):
    """Whether ``kind`` retries the tasks of ``app``'s Harness (in ``ctx``)."""
    if kind in (RESOURCE_UNAVAILABLE, AUTO_FALLBACK):
        return auto_fallback.enabled(getattr(ctx, "state_dir", None))
    if kind == SERVER_FAULT and not long_ladder():
        return False
    flag = KINDS[kind].capability
    return not flag or bool(getattr(backend_capabilities(app.backend, ctx), flag))


def clock(at):
    return _dt.datetime.fromtimestamp(at).astimezone().strftime("%H:%M")


def status_line(due_at, attempt, kind=RATE_LIMITED, reset_at=0.0, *_, state_dir=None):
    """The record's status line while a retry is pending; the topic notice says it too. ``reset_at``: the limit's
    reset, when it is known. (More arguments are Planned's other fields.)"""
    spec = KINDS[kind]
    if kind == AUTO_FALLBACK:
        target = auto_fallback.config(state_dir).target_label
        where = f"（{target}）" if target else ""
        return f"{spec.reason}，重试后仍失败，即将{spec.action}{where}"
    when = f"，预计 {clock(reset_at)} 恢复" if reset_at else ""
    return f"{spec.reason}{when}，将于 {clock(due_at)} {spec.action}{count_words(kind, attempt, state_dir=state_dir)}"


def queued_line(kind, attempt, state_dir=None):
    """The retry's own task card while it is queued."""
    return f"{KINDS[kind].action}已入队{count_words(kind, attempt, state_dir=state_dir)}"


def plan(harness, ctx, job, turn, now=None):
    """The Planned retry this finished turn gets, or None: a turn that ended as one of KINDS with no
    reply, on a Harness that declares the kind, that 检查并继续 would queue again, at most
    len(delays) times of its kind in a chain. A turn under a task timeout is not continued after an
    incomplete end: the timeout may be what ended it."""
    outcome = turn.outcome
    if outcome is not None and getattr(outcome, "policy_event", None) is not None:
        return None  # Even a cleanup/transport failure cannot erase a latched policy stop.
    if not turn_source.behavior(job).own_delivery:
        return None  # A 协作 ask's turn: its collaboration record queues it again (app/collab_flow.py).
    if turn.verified_delivery is not None or not job.topic_id or job.cancel_event.is_set():
        return None
    now = time.time() if now is None else now
    is_resource = (outcome is not None and outcome.status == "failed"
                   and outcome.error_code in auto_fallback.RESOURCE_CODES)
    # A turn already started by automatic fallback stops explicitly on resource failure: never loop.
    if getattr(job, "auto_fallback", None) and is_resource:
        return None
    cfg = auto_fallback.config(getattr(ctx, "state_dir", None))
    if cfg.enabled and is_resource:
        record = find_job_record(ctx.state_dir, job_key(job.message_id, job.job_id)) or {}
        if (has_saved_reply(ctx, record) or record.get("result_retry_policy") == "native_answer_once"
                or record.get("paused_question_delivery") is not None):
            return None
        retried = any(int(getattr(job, c, 0) or 0) for c in COUNTS if c != IDLE)
        progress = long_ladder() and retried and made_progress(job, now)
        done = 0 if progress else sum(int(getattr(job, c, 0) or 0) for c in RESOURCE_COUNTS)
        idle = 0 if progress or not retried else int(getattr(job, IDLE, 0) or 0) + 1
        if done < cfg.retries:
            if outcome.error_code == "rate_limited" and applies(harness, ctx, RATE_LIMITED):
                kind = RATE_LIMITED
            else:
                kind = RESOURCE_UNAVAILABLE
            ladder = delays_of(kind)
            reset = limit_reset(turn, now) if kind == RATE_LIMITED and long_ladder() else 0.0
            if reset and idle >= MAX_IDLE:
                reset = 0.0
            due = (max(reset, now) + RESET_AFTER if reset else now + ladder[min(done, len(ladder) - 1)]) + jitter()
            return Planned(due, done + 1, kind, reset, progress, idle)
        cur_harness = str((getattr(ctx, "options", None) or {}).get("harness_id")
                          or getattr(getattr(harness, "spec", None), "name", "")
                          or getattr(harness, "name", "") or "")
        cur_model = str(getattr(job, "model", "") or getattr(ctx, "model", "") or "")
        cur_effort = str(getattr(job, "effort", "") or getattr(ctx, "effort", "") or "")
        if auto_fallback.same_binding(cur_harness, cur_model, cur_effort, cfg):
            return None
        return Planned(now, done + 1, AUTO_FALLBACK, 0.0, False, idle)
    kind = next((name for name, spec in KINDS.items()
                 if name not in (RESOURCE_UNAVAILABLE, AUTO_FALLBACK)
                 and outcome is not None and (outcome.status, outcome.error_code) == spec.outcome), None)
    early_exit_retry = False
    if (
        kind is None
        and long_ladder()
        and (cenv.get("COVEY_EARLY_EXIT_RETRY", "") or "").strip() == "1"
        and outcome is not None
        and (outcome.status, outcome.error_code) == ("failed", "process_exit")
        and getattr(getattr(job, "tool_trace", None), "total", 0) == 0
        and int(getattr(job, KINDS[SERVER_FAULT].count, 0) or 0) == 0
    ):
        started = float(getattr(job, "started_at", 0) or 0)
        elapsed = (now - started) if started > 0 else 0.0
        if 0 <= elapsed <= 20.0:
            kind = SERVER_FAULT
            early_exit_retry = True
    if kind is None or (kind == INCOMPLETE and (job.timeout or 0) > 0):
        return None
    if kind == TIMEOUT and (getattr(getattr(job, "tool_trace", None), "total", 0) > 0
                            or bool(getattr(job, "verified_result_key", ""))):
        return None
    if not applies(harness, ctx, kind):
        return None
    spec = KINDS[kind]
    # This turn was itself an automatic retry (of any kind): did it get anywhere?
    retried = any(int(getattr(job, s.count, 0) or 0) for s in KINDS.values())
    progress = kind in LONG_KINDS and long_ladder() and retried and made_progress(job, now)
    done = 0 if progress else int(getattr(job, spec.count, 0) or 0)
    idle = 0 if progress or not retried else int(getattr(job, IDLE, 0) or 0) + 1
    ladder = delays_of(kind)
    if done >= len(ladder):
        return None
    record = find_job_record(ctx.state_dir, job_key(job.message_id, job.job_id)) or {}
    if (has_saved_reply(ctx, record) or record.get("result_retry_policy") == "native_answer_once"
            or record.get("paused_question_delivery") is not None):
        return None  # 检查并继续 would redeliver or refuse it, not queue it again.
    reset = limit_reset(turn, now) if kind == RATE_LIMITED and long_ladder() else 0.0
    if reset and idle >= MAX_IDLE:
        return None  # MAX_IDLE retries at a reset that went nowhere: the failure card stays.
    delay = 5.0 if early_exit_retry else ladder[done]
    due = (max(reset, now) + RESET_AFTER if reset else now + delay) + jitter()
    return Planned(due, done + 1, kind, reset, progress, idle)


def limit_reset(turn, now) -> float:
    """When the limit that ended ``turn`` resets, for a retry at that time: 0 when it said none, or it is more than
    MAX_RESET_WAIT off (the ladder then)."""
    said = getattr(turn, "limit", None)
    reset = said.get("reset_at") if isinstance(said, dict) else None
    if isinstance(reset, bool) or not isinstance(reset, (int, float)) or not 0 < reset - now <= MAX_RESET_WAIT:
        return 0.0
    return float(reset)  # A reset already past is no time to wait for: the ladder's first rung.


def plan_restart(record, now=None):
    """The Planned retry of ``record``, a chat task a restart left interrupted (``interrupted_by`` "restart" or
    "sigterm", core/jobs.py interrupted_fields), or None: one that 检查并继续 would queue again (not a stop the
    user asked for, an official refusal or a saved reply to deliver), once along a chain."""
    spec = KINDS[RESTARTED]
    if not turn_source.behavior(record).own_delivery:
        return None  # A 协作 ask's turn: its collaboration record queues it again (app/collab_flow.py).
    if (record.get("status") != "interrupted" or record.get("interrupted_by") not in ("restart", "sigterm")
            or record.get("kind") != "chat" or not record.get("topic_id") or record.get("cancel_requested_by")
            or record.get("retried_by") or record.get("auto_retry_state") in ("pending", "submitting")
            or retry_label(record) != "检查并继续"):
        return None
    done = int(record.get(spec.count) or 0)
    if done >= len(spec.delays):
        return None  # Itself the automatic retry after a restart: a second restart leaves it to the user.
    return Planned((time.time() if now is None else now) + spec.delays[done] + jitter(), done + 1, RESTARTED)


def advance(state_dir, key, old, new, **fields):
    """Move job ``key``'s automatic retry from ``old`` to ``new`` (AUTO_RETRY_TRANSITIONS) with ``fields``, under
    its record lock: the record, or None when it is no longer ``old`` (then nothing is written)."""
    if new not in AUTO_RETRY_TRANSITIONS[old]:
        raise ValueError(f"auto retry {old} -> {new}")
    return update_job_record_if(state_dir, key, lambda r: r.get("auto_retry_state") == old,
                                auto_retry_state=new, **fields)


def schedule_restart(ctx, record, now=None):
    """Schedule ``record``'s automatic 检查并继续 when a restart interrupted it (plan_restart): the record as it
    is then, unchanged when none applies."""
    planned = plan_restart(record, now)
    if planned is None:
        return record
    current = update_job_record_if(ctx.state_dir, record["key"], lambda r: plan_restart(r, now) is not None,
                                   **schedule_fields(planned),
                                   status_message=status_line(planned.due_at, planned.attempt, RESTARTED, state_dir=ctx.state_dir))
    return current or record


def schedule_fields(planned):
    """The record fields that schedule ``planned``; {} for None."""
    if planned is None:
        return {}
    return {"auto_retry_state": "pending", "auto_retry_at": planned.due_at, "auto_retry_attempt": planned.attempt,
            "auto_retry_kind": planned.kind, "auto_retry_note": "",
            # Only when set: a record that has none reads as before.
            **({"auto_retry_reset_at": planned.reset_at} if planned.reset_at else {}),
            **({"auto_retry_progress": True} if planned.progress else {}),
            **({"auto_retry_idle": planned.idle} if planned.idle else {})}


COUNTS = tuple(dict.fromkeys(spec.count for spec in KINDS.values())) + (IDLE,)
# The counts a ReplyJob takes as arguments; the others are declared state (core/jobs.py), which an older release's job
# files and runners leave alone.
INIT_COUNTS = ("auto_retry", "auto_continue", "auto_resume")


def chain_counts(record, attempt):
    """The retry counts of the job that retries ``record``: none after a click (``attempt`` 0); after
    the automatic retry, the active kind's count increments by 1 (from 0 if progress reset the chain),
    while other kinds keep their carried counts."""
    if not attempt:
        return {name: 0 for name in COUNTS}
    # A turn that made progress started the chain over (Planned.progress): the other kinds' counts too.
    counts = {name: 0 if record.get("auto_retry_progress") else int(record.get(name) or 0)
              for name in COUNTS if name != IDLE}
    active = KINDS[kind_of(record)].count
    counts[active] = counts[active] + 1
    counts[IDLE] = int(record.get("auto_retry_idle") or 0)
    return counts


# A failure another Harness may get past now: a limit of the one the topic is on (#36).
OTHER_CODES = frozenset({"rate_limited", "quota_exhausted", "server_fault"})


def other_harness(state_dir, record, topics) -> bool:
    """Whether ``record``'s failed task card offers 换个 Harness (cards/recovery.py OTHER_HARNESS, #36): it failed on a
    limit (OTHER_CODES), it can be switched (``switch_route``), its topic does not redact (another Harness could not
    take its terms) and another Harness is enabled (``topics.apps``). Which one, and whether it can take a task now,
    is decided on the click (app/harness_switch.py); nothing switches by itself."""
    from covey.core.redaction import topic_redaction

    if not record or failure.failure_code(record) not in OTHER_CODES or not switch_route(record):
        return False
    try:
        if topic_redaction(state_dir, record.get("topic_id")):
            return False
    except ValueError:
        return False
    return any(name != record.get("harness_id") for name in (getattr(topics, "apps", None) or {}))


def next_steps(record, other=False):
    """(the label of the 检查并继续 click on ``record``'s failed task card, its follow-ups): what core/failure.py
    failure_view offers. A rate limit's click reads 现在重试; 看原因 and 拆小再试 start turns of their own. ``other``
    (``other_harness``): 换个 Harness after 换个模型."""
    view = failure.failure_view(record) if record else None
    actions = (view or {}).get("actions", [])
    label = failure.LABELS[failure.RETRY] if failure.RETRY in actions else "检查并继续"
    follow = tuple(name for name in actions if name in FOLLOW_UPS
                   or (name == SWITCH_MODEL and record and switch_route(record)))
    return label, follow + ((OTHER_HARNESS,) if other and SWITCH_MODEL in follow else ())


def actions(topic_id, job_id, can_stop, record=None, other=False):
    """The 检查并继续 row of a failed task card (``next_steps`` of ``record``); a pending automatic retry adds
    停止自动重试."""
    label, follow = next_steps(record, other)
    return result_actions(topic_id, job_id, label, stop_kind=CANCEL_KIND if can_stop else "", follow_ups=follow,
                          route=switch_route(record or {}))


def result_note_text(label, follow, pending_kind=""):
    """What the buttons of a failed or stopped task card do, a line each, in the fold under them (``button_note``): its
    retry ``label`` (检查并继续, 现在重试, 重新投递结果), then ``follow`` (看原因 with 复制诊断 after it, 拆小再试, 换个模型
    …); while a retry of ``pending_kind`` waits, first when it runs and what cancels it."""
    note = (REDELIVER_NOTE if label == REDELIVER_LABEL else RETRY_NOTE if label == "检查并继续"
            else label + "：" + RETRY_NOTE.split("：", 1)[1] if label else "")
    # 复制诊断 comes with 看原因 (cards/recovery.py result_actions): its line after 看原因's.
    lines = [note, *(line for name in follow
                     for line in (FOLLOW_UP_NOTES[name], *((REPORT_NOTE,) if name == "diagnose" else ())))]
    if pending_kind:
        how = "，做法同“检查并继续”" if pending_kind in LONG_KINDS else ""
        lines.insert(0, f"到点自动重试{how}。现在点“{label}”会立即重试；点“停止自动重试”、在本话题发消息或换配置会取消"
                        "这次自动重试。")
    return "\n".join(line for line in lines if line)


def note_gist(label, pending_retry=False):
    """The one line ``button_note`` shows of what the buttons do: the retry's in a few words."""
    if pending_retry:
        return f"怎么继续：到点自动重试，不想等就点“{label}”"
    if label == REDELIVER_LABEL:
        return f"怎么继续：点“{label}”，只发已保存的结果，不重跑"
    return f"怎么继续：点“{label}”接着做，会先核查做过的" if label else "这几个按钮做什么"


def button_note(label, follow=(), pending_kind=""):
    """Under a failed or stopped task card's buttons, what they do: one grey line that opens on a line each
    (cards/recovery.py result_note; the owner, 2026-11-23: those lines of print sat under every such card, and a
    stopped card said 检查并继续's in its body too). ``pending_kind``: the kind of a retry that waits."""
    return result_note(result_note_text(label, follow, pending_kind), note_gist(label, bool(pending_kind)))


def result_elements(topic_id, job_id, record, other=False, state_dir=None):
    """What a failed task card shows after its answer when 检查并继续 applies: a pending automatic retry's status (when
    it runs, the rest in the fold), the buttons and what they do (``button_note``)."""
    label, follow = next_steps(record, other)
    kind = kind_of(record) if pending(record) else ""
    elements = [actions(topic_id, job_id, bool(kind), record, other), button_note(label, follow, kind)]
    if kind:
        elements.insert(0, retry_status(
            f"⏳ {status_line(record['auto_retry_at'], record['auto_retry_attempt'], kind, record.get('auto_retry_reset_at') or 0, state_dir=state_dir)}"))
    return elements


def show(app, ctx, record, text):
    """Say on the failed task card what became of its retry; only 检查并继续 stays. An interrupted task's card
    (RESTARTED) said in its chat-list preview when it would continue: that goes too."""
    try:
        other = other_harness(ctx.state_dir, record, getattr(app, "topics", None))
        label, follow = next_steps(record, other)  # The fold under the row no longer says when it would run.
        ok = app.cards.update_record_elements(ctx, record, [retry_status(text), actions(record["topic_id"],
                                                                                   record["job_id"], False, record, other),
                                                            button_note(label, follow)])
        if kind_of(record) == RESTARTED:
            name = topic_label(ctx.state_dir, record.get("topic_id", "")) or f"#{record.get('job_id')}"
            ok = app.cards.set_record_summary(ctx, record, interrupted_summary(name, "检查并继续")) and ok
        if not ok:
            app.runtime.log(f"auto retry card update for job #{record.get('job_id')} not confirmed")
    except Exception as exc:  # noqa: BLE001 - the record already says it; the card is best effort
        app.runtime.log(f"auto retry card update failed: {type(exc).__name__}")


def cancel(app, ctx, record, reason):
    """Cancel ``record``'s pending retry; whether this call cancelled it. A manual 检查并继续
    already replaced the card; other reasons are shown on it. ``app`` (its cards and log) is None
    for a Harness no longer in the roster."""
    spec = KINDS.get(kind_of(record))
    current = advance(ctx.state_dir, record["key"], "pending", "cancelled", auto_retry_note=reason,
                      status_message=spec.failed_status if spec else "自动重试记录缺少有效类型，已取消")
    if current is None or app is None:
        return current is not None
    app.runtime.log(f"auto retry of job #{record.get('job_id')} cancelled: {reason}")
    if reason != "manual":
        show(app, ctx, current, CANCELLED[reason])
    return True


def tick(gateway, ctx, *, now=None):
    """Settle every scheduled retry: resolve one a stopped Bridge left mid-submit, cancel one whose
    topic moved on, fire one that is due. Runs every few seconds in the Bridge's outbox loop."""
    now = time.time() if now is None else now
    from covey.core.jobs import jobs_dir
    from covey.core.store import directory_store
    narrow = (
        (lambda f: f.get("auto_retry_state") in ("submitting", "pending"))
        if directory_store(jobs_dir(ctx.state_dir)).carries("auto_retry_state")
        else None
    )
    retries = select_job_records(ctx.state_dir, lambda r: r.get("auto_retry_state") in ("submitting", "pending"),
                                 log=gateway.runtime.log, narrow=narrow)
    # What the checks read of the other records, copied once before any change: the jobs that name a
    # retry (retry_of) and the jobs in a pending retry's topic. Not every record (~0.3 s each tick).
    keys = [r["key"] for r in retries if r.get("auto_retry_state") == "submitting"]
    topics = [(r.get("topic_id"), r.get("chat_id")) for r in retries if pending(r)]
    if retries:
        if not keys:
            tids = [t for t, _ in topics]
            topic_filter = {"topic_id": frozenset(tids)} if tids and all(isinstance(t, str) and t for t in tids) else {}
        else:
            topic_filter = {}
        records = select_job_records(ctx.state_dir, lambda r: any(r.get("retry_of") == key for key in keys) or any(
            r.get("topic_id") == topic and r.get("chat_id") == chat for topic, chat in topics),
            log=gateway.runtime.log, readonly=True, **topic_filter)
    else:
        records = []
    for record in retries:
        if record.get("auto_retry_state") == "submitting":
            # Never fired twice: a job that names this one went out, or it is uncertain.
            queued = bool(record.get("retried_by")) or any(r.get("retry_of") == record["key"] for r in records)
            advance(ctx.state_dir, record["key"], "submitting", "queued" if queued else "uncertain")
        elif not pending(record):
            cancel(gateway.apps.get(record.get("backend")), ctx, record, "unavailable")
        else:
            if gateway.runtime.jobs.settling(record.get("message_id")):
                continue  # Its task runner has not exited yet.
            settle(gateway, ctx, record, records, now)


def settle(gateway, ctx, record, records, now):
    owner = gateway.apps.get(record.get("backend"))
    if owner is None or not applies(owner, owner.harness.context, kind_of(record)):
        cancel(owner, ctx, record, "unavailable")
        return
    reason, target = checked_target(gateway, owner, record, records, due=record.get("auto_retry_at", 0) <= now)
    if reason:
        cancel(owner, ctx, record, reason)
    elif target is not None:
        if kind_of(record) == AUTO_FALLBACK:
            fire_fallback(gateway, owner, ctx, target, record)
        else:
            fire(owner, ctx, target, record)


def checked_target(gateway, owner, record, records, *, due=True):
    """(why ``record``'s retry must not run or '', the topic's context to run it in when ``due`` and it may run, else
    None). Also for a retry after a safety refusal (app/policy_retry.py)."""
    target = None
    try:
        topic = record_topic(owner, record)
        reason = blocker(gateway, record, records, topic)
        if not reason and due:
            target = retry_context(owner, record, topic)
            if target.topic_id != record["topic_id"]:
                reason = "unavailable"
    except (OSError, ValueError, KeyError, TypeError):
        reason = "unavailable"
    return reason, (None if reason else target)


def record_topic(owner, record) -> dict:
    """The topic.json of ``record``'s topic, read through ``owner``'s context (its history path's)."""
    return read_topic(dataclasses.replace(owner.harness.context, history_path=Path(record["history_path"])))


def retry_context(owner, record, topic):
    """The context ``record``'s task runs again in, as a click on its card builds it: its topic's root message, else (the
    butler's topic has none) the job's own message, which routes to it; also the web page's ``recover`` (app/web_ops.py)."""
    root_id = str(topic.get("root_id") or "")
    chat_id = str(record.get("chat_id") or "")
    message_id = str(record.get("message_id") or "")
    topic_id = str(topic.get("topic_id") or "")
    if not root_id and topic_id and record.get("topic_id") == topic_id and chat_id and message_id:
        state = owner.harness.context.state_dir
        routed = message_topic(state, chat_id, message_id)
        if not routed:
            remember_topic_message(state, topic_id, chat_id, message_id)
        elif routed != topic_id and synthetic_message(message_id):
            move_topic_message(state, topic_id, chat_id, message_id)
    event = {"chat_id": record["chat_id"], "message_id": topic["root_id"] or record["message_id"], "root_id": topic["root_id"]}
    return owner.models.configured_context(context_for_topic(owner.harness.context, event, owner.store.sessions_dir))


def blocker(gateway, record, records, topic):
    """Why ``record``'s pending retry must not run, or ''."""
    from covey.app.binding import stale_job_card

    if record.get("retried_by"):
        return "manual"
    if topic.get("chat_id") != record.get("chat_id") or topic.get("harness_id") != record.get("backend") \
            or stale_job_card(topic, record):
        return "model_switch"
    # A 补充 taken into this task (steering.py, merged_into_job_id) is no new task: such ones once cancelled the
    # continue after a restart.
    same_topic = [r for r in records if r.get("topic_id") == record["topic_id"] and r.get("chat_id") == record["chat_id"]
                  and str(r.get("merged_into_job_id")) != str(record["job_id"])]
    if any(int(r.get("job_id") or 0) > int(record["job_id"]) for r in same_topic):
        return "new_message"
    if gateway.runtime.jobs.topic_jobs(record["topic_id"], record["chat_id"]):
        return "new_message"
    return ""


def fire(app, ctx, target, record):
    """Claim ``record``'s retry, then queue it as the 检查并继续 button does; never sent twice."""
    from covey.core import run_dir
    key, attempt, spec = record["key"], int(record.get("auto_retry_attempt") or 1), KINDS[kind_of(record)]
    try:
        with run_dir.inflight_intent(
            ctx.state_dir, kind="auto_retry", key=f"{key}-{attempt}",
            detail=f"auto retry job #{record.get('job_id')}",
            shutdown=getattr(getattr(app, "runtime", None), "shutdown", None),
        ) as intent:
            if intent is None:
                return  # Restart gate active: leave pending untouched for the next Bridge.
            if advance(ctx.state_dir, key, "pending", "submitting") is None:
                return
            try:
                app.controls.retry_topic(target, record["chat_id"], f"auto-retry-{record['job_id']}-{attempt}",
                                         job_id=record["job_id"], automatic=attempt)
            except run_dir.RestartGateBlockedError as exc:
                if not intent.io_started:
                    update_job_record_if(ctx.state_dir, key, lambda r: r.get("auto_retry_state") == "submitting",
                                         auto_retry_state="pending")
                    intent.abort()
                    app.runtime.log(f"auto retry of job #{record['job_id']} deferred by restart gate before I/O")
                    return
                app.runtime.log(f"auto retry of job #{record['job_id']} uncertain: {type(exc).__name__}")
                current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note=type(exc).__name__)
                if current is not None:
                    show(app, ctx, current, CANCELLED["uncertain"])
                intent.mark_uncertain(reason=type(exc).__name__)
                return
            except Exception as exc:  # noqa: BLE001 - its card may have gone out: never retried automatically
                app.runtime.log(f"auto retry of job #{record['job_id']} uncertain: {type(exc).__name__}")
                current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note=type(exc).__name__)
                if current is not None:
                    show(app, ctx, current, CANCELLED["uncertain"])
                if intent.io_started:
                    intent.mark_uncertain(reason=type(exc).__name__)
                else:
                    intent.abort()
                return
            current = find_job_record(ctx.state_dir, key) or {}
            queued = bool(current.get("retried_by"))
            current = advance(ctx.state_dir, key, "submitting", "queued" if queued else "cancelled",
                              auto_retry_note="" if queued else "refused",
                              status_message=(f"{spec.reason}，已{spec.action}{count_words(kind_of(record), attempt, state_dir=ctx.state_dir)}"
                                              if queued else spec.failed_status))
            app.runtime.log(f"auto retry of job #{record['job_id']} {'queued' if queued else 'refused'} (attempt {attempt})")
            if not queued and current is not None:
                show(app, ctx, current, CANCELLED["refused"])
    except run_dir.UncertainIntentError:
        app.runtime.log(f"auto retry of job #{record['job_id']} uncertain: prior intent left uncertain, never replaying")
        if advance(ctx.state_dir, key, "pending", "submitting") is not None:
            current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note="UncertainIntentError")
            if current is not None:
                show(app, ctx, current, CANCELLED["uncertain"])


def fire_fallback(gateway, owner, ctx, target, record):
    """Switch the topic to the configured fallback model and queue a continuation turn; never loops or replays."""
    from covey.core import run_dir
    key = record["key"]
    chat_id = str(record["chat_id"])
    cfg = auto_fallback.config(ctx.state_dir)
    topic = record_topic(owner, record)
    try:
        new_app, model, effort, label = auto_fallback.check_compatibility(gateway, ctx, topic, record, cfg)
    except ValueError as exc:
        reason = str(exc)
        current = advance(ctx.state_dir, key, "pending", "cancelled", auto_retry_note="incompatible",
                          status_message=f"自动切换备用模型未执行：{reason}")
        if current is not None:
            owner.runtime.log(f"auto fallback of job #{record.get('job_id')} refused: {reason}")
            show(owner, ctx, current, f"自动切换备用模型未执行：{reason}")
        return
    try:
        with run_dir.inflight_intent(
            ctx.state_dir, kind="auto_fallback", key=key,
            detail=f"auto fallback job #{record.get('job_id')}",
            shutdown=getattr(getattr(owner, "runtime", None), "shutdown", None),
        ) as intent:
            if intent is None:
                return  # Restart gate active: leave pending and topic binding untouched.
            if advance(ctx.state_dir, key, "pending", "submitting") is None:
                return
            try:
                fallback_info = auto_fallback.switch_to_fallback(gateway, target, chat_id, topic, record, cfg,
                                                                 model, effort, label)
            except run_dir.RestartGateBlockedError as exc:
                if not intent.io_started:
                    update_job_record_if(ctx.state_dir, key, lambda r: r.get("auto_retry_state") == "submitting",
                                         auto_retry_state="pending")
                    intent.abort()
                    owner.runtime.log(f"auto fallback of job #{record.get('job_id')} deferred by restart gate before I/O")
                    return
                owner.runtime.log(f"auto fallback switch of job #{record.get('job_id')} uncertain: {type(exc).__name__}")
                current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note=type(exc).__name__)
                if current is not None:
                    show(owner, ctx, current, CANCELLED["uncertain"])
                intent.mark_uncertain(reason=type(exc).__name__)
                return
            except ValueError as exc:
                reason = str(exc)
                current = advance(ctx.state_dir, key, "submitting", "cancelled", auto_retry_note="incompatible",
                                  status_message=f"自动切换备用模型未执行：{reason}")
                if current is not None:
                    owner.runtime.log(f"auto fallback switch of job #{record.get('job_id')} refused: {reason}")
                    show(owner, ctx, current, f"自动切换备用模型未执行：{reason}")
                intent.abort()
                return
            except Exception as exc:  # noqa: BLE001 - switch state may be uncertain, never auto-replay
                owner.runtime.log(f"auto fallback switch of job #{record.get('job_id')} uncertain: {type(exc).__name__}")
                current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note=type(exc).__name__)
                if current is not None:
                    show(owner, ctx, current, CANCELLED["uncertain"])
                if intent.io_started:
                    intent.mark_uncertain(reason=type(exc).__name__)
                else:
                    intent.abort()
                return
            try:
                updated_topic = read_topic(target)
                new_target = retry_context(new_app, record, updated_topic)
                new_app.controls.retry_after_fallback(new_target, chat_id, f"auto-fallback-{record['job_id']}",
                                                      record, fallback_info)
            except Exception as exc:  # noqa: BLE001 - switched, continuation uncertain; never auto-replay
                owner.runtime.log(f"auto fallback requeue of job #{record.get('job_id')} uncertain: {type(exc).__name__}")
                current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note=type(exc).__name__)
                if current is not None:
                    show(owner, ctx, current,
                         f"已切换至 {label}，但自动接续任务是否入队未确认；请查看本话题，需要时手动发消息继续。")
                if intent.io_started:
                    intent.mark_uncertain(reason=type(exc).__name__)
                else:
                    intent.abort()
                return
            current = find_job_record(ctx.state_dir, key) or {}
            queued = bool(current.get("retried_by"))
            status = f"原模型资源不可用，已自动切换至 {label} 接着做" if queued else f"已切换至 {label}，但未自动入队"
            current = advance(ctx.state_dir, key, "submitting", "queued" if queued else "cancelled",
                              auto_retry_note="" if queued else "refused", status_message=status)
            owner.runtime.log(f"auto fallback of job #{record.get('job_id')} {'queued' if queued else 'refused'} -> {label}")
            if not queued and current is not None:
                show(owner, ctx, current, f"已切换至 {label}，但自动接续未入队；请查看本话题后继续。")
    except run_dir.UncertainIntentError:
        owner.runtime.log(f"auto fallback of job #{record.get('job_id')} uncertain: prior intent left uncertain, never replaying")
        if advance(ctx.state_dir, key, "pending", "submitting") is not None:
            current = advance(ctx.state_dir, key, "submitting", "uncertain", auto_retry_note="UncertainIntentError")
            if current is not None:
                show(owner, ctx, current, CANCELLED["uncertain"])


def failed_controls(topic_id, job_id, record, other=False, state_dir=None) -> list:
    """The elements a failed task card gets after its answer (app/cards.py Cards.finish_result_controls inserts
    them): 技术详情, the words its body said before its one-line reason (app/turn_delivery.py card_text); its retry
    button as ``retry_label`` names it, with a pending automatic retry's status and 停止自动重试 when that is
    检查并继续 (``result_elements``), and the follow-ups core/failure.py offers (看原因, 拆小再试; a policy stop
    gets 拆小再试 alone; ``other``, other_harness: 换个 Harness too); [] when the record offers none."""
    view = failure.failure_view(record) if record else None
    # Only where the body says the reason instead (app/turn_delivery.py card_text, which wrote failure_code).
    details = ([failure_details(str(record["final_text"]))]
               if view and record.get("failure_code") and record.get("execution_status") == "failed"
               and not record.get("policy_stop") and record.get("final_text") else [])
    label = retry_label(record)
    if label == "检查并继续":
        return details + result_elements(topic_id, job_id, record, other, state_dir=state_dir)
    follow = next_steps(record, other)[1]
    if not label and not follow:
        return details
    return details + [result_actions(topic_id, job_id, label, follow_ups=follow, route=switch_route(record))]

