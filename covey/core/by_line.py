"""Who did it and when, the grey line a group's card writes under its result (docs/ui.md U36, "张三 · 14:05"): the person's
name as the Bridge already has it, the time, and where when it was not in Feishu ("在网页上"). A private chat's cards say
"你" and have no such line. Reads only what is kept already: the owner's name and open_id (bot-identity.json, written at
the start) and a group's names (core/spaces.py note_group); it asks Feishu for nothing (app/access.py learn_name fills
the names in). ``speaker`` is the same name as a prompt gives it, with whose it is: the owner's or a member's."""
from __future__ import annotations

import datetime
import time

from covey.core.groups import read_group
from covey.core.spaces import read_space
from covey.core.state import read_object

MEMBER = "群成员"  # A group member whose name the Bridge does not have.
OWNER = "用户"  # The owner, whose name the Bridge does not have (docs/glossary.md 用户).
WEB = "在网页上"
OWNER_ROLE = "用户本人"  # ``speaker``: after the owner's name, telling him from the members.
SENDER_HEAD = "发送者："  # The line a group message's prompt starts with, then ``speaker`` (app/access.py sender_label).


def in_group(state_dir, chat_id) -> bool:
    """Whether ``chat_id`` is a group the Bridge serves (core/groups.py or core/spaces.py has its record); False for a direct chat."""
    if not chat_id:
        return False
    cid = str(chat_id)
    return bool(read_group(state_dir, cid)) or bool(read_space(state_dir, cid))


def person(state_dir, chat_id, open_id="") -> str:
    """The name of ``open_id`` in group ``chat_id``: the owner's (an empty ``open_id`` is the owner's: a record keeps the
    open_id of a member only, ``answer_by_id``, ``cancel_requested_by_id``), a member's as the group's record has it,
    else MEMBER."""
    identity = read_object(state_dir / "bot-identity.json") if state_dir is not None else {}
    if not open_id or open_id == identity.get("owner"):
        name = identity.get("owner_name")
        return name.strip() if isinstance(name, str) and name.strip() else OWNER
    names = read_space(state_dir, chat_id).get("names")
    name = names.get(open_id) if isinstance(names, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else MEMBER


def speaker(state_dir, chat_id, open_id, owner) -> str:
    """Who said a message in group ``chat_id`` as a prompt names them (the 发送者 line a group message starts with, the
    history's turns, 群里前面的消息): "李四（用户本人）" for the owner (``owner``: app/access.py is_owner said so, which knows
    his other accounts too), "张三（群成员）" for a member the group's record names; without the name "用户" and
    "群成员 <the open_id's last 8>"."""
    if owner:
        name = person(state_dir, chat_id)
        return OWNER if name == OWNER else f"{name}（{OWNER_ROLE}）"
    name = person(state_dir, chat_id, open_id)
    if name != MEMBER:
        return f"{name}（{MEMBER}）"
    tail = str(open_id or "")[-8:]
    return f"{MEMBER} {tail}" if tail else MEMBER


def clock(at) -> str:
    """``at`` (epoch seconds, or an ISO 8601 text as a job record keeps its times) as HH:MM, local time; '' when it is not
    a time."""
    try:
        if isinstance(at, bool):
            return ""
        if isinstance(at, (int, float)):
            return time.strftime("%H:%M", time.localtime(at)) if at > 0 else ""
        if isinstance(at, str) and at.strip():
            return datetime.datetime.fromisoformat(at.strip()).astimezone().strftime("%H:%M")
    except (ValueError, OverflowError, OSError):
        return ""
    return ""


def text(name, at, how="") -> str:
    """"张三 · 14:05" (``how`` after them: "张三 · 14:05 · 在网页上"); the parts there are."""
    return " · ".join(part for part in (name, clock(at), how) if part)


def line(state_dir, chat_id, open_id, at, how="") -> str:
    """The grey line of who did it at ``at`` in ``chat_id``: ``text`` of their name, only in a group; '' in a direct chat
    (the card says 你 there)."""
    if not in_group(state_dir, chat_id):
        return ""
    return text(person(state_dir, chat_id, open_id), at, how)
