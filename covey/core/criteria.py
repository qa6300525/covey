"""A topic's completion criteria (完成标准): 1 to MAX_ITEMS short lines saying when its work is done, kept in its
topic.json (KEY). The butler gives them when it opens the topic (topic_start ``criteria``) and changes them when the
owner says so (topic_send ``criteria``, app/butler/butler_topics.py); a Q&A topic carries none. Each turn of a topic that has
them is told them (``note``, after its checkpoint file, app/turns/runs.py) and marks each in its checkpoint (``marks``:
满足 / 没满足 / 没查); its answer card shows only the ones not met (``unmet``, cards/answer_card.py criteria_element).
A topic without criteria, and every turn of it, is as before."""
from __future__ import annotations

import json
import re
from pathlib import Path

from covey.core import limits
from covey.core.state import read_object

KEY = "criteria"
MAX_ITEMS = limits.CRITERIA_MAX
ITEM_CHARS = 80
MET, UNMET, UNCHECKED = "满足", "没满足", "没查"
STATES = (MET, UNMET, UNCHECKED)
EVIDENCE_CHARS = 120
MARKER = re.compile(r"^(?:[-•·*]|\d{1,2}[.、)）])\s*")  # A list's own marker before a line ("1. ", "- ").

RULE = ("完成标准（这件事做到这些才算完，这一轮结束前逐条核对）：\n{items}\n"
        '在检查点写 criteria：[{{"item":"标准原文","state":"满足|没满足|没查","evidence":"一句依据：跑了什么、看到什么"}}]，'
        "每条一项；没实际查过的写“没查”，别把推断写成满足。")


def _line(value, limit) -> str:
    if not isinstance(value, (str, int, float)) or isinstance(value, bool):
        return ""
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def clean(raw) -> list | None:
    """A call's ``criteria`` as at most MAX_ITEMS lines of at most ITEM_CHARS each, empty and repeated ones left out:
    a list of texts, or one text a line each. None when it is neither (the call gave none)."""
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        return None
    items = []
    for value in raw:
        line = MARKER.sub("", _line(value, ITEM_CHARS)).strip()
        if line and line not in items:
            items.append(line)
    return items[:MAX_ITEMS]


def of_topic(topic) -> list:
    """The criteria of a topic.json's data ``topic``; [] for none."""
    found = clean((topic or {}).get(KEY)) if isinstance(topic, dict) else None
    return found or []


def read(state_dir, topic_id) -> list:
    """The criteria of the topic ``topic_id``; [] for none or a topic.json that cannot be read."""
    if not topic_id or "/" in str(topic_id) or str(topic_id).startswith("."):
        return []
    try:
        return of_topic(read_object(Path(state_dir) / "topics" / str(topic_id) / "topic.json"))
    except (OSError, ValueError, TypeError):
        return []


def note(items) -> str:
    """The lines each turn of a topic with ``items`` is told, '' without."""
    if not items:
        return ""
    return RULE.format(items="\n".join(f"{index}. {item}" for index, item in enumerate(items, 1)))


def marks(cp) -> list:
    """The checkpoint's ``criteria`` as [(item, state, evidence)], an unknown state read as 没查; [] without."""
    raw = cp.get(KEY) if isinstance(cp, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    found = []
    for entry in raw if isinstance(raw, list) else ():
        if not isinstance(entry, dict):
            continue
        state = _line(entry.get("state"), 8)
        found.append((_line(entry.get("item"), ITEM_CHARS), state if state in STATES else UNCHECKED,
                      _line(entry.get("evidence"), EVIDENCE_CHARS)))
    return found


PREFIX_CHARS = 8  # The fewest characters one item's words must share as the other's beginning to be taken for it.


def _words(text) -> str:
    """An item as marks are matched to it: spaces folded, a list marker and the "…" (or "...") of a clipped one left
    out."""
    text = MARKER.sub("", " ".join(str(text or "").split()))
    while text.endswith(("…", "...")):
        text = text[:-1] if text.endswith("…") else text[:-3]
    return text.strip()


def _begins(one, other) -> bool:
    """Whether the shorter of two items' words is the other's beginning: an item clipped to ITEM_CHARS when kept (``…``)
    and its mark written out whole, or clipped at another place."""
    short, long = sorted((one, other), key=len)
    return len(short) >= PREFIX_CHARS and long.startswith(short)


def unmet(items, cp) -> list:
    """[(state, item)] of each of the topic's ``items`` its turn's checkpoint ``cp`` does not mark 满足: 没满足, or 没查
    for one it marks so or not at all. A mark names its item by its words (``_words``: the same, else one the other's
    beginning, as a clipped item and its mark written whole); with as many marks as items, one no mark names takes the
    mark in its place when that mark names no item (a second mark of another item is not taken for it)."""
    found = marks(cp)
    words = [_words(item) for item, _, _ in found]
    free = list(range(len(found)))  # The marks not yet taken for an item.
    states = {}
    mine = [_words(item) for item in items]
    for index in range(len(items)):
        # The last mark of an item counts, as a turn that marks one twice means its later word.
        taken = next((mark for mark in reversed(free) if mine[index] and words[mark] == mine[index]), None)
        if taken is not None:
            states[index] = found[taken][1]
            free.remove(taken)
    # Then by beginnings, the pair sharing the most first: a short item that begins a longer one's words does not take
    # the longer one's mark.
    pairs = sorted(((min(len(mine[index]), len(words[mark])), mark, -index, index) for index in range(len(items))
                    for mark in free if index not in states and mine[index] and words[mark]
                    and _begins(mine[index], words[mark])), reverse=True)
    for _, mark, _, index in pairs:  # Of two marks of one item, the later; of two items, the first.
        if index not in states and mark in free:
            states[index] = found[mark][1]
            free.remove(mark)
    if len(found) == len(items):
        # Only a mark that names no item at all: one of another item's (written twice) is not this one's.
        named = {mark for mark in free if words[mark] and any(
            one and (one == words[mark] or _begins(one, words[mark])) for one in mine)}
        for index in range(len(items)):
            if index not in states and index in free and index not in named:
                states[index] = found[index][1]
    rows = []
    for index, item in enumerate(items):
        state = states.get(index, UNCHECKED)
        if state != MET:
            rows.append((state, item))
    return rows
