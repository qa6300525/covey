"""A record store that follows the disk on its own thread and takes records as written (core/store.py follow, apply):
the Bridge with the 本机实时通道 on. Its queries read no disk; a read of the disk never puts an older record back."""
from __future__ import annotations

import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.core import store as store_module
from covey.core.state import write_private_text
from covey.core.store import JsonDirectoryStore, listen, unlisten


def record(name, status, revision, **more):
    return {"key": name, "topic_id": "t", "status": status, "revision": revision, **more}


class FollowCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.folder = self.root / "jobs"
        self.folder.mkdir()
        self.store = JsonDirectoryStore(self.folder)  # Not directory_store: atomic_write_bytes leaves it alone.
        self.addCleanup(self.store.unfollow)

    def write(self, name, value):
        """On the disk as another process writes it: the file and its journal line, nothing told to this store."""
        write_private_text(self.folder / name, json.dumps(value))

    def statuses(self, **filters):
        return {path.name: found["status"] for path, found in self.store.query(**filters)}

    def caught_up(self, changed=False):
        """One catch-up of the follow thread, waited for; ``changed``: as if the directory changed (it looks then)."""
        if changed:
            with self.store.lock:
                self.store.signature = object()
        before = self.store.caught_up_at
        self.store.kick.set()
        deadline = time.monotonic() + 10
        while self.store.caught_up_at == before and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertNotEqual(self.store.caught_up_at, before)


class QueriesReadNoDiskTest(FollowCase):
    def test_a_following_store_answers_from_memory_with_the_disk_unreadable(self):
        self.write("a.json", record("a", "queued", 1, job_id=3))
        self.assertEqual(self.statuses(), {"a.json": "queued"})
        self.store.follow(every=3600)
        self.store.apply("a.json", json.dumps(record("a", "running", 2, job_id=3)).encode())
        broken = OSError("the disk hangs")
        with mock.patch.object(store_module.os, "stat", side_effect=broken), \
                mock.patch.object(store_module.os, "scandir", side_effect=broken), \
                mock.patch.object(Path, "stat", side_effect=broken), \
                mock.patch.object(Path, "read_text", side_effect=broken), \
                mock.patch("builtins.open", side_effect=broken):
            self.assertEqual(self.statuses(), {"a.json": "running"})
            self.assertEqual(self.statuses(status="running"), {"a.json": "running"})
            self.assertEqual(self.store.count(status="queued"), 0)
            self.assertEqual(self.store.max_field("job_id"), 3)

    def test_a_stuck_follow_thread_holds_up_no_query(self):
        self.write("a.json", record("a", "queued", 1))
        self.store.query()
        stuck, entered = threading.Event(), threading.Event()
        real = self.store._check

        def hang(now):
            entered.set()
            stuck.wait(10)
            real(now)
        self.addCleanup(stuck.set)
        with mock.patch.object(self.store, "_check", side_effect=hang):
            self.store.follow(every=0.01)
            self.assertTrue(entered.wait(5))
            begun = time.monotonic()
            self.store.apply("a.json", record("a", "running", 2))
            self.assertEqual(self.statuses(), {"a.json": "running"})
            self.assertLess(time.monotonic() - begun, 0.5)
            self.assertGreater(self.store.follow_state()["busy"], 0)


class ApplyOrderTest(FollowCase):
    def setUp(self):
        super().setUp()
        self.write("a.json", record("a", "queued", 1))
        self.store.query()
        self.store.follow(every=3600)

    def test_an_older_revision_is_not_taken_and_an_equal_one_by_its_later_write(self):
        self.assertTrue(self.store.apply("a.json", record("a", "running", 5), mono=10))
        self.assertFalse(self.store.apply("a.json", record("a", "queued", 3), mono=20))
        self.assertFalse(self.store.apply("a.json", record("a", "done", 5), mono=5))
        self.assertTrue(self.store.apply("a.json", record("a", "done", 5, slim=True), mono=11))
        self.assertEqual(self.statuses(), {"a.json": "done"})
        self.assertEqual((self.store.applied, self.store.stale), (2, 2))

    def test_without_a_revision_the_later_write_wins(self):
        self.assertTrue(self.store.apply("n.json", {"topic_id": "t", "status": "x"}, mono=10))
        self.assertFalse(self.store.apply("n.json", {"topic_id": "t", "status": "y"}, mono=9))
        self.assertTrue(self.store.apply("n.json", {"topic_id": "t", "status": "z"}, mono=11))
        self.assertEqual(self.statuses()["n.json"], "z")

    def test_the_index_moves_with_the_record_and_listeners_hear_only_others_writes(self):
        heard = []
        callback = lambda folder, name: heard.append((folder, name))  # noqa: E731
        listen(callback)
        self.addCleanup(unlisten, callback)
        self.store.apply("a.json", record("a", "running", 2))
        self.store.apply("b.json", record("b", "queued", 1), origin="local")
        self.assertEqual(self.statuses(status="running"), {"a.json": "running"})
        self.assertEqual(self.statuses(status="queued"), {"b.json": "queued"})
        self.assertEqual(self.store.count(topic_id="t"), 2)
        self.assertEqual(heard, [("jobs", "a.json")])

    def test_what_is_not_a_record_is_refused(self):
        for name, data in (("../a.json", b"{}"), (".journal", b"{}"), ("a.json", b"[1]"), ("a.json", b"{broken")):
            self.assertFalse(self.store.apply(name, data))
        self.assertEqual(self.statuses(), {"a.json": "queued"})


class TheDiskBehindTest(FollowCase):
    def setUp(self):
        super().setUp()
        self.write("a.json", record("a", "queued", 1))
        self.store.query()
        self.store.follow(every=3600)

    def test_a_read_of_an_older_file_does_not_put_it_back_and_a_newer_one_wins(self):
        self.store.apply("a.json", record("a", "running", 7))
        self.write("a.json", record("a", "queued", 5))  # As an NFS client may still read it.
        self.caught_up(changed=True)
        self.assertEqual(self.statuses(), {"a.json": "running"})
        self.write("a.json", record("a", "done", 8))  # Another writer, not by the channel.
        self.caught_up(changed=True)
        self.assertEqual(self.statuses(), {"a.json": "done"})
        self.assertNotIn("a.json", self.store.ahead)

    def test_a_record_not_on_the_listing_yet_stays_until_the_pin_is_over(self):
        self.store.apply("new.json", record("new", "running", 1))
        with mock.patch.object(store_module, "LIST_SECONDS", -1):  # Every catch-up lists the directory.
            self.caught_up(changed=True)
            self.assertEqual(self.statuses().get("new.json"), "running")
            with mock.patch.object(store_module, "PIN_SECONDS", -1):
                self.caught_up(changed=True)
        self.assertNotIn("new.json", self.statuses())

    def test_another_processs_write_shows_at_the_next_catch_up(self):
        self.write("b.json", record("b", "running", 1))
        self.assertNotIn("b.json", self.statuses())  # The query read nothing.
        self.caught_up(changed=True)  # Directory times are coarse (FRESH_SECONDS): as if the second had passed.
        self.assertEqual(self.statuses()["b.json"], "running")


class BeforeTheFirstCatchUpTest(FollowCase):
    def test_what_came_before_the_first_catch_up_goes_in_after_it_unless_the_disk_is_newer(self):
        self.write("a.json", record("a", "running", 4))
        self.write("b.json", record("b", "queued", 1))
        self.assertFalse(self.store.apply("a.json", record("a", "queued", 3)))
        self.assertFalse(self.store.apply("b.json", record("b", "running", 2)))
        self.store.catch_up()
        self.store.warm()
        self.assertEqual(self.statuses(), {"a.json": "running", "b.json": "running"})


class OffTest(unittest.TestCase):
    def test_a_store_that_does_not_follow_starts_no_thread(self):
        with tempfile.TemporaryDirectory() as root:
            store = JsonDirectoryStore(Path(root) / "jobs")
            (Path(root) / "jobs").mkdir()
            store.query()
            self.assertFalse(store.following)
            self.assertFalse([t for t in threading.enumerate() if t.name.startswith("store-follow-")])


if __name__ == "__main__":
    unittest.main()
