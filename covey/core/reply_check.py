"""Deterministic readability triage, jargon/calque guards, report density checks, and fact preservation verification."""
from __future__ import annotations

import dataclasses
import math
import re
from collections.abc import Iterable

from covey.core.text import zi_count

# Shared stripping patterns: keep code blocks, inline code, quoted owner words, URLs, paths and identifiers exempt.
FENCE_RE = re.compile(r"```.*?```|~~~.*?~~~", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]+`")
QUOTED_RE = re.compile(r"“[^”\n]*”|「[^」\n]*」|\"[^\"\n]*\"")
LINK_TARGET_RE = re.compile(r"\]\([^)\s]*\)|https?://\S+")
LINK_FULL_RE = re.compile(r"!?\[[^\]]*\]\([^)]*\)|https?://\S+")
_MD_LINK_LABEL_RE = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
DETAILS_RE = re.compile(r"<details\b[^>]*>.*?</details>", re.I | re.S)
PATH_RE = re.compile(
    r"(?<![\w\u4e00-\u9fff])(?:~|\.{1,2})?(?:/[A-Za-z0-9_.+-]*[A-Za-z][A-Za-z0-9_.+-]*)(?:/[A-Za-z0-9_.+-]+)+/?(?![\w-])"
    r"|(?<![\w/\u4e00-\u9fff])[A-Za-z0-9_.-]+/[A-Za-z0-9_./+-]+\.[A-Za-z0-9]{1,8}(?![\w-])"
)
IDENT_RE = re.compile(
    r"(?<![\u4e00-\u9fffA-Za-z0-9_])[A-Za-z_][A-Za-z0-9_]*(?:_[A-Za-z0-9_]+|\.[A-Za-z_][A-Za-z0-9_]*)+(?:\(\))?(?![A-Za-z0-9_])"
)

# Narrow hard-jargon and tone guards used on lead/butler writes and handoffs.
OLD_OWNER_RE = re.compile(r"(?<![物女男])主人")
HARD_JARGON_RE = re.compile(r"闭环|体检|摸底|墙钟|收官|零缺漏")
PRESSURE_RE = re.compile(r"严禁|务必|红线")

# "零" or Arabic "0" before a failure word squeezes "nothing failed" into a slogan; 清零/零碎/零点/10 报错 are not matched.
HYPE_RE = re.compile(
    r"(?<![0-9A-Za-z_.])(?:零|0[ \t]*)"
    r"(失败|报错|错误|抢占|漂移|丢失|缺漏|异常|中断|告警|超时|回退|触碰|误报|误杀|故障|污染|偏差|占卡|生产变更|改动|降级|断连|回归|冲突)"
)
# Broad jargon & literal-calque patterns used by both readability triage and reply_taste_stats.py.
JARGON_RE = re.compile(r"收口|闭环|口径|终态|摸底|墙钟|收官|零缺漏|回读|体检|抓手|赋能|拉齐")
CALQUE_NON_HYPE_RE = re.compile(
    r"快闸|慢闸|门闸"
    r"|(?:单|双|三|四|五|全量|基线|对照|实验|重构|改动|处理|测试)臂"
    r"|闪断|阻断|落盘|兜底|断连|整体运行平稳|运行平稳"
    r"|边车|新鲜隔离|原地卡死|(?:外置|动态|自治|分级|机队)护栏|外置机队|动态机队"
    r"|幽灵(?:背离|缺口|节点|实例|任务|告警)"
    r"|(?:未解释|混合|接流)背离|(?:单机|双机|边车|实机|独立|联合)?(?:首验|(?<!最)终验(?!收))"
)
PLAIN_WORDS: dict[str, str] = {
    "现网": "线上",
    "裂脑": "多机冲突",
    "回读": "读回来核对",
    "主检出": "本地主分支",
    "收口": "收尾",
    "终态": "跑完",
    "口径": "标准或做法",
    "边车": "sidecar",
    "首验": "首次验证",
    "终验": "最终验收",
    "兜底": "备选方案",
    "落盘": "存好文件",
    "断连": "连接断开",
}
_PLAIN_PATTERNS: dict[str, str] = {"终验": r"(?<!最)终验(?!收)"}
PLAIN_RE = re.compile("|".join(_PLAIN_PATTERNS.get(word, re.escape(word)) for word in PLAIN_WORDS))

# Handoff length & forced wide-table/matrix demand guard.
HANDOFF_LONG_ZI = 1000
WIDE_TABLE_DEMAND_RE = re.compile(
    r"(?:[5-9]|[五六七八九十])[ \t]*[-–—~到至][ \t]*(?:[5-9]|1\d|[五六七八九十])[ \t]*维[^\n，。；]{0,10}(?:对比表|矩阵表?|表)"
    r"|(?:[5-9]|1\d|[五六七八九十])[ \t]*维(?:拍板|核心|大招|方案|对比|量化)?(?:对比表|矩阵表?|表)"
    r"|分类量化表|拍板矩阵表?|多维(?:对比|量化)?矩阵表?|矩阵对比表|矩阵表"
)

# Report density and bare-code stacking limits (project_note(report=True) and project_finish).
REPORT_LINE_ZI = 90
REPORT_LINE_DETAILS = 8
REPORT_LINE_BRACKETS = 3
REPORT_DETAILS = 20
REPORT_BRACKETS = 5
REPORT_LINE_BARE_CODES = 3
REPORT_BARE_CODES = 5
_DETAIL_RE = re.compile(r"(?<![0-9A-Za-z])[0-9a-f]{7,40}(?![0-9A-Za-z])|[vV#!]?\d+(?:[.,/:：-]\d+)*%?")
_TOPIC_REF_RE = re.compile(r"(?<![0-9A-Za-z])T\d+")
_INLINE_BARE_UNWRAP_RE = re.compile(
    r"`((?:[A-Za-z]\d+(?:[_/-]\d{1,5})+|(?:b\d+[_/-])?(?:case|task|item|issue|bug|mr|pr|r)[_-]?\d{1,5}(?:/\d{2,5})*|0\d{2,4}))`",
    re.I,
)
BARE_CODE_RE = re.compile(
    r"(?<![0-9A-Za-z_./-])(?:b\d+[_/-])?(?:case|task|item|issue|bug|mr|pr|r)[_-]?\d{1,5}(?![0-9A-Za-z_.-])"
    r"|(?<![0-9A-Za-z_./-])[A-Za-z]\d+(?:[_/-]\d{2,4})+(?![0-9A-Za-z_.-])"
    r"|(?<![0-9A-Za-z_.:：-])0\d{2,4}(?![0-9A-Za-z_.:：%-])",
    re.I,
)
OPAQUE_CLASS_RE = re.compile(
    r"(?:类型|分类|方案|类别|维度)[ \t]*[A-Za-z0-9](?:[ \t]*[/、,，][ \t]*[A-Za-z0-9]){2,}"
    r"|(?<![0-9A-Za-z_])[A-Z]\d+-\d+(?:[ \t]*[/、,，][ \t]*[A-Z]\d+-\d+)+"
    r"|\[\s*\d+(?:\s*,\s*\d+){3,}\s*\]"
    r"|[\u4e00-\u9fff]{1,6}(?:/[\u4e00-\u9fff]{1,6}){2,}"
)

# Readability triage thresholds (fixed constants across all deployments).
TRIAGE_MIN_CHARS = 1200
WIDE_TABLE_MIN_COLS = 5
WIDE_TABLE_CELL_CHARS = 35
JARGON_HIT_THRESHOLD = 2
ZERO_HYPE_THRESHOLD = 1
TRIAGE_LONG_PARA_CHARS = 150
TRIAGE_LONG_ITEM_CHARS = 100
TRIAGE_LONG_ITEM_COUNT = 3
TRIAGE_SOLO_LONG_ITEM_MAX_CHARS = 1800
DENSE_PARENS_COUNT = 4
OPAQUE_CODE_THRESHOLD = 3
OPAQUE_BARE_LINE_THRESHOLD = 3
OPAQUE_BARE_TOTAL_THRESHOLD = 5

# Style & structural metrics shared with scripts/reply_taste_stats.py.
BOLD_LIST_RE = re.compile(r"^\s*[-*]\s+\*\*[^*\n：:，。！？；（）()0-9]{1,6}\*\*[：:]", re.M)
BOLD_SPAN_RE = re.compile(r"\*\*[^*\n]+\*\*")
HEADING_LINE_RE = re.compile(r"^\s*#{1,6}\s+\S", re.M)
CN_SECTION_LINE_RE = re.compile(r"^\s{0,3}[一二三四五六七八九十]+、\S")
BOOKKEEPING_RE = re.compile(r"已按规则|未改动其他|零改动|全程未|需要说明的是|仅供参考|特此说明")
CJK_RE = re.compile(r"[\u4e00-\u9fff]")
ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
WANT_ENGLISH_RE = re.compile(r"用英文|写英文|英文版|翻译成英|in\s+english|english\s+version", re.I)
LIST_ITEM_RE = re.compile(r"^\s*(?:[-*]|\d+[.)])\s+")
BLOCK_START_RE = re.compile(r"^\s*(?:[-*]|\d+[.)]|#|>\s|<details|\|)")
FULL_SHA_RE = re.compile(r"(?<![0-9a-f/_=:-])[0-9a-f]{40}(?![0-9a-f/_=:-])")
RAW_ABS_PATH_RE = re.compile(r"(?<![\w.~:/-])/(?:[^\s/'\"|;&<>()`$]+/){3,}[^\s/'\"|;&<>()`$]*")

# Table & skip detectors.
_TABLE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{3,}:?(?:\s*\|\s*:?-{3,}:?)+\s*\|?\s*$")
_DIFF_HEADER_RE = re.compile(r"^(?:diff --git |@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@)", re.M)
_DIFF_PAIR_RE = re.compile(r"^--- \S+\n\+\+\+ \S+", re.M)
_DIFF_LINE_RE = re.compile(r"^(?:diff --git |index [0-9a-f]+\.\.[0-9a-f]+|--- |(?:\+\+\+ )|@@ |[-+])")
_EXPLAINED_CODE_TAIL_RE = re.compile(r"^[ \t]*[（(][^）)\n]*[\u4e00-\u9fff]")
_ERROR_FALLBACK_RE = re.compile(
    r"^\s*(?:⚠️|❌|\[Bridge[^\]]*\][^\n]{0,30}(?:失败|出错|取消|中断|拒绝|超时)"
    r"|本次任务(?:失败|已取消|被中断|执行出错)|任务(?:失败|已取消|被中断|停住了)"
    r"|执行(?:失败|出错)|请求被上游安全策略拒绝|Traceback \(most recent call last\):)",
    re.M,
)


@dataclasses.dataclass(frozen=True)
class Signal:
    """One deterministic readability finding returned by ``triage_reply``."""

    kind: str
    summary: str
    count: int = 1
    samples: tuple[str, ...] = ()


@dataclasses.dataclass(frozen=True)
class TableSummary:
    """Summary of visible Markdown tables in a reply."""

    table_count: int = 0
    max_cols: int = 0
    max_avg_cell_chars: float = 0.0
    wide_table_count: int = 0


@dataclasses.dataclass(frozen=True)
class ReplyMetrics:
    """Readability and AI-taste metrics for one reply."""

    chars: int
    jargon: bool
    calque: bool
    zero_hype: bool
    bold_list: bool
    bookkeeping: bool
    multi_paren: bool
    old_address: bool
    english_drift: bool
    long_para: bool
    long_item: bool
    flat_long: bool
    glued_heading: bool
    details: bool
    raw_path_sha: bool
    wide_table: bool
    opaque_codes: bool
    needs_polish: bool
    table_max_cols: int = 0
    table_max_avg_cell: float = 0.0
    long_item_count: int = 0

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass(frozen=True)
class ReplyTriage:
    """Structured triage decision for deciding whether a reply needs a plain-language polish pass."""

    needs_polish: bool
    skipped_reason: str
    chars: int
    signals: tuple[Signal, ...]
    reasons: tuple[str, ...]
    metrics: ReplyMetrics

    def to_dict(self) -> dict:
        return {
            "needs_polish": self.needs_polish,
            "skipped_reason": self.skipped_reason,
            "chars": self.chars,
            "signals": [dataclasses.asdict(sig) for sig in self.signals],
            "reasons": list(self.reasons),
            "metrics": self.metrics.to_dict(),
        }


def _iter_texts(texts: str | Iterable[str | None]) -> tuple[str, ...]:
    if isinstance(texts, str):
        return (texts,)
    return tuple(str(item or "") for item in (texts or ()))


def _replace_fence(text: str, keep_newlines: bool) -> str:
    if keep_newlines:
        return FENCE_RE.sub(lambda match: "\n" * match.group(0).count("\n"), text)
    return FENCE_RE.sub(" ", text)


def strip_code(text: str) -> str:
    """Strip fenced code blocks, inline code, and URLs/links."""
    return LINK_FULL_RE.sub(" ", INLINE_CODE_RE.sub(" ", FENCE_RE.sub(" ", str(text or ""))))


def clean_prose(text: str, *, keep_newlines: bool = False, strip_quotes: bool = True, strip_idents: bool = True) -> str:
    """Strip fenced/inline code, quoted text, links/URLs, paths, and optionally ASCII identifiers."""
    cleaned = _replace_fence(str(text or ""), keep_newlines=keep_newlines)
    cleaned = INLINE_CODE_RE.sub(" ", cleaned)
    if strip_quotes:
        cleaned = QUOTED_RE.sub(" ", cleaned)
    cleaned = LINK_TARGET_RE.sub(" ", cleaned)
    cleaned = PATH_RE.sub(" ", cleaned)
    if strip_idents:
        cleaned = IDENT_RE.sub(" ", cleaned)
    return cleaned


def bad_tone_words(texts: str | Iterable[str | None], check_pressure: bool = False) -> list[str]:
    """Narrow check for old address, hard jargon, and optional pressure words (code/quotes/paths/identifiers exempt)."""
    hits: list[str] = []
    patterns = (OLD_OWNER_RE, HARD_JARGON_RE, *((PRESSURE_RE,) if check_pressure else ()))
    for raw in _iter_texts(texts):
        cleaned = clean_prose(raw)
        for pattern in patterns:
            for match in pattern.finditer(cleaned):
                word = match.group(0)
                if word not in hits:
                    hits.append(word)
    return hits


def plain_word_swaps(texts: str | Iterable[str | None]) -> list[str]:
    """Everyday-speech replacements for stiff jargon, literal calques, and 0/零+failure slogans."""
    swaps: list[str] = []
    for raw in _iter_texts(texts):
        words = clean_prose(raw, keep_newlines=True)
        hype_spans: list[tuple[int, int]] = []
        for match in HYPE_RE.finditer(words):
            hype_spans.append(match.span())
            word = match.group(1)
            instead = "没有断开连接" if word == "断连" else f"没有{word}"
            swaps.append(f"“{match.group(0)}”写“{instead}”")
        if hype_spans:
            chars = list(words)
            for start, end in hype_spans:
                for pos in range(start, end):
                    chars[pos] = " "
            words = "".join(chars)
        for match in PLAIN_RE.finditer(words):
            found = match.group(0)
            swaps.append(f"“{found}”写“{PLAIN_WORDS[found]}”")
    return list(dict.fromkeys(swaps))


def tone_fix(texts: str | Iterable[str | None], check_pressure: bool = False) -> str:
    """Combined refusal guidance for old address, hard jargon, pressure words, and plain-word swaps; '' when clean."""
    bad = bad_tone_words(texts, check_pressure=check_pressure)
    swaps = plain_word_swaps(texts)
    if not bad and not swaps:
        return ""
    parts: list[str] = []
    if bad:
        kind = "禁用的旧称呼、施压词或黑话" if check_pressure else "禁用的旧称呼或黑话"
        parts.append(f"正文带有{kind}（{'、'.join(bad)}），请改成平实的日常中文。")
    if swaps:
        parts.append("换成日常说法：" + "，".join(swaps) + "。")
    return "".join(parts)


def handoff_fix(texts: str | Iterable[str | None], prompt_text: str = "", check_pressure: bool = True) -> str:
    """Guard for task handoffs (lead & butler): jargon/swaps plus overlong (>1000 zi) with jargon or wide-table demand."""
    all_texts = _iter_texts(texts)
    bad = bad_tone_words(all_texts, check_pressure=check_pressure)
    swaps = plain_word_swaps(all_texts)
    body = str(prompt_text or "")
    body_zi = zi_count(body) if body else 0
    wide_hits = list(dict.fromkeys(m.group(0) for m in WIDE_TABLE_DEMAND_RE.finditer(clean_prose(body)))) if body else []
    overstuffed = body_zi > HANDOFF_LONG_ZI and bool(bad or swaps or wide_hits)
    if not bad and not swaps and not overstuffed:
        return ""
    parts: list[str] = []
    if bad:
        kind = "禁用的旧称呼、施压词或黑话" if check_pressure else "禁用的旧称呼或黑话"
        parts.append(f"派活说明带有{kind}（{'、'.join(bad)}），请改成平实的日常中文。")
    if swaps:
        parts.append("换成日常说法：" + "，".join(swaps) + "。")
    if overstuffed:
        reason = (f"同时要求画多维宽表或矩阵表（{'、'.join(wide_hits[:3])}）"
                  if wide_hits else "同时夹带了黑话或生硬词")
        parts.append(
            f"派活正文有 {body_zi} 字（超过 {HANDOFF_LONG_ZI} 字）且{reason}："
            "请精简任务说明，长背景或旧报告直接写文件路径让下游按需读取，不要给下游硬派多维对比表或矩阵表模板。"
        )
    return "".join(parts)


def _bare_codes_per_line(body: str) -> tuple[list[tuple[int, list[str]]], list[str]]:
    """Return per-line bare code hits and all bare code hits (fenced code, URLs, paths, quotes, Tnnn, explained codes exempt)."""
    unwrapped = _INLINE_BARE_UNWRAP_RE.sub(r"\1", body)
    cleaned = _TOPIC_REF_RE.sub(" ", clean_prose(unwrapped, keep_newlines=True, strip_quotes=True, strip_idents=False))
    per_line: list[tuple[int, list[str]]] = []
    total: list[str] = []
    for lineno, line in enumerate(cleaned.split("\n"), 1):
        found = [
            m.group(0)
            for m in BARE_CODE_RE.finditer(line)
            if not _EXPLAINED_CODE_TAIL_RE.match(line[m.end():])
        ]
        if found:
            per_line.append((lineno, found))
            total.extend(found)
    return per_line, total


def report_fix(text: str) -> str:
    """Guidance for a lead's owner-facing report (project_note report=True, project_finish); '' when clean."""
    body = _replace_fence(str(text or ""), keep_newlines=True)
    swaps = plain_word_swaps(body)
    counted = _TOPIC_REF_RE.sub(" ", LINK_TARGET_RE.sub(" ", QUOTED_RE.sub(" ", INLINE_CODE_RE.sub(" 0 ", body))))
    rows: list[str] = []
    details, brackets = 0, 0
    for at, (line, seen) in enumerate(zip(counted.split("\n"), body.split("\n")), 1):
        found = len(_DETAIL_RE.findall(line))
        opened = line.count("（") + line.count("(")
        details += found
        brackets += opened
        if zi_count(seen) > REPORT_LINE_ZI and (found >= REPORT_LINE_DETAILS or opened >= REPORT_LINE_BRACKETS):
            rows.append(f"第 {at} 行 {zi_count(seen)} 字里有 {found} 个编号和数字、{opened} 组括号")

    bare_by_line, bare_all = _bare_codes_per_line(body)
    dense_bare_rows = [
        f"第 {lineno} 行堆了 {len(codes)} 个裸编号（{'、'.join(codes[:4])}{' 等' if len(codes) > 4 else ''}）"
        for lineno, codes in bare_by_line
        if len(codes) >= REPORT_LINE_BARE_CODES
    ]

    parts: list[str] = []
    if rows or details >= REPORT_DETAILS or brackets >= REPORT_BRACKETS:
        where = "；".join(rows) or f"整条有 {details} 个编号和数字、{brackets} 组括号"
        parts.append(
            f"这条塞了太多细账（{where}）。主动发给用户的只写结论、关键变化和下一步：结论单独一行，下面两三条短列表，"
            "每条一句话；部署号、合约号、各档测试数和括号注释留在话题里，写一句“明细在 T12”。"
        )
    if dense_bare_rows or len(bare_all) >= REPORT_BARE_CODES:
        sample_list = list(dict.fromkeys(bare_all))
        where = (
            "；".join(dense_bare_rows)
            or f"整条堆了 {len(bare_all)} 个未解释的裸编号（{'、'.join(sample_list[:5])}{' 等' if len(sample_list) > 5 else ''}）"
        )
        parts.append(
            f"这条不带说明地堆了太多题号或编号（{where}）。面向用户的汇报直接讲出了什么事和怎么处理，"
            "题号和分批明细留在话题里，写一句“明细在 T12”。"
        )
    if swaps:
        parts.append("换成日常说法：" + "，".join(swaps) + "。")
    return "".join(parts)


def match_terms(text: str) -> dict[str, list[str]]:
    """Match jargon, non-hype calques, and 0/零+failure slogans in prose (code and URLs excluded)."""
    prose = strip_code(str(text or ""))
    zero_hype = sorted({m.group(0) for m in HYPE_RE.finditer(prose)})
    calque = sorted({*zero_hype, *(m.group(0) for m in CALQUE_NON_HYPE_RE.finditer(prose))})
    jargon = sorted({m.group(0) for m in JARGON_RE.finditer(prose)})
    return {"jargon": jargon, "calque": calque, "zero_hype": zero_hype}


def english_drift(request: str, reply: str) -> bool:
    """Whether a Chinese request was answered predominantly in English prose."""
    if len(CJK_RE.findall(request)) < 2 or WANT_ENGLISH_RE.search(request):
        return False
    prose = "".join(strip_code(reply).split())
    if len(prose) < 200:
        return False
    return (len(CJK_RE.findall(prose)) / len(prose)) < 0.15 and (len(ASCII_LETTER_RE.findall(prose)) / len(prose)) > 0.50


READABLE_CHARS = 1500  # A reply's visible prose past this is long to read on a phone (``format_reminder``).
# How ``reply_shape`` counts: a delivered turn's record keeps its figures with this (``shape_record``), and a record measured
# by another rule is measured again from its text (``shown_shape``).
SHAPE_RULE = 1


@dataclasses.dataclass(frozen=True)
class ReplyShape:
    """What ``format_reminder`` looks at of a reply as shown: its visible prose in characters (outside fenced code and
    ``<details>``, blanks left out) and its widest table's columns outside ``<details>`` (0 for none)."""
    chars: int
    cols: int


def reply_shape(text: str) -> ReplyShape:
    """ReplyShape of ``text``."""
    text = str(text or "")
    visible = len("".join(DETAILS_RE.sub(" ", _replace_fence(text, keep_newlines=True)).split()))
    return ReplyShape(visible, inspect_tables(text, include_details=False).max_cols)


def shape_record(text: str) -> dict:
    """The job record's ``shown_shape`` of the reply a delivered turn showed (``text``: the polished one when it went out)."""
    found = reply_shape(text)
    return {"chars": found.chars, "cols": found.cols, "rule": SHAPE_RULE}


def shown_shape(record: dict) -> ReplyShape:
    """The shape of the reply a delivered turn's ``record`` showed: as measured when it went out (``shown_shape``, by
    SHAPE_RULE); a record from before, of the polished reply it saved for that turn, else of its own final text."""
    kept = record.get("shown_shape")
    if (isinstance(kept, dict) and kept.get("rule") == SHAPE_RULE
            and all(type(kept.get(key)) is int for key in ("chars", "cols"))):
        return ReplyShape(kept["chars"], kept["cols"])
    polished = str(record.get("polished_final_text") or "") if record.get("polished_reply") else ""
    return reply_shape(polished or str(record.get("final_text") or ""))


def format_reminder(shape: ReplyShape) -> str:
    """One line for the turn after a reply (``shape``, ``shown_shape``) that is long to read on a phone, '' when it reads
    fine: visible prose past READABLE_CHARS, or a table of WIDE_TABLE_MIN_COLS columns or more. A long reply and a wide
    table each say what they are and what to do of them. The rules no longer carry these figures (app/prompts.py
    WRITING_RULES): the code checks them and says so once, after the fact."""
    long, wide = shape.chars > READABLE_CHARS, shape.cols >= WIDE_TABLE_MIN_COLS
    if not (long or wide):
        return ""
    facts = ([f"正文约 {shape.chars:,} 字（不算代码块和收起的明细），超过 {READABLE_CHARS:,} 字"] if long else []) + (
        [f"有一张 {shape.cols} 列的表"] if wide else [])
    asks = (["明细放本地报告或 <details>，正文只留结论和依据"] if long else []) + (
        [f"表最多 {WIDE_TABLE_MIN_COLS - 1} 列，逐项对照放本地报告或 <details>"] if wide else [])
    return "[Bridge 提醒] 上一条回复" + "，还".join(facts) + "。这一轮照常做，" + "；".join(asks) + "。"


def _split_table_row(line: str) -> list[str]:
    stripped = line.strip()
    if stripped.startswith("|"):
        stripped = stripped[1:]
    if stripped.endswith("|"):
        stripped = stripped[:-1]
    return [cell.strip() for cell in stripped.split("|")]


def inspect_tables(text: str, include_details: bool = False) -> TableSummary:
    """Inspect Markdown tables for column count and average cell length."""
    cleaned = _replace_fence(str(text or ""), keep_newlines=True)
    if not include_details:
        cleaned = DETAILS_RE.sub(" ", cleaned)
    lines = cleaned.splitlines()
    table_count = 0
    max_cols = 0
    max_avg = 0.0
    wide_count = 0
    idx = 0
    while idx < len(lines) - 1:
        line = lines[idx]
        nxt = lines[idx + 1]
        if "|" in line and _TABLE_SEP_RE.match(nxt):
            header = _split_table_row(line)
            sep = _split_table_row(nxt)
            cols = max(len(header), len(sep))
            if cols >= 2 and abs(len(header) - len(sep)) <= 1:
                data_cells: list[str] = []
                row_idx = idx + 2
                while row_idx < len(lines) and "|" in lines[row_idx] and lines[row_idx].strip():
                    if _TABLE_SEP_RE.match(lines[row_idx]):
                        break
                    cells = _split_table_row(lines[row_idx])
                    cols = max(cols, len(cells))
                    data_cells.extend(re.sub(r"[`*]+", "", cell).strip() for cell in cells)
                    row_idx += 1
                if data_cells:
                    table_count += 1
                    avg_len = sum(len(cell) for cell in data_cells) / len(data_cells)
                    max_cols = max(max_cols, cols)
                    max_avg = max(max_avg, round(avg_len, 1))
                    if cols >= WIDE_TABLE_MIN_COLS or avg_len > WIDE_TABLE_CELL_CHARS:
                        wide_count += 1
                idx = row_idx
                continue
        idx += 1
    return TableSummary(table_count=table_count, max_cols=max_cols, max_avg_cell_chars=max_avg, wide_table_count=wide_count)


def _skip_reason(reply: str) -> str:
    stripped = reply.strip()
    if len(stripped) <= TRIAGE_MIN_CHARS:
        return "short"
    head = "\n".join(stripped.splitlines()[:6])
    if _ERROR_FALLBACK_RE.search(head) or "Traceback (most recent call last):" in stripped:
        non_code_prose = CJK_RE.findall(strip_code(stripped))
        if len(non_code_prose) < 250 or "Traceback (most recent call last):" in stripped:
            return "error_fallback"
    fenced_chars = sum(len(m.group(0)) for m in FENCE_RE.finditer(stripped))
    if fenced_chars / len(stripped) >= 0.70:
        return "code_or_diff"
    if _DIFF_HEADER_RE.search(stripped) or _DIFF_PAIR_RE.search(stripped):
        non_empty = [line for line in stripped.splitlines() if line.strip()]
        if non_empty:
            diff_lines = sum(1 for line in non_empty if _DIFF_LINE_RE.match(line))
            if diff_lines / len(non_empty) >= 0.50:
                return "code_or_diff"
    return ""


def _prose_paragraphs(text: str) -> list[str]:
    """Return visible prose lines outside block-prefixed lines, splitting soft breaks and stripping link URLs."""
    out: list[str] = []
    for block in re.split(r"\n\s*\n", text):
        block = block.strip()
        if not block or BLOCK_START_RE.match(block):
            continue
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped or BLOCK_START_RE.match(stripped):
                continue
            out.append(_MD_LINK_LABEL_RE.sub(r"\1", stripped))
    return out


def _visible_list_items(text: str) -> list[str]:
    """Return visible list item lines with Markdown link targets replaced by their link labels."""
    return [_MD_LINK_LABEL_RE.sub(r"\1", line.strip()) for line in text.splitlines() if LIST_ITEM_RE.match(line)]


def _prose_length(text: str) -> int:
    """Visible prose length excluding inline code spans, bare URLs, and file paths."""
    cleaned = PATH_RE.sub("", LINK_TARGET_RE.sub("", INLINE_CODE_RE.sub("", text)))
    return len(re.sub(r"[ \t]{2,}", " ", cleaned).strip())


def _triage_signals(reply: str) -> tuple[list[Signal], TableSummary, bool, int]:
    """Compute readability signals for a reply (shared between ``triage_reply`` and ``analyze_reply``)."""
    has_details = "<details" in reply.lower()
    visible = DETAILS_RE.sub(" ", _replace_fence(reply, keep_newlines=True))
    tables = inspect_tables(reply, include_details=False)

    signals: list[Signal] = []

    if tables.wide_table_count > 0:
        if tables.max_cols >= WIDE_TABLE_MIN_COLS:
            summary = f"正文含 {tables.max_cols} 列宽表（单元格均长 {tables.max_avg_cell_chars:.0f} 字），建议拆成短列表或收进 <details>"
        else:
            summary = f"正文表格单元格偏长（均长 {tables.max_avg_cell_chars:.0f} 字），建议精简或收进 <details>"
        signals.append(Signal(kind="wide_table", summary=summary, count=tables.wide_table_count))

    prose_clean = clean_prose(visible, keep_newlines=True, strip_quotes=True)
    old_owner_hits = [m.group(0) for m in OLD_OWNER_RE.finditer(prose_clean)]
    if old_owner_hits:
        signals.append(Signal(
            kind="old_address",
            summary='正文出现旧称呼"主人"，请改成“用户”或“你”',
            count=len(old_owner_hits),
            samples=tuple(dict.fromkeys(old_owner_hits))[:4],
        ))

    hype_matches = [m.group(0) for m in HYPE_RE.finditer(prose_clean)]
    if len(hype_matches) >= ZERO_HYPE_THRESHOLD:
        uniq = tuple(dict.fromkeys(hype_matches))
        shown = "、".join(uniq[:4]) + (" 等" if len(uniq) > 4 else "")
        signals.append(Signal(
            kind="zero_hype",
            summary=f"出现 {len(hype_matches)} 处“0/零+故障词”写法（{shown}），建议直接写成“没有报错”等日常说法",
            count=len(hype_matches),
            samples=uniq[:6],
        ))

    non_hype_hits: list[str] = []
    for pattern in (HARD_JARGON_RE, PLAIN_RE, CALQUE_NON_HYPE_RE):
        non_hype_hits.extend(m.group(0) for m in pattern.finditer(prose_clean))
    # Deduplicate overlapping matches by using matched spans on a single merged scan.
    merged_jargon_hits: list[str] = []
    if non_hype_hits:
        merged_re = re.compile(f"{HARD_JARGON_RE.pattern}|{PLAIN_RE.pattern}|{CALQUE_NON_HYPE_RE.pattern}")
        merged_jargon_hits = [m.group(0) for m in merged_re.finditer(prose_clean)]
    if len(merged_jargon_hits) >= JARGON_HIT_THRESHOLD:
        uniq = tuple(dict.fromkeys(merged_jargon_hits))
        shown = "、".join(uniq[:5]) + (" 等" if len(uniq) > 5 else "")
        signals.append(Signal(
            kind="jargon_calque",
            summary=f"出现 {len(merged_jargon_hits)} 处黑话或硬译词（{shown}），建议改成日常大白话",
            count=len(merged_jargon_hits),
            samples=uniq[:6],
        ))

    prose_no_links = LINK_FULL_RE.sub(" ", INLINE_CODE_RE.sub(" ", visible))
    max_parens = max(
        ((line.count("（") + line.count("(")) for line in prose_no_links.splitlines() if line.strip()),
        default=0,
    )
    if not has_details and max_parens >= DENSE_PARENS_COUNT:
        signals.append(Signal(
            kind="dense_parens",
            summary=f"单行括号密集（最多 {max_parens} 组）且未使用 <details> 折叠，建议拆分细节或折叠明细",
            count=max_parens,
        ))

    class_hits = [m.group(0) for m in OPAQUE_CLASS_RE.finditer(prose_clean)]
    bare_by_line, bare_all = _bare_codes_per_line(visible)
    has_dense_bare = any(len(codes) >= OPAQUE_BARE_LINE_THRESHOLD for _, codes in bare_by_line) or len(bare_all) >= OPAQUE_BARE_TOTAL_THRESHOLD
    opaque_hit = len(class_hits) >= OPAQUE_CODE_THRESHOLD or has_dense_bare
    if opaque_hit:
        combined = tuple(dict.fromkeys([*class_hits, *bare_all]))
        shown = "、".join(combined[:5]) + (" 等" if len(combined) > 5 else "")
        signals.append(Signal(
            kind="opaque_codes",
            summary=f"密集出现未解释分类代号或裸题号堆叠（{shown}），建议首次出现补半句说明或把清单放进本地报告",
            count=len(class_hits) + len(bare_all),
            samples=combined[:6],
        ))

    # Measure readable prose length without inline code spans, paths, or bare URLs so technical references
    # in clean bullet replies do not trigger unnecessary polish calls. Mid-length replies (<= 1,800 chars)
    # that have no other readability issues and no continuous long prose paragraph also skip polish.
    long_paras = [p for p in _prose_paragraphs(visible) if _prose_length(p) > TRIAGE_LONG_PARA_CHARS]
    long_items = [item for item in _visible_list_items(visible) if _prose_length(item) > TRIAGE_LONG_ITEM_CHARS]
    has_long_items = len(long_items) >= TRIAGE_LONG_ITEM_COUNT
    solo_items_exempt = not signals and not long_paras and len(reply.strip()) <= TRIAGE_SOLO_LONG_ITEM_MAX_CHARS
    if long_paras or (has_long_items and not solo_items_exempt):
        bits = []
        if long_paras:
            bits.append(f"{len(long_paras)} 段超 {TRIAGE_LONG_PARA_CHARS} 字长段落")
        if has_long_items:
            bits.append(f"{len(long_items)} 条超 {TRIAGE_LONG_ITEM_CHARS} 字长列表项")
        signals.append(Signal(
            kind="long_block",
            summary=f"正文含 {'、'.join(bits)}，建议拆短或将明细收进 <details>",
            count=len(long_paras) + (len(long_items) if has_long_items else 0),
        ))

    return signals, tables, opaque_hit, len(long_items)


def _analyze_with_signals(text: str, request: str = "") -> tuple[ReplyMetrics, str, tuple[Signal, ...]]:
    reply = str(text or "")
    no_fence = FENCE_RE.sub(" ", reply)
    prose = strip_code(reply)
    terms = match_terms(reply)
    multi_paren = any((para.count("（") + para.count("(")) >= 4 for para in prose.split("\n") if para.strip())
    long_para = any(_prose_length(p) > 120 for p in _prose_paragraphs(no_fence))
    no_fence_lines = no_fence.splitlines()
    long_items_80 = [item for item in _visible_list_items(no_fence) if _prose_length(item) > 80]
    flat_long = len(prose.strip()) >= 250 and not BOLD_SPAN_RE.search(no_fence) and not HEADING_LINE_RE.search(no_fence)
    glued_heading = any(
        LIST_ITEM_RE.match(no_fence_lines[i]) and CN_SECTION_LINE_RE.match(no_fence_lines[i + 1])
        for i in range(len(no_fence_lines) - 1)
    )
    no_links = LINK_FULL_RE.sub(" ", no_fence)
    has_sha = any(
        any(c.isdigit() for c in m.group(0)) and any("a" <= c <= "f" for c in m.group(0))
        for m in FULL_SHA_RE.finditer(no_links)
    )
    has_raw_path = any(len(m.group(0)) >= 45 for m in RAW_ABS_PATH_RE.finditer(no_links))

    signals, tables, opaque_hit, _ = _triage_signals(reply)
    skipped = _skip_reason(reply)
    sig_tuple = () if skipped else tuple(signals)
    needs_polish = bool(sig_tuple)

    metrics = ReplyMetrics(
        chars=len(reply),
        jargon=bool(terms["jargon"]),
        calque=bool(terms["calque"]),
        zero_hype=bool(terms["zero_hype"]),
        bold_list=bool(BOLD_LIST_RE.search(reply)),
        bookkeeping=bool(BOOKKEEPING_RE.search(prose)),
        multi_paren=multi_paren,
        old_address=bool(OLD_OWNER_RE.search(prose)),
        english_drift=english_drift(request, reply),
        long_para=long_para,
        long_item=bool(long_items_80),
        flat_long=flat_long,
        glued_heading=glued_heading,
        details="<details" in reply.lower(),
        raw_path_sha=has_sha or has_raw_path,
        wide_table=tables.wide_table_count > 0,
        opaque_codes=opaque_hit,
        needs_polish=needs_polish,
        table_max_cols=tables.max_cols,
        table_max_avg_cell=tables.max_avg_cell_chars,
        long_item_count=len(long_items_80),
    )
    return metrics, skipped, sig_tuple


def analyze_reply(text: str, request: str = "") -> ReplyMetrics:
    """Compute both historical reply_taste_stats metrics and new structural readability metrics."""
    return _analyze_with_signals(text, request=request)[0]


def triage_reply(text: str, request: str = "") -> ReplyTriage:
    """Decide deterministically whether ``text`` should enter the plain-language polish step."""
    reply = str(text or "")
    metrics, skipped, sig_tuple = _analyze_with_signals(reply, request=request)
    return ReplyTriage(
        needs_polish=bool(sig_tuple),
        skipped_reason=skipped,
        chars=len(reply),
        signals=sig_tuple,
        reasons=tuple(sig.summary for sig in sig_tuple),
        metrics=metrics,
    )


# Deterministic key-number and identifier preservation checks for reply polishing -----------------------------------

FACT_LEAD_CHARS = 800
FACT_MIN_CANDIDATE_CHARS = 80
FACT_MIN_LONG_CANDIDATE_CHARS = 150
# The polished reply is a digest a phone shows on one screen; the full draft stays a tap away (看原稿 on the web page, the
# line under it on Feishu), so tables, file lists, per-item breakdowns and long evidence stay there. Its length follows the
# draft's, in 字 as a reader counts them (``plain_zi``): the request names the target (``plain_budget``); the check lets a
# model's loose count run PLAIN_SLACK over it, never past PLAIN_MAX_ZI, nor past PLAIN_MAX_RATIO of a long draft.
PLAIN_TIERS = ((2000, 400), (4000, 550))  # (a draft of at most this many 字, its digest's target), in order.
PLAIN_TOP = 700  # The target for a longer draft.
PLAIN_SLACK = 1.3
PLAIN_MAX_ZI = 900
PLAIN_MAX_RATIO = 0.6
# A digest keeps the figures that decide, not every one: the full draft keeps them all. Of the draft's percentages, ratios
# and commit ids outside code and <details>, it keeps one of one or two, else DIGEST_KEEP_RATE of them, at least two and at
# most DIGEST_KEEP_MOST; half of those in its opening (FACT_LEAD_CHARS), at most DIGEST_LEAD_MOST; one commit id and one id
# (topic, case, MR) when the draft has any. What it says must be in the draft, all of it (the mutated_* checks).
# digest_keep works these out once for both sides: the request names them (app/turns/reply_polish.py
# build_polish_payload) and check_fact_preservation holds the digest to them, so the two never drift apart.
DIGEST_KEEP_RATE = 0.2
DIGEST_KEEP_MOST = 5
DIGEST_LEAD_MOST = 3

_UUID_RE = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_DATE_TIME_RE = re.compile(r"\b20\d{2}[-/]\d{1,2}[-/]\d{1,2}\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")
_PCT_RE = re.compile(
    r"(?<![0-9A-Za-z_.])([+-]?\d{1,3}(?:,\d{3})*(?:\.\d+)?|[+-]?\d+(?:\.\d+)?)[ \t]*(%|％|pp\b|个?百分点)",
    re.I,
)
_RATIO_RE = re.compile(r"(?<![0-9A-Za-z_./:-])(\d{1,5})[ \t]*/[ \t]*(\d{1,5})(?![0-9A-Za-z_./:%-])")
_COMMIT_RE = re.compile(r"(?<![0-9A-Za-z_./:-])([0-9a-f]{7,12}|[0-9a-f]{40})(?![0-9A-Za-z_./:-])")
_CASE_CHAIN_RE = re.compile(
    r"(?<![0-9A-Za-z_])(?:b\d+[_/-])?case[_ \t]?(\d{2,4})((?:[ \t]*[/、,，][ \t]*\d{2,4})*)(?![0-9A-Za-z_])",
    re.I,
)
_TOPIC_ID_RE = re.compile(r"(?<![0-9A-Za-z_])(T\d{3,4})(?![0-9A-Za-z_])")
_MR_CHAIN_RE = re.compile(r"(?<![0-9A-Za-z_])MR[ \t]*!?(\d{2,5})((?:[ \t]*/[ \t]*\d{2,5})*)(?![0-9A-Za-z_])", re.I)
_ANY_NUM_RE = re.compile(r"(?<![0-9A-Za-z_.])(\d{1,3}(?:,\d{3})*(?:\.\d+)?|\d+(?:\.\d+)?)(?![0-9A-Za-z_.])")
_WAN_NUM_RE = re.compile(r"(?<![0-9A-Za-z_.])(\d+(?:\.\d+)?)[ \t]*万")
_RICH_FIGURE_RE = re.compile(r"^\s*```figure\b", re.M | re.I)
_RICH_UI_RE = re.compile(r"^\s*```ui\b", re.M | re.I)
_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]+\)")
_RICH_FENCE_RE = re.compile(r"^[ \t]*```(?:figure|ui)\b.*?^[ \t]*```[ \t]*$", re.M | re.S | re.I)


def plain_zi(text: str) -> int:
    """How many 字 a reader reads of ``text`` (core/text.py zi_count): its ```figure and ```ui blocks and its images are
    drawn, not read, and a link reads as its words."""
    words = _MD_IMAGE_RE.sub(" ", _RICH_FENCE_RE.sub(" ", str(text or "")))
    words = re.sub(r"https?://\S+", " ", _MD_LINK_LABEL_RE.sub(r"\1", words))
    return zi_count(" ".join(words.split()))


def plain_budget(draft: str) -> int:
    """How many 字 the digest of ``draft`` aims at (PLAIN_TIERS)."""
    size = plain_zi(draft)
    return next((target for most, target in PLAIN_TIERS if size <= most), PLAIN_TOP)


@dataclasses.dataclass(frozen=True)
class FactAnchors:
    """Normalized key numbers and identifiers extracted from a reply."""

    percentages: tuple[str, ...] = ()
    ratios: tuple[str, ...] = ()
    commits: tuple[str, ...] = ()
    ids: tuple[str, ...] = ()
    lead_critical: tuple[str, ...] = ()
    numbers: frozenset[str] = frozenset()


@dataclasses.dataclass(frozen=True)
class FactCheckResult:
    """Outcome of deterministic fact-preservation verification between raw and polished text."""

    ok: bool
    reason: str
    detail: str
    preservation_rate: float
    total_anchors: int
    preserved_anchors: int
    missing: tuple[str, ...] = ()
    invented: tuple[str, ...] = ()


def _norm_number(raw: str) -> str:
    cleaned = raw.replace(",", "").strip()
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    neg = cleaned.startswith("-")
    body = cleaned[1:] if neg else cleaned
    if "." in body:
        body = body.rstrip("0").rstrip(".")
    body = body.lstrip("0") or "0"
    if body == "0":
        return "0"
    return f"-{body}" if neg else body


def _fact_scan_text(text: str) -> str:
    """Prepare text for fact anchor extraction: keep inline code & numbers, drop URLs, paths, UUIDs and timestamps."""
    s = str(text or "")
    s = s.replace("，", ",").replace("％", "%").replace("（", "(").replace("）", ")")
    s = s.replace("－", "-").replace("–", "-")
    s = _MD_LINK_LABEL_RE.sub(r"\1", s)
    s = LINK_FULL_RE.sub(" ", s)
    s = PATH_RE.sub(" ", s)
    s = _UUID_RE.sub(" ", s)
    s = _DATE_TIME_RE.sub(" ", s)
    return s


def _extract_from_cleaned(cleaned: str) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...], tuple[str, ...], frozenset[str]]:
    pcts: list[str] = []
    for match in _PCT_RE.finditer(cleaned):
        val = _norm_number(match.group(1))
        unit = "%" if match.group(2) in ("%", "％") else "pp"
        pcts.append(f"{val}{unit}")

    commits: list[str] = []
    for match in _COMMIT_RE.finditer(cleaned):
        tok = match.group(1)
        if any(c.isdigit() for c in tok) and any("a" <= c <= "f" for c in tok):
            commits.append(tok)

    ids: list[str] = []
    id_spans: list[tuple[int, int]] = []
    for match in _CASE_CHAIN_RE.finditer(cleaned):
        id_spans.append(match.span())
        ids.append(f"case{match.group(1).lower()}")
        tail = match.group(2) or ""
        for part in re.split(r"[/、,，]+", tail):
            digits = part.strip()
            if digits:
                ids.append(f"case{digits.lower()}")
    for match in _TOPIC_ID_RE.finditer(cleaned):
        ids.append(match.group(1))
    for match in _MR_CHAIN_RE.finditer(cleaned):
        id_spans.append(match.span())
        ids.append(f"MR {match.group(1)}")
        tail = match.group(2) or ""
        for part in tail.split("/"):
            digits = part.strip()
            if digits:
                ids.append(f"MR {digits}")

    ratios: list[str] = []
    ratio_source = cleaned
    if id_spans:
        chars = list(cleaned)
        for start, end in id_spans:
            for pos in range(start, end):
                chars[pos] = " "
        ratio_source = "".join(chars)
    for match in _RATIO_RE.finditer(ratio_source):
        num_s, den_s = match.group(1), match.group(2)
        if (len(num_s) > 1 and num_s.startswith("0")) or den_s.startswith("0"):
            continue
        if int(den_s) == 0:
            continue
        ratios.append(f"{int(num_s)}/{int(den_s)}")

    numbers: set[str] = set()
    for match in _ANY_NUM_RE.finditer(cleaned):
        numbers.add(_norm_number(match.group(1)))
    for match in _WAN_NUM_RE.finditer(cleaned):
        try:
            scaled = float(match.group(1)) * 10000
            numbers.add(_norm_number(f"{scaled:.4f}"))
        except ValueError:
            continue

    return (
        tuple(dict.fromkeys(pcts)),
        tuple(dict.fromkeys(ratios)),
        tuple(dict.fromkeys(commits)),
        tuple(dict.fromkeys(ids)),
        frozenset(numbers),
    )


def extract_fact_anchors(text: str) -> FactAnchors:
    """Extract normalized percentages/pp, ratios, commit short SHAs, key IDs, and raw numbers."""
    raw = str(text or "")
    cleaned = _fact_scan_text(raw)
    pcts, ratios, commits, ids, numbers = _extract_from_cleaned(cleaned)
    lead_cleaned = _fact_scan_text(raw[:FACT_LEAD_CHARS])
    l_pcts, l_ratios, l_commits, _, _ = _extract_from_cleaned(lead_cleaned)
    lead_critical = tuple(dict.fromkeys((*l_pcts, *l_ratios, *l_commits)))
    return FactAnchors(
        percentages=pcts,
        ratios=ratios,
        commits=commits,
        ids=ids,
        lead_critical=lead_critical,
        numbers=numbers,
    )


@dataclasses.dataclass(frozen=True)
class DigestKeep:
    """What a digest must carry over from its draft (DIGEST_*): ``need`` of the ``critical`` figures, ``lead_need`` of
    the ``lead`` ones in its opening, and one of the ``commits`` and one of the ``ids`` when there are any. A zero need
    or an empty tuple asks for nothing."""

    critical: tuple[str, ...] = ()
    need: int = 0
    lead: tuple[str, ...] = ()
    lead_need: int = 0
    commits: tuple[str, ...] = ()
    ids: tuple[str, ...] = ()


def digest_keep(draft: str) -> DigestKeep:
    """What a digest of ``draft`` must keep, counted outside code and <details> (a folded table's figures are not)."""
    shown = extract_fact_anchors(DETAILS_RE.sub(" ", FENCE_RE.sub(" ", str(draft or "").strip())))
    critical = tuple(dict.fromkeys((*shown.percentages, *shown.ratios, *shown.commits)))
    need = 1 if len(critical) <= 2 else min(DIGEST_KEEP_MOST, max(2, math.ceil(len(critical) * DIGEST_KEEP_RATE)))
    lead = shown.lead_critical
    return DigestKeep(
        critical=critical,
        need=need if critical else 0,
        lead=lead,
        lead_need=min(DIGEST_LEAD_MOST, math.ceil(len(lead) / 2)) if len(lead) >= 2 else 0,
        commits=shown.commits,
        ids=shown.ids,
    )


def _ratio_matches_pct(pct_token: str, allowed_ratios: set[str]) -> bool:
    if not pct_token.endswith("%"):
        return False
    try:
        target = abs(float(pct_token[:-1]))
    except ValueError:
        return False
    for ratio in allowed_ratios:
        num_s, den_s = ratio.split("/", 1)
        den = int(den_s)
        if den <= 0:
            continue
        derived = (int(num_s) * 100.0) / den
        if abs(derived - target) <= 0.15:
            return True
    return False


def _pct_in_allowed(token: str, allowed_pcts: set[str], allowed_numbers: set[str], allowed_ratios: set[str]) -> bool:
    if token in allowed_pcts:
        return True
    unit = "pp" if token.endswith("pp") else "%"
    core = token[:-len(unit)]
    unsigned = core[1:] if core.startswith("-") else core
    if unsigned in allowed_numbers:
        return True
    if unit == "%" and _ratio_matches_pct(token, allowed_ratios):
        return True
    return False


def _commit_matches(token: str, allowed_commits: Iterable[str]) -> bool:
    for other in allowed_commits:
        if token.startswith(other) or other.startswith(token):
            return True
    return False


def _critical_present(anchor: str, cand: FactAnchors) -> bool:
    if anchor in cand.percentages or anchor in cand.ratios:
        return True
    if _commit_matches(anchor, cand.commits):
        return True
    if "/" in anchor:
        num_s, den_s = anchor.split("/", 1)
        if num_s == den_s and num_s in cand.numbers:
            return True
        if len(num_s) >= 3 and len(den_s) >= 3 and num_s in cand.numbers and den_s in cand.numbers:
            return True
    if anchor.endswith("pp") or anchor.endswith("%"):
        unit = "pp" if anchor.endswith("pp") else "%"
        core = anchor[:-len(unit)]
        unsigned = core[1:] if core.startswith("-") else core
        if f"{unsigned}{unit}" in cand.percentages:
            return True
    return False


# What a rewrite must not turn round besides its numbers: whether a step the owner acts on was done (没部署 → 已部署) and
# who does or decides it (要你来定 → 我来定). A negation said after the step (部署还没做) counts as one; a step the rewrite
# leaves out is not turned round, only shorter.
_STEP = r"部署|上线|合入|合进|提交|推送|发布|发送|测试|实测|验证|通过|跑通|删除|回滚"
_STEP_RE = re.compile(_STEP)
_NEGATED_STEP_RE = re.compile(
    rf"(?:没有?|未|尚未|还没有?|并未|不|别|无需|不用|不必)[^，。；;,\n]{{0,3}}?({_STEP})"
    rf"|({_STEP})(?:还没|尚未|还未|也没|都没|未|失败|没过|没通过|未通过|没成功)")
_ACTOR_RE = re.compile(rf"(我|你|用户)(?:来|去|会|要|已|已经|先|再|自己|亲自)?(确认|决定|拍板|定|点头|{_STEP})")


def polarity_flip(original: str, candidate: str) -> str:
    """What ``candidate`` turned round of ``original`` ('' for nothing): a step negated in one and said in the other
    without a negation, or a step done or decided by someone else (我、你、用户) than the original says."""
    orig_neg = {a or b for a, b in _NEGATED_STEP_RE.findall(original)}
    cand_neg = {a or b for a, b in _NEGATED_STEP_RE.findall(candidate)}
    mentioned = set(_STEP_RE.findall(candidate))
    flipped = [f"“{step}”原稿是否定，改写成了肯定" for step in sorted(orig_neg - cand_neg) if step in mentioned]
    flipped += [f"“{step}”原稿没有否定，改写成了否定" for step in sorted(cand_neg - orig_neg)]
    orig_actors, cand_actors = {}, {}
    for actors, text in ((orig_actors, original), (cand_actors, candidate)):
        for who, act in _ACTOR_RE.findall(text):
            actors.setdefault(act, set()).add(who)
    flipped += [f"“{act}”原稿是{'、'.join(sorted(orig_actors[act]))}，改写成了{'、'.join(sorted(whom))}"
                for act, whom in sorted(cand_actors.items()) if act in orig_actors and not whom & orig_actors[act]]
    return "；".join(flipped)


def check_fact_preservation(original: str, candidate: str, request: str = "") -> FactCheckResult:
    """Verify a polished reply preserves key numbers/IDs without inventing or mutating critical figures."""
    orig_text = str(original or "").strip()
    cand_text = str(candidate or "").strip()
    min_len = FACT_MIN_LONG_CANDIDATE_CHARS if len(orig_text) >= TRIAGE_MIN_CHARS else FACT_MIN_CANDIDATE_CHARS
    if len(cand_text) < min_len:
        return FactCheckResult(False, "too_short", f"改写稿过短（{len(cand_text)} 字）", 0.0, 0, 0)
    budget = plain_budget(orig_text)
    cap = min(PLAIN_MAX_ZI, round(budget * PLAIN_SLACK))
    if len(orig_text) > TRIAGE_MIN_CHARS:
        cap = min(cap, round(plain_zi(orig_text) * PLAIN_MAX_RATIO))
    size = plain_zi(cand_text)
    if size > cap:
        return FactCheckResult(False, "too_long", f"简版 {size} 字，超过上限 {cap} 字（目标 {budget} 字以内）", 1.0, 0, 0)

    # Protect special rich blocks and embedded images so polishing never silently strips visual output.
    for label, pattern in (("figure 块", _RICH_FIGURE_RE), ("ui 块", _RICH_UI_RE), ("图片", _MD_IMAGE_RE)):
        orig_n, cand_n = len(pattern.findall(orig_text)), len(pattern.findall(cand_text))
        if orig_n > 0 and cand_n < orig_n:
            return FactCheckResult(False, "rich_block_lost", f"丢失{label}（{orig_n} -> {cand_n}）", 0.0, orig_n, cand_n)

    orig = extract_fact_anchors(orig_text)
    req = extract_fact_anchors(request) if request else FactAnchors()
    cand = extract_fact_anchors(cand_text)

    allowed_pcts = set(orig.percentages) | set(req.percentages)
    allowed_ratios = set(orig.ratios) | set(req.ratios)
    allowed_commits = set(orig.commits) | set(req.commits)
    allowed_ids = set(orig.ids) | set(req.ids)
    allowed_numbers = set(orig.numbers) | set(req.numbers)
    has_mr_context = bool(re.search(r"\bMR\b|!?\d{2,5}", orig_text + " " + request, re.I)) and bool(
        re.search(r"\bMR\b", orig_text + " " + request, re.I)
    )

    # 1. Reject mutated or fabricated critical percentages, ratios, commits, and IDs.
    invented_pcts = [p for p in cand.percentages if not _pct_in_allowed(p, allowed_pcts, allowed_numbers, allowed_ratios)]
    if invented_pcts:
        return FactCheckResult(
            False, "mutated_numbers", f"改写稿出现原稿未出现的百分比/百分点（{'、'.join(invented_pcts[:4])}）",
            0.0, len(orig.percentages), 0, invented=tuple(invented_pcts[:6]),
        )

    orig_dens = {r.split("/", 1)[1] for r in allowed_ratios}
    invented_ratios: list[str] = []
    for ratio in cand.ratios:
        if ratio in allowed_ratios:
            continue
        num_s, den_s = ratio.split("/", 1)
        if den_s in orig_dens or num_s not in allowed_numbers or den_s not in allowed_numbers:
            invented_ratios.append(ratio)
    if invented_ratios:
        return FactCheckResult(
            False, "mutated_ratios", f"改写稿出现原稿未出现的分数（{'、'.join(invented_ratios[:4])}）",
            0.0, len(orig.ratios), 0, invented=tuple(invented_ratios[:6]),
        )

    invented_commits = [c for c in cand.commits if not _commit_matches(c, allowed_commits)]
    if invented_commits:
        return FactCheckResult(
            False, "mutated_commits", f"改写稿出现原稿未出现的提交短号（{'、'.join(invented_commits[:4])}）",
            0.0, len(orig.commits), 0, invented=tuple(invented_commits[:6]),
        )

    invented_ids: list[str] = []
    for ident in cand.ids:
        if ident in allowed_ids:
            continue
        if ident.startswith("MR ") and has_mr_context and ident[3:] in allowed_numbers:
            continue
        invented_ids.append(ident)
    if invented_ids:
        return FactCheckResult(
            False, "mutated_ids", f"改写稿出现原稿未出现的题号或标识（{'、'.join(invented_ids[:4])}）",
            0.0, len(orig.ids), 0, invented=tuple(invented_ids[:6]),
        )

    # 2. Reject a digest that lost what decides (digest_keep: the figures, the commit, the opening conclusion's
    # numbers, an id) or turned the meaning round. Every such problem is reported at once, so the retry fixes them all
    # instead of mending one and dropping another; ``reason`` names the first.
    keep = digest_keep(orig_text)
    missing_crit = tuple(a for a in keep.critical if not _critical_present(a, cand))
    crit_total = len(keep.critical)
    kept = crit_total - len(missing_crit)
    crit_rate = round(kept / crit_total, 4) if crit_total else 1.0
    problems: list[tuple[str, str, tuple[str, ...]]] = []
    if kept < keep.need:
        problems.append(("critical_loss", f"核心实测数字/提交号丢失过多（保留 {kept}/{crit_total}，至少要 {keep.need} 个，"
                                          f"缺 {_listed(missing_crit, 5)}）", missing_crit))
    if keep.commits and not any(_commit_matches(c, cand.commits) for c in keep.commits):
        problems.append(("commits_loss", f"提交短号全部丢失（原稿 {len(keep.commits)} 个，如 {'、'.join(keep.commits[:3])}），"
                                          "至少留最关键的一个", keep.commits))
    lead_missing = tuple(a for a in keep.lead if not _critical_present(a, cand))
    if len(keep.lead) - len(lead_missing) < keep.lead_need:
        problems.append(("lead_loss", f"开头结论核心数字丢失过多（保留 {len(keep.lead) - len(lead_missing)}/{len(keep.lead)}，"
                                       f"至少要 {keep.lead_need} 个，缺 {_listed(lead_missing, 4)}）", lead_missing))
    if keep.ids and not any(ident in cand.ids for ident in keep.ids):
        problems.append(("ids_loss", f"原稿关键题号/标识全部丢失（共 {len(keep.ids)} 个，如 {'、'.join(keep.ids[:3])}）",
                         keep.ids))
    flipped = polarity_flip(orig_text, cand_text)
    if flipped:
        problems.append(("polarity_flip", f"改写稿改反了意思（{flipped}）", ()))
    if problems:
        missing = tuple(dict.fromkeys(a for _, _, lost in problems for a in lost))
        return FactCheckResult(False, problems[0][0], "；".join(detail for _, detail, _ in problems), crit_rate,
                               crit_total, kept, missing=missing[:8])

    return FactCheckResult(True, "", "ok", crit_rate, crit_total, kept, missing=missing_crit[:8])


def _listed(items: tuple[str, ...], most: int) -> str:
    """The first ``most`` of ``items`` joined with 、, and how many there are in all when that leaves some out."""
    shown = "、".join(items[:most])
    return f"{shown} 等 {len(items)} 个" if len(items) > most else shown
