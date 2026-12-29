"""Task-card stop and retry controls, and showing a task's recovery card (app/recovery_cards.py draws it); redelivering
a saved result or question is app/redelivery.py Redelivery, a part of TaskControls."""

from __future__ import annotations

import logging
import dataclasses
import functools
import signal
import threading
import time
from pathlib import Path

from covey.core import placement, projects, recovery, timing, turn_source
from covey.core.butler import is_lead, traits, worded
from covey.core.checkpoint import read_checkpoint
from covey.core.harness import BridgeContext
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.jobs import (RECALLED, STOP_SOURCES, carry_device, context_for_job, find_job_record,
                             parse_job_stop_action_value, transition_job_record, upsert_job_record)
from covey.core.model_settings import recorded_work_mode, strict_recorded_model_settings
from covey.core.process import signal_group
from covey.core.state import utc_now_iso
from covey.core.history_storage import recent_history
from covey.core.topics import RETIRED_TEXT as TOPIC_RETIRED, remember_topic_message, retired_topic
from covey.core.turn_words import retry_hint
from covey.app.answers import ASK_PREFIX
from covey.app.card_actions import RETIRED_TEXT, action_value
from covey.app.card_lanes import after_ack
from covey.cards.review import recent_user_questions
from covey.core.saved_results import has_saved_reply, load_authorized_reply
from covey.core.locks import LOCK, topic_lock
from covey.core.store import directory_store
from covey.app import auto_retry, butler_reactions, relay_stops, subagent_recovery
from covey.app.recovery_cards import paint_answered, recovery_card
from covey.app.task_card import card_failure_notice
from covey.app.redelivery import Redelivery


RETRY_REFUSALS = {
    recovery.GUARDED: "本轮因官方拒绝或降级已停止。停止通知由后台重投，不会重新执行任务。请检查任务内容后提出调整后的要求。",
    recovery.POLICY_STOPPED: "本轮因官方拒绝或降级已停止，不会重跑原请求。请检查任务内容，在本话题提出调整后的要求。",
    recovery.NATIVE_LOST: "原生问题已失去原执行上下文；不会重新投递问题、发送答案或新建续答任务。",
    recovery.ANSWERED_ONCE: "该回答已提交过，不会重复执行；请检查已有任务状态。",
    recovery.WAIT_CANCELLED: "本轮等待已取消；如需继续，请在本话题发送新的要求。原始回复仍保存在本地记录中。",
}


# A record whose card a quiet butler turn's recovery card is, sent at the top level (TaskControls.show_recovery_card).
TOP_CARD = "card_top_level"
# Seconds after a 停止 before the backend's process group gets SIGTERM from the stop itself. The turn's own thread stops
# it within a second or two (it checks the stop between rows); this is for when that thread is held, as on a stalled
# disk (held on a job record's lock for minutes, Claude ran on).
HARD_STOP_AFTER = 2.5
HARD_KILL_AFTER = 3.0  # Seconds after SIGTERM before escalating to SIGKILL on a stubborn backend process group.


RECALLED_QUEUED = "原消息已撤回，未执行"  # The record of a queued task whose message the owner recalled.
NOT_QUEUED = "没排上队，没有执行"  # The record of a task whose enqueue raised once it was recorded queued (not_queued).


def hard_stop_later(job, log, after=None, kill_after=None, wait_for_process: bool = False):
    """Arm the stop that does not wait for the turn's thread: ``after`` seconds on, the backend process this process
    started for ``job`` (``backend_process``) gets SIGTERM on its process group if it is still running, followed by
    SIGKILL ``kill_after`` seconds later if it ignores SIGTERM. The thread, once free, finds the stop asked
    (cancel_event) and ends the turn as stopped. None when this process runs no backend for it (a task runner's job
    seen from the Bridge: the click went on to the runner), unless ``wait_for_process`` is True (an emergency stop
    while the runner may still be spawning its backend on a slow disk; ``backend_process`` is fetched dynamically when
    the timer expires)."""
    if getattr(job, "backend_process", None) is None and not wait_for_process:
        return None
    after = HARD_STOP_AFTER if after is None else after
    kill_wait = HARD_KILL_AFTER if kill_after is None else kill_after

    def stop():
        try:
            if getattr(job, "answer_finalized", False):
                return
            process = getattr(job, "backend_process", None)
            if process is None:
                return
            if process.poll() is None:
                log(f"job stop: backend still running {after:g}s after 停止, SIGTERM job=#{job.job_id}")
                signal_group(process, signal.SIGTERM)
                if kill_wait > 0:
                    deadline = time.monotonic() + kill_wait
                    while process.poll() is None and time.monotonic() < deadline:
                        time.sleep(min(0.05, max(0.0, deadline - time.monotonic())))
                    if process.poll() is None:
                        log(f"job stop: backend ignored SIGTERM {kill_wait:g}s after 停止, SIGKILL job=#{job.job_id}")
                        signal_group(process, signal.SIGKILL)
        except Exception as exc:  # noqa: BLE001 - the turn's own thread still stops it
            log(f"job stop: SIGTERM failed job=#{job.job_id}: {type(exc).__name__}")

    timer = threading.Timer(after, stop)
    timer.daemon = True
    timer.name = "hard-stop"
    timer.start()
    return timer


@dataclasses.dataclass
class _Marked:
    """A record as app/butler_reactions.py takes a job."""
    record: dict

    @property
    def job_id(self):
        return self.record.get("job_id")

    @property
    def message_id(self):
        return self.record.get("message_id")

    @property
    def reaction_message(self):
        return self.record.get("reaction_message")

    @property
    def top_message(self):
        return self.record.get("top_message")


class TaskControls(Redelivery):
    """One Harness's task controls: the stop and retry buttons of a task card, retrying a
    failed task or redelivering its saved result or question, the recovery card of an
    interrupted task, and the acknowledgement of an answered task's card.

    - ``harness``: whose jobs (records name it) and the voice of the notices.
    - ``runtime``: the live and queued jobs and the scheduler's queue, and the log.
    - ``messenger``: notices and redelivered results.
    - ``cards``: task and record cards.
    - ``questions``: questions a redelivered result still owes, and live ones to show again.
    - ``artifacts``: a long result sent as a file.
    - ``models``: the effort preset a retried job runs with.
    - ``steering``: a stopped task's 补充 forms close with its controls.
    - ``record_job_state``: the Harness's job-state recorder (late-bound: it sits above).
    """

    def __init__(self, harness, *, runtime, messenger, cards, questions, artifacts, models, steering,
                 record_job_state) -> None:
        self.harness = harness
        self.runtime = runtime
        self.messenger = messenger
        self.voice = harness.voice
        self.cards = cards
        self.questions = questions
        self.artifacts = artifacts
        self.models = models
        self.steering = steering
        self.record_job_state = record_job_state

    def not_queued(self, ctx, job, exc) -> None:
        """``job``'s record was written queued, then ``enqueue_reply_job`` raised ``exc`` (a submission's, a retry's):
        no queue holds it and nothing will run it. Its record ends failed with what happened (a queued record no queue
        holds would wait for ever, and every restart's check with it: core/run_dir.py restart_blockers), and its card,
        else a line in its topic, says it did not run, with 检查并继续, as a runner that could not start
        (app/detached.py not_started). Never raises: the caller raises ``exc``."""
        reason = type(exc).__name__
        self.runtime.log(f"job #{job.job_id} not queued: {reason}: {str(exc)[:200]}")
        try:
            self.record_job_state(ctx, job, "failed", f"{NOT_QUEUED}：{reason}", execution_status="failed")
            record = find_job_record(ctx.state_dir, job.message_id)
            if record and record.get("status") == "failed":
                self.report_unfinished(ctx, record, f"任务 #{job.job_id} 没排上队（{reason}），没有执行。"
                                                    f"在原话题{retry_hint()} 检查后继续。",
                                       self.voice.key("not-queued", job.message_id), keep_question_forms=False,
                                       restart=False)
        except Exception as error:  # noqa: BLE001 - the enqueue's own error is what its caller hears
            self.runtime.log(f"job #{job.job_id} not queued, not settled: {type(error).__name__}")

    def asked_card(self, ctx, record, card):
        """``card`` with the 你问 block of ``record`` on top when its card is one of a quiet butler turn's at the
        top level (``TOP_CARD``, ``show_recovery_card``): it quotes nothing, the block says what it answers."""
        if not record.get(TOP_CARD):
            return card
        from covey.app.answer_cards import asked
        try:
            block = asked(ctx.state_dir, record, profile=ctx.profile, log=self.runtime.log, doing="stopped")
        except Exception as exc:  # noqa: BLE001 - the card without it
            self.runtime.log(f"recovery card 你问 unavailable: {type(exc).__name__}")
            block = None
        if block:
            card["body"]["elements"].insert(0, block)
        return card

    def repaint_recovery_card(self, ctx, record):
        """Redraw a recorded task's card as its recovery card, in place; whether CardKit took it."""
        return self.cards.replace_record_card(ctx, record, self.asked_card(ctx, record, recovery_card(
            record, state_dir=ctx.state_dir)))

    def show_recovery_card(self, ctx, record):
        """``record``'s card redrawn as its recovery card, else a new one. A quiet butler turn with no card yet
        (core/placement.py Row.quiet: 提问不开串) gets it at the top level, quoting nothing, with its
        你问 block (``TOP_CARD``), and the OnIt on the owner's message comes off (a resume puts it back,
        ``requeue``). None for a 协作 ask's turn (core/turn_source.py own_delivery): nothing of it is in the chat; its
        collaboration record settles it (app/collab_flow.py)."""
        if not turn_source.behavior(record).own_delivery:
            self.runtime.log(f"no recovery card for the 协作 ask job=#{record.get('job_id')}")
            return True
        self.top_stopped(ctx, record)  # A message quoted from outside the topic's thread: its OnIt never stays.
        card = self.asked_card(ctx, record, recovery_card(record, state_dir=ctx.state_dir))
        if self.cards.replace_record_card(ctx, record, card):
            return True
        top = not record.get("card_message_id") and placement.quiet(ctx.state_dir, record)
        if top:
            record = {**record, TOP_CARD: True}
            card = self.asked_card(ctx, record, recovery_card(record, state_dir=ctx.state_dir))
        card_id, outgoing = self.messenger.create_and_send_card(
            ctx.profile,
            record["chat_id"],
            card,
            self.voice.key("recover-card", record["key"]),
            reply_to_message_id="" if top else record.get("reply_to_message_id") or "",
            **({"in_thread": False} if top else {}),
            voice=self.voice,
        )
        if outgoing:
            remember_topic_message(ctx.state_dir, record["topic_id"], record["chat_id"], outgoing)
            upsert_job_record(ctx.state_dir, record["key"], card_id=card_id, card_message_id=outgoing,
                              **({TOP_CARD: True} if top else {}))
        if top and placement.marked(ctx.state_dir, record):
            butler_reactions.finish(self.messenger, ctx.profile, _Marked(record), "", self.runtime.log)
        return bool(outgoing)

    def top_stopped(self, ctx, record):
        """The message a recorded turn of a ``top_message`` reacts on (app/butler_reactions.py), once that turn will not
        end by itself (interrupted, or failed before its worker ran it, ``show_recovery_card``): 排队中 and OnIt come off,
        CrossMark goes on for a failure; a retry or resume puts OnIt back (``requeue``). Never raises."""
        message = butler_reactions.top_of(record)
        if not message:
            return
        what = f"stopped job=#{record.get('job_id')}"
        butler_reactions.clear(self.messenger, ctx.profile, message, (butler_reactions.QUEUED, butler_reactions.ON_IT),
                               what, self.runtime.log)
        if record.get("status") == "failed":
            butler_reactions.put(self.messenger, ctx.profile, message, butler_reactions.FAILED, what, self.runtime.log)

    def report_unfinished(self, ctx, record, notice, key, *, keep_question_forms, restart=True):
        """Tell the user ``record``'s job ended unfinished: its card offers 检查并继续, or ``notice`` goes to its
        topic under ``key`` when no card could be written. ``restart``: it continues once by itself
        (auto_retry.schedule_restart), unless it has native questions. ``keep_question_forms``: a job with
        native questions gets nothing at all, so its durable question form stays usable after reconnect. The
        Bridge's start asks that; a runner's end still shows the recovery card (both ways are kept)."""
        if not turn_source.behavior(record).own_delivery:
            return  # A 协作 ask's turn: its collaboration record settles it (app/collab_flow.py), nothing is said here.
        questions = (keep_question_forms or restart) and self.questions.has_native_questions(ctx, record["job_id"])
        if questions and keep_question_forms:
            self.top_stopped(ctx, record)  # No card, its question form waits: the message's OnIt comes off all the same.
            return
        if restart and not questions:
            record = auto_retry.schedule_restart(ctx, record)
        if not self.show_recovery_card(ctx, record):
            self.messenger.send_message(ctx.profile, str(record.get("chat_id") or ""), notice, key,
                                        reply_to_message_id=str(record.get("reply_to_message_id") or ""), voice=self.voice)

    def task_action(self, ctx, event):
        """检查并继续 and 停止自动重试 on a task's card; 检查并继续 on a stopped relay at the top level (app/relay_stops.py RELAY) is
        the same retry, its relay's card then redrawn in place instead of a reply in the topic's thread."""
        raw = action_value(event)
        if not ctx.topic_id or raw.get("topic_id") != ctx.topic_id:
            return True
        chat_id = str(event.get("chat_id") or "")
        event_id = str(event.get("event_id") or event.get("message_id") or "")
        retry_mid = (f"feishu-recover-{event_id}"
                     if event_id and not event_id.startswith(("feishu-recover-", "om_")) else event_id)
        try:
            job_id = int(raw.get("job_id") or 0)
        except (ValueError, TypeError):
            return True

        def reply(text):
            self.messenger.reply(ctx, chat_id, text, self.voice.key("retry-action", event_id), voice=self.voice)
        if raw["kind"] == auto_retry.CANCEL_KIND:
            text = self.stop_auto_retry(ctx, chat_id, job_id)
            after_ack(lambda: reply(text))
        elif raw.get(relay_stops.RELAY):
            # Its card says what came of it from the records (the retry's task number, or why none): no task number here.
            after_ack(lambda: relay_stops.clicked(self, ctx, event, raw, lambda: (
                self.retry_topic(ctx, chat_id, retry_mid, job_id=job_id), None)))
        else:
            # The new task's card, the old card's update and the reply took 3.5 s in the click, over
            # Feishu's 3 s: all after the acknowledgement. A repeated click's follow-up
            # comes after this one and finds the task queued.
            after_ack(lambda: reply(self.retry_topic(ctx, chat_id, retry_mid, job_id=job_id)))
        return True

    def retired_action(self, ctx, event):
        """A button taken off the cards (app/card_actions.py RETIRED_TEXT) on a card sent before: says what
        replaces it, and does nothing else. Any click or message in a frozen front-desk topic (ctx's topic, core/topics.py
        retired_topic; app/topics.py refuse_retired) gets core/topics.py RETIRED_TEXT instead, as a message of its own
        at the chat's top level, quoting nothing (the topic has no thread to answer in)."""
        chat_id, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id") or "")
        if retired_topic(ctx.state_dir, getattr(ctx, "topic_id", "")):
            if chat_id:
                self.messenger.send_message(ctx.profile, chat_id, TOPIC_RETIRED,
                                            self.voice.key("retired-topic", event_id), voice=self.voice)
            return True
        text = RETIRED_TEXT.get(action_value(event).get("kind"))
        if text and chat_id:
            self.messenger.reply(ctx, chat_id, text, self.voice.key("retired-button", event_id), voice=self.voice)
        return True

    def stop_auto_retry(self, ctx, chat_id, job_id):
        """停止自动重试 on a failed task card: cancel its pending automatic retry."""
        record = next((r for r in self.harness.topic_records(ctx, chat_id) if r.get("job_id") == job_id), None)
        if record is not None and auto_retry.cancel(self, ctx, record, "stopped"):
            return f"已停止任务 #{job_id} 的自动重试。需要时点任务卡上的“检查并继续”。"
        if (record or {}).get("auto_retry_state") in {"submitting", "queued"}:
            return "自动重试已经开始；要停止它，在新的任务卡上点“停止”。"
        return f"任务 #{job_id} 没有待执行的自动重试。"

    def prepare_waiting_answer(self, ctx, job):
        """Prepare ``job`` with any SET_ASIDE question text and the waiting task's checkpoint without mutating old
        records yet. Returns a handle for ``confirm_waiting_answer`` once ``job`` is durably queued."""
        set_aside = self.questions.prepare_set_aside(ctx, job)
        mid = str(job.message_id or "")
        previous = None
        if not (mid.startswith(ASK_PREFIX) or projects.is_wake(mid) or not turn_source.behavior(job).answers_questions):
            candidate = next(iter(self.harness.topic_records(ctx, job.chat_id, status="waiting_user")), None)
            timing.mark("ack_query")
            if candidate:
                topic = str(getattr(job, "topic_id", "") or getattr(ctx, "topic_id", "") or "")
                if not ((traits(topic, job.chat_id).top_level or is_lead(topic, job.chat_id))
                        and not mid.startswith("answer-") and self._still_asked(ctx, candidate)):
                    previous = candidate
                    if job.recovery_context is None and previous.get("checkpoint_path"):
                        job.recovery_context = read_checkpoint(Path(previous["checkpoint_path"]))
        meta = {}
        if set_aside:
            meta["set_aside_tokens"] = list(set_aside["tokens"])
        if previous:
            meta["previous_key"] = previous["key"]
        return {"set_aside": set_aside, "previous": previous, "record_meta": meta}

    def confirm_waiting_answer(self, ctx, job, prepared):
        """Commit the prepared SET_ASIDE questions and waiting task once ``job`` has a durable queue entry.
        Returns what repaints the answered task's card (None: nothing to paint)."""
        if not prepared:
            return None
        self.questions.confirm_set_aside(ctx, job, prepared.get("set_aside"))
        previous = prepared.get("previous")
        if not previous:
            return None
        updated = transition_job_record(
            ctx.state_dir,
            previous["key"],
            {"waiting_user"},
            status="continued",
            status_message="已收到回答，后续任务继续处理",
            resumed_by=job.message_id,
        )
        timing.mark("ack_upsert")
        if updated is None or not previous.get("card_id"):
            return None
        return functools.partial(self.paint_answered, ctx, job.chat_id, job.job_id, previous)

    def acknowledge_waiting_answer(self, ctx, job):
        """``job`` continues the topic's task that waits for an answer: that task's record says so now,
        and ``job`` takes its checkpoint. Returns what repaints that task's card (None: nothing to
        paint), for the caller to run once ``job`` is queued: before it, its two writes held the
        continuation 1.2 s (S37). Not a 先问一句's turn (ASK_PREFIX, app/questions.py queue_ask): the question it
        asks about still waits for its answer, so that task waits on, and the turn has the checkpoint it was given.
        Every turn first takes the questions the owner set aside there (不处理: Questions.take_set_aside)."""
        prepared = self.prepare_waiting_answer(ctx, job)
        return self.confirm_waiting_answer(ctx, job, prepared)

    @staticmethod
    def _still_asked(ctx, previous) -> bool:
        """Whether a question of the task ``previous`` (its record) still waits for its answer (pending)."""
        return any(row.get("job_key") == previous.get("key") for _, row in directory_store(ctx.state_dir / "questions").query(
            topic_id=previous.get("topic_id"), chat_id=previous.get("chat_id"), status="pending"))

    def paint_answered(self, ctx, chat, job_id, previous):
        paint_answered(self.cards, self.runtime.log, ctx, chat, job_id, previous)

    def stop_action(self, ctx, event):
        """停止 on a running task's card; False when its value names no job (a retired card's click)."""
        action = parse_job_stop_action_value(event.get("action_value"))
        chat_id = str(event.get("chat_id") or "")
        if not (action and chat_id):
            return False
        self.cancel_reply_job_from_card(ctx, action, chat_id, str(event.get("event_id") or event.get("message_id") or ""),
                                        others=int(action.get("others") or 0))
        return True

    def dispatch_stop(self, ctx, event):
        """⏹ 停止 on a 派发卡 (cards/dispatch_card.py): stops the job the card named, as that job's own card does
        (``cancel_reply_job_from_card``); the card's topic and the click's must be the same."""
        raw = action_value(event)
        if raw.get("topic_id") != ctx.topic_id:
            raise ValueError("操作不属于当前话题")
        job_id = str(raw.get("job_id") or "").strip()
        if not job_id.isdigit() or int(job_id) <= 0:
            raise ValueError("这件事还没有可停止的任务")
        chat_id = str(event.get("chat_id") or "")
        others = str(raw.get("others") or "")  # Counted when the click arrived (app/card_routing.py count_others).
        also = {"others": int(others)} if others.isdigit() else {}
        self.cancel_reply_job_from_card(ctx, {"job_id": job_id, "message_id": ""}, chat_id,
                                        str(event.get("event_id") or event.get("message_id") or ""), **also)
        return True

    def project_stop(self, ctx, event):
        """⏹ 停止专项 on a 专项卡 (cards/project_card.py): see app/project_clicks.py stop_project."""
        from covey.app import project_clicks
        return project_clicks.stop_project(self, ctx, event)

    def project_ask(self, ctx, event):
        """继续, 收尾 or 停 on the card a guard's pause sent (COVEY_PROJECT_ASK=1): see app/project_clicks.py ask_choice."""
        from covey.app import project_clicks
        return project_clicks.ask_choice(self, ctx, event)

    def project_downgrade(self, ctx, event):
        """不要专项 on a 专项卡: P2-3's (app/project_clicks.py downgrade); says so while it is not wired."""
        from covey.app import project_clicks
        return project_clicks.downgrade_project(self, ctx, event)

    def project_mem_del(self, ctx, event):
        """删 on a row of a 专项卡's 专项记忆."""
        from covey.app import project_clicks
        return project_clicks.delete_memory(self, ctx, event)

    def project_lib_del(self, ctx, event):
        """删 on a row of a 专项卡's 资料库."""
        from covey.app import project_clicks
        return project_clicks.delete_library(self, ctx, event)

    def memory_wrong(self, ctx, event):
        """不对 on a "记下了" line of an answer card (COVEY_MEMORY=1): the entry is taken back (app/memory_collect.py undo)."""
        from covey.app import memory_collect
        return memory_collect.undo(self, ctx, event)

    def memory_promote(self, ctx, event):
        """升为全局 on a "记下了" line of an answer card (COVEY_MEMORY=1): the line becomes one of the owner's principles
        (app/memory_collect.py promote)."""
        from covey.app import memory_collect
        return memory_collect.promote(self, ctx, event)

    def revisit_hint(self, ctx, event):
        """让 Covey 30 分钟后回看 under an answer that put something off (app/revisit_hint.py): the topic's revisit is set."""
        from covey.app import revisit_hint
        return revisit_hint.click(self, ctx, event)

    def project_triage_wrong(self, ctx, event):
        """不对 on a row of a 专项卡's 分流记录: the form of the correction (app/project_clicks.py triage_wrong)."""
        from covey.app import project_clicks
        return project_clicks.triage_wrong(self, ctx, event)

    def project_triage_fix(self, ctx, event):
        """提交纠正 on that form (app/project_clicks.py triage_fix)."""
        from covey.app import project_clicks
        return project_clicks.triage_fix(self, ctx, event)

    def cancel_reply_job_from_card(
        self,
        ctx: BridgeContext,
        action: dict[str, str],
        chat_id: str,
        message_id: str,
        others: int = 0,
    ) -> bool:
        """The stop of a task by its card or a stop word. ``others``: how many other tracks of the butler are still
        going (多路并行, app/butler_tracks.py), said at the end of the text reply; 0 says nothing of it. An action ``by``
        RECALLED is the owner's recall of the task's message (app/source_watch.py): the card says so, and no text reply
        goes out (it would quote a message that is gone)."""
        also = f"还有 {others} 件事在做。" if others > 0 else ""
        recalled = action.get("by") == RECALLED
        # The page's stop (app/web_ops.py Ops.stop) has its own receipt there and the page reads the record: no text in Feishu,
        # where it was a message of its own at the top of the private chat for a topic opened on the page (T1130).
        quiet = recalled or action.get("by") == "web"
        try:
            job_id = int(action.get("job_id") or "0")
        except ValueError:
            job_id = 0
        if job_id <= 0:
            return False
        job = self.runtime.jobs.find(job_id, action.get("message_id") or "")
        if job is None and quiet:
            if not recalled:
                self.runtime.log(f"job stop from the page: #{job_id} not running nor queued here")
            return True
        if job is None:
            self.messenger.reply(
                ctx,
                chat_id,
                f"任务 #{job_id} 当前不在运行或队列中，可能已经结束。",
                self.voice.key("job-stop-stale", message_id),
                voice=self.voice,
            )
            return True
        if job.chat_id != chat_id or (ctx.topic_id and job.topic_id != ctx.topic_id):
            self.runtime.log(f"ignored job stop action for mismatched chat job=#{job.job_id} chat={chat_id}")
            return True
        ctx = context_for_job(ctx, job)
        by = action.get("by") if action.get("by") in STOP_SOURCES else "card"
        with job.execution_lock:
            stopping = job.cancel_event.is_set()
            taken_signal = False
            if (stopping and getattr(getattr(job, "runtime", None), "signal_stopped", False)
                    and not getattr(job, "answer_finalized", False)):
                # Refine an earlier SIGUSR2 emergency stop with the exact source from the inbox click.
                job.runtime.signal_stopped = False
                job.cancel_requested_by = by
                if not job.cancel_requested_at:
                    job.cancel_requested_at = utc_now_iso()
                taken_signal = True
                stopping = False
            queued_cancel = False
            if not stopping:
                queued_cancel = not job.execution_started
                if queued_cancel:
                    job.cancelled_before_start = True
                if not taken_signal:
                    # Set stop metadata before cancel_event.set() under execution_lock so a worker waking never
                    # observes cancel_event set with an empty cancel_requested_by.
                    if recalled or not queued_cancel:
                        job.cancel_requested_by = RECALLED if recalled else by
                    if not queued_cancel:
                        job.cancel_requested_at = utc_now_iso()
                if others > 0:
                    # A task with a card gets no text reply: its stopped text says it (app/worker.py ``_others_note``).
                    job.stop_others = others
                timing.cancel_phase(job, "requested")
                job.cancel_event.set()
        if not stopping and not queued_cancel:
            hard_stop_later(job, self.runtime.log)  # Before any record or card write: those may wait on the disk.
        if stopping:
            if quiet:
                return True
            self.messenger.reply(
                ctx,
                chat_id,
                f"任务 #{job.job_id} 已经收到停止请求，正在结束。",
                self.voice.key("job-stop-duplicate", message_id),
                voice=self.voice,
            )
            return True
        if queued_cancel:
            self.record_job_state(ctx, job, "cancelled", RECALLED_QUEUED if recalled else "已取消排队，未执行")
            self.close_unstarted_job(ctx, job, "原消息已撤回" if recalled else "已取消排队",
                                     "你撤回了这条消息，它不会执行；其他任务继续。" if recalled else "本条消息不会执行；其他任务继续。",
                                     self.voice.key("cancel-queued", message_id))
            butler_reactions.unqueue(self.messenger, ctx.state_dir, ctx.profile, job, self.runtime.log)
            if quiet:
                self.runtime.log(f"job cancelled {'for its recalled message' if recalled else 'from the page'} job=#{job.job_id}")
                return True
            self.messenger.reply(ctx, chat_id, f"已取消排队任务 #{job.job_id}，其他任务继续。{also}",
                                 self.voice.key("cancel-queued-ack", message_id), voice=self.voice)
            return True
        # What the user looks at changes first: the status line and the buttons at the top of the card.
        shown = bool(job.progress) and self.cards.show_stopping(ctx, job)
        self.record_job_state(ctx, job, "cancel_requested", "原消息已撤回，停止任务" if recalled else "用户点击卡片停止按钮")
        if job.progress:
            if not shown:  # A card without the status line (or a failed write) says it in its body.
                content = self.cards.render_stream_status(job, "正在停止", ["已收到停止请求，正在中断后台任务。"])
                self.cards.update_job_streaming_reply(
                    ctx,
                    job,
                    content,
                    force=True,
                    idempotency_prefix=self.voice.key("job-stop", message_id),
                    allow_replacement=False,
                )
            self.steering.close_task_controls(ctx, job)
        elif not quiet:
            self.messenger.reply(
                ctx,
                chat_id,
                f"已请求停止任务 #{job.job_id}，后台会尽快结束。{also}",
                self.voice.key("job-stop", message_id),
                voice=self.voice,
            )
        self.runtime.log(f"job stop requested job=#{job.job_id} message_id={job.message_id}")
        return True

    def close_unstarted_job(self, ctx: BridgeContext, job: ReplyJob, status: str, line: str, key: str) -> None:
        """Finish the card of a queued job that will never run and drop its registration."""
        if job.progress:
            self.cards.show_outcome(ctx, job, "⏹ " + status)  # The top first, with the buttons' removal.
            self.cards.update_job_streaming_reply(ctx, job, self.cards.render_stream_status(job, status, [line]),
                force=True, idempotency_prefix=key, allow_replacement=False)
            self.steering.close_task_controls(ctx, job)
            self.cards.close_streaming_reply(ctx, job.progress)
        self.runtime.unregister_reply_job(job)

    def retry_topic(self, ctx: BridgeContext, chat_id: str, message_id: str, *, job_id: int | None = None,
                    automatic: int = 0) -> str:
        """检查并继续 on the topic's failed task (``job_id``); ``automatic``: the n-th automatic retry
        of the kind the task's record schedules (app/auto_retry.py), 0 for a click."""
        with topic_lock(ctx):  # One retry at a time; its Feishu calls delay only this topic.
            return self._retry_topic(ctx, chat_id, message_id, job_id=job_id, automatic=automatic)

    def _retry_topic(self, ctx: BridgeContext, chat_id: str, message_id: str, *, job_id: int | None = None,
                     automatic: int = 0) -> str:
        active = self.runtime.jobs.topic_jobs(ctx.topic_id, chat_id)
        if active:
            if len(active) == 1 and (job_id is None or active[0].job_id == job_id):
                message = self.questions.retry_live_questions(ctx, chat_id, active[0])
                if message is not None:
                    return message
            return "本话题还有运行或排队的任务，请完成或停止后再重试。"
        records = self.harness.topic_records(ctx, chat_id)
        record = next((r for r in records if r.get("status") not in {"running", "queued"} and (r.get("status") in {"failed", "interrupted"}
            or ((r.get("status") == "cancelled" or job_id is not None) and (has_saved_reply(ctx, r) or r.get("policy_stop"))))
            and (job_id is None or r.get("job_id") == job_id) and not r.get("retried_by")), None)
        if not record:
            return "本话题没有可重试的失败任务。"
        decided = recovery.classify(record, saved=lambda: has_saved_reply(ctx, record), native_live_question=lambda: any(
            row.get("native_live_question") is True for _, row in directory_store(ctx.state_dir / "questions").query(
                job_id=record["job_id"], topic_id=ctx.topic_id, chat_id=chat_id)))
        kind = decided.kind
        if kind == recovery.SAVED_QUESTION:
            try:
                # Workflow waiting_user is separate from the completed native turn.
                _, outcome = load_authorized_reply(ctx, {**record, "execution_status": "done"}, self.harness.spec.name, chat_id)
                if outcome.status != "completed" or not outcome.resume_allowed:
                    raise ValueError("normal question completion is not authorized")
            except Exception as exc:  # Fail closed: no saved question may authorize work after a check fails.
                logging.getLogger(__name__).warning("saved question verification failed: %s", type(exc).__name__)
                return "保存的回复或问答权限未通过核对；不会重新执行任务。"
            kind = decided.after
        if kind in RETRY_REFUSALS:
            return worded(RETRY_REFUSALS[kind], traits(ctx.topic_id, chat_id))
        if kind == recovery.REDELIVER_QUESTION:
            return self.redeliver_paused_question(ctx, chat_id, record)
        if kind == recovery.REDELIVER_SAVED:
            return self.redeliver_verified_result(ctx, chat_id, record)
        if kind == recovery.REDELIVER_FAILED:
            return self.redeliver_failed_delivery(ctx, chat_id, message_id, record)
        return self.requeue(ctx, chat_id, message_id, record, automatic=automatic)

    def dead_subagents(self, ctx, record):
        """{"subagents": ...} of a failed or interrupted turn's subagents (app/subagent_recovery.py), {} for none."""
        found = subagent_recovery.collect(self.harness, ctx, record)
        return {"subagents": found} if found else {}

    def retry_after_fallback(self, ctx: BridgeContext, chat_id: str, message_id: str, record: dict,
                             fallback_info: dict) -> str:
        """Queue a continuation turn on the newly switched fallback binding after resource exhaustion."""
        with topic_lock(ctx):
            active = self.runtime.jobs.topic_jobs(ctx.topic_id, chat_id)
            if active:
                return "本话题还有运行或排队的任务，未自动接续。"
            fresh = find_job_record(ctx.state_dir, record["key"])
            if not fresh or fresh.get("retried_by"):
                return "本话题任务已重试，未重复入队。"
            decided = recovery.classify(fresh, saved=lambda: has_saved_reply(ctx, fresh), native_live_question=lambda: any(
                row.get("native_live_question") is True for _, row in directory_store(ctx.state_dir / "questions").query(
                    job_id=fresh["job_id"], topic_id=ctx.topic_id, chat_id=chat_id)))
            if decided.kind != recovery.REQUEUE:
                return "该任务不适合自动重新执行。"
            return self.requeue(ctx, chat_id, message_id, fresh, automatic=1, fallback_info=fallback_info)

    def requeue(self, ctx, chat_id, message_id, record, *, automatic=0, fallback_info=None):
        """Queue the recorded task again with its recorded model settings, under the topic's
        current binding (a click on a stale card was refused before this). When ``fallback_info`` is given,
        the task continues under the topic's newly switched fallback model and budget."""
        self.runtime.refuse_new_job()  # Not in a task runner (its retries are bot_only): before anything is written.
        kind = auto_retry.AUTO_FALLBACK if fallback_info else (auto_retry.kind_of(record) if automatic else "")
        if automatic and not kind:
            return "自动重试记录缺少有效类型，请手动检查并继续。"
        history = recent_history(ctx.history_path)
        counts = ({name: 0 for name in auto_retry.COUNTS} if fallback_info
                  else auto_retry.chain_counts(record, automatic))
        try:
            if fallback_info:
                model, effort = self.models.effort_preset(ctx, ctx.model or "", ctx.effort or "")
                work_mode = ""
            else:
                model, effort = strict_recorded_model_settings(record, native_default_model=self.harness.spec.native_default_model)
                model, effort = self.models.effort_preset(ctx, model, effort)
                work_mode = recorded_work_mode(record)
        except ValueError as exc:
            return "无法重试：" + str(exc)
        job = ReplyJob(job_id=self.runtime.jobs.next_id(), user_text=str(record.get("user_text") or ""),
                       model=model, effort=effort, model_settings_snapshot=True, work_mode=work_mode,
                       prompt_text=str(record.get("prompt_text") or "") or None,
                       recovery_context={
                           "previous_status":record.get("status"),"previous_result":record.get("final_text"),
                           "checkpoint":read_checkpoint(Path(record["checkpoint_path"])) if record.get("checkpoint_path") else (record.get("recovery_context") or {}).get("checkpoint", {}),
                           "workdir":record.get("workdir"),
                           **self.dead_subagents(ctx, record)},
                       chat_id=chat_id, message_id=message_id, timeout=ctx.timeout,
                       topic_id=ctx.topic_id, reply_to_message_id=ctx.reply_to_message_id,
                       workspace_name=ctx.workspace_name, workdir=ctx.workdir, history_path=ctx.history_path,
                       session_path=ctx.session_path, sessions_dir=ctx.sessions_dir, history_snapshot=history,
                       recent_questions=recent_user_questions(history, str(record.get("user_text") or "")),
                       # The same request, whoever clicked: still the task of whoever sent it (app/tool_limits.py READ).
                       sender_id=str(record.get("sender_id") or ""),
                       **{name: counts[name] for name in auto_retry.INIT_COUNTS})
        for name in set(counts) - set(auto_retry.INIT_COUNTS):
            setattr(job, name, counts[name])
        carry_device(job, ctx)
        if record.get(turn_source.FIELD):
            # The same turn again keeps where it came from (a 协作 continuation stays one: its words are not the owner's).
            job.turn_source = dict(record[turn_source.FIELD])
        if record.get("policy_retry"):
            # A continuation of such a retry (检查并继续, an automatic retry): still on its older model, its subagents
            # too, and never retried after a refusal (app/policy_retry.py eligible).
            job.policy_retry = dict(record["policy_retry"])
        if fallback_info:
            job.auto_fallback = dict(fallback_info)
            queued = f"原模型资源不可用，已自动切换至 {fallback_info.get('label') or '备用模型'} 接着做"
        else:
            queued = auto_retry.queued_line(kind, automatic, state_dir=ctx.state_dir) if automatic else "重试已入队"
        # A quiet butler turn's (core/placement.py Row.quiet, D1): no card of its own yet (one at the top level
        # is its recovery card), its card held back as the first turn's was, its reactions on the owner's message.
        # A lead's never has a card (Row.task_card), whatever an older release sent for the turn it retries.
        quiet = ((not record.get("card_message_id") or bool(record.get(TOP_CARD))
                  or placement.cardless(ctx.state_dir, record)) and placement.quiet(ctx.state_dir, record))
        if quiet:
            job.reaction_message = placement.owner_message(record)
            job.card_deferred = True
        else:
            # A message quoted from outside the topic's thread: the retry's reactions go on it too (top_queued below).
            job.top_message = butler_reactions.top_of(record)
        # The topic's binding, as context_for_topic read it: its controls and a later retry check it,
        # as for a job from a message.
        job.binding_revision = int(ctx.options.get("binding_revision") or 0)
        remember_topic_message(ctx.state_dir, ctx.topic_id, chat_id, message_id)
        with LOCK:
            self.runtime.jobs.register(job)  # Idle maintenance sees it before its card is sent.
        recorded = False
        intent = None
        try:
            from covey.core import run_dir
            intent = run_dir.begin_inflight_intent(
                ctx.state_dir,
                kind="retry",
                key=job.message_id,
                detail=f"retry job #{job.job_id}",
                meta={"job_id": job.job_id, "retry_of": record["key"]},
                shutdown=getattr(self.runtime, "shutdown", None),
            )
            if intent is None:
                raise run_dir.RestartGateBlockedError("服务正在自动重启恢复，请几秒后重试")
            if not quiet:
                intent.mark_io_started()
            job.progress = None if quiet else self.cards.create_streaming_reply(
                ctx, job, self.cards.render_stream_status(job, queued))
            # Read now: later calls on this thread replace the failure (app/submission.py says it the same way).
            card_notice = card_failure_notice(job) if not quiet and not job.progress and self.cards.streaming else ""
            with run_dir.enter_unprotected(ctx.state_dir, shutdown=getattr(self.runtime, "shutdown", None)) as allowed:
                if not allowed:
                    raise run_dir.RestartGateBlockedError("服务正在自动重启恢复，请几秒后重试")
                self.record_job_state(ctx, job, "queued", queued, retry_of=record["key"],
                                      **({"reaction_message": job.reaction_message} if quiet else {}),
                                      **{name: count for name, count in counts.items() if count})
                recorded = True
                self.runtime.enqueue_reply_job(job, self.harness.name)
            intent.commit()
        except BaseException as exc:
            self.runtime.unregister_reply_job(job)
            settled_card = False
            try:
                if (recorded or job.progress is not None) and isinstance(exc, Exception):
                    self.not_queued(ctx, job, exc)  # Never leave a dangling queued record or "已入队" card.
                    settled_card = True
            finally:
                if intent is not None and not intent.settled:
                    from covey.feishu.transport import last_failure
                    failure = last_failure()
                    ambiguous = not isinstance(exc, Exception) or bool(failure and failure.ambiguous)
                    if intent.io_started and not settled_card and ambiguous:
                        intent.mark_uncertain(reason=type(exc).__name__)
                    else:
                        intent.abort()
            raise
        upsert_job_record(ctx.state_dir, record["key"], retried_by=job.message_id)
        if quiet:
            butler_reactions.start(self.messenger, ctx.state_dir, ctx.profile, job, self.runtime.log, again=True)
        elif job.top_message:
            butler_reactions.top_queued(self.messenger, ctx.profile, job, self.runtime.log, again=True)
        self.cards.replace_record_card(ctx, record, self.asked_card(ctx, record, recovery_card(
            record, state_dir=ctx.state_dir, moved_to=job.job_id, automatic=kind)))
        queued_line = f"本话题任务已重新入队，任务 #{job.job_id}。"
        return f"{queued_line}\n{card_notice}" if card_notice else queued_line
