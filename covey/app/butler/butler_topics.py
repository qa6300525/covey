"""The butler's tools that change topics (docs/butler.md 开话题、转交、分叉): topic_start, topic_send and
topic_fork, handlers as app/butler/butler_env.py describes them. Only in the owner's private chat.

- ``topic_start`` sends the topic card (cards/topic_card.py) at the chat's top level, opens the topic on it as
  app/butler/forks.py opens a fork on its root, and replaces the card once with the topic's number. Every new topic starts at
  once in the home with the repositories it names (``plan_start``, ``declared_repos``; docs/configuration.md 主目录与常用路径),
  is bound as a fork is and its first turn is submitted; one an older release saved to wait (独立 worktree) waits on its
  launch card, prefilled from ``origin.launch`` in its topic.json (app/launch/launch.py build_launch_card), with the prompt as
  the waiting turn. An older call's workspace on a device opens nothing (用户 D2Y4T, ``device_refusal``): a topic uses a
  device from the home (``covey device``).
- ``topic_send`` gives the owner's words to a topic: a supplement to its turn while one runs (app/steer/steering.py
  deliver_steer), else its next turn, headed by the topic's title. A line in the topic's thread says the butler
   passed the owner's words on. A topic waiting on its question takes them as a held note for the owner's answer, never
   as the answer (``note_only``: the butler's or a lead's words are not the owner's, W0-1); the answer is told how to
   answer instead (``held_next``).

What each topic's model gets is app/butler/butler_handoff.py's: the Bridge's note, the butler's task, the owner's words
from the butler turn's record and its attachments, by the paths the Bridge saved them at; its card and
history show the owner's words. A call that names one of the turn's messages (``message``: 1 the turn's own, then each it
took) hands on that message alone, and the topic it opens hangs under it (``said_message``, T957). A project's lead's call (``lead_of``) hands on its task and the files it names, its card
and history show that (``handed``), and the topic it opens hangs under no message of the owner's (``place``).
- ``topic_fork`` forks a topic's last finished turn, on whichever Harness it ran (app/butler/forks.py create_fork), and submits
  the new topic's first.
- The 派发卡 (``dispatch_card``, COVEY_DISPATCH_CARD=1) is topic_send's alone, in the thread of the owner's question
  (app/project/dispatch_cards.py created): a topic topic_start or topic_fork opens shows at the top level already, its thread
  under the owner's question or its own card there.

Which Harness, model and budget a new topic gets is app/butler/butler_model_choice.py's (``resolve``, used by ``plan_start``).

Each request runs once (rule 6): core/butler_requests.py claim gives it to one caller, what it did is kept in
main-thread/opened/<request>.json (core/butler_opened.py: ``record_path``, ``save``, ``done``), every send's key and every synthetic message id derive from the request id, and
the same request again gets the saved answer. The handlers hold no lock across a Feishu call (rules 1 and 2) but
the one a card's write needs for its sequence (rule 3).
"""
from __future__ import annotations

import dataclasses
import logging
import re
import stat
import time
from pathlib import Path

_log = logging.getLogger(__name__)

from covey.app.access import group_label, readable_group_chat
from covey.app.butler import config_basis, butler_handoff
from covey.app.launch import repo_peers
from covey.app.project import dispatch_cards
from covey.app.memory import memory_picks
from covey.app.butler.forks import FINISHED, fork_token
from covey.core import limits
from covey.app.harnesses import chat_records, earlier_chat_records
from covey.app.butler.butler_env import arg_text, reply
from covey.app.butler.butler_model_choice import resolve
from covey.app.launch_models import available_models
from covey.cards.topic_card import topic_card
from covey.app.butler.relay_targets import said_message as said_message_of
from covey.core import criteria, devices, butler, butler_settings, dispatch_records, projects, reply_check, triage, turn_source
from covey.core import lead_only, placement, topic_first
from covey.core.channel_ids import is_owner_direct_message_id
from covey.core.store import directory_store
from covey.core.attachments import attachment_block
from covey.core.card_sequence import file_card, reserve
from covey.core.jobs import find_job_record, topic_job_records
from covey.core.statuses import ENDED, RUNNING
from covey.core.locks import LOCK, resource_lock, topic_lock
from covey.core.butler_opened import (CALLS, StartSignature, by_token, done, find_duplicate_start, once_a_turn,
                                      payload_signature, prompt_head, record_path, request_token, same_task, save)
from covey.core.butler import is_butler_topic, is_lead
from covey.core.state import read_object, write_json
from covey.core.history_storage import append_history, maybe_save_full_text
from covey.core.steer import SteerRefused, SteerUncertain
from covey.core.topics import (claim_area_root, find_topic_by_number, load_topic, mark_home, message_topic, read_topic, topic_label,
                                       retired_topic, start_marks, topic_file, topic_files, topic_title, workspace_locked)
from covey.core.workspaces import RUN_MODES, config_path, load_config, topic_context, touch_workspace
from covey.feishu.messenger import CardWriteOp, deliver_card

NO_CHAT = "还不知道用户和机器人的私聊（用户还没在私聊里发过消息），没有执行。"


def lead_of(env, request):
    """The project a lead's call ``request`` is for, as (project id, its name); None when its job is not a project's lead's
    (COVEY_PROJECTS off: never). The lead's topic_start and topic_send open and feed the project's threads."""
    if not projects.enabled():
        return None
    job = find_job_record(Path(env.state_dir), request.job_key) or {}
    topic = str(job.get("topic_id") or "")
    if not topic or not butler.is_lead(topic, job.get("chat_id")):
        return None
    found = projects.topic_project(Path(env.state_dir), topic)
    return (found.id, projects.read_record(Path(env.state_dir), found.id).get("name") or "") if found else None


def source_of(env, request, owner) -> dict | None:
    """The 轮次来源 of the turn a call ``request`` hands a topic (core/turn_source.py ``stamp``, WAVE12 C1): a project's lead's
    (``lead_of``) ``lead`` from its topic; the butler's ``relay``, said by the owner with his message in its origin when the
    butler turn answers one of his (``owner``: butler_handoff.asked's ``message_id``), else the butler's. None when stamping
    is off (as before W1-B)."""
    if lead_of(env, request) is not None:
        job = find_job_record(Path(env.state_dir), request.job_key) or {}
        topic = str(job.get("topic_id") or "")
        return turn_source.stamp(turn_source.LEAD, origin={"topic": topic} if topic else None, via="lead")
    if owner.message_id:
        return turn_source.stamp(turn_source.RELAY, asserted_by=turn_source.PARTY_OWNER,
                                 origin={"message_id": owner.message_id}, via="butler")
    return turn_source.stamp(turn_source.RELAY, via="butler")


def link_back(env, request, ctx, topic_id, *, text, after=None) -> str:
    """交回: the topic ``topic_id`` this call of the butler or a project's lead opened or handed work to (``text``: what
    it was asked) answers the topic whose ask the turn answers, when that ask said ``back`` and 协作 is on
    (app/butler/butler_asks.py back_of, app/collab/collab_flow.py hand_back; ``env.collab`` is None with it off).
    A project lead only links back when responding to a member topic's ``ask_lead(back=True)`` (``via == "lead"``).
    What the call's answer says of it ('' when nothing is linked). ``after``: the topic's latest ended task, which
    does not answer it (the topic's ended tasks now when not given); 0 for a topic just opened."""
    feature = getattr(env, "collab", None)
    if feature is None:
        return ""
    from covey.app.butler import butler_asks

    back = butler_asks.back_of(env.state_dir, request.job_key)
    if not back or back["topic"] == topic_id:
        return ""
    if lead_of(env, request) is not None and back.get("via") != butler_asks.TARGET_LEAD:
        return ""
    chat = back["chat"] or env.chat()
    if after is None:
        after = max((int(row.get("job_id") or 0) for row in topic_job_records(Path(env.state_dir), topic_id, chat_id=chat)
                     if row.get("status") in ENDED), default=0)
    root = {"message_id": back["message_id"], "job_key": back["job_key"], "job_id": back["job_id"], "words": back["words"]}
    extra_kw = {"via": butler_asks.TARGET_LEAD} if back.get("via") == butler_asks.TARGET_LEAD else {}
    found = feature.hand_back(ctx, chat, root=root, integrator=back["topic"], helper=topic_id, text=text or back["ask"],
                              after=after, **extra_kw)
    label = topic_label(Path(env.state_dir), back["topic"]) or "发起的话题"
    if found.get("refused"):
        return f"没能约好做完交回 {label}（{found['refused']}）：回复里告诉用户结论要到这个话题里看"
    return f"它做完 Bridge 会把结论交回 {label}，{label} 接着合起来交给用户，你不用转述、不用等"


def joined(text, more) -> str:
    """``text`` (a call's answer) with ``more`` after it as a sentence of its own ('' adds nothing)."""
    return f"{text.rstrip('。')}。{more}。" if more else text


def dispatch_card(env, request, topic_id, **how):
    """The 派发卡 of the work topic_send ``request`` handed to the topic ``topic_id`` that was there (app/project/dispatch_cards.py:
    a reply in the thread of the owner's question), only with COVEY_DISPATCH_CARD=1: without it nothing is called and the
    topic's own cards are all there is. None for a project's lead's call: the project's card is the one (phase 2's P2-4).
    topic_start and topic_fork call none: the topic they open hangs its thread under the owner's question, or has its own
    card at the chat's top level (a second topic of the question, a question not known), and a 派发卡 said the same again."""
    if placement.feishu_quiet():
        return
    if dispatch_cards.enabled() and lead_of(env, request) is None:
        token = dispatch_cards.created(env, request, topic_id, request.job_key, token=request_token(request), **how)
        if token and getattr(env, "projects", None) is not None and projects.enabled():
            env.projects.consider(token)  # A quick job that is a long one becomes a project (app/project/projects.py).


def project_hint(request) -> dict:
    """{"project": True} when the butler called topic_send with ``project`` (this is a long job) and COVEY_PROJECTS is on: the 派发卡's
    record keeps it for the upgrade (app/project/dispatch_cards.py created)."""
    return {"project": True} if projects.enabled() and request.args.get("project") is True else {}


def find_topic(env, chat, name):
    """(app, context, topic.json) of the owner's topic ``name`` (T12, 412 or its id); a str saying why not."""
    found = topic_ref(env, chat, name)
    return found if isinstance(found, str) else found[1]


_numbered = {}  # (state dir, chat, T number) -> topic id: a topic's number never changes once given (numbered_topic).


def numbered_topic(state_dir, chat, number) -> str:
    """The topic id of T``number`` in ``chat``, '' when there is none. One look at every topic.json fills the index for all
    of them (T1037: a lead's project_checklist naming 43 topics read the 1100 topic.json files once a topic, 836 s on the
    network disk, while every other call to the Bridge's tools waited); a later name is one read of its topic.json, to
    make sure it is still that topic, and a number not in the index looks again (a new topic)."""
    key = (str(state_dir), str(chat or ""), int(number))
    known = _numbered.get(key)
    if known and read_object(topic_file(Path(state_dir), known)).get("topic_number") == key[2]:
        return known
    for path in topic_files(state_dir):
        data = read_object(path)
        seen, topic = data.get("topic_number"), data.get("topic_id") or path.parent.name
        if type(seen) is int and isinstance(topic, str) and topic:
            _numbered[(key[0], str(data.get("chat_id") or ""), seen)] = topic
    return _numbered.get(key, "")


def topic_ref(env, chat, name):
    """(topic id, (app, context, topic.json)) of the owner's topic ``name`` as ``find_topic`` finds it; a str saying why not."""
    text = arg_text(name)
    found = None
    number = re.fullmatch(r"[Tt]?(\d+)", text)
    if number:
        found = numbered_topic(env.state_dir, chat, int(number.group(1))) or None
    elif re.fullmatch("[0-9a-f]{16,128}", text):
        found = text
    if not found:
        if number:
            meta = find_topic_by_number(env.state_dir, int(number.group(1)))
            gchat = str((meta or {}).get("chat_id") or "")
            if (isinstance(meta, dict) and gchat and gchat != chat and not meta.get("proxy")
                    and readable_group_chat(env.state_dir, gchat, access=env.runtime.access)):
                return f"T{int(number.group(1))} 是{group_label(env.state_dir, gchat)}的话题，管家和负责人只能通过 topic_read 只读查看，不能发送消息或改动。"
        return f"没有找到话题 {text or '（空）'}：用 topics_list 查 T 号。"
    if is_lead(found, chat):
        # A project's lead is of the butler's family but is not "the butler itself": say whose topic it is and where to go.
        project = projects.topic_project(Path(env.state_dir), found)
        name = (projects.read_record(Path(env.state_dir), project.id) or {}).get("name") if project else ""
        return (f"{text} 是专项{f'「{name}」' if name else ''}的负责人话题，管家不直接动它：要对负责人说话用 project_send；"
                "要停整个专项，请用户在专项卡上点“停”，或告诉用户。")
    if is_butler_topic(found, chat):
        return "这是管家自己，不是一个话题。"
    if kind := retired_topic(Path(env.state_dir), found):
        what = {"desk": "已下线的前台话题（11-07 的旧布局）", "harness": "已停用的话题（它用的 Harness 已下架）",
                "provider": "已停用的话题（它的模型来自已下线的供应商）"}.get(kind, "已停用的话题")
        return (f"{text} 是{what}，不再接新消息，也不能分叉：这件事你自己在这一轮里做，"
                "或者用 topic_start 开一个新话题。")
    target = env.topics.target(Path(env.state_dir), found, chat)
    if target is None:
        meta = read_object(topic_file(Path(env.state_dir), found))
        gchat = str(meta.get("chat_id") or "")
        if (gchat and gchat != chat and not meta.get("proxy")
                and readable_group_chat(env.state_dir, gchat, access=env.runtime.access)):
            shown = topic_label(Path(env.state_dir), found) or text
            return f"{shown} 是{group_label(env.state_dir, gchat)}的话题，管家和负责人只能通过 topic_read 只读查看，不能发送消息或改动。"
        return f"话题 {text} 不在用户私聊里，或者它用的 Harness 本机器人没有启用。"
    if target[2].get("proxy"):
        return f"{text} 是代答话题，管家不往里转话。"
    return found, target


def composed(text, note):
    """What a topic waiting on its question takes as a message written in it: the butler's words, and its note
    on its own line (a next turn or a supplement gets butler_handoff.handoff_prompt instead)."""
    return text + (f"\n（管家：{note}）" if note else "")


GRANTING = ("project_topic_start", "project_topic_send")  # The lead's tools that check an approval (app/project/project_tools.py approved).


def granted(request) -> str:
    """The approval line app/project/project_tools.py put in a lead's hand-on after checking it (``_approval_line``); '' for any other
    call: only those two tools set it, from the record, after dropping any the model wrote (handed_args)."""
    if getattr(request, "tool", "") not in GRANTING:
        return ""
    line = request.args.get("_approval_line")
    return line.strip() if isinstance(line, str) else ""


def _resolve_path(raw) -> Path | None:
    try:
        return Path(str(raw)).resolve()
    except (OSError, RuntimeError, ValueError) as exc:
        _log.warning("attachment path resolve failed path=%s error=%s", raw, exc)
        return None


def _file_size(path: Path | None) -> int:
    if path is None:
        return -1
    try:
        st = path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return -1
    except OSError as exc:
        _log.warning("attachment stat failed path=%s error=%s", path, exc)
        return -1
    return st.st_size if stat.S_ISREG(st.st_mode) else -1


def _record_epoch(value) -> float:
    from covey.core.state import epoch_seconds

    if isinstance(value, (int, float)):
        return float(value)
    return float(epoch_seconds(value) or 0.0) if isinstance(value, str) else 0.0


def _retry_chain(state_dir, job_key, max_hops: int = 16) -> list[tuple[str, dict]]:
    """``[(key, record), ...]`` from the oldest reachable retry origin to ``job_key`` (cycle-safe, covering automatic,
    manual, and policy retries so intermediate mid-run supplements are never dropped)."""
    state = Path(state_dir)
    chain: list[tuple[str, dict]] = []
    seen: set[str] = set()
    current = str(job_key or "")
    while current and current not in seen and len(chain) < max_hops:
        seen.add(current)
        rec = find_job_record(state, current)
        if not rec:
            break
        chain.append((current, rec))
        current = str(rec.get("retry_of") or "")
    chain.reverse()
    return chain


def _asked_chain(state_dir, job_key) -> butler_handoff.Asked:
    """``butler_handoff.asked`` across the full ``retry_of`` chain so retried butler turns keep mid-run steer attachments."""
    chain = _retry_chain(state_dir, job_key)
    if len(chain) <= 1:
        return butler_handoff.asked(state_dir, job_key)
    asked_list = [butler_handoff.asked(state_dir, key) for key, _ in chain]
    latest = asked_list[-1]
    base = next((a for a in asked_list if a.message_id), latest)
    said, full, ids, parts = list(base.said), list(base.full), list(base.ids), list(base.parts)
    seen_parts = {(p.words, p.full, tuple(i.path for i in p.attachments)) for p in parts}
    for entry in asked_list:
        if entry is base:
            continue
        for part in entry.parts[1:] if len(entry.parts) > 1 else ():
            sig = (part.words, part.full, tuple(i.path for i in part.attachments))
            if sig in seen_parts:
                continue
            seen_parts.add(sig)
            parts.append(part)
            said.append((part.words, part.at))
            full.append(part.full)
            ids.append(part.id)
    from covey.core.attachments import dedup_attachments

    merged_att = dedup_attachments(item for entry in asked_list for item in entry.attachments)
    roots = tuple(dict.fromkeys(root for entry in asked_list for root in entry.roots))
    return butler_handoff.Asked(tuple(said), merged_att, roots, full=tuple(full),
                                message_id=base.message_id or latest.message_id, ids=tuple(ids), parts=tuple(parts))


def _member_ask_payload(state_dir, job_key) -> tuple[butler_handoff.Asked, tuple, tuple]:
    """Owner words, carried attachments and media roots from any ``member_ask`` inbox receipts taken by the lead turn
    ``job_key`` (or its retry / owner-answered continuation chain)."""
    from covey.app.butler import butler_asks
    from covey.core.attachments import attachments_from_dicts, dedup_attachments

    state = Path(state_dir)
    _, _, chain = butler_asks.handover_chain(state, job_key)
    if not chain:
        return butler_handoff.Asked(), (), ()
    head_rec = chain[0][1]
    lead_topic = str(head_rec.get("topic_id") or "")
    chat = str(head_rec.get("chat_id") or "")
    proj = butler_asks.lead_project(state, lead_topic, chat) if butler_asks.is_lead_topic(state, lead_topic, chat) else {}
    pid = str(proj.get("id") or "")
    if not pid:
        return butler_handoff.Asked(), (), ()
    said, full, items, roots, seen = [], [], [], [state / "incoming_media"], set()
    for k, _ in reversed(chain):
        for row in butler_asks.taken_member_asks(state, pid, k):
            ask_key = row["ask_key"]
            if not ask_key or ask_key in seen:
                continue
            seen.add(ask_key)
            receipt, mine = row["receipt"], row["ask"]
            topic = str(receipt.get("thread") or "")
            if not topic:
                topic = str(mine.get("topic_id") or "")
            at = float(mine.get("at") or 0)
            if not at:
                at = float(receipt.get("at") or 0)
            full_text = ""
            full_file = str(mine.get("full_text_file") or "")
            if not full_file:
                full_file = str(receipt.get("full_text_file") or "")
            if full_file:
                read_back = projects.read_full_text_file(full_file)
                if read_back:
                    full_text = butler_handoff.model_words(read_back)
            if not full_text:
                full_text = butler_handoff.model_words(str(mine.get("owner_words") or ""))
            if full_text:
                said.append((butler_asks.summarize_words(full_text), at))
                full.append(full_text)
            if topic:
                roots.insert(0, state / "topics" / topic / "incoming_media")
            for att in attachments_from_dicts(mine.get("attachments")):
                items.append(att)
    heard = butler_handoff.Asked(said=tuple(said), full=tuple(full)) if said else butler_handoff.Asked()
    return heard, dedup_attachments(items), tuple(dict.fromkeys(roots))


def _lead_turn_attachments(state_dir, job_key) -> tuple[tuple, tuple, bool, bool]:
    """(attachments, roots, is_wake, owner_steered) for a lead turn across its entire retry chain
    (plus any attachments carried by ``member_ask`` receipts it took) so mid-run steer attachments and
    member-topic handover files are preserved."""
    from covey.core.attachments import dedup_attachments

    chain = _retry_chain(state_dir, job_key)
    _, member_items, member_roots = _member_ask_payload(state_dir, job_key)
    if not chain:
        turn = butler_handoff.asked(state_dir, job_key)
        merged = dedup_attachments((*turn.attachments, *member_items))
        roots = tuple(dict.fromkeys((*turn.roots, *member_roots)))
        return merged, roots, False, len(turn.parts) > 1
    turns = [butler_handoff.asked(state_dir, key) for key, _ in chain]
    wake = any(projects.wake_turn(rec) for _, rec in chain)
    steered = any(len(t.parts) > 1 for t in turns)
    merged = dedup_attachments((*(item for t in turns for item in t.attachments), *member_items))
    roots = tuple(dict.fromkeys((*(root for t in reversed(turns) for root in t.roots), *member_roots)))
    return merged, roots, wake, steered


_UNSEEN_JOB_STATUSES = frozenset({"failed", "cancelled", "interrupted"})
_HELD_NOTE_DELIVERED = frozenset({"held", "next_round", "attached", "queued"})
_DELIVERY_DELIVERED = frozenset({"submitting", "sent", "read", "held", "uncertain"})
_QUESTION_DELIVERED = frozenset({"submitting", "answered", "uncertain"})
_CONTENT_DEDUP_HISTORY_LIMIT = 64  # Cap NFS stat() RPCs when content-hashing historical attachments.


def _is_started_or_active(record) -> bool:
    if record.get("status") not in _UNSEEN_JOB_STATUSES:
        return True
    timings = record.get("timings")
    started = isinstance(timings, dict) and bool(timings.get("backend_started"))
    return record.get("never_started") is not True and (started or bool(record.get("session_id")))


def _is_lead_owner_input(record) -> bool:
    """Whether a lead topic's job record is a direct owner input (Feishu/web message, talk form, requeued steer,
    or question answer)."""
    mid = str(record.get("message_id") or "")
    own = (mid.startswith(turn_source.DIRECT)
           or mid.startswith("talk-")
           or mid.startswith("requeue-")
           or (mid.startswith(placement.CONTINUATION) and turn_source.kind(record) == turn_source.ANSWER))
    return own and turn_source.level(record) == turn_source.LEVEL_OWNER


def _topic_delivered_attachments(state_dir, ctx, carried) -> dict[Path, float]:
    """Resolved paths (mapped to their latest seen epoch seconds) of attachments already delivered to ``ctx``'s topic
    in an earlier turn (including an interrupted or cancelled turn that already started executing, from both prompt text
    and structured ``handoff.attachments``), a held/attached/queued note, an answered/in-flight question, or an
    active/sent supplement."""
    topic_id = getattr(ctx, "topic_id", "") if ctx is not None else ""
    if not topic_id or not carried:
        return {}
    from covey.core.attachments import listed_attachments
    from covey.core.deliveries import CLOCK_SLACK, read_delivery, written_since

    state = Path(state_dir)
    records = topic_job_records(state, topic_id)
    seen: dict[Path, float] = {}

    def mark(raw_path, at: float) -> None:
        resolved = _resolve_path(raw_path)
        if resolved is not None and (resolved not in seen or at > seen[resolved]):
            seen[resolved] = at

    earliest = 0.0
    for record in records:
        created = _record_epoch(record.get("created_at"))
        if created and (not earliest or created < earliest):
            earliest = created
        if not _is_started_or_active(record):
            continue
        for item in listed_attachments(str(record.get("prompt_text") or "")):
            mark(item.path, created)
        handoff = record.get("handoff")
        if isinstance(handoff, dict) and isinstance(handoff.get("attachments"), list):
            for entry in handoff["attachments"]:
                if isinstance(entry, dict) and entry.get("path"):
                    mark(entry["path"], _record_epoch(entry.get("at")) or created)
    wanted = {p for item in carried if (p := _resolve_path(item.path)) is not None}
    if wanted and wanted <= seen.keys():
        return seen
    for _, note in directory_store(state / "held-notes").query(topic_id=topic_id):
        if str(note.get("status") or "") not in _HELD_NOTE_DELIVERED:
            continue
        note_at = _record_epoch(note.get("created_at"))
        for item in listed_attachments(str(note.get("attachments") or "")):
            mark(item.path, note_at)
    if wanted and wanted <= seen.keys():
        return seen
    for _, qrec in directory_store(state / "questions").query(topic_id=topic_id):
        if str(qrec.get("status") or "") not in _QUESTION_DELIVERED:
            continue
        raw_att = qrec.get("attachments")
        if raw_att:
            q_at = _record_epoch(qrec.get("answered_at"))
            if not q_at:
                q_at = _record_epoch(qrec.get("created_at"))
            for item in listed_attachments(str(raw_att)):
                mark(item.path, q_at)
    if wanted and wanted <= seen.keys():
        return seen
    deliveries_dir = state / "interaction-deliveries"
    if deliveries_dir.is_dir():
        since = max(0.0, earliest - CLOCK_SLACK) if earliest else 0.0
        for path in written_since(state, since):
            delivery = read_delivery(path)
            if (isinstance(delivery, dict) and delivery.get("topic_id") == topic_id
                    and delivery.get("status") in _DELIVERY_DELIVERED
                    and not delivery.get("target_ended")
                    and not delivery.get("requeue_auto") and not delivery.get("requeue_next")):
                d_at = _record_epoch(delivery.get("saved_at"))
                for item in listed_attachments(str(delivery.get("text") or "")):
                    mark(item.path, d_at)
    return seen


def _filter_undelivered(state_dir, contexts, carried) -> list:
    """Drop items from ``carried`` already delivered to any topic in ``contexts``, matching first by resolved path
    (zero ``stat()`` RPCs) and then, for remaining files up to ``FINGERPRINT_MAX_BYTES``, by SHA-256 content fingerprint
    against at most the ``_CONTENT_DEDUP_HISTORY_LIMIT`` most recent historical attachment paths."""
    if not carried:
        return []
    from covey.core.attachments import FINGERPRINT_MAX_BYTES, file_fingerprint

    wanted_paths = {p for item in carried if (p := _resolve_path(item.path)) is not None}
    seen_at: dict[Path, float] = {}
    for ctx in contexts:
        if ctx is None:
            continue
        for path, at in _topic_delivered_attachments(state_dir, ctx, carried).items():
            if path not in seen_at or at > seen_at[path]:
                seen_at[path] = at
        if wanted_paths and wanted_paths <= seen_at.keys():
            break
    if not seen_at:
        return list(carried)
    remaining = []
    for item in carried:
        resolved = _resolve_path(item.path)
        if resolved is not None and resolved in seen_at:
            continue
        remaining.append((item, resolved))
    if not remaining:
        return []
    wanted_sizes: set[int] = set()
    rem_sizes: list[tuple[object, Path | None, int]] = []
    for item, resolved in remaining:
        size = _file_size(resolved)
        if 0 < size <= FINGERPRINT_MAX_BYTES:
            wanted_sizes.add(size)
        rem_sizes.append((item, resolved, size))
    seen_hashes_by_size: dict[int, set[str]] = {}
    if wanted_sizes:
        ordered_seen = [pair[1][0] for pair in sorted(
            enumerate(seen_at.items()),
            key=lambda pair: (pair[1][1], pair[0]),
            reverse=True,
        )]
        if len(ordered_seen) > _CONTENT_DEDUP_HISTORY_LIMIT:
            _log.debug(
                "attachment content dedup capped historical stat candidates %d -> %d",
                len(ordered_seen),
                _CONTENT_DEDUP_HISTORY_LIMIT,
            )
            recent_seen = ordered_seen[:_CONTENT_DEDUP_HISTORY_LIMIT]
        else:
            recent_seen = ordered_seen
        for sp in recent_seen:
            ssize = _file_size(sp)
            if ssize in wanted_sizes:
                fp = file_fingerprint(sp)
                if fp is not None:
                    seen_hashes_by_size.setdefault(ssize, set()).add(fp[1])
    out = []
    for item, resolved, size in rem_sizes:
        if 0 < size <= FINGERPRINT_MAX_BYTES and size in seen_hashes_by_size and resolved is not None:
            fp = file_fingerprint(resolved)
            if fp is not None and fp[1] in seen_hashes_by_size[size]:
                continue
        out.append(item)
    return out


SAVED_ATTACHMENT_TTL = 24 * 3600  # Wake-up fallback only reuses owner attachments saved within 24 hours.


def _is_scheduled(request, args=None) -> bool:
    """Whether ``request`` is an internal Bridge scheduled-topic request (app/scheduled_topics.py)."""
    raw = args if isinstance(args, dict) else getattr(request, "args", None)
    return (isinstance(raw, dict) and raw.get("_scheduled") is True
            and not getattr(request, "job_key", "") and str(getattr(request, "id", "") or "").startswith("sched-"))


def handed(env, request, ctx, *, extra_seen=()):
    """(the owner's message the request's butler turn answers, the attachments of it the call hands ``ctx``'s
    topic, by the paths the Bridge saved them at: butler_handoff.carry). A project's lead's call hands on its own words
    (Asked with ``lead``; nothing said, but with 话题优先 on what the owner said in the lead's turn he is in, quoted
    after its task: ``lead_heard``) and the files of its own turn (all by default when ``attachments`` is omitted; none
    for ``[]``/``["none"]``; or only those named). Omitted ``attachments`` on a pure wake-up with no attachments of its
    own never pulls historical saved attachments; only explicit ``attachments`` (such as ``["图片 1"]`` or ``["all"]``)
    falls back to the latest saved owner attachments within SAVED_ATTACHMENT_TTL. Default forwarding and wake-up
    wildcard ``["all"]`` skip files already delivered to ``ctx`` (or ``extra_seen``, e.g. fork sources) by path or
    content fingerprint."""
    if _is_scheduled(request):
        pid = arg_text(request.args.get("_project_id")) if projects.enabled() else ""
        if pid:
            return butler_handoff.Asked(lead=arg_text(request.args.get("_project_name")) or "专项"), []
        return butler_handoff.Asked(), []
    lead = lead_of(env, request)
    if lead is not None:
        chosen = request.args.get("attachments")
        heard = lead_heard(env.state_dir, request.job_key) if topic_first.enabled() else butler_handoff.Asked()
        said = {"said": heard.said, "full": heard.full} if heard.said else {}
        grant = granted(request)
        if chosen in ("none", [], ["none"]):
            return butler_handoff.Asked(lead=lead[1] or "专项", grant=grant, **said), []
        pick = "all" if chosen is None else chosen
        attachments, roots, wake, steered = _lead_turn_attachments(env.state_dir, request.job_key)
        used_fallback = False
        if not attachments and wake and not steered and chosen is not None:
            attachments, roots = lead_saved_attachments(env.state_dir, lead[0], request.job_key)
            used_fallback = bool(attachments)
        owner = butler_handoff.Asked(attachments=attachments, roots=roots, lead=lead[1] or "专项", grant=grant, **said)
        items = butler_handoff.picked(owner.attachments, pick)
        carried = butler_handoff.carry(items, owner.roots) if items else []
        dedup = chosen is None or (used_fallback and (chosen == "all" or isinstance(chosen, list)
                                                      and "all" in [str(entry).strip() for entry in chosen]))
        if carried and dedup:
            carried = _filter_undelivered(env.state_dir, (ctx, *extra_seen), carried)
        return owner, carried
    # A call that names one of the turn's messages (``message``) hands on that message's words and files alone.
    chosen_arg = request.args.get("attachments")
    owner, items = butler_handoff.chosen(_asked_chain(env.state_dir, request.job_key), request.args.get("message"),
                                         chosen_arg)
    carried = butler_handoff.carry(items, owner.roots) if items else []
    if carried and chosen_arg is None:
        carried = _filter_undelivered(env.state_dir, (ctx, *extra_seen), carried)
    return owner, carried


def _handoff_record(env, request, kind: str, owner, items, task_text: str, *, source_topic_id: str = "",
                    target_topic_id: str = "") -> dict | None:
    """Build the structured ``handoff`` payload persisted on a dispatched job record; logs and returns None on error
    so handoff metadata never aborts an otherwise valid dispatch."""
    try:
        lead = lead_of(env, request)
        if lead is not None:
            chain = _retry_chain(env.state_dir, request.job_key)
            source_mid = next((mid for _, rec in chain if (mid := butler_handoff.owner_message(rec))), "")
        else:
            source_mid = said_message(env, request) or owner.message_id
        from_room = f"lead:{lead[0]}" if lead is not None else "butler"
        handoff_ref = (
            butler_handoff.make_handoff_ref(
                "dispatch", from_room=from_room, to_room=f"topic:{target_topic_id}",
                from_job_key=getattr(request, "job_key", ""), source_message_id=source_mid,
            )
            if target_topic_id else {}
        )
        meta = {
            "request_id": getattr(request, "id", ""),
            "from_job_key": getattr(request, "job_key", ""),
            "project_id": lead[0] if lead is not None else "",
            "source_topic_id": source_topic_id,
            "source_message_id": source_mid,
            "reuse": request.args.get("_reuse") if isinstance(getattr(request, "args", None), dict) else "",
            **({"handoff_ref": handoff_ref} if handoff_ref else {}),
        }
        return butler_handoff.build_handoff(
            kind, by="lead" if lead is not None else "butler", task_text=task_text,
            owner=owner, items=items, meta=meta,
        )
    except Exception as exc:  # noqa: BLE001 - best-effort metadata; never block dispatch
        env.runtime.log(f"handoff record skipped kind={kind}: {type(exc).__name__}")
        return None


def _persist_dispatch_ref(env, request, handoff: dict | None, *, topic_id: str, label: str, title: str, how: str) -> None:
    """Mirror a butler dispatch onto the originating butler job record so pairing survives opened/ cleanup."""
    ref = handoff.get("handoff_ref") if isinstance(handoff, dict) else None
    if not isinstance(ref, dict) or not ref or ref.get("from_room") != "butler":
        return
    num_text = str(label or "")
    number = int(num_text[1:]) if num_text.startswith("T") and num_text[1:].isdigit() else 0
    found = projects.topic_project(Path(env.state_dir), topic_id)
    target = {"key": topic_id, "kind": "topic", "number": number, "title": str(title or ""),
              "project_key": found.id if found is not None else "", "how": how}
    butler_handoff.record_source_handoff(env.state_dir, getattr(request, "job_key", ""), ref, target=target)


def handed_summary(owner, items) -> dict:
    """Compact factual summary of what ``handed`` actually passed to a child topic."""
    words_text = owner.model_words or owner.words
    names = [item.name or Path(item.path).name for item in items or ()]
    return {"words_chars": len(words_text), "attachments": names}


def lead_saved_attachments(state_dir, project_id, job_key) -> tuple[tuple, tuple]:
    """Attachments carried by the project's single latest prior owner input (relayed hand-on, direct/answer/talk/requeue
    lead turn, mid-wake direct steer, or kickoff origin when no later owner input exists), for explicit wake-up
    dispatches when the turn has no attachments of its own; returns ((), ()) when that latest prior owner input had no
    attachments or is older than SAVED_ATTACHMENT_TTL."""
    from covey.core.attachments import attachments_from_dicts, listed_attachments
    from covey.core.deliveries import CLOCK_SLACK, read_delivery, written_since

    state = Path(state_dir)
    try:
        record = projects.read_record(state, project_id) if project_id else {}
    except (KeyError, OSError, ValueError):
        return (), ()
    lead = str(record.get("lead_topic_id") or "")
    chain = _retry_chain(state, job_key)
    skip_keys = {k for k, _ in chain} | ({str(job_key)} if job_key else set())
    skip_mids = {str(r.get("message_id") or "") for _, r in chain} | skip_keys
    cur_job_id = max((int(r.get("job_id") or 0) for _, r in chain), default=0)
    now = time.time()
    candidates = []
    relayed_jobs: set[str] = set()
    for index, row in enumerate(record.get("relayed") or ()):
        if not isinstance(row, dict):
            continue
        rjob = str(row.get("job") or "")
        if rjob:
            relayed_jobs.add(rjob)
        if rjob and rjob in skip_mids:
            continue
        has_body = bool(str(row.get("text") or "").strip() or str(row.get("full") or "").strip())
        items = attachments_from_dicts(row.get("attachments"))
        if has_body or items or row.get("empty_forward"):
            candidates.append((float(row.get("at") or 0), 0, index, "relayed", items))
    for prior in topic_job_records(state, lead) if lead else ():
        key = str(prior.get("key") or "")
        if not key or key in skip_keys or not _is_lead_owner_input(prior):
            continue
        if not _is_started_or_active(prior):
            continue
        pjid = int(prior.get("job_id") or 0)
        if cur_job_id and prior.get("status") == "queued" and pjid > cur_job_id:
            continue
        candidates.append((_record_epoch(prior.get("created_at")), 1, pjid, "job", key))
    # Direct/web/talk owner steers delivered during a prior wake turn are written to interaction-deliveries without a
    # standalone owner job record; scan only deliveries newer than the latest candidate so pure-text steers eclipse old images.
    deliveries_dir = state / "interaction-deliveries"
    if lead and deliveries_dir.is_dir() and any(deliveries_dir.iterdir()):
        latest_candidate_at = max((entry[0] for entry in candidates), default=0.0)
        since = max(0.0, latest_candidate_at - CLOCK_SLACK) if latest_candidate_at else 0.0
        for dpath in written_since(state, since):
            delivery = read_delivery(dpath)
            if not isinstance(delivery, dict) or delivery.get("topic_id") != lead:
                continue
            if (delivery.get("status") not in {"sent", "read", "held"}
                    or any(delivery.get(flag) for flag in ("internal", "target_ended", "requeue_auto", "requeue_next"))):
                continue
            djob = str(delivery.get("job_key") or "")
            dmid = str(delivery.get("mid") or "")
            if djob in skip_keys or (dmid and dmid in relayed_jobs):
                continue
            dtext = str(delivery.get("text") or "")
            if not dtext.strip():
                continue
            dat = _record_epoch(delivery.get("saved_at"))
            candidates.append((dat, 2, 0, "steer", listed_attachments(dtext)))
    if candidates:
        candidates.sort(key=lambda entry: (entry[0], entry[1], entry[2]))
        latest_at, _, _, kind, payload = candidates[-1]
        if latest_at and now - latest_at > SAVED_ATTACHMENT_TTL:
            return (), ()
        saved = list(butler_handoff.asked(state, payload).attachments) if kind == "job" else list(payload)
    else:
        origin = record.get("origin") if isinstance(record.get("origin"), dict) else {}
        origin_at = _record_epoch(origin.get("at"))
        if not origin_at:
            origin_at = _record_epoch(record.get("created_at"))
        if origin_at and now - origin_at > SAVED_ATTACHMENT_TTL:
            return (), ()
        saved = attachments_from_dicts(origin.get("attachments"))
    if not saved:
        return (), ()
    chat = str(record.get("chat_id") or "")
    roots = [state / "incoming_media"]
    if lead:
        roots.insert(0, state / "topics" / lead / "incoming_media")
    if chat:
        roots.insert(0, state / "topics" / butler.butler_topic_id(chat) / "incoming_media")
    return tuple(saved), tuple(roots)


def _merge_asked(*parts: butler_handoff.Asked) -> butler_handoff.Asked:
    said, full, seen = [], [], set()
    for part in parts:
        if not part.said:
            continue
        part_full = part.full if len(part.full) == len(part.said) else tuple(w for w, _ in part.said)
        for pair, whole in zip(part.said, part_full):
            sig = (pair[0].strip(), str(whole or "").strip())
            if sig in seen or not (sig[0] or sig[1]):
                continue
            seen.add(sig)
            said.append(pair)
            full.append(whole)
    return butler_handoff.Asked(said=tuple(said), full=tuple(full)) if said else butler_handoff.Asked()


def _origin_asked(state: Path, record: dict) -> butler_handoff.Asked:
    raw_origin = record.get("origin")
    origin = {"job_key": "", "message": None, "request_file": "", "text": "",
              **(raw_origin if isinstance(raw_origin, dict) else {})}
    origin_key = str(origin["job_key"] or "")
    if origin_key:
        owner = butler_handoff.asked(state, origin_key)
        number = butler_handoff.message_number(origin["message"])
        heard = _spoken(owner.only(number) if number is not None else owner)
        if heard.said:
            return heard
    created_at = float(record.get("created_at") or 0)
    req_file = str(origin["request_file"] or "")
    full_file = projects.read_full_text_file(req_file)
    if full_file:
        clean = butler_handoff.model_words(full_file)
        return butler_handoff.Asked(said=((clean, created_at),), full=(clean,))
    text = str(origin["text"] or "").strip()
    if req_file and full_file is None:
        notice = butler_handoff.model_words(projects.unreadable_full_text_notice(req_file, text))
        return butler_handoff.Asked(said=((notice, created_at),), full=(notice,))
    if text:
        clean = butler_handoff.model_words(text)
        return butler_handoff.Asked(said=((clean, created_at),), full=(clean,))
    return butler_handoff.Asked()


def _latest_project_words(state_dir, job) -> butler_handoff.Asked:
    """Latest owner directive recorded on ``job``'s project (relayed from butler, owner turn in lead topic, or kickoff
    origin), for follow-on/rework wake-up and answer-continuation dispatches."""
    from covey.core.jobs import topic_job_records
    from covey.core.state import epoch_seconds

    state = Path(state_dir)
    topic = str((job or {}).get("topic_id") or "")
    try:
        found = projects.topic_project(state, topic) if topic else None
        record = projects.read_record(state, found.id) if found is not None else {}
    except (KeyError, OSError, ValueError):
        return butler_handoff.Asked()
    candidates = []
    for index, row in enumerate(record.get("relayed") or ()):
        if not isinstance(row, dict):
            continue
        raw_text = butler_handoff.model_words(str(row.get("text") or ""))
        raw_full = butler_handoff.model_words(str(row.get("full") or ""))
        text = raw_text or raw_full
        if text:
            full = raw_full or text
            at = float(row.get("at") or 0)
            candidates.append((at, index, "relayed", butler_handoff.Asked(said=((text, at),), full=(full,))))
    current_key = str((job or {}).get("key") or "")
    for prior in topic_job_records(state, topic) if topic else ():
        key = str(prior.get("key") or "")
        if key and key != current_key and _is_lead_owner_input(prior):
            candidates.append((epoch_seconds(prior.get("created_at")) or 0, len(candidates), "job", key))
    candidates.sort(key=lambda item: (item[0], item[1]))
    for _, _, kind, payload in reversed(candidates):
        if kind == "relayed":
            return payload
        heard = _spoken(butler_handoff.asked(state, payload))
        if heard.said:
            return heard
    return _origin_asked(state, record)


def _strip_bridge_lines(text: str) -> str:
    lines = [line for line in str(text or "").split("\n") if not line.lstrip().startswith("[Bridge")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def _lead_heard(state_dir, job_key, seen: set[str]) -> butler_handoff.Asked:
    from covey.app.butler import relay_targets
    from covey.core import butler_opened
    from covey.core.jobs import job_key as key_of

    if not job_key or job_key in seen:
        return butler_handoff.Asked()
    seen.add(job_key)
    Asked, asked = butler_handoff.Asked, butler_handoff.asked
    chain = list(relay_targets._handed_up(state_dir, job_key))
    if not chain:
        return Asked()
    key, record = chain[0]
    first, job_id = relay_targets._origin_job(state_dir, record)  # An automatic retry: the turn it continues.
    if first != str(record.get("message_id") or ""):
        origin = find_job_record(Path(state_dir), key_of(first, job_id))
        key, record = (key_of(first, job_id), origin) if origin else (key, record)
    if first.startswith(placement.CONTINUATION) and turn_source.kind(record) == turn_source.ANSWER:
        raw_ans = _spoken(asked(state_dir, key))
        ans_fulls = raw_ans.full if len(raw_ans.full) == len(raw_ans.said) else tuple(w for w, _ in raw_ans.said)
        pairs = [(_strip_bridge_lines(w), at, _strip_bridge_lines(f)) for (w, at), f in zip(raw_ans.said, ans_fulls)]
        pairs = [(w, at, f) for w, at, f in pairs if w or f]
        ans = (Asked(said=tuple((w or f, at) for w, at, f in pairs), full=tuple(f or w for w, _, f in pairs))
               if pairs else Asked())
        prior = _lead_heard(state_dir, chain[1][0], seen) if len(chain) > 1 else Asked()
        if not prior.said:
            member_words, _, _ = _member_ask_payload(state_dir, key)
            prior = member_words if member_words.said else _latest_project_words(state_dir, record)
        return _merge_asked(prior, ans)
    retry_hops = _retry_chain(state_dir, chain[0][0])
    if any(projects.wake_turn(rec) for _, rec in retry_hops) or projects.wake_turn(chain[0][1]) or projects.wake_turn(record):
        deliveries = Path(state_dir) / "interaction-deliveries"
        has_deliveries = deliveries.is_dir() and any(deliveries.iterdir())
        steered = Asked()
        seen_parts: set[tuple[str, str]] = set()
        wake_hops = list(retry_hops) if retry_hops else [(chain[0][0], chain[0][1])]
        if all(wkey != key for wkey, _ in wake_hops):
            wake_hops.insert(0, (key, record))
        for wake_key, rec in wake_hops:
            if has_deliveries or butler_handoff.MERGED in str(rec.get("prompt_text") or ""):
                wake_asked = asked(state_dir, wake_key)
                if len(wake_asked.parts) > 1:
                    fresh_parts = [part for part in wake_asked.parts[1:]
                                   if (part.words, part.full) not in seen_parts
                                   and not seen_parts.add((part.words, part.full))]
                    if fresh_parts:
                        extra = Asked(said=tuple((part.words, part.at) for part in fresh_parts),
                                      full=tuple(part.full for part in fresh_parts))
                        steered = _merge_asked(steered, _spoken(extra))
        started = next((w for _, rec in wake_hops if (w := start_words(state_dir, rec)).said), Asked())
        member_words, _, _ = _member_ask_payload(state_dir, key)
        combined = _merge_asked(member_words, started, steered)
        return combined if combined.said else _latest_project_words(state_dir, record)
    if turn_source.level(record) != turn_source.LEVEL_OWNER:
        return Asked()
    if len(chain) == 1 or first.startswith(turn_source.DIRECT) or first.startswith("talk-"):
        return _spoken(asked(state_dir, key)) if (first.startswith(turn_source.DIRECT) or first.startswith("talk-")) else Asked()
    owner = asked(state_dir, chain[1][0])  # The butler's turn that took his message.
    if not owner.message_id:
        return Asked()
    requeued = (butler_opened.resolve_requeued(state_dir, first, str(record.get("topic_id") or ""))
                if first.startswith("requeue-") else None)
    opened_rec = requeued[1] if requeued is not None else by_token(state_dir, first.removeprefix(relay_targets.PREFIX))
    number = butler_handoff.message_number(opened_rec.get("message"))
    return _spoken(owner.only(number) if number is not None else owner)


def lead_heard(state_dir, job_key) -> butler_handoff.Asked:
    """What the owner said in the lead's turn ``job_key`` when he is in it, for its hand-ons to quote (话题优先, the caller
    checks the switch): Asked with ``said`` and ``full`` alone. Covers his direct turn in the lead's topic, the butler's
    project_send hand-on (and requeued hand-ons), answer continuations (merging prior original request + owner answer),
    kickoff wake-ups, mid-wake-up supplements, and follow-on wake-up dispatches. Each message is quoted without the Bridge's
    lines written for the lead alone (core/lead_only.py: an approval to pass, a checklist ref to write after an answer),
    whichever earlier turn it was read from; a message left with nothing is left out."""
    heard = _lead_heard(state_dir, str(job_key or ""), set())
    full = heard.full if len(heard.full) == len(heard.said) else tuple(words for words, _ in heard.said)
    said, kept = [], []
    for (words, at), whole in zip(heard.said, full):
        words, whole = lead_only.without(words), lead_only.without(whole)
        if words.strip() or whole.strip():
            said.append((words, at))
            kept.append(whole)
    if tuple(said) == heard.said and tuple(kept) == full:
        return heard
    return dataclasses.replace(heard, said=tuple(said), full=tuple(kept)) if said else butler_handoff.Asked()


def start_words(state_dir, job) -> butler_handoff.Asked:
    """话题优先: the owner's words that opened or upgraded the project whose lead's first turn ``job`` is (a wake-up
    that carries his message in its source, app/project/project_loop.py started_by); Asked() for any other wake-up."""
    origin = turn_source.origin(job) if isinstance(job, dict) else {}
    if not is_owner_direct_message_id(origin.get("message_id")):
        return butler_handoff.Asked()
    try:
        found = projects.topic_project(state_dir, str(job.get("topic_id") or ""))
        record = projects.read_record(state_dir, found.id) if found is not None else {}
    except (KeyError, OSError, ValueError):
        return butler_handoff.Asked()
    return _origin_asked(Path(state_dir), record)


def handover_words(text) -> str:
    """The owner's words of a 话题转交管家 message (delegates to ``app/butler/butler_asks.py handover_words``)."""
    from covey.app.butler import butler_asks

    return butler_asks.handover_words(text)


def _spoken(owner) -> butler_handoff.Asked:
    """``owner``'s words for a lead's hand-on to quote: Asked with ``said`` and ``full`` alone, a supplement whose text is a
    hand-on of the Bridge's (NOTE first: the butler's project_send into the lead's running turn) unpacked segment-by-segment
    so multi-message hand-ons never demote later user words into materials; Asked() when no words of his are left."""
    Asked, NOTE = butler_handoff.Asked, butler_handoff.NOTE
    full = owner.full if len(owner.full) == len(owner.said) else tuple(words for words, _ in owner.said)
    said, kept = [], []
    for (words, at), whole in zip(owner.said, full):
        if str(words).startswith(NOTE) or str(whole).startswith(NOTE):
            segments = butler_handoff.quoted_segments(whole or words)
            for seg_words, seg_full in segments:
                seg_words, seg_full = handover_words(seg_words), handover_words(seg_full)
                if seg_words.strip() or seg_full.strip():
                    said.append((seg_words, at))
                    kept.append(seg_full)
            continue
        words, whole = handover_words(words), handover_words(whole)  # A topic's hand-on to the butler: his words alone.
        said.append((words, at))
        kept.append(whole)
    found = Asked(said=tuple(said), full=tuple(kept))
    return found if (found.words.strip() or found.model_words.strip()) else Asked()


# topic_start ---------------------------------------------------------------------------------------------------

# A workspace on a device (``gpu1:/home/me/proj``, or the name of a saved one): no topic is opened there any more (用户 D2Y4T,
# core/devices.py START_RETIRED), whether 多设备 is on or off. The call is refused before anything is opened and told the way
# instead: open the topic in the home and use the device from there (``covey device``).
DEVICE_RETIRED = ("没有开话题：工作区「{workspace}」是设备 {alias} 上的目录。{retired}。开话题时不写 workspace（要用的仓库写进 "
                  "repos），开好后话题里用 covey device 访问 {alias}。")


def device_refusal(workspace, value) -> str:
    """Why a call naming ``workspace`` (its saved value ``value``, '' when none is saved) opens no topic: it is on a device
    (``alias:path`` either way, the switch on or off: core/devices.py device_shaped); '' for any other."""
    where = value if devices.device_shaped(value) else workspace if devices.device_shaped(workspace) else ""
    if not where:
        return ""
    return DEVICE_RETIRED.format(workspace=workspace, alias=str(where).split(":", 1)[0],
                                 retired=devices.START_RETIRED.split("；", 1)[0])


REPOS_MAX = limits.REPOS_MAX
REPO_NAME_CHARS = limits.REPO_NAME_CHARS
REPO_MODES = ("read", "write")
NO_WRITE = {"frozen": "已冻结", "readonly": "只读"}  # core/repomap.py STATUSES a topic may not write to.


def declared_repos(state_dir, value, *, workspace="", now=None) -> list:
    """The repositories a new topic says it uses (topic_start's and project_topic_start's ``repos``, the web page's launch,
    docs/configuration.md 主目录与常用路径) as ``topic.json`` keeps them (core/topic_repos.py TopicRepo's keys): each
    ``{name, path, mode, source: "declared", first_at}``, by the repo map's names (core/repomap.py), or a saved
    workspace's while the map has none of that name. ``workspace``: an older call's argument, one more read. A name
    twice is one, its write kept. ValueError says what is wrong: not a list of at most REPOS_MAX ``{name, mode}``, a
    name neither has (with the names to choose from), a write to a repository the map holds frozen or read-only."""
    if value in (None, "", []) and not workspace:
        return []
    if value in (None, ""):
        value = []
    if not isinstance(value, list) or len(value) > REPOS_MAX:
        raise ValueError(f"repos 要是最多 {REPOS_MAX} 项的列表，每项 {{name, mode: read|write}}")
    asked = [{"name": workspace, "mode": "read"}] if workspace else []
    for item in value:
        name = str(item.get("name") or "").strip() if isinstance(item, dict) else ""
        mode = item.get("mode", "read") if isinstance(item, dict) else ""
        if not name or len(name) > REPO_NAME_CHARS or mode not in REPO_MODES:
            raise ValueError(f"repos 的每一项要有 name（{REPO_NAME_CHARS} 字内）和 mode（read 或 write）")
        asked.append({"name": name, "mode": mode})
    from covey.core import repomap
    repos = repomap.read(state_dir)
    spaces = read_object(config_path(Path(state_dir))).get("workspaces")  # Read only: a missing list is made by no one here.
    spaces = spaces if isinstance(spaces, dict) else {}
    now = time.time() if now is None else now
    found, on_device = {}, {}
    for item in asked:
        name, mode = item["name"], item["mode"]
        repo = repomap.find(repos, name)
        if repo is not None:
            if mode == "write" and repo.status in NO_WRITE:
                raise ValueError(f"仓库「{repo.name}」{NO_WRITE[repo.status]}，不能改；只读就把 mode 写成 read")
            name, path = repo.name, repo.path
            if repo.device:
                on_device[name] = repo.device  # Recorded with its device; core/topic_repos.py reads no such entry as a path here.
        elif name in spaces and not devices.is_device_value(spaces[name]):
            path = str(Path(spaces[name]).expanduser())
        else:
            known = [repo.name for repo in repos] or [space for space, where in spaces.items() if not devices.is_device_value(where)]
            raise ValueError(f"常用路径里没有「{name[:40]}」，可选：{'、'.join(known[:20]) or '（没有）'}；用 repos_list 看")
        kept = found.get(name)
        if kept is None or mode == "write":
            found[name] = {"name": name, "path": path, "mode": mode if kept is None else "write", "source": "declared",
                           "first_at": now, **({"device": on_device[name]} if name in on_device else {})}
    return list(found.values())


def plan_start(env, args, settings):
    """What topic_start opens: the Harness, model and budget as ``resolve`` finds them; the home, where every new topic
    starts (docs/configuration.md 主目录与常用路径, app/launch/launch_submit.py home_binding: its ``workspace`` and ``workdir`` as
    before, so an older release reads them), ``home_start`` and the ``repos`` it uses (``declared_repos``). Every new topic starts at once in 原目录:
    the run mode 独立 worktree is gone (a repository to change gets its worktree from ``covey repo use --write``). A str
    saying why not. A call's ``redaction`` (an older butler's) is ignored.

    An older call's ``workspace`` on a device (``alias:path``, or a saved workspace written so) opens nothing (用户 D2Y4T,
    ``device_refusal``); the settings' new-topic workspace, which no card sets any more, is not read. Any other ``workspace``
    is one more repository read."""
    defaults = settings.topic_defaults
    found = resolve(env.topics, env.state_dir, env.chat(), defaults, args)
    if isinstance(found, str):
        return found
    base = found["base"]
    from covey.core import exec_targets
    named = arg_text(args.get("workspace"))
    raw_ws = ""
    is_remote_ws = False
    if named:
        config = load_config(Path(env.state_dir), base.default_workdir)
        raw_ws = str(config["workspaces"].get(named, ""))
        refused = device_refusal(named, raw_ws)
        if refused:
            return refused
        if raw_ws:
            target, cfg_err = exec_targets.resolve(raw_ws)
            if cfg_err:
                return cfg_err
            is_remote_ws = target is not None
    try:
        repos = declared_repos(env.state_dir, args.get("repos"), workspace="" if (args.get("_scheduled") is True or is_remote_ws) else named)
    except ValueError as exc:
        return f"没有开话题：{exc}"
    from covey.app.launch.launch_submit import home_binding
    workspace, home = home_binding(base)
    workdir = str(home.workdir)
    home_start = True
    if (args.get("_scheduled") is True or is_remote_ws) and named and raw_ws:
        workspace, workdir, home_start = named, raw_ws, False
    from covey.app.launch.launch import check_execution_target
    run_mode = (arg_text(args.get("run_mode")) or getattr(defaults, "run_mode", "") or "direct") if is_remote_ws else "direct"
    try:
        check_execution_target(workdir, found["harness"], run_mode)
    except ValueError as exc:
        return str(exc)
    plan = {"harness": found["harness"], "model": found["model"], "model_key": found["model_key"],
            "effort": found["effort"], "work_mode": getattr(base, "work_mode", "") or "", "workspace": workspace,
            "workdir": workdir, "run_mode": "direct", "repos": repos, "home_start": home_start}
    if found.get("light"):
        plan["light"] = True  # 轻量档 (butler_model_choice.py LIGHT): its budget lowered, its rules the shorter ones.
    return plan


def config_line(env, plan):
    """The topic card's configuration: Harness · 模型 · 思考预算 · 主目录 (· 仓库 …) (· 按「…」), or for a topic on a
    device (or an older plan) 工作区 (· 设备) · 运行方式 in place of 主目录 and its repositories; 设备 the title of the
    device a workspace there is on, as the launch card names it; 按「…」 what the call named its Harness, model or
    budget on (app/butler/config_basis.py), when it named one."""
    app = env.topics.apps[plan["harness"]]
    model = app.cards.model_label(app.harness.context, plan["model"]) if plan["model"] else ""
    model = model.split(" · ", 1)[-1] if model else (plan["model"] or "默认模型")
    if plan.get("home_start"):
        names = [f"{repo['name']}{'（改）' if repo.get('mode') == 'write' else ''}" for repo in plan.get("repos") or ()]
        where = ["主目录", *(["仓库 " + "、".join(names)] if names else [])]
    else:
        where = ["工作区 " + plan["workspace"], *(["设备 " + plan["device_title"]] if plan.get("device_title") else []),
                 RUN_MODES[plan["run_mode"]]]
    return (app.spec.title, model, "思考预算 " + (plan["effort"] or unnamed_budget(env, app, plan)),
            *where,
            *([config_basis.line(plan["basis"])] if plan.get("basis") else []))


def unnamed_budget(env, app, plan):
    """How the topic card names a budget ``plan`` leaves '': 模型自动管理 for a model without levels (resolve names
    every other one, T718), else 模型默认 (a model not on the menu now)."""
    entry = available_models(env.topics, app.harness.context).get(f"{plan['harness']}:{plan['model']}")
    return "模型自动管理" if entry is not None and not entry.get("levels") else "模型默认"


def launch_draft(plan):
    """The launch card's prefill (app/launch/preselection.py launch_selection's ``draft``)."""
    return {"model": plan["model_key"] or f"{plan['harness']}:{plan['model']}", "effort": plan["effort"],
            "work_mode": plan["work_mode"], "workspace": plan["workspace"], "run_mode": plan["run_mode"]}


def topic_start(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, NO_CHAT)
    args = request.args
    title = arg_text(args.get("title"), limits.TOPIC_TITLE_CHARS)
    prompt = arg_text(args.get("prompt"))
    why = arg_text(args.get("why"), limits.TOPIC_WHY_CHARS)
    if not title or not prompt:
        return reply(False, "title 和 prompt 都不能为空。")
    if lead_of(env, request) is None:
        tone = reply_check.handoff_fix((title, prompt, why), prompt_text=prompt, check_pressure=True)
        if tone:
            return reply(False, f"没有开话题：{tone}", refused="tone")
    if butler_handoff.choice_error(args.get("attachments")):
        return reply(False, butler_handoff.choice_error(args.get("attachments")))
    if message_refusal(env, request):
        return reply(False, message_refusal(env, request))
    if args.get("project") is True and getattr(env, "projects", None) is not None and projects.enabled() and lead_of(env, request) is None:
        return env.projects.start(request, args)  # 直接开专项: a project, not a topic (COVEY_PROJECTS=1; the butler's call alone).
    # The same topic asked for again in this turn: the first call's answer, nothing opened twice (W2-B).
    return once_a_turn(env.state_dir, request, "topic_start", title, prompt,
                       lambda: _start(env, request, chat, args, title, prompt, why), rest=rest_of(args, "title", "prompt"))


def rest_of(args, *texts) -> dict:
    """A call's arguments but its ``texts`` (title, prompt): what else must be the same for a call to be the same one
    (core/butler_opened.py once_a_turn)."""
    return {key: value for key, value in args.items() if key not in texts}


def _live_project_topics(state_dir, project_id: str, chat: str) -> dict[str, tuple[str, str]]:
    """``{topic_id: (title, prompt)}`` for member topics of ``project_id`` currently queued or running."""
    state = Path(state_dir)
    proj = projects.read_record(state, project_id) or {}
    live: dict[str, tuple[str, str]] = {}
    for tid in proj.get("threads") or ():
        if not isinstance(tid, str) or not tid:
            continue
        jobs = topic_job_records(state, tid, chat_id=chat, readonly=True)
        active = next((row for row in reversed(jobs) if row.get("status") in RUNNING), None)
        if active is None:
            continue
        handoff = active.get("handoff")
        raw_task = handoff.get("task_text") if isinstance(handoff, dict) else ""
        if not isinstance(raw_task, str) or not raw_task.strip():
            raw_task = active.get("user_text")
        task_text = raw_task.strip() if isinstance(raw_task, str) else ""
        live[tid] = (topic_title(state, tid), task_text)
    return live


def _duplicate_start_answer(env, sig: StartSignature, request, lead, chat: str) -> dict | None:
    """Return a deduplicated answer when the same task on the same resolved ``(harness, model)`` was already opened
    (or is in-flight) in this turn's retry chain or among this project's active member topics; None otherwise."""
    state = Path(env.state_dir)
    chain = _retry_chain(state, getattr(request, "job_key", ""))
    job_keys = {key for key, _ in chain if key}
    if getattr(request, "job_key", ""):
        job_keys.add(str(request.job_key))
    project_id = lead[0] if lead is not None else ""
    live_map = _live_project_topics(state, project_id, chat) if project_id else {}
    hit = find_duplicate_start(
        state,
        sig,
        job_keys=job_keys,
        exclude_token=request_token(request),
        project_id=project_id,
        live_topics=set(live_map),
    )
    model_name = sig.model or sig.harness or "同一模型"
    if hit is not None:
        if hit.busy:
            return reply(
                False,
                f"相同模型（{model_name}）正在为同一件事「{hit.title or sig.title}」开话题，没有再开重复话题；等它的结果，不要再调。",
                repeated=True,
            )
        saved_answer = by_token(state, hit.token).get("answer")
        answer = saved_answer if isinstance(saved_answer, dict) else {"ok": True, "data": {}}
        existing_data = answer.get("data") if isinstance(answer.get("data"), dict) else {}
        label = hit.label or str(existing_data.get("label") or "")
        existing_title = hit.title or sig.title
        named = f"{label}「{existing_title}」" if label else f"「{existing_title}」"
        scope_text = "本专项" if project_id else "这一轮"
        return {
            **answer,
            "text": (
                f"{scope_text}已经用相同模型（{model_name}）为同一件事开了 {named}，没有再开重复话题。"
                "直接跟进这个话题即可；如果用户明确要求换不同模型独立对比，请按依据指定不同模型。"
            ),
            "data": {**existing_data, "repeated": True},
        }
    for tid, (member_title, member_prompt) in live_map.items():
        meta = load_topic(state, tid)
        if str(meta.get("harness_id") or "") != sig.harness or str(meta.get("model") or "") != sig.model:
            continue
        if not member_prompt or not same_task(sig.title, sig.prompt, member_title, member_prompt):
            continue
        label = topic_label(state, tid) or tid[:8]
        named = f"{label}「{member_title or sig.title}」"
        return reply(
            True,
            f"本专项已有相同模型（{model_name}）正在做同一件事的话题 {named}，没有再开重复话题。"
            "直接跟进这个话题即可；如果用户明确要求换不同模型独立对比，请按依据指定不同模型。",
            topic_id=tid,
            label=label,
            started=True,
            repeated=True,
        )
    return None


def _start(env, request, chat, args, title, prompt, why):
    """topic_start's work once its arguments are checked and no same call came first: its plan, then ``_open``."""
    path = record_path(env.state_dir, request)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]  # The same request: the same topic, nothing sent again.
    if not record.get("plan"):
        shown, lead = "", lead_of(env, request)
        if config_basis.named(args) and arg_text(args.get("basis")):
            # What the model's call named its Harness, model or budget on (app/butler/butler_tools.py refused one without, T786).
            shown = config_basis.check(env.state_dir, request.job_key, args.get("basis"),
                                       project_id=lead[0] if lead else "")[0]
        settings = butler_settings.load(env.state_dir)
        plan = plan_start(env, args, settings)
        if isinstance(plan, str):
            return reply(False, plan)
        if shown:
            plan["basis"] = shown
        # Every new topic starts at once (a plan saved by an older release before a restart keeps its own ``start``).
        plan["start"] = plan["run_mode"] == "direct" and not plan.get("worktree_wanted")
        # No read-only first turn: the butler's and a lead's ``readonly`` was a model's guess that held nothing back
        # the owner's words and the rules did not, and stopped work he asked for. A plan an older release saved with
        # ``read_only`` is opened as any other.
        chain = _retry_chain(env.state_dir, getattr(request, "job_key", ""))
        root_key = chain[0][0] if chain else str(getattr(request, "job_key", "") or request_token(request))
        scope = f"project-{lead[0]}" if lead is not None else f"turn-{root_key}"
        scope_lock = Path(env.state_dir) / CALLS / f"start-scope-{scope}.lock"
        sig = StartSignature(
            harness=str(plan.get("harness") or ""),
            model=str(plan.get("model") or ""),
            title=title,
            prompt=prompt,
            payload_sig=payload_signature(args, plan),
        )
        # Serialize same-model duplicate detection and in-flight claim without holding any lock across Feishu calls.
        with resource_lock("record", scope_lock):
            duplicate = _duplicate_start_answer(env, sig, request, lead, chat)
            if duplicate is not None:
                return duplicate
            record = {
                "request": request.id, "job_key": request.job_key, "chat_id": chat, "title": title,
                "why": why, "plan": plan, "at": time.time(), "sequence": 0,
                "prompt_head": prompt_head(prompt), "payload_sig": sig.payload_sig, "in_flight": True,
                **({"project_id": lead[0]} if lead is not None else {}),
                **said_by(lead),
            }
            save(path, record)
    try:
        return _open(env, request, path, record, chat, prompt, args)
    finally:
        if record.get("in_flight"):
            record["in_flight"] = False
            try:
                save(path, record)
            except OSError as exc:
                _log.warning("clearing in_flight on opened record failed path=%s error=%s", path, exc)


def said_by(lead) -> dict:
    """What a request's record says of whose words it handed on, for a project's lead's call (``lead``, lead_of's): its
    own (``handed``), so the page shows them as the lead's (app/web/web_said.py Origins) whatever its turn answers. {} for the
    butler's: the owner's words when its turn answers his message. A lead's record from before T856 has none, and handed
    on the owner's words when its turn answered his message."""
    return {"by": "lead"} if lead is not None else {}


def said_in(env, request) -> dict:
    """{"message_id": the owner's message the request's butler turn answers} for a topic's ``origin`` in its topic.json: where
    its turns' results go back to (app/butler/relay_targets.py), read from the topic itself, never only from main-thread/opened,
    which is cleared after a week (WAVE12 W2-B). {} for a project's lead's call (its threads hang under no message of the
    owner's, ``place``) and when the turn answers none (a page's topic: app/web/web_launch.py)."""
    if lead_of(env, request) is not None or not getattr(request, "job_key", ""):
        return {}
    owner = said_message(env, request)
    return {"message_id": owner} if owner else {}


def said_message(env, request, job_key=None) -> str:
    """The owner's top-level message a butler call ``request`` is for: the one its ``message`` names when that is a supplement
    of the turn he sent in Feishu (its own id: the topic it opens hangs under it, T957), else the one the butler turn answers
    (``butler_job_owner_message``, its first). ``job_key``: that turn's, when not the request's. '' when none is known."""
    return said_message_of(env.state_dir, request.job_key if job_key is None else job_key,
                           (getattr(request, "args", None) or {}).get("message"))


def message_refusal(env, request) -> str:
    """Why the call's ``message`` names none of the owner's messages of its turn ('' when it does, or names none): checked
    before anything is opened or sent. A project's lead's call has no such argument (its words are its own)."""
    value = request.args.get("message")
    if value is None or lead_of(env, request) is not None:
        return ""
    return butler_handoff.message_error(value, _asked_chain(env.state_dir, request.job_key))


def picker(lead) -> str:
    """Who picks what a call's ``memory`` names (app/memory/memory_picks.py): a project's lead (``lead``, lead_of's) or the butler."""
    return "lead" if lead is not None else "butler"


def carry(env, ctx, raw, lead, *, steered=False) -> str:
    """The call's ``memory`` ``raw`` (app/memory/memory_picks.py check) added to the topic ``ctx``'s ``memory_carried``, under LOCK
    with no Feishu call; the words the answer adds ('' when it names none; ``steered``: the words go into a turn running
    now, which has its message already). Read with what it carries already; a project's
    lead may name its project's too."""
    if not memory_picks.codes_of(raw):
        return ""
    project = lead[0] if lead is not None else ""
    have = memory_picks.entries_of(env.state_dir, read_topic(ctx), project=project)
    taken, refused = memory_picks.check(env.state_dir, raw, project=project, carried=have)
    if taken:
        with LOCK:
            data = read_topic(ctx)
            memory_picks.remember(data, taken, picker(lead))
            write_json(ctx.history_path.parent / "topic.json", data, ensure_ascii=False, indent=2)
    return memory_picks.said(taken, refused, steered=steered)


def _open(env, request, path, record, chat, prompt, args):
    """topic_start's steps, each kept in the request's record so a second try does the same: where the topic goes
    (``_place``), its root message (``send_root``), its topic.json (``bind_topic``), its first turn (``_enqueue``)."""
    plan, token, title = record["plan"], request_token(request), record["title"]
    app = env.topics.apps.get(plan["harness"])
    if app is None:
        return reply(False, f"本机器人没有启用 {plan['harness']}。")
    config = config_line(env, plan)
    _place(env, request, path, record, chat, token)
    if not open_topic_root(env, path, record, chat, title, config, token, local_root=f"topic-{request.id}"):
        return reply(False, "话题卡没有发出去，没有开话题；可以稍后再开。")
    root = record["root_message_id"]
    event = {"chat_id": chat, "message_id": root, "root_id": root}
    label = bind_topic(env, app, request, path, record, args, event, config)
    council_spec = args.get("council")
    if isinstance(council_spec, dict) and council_spec:
        ctx = app.submission.event_context(app.harness.context, event)
        owner, items = handed(env, request, ctx)
        c_prompt = str(council_spec.get("prompt") or prompt or "").strip()
        handoff_parts: list[str] = []
        owner_words = str(getattr(owner, "model_words", None) or getattr(owner, "words", None) or getattr(owner, "text", "") or "").strip() if owner is not None else ""
        if owner_words and owner_words != c_prompt:
            handoff_parts.append(f"【用户原话】\n{owner_words}")
        from covey.core.attachments import attachment_block
        att_lines = attachment_block(items) if items else []
        att_block = "\n".join(att_lines).strip() if isinstance(att_lines, list) else str(att_lines or "").strip()
        if att_block:
            handoff_parts.append(att_block)
        c_payload: dict = {
            "text": c_prompt,
            "angle": str(council_spec.get("angle") or "balanced").strip() or "balanced",
        }
        if handoff_parts:
            c_payload["handoff_context"] = "\n\n".join(handoff_parts)
        for key in ("models", "focus_points", "tiebreakers"):
            if isinstance(council_spec.get(key), list):
                c_payload[key] = council_spec[key]
        for key in ("mode", "preset", "context_file", "decide_policy"):
            if isinstance(council_spec.get(key), str) and council_spec[key].strip():
                c_payload[key] = council_spec[key].strip()
        if "rounds" in council_spec:
            c_payload["rounds"] = council_spec["rounds"]
        if isinstance(council_spec.get("auto_decide"), bool):
            c_payload["auto_decide"] = council_spec["auto_decide"]
        named = f"{label}「{title}」" if label else f"「{title}」"
        if plan.get("start"):
            import importlib

            start_council_fn = getattr(env, "council_start", None)
            if not callable(start_council_fn):
                start_council_fn = importlib.import_module("covey.app.model_council").start_council
            workdir = Path(plan["workdir"]) if plan.get("workdir") else None
            touch = getattr(env, "web_touch", None)
            on_update = (lambda: touch(record["topic_id"])) if callable(touch) else None
            try:
                receipt = start_council_fn(
                    env,
                    app,
                    env.state_dir,
                    chat,
                    record["topic_id"],
                    f"butler-{request.id[:12]}",
                    c_payload,
                    topic_title=title,
                    workdir=workdir,
                    message_id_override=f"cp-bt-{request.id[:12]}",
                    council_id_override=f"mc-bt-{request.id[:12]}",
                    tolerate_unavailable=True,
                    skip_history_user=False,
                    default_preset="debate",
                    on_update=on_update,
                )
            except ValueError as exc:
                return reply(False, f"{named} 已开，但拉起讨论室失败：{exc}",
                             topic_id=record["topic_id"], label=label, root_message_id=root, started=False)
            text = joined(
                f"已开 {named} 并直接拉起讨论室：{receipt}",
                link_back(env, request, app.harness.context, record["topic_id"], text=c_prompt, after=0),
            )
            record.pop("in_flight", None)
            return done(path, record, reply(True, text, topic_id=record["topic_id"], label=label, root_message_id=root, started=True))
        council_launch = {
            "op_id": f"butler-{request.id[:12]}",
            "message_id_override": f"cp-bt-{request.id[:12]}",
            "council_id_override": f"mc-bt-{request.id[:12]}",
            "placeholder_message_id": "main-" + token,
            "topic_title": title,
            "payload": c_payload,
        }
        with topic_lock(ctx), LOCK:
            tdata = read_topic(ctx)
            origin = tdata.get("origin") if isinstance(tdata.get("origin"), dict) else {}
            draft = origin.get("launch") if isinstance(origin.get("launch"), dict) else launch_draft(plan)
            draft["council"] = council_launch
            origin["launch"] = draft
            tdata["origin"] = origin
            write_json(ctx.history_path.parent / "topic.json", tdata, ensure_ascii=False, indent=2)
    failed = _enqueue(env, app, request, record, chat, prompt, event, token, label)
    if failed:
        return reply(False, f"{label or '话题'}已开，但第一轮没有提交：{failed}（话题里也说了）。",
                     topic_id=record["topic_id"], label=label, root_message_id=root, started=False)
    named = f"{label}「{title}」" if label else f"「{title}」"
    where = ("，话题串挂在用户这条提问下面" if record.get("area_root")
             else "，话题串的根是顶层一张小卡（用户这条提问下面已经有一个话题串）" if record.get("area_taken") else "")
    twins = repo_peers.duplicates(env.state_dir, record["topic_id"], plan.get("workdir"), title)
    on = f"，在设备 {plan['device_title']} 上" if plan.get("device_title") else ""
    text = (f"已开 {named}：直接开工{on}{where}" if plan["start"]
            else f"已开 {named}：启动卡在话题里，等用户点开始{on}{where}"
            + ("（运行方式是独立 worktree，由启动卡创建）" if plan["run_mode"] == "worktree" else "")
            + ("，确认启动后将自动拉起多模型讨论室" if isinstance(council_spec, dict) and council_spec else "")
            + ("（设备上的工作区只能用原目录运行，设置里的独立 worktree 用不了，启动卡预选了原目录）"
               if plan.get("worktree_wanted") else ""))
    busy = [said for named, said in repo_peers.writing(env.state_dir, record["topic_id"], plan.get("workdir"))
            if named not in twins]
    if busy:  # The repositories it names are being written now (core/occupancy.py): said, never refused.
        text += (f"。同仓在写：{'、'.join(busy[:repo_peers.SHOWN])}" + (f" 等 {len(busy)} 个" if len(busy) > repo_peers.SHOWN else "")
                 + "（不同目标照常并行；是同一件事就别重开）")
    if twins:
        if lead_of(env, request) is not None:
            text += f"。提示：{'、'.join(twins)} 也在同一个仓库（不同目标允许并行，注意后续合并分支）"
        else:
            text += f"。可能重复：{'、'.join(twins)} 也在同一个仓库做相近的事（照开，没拦）"
    said = str(record.get("memory_said") or "")
    text += ("。" + said.strip()) if said else ""
    text = joined(text, link_back(env, request, app.harness.context, record["topic_id"], text=prompt, after=0))
    record.pop("in_flight", None)
    return done(path, record, reply(True, text, topic_id=record["topic_id"], label=label, root_message_id=root,
                                     started=bool(plan["start"]),
                                     **({"handed": record["handed"]} if record.get("handed") else {})))


def _place(env, request, path, record, chat, token):
    """Where the topic goes (``place``), decided once, and the root it takes from that: the owner's question for a
    话题区."""
    if "area_root" not in record:  # Decided once: a second try opens the topic the same way.
        record["area_root"], record["area_taken"] = place(env, request, chat)
        save(path, record)
    if record.get("area_root") and not record.get("root_message_id"):
        # A 话题区: its thread hangs under the owner's question (core/topics.py claim_area_root).
        claim_area_root(env.state_dir, chat, record["area_root"])
        record["root_message_id"] = record["area_root"]
        save(path, record)


def open_topic_root(env, path, record, chat, title, config, token, *, local_root="") -> bool:
    """Allocate a topic's root message ID: send a Feishu topic card when Feishu is enabled for ``chat``,
    otherwise assign a deterministic local root ID without calling Feishu."""
    if record.get("root_message_id"):
        return True
    if placement.feishu_quiet() and record.get("plan", {}).get("start", True):
        if "area_root" not in record:
            record["area_root"], record["area_taken"] = "", False
        root = str(local_root or f"quiet-{token}").strip()
        record.update(card_id="", root_message_id=root)
        save(path, record)
        return True
    access = getattr(getattr(env, "runtime", None), "access", None)
    if access is not None and not access.feishu_deliverable(chat):
        root = str(local_root or f"topic-{token}").strip()
        record.update(card_id="", root_message_id=root)
        save(path, record)
        return True
    return send_root(env, path, record, chat, title, config, token)


def send_root(env, path, record, chat, title, config, token) -> bool:
    """The topic card at the top level as the topic's root, when ``_place`` gave it none; whether it has a root."""
    if record.get("root_message_id"):
        return True
    def created(card_id):
        record["card_id"] = card_id  # Kept first: a second try sends the same card.
        save(path, record)
    sent = deliver_card(
        env.messenger, CardWriteOp.CREATE_AND_SEND, env.profile,
        chat_id=chat, card=topic_card(title, why=record["why"], config=config),
        key=env.voice.key("main-topic", token), voice=env.voice,
        card_id=record.get("card_id", ""), on_created=created)
    card_id, root = sent.card_id, sent.message_id
    if not root:
        return False
    record.update(card_id=card_id, root_message_id=root)
    save(path, record)
    return True


def bind_topic(env, app, request, path, record, args, event, config, kind="main") -> str:
    """The topic's topic.json: its Harness, where it came from (``kind``: "main" the butler's, "web" the page's,
    app/web/web_launch.py), and the model settings when it starts at once; then its topic card numbered. Its label ('' when
    it has no number yet)."""
    plan, title = record["plan"], record["title"]
    target = topic_context(app.harness.context, event, app.store.sessions_dir)
    origin = {"kind": kind, "request": request.id, "job_key": request.job_key, "why": record["why"],
              "user_requested": args.get("user_requested") is True,
              # Uses this machine's repositories and files (app/turns/home_turn.py local): false only when the call said so.
              "local": args.get("local") is not False,
              # 轻量档 (app/turns/home_turn.py light): written only for a topic that opened on it, so any other's is as it was.
              **({"light": True} if plan.get("light") else {}),
              "title": title, "at": record["at"], **said_in(env, request)}
    lead = lead_of(env, request)
    if not record.get("topic_id"):
        # 派活时挑带 (app/memory/memory_picks.py): checked before the lock.
        taken, refused = memory_picks.check(env.state_dir, args.get("memory"), project=lead[0] if lead is not None else "")
        record["memory_said"] = memory_picks.said(taken, refused)
        # Where it starts and with which outputs template, read before the lock (rule 2), recorded once with its workdir:
        # one that waits for its launch card records them there (app/launch/launch_submit.py).
        marks = start_marks(env.state_dir, plan["workdir"]) if plan.get("home_start") and plan["start"] else {}
        with topic_lock(target), LOCK:
            data = read_topic(target)
            data.update(harness_id=plan["harness"], binding_revision=1, origin=origin)
            memory_picks.remember(data, taken, picker(lead))
            items = criteria.clean(args.get("criteria"))
            if items:  # 完成标准 (core/criteria.py): each turn is told them, its answer card shows those not met.
                data[criteria.KEY] = items
            if lead is not None:  # Written with the binding: the thread's first turn is queued only after it.
                data["project"] = projects.project_field(lead[0], projects.MEMBER)
            from covey.core import lanes as core_lanes
            explicit_lane = core_lanes.normalize(args.get("lane"))
            if explicit_lane:
                data["lane"] = explicit_lane
            elif lead is not None:
                proj_lane = projects.lane_of(projects.read_record(env.state_dir, lead[0]))
                if proj_lane:
                    data["lane"] = proj_lane
            if plan.get("home_start"):  # 主目录启动 (core/topic_repos.py): where it started (once, with its slug) and what it uses.
                mark_home(data, title=title, now=record["at"], **marks)
            if plan.get("repos"):
                data["repos"] = [dict(repo) for repo in plan["repos"]]
            if plan["start"]:
                data.update(model=plan["model"], effort=plan["effort"], model_settings_snapshot=True,
                            workspace_name=plan["workspace"], workdir=plan["workdir"],
                            workspace_locked=True, harness_locked=True)
                if plan["work_mode"]:
                    data["work_mode"] = plan["work_mode"]
            else:
                data["origin"]["launch"] = launch_draft(plan)
            write_json(target.history_path.parent / "topic.json", data, ensure_ascii=False, indent=2)
        record["topic_id"] = target.topic_id
        save(path, record)
        if plan["start"] and not plan.get("home_start"):  # The home is in no workspace list (launch_submit.home_binding).
            touch_workspace(target.state_dir, target.default_workdir, plan["workspace"])
    label = topic_label(Path(env.state_dir), record["topic_id"])
    if label and not record.get("numbered") and record.get("card_id"):
        record["numbered"] = number_card(env, path, record, topic_card(title, label=label, why=record["why"],
                                                                         config=config))
    return label


def _enqueue(env, app, request, record, chat, prompt, event, token, label) -> str:
    """The topic's first turn queued once (its message id "main-" + the request's token): the owner's words on its
    card, the butler's ``prompt`` handed on to its model (app/butler/butler_handoff.py); why the queue refused it (its
    model settings, checked before its history line is written), "" when it did not."""
    mid = "main-" + token
    if find_job_record(Path(env.state_dir), mid) or app.runtime.jobs.settling(mid):
        return ""
    ctx = app.submission.event_context(app.harness.context, event)
    refused = app.submission.precheck(ctx, chat, mid)
    if refused:
        return refused
    owner, items = handed(env, request, ctx)
    record["handed"] = handed_summary(owner, items)
    content = butler_handoff.shown(owner, prompt, items)
    sent = butler_handoff.handoff_prompt(butler_handoff.START, label=label, title=record["title"], task=prompt, owner=owner,
                                       items=items)
    source = source_of(env, request, owner)
    handoff = _handoff_record(env, request, butler_handoff.START, owner, items, prompt, target_topic_id=ctx.topic_id)
    full_path = maybe_save_full_text(ctx.history_path, mid, content, sent)
    append_history(ctx.history_path, "user", content,
                   {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
    queued = app.submission.enqueue_chat_job(ctx, content, chat, mid, prompt_content=sent, title=record["title"],
                                             **({"source": source} if source else {}),
                                             **({"handoff": handoff} if handoff else {}))
    if queued is None:
        return "模型配置无法确认"
    _persist_dispatch_ref(env, request, handoff, topic_id=ctx.topic_id, label=label, title=record["title"], how="start")
    return ""


def place(env, request, chat) -> tuple:
    """(area root, taken) of a topic ``request`` opens, decided once: a 话题区 (docs/butler.md 话题), its thread
    hanging under the owner's question the request answers, the area root; a message has one thread, so a second
    topic opened on the same question gets a topic card at the top level as its root (area root '', taken), and so does
    one whose question's thread holds the 派发卡 of a topic_send before it (core/dispatch_records.py threaded). ('',
    False) with the switch off or that message not known: the topic card and its thread, as before; and for a project's
    lead's call, whatever its turn answers: the owner's message there is his to the lead (a reply to its card), which
    keeps it, not the question of a topic it opens (T856, 2026-11-27: T852 took his reply about two other documents as
    its root, its thread hung under it and the message's alias moved to it)."""
    if not butler.enabled() or lead_of(env, request) is not None:
        return "", False
    owner = said_message(env, request)  # The supplement the call names (``message``), else the turn's first message.
    if not owner:
        return "", False
    held = message_topic(Path(env.state_dir), chat, owner)
    free = (not held or is_butler_topic(held, chat)) and not dispatch_records.threaded(env.state_dir, chat, owner)
    return owner if free else "", not free


def number_card(env, path, record, card):
    """Replace the topic card whole with its number (one write, its sequence reserved before it goes, never
    reused); whether CardKit confirmed. Unconfirmed, the card keeps its title alone."""
    handle = file_card(path, record, shared=False)
    with handle.lock:
        sequence = reserve(handle)
        result = deliver_card(env.messenger, CardWriteOp.PUT, env.profile,
                              card_id=record["card_id"], card=card, sequence=sequence,
                              key=f"main-topic-{path.stem[:24]}-{sequence}", timeout=3)  # taste: ignore[TASTE017]
    if not result.ok:
        env.runtime.log(f"topic card not numbered topic={record['topic_id'][:12]}")
    return result.ok


# topic_send ----------------------------------------------------------------------------------------------------

def live_turn(app, ctx, chat):
    """The topic's task here a supplement goes to (app/runtime.py supplement_target): the one that runs, else the one
    queued; None when it has none."""
    return app.runtime.jobs.supplement_target(ctx.topic_id, chat)


def steered_words(job, saved) -> str:
    """Where a supplement went, as the sender is told: the task that took it, by its number, and how."""
    if saved.get("merged"):
        return f"并进排队中的任务 #{job.job_id}，它开始时一起处理"
    if saved.get("status") == "held":
        return f"送进刚开始的任务 #{job.job_id}，它准备好后自动送入"
    return f"作为补充送入正在跑的任务 #{job.job_id}，已送达"


def hand_line(env, ctx, chat, request, record, kind, owner, text, items, token):
    """The line the topic's thread gets when topic_send hands it the owner's words (app/butler/butler_handoff.py thread_line):
    a card whose whole block opens the owner's message at its place in the chat (thread_card), as text when that place cannot be read. The card's message id is
    the request record's ``thread_message_id``: the hook under the owner's message opens the thread at it
    (app/butler/butler_reply.py hook_topics). Its key is the one the text always had, the card's that key's "-card"."""
    if placement.feishu_quiet():
        return
    access = getattr(getattr(env, "runtime", None), "access", None)
    if access is not None and not access.feishu_deliverable(chat):
        return
    from covey.app.turns.answer_cards import ask_url

    try:
        butler_record = find_job_record(Path(env.state_dir), request.job_key) or {}
        # A lead's words are its own (``handed``): the line goes as text, never a card opening a message of the owner's.
        back = (ask_url(env.state_dir, butler_record, profile=env.profile, log=env.runtime.log)
                if butler_record and not owner.lead else "")
    except Exception as exc:  # noqa: BLE001 - the line as text
        env.runtime.log(f"handoff line link unavailable: {type(exc).__name__}")
        back = ""

    def keep(message_id):
        record["thread_message_id"] = message_id
    env.messenger.reply(ctx, chat, butler_handoff.thread_line(kind, owner, text, items), env.voice.key("main-send", token),
                        voice=env.voice, card=butler_handoff.thread_card(kind, owner, text, items, back), on_card=keep)


def set_criteria(env, ctx, raw):
    """The topic's completion criteria replaced by the call's ``criteria`` (core/criteria.py clean; an empty list takes
    them away), under LOCK, no Feishu call; the new ones, None when the call gave none."""
    items = criteria.clean(raw)
    if items is None:
        return None
    with LOCK:
        data = read_topic(ctx)
        if items:
            data[criteria.KEY] = items
        else:
            data.pop(criteria.KEY, None)
        write_json(ctx.history_path.parent / "topic.json", data, ensure_ascii=False, indent=2)
    return items


def topic_send(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, NO_CHAT)
    text, note = arg_text(request.args.get("text")), arg_text(request.args.get("note"), limits.SEND_NOTE_CHARS)
    if not text:
        return reply(False, "text 不能为空：写这次交给它的事。")
    if lead_of(env, request) is None:
        tone = reply_check.handoff_fix((text, note), prompt_text=text, check_pressure=True)
        if tone:
            return reply(False, f"没有转：{tone}", refused="tone")
    if butler_handoff.choice_error(request.args.get("attachments")):
        return reply(False, butler_handoff.choice_error(request.args.get("attachments")))
    if message_refusal(env, request):
        return reply(False, message_refusal(env, request))
    found = find_topic(env, chat, request.args.get("topic"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, topic = found
    label = topic_label(Path(env.state_dir), ctx.topic_id) or arg_text(request.args.get("topic"))
    lead = lead_of(env, request)
    if projects.enabled() and lead is None and projects.is_member_topic(Path(env.state_dir), ctx.topic_id):
        # A project's thread takes words through the project's lead (project_send), which knows what the others are doing.
        return reply(False, f"{label or '这个话题'} 是专项的话题，不能直接转话：用 projects_list 查专项的 id，"
                            "再用 project_send 把话交给负责人，由它决定要不要再开话题。")
    path, token = record_path(env.state_dir, request), request_token(request)
    mid, words = "main-" + token, composed(text, note)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]
    record = {"request": request.id, "job_key": request.job_key, "chat_id": chat, "topic_id": ctx.topic_id,
              "at": time.time(), **({"note": note} if note else {}), **said_by(lead)}  # The note: the card's 转给 line.
    save(path, record)
    data = {"topic_id": ctx.topic_id, "label": label}
    changed = set_criteria(env, ctx, request.args.get("criteria"))
    if changed is not None:
        data["criteria"] = changed
    title = arg_text(request.args.get("title"), limits.TOPIC_DISPATCH_TITLE_CHARS) or topic_title(Path(env.state_dir), ctx.topic_id)
    owner, items = handed(env, request, ctx)
    # Words handed to a topic are its words' sender's (the butler's, a lead's: WAVE12 C1), as a supplement or a next turn.
    data["handed"] = handed_summary(owner, items)
    source = source_of(env, request, owner)
    delivery = str(request.args.get("delivery") or "").strip().lower() or "steer"
    job = live_turn(app, ctx, chat)
    stage = app.steering.steer_stage(job) if job is not None else "ended"
    if job is not None and stage == "paused":
        # Its turn waits on a live question (app/runtime.py job_stage): words handed on are never its answer (C2).
        return done(path, record, reply(False, waiting_line(label, job, lead), **data, job_id=job.job_id, waiting=True))
    auto_started = False
    if job is None and not workspace_locked(ctx):
        from covey.app.launch.launch import close_open_launches
        from covey.app.launch.launch_submit import launch_in_progress, start_at_once

        if launch_in_progress(ctx):
            return done(path, record, reply(False, f"{label} 正在创建独立 worktree，完成后会自动开始；等它开工后再转。", **data))
        if topic_job_records(Path(env.state_dir), ctx.topic_id, chat_id=chat, status="waiting_workspace"):
            with topic_lock(ctx):
                auto_started = start_at_once(app.submission, ctx, chat, mid, allow_draft=True)
            if not auto_started:
                return done(path, record, reply(False, f"{label} 还在等用户点启动卡上的开始，暂时无法自动开工，没有转；请先在启动卡上点开始后再转。", **data))
            close_open_launches(ctx, chat, env.messenger,
                                "已由负责人按默认配置开工" if lead else "已由管家按默认配置开工", title="已开始")
            refreshed = find_topic(env, chat, ctx.topic_id)
            if not isinstance(refreshed, str):
                app, ctx, topic = refreshed
            job = live_turn(app, ctx, chat)
            stage = app.steering.steer_stage(job) if job is not None else "ended"
            data["started"] = True
    # Only a started/running job forks between queue and steer; a still-queued job merges cleanly without interruption.
    queue_behind = job is not None and delivery == "queue" and stage != "queued"
    # 派活时挑带 (app/memory/memory_picks.py): what the call's ``memory`` names, carried from the turn it starts, or the next one.
    picked = carry(env, ctx, request.args.get("memory"), lead, steered=job is not None and not queue_behind)
    started_prefix = f"已按预选配置替 {label} 开工，" if auto_started else ""

    def end(answer):
        if answer.get("ok"):  # Handed on: it may be the topic whose result goes back to the asking one (交回).
            answer = {**answer, "text": joined(answer["text"], link_back(env, request, ctx, ctx.topic_id, text=text))}
        return done(path, record, {**answer, "text": answer["text"] + picked} if picked else answer)

    handoff = _handoff_record(env, request, butler_handoff.NEXT, owner, items, text, target_topic_id=ctx.topic_id)

    if queue_behind:
        refused = "" if find_job_record(Path(env.state_dir), mid) else app.submission.precheck(ctx, chat, mid)
        if refused:
            return end(reply(False, f"{started_prefix}{label} 的下一轮没有提交：{refused}", **data))
        hand_line(env, ctx, chat, request, record, butler_handoff.NEXT, owner, text, items, token)
        queued_job = None
        if not (find_job_record(Path(env.state_dir), mid) or app.runtime.jobs.settling(mid)):
            content = butler_handoff.shown(owner, text, items)
            sent = butler_handoff.handoff_prompt(butler_handoff.NEXT, label=label, title=title, task=text, owner=owner,
                                                 items=items, extra=note)
            full_path = maybe_save_full_text(ctx.history_path, mid, content, sent)
            append_history(ctx.history_path, "user", content,
                           {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
            queued_job = app.submission.enqueue_chat_job(ctx, content, chat, mid, prompt_content=sent, title=title,
                                                         **({"source": source} if source else {}),
                                                         **({"handoff": handoff} if handoff else {}))
            if queued_job is None:
                return end(reply(False, f"{started_prefix}{label} 的下一轮没有提交：模型配置无法确认。", **data))
            _persist_dispatch_ref(env, request, handoff, topic_id=ctx.topic_id, label=label, title=title, how="send")
        dispatch_card(env, request, ctx.topic_id, **project_hint(request))
        extra = {"job_id": queued_job.job_id} if getattr(queued_job, "job_id", None) else {}
        return end(reply(True, f"{started_prefix}已排到 {label} 的下一轮（在 #{job.job_id} 结束后执行，不打断当前任务）。",
                         **data, **extra, after_job_id=job.job_id, steered=False, queued=True))

    if job is not None:
        steer = butler_handoff.handoff_prompt(butler_handoff.STEER, label=label, title=title, task=text, owner=owner,
                                            items=items, extra=note)
        # Should its turn never take them (it ends unread, or refuses them late): the topic's next turn, as the stopped
        # topic gets below, with their 轮次来源 (app/steer/steering.py end_unread_steers).
        again = next_turn(text=butler_handoff.shown(owner, text, items), title=title, source=source,
                          prompt=butler_handoff.handoff_prompt(butler_handoff.NEXT, label=label, title=title, task=text,
                                                               owner=owner, items=items, extra=note),
                          handoff=handoff)
        try:
            saved = app.steering.deliver_steer(ctx, job, steer, mid, shown=butler_handoff.shown(owner, text, items),
                                               requeue=again)
        except SteerUncertain as exc:
            return end(reply(False, f"{started_prefix}补充可能已送到 {label} 的任务 #{job.job_id}，送达没有确认（{exc}）；"
                                             "不会重发，别再转一次。", **data, job_id=job.job_id, uncertain=True))
        except SteerRefused as exc:  # Nothing was sent (rule 6).
            return end(reply(False, f"{started_prefix}没有送进 {label} 正在跑的任务 #{job.job_id}：{exc}。没有发出；"
                                             "等这一轮结束后再转，或者告诉用户。", **data, job_id=job.job_id))
        _persist_dispatch_ref(env, request, handoff, topic_id=ctx.topic_id, label=label, title=title, how="send")
        hand_line(env, ctx, chat, request, record, butler_handoff.STEER, owner, text, items, token)
        dispatch_card(env, request, ctx.topic_id, mid=job.message_id, **project_hint(request))
        return end(reply(True, f"{started_prefix}已转给 {label}：{steered_words(job, saved)}。",
                                         **data, job_id=job.job_id, steered=True))
    hand_line(env, ctx, chat, request, record, butler_handoff.NEXT, owner, text, items, token)
    # A topic waiting on its question keeps these words for the owner's answer (a held note, never the answer: W0-1, the
    # words are the butler's or a lead's, their source says so: WAVE12 C2), and a topic whose result or question card has
    # not arrived takes nothing. A question the project's lead holds (the triage, never shown to the owner) keeps them too
    # (P1-7), for its answer, the lead's or the owner's.
    waiting = len(app.questions.pending_questions(ctx, chat))
    triaged = any(triage.held(row) for _, row in directory_store(Path(env.state_dir) / "questions").query(
        topic_id=ctx.topic_id, chat_id=chat, status="pending"))
    if app.workspace_command(ctx, words, chat, mid, "\n".join(attachment_block(items)), note_only=True,
                             **({"source": source} if source else {})):
        if waiting:
            return end(reply(True, f"{started_prefix}已转给 {label}，但没有开下一轮，也没有当成回答：它在等用户回答问题，"
                                             f"这条作为补充暂存，用户回答时一起带给它（话题里有暂存卡）。{held_next(lead)}",
                                             **data, steered=False, held=True))
        if triaged:
            return end(reply(True, f"{started_prefix}已转给 {label}，但没有开下一轮，也没有当成回答：它的问题正在分流"
                                             f"（交给负责人，用户还没看到），这条作为补充暂存，这道题答了时一起带给它。{held_next(lead)}",
                                             **data, steered=False, held=True))
        return end(reply(False, f"{started_prefix}{label} 没有开下一轮：它的结果或问题卡还没送达，话题里有说明。", **data))
    if not (find_job_record(Path(env.state_dir), mid) or app.runtime.jobs.settling(mid)):
        refused = app.submission.precheck(ctx, chat, mid)
        if refused:
            return end(reply(False, f"{started_prefix}{label} 的下一轮没有提交：{refused}", **data))
        content = butler_handoff.shown(owner, text, items)
        sent = butler_handoff.handoff_prompt(butler_handoff.NEXT, label=label, title=title, task=text, owner=owner,
                                           items=items, extra=note)
        full_path = maybe_save_full_text(ctx.history_path, mid, content, sent)
        append_history(ctx.history_path, "user", content,
                       {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
        # Its card is headed by the topic's title, not the owner's words about where it goes.
        if app.submission.enqueue_chat_job(ctx, content, chat, mid, prompt_content=sent, title=title,
                                           **({"source": source} if source else {}),
                                           **({"handoff": handoff} if handoff else {})) is None:
            return end(reply(False, f"{started_prefix}{label} 的下一轮没有提交：模型配置无法确认。", **data))
        _persist_dispatch_ref(env, request, handoff, topic_id=ctx.topic_id, label=label, title=title, how="send")
        if not workspace_locked(ctx):
            return end(reply(False, f"{label} 还在等启动卡上的开始，暂时无法自动开工；消息已留在话题里，请先在启动卡上点开始。", **data))
    dispatch_card(env, request, ctx.topic_id, **project_hint(request))
    return end(reply(True, f"{started_prefix}已转给 {label}：它已经停了，开了下一轮。", **data, steered=False))


def next_turn(*, text, prompt, title, source, address="", handoff=None) -> dict:
    """The ``requeue`` of words handed to a topic's running turn (core/deliveries.py handed): what the topic's next turn
    is queued as should the turn never take them, with their 轮次来源 (``source``; none when stamping is off) and the
    title its card is headed by. ``address``: the message whose context is the topic, for one with no root message (a
    project's lead, app/butler/butler_projects.py lead_target)."""
    return {"text": text, "prompt": prompt, "topic": True, **({"title": title} if title else {}),
            **({"source": dict(source)} if source else {}), **({"address": address} if address else {}),
            **({"handoff": dict(handoff)} if handoff else {})}


def waiting_line(label, job, lead) -> str:
    """What the caller of topic_send or project_send is told when the turn there waits on a live question (WAVE12 W2-B):
    nothing went in, and the words are not its answer; the butler answers with question_answer once the owner has said
    it, a project's lead with project_answer or project_escalate when the question was handed to it."""
    head = f"{label or '它'} 的任务 #{job.job_id} 正停在一道实时问题上等用户回答，这次没有送进去，也没有当成回答。"
    if lead is not None:
        return head + ("不要用加话代替回答：问题交给你分流时用 project_answer 替用户答（要有依据）或 project_escalate 转给用户，"
                       "否则等用户答完这道题再转。")
    return head + "用户这句话就是在答那道题，就用 question_answer 交上去；不是的话，等它答完这道题再转。"


def held_next(lead) -> str:
    """What the caller of ``topic_send`` is told to do about the question its words were held for: a project's lead
    (``lead``: lead_of's (id, name), None for the butler) answers or hands on a question the triage gave it, never by sending words; the butler
    waits for the owner, or answers with question_answer once the owner has said the answer himself."""
    if lead is not None:
        return ("不要再用加话代替回答：问题交给你分流时用 project_answer 替用户答（要有依据）或 project_escalate 转给用户，"
                "否则等用户自己回答。")
    return "不要再用加话代替回答：用户说了答案再用 question_answer 交上去，否则等用户在话题里回答。"


# topic_fork ----------------------------------------------------------------------------------------------------

def topic_fork(env, request):
    chat = env.chat()
    if not chat:
        return reply(False, NO_CHAT)
    title, prompt = arg_text(request.args.get("title"), limits.TOPIC_TITLE_CHARS), arg_text(request.args.get("prompt"))
    if not title or not prompt:
        return reply(False, "title 和 prompt 都不能为空。")
    if lead_of(env, request) is None:
        tone = reply_check.handoff_fix((title, prompt), prompt_text=prompt, check_pressure=True)
        if tone:
            return reply(False, f"没有分叉：{tone}", refused="tone")
    if butler_handoff.choice_error(request.args.get("attachments")):
        return reply(False, butler_handoff.choice_error(request.args.get("attachments")))
    if message_refusal(env, request):
        return reply(False, message_refusal(env, request))
    found = find_topic(env, chat, request.args.get("topic"))
    if isinstance(found, str):
        return reply(False, found)
    app, ctx, _ = found
    label = topic_label(Path(env.state_dir), ctx.topic_id) or arg_text(request.args.get("topic"))
    lead = lead_of(env, request)
    if projects.enabled() and lead is None and projects.is_member_topic(Path(env.state_dir), ctx.topic_id):
        # A fork of a project's thread would be no thread of it, out of its lead's sight (W2-B): the lead decides.
        return reply(False, f"{label or '这个话题'} 是专项的话题，不能分叉：用 projects_list 查专项的 id，再用 project_send 把话交给"
                            "负责人，由它决定要不要再开话题。")
    path, token = record_path(env.state_dir, request), request_token(request)
    record = read_object(path)
    if record.get("answer"):
        return record["answer"]
    return once_a_turn(env.state_dir, request, "topic_fork", title, prompt,
                       lambda: _fork(env, request, chat, app, ctx, label, path, token, record, title, prompt),
                       rest={**rest_of(request.args, "title", "prompt"), "source": ctx.topic_id})


def _fork(env, request, chat, app, ctx, label, path, token, record, title, prompt):
    """topic_fork's work once the topic is found and no same call came first: the fork and its first turn."""
    # Its turns on every Harness: one 🔁 换配置 moved to another has its finished turns on the one before.
    lead = lead_of(env, request)
    records = chat_records(env.state_dir, ctx.topic_id, chat)
    if not record.get("fork_topic_id") and (live_turn(app, ctx, chat) is not None
                                            or any(r.get("status") in RUNNING for r in records)):
        if lead is not None:
            return reply(False, f"{label} 正在跑，现在不能分叉；要并行做另一件事，用 project_topic_start 新开话题并在说明里写清参考它的哪些结论。")
        return reply(False, f"{label} 正在跑，现在不能分叉；要并行做另一件事用 topic_start 新开话题，要给同一件事加话用 topic_send。")
    # A topic quiet a month has its finished turns in jobs/archive/ only (core/job_archive.py).
    source = next((r for r in earlier_chat_records(env.state_dir, ctx.topic_id, chat) if r.get("status") in FINISHED), None)
    if source is None:
        return reply(False, f"{label} 还没有结束的任务，不能分叉。")
    record.update(request=request.id, job_key=request.job_key, chat_id=chat, source=ctx.topic_id,
                  job_id=source["job_id"], at=record.get("at") or time.time())
    save(path, record)
    click = "main-" + token
    if "area_root" not in record:  # Decided once, as topic_start's (_open).
        record["area_root"], record["area_taken"] = place(env, request, chat)
        save(path, record)
    forks = app.forks.create_fork(ctx, chat, source, click, area=record.get("area_root") or "", forward=lead is None)
    fork = next(f for f in forks if f.get("token") == fork_token(ctx.topic_id, click))
    record.update(fork_topic_id=fork["topic_id"], root_message_id=fork["root_id"])
    save(path, record)
    new_topic = load_topic(Path(env.state_dir), fork["topic_id"])
    if not (new_topic.get("origin") or {}).get("request"):
        with LOCK:
            new_topic = load_topic(Path(env.state_dir), fork["topic_id"])
            new_topic["origin"] = {"kind": "main", "request": request.id, "job_key": request.job_key, "why": "",
                                   "user_requested": False, "title": title,
                                   "at": record["at"], "fork_of": ctx.topic_id, **said_in(env, request)}
            if lead is not None:
                new_topic["project"] = projects.project_field(lead[0], projects.MEMBER)
            write_json(Path(env.state_dir) / "topics" / fork["topic_id"] / "topic.json", new_topic,
                       ensure_ascii=False, indent=2)
    if "memory_said" not in record:  # 派活时挑带 (app/memory/memory_picks.py), once: before the fork's first turn.
        fork_ctx = env.topics.apps[new_topic["harness_id"]].submission.event_context(
            env.topics.apps[new_topic["harness_id"]].harness.context, {"chat_id": chat, "message_id": fork["root_id"]})
        record["memory_said"] = carry(env, fork_ctx, request.args.get("memory"), lead_of(env, request))
        save(path, record)
    new_label = topic_label(Path(env.state_dir), fork["topic_id"])
    target_app = env.topics.apps[new_topic["harness_id"]]
    mid = "main-" + token
    refused = ""
    if not (find_job_record(Path(env.state_dir), mid) or target_app.runtime.jobs.settling(mid)):
        target = target_app.submission.event_context(
            target_app.harness.context, {"chat_id": chat, "message_id": fork["root_id"]})
        refused = target_app.submission.precheck(target, chat, mid)
        if not refused:
            owner, items = handed(env, request, target, extra_seen=(ctx,))
            content = butler_handoff.shown(owner, prompt, items)
            sent = butler_handoff.handoff_prompt(butler_handoff.FORK, label=new_label, title=title, task=prompt, owner=owner,
                                               items=items, source=label)
            stamped = source_of(env, request, owner)  # Not ``source``: that is the turn the fork is made from.
            handoff = _handoff_record(env, request, butler_handoff.FORK, owner, items, prompt,
                                      source_topic_id=ctx.topic_id, target_topic_id=fork["topic_id"])
            full_path = maybe_save_full_text(target.history_path, mid, content, sent)
            append_history(target.history_path, "user", content,
                           {"message_id": mid, **({"full_text_path": full_path} if full_path else {})})
            if target_app.submission.enqueue_chat_job(target, content, chat, mid, prompt_content=sent, title=title,
                                                      **({"source": stamped} if stamped else {}),
                                                      **({"handoff": handoff} if handoff else {})) is not None:
                _persist_dispatch_ref(env, request, handoff, topic_id=fork["topic_id"], label=new_label, title=title, how="fork")
            else:
                refused = "模型配置无法确认"
    data = {"topic_id": fork["topic_id"], "label": new_label, "root_message_id": fork["root_id"],
            "source_topic_id": ctx.topic_id, "source_job_id": source["job_id"]}
    if refused:
        return done(path, record, reply(False, f"已从 {label} 的任务 #{source['job_id']} 分叉出 {new_label}「{title}」，"
                                        f"但第一轮没有提交：{refused}（话题里也说了）。", **data, started=False))
    return done(path, record, reply(True, f"已从 {label} 的任务 #{source['job_id']} 分叉出 {new_label}「{title}」，"
                                     "第一轮已提交。" + str(record.get("memory_said") or ""), **data))


TOOLS = {"topic_start": topic_start, "topic_send": topic_send, "topic_fork": topic_fork}
