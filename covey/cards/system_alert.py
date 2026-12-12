"""The alert a plugin's background monitor sends the owner (app/plugins/plugin_alerts.py): one card in the private chat when
what it watches breaks (⚠️ <title> 不可用, what it said, since when, its detail in grey), the same card redrawn in place once it
is back (✅ <title> 已恢复 · 断了 25 分钟（23:50–00:15）). Times are the machine's local time, as on every card.
``alert_text``: the alert in Markdown, for a channel without cards and for Feishu when it refuses the card."""
from __future__ import annotations

import time

from covey.cards.elements import md, note, panel_header, styled_panel
from covey.core.text import safe_text

SUMMARY_CHARS, DETAIL_CHARS, TITLE_CHARS = 80, 400, 40
CLOSING = ("）", "】", "」", "』", "》")
LEVELS = {"error": ("red", "不可用"), "warning": ("orange", "有异常"), "info": ("blue", "提醒")}


def clock(seconds, dated=False):
    return time.strftime("%m-%d %H:%M" if dated else "%H:%M", time.localtime(seconds))


def outage(seconds):
    """How long it was gone: 不到 1 分钟, 25 分钟, 2 小时 5 分钟."""
    minutes = int(max(0, seconds) // 60)
    if minutes < 1:
        return "不到 1 分钟"
    if minutes < 60:
        return f"{minutes} 分钟"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} 小时" + (f" {minutes} 分钟" if minutes else "")


def headline(title, level):
    """``title`` and what happened to it (不可用, 已恢复): a space between, none after a closing bracket."""
    words = "已恢复" if level == "resolved" else LEVELS.get(level, LEVELS["error"])[1]
    title = safe_text(title, TITLE_CHARS)
    return f"{title}{'' if title.endswith(CLOSING) else ' '}{words}"


def alert_card(title, level, summary, since, detail=""):
    color = LEVELS.get(level, LEVELS["error"])[0]
    elements = [md(safe_text(summary or "插件没有说原因", SUMMARY_CHARS)), note(f"从 {clock(since)} 起")]
    if detail:
        elements.append(note(safe_text(detail, DETAIL_CHARS)))
    label = headline(title, level)
    return styled_panel(panel_header("robot_outlined", label, color=color), elements, label)


def resolved_card(title, summary, since, until):
    dated = until - since >= 86400
    elements = [md(f"已恢复 · 断了 {outage(until - since)}（{clock(since, dated=dated)}–{clock(until, dated=dated)}）")]
    if summary:
        elements.append(note(safe_text(summary, SUMMARY_CHARS)))
    label = headline(title, "resolved")
    return styled_panel(panel_header("robot_outlined", label, color="green"), elements, label)


def alert_text(title, level, summary, since, detail=""):
    lines = [f"**{headline(title, level)}**", safe_text(summary or "插件没有说原因", SUMMARY_CHARS), f"从 {clock(since)} 起"]
    return "\n".join(lines + ([safe_text(detail, DETAIL_CHARS)] if detail else []))
