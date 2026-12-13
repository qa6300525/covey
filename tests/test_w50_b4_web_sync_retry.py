"""Regression tests for W50 Batch 2 / B4 (NEW-W50-1) on e4daa204:
1. Transient push error classification (TimeoutError / ConnectionResetError / 500 / 502 / 503 / 504 vs 4xx).
2. Idempotent POST /sync/upsert performs at most one jittered fast retry (0.2-0.6s), respects shutdown,
   bumps collector.moved before retry so Worker does not falsely mark stuck, and covers push/touch/settings/patch/prune.
3. Non-idempotent /sync/inbox and /sync/ack are NEVER auto-retried by _post_upsert, and T188 lookback=1 is preserved.
4. Transient push-loop failures < 3 suppress noisy failed/recovered lines and aggregate into periodic summary logs;
   3 consecutive failures surface explicitly and log recovered upon recovery.
"""
from __future__ import annotations

import unittest
from unittest import mock

from covey.app import web_sync as app_web
from covey.app.web_sync import WebError
from covey.core import web_sync
from test_web_sync import CHAT, TOPIC, WebCase


class PushTransientRetryTest(WebCase):
    def test_transient_push_error_classification(self):
        for exc in (
            WebError("TimeoutError", 0),
            WebError("ConnectionResetError", 0),
            WebError("BrokenPipeError", 0),
            WebError("SSLEOFError", 0),
            WebError("http 500", 500),
            WebError("http 502", 502),
            WebError("http 503", 503),
            WebError("http 504", 504),
        ):
            self.assertTrue(app_web.is_transient_push_error(exc), repr(exc))
        for exc in (
            WebError("http 400", 400),
            WebError("http 401", 401),
            WebError("http 403", 403),
            WebError("http 404", 404),
            WebError("http 429", 429),
            WebError("config: bad", 0),
            WebError("answer is not JSON", 200),
            RuntimeError("TimeoutError"),
        ):
            self.assertFalse(app_web.is_transient_push_error(exc), repr(exc))

    def test_idempotent_push_fast_retries_once_with_jitter_on_transient_errors(self):
        for err in (
            WebError("TimeoutError", 0),
            WebError("ConnectionResetError", 0),
            WebError("http 500", 500),
            WebError("http 502", 502),
            WebError("http 503", 503),
            WebError("http 504", 504),
        ):
            with self.subTest(error=str(err)):
                calls = []
                waits = []
                moved_bumps = []

                def fake_request(method, path, body=None, **_kw):
                    calls.append((method, path))
                    if len(calls) == 1:
                        raise err
                    return {"ok": True}

                with mock.patch.object(self.sync.client, "request", side_effect=fake_request), \
                        mock.patch.object(self.sync.runtime.shutdown, "wait", side_effect=lambda s: (waits.append(s), False)[1]):
                    ans = self.sync._post_upsert(
                        {"items": [web_sync.item("topic", TOPIC, {"title": "x"})], "deleted": []},
                        on_retry=lambda: moved_bumps.append(True),
                    )
                self.assertEqual(ans, {"ok": True})
                self.assertEqual(calls, [("POST", "/sync/upsert"), ("POST", "/sync/upsert")])
                self.assertEqual(len(waits), 1)
                self.assertGreaterEqual(waits[0], app_web.PUSH_RETRY_MIN_WAIT)
                self.assertLessEqual(waits[0], app_web.PUSH_RETRY_MAX_WAIT)
                self.assertEqual(moved_bumps, [True])

    def test_push_fast_retry_caps_at_one_aborts_on_shutdown_and_skips_4xx(self):
        # Persistent 502: at most 1 retry (2 total requests) and recorded as retried_failed.
        calls = []
        waits = []
        with mock.patch.object(self.sync.client, "request", side_effect=lambda *a, **kw: (calls.append(a[:2]), (_ for _ in ()).throw(WebError("http 502", 502)))[1]), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", side_effect=lambda s: (waits.append(s), False)[1]):
            with self.assertRaises(WebError):
                self.sync._post_upsert({"items": [], "deleted": []})
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(waits), 1)
        self.assertEqual(self.sync.transient_log.retried_failed, 1)

        # Shutdown during jitter wait aborts without a second request.
        calls.clear()
        with mock.patch.object(self.sync.client, "request", side_effect=lambda *a, **kw: (calls.append(a[:2]), (_ for _ in ()).throw(WebError("TimeoutError", 0)))[1]), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=True):
            with self.assertRaises(WebError):
                self.sync._post_upsert({"items": [], "deleted": []})
        self.assertEqual(len(calls), 1)

        # Non-transient 403 is never fast-retried.
        calls.clear()
        waits.clear()
        with mock.patch.object(self.sync.client, "request", side_effect=lambda *a, **kw: (calls.append(a[:2]), (_ for _ in ()).throw(WebError("http 403", 403)))[1]), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", side_effect=lambda s: (waits.append(s), False)[1]):
            with self.assertRaises(WebError):
                self.sync._post_upsert({"items": [], "deleted": []})
        self.assertEqual(len(calls), 1)
        self.assertEqual(waits, [])

    def test_push_hot_and_touch_once_route_through_post_upsert_and_recover(self):
        self.topic()
        calls = []
        orig_request = self.sync.client.request

        def flaky_once(method, path, body=None, **kw):
            calls.append((method, path))
            if path == "/sync/upsert" and len([p for _, p in calls if p == "/sync/upsert"]) == 1:
                raise WebError("ConnectionResetError", 0)
            return orig_request(method, path, body, **kw)

        with mock.patch.object(self.sync.client, "request", side_effect=flaky_once), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False):
            sent = self.sync.push_hot()
        self.assertGreater(sent, 0)
        self.assertEqual(self.sync.transient_log.retried_ok, 1)

        # touch_once also recovers from a single transient 502.
        calls.clear()

        def flaky_touch(method, path, body=None, **kw):
            calls.append((method, path))
            if path == "/sync/upsert" and len([p for _, p in calls if p == "/sync/upsert"]) == 1:
                raise WebError("http 502", 502)
            return orig_request(method, path, body, **kw)

        self.sync.touch_soon([TOPIC])
        self.sync.sent.pop(("topic", TOPIC), None)
        with mock.patch.object(self.sync.client, "request", side_effect=flaky_touch), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False):
            touched = self.sync.touch_once()
        self.assertGreater(touched, 0)
        self.assertEqual(self.sync.transient_log.retried_ok, 2)

    def test_inbox_never_auto_retries_and_preserves_t188_lookback(self):
        # Guardrail: inbox is NOT in PUSH_TRANSIENT_LOG_LABELS and never auto-retries on transient errors.
        self.assertNotIn("inbox", app_web.PUSH_TRANSIENT_LOG_LABELS)
        self.sync._inbox_after = 10
        seen_paths = []

        def fail_inbox(method, path, body=None, **kw):
            seen_paths.append((method, path))
            raise WebError("TimeoutError", 0)

        with mock.patch.object(self.sync.client, "request", side_effect=fail_inbox), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False):
            with self.assertRaises(WebError):
                self.sync.inbox_once()
        self.assertEqual(len(seen_paths), 1)
        self.assertEqual(seen_paths[0][0], "GET")
        self.assertIn("/sync/inbox?after=10&limit=100", seen_paths[0][1])
        self.assertIn("&lookback=1", seen_paths[0][1])  # T188 lookback=1 preserved.

        # Non-idempotent /sync/ack is also never retried via _post_upsert.
        self.topic()
        self.web.op("say", 11, "op-b4-1", TOPIC, text="不重发")
        ack_calls = []
        orig_request = self.sync.client.request

        def fail_ack(method, path, body=None, **kw):
            if path == "/sync/ack":
                ack_calls.append(path)
                raise WebError("http 502", 502)
            return orig_request(method, path, body, **kw)

        self.sync._inbox_after = 0
        with mock.patch.object(self.sync.client, "request", side_effect=fail_ack), \
                mock.patch.object(self.sync.runtime.shutdown, "wait", return_value=False):
            with self.assertRaises(WebError):
                self.sync.inbox_once()
        self.assertEqual(len(ack_calls), 1)

    def test_transient_push_logs_suppress_short_streaks_and_surface_three_in_a_row(self):
        clock = [100.0]
        self.sync.transient_log = app_web.TransientLog(self.runtime.log, every=300.0, clock=lambda: clock[0])

        # 2 transient push failures then recovery: no explicit "failed" or "recovered" spam.
        step_calls = [0]

        def two_blips():
            step_calls[0] += 1
            if step_calls[0] <= 2:
                raise WebError("http 502", 502)
            return 0

        waits = []

        def fake_wait(seconds):
            waits.append(seconds)
            if step_calls[0] >= 3:
                self.runtime.shutdown.set()
            return self.runtime.shutdown.is_set()

        self.runtime.shutdown.wait = fake_wait
        self.sync.loop("push", two_blips, lambda: 1)
        self.assertFalse(any("web sync push failed" in line for line in self.logs), self.logs)
        self.assertFalse(any("web sync push recovered" in line for line in self.logs), self.logs)
        self.assertEqual(self.sync.transient_log.suppressed, 2)

        # Window elapses -> aggregated summary line emitted once.
        clock[0] += 301.0
        self.assertTrue(self.sync.transient_log.flush())
        summary_lines = [line for line in self.logs if "web sync push transient summary" in line]
        self.assertEqual(len(summary_lines), 1)
        self.assertIn("suppressed=2", summary_lines[0])
        self.assertIn("http 502=2", summary_lines[0])

        # 3 consecutive transient failures -> explicit failed (3), then explicit recovered.
        self.logs.clear()
        self.runtime.shutdown.clear()
        step_calls[0] = 0

        def three_blips():
            step_calls[0] += 1
            if step_calls[0] <= 3:
                raise WebError("TimeoutError", 0)
            return 0

        def fake_wait_3(seconds):
            if step_calls[0] >= 4:
                self.runtime.shutdown.set()
            return self.runtime.shutdown.is_set()

        self.runtime.shutdown.wait = fake_wait_3
        self.sync.loop("push", three_blips, lambda: 1)
        self.assertTrue(any("web sync push failed (3):" in line for line in self.logs), self.logs)
        self.assertTrue(any("web sync push recovered" in line for line in self.logs), self.logs)

    def test_transient_log_flushes_summary_on_run_push_exit(self):
        self.sync.transient_log.note_retry_ok(WebError("TimeoutError", 0))
        self.sync.transient_log.note_retry_failed(WebError("http 502", 502))
        self.runtime.shutdown.set()
        self.sync.run_push()
        summary = [line for line in self.logs if "web sync push transient summary" in line]
        self.assertEqual(len(summary), 1)
        self.assertIn("retried_ok=1", summary[0])
        self.assertIn("retried_failed=1", summary[0])


if __name__ == "__main__":
    unittest.main()
