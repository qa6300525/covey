"""Regression tests for the 6 performance P0 fixes (T140)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app import web_collect, web_live_events
from covey.core import model_council, process, procfs, queued_inputs, sqlite_cache, store, web_ended
from covey.core.state import write_json


class P01HotLoopScanCacheTest(unittest.TestCase):
    def test_council_active_topic_ids_cached_and_not_n_plus_1(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            for i in range(6):
                tdir = state / "topics" / f"t{i}" / "councils"
                tdir.mkdir(parents=True)
                write_json(tdir / "c1.json", {"id": "c1", "status": "done", "created_at": 1.0, "updated_at": 1.0})
            orig_read = model_council.read_object
            reads = 0

            def counting_read(p):
                nonlocal reads
                reads += 1
                return orig_read(p)

            with mock.patch.object(model_council, "read_object", side_effect=counting_read):
                first = model_council.active_topic_ids(state)
                self.assertEqual(first, set())
                first_reads = reads
                # Second call without any mtime/file change must hit cache (0 disk JSON reads).
                second = model_council.active_topic_ids(state)
                self.assertEqual(second, set())
                self.assertEqual(reads, first_reads, "active_topic_ids re-read disk despite no changes")

    def test_queued_inputs_list_items_cached_when_unchanged(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            qpath = queued_inputs.queue_path(state, "t1")
            qpath.parent.mkdir(parents=True)
            write_json(qpath, [{"id": "q1", "text": "hi", "updated_at": 1.0}])
            orig_read = queued_inputs.read_json
            reads = 0

            def counting_read(p, *a, **kw):
                nonlocal reads
                reads += 1
                return orig_read(p, *a, **kw)

            with mock.patch.object(queued_inputs, "read_json", side_effect=counting_read):
                r1 = queued_inputs.list_items(state, "t1")
                self.assertEqual(len(r1), 1)
                r2 = queued_inputs.list_items(state, "t1")
                self.assertEqual(len(r2), 1)
                self.assertEqual(reads, 1, "list_items re-read unchanged queued-inputs.json")

    def test_web_collect_inputs_does_not_reread_ended_json_per_topic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_test"
            (state / "web").mkdir(parents=True)
            write_json(web_ended.path(state), {chat: {"t1": {"at": 1.0, "job": 1}, "t2": {"at": 1.0, "job": 1}}})
            env = mock.MagicMock()
            env.state_dir = state
            col = web_collect.Collector(env, log=lambda *a: None)
            col.look_inputs(state, chat)
            with mock.patch.object(web_ended, "entry", side_effect=AssertionError("per-topic web_ended.entry disk read")):
                col.inputs(state, chat, "t1", [{"key": "j1", "status": "done", "job_id": 1}])
                col.inputs(state, chat, "t2", [{"key": "j2", "status": "done", "job_id": 1}])


class P02StoreIndexTest(unittest.TestCase):
    def test_selected_uses_index_without_copying_all_fields_and_incremental_update_skips_reindex(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "jobs"
            d.mkdir()
            for i in range(40):
                write_json(d / f"j{i:03d}.json", {
                    "job_id": i, "topic_id": f"t{i % 10}", "chat_id": "c1", "status": "done", "updated_at": float(i),
                })
            s = store.JsonDirectoryStore(d)
            s.warm()
            # 1. Incremental update of a single record must not trigger full _reindex().
            reindex_calls = 0
            orig_reindex = s._reindex

            def counted_reindex():
                nonlocal reindex_calls
                reindex_calls += 1
                return orig_reindex()

            s._reindex = counted_reindex  # type: ignore[method-assign]
            write_json(d / "j000.json", {
                "job_id": 0, "topic_id": "t0", "chat_id": "c1", "status": "running", "updated_at": 999.0,
            })
            s._reread(["j000.json"])
            self.assertEqual(reindex_calls, 0, "Single-record reread triggered full _reindex()")
            # Index must reflect the updated status accurately.
            self.assertEqual(s._selected({"status": "running"}), {"j000.json"})
            self.assertNotIn("j000.json", s._selected({"status": "done"}))
            self.assertEqual(s._selected({"topic_id": "t0", "status": "running"}), {"j000.json"})
            self.assertEqual(s._selected({"status": "nonexistent"}), set())

            # 2. _selected with filters must not iterate over all self.fields keys.
            class TrackingDict(dict):
                def __init__(self, *a, **kw):
                    super().__init__(*a, **kw)
                    self.iter_count = 0

                def __iter__(self):
                    self.iter_count += 1
                    return super().__iter__()

            tracked = TrackingDict(s.fields)
            s.fields = tracked
            got = s._selected({"status": "running"})
            self.assertEqual(got, {"j000.json"})
            self.assertEqual(tracked.iter_count, 0, "_selected iterated all self.fields instead of starting from index bucket")


class P03SqliteCrossThreadPoolTest(unittest.TestCase):
    def test_concurrent_threads_beyond_max_conns_never_close_live_thread_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "jobs"
            d.mkdir()
            p = d / "a.json"
            raw = b'{"ok": 1}'
            p.write_bytes(raw)
            st = p.stat()
            sqlite_cache.put_record(d, "a.json", st.st_ino, st.st_mtime_ns, st.st_size, raw)

            n_threads = sqlite_cache._MAX_CONNS + 12
            barrier = threading.Barrier(n_threads)
            errors: list[BaseException] = []
            conns: list[object] = []
            lock = threading.Lock()

            def worker(idx: int) -> None:
                try:
                    conn = sqlite_cache._connect(d)
                    self.assertIsNotNone(conn)
                    with lock:
                        conns.append(conn)
                    # Wait until all threads have opened connections (exceeding _MAX_CONNS).
                    barrier.wait(timeout=10)
                    # Now every thread uses the connection it obtained earlier.
                    row = conn.execute("SELECT name FROM records WHERE name = ?", ("a.json",)).fetchone()
                    if row != ("a.json",):
                        raise AssertionError(f"thread {idx} got unexpected row: {row}")
                except BaseException as exc:
                    with lock:
                        errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(n_threads)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)
            self.assertEqual(errors, [], f"Cross-thread pool eviction broke live connections: {errors[:3]}")


class P05LiveEventsIncrementalReadTest(unittest.TestCase):
    def test_incremental_append_does_not_reread_whole_tail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sid = "sess-inc"
            tpath = base / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
            tpath.parent.mkdir(parents=True)
            lines = [
                json.dumps({"type": "USER_INPUT", "content": "hi"}),
                *[json.dumps({"type": "PLANNER_RESPONSE", "created_at": 100.0 + i, "thinking": f"t{i} " + "x" * 200}) for i in range(50)],
            ]
            tpath.write_text("\n".join(lines) + "\n", encoding="utf-8")
            job = {"session_id": sid, "sessions_dir": str(base / "sessions")}

            ev1 = web_live_events.read_agy_live_events(job)
            self.assertEqual(len(ev1), 50)

            # Append 1 small line (~80 bytes) while file is >12KB.
            appended = json.dumps({"type": "PLANNER_RESPONSE", "created_at": 200.0, "content": "final delta"}) + "\n"
            with tpath.open("a", encoding="utf-8") as f:
                f.write(appended)

            bytes_read = 0
            orig_open = Path.open

            class CountingFile:
                def __init__(self, inner):
                    self._inner = inner

                def read(self, *a, **kw):
                    nonlocal bytes_read
                    data = self._inner.read(*a, **kw)
                    bytes_read += len(data)
                    return data

                def __getattr__(self, name):
                    return getattr(self._inner, name)

                def __enter__(self):
                    self._inner.__enter__()
                    return self

                def __exit__(self, *a):
                    return self._inner.__exit__(*a)

            def spy_open(self_path, *a, **kw):
                return CountingFile(orig_open(self_path, *a, **kw))

            with mock.patch.object(Path, "open", spy_open):
                ev2 = web_live_events.read_agy_live_events(job)

            self.assertEqual(len(ev2), 51)
            self.assertEqual(ev2[-1]["text"], "final delta")
            self.assertLess(bytes_read, 1024, f"Expected incremental read (<1KB), but read {bytes_read} bytes")

            # T162: a resumed job must not inherit the old response or reset on a follow-up.
            job["created_at"] = tpath.stat().st_mtime + 1
            self.assertEqual(web_live_events.read_agy_live_events(job), [])
            for kind in ("PLANNER_RESPONSE", "USER_INPUT"):
                with tpath.open("a") as stream:
                    print(json.dumps({"type": kind, "created_at": job["created_at"] + 1, "content": "progress"}), file=stream)
                self.assertEqual([e["text"] for e in web_live_events.read_agy_live_events(job)], ["progress"])


class P06DarwinNoPsHotPathTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS-only libproc hot path check")
    def test_darwin_stat_and_process_identity_do_not_spawn_ps(self) -> None:
        pid = os.getpid()
        with mock.patch.object(procfs, "_exec_ps", side_effect=AssertionError("ps spawned on Darwin hot path")):
            row = procfs.stat_with_uid(pid)
            self.assertIsNotNone(row)
            uid, st = row
            self.assertEqual(uid, os.getuid())
            self.assertGreater(st.start_ticks, 0)
            self.assertEqual(procfs.is_zombie_or_gone(pid), False)
            ident1 = process.process_identity(pid)
            ident2 = process.process_identity(pid)
            self.assertIsNotNone(ident1)
            self.assertEqual(ident1, ident2)


if __name__ == "__main__":
    unittest.main()
