"""The buttons that rerun a stopped task, and the card of one whose task card cannot take them any more
(app/clicks/task_controls.py, app/turns/auto_retry.py and app/clicks/cards.py decide which; app/turns/outbox.py names the label);
``recovery_view`` draws that card from what app/turns/recovery_cards.py read."""
from __future__ import annotations

import datetime as _dt
import json
from dataclasses import dataclass
from types import SimpleNamespace

from covey.cards.elements import BUTTON_SPACING, card, fold, grey, markdown_panel, md, plain, topic_button
from covey.cards.streaming import task_head
from covey.cards.topic_actions import GO_ON, SWITCH_OPEN, switch_panel
from covey.cards.ui import BODY_PADDING, BODY_SPACING, banded
from covey.core import look
from covey.core.text import literal
from covey.cards.trace_view import TraceView
from covey.core.trace import ToolTrace, finish_record_trace
from covey.cards.trace_updates import panel_json

RETRY_KIND = "bridge_job_retry"
# The next steps of a task that did not succeed that start a turn of their own (core/failure.py actions):
# 看原因, a read-only turn that looks into why, and 拆小再试 (app/clicks/task_controls.py follow_up).
DIAGNOSE_KIND, SPLIT_KIND = "bridge_job_diagnose", "bridge_job_split"
FOLLOW_UPS = {"diagnose": ("看原因", DIAGNOSE_KIND), "split": ("拆小再试", SPLIT_KIND)}
# 复制诊断 beside 看原因 (app/turns/diag_summary.py): the topic gets a block of the version, ids, last good step, retries and the
# error to copy to whoever helps; no turn starts.
REPORT_KIND, REPORT_LABEL = "bridge_job_report", "复制诊断"
REPORT_NOTE = "复制诊断：在话题中生成脱敏诊断摘要（含版本、任务号、最近进度、重试与错误信息），便于排障。"
FOLLOW_UP_NOTES = {"diagnose": "看原因：开一轮只读排查，看看这一轮为什么停住了，不改文件、不重跑。",
                   "split": "拆小再试：把这件事拆成更小的几步重新做，被拦下的那块先跳过。",
                   "switch_model": "换个模型：打开换配置，换一个模型接着做这件事。",
                   "other_harness": "换个 Harness：打开换配置，预选一个现在能用的别的 Harness，你确认后才换，接着做这件事。"}
# 换个模型 (core/failure.py SWITCH_MODEL): the 换配置 card's own click (bridge_switch_open), so a failure whose retry cannot
# succeed (额度用完, 账号被拦, 安全拒绝) offers the one next step that can right in its row, not only under 执行过程.
SWITCH_MODEL = "switch_model"
SWITCH_LABEL = "换个模型"
# 换个 Harness on a limit's failure (app/turns/auto_retry.py other_harness, #36): the same 换配置 click with ``other``, which
# preselects another Harness usable now (app/launch/harness_switch.py); never switched without the owner's 确认更换.
OTHER_HARNESS = "other_harness"
OTHER_LABEL = "换个 Harness"
# 用备用模型接着做 (app/turns/worker_failover.py): with the 备用池 on, a limit's or a safety refusal's failure goes on at once on
# the backup model its rule names, one click, the row's one primary button.
BACKUP_KIND, BACKUP_LABEL = "bridge_job_backup", "用备用模型接着做"


def backup_note(name):
    """The fold's line of 用备用模型接着做, ``name`` the backup model as cards name it."""
    return (f"用备用模型接着做：按备用池的规则把话题换到 {name}，带上交接摘要直接接着做这一轮，不用再选模型；"
            "想换回来，在网页话题顶部点切回，或在任务卡上换配置。")
DETAILS_ID = "failure_details"


def interrupted_summary(name, label="", due_at=None):
    """An interrupted task's chat-list preview (``name``: its topic, else #job): when it continues by itself
    (``due_at``, an automatic retry's time), else whether ``label`` 检查并继续 applies."""
    if due_at is not None:
        return f"{name} 停住了 · {_dt.datetime.fromtimestamp(due_at).astimezone().strftime('%H:%M')} 自动检查并继续"
    return f"{name} 停住了" + (" · 可以检查并继续" if label == "检查并继续" else "")


def stopped_card(text, *, retry=None, actions=(), panels=(), header=None, summary=None, head=None, lead=None):
    """An interrupted, failed or moved task's card: ``head``, its task card's row (cards/streaming.py task_head), and
    ``lead``, what became of it, over ``text``; ``retry``, a (label, topic_id, job_id), as its button, or ``actions`` in
    its place (a pending automatic retry's line and row, what the buttons do folded under them, ``result_note``); then
    ``panels``. ``header``: its (template, title) title bar, of a card sent before it had a row; ``summary``: its
    chat-list preview, which a topic's row shows while it is the topic's latest message."""
    elements = [part for part in (head, lead) if part] + ([md(text[:10000])] if text.strip() else [])
    if retry:
        label, topic_id, job_id = retry
        elements.append({"tag": "column_set", "element_id": "recovery_actions", "columns": [
            {"tag": "column", "width": "weighted", "elements": [
                {"tag": "button", "text": plain(label), "type": "primary",
                 "value": {"kind": RETRY_KIND, "topic_id": topic_id, "job_id": job_id}}]}]})
    elements.extend(actions)
    look_of = dict(padding=BODY_PADDING, spacing=BODY_SPACING) if head else {}  # As every card that opens with a row.
    return banded(card(elements + list(panels), summary, header=header, **look_of))  # The badge's colour.


def switch_route(record):
    """(harness_id, binding_revision) of ``record``'s topic, which the 换配置 click needs; None without one."""
    if record.get("harness_id") and record.get("topic_id") and record.get("binding_revision"):
        return record["harness_id"], record["binding_revision"]
    return None


def offers_switch(elements) -> bool:
    """Whether ``elements`` hold a 换个模型 button already."""
    return f'"kind": "{SWITCH_OPEN}"' in json.dumps(list(elements), ensure_ascii=False)


MAIN_BUTTONS = 3  # Bordered buttons of the row ``result_actions`` draws; any more are text buttons (docs/ui.md 6).
ACTIONS_ID = "result_actions"  # The row ``result_actions`` draws, and what stands in its place (``follow_up_line``).


def follow_up_line(words):
    """The row of a failed task's buttons (``result_actions``) once a click there started its follow-up (看原因, 拆小再试:
    app/submission.py show_follow_up): ``words``, one grey line in the row's place, as a stopped relay's area becomes one
    (app/butler/relay_stops.py line)."""
    return md(grey(words), element_id=ACTIONS_ID, size="notation")


# The cancel button of a pending retry after a safety refusal (app/turns/policy_retry.py), with stop_kind as 停止自动重试 has it.
POLICY_STOP_LABEL = "不用重试"


def result_actions(topic_id, job_id, label, *, stop_kind="", follow_ups=(), route=None, stop_label="停止自动重试",
                   backup=False):
    """The row after a failed task's answer: ``label`` (检查并继续, 现在重试, 重新投递结果; "" for none), with
    ``stop_kind`` 停止自动重试 (``stop_label``: 不用重试 for a retry on another model), then ``follow_ups`` (FOLLOW_UPS: 看原因, with 复制诊断 after it, 拆小再试; SWITCH_MODEL:
    换个模型 and OTHER_HARNESS: 换个 Harness, both with the topic's ``route``, its (harness_id, binding_revision), and left
    out without one; both GO_ON: the turn goes on once the switch is confirmed). The first MAIN_BUTTONS are bordered, the
    rest (and 复制诊断) text buttons; a click carries the same kind and value whichever look it has. ``backup``: 用备用模型接着做
    first, the row's primary button (it needs the ``route`` too)."""
    value = {"topic_id": topic_id, "job_id": job_id}
    buttons = [(BACKUP_LABEL, {"kind": BACKUP_KIND, **value, "harness_id": route[0], "binding_revision": route[1]})
               ] if backup and route else []
    buttons += [(label, {"kind": RETRY_KIND, **value})] if label else []
    if stop_kind:
        buttons.append((stop_label, {"kind": stop_kind, **value}))
    for name in follow_ups:
        if name in FOLLOW_UPS:
            buttons.append((FOLLOW_UPS[name][0], {"kind": FOLLOW_UPS[name][1], **value}))
            if name == "diagnose":
                buttons.append((REPORT_LABEL, {"kind": REPORT_KIND, **value}))
        elif name in (SWITCH_MODEL, OTHER_HARNESS) and route:
            buttons.append((SWITCH_LABEL if name == SWITCH_MODEL else OTHER_LABEL, {
                "kind": SWITCH_OPEN, **value, "harness_id": route[0], "binding_revision": route[1], GO_ON: True,
                **({"other": True} if name == OTHER_HARNESS else {})}))
    # At most MAIN_BUTTONS bordered buttons (复制诊断 never counts: it is a help for whoever fixes it); the rest are text
    # buttons after them, in the order they came. The row wraps (flow), each column as wide as its label: four equal
    # columns of a topic's side panel (300 px) ran past the card's edge.
    main = [one for one in buttons if one[0] != REPORT_LABEL][:MAIN_BUTTONS]
    shown = [one for one in buttons if one in main] + [one for one in buttons if one not in main]
    columns = [{"tag": "column", "width": "auto",
                "elements": [{**topic_button(text, value=click, tone="primary" if click["kind"] == BACKUP_KIND else ""),
                              **({} if (text, click) in main else {"type": "text"})}]}
               for text, click in shown]
    return {"tag": "column_set", "element_id": ACTIONS_ID, "flex_mode": "flow", "horizontal_spacing": BUTTON_SPACING,
            "columns": columns}


def failure_details(text):
    """技术详情 under a failed task card's one-line reason: the words it said before (core/failure.py card_body)."""
    return markdown_panel(DETAILS_ID, grey("技术详情"), text[:6000], boxed=True, size="notation")


def retry_status(content):
    """A pending automatic retry's line above the row."""
    return md(content, element_id="auto_retry_status")


NOTE_ID = "result_actions_note"


def result_note(content, gist=""):
    """What the buttons above do, under them: ``gist`` as one small grey line that opens on ``content``, each button's
    note, as 怎么回答 under a question's buttons (cards/question_cards.py answer_help; the owner, 2026-11-23: the notes
    were three lines of print under every stopped task's buttons). Without ``gist`` the notes as small print, as before."""
    if not gist:
        return md(content, element_id=NOTE_ID, size="notation")
    return fold(NOTE_ID, md(grey(literal(gist)), size="notation"), [md(content, size="notation")],
                title_padding="0px 0px 0px 0px", icon_position="follow_text", spacing="4px")


MOVED_LINE = "不用处理，接着做的进展在后面。"  # A task an automatic retry moved on (``recovery_view``).
ANSWERED = "↪ 已收到回答"  # The status of a task card whose question was answered (cards.md 状态行).


@dataclass(frozen=True)
class Recovery:
    """Display state of a stopped/moved task card passed into ``recovery_view``."""
    word: str
    headline: str
    line: str = ""
    topic: str = ""
    label: str = ""
    title: str = ""
    continued: bool = False
    moved_to: int | None = None
    how: str = ""
    by: str = ""
    retry: tuple | None = None
    actions: tuple = ()
    detail: str = ""


def recovery_view(record, text, view: Recovery, *, snapshot=None):
    """The recovery card of ``record``'s task from what app/turns/recovery_cards.py read and worded, in its task card's look
    (docs/ui.md 5.2 停住的卡): its row (cards/streaming.py task_head: ``view.topic``'s badge, the turn's ``view.title``
    with its number grey, ``view.word``'s tag, a key of core/look.py STATES), then ``view.headline`` (what became of it
    or why, bold) and ``view.line`` (what can be done next, grey), then ``text``; ``view.retry`` and ``view.actions`` as
    ``stopped_card`` takes them; ``view.detail``, the internal words (the record's status line, an error code or
    exception, core/failure.py failure_view) in 技术详情, folded; ``snapshot``, its trace for the 执行过程 panel, which a
    turn with no step does without (how long it ran goes on the row); then the 换配置 panel of a task with a binding.
    ``view.continued``: its question was answered and the task goes on (the row says ↪ 已收到回答). ``view.how``, how an
    automatic retry moved it to ``view.moved_to``: the row says that, one line that nothing is asked of the owner, and
    only its 执行过程 when it has a step (its next turn has its own card and buttons)."""
    status = look.word(view.word)
    lead = (md("\n".join([f"**{literal(view.headline)}**", *([grey(literal(view.line))] if view.line else [])]))
            if view.headline else None)
    retry, actions, detail = view.retry, view.actions, view.detail
    if view.continued:
        status, lead = ANSWERED, None
    elif view.moved_to is not None:
        status = "↪ " + (view.how or "已重新开始")
        lead = md(grey(MOVED_LINE) + (f"\n{grey(literal(view.by))}" if view.by else ""))
        text, retry, actions, detail = "", None, (), ""
    panels = [failure_details(literal(detail))] if detail else []
    if snapshot:
        model = TraceView(finish_record_trace(ToolTrace.restore(snapshot), record).snapshot()).panel_model(False, timed=True)
        if not model.ended_empty:  # What this turn did stays to look back on, moved on or not.
            panels.append(panel_json(model))
        elif not view.continued and view.moved_to is None:  # "无执行记录 · 用时 5秒" said nothing to open: how long goes on the row.
            status = " · ".join([status, *model.state.split(" · ")[1:]])
    if view.moved_to is None and switch_route(record) and not offers_switch(actions):  # Else 换个模型 in the row opens it.
        panels.append(switch_panel(record["topic_id"], record["job_id"], record["harness_id"],
                                   record.get("binding_revision", 1)))
    name = view.topic or f"#{record['job_id']}"
    if view.moved_to is not None:
        summary = f"{name} {status}"  # As its row says it: "T12 ↪ 限流后自动重试".
    elif view.continued or view.word != "stopped" or record.get("status") != "interrupted":
        summary = f"{name} {look.word(view.word)} · {view.headline}"
    else:
        pending = actions and record.get("auto_retry_state") == "pending"  # Else they are 看原因 and 拆小再试 alone.
        summary = interrupted_summary(name, view.label, record["auto_retry_at"] if pending else None)
    head = task_head(SimpleNamespace(topic_label=view.topic, job_id=record.get("job_id")), view.title or "任务", status)
    return stopped_card(text.lstrip("\n"), retry=retry, actions=actions, panels=panels, summary=summary, head=head,
                        lead=lead)
