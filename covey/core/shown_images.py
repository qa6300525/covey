"""Which files a checkpoint's ``show_images`` may name: an absolute path to an image file there, not empty and within
Feishu's limit for an image message. The Bridge sends them as the turn runs (app/turn_images.py ``wanted``), and the
same rules judge a path anywhere else.

What a turn showed stays in its job record (``RECORD``, written by app/turn_images.py as it reads the checkpoint):
a later checkpoint without ``show_images`` (one that asks a question after the QR codes) leaves the web page's turn its
images all the same (app/web_images.py ``shown``). The paths stay in the record on this machine; the page only gets
each image's id. Standard library only.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

# What a file name must end in to go as an image (feishu/outgoing_images.py sends a reply's images by the same list).
IMAGE_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tiff", ".tif"})
MOST = 5  # Images taken from one reading of the checkpoint.
MAX_BYTES = 10 * 1024 * 1024  # Feishu's limit for an image message.
RECORD = "shown_image_files"  # The job record's [{"path", "note"}] of the images its turn showed, the first shown first.
KEPT = 9  # Entries RECORD keeps, the newest: as many as the web page draws under one turn (app/web_images.py PER_TURN).


def remembered(record) -> list[tuple[str, str]]:
    """(path, note) of each image the job ``record`` says its turn showed (``RECORD``), the first shown first; [] for a
    record from before it. An entry that is not {"path": <text>, "note": <text>} is left out."""
    entries = record.get(RECORD) if isinstance(record, dict) else None
    if not isinstance(entries, list):
        return []
    return [(entry["path"], str(entry.get("note") or "")) for entry in entries
            if isinstance(entry, dict) and isinstance(entry.get("path"), str) and entry["path"]]


def remember(kept, shown) -> list[dict] | None:
    """``RECORD``'s new value: ``kept`` (``remembered``) with the (path, note) of ``shown`` (one reading's images) after it,
    a path already there in its place with its latest note, at most KEPT (the oldest go first). None when that is
    ``kept`` as it was: nothing to write."""
    notes = dict(kept)
    for path, note in shown:
        notes[str(path)] = note
    entries = list(notes.items())[-KEPT:]
    return None if entries == list(kept) else [{"path": path, "note": note} for path, note in entries]


def problem(raw) -> str:
    """Why ``raw`` (a path as the checkpoint names it) would not be sent as an image, in Chinese; '' when it would."""
    if not isinstance(raw, str) or not raw.strip():
        return "要写图片文件的路径"
    path = Path(raw)
    if not path.is_absolute():
        return "要是绝对路径"
    if path.suffix.lower() not in IMAGE_SUFFIXES:
        return "不是图片文件（" + "、".join(sorted(IMAGE_SUFFIXES)) + "）"
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return "文件不存在"
    if not stat.S_ISREG(info.st_mode):
        return "不是普通文件"
    if info.st_size == 0:
        return "是空文件"
    if info.st_size > MAX_BYTES:
        return f"超过 {MAX_BYTES // (1024 * 1024)} MB"
    return ""
