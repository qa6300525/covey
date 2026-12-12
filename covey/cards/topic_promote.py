"""转成专项提醒's card (docs/projects.md 转成专项提醒, app/project/topic_promote.py): an ordinary topic that grew big or into several
lines is offered, once, in its own thread, to become a project. Drawn the way 整理专项's proposal card is (cards/project_proposal.py:
its icon, its topic lines and the line of what a project does), whole from its view, so a click redraws it the same way (rule 9).
The buttons' kinds are in app/card_actions.py ACTIONS, handled before topic routing (app/unified.py PANELS)."""
from __future__ import annotations

from covey.cards.elements import button_row, callback, md, note, panel_header, plain, styled_panel
from covey.cards.project_proposal import AFTER, ICON, NAME_FIELD, topic_lines
from covey.core.text import literal as literal_text

PROMOTE_KIND = "bridge_topic_promote"  # 转成专项: the topic becomes a project (its member), named as the card's field says
SKIP_KIND = "bridge_topic_promote_skip"  # 不管了: the topic is not offered again
KINDS = (PROMOTE_KIND, SKIP_KIND)
LABELS = {PROMOTE_KIND: "把话题转成专项", SKIP_KIND: "不转成专项"}

LEAD = "这个话题越做越大，像是要拆成几条线推进的事："
OPEN, DONE, SKIPPED, FAILED = "open", "done", "skipped", "failed"
OUTCOME = {DONE: "已转成专项", SKIPPED: "不管了", FAILED: "没转成"}
SUBTITLE = "话题提醒"


def _value(kind, view):
    return {"kind": kind, "topic": view.get("topic", "")}


def promote_card(view):
    """转成专项？ ``view``: topic (its id), row ({label, title, link, essence, now, days, turns}: cards/project_proposal.py
    topic_lines), why (what made it, one line), name (the project's name to start from: the topic's title), state (OPEN, or
    what came of it) and note (the line once decided). Open, it ends with the name to change and 转成专项 / 不管了."""
    rows = [view["row"]] if isinstance(view.get("row"), dict) else []
    elements = [md(LEAD), *topic_lines({"rows": rows})[1:]]
    if view.get("why"):
        elements.append(note("为什么提：" + literal_text(view["why"])))
    elements.append(note(AFTER))
    state = view.get("state") or OPEN
    if state == OPEN:
        name = {"tag": "input", "name": NAME_FIELD, "required": True, "width": "fill", "max_length": 30,
                "default_value": view.get("name") or "", "placeholder": plain("专项名：对象 + 要达成的事，12 个字以内")}
        submit = {"tag": "button", "name": "promote_build", "form_action_type": "submit", "type": "primary",
                  "text": plain("转成专项"), "behaviors": callback(_value(PROMOTE_KIND, view))}
        later = {"tag": "button", "name": "promote_later", "type": "default", "text": plain("不管了"),
                 "behaviors": callback(_value(SKIP_KIND, view))}
        elements += [md("**专项名**：可以直接改"),
                     {"tag": "form", "name": "promote_name", "elements": [name, button_row([submit, later])]}]
    else:
        elements.append(md(f"<font color='grey'>{literal_text(view.get('note') or OUTCOME.get(state, ''))}</font>"))
        if state == DONE and view.get("project_id"):
            from covey.cards import ui
            from covey.cards.steer_form import TALK_KIND, TALK_LABEL
            actions = [ui.row_button(TALK_LABEL, tone="primary",
                                     value={"kind": TALK_KIND, "project_id": str(view["project_id"])})]
            if view.get("project_url"):
                actions.append(ui.link_button("打开专项卡", str(view["project_url"])))
            elements.append(button_row(actions))
    title = "转成专项？" if state == OPEN else f"转成专项 · {OUTCOME.get(state, '已处理')}"
    return styled_panel(panel_header(ICON, title, subtitle=SUBTITLE), elements, f"{title} · {view.get('name') or ''}")
