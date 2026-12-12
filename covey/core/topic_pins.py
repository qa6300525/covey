"""The topics the owner pinned (置顶) on the web workbench, top of its sidebar (data contract v59, docs/web.md 置顶).

<state>/topic-pins.json: {schema_version, chats: {chat_id: {topic_id: at}}}, ``at`` the epoch seconds it was pinned; a chat's
topics in the order of their ``at``, the earliest first, so a topic pinned later goes last and the others keep their place. The page
pins and unpins one with the ``topic_pin`` operation (app/web/web_ops.py), which may bring back the ``at`` an unpin took away (its 撤销),
so the topic is back where it was. A topic whose topic.json is gone, is another chat's or is retired is dropped from its chat when
writing (``set_pin``), and whoever reads them leaves out what it does not know.

One small file for every chat, read for the write and written whole under its lock (``resource_lock``, core/state.py
read_for_write: one that cannot be read is not written over), renamed in (write_json); a reader reads it without the lock,
before or after a write.
"""
from __future__ import annotations

import math
import time
from pathlib import Path

from covey.core.locks import resource_lock
from covey.core.state import Unreadable, read_for_write, read_object, write_json
from covey.core.topics import topic_file

FILE = "topic-pins.json"
SKEW = 60.0  # An ``at`` brought back may be this far ahead of the Bridge's clock (the page's, a phone's), no further.


def path(state_dir) -> Path:
    return Path(state_dir) / FILE


def _seconds(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        return None
    return float(value)


def _chat_pins(record, chat) -> dict:
    chats = record.get("chats") if isinstance(record.get("chats"), dict) else {}
    found = chats.get(str(chat)) if chat else None
    if not isinstance(found, dict):
        return {}
    pins = {}
    for topic, at in found.items():
        seconds = _seconds(at)
        if isinstance(topic, str) and topic and seconds is not None:
            pins[topic] = seconds
    return pins


def read(state_dir, chat) -> dict:
    """{topic_id: at} of ``chat``'s pinned topics, the earliest pinned first; {} when there are none or the file cannot be read."""
    if not state_dir or not chat:
        return {}
    pins = _chat_pins(read_object(path(state_dir)), chat)
    return dict(sorted(pins.items(), key=lambda item: (item[1], item[0])))


def all_pinned(state_dir, strict: bool = False) -> set[str]:
    """Every pinned topic id across all chats in ``topic-pins.json``.

    When ``strict`` is True, reads via ``read_for_write`` so a transiently unreadable file raises ``Unreadable``
    rather than looking empty (used by job archiving to avoid evicting pinned topics on transient disk errors).
    """
    if not state_dir:
        return set()
    file = path(state_dir)
    record = read_for_write(file) if strict else read_object(file)
    chats = record.get("chats") if isinstance(record.get("chats"), dict) else {}
    return {topic for chat in chats for topic in _chat_pins(record, chat)}


def _alive(state_dir, chat, topic) -> bool:
    """Whether ``topic`` is still one ``chat`` can have pinned: its topic.json exists, belongs to ``chat``, and is not
    a retired front-desk topic. Unreadable files (transient disk/NAS glitches) are kept rather than dropped, and topics
    frozen by a retired Harness or provider remain pinned so they stay visible and switchable."""
    try:
        data = read_for_write(topic_file(Path(state_dir), topic))
    except Unreadable:
        return True
    return bool(data) and data.get("chat_id") == chat and data.get("retired") != "desk"


def set_pin(state_dir, chat, topic, pinned, at=None, now=None) -> bool:
    """Pin (``pinned``) or unpin ``topic`` in ``chat``; whether that changed anything (False: it was so already). A pin keeps the
    ``at`` it has; a new one takes ``at`` when given (an unpin's 撤销 bringing its old one back), else ``now``. Topics no longer
    alive are dropped first, and written so, whatever this call does.
    ValueError when the file is there but cannot be read (core/state.py read_for_write): it is left as it was."""
    now = time.time() if now is None else now
    at = _seconds(at)
    if at is not None and at > now + SKEW:
        at = None
    file = path(state_dir)
    with resource_lock("topic-pins", str(file)):
        try:
            record = read_for_write(file)
        except Unreadable as exc:
            raise ValueError("置顶的记录这会儿读不出来，没改，稍后再试") from exc
        chats = dict(record["chats"]) if isinstance(record.get("chats"), dict) else {}
        before = _chat_pins(record, chat)
        pins = {key: value for key, value in before.items() if key == topic or _alive(state_dir, chat, key)}
        changed = False
        if pinned and topic not in pins:
            pins[topic] = at if at is not None else now
            changed = True
        elif not pinned and topic in pins:
            del pins[topic]
            changed = True
        if pins != before:
            if pins:
                chats[chat] = pins
            else:
                chats.pop(chat, None)
            write_json(file, {"schema_version": 1, "chats": chats})
        return changed
