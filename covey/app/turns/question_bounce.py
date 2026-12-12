"""A topic turn's checkpoint card sent back to the turn once before the owner sees it (问题卡退回, core/question_gate.py):
the job runs its backend a second time on the same native session, told what to fix, and the second reply and card take
the first ones' place. Its first reply is never lost: it stays the job's saved candidate until the second run has a reply
of its own (``HeldReplies``), so a second run that fails, stops or never replies leaves the turn as the first run ended it.

- ``due``: the Bounce of a turn's card, None when it goes as it is: only an ordinary topic's turn (not the butler's or a
  lead's, whose cards come from project_ask and are checked there; not a 代答 topic, which never asks), once a job, after
  a first run that completed with a reply it may resume from, with no native question of its own still open.
- ``rerun``: the second run, its line on the task card, and what came of it on the job's record
  (core/question_gate.py ``FIELD``: REPLACED, KEPT, FAILED or SKIPPED). When the first reply stays (``_kept``), so does the
  card it came with, and the session is kept for the next turn only if the second run ended cleanly.
- ``HeldReplies``: the second run's verified-reply callback. Its run starts at the store's generation
  (core/reply_state.py START_GENERATION) and holds back its leading None notifications, replaying them just before its
  first reply: until then the first reply is still the store's candidate at its own generation. A reply from another
  session than the first run's (a Harness that could not resume it) is refused.

Rule 5 holds: whichever reply goes out is the one a run verified and the turn's end authorizes (app/turns/turn_settle.py).
"""
from __future__ import annotations

import dataclasses
from pathlib import Path

from covey.app.turns.leftovers import stop_task_leftovers
from covey.core import devices, question_gate
from covey.core.checkpoint import needs_owner, normalize_questions, question_summary, read_checkpoint
from covey.core.harness import RunInputs, RunRequest, normalize_run_result
from covey.core.jobs import upsert_job_record
from covey.core.locks import resource_lock
from covey.core.reply_state import START_GENERATION
from covey.core.saved_results import current_generation
from covey.core.session_guard import finish_native_session
from covey.core.state import write_private_text
from covey.core.topics import proxy_topic

REPLACED, KEPT, FAILED, SKIPPED = "replaced", "kept", "failed", "skipped"
# A context's options that a turn takes once (a ↩️ 回退's point to resume at, a compaction before it): the second run
# goes on from where the first one ended.
ONCE = ("resume_at", "rewind_token", "compact_first")
NOTE_KEY = "bridge-question-bounce"


class HeldReplies:
    """The second run's verified-reply callback: ``publish`` (the job's) gets nothing until the run's first reply, then the
    None notifications held so far, then each call as it comes. ``start``: the generation the run started at; ``session``:
    the first run's session, the only one a reply may come from (a Harness that opened a new one answers without the turn
    it was told to fix). ``flushed``: the store was touched, from the first replayed notification on."""

    def __init__(self, publish, start: int, session: str) -> None:
        self.publish, self.start, self.session = publish, start, session
        self.held = 0
        self.flushed = False

    def __call__(self, reply):
        if self.flushed:
            return self.publish(reply)
        if reply is None:
            self.held += 1
            return None
        if getattr(reply, "generation", None) != self.start + self.held or getattr(reply, "session_id", None) != self.session:
            # A Harness that does not start at START_GENERATION, or a new session: refused, and the first reply stays.
            raise ValueError("退回后的回复与保存结果的周期或会话不匹配")
        self.flushed = True
        for _ in range(self.held):
            self.publish(None)
        return self.publish(reply)


def due(runs, ctx, job, session_id, result):
    """The Bounce of the card ``result``'s turn leaves in its checkpoint (core/question_gate.py check), None when it goes as it
    is or may not be sent back here. ``session_id``: the session the turn started from (None: a new one)."""
    outcome = result.outcome
    if (job.question_bounce or not job.checkpoint_path or runs.lead_turn(ctx, job) or runs.slim(ctx, job) or proxy_topic(ctx)
            or result.is_error or result.public_reply is None or not result.session_id or outcome is None
            or outcome.status != "completed" or not outcome.resume_allowed
            or job.cancel_event.is_set() or job.interrupted):
        return None
    cp = read_checkpoint(Path(job.checkpoint_path))
    if not needs_owner(cp) or runs.questions.has_open_native_questions(ctx, job.job_id):
        return None
    try:
        questions = normalize_questions(cp.get("questions"), question_summary(cp))
    except ValueError:
        return None
    return question_gate.check(questions, reply=result.text, request=job.user_text, first_turn=session_id is None)


def rerun(runs, ctx, job, first, bounce, progress_callback, callbacks, instructions):
    """The job's second run on ``first``'s session, told ``bounce``'s prompt; the result the turn ends with: the second's when
    it completed with a reply (``REPLACED``); the second's too when it replied and then failed, or asked a native question
    of its own (``FAILED``); else the first's (``KEPT``, ``_kept``)."""
    job.question_bounce = {"reasons": list(bounce.reasons)}
    log = runs.runtime.log
    backend = job.result_backend or runs.harness.spec.name
    try:
        start = current_generation(ctx, job, backend)
    except (OSError, ValueError) as exc:
        log(f"question bounce of job=#{job.job_id} skipped: {type(exc).__name__}")
        return _settled(ctx, job, first, SKIPPED, log)
    log(f"question bounce job=#{job.job_id} reasons={','.join(bounce.reasons)} generation={start}")
    try:
        runs._bridge_note(ctx, job, NOTE_KEY, bounce.note)
    except Exception as exc:  # noqa: BLE001 - only the card's line: the turn goes on
        log(f"question bounce note of job=#{job.job_id} not shown: {type(exc).__name__}")
    saved = Path(job.checkpoint_path).read_text(encoding="utf-8")
    claims = set(job.native_session_claims)
    held = HeldReplies(callbacks.verified_reply, start, first.session_id)
    options = {key: value for key, value in ctx.options.items() if key not in ONCE}
    # A device's seed is the checkpoint as it is now, with the card the first run wrote (core/devices.py spawn_extras).
    again = devices.spawn_extras(dataclasses.replace(ctx, options={**options, START_GENERATION: start}), job.checkpoint_path)
    # The turn a ↩️ 回退 drops starts at the first run's prompt: the second's is not recorded over it (app/launch/rewind.py).
    told = dataclasses.replace(callbacks, verified_reply=held, event=lambda kind, data, control: (
        None if kind == "prompt_read" else callbacks.event(kind, data, control)))
    request = RunRequest(again, bounce.prompt(), first.session_id, progress_callback, told,
                         RunInputs(job.cancel_event, job.checkpoint_path, (), job.bridge_run_id), instructions)
    try:
        second = normalize_run_result(runs.harness.backend.run(request))
    except Exception as exc:  # noqa: BLE001 - a stop (JobCancelled) too: the first reply stands while the second never replaced it
        if held.flushed:
            raise
        log(f"question bounce of job=#{job.job_id} ended without a reply: {type(exc).__name__}")
        return _settled(ctx, job, _kept(ctx, job, first, None, saved, claims, backend, log), KEPT, log)
    finally:
        stop_task_leftovers(runs.runtime, runs.interaction, ctx, job)
    outcome = second.outcome
    if (second.public_reply is not None and not second.is_error and outcome is not None
            and outcome.status == "completed"):
        return _settled(ctx, job, second, REPLACED, log)
    if held.flushed or job.native_question_deferred or runs.questions.has_open_native_questions(ctx, job.job_id):
        return _settled(ctx, job, second, FAILED, log)
    return _settled(ctx, job, _kept(ctx, job, first, second, saved, claims, backend, log), KEPT, log)


def _kept(ctx, job, first, second, saved, claims, backend, log):
    """``first`` to end the turn with after a second run that never replaced its reply (``second``: its result, None when
    it raised): the checkpoint as the first run left it (the card that goes with that reply), a session the second run
    opened let go, and the first session kept for the next turn only when the second run ended cleanly (identity and
    cleanup confirmed, not stopped): else, as after any run that did not, the next turn opens a new one."""
    with resource_lock("checkpoint", Path(job.checkpoint_path)):
        write_private_text(Path(job.checkpoint_path), saved)
    for sid in sorted(set(job.native_session_claims) - claims):
        try:
            finish_native_session(ctx, backend, sid, job.bridge_run_id, False)
        except Exception as exc:  # noqa: BLE001 - its claim is dropped below either way; the guard keeps it blocked
            log(f"question bounce of job=#{job.job_id}: session {sid} not let go: {type(exc).__name__}")
        job.native_session_claims.discard(sid)
    done = second.outcome if second is not None else None
    clean = (done is not None and done.identity_confirmed and done.cleanup_confirmed and done.status != "unknown"
             and not job.cancel_event.is_set() and not job.interrupted)
    if clean or first.outcome is None:
        return first
    return dataclasses.replace(first, outcome=dataclasses.replace(first.outcome, resume_allowed=False))


def _settled(ctx, job, result, how, log):
    """``result``, with what came of the bounce on the job (its ``question_bounce``) and its record."""
    job.question_bounce = {**job.question_bounce, "how": how}
    try:
        upsert_job_record(ctx.state_dir, job.message_id, **{question_gate.FIELD: job.question_bounce})
    except (OSError, ValueError) as exc:
        log(f"question bounce of job=#{job.job_id} not recorded: {type(exc).__name__}")
    return result
