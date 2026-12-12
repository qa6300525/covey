"""直连实时通道 of the 常驻浏览器 (docs/browser.md 直连实时通道): a WebSocket server on 127.0.0.1 alone, inside the service's
process (service/browser_host.py), that a 网页签 reaches through a port forward (``ssh -N -L <port>:127.0.0.1:<port>``) to
watch a topic's page live and drive it.

- **Tickets**: the Bridge asks the service for a ticket over the service's socket (``ticket {topic, origins, ttl}``, 0600, so
  only the owner's processes can) and hands it to its page in the synced data. A ticket opens one connection to one topic's
  page from one of the page origins it names, within its time; it is spent at the handshake whatever the outcome, so one that
  is reused, expired or tried from another origin is refused (HTTP 403, before the upgrade). A connection gets a ticket of its
  own for its next connection (``ticket`` messages, every RENEW_EVERY seconds), so a dropped link comes back without waiting for
  the synced data.
- **Where from**: the Host header must name a loopback address (a page of another site that a name of its own rebinds to
  127.0.0.1 sends its own name), and the Origin header one of the ticket's origins.
- **Pictures**: the page as JPEG frames from the DevTools screencast (``Screencast``), one whenever the page changes and none
  while it does not, at most FRAMES_AHEAD not acknowledged (the client acks each it has drawn), so a slow link gets fewer
  pictures, not a backlog. Binary messages: ``F``, the frame number (uint32), the page's CSS width and height (uint16 each),
  the JPEG. A page that goes (a new tab becomes the topic's page, the page closes and opens again) is followed: the connection
  stays, the pictures start again on the new one.
- **Messages from the page** (JSON text, each command with an ``id`` answered by ``{"t": "done", "id", "ok", ...}``): ``ack``
  ``{seq}``; ``input`` ``{events, takeover}`` (the service's ``input`` events: mouse, wheel, keys, an input method's whole text,
  edit commands, copy whose text comes back as ``copied``, go, back, forward, reload, resize); ``takeover``; ``release``
  ``{note}``; ``answer`` ``{request, decision, note}``. Commands run one after another in their order; acks at once.
- **Messages to the page**: ``ready`` ``{topic, port}``, ``state`` ``{page, url, title, drive}`` at each change, ``ticket``
  ``{ticket, expires_at}``, ``done``; a ping when it is quiet. A page that answers no frame for QUIET_MAX seconds, or reads
  nothing for WRITE_SECONDS, is closed: a half-open link (a laptop asleep, a tunnel stuck) holds no place.

Standard library only (the service's interpreter is the one with Playwright).
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import dataclasses
import hashlib
import ipaddress
import json
import secrets
import struct
import time
from collections.abc import Mapping
from types import MappingProxyType
from urllib.parse import parse_qs, urlsplit

from covey.core import env as cenv
from covey.core.browser_client import origin_of
from covey.core.browser_drive import clip

PORT_ENV = "COVEY_BROWSER_LIVE_PORT"
PORT = 18766
TICKET_TTL = 300  # A ticket the Bridge asks for, unless it says less.
TICKET_MAX = 900
RENEW_TTL = 600  # A connection's ticket for its next connection.
RENEW_EVERY = 240
TICKETS_MAX = 256  # Live tickets kept; the oldest go first past it.
ORIGINS_MAX = 8
CONNECTIONS = 8
HANDSHAKES = 16  # Connections still in their handshake at once; more are closed at once.
HEAD_MAX = 16 * 1024
HEAD_SECONDS = 5
MESSAGE_MAX = 1 << 20  # A message from the page (JSON); a frame is bigger only on the way out.
COMMANDS_MAX = 64  # Commands of one connection not done yet; a page past it is closed.
PING_EVERY = 25
QUIET_MAX = 2 * PING_EVERY + 10  # Seconds without a frame from the page (a pong counts) before its connection is taken for dead.
WRITE_SECONDS = 30  # A page that reads nothing this long is closed, not waited for.
FRAMES_AHEAD = 2
CLOSE_WHY = 40  # Characters of a close frame's reason (its payload may be 125 bytes in all, 3 a character).
QUALITY = 60
MAX_WIDTH, MAX_HEIGHT = 1920, 1200
GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
CONT, TEXT, BINARY, CLOSE, PING, PONG = 0, 1, 2, 8, 9, 10
FRAME_HEAD = struct.Struct(">cIHH")  # b"F", frame number, CSS width, CSS height.
LOOPBACK_NAMES = ("localhost",)


def port_of(environ=None) -> int:
    """The port of the channel: COVEY_BROWSER_LIVE_PORT (0: any free one, for tests), PORT unset or not a port."""
    raw = str(cenv.get(PORT_ENV, "", environ) or "").strip()
    return int(raw) if raw.isdigit() and int(raw) <= 65535 else PORT


def loopback_host(value) -> bool:
    """Whether a Host header names this computer (127.0.0.0/8, ::1, localhost), whatever the port."""
    host = str(value or "").strip().lower()
    if host.startswith("["):
        host = host[1:host.find("]")] if "]" in host else ""
    elif host.count(":") == 1:
        host = host.split(":", 1)[0]
    if host in LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class Refused(Exception):
    """A request refused before the upgrade: ``status`` and the reason (a browser cannot read it; the log and a test can)."""

    def __init__(self, status: int, why: str):
        super().__init__(why)
        self.status = status


@dataclasses.dataclass(frozen=True)
class Ticket:
    topic: str
    origins: frozenset
    expires: float  # time.monotonic()
    renewal: bool = False  # Given to a connection for its next one, not by the Bridge.


class Tickets:
    """The tickets the service gave and not yet spent. Every method runs on the service's event loop."""

    def __init__(self):
        self.live: dict[str, Ticket] = {}
        self.origins: dict[str, float] = {}  # Every origin a ticket named, and when: the /hello answer's CORS.

    def issue(self, topic: str, origins, ttl: float, renewal: bool = False) -> tuple[str, float]:
        """A new ticket for ``topic`` from ``origins``; (the ticket, its end as epoch seconds). ValueError for a bad request."""
        topic = str(topic or "").strip()
        if not topic or len(topic) > 200:
            raise ValueError("topic 要是话题编号")
        found = sorted({origin_of(origin) for origin in origins or ()} - {""})
        if not found or len(found) > ORIGINS_MAX:
            raise ValueError(f"origins 要是 1 到 {ORIGINS_MAX} 个网页地址（http 或 https）")
        ttl = max(5.0, min(float(ttl or TICKET_TTL), TICKET_MAX if not renewal else RENEW_TTL))
        self.prune()
        if not renewal:  # The Bridge hands its page one ticket a topic: a new one takes the place of those before.
            for token in [token for token, ticket in self.live.items() if ticket.topic == topic and not ticket.renewal]:
                del self.live[token]
        while len(self.live) >= TICKETS_MAX:
            self.live.pop(min(self.live, key=lambda token: self.live[token].expires))
        token = secrets.token_urlsafe(24)
        self.live[token] = Ticket(topic, frozenset(found), time.monotonic() + ttl, renewal)
        now = time.time()
        for origin in found:
            self.origins[origin] = now
        while len(self.origins) > 4 * ORIGINS_MAX:
            self.origins.pop(min(self.origins, key=self.origins.get))
        return token, now + ttl

    def take(self, token: str, origin: str) -> Ticket:
        """Spend ``token`` for a connection from ``origin``: the ticket, or Refused. A ticket is gone after its first try."""
        found = self.live.pop(str(token or ""), None)
        if found is None:
            raise Refused(403, "unknown or spent ticket")
        if found.expires <= time.monotonic():
            raise Refused(403, "expired ticket")
        if origin_of(origin) not in found.origins or origin_of(origin) != str(origin or "").strip().lower():
            raise Refused(403, "origin not allowed")
        return found

    def revoke(self, token: str) -> None:
        self.live.pop(str(token or ""), None)

    def prune(self) -> None:
        now = time.monotonic()
        for token in [token for token, ticket in self.live.items() if ticket.expires <= now]:
            del self.live[token]

    def fresh(self) -> dict:
        """{topic: how many tickets the Bridge asked for are still unspent}: what it reads to know when to ask again."""
        now, found = time.monotonic(), {}
        for ticket in self.live.values():
            if not ticket.renewal and ticket.expires > now:
                found[ticket.topic] = found.get(ticket.topic, 0) + 1
        return found


# The handshake --------------------------------------------------------------------------------------------------------


@dataclasses.dataclass(frozen=True)
class Request:
    method: str
    path: str
    query: Mapping[str, str]  # First value of each query parameter.
    headers: Mapping[str, str]  # Names in lower case.


def parse_head(raw: bytes) -> Request:
    """A request's head (up to its blank line); Refused(400) for one that is not HTTP/1.1."""
    try:
        text = raw.decode("latin-1")
        line, *rest = text.split("\r\n")
        method, target, version = line.split(" ")
    except ValueError:
        raise Refused(400, "not an HTTP request") from None
    if version != "HTTP/1.1":
        raise Refused(400, "HTTP/1.1 only")
    headers = {}
    for row in rest:
        if not row:
            continue
        name, _, value = row.partition(":")
        headers[name.strip().lower()] = value.strip()
    parts = urlsplit(target)
    return Request(method, parts.path, MappingProxyType({key: values[0] for key, values in parse_qs(parts.query).items()}),
                   MappingProxyType(headers))


def admit(request: Request, tickets: Tickets) -> Ticket:
    """The ticket a WebSocket request to /live may connect with, spent; Refused with the status otherwise."""
    headers = request.headers
    if request.method != "GET" or request.path != "/live":
        raise Refused(404, "no such path")
    if not loopback_host(headers.get("host")):
        raise Refused(403, "host is not loopback")
    if (headers.get("upgrade", "").lower() != "websocket" or "upgrade" not in headers.get("connection", "").lower()
            or headers.get("sec-websocket-version") != "13" or not headers.get("sec-websocket-key")):
        raise Refused(400, "not a WebSocket handshake")
    origin = headers.get("origin", "")
    if not origin:
        raise Refused(403, "no origin")
    return tickets.take(request.query.get("ticket", ""), origin)


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def response(status: int, body: bytes = b"", headers: dict | None = None) -> bytes:
    reason = {101: "Switching Protocols", 200: "OK", 204: "No Content", 400: "Bad Request", 403: "Forbidden",
              404: "Not Found", 503: "Service Unavailable"}.get(status, "Error")
    rows = [f"HTTP/1.1 {status} {reason}", *(f"{name}: {value}" for name, value in (headers or {}).items())]
    if status != 101:
        rows += [f"Content-Length: {len(body)}", "Connection: close", "Cache-Control: no-store"]
    return ("\r\n".join(rows) + "\r\n\r\n").encode() + body


# Frames ----------------------------------------------------------------------------------------------------------------


class ProtocolError(Exception):
    pass


def encode(opcode: int, payload: bytes) -> bytes:
    """One unmasked frame from the server."""
    size = len(payload)
    if size < 126:
        head = bytes([0x80 | opcode, size])
    elif size < 1 << 16:
        head = bytes([0x80 | opcode, 126]) + size.to_bytes(2, "big")
    else:
        head = bytes([0x80 | opcode, 127]) + size.to_bytes(8, "big")
    return head + payload


def unmask(data: bytes, mask: bytes) -> bytes:
    if not data:
        return data
    size = len(data)
    key = (mask * (size // 4 + 1))[:size]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(size, "big")


async def read_frame(reader) -> tuple[bool, int, bytes]:
    """(fin, opcode, payload) of the client's next frame; ProtocolError for one a client may not send."""
    first, second = await reader.readexactly(2)
    if first & 0x70:
        raise ProtocolError("reserved bits set")
    if not second & 0x80:
        raise ProtocolError("a client's frame must be masked")
    size = second & 0x7F
    if size == 126:
        size = int.from_bytes(await reader.readexactly(2), "big")
    elif size == 127:
        size = int.from_bytes(await reader.readexactly(8), "big")
    opcode = first & 0x0F
    if size > MESSAGE_MAX or (opcode >= CLOSE and (size > 125 or not first & 0x80)):
        raise ProtocolError("frame too big")
    mask = await reader.readexactly(4)
    return bool(first & 0x80), opcode, unmask(await reader.readexactly(size), mask)


async def read_message(reader, on_ping, quiet=None) -> tuple[int, bytes]:
    """The client's next whole message (TEXT, BINARY or CLOSE and its payload); pings are answered by ``on_ping``.
    asyncio.TimeoutError when no frame at all (a pong counts) came for ``quiet`` seconds."""
    kind, parts, size = None, [], 0
    while True:
        fin, opcode, payload = await asyncio.wait_for(read_frame(reader), quiet)
        if opcode == PING:
            await on_ping(payload)
            continue
        if opcode == PONG:
            continue
        if opcode == CLOSE:
            return CLOSE, payload
        if opcode in (TEXT, BINARY):
            if kind is not None:
                raise ProtocolError("a new message inside a fragmented one")
            kind = opcode
        elif opcode != CONT or kind is None:
            raise ProtocolError(f"unexpected opcode {opcode}")
        size += len(payload)
        if size > MESSAGE_MAX:
            raise ProtocolError("message too big")
        parts.append(payload)
        if fin:
            return kind, b"".join(parts)


# The screencast --------------------------------------------------------------------------------------------------------


class Screencast:
    """A page as JPEG frames from the DevTools screencast: ``emit(seq, data, meta)`` (base64 JPEG, the frame's metadata) for each,
    never more than FRAMES_AHEAD of them not acknowledged (``ack``). Chromium sends none while the page does not change, and asks
    for an ack of its own; it may still have one more on the way when the client has its two: that one waits, and a newer one
    takes its place (the page moved on), so the client always gets the newest picture and never a backlog."""

    def __init__(self, context, page, emit, quality=QUALITY, width=MAX_WIDTH, height=MAX_HEIGHT, first=0):
        self.context, self.page, self.emit = context, page, emit
        self.quality, self.width, self.height = quality, width, height
        # Frame numbers go on from ``first``: a connection's next page's frames never take an earlier page's numbers, so a
        # late ack of one of those acks nothing here.
        self.cdp, self.seq, self.unacked = None, first, set()
        self.held = []  # Chromium's frames not acked to it yet: it makes the next one once they are.
        self.waiting = None  # The newest frame the client has no room for yet.

    async def start(self) -> None:
        self.cdp = await self.context.new_cdp_session(self.page)
        self.cdp.on("Page.screencastFrame", self.on_frame)
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": int(self.quality),
                                                     "maxWidth": int(self.width), "maxHeight": int(self.height)})

    def on_frame(self, event: dict) -> None:
        if self.cdp is None:
            return  # Stopped: a frame on its way is not the client's any more.
        self.held.append(event["sessionId"])
        if len(self.unacked) < FRAMES_AHEAD:
            self.deliver(event)
        else:
            self.waiting = event
        self.release()

    def deliver(self, event: dict) -> None:
        self.seq += 1
        self.unacked.add(self.seq)
        self.emit(self.seq, event["data"], event.get("metadata") or {})

    def release(self) -> None:
        """Ack Chromium's frames while the client has room for another and none waits for it."""
        while self.held and len(self.unacked) < FRAMES_AHEAD and self.waiting is None:
            asyncio.ensure_future(self.ack_frame(self.held.pop(0)))

    async def ack_frame(self, session_id) -> None:
        """Ask Chromium for the next frame; a page that closed meanwhile has none to give."""
        cdp = self.cdp
        if cdp is None:
            return
        with contextlib.suppress(Exception):
            await cdp.send("Page.screencastFrameAck", {"sessionId": session_id})

    async def ack(self, seq) -> None:
        """The client drew frame ``seq``: the waiting frame goes to it, or Chromium is asked for the next."""
        with contextlib.suppress(TypeError, ValueError):
            self.unacked.discard(int(seq))
        if self.waiting is not None and len(self.unacked) < FRAMES_AHEAD:
            event, self.waiting = self.waiting, None
            self.deliver(event)
        self.release()

    async def stop(self) -> None:
        if self.cdp is None:
            return
        cdp, self.cdp = self.cdp, None
        with contextlib.suppress(Exception):
            cdp.remove_listener("Page.screencastFrame", self.on_frame)
        with contextlib.suppress(Exception):  # The page may be gone with its session.
            await cdp.send("Page.stopScreencast")
        with contextlib.suppress(Exception):
            await cdp.detach()


# The server ------------------------------------------------------------------------------------------------------------


class LiveServer:
    """The channel's listening socket on 127.0.0.1 and its connections, for ``service`` (service/browser_host.py Service)."""

    def __init__(self, service, log):
        self.service, self.log = service, log
        self.tickets = Tickets()
        self.server = None
        self.port = 0
        self.error = ""
        self.open: set = set()
        self.shaking = 0  # Connections in their handshake.

    async def start(self, port: int) -> bool:
        try:
            # The reader's limit bounds a request's head (readuntil); a message's frames are read whole (readexactly).
            self.server = await asyncio.start_server(self.accept, host="127.0.0.1", port=port, limit=HEAD_MAX)
        except OSError as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            self.log(f"live channel not listening on 127.0.0.1:{port}: {self.error}")
            return False
        self.port = self.server.sockets[0].getsockname()[1]
        self.log(f"live channel on 127.0.0.1:{self.port}")
        return True

    def view(self) -> dict:
        viewers = {}
        for connection in self.open:
            viewers[connection.topic] = viewers.get(connection.topic, 0) + 1
        return {"port": self.port, "on": self.server is not None, "error": self.error, "viewers": viewers,
                "tickets": self.tickets.fresh()}

    async def close(self) -> None:
        if self.server is not None:
            self.server.close()
        for connection in list(self.open):
            await connection.close(1001, "service stopping")

    async def accept(self, reader, writer) -> None:
        connection = None
        try:
            if self.shaking >= HANDSHAKES:
                return
            self.shaking += 1
            try:
                connection = await self.handshake(reader, writer)
            finally:
                self.shaking -= 1
            if connection is None:
                return
            await self.service.host.changed()  # The pages' view counts the viewers and the unspent tickets.
            await connection.run()
        finally:
            if connection is not None:
                self.open.discard(connection)
                await self.service.host.changed()
            try:
                await asyncio.wait_for(writer.drain(), HEAD_SECONDS)
                writer.close()
            except Exception:  # noqa: BLE001 - a peer that reads nothing, or gone: dropped, not waited for
                writer.transport.abort()

    async def handshake(self, reader, writer):
        """The request's head read and answered: the connection it opened (counted in ``open`` before any wait, so the limit
        holds), or None (refused, answered with its status; or not a request at all)."""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), HEAD_SECONDS)
        except (asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, ConnectionError):
            return None
        try:
            request = parse_head(head)
            if not loopback_host(request.headers.get("host")):
                raise Refused(403, "host is not loopback")
            if request.path == "/hello":
                writer.write(self.hello(request))
                return None
            if len(self.open) >= CONNECTIONS:
                raise Refused(503, "too many connections")
            ticket = admit(request, self.tickets)
        except Refused as exc:
            self.log(f"live channel refused {exc.status}: {exc}")
            writer.write(response(exc.status, str(exc).encode()))
            await self.service.host.changed()  # A ticket spent on a refusal: the Bridge asks for another.
            return None
        connection = Live(self, ticket, request, reader, writer)
        self.open.add(connection)
        writer.write(response(101, headers={"Upgrade": "websocket", "Connection": "Upgrade",
                                            "Sec-WebSocket-Accept": accept_key(request.headers["sec-websocket-key"])}))
        return connection

    def hello(self, request: Request) -> bytes:
        """``/hello``: whether the channel is there (the 网页签 tells 连不上 from a refused ticket with it). CORS for the origins
        tickets named, with Private Network Access's preflight; nothing about the pages."""
        origin = request.headers.get("origin", "")
        known = bool(origin) and origin_of(origin) in self.tickets.origins and origin_of(origin) == origin.lower()
        headers = {"Content-Type": "application/json"}
        if known:
            headers.update({"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                            "Access-Control-Allow-Private-Network": "true"})
        if request.method == "OPTIONS":
            return response(204 if known else 403, headers=headers)
        return response(200, json.dumps({"ok": True, "port": self.port}).encode(), headers)


class Live:
    """One 网页签's connection to one topic's page."""

    def __init__(self, server: LiveServer, ticket: Ticket, request: Request, reader, writer):
        self.server, self.service, self.log = server, server.service, server.log
        self.host = server.service.host
        self.topic, self.origin = ticket.topic, request.headers.get("origin", "")
        self.reader, self.writer = reader, writer
        self.out: asyncio.Queue = asyncio.Queue()
        self.commands: asyncio.Queue = asyncio.Queue()
        self.cast: Screencast | None = None
        self.closed = asyncio.Event()
        self.renewal = ""
        self.seq = 0  # The last frame number given: the next page's frames go on from it.
        quality = str(request.query.get("quality") or "")
        self.quality = min(95, max(10, int(quality))) if quality.isdigit() else QUALITY

    def send(self, payload: dict) -> None:
        self.out.put_nowait(encode(TEXT, json.dumps(payload, ensure_ascii=False).encode()))

    async def close(self, code: int = 1000, why: str = "") -> None:
        if self.closed.is_set():
            return
        self.closed.set()
        self.out.put_nowait(encode(CLOSE, code.to_bytes(2, "big") + clip(why, CLOSE_WHY).encode()))
        self.out.put_nowait(None)

    async def run(self) -> None:
        self.log(f"live channel topic {self.topic[:12]} opened from {self.origin}")
        self.send({"t": "ready", "topic": self.topic, "port": self.server.port, "frames_ahead": FRAMES_AHEAD})
        self.renew()
        tasks = [asyncio.ensure_future(job) for job in (self.write_all(), self.read_all(), self.picture(), self.watch(),
                                                       self.obey(), self.tick())]
        try:
            await self.closed.wait()
        finally:
            for task in tasks[2:]:
                task.cancel()
            if self.cast is not None:
                await self.cast.stop()
            # The renewal ticket outlives the connection (its own time, once): a page whose link dropped comes back with it.
            with contextlib.suppress(asyncio.TimeoutError, Exception):
                await asyncio.wait_for(tasks[0], 2)  # The close frame goes out.
            tasks[1].cancel()
            self.log(f"live channel topic {self.topic[:12]} closed")

    def renew(self) -> None:
        """A ticket of this connection's for its next one; the one before revoked."""
        self.server.tickets.revoke(self.renewal)
        self.renewal, expires = self.server.tickets.issue(self.topic, [self.origin], RENEW_TTL, renewal=True)
        self.send({"t": "ticket", "ticket": self.renewal, "expires_at": round(expires)})

    async def write_all(self) -> None:
        try:
            while True:
                data = await self.out.get()
                if data is None:
                    break
                self.writer.write(data)
                await asyncio.wait_for(self.writer.drain(), WRITE_SECONDS)
        except (ConnectionError, OSError, asyncio.TimeoutError):
            pass
        finally:
            self.closed.set()

    async def read_all(self) -> None:
        async def pong(payload):
            self.out.put_nowait(encode(PONG, payload))

        try:
            while not self.closed.is_set():
                kind, payload = await read_message(self.reader, pong, QUIET_MAX)
                if kind == CLOSE:
                    await self.close(1000)
                    return
                if kind != TEXT:
                    continue
                try:
                    message = json.loads(payload)
                except ValueError:
                    continue
                if not isinstance(message, dict):
                    continue
                if message.get("t") == "ack":
                    if self.cast is not None:
                        await self.cast.ack(message.get("seq"))
                elif self.commands.qsize() >= COMMANDS_MAX:
                    self.log(f"live channel topic {self.topic[:12]}: more than {COMMANDS_MAX} commands waiting")
                    await self.close(1008, "too many commands")
                    return
                else:
                    self.commands.put_nowait(message)
        except ProtocolError as exc:
            self.log(f"live channel topic {self.topic[:12]}: {exc}")
            await self.close(1002, "protocol error")
        except asyncio.TimeoutError:
            await self.close(1001, "no answer to pings")
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            await self.close(1006)

    async def obey(self) -> None:
        """The page's commands one after another in their order."""
        while True:
            message = await self.commands.get()
            kind, ident = str(message.get("t") or ""), message.get("id")
            try:
                if kind not in ("input", "takeover", "release", "answer"):
                    raise ValueError(f"没有这个命令：{clip(kind, 20)}")
                fields = {key: message.get(key) for key in ("events", "takeover", "note", "request", "decision")
                          if message.get(key) is not None}
                result = await self.service.human(self.topic, kind, fields)
            except Exception as exc:  # noqa: BLE001 - the page hears it; the connection goes on
                result = {"ok": False, "code": getattr(exc, "code", "error"), "error": clip(exc, 400)}
            self.send({"t": "done", "id": ident, **result})

    async def picture(self) -> None:
        """Frames of the topic's current page; started again on the page that takes its place."""
        while not self.closed.is_set():
            session = self.host.sessions.get(self.topic)
            page = session.page if session is not None else None
            context = self.host.context
            if page is None or context is None:
                await self.wait_change(1.0)
                continue
            cast = Screencast(context, page, self.frame, self.quality, first=self.seq)
            started = False
            try:
                await cast.start()
                started, self.cast = True, cast
                while not self.closed.is_set():
                    now = self.host.sessions.get(self.topic)
                    if now is not session or now.page is not page or self.host.context is not context or page.is_closed():
                        break
                    await self.wait_change(0.5)
            except Exception as exc:  # noqa: BLE001 - a page closing as it started; looked at again
                self.log(f"live channel topic {self.topic[:12]}: screencast did not start: {type(exc).__name__}")
            finally:
                self.cast, self.seq = None, cast.seq
                await cast.stop()
            if not started:
                await self.wait_change(1.0)

    def frame(self, seq, data, meta) -> None:
        width = int(meta.get("deviceWidth") or 0) & 0xFFFF
        height = int(meta.get("deviceHeight") or 0) & 0xFFFF
        self.out.put_nowait(encode(BINARY, FRAME_HEAD.pack(b"F", seq, width, height) + base64.b64decode(data)))

    async def wait_change(self, most: float) -> None:
        async with self.host.changes:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self.host.changes.wait(), most)

    async def watch(self) -> None:
        """A ``state`` message whenever the page, its address or title, or who drives it changes."""
        said = None
        while not self.closed.is_set():
            session = self.host.sessions.get(self.topic)
            page = session.page if session is not None else None
            state = {"t": "state", "page": page is not None, "url": "", "title": "", "drive": None}
            if page is not None:
                with contextlib.suppress(Exception):
                    state.update(url=page.url, title=await page.title())
                drive = session.drive.view()
                state["drive"] = {"state": drive["state"], "warned": drive["warned"],
                                  "returns_in": drive["returns_in"] if drive["warned"] else None,  # Counts down once warned only.
                                  "requests": [{key: request[key] for key in ("id", "kind", "reason")}
                                               for request in drive["requests"]]}
            if state != said:
                said = state
                self.send(state)
            await self.wait_change(1.0)

    async def tick(self) -> None:
        """Pings while the connection is quiet, and the next connection's ticket now and then."""
        renewed = time.monotonic()
        while not self.closed.is_set():
            await asyncio.sleep(PING_EVERY)
            self.out.put_nowait(encode(PING, b""))
            if time.monotonic() - renewed >= RENEW_EVERY:
                renewed = time.monotonic()
                self.renew()
