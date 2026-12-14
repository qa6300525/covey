"""Regression tests for T188 S11: Bridge inbox lookback, in_flight exclusion, node isolation and op_id dedup."""

from __future__ import annotations

import tempfile
import threading
import unittest
import urllib.parse
from pathlib import Path

from covey.app.web_sync import WebSync
from covey.core import web_sync


class _LookbackServerStub:
    """In-memory stub mirroring WorkbenchSyncService.inbox lookback/in_flight/node semantics."""

    LOOKBACK = 512

    def __init__(self, *, node: str = "") -> None:
        self.node = node
        self.rows: list[dict] = []
        self.inbox_queries: list[str] = []
        self.acks: list[dict] = []

    def add(self, seq: int, op_id: str, kind: str, *, node: str = "", topic_key: str = "t1", payload: dict | None = None) -> None:
        self.rows.append({
            "seq": seq,
            "op_id": op_id,
            "kind": kind,
            "topic_key": topic_key,
            "node": node,
            "payload": payload or {},
            "state": "new",
            "message": "",
        })

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        if method == "GET" and path.startswith("/sync/inbox"):
            self.inbox_queries.append(path)
            parsed = urllib.parse.urlparse(path)
            qs = urllib.parse.parse_qs(parsed.query)
            after = int((qs.get("after") or ["0"])[0])
            lookback = (qs.get("lookback") or [""])[0] in ("1", "true")
            in_flight_raw = (qs.get("in_flight") or [""])[0]
            exclude = {s.strip() for s in in_flight_raw.split(",") if s.strip()}
            floor = max(0, after - self.LOOKBACK) if (lookback and after > 0) else after
            items = [
                {
                    "seq": r["seq"],
                    "op_id": r["op_id"],
                    "kind": r["kind"],
                    "topic_key": r["topic_key"],
                    "payload": r["payload"],
                }
                for r in sorted(self.rows, key=lambda x: x["seq"])
                if r["state"] == "new"
                and r["seq"] > floor
                and r["node"] == self.node
                and r["op_id"] not in exclude
            ]
            return {"items": items}

        if method == "POST" and path == "/sync/ack":
            for item in (body or {}).get("results") or []:
                self.acks.append(item)
                for r in self.rows:
                    if r["op_id"] == item["op_id"] and r["state"] == "new":
                        r["state"] = item["state"]
                        r["message"] = item["message"]
            return {"ok": True}

        raise AssertionError(f"unexpected request: {method} {path}")


class _FakeRuntime:
    class _Access:
        def owner_chat(self) -> str:
            return "oc_owner"

    access = _Access()

    def log(self, _msg: str) -> None:
        pass


class _FakeCollector:
    def touch(self, _tk: str) -> None:
        pass


class _FakeShared:
    lock = threading.Lock()
    stuck: dict = {}


class _FakeOps:
    def __init__(self, handler) -> None:
        self._handler = handler

    def run(self, row: dict) -> tuple[str, str]:
        return self._handler(row)

    def opened_topic(self, _row: dict) -> str | None:
        return None

    def drain_queued_inputs(self, _state_dir: Path, _chat: str) -> list[str]:
        return []


class TestS11InboxLookback(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_sync(self, server: _LookbackServerStub, handler) -> WebSync:
        runtime = _FakeRuntime()

        class _Env:
            state_dir = self.state

        env = _Env()
        env.runtime = runtime

        sync = object.__new__(WebSync)
        sync.env = env
        sync.ops = _FakeOps(handler)
        sync.runtime = runtime
        sync.client = server
        sync.collector = _FakeCollector()
        sync.shared = _FakeShared()
        sync.wake = threading.Event()
        sync.ledger = web_sync.Ledger(self.state)
        sync._inbox_after = 0
        sync._in_flight_lock = threading.Lock()
        sync._in_flight_ops = set()
        sync._slow_inbox_pool = None
        sync.inbox_waited = False
        sync.settings_due = False
        sync._settings_gen = 0
        sync.tidy_stamps = None
        sync.touch_soon = lambda _t: None
        sync.push_settings = lambda _chat, _now, **_kw: None
        sync.push_tidy = lambda _now: None
        sync.patch_topic = lambda _tk, _kind: None
        sync.patch_project = lambda _pk: None
        return sync

    def test_late_low_seq_recovered_without_duplicating_slow_op_or_stealing_other_node(self) -> None:
        server = _LookbackServerStub(node="")
        ran: list[str] = []
        entered = threading.Event()
        release = threading.Event()

        def handle(row: dict) -> tuple[str, str]:
            op_id = row["op_id"]
            ran.append(op_id)
            if op_id == "op-slow-3":
                entered.set()
                release.wait(timeout=3.0)
            return ("done", "ok")

        sync = self._make_sync(server, handle)

        # 1) High seq=5 commits first; another node's seq=4 is also present
        server.add(5, "op-fast-5", "seen", node="")
        server.add(4, "op-other-4", "seen", node="worker-b")
        self.assertEqual(sync.inbox_once(async_slow=True), 1)
        self.assertEqual(sync._inbox_after, 5)
        self.assertEqual(ran, ["op-fast-5"])

        # 2) Low seq=2 (committed late) + slow seq=3 (in-flight) become visible below cursor=5
        server.add(2, "op-late-2", "seen", node="")
        server.add(3, "op-slow-3", "settings", node="")
        self.assertEqual(sync.inbox_once(async_slow=True), 2)
        self.assertTrue(entered.wait(timeout=2.0))
        self.assertIn("lookback=1", server.inbox_queries[-1])

        # 3) While op-slow-3 is in flight, a new fast op seq=6 arrives:
        #    inbox query passes in_flight=op-slow-3 so slow op is not re-fetched; fast op executes immediately.
        server.add(6, "op-fast-6", "seen", node="")
        self.assertEqual(sync.inbox_once(async_slow=True), 1)
        self.assertIn("in_flight=op-slow-3", server.inbox_queries[-1])

        release.set()
        if sync._slow_inbox_pool is not None:
            sync._slow_inbox_pool.shutdown(wait=True)
            sync._slow_inbox_pool = None

        # 4) Verify every main-node op executed exactly once and worker-b op was untouched
        self.assertEqual(sorted(ran), ["op-fast-5", "op-fast-6", "op-late-2", "op-slow-3"])
        by_id = {r["op_id"]: r["state"] for r in server.rows}
        self.assertEqual(by_id["op-late-2"], "done")
        self.assertEqual(by_id["op-slow-3"], "done")
        self.assertEqual(by_id["op-fast-5"], "done")
        self.assertEqual(by_id["op-fast-6"], "done")
        self.assertEqual(by_id["op-other-4"], "new")


if __name__ == "__main__":
    unittest.main()
