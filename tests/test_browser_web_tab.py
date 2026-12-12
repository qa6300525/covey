"""网页签 without a browser (docs/browser.md 网页签, docs/web.md 数据约定 v94).

The 直连实时通道 (service/browser_live.py): a ticket opens one connection from one of its origins within its time and never
again, the Host must be loopback, the WebSocket frames as a client may send them, at most two frames on the way with the newest
waiting; the server answering a real socket. The Bridge's side (app/web/web_browser.py): the four words of who drives, the
``browser`` item, tickets asked for again once spent, 看进度's lease, ``browser_op`` checked and handed to the service
(app/web/web_ops.py). The 请人接手提醒 (app/turns/browser_waits.py): a request told once with the page's picture and the link to
the 网页签, the card's preview 等你 while it waits."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.turns import browser_waits
from covey.app.web import web_browser, web_ops
from covey.cards import web_links
from covey.core import browser_client, web_sync
from covey.core.state import write_json
from covey.core.topics import topic_file
from covey.service import browser_live
from covey.service.browser_live import Refused, Tickets

ORIGIN = "https://covey.example"
TOPIC = "ab" * 16


def head(path="/live?ticket=t", host="127.0.0.1:18766", origin=ORIGIN, extra=""):
    lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
             "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==", "Sec-WebSocket-Version: 13"]
    if origin:
        lines.append(f"Origin: {origin}")
    return ("\r\n".join(lines) + extra + "\r\n\r\n").encode()


def masked(opcode, payload: bytes, fin=True) -> bytes:
    mask = os.urandom(4)
    size = len(payload)
    first = (0x80 if fin else 0) | opcode
    if size < 126:
        header = bytes([first, 0x80 | size])
    elif size < 1 << 16:
        header = bytes([first, 0x80 | 126]) + size.to_bytes(2, "big")
    else:
        header = bytes([first, 0x80 | 127]) + size.to_bytes(8, "big")
    return header + mask + bytes(byte ^ mask[i % 4] for i, byte in enumerate(payload))


def reader_of(data: bytes) -> asyncio.StreamReader:
    """A stream holding ``data``; made inside the running loop."""
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    return reader


async def frame_of(data: bytes):
    return await browser_live.read_frame(reader_of(data))


async def message_of(data: bytes, on_ping):
    return await browser_live.read_message(reader_of(data), on_ping)


class OriginTest(unittest.TestCase):
    def test_origins_are_written_as_browsers_send_them(self):
        self.assertEqual(browser_client.origin_of("https://App.Example.com/app/x?y#z"), "https://app.example.com")
        self.assertEqual(browser_client.origin_of("http://127.0.0.1:80/"), "http://127.0.0.1")
        self.assertEqual(browser_client.origin_of("https://h:8443"), "https://h:8443")
        self.assertEqual(browser_client.origin_of("http://[::1]:9/"), "http://[::1]:9")
        for bad in ("ftp://x", "", "nonsense", "http://"):
            self.assertEqual(browser_client.origin_of(bad), "", bad)

    def test_only_a_loopback_host_header_is_taken(self):
        for good in ("127.0.0.1:18766", "localhost:28766", "[::1]:18766", "127.0.0.2", "LOCALHOST"):
            self.assertTrue(browser_live.loopback_host(good), good)
        for bad in ("evil.example:18766", "203.0.113.5:18766", "", "127.0.0.1.evil.example", "[::2]:1"):
            self.assertFalse(browser_live.loopback_host(bad), bad)


class TicketsTest(unittest.TestCase):
    def test_a_ticket_opens_one_connection_from_its_origin_within_its_time(self):
        tickets = Tickets()
        token, expires = tickets.issue(TOPIC, [ORIGIN + "/app/"], 60)
        self.assertAlmostEqual(expires, time.time() + 60, delta=2)
        self.assertEqual(tickets.fresh(), {TOPIC: 1})
        found = tickets.take(token, ORIGIN)
        self.assertEqual(found.topic, TOPIC)
        self.assertEqual(tickets.fresh(), {})
        with self.assertRaisesRegex(Refused, "unknown or spent"):
            tickets.take(token, ORIGIN)  # Reused.

    def test_another_origin_is_refused_and_spends_the_ticket(self):
        tickets = Tickets()
        token, _ = tickets.issue(TOPIC, [ORIGIN], 60)
        for n, origin in enumerate(("https://evil.example", "https://covey.example.evil.example", "null", "", ORIGIN + "/",
                                    "http://covey.example")):
            other, _ = tickets.issue(f"{n:032x}", [ORIGIN], 60)
            with self.assertRaisesRegex(Refused, "origin"):
                tickets.take(other, origin)
        with self.assertRaisesRegex(Refused, "origin"):
            tickets.take(token, ORIGIN + ":443")  # Not as a browser writes an origin (it leaves the default port out).
        with self.assertRaisesRegex(Refused, "unknown or spent"):
            tickets.take(token, ORIGIN)

    def test_an_expired_ticket_is_refused(self):
        tickets = Tickets()
        now = time.monotonic()
        with mock.patch.object(browser_live.time, "monotonic", return_value=now):
            token, _ = tickets.issue(TOPIC, [ORIGIN], 10)
        with mock.patch.object(browser_live.time, "monotonic", return_value=now + 11):
            with self.assertRaisesRegex(Refused, "expired|unknown"):
                tickets.take(token, ORIGIN)

    def test_bad_requests_and_bounds(self):
        tickets = Tickets()
        for topic, origins in (("", [ORIGIN]), (TOPIC, []), (TOPIC, ["ftp://x"]), (TOPIC, [f"https://h{i}" for i in range(9)])):
            with self.assertRaises(ValueError):
                tickets.issue(topic, origins, 60)
        _, expires = tickets.issue(TOPIC, [ORIGIN], 10 ** 6)
        self.assertLessEqual(expires, time.time() + browser_live.TICKET_MAX + 1)
        renewal, _ = tickets.issue(TOPIC, [ORIGIN], 60, renewal=True)
        self.assertEqual(tickets.fresh(), {TOPIC: 1})  # A connection's own ticket is not the Bridge's.
        tickets.revoke(renewal)
        with mock.patch.object(browser_live, "TICKETS_MAX", 3):
            for n in range(5):
                tickets.issue(f"{n:032x}", [ORIGIN], 60)
            self.assertEqual(len(tickets.live), 3)

    def test_the_bridges_new_ticket_takes_the_place_of_its_older_ones(self):
        tickets = Tickets()
        old, _ = tickets.issue(TOPIC, [ORIGIN], 60)
        renewal, _ = tickets.issue(TOPIC, [ORIGIN], 60, renewal=True)
        other, _ = tickets.issue("cd" * 16, [ORIGIN], 60)
        new, _ = tickets.issue(TOPIC, [ORIGIN], 60)
        self.assertEqual(set(tickets.live), {renewal, other, new})  # A page's own reconnect ticket and other topics' stay.
        self.assertEqual(tickets.fresh(), {TOPIC: 1, "cd" * 16: 1})
        with self.assertRaisesRegex(Refused, "unknown"):
            tickets.take(old, ORIGIN)


class HandshakeTest(unittest.TestCase):
    def setUp(self):
        self.tickets = Tickets()
        self.token, _ = self.tickets.issue(TOPIC, [ORIGIN], 60)

    def admit(self, **fields):
        return browser_live.admit(browser_live.parse_head(head(**fields)), self.tickets)

    def test_a_good_handshake_takes_its_ticket(self):
        self.assertEqual(self.admit(path=f"/live?ticket={self.token}").topic, TOPIC)
        self.assertEqual(browser_live.accept_key("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")  # RFC 6455's.

    def test_what_is_refused_before_the_upgrade(self):
        cases = {(404, "no such path"): dict(path=f"/other?ticket={self.token}"),
                 (403, "host"): dict(path=f"/live?ticket={self.token}", host="rebound.example:18766"),
                 (403, "no origin"): dict(path=f"/live?ticket={self.token}", origin=""),
                 (403, "unknown"): dict(path="/live?ticket=nope")}
        for (status, why), fields in cases.items():
            with self.assertRaisesRegex(Refused, why) as caught:
                self.admit(**fields)
            self.assertEqual(caught.exception.status, status)
        with self.assertRaises(Refused) as caught:
            browser_live.admit(browser_live.parse_head(head(path=f"/live?ticket={self.token}").replace(b"Upgrade: websocket", b"Upgrade: h2c")),
                               self.tickets)
        self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(Refused):
            browser_live.parse_head(b"GARBAGE\r\n\r\n")
        with self.assertRaises(Refused):
            browser_live.parse_head(b"GET / HTTP/1.0\r\n\r\n")


class FramesTest(unittest.TestCase):
    def read(self, data):
        return asyncio.run(frame_of(data))

    def test_masked_frames_of_every_size_read_back(self):
        for size in (0, 5, 125, 126, 70000):
            payload = os.urandom(size)
            self.assertEqual(self.read(masked(browser_live.BINARY, payload)), (True, browser_live.BINARY, payload))

    def test_what_a_client_may_not_send(self):
        with self.assertRaisesRegex(browser_live.ProtocolError, "masked"):
            self.read(browser_live.encode(browser_live.TEXT, b"hi"))  # A server's (unmasked) frame.
        with self.assertRaisesRegex(browser_live.ProtocolError, "too big"):
            self.read(bytes([0x82, 0xFF]) + (browser_live.MESSAGE_MAX + 1).to_bytes(8, "big"))
        with self.assertRaisesRegex(browser_live.ProtocolError, "reserved"):
            self.read(bytes([0xC1, 0x80]) + b"\0\0\0\0")

    def test_a_message_in_pieces_with_a_ping_between(self):
        pings = []

        async def pong(payload):
            pings.append(payload)

        data = masked(browser_live.TEXT, b"hel", fin=False) + masked(browser_live.PING, b"p") + masked(0, b"lo")
        kind, payload = asyncio.run(message_of(data, pong))
        self.assertEqual((kind, payload, pings), (browser_live.TEXT, b"hello", [b"p"]))

    def test_server_frames_encode_their_length(self):
        for size in (3, 300, 70000):
            frame = browser_live.encode(browser_live.BINARY, b"x" * size)
            self.assertEqual(frame[0], 0x82)
            self.assertFalse(frame[1] & 0x80)  # Never masked.


class FakeCdp:
    def __init__(self):
        self.acked, self.handlers = [], {}

    def on(self, name, handler):
        self.handlers[name] = handler

    async def send(self, method, params=None):
        if method == "Page.screencastFrameAck":
            self.acked.append(params["sessionId"])

    async def detach(self):
        pass


class ScreencastTest(unittest.TestCase):
    def test_two_frames_on_the_way_at_most_and_the_newest_waits(self):
        async def scenario():
            cdp, sent = FakeCdp(), []
            cast = browser_live.Screencast(None, None, lambda seq, data, meta: sent.append((seq, data)))
            cast.cdp = cdp
            frame = lambda n: {"sessionId": n, "data": f"jpeg{n}", "metadata": {}}  # noqa: E731
            cast.on_frame(frame(1))
            await asyncio.sleep(0)
            self.assertEqual((sent, cdp.acked), ([(1, "jpeg1")], [1]))  # Room for one more: Chromium asked for it.
            cast.on_frame(frame(2))
            await asyncio.sleep(0)
            self.assertEqual(len(sent), 2)
            self.assertEqual(cdp.acked, [1])  # Two on the way: Chromium is not asked for more.
            cast.on_frame(frame(3))  # Chromium's own one more: it waits ...
            cast.on_frame(frame(4))  # ... and a newer one takes its place.
            await asyncio.sleep(0)
            self.assertEqual(len(sent), 2)
            await cast.ack(1)
            await asyncio.sleep(0)
            self.assertEqual(sent[-1], (3, "jpeg4"))  # The newest, numbered on.
            self.assertEqual(cdp.acked, [1])  # Still two on the way.
            await cast.ack(2)
            await cast.ack(3)
            await asyncio.sleep(0)
            self.assertEqual(cdp.acked, [1, 2, 3, 4])
            self.assertEqual(len(cast.unacked), 0)
            await cast.stop()
            cast.on_frame(frame(5))  # Late, after the stop: not the client's.
            self.assertEqual(len(sent), 3)

        asyncio.run(scenario())

    def test_a_next_pages_frames_go_on_numbering(self):
        async def scenario():
            sent = []
            cast = browser_live.Screencast(None, None, lambda seq, data, meta: sent.append(seq), first=41)
            cast.cdp = FakeCdp()
            cast.on_frame({"sessionId": 1, "data": "x"})
            await cast.ack(1)  # A late ack of the page before's first frame acks nothing here.
            self.assertEqual((sent, cast.unacked), ([42], {42}))

        asyncio.run(scenario())


class FakeHost:
    def __init__(self):
        self.sessions, self.context, self.changes = {}, None, asyncio.Condition()

    async def changed(self):
        async with self.changes:
            self.changes.notify_all()


class FakeService:
    def __init__(self):
        self.host = FakeHost()
        self.asked = []

    async def human(self, topic, action, fields):
        self.asked.append((topic, action, fields))
        return {"ok": False, "code": "no_page", "error": "这个话题没有打开的网页"}


class ServerTest(unittest.TestCase):
    """The server on a real socket on 127.0.0.1, with no browser behind it."""

    def test_a_connection_with_a_ticket_and_the_refusals(self):
        async def scenario():
            service, logs = FakeService(), []
            server = browser_live.LiveServer(service, logs.append)
            self.assertTrue(await server.start(0))
            port = server.port
            self.assertEqual(server.server.sockets[0].getsockname()[0], "127.0.0.1")
            token, _ = server.tickets.issue(TOPIC, [ORIGIN], 60)

            async def raw(data):
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                writer.write(data)
                await writer.drain()
                return reader, writer, (await reader.readuntil(b"\r\n\r\n")).decode()

            reader, writer, answer = await raw(head(path=f"/live?ticket={token}", host=f"127.0.0.1:{port}"))
            self.assertIn("101 Switching Protocols", answer)
            self.assertIn("Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=", answer)
            said = []
            while len(said) < 3:
                _, kind, payload = await asyncio.wait_for(browser_live_frame(reader), 5)
                said.append(json.loads(payload))
            self.assertEqual([one["t"] for one in said], ["ready", "ticket", "state"])
            self.assertEqual(said[2]["page"], False)
            renewal = said[1]["ticket"]
            writer.write(masked(browser_live.TEXT, json.dumps({"t": "takeover", "id": 7}).encode()))
            writer.write(masked(browser_live.TEXT, json.dumps({"t": "eval", "id": 8}).encode()))
            await writer.drain()
            done = []
            while len(done) < 2:
                _, kind, payload = await asyncio.wait_for(browser_live_frame(reader), 5)
                message = json.loads(payload)
                if message["t"] == "done":
                    done.append(message)
            self.assertEqual([(one["id"], one["ok"]) for one in done], [(7, False), (8, False)])
            self.assertIn("没有这个命令", done[1]["error"])
            self.assertEqual(service.asked, [(TOPIC, "takeover", {})])
            self.assertEqual(server.view()["viewers"], {TOPIC: 1})

            _, refused_writer, answer = await raw(head(path=f"/live?ticket={token}", host=f"127.0.0.1:{port}"))
            self.assertIn("403", answer)  # The same ticket again.
            refused_writer.close()
            stolen, _ = server.tickets.issue(TOPIC, [ORIGIN], 60, renewal=True)
            _, other_writer, answer = await raw(head(path=f"/live?ticket={stolen}", host=f"127.0.0.1:{port}",
                                                     origin="https://evil.example"))
            self.assertIn("403", answer)
            other_writer.close()
            _, hello_writer, answer = await raw(f"GET /hello HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: {ORIGIN}\r\n\r\n".encode())
            self.assertIn("200 OK", answer)
            self.assertIn(f"Access-Control-Allow-Origin: {ORIGIN}", answer)
            hello_writer.close()
            _, hello_writer, answer = await raw(f"GET /hello HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nOrigin: https://evil.example\r\n\r\n".encode())
            self.assertNotIn("Access-Control-Allow-Origin", answer)
            hello_writer.close()

            writer.write(masked(browser_live.CLOSE, (1000).to_bytes(2, "big")))
            await writer.drain()
            for _ in range(50):
                if not server.open:
                    break
                await asyncio.sleep(0.05)
            self.assertEqual(server.open, set())
            self.assertIn(renewal, server.tickets.live)  # The page comes back with it after its link dropped.
            writer.close()
            await server.close()
            self.assertTrue(any("refused 403" in line for line in logs))

        asyncio.run(scenario())

    def test_a_silent_peer_is_closed_and_a_head_too_long_is_dropped(self):
        async def scenario():
            server = browser_live.LiveServer(FakeService(), lambda line: None)
            self.assertTrue(await server.start(0))
            token, _ = server.tickets.issue(TOPIC, [ORIGIN], 60)
            with mock.patch.object(browser_live, "QUIET_MAX", 0.5), mock.patch.object(browser_live, "PING_EVERY", 60):
                reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
                writer.write(head(path=f"/live?ticket={token}", host=f"127.0.0.1:{server.port}"))
                await reader.readuntil(b"\r\n\r\n")
                kinds = []
                while True:  # Nothing sent back, not even a pong: closed for it.
                    _, kind, payload = await asyncio.wait_for(browser_live_frame(reader), 5)
                    kinds.append(kind)
                    if kind == browser_live.CLOSE:
                        self.assertEqual(int.from_bytes(payload[:2], "big"), 1001)
                        break
                writer.close()
            reader, writer = await asyncio.open_connection("127.0.0.1", server.port)
            writer.write(b"GET /live HTTP/1.1\r\nX: " + b"a" * (browser_live.HEAD_MAX + 100))
            await writer.drain()
            self.assertEqual(await asyncio.wait_for(reader.read(), 5), b"")  # No answer: dropped.
            writer.close()
            await server.close()

        asyncio.run(scenario())

    def test_a_port_in_use_is_said_not_raised(self):
        async def scenario():
            first = browser_live.LiveServer(FakeService(), lambda line: None)
            self.assertTrue(await first.start(0))
            second = browser_live.LiveServer(FakeService(), lambda line: None)
            self.assertFalse(await second.start(first.port))
            self.assertIn("Error", second.error)
            self.assertEqual(second.view()["on"], False)
            await first.close()

        asyncio.run(scenario())

    def test_the_port_comes_from_the_environment(self):
        self.assertEqual(browser_live.port_of({}), browser_live.PORT)
        self.assertEqual(browser_live.port_of({"COVEY_BROWSER_LIVE_PORT": "0"}), 0)
        self.assertEqual(browser_live.port_of({"COVEY_BROWSER_LIVE_PORT": "19000"}), 19000)
        self.assertEqual(browser_live.port_of({"COVEY_BROWSER_LIVE_PORT": "99999"}), browser_live.PORT)


async def browser_live_frame(reader):
    """One server frame (unmasked)."""
    first, second = await reader.readexactly(2)
    size = second & 0x7F
    if size == 126:
        size = int.from_bytes(await reader.readexactly(2), "big")
    elif size == 127:
        size = int.from_bytes(await reader.readexactly(8), "big")
    return bool(first & 0x80), first & 0x0F, await reader.readexactly(size)


# The Bridge's side ---------------------------------------------------------------------------------------------------------


class FakeClient:
    def __init__(self):
        self.images = []

    def request(self, method, path, body):
        self.images.append(body)
        return {"ok": True}

    @contextlib.contextmanager
    def media(self):
        yield

    def settings(self):
        return web_sync.Config(base_url="http://127.0.0.1:18650", key="k")


class FakeSync:
    def __init__(self, state_dir, contract=94):
        self.runtime = mock.Mock(log=mock.Mock())
        self.env = mock.Mock(state_dir=str(state_dir))
        self.client = FakeClient()
        self.contract, self.items, self.sent, self.backlog_lock = contract, [], {}, threading.Lock()
        self.ver_clock = mock.Mock(next=mock.Mock(side_effect=range(1, 10 ** 6)))

    def page_says(self, version):
        return self.contract >= version

    def upsert(self, body):
        self.items.extend(body["items"])

    def mark_sent(self, items):
        for each in items:
            self.sent[(each["type"], each["key"])] = each["rev"]

    @staticmethod
    def why(exc):
        return str(exc)


VIEW = {"event": "pages", "live": {"port": 18766, "on": True, "viewers": {TOPIC: 1}, "tickets": {}},
        "pages": [{"topic": "ef" * 16, "url": "https://b.example/", "pages": 1, "drive": {"state": "free", "requests": []}},
                  {"topic": "cd" * 16, "url": "", "pages": 0, "drive": {"state": "free", "requests": []}},
                  {"topic": TOPIC, "url": "https://a.example/", "title": "登录", "pages": 1, "drive": {
            "state": "harness", "warned": False, "returns_in": None,
            "requests": [{"id": "ab12cd34", "kind": "handoff", "reason": "扫码登录", "age": 3, "decision": ""}]}}]}


def own_topics(state_dir, *topics):
    """Topics of the state directory ``state_dir`` (their topic.json), as the Bridge's own."""
    for topic in topics:
        path = topic_file(Path(state_dir), topic)
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, {"chat_id": "oc_1"})


class WebBrowserTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        own_topics(tmp.name, TOPIC, "cd" * 16)  # "ef"*16 is another bot's on the same data home; "cd"*16 has no page now.
        self.sync = FakeSync(tmp.name)
        self.browser = web_browser.WebBrowser(self.sync, home=Path("/absolute/web-browser"))

    def test_the_four_words_of_who_drives(self):
        self.assertEqual(web_browser.control_of({"state": "free", "requests": []}), "watching")
        self.assertEqual(web_browser.control_of({"state": "harness", "requests": []}), "agent")
        self.assertEqual(web_browser.control_of({"state": "harness", "requests": [{"id": "a"}]}), "need_human")
        self.assertEqual(web_browser.control_of({"state": "free", "requests": [{"id": "a"}]}), "need_human")
        self.assertEqual(web_browser.control_of({"state": "human", "requests": [{"id": "a"}]}), "human")
        self.assertEqual(set(web_browser.CONTROLS), {"watching", "agent", "need_human", "human"})

    def test_nothing_is_pushed_without_a_service_ever(self):
        self.assertIsNone(self.browser.data())
        self.assertEqual(self.browser.push(), 0)
        self.browser.set_view(VIEW)
        self.browser.set_view(None)
        self.assertEqual(self.browser.data(), {"on": False, "sessions": [], "live": None})  # It was there once.

    def test_the_item_says_the_pages_their_ticket_and_frame(self):
        self.browser.set_view(VIEW)
        self.browser.tickets[TOPIC] = ("t" * 32, time.time() + 200)
        self.browser.frames[TOPIC] = {"image_id": "f" * 32, "w": 1280, "h": 800, "at": 1.0}
        with mock.patch.object(web_sync, "page_url", return_value="https://covey.example/app"):
            data = self.browser.data()
        self.assertEqual([one["topic_key"] for one in data["sessions"]], [TOPIC])  # Only this Bridge's, only with a page.
        session = data["sessions"][0]
        self.assertEqual(session["control"], "need_human")
        self.assertEqual(session["request"], {"id": "ab12cd34", "kind": "handoff", "reason": "扫码登录"})
        self.assertNotIn("age", session["request"])  # Not a change every second.
        self.assertEqual((session["ticket"], session["viewers"], session["frame"]["image_id"]), ("t" * 32, 1, "f" * 32))
        self.assertEqual(data["live"]["ssh"], f"ssh -N -L 18766:127.0.0.1:18766 {self.browser.host}")
        self.assertEqual(data["live"]["origins"], ["https://covey.example", "http://127.0.0.1:18650"])
        self.assertEqual(self.browser.push(), 1)
        self.assertEqual(self.browser.push(), 0)  # Unchanged: not again.
        self.assertEqual(self.sync.items[0]["type"], "settings")
        self.assertEqual(self.sync.items[0]["key"], "browser")

    def test_a_ticket_is_asked_again_once_spent_or_near_its_end(self):
        self.browser.set_view(VIEW)
        calls = []

        def call(home, request, timeout=60, on_line=None):
            calls.append(request)
            return {"ok": True, "ticket": f"t{len(calls)}", "expires_at": time.time() + 300, "port": 18766}

        with mock.patch.object(browser_client, "call", side_effect=call), \
                mock.patch.object(web_sync, "page_url", return_value="https://covey.example/app"):
            self.browser.tickets_due()  # None yet.
            self.assertEqual([one["topic"] for one in calls], [TOPIC])  # Not another bot's, not one without a page.
            self.assertEqual(calls[-1]["origins"], ["https://covey.example", "http://127.0.0.1:18650"])
            self.browser.view = {**VIEW, "live": {**VIEW["live"], "tickets": {TOPIC: 1}}}
            self.browser.tickets_due()  # Unspent, far from its end: kept.
            self.assertEqual(len(calls), 1)
            self.browser.view = VIEW  # Spent (no unspent one of the Bridge's).
            self.browser.tickets_due()
            self.assertEqual(len(calls), 2)
            self.browser.view = {**VIEW, "live": {**VIEW["live"], "tickets": {TOPIC: 1}}}
            self.browser.tickets[TOPIC] = ("t2", time.time() + 30)
            self.browser.tickets_due()  # Near its end.
            self.assertEqual(len(calls), 3)
            self.browser.view = {**VIEW, "live": {**VIEW["live"], "on": False}}
            self.browser.tickets_due()
            self.assertEqual(len(calls), 3)  # No channel: no ticket.

    def test_operations_go_to_the_service_checked(self):
        sent = []
        with mock.patch.object(browser_client, "call", side_effect=lambda home, request, timeout=60: sent.append(request) or {"ok": True}):
            self.assertEqual(self.browser.op(TOPIC, {"action": "watch"}), "看进度中")
            self.assertTrue(self.browser.leased(TOPIC))
            self.assertEqual(sent, [])  # Nothing for the service: the Bridge's own lease.
            self.browser.op(TOPIC, {"action": "input", "takeover": True, "events": [{"type": "click", "x": 1, "y": 2}]})
            self.browser.op(TOPIC, {"action": "release", "note": "好了"})
            self.browser.op(TOPIC, {"action": "answer", "request": "ab12cd34", "decision": "approve"})
        self.assertEqual([(one["action"], one.get("takeover"), one.get("note")) for one in sent],
                         [("input", True, None), ("release", None, "好了"), ("answer", None, "")])
        for bad in ({"action": "eval"}, {"action": "input", "events": [{"type": "eval"}]}, {"action": "input", "events": []},
                    {"action": "release", "note": "x" * 501}, {"action": "answer", "request": "../x", "decision": "approve"},
                    {"action": "answer", "request": "ab12cd34", "decision": "maybe"}, {"action": "watch", "extra": 1}):
            with self.assertRaises(ValueError, msg=str(bad)):
                self.browser.op(TOPIC, bad)
        with mock.patch.object(browser_client, "call", return_value={"ok": False, "error": "先接手这个页面再操作"}):
            with self.assertRaisesRegex(ValueError, "先接手"):
                self.browser.op(TOPIC, {"action": "input", "events": [{"type": "text", "text": "字"}]})
        with mock.patch.object(browser_client, "call", side_effect=browser_client.Unreachable("no")):
            with self.assertRaisesRegex(ValueError, "没在运行"):
                self.browser.op(TOPIC, {"action": "takeover"})

    def test_a_frame_goes_up_as_a_short_lived_image(self):
        jpeg = b"\xff\xd8\xff" + os.urandom(64)
        self.browser.put_frame(TOPIC, {"frame": 3, "data": base64.b64encode(jpeg).decode(),
                                       "meta": {"deviceWidth": 1280, "deviceHeight": 800}})
        sent = self.sync.client.images[0]
        self.assertEqual((sent["v"], sent["mime"], sent["w"], sent["h"]), ("thumb", "image/jpeg", 1280, 800))
        self.assertEqual(sent["id"], hashlib.sha256(jpeg).hexdigest()[:32])
        self.assertLessEqual(sent["expires_at"], time.time() + web_browser.FRAME_KEEP + 1)
        self.assertEqual(self.browser.frames[TOPIC]["image_id"], sent["id"])

    def test_a_watched_topic_whose_frames_did_not_come_waits_before_a_next_read(self):
        self.browser.set_view(VIEW)
        self.browser.leases[TOPIC] = time.monotonic() + 60
        started = []
        with mock.patch.object(web_browser.threading, "Thread") as thread:
            thread.return_value.start.side_effect = lambda: started.append(1)
            self.browser.cast()
            self.assertEqual(len(started), 1)
            self.browser.casting[TOPIC] = mock.Mock(is_alive=lambda: False)
            self.browser.cast_failed[TOPIC] = time.monotonic()
            self.browser.cast()
            self.assertEqual(len(started), 1)  # Not at once again.
            self.browser.cast_failed[TOPIC] = time.monotonic() - web_browser.CAST_AGAIN - 1
            self.browser.cast()
            self.assertEqual(len(started), 2)

    def test_an_older_page_gets_nothing(self):
        browser = web_browser.WebBrowser(FakeSync("/absolute/state", contract=93), home=Path("/absolute/web-browser"))
        stop = threading.Event()
        with mock.patch.object(browser_client, "connect") as connect, mock.patch.object(web_browser, "IDLE", 0.05):
            thread = threading.Thread(target=browser.run, args=(stop,), daemon=True)
            thread.start()
            time.sleep(0.3)
            stop.set()
            browser.moved.set()
            thread.join(2)
        connect.assert_not_called()


class OpsTest(unittest.TestCase):
    def ops(self):
        ops = web_ops.Ops.__new__(web_ops.Ops)
        ops.browser = mock.Mock(op=mock.Mock(return_value="送到了"))
        ops.topic = mock.Mock()
        return ops

    def test_browser_op_on_the_owners_topic_only(self):
        ops = self.ops()
        self.assertEqual(ops.browser_op(Path("/absolute/state"), "chat", {"topic_key": TOPIC}, {"action": "takeover"}), "送到了")
        ops.topic.assert_called_once_with(Path("/absolute/state"), "chat", TOPIC)
        ops.browser.op.assert_called_once_with(TOPIC, {"action": "takeover"})
        for row in ({"topic_key": ""}, {"topic_key": "../x"}, {"topic_key": TOPIC, "project_key": "p1"}):
            with self.assertRaises(ValueError):
                ops.browser_op(Path("/absolute/state"), "chat", row, {"action": "takeover"})
        ops.browser = None
        with self.assertRaisesRegex(ValueError, "没有网页签"):
            ops.browser_op(Path("/absolute/state"), "chat", {"topic_key": TOPIC}, {"action": "takeover"})

    def test_the_kind_is_known_on_both_sides(self):
        self.assertIn("browser_op", web_sync.KINDS)
        self.assertIn("browser", web_sync.SETTINGS_KEYS)
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, web_sync.BROWSER_FROM)


# 请人接手提醒 ---------------------------------------------------------------------------------------------------------------


class WaitsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name) / "web-browser"
        self.state = browser_client.service_dir(self.home) / browser_waits.STATE
        self.state.parent.mkdir(parents=True)
        self.images = mock.Mock()
        self.waiting = []
        self.job = mock.Mock(topic_id=TOPIC, job_id=5, message_id="m1", chat_id="oc_1")
        self.waits = browser_waits.BrowserWaits(mock.Mock(), self.job, images=self.images, log=mock.Mock(),
                                                waiting=self.waiting.append, home=self.home)

    def write(self, requests):
        write_json(self.state, {"at": time.time(), "pages": [
            {"topic": TOPIC, "drive": {"state": "harness", "requests": [{"age": 1, **one} for one in requests]}},
            {"topic": "cd" * 16, "drive": {"requests": [{"id": "zz", "kind": "handoff", "age": 1}]}}]})
        os.utime(self.state, ns=(time.time_ns(), time.time_ns()))

    def look(self):
        with mock.patch.object(browser_waits.background, "start", side_effect=lambda kind, target, *args: target(*args)):
            self.waits.check()

    def test_a_request_is_told_once_with_the_picture_and_the_link(self):
        jpeg = b"\xff\xd8\xff" + b"x" * 32
        self.write([{"id": "ab12cd34", "kind": "handoff", "reason": "扫码登录"}])
        with mock.patch.object(browser_client, "call", return_value={"ok": True, "data": base64.b64encode(jpeg).decode()}) as call, \
                mock.patch.object(web_sync, "page_url", return_value="https://covey.example/app"):
            self.look()
            self.look()  # The same file: not read again.
            self.write([{"id": "ab12cd34", "kind": "handoff", "reason": "扫码登录"}])
            self.look()  # Read again, the same request: not told again.
        self.assertEqual(call.call_args.args[1], {"cmd": "snap", "topic": TOPIC})
        self.images.send.assert_called_once()
        path, note, urgent, mark = self.images.send.call_args.args
        self.assertEqual(Path(path).read_bytes(), jpeg)
        self.assertEqual(oct(Path(path).stat().st_mode & 0o777), "0o600")
        self.assertIn(f"请你接手网页：扫码登录（[到网页签里处理 ›](https://covey.example/app/topics/{TOPIC}?tab=browser)）", note)
        self.assertEqual((urgent, mark), (True, "browser-ab12cd34"))
        self.assertEqual(self.waiting, [True])
        self.write([])
        self.look()
        self.assertEqual(self.waiting, [True, False])

    def test_a_request_an_earlier_turn_left_waiting_is_not_told_again(self):
        self.write([{"id": "old1", "kind": "handoff", "reason": "扫码登录", "age": 600}])
        with mock.patch.object(browser_client, "call") as call:
            self.look()
        call.assert_not_called()
        self.images.send.assert_not_called()
        self.assertEqual(self.waiting, [True])  # It still waits: the card says 等你.

    def test_only_a_turn_that_carries_the_browser_tools(self):
        from covey.core.harness import CONSULT, LEAD, READ, TOOL_LIMIT
        ctx = lambda **change: mock.Mock(**{"topic_id": TOPIC, "device": "", "options": {}, **change})  # noqa: E731
        self.assertTrue(browser_client.takes_tools(ctx()))
        for change in ({"device": "dev1"}, {"topic_id": ""}, {"options": {TOOL_LIMIT: READ}}, {"options": {TOOL_LIMIT: CONSULT}},
                       {"options": {TOOL_LIMIT: LEAD}}):
            self.assertFalse(browser_client.takes_tools(ctx(**change)), change)

    def test_without_a_picture_the_line_goes_alone_and_a_confirm_says_so(self):
        self.write([{"id": "ef56", "kind": "confirm", "reason": "点击提交按钮『提交』"}])
        with mock.patch.object(browser_client, "call", side_effect=browser_client.Unreachable("gone")), \
                mock.patch.object(web_sync, "page_url", return_value=""):
            self.look()
        self.images.send.assert_not_called()
        text = self.images.messenger.send_message.call_args.args[2]
        self.assertIn("网页上要你确认：点击提交按钮『提交』", text)
        self.assertIn("网页工作台没配", text)

    def test_no_service_no_wait(self):
        self.write([{"id": "ab12cd34", "kind": "handoff", "reason": "扫码登录"}])
        with mock.patch.object(browser_client, "call", return_value={"ok": False}):
            self.look()
        self.state.unlink()
        self.look()
        self.assertEqual(self.waiting, [True, False])

    def test_the_web_tab_link(self):
        with mock.patch.object(web_sync, "page_url", return_value="https://covey.example/app/"):
            self.assertEqual(web_links.browser_url(TOPIC), f"https://covey.example/app/topics/{TOPIC}?tab=browser")
            self.assertEqual(web_links.browser_url(""), "")
        with mock.patch.object(web_sync, "page_url", return_value=""):
            self.assertEqual(web_links.browser_url(TOPIC), "")


if __name__ == "__main__":
    unittest.main()
