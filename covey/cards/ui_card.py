"""A ui block (智能 UI, core/ui_spec.py) as card elements at its inputs' values: no container around it (a card nests
five deep at most), each of its top-level elements numbered ``<block>_<version>_<n>`` (``block_ids``) so a click
(app/clicks/ui_input.py) finds the run and puts the block drawn at the new values in its place. Inputs are what a card has:
a row of buttons for a few choices (the chosen one the block's primary button, as a figure's states), a fold of tappable
options for more (a slider's steps, a long select: no select element, iOS hides its 取消); a switch is one button.
Everything shown is worked out here (ui_spec evaluate), the web page works out the same live (web/client/src/cv/UiBlock.tsx).
"""
from __future__ import annotations

import hashlib
import json
import re

from covey.cards.elements import button_look, button_row, callback_button, element_count, fold, grey, md, plain
from covey.cards.launch_config import tap
from covey.core import ui_spec
from covey.core.ui_spec import evaluate, fill, show, truthy

UI_KIND = "bridge_ui"  # An input's choice: app/clicks/ui_input.py draws the block at it.
UI_MARK = "_u"
BUTTONS_AT_MOST = 6  # Choices drawn as a row of buttons; more open in a fold.
TONE_COLORS = {"info": "blue", "success": "green"}  # Orange and red say 等你 and 停住了 alone (docs/ui.md 2.2).
CHOSEN = {True: button_look("primary")["type"], False: "text"}
BAR_CELLS = 10


def spec_key(spec) -> str:
    """What a click names its block's spec by: the first hex digits of its JSON's sha256."""
    return hashlib.sha256(json.dumps(spec, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def block_id(element_id, n) -> str:
    """The ID of a reply's n-th ui block: the reply's element ID, cut, then _u<n>."""
    tail = f"{UI_MARK}{n}"
    return (element_id or "rich")[: 10 - len(tail)] + tail  # Its elements' IDs then fit CardKit's 20 characters.


def run_pattern(block) -> re.Pattern:
    return re.compile(re.escape(block) + r"_\d+_\d+$")


_ELEMENT_ID = re.compile(r"_u\d+_\d+_\d+$")


def is_element(element_id) -> bool:
    """Whether ``element_id`` is a top-level element drawn by ``elements`` (app/butler/relay_send.py linked skips them)."""
    return bool(_ELEMENT_ID.search(str(element_id or "")))


def slider_steps(node) -> list:
    """A slider's choices: min to max by its step, at most ui_spec.MAX_STEPS of them (evenly picked, both ends and
    its default kept)."""
    low, high, step = node["min"], node["max"], node["step"]
    count = int(round((high - low) / step)) + 1
    values = [low + k * step for k in range(count)] if count <= ui_spec.MAX_STEPS else \
        [low + round(k * (count - 1) / (ui_spec.MAX_STEPS - 1)) * step for k in range(ui_spec.MAX_STEPS)]
    values = [round(v, 10) for v in values]
    values = [int(v) if float(v).is_integer() else v for v in values]
    if node["default"] not in values:
        values = sorted({*values, node["default"]})
    return values


def choices(node) -> list:
    """(label, value) of an input's choices."""
    if node["type"] in ("segmented", "select"):
        return [(o["label"], o["value"]) for o in node["options"]]
    if node["type"] == "slider":
        return [(show(v), v) for v in slider_steps(node)]
    return [("开", True), ("关", False)]


class _Draw:
    def __init__(self, spec, values, block, version) -> None:
        self.spec, self.block, self.version = spec, block, version % 1000
        self.names = ui_spec.names_of(spec, values)
        self.inputs = 0  # The inputs drawn so far: a fold's ID numbers its input.
        self.key = spec_key(spec)

    def value(self, node, key="expr", plain_key="value"):
        return evaluate(node[key], self.names) if key in node else node.get(plain_key)

    def text(self, raw) -> str:
        return fill(raw, self.names)

    def input(self, node) -> list:
        current = self.names[node["id"]]
        self.inputs += 1
        label = self.text(node.get("label", ""))
        options = choices(node)

        def value(choice):
            return {"kind": UI_KIND, "ui": self.block, "spec": self.key, "input": node["id"], "value": choice}

        if len(options) <= BUTTONS_AT_MOST:
            buttons = [callback_button(text, value(choice), style=CHOSEN[ui_spec.same_value(choice, current)],
                                       size="small") for text, choice in options]
            return [*([md(grey(label), size="notation")] if label else []), button_row(buttons)]
        shown = next((text for text, choice in options if ui_spec.same_value(choice, current)), show(current))
        rows = [tap(value(choice), [md(f"✓ **<font color='blue'>{text}</font>**" if ui_spec.same_value(choice, current) else "　 " + text)],
                    "6px 4px 6px 4px") for text, choice in options]
        title = md(f"{grey(label)}　**{shown}**" if label else f"**{shown}**")
        return [fold(f"{self.block}f{self.version}i{self.inputs}", title, rows, padding="0px 0px 4px 0px", spacing="0px")]

    def metric(self, label, value, suffix="", tone="") -> dict:
        color = TONE_COLORS.get(tone)
        shown = f"<font color='{color}'>{value}</font>" if color else value
        return {"tag": "column", "width": "weighted", "weight": 1, "background_style": "grey-50",
                "padding": "6px 10px 6px 10px", "vertical_spacing": "0px",
                "elements": [md(grey(label), size="notation"), md(f"**{shown}**{grey(suffix) if suffix else ''}", size="heading")]}

    def node(self, node, depth=0) -> list:
        """Draw ``node``; ``depth`` counts enclosing card containers so a deep tree stays within Feishu's 5-level limit."""
        if "visible_if" in node and not truthy(evaluate(node["visible_if"], self.names)):
            return []
        kind = node["type"]
        if kind in ui_spec.INPUTS:
            return self.input(node)
        if kind == "stack":
            return [element for child in node["children"] for element in self.node(child, depth)]
        if kind in ("grid", "card"):
            columns = node.get("columns", 1)
            if depth >= 2:  # Two layout containers already: flatten so inputs/metrics inside stay <= 4 layers.
                inner = [md(f"**{self.text(node['title'])}**")] if kind == "card" and node.get("title") else []
                return inner + [e for child in node["children"] for e in self.node(child, depth)]
            children = [self.node(child, depth + 1) for child in node["children"]]
            if kind == "card":
                inner = [md(f"**{self.text(node['title'])}**")] if node.get("title") else []
                return [{"tag": "column_set", "flex_mode": "none", "columns": [
                    {"tag": "column", "width": "weighted", "weight": 1, "background_style": "grey-50",
                     "padding": "8px 12px 8px 12px", "vertical_spacing": "4px",
                     "elements": wrap(inner + [e for part in children for e in part]) or [md(" ")]}]}]
            rows = []
            for start in range(0, len(children), columns):
                cells = [{"tag": "column", "width": "weighted", "weight": 1, "vertical_spacing": "4px",
                          "elements": wrap(part) or [md(" ")]} if not (len(part) == 1 and part[0].get("tag") == "column") else part[0]
                         for part in children[start:start + columns]]
                rows.append({"tag": "column_set", "flex_mode": "stretch", "horizontal_spacing": "6px", "columns": cells})
            return rows
        if kind == "metric":
            tone = evaluate(node["tone_expr"], self.names) if "tone_expr" in node else node.get("tone", "")
            value = f"{self.text(node.get('prefix', ''))}{show(self.value(node))}"
            column = self.metric(self.text(node.get("label", "")), value, self.text(node.get("suffix", "")), str(tone or ""))
            return [column]  # A grid's cell as it is; alone, a row of one (``wrap``).
        if kind == "heading":
            return [md(f"**{self.text(node.get('text', ''))}**")]
        if kind in ("text", "markdown"):
            return [md(self.text(node.get("text", "")))]
        if kind == "callout":
            body = self.text(node.get("text", ""))
            if depth >= 3:
                return [md(f"> {body}")]
            return [{"tag": "column_set", "flex_mode": "none", "columns": [
                {"tag": "column", "width": "weighted", "weight": 1, "background_style": "grey-50",
                 "padding": "8px 12px 8px 12px", "elements": [md(body)]}]}]
        if kind == "key_value":
            return [md("\n".join(f"{grey(self.text(item.get('label', '')))}　{show(self.value(item))}"
                                 for item in node.get("items") or ()))]
        if kind == "progress":
            raw = self.value(node)
            top = node.get("max", 1) or 1
            ratio = max(0.0, min(1.0, raw / top)) if isinstance(raw, (int, float)) and not isinstance(raw, bool) else None
            cells = "▓" * round((ratio or 0) * BAR_CELLS) + "░" * (BAR_CELLS - round((ratio or 0) * BAR_CELLS))
            label = self.text(node.get("label", ""))
            return [md(f"{grey(label) + '　' if label else ''}{cells} {show(round(ratio * 100)) + '%' if ratio is not None else ui_spec.MISSING}")]
        if kind == "table":
            head = [self.text(c if not isinstance(c, dict) else c.get("label", "")).replace("\n", " ").replace("|", "\\|")
                    for c in node["columns"]]
            lines = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
            for row in node["rows"]:
                cells = [self.text(cell).replace("\n", " ").replace("|", "\\|") for cell in row[:len(head)]]
                cells += [""] * max(0, len(head) - len(cells))
                lines.append("| " + " | ".join(cells) + " |")
            return [md("\n".join(lines))]
        if kind == "chart":
            return [self.chart(node)]
        if kind == "button":
            return [{"tag": "button", "text": plain(self.text(node.get("label", "打开"))), **button_look(),
                     "behaviors": [{"type": "open_url", "default_url": node["url"]}]}]
        return []

    def chart(self, node) -> dict:
        labels = [self.text(label) for label in node["labels"]]
        series = []
        for one in node["series"]:
            values = [evaluate(v, self.names) if isinstance(v, str) else v for v in one["values"]]
            series.append((self.text(one.get("name", "")), [v if isinstance(v, (int, float)) and not isinstance(v, bool) else None
                                                             for v in values]))
        if node["kind"] == "pie":
            rows = [{"x": label, "y": v} for label, v in zip(labels, series[0][1]) if v is not None]
            if not rows:
                return md(grey("（无有效图表数据）"))
            spec = {"type": "pie", "data": {"values": rows},
                    "categoryField": "x", "valueField": "y", "outerRadius": 0.8, "legends": {"visible": True, "orient": "bottom"}}
        else:
            rows = [{"x": label, "y": v, "s": name} for name, values in series for label, v in zip(labels, values) if v is not None]
            if not rows:
                return md(grey("（无有效图表数据）"))
            spec = {"type": node["kind"], "data": {"values": rows}, "xField": ["x", "s"] if node["kind"] == "bar" else "x",
                    "yField": "y", "seriesField": "s", "legends": {"visible": len(series) > 1, "orient": "bottom"}}
        if node.get("title"):
            spec["title"] = {"visible": True, "text": self.text(node["title"])}
        return {"tag": "chart", "aspect_ratio": "16:9", "chart_spec": spec}


def wrap(elements) -> list:
    """Each metric drawn alone (a column) as a row of one: a column only goes in a column set."""
    return [{"tag": "column_set", "flex_mode": "stretch", "columns": [element]} if element.get("tag") == "column" else element
            for element in elements]


def elements(spec, values, block, version=0) -> list:
    """The ui ``spec`` at ``values`` (its inputs' defaults where none) as card elements: its title, its summary grey,
    its root; each top-level element IDed ``<block>_<version>_<n>``. A click redraws with the next ``version``: the client
    keeps a fold open across a redraw of the same ID, so a choice made in one closes it."""
    draw = _Draw(spec, values, block, version)
    drawn = [md(f"**{spec['title']}**"), *([md(grey(spec["summary"]), size="notation")] if spec["summary"] else []),
             *wrap(draw.node(spec["root"]))]
    return [{**element, "element_id": f"{block}_{version % 1000}_{n}"} for n, element in enumerate(drawn)]


def has_ui(card) -> bool:
    """Whether ``card`` holds a ui block's inputs (a click changes it)."""
    return f'"{UI_KIND}"' in json.dumps(card, ensure_ascii=False)


def replaced(card, block, drawn) -> dict | None:
    """``card`` with the run of the ui ``block``'s top-level elements put to ``drawn``; None when it holds none."""
    pattern = run_pattern(block)

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "elements" and isinstance(value, list):
                    at = [n for n, element in enumerate(value) if isinstance(element, dict)
                          and pattern.fullmatch(str(element.get("element_id") or ""))]
                    if at:
                        node[key] = value[:at[0]] + drawn + value[at[-1] + 1:]
                        return True
                if walk(value):
                    return True
        elif isinstance(node, list):
            return any(walk(value) for value in node)
        return False
    card = json.loads(json.dumps(card))
    return card if walk(card) else None


def count(spec) -> int:
    """The card nodes of ``spec`` drawn at its defaults."""
    return element_count(elements(spec, {}, "u"))
