"""Sending what goes back to the butler's top level (app/butler/butler_relay.py): each relay once (``send_once``, rule 6:
its card made first, then main-thread/relays/<job key>.json says ``submitting`` under a file lock no Feishu call is
made under, rules 1 and 2, then by what became of the send (feishu/messenger.py ``last_outcome``): ``sent`` with the
message id; ``failed`` when it surely did not go (Feishu refused it), which a later relay of the same job sends again
under the same key, at most RETRIES times; ``uncertain`` when it may have gone; a job with any other record is never sent
again; a 停住了 one keeps its card as sent, ``card``, for its buttons' clicks to redraw, app/butler/relay_stops.py),
``unsent`` for one that failed before any Feishu call (``record_unsent``: kept and logged, never sent later),
the one way a relay goes out through the Messenger (``messenger_send``), its T numbers as links (``linked``), and
what each message sent says about whose it is (``remember_sent``). ``send_merged``: a 做完了 relay that may wait
COVEY_RELAY_MERGE_SECONDS for others of its chat (PENDING, listed in WAITING) and go out with them as one card; one a task
runner left PENDING when it exited is the Bridge's to send (``take_left``)."""
from __future__ import annotations

import copy
import time
from pathlib import Path

from covey.feishu.outgoing_images import figure_images
from covey.app import kept_cards
from covey.app.artifacts import FULL_IN_FILE, over_page_fallback
from covey.app.channels.plain_presenter import PlainPresenter, render_merged_relay_text, render_relay_text
from covey.app.turns import answer_cards
from covey.app.butler.relay_targets import ask_for, turn_card
from covey.cards.answer_card import ARTIFACTS_ID, tail as answer_tail, tail_card
from covey.cards.elements import replace_element
from covey.cards.pages import MAX_PAGES, Page, Paged, fits
from covey.cards.relay_card import (DONE as DONE_OUTCOME, HINT_ID, STOPPED as STOPPED_OUTCOME, WAITING as WAITING_OUTCOME,
                                    merged_card, relay_card, relay_pages, reply_hint, summary)
from covey.cards.review import FOLD_ID, answer_lead
from covey.core import background, butler
from covey.core.channels import SEND_NOT_SENT, SEND_SENT
from covey.core.failure import HEADLINE_CHARS
from covey.core.jobs import job_field
from covey.core.locks import resource_lock
from covey.core.state import keyed_json_path, read_object, write_json
from covey.core.topics import remember_topic_message, route_message
from covey.feishu.transport import NOT_SENT, SENT, UNCERTAIN

RELAYS = Path("main-thread") / "relays"
QUESTION_RELAYS = RELAYS / "questions"  # A question relayed as it was asked (app/butler/butler_relay.py relay_question).
UNSENT = "unsent"  # Failed before it reached any Feishu call: the record says why; nothing sends it later.
SKIPPED = "skipped"  # Not sent by rule (``why``: owner_stop, the owner pressed 停止 himself, app/butler/butler_relay.py relay).
FAILED = "failed"  # Surely not sent (feishu/transport.py NOT_SENT): a later relay of the job sends it again under its key.
RETRIES = 3  # Sends of a FAILED relay after the first.


def relay_path(state_dir, key) -> Path:
    return keyed_json_path(state_dir, RELAYS, key)


def lock(state_dir):
    """The relay records' file lock: held for reads and writes of them, never for a send (rules 1 and 2)."""
    return resource_lock("record", Path(state_dir) / RELAYS)


def messenger_send(messenger, profile, voice):
    """send(chat, text, key, reply_to, built, on_sent) -> whether it was confirmed: one relay message, ``built`` its
    card (None: the Markdown ``text`` alone), its idempotency key from ``key``. ``send.outcome()``: what became of its last
    send on this thread (feishu/messenger.py ``last_outcome``)."""
    def send(chat, text, key, reply_to, built, on_sent):
        return messenger.send_message(profile, chat, text, voice.key("main-relay", key), reply_to_message_id=reply_to,
                                      voice=voice, card=built, on_sent=on_sent)
    send.outcome = getattr(messenger, "last_outcome", None)  # A stand-in without it: UNCERTAIN (``send_outcome``).
    return send


def channel_send(runtime, adapter, target):
    """Relay sender for an external plain-text ``ChannelAdapter`` backed by ``PlainPresenter``."""
    last = [UNCERTAIN]

    def send(_chat, text, key, _reply_to, _built, on_sent):
        presenter = getattr(runtime, "plain_presenter", None) or PlainPresenter()
        report = presenter.deliver_text(
            adapter,
            target,
            delivery_key=f"main-relay:{key}",
            text=text,
            kind="note",
        )
        if report.outcome == SEND_SENT:
            last[0] = SENT
            if callable(on_sent) and report.message_ids:
                on_sent(report.message_ids[0])
            return True
        if report.outcome == SEND_NOT_SENT:
            last[0] = NOT_SENT
            res = report.last_result
            if res is not None and res.error_code == "reply_window_expired":
                channels = getattr(runtime, "channels", None)
                if channels is not None:
                    channels.note_offline_summary(adapter.channel_id, target.chat_id, text.splitlines()[0])
            return False
        last[0] = UNCERTAIN
        return False

    send.outcome = lambda: last[0]
    send.plain = True
    return send


def send_outcome(send) -> str:
    """What became of ``send``'s last send that was not confirmed (``messenger_send``'s ``outcome``): NOT_SENT when it says
    so, else UNCERTAIN (a send that cannot say may have gone)."""
    told = getattr(send, "outcome", None)
    return NOT_SENT if callable(told) and told() == NOT_SENT else UNCERTAIN


def again(saved) -> bool:
    """Whether the relay record ``saved`` may be sent again: FAILED or UNSENT (surely not sent to Feishu),
    bounded by RETRIES attempts."""
    return saved.get("state") in (FAILED, UNSENT) and int(saved.get("tries") or 0) <= RETRIES


def remember_sent(state_dir, chat_id, topic_id, messages, *, skip_errors=False) -> None:
    """Each relay message sent is the topic ``topic_id``'s (the butler's without one), and a quote of it goes to
    that topic (core/topics.py context_for_topic), whose waiting question takes it as the answer. ``skip_errors``:
    a message whose alias cannot be written is left as it is, the next ones still are."""
    for message in messages:
        try:
            remember_topic_message(Path(state_dir), topic_id or butler.butler_topic_id(chat_id), chat_id, message)
            if topic_id:
                route_message(Path(state_dir), chat_id, message, topic_id)
        except OSError:
            if not skip_errors:
                raise


# The folds whose words are the answer's or the owner's (a long answer's opening is its title): their T numbers link.
# Not 产物's (file names) and not the details' fold.
LINKED_FOLDS = (FOLD_ID, "answer_reply", "mirror_output", "answer_words")


def linked_fold(element_id) -> bool:
    """Whether a fold's T numbers link: one of LINKED_FOLDS, or a details in the answer (cards/rich_body.py fold_id:
    the answer's element ID and _d<n>)."""
    from covey.cards.rich_body import FOLD_MARK

    name = str(element_id or "")
    return name in LINKED_FOLDS or any(name.startswith(fold + FOLD_MARK) and name[len(fold) + len(FOLD_MARK):].isdigit()
                                       for fold in LINKED_FOLDS)


def linked(state_dir, chat_id, built, text, profile=None, cards=None, skip=()):
    """The relay's card and text with each T number a link to its topic (app/topic_links.py): the owner taps
    "T44" to open it; ``cards``: {topic id: the card its T number opens}, the relayed turn's; ``skip``: topic ids left
    plain. The answer's fold is linked, its opening (the fold's title) too; the card's row is not (a click on it opens
    the topic already), nor its last grey line (HINT_ID, where a reply goes). Unchanged when no link can be told. The same
    words have their bare memory short codes as their entries' titles first, in the owner's private chat only
    (core/memory_words.py for_chat: display only; inline code stays code here, the card's Markdown made a one-line fence
    inline code, so the words a card is drawn from are rewritten before, as Markdown: ``owner_facts``, app/turns/saved_send.py
    plan)."""
    from covey.app.topic_links import linkify
    from covey.cards import ui_card
    from covey.cards.ui import ROW_ID
    from covey.core.memory_words import for_chat

    def link(words):
        return linkify(for_chat(words, state_dir, chat_id, inline=False), state_dir, chat_id, profile=profile, cards=cards,
                       skip=skip)
    def walk(elements):
        for element in elements or ():
            if not isinstance(element, dict) or element.get("element_id") in (ROW_ID, HINT_ID) or ui_card.is_element(element.get("element_id")):
                continue
            if element.get("tag") == "markdown":
                element["content"] = link(element.get("content") or "")
            elif element.get("tag") == "column_set":  # The 输入/输出 box (cards/answer_card.py), not 产物's names.
                for column in element.get("columns") or ():
                    walk(column.get("elements") if isinstance(column, dict) else ())
            elif element.get("tag") == "column":
                walk(element.get("elements"))
            elif element.get("tag") == "collapsible_panel" and linked_fold(element.get("element_id")):
                title = (element.get("header") or {}).get("title")
                if isinstance(title, dict) and title.get("tag") == "markdown":
                    title["content"] = link(title.get("content") or "")
                walk(element.get("elements"))
    if isinstance(built, dict):
        walk((built.get("body") or {}).get("elements"))
    return built, link(text)


def topic_url(state_dir, topic, card="", profile=None) -> str:
    """The link that opens ``topic`` at ``card`` (app/topic_links.py link_for), the relay's "进话题 ›"; '' when it cannot
    be told. Never raises."""
    from covey.app.topic_links import link_for

    try:
        return link_for(state_dir, topic, card=card, profile=profile)
    except Exception:  # noqa: BLE001 - the card without that link
        return ""


def dispatch_note(state_dir, target, outcome, state, message_id="", reason="") -> None:
    """The 派发卡 of the work this relay concludes (app/project/dispatch_cards.py ``relayed``) is told the relay went out
    ("sent", ``message_id`` its conclusion) or was skipped, so it can shrink to a line; a relay that waits on the owner
    says nothing, and one that did not go out (uncertain, unsent) is not told: that card stays as it is. Only with
    COVEY_DISPATCH_CARD=1."""
    from covey.app.project import dispatch_cards

    if outcome != WAITING_OUTCOME and dispatch_cards.enabled():
        dispatch_cards.relayed(state_dir, target, outcome, state, message_id, reason)


def record_unsent(state_dir, path, key, job, outcome, error, log=None, target=None):
    """A relay that failed before its record said ``submitting`` (its card could not be made, or what it needs could
    not be read): the record ``unsent`` with ``error`` and bounded attempt count so later retries can still send it
    once card building recovers. The record's state."""
    return record_only(state_dir, path, key, job, outcome, UNSENT, log, target, error=str(error))


def record_only(state_dir, path, key, job, outcome, state, log=None, target=None, **why):
    """The record at ``path`` written ``state`` with ``why`` (UNSENT, SKIPPED), when there is none yet (or incrementing
    ``tries`` on a retryable UNSENT), under the lock, and one log line ``main relay state=…``; nothing is sent."""
    with lock(state_dir):
        saved = read_object(path)
        if saved:
            if not (state == UNSENT and again(saved)):
                return saved.get("state") or "uncertain"
            tries = int(saved.get("tries") or 0) + 1
        else:
            tries = 1 if state == UNSENT else 0
        record = {"state": state, "outcome": outcome, "job_key": key, "job_id": job_field(job, "job_id"),
                  "topic_id": job_field(job, "topic_id"), "chat_id": (target or {}).get("chat_id")
                  or job_field(job, "chat_id"), "kind": (target or {}).get("kind") or "", **why,
                  **({"tries": tries} if tries else {}), "at": time.time()}
        write_json(path, record, ensure_ascii=False, indent=1)
    if state == SKIPPED and target:
        dispatch_note(state_dir, target, outcome, state, reason=why.get("why", ""))
    if log is not None:
        log(f"main relay state={state} outcome={outcome} job={str(key)[-10:]} kind={record['kind'] or '-'}"
            + "".join(f" {name}={value}" for name, value in why.items()))
    return state


def send_once(state_dir, job, path, key, target, outcome, send, profile=None, log=None, **facts):
    """app/butler/butler_relay.py ``relay``'s steps for the record at ``path``, its send's key from ``key``: its card made, the
    record ``submitting`` under the lock, the send outside it, then ``sent``, ``failed`` or ``uncertain``, which ``log`` (the
    runtime's log, None: none) gets as one line ``main relay state=…``; the record's state. A FAILED record is sent again
    (``again``); any other is not. A card that cannot be made leaves the record ``unsent`` (``record_unsent``):
    ``submitting`` only ever says it is about to go or went."""
    try:
        made = _made(state_dir, job, target, outcome, profile, log, facts, plain=(getattr(send, "plain", False) is True))
    except Exception as exc:  # noqa: BLE001 - nothing went out: the record says so, the turn's delivery stands
        return record_unsent(state_dir, path, key, job, outcome, type(exc).__name__, log, target)
    with lock(state_dir):
        saved = read_object(path)
        if saved and not again(saved):
            return saved.get("state") or "uncertain"
        record = {**_record(job, key, target, outcome, "submitting"), **({"tries": int(saved.get("tries") or 0)} if saved else {})}
        write_json(path, record, ensure_ascii=False, indent=1)
    return _send(state_dir, [(path, record)], key, target, outcome, send, made, profile, log)


def _made(state_dir, job, target, outcome, profile, log, facts, plain=False):
    """(card, text, links, facts) of ``job``'s relay: its card with its T numbers as links (``links``: {topic: the card
    each opens}), or, a 做完了 reply too large for one card once linked, its cards (cards/pages.py Paged,
    cards/relay_card.py relay_pages; ``send_pages``), and ``facts`` with the "你问" block. For plain-text channels
    (``plain=True``), skips Feishu card building and renders compact plain text via ``render_relay_text``."""
    if plain:
        summary_text = ""
        for field in ("text", "reason", "question"):
            if facts.get(field):
                summary_text = str(facts[field])
                break
        checkpoint = facts.get("checkpoint") if isinstance(facts.get("checkpoint"), dict) else None
        jid = str(facts.get("job_id") or job_field(job, "job_id") or "") if outcome == STOPPED_OUTCOME else ""
        plain_text = render_relay_text(
            target["label"],
            state=facts.get("tone") or outcome,
            summary=summary_text,
            checkpoint=checkpoint,
            job_id=jid,
        )
        return None, plain_text, {}, facts
    card = turn_card(state_dir, job, outcome)
    drawn = facts.get("tone") or outcome  # A stop someone chose is drawn as 已停止 (cards/relay_card.py CHOSEN).
    facts = owner_facts(state_dir, target["chat_id"], {key: value for key, value in facts.items() if key != "tone"})
    # What the topic did with the owner's words, in the speaker's sentence (cards/answer_card.py says).
    facts = {**facts, "ask": ask_for(state_dir, job, target, profile, at=card, log=log, doing=outcome)}
    topic = str(target.get("topic_id") or job_field(job, "topic_id"))
    picture = answer_cards.avatar(state_dir, topic, str(target.get("chat_id") or ""), profile, log)  # Its call, outside the lock.
    url = topic_url(state_dir, topic, card, profile)
    if outcome == DONE_OUTCOME and facts.get("text"):  # 全文文档 (长回答): the topic's answer card's document.
        from covey.app.turns import reply_docs  # A layer above app/butler: imported when used.

        facts = {**facts, "text": reply_docs.shown(state_dir, profile, facts["text"], chat_id=str(target.get("chat_id") or ""),
                                                   title=reply_docs.title_of(target.get("label"), facts["text"]), log=log)}
    if facts.get("text"):  # A figure's pictures go up first: the card draws their keys (feishu/outgoing_images.py).
        facts = {**facts, "text": figure_images(facts["text"], profile)}
    built, text = relay_card(target["label"], drawn, url=url, avatar=picture, **facts)
    links, chat = {topic: card}, target["chat_id"]
    built, text = linked(state_dir, chat, built, text, profile, cards=links)
    if outcome == DONE_OUTCOME and not fits(built):
        # Too large for one card, or grown past it by its links: on several, each with the relay's row (never Markdown
        # with no row, the owner 2026-11-22); each card's room measured with its links in.
        built = relay_pages(target["label"], url=url, avatar=picture,
                            link=lambda words: linked(state_dir, chat, None, words, profile, cards=links)[1],
                            finish=lambda page: linked(state_dir, chat, page, "", profile, cards=links)[0], **facts)
        overflow = over_page_fallback(built.pages, facts["text"])
        if overflow.exceeded:
            # Past MAX_PAGES cards: one card with the reply's conclusion and where the whole of it is, the
            # file its topic's answer went as.
            facts = {**facts, "text": overflow.body}
            built, text = linked(state_dir, chat, *relay_card(target["label"], outcome, url=url, avatar=picture, **facts),
                                 profile, cards=links)
            if not fits(built):
                built = relay_pages(target["label"], url=url, avatar=picture,
                                    link=lambda words: linked(state_dir, chat, None, words, profile, cards=links)[1],
                                    finish=lambda page: linked(state_dir, chat, page, "", profile, cards=links)[0], **facts)
    return built, text, links, facts


def capped(text) -> str:
    """The conclusion of a reply too long for MAX_PAGES cards: its opening part and the parts that ask the owner something,
    else its first characters, and a grey line saying where the whole is."""
    return over_page_fallback(range(MAX_PAGES + 1), text, pointer=FULL_IN_FILE).body


def owner_facts(state_dir, chat, facts) -> dict:
    """The relay's words (its reply ``text``, a ``question``, a stop's ``reason``) with their memory short codes as their
    entries' titles, as Markdown before a card is drawn of them (core/memory_words.py for_chat: the owner's private chat
    only; display only)."""
    from covey.core.memory_words import for_chat

    return {**facts, **{key: for_chat(facts[key], state_dir, chat) for key in ("text", "question", "reason")
                        if isinstance(facts.get(key), str)}}


def send_pages(chat, key, reply_to, send, paged, sent):
    """The cards of a relay too large for one (``_made``, cards/pages.py Paged) in order, each a message of its own: the
    first under ``key`` (as one card would go), the n-th under ``key``-p<n>, each its part of the reply as Markdown when
    its card is refused (feishu/delivery.py); ``sent`` gets their message ids. (whether every one was confirmed, the card
    that carries what follows the reply: the last, None when it goes on a card of its own, ``alone``.)"""
    for n, page in enumerate(paged.pages, 1):
        if not send(chat, page.text, key if n == 1 else f"{key}-p{n}", reply_to, page.card, sent.append):
            return False, None
    return True, None if paged.alone else paged.pages[-1].card


def _record(job, key, target, outcome, state):
    return {"state": state, "outcome": outcome, "job_key": key, "job_id": job_field(job, "job_id"),
            "topic_id": job_field(job, "topic_id"), "chat_id": target["chat_id"], "reply_to": target["reply_to"],
            "kind": target["kind"], "request": target["token"], "at": time.time()}


def _send(state_dir, taken, key, target, outcome, send, made, profile, log):
    """The send of the records ``taken`` ([(path, record)], each ``submitting`` already): one relay with ``made``
    (``_made``), or several merged as one (``send_merged``, ``made`` then the merged card's), outside the lock; then each
    ``sent`` or ``uncertain`` with that message. The first record's state."""
    built, text, links, facts = made
    merged = len(taken) > 1
    reply_to = ""  # A message of its own at the top level, quoting no card.
    sent = []
    cut = built if isinstance(built, Paged) else None
    after = list(cut.after) if cut else []  # Its 这一轮中途的汇报, when the cards left it to the small one.
    how = UNCERTAIN  # One that raised may have gone.
    try:
        if isinstance(built, Paged):  # A reply too large for one card, on several (``send_pages``).
            ok, built = send_pages(target["chat_id"], key, reply_to, send, built, sent)
        else:
            ok = send(target["chat_id"], text, key, reply_to, built, sent.append)
        how = SENT if ok else send_outcome(send)  # Of the send that failed: the pages stop at it.
        error = "" if ok else "not sent" if how == NOT_SENT else "not confirmed"
        if ok and built is None and (facts.get("inputs") is not None or after):
            # Cards that could not hold its 产物 and 输入/输出 too: they follow on a small card, with the same row, its
            # 这一轮中途的汇报 folded first (cards/relay_card.py relay_pages).
            tail_built, _ = linked(state_dir, target["chat_id"], tail_card(
                [*([facts["ask"]] if facts.get("ask") else []), *after,
                 *answer_tail(facts.get("files"), facts.get("inputs"), facts.get("outputs") or (), link=target["label"],
                              change=facts.get("change") or facts.get("delivery"), notes=facts.get("notes") or (),
                              buttons=facts.get("buttons") or ()), reply_hint(target["label"])],
                summary(target["label"], "产物与详情", ""), "上面是这一轮的回答，产物和详情在这里"), "", profile, cards=links)
            tails = []
            if send(target["chat_id"], f"{target['label']} 这一轮的产物和详情", key + "-tail", reply_to,
                    tail_built, tails.append) and tails:
                built = tail_built
                sent += tails
    except Exception as exc:  # noqa: BLE001 - it may have gone out: never sent again
        ok, how, error = False, UNCERTAIN, type(exc).__name__
    # Its 这一轮中途的汇报 closes on a click on its text, on whichever of its cards they went.
    for page, message_id in zip(cut.pages if cut else (), sent):
        kept_cards.remember(state_dir, message_id, page.card, key, facts.get("text") or "")
    if ok and sent and built is not None:
        kept_cards.remember(state_dir, sent[-1], built, key, facts.get("text") or "")
    if ok and sent and built is not None and facts.get("files"):
        # Its 产物 brought up to date once uploaded (app/turns/answer_cards.py refresh).
        answer_cards.register(state_dir, key, "relay", sent[-1], built, facts.get("files_status"))
    keys = [record["job_key"] for _, record in taken]
    for _, record in taken:
        record.pop("solo", None)
        record.update(state="sent" if ok else FAILED if how == NOT_SENT else "uncertain",
                      message_id=sent[0] if sent else "", error=error, sent_at=time.time())
        if record["state"] == FAILED:
            record["tries"] = int(record.get("tries") or 0) + 1
        if merged:
            record["merged"] = keys  # The relays that went out as this one message.
        if ok and sent and outcome == STOPPED_OUTCOME and isinstance(built, dict):
            record["card"] = built  # A click on its buttons redraws it in place (app/butler/relay_stops.py settle).
    with lock(state_dir):
        for path, record in taken:
            write_json(path, record, ensure_ascii=False, indent=1)
    if ok and sent:
        for _, record in taken:
            dispatch_note(state_dir, record.pop("target", None) or target, outcome, "sent", sent[0])
    # The topic's messages: the owner's quote of one goes to that topic, whose waiting question takes it as the answer;
    # a merged one is several topics', so a quote of it stays at the top level (the butler's).
    remember_sent(state_dir, target["chat_id"], "" if merged else target.get("topic_id"), sent, skip_errors=True)
    record = taken[0][1]
    if log is not None:
        log(f"main relay state={record['state']} outcome={outcome} job={str(key)[-10:]} kind={target['kind']}"
            f" message={record['message_id'][-8:]}" + (f" merged={len(taken)}" if merged else "")
            + (f" error={error}" if error else ""))
    return record["state"]


# 做完了 relays that come close together go as one ----------------------------------------------------------------------

MERGE_SECONDS = 20
PENDING = "pending"  # A 做完了 relay waiting for the others of its chat (``send_merged``): nothing sent, nothing to resend.
WAITING = RELAYS / "waiting.json"  # {chat id: [the PENDING records' keys, in the order they came]}, under ``lock``.
AT_WORK = frozenset({"queued", "running", "cancel_requested"})


def pause(seconds) -> None:
    """The window a pending relay waits (``send_merged``), on its own thread."""
    time.sleep(seconds)


def merge_seconds(environ=None) -> int:
    """How long a 做完了 relay waits for others of its chat while other tasks there are at work."""
    return MERGE_SECONDS


def others_at_work(state_dir, job, chat) -> bool:
    """Whether a task of ``chat`` in a topic other than ``job``'s own is queued or running that will relay its conclusion:
    its 做完了 may come within seconds. Only a task whose row of core/placement.py has a conclusion counts, and one that
    delivers on its own (core/turn_source.py): not the butler's own turns, a project's member topics and the lead's
    wake-ups (the lead reports), a 协作 channel's asks; they relay nothing, and waiting for them held a topic's
    relay for a window and merged it with no one (T911). A failure to read says no (the relay goes at once, as before)."""
    from covey.core import placement, turn_source
    from covey.core.jobs import jobs_dir, job_key
    from covey.core.store import directory_store

    mine, own_topic = job_key(str(job_field(job, "message_id")), job_field(job, "job_id")), job_field(job, "topic_id")
    butler_topic = butler.butler_topic_id(chat)
    try:
        for _, record in directory_store(jobs_dir(Path(state_dir))).query(chat_id=chat, status=AT_WORK):
            topic = record.get("topic_id")
            if (record.get("key") != mine and topic and topic not in (own_topic, butler_topic)
                    and turn_source.behavior(record).own_delivery
                    and placement.plan(state_dir, record).row.conclusion != placement.NONE):
                return True
    except Exception:  # noqa: BLE001 - none known: at once
        return False
    return False


def file_count(state_dir, job) -> int:
    """How many 产物 the turn ``job`` has (app/artifact_policy.py drive_paths, its 产物 panel's): what the merged card's row
    says of them; 0 when its record cannot be read."""
    from covey.app.artifact_policy import drive_paths
    from covey.core.jobs import find_job_record

    try:
        record = find_job_record(Path(state_dir), str(job_field(job, "message_id"))) or {}
        return len(drive_paths(record)) if record else 0
    except Exception:  # noqa: BLE001 - the row without the count
        return 0


def with_files(made, files_now):
    """``made`` (``_made``) with its 产物 as the upload stands now (``files_now()``: (panel, status); None: as drawn): a
    relay that waited a window goes with the links the upload gave meanwhile, not 上传中 and a write right after the
    send, which Feishu may refuse as too frequent (T1046). One on several cards (Paged), one without its panel, or a
    failure to read the upload: ``made`` as it is."""
    built, text, links, facts = made
    if files_now is None or not isinstance(built, dict) or not facts.get("files"):
        return made
    try:
        panel, status = files_now()
    except Exception:  # noqa: BLE001 - as drawn; the refresh after the send brings it up
        return made
    redrawn = copy.deepcopy(built)
    if panel is None or not replace_element(redrawn, ARTIFACTS_ID, panel):
        return made
    return redrawn, text, links, {**facts, "files": panel, "files_status": status}


SOLO_FACTS = ("ask", "inputs", "outputs", "files", "files_status", "change", "delivery", "notes", "buttons", "text")


def _pack_solo(made) -> dict:
    """JSON-serializable snapshot of a single relay's ``_made`` result, stored inside a PENDING record until sent."""
    built, text, links, facts = made
    packed_facts = {k: facts[k] for k in SOLO_FACTS if k in facts and facts[k] is not None}
    if isinstance(built, Paged):
        return {"paged": True,
                "pages": [{"card": page.card, "text": page.text} for page in built.pages],
                "alone": bool(built.alone), "after": list(built.after),
                "text": text, "links": links, "facts": packed_facts}
    if built is None:
        return {"paged": False, "plain": True, "card": None, "text": text, "links": links, "facts": packed_facts}
    return {"paged": False, "card": built, "text": text, "links": links, "facts": packed_facts}


def _unpack_solo(data):
    """Restore ``_made``'s tuple from a PENDING record's ``solo`` field; None when absent or malformed."""
    if not isinstance(data, dict):
        return None
    text = str(data.get("text") or "")
    links = data.get("links") if isinstance(data.get("links"), dict) else {}
    facts = data.get("facts") if isinstance(data.get("facts"), dict) else {}
    if data.get("paged"):
        raw_pages = data.get("pages")
        if not isinstance(raw_pages, list) or not raw_pages:
            return None
        pages = tuple(Page(p["card"], str(p.get("text") or ""))
                      for p in raw_pages if isinstance(p, dict) and isinstance(p.get("card"), dict))
        if not pages:
            return None
        return Paged(pages, bool(data.get("alone")), tuple(data.get("after") or ())), text, links, facts
    if data.get("plain"):
        return None, text, links, facts
    card = data.get("card")
    return (card, text, links, facts) if isinstance(card, dict) else None


def send_merged(state_dir, job, path, key, target, send, profile=None, log=None, *, seconds, title="", refresh=None,
                files_now=None, **facts):
    """A 做完了 relay (DONE) that may go out with others of its chat (docs/butler.md 结论回到顶层): ``send_once``'s, sent at
    once as it sends it when no other task of the chat is at work (``others_at_work``) and no relay there waits; else its
    record PENDING (in WAITING), and ``seconds`` later every relay of the chat still pending goes as one message
    (``take``): one alone as its own card, several as one 「N 个话题做完了」 card (cards/relay_card.py merged_card), each
    record then ``submitting`` and ``sent`` or ``uncertain`` with that message. A record is taken from PENDING once,
    under the lock, so each relay still goes once (rule 6). ``title``: the topic's, on the merged card. A pending relay's
    card was drawn with its 产物 as the upload stood a window ago, and the upload's end, come meanwhile, found no card of
    it to bring up to date (T1046): its window draws them again as they are then (``with_files``, ``files_now``) before it
    sends, and calls ``refresh`` (None: none) once it sent. The state."""
    outcome = DONE_OUTCOME
    plain = getattr(send, "plain", False) is True
    try:
        made = _made(state_dir, job, target, outcome, profile, log, facts, plain=plain)
    except Exception as exc:  # noqa: BLE001 - nothing went out: the record says so, the turn's delivery stands
        return record_unsent(state_dir, path, key, job, outcome, type(exc).__name__, log, target)
    chat = target["chat_id"]
    busy = others_at_work(state_dir, job, chat)  # A read of the job records: not under the relay lock.
    files = file_count(state_dir, job) if facts.get("files") else 0  # Its 产物, said on the merged card's row.
    with lock(state_dir):
        saved = read_object(path)
        if saved and not again(saved):
            return saved.get("state") or "uncertain"
        waiting = read_object(Path(state_dir) / WAITING)
        queued = [other for other in waiting.get(chat) or () if other != key]
        alone = bool(saved) or (not busy and not queued)  # One sent again (``again``) goes at once, on its own.
        record = {**_record(job, key, target, outcome, "submitting" if alone else PENDING),
                  **({"tries": int(saved.get("tries") or 0)} if saved else {})}
        if not alone:
            record.update(target=target, item={"label": target["label"], "title": title,
                                               "lead": answer_lead(facts.get("text") or "", HEADLINE_CHARS),
                                               "topic_id": target.get("topic_id") or job_field(job, "topic_id"),
                                               "card": made[2].get(str(target.get("topic_id") or job_field(job, "topic_id")), ""),
                                               **({"files": files} if files else {})},
                          solo=_pack_solo(made))
            waiting[chat] = [*queued, key]
            write_json(Path(state_dir) / WAITING, waiting, ensure_ascii=False, indent=1)
        write_json(path, record, ensure_ascii=False, indent=1)
    if alone:
        return _send(state_dir, [(path, record)], key, target, outcome, send, made, profile, log)
    if log is not None:
        log(f"main relay state={PENDING} outcome={outcome} job={str(key)[-10:]} kind={target['kind']} wait={seconds}s")

    def later():
        pause(seconds)
        try:
            take(state_dir, chat, path, key, target, send, with_files(made, files_now), profile, log)
        except Exception as exc:  # noqa: BLE001 - the records say what went; one still pending goes with the next
            if log is not None:
                log(f"main relay merge failed job={str(key)[-10:]}: {type(exc).__name__}")
        if refresh is not None:
            try:
                refresh()
            except Exception as exc:  # noqa: BLE001 - the card keeps what it was drawn with; its 重新上传 redraws it
                if log is not None:
                    log(f"main relay 产物 refresh failed job={str(key)[-10:]}: {type(exc).__name__}")
    background.start(background.RELAY, later)
    return PENDING


def merged_fit(state_dir, chat, rows, links, profile=None):
    """(card or Paged, text) of the 做完了 relays ``rows`` (cards/relay_card.py merged_card), its T numbers links
    (``linked``; ``links``, each topic's card): one card when all fit, else paged across at most MAX_PAGES cards so each
    topic keeps its clickable row; only rows past MAX_PAGES go on the last card's one-line summary (MERGED_MORE)."""
    built, text = merged_card(rows)
    built, text = linked(state_dir, chat, built, text, profile, cards=links)
    if len(rows) <= 1 or fits(built):
        return built, text
    chunks, rest, total = [], list(rows), len(rows)
    while rest and len(chunks) < MAX_PAGES:
        last_allowed = len(chunks) == MAX_PAGES - 1
        shown = len(rest)
        while True:
            more = rest[shown:] if last_allowed else ()
            probe, _ = merged_card(rest[:shown], more=more, page=f"{MAX_PAGES}/{MAX_PAGES}", total=total)
            probe, _ = linked(state_dir, chat, probe, "", profile, cards=links)
            if shown <= 1 or fits(probe):
                break
            shown -= 1
        chunks.append((rest[:shown], more))
        rest = [] if last_allowed else rest[shown:]
    if len(chunks) == 1:
        one_card, one_text = merged_card(chunks[0][0], more=chunks[0][1])
        return linked(state_dir, chat, one_card, one_text, profile, cards=links)
    pages = []
    for index, (part, more) in enumerate(chunks, 1):
        page_card, page_text = merged_card(part, more=more, page=f"{index}/{len(chunks)}", total=total)
        page_card, page_text = linked(state_dir, chat, page_card, page_text, profile, cards=links)
        pages.append(Page(page_card, page_text))
    return Paged(tuple(pages)), text


def take(state_dir, chat, path, key, target, send, made, profile=None, log=None):
    """The relays of ``chat`` still PENDING, the one at ``path`` first, taken as one send (``send_merged``): nothing
    when that one went with another's already. The state of the one at ``path``."""
    with lock(state_dir):
        own = read_object(path)
        if own.get("state") != PENDING:
            return own.get("state") or "uncertain"
        waiting = read_object(Path(state_dir) / WAITING)
        taken = []
        for other in dict.fromkeys([key, *(waiting.get(chat) or ())]):
            other_path = relay_path(state_dir, other)
            record = read_object(other_path)
            if record.get("state") == PENDING and record.get("chat_id") == chat:
                record.update(state="submitting", batch=key)
                write_json(other_path, record, ensure_ascii=False, indent=1)
                taken.append((other_path, record))
        gone = {record["job_key"] for _, record in taken}
        waiting[chat] = [other for other in waiting.get(chat) or () if other not in gone
                         and read_object(relay_path(state_dir, other)).get("state") == PENDING]
        if not waiting[chat]:
            waiting.pop(chat)
        write_json(Path(state_dir) / WAITING, waiting, ensure_ascii=False, indent=1)
    if len(taken) > 1:
        items = [record.get("item") or {"label": record.get("job_key", "")} for _, record in taken]
        if getattr(send, "plain", False) is True:
            made = (None, render_merged_relay_text(items), {}, {})
        else:
            links = {item["topic_id"]: item.get("card") or "" for item in items if item.get("topic_id")}
            from covey.app.topic_links import links_for

            urls = links_for(state_dir, links, cards=links, profile=profile)  # Each row opens its topic.
            # No picture: each row has its topic's T number as its badge (cards/ui.py topic_badge).
            rows = [{**item, "url": urls.get(item.get("topic_id") or "", "")} for item in items]
            built, text = merged_fit(state_dir, chat, rows, links, profile)
            made = (built, text, links, {})
        key = key + "-merged"
    return _send(state_dir, taken, key, target, DONE_OUTCOME, send, made, profile, log)


def take_left(state_dir, key, send, profile=None, log=None):
    """The 做完了 relay of job ``key`` left PENDING by a task runner that exited before its window ended (killed, or its
    wait for background work cut short): the Bridge's, once that runner is gone (app/butler/butler_relay.py take_left). The
    relays of its chat still pending go now as ``take`` sends them, this one first; one alone as a one-row 「做完了」 card
    drawn from what its record kept (its T number, title and lead: the runner's card went with the runner, and only the
    reply it kept the lead of is said, rule 5). Nothing when it is not pending (sent with another's, or never merged): a
    record leaves PENDING once, under the lock (rule 6). The record's state, None without one."""
    path = relay_path(state_dir, key)
    with lock(state_dir):
        own = read_object(path)
    if own.get("state") != PENDING:
        return own.get("state") or None
    target, chat = own.get("target"), own.get("chat_id")
    if not isinstance(target, dict) or not target.get("chat_id") or chat != target.get("chat_id"):
        return PENDING  # From a release that kept no target: it goes with the chat's next merged relay.
    solo = _unpack_solo(own.get("solo"))
    if solo is not None:
        made = solo
    elif getattr(send, "plain", False) is True:
        item = own.get("item") if isinstance(own.get("item"), dict) else {"label": target.get("label") or ""}
        made = (None, render_merged_relay_text([item]), {}, {})
    else:
        item = own.get("item") if isinstance(own.get("item"), dict) else {"label": target.get("label") or ""}
        links = {item["topic_id"]: item.get("card") or ""} if item.get("topic_id") else {}
        from covey.app.topic_links import links_for

        urls = links_for(state_dir, links, cards=links, profile=profile) if links else {}
        built, text = merged_fit(state_dir, chat, [{**item, "url": urls.get(item.get("topic_id") or "", "")}], links, profile)
        made = (built, text, links, {})
    if log is not None:
        log(f"main relay pending taken job={str(key)[-10:]}: its task runner has exited")
    return take(state_dir, chat, path, key, target, send, made, profile, log)


def flush_stale(state_dir, send, profile=None, log=None, *, now=None, resolve_send=None):
    """The 做完了 relays left PENDING for more than two merge windows (``send_merged``): a window's thread that never took
    them (its task runner killed, the Bridge restarted, ``take_left`` not reached) leaves them for good, and the owner
    never hears of a finished topic. Each goes now as ``take_left`` sends it (with the chat's others still pending);
    a record leaves PENDING once, under the lock, so one the window or the runner's exit took meanwhile is not sent
    again (rule 6). The Bridge's outbox loop calls it (app/turns/outbox.py). The keys it tried, in order."""
    now = time.time() if now is None else now
    limit = 2 * (merge_seconds() or MERGE_SECONDS)
    if not read_object(Path(state_dir) / WAITING):
        return []  # The usual round: nothing waits.
    with lock(state_dir):
        waiting = read_object(Path(state_dir) / WAITING)
        stale = [key for keys in waiting.values() for key in keys or ()
                 if float(read_object(relay_path(state_dir, key)).get("at") or now) < now - limit
                 and read_object(relay_path(state_dir, key)).get("state") == PENDING]
    tried = []
    for key in stale:
        saved = read_object(relay_path(state_dir, key))
        if saved.get("state") == PENDING:  # Not taken with an earlier one's.
            tried.append(key)
            chosen = resolve_send(saved) if callable(resolve_send) else send
            if chosen is not None:
                take_left(state_dir, key, chosen, profile=profile, log=log)
    return tried
