"""负责人话题串 (docs/projects.md 负责人话题串, COVEY_LEAD_THREAD=1, off unset): what a project's lead hands its topics, said in
the thread under its 专项卡 (app/project/project_cards.py), one message for each call of project_topic_start, project_topic_send
or project_topic_stop that went through (app/project/project_tools.py). The task card of a lead's turn the owner is in goes in the
same thread (core/placement.py thread_card), and what the owner writes there is the lead's: the card's alias routes it, as it
routes a quote of the card, and each message here is routed to the lead too.

Why a thread and not the chat's top level: the lead hands out work in most of its turns, its wake-ups too, and the owner reads
its 专项卡 and its reports there; the thread keeps every task the lead wrote, word for word, one tap away from the card."""
from __future__ import annotations

from pathlib import Path

from covey.core import projects
from covey.core.topics import remember_topic_message, route_message, topic_label

SHOWN = 1500  # Characters of the lead's words a message shows; the rest is in the topic's own thread, and the message says so.
HEADS = {"start": "→ {label} 开工", "send": "→ {label} 加话", "queue": "→ {label} 排到下一轮",
         "fork": "→ {label} 分叉", "stop": "⏹ 停了 {label}"}


def words(request, what, label) -> str:
    """What the thread says of the lead's call ``request`` (``what``: start, send, queue, fork or stop) on the topic ``label`` (T12): a head
    line, the task as the lead wrote it (``prompt`` or ``text``; a stop's ``why`` on its head line), then what came with it."""
    args = request.args
    head = HEADS[what].format(label=label)
    if what == "stop":
        why = " ".join(str(args.get("why") or "").split())
        return head + (f"：{why}" if why else "")
    opens = what in ("start", "fork")
    title = " ".join(str(args.get("title") or "").split()) if opens else ""
    body = str(args.get("prompt" if opens else "text") or "").strip()
    if len(body) > SHOWN:
        body = body[:SHOWN] + f"…（还有 {len(body) - SHOWN} 字，全文在 {label} 的话题串里）"
    extra = []
    note = " ".join(str(args.get("note") or "").split())
    if note:
        extra.append(f"背景：{note}")
    files = args.get("attachments")
    if isinstance(files, list) and files:
        extra.append("附件：" + "、".join(str(name) for name in files))
    picks = args.get("memory")
    if isinstance(picks, list) and picks:
        extra.append(f"带上 {len(picks)} 条记忆")
    if str(args.get("approval") or "").strip():
        extra.append("带上了部署授权")
    return "\n\n".join(part for part in (head + (f"：{title}" if title else ""), body, "\n".join(extra)) if part)


def handed(env, project_id, request, topic, what) -> None:
    """Say in the thread of project ``project_id``'s 专项卡 what its lead's call ``request`` did to ``topic`` (``words``), with
    COVEY_LEAD_THREAD on and the card sent (a project without one says nothing). Keyed by the request, so a call run again says
    nothing new; the message is routed to the lead. Called once the call went through, no lock held; never raises: the call is
    done either way, so a failure is logged and the thread misses that line."""
    if not projects.thread_enabled():
        return
    state = Path(env.state_dir)
    try:
        record = projects.read_record(state, project_id)
        card, chat = projects.card_message(record), str(record.get("chat_id") or "")
        lead = str(record.get("lead_topic_id") or "")
        if not (card and chat and lead):
            return

        def sent(message):
            remember_topic_message(state, lead, chat, message)
            route_message(state, chat, message, lead, holder=lead)
        # A reply to the card goes in its thread: the card is the lead's, whose replies are never at the top level
        # (core/placement.py Row.reply_top_level, feishu/message_request.py reply_in_thread).
        env.messenger.send_message(env.profile, chat, words(request, what, topic_label(state, topic) or topic[:8]),
                                   env.voice.key("lead-thread", str(request.id)), reply_to_message_id=card,
                                   voice=env.voice, on_sent=sent)
    except Exception as exc:  # noqa: BLE001 - the hand-out is done; only its line in the thread is missing
        env.runtime.log(f"lead thread line not sent project={project_id[:8]} what={what}: {type(exc).__name__}: {exc}")
