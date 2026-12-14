"""Tests for Rust orjson fast_json wrapper, SQLite WAL JsonDirectoryStore cache, and SQLite FTS5 trigram search."""
from __future__ import annotations

from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from support.records import state_dir, write_job, write_topic
from covey.app import butler_search, butler_tools
from covey.app.butler_env import ButlerEnv
from covey.core import butler_requests, fast_json, search_index, sqlite_cache, store
from covey.core.history_storage import append_history
from covey.core.state import read_json, write_json, write_private_text


class FastJsonTest(unittest.TestCase):
    def test_roundtrip_non_str_keys_large_ints_and_nan(self) -> None:
        payload = {"中文": "账单测试", "nums": [1, 2, 3], 7: "seven"}
        raw = fast_json.dumps_bytes(payload, sort_keys=True)
        parsed = fast_json.loads(raw)
        self.assertEqual(parsed["中文"], "账单测试")
        self.assertEqual(parsed["7"], "seven")
        # >64-bit integer fallback
        huge = {"big": 1 << 80}
        self.assertEqual(fast_json.loads(fast_json.dumps_bytes(huge)), huge)
        # NaN literal compatibility
        nan_obj = fast_json.loads(b'{"x": NaN}')
        self.assertNotEqual(nan_obj["x"], nan_obj["x"])


class SqliteWalStoreTest(unittest.TestCase):
    def test_write_through_and_cold_process_reads_from_sqlite_without_file_reads(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            jobs_dir = Path(root) / "jobs"
            for i in range(1, 26):
                write_json(jobs_dir / f"k{i}.json", {"key": f"k{i}", "topic_id": f"t{i % 3}", "job_id": i, "status": "done"})
            self.assertFalse((jobs_dir / sqlite_cache.DB_FILENAME).exists())
            self.assertTrue(sqlite_cache.db_path(jobs_dir).is_file())

            # Simulate a brand-new process opening JsonDirectoryStore cold:
            # All 25 records are already in .store.sqlite3 WAL, so Path.read_bytes is NOT called for k*.json!
            file_reads: list[str] = []
            orig_read_bytes = Path.read_bytes

            def spy_read_bytes(self_path: Path) -> bytes:
                if self_path.parent == jobs_dir and self_path.suffix == ".json":
                    file_reads.append(self_path.name)
                return orig_read_bytes(self_path)

            with mock.patch.object(Path, "read_bytes", spy_read_bytes):
                cold_store = store.JsonDirectoryStore(jobs_dir)
                rows = cold_store.query()
            self.assertEqual(len(rows), 25)
            self.assertEqual(file_reads, [])

            # Direct out-of-band file edit invalidates (inode, mtime_ns, size) and reads fresh data
            (jobs_dir / "k5.json").write_text('{"key": "k5", "topic_id": "t2", "job_id": 500, "status": "failed"}', encoding="utf-8")
            fresh_store = store.JsonDirectoryStore(jobs_dir)
            k5 = [r for _, r in fresh_store.query(status="failed")]
            self.assertEqual(len(k5), 1)
            self.assertEqual(k5[0]["job_id"], 500)

            # Deleted file is evicted cleanly
            (jobs_dir / "k5.json").unlink()
            after_del = store.JsonDirectoryStore(jobs_dir)
            self.assertEqual(len(after_del.query()), 24)


class SqliteFtsSearchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.state = state_dir(self)
        self.addCleanup(butler_search._checkpoints.clear)
        self.runtime = SimpleNamespace(
            log=lambda _: None,
            shutdown=threading.Event(),
            access=SimpleNamespace(owner_chat=lambda: "oc_fts"),
        )
        self.env = ButlerEnv(
            self.runtime,
            SimpleNamespace(harnesses={}, default="codex", target=lambda *a: None),
            None,
            None,
            state_dir=self.state,
            profile="unit",
        )

    def test_fts5_trigram_special_chars_and_zero_disk_warm_restart(self) -> None:
        tid = "ab" * 16
        write_topic(self.state, topic_id=tid, chat_id="oc_fts", topic_number=12, harness_id="codex", workspace_name="URM")
        append_history(self.state / "topics" / tid / "history.jsonl", "user", "迁移 SQLite 索引")
        cp_file = self.state / "checkpoints" / "j1.json"
        cp_file.parent.mkdir(parents=True, exist_ok=True)
        write_json(cp_file, {"phase": "完成", "artifacts": ["/opt/urm/a-b:c*test/report.md"]})
        write_job(
            self.state,
            "j1",
            chat_id="oc_fts",
            topic_id=tid,
            job_id=1,
            status="done",
            user_text="请核对 OR NOT 特殊语法与中文检索",
            final_text="已完成 SQLite WAL + FTS5 账单分片优化",
            checkpoint_path=str(cp_file),
            workspace_name="URM",
        )

        # First warm indexes j1 into .search-fts.sqlite3
        self.assertEqual(butler_search.ButlerSearch(self.env).warm(), 1)
        self.assertTrue((self.state / search_index.DB_FILENAME).is_file())

        # Simulate Bridge restart: clear in-memory _checkpoints and verify warm() stays lazy (0 disk reads, empty LRU),
        # while FTS5 search hydrates matching checkpoints on demand from SQLite with 0 disk checkpoint reads!
        butler_search._checkpoints.clear()
        with mock.patch.object(butler_search, "read_checkpoint", side_effect=AssertionError("should not read disk checkpoint")):
            self.assertEqual(butler_search.ButlerSearch(self.env).warm(), 1)
            self.assertEqual(len(butler_search._checkpoints), 0)

            # Verify FTS5 trigram handles CJK, special FTS syntax tokens ("OR NOT", "*", ":"), and 2-char CJK ("分片")
            handlers = {**butler_tools.TOOLS, **butler_search.TOOLS}
            for clue_str in ("账单分片", "分片", "a-b:c*test/report.md", "OR NOT"):
                res = handlers["topics_search"](self.env, butler_requests.Request("r1", "topics_search", {"clues": [clue_str]}, "m1", 0.0))
                self.assertTrue(res["ok"], clue_str)
                self.assertEqual(res["data"]["total"], 1, clue_str)
            self.assertIn(str(cp_file), butler_search._checkpoints)


if __name__ == "__main__":
    unittest.main()
