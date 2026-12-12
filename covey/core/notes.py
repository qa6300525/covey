"""Local Markdown note storage for topics and projects (zero network calls).

Notes live alongside their owner records:
- Topic note: ``<state>/topics/<topic_id>/note.md``
- Project note: ``<state>/projects/<project_id>/note.md``

Each file stores a small YAML frontmatter header (scope, key, timestamps, counters, and optional
Feishu doc binding) followed by standard Markdown body. Writes are serialized per file via
``resource_lock`` and persisted atomically with ``core/state.py:atomic_write_bytes`` for NFS safety.
``note_meta`` uses ``file_cache.stamp`` with a bounded in-memory cache so snapshot collection never
re-reads unchanged or absent note files.
"""
from __future__ import annotations

import collections
import dataclasses
import hashlib
import json
import logging
import re
import threading
import time
from pathlib import Path
from typing import Any

from covey.core import file_cache, projects
from covey.core.locks import resource_lock
from covey.core.state import atomic_write_bytes, ensure_private_dir

logger = logging.getLogger(__name__)

MAX_BYTES = 200_000
TITLE_MAX_CHARS = 100
BACKUP_KEEP = 10
META_CACHE_MAX = 4096

SCOPES = ("topic", "project")
ACTIONS = ("fetch", "save", "doc_create", "doc_bind", "doc_sync", "doc_unbind", "doc_fetch_view", "doc_comments",
           "doc_append_excerpt")
# What changes a note's Feishu binding or writes to its doc: one lane (app/web/web_sync.py lane_of), so an unbind and
# the bind after it (解绑再换一份) run in the order the page sent them.
DOC_ACTIONS = ("doc_create", "doc_bind", "doc_sync", "doc_unbind", "doc_append_excerpt")
# Reads of the bound doc for the page's 精读 view and comment list: a lane of their own, a slow read holds up no write.
DOC_READ_ACTIONS = ("doc_fetch_view", "doc_comments")
# What a note that may only be looked at (a group the bot left, a project that has ended) still allows.
READ_ACTIONS = ("fetch", "doc_fetch_view", "doc_comments")
SYNC_MODES = ("append", "overwrite_check", "overwrite_force")
CONFLICT_KINDS = ("local_rev_mismatch", "feishu_rev_changed", "feishu_has_comments_or_rich")
DOC_TYPES = ("docx", "wiki")

TOPIC_KEY_RE = re.compile(r"^[0-9a-f]{16,128}$")
_FENCE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
_ANCHOR_RE = re.compile(r"<!--\s*anchor\b(.*?)-->", re.DOTALL)
_ARCHIVE_COMMENT_RE = re.compile(r"^\s*<!--\s*(?:archive|sent)\b.*?-->\s*$")
# The archive divider the page writes (noteModel.ts ARCHIVE_MARKER_RE): only at the start of a line, so a note quoting the
# words elsewhere stays an entry on both sides.
_ARCHIVE_RULE_RE = re.compile(r"^\s*---\s*上次汇总已发给.*$")
_LIST_ITEM_RE = re.compile(r"^(?:[-*+]|\d+[.)])\s+\S")
_YAML_KEY_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*):(.*)$")
_TAG_RE = re.compile(r"(?<!\\)<(/?[A-Za-z][A-Za-z0-9_.:-]*(?:\s+[^<>\n]*)?/?)>")
_AUTOLINK_RE = re.compile(r"^(?:https?://|mailto:)", re.IGNORECASE)
_BACKUP_NAME_RE = re.compile(r"\.bak\.(\d+)(?:-(\d+))?\.")
_PHYS_LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\n|\r)?")

_META_LOCK = threading.Lock()
_META_CACHE: collections.OrderedDict[str, tuple[Any, dict[str, Any] | None]] = collections.OrderedDict()


@dataclasses.dataclass(frozen=True)
class NoteItem:
    """One logical note entry (anchor block, list item, fenced block, or paragraph) with stable fingerprint."""

    text: str
    anchor: str
    digest: str
    key: str
    end_line: int
    sent_override: bool | None = None


@dataclasses.dataclass(frozen=True)
class FeishuDelta:
    """Result of comparing current local note entries against the last synced Feishu prefix."""

    delta: str
    pending_count: int
    diverged: bool
    synced_items: tuple[str, ...]
    synced_prefix_sha256: str
    next_cursor_line: int
    reason: str = ""


@dataclasses.dataclass(frozen=True)
class NoteFeishuMeta:
    """Feishu cloud document link and sync cursor persisted in note frontmatter."""

    doc_token: str
    doc_url: str
    doc_type: str = "docx"
    doc_title: str = ""
    last_revision_id: int | None = None
    synced_at: int | None = None
    synced_cursor_line: int = 0
    last_local_sha256: str = ""
    pending_append: int | None = None
    synced_items: tuple[str, ...] = ()
    synced_prefix_sha256: str = ""
    append_uncertain: bool = False
    diverged: bool | None = None

    def to_wire(self, pending_append: int | None = None, diverged: bool | None = None) -> dict[str, Any]:
        """Wire-format NoteFeishuMeta carried inside topic/project ``note_meta``."""
        out: dict[str, Any] = {
            "doc_token": self.doc_token,
            "doc_url": self.doc_url,
            "doc_type": self.doc_type if self.doc_type in DOC_TYPES else "docx",
        }
        if self.doc_title:
            out["doc_title"] = self.doc_title
        if self.last_revision_id is not None:
            out["last_revision_id"] = self.last_revision_id
        if self.synced_at is not None:
            out["synced_at"] = self.synced_at
        is_diverged = self.diverged if diverged is None else diverged
        if is_diverged:
            out["diverged"] = True
        pending = self.pending_append if pending_append is None else pending_append
        if not is_diverged and pending is not None and pending > 0:
            out["pending_append"] = pending
        return out


@dataclasses.dataclass(frozen=True)
class NoteDocument:
    """Parsed local note file (frontmatter metadata + Markdown body)."""

    scope: str
    key: str
    markdown: str
    rev: str
    updated_at: int
    exists: bool = True
    last_sent_at: int | None = None
    item_count: int = 0
    unsent_count: int = 0
    feishu: NoteFeishuMeta | None = None
    extra_frontmatter: tuple[tuple[str, str], ...] = ()
    decode_error: bool = False

    def has_content(self) -> bool:
        return bool(self.markdown.strip()) or self.feishu is not None or self.decode_error

    def to_meta(self) -> dict[str, Any] | None:
        """Compact NoteMeta for snapshot payloads; None when body is empty and no Feishu doc is linked."""
        if not self.has_content():
            return None
        out: dict[str, Any] = {
            "rev": self.rev,
            "updated_at": self.updated_at,
            "item_count": self.item_count,
            "unsent_count": self.unsent_count,
        }
        if self.decode_error:
            out["encoding_error"] = True
            return out
        if self.feishu is not None:
            delta_info = compute_feishu_delta(self.markdown, self.feishu)
            out["feishu"] = self.feishu.to_wire(
                pending_append=delta_info.pending_count,
                diverged=delta_info.diverged,
            )
        return out


class NoteConflict(ValueError):
    """Optimistic-lock failure when saving ``note.md`` with a stale ``base_rev``."""

    def __init__(self, message: str, current: NoteDocument) -> None:
        super().__init__(message)
        self.current = current


def content_rev(markdown: str) -> str:
    """Short SHA-256 hex digest (16 chars) of note body bytes."""
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()[:16]


def validate_scope_key(scope: str, key: str) -> tuple[str, str]:
    """Validate and normalize ``(scope, key)``, raising ValueError on malformed inputs."""
    clean_scope = str(scope or "").strip()
    clean_key = str(key or "").strip()
    if clean_scope not in SCOPES:
        raise ValueError("笔记归属范围只能是 topic 或 project")
    if clean_scope == "topic":
        if not TOPIC_KEY_RE.fullmatch(clean_key):
            raise ValueError("话题编号格式不对")
    elif not projects.valid_id(clean_key):
        raise ValueError("专项编号格式不对")
    return clean_scope, clean_key


def note_path(state_dir: Path | str, scope: str, key: str) -> Path:
    """Absolute path of a topic or project ``note.md`` under ``state_dir``."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    base = Path(state_dir)
    folder = "topics" if clean_scope == "topic" else "projects"
    return base / folder / clean_key / "note.md"


def _parse_yaml_scalar(raw: str) -> Any:
    text = raw.strip()
    if not text or text in ("null", "~"):
        return None
    if text == "true":
        return True
    if text == "false":
        return False
    if text.startswith('"') and text.endswith('"') and len(text) >= 2:
        try:
            return json.loads(text)
        except ValueError:
            return text[1:-1]
    if text.startswith("'") and text.endswith("'") and len(text) >= 2:
        return text[1:-1].replace("''", "'")
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _format_yaml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    dumped = json.dumps(str(value), ensure_ascii=False)
    # Escape Unicode line separators so split_frontmatter and external YAML readers never split a scalar mid-line.
    return dumped.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029").replace("\u0085", "\\u0085")


def _as_nonneg_int(value: Any, default: int = 0) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return default


def _as_opt_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int) and value >= 0:
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def split_frontmatter(raw: str) -> tuple[dict[str, Any], tuple[tuple[str, str], ...], str]:
    """Losslessly split YAML frontmatter from Markdown body.

    Returns ``(parsed_fields, extra_scalar_lines, markdown_body)``. If ``raw`` does not begin with a
    valid frontmatter fence, returns ``({}, (), raw)`` untouched.
    """
    if not raw.startswith("---\n") and not raw.startswith("---\r\n"):
        return {}, (), raw
    lines = [m.group(0) for m in _PHYS_LINE_RE.finditer(raw) if m.group(0)]
    end_idx = -1
    for idx in range(1, len(lines)):
        if lines[idx].rstrip("\r\n").strip() == "---":
            end_idx = idx
            break
    if end_idx < 0:
        return {}, (), raw

    known_top = {"scope", "topic_key", "project_key", "updated_at", "last_sent_at", "unsent_count", "feishu"}
    header_lines = [line.rstrip("\r\n") for line in lines[1:end_idx]]
    fields: dict[str, Any] = {}
    feishu_map: dict[str, Any] = {}
    extra: list[tuple[str, str]] = []
    in_feishu = False
    in_extra_block = False

    for line in header_lines:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if in_feishu and (line.startswith("  ") or line.startswith("\t")):
            matched = _YAML_KEY_RE.match(line.strip())
            if not matched:
                return {}, (), raw
            feishu_map[matched.group(1)] = _parse_yaml_scalar(matched.group(2))
            continue
        if in_extra_block and (line.startswith("  ") or line.startswith("\t")):
            extra.append(("", line))
            continue
        in_feishu = False
        in_extra_block = False
        matched = _YAML_KEY_RE.match(line)
        if not matched:
            return {}, (), raw
        key_name, raw_val = matched.group(1), matched.group(2)
        if key_name == "feishu" and not raw_val.strip():
            in_feishu = True
            continue
        if key_name in known_top:
            fields[key_name] = _parse_yaml_scalar(raw_val)
        else:
            extra.append((key_name, raw_val.strip()))
            if not raw_val.strip():
                in_extra_block = True

    if feishu_map:
        fields["feishu"] = feishu_map
    body = "".join(lines[end_idx + 1:])
    return fields, tuple(extra), body


def _parse_synced_items(raw: Any) -> tuple[str, ...]:
    if isinstance(raw, (list, tuple)):
        return tuple(str(item).strip() for item in raw if str(item).strip())
    if isinstance(raw, str) and raw.strip():
        return tuple(part.strip() for part in raw.split(",") if part.strip())
    return ()


def _feishu_from_dict(raw: Any) -> NoteFeishuMeta | None:
    if not isinstance(raw, dict):
        return None
    token = str(raw.get("doc_token") or "").strip()
    url = str(raw.get("doc_url") or "").strip()
    if not token or not url:
        return None
    raw_type = str(raw.get("doc_type") or "docx").strip()
    doc_type = raw_type if raw_type in DOC_TYPES else "docx"
    return NoteFeishuMeta(
        doc_token=token,
        doc_url=url,
        doc_type=doc_type,
        doc_title=str(raw.get("doc_title") or "").strip(),
        last_revision_id=_as_opt_int(raw.get("last_revision_id")),
        synced_at=_as_opt_int(raw.get("synced_at")),
        synced_cursor_line=_as_nonneg_int(raw.get("synced_cursor_line"), 0),
        last_local_sha256=str(raw.get("last_local_sha256") or "").strip(),
        pending_append=_as_opt_int(raw.get("pending_append")),
        synced_items=_parse_synced_items(raw.get("synced_items")),
        synced_prefix_sha256=str(raw.get("synced_prefix_sha256") or "").strip(),
        append_uncertain=raw.get("append_uncertain") is True,
    )


def _make_note_item(lines: list[str], anchor: str, end_line: int, sent_override: bool | None) -> NoteItem:
    text = "\n".join(lines).strip()
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]
    if anchor:
        norm_anchor = " ".join(anchor.split())
        anchor_hash = hashlib.sha256(norm_anchor.encode("utf-8")).hexdigest()[:8]
        key = f"a:{anchor_hash}:{digest}"
    else:
        key = f"h:{digest}"
    return NoteItem(
        text=text,
        anchor=anchor,
        digest=digest,
        key=key,
        end_line=end_line,
        sent_override=sent_override,
    )


def split_note_items(markdown: str) -> list[NoteItem]:
    """Split ``markdown`` into logical note items with stable content/anchor fingerprints."""
    if not markdown or not markdown.strip():
        return []

    fence_char = ""
    fence_len = 0
    items: list[NoteItem] = []
    cur_lines: list[str] = []
    cur_anchor = ""
    cur_sent: bool | None = None
    cur_end_line = 0

    def finish_block() -> None:
        nonlocal cur_lines, cur_anchor, cur_sent, cur_end_line
        if not cur_lines:
            return
        items.append(_make_note_item(cur_lines, cur_anchor, cur_end_line, cur_sent))
        cur_lines = []
        cur_anchor = ""
        cur_sent = None
        cur_end_line = 0

    for line_no, line in enumerate(markdown.splitlines(), start=1):
        stripped = line.strip()
        if fence_char:
            cur_lines.append(line)
            cur_end_line = line_no
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char) == "":
                fence_char = ""
                fence_len = 0
            continue

        fence_match = _FENCE_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            fence_char, fence_len = token[0], len(token)
            cur_lines.append(line)
            cur_end_line = line_no
            continue

        if _ARCHIVE_COMMENT_RE.match(line) or _ARCHIVE_RULE_RE.match(line):
            finish_block()
            continue

        anchor_match = _ANCHOR_RE.search(line)
        if anchor_match and stripped.startswith("<!--") and stripped.endswith("-->"):
            finish_block()
            attrs = anchor_match.group(1)
            cur_anchor = attrs.strip()
            if "sent=true" in attrs:
                cur_sent = True
            elif "sent=false" in attrs:
                cur_sent = False
            else:
                cur_sent = None
            cur_lines = [line]
            cur_end_line = line_no
            continue

        if not stripped:
            finish_block()
            continue

        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue

        if _LIST_ITEM_RE.match(line):
            if cur_lines and cur_sent is None and not cur_anchor:
                finish_block()
            elif cur_lines and (cur_anchor or cur_sent is not None) and len(cur_lines) > 1:
                finish_block()
            cur_lines.append(line)
            cur_end_line = line_no
            continue

        cur_lines.append(line)
        cur_end_line = line_no

    finish_block()
    return items


def prefix_sha256(item_keys: tuple[str, ...] | list[str]) -> str:
    """Short SHA-256 hex digest (16 chars) of an ordered synced item fingerprint prefix."""
    if not item_keys:
        return ""
    return hashlib.sha256("\n".join(item_keys).encode("utf-8")).hexdigest()[:16]


def feishu_sync_snapshot(markdown: str) -> tuple[tuple[str, ...], str, int]:
    """Return ``(synced_items, synced_prefix_sha256, line_count)`` representing the full ``markdown``."""
    items = split_note_items(markdown)
    keys = tuple(it.key for it in items)
    return keys, prefix_sha256(keys), len(markdown.splitlines())


def _scan_note_blocks(markdown: str) -> tuple[int, int]:
    """Count total note items and unsent items after the last explicit archive divider."""
    if not markdown or not markdown.strip():
        return 0, 0

    fence_char = ""
    fence_len = 0
    total_items = 0
    unsent_items = 0
    in_block = False
    pending_anchor_sent: bool | None = None

    def finish_block() -> None:
        nonlocal total_items, unsent_items, in_block, pending_anchor_sent
        if not in_block:
            return
        total_items += 1
        if pending_anchor_sent is not True:
            unsent_items += 1
        in_block = False
        pending_anchor_sent = None

    for line in markdown.splitlines():
        stripped = line.strip()
        if fence_char:
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char) == "":
                fence_char = ""
                fence_len = 0
            continue

        fence_match = _FENCE_RE.match(line)
        if fence_match:
            token = fence_match.group(1)
            fence_char, fence_len = token[0], len(token)
            if not in_block:
                in_block = True
            continue

        if _ARCHIVE_COMMENT_RE.match(line) or _ARCHIVE_RULE_RE.match(line):
            finish_block()
            unsent_items = 0
            continue

        anchor_match = _ANCHOR_RE.search(line)
        if anchor_match and stripped.startswith("<!--") and stripped.endswith("-->"):
            finish_block()
            attrs = anchor_match.group(1)
            if "sent=true" in attrs:
                pending_anchor_sent = True
            elif "sent=false" in attrs:
                pending_anchor_sent = False
            else:
                pending_anchor_sent = None
            in_block = True
            continue

        if not stripped:
            finish_block()
            continue

        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue

        if _LIST_ITEM_RE.match(line):
            if in_block and pending_anchor_sent is None:
                finish_block()
            in_block = True
            continue

        if not in_block:
            in_block = True

    finish_block()
    return total_items, unsent_items


def count_items(markdown: str) -> int:
    """Count visible note entries (anchors, list items, or paragraphs) in ``markdown``."""
    return _scan_note_blocks(markdown)[0]


def count_unsent(markdown: str) -> int:
    """Count unsent note entries after the last explicit archive divider in ``markdown``."""
    return _scan_note_blocks(markdown)[1]


def compute_feishu_delta(markdown: str, feishu: NoteFeishuMeta | None) -> FeishuDelta:
    """Compute unsent Feishu append delta by verifying the synced entry fingerprint prefix.

    Detects edits, deletions, or insertions above the already-synced prefix and reports ``diverged=True``
    so callers guide the user through overwrite safety checks instead of silently dropping or duplicating lines.
    """
    items = split_note_items(markdown)
    all_keys = tuple(it.key for it in items)
    all_prefix_sha = prefix_sha256(all_keys)
    lines = markdown.splitlines()
    total_lines = len(lines)

    if feishu is None or (not feishu.synced_items and not feishu.synced_prefix_sha256 and feishu.synced_cursor_line == 0):
        return FeishuDelta(
            delta=markdown.strip(),
            pending_count=len(items),
            diverged=False,
            synced_items=all_keys,
            synced_prefix_sha256=all_prefix_sha,
            next_cursor_line=total_lines,
        )

    if feishu.synced_items:
        synced_n = len(feishu.synced_items)
        if len(items) < synced_n or all_keys[:synced_n] != feishu.synced_items:
            return FeishuDelta(
                delta="",
                pending_count=0,
                diverged=True,
                synced_items=feishu.synced_items,
                synced_prefix_sha256=feishu.synced_prefix_sha256,
                next_cursor_line=min(feishu.synced_cursor_line, total_lines),
                reason="已同步条目存在修改、删除或上方插入，与飞书文档已分叉",
            )
        cur_prefix_sha = prefix_sha256(all_keys[:synced_n])
        if feishu.synced_prefix_sha256 and cur_prefix_sha != feishu.synced_prefix_sha256:
            return FeishuDelta(
                delta="",
                pending_count=0,
                diverged=True,
                synced_items=feishu.synced_items,
                synced_prefix_sha256=feishu.synced_prefix_sha256,
                next_cursor_line=min(feishu.synced_cursor_line, total_lines),
                reason="已同步前缀校验不一致，与飞书文档已分叉",
            )
        tail = items[synced_n:]
        if not tail:
            return FeishuDelta(
                delta="",
                pending_count=0,
                diverged=False,
                synced_items=all_keys,
                synced_prefix_sha256=all_prefix_sha,
                next_cursor_line=total_lines,
            )
        # A blank line between entries: joined by one newline, two paragraphs became one and a remark after an excerpt
        # went into its quote block.
        delta_text = "\n\n".join(it.text for it in tail).strip()
        return FeishuDelta(
            delta=delta_text,
            pending_count=len(tail),
            diverged=False,
            synced_items=all_keys,
            synced_prefix_sha256=all_prefix_sha,
            next_cursor_line=total_lines,
        )

    # Legacy frontmatter fallback (only synced_cursor_line / last_local_sha256 recorded before entry fingerprints).
    cursor = max(0, int(feishu.synced_cursor_line))
    if feishu.last_local_sha256 and feishu.last_local_sha256 == content_rev(markdown):
        return FeishuDelta(
            delta="",
            pending_count=0,
            diverged=False,
            synced_items=all_keys,
            synced_prefix_sha256=all_prefix_sha,
            next_cursor_line=total_lines,
        )
    if cursor > total_lines:
        return FeishuDelta(
            delta="",
            pending_count=0,
            diverged=True,
            synced_items=(),
            synced_prefix_sha256=feishu.synced_prefix_sha256,
            next_cursor_line=total_lines,
            reason="本地笔记长度小于历史游标，与飞书文档已分叉",
        )
    if feishu.last_local_sha256:
        prefix_text = "\n".join(lines[:cursor])
        if content_rev(prefix_text) != feishu.last_local_sha256 and content_rev(prefix_text + "\n") != feishu.last_local_sha256:
            return FeishuDelta(
                delta="",
                pending_count=0,
                diverged=True,
                synced_items=(),
                synced_prefix_sha256=feishu.synced_prefix_sha256,
                next_cursor_line=cursor,
                reason="历史游标上方内容已有改动，与飞书文档已分叉",
            )
    tail_items = [it for it in items if it.end_line > cursor]
    tail_text = "\n".join(lines[cursor:]).strip()
    return FeishuDelta(
        delta=tail_text,
        pending_count=len(tail_items) if tail_text else 0,
        diverged=False,
        synced_items=all_keys,
        synced_prefix_sha256=all_prefix_sha,
        next_cursor_line=total_lines,
    )


def extract_unsent_delta(markdown: str, synced_cursor: int | NoteFeishuMeta = 0) -> tuple[str, int]:
    """Return ``(delta_markdown, next_cursor_line)`` using entry fingerprints when given ``NoteFeishuMeta``."""
    if isinstance(synced_cursor, NoteFeishuMeta):
        info = compute_feishu_delta(markdown, synced_cursor)
        return info.delta, info.next_cursor_line
    lines = markdown.splitlines()
    total = len(lines)
    cursor = max(0, int(synced_cursor))
    if cursor == 0:
        return markdown.strip(), total
    if cursor >= total:
        return "", total
    return "\n".join(lines[cursor:]).strip(), total


def render_note(doc: NoteDocument) -> str:
    """Serialize ``doc`` into YAML frontmatter + lossless Markdown body."""
    lines = ["---", f"scope: {doc.scope}"]
    key_field = "topic_key" if doc.scope == "topic" else "project_key"
    lines.append(f"{key_field}: {_format_yaml_value(doc.key)}")
    lines.append(f"updated_at: {int(doc.updated_at)}")
    if doc.last_sent_at is not None:
        lines.append(f"last_sent_at: {int(doc.last_sent_at)}")
    lines.append(f"unsent_count: {max(0, int(doc.unsent_count))}")
    if doc.feishu is not None:
        lines.append("feishu:")
        lines.append(f"  doc_token: {_format_yaml_value(doc.feishu.doc_token)}")
        lines.append(f"  doc_url: {_format_yaml_value(doc.feishu.doc_url)}")
        lines.append(f"  doc_type: {_format_yaml_value(doc.feishu.doc_type)}")
        if doc.feishu.doc_title:
            lines.append(f"  doc_title: {_format_yaml_value(doc.feishu.doc_title)}")
        if doc.feishu.last_revision_id is not None:
            lines.append(f"  last_revision_id: {int(doc.feishu.last_revision_id)}")
        if doc.feishu.synced_at is not None:
            lines.append(f"  synced_at: {int(doc.feishu.synced_at)}")
        if doc.feishu.synced_cursor_line > 0:
            lines.append(f"  synced_cursor_line: {int(doc.feishu.synced_cursor_line)}")
        if doc.feishu.last_local_sha256:
            lines.append(f"  last_local_sha256: {_format_yaml_value(doc.feishu.last_local_sha256)}")
        if doc.feishu.synced_items:
            lines.append(f"  synced_items: {_format_yaml_value(','.join(doc.feishu.synced_items))}")
        if doc.feishu.synced_prefix_sha256:
            lines.append(f"  synced_prefix_sha256: {_format_yaml_value(doc.feishu.synced_prefix_sha256)}")
        if doc.feishu.append_uncertain:
            lines.append("  append_uncertain: true")
    for extra_key, extra_raw in doc.extra_frontmatter:
        if not extra_key:
            lines.append(extra_raw)
        else:
            lines.append(f"{extra_key}: {extra_raw}" if extra_raw else f"{extra_key}:")
    lines.append("---")
    return "\n".join(lines) + "\n" + doc.markdown


def _doc_from_text(scope: str, key: str, raw: str, fallback_mtime: int) -> NoteDocument:
    fields, extra, body = split_frontmatter(raw)
    items, computed_unsent = _scan_note_blocks(body)
    stored_unsent = _as_opt_int(fields.get("unsent_count"))
    if not body.strip():
        unsent = 0
    elif stored_unsent is not None:
        unsent = stored_unsent
    else:
        unsent = computed_unsent
    updated_at = _as_nonneg_int(fields.get("updated_at"), fallback_mtime)
    last_sent_at = _as_opt_int(fields.get("last_sent_at"))
    feishu = _feishu_from_dict(fields.get("feishu"))
    return NoteDocument(
        scope=scope,
        key=key,
        markdown=body,
        rev=content_rev(body),
        updated_at=updated_at,
        exists=True,
        last_sent_at=last_sent_at,
        item_count=items,
        unsent_count=unsent,
        feishu=feishu,
        extra_frontmatter=extra,
    )


def _corrupt_rev(raw_bytes: bytes) -> str:
    return hashlib.sha256(b"non-utf8:" + raw_bytes).hexdigest()[:16]


def read_note(state_dir: Path | str, scope: str, key: str) -> NoteDocument:
    """Read a topic or project note from disk; tolerates non-UTF-8 files by marking ``decode_error=True``."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    try:
        raw_bytes = path.read_bytes()
        mtime = int(path.stat().st_mtime)
    except FileNotFoundError:
        return NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown="",
            rev="",
            updated_at=0,
            exists=False,
        )
    try:
        raw = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        logger.warning("note.md UTF-8 decode failed scope=%s key=%s err=%s", clean_scope, clean_key[:12], exc.reason)
        return NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown="",
            rev=_corrupt_rev(raw_bytes),
            updated_at=mtime,
            exists=True,
            decode_error=True,
        )
    return _doc_from_text(clean_scope, clean_key, raw, mtime)


def _backup_sort_key(path: Path) -> tuple[int, int, str]:
    matched = _BACKUP_NAME_RE.search(path.name)
    if not matched:
        return (0, 0, path.name)
    return (int(matched.group(1)), int(matched.group(2) or 0), path.name)


def _prune_backups(parent: Path, pattern: str) -> None:
    backups = sorted(parent.glob(pattern), key=_backup_sort_key)
    if len(backups) > BACKUP_KEEP:
        for stale in backups[:-BACKUP_KEEP]:
            stale.unlink(missing_ok=True)


def _next_backup_path(parent: Path, stem: str, ts: int) -> Path:
    """Pick a strictly increasing backup filename for ``ts`` so pruning seq 0 never causes reuse."""
    base = parent / f"{stem}.{ts}.md"
    existing = list(parent.glob(f"{stem}.{ts}*.md"))
    if not existing:
        return base
    max_seq = -1
    for path in existing:
        if path.name == f"{stem}.{ts}.md":
            max_seq = max(max_seq, 0)
            continue
        matched = _BACKUP_NAME_RE.search(path.name)
        if matched and int(matched.group(1)) == ts:
            max_seq = max(max_seq, int(matched.group(2) or 0))
    return base if max_seq < 0 else (parent / f"{stem}.{ts}-{max_seq + 1}.md")


def _write_backup_unlocked(path: Path, now: int | None = None) -> Path | None:
    """Copy existing ``note.md`` raw bytes to ``note.bak.<ts>.md`` and prune oldest snapshots beyond ``BACKUP_KEEP``."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    ts = int(time.time() if now is None else now)
    target = _next_backup_path(path.parent, "note.bak", ts)
    atomic_write_bytes(target, raw, notify=False, remake=lambda: ensure_private_dir(path.parent))
    _prune_backups(path.parent, "note.bak.*.md")
    return target


def backup_note(state_dir: Path | str, scope: str, key: str, now: int | None = None) -> Path | None:
    """Create a local snapshot ``note.bak.<ts>.md`` before destructive overwrite operations."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    with resource_lock("note", str(path)):
        return _write_backup_unlocked(path, now=now)


def backup_remote_doc(
    state_dir: Path | str,
    scope: str,
    key: str,
    *,
    doc_token: str,
    revision_id: int | None = None,
    content: str = "",
    comment_count: int = 0,
    rich_blocks: tuple[str, ...] = (),
    now: int | None = None,
) -> Path:
    """Save the remote Feishu doc content locally before overwriting so remote edits/comments are recoverable."""
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    ts = int(time.time() if now is None else now)
    header = [
        "---",
        "kind: feishu_remote_backup",
        f"scope: {clean_scope}",
        f"doc_token: {_format_yaml_value(doc_token)}",
        f"backed_up_at: {ts}",
    ]
    if revision_id is not None:
        header.append(f"revision_id: {int(revision_id)}")
    if comment_count > 0:
        header.append(f"comment_count: {int(comment_count)}")
    if rich_blocks:
        header.append(f"rich_blocks: {_format_yaml_value(','.join(rich_blocks))}")
    header.append("---")
    payload = ("\n".join(header) + "\n" + str(content or "")).encode("utf-8")
    with resource_lock("note", str(path)):
        target = _next_backup_path(path.parent, "feishu-remote.bak", ts)
        atomic_write_bytes(target, payload, notify=False, remake=lambda: ensure_private_dir(path.parent))
        _prune_backups(path.parent, "feishu-remote.bak.*.md")
        return target


def _evict_meta_cache(path: Path) -> None:
    with _META_LOCK:
        _META_CACHE.pop(str(path), None)


def clear_meta_cache() -> None:
    """Clear the in-memory ``note_meta`` cache (mainly for unit tests)."""
    with _META_LOCK:
        _META_CACHE.clear()


def write_note(
    state_dir: Path | str,
    scope: str,
    key: str,
    markdown: str,
    *,
    base_rev: str | None = None,
    force: bool = False,
    unsent_count: int | None = None,
    last_sent_at: int | None = None,
    now: int | None = None,
) -> tuple[NoteDocument, Path | None]:
    """Persist ``markdown`` to ``note.md`` with optimistic locking and atomic NFS-safe write.

    Returns ``(updated_document, backup_path_or_none)``. Treats identical content with a stale ``base_rev``
    as an idempotent success rather than a false conflict; allows ``force=True`` to back up raw bytes and
    recover non-UTF-8 files; a plain save over a non-UTF-8 file raises NoteConflict instead.
    """
    clean_scope, clean_key = validate_scope_key(scope, key)
    if not isinstance(markdown, str):
        raise ValueError("笔记内容必须是文本")
    if len(markdown.encode("utf-8")) > MAX_BYTES:
        raise ValueError("笔记内容太长（最多 200 KB）")

    path = note_path(state_dir, clean_scope, clean_key)
    ts = int(time.time() if now is None else now)

    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        expected_rev = current.rev if current.exists else ""
        incoming_rev = content_rev(markdown)
        same_content = current.exists and not current.decode_error and current.rev == incoming_rev and current.markdown == markdown
        mismatch = base_rev is not None and base_rev != expected_rev

        if current.decode_error and not force:
            # Its bytes are not UTF-8: a plain save would replace them with no backup. Only the forced repair backs them up first.
            raise NoteConflict("笔记文件编码异常，普通保存不会覆盖它；请先备份原文件并重置", current)
        if mismatch and not force:
            if same_content:
                no_meta_change = (
                    (unsent_count is None or unsent_count == current.unsent_count)
                    and (last_sent_at is None or last_sent_at == current.last_sent_at)
                )
                if no_meta_change:
                    return current, None
            else:
                raise NoteConflict("这份笔记在别处已更新，请先确认保留哪一版或合并后再保存", current)

        backup_path: Path | None = None
        if force and current.exists and (mismatch or current.decode_error):
            backup_path = _write_backup_unlocked(path, now=ts)

        items, computed_unsent = _scan_note_blocks(markdown)
        if not markdown.strip():
            next_unsent = 0
        elif isinstance(unsent_count, int) and not isinstance(unsent_count, bool) and unsent_count >= 0:
            next_unsent = unsent_count
        else:
            next_unsent = computed_unsent

        next_last_sent = last_sent_at if last_sent_at is not None else current.last_sent_at
        updated = NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown=markdown,
            rev=incoming_rev,
            updated_at=ts,
            exists=True,
            last_sent_at=next_last_sent,
            item_count=items,
            unsent_count=next_unsent,
            feishu=current.feishu,
            extra_frontmatter=current.extra_frontmatter,
        )
        rendered = render_note(updated)
        atomic_write_bytes(path, rendered.encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated, backup_path


def _populate_missing_fingerprints(feishu: NoteFeishuMeta, markdown: str) -> NoteFeishuMeta:
    """Derive entry fingerprints for callers that only set ``synced_cursor_line``."""
    if feishu.synced_items or feishu.synced_cursor_line <= 0:
        return feishu
    total_lines = len(markdown.splitlines())
    if feishu.synced_cursor_line > total_lines:
        return feishu
    items = split_note_items(markdown)
    covered = tuple(it.key for it in items if it.end_line <= feishu.synced_cursor_line)
    if not covered:
        return feishu
    return dataclasses.replace(
        feishu,
        synced_items=covered,
        synced_prefix_sha256=prefix_sha256(covered),
        last_local_sha256=feishu.last_local_sha256 or content_rev(markdown),
    )


def update_feishu_meta(
    state_dir: Path | str,
    scope: str,
    key: str,
    feishu: NoteFeishuMeta,
    now: int | None = None,
) -> NoteDocument:
    """Update only the ``feishu`` binding metadata in frontmatter without overwriting body edits.

    Raises NoteConflict over a note.md that is not UTF-8: its body reads as empty, so rewriting the frontmatter
    would replace the unread bytes with an empty note and no backup.
    """
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    ts = int(time.time() if now is None else now)
    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        if current.decode_error:
            raise NoteConflict("笔记文件编码异常，不能关联飞书文档；请先备份原文件并重置", current)
        next_feishu = _populate_missing_fingerprints(feishu, current.markdown)
        updated = NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown=current.markdown,
            rev=content_rev(current.markdown),
            updated_at=ts,
            exists=True,
            last_sent_at=current.last_sent_at,
            item_count=current.item_count,
            unsent_count=current.unsent_count,
            feishu=next_feishu,
            extra_frontmatter=current.extra_frontmatter,
        )
        rendered = render_note(updated)
        atomic_write_bytes(path, rendered.encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated


def clear_feishu_meta(
    state_dir: Path | str,
    scope: str,
    key: str,
    *,
    expected_doc_token: str = "",
    now: int | None = None,
) -> tuple[NoteDocument, NoteFeishuMeta | None]:
    """Take the ``feishu`` binding out of the frontmatter (doc_unbind): ``(the note now, the binding removed)``.

    The body and the other frontmatter keys stay, so an old note can still be moved into a new doc; the doc itself is
    not touched (it is the owner's, in Feishu). Nothing is written when nothing is bound (the binding removed is None),
    which also covers a note.md that is not UTF-8: its binding cannot be read. ``expected_doc_token``: the doc the page
    showed; when the note is bound to another one by now (rebound in another tab) the unbind is refused, ValueError.
    """
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        if current.feishu is None:
            return current, None
        if expected_doc_token and current.feishu.doc_token != expected_doc_token:
            raise ValueError("笔记关联的飞书文档已经换过了，请刷新后再解绑")
        updated = dataclasses.replace(current, feishu=None, updated_at=int(time.time() if now is None else now))
        atomic_write_bytes(path, render_note(updated).encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated, current.feishu


def refresh_feishu_title(
    state_dir: Path | str,
    scope: str,
    key: str,
    *,
    expected_doc_token: str,
    title: str,
) -> NoteFeishuMeta | None:
    """Store the title the bound doc has in Feishu now (renamed there after it was bound), so the page and each turn's
    prompt tail name it as Feishu does: the new binding, or None when nothing was written.

    Only ``doc_title`` changes; the body, ``updated_at`` and every other frontmatter key stay (a rename in Feishu is not an
    edit of the note). The title is read over the network before the lock is taken, so the note may have been unbound or
    bound to another doc meanwhile: anything but ``expected_doc_token`` bound now is left alone. Nothing is written either
    for an empty or unchanged title, or over a note.md that is not UTF-8 (its binding cannot be read).
    """
    clean_title = title.strip()
    if not clean_title:
        return None
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        bound = current.feishu
        if current.decode_error or bound is None or bound.doc_token != expected_doc_token or bound.doc_title == clean_title:
            return None
        updated = dataclasses.replace(current, feishu=dataclasses.replace(bound, doc_title=clean_title))
        atomic_write_bytes(path, render_note(updated).encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated.feishu


def commit_feishu_sync(
    state_dir: Path | str,
    scope: str,
    key: str,
    *,
    expected_doc_token: str,
    last_revision_id: int | None,
    synced_at: int,
    synced_items: tuple[str, ...],
    synced_prefix_sha256: str,
    synced_local_rev: str,
    synced_cursor_line: int,
) -> NoteDocument:
    """Atomically commit Feishu sync progress under the note lock after re-reading the latest body.

    Prevents concurrent local saves from advancing ``synced_cursor_line`` past the file end or hiding
    edits made while the Feishu network request was in flight.
    """
    clean_scope, clean_key = validate_scope_key(scope, key)
    path = note_path(state_dir, clean_scope, clean_key)
    with resource_lock("note", str(path)):
        current = read_note(state_dir, clean_scope, clean_key)
        if current.feishu is None or current.feishu.doc_token != expected_doc_token:
            return current
        cur_lines = len(current.markdown.splitlines())
        if current.rev == synced_local_rev:
            safe_cursor = min(max(0, int(synced_cursor_line)), cur_lines)
        else:
            cur_items = split_note_items(current.markdown)
            cur_keys = tuple(it.key for it in cur_items)
            synced_n = len(synced_items)
            if synced_n > 0 and len(cur_items) >= synced_n and cur_keys[:synced_n] == synced_items:
                # Concurrent save only appended after the synced prefix; align cursor to the synced prefix end.
                safe_cursor = cur_items[synced_n - 1].end_line
            else:
                # Concurrent save modified or shortened the synced prefix; never push cursor past EOF.
                safe_cursor = min(current.feishu.synced_cursor_line, cur_lines)
        next_feishu = dataclasses.replace(
            current.feishu,
            last_revision_id=last_revision_id if last_revision_id is not None else current.feishu.last_revision_id,
            synced_at=synced_at,
            synced_cursor_line=safe_cursor,
            last_local_sha256=synced_local_rev,
            synced_items=synced_items,
            synced_prefix_sha256=synced_prefix_sha256,
            append_uncertain=False,
        )
        updated = NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown=current.markdown,
            rev=content_rev(current.markdown),
            updated_at=synced_at,
            exists=True,
            last_sent_at=current.last_sent_at,
            item_count=current.item_count,
            unsent_count=current.unsent_count,
            feishu=next_feishu,
            extra_frontmatter=current.extra_frontmatter,
        )
        rendered = render_note(updated)
        atomic_write_bytes(path, rendered.encode("utf-8"), remake=lambda: ensure_private_dir(path.parent))
        _evict_meta_cache(path)
        return updated


def note_meta(state_dir: Path | str, scope: str, key: str) -> dict[str, Any] | None:
    """Return cached compact ``NoteMeta`` dict for snapshot builders, or None when absent/empty."""
    try:
        clean_scope, clean_key = validate_scope_key(scope, key)
    except ValueError:
        return None
    path = note_path(state_dir, clean_scope, clean_key)
    cache_key = str(path)
    stamp = file_cache.stamp(path)
    if stamp is None:
        with _META_LOCK:
            _META_CACHE.pop(cache_key, None)
        return None
    with _META_LOCK:
        cached = _META_CACHE.get(cache_key)
        if cached is not None and cached[0] == stamp:
            _META_CACHE.move_to_end(cache_key)
            return _copy_meta(cached[1])
    fallback_mtime = int(stamp[1] // 1_000_000_000) if isinstance(stamp, tuple) and len(stamp) >= 2 else 0
    try:
        raw = file_cache.read_text(path)
        doc = _doc_from_text(clean_scope, clean_key, raw, fallback_mtime)
    except UnicodeDecodeError as exc:
        logger.warning("note_meta UTF-8 decode failed scope=%s key=%s err=%s", clean_scope, clean_key[:12], exc.reason)
        try:
            raw_bytes = path.read_bytes()
        except OSError:
            return None
        doc = NoteDocument(
            scope=clean_scope,
            key=clean_key,
            markdown="",
            rev=_corrupt_rev(raw_bytes),
            updated_at=fallback_mtime,
            exists=True,
            decode_error=True,
        )
    except OSError:
        return None
    meta = doc.to_meta()
    with _META_LOCK:
        _META_CACHE[cache_key] = (stamp, meta)
        _META_CACHE.move_to_end(cache_key)
        while len(_META_CACHE) > META_CACHE_MAX:
            _META_CACHE.popitem(last=False)
    return _copy_meta(meta)


def _copy_meta(meta: dict[str, Any] | None) -> dict[str, Any] | None:
    if meta is None:
        return None
    copied = dict(meta)
    feishu = copied.get("feishu")
    if isinstance(feishu, dict):
        copied["feishu"] = dict(feishu)
    return copied


def _escape_plain_segment(segment: str) -> str:
    def replace(match: re.Match[str]) -> str:
        inner = match.group(1)
        if _AUTOLINK_RE.match(inner):
            return match.group(0)
        return f"\\<{inner}>"

    return _TAG_RE.sub(replace, segment)


def _escape_line_outside_inline_code(line: str) -> str:
    out: list[str] = []
    pos = 0
    length = len(line)
    while pos < length:
        tick_start = line.find("`", pos)
        if tick_start < 0:
            out.append(_escape_plain_segment(line[pos:]))
            break
        tick_end = tick_start
        while tick_end < length and line[tick_end] == "`":
            tick_end += 1
        ticks = line[tick_start:tick_end]
        close = line.find(ticks, tick_end)
        if close < 0:
            out.append(_escape_plain_segment(line[pos:]))
            break
        if tick_start > pos:
            out.append(_escape_plain_segment(line[pos:tick_start]))
        span_end = close + len(ticks)
        out.append(line[tick_start:span_end])
        pos = span_end
    return "".join(out)


def escape_feishu_markdown(markdown: str) -> str:
    """Escape XML-like ``<tag>`` sequences to ``\\<tag>`` outside fenced code blocks and inline code.

    Preserves code fences (```` ``` ```` and ``~~~``), inline code spans, already-escaped ``\\<tag>``,
    HTML comments (``<!-- ... -->``), and standard URL/mailto autolinks.
    """
    if not markdown:
        return ""
    fence_char = ""
    fence_len = 0
    escaped_lines: list[str] = []

    for line in markdown.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body):]
        stripped = body.strip()
        if fence_char:
            escaped_lines.append(line)
            if stripped.startswith(fence_char * fence_len) and stripped.strip(fence_char) == "":
                fence_char = ""
                fence_len = 0
            continue
        fence_match = _FENCE_RE.match(body)
        if fence_match:
            token = fence_match.group(1)
            fence_char, fence_len = token[0], len(token)
            escaped_lines.append(line)
            continue
        escaped_lines.append(_escape_line_outside_inline_code(body) + eol)
    return "".join(escaped_lines)
