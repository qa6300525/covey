"""Backend event dispatch and task-card callbacks; supplements are in steering.py."""

from __future__ import annotations

import time
from pathlib import Path

from covey.app import butler_reactions
from covey.app.turns import policy_guard
from covey.app.project import triage as triage_flow
from covey.core import background, inbound_ledger, timing, triage
from covey.core import subagents as core_subagents
from covey.core.loop_guard import LoopGuard
from covey.core.butler_tool_specs import ALL_NAMES, BUTLER_PROJECT_NAMES, PROJECT_NAMES
from covey.core import gates
from covey.core.harness import backend_capabilities
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.checkpoint import release_user_wait
from covey.core.trace import CONTEXT_FIELDS, task_trace
from covey.core.turn_words import retry_hint
from covey.core.jobs import job_key, quick_held, upsert_job_record
from covey.core.locks import card_lock
from covey.core.message_ref import is_feishu_message_id
from covey.cards.question_cards import (ASK_KIND, DELEGATE_KIND, DRAFT, FORM_FIELDS, HOLD_AUTO_KIND, PICK, RESTORE_KIND,
                                        SET_ASIDE_KIND, SET_ASIDE_SETTLED, SKIP_ALL_KIND, folded, folded_refusal,
                                        question_feedback_card)
from covey.app.card_lanes import after_ack
from covey.app.questions import provenance
from covey.app.steer import source_watch
from covey.app.answers import (ATTACHMENTS, CARD, MESSAGE, AnswerBy, AnswerIncomplete, delegate_fields, picked_fields,
                               skip_all_fields, with_note)
from covey.core import butler as butler_contract
from covey.core import turn_source
from covey.core.turn_source import PARTY_OWNER
from covey.app.questions.question_display import standalone_card, top_card
from covey.app.questions.questions import (QuestionFolded, fold_older_questions, question_card_lock, question_path,
                                          scoped_question)
from covey.cards.held_note import NOTE_KIND
from covey.app.steer.steering import STEER_KINDS
from covey.core.store import directory_store, transition_question, update_question
from covey.core.state import read_object
from covey.app.card_actions import StaleCard, action_value, form_fields
from covey.cards.trace_view import BRIDGE_NOTE
from covey.core.metrics import mark_first_output
from covey.core.protocol import QUEUE_NOTE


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
    def flush_answer():
        with card_lock(job.progress):
            if job.progress and not job.answer_finalized:
                job.body_clear_pending = False  # The answer takes the queued text's place.
                cards.update_streaming_reply(ctx, job.progress, text or ' ', force=True)
    cards.trace_updates(job).submit('answer', flush_answer)


def _cancel_live_question(questions, ctx, job, data):
    """The backend withdrew a live native question: cancel its record; with none pending, the
    checkpoint no longer waits for the user."""
    for path, record in directory_store(ctx.state_dir / "questions").query(job_id=job.job_id, topic_id=job.topic_id):
        if record.get("request_id") == data.get("requestId") and record.get("native_live_question") is True:
            updated = transition_question(path, {"pending", "submitting", "uncertain"}, status="cancelled")
            if updated:
                questions.paint_question_state(ctx, updated)
    remaining = directory_store(ctx.state_dir / "questions").query(
        job_id=job.job_id, topic_id=job.topic_id, chat_id=job.chat_id, status="pending")
    if not remaining:
        release_user_wait(Path(job.checkpoint_path))


def _resolve_live_question(cards, questions, ctx, job, data):
    """The backend took a live question's answer: the answer is delivered, and its card says so."""
    def delivered(record):
        if (record.get("job_id") != job.job_id or record.get("request_id") != data.get("requestId")
                or record.get("delivery_state") != "awaiting_ack"):
            return None
        return {**record, "delivery_state": "delivered"}
    for path, _ in directory_store(ctx.state_dir / "questions").query(job_id=job.job_id):
        record = update_question(path, delivered)
        if record:
            cards.trace_updates(job).submit("question-" + record["token"],
                lambda saved=record: questions.paint_question_state(ctx, saved), urgent=True)


def _record_turn_metric(cards, ctx, job, kind, data):
    """Time to first token, or the turn's token usage (the main task's, or its subtasks'): kept on the
    job record and the process panel."""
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
    else:
        upsert_job_record(ctx.state_dir, job.message_id, output_tokens=trace.output_tokens,
            input_tokens=getattr(trace, "input_tokens", None), input_tokens_scope="parent_turn",
            cache_read_tokens=getattr(trace, "cache_read_tokens", None),
            cache_write_tokens=getattr(trace, "cache_write_tokens", None),
            output_tokens_scope="parent_turn", measured_output_tokens=trace.measured_output_tokens,
            generation_seconds=trace.generation_seconds,
            **{key: getattr(trace, key) for key in CONTEXT_FIELDS if getattr(trace, key, None)})
        cards.queue_trace(ctx, job, False)


# The butler's tool reminder (app/prompts.py tool_nudge: its turn's ``tool_nudge`` option, {} when the owner said to do it
# right there) on a Harness that does not send it by itself (core/harness.py nudges; Claude Code's PostToolUse hook does,
# backends/claude/hooks.py): the Bridge counts the main task's tool steps that are not calls of its own tools and, at
# ``after``, sends the text once as an internal supplement (``Interaction.count_for_nudge``, W2-A). A Bridge tool is told
# by the end of the step's name, not its prefix: each Harness names an MCP tool its own way.
BRIDGE_TOOLS = frozenset((*ALL_NAMES, *PROJECT_NAMES, *BUTLER_PROJECT_NAMES))
TOOL_SEPARATORS = ("__", "_", ".", "/", ":")


def bridge_tool(data) -> bool:
    """Whether the tool step ``data`` is a call of one of the Bridge's tools: its name is one or ends in one after a
    separator (mcp__bridge__topic_start, mcp_bridge_topic_start, bridge/topic_start), or, for a step whose name says only
    that a tool was called (Codex's 调用工具), its detail's first word (the MCP tool's own name) is."""
    words = [str(data.get("name") or "")]
    detail = str(data.get("detail") or "").split()
    if detail:
        words.append(detail[0])
    return any(word == name or word.endswith(tuple(sep + name for sep in TOOL_SEPARATORS))
               for word in words if word for name in BRIDGE_TOOLS)


def clicked_card(event, ctx, record, copy_card=top_card):
    """The question's card as the one clicked shows it: its top-level copy (app/questions/question_display.py mirror, drawn by
    ``copy_card``: Questions.copy_card keeps its turn's 产物 on it) or the card in the topic."""
    copy = event.get("message_id") and event.get("message_id") == record.get("mirror_message_id")
    return copy_card(ctx, record) if copy else standalone_card(ctx, record)



def note_by(source) -> str:
    """Whose words a held note of ``source`` (a synthetic one, app/questions/provenance.py) is, for its record and the answer it goes
    with (app/answers.py answer_message, P1-6): a lead's ("lead") or the butler's ("butler", also for a caller of before
    ``source``, app/butler/butler_topics.py's only)."""
    return "lead" if turn_source.kind({turn_source.FIELD: source} if source else None) in (turn_source.LEAD, turn_source.ANSWER_FOR) else "butler"


def card_messages(state_dir, record) -> set:
    """The messages of a question ``record``'s card a reply may quote to answer it (WAVE12 C2): the card's own
    (``question_message_id``), its copy at the chat's top level (``mirror_message_id``) and the card of the task that asks,
    whose form it may be on (its record's ``card_message_id``)."""
    found = {str(record.get(name) or "") for name in ("question_message_id", "mirror_message_id")}
    try:
        from covey.core.jobs import find_job_record

        job = find_job_record(Path(state_dir), str(record.get("job_key") or "")) if record.get("job_key") else None
        found.add(str((job or {}).get("card_message_id") or ""))
    except (OSError, ValueError):
        pass
    return found - {""}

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
        # A note from the Bridge itself is shown like progress but is not the backend's first output; nor is the wait
        # for a seat, before the CLI runs.
        if (from_backend and kind in {'answer_snapshot', 'tool', 'progress_note', 'agent_state', 'turn_finished', 'question'}
                and not (kind == "progress_note" and data.get("id") == QUEUE_NOTE)):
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
        queue = data.get("queue") if kind == "progress_note" and main else None
        queued = bool(job.backend_queue)
        if isinstance(queue, dict):
            job.backend_queue = {k: v for k, v in queue.items()
                                 if (k in {"ahead", "running", "cap", "limit", "since"} and type(v) in {int, float})
                                 or (k == "name" and isinstance(v, str) and v)}
        elif main and kind in {"tool", "answer_snapshot", "progress_note", "model_reasoning", "model_output"}:
            job.backend_queue = {}
        if job.activity_monitor is not None and (isinstance(retry, dict) or retrying and not job.backend_retry
                                                 or isinstance(queue, dict) or queued and not job.backend_queue):
            # Without this a long task's status line would wait up to 15 s to show or end the retry or the wait.
            self.cards.trace_updates(job).submit("backend-retry", job.activity_monitor.tick, urgent=True)
        if kind in {"model_reasoning", "model_output"}:
            # Only the status line hears of these: the trace has nothing to show for them.
            monitor = job.activity_monitor
            if monitor is not None:
                (monitor.reasoning if kind == "model_reasoning" else monitor.output)()
            return
        if kind == 'answer_snapshot':
            _show_answer_snapshot(self.cards, ctx, job, data)
            return
        if kind in {"tool", "progress_note", "agent_state"}:
            trace = job_trace(job)
            if not trace.accept(kind, data):
                return
            if kind == "tool" and main and data.get("name") == "context_compaction" and data.get("status") == "done":
                # The record's count of the turn's compactions (core/trace.py): the next turn's rules go whole (app/memory/rules_sent.py).
                upsert_job_record(ctx.state_dir, job.message_id, compactions=trace.compactions())
            if kind == "tool" and main and not job.cancel_event.is_set() and not getattr(job, "loop_stop", None):
                guard = getattr(job, "loop_guard", None)
                if guard is None:
                    guard = job.loop_guard = LoopGuard()
                verdict = guard.observe(data)
                if verdict is not None:
                    job.loop_stop = verdict
                    self.runtime.log(f"runaway loop stopped job=#{job.job_id} reason={verdict['reason']} "
                                     f"count={verdict['count']}: {verdict['detail']}")
                    trace.note("loop-guard-stop",
                               f"已触发防死循环保护：{verdict['detail']}，正在自动停止这一轮。",
                               title=BRIDGE_NOTE, received_at=time.time())
                    job.cancel_event.set()
                    self.cards.queue_trace(ctx, job, True)
                    return
            if kind == "agent_state":
                job.agents = {**job.agents, data["id"]: {k:v for k,v in data.items() if k != "id"}}
                try:
                    core_subagents.record_event(
                        ctx.state_dir,
                        topic_id=str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or ""),
                        parent_thread_id=str(getattr(job, "session_id", "") or ""),
                        agent_id=str(data.get("id") or ""),
                        data=data,
                        harness=str(getattr(self.harness, "name", "") or ""),
                        model=str(getattr(ctx, "model", "") or ""),
                    )
                except (OSError, ValueError):  # observability never interrupts a turn
                    pass
            elif kind == "tool" and data.get("child_id"):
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
            if kind == "tool":
                self.count_for_nudge(ctx, job, data)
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
        if kind in {"first_token", "token_usage", "subtask_usage"}:
            _record_turn_metric(self.cards, ctx, job, kind, data)
            return
        if kind == "policy_tolerated":
            self._policy_tolerated(ctx, job, data)
            return
        if kind == "trace_finished":
            trace = job.tool_trace
            if trace is not None and trace.steps:
                # Sent as the turn closes, before the worker has its outcome: a stop is already known.
                trace.finish(stopped=job.cancel_event.is_set())
                self.cards.queue_trace(ctx, job, True)
            tid = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
            if getattr(job, "agents", None) and (job.cancel_event.is_set() or getattr(self.harness, "name", "") != "codex"):
                try:
                    core_subagents.finish_turn_subagents(
                        ctx.state_dir,
                        topic_id=tid,
                        agent_ids=list(job.agents),
                        stopped=job.cancel_event.is_set(),
                    )
                except (OSError, ValueError):  # observability never interrupts a turn
                    pass
            if tid and getattr(self.harness, "name", "") != "codex":
                try:
                    core_subagents.reconcile_orphan_subagents(
                        ctx.state_dir,
                        topic_id=tid,
                        grace_seconds=core_subagents.ORPHAN_GRACE_SECONDS,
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
        record's ``policy_tolerated`` so the policy guard counts it once (app/turns/policy_guard.py tolerate)."""
        event, text = data.get("event"), str(data.get("text") or "")
        if isinstance(event, dict):
            try:
                policy_guard.tolerate(ctx.state_dir, job_key(job.message_id, job.job_id), event, "stream",
                                      where=str(data.get("where") or ""))
            except (OSError, ValueError) as exc:
                self.runtime.log(f"policy tolerated record failed: {type(exc).__name__}")
        if text:
            at = time.strftime("%H:%M")
            self._dispatch_structured_event(ctx, job, "progress_note", {
                "id": f"policy-tolerated-{time.time_ns()}", "title": BRIDGE_NOTE, "text": f"机器人 {at}：{text}"}, None)

    def count_for_nudge(self, ctx, job, data):
        """A tool step of ``job``'s turn: counted toward the butler's tool reminder on a Harness that can take a
        supplement and does not remind by itself (``BRIDGE_TOOLS``); the step that makes its ``after`` sends it, once,
        off this thread (the event thread holds the trace's lock; ``send_nudge``). Never raises."""
        nudge = (getattr(ctx, "options", None) or {}).get("tool_nudge")
        state = getattr(job, "tool_nudge", None)
        if not isinstance(nudge, dict) or not isinstance(state, dict) or state.get("sent") or data.get("child_id"):
            return  # Not the butler's turn with a reminder (a turn of a topic, a test's stand-in job), or already sent.
        try:
            after, text, step = nudge.get("after"), str(nudge.get("text") or ""), str(data.get("id") or "")
            if type(after) is not int or after <= 0 or not text or not step:
                return
            seen = state.setdefault("seen", set())
            if step in seen:
                return
            seen.add(step)
            caps = backend_capabilities(self.harness.backend, ctx)
            # Its own hooks remind the butler (tool_budget "hook"), or no supplement reaches the turn.
            if gates.value(caps, "tool_budget") == gates.HOOK or not gates.allows(caps, gates.STEER, ctx) or bridge_tool(data):
                return
            state["calls"] = calls = state.get("calls", 0) + 1
            if calls >= after:
                state["sent"] = True
                background.start(background.CARD_UPDATES, self.send_nudge, ctx, job, text)
        except Exception as exc:  # noqa: BLE001 - a reminder never stands in the way of the turn's events
            self.runtime.log(f"butler tool reminder not counted job=#{job.job_id}: {type(exc).__name__}")

    def send_nudge(self, ctx, job, text):
        """The butler's tool reminder into its running turn, as the Bridge's own words (``internal``: app/steer/steering.py
        deliver_steer), not in the topic's history. One the task cannot take now is not sent at all."""
        mid = "nudge_" + job_key(job.message_id, job.job_id)
        try:
            self.steering.deliver_steer(ctx, job, text, mid, record_history=False, internal=True)
        except (SteerRefused, SteerUncertain) as exc:
            self.runtime.log(f"butler tool reminder not sent job=#{job.job_id}: {type(exc).__name__}")
        except Exception as exc:  # noqa: BLE001 - off the event thread: logged, never raised
            self.runtime.log(f"butler tool reminder failed job=#{job.job_id}: {type(exc).__name__}")
        else:
            self.runtime.log(f"butler tool reminder sent job=#{job.job_id}")

    def interactive_command(self, ctx, content, chat, mid, attachments="", *, top="", by=None, note_only=False, source=None,
                            quoted=""):
        """Whether the message ``mid`` was an answer, a held note or refused as either (said in the topic); False: a
        turn of its own. ``top``: its ``top_message`` (app/butler_reactions.py), quoted from outside the topic's thread,
        whose reactions say which (DONE in, 排队中 kept, CrossMark refused, a continuation's own). ``by``: who sent it (an
        open_id), for the answer it may be (app/questions/questions.py owner_submitted). ``source``: the 轮次来源 the words would run
        with (core/turn_source.py; app/butler/butler_topics.py topic_send stamps the butler's and a lead's): one an agent or the
        Bridge made (app/questions/provenance.py synthetic) is never an answer, only a held note while a question waits (it goes with
        the owner's answer, marked as not his), and the owner is not taken to have spoken. ``note_only``: the same for a
        caller of before ``source`` (W0-1). ``quoted``: the message it quotes, which a message of a top-level topic (the
        butler's family) must be a waiting question's card to answer it (WAVE12 C2)."""
        try:
            return self._interactive_command(ctx, content, chat, mid, attachments, **({"top": top} if top else {}),
                                             by=by, note_only=note_only, source=source, quoted=quoted)
        except (ValueError, OSError, RuntimeError) as exc:
            inbound_ledger.note(ctx.state_dir, mid, "refused", topic_id=ctx.topic_id, reason=f"交互暂未完成：{exc}"[:80])
            self.messenger.reply(ctx, chat, f"交互暂未完成：{exc}", self.voice.key("interaction-error", mid), voice=self.voice)
            butler_reactions.top_refused(self.messenger, ctx.profile, top, self.runtime.log)
            return True

    def _interactive_command(self, ctx, content, chat, mid, attachments="", *, top="", by=None, note_only=False, source=None,
                             quoted=""):
        # The words an agent or the Bridge made (WAVE12 C2, first condition): a held note at most, never an answer.
        note_only = note_only or bool(source and provenance.synthetic(source))
        self.questions.reconcile_checkpoint_questions(ctx, chat)
        # Before the message is routed: it answers, or waits for, only the newest question card.
        fold_older_questions(ctx, [self.questions], topic=(ctx.topic_id, chat))
        timing.mark("cmd_reconcile")
        rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        # Handed on before this message and still not shown: owner_spoke below has not just tried them.
        unshown = {row.get("token") for _, row in rows if triage_flow.unshown(row)}
        released = set()  # Held for the lead until this message: shown to the owner just now, not yet seen (C2, second).
        if triage_flow.ENV is not None and not note_only and any(triage.held(row) for _, row in rows):
            # The owner speaks in a topic whose question the project's lead holds: it is theirs now (the card goes out first, so
            # their message is a note for its answer, not a refusal for a card that was never shown, nor its answer: he has
            # not seen it).
            held = {row.get("token") for _, row in rows if triage.held(row)}
            triage_flow.owner_spoke(triage_flow.ENV, ctx.topic_id, chat)
            rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
            released = {row.get("token") for _, row in rows if row.get("token") in held and not triage.held(row)}
        if any(row.get("native_live_question") is True for _, row in rows) and \
                self.questions.retire_orphaned_live_questions(ctx, chat):
            rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        if triage_flow.ENV is not None and unshown and not note_only:
            # A live question handed on to the owner whose card never went, its task still waiting on it: the card is asked of
            # the task once more, so this message answers it (or is kept as a note) instead of a refusal with nothing to click.
            again = [triage_flow.reshow(triage_flow.ENV, row) for _, row in rows if row.get("token") in unshown]
            if any(again):
                rows = directory_store(ctx.state_dir / "questions").query(topic_id=ctx.topic_id, chat_id=chat, status="pending")
        timing.mark("cmd_questions")
        undelivered = self.questions.undelivered_checkpoint_jobs(ctx, chat)
        timing.mark("cmd_undelivered")
        withheld = [row for _, row in rows if row.get("display_pending") or (row.get("body_delivery_required")
                    and not self.questions.checkpoint_result_delivered(ctx, row))]
        if note_only and not undelivered and withheld and all(triage.held(row) for row in withheld):
            # Words of an agent's for a topic whose question the project's lead holds (never shown to the owner, by design:
            # the triage): held for its answer, the lead's or the owner's (P1-7: it was refused as a card not delivered and
            # lost). The caller is told to answer or hand it on (app/butler/butler_topics.py held_next).
            inbound_ledger.note(ctx.state_dir, mid, "held_note", topic_id=ctx.topic_id)
            waiting = sorted((row for _, row in rows), key=lambda r: r.get("created_at", 0))  # Any of them answered takes it.
            self.questions.hold_note(ctx, chat, content, mid, waiting, attachments=attachments, by=note_by(source),
                                     **({"top": top} if top else {}))
            return True
        top_level = butler_contract.traits(ctx.topic_id, chat).top_level
        if top_level and (undelivered or withheld):
            # Top-level private chat and lead topics accept new requests and synthetic handovers even when an older
            # turn's result or question card failed to deliver; only a reply explicitly quoting that card or one of
            # its turn's Feishu messages is blocked.
            matched_undelivered = [
                job for job in undelivered
                if quoted and quoted in {
                    str(job.get(field) or "")
                    for field in ("card_message_id", "message_id", "reply_to_message_id")
                    if is_feishu_message_id(job.get(field))
                }
            ]
            matched_withheld = [row for row in withheld if quoted and quoted in card_messages(ctx.state_dir, row)]
            if not matched_undelivered and not matched_withheld:
                parts = []
                if undelivered:
                    jobs = [str(job.get("job_id") or "?") for job in undelivered]
                    parts.append("jobs=" + ",".join(jobs[:5]) + (f"(+{len(jobs) - 5})" if len(jobs) > 5 else ""))
                if withheld:
                    tokens = [str(row.get("token") or "")[:10] for row in withheld]
                    parts.append("tokens=" + ",".join(tokens[:5]) + (f"(+{len(tokens) - 5})" if len(tokens) > 5 else ""))
                self.runtime.log(
                    f"top_level skipped undelivered/withheld topic={ctx.topic_id[-8:]} mid={str(mid)[-10:]} "
                    f"note_only={note_only} {' '.join(parts)}"
                )
            undelivered, withheld = matched_undelivered, matched_withheld
        if undelivered or withheld:
            text = ("这一轮有一道问题要你答，但问题卡没发出来，刚又试了一次也没成功；本条没有续接或排队。可以先停止这个任务，再在这里接着说。"
                    if not undelivered and triage_flow.ENV is not None and any(triage_flow.unshown(row) for _, row in rows)
                    else f"原结果或问题卡尚未送达，请先{retry_hint()} 重新投递；本条没有续接或排队。")
            inbound_ledger.note(ctx.state_dir, mid, "refused", topic_id=ctx.topic_id, reason="原结果或问题卡还没送达，本条没有续接或排队")
            self.messenger.reply(ctx, chat, text, self.voice.key("answer-awaiting-result", mid), voice=self.voice)
            butler_reactions.top_refused(self.messenger, ctx.profile, top, self.runtime.log)
            return True
        from covey.core.harness import backend_capabilities
        capabilities = backend_capabilities(self.harness.backend, ctx)
        timing.mark("cmd_capabilities")
        if not (gates.allows(capabilities, gates.QUESTIONS, ctx) or gates.allows(capabilities, gates.STEER, ctx)):
            return False
        pending = self.questions.pending_questions(ctx, chat)
        timing.mark("cmd_pending")
        blocking = pending
        if pending and top_level:
            # The butler's family answers at the chat's top level, where every new request of the owner's is written too: a
            # message answers a question there only when it quotes that question's card (its own or its copy, C2's third
            # condition; the 1eb6728490 swallow took a new request for an answer). Synthetic handovers without a matching
            # quote also pass through rather than being held on an unrelated top-level question.
            blocking = [record for record in pending if quoted and quoted in card_messages(ctx.state_dir, record)]
            if not blocking:
                return False
        # An image sent as the answer reaches the model as its downloaded path; cards show only "附件：图片 1 张".
        if len(blocking) == 1 and len(blocking[0]["questions"]) == 1 and not note_only and blocking[0]["token"] not in released:
            inbound_ledger.note(ctx.state_dir, mid, "answer", topic_id=ctx.topic_id)
            if not note_only:
                source_watch.note_kind(self.runtime, self.harness.spec.name, ctx, mid, chat, by, content, "answer")
            self.questions.submit_answer(ctx, chat, blocking[0]["token"],
                               {"answer_0": content, **({ATTACHMENTS: attachments} if attachments else {})}, mid,
                               **({"top": top} if top else {}), by=self.answerer(by, MESSAGE, mid))
            return True
        if blocking:
            # Several answers are awaited, the words are not the owner's (``note_only``), or the one question was held for
            # the lead until this message (``released``, shown to him only now): keep the message for the first submitted
            # answer, marked whose it is.
            inbound_ledger.note(ctx.state_dir, mid, "held_note", topic_id=ctx.topic_id)
            if not note_only:
                source_watch.note_kind(self.runtime, self.harness.spec.name, ctx, mid, chat, by, content, "held")
            self.questions.hold_note(ctx, chat, content, mid, blocking, attachments=attachments,
                                     **({"by": note_by(source)} if note_only else {}), **({"top": top} if top else {}))
            return True
        return False

    def answerer(self, open_id, channel, message_id=""):
        """The AnswerBy (app/answers.py) of who clicked or wrote, ``open_id``: the owner's party when app/access.py says the
        open_id is his, else of no known party (a group member answering in a topic of his own: kept by its open_id, as
        before W1-B; none of his answers is noted as the owner's)."""
        access = getattr(self.runtime, "access", None)
        try:
            owner = bool(open_id) and access is not None and bool(access.is_owner(open_id))
        except Exception:  # noqa: BLE001 - not known to be his
            owner = False
        return AnswerBy(party=PARTY_OWNER if owner else "", channel=channel, open_id=str(open_id or ""),
                        message_id=str(message_id or ""))

    def interaction_action(self, ctx, event):
        """A click on a question's card (提交回答, 不处理 and its 撤销, an older card's 只发补充说明 and 先问一句, its state, a saved
        answer's check), on a supplement's receipt or a held note's card, or an old process panel's page."""
        raw = action_value(event)
        kind = raw.get("kind")
        if raw.get("topic_id") != ctx.topic_id:
            raise ValueError("操作不属于当前话题")
        event_chat = event.get("chat_id", "")
        chat = event_chat
        mid = event.get("event_id") or event.get("message_id", "")
        fields = form_fields(event)
        if fields is None:
            raise ValueError("表单数据无效，请重新提交")  # card_action_failed shows a ValueError's text.
        token = str(raw.get("token", ""))
        if token and kind not in STEER_KINDS and kind != NOTE_KIND and kind != "bridge_trace":
            try:
                saved_q = read_object(question_path(ctx, token))
            except ValueError:
                saved_q = {}
            if (saved_q and saved_q.get("delivery_chat_id") == event_chat
                    and saved_q.get("chat_id") and saved_q.get("chat_id") != event_chat):
                # Private Feishu DM card delivered for an isolated external-channel topic.
                chat = str(saved_q["chat_id"])
        ui_chat = event_chat
        if kind == 'bridge_question_resume':
            self.questions.resume_saved_answer(ctx, chat, token, mid)
            return True
        if kind == "bridge_question_status":
            # Read under the card lock: a just-acknowledged answer's follow-up may be painting this card.
            def show_status():
                with question_card_lock(question_path(ctx, token)):
                    record = scoped_question(ctx, chat, token)
                    next_job = self.harness.topic_record(ctx, chat, record.get("continuation_job_id"))
                    if next_job and next_job["status"] in {"running", "done", "failed"}:
                        record["delivery_state"] = next_job["status"]
                    self.messenger.publish_card(ctx, ui_chat, mid, clicked_card(event, ctx, record, self.questions.copy_card),
                                                source_message=event.get("message_id", ""), voice=self.voice)
            after_ack(show_status, beside=True)
        elif kind == "bridge_trace":
            raise StaleCard()  # A page control of a task card sent before one page (app/card_actions.py STALE_TEXT).
        elif kind == "bridge_question":
            record = scoped_question(ctx, chat, token)
            if folded(record):
                self.show_folded(ctx, chat, event, token, mid)
                return True
            if record.get("status") != "pending":
                if not (record.get("status") == "submitting" and token in self.questions.answering):
                    self.questions.paint_later(ctx, question_path(ctx, token))
            if raw.get("mode") == "feedback":
                if record.get("status") != "pending":
                    raise ValueError("该组问题已处理，请在本话题继续说明新要求")
                after_ack(lambda: self.messenger.publish_card(ctx, ui_chat, mid, question_feedback_card(record), voice=self.voice),
                          beside=True)
                return True
            if raw.get("mode") == "feedback_submit":
                try:
                    self.questions.submit_question_feedback(ctx, chat, raw["token"], fields.get("feedback"), mid,
                                                            by=self.answerer(event.get("operator_id"), CARD))
                except QuestionFolded:  # Folded between the read above and the answer's own check.
                    self.show_folded(ctx, chat, event, token, mid)
                    return True
                if event.get("message_id"):
                    # After the answer's own follow-up: the feedback card shows where it ended.
                    after_ack(lambda: self.cards.repaint_browse_card(ctx, ui_chat, mid, event["message_id"], clicked_card(
                        event, ctx, scoped_question(ctx, chat, raw["token"]), self.questions.copy_card)))
                return True
            if "page" in raw and type(raw["page"]) is int:  # 下一页 / 上一页 of a group on several pages.
                try:
                    self.questions.turn_page(ctx, chat, token, fields, raw["page"])
                except QuestionFolded:
                    self.show_folded(ctx, chat, event, token, mid)
                return True
            if isinstance(record.get(FORM_FIELDS), dict):  # The earlier pages' fields go with the last page's.
                fields = {**record[FORM_FIELDS], **fields}
            submitted = fields
            try:
                if PICK in raw:  # An option's button on a top-level copy: that option is the answer.
                    fields = picked_fields(record["questions"], fields, raw[PICK])
                elif record.get("status") == "pending":  # 提交回答: with 补充说明, what was left unanswered is skipped.
                    fields = with_note(record["questions"], fields)
                self.questions.submit_answer(ctx, chat, raw["token"], fields, mid, by=self.answerer(event.get("operator_id"), CARD))
            except AnswerIncomplete as exc:
                # On the card clicked, with what was typed kept: a notice in the topic's thread was not seen from its
                # copy at the top level (T631, 2026-11-22). A form on a task card still gets the notice.
                reason = str(exc)
                self.refuse_on_card(ctx, chat, event, token, f"回答还没提交：{reason}", mid, draft=submitted,
                                    elsewhere=lambda _: self.questions.show_answer_notice(ctx, ui_chat, token, reason, mid))
            except QuestionFolded:
                self.show_folded(ctx, chat, event, token, mid)
        elif kind == DELEGATE_KIND:
            self.delegate_question(ctx, chat, event, token, fields, mid)
        elif kind in (SKIP_ALL_KIND, ASK_KIND):  # A card sent before T631: its 补充说明 alone, as 提交回答 sends it.
            self.skip_all(ctx, chat, event, token, fields, mid)
        elif kind == SET_ASIDE_KIND:
            self.set_aside(ctx, chat, event, token, mid)
        elif kind == RESTORE_KIND:
            self.questions.restore(ctx, chat, token, mid)
        elif kind == HOLD_AUTO_KIND:
            self.questions.hold_night_auto(ctx, chat, token, mid)
        elif kind in STEER_KINDS:
            self.steering.steer_action(ctx, chat, event, raw, fields, mid)
        elif kind == NOTE_KIND:
            self.questions.note_action(ctx, chat, raw, mid, by=self.answerer(event.get("operator_id"), CARD))
        return True

    def delegate_question(self, ctx, chat, event, token, fields, mid):
        """One-click delegation on a low-risk regular question card; high-risk cards are strictly refused."""
        record = scoped_question(ctx, chat, token)
        if folded(record):
            self.show_folded(ctx, chat, event, token, mid)
            return
        if record.get("status") != "pending":
            if not (record.get("status") == "submitting" and token in self.questions.answering):
                self.questions.paint_later(ctx, question_path(ctx, token))
            self.questions.submit_answer(ctx, chat, token, fields, mid,
                                         by=self.answerer(event.get("operator_id"), CARD))
            return
        answer = delegate_fields(record, fields)
        try:
            self.questions.submit_answer(ctx, chat, token, answer, mid,
                                         by=self.answerer(event.get("operator_id"), CARD))
        except QuestionFolded:
            self.show_folded(ctx, chat, event, token, mid)

    def skip_all(self, ctx, chat, event, token, fields, mid):
        """只发补充说明 or 先问一句 on a card sent before T631 merged them into 提交回答: every question 不回答此题 and the
        补充说明 sent, through the same answer path as 提交回答 (a runner that still waits for the answer gets it), whatever
        was picked. An empty 补充说明 is refused on the clicked card, which is redrawn (now with 提交回答 alone) with the
        refusal under the form; a small notice card when that card cannot be redrawn (a form on a task card)."""
        record = scoped_question(ctx, chat, token)
        if folded(record):
            self.show_folded(ctx, chat, event, token, mid)
            return
        if record.get("status") != "pending":
            if not (record.get("status") == "submitting" and token in self.questions.answering):
                self.questions.paint_later(ctx, question_path(ctx, token))
            self.questions.submit_answer(ctx, chat, token, fields, mid,  # Refused there, in its own words.
                                         by=self.answerer(event.get("operator_id"), CARD))
            return
        try:
            answer = skip_all_fields(record["questions"], fields)
        except AnswerIncomplete as exc:
            self.refuse_on_card(ctx, chat, event, token, str(exc), mid, draft=fields)
            return
        try:
            self.questions.submit_answer(ctx, chat, token, answer, mid, by=self.answerer(event.get("operator_id"), CARD))
        except QuestionFolded:
            self.show_folded(ctx, chat, event, token, mid)

    def refuse_on_card(self, ctx, chat, event, token, text, mid, *, elsewhere=None, draft=None):
        """Say ``text`` under the form of the clicked card, redrawn whole and still open: the card in the topic, or its
        copy at the top level (app/questions/question_display.py), its fields filled with ``draft``, what the click sent
        (cards/question_cards.py DRAFT), so nothing typed is lost. A form on a task card is not redrawn alone:
        ``elsewhere(text)`` then, by default the small notice card in the topic (show_answer_notice)."""
        source = event.get("message_id", "")
        ui_chat = event.get("chat_id", "") or chat
        with question_card_lock(question_path(ctx, token)):
            current = scoped_question(ctx, chat, token)
            ui_chat = str(current.get("delivery_chat_id") or "") or ui_chat
            build = (standalone_card if source == current.get("question_message_id")
                     else self.questions.copy_card if source == current.get("mirror_message_id") else None)
            if (current.get("status") == "pending" and source and build is not None
                    and self.cards.repaint_browse_card(ctx, ui_chat, mid, source, build(ctx, {
                        **current, "refusal": text, **({DRAFT: draft} if isinstance(draft, dict) else {})}))):
                return
        if elsewhere is None:
            self.questions.show_answer_notice(ctx, ui_chat, token, text, mid)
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
            ui_chat = str(record.get("delivery_chat_id") or "") or chat
            if source and self.cards.repaint_browse_card(ctx, ui_chat, mid, source,
                                                         clicked_card(event, ctx, {**record, "refusal": refusal},
                                                                      self.questions.copy_card)):
                return
            self.questions.paint_question_state(ctx, record)
        raise ValueError(refusal)

