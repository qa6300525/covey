"""T188 S11 Python client tests: /sync/inbox lookback=1 query and idempotent late-commit handling."""
from __future__ import annotations

import threading
import time
import unittest
from unittest import mock

from covey.app.web import web_sync as app_web

from test_web_sync import TOPIC, WebCase


def _wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class InboxLookbackClientTest(WebCase):
    """Bridge requests lookback=1 whenever after > 0 so the server can surface late-committed lower-seq rows."""

    def test_lookback_flag_sent_only_when_after_positive(self):
        self.topic()
        # First poll starts at after=0: no lookback=1 needed.
        self.sync.inbox_once()
        first_path = [path for _, path, _ in self.web.seen if path.startswith("/sync/inbox")][-1]
        self.assertIn("after=0", first_path)
        self.assertNotIn("lookback=1", first_path)

        # After acknowledging seq=10, after advances to 10 -> next poll includes lookback=1.
        self.web.op("seen", 10, "op-seq-10", TOPIC)
        self.sync.inbox_once()
        self.assertEqual(self.sync.ledger.after(), 10)

        self.sync.inbox_once()
        next_path = [path for _, path, _ in self.web.seen if path.startswith("/sync/inbox")][-1]
        self.assertIn("after=10", next_path)
        self.assertIn("lookback=1", next_path)

    def test_lookback_combines_with_skip_and_handles_late_lower_seq_idempotently(self):
        self.topic()
        self.web.op("seen", 10, "op-seq-10", TOPIC)
        self.sync.inbox_once()
        self.assertEqual(self.sync.ledger.after(), 10)

        # Simulate a slow in-flight op at seq=11 while a late-committed lower-seq op (seq=9) is returned.
        release = threading.Event()
        ran = []

        def run(row):
            ran.append((row["seq"], row["op_id"]))
            if row["op_id"] == "op-seq-11":
                release.wait(5)
            return "done", "ok"

        self.web.waited, self.web.skips = True, True
        self.web.op("say", 11, "op-seq-11", "other-topic", text="slow")
        with mock.patch.object(app_web, "OP_WAIT", 0), mock.patch.object(self.sync.ops, "run", side_effect=run):
            self.sync.inbox_once()
            # Late-committed lower seq=9 appears while seq=11 is in flight.
            late_payload = {"items": [{"op_id": "op-late-9", "seq": 9, "kind": "seen", "topic_key": TOPIC, "payload": {}}],
                            "max_seq": 11}
            asked = []
            orig_req = self.sync._request_with_429_retry

            def intercept(method, path, body=None):
                if method == "GET" and path.startswith("/sync/inbox"):
                    asked.append(path)
                    return late_payload
                return orig_req(method, path, body)

            with mock.patch.object(self.sync, "_request_with_429_retry", side_effect=intercept):
                self.sync.inbox_once()
            self.assertEqual(len(asked), 1)
            self.assertIn("lookback=1", asked[0])
            self.assertIn("skip=11", asked[0])
            self.assertTrue(_wait_for(lambda: any(a["op_id"] == "op-late-9" for a in self.web.acks)))
            release.set()
            self.assertTrue(_wait_for(lambda: any(a["op_id"] == "op-seq-11" for a in self.web.acks)))

        self.assertIn((9, "op-late-9"), ran)
        self.assertIn((11, "op-seq-11"), ran)
        self.assertEqual(self.sync.ledger.after(), 11)


if __name__ == "__main__":
    unittest.main()
