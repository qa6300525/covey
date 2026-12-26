"""Regression tests for W52 W1-B / IMP-017 (adaptive web sync backoff & congestion sharing):
1. OSError (including TimeoutError / ConnectionResetError) and semaphore acquire timeout write to
   Client's shared _cooldown_until, bounded by SHARED_COOLDOWN_MAX so inbox/steer are never stalled.
2. Single HTTP 200 uses half-life decay (streak //= 2) rather than immediately zeroing burst streaks.
3. WebSync._post_upsert skips blind 2x inline retry amplification during shared congestion bursts
   (while preserving single-blip recovery and never acquiring post_lock).
4. WebLive integrates shared Client congestion window awareness into push_once() and run() so
   wake() storms cannot short-circuit shared cooldowns.
5. WebSync GET /sync/inbox (inbox_pause / inbox_once) respects bounded shared 429/timeout cooldown
   without ever re-executing non-idempotent writes (AGENTS.md Rule 1).
"""
from __future__ import annotations

import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from covey.app import web_live, web_push_client
from covey.app.web_push_client import WebError
from covey.core import web_sync
from covey.core.jobs import job_key
from covey.core.serving import LoopbackServer
from covey.core.state import write_json
from test_web_sync import CHAT, KEY, T0, TOPIC, WebCase, write_job


class Imp017WebSyncBackoffTest(WebCase):
    def _make_client(self, server, *, max_concurrent=4, max_long_poll=2):
        key_file = self.state / "imp017-key.txt"
        key_file.write_text(KEY + "\n", encoding="utf-8")
        cfg_file = self.state / "imp017-web.json"
        write_json(cfg_file, {"base_url": server.base_url, "key_file": str(key_file)})
        patch = mock.patch.dict(os.environ, {
            web_sync.CONFIG_ENV: str(cfg_file),
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        })
        patch.start()
        self.addCleanup(patch.stop)
        client = web_push_client.Client(
            max_concurrent=max_concurrent,
            max_long_poll=max_long_poll,
            shutdown=self.runtime.shutdown,
        )
        self.addCleanup(client.close)
        return client

    def test_oserror_timeout_and_semaphore_timeout_write_bounded_shared_cooldown(self):
        """Gap 1: OSError/TimeoutError and semaphore acquire timeout write shared _cooldown_until with a hard upper cap."""
        def handler(req, _body):
            payload = b'{"ok":true}'
            req.send_response(200)
            req.send_header("Content-Length", str(len(payload)))
            req.end_headers()
            req.wfile.write(payload)

        now = [1000.0]
        with LoopbackServer(handler, "imp017-gap1") as server, \
                mock.patch.object(web_push_client.time, "monotonic", side_effect=lambda: now[0]):
            client = self._make_client(server, max_concurrent=1)
            client._wait = lambda _s: False  # Deterministic: don't real-sleep during burst loop.

            # 1) OSError / TimeoutError writes shared _cooldown_until and escalates under a hard cap.
            with mock.patch.object(client, "_request_keepalive", side_effect=TimeoutError("read timed out")):
                with self.assertRaises(WebError) as ctx:
                    client.request("POST", "/sync/upsert", {"items": [], "deleted": []})
            self.assertEqual(str(ctx.exception), "TimeoutError")
            first_rem = client._cooldown_until - now[0]
            self.assertGreater(first_rem, 0.0)
            self.assertLessEqual(first_rem, web_push_client.SHARED_COOLDOWN_MAX)
            self.assertGreater(client.inbox_cooldown_remaining(now=now[0]), 0.0)
            self.assertLessEqual(client.inbox_cooldown_remaining(now=now[0]), web_push_client.INBOX_COOLDOWN_MAX_WAIT)

            # Repeated OSErrors (ConnectionResetError / TimeoutError) escalate but stay <= SHARED_COOLDOWN_MAX.
            with mock.patch.object(client, "_request_keepalive", side_effect=ConnectionResetError("reset")):
                for _ in range(8):
                    now[0] += 0.1
                    with self.assertRaises(WebError):
                        client.request("POST", "/sync/upsert", {"items": [], "deleted": []})
                    rem = client._cooldown_until - now[0]
                    self.assertGreater(rem, 0.0)
                    self.assertLessEqual(rem, web_push_client.SHARED_COOLDOWN_MAX)
            self.assertGreaterEqual(client.stats["transport_errors"], 9)

            # Huge HTTP 429 Retry-After (120s) is also clamped to SHARED_COOLDOWN_MAX so steer/inbox are never stalled.
            now[0] += 50.0
            client._note_http_failure(429, 120.0, is_long_poll=False)
            self.assertLessEqual(client._cooldown_until - now[0], web_push_client.SHARED_COOLDOWN_MAX)
            self.assertLessEqual(client.inbox_cooldown_remaining(now=now[0]), web_push_client.INBOX_COOLDOWN_MAX_WAIT)

            # 2) Semaphore wait timeout MUST also write shared _cooldown_until & increment semaphore_timeouts.
            now[0] += 50.0
            client._cooldown_until = 0.0
            client._inbox_cooldown_until = 0.0
            self.assertTrue(client._remote_sem.acquire(blocking=False))
            try:
                with self.assertRaises(WebError) as sem_ctx:
                    client.request("POST", "/sync/upsert", {"items": [], "deleted": []}, timeout=0.05)
                self.assertEqual(str(sem_ctx.exception), "TimeoutError")
            finally:
                client._remote_sem.release()
            self.assertGreater(client._cooldown_until, now[0])
            self.assertLessEqual(client._cooldown_until - now[0], web_push_client.SHARED_COOLDOWN_MAX)
            self.assertEqual(client.stats["semaphore_timeouts"], 1)

            # 3) Next healthy request respects the shared cooldown (throttled_waits increments) and uses keepalive pool.
            waits = []
            client._wait = lambda s: (waits.append(s), False)[1]
            ans = client.request("POST", "/sync/upsert", {"items": [], "deleted": []})
            self.assertEqual(ans, {"ok": True})
            self.assertEqual(len(waits), 1)
            self.assertGreater(waits[0], 0.0)
            self.assertGreaterEqual(client.stats["throttled_waits"], 1)
            self.assertTrue(any(client._pool.values()))  # T378 keepalive pool preserved.

    def test_single_200_uses_half_life_decay_instead_of_immediate_reset(self):
        """Gap 2: A single HTTP 200 halves failure streaks (4 -> 2 -> 1 -> 0) instead of resetting to 0 immediately."""
        seq = [
            (429, None), (429, None), (429, None), (429, None),
            (200, None), (200, None), (200, None),
        ]
        idx = [0]

        def handler(req, _body):
            code, retry_after = seq[idx[0]]
            idx[0] += 1
            payload = b'{"ok":true}' if code == 200 else b'{"ok":false}'
            req.send_response(code)
            if retry_after is not None:
                req.send_header("Retry-After", str(retry_after))
            req.send_header("Content-Length", str(len(payload)))
            req.end_headers()
            req.wfile.write(payload)

        now = [2000.0]
        with LoopbackServer(handler, "imp017-gap2") as server, \
                mock.patch.object(web_push_client.time, "monotonic", side_effect=lambda: now[0]):
            client = self._make_client(server)
            client._wait = lambda _s: False

            # 4 consecutive 429s push _rate_limit_streak to 4.
            for _ in range(4):
                with self.assertRaises(WebError) as ctx:
                    client.request("POST", "/sync/upsert", {"items": [], "deleted": []})
                self.assertEqual(ctx.exception.status, 429)
            self.assertEqual(client._rate_limit_streak, 4)

            # Advance clock past cooldown; 1st 200 halves 4 -> 2 (NOT 0!).
            now[0] += 20.0
            self.assertEqual(client.request("POST", "/sync/upsert", {"items": [], "deleted": []}), {"ok": True})
            self.assertEqual(client._rate_limit_streak, 2)
            self.assertTrue(client.is_congested(now=now[0]))

            # 2nd 200 halves 2 -> 1.
            self.assertEqual(client.request("POST", "/sync/upsert", {"items": [], "deleted": []}), {"ok": True})
            self.assertEqual(client._rate_limit_streak, 1)
            self.assertFalse(client.is_congested(now=now[0]))

            # 3rd 200 finishes recovery 1 -> 0.
            self.assertEqual(client.request("POST", "/sync/upsert", {"items": [], "deleted": []}), {"ok": True})
            self.assertEqual(client._rate_limit_streak, 0)

            # Also verify half-life decay on transport timeout streak (4 -> 2 -> 1 -> 0).
            with mock.patch.object(client, "_request_keepalive", side_effect=TimeoutError("timeout")):
                for _ in range(4):
                    with self.assertRaises(WebError):
                        client.request("POST", "/sync/upsert", {"items": [], "deleted": []})
            self.assertEqual(client._transport_streak, 4)
            client._note_success(is_long_poll=False)
            self.assertEqual(client._transport_streak, 2)
            client._note_success(is_long_poll=False)
            self.assertEqual(client._transport_streak, 1)
            client._note_success(is_long_poll=False)
            self.assertEqual(client._transport_streak, 0)

    def test_post_upsert_skips_blind_2x_amplification_during_shared_congestion(self):
        """Gap 3: During shared congestion, _post_upsert skips blind 2x inline retry (and never restores post_lock)."""
        calls = []
        waits = []

        def fail_timeout(method, path, body=None, **_kw):
            calls.append((method, path))
            raise WebError("TimeoutError", 0)

        # Put Client in active shared cooldown (simulating concurrent burst from another thread).
        self.sync.client._cooldown_until = time.monotonic() + 3.0

        # Holding post_lock externally must NOT block _post_upsert (T378 hard guardrail: post_lock never restored).
        with self.sync.post_lock:
            with mock.patch.object(self.sync.client, "request", side_effect=fail_timeout), \
                    mock.patch.object(self.sync.runtime.shutdown, "wait", side_effect=lambda s: (waits.append(s), False)[1]):
                with self.assertRaises(WebError) as ctx:
                    self.sync._post_upsert({"items": [], "deleted": []})
        self.assertEqual(str(ctx.exception), "TimeoutError")
        self.assertEqual(len(calls), 1)  # No blind 2x retry amplification during shared congestion!
        self.assertEqual(waits, [])
        self.assertEqual(self.sync.push_retries_skipped, 1)

        # Also skip 2x retry when attempt 1 pushes Client into a burst (e.g. 2nd consecutive TimeoutError).
        calls.clear()
        waits.clear()
        self.sync.client._cooldown_until = 0.0
        self.sync.client._transport_streak = 1

        def second_timeout(method, path, body=None, **_kw):
            calls.append((method, path))
            self.sync.client._note_transport_failure()
            raise WebError("TimeoutError", 0)

        with mock.patch.object(self.sync.client, "request", side_effect=second_timeout), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", side_effect=lambda s: (waits.append(s), False)[1]):
            with self.assertRaises(WebError):
                self.sync._post_upsert({"items": [], "deleted": []})
        self.assertEqual(len(calls), 1)
        self.assertEqual(waits, [])
        self.assertEqual(self.sync.push_retries_skipped, 2)

    def test_web_live_backoff_integrates_shared_congestion_window_and_blocks_wake_storm(self):
        """Gap 4: WebLive honors Client's shared congestion window even when its own _down == 0, blocking wake storms."""
        jkey = job_key("om_imp017_live", 301)
        write_job(self.state, jkey, job_id=301, message_id="om_imp017_live", chat_id=CHAT, topic_id=TOPIC, status="running")
        rdir = self.state / "runs" / jkey
        rdir.mkdir(parents=True, exist_ok=True)
        write_json(rdir / "live-state.json", {
            "v": 1, "job_id": "301", "topic_key": TOPIC, "turn_seq": 3, "live_seq": 1,
            "stage": "streaming", "stage_since": T0, "heartbeat_at": T0, "process_alive": True, "redacted": False,
        })
        (rdir / "live-text.txt").write_text("streaming text", encoding="utf-8")

        now = [500.0]
        calls = []
        with mock.patch.object(web_push_client.time, "monotonic", side_effect=lambda: now[0]):
            client = web_push_client.Client(shutdown=self.runtime.shutdown)
            self.addCleanup(client.close)
            client.settings = lambda: SimpleNamespace(base_url="https://example.invalid/openapi")

            def fake_req(method, path, body=None, **_kw):
                calls.append((method, path))
                return {"ok": True}

            client.request = fake_req
            live = web_live.WebLive(
                self.runtime,
                self.env,
                client,
                self.sync.shared,
                lambda: 1,
                clock=lambda: now[0],
                wall_clock=lambda: T0,
            )
            live.shared.live_turn_seq[jkey] = 3

            # Simulate web-push hitting HTTP 429 (Retry-After: 3s) -> shared cooldown set while live._down == 0.
            client._note_http_failure(429, 3.0, is_long_poll=False)
            self.assertEqual(live._down, 0)
            self.assertEqual(live._backoff_until, 0.0)

            # WebLive.push_once() MUST sense shared congestion, skip HTTP, and sync _backoff_until.
            self.assertEqual(live.push_once(), 0)
            self.assertEqual(calls, [])
            self.assertGreaterEqual(live._backoff_until, now[0] + 3.0)

            # wake() storms during the shared cooldown window still emit 0 HTTP requests.
            now[0] += 0.5
            live.wake()
            self.assertEqual(live.push_once(), 0)
            self.assertEqual(calls, [])

            # Once shared cooldown expires, WebLive resumes delta push cleanly.
            now[0] = live._backoff_until + 0.05
            self.assertEqual(live.push_once(), 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(live._down, 0)
            self.assertEqual(live._backoff_until, 0.0)

    def test_inbox_long_poll_respects_bounded_shared_429_and_timeout_cooldown_without_resending_writes(self):
        """Gap 5: GET /sync/inbox respects bounded shared 429/timeout cooldown while preserving Rule 1 no-resend."""
        now = [3000.0]
        with mock.patch.object(web_push_client.time, "monotonic", side_effect=lambda: now[0]):
            client = web_push_client.Client(shutdown=self.runtime.shutdown)
            self.addCleanup(client.close)
            self.sync.client = client

            # 1) Push 429 (Retry-After: 20s) sets bounded shared inbox cooldown (<= INBOX_COOLDOWN_MAX_WAIT).
            client._note_http_failure(429, 20.0, is_long_poll=False)
            self.sync.inbox_waited = True  # Normally inbox_pause() would return 0.
            pause = self.sync.inbox_pause()
            self.assertGreater(pause, 0.0)
            self.assertLessEqual(pause, web_push_client.INBOX_COOLDOWN_MAX_WAIT)

            # 2) inbox_once() waits the bounded shared cooldown before GET /sync/inbox.
            waits = []
            seen = []

            def fake_wait(seconds):
                waits.append(seconds)
                now[0] += seconds
                return False

            def fake_req(method, path, body=None, **_kw):
                seen.append((method, path))
                if method == "GET" and path.startswith("/sync/inbox"):
                    return {"items": [], "waited": True}
                return {"ok": True}

            with mock.patch.object(self.sync.runtime.shutdown, "wait", side_effect=fake_wait), \
                    mock.patch.object(client, "request", side_effect=fake_req):
                self.assertEqual(self.sync.inbox_once(wait_ms=8000), 0)
            self.assertEqual(len(waits), 1)
            self.assertGreater(waits[0], 0.0)
            self.assertLessEqual(waits[0], web_push_client.INBOX_COOLDOWN_MAX_WAIT)
            self.assertEqual(len(seen), 1)
            self.assertTrue(seen[0][1].startswith("/sync/inbox"))

            # 3) HTTP 429 on GET /sync/inbox itself ALSO populates shared cooldown for push/live/inbox.
            now[0] += 10.0
            client._cooldown_until = 0.0
            client._inbox_cooldown_until = 0.0
            client._note_http_failure(429, 2.5, is_long_poll=True)
            self.assertGreater(client.cooldown_remaining(now=now[0]), 2.0)
            self.assertGreater(client.inbox_cooldown_remaining(now=now[0]), 2.0)

            # 4) Shutdown during inbox cooldown wait aborts cleanly with 0 HTTP requests.
            seen.clear()
            with mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=True), \
                    mock.patch.object(client, "request", side_effect=fake_req):
                self.assertEqual(self.sync.inbox_once(wait_ms=8000), 0)
            self.assertEqual(seen, [])

            # 5) Rule 1 guardrail: non-idempotent op already recorded as 'received' in ledger is NEVER re-executed.
            now[0] += 20.0
            ledger = web_sync.Ledger(self.state)
            ledger.take("op-nonidemp-1", 42)
            self.sync.ledger = ledger
            op_runs = []
            acked = []

            def fake_inbox_with_dup(method, path, body=None, **_kw):
                if method == "GET" and path.startswith("/sync/inbox"):
                    return {
                        "items": [{"seq": 42, "op_id": "op-nonidemp-1", "kind": "say", "topic_key": TOPIC, "payload": {"text": "不要重发"}}],
                        "waited": False,
                    }
                if method == "POST" and path == "/sync/ack":
                    acked.extend(body["results"])
                    return {"ok": True}
                return {"ok": True}

            with mock.patch.object(self.sync.ops, "run", side_effect=lambda row: op_runs.append(row)), \
                    mock.patch.object(client, "request", side_effect=fake_inbox_with_dup):
                fresh = self.sync.inbox_once()
            self.assertEqual(fresh, 0)
            self.assertEqual(op_runs, [])
            self.assertEqual(len(acked), 1)
            self.assertEqual(acked[0]["state"], "failed")
            self.assertIn("没有重发", acked[0]["message"])


if __name__ == "__main__":
    unittest.main()
