"""BridgeApp: one Harness's components and its entry points.

The Bridge (app/unified.py) builds one BridgeApp per Harness, over the process's
Runtime and Messenger, and routes each topic's messages, clicks and jobs to the app of
the topic's Harness. A BridgeApp holds that Harness's components, each a plain class in
its own module that receives its collaborators here:

- ``cards`` (app/clicks/cards.py): every task and process card write.
- ``sessions`` (app/turns/sessions.py): the topic's native session pointer.
- ``models`` (core/model_settings.py): the model and effort a job runs with.
- ``artifacts``, ``switch`` (app/artifacts.py, app/launch/switch_handoff.py): the artifact and the 换配置/回退
  controls of a finished task card.
- ``forks`` (app/butler/forks.py): the topics the butler's topic_fork opens, and their first run.
- ``compaction`` (app/butler/compaction.py): the butler's compaction requests, taken by its next turn.
- ``rewinds`` (app/launch/rewind.py): a ↩️ 回退 the topic's next turn resumes for, and each turn's prompt.
- ``stuck_check`` (app/turns/stuck_check.py): 看看 on the task card of a turn that may be stuck.
- ``diag_summary`` (app/turns/diag_summary.py): 复制诊断 beside 看原因 on a turn that did not succeed.
- ``worker_failover`` (app/turns/worker_failover.py): 用备用模型接着做 on a limit's or a refusal's failure (备用池).
- ``questions`` (app/questions/questions.py): native and checkpoint questions, answers, held notes.
- ``steering`` (app/steer/steering.py): supplements (补充) and the end of a task's controls.
- ``controls`` (app/clicks/task_controls.py): stop, retry, redelivery and recovery cards.
- ``submission`` (app/submission.py): a topic message as a job, and its launch card.
- ``interaction`` (app/clicks/interaction.py): backend events and the clicks on live controls.
- ``runs`` (app/turns/runs.py): one job's turn on the backend.

Its own methods are the entry points (a topic message, a card click, a queued job,
startup) and ``record_job_state``, which records a job's state and updates the
controls that state shows.
"""

from __future__ import annotations

import dataclasses
import shutil
import time
from pathlib import Path
from typing import Any

from covey.app.artifacts import Artifacts
from covey.app.card_actions import ACTIONS, StaleCard, action_label, action_value, tell_stale
from covey.cards.question_cards import DELEGATE_KIND, SKIP_ALL_KIND
from covey.app.card_lanes import reporting
from covey.cards.launch_config import SUBMIT_PREFIX
from covey.cards.relay_card import STOPPED as RELAY_STOPPED
from covey.app.clicks.cards import Cards
from covey.app.butler.compaction import Compaction
from covey.core.turn_words import interrupted_notice
from covey.app.butler.forks import Forks
from covey.app.launch.switch_handoff import SwitchHandoff
from covey.app.harnesses import Harness
from covey.app.clicks.interaction import Interaction
from covey.app.butler.butler import compact_butler
from covey.app.questions.questions import Questions
from covey.app.launch.rewind import Rewinds
from covey.app.turns.runs import Runs
from covey.app.runtime import Runtime
from covey.app.turns.sessions import Sessions
from covey.app.steer.steering import Steering
from covey.app.submission import HarnessChanged, Submission
from covey.app.topics import RetiredHarness
from covey.app.clicks.task_controls import TaskControls
from covey.app.turns.stuck_check import StuckCheck
from covey.app.turns.diag_summary import DiagSummary
from covey.app.turns.worker_failover import WorkerFailover
from covey.app.turns.worker import process_bridge_reply_job
from covey.core.harness import BridgeContext, HarnessBackend, HarnessSpec, SessionStore
from covey.app import butler_reactions
from covey.app.panels import group_context
from covey.app.project import project_context, project_loop
from covey.app.nodes import devices as device_turns
from covey.app.steer import source_watch
from covey.core import device_reap, inbound_ledger, placement, storage_watch, turn_words
from covey.core.run_dir import run_dir
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.jobs import context_for_job, find_job_record, job_key, record_bridge_job_state, recover_stale_jobs
from covey.core import timing
from covey.core.metrics import mark
from covey.core.model_settings import ModelSettings
from covey.core.history_storage import append_history
from covey.core.message_ref import is_feishu_message_id
from covey.core.state import ensure_private_dir
from covey.core.topics import context_for_topic, has_topic_message, remember_topic_message
from covey.feishu.media import enrich_incoming_event
from covey.feishu.messenger import Messenger, Voice
from covey.app.launch.launch_submit import submit_launch_form



# A message routed to one Harness while the topic was switched to another, twice.
HARNESS_CHANGED_REPLY = "这条消息没有提交：本话题刚换了配置，请再发一次。"
ANSWER_KINDS = frozenset({"bridge_question", DELEGATE_KIND, SKIP_ALL_KIND})  # Clicks that save an answer before sending it.

class BridgeApp:
    """One Harness's components (see the module docstring) and the entry points that use them.
    ``topics`` is the Bridge's Topics, for the launch card; None for an app built alone."""

    def __init__(self, harness: Harness, *, runtime: Runtime, messenger: Messenger, topics=None) -> None:
        self.harness = harness
        self.runtime = runtime
        self.messenger = messenger
        self.topics = topics
        self.quick_ask = None  # 忙时快问's ``take`` (app/steer/quick_ask.py), set by the Bridge with 协作 built; None: none.
        self.models = ModelSettings(harness)
        self.sessions = Sessions(harness, runtime=runtime)

        # Late-bound: recording a job's state and submitting a job reach components built after these.
        def record_job_state(*args, **fields):
            return self.record_job_state(*args, **fields)

        def enqueue_chat_job(ctx, content, chat_id, message_id, **fields):
            return self.submission.enqueue_chat_job(ctx, content, chat_id, message_id, **fields)

        def precheck(ctx, chat_id, message_id):
            return self.submission.precheck(ctx, chat_id, message_id)

        self.cards = Cards(harness, runtime=runtime, messenger=messenger, record_job_state=record_job_state,
                           topics=topics)
        self.compaction = Compaction(harness, runtime=runtime)
        self.rewinds = Rewinds(harness, runtime=runtime)
        self.forks = Forks(harness, runtime=runtime, messenger=messenger, cards=self.cards, sessions=self.sessions)
        self.questions = Questions(harness, runtime=runtime, messenger=messenger, cards=self.cards,
                                   enqueue_chat_job=enqueue_chat_job, precheck=precheck)
        self.artifacts = Artifacts(harness, runtime=runtime, messenger=messenger, cards=self.cards,
                                   copies=self.questions)
        self.questions.artifacts = self.questions.display.artifacts = self.artifacts
        self.stuck_check = StuckCheck(harness, runtime=runtime, messenger=messenger)
        self.diag_summary = DiagSummary(harness, runtime=runtime, messenger=messenger)
        self.worker_failover = WorkerFailover(harness, runtime=runtime, messenger=messenger, topics=topics)
        self.switch = SwitchHandoff(harness, runtime=runtime, cards=self.cards, topics=topics)
        self.steering = Steering(harness, runtime=runtime, messenger=messenger, cards=self.cards,
                                 record_job_state=record_job_state, enqueue_chat_job=enqueue_chat_job,
                                 event_context=lambda ctx, event: self.submission.event_context(ctx, event),
                                 hold=lambda ctx, content, chat, mid, source, attachments="": self.workspace_command(
                                     ctx, content, chat, mid, attachments, note_only=True, source=source))
        self.controls = TaskControls(harness, runtime=runtime, messenger=messenger, cards=self.cards,
                                     questions=self.questions, artifacts=self.artifacts, models=self.models,
                                     steering=self.steering, record_job_state=record_job_state)
        self.submission = Submission(harness, runtime=runtime, messenger=messenger, cards=self.cards, models=self.models,
                                     controls=self.controls, record_job_state=record_job_state, topics=topics,
                                     steering=self.steering)
        self.interaction = Interaction(harness, runtime=runtime, messenger=messenger, cards=self.cards,
                                       questions=self.questions, steering=self.steering)
        self.runs = Runs(harness, runtime=runtime, interaction=self.interaction, forks=self.forks, switch=self.switch,
                         cards=self.cards, questions=self.questions, compaction=self.compaction, rewinds=self.rewinds,
                         record_job_state=record_job_state)

    @property
    def spec(self) -> HarnessSpec:
        return self.harness.spec

    @property
    def backend(self) -> HarnessBackend:
        return self.harness.backend

    @property
    def store(self) -> SessionStore:
        return self.harness.store

    @property
    def voice(self) -> Voice:
        return self.harness.voice

    def safe_idempotency_key(self, value: str) -> str:
        return self.voice.safe_key(value)

    def key(self, tag: str, message_id: str) -> str:
        return self.voice.key(tag, message_id)

    def reply(self, ctx: BridgeContext, chat_id: str, text: str, key: str) -> bool:
        """A text message in ctx's topic, in this Harness's voice."""
        return self.messenger.reply(ctx, chat_id, text, key, voice=self.voice)

    def record_job_state(
        self, ctx: BridgeContext, job: ReplyJob, status: str, status_message: str = "", **fields: Any
    ) -> None:
        if status == 'queued':
            mark(job, 'submitted')
            mark(job, 'queued')
        if job.progress:
            remember_topic_message(ctx.state_dir, job.topic_id, job.chat_id, job.progress.message_id)
            timing.mark("alias")
        record_bridge_job_state(
            state_dir=ctx.state_dir,
            backend=self.spec.name,
            job=job,
            status=status,
            status_message=status_message,
            workspace_name=ctx.workspace_name,
            workdir=ctx.workdir,
            history_path=ctx.history_path,
            session_path=ctx.session_path,
            sessions_dir=ctx.sessions_dir,
            **fields,
        )
        timing.mark("state_write")
        if status in {'done', 'waiting_user'} and fields.get('delivery_ok') is True:
            # The butler's context past its threshold: its next turn compacts first.
            compact_butler(self.compaction, ctx, job)
            try:
                self.artifacts.attach_artifact_controls(ctx, job)
            except Exception as exc:
                self.runtime.log(f"Artifact controls unavailable: {type(exc).__name__}")
            try:
                self.switch.attach_topic_controls(ctx, job)
            except Exception as exc:
                self.runtime.log(f"Topic controls unavailable: {type(exc).__name__}")
        if status in {'failed', 'cancelled', 'interrupted'}:
            try:
                self.switch.attach_switch_controls(ctx, job)
            except Exception as exc:
                self.runtime.log(f"Switch controls unavailable: {type(exc).__name__}")
        try:
            self.questions.update_continuation_card(ctx, job, status)
        except Exception as exc:
            self.runtime.log(f"Continuation card update failed: {type(exc).__name__}")

    def process_reply_job(self, job: ReplyJob, ctx: BridgeContext) -> None:
        try:
            process_bridge_reply_job(job, ctx, harness=self.harness, runtime=self.runtime, messenger=self.messenger,
                                     cards=self.cards, sessions=self.sessions, runs=self.runs, artifacts=self.artifacts,
                                     questions=self.questions, steering=self.steering,
                                     record_job_state=self.record_job_state)
        except Exception as exc:  # noqa: BLE001 - surface unexpected worker failures to the originating topic.
            target = context_for_job(ctx, job)
            self.runtime.log(f"job #{job.job_id} failed unexpectedly: {type(exc).__name__}")
            message = f"任务 #{job.job_id} 出错了，结果没有发出来。到它的任务卡上点“检查并继续”接着做，或点“看原因”。"
            self.record_job_state(target, job, "failed", message)
            reply_ctx = (dataclasses.replace(target, reply_to_message_id="")
                         if placement.aside(target.state_dir, job)
                         and (placement.cardless(target.state_dir, job)
                              or not is_feishu_message_id(getattr(job, "card_message_id", "")))
                         else target)
            from covey.app.channels.plain_presenter import (
                external_source_heading,
                is_external_channel,
                is_isolated_external,
                private_owner_chat,
            )
            if is_isolated_external(self.runtime, job, target):
                owner_chat = private_owner_chat(self.runtime)
                if owner_chat:
                    heading = external_source_heading(target.state_dir, job.topic_id)
                    self.messenger.reply(dataclasses.replace(target, reply_to_message_id=""), owner_chat,
                                         f"【{heading}】\n{message}",
                                         self.key("unexpected", job.message_id), voice=self.voice)
                from covey.app.turns import saved_send
                saved_send.settle_plain_reaction(self.runtime, target, job, status="failed")
            elif not is_external_channel(job, target):
                self.messenger.reply(reply_ctx, job.chat_id, message,
                                     self.key("unexpected", job.message_id), voice=self.voice)
            self.controls.settle_relay(target, find_job_record(target.state_dir, job_key(job.message_id, job.job_id)) or {},
                                       RELAY_STOPPED, message)
        finally:
            # The process panel's updater too: only a successful final card write closes it, and
            # a task runner waits for every leftover updater thread before it exits.
            for updates in (job.card_updates, job.trace_card_updates):
                if updates is not None:
                    updates.close()
            self.runtime.unregister_reply_job(job)
            # Out of the registry, a supplement is refused, not held: those still held are settled now.
            self.steering.settle_held_at_end(context_for_job(ctx, job), job)

    def handle_event(self, event: dict[str, Any], ctx: BridgeContext, *, fetch_message_details: bool = True,
                     supplement=None, hold=0, routed=False, again=False) -> None:
        """A message of a topic of this Harness: access check, attachments and forwards, history, then a job, which
        goes into the topic's running task instead when that task takes supplements (app/submission.py
        steers_on_arrival, COVEY_TOPIC_STEER; without ``supplement`` only, the butler's being its own).
        In a group each prompt starts with who sent it (app/access.py). ``fetch_message_details``
        False skips looking up quoted messages (tests). ``supplement(ctx, prompt, message_id, content=, sender=)``:
        True when it took the message into a running task instead (the butler's, app/butler/butler.py); it
        writes the history line then. ``content`` and ``sender`` are what a new task of the message would be queued
        with, should the turn never take it (app/steer/steering.py requeue_lost). ``supplement`` may instead answer the context of another topic: the message is queued there (多路并行). ``hold``: seconds the new task waits before it starts (the butler's, for the
        owner's words after a forward). ``routed``: ``ctx`` is the message's topic already, not looked up again from the
        event (the butler's, for a message whose reply chain starts in a frozen front-desk topic, app/butler/butler.py).
        A question that only asks how the topic stands may be answered by a read-only look instead (忙时快问,
        app/steer/quick_ask.py ``take``). ``again``: the owner's message handed on from its look (its card's 交给它补充, or a
        look that did not answer): it met the answers and the look when it arrived, so it goes on as a 补充 or a turn."""
        sender = str(event.get("sender_id") or "")
        chat_id = str(event.get("chat_id") or "")
        message_id = str(event.get("message_id") or event.get("id") or "")
        if not sender or not chat_id or not message_id or not str(event.get("content") or "").strip():
            return
        access = self.runtime.access
        if not access.allows(sender, chat_id):
            return
        group = event.get("chat_type") == "group"
        received_at = time.time()
        if group:
            # A member's name, from the group's record or, the first time he speaks, Feishu's member list: outside every lock.
            access.learn_name(ctx.profile, event)
            timing.mark("names")
        enriched = enrich_incoming_event(event, ctx.history_path.parent / "incoming_media",
                                         profile=ctx.profile, fetch_message_details=fetch_message_details,
                                         **({"owner_id": self.runtime.owner_open_id or "",
                                             "hidden_mentions": access.own_ids(),
                                             "names": access.names_of(chat_id)} if group else {}))
        timing.mark("enrich")
        if not enriched.text:
            if access.is_owner(sender):
                # Nothing the model can read (a type of message not supported): said, as the owner has no other sign of it.
                inbound_ledger.note(ctx.state_dir, message_id, "ignored", reason="no_text", event=event)
                self.reply(dataclasses.replace(ctx, reply_to_message_id=message_id), chat_id,
                           "这条消息里没有我读得出的内容（可能是不支持的消息类型），没有处理。", self.key("no-text", message_id))
            return
        ctx = ctx if routed else self.submission.event_context(ctx, enriched.event)
        timing.mark("context")
        content = enriched.display_text or enriched.text
        attachments = getattr(enriched, "attachments", "")
        # A topic's message sent where its thread is not (引用直达 at the top level): its reactions say how it stands.
        top = butler_reactions.top_message(ctx, event) if supplement is None else ""
        self.runtime.log(f"received message id={message_id}" + (" top" if top else ""))
        # What it quotes: a top-level topic's question is answered only by a message quoting its card (WAVE12 C2).
        quoted = str(event.get("parent_id") or event.get("reply_to") or "")
        if not again and self.workspace_command(ctx, content, chat_id, message_id, attachments, **({"top": top} if top else {}),
                                                by=sender, **({"quoted": quoted} if quoted else {})):
            timing.outcome("answer")  # An answer, a held note or why neither (app/clicks/interaction.py).
            return
        if not group:
            from covey.app import council_cards
            if council_cards.maybe_handle_topic_message(self, ctx, chat_id, message_id, sender, enriched.text):
                timing.outcome("answer")
                return
        timing.mark("command")
        # 忙时快问 (app/steer/quick_ask.py): the owner's own words (``content``: no topic root, no quote, no attachment) only
        # asking how the running topic stands are answered by a read-only look in its thread; nothing of the topic is touched.
        if (not again and supplement is None and not top and not group and not attachments and self.quick_ask is not None
                and self.quick_ask(self, ctx, enriched.event, content)):
            timing.outcome("quick_ask")
            return
        prompt = (access.sender_label(event) + "\n\n" + enriched.text) if group else enriched.text
        if supplement is not None:  # The butler's (app/butler/butler.py): a task of its family running may take the words.
            taken = supplement(ctx, prompt, message_id, content=content, sender=sender)
            if isinstance(taken, type(ctx)):
                if taken.history_path.parent != ctx.history_path.parent:
                    prompt, content = self._relocate_incoming_media(
                        ctx.history_path.parent / "incoming_media",
                        taken.history_path.parent / "incoming_media",
                        prompt,
                        content,
                    )
                ctx = taken  # A supplement the task refused: a track of its own, queued in its topic (app/butler/butler_tracks.py).
            elif taken:
                timing.outcome("supplement")
                source_watch.note(self, ctx, event, message_id, chat_id, sender, enriched.text, steered=True)
                return
        # A turn of its own: one the topic's model settings refuse is said so (in its thread, or naming the topic at the top
        # level) before it is written into the history or anything is done for it; its ledger entry keeps why, for the web
        # page's words to the butler (app/unified.py web_message).
        refused = self.submission.precheck(ctx, chat_id, message_id, **({"top": top} if top else {}))
        if refused:
            timing.outcome("refused")
            inbound_ledger.note(ctx.state_dir, message_id, "not_queued", topic_id=ctx.topic_id, event=event, why=refused)
            return
        project_loop.heard(ctx.state_dir, ctx.topic_id, content)  # The owner's word in a project's thread: a receipt.
        project_context.owner_files(ctx.state_dir, ctx.topic_id, chat_id, enriched.text, ctx.history_path.parent / "incoming_media",
                                    self.runtime.log)  # A file to a project's lead: into its library (COVEY_PROJECT_MEMORY=1).
        # The chat before a group message that starts a topic goes to the model only (not into the history line, nor the
        # words the memory reads as the owner's); read here, outside every lock (app/panels/group_context.py).
        sent = prompt + group_context.block(enriched.event, ctx, access, self.runtime.log) \
            if group and supplement is None and fetch_message_details else prompt
        append_history(ctx.history_path, "user", prompt, {**enriched.event, "display_content": content})
        timing.mark("history")
        # A topic's message while its task runs goes into that task (app/submission.py steers_on_arrival).
        apply_hold = hold if (hold and not self.runtime.jobs.topic_jobs(ctx.topic_id, chat_id)) else 0
        submit = dict(prompt_content=sent, received_at=received_at, sender_id=sender, steer=supplement is None,
                      **({"hold": apply_hold} if apply_hold else {}), **({"top": top} if top else {}))
        try:
            try:
                job = self.submission.enqueue_chat_job(ctx, content, chat_id, message_id, **submit)
            except HarnessChanged:
                raise
            except Exception as exc:
                # Never queued and nothing said yet: the owner is told, and the error goes on as before.
                inbound_ledger.note(ctx.state_dir, message_id, "error", reason=type(exc).__name__)
                self.say_not_queued(ctx, access, sender, chat_id, message_id)
                raise
            self.note_inbound(ctx, message_id, job, event)
            # Gone into the task before it, it is watched as a supplement of that task (a recall or an edit follows).
            source_watch.note(self, ctx, event, message_id, chat_id, sender, enriched.text,
                              steered=getattr(job, "cancelled_before_start", False) is True)
        except HarnessChanged:
            # 换配置 committed while this message was read: it goes to the topic's Harness now, once (its
            # history line is the topic's, already written).
            self.resubmit(enriched.event, content, chat_id, message_id, submit)

    def _relocate_incoming_media(self, old_dir: Path, new_dir: Path, prompt: str, content: str) -> tuple[str, str]:
        """When a supplement falls back to another track's topic directory, copy referenced incoming_media files
        into the target track's incoming_media and rewrite their paths so image/handoff path checks keep them."""
        if old_dir == new_dir or not old_dir.is_dir():
            return prompt, content
        candidates = {str(old_dir)}
        try:
            candidates.add(str(old_dir.resolve()))
        except OSError:
            pass
        if not any(prefix in prompt or prefix in content for prefix in candidates):
            return prompt, content
        try:
            ensure_private_dir(new_dir)
            for item in sorted(old_dir.iterdir()):
                if not item.is_file():
                    continue
                old_paths = [str(item)]
                try:
                    resolved = str(item.resolve())
                    if resolved not in old_paths:
                        old_paths.append(resolved)
                except OSError:
                    pass
                if not any(p in prompt or p in content for p in old_paths):
                    continue
                dest = new_dir / item.name
                if not dest.exists():
                    shutil.copy2(item, dest)
                dest_str = str(dest)
                for old_p in old_paths:
                    prompt = prompt.replace(old_p, dest_str)
                    content = content.replace(old_p, dest_str)
        except OSError as exc:
            self.runtime.log(f"track media relocate failed: {type(exc).__name__}")
        return prompt, content

    def say_not_queued(self, ctx, access, sender, chat_id, message_id):
        if not access.is_owner(sender):
            return
        try:
            self.reply(ctx, chat_id, "这条消息没能排上队（出错了），没有变成任何一轮，请稍后再发一次。",
                       self.key("not-queued", message_id))
        except Exception:  # noqa: BLE001 - the original error is the one that matters
            pass

    def note_inbound(self, ctx, message_id, job, event):
        """The owner's message queued as ``job`` (or not queued: None, its reason already said) in the message ledger."""
        if job is None:
            inbound_ledger.note(ctx.state_dir, message_id, "not_queued", topic_id=ctx.topic_id, event=event)
        else:
            inbound_ledger.note(ctx.state_dir, message_id, "job", topic_id=ctx.topic_id, job_id=job.job_id, event=event)

    def resubmit(self, event, content, chat_id, message_id, submit):
        app = None
        if self.topics is not None:
            try:
                app, target = self.topics.route(self.harness.context, event)
                app.submission.enqueue_chat_job(target, content, chat_id, message_id, **submit)
                self.runtime.log(f"message rerouted to harness={app.spec.name} message={message_id[-10:]}")
                return
            except (HarnessChanged, RetiredHarness):
                pass
        ctx = self.submission.event_context(self.harness.context, event)
        self.reply(ctx, chat_id, HARNESS_CHANGED_REPLY, self.key("harness-changed", message_id))

    def handle_card_action_event(self, event: dict[str, Any], ctx: BridgeContext, item: dict | None = None) -> None:
        """``item``: the card's message as Feishu returned it, when app/unified.py had to ask; every click comes
        through there, a task runner's inbox click too. Asked here only when it is not given and the topic
        aliases do not know the card, which after unified's own check is next to never."""
        if not self.runtime.access.allows(str(event.get("operator_id") or ""), str(event.get("chat_id") or "")):
            return
        from covey.feishu.message_read import apply_message_metadata, message_item, fetch_message_detail

        message_id = str(event.get("message_id") or "")
        chat_id = str(event.get("chat_id") or "")
        raw = action_value(event)
        label = action_label(raw.get("kind"))
        if raw.get("view") == "artifacts":
            label = "查看产物"
        elif raw.get("kind") == "bridge_question" and raw.get("mode") in {"feedback", "feedback_submit"}:
            label = "反馈问题"
        elif raw.get("view") in {"history","question"}:
            label = "查看历史问题"
        elif str(event.get("action_name") or "").startswith(SUBMIT_PREFIX):
            label = "开始任务"  # Its task cards follow the click: a failure there is reported as this.
        try:
            if message_id and has_topic_message(ctx.state_dir, chat_id, message_id):
                ctx = context_for_topic(ctx, event, self.store.sessions_dir)
            elif message_id:
                if item is None:
                    detail = fetch_message_detail(message_id, ctx.profile)
                    item = message_item(detail, message_id) if detail else None
                if item and (item.get("root_id") or item.get("thread_id")):
                    metadata = dict(event)
                    apply_message_metadata(metadata, item)
                    ctx = context_for_topic(ctx, metadata, self.store.sessions_dir)
            ctx = self.models.configured_context(ctx)
            # What the handler leaves for after the click is acknowledged reports here as well.
            with reporting(lambda exc, ctx=ctx: self.card_action_failed(ctx, event, raw, label, exc)):
                handler = self.card_handler(raw.get("kind"))
                # A launch form's 开始任务 has no kind: its button's name carries the form.
                if not (handler and handler(ctx, event)) and not submit_launch_form(self, ctx, event):
                    self.unclaimed_card_action(event, ctx)
        except Exception as exc:  # noqa: BLE001 - report callback failures without stopping the consumer
            self.card_action_failed(ctx, event, raw, label, exc)

    def card_handler(self, kind):
        """The component method ACTIONS names for a click's ``kind`` (app/card_actions.py), or None."""
        action = ACTIONS.get(kind)
        if action is None or not action.handler:
            return None
        component, method = action.handler.split(".")
        return getattr(getattr(self, component), method)

    def card_action_failed(self, ctx, event, raw, label, exc):
        chat_id, source = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id") or "")
        if isinstance(exc, StaleCard):  # The record is not of the current shape: 已失效 alone (app/card_actions.py).
            tell_stale(self.messenger, ctx.profile, event, self.voice)
            return
        reply_ctx = ctx
        if getattr(ctx, "reply_to_message_id", "") and not is_feishu_message_id(ctx.reply_to_message_id):
            card_mid = str(event.get("message_id") or "")
            reply_ctx = dataclasses.replace(ctx, reply_to_message_id=card_mid if is_feishu_message_id(card_mid) else "")
        if isinstance(exc, ValueError):
            self.messenger.reply(reply_ctx, chat_id, f"{label}没办成：{exc}", self.key("action-invalid", source), voice=self.voice)
            return
        storage_watch.note_failure(exc, "card action " + str(raw.get("kind") or ""))
        self.runtime.log(f"card action failed: {exc}")
        self.messenger.reply(reply_ctx, chat_id, f"{label}还没办成，稍后再点一次。" + ("回答已经保存了，先点“查提交状态”，免得重复发送。" if raw.get("kind") in ANSWER_KINDS else "已经做完的结果还在。"),
                             self.key("action-failure", source), voice=self.voice)

    def notify_stale_jobs(self, ctx: BridgeContext) -> None:
        keep = self.runtime.adopted_keys
        for stale in recover_stale_jobs(ctx.state_dir, self.spec.name, keep):
            # A turn on a device the Bridge's restart left: its Agent may still run there. Registered only; the next turn of the
            # topic (or the devices thread) reaps it first (core/device_reap.py).
            if stale.get("device"):
                device_turns.register_left(self.runtime.log, ctx.state_dir, stale, run_dir(ctx.state_dir, str(stale.get("key"))),
                                           device_reap.RESTART)
            chat_id = str(stale.get("chat_id") or "")
            if not chat_id or not stale.get("topic_id") or stale.get("kind") != "chat":
                continue
            # The restart that left it unfinished is not the user's doing: 检查并继续 once by itself, a minute
            # from now, unless they stop it on this card first.
            self.controls.report_unfinished(ctx, stale,
                                            turn_words.device_interrupted(stale) or interrupted_notice(stale.get('job_id')),
                                            self.key("stale", str(stale.get("key"))), keep_question_forms=True)
            # One that goes on by itself (the restart's automatic 检查并继续) or keeps its question form says nothing more;
            # else a turn the butler handed on says 停住了 at the top level (app/butler/butler_relay.py settle_missing).
            self.controls.relay_unfinished(ctx, str(stale.get("key")))

    def unclaimed_card_action(self, event: dict[str, Any], ctx: BridgeContext) -> None:
        """A click no topic handler took: a retired card."""
        if not self.runtime.access.allows(str(event.get("operator_id") or ""), str(event.get("chat_id") or "")):
            return
        chat_id = str(event.get("chat_id") or "")
        event_id = str(event.get("event_id") or event.get("message_id") or "")
        if chat_id and getattr(ctx, "topic_id", ""):
            self.reply(ctx, chat_id, "旧卡片功能已移除，请在话题里直接描述需求。", self.key("retired-card", event_id))

    def workspace_command(self, ctx, content, chat_id, message_id, attachments="", *, top="", by=None, note_only=False,
                          source=None, quoted=""):
        """Whether the message was an answer or a held note (app/clicks/interaction.py interactive_command), or why neither;
        False: a turn of its own. ``by``: who sent it (an open_id), for the answer it may be (app/questions/questions.py owner_submitted).
        ``source``: the 轮次来源 of words an agent sent (the butler's, a lead's, app/butler/butler_topics.py topic_send), never an
        answer; ``note_only`` the same for a caller of before it. ``quoted``: the message it quotes."""
        return self.interaction.interactive_command(ctx, content, chat_id, message_id, attachments,
                                                    **({"top": top} if top else {}), by=by, note_only=note_only,
                                                    source=source, quoted=quoted)
