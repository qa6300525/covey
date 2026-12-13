"""Submitting a topic's message as a job; a topic without a workspace waits for its launch card, but a group's starts at
once with what the card would preselect (app/launch/launch_submit.py start_at_once)."""

from __future__ import annotations

import dataclasses
import functools
import re
import threading
import time
from pathlib import Path
from typing import Any

from covey.core import gates
from covey.core import agent_command, background, devices, failure, home, placement, timing, turn_source, web_sync
from covey.core.channel_ids import is_owner_direct_message_id
from covey.core.jobs import BridgeReplyJob, carry_device, find_job_record
from covey.core.message_ref import is_feishu_message_id
from covey.core.metrics import mark, run_start, took_text
from covey.core.model_settings import recorded_model_settings, recorded_work_mode
from covey.core.deliveries import topic_steer
from covey.core.providers import provider_of
from covey.cards.review import recent_user_questions, render_stream_status
from covey.cards.streaming import steer_label
from covey.core.scheduler import (ANSWER_PREFIX, is_answer_continuation, keeps_slot, room_for, topic_limit,
                                  topic_waiting_for_question, worker_limit)
from covey.core.butler import HOLD_STATUS, is_butler_root_or_track, traits_of
from covey.core.state import read_object, write_json
from covey.core.turn_words import BOARD
from covey.core.history_storage import recent_history
from covey.core.topics import (START_AT_ONCE, bind_topic, label_title, proxy_topic, read_topic, rootless_context, topic_label,
                               workspace_locked)
from covey.core.locks import LOCK, topic_lock
from covey.core.workspaces import load_config, resolve_selection, topic_context, touch_workspace
from covey.app import butler_reactions, launch_models
from covey.app.butler import relay_stops
from covey.app.card_actions import action_value
from covey.app.card_lanes import after_ack
from covey.app.runtime import job_stage
from covey.cards.recovery import DIAGNOSE_KIND, SPLIT_KIND
from covey.app.turns.runner_spawn import prestart_runner
from covey.app.clicks.task_card import card_failure_notice
from covey.app.launch.launch import WAITING_STATUS, publish_launch_cards
from covey.app.launch.launch_submit import launch_in_progress, start_at_once


_CATALOG_LOCK = threading.Lock()
_CATALOG_CACHE: dict[Path, tuple[tuple[int, int], dict[str, Any]]] = {}


def _cached_model_label(state_dir: Path | None, harness: Any, model: str) -> str:
    """Format ``model`` from its own Harness's cached catalog without scanning every Harness's menu."""
    spec = getattr(harness, "spec", None)
    harness_name = str(getattr(spec, "name", "") or "")
    title = str(getattr(spec, "title", "") or "")
    model = str(model or "").strip()
    if not state_dir or not harness_name or not title or not model:
        return ""
    path = Path(state_dir) / "launch-models" / f"{harness_name}.json"
    try:
        st = path.stat()
    except OSError:
        return ""
    stamp = (st.st_mtime_ns, st.st_size)
    with _CATALOG_LOCK:
        cached = _CATALOG_CACHE.get(path)
    if cached is not None and cached[0] == stamp:
        rows = cached[1]
    else:
        raw = read_object(path)
        rows = raw.get("models") if isinstance(raw, dict) and isinstance(raw.get("models"), dict) else {}
        with _CATALOG_LOCK:
            if len(_CATALOG_CACHE) > 32:
                _CATALOG_CACHE.clear()
            _CATALOG_CACHE[path] = (stamp, rows)
    bare = re.sub(r"\[[^\]]*\]$", "", model)
    row = rows[model] if model in rows else rows.get(bare)
    if not isinstance(row, dict):
        row = next(
            (entry for entry in rows.values()
             if isinstance(entry, dict) and isinstance(entry.get("family"), dict) and model in entry["family"].values()),
            None,
        )
    if not isinstance(row, dict):
        return ""
    display = str(row.get("display_name") or "").strip()
    if not display:
        return ""
    display = launch_models.gateway_free(display)
    provider = provider_of(harness_name, model)
    if harness_name == "claude":
        display = display.removeprefix("Claude ")
    elif harness_name in ("codex", "dsh") or (provider is not None and provider.prefix):
        display = launch_models.readable_name(bare.rsplit("/", 1)[-1], display)
    source = {"source": provider.name} if provider and provider.name else {}
    return launch_models.model_label(title, {"display_name": display, **source})


def steers_on_arrival(job, ahead) -> bool:
    """Whether ``job``, a topic's message just queued behind ``ahead`` (the topic's tasks before it), goes at once into
    the task it is bound to (``steer_target_job_id``, the last of them), as a click on its queued card's 补充 sends it
    (app/steer/steering.py steer_on_arrival): the switch is on (``topic_steer``), the Harness takes supplements (not dsh),
    the topic is not the butler's family (its supplements have no receipt card and go their own way, app/butler/butler.py
    supplement) and that task has started. One waiting for an answer, closing or ended is tried too: it takes nothing,
    and the card says why."""
    target = ahead[-1] if ahead else None
    return (target is not None and target.job_id == job.steer_target_job_id and topic_steer()
            and gates.allows(job.harness_capabilities, gates.STEER)
            and not traits_of(job).lists_supplements and job_stage(target) != "queued")


def starts_unasked(ctx) -> bool:
    """Whether ctx's topic starts with no launch card whatever its chat: a 直答话题 (core/agent_command.py), or one an
    extension marked so (core/topics.py set_start_at_once). False when its topic.json cannot be read."""
    if agent_command.answer_only(ctx.state_dir, ctx.topic_id):
        return True
    try:
        return read_topic(ctx).get(START_AT_ONCE) is True
    except (OSError, ValueError, AttributeError):
        return False


# 追问只发答案卡 (docs/cards.md): a topic's follow-up holds its task card back this many seconds at most (``quick_hold``).
QUICK_SECONDS = 10


def quick_seconds(environ=None) -> int:
    """How long a topic's follow-up holds its task card back (``quick_hold``)."""
    return QUICK_SECONDS


def follow_up(job) -> bool:
    """Whether ``job`` follows a turn of its topic that answered: its history (as read when it was queued, back to the
    topic's last reset) has an answer in it. A topic's first message is no follow-up."""
    return any(isinstance(row, dict) and row.get("role") == "assistant" for row in job.history_snapshot or ())


def quick_hold(ctx, job) -> int:
    """How many seconds ``job``, a message the owner sent in a topic's thread (or on the web page) that starts at once, holds its task card
    back (``quick_seconds``; app/clicks/cards.py Cards.reveal sends it once the turn has run them, made its first step or
    asks, app/turns/worker.py only its answer card when it answered before): a follow-up (``follow_up``) in a topic's own
    turn (core/placement.py TOPIC_ROLE, MEMBER_ROLE) whose answer goes on its own in its thread, not a 代答 topic's.
    0 for any other: its card at once."""
    seconds = quick_seconds()
    # The owner's words: a Feishu message (om_), or the web page's (web-<op_id>, core/web_sync.py PREFIX): its card from the task
    # runner too, so the page's say is acknowledged without waiting for the card's create and send (2026-11-25 T765, about 1 s).
    if (not seconds or not is_owner_direct_message_id(job.message_id) or not follow_up(job)
            or proxy_topic(ctx)):
        return 0
    try:
        where = placement.plan(ctx.state_dir, job)
    except Exception:  # noqa: BLE001 - its card at once, as before
        return 0
    if where.role not in (placement.TOPIC_ROLE, placement.MEMBER_ROLE) or where.row.answer != placement.THREAD:
        return 0
    return seconds


# Words from the web page whose turn starts at once and is no follow-up (a launch's first turn, a say to a topic that has not
# answered yet): its task card is held back this long, i.e. its task runner sends it as the turn starts (``web_hold``).
WEB_HOLD = 0.01


def web_hold(ctx, job) -> float:
    """How long the task card of ``job``, words from the web page (core/web_sync.py ``is_web_message``) that start at once, is held
    back: a follow-up's ``quick_hold``; else WEB_HOLD, so its task runner sends the card as the turn starts (app/clicks/cards.py
    Cards.reveal) and the page's operation is acknowledged without waiting for a card's create and send (2026-12-01 T1083: 1-2 s of
    a say's and a launch's run). 0, its card now as before, for words of Feishu, with COVEY_QUICK_ANSWER_SECONDS=0 (every turn's card
    at once), and for a turn not in a topic's own thread or a 代答 topic's (``quick_hold``'s reading of where it goes)."""
    if not web_sync.is_web_message(job.message_id):
        return 0
    held = quick_hold(ctx, job)
    if held or not quick_seconds() or proxy_topic(ctx):
        return held
    try:
        where = placement.plan(ctx.state_dir, job)
    except Exception:  # noqa: BLE001 - its card at once, as before
        return 0
    if where.role not in (placement.TOPIC_ROLE, placement.MEMBER_ROLE) or where.row.answer != placement.THREAD:
        return 0
    return WEB_HOLD


HOLDING_SHOWN = 5  # How many of the topics that hold the slots a full house's line names (``holding_words``).


def holding_words(state_dir, holding, board=False) -> str:
    """A full house's line (F-B8): which topics hold the slots, their T numbers (the butler's and unnumbered ones counted),
    and, in the chat the 看板 is in (``board``), where to see what they do; '' when none is known."""
    if not holding:
        return ""
    labels = [topic_label(state_dir, topic) for _, topic in holding]
    named = [label for label in labels if label]
    parts = (["、".join(named[:HOLDING_SHOWN]) + (f" 等 {len(named)} 个话题" if len(named) > HOLDING_SHOWN else "")]
             if named else [])
    if len(labels) > len(named):
        parts.append(f"管家或负责人的 {len(labels) - len(named)} 件")  # Their topics have no T number.
    return f"占着位子的：{'，'.join(parts)}。有一个做完，我就开始这条" + ("；要看它们在做什么，去看板。" if board else "。")


def capacity_words(job) -> int:
    """How many tasks the card and the reply say may run at once for ``job``: the limit for the butler's and the leads' turns,
    the ordinary topics' share of it for any other (core/scheduler.py topic_limit)."""
    limit = worker_limit()
    return limit if keeps_slot(job) else topic_limit(limit)


def queued_line(job) -> str:
    """The status line of a topic's queued card with a task before it (docs/ui.md 5.2: the status line is the
    conclusion): where its message goes. '' with none before it (等待处理). On the card as ``queued_status``."""
    target = job.steer_target_job_id
    return f"这句话会在 #{target} 结束后单独执行" if target else ""


def queued_status(job) -> str:
    """``queued_line`` as its card's status line: its state, 排队, beside the task card's title, where its message goes
    under the row (T995: the sentence beside the title squeezed it to a character a line on a phone). ''
    with none before it."""
    line = queued_line(job)
    return f"{BOARD['queued']} · {line}" if line else ""


def queue_hint(job):
    """What a queued card says its message waits for and what its buttons do. The butler's slim card keeps its words
    (its 补充 stays 补充, cards/streaming.py steer_label)."""
    if gates.allows(job.harness_capabilities, gates.STEER):
        target = job.steer_target_job_id
        if target and not traits_of(job).slim_card:
            return f"点“{steer_label(job)}”，这句话马上交给 #{target}，不再单独做；点“停止”撤下这条。"
        if target:
            return (f"这条还没开始。点“现在补给 #{target}”打开补充表单（已填好这条，可改），提交后交给 #{target}，"
                    "这条不再单独做；点“停止”撤下这条。")
        return "这条消息还没交给在做的任务。点这张卡上的“补充”直接交过去；点“停止”撤下这条。"
    return "这条消息排在前面的任务后面；点这张卡上的“停止”撤下它。"


def started_at(record):
    """When the task of ``record`` began to run: core/metrics.py run_start, the start of the task card's 已运行 and
    用时; None before it started."""
    return run_start(record.get("timings"))


def queue_status(state_dir, ahead, now=None):
    """A queued card's stage: how many of the topic's tasks are before it and, for the one running, how long it
    has run as the card is drawn and when it began (repo review U3: the owner stopped tasks that had run 85
    minutes to 6 hours to get a message in, and the card did not say how long they had run)."""
    running = next((job for job in ahead if job.execution_started), None)
    began = None
    if running is not None:
        # The saved record has what the task runner marked; this process's job what it marked itself (a record
        # saved at queueing knows only ``queued``). One start from both, as the running card's 已运行 counts.
        record = find_job_record(state_dir, running.message_id) or {}
        saved = record.get("timings") if isinstance(record.get("timings"), dict) else {}
        own = running.timings if isinstance(getattr(running, "timings", None), dict) else {}
        began = started_at({"timings": {**own, **saved}})
    if len(ahead) == 1:
        line = f"排队 · 排在 #{ahead[0].job_id} 后面"
    else:
        line = f"排队 · 这个话题前面还有 {len(ahead)} 件"
    if began is not None:
        took = took_text(max(0, (time.time() if now is None else now) - began))
        line += f" · #{running.job_id} 已运行 {took}（{time.strftime('%H:%M', time.localtime(began))} 开始）"
    return line



class HarnessChanged(ValueError):
    """The topic was bound to another Harness (换配置 or the launch card) after this submission was routed."""


def whose_task(state_dir, topic_id, chat_id) -> str:
    """Whose task a refusal said at the chat's top level was, so it does not stand there unattributed: 管家, 专项「名」负责人,
    or 话题 T12「标题」; "" for a context of no topic."""
    if not topic_id:
        return ""
    if is_butler_root_or_track(topic_id, chat_id):
        return "管家"
    label, title = label_title(state_dir, topic_id)
    if label == "专项":  # A project's lead (core/topics.py label_title): the project's name.
        return f"专项「{title}」负责人" if title else "专项负责人"
    return f"话题 {label}".strip() + (f"「{title}」" if title else "")


class Submission:
    """One Harness's submission of a topic's work: the context of a topic's message, a new job
    from it, and holding that job until its topic has a workspace (the launch card) before it
    is queued behind the topic's earlier jobs.

    - ``harness``: whose jobs, sessions and voice.
    - ``runtime``: the job registry and queue, and the log.
    - ``messenger``: the queued notices.
    - ``cards``: the new job's task card.
    - ``models``: the model and effort a job runs with.
    - ``controls``: an answered task's card is acknowledged when its continuation is queued.
    - ``record_job_state``: the Harness's job-state recorder (late-bound: it sits above).
    - ``topics``: the Bridge's Harnesses, for the launch card (None in an app built alone).
    - ``steering``: a topic's message sent while its task runs goes into it (``steers_on_arrival``,
      app/steer/steering.py steer_on_arrival); None, never.
    """

    def __init__(self, harness, *, runtime, messenger, cards, models, controls, record_job_state, topics,
                 steering=None) -> None:
        self.harness = harness
        self.runtime = runtime
        self.messenger = messenger
        self.voice = harness.voice
        self.cards = cards
        self.models = models
        self.controls = controls
        self.record_job_state = record_job_state
        self.topics = topics
        self.steering = steering

    def event_context(self, ctx, event):
        ctx = self.models.configured_context(ctx)
        # Again inside the topic: its own snapshot overrides the Harness defaults.
        return self.models.configured_context(topic_context(ctx, event, self.harness.store.sessions_dir))

    def rootless_context(self, ctx, topic):
        """``event_context`` of a topic no message addresses (a project's lead, the butler's; core/topics.py
        rootless_context), from its topic.json ``topic``."""
        ctx = self.models.configured_context(ctx)
        return self.models.configured_context(rootless_context(ctx, topic, self.harness.store.sessions_dir))

    # A follow-up (看原因, 拆小再试) of a task the topic already ran (``follow_up_job``): not queued again.
    FOLLOWED_AGAIN = {failure.DIAGNOSE: "这一轮已经看过原因（任务 #{}），不再重开；要再看，直接在话题里说。",
                      failure.SPLIT: "这一轮已经拆小再试过（任务 #{}），不再重开；要再试，直接在话题里说。"}

    def follow_up(self, ctx, event):
        """看原因 and 拆小再试 on a task card that did not succeed (core/failure.py actions): a turn of their own in the
        topic, queued as a message of the owner's would be, after the click is acknowledged; the card's row of buttons then
        says what was started (``show_follow_up``)."""
        raw = action_value(event)
        name = {DIAGNOSE_KIND: failure.DIAGNOSE, SPLIT_KIND: failure.SPLIT}.get(raw.get("kind"))
        if not name or not ctx.topic_id or raw.get("topic_id") != ctx.topic_id:
            return True
        chat_id = str(event.get("chat_id") or "")
        event_id = str(event.get("event_id") or event.get("message_id") or "")
        try:
            job_id = int(raw.get("job_id") or 0)
        except (ValueError, TypeError):
            return True

        def run():
            text, started = self.follow_up_job(ctx, chat_id, event_id, job_id, name)
            if text:
                self.messenger.reply(ctx, chat_id, text, self.voice.key("follow-up", event_id), voice=self.voice)
            elif started is not None:
                self.show_follow_up(ctx, chat_id, job_id, name, started)
        if raw.get(relay_stops.RELAY):
            # On a stopped relay at the top level: the same follow-up, then its card redrawn in place (app/butler/relay_stops.py).
            after_ack(lambda: relay_stops.clicked(self, ctx, event, raw,
                                                  lambda: self.follow_up_job(ctx, chat_id, event_id, job_id, name)))
        else:
            after_ack(run)
        return True

    def queue_follow_up(self, ctx, chat_id, message_id, job_id, name):
        """Queue the follow-up ``name`` of task #``job_id``; what to tell the owner when it was not queued, else ""."""
        return self.follow_up_job(ctx, chat_id, message_id, job_id, name)[0]

    def follow_up_job(self, ctx, chat_id, message_id, job_id, name):
        """``queue_follow_up``'s words, and the job id of the follow-up it queued (None when it queued none: refused, or the
        submission said why in the topic itself). Once a task: a follow-up ``name`` of it the topic has a task of already (its
        words, ``failure.follow_up``'s) is not queued again (FOLLOWED_AGAIN), whatever copy of the card was clicked."""
        if self.runtime.jobs.topic_jobs(ctx.topic_id, chat_id):
            return "本话题还有运行或排队的任务，完成或停止后再点。", None
        records = self.harness.topic_records(ctx, chat_id)
        record = next((r for r in records if r.get("job_id") == job_id), None)
        view = failure.failure_view(record) if record else None
        if view is None or name not in view["actions"]:
            return "这个任务现在没有这一步可做。", None
        content, prompt = failure.follow_up(name, record, view)
        earlier = next((r for r in records if r.get("user_text") == content and r.get("job_id") != job_id), None)
        if earlier is not None:
            return Submission.FOLLOWED_AGAIN[name].format(earlier.get("job_id") or "?"), None
        # Still the task of whoever sent its message (app/access.py owner_turn), whoever clicked.
        job = self.enqueue_chat_job(ctx, content, chat_id, message_id, prompt_content=prompt,
                                    sender_id=str(record.get("sender_id") or ""))
        return "", (getattr(job, "job_id", None) if job is not None else None)

    def show_follow_up(self, ctx, chat_id, job_id, name, started):
        """Task #``job_id``'s card once a click on it queued its follow-up ``name`` as task #``started``: its row of buttons
        (cards/recovery.py result_actions) becomes one grey line of what was started and when (``follow_up_line``), as a
        stopped relay's area does (app/butler/relay_stops.py STARTED), so the card no longer offers it. Never raises: the
        follow-up is queued whatever its card says."""
        from covey.cards.recovery import follow_up_line

        try:
            record = next((r for r in self.harness.topic_records(ctx, chat_id) if r.get("job_id") == job_id), None)
            if not (record and record.get("card_id")):
                return
            line = follow_up_line(f"↪ {relay_stops.STARTED[name]} · 任务 #{started} · {failure.clock(time.time())}")
            if not self.cards.update_record_elements(ctx, record, [line]):
                self.runtime.log(f"follow-up line not written on the card of job #{job_id}")
        except Exception as exc:  # noqa: BLE001 - the follow-up is queued; its card keeps the buttons
            self.runtime.log(f"follow-up line not written on the card of job #{job_id}: {type(exc).__name__}")

    def submit_topic_job(self, ctx, job, *, steer=False):
        """Decide and register under LOCK; the cards and notices after it, in this topic's order. ``steer``: a
        topic's message, which goes into the task before it when it runs (``steers_on_arrival``). The plan."""
        with topic_lock(ctx):
            self._release_waiting(ctx, job.chat_id)  # A started topic's launch messages go first.
            timing.mark("records")
            with LOCK:
                plan = self.reserve_submission(ctx, job, steer=steer)
            timing.mark("reserve")
            self.publish_submission(ctx, job, plan)
        return plan

    def release_waiting(self, ctx, chat_id):
        """Queue the messages that waited for this topic's launch, oldest first: after 开始任务 is
        acknowledged, or at startup when a restart came between the two. How many it queued."""
        with topic_lock(ctx):
            return self._release_waiting(ctx, chat_id)

    def _release_waiting(self, ctx, chat_id):
        """The caller holds the topic lock. Nothing while the topic still waits for its launch card."""
        records = self.harness.topic_records(ctx, chat_id, status="waiting_workspace")
        if not records or not workspace_locked(ctx):
            return 0
        for record in sorted(records, key=lambda r: int(r["job_id"])):
            job = self.job_from_record(ctx, record)
            with LOCK:
                plan = self.reserve_submission(ctx, job)
            self.publish_submission(ctx, job, plan)
        return len(records)

    def reserve_submission(self, ctx, job, *, steer=False):
        """What this submission does, decided under LOCK. A queued job is registered here, so a
        binding switch or idle maintenance sees the topic busy before its card exists. ``steer``: as
        ``submit_topic_job`` says; the plan's ``steer`` is whether it goes into the task before it."""
        self.runtime.refuse_new_job()  # Not in a task runner: before the job is registered or any record written.
        data = read_topic(ctx)
        if data.get('harness_id') != self.harness.spec.name:
            raise HarnessChanged('话题 Harness 已改变，请在当前选择下重新提交')
        current_rev = int(data.get('binding_revision', 1))
        expected_rev = int(ctx.options.get('binding_revision') or getattr(job, 'binding_revision', 0) or 0)
        if expected_rev and expected_rev != current_rev:
            raise HarnessChanged('话题配置已改变，请在当前配置下重新提交')
        job.harness_id = self.harness.spec.name
        job.binding_revision = current_rev
        locked = workspace_locked(ctx)  # Setting harness_locked below does not change it.
        if locked and data.get('harness_locked') is not True:  # Once: no rewrite of topic.json under LOCK per message (T680).
            data['harness_locked'] = True
            write_json(ctx.history_path.parent / 'topic.json', data, ensure_ascii=False)
        if ctx.options.get("workspace_selection") and not locked:
            self.record_job_state(
                ctx, job, "waiting_workspace", WAITING_STATUS, history_snapshot=job.history_snapshot
            )

            return {"wait": "launching" if launch_in_progress(ctx) else "select"}
        after_job_id = 0
        if is_answer_continuation(job):
            token = str(job.message_id or "").removeprefix(ANSWER_PREFIX)
            if len(token) == 16 and all(c in "0123456789abcdef" for c in token):
                raw_jid = read_object(ctx.state_dir / "questions" / f"{token}.json").get("job_id")
                after_job_id = int(raw_jid) if isinstance(raw_jid, int) and raw_jid > 0 else 0
        ahead = self.runtime.jobs.ahead_of(job, after_job_id=after_job_id) if after_job_id else self.runtime.jobs.ahead_of(job)
        if job.steer_target_job_id is None:
            job.steer_target_job_id = ahead[-1].job_id if ahead else 0
        # Full as the scheduler counts it (core/scheduler.py room_for: the butler's and the leads' turns take the reserved slots too).
        limit = worker_limit()
        topics = (self.runtime.jobs.topic_count(), self.runtime.jobs.topic_count(lambda each: not keeps_slot(each)))
        capacity_full = not room_for(job, topics, limit)
        # Who holds the slots this job waits for (F-B8): the topics room_for counted, its own share's for a topic's job.
        holding = (self.runtime.jobs.topics_holding(None if keeps_slot(job) else (lambda each: not keeps_slot(each)))
                   if capacity_full else [])
        from covey.core.harness import backend_capabilities
        job.harness_capabilities = backend_capabilities(self.harness.backend, ctx)
        self.runtime.jobs.register(job)
        return {"ahead": len(ahead), "jobs_ahead": ahead, "capacity_full": capacity_full, "holding": holding,
                # A turn with no task card (core/placement.py Row.task_card NONE: a 直答话题's) has no receipt card for a
                # 补充 either: a message sent while it runs is its next turn.
                "steer": (steer and self.steering is not None and steers_on_arrival(job, ahead)
                          and not placement.cardless(ctx.state_dir, job)),
                "follow_up": steer}

    def board_here(self, chat_id) -> bool:
        """Whether ``chat_id`` is where the 看板 is (access.notify_chat): a reply there may say 去看板."""
        access = getattr(self.runtime, "access", None)
        try:
            return access is not None and chat_id == access.notify_chat()
        except Exception:  # noqa: BLE001 - only the hint is left out
            return False

    def publish_submission(self, ctx, job, plan):
        from covey.app.channels.plain_presenter import (
            PlainPresenter,
            is_external_channel,
            is_isolated_external,
            render_queue_notice,
            resolve_plain_channel,
        )

        access = getattr(self.runtime, "access", None)
        external_channel = is_external_channel(job, ctx)
        web_only = bool(external_channel) or (access is not None and not access.feishu_deliverable(job.chat_id))
        if plan.get("wait") == "launching":
            timing.outcome("launch_waiting")
            if not web_only:
                # The launch already submitted is creating the worktree; it starts this message too.
                self.messenger.reply(ctx, job.chat_id, "独立 worktree 正在创建，本条消息会在任务开始后依次执行。",
                                     self.voice.key("launch-waiting", job.message_id), voice=self.voice)
            return
        if plan.get("wait"):
            # Every new topic starts as its launch card would preselect it, without the card; the launch card is shown
            # only when nothing can be preselected (or an older worktree draft awaits confirmation).
            access = getattr(self.runtime, "access", None)
            if (self.topics is not None and access is not None
                    and (access.starts_at_once(job.chat_id) or starts_unasked(ctx))
                    and start_at_once(self, ctx, job.chat_id, job.message_id)):
                timing.outcome("started_at_once")
                return
            self.selection_card(ctx, job.chat_id, job.message_id)
            return
        ahead, capacity_full = plan["ahead"], plan["capacity_full"]
        full_line = holding_words(ctx.state_dir, plan.get("holding") or (), self.board_here(job.chat_id)) if capacity_full and not ahead else ""
        steering = plan.get("steer", False)  # It goes into the task before it next (Steering.steer_on_arrival).
        held = (getattr(job, "start_held_until", 0) or 0) > time.time()
        waiting_question = (not is_answer_continuation(job)
                            and topic_waiting_for_question(ctx.state_dir, job.chat_id, job.topic_id))
        status = (queue_status(ctx.state_dir, plan.get("jobs_ahead") or []) if plan.get("jobs_ahead")
                  else f"排队 · 这个话题前面还有 {ahead} 件" if ahead
                  else "排队 · 等待问题卡回答后再执行" if waiting_question
                  else f"排队 · 同时在做的已满（最多 {capacity_words(job)} 件）" if capacity_full
                  else HOLD_STATUS if held else "已入队")
        # The status line, the card's first: where the message goes (the butler's slim card takes its own from the body).
        line = queued_status(job) if ahead and not traits_of(job).slim_card else ""
        # A held or question-paused one may wait longer than a prestarted runner waits for its handoff.
        if not ahead and not capacity_full and not held and not waiting_question:
            # It runs next: its task runner starts while its card and record are written (S35).
            prestart_runner(self.runtime, job, ctx)
        recorded = False
        try:
            # A butler turn of the 话题区 layout (core/placement.py Row.quiet): none yet either; its task runner
            # sends it once the turn has run CARD_AFTER seconds (Cards.reveal), the owner's message gets OnIt below.
            # A 协作 ask's (core/turn_source.py own_delivery): never one; its outcome is its collaboration record's.
            job.card_deferred = placement.quiet(ctx.state_dir, job) or not turn_source.behavior(job).own_delivery
            if not job.card_deferred and not ahead and not capacity_full and not held and not waiting_question:
                if plan.get("follow_up"):
                    # A topic's follow-up that starts at once (追问只发答案卡): its card too, for a few seconds (quick_hold).
                    job.card_after = quick_hold(ctx, job)
                elif web_sync.is_web_message(job.message_id):
                    # The page's words that start at once: its task runner sends the card (web_hold), not this, before the ack.
                    job.card_after = web_hold(ctx, job)
                job.card_deferred = job.card_after > 0
            if job.card_deferred:
                # What its card would be drawn with, its answer card's 输入 too (the workspace was "—").
                # Read only this Harness's cached model name rather than synchronously scanning every Harness's catalog;
                # if the card is revealed later, create_streaming_reply fills full card_facts then.
                try:
                    self._deferred_card_facts(ctx, job)
                except Exception as exc:  # noqa: BLE001 - the answer card falls back to the job's own fields
                    self.runtime.log(f"held card facts unavailable job=#{job.job_id}: {type(exc).__name__}")
                timing.mark("facts")
            # Being sent into the task before it, the card says no more than where it waits: its receipt follows.
            # A message that goes into the task before it gets no card (B7): DONE on it says it went in, the task's card
            # says "已补充"; one that did not go in gets its card then (Steering._card_for_unsent), or when it starts.
            job.progress = None if web_only or job.card_deferred or steering else self.cards.create_streaming_reply(
                ctx, job, render_stream_status(job, status, [queue_hint(job)] if ahead and not steering
                                               else [full_line] if full_line else []),
                **({"status": line} if line else {}))
            if steering and not web_only:
                job.card_missing = True
            card_notice = ""
            if not web_only and not job.progress and self.cards.streaming and not job.card_deferred and not steering:
                # Read the failure now: later calls on this thread replace it.
                card_notice = card_failure_notice(job)
            custom_ack = (
                "acknowledge_waiting_answer" in getattr(self.controls, "__dict__", {})
                or not callable(getattr(self.controls, "prepare_waiting_answer", None))
                or not callable(getattr(self.controls, "confirm_waiting_answer", None))
            )
            prepared_answer = None
            answered = None
            if not custom_ack:
                candidate = self.controls.prepare_waiting_answer(ctx, job)
                if isinstance(candidate, dict):
                    prepared_answer = candidate
            # Record whether a QUEUED reaction applies before handoff so the task runner skips listing reactions
            # on direct-start turns that never received QUEUED.
            waits = bool(ahead or capacity_full or held or waiting_question)
            if not web_only and job.card_deferred and placement.marked(ctx.state_dir, job):
                job.queued_reaction = butler_reactions.is_held(placement.owner_message(job))
            elif not web_only and job.top_message:
                job.queued_reaction = bool(waits or steering)
            else:
                job.queued_reaction = False
            # Not its history_snapshot: a restart rebuilds a queued job from queued/<key>.json (S41).
            pending_fields = (
                {"pending_continuation": prepared_answer["record_meta"]}
                if isinstance(prepared_answer, dict) and prepared_answer.get("record_meta")
                else {}
            )
            self.record_job_state(ctx, job, "queued", status, **pending_fields)
            recorded = True
            timing.mark("recorded")
            # Read before it is queued: a task runner may take the job, and its card, at once (S37: the
            # card was gone by the time the answered card was repainted, and a text notice went out).
            carded = web_only or job.progress is not None or job.card_deferred
            self.runtime.enqueue_reply_job(job, self.harness.name)
            timing.outcome("queued_card" if carded else "queued_text")
        except BaseException as exc:
            self.runtime.unregister_reply_job(job)  # Never queued: it must not keep the topic busy.
            if recorded and isinstance(exc, Exception):
                self.controls.not_queued(ctx, job, exc)  # Nor may its record stay queued with nothing to run it.
            raise
        try:
            if custom_ack:
                answered = self.controls.acknowledge_waiting_answer(ctx, job)
            elif prepared_answer is not None:
                answered = self.controls.confirm_waiting_answer(ctx, job, prepared_answer)
        except Exception as exc:  # noqa: BLE001 - job is already durably queued; startup reconciliation finishes the transition
            self.runtime.log(f"confirm waiting answer failed job=#{job.job_id}: {type(exc).__name__}: {str(exc)[:160]}")
        if web_only:
            if external_channel and ahead and not is_isolated_external(self.runtime, job, ctx):
                route = resolve_plain_channel(self.runtime, job, ctx)
                if route is not None:
                    ahead_jobs = plan.get("jobs_ahead") or ()
                    ahead_id = str(ahead_jobs[-1].job_id) if ahead_jobs else ""
                    label = topic_label(ctx.state_dir, job.topic_id) if job.topic_id else ""
                    presenter = getattr(self.runtime, "plain_presenter", None) or PlainPresenter()
                    try:
                        presenter.deliver_text(
                            route[0],
                            route[1],
                            delivery_key=f"queue:{job.message_id}",
                            text=render_queue_notice(ahead_job_id=ahead_id, topic_label=label),
                            kind="note",
                        )
                    except Exception as exc:  # noqa: BLE001 - queue notice is best-effort
                        self.runtime.log(f"plain queue notice failed job=#{job.job_id}: {type(exc).__name__}")
            return
        if answered is not None:
            # The answered task's card, once the continuation is queued, beside what its caller does next: the
            # answer's question card waited 470 ms for it (S48). Writes to one card still go one at a time.
            repaint = timing.carry(functools.partial(self._repaint_answered, answered), "answered")
            try:
                background.start(background.CARD_UPDATES, repaint)
            except RuntimeError:  # No thread to spare: here, as before.
                timing.drop(repaint)
                self._repaint_answered(answered)
        if job.card_deferred:
            butler_reactions.start(self.messenger, ctx.state_dir, ctx.profile, job, self.runtime.log)
        if job.top_message and not steering:
            # A message quoted from outside its topic's thread (引用直达): its card is in that thread, so the message says
            # it is queued: OnIt, or 排队中 while tasks of its topic or a full house are before it. One being sent into
            # the task before it says what became of it instead (Steering.steer_queued_job).
            butler_reactions.top_queued(self.messenger, ctx.profile, job, self.runtime.log, waits=waits)
        elif job.top_message and steering:
            butler_reactions.cancel_early(self.messenger, getattr(ctx, "profile", None), job.top_message, self.runtime.log)
        if carded:
            return  # The queued card says all of it and changes with the message; no second notice.
        if steering:
            return  # What became of it is said next (Steering.steer_queued_job), not that it is queued.
        reply_to = str(getattr(ctx, "reply_to_message_id", "") or getattr(job, "reply_to_message_id", "") or "")
        if not reply_to.startswith("om_"):
            from covey.app import lane_routing
            if lane_routing.should_suppress_dm(ctx.state_dir, job):
                return
        if card_notice:
            # The card should exist: say it is missing and what that costs, not just "queued".
            notice = card_notice
            if ahead:
                notice += f"\n这个话题前面还有 {ahead} 件，这条排在它们后面。"
            elif capacity_full:
                notice += f"\n同时在做的已满（最多 {capacity_words(job)} 件），空出位子就开始。" + (f"\n{full_line}" if full_line else "")
            self.runtime.log(f"task card missing job=#{job.job_id}")
            self.messenger.reply(ctx, job.chat_id, notice, self.voice.key("ack", job.message_id), voice=self.voice)
        elif ahead:
            self.messenger.reply(
                ctx, job.chat_id, f"收到。这个话题前面还有 {ahead} 件，这条排在它们后面，还没交给在做的那件。",
                self.voice.key("queue", job.message_id), voice=self.voice)
        elif capacity_full:
            self.messenger.reply(
                ctx, job.chat_id, f"收到。同时在做的已满（最多 {capacity_words(job)} 件），空出位子就开始。" + (f"\n{full_line}" if full_line else ""),
                self.voice.key("queue", job.message_id), voice=self.voice)
        else:
            self.messenger.reply(
                ctx, job.chat_id, "收到，轮到就开始，做完在这里回你。", self.voice.key("ack", job.message_id), voice=self.voice)

    def _deferred_card_facts(self, ctx, job) -> None:
        """Populate card facts for a deferred task card without synchronously scanning all Harness catalogs."""
        from covey.app.clicks.cards import place_label
        from covey.app.turns import answer_cards

        harness = (self.harness if getattr(self.harness, "spec", None) is not None
                   else getattr(self.cards, "harness", self.harness))
        backend = getattr(harness, "backend", None)
        if getattr(job, "harness_capabilities", None) is None and hasattr(backend, "capabilities"):
            job.harness_capabilities = backend.capabilities(ctx)
        job.topic_label = topic_label(ctx.state_dir, job.topic_id)
        job.model_label = _cached_model_label(ctx.state_dir, harness, job.model)
        job.workspace_label = place_label(ctx.state_dir, job.topic_id, ctx.workspace_name)
        try:
            job.input_parts = answer_cards.inputs(job, harness, ctx=ctx)
        except Exception as exc:  # noqa: BLE001 - the answer card falls back to the job's own fields
            self.runtime.log(f"task card 输入 unavailable: {type(exc).__name__}")
        self.runtime.jobs.register(job)

    def _early_reaction_target(self, ctx, chat_id, message_id, top="", hold=0) -> str:
        """Feishu message id that should receive an async OnIt right after admission, else ''."""
        if not chat_id or not message_id or web_sync.is_web_message(message_id):
            return ""
        ctx_ch = str(getattr(ctx, "channel", "") or "").strip()
        if ctx_ch and ctx_ch not in ("feishu", "web"):
            return ""
        access = getattr(self.runtime, "access", None)
        if access is not None and hasattr(access, "feishu_deliverable") and not access.feishu_deliverable(chat_id):
            return ""
        opts = getattr(ctx, "options", None) or {}
        if opts.get("workspace_selection") and not workspace_locked(ctx):
            return ""
        topic_id = str(getattr(ctx, "topic_id", "") or "")
        probe = {"topic_id": topic_id, "chat_id": chat_id, "message_id": message_id}
        if placement.marked(ctx.state_dir, probe):
            return "" if butler_reactions.is_held(message_id) else message_id
        if top and not hold and is_feishu_message_id(top):
            jobs = getattr(self.runtime, "jobs", None)
            if jobs is None or jobs.topic_jobs(topic_id, chat_id):
                return ""
            if topic_waiting_for_question(ctx.state_dir, chat_id, topic_id):
                return ""
            total = jobs.topic_count()
            ordinary = jobs.topic_count(lambda each: not keeps_slot(each))
            if not (isinstance(total, int) and isinstance(ordinary, int)):
                return ""
            if not room_for(probe, (total, ordinary), worker_limit()):
                return ""
            return top
        return ""

    def _repaint_answered(self, answered):
        try:
            answered()
        except Exception as exc:  # noqa: BLE001 - its job is queued; only its old card is not repainted
            self.runtime.log(f"answered task card not repainted: {type(exc).__name__}")

    def job_from_record(self, ctx, r):
        model, effort, explicit = recorded_model_settings(ctx, r)
        job = BridgeReplyJob(
            timings=dict(r.get('timings', {})),
            job_id=int(r["job_id"]),
            user_text=r["user_text"],
            prompt_text=r.get("prompt_text") or None,
            steer_target_job_id=r.get("steer_target_job_id"),
            chat_id=r["chat_id"],
            message_id=r["message_id"],
            timeout=ctx.timeout,
            model=model,
            effort=effort,
            model_settings_snapshot=explicit,
            work_mode=recorded_work_mode(r) if explicit else ctx.work_mode,
            topic_id=ctx.topic_id,
            reply_to_message_id=ctx.reply_to_message_id,
            workspace_name=ctx.workspace_name,
            workdir=ctx.workdir,
            history_path=ctx.history_path,
            session_path=ctx.session_path,
            sessions_dir=ctx.sessions_dir,
            history_snapshot=r.get("history_snapshot"),
            recent_questions=recent_user_questions(r.get("history_snapshot") or [], r["user_text"]),
            # Who sent it, as the record says: a group member's message that waited for its launch card stays theirs
            # (app/access.py owner_turn), and the owner's his (his principles, his memory).
            sender_id=str(r.get("sender_id") or ""),
        )
        carry_device(job, ctx)
        job.turn_source = r.get(turn_source.FIELD) or {}  # A source it was made with goes on with it (app/turns/job_dispatch.py).
        job.handoff = dict(r["handoff"]) if isinstance(r.get("handoff"), dict) else {}
        job.top_message = str(r.get("top_message") or "")  # Its reactions too, once it is queued (publish_submission).
        job.harness_id = r.get('harness_id') or r.get('backend') or self.harness.spec.name
        job.binding_revision = int(r.get('binding_revision') or ctx.options.get('binding_revision', 1))
        for ch_field in ("reply_channel", "reply_account", "reply_chat_id", "reply_peer_id", "raw_message_id"):
            if r.get(ch_field):
                setattr(job, ch_field, str(r[ch_field]))
        return job

    def start_workspace(self, ctx, chat_id, name, directory=None, *, on_bound=None, release=True):
        """Bind the topic and release its waiting messages; `directory` overrides the
        workspace's own path (a topic worktree). `on_bound()` runs once the binding is saved
        (the launch card's receipt). The messages' task cards (seconds each) follow once the click
        is acknowledged (after_ack): inside it 开始任务 took 2.6 s of Feishu's 3 s.
        A message sent meanwhile releases them before itself (submit_topic_job), so order holds.
        A `directory` that is the home (app/launch/launch_submit.py home_binding) is bound as it is: the workspace list is
        neither read nor written (no ``recent``)."""
        at_home = directory is not None and Path(directory).resolve() == home.resolved(ctx)
        with topic_lock(ctx):
            # The workspace is resolved and its directory checked before LOCK (rule 2): every message takes LOCK as it
            # is submitted, and one workspace whose network disk hangs must not hold them all. The topic lock keeps
            # this topic's binding in order meanwhile.
            if at_home:
                binding = devices.Binding(Path(directory), "", "", "")
            else:
                listed = load_config(ctx.state_dir, ctx.default_workdir)["workspaces"].get(name, "")
                if devices.is_device_value(listed):
                    # Already checked on the device when the launch card was submitted (app/launch/launch_submit.py): no second
                    # 5 seconds here. The topic keeps the value; its context the stand-in and the device's directory.
                    binding = devices.bind_workdir(ctx, listed, strict=False)
                else:
                    name, resolved = resolve_selection(ctx.state_dir, ctx.default_workdir, name)
                    binding = devices.Binding(directory or resolved, "", "", "")
            with LOCK:
                if workspace_locked(ctx):
                    return "本话题已经开始，工作区已固定。新任务请在主聊天发送消息。"
                bind_topic(ctx, name, binding.workdir, stored=binding.value if binding.device else "")
                if not at_home:
                    touch_workspace(ctx.state_dir, ctx.default_workdir, name)
            ctx = devices.with_binding(ctx, binding, workspace_name=name,
                                       sessions_dir=self.harness.store.sessions_dir(binding.workdir))
            if on_bound is not None:
                on_bound()  # Outside LOCK: it may talk to Feishu.
        if release:
            after_ack(functools.partial(self.release_waiting, ctx, chat_id))
        return ""

    def selection_card(self, ctx, chat_id, message_id, *, new_topic=False):
        """Publish the launch card (model, effort, workspace) for a topic that has none of them yet."""
        return publish_launch_cards(self.topics, self.voice, ctx, chat_id, message_id, new_topic=new_topic)

    def precheck(self, ctx, chat_id, message_id, *, top="") -> str:
        """Why a new job of ctx's topic would be refused before it is queued (its model settings: the check
        ``enqueue_chat_job`` makes first), said as ``refuse`` says it; "" when it would be queued. Every caller asks this
        before the message goes into the topic's history or anything is done for it (a project's receipt, a finished
        project opened again): a refused message must leave no history line behind, since the web page draws a line
        carrying its op's ``source_op`` as words that were sent. In a task runner it raises RuntimeError, as
        ``enqueue_chat_job`` does, before anything is said."""
        self.runtime.refuse_new_job()
        try:
            self.models.prepare_submission_context(ctx)
        except (ValueError, OSError, RuntimeError) as exc:
            return self.refuse(ctx, chat_id, message_id, exc, top=top)
        target = self._early_reaction_target(ctx, chat_id, message_id, top=top)
        if target:
            butler_reactions.start_early(self.messenger, getattr(ctx, "profile", None), target, self.runtime.log)
        return ""

    def refuse(self, ctx, chat_id, message_id, exc, *, top="") -> str:
        """The words of a new job its model settings refuse (``exc``: why, as the backend says it: the model, the budget,
        the budgets it has), said where its sender reads them and returned. In Feishu: in the topic's thread, or at the
        chat's top level naming whose task it was (``whose_task``: a lead's or the butler's turn has no thread to answer
        in). Words from the web page (core/web_sync.py is_web_message) are not said in Feishu: there is no Feishu message
        of theirs to answer, so they would land at the private chat's top level with nothing to say whose they were; the
        page's op fails with the returned words instead (app/web/web_ops.py). Words a channel plugin handed over (its
        ``/agent``) are answered through that channel, as its turns are, and lose the OnIt app/clicks/agent_command.py put
        on them for CrossMark (app/turns/worker.py does so at a turn's end): its chat id is no Feishu chat."""
        from covey.app.channels.plain_presenter import (
            PlainPresenter,
            external_source_heading,
            is_isolated_external,
            private_owner_chat,
            resolve_plain_channel,
        )

        words = f"任务未提交，模型配置有问题：{exc}"
        self.runtime.log(f"job refused by its model settings message={str(message_id)[-12:]}: {exc}")
        if web_sync.is_web_message(message_id):
            return words
        who = "" if ctx.reply_to_message_id else whose_task(ctx.state_dir, getattr(ctx, "topic_id", ""), chat_id)
        said = f"{who}的{words}" if who else words
        target_hint = {"chat_id": chat_id, "topic_id": getattr(ctx, "topic_id", "")}
        plain_route = resolve_plain_channel(self.runtime, target_hint, ctx)
        if plain_route is not None or is_isolated_external(self.runtime, target_hint, ctx):
            if plain_route is not None:
                adapter, target = plain_route
                if adapter.capabilities.reactions:
                    raw = str(ctx.options.get("raw_message_id") or message_id)
                    adapter.unreact(target, raw, butler_reactions.ON_IT)
                    adapter.react(target, raw, butler_reactions.FAILED)
            if is_isolated_external(self.runtime, target_hint, ctx):
                owner_chat = private_owner_chat(self.runtime)
                if owner_chat:
                    heading = external_source_heading(ctx.state_dir, getattr(ctx, "topic_id", ""))
                    self.messenger.reply(
                        dataclasses.replace(ctx, reply_to_message_id=""),
                        owner_chat,
                        f"【{heading}】\n{said}",
                        self.voice.key("model-config-error", message_id),
                        voice=self.voice,
                    )
                return words
            if plain_route is not None:
                adapter, target = plain_route
                presenter = getattr(self.runtime, "plain_presenter", None) or PlainPresenter()
                report = presenter.deliver_text(adapter, target, delivery_key=f"model-config-error:{message_id}", text=said,
                                                kind="note")
                if not report.ok:
                    self.runtime.log(f"refusal not said channel={adapter.channel_id} outcome={report.outcome}")
            return words
        self.messenger.reply(ctx, chat_id, said, self.voice.key("model-config-error", message_id), voice=self.voice)
        butler_reactions.top_refused(self.messenger, ctx.profile, top, self.runtime.log)  # Said in its topic's thread.
        return words

    def enqueue_chat_job(
        self, ctx: Any, content: str, chat_id: str, message_id: str,
        *, prompt_content: str | None = None, recovery_context: dict | None = None, received_at=None, title: str = "",
        sender_id: str = "", hold: float = 0, policy_retry: dict | None = None, steer: bool = False,
        source: dict | None = None, top: str = "", handoff: dict | None = None, handoff_ref: dict | None = None,
    ) -> BridgeReplyJob | None:
        """Submit one message of ctx's topic as a new job of this Harness; ``sender_id`` is who sent it.
        ``hold``: seconds it waits before it starts (the butler's, app/butler/butler.py). ``policy_retry``: an
        answer's continuation of a retry after a safety refusal keeps its mark (app/turns/policy_retry.py). ``steer``: a
        message the owner (or whoever the topic serves) sent in the topic (app/app.py handle_event): while the task
        before it runs, it goes into that task (``steers_on_arrival``), outside the topic's lock as a 补充 click
        does; the job is then cancelled, its card the receipt. ``source``: the job's 轮次来源 as the Bridge made it
        (core/turn_source.py make), none for the owner's and every message as before; a source whose words are not the
        owner's starts no owner turn of a lead and never goes into a running task. ``top``: the message whose reactions
        say how the job stands, because its card is not under it (app/butler_reactions.py top_message: a message
        quoted from outside the topic's thread, or the answer, held note or supplement of one). In a task runner it
        raises RuntimeError before anything is written or sent (Runtime.refuse_new_job): a runner never starts a job."""
        self.runtime.refuse_new_job()
        try:
            ctx = self.models.prepare_submission_context(ctx)
        except (ValueError, OSError, RuntimeError) as exc:
            self.refuse(ctx, chat_id, message_id, exc, top=top)
            return None
        early_target = self._early_reaction_target(ctx, chat_id, message_id, top=top, hold=hold)
        if early_target:
            butler_reactions.start_early(self.messenger, getattr(ctx, "profile", None), early_target, self.runtime.log)
        history_snapshot = recent_history(ctx.history_path)
        timing.mark("prepare")
        job = BridgeReplyJob(
            job_id=self.runtime.jobs.next_id(),
            user_text=content,
            chat_id=chat_id,
            message_id=message_id,
            timeout=ctx.timeout,
            model=getattr(ctx,"model",""), effort=getattr(ctx,"effort",""), model_settings_snapshot=True,
            work_mode=getattr(ctx, "work_mode", ""),
            topic_id=getattr(ctx, "topic_id", ""),
            binding_revision=int(ctx.options.get("binding_revision") or 0),
            reply_to_message_id=getattr(ctx, "reply_to_message_id", ""),
            prompt_text=prompt_content or None,
            workspace_name=ctx.workspace_name,
            workdir=ctx.workdir,
            history_path=ctx.history_path,
            session_path=ctx.session_path,
            sessions_dir=ctx.sessions_dir,
            recent_questions=recent_user_questions(history_snapshot, content),
            history_snapshot=history_snapshot, recovery_context=recovery_context, title=title, sender_id=sender_id,
        )
        carry_device(job, ctx)
        ctx_ch = str(getattr(ctx, "channel", "") or "").strip()
        opts = getattr(ctx, "options", None) or {}
        if ctx_ch and ctx_ch not in ("feishu", "web"):
            job.reply_channel = ctx_ch
            if getattr(ctx, "account_id", ""):
                job.reply_account = str(ctx.account_id)
            if opts.get("reply_chat_id"):
                job.reply_chat_id = str(opts["reply_chat_id"])
            if opts.get("reply_peer_id"):
                job.reply_peer_id = str(opts["reply_peer_id"])
            if opts.get("raw_message_id"):
                job.raw_message_id = str(opts["raw_message_id"])
        from covey.app.channels.plain_presenter import external_session_meta
        # Inherit persisted external session routing on answer-* continuations and follow-ups triggered from Feishu/web.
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
        mark(job, 'received', received_at)
        if policy_retry:
            job.policy_retry = dict(policy_retry)
        if source:
            job.turn_source = dict(source)
        if handoff:
            job.handoff = dict(handoff)
        ref = handoff_ref if isinstance(handoff_ref, dict) and handoff_ref else (
            handoff.get("handoff_ref") if isinstance(handoff, dict) and isinstance(handoff.get("handoff_ref"), dict) else None
        )
        if ref:
            job.handoff_ref = dict(ref)
        from covey.core import butler as core_butler, projects as core_projects
        if job.topic_id and not core_butler.is_butler_root_or_track(job.topic_id, chat_id):
            found_proj = core_projects.topic_project(ctx.state_dir, job.topic_id)
            job.turn_project_key = str(found_proj.id) if found_proj is not None else ""
        else:
            job.turn_project_key = ""
        if top:
            job.top_message = top
        if hold:
            job.start_held_until = time.time() + hold
        from covey.app.project import project_loop

        acts = turn_source.behavior(job)
        if acts.owner_words:
            project_loop.owner_turn(ctx.state_dir, job.topic_id, chat_id, message_id)  # The owner's turn in a lead's topic.
        try:
            plan = self.submit_topic_job(ctx, job, steer=steer and acts.steers)
        except HarnessChanged:
            raise
        except BaseException:
            if early_target:
                butler_reactions.cancel_early(self.messenger, getattr(ctx, "profile", None), early_target, self.runtime.log)
            raise
        if plan.get("steer") and not self.steering.steer_on_arrival(ctx, chat_id, job, message_id) and job.top_message:
            # Not taken: it stays queued behind the task it was bound to (or starts, that task having ended).
            butler_reactions.top_queued(self.messenger, ctx.profile, job, self.runtime.log, waits=True)
        return job
