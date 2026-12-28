"""Zero-dependency single-file HTML generator for 1-minute decision background and delivery review pages."""
from __future__ import annotations

import base64
import hashlib
import html
import json
import re
import time
from pathlib import Path
from typing import Any

from covey.core import look, triage
from covey.core.checkpoint import checkpoint_acceptance, checkpoint_delivery, shows_change
from covey.core.text import COMMAND_TITLES, redact

DECISION_KIND = "decision"
DELIVERY_KIND = "delivery"
CARD_CONTEXT_LIMIT = 120

MAX_INLINE_IMAGE_BYTES = 180 * 1024
MAX_TOTAL_IMAGES_BYTES = 380 * 1024
MAX_EMBEDDED_IMAGES = 6
MAX_DIFF_EXCERPT_CHARS = 12_000
MAX_TURN_EXCERPT_CHARS = 1600

_URL_RE = re.compile(r"^https?://[^\s<>'\"`]+$", re.IGNORECASE)
_RECOMMEND_SUFFIX_RE = re.compile(r"(?:（\s*推荐\s*）|\(\s*(?:推荐|recommended)\s*\))\s*$", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]{1,200})`")
_IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}
_SENSITIVE_IMAGE_RE = re.compile(
    r"(^|/)(\.env(?:[./_-]|$)|\.ssh|\.git|\.codex|credentials\.json|auth\.json|"
    r".*(?:secret|token|credential|password).*)",
    re.IGNORECASE,
)

_CSS = """
:root {
  --bg: #f6f7fb;
  --panel: #ffffff;
  --raised: #f0f2f8;
  --line: #e2e6ef;
  --line2: #cfd6e4;
  --ink: #171a21;
  --read: #2a2f3a;
  --body: #3e4554;
  --muted: #667085;
  --faint: #8a93a6;
  --brand: #4b52e0;
  --brand-soft: rgba(75, 82, 224, 0.09);
  --brand-line: rgba(75, 82, 224, 0.24);
  --ok: #15803d;
  --ok-soft: rgba(21, 128, 61, 0.10);
  --warn: #b45309;
  --warn-soft: rgba(180, 83, 9, 0.11);
  --err: #c81e1e;
  --err-soft: rgba(200, 30, 30, 0.09);
  --info: #1d4ed8;
  --info-soft: rgba(29, 78, 216, 0.09);
  --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  --sans: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Segoe UI", Roboto, sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #07080b;
    --panel: #0c0e13;
    --raised: #12141b;
    --line: #171a21;
    --line2: #232733;
    --ink: #edeef1;
    --read: #d0d3da;
    --body: #b3b7c1;
    --muted: #7a7f8c;
    --faint: #5b6270;
    --brand: #7c83ff;
    --brand-soft: rgba(124, 131, 255, 0.14);
    --brand-line: rgba(124, 131, 255, 0.34);
    --ok: #3dd68c;
    --ok-soft: rgba(61, 214, 140, 0.14);
    --warn: #f5a524;
    --warn-soft: rgba(245, 165, 36, 0.15);
    --err: #f2555a;
    --err-soft: rgba(242, 85, 90, 0.15);
    --info: #4c9aff;
    --info-soft: rgba(76, 154, 255, 0.15);
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; background: var(--bg); color: var(--body); font-family: var(--sans); font-size: 14px; line-height: 1.65; -webkit-text-size-adjust: 100%; }
a { color: var(--brand); text-decoration: none; }
a:hover { text-decoration: underline; }
code, pre, .mono { font-family: var(--mono); }
code { font-size: 12.5px; background: var(--raised); border: 1px solid var(--line); border-radius: 5px; padding: 1px 5px; color: var(--ink); word-break: break-word; }
pre { margin: 8px 0 0; padding: 12px 14px; background: var(--raised); border: 1px solid var(--line); border-radius: 10px; font-size: 12px; line-height: 1.55; overflow-x: auto; color: var(--read); white-space: pre-wrap; word-break: break-word; }
.wrap { max-width: 820px; margin: 0 auto; padding: 20px 16px 40px; }
.band { background: linear-gradient(180deg, var(--brand-soft), transparent 140%), var(--panel); border: 1px solid var(--brand-line); border-radius: 14px; padding: 18px 20px; margin-bottom: 18px; }
.band-top { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-bottom: 8px; }
.pill { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; font-weight: 600; padding: 2px 9px; border-radius: 999px; max-width: 100%; white-space: normal; overflow-wrap: anywhere; word-break: break-word; flex-shrink: 1; line-height: 1.4; background: var(--raised); color: var(--body); border: 1px solid var(--line); }
.pill-brand { background: var(--brand-soft); color: var(--brand); border-color: var(--brand-line); }
.pill-warn { background: var(--warn-soft); color: var(--warn); border-color: transparent; }
.pill-ok { background: var(--ok-soft); color: var(--ok); border-color: transparent; }
.pill-err { background: var(--err-soft); color: var(--err); border-color: transparent; }
.pill-info { background: var(--info-soft); color: var(--info); border-color: transparent; }
.title { margin: 0 0 6px; font-size: 20px; line-height: 1.35; font-weight: 600; color: var(--ink); overflow-wrap: anywhere; }
.lead { margin: 0; font-size: 14px; color: var(--read); overflow-wrap: anywhere; word-break: break-word; }
.meta { display: flex; flex-wrap: wrap; gap: 8px 16px; margin-top: 12px; padding-top: 10px; border-top: 1px solid var(--line); font-size: 12px; color: var(--muted); overflow-wrap: anywhere; }
.meta strong { color: var(--read); font-weight: 500; }
.sec { background: var(--panel); border: 1px solid var(--line); border-radius: 12px; padding: 16px 18px; margin-bottom: 14px; }
.sec-h { display: flex; align-items: center; gap: 9px; margin: 0 0 12px; font-size: 15px; font-weight: 600; color: var(--ink); }
.sec-num { display: inline-flex; align-items: center; justify-content: center; width: 22px; height: 22px; border-radius: 6px; background: var(--brand-soft); color: var(--brand); font-family: var(--mono); font-size: 12px; font-weight: 600; flex-shrink: 0; }
.kv { display: grid; grid-template-columns: 112px 1fr; gap: 8px 12px; margin: 0; }
.kv dt { color: var(--muted); font-size: 12.5px; padding-top: 1px; }
.kv dd { margin: 0; color: var(--read); min-width: 0; overflow-wrap: anywhere; }
.sub-card { border: 1px solid var(--line); background: var(--raised); border-radius: 10px; padding: 12px 14px; margin-top: 10px; }
.sub-card:first-of-type { margin-top: 0; }
.sub-title { font-size: 13.5px; font-weight: 600; color: var(--ink); margin: 0 0 6px; display: flex; align-items: center; flex-wrap: wrap; gap: 6px; }
.p { margin: 0 0 8px; color: var(--read); }
.p:last-child { margin-bottom: 0; }
.muted { color: var(--muted); font-size: 12.5px; }
.rec-box { border: 1px solid var(--brand-line); background: var(--brand-soft); border-radius: 10px; padding: 12px 14px; margin-bottom: 10px; }
.rec-box:last-child { margin-bottom: 0; }
.rec-head { display: flex; align-items: center; gap: 6px 8px; flex-wrap: wrap; font-weight: 600; color: var(--ink); margin-bottom: 4px; min-width: 0; }
.rec-head > * { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
.rec-src { flex-shrink: 1; max-width: 100%; white-space: normal; overflow-wrap: anywhere; }
.rec-q { font-size: 12.5px; font-weight: 500; color: var(--muted); overflow-wrap: anywhere; }
.cost-box { margin-top: 8px; padding: 8px 11px; border-left: 3px solid var(--warn); background: var(--warn-soft); border-radius: 6px; font-size: 13px; color: var(--read); overflow-wrap: anywhere; }
.opt-list { display: flex; flex-direction: column; gap: 8px; margin-top: 8px; }
.opt-row { display: grid; grid-template-columns: 24px minmax(0, 1fr) auto; gap: 6px 10px; align-items: start; padding: 10px 12px; border: 1px solid var(--line); border-radius: 9px; background: var(--panel); }
.opt-row > div { min-width: 0; }
.opt-row.is-rec { border-color: var(--brand-line); background: var(--brand-soft); }
.opt-idx { font-family: var(--mono); font-size: 12px; font-weight: 600; color: var(--muted); padding-top: 2px; }
.opt-label { font-weight: 600; color: var(--ink); overflow-wrap: anywhere; }
.opt-desc { margin-top: 3px; font-size: 13px; color: var(--body); overflow-wrap: anywhere; }
.tbl-wrap { overflow-x: auto; border: 1px solid var(--line); border-radius: 10px; margin-top: 8px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 7px 10px; text-align: left; border-bottom: 1px solid var(--line); vertical-align: top; }
th { background: var(--raised); color: var(--muted); font-weight: 500; white-space: nowrap; }
tr:last-child td { border-bottom: none; }
.add { color: var(--ok); font-family: var(--mono); white-space: nowrap; }
.del { color: var(--err); font-family: var(--mono); white-space: nowrap; }
.list { margin: 0; padding-left: 18px; }
.list li { margin: 4px 0; color: var(--read); }
.cmd-item { border: 1px solid var(--line); border-radius: 9px; padding: 10px 12px; margin-top: 8px; background: var(--raised); }
.cmd-item:first-child { margin-top: 0; }
.cmd-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
.cmd-line { font-family: var(--mono); font-size: 12.5px; color: var(--ink); word-break: break-all; }
.shots-pair { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 10px; }
.shots-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 12px; margin-top: 10px; }
.shot { border: 1px solid var(--line); border-radius: 10px; overflow: hidden; background: var(--raised); }
.shot-cap { padding: 7px 10px; font-size: 12px; color: var(--muted); display: flex; align-items: center; justify-content: space-between; gap: 6px; border-bottom: 1px solid var(--line); }
.shot img { display: block; width: 100%; height: auto; max-height: 420px; object-fit: contain; background: var(--panel); }
.shot-fallback { padding: 14px 12px; font-size: 12.5px; color: var(--muted); }
details { margin-top: 10px; border: 1px solid var(--line); border-radius: 9px; background: var(--raised); padding: 8px 12px; }
summary { cursor: pointer; font-size: 13px; font-weight: 500; color: var(--ink); }
.foot { margin-top: 20px; text-align: center; font-size: 12px; color: var(--faint); }
@media (max-width: 640px) {
  .wrap { padding: 12px 10px 28px; }
  .band, .sec { padding: 14px 13px; border-radius: 10px; }
  .title { font-size: 17px; }
  .kv { grid-template-columns: 1fr; gap: 3px; }
  .kv dt { margin-top: 6px; }
  .opt-row { grid-template-columns: 20px minmax(0, 1fr); }
  .opt-badge { grid-column: 2; justify-self: start; }
  .opt-badge:empty { display: none; }
  .shots-pair { grid-template-columns: 1fr; }
}
""".strip()


def esc(value: Any) -> str:
    """Escape arbitrary text for safe HTML interpolation."""
    return html.escape(str(value or ""), quote=True)


def safe_url(raw: Any) -> str:
    """Return ``raw`` only when it is a clean http(s) URL; empty string otherwise."""
    text = str(raw or "").strip()
    if not text or len(text) > 2000 or not _URL_RE.match(text):
        return ""
    return text


def render_text_blocks(text: Any) -> str:
    """Render plain text into escaped HTML paragraphs with lightweight inline-code styling."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not raw:
        return ""
    paragraphs = [part.strip() for part in re.split(r"\n{2,}", raw) if part.strip()]
    out = []
    for para in paragraphs:
        lines = []
        for line in para.split("\n"):
            escaped = esc(line)
            escaped = _INLINE_CODE_RE.sub(lambda m: "<code>" + m.group(1) + "</code>", escaped)
            lines.append(escaped)
        out.append('<p class="p">' + "<br>".join(lines) + "</p>")
    return "".join(out)


def _format_time(ts: Any) -> str:
    if isinstance(ts, (int, float)) and ts > 0:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))
    text = str(ts or "").strip()
    return text[:19].replace("T", " ") if text else time.strftime("%Y-%m-%d %H:%M", time.localtime())


def _format_size(size: int) -> str:
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    return f"{max(1, round(size / 1024))} KB"


def _clean_text(value: Any, limit: int = 0) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if limit > 0 and len(text) > limit:
        return text[: max(1, limit - 1)].rstrip() + "…"
    return text


def _base_html(*, title: str, badge: str, badge_cls: str, headline: str, lead: str,
               meta_items: list[tuple[str, str]], sections_html: str, footer_note: str) -> str:
    meta_html = ""
    if meta_items:
        parts = [f"<span>{esc(k)}：<strong>{esc(v)}</strong></span>" for k, v in meta_items if v]
        if parts:
            meta_html = '<div class="meta">' + "".join(parts) + "</div>"
    lead_html = f'<p class="lead">{esc(lead)}</p>' if lead else ""
    return (
        "<!doctype html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
        f"<title>{esc(title)}</title>\n"
        f"<style>{_CSS}</style>\n"
        "</head>\n"
        "<body>\n"
        '<main class="wrap">\n'
        '  <header class="band">\n'
        '    <div class="band-top">\n'
        f'      <span class="pill {esc(badge_cls)}">{esc(badge)}</span>\n'
        '      <span class="pill">1 分钟速览</span>\n'
        "    </div>\n"
        f'    <h1 class="title">{esc(headline)}</h1>\n'
        f"    {lead_html}\n"
        f"    {meta_html}\n"
        "  </header>\n"
        f"{sections_html}\n"
        f'  <footer class="foot">{esc(footer_note)}</footer>\n'
        "</main>\n"
        "</body>\n"
        "</html>\n"
    )


def _is_recommended_label(label: str) -> bool:
    return bool(_RECOMMEND_SUFFIX_RE.search(str(label or "").strip()))


def _strip_recommend_suffix(label: str) -> str:
    return _RECOMMEND_SUFFIX_RE.sub("", str(label or "").strip()).strip()


def should_build_decision_page(record: dict) -> bool:
    """Whether ``record`` is a complex or escalated decision warranting a 1-minute decision background page."""
    if not isinstance(record, dict):
        return False
    questions = [q for q in record.get("questions") or () if isinstance(q, dict)]
    if not questions:
        return False
    if record.get("origin") == "project_ask":
        return True
    if triage.state(record) == triage.ESCALATED or isinstance(record.get("steward"), dict):
        return True
    if isinstance(record.get("summary"), str) and record["summary"].strip():
        return True
    if record.get("source_topics"):
        return True
    if len(questions) >= 2:
        return True
    for q in questions:
        for key in ("background", "evidence", "cost"):
            val = q.get(key)
            if isinstance(val, str) and val.strip():
                return True
        ctx_raw = str(q.get("context") or "").strip()
        if len(ctx_raw) > CARD_CONTEXT_LIMIT or "\n" in ctx_raw:
            return True
        options = [o for o in q.get("options") or () if isinstance(o, dict)]
        desc_len = sum(len(str(o.get("description") or "").strip()) for o in options)
        if len(options) >= 2 and desc_len > CARD_CONTEXT_LIMIT:
            return True
    return False


def decision_page_digest(record: dict, *, topic_label: str = "", topic_title: str = "",
                         project_name: str = "", source_topics: tuple = (), turn_excerpt: str = "") -> str:
    """Stable short digest of the inputs that render a decision background page."""
    found = triage.of(record)
    payload = {
        "token": record.get("token"),
        "origin": record.get("origin"),
        "summary": record.get("summary"),
        "questions": record.get("questions"),
        "blocking": record.get("blocking"),
        "triage": {
            k: found.get(k)
            for k in ("state", "by", "why", "context", "background", "evidence", "recommend", "if_not", "cost")
        },
        "steward": record.get("steward"),
        "topic_label": topic_label,
        "topic_title": topic_title,
        "project_name": project_name,
        "source_topics": list(source_topics),
        "turn_excerpt": turn_excerpt[:MAX_TURN_EXCERPT_CHARS],
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def build_decision_brief(record: dict, *, topic_label: str = "", topic_title: str = "",
                         project_name: str = "", source_topics: tuple = (), turn_excerpt: str = "") -> dict:
    """Extract the four structured decision sections from a question record without truncating at 120 chars."""
    questions = [q for q in record.get("questions") or () if isinstance(q, dict)]
    tri = triage.of(record)
    steward = record.get("steward") if isinstance(record.get("steward"), dict) else {}
    origin = str(record.get("origin") or "")
    escalated = triage.state(record) == triage.ESCALATED

    if steward:
        asker_role = str(steward.get("name") or "幕僚长")
    elif origin == "project_ask":
        asker_role = "负责人"
    elif escalated:
        asker_role = "负责人转交"
    else:
        asker_role = topic_label or "话题"

    first_q = questions[0] if questions else {}
    headline_title = _clean_text(first_q.get("header") or first_q.get("question") or "待拍板决策", 80)
    if len(questions) > 1:
        headline_title = f"{headline_title}（共 {len(questions)} 项决策）"

    summary_text = _clean_text(record.get("summary"), 2000)
    triage_context = _clean_text(tri.get("context") or tri.get("background"), 2000)
    triage_background = _clean_text(tri.get("background"), 2000)
    triage_evidence = _clean_text(tri.get("evidence"), 2000)
    triage_why = _clean_text(tri.get("why"), 1000)
    triage_recommend = _clean_text(tri.get("recommend"), 400)
    triage_if_not = _clean_text(tri.get("if_not") or tri.get("cost"), 1000)
    triage_cost = _clean_text(tri.get("cost"), 1000)

    question_blocks = []
    recommendations = []

    # Map normalized option labels across questions so a card-wide triage.recommend never leaks across duplicate names.
    norm_to_qids: dict[str, set[str]] = {}
    for idx, q in enumerate(questions, 1):
        qid = str(q.get("id") or f"q{idx}")
        for opt in q.get("options") or ():
            if not isinstance(opt, dict):
                continue
            norm = _strip_recommend_suffix(_clean_text(opt.get("label"), 200))
            if norm:
                norm_to_qids.setdefault(norm, set()).add(qid)

    triage_norm = _strip_recommend_suffix(triage_recommend) if triage_recommend else ""
    triage_matches = norm_to_qids.get(triage_norm, set()) if triage_norm else set()
    lead_role = str(steward.get("name") or "负责人")
    # Bind card-wide triage.recommend to a specific question only when it uniquely matches exactly one question.
    triage_bound_qid = next(iter(triage_matches)) if len(triage_matches) == 1 else ""
    if triage_recommend and not triage_bound_qid:
        recommendations.append({
            "question_id": "",
            "question_index": 0,
            "source": f"{lead_role}总建议",
            "source_badge": f"{lead_role}总建议",
            "question_header": "",
            "source_kind": "lead_overall",
            "question": "",
            "label": triage_recommend,
            "reason": triage_context,
            "cost": triage_if_not,
            "conflicts_with": "",
        })

    def _join_distinct(first: str, second: str) -> str:
        if first and second and first != second:
            return f"{first}；{second}"
        return first or second

    for idx, q in enumerate(questions, 1):
        qid = str(q.get("id") or f"q{idx}")
        header = _clean_text(q.get("header"), 80)
        q_text = _clean_text(q.get("question"), 3000)
        bg = _clean_text(q.get("background"), 3000)
        ctx_text = _clean_text(q.get("context"), 3000)
        ev = _clean_text(q.get("evidence"), 3000)
        cost = _clean_text(q.get("cost"), 1500)
        q_recommend = _clean_text(q.get("recommend"), 400)
        q_rec_norm = _strip_recommend_suffix(q_recommend) if q_recommend else ""
        multiple = bool(q.get("multiple") or q.get("multiSelect"))

        parsed_opts = []
        origin_indices: list[int] = []
        triage_index: int | None = None
        for opt_idx, opt in enumerate(q.get("options") or (), 1):
            if not isinstance(opt, dict):
                continue
            label = _clean_text(opt.get("label"), 200)
            desc = _clean_text(opt.get("description"), 2000)
            opt_norm = _strip_recommend_suffix(label)
            by_origin = _is_recommended_label(label) or (bool(q_rec_norm) and opt_norm == q_rec_norm)
            by_triage = bool(triage_bound_qid) and qid == triage_bound_qid and opt_norm == triage_norm
            pos = len(parsed_opts)
            if by_origin:
                origin_indices.append(pos)
            if by_triage and triage_index is None:
                triage_index = pos
            parsed_opts.append({
                "index": opt_idx,
                "label": label,
                "desc": desc,
                "norm": opt_norm,
                "by_origin": by_origin,
                "by_triage": by_triage,
            })

        primary_origin_idx = origin_indices[0] if origin_indices else None
        lead_conflicts_origin = (
            not multiple
            and primary_origin_idx is not None
            and triage_index is not None
            and triage_index != primary_origin_idx
        )
        origin_rec_label = parsed_opts[primary_origin_idx]["label"] if primary_origin_idx is not None else ""

        options_out = []
        seen_rec_keys: set[tuple[str, str, str]] = set()
        q_label_short = header or f"第 {idx} 题"
        for pos, item in enumerate(parsed_opts):
            by_origin = item["by_origin"]
            by_triage = item["by_triage"]
            if multiple:
                is_rec = by_origin or by_triage
                alt_opinion = None
            else:
                if primary_origin_idx is not None:
                    is_rec = pos == primary_origin_idx
                    if lead_conflicts_origin and pos == triage_index:
                        alt_opinion = {
                            "source": f"{lead_role}意见",
                            "reason": triage_context,
                            "cost": triage_if_not,
                        }
                    else:
                        alt_opinion = None
                else:
                    is_rec = pos == triage_index
                    alt_opinion = None

            rec_source_tag = ""
            if is_rec:
                if by_origin and by_triage:
                    rec_source_tag = f"{lead_role}与原题一致推荐"
                elif by_triage and not by_origin:
                    rec_source_tag = f"{lead_role}推荐"
                else:
                    rec_source_tag = "原题推荐" if lead_conflicts_origin else "推荐"

            options_out.append({
                "index": item["index"],
                "label": item["label"],
                "description": item["desc"],
                "recommended": is_rec,
                "recommend_source": rec_source_tag,
                **({"alt_opinion": alt_opinion} if alt_opinion else {}),
            })

            opt_norm = item["norm"]
            if not opt_norm:
                continue
            if is_rec and by_origin and by_triage:
                key = (qid, opt_norm, "aligned")
                if key not in seen_rec_keys:
                    seen_rec_keys.add(key)
                    recommendations.append({
                        "question_id": qid,
                        "question_index": idx,
                        "source": f"{q_label_short}（{lead_role}一致推荐）",
                        "source_badge": f"{lead_role}一致推荐",
                        "question_header": q_label_short,
                        "source_kind": "aligned",
                        "question": q_text,
                        "label": item["label"],
                        "reason": _join_distinct(item["desc"], triage_context),
                        "cost": _join_distinct(triage_if_not, cost),
                        "conflicts_with": "",
                    })
            elif is_rec and by_origin:
                key = (qid, opt_norm, "origin")
                if key not in seen_rec_keys:
                    seen_rec_keys.add(key)
                    recommendations.append({
                        "question_id": qid,
                        "question_index": idx,
                        "source": f"{q_label_short} · 原题推荐" if lead_conflicts_origin else q_label_short,
                        "source_badge": "原题推荐" if lead_conflicts_origin else "推荐",
                        "question_header": q_label_short,
                        "source_kind": "origin",
                        "question": q_text,
                        "label": item["label"],
                        "reason": item["desc"],
                        "cost": cost,
                        "conflicts_with": "",
                    })
            elif is_rec and by_triage:
                key = (qid, opt_norm, "lead")
                if key not in seen_rec_keys:
                    seen_rec_keys.add(key)
                    recommendations.append({
                        "question_id": qid,
                        "question_index": idx,
                        "source": f"{lead_role} · {q_label_short}",
                        "source_badge": f"{lead_role}推荐",
                        "question_header": q_label_short,
                        "source_kind": "lead",
                        "question": q_text,
                        "label": item["label"],
                        "reason": triage_context or item["desc"],
                        "cost": triage_if_not,
                        "conflicts_with": "",
                    })
            elif alt_opinion is not None:
                key = (qid, opt_norm, "lead")
                if key not in seen_rec_keys:
                    seen_rec_keys.add(key)
                    recommendations.append({
                        "question_id": qid,
                        "question_index": idx,
                        "source": f"{lead_role}转交意见 · {q_label_short}",
                        "source_badge": f"{lead_role}转交意见",
                        "question_header": q_label_short,
                        "source_kind": "lead",
                        "question": q_text,
                        "label": item["label"],
                        "reason": triage_context or item["desc"],
                        "cost": triage_if_not,
                        "conflicts_with": origin_rec_label,
                    })

        question_blocks.append({
            "id": qid,
            "index": idx,
            "header": header,
            "question": q_text,
            "background": bg,
            "context": ctx_text,
            "evidence": ev,
            "cost": cost,
            "multiple": multiple,
            "origin_recommended_label": origin_rec_label,
            "has_lead_conflict": lead_conflicts_origin,
            "options": options_out,
        })

    sources_out = []
    for src in source_topics or ():
        if isinstance(src, dict):
            num = src.get("number")
            label = f"T{num}" if isinstance(num, int) and num > 0 else str(src.get("label") or src.get("topic_key") or "")
            title = _clean_text(src.get("title"), 100)
            if label or title:
                sources_out.append({"label": label, "title": title})
        elif isinstance(src, str) and src.strip():
            sources_out.append({"label": src.strip(), "title": ""})

    return {
        "kind": DECISION_KIND,
        "token": str(record.get("token") or ""),
        "job_id": str(record.get("job_id") or ""),
        "topic_label": _clean_text(topic_label, 40),
        "topic_title": _clean_text(topic_title, 120),
        "project_name": _clean_text(project_name or steward.get("project_name"), 120),
        "asker_role": asker_role,
        "risk": _clean_text(steward.get("risk"), 120),
        "blocking": bool(record.get("blocking")),
        "asked_at": _format_time(record.get("created_at")),
        "headline": headline_title,
        "summary": summary_text,
        "triage_why": triage_why,
        "triage_context": triage_context,
        "triage_background": triage_background,
        "triage_evidence": triage_evidence,
        "triage_recommend": triage_recommend,
        "triage_if_not": triage_if_not,
        "triage_cost": triage_cost,
        "source_topics": sources_out,
        "turn_excerpt": _clean_text(turn_excerpt, MAX_TURN_EXCERPT_CHARS),
        "questions": question_blocks,
        "recommendations": recommendations,
    }


def render_decision_page(brief: dict) -> str:
    """Render a self-contained single-file 1-minute decision background HTML page."""
    questions = brief.get("questions") or []
    lead = brief.get("summary") or brief.get("triage_why") or "以下为完整决策背景、证据与各选项真实影响，请阅后回到飞书问题卡或网页工作台提交。"
    meta_items = [
        ("来源", " · ".join(p for p in (brief.get("project_name"), brief.get("topic_label"), brief.get("topic_title")) if p)),
        ("发起方", brief.get("asker_role") or ""),
        ("状态", look.word("waiting") + ("（回答后继续）" if brief.get("blocking") else "（本轮已停，待你定）")),
        ("生成时间", brief.get("asked_at") or ""),
    ]
    if brief.get("risk"):
        meta_items.append(("风险级别", brief["risk"]))

    # Section 1: 现状与已查事实 / 证据
    s1_parts = []
    if brief.get("summary"):
        s1_parts.append('<div class="sub-card"><div class="sub-title">整体背景</div>' + render_text_blocks(brief["summary"]) + "</div>")
    if brief.get("triage_context"):
        s1_parts.append('<div class="sub-card"><div class="sub-title">转交补充背景</div>' + render_text_blocks(brief["triage_context"]) + "</div>")
    if brief.get("triage_background") and brief["triage_background"] != brief.get("triage_context"):
        s1_parts.append('<div class="sub-card"><div class="sub-title">转交前因背景</div>' + render_text_blocks(brief["triage_background"]) + "</div>")
    if brief.get("triage_evidence"):
        s1_parts.append('<div class="sub-card"><div class="sub-title">负责人已查证据</div>' + render_text_blocks(brief["triage_evidence"]) + "</div>")
    if brief.get("source_topics"):
        chips = "".join(
            f'<span class="pill">{esc(s["label"] + (" · " + s["title"] if s.get("title") else ""))}</span>'
            for s in brief["source_topics"]
        )
        s1_parts.append('<div class="sub-card"><div class="sub-title">相关来源话题</div><div class="band-top">' + chips + "</div></div>")
    for q in questions:
        fact_rows = []
        if q.get("background"):
            fact_rows.append(f"<dt>前因与现状</dt><dd>{render_text_blocks(q['background'])}</dd>")
        if q.get("context") and q.get("context") != q.get("background"):
            fact_rows.append(f"<dt>补充上下文</dt><dd>{render_text_blocks(q['context'])}</dd>")
        if q.get("evidence"):
            fact_rows.append(f"<dt>已查事实/证据</dt><dd>{render_text_blocks(q['evidence'])}</dd>")
        if fact_rows:
            q_label = f"第 {q['index']} 题" + (f" · {q['header']}" if q.get("header") else "")
            s1_parts.append(
                f'<div class="sub-card"><div class="sub-title">{esc(q_label)}</div>'
                f'<dl class="kv">{"".join(fact_rows)}</dl></div>'
            )
    if brief.get("turn_excerpt"):
        s1_parts.append(
            "<details><summary>展开提问前本轮正文摘录</summary>"
            f'<div style="margin-top:8px">{render_text_blocks(brief["turn_excerpt"])}</div></details>'
        )
    if not s1_parts:
        s1_parts.append('<p class="muted">本问题未附带额外背景与证据字段，请结合下方题目与选项影响判断。</p>')

    # Section 2: 为什么卡在这里
    s2_parts = []
    if brief.get("triage_why"):
        s2_parts.append(
            '<div class="cost-box"><strong>升级 / 请示原因：</strong>' + esc(brief["triage_why"]) + "</div>"
        )
    for q in questions:
        tag = "多选" if q.get("multiple") else ("单选" if q.get("options") else "自由回答")
        q_label = (f"{q['index']}/{len(questions)} · " if len(questions) > 1 else "") + (q.get("header") or "待拍板问题")
        s2_parts.append(
            f'<div class="sub-card"><div class="sub-title">{esc(q_label)}'
            f'<span class="pill">{esc(tag)}</span></div>'
            f'{render_text_blocks(q.get("question"))}</div>'
        )

    # Section 3: 各选项真实影响与不选推荐的代价
    s3_parts = []
    for q in questions:
        q_head = (f"{q['index']}/{len(questions)} · " if len(questions) > 1 else "") + (q.get("header") or "选项对比")
        opts = q.get("options") or []
        if opts:
            rows = []
            for o in opts:
                alt = o.get("alt_opinion") if isinstance(o.get("alt_opinion"), dict) else None
                if o.get("recommended"):
                    rec_badge = '<span class="pill pill-brand">推荐</span>'
                    cls = "opt-row is-rec"
                elif alt:
                    rec_badge = f'<span class="pill pill-info">{esc(alt.get("source") or "负责人意见")}</span>'
                    cls = "opt-row"
                else:
                    rec_badge = ""
                    cls = "opt-row"
                desc_html = f'<div class="opt-desc">{render_text_blocks(o["description"])}</div>' if o.get("description") else '<div class="opt-desc muted">未填额外影响说明</div>'
                alt_html = ""
                if alt:
                    alt_bits = []
                    if alt.get("reason"):
                        alt_bits.append(esc(alt["reason"]))
                    if alt.get("cost"):
                        alt_bits.append("不采纳后果：" + esc(alt["cost"]))
                    alt_body = "；".join(alt_bits) if alt_bits else "转交时建议优先考虑此项"
                    alt_html = (
                        f'<div class="cost-box"><strong>{esc(alt.get("source") or "负责人意见")}'
                        f'（与原题默认推荐不同）：</strong>{alt_body}</div>'
                    )
                rows.append(
                    f'<div class="{cls}">'
                    f'<div class="opt-idx">{o["index"]}.</div>'
                    f'<div><div class="opt-label">{esc(o["label"])}</div>{desc_html}{alt_html}</div>'
                    f'<div class="opt-badge">{rec_badge}</div>'
                    "</div>"
                )
            inner = '<div class="opt-list">' + "".join(rows) + "</div>"
        else:
            inner = '<p class="muted">本题无预设选项，需你直接给出意见或要求。</p>'
        cost_html = ""
        if q.get("cost"):
            if q.get("has_lead_conflict") and q.get("origin_recommended_label"):
                cost_label = f"不选原题推荐（{q['origin_recommended_label']}）的代价："
            else:
                cost_label = "不选推荐的代价："
            cost_html = f'<div class="cost-box"><strong>{esc(cost_label)}</strong>{esc(q["cost"])}</div>'
        s3_parts.append(f'<div class="sub-card"><div class="sub-title">{esc(q_head)}</div>{inner}{cost_html}</div>')
    if brief.get("triage_if_not"):
        s3_parts.append(
            '<div class="cost-box"><strong>不采纳转交建议的代价：</strong>' + esc(brief["triage_if_not"]) + "</div>"
        )
    if brief.get("triage_cost") and brief["triage_cost"] != brief.get("triage_if_not"):
        s3_parts.append(
            '<div class="cost-box"><strong>补充风险与代价：</strong>' + esc(brief["triage_cost"]) + "</div>"
        )

    # Section 4: 推荐选项与理由
    s4_parts = []
    recs = brief.get("recommendations") or []
    if recs:
        for rec in recs:
            is_conflict_lead = rec.get("source_kind") == "lead" and bool(rec.get("conflicts_with"))
            pill_cls = "pill pill-info rec-src" if is_conflict_lead else "pill pill-brand rec-src"
            badge_text = rec.get("source_badge") or rec.get("source") or ""
            src_pill = f'<span class="{pill_cls}">{esc(badge_text)}</span>' if badge_text else ""
            q_head_span = f'<span class="rec-q">{esc(rec["question_header"])}</span>' if rec.get("question_header") else ""
            conflict_note = (
                f'<span class="muted">（与原题默认推荐「{esc(rec["conflicts_with"])}」不同）</span>'
                if is_conflict_lead else ""
            )
            reason_html = render_text_blocks(rec.get("reason")) if rec.get("reason") else '<p class="muted">未另写推荐理由，见上方选项说明。</p>'
            cost_prefix = "不采纳此意见的代价：" if is_conflict_lead else "不选它的代价："
            cost_html = (
                f'<div class="cost-box"><strong>{cost_prefix}</strong>' + esc(rec["cost"]) + "</div>"
                if rec.get("cost") else ""
            )
            s4_parts.append(
                '<div class="rec-box">'
                f'<div class="rec-head">{src_pill}{q_head_span}<span>{esc(rec["label"])}</span>{conflict_note}</div>'
                f"{reason_html}{cost_html}"
                "</div>"
            )
    else:
        s4_parts.append('<p class="muted">发起方未标明默认推荐选项，请结合上方各选项影响自行拍板。</p>')
    s4_parts.append('<p class="muted" style="margin-top:10px">操作提示：本页为只读决策参考，请回到飞书问题卡或网页工作台点击选项或填写补充说明提交。</p>')

    sections_html = (
        '  <section class="sec"><h2 class="sec-h"><span class="sec-num">1</span>现状与已查事实 / 证据</h2>' + "".join(s1_parts) + "</section>\n"
        '  <section class="sec"><h2 class="sec-h"><span class="sec-num">2</span>为什么卡在这里</h2>' + "".join(s2_parts) + "</section>\n"
        '  <section class="sec"><h2 class="sec-h"><span class="sec-num">3</span>各选项真实影响与不选推荐的代价</h2>' + "".join(s3_parts) + "</section>\n"
        '  <section class="sec"><h2 class="sec-h"><span class="sec-num">4</span>推荐选项与理由</h2>' + "".join(s4_parts) + "</section>\n"
    )
    return _base_html(
        title=f"1 分钟决策背景 · {brief.get('headline') or '待拍板'}",
        badge="决策背景页",
        badge_cls="pill-warn",
        headline=brief.get("headline") or "待拍板决策",
        lead=lead,
        meta_items=meta_items,
        sections_html=sections_html,
        footer_note="Covey · 零依赖单文件静态页（只读快照，无外网依赖）",
    )


_UI_EXTENSIONS = frozenset({".tsx", ".jsx", ".css", ".scss", ".less", ".html", ".htm", ".vue", ".svelte"})
_UI_PATH_TOKENS = ("/cards/", "/client/", "/components/", "/styles/", "/pages/", "/ui/", "cards/", "client/")
_DOC_EXTENSIONS = frozenset({".md", ".markdown", ".txt", ".rst", ".adoc"})
_VERIFY_CMD_RE = re.compile(
    r"(?:\b(?:pytest|unittest|test_map\.py|refinement_gate\.py|review_preflight\.py|code_map\.py|"
    r"pyflakes|flake8|ruff|mypy|vitest|jest|tsc|eslint|go\s+test|bash\s+-n)\b|"
    r"\b(?:npm|pnpm|yarn)\s+(?:(?:--prefix\s+\S+|-[A-Za-z]+\s+\S+)\s+)*(?:run\s+)?(?:test(?::[a-z0-9_:-]+)?|lint|build(?::[a-z0-9_:-]+)?|type:?check(?::[a-z0-9_:-]+)?|check)\b|"
    r"\b(?:cargo\s+(?:test|check|clippy)|make\s+(?:test|check|lint)|node\s+(?:(?:--[a-z-]+(?:\s+\S+)?)\s+)*--test)\b)",
    re.IGNORECASE,
)
_UNESCAPE_TRACE_RE = re.compile(r"\\([`*_\[\]\\])")
_ENDED_STEP_STATUSES = frozenset({"done", "error", "failed", "stopped", "ok", "completed", "success"})
_LIVE_STEP_STATUSES = frozenset({"running", "pending", "queued", "in_progress"})
_FAILED_STEP_STATUSES = frozenset({"error", "failed", "stopped"})
_BEFORE_HINT_RE = re.compile(r"(?:改前|修改前|修复前|原图|旧版|before|prev|old)", re.IGNORECASE)
_AFTER_HINT_RE = re.compile(r"(?:改后|修改后|修复后|现图|新版|after|new|fixed)", re.IGNORECASE)


def _is_ui_path(path_str: str) -> bool:
    low = str(path_str or "").replace("\\", "/").lower()
    if Path(low).suffix in _UI_EXTENSIONS:
        return True
    return any(tok in low for tok in _UI_PATH_TOKENS)


def _is_doc_path(path_str: str) -> bool:
    low = str(path_str or "").replace("\\", "/").lower()
    return Path(low).suffix in _DOC_EXTENSIONS


def is_substantive_delivery(record: dict, cp: dict, diff_data: dict | None = None,
                            images: list[dict] | None = None) -> tuple[bool, str]:
    """Judge whether a finished turn has substantive code or UI changes (skip pure chat, Q&A, small doc edits).

    Returns ``(should_build, category)`` where ``category`` is ``"ui"``, ``"code"``, or ``""``.
    """
    if not isinstance(record, dict):
        return False, ""
    if record.get("status") not in {"done", "continued", "waiting_user"}:
        return False, ""
    cp = cp if isinstance(cp, dict) else {}
    diff_files = [f for f in (diff_data or {}).get("files") or () if isinstance(f, dict) and f.get("path")]
    delivery = checkpoint_delivery(cp)
    acceptance = checkpoint_acceptance(cp)
    has_commit = shows_change(delivery, False)

    if acceptance:
        return True, "ui"
    if any(_is_ui_path(f.get("path") or "") for f in diff_files):
        return True, "ui"
    if images and (diff_files or has_commit):
        return True, "ui"

    non_doc_files = [f for f in diff_files if not _is_doc_path(f.get("path") or "")]
    if non_doc_files:
        return True, "code"

    if has_commit:
        if diff_files:
            total_lines = sum(int(f.get("additions") or 0) + int(f.get("deletions") or 0) for f in diff_files)
            if len(diff_files) <= 2 and total_lines <= 40 and all(_is_doc_path(f.get("path") or "") for f in diff_files):
                return False, ""
        return True, "code"

    # Pure small doc edits without commit or acceptance stay quiet.
    return False, ""


def _unescape_trace_detail(raw: Any) -> str:
    """Undo safe_text display escaping (e.g. ``\\_`` and HTML entities) while preserving redaction."""
    text = str(raw or "").strip()
    if not text:
        return ""
    text = _UNESCAPE_TRACE_RE.sub(r"\1", text)
    text = html.unescape(text)
    return redact(text).strip()


def _parse_exit_code(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    raw = str(value).strip()
    if raw and (raw.isdigit() or (raw.startswith("-") and raw[1:].isdigit())):
        return int(raw)
    return None


def extract_trace_verifications(trace_data: dict | None, limit: int = 12) -> list[dict]:
    """Extract real verification/test/build/gate command events from a ToolTrace tree by exit code and end state.

    Ignores progress notes and non-command tool steps, reverses ``safe_text`` display escaping before matching
    while keeping redaction intact, and marks unfinished or exit-code-less commands as ``unconfirmed`` instead
    of claiming execution success.
    """
    if not isinstance(trace_data, dict):
        return []
    found = []
    seen = set()
    visited: set[int] = set()

    def walk(node: Any) -> None:
        if not isinstance(node, dict) or id(node) in visited or len(found) >= limit:
            return
        visited.add(id(node))
        steps = node.get("steps")
        items = steps.values() if isinstance(steps, dict) else (steps if isinstance(steps, list) else ())
        for step in items:
            if not isinstance(step, dict):
                continue
            status_raw = str(step.get("status") or "").strip().lower()
            if status_raw == "note":
                continue
            title = str(step.get("title") or "").strip()
            explicit_cmd = str(step.get("command") or step.get("cmd") or "").strip()
            # In real ToolTrace snapshots, command steps always carry a title in COMMAND_TITLES.
            # Non-command steps (进展说明 / 读取文件 / 编辑文件 / 子任务 / etc.) are excluded even if text mentions pytest.
            if title:
                if title not in COMMAND_TITLES and not explicit_cmd:
                    continue
            elif not explicit_cmd:
                continue

            candidate = redact(explicit_cmd).strip() if explicit_cmd else _unescape_trace_detail(step.get("detail"))
            if not candidate or not _VERIFY_CMD_RE.search(candidate):
                continue

            exit_code = _parse_exit_code(step.get("exit_code"))
            key = (candidate[:200], status_raw, str(exit_code))
            if key in seen:
                continue
            seen.add(key)

            ended = (
                status_raw not in _LIVE_STEP_STATUSES
                and (
                    step.get("ended") is not None
                    or step.get("ended_at") is not None
                    or status_raw in _ENDED_STEP_STATUSES
                )
            )
            if not ended:
                verdict, ok, status_label = "unconfirmed", None, "未确认（未结束）"
            elif exit_code is not None:
                if exit_code == 0 and status_raw not in _FAILED_STEP_STATUSES:
                    verdict, ok, status_label = "passed", True, "通过（退出码 0）"
                else:
                    verdict, ok, status_label = "failed", False, f"未通过（退出码 {exit_code}）"
            elif status_raw in _FAILED_STEP_STATUSES:
                verdict, ok, status_label = "failed", False, "未通过（出错）"
            else:
                verdict, ok, status_label = "unconfirmed", None, "未确认（缺退出码）"

            duration = step.get("duration") if step.get("duration") is not None else (
                step.get("seconds") if step.get("seconds") is not None else step.get("elapsed")
            )
            dur_text = ""
            if isinstance(duration, (int, float)) and not isinstance(duration, bool) and duration >= 0:
                dur_text = f"{duration:.1f}s" if duration < 60 else f"{int(duration // 60)}m{int(duration % 60)}s"
            output = _clean_text(redact(step.get("output") or step.get("result") or step.get("error") or ""), 400)
            found.append({
                "command": _clean_text(candidate, 240),
                "verdict": verdict,
                "status_label": status_label,
                "ok": ok,
                "exit_code": exit_code,
                "duration": dur_text,
                "output": output,
            })
            if len(found) >= limit:
                return

        for child_key in ("children", "agents"):
            branch = node.get(child_key)
            sub_nodes = branch.values() if isinstance(branch, dict) else (branch if isinstance(branch, list) else ())
            for sub in sub_nodes:
                if len(found) >= limit:
                    return
                walk(sub)

    walk(trace_data)
    return found


def _read_inline_image(path_str: str, remaining_budget: int) -> tuple[str, int, str]:
    """Read a local image into a safe data URI within size limits. Returns ``(data_uri, used_bytes, note)``."""
    raw = str(path_str or "").strip()
    if not raw or _SENSITIVE_IMAGE_RE.search(raw.replace("\\", "/")):
        return "", 0, "路径已跳过"
    try:
        path = Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        return "", 0, "路径不可解析"
    if not path.is_file():
        return "", 0, "文件不存在"
    mime = _IMAGE_MIMES.get(path.suffix.lower())
    if not mime:
        return "", 0, "非支持图片格式"
    try:
        size = path.stat().st_size
    except OSError:
        return "", 0, "无法读取大小"
    if size <= 0:
        return "", 0, "空文件"
    if size > MAX_INLINE_IMAGE_BYTES or size > remaining_budget:
        return "", 0, f"图片较大（{_format_size(size)}），保留本地路径供查看"
    try:
        data = path.read_bytes()
    except OSError:
        return "", 0, "读取出错"
    b64 = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{b64}", size, _format_size(size)


def classify_screenshots(raw_images: list[dict], *, embed: bool = True) -> dict:
    """Group UI screenshots into before/after pairs and standalone gallery items with bounded base64 embedding."""
    before_list, after_list, gallery = [], [], []
    budget = MAX_TOTAL_IMAGES_BYTES
    seen_paths = set()
    for item in raw_images or ():
        if len(seen_paths) >= MAX_EMBEDDED_IMAGES:
            break
        if isinstance(item, str):
            path_str, note, role = item, "", ""
        elif isinstance(item, dict):
            path_str = str(item.get("path") or "").strip()
            note = _clean_text(item.get("note") or item.get("caption") or "", 160)
            role = str(item.get("role") or item.get("stage") or "").strip().lower()
        else:
            continue
        if not path_str or path_str in seen_paths:
            continue
        seen_paths.add(path_str)
        name = Path(path_str).name or path_str
        if embed:
            uri, used, info = _read_inline_image(path_str, budget)
            budget = max(0, budget - used)
        else:
            uri, info = "", ""
        entry = {"path": path_str, "name": name, "note": note, "data_uri": uri, "info": info}
        hint = f"{role} {note} {name}"
        if role == "before" or (not role and _BEFORE_HINT_RE.search(hint) and not _AFTER_HINT_RE.search(hint)):
            before_list.append(entry)
        elif role == "after" or (not role and _AFTER_HINT_RE.search(hint) and not _BEFORE_HINT_RE.search(hint)):
            after_list.append(entry)
        else:
            gallery.append(entry)

    pairs = []
    pair_count = min(len(before_list), len(after_list))
    for i in range(pair_count):
        pairs.append({"before": before_list[i], "after": after_list[i]})
    for extra in before_list[pair_count:]:
        extra["tag"] = "改前"
        gallery.append(extra)
    for extra in after_list[pair_count:]:
        extra["tag"] = "改后"
        gallery.append(extra)
    return {"pairs": pairs, "gallery": gallery}


def _extract_reply_summary(final_text: str, limit: int = 800) -> str:
    text = str(final_text or "").strip()
    if not text:
        return ""
    lines = [line.rstrip() for line in text.splitlines()]
    kept = []
    used = 0
    for line in lines:
        if used + len(line) + 1 > limit and kept:
            kept.append("…")
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept).strip()


def build_delivery_brief(record: dict, cp: dict, *, topic_label: str = "", topic_title: str = "",
                         project_name: str = "", diff_data: dict | None = None, diff_excerpt: str = "",
                         trace_data: dict | None = None, criteria_items: list[dict] | None = None,
                         absent_commits: list[str] | None = None, images: list[dict] | None = None,
                         category: str = "code", embed_images: bool = True) -> dict:
    """Build structured data for a 1-minute delivery review page strictly from recorded facts."""
    cp = cp if isinstance(cp, dict) else {}
    delivery = checkpoint_delivery(cp)
    acceptance = checkpoint_acceptance(cp)
    diff_files_raw = [f for f in (diff_data or {}).get("files") or () if isinstance(f, dict) and f.get("path")]
    diff_files = []
    total_add = 0
    total_del = 0
    for f in diff_files_raw[:80]:
        add = int(f.get("additions") or 0)
        dele = int(f.get("deletions") or 0)
        total_add += add
        total_del += dele
        diff_files.append({
            "path": str(f.get("path") or ""),
            "status": str(f.get("status") or "M")[:4],
            "additions": add,
            "deletions": dele,
            "hidden_reason": str(f.get("hidden_reason") or ""),
            "truncated": bool(f.get("truncated")),
        })

    completed = [str(item).strip() for item in cp.get("completed") or () if isinstance(item, str) and item.strip()][:12]
    verifications = extract_trace_verifications(trace_data)
    screenshots = classify_screenshots(images or [], embed=embed_images)

    criteria_out = []
    raw_criteria = criteria_items if criteria_items is not None else (cp.get("criteria") if isinstance(cp.get("criteria"), list) else [])
    for c in raw_criteria[:20]:
        if isinstance(c, dict) and str(c.get("item") or "").strip():
            criteria_out.append({
                "item": _clean_text(c.get("item"), 240),
                "state": str(c.get("state") or "没查"),
                "evidence": _clean_text(c.get("evidence"), 240),
            })

    headline = acceptance.get("what") or _clean_text(cp.get("phase"), 80) or _clean_text(topic_title, 80) or f"任务 #{record.get('job_id', '')} 交付核对"
    return {
        "kind": DELIVERY_KIND,
        "category": category or ("ui" if acceptance or screenshots["pairs"] or screenshots["gallery"] else "code"),
        "job_id": str(record.get("job_id") or ""),
        "topic_label": _clean_text(topic_label, 40),
        "topic_title": _clean_text(topic_title, 120),
        "project_name": _clean_text(project_name, 120),
        "updated_at": _format_time(record.get("updated_at") or record.get("finished_at")),
        "headline": headline,
        "reply_summary": _extract_reply_summary(str(record.get("final_text") or "")),
        "completed": completed,
        "delivery": delivery,
        "absent_commits": list(absent_commits or ()),
        "acceptance": acceptance,
        "files": diff_files,
        "total_files": len(diff_files_raw),
        "hidden_files": int(((diff_data or {}).get("summary") or {}).get("hidden_file_count") or 0),
        "total_add": total_add,
        "total_del": total_del,
        "diff_excerpt": _clean_text(diff_excerpt, MAX_DIFF_EXCERPT_CHARS),
        "verifications": verifications,
        "criteria": criteria_out,
        "screenshots": screenshots,
    }


def _render_shot_card(shot: dict, tag_override: str = "") -> str:
    tag = tag_override or shot.get("tag") or ""
    tag_html = f'<span class="pill pill-info">{esc(tag)}</span>' if tag else ""
    info_html = f'<span class="muted">{esc(shot.get("info") or "")}</span>' if shot.get("info") else ""
    caption = shot.get("note") or shot.get("name") or "界面截图"
    if shot.get("data_uri"):
        media = f'<img src="{shot["data_uri"]}" alt="{esc(caption)}">'
    else:
        media = (
            '<div class="shot-fallback">'
            f'<div>{esc(shot.get("info") or "未内嵌预览")}</div>'
            f'<div><code>{esc(shot.get("path") or shot.get("name") or "")}</code></div>'
            "</div>"
        )
    return (
        '<figure class="shot" style="margin:0">'
        f'<figcaption class="shot-cap"><span>{tag_html} {esc(caption)}</span>{info_html}</figcaption>'
        f"{media}</figure>"
    )


def render_delivery_page(brief: dict) -> str:
    """Render a self-contained single-file 1-minute delivery review HTML page."""
    delivery = brief.get("delivery") or {}
    acceptance = brief.get("acceptance") or {}
    files = brief.get("files") or []
    verifications = brief.get("verifications") or []
    criteria_out = brief.get("criteria") or []
    screenshots = brief.get("screenshots") or {"pairs": [], "gallery": []}
    is_ui = brief.get("category") == "ui"

    lead_parts = []
    if brief.get("total_files"):
        lead_parts.append(f"涉及 {brief['total_files']} 个文件（+{brief.get('total_add', 0)} / -{brief.get('total_del', 0)}）")
    if delivery.get("commit"):
        lead_parts.append(f"提交 {delivery['commit']}")
    if delivery.get("deployed"):
        lead_parts.append(f"部署：{delivery['deployed']}")
    if delivery.get("verified"):
        lead_parts.append(f"验证：{delivery['verified'][:120]}")
    lead = " · ".join(lead_parts) or "本次交付改动要点、实测验证回执与核对清单。"

    meta_items = [
        ("来源", " · ".join(p for p in (brief.get("project_name"), brief.get("topic_label"), brief.get("topic_title")) if p)),
        ("任务", f"#{brief['job_id']}" if brief.get("job_id") else ""),
        ("类型", "UI 与代码交付" if is_ui else "代码交付"),
        ("时间", brief.get("updated_at") or ""),
    ]

    # Section 1: 改动要点与涉及文件
    s1_parts = []
    kv_rows = []
    if delivery.get("commit"):
        commit_html = f"<code>{esc(delivery['commit'])}</code>"
        if brief.get("absent_commits"):
            commit_html += f' <span class="pill pill-err">本仓库未查到：{esc(" ".join(brief["absent_commits"]))}</span>'
        kv_rows.append(f"<dt>提交号</dt><dd>{commit_html}</dd>")
    if delivery.get("deployed"):
        kv_rows.append(f"<dt>已生效环境</dt><dd>{esc(delivery['deployed'])}</dd>")
    if acceptance.get("what"):
        kv_rows.append(f"<dt>可见变化</dt><dd>{esc(acceptance['what'])}</dd>")
    if acceptance.get("where"):
        where_url = safe_url(acceptance["where"])
        where_html = f'<a href="{esc(where_url)}" target="_blank" rel="noreferrer">{esc(where_url)}</a>' if where_url else esc(acceptance["where"])
        kv_rows.append(f"<dt>核对入口</dt><dd>{where_html}</dd>")
    if acceptance.get("how"):
        kv_rows.append(f"<dt>核对步骤</dt><dd>{render_text_blocks(acceptance['how'])}</dd>")
    if kv_rows:
        s1_parts.append(f'<div class="sub-card"><dl class="kv">{"".join(kv_rows)}</dl></div>')

    if brief.get("completed"):
        lis = "".join(f"<li>{esc(item)}</li>" for item in brief["completed"])
        s1_parts.append(f'<div class="sub-card"><div class="sub-title">改动要点</div><ul class="list">{lis}</ul></div>')
    elif brief.get("reply_summary"):
        s1_parts.append(f'<div class="sub-card"><div class="sub-title">本轮结论摘录</div>{render_text_blocks(brief["reply_summary"])}</div>')

    if files:
        rows = []
        for f in files:
            status_word = {"A": "新增", "M": "修改", "D": "删除", "R": "改名"}.get(f["status"][:1], f["status"])
            note_txt = f"（{esc(f['hidden_reason'])}）" if f.get("hidden_reason") else ("（局部截断）" if f.get("truncated") else "")
            rows.append(
                "<tr>"
                f'<td><span class="pill">{esc(status_word)}</span></td>'
                f'<td><code>{esc(f["path"])}</code>{note_txt}</td>'
                f'<td class="add">+{f["additions"]}</td>'
                f'<td class="del">-{f["deletions"]}</td>'
                "</tr>"
            )
        extra_note = ""
        if brief.get("total_files", 0) > len(files):
            extra_note = f'<p class="muted" style="margin:6px 0 0">共 {brief["total_files"]} 个改动文件，此处列出前 {len(files)} 个。</p>'
        s1_parts.append(
            '<div class="sub-card"><div class="sub-title">涉及文件'
            f'<span class="pill">共 {brief.get("total_files", len(files))} 个 · +{brief.get("total_add", 0)} / -{brief.get("total_del", 0)}</span></div>'
            '<div class="tbl-wrap"><table><thead><tr><th>动作</th><th>文件路径</th><th>新增</th><th>删除</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>{extra_note}</div>'
        )
    else:
        s1_parts.append('<p class="muted">本轮未捕获工作区文件 diff 记录（可能已提前提交或在远端目录）。</p>')

    if brief.get("diff_excerpt"):
        s1_parts.append(
            "<details><summary>展开改动 diff 摘录</summary>"
            f"<pre>{esc(brief['diff_excerpt'])}</pre></details>"
        )

    # Section 2: 真实执行过的验证命令与结果回执
    s2_parts = []
    if delivery.get("verified"):
        s2_parts.append(
            '<div class="sub-card"><div class="sub-title">本轮自检回执<span class="pill pill-ok">已记录</span></div>'
            f'{render_text_blocks(delivery["verified"])}</div>'
        )
    if verifications:
        cmd_cards = []
        for v in verifications:
            verdict = v.get("verdict")
            label = v.get("status_label") or (
                "通过" if v.get("ok") is True else ("未通过" if v.get("ok") is False else "未确认")
            )
            if verdict == "passed" or (verdict is None and v.get("ok") is True):
                st_pill = f'<span class="pill pill-ok">{esc(label)}</span>'
            elif verdict == "failed" or (verdict is None and v.get("ok") is False):
                st_pill = f'<span class="pill pill-err">{esc(label)}</span>'
            else:
                st_pill = f'<span class="pill pill-warn">{esc(label)}</span>'
            dur_html = f'<span class="muted">{esc(v["duration"])}</span>' if v.get("duration") else ""
            out_html = f'<pre>{esc(v["output"])}</pre>' if v.get("output") else ""
            cmd_cards.append(
                '<div class="cmd-item">'
                f'<div class="cmd-top"><span class="cmd-line">{esc(v["command"])}</span><span>{st_pill} {dur_html}</span></div>'
                f"{out_html}</div>"
            )
        s2_parts.append(
            '<div class="sub-card"><div class="sub-title">执行轨迹中的验证命令'
            f'<span class="pill">{len(verifications)} 条</span></div>{"".join(cmd_cards)}</div>'
        )
    if criteria_out:
        c_rows = []
        for c in criteria_out:
            cls = "pill-ok" if c["state"] == "满足" else ("pill-err" if c["state"] == "没满足" else "pill-warn")
            c_rows.append(
                "<tr>"
                f'<td><span class="pill {cls}">{esc(c["state"])}</span></td>'
                f'<td>{esc(c["item"])}</td>'
                f'<td class="muted">{esc(c.get("evidence") or "—")}</td>'
                "</tr>"
            )
        s2_parts.append(
            '<div class="sub-card"><div class="sub-title">完成标准核对</div>'
            '<div class="tbl-wrap"><table><thead><tr><th>状态</th><th>标准</th><th>依据</th></tr></thead>'
            f'<tbody>{"".join(c_rows)}</tbody></table></div></div>'
        )
    if not s2_parts:
        s2_parts.append('<p class="muted">本轮未记录实测验证命令或验证回执；如需上线请先补跑测试并复核。</p>')

    sections = [
        '  <section class="sec"><h2 class="sec-h"><span class="sec-num">1</span>改动要点与涉及文件</h2>' + "".join(s1_parts) + "</section>",
        '  <section class="sec"><h2 class="sec-h"><span class="sec-num">2</span>真实验证命令与结果回执</h2>' + "".join(s2_parts) + "</section>",
    ]

    # Section 3: 涉 UI 改动时的改前 / 改后截图展示
    has_shots = bool(screenshots.get("pairs") or screenshots.get("gallery"))
    if is_ui or has_shots:
        s3_parts = []
        for idx, pair in enumerate(screenshots.get("pairs") or (), 1):
            s3_parts.append(
                f'<div class="sub-card"><div class="sub-title">改前 / 改后对比 #{idx}</div>'
                '<div class="shots-pair">'
                + _render_shot_card(pair["before"], "改前")
                + _render_shot_card(pair["after"], "改后")
                + "</div></div>"
            )
        if screenshots.get("gallery"):
            cards_html = "".join(_render_shot_card(s) for s in screenshots["gallery"])
            s3_parts.append(
                '<div class="sub-card"><div class="sub-title">界面核对截图</div>'
                f'<div class="shots-grid">{cards_html}</div></div>'
            )
        if not s3_parts:
            s3_parts.append('<p class="muted">本轮涉及界面改动但未附带截图文件，可按上方核对入口直接查看实效。</p>')
        sections.append(
            '  <section class="sec"><h2 class="sec-h"><span class="sec-num">3</span>界面改前 / 改后截图</h2>' + "".join(s3_parts) + "</section>"
        )

    return _base_html(
        title=f"1 分钟交付核对 · {brief.get('headline') or '交付摘要'}",
        badge="交付核对页",
        badge_cls="pill-ok",
        headline=brief.get("headline") or "本次交付核对",
        lead=lead,
        meta_items=meta_items,
        sections_html="\n".join(sections),
        footer_note="Covey · 零依赖单文件静态页（所有验证与改动均取自真实执行记录，无外网依赖）",
    )
