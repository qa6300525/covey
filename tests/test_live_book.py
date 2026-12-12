"""The Bridge's copy of running tasks' traces and checkpoints (core/live_book.py, app/turns/live.py CheckpointWatch,
core/checkpoint.py current): put together as the 本机实时通道 brings them, gaps read from the file, the same as the file."""
from __future__ import annotations

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.app.turns import live
from covey.core import checkpoint, live_book, live_channel, trace_store
from covey.core.live_book import LiveBook
from covey.core.trace_store import load_trace, save_trace, trace_path


def snapshot(step_count, note=""):
    steps = {f"s{n}": {"title": f"step {n}", "status": "done" if n < step_count - 1 else "running"} for n in range(step_count)}
    return {"steps": steps, "summary": note}


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class BookCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = self.root / "state"
        (self.state / "traces").mkdir(parents=True)
        self.clock = Clock()
        self.told = []
        self.book = LiveBook(load=lambda key, start, end: trace_store.read_range(self.state, key, start, end),
                             notify=lambda folder, key: self.told.append((folder, key)), clock=self.clock)
        self.addCleanup(live_channel.reset)
        for key in ("om_a", "om_b"):
            self.addCleanup(trace_store.forget, self.state, key)

    def serve(self):
        """This process as the Bridge: its own trace lines go to the book."""
        live_channel.serve_local(self.state, lambda *args: None, self.book.on_trace)

    def from_file(self, key):
        return load_trace(self.state, {"key": key})


class TraceTest(BookCase):
    def test_lines_in_order_make_the_files_snapshot(self):
        self.serve()
        for count in range(1, 6):
            save_trace(self.state, "om_a", snapshot(count, f"n{count}"))
        self.assertEqual(self.book.trace("om_a"), self.from_file("om_a"))
        self.assertIn(("traces", "om_a"), self.told)

    def test_a_gap_is_read_from_the_file_and_the_lines_after_it_follow(self):
        save_trace(self.state, "om_a", snapshot(1))  # Before the Bridge was there to hear it.
        save_trace(self.state, "om_a", snapshot(2))
        self.serve()
        save_trace(self.state, "om_a", snapshot(3))
        self.assertIsNone(self.book.trace("om_a"))  # Missing its start: the readers read the file meanwhile.
        save_trace(self.state, "om_a", snapshot(4))
        self.book.fill()
        self.assertEqual(self.book.trace("om_a"), self.from_file("om_a"))
        self.assertEqual(self.book.gaps, 1)

    def test_a_compacted_file_starts_the_copy_again(self):
        self.serve()
        with mock.patch.object(trace_store, "COMPACT_MIN_BYTES", 10), mock.patch.object(trace_store, "COMPACT_RATIO", 1):
            for count in range(1, 5):
                save_trace(self.state, "om_a", snapshot(count, "x" * 50 * count))
        self.assertEqual(len(trace_path(self.state, "om_a").read_text().splitlines()), 1)
        self.assertEqual(self.book.trace("om_a"), self.from_file("om_a"))

    def test_a_gap_the_file_cannot_fill_leaves_the_readers_on_the_file_until_a_whole_one(self):
        book = LiveBook(load=lambda *_: None, clock=self.clock)
        book.on_trace("om_b", 10, 20, False, b'{"v":1,"set":[]}\n')
        book.fill()
        self.assertIsNone(book.trace("om_b"))
        line = json.dumps({"v": 1, "full": True, "set": [[["f", "summary"], "whole"]]}).encode() + b"\n"
        book.on_trace("om_b", 0, len(line), True, line)
        self.assertEqual(book.trace("om_b")["summary"], "whole")

    def test_an_ended_tasks_copy_goes_after_a_while(self):
        self.serve()
        save_trace(self.state, "om_a", snapshot(1))
        self.book.on_checkpoint("om_a", "/abs/cp/om_a.json", None, b'{"phase": "p"}')
        self.book.ended("om_a")
        self.clock.now += live_book.BOOK_KEEP + 1
        self.book.on_trace("om_b", 0, 1, False, b"\n")  # Any later message prunes.
        self.assertNotIn("om_a", self.book.traces)
        self.assertIsNone(self.book.checkpoint("/abs/cp/om_a.json"))


class CheckpointTest(BookCase):
    def test_a_running_turn_reads_the_copy_and_an_ended_one_the_file(self):
        path = self.root / "om_a.json"
        path.write_text(json.dumps({"phase": "on disk"}))
        self.book.on_checkpoint("om_a", str(path), None, json.dumps({"phase": "live"}).encode())
        checkpoint.use_live(self.book.checkpoint)
        self.addCleanup(checkpoint.use_live, None)
        self.assertEqual(checkpoint.current({"checkpoint_path": str(path), "status": "running"})["phase"], "live")
        self.assertEqual(checkpoint.current({"checkpoint_path": str(path), "status": "done"})["phase"], "on disk")
        self.assertEqual(checkpoint.current({"checkpoint_path": "", "status": "running"}), {})
        checkpoint.use_live(None)
        self.assertEqual(checkpoint.current({"checkpoint_path": str(path), "status": "running"})["phase"], "on disk")

    def test_a_runner_sends_its_checkpoint_when_it_changes_and_once_more_at_the_end(self):
        sent = []
        fake = mock.Mock(checkpoint=lambda key, path, stamp, body: sent.append((key, json.loads(body)["phase"])))
        path = self.root / "om_a.json"
        path.write_text(json.dumps({"phase": "one"}))
        with mock.patch.object(live.CheckpointWatch, "EVERY", 0.05):
            watch = live.CheckpointWatch(fake, "om_a", path).start()
            deadline = time.monotonic() + 5
            while not sent and time.monotonic() < deadline:
                time.sleep(0.02)
            path.write_text(json.dumps({"phase": "two, longer"}))
            watch.stop()
        self.assertEqual(sent, [("om_a", "one"), ("om_a", "two, longer")])

    def test_checkpoint_watch_skips_symlink_fifo_and_oversized_without_blocking(self):
        import os
        sent = []
        fake = mock.Mock(checkpoint=lambda key, path, stamp, body: sent.append((key, body)))
        target = self.root / "real.json"
        target.write_text(json.dumps({"phase": "secret"}))
        link = self.root / "link.json"
        link.symlink_to(target)
        live.CheckpointWatch(fake, "om_link", link).look()

        fifo = self.root / "pipe.json"
        os.mkfifo(fifo)
        live.CheckpointWatch(fake, "om_fifo", fifo).look()

        huge = self.root / "huge.json"
        huge.write_bytes(b'{"phase":"' + b"x" * (checkpoint.MAX_CHECKPOINT_BYTES + 16) + b'"}')
        live.CheckpointWatch(fake, "om_huge", huge).look()
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
