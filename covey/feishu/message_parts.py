"""The content of a Feishu message as lark-cli and the message API give it: its text, image keys, file keys and the
file names given with them (collect_message_parts_named). Pure parsing, nothing is read from Feishu."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


# Real Feishu keys look like img_v3_xxxx / file_v2_xxxx or img_<uuid-ish>.
# Require that shape so ordinary English words in rich-text messages
# ("file", "filename", "imgs", "file_path", ...) are never treated as keys.
IMAGE_KEY_RE = re.compile(r"\bimg_(?:v\d_[A-Za-z0-9_-]+|[A-Za-z0-9-]{16,})\b")
FILE_KEY_RE = re.compile(r"\bfile_(?:v\d_[A-Za-z0-9_-]+|[A-Za-z0-9-]{16,})\b")
# lark-cli renders attachments inside rich text as ![Image](img_key) and <file key="..." name="..."/>.
RENDERED_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(\s*(img_[A-Za-z0-9_-]+)\s*\)")
RENDERED_FILE_RE = re.compile(r'<file\s+key="([^"]*)"(?:\s+name="([^"]*)")?\s*/?>')
PARAGRAPH_RE = re.compile(r"\s*<p>.*</p>\s*", re.DOTALL)
# The row a Covey card says who speaks in (cards/ui.py ROW_ID): its picture is the speaker's avatar, the card's look and
# not an image anyone sent, so a quoted or forwarded card does not bring it as one. Feishu gives a card back as it was
# sent, element ids and all (feishu/message_read.py fetch_message_detail asks for user_card_content).
SPEAKER_ROW = "speaker_row"
CARD_NO_TEXT = "[卡片消息，无可提取文本]"
# Feishu replaces Card 2.0 interactive messages (or unsupported elements in legacy cards) with this legacy-client
# upgrade prompt in push events and message reads that omit card_msg_content_type=user_card_content.
CARD_FALLBACK_TEXTS = frozenset({
    "请升级至最新版本客户端，以查看内容",
    "请升级客户端至最新版本，以查看内容",
    "请升级至最新版本以查看内容",
    "please upgrade to the latest version of the client to view the content",
    "please update to the latest version to view the content",
})
# Feishu's built-in grey rocket PNG (1728x576, 26562 bytes) bundled with whole-card downgrade payloads:
# Feishu mints a fresh image_key per forward, while the downloaded PNG bytes stay identical.
CARD_FALLBACK_IMAGE_SIZES = frozenset({26562})
CARD_FALLBACK_IMAGE_SHA256S = frozenset({
    "931bf7a54fa7ccf25a2bbdc23118e5809c234742c60adf2e4d8a7772197414d9",
})
CARD_FALLBACK_IMAGE_IDS = frozenset({
    "931bf7a54fa7ccf25a2bbdc23118e580",
})


def is_card_fallback_text(text: str) -> bool:
    """Whether ``text`` is solely Feishu's legacy-client upgrade prompt for an interactive card."""
    if not isinstance(text, str):
        return False
    return compact_whitespace(text).strip(" 。.!！").lower() in CARD_FALLBACK_TEXTS


def is_card_fallback_image_id(ident: str) -> bool:
    """Whether a 32-char web image id (SHA-256 prefix) matches a known Feishu card fallback placeholder image."""
    return isinstance(ident, str) and ident.lower() in CARD_FALLBACK_IMAGE_IDS


def is_card_fallback_image_file(path: Path | str) -> bool:
    """Whether ``path`` is a downloaded copy of Feishu's default rocket placeholder PNG."""
    target = Path(path)
    try:
        if target.stat().st_size not in CARD_FALLBACK_IMAGE_SIZES:
            return False
        digest = hashlib.sha256()
        with target.open("rb") as stream:
            for block in iter(lambda: stream.read(1 << 16), b""):
                digest.update(block)
        return digest.hexdigest() in CARD_FALLBACK_IMAGE_SHA256S
    except OSError:
        return False


def strip_card_fallback_lines(text: str) -> str:
    """Drop standalone lines equal to Feishu's card upgrade fallback copy, keeping sentences that merely mention it."""
    if not isinstance(text, str) or not text:
        return ""
    lines = text.split("\n")
    kept = [line for line in lines if not is_card_fallback_text(line)]
    if len(kept) == len(lines):
        return text
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _fallback_row_kind(row: list[Any]) -> str:
    """Classify one row of Feishu's flattened card ``elements: [[...]]``:
    'drop' when the row carries only the upgrade fallback prompt (plus optional empty text and at most one placeholder img),
    'partial' when it mixes real content with a fallback text node, or '' for a normal row."""
    if not row or not all(isinstance(item, dict) for item in row):
        return ""
    fallback_texts = 0
    real_other = 0
    images = 0
    for item in row:
        tag = str(item.get("tag") or "").lower()
        if tag in {"img", "image"}:
            images += 1
        elif tag == "text":
            raw = item.get("text") if isinstance(item.get("text"), str) else ""
            if is_card_fallback_text(raw):
                fallback_texts += 1
            elif raw.strip():
                real_other += 1
        elif tag in {"hr", ""}:
            continue
        else:
            real_other += 1
    if not fallback_texts:
        return ""
    if real_other == 0 and images <= 1:
        return "drop"
    return "partial"


def is_card_fallback_content(value: Any) -> bool:
    """Whether ``value`` is Feishu's downgraded flattened interactive-card JSON containing an upgrade placeholder."""
    parsed = json_object(value)
    if not isinstance(parsed, dict):
        return False
    elements = parsed.get("elements")
    if not isinstance(elements, list):
        return False
    return any(isinstance(row, list) and bool(_fallback_row_kind(row)) for row in elements)


def json_object(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def compact_whitespace(value: str) -> str:
    return re.sub(r"[ \t\r\f\v]+", " ", value).strip()


def strip_paragraph_markup(text: str) -> str:
    """Some text messages (a note sent with a forward) arrive as <p>…</p> HTML."""
    if not isinstance(text, str) or not PARAGRAPH_RE.fullmatch(text):
        return text
    import html
    text = re.sub(r"<br\s*/?>|</p>\s*<p>", "\n", text.strip())
    text = re.sub(r'<a\s+[^>]*href="([^"]*)"[^>]*>(.*?)</a>', lambda m: f"[{m[2]}]({m[1]})" if m[2] else m[1], text)
    text = re.sub(r"</?(?:p|b|strong|i|em|u|s|del|code|span)(?:\s[^>]*)?>", "", text)
    return html.unescape(text).strip()


def collect_message_parts(value: Any) -> tuple[list[str], list[str], list[str]]:
    """Return text snippets, image keys, and file keys from Lark message content."""
    return collect_message_parts_named(value)[:3]


def _unique(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item not in seen:
            result.append(item)
            seen.add(item)
    return result


@dataclass
class _MessageParts:
    """What collect_message_parts_named finds while it walks message content."""
    texts: list[str] = field(default_factory=list)
    image_keys: list[str] = field(default_factory=list)
    file_keys: list[str] = field(default_factory=list)
    names: dict[str, str] = field(default_factory=dict)
    in_speaker_row: bool = False  # Its images are not collected (SPEAKER_ROW); its words are.
    in_card_fallback_row: bool = False  # A mixed flattened-card row: skip only its fallback text nodes.

    def visit(self, node: Any) -> None:
        node = json_object(node)
        if isinstance(node, str):
            self._visit_text(node)
            return
        if isinstance(node, list):
            for item in node:
                self.visit(item)
            return
        if not isinstance(node, dict):
            return
        outer = self.in_speaker_row
        self.in_speaker_row = outer or node.get("element_id") == SPEAKER_ROW
        self._visit_dict(node)
        self.in_speaker_row = outer

    def _visit_dict(self, node: dict[str, Any]) -> None:
        text = self._tag_parts(node, str(node.get("tag") or node.get("type") or "").lower())
        if text is not None:
            self.visit(text)
        self._key_parts(node)

        # A card's or a collapsible panel's header, before its elements. Only under "header":
        # a post's "title" would come before a command and hide it.
        header = node.get("header")
        if isinstance(header, dict):
            self.visit([header.get("title"), header.get("subtitle")])
        # "columns" are a column set's; a table's column definitions there carry no text.
        for child_key in ("content", "elements", "body", "columns", "zh_cn", "en_us", "items", "files"):
            child = node.get(child_key)
            if child is None:
                continue
            if child_key == "elements" and isinstance(child, list) and any(isinstance(row, list) for row in child):
                self._visit_flattened_card_elements(child)
            else:
                self.visit(child)

    def _visit_flattened_card_elements(self, rows: list[Any]) -> None:
        """Walk Feishu's flattened card ``elements: [[...]]``, dropping downgrade placeholder rows and their rocket img."""
        for row in rows:
            if not isinstance(row, list):
                self.visit(row)
                continue
            kind = _fallback_row_kind(row)
            if kind == "drop":
                continue
            outer = self.in_card_fallback_row
            self.in_card_fallback_row = outer or kind == "partial"
            self.visit(row)
            self.in_card_fallback_row = outer

    def _visit_text(self, node: str) -> None:
        if self.in_card_fallback_row and is_card_fallback_text(node):
            return
        node = strip_paragraph_markup(node)
        # Remove the whole rendered shell, not just its key: "![Image]()" and
        # '<file key="" .../>' left behind read as broken content.
        for key, name in RENDERED_FILE_RE.findall(node):
            if key:
                self.file_keys.append(key)
                self.names.setdefault(key, name)
        node = RENDERED_FILE_RE.sub("", node)
        if not self.in_speaker_row:
            self.image_keys.extend(RENDERED_IMAGE_RE.findall(node))
        node = RENDERED_IMAGE_RE.sub("", node)
        found_images = IMAGE_KEY_RE.findall(node)
        found_files = FILE_KEY_RE.findall(node)
        if found_images or found_files:
            if not self.in_speaker_row:
                self.image_keys.extend(found_images)
            self.file_keys.extend(found_files)
            display_text = re.sub(
                r"\[(?:Image|File|Media)\s*:?\s*(?:img[_a-zA-Z0-9-]*|file[_a-zA-Z0-9-]*)?\]",
                "",
                node,
                flags=re.IGNORECASE,
            )
            display_text = IMAGE_KEY_RE.sub("", display_text)
            display_text = FILE_KEY_RE.sub("", display_text)
            if display_text.strip():
                self.texts.append(display_text.strip())
        elif node.strip():
            self.texts.append(node.strip())

    def _tag_parts(self, node: dict[str, Any], tag: str) -> Any:
        """Record a link, image or file tag; return the text of a text-like tag, or a card
        div's text objects, for visit to walk."""
        if tag == "a":
            # A forwarded or quoted document link is only useful with its address.
            text, href = node.get("text"), node.get("href")
            text = text.strip() if isinstance(text, str) else ""
            href = href.strip() if isinstance(href, str) else ""
            link = f"[{text}]({href})" if text and href and text != href else (href or text)
            if link:
                self.texts.append(link)
        elif tag in {"text", "md", "markdown", "at"}:
            text = node.get("text") or node.get("content") or node.get("user_name")
            if isinstance(text, str) and text.strip():
                return text
        elif tag == "div":
            fields = node.get("fields") if isinstance(node.get("fields"), list) else []
            return [node.get("text"), *(f.get("text") for f in fields if isinstance(f, dict))]
        elif tag in {"img", "image"} and not self.in_speaker_row:
            for key_name in ("image_key", "img_key", "key"):
                key = node.get(key_name)
                if isinstance(key, str) and key:
                    self.image_keys.append(key)
        elif tag in {"file", "media"}:
            for key_name in ("file_key", "key"):
                key = node.get(key_name)
                if isinstance(key, str) and key:
                    self.file_keys.append(key)
        return None

    def _key_parts(self, node: dict[str, Any]) -> None:
        """Keys any node may carry, whatever its tag, and the file name given with a file key."""
        for key_name in ("image_key", "img_key"):
            key = node.get(key_name)
            if isinstance(key, str) and key and not self.in_speaker_row:
                self.image_keys.append(key)
        file_key = node.get("file_key")
        if isinstance(file_key, str) and file_key:
            self.file_keys.append(file_key)
            if isinstance(node.get("file_name"), str) and node["file_name"]:
                self.names.setdefault(file_key, node["file_name"])


def collect_message_parts_named(value: Any) -> tuple[list[str], list[str], list[str], dict[str, str]]:
    """collect_message_parts plus the file names the message gives for its file keys."""
    value = json_object(value)
    parts = _MessageParts()
    parts.visit(value)
    cleaned = [re.sub(r"\n\s*\n(\s*\n)+", "\n\n", compact_whitespace(t)).strip() for t in parts.texts]
    return _unique([t for t in cleaned if t]), _unique(parts.image_keys), _unique(parts.file_keys), parts.names


def content_field(raw_content: str, field: str) -> str | None:
    parsed = json_object(raw_content)
    if isinstance(parsed, dict):
        value = parsed.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def resource_specs(image_keys: list[str], file_keys: list[str], names: dict[str, str] | None = None) -> list[tuple[str, str, str]]:
    names = names or {}
    return [*(("image", key, "") for key in image_keys), *(("file", key, names.get(key, "")) for key in file_keys)]


def text_message_texts(raw: str, *, plain: bool = False) -> list[str]:
    """A text message's text when collect_message_parts_named found none in it: its ``text`` field (some
    arrive as <p>…</p> HTML), or, with ``plain``, content that is a string rather than a JSON object."""
    parsed = json_object(raw)
    if isinstance(parsed, dict) and isinstance(parsed.get("text"), str):
        return [strip_paragraph_markup(parsed["text"]).strip()]
    if plain and isinstance(parsed, str):
        return [strip_paragraph_markup(parsed)]
    return []
