"""The task card's status line: the status and its time styled (status_markdown, the slim card's too), and its
elements, in two parts on a card that has the row of tiles (status_elements)."""

from __future__ import annotations

import re
from typing import Any

from covey.cards.elements import button_row, grey, shown_width, topic_button
from covey.cards.ui import state_pill
from covey.core.turn_words import TONES


ACTIVITY_ELEMENT_ID = "activity"
# What the status line says besides the status and its time (阶段, 当前, why it stops), under the row of the
# status and the tiles and as wide as the card (the "A 一行仪表" sample). A card
# sent before has no such element: its status line says it all (StreamingReply.status_rows).
STATUS_MORE_ID = "activity_more"
# The 看看 button under the status line of a turn that may be stuck (core/progress.py maybe_stuck; Cards.show_stuck): a
# read-only look at its processes, log and latest output (app/turns/stuck_check.py), its kind LOOK_KIND in app/card_actions.py.
LOOK_ID = "stuck_look"
LOOK_KIND = "bridge_job_look"
LOOK_LABEL = "看看"
RAN = "已运行 "
RAN_MINUTES = 3  # From this many minutes on, 已运行 says minutes alone: the line is written once a minute then.
# How wide (cards/elements.py shown_width: a CJK character two) the first word of a status line may be beside the task
# card's title (cards/streaming.py task_head), as wide as it needs: a sentence there (正在整理本轮结果，完成后将展示需要
# 确认的内容。) took a phone's row and squeezed the title to a character a line and the badge onto two (T995). A
# state (TONES) always stands there; ↪ 已回答 → #2806 and 正在处理本轮消息 still do.
BESIDE_WIDTH = 18
# How wide a whole one-line status may be beside the title: a state and its time (停住了 · 用时 5 分 19 秒).
LINE_WIDTH = 30


def tagged(head: str) -> str:
    """A status line's first word (core/turn_words.py TONES) as its state's coloured tag (cards/ui.py state_pill), the
    way the answer card's row says a state; any other words as they are (an older card's line led by an emoji, a device's line)."""
    return state_pill(TONES[head]) if head in TONES else head


def beside_title(head: str) -> bool:
    """Whether ``head``, a status line's first word (before " · "), stands beside the task card's title: a state
    (core/turn_words.py TONES) or a few words (BESIDE_WIDTH); a sentence goes under the title's row (``status_rows``)."""
    return head in TONES or shown_width(head) <= BESIDE_WIDTH


def fits_beside(text: str) -> bool:
    """Whether the status line ``text`` (plain, as ``status_markdown`` takes it) is one line short enough for beside
    the task card's title (cards/streaming.py task_head): its first word ``beside_title``, the line LINE_WIDTH at most."""
    text = str(text or "").strip()
    return "\n" not in text and beside_title(text.partition(" · ")[0]) and shown_width(text) <= LINE_WIDTH


def status_markdown(text: str) -> str:
    """The status line as the card shows it, from the plain text its producers write (core/longtask.py
    TaskMonitor, cards/review.py outcome_line, STOPPING; a job record keeps the plain text): the first line's status
    as a coloured tag (``tagged``: 在做, 有结果, 停住了 …), its words after it (14:41 结束) grey on the same line, the
    lines under it (what the task does now) grey below. In the task card's title row since 2026-11-22 (the owner:
    "有结果"这几个字占的视觉太高, 用标题里一个带底色的标签代替); a ``##`` heading and a dot before. Text already styled
    (an older card's ``##`` line) is left as it is."""
    text = str(text or "")
    if not text.strip() or text.startswith("## "):
        return text or " "
    first, _, rest = text.partition("\n")
    head, _, details = first.partition(" · ")
    line = tagged(head) + (" " + grey(details) if details.strip() else "")
    return "\n".join([line] + [grey(line) for line in rest.split("\n") if line.strip()])


def activity_element(content: str = "等待处理") -> dict[str, Any]:
    """The task card's status line (``activity``), styled by ``status_markdown``."""
    return {"tag": "markdown", "element_id": ACTIVITY_ELEMENT_ID, "text_size": "notation",
            "content": status_markdown(content)}


def slim_status_markdown(text: str) -> str:
    """The slim card's status line (SLIM_DETAILS_ID's card) from the plain text its producers write, on one line:
    the status and its time (``status_rows``) in the card's text, the rest grey after " · ", its lines joined
    with " · " too (在做 · 已运行 6 秒 · 现在：…; 有结果 · 用时 13 秒), its status word a tag (``tagged``). No ``##`` heading.
    Text already styled is left as it is."""
    text = str(text or "")
    if not text.strip() or text.startswith("## "):
        return text or " "
    first, _, more = text.partition("\n")
    head, *segments = first.split(" · ")
    head = tagged(head)
    timed = [part for part in segments
             if part.startswith(("已运行 ", "用时 ")) or re.search(r"\d{1,2}:\d{2} 结束$", part)]
    rest = [part.strip() for part in [*(part for part in segments if part not in timed), *more.split("\n")]
            if part.strip()]
    return " · ".join([head, *timed]) + (" · " + grey(" · ".join(rest)) if rest else "")


def slim_activity_element(content: str = "等待处理") -> dict[str, Any]:
    """The slim card's status line (``activity``, the same ID), styled by ``slim_status_markdown``."""
    return {"tag": "markdown", "element_id": ACTIVITY_ELEMENT_ID, "text_size": "normal_v2",
            "content": slim_status_markdown(content)}


def slim_start(content: str) -> tuple[str, str]:
    """A slim card's first (status line, body) from the body it is created with: a queued card's body
    (cards/review.py render_stream_status: **执行进度**, 阶段：…, its notes) goes in the status line, its
    stage first and its notes after it; any other body stays the body."""
    lines = [line for line in str(content or "").split("\n") if line.strip()]
    if not lines or lines[0] != "**执行进度**" or len(lines) < 2 or not lines[1].startswith("阶段："):
        return "等待处理", content
    stage = lines[1].removeprefix("阶段：")
    notes = [line.removeprefix("- ").strip() for line in lines[2:] if line.strip() != "执行进度："]
    return "\n".join([stage, *notes]), ""


def status_rows(text: str, io: bool = False) -> tuple[str, str]:
    """``text``, a status line as its producers write it, split for a card with STATUS_MORE_ID: the status with
    how long it has run or when it ended (在做 · 已运行 6 分 19 秒, 有结果 · 20:01 结束), beside the title
    (cards/streaming.py task_head); the rest (阶段, 当前, why it stops, a retry's attempt and reason), under it, as
    wide as the card. Both as plain text. A first word that is a sentence, not a state (``beside_title``: a device's
    line, 超过 7 天未处理…), goes under it too, and nothing but its time stays beside the title. On a card with the
    输入/输出 box (``io``) 已运行 is in 输出 (``ran_of``), on neither part."""
    text = str(text or "")
    if text.startswith("## "):
        return text, ""
    first, _, rest = text.partition("\n")
    head, *segments = first.split(" · ")
    if io:
        segments = [part for part in segments if not part.startswith(RAN)]
    beside = [part for part in segments if part.startswith(RAN) or part.endswith(" 结束")]
    below = [part for part in segments if part not in beside]
    if not beside_title(head):
        head, below = "", [head, *below]
    lines = [" · ".join(below), *rest.split("\n")]
    return " · ".join(part for part in (head, *beside) if part), "\n".join(line for line in lines if line.strip())


def ran_of(text: str) -> str:
    """How long the run of the status line ``text`` has gone (its "已运行 …" part), as the 输出 box shows it: minutes
    alone from RAN_MINUTES on ("12分", not "12分05秒" a minute long); "" without one."""
    first = str(text or "").partition("\n")[0]
    return ran_shown(next((part[len(RAN):].strip() for part in first.split(" · ")[1:] if part.startswith(RAN)), ""))


def ran_shown(ran: str) -> str:
    """``ran``, an 已运行 as core/metrics.py took_text writes it, as the 输出 box shows it (``ran_of``)."""
    found = re.fullmatch(r"(\d+)分\d+秒", ran)
    return f"{found.group(1)}分" if found and int(found.group(1)) >= RAN_MINUTES else ran


def more_element(text: str = "") -> dict[str, Any]:
    """STATUS_MORE_ID with the rest of a status line (``status_rows``): its first line as the card's text, the
    lines under it grey; empty when there is none (CardKit takes "" and draws nothing)."""
    first, *rest = text.split("\n") if text.strip() else [""]
    content = "\n".join([first, *(grey(line) for line in rest)])
    return {"tag": "markdown", "element_id": STATUS_MORE_ID, "text_size": "normal_v2", "content": content}


def status_elements(content: str, rows: bool, slim: bool = False, io: bool = False) -> list[dict[str, Any]]:
    """What a write of the status line ``content`` puts on a card: the line alone (``activity_element``; on a slim
    card, ``slim``, ``slim_activity_element``), or on a card with STATUS_MORE_ID (``rows``) its two parts
    (``status_rows``; with the 输入/输出 box, ``io``, without 已运行)."""
    if slim:
        return [slim_activity_element(content)]
    if not rows:
        return [activity_element(content)]
    top, more = status_rows(content, io)
    return [activity_element(top), more_element(more)]


def look_element(job: Any) -> dict[str, Any]:
    """The 看看 button (LOOK_ID) of ``job``'s task card, in a row of its own under the status line."""
    value = {"kind": LOOK_KIND, "topic_id": getattr(job, "topic_id", "") or "", "job_id": getattr(job, "job_id", 0)}
    return button_row([topic_button(LOOK_LABEL, element_id="stuck_look_button", value=value)], LOOK_ID)
