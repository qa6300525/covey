"""网页签 at the Bridge (docs/web.md 数据约定 v94, docs/browser.md 网页签): what the web page needs of the 常驻浏览器
(service/browser_host.py) to show a topic's page and let the owner drive it, in two ways.

- **直连实时**: the page connects to the service's WebSocket on 127.0.0.1 itself (service/browser_live.py), through a port
  forward of the owner's. The Bridge only hands it, for each topic's page, a ticket the service gave (``ticket``) for the
  page's origins (the config's ``page_url`` and ``base_url``), asked for again once the page spent it or it is near its end.
- **看进度** (the page cannot reach the port: a phone, no forward): while the page says it watches a topic (a ``browser_op``
  ``watch``, LEASE seconds each), the Bridge reads the page's frames from the service (``frames``, which sends one only when
  the page changed) and puts the newest up as an image at most every FRAME_EVERY seconds, at most WATCHED topics at once,
  kept FRAME_KEEP seconds on the page (``expires_at``): never one of a turn's images, so nothing exports it with the turns
  (``share_doc``) and it goes when it expires. The owner's clicks, keys, whole text, takeover, giving back with a note and
  answers come back as ``browser_op`` operations (``op``) and go to the service's ``human``.

Both read one ``settings`` item, ``browser`` (``view``): the pages, who drives each in the 网页签's four words
(CONTROLS), the request that waits for the owner, the ticket, the newest frame, and the port with an ``ssh -N -L`` command.
Only to a page that says data contract BROWSER_FROM or newer (an older one refuses the key, and the batch with it); nothing
at all while this data home has no service and never had one.
"""
from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import select
import socket
import threading
import time
from pathlib import Path

from covey.core import browser_client, web_sync
from covey.core.browser_drive import DECISIONS, HUMAN, HARNESS
from covey.core.topics import topic_file

BROWSER_FROM = web_sync.BROWSER_FROM
KEY = web_sync.BROWSER_KEY
CONTROLS = ("watching", "agent", "need_human", "human")  # 你在看, 它在操作, 请你接手, 你在操作 (the spec's four states).
LEASE = 60  # Seconds a ``watch`` keeps a topic's frames coming up.
WATCHED = 2  # Topics whose frames go up at once; a later ``watch`` waits for a place.
FRAME_EVERY = 2.0  # Seconds between two frames of a topic going up, at least.
FRAME_KEEP = 600  # Seconds a frame stays on the page.
FRAME_QUALITY = 50
IMAGE_ID_CHARS = 32  # The page's image ids: the start of the picture's SHA-256 (as app/web/web_images.py makes them).
TICKET_TTL = 300
TICKET_AGAIN = 90  # A ticket with less than this left is replaced.
PUSH_EVERY = 1.0  # Seconds between two pushes of the item, at least.
IDLE = 5.0  # Seconds the loop sleeps while the page is too old or the service is not there.
CAST_AGAIN = 10.0  # Seconds before a topic's frames are read again after a read that got none (its page went meanwhile).
OWN_AGAIN = 60.0  # Seconds a topic is taken for this Bridge's (or not) before its topic.json is looked at again.
REQUEST_RE_CHARS = 16
INPUTS = ("click", "move", "down", "up", "wheel", "key", "keydown", "keyup", "text", "cmd", "go", "back", "forward", "reload",
          "resize")
ACTIONS = ("watch", "takeover", "release", "answer", "input")
EVENTS_MAX = 50
TEXT_MAX = 5000
NOTE_MAX = 500


def control_of(drive: dict) -> str:
    """One page's driver in the 网页签's words: the owner's (``human``), one waiting for the owner (``need_human``), the
    Harness's (``agent``), nobody's (``watching``)."""
    if drive.get("state") == HUMAN:
        return "human"
    if drive.get("requests"):
        return "need_human"
    return "agent" if drive.get("state") == HARNESS else "watching"


def ssh_command(port: int, host: str) -> str:
    return f"ssh -N -L {port}:127.0.0.1:{port} {host}"


def page_origins(client) -> list:
    """The origins the web page is opened at: the config's ``page_url`` and ``base_url`` (a self-hosted page is both), the
    config as ``client`` (app/web/web_push_client.py Client) keeps it."""
    found = []
    config_url = ""
    with contextlib.suppress(Exception):  # A config that cannot be read has no origins; the item then has no ticket.
        config_url = client.settings().base_url
    for url in (web_sync.page_url(), config_url):
        origin = browser_client.origin_of(url)
        if origin and origin not in found:
            found.append(origin)
    return found


def check_op(payload: dict) -> dict:
    """A ``browser_op``'s payload as it may go to the service; ValueError for one that may not (the page's server checked it
    too: web/server/modules/workbench/workbench.outbox-check.ts)."""
    action = str(payload.get("action") or "")
    if action not in ACTIONS:
        raise ValueError(f"browser_op 的 action 只能是 {'、'.join(ACTIONS)}")
    extra = set(payload) - {"action", "note", "request", "decision", "events", "takeover"}
    if extra:
        raise ValueError(f"browser_op 不认识 {sorted(extra)[0]}")
    note = str(payload.get("note") or "")
    if len(note) > NOTE_MAX:
        raise ValueError(f"附言最多 {NOTE_MAX} 字")
    if action == "answer":
        request, decision = str(payload.get("request") or ""), str(payload.get("decision") or "")
        if not request or len(request) > REQUEST_RE_CHARS or not request.isalnum():
            raise ValueError("answer 要有请求编号")
        if decision not in {one for pair in DECISIONS.values() for one in pair}:
            raise ValueError("decision 只能是 approve、deny 或 done")
        return {"request": request, "decision": decision, "note": note}
    if action == "release":
        return {"note": note}
    if action != "input":
        return {}
    events = payload.get("events")
    if not isinstance(events, list) or not events or len(events) > EVENTS_MAX:
        raise ValueError(f"events 要是 1 到 {EVENTS_MAX} 个事件")
    for event in events:
        if not isinstance(event, dict) or event.get("type") not in INPUTS:
            raise ValueError(f"事件只能是 {'、'.join(INPUTS)}")
        if len(str(event.get("text") or "")) > TEXT_MAX:
            raise ValueError(f"一次发的字最多 {TEXT_MAX} 个")
    return {"events": events, "takeover": payload.get("takeover") is True}


class WebBrowser:
    """The 网页签 of one Bridge's web sync (app/web/web_sync.py WebSync ``sync``): its thread (``run``) and its operation (``op``)."""

    def __init__(self, sync, home=None):
        self.sync, self.log = sync, sync.runtime.log
        self.home = home if home is not None else browser_client.home()
        self.lock = threading.Lock()
        self.moved = threading.Event()
        self.view = None  # The service's pages as its ``watch`` last said them; None: no service now.
        self.seen = False  # A service was there once: the item goes even after it went (``on: false``).
        self.leases: dict = {}  # topic -> time.monotonic() its frames stop going up.
        self.tickets: dict = {}  # topic -> (ticket, its end in epoch seconds).
        self.frames: dict = {}  # topic -> the newest frame on the page {image_id, w, h, at}.
        self.casting: dict = {}  # topic -> the thread putting its frames up.
        self.cast_failed: dict = {}  # topic -> time.monotonic() its frames' last read ended with none.
        self.owned: dict = {}  # topic -> (whether it is a topic of this Bridge's state directory, when that was looked at).
        self.watcher = None
        self.pushed_at = 0.0
        self.host = socket.gethostname()

    # The thread --------------------------------------------------------------------------------------------------------

    def run(self, stop=None) -> None:
        """The thread: the service's pages followed, tickets asked for, frames sent on, the item pushed when it changed."""
        while stop is None or not stop.is_set():
            if not self.sync.page_says(BROWSER_FROM) or not self.sync.env.state_dir:
                self.moved.wait(IDLE)
                self.moved.clear()
                continue
            self.follow()
            self.cast()
            self.tickets_due()
            wait = self.pushed_at + PUSH_EVERY - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self.push()
            self.moved.wait(10)
            self.moved.clear()

    def follow(self) -> None:
        """The service's ``watch`` read on a thread of its own while it lives (each line the pages' view)."""
        if self.watcher is not None and self.watcher.is_alive():
            return
        self.watcher = threading.Thread(target=self.watch, name="web-browser-watch", daemon=True)
        self.watcher.start()

    def watch(self) -> None:
        try:
            client = browser_client.connect(self.home, {"cmd": "watch"})
        except browser_client.Unreachable:
            self.set_view(None)
            time.sleep(IDLE)
            return
        try:
            with client, client.makefile("r", encoding="utf-8") as reader:
                client.settimeout(None)
                for line in reader:
                    with contextlib.suppress(ValueError):
                        found = json.loads(line)
                        if isinstance(found, dict) and found.get("event") == "pages":
                            self.set_view(found)
        except OSError as exc:
            self.log(f"web browser: watch ended: {type(exc).__name__}")
        self.set_view(None)

    def set_view(self, view) -> None:
        with self.lock:
            self.view = view
            self.seen = self.seen or view is not None
        self.moved.set()

    def rows(self, view) -> list:
        """The service's pages of this Bridge's topics that have a page now. Several bots on one data home share the one
        service: another Bridge's topic gets no ticket and no row here, so this page can neither watch nor drive it."""
        return [row for row in (view or {}).get("pages") or ()
                if isinstance(row, dict) and row.get("topic") and row.get("pages") and self.own(str(row["topic"]))]

    def own(self, topic: str) -> bool:
        found = self.owned.get(topic)
        if found is not None and time.monotonic() - found[1] < OWN_AGAIN:
            return found[0]
        mine = topic_file(Path(self.sync.env.state_dir), topic).is_file()
        self.owned[topic] = (mine, time.monotonic())
        return mine

    def topics(self) -> list:
        with self.lock:
            view = self.view
        return [row["topic"] for row in self.rows(view)]

    def tickets_due(self) -> None:
        """A ticket for each topic's page whose ticket the page spent (the service counts none unspent) or ends soon."""
        with self.lock:
            view = self.view
        live = (view or {}).get("live") or {}
        if not live.get("on"):
            return
        origins = page_origins(self.sync.client)
        fresh = live.get("tickets") or {}
        now = time.time()
        for topic in self.topics():
            have = self.tickets.get(topic)
            if have is not None and fresh.get(topic) and have[1] - now > TICKET_AGAIN:
                continue
            if not origins:
                continue
            try:
                got = browser_client.call(self.home, {"cmd": "ticket", "topic": topic, "origins": origins, "ttl": TICKET_TTL},
                                          timeout=10)
            except OSError as exc:
                self.log(f"web browser: no ticket: {type(exc).__name__}")
                return
            if got.get("ok"):
                self.tickets[topic] = (got["ticket"], float(got["expires_at"]))
        for gone in set(self.tickets) - set(self.topics()):
            self.tickets.pop(gone, None)

    # 看进度 ------------------------------------------------------------------------------------------------------------

    def cast(self) -> None:
        """Frames going up for the topics a page watches (at most WATCHED), none for the others."""
        now = time.monotonic()
        topics = set(self.topics())
        with self.lock:
            for topic in [topic for topic, until in self.leases.items() if until <= now]:
                del self.leases[topic]
            wanted = sorted((topic for topic in self.leases if topic in topics), key=lambda topic: -self.leases[topic])
        for topic in wanted[:WATCHED]:
            thread = self.casting.get(topic)
            if now - self.cast_failed.get(topic, -CAST_AGAIN) < CAST_AGAIN:
                continue  # Its last read got no frame: not again at once (each look would start a thread and a connection).
            if thread is None or not thread.is_alive():
                thread = threading.Thread(target=self.frames_of, args=(topic,), name=f"web-browser-frames-{topic[-6:]}",
                                          daemon=True)
                self.casting[topic] = thread
                thread.start()

    def leased(self, topic) -> bool:
        with self.lock:
            return self.leases.get(topic, 0) > time.monotonic()

    def frames_of(self, topic: str) -> None:
        """One topic's frames from the service while a page watches it: acked only as one goes up (so Chromium makes at most
        two between two sends), the newest put up every FRAME_EVERY seconds at most. Lines are cut here from what the socket
        gave (a frame's line is a few hundred KB; a read that timed out halfway would lose part of one)."""
        try:
            client = browser_client.connect(self.home, {"cmd": "frames", "topic": topic, "quality": FRAME_QUALITY,
                                                        "width": 1280, "height": 800})
        except browser_client.Unreachable:
            return
        latest, unacked, sent_at, held, got = None, [], 0.0, b"", 0
        with client:
            client.settimeout(None)
            while self.leased(topic):
                ready, _, _ = select.select([client], [], [], 0.5)
                if ready:
                    try:
                        chunk = client.recv(1 << 18)
                    except OSError:
                        break
                    if not chunk:
                        break  # The page closed or changed (``ended``), or the service went: a next look starts again.
                    held += chunk
                    while b"\n" in held:
                        line, held = held.split(b"\n", 1)
                        with contextlib.suppress(ValueError):
                            found = json.loads(line)
                            if isinstance(found, dict) and found.get("frame"):
                                latest, got = found, got + 1
                                unacked.append(found["frame"])
                if latest is not None and time.monotonic() - sent_at >= FRAME_EVERY:
                    sent_at = time.monotonic()
                    self.put_frame(topic, latest)
                    latest = None
                    try:
                        client.sendall("".join(json.dumps({"ack": frame}) + "\n" for frame in unacked).encode())
                    except OSError:
                        break
                    unacked.clear()
        if not got:
            self.cast_failed[topic] = time.monotonic()
        self.moved.set()

    def put_frame(self, topic: str, frame: dict) -> None:
        """One frame up as an image (POST /sync/image, the thumbnail size: the page reads ``?v=thumb``), kept FRAME_KEEP
        seconds, in the image channel's own share of the gateway's tokens; the item says it next."""
        data = base64.b64decode(frame.get("data") or "")
        if not data:
            return
        meta = frame.get("meta") or {}
        ident = hashlib.sha256(data).hexdigest()[:IMAGE_ID_CHARS]
        width, height = int(meta.get("deviceWidth") or 0), int(meta.get("deviceHeight") or 0)
        try:
            with self.sync.client.media():
                self.sync.client.request("POST", "/sync/image", {
                    "id": ident, "v": "thumb", "mime": "image/jpeg", "w": width, "h": height,
                    "expires_at": int(time.time() + FRAME_KEEP), "data": base64.b64encode(data).decode()})
        except Exception as exc:  # noqa: BLE001 - this frame is skipped; the next goes on
            self.log(f"web browser: frame not put up topic={topic[-8:]}: {type(exc).__name__}: {self.sync.why(exc)}")
            return
        with self.lock:
            self.frames[topic] = {"image_id": ident, "w": width, "h": height, "at": round(time.time(), 1)}
        self.moved.set()

    # The item ------------------------------------------------------------------------------------------------------------

    def data(self) -> dict | None:
        """The ``browser`` item's data; None while there is nothing to say (no service, never one)."""
        with self.lock:
            view, seen, frames = self.view, self.seen, dict(self.frames)
            leases = {topic: until for topic, until in self.leases.items()}
        if view is None:
            return {"on": False, "sessions": [], "live": None} if seen else None
        live = view.get("live") or {}
        port = int(live.get("port") or 0)
        viewers = live.get("viewers") or {}
        sessions = []
        now = time.monotonic()
        for row in self.rows(view):
            topic, drive = row["topic"], row.get("drive") or {}
            requests = [{"id": one["id"], "kind": one["kind"], "reason": one["reason"]}
                        for one in drive.get("requests") or () if isinstance(one, dict) and one.get("id")]
            ticket = self.tickets.get(topic)
            sessions.append({
                "topic_key": topic, "url": str(row.get("url") or ""), "title": str(row.get("title") or ""),
                "control": control_of(drive), "drive": drive.get("state") or "free", "requests": requests,
                "request": requests[0] if requests else None, "warned": bool(drive.get("warned")),
                "returns_in": drive.get("returns_in") if drive.get("warned") else None,
                "ticket": ticket[0] if ticket else "", "ticket_expires_at": int(ticket[1]) if ticket else 0,
                "viewers": int(viewers.get(topic) or 0), "watched": leases.get(topic, 0) > now,
                "frame": frames.get(topic)})
        sessions.sort(key=lambda one: one["topic_key"])
        return {"on": True, "sessions": sessions,
                "live": {"port": port, "on": bool(live.get("on")), "host": self.host,
                         "ssh": ssh_command(port, self.host) if port else "", "origins": page_origins(self.sync.client)}}

    def push(self) -> int:
        """The ``browser`` item up when it changed (its ``rev``); how many went."""
        data = self.data()
        if data is None:
            return 0
        sync = self.sync
        each = web_sync.item("settings", KEY, data, ver=sync.ver_clock.next())
        if sync.sent.get((each["type"], each["key"])) == each["rev"]:
            return 0
        self.pushed_at = time.monotonic()
        try:
            sync.upsert({"items": [each], "deleted": []})
        except Exception as exc:  # noqa: BLE001 - logged; the next change pushes it again
            self.log(f"web browser: item not pushed: {type(exc).__name__}: {sync.why(exc)}")
            return 0
        with sync.backlog_lock:
            sync.mark_sent([each])
        return 1

    # The operation ---------------------------------------------------------------------------------------------------------

    def op(self, topic: str, payload: dict) -> str:
        """A ``browser_op`` of the page on ``topic``'s page (web/server checked its shape); the words of its ack. ValueError
        for what cannot be done."""
        fields = check_op(payload)
        action = payload["action"]
        if action == "watch":
            with self.lock:
                self.leases[topic] = time.monotonic() + LEASE
            self.moved.set()
            return "看进度中"
        try:
            got = browser_client.call(self.home, {"cmd": "human", "topic": topic, "action": action, **fields}, timeout=60)
        except browser_client.Unreachable:
            raise ValueError("常驻浏览器没在运行") from None
        except OSError as exc:
            raise ValueError(f"常驻浏览器没有回应：{type(exc).__name__}") from None
        if not got.get("ok"):
            raise ValueError(str(got.get("error") or "没办成"))
        with self.lock:
            self.leases[topic] = max(self.leases.get(topic, 0), time.monotonic() + LEASE)  # The owner looks at what they did.
        self.moved.set()
        return {"takeover": "你接手了", "release": "还给它了", "answer": "回答了", "input": "送到了"}[action]
