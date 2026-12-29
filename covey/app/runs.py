"""Runs: one job's turn on its Harness's backend.

The prompt (the bridge rules, at system level when the backend has a channel for them,
otherwise in the message; recent history on a fresh session, the message alone on a
continued one; a fork's or a switch's first-run context; the checkpoint file and the
previous status), the native sessions the backend reports (claimed until the result is
settled), and a checkpoint question the turn leaves behind.
"""

from __future__ import annotations

import logging
import dataclasses
import datetime as _dt
import hashlib
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from covey.app import (collab_channel, device_files, knowledge_turn, memory_turn, owner_send, project_context, repo_peers,
                       session_recovery, subagent_recovery, tool_limits, workspace_gists)
from covey.core.statuses import ENDED
from covey.app.sessions import read_session_model
from covey.app.leftovers import stop_task_leftovers
from covey.app.butler import butler_turn
from covey.app.harnesses import filter_listed_fallbacks
from covey.app.prompt_delta import PromptDelta
from covey.app.prompts import (FULL_SHARE, MEMORY_FIX_RULE, MEMORY_LAYER_RULES, MEMORY_RULES, NO_ORIGIN_RULE, REMEMBER_RULE, RESUME_RULES_SAME, bridge_rules, earlier_history,
                                        first_turn_message, member_rules, principles_block, context_full, resume_message,
                                        resume_reminders, workspace_block)
from covey.app.sessions import mark_system_rules, pinned_system_rules, started_with_system_rules
from covey.app.recovery_cards import paint_answered
from covey.app.switch_handoff import capped
from covey.cards.trace_view import BRIDGE_NOTE
from covey.core.attachments import encoded_size, fit_images, native_image_attachments
from covey.core import criteria, devices, exec_targets, model_health, projects, subagents as core_subagents, topic_first, turn_source, turn_words
from covey.core import env as cenv
from covey.core.checkpoint import (LEAD_RULE, TOPIC_GIST_RULE, audit_recovery, card_source_topics, card_summary,
                                            checkpoint_note, checkpoint_rules, gist_note, images_note,
                                            needs_owner, normalize_questions, question_summary, read_checkpoint,
                                            release_user_wait)
from covey.core.harness import (CONSULT, LEAD, TOOL_LIMIT, BridgeContext, JobCancelled, RunCallbacks, RunInputs, RunRequest, RunResult,
                                         backend_capabilities, normalize_run_result)
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.jobs import job_key, topic_job_records, upsert_job_record
from covey.core import memory, timing
from covey.core import principles as owner_principles
from covey.core.butler import is_butler_topic, is_lead, traits
from covey.core.butler_tracks import track_of
from covey.core.metrics import mark
from covey.core.proxy import brief_history, owner_turn_note
from covey.core.redaction import topic_redaction
from covey.core.reply_state import START_GENERATION
from covey.core.result import ERROR_CODES, ExecutionOutcome
from covey.core.saved_results import consume_paused_question_answer, current_generation, observe_verified_reply, run_began
from covey.core.session_guard import claim_native_session, finish_native_session
from covey.core.history_storage import recent_history
from covey.core.state import epoch_seconds, read_json, read_object
from covey.core.topics import proxy_topic, read_topic
from covey.core.trace_store import has_compaction_step

MAX_IN_TURN_FAILOVERS = 2


def _file_size(item) -> int:
    try:
        return Path(item["path"]).stat().st_size
    except OSError:  # Read by the Harness, which reports it.
        return 0


def _megabytes(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


def _why(item, limit: int) -> str:
    return (f"超过单张 {_megabytes(limit)} 的上限" if item["reason"] == "image"
            else "本轮图片合计超过一次请求能带的大小")


def skipped_images_note(skipped, limit: int) -> str:
    """The prompt's note for the images left out: their paths are in the message above it."""
    lines = "\n".join(f"- `{item.get('shown') or item['path']}`（{_megabytes(item['size'])}，{_why(item, limit)}）" for item in skipped)
    return ("\n\n[这些图片没有作为图片附上，只在上文给了路径；需要看时自己用工具处理这个文件（例如先缩小再读取）：\n"
            + lines + "]")


def skipped_images_card_note(skipped, limit: int, at: str, shown: int = 5) -> str:
    """The task card's line for the images left out."""
    names = "；".join(f"{Path(item['path']).name}（{_megabytes(item['size'])}，{_why(item, limit)}）"
                     for item in skipped[:shown])
    more = f"；等共 {len(skipped)} 张" if len(skipped) > shown else ""
    return (f"机器人 {at}：{len(skipped)} 张图片没有直接交给模型：{names}{more}。模型只拿到文件路径，需要时自己读取；"
            "要让模型直接看图，请压缩后重发。")


def log_backend_failure(log, job_id, data) -> None:
    """The ``backend_failure`` event (core/protocol.py) as log lines, in the task runner's log: one line of what failed and
    how the backend ended, then each of its last stderr lines. Only short plain values are written, whatever the event
    holds; never raises."""
    from covey.core.text import cut_middle
    try:
        if not isinstance(data, dict):
            return
        facts = " ".join(f"{name}={str(data[name])[:80].replace(' ', '_')}" for name in (
            "status", "code", "stage", "exception", "reason", "errno", "process_exit_code", "exit_code", "write_size",
            "write_offset", "lost_retries", "bare_400_exhausted", "resume_conflict", "rpc_method", "rpc_code")
            if type(data.get(name)) in (str, int, bool))
        log(f"backend failure job=#{job_id} {facts}")
        lines = [cut_middle(line, 480, 120) for line in data.get("stderr") or () if isinstance(line, str)]
        for line in lines:
            log(f"backend stderr job=#{job_id} | {line}")
        if not lines:
            log(f"backend stderr job=#{job_id} | (nothing)")
    except Exception as exc:  # a diagnosis never decides the turn
        logging.getLogger(__name__).warning("backend diagnostic sink failed: %s", type(exc).__name__)
        return


def proxy_turn_note(ctx, job) -> str:
    """What the owner's own turn in a 代答 topic is told while a batch there waits: that turn's reply is
    sent to the contact (app/proxy.py), and the rules are only in the batches' messages."""
    try:
        contact = (read_topic(ctx).get("proxy") or {}).get("contact")
    except (OSError, ValueError, AttributeError):
        return ""
    return owner_turn_note(ctx.state_dir, contact, job.message_id) if contact else ""


# An ordinary topic's resumed turn whose session has no system-level rules (Runs._with_rules): the stable part of its
# reminder (workspace, memory, principles, the project's memory, the checkpoint contract) goes whole only when it changed,
# every RESUME_RULES_ENV turns, or the session may have lost it; other turns carry one line (RESUME_RULES_SAME) for it.
RESUME_RULES_ENV = "COVEY_RESUME_RULES_EVERY"
DEFAULT_RESUME_RULES_EVERY = 5
# The previous turn ended so: its session holds what the turns before it were given.
RESUME_RULES_KEPT = frozenset({"done", "continued", "waiting_user"})
COMPACTION_STEP = "context_compaction"  # The process step a backend opens for a compaction within a turn.


def resume_rules_every(environ=None) -> int:
    """COVEY_RESUME_RULES_EVERY: the stable part goes whole at least every this many resumed turns; 1 is every turn
    (as before); anything not a whole number of at least 1 is the default."""
    raw = str(cenv.get(RESUME_RULES_ENV, "", environ) or "").strip()
    try:
        every = int(raw)
    except ValueError:
        return DEFAULT_RESUME_RULES_EVERY
    return every if every >= 1 else DEFAULT_RESUME_RULES_EVERY


def ordinary_topic(ctx, job) -> str:
    """The topic of ``job`` when it is an ordinary one, as app/session_recovery.py settle_session tells them; '' for no
    topic, a 代答 one, a project's lead, the butler's and its tracks."""
    topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
    chat_id = str(getattr(job, "chat_id", "") or "")
    if not topic_id or proxy_topic(ctx) or is_lead(topic_id, chat_id) or track_of(topic_id, chat_id) is not None:
        return ""
    return "" if is_butler_topic(topic_id, chat_id) else topic_id


def _job_number(record) -> int:
    try:
        return int(record.get("job_id") or 0)
    except (TypeError, ValueError):
        return 0


def _compacted(state_dir, record) -> bool:
    """Whether the turn of ``record`` had its session compacted (a COMPACTION_STEP in its process snapshot: Claude Code
    and pi report one; Codex reports none). A snapshot that cannot be read counts as compacted."""
    return has_compaction_step(state_dir, record, default_on_error=True)


def _shrunk(previous, before) -> bool:
    """Whether the token counts alone say the session of ``previous`` (a turn's record) may have been compacted, for a
    backend that reports no compaction step (Codex): it ended past FULL_SHARE of its window, where the Harness
    compacts by itself, or with less context than ``before``, the turn before it in the same session. Counts that
    are not known say nothing."""
    tokens, window = previous.get("context_tokens"), previous.get("context_window")
    if type(tokens) is not int or tokens <= 0:
        return False
    if type(window) is int and window > 0 and tokens >= FULL_SHARE * window:
        return True
    earlier = (before or {}).get("context_tokens")
    return type(earlier) is int and earlier > tokens


def _session_lost_to_compaction(ctx, job, topic_id: str, *, session_id: str | None = None, compacting: bool = False) -> bool:
    """Whether this turn is about to compact or follows a turn whose session compacted/shrank."""
    if compacting:
        return True
    session = str(session_id or getattr(job, "session_id", "") or "")
    number = _job_number({"job_id": getattr(job, "job_id", 0)})
    if not session or not topic_id:
        return False
    try:
        earlier = sorted((r for r in topic_job_records(ctx.state_dir, topic_id, readonly=True)
                          if r.get("status") and 0 < _job_number(r) < number
                          and str(r.get("session_id") or "") == session), key=_job_number)
        # A failed attempt may itself compact, but never advances the knowledge cursor.
        for i in range(len(earlier) - 1, -1, -1):
            previous = earlier[i]
            if _compacted(ctx.state_dir, previous) or _shrunk(previous, earlier[i - 1] if i else None):
                return True
            if previous["status"] in knowledge_turn.SEEN_STATUSES:
                break
        return False
    except (OSError, ValueError, TypeError, KeyError):
        return True


def resume_rules_whole(ctx, job, topic_id: str, digest: str, *, session_id: str | None = None, compacting: bool = False) -> bool:
    """Whether ``job``'s resumed turn in ordinary topic ``topic_id`` sends the stable part whole: no earlier turn sent it
    whole in the session ``job`` resumes, it changed since (``digest``), RESUME_RULES_ENV turns have passed, this turn
    is about to compact (``compacting``), or the previous turn (the topic's latest earlier one with a status) did not
    end in RESUME_RULES_KEPT, was in another session, had its session compacted or looks compacted from its token counts
    (``_shrunk``)."""
    if compacting:
        return True
    session = str(session_id or getattr(job, "session_id", "") or "")
    number = _job_number({"job_id": getattr(job, "job_id", 0)})
    earlier = sorted((r for r in topic_job_records(ctx.state_dir, topic_id)
                      if r.get("status") and 0 < _job_number(r) < number), key=_job_number)
    if not session or not earlier:
        return True
    previous = earlier[-1]
    if previous.get("status") not in RESUME_RULES_KEPT or str(previous.get("session_id") or "") != session:
        return True
    if _compacted(ctx.state_dir, previous):
        return True
    before = next((r for r in reversed(earlier[:-1]) if str(r.get("session_id") or "") == session), None)
    if _shrunk(previous, before):
        return True
    whole = next((r for r in reversed(earlier) if r.get("rules_whole") is True), None)
    if whole is None or whole.get("rules_digest") != digest or str(whole.get("session_id") or "") != session:
        return True
    turns = 1 + sum(1 for r in earlier if _job_number(r) > _job_number(whole))
    return turns >= resume_rules_every()


@dataclasses.dataclass
class _Live:
    """What a run's callbacks (Runs._callbacks) read when they are called, not when they are made: the context the
    turn runs in, which a fork, the butler, a ↩️ 回退 and a compaction replace, whether its session has the bridge
    rules at system level, and the pinned system-rules text to record on a newly observed session."""
    ctx: BridgeContext
    rules_session: bool = False
    system_rules_text: str = ""


class Runs:
    """- ``harness``: whose backend runs the turn, and its session pattern.
    - ``runtime``: the log.
    - ``interaction``: receives the backend's structured events.
    - ``forks`` / ``switch``: the first run of a forked or switched topic.
    - ``cards``: the card of the answered task a checkpoint continuation continues.
    - ``questions``: a checkpoint question the turn leaves behind.
    - ``compaction``: a compaction request (the butler's) the turn takes.
    - ``rewinds``: a ↩️ 回退 the turn resumes for, and its prompt.
    - ``record_job_state``: the Harness's job-state recorder (late-bound: it sits above).
    """

    def __init__(self, harness, *, runtime, interaction, forks, switch, cards, questions, compaction, rewinds,
                 record_job_state) -> None:
        self.harness = harness
        self.runtime = runtime
        self.interaction = interaction
        self.forks = forks
        self.switch = switch
        self.cards = cards
        self.questions = questions
        self.compaction = compaction
        self.rewinds = rewinds
        self.record_job_state = record_job_state

    def _prompt_notes(self, ctx: BridgeContext, job: ReplyJob | None = None) -> tuple[str, ...]:
        """Backend constraints plus active project member handoff rules (app/prompts.py member_rules)."""
        notes = tuple(getattr(self.harness.backend, "prompt_notes", lambda ctx: ())(ctx))
        if proxy_topic(ctx):
            return notes
        topic_id = (job.topic_id if job is not None else "") or ctx.topic_id
        chat_id = job.chat_id if job is not None else ""
        # A member topic of an active project hands each turn back to its lead: whom it reports to (app/prompts.py member_rules).
        member = projects.active_member(ctx.state_dir, topic_id, chat_id)
        return (*notes, *member_rules(member.get("name", ""))) if member else notes

    def bridge_rules(self, ctx: BridgeContext, job: ReplyJob | None = None, *, fresh: bool = False) -> str:
        """The rules of ``job``'s turn; ``fresh``: a new session's, which alone carry the workspace's recent topics
        (app/workspace_gists.py, COVEY_WORKSPACE_GISTS)."""
        return bridge_rules(
            backend_name=self.harness.spec.prompt_agent_name,
            workspace_name=ctx.workspace_name,
            workdir=ctx.workdir, device=ctx.device, remote_workdir=ctx.remote_workdir,
            runtime_note=self.harness.backend.prompt_runtime_note(ctx),
            notes=self._prompt_notes(ctx, job),
            principles=self.principles(ctx, job),
            project=project_context.block(ctx, job, resumed=False),
            knowledge_text=knowledge_turn.block(ctx, job, owner_turn=lambda: self.owner_turn(ctx, job), resumed=False),
            remember=knowledge_turn.remembers(ctx, job, owner_turn=lambda: self.owner_turn(ctx, job)),
            memory_text=memory_turn.block(ctx, job, owner_turn=lambda: self.owner_turn(ctx, job)),
            memory_fix=memory_turn.fix_rule(ctx, job, lambda: self.owner_turn(ctx, job)),
            proxy=proxy_topic(ctx),
            gists=workspace_gists.block(ctx, job, owner_turn=lambda: self.owner_turn(ctx, job)) if fresh else "",
            checkpoint=self.checkpoint_rules(ctx, job),
        )

    def fixed_rules(self, ctx: BridgeContext, job: ReplyJob, *, extra=None) -> str:
        """The rules every turn of an ordinary topic shares (constraints, workspace, checkpoint contract), for the system
        level; the memory, principles, project memory and knowledge entries change and go in the turn (_changing_rules)."""
        if extra is None:
            extra, _ = self._turn_extras(ctx, job)
        guide = "\n".join((*MEMORY_RULES, *MEMORY_LAYER_RULES, NO_ORIGIN_RULE)) if memory_turn.active(ctx) else ""
        fixed = bridge_rules(
            backend_name=self.harness.spec.prompt_agent_name,
            workspace_name=ctx.workspace_name,
            workdir=ctx.workdir, device=ctx.device, remote_workdir=ctx.remote_workdir,
            runtime_note=self.harness.backend.prompt_runtime_note(ctx),
            notes=self._prompt_notes(ctx, job),
            checkpoint=self.checkpoint_rules(ctx, job),
        )
        return fixed + ("\n\n" + guide if guide else "") + extra

    def _turn_extras(self, ctx, job):
        """Separate conditional instructions from the current gist, waiting helpers and owner updates."""
        if not getattr(job, "checkpoint_path", None):
            return "", ""
        gist = self._gist_note(ctx, job)
        heading = "\n\n" + TOPIC_GIST_RULE if gist else ""
        # Only the owner can initiate a handoff or collaboration. Never pin that offer to the session.
        dynamic = gist.removeprefix(heading) + self._ask_note(ctx, job) + self._collab_note(ctx, job)
        return heading + self._revisit_note(ctx, job), dynamic

    def _prompt_delta(self, ctx, job, session_id, compacting):
        """Only a continuous, successful, uncompacted session can rely on the preceding prompt."""
        topic = job.topic_id or ctx.topic_id
        session = session_id or getattr(job, "session_id", "")
        if not session or compacting or ctx.options.get("resume_at"):
            return PromptDelta()
        try:
            earlier = sorted((r for r in topic_job_records(ctx.state_dir, topic, readonly=True)
                              if r.get("status") and 0 < _job_number(r) < job.job_id), key=_job_number)
            if earlier:
                last = earlier[-1]
                before = next((r for r in reversed(earlier[:-1]) if r.get("session_id") == session), None)
                if (last.get("status") in RESUME_RULES_KEPT and last.get("session_id") == session
                        and not _compacted(ctx.state_dir, last) and not _shrunk(last, before)):
                    return PromptDelta(last.get("prompt_parts"))
        except (OSError, TypeError, ValueError) as exc:
            self.runtime.log(f"prompt history unavailable: {type(exc).__name__}")
        return PromptDelta()

    def _save_delta(self, ctx, job, delta):
        try:
            upsert_job_record(ctx.state_dir, job_key(job.message_id, job.job_id), prompt_parts=delta.current)
        except (OSError, ValueError) as exc:
            self.runtime.log(f"prompt fingerprints unavailable: {type(exc).__name__}")

    def _changing_rules(self, ctx: BridgeContext, job: ReplyJob, *, fresh: bool, updated_fixed: str = "",
                        session_id: str | None = None, compacting: bool = False, pinned: str = "") -> str:
        """The fixed prefix remains pinned. Send a changed version once, or again after losing context."""
        owner = lambda: self.owner_turn(ctx, job)  # noqa: E731
        delta = PromptDelta() if fresh else self._prompt_delta(ctx, job, session_id, compacting)
        fixed = updated_fixed or pinned
        changed = delta.changed("fixed", fixed)
        memory_text, kept_memory = memory_turn.block_with_items(ctx, job, owner_turn=owner, delta=delta, rules=False)
        memory_turn.record(ctx, job, owner, self.runtime.log, kept=kept_memory)
        principles = self.principles(ctx, job)
        project = project_context.block(ctx, job, resumed=bool(delta.previous), delta=delta)
        parts = []
        if changed and (updated_fixed or "fixed" in delta.previous):
            parts.append(fixed)
        if memory_text:
            parts.append(memory_text)
        if delta.changed("principles", principles) and principles:
            parts.append(principles)
        if project:
            parts.append(project)  # Each section has its own fingerprint in project_context.block.
        self._save_delta(ctx, job, delta)
        if not parts and not fresh:
            parts.append(RESUME_RULES_SAME)
        # Knowledge has its own cursor. A failed attempt or a pre-upgrade session without
        # prompt fingerprints must not replay the whole library on the next successful turn.
        resume_knowledge = not fresh and not ctx.options.get("resume_at") and (
            bool(delta.previous) or not _session_lost_to_compaction(
                ctx, job, ordinary_topic(ctx, job), session_id=session_id, compacting=compacting))
        parts.append(knowledge_turn.block(ctx, job, owner_turn=owner, resumed=resume_knowledge))
        if fresh:
            parts.append(workspace_gists.block(ctx, job, owner_turn=owner))
        if knowledge_turn.remembers(ctx, job, owner_turn=owner):
            parts.append(REMEMBER_RULE)
        if memory_turn.fix_rule(ctx, job, owner):
            parts.append(MEMORY_FIX_RULE)
        return "".join("\n\n" + part for part in parts if part)

    @staticmethod
    def slim(ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job``'s turn is the butler's or a lead's (Traits.own_turn): it answers and dispatches, so its
        checkpoint contract has no steps, delivery or images (``checkpoint_rules``). No job: a topic's."""
        return job is not None and traits(job.topic_id or ctx.topic_id, job.chat_id).own_turn

    @staticmethod
    def lead_turn(ctx: BridgeContext, job: ReplyJob | None) -> bool:
        if ctx.options.get(TOOL_LIMIT) == LEAD:
            return True
        return job is not None and is_lead(job.topic_id or ctx.topic_id, job.chat_id)

    def checkpoint_rules(self, ctx: BridgeContext, job: ReplyJob | None, *, resumed: bool = False) -> str:
        """The checkpoint contract of ``job``'s turn (core/checkpoint.py checkpoint_rules, 5.9 row 7): the part every turn
        uses for a ``slim`` one; LEAD_RULE for a project's lead; all of it at the head of a topic's new session. A topic's
        ``resumed`` turn is reminded of the part every turn uses and of what the topic uses (``_used``)."""
        if ctx.options.get(TOOL_LIMIT) == CONSULT:
            return collab_channel.RULES  # A 协作 ask: no checkpoint at all (app/tool_limits.py CONSULT).
        if self.lead_turn(ctx, job):
            return LEAD_RULE
        if self.slim(ctx, job):
            return checkpoint_rules(steps=False, delivery=False, images=False)
        first = topic_first.enabled()
        if not resumed or job is None:
            return checkpoint_rules(topic_first=first)
        steps, delivery, images = self._used(ctx, job)
        return checkpoint_rules(steps=steps, delivery=delivery, images=images, topic_first=first)

    def _used(self, ctx: BridgeContext, job: ReplyJob) -> tuple[bool, bool, bool]:
        """(steps, delivery, images): whether a turn of the topic before ``job`` listed steps (a long task), whether one
        changed code (it wrote a delivery, or the Bridge saw it change files: its diff), and whether the owner's words
        of this turn are about an image to show at once (core/checkpoint.py IMAGE_WORDS)."""
        images = bool(images_note(job.user_text))
        try:
            records = [record for record in self.harness.topic_records(ctx, job.chat_id)
                       if record.get("message_id") != job.message_id]
        except (OSError, ValueError, AttributeError):  # Unreadable: remind of all of it, as before the split.
            return True, True, True
        return (any(record.get("steps") for record in records),
                any(record.get("delivery") or record.get("diff_json_path") for record in records), images)

    def principles(self, ctx: BridgeContext, job: ReplyJob | None) -> str:
        """The owner's principles block for ``job``'s turn (core/principles.py): ctx's workspace's always (the
        project's conventions, whoever asks), 通用 only on the owner's own turn (``owner_turn``: a colleague's topic
        in a group does not read the owner's personal preferences); '' when there are none, and for a 代答 topic,
        whose replies go to other people as the owner."""
        if proxy_topic(ctx) or memory.enabled():  # With COVEY_MEMORY=1 they are in the one memory block (app/memory_turn.py).
            return ""
        owner, workspace = owner_principles.for_turn(ctx.state_dir, ctx.workspace_name)
        return principles_block(owner if self.owner_turn(ctx, job) else [], workspace, ctx.workspace_name)

    def owner_turn(self, ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job`` is the owner's own turn: the butler's always, else as app/access.py says from its
        sender (rule 11); a task runner has the Bridge's owner and state too (app/runner.py). No job: not."""
        if job is None:
            return False
        if is_butler_topic(job.topic_id or ctx.topic_id, job.chat_id):
            return True
        return self.runtime.access.owner_turn(job.chat_id, getattr(job, "sender_id", ""))

    def generate_reply_for_worker(
        self,
        ctx: BridgeContext,
        job: ReplyJob,
        session_id: str | None,
        progress_callback: Callable[[str, bool], None] | None,
        *,
        reuse_receipts: bool = False,
    ) -> RunResult:
        job.bridge_run_id = job.bridge_run_id or str(uuid.uuid4())
        job.native_session_claims = set()
        job.session_touched = False
        job.session_dropped = False
        job.session_dropped_untouched = False
        job.tool_events_emitted = 0
        job.result_backend = self.harness.spec.name
        job.last_backend_control = None
        live = _Live(ctx)
        if isinstance(job.recovery_context, dict) and "native_question_continuation" in job.recovery_context:
            session_id = consume_paused_question_answer(ctx, job, self.harness.spec.name, session_id)
        callbacks = self._callbacks(live, job, session_id)
        prev_reuse = getattr(job, "lead_reuse_receipts", False)
        if reuse_receipts:
            job.lead_reuse_receipts = True
        try:
            prompt, rules, system, attachments = self._prompt(live, job, session_id)
        finally:
            if reuse_receipts:
                job.lead_reuse_receipts = prev_reuse
        cancel = getattr(job, "cancel_event", None)
        if cancel is not None and cancel.is_set():
            # Stopped (or a SIGTERM) while the prompt was made, as during a 换配置 handoff summary (up to 3 minutes):
            # no new Harness starts; the worker ends the turn as cancelled or interrupted.
            raise JobCancelled("任务在开始执行前停止")
        refused = self._refusal(live.ctx, session_id, job)
        if refused is not None:
            return refused
        if session_id:
            callbacks.session(session_id)
        live.ctx = self.compaction.turn_context(live.ctx, job, session_id)
        live.ctx = devices.spawn_extras(live.ctx, job.checkpoint_path)  # A device's checkpoint mirror and seed file.
        return self._run(live.ctx, job, session_id, progress_callback, callbacks, prompt, rules if system else "",
                         attachments, live=live)

    def _callbacks(self, live: _Live, job: ReplyJob, session_id: str | None) -> RunCallbacks:
        """The run's callbacks: the backend's control, native sessions (claimed; marked as having the bridge rules
        at system level when ``live`` says so), process and verified reply, and its structured events (the status
        line's model requests and a ↩️ 回退's prompt here, the rest to Interaction). They read ``live`` when they are
        called: a fork, the butler, a 回退 and a compaction replace the context after they are made."""

        def observe_control(control):
            job.backend_control = control
            if control is not None:
                job.last_backend_control = control

        def observe_session(sid):
            if self.harness.spec.session_pattern.fullmatch(sid):
                claim_native_session(live.ctx, self.harness.spec.name, sid, job.bridge_run_id)
                job.native_session_claims.add(sid)
                job.session_id = sid
                # Observation is not permission to activate a topic session.
                if live.rules_session and sid != session_id:
                    try:
                        mark_system_rules(live.ctx, self.harness.spec.name, sid, live.system_rules_text)
                    except (OSError, ValueError) as exc:  # Unmarked only costs the fuller message.
                        self.runtime.log(f"session {sid} not marked: {type(exc).__name__}")

        def observe_process(process):
            job.backend_process = process
            if process is not None:
                mark(job, 'backend_started')
                if job.execution_started:
                    upsert_job_record(live.ctx.state_dir, job.message_id, timings=job.timings)

        def observe_event(kind, data, control):
            if kind == "model_request":  # Only the status line hears of it; the trace has nothing to show.
                if job.activity_monitor is not None:
                    job.activity_monitor.request()
                return None
            if kind == "backend_failure":  # Only the log hears of it.
                log_backend_failure(self.runtime.log, job.job_id, data)
                return None
            if kind == "prompt_read":  # The turn a ↩️ 回退 would drop starts here (app/rewind.py).
                try:
                    self.rewinds.prompt_read(live.ctx, job, data)
                except (OSError, ValueError) as exc:
                    self.runtime.log(f"prompt of job=#{job.job_id} not recorded: {type(exc).__name__}")
                return None
            if kind in ("tool", "agent_state", "question"):
                job.tool_events_emitted = int(getattr(job, "tool_events_emitted", 0) or 0) + 1
            return self.interaction.structured_harness_event(live.ctx, job, kind, data, control)

        return RunCallbacks(
            event=observe_event,
            session=observe_session,
            control=observe_control,
            process=observe_process,
            verified_reply=lambda reply: observe_verified_reply(live.ctx, job, self.harness.spec.name, reply),
        )

    def _prompt(self, live: _Live, job: ReplyJob, session_id: str | None):
        """(prompt, rules, whether the backend takes them at system level, image attachments) of the turn; sets
        ``live``'s context (a fork's first run and the butler's turn replace it) and whether its session has the
        rules at system level."""
        fresh = not session_id
        # What the turn may do (app/tool_limits.py), in its context before anything of it runs.
        live.ctx = tool_limits.limited(self.runtime.access, live.ctx, job, self.runtime.log)
        # A fork replaces ctx; the callbacks read it when they are called.
        live.ctx, prompt = self._turn_message(live.ctx, job, session_id)
        # A rewind loses what the dropped prompt supplied. Resolve it after fork selection
        # and before either the lead pack or an ordinary topic picks a delta baseline.
        live.ctx = self.rewinds.turn_context(live.ctx, job, session_id)
        # The butler's turn (app/butler.py): its rules and snapshot open the message, its Bridge tools
        # join the run; the whole snapshot on a new session and on one compacted before this turn.
        live.ctx, prompt = butler_turn(live.ctx, job, prompt, session_id, self.compaction, self.runtime.log, self.harness)
        ctx = live.ctx
        fresh = fresh and not ctx.options.get("track_fork")  # A track's fork has its source's conversation and rules.
        caps = backend_capabilities(self.harness.backend, ctx)
        # System-level rules only for an ordinary topic on this machine: the turn's context file is read there.
        system = (caps.system_instructions and bool(ordinary_topic(ctx, job)) and not ctx.device
                  and ctx.options.get(TOOL_LIMIT) != CONSULT)
        # A native session keeps the system rules of its first invocation: a new one starts with them, a resumed one
        # has them only if it started with them. A fork's rules name its source topic's context file: its message
        # carries them instead.
        source = session_id or ctx.options.get("fork_session")
        live.rules_session = system and (caps.managed_system_instructions or not source or (
            bool(session_id) and started_with_system_rules(ctx, self.harness.spec.name, session_id)))
        updated_fixed = ""
        dynamic = None
        if live.rules_session:
            # At system level only the part every turn of the topic shares, pinned per session so mid-session
            # config/wording changes never bust the session's prompt cache; updates travel in the turn's context.
            extra, dynamic = self._turn_extras(ctx, job)
            current_fixed = self.fixed_rules(ctx, job, extra=extra)
            if session_id:
                pinned = pinned_system_rules(ctx, self.harness.spec.name, session_id)
                if pinned:
                    rules = pinned
                    if pinned != current_fixed:
                        updated_fixed = current_fixed
                else:
                    rules = current_fixed
                    try:
                        mark_system_rules(ctx, self.harness.spec.name, session_id, current_fixed)
                    except (OSError, ValueError) as exc:
                        self.runtime.log(f"session {session_id} rules not backfilled: {type(exc).__name__}")
            else:
                rules = current_fixed
            live.system_rules_text = rules
        else:
            live.system_rules_text = ""
            rules = self.bridge_rules(ctx, job, fresh=fresh)
        compacting = bool(session_id and self.compaction.will_compact(ctx, session_id))
        prompt = self._with_rules(ctx, job, prompt, rules, fresh=fresh, rules_session=live.rules_session,
                                  updated_fixed=updated_fixed, session_id=session_id, compacting=compacting)
        if ctx.options.get(TOOL_LIMIT) == CONSULT:
            # A 协作 ask: no checkpoint file, no context or repository note; its limit's words last.
            prompt += collab_channel.record_note(ctx) + tool_limits.note(ctx)
        else:
            prompt += self._checkpoint_note(ctx, job, dynamic=dynamic) + self._lane_note(ctx, job) + self._context_note(ctx, job, session_id) + self._repo_note(ctx, job) + self._subagents_note(ctx, job) + tool_limits.note(ctx)
        attachments = self._image_attachments(ctx, prompt)
        if ctx.device:
            prompt, attachments, live.ctx = self._stage_attachments(ctx, job, prompt, attachments)
        prompt, attachments = self._fit_images(live.ctx, job, caps, prompt, attachments)
        return prompt, rules, live.rules_session, attachments

    def _lane_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """Inject the topic's main/side lane into every turn prompt when COVEY_SIDE_QUIET is enabled."""
        if self.slim(ctx, job) or proxy_topic(ctx):
            return ""
        topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
        if not topic_id:
            return ""
        from covey.app import lane_routing
        try:
            return lane_routing.turn_lane_note(ctx.state_dir, topic_id, chat_id=str(job.chat_id or ""))
        except (OSError, ValueError):
            return ""

    def _subagents_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """R6: Attach independently tracked active/newly-completed subagents to every ordinary topic turn."""
        if self.slim(ctx, job) or proxy_topic(ctx):
            return ""
        topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
        if not topic_id:
            return ""
        try:
            records = self.harness.topic_records(ctx, job.chat_id)
            sids = core_subagents.topic_session_ids(ctx.state_dir, topic_id, records)
            return core_subagents.prompt_block(ctx.state_dir, topic_id, sids)
        except (OSError, ValueError):  # never block a turn
            return ""

    def _stage_attachments(self, ctx: BridgeContext, job: ReplyJob, prompt: str, attachments):
        """(prompt, attachments, context) of a device turn with the files the prompt names put on the device (app/device_files.py):
        the prompt names the copies, an image gains its ``device_path``, and the directory they are in is the context's
        ``device_incoming`` (Codex's workspace reader may read it). Files left out are one line on the task card and in the log."""
        staged = device_files.stage(ctx, job, prompt, attachments)
        if staged.put or staged.skipped:
            self.runtime.log(f"device attachments job=#{job.job_id} device={ctx.device} put={len(staged.put)} "
                             f"skipped={len(staged.skipped)} bytes={sum(size for _, size, _ in staged.put)}")
        line = staged.card_line(ctx.device)
        if line:
            try:
                self._bridge_note(ctx, job, "bridge-device-files", line)
            except Exception as exc:  # noqa: BLE001 - the turn goes on; only the card line failed
                self.runtime.log(f"device attachments note not shown: {type(exc).__name__}")
        if staged.directory:
            ctx = dataclasses.replace(ctx, options={**ctx.options, "device_incoming": staged.directory})
        return staged.prompt, staged.attachments, ctx

    def _device_refusal(self, ctx: BridgeContext, job: ReplyJob | None) -> str:
        """Why a turn on ``ctx.device`` may not start, or '': the device is not in devices.json, not for this chat's space
        (``Access.allows_device``), not for this Harness, or does not answer that its directory is there (one shim
        ``stat``, 5 seconds)."""
        try:
            device = devices.current().device(ctx.device)
        except devices.UnknownDevice:
            return f"本话题的工作区在设备 {ctx.device} 上，但 devices.json 里没有这台设备（或没有打开 COVEY_DEVICES），本轮没有启动。"
        chat_id = getattr(job, "chat_id", "") or read_topic(ctx).get("chat_id", "")
        if not self.runtime.access.allows_device(chat_id, device):
            return f"设备 {ctx.device} 不允许在这个聊天里使用（devices.json 的 spaces），本轮没有启动。"
        if self.harness.spec.name not in device.harnesses:
            return f"设备 {ctx.device} 没有声明 {self.harness.spec.title}（devices.json 的 harnesses），本轮没有启动。"
        state, why = devices.check_dir(ctx.state_dir, ctx.device, ctx.remote_workdir)
        if state == "offline":  # Not queued, not run here either: the card's retry button asks again.
            return turn_words.device_unreachable(ctx.device, why.partition("（")[2].rstrip("）") or "没有答复")
        return "" if state == "ok" else why + "，本轮没有启动。"

    def _refusal(self, ctx: BridgeContext, session_id: str | None, job: ReplyJob | None = None) -> RunResult | None:
        """The failed result of a turn that may not start (its workdir is missing, or redaction is on where the
        Harness cannot do it), or None when it may. A device's directory is the device's to answer
        (``_device_refusal``); the hub's stand-in never exists."""
        if ctx.device:
            detail = self._device_refusal(ctx, job)
            if detail:
                outcome = ExecutionOutcome("failed", "workdir_missing", cleanup_confirmed=True,
                                           protection_confirmed=True, session_untouched=True)
                return RunResult(outcome.summary(detail), session_id, True, None, outcome, failure_detail=detail)
        elif not Path(ctx.workdir).is_dir():
            # Every backend would fail to start here, each with a generic transport error.
            outcome = ExecutionOutcome("failed", "workdir_missing", cleanup_confirmed=True,
                                       protection_confirmed=True, session_untouched=True)
            return RunResult(outcome.summary(), session_id, True, None, outcome)
        refused = self._redaction_refusal(ctx)
        if refused:
            # Never sent unredacted: a Harness without the relay does not start (core/redaction.py).
            outcome = ExecutionOutcome("failed", "redaction_failed", cleanup_confirmed=True,
                                       protection_confirmed=True, session_untouched=True)
            return RunResult(outcome.summary(refused), session_id, True, None, outcome, failure_detail=refused)
        refused = self._limit_refusal(ctx)
        if refused:
            # A member's turn of a read-only group never runs where it could do more (app/tool_limits.py READ).
            outcome = ExecutionOutcome("failed", "read_only_refused", cleanup_confirmed=True,
                                       protection_confirmed=True, session_untouched=True)
            return RunResult(outcome.summary(refused), session_id, True, None, outcome, failure_detail=refused)
        return None

    def _backend_refusal(self, ctx: BridgeContext):
        """The backend's own refusal of the turn (BackendRuntime.start_refusal), or None; one that fails is none."""
        check = getattr(self.harness.backend, "start_refusal", None)
        try:
            found = check(ctx) if callable(check) else None
        except Exception as exc:  # noqa: BLE001 - a check never stops a turn
            self.runtime.log(f"start check of {self.harness.spec.name} failed: {type(exc).__name__}")
            return None
        if (not isinstance(found, tuple) or len(found) not in (3, 4) or found[0] not in ERROR_CODES or not found[0]
                or not isinstance(found[1], str)):
            return None
        return found

    def _limit_refusal(self, ctx: BridgeContext) -> str:
        """Why the turn may not start for its limit (app/tool_limits.py refusal), or '' when it may."""
        return tool_limits.refusal(ctx, backend_capabilities(self.harness.backend, ctx), self.harness.spec.title)

    def _same_harness_fallbacks(self, ctx: BridgeContext, tried: set[str]) -> list[tuple[str, dict]]:
        """Healthy same-harness fallback ``(model, entry)`` candidates from the cached launch catalog."""
        harness_name = self.harness.spec.name
        catalog_path = Path(ctx.state_dir) / "launch-models" / f"{harness_name}.json"
        try:
            saved = read_json(catalog_path)
            models = saved.get("models") if isinstance(saved, dict) else None
        except (OSError, ValueError, TypeError):
            return []
        if not isinstance(models, dict) or not models:
            return []
        choices = {f"{harness_name}:{m}": {**row, "harness": harness_name, "model": m}
                   for m, row in models.items() if isinstance(row, dict)}
        first = tuple(ctx.options.get("models_first") or ())
        fb_list = filter_listed_fallbacks(
            ctx.state_dir,
            harness_name,
            tuple(ctx.options.get("fallback_models") or ()),
            log=getattr(getattr(self, "runtime", None), "log", None),
        )
        ordered = model_health.ordered_fallbacks(
            ctx.state_dir,
            harness_name,
            ctx.model,
            choices,
            models_first={harness_name: first} if first else None,
            fallback_list=fb_list,
            same_harness_only=True,
            configured_only=True,
            exclude={(harness_name, m) for m in tried},
        )
        return [(model, entry) for _, model, _, entry in ordered]

    @staticmethod
    def _compatible_effort(entry: dict, current_effort: str) -> str:
        levels = entry.get("levels") or []
        if not levels:
            return ""
        if current_effort and current_effort in levels:
            return current_effort
        return str(entry.get("recommended") or entry.get("default") or levels[0])

    @staticmethod
    def _same_session_family(prev_model: str, next_model: str) -> bool:
        """Whether ``prev_model`` and ``next_model`` share gateway route and model family so an untouched
        native session can safely resume without cross-provider / encrypted-reasoning mismatch."""
        a, b = str(prev_model or "").strip().lower(), str(next_model or "").strip().lower()
        if not a or not b:
            return False
        gw_a = a.split("/", 1)[0] if "/" in a else ""
        gw_b = b.split("/", 1)[0] if "/" in b else ""
        if gw_a != gw_b:
            return False
        tail_a, tail_b = a.rsplit("/", 1)[-1], b.rsplit("/", 1)[-1]
        for fam in ("claude", "gemini", "gpt", "deepseek", "qwen", "kimi"):
            if (fam in tail_a) != (fam in tail_b):
                return False
        return True

    def _switch_to_fallback(
        self,
        ctx: BridgeContext,
        job: ReplyJob,
        session_id: str | None,
        callbacks,
        prompt: str,
        system_rules: str,
        attachments,
        *,
        fb_model: str,
        fb_effort: str,
        untouched_prev: bool,
        live: _Live | None,
    ) -> tuple[BridgeContext, str | None, str, str, tuple, bool]:
        """Switch the current turn (not ``topic.json``) onto ``fb_model`` / ``fb_effort``, preserving ``session_id``
        when ``untouched_prev`` and ``_same_session_family`` hold, or cleanly releasing ``session_id`` and rebuilding
        a fresh-session prompt with recent history."""
        prev_model = ctx.model
        owner_model = read_session_model(ctx.session_path, session_id) or prev_model
        keep_session = bool(session_id) and untouched_prev and self._same_session_family(owner_model, fb_model)
        for claimed in list(job.native_session_claims):
            try:
                finish_native_session(
                    ctx, self.harness.spec.name, claimed, job.bridge_run_id,
                    allow_resume=bool(claimed == session_id and untouched_prev),
                )
            except (OSError, ValueError):
                pass
        ctx = dataclasses.replace(ctx, model=fb_model, effort=fb_effort)
        if live is not None:
            live.ctx = ctx
        job.model = fb_model
        job.effort = fb_effort
        job.backend_retry = {}
        job.verified_reply = None
        if not getattr(job, "verified_result_key", "") and not run_began(ctx.state_dir, job_key(job.message_id, job.job_id)):
            job.bridge_run_id = str(uuid.uuid4())
        job.native_session_claims = set()
        if not keep_session and session_id is not None:
            session_id = None
            job.session_id = None
            job.session_dropped = True
            job.session_dropped_untouched = bool(untouched_prev)
            if live is not None:
                prompt, rules, system, attachments = self._prompt(live, job, None)
                live.ctx = devices.spawn_extras(live.ctx, job.checkpoint_path)
                ctx = live.ctx
                system_rules = rules if system else ""
        else:
            job.session_id = session_id
            if session_id:
                callbacks.session(session_id)
        try:
            upsert_job_record(ctx.state_dir, job.message_id, model=fb_model, effort=fb_effort)
        except OSError:
            pass
        return ctx, session_id, prompt, system_rules, attachments, keep_session

    def _run(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None, progress_callback, callbacks, prompt: str,
             system_rules: str, attachments, *, live: _Live | None = None) -> RunResult:
        """The turn on the backend, skipping a cooling-down model or failing over in-turn without mutating ``topic.json``.

        Each backend invocation starts at the generation the job's saved results are at (``_at_saved_generation``): 1
        for a job's first run, further on for a second run of the same job under the same ``bridge_run_id`` (in-turn
        failover after an initial revocation, or a rerun of the same job), whose first run's revocation moved the store
        on. A second run left at 1 would save its reply a generation behind the store, which refuses it, and the turn
        would end ``storage_failed``.
        """
        # The turn's own message alone (as _turn_message takes it: attachments and quotes included; an answer's words
        # without its card), for a session with the rules at system level: the rest of ``prompt`` is the turn's context.
        words = (job.recovery_context or {}).get("submitted_words", job.prompt_text or job.user_text)
        tried = {str(ctx.model or "")}
        failovers = 0
        resume_rebuilds = 0
        if (
            ctx.model
            and not job.cancel_event.is_set()
            and not getattr(job, "interrupted", False)
            and ctx.options.get(TOOL_LIMIT) != CONSULT
        ):
            cooling, info = model_health.is_cooling_down(ctx.state_dir, self.harness.spec.name, ctx.model)
            if cooling:
                candidates = self._same_harness_fallbacks(ctx, tried)
                if candidates:
                    fb_model, fb_entry = candidates[0]
                    fb_effort = self._compatible_effort(fb_entry, ctx.effort)
                    prev_model = ctx.model
                    tried.add(fb_model)
                    ctx, session_id, prompt, system_rules, attachments, keep_session = self._switch_to_fallback(
                        ctx, job, session_id, callbacks, prompt, system_rules, attachments,
                        fb_model=fb_model, fb_effort=fb_effort, untouched_prev=True, live=live,
                    )
                    why = model_health.error_label(str(info.get("error") or ""))
                    self.runtime.log(f"cooldown model skip job=#{job.job_id} harness={self.harness.spec.name} "
                                     f"from={prev_model} to={fb_model} keep_session={keep_session}")
                    try:
                        self._bridge_note(ctx, job, "bridge-failover-cooldown",
                                          f"模型 {prev_model} 仍在冷却中（{why}），本轮临时改用 {fb_model}")
                    except Exception as exc:
                        logging.getLogger(__name__).warning("cooldown skip card update failed: %s", type(exc).__name__)
        if (
            session_id
            and ctx.model
            and not job.cancel_event.is_set()
            and not getattr(job, "interrupted", False)
        ):
            owner_model = read_session_model(ctx.session_path, session_id)
            if owner_model and not self._same_session_family(owner_model, ctx.model):
                for claimed in list(job.native_session_claims):
                    try:
                        finish_native_session(ctx, self.harness.spec.name, claimed, job.bridge_run_id, allow_resume=True)
                    except (OSError, ValueError):
                        pass
                session_id = None
                job.session_id = None
                job.session_dropped = True
                job.session_dropped_untouched = True
                job.native_session_claims = set()
                if live is not None:
                    prev_reuse = getattr(job, "lead_reuse_receipts", False)
                    job.lead_reuse_receipts = True
                    try:
                        prompt, rules, system, attachments = self._prompt(live, job, None)
                    finally:
                        job.lead_reuse_receipts = prev_reuse
                    live.ctx = devices.spawn_extras(live.ctx, job.checkpoint_path)
                    ctx = live.ctx
                    system_rules = rules if system else ""
                self.runtime.log(
                    f"cross-provider session drop job=#{job.job_id} harness={self.harness.spec.name} "
                    f"owner={owner_model} current={ctx.model}"
                )
        while True:
            found = self._backend_refusal(ctx)
            if found:
                code, refused, reset, *more = found
                outcome = ExecutionOutcome("failed", code, cleanup_confirmed=True, protection_confirmed=True,
                                           session_untouched=True)
                said = more[0] if more and isinstance(more[0], dict) else {}
                result = RunResult(outcome.summary(refused), session_id, True, None, outcome, failure_detail=refused,
                                   limit={**said, "reset_at": reset} if reset else (said or None))
                job.session_touched = False
            else:
                job.session_touched = True
                run_ctx = self._at_saved_generation(ctx, job) or ctx
                try:
                    user_message = words if live is not None and live.rules_session else None
                    result = normalize_run_result(self.harness.backend.run(RunRequest(run_ctx, prompt, session_id,
                        progress_callback, callbacks,
                        RunInputs(job.cancel_event, job.checkpoint_path, tuple(attachments), job.bridge_run_id),
                        system_rules, user_message=user_message)))
                finally:
                    # The backend has closed its Harness: what the turn's commands left running (app/leftovers.py).
                    timing.cancel_phase(job, "backend_return")
                    stop_task_leftovers(self.runtime, self.interaction, ctx, job)
                    timing.cancel_phase(job, "leftovers")
                outcome = result.outcome
                if outcome is not None and getattr(outcome, "session_untouched", False) is True:
                    job.session_touched = False
            fail_code = outcome.error_code if outcome is not None else ""
            zero_progress = (
                getattr(job.tool_trace, "total", 0) == 0
                and result.public_reply is None
                and getattr(job, "verified_reply", None) is None
                and not getattr(job, "native_question_deferred", False)
            )
            is_codex_resume_conflict = (
                result.is_error
                and isinstance(getattr(result, "limit", None), dict)
                and result.limit.get("codex_resume_conflict") is True
            )
            if (
                is_codex_resume_conflict
                and session_id
                and resume_rebuilds < 1
                and zero_progress
                and not job.cancel_event.is_set()
                and not getattr(job, "interrupted", False)
            ):
                again = self._at_saved_generation(ctx, job)
                if again is not None:
                    resume_rebuilds += 1
                    for claimed in list(job.native_session_claims):
                        try:
                            finish_native_session(
                                ctx, self.harness.spec.name, claimed, job.bridge_run_id, allow_resume=False,
                            )
                        except (OSError, ValueError):
                            pass
                    session_id = None
                    job.session_id = None
                    job.session_dropped = True
                    job.session_dropped_untouched = False
                    job.native_session_claims = set()
                    job.backend_retry = {}
                    job.verified_reply = None
                    if not getattr(job, "verified_result_key", "") and not run_began(ctx.state_dir, job_key(job.message_id, job.job_id)):
                        job.bridge_run_id = str(uuid.uuid4())
                    if live is not None:
                        prev_reuse = getattr(job, "lead_reuse_receipts", False)
                        job.lead_reuse_receipts = True
                        try:
                            prompt, rules, system, attachments = self._prompt(live, job, None)
                        finally:
                            job.lead_reuse_receipts = prev_reuse
                        live.ctx = devices.spawn_extras(live.ctx, job.checkpoint_path)
                        ctx = live.ctx
                        system_rules = rules if system else ""
                    self.runtime.log(
                        f"codex resume conflict rebuild job=#{job.job_id} harness={self.harness.spec.name} "
                        f"model={ctx.model} generation={again.options[START_GENERATION]}"
                    )
                    try:
                        self._bridge_note(
                            ctx,
                            job,
                            "bridge-resume-conflict-rebuild",
                            "旧会话当前不可续接（锁冲突或线路变更），已自动新建干净会话继续本轮",
                        )
                    except Exception as exc:
                        logging.getLogger(__name__).warning("resume conflict rebuild note failed: %s", type(exc).__name__)
                    continue
            can_failover = (
                result.is_error
                and fail_code in model_health.FAILOVER_CODES
                and fail_code not in model_health.BACKEND_WIDE_ERRORS
                and zero_progress
                and failovers < MAX_IN_TURN_FAILOVERS
                and not job.cancel_event.is_set()
                and not getattr(job, "interrupted", False)
                and ctx.options.get(TOOL_LIMIT) != CONSULT
                and bool(ctx.model)
            )
            if not can_failover:
                break
            try:
                reset_at = (result.limit or {}).get("reset_at") if isinstance(getattr(result, "limit", None), dict) else None
                model_health.observe(ctx.state_dir, self.harness.spec.name, ctx.model,
                                     status="failed", error=fail_code, cooldown=True, reset_at=reset_at)
            except OSError:
                pass
            candidates = self._same_harness_fallbacks(ctx, tried)
            if not candidates:
                break
            again = self._at_saved_generation(ctx, job)
            if again is None:
                break  # The retry could only end storage_failed: the original failure stands.
            fb_model, fb_entry = candidates[0]
            fb_effort = self._compatible_effort(fb_entry, ctx.effort)
            prev_model = ctx.model
            failovers += 1
            job.in_turn_failovers = failovers
            job.failover = {
                "from_model": prev_model,
                "to_model": fb_model,
                "from_harness": self.harness.spec.name,
                "to_harness": self.harness.spec.name,
                "reason": fail_code,
                "at": round(time.time(), 3),
            }
            tried.add(fb_model)
            untouched_prev = getattr(outcome, "session_untouched", False) is True
            ctx, session_id, prompt, system_rules, attachments, keep_session = self._switch_to_fallback(
                ctx, job, session_id, callbacks, prompt, system_rules, attachments,
                fb_model=fb_model, fb_effort=fb_effort, untouched_prev=untouched_prev, live=live,
            )
            why = model_health.error_label(fail_code)
            self.runtime.log(f"in-turn model failover job=#{job.job_id} harness={self.harness.spec.name} "
                             f"from={prev_model} to={fb_model} code={fail_code} keep_session={keep_session} "
                             f"generation={again.options[START_GENERATION]}")
            try:
                self._bridge_note(ctx, job, f"bridge-failover-{failovers}",
                                  f"模型 {prev_model} {why}，已自动切换到 {fb_model} 重试（第 {failovers}/{MAX_IN_TURN_FAILOVERS} 次）")
            except Exception as exc:  # failover goes on without the card note
                logging.getLogger(__name__).warning("failover card update failed: %s", type(exc).__name__)
        self._leave_checkpoint_question(ctx, job, result)
        return result

    def _at_saved_generation(self, ctx: BridgeContext, job: ReplyJob) -> BridgeContext | None:
        """``ctx`` for a run of ``job`` that starts at the generation its saved results are at now (core/reply_state.py
        START_GENERATION), or None, logged, when that cannot be read: a run started without it fails its first save as it
        would have anyway."""
        try:
            start = current_generation(ctx, job, self.harness.spec.name)
        except (OSError, ValueError) as exc:
            self.runtime.log(f"saved-result generation of job=#{job.job_id} not read: {type(exc).__name__}")
            return None
        return dataclasses.replace(ctx, options={**ctx.options, START_GENERATION: start})

    def _redaction_refusal(self, ctx: BridgeContext) -> str:
        """Why the turn may not start for redaction, or '' when it may."""
        try:
            if not topic_redaction(ctx.state_dir, ctx.topic_id):
                return ""
        except ValueError as exc:
            return str(exc).rstrip("。") + "。"
        if backend_capabilities(self.harness.backend, ctx).redaction:
            return ""
        if ctx.device:  # The term relay runs on the hub; a Harness on a device would talk to its service itself.
            return (f"本话题开着敏感词脱敏，设备 {ctx.device} 上的任务不支持脱敏，本轮没有发给模型服务。"
                    "可在换配置里关掉脱敏，或把工作区换成本机目录。")
        return (f"本话题开着敏感词脱敏，{self.harness.spec.title} 不支持脱敏，本轮没有发给模型服务。"
                "可点任务卡上的“🔁 换配置”换到 Claude 的模型。")

    def _turn_message(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None) -> tuple[BridgeContext, str]:
        """The message before the rules, and the context to run in (a fork's first run has its own)."""
        user_text = (job.prompt_text or job.user_text) + proxy_turn_note(ctx, job) + owner_send.turn_note(ctx, job)
        if session_id:
            return ctx, resume_message(user_text)
        history_snapshot = (
            job.history_snapshot if job.history_snapshot is not None else recent_history(ctx.history_path)
        )
        ctx, history_snapshot = self.forks.fork_start(ctx, history_snapshot)
        # A 协作 ask's channel (app/collab_channel.py): a fork of its helper's session, else the helper's record.
        ctx, history_snapshot = collab_channel.fork_start(self.harness, self.runtime.log, ctx, job, history_snapshot)
        if getattr(job, "policy_retry", None):
            # A retry after a safety refusal (app/policy_retry.py) starts from its own snapshot, the refused round
            # taken out: a switch handoff would bring that round back, and the switch notice, again.
            return ctx, first_turn_message(user_text, earlier_history(history_snapshot, job.message_id, user_text))
        # The old model's summary is not asked for a turn generate_reply refuses below (a missing workdir, 敏感词脱敏, a
        # member's read-only turn on a Harness that cannot hold it).
        history_snapshot, handoff = self.switch.switch_handoff(
            ctx, history_snapshot, getattr(job, "cancel_event", None),
            ready=lambda: ((bool(ctx.device) or Path(ctx.workdir).is_dir()) and not self._redaction_refusal(ctx)
                           and not self._limit_refusal(ctx)),
            note=lambda text: self._bridge_note(ctx, job, "bridge-handoff", text),
            show=lambda element: self._handoff_block(ctx, job, element))
        if not handoff and not proxy_topic(ctx):
            history_snapshot, handoff = session_recovery.recover_turn(
                ctx,
                job,
                history_snapshot,
                harness=self.harness,
                topics=getattr(self.switch, "topics", None),
                cancel=getattr(job, "cancel_event", None),
                ready=lambda: ((bool(ctx.device) or Path(ctx.workdir).is_dir()) and not self._redaction_refusal(ctx)
                               and not self._limit_refusal(ctx)),
                note=lambda text: self._bridge_note(ctx, job, "bridge-recovery", text),
                log=self.runtime.log,
                rollover_only=self.slim(ctx, job),
            )
        earlier = earlier_history(history_snapshot, job.message_id, user_text)
        if proxy_topic(ctx):
            earlier = brief_history(earlier)  # Each earlier batch by its messages; its rules are this batch's.
        # After a switch each earlier message is cut short: the transcript file has them whole.
        return ctx, first_turn_message(user_text, capped(earlier) if handoff else earlier, handoff=bool(handoff)) + handoff

    def _handoff_block(self, ctx: BridgeContext, job: ReplyJob, element: dict) -> None:
        """The 交接 block (app/switch_handoff.py) on the job's task card, right above its answer; replaced in place."""
        progress = getattr(job, "progress", None)
        if progress is None or getattr(progress, "slim", False):
            return  # The butler's slim card never switches; no card, no block.
        self.cards.set_task_element(ctx, job, element, before=progress.element_id)

    def _bridge_note(self, ctx: BridgeContext, job: ReplyJob, key: str, text: str) -> None:
        """A line of the Bridge's own in the task card's 执行过程 (one ``key`` per turn, a later text replaces it)."""
        if job.tool_trace is None:
            return
        at = _dt.datetime.now().astimezone().strftime("%H:%M")
        self.interaction.structured_harness_event(ctx, job, "progress_note", {
            "id": f"{key}-{job.job_id}", "title": BRIDGE_NOTE, "text": f"机器人 {at}：{text}"}, None, from_backend=False)

    def _with_rules(self, ctx: BridgeContext, job: ReplyJob, prompt: str, rules: str, *,
                    fresh: bool, rules_session: bool, updated_fixed: str = "",
                    session_id: str | None = None, compacting: bool = False) -> str:
        if rules_session:
            # The rules are at system level (fixed_rules); what changes from turn to turn joins the turn's context.
            return prompt + self._changing_rules(ctx, job, fresh=fresh, updated_fixed=updated_fixed, pinned=rules,
                                                 session_id=session_id, compacting=compacting)
        if fresh:
            memory_turn.record(ctx, job, lambda: self.owner_turn(ctx, job), self.runtime.log)  # COVEY_MEMORY=1: the numbers carried.
            prompt = rules + "\n\n" + prompt
        elif not proxy_topic(ctx):
            # A 代答 topic's batch prompts carry its rules each turn (core/proxy.py batch_prompt): nothing appended.
            # Sessions without the rules at system level (older ones, or no such channel); their original prompts may still describe the tool repository as the
            # output root, or compaction may have dropped them.
            # The principles too: one the owner gave after the session started reaches its next turn.
            principles = self.principles(ctx, job)
            # The project's memory too (COVEY_PROJECT_MEMORY=1): one noted after the session started reaches its next turn.
            project = project_context.block(ctx, job, resumed=True)
            # The knowledge entries (core/knowledge.py) too, only those since the topic's previous turn (or whole after compaction).
            owner = lambda: self.owner_turn(ctx, job)  # noqa: E731
            compacted = _session_lost_to_compaction(ctx, job, ordinary_topic(ctx, job),
                                                    session_id=session_id, compacting=compacting)
            knowledge_text = knowledge_turn.block(ctx, job, owner_turn=owner, resumed=not compacted)
            remember = knowledge_turn.remembers(ctx, job, owner_turn=owner)
            memory_text, kept_memory = memory_turn.block_with_items(ctx, job, owner_turn=owner)
            memory_turn.record(ctx, job, owner, self.runtime.log, kept=kept_memory)
            memory_fix = memory_turn.fix_rule(ctx, job, owner)
            workspace = workspace_block(ctx.workspace_name, ctx.workdir, ctx.device, ctx.remote_workdir)
            checkpoint = self.checkpoint_rules(ctx, job, resumed=True)
            # An ordinary topic sends the stable part whole only when it changed, every few turns, or the session may
            # have lost it (resume_rules_whole); the butler's family and the rest send it every turn, as before.
            whole = self._rules_whole(ctx, job, (workspace, memory_text, principles, project, checkpoint),
                                      session_id=session_id, compacting=compacting)
            if whole:
                stable = ("\n\n" + workspace + ("\n\n" + memory_text if memory_text else "")
                          + ("\n\n" + principles if principles else "")
                          + ("\n\n" + project if project else "")
                          + ("\n\n" + knowledge_text if knowledge_text else "")
                          + "\n\n" + checkpoint)
            else:
                stable = "\n\n" + RESUME_RULES_SAME + ("\n\n" + knowledge_text if knowledge_text else "")
            prompt += "\n\n" + resume_reminders() + (
                stable + ("\n\n" + REMEMBER_RULE if remember else "")
                + ("\n\n" + MEMORY_FIX_RULE if memory_fix else ""))
        return prompt

    def _rules_whole(self, ctx: BridgeContext, job: ReplyJob, parts, *,
                     session_id: str | None = None, compacting: bool = False) -> bool:
        """Whether a resumed turn sends the stable ``parts`` of its reminder whole; an ordinary topic's turn records
        their digest and the answer in its job record (``rules_digest``, ``rules_whole``). Nothing raises into the turn."""
        topic_id = ordinary_topic(ctx, job)
        if not topic_id:
            return True
        digest = hashlib.sha256("\n\n".join(part for part in parts if part).encode("utf-8")).hexdigest()
        try:
            whole = resume_rules_whole(ctx, job, topic_id, digest, session_id=session_id, compacting=compacting)
        except Exception as exc:  # noqa: BLE001 - when unsure, the rules go whole
            self.runtime.log(f"resume rules check failed: {type(exc).__name__}")
            whole = True
        try:
            upsert_job_record(ctx.state_dir, job_key(job.message_id, job.job_id), rules_digest=digest, rules_whole=whole)
        except Exception as exc:  # noqa: BLE001 - the record only shortens later turns
            self.runtime.log(f"resume rules not recorded: {type(exc).__name__}")
        return whole

    def _checkpoint_note(self, ctx: BridgeContext, job: ReplyJob, *, dynamic=None) -> str:
        """The checkpoint file and the previous status; continuing an answered task closes its card. None in a 代答
        topic; a project's lead gets only what an answered question continuation left to check (never its checkpoint path)."""
        if not job.checkpoint_path or proxy_topic(ctx):
            return ""
        if self.lead_turn(ctx, job):
            prior = owner_send.untaken(ctx, job, job.recovery_context)
            told = checkpoint_note(Path(job.checkpoint_path), prior).partition("\n")[2] if prior else ""
            return "\n\n" + told if told else ""
        prior = job.recovery_context
        if prior is None:
            prior = self._continue_previous(ctx, job)
        dead = None
        if prior is None:
            dead = self._dead_subagents(ctx, job)
            job.recovery_context = {"subagents": dead} if dead else None
        if prior is not None and set(prior) == {"subagents"}:
            pass  # Only what the subagents delivered (a second call for the same turn): nothing to audit.
        elif prior is not None:
            job.recovery_context = prior
            audit = (audit_recovery(prior, ctx.remote_workdir,
                                    stat_paths=devices.stat_paths(ctx.state_dir, ctx.device, ctx.remote_workdir))
                     if ctx.device else audit_recovery(prior,ctx.workdir))
            prior = {**prior, "bridge_preflight": audit}
            self.record_job_state(ctx,job,"running","已检查本地恢复信息；执行前须核查外部任务",recovery_audit=prior["bridge_preflight"])
        elif dead:
            prior = {"subagents": dead}  # No checkpoint to verify: only the block of what they delivered.
        shown = devices.device_checkpoint_path(ctx, job.checkpoint_path) if ctx.device else ""
        if dynamic is None:
            dynamic = (self._gist_note(ctx, job) + self._revisit_note(ctx, job)
                       + self._ask_note(ctx, job) + self._collab_note(ctx, job))
        return ("\n\n" + checkpoint_note(Path(job.checkpoint_path), prior, shown=shown) + dynamic
                + self._council_resolve_note(ctx, job) + self._criteria_note(ctx, job) + self._images_note(ctx, job))

    def _dead_subagents(self, ctx: BridgeContext, job: ReplyJob) -> dict | None:
        """What the subagents of the topic's last ended task delivered (app/subagent_recovery.py), when that task failed
        or was interrupted and ``job`` is the owner's next message, not a retry (which carries it already); None else."""
        if job.recovery_context is not None or job.kind != "chat":
            return None
        try:
            rewound = read_object(ctx.history_path.parent / "handoff" / session_recovery.REWOUND_FILE)
            cutoff = rewound.get("cutoff_time") if isinstance(rewound.get("cutoff_time"), (int, float)) else None
            ended = None
            for r in self.harness.topic_records(ctx, job.chat_id):
                if r.get("job_id") == job.job_id or r.get("status") not in ENDED:
                    continue
                if cutoff is not None:
                    created = epoch_seconds(str(r.get("created_at") or ""))
                    if created is not None and created > cutoff + 1.0:
                        continue
                ended = r
                break
        except (OSError, ValueError, AttributeError):
            return None
        return subagent_recovery.collect(self.harness, ctx, ended) if ended else None

    @staticmethod
    def _repo_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """One line when other topics work in this topic's git repository (app/repo_peers.py); '' without."""
        if exec_targets.is_remote_workdir(getattr(ctx, "workdir", None)):
            return ""
        line = repo_peers.note(ctx, job)
        return "\n\n" + line if line else ""

    def _context_note(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None) -> str:
        """The line (app/prompts.py context_full) for an ordinary topic's resumed turn whose previous turn ended with the context
        over 60% of its window: the checkpoint first. '' for a new session, the butler's family (it compacts; a project's lead
        rebuilds its session from the disk) and a 代答 topic, and when the previous turn's window is not known."""
        topic = job.topic_id or ctx.topic_id
        if not session_id or not job.checkpoint_path or proxy_topic(ctx) or is_butler_topic(topic, job.chat_id):
            return ""
        try:
            last = next((r for r in self.harness.topic_records(ctx, job.chat_id)
                         if r.get("job_id") != job.job_id and r.get("status") in ENDED), None)
        except (OSError, ValueError, AttributeError):
            return ""
        return "\n\n" + context_full(last) if context_full(last) else ""

    def _council_resolve_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """System-authorized ``resolved_councils`` prompt note: lists awaiting_owner council IDs this turn is
        authorized to close, persists ``authorized_resolve_councils`` onto the job record, and stays empty for
        unrelated, reference-only, read-only, or owner-only-decision turns."""
        if ctx.options.get(TOOL_LIMIT) == CONSULT or self.lead_turn(ctx, job) or self.slim(ctx, job):
            return ""
        topic = str(getattr(job, "topic_id", "") or ctx.topic_id or "").strip()
        if not topic or not getattr(ctx, "state_dir", None):
            return ""
        from covey.core import model_council as core_council
        from covey.core.jobs import find_job_record

        rec = find_job_record(ctx.state_dir, job.message_id) if getattr(job, "message_id", "") else None
        allowed = core_council.authorized_resolve_councils_for_turn(
            ctx.state_dir,
            topic,
            message_id=str(getattr(job, "message_id", "") or ""),
            user_text=str(getattr(job, "user_text", "") or ""),
            prompt_text=str(getattr(job, "prompt_text", "") or ""),
            turn_source_record=rec,
            explicit_ids=(rec or {}).get("authorized_resolve_councils"),
        )
        if not allowed:
            return ""
        if isinstance(rec, dict) and rec.get("authorized_resolve_councils") != allowed:
            try:
                upsert_job_record(ctx.state_dir, job.message_id, authorized_resolve_councils=allowed)
            except OSError:
                pass
        note = core_council.council_resolve_note(allowed)
        return "\n\n" + note if note else ""

    @staticmethod
    def _criteria_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """The topic's completion criteria and how its checkpoint marks them (core/criteria.py note), '' for a topic
        without: its message is as before."""
        found = criteria.note(criteria.read(ctx.state_dir, job.topic_id or ctx.topic_id))
        return "\n\n" + found if found else ""

    def _images_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """show_images's rule in the message of a ``slim`` turn (its rules lack it) whose owner's words are about an image
        to show at once (core/checkpoint.py images_note); '' otherwise."""
        note = images_note(job.user_text) if self.slim(ctx, job) else ""
        return "\n\n" + note if note else ""

    @staticmethod
    def _gist_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """话题要点's rule and the topic's current gist (COVEY_PROJECT_TIDY on, an ordinary topic or a project's topic: not the
        butler's family, not a lead), '' otherwise (core/checkpoint.py TOPIC_GIST_RULE)."""
        from covey.core import project_proposals, topic_gist

        topic = job.topic_id or ctx.topic_id
        if not project_proposals.enabled() or not topic or is_butler_topic(topic, job.chat_id):
            return ""
        return "\n\n" + gist_note(topic_gist.lines(topic_gist.read(ctx.state_dir, topic)))

    @staticmethod
    def _revisit_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """到点回来看's rule (COVEY_REVISIT=1, a topic that may ask for one: app/revisits.py may_revisit), '' otherwise."""
        from covey.app import revisits

        topic = job.topic_id or ctx.topic_id
        if not revisits.records.enabled() or not revisits.may_revisit(ctx.state_dir, topic, job.chat_id):
            return ""
        return "\n\n" + revisits.REVISIT_RULE

    def _ask_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """话题协调与转交规则 (app/butler_asks.py: COVEY_PROJECTS=1 with the butler on, the owner's own turn of a topic
        in a chat with a butler; same-project members get ``LEAD_RULE`` and record their start project id for
        membership-change checks), '' otherwise."""
        from covey.app import butler_asks

        topic = job.topic_id or ctx.topic_id
        if not butler_asks.offered(self.runtime.access, ctx.state_dir, job, topic):
            return ""
        proj = butler_asks.member_project(ctx.state_dir, topic, job.chat_id)
        if proj is not None and getattr(job, "message_id", ""):
            try:
                upsert_job_record(ctx.state_dir, job.message_id, ask_project_id=str(proj["id"]))
            except OSError:
                pass
        return "\n\n" + butler_asks.rule_for(ctx.state_dir, topic, job.chat_id)

    def _collab_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """协作 (app/collab_flow.py, COVEY_COLLAB=1): the rule for asking other topics in the owner's own turn of a topic
        that may, or in an integrator's continuation what the owner said since; '' otherwise."""
        from covey.app import collab_flow

        try:
            return collab_flow.turn_note(self.runtime.access, self.harness, ctx, job)
        except Exception as exc:  # noqa: BLE001 - the turn goes on without it
            self.runtime.log(f"collab note unavailable job=#{job.job_id}: {type(exc).__name__}")
            return ""

    def _continue_previous(self, ctx: BridgeContext, job: ReplyJob) -> dict | None:
        """A task of the topic waiting for answers when ``job`` starts without being one: it becomes continued and
        its card says its questions went unanswered. Its checkpoint, which ``job`` goes on from; None without one. A turn whose
        source may not answer a waiting question (core/turn_source.py answers_questions: a 协作 turn) leaves it waiting."""
        if not turn_source.behavior(job).answers_questions or projects.is_wake(job.message_id):
            return None
        previous = next((r for r in self.harness.topic_records(ctx,job.chat_id)
                         if r.get("status") == "waiting_user" and r.get("checkpoint_path")), None)
        if not previous:
            return None
        # A message queued before that task asked, starting now: not an answer to its questions,
        # which stay open (repo review U8: the card said 已收到回答 and lost all but its body).
        prior = read_checkpoint(Path(previous["checkpoint_path"]))
        upsert_job_record(ctx.state_dir, previous["key"], status="continued",
                          status_message=f"#{job.job_id} 已接着开始，这组问题没有回答", resumed_by=job.message_id)
        paint_answered(self.cards, self.runtime.log, ctx, job.chat_id, job.job_id, previous, answered=False)
        return prior

    @staticmethod
    def _image_attachments(ctx: BridgeContext, prompt: str) -> list[dict[str, str]]:
        attachments = native_image_attachments(prompt, ctx.history_path.parent / 'incoming_media')
        for item in native_image_attachments(prompt, ctx.state_dir / 'incoming_media'):
            if item not in attachments:
                attachments.append(item)
        return attachments

    def _fit_images(self, ctx: BridgeContext, job: ReplyJob, caps, prompt: str, attachments: list[dict[str, str]]):
        """(prompt, attachments): the images the Harness takes whole go with the prompt. One over its limits
        (``caps.image_bytes``, ``caps.image_frame``) is left out rather than fail the turn (Claude
        Code ends such a turn with protocol_error): the prompt tells the model, whose message
        already names its path; the task card says so in a line of the Bridge's own; the log in one line."""
        if not attachments or not (caps.image_bytes or caps.image_frame):
            return prompt, attachments
        kept, skipped = fit_images(attachments, limit=caps.image_bytes, frame=caps.image_frame,
                                   used=len(prompt.encode()))
        while skipped:
            note = skipped_images_note(skipped, caps.image_bytes)
            sizes = sum(encoded_size(_file_size(item)) for item in kept)
            if not caps.image_frame or not kept or len((prompt + note).encode()) + sizes <= caps.image_frame:
                break
            # The note itself took the room of the last image kept.
            last = kept.pop()
            skipped.append({**last, "size": _file_size(last), "reason": "frame"})
        if not skipped:
            return prompt, attachments
        self.runtime.log(f"images not attached job=#{job.job_id} skipped={len(skipped)} kept={len(kept)} "
                         f"sizes={','.join(str(item['size']) for item in skipped)} "
                         f"reasons={','.join(item['reason'] for item in skipped)}")
        if job.tool_trace is not None:
            at = _dt.datetime.now().astimezone().strftime("%H:%M")
            try:
                self.interaction.structured_harness_event(ctx, job, "progress_note", {
                    "id": f"bridge-images-{time.time_ns()}", "title": BRIDGE_NOTE,
                    "text": skipped_images_card_note(skipped, caps.image_bytes, at)}, None, from_backend=False)
            except Exception as exc:  # noqa: BLE001 - the turn goes on; only the card line failed
                self.runtime.log(f"images note not shown: {type(exc).__name__}")
        return prompt + note, kept

    def _leave_checkpoint_question(self, ctx: BridgeContext, job: ReplyJob, result: RunResult) -> None:
        """A checkpoint that asks the user becomes a deferred question; the reply is kept either way.
        A 代答 topic (app/proxy.py) never waits for the owner: the owner asked that its replies go out
        without their confirmation, so its question is dropped and the turn ends with its reply."""
        cp = read_checkpoint(Path(job.checkpoint_path)) if job.checkpoint_path else {}
        if cp.get("requires_user") is True and proxy_topic(ctx):
            release_user_wait(Path(job.checkpoint_path), drop_questions=True)
            self.runtime.log(f"proxy job=#{job.job_id} checkpoint question dropped")
            return
        question_allowed = result.outcome is None or (result.outcome.status == "completed" and result.outcome.resume_allowed)
        # Something to ask (core/checkpoint.py needs_owner): ``question``, or only ``questions``, which used to stand 等你
        # with no card; ``requires_user`` with neither waits for nothing.
        asks = question_allowed and not result.is_error and needs_owner(cp)
        if question_allowed and not result.is_error and cp.get("requires_user") is True and not asks:
            self.runtime.log(f"checkpoint asks nothing job=#{job.job_id}: requires_user without a question; not waiting")
        # Only a native question still waiting holds the checkpoint's back; answered ones do not.
        if asks and self.questions.has_open_native_questions(ctx, job.job_id):
            self.runtime.log(f"checkpoint question skipped job=#{job.job_id}: native question still open")
            asks = False
        if asks:
            # Registration is delivery bookkeeping, not a second model result.
            # Preserve a successful backend reply even if question storage fails.
            job.checkpoint_question_deferred = True
            job.checkpoint_question_registration_pending = True
            try:
                upsert_job_record(ctx.state_dir, job.message_id, final_text=result.text,
                                  execution_status="waiting_user", delivery_ok=False,
                                  checkpoint_question_deferred=True, checkpoint_question_registration_pending=True)
                questions = normalize_questions(cp.get("questions"), question_summary(cp))
                origin = "project_ask" if cp.get("origin") == "project_ask" and self.lead_turn(ctx, job) else ""
                summary = card_summary(cp, questions)
                source_topics = card_source_topics(cp)
                extra = {
                    **({"origin": origin} if origin else {}),
                    **({"summary": summary} if summary else {}),
                    **({"source_topics": source_topics} if source_topics else {}),
                    **({"source_topics_auto": True} if source_topics and cp.get("source_topics_auto") is True else {}),
                }
                self.questions.defer_checkpoint_question(ctx, job, questions, **extra)
                upsert_job_record(ctx.state_dir, job.message_id, checkpoint_question_registration_pending=False)
                job.checkpoint_question_registration_pending = False
            except Exception as exc:
                job.checkpoint_question_error = "问题登记失败（" + type(exc).__name__ + "）"
                self.runtime.log(job.checkpoint_question_error)
                try:  # The first try: a redelivery's second one that fails too stops the wait (app/redelivery.py).
                    upsert_job_record(ctx.state_dir, job.message_id, checkpoint_question_tries=1)
                except Exception as error:  # noqa: BLE001 - its redelivery then tries once more before it stops
                    self.runtime.log(f"checkpoint question tries not kept: {type(error).__name__}")
