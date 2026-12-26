"""The receipt card of a supplement sent into a running task.

A receipt shows one delivery record (``core/deliveries.py``): on the queued
job's own card or on a browse card.
"""
from __future__ import annotations

import time

from covey.cards.elements import button_row, card, fold, grey, md, topic_button
from covey.core.deliveries import (CHECK, INTERRUPT, REQUEUE, WITHDRAW, offers, on_arrival, shown_text,
                                   unread as unread_now)
from covey.cards.ui import font
from covey.core import look
from covey.core.attachments import without_original
from covey.core.butler import worded
from covey.core.text import literal

CHECK_KIND = "bridge_steer_status"
REQUEUE_KIND = "bridge_steer_requeue"
WITHDRAW_KIND = "bridge_steer_withdraw"
INTERRUPT_KIND = "bridge_steer_interrupt"
# The receipt's buttons in their order, each shown while the record offers it (core/deliveries.py offers).
# docs/ui.md 第 6 节: verbs, no more than five characters where they can (检查送达状态 and 重新排队执行 in older releases).
BUTTONS = ((INTERRUPT, "打断它，马上读", INTERRUPT_KIND, "primary"), (WITHDRAW, "撤回", WITHDRAW_KIND, ""),
           (CHECK, "查送达状态", CHECK_KIND, ""), (REQUEUE, "重新排队", REQUEUE_KIND, "primary"))
STAGE = {
    "submitting": "已保存，正在送达",
    "held": "已保存，任务准备好后自动送入",
    "withdrawn": "已撤回，没有发出",
    # The model takes a supplement in when the step it is on ends: a command or a sub-task can take long
    # (it can be read 45 minutes after 后端已接收; Claude Code reads queued input only then).
    "sent": "后端已接收 · 当前一步结束后读到",
    "read": "模型已读取",
    "refused": "没有发出",
    "uncertain": "送达未确认",
}
# What a supplement that did not get through asks of the owner (``receipt_card``), the label docs/ui.md 4 要你做条 has:
# never a task's state word (停住了 is a task that did not succeed, docs/glossary.md 状态词), the task may well be fine.
TODO_LABEL = "要你做"


def _clock(value):
    return time.strftime("%H:%M:%S", time.localtime(value)) if isinstance(value, (int, float)) else ""


def waited(seconds) -> str:
    """How long a supplement has waited unread: "20 秒", "3 分 20 秒", "1 小时 5 分"."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds} 秒"
    if seconds < 3600:
        return f"{seconds // 60} 分" + (f" {seconds % 60} 秒" if seconds % 60 else "")
    return f"{seconds // 3600} 小时" + (f" {seconds % 3600 // 60} 分" if seconds % 3600 // 60 else "")


def unread_line(record, now=None) -> str:
    """A supplement in a task that reports reads, not read yet: 已送达、还没读到、已等 N 秒, and what a stop did."""
    line = "已送达 · 还没读到"
    if isinstance(record.get("sent_at"), (int, float)):
        line += " · 已等 " + waited((time.time() if now is None else now) - record["sent_at"])
    if record.get("interrupt"):
        line += " · " + str(record["interrupt"])
    return line


def stage_line(record):
    status = record.get("status", "submitting")
    if status == "sent" and record.get("target_ended") and not record.get("merged"):
        return "任务已结束，模型没有读到"
    if unread_now(record):
        return unread_line(record)
    line = STAGE.get(status, status)
    if status in {"refused", "uncertain"} and record.get("error"):
        line += "：" + str(record["error"])
    return line


def history_lines(record):
    """What happened to it, in the order it happened."""
    steps = [(record.get("saved_at"), "已保存"), (record.get("held_at"), "等任务准备好"),
             (record.get("sent_at"), "并入本轮请求" if record.get("merged") else "后端已接收"),
             (record.get("interrupt_at"), "打断正在跑的命令" if record.get("interrupted") else "试过打断"),
             (record.get("read_at"), "模型已读取"),
             (record.get("withdrawn_at") if record.get("status") == "withdrawn" else None, "已撤回"),
             (record.get("ended_at") if record.get("status") == "sent" else None, "任务结束，模型未读取")]
    rows = [f"{label} {_clock(at)}" for at, label in sorted((s for s in steps if isinstance(s[0], (int, float))),
                                                             key=lambda s: s[0])]
    why = str(record.get("error") or "")
    if record.get("status") == "refused":
        rows.append("没有发出" + ("：" + why if why else ""))  # No "没有发出：" left hanging without a reason.
    elif record.get("status") == "uncertain":
        rows.append("送达未确认" + ("：" + why if why else ""))
    return " → ".join(rows)


def requeuing(record) -> bool:
    """A topic's message that went in as it arrived (core/deliveries.py on_arrival) and that its task certainly never
    took, on its way to a round of its own by itself (app/steering.py requeue_lost): not queued yet."""
    lost = record.get("status") == "refused" or (record.get("status") == "sent" and record.get("target_ended")
                                                 and not record.get("merged"))
    return (on_arrival(record) and bool(lost) and not record.get("requeued_job_id")
            and (record.get("requeue_state") == "submitting"
                 or bool(record.get("requeue_next")) and REQUEUE in offers(record)))


def _lost_head(record, job_id, unread) -> str:
    """The receipt's line for a supplement queued again as a round of its own: what became of it in the task it was for."""
    status = record.get("status")
    if unread:
        return "**上一轮结束前没有读到这条补充**"
    if status == "refused":
        return "**上一轮没有收到这条补充**"
    if status == "withdrawn":
        return "**已撤回**，这条补充没有发出"
    if status == "uncertain":
        return "**补充送达未确认**"
    return "**补充**"  # No other status is queued again (core/deliveries.py offers): nothing it did not say.


def receipt_card(record, *, source=""):
    """The compact receipt: one line, details on demand, a check button while unconfirmed. A supplement that did not
    get through (the task ended before the model read it, refused, unconfirmed) says on its line what became of it and,
    on one of its own, what to do (要你做 in the waiting colour); the band that led it (要你处理 · 补充 #N, what became of
    it, why) said the line again (the owner, 2026-11-23). One on its way is a line that does not stand out (告诉你一声). A topic's message that went in as it arrived (core/deliveries.py
    on_arrival) says it went into #N, not a round of its own; one its task never took becomes such a round by itself
    (``requeuing``). One queued again (``requeued_job_id``: by itself, or by a click on 重新排队 of any supplement) has
    nothing left to do: its receipt is a line saying it went to #M, no band and no 重新排队 (until 2026-11-22, T651, one
    queued by a click kept the band and its 在话题里再发一次 above 已重新排队为任务 #M)."""
    job_id = record.get("job_id")
    status = record.get("status", "submitting")
    unread = status == "sent" and record.get("target_ended") and not record.get("merged")
    arrived = on_arrival(record)
    again = record.get("requeued_job_id")
    handled = bool(again) or (arrived and (unread or status == "refused") and requeuing(record))
    if handled:
        head = _lost_head(record, job_id, unread) + ("，已排成新一轮" if again else "，正在排成新一轮")
        summary = "补充已排成新一轮" if again else "补充正在排成新一轮"
    elif unread:
        head = "**这一轮已结束，模型没有读到这条补充**"
        summary = "补充未被读取"
    elif status in {"sent", "read"}:
        head = "**已补充到这一轮**" + ("，不另开一轮" if arrived else "，不再单独排队" if source else "")
        summary = "已补充到这一轮"
    elif status == "refused":
        head = f"**没有补充进去**：{record.get('error') or '任务当前不能接收补充'}"
        summary = "补充没有送进去"
    elif status == "held":
        head = f"**已保存，尚未送达**：{record.get('error') or '任务刚开始'}，准备好后自动送入"
        summary = "补充已保存，尚未送达"
    elif status == "withdrawn":
        head = "**已撤回**，这条补充没有发出"
        summary = "补充已撤回"
    else:
        head = "**补充送达未确认**" + (f"：{record['error']}" if record.get("error") else "")
        summary = "补充送达未确认"
    stage = " · " + STAGE[status] if status in {"sent", "read"} and not unread else ""
    if unread_now(record):
        stage = " · " + unread_line(record)
    if record.get("merged"):
        stage = " · 任务开始前收到，已并入本轮请求"
    details = []
    if record.get("requeued_job_id"):
        details.append(f"已重新排队为任务 #{record['requeued_job_id']}。")
    elif handled:
        details.append("确定没有送到模型，自动排成新一轮，只排一次。")
    elif record.get("requeue_state") in {"submitting", "uncertain"}:
        details.append("重新排队已提交，结果未确认；不会重复排队，需要时直接在本话题再发送一次。")
    if source:
        details.append(source)
    details.append("状态：" + history_lines(record))
    if unread and handled:
        details.append(f"后端接收了这条补充，但 #{job_id} 在模型读到它之前就结束了，这句话单独排成新一轮。")
    elif unread:
        details.append("后端接收了这条补充，但任务在模型读到它之前就结束了（停止、完成或中断）。需要时"
                       + ("点“重新排队”，或" if record.get("requeue") else "") + "直接在本话题再发送一次。")
    elif unread_now(record):
        details.append("模型在手上这一步（一条命令、一个子任务）结束后才读到补充，长命令在跑时要等它结束。"
                       + ("点“打断它，马上读”会停掉它正在等的那条命令（不停这一轮），模型马上读到；推送、部署这类命令不打断。"
                          if INTERRUPT in offers(record) else "")
                       + ("急的补充（带“马上”“立刻”“停”“过期”这类词）送达 20 秒还没读到，会自动打断。"
                          if record.get("stops") else ""))
        if record.get("interrupted"):
            details.append("停掉的命令：`" + str(record["interrupted"]).replace("`", "'") + "`")
    elif status in {"sent"} and not record.get("merged"):
        details.append("“后端已接收”表示任务进程已把补充交给模型后端。模型在手上这一步（一条命令、一个子任务）结束后才读到它，"
                       "长命令或子任务在跑时要等它们结束。Claude 读到后这里变成“模型已读取”；其他后端不提供读取回执，状态停在这里。")
    if status == "uncertain":
        details.append("不会自动重发。点“查送达状态”重新核对" + ("。" if handled else "；确认没有发出后可重新排队。"))
    if status == "held":
        details.append("任务开始接收补充后自动送入，只送一次；送入前可以撤回。任务在那之前结束时显示“没有发出”。")
    # The butler is no topic: its receipts say so (the owner's own words below stay as written).
    details = [worded(line, record) for line in details]
    details.append("补充内容：\n" + "\n".join("> " + line for line in without_original(shown_text(record)).splitlines()[:40]))
    todo = None
    if (unread or status in {"refused", "uncertain"}) and not handled:
        again_too = "重新排队，或" if REQUEUE in offers(record) else ""  # Only where the button is.
        if record.get("requeue_state") in {"submitting", "uncertain"}:
            # 重新排队 was clicked and its result is not known: a second message might run it twice.
            head += "；重新排队结果未确认，不会重复排队"
            todo = "看话题里有没有新任务，没有再发一次"
        elif unread or status == "refused":
            todo = again_too + "在话题里再发一次"
        else:
            todo = "先查送达状态，不会自动重发"
    line = {"tag": "markdown", "element_id": "steer_receipt_line", "content": head + stage}
    asks = [md(f"{font('**' + TODO_LABEL + '**', look.STATES['waiting'].color)}　{literal(worded(todo, record))}")] if todo else []
    # 查看详情 as one grey line that opens, as 怎么回答 under a question (the owner, 2026-11-23: a framed box taller than
    # the receipt's own line on every supplement he sends).
    more = fold("steer_receipt", md(grey("查看详情"), size="notation"), [md("\n\n".join(details), size="notation")],
                title_padding="0px 0px 0px 0px", icon_position="follow_text", spacing="4px")
    elements = [line, *asks, more]
    offered = offers(record) - ({REQUEUE} if handled else set())  # Queued by itself: no click to queue it.
    buttons = [(label, kind, tone) for offer, label, kind, tone in BUTTONS if offer in offered]
    if buttons:
        elements.append(button_row([
            topic_button(label, tone=tone, value={"kind": kind, "topic_id": record.get("topic_id"),
                                                  "token": record.get("token"), "job_id": record.get("job_id")})
            for label, kind, tone in buttons]))
    return card(elements, summary, update_multi=True)
