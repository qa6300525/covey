"""The images of a turn on the web page (docs/web.md, COVEY_WEB=1, data contract v19): the ones the owner sent with his
words and the ones a task showed him (its checkpoint's ``show_images``), sent up once each, and the turn says which by id alone.

- Which: an owner line's images are the files its words list under "收到的附件" (feishu/media.py), those of the messages it quotes
  or forwards, or name in plain words (a hand-on that quotes a screenshot), and only files in a topic's ``incoming_media/`` of this
  state directory; a task's are its checkpoint's
  ``show_images`` (app/turns/turn_images.py ``wanted``), none of a task on a device. At most PER_TURN a turn, none over MAX_SOURCE bytes.
- Sent: a thumbnail (long side THUMB_SIDE) and a large one (FULL_SIDE), WebP, each at most as many bytes as the page takes in one image
  (``Client.image_bytes``: MAX_PART to a page that does not say, so the request stays under its 1 MiB body limit; up to 3 MB to one of
  data contract v44 that says more); Pillow makes them. Without Pillow a PNG, JPEG, WebP or GIF of at most that many bytes goes up as it is, both
  sizes the same file; a larger one is not sent. The id is the SHA-256 of the file (its first ID_CHARS hex digits): the same image goes
  up once. The page keeps an image KEEP_DAYS after the message it came with (``expires_at``), and so does this side: an image of an
  older message is not sent and its ref says ``gone``. The same image in a later message (a screenshot shown again, a picture sent
  twice) needs the page to keep it longer: it goes up again with the later expiry (the page keeps the later one) once that is more than
  EXTEND_SLACK later than what the page has, and a ref to an image the page has already dropped waits for that upload, so the page is
  never asked for an image it no longer has while its message is younger than KEEP_DAYS.
- Never on the page: a local path. ``scrub`` takes them out of the words (the attachment blocks become their "附件：…" line).
- ``<state>/web/images.json``: the ids the page has (with their size and expiry) and which file was which id, so a restart neither
  sends nor hashes them again; and which id a chat plugin's picture is on the page (``resources``: a chat picture by its resource key
  and size, an avatar, an emoji, never by message), so the receipts of a chat's messages carry the ids the page can draw at once
  (app/web/web_plugins.py) and a picture forwarded into another chat is not fetched again."""
from __future__ import annotations

import base64
import contextlib
import functools
import hashlib
import io
import re
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from covey.app.turns.turn_images import wanted
from covey.app.web.web_push_client import SmoothPacer
from covey.core import web_sync
from covey.core.attachments import (ATTACHMENT_LINE_RE, ATTACHMENTS_HEADER, ATTACHMENTS_HINT, FAILED_HEADER, attachment_summary,
                                    listed_attachments, strip_topic_root)
from covey.core.checkpoint import read_checkpoint
from covey.core.state import read_object, write_json
from covey.feishu.message_parts import (is_card_fallback_image_file, is_card_fallback_image_id,
                                        strip_card_fallback_lines)

LEDGER_FILE = "images.json"
PER_TURN = 9
MAX_SOURCE = 20 * 1024 * 1024
MAX_PART = web_sync.IMAGE_PART  # Bytes of one encoded image to a page that does not say its limits: base64 in its request stays under 1 MiB.
THUMB_SIDE, FULL_SIDE = 480, 2048
THUMB_WEBP_METHOD, FULL_WEBP_METHOD = 1, 4
MAX_PIXELS = 60_000_000
ID_CHARS = 32
KEEP_DAYS = 90
EXTEND_SLACK = 86400  # Seconds: a later message's expiry this much past the page's sends the image again (WebImages.lasts).
UPLOADS_PER_STEP = 8  # Images sent in one push step, and at most UPLOAD_SECONDS of it: a step must keep moving (web_sync STUCK_SECONDS).
UPLOAD_SECONDS = 20.0
TOUCH_UPLOAD_SECONDS = 8.0  # The touch's upload of what the page just sent (web_sync.WebSync.touch_once): its step is stuck after 15 s.
PUT_WAIT = 5.0  # Seconds a plugin's chat picture waits for another upload to let go of the images (WebImages.put_bytes).
PUT_BATCH_WORKERS = 4  # Parallel image encode workers for avatar batches.
BATCH_UPLOAD_MAX = 20  # Maximum thumbnails packed into one batch POST /sync/image request.
BATCH_UPLOAD_RAW_BYTES = 700_000  # Cap raw bytes per batch so base64 JSON stays well under 1 MiB.
BATCH_UNSUPPORTED_COOLDOWN = 600.0  # Cooldown after 400/403/404 from an older server or restricted gateway before probing batch again.
BATCH_429_RETRY_WAIT = 1.6  # Wait for gateway cooldown before one retry on HTTP 429 during batch/fallback image uploads.
FALLBACK_SINGLE_WORKERS = 2  # Bounded concurrency for single-image fallback so remote gateways are not flooded.
FALLBACK_SINGLE_GAP = 0.16  # Minimum spacing (seconds) between fallback single-image uploads to a remote HTTPS gateway.
SAVE_INTERVAL_SECONDS = 12.0  # Coalesce single-image images.json writes to at most once per 12 s on disk.
PLUGIN_KEEP_DAYS = 7  # A plugin's chat picture is asked for again after this: the plugin still has it.
FULL_LATER_MAX = 8  # Full sizes waiting to go up behind their thumbnails for a page that does not say which size (put_bytes).
RECALL_SLACK = 86400  # Seconds a plugin picture's id must still last on the page to be handed out without asking (WebImages.recall).
RESOURCE_KINDS = ("thumb", "full", "avatar", "emoji")  # What a plugin picture's resource is (WebImages.remember).
RESOURCES_KEPT = 20000
FILES_KEPT = 20000
BAD_KEPT = 2000
MEDIA = "incoming_media"
RAW_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}
# A path to a received file in plain words (a hand-on's "截图: /…/incoming_media/x.png"), in backquotes or not.
# Backquoted paths allow parentheses directly (web_files.UNSAFE permits () and （） in uploaded filenames); bare paths
# allow balanced parenthesized segments inside the filename while still stopping before an outer closing paren or bracket.
PATH_RE = re.compile(
    r"`(/[^`\n]*/" + MEDIA + r"/[^`\n]+)`"
    r"|(/[^\s`'\"<>()（）\[\]]*/" + MEDIA + r"/(?:[^\s`'\"<>()（）\[\]，。；]|\([^\s`'\"<>()（）\[\]，。；]+\)|（[^\s`'\"<>()（）\[\]，。；]+）)+)"
)
IMAGE_WORD = "（图片）"
CARD_PLACEHOLDER_WORD = "[卡片消息]"
# Owner lines cleaned for the page (``scrub``, ``clean_card_fallback``), kept by their words: a running lead's whole history (hundreds
# of lines) is built again every second, and the same words come out the same each time (12-09: 3 % of the Bridge's CPU).
TEXTS_KEPT = 8192
_ATTACHMENT_IMAGE_RE = re.compile(r"^附件：图片 (\d+) 张(?:、(.+))?$")
_ATTACHMENT_IMAGE_FAILED_RE = re.compile(r"^附件：图片 (\d+) 张(，.+)$")

try:  # Pillow is optional: without it only small images go up as they are.
    from PIL import Image, ImageOps
except ImportError:  # pragma: no cover - depends on the machine
    Image = ImageOps = None


class BadImage(ValueError):
    """A file that is not sent: unreadable, not an image, too large."""


def scrub(text) -> str:
    """``text`` without local paths of received files: each "收到的附件" block becomes its "附件：…" line (none when the line before
    already is one, as a display text's is), a "附件下载失败" block the count of what failed, any other path to a received file
    IMAGE_WORD. The same words give the same line: kept (TEXTS_KEPT)."""
    return _scrubbed(str(text or ""))


@functools.lru_cache(maxsize=TEXTS_KEPT)
def _scrubbed(text: str) -> str:
    lines = text.split("\n")
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        head = line.strip()
        if head in (ATTACHMENTS_HEADER, FAILED_HEADER):
            images = files = failed = 0
            gap = False  # blank lines just before what ends the block: kept, so an answer's 用户补充说明 stays its own paragraph
            i += 1
            while i < len(lines):
                item = lines[i].strip()
                if not item:
                    gap, i = True, i + 1
                    continue
                if head == ATTACHMENTS_HEADER and (match := ATTACHMENT_LINE_RE.fullmatch(item)):
                    images, files = (images + 1, files) if match[1] == "图片" else (images, files + 1)
                elif head == ATTACHMENTS_HEADER and item == ATTACHMENTS_HINT:
                    pass
                elif head == FAILED_HEADER and item.startswith("- "):
                    failed += 1
                else:
                    break
                gap, i = False, i + 1
            summary = attachment_summary(images, files, failed)
            before = next((each for each in reversed(out) if each.strip()), "")
            if summary and not (head == ATTACHMENTS_HEADER and before.startswith("附件：")):
                out.append(f"附件：{summary}")
            if gap and i < len(lines):
                out.append("")
            continue
        out.append(PATH_RE.sub(IMAGE_WORD, line))
        i += 1
    return "\n".join(out).rstrip()


def clean_card_fallback(text, dropped_images: int = 0) -> str:
    """Remove standalone Feishu card upgrade fallback lines from displayed owner text and adjust
    ``附件：图片 N 张`` summary lines by ``dropped_images`` filtered fallback placeholders. Kept by its words (TEXTS_KEPT)."""
    return _without_fallback(str(text or ""), max(0, int(dropped_images or 0)))


@functools.lru_cache(maxsize=TEXTS_KEPT)
def _without_fallback(raw: str, dropped_images: int) -> str:
    cleaned = strip_card_fallback_lines(raw)
    changed = cleaned != raw
    remaining = dropped_images
    if remaining and cleaned:
        out = []
        for line in cleaned.split("\n"):
            stripped = line.strip()
            match = (_ATTACHMENT_IMAGE_RE.fullmatch(stripped) or _ATTACHMENT_IMAGE_FAILED_RE.fullmatch(stripped)) if remaining else None
            if match:
                count = int(match.group(1))
                rest = match.group(2) or ""
                taken = min(count, remaining)
                left = count - taken
                remaining -= taken
                changed = True
                if left:
                    sep = "" if rest.startswith("，") else ("、" if rest else "")
                    out.append(f"附件：图片 {left} 张{sep}{rest}")
                elif rest:
                    out.append(f"附件：{rest.lstrip('，')}")
                continue
            out.append(line)
        cleaned = "\n".join(out).strip()
    if not cleaned and (changed or dropped_images > 0):
        return CARD_PLACEHOLDER_WORD
    return cleaned


def listed(text) -> str:
    """The images ``text`` lists (a task's prompt): under "收到的附件" and those of the messages it quotes or forwards
    (core/attachments.py listed_attachments), one backquoted path a line; '' for none."""
    return "\n".join(f"`{item.path}`" for item in listed_attachments(text) if item.kind == "image")


def _is_fallback_sent(path, ident="") -> bool:
    if ident:
        return is_card_fallback_image_id(ident)
    return is_card_fallback_image_file(path)


def media_paths(text, state) -> list[Path]:
    """The received images ``text`` names (its attachment blocks and plain paths), in order, once each: files in
    ``<state>/topics/<topic>/incoming_media/`` only, skipping TOPIC_ROOT_HEAD background blocks."""
    root = Path(state).resolve() / "topics"
    found, seen = [], set()
    for match in PATH_RE.finditer(strip_topic_root(str(text or ""))):
        raw = match.group(1) or match.group(2)
        path = Path(raw)
        if path.suffix.lower() not in RAW_TYPES and path.suffix.lower() not in (".bmp", ".tif", ".tiff"):
            continue
        try:
            real = path.resolve()
        except (OSError, RuntimeError):
            continue
        if real.parent.name != MEDIA or real.parent.parent.parent != root or real in seen:
            continue
        seen.add(real)
        found.append(real)
    return found[:PER_TURN]


def encode(path, max_part=MAX_PART) -> tuple:
    """(width, height, thumb, full, mime) of the image at ``path``, each at most ``max_part`` bytes: WebP bytes from Pillow, or the
    file itself without it."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise BadImage(type(exc).__name__) from None
    if not 0 < size <= MAX_SOURCE:
        raise BadImage("size")
    if Image is None:
        mime = RAW_TYPES.get(path.suffix.lower())
        if mime is None or size > max_part:
            raise BadImage("no Pillow")
        data = path.read_bytes()
        return 0, 0, data, data, mime
    return _encoded(path, max_part)


def encode_bytes(
    data: bytes,
    mime: str,
    max_part=MAX_PART,
    *,
    thumb_only: bool = False,
    full_only: bool = False,
) -> tuple:
    """``encode`` for a picture already read into memory (a plugin's chat picture), of the type ``mime`` its bytes say."""
    if not 0 < len(data) <= MAX_SOURCE:
        raise BadImage("size")
    if Image is None:
        if mime not in RAW_TYPES.values() or len(data) > max_part:
            raise BadImage("no Pillow")
        return 0, 0, (None if full_only else data), (None if thumb_only else data), mime
    return _encoded(io.BytesIO(data), max_part, thumb_only=thumb_only, full_only=full_only)


def _encoded(source_file, max_part, thumb_only: bool = False, full_only: bool = False) -> tuple:
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with Image.open(source_file) as source:
            source.seek(0)
            image = ImageOps.exif_transpose(source)
            image.load()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise BadImage(type(exc).__name__) from None
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA" if "A" in image.mode or "transparency" in image.info else "RGB")
    width, height = image.size
    thumb = None if full_only else _webp(image, THUMB_SIDE, 80, max_part, method=THUMB_WEBP_METHOD)
    full = None if thumb_only else _webp(image, FULL_SIDE, 85, max_part, method=FULL_WEBP_METHOD)
    return width, height, thumb, full, "image/webp"


def _webp(image, side, quality, max_part=MAX_PART, *, method: int = FULL_WEBP_METHOD) -> bytes:
    """``image`` within ``side`` × ``side`` as WebP, at ``quality`` or lower (and smaller) until it is at most ``max_part`` bytes."""
    while True:
        copy = image.copy()
        copy.thumbnail((side, side))
        buffer = io.BytesIO()
        copy.save(buffer, "WEBP", quality=quality, method=method)
        data = buffer.getvalue()
        if len(data) <= max_part or side < 256:
            return data
        if quality > 60:
            quality -= 10
        else:
            side = int(side * 0.8)


def _wait_429(exc, stop) -> bool:
    """After HTTP 429 from the page: wait its Retry-After (bounded by the client) or BATCH_429_RETRY_WAIT, then True to retry once.
    False when ``exc`` is not a 429 or the Bridge is stopping (``stop``, its shutdown event) meanwhile."""
    if getattr(exc, "status", 0) != 429:
        return False
    hint = getattr(exc, "retry_after", None)
    delay = float(hint) if isinstance(hint, (int, float)) and not isinstance(hint, bool) and hint > 0 else BATCH_429_RETRY_WAIT
    if stop is None:
        time.sleep(delay)
        return True
    return not stop.wait(delay)


def _request_429(client, method: str, path: str, body, stop=None) -> dict:
    """One request of the image channel with one retry after HTTP 429 (``_wait_429``): an avatar batch, a chat picture or its
    full size that met the gateway's limit went without the picture before."""
    try:
        return client.request(method, path, body)
    except Exception as exc:
        if not _wait_429(exc, stop):
            raise
    return client.request(method, path, body)


def _upload_parts(
    client,
    ident: str,
    expires: float,
    encoded: tuple,
    moved=None,
    *,
    thumb_only: bool = False,
    full_only: bool = False,
    stop=None,
) -> tuple[int, int]:
    width, height, thumb, full, mime = encoded
    if thumb_only:
        parts = (("thumb", thumb),)
    elif full_only:
        parts = (("full", full),)
    else:
        parts = (("thumb", thumb), ("full", full))
    for part, data in parts:
        try:
            _request_429(client, "POST", "/sync/image", {"id": ident, "v": part, "mime": mime, "w": width, "h": height,
                                                        "expires_at": int(expires), "data": base64.b64encode(data).decode()}, stop)
        except Exception as exc:
            if getattr(exc, "status", 0) in (400, 413):
                raise BadImage(f"refused {exc.status}") from None
            raise
        if moved is not None:
            moved()
    return width, height


def _callers_share(client) -> Callable:
    """The share of the gateway's tokens this thread's requests take (app/web/web_push_client.py: a chat picture's own,
    ``Client.media``, or the owner's operation's, ``Client.urgent``), for the worker threads it hands uploads to: a thread
    does not inherit it."""
    local = getattr(client, "local", None)
    for name in ("media", "urgent"):
        if getattr(local, name, False) and callable(getattr(client, name, None)):
            return getattr(client, name)
    return contextlib.nullcontext


def file_id(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()[:ID_CHARS]


def resolve_local_files(state_dir, image_ids) -> list[tuple[str, Path]]:
    """Resolve previously synced web image ids back to readable local files inside ``state_dir`` via
    ``<state>/web/images.json`` (used when forwarding a turn's existing images to a project lead without re-uploading)."""
    wanted_ids = list(dict.fromkeys(
        ident for x in (image_ids or ())
        if (ident := str(x).strip().lower()) and not is_card_fallback_image_id(ident)
    ))[:PER_TURN]
    if not wanted_ids:
        return []
    state = Path(state_dir).resolve()
    data = read_object(state / web_sync.FOLDER / LEDGER_FILE)
    files = data.get("files") if isinstance(data.get("files"), dict) else {}
    by_id: dict[str, Path] = {}
    for raw_path, meta in files.items():
        if not (isinstance(meta, list) and len(meta) == 3):
            continue
        img_id = str(meta[2] or "").strip().lower()
        if img_id not in wanted_ids or img_id in by_id:
            continue
        try:
            real = Path(raw_path).resolve()
            if state not in real.parents or not real.is_file():
                continue
            if not 0 < real.stat().st_size <= MAX_SOURCE:
                continue
        except OSError:
            continue
        by_id[img_id] = real
    return [(img_id, by_id[img_id]) for img_id in wanted_ids if img_id in by_id]


class WebImages:
    """The images of the turns the push builds: ``refs`` says what a turn carries and remembers what is still to be sent;
    ``upload`` sends some of it and says which topics to build again. The quick looks' thread and the pass's both build turns
    (app/web/web_sync.py): what they change here is one dict entry at a time (a file's id, a pending image), which needs no lock. The
    pass's thread uploads, and so does the touch's, the images of the topics the page just acted on (an image the owner sent there is
    on the page within seconds, not after a pass step slowed by the network disk): one at a time (``lock``), which alone changes
    ``ids`` and ``bad`` and saves."""

    def __init__(self, state, log=None, stop=None) -> None:
        self.state = Path(state)
        self.log = log
        self.stop = stop  # The Bridge's shutdown event: a wait before retrying after HTTP 429 ends with it (_wait_429).
        self.loaded = False
        self.ids = {}  # id -> [width, height, expires_at]: on the page.
        self.files = {}  # str(path) -> [size, mtime_ns, id]
        self.bad = {}  # id -> why it is not sent (not an image, too large, refused)
        self.pending = {}  # str(path) -> (topic, expires_at), in the order the turns asked; the latest expiry a turn asked for
        self.unextended = set()  # ids on the page the page refused to take again (a later expiry): not asked again in this process
        self.thumb_only_ids = set()  # ids uploaded with thumb_only=True in this process (upgraded if full is requested later)
        self.checkpoints = {}  # (checkpoint path, mtime_ns) -> [(path, note)]
        self.named = {}  # an owner line's words -> media_paths of them (a hot topic is built every second: no path resolved again)
        self.backfilled = 0.0  # When every topic's turns were built once with their images (the first pass after this came).
        self.changed = False
        self.lock = threading.RLock()  # Metadata lock only (ids/files/bad/pending); never held across network or disk I/O.
        self.upload_lock = threading.Lock()  # Serializes background pass/touch topic uploads without blocking interactive calls.
        self._save_lock = threading.Lock()  # Serializes images.json disk writes off self.lock.
        self._save_timer: threading.Timer | None = None
        self._save_thread: threading.Thread | None = None
        self._save_pending_now: float | None = None
        self._last_save_mono = 0.0
        self._batch_unsupported_until = 0.0
        self._fallback_pacer = SmoothPacer(FALLBACK_SINGLE_GAP)
        self.resources = {}  # "<plugin>\n<kind>\n<key>" -> [id, width, height]: a plugin's picture on the page (``remember``).
        self._later_pool: ThreadPoolExecutor | None = None  # One thread sending full sizes behind thumbnails (put_bytes full_later).
        self._later: dict[str, Future] = {}
        self.load()

    # -- the ledger -----------------------------------------------------------------------------------------------------

    def path(self) -> Path:
        return self.state / web_sync.FOLDER / LEDGER_FILE

    def load(self) -> None:
        self.loaded = True
        data = read_object(self.path())
        ids, files, bad = data.get("ids"), data.get("files"), data.get("bad")
        self.ids = {key: value for key, value in (ids if isinstance(ids, dict) else {}).items()
                    if isinstance(value, list) and len(value) == 3}
        self.files = {key: value for key, value in (files if isinstance(files, dict) else {}).items()
                      if isinstance(value, list) and len(value) == 3}
        self.bad = dict(bad) if isinstance(bad, dict) else {}
        raw_thumb_only = data.get("thumb_only")
        if isinstance(raw_thumb_only, list):
            self.thumb_only_ids = {str(x) for x in raw_thumb_only if str(x) in self.ids}
        else:
            self.thumb_only_ids = set()
        self.backfilled = data.get("backfilled") if isinstance(data.get("backfilled"), (int, float)) else 0.0
        resources = data.get("resources")
        self.resources = {key: value for key, value in (resources if isinstance(resources, dict) else {}).items()
                          if isinstance(value, list) and len(value) == 3 and isinstance(value[0], str)}

    def _snapshot_for_save(self, now=None) -> dict | None:
        with self.lock:
            if not self.changed:
                return None
            now = time.time() if now is None else now
            self.ids = {key: value for key, value in self.ids.items() if (value[2] or now) >= now - 30 * 86400}
            self.thumb_only_ids &= set(self.ids)
            if len(self.files) > FILES_KEPT:
                self.files = dict(list(self.files.items())[-FILES_KEPT:])
            if len(self.bad) > BAD_KEPT:
                self.bad = dict(list(self.bad.items())[-BAD_KEPT:])
            # A resource goes with its id: once the page no longer has the picture, the next look sends it again.
            self.resources = {key: value for key, value in self.resources.items() if value[0] in self.ids}
            if len(self.resources) > RESOURCES_KEPT:
                self.resources = dict(list(self.resources.items())[-RESOURCES_KEPT:])
            payload: dict = {
                "ids": dict(self.ids),
                "files": dict(self.files),
                "bad": dict(self.bad),
                "backfilled": self.backfilled,
                "resources": dict(self.resources),
            }
            if self.thumb_only_ids:
                payload["thumb_only"] = sorted(self.thumb_only_ids)
            self.changed = False
            return payload

    def save(self, now=None) -> None:
        """Persist images.json off ``self.lock`` so interactive image reads/uploads never stall on disk I/O."""
        with self._save_lock:
            payload = self._snapshot_for_save(now)
            if payload is None:
                return
            try:
                self.path().parent.mkdir(parents=True, exist_ok=True)
                write_json(self.path(), payload)
                self._last_save_mono = time.monotonic()
            except OSError:
                with self.lock:
                    self.changed = True

    def _flush_save_worker(self) -> None:
        try:
            while True:
                with self.lock:
                    if not self.changed:
                        self._save_thread = None
                        return
                    pending_now = self._save_pending_now
                    self._save_pending_now = None
                self.save(pending_now)
        finally:
            with self.lock:
                if self._save_thread is threading.current_thread():
                    self._save_thread = None

    def _start_save_thread_locked(self) -> None:
        if self._save_thread is not None and self._save_thread.is_alive():
            return
        thread = threading.Thread(target=self._flush_save_worker, name="web-images-save", daemon=True)
        self._save_thread = thread
        thread.start()

    def _on_save_timer(self) -> None:
        with self.lock:
            self._save_timer = None
            if self.changed:
                self._start_save_thread_locked()

    def _schedule_save(self, now=None, batch_end: bool = False) -> None:
        """Throttle images.json writes to every SAVE_INTERVAL_SECONDS or flush asynchronously at batch end."""
        with self.lock:
            if not self.changed:
                return
            self._save_pending_now = now
            elapsed = time.monotonic() - self._last_save_mono
            if batch_end or self._last_save_mono == 0.0 or elapsed >= SAVE_INTERVAL_SECONDS:
                timer = self._save_timer
                self._save_timer = None
                if timer is not None:
                    timer.cancel()
                self._start_save_thread_locked()
                return
            if self._save_timer is None:
                delay = max(0.05, SAVE_INTERVAL_SECONDS - elapsed)
                timer = threading.Timer(delay, self._on_save_timer)
                timer.daemon = True
                self._save_timer = timer
                timer.start()

    def wait_background(self, timeout: float = 5.0) -> None:
        """Drain the full sizes still going up behind their thumbnails and a pending async images.json flush (for shutdown and
        tests)."""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self.lock:
            later = list(self._later.values())
        for fut in later:
            with contextlib.suppress(Exception):  # Its worker logged what went wrong.
                fut.result(timeout=max(0.01, deadline - time.monotonic()))
        with self.lock:
            timer = self._save_timer
            self._save_timer = None
            save_thread = self._save_thread
        if timer is not None:
            timer.cancel()
        if save_thread is not None and save_thread.is_alive():
            save_thread.join(max(0.01, deadline - time.monotonic()))
        if self.changed:
            self.save()

    def mark_backfilled(self, now) -> None:
        self.backfilled, self.changed = now, True
        self.save(now)

    # -- what a turn carries --------------------------------------------------------------------------------------------

    def sent(self, text, topic, at, now) -> list:
        """The refs of the images the owner's line ``text`` (said at ``at``) came with."""
        return self.sent_with_dropped(text, topic, at, now)[0]

    def sent_with_dropped(self, text, topic, at, now) -> tuple[list, int]:
        """(refs, dropped_fallback_count) of the images the owner's line ``text`` came with."""
        text = str(text or "")
        if "/" + MEDIA + "/" not in text:
            return [], 0
        paths = self.named.get(text)
        if paths is None:
            if len(self.named) > 4096:
                self.named.clear()
            paths = self.named[text] = media_paths(text, self.state)
        kept, dropped = [], 0
        for path in paths:
            cached = self.files.get(str(path))
            if _is_fallback_sent(path, cached[2] if cached else ""):
                dropped += 1
                continue
            kept.append((path, ""))
        return self.refs(kept, "sent", topic, at, now, stable=True), dropped

    def shown(self, record, topic, at, now) -> list:
        """The refs of the images the task ``record`` showed its owner (its checkpoint's ``show_images``); none of a device's task."""
        raw = record.get("checkpoint_path") if isinstance(record, dict) else None
        if not raw or record.get("device"):
            return []
        path = Path(raw)
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return []
        found = self.checkpoints.get((raw, stamp))
        if found is None:
            if len(self.checkpoints) > 4096:
                self.checkpoints.clear()
            found = self.checkpoints[(raw, stamp)] = [(each, note) for each, note, _ in wanted(read_checkpoint(path))]
        return self.refs(found[:PER_TURN], "shown", topic, at, now)

    def refs(self, images, kind, topic, at, now, stable=False) -> list:
        """[{id, w, h, kind, note?, gone?}] of the ``images`` ((path, note)) already on the page, or gone with their message (no
        id then); the others wait in ``pending`` (``upload``)."""
        if not self.loaded:
            self.load()
        expires = (at or now) + KEEP_DAYS * 86400
        out = []
        for path, note in images:
            if kind == "sent":
                cached = self.files.get(str(path))
                if _is_fallback_sent(path, cached[2] if cached else ""):
                    continue
            if expires < now:  # Its message is older than KEEP_DAYS: the page has dropped it, nothing to hash or send.
                out.append({"id": "", "kind": kind, "gone": True, **({"note": note} if note else {})})
                continue
            ident = self.known(path, stable)
            if ident is None or ident in self.bad or (kind == "sent" and is_card_fallback_image_id(ident)):
                continue
            ref = {"id": ident, "kind": kind}
            if note:
                ref["note"] = note
            have = self.ids.get(ident)
            if have is None or (have[2] and have[2] <= now):  # Not on the page, or the page has dropped it: it waits for the upload.
                self.want(path, topic, expires)
                continue
            if not self.lasts(ident, expires, now) and ident not in self.unextended:
                self.want(path, topic, expires)  # On the page, but not as long as this message needs: sent again, the ref goes on.
            if have[0] and have[1]:
                ref.update(w=have[0], h=have[1])
            out.append(ref)
        return out

    def want(self, path, topic, expires) -> None:
        """``path`` waits for ``upload``, with the latest expiry a turn asked for (and that turn's topic)."""
        key = str(path)
        old = self.pending.get(key)
        if old is None or old[1] < expires:
            self.pending[key] = (topic, expires)

    def lasts(self, ident, expires, now) -> bool:
        """Whether the page has ``ident`` now and keeps it until ``expires`` (EXTEND_SLACK early is close enough: the same image of
        two messages a few minutes apart is not sent twice)."""
        have = self.ids.get(ident)
        return have is not None and (not have[2] or (have[2] > now and have[2] >= expires - EXTEND_SLACK))

    def known(self, path, stable=False):
        """The id of the file at ``path`` (hashed once per size and modification time); None for one that is not sent. ``stable``: a
        received file, never written again, so one hashed before is not even looked at."""
        if stable and str(path) in self.files:
            return self.files[str(path)][2]
        try:
            stat = Path(path).stat()
        except OSError:
            return None
        key = str(path)
        if not 0 < stat.st_size <= MAX_SOURCE:
            return None
        row = self.files.get(key)
        if row and row[0] == stat.st_size and row[1] == stat.st_mtime_ns:
            return row[2]
        try:
            ident = file_id(path)
        except OSError:
            return None
        self.files[key] = [stat.st_size, stat.st_mtime_ns, ident]
        self.changed = True
        return ident

    # -- sending --------------------------------------------------------------------------------------------------------

    def _has_fresh(self, ident: str, expires: float, now: float, *, thumb_only: bool) -> bool:
        if not self.lasts(ident, expires, now):
            return False
        if not thumb_only and ident in self.thumb_only_ids:
            return False
        return True

    def _record_uploaded(self, ident: str, width: int, height: int, expires: float, *, thumb_only: bool) -> None:
        before = self.ids.get(ident)
        prev_w = before[0] if before else 0
        prev_h = before[1] if before else 0
        prev_exp = before[2] if before else 0
        self.ids[ident] = [width or prev_w, height or prev_h, int(max(expires, prev_exp))]
        if thumb_only and (before is None or ident in self.thumb_only_ids):
            self.thumb_only_ids.add(ident)
        elif not thumb_only:
            self.thumb_only_ids.discard(ident)
        self.changed = True

    def send(self, client, raw, ident, expires, moved, encoded=None, *, thumb_only: bool = False) -> None:
        """Both sizes (or thumb alone when ``thumb_only``) of the image at ``raw`` to the page, as large as it takes
        (``client.image_bytes``; MAX_PART for a client without it), or of ``encoded`` (``encode``'s answer) when the caller
        encoded it already. BadImage: not an image to send, or one the page refused (400, 413)."""
        if encoded is None:
            most = getattr(client, "image_bytes", None)
            try:
                encoded = encode(raw, most() if callable(most) else MAX_PART)
            except OSError as exc:
                raise BadImage(type(exc).__name__) from None
        width, height = _upload_parts(client, ident, expires, encoded, moved, thumb_only=thumb_only, stop=self.stop)
        before = self.ids.get(ident)
        prev_w = before[0] if before else 0
        prev_h = before[1] if before else 0
        prev_exp = before[2] if before else 0
        self.ids[ident] = [width or prev_w, height or prev_h, int(max(expires, prev_exp))]
        thumb_only_ids = getattr(self, "thumb_only_ids", None)
        if isinstance(thumb_only_ids, set):
            if thumb_only and (before is None or ident in thumb_only_ids):
                thumb_only_ids.add(ident)
            elif not thumb_only:
                thumb_only_ids.discard(ident)
        self.changed = True

    def _upload_thumbs_batch(
        self,
        client,
        encoded_items: list[tuple[str, tuple]],
        expires: float,
        *,
        workers: int = PUT_BATCH_WORKERS,
    ) -> tuple[dict[str, tuple[int, int]], dict[str, str]]:
        """Pack up to BATCH_UPLOAD_MAX thumbnails into POST /sync/image (items payload); cool down 600s on 400/403/404
        and fall back to paced single-image uploads."""
        uploaded: dict[str, tuple[int, int]] = {}
        bad_updates: dict[str, str] = {}
        if not encoded_items:
            return uploaded, bad_updates

        share = _callers_share(client)
        is_remote_fn = getattr(client, "is_remote", None)
        pace_remote = bool(is_remote_fn()) if callable(is_remote_fn) else False

        def _fallback_single(items_to_send: list[tuple[str, tuple]]) -> None:
            def _send_one(pair: tuple[str, tuple]) -> tuple[str, tuple[int, int] | None, str | None]:
                ident, encoded = pair
                ctx = share()
                with ctx:
                    if pace_remote:
                        self._fallback_pacer.wait()
                    try:  # _upload_parts retries once itself after HTTP 429.
                        dims = _upload_parts(client, ident, expires, encoded, None, thumb_only=True, stop=self.stop)
                        return ident, dims, None
                    except BadImage as exc:
                        return ident, None, str(exc)
                    except Exception as exc:  # noqa: BLE001 - isolate single-item failure from the rest of the batch
                        if self.log:
                            self.log(f"web image batch item {ident[:8]} failed: {type(exc).__name__}: {exc}")
                        return ident, None, None

            pool_workers = max(1, min(FALLBACK_SINGLE_WORKERS, int(workers), len(items_to_send)))
            if pool_workers == 1:
                results = [_send_one(pair) for pair in items_to_send]
            else:
                with ThreadPoolExecutor(max_workers=pool_workers, thread_name_prefix="web-img") as pool:
                    results = list(pool.map(_send_one, items_to_send))
            for ident, dims, bad_reason in results:
                if dims is not None:
                    uploaded[ident] = dims
                elif bad_reason is not None:
                    bad_updates[ident] = bad_reason

        if time.monotonic() < self._batch_unsupported_until:
            _fallback_single(encoded_items)
            return uploaded, bad_updates

        chunks: list[list[tuple[str, tuple]]] = []
        cur_chunk: list[tuple[str, tuple]] = []
        cur_bytes = 0
        oversized: list[tuple[str, tuple]] = []
        for ident, encoded in encoded_items:
            thumb_bytes = encoded[2] or b""
            size = len(thumb_bytes)
            if size > BATCH_UPLOAD_RAW_BYTES:
                oversized.append((ident, encoded))
                continue
            if cur_chunk and (len(cur_chunk) >= BATCH_UPLOAD_MAX or cur_bytes + size > BATCH_UPLOAD_RAW_BYTES):
                chunks.append(cur_chunk)
                cur_chunk = []
                cur_bytes = 0
            cur_chunk.append((ident, encoded))
            cur_bytes += size
        if cur_chunk:
            chunks.append(cur_chunk)

        fallback_items: list[tuple[str, tuple]] = list(oversized)
        batch_broken = False
        for chunk in chunks:
            if batch_broken:
                fallback_items.extend(chunk)
                continue
            payload = {
                "items": [
                    {
                        "id": ident,
                        "v": "thumb",
                        "mime": encoded[4],
                        "w": encoded[0],
                        "h": encoded[1],
                        "expires_at": int(expires),
                        "data": base64.b64encode(encoded[2]).decode(),
                    }
                    for ident, encoded in chunk
                ],
            }
            resp = None
            batch_exc: Exception | None = None
            try:
                resp = _request_429(client, "POST", "/sync/image", payload, self.stop)
            except Exception as exc:  # noqa: BLE001 - fall back to single-image uploads on unsupported batch body
                batch_exc = exc
            if batch_exc is not None:
                status = getattr(batch_exc, "status", 0)
                if status in (400, 403, 404):
                    self._batch_unsupported_until = time.monotonic() + BATCH_UNSUPPORTED_COOLDOWN
                    batch_broken = True
                if self.log:
                    self.log(f"web image batch upload fallback: {type(batch_exc).__name__}: {batch_exc}")
                if status != 429:
                    fallback_items.extend(chunk)
                continue
            by_id = {ident: (encoded[0], encoded[1]) for ident, encoded in chunk}
            raw_uploaded = resp.get("uploaded") if isinstance(resp, dict) else None
            raw_rejected = resp.get("rejected") if isinstance(resp, dict) else None
            if isinstance(raw_rejected, list):
                for row in raw_rejected:
                    if isinstance(row, dict) and row.get("id"):
                        raw_reason = str(row.get("reason") or "rejected")
                        bad_updates[str(row["id"])] = raw_reason if len(raw_reason) <= 80 else f"{raw_reason[:79]}…"
            if isinstance(raw_uploaded, list):
                for rid in raw_uploaded:
                    sid = str(rid)
                    if sid in by_id:
                        uploaded[sid] = by_id[sid]
            else:
                for sid, dims in by_id.items():
                    if sid not in bad_updates:
                        uploaded[sid] = dims

        if fallback_items:
            _fallback_single(fallback_items)
        return uploaded, bad_updates

    def put_bytes(self, client, data: bytes, mime: str, now=None, *, full: bool = False, full_later: bool = False) -> dict:
        """A picture held in memory (a plugin's chat picture, app/web/web_plugins.py im_media; an artifact's) on the page now, kept
        there PLUGIN_KEEP_DAYS: {"id", "w", "h", "mime"}. Its id is its bytes' digest, so the same picture goes up once.

        The thumbnail alone unless ``full``: a chat bubble draws the thumbnail and the page asks for the full size when the owner
        opens the picture (im_media ``variant`` "full"). The full size used to go up behind every thumbnail, two more requests
        each on the gateway (2026-12-11). What the ledger says the page has is not sent again; what it does not is sent without
        asking the page first: ``/sync/images/have`` cost a request on every cold picture to spare a few KB on the rare one the
        page had, and the page keeps the later expiry of the two (its upsert), so a picture seen again a day later lasts again.
        Network I/O and WebP encoding run outside ``self.lock``.

        ``full_later``: the thumbnail now and the full size behind it on one background thread (in the caller's share of the
        gateway's tokens, at most FULL_LATER_MAX waiting), for a page that does not say which size it wants and opens the full
        size by its id alone."""
        ident = hashlib.sha256(data).hexdigest()[:ID_CHARS]
        now = time.time() if now is None else now
        expires = now + PLUGIN_KEEP_DAYS * 86400
        most = getattr(client, "image_bytes", None)
        max_part = most() if callable(most) else MAX_PART
        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            if not self.loaded:
                self.load()
            if ident in self.bad:
                raise BadImage(self.bad[ident])
            if self._has_fresh(ident, expires, now, thumb_only=not full):
                width, height, _ = self.ids[ident]
                if full_later and not full:
                    self._full_later(client, ident, data, mime, expires, max_part, now)
                return {"id": ident, "w": width, "h": height, "mime": mime}
            full_only = full and self._has_fresh(ident, expires, now, thumb_only=True)
        finally:
            self.lock.release()

        thumb_only = not full
        try:
            encoded = encode_bytes(data, mime, max_part, thumb_only=thumb_only, full_only=full_only)
            width, height = _upload_parts(client, ident, expires, encoded, None, thumb_only=thumb_only, full_only=full_only,
                                          stop=self.stop)
        except BadImage as exc:
            if self.lock.acquire(timeout=PUT_WAIT):
                try:
                    self.bad[ident] = str(exc)
                    self.changed = True
                finally:
                    self.lock.release()
                self._schedule_save(now)
            raise

        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            self._record_uploaded(ident, width, height, expires, thumb_only=thumb_only)
            width, height, _ = self.ids[ident]
        finally:
            self.lock.release()
        self._schedule_save(now)
        if full_later and not full:
            self._full_later(client, ident, data, mime, expires, max_part, now)
        return {"id": ident, "w": width, "h": height, "mime": mime}

    # compat: pages of data contract < 91 (no im_media ``variant``) until every page in use says 91 or newer.
    def _full_later(self, client, ident: str, data: bytes, mime: str, expires: float, max_part: int, now: float) -> None:
        """The full size of ``ident`` after its thumbnail, on one background thread in the caller's share of the gateway's
        tokens (put_bytes ``full_later``). Skipped when it is already on the page, waiting, or FULL_LATER_MAX are."""
        share = _callers_share(client)
        with self.lock:
            if ident in self._later or len(self._later) >= FULL_LATER_MAX or self._has_fresh(ident, expires, now, thumb_only=False):
                return
            if self._later_pool is None:
                self._later_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="web-img-full")
            pool = self._later_pool

            def run() -> None:
                try:
                    with share():
                        encoded = encode_bytes(data, mime, max_part, full_only=True)
                        width, height = _upload_parts(client, ident, expires, encoded, None, full_only=True, stop=self.stop)
                    with self.lock:
                        self._record_uploaded(ident, width, height, expires, thumb_only=False)
                    self._schedule_save(now)
                except Exception as exc:  # noqa: BLE001 - the thumbnail is on the page; the full size is asked for again on open
                    if self.log:
                        self.log(f"web image full size {ident[:8]} not sent: {type(exc).__name__}: {exc}")
                finally:
                    with self.lock:
                        self._later.pop(ident, None)

            self._later[ident] = pool.submit(run)

    # -- a plugin's pictures by what they are ---------------------------------------------------------------------------

    def remember(self, plugin_id: str, kind: str, shown: dict[str, dict]) -> None:
        """What each of a plugin's pictures (``shown``: key -> put_bytes' answer, or {"id"} alone for an avatar or an emoji) is on
        the page, by its ``kind`` (RESOURCE_KINDS: a chat picture's resource key at the thumbnail or full size, an avatar's key, an
        emoji's key). Kept in images.json as long as the page keeps the id."""
        if kind not in RESOURCE_KINDS or not shown:
            return
        with self.lock:
            for key, image in shown.items():
                ident = str(image.get("id") or "")
                if not key or not ident:
                    continue
                entry = f"{plugin_id}\n{kind}\n{key}"
                self.resources.pop(entry, None)  # Moved to the end: the oldest go first past RESOURCES_KEPT.
                self.resources[entry] = [ident, int(image.get("w") or 0), int(image.get("h") or 0)]
            self.changed = True
        self._schedule_save()

    def recall(self, plugin_id: str, kind: str, keys, now=None) -> dict[str, dict]:
        """key -> {"id", "w", "h"} for those of ``keys`` the page has as ``kind`` for RECALL_SLACK more at least (the full size of a
        "full" one too). A key the page has dropped, or never had, is not in the answer: the page asks for it as before."""
        now = time.time() if now is None else now
        out: dict[str, dict] = {}
        with self.lock:
            for key in keys:
                row = self.resources.get(f"{plugin_id}\n{kind}\n{key}")
                if row is None:
                    continue
                have = self.ids.get(row[0])
                if have is None or row[0] in self.bad or (have[2] and have[2] < now + RECALL_SLACK):
                    continue
                if kind == "full" and row[0] in self.thumb_only_ids:
                    continue
                out[key] = {"id": row[0], "w": row[1] or have[0], "h": row[2] or have[1]}
        return out

    def forget(self, ident: str) -> bool:
        """The page said it no longer has ``ident`` (it answered 410 or 404 for it): the ledger stops saying it does, so the next
        put sends it again. False when the ledger did not have it."""
        with self.lock:
            if self.ids.pop(ident, None) is None:
                return False
            self.thumb_only_ids.discard(ident)
            self.changed = True
        self._schedule_save()
        return True

    def put_batch(
        self,
        client,
        items: list[tuple[bytes, str]],
        *,
        thumb_only: bool = False,
        now=None,
        workers: int = PUT_BATCH_WORKERS,
    ) -> list[dict | None]:
        """Batch-upload pictures (e.g. avatar batches): one bulk ``/sync/images/have``, parallel off-lock encode, single
        batch ``POST /sync/image`` upload for thumbnails (falling back to paced single uploads on 400/403/404), and async ledger flush."""
        if not items:
            return []
        now = time.time() if now is None else now
        expires = now + PLUGIN_KEEP_DAYS * 86400
        item_idents: list[str] = []
        unique: dict[str, tuple[bytes, str]] = {}
        for data, mime in items:
            ident = hashlib.sha256(data).hexdigest()[:ID_CHARS]
            item_idents.append(ident)
            unique.setdefault(ident, (data, mime))

        resolved: dict[str, tuple[int, int]] = {}
        need_ids: list[str] = []
        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            if not self.loaded:
                self.load()
            for ident in unique:
                if ident in self.bad:
                    continue
                if self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                    w, h, _ = self.ids[ident]
                    resolved[ident] = (w, h)
                else:
                    need_ids.append(ident)
        finally:
            self.lock.release()

        have_hits: set[str] = set()
        if need_ids:
            # The page keeps the ones it has until ``expires`` from now on (it did not before: the ledger said a week more, the page
            # dropped the picture on its first expiry and the chat showed it broken).
            have_body = {"ids": need_ids, "expires_at": int(expires), **({"v": "thumb"} if thumb_only else {})}
            answer = _request_429(client, "POST", "/sync/images/have", have_body, self.stop)
            have_hits = {str(each) for each in answer.get("have") or []} & set(need_ids)

        to_upload = [ident for ident in need_ids if ident not in have_hits]
        uploaded: dict[str, tuple[int, int]] = {}
        bad_updates: dict[str, str] = {}

        if to_upload:
            most = getattr(client, "image_bytes", None)
            max_part = most() if callable(most) else MAX_PART
            if thumb_only:
                def _encode_one(ident: str) -> tuple[str, tuple | None, str | None]:
                    raw_bytes, raw_mime = unique[ident]
                    try:
                        return ident, encode_bytes(raw_bytes, raw_mime, max_part, thumb_only=True), None
                    except BadImage as exc:
                        return ident, None, str(exc)

                pool_workers = max(1, min(int(workers), len(to_upload)))
                if pool_workers == 1:
                    enc_results = [_encode_one(ident) for ident in to_upload]
                else:
                    with ThreadPoolExecutor(max_workers=pool_workers, thread_name_prefix="web-img") as pool:
                        enc_results = list(pool.map(_encode_one, to_upload))
                encoded_ok: list[tuple[str, tuple]] = []
                for ident, encoded, bad_reason in enc_results:
                    if encoded is not None:
                        encoded_ok.append((ident, encoded))
                    elif bad_reason is not None:
                        bad_updates[ident] = bad_reason
                up_batch, batch_bad = self._upload_thumbs_batch(client, encoded_ok, expires, workers=workers)
                uploaded.update(up_batch)
                bad_updates.update(batch_bad)
            else:
                share = _callers_share(client)

                def _upload_one(ident: str) -> tuple[str, tuple[int, int] | None, str | None]:
                    raw_bytes, raw_mime = unique[ident]
                    ctx = share()
                    with ctx:
                        try:
                            encoded = encode_bytes(raw_bytes, raw_mime, max_part, thumb_only=False)
                            dims = _upload_parts(client, ident, expires, encoded, None, thumb_only=False, stop=self.stop)
                            return ident, dims, None
                        except BadImage as exc:
                            return ident, None, str(exc)
                        except Exception as exc:  # noqa: BLE001 - isolate single-item failure from the rest of the batch
                            if self.log:
                                self.log(f"web image batch item {ident[:8]} failed: {type(exc).__name__}: {exc}")
                            return ident, None, None

                pool_workers = max(1, min(int(workers), len(to_upload)))
                if pool_workers == 1:
                    results = [_upload_one(ident) for ident in to_upload]
                else:
                    with ThreadPoolExecutor(max_workers=pool_workers, thread_name_prefix="web-img") as pool:
                        results = list(pool.map(_upload_one, to_upload))
                for ident, dims, bad_reason in results:
                    if dims is not None:
                        uploaded[ident] = dims
                    elif bad_reason is not None:
                        bad_updates[ident] = bad_reason

        if have_hits or uploaded or bad_updates:
            if not self.lock.acquire(timeout=PUT_WAIT):
                raise TimeoutError("images busy")
            try:
                for ident in have_hits:
                    if not self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                        self._record_uploaded(ident, 0, 0, expires, thumb_only=thumb_only)
                    w, h, _ = self.ids[ident]
                    resolved[ident] = (w, h)
                for ident, (w, h) in uploaded.items():
                    self._record_uploaded(ident, w, h, expires, thumb_only=thumb_only)
                    resolved[ident] = (w, h)
                for ident, reason in bad_updates.items():
                    self.bad[ident] = reason
                    self.changed = True
            finally:
                self.lock.release()
            self._schedule_save(now, batch_end=True)

        out: list[dict | None] = []
        for ident, (_, mime) in zip(item_idents, items):
            dims = resolved.get(ident)
            out.append({"id": ident, "w": dims[0], "h": dims[1], "mime": mime} if dims is not None else None)
        return out

    def put_batch_files(
        self,
        client,
        items: list[tuple[str, int, int, Callable[[], tuple[bytes, str]]]],
        *,
        thumb_only: bool = True,
        now=None,
        workers: int = PUT_BATCH_WORKERS,
    ) -> list[dict | None]:
        """Batch-upload plugin avatar files by ``(path, size, mtime_ns, read_fn)``, reusing ``images.json`` ``files`` cache
        to skip disk reads and SHA-256 hashing on hot avatars."""
        if not items:
            return []
        now = time.time() if now is None else now
        expires = now + PLUGIN_KEEP_DAYS * 86400
        item_idents: list[str | None] = [None] * len(items)
        item_mimes: list[str] = [""] * len(items)
        resolved: dict[str, tuple[int, int]] = {}
        need_read_idx: list[int] = []
        known_need_have: dict[str, Callable[[], tuple[bytes, str]]] = {}

        if not self.lock.acquire(timeout=PUT_WAIT):
            raise TimeoutError("images busy")
        try:
            if not self.loaded:
                self.load()
            for idx, (path_str, size, mtime_ns, read_fn) in enumerate(items):
                row = self.files.get(path_str)
                if row and row[0] == size and row[1] == mtime_ns:
                    ident = str(row[2])
                    item_idents[idx] = ident
                    if ident in self.bad:
                        continue
                    if self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                        w, h, _ = self.ids[ident]
                        resolved[ident] = (w, h)
                    else:
                        known_need_have.setdefault(ident, read_fn)
                else:
                    need_read_idx.append(idx)
        finally:
            self.lock.release()

        loaded_bytes: dict[str, tuple[bytes, str]] = {}
        file_updates: dict[str, list] = {}
        newly_hashed: list[str] = []
        for idx in need_read_idx:
            path_str, size, mtime_ns, read_fn = items[idx]
            try:
                data, mime = read_fn()
            except (OSError, ValueError) as exc:  # isolate bad/disappeared file from batch
                if self.log:
                    self.log(f"web image file read failed: {type(exc).__name__}: {exc}")
                continue
            ident = hashlib.sha256(data).hexdigest()[:ID_CHARS]
            item_idents[idx] = ident
            item_mimes[idx] = mime
            file_updates[path_str] = [size, mtime_ns, ident]
            loaded_bytes.setdefault(ident, (data, mime))
            newly_hashed.append(ident)

        need_ids_set: set[str] = set(known_need_have)
        if newly_hashed:
            if not self.lock.acquire(timeout=PUT_WAIT):
                raise TimeoutError("images busy")
            try:
                for ident in newly_hashed:
                    if ident in self.bad or ident in resolved:
                        continue
                    if self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                        w, h, _ = self.ids[ident]
                        resolved[ident] = (w, h)
                    else:
                        need_ids_set.add(ident)
            finally:
                self.lock.release()

        need_ids = list(dict.fromkeys(need_ids_set))
        have_hits: set[str] = set()
        if need_ids:
            # The page keeps the ones it has until ``expires`` from now on (it did not before: the ledger said a week more, the page
            # dropped the picture on its first expiry and the chat showed it broken).
            have_body = {"ids": need_ids, "expires_at": int(expires), **({"v": "thumb"} if thumb_only else {})}
            answer = _request_429(client, "POST", "/sync/images/have", have_body, self.stop)
            have_hits = {str(each) for each in answer.get("have") or []} & set(need_ids)

        to_upload = [ident for ident in need_ids if ident not in have_hits]
        uploaded: dict[str, tuple[int, int]] = {}
        bad_updates: dict[str, str] = {}

        if to_upload:
            ready_to_upload: list[str] = []
            for ident in to_upload:
                if ident in loaded_bytes:
                    ready_to_upload.append(ident)
                    continue
                read_fn = known_need_have.get(ident)
                if read_fn is None:
                    continue
                try:
                    data, mime = read_fn()
                except (OSError, ValueError) as exc:  # isolate unreadable file
                    if self.log:
                        self.log(f"web image file reload failed: {type(exc).__name__}: {exc}")
                    continue
                loaded_bytes[ident] = (data, mime)
                ready_to_upload.append(ident)

            if ready_to_upload:
                most = getattr(client, "image_bytes", None)
                max_part = most() if callable(most) else MAX_PART

                def _encode_one(ident: str) -> tuple[str, tuple | None, str | None]:
                    raw_bytes, raw_mime = loaded_bytes[ident]
                    try:
                        return ident, encode_bytes(raw_bytes, raw_mime, max_part, thumb_only=thumb_only), None
                    except BadImage as exc:
                        return ident, None, str(exc)

                pool_workers = max(1, min(int(workers), len(ready_to_upload)))
                if pool_workers == 1:
                    enc_results = [_encode_one(ident) for ident in ready_to_upload]
                else:
                    with ThreadPoolExecutor(max_workers=pool_workers, thread_name_prefix="web-img") as pool:
                        enc_results = list(pool.map(_encode_one, ready_to_upload))
                encoded_ok: list[tuple[str, tuple]] = []
                for ident, encoded, bad_reason in enc_results:
                    if encoded is not None:
                        encoded_ok.append((ident, encoded))
                    elif bad_reason is not None:
                        bad_updates[ident] = bad_reason
                if thumb_only:
                    up_batch, batch_bad = self._upload_thumbs_batch(client, encoded_ok, expires, workers=workers)
                    uploaded.update(up_batch)
                    bad_updates.update(batch_bad)
                else:
                    for ident, encoded in encoded_ok:
                        try:
                            uploaded[ident] = _upload_parts(client, ident, expires, encoded, None, thumb_only=False, stop=self.stop)
                        except BadImage as exc:
                            bad_updates[ident] = str(exc)

        if file_updates or have_hits or uploaded or bad_updates:
            if not self.lock.acquire(timeout=PUT_WAIT):
                raise TimeoutError("images busy")
            try:
                if file_updates:
                    self.files.update(file_updates)
                    self.changed = True
                for ident in have_hits:
                    if not self._has_fresh(ident, expires, now, thumb_only=thumb_only):
                        self._record_uploaded(ident, 0, 0, expires, thumb_only=thumb_only)
                    w, h, _ = self.ids[ident]
                    resolved[ident] = (w, h)
                for ident, (w, h) in uploaded.items():
                    self._record_uploaded(ident, w, h, expires, thumb_only=thumb_only)
                    resolved[ident] = (w, h)
                for ident, reason in bad_updates.items():
                    self.bad[ident] = reason
                    self.changed = True
            finally:
                self.lock.release()
            self._schedule_save(now, batch_end=True)

        out: list[dict | None] = []
        for idx, ident in enumerate(item_idents):
            dims = resolved.get(ident) if ident else None
            out.append({"id": ident, "w": dims[0], "h": dims[1], "mime": item_mimes[idx] or "image/webp"} if dims is not None else None)
        return out

    def upload(self, client, now=None, moved=None, only=None) -> set:
        """Send up to UPLOADS_PER_STEP pending images (UPLOAD_SECONDS at most); the topics whose turns now have more of their
        images. ``only`` (the touch's): just the images of those topics, up to PER_TURN of them in TOUCH_UPLOAD_SECONDS. Serialized
        by ``_upload_lock`` instead of holding ``self.lock`` so interactive plugin image uploads never wait on 20s background transfers."""
        if not self.pending or not self.upload_lock.acquire(blocking=False):
            return set()
        try:
            return self.upload_some(client, time.time() if now is None else now, moved, only)
        finally:
            self.upload_lock.release()

    def upload_some(self, client, now, moved, only) -> set:
        began = time.monotonic()
        with self.lock:
            if only is None:
                batch, seconds = list(self.pending.items())[:UPLOADS_PER_STEP], UPLOAD_SECONDS
            else:
                batch = [(raw, wants) for raw, wants in list(self.pending.items()) if wants[0] in only][:PER_TURN]
                seconds = TOUCH_UPLOAD_SECONDS
            if not batch:
                return set()
            idents = {}
            for raw, _ in batch:
                row = self.files.get(raw)
                if row:
                    idents[raw] = row[2]
            asked = sorted({ident for ident in idents.values() if ident not in self.ids})
        have = set()
        if asked:
            answer = client.request("POST", "/sync/images/have", {"ids": asked})
            have = {str(each) for each in answer.get("have") or []}
        topics = set()
        for raw, (topic, expires) in batch:
            if time.monotonic() - began > seconds:
                break
            ident = idents.get(raw)
            need_send = False
            again = False
            with self.lock:
                if ident is not None and ident not in self.ids and ident in have:
                    self.ids[ident] = [0, 0, int(expires)]  # On the page already (sent before this ledger): its size is the page's.
                    self.changed = True
                if ident is not None and not self.lasts(ident, expires, now):
                    again = ident in self.ids and bool(self.ids[ident][2]) and self.ids[ident][2] > now
                    need_send = True
            if need_send and ident is not None:
                most = getattr(client, "image_bytes", None)
                try:
                    encoded = encode(raw, most() if callable(most) else MAX_PART)
                    width, height = _upload_parts(client, ident, expires, encoded, moved, thumb_only=False)
                except OSError as exc:
                    with self.lock:
                        if again:
                            self.unextended.add(ident)
                        else:
                            err_name = type(exc).__name__
                            self.bad[ident] = err_name if len(err_name) <= 80 else f"{err_name[:79]}…"
                            self.changed = True
                    ident = None
                except BadImage as exc:
                    with self.lock:
                        if again:  # Still on the page until its old expiry: its refs stay, it is not asked again.
                            self.unextended.add(ident)
                        else:
                            err_msg = str(exc)
                            self.bad[ident] = err_msg if len(err_msg) <= 80 else f"{err_msg[:79]}…"
                            self.changed = True
                    ident = None
                else:
                    with self.lock:
                        self._record_uploaded(ident, width, height, expires, thumb_only=False)
            with self.lock:
                self.pending.pop(raw, None)  # Only now: a request that failed leaves it to the next step.
            if ident is not None:
                topics.add(topic)
        self.save(now)
        return topics
