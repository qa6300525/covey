"""Backend event dispatch and task-card callbacks; supplements are in steering.py."""

from __future__ import annotations

import time
from pathlib import Path

from covey.app import butler_reactions
from covey.core import timing, triage
from covey.core import subagents as core_subagents
from covey.core.checkpoint import release_user_wait
from covey.core.trace import CONTEXT_FIELDS, ToolTrace, finish_record_trace, task_trace
from covey.core.turn_words import retry_hint
from covey.core.jobs import job_key, quick_held, upsert_job_record
from covey.core.locks import card_lock
from covey.cards.question_cards import (ASK_KIND, DRAFT, PICK, RESTORE_KIND, SET_ASIDE_KIND, SET_ASIDE_SETTLED, SKIP_ALL_KIND, folded,
                                        folded_refusal, question_feedback_card)
from covey.app.card_lanes import after_ack
from covey.app.answers import ATTACHMENTS, AnswerIncomplete, picked_fields, skip_all_fields, with_note
from covey.app.question_display import standalone_card, top_card
from covey.app.questions import (QuestionFolded, fold_older_questions, question_card_lock, question_path,
                                          scoped_question)
from covey.cards.held_note import NOTE_KIND
from covey.app.steering import STEER_KINDS
from covey.core.store import directory_store, update_question
from covey.core.statuses import ENDED
from covey.app.card_actions import CardNotice, action_value, form_fields
from covey.cards.trace_updates import panel_json
from covey.cards.trace_view import BRIDGE_NOTE, TraceView
from covey.core import first_output
from covey.core.metrics import mark_first_output
from covey.core.trace_store import load_trace

_LAZY_IMPORTS = {
    "policy_guard": "covey.app.policy_guard",
    "triage_flow": "covey.app.triage",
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


def job_trace(job):
    """The job's execution trace, started at the backend request when the first event creates it."""
    trace = job.tool_trace
    if trace is None:
        trace = job.tool_trace = task_trace()
        trace.started_at = job.timings.get("backend_requested", trace.started_at)
    return trace


def _show_answer_snapshot(cards, ctx, job, data):
    """The answer so far, streamed to the task card until the answer is final. An empty one (Claude
    sends it when a tool starts) leaves the body blank: "正在处理…" there said what the status line
    above already says."""
    if job.answer_finalized:
        return
    text = data.get('text', '')
    if text and job.activity_monitor is not None:
        job.activity_monitor.output()
    try:
        run_dir = ctx.state_dir / "runs" / job_key(job.message_id, job.job_id)
        if run_dir.is_dir():
            live_file = run_dir / "live-text.txt"
            live_file.write_text(str(text or ""), encoding="utf-8")
    except OSError:
        pass
    def flush_answer():
        with card_lock(job.progress):
            if job.progress and not job.answer_finalized:
                job.body_clear_pending = False  # The answer takes the queued text's place.
                cards.update_streaming_reply(ctx, job.progress, text or ' ', force=True)
    cards.trace_updates(job).submit('answer', flush_answer)


def _cancel_live_question(questions, ctx, job, data):
    """The backend withdrew a live native question: cancel its record; if already committed as answered
    while awaiting_ack, persist an irreversible cancellation mark without violating QUESTION_TRANSITIONS.
    Never overwrites a delivery that has already been confirmed (even while status is still submitting).
    With none pending, the checkpoint no longer waits for the user."""
    from covey.core.store import CONFIRMED_DELIVERY_STATES

    req_id = data.get("requestId")

    def cancel(current):
        if current.get("request_id") != req_id or current.get("native_live_question") is not True:
            return None
        if current.get("delivery_state") in CONFIRMED_DELIVERY_STATES:
            return None
        st = current.get("status", "pending")
        if st in {"pending", "submitting", "uncertain"}:
            return {**current, "status": "cancelled", "delivery_cancelled": True, "delivery_state": "cancelled"}
        if st == "answered" and current.get("delivery_state") == "awaiting_ack":
            out = {**current, "delivery_cancelled": True, "delivery_state": "cancelled"}
            if not out.get("cancelled_at"):
                out["cancelled_at"] = time.time()
            return out
        return None

    for path, record in directory_store(ctx.state_dir / "questions").query(job_id=job.job_id, topic_id=job.topic_id):
        if record.get("request_id") == req_id and record.get("native_live_question") is True:
            updated = update_question(path, cancel)
            if updated:
                questions.paint_question_state(ctx, updated)
    remaining = directory_store(ctx.state_dir / "questions").query(
        job_id=job.job_id, topic_id=job.topic_id, chat_id=job.chat_id, status="pending")
    if not remaining:
        release_user_wait(Path(job.checkpoint_path))


def _resolve_live_question(cards, questions, ctx, job, data):
    """The backend took a live question's answer: the answer is delivered, and its card says so.
    Never overwrites a delivery_cancelled withdrawal, and never writes project records from a task runner
    (AGENTS.md rule 8: runner writes only its own question record; Bridge settles project state)."""
    def delivered(record):
        if (record.get("job_id") != job.job_id or record.get("request_id") != data.get("requestId")
                or record.get("delivery_cancelled") is True
                or record.get("delivery_state") != "awaiting_ack"):
            return None
        changes = {"delivery_state": "delivered"}
        if record.get("status") == "uncertain":
            changes["status"] = "answered"
        return {**record, **changes}
    in_runner = bool(getattr(getattr(questions, "runtime", None), "in_runner", False))
    for path, _ in directory_store(ctx.state_dir / "questions").query(job_id=job.job_id):
        record = update_question(path, delivered)
        if record:
            if not in_runner:
                from covey.app.triage import settled_review
                settled_review(ctx.state_dir, record)
            cards.trace_updates(job).submit("question-" + record["token"],
                lambda saved=record: questions.paint_question_state(ctx, saved), urgent=True)


def _record_turn_metric(cards, ctx, job, kind, data):
    """Time to first token, or the turn's token usage (the main task's, or its subtasks'): kept on the
    job record and the process panel; a redacted turn's counts on the process panel only."""
    trace = job_trace(job)
    if not trace.accept(kind, data):
        return
    if kind == "first_token":
        upsert_job_record(ctx.state_dir, job.message_id, ttft_seconds=trace.ttft_seconds,
            ttft_source=trace.ttft_source)
        cards.queue_trace(ctx, job, True)  # Its flush saves the process record.
    elif kind == "subtask_usage":
        # The main task's fields keep their scope (parent_turn); this one adds the subtasks.
        upsert_job_record(ctx.state_dir, job.message_id, subtask_usage=trace.subtask_usage)
        if isinstance(data.get("agents"), dict):
            try:
                core_subagents.record_usage(
                    ctx.state_dir,
                    topic_id=str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or ""),
                    agents_usage=data["agents"],
                )
            except (OSError, ValueError):  # observability never interrupts a turn
                pass
        cards.queue_trace(ctx, job, False)
    elif kind == "redaction":
        cards.queue_trace(ctx, job, False)  # The process record keeps it for 任务详情.
    else:
        extra = {key: getattr(trace, key) for key in CONTEXT_FIELDS if getattr(trace, key, None)}
        if getattr(trace, "model", None):
            extra["resolved_model"] = trace.model
        if data.get("input_accounting") == "claude_split_v2":
            extra["input_accounting"] = data["input_accounting"]
        cost = data.get("cost_usd")
        if type(cost) in (int, float) and cost == cost and 0 <= cost < 1e9:
            extra["cost_usd"] = round(float(cost), 6)
        upsert_job_record(ctx.state_dir, job.message_id, output_tokens=trace.output_tokens,
            input_tokens=getattr(trace, "input_tokens", None), input_tokens_scope="parent_turn",
            cache_read_tokens=getattr(trace, "cache_read_tokens", None),
            cache_write_tokens=getattr(trace, "cache_write_tokens", None),
            output_tokens_scope="parent_turn", measured_output_tokens=trace.measured_output_tokens,
            generation_seconds=trace.generation_seconds, **extra)
        cards.queue_trace(ctx, job, False)


def clicked_card(event, ctx, record, copy_card=top_card):
    """The question's card as the one clicked shows it: its top-level copy (app/question_display.py mirror, drawn by
    ``copy_card``: Questions.copy_card keeps its turn's 产物 on it) or the card in the topic."""
    copy = event.get("message_id") and event.get("message_id") == record.get("mirror_message_id")
    return copy_card(ctx, record) if copy else standalone_card(ctx, record)


class Interaction:
    """One Harness's topic interaction while a task runs or waits: the backend's structured
    events (progress, questions, supplements read), a topic reply while questions wait, and
    the clicks on question, held-note, supplement and process-panel controls.

    - ``harness``: whose backend capabilities and voice.
    - ``runtime``: the live jobs a click or reply goes to, and the log.
    - ``messenger``: notices.
    - ``cards``: the task card and process panels an event or a click updates.
    - ``questions``: answers, feedback and held notes.
    - ``steering``: supplements.
    """

    def __init__(self, harness, *, runtime, messenger, cards, questions, steering) -> None:
        self.harness = harness
        self.runtime = runtime
        self.messenger = messenger
        self.voice = harness.voice
        self.cards = cards
        self.questions = questions
        self.steering = steering

    def structured_harness_event(self, ctx, job, kind, data, rpc, *, from_backend=True):
        # A note from the Bridge itself, or an upstream retry progress note, is not the backend's first output.
        if (from_backend and not first_output.is_retry_note(kind, data)
                and kind in {'answer_snapshot', 'tool', 'progress_note', 'agent_state', 'turn_finished', 'question'}):
            if mark_first_output(job) and job.execution_started:
                upsert_job_record(ctx.state_dir, job.message_id, timings=job.timings)
        with job.trace_lock:
            return self._dispatch_structured_event(ctx, job, kind, data, rpc)

    def _dispatch_structured_event(self, ctx, job, kind, data, rpc):
        if kind == "steer_read":
            self.steering.mark_steer_read(ctx, job, str(data.get("event_id") or ""))
            return
        # Only the main task's model request is the status line's: a sub-task's wait or work leaves it.
        main = not data.get("child_id")
        retry = data.get("retry") if kind == "progress_note" and main else None
        retrying = bool(job.backend_retry)
        if isinstance(retry, dict):
            job.backend_retry = {k: v for k, v in retry.items()
                                 if (k in {"attempt", "next", "since", "limit"} and type(v) in {int, float})
                                 or (k == "reason" and isinstance(v, str) and v)}
        elif main and kind in {"tool", "answer_snapshot", "progress_note", "model_reasoning", "model_output"}:
            job.backend_retry = {}
        if job.activity_monitor is not None and (isinstance(retry, dict) or retrying and not job.backend_retry):
            # Without this a long task's status line would wait up to 15 s to show or end the retry.
            self.cards.trace_updates(job).submit("backend-retry", job.activity_monitor.tick, urgent=True)
        if kind in {"model_reasoning", "model_output"}:
            # Only the status line hears of these: the trace has nothing to show for them.
            monitor = job.activity_monitor
            if monitor is not None:
                if kind == "model_reasoning":
                    preview = data.get("preview") if isinstance(data, dict) else ""
                    chars = data.get("chars") if isinstance(data, dict) else 0
                    try:
                        monitor.reasoning(preview=preview or "", chars=int(chars or 0))
                    except TypeError:
                        monitor.reasoning()
                else:
                    monitor.output()
            return
        if kind == 'answer_snapshot':
            _show_answer_snapshot(self.cards, ctx, job, data)
            return
        if kind in {"tool", "progress_note", "agent_state"}:
            trace = job_trace(job)
            if kind == "agent_state":
                topic_id = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
                sid = str(data.get("id") or "")
                eff_data = dict(data)
                harness_name = str(getattr(self.harness, "name", "") or "")
                if harness_name.lower() in ("agy", "claude", "codex"):
                    if eff_data.get("explicit_close") or eff_data.get("status") == "shutdown":
                        eff_data["end_reason"] = "close_agent"
                    elif eff_data.get("status") in ("completed", "errored", "interrupted", "cancelled"):
                        eff_data.setdefault("end_reason", "native_" + eff_data["status"])
                        if eff_data["status"] == "completed" and eff_data.get("ended_at"):
                            eff_data.setdefault("returned_at", eff_data["ended_at"])
                epoch_tracked = (
                    harness_name.lower() in ("agy", "claude", "codex")
                    or any(k in eff_data for k in ("run_epoch", "resumed", "turn_id", "explicit_close"))
                )
                if not epoch_tracked:
                    if not trace.accept(kind, eff_data):
                        return False
                    stored = {k: v for k, v in eff_data.items() if k not in {"id", "resumed", "resume_id", "explicit_close", "turn_ids"}}
                    job.agents = {**job.agents, sid: stored}
                    if topic_id and sid:
                        try:
                            core_subagents.record_event(
                                ctx.state_dir,
                                topic_id=topic_id,
                                parent_thread_id=str(getattr(job, "session_id", "") or ""),
                                agent_id=sid,
                                data=eff_data,
                                model=str(getattr(ctx, "model", "") or ""),
                                harness=harness_name,
                            )
                        except (OSError, ValueError):  # observability never interrupts a turn
                            pass
                    urgent = eff_data.get("status") in {"failed", "errored", "completed"}
                    self.cards.queue_trace(ctx, job, urgent)
                    return True
                offsets = getattr(job, "_subagent_epoch_offsets", None)
                if offsets is None:
                    offsets = {}
                    job._subagent_epoch_offsets = offsets
                raw_epoch = eff_data.get("run_epoch")
                if raw_epoch is not None and sid in offsets:
                    eff_data["run_epoch"] = int(raw_epoch) + int(offsets[sid])
                if topic_id and sid:
                    try:
                        rec, accepted = core_subagents.apply_event(
                            ctx.state_dir,
                            topic_id=topic_id,
                            parent_thread_id=str(getattr(job, "session_id", "") or ""),
                            agent_id=sid,
                            data=eff_data,
                            model=str(getattr(ctx, "model", "") or ""),
                            harness=harness_name,
                        )
                    except (OSError, ValueError):  # observability never interrupts a turn
                        rec, accepted = None, True
                    if not accepted:
                        return False
                    if isinstance(rec, dict):
                        rec_epoch = int(rec.get("run_epoch") or 0)
                        if raw_epoch is not None:
                            offsets[sid] = rec_epoch - int(raw_epoch)
                        eff_data["run_epoch"] = rec_epoch
                        status = rec["status"]
                        if eff_data.get("status") != "shutdown":
                            eff_data["status"] = {"failed": "errored", "preparing": "pendingInit"}.get(status, status)
                        for field in ("end_reason", "returned_at", "last_activity_at", "ended_at", "started_at"):
                            if field in rec:
                                eff_data[field] = rec[field]
                if not trace.accept(kind, eff_data):
                    return True
                stored = {k: v for k, v in eff_data.items() if k not in {"id", "resumed", "resume_id", "explicit_close", "turn_ids"}}
                job.agents = {**job.agents, sid: stored}
                urgent = eff_data.get("status") in {"failed", "errored", "completed"}
                self.cards.queue_trace(ctx, job, urgent)
                return True
            if not trace.accept(kind, data):
                return
            if kind == "tool" and data.get("child_id"):
                try:
                    core_subagents.record_step(
                        ctx.state_dir,
                        topic_id=str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or ""),
                        agent_id=str(data.get("child_id") or ""),
                        step_data=data,
                    )
                except (OSError, ValueError):  # observability never interrupts a turn
                    pass
            elif kind == "progress_note" and data.get("child_id") and data.get("text"):
                try:
                    core_subagents.record_note(
                        ctx.state_dir,
                        topic_id=str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or ""),
                        agent_id=str(data.get("child_id") or ""),
                        text=str(data.get("text") or ""),
                    )
                except (OSError, ValueError):  # observability never interrupts a turn
                    pass
            urgent = (data.get("urgent") is not False if kind == "progress_note"
                      else data.get("status") in {"failed", "errored", "completed"})
            self.cards.queue_trace(ctx, job, urgent)
            return
        if kind == "question_cancelled":
            _cancel_live_question(self.questions, ctx, job, data)
            return
        if kind == "question_resolved":
            _resolve_live_question(self.cards, self.questions, ctx, job, data)
            return
        if kind in {"first_token", "token_usage", "subtask_usage", "redaction"}:
            _record_turn_metric(self.cards, ctx, job, kind, data)
            return
        if kind == "policy_tolerated":
            self._policy_tolerated(ctx, job, data)
            return
        if kind == "trace_finished":
            trace = job.tool_trace
            tid = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
            harness_name = str(getattr(getattr(self, "harness", None), "name", "") or "").lower()
            stopped_turn = job.cancel_event.is_set()
            if getattr(job, "agents", None):
                try:
                    # Each Codex turn runs in a per-turn app-server that closes on turn end; any subagent still
                    # active at trace_finished will receive no further events and should be settled as interrupted.
                    settled = core_subagents.finish_turn_subagents(
                        ctx.state_dir,
                        topic_id=tid,
                        agent_ids=list(job.agents),
                        stopped=stopped_turn or harness_name in ("codex", "agy", "claude"),
                        end_reason="turn_stopped" if stopped_turn else "turn_finished",
                    )
                    if trace is not None and settled:
                        for node in trace.tree():
                            for sid in node.agents.keys() & settled.keys():
                                agent = {**node.agents[sid], **settled[sid]}
                                node.sync_agents({sid: agent})
                                job.agents[sid] = agent
                except (OSError, ValueError):  # observability never interrupts a turn
                    pass
            if trace is not None and trace.steps:
                trace.finish(stopped=stopped_turn)
                self.cards.queue_trace(ctx, job, True)
            if tid:
                try:
                    is_codex_or_stopped = harness_name == "codex" or stopped_turn
                    core_subagents.reconcile_orphan_subagents(
                        ctx.state_dir,
                        topic_id=tid,
                        grace_seconds=0 if is_codex_or_stopped else core_subagents.ORPHAN_GRACE_SECONDS,
                        include_rollout=is_codex_or_stopped,
                        end_reason="turn_stopped" if stopped_turn else "turn_finished",
                        reason="主轮次已结束，前序子 Agent 未收到结束事件，已自动标记中断",
                    )
                except (OSError, ValueError):  # observability never interrupts a turn
                    pass
            return
        if kind in {"question", "turn_finished", "cancel_questions"}:
            if kind == "question" and quick_held(job):
                # A topic's follow-up's held card goes out first: its question is asked as on any task card.
                self.cards.reveal_held(ctx, job, "question")
            self.questions.dispatch_question_event(ctx, job, kind, data, rpc)

    def _policy_tolerated(self, ctx, job, data):
        """A subagent's first refusal, let through (docs/policy-stop.md): a line of the Bridge's in 执行过程, and the
        record's ``policy_tolerated`` so the policy guard counts it once (app/policy_guard.py tolerate)."""
        event, text = data.get("event"), str(data.get("text") or "")
        if isinstance(event, dict):
            try:
                _sym("policy_guard").tolerate(ctx.state_dir, job_key(job.message_id, job.job_id), event, "stream",
                                              where=str(data.get("where") or ""))
            except (OSError, ValueError) as exc:
                self.runtime.log(f"policy tolerated record failed: {type(exc).__name__}")
        if text:
            at = time.strftime("%H:%M")
            self._dispatch_structured_event(ctx, job, "progress_note", {
                "id": f"policy-tolerated-{time.time_ns()}", "title": BRIDGE_NOTE, "text": f"机器人 {at}：{text}"}, None)

    def interactive_command(self, ctx, content, chat, mid, attachments="", *, top=""):
        """Whether the message ``mid`` was an answer, a held note or refused as either (said in the topic); False: a
        turn of its own. ``top``: its ``top_message`` (app/butler_reactions.py), quoted from outside the topic's thread,
        whose reactions say which (DONE in, 排队中 kept, CrossMark refused, a continuation's own)."""
        from covey.core import run_dir
        try:
            return self._interactive_command(ctx, content, chat, mid, attachments, **({"top": top} if top else {}))
        except run_dir.RestartGateBlockedError:
            raise  # Let card_routing roll back pre-IO inbound dedup and hold event_spool for replay.
        except (ValueError, OSError, RuntimeError) as exc:
            self.messenger.reply(ctx, chat, f"交互暂未完成：{exc}", self.voice.key("interaction-error", mid), voice=self.voice)
            butler_reactions.top_refused(self.messenger, ctx.profile, top, self.runtime.log)
            return True

    def _interactive_command(self, ctx, content, chat, mid, attachments="", *, top=""):
        self.questions.reconcile_checkpoint_questions(ctx, chat)
        # Before the message is routed: it answers, or waits for, only the newest question card.
        fold_older_questions(ctx, [self.questions], topic=(ctx.topic_id, chat))
        timing.mark("cmd_reconcile")
        rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        tf = _sym("triage_flow")
        # Handed on before this message and still not shown: owner_spoke below has not just tried them.
        unshown = {row.get("token") for _, row in rows if tf.unshown(row)}
        if tf.ENV is not None and any(triage.held(row) for _, row in rows):
            # The owner speaks in a topic whose question the project's lead holds: it is theirs now (the card goes out first, so
            # their message is its answer or a note, not a refusal for a card that was never shown).
            tf.owner_spoke(tf.ENV, ctx.topic_id, chat)
            rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        if any(row.get("native_live_question") is True for _, row in rows) and \
                self.questions.retire_orphaned_live_questions(ctx, chat):
            rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        if tf.ENV is not None and unshown:
            # A live question handed on to the owner whose card never went, its task still waiting on it: the card is asked of
            # the task once more, so this message answers it (or is kept as a note) instead of a refusal with nothing to click.
            again = [tf.reshow(tf.ENV, row) for _, row in rows if row.get("token") in unshown]
            if any(again):
                rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        timing.mark("cmd_questions")
        undelivered = self.questions.undelivered_checkpoint_jobs(ctx, chat)
        timing.mark("cmd_undelivered")
        if undelivered or any(row.get("display_pending") or (row.get("body_delivery_required")
                and not self.questions.checkpoint_result_delivered(ctx, row)) for _, row in rows):
            text = ("这一轮有一道问题要你答，但问题卡没发出来，刚又试了一次也没成功；本条没有续接或排队。可以先停止这个任务，再在这里接着说。"
                    if not undelivered and tf.ENV is not None and any(tf.unshown(row) for _, row in rows)
                    else f"原结果或问题控件尚未送达，请先{retry_hint()} 重新投递；本条没有续接或排队。")
            self.messenger.reply(ctx, chat, text, self.voice.key("answer-awaiting-result", mid), voice=self.voice)
            butler_reactions.top_refused(self.messenger, ctx.profile, top, self.runtime.log)
            return True
        from covey.core.harness import backend_capabilities
        capabilities = backend_capabilities(self.harness.backend, ctx)
        timing.mark("cmd_capabilities")
        if not (capabilities.questions or capabilities.steering):
            return False
        pending = self.questions.pending_questions(ctx, chat)
        timing.mark("cmd_pending")
        blocking = pending
        # An image sent as the answer reaches the model as its downloaded path; cards show only "附件：图片 1 张".
        if len(blocking) == 1 and len(blocking[0]["questions"]) == 1:
            self.questions.submit_answer(ctx, chat, blocking[0]["token"],
                               {"answer_0": content, **({ATTACHMENTS: attachments} if attachments else {})}, mid,
                               **({"top": top} if top else {}))
            return True
        if blocking:
            # Several answers are awaited: keep the message for the first submitted answer.
            self.questions.hold_note(ctx, chat, content, mid, blocking, attachments=attachments,
                                     **({"top": top} if top else {}))
            return True
        return False

    def interaction_action(self, ctx, event):
        """A click on a question's card (提交回答, 不处理 and its 撤销, an older card's 只发补充说明 and 先问一句, its state, a saved
        answer's check), on a supplement's receipt or a held note's card, or an old process panel's page."""
        raw = action_value(event)
        kind = raw.get("kind")
        if raw.get("topic_id") != ctx.topic_id:
            raise ValueError("操作不属于当前话题")
        chat = event.get("chat_id", "")
        mid = event.get("event_id") or event.get("message_id", "")
        fields = form_fields(event)
        if fields is None:
            raise ValueError("表单数据无效，请重新提交")  # card_action_failed shows a ValueError's text.
        if kind == 'bridge_question_resume':
            self.questions.resume_saved_answer(ctx, chat, str(raw.get('token', '')), mid)
            return True
        token = str(raw.get("token", ""))
        if kind == "bridge_question_status":
            # Read under the card lock: a just-acknowledged answer's follow-up may be painting this card.
            with question_card_lock(question_path(ctx, token)):
                record = scoped_question(ctx, chat, token)
                next_job = self.harness.topic_record(ctx, chat, record.get("continuation_job_id"))
                if next_job and next_job["status"] in {"running","done","failed"}:
                    record["delivery_state"] = next_job["status"]
                self.messenger.publish_card(ctx, chat, mid, clicked_card(event, ctx, record, self.questions.copy_card),
                                            source_message=event.get("message_id", ""), voice=self.voice)
        elif kind == "bridge_trace":
            self.show_trace_page(ctx, chat, mid, event, raw)
        elif kind == "bridge_question":
            record = self._prepare_answer_click(ctx, chat, event, token, mid)
            if record is None:
                return True
            if raw.get("mode") == "feedback":
                self.messenger.publish_card(ctx, chat, mid, question_feedback_card(record), voice=self.voice)
                return True
            if raw.get("mode") == "feedback_submit":
                try:
                    self.questions.submit_question_feedback(ctx, chat, raw["token"], fields.get("feedback"), mid)
                except QuestionFolded:  # Folded between the read above and the answer's own check.
                    self.show_folded(ctx, chat, event, token, mid)
                    return True
                if event.get("message_id"):
                    # After the answer's own follow-up: the feedback card shows where it ended.
                    after_ack(lambda: self.cards.repaint_browse_card(ctx, chat, mid, event["message_id"], clicked_card(
                        event, ctx, scoped_question(ctx, chat, raw["token"]), self.questions.copy_card)))
                return True
            submitted = fields
            try:
                if PICK in raw:  # An option's button on a top-level copy: that option is the answer.
                    fields = picked_fields(record["questions"], fields, raw[PICK])
                else:  # 提交回答: with 补充说明, what was left unanswered is skipped.
                    fields = with_note(record["questions"], fields)
                self.questions.submit_answer(ctx, chat, raw["token"], fields, mid)
            except AnswerIncomplete as exc:
                # On the card clicked, with what was typed kept: a notice in the topic's thread was not seen from its
                # copy at the top level (T631, 2026-11-22). A form on a task card still gets the notice.
                reason = str(exc)
                self.refuse_on_card(ctx, chat, event, token, f"回答还没提交：{reason}", mid, draft=submitted,
                                    elsewhere=lambda _: self.questions.show_answer_notice(ctx, chat, token, reason, mid))
            except QuestionFolded:
                self.show_folded(ctx, chat, event, token, mid)
        elif kind in (SKIP_ALL_KIND, ASK_KIND):  # A card sent before T631: its 补充说明 alone, as 提交回答 sends it.
            self.skip_all(ctx, chat, event, token, fields, mid)
        elif kind == SET_ASIDE_KIND:
            self.set_aside(ctx, chat, event, token, mid)
        elif kind == RESTORE_KIND:
            self.questions.restore(ctx, chat, token, mid)
        elif kind in STEER_KINDS:
            self.steering.steer_action(ctx, chat, event, raw, fields, mid)
        elif kind == NOTE_KIND:
            self.questions.note_action(ctx, chat, raw, mid)
        return True

    def _prepare_answer_click(self, ctx, chat, event, token, mid):
        """Return the pending question record for an answer click, or handle folded/settled states via one shared path."""
        record = scoped_question(ctx, chat, token)
        if folded(record):
            self.show_folded(ctx, chat, event, token, mid)
            return None
        if record.get("status") != "pending":
            if not (record.get("status") == "submitting" and token in self.questions.answering):
                self.questions.paint_later(ctx, question_path(ctx, token))
            try:
                return self.questions.check_settled_click(ctx, chat, token)
            except QuestionFolded:
                self.show_folded(ctx, chat, event, token, mid)
                return None
        return record

    def skip_all(self, ctx, chat, event, token, fields, mid):
        """只发补充说明 or 先问一句 on a card sent before T631 merged them into 提交回答: every question 不回答此题 and the
        补充说明 sent, through the same answer path as 提交回答 (a runner that still waits for the answer gets it), whatever
        was picked. An empty 补充说明 is refused on the clicked card, which is redrawn (now with 提交回答 alone) with the
        refusal under the form; a small notice card when that card cannot be redrawn (a form on a task card)."""
        record = self._prepare_answer_click(ctx, chat, event, token, mid)
        if record is None:
            return
        try:
            answer = skip_all_fields(record["questions"], fields)
        except AnswerIncomplete as exc:
            self.refuse_on_card(ctx, chat, event, token, str(exc), mid, draft=fields)
            return
        try:
            self.questions.submit_answer(ctx, chat, token, answer, mid)
        except QuestionFolded:
            self.show_folded(ctx, chat, event, token, mid)

    def refuse_on_card(self, ctx, chat, event, token, text, mid, *, elsewhere=None, draft=None):
        """Say ``text`` under the form of the clicked card, redrawn whole and still open: the card in the topic, or its
        copy at the top level (app/question_display.py), its fields filled with ``draft``, what the click sent
        (cards/question_cards.py DRAFT), so nothing typed is lost. A form on a task card is not redrawn alone:
        ``elsewhere(text)`` then, by default the small notice card in the topic (show_answer_notice)."""
        source = event.get("message_id", "")
        current = scoped_question(ctx, chat, token)
        build = (standalone_card if source == current.get("question_message_id")
                 else self.questions.copy_card if source == current.get("mirror_message_id") else None)
        draft_fields = {DRAFT: draft} if isinstance(draft, dict) else {}
        card = (build(ctx, {**current, "refusal": text, **draft_fields})
                if current.get("status") == "pending" and not current.get("display_pending") and source and build is not None
                else None)
        if card is not None:
            with question_card_lock(question_path(ctx, token)):
                latest = scoped_question(ctx, chat, token)
                if latest.get("status") == "pending" and not latest.get("display_pending"):
                    if latest.get("revision") != current.get("revision"):
                        card = build(ctx, {**latest, "refusal": text, **draft_fields})
                    if self.cards.repaint_browse_card(ctx, chat, mid, source, card):
                        return
        if elsewhere is None:
            self.questions.show_answer_notice(ctx, chat, token, text, mid)
        else:
            elsewhere(text)

    def set_aside(self, ctx, chat, event, token, mid):
        """不处理 (T604 #15): every question 不回答此题, off the 等你 lists, nothing sent until the topic's next turn
        (Questions.set_aside). A question settled meanwhile gets its card redrawn and the click is refused."""
        record = scoped_question(ctx, chat, token)
        if folded(record):
            self.show_folded(ctx, chat, event, token, mid)
            return
        if record.get("status") not in ("pending", "set_aside"):
            self.questions.paint_later(ctx, question_path(ctx, token))
            if record.get("status") in ("submitting", "answered", "superseded"):
                raise CardNotice(SET_ASIDE_SETTLED)
            raise ValueError(SET_ASIDE_SETTLED)
        try:
            self.questions.set_aside(ctx, chat, token, mid, by=str(event.get("operator_id") or ""))
        except QuestionFolded:
            self.show_folded(ctx, chat, event, token, mid)

    def show_folded(self, ctx, chat, event, token, mid):
        """A click on a question's form, or on its feedback card, after the question was folded under a
        newer one while the client still showed the form: the clicked card is redrawn folded, saying where
        to answer (a refusal goes on its card); nothing is sent. A topic message only when that card cannot
        be redrawn (a form on a task card)."""
        with question_card_lock(question_path(ctx, token)):
            record = scoped_question(ctx, chat, token)
            refusal = folded_refusal(record)
            source = event.get("message_id", "")
            if source and self.cards.repaint_browse_card(ctx, chat, mid, source,
                                                         clicked_card(event, ctx, {**record, "refusal": refusal},
                                                                      self.questions.copy_card)):
                return
            self.questions.paint_question_state(ctx, record)
        raise ValueError(refusal)

    def show_trace_page(self, ctx, chat, mid, event, raw):
        """Redraw the one current process panel on the original card, including for a stale navigation click."""
        started = time.monotonic()
        record = self.harness.topic_record(ctx, chat, int(raw["job_id"]))
        if record is None:
            raise ValueError("过程记录不存在")
        snapshot = load_trace(ctx.state_dir, record)
        if snapshot:
            trace = ToolTrace.restore(snapshot)
        else:  # No process record: an empty panel with the record's figures.
            trace = ToolTrace()
            trace.output_tokens = record.get("output_tokens")
            trace.started_at = time.time()
            trace.ended_at = trace.started_at + record.get("elapsed_seconds", 0)
        if record.get("status") in ENDED | {"waiting_user"}:
            finish_record_trace(trace, record)
        model = TraceView(trace.snapshot()).panel_model(True, opened=True)  # Opened: its page was picked inside it.
        self.cards.update_record_panel(ctx, chat, mid, event, record, panel_json(model))
        # page=-1: the newest page, which every pick drew since the panel has one.
        self.runtime.log(f"trace navigation job={record['job_id']} page=-1 elapsed_ms={(time.monotonic()-started)*1000:.0f}")

