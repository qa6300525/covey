"""Images a running task shows its owner at once (the checkpoint's ``show_images``, core/checkpoint.py
IMAGES_RULE): a login QR code, a screenshot he has to act on.

The task card's 产物 go up when the turn ends; a QR code expires in minutes. A turn that sends its
QR codes itself with lark-cli replies to the root its history shows for the owner's last message, which may be a
top-level relay card: they land in that card's thread, not the topic's, and the owner never sees them. So the
Bridge sends them, where its own messages for the turn go (the task's context, ``ctx.reply_to_message_id``: the
topic's thread), each a line of what it is and the image itself (an image message: a phone reads a QR code in it).
One marked ``urgent``, and one whose thread send failed, also goes to the chat's top level, its line naming the
topic and linking its thread (the owner, 23:35: 需要主人马上处理的图片……同时发到私聊聊天区); the butler's
own go to the top level only (no thread under the owner's message, D1).

Each image is sent once a turn: its digest (path, size, modification time) is claimed in memory as a reading takes it,
so two readings never send it twice, and goes into the job record's ``shown_images`` once it reached the thread or the
top level, so the same file written again is a new image and a restart sends none twice. One that reached neither is
let go: the next reading sends it again, TRIES sends in all, each failure a log line. Top-level mirrors are likewise
claimed in memory (``top_claims``) and persisted to ``shown_images_top`` / ``shown_images_top_paths`` only once the
top-level image actually went through, so failed sends never exhaust the TOP_URGENT_PATHS quota. The monitor tells
each reading of the checkpoint, changed or not: a QR code refreshed into the same file leaves the checkpoint as it was
(T1124, 2026-12-01: 8 refreshed codes, only the first sent). Sends run on a CARD_UPDATES thread, which a task runner
waits for before it exits (core/background.py); never under a lock.

What each reading takes goes into the job record too (core/shown_images.py ``RECORD``: path and note), so the web
page's turn keeps the images after a later checkpoint drops its ``show_images``."""
from __future__ import annotations

import dataclasses
import hashlib
import threading
import time
from pathlib import Path
from typing import Any

from covey.app import device_files
from covey.app.artifact_policy import device_policy
from covey.core import background, shown_images
from covey.core.butler import is_butler_topic
from covey.core.jobs import find_job_record, job_key, upsert_job_record
from covey.core.topics import topic_label

FIELD = "show_images"
SHOWN = "shown_images"  # The job record's digests of the images that reached the owner.
SHOWN_TOP = "shown_images_top"  # Digests mirrored to the chat's top level during this turn.
SHOWN_TOP_PATHS = "shown_images_top_paths"  # File path keys mirrored to the top level during this turn.
IMAGE_SUFFIXES = shown_images.IMAGE_SUFFIXES
MOST = shown_images.MOST  # Images taken from one reading of the checkpoint.
MAX_BYTES = shown_images.MAX_BYTES  # Feishu's limit for an image message.
NOTE_CHARS = 200
# A reading of an unchanged checkpoint takes a file written again once it has stood this long, or the reading before
# saw it the same: one being written may be half there. A changed checkpoint was written after its images.
SETTLE = 1.0
DEVICE_EVERY = 10.0  # Seconds between two looks at a device's files while the checkpoint stays the same.
TOP_URGENT_PER_BATCH = 1  # Non-butler urgent images mirrored to top level from one checkpoint reading.
TOP_URGENT_PATHS = 2  # Distinct paths a non-butler turn may mirror as urgent (same-path QR refreshes stay allowed).
TRIES = 3  # Sends of one image a turn, a reading apart, before one that reached nobody is left (``settle``).


@dataclasses.dataclass(frozen=True)
class _SendItem:
    path: Any
    note: str
    urgent: bool
    mark: str
    throttled: bool = False
    more: int = 0


def wanted(checkpoint) -> list[tuple[Path, str, bool]]:
    """(path, note, urgent) of each image ``checkpoint``'s ``show_images`` lists: a path, or {"path", "note",
    "urgent"}; only one core/shown_images.py ``problem`` finds nothing wrong with (an absolute path to an image file
    there, at most MAX_BYTES), at most MOST of them. Never raises."""
    found = []
    entries = checkpoint.get(FIELD) if isinstance(checkpoint, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        if not shown_images.problem(entry["path"]):
            path = Path(entry["path"])
            note = " ".join(str(entry.get("note") or "").split())[:NOTE_CHARS]
            found.append((path, note, entry.get("urgent") is True))
        if len(found) >= MOST:
            break
    return found


def digest(path) -> str:
    """The image's identity: its path, size and modification time (a file written again is another image). An image of a
    device (``RemoteImage``, app/device_files.py) has its own, from what the device said."""
    if isinstance(path, device_files.RemoteImage):
        return path.digest()
    stat = path.stat()
    return hashlib.sha256(f"{path}\0{stat.st_size}\0{stat.st_mtime_ns}".encode()).hexdigest()[:16]


def modified(path) -> float:
    """When the image was last written: a device's as it said (``RemoteImage``), a file's here by its ``stat``."""
    return path.mtime if isinstance(path, device_files.RemoteImage) else path.stat().st_mtime


class TurnImages:
    """The ``images`` of a task's TaskMonitor (core/longtask.py): told each reading of the checkpoint, it sends the
    images not sent yet."""

    def __init__(self, ctx, job, *, messenger, voice, log, link=None, wall=time.time):
        self.ctx, self.job, self.messenger, self.voice, self.log = ctx, job, messenger, voice, log
        self.link = link  # (state_dir, topic_id) -> the applink of the topic's thread; None: app/topic_links.py.
        self.wall = wall
        self.key = job_key(job.message_id, job.job_id)
        self.sent = None  # Claimed digests: delivered, being sent or given up; read from the job record at first (``_sent``).
        self.delivered = set()  # Digests that reached the owner: the job record's ``shown_images``.
        self.failed = {}  # Digest -> sends of it that reached nobody this turn (``settle``).
        self.files = []  # (path, note) of the images the readings took: the job record's core/shown_images.py RECORD.
        self.sent_top = set()  # Digests that reached the top level this turn: the job record's SHOWN_TOP.
        self.top_paths = set()  # File path keys that reached the top level (SHOWN_TOP_PATHS; same-path QR refreshes allowed).
        # Digest -> path key ('' for none counted) of a top-level send under way: counted with the two above until ``settle_top``.
        self.top_claims = {}
        self.lock = threading.Lock()
        self._send_lock = threading.Lock()  # Serializes sends so note + image pairs never interleave.
        # The last reading: its checkpoint, the digests of the files it found, and when a device's were looked at.
        self.last, self.seen, self.looked = None, set(), float("-inf")

    def _sent(self) -> set:
        """The digests claimed this turn, the job record's ``shown_images`` (with its top-level mirror state and the files
        shown, ``RECORD``) read once (a restarted or adopted runner's too). The caller holds the lock."""
        if self.sent is None:
            record = find_job_record(self.ctx.state_dir, self.key) or {}
            kept = record.get(SHOWN)
            self.delivered = set(kept) if isinstance(kept, list) else set()
            self.sent = set(self.delivered)
            self.files = shown_images.remembered(record)
            kept_top = record.get(SHOWN_TOP)
            if isinstance(kept_top, list):
                self.sent_top.update(kept_top)
            kept_paths = record.get(SHOWN_TOP_PATHS)
            if isinstance(kept_paths, list):
                self.top_paths.update(kept_paths)
        return self.sent

    def _persist_record(self, fields: dict[str, Any]) -> None:
        """Persist updated image-tracking fields to the job record without holding ``self.lock``."""
        try:
            upsert_job_record(self.ctx.state_dir, self.key, **fields)
        except OSError as exc:
            self.log(f"shown image not recorded job=#{self.job.job_id}: {type(exc).__name__}")

    def __call__(self, checkpoint, final=False) -> None:
        """Start sending the images ``checkpoint`` lists that were not sent; each is claimed first, so two
        readings never send one twice. A reading of the checkpoint as the last one left it takes a file only once it
        has settled (SETTLE) and looks at a device's every DEVICE_EVERY seconds; ``final``, the reading as the turn
        ends, takes them all. Never raises."""
        try:
            now, fresh = self.wall(), final or checkpoint != self.last
            self.last = checkpoint
            device = bool(getattr(self.ctx, "device", ""))
            if device and not fresh and now - self.looked < DEVICE_EVERY:
                return
            if device:
                self.looked = now
            # On a device ``show_images`` names files of the device: looked at there, in one ``stat`` through the shim.
            found = self.remote_wanted(checkpoint) if device else wanted(checkpoint)
            chat, topic = str(self.job.chat_id or ""), str(self.job.topic_id or "")
            main = is_butler_topic(topic, chat)
            before, self.seen = self.seen, set()
            ready = []
            for path, note, urgent in found:
                mark = digest(path)
                self.seen.add(mark)
                if not fresh and mark not in before and now - modified(path) < SETTLE:
                    continue  # Maybe still being written: the next reading takes it if it is the same then.
                ready.append((path, note, urgent, mark))
            batch: list[_SendItem] = []
            with self.lock:
                sent = self._sent()
                # A device's images are not on the page (app/web_images.py shown): only this machine's are kept.
                files = None if device else shown_images.remember(self.files, [(path, note) for path, note, _, _ in ready])
                if files is not None:
                    self.files = [(entry["path"], entry["note"]) for entry in files]
                batch_top = 0
                throttled_count = 0
                top_index = -1
                for path, note, urgent, mark in ready:
                    if mark in sent:
                        continue
                    sent.add(mark)  # Claimed in memory: ``settle`` persists once delivered or releases on failure.
                    path_key = f"{path.alias}:{path.real}" if isinstance(path, device_files.RemoteImage) else str(path)
                    send_top = False
                    throttled = False
                    if main:
                        send_top = True
                    elif urgent:
                        paths = self.top_paths.union(filter(None, self.top_claims.values()))
                        if batch_top < TOP_URGENT_PER_BATCH and (path_key in paths or len(paths) < TOP_URGENT_PATHS):
                            send_top = True
                        else:
                            throttled = True
                            throttled_count += 1
                    if send_top:
                        self.top_claims[mark] = path_key  # Counted from now on; persisted once it gets there (``settle_top``).
                        batch_top += 1
                        if top_index < 0:
                            top_index = len(batch)
                    batch.append(_SendItem(path, note, send_top and not main, mark, throttled=throttled))
                if throttled_count and top_index >= 0:
                    batch[top_index] = dataclasses.replace(batch[top_index], more=throttled_count)
            if files is not None:
                self._persist_record({shown_images.RECORD: files})
            if batch:
                background.start(background.CARD_UPDATES, self._send_batch, batch)
        except Exception as exc:  # noqa: BLE001 - the turn goes on; its 产物 still list the file
            self.log(f"images not sent job=#{self.job.job_id}: {type(exc).__name__}")

    def remote_wanted(self, checkpoint):
        """``wanted`` for a device: (``RemoteImage``, note, urgent), the files looked at on the device (app/device_files.py)."""
        return device_files.wanted_images(self.ctx, checkpoint, device_policy(), field=FIELD, suffixes=IMAGE_SUFFIXES,
                                          most=MOST, max_bytes=MAX_BYTES, note_chars=NOTE_CHARS)

    def _send_batch(self, batch: list[_SendItem]) -> None:
        """Send one reading's images strictly in order under ``_send_lock`` so text notes and images stay paired."""
        with self._send_lock:
            fallback_used = 0
            for item in batch:
                delivered, did_fallback, suppressed = self._send_one(
                    item.path, item.note, item.urgent, item.mark,
                    more=item.more, throttled=item.throttled,
                    allow_fallback=fallback_used < TOP_URGENT_PER_BATCH,
                )
                if did_fallback:
                    fallback_used += 1
                if not suppressed:
                    self.settle(item, delivered)

    def settle(self, item: _SendItem, delivered: bool) -> None:
        """After ``item``'s send: one that reached the thread or the top level goes into the job record's ``shown_images``
        (a restarted runner sends it no more); one that reached neither is let go, so the next reading of the checkpoint
        sends it again, up to TRIES sends a turn. Each failure is a log line."""
        with self.lock:
            if delivered:
                self.delivered.add(item.mark)
                shown = sorted(self.delivered)
            else:
                tries = self.failed[item.mark] = self.failed.get(item.mark, 0) + 1
                if tries < TRIES:
                    self.sent.discard(item.mark)
        if delivered:
            self._persist_record({SHOWN: shown})
            return
        then = "the next reading sends it again" if tries < TRIES else "left: not sent again this turn"
        self.log(f"turn image not delivered job=#{self.job.job_id} {item.path.name} try {tries}/{TRIES}: {then}")

    def settle_top(self, mark, reached: bool) -> None:
        """After a send that held a top-level claim on ``mark``: one that reached the top level goes into the job record's
        SHOWN_TOP (and its path into SHOWN_TOP_PATHS), so a restarted runner keeps the limits; one that did not lets the
        claim go, so it does not count toward TOP_URGENT_PATHS."""
        with self.lock:
            self._sent()
            if mark not in self.top_claims:
                return
            path_key = self.top_claims.pop(mark)
            if not reached:
                return
            self.sent_top.add(mark)
            if path_key:
                self.top_paths.add(path_key)
            fields = {SHOWN_TOP: sorted(self.sent_top), SHOWN_TOP_PATHS: sorted(self.top_paths)}
        self._persist_record(fields)

    def _send_one(self, path, note, urgent, mark, *, more=0, throttled=False,
                  allow_fallback=True) -> tuple[bool, bool, bool]:
        """Internal send implementation returning ``(delivered, used_fallback, suppressed)``."""
        ctx, job, voice = self.ctx, self.job, self.voice
        chat, topic = str(job.chat_id or ""), str(job.topic_id or "")
        main = is_butler_topic(topic, chat)
        base = f"image-{job.message_id}-{mark}"
        used_fallback = False
        suppressed = False
        thread = top = ""
        try:
            if isinstance(path, device_files.RemoteImage):  # The hub's copy of the device's file is what is sent.
                path = Path(path.fetch(ctx.state_dir, self.key))
            from covey.app import lane_routing
            from covey.core import placement
            if placement.feishu_quiet(ctx.state_dir) and not placement.feishu_owner_turn(ctx.state_dir, job):
                self.log(f"feishu_quiet suppressed turn image job=#{job.job_id} {path.name}")
                suppressed = True
                self.settle_top(mark, False)
                return False, False, True
            suppress_dm = lane_routing.should_suppress_dm(ctx.state_dir, job, topic_id=topic)
            send_in_thread = bool(ctx.reply_to_message_id) if suppress_dm else (not main)
            if send_in_thread:
                self.messenger.send_message(ctx.profile, chat, note or "图片", f"{base}-note", voice=voice,
                                            reply_to_message_id=ctx.reply_to_message_id)
                thread = self.messenger.send_image(ctx.profile, chat, path, f"{base}-thread", voice=voice,
                                                   reply_to_message_id=ctx.reply_to_message_id)
            fallback = not main and not thread and allow_fallback
            will_send_top = not suppress_dm and (main or urgent or fallback)
            if will_send_top:
                used_fallback = fallback and not urgent
                with self.lock:  # A reading claimed it with its path; a fallback or direct send() claims it here.
                    self.top_claims.setdefault(mark, "")
                label = topic_label(Path(ctx.state_dir), topic) if not main else ""
                url = self.thread_link(topic) if label else ""
                extra = f"另有 {more} 张在话题里" if more > 0 and not main else ""
                line = " · ".join(part for part in (label, note or "图片", extra) if part)
                if url:
                    line += f"（[到话题里看 ›]({url})）"
                top_ctx = dataclasses.replace(ctx, reply_to_message_id="")
                self.messenger.send_message(top_ctx.profile, chat, line, f"{base}-top-note", voice=voice)
                top = self.messenger.send_image(top_ctx.profile, chat, path, f"{base}-top", voice=voice)
            if not send_in_thread and not will_send_top:
                suppressed = True
            suffix = " throttled=True" if throttled else ""
            self.log(f"turn image job=#{job.job_id} {path.name} thread={thread[-8:] or '-'} top={top[-8:] or '-'}"
                     f" urgent={urgent}{suffix}")
        except Exception as exc:  # noqa: BLE001 - logged; the checkpoint's file is still there
            self.log(f"turn image failed job=#{job.job_id} {path.name}: {type(exc).__name__}")
        self.settle_top(mark, bool(top))
        return bool(thread or top), used_fallback, suppressed

    def send(self, path, note, urgent, mark, *, more=0, throttled=False,
             allow_fallback=True) -> tuple[bool, bool]:
        """One image: in the turn's thread (a topic's), then at the top level when it is urgent, the thread send
        failed (bounded by ``allow_fallback``) or the turn is the butler's (honoring ``feishu_quiet`` and
        ``lane_routing.should_suppress_dm``). Returns ``(delivered, used_fallback)``. Never raises."""
        delivered, used_fallback, _ = self._send_one(
            path, note, urgent, mark, more=more, throttled=throttled, allow_fallback=allow_fallback,
        )
        return delivered, used_fallback

    def thread_link(self, topic) -> str:
        if self.link is not None:
            return self.link(self.ctx.state_dir, topic)
        from covey.app.topic_links import topic_thread_link

        return topic_thread_link(self.ctx.state_dir, topic, profile=self.ctx.profile)[0]
