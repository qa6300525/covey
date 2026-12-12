"""派发卡 (docs/butler.md 派发卡), when COVEY_DISPATCH_CARD=1: the card the butler's topic_send leaves when it hands work to a
topic that was there, saying how the job it handed to that topic is going, kept up to date until the conclusion comes back
and the card shrinks to one line (cards/dispatch_card.py). It is a reply in the thread of the owner's question, so the
chat's top level keeps one answer, the butler's (``created``); only a card the butler marked as a long job (``project``,
the 专项卡 it may become) is a message of its own at the top level, with the "你问" block naming his message. A topic
topic_start or topic_fork opens gets none: its thread hangs under the owner's question, or its own card is at the top level
(app/butler/butler_topics.py dispatch_card). The records of cards sent before (at the top level, start and fork ones too) still
refresh and settle as they did.

- ``created`` (called by app/butler/butler_topics.py once a topic took the work): sends the card, records it
  (core/dispatch_records.py), and makes a quote of it go to the topic (``route_message``). Never raises: the topic
  has the work already.
- ``DispatchCards`` (a feature object of the Bridge: ``threads()`` gives the refresh thread): each second it looks at the
  records still live, reads the topic's job records (no Feishu call, no lock) and draws the card; when what it would say
  differs from what it last wrote and at least ``MIN_GAP`` seconds have passed it writes the whole card (one CardKit
  write, the sequence ``reserve`` hands out first and never again, rule 3; a failed write backs off and goes on with
  the next sequence). It is the one writer of the card after ``created``.
- ``relayed`` (called by app/butler/relay_send.py in the task runner, B8): the topic's conclusion went out or was skipped.
  It only leaves a small note (core/dispatch_records.py ``mark_relayed``); the thread reads it, writes the one-line card
  and settles the record (live -> settled, rule 4). A relay that did not go out (uncertain, unsent) leaves no note, so
  the card stays as it is for the owner to see; a card whose job ended and got no note for ``TERMINAL_GRACE`` seconds
  settles as it is (no more refreshing)."""
from __future__ import annotations

import time
from pathlib import Path

from covey.app.card_publish import clock, digest_of, message_url, publish, safely, titles_of, words as _words  # noqa: F401 - re-exported
from covey.cards import answer_card
from covey.cards.dispatch_card import (DONE, FAILED, RUNNING, STEER_KIND, STOP_KIND, STOPPED, WAITING, Dispatch, dispatch_card,
                                       settled_card)
from covey.core import butler_opened
from covey.core import dispatch_records as records
from covey.core.process_env import env_flag
from covey.core import board_read, by_line, look, projects
from covey.core.card_sequence import file_card, reserve
from covey.core.checkpoint import checkpoint_steps
from covey.core.jobs import find_job_record, newest_turn, topic_job_records
from covey.core.locks import resource_lock
from covey.core.loops import every
from covey.core.metrics import run_seconds, timings_of, took_text
from covey.core.state import epoch_seconds, read_object, write_json
from covey.core.store import directory_store
from covey.core.status_line import step_text
from covey.core.butler import is_butler_topic
from covey.core.topics import message_topic, topic_label, topic_title
from covey.core.turn_words import UNSET_PHASES, ask_words, request_line
from covey.feishu.messenger import CardWriteOp, deliver_card

ENV = "COVEY_DISPATCH_CARD"
MAIN = "main-"  # A butler tool's synthetic message id: MAIN + its request's token (app/butler/butler_topics.py).
SEND = "send"  # The record's kind: topic_send's (start and fork, of cards sent before topic_send alone had one).
TICK = 1.0  # Seconds between two looks at the live records.
MIN_GAP = 2.5  # Seconds between two writes of one card (CardKit allows 10 a second; v3's finding: one in 2 to 3 is enough).
BACKOFF = 60.0  # The longest wait after a failed write (2, 4, 8 ... seconds).
LINK_RETRY = 30.0  # Seconds before a thread link that could not be read is tried again (one read of Feishu per tick at most).
TERMINAL_GRACE = 600.0  # A job ended this long with no conclusion note: its card settles as it is.
EXPIRE = 3 * 86400  # A record still live this long after it began is settled without a write.
BODY_CHARS = 300


def enabled() -> bool:
    """COVEY_DISPATCH_CARD: on unset, 0/off/false/no turn it off."""
    return env_flag(ENV, True)


KINDS = frozenset({STEER_KIND, STOP_KIND})
STOP_SHOWN = 600.0  # Seconds a stop click is shown as 正在停止 while the job's record has not said so.
# Stop clicks this Bridge passed on, (topic id, job number) -> when: the card says 正在停止 at the next tick, not once the
# task runner has written the job's record (a stalled disk can hold that write for minutes).
_stopping: dict = {}
NO_JOB = "这个话题现在没有在做的任务，上一轮已经结束了。要继续，直接在话题里发消息，或引用这张卡回复。"
LIVE_STATUS = frozenset({"queued", "running", "waiting_user", "cancel_requested"})


def stop_clicked(topic_id, job_id, now=None) -> None:
    """A 停止 on job ``job_id`` of topic ``topic_id`` (the 派发卡's or the task card's) reached this Bridge: its 派发卡 says
    正在停止 from the next tick on (``status_of``), whatever the job's record says yet. Nothing with the switch off."""
    if not enabled() or not str(job_id or "").isdigit():
        return
    now = time.time() if now is None else now
    for key, at in list(_stopping.items()):
        if now - at > STOP_SHOWN:
            _stopping.pop(key, None)
    _stopping[(str(topic_id), int(job_id))] = now


def stopping(topic_id, job, now) -> bool:
    """Whether a stop of ``job`` (its record) was clicked less than STOP_SHOWN seconds ago (``stop_clicked``)."""
    at = _stopping.get((str(topic_id), job_number(job)))
    return at is not None and now - at <= STOP_SHOWN


def following(state_dir, chat_id, topic_id, mid) -> str:
    """The token of a live 派发卡 of ``topic_id`` that follows the topic's job ``mid`` already (``current_job``), '' when
    there is none. A card whose conclusion note came is settling and follows nothing any more."""
    for path in records.live_paths(state_dir):
        saved = read_object(path)
        if (saved.get("state", records.LIVE) != records.LIVE or not saved.get("card_message_id")
                or saved.get("topic_id") != topic_id or saved.get("chat_id") != chat_id):
            continue
        token = str(saved.get("token") or path.stem)
        if records.relay_note(state_dir, token):
            continue
        if saved.get("mid") == mid or str((current_job(state_dir, saved) or {}).get("key") or "") == mid:
            return token
    return ""


def click_job(runtime, state_dir, topic_id, chat_id) -> str:
    """The job a click on a 派发卡 button acts on, as the topic is when the button is clicked (the one the card names was
    the newest when the card was last drawn: an answer to a question or a 补充 that started a turn since then makes a
    newer one, and the butler's own turn that handed the work over is a job of another topic): the newest one that
    has started (starting, running, waiting for an answer), else the newest queued one. A message queued behind the
    running turn does not take the click: 停止 stopped only the queued one and the running turn went on. The
    registry first, then the job records, as a task runner this Bridge has not adopted yet is only in
    them; '' when the topic has none."""
    live = runtime.jobs.open_in_topic(topic_id, chat_id)
    if live:  # Started: what app/runtime.py job_stage calls anything but queued (that module is not imported here).
        started = [job for job in live if job.execution_started or job.backend_control is not None]
        return str(max(int(job.job_id) for job in started or live))
    rows = [row for _, row in directory_store(Path(state_dir) / "jobs").query(
        topic_id=topic_id, chat_id=chat_id, status=LIVE_STATUS)]
    started = [job_number(row) for row in rows if row.get("status") != "queued"]
    numbers = started or [job_number(row) for row in rows]
    return str(max(numbers)) if numbers and max(numbers) > 0 else ""


def words(text, limit=BODY_CHARS) -> str:
    return _words(text, limit)


def quantize(seconds) -> str:
    """A time as the card says it, steady enough that a running card is not redrawn every second: by 10 seconds up to
    two minutes, by the minute after."""
    seconds = max(0, int(seconds))
    return took_text(seconds // 10 * 10 if seconds < 120 else seconds // 60 * 60)


# What the job records say -------------------------------------------------------------------------------------------

def job_number(job) -> int:
    try:
        return int(job.get("job_id") or 0)
    except (TypeError, ValueError):
        return 0


def current_job(state_dir, record) -> dict | None:
    """The job the card speaks of: the topic's newest turn (core/jobs.py newest_turn), from the job the dispatch started
    or joined (``mid``) on (an answer to a question starts a new one in the same topic); that job while no later turn
    is; None while the topic has none yet."""
    first = find_job_record(Path(state_dir), str(record.get("mid") or "")) if record.get("mid") else None
    if first is None:
        return None
    later = [job for job in topic_job_records(Path(state_dir), str(record.get("topic_id") or ""))
             if job_number(job) >= job_number(first)]
    return newest_turn(later) or first


def question_words(state_dir, topic_id) -> str:
    from covey.core import waiting
    from covey.core.store import directory_store

    rows = [row for _, row in directory_store(Path(state_dir) / "questions").query(topic_id=topic_id, status="pending")]
    shown = [row for row in rows if waiting.classify_question(row).asks_owner or not row.get("display_pending")]
    shown.sort(key=lambda row: row.get("created_at") or 0, reverse=True)
    return ask_words(shown[0]) if shown else ""


ASK_WORDS = "要你定："  # Before a waiting job's question in the fold (docs/ui.md 5.2: 问题卡的“要你定：xxx”).


def status_of(state_dir, record, job, now) -> tuple[str, str]:
    """(the card's state word, what the fold says) of the dispatch ``record`` whose job is ``job``: the words of
    core/look.py STATES (a job that failed, was interrupted or stopped by a guard, a group member or 代答 停住了, the
    owner's own stop and a project lead's 已停止, core/look.py record_tone); why it stopped as the 看板 says it
    (core/board_read.py ended_line) when its record has no status line."""
    from covey.core import waiting
    from covey.core.store import directory_store

    if job is None:
        return (RUNNING, "排队中，还没开始") if record.get("starts") else (WAITING, "等你在话题里点启动卡上的开始")
    status, message = str(job.get("status") or ""), words(job.get("status_message"))
    topic_id = record.get("topic_id")
    if not topic_id:
        topic_id = job.get("topic_id")
    topic_qs = ([row for _, row in directory_store(Path(state_dir) / "questions").query(topic_id=topic_id, readonly=True)]
                if topic_id and status in ("waiting_user", "running") else ())
    wait = waiting.waiting_on((job,), topic_qs) if topic_qs or status == "waiting_user" else None
    if status == "waiting_workspace":
        return WAITING, "等你在话题里点启动卡上的开始"
    if status == "waiting_user":
        if wait is not None and wait.only_set_aside:
            return DONE, message or "暂不处理"
        if wait is not None and wait.party == waiting.LEAD:
            return RUNNING, "等待负责人分流"
        if wait is not None and wait.kind in (waiting.KIND_UNCERTAIN, waiting.KIND_SUBMITTING):
            return RUNNING, "回答提交中"
        asked = ask_words(wait.question) if wait is not None and wait.question is not None else question_words(state_dir, topic_id)
        return WAITING, ASK_WORDS + asked if asked else message or "有问题要你定"
    if status == "running" and wait is not None and wait.actionable_owner and wait.question is not None:
        asked = ask_words(wait.question)
        return WAITING, ASK_WORDS + asked if asked else message or "有问题要你定"
    if status == "done":
        return DONE, message or "做完了"
    if status in ("failed", "interrupted", "cancelled"):
        chosen = look.record_tone(job) == "cancelled"
        return (STOPPED if chosen else FAILED), message or board_read.ended_line(job, now) or look.word(
            "cancelled" if chosen else "stopped")
    # The step under way, as the butler's snapshot says it (app/butler/butler.py snapshot_groups), else the phase.
    if status == "cancel_requested" or stopping(record.get("topic_id"), job, now):
        return RUNNING, "正在停…"
    step, doing = step_text(checkpoint_steps({"steps": job.get("steps")}), job.get("step_times"), now)
    phase = str(job.get("phase") or "")
    phase = "" if phase in UNSET_PHASES else phase
    return RUNNING, step if doing else ("阶段：" + phase if phase else message or "处理中")


def figures(state_dir, record, job, status, now, took, titles) -> tuple[tuple, tuple]:
    """(输入 parts, 输出 parts) of the card's box, from the job record alone."""
    job = job or {}
    harness = job.get("harness_id") or job.get("backend") or ""
    model = str(job.get("model") or "").rsplit(" · ", 1)[-1]
    effort = str(job.get("effort") or "").strip()
    workspace = str(job.get("workspace_name") or "")
    inputs = [part for part in (titles.get(harness, harness), model, f"{answer_card.BUDGET_WORD} {effort}" if effort else "",
                                workspace) if part]
    if status in (RUNNING, WAITING):
        parts = [answer_card.figure("开始", clock(record.get("started_at")))] + (
            [answer_card.figure("已运行", took)] if took else [])
        lines = answer_card.RUNNING_LINES
    else:
        parts = [answer_card.figure("用时", took)] if took else []
        lines = answer_card.ENDED_LINES
    tokens = job.get("context_tokens")
    if type(tokens) is int and tokens > 0:
        parts.append(answer_card.figure("上下文", f"{tokens // 1000}k"))
    return tuple(inputs), tuple(answer_card.output_lines(parts, lines))


def stopped_by(state_dir, record, job, status) -> str:
    """In a group, who stopped the card's job and when (core/by_line.py), from the click its record keeps; '' otherwise."""
    source = str((job or {}).get("cancel_requested_by") or "")
    if status not in (STOPPED, FAILED) or source not in ("card", "member", "web"):
        return ""
    return by_line.line(Path(state_dir), str(record.get("chat_id") or ""), str(job.get("cancel_requested_by_id") or ""),
                        job.get("cancel_requested_at"), by_line.WEB if source == "web" else "")


def facts(state_dir, record, now, titles, url="") -> Dispatch:
    """What the card of ``record`` says now."""
    topic = str(record.get("topic_id") or "")
    job = current_job(state_dir, record)
    status, body = status_of(state_dir, record, job, now)
    # A job that ended is timed to when it did (its record's last write), not to now: its card stops changing.
    at = (epoch_seconds((job or {}).get("updated_at")) or now) if status in (DONE, FAILED, STOPPED) else now
    seconds = run_seconds(timings_of(job or {}), None, at)
    if seconds is None:
        seconds = at - float(record.get("started_at") or at)
    took = quantize(seconds) if job is not None or status != WAITING else ""
    inputs, outputs = figures(state_dir, record, job, status, now, took, titles)
    label, title = topic_label(Path(state_dir), topic), topic_title(Path(state_dir), topic)
    return Dispatch(token=str(record.get("token") or ""), topic_id=topic, request=str(record.get("request") or ""),
                    status=status, label=label, title=title, who=look.speaker("topic", label=label, title=title),
                    workspace=str((job or {}).get("workspace_name") or ""), started=clock(record.get("started_at")),
                    took=took, body=body, inputs=inputs, outputs=outputs,
                    job_id=str(job_number(job)) if job is not None and job_number(job) else "", url=url,
                    ask_at=str(record.get("ask_at") or ""), ask_url=str(record.get("ask_url") or ""),
                    threaded=bool(record.get("in_thread")), by=stopped_by(state_dir, record, job, status))


# Sending the card ---------------------------------------------------------------------------------------------------

def request_words(state_dir, job_key) -> str:
    """The owner's words the butler job ``job_key`` started from, one line."""
    record = find_job_record(Path(state_dir), str(job_key or "")) or {}
    return request_line(record.get("user_text")) or str(record.get("title") or "")


def ask_of(env, state, job_key) -> dict:
    """{ask_at, ask_url} of the butler job ``job_key``'s owner message: when he wrote it and the link that opens it at
    its place in the chat (app/turns/answer_cards.py ask_url, one read of Feishu, kept under the topic); '' for what cannot be
    read: the "你问" block then has no link."""
    from covey.app.turns import answer_cards
    from covey.core.state import epoch_seconds

    record = find_job_record(state, str(job_key or "")) or {}
    at = epoch_seconds(record.get("created_at")) or 0
    try:
        url = answer_cards.ask_url(state, record, profile=env.profile, log=env.runtime.log) if record else ""
    except Exception as exc:  # noqa: BLE001 - the block without its link
        env.runtime.log(f"dispatch card ask link failed: {type(exc).__name__}")
        url = ""
    return {"ask_at": clock(at), "ask_url": url}


def created(env, request, topic_id, job_key="", *, token, mid="", project=False) -> str:
    """Send the card of the work ``request`` (the butler's topic_send) handed to topic ``topic_id``; the record's token,
    '' when there is none. ``job_key``: the butler job (default the request's); ``mid``: the key of the topic's running
    job a 补充 went into (default the turn the request started, "main-" + ``token``, the request's: app/butler/butler_topics.py
    request_token). Once a request: a second call finds the card sent. Does nothing with the switch off, or when the
    owner's message is not known. Never raises. ``project``: the butler said this work is a long job (topic_send with
    ``project``): ``upgrade_hint.project`` in the record, which app/project/projects.py reads (COVEY_PROJECT_UPGRADE).

    Where it goes, decided once (the record's ``in_thread``): a reply in the thread of the owner's question, which the
    butler's turn answered with its own words at the top level, so his question gets one answer there and the card hangs
    under it as a new topic's thread does. A quote of the card goes to the topic (``route_message``); a message written in
    that thread quoting nothing goes to the butler, the thread's root being his question (app/butler/butler.py app_for), which
    hands it on. None when the question's thread is another topic's already (a topic_start of the same turn took it: the
    hook under his message names this topic, app/butler/butler_reply.py). With ``project`` the card stays a message of its own at
    the top level, as the 专项卡 it may become."""
    if not enabled():
        return ""
    return safely(env, lambda: _created(env, request, topic_id, job_key or request.job_key, token, mid, project),
                  f"dispatch card failed topic={str(topic_id)[:12]}")


def opened_turn(state_dir, mid) -> bool:
    """Whether ``mid``, a job's message id, is the turn the butler's topic_start or topic_fork queued ("main-" + the token
    of its request, core/butler_opened.py): a turn with no 派发卡 (app/butler/butler_topics.py dispatch_card)."""
    mid = str(mid or "")
    if not mid.startswith(MAIN):
        return False
    record = butler_opened.by_token(state_dir, mid[len(MAIN):])
    return bool(record) and butler_opened.kind_of(record) in (butler_opened.START, butler_opened.FORK)


def _created(env, request, topic_id, job_key, token, mid, project=False) -> str:
    from covey.app.butler.relay_targets import said_message

    chat, state = env.chat(), Path(env.state_dir)
    # The owner's question the card goes under: the turn's message the call names (``message``, T957), else its first.
    owner = said_message(state, job_key, (getattr(request, "args", None) or {}).get("message"))
    if not chat or not owner or not topic_id:
        return ""
    path = records.record_path(state, token)
    record = read_object(path)
    if record.get("card_message_id"):
        return token  # The same request again: the card is there.
    kept = following(state, chat, topic_id, mid) if mid and not record else ""
    if kept:
        # A 补充 into a job whose card is out already: that card follows it, a second one would say the same and never
        # get the conclusion's note (it goes to the token of the job's own request).
        env.runtime.log(f"dispatch card kept topic={str(topic_id)[:12]} token={kept[:8]}")
        return kept
    if mid and not record and opened_turn(state, mid):
        # A 补充 into the turn topic_start or topic_fork opened: that turn shows in its own thread and has no card, and
        # one for the 补充 would never get the conclusion's note either.
        env.runtime.log(f"dispatch card skipped topic={str(topic_id)[:12]}: a supplement to the turn the topic opened with")
        return ""
    held = message_topic(state, chat, owner)
    if not record and not project and held and not is_butler_topic(held, chat):
        # The question hangs another topic's thread (topic_start of this turn took it): no card in that thread, and none
        # at the top level beside the butler's answer either.
        env.runtime.log(f"dispatch card skipped topic={str(topic_id)[:12]}: the question's thread is another topic's")
        return ""
    if not record:
        record = records.new_record(token=token, chat_id=chat, topic_id=topic_id, job_key=job_key,
                                    mid=mid or MAIN + token, kind=SEND, owner_message=owner,
                                    request=request_words(state, job_key), starts=True, in_thread=not project,
                                    rounds=records.rounds_for(state, owner, topic_id), **ask_of(env, state, job_key))
        if project:
            record["upgrade_hint"]["project"] = True
        write_json(path, record, ensure_ascii=False, indent=1)
    card = dispatch_card(facts(state, record, time.time(), titles_of(env.topics)))

    def saved(card_id):
        record["card_id"] = card_id  # Kept before the send: a second try sends this same card.
        write_json(path, record, ensure_ascii=False, indent=1)

    def store(card_id, message, digest):
        record.update(card_id=card_id, card_message_id=message, digest=digest, wrote_at=time.time())
        write_json(path, record, ensure_ascii=False, indent=1)
    # A quote of the card goes to the topic (the owner's reply to it is a word to the job), as the hook's does.
    sent = publish(env, state, chat, card, env.voice.key("main-dispatch", token), card_id=record.get("card_id", ""),
                   on_created=saved, record=store, topic=topic_id, route_chat=chat,
                   reply_to=owner if record.get("in_thread") else "",
                   not_sent=f"dispatch card not sent topic={str(topic_id)[:12]}",
                   sent=f"dispatch card sent topic={str(topic_id)[:12]} "
                        f"{'in the question thread' if record.get('in_thread') else 'at the top level'} message=")
    return token if sent else ""


def relayed(state_dir, target, outcome, state, message_id="", reason="") -> None:
    """The relay of ``target`` (app/butler/relay_targets.py) ended in ``state``, "sent" (``message_id`` the conclusion) or
    "skipped"; leaves the note the refresh thread settles the card with (B8). Called in the task runner: only a note, no
    Feishu call. Does nothing with the switch off. Never raises."""
    if not enabled():
        return
    try:
        records.mark_relayed(state_dir, str((target or {}).get("token") or ""), outcome=outcome, state=state,
                             message_id=message_id, reason=reason)
    except Exception:  # noqa: BLE001 - the relay went out; the card settles on its own
        return


class DispatchCards:
    """The Bridge's feature object (app/unified.py PARTS ``dispatch_cards``): the refresh thread, off unless the switch
    is on, and nothing else (no menu item, no click it claims: the buttons route as a topic's)."""
    name = "dispatch_cards"

    def __init__(self, runtime, messenger, voice, titles=None) -> None:
        self.runtime, self.messenger, self.voice = runtime, messenger, voice
        self.titles = titles or {}
        self.done: set = set()  # Tokens whose record is settled: not read again.
        self.sched: dict = {}  # token -> {digest, wrote, next, failures, url, link_at}

    def threads(self):
        return ((self.name, self.run),) if enabled() else ()

    def run(self, ctx) -> None:
        every(self.runtime, TICK, self.tick, args=(ctx,), isolate=self.name)

    def tick(self, ctx, now=None) -> None:
        """One look at every live record: draw what changed, settle what ended."""
        now = time.time() if now is None else now
        for path in records.live_paths(ctx.state_dir):
            if path.stem in self.done:
                continue
            record = read_object(path)
            if not record or not record.get("card_message_id") or not record.get("card_id"):
                continue  # Still being sent (created), or not a record.
            if record.get("state") == records.SETTLED:
                self.done.add(path.stem)
                continue
            try:
                self.refresh(ctx, path, record, now)
            except Exception as exc:  # noqa: BLE001 - the others still refresh
                self.runtime.log(f"dispatch card refresh failed token={path.stem[:8]}: {type(exc).__name__}")

    def refresh(self, ctx, path, record, now) -> None:
        token = str(record.get("token") or path.stem)
        seen = self.sched.setdefault(token, {"digest": str(record.get("digest") or ""), "wrote": float(record.get("wrote_at") or 0),
                                             "next": 0.0, "failures": 0, "url": str(record.get("thread_url") or ""),
                                             "link_at": 0.0})
        if now < seen["next"]:
            return
        if now - float(record.get("started_at") or now) > EXPIRE:
            return self.finish(path, record, "expired")
        note = records.relay_note(ctx.state_dir, token)
        if note:
            return self.settle(ctx, path, record, seen, note, now)
        url = self.thread_url(ctx, record, seen, now)
        view = facts(ctx.state_dir, record, now, self.titles, url)
        card = dispatch_card(view)
        digest = digest_of(card)
        if digest == seen["digest"]:
            self.ended_long_ago(path, record, view, seen, now)
            return
        if now - seen["wrote"] < MIN_GAP:
            return
        if self.write(ctx, path, record, seen, card, now):
            record.update(digest=digest, thread_url=url)
            seen["digest"] = digest
            if not projects.enabled():
                write_json(path, record, ensure_ascii=False, indent=1)
                return
            with resource_lock("record", str(path)):  # Only a project's upgrade settles a record under a refresh's hands.
                if read_object(path).get("state") == records.SETTLED:
                    return  # Settled while this wrote (app/project/projects.py: the card became a project's): not written live again.
                write_json(path, record, ensure_ascii=False, indent=1)

    def ended_long_ago(self, path, record, view, seen, now) -> None:
        """A card of a job that ended, drawn as it ended and unchanged since, whose conclusion note never came (the relay
        did not go out, or its turn is none the butler relays): settled as it is after TERMINAL_GRACE."""
        if view.status not in (DONE, FAILED, STOPPED):
            seen.pop("ended", None)
            return
        seen.setdefault("ended", now)
        if now - seen["ended"] > TERMINAL_GRACE:
            self.finish(path, record, "ended")

    def thread_url(self, ctx, record, seen, now) -> str:
        """The link that opens the topic's thread, read from Feishu once (app/topic_links.py keeps what it read); a read that
        failed is tried again after LINK_RETRY, and one read a tick at most."""
        if seen["url"] or now < seen["link_at"]:
            return seen["url"]
        seen["link_at"] = now + LINK_RETRY
        from covey.app.topic_links import topic_thread_link

        url, _ = topic_thread_link(ctx.state_dir, record["topic_id"], profile=ctx.profile)
        seen["url"] = url or ""
        return seen["url"]

    def write(self, ctx, path, record, seen, card, now) -> bool:
        """One whole-card write: the sequence reserved first (saved in the record before the request goes out), never
        reused; false, with the next try pushed back, when CardKit did not confirm."""
        handle = file_card(path, record, shared=False)
        with handle.lock:
            if projects.enabled() and read_object(path).get("state") == records.SETTLED:
                # Settled while this tick waited for the card's lock (app/project/projects.py upgrade made the card a project's, or
                # merged it): the card is not this record's to write any more, and its sequence is the project's.
                self.done.add(path.stem)
                return False
            sequence = reserve(handle)
            result = deliver_card(self.messenger, CardWriteOp.PUT, ctx.profile,
                                  card_id=record["card_id"], card=card, sequence=sequence,
                                  key=f"main-dispatch-{str(record.get('token'))[:20]}-{sequence}", timeout=3)  # taste: ignore[TASTE017]
        if not result.ok:
            seen["failures"] += 1
            seen["next"] = now + min(BACKOFF, 2.0 ** seen["failures"])
            self.runtime.log(f"dispatch card not written token={str(record.get('token'))[:8]} failures={seen['failures']}")
            return False
        seen["failures"], seen["wrote"], seen["next"] = 0, now, 0.0
        return True

    def settle(self, ctx, path, record, seen, note, now) -> None:
        """B8: the conclusion went out (or the owner stopped the job himself): the card becomes one line, then the record
        settles. A write that fails is tried again; the record stays live until it is."""
        job = current_job(ctx.state_dir, record)
        status, reason = status_of(ctx.state_dir, record, job, now)
        if note.get("state") == "skipped":
            status = STOPPED
        elif note.get("outcome") == "done" or status == DONE:
            status = DONE
        elif status not in (FAILED, STOPPED):
            status = FAILED
        url = ""
        if status == DONE and note.get("message_id"):
            url = self.message_url(ctx, record, note["message_id"])
        topic = str(record.get("topic_id") or "")
        label = topic_label(Path(ctx.state_dir), topic)
        card = settled_card(status, record.get("request"), url=url, reason=words(reason, 60) if status != DONE else "",
                            label=label, threaded=bool(record.get("in_thread")), title=topic_title(Path(ctx.state_dir), topic))
        if self.write(ctx, path, record, seen, card, now):
            self.finish(path, record, "relay", digest=digest_of(card))

    def message_url(self, ctx, record, message_id) -> str:
        """The link that opens the conclusion message at its place in the chat; '' when it cannot be read."""
        return message_url(ctx, record, message_id, "topic_id")

    def finish(self, path, record, why, **fields) -> None:
        """The record live -> settled (rule 4), kept so; never refreshed again."""
        with resource_lock("record", str(path)):
            record = read_object(path) or record
            if record.get("state") == records.SETTLED:
                self.done.add(path.stem)
                return
            records.transition(record, records.SETTLED)
            record.update(settled_at=time.time(), settled_by=why, **fields)
            write_json(path, record, ensure_ascii=False, indent=1)
        self.done.add(path.stem)
        self.runtime.log(f"dispatch card settled token={path.stem[:8]} by={why}")
