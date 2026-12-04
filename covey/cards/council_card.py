"""讨论聊天室实况卡（app/council_cards.py）：在话题串内以单张原位更新卡片投影主持人五步讨论聊天室进度、议题焦点与各方发言气泡。

Pure functions only: no record is read and nothing is sent here.
"""
from __future__ import annotations

from typing import Any

from covey.cards.elements import button_row, callback, card, md, note, panel_header, plain
from covey.core import look
from covey.core.text import cut, literal

DECIDE_KIND = "bridge_council_decide"
STOP_KIND = "bridge_council_stop"
COUNCIL_KINDS = frozenset({DECIDE_KIND, STOP_KIND})

DECIDE_LABEL = "请主模型决断"
STOP_LABEL = "停止讨论"
ICON = "chat_outlined"

BUBBLE_CHARS = 220
SHOWN_BUBBLES = 6

STAGE_WORDS = {
    "framing": "① 主持人拆解议题",
    "opening": "② 各自盲态立论",
    "debate": "③ 短气泡交锋",
    "tiebreaker": "③ 分歧仲裁",
    "interject_reply": "③ 回应你的插话",
    "awaiting_owner": "④ 等你插话或拍板决断",
    "synthesizing": "⑤ 主模型收敛决断中",
    "done": "已决断完成",
    "stopped": "已停止",
    "failed": "未能完成",
    "briefing": "背景收集",
    "round_1": "第 1 轮评审",
    "round_2": "第 2 轮互评",
}

STATUS_TAG_KEYS = {
    "running": "running",
    "awaiting_owner": "waiting",
    "synthesizing": "running",
    "done": "done",
    "stopped": "cancelled",
    "failed": "stopped",
}


def _state_tag(status: str) -> tuple[str, str]:
    key = STATUS_TAG_KEYS.get(status, "running")
    st = look.STATES[key]
    return st.word, st.color


def _bubble_elements(msg: dict[str, Any]) -> list[dict[str, Any]]:
    role = str(msg.get("role") or "guest")
    who = str(msg.get("speaker_label") or msg.get("speaker_key") or "模型")
    status = str(msg.get("status") or "done")
    reply_to = str(msg.get("reply_to") or "").strip()
    target_note = f" · ↪ 回应 {literal(cut(reply_to, 24))}" if reply_to else ""
    if role == "moderator":
        badge = f"**主持人（{literal(cut(who, 24))}）**"
    elif role == "owner":
        badge = "**你（插话）**"
    else:
        badge = f"**{literal(cut(who, 28))}**"

    if status == "running":
        return [note(f"{badge}{target_note} · 思考梳理中…")]
    if status in ("failed", "skipped"):
        err = str(msg.get("error") or "未返回")
        return [note(f"{badge} · {literal(cut(err, 60))}")]
    body = " ".join(str(msg.get("body") or "").split())
    if not body:
        return []
    return [md(f"{badge}{target_note}：{literal(cut(body, BUBBLE_CHARS))}")]


def council_card(view: dict[str, Any], *, web_url: str = "") -> dict[str, Any]:
    """Build the single in-thread live Feishu card from ``core.model_council.web_view``."""
    view = view or {}
    status = str(view.get("status") or "running")
    stage = str(view.get("stage") or "framing")
    state_word, tone = _state_tag(status)
    stage_word = STAGE_WORDS.get(stage, stage)

    agenda = view.get("agenda") if isinstance(view.get("agenda"), dict) else None
    raw_title = str((agenda or {}).get("title") or view.get("prompt") or "多模型讨论").strip()
    title = cut(" ".join(raw_title.split()), 24) or "多模型讨论"

    participants = [str(p.get("label") or p.get("key") or "") for p in (view.get("participants") or ()) if isinstance(p, dict)]
    mod_label = str((view.get("moderator") or {}).get("label") or "主模型")

    elements: list[dict[str, Any]] = [
        note(
            f"当前环节：{literal(stage_word)}　｜　主持：{literal(cut(mod_label, 20))}"
            + (f"　｜　受邀：{literal('、'.join(cut(x, 18) for x in participants))}" if participants else "")
        )
    ]

    if agenda:
        pts = [str(p).strip() for p in (agenda.get("focus_points") or ()) if str(p).strip()]
        if pts:
            focus_lines = "；".join(f"{idx}. {literal(cut(pt, 48))}" for idx, pt in enumerate(pts[:4], 1))
            elements.append(md(f"**议题焦点**：{focus_lines}"))

    messages = [m for m in (view.get("messages") or ()) if isinstance(m, dict)]
    if messages:
        done_or_live = [m for m in messages if m.get("role") != "moderator" or m.get("stage") != "framing"]
        if not done_or_live:
            done_or_live = messages
        hidden = max(0, len(done_or_live) - SHOWN_BUBBLES)
        if hidden > 0:
            elements.append(note(f"已折叠较早 {hidden} 条讨论气泡（完整记录可在网页工作台查看）"))
        for msg in done_or_live[-SHOWN_BUBBLES:]:
            elements.extend(_bubble_elements(msg))
    elif status == "running":
        elements.append(note("主持人正在梳理背景与讨论焦点…"))

    if view.get("error"):
        elements.append(note("提示：" + literal(cut(str(view["error"]), 120))))

    if status == "awaiting_owner":
        hint = "直接在本话题串回复即可插话追问（支持点名模型），或点下方按钮交由主模型收敛决断。"
        if web_url:
            hint += f" [在网页看完整讨论室 ↗]({web_url})"
        elements.append(md(hint, size="notation"))
    elif web_url:
        elements.append(md(f"[在网页看完整讨论室 ↗]({web_url})", size="notation"))

    cid = str(view.get("id") or "")
    tid = str(view.get("topic_key") or "")
    buttons: list[dict[str, Any]] = []
    if status == "awaiting_owner":
        buttons.append({
            "tag": "button",
            "type": "primary",
            "size": "medium",
            "text": plain(DECIDE_LABEL),
            "behaviors": callback({"kind": DECIDE_KIND, "topic_id": tid, "council_id": cid}),
        })
    if status in ("running", "awaiting_owner"):
        buttons.append({
            "tag": "button",
            "type": "danger",
            "size": "medium",
            "text": plain(STOP_LABEL),
            "behaviors": callback({"kind": STOP_KIND, "topic_id": tid, "council_id": cid}),
        })
    if buttons:
        elements.append(button_row(buttons))

    header_color = "orange" if status == "awaiting_owner" else ("blue" if status in ("running", "synthesizing") else "grey")
    head = panel_header(ICON, f"讨论聊天室 · {title}", "", [(state_word, tone)], color=header_color)
    return card(
        elements,
        f"讨论聊天室 · {title} · {state_word}",
        default_width=True,
        update_multi=True,
        padding="6px 14px 12px 14px",
        spacing="6px",
        header=head,
    )
