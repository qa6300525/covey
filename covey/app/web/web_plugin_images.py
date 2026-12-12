"""Chat plugins' pictures on the web page by what they are (docs/web.md 数据约定 v91): the ids the page already has ride on the
receipts of a chat's messages, and the pictures it does not have yet are fetched in the background before the page asks.

- ``PluginImages``: what a plugin's picture is on the page (app/web/web_images.py ``WebImages.recall``, ``remember``, ``forget``),
  by its kind: a chat picture's resource key at the thumbnail or full size, an avatar's key, an emoji's key. Never by message: the
  same picture forwarded into another chat is the same picture.
- ``found`` and ``attach``: the pictures a page of messages (``im_messages``, ``im_threads``, ``im_thread_messages``) shows, and the
  ids the page has put on them in place (``image_id`` on a picture or an emoji, ``cover_image_id`` beside a video's ``cover_key``
  (v93), ``avatar_image_id`` beside an ``avatar_key``), so the
  page draws them without one ``im_media`` or ``im_avatars`` round trip each (450-650 ms through the page's relay, 2026-12-11).
- ``Prewarm``: the pictures of such a page the page does not have yet, fetched one at a time behind the owner's own picture fetches
  and reads of chats (``Flights``: the page's fetch of a picture being prewarmed waits for it instead of fetching it a second
  time)."""
from __future__ import annotations

import collections
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

PICTURE_KINDS = ("image", "sticker")  # Attachments the page shows as pictures (im_media kind).
# How deep the walk goes: a thread's root message is 6 levels down a page (the list of pages, the threads, a thread, its root
# message, its card, the card's blocks), each of the card's IM_CARD_MAX_DEPTH (6, app/web/web_plugins.py) levels of nesting
# takes 4 more at most (a column set's columns, a column, its blocks, a block) and a rich block's picture 2: a picture the card
# keeps is never too deep to get its id.
WALK_DEPTH = 32
PREWARM_PER_PAGE = 12  # Pictures of one page of messages fetched ahead, the newest first.
PREWARM_QUEUE_MAX = 48  # Waiting pictures at most: the oldest wanted (a chat the owner has left) go first.
PREWARM_YIELD_SECONDS = 8.0  # How long the prewarm waits for the owner's own picture fetches to end before it fetches one anyway.
PREWARM_YIELD_STEP = 0.05
# After a page of messages was read for the owner, the prewarm waits this long before its next picture: the page asks for what
# it shows next (the pictures it has no id for, the chat's avatars, a full picture the lightbox is about to open) within one
# relay's round trip, and those go first. Chats read one after another keep it waiting (up to PREWARM_YIELD_SECONDS).
PREWARM_QUIET_SECONDS = 0.6
FLIGHT_WAIT_SECONDS = 25.0  # A page's fetch of a picture being prewarmed waits this long for it (below im.media's 30 s timeout).


@dataclass(frozen=True)
class PluginImages:
    """What a plugin's pictures are on the page (app/web/web_sync.py fills these in from web_images.WebImages):
    ``known(plugin_id, kind, keys)`` -> {key: {"id", "w", "h"}}, ``note(plugin_id, kind, {key: shown})``, ``forget(image_id)``."""

    known: Callable[[str, str, Iterable[str]], dict[str, dict]]
    note: Callable[[str, str, dict[str, dict]], None]
    forget: Callable[[str], bool]


NONE = PluginImages(known=lambda _pid, _kind, _keys: {}, note=lambda _pid, _kind, _shown: None, forget=lambda _ident: False)


@dataclass
class Found:
    """The pictures a page of messages shows: chat pictures (resource key -> (msg_id, kind), in the order they come), avatar keys
    and emoji keys (each once, in order)."""

    pictures: dict[str, tuple[str, str]] = field(default_factory=dict)
    avatars: dict[str, None] = field(default_factory=dict)
    emojis: dict[str, None] = field(default_factory=dict)


def _picture_key(node: dict) -> str:
    key = node.get("resource_key")
    if not isinstance(key, str) or not key:
        return ""
    return key if node.get("type") == "image" or node.get("kind") in PICTURE_KINDS else ""


def _cover_key(node: dict, under: str) -> str:
    """A video attachment's cover picture: fetched and known as an ``image`` of its message, by its own key."""
    key = node.get("cover_key")
    return key if under == "attachments" and isinstance(key, str) and key else ""


def _emoji_key(node: dict, under: str) -> str:
    """A reaction's key, or a rich text span's emotion key: the same keys (im.emojis)."""
    key = node.get("key")
    if not isinstance(key, str) or not key:
        return ""
    return key if under == "reactions" or node.get("type") == "emotion" else ""


def _walk(node: Any, visit: Callable[[dict, str, str], None], msg_id: str = "", under: str = "", depth: int = 0) -> None:
    """``visit(dict, msg_id, under)`` on every dict of sanitized messages: the id of the message it is in, and the key of the
    dict it hangs from (``reactions`` for a reaction)."""
    if depth > WALK_DEPTH:
        return
    if isinstance(node, list):
        for item in node:
            _walk(item, visit, msg_id, under, depth + 1)
        return
    if not isinstance(node, dict):
        return
    own = node.get("msg_id")
    msg_id = own if isinstance(own, str) and own else msg_id
    visit(node, msg_id, under)
    for key, value in node.items():
        if isinstance(value, (dict, list)):
            _walk(value, visit, msg_id, key, depth + 1)


def found(messages: Any) -> Found:
    """The pictures, avatars and emoji ``messages`` (a sanitized receipt's ``messages``, ``threads`` or ``root_message``) show."""
    out = Found()

    def visit(node: dict, msg_id: str, under: str) -> None:
        picture = _picture_key(node)
        if picture and msg_id:
            out.pictures.setdefault(picture, (msg_id, node.get("kind") if node.get("kind") in PICTURE_KINDS else "image"))
        cover = _cover_key(node, under)
        if cover and msg_id:
            out.pictures.setdefault(cover, (msg_id, "image"))
        avatar = node.get("avatar_key")
        if isinstance(avatar, str) and avatar:
            out.avatars[avatar] = None
        emoji = _emoji_key(node, under)
        if emoji:
            out.emojis[emoji] = None

    _walk(messages, visit)
    return out


def attach(messages: Any, pictures: dict[str, dict], avatars: dict[str, dict], emojis: dict[str, dict]) -> int:
    """Put the ids the page has on ``messages`` in place: ``image_id`` on a picture (``pictures``: resource key -> recall's answer)
    and on an emoji, ``cover_image_id`` beside a video's ``cover_key``, ``avatar_image_id`` beside an ``avatar_key``. A card's
    picture (an ``image`` among a card's ``blocks``) whose size the page knows gets ``natural_width`` / ``natural_height`` too
    (docs/web.md 数据约定 v96), unless the plugin said them: the page keeps its shape while it loads, and the size the card says
    to draw it at (``width`` / ``height``) stays as it is. Returns how many ids were put."""
    count = 0

    def visit(node: dict, _msg_id: str, under: str) -> None:
        nonlocal count
        picture = _picture_key(node)
        if picture and picture in pictures:
            known = pictures[picture]
            node["image_id"] = known["id"]
            count += 1
            width, height = known.get("w") or 0, known.get("h") or 0
            if (under == "blocks" and node.get("type") == "image" and width > 0 and height > 0
                    and "natural_width" not in node and "natural_height" not in node):
                node["natural_width"], node["natural_height"] = width, height
        cover = _cover_key(node, under)
        if cover and cover in pictures:
            node["cover_image_id"] = pictures[cover]["id"]
            count += 1
        avatar = node.get("avatar_key")
        if isinstance(avatar, str) and avatar in avatars:
            node["avatar_image_id"] = avatars[avatar]["id"]
            count += 1
        emoji = _emoji_key(node, under)
        if emoji and emoji in emojis:
            node["image_id"] = emojis[emoji]["id"]
            count += 1

    if pictures or avatars or emojis:
        _walk(messages, visit)
    return count


class Flights:
    """The pictures being fetched now, by (plugin_id, kind, key): the second fetch of one waits for the first instead of
    downloading and sending it again (a page's fetch of a picture the prewarm is fetching)."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.events: dict[tuple[str, str, str], threading.Event] = {}

    def claim(self, key: tuple[str, str, str]) -> threading.Event | None:
        """An Event to ``release`` once done when nobody is fetching ``key``; None when somebody is (``wait`` for it)."""
        with self.lock:
            if key in self.events:
                return None
            event = self.events[key] = threading.Event()
            return event

    def wait(self, key: tuple[str, str, str], timeout: float) -> None:
        with self.lock:
            event = self.events.get(key)
        if event is not None:
            event.wait(timeout)

    def release(self, key: tuple[str, str, str], event: threading.Event) -> None:
        with self.lock:
            if self.events.get(key) is event:
                del self.events[key]
        event.set()


@dataclass(frozen=True)
class Picture:
    plugin_id: str
    entry_id: str
    chat_id: str
    msg_id: str
    resource_key: str
    kind: str


@dataclass(frozen=True)
class Avatars:
    plugin_id: str
    entry_id: str
    keys: tuple[str, ...]


class Prewarm:
    """The pictures a page of messages shows that the page does not have yet, fetched in the background one at a time, the
    newest page's first. ``picture(task)`` and ``avatars(task)`` fetch and send them up (app/web/web_plugins.py, which notes what
    they are on the page); ``busy()`` says the owner's own picture fetches are running. Before each picture the prewarm waits
    (at most PREWARM_YIELD_SECONDS) until none is and PREWARM_QUIET_SECONDS have passed since the last page of messages was
    read (``want``), so it never stands in front of what the owner is looking at or about to open."""

    def __init__(self, picture: Callable[[Picture], None], avatars: Callable[[Avatars], None], busy: Callable[[], bool],
                 log: Callable[[str], None], stop: threading.Event | None = None) -> None:
        self.picture, self.avatars, self.busy, self.log, self.stop = picture, avatars, busy, log, stop
        self.lock = threading.Lock()
        self.queue: collections.deque = collections.deque()
        self.queued: set = set()
        self.running = False
        self.dropped = 0
        self.read_at = float("-inf")  # time.monotonic() of the last page of messages read for the owner (``want``).

    def want(self, plugin_id: str, entry_id: str, chat_id: str, pictures: dict[str, tuple[str, str]], avatars: list[str]) -> int:
        """Queue the newest PREWARM_PER_PAGE of ``pictures`` (resource key -> (msg_id, kind), oldest first as a page of messages
        comes) and ``avatars`` (one batch of im.avatars) of one page, in front of what earlier pages left. Returns how many."""
        tasks: list = [Picture(plugin_id, entry_id, chat_id, msg_id, key, kind)
                       for key, (msg_id, kind) in list(pictures.items())[-PREWARM_PER_PAGE:]][::-1]
        if avatars:
            tasks.insert(0, Avatars(plugin_id, entry_id, tuple(avatars)))
        with self.lock:
            self.read_at = time.monotonic()
            fresh = [task for task in tasks if self._ident(task) not in self.queued]
            for task in reversed(fresh):
                self.queue.appendleft(task)
                self.queued.add(self._ident(task))
            while len(self.queue) > PREWARM_QUEUE_MAX:
                self.queued.discard(self._ident(self.queue.pop()))
                self.dropped += 1
            start = bool(fresh) and not self.running
            if start:
                self.running = True
        if start:
            threading.Thread(target=self._drain, name="web-plugin-prewarm", daemon=True).start()
        return len(fresh)

    @staticmethod
    def _ident(task) -> tuple:
        if isinstance(task, Picture):
            return (task.plugin_id, "picture", task.resource_key)
        return (task.plugin_id, "avatars", task.keys)

    def _yield(self) -> None:
        until = time.monotonic() + PREWARM_YIELD_SECONDS
        while time.monotonic() < until:
            if self.stop is not None and self.stop.is_set():
                return
            with self.lock:
                quiet = time.monotonic() - self.read_at >= PREWARM_QUIET_SECONDS
            if quiet and not self.busy():
                return
            time.sleep(PREWARM_YIELD_STEP)

    def _drain(self) -> None:
        while True:
            with self.lock:
                if not self.queue or (self.stop is not None and self.stop.is_set()):
                    self.running = False
                    return
                task = self.queue.popleft()
                self.queued.discard(self._ident(task))
            self._yield()
            try:
                if isinstance(task, Picture):
                    self.picture(task)
                else:
                    self.avatars(task)
            except Exception as exc:  # noqa: BLE001 - one picture that fails is fetched by the page itself as before
                self.log(f"plugin {task.plugin_id} prewarm skipped one: {type(exc).__name__}: {exc}")

    def drop_plugin(self, plugin_id: str) -> int:
        """Forget what is waiting for ``plugin_id`` (it said it is rate limited or logged out): the page asks itself later."""
        with self.lock:
            kept = [task for task in self.queue if task.plugin_id != plugin_id]
            gone = len(self.queue) - len(kept)
            self.queue = collections.deque(kept)
            self.queued = {self._ident(task) for task in kept}
        return gone
