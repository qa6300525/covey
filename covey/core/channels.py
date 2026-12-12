"""Channel-agnostic contracts, optional traits, fence-safe text splitting, Markdown cleaning, and option matching.

Pure standard library module shared by core, app/channels, and tests. Defines the minimum
``ChannelAdapter`` contract, explicit tri-state ``SendResult`` (``SENT`` | ``NOT_SENT`` | ``UNCERTAIN``),
canonical inbound/outbound envelopes, and pure text degradation algorithms for plain-text channels.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import re
from typing import Any, Literal, Protocol, runtime_checkable
import unicodedata

from covey.core import channel_ids, look

SEND_SENT = "SENT"
SEND_NOT_SENT = "NOT_SENT"
SEND_UNCERTAIN = "UNCERTAIN"
SEND_OUTCOMES = frozenset({SEND_SENT, SEND_NOT_SENT, SEND_UNCERTAIN})

CHANNEL_STATES = frozenset({
    "stopped",
    "starting",
    "connected",
    "disconnected",
    "auth_expired",
    "rate_limited",
    "error",
})


@dataclass(frozen=True)
class ChannelCapabilities:
    """Declared feature flags and limits of one messaging channel."""

    format: Literal["markdown", "plain"] = "plain"
    max_text: int = 4000
    asks: Literal["buttons", "text", "none"] = "text"
    rich_cards: bool = False
    cardkit_stream: bool = False
    threads: bool = False
    reactions: bool = False
    pins: bool = False
    menus: bool = False
    typing: bool = False
    edit_message: bool = False
    recall: bool = False
    images_in: bool = False
    files_in: bool = False
    voice_in: bool = False
    images_out: bool = False
    files_out: bool = False
    supports_group: bool = False
    impersonates_owner: bool = False
    reply_window_hours: int = 0


FEISHU_OFFICIAL_CAPABILITIES = ChannelCapabilities(
    format="markdown",
    max_text=6000,
    asks="buttons",
    rich_cards=True,
    cardkit_stream=True,
    threads=True,
    reactions=True,
    pins=True,
    menus=True,
    typing=False,
    edit_message=False,
    recall=True,
    images_in=True,
    files_in=True,
    voice_in=True,
    images_out=True,
    files_out=True,
    supports_group=True,
    reply_window_hours=0,
)

PLAIN_TEXT_CAPABILITIES = ChannelCapabilities(
    format="plain",
    max_text=3500,
    asks="text",
    typing=True,
    images_in=True,
    files_in=True,
    voice_in=True,
    images_out=True,
    files_out=True,
    supports_group=False,
    reply_window_hours=24,
)


@dataclass(frozen=True)
class ChannelTarget:
    """Routing destination for one outbound channel message."""

    channel: str
    account_id: str = ""
    chat_id: str = ""
    raw_peer_id: str = ""
    reply_to_message_id: str = ""
    thread_id: str = ""


@dataclass(frozen=True)
class AttachmentRef:
    """Bounded metadata of an inbound or outbound media attachment."""

    kind: Literal["image", "file", "voice", "audio", "video"]
    path: str = ""
    name: str = ""
    mime: str = ""
    size: int = 0


@dataclass(frozen=True)
class CanonicalInboundEvent:
    """Normalized inbound message delivered by any channel into the Bridge ingress."""

    channel: str
    account_id: str
    event_id: str
    message_id: str
    chat_id: str
    actor_id: str
    text: str = ""
    chat_type: Literal["p2p", "group"] = "p2p"
    is_owner: bool = False
    raw_peer_id: str = ""
    raw_actor_id: str = ""
    raw_message_id: str = ""
    reply_to_message_id: str = ""
    thread_id: str = ""
    quoted_text: str = ""
    bot_mentioned: bool = False
    attachments: tuple[AttachmentRef, ...] = ()
    unsupported_media: tuple[str, ...] = ()
    timestamp: float = 0.0
    space_mode: Literal["shared", "isolated"] = "shared"
    audience: Literal["", "self", "external"] = ""
    chat_title: str = ""

    @property
    def reply_target(self) -> ChannelTarget:
        """Build the default outbound target replying to this inbound event."""
        return ChannelTarget(
            channel=self.channel,
            account_id=self.account_id,
            chat_id=self.chat_id,
            raw_peer_id=self.raw_peer_id,
            reply_to_message_id=self.message_id,
            thread_id=self.thread_id,
        )

    def inferred_channel(self) -> str:
        """Return declared channel or fall back to ID namespace inference."""
        return self.channel or channel_ids.parse_channel(self.message_id) or channel_ids.parse_channel(self.chat_id)


def is_isolated_external_session(
    chat_type: str = "p2p",
    audience: str = "",
    impersonates_owner: bool = False,
) -> bool:
    """Return True when an external channel session must keep intermediate states private.

    Any conversation explicitly marked ``audience="external"``, any group chat not marked
    ``audience="self"``, or any channel that posts as the owner (``impersonates_owner=True``)
    unless explicitly marked ``audience="self"`` is treated as an isolated external session:
    only the final completed answer may go back to the source chat.
    """
    norm_audience = str(audience or "").strip().lower()
    if norm_audience == "external":
        return True
    if norm_audience == "self":
        return False
    norm_chat_type = str(chat_type or "p2p").strip().lower()
    if norm_chat_type == "group":
        return True
    return bool(impersonates_owner)


@dataclass(frozen=True)
class OutboundMessage:
    """Channel-agnostic outbound payload sent through ``ChannelAdapter.send``."""

    text: str
    kind: Literal["answer", "note", "ask", "push"] = "answer"
    reply_to: str = ""
    attachments: tuple[AttachmentRef, ...] = ()
    format: Literal["markdown", "plain"] = "plain"
    card: Any = None


@dataclass(frozen=True)
class SendResult:
    """Explicit tri-state outcome of one outbound channel send."""

    outcome: Literal["SENT", "NOT_SENT", "UNCERTAIN"]
    message_id: str = ""
    retryable: bool = False
    error_code: str = ""
    error_text: str = ""

    def __post_init__(self) -> None:
        if self.outcome not in SEND_OUTCOMES:
            raise ValueError(f"invalid send outcome: {self.outcome!r}")

    @property
    def ok(self) -> bool:
        return self.outcome == SEND_SENT

    @property
    def should_retry(self) -> bool:
        return self.outcome == SEND_NOT_SENT and self.retryable


@dataclass(frozen=True)
class ChannelStatus:
    """Point-in-time health snapshot of one channel adapter."""

    channel_id: str
    state: Literal["stopped", "starting", "connected", "disconnected", "auth_expired", "rate_limited", "error"] = "stopped"
    account_id: str = ""
    detail: str = ""
    error_code: str = ""
    updated_at: float = 0.0

    def __post_init__(self) -> None:
        if self.state not in CHANNEL_STATES:
            raise ValueError(f"invalid channel state: {self.state!r}")

    @property
    def ready(self) -> bool:
        return self.state == "connected"


@runtime_checkable
class ChannelAdapter(Protocol):
    """Minimum transport contract implemented by every first-class and plugin channel."""

    @property
    def channel_id(self) -> str: ...

    @property
    def capabilities(self) -> ChannelCapabilities: ...

    def start(self, on_inbound: Callable[[CanonicalInboundEvent], None]) -> None: ...

    def stop(self) -> None: ...

    def send(self, target: ChannelTarget, ref: str, outbound: OutboundMessage) -> SendResult: ...

    def status(self) -> ChannelStatus: ...


@runtime_checkable
class RichCardAdapter(Protocol):
    """Optional trait for channels that render interactive rich cards (e.g. Feishu official bot)."""

    def deliver_card(self, op: Any, **kwargs: Any) -> Any: ...

    def publish_card(self, ctx: Any, chat_id: str, event_id: str, card: Any, source_message: str = "", **kwargs: Any) -> Any: ...

    def patch_or_tell(self, message_id: str, card: Any, **kwargs: Any) -> bool: ...

    def cardkit(self, method: str, path: str, data: Any, **kwargs: Any) -> Any: ...


@runtime_checkable
class CardKitStreamAdapter(Protocol):
    """Optional trait for channels supporting streaming card updates."""

    def stream_update(self, card_id: str, content: str, *, sequence: int, key: str) -> Any: ...


@runtime_checkable
class ReactionAdapter(Protocol):
    """Optional trait for channels supporting emoji reactions."""

    def react(self, message_id: str, emoji: str) -> str: ...

    def unreact(self, message_id: str, reaction_id: str) -> bool: ...

    def reaction_ids(self, message_id: str, emoji: str) -> list[str] | None: ...


@runtime_checkable
class PinAdapter(Protocol):
    """Optional trait for channels supporting pinned messages."""

    def pin(self, message_id: str) -> bool: ...

    def unpin(self, message_id: str) -> bool: ...


@runtime_checkable
class MenuAdapter(Protocol):
    """Optional trait for channels supporting custom bot menus."""

    def sync_menu(self) -> bool: ...


# ---------------------------------------------------------------------------
# Fence-safe text splitter (four-tier boundary protection)
# ---------------------------------------------------------------------------

_FENCE_OPEN_RE = re.compile(r"^[ \t]{0,3}(`{3,}|~{3,})([^\n]*)$")
_INLINE_LINK_RE = re.compile(r"!?\[[^\]\n]*\]\([^\)\n]*\)")
_BREAK_PUNCT = frozenset("。！？；，、.?!;,:）】》」』”’")
_VS_AND_JOINERS = frozenset({"\u200d", "\ufe0e", "\ufe0f"})


def _is_regional_indicator(ch: str) -> bool:
    code = ord(ch)
    return 0x1F1E6 <= code <= 0x1F1FF


def _is_skin_tone_modifier(ch: str) -> bool:
    code = ord(ch)
    return 0x1F3FB <= code <= 0x1F3FF


def _safe_grapheme_floor(text: str, limit: int) -> int:
    """Return the largest index ``<= limit`` that does not cut inside an extended grapheme cluster."""
    if limit >= len(text):
        return len(text)
    if limit <= 0:
        return 0
    idx = limit
    while idx > 0:
        nxt = text[idx]
        prev = text[idx - 1]
        if (
            unicodedata.combining(nxt)
            or nxt in _VS_AND_JOINERS
            or _is_skin_tone_modifier(nxt)
            or prev == "\u200d"
            or (prev == "\r" and nxt == "\n")
        ):
            idx -= 1
            continue
        if _is_regional_indicator(prev) and _is_regional_indicator(nxt):
            run = 0
            pos = idx - 1
            while pos >= 0 and _is_regional_indicator(text[pos]):
                run += 1
                pos -= 1
            if run % 2 == 1:
                idx -= 1
                continue
        break
    if idx > 0:
        return idx
    # Single cluster longer than limit: advance to the end of the first cluster so splitting always progresses.
    end = 1
    while end < len(text):
        ch = text[end]
        prev = text[end - 1]
        if unicodedata.combining(ch) or ch in _VS_AND_JOINERS or _is_skin_tone_modifier(ch) or prev == "\u200d":
            end += 1
            continue
        break
    return end


def _scan_fence_state(text: str, initial: tuple[str, str] | None = None) -> tuple[str, str] | None:
    """Track active Markdown code fence ``(fence_marker, info_string)`` across ``text``."""
    state = initial
    for line in text.splitlines():
        match = _FENCE_OPEN_RE.match(line)
        if not match:
            continue
        marker, info = match.group(1), match.group(2).strip()
        if state is None:
            state = (marker, info)
        else:
            open_marker, _ = state
            if marker[0] == open_marker[0] and len(marker) >= len(open_marker) and not info:
                state = None
    return state


def _avoid_inline_syntax(text: str, cut: int, floor: int) -> int:
    """Pull ``cut`` back if it lands inside an inline code span or Markdown link on the same line."""
    line_start = text.rfind("\n", 0, cut) + 1
    line_end = text.find("\n", cut)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end]
    rel = cut - line_start

    # Protect Markdown links / images [label](url).
    for match in _INLINE_LINK_RE.finditer(line):
        if match.start() < rel < match.end():
            candidate = line_start + match.start()
            if candidate >= floor:
                return candidate

    # Protect inline backtick spans `code`.
    pos = 0
    while pos < len(line):
        if line[pos] != "`":
            pos += 1
            continue
        end_open = pos
        while end_open < len(line) and line[end_open] == "`":
            end_open += 1
        ticks = line[pos:end_open]
        close = line.find(ticks, end_open)
        if close == -1:
            break
        span_end = close + len(ticks)
        if pos < rel < span_end:
            candidate = line_start + pos
            if candidate >= floor:
                return candidate
        pos = span_end
    return cut


def _pick_split_point(text: str, limit: int, in_fence: bool) -> int:
    """Choose a split point ``<= limit`` using paragraph -> newline -> whitespace/punct -> inline -> grapheme tiers."""
    if len(text) <= limit:
        return len(text)
    safe_limit = _safe_grapheme_floor(text, limit)
    min_floor = max(1, safe_limit * 2 // 5)

    # Tier 1: paragraph break or newline.
    para = text.rfind("\n\n", min_floor, safe_limit + 1)
    if para != -1:
        return para + 1
    nl = text.rfind("\n", min_floor, safe_limit + 1)
    if nl != -1:
        return nl + 1

    # Tier 2: whitespace or CJK/ASCII punctuation.
    if not in_fence:
        for idx in range(safe_limit, min_floor - 1, -1):
            ch = text[idx - 1]
            if ch in (" ", "\t") or ch in _BREAK_PUNCT:
                adjusted = _avoid_inline_syntax(text, idx, min_floor)
                return _safe_grapheme_floor(text, adjusted)

    # Tier 3 & 4: avoid splitting inline Markdown spans, then grapheme cluster floor.
    adjusted = safe_limit if in_fence else _avoid_inline_syntax(text, safe_limit, min_floor)
    return _safe_grapheme_floor(text, adjusted)


def split_text_safe(
    text: str,
    max_chars: int = 3500,
    *,
    max_segments: int = 0,
    overflow_note: str = "",
) -> list[str]:
    """Split ``text`` into chunks ``<= max_chars`` preserving Markdown code fences and grapheme boundaries.

    When ``max_segments > 0`` and more chunks are needed, keeps the first ``max_segments`` chunks and
    appends an explicit omission marker (plus optional ``overflow_note``) to the final chunk.
    """
    if max_chars < 1:
        raise ValueError("max_chars must be >= 1")
    source = str(text or "")
    if not source:
        return []
    if len(source) <= max_chars:
        return [source]

    segments: list[str] = []
    remaining = source
    active_fence: tuple[str, str] | None = None

    while remaining:
        reopen = ""
        if active_fence is not None:
            marker, info = active_fence
            reopen = f"{marker}{info}\n" if info else f"{marker}\n"

        if len(reopen) + len(remaining) <= max_chars:
            chunk = reopen + remaining
            segments.append(chunk)
            break

        # Reserve worst-case room for closing a fence if the slice ends inside one.
        close_reserve = (1 + len(active_fence[0])) if active_fence is not None else 4
        budget = max_chars - len(reopen) - close_reserve
        if budget < 1:
            # Extreme tiny max_chars fallback: drop reopen prefix and advance by at least one grapheme.
            reopen = ""
            cut = _safe_grapheme_floor(remaining, max_chars)
            segments.append(remaining[:cut])
            remaining = remaining[cut:]
            active_fence = _scan_fence_state(segments[-1], active_fence)
            continue

        cut = _pick_split_point(remaining, budget, in_fence=active_fence is not None)
        if cut <= 0:
            cut = _safe_grapheme_floor(remaining, budget)
        piece = remaining[:cut]
        rest = remaining[cut:]
        end_fence = _scan_fence_state(piece, active_fence)

        # If a fence opened inside ``piece`` with a longer marker than the 4-char default reserve,
        # shrink ``piece`` slightly so the closing marker fits within ``max_chars``.
        if end_fence is not None:
            closing = "\n" + end_fence[0]
            if len(reopen) + len(piece) + len(closing) > max_chars:
                tighter = max_chars - len(reopen) - len(closing)
                if tighter >= 1:
                    cut = _pick_split_point(remaining, tighter, in_fence=active_fence is not None)
                    piece = remaining[:cut]
                    rest = remaining[cut:]
                    end_fence = _scan_fence_state(piece, active_fence)
            if end_fence is not None:
                closing = "\n" + end_fence[0]
                if len(reopen) + len(piece.rstrip("\n")) + len(closing) <= max_chars:
                    chunk = reopen + piece.rstrip("\n") + closing
                else:
                    chunk = reopen + piece
            else:
                chunk = reopen + piece
        else:
            chunk = reopen + piece

        segments.append(chunk)
        if end_fence is None:
            remaining = rest.lstrip("\n")
        else:
            remaining = rest[1:] if rest.startswith("\n") else rest
        active_fence = end_fence if remaining else None

    if max_segments > 0 and len(segments) > max_segments:
        omitted = len(segments) - max_segments
        note = str(overflow_note or "").strip()
        tail = f"\n\n…（余下 {omitted} 段已省略，{note}）" if note else f"\n\n…（余下 {omitted} 段已省略）"
        kept = segments[:max_segments]
        last = kept[-1]
        if len(last) + len(tail) <= max_chars:
            kept[-1] = last + tail
        else:
            avail = max_chars - len(tail)
            if avail <= 0:
                kept[-1] = tail.strip()[:max_chars]
            else:
                trimmed = last[:_safe_grapheme_floor(last, avail)].rstrip()
                open_after = _scan_fence_state(trimmed)
                if open_after is not None:
                    closing = "\n" + open_after[0]
                    inner_avail = avail - len(closing)
                    if inner_avail > 0:
                        trimmed = last[:_safe_grapheme_floor(last, inner_avail)].rstrip() + closing
                kept[-1] = trimmed + tail
        return kept

    return segments


# ---------------------------------------------------------------------------
# CJK-friendly Markdown cleaner for plain-text channels
# ---------------------------------------------------------------------------

_HEADING_RE = re.compile(r"^[ \t]{0,3}#{1,6}[ \t]+(.+?)[ \t]*#*$")
_TABLE_SEP_RE = re.compile(r"^[ \t]*\|?(?:[ \t]*:?-{3,}:?[ \t]*\|)+[ \t]*:?-{3,}:?[ \t]*\|?[ \t]*$")
_IMAGE_RE = re.compile(r"!\[([^\]\n]*)\]\(([^)\n]+)\)")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\n]+)\)")
_BOLD_STAR_RE = re.compile(r"\*\*([^\n*]+?)\*\*")
_BOLD_UNDER_RE = re.compile(r"(?<![A-Za-z0-9_])__([^\n_]+?)__(?![A-Za-z0-9_])")
_STRIKE_RE = re.compile(r"~~([^\n~]+?)~~")
_ITALIC_STAR_RE = re.compile(r"(?<!\*)\*([^\s*\n](?:[^\n*]*[^\s*\n])?)\*(?!\*)")
_ITALIC_UNDER_RE = re.compile(r"(?<![A-Za-z0-9_])_([^\s_\n](?:[^\n_]*[^\s_\n])?)_(?![A-Za-z0-9_])")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_HR_RE = re.compile(r"^[ \t]{0,3}(?:[-*_][ \t]*){3,}$")


def _clean_plain_line(line: str) -> str | None:
    """Clean one non-code Markdown line into readable plain text; None drops separator rows."""
    if _TABLE_SEP_RE.match(line):
        return None
    if _HR_RE.match(line):
        return "---"
    stripped = line.strip()
    if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") >= 2:
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        line = " · ".join(cell for cell in cells if cell)
    heading = _HEADING_RE.match(line)
    if heading:
        line = f"【{heading.group(1).strip()}】"
    elif line.lstrip().startswith(">"):
        line = line.lstrip()[1:].lstrip()
    line = _IMAGE_RE.sub(lambda m: f"[图片: {m.group(1).strip()}]" if m.group(1).strip() else "[图片]", line)
    line = _LINK_RE.sub(
        lambda m: m.group(2).strip() if m.group(1).strip() == m.group(2).strip() else f"{m.group(1).strip()} ({m.group(2).strip()})",
        line,
    )
    line = _INLINE_CODE_RE.sub(r"\1", line)
    line = _BOLD_STAR_RE.sub(r"\1", line)
    line = _BOLD_UNDER_RE.sub(r"\1", line)
    line = _STRIKE_RE.sub(r"\1", line)
    line = _ITALIC_STAR_RE.sub(r"\1", line)
    line = _ITALIC_UNDER_RE.sub(r"\1", line)
    return line


def clean_markdown_for_plain(text: str, keep_code_fences: bool = True) -> str:
    """Strip Markdown syntax into readable CJK-friendly plain text while preserving code blocks."""
    source = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    if not source.strip():
        return ""
    out: list[str] = []
    fence: tuple[str, str] | None = None
    for line in source.split("\n"):
        match = _FENCE_OPEN_RE.match(line)
        if match:
            marker, info = match.group(1), match.group(2).strip()
            if fence is None:
                fence = (marker, info)
                if keep_code_fences:
                    out.append(line)
                continue
            if marker[0] == fence[0][0] and len(marker) >= len(fence[0]) and not info:
                fence = None
                if keep_code_fences:
                    out.append(line)
                continue
        if fence is not None:
            out.append(line)
            continue
        cleaned = _clean_plain_line(line)
        if cleaned is not None:
            out.append(cleaned)
    joined = "\n".join(out)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()


# ---------------------------------------------------------------------------
# Strict numbered option answer matcher
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OptionMatch:
    """Result of matching a plain-text user reply against a question's options."""

    kind: Literal["option", "yes", "no", "ambiguous", "rejected", "free_text"]
    indices: tuple[int, ...] = ()
    labels: tuple[str, ...] = ()
    reason: str = ""
    note: str = ""


_CIRCLED_NUMS = {ch: i for i, ch in enumerate("①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳", 1)}
_CN_NUMS = {
    "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}
_EN_ORDINALS = {
    "first": 1, "1st": 1, "one": 1,
    "second": 2, "2nd": 2, "two": 2,
    "third": 3, "3rd": 3, "three": 3,
    "fourth": 4, "4th": 4, "four": 4,
    "fifth": 5, "5th": 5, "five": 5,
    "sixth": 6, "6th": 6, "six": 6,
    "seventh": 7, "7th": 7, "seven": 7,
    "eighth": 8, "8th": 8, "eight": 8,
    "ninth": 9, "9th": 9, "nine": 9,
    "tenth": 10, "10th": 10, "ten": 10,
}
_YES_WORDS = frozenset({
    "是", "对", "好", "好的", "可以", "行", "同意", "确认", "批准", "允许", "继续", "ok", "okay",
    "yes", "y", "approve", "approved", "confirm", "confirmed", "agree", "sure",
})
_NO_WORDS = frozenset({
    "否", "不", "不要", "不行", "不同意", "拒绝", "取消", "算了", "不用了",
    "no", "n", "reject", "rejected", "cancel", "cancelled", "deny", "denied", "disagree",
})
_ALL_WILDCARDS = frozenset({
    "全部", "全选", "都要", "全都要", "全同意", "都选", "全批准",
    "all", "both", "all of them", "everything",
})
_QUESTION_END_RE = re.compile(r"[?？]\s*$")
_QUESTION_ZH_RE = re.compile(r"(?:吗|呢|行不行|好不好|可以吗|对吗|是不是)\s*$")
_NEGATION_RE = re.compile(
    r"(?:^|[\s，,。；;])(?:不要|不选|别选|别用|不用|不是|排除|除了|不想选|别挑|don't|do\s+not|"
    r"(?:not|no)\s+(?:option\b|#?\d|[a-z\u4e00-\u9fff]))",
    re.IGNORECASE,
)
_LEADING_NEGATION_RE = re.compile(
    r"^(?:不要|不选|别选|别用|不用|不是|排除|除了|不想选|别挑|don't\b|do\s+not\b|not\b|no\s+)",
    re.IGNORECASE,
)
_CONDITIONAL_RE = re.compile(
    r"(?:但是|不过|前提是|只要|除非|但别|但不要|但先|如果|顺便|另外|but\b|except\b|if\b|unless\b|provided\b|only\s+if\b)",
    re.IGNORECASE,
)
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_SINGLE_NUM_RE = re.compile(
    r"^(?:选|选择|第|option\s*|#|\(|（|\[|【)?\s*(\d{1,2}|[①-⑳]|[一二两三四五六七八九十]|"
    r"first|second|third|fourth|fifth|sixth|seventh|eighth|ninth|tenth|"
    r"1st|2nd|3rd|[4-9]th|10th|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"\s*(?:个|项|号|选项|\)|）|\]|】|\.|、)?$",
    re.IGNORECASE,
)
_MULTI_SEP_RE = re.compile(r"[\s,，、;；/+&]+|(?:和|与|以及|and)", re.IGNORECASE)


def _extract_option_labels(options: Sequence[str | Mapping[str, Any]]) -> list[str]:
    labels: list[str] = []
    for item in options:
        if isinstance(item, Mapping):
            labels.append(str(item.get("label") or "").strip())
        else:
            labels.append(str(item or "").strip())
    return labels


def _parse_one_ordinal(token: str) -> int | None:
    cleaned = token.strip().translate(_FULLWIDTH_DIGITS)
    if not cleaned:
        return None
    match = _SINGLE_NUM_RE.fullmatch(cleaned)
    if not match:
        return None
    core = match.group(1).strip()
    if core in _CIRCLED_NUMS:
        return _CIRCLED_NUMS[core]
    if core.isascii() and core.isdigit():
        return int(core)
    if core in _CN_NUMS:
        return _CN_NUMS[core]
    return _EN_ORDINALS.get(core.lower())


def match_option_answer(
    text: str,
    options: Sequence[str | Mapping[str, Any]],
    multiple: bool = False,
) -> OptionMatch:
    """Strictly match a plain-text reply against numbered options.

    Hard-rejects questions (``1?``), negations (``不要 SQLite``), wildcard ``all`` replies,
    out-of-range numbers, and ambiguous label matches. Preserves conditional replies as
    ``free_text`` so conditions are never silently dropped.
    """
    raw = str(text or "").strip()
    if not raw:
        return OptionMatch(kind="rejected", reason="empty")

    labels = _extract_option_labels(options)
    normalized = raw.translate(_FULLWIDTH_DIGITS).strip()
    lower = normalized.lower()

    # Pure yes/no short replies checked before negation guard so bare "不要"/"拒绝"/"no" map to kind="no".
    if lower in _NO_WORDS:
        for idx, label in enumerate(labels):
            bare = look.strip_recommended(label).strip().lower()
            if bare in _NO_WORDS:
                return OptionMatch(kind="option", indices=(idx,), labels=(label,))
        return OptionMatch(kind="no")

    if lower in _YES_WORDS:
        for idx, label in enumerate(labels):
            bare = look.strip_recommended(label).strip().lower()
            if bare in _YES_WORDS:
                return OptionMatch(kind="option", indices=(idx,), labels=(label,))
        return OptionMatch(kind="yes")

    # Hard-reject questions, wildcards, and negations.
    if _QUESTION_END_RE.search(normalized) or _QUESTION_ZH_RE.search(normalized):
        return OptionMatch(kind="rejected", reason="question", note=raw)

    if lower in _ALL_WILDCARDS:
        return OptionMatch(kind="rejected", reason="all_wildcard", note=raw)

    if _LEADING_NEGATION_RE.search(normalized):
        return OptionMatch(kind="rejected", reason="negation", note=raw)

    # Conditional replies keep full original wording instead of collapsing to a bare option.
    if _CONDITIONAL_RE.search(normalized):
        return OptionMatch(kind="free_text", reason="conditional", note=raw)

    if _NEGATION_RE.search(normalized):
        return OptionMatch(kind="rejected", reason="negation", note=raw)

    if not labels:
        return OptionMatch(kind="free_text", note=raw)

    # Single ordinal or multi-ordinal parsing.
    single = _parse_one_ordinal(normalized)
    if single is not None:
        if 1 <= single <= len(labels):
            idx = single - 1
            return OptionMatch(kind="option", indices=(idx,), labels=(labels[idx],))
        return OptionMatch(kind="rejected", reason="out_of_range", note=raw)

    # Split multi-token numeric replies like "1, 3" / "① ②" / "1和2".
    tokens = [tok for tok in _MULTI_SEP_RE.split(normalized) if tok]
    if len(tokens) > 1:
        parsed = [_parse_one_ordinal(tok) for tok in tokens]
        if all(num is not None for num in parsed):
            nums = [num for num in parsed if num is not None]
            if any(num < 1 or num > len(labels) for num in nums):
                return OptionMatch(kind="rejected", reason="out_of_range", note=raw)
            unique: list[int] = []
            for num in nums:
                if num - 1 not in unique:
                    unique.append(num - 1)
            if not multiple and len(unique) > 1:
                return OptionMatch(kind="ambiguous", reason="multiple_in_single", note=raw)
            return OptionMatch(
                kind="option",
                indices=tuple(unique),
                labels=tuple(labels[i] for i in unique),
            )

    # Exact label match (ignoring trailing recommendation suffix and case).
    bare_labels = [look.strip_recommended(label).strip().lower() for label in labels]
    exact = [i for i, bare in enumerate(bare_labels) if bare and (bare == lower or labels[i].lower() == lower)]
    if len(exact) == 1:
        idx = exact[0]
        return OptionMatch(kind="option", indices=(idx,), labels=(labels[idx],))
    if len(exact) > 1:
        return OptionMatch(kind="ambiguous", reason="duplicate_label", note=raw)

    # Unique substring match for non-trivial label phrases (>= 2 chars).
    if len(lower) >= 2:
        hits = [i for i, bare in enumerate(bare_labels) if bare and lower in bare]
        if len(hits) == 1:
            idx = hits[0]
            return OptionMatch(kind="option", indices=(idx,), labels=(labels[idx],))
        if len(hits) > 1:
            return OptionMatch(kind="ambiguous", reason="multiple_label_matches", note=raw)

    return OptionMatch(kind="free_text", note=raw)
