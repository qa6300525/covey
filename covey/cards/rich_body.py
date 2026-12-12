"""A reply's 富文本块 as card elements (core/rich_md.py, docs/ui.md 富文本块): its Markdown runs as markdown elements
(task marks as ✓ and ○), a callout a grey block with its kind's mark and word over its body, a details a closed fold
under its summary, metrics a row of tiles (stacked on a narrow screen), a figure its picture with a button for each
state under it (app/clicks/figure_flip.py changes the picture on a click) and its caption. The first element carries
the reply's element ID. A reply whose elements would take more than NODE_SHARE of a card's nodes is one markdown element
(``rich_md.card_markdown``), as on the cards that hold one text (the task card, the pages of a long answer)."""
from __future__ import annotations

from covey.cards.elements import button_look, button_row, callback_button, collapsible, element_count, grey, md, plain
from covey.core import card_limits, rich_md
from covey.core.rich_md import CALLOUT, DETAILS, FIGURE, METRICS, UI

NODE_SHARE = card_limits.RICH_NODE_SHARE  # Of a card's 195 (core/card_limits.py TARGET_NODES): the rest is the card's row, 产物 and buttons.
TILES_ROW = 4  # Metrics abreast at most; five or six go three a row.
BLOCK_LOOK = {"background_style": "grey-50", "padding": "8px 12px 8px 12px", "vertical_spacing": "4px"}
# The folds of a reply's details: <reply's element ID, cut>_d<n>, within CardKit's 20 characters; app/butler/relay_send.py
# links the T numbers in them as in the reply.
FOLD_MARK = "_d"
FIGURE_MARK = "_g"  # A figure's picture: <reply's element ID, cut>_g<n>, the one its buttons change.
FIGURE_KIND = "bridge_figure"  # A figure's state button: app/clicks/figure_flip.py shows that state's picture.
LABEL_CHARS = 8  # Of a state's label on its button (core/figure.py MAX_LABEL); a longer one is cut, an ellipsis after it.
# A state button's type, chosen or not: the chosen one the block's one primary button, the others borderless (docs/ui.md
# 6: a row has at most three bordered buttons, a figure up to six states).
STATE_TYPES = {True: button_look("primary")["type"], False: "text"}


def fold_id(element_id, n, mark=FOLD_MARK) -> str:
    suffix = f"{mark}{n}"
    return (element_id or "rich")[: 20 - len(suffix)] + suffix


def state_button(label, value, chosen) -> dict:
    """A figure's state button (STATE_TYPES), its label cut past LABEL_CHARS."""
    shown = label if len(label) <= LABEL_CHARS else label[:LABEL_CHARS - 1] + "…"
    return callback_button(shown, value, style=STATE_TYPES[chosen], size="small")


def figure(block, picture_id) -> list:
    """A figure as its picture (an uploaded key; feishu/outgoing_images.py figure_images uploads its states first), a
    button for each state when it has more than one, and its caption grey under them. A state whose picture is not
    uploaded is left out; none uploaded, its caption alone."""
    states = [(label, picture) for label, picture in block.states if picture.startswith("img_")]
    caption = md(grey(block.caption), size="notation")
    if not states:
        return [caption]
    chosen = block.states[block.pick]
    pick = states.index(chosen) if chosen in states else 0
    image = {"tag": "img", "element_id": picture_id, "img_key": states[pick][1], "alt": plain(block.caption),
             "scale_type": "fit_horizontal", "transparent": True, "preview": True}
    if len(states) == 1:
        return [image, caption]
    buttons = [state_button(label, {"kind": FIGURE_KIND, "fig": picture_id, "key": key, "i": n}, n == pick)
               for n, (label, key) in enumerate(states)]
    return [image, button_row(buttons), caption]


def figure_buttons(node, found=None) -> list:
    """The state buttons of the figures under ``node`` (a card, an element, a list of them)."""
    found = [] if found is None else found
    if isinstance(node, dict):
        if node.get("tag") == "button" and any(isinstance(b, dict) and (b.get("value") or {}).get("kind") == FIGURE_KIND
                                               for b in node.get("behaviors") or ()):
            found.append(node)
        for value in node.values():
            figure_buttons(value, found)
    elif isinstance(node, list):
        for value in node:
            figure_buttons(value, found)
    return found


def has_figure(card) -> bool:
    """Whether ``card`` holds a figure's state buttons (its picture changes on a click)."""
    return bool(figure_buttons(card))


def has_inputs(card) -> bool:
    """Whether a click changes ``card``: a figure's state buttons or a ui block's inputs (cards/ui_card.py)."""
    from covey.cards.ui_card import has_ui

    return has_figure(card) or has_ui(card)


def callout(block, polish=str) -> dict:
    """A callout on a grey block (never a red or orange one: docs/ui.md 2.2): its mark and kind in bold with its title,
    its body under it."""
    lines = [md(rich_md.callout_head(block))]
    if block.body.strip():  # ``polish``: its small headings bold, as a reply's (a quote's lines missed reply_body).
        lines.append(md(polish(rich_md.card_markdown(block.body))))
    column = {"tag": "column", "width": "weighted", "weight": 1, **BLOCK_LOOK, "elements": lines}
    return {"tag": "column_set", "flex_mode": "none", "horizontal_spacing": "0px", "columns": [column]}


def metrics(block) -> list:
    """Metrics as rows of tiles: the label small and grey, the value large and bold, the change under it in grey (a
    rise is not always good: docs/ui.md 1 颜色只说状态). ``stretch`` stacks them on a narrow screen (``bisect`` broke
    words in a topic's side panel)."""
    items = list(block.items)
    per = TILES_ROW if len(items) <= TILES_ROW or len(items) > 6 else 3
    rows = []
    for start in range(0, len(items), per):
        columns = []
        for label, value, delta in items[start:start + per]:
            lines = [md(grey(label), size="notation"), md(f"**{value}**", size="heading")]
            if delta:
                lines.append(md(grey(delta), size="notation"))
            columns.append({"tag": "column", "width": "weighted", "weight": 1, "background_style": "grey-50",
                            "padding": "6px 10px 6px 10px", "vertical_spacing": "0px", "elements": lines})
        rows.append({"tag": "column_set", "flex_mode": "stretch", "horizontal_spacing": "6px", "columns": columns})
    return rows


def elements(text, element_id="", polish=str, inputs=True) -> list:
    """``text``'s elements (see the module); [] for an empty text. ``inputs`` False: a ui block in its words (a fold's,
    whose click could not find it again: cards/ui_card.py)."""
    from covey.cards import ui_card

    out, folds, figures, uis = [], 0, 0, 0
    for block in rich_md.blocks(text):
        if block.kind == CALLOUT:
            out.append(callout(block, polish))
        elif block.kind == DETAILS:
            # Its own ID under the fold's: two folds' figures never share one (cards/rich_body.py figure).
            inner = elements(block.body, fold_id(element_id, folds), polish=polish, inputs=False) or [md(" ")]
            out.append(collapsible(fold_id(element_id, folds), rich_md.plain(block.title) or rich_md.DETAILS_WORD,
                                   inner, expanded=block.open, quiet=True, padding="6px 10px 6px 10px", spacing="6px"))
            folds += 1
        elif block.kind == METRICS:
            out.extend(metrics(block))
        elif block.kind == FIGURE:
            out.extend(figure(block, fold_id(element_id, figures, FIGURE_MARK)))
            figures += 1
        elif block.kind == UI and inputs:
            out.extend(ui_card.elements(block.spec, {}, ui_card.block_id(element_id, uis)))
            uis += 1
        elif block.kind == UI:
            out.append(md(rich_md.ui_markdown(block)))
        else:
            out.append(md(rich_md.task_marks(block.source)))
    return out


def reply_elements(text, element_id="", label="", polish=str) -> list:
    """The elements of a reply's ``text`` (as a card shows it: cards/review.py reply_body), ``label`` grey before it,
    the first element carrying ``element_id``: one markdown element when ``text`` holds no block or its blocks would
    take too many of the card's nodes."""
    from covey.cards.ui import labelled

    if rich_md.rich(text):
        drawn = elements(text, element_id, polish)
        if label:
            drawn.insert(0, md(grey(label)))
        if drawn and element_count(drawn) <= NODE_SHARE:
            if element_id and "element_id" not in drawn[0]:
                first = dict(drawn[0])
                drawn[0] = {"tag": first.pop("tag"), "element_id": element_id, **first}
            return drawn
    return [md(labelled(rich_md.card_markdown(text), label, text), element_id=element_id or None)]
