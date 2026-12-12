"""Feishu cards for slash-command direct access to project leads (app/project/project_slash.py):

- ``picker_card``: minimal ``/p`` picker card (top recent active quick buttons + inline dropdown & text box
  to send directly to any active/paused/folded project without opening an extra thread).
- ``disambig_card``: lightweight disambiguation card when ``/p <keyword> <body>`` matches multiple projects,
  preserving the owner's message (and any quote/attachment) for 1-click delivery.
- ``not_found_card``: miss card preserving the owner's message with quick recent buttons and a full dropdown.
- ``folded_picker_card`` / ``opened_pick_card``: compact in-place fold and handoff receipts.

Follows Feishu schema 2.0 constraints (<= 200 elements, <= 30 KB, responsive ``ui.stacked`` rows, single
primary focal action, no hardcoded hex colors)."""
from __future__ import annotations

from covey.cards import ui
from covey.cards.elements import card, grey, item, md, note, panel_header, plain, styled_panel
from covey.cards.steer_form import SEND_LABEL, TALK_KIND, TALK_LABEL
from covey.core.text import cut, literal

PICKER_SEND_KIND = "bridge_project_picker_send"
PICK_SEND_KIND = "bridge_project_pick_send"
KINDS = frozenset({PICKER_SEND_KIND, PICK_SEND_KIND})

MAX_QUICK = 5
MAX_DISAMBIG = 6
MAX_OPTIONS = 50
NAME_CHARS = 28
PREVIEW_CHARS = 120


def _media_suffix(has_quote: bool, has_media: bool) -> str:
    if has_quote and has_media:
        return "（已保留引用与附件）"
    if has_quote:
        return "（已保留引用）"
    if has_media:
        return "（已保留附件）"
    return ""


def _shown_state(row: dict) -> str:
    state = str(row.get("state") or "").strip()
    return "" if state in ("", "在做") else state


def _row_line(row: dict) -> dict:
    name = cut(row.get("name"), NAME_CHARS) or "专项"
    state = _shown_state(row)
    label = f"**{literal(name)}**" + (f"  {grey(literal(state))}" if state else "")
    return md(label)


def _select_options(rows: list[dict]) -> list[dict]:
    options = []
    for row in rows[:MAX_OPTIONS]:
        pid = str(row.get("id") or "")
        if not pid:
            continue
        name = cut(row.get("name"), NAME_CHARS) or "专项"
        state = _shown_state(row)
        text = f"{name} · {state}" if state else name
        options.append({"text": plain(text), "value": pid})
    return options


def picker_card(rows: list[dict], *, selected_id: str = "", text: str = "", notice: str = "") -> dict:
    """Minimal ``/p`` card: recent active quick buttons + inline select-and-send form for all usable projects."""
    head = panel_header("chat_outlined", "找专项负责人", "选一个专项发消息，或发 /p 关键词 正文直达")
    if not rows:
        body = [
            md("**当前没有可用的专项**"),
            note("直接发要做的事让管家安排，或在网页工作台查看全部工作。"),
        ]
        return styled_panel(head, body, "找专项负责人 · 暂无可用专项", forward=False)

    elements: list[dict] = []
    if notice:
        elements.append(md(notice))
    elements.append(note("最近有活动（点右侧拉起对话卡）"))
    for row in rows[:MAX_QUICK]:
        pid = str(row.get("id") or "")
        if not pid:
            continue
        btn = ui.row_button(SEND_LABEL, tone="default", value={"kind": TALK_KIND, "project_id": pid})
        elements.append(ui.stacked(_row_line(row), [btn]))

    options = _select_options(rows)
    valid_ids = {opt["value"] for opt in options}
    chosen = selected_id if selected_id in valid_ids else (options[0]["value"] if options else "")
    select = {
        "tag": "select_static",
        "name": "project_id",
        "width": "fill",
        "placeholder": plain("选择专项"),
        "options": options,
        **({"initial_option": chosen} if chosen else {}),
    }
    box = {
        "tag": "input",
        "name": "message",
        "input_type": "multiline_text",
        "required": True,
        "rows": 2,
        "auto_resize": True,
        "max_rows": 8,
        "width": "fill",
        "max_length": 1000,
        "placeholder": plain("选上面专项后直接写要对负责人说的话…"),
        **({"default_value": text} if text else {}),
    }
    submit = {
        "tag": "button",
        "name": "submit",
        "form_action_type": "submit",
        "type": "primary",
        "text": plain("发给负责人"),
        "behaviors": [{"type": "callback", "value": {"kind": PICKER_SEND_KIND}}],
    }
    elements.append({"tag": "hr"})
    elements.append(note(f"原地发消息（共 {len(options)} 个可用专项）"))
    elements.append({"tag": "form", "name": "project_picker", "elements": [select, box, submit]})
    return styled_panel(head, elements, f"找专项负责人 · {len(options)} 个可用专项", forward=False)


def folded_picker_card() -> dict:
    """One-line folded state when ``/p`` is sent again while the picker card is still newest."""
    return styled_panel(panel_header("chat_outlined", "找专项负责人"),
                        [note("已收起 · 再发 /p 重新打开")], "找专项负责人 · 已收起", forward=False)


def disambig_card(
    query: str,
    candidates: list[dict],
    preview: str = "",
    *,
    has_media: bool = False,
    has_quote: bool = False,
    has_body: bool = True,
    notice: str = "",
) -> dict:
    """Lightweight disambiguation card when ``/p <keyword>`` matches multiple projects."""
    shown_q = cut(query, 24) or "关键词"
    suffix = _media_suffix(has_quote, has_media) if has_body else ""
    hint = (f"点一个专项，内容会直接发给对应负责人{suffix}" if has_body
            else "点一个专项，打开对应负责人的对话卡")
    elements: list[dict] = [
        md(f"**「{literal(shown_q)}」匹配到 {len(candidates)} 个专项**" + (f"\n{notice}" if notice else "")),
        note(hint),
    ]
    if preview:
        elements.append(note("待发内容：" + cut(preview, PREVIEW_CHARS)))
    btn_label = "发给它" if has_body else TALK_LABEL
    for idx, row in enumerate(candidates[:MAX_DISAMBIG]):
        pid = str(row.get("id") or "")
        if not pid:
            continue
        tone = "primary" if idx == 0 else "default"
        btn = ui.row_button(btn_label, tone=tone, value={"kind": PICK_SEND_KIND, "project_id": pid})
        elements.append(ui.stacked(_row_line(row), [btn]))
    if len(candidates) > MAX_DISAMBIG:
        elements.append(note(f"仅显示最活跃的前 {MAX_DISAMBIG} 个；可换更具体的关键词重发 /p"))
    return card(elements, f"确认发给哪个专项（{cut(shown_q, 16)}）", default_width=True, update_multi=True,
                padding="12px", spacing="6px", forward=False)


def not_found_card(
    query: str,
    rows: list[dict],
    preview: str = "",
    *,
    has_media: bool = False,
    has_quote: bool = False,
    has_body: bool = True,
    notice: str = "",
) -> dict:
    """Miss card preserving the owner's message and offering quick pick buttons + full dropdown."""
    shown_q = cut(query, 24)
    title = f"**没找到「{literal(shown_q)}」对应的专项**" if shown_q else "**选一个专项发消息**"
    elements: list[dict] = [md(title + (f"\n{notice}" if notice else ""))]
    if not rows:
        elements.append(note("当前没有可用或近期收尾的专项。直接发给管家安排，或在网页工作台查看全部。"))
        if preview:
            elements.append(note("保留内容：" + cut(preview, PREVIEW_CHARS)))
        return card(elements, "未找到对应专项", default_width=True, update_multi=True, padding="12px",
                    spacing="6px", forward=False)

    suffix = _media_suffix(has_quote, has_media) if has_body else ""
    hint = (f"内容已保留，点下面专项直接发出{suffix}" if has_body
            else "点下面专项，打开对应负责人的对话卡")
    elements.append(note(hint))
    if preview:
        elements.append(note("待发内容：" + cut(preview, PREVIEW_CHARS)))

    btn_label = "发给它" if has_body else TALK_LABEL
    show_dropdown = len(rows) > MAX_QUICK
    for idx, row in enumerate(rows[:MAX_QUICK]):
        pid = str(row.get("id") or "")
        if not pid:
            continue
        tone = "primary" if (idx == 0 and not show_dropdown) else "default"
        btn = ui.row_button(btn_label, tone=tone, value={"kind": PICK_SEND_KIND, "project_id": pid})
        elements.append(ui.stacked(_row_line(row), [btn]))

    if show_dropdown:
        options = _select_options(rows)
        select = {
            "tag": "select_static",
            "name": "project_id",
            "width": "fill",
            "placeholder": plain("从全部专项里选一个"),
            "options": options,
            **({"initial_option": options[0]["value"]} if options else {}),
        }
        submit = {
            "tag": "button",
            "name": "submit",
            "form_action_type": "submit",
            "type": "primary",
            "text": plain("发给负责人" if has_body else "打开对话卡"),
            "behaviors": [{"type": "callback", "value": {"kind": PICK_SEND_KIND, "mode": "select"}}],
        }
        elements.append({"tag": "hr"})
        elements.append({"tag": "form", "name": "project_pick_other", "elements": [select, submit]})

    summary = f"未找到专项「{cut(shown_q, 16)}」" if shown_q else "选一个专项发消息"
    return card(elements, summary, default_width=True, update_multi=True, padding="12px", spacing="6px",
                forward=False)


def opened_pick_card(name: str, card_url: str = "") -> dict:
    """In-place receipt when a bodyless disambiguation/miss click opened the project's direct talk form."""
    shown = cut(name, 30) or "专项"
    head = f"**已打开「{literal(shown)}」负责人对话卡**\n{grey('在下方新弹出的对话卡里写内容即可。')}"
    first = item(md(head), ui.link_button("打开专项卡", card_url)) if card_url else md(head)
    return card([first], f"已打开「{shown}」负责人对话卡", default_width=True, update_multi=True,
                padding="12px", forward=False)


def forward_settled_card(summary: str, detail: str = "", card_url: str = "") -> dict:
    """In-place settled receipt replacing a legacy forward routing card once handled."""
    head = f"**{literal(summary)}**" + (f"\n{grey(literal(detail))}" if detail else "")
    first = item(md(head), ui.link_button("打开专项卡", card_url)) if card_url else md(head)
    return card([first], summary, default_width=True, update_multi=True, padding="12px", forward=False)
