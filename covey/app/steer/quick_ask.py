"""忙时快问 (docs/architecture.md 忙时快问, COVEY_QUICK_ASK with 协作 on): the owner asks how a topic stands in its thread while it
runs a long turn, and a read-only look answers him there at once, instead of his question going into the running turn as a
补充 whose answer comes only when that turn ends (T1213).

- **Taken** (``take``, app/app.py handle_event, before the message is written into the topic's history or queued): only what
  core/quick_ask.py ``status_query`` is sure only asks how it stands, from the owner, in his private chat, with no
  attachment and not quoted from the top level; the topic a participant of 协作 that may be asked (app/collab/collab_checks.py
  ``helper_refusal``: its Harness declares ``collab`` and ``read_only``, not 代答, not on a device), running a task for
  QUICK_AFTER seconds at least, with no other look open. Anything else, or anything that fails before the look is queued,
  goes on as before (a 补充 of the running turn): ``take`` is False.
- **The look**: a 协作 ask's turn (turn source ``collab_ask``, hard read only, no checkpoint) in a 咨询通道 of its own
  (app/collab/collab_channel.py: a fork of the topic's session from before the running turn, or its record and its native
  conversation read off this machine's files), told the owner's question and what the Bridge reads of the running task now
  (app/turns/stuck_check.py ``facts``). It runs beside the topic's turn (another topic for the scheduler), and nothing of the
  topic changes: its history, session, records and running turn are as they were.
- **Answered** (``settle``, from app/collab/collab_flow.py ``after_runner`` for an ask whose collaboration is a look's):
  its authorized reply (rule 5) on a card in the topic's thread (cards/quick_ask.py) that says it is a read-only look, did
  not interrupt the running task and did not hand his words to it. The record says answered before the card goes (rule 1);
  a card that did not go is not sent again, and his words are handed on instead (below), so they are never lost.
- **Not answered**: a look that ended without a reply, never ran (LOST_SECONDS) or did not answer in WINDOW_SECONDS
  (``tick``; a late answer is dropped) hands his words on at once, as they would have gone without the look, and its card
  says so.
- **交给它补充** (``claim``, app/unified.py PANELS): the owner's only, once; his message goes on as it would have
  (app/app.py handle_event with ``again``: no second pass through the answers, no look): into the running task as a 补充,
  else queued as the topic's next turn.

Records: ``<state>/quick-asks/<id>.json`` (FOLDER), written by the Bridge alone under their record lock."""
from __future__ import annotations

import hashlib
import time
from pathlib import Path

from covey.app.card_lanes import after_ack
from covey.app.collab import collab_channel
from covey.feishu.messenger import CardWriteOp, deliver_card
from covey.app.collab import collab_checks as checks
from covey.app.runtime import job_stage, supplement_target_of
from covey.app.turns import stuck_check
from covey.cards import quick_ask as cards
from covey.core import collab, inbound_ledger, turn_source
from covey.core import quick_ask as rules
from covey.core.history_storage import append_history
from covey.core.jobs import find_job_record
from covey.core.locks import resource_lock
from covey.core.metrics import run_start
from covey.core.state import claim_once, read_for_write, read_object, write_json
from covey.core.statuses import ENDED
from covey.core.text import cut
from covey.core.topics import load_topic, remember_topic_message, topic_label

FOLDER = "quick-asks"
PREFIX = "quick-"  # A look's id, and its 协作 id in its turn source: no collaboration record has one.
ASKED = "asked"  # Its turn queued; then cards.ANSWERED or cards.FAILED.
QUICK_AFTER = 60  # Seconds a topic's task has run before a question in its thread is a look's.
LOST_SECONDS = 600  # A look whose turn has no record this long after it was queued never ran.
WINDOW_SECONDS = 1800  # A look not answered this long after it was asked has failed: his words are handed on, a late answer dropped.
KEPT_SECONDS = 7 * 86400
INBOUND = "inbound-messages"
HEAD = ("[Bridge 只读快查] 用户在你的话题串里问了一句，你的话题正在跑任务 #{job}，这一轮不打断它。"
        "这一轮在你自己会话的一个只读分叉里跑：原来的会话、在跑的任务和手上的事都不受影响；"
        "你的回复会作为只读快查直接发到话题串，不交给在跑的任务。只回答用户问的：先说结论（现在到哪、还要多久、结论是什么），"
        "再给依据；在跑的任务最新做到哪，以下面 Bridge 读到的实时进展为准，你的会话分叉可能停在这一轮开始之前。")
QUESTION = "用户的问题：\n{text}"
LIVE = "Bridge 读到的任务 #{job} 实时进展（{at}）：\n{lines}"


def enabled(environ=None) -> bool:
    """忙时快问随协作默认开启。"""
    return turn_source.enabled()


def is_look(collab_id) -> bool:
    return isinstance(collab_id, str) and collab_id.startswith(PREFIX)


def look_id(topic, message) -> str:
    return PREFIX + hashlib.sha256(f"{topic}\0{message}".encode()).hexdigest()[:16]


def path(state_dir, qid) -> Path:
    if not is_look(qid) or not qid[len(PREFIX):].isalnum():
        raise ValueError(f"not a look: {qid!r}")
    return Path(state_dir) / FOLDER / f"{qid}.json"


def read(state_dir, qid) -> dict:
    try:
        found = read_object(path(state_dir, qid))
    except ValueError:
        return {}
    return found if found.get("id") == qid else {}


def change(state_dir, qid, edit) -> dict | None:
    """``edit(record)`` under the record's lock; the record it wrote, None when ``edit`` returned None (nothing written)."""
    where = path(state_dir, qid)
    with resource_lock("record", str(where)):
        current = read_for_write(where)  # Unreadable is raised, and nothing written over what could not be read.
        changed = edit(current)
        if changed is None:
            return None
        changed["updated_at"] = round(time.time(), 3)
        where.parent.mkdir(parents=True, exist_ok=True)
        write_json(where, changed, ensure_ascii=False, indent=1)
        return changed


def looks(state_dir) -> list:
    folder = Path(state_dir) / FOLDER
    found = []
    for item in sorted(folder.glob(PREFIX + "*.json")) if folder.is_dir() else ():
        record = read_object(item)
        if is_look(record.get("id")):
            found.append(record)
    return found


class QuickAsk:
    """忙时快问. ``runtime``: the jobs, the owner, the log. ``topics``: the Harnesses' apps. ``messenger``, ``voice``: the card.
    ``collab``: app/collab/collab_flow.py Collaboration (``reply_text``: an ask's turn's authorized reply)."""

    def __init__(self, runtime, topics, messenger, voice, collab_flow) -> None:
        self.runtime, self.topics, self.messenger, self.voice = runtime, topics, messenger, voice
        self.collab = collab_flow

    # Taken ---------------------------------------------------------------------------------------------------------------

    def take(self, app, ctx, event, text) -> bool:
        """Whether the owner's ``text`` (``event``, ctx's topic) is answered by a read-only look instead (the module). False
        leaves it to go on as before; it never raises."""
        if getattr(self.runtime, "in_runner", False) or not enabled():
            return False
        try:
            return self._take(app, ctx, event, text)
        except Exception as exc:  # noqa: BLE001 - it goes on as a 补充, as before
            self.runtime.log(f"quick ask not taken: {type(exc).__name__}: {str(exc)[:160]}")
            return False

    def target(self, ctx, chat, topic):
        """The topic's running task a look may stand beside, None when there is none (or it began under QUICK_AFTER ago)."""
        target = supplement_target_of(self.runtime.jobs.topic_jobs(topic, chat), job_stage)
        if target is None or job_stage(target) != "running":
            return None
        begun = run_start(getattr(target, "timings", None))
        if begun is None or time.time() - begun < QUICK_AFTER:
            return None
        return target

    def _take(self, app, ctx, event, text) -> bool:
        chat, sender = str(event.get("chat_id") or ""), str(event.get("sender_id") or "")
        message, topic, state = str(event.get("message_id") or ""), str(getattr(ctx, "topic_id", "") or ""), Path(ctx.state_dir)
        access = self.runtime.access
        if not message or not topic or not access.is_owner(sender) or not access.agent_chat(chat):
            return False
        if not rules.status_query(text):
            return False
        who = checks.participant(state, chat, topic)
        if who is None or who.role != collab.TOPIC:
            return False
        if checks.helper_refusal(self.topics, state, chat, collab.Participant("", collab.TOPIC), topic, owner_named=True):
            return False
        qid = look_id(topic, message)
        if read(state, qid).get("state") == ASKED:
            return True  # The same message seen again (a replay): its look is there already.
        running = self.target(ctx, chat, topic)
        if running is None:
            return False
        if any(record.get("topic") == topic and record.get("state") == ASKED for record in looks(state)):
            return False  # One look at a time: this one waits as a 补充.
        now = round(time.time(), 3)
        record = {"id": qid, "topic": topic, "chat_id": chat, "message_id": message, "text": cut(text, 400),
                  "job": running.job_id, "state": ASKED, "created_at": now, "event": event,
                  "ask_message": collab.ask_message(qid)}

        def create(current):
            return None if current.get("state") == ASKED else dict(record)
        if change(state, qid, create) is None:
            return True  # Seen meanwhile by another delivery of the same message.
        job = None
        try:
            job = self.queue(ctx, record, running)
        except Exception as exc:  # noqa: BLE001 - nothing queued: it goes on as a 补充
            self.runtime.log(f"quick ask not queued topic={topic[:12]}: {type(exc).__name__}: {str(exc)[:160]}")
        if job is None:
            change(state, qid, lambda current: {**current, "state": cards.FAILED, "why": "没有排上"})
            return False
        inbound_ledger.note(state, message, "quick_ask", topic_id=topic, event=event)
        try:
            self.messenger.react(ctx.profile, message, "OnIt")
        except Exception:  # noqa: BLE001 - the answer is the receipt
            pass
        self.runtime.log(f"quick ask taken topic={topic[:12]} job=#{running.job_id} look={qid[-8:]}")
        return True

    def queue(self, ctx, record, running):
        """The look's turn queued in its own 咨询通道 (as app/collab/collab_flow.py _queue_ask queues an ask's); the job."""
        state, chat, topic = Path(ctx.state_dir), record["chat_id"], record["topic"]
        data = load_topic(state, topic)
        app = self.topics.apps.get(data.get("harness_id") or "")
        if app is None:
            return None
        channel = collab_channel.open_channel(state, chat, {"id": record["id"], "integrator": {"key": topic}}, topic,
                                              str(data.get("root_id") or ""))
        message = record["ask_message"]
        text = self.ask_text(state, record, running)
        remember_topic_message(state, channel, chat, message)
        target = app.submission.event_context(app.harness.context, {"chat_id": chat, "message_id": message})
        if target.topic_id != channel:
            return None
        source = turn_source.make(turn_source.ASK, asserted_by=turn_source.PARTY_OWNER,
                                  origin={"topic": topic, "chat": chat, "message_id": record["message_id"]},
                                  collab=record["id"], ask=record["id"])
        if app.submission.precheck(target, chat, message):
            return None  # Refused by the channel's model settings, said there: no history line left behind.
        append_history(target.history_path, "user", text, {"message_id": message, "chat_id": chat})
        return app.submission.enqueue_chat_job(target, text, chat, message, prompt_content=text,
                                               sender_id=self.runtime.owner_open_id or "", source=source)

    def ask_text(self, state, record, running) -> str:
        parts = [HEAD.format(job=running.job_id), QUESTION.format(text=record["text"])]
        try:
            found = stuck_check.facts(state, find_job_record(state, running.message_id) or {"key": ""})
            lines = stuck_check.facts_lines(found)
        except Exception:  # noqa: BLE001 - the look answers from the session and the record alone
            lines = []
        if lines:
            parts.append(LIVE.format(job=running.job_id, at=time.strftime("%H:%M"), lines="\n".join(f"- {line}" for line in lines)))
        return "\n\n".join(parts)

    # Answered ------------------------------------------------------------------------------------------------------------

    def settle(self, ctx, job) -> bool:
        """An ask's turn ended (``job`` its record): whether it was a look's (then it is handled here, whatever came of it)."""
        source = turn_source.of(job) or {}
        qid = str(source.get("collab") or "")
        if not is_look(qid):
            return False
        if job.get("status") not in ENDED:
            return True
        text = self.collab.reply_text(ctx, job) if self.collab is not None else ""
        why = "" if text else "这一轮停住了，没答完"
        self.finish(ctx, qid, job.get("message_id"), text, why)
        return True

    def finish(self, ctx, qid, ask_message, text, why) -> bool:
        """The look answered (``text``) or failed (``why``): its record first, then its card (rule 1); once. Not answered,
        or its card not sent, the owner's words are handed on (``hand_on``): never lost."""
        state = Path(ctx.state_dir)
        done = cards.ANSWERED if text else cards.FAILED

        def move(current):
            if current.get("state") != ASKED or (ask_message and current.get("ask_message") != ask_message):
                return None
            return {**current, "state": done, "answer": cut(text, cards.ANSWER_CHARS) if text else "", "why": why,
                    "settled_at": round(time.time(), 3), **({} if text else {"handed_at": round(time.time(), 3)})}
        record = change(state, qid, move)
        if record is None:
            return False
        view = {"id": qid, "job": record.get("job"), "state": done, "text": record["answer"] if text else why}
        if not text:
            view["handed"] = self.hand_on(ctx, record, "")  # As it would have gone without the look.
        sent = []
        data = load_topic(state, record["topic"])
        words = (f"只读快查（没有打断在跑的 #{record.get('job')}）：" + cut(text, 600)) if text else f"只读快查没查到：{why}"
        ok = self.messenger.send_message(ctx.profile, record["chat_id"], words, self.voice.safe_key(self.voice.key("quick-ask", qid)),
                                         reply_to_message_id=str(data.get("root_id") or ""), voice=self.voice,
                                         card=cards.quick_card(view), on_card=sent.append)
        if not ok:
            self.runtime.log(f"quick ask card not sent look={qid[-8:]}")
            if text and change(state, qid, lambda current: None if current.get("handed_at")
                               else {**current, "handed_at": round(time.time(), 3)}) is not None:
                self.hand_on(ctx, record, "")  # His question unanswered where he sees it: it goes on as before.
            return False
        change(state, qid, lambda current: {**current, "card": sent[0] if sent else "", "view": view})
        if text:
            try:
                self.messenger.react(ctx.profile, record["message_id"], "DONE")
            except Exception:  # noqa: BLE001 - the card is the answer
                pass
        self.runtime.log(f"quick ask {done} look={qid[-8:]}")
        return True

    def tick(self, ctx, now=None) -> None:
        """Each tick of 协作's thread: a look whose turn ended unseen is settled from its record, one that never ran or waited
        WINDOW_SECONDS says it failed, a settled one older than KEPT_SECONDS goes."""
        now = time.time() if now is None else now
        state = Path(ctx.state_dir)
        for record in looks(state):
            try:
                age = now - float(record.get("created_at") or 0)
                if record.get("state") != ASKED:
                    if age > KEPT_SECONDS:
                        path(state, record["id"]).unlink(missing_ok=True)
                    continue
                job = find_job_record(state, record.get("ask_message") or "")
                if job and job.get("status") in ENDED:
                    self.settle(ctx, job)
                elif (not job and age > LOST_SECONDS) or age > WINDOW_SECONDS:
                    self.finish(ctx, record["id"], "", "", "这次只读快查没跑起来" if not job else "这次只读快查太久没答上来")
            except Exception as exc:  # noqa: BLE001 - the others are looked at all the same
                self.runtime.log(f"quick ask look failed: {type(exc).__name__}: {str(exc)[:160]}")

    # 交给它补充 ---------------------------------------------------------------------------------------------------------

    @staticmethod
    def matches(raw):
        return isinstance(raw, dict) and raw.get("kind") in cards.KINDS

    def claim(self, ctx, event, raw, owner):
        """交给它补充 (app/unified.py PANELS), else None: the owner's only, once; his message goes on as it would have."""
        if not self.matches(raw):
            return None
        if not owner:
            return "owner_only"
        event_id = str(event.get("event_id") or "")
        if not event_id or not claim_once(Path(ctx.state_dir) / INBOUND, "quick-" + event_id):
            return "duplicate"
        state, qid = Path(ctx.state_dir), str(raw.get("quick") or "")
        try:
            path(state, qid)
        except ValueError:
            return "quick_bad_value"

        def hand(current):
            if not current or current.get("handed_at") or current.get("state") == ASKED:
                return None  # Handed on already, or not answered yet (its card is not there either).
            return {**current, "handed_at": round(time.time(), 3)}
        record = change(state, qid, hand)
        if record is None:
            return "quick_handed"
        message = str(event.get("message_id") or "")
        after_ack(lambda: self.hand_on(ctx, record, message))
        return "quick_hand"

    def hand_on(self, ctx, record, card_message) -> str:
        """The owner's message, as it came, through its topic's app without the look (``again``): a 补充 of the running task,
        else the topic's next turn. With ``card_message`` (交给它补充) the card says so; the words said either way."""
        state, topic, chat = Path(ctx.state_dir), record["topic"], record["chat_id"]
        found = self.topics.target(state, topic, chat)
        label = topic_label(state, topic) or "这个话题"
        words = f"没交出去：{label} 现在收不了消息，在话题里再说一次。"
        if found is not None:
            app, target, _ = found
            try:
                app.handle_event(dict(record.get("event") or {}), target, again=True)
                words = f"已把你这句话交给 {label}：在跑就补充给它，没在跑就排成下一轮。"
            except Exception as exc:  # noqa: BLE001 - said on the card and in the log
                self.runtime.log(f"quick ask not handed on look={record['id'][-8:]}: {type(exc).__name__}: {str(exc)[:160]}")
        self.runtime.log(f"quick ask handed on look={record['id'][-8:]}")
        if not card_message:
            return words
        view = {**(record.get("view") or {"id": record["id"], "job": record.get("job"), "text": record.get("answer")}),
                "state": cards.HANDED, "handed": words}
        change(state, record["id"], lambda current: {**current, "view": view})
        if not deliver_card(self.messenger, CardWriteOp.PATCH, ctx.profile, message_id=card_message,
                            card=cards.quick_card(view)).ok:
            self.runtime.log(f"quick ask card not redrawn look={record['id'][-8:]}: {words}")
        return words
