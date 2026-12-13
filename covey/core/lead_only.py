"""The Bridge's lines written for a project's lead alone, which a lead's hand-on never quotes to a topic.

When the owner answers a lead's question card, the Bridge adds lines after his answer telling the lead what to do with it:
the approval it may now pass (``DEPLOY_APPROVAL``, ``ACTION_APPROVAL``) and the ref that names his answer as the ground of a
drop in the 目标检查表 (``CHECKLIST_DROP``, core/project_checklist.py ask_line). They are the lead's: a topic it hands work
on to has no use for them and no tool to act on them. The lead's hand-on quotes the owner's words of its turn
(app/butler_topics.py lead_heard) without them.

Every line here is a template the Bridge fills (``str.format``); ``is_lead_only`` matches a line against each by all of its
fixed text, in order, from the line's start to its end, so a line of the owner's own that only looks like one stays.
Standard library only."""
from __future__ import annotations

import re
import string

DEPLOY_APPROVAL = ("[Bridge] 主人在问题卡上同意部署（凭证 {id}，{hours} 小时内有效、只能用一次）：派部署时 project_topic_send 或 "
                   "project_topic_start 带 approval=\"{id}\"，任务说明只写这一批的提交（{commits}）。")
DEPLOY_APPROVAL_USER = ("[Bridge] 用户在问题卡上同意部署（凭证 {id}，{hours} 小时内有效、只能用一次）：派部署时 project_topic_send 或 "
                        "project_topic_start 带 approval=\"{id}\"，任务说明只写这一批的提交（{commits}）。")
ACTION_APPROVAL = ("[Bridge] 主人在问题卡上同意{label}（凭证 {id}，{hours} 小时内有效、只能用一次）：派活时 project_topic_send 或 "
                   "project_topic_start 带 approval=\"{id}\"（目标：{target}）。")
ACTION_APPROVAL_USER = ("[Bridge] 用户在问题卡上同意{label}（凭证 {id}，{hours} 小时内有效、只能用一次）：派活时 project_topic_send 或 "
                        "project_topic_start 带 approval=\"{id}\"（目标：{target}）。")
CHECKLIST_DROP = "[Bridge] 这道题是主人本人答的：要据此把目标检查表的条目标 dropped，evidence 写 ask:{token}。"
CHECKLIST_DROP_USER = "[Bridge] 这道题是用户本人答的：要据此把目标检查表的条目标 dropped，evidence 写 ask:{token}。"
LINES = (
    DEPLOY_APPROVAL,
    DEPLOY_APPROVAL_USER,
    ACTION_APPROVAL,
    ACTION_APPROVAL_USER,
    CHECKLIST_DROP,
    CHECKLIST_DROP_USER,
)
# Each template's fixed text around and between its fields, in order (every one starts and ends with fixed text).
_PIECES = tuple(tuple(literal for literal, *_ in string.Formatter().parse(line)) for line in LINES)


def _fits(line, pieces) -> bool:
    head, *middle, tail = pieces
    if len(line) < len(head) + len(tail) or not (line.startswith(head) and line.endswith(tail)):
        return False
    at, end = len(head), len(line) - len(tail)
    for piece in middle:
        found = line.find(piece, at, end)
        if found < 0:
            return False
        at = found + len(piece)
    return True


def is_lead_only(line) -> bool:
    """Whether ``line`` (one line, its surrounding blanks aside) is one of ``LINES`` as the Bridge filled it."""
    text = str(line or "").strip()
    return any(_fits(text, pieces) for pieces in _PIECES)


def without(text) -> str:
    """``text`` without its lines that are the lead's alone (``is_lead_only``), the blank lines they leave folded into one;
    ``text`` itself, untouched, when it has none."""
    text = str(text or "")
    lines = text.split("\n")
    kept = [line for line in lines if not is_lead_only(line)]
    if len(kept) == len(lines):
        return text
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
