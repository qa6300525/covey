"""Images a running task shows its owner at once (the checkpoint's ``show_images``, core/checkpoint.py
IMAGES_RULE): a login QR code, a screenshot he has to act on.

The task card's 产物 go up when the turn ends; a QR code expires in minutes. A turn that sends its
QR codes itself with lark-cli replies to the root its history shows for the owner's last message, which may be a
top-level relay card: they land in that card's thread, not the topic's, and the owner never sees them. So the
Bridge sends them, where its own messages for the turn go (the task's context, ``ctx.reply_to_message_id``: the
topic's thread), each a line of what it is and the image itself (an image message: a phone reads a QR code in it).
One marked ``urgent``, one promoted beside a waiting question that mirrors to the top level, and one whose thread send
failed also goes to the chat's top level in personal spaces only (the owner's private chat and personal groups,
app/access.py ``top_level_allowed``; never in a team, external or proxy group, where everything stays in the topic's
thread), its line naming the topic and linking its thread (the owner, 23:35: 需要主人马上处理的图片……同时发到私聊聊天区);
the butler's own go to the top level only (no thread under the owner's message, D1).

Each image is sent once a turn: its digest (path, size, modification time) is kept in the job record's
``shown_images``, so the same file written again is a new image, and a restart sends none twice. The monitor tells
each reading of the checkpoint, changed or not: a QR code refreshed into the same file leaves the checkpoint as it was
(T1124, 2026-12-01: 8 refreshed codes, only the first sent). Sends run on a CARD_UPDATES thread, which a task runner
waits for before it exits (core/background.py); never under a lock."""
from __future__ import annotations

import dataclasses
import hashlib
import threading
import time
from pathlib import Path
from typing import Any

from covey.app.access import top_level_allowed
from covey.app.butler.relay_targets import area_target
from covey.app.nodes import device_files
from covey.app.artifact_policy import device_policy
from covey.core import background, placement
from covey.core.jobs import find_job_record, job_key, upsert_job_record
from covey.core.butler import is_butler_topic
from covey.core.topics import topic_label
from covey.feishu.message_parts import is_card_fallback_image_file
from covey.feishu.outgoing_images import IMAGE_SUFFIXES

FIELD = "show_images"
SHOWN = "shown_images"  # The job record's digests of the images sent.
SHOWN_TOP = "shown_images_top"  # Digests mirrored to the chat's top level during this turn.
SHOWN_TOP_PATHS = "shown_images_top_paths"  # File path keys mirrored to the top level during this turn.
MOST = 5  # Images taken from one reading of the checkpoint.
MAX_BYTES = 10 * 1024 * 1024  # Feishu's limit for an image message.
NOTE_CHARS = 200
# A reading of an unchanged checkpoint takes a file written again once it has stood this long, or the reading before
# saw it the same: one being written may be half there. A changed checkpoint was written after its images.
SETTLE = 1.0
DEVICE_EVERY = 10.0  # Seconds between two looks at a device's files while the checkpoint stays the same.
TOP_URGENT_PER_BATCH = 1  # Non-butler urgent images mirrored to top level from one checkpoint reading.
TOP_URGENT_PATHS = 2  # Distinct paths a non-butler turn may mirror as urgent (same-path QR refreshes stay allowed).


@dataclasses.dataclass(frozen=True)
class _SendItem:
    path: Any
    note: str
    urgent: bool
    mark: str
    top_only: bool = False
    throttled: bool = False
    more: int = 0


def wanted(checkpoint) -> list[tuple[Path, str, bool]]:
    """(path, note, urgent) of each image ``checkpoint``'s ``show_images`` lists: a path, or {"path", "note",
    "urgent"}; only an absolute path to an image file there, at most MAX_BYTES, at most MOST of them, excluding
    Feishu's legacy card-fallback rocket placeholder image. Never raises."""
    found = []
    entries = checkpoint.get(FIELD) if isinstance(checkpoint, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if isinstance(entry, str):
            entry = {"path": entry}
        if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
            continue
        path = Path(entry["path"])
        try:
            ok = (path.is_absolute() and path.suffix.lower() in IMAGE_SUFFIXES and path.is_file()
                  and 0 < path.stat().st_size <= MAX_BYTES and not is_card_fallback_image_file(path))
        except OSError:
            ok = False
        if ok:
            note = " ".join(str(entry.get("note") or "").split())[:NOTE_CHARS]
            found.append((path, note, entry.get("urgent") is True))
        if len(found) >= MOST:
            break
    return found


def digest(path) -> str:
    """The image's identity: its path, size and modification time (a file written again is another image). An image of a
    device (``RemoteImage``, app/nodes/device_files.py) has its own, from what the device said."""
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

    def __init__(self, ctx, job, *, messenger, voice, log, link=None, wall=time.time, access=None):
        self.ctx, self.job, self.messenger, self.voice, self.log = ctx, job, messenger, voice, log
        self.link = link  # (state_dir, topic_id) -> the applink of the topic's thread; None: app/topic_links.py.
        self.wall = wall
        self.access = access
        self.key = job_key(job.message_id, job.job_id)
        self.sent = None  # Read from the job record at the first checkpoint (``_sent``).
        self.sent_top = set()  # Digests already sent to the top level during this turn (persisted alongside ``shown_images``).
        self.top_paths = set()  # File path keys already mirrored to the top level (allows same-path QR refreshes).
        self.lock = threading.Lock()
        self._send_lock = threading.Lock()  # Serializes sends so note + image pairs never interleave.
        # The last reading: its checkpoint, the digests of the files it found, and when a device's were looked at.
        self.last, self.seen, self.looked = None, set(), float("-inf")

    def _sent(self) -> set:
        """The digests sent this turn, the job record's ``shown_images`` (and top-level mirror state) read once
        (a restarted or adopted runner's too). The caller holds the lock."""
        if self.sent is None:
            record = find_job_record(self.ctx.state_dir, self.key) or {}
            kept = record.get(SHOWN)
            self.sent = set(kept) if isinstance(kept, list) else set()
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
            top_ok = top_level_allowed(self.ctx.state_dir, chat, self.ctx, self.access)
            # When a turn ends waiting for user input and its question actually mirrors to the top level of a personal
            # space, promote at most one confirmation image there as well so the owner sees it beside the question card.
            promote = False
            if final and top_ok and not main and isinstance(checkpoint, dict) and checkpoint.get("requires_user") is True:
                place = placement.plan(self.ctx.state_dir, {"topic_id": topic, "chat_id": chat})
                promote = (place.row.question_copy == placement.TOP
                           and (not place.traits.relays or place.role == placement.MEMBER_ROLE
                                or bool(area_target(self.ctx.state_dir, topic, chat))))
            before, self.seen = self.seen, set()
            ready = []
            for path, note, urgent in found:
                mark = digest(path)
                self.seen.add(mark)
                if not fresh and mark not in before and now - modified(path) < SETTLE:
                    continue  # Maybe still being written: the next reading takes it if it is the same then.
                ready.append((path, note, urgent, mark))
            batch: list[_SendItem] = []
            shown = None
            top_changed = False
            with self.lock:
                sent = self._sent()
                has_new_urgent = any(urgent and mark not in sent for _, _, urgent, mark in ready)
                batch_top = 0
                throttled_count = 0
                top_index = -1
                for path, note, urgent, mark in ready:
                    path_key = f"{path.alias}:{path.real}" if isinstance(path, device_files.RemoteImage) else str(path)
                    if mark in sent:
                        if not (promote and not self.sent_top and batch_top == 0 and not has_new_urgent
                                and not urgent and not main):
                            continue
                        self.sent_top.add(mark)
                        self.top_paths.add(path_key)
                        top_changed = True
                        batch_top += 1
                        top_index = len(batch)
                        batch.append(_SendItem(path, note, False, mark, top_only=True))
                        continue
                    sent.add(mark)
                    shown = sorted(sent)
                    send_top = False
                    throttled = False
                    if main:
                        send_top = True
                    elif top_ok:
                        if urgent:
                            same_path = path_key in self.top_paths
                            if batch_top < TOP_URGENT_PER_BATCH and (same_path or len(self.top_paths) < TOP_URGENT_PATHS):
                                send_top = True
                            else:
                                throttled = True
                                throttled_count += 1
                        elif promote and not self.sent_top and batch_top == 0 and not has_new_urgent:
                            send_top = True
                    if send_top:
                        self.sent_top.add(mark)
                        self.top_paths.add(path_key)
                        top_changed = True
                        batch_top += 1
                        if top_index < 0:
                            top_index = len(batch)
                    batch.append(_SendItem(path, note, send_top and not main, mark, throttled=throttled))
                if throttled_count and top_index >= 0:
                    batch[top_index] = dataclasses.replace(batch[top_index], more=throttled_count)
                persist_top = (sorted(self.sent_top), sorted(self.top_paths)) if top_changed else None
            if shown is not None or persist_top is not None:
                fields: dict[str, Any] = {}
                if shown is not None:
                    fields[SHOWN] = shown
                if persist_top is not None:
                    fields[SHOWN_TOP] = persist_top[0]
                    fields[SHOWN_TOP_PATHS] = persist_top[1]
                self._persist_record(fields)
            if batch:
                background.start(background.CARD_UPDATES, self._send_batch, batch)
        except Exception as exc:  # noqa: BLE001 - the turn goes on; its 产物 still list the file
            self.log(f"images not sent job=#{self.job.job_id}: {type(exc).__name__}")

    def remote_wanted(self, checkpoint):
        """``wanted`` for a device: (``RemoteImage``, note, urgent), the files looked at on the device (app/nodes/device_files.py)."""
        return device_files.wanted_images(self.ctx, checkpoint, device_policy(), field=FIELD, suffixes=IMAGE_SUFFIXES,
                                          most=MOST, max_bytes=MAX_BYTES, note_chars=NOTE_CHARS)

    def _send_batch(self, batch: list[_SendItem]) -> None:
        """Send one reading's images strictly in order under ``_send_lock`` so text notes and images stay paired."""
        with self._send_lock:
            fallback_used = 0
            for item in batch:
                did_fallback = self.send(item.path, item.note, item.urgent, item.mark, item.top_only,
                                         more=item.more, throttled=item.throttled,
                                         allow_fallback=fallback_used < TOP_URGENT_PER_BATCH)
                if did_fallback:
                    fallback_used += 1

    def send(self, path, note, urgent, mark, top_only=False, *, more=0, throttled=False,
             allow_fallback=True) -> bool:
        """One image: in the turn's thread (a topic's), then at the top level when it is urgent, promoted for a
        waiting question (``top_only`` when its thread copy went earlier), the thread send failed (bounded by
        ``allow_fallback``) or the turn is the butler's. Returns whether a thread-failure top fallback was used.
        Each step's outcome is one log line. Never raises."""
        ctx, job, voice = self.ctx, self.job, self.voice
        chat, topic = str(job.chat_id or ""), str(job.topic_id or "")
        main = is_butler_topic(topic, chat)
        base = f"image-{job.message_id}-{mark}"
        used_fallback = False
        try:
            if isinstance(path, device_files.RemoteImage):  # The hub's copy of the device's file is what is sent.
                path = Path(path.fetch(ctx.state_dir, self.key))
            from covey.app import lane_routing
            if placement.feishu_quiet(ctx.state_dir) and not placement.feishu_owner_turn(ctx.state_dir, job):
                self.log(f"feishu_quiet suppressed turn image job=#{job.job_id} {path.name}")
                return False
            suppress_dm = lane_routing.should_suppress_dm(ctx.state_dir, job, topic_id=topic)
            thread = ""
            send_in_thread = bool(ctx.reply_to_message_id) if suppress_dm else (not main and not top_only)
            if send_in_thread and not top_only:
                self.messenger.send_message(ctx.profile, chat, note or "图片", f"{base}-note", voice=voice,
                                            reply_to_message_id=ctx.reply_to_message_id)
                thread = self.messenger.send_image(ctx.profile, chat, path, f"{base}-thread", voice=voice,
                                                   reply_to_message_id=ctx.reply_to_message_id)
            top = ""
            fallback = not main and not top_only and not thread and allow_fallback
            if not suppress_dm and (main or (top_level_allowed(ctx.state_dir, chat, ctx, self.access) and (urgent or top_only or fallback))):
                used_fallback = fallback and not (urgent or top_only)
                persist_top = None
                with self.lock:
                    self._sent()
                    if mark not in self.sent_top:
                        self.sent_top.add(mark)
                        persist_top = sorted(self.sent_top)
                if persist_top is not None:
                    self._persist_record({SHOWN_TOP: persist_top})
                label = topic_label(Path(ctx.state_dir), topic) if not main else ""
                url = self.thread_link(topic) if label else ""
                extra = f"另有 {more} 张在话题里" if more > 0 and not main else ""
                line = " · ".join(part for part in (label, note or "图片", extra) if part)
                if url:
                    line += f"（[到话题里看 ›]({url})）"
                top_ctx = dataclasses.replace(ctx, reply_to_message_id="")
                self.messenger.send_message(top_ctx.profile, chat, line, f"{base}-top-note", voice=voice)
                top = self.messenger.send_image(top_ctx.profile, chat, path, f"{base}-top", voice=voice)
            suffix = " throttled=True" if throttled else ""
            self.log(f"turn image job=#{job.job_id} {path.name} thread={thread[-8:] or '-'} top={top[-8:] or '-'}"
                     f" urgent={urgent}{suffix}")
        except Exception as exc:  # noqa: BLE001 - logged; the checkpoint's file is still there
            self.log(f"turn image failed job=#{job.job_id} {path.name}: {type(exc).__name__}")
        return used_fallback

    def thread_link(self, topic) -> str:
        if self.link is not None:
            return self.link(self.ctx.state_dir, topic)
        from covey.app.topic_links import topic_thread_link

        return topic_thread_link(self.ctx.state_dir, topic, profile=self.ctx.profile)[0]
