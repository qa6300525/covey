"""网页按需打开一轮的产物 (data contract v88 ``artifact_fetch``, docs/web.md): the page names one file of a turn's 产物 by its ``key``
and gets, with the operation's ack, what to show of it in one of four forms (``kind``):

- ``text``: a UTF-8 file as text, at most TEXT_BYTES of it as the page gets it (the text's own UTF-8, each byte that is not UTF-8
  a three-byte U+FFFD: the web server's limit, ARTIFACT_TEXT_MAX_BYTES, counts the same): all of a small one; of a larger one its
  start, or for a ``.log`` its end (``mode`` ``head`` or ``tail`` asks for either); ``truncated``, ``slice`` and ``shown_bytes`` (the
  file's bytes shown) say which part it is, never cut quietly. An SVG is always its source here, never a picture the page would draw
  (it can carry script). A file of size 0 is empty text, never read: /proc's files say 0 and hold anything.
- ``image``: a PNG, JPEG, GIF or WebP picture of at most MAX_BYTES, on the page through the turns' image channel
  (app/web/web_images.py put_bytes): its ``image_id``.
- ``file``: any other file of at most MAX_BYTES, or any file the page asked to download (``mode`` ``download``), on the page through
  its chunked uploads (app/web/web_files.py upload_bytes, kept there 7 days): its ``file_id``.
- ``fallback``: why it is not shown here (``reason``, app/artifact_policy.py FETCH_REASONS) in plain words; the page then offers its
  cloud-space link.

Which file it is comes from the job's own list of what may be published (app/artifact_policy.py find_artifact), never from a path the
page says, and opening it is app/artifact_policy.py open_artifact's: judged again, no link in its last part, no pipe, a device's file
through the device program. Reads are bounded: SNIFF_BYTES to judge it, at most TEXT_BYTES of text, at most MAX_BYTES + 1 of a file
that goes up. A NUL byte or more than BAD_UTF8_SHARE of characters that are not UTF-8 in the first SNIFF_BYTES make a file binary."""
from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path

from covey.app import artifact_policy
from covey.app.web import web_turns
from covey.app.web.web_images import BadImage
from covey.core.checkpoint import artifact_key
from covey.core.plugin_media import sniff

MODES = ("preview", "head", "tail", "download")
TEXT_BYTES = 512 * 1024
MAX_BYTES = artifact_policy.MAX_ARTIFACT_BYTES
SNIFF_BYTES = 8192
BAD_UTF8_SHARE = 0.02  # A stray byte in a log is still text; a GBK or binary file is not.
READ_CHUNK = 1 << 20
TAIL_FIRST = (".log",)  # Its newest lines are what one looks for.
SOURCE_ONLY = (".svg",)
FILE_MIME, TEXT_MIME = "application/octet-stream", "text/plain"


def fetch(state_dir, record, raw, mode, put_image, put_file) -> dict:
    """What the page shows of the artifact ``raw`` of the job ``record`` (``find_artifact`` gave it) for ``mode`` (one of MODES):
    ``key``, ``name`` and ``ext`` with one of the four forms. ``put_image(data, mime)`` and ``put_file(data, name, mime)`` send bytes to
    the page (app/web/web_ops.py put_image, put_file). ValueError when the page's channels are busy or refuse (the operation fails and
    can be tried again)."""
    name = Path(raw).name or raw
    ext = Path(name).suffix.lower()
    shown = {"key": artifact_key(raw), "name": name[:web_turns.NAME_CHARS], "ext": ext}
    try:
        fd, info = artifact_policy.open_artifact(record, raw, state_dir)
    except artifact_policy.Unavailable as exc:
        return {**shown, **fallback(exc.reason, str(exc))}
    try:
        return {**shown, "size": info.st_size, **content(fd, info.st_size, name, ext, mode, put_image, put_file)}
    finally:
        os.close(fd)


def fallback(reason, message) -> dict:
    return {"kind": "fallback", "reason": reason, "message": message}


def content(fd, size, name, ext, mode, put_image, put_file) -> dict:
    """The form of the open file ``fd`` of ``size`` bytes (see the module's docstring)."""
    if size == 0:
        return {"kind": "text", "text": "", "encoding": "utf-8", "truncated": False, "slice": "full", "shown_bytes": 0}
    sample = read(fd, SNIFF_BYTES)
    picture = None if ext in SOURCE_ONLY else sniff(sample)
    textual = ext in SOURCE_ONLY or (picture is None and is_text(sample))
    if textual and mode != "download":
        return text(fd, size, ext, mode)
    if size > MAX_BYTES:
        return fallback("too_large", f"文件超过 {MAX_BYTES // (1024 * 1024)} MB，网页上打不开，请在飞书云空间打开")
    data = read(fd, MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return fallback("too_large", f"文件读的时候变大了，超过 {MAX_BYTES // (1024 * 1024)} MB，请在飞书云空间打开")
    if picture and mode != "download":
        try:
            put = put_image(data, picture)
        except TimeoutError:
            raise ValueError("网页的图片通道正忙，稍后再点一次") from None
        except BadImage:
            put = None  # Its bytes say a picture the page would not take (broken, too many pixels): it goes as a file.
        if put is not None:
            return {"kind": "image", "image_id": put["id"], "w": put["w"], "h": put["h"], "mime": put["mime"]}
    mime = mimetypes.guess_type(name)[0] or (TEXT_MIME if textual else FILE_MIME)
    put = put_file(data, name, mime)
    return {"kind": "file", "file_id": put["id"], "mime": put["mime"]}


def text(fd, size, ext, mode) -> dict:
    """The text form: all of a file of at most TEXT_BYTES, else the part ``mode`` asks for (``head``, ``tail``; ``preview`` takes the
    end of a TAIL_FIRST file and the start of any other), cut on a character's edge. A text over TEXT_BYTES once decoded (bytes that
    are not UTF-8 after the sniffed start: each a three-byte U+FFFD) or whose JSON would not fit one ack (web_turns.ACK_DATA_SAFE_BYTES:
    escaped control characters can take six bytes each) is shown in a half as large part."""
    budget = TEXT_BYTES
    while True:
        part = "full" if size <= budget else mode if mode in ("head", "tail") else "tail" if ext in TAIL_FIRST else "head"
        if part == "tail":
            data = read(fd, budget, size - budget)
            data = data[utf8_start(data):]
        else:
            data = read(fd, budget + 1 if part == "full" else budget)
            if len(data) > budget:  # It grew since it was looked at: its start, as for any larger file.
                part, data = "head", data[:budget]
            if part == "head":
                data = data[:utf8_end(data)]
        words = data.decode("utf-8", "replace")
        out = {"kind": "text", "text": words, "encoding": "utf-8", "truncated": part != "full", "slice": part, "shown_bytes": len(data)}
        fits = (len(words.encode("utf-8")) <= TEXT_BYTES
                and len(json.dumps(out, ensure_ascii=False).encode("utf-8")) <= web_turns.ACK_DATA_SAFE_BYTES)
        if fits or budget <= SNIFF_BYTES:  # SNIFF_BYTES of anything decode to at most three times as many: always under both.
            return out
        budget //= 2


def read(fd, limit, offset=0) -> bytes:
    """Up to ``limit`` bytes of ``fd`` from ``offset``, read in READ_CHUNK pieces (never more than asked)."""
    chunks, got = [], 0
    while got < limit:
        chunk = os.pread(fd, min(READ_CHUNK, limit - got), offset + got)
        if not chunk:
            break
        chunks.append(chunk)
        got += len(chunk)
    return b"".join(chunks)


def is_text(sample: bytes) -> bool:
    """Whether the first bytes of a file read as UTF-8 text: no NUL, and at most BAD_UTF8_SHARE of its characters undecodable."""
    if b"\0" in sample:
        return False
    words = sample[:utf8_end(sample)].decode("utf-8", "replace")
    return words.count("\ufffd") <= len(words) * BAD_UTF8_SHARE


def utf8_end(data: bytes) -> int:
    """Where ``data`` ends before a character its last bytes start but do not finish."""
    for back in range(1, min(4, len(data)) + 1):
        byte = data[-back]
        if byte < 0x80:
            return len(data)
        if byte >= 0xC0:
            need = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
            return len(data) if back >= need else len(data) - back
    return len(data)


def utf8_start(data: bytes) -> int:
    """Where the first whole character of ``data`` starts (a tail can begin inside one)."""
    for at in range(min(3, len(data))):
        if not 0x80 <= data[at] < 0xC0:
            return at
    return min(3, len(data))
