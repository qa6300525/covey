"""Runs: one job's turn on its Harness's backend.

The prompt (the bridge rules, at system level when the backend has a channel for them,
otherwise in the message; recent history on a fresh session, the message alone on a
continued one; a fork's or a switch's first-run context; the checkpoint file and the
previous status), the native sessions the backend reports (claimed until the result is
settled), and a checkpoint question the turn leaves behind.
"""

from __future__ import annotations

import dataclasses
import datetime as _dt
import os
import time
import uuid
from collections.abc import Callable
from itertools import islice
from pathlib import Path

from covey.app.turns import home_turn, question_bounce, quota_failure, repos_turn, subagent_recovery, tool_limits
from covey.app.launch import repo_peers, workspace_gists
from covey.app.project import project_context, project_end
from covey.app.collab import collab_channel
from covey.app.memory import knowledge_turn, memory_turn, rules_sent
from covey.app.nodes import device_files
from covey.app.proxy import owner_send
from covey.core.statuses import ENDED, RUNNING
from covey.app.turns.leftovers import stop_task_leftovers
from covey.app.butler.butler import butler_turn, family_rules
from covey.app.prompts import (GROUP_RULES, MEMORY_FIX_RULE, REMEMBER_RULE, bridge_rules, earlier_history, first_turn_message,
                                        home_section, principles_block, context_high, resume_message, resume_reminders,
                                        note_docs_block, turn_tail)
from covey.app.turns.sessions import mark_system_rules, started_with_system_rules
from covey.app.turns.recovery_cards import paint_answered
from covey.app.launch.switch_handoff import RECENT_HISTORY_BUDGET_BYTES, capped, relay_handoff, transcript_path_of
from covey.cards.trace_view import BRIDGE_NOTE
from covey.core.attachments import TOPIC_ROOT_HEAD, drop_topic_root, encoded_size, fit_images, native_image_attachments
from covey.core import agy_tools, browser_client, butler_settings, context_breakdown, criteria, devices, gateways, job_archive, night_auto_advance, plugin_inject, quota_hold, reply_check, topic_first, turn_source, turn_words
from covey.core.checkpoint import (BUTLER_CHECKPOINT_RULE, LEAD_RULE, TOPIC_GIST_RULE, ask_from_reply, audit_recovery,
                                            checkpoint_note, checkpoint_rules, gist_note, images_note, needs_owner,
                                            normalize_questions, question_summary, read_checkpoint, release_user_wait,
                                            same_turn_reply_ask)
from covey.core import gates
from covey.core.harness import (CONSULT, COORDINATOR, EXTERNAL, LEAD, TOOL_LIMIT, BridgeContext, JobCancelled, RunCallbacks, RunInputs, RunRequest, RunResult,
                                         backend_capabilities, normalize_run_result)
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.by_line import SENDER_HEAD
from covey.core import memory
from covey.core import principles as owner_principles
from covey.core.butler import is_butler_topic, is_lead, traits
from covey.core.metrics import mark
from covey.core.proxy import brief_history, owner_turn_note
from covey.core.result import ERROR_CODES, ExecutionOutcome
from covey.core.limit_reset import REGION_400_DELAY, is_region_400
from covey.core.saved_results import consume_paused_question_answer, observe_verified_reply
from covey.core.session_guard import claim_native_session, finish_native_session
from covey.core.history_storage import recent_history
from covey.core.topics import proxy_topic, read_topic
from covey.core.text import cut_middle

# Of one stderr line of a backend in the task runner's log: above what a backend bounds its own to (backends/agy/errors.py
# LINE_CHARS and its mark); the end kept, where an error says its id and whether it may be retried.
LOG_LINE_CHARS, LOG_LINE_TAIL = 480, 120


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
    try:
        if not isinstance(data, dict):
            return
        facts = " ".join(f"{name}={str(data[name])[:80].replace(' ', '_')}" for name in (
            "status", "code", "stage", "exception", "reason", "errno", "process_exit_code", "exit_code", "write_size",
            "write_offset") if type(data.get(name)) in (str, int))
        log(f"backend failure job=#{job_id} {facts}")
        lines = [cut_middle(line, LOG_LINE_CHARS, LOG_LINE_TAIL) for line in data.get("stderr") or ()
                 if isinstance(line, str)]
        for line in lines:
            log(f"backend stderr job=#{job_id} | {line}")
        if not lines:
            log(f"backend stderr job=#{job_id} | (nothing)")
    except Exception:  # noqa: BLE001 - a diagnosis never decides the turn
        return


def proxy_turn_note(ctx, job) -> str:
    """What the owner's own turn in a 代答 topic is told while a batch there waits: that turn's reply is
    sent to the contact (app/proxy/proxy.py), and the rules are only in the batches' messages."""
    try:
        contact = (read_topic(ctx).get("proxy") or {}).get("contact")
    except (OSError, ValueError, AttributeError):
        return ""
    return owner_turn_note(ctx.state_dir, contact, job.message_id) if contact else ""


@dataclasses.dataclass
class _Live:
    """What a run's callbacks (Runs._callbacks) read when they are called, not when they are made: the context the
    turn runs in, which a fork, the butler, a ↩️ 回退 and a compaction replace, and whether its session has the
    bridge rules at system level."""
    ctx: BridgeContext
    rules_session: bool = False


ASK_ORIGIN = "project_ask"  # app/project/project_tools.py: the questions a lead's turn wrote into its checkpoint with project_ask.
DELIVERED = ("done", "waiting_user")  # A previous turn whose reply the owner got (``_context_note``'s format line).


def missing_workdir_words(ctx) -> str:
    """Why a turn whose directory is gone did not start, with the directory: the home the topic started in (core/home.py
    ``started_in``, ``pinned``) when it was one, else its working directory."""
    from covey.core import home as homes
    workdir = str(ctx.workdir)
    topic = home_turn._topic(ctx)  # Its topic.json, read as the home part of the turn reads it (no lock: rule 2).
    started = homes.started_in(topic) or homes.pinned(topic)
    if started and os.path.normpath(started) == os.path.normpath(workdir):
        moved = str(homes.service(ctx)) if os.path.normpath(str(homes.service(ctx))) != os.path.normpath(workdir) else ""
        return (f"这个话题开工时的主目录 {workdir} 已经不在了（被挪走或删掉了），这一轮没有开始。"
                + (f"Covey 现在的主目录是 {moved}：" if moved else "")
                + "把目录恢复到原位后点“检查并继续”，或新开一个话题从现在的主目录开工。")
    return (f"这个话题的工作目录 {workdir} 已经不在了（被挪走或删掉了），这一轮没有开始。"
            "把目录恢复到原位后点“检查并继续”，或新开一个话题。")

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

    reply_ask_duplicate_count: int = 0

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

    def bridge_rules(self, ctx: BridgeContext, job: ReplyJob | None = None, *, fresh: bool = False,
                     system: bool = False) -> str:
        """The rules of ``job``'s turn; ``fresh``: a new session's, which alone carry the workspace's recent topics
        (app/launch/workspace_gists.py, COVEY_WORKSPACE_GISTS). Static within a topic, one cacheable prefix (docs/butler.md 记忆 · 每轮怎么带): what changes
        turn by turn is ``_turn_tail``'s. ``system``: the rules at the system level (app/memory/rules_sent.py), the same text at
        every turn of the topic: no recent topics and no library index (a new session's message has them,
        ``_background``), and the butler's or a lead's own rules at their end (app/butler/butler.py family_rules)."""
        text = self._rules_text(ctx, job, fresh=fresh and not system, library=not system)
        extra = "\n\n".join(part for part in ((self._system_notes(ctx, job), family_rules(ctx, job, self.harness))
                                                if system and job is not None else ()) if part)
        return text + "\n\n" + extra if extra else text

    def _background(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """What a new session's first message starts with when its rules are at the system level: the workspace's recent
        topics and the project's library index, which change as other topics go on; '' without either."""
        owner = lambda: self.owner_turn(ctx, job)  # noqa: E731
        gists = "" if home_turn.light_topic(ctx) else workspace_gists.block(ctx, job, owner_turn=owner)
        parts = (gists, project_context.library_block(ctx, job))
        return "\n\n".join(part for part in parts if part)

    def _rules_text(self, ctx: BridgeContext, job: ReplyJob | None, *, fresh: bool, library: bool) -> str:
        from covey.app.channels.plain_presenter import external_session_meta
        from covey.app.prompts import external_agent_note, external_agent_rules, memory_sections
        from covey.core import role_rules

        is_lead = self.lead_turn(ctx, job)
        is_butler = self.slim(ctx, job) and not is_lead
        ext_meta = external_session_meta(ctx.state_dir, job, ctx, getattr(self, "runtime", None))
        is_external_agent = bool(ext_meta.get("isolated")) and not is_lead and not is_butler and not proxy_topic(ctx)
        owner = lambda: self.owner_turn(ctx, job)  # noqa: E731
        principles = self.principles(ctx, job)
        project = project_context.block(ctx, job, resumed=not library)
        knowledge_text = knowledge_turn.block(ctx, job, owner_turn=owner, resumed=False)
        # A project's lead keeps no checkpoint and runs no command: no rule that writes one (记一下, memory fixes), no
        # command line to look the memory up or reach a device (its Bridge tools do both).
        remember = not is_lead and knowledge_turn.remembers(ctx, job, owner_turn=owner)
        memory_text = memory_turn.block(ctx, job, owner_turn=owner, lead=is_lead)
        memory_fix = not is_lead and memory_turn.fix_rule(ctx, job, owner)
        gists = (
            workspace_gists.block(ctx, job, owner_turn=owner)
            if fresh and not home_turn.light_topic(ctx)
            else ""
        )
        checkpoint = self.checkpoint_rules(ctx, job)
        home_block = home_turn.static_block(ctx, lead=is_lead)
        waits = self.waits_of(ctx, job)
        if is_external_agent:
            ext_note = external_agent_note(
                chat_title=str(ext_meta.get("chat_title") or ""),
                chat_type=str(ext_meta.get("chat_type") or "p2p"),
                impersonates_owner=bool(ext_meta.get("impersonates_owner", True)),
            )
            where = home_section(ctx.workspace_name, ctx.workdir, ctx.device, ctx.remote_workdir, home=home_block)
            sections = (
                *memory_sections(
                    memory_text=memory_text,
                    principles=principles,
                    project=project,
                    knowledge_text=knowledge_text,
                ),
                *((gists,) if gists else ()),
                *((REMEMBER_RULE,) if remember else ()),
                *((MEMORY_FIX_RULE,) if memory_fix else ()),
            )
            return external_agent_rules(
                self.harness.spec.prompt_agent_name,
                where,
                ext_note,
                runtime_note=self.harness.backend.prompt_runtime_note(ctx),
                notes=self.backend_notes(ctx),
                waits=waits,
                sections=sections,
                checkpoint=checkpoint,
            )
        text = bridge_rules(
            backend_name=self.harness.spec.prompt_agent_name,
            workspace_name=ctx.workspace_name,
            workdir=ctx.workdir, device=ctx.device, remote_workdir=ctx.remote_workdir,
            runtime_note=self.harness.backend.prompt_runtime_note(ctx),
            notes=(*self.backend_notes(ctx, is_lead or is_butler), *(GROUP_RULES if self.team_group(ctx, job) else ())),
            principles=principles,
            project=project,
            knowledge_text=knowledge_text,
            remember=remember,
            memory_text=memory_text,
            memory_fix=memory_fix,
            proxy=proxy_topic(ctx),
            gists=gists,
            checkpoint=checkpoint,
            home=home_block,
            waits=waits,
            lead=is_lead,
            butler=is_butler,
        )
        if not proxy_topic(ctx):
            style = role_rules.block(ctx.state_dir, role_rules.REPLY_STYLE)
            if style:
                text = f"{text}\n\n{style}"
        return text

    @staticmethod
    def _bg_allowed(ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job``'s topic passes core/topic_wake.py's gate for local 长命令 (covey bg), in a turn whose commands can
        use it (``bg_runs_here``: not in Codex's workspace-write or read-only sandbox, where it is refused)."""
        from covey.core import topic_wake

        topic = (job.topic_id if job is not None else "") or ctx.topic_id
        if (job is None or not topic or getattr(ctx, "device", "") or proxy_topic(ctx)
                or not topic_wake.bg_hint_allowed(ctx) or not topic_wake.bg_runs_here(ctx)):
            return False
        try:
            return not topic_wake.bg_refusal(ctx.state_dir, topic, job.chat_id, job_record=job)
        except (OSError, ValueError):
            return False

    @staticmethod
    def waits_of(ctx: BridgeContext, job: ReplyJob | None) -> str:
        """What a wait past app/prompts.py SHORT_WAIT_MINUTES is in ``job``'s topic (prompts.long_wait): combines
        到点回来看 (revisits.may_revisit) and local 长命令 (core/topic_wake.py bg_refusal), or the lead's next turn."""
        from covey.app.panels import revisits
        from covey.app.prompts import WAIT_BG, WAIT_BG_REVISIT, WAIT_LEAD, WAIT_REVISIT
        from covey.core.projects import topic_project

        topic = (job.topic_id if job is not None else "") or ctx.topic_id
        if job is None or not topic:
            return ""
        bg_ok = Runs._bg_allowed(ctx, job)
        try:
            if revisits.ordinary(ctx.state_dir, topic, job.chat_id):
                if revisits.records.enabled():
                    return WAIT_BG_REVISIT if bg_ok else WAIT_REVISIT
                return WAIT_BG if bg_ok else ""
            if revisits.records.enabled() and revisits.may_revisit(ctx.state_dir, topic, job.chat_id):
                return WAIT_BG_REVISIT if bg_ok else WAIT_REVISIT
            if bg_ok:
                return WAIT_BG
            if not is_butler_topic(topic, job.chat_id) and topic_project(ctx.state_dir, topic) is not None:
                return WAIT_LEAD
        except (OSError, ValueError):
            pass
        return ""

    def backend_notes(self, ctx: BridgeContext, coordinator: bool = False) -> tuple[str, ...]:
        """The backend's own constraints of ``ctx``'s turn (core/harness.py ``prompt_notes``), in the rules and in each
        resumed turn's reminder: one that changed after the session started reaches the next turn. ``coordinator``: the
        butler's or a lead's turn, told to the backend by core/harness.py COORDINATOR.
        A backend whose notes fail gives none (a line in the log): the turn goes on with the rest of its rules (F2)."""
        if coordinator:
            ctx = dataclasses.replace(ctx, options={**ctx.options, COORDINATOR: True})
        try:
            return tuple(getattr(self.harness.backend, "prompt_notes", lambda ctx: ())(ctx) or ())
        except Exception as exc:  # noqa: BLE001 - its notes never stop a turn
            self.runtime.log(f"prompt notes of {self.harness.spec.name} unavailable: {type(exc).__name__}")
            return ()

    @staticmethod
    def lead_turn(ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job``'s turn is a project's lead's (its turn held to LEAD, or its topic the lead topic): it keeps no
        checkpoint (WAVE12 C4), it asks with project_ask and tells with project_note."""
        if ctx.options.get(TOOL_LIMIT) == LEAD:
            return True
        return job is not None and is_lead(job.topic_id or ctx.topic_id, job.chat_id)

    @staticmethod
    def slim(ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job``'s turn is the butler's or a lead's (Traits.own_turn): it answers and dispatches, so its
        checkpoint contract has no steps, delivery or images (``checkpoint_rules``). No job: a topic's."""
        return job is not None and traits(job.topic_id or ctx.topic_id, job.chat_id).own_turn

    def checkpoint_rules(self, ctx: BridgeContext, job: ReplyJob | None, *, resumed: bool = False) -> str:
        """The checkpoint contract of ``job``'s turn (core/checkpoint.py checkpoint_rules, 5.9 row 7): the part every turn
        uses for a ``slim`` one; all of it at the head of a topic's new session, which may run long, change code or
        show an image. A topic's ``resumed`` turn has all of it but the image rule, which its message carries when the
        owner's words are about an image (``_images_note``): the same text every turn, so the rules' version holds
        (app/memory/rules_sent.py; it used to follow what the topic's earlier turns did). A topic's, with 话题优先 on
        (core/topic_first.py), is its version of the contract (core/checkpoint.py TOPIC_FIRST_RULES), at the system level
        and in a resumed turn's message alike."""
        if ctx.options.get(TOOL_LIMIT) == CONSULT:
            return collab_channel.RULES  # A 协作 ask: no checkpoint at all (app/turns/tool_limits.py CONSULT).
        if self.lead_turn(ctx, job):
            return LEAD_RULE  # A lead's turn: no checkpoint; its two tools say what it asks and tells.
        if self.slim(ctx, job):
            return BUTLER_CHECKPOINT_RULE
        if home_turn.light_topic(ctx):
            # 轻量档 (app/turns/home_turn.py light): a quick read-only check has no steps and no image rule (its message
            # carries that one when the owner's words are about an image, ``_images_note``); the same text every turn.
            return checkpoint_rules(steps=False, images=False, topic_first=topic_first.enabled())
        # 夜间托管 or 忙碌托管 on (core/night_auto_advance.py ``on``): the turn is told how a question may say it can go on by itself.
        # Side-lane weekday quiet window takes precedence over 忙碌托管.
        now = time.time()
        loaded = butler_settings.load(ctx.state_dir)
        night_auto = night_auto_advance.on(loaded, now)
        if night_auto and night_auto_advance.mode(loaded, now) == night_auto_advance.BUSY:
            from covey.app import lane_routing
            tid = (job.topic_id if job is not None else "") or ctx.topic_id
            cid = (job.chat_id if job is not None else "") or ""
            if lane_routing.should_suppress_busy_autonomy(ctx.state_dir, topic_id=tid, chat_id=cid, now=now):
                night_auto = False
        if not resumed or job is None:
            return checkpoint_rules(topic_first=topic_first.enabled(), night_auto=night_auto)
        return checkpoint_rules(images=False, topic_first=topic_first.enabled(), night_auto=night_auto)

    def principles(self, ctx: BridgeContext, job: ReplyJob | None) -> str:
        """The owner's principles block for ``job``'s turn (core/principles.py): ctx's workspace's always (the
        project's conventions, whoever asks), 通用 only on the owner's own turn (``owner_turn``: a colleague's topic
        in a group does not read the owner's personal preferences); '' when there are none, and for a 代答 topic,
        whose replies go to other people as the owner."""
        if proxy_topic(ctx) or memory.enabled():  # With COVEY_MEMORY=1 they are in the one memory block (app/memory/memory_turn.py).
            return ""
        owner, workspace = owner_principles.for_turn(ctx.state_dir, ctx.workspace_name)
        return principles_block(owner if self.owner_turn(ctx, job) else [], workspace, ctx.workspace_name)

    def owner_turn(self, ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job`` is the owner's own turn: the butler's always, else as app/access.py says from its
        sender (rule 11); a task runner has the Bridge's owner and state too (app/turns/runner.py). No job: not."""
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
    ) -> RunResult:
        job.bridge_run_id = job.bridge_run_id or str(uuid.uuid4())
        job.fresh_session = not session_id
        job.native_session_claims = set()
        job.result_backend = self.harness.spec.name
        job.last_backend_control = None
        live = _Live(ctx)
        if isinstance(job.recovery_context, dict) and "native_question_continuation" in job.recovery_context:
            session_id = consume_paused_question_answer(ctx, job, self.harness.spec.name, session_id)
        callbacks = self._callbacks(live, job, session_id)
        if session_id:
            callbacks.session(session_id)
        prompt, rules, system, attachments = self._prompt(live, job, session_id)
        cancel = getattr(job, "cancel_event", None)
        if cancel is not None and cancel.is_set():
            # Stopped (or a SIGTERM) while the prompt was made, as during a 换配置 handoff summary (up to 3 minutes):
            # no new Harness starts; the worker ends the turn as cancelled or interrupted.
            raise JobCancelled("任务在开始执行前停止")
        refused = self._refusal(live.ctx, session_id, job)
        if refused is not None:
            return refused
        live.ctx = self.rewinds.turn_context(live.ctx, job, session_id)
        live.ctx = self.compaction.turn_context(live.ctx, job, session_id)
        live.ctx = devices.spawn_extras(live.ctx, job.checkpoint_path)  # A device's checkpoint mirror and seed file.
        return self._run(live.ctx, job, session_id, progress_callback, callbacks, prompt, rules if system else "",
                         attachments)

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
                        mark_system_rules(live.ctx, self.harness.spec.name, sid)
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
            if kind == "tools_left_out":
                self.runtime.log(agy_tools.log_line(data, job_id=job.job_id))
                try:
                    upsert_job_record(live.ctx.state_dir, job.message_id, tools_left_out=data)
                except (OSError, ValueError) as exc:
                    self.runtime.log(f"tools_left_out of job=#{job.job_id} not recorded: {type(exc).__name__}")
                return None
            if kind == "prompt_read":  # The turn a ↩️ 回退 would drop starts here (app/launch/rewind.py).
                try:
                    self.rewinds.prompt_read(live.ctx, job, data)
                except (OSError, ValueError) as exc:
                    self.runtime.log(f"prompt of job=#{job.job_id} not recorded: {type(exc).__name__}")
                return None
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
        setattr(job, memory_turn.UNREAD, "")  # Read again for this run (a retried job is the same object).
        # What the turn may do (app/turns/tool_limits.py), in its context before anything of it runs.
        live.ctx = tool_limits.limited(self.runtime.access, live.ctx, job, self.runtime.log)
        # A topic that keeps off this machine's files (app/turns/home_turn.py external): each Harness leaves the home's own
        # instruction files out.
        live.ctx = home_turn.isolated(live.ctx)
        # A fork replaces ctx; the callbacks read it when they are called.
        live.ctx, prompt = self._turn_message(live.ctx, job, session_id)
        # What ``covey device`` needs of this turn (its limit, its chat's space), in its run directory (COVEY_DEVICES=1).
        repos_turn.start_devices(live.ctx, job, self.runtime.access, self.runtime.log)
        caps = backend_capabilities(self.harness.backend, live.ctx)
        # The rules at the system level where the Harness has a channel (app/memory/rules_sent.py; COVEY_SYSTEM_RULES=0: none):
        # what this turn's session has of them, before the butler's turn, whose own rules and pack follow it.
        system = (bool(gates.value(caps, "system_rules")) and rules_sent.enabled() and not proxy_topic(live.ctx)
                  and live.ctx.options.get(TOOL_LIMIT) != CONSULT)  # A 协作 ask's fork has its helper's: rules in its message.
        rules = self.bridge_rules(live.ctx, job, system=True) if system else ""
        job.rules_plan = self._rules_plan(live.ctx, job, session_id, rules, caps) if system else None
        # The butler's turn (app/butler/butler.py): its rules and snapshot open the message, its Bridge tools
        # join the run; the whole snapshot on a new session and on one compacted before this turn.
        live.ctx, prompt = butler_turn(live.ctx, job, prompt, session_id, self.compaction, self.runtime.log, self.harness)
        # Per-turn static plugin skills & stdio MCP injection (core/plugin_inject.py): gated by tool_limits_map.limit,
        # filtered by role scope, ordered strictly after core bridge servers.
        live.ctx, plugin_note = self._inject_plugins(live.ctx, job)
        live.ctx = self._inject_browser(live.ctx, job)
        ctx = live.ctx
        fresh = fresh and not ctx.options.get("track_fork")  # A track's fork has its source's conversation and rules.
        if not system:
            rules = self.bridge_rules(ctx, job, fresh=fresh)
        caps = backend_capabilities(self.harness.backend, ctx)
        # A native session keeps the system rules of its first invocation: a new one starts with them, a fork has its
        # source's, a resumed one has them only if it started with them; a Harness that reads them again at every turn
        # (``system_rules`` "turn") has them in any session.
        source = session_id or ctx.options.get("fork_session")
        live.rules_session = system and (rules_sent.refresh_of(caps) == rules_sent.REREAD or (
            started_with_system_rules(ctx, self.harness.spec.name, source) if source else True))
        if system and not live.rules_session:
            job.rules_plan = None  # A session from before: its rules in each resumed turn's message, as before.
        prompt = self._with_rules(ctx, job, prompt, rules, system=system, fresh=fresh, rules_session=live.rules_session)
        # A Harness that reads them again at every turn keeps the session's own there (its cache), the turn's told above.
        rules = rules_sent.system_text(job.rules_plan, rules) if system else rules
        job.covey_rules_tokens = context_breakdown.estimate_rules_tokens(rules, None if ctx.device else ctx.workdir)
        job.covey_rules_in_chat = not live.rules_session
        self._note_rules(ctx, job, fresh=fresh)
        if ctx.options.get(TOOL_LIMIT) == CONSULT:
            # A 协作 ask: no checkpoint file, no context or repository note; its limit's words last.
            prompt += collab_channel.record_note(ctx) + tool_limits.note(ctx)
        else:
            # 代发's rule at the tail, only when the turn may send (app/proxy/owner_send.py turn_note), never in the owner's words.
            prompt += (self._checkpoint_note(ctx, job, resumed=not fresh and not live.rules_session) + self._turn_tail(ctx, job)
                       + self._context_note(ctx, job, session_id)
                       + self._repo_note(ctx, job) + owner_send.turn_note(ctx, job, getattr(self.runtime, "access", None))
                       + (("\n\n" + plugin_note) if plugin_note else "")
                       + tool_limits.note(ctx))
        # Extract native image attachments only from this turn's own message so earlier_history, state_pack, rules,
        # memory, and checkpoint notes never re-send historical images on fresh sessions or later turns.
        attachments = self._image_attachments(ctx, job.prompt_text or job.user_text)
        if ctx.device:
            prompt, attachments, live.ctx = self._stage_attachments(ctx, job, prompt, attachments)
        prompt, attachments = self._fit_images(live.ctx, job, caps, prompt, attachments)
        return prompt, rules, system, attachments

    def _inject_plugins(self, ctx: BridgeContext, job: ReplyJob | None) -> tuple[BridgeContext, str]:
        """Inject static enabled plugin skills and stdio MCP servers for this turn, strictly gated by tool limit."""
        is_lead = self.lead_turn(ctx, job)
        is_butler = self.slim(ctx, job) and not is_lead
        try:
            bundle = plugin_inject.prepare_turn(ctx, is_butler=is_butler, is_lead=is_lead)
        except Exception as exc:  # noqa: BLE001 - plugin metadata errors never stop a turn
            self.runtime.log(f"plugin inject unavailable: {type(exc).__name__}")
            return ctx, ""
        for warn in bundle.warnings:
            self.runtime.log(f"plugin inject: {warn}")
        ctx = plugin_inject.apply_to_context(ctx, bundle)
        if bundle.skills_blocked or not bundle.skills or getattr(ctx, "device", ""):
            return ctx, ""
        projected, unprojected = plugin_inject.sync_workspace_plugin_skills(
            Path(ctx.workdir),
            bundle,
            external=bool(ctx.options.get(EXTERNAL)),
        )
        harness_name = self.harness.spec.name
        if harness_name == "agy" or getattr(self.harness.backend, "mounts_plugin_skills", False):
            return ctx, ""
        if harness_name == "dsh":
            return ctx, plugin_inject.skills_prompt_note(bundle.skills)
        if not projected:
            return ctx, plugin_inject.skills_prompt_note(bundle.skills)
        return ctx, plugin_inject.skills_prompt_note(unprojected)

    def _inject_browser(self, ctx: BridgeContext, job: ReplyJob | None) -> BridgeContext:
        """A topic's turn gets the browser tools (core/browser_client.py ``mcp_server``) beside the Bridge's core servers;
        the butler's and a lead's turns, which hand work on, do not."""
        if self.slim(ctx, job):
            return ctx
        server = browser_client.mcp_server(ctx)
        if server is None:
            return ctx
        config = dict(ctx.options.get("mcp_config") or {})
        servers = {**(config.get("mcpServers") or {}), browser_client.MCP_SERVER: server}
        meta = ctx.options.get(plugin_inject.MCP_META_OPTION)
        config["mcpServers"] = plugin_inject.ordered_mcp_servers(servers, meta if isinstance(meta, dict) else {})
        return dataclasses.replace(ctx, options={**ctx.options, "mcp_config": config})

    def _stage_attachments(self, ctx: BridgeContext, job: ReplyJob, prompt: str, attachments):
        """(prompt, attachments, context) of a device turn with the files this turn's own message names put on the device
        (app/nodes/device_files.py): the prompt names the copies, any leftover hub incoming_media path is swept, an image
        gains its ``device_path``, and the directory they are in is the context's ``device_incoming`` (Codex's workspace
        reader may read it). Files left out are one line on the task card and in the log."""
        staged = device_files.stage(ctx, job, prompt, attachments, source_text=job.prompt_text or job.user_text)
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
        """The failed result of a turn that may not start (its workdir is missing, a member's read-only turn on a
        Harness that cannot hold it, a spent quota), or None when it may. A device's directory is the device's to answer
        (``_device_refusal``); the hub's stand-in never exists."""
        if ctx.device:
            detail = self._device_refusal(ctx, job)
            if detail:
                outcome = ExecutionOutcome("failed", "workdir_missing", cleanup_confirmed=True, protection_confirmed=True)
                return RunResult(outcome.summary(detail), session_id, True, None, outcome, failure_detail=detail)
        elif not Path(ctx.workdir).is_dir():
            # Every backend would fail to start here, each with a generic transport error (an extension's too). Its path
            # said, and that it was the home the topic started in when the service has moved to another since
            # (docs/operations.md 换主目录).
            outcome = ExecutionOutcome("failed", "workdir_missing", cleanup_confirmed=True, protection_confirmed=True)
            detail = missing_workdir_words(ctx)
            return RunResult(outcome.summary(detail), session_id, True, None, outcome, failure_detail=detail)
        refused = self._limit_refusal(ctx)
        if refused:
            # A turn held to reading never runs where it could do more (app/turns/tool_limits.py refusal).
            outcome = ExecutionOutcome("failed", "read_only_refused", cleanup_confirmed=True, protection_confirmed=True)
            return RunResult(outcome.summary(refused), session_id, True, None, outcome, failure_detail=refused)
        found = quota_hold.blocks(ctx.state_dir, self.harness.spec.name, ctx.model)
        if found:
            # A gateway's quota spent until its reset: the turn would only fail the same way, minutes later.
            refused = quota_hold.failure_words(*found)
            reset_at = float(found[1].get("reset_at") or 0)
            outcome = ExecutionOutcome("failed", "quota_exhausted", cleanup_confirmed=True, protection_confirmed=True)
            return RunResult(refused, session_id, True, None, outcome, failure_detail=refused,
                             limit={"reset_at": reset_at} if reset_at > 0 else None)
        found = self._backend_refusal(ctx)
        if found:
            # The Harness knows the turn would only fail (its model gone from the account, its quota held, T872).
            code, refused, reset, *more = found
            outcome = ExecutionOutcome("failed", code, cleanup_confirmed=True, protection_confirmed=True)
            said = more[0] if more and isinstance(more[0], dict) else {}  # The limit's other fields (agy's model group).
            return RunResult(outcome.summary(refused), session_id, True, None, outcome, failure_detail=refused,
                             limit={**said, "reset_at": reset} if reset else None)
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
        """Why the turn may not start for its limit (app/turns/tool_limits.py refusal), or '' when it may."""
        return tool_limits.refusal(ctx, backend_capabilities(self.harness.backend, ctx), self.harness.spec.title)

    def _run(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None, progress_callback, callbacks, prompt: str,
             system_rules: str, attachments) -> RunResult:
        """The turn on the backend, then what its commands left running stopped and its checkpoint question left; a card
        app/turns/question_bounce.py sends back first runs the backend once more.

        On a zero-side-effect proxy-drift regional HTTP 400 (``is_region_400``), performs one silent fast retry after
        ``REGION_400_DELAY`` seconds before surfacing the failure.
        """
        region_retried = False
        while True:
            claims_before = set(job.native_session_claims)
            try:
                result = normalize_run_result(self.harness.backend.run(RunRequest(ctx, prompt, session_id, progress_callback,
                    callbacks, RunInputs(job.cancel_event, job.checkpoint_path, tuple(attachments), job.bridge_run_id),
                    system_rules)))
            finally:
                # The backend has closed its Harness: what the turn's commands left running (app/turns/leftovers.py).
                stop_task_leftovers(self.runtime, self.interaction, ctx, job)
            if (not region_retried and result.is_error and result.public_reply is None
                    and not job.cancel_event.is_set() and not job.interrupted
                    and getattr(job.tool_trace, "total", 0) == 0
                    and result.outcome is not None and result.outcome.status == "failed"
                    and result.outcome.error_code not in ("policy_refusal", "policy_fallback", "cancelled")
                    and is_region_400(" ".join(filter(None, (result.backend_said, result.failure_detail, result.text))))):
                # Release any freshly claimed empty session from attempt 1 so attempt 2 does not trip session_guard.
                stale_claims = set(job.native_session_claims) - claims_before
                if result.session_id and result.session_id != session_id:
                    stale_claims.add(result.session_id)
                for sid in sorted(stale_claims):
                    try:
                        finish_native_session(ctx, self.harness.spec.name, sid, job.bridge_run_id, False)
                    except Exception as exc:  # noqa: BLE001 - best-effort cleanup before silent fast retry
                        self.runtime.log(f"region-400 stale session release failed: {type(exc).__name__}")
                    job.native_session_claims.discard(sid)
                region_retried = True
                self.runtime.log(f"region-400 silent fast retry job=#{job.job_id} delay={REGION_400_DELAY}s")
                if not job.cancel_event.wait(REGION_400_DELAY):
                    continue
            break
        if region_retried and result.is_error and not result.failure_detail:
            result = dataclasses.replace(
                result,
                failure_detail="上游返回区域受限（HTTP 400），已静默快重试 1 次仍失败；请检查代理出口节点后重试",
            )
        bounce = question_bounce.due(self, ctx, job, session_id, result)
        if bounce is not None:  # A card of small choices without their costs, or a plan asked about before it was given.
            result = question_bounce.rerun(self, ctx, job, result, bounce, progress_callback, callbacks, system_rules)
        self._leave_checkpoint_question(ctx, job, result)
        return quota_failure.refine(self.harness.spec.name, ctx, self._quota_words(ctx, result))

    def _quota_words(self, ctx: BridgeContext, result: RunResult) -> RunResult:
        """A turn that failed on a gateway's spent quota, in core/quota_hold.py's words: when it is back (the hold
        the failure left, if it said), that every model on it shares it, and where to go instead."""
        outcome = result.outcome
        if outcome is None or outcome.error_code != "quota_exhausted":
            return result
        gateway = gateways.quota_gateway(self.harness.spec.name, ctx.model)
        if gateway is None or not gateway.quota_pattern:
            return result  # A quota of the Harness's own account: its words stand.
        detail = quota_hold.failure_words(gateway, quota_hold.read(ctx.state_dir, gateway))
        return dataclasses.replace(result, text=detail if result.is_error else result.text, failure_detail=detail)

    def _topic_root_id(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """This topic's own Feishu thread root message ID, or '' for butler, lead and proxy topics."""
        topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
        chat_id = str(getattr(job, "chat_id", "") or "")
        if is_butler_topic(topic_id, chat_id) or proxy_topic(ctx):
            return ""
        try:
            root = str(read_topic(ctx).get("root_id") or "").strip()
        except (OSError, ValueError, KeyError, TypeError):
            root = ""
        return root or str(getattr(ctx, "reply_to_message_id", "") or "").strip()

    def _session_saw_topic_root(self, ctx: BridgeContext, job: ReplyJob, session_id: str, root_id: str) -> bool:
        """Whether ``session_id`` already saw ``root_id`` (the topic's first message or an earlier completed turn that
        carried its background). Returns True when no prior records remain for ``session_id``, and False when all
        completed turns of ``session_id`` only quoted other messages in the thread without carrying the root.
        Each resumed turn of a thread asks this before it runs: jobs/ alone answers when it has a turn of ``session_id``,
        the archive unread (it can hold every turn of the topic older than a month). Only a topic back after a month, whose
        session's turns all went to the archive, has its turns read there, newest first and only until one answers, among
        the newest TURNS_KEPT of the topic (core/job_archive.py)."""
        root_marker = f"- root_id: `{root_id}`"

        def ended(record):
            return (record.get("job_id") != job.job_id and record.get("session_id") == session_id
                    and record.get("status") in ("done", "waiting_user", "continued"))

        try:  # Around the loop: the archived turns are read as it takes them.
            same = [r for r in self.harness.topic_records(ctx, job.chat_id) if ended(r)] or (
                r for r in islice(self.harness.earlier_turns(ctx, job.chat_id), job_archive.TURNS_KEPT) if ended(r))
            seen = False
            for record in same:
                seen = True
                prompt = str(record.get("prompt_text") or "")
                if record.get("message_id") == root_id or (TOPIC_ROOT_HEAD in prompt and drop_topic_root(prompt, root_id) != prompt):
                    return True
                if "回复上下文：" not in prompt or root_marker not in prompt:
                    return True
            return not seen
        except (OSError, ValueError, AttributeError):
            return True

    @staticmethod
    def _dedup_earlier_topic_root(rows: list[dict], root_id: str, said: str) -> list[dict]:
        """Drop repeated TOPIC_ROOT_HEAD blocks from earlier user rows once ``root_id`` is already in ``said`` or an
        earlier row, keeping the latest message's copy intact on fresh, switched, or reopened turns."""
        if not root_id:
            return rows
        seen = TOPIC_ROOT_HEAD in said and drop_topic_root(said, root_id) != said
        out = []
        for row in rows:
            if isinstance(row, dict) and row.get("role") == "user":
                content = str(row.get("content") or "")
                if row.get("message_id") == root_id:
                    seen = True
                elif TOPIC_ROOT_HEAD in content:
                    stripped = drop_topic_root(content, root_id)
                    if stripped != content:
                        if seen:
                            row = {**row, "content": stripped or content}
                        else:
                            seen = True
            out.append(row)
        return out

    def _turn_message(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None) -> tuple[BridgeContext, str]:
        """The message before the rules, and the context to run in (a fork's first run has its own)."""
        said = job.prompt_text or job.user_text  # The history's last row is these words (``earlier_history``).
        root_id = self._topic_root_id(ctx, job)
        if session_id:
            resumed = said
            if root_id and TOPIC_ROOT_HEAD in said and self._session_saw_topic_root(ctx, job, session_id, root_id):
                resumed = drop_topic_root(said, root_id) or said
            return ctx, resume_message(resumed + proxy_turn_note(ctx, job))
        user_text = said + proxy_turn_note(ctx, job)
        history_snapshot = (
            job.history_snapshot if job.history_snapshot is not None else recent_history(ctx.history_path)
        )
        ctx, history_snapshot = self.forks.fork_start(ctx, history_snapshot)
        # A 协作 ask's channel (app/collab/collab_channel.py): a fork of its helper's session, else the helper's record.
        ctx, history_snapshot = collab_channel.fork_start(self.harness, self.runtime.log, ctx, job, history_snapshot)
        history_snapshot = self.named_rows(job.chat_id, history_snapshot)
        if getattr(job, "policy_retry", None):
            # A retry after a safety refusal (app/turns/policy_retry.py) starts from its own snapshot, the refused round
            # taken out: a switch handoff would bring that round back, and the switch notice, again.
            earlier = self._dedup_earlier_topic_root(earlier_history(history_snapshot, job.message_id, said), root_id, said)
            return ctx, first_turn_message(user_text, earlier)
        # The old model's summary is not asked for a turn generate_reply refuses below (a missing workdir, a member's
        # read-only turn on a Harness that cannot hold it).
        history_snapshot, handoff = self.switch.switch_handoff(
            ctx, history_snapshot, getattr(job, "cancel_event", None),
            ready=lambda: (bool(ctx.device) or Path(ctx.workdir).is_dir()) and not self._limit_refusal(ctx),
            note=lambda text: self._bridge_note(ctx, job, "bridge-handoff", text),
            show=lambda element: self._handoff_block(ctx, job, element))
        relay = getattr(job, "session_relay", None)
        if relay and not handoff:
            # The topic's conversation is on an account that is out (app/turns/sessions.py relay) or unresumable: a new one, handed on.
            if relay.get("mode") == "unresumable":
                brief = earlier_history(history_snapshot, job.message_id, said)
                lines = []
                for row in brief[-4:]:
                    who = row.get("speaker") or ("用户" if row.get("role") == "user" else "助手")
                    content = str(row.get("content") or "")
                    if row.get("speaker") and content.startswith(SENDER_HEAD):
                        content = content.partition("\n")[2]  # The name is in front: its own 发送者 line goes.
                    if root_id and row.get("role") == "user":
                        content = drop_topic_root(content, root_id) or content
                    body = " ".join(content.split())
                    if body:
                        body = body[:240] + ("…" if len(body) > 240 else "")
                        lines.append(f"- {who}：{body}")
                summary_body = "\n".join(lines) if lines else "暂无可读取的旧会话转写，请结合下方最近对话记录直接接着处理。"
                handoff = (
                    "\n\n[会话续接摘要]\n"
                    "原原生会话已不可续接，已自动为你新开一轮并附上简明前情摘要（工作区不变）：\n"
                    f"{summary_body}"
                )
                self._bridge_note(ctx, job, "bridge-relay", "原原生会话已不可续接，已携带简明上下文摘要新开会话继续处理")
            else:
                handoff = relay_handoff(ctx, self.harness.backend, relay)
                if handoff:
                    self._bridge_note(ctx, job, "bridge-relay", f"{relay['why']}；会话不带到别的账号上续，这一轮开新会话接着做（已交接）")
        earlier = self._dedup_earlier_topic_root(earlier_history(history_snapshot, job.message_id, said), root_id, said)
        if proxy_topic(ctx):
            earlier = brief_history(earlier)  # Each earlier batch by its messages; its rules are this batch's.
            return ctx, first_turn_message(user_text, earlier) + handoff
        # Bound every earlier message with a full-text path so recent history never crowds out the latest message.
        bounded = capped(earlier, transcript_path=transcript_path_of(handoff), ctx=ctx,
                         max_total_bytes=RECENT_HISTORY_BUDGET_BYTES)
        return ctx, first_turn_message(user_text, bounded) + handoff

    def team_group(self, ctx: BridgeContext, job: ReplyJob | None) -> bool:
        """Whether ``job``'s topic is an ordinary topic of a group open to its members (app/access.py active), whose rules
        say who speaks there (app/prompts.py GROUP_RULES): not a 代答 topic; False without an access."""
        access = getattr(getattr(self, "runtime", None), "access", None)
        chat = str(getattr(job, "chat_id", "") or "")
        return bool(chat) and access is not None and not proxy_topic(ctx) and bool(access.active(chat))

    def named_rows(self, chat_id: str, rows: list[dict]) -> list[dict]:
        """``rows`` (a topic's history) with each group message's ``speaker``: who said it as the Bridge names him now
        (app/access.py speaker, from the open_id the line kept), for the history (app/prompts.py render_history) and the
        relay's summary, so a topic several people take turns in does not fold them into one 用户."""
        access = getattr(getattr(self, "runtime", None), "access", None)
        if access is None:
            return rows
        known: dict[str, str] = {}
        named = []
        for row in rows:
            sender = str(row.get("sender_id") or "") if row.get("chat_type") == "group" else ""
            if sender and row.get("role") == "user":
                if sender not in known:
                    known[sender] = access.speaker(chat_id, sender)
                row = {**row, "speaker": known[sender]}
            named.append(row)
        return named

    def _handoff_block(self, ctx: BridgeContext, job: ReplyJob, element: dict) -> None:
        """The 交接 block (app/launch/switch_handoff.py) on the job's task card, right above its answer; replaced in place."""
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
                    system: bool, fresh: bool, rules_session: bool) -> str:
        if fresh or not rules_session or not (proxy_topic(ctx) or ctx.options.get(TOOL_LIMIT) == CONSULT):
            # COVEY_MEMORY=1: the numbers carried, every turn of a topic (a resumed session with the rules at system level
            # carries them too: its tail does), not a 代答 topic's or a 协作 ask's resumed one.
            memory_turn.record(ctx, job, lambda: self.owner_turn(ctx, job), self.runtime.log)
        if not system and fresh:
            prompt = rules + "\n\n" + prompt
        elif system and fresh and not ctx.options.get("fork_session"):
            background = self._background(ctx, job)  # The rules are at the system level; what changes is here.
            prompt = background + "\n\n" + prompt if background else prompt
        elif rules_session:
            # The session has the rules at the system level (app/memory/rules_sent.py): an older version of them is told the
            # turn's whole, which replaces the Bridge's rules there and any version a message told before; a session told
            # another version and back on its own again hears once that the one told is over.
            mode = rules_sent.mode_of(job)
            if mode == rules_sent.OVERRIDE:
                # The butler's turn (the pilot) is told only what changed when it is little (rules_sent.changes).
                butler = self.slim(ctx, job) and not self.lead_turn(ctx, job)
                base = rules_sent.system_base(ctx, job, job.rules_plan) if butler else ""
                prompt += "\n\n" + rules_sent.override(rules, job.rules_plan.current, base, job.rules_plan.told)
            elif mode == rules_sent.REVERT:
                prompt += "\n\n" + rules_sent.revert(job.rules_plan)
        elif not proxy_topic(ctx):
            # A 代答 topic's batch prompts carry its rules each turn (core/proxy.py batch_prompt): nothing appended.
            # Sessions without the rules at system level (older ones, or no such channel); their original prompts may still describe the tool repository as the
            # output root, or compaction may have dropped them.
            # The principles too: one the owner gave after the session started reaches its next turn.
            principles = self.principles(ctx, job)
            # The project's memory too (COVEY_PROJECT_MEMORY=1): one noted after the session started reaches its next turn.
            project = project_context.block(ctx, job, resumed=True)
            # The knowledge entries (core/knowledge.py) too, only those since the topic's previous turn.
            owner = lambda: self.owner_turn(ctx, job)  # noqa: E731
            is_lead = self.lead_turn(ctx, job)
            is_butler = self.slim(ctx, job) and not is_lead
            knowledge_text = knowledge_turn.block(ctx, job, owner_turn=owner, resumed=True)
            remember = not is_lead and knowledge_turn.remembers(ctx, job, owner_turn=owner)  # As ``_rules_text``.
            memory_text = memory_turn.block(ctx, job, owner_turn=owner, lead=is_lead)
            memory_fix = not is_lead and memory_turn.fix_rule(ctx, job, owner)
            # The backend's constraints of this turn, and the 主目录段 as
            # the rules have it: a topic from the home keeps its repo map and the rules of working from it (T900 W0-4).
            where = home_section(ctx.workspace_name, ctx.workdir, ctx.device, ctx.remote_workdir,
                                 home=home_turn.static_block(ctx, lead=is_lead))
            from covey.app.channels.plain_presenter import is_isolated_external
            is_external_agent = bool(is_isolated_external(getattr(self, "runtime", None), job, ctx)) and not is_lead and not is_butler
            prompt += "\n\n" + resume_reminders(
                self.backend_notes(ctx, is_lead or is_butler), lead=is_lead, butler=is_butler,
                external_agent=is_external_agent,
            ) + (
                "\n\n" + where + ("\n\n" + memory_text if memory_text else "")
                + ("\n\n" + principles if principles else "")
                + ("\n\n" + project if project else "")
                + ("\n\n" + knowledge_text if knowledge_text else "")
                + "\n\n" + self.checkpoint_rules(ctx, job, resumed=True) + ("\n\n" + REMEMBER_RULE if remember else "")
                + ("\n\n" + MEMORY_FIX_RULE if memory_fix else ""))
        return prompt

    def _rules_plan(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None, rules: str,
                    caps) -> rules_sent.Plan | None:
        """What ``job``'s turn tells of its system-level ``rules`` (app/memory/rules_sent.py ``make``), from the session's record
        and the topic's last two turns. Never raises: a plan that cannot be made tells them whole."""
        if job.kind != "chat":
            return None
        current = rules_sent.version(rules)
        try:
            done = islice((record for record in self.harness.earlier_turns(ctx, job.chat_id)
                           if record.get("job_id") != job.job_id and record.get("status") not in RUNNING), 2)
            previous, before = ([*done] + [None, None])[:2]
            return rules_sent.make(ctx, job, session_id, current=current, refresh=rules_sent.refresh_of(caps),
                                   previous=previous, before=before, text=rules)
        except Exception as exc:  # noqa: BLE001 - the turn tells its rules whole
            self.runtime.log(f"rules plan of job=#{job.job_id} unavailable: {type(exc).__name__}")
            return rules_sent.Plan(rules_sent.OVERRIDE, "unreadable", current, rules_sent.refresh_of(caps), False)

    def _note_rules(self, ctx: BridgeContext, job: ReplyJob, *, fresh: bool) -> None:
        """What the turn did with its rules on its job record (``rules_sent``: system, override, revert, or full for rules in
        the message; ``rules_sent_reason`` with a plan, app/memory/rules_sent.py decide): none for a 代答 topic. A failure is a
        line in the log."""
        if proxy_topic(ctx):
            return
        found = getattr(job, "rules_plan", None)
        plan = found if isinstance(found, rules_sent.Plan) else None
        fields = {"rules_sent": plan.mode if plan else rules_sent.FULL}
        if plan is not None:
            fields["rules_sent_reason"] = plan.reason
        try:
            upsert_job_record(ctx.state_dir, job.message_id, **fields)
        except (OSError, ValueError) as exc:
            self.runtime.log(f"rules sent of job=#{job.job_id} not recorded: {type(exc).__name__}")

    def _checkpoint_note(self, ctx: BridgeContext, job: ReplyJob, *, resumed: bool = False) -> str:
        """The checkpoint file and the previous status; continuing an answered task closes its card. None in a 代答
        topic: its turns never wait for the owner and write no checkpoint (app/prompts.py proxy_constraints)."""
        if not job.checkpoint_path or proxy_topic(ctx):
            return ""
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
        prior = owner_send.untaken(ctx, job, prior)  # The 代发 drafts the Bridge took in are in the turn's 代发 note (T825).
        if self.lead_turn(ctx, job):
            # A lead keeps no checkpoint: no file to name, only what an answered turn of it left to check (its questions).
            told = checkpoint_note(Path(job.checkpoint_path), prior).partition("\n")[2]
            return "\n\n" + told if told else ""
        system = rules_sent.at_system(job)  # The notes' fixed rules are there with the bridge rules (``_system_notes``).
        return ("\n\n" + checkpoint_note(Path(job.checkpoint_path), prior, shown=shown) + self._gist_note(ctx, job, system=system)
                + self._revisit_note(ctx, job, system=system) + self._bg_note(ctx, job, system=system)
                + self._lane_note(ctx, job)
                + self._ask_note(ctx, job, system=system)
                + self._collab_note(ctx, job)
                + self._criteria_note(ctx, job) + self._images_note(ctx, job, resumed=resumed))

    def _turn_tail(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """The turn's dynamic block (app/prompts.py turn_tail): the memory's (app/memory/memory_turn.py tail), the repositories'
        (app/turns/repos_turn.py tail) and the Feishu docs bound as its notes (app/prompts.py note_docs_block); none in a
        代答 topic. '' while all are empty, as before the overhaul."""
        if proxy_topic(ctx):
            return ""
        topic = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
        return turn_tail(memory_turn.tail(ctx, job, lambda: self.owner_turn(ctx, job), lead=self.lead_turn(ctx, job)),
                         repos_turn.tail(ctx, job), note_docs_block(ctx.state_dir, topic))

    def _dead_subagents(self, ctx: BridgeContext, job: ReplyJob) -> dict | None:
        """What the subagents of the topic's last ended task delivered (app/turns/subagent_recovery.py), when that task failed
        or was interrupted and ``job`` is the owner's next message, not a retry (which carries it already); None else."""
        if job.recovery_context is not None or job.kind != "chat":
            return None
        try:
            ended = next((r for r in self.harness.earlier_turns(ctx, job.chat_id)
                          if r.get("job_id") != job.job_id and r.get("status") in ENDED), None)
        except (OSError, ValueError, AttributeError):
            return None
        return subagent_recovery.collect(self.harness, ctx, ended) if ended else None

    @staticmethod
    def _repo_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """One line when other topics work in this topic's git repository (app/launch/repo_peers.py); '' without."""
        line = repo_peers.note(ctx, job)
        return "\n\n" + line if line else ""

    def _context_note(self, ctx: BridgeContext, job: ReplyJob, session_id: str | None) -> str:
        """The lines about the previous turn for an ordinary topic's resumed turn: its context high in its window (app/prompts.py
        context_high: its figures, the checkpoint first, then the turn as usual), and its delivered reply, as the owner read
        it (the polished one when it went out: core/reply_check.py shown_shape), long to read on a phone (core/reply_check.py
        format_reminder). '' for a new session, the butler's family (it compacts; a project's
        lead rebuilds its session from the disk) and a 代答 topic, and for a previous turn that says neither."""
        topic = job.topic_id or ctx.topic_id
        if not session_id or not job.checkpoint_path or proxy_topic(ctx) or is_butler_topic(topic, job.chat_id):
            return ""
        try:
            last = next((r for r in self.harness.earlier_turns(ctx, job.chat_id)
                         if r.get("job_id") != job.job_id and r.get("status") in ENDED), None)
        except (OSError, ValueError, AttributeError):
            return ""
        shape = (reply_check.format_reminder(reply_check.shown_shape(last))
                 if last and last.get("status") in DELIVERED and not self.slim(ctx, job) else "")
        return "".join("\n\n" + line for line in (context_high(last), shape) if line)

    @staticmethod
    def _criteria_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """The topic's completion criteria and how its checkpoint marks them (core/criteria.py note), '' for a topic
        without: its message is as before."""
        found = criteria.note(criteria.read(ctx.state_dir, job.topic_id or ctx.topic_id))
        return "\n\n" + found if found else ""

    def _images_note(self, ctx: BridgeContext, job: ReplyJob, *, resumed: bool = False) -> str:
        """show_images's rule in the message of a ``slim`` turn or a ``resumed`` one (their rules lack it) whose owner's words
        are about an image to show at once (core/checkpoint.py images_note); '' otherwise."""
        note = images_note(job.user_text) if self.slim(ctx, job) or resumed or home_turn.light_topic(ctx) else ""
        return "\n\n" + note if note else ""

    @staticmethod
    def _gist_note(ctx: BridgeContext, job: ReplyJob, *, system: bool = False) -> str:
        """话题要点's rule and the topic's current gist (COVEY_PROJECT_TIDY on, an ordinary topic or a project's topic: not the
        butler's family, not a lead), '' otherwise (core/checkpoint.py TOPIC_GIST_RULE). ``system``: the rule is at the
        system level with the bridge rules (``_system_notes``): the gist alone."""
        from covey.core import project_proposals, topic_gist

        topic = job.topic_id or ctx.topic_id
        if not project_proposals.enabled() or not topic or is_butler_topic(topic, job.chat_id):
            return ""
        note = gist_note(topic_gist.lines(topic_gist.read(ctx.state_dir, topic)))
        return "\n\n" + (note.removeprefix(TOPIC_GIST_RULE + "\n") if system else note)

    @staticmethod
    def _lane_note(ctx: BridgeContext, job: ReplyJob) -> str:
        """Main/side lane note (COVEY_SIDE_QUIET): tells a topic/lead when side-lane daytime quiet applies."""
        topic_id = str(getattr(job, "topic_id", "") or ctx.topic_id or "")
        if not topic_id:
            return ""
        from covey.app import lane_routing
        try:
            note = lane_routing.turn_lane_note(ctx.state_dir, topic_id, chat_id=str(job.chat_id or ""))
            return ("\n\n" + note) if note else ""
        except (OSError, ValueError):
            return ""

    @staticmethod
    def _revisit_note(ctx: BridgeContext, job: ReplyJob, *, system: bool = False) -> str:
        """到点回来看's rule (COVEY_REVISIT=1, a topic that may ask for one: app/panels/revisits.py may_revisit, an ordinary one and with
        话题优先 on a project's member topic too; 条件回看's part where a check would be taken, checks_allowed), '' otherwise and when it is at the system level (``system``: the same
        predicate puts it there, ``_system_notes``)."""
        from covey.app.panels import revisits

        topic = job.topic_id or ctx.topic_id
        if system or not revisits.records.enabled() or not revisits.may_revisit(ctx.state_dir, topic, job.chat_id):
            return ""
        checks_too = revisits.checks.enabled() and not revisits.checks_allowed(ctx.state_dir, topic, job.chat_id)
        return "\n\n" + revisits.revisit_rule(checks_too)

    @staticmethod
    def _bg_note(ctx: BridgeContext, job: ReplyJob, system: bool = False) -> str:
        """长命令 (covey bg) rule, injected only when core/topic_wake.py allows this topic and not already at system level."""
        from covey.app.panels import bg_commands

        if system or not Runs._bg_allowed(ctx, job):
            return ""
        return "\n\n" + bg_commands.BG_RULE

    def _ask_note(self, ctx: BridgeContext, job: ReplyJob, *, system: bool = False) -> str:
        """话题转交管家与子话题直交负责人的规则 (app/butler/butler_asks.py: COVEY_PROJECTS=1 with the butler on, the
        owner's own turn of a topic in a chat with a butler), '' otherwise and when it is at the system level."""
        from covey.app.butler import butler_asks

        topic = job.topic_id or ctx.topic_id
        if system or not butler_asks.offered(self.runtime.access, ctx.state_dir, job, topic):
            return ""
        member = bool(butler_asks.member_project(ctx.state_dir, topic, job.chat_id))
        return "\n\n" + butler_asks.rule(member=member)

    def _system_notes(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """The rules of the notes above that are the same every turn (话题要点, 到点回来看, 长命令, 话题转交管家), for the rules at the
        system level (WAVE12 C9: they were in every turn's message); '' for none."""
        rules = [TOPIC_GIST_RULE if self._gist_note(ctx, job) else "", self._revisit_note(ctx, job).strip(),
                 self._bg_note(ctx, job).strip(), self._ask_note(ctx, job).strip()]
        return "\n\n".join(rule for rule in rules if rule)

    def _collab_note(self, ctx: BridgeContext, job: ReplyJob) -> str:
        """协作 (app/collab/collab_flow.py, COVEY_COLLAB=1): the rule for asking other topics in the owner's own turn of a topic
        that may, or in an integrator's continuation what the owner said since; '' otherwise."""
        from covey.app.collab import collab_flow

        try:
            return collab_flow.turn_note(self.runtime.access, self.harness, ctx, job)
        except Exception as exc:  # noqa: BLE001 - the turn goes on without it
            self.runtime.log(f"collab note unavailable job=#{job.job_id}: {type(exc).__name__}")
            return ""

    def _continue_previous(self, ctx: BridgeContext, job: ReplyJob) -> dict | None:
        """A task of the topic waiting for answers when ``job`` starts without being one: it becomes continued and
        its card says its questions went unanswered. Its checkpoint, which ``job`` goes on from; None without one. A turn whose
        source may not answer a waiting question (core/turn_source.py answers_questions: a 协作 turn) leaves it waiting."""
        if not turn_source.behavior(job).answers_questions:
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
        """The images the prompt names that the Harness hands its model: the topic's own and any other the Bridge saved in
        this state directory (a file handed on by its path, core/attachments.py received_dir), in the order named,
        excluding Feishu's legacy card-fallback rocket placeholder image."""
        from covey.feishu.message_parts import is_card_fallback_image_file

        items = native_image_attachments(prompt, ctx.history_path.parent / 'incoming_media', state_dir=ctx.state_dir)
        return [item for item in items if not is_card_fallback_image_file(Path(item["path"]))]

    def _fit_images(self, ctx: BridgeContext, job: ReplyJob, caps, prompt: str, attachments: list[dict[str, str]]):
        """(prompt, attachments): the images the Harness takes whole go with the prompt. One over its limits
        (``caps.images``: one image's bytes and the request's frame) is left out rather than fail the turn (Claude
        Code ends such a turn with protocol_error): the prompt tells the model, whose message
        already names its path; the task card says so in a line of the Bridge's own; the log in one line."""
        size, frame = tuple(gates.value(caps, "images") or ()) or (0, 0)
        if not attachments or not (size or frame):
            return prompt, attachments
        kept, skipped = fit_images(attachments, limit=size, frame=frame,
                                   used=len(prompt.encode()))
        while skipped:
            note = skipped_images_note(skipped, size)
            sizes = sum(encoded_size(_file_size(item)) for item in kept)
            if not frame or not kept or len((prompt + note).encode()) + sizes <= frame:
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
                    "text": skipped_images_card_note(skipped, size, at)}, None, from_backend=False)
            except Exception as exc:  # noqa: BLE001 - the turn goes on; only the card line failed
                self.runtime.log(f"images note not shown: {type(exc).__name__}")
        return prompt + note, kept

    def _reply_ask_already_done(self, ctx: BridgeContext, job: ReplyJob, cp: dict) -> tuple[bool, dict | None]:
        """Whether ``job`` already supplemented or registered a checkpoint question in this same turn."""
        saved = find_job_record(ctx.state_dir, job.message_id)
        already = (
            bool(job.checkpoint_question_deferred)
            or same_turn_reply_ask(cp, job.message_id)
            or (isinstance(saved, dict) and (saved.get("reply_ask_supplemented") is True
                                             or saved.get("checkpoint_question_deferred") is True))
            or self.questions.has_checkpoint_questions(ctx, job.job_id, job.message_id)
        )
        return already, saved if isinstance(saved, dict) else None

    def _leave_checkpoint_question(self, ctx: BridgeContext, job: ReplyJob, result: RunResult) -> None:
        """A checkpoint that asks the user becomes a deferred question; the reply is kept either way.
        A 代答 topic (app/proxy/proxy.py) never waits for the owner: the owner asked that its replies go out
        without their confirmation, so its question is dropped and the turn ends with its reply."""
        cp = read_checkpoint(Path(job.checkpoint_path)) if job.checkpoint_path else {}
        if cp.get("requires_user") is True and proxy_topic(ctx):
            release_user_wait(Path(job.checkpoint_path), drop_questions=True)
            self.runtime.log(f"proxy job=#{job.job_id} checkpoint question dropped")
            return
        # A lead's project_ask whose project ended while the turn ran (整理专项's merge, a downgrade before its stop reached
        # the turn) is owed to nobody: the end put away what it could see, and a card made now would stand in 等你 until
        # the 对账 (app/project/project_end.py ended_lead).
        if (cp.get("requires_user") is True and cp.get("origin") == ASK_ORIGIN and self.lead_turn(ctx, job)
                and project_end.ended_lead(ctx.state_dir, job.topic_id or ctx.topic_id)):
            release_user_wait(Path(job.checkpoint_path), drop_questions=True)
            self.runtime.log(f"lead job=#{job.job_id} project_ask dropped: its project has ended")
            return
        question_allowed = result.outcome is None or (result.outcome.status == "completed" and result.outcome.resume_allowed)
        # Something to ask (core/checkpoint.py needs_owner): ``question``, or only ``questions``, which used to stand 等你
        # with no card; ``requires_user`` with neither waits for nothing.
        asks = question_allowed and not result.is_error and needs_owner(cp)
        if question_allowed and not result.is_error and cp.get("requires_user") is True and not asks:
            self.runtime.log(f"checkpoint asks nothing job=#{job.job_id}: requires_user without a question; not waiting")
        # A topic's reply that leaves a choice to the owner in its words while its checkpoint asks nothing: asked on a card
        # in those words (core/checkpoint.py ask_from_reply), else the turn ends done, nothing stands 等你 and the choice is
        # missed. Not the butler's or a lead's turn (they ask the owner their own ways), not a 代答 topic (it never waits),
        # and not while a native question of the turn is open: its card asks already, and a checkpoint made to ask here
        # would leave the turn 等你 with no card of its own. Same-turn idempotency guard prevents duplicate supplementation
        # and counts skipped duplicate attempts.
        from_reply = False
        if (question_allowed and not result.is_error and not asks and job.checkpoint_path and not self.slim(ctx, job)
                and not proxy_topic(ctx)):
            words = turn_words.left_to_owner(result.text)
            if words and not self.questions.has_open_native_questions(ctx, job.job_id):
                already, saved = self._reply_ask_already_done(ctx, job, cp)
                if already:
                    dup_count = int((saved or {}).get("reply_ask_duplicate_count") or 0) + 1
                    self.reply_ask_duplicate_count = int(getattr(self, "reply_ask_duplicate_count", 0)) + 1
                    upsert_job_record(ctx.state_dir, job.message_id, reply_ask_duplicate_count=dup_count)
                    self.runtime.log(
                        f"checkpoint question from the reply skipped duplicate job=#{job.job_id}: "
                        f"duplicate_count={dup_count}"
                    )
                else:
                    cp = ask_from_reply(Path(job.checkpoint_path), words, job_key=job.message_id)
                    asks = True
                    from_reply = True
                    self.runtime.log(f"checkpoint question from the reply job=#{job.job_id}: it leaves a choice to the owner")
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
                                  checkpoint_question_deferred=True, checkpoint_question_registration_pending=True,
                                  **({"reply_ask_supplemented": True} if from_reply else {}))
                # As the turn wrote them, made into what a card takes (core/checkpoint.py normalize_questions).
                questions = normalize_questions(cp.get("questions"), question_summary(cp))
                # A lead's project_ask (app/project/project_tools.py): the record says so (the lead stays free while it waits).
                origin = cp.get("origin") if cp.get("origin") == ASK_ORIGIN and self.lead_turn(ctx, job) else ""
                self.questions.defer_checkpoint_question(ctx, job, questions, **({"origin": origin} if origin else {}))
                upsert_job_record(ctx.state_dir, job.message_id, checkpoint_question_registration_pending=False)
                job.checkpoint_question_registration_pending = False
            except Exception as exc:
                job.checkpoint_question_error = "问题登记失败（" + type(exc).__name__ + "）"
                self.runtime.log(job.checkpoint_question_error)
                try:  # The first try: a redelivery's second one that fails too stops the wait (app/turns/redelivery.py).
                    upsert_job_record(ctx.state_dir, job.message_id, checkpoint_question_tries=1)
                except Exception as error:  # noqa: BLE001 - its redelivery then tries once more before it stops
                    self.runtime.log(f"checkpoint question tries not kept: {type(error).__name__}")
