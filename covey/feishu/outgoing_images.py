"""The local images an answer's Markdown links to, uploaded to Feishu and linked by their image key instead
(prepare_outgoing_markdown_images), and the pictures of its figures (core/rich_md.py figure, ``figure_images``)."""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any

from covey.core import env as cenv
from covey.core import rich_md
from covey.core.figure import made as figure_made
from covey.feishu.transport import CliFailed, cli_json, data_of, lark_argv

_log = logging.getLogger(__name__)


MARKDOWN_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+(?:\s+\"[^\"]*\")?)\)")
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"}


def parse_markdown_image_target(raw_target: str) -> str:
    target = raw_target.strip()
    if " " in target and not Path(target).exists():
        target = target.split(" ", 1)[0]
    return target.strip("<>")


def extract_image_key(payload: dict[str, Any]) -> str | None:
    data = data_of(payload)
    for key in ("image_key", "imageKey"):
        value = data.get(key) if isinstance(data, dict) else None
        if isinstance(value, str) and value:
            return value
    image = data.get("image") if isinstance(data, dict) else None
    if isinstance(image, dict):
        for key in ("image_key", "imageKey"):
            value = image.get(key)
            if isinstance(value, str) and value:
                return value
    return None


def upload_image(path: Path, profile: str | None = None) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    argv = lark_argv(
        profile,
        "im",
        "images",
        "create",
        "--as",
        "bot",
        "--data",
        '{"image_type":"message"}',
        "--file",
        f"./{path.name}",
        "--format",
        "json",
    )
    try:
        payload = cli_json(argv, timeout=60, runner=subprocess.run, cwd=str(path.parent))
    except (OSError, subprocess.TimeoutExpired, CliFailed, json.JSONDecodeError):
        # Called while a result is delivered: the link stays as written rather than the result failing.
        return None
    return extract_image_key(payload)


def resolve_local_image_path(target: str, base_dirs: list[Path]) -> Path | None:
    if target.startswith(("http://", "https://", "img_")):
        return None
    candidate = Path(target).expanduser()
    candidates = [candidate] if candidate.is_absolute() else [base / candidate for base in base_dirs]
    for item in candidates:
        try:
            resolved = item.resolve()
        except OSError:
            continue
        if resolved.exists() and resolved.is_file() and resolved.suffix.lower() in IMAGE_SUFFIXES:
            return resolved
    return None


_UPLOAD_CACHE: OrderedDict[tuple[str, str, int, int], tuple[str, float]] = OrderedDict()
_UPLOAD_CACHE_LOCK = threading.Lock()
_UPLOAD_CACHE_MAX = 256
_UPLOAD_CACHE_TTL = 6 * 3600.0


def clear_upload_cache() -> None:
    """Clear the in-process uploaded image key cache (used by tests and explicit resets)."""
    with _UPLOAD_CACHE_LOCK:
        _UPLOAD_CACHE.clear()


def _upload_cached(path: Path, profile: str | None) -> str | None:
    """Cache successful image uploads by ``(profile, real_path, size, mtime_ns)`` with LRU eviction and TTL so
    delivering a standalone answer card does not upload the same figure/image twice."""
    try:
        real = path.resolve()
        st = real.stat()
        cache_key = (profile or "", str(real), st.st_size, st.st_mtime_ns)
    except OSError as exc:
        _log.warning("outgoing image stat failed path=%s error=%s", path, exc)
        return upload_image(path, profile)
    now = time.monotonic()
    with _UPLOAD_CACHE_LOCK:
        entry = _UPLOAD_CACHE.get(cache_key)
        if entry is not None:
            cached_key, cached_at = entry
            if now - cached_at < _UPLOAD_CACHE_TTL:
                _UPLOAD_CACHE.move_to_end(cache_key)
                return cached_key
            del _UPLOAD_CACHE[cache_key]
    key = upload_image(path, profile)
    if key:
        now = time.monotonic()
        with _UPLOAD_CACHE_LOCK:
            _UPLOAD_CACHE[cache_key] = (key, now)
            _UPLOAD_CACHE.move_to_end(cache_key)
            while len(_UPLOAD_CACHE) > _UPLOAD_CACHE_MAX:
                _UPLOAD_CACHE.popitem(last=False)
    return key


def figure_images(text: str, profile: str | None = None) -> str:
    """``text`` with the local pictures of its figures uploaded and named by their image key (the cards draw a key,
    cards/rich_body.py figure). A state whose picture ``covey figure`` did not draw (core/figure.py made: no other file
    goes up this way) or that does not upload is left out, the one shown first then the first left; a figure with none
    left is its caption. Each file goes up once; ``text`` as it was when it holds no figure."""
    keys: dict[Path, str | None] = {}
    for block in rich_md.figures(text):
        rows = []
        for n, (label, picture) in enumerate(block.states):
            path = Path(picture)
            if not picture.startswith("img_"):
                if not (path.suffix.lower() in IMAGE_SUFFIXES and figure_made(path)):
                    continue  # Only what ``covey figure`` drew goes up from a figure (core/figure.py made).
                if path not in keys:
                    keys[path] = _upload_cached(path, profile)
                picture = keys[path] or ""
            if picture:
                rows.append((label, picture, n == block.pick))
        if not rows:
            text = text.replace(block.source, block.caption, 1)
            continue
        if not any(first for _, _, first in rows):
            rows[0] = (*rows[0][:2], True)
        lines = [picture if not label else f"{label} | {picture}" + (" | 默认" if first and len(rows) > 1 else "")
                 for label, picture, first in rows]
        text = text.replace(block.source, "\n".join(["```figure", block.caption, *lines, "```"]), 1)
    return text


def prepare_outgoing_markdown_images(text: str, profile: str | None = None, base_dirs: list[Path] | None = None) -> str:
    """Upload local Markdown image links and the pictures of figures (``figure_images``), and rewrite them to Feishu
    image keys."""
    text = figure_images(text, profile)
    if "![" not in text:
        return text
    search_dirs = [Path.cwd()]
    if base_dirs:
        search_dirs = [*base_dirs, *search_dirs]
    env_dirs = [item for item in cenv.get("COVEY_OUTGOING_MEDIA_DIRS", "").split(os.pathsep) if item]
    search_dirs = [*search_dirs, *(Path(item).expanduser() for item in env_dirs)]
    cache: dict[Path, str | None] = {}

    def replace(match: re.Match[str]) -> str:
        alt = match.group(1)
        raw_target = match.group(2)
        target = parse_markdown_image_target(raw_target)
        if target.startswith(("http://", "https://", "img_")):
            return match.group(0)
        local_path = resolve_local_image_path(target, search_dirs)
        if not local_path:
            return match.group(0)
        if local_path not in cache:
            cache[local_path] = _upload_cached(local_path, profile)
        image_key = cache.get(local_path)
        if not image_key:
            return match.group(0)
        return f"![{alt}]({image_key})"

    return MARKDOWN_IMAGE_RE.sub(replace, text)
