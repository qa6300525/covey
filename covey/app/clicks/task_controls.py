"""Task-card stop and retry controls, and showing a task's recovery card (app/turns/recovery_cards.py draws it); redelivering
a saved result or question is app/turns/redelivery.py Redelivery, a part of TaskControls."""

from __future__ import annotations

import dataclasses
import functools
import signal
import threading
import time
from types import SimpleNamespace
from pathlib import Path

from covey.core import by_line, lanes, placement, recovery, timing, topic_repos, turn_source, waiting
from covey.core.butler import traits, worded
from covey.core.checkpoint import read_checkpoint
from covey.core.harness import BridgeContext
from covey.core.jobs import BridgeReplyJob as ReplyJob
from covey.core.jobs import (JOB_STOP_ACTION_KIND, MEMBER, RECALLED, STOP_SOURCES, carry_device, context_for_job, find_job_record,
                             owner_stopped, parse_job_stop_action_value, transition_job_record, upsert_job_record)
from covey.core.model_settings import recorded_work_mode, strict_recorded_model_settings
from covey.core.model_policy import retried_line
from covey.core.process import signal_group
from covey.core.state import read_object, utc_now_iso
from covey.core.history_storage import recent_history
from covey.core.topics import remember_topic_message, resolve_reply_target, retired_text, retired_topic, topic_file
from covey.core.turn_words import retry_hint
from covey.app.answers import ASK_PREFIX
from covey.app.card_actions import RETIRED_TEXT, action_value
from covey.app.card_lanes import after_ack
from covey.cards.elements import md
from covey.cards.review import recent_user_questions
from covey.core.saved_results import has_saved_reply, load_authorized_reply
from covey.core.locks import LOCK, topic_lock
from covey.core.scheduler import is_answer_continuation
from covey.core.statuses import OPEN_QUESTIONS, retry_pending
from covey.feishu.messenger import CardWriteOp, deliver_card
from covey.core.store import directory_store
from covey.app import butler_reactions
from covey.app.panels import bg_commands
from covey.app.turns import auto_retry, policy_retry, saved_send, subagent_recovery
from covey.app.project import project_loop
from covey.app.butler import relay_stops
from covey.app.turns.recovery_cards import paint_answered, recovery_card, render_recovery_text
from covey.app.channels.plain_presenter import (
    PlainPresenter,
    external_session_meta,
    external_source_heading,
    is_external_channel,
    is_isolated_external,
    private_owner_chat,
    resolve_plain_channel,
)
from covey.app.clicks.task_card import card_failure_notice
from covey.app.turns.redelivery import Redelivery


BRIEF_CHARS = 24  # How much of a stopped task's request its stop's text reply quotes (F-B5).


def stopped_brief(job) -> str:
    """「the first BRIEF_CHARS characters of ``job``'s request」, which says which task a stop word stopped; '' for none
    or an internal Bridge-generated prompt (e.g. a project lead wake-up)."""
    text = " ".join(str(getattr(job, "user_text", "") or "").split())
    if not text or text.startswith("[Bridge "):
        return ""
    return f"「{text[:BRIEF_CHARS]}{'…' if len(text) > BRIEF_CHARS else ''}」"


def guessed_note(action) -> str:
    """After a stop word that quoted no task (``guess``, app/butler/butler_tracks.py): the newest stopped, and how to go on
    when it was not the one meant."""
    return "停错了的话，回一句“接着做”。" if action.get("guess") == "1" else ""


RETRY_REFUSALS = {
    recovery.GUARDED: "这一轮停住了：被官方安全审查拒了，或模型被降级。停住的通知我会补发，不会重跑这一轮；调整要求后再发一条。",
    recovery.POLICY_STOPPED: "这一轮停住了：被官方安全审查拒了，或模型被降级。我不会重跑原来的请求；调整要求后在这个话题再发一条。",
    recovery.NATIVE_LOST: "原生问题已失去原执行上下文；不会重新投递问题、发送答案或新建续答任务。",
    recovery.ANSWERED_ONCE: "该回答已提交过，不会重复执行；请检查已有任务状态。",
    recovery.WAIT_CANCELLED: "本轮等待已取消；如需继续，请在本话题发送新的要求。原始回复仍保存在本地记录中。",
}


# A record whose card a quiet butler turn's recovery card is, sent at the top level (TaskControls.show_recovery_card).
TOP_CARD = "card_top_level"
# Seconds after a 停止 before the backend's process group gets SIGTERM from the stop itself. The turn's own thread stops
# it within a second or two (it checks the stop between rows); this is for when that thread is held, as on a stalled
# disk (held on a job record's lock for minutes, Claude ran on).
HARD_STOP_AFTER = 5.0
HARD_KILL_AFTER = 5.0  # Seconds after SIGTERM before escalating to SIGKILL on a hung process group.


RECALLED_QUEUED = "原消息已撤回，未执行"  # The record of a queued task whose message the owner recalled.
NOT_QUEUED = "没排上队，没有执行"  # The record of a task whose enqueue raised once it was recorded queued (not_queued).

def hard_stop_later(job, log, after=None, kill_after=None):
    """Arm the stop that does not wait for the turn's thread: ``after`` seconds on, the backend process this process
    started for ``job`` (``backend_process``) gets SIGTERM on its process group if it is still running, followed by
    SIGKILL ``kill_after`` seconds later if it ignores SIGTERM. The thread, once free, finds the stop asked
    (cancel_event) and ends the turn as stopped. None when this process runs no backend for it (a task runner's job
    seen from the Bridge: the click went on to the runner)."""
    process = getattr(job, "backend_process", None)
    if process is None:
        return None
    after = HARD_STOP_AFTER if after is None else after
    kill_wait = HARD_KILL_AFTER if kill_after is None else kill_after

    def stop():
        try:
            if process.poll() is None:
                log(f"job stop: backend still running {after:g}s after 停止, SIGTERM job=#{job.job_id}")
                signal_group(process, signal.SIGTERM)
                if kill_wait > 0:
                    deadline = time.monotonic() + kill_wait
                    while process.poll() is None:
                        left = deadline - time.monotonic()
                        if left <= 0:
                            log(f"job stop: backend still running {kill_wait:g}s after SIGTERM, SIGKILL job=#{job.job_id}")
                            signal_group(process, signal.SIGKILL)
                            break
                        time.sleep(min(0.05, left))
        except Exception as exc:  # noqa: BLE001 - the turn's own thread still stops it
            log(f"job stop: hard stop failed job=#{job.job_id}: {type(exc).__name__}")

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


def left_stopped(state_dir, record) -> bool:
    """Whether ``record``'s turn was left interrupted with nothing to go on by itself: no automatic retry pending, queued
    or that a restart would plan (app/turns/auto_retry.py pending, plan_restart), no 检查并继续 already queued (``retried_by``),
    no saved reply the outbox still sends, and no question of it still open (its form waits for the owner). The end
    app/butler/butler_relay.py settle_missing relays as 停住了."""
    if not record or record.get("status") != "interrupted" or record.get("retried_by"):
        return False
    if retry_pending(record) or auto_retry.plan_restart(record):
        return False
    if record.get("outbox_version") == 1 and record.get("outbox_state") not in ("paused", "delivered"):
        return False  # Its saved reply is still the outbox's to send (app/turns/outbox.py): a 停住了 now would hold its 做完了 back.
    rows = directory_store(Path(state_dir) / "questions").query(job_id=record.get("job_id"), topic_id=record.get("topic_id"))
    return not any(waiting.classify_question(row).status in OPEN_QUESTIONS for _, row in rows)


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
        (app/turns/detached.py not_started). Never raises: the caller raises ``exc``."""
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
        from covey.app.turns.answer_cards import asked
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
        ``requeue``); a 直答话题's, which never has a card (core/placement.py ``aside`` False, ``cardless``), gets it in
        its thread, its OnIt off the same way. None for a 协作 ask's turn (core/turn_source.py own_delivery): nothing of it is in the chat; its
        collaboration record settles it (app/collab/collab_flow.py)."""
        if not turn_source.behavior(record).own_delivery:
            self.runtime.log(f"no recovery card for the 协作 ask job=#{record.get('job_id')}")
            return True
        if is_external_channel(record, ctx):
            saved_send.settle_plain_reaction(self.runtime, ctx, record, status=str(record.get("status") or "failed"))
        if is_isolated_external(self.runtime, record, ctx):
            owner_chat = private_owner_chat(self.runtime)
            if not owner_chat:
                return True
            heading = external_source_heading(ctx.state_dir, str(record.get("topic_id") or ""))
            card = recovery_card(record, state_dir=ctx.state_dir)
            card["body"]["elements"].insert(
                0,
                md(f"**来自 {heading}**（以下恢复卡仅私密发给你，不会发到原外部会话）"),
            )
            sent = deliver_card(
                self.messenger,
                CardWriteOp.CREATE_AND_SEND,
                ctx.profile,
                chat_id=owner_chat,
                card=card,
                key=self.voice.key("recover-card", record["key"]),
                reply_to_message_id="",
                in_thread=False,
                voice=self.voice,
            )
            if sent.message_id:
                remember_topic_message(ctx.state_dir, record["topic_id"], owner_chat, sent.message_id)
                upsert_job_record(ctx.state_dir, record["key"], card_id=sent.card_id, card_message_id=sent.message_id,
                                  **{TOP_CARD: True})
            return bool(sent.message_id)
        plain_route = resolve_plain_channel(self.runtime, record, ctx)
        if plain_route is not None:
            presenter = getattr(self.runtime, "plain_presenter", None) or PlainPresenter()
            report = presenter.deliver_text(
                plain_route[0],
                plain_route[1],
                delivery_key=f"recover-card:{record['key']}",
                text=render_recovery_text(record, state_dir=ctx.state_dir),
                kind="note",
            )
            return report.ok
        access = getattr(self.runtime, "access", None)
        if access is not None and not access.feishu_deliverable(str(record.get("chat_id") or "")):
            return True
        self.top_stopped(ctx, record)  # A message quoted from outside the topic's thread: its OnIt never stays.
        cardless = placement.cardless(ctx.state_dir, record)
        aside = placement.aside(ctx.state_dir, record)
        card = self.asked_card(ctx, record, recovery_card(record, state_dir=ctx.state_dir))
        # A lead turn whose progress card was revealed inside its thread has no top-level card yet: send one recovery
        # card at the top level and repoint the record to it so retries repaint it in place instead of leaving a stale copy.
        if not (cardless and aside and not record.get(TOP_CARD)) and self.cards.replace_record_card(ctx, record, card):
            return True
        top = (not record.get("card_message_id") or cardless) and aside
        if top:
            record = {**record, TOP_CARD: True}
            card = self.asked_card(ctx, record, recovery_card(record, state_dir=ctx.state_dir))
        sent = deliver_card(
            self.messenger,
            CardWriteOp.CREATE_AND_SEND,
            ctx.profile,
            chat_id=record["chat_id"],
            card=card,
            key=self.voice.key("recover-card", record["key"]),
            reply_to_message_id=("" if top else resolve_reply_target(
                ctx.state_dir, str(record.get("topic_id") or ""), record.get("reply_to_message_id"))),
            **({"in_thread": False} if top else {}),
            voice=self.voice,
        )
        card_id, outgoing = sent.card_id, sent.message_id
        if outgoing:
            remember_topic_message(ctx.state_dir, record["topic_id"], record["chat_id"], outgoing)
            upsert_job_record(ctx.state_dir, record["key"], card_id=card_id, card_message_id=outgoing,
                              **({TOP_CARD: True} if top else {}))
        if (top or placement.cardless(ctx.state_dir, record)) and placement.marked(ctx.state_dir, record):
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
            return  # A 协作 ask's turn: its collaboration record settles it (app/collab/collab_flow.py), nothing is said here.
        questions = (keep_question_forms or restart) and self.questions.has_native_questions(ctx, record["job_id"])
        if questions and keep_question_forms:
            self.top_stopped(ctx, record)  # No card, its question form waits: the message's OnIt comes off all the same.
            return
        if restart and not questions:
            record = auto_retry.schedule_restart(ctx, record)
        if project_loop.failure_held(self.runtime.log, ctx.state_dir, record):
            # A lead's wake-up the owner was not in: its receipts go back and the loop wakes the lead again.
            self.runtime.log(f"wake-up stop not told job=#{record.get('job_id')}: its receipts go back to the lead")
            return
        if not self.show_recovery_card(ctx, record):
            if is_isolated_external(self.runtime, record, ctx):
                owner_chat = private_owner_chat(self.runtime)
                if owner_chat:
                    heading = external_source_heading(ctx.state_dir, str(record.get("topic_id") or ""))
                    self.messenger.send_message(ctx.profile, owner_chat, f"【{heading}】\n{notice}", key,
                                                reply_to_message_id="", voice=self.voice)
                return
            reply_to = resolve_reply_target(ctx.state_dir, str(record.get("topic_id") or ""),
                                            record.get("reply_to_message_id"))
            self.messenger.send_message(ctx.profile, str(record.get("chat_id") or ""), notice, key,
                                        reply_to_message_id=reply_to, voice=self.voice)

    def relay_unfinished(self, ctx, key):
        """After ``report_unfinished`` of job ``key`` (a runner's end, app/turns/detached.py finish_detached; the Bridge's
        start, app/app.py notify_stale_jobs): a turn the butler handed on, left interrupted with nothing to go on by
        itself (app/butler/butler_relay.py left_stopped), has its 停住了 at the top level, which its task runner never sent;
        the state of that relay, None for none. Never raises."""
        from covey.app.butler import butler_relay

        try:
            record = find_job_record(ctx.state_dir, key)
            if not left_stopped(ctx.state_dir, record):
                return None
        except Exception as exc:  # noqa: BLE001 - the recovery card stands; only the top level's notice is lost
            self.runtime.log(f"unfinished relay of job {str(key)[-10:]} not settled: {type(exc).__name__}")
            return None
        return self.settle_relay(ctx, record, butler_relay.STOPPED)

    def settle_relay(self, ctx, record, outcome, text=""):
        """``record``'s end at the top level for a turn the butler handed on, which its task runner's own relay never
        reached (app/butler/butler_relay.py settle_missing: sent once, never raises); the relay's state, None for none."""
        from covey.app.butler import butler_relay

        plain_route = resolve_plain_channel(self.runtime, record, ctx)
        send = (butler_relay.channel_send(self.runtime, plain_route[0], plain_route[1])
                if plain_route is not None else butler_relay.messenger_send(self.messenger, ctx.profile, self.voice))
        return butler_relay.settle_missing(ctx.state_dir, record, outcome,
                                           send=send, profile=ctx.profile, log=self.runtime.log, text=text)

    def delivered_relay(self, ctx, key, text=""):
        """A redelivery (app/turns/redelivery.py) just got job ``key``'s result to its topic: its 做完了 (``text``, the reply
        sent), 等你 or 停住了 at the top level (``settle_relay``), as its task runner would have sent it had the first
        send gone."""
        from covey.app.butler import butler_relay

        try:
            record = find_job_record(ctx.state_dir, key) or {}
        except (OSError, ValueError) as exc:  # The redelivery stands; only the top level's notice is lost.
            self.runtime.log(f"delivered relay of job {str(key)[-10:]} not settled: {type(exc).__name__}")
            return None
        outcome = butler_relay.ended_outcome(record)
        return self.settle_relay(ctx, record, outcome, text if outcome == butler_relay.DONE else "") if outcome else None

    def take_left_relay(self, ctx, job):
        """A 做完了 relay ``job``'s task runner left waiting for others of its chat when it exited: sent now
        (app/butler/butler_relay.py take_left). Never raises."""
        from covey.app.butler import butler_relay

        plain_route = resolve_plain_channel(self.runtime, job, ctx)
        send = (butler_relay.channel_send(self.runtime, plain_route[0], plain_route[1])
                if plain_route is not None else butler_relay.messenger_send(self.messenger, ctx.profile, self.voice))
        return butler_relay.take_left(ctx.state_dir, job, send=send, profile=ctx.profile, log=self.runtime.log)

    def task_action(self, ctx, event):
        """检查并继续 and 停止自动重试 on a task's card; 检查并继续 on a stopped relay at the top level (app/butler/relay_stops.py RELAY) is
        the same retry, its relay's card then redrawn in place instead of a reply in the topic's thread."""
        raw = action_value(event)
        if not ctx.topic_id or raw.get("topic_id") != ctx.topic_id:
            return True
        event_chat = str(event.get("chat_id") or "")
        topic_chat = ""
        if getattr(ctx, "state_dir", None) and getattr(ctx, "topic_id", ""):
            topic_chat = str(read_object(topic_file(Path(ctx.state_dir), str(ctx.topic_id))).get("chat_id") or "")
        chat_id = topic_chat if (topic_chat and topic_chat != event_chat and is_external_channel({"chat_id": topic_chat}, ctx)) else event_chat
        event_id = str(event.get("event_id") or event.get("message_id") or "")
        retry_mid = (f"feishu-recover-{event_id}"
                     if lanes.enabled() and event_id and not event_id.startswith(("feishu-recover-", "om_"))
                     else event_id)
        operator_id = str(event.get("operator_id") or "")
        try:
            job_id = int(raw.get("job_id") or 0)
        except (ValueError, TypeError):
            return True

        def reply(text):
            reply_ctx = dataclasses.replace(ctx, reply_to_message_id="") if event_chat != chat_id else ctx
            self.messenger.reply(reply_ctx, event_chat, text, self.voice.key("retry-action", event_id), voice=self.voice)
        if raw["kind"] == auto_retry.CANCEL_KIND:
            text = self.stop_auto_retry(ctx, chat_id, job_id, operator_id=operator_id)
            after_ack(lambda: reply(text))
        elif raw.get(relay_stops.RELAY):
            # Its card says what came of it from the records (the retry's task number, or why none): no task number here.
            after_ack(lambda: relay_stops.clicked(self, ctx, event, raw, lambda: (
                self.retry_topic(ctx, chat_id, retry_mid, job_id=job_id, operator_id=operator_id), None)))
        else:
            # The new task's card, the old card's update and the reply took 3.5 s in the click, over
            # Feishu's 3 s: all after the acknowledgement. A repeated click's follow-up
            # comes after this one and finds the task queued.
            after_ack(lambda: reply(self.retry_topic(ctx, chat_id, retry_mid, job_id=job_id, operator_id=operator_id)))
        return True

    def retired_action(self, ctx, event):
        """A button taken off the cards (app/card_actions.py RETIRED_TEXT) on a card sent before: says what
        replaces it, and does nothing else. Any click or message in a frozen topic (ctx's topic, core/topics.py
        retired_topic; app/topics.py refuse_retired) gets the line of what froze it (core/topics.py retired_text) instead:
        a front-desk topic's as a message of its own at the chat's top level, quoting nothing (it has no thread to answer
        in); any other's as a reply to that message or card, in the topic's thread."""
        chat_id, event_id = str(event.get("chat_id") or ""), str(event.get("event_id") or event.get("message_id") or "")
        if kind := retired_topic(ctx.state_dir, getattr(ctx, "topic_id", "")):
            if chat_id:
                where = {} if kind == "desk" else {"reply_to_message_id": str(event.get("message_id") or "")}
                self.messenger.send_message(ctx.profile, chat_id, retired_text(kind), self.voice.key("retired-topic", event_id),
                                            voice=self.voice, **where)
            return True
        text = RETIRED_TEXT.get(action_value(event).get("kind"))
        if text and chat_id:
            self.messenger.reply(ctx, chat_id, text, self.voice.key("retired-button", event_id), voice=self.voice)
        return True

    def stop_auto_retry(self, ctx, chat_id, job_id, *, operator_id=""):
        """停止自动重试 on a failed task card: cancel any pending automatic or fallback-model retries."""
        record = next((r for r in self.harness.topic_records(ctx, chat_id) if r.get("job_id") == job_id), None)
        stopped_auto = record is not None and auto_retry.cancel(self, ctx, record, "stopped")
        stopped_policy = False
        if record is not None and policy_retry.pending(record):
            # 不用重试 after a safety refusal: the same button, the retry on another model (app/turns/policy_retry.py).
            app = SimpleNamespace(runtime=self.runtime, cards=self.cards, controls=self, harness=self.harness)
            stopped_policy = bool(policy_retry.cancel(app, ctx, record, "owner"))
        if stopped_auto or stopped_policy:
            by = by_line.line(ctx.state_dir, chat_id, operator_id, time.time())
            if stopped_auto:
                text = f"已停止任务 #{job_id} 的自动重试。需要时点任务卡上的“检查并继续”。"
            else:
                text = f"不换模型重试了，任务 #{job_id} 停在这里；需要时点“拆小再试”或“换个模型”。"
            return f"{text}\n{by}" if by else text
        if (record or {}).get("auto_retry_state") in {"submitting", "queued"}:
            return "自动重试已经开始；要停止它，在新的任务卡上点“停止”。"
        if (record or {}).get("policy_retry_state") in {"submitting", "queued"}:
            return "换模型重试已经开始；要停止它，在新的任务卡上点“停止”。"
        return f"任务 #{job_id} 没有待执行的自动重试。"

    def prepare_waiting_answer(self, ctx, job):
        """Read-only phase of acknowledging a waiting task and set-aside questions before ``job`` is durably queued.

        Populates ``job.prompt_text`` (set-aside answers) and ``job.recovery_context`` (previous checkpoint), and
        returns metadata for ``confirm_waiting_answer`` plus ``record_meta`` persisted on the new job record so a crash
        after enqueue can be reconciled on restart without ever mutating the old waiting_user job or SET_ASIDE
        questions prior to durable enqueue."""
        prep_set_aside = getattr(self.questions, "prepare_set_aside", None)
        raw_set_aside = prep_set_aside(ctx, job) if callable(prep_set_aside) else None
        set_aside = raw_set_aside if isinstance(raw_set_aside, dict) else None
        previous = None
        if not (str(job.message_id or "").startswith(ASK_PREFIX) or not turn_source.behavior(job).answers_questions):
            candidate = next(iter(self.harness.topic_records(ctx, job.chat_id, status="waiting_user")), None)
            timing.mark("ack_query")
            if candidate and not (not is_answer_continuation(job) and self._still_asked(ctx, candidate)):
                previous = candidate
                if job.recovery_context is None and previous.get("checkpoint_path"):
                    job.recovery_context = read_checkpoint(Path(previous["checkpoint_path"]))
        record_meta = {}
        if set_aside and set_aside.get("tokens"):
            record_meta["set_aside_tokens"] = list(set_aside["tokens"])
        if previous and previous.get("key"):
            record_meta["previous_key"] = str(previous["key"])
        if set_aside is None and previous is None:
            return None
        return {"set_aside": set_aside, "previous": previous, "record_meta": record_meta}

    def confirm_waiting_answer(self, ctx, job, prepared):
        """Durable commit phase after ``job`` is enqueued: commits prepared set-aside questions and transitions the
        waiting task to ``continued``. Returns the repaint callable (or None)."""
        if not isinstance(prepared, dict):
            return None
        conf_set_aside = getattr(self.questions, "confirm_set_aside", None)
        if callable(conf_set_aside) and prepared.get("set_aside") is not None:
            conf_set_aside(ctx, job, prepared.get("set_aside"))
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
        continuation 1.2 s (S37). Not a 先问一句's turn (ASK_PREFIX, app/questions/questions.py queue_ask): the question it
        asks about still waits for its answer, so that task waits on, and the turn has the checkpoint it was given.
        Not a turn whose source may not answer a waiting question either (core/turn_source.py ``answers_questions``: the
        butler's or a lead's hand-on, a 协作 turn, WAVE12 C1), nor, in the butler's family, a message that is no answer
        to the question still waiting there (app/clicks/interaction.py took it for a turn of its own: it quoted no card of it):
        the task waits on, and app/turns/runs.py _continue_previous says at its start that the questions went unanswered.
        Every turn first takes the questions the owner set aside there (不处理: Questions.take_set_aside)."""
        if not callable(getattr(self.questions, "prepare_set_aside", None)):
            take = getattr(self.questions, "take_set_aside", None)
            if callable(take):
                take(ctx, job)
        prepared = self.prepare_waiting_answer(ctx, job)
        return self.confirm_waiting_answer(ctx, job, prepared)

    @staticmethod
    def _still_asked(ctx, previous) -> bool:
        """Whether a blocking question of the task ``previous`` (its record) still waits for an answer or its delivery."""
        rows = directory_store(ctx.state_dir / "questions").query(
            topic_id=previous.get("topic_id"), chat_id=previous.get("chat_id"), status=OPEN_QUESTIONS,
        )
        mine = [row for _, row in rows if waiting.question_for_job(row, previous)]
        return waiting.waiting_on((), mine).blocks_queue

    def paint_answered(self, ctx, chat, job_id, previous):
        paint_answered(self.cards, self.runtime.log, ctx, chat, job_id, previous)

    def stop_action(self, ctx, event):
        """停止 on a running task's card; False when its value names no job (a retired card's click)."""
        action = parse_job_stop_action_value(event.get("action_value"))
        chat_id = str(event.get("chat_id") or "")
        if not (action and chat_id):
            return False
        self.cancel_reply_job_from_card(ctx, action, chat_id, str(event.get("event_id") or event.get("message_id") or ""),
                                        others=int(action.get("others") or 0), operator=str(event.get("operator_id") or ""))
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
        others = str(raw.get("others") or "")  # Counted when the click arrived (app/clicks/card_routing.py count_others).
        also = {"others": int(others)} if others.isdigit() else {}
        self.cancel_reply_job_from_card(ctx, {"job_id": job_id, "message_id": ""}, chat_id,
                                        str(event.get("event_id") or event.get("message_id") or ""), **also,
                                        operator=str(event.get("operator_id") or ""))
        return True

    def stopper(self, action, operator=""):
        """Who asks a job to stop, for its record (core/jobs.py STOP_SOURCES): (``cancel_requested_by``,
        ``cancel_requested_by_id``). The action's ``by`` when it names one (the stop word, the page, a project, a lead, the
        guard, 代答, a recall); else a click on the task's card or its 派发卡 by ``operator``: the owner's (app/access.py
        is_owner; a stop of no click names nobody) is "card", as before; anyone else's, a group member's in an open group,
        is MEMBER with his open_id, which core/look.py does not count as the owner's stop."""
        if action.get("by") in STOP_SOURCES:
            return action["by"], ""
        access = getattr(self.runtime, "access", None)
        if operator and access is not None and not access.is_owner(operator):
            return MEMBER, operator
        return "card", ""

    def project_stop(self, ctx, event):
        """⏹ 停止专项 on a 专项卡 (cards/project_card.py): see app/project/project_clicks.py stop_project."""
        from covey.app.project import project_clicks
        return project_clicks.stop_project(self, ctx, event)

    def project_stop_turn(self, ctx, event):
        """停这一轮 on a 专项卡: see app/project/project_clicks.py stop_lead_turn."""
        from covey.app.project import project_clicks
        return project_clicks.stop_lead_turn(self, ctx, event)

    def project_ask(self, ctx, event):
        """继续, 收尾 or 停 on the card a guard's pause sent (COVEY_PROJECT_ASK=1): see app/project/project_clicks.py ask_choice."""
        from covey.app.project import project_clicks
        return project_clicks.ask_choice(self, ctx, event)

    def project_downgrade(self, ctx, event):
        """不要专项 on a 专项卡: P2-3's (app/project/project_clicks.py downgrade); says so while it is not wired."""
        from covey.app.project import project_clicks
        return project_clicks.downgrade_project(self, ctx, event)

    def project_undo(self, ctx, event):
        """撤销 on the line a 不要专项 made of a 专项卡: see app/project/project_clicks.py undo_downgrade."""
        from covey.app.project import project_clicks
        return project_clicks.undo_downgrade(self, ctx, event)

    def project_lib_del(self, ctx, event):
        """删 on a row of a 专项卡's 资料库."""
        from covey.app.project import project_clicks
        return project_clicks.delete_library(self, ctx, event)

    def memory_wrong(self, ctx, event):
        """不对 on a "记下了" line of an answer card (COVEY_MEMORY=1): the entry is taken back (app/memory/memory_collect.py undo)."""
        from covey.app.memory import memory_collect
        return memory_collect.undo(self, ctx, event)

    def stop_auto_continuation(self, ctx, chat, record, mid, operator, by=""):
        """The turn a card that went on by itself started (``continuation_job_id``), running or queued, asked to stop as its task
        card's 停止 asks: forwarded to the task runner that has it, else stopped here. ``by``: whose stop its record says when it
        is not a click (STOP_SOURCES: "web" for the page's, which sends its own receipt); a click names its ``operator``.
        Whether a stop was asked (False for a card that started no turn). Shared by the card's 停下来 and 改选 and the page's."""
        from covey.app import runner_ipc

        job_id = record.get("continuation_job_id")
        if not job_id:
            return False
        token = str(record.get("token") or "")
        stop_value = {"kind": JOB_STOP_ACTION_KIND, "topic_id": ctx.topic_id, "job_id": str(job_id), **({"by": by} if by else {})}
        runner = runner_ipc.runner_for(self.runtime, ctx.state_dir, job_id=job_id, key=f"answer-{token}")
        if runner is not None:
            try:
                runner_ipc.send_inbox(
                    ctx.state_dir, runner,
                    {"kind": "card_action", "event": {"chat_id": chat, "message_id": mid, "event_id": mid,
                                                      "operator_id": operator}, "value": stop_value},
                    mid or f"stop-auto-{token}",
                )
                return True
            except OSError as exc:
                self.runtime.log(f"night auto-advance stop forward failed job=#{job_id}: {exc}")
        return bool(self.cancel_reply_job_from_card(ctx, stop_value, chat, mid, operator=operator))

    def stop_auto(self, ctx, chat, token, mid, operator, by=""):
        """停下来 of a card that went on by itself, on its card or the page: marked stopped (app/questions/questions.py
        ``mark_night_auto_stopped``, ValueError for a card that did not go on by itself) and its turn stopped. The record."""
        record = self.questions.mark_night_auto_stopped(ctx, chat, token, mid)
        self.stop_auto_continuation(ctx, chat, record, mid, operator, by)
        return record

    def override_auto(self, ctx, chat, token, mid, operator, by=""):
        """改选 of a card that went on by itself, on its card or the page: its pick taken back with a new card that waits for the
        owner (app/questions/questions.py ``open_night_auto_override``) and its turn stopped. (record, the new card's record; None
        when it was chosen again before)."""
        record, replacement = self.questions.open_night_auto_override(ctx, chat, token, mid)
        self.stop_auto_continuation(ctx, chat, record, mid, operator, by)
        return record, replacement

    def auto_advance_action(self, ctx, event):
        """停下来 / 改选 on a question card settled by night auto-advance."""
        from covey.cards.question_cards import OVERRIDE_AUTO_KIND, STOP_AUTO_KIND

        raw = action_value(event)
        kind = raw.get("kind")
        if raw.get("topic_id") != ctx.topic_id:
            raise ValueError("操作不属于当前话题")
        chat = event.get("chat_id", "")
        token = str(raw.get("token") or "")
        mid = str(event.get("event_id") or "")
        if not mid:
            mid = str(event.get("message_id") or "")
        operator = str(event.get("operator_id") or "")
        if kind == STOP_AUTO_KIND:
            self.stop_auto(ctx, chat, token, mid, operator)
            return True
        if kind == OVERRIDE_AUTO_KIND:
            self.override_auto(ctx, chat, token, mid, operator)
            return True
        return False

    def cancel_reply_job_from_card(
        self,
        ctx: BridgeContext,
        action: dict[str, str],
        chat_id: str,
        message_id: str,
        others: int = 0,
        operator: str = "",
        queued_only: bool = False,
    ) -> bool:
        """The stop of a task by its card or a stop word. ``others``: how many other tracks of the butler are still
        going (多路并行, app/butler/butler_tracks.py), said at the end of the text reply; 0 says nothing of it. An action ``by``
        RECALLED is the owner's recall of the task's message (app/steer/source_watch.py): the card says so, and no text reply
        goes out (it would quote a message that is gone). ``operator``: the open_id of who clicked, '' for a stop of no
        click; the record says whose stop it was (``stopper``). ``queued_only``: only cancel an unstarted queued job,
        returning False without touching it if it has already started or cannot be found."""
        also = f"还有 {others} 件事在做。" if others > 0 else ""
        recalled = action.get("by") == RECALLED
        # The page's stop (app/web/web_ops.py Ops.stop) and a project card's stop (app/project/project_clicks.py
        # stop_project/stop_lead_turn) each send their own receipt: no extra card-less text reply here.
        quiet = recalled or action.get("by") in ("web", "project")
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
            return not queued_only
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
            return not queued_only
        ctx = context_for_job(ctx, job)
        if job.cancel_event.is_set() and quiet:
            return bool(getattr(job, "cancelled_before_start", False)) if queued_only else True
        if job.cancel_event.is_set() and getattr(job.progress, "stop_shown", False):
            # Its card says 正在停止 (Cards.show_stopping): no words beside it.
            self.runtime.log(f"job stop again job=#{job.job_id}: its card says it is stopping")
            return True
        if job.cancel_event.is_set():
            self.messenger.reply(
                ctx,
                chat_id,
                f"任务 #{job.job_id} 已经在停了。",
                self.voice.key("job-stop-duplicate", message_id),
                voice=self.voice,
            )
            return True
        if queued_only and job.execution_started:
            return False
        if others > 0:
            # A task with a card gets no text reply: its stopped text says it (app/turns/worker.py ``_others_note``).
            job.stop_others = others
        if not queued_only and not job.execution_started:
            # A queued card leaves streaming before anything writes it (its cancelled state's repaint does, below).
            self.cards.leave_streaming(ctx, job)
        with job.execution_lock:
            queued_cancel = not job.execution_started
            if queued_only and not queued_cancel:
                return False
            if queued_cancel:
                job.cancelled_before_start = True
            job.cancel_event.set()
        if queued_cancel:
            if queued_only:
                self.cards.leave_streaming(ctx, job)
            # Who took it out of the queue, kept as a running one's stop is (T990: a lead's or 代答's was read as the owner's).
            job.cancel_requested_by, job.cancel_requested_by_id = self.stopper(action, operator)
            job.cancel_why = action.get("why", "")  # The lead's or the butler's why (core/jobs.py parse_job_stop_action_value).
            self.record_job_state(ctx, job, "cancelled", RECALLED_QUEUED if recalled else "已取消排队，未执行")
            self.close_unstarted_job(ctx, job, "已停止 · 你撤回了原消息" if recalled else "已停止 · 没开始就撤下了",
                                     "你撤回了这条消息，它不会执行；其他任务继续。" if recalled else "本条消息不会执行；其他任务继续。",
                                     self.voice.key("cancel-queued", message_id))
            butler_reactions.unqueue(self.messenger, ctx.state_dir, ctx.profile, job, self.runtime.log)
            if quiet:
                self.runtime.log(f"job cancelled {'for its recalled message' if recalled else 'from the page'} job=#{job.job_id}")
                return True
            if not getattr(job.progress, "stop_shown", False):  # Its card says it, the other tracks too (close_unstarted_job).
                bg_note = bg_commands.remaining_stop_note(ctx.state_dir, job.topic_id) if owner_stopped(job) else ""
                self.messenger.reply(ctx, chat_id, f"已撤下排着的 #{job.job_id}{stopped_brief(job)}，其他任务照常。{also}{guessed_note(action)}{bg_note}",
                                     self.voice.key("cancel-queued-ack", message_id), voice=self.voice)
            return True
        hard_stop_later(job, self.runtime.log)  # Before any record or card write: those may wait on the disk.
        job.cancel_requested_at = utc_now_iso()
        job.cancel_requested_by, job.cancel_requested_by_id = self.stopper(action, operator)
        job.cancel_why = action.get("why", "")  # Its stop's status line says it (app/turns/worker.py, core/turn_words.py stop_line).
        # What the user looks at changes first: the status line and the buttons at the top of the card.
        shown = bool(job.progress) and self.cards.show_stopping(ctx, job)
        self.record_job_state(ctx, job, "cancel_requested", "原消息已撤回，停止任务" if recalled else "用户点击卡片停止按钮")
        if job.progress:
            if not shown:  # A card without the status line (or a failed write) says it in its body.
                content = self.cards.render_stream_status(job, "正在停…", ["收到停止，正在停下后台的任务。"])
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
            bg_note = (bg_commands.remaining_stop_note(
                ctx.state_dir, job.topic_id, topic_repos.task_dir_of(ctx.state_dir, job))
                if owner_stopped(job) else "")
            self.messenger.reply(
                ctx,
                chat_id,
                f"正在停 #{job.job_id}{stopped_brief(job)}，马上就停。{also}{guessed_note(action)}{bg_note}",
                self.voice.key("job-stop", message_id),
                voice=self.voice,
            )
        self.runtime.log(f"job stop requested job=#{job.job_id} message_id={job.message_id}")
        return True

    def close_unstarted_job(self, ctx: BridgeContext, job: ReplyJob, status: str, line: str, key: str) -> None:
        """Finish the card of a queued job that will never run and drop its registration: its streaming off first, as
        a stop's first write (Cards.leave_streaming), then its top, body and controls. The body says how many other
        tracks of the butler's go on (``stop_others``), as a stopped turn's text does; once the top or the body took it,
        the card says it all (``stop_shown``) and the stop needs no words beside it."""
        if job.progress:
            others = getattr(job, "stop_others", 0)
            if isinstance(others, int) and others > 0:
                line += f"还有 {others} 件事在做。"  # As app/turns/worker.py _others_note says it.
            if owner_stopped(job):
                line += bg_commands.remaining_stop_note(ctx.state_dir, job.topic_id)
            self.cards.leave_streaming(ctx, job)
            shown = self.cards.show_outcome(ctx, job, status, stopped=True)  # The top first, with the buttons' removal.
            shown = self.cards.update_job_streaming_reply(ctx, job, self.cards.render_stream_status(job, status, [line]),
                force=True, idempotency_prefix=key, allow_replacement=False) or shown
            job.progress.stop_shown = shown
            self.steering.close_task_controls(ctx, job)
            self.cards.close_streaming_reply(ctx, job.progress)
        self.runtime.unregister_reply_job(job)

    def retry_topic(self, ctx: BridgeContext, chat_id: str, message_id: str, *, job_id: int | None = None,
                    automatic: int = 0, operator_id: str = "") -> str:
        """检查并继续 on the topic's failed task (``job_id``); ``automatic``: the n-th automatic retry
        of the kind the task's record schedules (app/turns/auto_retry.py), 0 for a click."""
        with topic_lock(ctx):  # One retry at a time; its Feishu calls delay only this topic.
            return self._retry_topic(ctx, chat_id, message_id, job_id=job_id, automatic=automatic,
                                     operator_id=operator_id)

    def _retry_topic(self, ctx: BridgeContext, chat_id: str, message_id: str, *, job_id: int | None = None,
                     automatic: int = 0, operator_id: str = "") -> str:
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
            except Exception:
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
        return self.requeue(ctx, chat_id, message_id, record, automatic=automatic, operator_id=operator_id)

    def dead_subagents(self, ctx, record):
        """{"subagents": ...} of a failed or interrupted turn's subagents (app/turns/subagent_recovery.py), {} for none."""
        found = subagent_recovery.collect(self.harness, ctx, record)
        return {"subagents": found} if found else {}

    def requeue(self, ctx, chat_id, message_id, record, *, automatic=0, fallback=None, operator_id="",
                model_override=None, queued_note="", moved_note=""):
        """Queue the recorded task again with its recorded model settings, under the topic's
        current binding (a click on a stale card was refused before this). ``fallback``: a retry after a safety
        refusal (app/turns/policy_retry.py; {"of", "category", "model", "name"}): the same request on that model, as a new
        turn, not 检查并继续: no recovery context, the refused turn left out of the recent conversation.
        ``model_override``: optional ``(model, effort)`` used by scheduler failover and the 备用池 (app/turns/worker_failover.py)
        when re-enqueueing on the backup model: no older model's retry after a refusal goes on there, nor another
        Harness's work mode. ``moved_note``: how the failed task's card says its task went on (``recovery_card``'s
        ``moved``), when not a retry after a refusal's."""
        self.runtime.refuse_new_job()  # Not in a task runner (its retries are bot_only): before anything is written.
        history = recent_history(ctx.history_path)
        kind = auto_retry.kind_of(record) if automatic else ""
        # A turn moved to a backup model starts a chain of automatic retries of its own (its route's limits are its own).
        counts = auto_retry.chain_counts(record, 0 if model_override is not None else automatic)
        try:
            if model_override is not None:
                model, effort = str(model_override[0] or ""), str(model_override[1] or "")
            else:
                model, effort = strict_recorded_model_settings(record, native_default_model=self.harness.spec.native_default_model)
            if fallback:
                model = fallback["model"]
                history = [row for row in history if row.get("message_id") != record.get("message_id")
                           and not (row.get("role") == "assistant" and row.get("content") == record.get("final_text"))]
            model, effort = self.models.effort_preset(ctx, model, effort)
        except ValueError as exc:
            return "无法重试：" + str(exc)
        # Another Harness's work mode means nothing here (a move to a backup model on another Harness).
        mode = recorded_work_mode(record) if record.get("backend") in (None, "", self.harness.spec.name) else ""
        job = ReplyJob(job_id=self.runtime.jobs.next_id(), user_text=str(record.get("user_text") or ""),
                       model=model, effort=effort, model_settings_snapshot=True, work_mode=mode,
                       prompt_text=str(record.get("prompt_text") or "") or None,
                       recovery_context=None if fallback else {
                           "previous_status":record.get("status"),"previous_result":record.get("final_text"),
                           "checkpoint":read_checkpoint(Path(record["checkpoint_path"])) if record.get("checkpoint_path") else (record.get("recovery_context") or {}).get("checkpoint", {}),
                           "workdir":record.get("workdir"),
                           **self.dead_subagents(ctx, record)},
                       chat_id=chat_id, message_id=message_id, timeout=ctx.timeout,
                       topic_id=ctx.topic_id, reply_to_message_id=ctx.reply_to_message_id,
                       workspace_name=ctx.workspace_name, workdir=ctx.workdir, history_path=ctx.history_path,
                       session_path=ctx.session_path, sessions_dir=ctx.sessions_dir, history_snapshot=history,
                       recent_questions=recent_user_questions(history, str(record.get("user_text") or "")),
                       # The same request, whoever clicked: still the task of whoever sent it (app/access.py owner_turn).
                       sender_id=str(record.get("sender_id") or ""),
                       **{name: counts[name] for name in auto_retry.INIT_COUNTS})
        for name in set(counts) - set(auto_retry.INIT_COUNTS):
            setattr(job, name, counts[name])
        carry_device(job, ctx)
        for ch_field in ("reply_channel", "reply_account", "reply_chat_id", "reply_peer_id", "raw_message_id"):
            if record.get(ch_field):
                setattr(job, ch_field, str(record[ch_field]))
        ext_meta = external_session_meta(ctx.state_dir, job, ctx, self.runtime)
        if ext_meta:
            if not job.reply_channel and ext_meta.get("channel"):
                job.reply_channel = str(ext_meta["channel"])
            if not job.reply_account and ext_meta.get("account_id"):
                job.reply_account = str(ext_meta["account_id"])
            if not job.reply_chat_id and ext_meta.get("chat_id"):
                job.reply_chat_id = str(ext_meta["chat_id"])
            if not job.reply_peer_id and ext_meta.get("raw_peer_id"):
                job.reply_peer_id = str(ext_meta["raw_peer_id"])
            if not job.raw_message_id and ext_meta.get("source_raw_message_id"):
                job.raw_message_id = str(ext_meta["source_raw_message_id"])
        if record.get(turn_source.FIELD):
            # The same turn again keeps where it came from (a 协作 continuation stays one: its words are not the owner's).
            job.turn_source = dict(record[turn_source.FIELD])
        if fallback:
            job.policy_retry = {name: fallback[name] for name in ("of", "category", "model")}
        elif record.get("policy_retry") and model_override is None:
            # A continuation of such a retry (检查并继续, an automatic retry): still on its older model, its subagents
            # too, and never retried after a refusal (app/turns/policy_retry.py eligible).
            job.policy_retry = dict(record["policy_retry"])
        moved = retried_line(fallback["category"], fallback["name"]) if fallback else str(moved_note or "")
        queued = str(queued_note or "") or moved or (auto_retry.queued_line(kind, automatic) if automatic else "重试已入队")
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
        with LOCK:
            self.runtime.jobs.register(job)  # Idle maintenance sees it before its card is sent.
        access = getattr(self.runtime, "access", None)
        no_feishu_card = bool(is_external_channel(job, ctx)) or (
            access is not None and not access.feishu_deliverable(chat_id)
        )
        recorded = False
        try:
            job.progress = None if (quiet or no_feishu_card) else self.cards.create_streaming_reply(
                ctx, job, self.cards.render_stream_status(job, queued))
            # Read now: later calls on this thread replace the failure (app/submission.py says it the same way).
            card_notice = card_failure_notice(job) if not (quiet or no_feishu_card) and not job.progress and self.cards.streaming else ""
            self.record_job_state(ctx, job, "queued", queued, retry_of=record["key"],
                                  **({"reaction_message": job.reaction_message} if quiet else {}),
                                  **{name: count for name, count in counts.items() if count})
            recorded = True
            self.runtime.enqueue_reply_job(job, self.harness.name)
        except BaseException as exc:
            self.runtime.unregister_reply_job(job)
            if recorded and isinstance(exc, Exception):
                self.not_queued(ctx, job, exc)  # Its record does not stay queued with nothing to run it.
            raise
        retried_at = time.time()
        by = "" if (automatic or fallback) else by_line.line(ctx.state_dir, chat_id, operator_id, retried_at)
        upsert_job_record(ctx.state_dir, record["key"], retried_by=job.message_id,
                          **({} if (automatic or fallback) else {"retried_by_id": operator_id, "retried_at": retried_at}))
        if not no_feishu_card:
            if quiet:
                butler_reactions.start(self.messenger, ctx.state_dir, ctx.profile, job, self.runtime.log, again=True)
            elif job.top_message:
                butler_reactions.top_queued(self.messenger, ctx.profile, job, self.runtime.log, again=True)
            self.cards.replace_record_card(ctx, record, self.asked_card(ctx, record, recovery_card(
                record, state_dir=ctx.state_dir, moved_to=job.job_id, automatic=kind, moved=moved, by=by)))
        queued_line = f"本话题任务已重新入队，任务 #{job.job_id}。"
        if by:
            queued_line = f"{queued_line}\n{by}"
        return f"{queued_line}\n{card_notice}" if card_notice else queued_line
