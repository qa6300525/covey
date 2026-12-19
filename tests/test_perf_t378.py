"""Regression and contract tests for T378 P0/P1 backend & sync engine 10x speedup."""
from __future__ import annotations

import base64
import gzip
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import memory_turn, web_files, web_push_client, web_sync as app_web
from covey.core import board_read, exec_targets, projects, queued_inputs, store, trace_store, web_sync
from covey.core.longtask import TaskMonitor
from covey.core.serving import LoopbackServer
from covey.core.updates import CoalescedUpdates
from covey.feishu import message_read, sdk
from support import make_job


class StoreP0Tests(unittest.TestCase):
    def test_store_lru_max_env_carried_fields_and_readonly_query(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "jobs"
            root.mkdir()
            (root / "j1.json").write_text(
                json.dumps({
                    "key": "j1", "chat_id": "c1", "topic_id": "t1", "status": "done",
                    "updated_at": "2026-12-16T00:00:00Z", "created_at": "2026-12-15T23:59:00Z",
                    "ended_at": "2026-12-16T00:00:00Z", "delivered_at": "2026-12-16T00:00:01Z",
                    "harness": "agy", "harness_id": "agy", "nested": {"v": 1},
                }),
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"COVEY_STORE_LRU_MAX": "4096"}):
                s = store.JsonDirectoryStore(root)
                self.assertEqual(s.max_records, 4096)
                self.assertTrue(s.carries("created_at"))
                self.assertTrue(s.carries("ended_at"))
                self.assertTrue(s.carries("delivered_at"))
                self.assertTrue(s.carries("harness"))
                self.assertTrue(s.carries("harness_id"))
                ro = s.query(chat_id="c1", readonly=True)
                rw = s.query(chat_id="c1", readonly=False)
                self.assertEqual(len(ro), 1)
                self.assertEqual(len(rw), 1)
                # Mutating a normal (copy) result does not corrupt the readonly cached object.
                rw[0][1]["nested"]["v"] = 999
                self.assertEqual(s.query(chat_id="c1", readonly=True)[0][1]["nested"]["v"], 1)
                self.assertTrue(board_read.has_topics(Path(tmp), "c1"))
                self.assertFalse(board_read.has_topics(Path(tmp), "c_missing"))
            # Clamping matches docs/configuration.md (64..262144).
            with mock.patch.dict(os.environ, {"COVEY_STORE_LRU_MAX": "8"}):
                self.assertEqual(store._default_lru_max(), 64)
            with mock.patch.dict(os.environ, {"COVEY_STORE_LRU_MAX": "9999999"}):
                self.assertEqual(store._default_lru_max(), 262144)

    def test_projects_records_dir_stamp_shortcut_and_invalidation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            p1, _ = projects.create(state, {"id": "proj0001", "chat_id": "c1", "title": "专项一", "goal": "目标", "lead_topic": "t1"})
            first = projects.records(state, "c1")
            self.assertEqual(len(first), 1)
            with mock.patch("covey.core.projects.read_object", side_effect=AssertionError("should hit cache")):
                second = projects.records(state, "c1")
            self.assertEqual(len(second), 1)
            self.assertEqual(second[0]["id"], p1["id"])
            def _rename(r):
                r["title"] = "专项一改"
                return r
            projects.update(state, p1["id"], _rename)
            third = projects.records(state, "c1")
            self.assertEqual(third[0]["title"], "专项一改")


class FeishuSdkP0Tests(unittest.TestCase):
    def test_token_disk_cache_shared_across_clients_with_0600_perms(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"COVEY_DATA_HOME": tmp}):
                c1 = sdk._Client("cli_test_app", "sec_dummy", "https://open.feishu.cn")
                calls = []

                def fake_send(method, url, **kwargs):
                    calls.append(url)
                    return SimpleNamespace(
                        status_code=200,
                        content=json.dumps({"code": 0, "tenant_access_token": "t-shared-xyz", "expire": 7200}).encode(),
                        json=lambda: {"code": 0, "tenant_access_token": "t-shared-xyz", "expire": 7200},
                    )

                c1.send = fake_send
                tok1 = c1.tenant_token()
                self.assertEqual(tok1, "t-shared-xyz")
                self.assertEqual(len(calls), 1)
                cache_path = sdk._token_cache_path("cli_test_app", "https://open.feishu.cn", "sec_dummy")
                self.assertIsNotNone(cache_path)
                self.assertTrue(cache_path.is_file())
                self.assertEqual(stat.S_IMODE(cache_path.stat().st_mode), 0o600)

                # Second client (simulating fresh task runner process) reuses disk cache with zero HTTP calls.
                c2 = sdk._Client("cli_test_app", "sec_dummy", "https://open.feishu.cn")
                c2.send = mock.Mock(side_effect=AssertionError("should reuse cached token"))
                tok2 = c2.tenant_token()
                self.assertEqual(tok2, "t-shared-xyz")

    def test_download_resource_uses_sdk_fast_path_when_available(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            media_dir = Path(tmp) / "media"
            with mock.patch.object(sdk, "download_resource_bytes", return_value=(b"PNG-DATA", "")) as dl, \
                 mock.patch.object(message_read, "run_cli", side_effect=AssertionError("should not invoke lark-cli")):
                media = message_read.download_resource(
                    message_id="om_1", file_key="img_1", kind="image", media_dir=media_dir, profile=None,
                )
            p = Path(media.local_path)
            self.assertTrue(p.is_file())
            self.assertEqual(p.read_bytes(), b"PNG-DATA")
            dl.assert_called_once()


class WebFilesAndPushClientP0Tests(unittest.TestCase):
    def test_web_files_fetch_concurrent_preserves_order_and_rejects_partial_failure(self) -> None:
        parts = [f"part-{i:02d}-".encode() * 10 for i in range(10)]
        full = b"".join(parts)
        active = 0
        peak = 0
        lock = threading.Lock()

        def fetch(method, path):
            nonlocal active, peak
            if "/sync/upload?" in path:
                return {"id": "u1", "name": "demo.bin", "mime": "application/octet-stream", "size": len(full), "parts": len(parts), "done": True}
            idx = int(path.split("&n=")[1])
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.02)
            with lock:
                active -= 1
            return {"n": idx, "data": base64.b64encode(parts[idx]).decode()}

        with tempfile.TemporaryDirectory() as tmp:
            res = web_files.fetch(fetch, Path(tmp), [{"id": "u1", "name": "demo.bin", "mime": "application/octet-stream", "size": len(full)}])
            self.assertEqual(len(res), 1)
            self.assertEqual(Path(res[0].path).read_bytes(), full)
            self.assertGreaterEqual(peak, 2)

            def failing_fetch(method, path):
                if "/sync/upload?" in path:
                    return {"id": "u2", "name": "bad.bin", "mime": "application/octet-stream", "size": len(full), "parts": len(parts), "done": True}
                idx = int(path.split("&n=")[1])
                if idx == 5:
                    raise RuntimeError("boom")
                return {"n": idx, "data": base64.b64encode(parts[idx]).decode()}

            with self.assertRaises(RuntimeError):
                web_files.fetch(failing_fetch, Path(tmp), [{"id": "u2", "name": "bad.bin", "mime": "application/octet-stream", "size": len(full)}])
            self.assertFalse(any("bad.bin" in p.name for p in Path(tmp).iterdir()))

    def test_no_proxy_merges_uppercase_and_gzip_415_downgrades(self) -> None:
        with mock.patch.dict(os.environ, {"HTTPS_PROXY": "http://127.0.0.1:8888", "NO_PROXY": "api.internal.local", "no_proxy": "localhost"}, clear=False):
            self.assertFalse(web_push_client._uses_https_proxy("api.internal.local"))
            self.assertFalse(web_push_client._uses_https_proxy("localhost"))
            self.assertTrue(web_push_client._uses_https_proxy("external.example.com"))

        seen_encodings = []

        def handler(req, body):
            enc = str(req.headers.get("Content-Encoding") or "").lower()
            seen_encodings.append(enc)
            if enc == "gzip":
                req.send_response(415)
                req.send_header("Content-Length", "2")
                req.end_headers()
                req.wfile.write(b"{}")
                return
            payload = gzip.compress(json.dumps({"ok": True, "echo_len": len(body)}).encode())
            req.send_response(200)
            req.send_header("Content-Encoding", "gzip")
            req.send_header("Content-Length", str(len(payload)))
            req.end_headers()
            req.wfile.write(payload)

        with LoopbackServer(handler, "gz-415") as server, tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "web.key"
            key_file.write_text("secret-key", encoding="utf-8")
            cfg_file = Path(tmp) / "web.json"
            cfg_file.write_text(json.dumps({"base_url": server.base_url, "key_file": str(key_file)}), encoding="utf-8")
            with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(cfg_file), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                client = web_push_client.Client()
                big_body = {"blob": "x" * 4096}
                res1 = client.request("POST", "/sync/upsert", big_body)
                res2 = client.request("POST", "/sync/upsert", big_body)
                client.close()
        self.assertTrue(res1["ok"] and res2["ok"])
        # First call attempted gzip -> 415 -> downgraded to raw JSON; second call skipped gzip directly.
        self.assertEqual(seen_encodings, ["gzip", "", ""])

    def test_web_push_client_bounded_concurrency_preserves_t378_parallel_throughput(self) -> None:
        """IMP-013: bounded semaphore caps 12+ concurrent pushes at MAX_CONCURRENT_REQUESTS (4)
        while preserving T378 parallel throughput (never restoring global serial post_lock)."""
        from concurrent.futures import ThreadPoolExecutor

        lock = threading.Lock()
        active = 0
        peak = 0

        def handler(req, _body):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            try:
                time.sleep(0.04)
            finally:
                with lock:
                    active -= 1
            payload = b'{"ok":true}'
            req.send_response(200)
            req.send_header("Content-Length", str(len(payload)))
            req.end_headers()
            req.wfile.write(payload)

        with LoopbackServer(handler, "t378-imp013-conc") as server, tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "web.key"
            key_file.write_text("secret-key", encoding="utf-8")
            cfg_file = Path(tmp) / "web.json"
            cfg_file.write_text(json.dumps({"base_url": server.base_url, "key_file": str(key_file)}), encoding="utf-8")
            with mock.patch.dict(os.environ, {web_sync.CONFIG_ENV: str(cfg_file), "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}):
                client = web_push_client.Client()
                t0 = time.monotonic()
                with ThreadPoolExecutor(max_workers=12) as pool:
                    futs = [
                        pool.submit(client.request, "POST", "/sync/upsert", {"items": [], "deleted": []})
                        for _ in range(12)
                    ]
                    results = [f.result(timeout=5.0) for f in futs]
                elapsed = time.monotonic() - t0
                peak_stat = getattr(client, "stats", {}).get("peak_inflight")
                client.close()
        self.assertTrue(all(r.get("ok") for r in results))
        # Strictly capped at MAX_CONCURRENT_REQUESTS (4), preventing 12-20x BFF bursts.
        self.assertLessEqual(peak, 4)
        self.assertEqual(peak, web_push_client.MAX_CONCURRENT_REQUESTS)
        self.assertEqual(peak_stat, web_push_client.MAX_CONCURRENT_REQUESTS)
        # 12 x 40ms serial would take >= 480ms; 4-way parallel finishes ~120-200ms (must stay < 320ms).
        self.assertLess(elapsed, 0.32)


class LedgerAndConcurrentInboxP0Tests(unittest.TestCase):
    def test_ledger_append_journal_replays_and_compacts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ledger = web_sync.Ledger(state)
            ledger.take("op-1", 1)
            ledger.finish("op-1", "done", "ok")
            ledger.acked(["op-1"])
            self.assertTrue(ledger.journal_path.is_file())
            reloaded = web_sync.Ledger(state)
            self.assertEqual(reloaded.get("op-1"), {"seq": 1, "state": "done", "message": "ok", "acked": True})

            # Trigger compaction exactly at threshold (reloaded already has 3 journal lines; +2 hits 5 and compacts).
            with mock.patch.object(web_sync, "LEDGER_COMPACT_OPS", 5):
                reloaded.take("op-2", 2)
                reloaded.take("op-3", 3)
            self.assertTrue(reloaded.path.is_file())
            self.assertFalse(reloaded.journal_path.exists())
            reloaded2 = web_sync.Ledger(state)
            self.assertEqual(reloaded2.get("op-3")["seq"], 3)

    def test_concurrent_inbox_isolates_pools_orders_same_lane_and_keeps_long_poll(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            runtime = SimpleNamespace(
                access=SimpleNamespace(owner_chat=lambda: "oc_1"),
                log=lambda *_: None,
                shutdown=threading.Event(),
            )
            env = SimpleNamespace(state_dir=state, settings=None, tidy=None)
            sync = app_web.WebSync(runtime, env)
            acks = []
            acks_lock = threading.Lock()
            inbox_queries = []
            outbox = [
                {"seq": 1, "op_id": "op-t1-a", "kind": "seen", "topic_key": "t1", "payload": {}},
                {"seq": 2, "op_id": "op-t1-b", "kind": "dismiss", "topic_key": "t1", "payload": {}},
                {"seq": 3, "op_id": "op-t2-a", "kind": "seen", "topic_key": "t2", "payload": {}},
                {"seq": 4, "op_id": "op-media", "kind": "say", "topic_key": "t3", "payload": {"text": "hi", "files": [{"id": "f1"}]}},
                {"seq": 5, "op_id": "op-io", "kind": "file_preview", "payload": {"path": "/tmp/x"}},
            ]

            def fake_req(method, path, body=None, **kw):
                if method == "GET" and path.startswith("/sync/inbox"):
                    inbox_queries.append(path)
                    items = list(outbox)
                    outbox.clear()
                    return {"items": items, "waited": True}
                if method == "POST" and path == "/sync/ack":
                    with acks_lock:
                        acks.extend(body["results"])
                    return {"ok": True}
                return {"ok": True}

            sync.client.request = fake_req
            t1_order = []
            t2_started = threading.Event()
            io_started = threading.Event()
            t1_started = threading.Event()

            def fake_run(row):
                oid = row["op_id"]
                if oid == "op-t1-a":
                    t1_started.set()
                    time.sleep(0.08)
                    t1_order.append("a")
                elif oid == "op-t1-b":
                    t1_order.append("b")
                elif oid == "op-t2-a":
                    t2_started.set()
                    time.sleep(0.08)
                elif oid == "op-media":
                    time.sleep(0.08)
                elif oid == "op-io":
                    io_started.set()
                return "done", "ok"

            sync.ops.run = fake_run
            # Enqueue queued_inputs on a topic: concurrent=True must NOT clamp wait_ms to 400ms!
            queued_inputs.enqueue_item(state, "t1", "q1", "queued text")

            t0 = time.monotonic()
            fresh = sync.inbox_once(async_slow=True, concurrent=True, wait_ms=8000)
            self.assertEqual(fresh, 5)
            self.assertTrue(sync.inbox_waited)
            self.assertTrue(inbox_queries[-1].endswith("&wait_ms=8000"), inbox_queries[-1])
            # Cross-topic (t2) and IO (file_preview) start immediately while t1-a is sleeping!
            self.assertTrue(t1_started.wait(1.0))
            self.assertTrue(t2_started.wait(1.0))
            self.assertTrue(io_started.wait(1.0))

            sync.close(wait=True)
            elapsed = time.monotonic() - t0
            self.assertEqual(t1_order, ["a", "b"])
            self.assertEqual(len(acks), 5)
            # 3 parallel 80ms tasks should finish well under 3 * 80ms = 240ms if truly concurrent.
            self.assertLess(elapsed, 0.22)

    def test_sync_seq_is_monotonic_across_restarts_and_clock_skew(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            runtime = SimpleNamespace(
                access=SimpleNamespace(owner_chat=lambda: "oc_1"),
                log=lambda *_: None,
                shutdown=threading.Event(),
            )
            env = SimpleNamespace(state_dir=state, settings=None, tidy=None)
            s1 = app_web.WebSync(runtime, env)
            s1.client.settings = lambda: SimpleNamespace(base_url="https://example.invalid")
            stamped1 = s1._stamp_sync_seq([{"type": "topic", "key": "t1", "rev": "r1"}])
            seq1 = stamped1[0]["sync_seq"]
            self.assertGreater(seq1, 10**12)
            self.assertLess(seq1, 2**53 - 1)
            s1.sent[("topic", "t1")] = "r1"
            s1.sent_since = time.time()
            s1.save_sent()
            s1.close(wait=True)

            # Simulate restart with clock skewed backwards by 1 hour: persisted sync_seq keeps monotonicity.
            s2 = app_web.WebSync(runtime, env)
            s2.client.settings = lambda: SimpleNamespace(base_url="https://example.invalid")
            with mock.patch("covey.app.web_sync.time.time", return_value=time.time() - 3600):
                s2.load_sent()
                stamped2 = s2._stamp_sync_seq([{"type": "topic", "key": "t1", "rev": "r2"}])
            seq2 = stamped2[0]["sync_seq"]
            self.assertGreater(seq2, seq1)
            s2.close(wait=True)


class P1StreamingAndWorkerTests(unittest.TestCase):
    def test_coalesced_updates_leading_edge_first_frame_is_immediate(self) -> None:
        done = threading.Event()
        updates = CoalescedUpdates(lambda *_: None, interval=0.5)
        try:
            t0 = time.monotonic()
            updates.submit("first", done.set, urgent=False)
            self.assertTrue(done.wait(1.0))
            first_ms = (time.monotonic() - t0) * 1000
            self.assertLess(first_ms, 100.0)
        finally:
            updates.close(2.0)

    def test_trace_store_incremental_read_and_inode_reset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            snap1 = {"steps": {"s1": {"title": "step1", "status": "running"}}, "started_at": 100}
            trace_store.save_trace(state, "k1", snap1)
            loaded1 = trace_store.load_trace(state, {"key": "k1"})
            self.assertEqual(loaded1["steps"]["s1"]["status"], "running")

            snap2 = {"steps": {"s1": {"title": "step1", "status": "done"}, "s2": {"title": "step2", "status": "running"}}, "started_at": 100}
            trace_store.save_trace(state, "k1", snap2)
            loaded2 = trace_store.load_trace(state, {"key": "k1"})
            self.assertEqual(loaded2["steps"]["s1"]["status"], "done")
            self.assertEqual(loaded2["steps"]["s2"]["title"], "step2")

            # Simulate atomic compaction (new inode, smaller file): must replay cleanly.
            p = trace_store.trace_path(state, "k1")
            tmp_p = p.with_suffix(".tmp")
            tmp_p.write_text(json.dumps({"v": 1, "full": True, "set": [[["s", "s3"], {"title": "compacted"}]]}) + "\n", encoding="utf-8")
            os.replace(tmp_p, p)
            loaded3 = trace_store.load_trace(state, {"key": "k1"})
            self.assertEqual(list(loaded3["steps"]), ["s3"])

    def test_task_monitor_gates_unchanged_2s_disk_writes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            now = [0.0]
            persisted = []
            job = make_job(backend_process=SimpleNamespace(poll=lambda: None))
            monitor = TaskMonitor(
                job, Path(tmp) / "cp.json", lambda *_: None,
                lambda **r: persisted.append(r), lambda *_: True, lambda *_: None, lambda: None,
                clock=lambda: now[0], persist_interval=15.0,
            )
            for t in (0, 2, 4, 6, 8, 10, 12, 14, 16):
                now[0] = float(t)
                monitor.tick()
            # Only t=0 (initial) and t=16 (>= 15s) persist when nothing materially changed.
            self.assertEqual(len(persisted), 2)

    def test_memory_turn_block_with_items_avoids_double_build(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctx = SimpleNamespace(state_dir=Path(tmp), topic_id="t1", workspace_name="covey", chat_id="c1")
            job = SimpleNamespace(topic_id="t1", message_id="m1", job_id=1)
            calls = []
            with mock.patch.object(memory_turn, "active", return_value=True), \
                 mock.patch.object(memory_turn, "build", side_effect=lambda *a, **kw: (calls.append(1), ([], 0))[1]), \
                 mock.patch.object(memory_turn, "upsert_job_record") as upsert:
                text, kept = memory_turn.block_with_items(ctx, job, owner_turn=lambda: True)
                memory_turn.record(ctx, job, lambda: True, kept=kept)
            self.assertEqual(text, "")
            self.assertEqual(len(calls), 1)
            upsert.assert_called_once()

    def test_exec_targets_probe_online_caches_positive_and_invalidates_on_error(self) -> None:
        exec_targets.invalidate_probe_cache()
        calls = []

        def handler(req, _body):
            calls.append(req.path)
            payload = json.dumps({"nodes": [{"node": "mac-1", "online": True}]}).encode()
            req.send_response(200)
            req.send_header("Content-Length", str(len(payload)))
            req.end_headers()
            req.wfile.write(payload)

        with LoopbackServer(handler, "probe-ok") as server, tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "k"
            key_file.write_text("tok", encoding="utf-8")
            target = exec_targets.ExecTarget(
                name="mac", workdir=Path("/w"), node="mac-1",
                relay_url=server.base_url, key_file=key_file, direct_relay="on",
            )
            self.assertTrue(exec_targets.probe_online(target)[0])
            self.assertTrue(exec_targets.probe_online(target)[0])
            self.assertEqual(len(calls), 1)
            exec_targets.invalidate_probe_cache(target)
        # Server stopped -> probe returns False and clears cache.
        self.assertFalse(exec_targets.probe_online(target)[0])
        exec_targets.invalidate_probe_cache()


if __name__ == "__main__":
    unittest.main()
