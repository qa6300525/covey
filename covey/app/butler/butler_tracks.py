"""多路并行 at run time (docs/butler.md 同时做几件事; COVEY_BUTLER_TRACKS=1 and the butler on): where a message of the
owner's goes when the butler's family (core/butler_tracks.py) has live tasks, and what a track's turn starts from.

- ``Tracks.handle``, called by app/butler/butler.py handle_event before its usual path: with no live task in the family
  it answers False and that path runs as it always did; else it builds the router's input (core/track_route.py Message:
  the live tasks, what the message quotes), asks the router, asks the small model (app/assist.py, app/butler/track_judge.py) when the
  rules cannot tell (no lock held), and acts: ``stop`` (the quoted or newest track's task, no task of its own),
  ``merge`` (a supplement to that track's task, or its answer when it waits for one) and ``new`` (``pick_slot``,
  ``enter``: the slot's topic.json, the message's alias moved to it, then the usual submission).
- A merge the task refuses (it ended, or cannot take supplements) becomes a new track instead of queueing behind it
  (``Butler.supplement`` asks ``fresh``).
- ``pick_slot``: slot 0 when it is free, else the lowest free slot 1..SLOTS; at COVEY_BUTLER_TRACKS_MAX live tasks, the
  slot with the fewest tasks under way, to queue behind it (the topic's FIFO; no new state, the scheduler is not touched).
- ``fork_options`` and ``parallel_note``, in the task runner of a track's turn (app/butler/butler.py butler_turn): the session
  to fork and where, and what the other tracks are doing now. ``release_pointer``, when the turn ended
  (app/turns/worker.py): a turn that ended well keeps its session KEEP_SECONDS (``HELD_FILE``), any other forgets it unless it
  waits for the owner's answer. While it is kept, a reply quoting the track's answer goes on in it (``Tracks.kept_for``,
  the router's rule 5; a quote with nothing live goes to the track's topic by its alias), and a new request takes that
  track only when no other is free (``pick_slot``); ``settle_session``, when a turn of the track starts, forgets a session
  kept past it.

The reactions on the owner's message (app/butler_reactions.py) hang on ``Tracks.noted``: 排队中 for a message that queues
behind a track, 并进 for one that joined a task and, when he quotes it with 单独答, off again. The stop's reply says how many
other tracks are still going (``Tracks.stop``).
"""
from __future__ import annotations

import dataclasses
import functools
import json
import time
from pathlib import Path

from covey.app import assist, butler_reactions, runner_ipc
from covey.app.butler import track_judge
from covey.cards.ui import alongside_words
from covey.core import butler_tracks as core
from covey.core import butler as contract
from covey.core import inbound_ledger, turn_source
from covey.core import track_route as route
from covey.core.deliveries import delivery_path, read_delivery
from covey.core import gates
from covey.core.harness import backend_capabilities, provides
from covey.core.history_storage import recent_history
from covey.core.jobs import JOB_STOP_ACTION_KIND
from covey.core.session_state import capture_session_state, compare_and_set_session, read_session_id
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.store import directory_store
from covey.core.topics import message_topic, move_topic_message, topic_file
from covey.app.runtime import job_stage

WAITING_FRESH = 6 * 3600  # A task waiting for the owner's answer this long still holds its track, and is routed to.
NOTE_LINE = 60  # Characters of a track's request in the parallel note.
NOTE_ROWS = 6
BARE_SECONDS = contract.HOLD_SECONDS  # The words that follow a forward or a file this soon join it (no router).
KEEP_SECONDS = 30 * 60  # A track's session after its turn ended well: a reply quoting its answer goes on in it.
HELD_FILE = "track-held.json"  # In the track's topic folder while its session is kept: {"ended_at", "job_id"}.
FORK_NOTE = (
    "这一轮是管家同时在做的几件事之一：用户另外还有事在做，那些事各自回答，不归你。上面会话里没有答完的提问（如果有）"
    "也不归你，只处理下面这条新消息。")


@dataclasses.dataclass
class Entry:
    """A live task of the family: what the router sees (``live``) and the registry's job (None: it waits for an answer
    in a task that left the registry, a record only)."""
    live: route.LiveJob
    job: object = None
    ids: tuple = ()  # The messages that stand for it: the owner's, its card, the reply target.


def live_entries(runtime, state, chat, now, last_owner=None) -> list:
    """The family's tasks that have not ended: those in this process's registry (queued, starting, running, paused),
    and the records of tasks waiting for the owner's answer that left it (``WAITING_FRESH``), the butler's own slot's
    too. A task that is no more than a record has ``job`` None.

    The butler's own slot waiting alone counts (WAVE12 C2, the 1eb6728490 swallow): without it the router said ``legacy``,
    the message went the usual path into slot 0 and, as the only question there waited, became its answer, a new request
    of the owner's taken for the answer to "放到哪个话题区做？". Now the router sees the waiting track, and a message that
    does not quote its question card starts a track of its own (``Tracks.decide``)."""
    found, last_owner = [], last_owner or {}
    ids = core.family_ids(chat)
    for slot, topic in enumerate(ids):
        for job in runtime.jobs.topic_jobs(topic, chat):
            stage = job_stage(job)
            if stage == "ended":
                continue
            started = float((getattr(job, "timings", None) or {}).get("received") or 0)
            joins = turn_source.behavior(job).joinable
            found.append(Entry(route.LiveJob(
                track=slot, job_id=str(job.job_id), phase=stage, request=str(job.user_text or ""), started_at=started,
                # A turn the Bridge started (a handover) has no owner's word of its own to correct (rule 8).
                last_owner_at=max(started if joins else 0, last_owner.get(job.job_id, 0)), number=int(job.job_id),
                joins=joins), job, job_ids(job)))
    have = {entry.live.job_id for entry in found}
    records = []
    for slot, topic in enumerate(ids):
        for _, record in directory_store(state / "jobs").query(topic_id=topic, chat_id=chat, status="waiting_user"):
            at = epoch_seconds(record.get("updated_at") or record.get("created_at"))
            if at is None or now - at > WAITING_FRESH or str(record.get("job_id")) in have:
                continue
            joins = turn_source.behavior(record).joinable
            records.append(Entry(route.LiveJob(
                track=slot, job_id=str(record.get("job_id")), phase=route.PAUSED, request=str(record.get("user_text") or ""),
                started_at=at, last_owner_at=at if joins else 0, number=int(record.get("job_id") or 0), joins=joins), None,
                tuple(filter(None, (record.get("key"), record.get("card_message_id"), record.get("reply_to_message_id"))))))
    return found + records


def job_ids(job) -> tuple:
    """The messages that stand for the live task ``job`` (a quote of one of them is a quote of it): the message it answers,
    its task card, the message its reply quotes."""
    return tuple(filter(None, (str(job.message_id or ""), str(getattr(job.progress, "message_id", "") or ""),
                               str(job.reply_to_message_id or ""))))


def others_going(entries, job_id) -> int:
    """How many other tracks of the butler are still going when the task ``job_id`` stops: the tracks of ``entries``
    (``live_entries``) other than the stopped task's own, not counting one that waits for the owner's answer. One
    count for the stop word (``Tracks.stop``) and the buttons (``stop_others``). A task that is none of the family's
    (a dispatched topic's) takes no track of its own off."""
    job_id = str(job_id)
    entry = next((entry for entry in entries if entry.live.job_id == job_id), None)
    going = {other.live.track for other in entries if other.live.job_id != job_id and other.live.phase != route.PAUSED}
    return len(going - {entry.live.track} if entry else going)


def stop_others(runtime, state, chat, topic_id, job_id, *, dispatched=False, now=None) -> int:
    """``others`` of a stop by a button (app/clicks/card_routing.py), 0 when it is none of the butler's: the click is on a
    task of the family's topics (``core.track_of``), or on a 派发卡 (``dispatched``: its task is a topic's of its own,
    and the butler's tracks all count). 0 too with 多路并行 or the butler off, as the stop word has no such router
    then. Reads the registry and the job records, no lock held beyond theirs, no request."""
    if not Tracks.enabled() or not (dispatched or core.track_of(topic_id, chat) is not None):
        return 0
    entries = live_entries(runtime, state, chat, time.time() if now is None else now)
    return others_going(entries, job_id)


class Tracks:
    """The router's side of the butler (app/butler/butler.py ``Butler.tracks``).

    - ``main``: the Butler (keep_track_topic, hold_for), the owner of this object.
    """

    def __init__(self, main) -> None:
        self.main = main
        self.runtime = main.runtime
        self.bare = {}  # chat -> (slot, at): where the last forward or file went, for the words right after it.
        self.last_owner = {}  # job id -> when the owner last wrote to its track.

    @staticmethod
    def enabled() -> bool:
        """COVEY_BUTLER_TRACKS=1, and the butler on (the switch alone does not check it, core/butler_tracks.py
        enabled)."""
        return core.enabled() and contract.enabled()

    # -- what is live ------------------------------------------------------------------------------------------------

    def entries(self, ctx, chat, now) -> list:
        """The family's live tasks (``live_entries``)."""
        return live_entries(self.runtime, ctx.state_dir, chat, now, self.last_owner)

    # -- the router's input --------------------------------------------------------------------------------------------

    def quote(self, ctx, event, chat, entries) -> route.Quote:
        """What the message quotes, from the topic aliases, the live tasks' messages and the supplement delivery
        records (nothing is asked of Feishu). A message of the owner's that triggered a live task counts as that task's
        card (the router's rule 4); one merged into a task is ``merged``; any other message of the family or of a topic
        that went is ``ended``; what no alias knows is ``unknown``."""
        parent = quoted_id(event)
        if not parent:
            return route.Quote()
        state = ctx.state_dir
        for slot, topic in enumerate(core.family_ids(chat)):
            saved = read_delivery(delivery_path(state, topic, parent))
            if saved and saved.get("job_id") is not None:
                return route.Quote(route.Q_MERGED, slot, str(saved["job_id"]), str(saved.get("text") or ""))
        for entry in entries:
            if parent in entry.ids:
                return route.Quote(route.Q_LIVE, entry.live.track, entry.live.job_id)
        topic = message_topic(state, chat, parent)
        if not topic:
            return route.Quote(route.Q_UNKNOWN)
        slot = core.track_of(topic, chat)
        waiting = [entry for entry in entries if entry.live.track == slot and entry.live.phase == route.PAUSED]
        if waiting:  # A question card of a track that asks (it has no id of its own here): the answer.
            return route.Quote(route.Q_LIVE, slot, waiting[0].live.job_id)
        return route.Quote(route.Q_ENDED, slot)

    def decide(self, ctx, app, event, chat, text, bare, entries, now) -> route.Decision:
        """The router's decision, the small model asked when the rules say so (never under a lock) and the live tasks
        read again after it."""
        kind = str(event.get("message_type") or "").strip().lower()
        message = route.Message(
            text=text, live=tuple(entry.live for entry in entries), quote=self.quote(ctx, event, chat, entries),
            now=now, bare=bare, judge=track_judge.mode() != "off", forward=bare and kind == "merge_forward")
        return unasked(self.route(ctx, event, chat, text, bare, entries, now, message))

    def route(self, ctx, event, chat, text, bare, entries, now, message) -> route.Decision:
        """``decide``'s decision before ``unasked``: the rules', the bare words', or the small model's."""
        decision = route.route(message)
        if ((decision.why == "9" and decision.action in (route.ASK_JUDGE, route.NEW))
                or (decision.why == "6" and decision.answers)) and not bare and text.strip():
            held = self.bare.get(chat)  # Words right after a forward, a file or a link: they go where it went.
            if held and now - held[1] <= BARE_SECONDS and not quoted_id(event):
                target = self.newest_of(entries, held[0], joins=True)
                if target is not None and target.live.phase != route.PAUSED:
                    return route.Decision(route.MERGE, held[0], "bare", target.live.job_id)
        if decision.action != route.ASK_JUDGE:
            return decision
        # The 辅助模型's Harness (app/assist.py): one try, a new track on any failure. It chooses among the tasks a message
        # that quotes nothing may join (the router's rules 6 to 9), never a turn the Bridge started (T957).
        message = dataclasses.replace(message, live=tuple(job for job in message.live if job.joins))
        verdict = assist.judge(message, topics=self.main.topics, log=self.runtime.log)
        if verdict.route == "merge" and verdict.target is not None:
            fresh = self.entries(ctx, chat, now)  # The model took a while: the task may have ended meanwhile.
            target = self.newest_of(fresh, verdict.target, joins=True)
            if target is not None:
                return route.Decision(route.MERGE, verdict.target, "judge", target.live.job_id,
                                      answers=target.live.phase == route.PAUSED)
        return route.Decision(route.NEW, None, "judge")

    @staticmethod
    def newest_of(entries, slot, *, joins=False):
        """The newest live task of track ``slot`` in ``entries``; ``joins``: of those a message that quotes nothing may join
        (a turn the Bridge started queued behind the owner's own on that track is not). None when it has none."""
        rows = [entry for entry in entries if entry.live.track == slot and (entry.live.joins or not joins)]
        return max(rows, key=lambda entry: (entry.live.started_at, entry.live.number), default=None)

    # -- the slots ---------------------------------------------------------------------------------------------------

    def pick_slot(self, ctx, chat, entries, harness=None, now=None) -> tuple:
        """(slot, free): where a new track starts. Slot 0 when it is free, else the lowest free slot 1..SLOTS whose
        session is not kept for a reply to its answer (``held_since``), else the free one kept the longest; ``free``
        False means it queues behind that slot's tasks. At COVEY_BUTLER_TRACKS_MAX tasks under way (waiting ones are
        not), or with no slot free, the slot with the fewest tasks under way (the lowest on a tie)."""
        under_way = {}
        held = set()
        for entry in entries:
            slot = entry.live.track
            held.add(slot)
            if entry.live.phase != route.PAUSED:
                under_way[slot] = under_way.get(slot, 0) + 1
        free = [slot for slot in range(core.SLOTS + 1) if slot not in held]
        if harness is not None and free:
            now = time.time() if now is None else now
            kept = {slot: held_since(harness, ctx.state_dir, core.track_topic_id(chat, slot), now) for slot in free if slot}
            free.sort(key=lambda slot: (slot != 0, kept.get(slot) is not None, kept.get(slot) or 0, slot))
        if sum(under_way.values()) < core.limit() and free:
            return free[0], True
        pool = list(under_way) or list(range(core.SLOTS + 1))
        return min(pool, key=lambda slot: (under_way.get(slot, 0), slot)), False

    def enter(self, ctx, app, chat, message, slot, *, free=True, keep=False):
        """The context of ``message`` as a turn of ``slot``: the slot's topic.json kept up to date, a free track's session
        pointer cleared (an old one a waiting question left, or one kept for a reply to its answer, is never resumed by a
        new request) unless ``keep`` (the reply itself, ``kept_for``), the message's alias moved to the slot. The event is
        read from the alias alone (a quoted message's own chain is not the slot's)."""
        topic = core.track_topic_id(chat, slot)
        if slot:
            self.main.keep_track_topic(ctx, app, chat, slot)
            if free and not keep:
                forget(app.harness, ctx.state_dir, topic)
        move_topic_message(ctx.state_dir, topic, chat, message)
        return app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})

    def say_behind(self, ctx, app, chat, message, number, request) -> None:
        """The line under the queued owner ``message`` that says which task it waits behind. A failure is a log line."""
        words = alongside_words([[number, request[:ALONGSIDE_WORDS]]])
        if not words:
            return
        voice = app.harness.voice
        try:
            app.messenger.reply(dataclasses.replace(ctx, reply_to_message_id=message), chat, f"排在 {words} 后面",
                                voice.key("track-queued", message), voice=voice)
        except Exception as exc:  # noqa: BLE001 - the reaction says it waits
            self.runtime.log(f"track queue line not sent message={message[-10:]}: {type(exc).__name__}")

    # -- the actions ---------------------------------------------------------------------------------------------------

    def handle(self, ctx, app, event, chat, message, *, bare, text) -> bool:
        """True when the message was handled here; False: no task of the family is live, the usual path (slot 0) runs."""
        started = time.monotonic()
        now = time.time()
        entries = self.entries(ctx, chat, now)
        if not entries:
            self.remember_bare(chat, 0, bare, now)
            return False
        decision = self.decide(ctx, app, event, chat, text, bare, entries, now)
        self.runtime.log(f"track route={decision.action} why={decision.why} ms={round((time.monotonic() - started) * 1000)} "
                         f"live={len(entries)}")
        if decision.action == route.LEGACY:
            self.remember_bare(chat, 0, bare, now)
            return False
        if decision.action == route.STOP:
            self.stop(ctx, app, chat, message, decision, entries)
        elif decision.action == route.MERGE:
            self.merge(ctx, app, event, chat, message, decision, entries, bare, now)
        else:
            self.start(ctx, app, event, chat, message, decision, bare, now)
        return True

    def stop(self, ctx, app, chat, message, decision, entries) -> None:
        """The stop word's task stops (app/clicks/task_controls.py: a queued one is cancelled, a running one asked to stop); the
        message itself starts nothing and reaches no model. A task in a live task runner is stopped there, by the click
        on its card's 停止 forwarded to the runner as the button does (app/runner_ipc.py ``forward_card_action``, as
        app/proxy/proxy.py ``stop_job``): the runner owns the job, and a stop only set in this Bridge's copy of it reached
        nobody (both tasks ran their 90 s on and sent their answers)."""
        entry = next((entry for entry in entries if entry.live.job_id == decision.job_id), None)
        topic = core.track_topic_id(chat, entry.live.track if entry else decision.target or 0)
        move_topic_message(ctx.state_dir, topic, chat, message)
        inbound_ledger.note(ctx.state_dir, message, "stop_word", topic_id=topic, job_id=decision.job_id)
        stop_ctx = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        others = others_going(entries, decision.job_id)
        job = entry.job if entry else None
        action = {"kind": JOB_STOP_ACTION_KIND, "job_id": decision.job_id, "message_id": job.message_id if job else "", "by": "word"}
        if others > 0:
            action["others"] = str(others)  # The runner's reply says it (task_controls.py ``stop_action``).
        if getattr(decision, "guessed", False):
            action["guess"] = "1"  # It quoted no task: the newest stopped, its reply says how to go on.
        click = {"chat_id": chat, "message_id": message, "event_id": f"track-stop-{message}",
                 "operator_id": self.runtime.owner_open_id or "", "action_value": action}
        if job is not None and runner_ipc.forward_card_action(self.runtime, stop_ctx, click, action):
            self.runtime.log(f"track stop job=#{decision.job_id} sent to its task runner")
            return
        app.controls.cancel_reply_job_from_card(stop_ctx, action, chat, message, others=others)

    def merge(self, ctx, app, event, chat, message, decision, entries, bare, now) -> None:
        """A supplement to the task (or, when it waits for one, its answer: the usual continuation). The task that ended
        meanwhile, or refuses it, makes it a track of its own (``fresh``)."""
        entry = next((entry for entry in entries if entry.live.job_id == decision.job_id), None)
        slot = decision.target if decision.target is not None else 0
        step_ctx = self.enter(ctx, app, chat, message, slot, free=False)
        if decision.job_id.isdigit():
            self.last_owner[int(decision.job_id)] = now
        self.remember_bare(chat, slot, bare, now)
        job = None if decision.answers or entry is None else entry.job
        supplement = functools.partial(self.main.supplement, app, chat, bare=bare, target=job, quoted=quoted_id(event), fresh=(
            None if decision.answers or job is None else lambda: self.fresh(ctx, app, chat, message, bare, now)))
        app.handle_event(event, step_ctx, supplement=supplement, hold=contract.HOLD_SECONDS if bare else 0, routed=True)
        if bare and (self.bare.get(chat) or (slot, 0))[0] == slot:
            self.bare[chat] = (slot, time.time())

    def start(self, ctx, app, event, chat, message, decision, bare, now) -> None:
        """A request of its own on a track. A free track that a turn took while the message's attachments were read (a
        handover queued meanwhile) is left to it: the message picks its track again (``fresh``) instead of queueing
        behind that turn, and never joins it."""
        entries = self.entries(ctx, chat, now)
        slot = self.kept_for(ctx, app, event, chat, decision, entries, now)
        if slot is not None:
            free = keep = True
            self.runtime.log(f"track resume slot={slot}: a reply to its answer")
        else:
            (slot, free), keep = self.pick_slot(ctx, chat, entries, app.harness, now), False
        step_ctx = self.enter(ctx, app, chat, message, slot, free=free, keep=keep)
        self.remember_bare(chat, slot, bare, now)
        if not free:
            self.noted("queued", chat, message, ctx=ctx, app=app, behind=behind_of(entries, slot))
        if decision.text:  # Rule 3: it was merged into a task before; the owner wants it answered on its own.
            self.noted("alone", chat, quoted_id(event), ctx=ctx, app=app)
            event = {**event, "message_type": "text", "content": json.dumps({"text": decision.text}, ensure_ascii=False)}
        late = functools.partial(self.main.supplement, app, chat, bare=bare, late=functools.partial(
            self.fresh, ctx, app, chat, message, bare, now)) if free else None
        hold = self.main.hold_for(chat, bare) if slot == 0 else (contract.HOLD_SECONDS if bare and free else 0)
        pending = self.main.begin_pending_bare(chat, event, message, step_ctx.topic_id) if hold else None
        try:
            app.handle_event(event, step_ctx, hold=hold, routed=True,
                             **({"supplement": late} if late is not None else {}))
        finally:
            # As the butler's own path (Butler.handle_event): a raise after the held job was queued still binds it, so a /p
            # that claimed the message meanwhile cancels it; else the lead and the butler both ran it.
            if pending is not None:
                self.main.finish_pending_bare(ctx, chat, pending)
        if bare and (self.bare.get(chat) or (slot, 0))[0] == slot:
            self.bare[chat] = (slot, time.time())

    def kept_for(self, ctx, app, event, chat, decision, entries, now):
        """The track a reply to one of its answers goes back to (the router's rule 5: the message quotes something that
        ended), on the session kept for it (``held_since``): when the quote is of a track (slot 1..) that has nothing
        live and fewer than COVEY_BUTLER_TRACKS_MAX tasks are under way. None otherwise (``pick_slot`` places it)."""
        if decision.action != route.NEW or decision.why != "5":
            return None
        quote = self.quote(ctx, event, chat, entries)
        slot = quote.track
        if quote.kind != route.Q_ENDED or type(slot) is not int or slot < 1:
            return None
        if any(entry.live.track == slot for entry in entries):
            return None
        if sum(1 for entry in entries if entry.live.phase != route.PAUSED) >= core.limit():
            return None
        return slot if held_since(app.harness, ctx.state_dir, core.track_topic_id(chat, slot), now) is not None else None

    def fresh(self, ctx, app, chat, message, bare, now):
        """The context of ``message`` as a track of its own, for a supplement that was refused: ``Butler.supplement``
        gives it back to the submission. Slots read again: the task that refused may have ended."""
        entries = self.entries(ctx, chat, now)
        slot, free = self.pick_slot(ctx, chat, entries, app.harness, now)
        step_ctx = self.enter(ctx, app, chat, message, slot, free=free)
        self.remember_bare(chat, slot, bare, time.time())
        if not free:
            self.noted("queued", chat, message, ctx=ctx, app=app, behind=behind_of(entries, slot))
        return step_ctx

    def remember_bare(self, chat, slot, bare, now) -> None:
        if bare:
            self.bare[chat] = (slot, now)
        elif chat in self.bare and now - self.bare[chat][1] > BARE_SECONDS:
            self.bare.pop(chat, None)

    def noted(self, kind, chat, message, *, ctx=None, app=None, behind=None) -> None:
        """The reactions on the owner's ``message`` (app/butler_reactions.py), none of them held up by a failure and none
        under a lock: ``kind`` "queued" (it waits behind a track's tasks: 排队中), "merged" (it joined a task: 并进, which
        stays) or "alone" (``message`` is a merged one the owner quoted to have it answered on its own: 并进 off). Without
        ``ctx`` and ``app`` (where the state and the messenger are), or with the switch off, nothing. ``behind``: the task a
        queued message waits behind, (its number, its request): the message also gets one line under it, "排在 #8772「…」后面"
        (docs/ui.md U28), the only words of it; its turn starting adds none (the reaction goes from OneSecond to OnIt)."""
        if ctx is None or app is None or not message or not self.enabled():
            return
        messenger, log = app.messenger, self.runtime.log
        if kind == "queued":
            butler_reactions.queue(messenger, ctx.state_dir, ctx.profile, chat, message, log)
            if behind:
                self.say_behind(ctx, app, chat, message, *behind)
        elif kind == "merged":
            butler_reactions.merge(messenger, ctx.state_dir, ctx.profile, chat, message, log)
        elif kind == "alone":
            butler_reactions.split(messenger, ctx.profile, message, log)


def behind_of(entries, slot):
    """(number, request) of the newest task under way on track ``slot`` (not one waiting for an answer), which a message that
    queues on it waits behind; None when there is none."""
    rows = [entry.live for entry in entries if entry.live.track == slot and entry.live.phase != route.PAUSED
            and entry.live.number > 0]
    last = max(rows, key=lambda live: live.number, default=None)
    return (last.number, last.request) if last else None


def unasked(decision) -> route.Decision:
    """``decision`` unless it takes a message that quotes no card of the waiting track for that track's answer (the router's
    rule 6, a short message while one track waits, or the small model's merge into it): a track of its own instead (``new``,
    why kept), as the top level's words answer a question of the butler's only when they quote its card (WAVE12 C2, the
    interaction's own check app/clicks/interaction.py ``quotes_card``). Rule 4 (it quotes the waiting track's card) stands."""
    if decision.action == route.MERGE and decision.answers and decision.why != "4":
        return route.Decision(route.NEW, None, decision.why + "-unquoted")
    return decision


# -- a track's turn (in the task runner) -------------------------------------------------------------------------------

def quoted_id(event) -> str:
    """The message ``event`` quotes: its ``parent_id``, which app/clicks/card_routing.py has set from ``reply_to`` for a lark-cli
    that names the reply context (1.0.69 and later, feishu/events.py REPLY_CONTEXT, ``with_parent``) before any route."""
    return str(event.get("parent_id") or "")


def clear_pointer(harness, state_dir, topic_id) -> None:
    """Forget the native session of the topic ``topic_id`` (only the pointer; the transcript stays)."""
    path = topic_file(state_dir, topic_id).parent / harness.spec.session_filename
    pattern = harness.spec.session_pattern
    revision, session = capture_session_state(path, pattern)
    if session:
        compare_and_set_session(path, pattern, revision, session, None)


def held_path(state_dir, topic_id) -> Path:
    """The track's HELD_FILE: when its last turn ended, while its session is kept."""
    return topic_file(state_dir, topic_id).parent / HELD_FILE


def held_since(harness, state_dir, topic_id, now) -> float | None:
    """When the last turn of the track ``topic_id`` ended, while its session is kept for a reply to its answer: within
    KEEP_SECONDS, and the pointer still names one. None otherwise."""
    ended = read_object(held_path(state_dir, topic_id)).get("ended_at")
    if type(ended) not in (int, float) or not 0 <= now - ended <= KEEP_SECONDS:
        return None
    folder = topic_file(state_dir, topic_id).parent
    if not read_session_id(folder / harness.spec.session_filename, harness.spec.session_pattern):
        return None
    return float(ended)


def forget(harness, state_dir, topic_id) -> None:
    """The track ``topic_id`` forgets its session: the pointer cleared, the session no more kept."""
    clear_pointer(harness, state_dir, topic_id)
    held_path(state_dir, topic_id).unlink(missing_ok=True)


def settle_session(ctx, job, sessions, runtime, revision, session_id, now=None):
    """(revision, session_id) a turn of a track (slot 1..) starts with (app/turns/worker.py ``_start_turn``): a session kept for
    a reply to its answer goes on within KEEP_SECONDS and is forgotten past it, so the turn forks the butler's again; the
    kept mark goes either way (``release_pointer`` writes it again when this turn ends). A session with no mark (kept
    for the owner's answer to its question) goes on as before; every other topic is not touched."""
    if not session_id or not core.track_of(job.topic_id, job.chat_id):
        return revision, session_id
    path = held_path(ctx.state_dir, job.topic_id)
    ended = read_object(path).get("ended_at")
    if ended is None:
        return revision, session_id
    now = time.time() if now is None else now
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        runtime.log(f"track kept mark not removed job=#{job.job_id}: {type(exc).__name__}")
    if type(ended) in (int, float) and 0 <= now - ended <= KEEP_SECONDS:
        runtime.log(f"track resume job=#{job.job_id}: its session from {round(now - ended)} s ago")
        return revision, session_id
    with runtime.session_lock:
        cleared = sessions.clear_session(ctx, revision, session_id)
    runtime.log(f"track session past keeping job=#{job.job_id}: a new fork")
    return sessions.capture_session(ctx) if cleared else (revision, session_id)


def fork_options(ctx, harness, chat, log) -> dict | None:
    """The options of a track's first run: ``fork_session`` the butler's session (slot 0's pointer) and, when a turn
    of slot 0 is under way, ``fork_at`` the entry before its question, so no half of it is carried over (the spike:
    docs/butler.md 同时做几件事). None: no fork can be made (slot 0 has no session, another workspace, the backend
    cannot, the question's place is not found): the turn starts on a new session with the conversation (``context_pack``)."""
    state = ctx.state_dir
    root = core.root_topic_id(chat)
    folder = topic_file(state, root).parent
    try:
        if not backend_capabilities(harness.backend, ctx).native_fork:
            return None
        if str(read_object(folder / "topic.json").get("workdir") or "") != str(ctx.workdir):
            return None  # A session belongs to a directory.
        session = read_session_id(folder / harness.spec.session_filename, harness.spec.session_pattern)
        if not session or (ctx.sessions_dir and not (Path(ctx.sessions_dir) / f"{session}.jsonl").is_file()):
            return None
        under_way = [record for _, record in directory_store(state / "jobs").query(
            topic_id=root, chat_id=chat, status=frozenset({"running", "cancel_requested"}))]
        record = max(under_way, key=lambda row: int(row.get("job_id") or 0), default=None)
        if record is None or not record.get("prompt_uuid") or record.get("prompt_session") != session:
            return {"fork_session": session}  # Nothing under way, or its question is not in the file yet: all of it.
        # Its question's place, on a Harness that forks a session at one of its turns (core/gates.py FORK_AT). Without it
        # the track starts on a new session (a 协作 ask starts from the record: app/collab/collab_channel.py fork_plan).
        if not provides(harness.backend, ctx, gates.FORK_AT):
            return None
        keep = str(harness.backend.rewind_point(ctx, session, record["prompt_uuid"]).get("keep") or "")
        return {"fork_session": session, "fork_at": keep} if keep else None
    except (OSError, ValueError, KeyError, AttributeError) as exc:
        log(f"track fork not possible: {type(exc).__name__}")
        return None


def context_pack(ctx, chat) -> list:
    """The conversation a track on a new session starts from instead of a fork: the butler's recent history
    (core/history_storage.py recent_history)."""
    return recent_history(topic_file(ctx.state_dir, core.root_topic_id(chat)).parent / "history.jsonl")


ALONGSIDE_WORDS = 24  # Characters of each other task's request the answer card's line quotes.


def alongside(state_dir, chat, topic_id) -> list:
    """[[number, request], ...] of the family's other tasks queued or running now, by number: what a turn of
    ``topic_id`` ran alongside, for the line under its answer card's row (cards/ui.py alongside_line). [] with none."""
    rows = []
    for topic in core.family_ids(chat):
        if topic == topic_id:
            continue
        for _, record in directory_store(Path(state_dir) / "jobs").query(
                topic_id=topic, chat_id=chat, status=frozenset({"queued", "running"})):
            number = int(record.get("job_id") or 0)
            request = " ".join(str(record.get("user_text") or "").split())
            if number:
                rows.append([number, request[:ALONGSIDE_WORDS]])
    return sorted(rows)


def parallel_note(state_dir, chat, topic_id, now=None) -> str:
    """What the family's other tracks are doing now, one line each, from the job records ("" when none): the note at the
    head of a track's first message (B-SPEC 4.2; the ledger's block of what they answered comes with it)."""
    now = time.time() if now is None else now
    rows = []
    for slot, topic in enumerate(core.family_ids(chat)):
        if topic == topic_id:
            continue
        for _, record in directory_store(Path(state_dir) / "jobs").query(
                topic_id=topic, chat_id=chat, status=frozenset({"queued", "running"})):
            request = " ".join(str(record.get("user_text") or "").split())
            rows.append((int(record.get("job_id") or 0), f"- #{record.get('job_id')}「{request[:NOTE_LINE]}"
                         f"{'…' if len(request) > NOTE_LINE else ''}」· {'在排队' if record.get('status') == 'queued' else '在做'}"))
    if not rows:
        return FORK_NOTE
    lines = [text for _, text in sorted(rows)[:NOTE_ROWS]]
    return FORK_NOTE + "\n此刻另外几件事在做：\n" + "\n".join(lines)


def release_pointer(ctx, job, harness, runtime, status="", now=None) -> None:
    """A track's turn ended (not waiting for the owner's answer: the answer's turn continues it, app/turns/worker.py). One
    that ended well (``status`` done) keeps its session KEEP_SECONDS for a reply to its answer (``HELD_FILE``); any
    other, or when the mark cannot be written, forgets it so the next request forks the butler's again. A no-op for
    every other topic."""
    if not core.track_of(job.topic_id, job.chat_id):
        return
    if status == "done":
        try:
            with runtime.session_lock:
                write_json(held_path(ctx.state_dir, job.topic_id),
                           {"ended_at": time.time() if now is None else now, "job_id": str(job.job_id)})
            return
        except (OSError, ValueError, TypeError) as exc:
            runtime.log(f"track session not kept job=#{job.job_id}: {type(exc).__name__}")
    try:
        with runtime.session_lock:
            forget(harness, ctx.state_dir, job.topic_id)
    except (OSError, ValueError) as exc:
        runtime.log(f"track session pointer not cleared job=#{job.job_id}: {type(exc).__name__}")
