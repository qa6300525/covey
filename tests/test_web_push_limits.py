"""网页工作台同步的上限与节流 (app/web/web_push_client.py, core/web_sync.py, data contract v44): a page that says what it takes (``limits`` in
its answers) gets batches of up to 5 MB and images of up to 3 MB, a page that says nothing gets 1 MB and 700 KB as before, another page
starts from nothing again; requests to an https:// page go through one token bucket for all the threads of a client (6 a second, 4 at
once; urgent requests wait 2 s at most, background requests wait out cooldown/refill without overdrawing) and a 429 holds them all back
for Retry-After (bounded) or 1.5 s; a self-hosted page on loopback (http://) is not paced."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
import http.client
import json
import os
import random
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.web import web_images
from covey.app.web import web_sync as app_web
from covey.app.web.web_push_client import (CONTROL_BURST, CONTROL_RATE, MAX_RETRY_AFTER, MEDIA_RATE, RATE, Client, Gate,
                                            SmoothPacer, WebError, parse_retry_after)
from covey.core import http_upstream, web_sync
from covey.core.serving import LoopbackServer
from covey.core.state import write_json

try:
    from PIL import Image
except ImportError:  # pragma: no cover - depends on the machine
    Image = None

from test_web_sync import T0, TOPIC, WebCase

MB8 = 8 * 1024 * 1024
NEW = {"body_bytes": MB8, "image_bytes": 7 * 1024 * 1024, "store": "file", "heap_limit_mb": 704, "rss_mb": 180, "mem_limit_mb": 1024}


class FakeClock:
    """A clock that moves only when slept on."""

    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


FAST = 50_000_000  # Bytes a second of a way to the page fast enough that only the page's limits count.


class LimitsTest(unittest.TestCase):
    def test_a_page_that_says_nothing_gets_what_it_got_before(self):
        for answer in ({}, {"ok": True}, {"limits": None}, {"limits": "8mb"}, {"limits": {"body_bytes": "8mb"}},
                       {"limits": {"body_bytes": True}}, {"limits": {"body_bytes": 0}}, {"limits": {"image_bytes": MB8}}):
            limits = web_sync.limits_of(answer)
            self.assertIsNone(limits, answer)
            self.assertEqual((web_sync.batch_bytes(limits), web_sync.image_bytes(limits)), (1_000_000, 700_000))

    def test_the_batch_is_six_tenths_of_the_body_limit_and_five_mb_at_most(self):
        self.assertEqual(web_sync.batch_bytes(web_sync.limits_of({"limits": {"body_bytes": MB8}}), FAST), 5_000_000)
        self.assertEqual(web_sync.batch_bytes({"body_bytes": 4_000_000}, FAST), 2_400_000)
        self.assertEqual(web_sync.batch_bytes({"body_bytes": 1024 * 1024}, FAST), 1_000_000)  # A page left at the old 1 MB: as before.
        self.assertEqual(web_sync.batch_bytes({"body_bytes": 64 * 1024 * 1024}, FAST), 5_000_000)

    def test_an_image_is_what_the_page_takes_less_a_margin_and_three_mb_at_most(self):
        self.assertEqual(web_sync.image_bytes({"body_bytes": MB8, "image_bytes": 2_000_000}, FAST), 2_000_000 - 65_536)
        self.assertEqual(web_sync.image_bytes(NEW, FAST), 3_000_000)
        self.assertEqual(web_sync.image_bytes({"body_bytes": MB8, "image_bytes": 760 * 1024}, FAST), 700_000)  # What an older page takes.
        self.assertEqual(web_sync.image_bytes({"body_bytes": MB8}, FAST), 700_000)

    def test_the_way_to_the_page_bounds_a_batch_and_an_image_by_a_few_seconds_of_it(self):
        """T876: through the dev machine's proxy (0.1 MB/s) a 5 MB batch took 52 s and the quick look took it for stuck."""
        self.assertEqual((web_sync.batch_bytes(NEW), web_sync.image_bytes(NEW)), (1_000_000, 700_000), "not measured yet: the old sizes")
        self.assertEqual((web_sync.batch_bytes(NEW, 100_000), web_sync.image_bytes(NEW, 100_000)), (400_000, 800_000))
        self.assertEqual((web_sync.batch_bytes(NEW, 10_000), web_sync.image_bytes(NEW, 10_000)), (250_000, 700_000), "never under the floor")
        self.assertEqual((web_sync.batch_bytes(NEW, 5_000_000), web_sync.image_bytes(NEW, 5_000_000)), (5_000_000, 3_000_000))
        self.assertEqual(web_sync.batch_bytes(None, 10_000), 250_000)
        self.assertEqual(web_sync.batch_bytes(None, FAST), 1_000_000, "an older page: never over its 1 MB")

    def test_batches_are_cut_at_the_limit_given(self):
        items = [web_sync.item("turn", str(n), {"body": "y" * 400_000}) for n in range(12)]
        self.assertEqual([len(batch) for batch in web_sync.batches(items)], [2] * 6)
        self.assertEqual([len(batch) for batch in web_sync.batches(items, 5_000_000)], [12])
        for batch in web_sync.batches(items, 2_400_000):
            self.assertLessEqual(len(json.dumps({"items": batch, "deleted": []}, ensure_ascii=False).encode()), 2_400_000 + 100)


class GateTest(unittest.TestCase):
    def gate(self, **kw):
        clock = FakeClock()
        return Gate(clock=clock, sleep=clock.sleep, **kw), clock

    def test_a_burst_goes_at_once_and_the_rest_at_the_rate(self):
        gate, clock = self.gate(reserve=0)
        waits = [gate.take() for _ in range(4)]
        self.assertEqual(waits, [0.0] * 4)
        began = clock.now
        for _ in range(12):
            gate.take()
        self.assertAlmostEqual(clock.now - began, 12 / 6, places=6)  # 6 a second after the initial burst of 4.

    def test_an_urgent_request_waits_two_seconds_at_most_and_then_goes(self):
        gate, clock = self.gate(rate=0.01, burst=1)
        self.assertEqual(gate.take(urgent=True), 0.0)
        self.assertAlmostEqual(gate.take(urgent=True), 2.0)
        self.assertLessEqual(max(clock.slept), 2.0)
        self.assertGreaterEqual(gate.tokens, -gate.burst)  # Going anyway leaves a debt of a burst at most.
        for _ in range(5):
            gate.take(urgent=True)
        self.assertGreaterEqual(gate.tokens, -gate.burst)

    def test_background_request_never_overdraws_during_cooldown_or_empty_bucket(self):
        # 1) Active cooldown longer than WAIT_MOST: non-urgent traffic waits until cooldown ends + 1 real token refills.
        gate, clock = self.gate()
        gate.cool(3.0)
        began = clock.now
        waited = gate.take(most=2.0, urgent=False)
        self.assertAlmostEqual(waited, 3.0 + 1 / 6, places=6)
        self.assertAlmostEqual(clock.now - began, 3.0 + 1 / 6, places=6)
        self.assertGreaterEqual(gate.tokens, 0.0)

        # 2) Empty slow bucket: non-urgent traffic waits past WAIT_MOST for a real token rather than going negative.
        slow, slow_clock = self.gate(rate=0.25, burst=4.0, reserve=2.0)
        for _ in range(4):
            self.assertEqual(slow.take(urgent=True), 0.0)
        began = slow_clock.now
        waited = slow.take(most=2.0, urgent=False)
        self.assertAlmostEqual(waited, 4.0, places=6)
        self.assertAlmostEqual(slow_clock.now - began, 4.0, places=6)
        self.assertGreaterEqual(slow.tokens, 0.0)

    def test_a_429_holds_every_request_back_a_moment_then_they_go_from_no_tokens(self):
        gate, clock = self.gate(reserve=0)
        gate.take()
        gate.cool()
        began = clock.now
        gate.take()
        self.assertGreaterEqual(clock.now - began, 1.5)
        self.assertLess(clock.now - began, 1.5 + 2 / 6)
        again = clock.now
        gate.take()
        self.assertAlmostEqual(clock.now - again, 1 / 6, places=6)  # No burst saved up while cooling.

    def test_the_background_leaves_tokens_for_the_owners_operations(self):
        """A background burst leaves RESERVE tokens untouched so urgent clicks get immediate tokens."""
        gate, clock = self.gate()
        self.assertEqual([gate.take() for _ in range(2)], [0.0] * 2)  # BURST (4) less RESERVE (2) at once.
        self.assertEqual([gate.take(urgent=True) for _ in range(2)], [0.0, 0.0])  # The reserve is the urgent ones'.
        began = clock.now
        gate.take()
        self.assertGreater(clock.now - began, 0)  # The background waits until the reserve is back.
        self.assertAlmostEqual(gate.tokens, 2.0, places=6)  # It took one once three were there: the reserve stayed.
        self.assertEqual(gate.take(urgent=True), 0.0)

    def test_a_client_marks_its_thread_urgent_inside_its_block(self):
        gate, clock = self.gate()
        taken = []
        gate.take = lambda most=2.0, urgent=False: taken.append(urgent) or 0.0
        client = Client(gate=gate)
        client.config, client.loaded = web_sync.Config("https://page.example/openapi", "k"), time.monotonic()
        client.kept = mock.Mock(send=lambda *args: (200, b"{}"))
        client.request("POST", "/sync/upsert", {"items": []})
        with client.urgent():
            client.request("POST", "/sync/upsert", {"items": []})
        client.request("POST", "/sync/upsert", {"items": []})
        self.assertEqual(taken, [False, True, False])

    def test_threads_share_one_bucket(self):
        gate = Gate(rate=100.0, burst=1.0)
        began = time.monotonic()
        threads = [threading.Thread(target=lambda: [gate.take() for _ in range(5)]) for _ in range(4)]
        for each in threads:
            each.start()
        for each in threads:
            each.join(10)
        self.assertGreaterEqual(time.monotonic() - began, 19 / 100 - 0.01)  # 20 requests, one at once, 100 a second.

    def test_smooth_pacer_spaces_concurrent_bursts_without_delaying_single_call(self):
        clock = FakeClock()
        pacer = SmoothPacer(0.15)
        with mock.patch("covey.app.web.web_push_client.time.monotonic", side_effect=clock), \
                mock.patch("covey.app.web.web_push_client.time.sleep", side_effect=clock.sleep):
            self.assertEqual(pacer.wait(), 0.0)
            waits = [pacer.wait() for _ in range(3)]
        self.assertEqual(len(waits), 3)
        self.assertAlmostEqual(sum(waits), 0.45, places=6)
        self.assertAlmostEqual(clock.now - 100.0, 0.45, places=6)


class Kept:
    """KeepAlive's place: hands out the answers given, records what was sent."""

    def __init__(self, *answers):
        self.answers, self.sent = list(answers), []

    def send(self, method, url, body, headers, timeout):
        self.sent.append((method, url))
        if not self.answers:
            raise OSError("timed out")  # Nothing answers.
        return self.answers.pop(0)


class Recorder:
    """A Gate that records what it was asked."""

    def __init__(self):
        self.calls = []
        self.cooled = []

    def take(self, most=2.0):
        self.calls.append("take")
        return 0.0

    def try_take(self):  # The inbox and the ack (Client.take_control): a token of the shared bucket at once.
        self.calls.append("take")
        return True

    def cool(self, seconds=1.5):
        self.calls.append("cool")
        self.cooled.append(seconds)


class ClientTest(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        folder = Path(self.dir.name)
        self.key = folder / "key.txt"
        self.key.write_text("fake-key\n")
        self.config = folder / "web.json"
        self.write("https://page-one.example/openapi")
        patch = mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(self.config)})
        patch.start()
        self.addCleanup(patch.stop)
        self.gate = Recorder()
        self.client = Client(gate=self.gate)

    def write(self, base):
        write_json(self.config, {"base_url": base, "key_file": str(self.key)})

    def answer(self, value, status=200):
        return status, json.dumps(value).encode()

    def test_the_client_learns_the_limits_from_an_answer_and_keeps_them(self):
        self.client.kept = Kept(self.answer({"ok": True, "limits": NEW}), self.answer({"items": []}), self.answer({"limits": {"x": 1}}))
        self.assertEqual((self.client.batch_bytes(), self.client.image_bytes()), (1_000_000, 700_000))
        self.client.request("POST", "/sync/upsert", {"items": []})
        self.client.rate = FAST
        self.assertEqual((self.client.batch_bytes(), self.client.image_bytes()), (5_000_000, 3_000_000))
        self.client.request("GET", "/sync/inbox?after=0")  # An answer without limits (the inbox) leaves them as they were.
        self.client.request("POST", "/sync/images/have", {"ids": []})  # Limits not of the shape: left as they were too.
        self.assertEqual(self.client.batch_bytes(), 5_000_000)
        self.assertEqual(self.client.limits["store"], "file")

    def test_each_answer_is_handed_to_the_listener(self):
        heard = []
        self.client.heard = heard.append
        self.client.kept = Kept(self.answer({"ok": True, "contract": 58}), self.answer({"items": []}), self.answer({}, 500))
        self.client.request("POST", "/sync/upsert", {"items": []})
        self.client.request("GET", "/sync/inbox?after=0")
        with self.assertRaises(WebError):
            self.client.request("GET", "/sync/inbox?after=0")  # Not an answer the page gave: nothing is handed on.
        self.assertEqual(heard, [{"ok": True, "contract": 58}, {"items": []}])

    def test_another_page_starts_from_nothing(self):
        self.client.kept = Kept(self.answer({"limits": NEW}), self.answer({"ok": True}))
        self.client.request("POST", "/sync/upsert", {"items": []})
        self.client.rate = FAST
        self.assertEqual(self.client.batch_bytes(), 5_000_000)
        time.sleep(0.01)
        self.write("https://page-two.example/openapi")
        os.utime(self.config, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))
        self.client.loaded = 0.0  # The next request looks at the config file again (CHECK_SECONDS passed).
        self.client.request("GET", "/sync/inbox?after=0")
        self.assertEqual(self.client.kept.sent[-1][1], "https://page-two.example/openapi/sync/inbox?after=0")
        self.assertEqual((self.client.batch_bytes(), self.client.image_bytes()), (1_000_000, 700_000))

    def test_the_same_page_read_again_keeps_its_limits(self):
        self.client.kept = Kept(self.answer({"limits": NEW}), self.answer({"ok": True}))
        self.client.request("POST", "/sync/upsert", {"items": []})
        self.client.rate = FAST
        os.utime(self.config, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))  # Touched, same address.
        self.client.loaded = 0.0
        self.client.request("GET", "/sync/inbox?after=0")
        self.assertEqual(self.client.batch_bytes(), 5_000_000)

    def test_every_https_request_takes_from_the_gate_and_a_429_cools_it(self):
        self.client.kept = Kept(self.answer({"ok": True}), (429, b""), self.answer({"ok": True}))
        self.client.request("POST", "/sync/upsert", {"items": []})
        with self.assertRaises(WebError) as caught:
            self.client.request("POST", "/sync/upsert", {"items": []})
        self.assertEqual(caught.exception.status, 429)
        self.client.request("POST", "/sync/upsert", {"items": []})
        self.assertEqual(self.gate.calls, ["take", "take", "cool", "take"])

    def test_a_chat_pictures_requests_take_their_own_share_and_a_429_cools_it_too(self):
        self.client.media_gate = media = Recorder()
        self.client.kept = Kept(self.answer({"have": []}), self.answer({"ok": True}), self.answer({"items": []}), (429, b""),
                                self.answer({"ok": True}))
        with self.client.urgent(), self.client.media():
            self.client.request("POST", "/sync/images/have", {"ids": []})
            self.client.request("POST", "/sync/image", {"id": "a"})
            self.client.request("GET", "/sync/inbox?after=0")  # The inbox keeps its own floor, even from a picture's thread.
        self.assertEqual(media.calls, ["take", "take"])
        self.assertEqual(self.gate.calls, ["take"], "pictures never take the owner's reads' tokens")
        with self.assertRaises(WebError):
            self.client.request("POST", "/sync/upsert", {"items": []})  # Any 429: every share holds back.
        self.assertEqual(media.calls[-1], "cool")
        self.assertFalse(getattr(self.client.local, "media", False))
        self.assertLessEqual(MEDIA_RATE + RATE, 9.0, "together below the gateway's ~10 a second")

    def test_a_503_does_not_cool_the_gate(self):
        self.client.kept = Kept((503, b""))
        with self.assertRaises(WebError):
            self.client.request("GET", "/sync/inbox?after=0")
        self.assertEqual(self.gate.calls, ["take"])

    def test_429_retry_after_header_is_parsed_bounded_and_applied_to_gate(self):
        self.assertEqual(parse_retry_after("2.5"), 2.5)
        self.assertEqual(parse_retry_after("120"), MAX_RETRY_AFTER)
        for bad in (None, "", "0", "-2", "abc", "nan", "inf"):
            self.assertIsNone(parse_retry_after(bad), bad)
        future_hdr = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=3), usegmt=True)
        parsed_future = parse_retry_after(future_hdr)
        self.assertIsNotNone(parsed_future)
        self.assertGreater(parsed_future, 0.0)
        self.assertLessEqual(parsed_future, MAX_RETRY_AFTER)
        past_hdr = format_datetime(datetime.now(timezone.utc) - timedelta(seconds=10), usegmt=True)
        self.assertIsNone(parse_retry_after(past_hdr))

        # KeepAlive forwards the Retry-After header via last_retry_after while keeping its (status, data) tuple contract.
        def handle(handler, body):
            handler.send_response(429)
            handler.send_header("Retry-After", "3")
            handler.send_header("Content-Length", "0")
            handler.end_headers()

        with LoopbackServer(handle, "web-retry-after-fake") as server:
            kept = http_upstream.KeepAlive(
                factory=lambda host, port, timeout: http.client.HTTPConnection(host, port, timeout=timeout)
            )
            self.addCleanup(kept.close)
            self.client.kept = kept
            self.client.config = web_sync.Config(server.base_url.replace("http://", "https://"), "fake-key")
            self.client.loaded = time.monotonic()
            with self.assertRaises(WebError) as caught:
                self.client.request("POST", "/sync/upsert", {"items": []})
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(caught.exception.retry_after, 3.0)
        self.assertEqual(self.gate.calls, ["take", "cool"])
        self.assertEqual(self.gate.cooled, [3.0])

    def test_the_inbox_and_the_ack_have_a_floor_the_pushes_cannot_drain(self):
        """Urgent pushes (workbench.dirty, avatar batches) emptied the shared bucket and the next operation waited to be fetched and
        acknowledged (2026-12-11: 1.4 s and 0.9 s on a 12 ms plugin call): the inbox and the ack go on their own floor, charged to
        the shared bucket so the rate to the gateway stays the same."""
        clock = FakeClock()
        shared = Gate(clock=clock, sleep=clock.sleep)
        self.client.gate = shared
        self.client.control = Gate(CONTROL_RATE, CONTROL_BURST, clock=clock, sleep=clock.sleep, reserve=0.0)
        self.client.kept = Kept(*[self.answer({"ok": True}) for _ in range(7)])
        with self.client.urgent():
            for _ in range(4):  # The dirty hints and the avatars took the whole burst.
                self.client.request("POST", "/sync/upsert", {"items": []})
            self.assertEqual(clock.slept, [])
            self.client.request("GET", "/sync/inbox?after=0&limit=100&wait=8")
            self.client.request("POST", "/sync/ack", {"results": []})
        self.assertEqual(clock.slept, [], "neither the inbox nor the ack waited behind the pushes")
        self.assertLess(shared.tokens, 0.0, "both still count against the shared bucket")
        self.assertGreaterEqual(shared.tokens, -shared.burst)
        began = clock.now
        with self.client.urgent():
            self.client.request("POST", "/sync/upsert", {"items": []})
        self.assertGreater(clock.now - began, 2 / 6, "the next push pays the debt back")
        # Their own floor spent too: an ack waits at most a token of it, not behind every push.
        self.client.control.tokens = 0.0
        shared.tokens = 0.0
        self.assertLessEqual(self.client.take_control(), 1 / CONTROL_RATE + 1e-9)

    def test_a_429_cools_the_inbox_floor_too(self):
        clock = FakeClock()
        self.client.gate = Gate(clock=clock, sleep=clock.sleep)
        self.client.control = Gate(CONTROL_RATE, CONTROL_BURST, clock=clock, sleep=clock.sleep, reserve=0.0)
        self.client.kept = Kept((429, b""))
        with self.assertRaises(WebError):
            self.client.request("POST", "/sync/upsert", {"items": []})
        for gate in (self.client.gate, self.client.control):
            self.assertEqual(gate.tokens, 0.0)
            self.assertGreater(gate.at, clock.now)

    def test_a_self_hosted_page_on_loopback_is_not_paced(self):
        statuses = [200, 429, 200]
        seen = []

        def handle(handler, body):
            seen.append(handler.path)
            status = statuses.pop(0)
            payload = json.dumps({"ok": True, "limits": NEW} if status == 200 else {}).encode()
            handler.send_response(status)
            handler.send_header("Content-Length", str(len(payload)))
            handler.end_headers()
            handler.wfile.write(payload)
        with LoopbackServer(handle, "web-limits-fake") as server:
            self.write(server.base_url)
            self.client.config = None
            self.client.opener = http_upstream.opener(direct=True)
            self.client.request("POST", "/sync/upsert", {"items": []})
            with self.assertRaises(WebError):
                self.client.request("POST", "/sync/upsert", {"items": []})
            self.client.request("POST", "/sync/upsert", {"items": []})
        self.assertEqual(len(seen), 3)
        self.assertEqual(self.gate.calls, [])
        self.assertFalse(self.client.is_remote())
        self.client.rate = FAST
        self.assertEqual(self.client.batch_bytes(), 5_000_000)  # A self-hosted page of v44 says its limits too.

    def test_a_large_request_tells_how_fast_the_way_is_and_a_slow_way_gets_smaller_batches(self):
        """T876: each request of RATE_MIN_BYTES or more is timed, a failed one too; the average follows the last few."""
        self.client.limits = NEW
        self.client.measured(1_000_000, 10.0)  # 0.1 MB/s, as the dev machine's proxy carried it.
        self.assertEqual(self.client.rate, 100_000)
        self.assertEqual((self.client.batch_bytes(), self.client.image_bytes()), (400_000, 800_000))
        self.client.measured(1_000_000, 2.0)  # Halfway to 0.5 MB/s.
        self.assertEqual(self.client.rate, 300_000)
        big, small = {"items": [{"body": "y" * 300_000}]}, {"items": []}
        self.client.kept = Kept(self.answer({"ok": True}), self.answer({"ok": True}))
        with mock.patch.object(self.client, "measured") as measured:
            self.client.request("POST", "/sync/upsert", small)
            self.client.request("POST", "/sync/upsert", big)
            with self.assertRaises(WebError):
                self.client.request("POST", "/sync/upsert", big)  # Nothing answers: timed all the same.
        self.assertEqual([call.args[0] > 300_000 for call in measured.call_args_list], [True, True])

    def test_the_configs_direct_goes_round_the_proxy(self):
        write_json(self.config, {"base_url": "https://page-one.example/openapi", "key_file": str(self.key), "direct": True})
        os.utime(self.config, ns=(time.time_ns(), time.time_ns() + 5_000_000_000))
        self.client.loaded, self.client.config = 0.0, None
        self.client.kept = Kept()  # Through the proxy: must not be used.
        self.client.kept_direct = Kept(self.answer({"ok": True}))
        self.client.request("GET", "/sync/inbox?after=0")
        self.assertEqual(len(self.client.kept_direct.sent), 1)
        self.assertEqual(self.client.kept.sent, [])
        with mock.patch("urllib.request.getproxies", return_value={"https": "http://proxy.invalid:8118"}), \
                mock.patch("http.client.HTTPSConnection") as conn:
            http_upstream.KeepAlive(direct=True).connect(("page-one.example", 443), 5)
            http_upstream.KeepAlive().connect(("page-one.example", 443), 5)
        self.assertEqual([call.args[0] for call in conn.call_args_list], ["page-one.example", "proxy.invalid"])


class PushTest(WebCase):
    def test_an_older_page_gets_batches_of_one_mb(self):
        self.topic()
        with mock.patch.object(app_web.web_sync, "batches", wraps=web_sync.batches) as cut:
            self.sync.push_once(T0)
            self.sync.push_once(T0 + 1)
        self.assertTrue(cut.call_args_list)
        self.assertEqual({call.args[1] for call in cut.call_args_list}, {1_000_000})

    def test_a_page_that_says_it_takes_eight_mb_gets_batches_of_five(self):
        """The first batch goes at 1 MB (nothing said yet); once the page's answer said 8 MB and the way to it is fast, five a batch
        (not measured yet, still 1 MB: T876)."""
        self.web.limits = NEW
        self.topic()
        self.sync.push_once(T0)
        self.assertEqual(self.sync.client.batch_bytes(), 1_000_000)
        self.sync.client.rate = FAST
        self.assertEqual(self.sync.client.batch_bytes(), 5_000_000)
        with mock.patch.object(app_web.web_sync, "batches", wraps=web_sync.batches) as cut:
            self.sync.collector.touch(TOPIC)
            self.sync.push_once(T0 + 1)
            self.sync.pass_once(T0 + 2)
            self.sync.push_once(T0 + 3)
        self.assertTrue(cut.call_args_list)
        self.assertEqual({call.args[1] for call in cut.call_args_list}, {5_000_000})


class Sync429RetryTest(WebCase):
    def test_push_hot_retries_once_on_429_respecting_retry_after_and_stops_on_shutdown(self):
        self.topic(status="running")
        real_request = self.sync.client.request
        calls = {"topic_batch": 0}

        def flaky(method, path, body=None):
            if path == "/sync/upsert" and any(it.get("type") == "topic" for it in (body or {}).get("items") or ()):
                calls["topic_batch"] += 1
                if calls["topic_batch"] == 1:
                    raise WebError("http 429", 429, retry_after=2.5)
            return real_request(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=flaky), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            sent = self.sync.push_hot(T0)
        self.assertGreater(sent, 0)
        self.assertEqual(calls["topic_batch"], 2)
        waited.assert_called_once_with(2.5)

        # Two consecutive 429s do not spin forever: the second raises after one retry.
        self.topic(title="账单二", status="running")
        self.sync.collector.touch(TOPIC)
        with mock.patch.object(self.sync.client, "request", side_effect=WebError("http 429", 429)) as req, \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            with self.assertRaises(WebError) as caught:
                self.sync.push_hot(T0 + 1)
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(req.call_count, 2)
        waited.assert_called_once_with(app_web.SYNC_429_RETRY_WAIT)

        # Shutdown cancels the retry immediately without a second HTTP attempt.
        self.topic(title="账单三", status="running")
        self.sync.collector.touch(TOPIC)
        with mock.patch.object(self.sync.client, "request", side_effect=WebError("http 429", 429)) as req, \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=True) as waited:
            with self.assertRaises(WebError):
                self.sync.push_hot(T0 + 2)
        self.assertEqual(req.call_count, 1)
        waited.assert_called_once_with(app_web.SYNC_429_RETRY_WAIT)

    def test_push_plugins_retries_once_on_429_without_logging_error_or_cooldown(self):
        self.sync.heard_answer({"contract": web_sync.PLUGINS_FROM})
        fake_builder = SimpleNamespace(
            stamps=lambda: ("v1",),
            build_all=lambda: {
                "plugin:item:demo": {"v": 80, "id": "demo", "status": "running"},
                "plugin:index": {"v": 80, "items": [{"id": "demo"}]},
            },
        )
        real_request = self.sync.client.request
        calls = {"n": 0}

        def flaky(method, path, body=None):
            calls["n"] += 1
            if calls["n"] == 1:
                raise WebError("http 429", 429, retry_after=1.9)
            return real_request(method, path, body)

        with mock.patch.object(self.sync.ops, "_web_plugins", fake_builder), \
                mock.patch.object(self.sync.client, "request", side_effect=flaky), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            pushed = self.sync.push_plugins()
        self.assertEqual(pushed, 2)
        self.assertEqual(calls["n"], 3)  # detail batch retried once (2 calls) + index batch (1 call).
        self.assertEqual(self.sync.plugins_failed, 0)
        self.assertEqual(self.sync.plugins_wait, 0.0)
        self.assertFalse(any("web plugins not pushed" in line for line in self.logs))
        waited.assert_called_once_with(1.9)

    def test_inbox_once_retries_once_on_429_for_poll_and_late_ack(self):
        real_request = self.sync.client.request
        poll_hits = {"n": 0}

        def flaky_poll(method, path, body=None):
            if method == "GET" and path.startswith("/sync/inbox"):
                poll_hits["n"] += 1
                if poll_hits["n"] == 1:
                    raise WebError("http 429", 429, retry_after=2.2)
            return real_request(method, path) if body is None else real_request(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=flaky_poll), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            self.assertEqual(self.sync.inbox_once(), 0)
        self.assertEqual(poll_hits["n"], 2)
        waited.assert_called_once_with(2.2)

        # Late ack replay on inbox_once also retries once on 429.
        ledger = self.sync.ledger
        ledger.take("op_late_429", 7)
        ledger.finish("op_late_429", "done", "ok")
        self.web.op("seen", 7, "op_late_429", topic=TOPIC)
        ack_hits = {"n": 0}

        def flaky_late_ack(method, path, body=None):
            if method == "POST" and path == "/sync/ack":
                ack_hits["n"] += 1
                if ack_hits["n"] == 1:
                    raise WebError("http 429", 429)
            return real_request(method, path) if body is None else real_request(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=flaky_late_ack), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            self.sync.inbox_once()
        self.assertEqual(ack_hits["n"], 2)
        self.assertEqual(self.sync.inbox_ack_failed, 0)
        waited.assert_called_once_with(app_web.SYNC_429_RETRY_WAIT)

    def test_ack_429_retry_prefers_retry_after_when_present(self):
        self.sync.inbox_once()
        ack_hits = {"n": 0}

        def flaky_ack(method, path, body=None):
            if path == "/sync/ack":
                ack_hits["n"] += 1
                if ack_hits["n"] == 1:
                    raise WebError("http 429", 429, retry_after=2.4)
                return {"ok": True}
            return {"ok": True}

        with mock.patch.object(self.sync.client, "request", side_effect=flaky_ack), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            ok = self.sync.ack("plugin_op", 9002, "op_429_ra", "done", self.sync.ledger, None, data={"ok": True}, message="", skip_ledger=True)
        self.assertTrue(ok)
        self.assertEqual(ack_hits["n"], 2)
        waited.assert_called_once_with(2.4)

    def test_a_chat_attachment_part_refused_with_429_goes_once_more(self):
        """The parts of a chat file sent up or an attachment fetched (web_files upload_bytes, fetch): one 429 no longer fails it."""
        hits = []

        def flaky(method, path, body=None):
            hits.append(path)
            if len(hits) == 1:
                raise WebError("http 429", 429, retry_after=0.5)
            return {"done": True, "size": 1, "parts": 1, "data": "eA=="}

        with mock.patch.object(self.sync.client, "request", side_effect=flaky), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            self.assertTrue(self.sync.fetch_plugin_upload("GET", "/sync/upload?id=" + "a" * 32)["done"])
        self.assertEqual(len(hits), 2)
        waited.assert_called_once_with(0.5)


class PushTransientRetryTest(WebCase):
    """W50 B4 (NEW-W50-1): single jittered fast retry for idempotent POST /sync/upsert, aggregated transient logging,
    and strict Rule 1 no-auto-retry boundary for inbox and uncertain write operations."""

    def test_idempotent_push_fast_retries_once_with_jitter_on_transient_errors(self):
        real_request = self.sync.client.request
        for idx, exc in enumerate((
            WebError("TimeoutError"),
            WebError("ConnectionResetError"),
            WebError("http 500", 500),
            WebError("http 502", 502),
            WebError("http 503", 503),
            WebError("http 504", 504),
        ), start=1):
            self.topic(title=f"瞬时抖动{idx}", status="running")
            self.sync.collector.touch(TOPIC)
            self.logs.clear()
            calls = {"n": 0}

            def flaky(method, path, body=None, _exc=exc, _calls=calls):
                if path == "/sync/upsert" and any(it.get("type") == "topic" for it in (body or {}).get("items") or ()):
                    _calls["n"] += 1
                    if _calls["n"] == 1:
                        raise _exc
                return real_request(method, path, body)

            with mock.patch.object(self.sync.client, "request", side_effect=flaky), \
                    mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
                sent = self.sync.push_hot(T0 + idx)
            self.assertGreater(sent, 0, exc)
            self.assertEqual(calls["n"], 2, exc)
            waited.assert_called_once()
            delay = waited.call_args.args[0]
            self.assertGreaterEqual(delay, app_web.PUSH_RETRY_MIN_WAIT)
            self.assertLessEqual(delay, app_web.PUSH_RETRY_MAX_WAIT)
            self.assertFalse(any("failed" in line or "not pushed" in line for line in self.logs), self.logs)

        # Two consecutive transient errors stop after exactly one retry (2 attempts total).
        self.topic(title="连续两次失败", status="running")
        self.sync.collector.touch(TOPIC)
        with mock.patch.object(self.sync.client, "request", side_effect=WebError("http 502", 502)) as req, \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            with self.assertRaises(WebError) as caught:
                self.sync.push_hot(T0 + 20)
        self.assertEqual(caught.exception.status, 502)
        self.assertEqual(req.call_count, 2)
        waited.assert_called_once()

        # Shutdown cancels the fast retry without making a second request.
        self.topic(title="关机不重试", status="running")
        self.sync.collector.touch(TOPIC)
        with mock.patch.object(self.sync.client, "request", side_effect=WebError("TimeoutError")) as req, \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=True) as waited:
            with self.assertRaises(WebError):
                self.sync.push_hot(T0 + 21)
        self.assertEqual(req.call_count, 1)
        waited.assert_called_once()

        # Non-transient errors (config error, 401/403) never fast-retry.
        for bad_exc in (WebError("config: key_file 是空的"), WebError("http 401", 401), WebError("http 403", 403)):
            self.topic(title=f"非瞬时-{bad_exc}", status="running")
            self.sync.collector.touch(TOPIC)
            with mock.patch.object(self.sync.client, "request", side_effect=bad_exc) as req, \
                    mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
                with self.assertRaises(WebError):
                    self.sync.push_hot(T0 + 22)
            self.assertEqual(req.call_count, 1, bad_exc)
            waited.assert_not_called()

        # post_after_ack also uses idempotent fast retry on transient 502 without unbundling.
        item = web_sync.item("topic", TOPIC, {"title": "补推"}, ver=self.sync.ver_clock.next())
        after_calls = {"n": 0}

        def flaky_after(method, path, body=None):
            after_calls["n"] += 1
            if after_calls["n"] == 1:
                raise WebError("http 502", 502)
            return real_request(method, path, body)

        self.logs.clear()
        with mock.patch.object(self.sync.client, "request", side_effect=flaky_after), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            self.sync.post_after_ack([item])
        self.assertEqual(after_calls["n"], 2)
        waited.assert_called_once()
        self.assertFalse(any("ack items not posted" in line for line in self.logs), self.logs)

    def test_inbox_and_non_idempotent_write_ops_never_auto_retry_on_transient_errors(self):
        # Contrast boundary: on the exact same transient TimeoutError, idempotent push fast-retries once,
        # while GET /sync/inbox, late ack, and uncertain write ops strictly never auto-retry (Rule 1).
        real_request = self.sync.client.request
        self.topic(title="边界对比", status="running")
        self.sync.collector.touch(TOPIC)
        push_hits = {"n": 0}

        def flaky_push(method, path, body=None):
            if path == "/sync/upsert" and any(it.get("type") == "topic" for it in (body or {}).get("items") or ()):
                push_hits["n"] += 1
                if push_hits["n"] == 1:
                    raise WebError("TimeoutError")
            return real_request(method, path, body)

        with mock.patch.object(self.sync.client, "request", side_effect=flaky_push), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
            self.assertGreater(self.sync.push_hot(T0 + 30), 0)
        self.assertEqual(push_hits["n"], 2)
        waited.assert_called_once()

        # Rule 1: GET /sync/inbox never fast-retries on TimeoutError, ConnectionResetError, 500 or 502.
        for exc in (
            WebError("TimeoutError"),
            WebError("ConnectionResetError"),
            WebError("http 500", 500),
            WebError("http 502", 502),
        ):
            with mock.patch.object(self.sync.client, "request", side_effect=exc) as req, \
                    mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
                with self.assertRaises(WebError):
                    self.sync.inbox_once()
            self.assertEqual(req.call_count, 1, exc)
            waited.assert_not_called()

        # Rule 1: late POST /sync/ack in inbox_once never fast-retries on transient 500 / TimeoutError.
        self.sync.inbox_once()
        self.sync.ledger.take("op_late_no_retry", 11)
        self.sync.ledger.finish("op_late_no_retry", "done", "ok")
        self.web.op("seen", 11, "op_late_no_retry", topic=TOPIC)
        for exc in (WebError("TimeoutError"), WebError("http 500", 500)):
            ack_hits = {"n": 0}

            def fail_late_ack(method, path, body=None, _exc=exc, _hits=ack_hits):
                if method == "POST" and path == "/sync/ack":
                    _hits["n"] += 1
                    raise _exc
                return real_request(method, path) if body is None else real_request(method, path, body)

            with mock.patch.object(self.sync.client, "request", side_effect=fail_late_ack), \
                    mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False) as waited:
                with self.assertRaises(WebError):
                    self.sync.inbox_once()
            self.assertEqual(ack_hits["n"], 1, exc)
            waited.assert_not_called()

        # Rule 1: an uncertain write op ("received" in ledger without result) is never re-executed on replay.
        self.web.outbox.clear()
        self.web.acks.clear()
        self.sync.ledger.take("op_uncertain_say", 12)
        self.web.op("say", 12, "op_uncertain_say", topic=TOPIC, text="绝不重发")
        with mock.patch.object(self.sync.ops, "run", wraps=self.sync.ops.run) as run_op:
            self.assertEqual(self.sync.inbox_once(), 0)
        run_op.assert_not_called()
        ack = next(each for each in self.web.acks if each["op_id"] == "op_uncertain_say")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("结果不确定", ack["message"])

    def test_transient_push_logs_aggregate_and_surface_user_visible_three_in_a_row(self):
        # 1. Transient retries + short (<3) push-loop failures stay quiet per-event and flush as one summary line.
        now = [1000.0]
        self.sync.transient_log = app_web.TransientLog(self.runtime.log, every=300.0, clock=lambda: now[0])
        self.logs.clear()

        self.sync.transient_log.note_retry_ok(WebError("TimeoutError"))
        self.sync.transient_log.note_retry_ok(WebError("http 502", 502))
        self.sync.transient_log.note_retry_ok(WebError("TimeoutError"))

        # Two consecutive transient push-loop failures then recovery: suppressed, no failed/recovered spam.
        calls = {"n": 0}

        def two_blips_then_ok():
            calls["n"] += 1
            if calls["n"] <= 2:
                raise WebError("http 502", 502)
            self.runtime.shutdown.set()
            return 1

        self.runtime.shutdown.wait = lambda seconds: self.runtime.shutdown.is_set()
        self.sync.loop("push", two_blips_then_ok, lambda: 0)
        self.assertEqual(self.logs, [])

        # Advance past the 300s aggregation window -> exactly one summary line with counts & reasons.
        now[0] += 300.0
        self.assertTrue(self.sync.transient_log.flush())
        self.assertEqual(len(self.logs), 1)
        summary = self.logs[0]
        self.assertIn("web sync push transient summary (300s):", summary)
        self.assertIn("retried_ok=3", summary)
        self.assertIn("suppressed=2", summary)
        self.assertIn("TimeoutError=2", summary)
        self.assertIn("http 502=1", summary)
        # Flushing again without new events emits nothing.
        self.assertFalse(self.sync.transient_log.flush())

        # 2. Three consecutive push-loop transient failures cross USER_VISIBLE_FAILURES -> explicit failed (3) + recovered.
        self.logs.clear()
        self.runtime.shutdown.clear()
        streak = {"n": 0}

        def three_blips_then_ok():
            streak["n"] += 1
            if streak["n"] <= 3:
                raise WebError("http 502", 502)
            self.runtime.shutdown.set()
            return 1

        self.runtime.shutdown.wait = lambda seconds: self.runtime.shutdown.is_set()
        self.sync.loop("push", three_blips_then_ok, lambda: 0)
        failed_lines = [line for line in self.logs if "web sync push failed" in line]
        recovered_lines = [line for line in self.logs if line == "web sync push recovered"]
        self.assertEqual(len(failed_lines), 1, self.logs)
        self.assertIn("web sync push failed (3): WebError: http 502", failed_lines[0])
        self.assertEqual(len(recovered_lines), 1, self.logs)

        # 3. Non-transient push-loop error logs immediately on first failure (or when escalating from transient).
        self.logs.clear()
        self.runtime.shutdown.clear()
        mix = {"n": 0}

        def transient_then_auth():
            mix["n"] += 1
            if mix["n"] == 1:
                raise WebError("TimeoutError")
            if mix["n"] == 2:
                raise WebError("http 401", 401)
            self.runtime.shutdown.set()
            return 1

        self.runtime.shutdown.wait = lambda seconds: self.runtime.shutdown.is_set()
        self.sync.loop("push", transient_then_auth, lambda: 0)
        self.assertTrue(any("web sync push failed (2): WebError: http 401" in line for line in self.logs), self.logs)
        self.assertTrue(any(line == "web sync push recovered" for line in self.logs), self.logs)


@unittest.skipUnless(Image, "needs Pillow (optional)")
class EncodeTest(unittest.TestCase):
    def test_the_large_image_is_kept_under_the_size_given(self):
        import tempfile
        rng = random.Random(7)
        image = Image.frombytes("RGB", (700, 700), bytes(rng.getrandbits(8) for _ in range(700 * 700 * 3)))
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "noise.png")
            image.save(path)
            _w, _h, _thumb, small, _mime = web_images.encode(path, 120_000)
            _w, _h, _thumb, large, _mime = web_images.encode(path, 3_000_000)
        self.assertLessEqual(len(small), 120_000)
        self.assertGreater(len(large), 120_000)
        self.assertLessEqual(len(large), 3_000_000)

    def test_the_default_is_the_old_part(self):
        self.assertEqual(web_images.MAX_PART, 700_000)
        self.assertIs(web_images.encode.__defaults__[0], web_images.MAX_PART)


class WithoutPillowTest(unittest.TestCase):
    def test_without_pillow_the_size_given_decides_what_goes_as_it_is(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(web_images, "Image", None):
            path = os.path.join(folder, "big.png")
            with open(path, "wb") as f:
                f.write(b"\x89PNG" + b"0" * 800_000)
            with self.assertRaises(web_images.BadImage):
                web_images.encode(path)
            self.assertEqual(len(web_images.encode(path, 3_000_000)[3]), 800_004)

    def test_a_client_without_image_bytes_gets_the_old_part(self):
        sent = []
        client = SimpleNamespace(request=lambda method, path, body=None: sent.append(body) or {})
        images = SimpleNamespace(ids={}, changed=False, stop=None)
        with mock.patch.object(web_images, "encode", return_value=(1, 1, b"t", b"f", "image/png")) as encode:
            web_images.WebImages.send(images, client, "/x.png", "a" * 32, T0, None)
        self.assertEqual(encode.call_args.args[1], 700_000)
        self.assertEqual([each["v"] for each in sent], ["thumb", "full"])


if __name__ == "__main__":
    unittest.main()
