"""Regression tests for reading archived topic history (.archive/*.jsonl.gz) when active history.jsonl is absent."""
from __future__ import annotations

import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from covey.app import council_shared, web_collect
from covey.core import butler_tracks
from covey.core.butler import butler_topic_id
from covey.core.state import write_json


def _write_gz_history(topic_dir: Path, name: str, rows: list[dict]) -> Path:
    archive_dir = topic_dir / "history.jsonl.archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    target = archive_dir / name
    payload = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    with gzip.open(target, "wt", encoding="utf-8") as fh:
        fh.write(payload)
    return target


def _append_active_history(topic_dir: Path, rows: list[dict]) -> Path:
    topic_dir.mkdir(parents=True, exist_ok=True)
    target = topic_dir / "history.jsonl"
    with target.open("a", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return target


class WebCollectArchiveHistoryTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.state = Path(self._tmp.name)
        (self.state / "topics").mkdir(parents=True, exist_ok=True)
        (self.state / "questions").mkdir(parents=True, exist_ok=True)
        (self.state / "jobs").mkdir(parents=True, exist_ok=True)
        self.env = {**os.environ, "COVEY_DATA_HOME": str(self.state)}
        self.collector = web_collect.Collector(self.env)

    def tearDown(self):
        self._tmp.cleanup()

    def test_rows_and_lead_turns_survive_archive_without_active_file(self):
        """When maintenance archives history.jsonl into .archive/*.jsonl.gz and removes the active file,
        rows() and lead turns() must keep owner/agent turns instead of degrading to event-only."""
        lead_topic = "lead-topic-31c38d36"
        pid = "3943c1785c7e"
        tdir = self.state / "topics" / lead_topic
        _write_gz_history(tdir, "1798399797.jsonl.gz", [
            {"role": "user", "content": "帮我看下 AV 效果", "time": "2026-12-27T10:00:00+08:00", "message_id": "om_1"},
            {"role": "assistant", "content": "已排查完成，指标提升 3%。", "time": "2026-12-27T10:01:00+08:00", "message_id": "om_1"},
        ])
        self.assertFalse((tdir / "history.jsonl").exists())

        inbox_dir = self.state / "projects" / pid / "inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        write_json(inbox_dir / "0001.json", {
            "kind": "thread_end",
            "at": 1798372124.0,
            "text": "T592 的任务 #5 完成：已输出结论",
        })
        prec = {"id": pid, "title": "AV效果提升", "state": "active", "lead_topic_id": lead_topic}
        records = [{
            "job_id": 101,
            "key": "om_1",
            "message_id": "om_1",
            "topic_id": lead_topic,
            "status": "done",
            "created_at": "2026-12-27T10:00:00+08:00",
            "updated_at": "2026-12-27T10:01:00+08:00",
        }]

        rows = self.collector.rows(self.state, lead_topic)
        self.assertEqual(len(rows), 2)
        self.assertEqual([r["role"] for r in rows], ["user", "assistant"])

        turns, total = self.collector.turns(
            self.state, lead_topic, records, records[-1], "做完", project=prec, now=1798425200.0
        )
        self.assertEqual(total, 3)
        roles = [t["role"] for t in turns]
        self.assertIn("owner", roles)
        self.assertIn("agent", roles)
        self.assertIn("event", roles)

        # Second read with unchanged archive stamp hits the cache without re-reading gzip files.
        with mock.patch.object(web_collect, "history_lines", side_effect=AssertionError("should use cache")):
            cached_rows = self.collector.rows(self.state, lead_topic)
        self.assertEqual(len(cached_rows), 2)

    def test_append_after_archive_invalidates_rows_inputs_and_hot_inputs(self):
        """Appending a new line after archiving must invalidate rows(), inputs(), and hot_inputs()."""
        chat = "oc_chat_1"
        topic = "topic-archive-append"
        tdir = self.state / "topics" / topic
        _write_gz_history(tdir, "1798300000.jsonl.gz", [
            {"role": "user", "content": "旧问题", "time": "2026-12-27T09:00:00+08:00"},
            {"role": "assistant", "content": "旧回答", "time": "2026-12-27T09:01:00+08:00"},
        ])

        rows_before = self.collector.rows(self.state, topic)
        self.assertEqual(len(rows_before), 2)

        done_records = [{"job_id": 1, "key": "j1", "topic_id": topic, "status": "done"}]
        wait_records = [{"job_id": 2, "key": "j2", "topic_id": topic, "status": "waiting_user"}]
        inp_before = self.collector.inputs(self.state, chat, topic, done_records)
        hot_before = self.collector.hot_inputs(self.state, chat, topic, wait_records)
        self.assertIsNotNone(inp_before)
        self.assertIsNotNone(hot_before)

        # Append new active history.jsonl after archive.
        _append_active_history(tdir, [
            {"role": "user", "content": "新问题", "time": "2026-12-28T10:00:00+08:00"},
            {"role": "assistant", "content": "新回答", "time": "2026-12-28T10:01:00+08:00"},
        ])

        rows_after = self.collector.rows(self.state, topic)
        self.assertEqual([r["content"] for r in rows_after], ["旧问题", "旧回答", "新问题", "新回答"])
        inp_after = self.collector.inputs(self.state, chat, topic, done_records)
        hot_after = self.collector.hot_inputs(self.state, chat, topic, wait_records)
        self.assertNotEqual(inp_before, inp_after)
        self.assertNotEqual(hot_before, hot_after)

    def test_archive_change_and_butler_track_invalidate_inputs(self):
        """Archiving a butler parallel track into .archive/ must change butler inputs()."""
        chat = "oc_butler_chat"
        butler = butler_topic_id(chat)
        track = f"{butler}-track-1"
        track_dir = self.state / "topics" / track
        _append_active_history(track_dir, [
            {"role": "user", "content": "轨道问题", "time": "2026-12-27T11:00:00+08:00"},
        ])

        with mock.patch.object(butler_tracks, "family_ids", return_value=(butler, track)):
            inp1 = self.collector.inputs(self.state, chat, butler, [])
            self.assertIsNotNone(inp1)

            # Archive the track's active file into .archive/ and remove active history.jsonl.
            _write_gz_history(track_dir, "1798399900.jsonl.gz", [
                {"role": "user", "content": "轨道问题", "time": "2026-12-27T11:00:00+08:00"},
            ])
            (track_dir / "history.jsonl").unlink()

            inp2 = self.collector.inputs(self.state, chat, butler, [])
            self.assertIsNotNone(inp2)
            self.assertNotEqual(inp1, inp2)
            self.assertEqual(len(self.collector.rows(self.state, track)), 1)

    def test_no_active_and_no_archive_returns_empty_fast(self):
        """When neither active history.jsonl nor archived segments exist, history_stamp is None and rows is []."""
        topic = "topic-empty"
        tdir = self.state / "topics" / topic
        (tdir / "history.jsonl.archive").mkdir(parents=True, exist_ok=True)
        self.assertIsNone(web_collect.history_stamp(tdir / "history.jsonl"))
        self.assertEqual(self.collector.rows(self.state, topic), [])

    def test_council_shared_excerpt_reads_archived_only_history(self):
        """council_shared.topic_history_excerpt must read archived history when active history.jsonl is absent."""
        topic = "topic-council-archive"
        tdir = self.state / "topics" / topic
        _write_gz_history(tdir, "1798399800.jsonl.gz", [
            {"role": "user", "content": "讨论一下方案 A 和方案 B"},
            {"role": "assistant", "content": "方案 A 更稳妥，风险更低。"},
        ])
        self.assertFalse((tdir / "history.jsonl").exists())
        excerpt = council_shared.topic_history_excerpt(self.state, topic)
        self.assertIn("方案 A", excerpt)
        self.assertIn("风险更低", excerpt)


if __name__ == "__main__":
    unittest.main()
