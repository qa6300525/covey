"""忙时快问's card (docs/architecture.md 忙时快问, app/steer/quick_ask.py): the read-only look's answer in the topic's thread,
under the owner's question, saying it is a read-only look that did not interrupt the running task and that his words did
not go to it, with 交给它补充 to hand them on after all. Drawn whole from its view, so a click redraws it the same way
(rule 9). Its button's kind is in app/card_actions.py ACTIONS, handled before topic routing (app/unified.py PANELS)."""
from __future__ import annotations

from covey.cards.elements import button_row, callback_button, md, note, panel_header, styled_panel
from covey.core.text import cut, literal as literal_text

HAND_KIND = "bridge_quick_ask_hand"  # 交给它补充: the owner's question goes to the topic after all, as his message would have
KINDS = (HAND_KIND,)
LABELS = {HAND_KIND: "把快查的问题交给话题补充"}
ICON = "search_outlined"
TITLE = "只读快查"
ANSWER_CHARS = 3000
ANSWERED, FAILED, HANDED = "answered", "failed", "handed"


def subtitle(view) -> str:
    job = view.get("job")
    return f"没有打断在跑的 #{job}" if job else "没有打断在跑的任务"


def quick_card(view):
    """The answer: ``view`` has id (the look's), job (the running task's number), state (ANSWERED, FAILED or HANDED), text (the
    answer, or why there is none), handed (where the owner's words went: after 交给它补充, or at once for a look that did not
    answer; then no button)."""
    state = view.get("state") or ANSWERED
    job = view.get("job")
    running = f"在跑的 #{job}" if job else "在跑的任务"
    elements = [md(literal_text(cut(str(view.get("text") or ""), ANSWER_CHARS)) if state != FAILED
                   else f"没查到：{literal_text(str(view.get('text') or '这次只读快查没有答上来'))}")]
    if state == HANDED or view.get("handed"):
        elements.append(note(literal_text(str(view.get("handed") or f"已把你这句话交给{running}"))))
    else:
        elements.append(note(f"这是只读快查：没有打断{running}，你这句话也没有交给它。要它照这句接着做，点「交给它补充」。"))
        elements.append(button_row([callback_button("交给它补充", {"kind": HAND_KIND, "quick": view.get("id", "")},
                                                    style="default")]))
    return styled_panel(panel_header(ICON, TITLE, subtitle=subtitle(view)), elements, f"{TITLE} · {cut(str(view.get('text') or ''), 40)}")
