"""Where a topic turn's outcome goes back to at the butler's top level (app/butler/butler_relay.py, docs/butler.md
结论回到顶层): which turns came from the butler (``relay_target``: a request's opened record, a supplement it
gave, or an automatic retry of either; ``area_target``: the latest request that touched a 话题区, or the owner's own
launch from the web page, ``web_root``), the message a relay quotes (``relay_quote``, ``butler_job_owner_message``), its
"你问" block (``ask_for``), the card its T number opens (``turn_card``), and a project member's turn the owner waits for
(``awaited_target``: one the lead handed on while he was there, or one he asked for himself from outside the topic's
thread, ``asked_outside``). A hand-on can come from a turn that was handed on itself
(a lead's turn the butler's project_send started, ``_handed_up``): the quote and the "你问" block are then the ones of
the turn the owner spoke in, up that chain. Reads records only: nothing here sends or writes."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from covey.app.turns import answer_cards
from covey.cards.relay_card import WAITING
from covey.core import butler_opened, failure, placement, projects, revisits, triage, turn_source, web_sync
from covey.core.jobs import find_job_record, job_field, job_key, topic_job_records
from covey.core.state import read_object
from covey.core.statuses import retry_queued
from covey.core.store import directory_store
from covey.core.message_ref import is_feishu_message_id
from covey.core.topics import load_topic, topic_label, topic_origin

PREFIX = "main-"  # A butler tool's synthetic message id (app/butler/butler_topics.py).
REQUEUE_PREFIX = "requeue-"  # An unread handed supplement queued as its own turn (app/steer/steer_receipts_flow.py).
ANSWER_PREFIX = "answer-"  # A question card answer continuation (app/questions/questions.py).
RETRY_HOPS = failure.CHAIN_RETRIES + 2
# Jobs ``_handed_up`` reads up a chain of hand-ons: a project member's turn is two hand-ons below the owner's message (the
# butler's project_send to the lead, the lead's project_topic_start), the rest is room for an end to a loop of records.
HAND_HOPS = 4


def _token_of(request) -> str:
    """The name of a request in record files and synthetic message ids (core/butler_opened.py request_token)."""
    return butler_opened.request_token(SimpleNamespace(id=request))


def _origin_record(state_dir, topic_id, token=""):
    """(token, kind, a record shaped as the request ledger's) of the butler's request that opened or forked ``topic_id``, from
    its topic.json ``origin`` ({kind "main", request, job_key, at, ``message_id``: the owner's message the butler's turn
    answered, kept since W2-B}), the ledger gone or not (main-thread/opened/ is cleared after 7 days, core/maintenance_rules.py);
    ``token``: only if it is that request's. None for a topic without one (a web one is ``web_root``'s) or one that names no butler job."""
    origin = topic_origin(state_dir, topic_id)
    request, job = str(origin.get("request") or ""), str(origin.get("job_key") or "")
    if origin.get("kind") != "main" or not request or not job:
        return None
    mine = _token_of(request)
    if token and token != mine:
        return None
    kind = butler_opened.FORK if origin.get("fork_of") else butler_opened.START
    return mine, kind, {"job_key": job, "topic_id": topic_id, "at": origin.get("at") or 0,
                        "message_id": str(origin.get("message_id") or "")}


def _quote_of(state_dir, record) -> str:
    """What a relay of a turn ``record`` (a request's, as the ledger or ``_origin_record`` gives it) quotes: its butler job's
    card or the owner's message (``relay_quote``), else the message id the origin kept ('' without one)."""
    quote = relay_quote(state_dir, record.get("job_key"))
    if quote:
        return quote
    kept = str(record.get("message_id") or "")
    return kept if is_feishu_message_id(kept) else ""


def _opened(state_dir, message_id, job_id, topic_id):
    """(token, kind, the request's record) the job came from, or None: for a turn the butler started or forked the topic's
    own origin first (``_origin_record``: it outlives the ledger), then main-thread/opened/'s record; a job
    topic_send supplemented more than once: the latest owner message."""
    if message_id.startswith(PREFIX):
        token = message_id[len(PREFIX):]
        found = _origin_record(state_dir, topic_id, token)
        if found is not None:
            return found
        record = butler_opened.by_token(state_dir, token)
        if record:
            return token, butler_opened.kind_of(record), record
    if message_id.startswith(REQUEUE_PREFIX):
        requeued = butler_opened.resolve_requeued(state_dir, message_id, topic_id)
        if requeued is not None:
            token, record = requeued
            return token, butler_opened.kind_of(record), record
    found = butler_opened.steered(state_dir, job_id, topic_id)
    return None if found is None else (found[0], "steer", found[1])


def _origin_job(state_dir, job):
    """The job's (message_id, job_id): its own, or the one its automatic or policy retry chain started from."""
    message_id, job_id = str(job_field(job, "message_id")), job_field(job, "job_id")
    for _ in range(RETRY_HOPS):
        record = find_job_record(Path(state_dir), job_key(message_id, job_id)) or {}
        previous = find_job_record(Path(state_dir), str(record.get("retry_of") or "")) if record.get("retry_of") else None
        if not previous or not retry_queued(previous):
            break
        message_id, job_id = str(previous.get("message_id") or ""), previous.get("job_id") or ""
    return message_id, job_id


def origin_message(state_dir, job) -> str:
    """The message id the turn ``job`` came from: its own, or the one its automatic retry chain started from
    (``_origin_job``)."""
    return _origin_job(state_dir, job)[0]


def _owner_message(job) -> str:
    """The Feishu message the job record ``job`` answers: its reply_to_message_id, else its own message id; '' for
    neither an ``om_`` one."""
    reply_to = str(job.get("reply_to_message_id") or "")
    if not is_feishu_message_id(reply_to):
        reply_to = str(job.get("message_id") or "")
    return reply_to if is_feishu_message_id(reply_to) else ""


def butler_job_owner_message(state_dir, butler_job_key) -> str:
    """The owner's top-level message the butler job ``butler_job_key`` answers (the one its card quotes); ''
    when its record is gone or names no Feishu message. That job's own only, never one up its hand-ons
    (``relay_quote`` follows them): a lead's turn the butler handed on answers no message of the owner's itself. Whatever a
    lead's turn answers, the topics it opens hang under none (app/butler/butler_topics.py place) and what it hands them is its
    own words (app/butler/butler_topics.py handed, app/web/web_said.py); the conclusions of what it handed on while the owner was there
    still come back quoting his message (``awaited_target``)."""
    return _owner_message(find_job_record(Path(state_dir), str(butler_job_key or "")) or {})


def said_message(state_dir, butler_job_key, message=None) -> str:
    """The owner's top-level message a call of the butler job ``butler_job_key`` is for: the one the call's ``message`` names
    (app/butler/butler_handoff.py message_number: 1-based, the turn's own first, then each message it took) when that is a later
    one he sent in Feishu (its own id, T957), else the one the job answers (``butler_job_owner_message``). '' when none is
    known."""
    from covey.app.butler import butler_handoff

    number = butler_handoff.message_number(message)
    if number is not None and number > 1:
        parts = butler_handoff.asked(state_dir, butler_job_key).parts
        if number <= len(parts):
            mid = parts[number - 1].id
            return mid if is_feishu_message_id(mid) else ""
    return butler_job_owner_message(state_dir, butler_job_key)


def _question_by_answer_id(state_dir, message_id) -> dict:
    """Read the question record for an ``answer-<token>`` continuation message id; {} on invalid token or missing file."""
    mid = str(message_id or "")
    if not mid.startswith(ANSWER_PREFIX):
        return {}
    token = mid.removeprefix(ANSWER_PREFIX)
    if not token or "/" in token or "\\" in token or token.startswith(".") or ".." in token:
        return {}
    return read_object(Path(state_dir) / "questions" / f"{token}.json")


def _is_lead_answer(record, question) -> bool:
    """Whether an ``answer-<token>`` turn was answered by a lead on the owner's behalf rather than by the owner."""
    if turn_source.of(record) is not None:
        return turn_source.kind(record) == turn_source.ANSWER_FOR or turn_source.level(record) != turn_source.LEVEL_OWNER
    answer_by = question.get("answer_by") if isinstance(question, dict) else None
    return (triage.state(question) == triage.ANSWERED
            or str((question or {}).get("answer_event") or "").startswith("lead-")
            or (isinstance(answer_by, dict) and answer_by.get("party") == "lead"))


def _handed_up(state_dir, key):
    """The jobs from the job ``key`` up the hand-ons it came from, each as (key, record): a job whose message id (that of
    its automatic retry chain's first, ``_origin_job``) is a hand-on's, "main-<token>", came from the job its
    main-thread/opened record names (``job_key``), as a lead's turn the butler's project_send started came from the
    butler's turn that took the owner's message (T812, 2026-11-26: T806, handed on by such a turn, relayed nothing).
    Also steps through owner-answered ``answer-<token>`` continuations (stopping before a quiet wake-up or a lead's
    proxy answer). Stops at a job no hand-on started, one whose record is gone or is of another chat, one read already,
    and after HAND_HOPS jobs."""
    seen, seen_answers, chat, key = set(), set(), "", str(key or "")
    while key and key not in seen and len(seen) < HAND_HOPS:
        seen.add(key)
        record = find_job_record(Path(state_dir), key)
        if not record:
            return
        where = str(record.get("chat_id") or "")
        if chat and where and where != chat:
            return
        chat = chat or where
        yield key, record
        message_id = str(record.get("message_id") or "")
        origin_rec = record
        if not message_id.startswith((PREFIX, REQUEUE_PREFIX, ANSWER_PREFIX)) and record.get("retry_of"):
            orig_mid, orig_jid = _origin_job(state_dir, record)
            message_id = orig_mid
            origin_rec = find_job_record(Path(state_dir), job_key(orig_mid, orig_jid)) or record
        if message_id.startswith(PREFIX):
            token = message_id[len(PREFIX):]
            key = str(butler_opened.by_token(state_dir, token).get("job_key") or "")
            if not key:  # The ledger cleared: the topic's own origin names it (``_origin_record``).
                found = _origin_record(state_dir, record.get("topic_id"), token)
                key = str(found[2]["job_key"]) if found else ""
        elif message_id.startswith(REQUEUE_PREFIX):
            requeued = butler_opened.resolve_requeued(state_dir, message_id, str(record.get("topic_id") or ""))
            key = str(requeued[1].get("job_key") or "") if requeued is not None else ""
        elif message_id.startswith(ANSWER_PREFIX):
            if message_id in seen_answers:
                return
            seen_answers.add(message_id)
            question = _question_by_answer_id(state_dir, message_id)
            if not question or _is_lead_answer(origin_rec, question):
                return
            prior_key = str(question.get("job_key") or "")
            prior = find_job_record(Path(state_dir), prior_key) if prior_key and prior_key not in seen else None
            # Stop before a quiet wake-up so the owner's answer stays the quoted ask rather than the Bridge's wake prompt.
            key = prior_key if prior and not projects.woken(prior) else ""
        else:
            return


def relay_quote(state_dir, butler_job_key) -> str:
    """What a relay of the butler job ``butler_job_key``'s hand-on quotes: its card at the top level (``relay``),
    else the owner's message it answers; for a job with neither that was handed on itself (a lead's turn the butler's
    project_send started: no card of its own, message id "main-<token>"), the same of the job it came from, up the
    chain (``_handed_up``), falling back to ``top_message`` or the question card of an owner-answered continuation.
    '' when none is known: never for a chain that starts at a wake-up of the lead's, but for the first turn of a
    project the owner started or upgraded himself (its ``wake`` source carries his message)."""
    answer_turns = []
    for _, record in _handed_up(state_dir, butler_job_key):
        card = str(record.get("card_message_id") or "")
        if is_feishu_message_id(card):
            return card
        owner = _owner_message(record)
        if not owner and projects.wake_turn(record):
            origin_mid = turn_source.origin(record).get("message_id", "")
            owner = origin_mid if is_feishu_message_id(origin_mid) else ""
        if owner:
            return owner
        top = str(record.get("top_message") or "")
        if is_feishu_message_id(top):
            return top
        mid = str(record.get("message_id") or "")
        origin_rec = record
        if not mid.startswith(ANSWER_PREFIX) and record.get("retry_of"):
            orig_mid, orig_jid = _origin_job(state_dir, record)
            mid = orig_mid
            origin_rec = find_job_record(Path(state_dir), job_key(orig_mid, orig_jid)) or record
        if mid.startswith(ANSWER_PREFIX):
            answer_turns.append((mid, origin_rec))
    for mid, rec in answer_turns:
        question = _question_by_answer_id(state_dir, mid)
        if not question or _is_lead_answer(rec, question):
            continue
        for field in ("mirror_message_id", "question_message_id"):
            target = str(question.get(field) or "")
            if is_feishu_message_id(target):
                return target
    return ""


def _asker(state_dir, key):
    """The record of the job whose words a relay of the hand-on of the job ``key`` quotes in its "你问" block: the top of
    ``_handed_up``, the turn the owner spoke in (for a lead's turn the butler's project_send started, the butler's turn
    with his message, not the words the butler handed the lead); None when ``key``'s record is gone."""
    found = None
    for found in _handed_up(state_dir, key):
        pass
    return found[1] if found else None


def areas_of(state_dir, butler_job_key) -> set:
    """The topics the butler job ``butler_job_key`` opened, forked or handed words to (main-thread/opened/), done."""
    found = set()
    for _, record in butler_opened.by_job(state_dir, butler_job_key) if butler_job_key else ():
        topic = butler_opened.topic_of(record)
        if topic and butler_opened.answered(record):
            found.add(str(topic))
    return found


def relays(state_dir, topic_id, chat) -> bool:
    """Whether the turns of ``topic_id`` relay at all: its row of core/placement.py has a conclusion. A topic's does;
    none with the butler off."""
    return placement.plan(state_dir, {"topic_id": topic_id, "chat_id": chat}).row.conclusion != placement.NONE


def web_root(state_dir, topic_id, chat=""):
    """(the request, the topic card, its chat) of a topic the owner opened on the web page in ``chat``
    (app/web/web_launch.py: topic.json's ``origin.kind`` "web", ``origin.request`` "web-<op id>"), its topic card at the top
    level as a topic the butler opens at once has; None for any other topic, or one whose topic.json cannot be read.
    Reads topic.json without a lock (rule 2)."""
    try:
        data = load_topic(Path(state_dir), str(topic_id))
    except (OSError, ValueError):
        return None
    origin = data.get("origin") if isinstance(data, dict) else None
    root = str(data.get("root_id") or "") if isinstance(data, dict) else ""
    if not isinstance(origin, dict) or origin.get("kind") != "web" or not is_feishu_message_id(root):
        return None
    opened_in = str(data.get("chat_id") or "")
    if chat and opened_in != str(chat):
        return None
    return str(origin.get("request") or ""), root, opened_in


def area_target(state_dir, topic_id, chat=""):
    """Where a turn of the 话题区 ``topic_id`` relays when no request of the butler started it: the latest one
    (main-thread/opened/) that opened, forked or handed on to it, as ``relay_target`` gives it, kind "follow"; a topic
    the owner opened on the web page that no request touched since (``web_root``) as its own, quoting its topic card
    (T762, 2026-11-25: T753, opened there, relayed none of its five turns nor copied its three questions); None for a
    topic no request touched."""
    if not topic_id or not relays(state_dir, topic_id, chat):
        return None
    best = butler_opened.latest_for_topic(state_dir, topic_id)
    if best is None:
        # The ledger has nothing of it (cleared after 7 days): the request that opened it, from its origin.
        started = _origin_record(state_dir, topic_id)
        if started is not None:
            token, _, record = started
            return {"chat_id": str(chat), "reply_to": _quote_of(state_dir, record),
                    "label": topic_label(Path(state_dir), topic_id) or "话题", "token": token, "kind": "follow",
                    "topic_id": topic_id, "main_key": record["job_key"]}
        web = web_root(state_dir, topic_id, chat)
        if web is None:
            return None
        request, root, opened_in = web
        return {"chat_id": opened_in or str(chat), "reply_to": root, "label": topic_label(Path(state_dir), topic_id)
                or "话题", "token": request, "kind": "follow", "topic_id": topic_id, "main_key": ""}
    reply_to = relay_quote(state_dir, best[1].get("job_key"))
    return {"chat_id": str(best[1].get("chat_id") or chat), "reply_to": reply_to,
            "label": topic_label(Path(state_dir), topic_id) or "话题", "token": best[0], "kind": "follow",
            "topic_id": topic_id, "main_key": str(best[1].get("job_key") or "")}


def ask_for(state_dir, job, target, profile=None, *, at="", log=None, doing="about"):
    """The "你问"/"你答" block of the topic turn ``job`` its relay or question copy carries (app/turns/answer_cards.py
    asked): the words of the owner's message the butler took it from (its job record, target ``main_key``, or the one
    that job was handed on from, ``_asker``), or,
    for a turn the owner started in the topic (kind "follow"), the turn's own words; None when it cannot be told.
    Never raises. Whatever the kind, the block opens the topic's thread (target ``topic_id``),
    at ``at`` (the relay's turn card or question card, ``turn_card``) or the turn's own card when
    they are in it: a second topic one message opened has its own root, the topic card (S6), so its own thread."""
    try:
        record = None
        if target.get("kind") != "follow" and target.get("main_key"):
            record = _asker(state_dir, target["main_key"])
        elif target.get("kind") == "follow":
            orig_mid, orig_jid = _origin_job(state_dir, job)
            if orig_mid != str(job_field(job, "message_id")):
                record = find_job_record(Path(state_dir), job_key(orig_mid, orig_jid))
        from covey.app.turns.answer_cards import turn_messages

        return answer_cards.asked(state_dir, record or job, profile=profile, log=log, doing=doing,
                                  topic_id=str(target.get("topic_id") or job_field(job, "topic_id") or ""),
                                  at=[m for m in (at, *turn_messages(job)) if m])
    except Exception:  # noqa: BLE001 - the relay goes without it
        return None


def relay_target(state_dir, job):
    """Where a topic turn the butler started or handed on relays to: {chat_id, reply_to (the butler card,
    ``relay_quote``), label (its T number), token (the request's), kind (start, send, steer, fork), topic_id, main_key
    (the butler job's key)}; None for any other turn, the butler's own, or one whose butler job is not
    known."""
    topic_id, chat = str(job_field(job, "topic_id")), str(job_field(job, "chat_id"))
    if not relays(state_dir, topic_id, chat):
        return None
    message_id, job_id = _origin_job(state_dir, job)
    found = _opened(state_dir, message_id, job_id, topic_id)
    if found is None:
        return area_target(state_dir, topic_id, chat)
    token, kind, record = found
    reply_to = _quote_of(state_dir, record)
    label = topic_label(Path(state_dir), topic_id) or "话题"
    return {"chat_id": str(record.get("chat_id") or chat), "reply_to": reply_to, "label": label, "token": token,
            "kind": kind, "topic_id": topic_id, "main_key": str(record.get("job_key") or "")}


def awaited_target(state_dir, job, outcome=""):
    """Where a project member's turn the owner waits for relays its conclusion or its stop (docs/projects.md 用户在等的结果):
    the lead handed it on (project_topic_start, project_topic_send or the supplement it gave, main-thread/opened/) in a turn
    of the lead the owner was in, one that was not a wake-up or one his words went into (``projects.woken``); as ``relay_target`` gives it, quoting
    the lead's card, else what the turn the owner spoke in has (``relay_quote``: the butler's card of a project_send), else,
    when he spoke where Feishu has no message of his (the web page, a 找负责人 form, a supplement into a wake-up), the lead's
    answer to that turn, and before the lead has answered, the project's card: such a turn is his as much as one he
    spoke in Feishu, and its result is never dropped for want of a message to quote.
    For an abnormal stop (``outcome == 'stopped'``), a turn handed out by a lead's wake-up also surfaces to the top level
    so stalled member topics are never silent.
    Else a turn he asked for himself from outside the topic's thread (``asked_outside``)."""
    topic_id, chat = str(job_field(job, "topic_id")), str(job_field(job, "chat_id"))
    if not projects.enabled() or not projects.is_member_topic(state_dir, topic_id):
        return None
    return (_lead_handed(state_dir, job, topic_id, chat, outcome=outcome)
            or asked_outside(state_dir, job, topic_id, chat, outcome=outcome))


def _answer_opened(state_dir, message_id, job_id, topic_id, job=None):
    """Walk back a member topic's owner-answered ``answer-<question>`` continuation turns (within the same topic) to the
    hand-on record that started the chain so a member turn finishing after an owner answer still relays as ``follow``
    with its quote anchor. Stops on a lead's proxy answer or a cycle."""
    seen_mids, seen_keys = set(), set()
    current = str(message_id or "")
    cur_record = find_job_record(Path(state_dir), job_key(current, job_id)) or job
    while current.startswith(ANSWER_PREFIX) and current not in seen_mids and len(seen_mids) < HAND_HOPS:
        seen_mids.add(current)
        question = _question_by_answer_id(state_dir, current)
        if not question or _is_lead_answer(cur_record, question):
            return None
        prior_key = str(question.get("job_key") or "")
        if not prior_key or prior_key in seen_keys:
            return None
        seen_keys.add(prior_key)
        prior = find_job_record(Path(state_dir), prior_key)
        if not prior or str(prior.get("topic_id") or "") != topic_id:
            return None
        prior_mid, prior_job_id = _origin_job(state_dir, prior)
        found = _opened(state_dir, prior_mid, prior_job_id, topic_id)
        if found is not None:
            return found[0], "follow", found[2]
        current = prior_mid
        cur_record = find_job_record(Path(state_dir), job_key(prior_mid, prior_job_id)) or prior
    return None


def _lead_handed(state_dir, job, topic_id, chat, *, outcome=""):
    """``awaited_target`` of a member's turn the lead handed on; None for any other."""
    message_id, job_id = _origin_job(state_dir, job)
    found = _opened(state_dir, message_id, job_id, topic_id)
    if found is None and message_id.startswith(ANSWER_PREFIX):
        found = _answer_opened(state_dir, message_id, job_id, topic_id, job=job)
    if found is None:
        return None
    token, kind, record = found
    lead_key = str(record.get("job_key") or "")
    lead_job = find_job_record(Path(state_dir), lead_key) or {}
    lead_topic = str(lead_job.get("topic_id") or "")
    target_chat = str(record.get("chat_id") or chat)
    if (not lead_topic or not projects.is_lead_topic(state_dir, lead_topic, target_chat or None)):
        return None
    project_ref = projects.topic_project(state_dir, lead_topic)
    project = projects.read_record(state_dir, project_ref.id) if project_ref is not None else {}
    woken = projects.woken(lead_job)
    guard_paused = (project.get("state") == projects.PAUSED
                    and project.get("state_reason") in projects.GUARD_REASONS)
    if woken and outcome != "stopped" and not guard_paused:
        return None
    reply_to = relay_quote(state_dir, lead_key)
    if not reply_to and not woken:
        # The owner was there but Feishu has no message of his to quote: he spoke on the web page (``web-…``), through a
        # 找负责人 form (``talk-…``) or into a wake-up as a supplement. A lead's turn has no task card of its own, so the
        # lead's answer to him (the "出结果直接发到这里" it gave) is where the result comes back.
        answer = str(lead_job.get("answer_message_id") or "")
        reply_to = answer if is_feishu_message_id(answer) else ""
    if not reply_to:
        # The lead has not answered yet, or a wake-up's turn stopped/finished while guard-paused: quote the project's card.
        reply_to = projects.card_message(project)
    if not reply_to:
        # Without a quote or project card, still relay unless the hand-on chain itself never reached a real turn in this
        # chat (e.g. a broken loop or a cross-chat parent stopped ``_handed_up`` mid-chain).
        asker = _asker(state_dir, lead_key)
        if asker is None or origin_message(state_dir, asker).startswith((PREFIX, REQUEUE_PREFIX)):
            return None
    return {"chat_id": target_chat, "reply_to": reply_to,
            "label": topic_label(Path(state_dir), topic_id) or "话题", "token": token, "kind": kind,
            "topic_id": topic_id, "main_key": lead_key}


def _owner_direct_outside(state_dir, message_id, record) -> bool:
    """Whether a member topic's turn ``record`` (origin ``message_id``) was pushed directly by the owner from outside the
    topic's Feishu thread: his answer to a question card (including the butler answering on his behalf with his message,
    not a lead's ``answer_for``), or a message he sent on the web page. A message typed directly inside the topic thread
    returns False."""
    if turn_source.of(record) is not None:
        if turn_source.kind(record) == turn_source.ANSWER and turn_source.level(record) == turn_source.LEVEL_OWNER:
            return True
        return (web_sync.is_web_message(message_id) and turn_source.behavior(record).own_delivery
                and turn_source.level(record) == turn_source.LEVEL_OWNER)
    if web_sync.is_web_message(message_id):
        return True
    if message_id.startswith(ANSWER_PREFIX):
        question = _question_by_answer_id(state_dir, message_id)
        return bool(question) and not _is_lead_answer(record, question)
    return False


def asked_outside(state_dir, job, topic_id, chat, *, outcome=""):
    """``awaited_target`` of a member's turn the owner asked for from outside the topic's thread: his message quoting a
    card of the topic at the top level (``_top_of``), his own answer to a question card or web follow-up
    (``_owner_direct_outside``), an abnormal stop on a Bridge-woken turn (``turn_source.BRIDGE_WAKE`` or legacy
    ``revisits.is_revisit``), or a top-level quote / web supplement taken into a running task (``_steered_outside``).
    None for a turn started directly inside the thread."""
    label = topic_label(Path(state_dir), topic_id) or "话题"
    top = _top_of(state_dir, job)
    if top:
        return {"chat_id": chat, "reply_to": top, "label": label, "token": "", "kind": "follow", "topic_id": topic_id,
                "main_key": ""}
    orig_mid, orig_jid = _origin_job(state_dir, job)
    orig_rec = find_job_record(Path(state_dir), job_key(orig_mid, orig_jid)) or job
    is_bridge_wake = (
        turn_source.kind(orig_rec) == turn_source.BRIDGE_WAKE
        if turn_source.of(orig_rec) is not None
        else revisits.is_revisit(orig_mid)
    )
    if _owner_direct_outside(state_dir, orig_mid, orig_rec) or (outcome == "stopped" and is_bridge_wake):
        return {"chat_id": chat, "reply_to": "", "label": label, "token": "", "kind": "follow", "topic_id": topic_id,
                "main_key": ""}
    steered = _steered_outside(state_dir, job, topic_id, chat)
    if steered is None:
        return None
    return {"chat_id": chat, "reply_to": str(steered.get("top_message") or ""), "label": label, "token": "",
            "kind": "steer", "topic_id": topic_id, "main_key": str(steered.get("key") or "")}


def _top_of(state_dir, job) -> str:
    """``job``'s ``top_message`` (a person's message quoted from outside its topic's thread), else that of the turn its
    automatic retry chain started from (``_origin_job``); ''."""
    from covey.app.butler_reactions import top_of

    top = top_of(job)
    if top:
        return top
    message_id, job_id = _origin_job(state_dir, job)
    if message_id == str(job_field(job, "message_id")):
        return ""
    return top_of(find_job_record(Path(state_dir), job_key(message_id, job_id)) or {})


def _steered_outside(state_dir, job, topic_id, chat):
    """The record of the latest message quoted from outside the topic's thread that went into the running task ``job``
    as a supplement (app/steer/steering.py steer_queued_job: its own turn cancelled, ``merged_into_job_id``, its ``top_message``
    kept) and that the task took: its delivery sent or read, not one that waits unread or that the task ended without
    (core/deliveries.py ``unread``, ``target_ended``; such a one becomes a turn of its own with the same
    ``top_message``). None for none."""
    from covey.app.butler_reactions import top_of
    from covey.core.deliveries import QUEUED_STEER, delivery_path, read_delivery, unread

    job_id = str(job_field(job, "job_id"))
    if not job_id:
        return None
    found = None
    for record in topic_job_records(Path(state_dir), topic_id, chat_id=chat, status="cancelled"):
        outside = (bool(top_of(record))
                   or (web_sync.is_web_message(record.get("message_id")) and turn_source.behavior(record).own_delivery))
        if str(record.get("merged_into_job_id") or "") != job_id or not outside:
            continue
        delivery = read_delivery(delivery_path(Path(state_dir), topic_id, QUEUED_STEER + str(record.get("message_id") or "")))
        if (not isinstance(delivery, dict) or delivery.get("status") not in ("sent", "read") or unread(delivery)
                or delivery.get("target_ended")):
            continue
        if found is None or int(record.get("job_id") or 0) > int(found.get("job_id") or 0):
            found = record
    return found


def turn_card(state_dir, job, outcome) -> str:
    """The card of ``job``'s topic that its relay's T number opens: the question card a waiting turn asks on (its
    newest question record's question_message_id), else the turn's task card."""
    if outcome == WAITING:
        rows = directory_store(Path(state_dir) / "questions").query(job_id=job_field(job, "job_id"),
                                                                    topic_id=job_field(job, "topic_id"))
        for _, row in sorted(rows, key=lambda pair: pair[1].get("created_at") or 0, reverse=True):
            if is_feishu_message_id(row.get("question_message_id")):
                return str(row["question_message_id"])
    return str(job_field(job, "card_message_id") or "")
