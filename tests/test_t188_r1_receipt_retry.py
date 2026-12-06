"""Regression tests for T188 R1: semantic_search / file_preview ack retry contract."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from covey.app.web_ops import Ops
from covey.app.web_sync import WebSync
from covey.core import web_sync


class _OutboxServerStub:
    """In-memory stub mirroring WorkbenchSyncService.ack conditional update (WHERE state = 'new')."""

    def __init__(self, rows: list[dict], *, fail_first_ack: str | None = None) -> None:
        # fail_first_ack: None | "uncommitted" | "committed_lost_response"
        self.rows: dict[str, dict] = {
            r["op_id"]: {**r, "state": "new", "message": ""}
            for r in rows
        }
        self.fail_first_ack = fail_first_ack
        self.ack_attempts = 0

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        if method == "GET" and path.startswith("/sync/inbox"):
            after = 0
            if "after=" in path:
                after = int(path.split("after=", 1)[1].split("&", 1)[0])
            items = [
                {
                    "seq": r["seq"],
                    "op_id": r["op_id"],
                    "kind": r["kind"],
                    "topic_key": r.get("topic_key"),
                    "project_key": r.get("project_key"),
                    "payload": r.get("payload", {}),
                }
                for r in sorted(self.rows.values(), key=lambda x: x["seq"])
                if r["state"] == "new" and r["seq"] > after
            ]
            return {"items": items}

        if method == "POST" and path == "/sync/ack":
            self.ack_attempts += 1
            results = (body or {}).get("results") or []
            if self.ack_attempts == 1 and self.fail_first_ack == "uncommitted":
                raise RuntimeError("simulated network error before server commit")
            updated = 0
            for item in results:
                row = self.rows.get(item["op_id"])
                if row is not None and row["state"] == "new":
                    row["state"] = item["state"]
                    row["message"] = item["message"]
                    updated += 1
            if self.ack_attempts == 1 and self.fail_first_ack == "committed_lost_response":
                raise RuntimeError("simulated timeout after server commit")
            return {"ok": True, "updated": updated}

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


class TestR1ReceiptRetry(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _make_sync(self, server: _OutboxServerStub) -> WebSync:
        runtime = _FakeRuntime()

        class _Env:
            state_dir = self.state
            topics = None

        env = _Env()
        env.runtime = runtime

        sync = object.__new__(WebSync)
        sync.env = env
        sync.ops = Ops(env)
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
        sync._probe_inbox_pool = None
        sync.inbox_waited = False
        sync.settings_due = False
        sync.tidy_stamps = None
        sync.touch_soon = lambda _t: None
        return sync

    def _wait_pool(self, sync: WebSync) -> None:
        if sync._slow_inbox_pool is not None:
            sync._slow_inbox_pool.shutdown(wait=True)
            sync._slow_inbox_pool = None
        if sync._probe_inbox_pool is not None:
            sync._probe_inbox_pool.shutdown(wait=True)
            sync._probe_inbox_pool = None

    def test_semantic_search_uncommitted_retries_as_explicit_failure_once(self) -> None:
        long_payload = json.dumps(
            {
                "query": "找回执契约",
                "scanned": 12,
                "hits": [{"topic_key": f"tk-{i}", "number": i, "title": "标题" * 20} for i in range(6)],
            },
            ensure_ascii=False,
        )
        server = _OutboxServerStub(
            [{"seq": 10, "op_id": "op-sem-uncommitted", "kind": "semantic_search", "payload": {"query": "找回执契约"}}],
            fail_first_ack="uncommitted",
        )
        sync = self._make_sync(server)
        calls = 0

        def fake_search(*_args, **_kwargs) -> str:
            nonlocal calls
            calls += 1
            return long_payload

        with mock.patch("covey.app.web_semantic_search.semantic_search", side_effect=fake_search):
            sync.inbox_once(async_slow=True)
            self._wait_pool(sync)
            self.assertEqual(server.rows["op-sem-uncommitted"]["state"], "new")

            # Next poll retries ack from ledger without re-running semantic_search
            sync.inbox_once(async_slow=True)
            self._wait_pool(sync)

        self.assertEqual(calls, 1)
        final_row = server.rows["op-sem-uncommitted"]
        self.assertEqual(final_row["state"], "failed")
        self.assertNotIn("semantic_search ok", final_row["message"])
        self.assertTrue(final_row["message"].strip())
        saved = sync.ledger.get("op-sem-uncommitted")
        self.assertTrue(saved["acked"])
        self.assertNotIn("找回执契约", saved["message"])

    def test_semantic_search_committed_lost_response_keeps_json_once(self) -> None:
        long_payload = json.dumps(
            {
                "query": "找回执契约",
                "scanned": 12,
                "hits": [{"topic_key": "tk-1", "number": 1, "title": "标题" * 25}],
            },
            ensure_ascii=False,
        )
        server = _OutboxServerStub(
            [{"seq": 11, "op_id": "op-sem-lost-resp", "kind": "semantic_search", "payload": {"query": "找回执契约"}}],
            fail_first_ack="committed_lost_response",
        )
        sync = self._make_sync(server)
        calls = 0

        def fake_search(*_args, **_kwargs) -> str:
            nonlocal calls
            calls += 1
            return long_payload

        with mock.patch("covey.app.web_semantic_search.semantic_search", side_effect=fake_search):
            sync.inbox_once(async_slow=True)
            self._wait_pool(sync)
            self.assertEqual(server.rows["op-sem-lost-resp"]["state"], "done")

            # Retry hits server WHERE state='new' -> 0 rows updated, preserves original JSON
            sync.inbox_once(async_slow=True)
            self._wait_pool(sync)

        self.assertEqual(calls, 1)
        final_row = server.rows["op-sem-lost-resp"]
        self.assertEqual(final_row["state"], "done")
        self.assertEqual(json.loads(final_row["message"]), json.loads(long_payload))
        self.assertTrue(sync.ledger.get("op-sem-lost-resp")["acked"])

    def test_file_preview_uncommitted_retries_as_explicit_failure_once(self) -> None:
        preview_payload = json.dumps(
            {
                "kind": "text",
                "name": "demo.txt",
                "path": "/tmp/demo.txt",
                "ext": ".txt",
                "size": 1024,
                "content": "SECRET_FILE_BODY_" + ("x" * 800),
            },
            ensure_ascii=False,
        )
        server = _OutboxServerStub(
            [{"seq": 20, "op_id": "op-fp-uncommitted", "kind": "file_preview", "payload": {"path": "/tmp/demo.txt"}}],
            fail_first_ack="uncommitted",
        )
        sync = self._make_sync(server)
        calls = 0

        def fake_preview(*_args, **_kwargs) -> str:
            nonlocal calls
            calls += 1
            return preview_payload

        with mock.patch("covey.app.web_local_ops.file_preview", side_effect=fake_preview):
            with self.assertRaises(RuntimeError):
                sync.inbox_once(async_slow=False)
            self.assertEqual(server.rows["op-fp-uncommitted"]["state"], "new")

            # Next poll retries ack from ledger without re-reading file
            sync.inbox_once(async_slow=False)

        self.assertEqual(calls, 1)
        final_row = server.rows["op-fp-uncommitted"]
        self.assertEqual(final_row["state"], "failed")
        self.assertNotIn("file_preview ok", final_row["message"])
        self.assertTrue(final_row["message"].strip())
        saved = sync.ledger.get("op-fp-uncommitted")
        self.assertTrue(saved["acked"])
        self.assertNotIn("SECRET_FILE_BODY_", saved["message"])

    def test_file_preview_committed_lost_response_keeps_json_once(self) -> None:
        preview_payload = json.dumps(
            {
                "kind": "text",
                "name": "demo.txt",
                "path": "/tmp/demo.txt",
                "ext": ".txt",
                "size": 1024,
                "content": "SECRET_FILE_BODY_" + ("y" * 800),
            },
            ensure_ascii=False,
        )
        server = _OutboxServerStub(
            [{"seq": 21, "op_id": "op-fp-lost-resp", "kind": "file_preview", "payload": {"path": "/tmp/demo.txt"}}],
            fail_first_ack="committed_lost_response",
        )
        sync = self._make_sync(server)
        calls = 0

        def fake_preview(*_args, **_kwargs) -> str:
            nonlocal calls
            calls += 1
            return preview_payload

        with mock.patch("covey.app.web_local_ops.file_preview", side_effect=fake_preview):
            with self.assertRaises(RuntimeError):
                sync.inbox_once(async_slow=False)
            self.assertEqual(server.rows["op-fp-lost-resp"]["state"], "done")

            sync.inbox_once(async_slow=False)

        self.assertEqual(calls, 1)
        final_row = server.rows["op-fp-lost-resp"]
        self.assertEqual(final_row["state"], "done")
        self.assertEqual(json.loads(final_row["message"]), json.loads(preview_payload))
        self.assertTrue(sync.ledger.get("op-fp-lost-resp")["acked"])

    def test_semantic_search_sync_mode_preserves_long_json_and_explicit_retry_failure(self) -> None:
        long_payload = json.dumps(
            {"query": "sync", "scanned": 5, "hits": [{"topic_key": f"t-{i}", "title": "长标题" * 30} for i in range(5)]},
            ensure_ascii=False,
        )
        self.assertGreater(len(long_payload), 600)

        # Online success in sync mode (async_slow=False)
        server_ok = _OutboxServerStub(
            [{"seq": 30, "op_id": "op-sem-sync-ok", "kind": "semantic_search", "payload": {"query": "sync"}}],
        )
        sync_ok = self._make_sync(server_ok)
        with mock.patch("covey.app.web_semantic_search.semantic_search", return_value=long_payload):
            sync_ok.inbox_once(async_slow=False)
        self.assertEqual(server_ok.rows["op-sem-sync-ok"]["state"], "done")
        self.assertEqual(json.loads(server_ok.rows["op-sem-sync-ok"]["message"]), json.loads(long_payload))

        # Uncommitted retry in sync mode
        server_fail = _OutboxServerStub(
            [{"seq": 31, "op_id": "op-sem-sync-fail", "kind": "semantic_search", "payload": {"query": "sync"}}],
            fail_first_ack="uncommitted",
        )
        sync_fail = self._make_sync(server_fail)
        with mock.patch("covey.app.web_semantic_search.semantic_search", return_value=long_payload):
            with self.assertRaises(RuntimeError):
                sync_fail.inbox_once(async_slow=False)
            sync_fail.inbox_once(async_slow=False)
        self.assertEqual(server_fail.rows["op-sem-sync-fail"]["state"], "failed")


if __name__ == "__main__":
    unittest.main()
