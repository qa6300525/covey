"""Structured native figure specs (flow, chart, table) for ``covey figure``: validation and 320px static HTML export.

Web workbenches render these specs directly with native warm-stone components and ECharts (no iframe, no model code
execution); Feishu cards and share long images continue to use deterministic 320px PNGs rendered from the HTML output
of this module under ``assets/figure/figure.css``. Standard library only."""
from __future__ import annotations

import json
import math
from html import escape
from pathlib import Path
from typing import Any

from covey.core.rich_md import MAX_STATES

KINDS = ("flow", "chart", "table")
TONES = ("neutral", "blue", "ok", "warn", "red")
CHART_TYPES = ("bar", "line", "area", "scatter")
COL_TYPES = ("text", "number", "badge", "bar")
ALIGNS = ("left", "right", "center")

MAX_LABEL = 8
MAX_CAPTION = 200
MAX_SUBTITLE = 240
MAX_NOTE = 300
MAX_STAGES = 6
MAX_NODES_PER_STAGE = 8
MAX_NODES_TOTAL = 32
MAX_NODE_ITEMS = 8
MAX_META_ITEMS = 6
MAX_X_POINTS = 120
MAX_SERIES = 8
MAX_KPIS = 6
MAX_REF_LINES = 4
MAX_COLUMNS = 10
MAX_ROWS = 100
MAX_BAR_SEGMENTS = 6
MAX_STATIC_ROWS = 12

_TONE_COLOR = {
    "neutral": "var(--muted)",
    "blue": "var(--blue)",
    "ok": "var(--ok)",
    "warn": "var(--hl)",
    "red": "var(--red)",
}
_TONE_BOX_CLASS = {
    "neutral": "",
    "blue": " blue",
    "ok": " ok",
    "warn": " hl",
    "red": " hl",
}
_SERIES_PALETTE = ("var(--blue)", "var(--ok)", "var(--hl)", "var(--red)", "var(--muted)", "var(--fg)")


def _clean_text(value: Any, limit: int, single_line: bool = True) -> str:
    if value is None:
        return ""
    text = str(value)
    text = " ".join(text.split()) if single_line else text.strip()
    if len(text) > limit:
        return text[: limit - 1] + "…"
    return text


def _finite_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} 必须是有限数字")
    try:
        num = float(value)
    except OverflowError:
        raise ValueError(f"{field} 必须是有限数字") from None
    if not math.isfinite(num):
        raise ValueError(f"{field} 必须是有限数字")
    return int(num) if num.is_integer() and abs(num) < 1e15 else round(num, 6)


def _tone_of(value: Any) -> str:
    raw = str(value or "neutral").strip().lower()
    return raw if raw in TONES else "neutral"


def _kv_list(raw: Any, limit: int, k_max: int, v_max: int, field: str) -> list[dict[str, str]]:
    if not isinstance(raw, list):
        return []
    if len(raw) > limit:
        raise ValueError(f"{field} 最多 {limit} 项（现在 {len(raw)} 项）")
    out: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        k = _clean_text(item.get("k"), k_max)
        v = _clean_text(item.get("v"), v_max)
        if k or v:
            out.append({"k": k, "v": v})
    return out


def _assign_unique_ids(items: list[dict[str, Any]], prefix: str) -> None:
    """Fill missing IDs and suffix duplicates so every ID in a view is unique (<= 40 chars)."""
    reserved = {it["id"] for it in items if it["id"]}
    used: set[str] = set()
    auto_n = 1
    for it in items:
        base = it["id"]
        if not base:
            while f"{prefix}{auto_n}" in used or f"{prefix}{auto_n}" in reserved:
                auto_n += 1
            cand = f"{prefix}{auto_n}"
            auto_n += 1
        else:
            cand = base
            if cand in used:
                suffix_n = 2
                while True:
                    suffix = f"-{suffix_n}"
                    trimmed = base[: 40 - len(suffix)] if len(base) + len(suffix) > 40 else base
                    cand = f"{trimmed}{suffix}"
                    if cand not in used and cand not in reserved:
                        break
                    suffix_n += 1
        used.add(cand)
        it["id"] = cand


def _validate_view_labels(views: list[dict[str, Any]]) -> None:
    if not 1 <= len(views) <= MAX_STATES:
        raise ValueError(f"views 数量要在 1 到 {MAX_STATES} 之间（现在 {len(views)} 个）")
    if len(views) == 1:
        label = _clean_text(views[0].get("label"), MAX_LABEL)
        if "|" in label:
            raise ValueError("视图标签里不能有竖线 |")
        views[0]["label"] = label
        return
    seen: set[str] = set()
    for idx, view in enumerate(views):
        label = str(view.get("label") or "").strip()
        if not label:
            raise ValueError(f"多视图模式下第 {idx + 1} 个视图缺少 label")
        if len(label) > MAX_LABEL or "|" in label:
            raise ValueError(f"视图 label 最多 {MAX_LABEL} 个字且不能有竖线：{label}")
        if label in seen:
            raise ValueError(f"视图 label 有重复：{label}")
        seen.add(label)
        view["label"] = label


def _parse_flow_view(raw_view: Any, view_idx: int) -> dict[str, Any]:
    if not isinstance(raw_view, dict):
        raise ValueError(f"flow 第 {view_idx + 1} 个视图必须是对象")
    raw_stages = raw_view.get("stages")
    if not isinstance(raw_stages, list) or not 1 <= len(raw_stages) <= MAX_STAGES:
        raise ValueError(f"flow 视图需要 1 到 {MAX_STAGES} 个 stages 阶段列")
    stages: list[dict[str, Any]] = []
    all_nodes: list[dict[str, Any]] = []
    total_nodes = 0
    for s_idx, raw_stage in enumerate(raw_stages):
        if not isinstance(raw_stage, dict):
            raise ValueError(f"第 {s_idx + 1} 个 stage 必须是对象")
        title = _clean_text(raw_stage.get("title"), 60)
        if not title:
            raise ValueError(f"第 {s_idx + 1} 个 stage 缺少 title")
        raw_nodes = raw_stage.get("nodes")
        if not isinstance(raw_nodes, list) or not 1 <= len(raw_nodes) <= MAX_NODES_PER_STAGE:
            raise ValueError(f"阶段「{title}」需要 1 到 {MAX_NODES_PER_STAGE} 个 nodes")
        nodes: list[dict[str, Any]] = []
        for raw_node in raw_nodes:
            if not isinstance(raw_node, dict):
                raise ValueError(f"阶段「{title}」里的节点必须是对象")
            total_nodes += 1
            if total_nodes > MAX_NODES_TOTAL:
                raise ValueError(f"单个流程视图最多 {MAX_NODES_TOTAL} 个节点")
            node_title = _clean_text(raw_node.get("title"), 80)
            if not node_title:
                raise ValueError(f"阶段「{title}」存在缺少 title 的节点")
            node: dict[str, Any] = {
                "id": _clean_text(raw_node.get("id"), 40),
                "title": node_title,
                "tone": _tone_of(raw_node.get("tone")),
            }
            sub = _clean_text(raw_node.get("sub"), 160)
            if sub:
                node["sub"] = sub
            tag = _clean_text(raw_node.get("tag"), 24)
            if tag:
                node["tag"] = tag
            items = _kv_list(raw_node.get("items"), MAX_NODE_ITEMS, 40, 100, f"节点「{node_title}」.items")
            if items:
                node["items"] = items
            detail = _clean_text(raw_node.get("detail"), 600, single_line=False)
            if detail:
                node["detail"] = detail
            meta = _kv_list(raw_node.get("meta"), MAX_META_ITEMS, 40, 160, f"节点「{node_title}」.meta")
            if meta:
                node["meta"] = meta
            nodes.append(node)
            all_nodes.append(node)
        stages.append({"title": title, "nodes": nodes})
    _assign_unique_ids(all_nodes, "n")
    out: dict[str, Any] = {"label": str(raw_view.get("label") or "").strip(), "stages": stages}
    note = _clean_text(raw_view.get("note"), MAX_NOTE)
    if note:
        out["note"] = note
    return out


def _parse_chart_kpis(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    if len(raw) > MAX_KPIS:
        raise ValueError(f"kpis 最多 {MAX_KPIS} 项（现在 {len(raw)} 项）")
    out: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        label = _clean_text(item.get("label"), 40)
        value = _clean_text(item.get("value"), 40)
        if not label or not value:
            continue
        kpi: dict[str, Any] = {"label": label, "value": value, "tone": _tone_of(item.get("tone"))}
        unit = _clean_text(item.get("unit"), 20)
        if unit:
            kpi["unit"] = unit
        delta = _clean_text(item.get("delta"), 40)
        if delta:
            kpi["delta"] = delta
        out.append(kpi)
    return out


def _parse_chart_lines(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    if len(raw) > MAX_REF_LINES:
        raise ValueError(f"lines 最多 {MAX_REF_LINES} 条（现在 {len(raw)} 条）")
    out: list[dict[str, Any]] = []
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        label = _clean_text(item.get("label"), 48)
        value = _finite_number(item.get("value"), f"lines[{idx}].value")
        line: dict[str, Any] = {
            "label": label or str(value),
            "value": value,
            "tone": _tone_of(item.get("tone")),
            "dashed": bool(item.get("dashed", True)),
        }
        if item.get("y_axis") == 1:
            line["y_axis"] = 1
        out.append(line)
    return out


def _parse_chart_view(raw_view: Any, view_idx: int, shared_x: list[str]) -> dict[str, Any]:
    if not isinstance(raw_view, dict):
        raise ValueError(f"chart 第 {view_idx + 1} 个视图必须是对象")
    raw_x = raw_view.get("x")
    if raw_x is None:
        x_vals = list(shared_x)
    else:
        if not isinstance(raw_x, list) or not 1 <= len(raw_x) <= MAX_X_POINTS:
            raise ValueError(f"chart 的 x 轴标签需要 1 到 {MAX_X_POINTS} 个项")
        x_vals = [_clean_text(v, 32) for v in raw_x]
    if not x_vals:
        raise ValueError("chart 缺少 x 轴标签列表")
    raw_series = raw_view.get("series")
    if not isinstance(raw_series, list) or not 1 <= len(raw_series) <= MAX_SERIES:
        raise ValueError(f"chart 需要 1 到 {MAX_SERIES} 条 series")
    series_list: list[dict[str, Any]] = []
    for s_idx, raw_s in enumerate(raw_series):
        if not isinstance(raw_s, dict):
            raise ValueError(f"series[{s_idx}] 必须是对象")
        name = _clean_text(raw_s.get("name"), 48)
        if not name:
            raise ValueError(f"series[{s_idx}] 缺少 name")
        s_type = str(raw_s.get("type") or "line").strip().lower()
        if s_type not in CHART_TYPES:
            raise ValueError(f"series[{s_idx}].type 只能是 {', '.join(CHART_TYPES)}")
        raw_data = raw_s.get("data")
        if not isinstance(raw_data, list) or len(raw_data) != len(x_vals):
            raise ValueError(f"series「{name}」的 data 长度（{len(raw_data) if isinstance(raw_data, list) else 0}）必须与 x 轴长度（{len(x_vals)}）一致")
        data: list[float | None] = []
        for p_idx, point in enumerate(raw_data):
            if point is None:
                data.append(None)
            else:
                data.append(_finite_number(point, f"series「{name}」.data[{p_idx}]"))
        s_item: dict[str, Any] = {
            "name": name,
            "type": s_type,
            "data": data,
        }
        if raw_s.get("tone") is not None:
            s_item["tone"] = _tone_of(raw_s.get("tone"))
        stack = _clean_text(raw_s.get("stack"), 24)
        if stack:
            s_item["stack"] = stack
        if raw_s.get("dashed"):
            s_item["dashed"] = True
        if raw_s.get("smooth"):
            s_item["smooth"] = True
        if raw_s.get("y_axis") == 1:
            s_item["y_axis"] = 1
        series_list.append(s_item)
    out: dict[str, Any] = {
        "label": str(raw_view.get("label") or "").strip(),
        "x": x_vals,
        "series": series_list,
    }
    kpis = _parse_chart_kpis(raw_view.get("kpis"))
    if kpis:
        out["kpis"] = kpis
    lines = _parse_chart_lines(raw_view.get("lines"))
    if lines:
        out["lines"] = lines
    note = _clean_text(raw_view.get("note"), MAX_NOTE)
    if note:
        out["note"] = note
    return out


def _parse_table_bar(raw_val: Any, col_key: str) -> list[dict[str, Any]]:
    if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
        return [{"label": col_key, "value": max(0.0, _finite_number(raw_val, col_key)), "tone": "blue"}]
    if not isinstance(raw_val, list):
        return []
    if len(raw_val) > MAX_BAR_SEGMENTS:
        raise ValueError(f"{col_key} 最多 {MAX_BAR_SEGMENTS} 段（现在 {len(raw_val)} 段）")
    segs: list[dict[str, Any]] = []
    for idx, seg in enumerate(raw_val):
        if not isinstance(seg, dict):
            continue
        val = max(0.0, _finite_number(seg.get("value"), f"{col_key}[{idx}].value"))
        segs.append({
            "label": _clean_text(seg.get("label"), 32),
            "value": val,
            "tone": _tone_of(seg.get("tone")),
        })
    return segs


def _parse_table_view(raw_view: Any, view_idx: int, shared_cols: Any, shared_legend: Any) -> dict[str, Any]:
    if not isinstance(raw_view, dict):
        raise ValueError(f"table 第 {view_idx + 1} 个视图必须是对象")
    raw_cols = raw_view.get("columns") if raw_view.get("columns") is not None else shared_cols
    if not isinstance(raw_cols, list) or not 1 <= len(raw_cols) <= MAX_COLUMNS:
        raise ValueError(f"table 需要 1 到 {MAX_COLUMNS} 列 columns")
    columns: list[dict[str, Any]] = []
    col_map: dict[str, dict[str, Any]] = {}
    for c_idx, raw_c in enumerate(raw_cols):
        if not isinstance(raw_c, dict):
            raise ValueError(f"columns[{c_idx}] 必须是对象")
        key = _clean_text(raw_c.get("key"), 32)
        label = _clean_text(raw_c.get("label"), 40)
        if not key or not label:
            raise ValueError(f"columns[{c_idx}] 需要 key 和 label")
        if key in col_map:
            raise ValueError(f"columns 存在重复 key：{key}")
        c_type = str(raw_c.get("type") or "text").strip().lower()
        if c_type not in COL_TYPES:
            raise ValueError(f"列「{label}」的 type 只能是 {', '.join(COL_TYPES)}")
        align = str(raw_c.get("align") or ("right" if c_type == "number" else "left")).strip().lower()
        if align not in ALIGNS:
            align = "left"
        col: dict[str, Any] = {
            "key": key,
            "label": label,
            "type": c_type,
            "align": align,
            "sortable": bool(raw_c.get("sortable", True)),
        }
        unit = _clean_text(raw_c.get("unit"), 20)
        if unit:
            col["unit"] = unit
        if raw_c.get("warn_above") is not None:
            col["warn_above"] = _finite_number(raw_c.get("warn_above"), f"columns[{key}].warn_above")
        if raw_c.get("red_above") is not None:
            col["red_above"] = _finite_number(raw_c.get("red_above"), f"columns[{key}].red_above")
        if raw_c.get("hide_mobile"):
            col["hide_mobile"] = True
        columns.append(col)
        col_map[key] = col

    raw_rows = raw_view.get("rows")
    if not isinstance(raw_rows, list) or not 1 <= len(raw_rows) <= MAX_ROWS:
        raise ValueError(f"table 需要 1 到 {MAX_ROWS} 行 rows")
    rows: list[dict[str, Any]] = []
    for r_idx, raw_r in enumerate(raw_rows):
        if not isinstance(raw_r, dict):
            raise ValueError(f"rows[{r_idx}] 必须是对象")
        raw_cells = raw_r.get("cells")
        if not isinstance(raw_cells, dict):
            raise ValueError(f"rows[{r_idx}] 缺少 cells 对象")
        cells: dict[str, Any] = {}
        for col in columns:
            ckey = col["key"]
            cval = raw_cells.get(ckey)
            if cval is None:
                continue
            ctype = col["type"]
            if ctype == "number":
                cells[ckey] = _finite_number(cval, f"rows[{r_idx}].cells.{ckey}")
            elif ctype == "bar":
                segs = _parse_table_bar(cval, ckey)
                if segs:
                    cells[ckey] = segs
            else:
                cells[ckey] = _clean_text(cval, 160)
        row_out: dict[str, Any] = {
            "id": _clean_text(raw_r.get("id"), 40),
            "cells": cells,
        }
        if raw_r.get("tone") is not None:
            row_out["tone"] = _tone_of(raw_r.get("tone"))
        detail = _clean_text(raw_r.get("detail"), 600, single_line=False)
        if detail:
            row_out["detail"] = detail
        meta = _kv_list(raw_r.get("meta"), MAX_META_ITEMS, 40, 160, f"rows[{r_idx}].meta")
        if meta:
            row_out["meta"] = meta
        rows.append(row_out)
    _assign_unique_ids(rows, "r")

    out: dict[str, Any] = {
        "label": str(raw_view.get("label") or "").strip(),
        "columns": columns,
        "rows": rows,
    }
    raw_sort = raw_view.get("default_sort")
    if isinstance(raw_sort, dict):
        s_col = _clean_text(raw_sort.get("col"), 32)
        s_dir = "asc" if str(raw_sort.get("dir") or "").lower() == "asc" else "desc"
        if s_col in col_map:
            out["default_sort"] = {"col": s_col, "dir": s_dir}
    filter_col = _clean_text(raw_view.get("filter_col"), 32)
    if filter_col in col_map:
        out["filter_col"] = filter_col
    raw_legend = raw_view.get("bar_legend") if raw_view.get("bar_legend") is not None else shared_legend
    if isinstance(raw_legend, list):
        if len(raw_legend) > MAX_BAR_SEGMENTS:
            raise ValueError(f"bar_legend 最多 {MAX_BAR_SEGMENTS} 项（现在 {len(raw_legend)} 项）")
        legend: list[dict[str, str]] = []
        for item in raw_legend:
            if isinstance(item, dict):
                lb = _clean_text(item.get("label"), 32)
                if lb:
                    legend.append({"label": lb, "tone": _tone_of(item.get("tone"))})
        if legend:
            out["bar_legend"] = legend
    note = _clean_text(raw_view.get("note"), MAX_NOTE)
    if note:
        out["note"] = note
    return out


def parse_native_spec(raw: Any, caption_override: str = "", max_bytes: int = 48 * 1024) -> dict[str, Any]:
    """Validate and normalize a structured native canvas spec (flow | chart | table). Raises ValueError."""
    if not isinstance(raw, dict):
        raise ValueError("结构化图解 JSON 顶层必须是对象")
    kind = str(raw.get("kind") or "").strip().lower()
    if kind not in KINDS:
        raise ValueError(f"kind 必须是 {', '.join(KINDS)} 之一")
    caption = _clean_text(caption_override, MAX_CAPTION) if caption_override.strip() else _clean_text(raw.get("caption"), MAX_CAPTION)
    if not caption:
        raise ValueError("缺少 caption（请在 JSON 里写 caption 或传 --caption）")

    spec: dict[str, Any] = {"kind": kind, "caption": caption}
    subtitle = _clean_text(raw.get("subtitle"), MAX_SUBTITLE)
    if subtitle:
        spec["subtitle"] = subtitle
    note = _clean_text(raw.get("note"), MAX_NOTE)
    if note:
        spec["note"] = note

    raw_views = raw.get("views")
    if kind == "flow":
        view_inputs = raw_views if isinstance(raw_views, list) else [raw]
        views = [_parse_flow_view(v, i) for i, v in enumerate(view_inputs)]
    elif kind == "chart":
        shared_x: list[str] = []
        if isinstance(raw.get("x"), list):
            if not 1 <= len(raw["x"]) <= MAX_X_POINTS:
                raise ValueError(f"chart 的 x 轴标签需要 1 到 {MAX_X_POINTS} 个项")
            shared_x = [_clean_text(v, 32) for v in raw["x"]]
        for extra in ("x_label", "y_label", "y_unit", "y2_label", "y2_unit"):
            val = _clean_text(raw.get(extra), 32)
            if val:
                spec[extra] = val
        view_inputs = raw_views if isinstance(raw_views, list) else [raw]
        views = [_parse_chart_view(v, i, shared_x) for i, v in enumerate(view_inputs)]
    else:
        view_inputs = raw_views if isinstance(raw_views, list) else [raw]
        views = [_parse_table_view(v, i, raw.get("columns"), raw.get("bar_legend")) for i, v in enumerate(view_inputs)]

    _validate_view_labels(views)
    spec["views"] = views

    encoded = json.dumps(spec, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > max_bytes:
        raise ValueError(f"结构化图解 JSON 超出上限（{len(encoded)} > {max_bytes} 字节），请精简数据点或文案")
    return spec


def native_states(spec: dict[str, Any], fragment: Path, default: str = "") -> tuple[tuple[tuple[str, str, Path], ...], int]:
    """Build ``((label, value, png_path), ...)`` and default index from ``spec['views']``."""
    stem = fragment.with_suffix("")
    views = spec["views"]
    if len(views) == 1:
        if default and default != views[0].get("label"):
            raise ValueError(f"--default {default} 不在视图标签里")
        return ((views[0].get("label", ""), views[0].get("label", ""), stem.with_name(stem.name + ".png")),), 0
    labels = [view["label"] for view in views]
    if default and default not in labels:
        raise ValueError(f"--default {default} 不在视图标签里（可选：{'、'.join(labels)}）")
    pick = labels.index(default) if default else 0
    rows = tuple((lb, lb, stem.with_name(f"{stem.name}-{idx}.png")) for idx, lb in enumerate(labels, 1))
    return rows, pick


def _fmt_num(val: float | int) -> str:
    if isinstance(val, int) or float(val).is_integer():
        return f"{int(val):,}"
    return f"{float(val):,.2f}".rstrip("0").rstrip(".")


def _render_flow_html(spec: dict[str, Any], view: dict[str, Any]) -> str:
    parts: list[str] = ['<div class="fig">']
    parts.append(f'<div class="cap">{escape(spec["caption"])}</div>')
    if view.get("label"):
        parts.append(f'<div class="note">视图：{escape(view["label"])}</div>')
    for s_idx, stage in enumerate(view["stages"]):
        if s_idx > 0:
            parts.append('<div class="arrow">↓</div>')
        parts.append(f'<div class="note" style="font-weight:500">{escape(stage["title"])}</div>')
        for node in stage["nodes"]:
            tone_cls = _TONE_BOX_CLASS.get(node.get("tone", "neutral"), "")
            red_style = ' style="border-color:var(--red);background:var(--red-soft)"' if node.get("tone") == "red" else ""
            tag_html = ""
            if node.get("tag"):
                tag_html = f'<span class="note" style="margin-left:auto;color:{_TONE_COLOR.get(node.get("tone", "neutral"), "var(--muted)")}">{escape(node["tag"])}</span>'
            items_html = ""
            if node.get("items"):
                rows = "".join(
                    f'<div class="row" style="justify-content:space-between;margin-top:4px">'
                    f'<span class="note">{escape(it["k"])}</span>'
                    f'<span class="note mono">{escape(it["v"])}</span></div>'
                    for it in node["items"][:4]
                )
                extra = f'<div class="note">其余 {len(node["items"]) - 4} 项略</div>' if len(node["items"]) > 4 else ""
                items_html = rows + extra
            sub_html = f'<div class="note" style="margin-top:2px">{escape(node["sub"])}</div>' if node.get("sub") else ""
            parts.append(
                f'<div class="box{tone_cls}"{red_style}>'
                f'<div class="row"><b style="font-weight:500">{escape(node["title"])}</b>{tag_html}</div>'
                f'{sub_html}{items_html}</div>'
            )
    foot = view["note"] if "note" in view else spec.get("note", "")
    if foot:
        parts.append(f'<div class="result">{escape(foot)}</div>')
    parts.append("</div>")
    return "\n".join(parts)


def _chart_color(series: dict[str, Any], index: int) -> str:
    tone = series.get("tone")
    if tone in _TONE_COLOR and tone != "neutral":
        return _TONE_COLOR[tone]
    return _SERIES_PALETTE[index % len(_SERIES_PALETTE)]


def _nice_step(raw_step: float) -> float:
    if raw_step <= 0:
        return 1.0
    exp = math.floor(math.log10(raw_step))
    base = 10.0 ** exp
    norm = raw_step / base
    for cand in (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0, 10.0):
        if cand >= norm - 1e-9:
            return cand * base
    return 10.0 * base


def _axis_bounds(series_subset: list[dict[str, Any]], lines_subset: list[dict[str, Any]]) -> tuple[float, float]:
    stacked_totals: dict[tuple[str, int], float] = {}
    y_min, y_max = 0.0, 0.0
    has_val = False
    for s in series_subset:
        stack = s.get("stack") if s["type"] == "bar" else ""
        for idx, val in enumerate(s["data"]):
            if val is None:
                continue
            v = float(val)
            if stack:
                key = (stack, idx)
                stacked_totals[key] = stacked_totals.get(key, 0.0) + max(0.0, v)
                v = stacked_totals[key]
            y_min = min(y_min, v) if has_val else min(0.0, v)
            y_max = max(y_max, v) if has_val else max(0.0, v)
            has_val = True
    for ref in lines_subset:
        rv = float(ref["value"])
        y_min = min(y_min, rv) if has_val else min(0.0, rv)
        y_max = max(y_max, rv) if has_val else max(0.0, rv)
        has_val = True
    if y_max <= y_min:
        y_max = y_min + 1.0
    pad = (y_max - y_min) * 0.1
    y_hi = y_max + pad
    y_lo = y_min - (pad if y_min < 0 else 0.0)
    if y_lo == 0.0 and y_hi > 0.0:
        step = _nice_step(y_hi / 3.0)
        return 0.0, step * 3.0
    step = _nice_step((y_hi - y_lo) / 3.0)
    nice_lo = math.floor(y_lo / step) * step
    nice_hi = nice_lo + step * 3.0
    while nice_hi < y_hi - 1e-9:
        step = _nice_step(step * 1.25)
        nice_lo = math.floor(y_lo / step) * step
        nice_hi = nice_lo + step * 3.0
    return nice_lo, nice_hi


def _fmt_axis_tick(val: float, span: float) -> str:
    """Compact axis tick label that fits within the 38px left/right margin without clipping."""
    if abs(val) < 1e-12:
        return "0"
    mag = abs(val)
    for threshold, suffix in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if mag >= threshold:
            scaled = val / threshold
            text = f"{scaled:.0f}" if abs(scaled) >= 100 else f"{scaled:.1f}".rstrip("0").rstrip(".")
            return f"{text}{suffix}"
    if mag < 1e-4:
        return f"{val:.1e}".replace("e-0", "e-")
    step = span / 3.0 if span > 0 else mag
    digits = max(0, min(8, -math.floor(math.log10(step)) + 1)) if 0 < step < 10 else 0
    if digits == 0:
        return _fmt_num(round(val))
    rounded = round(val, digits)
    if abs(rounded) < 1e-12:
        return "0"
    return f"{rounded:.{digits}f}".rstrip("0").rstrip(".")


def _render_chart_html(spec: dict[str, Any], view: dict[str, Any]) -> str:
    x_vals: list[str] = view["x"]
    series_list: list[dict[str, Any]] = view["series"]
    lines: list[dict[str, Any]] = view.get("lines") or []
    kpis: list[dict[str, Any]] = view.get("kpis") or []

    left_series = [s for s in series_list if s.get("y_axis") != 1]
    right_series = [s for s in series_list if s.get("y_axis") == 1]
    left_lines = [ln for ln in lines if ln.get("y_axis") != 1]
    right_lines = [ln for ln in lines if ln.get("y_axis") == 1]
    has_left = bool(left_series or left_lines)
    has_right = bool(right_series or right_lines)

    left_bounds = _axis_bounds(left_series, left_lines) if has_left else (0.0, 1.1)
    right_bounds = _axis_bounds(right_series, right_lines) if has_right else (0.0, 1.1)
    bounds = (left_bounds, right_bounds)

    svg_w, svg_h = 292, 164
    ml = 38 if has_left else 8
    mr = 38 if has_right else 8
    mt, mb = 12, 24
    pw, ph = svg_w - ml - mr, svg_h - mt - mb
    n = len(x_vals)

    def axis_y(v: float, axis_idx: int) -> float:
        lo, hi = bounds[axis_idx]
        return mt + ph - ((v - lo) / (hi - lo)) * ph

    def x_center(i: int) -> float:
        return ml + (i + 0.5) * (pw / max(1, n))

    left_lo, left_hi = left_bounds
    left_span = left_hi - left_lo
    right_lo, right_hi = right_bounds
    right_span = right_hi - right_lo

    svg_parts: list[str] = [f'<svg viewBox="0 0 {svg_w} {svg_h}" width="{svg_w}" height="{svg_h}">']
    for step in range(4):
        gy = mt + ph - (step / 3) * ph
        svg_parts.append(f'<line x1="{ml}" y1="{gy:.1f}" x2="{svg_w - mr}" y2="{gy:.1f}" stroke="var(--line)" stroke-width="1"/>')
        if has_left:
            gv = left_lo + left_span * (step / 3)
            svg_parts.append(
                f'<text x="{ml - 4}" y="{gy + 3.5:.1f}" text-anchor="end" font-size="11" fill="var(--muted)" data-axis="left">'
                f'{escape(_fmt_axis_tick(gv, left_span))}</text>'
            )
        if has_right:
            gv2 = right_lo + right_span * (step / 3)
            svg_parts.append(
                f'<text x="{svg_w - mr + 4}" y="{gy + 3.5:.1f}" text-anchor="start" font-size="11" fill="var(--muted)" data-axis="right">'
                f'{escape(_fmt_axis_tick(gv2, right_span))}</text>'
            )

    # Group bars by (axis, stack key) or standalone index.
    bar_groups: list[list[tuple[int, dict[str, Any]]]] = []
    stack_slot: dict[tuple[int, str], int] = {}
    for idx, s in enumerate(series_list):
        if s["type"] != "bar":
            continue
        ax = 1 if s.get("y_axis") == 1 else 0
        sk = s.get("stack") or ""
        slot_key = (ax, sk)
        if sk and slot_key in stack_slot:
            bar_groups[stack_slot[slot_key]].append((idx, s))
        else:
            if sk:
                stack_slot[slot_key] = len(bar_groups)
            bar_groups.append([(idx, s)])

    slot_w = pw / max(1, n)
    if bar_groups:
        grp_count = len(bar_groups)
        bar_w = max(2.0, min(18.0, (slot_w * 0.72) / grp_count))
        total_bw = bar_w * grp_count
        for i in range(n):
            base_x = x_center(i) - total_bw / 2
            for g_idx, group in enumerate(bar_groups):
                acc = 0.0
                bx = base_x + g_idx * bar_w
                for s_idx, s in group:
                    val = s["data"][i]
                    if val is None or val <= 0:
                        continue
                    ax = 1 if s.get("y_axis") == 1 else 0
                    top_y = axis_y(acc + float(val), ax)
                    bot_y = axis_y(acc, ax)
                    acc += float(val)
                    axis_attr = ' data-y-axis="1"' if ax == 1 else ""
                    svg_parts.append(
                        f'<rect x="{bx:.1f}" y="{top_y:.1f}" width="{max(1.5, bar_w - 0.8):.1f}" '
                        f'height="{max(1.0, bot_y - top_y):.1f}" rx="1.5" fill="{_chart_color(s, s_idx)}" opacity="0.86"{axis_attr}/>'
                    )
                if len(group) == 1 and (group[0][1]["data"][i] or 0) < 0:
                    s_idx, s = group[0]
                    ax = 1 if s.get("y_axis") == 1 else 0
                    y0 = axis_y(0.0, ax)
                    neg_y = axis_y(float(s["data"][i]), ax)
                    axis_attr = ' data-y-axis="1"' if ax == 1 else ""
                    svg_parts.append(
                        f'<rect x="{bx:.1f}" y="{y0:.1f}" width="{max(1.5, bar_w - 0.8):.1f}" '
                        f'height="{max(1.0, neg_y - y0):.1f}" rx="1.5" fill="{_chart_color(s, s_idx)}" opacity="0.86"{axis_attr}/>'
                    )

    for s_idx, s in enumerate(series_list):
        if s["type"] == "bar":
            continue
        ax = 1 if s.get("y_axis") == 1 else 0
        axis_attr = ' data-y-axis="1"' if ax == 1 else ""
        color = _chart_color(s, s_idx)
        pts = [(x_center(i), axis_y(float(v), ax)) for i, v in enumerate(s["data"]) if v is not None]
        if s["type"] == "scatter":
            for px, py in pts:
                svg_parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3" fill="{color}"{axis_attr}/>')
            continue
        if len(pts) >= 2:
            d = " ".join(f"{'M' if k == 0 else 'L'}{px:.1f},{py:.1f}" for k, (px, py) in enumerate(pts))
            if s["type"] == "area":
                base_y = axis_y(bounds[ax][0], ax)
                area_d = f"{d} L{pts[-1][0]:.1f},{base_y:.1f} L{pts[0][0]:.1f},{base_y:.1f} Z"
                svg_parts.append(f'<path d="{area_d}" fill="{color}" opacity="0.16"{axis_attr}/>')
            dash = ' stroke-dasharray="4 3"' if s.get("dashed") else ""
            svg_parts.append(f'<path d="{d}" fill="none" stroke="{color}" stroke-width="2"{dash}{axis_attr}/>')
        if len(pts) <= 12:
            for px, py in pts:
                svg_parts.append(f'<circle cx="{px:.1f}" cy="{py:.1f}" r="2.2" fill="{color}"{axis_attr}/>')

    for ref in lines:
        ax = 1 if ref.get("y_axis") == 1 else 0
        axis_attr = ' data-y-axis="1"' if ax == 1 else ""
        ry = axis_y(float(ref["value"]), ax)
        rcolor = _TONE_COLOR.get(ref.get("tone", "neutral"), "var(--muted)")
        dash = ' stroke-dasharray="4 3"' if ref.get("dashed", True) else ""
        svg_parts.append(
            f'<line x1="{ml}" y1="{ry:.1f}" x2="{svg_w - mr}" y2="{ry:.1f}" stroke="{rcolor}" stroke-width="1.3"{dash}{axis_attr}/>'
        )
        ref_lbl = _clean_text(ref.get("label"), 14)
        if ref_lbl:
            ly = max(mt + 9.0, ry - 3.0)
            lx = svg_w - mr - 2
            svg_parts.append(
                f'<text x="{lx:.1f}" y="{ly:.1f}" text-anchor="end" font-size="11" fill="{rcolor}" data-ref-label="1">'
                f'{escape(ref_lbl)}</text>'
            )

    tick_step = max(1, math.ceil(n / 5))
    for i in range(0, n, tick_step):
        tx = x_center(i)
        lbl = x_vals[i] if len(x_vals[i]) <= 8 else x_vals[i][:7] + "…"
        svg_parts.append(f'<text x="{tx:.1f}" y="{svg_h - 6}" text-anchor="middle" font-size="11" fill="var(--muted)">{escape(lbl)}</text>')
    svg_parts.append("</svg>")

    parts: list[str] = ['<div class="fig">']
    parts.append(f'<div class="cap">{escape(spec["caption"])}</div>')
    if view.get("label"):
        parts.append(f'<div class="note">档位：{escape(view["label"])}</div>')
    if kpis:
        kpi_html = "".join(
            f'<div class="stat"><div class="k">{escape(k["label"])}</div>'
            f'<div class="v" style="color:{_TONE_COLOR.get(k.get("tone", "neutral"), "var(--fg)") if k.get("tone", "neutral") != "neutral" else "var(--fg)"}">'
            f'{escape(k["value"])}<span class="u">{escape(k.get("unit", ""))}</span></div></div>'
            for k in kpis[:4]
        )
        parts.append(f'<div class="stats">{kpi_html}</div>')
        if len(kpis) > 4:
            parts.append(f'<div class="note">其余 {len(kpis) - 4} 项指标请在网页端查看</div>')
    if has_right:
        left_tag = spec["y_label"] if "y_label" in spec else spec.get("y_unit", "")
        right_tag = spec["y2_label"] if "y2_label" in spec else spec.get("y2_unit", "")
        if left_tag and spec.get("y_unit") and spec["y_unit"] not in left_tag:
            left_tag = f"{left_tag} ({spec['y_unit']})"
        if right_tag and spec.get("y2_unit") and spec["y2_unit"] not in right_tag:
            right_tag = f"{right_tag} ({spec['y2_unit']})"
        if has_left and (left_tag or right_tag):
            parts.append(
                '<div class="row" style="justify-content:space-between">'
                f'<span class="note">左轴：{escape(left_tag or "数值")}</span>'
                f'<span class="note">右轴：{escape(right_tag or "数值")}</span></div>'
            )
        elif not has_left and right_tag:
            parts.append(
                '<div class="row" style="justify-content:flex-end">'
                f'<span class="note">右轴：{escape(right_tag)}</span></div>'
            )
    parts.append("".join(svg_parts))
    legend_html = "".join(
        f'<span class="note" style="display:inline-flex;align-items:center;gap:4px">'
        f'<i style="display:inline-block;width:8px;height:8px;border-radius:2px;background:{_chart_color(s, i)}"></i>'
        f'{escape(s["name"] + ("（右轴）" if has_left and has_right and s.get("y_axis") == 1 else ""))}</span>'
        for i, s in enumerate(series_list)
    )
    parts.append(f'<div class="row">{legend_html}</div>')
    foot = view["note"] if "note" in view else spec.get("note", "")
    if foot:
        parts.append(f'<div class="result">{escape(foot)}</div>')
    parts.append("</div>")
    return "\n".join(parts)


def _render_table_html(spec: dict[str, Any], view: dict[str, Any]) -> str:
    cols = [c for c in view["columns"] if not c.get("hide_mobile")]
    if not cols:
        cols = view["columns"][:3]
    cols = cols[:4]
    rows = view["rows"]
    shown_rows = rows[:MAX_STATIC_ROWS]
    omitted_cols = len(view["columns"]) - len(cols)
    omitted_rows = max(0, len(rows) - MAX_STATIC_ROWS)

    parts: list[str] = ['<div class="fig">']
    parts.append(f'<div class="cap">{escape(spec["caption"])}</div>')
    if view.get("label"):
        parts.append(f'<div class="note">视图：{escape(view["label"])}</div>')

    header_cells = "".join(
        f'<th style="text-align:{c["align"]};padding:4px 4px;border-bottom:1px solid var(--line);color:var(--muted);font-weight:500;font-size:11px">{escape(c["label"])}</th>'
        for c in cols
    )
    body_rows: list[str] = []
    for r in shown_rows:
        tds: list[str] = []
        for c in cols:
            raw_v = r["cells"].get(c["key"])
            color_style = ""
            if c["type"] == "number" and isinstance(raw_v, (int, float)):
                unit = c.get("unit", "")
                text_v = _fmt_num(raw_v) + (f" {unit}" if unit else "")
                if c.get("red_above") is not None and raw_v >= c["red_above"]:
                    color_style = "color:var(--red);font-weight:500;"
                elif c.get("warn_above") is not None and raw_v >= c["warn_above"]:
                    color_style = "color:var(--hl);font-weight:500;"
            elif c["type"] == "bar" and isinstance(raw_v, list):
                total = sum(float(seg.get("value", 0)) for seg in raw_v)
                text_v = _fmt_num(total)
            else:
                text_v = str(raw_v) if raw_v is not None else "—"
            mono = "font-variant-numeric:tabular-nums;" if c["type"] in ("number", "bar") else ""
            tds.append(
                f'<td style="text-align:{c["align"]};padding:5px 4px;border-bottom:1px solid var(--line);font-size:11.5px;{mono}{color_style}">{escape(text_v)}</td>'
            )
        body_rows.append(f'<tr>{"".join(tds)}</tr>')

    parts.append(
        '<table style="width:100%;border-collapse:collapse;table-layout:fixed">'
        f'<thead><tr>{header_cells}</tr></thead><tbody>{"".join(body_rows)}</tbody></table>'
    )
    if omitted_cols or omitted_rows:
        hints: list[str] = []
        if omitted_cols:
            hints.append(f"其余 {omitted_cols} 列")
        if omitted_rows:
            hints.append(f"其余 {omitted_rows} 行")
        parts.append(f'<div class="note">{"、".join(hints)}请在网页端交互展开筛选排序</div>')
    foot = view["note"] if "note" in view else spec.get("note", "")
    if foot:
        parts.append(f'<div class="result">{escape(foot)}</div>')
    parts.append("</div>")
    return "\n".join(parts)


def render_native_html(spec: dict[str, Any], view_index: int) -> str:
    """Deterministic 320px static HTML fragment for Feishu cards and share PNGs."""
    view = spec["views"][view_index]
    kind = spec["kind"]
    if kind == "flow":
        return _render_flow_html(spec, view)
    if kind == "chart":
        return _render_chart_html(spec, view)
    return _render_table_html(spec, view)
