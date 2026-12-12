"""CJK-friendly Markdown cleaner and fence-safe text chunker for WeChat iLink messages."""
from __future__ import annotations

import re

DEFAULT_MAX_TEXT = 3500
_CJK_RE = re.compile(r"[\u2e80-\u9fff\uac00-\ud7af\uf900-\ufaff]")
_DEEP_HEADING_RE = re.compile(r"(?m)^#{5,6}\s+")
_STRIKE_RE = re.compile(r"~~([^~]+)~~")
_EMPHASIS_RE = re.compile(r"(\*{1,3}|_{1,3})([^*_\n]+)(\*{1,3}|_{1,3})")
_IMAGE_RE = re.compile(r"!\[[^\]\n]*\]\([^)\n]*\)")
_BREAK_CHARS = frozenset(" \t\r\n，。！？；：、,.!?;:")


def _filter_plain(segment: str) -> str:
    text = _IMAGE_RE.sub("", segment)
    text = _DEEP_HEADING_RE.sub("", text)
    text = _STRIKE_RE.sub(r"\1", text)

    def _strip_cjk_italic(match: re.Match[str]) -> str:
        left, inner, right = match.group(1), match.group(2), match.group(3)
        if left != right or len(left) == 2 or not _CJK_RE.search(inner):
            return match.group(0)
        return inner

    return _EMPHASIS_RE.sub(_strip_cjk_italic, text)


def _filter_inline(line: str) -> str:
    out: list[str] = []
    rest = line
    while rest:
        start = rest.find("`")
        if start < 0:
            out.append(_filter_plain(rest))
            break
        out.append(_filter_plain(rest[:start]))
        end = start
        while end < len(rest) and rest[end] == "`":
            end += 1
        marker = rest[start:end]
        close_rel = rest[end:].find(marker)
        if close_rel < 0:
            out.append(rest[start:])
            break
        close_idx = end + close_rel + len(marker)
        out.append(rest[start:close_idx])
        rest = rest[close_idx:]
    return "".join(out)


def filter_markdown(md: str) -> str:
    """Clean Markdown constructs WeChat renders poorly while preserving code fences and inline code."""
    out: list[str] = []
    fenced = False
    for line in md.splitlines(keepends=True):
        if line.strip().startswith("```"):
            fenced = not fenced
            out.append(line)
            continue
        if fenced:
            out.append(line)
            continue
        out.append(_filter_inline(line))
    return "".join(out)


def _split_raw(text: str, limit: int) -> list[str]:
    pieces: list[str] = []
    offset = 0
    total = len(text)
    while offset < total:
        end = min(offset + limit, total)
        if end < total:
            while end > offset and (text[end - 1] == "`" or text[end] == "`"):
                end -= 1
            if end == offset:
                end = min(offset + limit, total)
            floor = offset + (limit * 6) // 10
            for cursor in range(end, floor, -1):
                if text[cursor - 1] in _BREAK_CHARS:
                    end = cursor
                    break
        pieces.append(text[offset:end])
        offset = end
    return pieces


def chunk_text(text: str, max_chars: int = DEFAULT_MAX_TEXT) -> list[str]:
    """Split text into pieces of at most ``max_chars`` code points, closing/reopening code fences."""
    limit = int(max_chars) if max_chars and max_chars > 0 else DEFAULT_MAX_TEXT
    if not text:
        return []
    if limit < 9:
        return _split_raw(text, limit)
    chunks: list[str] = []
    fence_open = False
    for raw in _split_raw(text, limit - 8):
        prefix = "```\n" if fence_open else ""
        if sum(1 for line in raw.split("\n") if line.strip().startswith("```")) % 2 == 1:
            fence_open = not fence_open
        suffix = "\n```" if fence_open else ""
        chunks.append(prefix + raw + suffix)
    return chunks
