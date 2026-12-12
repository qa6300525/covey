"""富文本块 (docs/ui.md 富文本块): the few kinds of block a reply's Markdown may hold beyond CommonMark and GFM, told
apart line by line at its top level, the same way the web page does (web/client/src/cv/richBlocks.ts; both read
tests/fixtures/rich/), so the model writes one text and each place draws it its own way: the cards
(cards/rich_body.py), one card Markdown text (``card_markdown``: the task card, an answer over several cards, a
reply sent as Markdown) and words without the marks (``plain``: a title, the chat list's preview, a draft).

- ``callout``: a quote whose first line is ``> [!NOTE]`` (TIP, IMPORTANT, WARNING, CAUTION; any case), an optional
  title after it; the quote's other lines are its body.
- ``details``: a line ``<details>`` (or ``<details open>``) up to its line ``</details>``, its summary the
  ``<summary>…</summary>`` on the opening line or on the first line in it. Not nested: one inside is its body's words.
- ``metrics``: a fenced block ``metrics``, a line an item: ``标签 | 数值 | 变化`` or ``标签: 数值`` (Collie's forms).
- ``figure``: a fenced block ``figure`` (图解, ``covey figure``): its first line the caption (and the lines without a ``|``
  after it), each other line a state ``标签 | 图片 | 默认``, the picture a local image path or an uploaded image key; up to MAX_STATES states, the one marked
  默认 (else the first) shown first. One with no caption, no state or too many is a code block as it stands.
- ``ui``: a fenced block ``ui`` (智能 UI, ``covey ui``): a JSON tree of components core/ui_spec.py reads; one it cannot
  read is a code block as it stands.
- ``md``: the rest, code blocks, tables and task lists included.

A block opens only at a line's start (not indented: a quote or a fence in a list item is the item's), outside a code
fence; a fence or details left open (a reply still being written, or cut) is Markdown as it stands. Standard library
only."""
from __future__ import annotations

import dataclasses
import re

from covey.core import ui_spec

MD, CALLOUT, DETAILS, METRICS, FIGURE, UI = "md", "callout", "details", "metrics", "figure", "ui"
UI_WORD = "交互界面"
_UI_FENCE = re.compile(r"^ {0,3}(?:`{3,}|~{3,})[ \t]*ui\b", re.IGNORECASE | re.MULTILINE)
TONES = ("note", "tip", "important", "warning", "caution")
# How a callout's kind reads and its mark. The words keep the body's colour: orange says 等你 and 可能卡住 alone and red
# 停住了 alone (docs/ui.md 2.2, tests/test_look.py ColourRulesTest), so the mark tells the kinds apart.
TONE_WORDS = {"note": "说明", "tip": "提示", "important": "重要", "warning": "注意", "caution": "警告"}
TONE_MARKS = {"note": "ℹ️", "tip": "💡", "important": "📌", "warning": "⚠️", "caution": "⛔"}
DETAILS_WORD = "详情"  # A details' title when it has no summary.
TASK_MARKS = {True: "<font color='green'>✓</font>", False: "<font color='grey'>○</font>"}
MAX_STATES = 6  # A figure's states: one button each on a card (cards/rich_body.py), one picture each to upload.
FIGURE_WORD = "图解"
DEFAULT_MARKS = ("默认", "default")
FIGURE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
# A state's picture: an uploaded image key (feishu/outgoing_images.py), the web page's ref (app/web/web_collect.py) or an
# absolute local path to an image.
_PICTURE = re.compile(r"(img_[A-Za-z0-9_-]+|img:[0-9a-f]{8,64}|/\S*(?:" + "|".join(re.escape(x) for x in FIGURE_SUFFIXES)
                      + r"))", re.IGNORECASE)

_FENCE = re.compile(r"( {0,3})(`{3,}|~{3,})(.*)")
_CALLOUT = re.compile(r">[ \t]?\[!(note|tip|important|warning|caution)\][ \t]*(.*)", re.IGNORECASE)
_QUOTE = re.compile(r" {0,3}>[ \t]?(.*)")
_DETAILS_OPEN = re.compile(r"<details(\s+open(?:=\S*)?)?\s*>(.*)", re.IGNORECASE)
_DETAILS_CLOSE = re.compile(r"[ \t]*</details>[ \t]*", re.IGNORECASE)
_SUMMARY = re.compile(r"[ \t]*<summary>(.*?)</summary>(.*)", re.IGNORECASE)
_CLOSES = re.compile(r"(.*?)</details>[ \t]*", re.IGNORECASE)  # The rest of a details' line that closes it there.
_TABLE_RULE = re.compile(r"\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?")
_PIPE = re.compile(r"(?<!\\)\|")
_PAIR = re.compile(r"([^:：]+?)\s*[:：]\s*(.+)")
_TASK = re.compile(r"^([ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+)\[([ xX])\](?=[ \t])")
_BULLET_TASK = re.compile(r"^([ \t]*)[-*+][ \t]+\[([ xX])\][ \t]+")


@dataclasses.dataclass
class Block:
    """One block: its ``kind``, its lines as written (``source``) and what its kind has: a callout's ``tone``, a
    callout's or details' ``title`` and ``body`` (Markdown), a details' ``open``, a metrics block's ``items``
    ((label, value, delta), each as written), a figure's ``caption``, ``states`` ((label, picture), …) and ``pick`` (the
    index of the state shown first)."""
    kind: str
    source: str
    tone: str = ""
    title: str = ""
    body: str = ""
    open: bool = False
    items: tuple = ()
    caption: str = ""
    states: tuple = ()
    pick: int = 0
    spec: dict | None = None  # A ui block's (core/ui_spec.py parse).

    def shape(self) -> dict:
        """What both sides must agree on (tests/fixtures/rich/cases.json): the kind and what it found."""
        found = {"kind": self.kind}
        if self.kind == CALLOUT:
            found.update(tone=self.tone, title=self.title, body=self.body)
        elif self.kind == DETAILS:
            found.update(title=self.title, body=self.body, open=self.open)
        elif self.kind == METRICS:
            found["items"] = [list(item) for item in self.items]
        elif self.kind == FIGURE:
            found.update(caption=self.caption, states=[list(state) for state in self.states], pick=self.pick)
        elif self.kind == UI:
            found.update(title=self.spec["title"], defaults=ui_spec.defaults(self.spec))
        else:
            found["source"] = self.source
        return found

    def picture(self) -> str:
        """The picture of the state shown first."""
        return self.states[self.pick][1]


def _opens_fence(line) -> bool:
    found = _FENCE.fullmatch(line)
    return bool(found) and not (found.group(2)[0] == "`" and "`" in found.group(3))


def _fence_end(lines, i):
    """The index of the line closing the fence opened at ``i``; None when it is not closed."""
    mark = _FENCE.fullmatch(lines[i]).group(2)
    close = re.compile(r" {0,3}" + re.escape(mark[0]) + "{" + str(len(mark)) + r",}[ \t]*")
    return next((j for j in range(i + 1, len(lines)) if close.fullmatch(lines[j])), None)


def _details_end(lines, i):
    """The index of the ``</details>`` line closing the details opened at ``i`` (those opened in it counted), outside
    fences; None when there is none."""
    depth, j = 1, i + 1
    while j < len(lines):
        if _opens_fence(lines[j]):
            end = _fence_end(lines, j)
            if end is None:
                return None
            j = end + 1
            continue
        opened = _DETAILS_OPEN.fullmatch(lines[j])
        if opened and not _CLOSES.fullmatch(opened.group(2)):  # One closed on its own line is not counted.
            depth += 1
        elif _DETAILS_CLOSE.fullmatch(lines[j]):
            depth -= 1
            if not depth:
                return j
        j += 1
    return None


def flatten(text) -> str:
    """``text`` with each details in it as its summary in bold over its body: a details' body holds none."""
    found = blocks(text)
    if not any(block.kind == DETAILS for block in found):
        return text
    return "\n\n".join(f"**{block.title or DETAILS_WORD}**\n\n{block.body}".rstrip() if block.kind == DETAILS
                        else block.source for block in found)


def _cells(line) -> list:
    return [cell.strip().replace("\\|", "|") for cell in _PIPE.split(line.strip().removeprefix("|").removesuffix("|"))]


def metric_items(body) -> tuple:
    """(label, value, delta) of each line of a metrics block that has a label and a value; a table's rule skipped, and
    the header row over it."""
    items, last, piped = [], None, False  # last: the line the last item came from; piped: it had a "|".
    for n, raw in enumerate(str(body).split("\n")):
        line = raw.strip()
        if not line:
            continue
        if _TABLE_RULE.fullmatch(line):
            if items and last == n - 1 and ("|" in line or piped):
                items.pop()
            continue
        if "|" in line:
            cells = _cells(line)
            if len(cells) < 2:
                continue
            label, value, delta = cells[0], cells[1], " · ".join(cell for cell in cells[2:] if cell)
        else:
            pair = _PAIR.fullmatch(line)
            if not pair:
                continue
            label, value, delta = pair.group(1).strip(), pair.group(2).strip(), ""
        if label and value:
            items.append((label, value, delta))
            last, piped = n, "|" in line
    return tuple(items)


def figure_parts(body):
    """(caption, states, pick) of a figure block's ``body``; None when it is no figure (no caption, no state, more than
    MAX_STATES, a line with a ``|`` after the first that is no state, or a state without a label beside another). The
    first line is caption even with a ``|`` in it (``1 | 32 | 128 三档``) unless it is a state; a line that is a picture
    alone is a state without a label: one picture with its caption."""
    caption, states, pick = [], [], 0
    for raw in str(body).split("\n"):
        line = raw.strip()
        if not line:
            continue
        cells = _cells(line) if _PIPE.search(line) else []
        is_state = len(cells) >= 2 and bool(_PICTURE.fullmatch(cells[1]))
        if not cells or (not caption and not states and not is_state):  # The first line is the caption, "|" or not.
            if not cells and _PICTURE.fullmatch(line):
                states.append(("", line))  # A picture alone: a figure of one state.
            else:
                caption.append(line)
            continue
        if not is_state:
            return None
        if len(cells) > 2 and cells[2].lower() in DEFAULT_MARKS:
            pick = len(states)
        states.append((cells[0], cells[1]))
    if not caption or not states or len(states) > MAX_STATES or (len(states) > 1 and not all(s[0] for s in states)):
        return None
    return " ".join(caption), tuple(states), pick


def blocks(text) -> list:
    """``text``'s blocks in order, the Markdown between them as ``md`` blocks (none blank)."""
    lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, run = [], []

    def flush():
        if any(line.strip() for line in run):
            out.append(Block(MD, "\n".join(run).strip("\n")))
        run.clear()

    i = 0
    while i < len(lines):
        line = lines[i]
        if _opens_fence(line):
            end = _fence_end(lines, i)
            if end is None:  # Open to the end: code as it stands.
                run.extend(lines[i:])
                break
            fence = _FENCE.fullmatch(line)
            info = fence.group(3).strip()
            kind = info.split()[0].lower() if info and not fence.group(1) else ""
            items = metric_items("\n".join(lines[i + 1:end])) if kind == METRICS else ()
            figure = figure_parts("\n".join(lines[i + 1:end])) if kind == FIGURE else None
            spec = ui_parts("\n".join(lines[i + 1:end])) if kind == UI else None
            if items:
                flush()
                out.append(Block(METRICS, "\n".join(lines[i:end + 1]), items=items))
            elif figure:
                flush()
                caption, states, pick = figure
                out.append(Block(FIGURE, "\n".join(lines[i:end + 1]), caption=caption, states=states, pick=pick))
            elif spec:
                flush()
                out.append(Block(UI, "\n".join(lines[i:end + 1]), spec=spec))
            else:
                run.extend(lines[i:end + 1])
            i = end + 1
            continue
        callout = _CALLOUT.fullmatch(line)
        if callout:
            j = i + 1
            while j < len(lines) and _QUOTE.fullmatch(lines[j]) and not _CALLOUT.fullmatch(lines[j]):
                j += 1
            body = "\n".join(_QUOTE.fullmatch(row).group(1) for row in lines[i + 1:j]).strip("\n")
            flush()
            out.append(Block(CALLOUT, "\n".join(lines[i:j]), tone=callout.group(1).lower(),
                             title=callout.group(2).strip(), body=body))
            i = j
            continue
        opened = _DETAILS_OPEN.fullmatch(line)
        whole = _CLOSES.fullmatch(opened.group(2)) if opened else None  # <details><summary>…</summary>…</details>
        end = i if whole else _details_end(lines, i) if opened else None
        if end is not None:
            rest, inner, title = (whole.group(1) if whole else opened.group(2)), lines[i + 1:end], ""
            summary = _SUMMARY.fullmatch(rest)
            if summary:
                title, rest = summary.group(1), summary.group(2)
            elif not rest.strip():
                k = next((k for k, row in enumerate(inner) if row.strip()), None)
                summary = _SUMMARY.fullmatch(inner[k]) if k is not None else None
                if summary:
                    title, inner = summary.group(1), [summary.group(2), *inner[k + 1:]]
            body = flatten("\n".join([rest, *inner] if rest.strip() else inner).strip("\n"))
            flush()
            out.append(Block(DETAILS, "\n".join(lines[i:end + 1]), title=title.strip(), body=body,
                             open=bool(opened.group(1))))
            i = end + 1
            continue
        run.append(line)
        i += 1
    flush()
    return out


def rich(text) -> bool:
    """Whether ``text`` holds any block beyond Markdown (a quick look first: most replies hold none)."""
    body = str(text or "")
    lowered = body.lower()
    if ("[!" not in body and "<details" not in lowered and "metrics" not in lowered and "figure" not in lowered
            and not _UI_FENCE.search(body)):
        return False
    return any(block.kind != MD for block in blocks(body))


def outside_code(text, change) -> str:
    """``text`` with ``change`` applied to each line outside code fences."""
    lines, out, i = str(text).split("\n"), [], 0
    while i < len(lines):
        if _opens_fence(lines[i]):
            end = _fence_end(lines, i)
            stop = len(lines) if end is None else end + 1
            out.extend(lines[i:stop])
            i = stop
            continue
        out.append(change(lines[i]))
        i += 1
    return "\n".join(out)


def task_marks(text, marks=None) -> str:
    """``text`` with GFM task list items' ``[ ]`` and ``[x]`` as a mark outside code (a card's Markdown shows the
    brackets as they are): a green ✓ and a grey ○ without the item's bullet (a card drew "• ✓"), a nested one indented
    by full-width spaces (``TASK_MARKS``); or ``marks`` {done: mark} after the bullet (words for a person)."""
    if "[" not in str(text):
        return str(text)
    if marks:
        return outside_code(text, lambda line: _TASK.sub(lambda m: m.group(1) + marks[m.group(2) in "xX"], line))

    def card(line):
        bare = _BULLET_TASK.sub(lambda m: "　" * (len(m.group(1).expandtabs(2)) // 2) + TASK_MARKS[m.group(2) in "xX"] + " ",
                                line)
        return bare if bare != line else _TASK.sub(lambda m: m.group(1) + TASK_MARKS[m.group(2) in "xX"], line)
    return outside_code(text, card)


def callout_head(block) -> str:
    """A callout's first line on a card: its mark and kind in bold, then its title."""
    return f"**{TONE_MARKS[block.tone]} {TONE_WORDS[block.tone]}**" + (f"  {title}" if (title := shown_title(block)) else "")


def shown_title(block) -> str:
    """A callout's title as shown after its kind: none when it only says the kind again ("> [!WARNING] 注意")."""
    return "" if block.title.strip("*：: ").lower() in (TONE_WORDS[block.tone], block.tone) else block.title


def metric_line(item) -> str:
    label, value, delta = item
    return f"{label}：**{value}**" + (f"  <font color='grey'>{delta}</font>" if delta else "")


def figures(text) -> list:
    """The figures of ``text``: at its top level and in its details (cards/rich_body.py draws both). Each ``source`` is
    as ``text`` holds it, so a figure is changed in place by replacing it."""
    text = str(text or "")
    if "figure" not in text.lower():
        return []
    found = []
    for block in blocks(text):
        if block.kind == FIGURE:
            found.append(block)
        elif block.kind == DETAILS:
            found.extend(inner for inner in blocks(block.body) if inner.kind == FIGURE)
    return found


def figure_captions(text) -> str:
    """``text`` with each figure as its caption: where no picture can go (a 云文档, a reply sent as a file, a summary)."""
    text = str(text or "")
    for block in figures(text):
        text = text.replace(block.source, block.caption, 1)
    return text


def ui_parts(body):
    """The spec of a ui block's ``body`` (core/ui_spec.py parse), None when it is none."""
    try:
        return ui_spec.parse(body)
    except ui_spec.SpecError:
        return None


def ui_markdown(block, values=None) -> str:
    """A ui block in one card Markdown text (no inputs there): its title bold, its summary, each metric at ``values``
    (its inputs' defaults by default) a line."""
    spec = block.spec
    lines = [f"**{spec['title']}**", *([spec["summary"]] if spec["summary"] else []), *ui_spec.metric_lines(spec, values)]
    return "\n".join(lines)


def has_ui(text) -> bool:
    """Whether ``text`` holds a valid ui block (top level or in a details block)."""
    body = str(text or "")
    if not _UI_FENCE.search(body):
        return False
    return any(block.kind == UI or (block.kind == DETAILS and has_ui(block.body)) for block in blocks(body))


def ui_summaries(text) -> str:
    """``text`` with each ui block as its Markdown summary (``ui_markdown``): where raw JSON cannot be cut or sent."""
    text = str(text or "")
    if not _UI_FENCE.search(text):
        return text
    found = []
    for block in blocks(text):
        if block.kind == UI:
            found.append(block)
        elif block.kind == DETAILS:
            found.extend(inner for inner in blocks(block.body) if inner.kind == UI)
    for block in found:
        text = text.replace(block.source, ui_markdown(block), 1)
    return text


def figure_markdown(block) -> str:
    """A figure in one card Markdown text (no buttons there): the picture of its first state when it is an uploaded key
    (a local path on a card is a broken picture), its caption grey under it."""
    picture = block.picture()
    caption = f"<font color='grey'>{block.caption}</font>"
    return f"![{FIGURE_WORD}]({picture})\n{caption}" if picture.startswith("img_") else caption


def card_markdown(text) -> str:
    """``text`` as one card Markdown text: a callout a quote under its kind, a details' summary bold over its body,
    metrics a line an item, task marks as ✓ and ○; ``text`` unchanged when it holds none of them."""
    text = str(text or "")
    if not rich(text):
        return task_marks(loose_tags(text))
    parts, last = [], ""
    for block in blocks(text):
        if block.kind == CALLOUT and last == CALLOUT:
            parts.append("　")  # Two quotes in a row are drawn as one: a line apart.
        last = block.kind
        if block.kind == CALLOUT:
            inner = card_markdown(block.body)
            # A bare ">" glues the lines around it in a card (cards/review.py question_preview): a full-width space.
            parts.append("\n".join([f"> {callout_head(block)}", *(f"> {row}" if row.strip() else "> 　"
                                                                  for row in inner.split("\n") if inner)]))
        elif block.kind == DETAILS:
            parts.append(f"**{block.title or DETAILS_WORD}**\n{card_markdown(block.body)}".rstrip())
        elif block.kind == METRICS:
            parts.append("\n".join(metric_line(item) for item in block.items))
        elif block.kind == FIGURE:
            parts.append(figure_markdown(block))
        elif block.kind == UI:
            parts.append(ui_markdown(block))
        else:
            parts.append(task_marks(loose_tags(block.source)))
    return "\n\n".join(parts)


def loose_tags(text) -> str:
    """``text`` with a details left open (a reply still being written) in words outside code: its ``<details>`` line
    dropped, its summary bold, a lone ``</details>`` dropped; a card's Markdown shows the tags as they are."""
    if "<details" not in text.lower() and "</details" not in text.lower():
        return text

    def words(line):
        opened = _DETAILS_OPEN.fullmatch(line)
        if opened:
            summary = _SUMMARY.fullmatch(opened.group(2))
            rest = summary.group(2) if summary else opened.group(2)
            return " ".join(x for x in (f"**{summary.group(1).strip()}**" if summary else "", rest.strip()) if x)
        summary = _SUMMARY.fullmatch(line)
        if summary:
            return f"**{summary.group(1).strip()}**" + (f" {summary.group(2).strip()}" if summary.group(2).strip() else "")
        return "" if _DETAILS_CLOSE.fullmatch(line) else line
    return outside_code(text, words)


def plain(text) -> str:
    """``text`` with its blocks as Markdown words: no ``[!NOTE]``, ``<details>``, ``<summary>``, metrics or figure fence, task
    marks as ☑ and ☐; cards/review.py plain_markdown strips the remaining marks from it for a title or a preview."""
    text = str(text or "")
    if not rich(text):
        return task_marks(loose_tags(text), {True: "☑", False: "☐"})
    parts = []
    for block in blocks(text):
        if block.kind == CALLOUT:
            parts.append(f"{TONE_WORDS[block.tone]}：" + "\n".join(x for x in (shown_title(block), plain(block.body)) if x))
        elif block.kind == DETAILS:
            parts.append("\n".join(x for x in (block.title, plain(block.body)) if x))
        elif block.kind == METRICS:
            parts.append("\n".join(f"{label}：{value}" + (f"（{delta}）" if delta else "")
                                   for label, value, delta in block.items))
        elif block.kind == FIGURE:
            parts.append(f"{block.caption}（{FIGURE_WORD}）")
        elif block.kind == UI:
            parts.append(f"{block.spec['title']}（{UI_WORD}）" + (f"\n{block.spec['summary']}" if block.spec["summary"] else ""))
        else:
            parts.append(task_marks(loose_tags(block.source), {True: "☑", False: "☐"}))
    return "\n\n".join(parts)
