"""The 补充 form, what stands in for it once it can send nothing, and the task card's 最新补充 line
(app/steer/steering.py decides which and handles the form)."""
from __future__ import annotations

from covey.cards.elements import card, grey, item, markdown_panel, md, plain
from covey.cards.ui import link_button
from covey.core.text import literal

TALK_KIND, TALK_SEND_KIND = "bridge_project_talk", "bridge_project_talk_send"
TALK_LABEL, SEND_LABEL = "找负责人", "发消息"


def steer_form(job_id, label, raw, *, text="", notice="", arrives=True):
    """The 补充 form of task ``job_id`` (``label`` names it), filled in with ``text``; its submit
    button calls back with ``raw``. ``arrives``: a message sent in the topic goes into the running task by itself
    (COVEY_TOPIC_STEER, the butler's always); else it is queued, and its card's 现在补给 #N sends it."""
    # 1,000 characters is the most a Feishu input takes; a longer one, or one with files, is sent as a message
    # in the topic, which goes into the task as it arrives (or by its queued card's 现在补给 #N).
    field = {"tag": "input", "name": "supplement", "input_type": "multiline_text", "required": True,
             "rows": 6, "auto_resize": True, "max_rows": 15, "width": "fill", "max_length": 1000,
             "placeholder": plain("补充这一轮的要求")}
    if text:
        field["default_value"] = text
    head = f"**补充任务{' ' + label if label else ''}**" + (f"\n{notice}" if notice else "")
    # One grey line (the owner, 2026-11-23: two lines of how it works over the box): what the box cannot take.
    longer = "直接在话题里发" if arrives else f"在话题里发，再点它卡上的“现在补给 #{job_id}”"
    return card([
        md(head),
        md(f"<font color='grey'>最多 1000 字；更长的或带附件的{longer}</font>", size="notation"),
        {"tag": "form", "name": "steer", "elements": [field, {
            "tag": "button", "name": "submit", "form_action_type": "submit", "type": "primary",
            "text": plain("提交补充"),
            # Open only while the task runs (closed when it ends): the topic list's preview says so.
            "behaviors": [{"type": "callback", "value": raw}]}]}], f"{label + ' ' if label else ''}在做 · 补充表单",
        update_multi=True, padding="12px")


def project_talk_form(name, raw, *, running=False, card_url="", text="", notice=""):
    """Direct message form to a project's lead (app/project/project_talk.py): works whether the lead runs a turn
    now (supplements it) or sits idle/paused (starts its next turn directly, no butler hop)."""
    shown = " ".join(str(name or "").split())[:30] or "专项"
    field = {"tag": "input", "name": "message", "input_type": "multiline_text", "required": True,
             "rows": 4, "auto_resize": True, "max_rows": 12, "width": "fill", "max_length": 1000,
             "placeholder": plain(f"对「{shown}」负责人说…")}
    if text:
        field["default_value"] = text
    head = f"**发给「{literal(shown)}」负责人**" + (f"\n{notice}" if notice else "")
    hint = ("负责人正在做这一轮，发出会直接补充进去；更长或带附件的可直接引用专项卡回复" if running
            else "发出会直接交给负责人，结果发在聊天区；更长或带附件的可直接引用专项卡回复")
    note_row = md(grey(hint), size="notation")
    top = [item(md(head), link_button("打开专项卡", card_url)) if card_url else md(head), note_row]
    return card([*top, {"tag": "form", "name": "project_talk", "elements": [field, {
        "tag": "button", "name": "submit", "form_action_type": "submit", "type": "primary",
        "text": plain("发给负责人"), "behaviors": [{"type": "callback", "value": raw}]}]}],
        f"找「{shown}」负责人说话", update_multi=True, padding="12px")


def project_talk_sent(name, text, *, steered=False, card_url="", note_text=""):
    """What ``project_talk_form`` becomes once sent: one concise confirmation line and the sent text folded."""
    shown = " ".join(str(name or "").split())[:30] or "专项"
    if note_text:
        head = f"**{literal(note_text)}**"
    elif steered:
        head = f"**已补充给「{literal(shown)}」负责人**\n{grey('已送进负责人正在做的这一轮，结果会发在这里。')}"
    else:
        head = f"**已发给「{literal(shown)}」负责人**\n{grey('负责人已开始处理，结果会直接发在这里。')}"
    first = item(md(head), link_button("打开专项卡", card_url)) if card_url else md(head)
    elements = [first]
    if text:
        elements.append(markdown_panel("talk_sent", "查看发出的内容", text))
    return card(elements, f"已发给「{shown}」负责人", update_multi=True, padding="12px")


def closed_card(text, summary, *, unsent=None):
    """A 补充 form closed, or a queued card whose message became a supplement: ``text``, and the text that
    was not sent when ``unsent`` is given."""
    elements = [md(text)]
    if unsent is not None:
        elements.append(markdown_panel("steer_receipt", "查看未发出的内容", unsent or "（空）"))
    return card(elements, summary, update_multi=True, padding="12px")


def latest_request(line):
    """The task card's 最新补充 line."""
    return md(line, element_id="latest_request", size="notation")
