"""The 本周用量 card (app/weekly_usage.py), the bot menu's 用量 panel, in the 夜航 look (docs/ui.md 5.2): the window
in its title bar; the conclusion band with the week's tokens (the cache hits counted in), the tasks, topics and the
cache's share of the input, and how the tasks ended as a segment bar in the words of the state table (core/look.py:
做完, 停住了, 已停止 …); tiles for the input, cache hits, output and (when model pricing applies) estimated USD cost;
the tokens of each day as bars; each model's share & estimated cost when distinct models were recorded; each Harness's
share of the tokens as a ring and its tasks, tokens and cache hits in a table; the small print, then 更新于 last. Under
the band one line of 本周找你 (``reached_line``: how often the week reached the owner, questions and stops, counted only).
Read only, no buttons; ``usage_text`` is the same figures in Markdown, sent when the card cannot be."""
from __future__ import annotations

import time

from covey.cards import ui
from covey.cards.elements import folded_panel, md, menu_item, note, panel_header, section, styled_panel, tiles
from covey.core import look
from covey.core.text import short_count

TITLE = "本周用量"
EMPTY = "这 7 天没有任务。"
# How the tasks ended, in the order the band's bar and the text list them: core/look.py STATES keys. A status the table
# does not know (``idle``) is left out of the bar.
ENDED = ("done", "running", "waiting", "queued", "stopped", "cancelled")
LABEL_COLOR = "#8F959E"  # The bars' figures: Feishu's grey, readable on a light and a dark card.
BAR_COLOR = "#5E6AD2"  # The trend's bars: the band's indigo (core/look.py BAND rgb), the same in light and dark mode.
RING_FLOOR = 2  # Percent of the tokens a Harness needs for a slice of its own; the rest is one 其他.
MAX_MODEL_ROWS = 8


def share(part, whole):
    """``part`` of ``whole`` as a whole percent, "<1%" for a sliver, "—" when there is no whole."""
    if not whole:
        return "—"
    value = part * 100 / whole
    return "<1%" if 0 < value < 1 else f"{value:.0f}%"


def usd_text(cost_usd, unpriced=0, *, approx=True):
    """USD figure for tiles, model rows and plain text (``≈$1,240+``, ``$12.50``, ``<$0.01``)."""
    val = float(cost_usd or 0.0)
    prefix = "≈$" if approx else "$"
    suffix = "+" if unpriced else ""
    if val <= 0:
        return "未设单价" if unpriced else "$0"
    if val < 0.01:
        return f"<$0.01{suffix}"
    if val >= 100:
        return f"{prefix}{round(val):,}{suffix}"
    return f"{prefix}{val:.2f}{suffix}"


def _has_named_models(summary) -> bool:
    models = summary.get("models") or ()
    return any(not str(m.get("key") or "").endswith(":default") for m in models) or float(summary.get("cost_usd") or 0) > 0


def _at(seconds):
    return time.strftime("%m-%d %H:%M", time.localtime(seconds))


def stamp(seconds, now=None):
    """``更新于``'s time: 23:10 today, 11-17 23:10 another day (docs/ui.md 7)."""
    now = time.time() if now is None else now
    today = time.strftime("%Y%m%d", time.localtime(now)) == time.strftime("%Y%m%d", time.localtime(seconds))
    return time.strftime("%H:%M" if today else "%m-%d %H:%M", time.localtime(seconds))


def ended_counts(summary):
    """{state key: how many} of how the tasks ended, in ENDED's order, the ones there are."""
    found = summary.get("ended") or {}
    return {key: found[key] for key in ENDED if found.get(key)}


def ended_line(summary):
    """How the tasks ended in words: ``做完 198 · 停住了 1 · 在做 1``."""
    return " · ".join(f"{look.word(key)} {n:,}" for key, n in ended_counts(summary).items())


def reached_line(reached) -> str:
    """本周找你 N 次：问题 a 次、停住 b 次 (app/weekly_usage.py ``reached``); '' without the figures (an older summary)."""
    if not isinstance(reached, dict):
        return ""
    questions, stopped = int(reached.get("questions") or 0), int(reached.get("stopped") or 0)
    return f"本周找你 {questions + stopped:,} 次：问题 {questions:,} 次、停住 {stopped:,} 次"


def headline(summary):
    """The band's grey line: the tasks, the topics and the cache's share of the input."""
    tokens = summary["tokens"]
    return (f"{summary['tasks']:,} 个任务 · {summary['topics']:,} 个话题 · 缓存命中 "
            f"{share(tokens['cache_read_tokens'], tokens['input_tokens'])}")


def total_tokens(tokens):
    """The input, cache hits and writes counted in as 任务详情 counts them, plus the output: the card's total and
    each Harness's share: the cache hits are about nine tenths of the input."""
    return tokens["input_tokens"] + tokens["output_tokens"]


def _compact_model_rows(models: list[dict]) -> list[dict]:
    active = [m for m in models if m.get("tasks", 0) > 0 or m.get("tokens", 0) > 0]
    if len(active) <= MAX_MODEL_ROWS:
        return active
    head = list(active[:MAX_MODEL_ROWS - 1])
    rest = active[MAX_MODEL_ROWS - 1:]
    head.append({
        "key": "__other__",
        "title": f"其他（{len(rest)} 个模型）",
        "tasks": sum(m.get("tasks", 0) for m in rest),
        "tokens": sum(m.get("tokens", 0) for m in rest),
        "untracked": sum(m.get("untracked", 0) for m in rest),
        "cost_usd": round(sum(float(m.get("cost_usd") or 0.0) for m in rest), 4),
        "unpriced": sum(m.get("unpriced", 0) for m in rest),
    })
    return head


def sections(summary):
    """The card's Markdown blocks, top to bottom; the last one says when the data was read."""
    window = f"最近 {summary['days']} 天：{_at(summary['since'])} 起开始的任务"
    tasks = summary["tasks"]
    if not tasks:
        return [window, EMPTY, f"更新于 {stamp(summary['until'])}"]
    outcomes = ended_line(summary)
    # A turn that asked a question ends 收到回答后继续 and the turn after the answer is another task.
    twice = "（问了问题、收到回答后接着做的算两次）" if summary["outcomes"].get("continued") else ""
    tokens = summary["tokens"]
    total = total_tokens(tokens)
    cost_total = float(summary.get("cost_usd") or 0.0)
    unpriced = int(summary.get("unpriced") or 0)
    has_models = _has_named_models(summary)

    rows = [f"- {row['title']}：{row['tasks']:,} 次（{share(row['tasks'], tasks)}）· "
            + ("token 无记录" if row["untracked"] == row["tasks"] else
               f"token {short_count(row['tokens'])}（{share(row['tokens'], total)}）· "
               f"缓存命中 {short_count(row['cache'])}（{share(row['cache'], row['input'])}）")
            for row in summary["harnesses"]]

    model_block = []
    if has_models:
        m_lines = []
        for m in _compact_model_rows(summary.get("models") or []):
            tok_part = "token 无记录" if m["untracked"] == m["tasks"] and not m["tokens"] else f"token {short_count(m['tokens'])}（{share(m['tokens'], total)}）"
            cost_val = float(m.get("cost_usd") or 0.0)
            cost_part = (
                f"{usd_text(cost_val, m.get('unpriced', 0), approx=False)}（{share(cost_val, cost_total)}）"
                if cost_val > 0 and cost_total > 0
                else usd_text(cost_val, m.get("unpriced", 0), approx=False)
            )
            m_lines.append(f"- {m['title']}：{m['tasks']:,} 次（{share(m['tasks'], tasks)}）· {tok_part} · {cost_part}")
        if m_lines:
            model_block = ["**各模型**（次数占比 · token 占比 · 估算费用占比）\n" + "\n".join(m_lines)]

    lines = [f"**token 总量 {short_count(total)}**（输入 + 输出，含缓存命中，含子任务）",
             f"- 输入：{short_count(tokens['input_tokens'])}（含缓存命中）",
             f"- 缓存命中：{short_count(tokens['cache_read_tokens'])}（占输入 "
             f"{share(tokens['cache_read_tokens'], tokens['input_tokens'])}）",
             f"- 输出：{short_count(tokens['output_tokens'])}"]
    if has_models:
        cost_note = f"（另有 {unpriced:,} 次未设单价）" if unpriced else "（按模型参考/自定义单价估算）"
        lines.append(f"- 估算费用：{usd_text(cost_total, unpriced)}{cost_note}")
    # Its own block: Feishu runs a line that follows a list item on into that item (输出：4591 万另有 …).
    untracked = ([f"另有 {summary['untracked']:,} 次任务没有 token 记录（如还没收到模型回复就停了），不在总量里。"]
                 if summary["untracked"] else [])
    reached = reached_line(summary.get("reached"))
    return [window,
            f"**任务 {tasks:,} 次**{twice} · 话题 {summary['topics']:,} 个\n{outcomes}",
            *([reached] if reached else []),
            *model_block,
            "**各 Harness**（次数占比 · token 占比，token 含缓存命中）\n" + "\n".join(rows),
            "\n".join(lines),
            *untracked,
            f"更新于 {stamp(summary['until'])}"]


def preview(summary):
    """The chat list's preview of the card."""
    if not summary["tasks"]:
        return f"{TITLE} · 没有任务"
    base = f"{TITLE} · {summary['tasks']:,} 次任务 · token {short_count(total_tokens(summary['tokens']))}"
    cost_total = float(summary.get("cost_usd") or 0.0)
    if cost_total > 0:
        return f"{base} · {usd_text(cost_total, summary.get('unpriced', 0))}"
    return base


def ring(rows, total):
    """Each Harness's share of the tokens as a ring, the total in its middle; small shares as one 其他."""
    slices = [(row["title"], row["tokens"] * 100 / total) for row in rows if row["tokens"] * 100 >= RING_FLOOR * total]
    rest = 100 - sum(value for _, value in slices)
    if rest >= 0.5:
        slices.append(("其他", rest))
    values = [{"name": f"{title}  {value:.0f}%", "value": round(value, 1)} for title, value in slices]
    # A fixed height keeps the ring short (aspect_ratio takes only 1:1, 2:1, 4:3 and 16:9; 2:1 was 270px).
    return {"tag": "chart", "aspect_ratio": "2:1", "height": "180px", "chart_spec": {
        "type": "pie", "data": {"values": values}, "categoryField": "name", "valueField": "value",
        "outerRadius": 0.9, "innerRadius": 0.62, "padAngle": 1, "label": {"visible": False},
        "legends": {"visible": True, "orient": "right"},
        "indicator": {"visible": True, "title": {"style": {"text": "token"}},
                      "content": [{"style": {"text": short_count(total)}}]}}}


def models_table(rows, tasks, total, total_cost):
    """Each model's tasks, tokens and estimated USD cost, with shares."""
    shown = _compact_model_rows(rows)

    def tok_cell(row):
        return "无记录" if row["untracked"] == row["tasks"] and not row["tokens"] else f"{short_count(row['tokens'])} · {share(row['tokens'], total)}"

    def cost_cell(row):
        val = float(row.get("cost_usd") or 0.0)
        txt = usd_text(val, row.get("unpriced", 0), approx=False)
        return f"{txt} · {share(val, total_cost)}" if val > 0 and total_cost > 0 else txt

    return {"tag": "table", "page_size": min(max(len(shown), 1), 10), "row_height": "low",
            "header_style": {"text_align": "left", "text_size": "normal", "background_style": "none",
                             "text_color": "grey", "bold": False, "lines": 1},
            "columns": [{"name": "model", "display_name": "模型", "data_type": "text", "width": "32%"},
                        {"name": "tasks", "display_name": "次数", "data_type": "text", "width": "18%",
                         "horizontal_align": "right"},
                        {"name": "tokens", "display_name": "token", "data_type": "text", "width": "25%",
                         "horizontal_align": "right"},
                        {"name": "cost", "display_name": "估算费用", "data_type": "text", "width": "25%",
                         "horizontal_align": "right"}],
            "rows": [{"model": row["title"], "tasks": f"{row['tasks']:,} · {share(row['tasks'], tasks)}",
                      "tokens": tok_cell(row), "cost": cost_cell(row)} for row in shown]}


def table(rows, tasks, total):
    """Harness, its tasks and its tokens, each with its share, and its cache hits with their share of its input."""
    def tokens(row):
        return "无记录" if row["untracked"] == row["tasks"] else f"{short_count(row['tokens'])} · {share(row['tokens'], total)}"

    def cache(row):
        return "无记录" if row["untracked"] == row["tasks"] else f"{short_count(row['cache'])} · {share(row['cache'], row['input'])}"
    return {"tag": "table", "page_size": min(max(len(rows), 1), 10), "row_height": "low",
            "header_style": {"text_align": "left", "text_size": "normal", "background_style": "none",
                             "text_color": "grey", "bold": False, "lines": 1},
            # Short headers on one line; what the figures leave out is the small print's first line.
            "columns": [{"name": "harness", "display_name": "Harness", "data_type": "text", "width": "32%"},
                        {"name": "tasks", "display_name": "次数", "data_type": "text", "width": "18%",
                         "horizontal_align": "right"},
                        {"name": "tokens", "display_name": "token", "data_type": "text", "width": "25%",
                         "horizontal_align": "right"},
                        {"name": "cache", "display_name": "缓存命中", "data_type": "text", "width": "25%",
                         "horizontal_align": "right"}],
            "rows": [{"harness": row["title"], "tasks": f"{row['tasks']:,} · {share(row['tasks'], tasks)}",
                      "tokens": tokens(row), "cache": cache(row)} for row in rows]}


def trend(daily):
    """The tokens of each day (``daily``: app/weekly_usage.py summarize) as bars, in 万 or in 亿 as the largest day
    needs, each bar's figure on it; None when no day has tokens."""
    top = max((day["tokens"] for day in daily), default=0)
    if not top:
        return None
    unit, size = ("亿", 10 ** 8) if top >= 99995000 else ("万", 10 ** 4)
    values = [{"day": day["day"], "value": round(day["tokens"] / size, 2 if size > 10 ** 4 else 1)} for day in daily]
    return [section(f"每天的 token（{unit}）"),
            {"tag": "chart", "aspect_ratio": "2:1", "height": "150px", "chart_spec": {
                "type": "bar", "data": {"values": values}, "xField": "day", "yField": "value", "color": [BAR_COLOR],
                # Grey figures without an outline: the default outline read as a blur in dark mode.
                "label": {"visible": True, "style": {"fill": LABEL_COLOR, "lineWidth": 0}}, "axes": [{"orient": "left", "visible": False},
                                                     {"orient": "bottom", "label": {"visible": True}}],
                "barMaxWidth": 28}}]


def band(summary):
    """The conclusion band: the week's tokens, the tasks and how they ended."""
    tokens = summary["tokens"]
    return ui.conclusion_band("本周 token · 含缓存命中和子任务", ui.number(short_count(total_tokens(tokens)), "token"),
                              headline(summary), below=ui.seg_bar(ended_counts(summary)))


def usage_card(summary):
    """The card: the window as the subtitle, then the band, tiles, trend, model table (when present), ring, table, small print and 更新于."""
    head = panel_header("usage", TITLE, f"{_at(summary['since'])} – {_at(summary['until'])} · 最近 {summary['days']} 天")
    tasks = summary["tasks"]
    updated = note(f"更新于 {stamp(summary['until'])}")
    if not tasks:
        return ui.styled(styled_panel(head, [ui.conclusion_band("最近 7 天", "**没有任务**", EMPTY), updated],
                                      preview(summary)))
    tokens = summary["tokens"]
    total = total_tokens(tokens)
    cost_total = float(summary.get("cost_usd") or 0.0)
    unpriced = int(summary.get("unpriced") or 0)
    has_models = _has_named_models(summary)
    reached = reached_line(summary.get("reached"))
    tile_cells = [
        ("输入", short_count(tokens["input_tokens"]), "含缓存命中"),
        ("缓存命中", short_count(tokens["cache_read_tokens"]),
         f"占输入 {share(tokens['cache_read_tokens'], tokens['input_tokens'])}"),
        ("输出", short_count(tokens["output_tokens"]), ""),
    ]
    if has_models:
        cost_note = f"{unpriced:,} 次未设价" if unpriced else "按单价估算"
        tile_cells.append(("估算费用", usd_text(cost_total, unpriced), cost_note))
    elements = [
        band(summary),
        *([md(reached)] if reached else []),
        tiles(*tile_cells, flex="bisect" if has_models else "none"),
    ]
    elements.extend(trend(summary.get("daily") or ()) or ())
    if has_models and summary.get("models"):
        elements.append(section("各模型"))
        elements.append(models_table(summary["models"], tasks, total, cost_total))
    elements.append(section("各 Harness"))
    if total:
        elements.append(ring(summary["harnesses"], total))
    elements.append(table(summary["harnesses"], tasks, total))
    small = ["表里 token 含缓存命中；缓存命中后的百分比是它占这个 Harness 输入的比例。"]
    if has_models:
        small.append("估算费用按各模型的未缓存输入、缓存命中、缓存写入与输出分开计价，可在网页工作台「用量 → 单价管理」调整。")
    if summary["outcomes"].get("continued"):
        small.append("问了问题、收到回答后接着做的算两次任务。")
    if summary["untracked"]:
        small.append(f"另有 {summary['untracked']:,} 次任务没有 token 记录（如还没收到模型回复就停了），不在总量里。")
    elements.extend([note("\n".join(small)), updated])
    return ui.styled(styled_panel(head, elements, preview(summary)))


def folded_card():
    """The card folded in place (app/weekly_usage.py, a second menu click)."""
    return folded_panel("usage", TITLE, menu_item("用量"))


def usage_text(summary):
    return "\n\n".join([f"**{TITLE}**", *sections(summary)])
