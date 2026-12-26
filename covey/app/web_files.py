"""网页上传的附件 (docs/web.md, COVEY_WEB=1; data contract v21): the files the owner attached to a ``say`` on the page, taken from the page's
/openapi in parts and saved in the topic's incoming_media, where a Feishu message's attachments are saved (app/app.py), so the turn's
words list them as Feishu's do (core/attachments.py attachment_block: an image is 图片 N and reaches the model as an image, any other file is
文件 N with its name) and the page shows them back as the turn's images (data contract v19).

A file that cannot be taken whole (gone, not finished, bigger than it said or than MAX_BYTES) fails the whole ``say``: no turn starts with half
of what the owner sent. Nothing is kept of the page's copy here but the saved file."""
from __future__ import annotations

import base64
import contextlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
import mimetypes
import re
from pathlib import Path

from covey.core.attachments import ListedAttachment, attachment_block

MAX_FILES = 9
MAX_BYTES = 20 * 1024 * 1024
FETCH_WORKERS = 3  # Requests at once for one say's files: the page's gateway gives all of Covey about ten a second.
PART_WORKERS = FETCH_WORKERS
UPLOAD_ID = re.compile(r"[0-9a-f]{16,64}")
UNSAFE = re.compile(r"[^\w.\-（）()一-鿿]+")
NAME_CHARS = 80


def safe_name(name, mime="") -> str:
    """A file name safe in a directory: the last part of ``name``, odd characters made ``_``, at most NAME_CHARS; an image without its
    extension gets the one of its type."""
    base = UNSAFE.sub("_", Path(str(name or "")).name).strip("._") or "file"
    if "." not in base and mime:
        base += mimetypes.guess_extension(mime) or ""
    stem, dot, ext = base.rpartition(".")
    if len(base) > NAME_CHARS:
        base = (stem[:NAME_CHARS - len(ext) - 1] + "." + ext) if dot and len(ext) <= 10 else base[:NAME_CHARS]
    return base


def listed(files) -> list:
    """The page's ``files`` of a say, checked: [{id, name, mime, size}]; ValueError says what is wrong."""
    if files in (None, ""):
        return []
    if not isinstance(files, list):
        raise ValueError("附件的格式不对")
    if len(files) > MAX_FILES:
        raise ValueError(f"一句话最多带 {MAX_FILES} 个附件")
    out = []
    for each in files:
        if not isinstance(each, dict) or not UPLOAD_ID.fullmatch(str(each.get("id") or "")):
            raise ValueError("附件的编号不对")
        out.append({"id": str(each["id"]), "name": str(each.get("name") or "")[:200], "mime": str(each.get("mime") or "")[:100]})
    return out


@dataclass(frozen=True)
class Upload:
    """A file the page holds whole, as its /sync/upload describes it."""

    id: str
    name: str  # What the page's say called it: the name an error gives.
    saved_as: str
    mime: str
    size: int
    parts: int


@contextlib.contextmanager
def _naming(name):
    """An error inside is raised as ValueError saying which file could not be taken and why."""
    from covey.app.web_push_client import WebError
    try:
        yield
    except WebError as exc:
        raise ValueError(f"附件 {name} 取不到：" + ("已过期或没传完" if exc.status == 404 else str(exc))) from None
    except (TypeError, ValueError) as exc:
        if str(exc).startswith("附件 "):
            raise
        raise ValueError(f"附件 {name} 取不到：内容不对") from None


def _described(request, max_bytes, each) -> Upload:
    name = each["name"] or "附件"
    with _naming(name):
        meta = request("GET", f"/sync/upload?id={each['id']}")
        size, parts = int(meta.get("size") or 0), int(meta.get("parts") or 0)
        if not meta.get("done") or parts <= 0:
            raise ValueError(f"附件 {name} 还没传完")
        if size < 0:
            raise ValueError(f"附件 {name} 大小不对")
        if size > max_bytes:
            raise ValueError(f"附件 {name} 超过 {max_bytes // 1024 // 1024} MB")
        return Upload(each["id"], name, str(meta.get("name") or name), str(meta.get("mime") or each["mime"]), size, parts)


def _batches(uploads, max_bytes):
    """Neighbouring ``uploads`` fetched together, as [(place, upload)]: as many as ``max_bytes`` holds, at least one. Small
    pictures of one part each come side by side, and what is in memory at once stays at one large file's size."""
    batch, held = [], 0
    for place, upload in enumerate(uploads):
        if batch and held + upload.size > max_bytes:
            yield batch
            batch, held = [], 0
        batch.append((place, upload))
        held += upload.size
    yield batch


def fetch(request, media_dir, files, max_bytes=MAX_BYTES) -> list:
    """Each of ``files`` (``listed``) taken from the page with ``request`` (app/web_push_client.py Client.request, called on
    FETCH_WORKERS threads at once) and saved under ``media_dir``: ListedAttachment each, in order. A file the page says is
    over ``max_bytes`` is refused before any part is taken. A file is saved, and its parts let go, as its last part comes.
    ValueError names the file that could not be taken and why: the requests not begun are dropped, and the files saved before
    it are removed again (one only overwritten stays)."""
    if not files:
        return []
    media_dir, saved, created = Path(media_dir), [None] * len(files), []

    def part(upload, n):
        with _naming(upload.name):
            return base64.b64decode(str((request("GET", f"/sync/upload/part?id={upload.id}&n={n}") or {}).get("data") or ""), validate=True)

    with ThreadPoolExecutor(FETCH_WORKERS, thread_name_prefix="web-fetch") as pool:
        try:
            asked = {pool.submit(_described, request, max_bytes, each): place for place, each in enumerate(files)}
            told = {asked[done]: done.result() for done in as_completed(asked)}  # The first that cannot be had ends it, whichever it is.
            uploads = [told[place] for place in range(len(files))]
            for batch in _batches(uploads, max_bytes):
                coming = {pool.submit(part, upload, n): (place, n) for place, upload in batch for n in range(upload.parts)}
                chunks = {place: {} for place, _ in batch}
                for done in as_completed(coming):
                    place, n = coming.pop(done)
                    upload, got = uploads[place], chunks[place]
                    got[n] = done.result()
                    total = sum(map(len, got.values()))
                    if total > upload.size:
                        raise ValueError(f"附件 {upload.name} 比它说的大")
                    if len(got) < upload.parts:
                        continue
                    if total != upload.size:
                        raise ValueError(f"附件 {upload.name} 不完整")
                    media_dir.mkdir(parents=True, exist_ok=True)
                    path = media_dir / f"web-{upload.id[:16]}-{safe_name(upload.saved_as, upload.mime)}"
                    if not path.exists():
                        created.append(path)
                    path.write_bytes(b"".join(got[at] for at in range(upload.parts)))
                    del chunks[place]
                    kind = "image" if upload.mime.startswith("image/") else "file"
                    saved[place] = ListedAttachment(kind, "" if kind == "image" else upload.saved_as, str(path))
        except Exception:
            pool.shutdown(wait=False, cancel_futures=True)
            for path in created:  # A say or answer that fails keeps none of the files it took before the one that failed.
                path.unlink(missing_ok=True)
            raise
    return saved


def with_files(text, items) -> str:
    """The owner's words followed by the attachments block, as a Feishu message's model text has it."""
    block = "\n".join(attachment_block(items))
    return "\n\n".join(part for part in (str(text or "").strip(), block) if part)
