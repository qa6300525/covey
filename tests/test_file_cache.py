"""The Bridge's copy of the files its web page reads (core/file_cache.py): inside reading() with it enabled no read reaches the
disk once a file was read, this process's writes show at once, a look stuck behind holds up no reader; otherwise as before."""
from __future__ import annotations

import builtins
import collections
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from covey.core import file_cache, web_sync
from covey.core.state import read_json, read_object, write_json


def no_disk():
    """Every way to the disk the copy uses, refused: a read that gets past the copy fails the test."""
    broken = OSError("the disk hangs")
    return [mock.patch.object(file_cache.os, "stat", side_effect=broken),
            mock.patch.object(file_cache.os, "scandir", side_effect=broken),
            mock.patch.object(builtins, "open", side_effect=broken),
            mock.patch.object(Path, "stat", side_effect=broken),
            mock.patch.object(Path, "read_text", side_effect=broken),
            mock.patch.object(Path, "read_bytes", side_effect=broken),
            mock.patch.object(Path, "glob", side_effect=broken),
            mock.patch.object(Path, "is_symlink", side_effect=broken)]


class CacheCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.addCleanup(file_cache.reset)
        self.folder = self.root / "projects"
        self.folder.mkdir()
        write_json(self.folder / "a.json", {"id": "a", "n": 1})
        (self.folder / ".hidden.json").write_text("{}")

    def everything(self):
        with file_cache.reading():
            return (read_object(self.folder / "a.json"), file_cache.stamp(self.folder / "a.json"),
                    [p.name for p in file_cache.paths(self.folder)], file_cache.names(self.folder, dots=False),
                    sorted(file_cache.stamps(self.folder)), file_cache.is_symlink(self.folder / "a.json"))

    def blind(self):
        patches = no_disk()
        for patch in patches:
            patch.start()
        for patch in reversed(patches):
            self.addCleanup(patch.stop)
        return patches


class OffTest(CacheCase):
    def test_not_enabled_the_scope_reads_the_disk_as_before(self):
        first = self.everything()
        self.assertEqual(first[0], {"id": "a", "n": 1})
        self.assertEqual(first[2], sorted(p.name for p in self.folder.glob("*.json")))
        (self.folder / "a.json").write_text(json.dumps({"id": "a", "n": 2}))
        self.assertEqual(self.everything()[0]["n"], 2)
        self.assertIsNone(file_cache.state())
        self.assertFalse([t for t in threading.enumerate() if t.name == "file-cache"])

    def test_enabled_but_outside_the_scope_the_disk_is_read(self):
        file_cache.enable()
        self.everything()
        (self.folder / "a.json").write_text(json.dumps({"id": "a", "n": 3}))
        self.assertEqual(read_object(self.folder / "a.json")["n"], 3)
        self.blind()
        with self.assertRaises(OSError):
            read_json(self.folder / "a.json")


class HotPathTest(CacheCase):
    def test_once_read_nothing_reaches_the_disk(self):
        file_cache.enable()
        self.everything()  # Once listed, a file's stamp comes from its folder's listing: one change of kind, then steady.
        first = self.everything()
        self.blind()
        self.assertEqual(self.everything(), first)
        self.assertEqual(first[2], [".hidden.json", "a.json"])  # As Path.glob('*.json') names them.
        self.assertEqual(first[3], ["a.json"])

    def test_this_processs_write_shows_at_once(self):
        file_cache.enable()
        self.everything()
        before = self.everything()[1]
        write_json(self.folder / "a.json", {"id": "a", "n": 9})
        write_json(self.folder / "c.json", {"id": "c"})
        self.blind()
        found = self.everything()
        self.assertEqual(found[0]["n"], 9)
        self.assertNotEqual(found[1], before)  # A reader that compares stamps reads it again.
        self.assertIn("c.json", found[2])

    def test_another_processs_write_shows_after_a_look(self):
        cache = file_cache.enable()
        self.everything()
        for name, value in (("a.json", {"id": "a", "n": 5}), ("d.json", {})):  # As another process writes: a new file renamed in.
            (self.folder / "new.tmp").write_text(json.dumps(value))
            os.replace(self.folder / "new.tmp", self.folder / name)
        os.utime(self.folder, ns=(time.time_ns(), time.time_ns() + 10**9))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()
        found = self.everything()
        self.assertEqual(found[0]["n"], 5)
        self.assertIn("d.json", found[2])

    def test_a_look_stuck_on_the_disk_holds_up_no_reader(self):
        cache = file_cache.enable()
        self.everything()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hang(path):
            entered.set()
            release.wait(10)
            return None
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        with mock.patch.object(file_cache, "_stamp_of", side_effect=hang):
            thread = threading.Thread(target=cache.round, daemon=True)
            thread.start()
            self.assertTrue(entered.wait(5))
            begun = time.monotonic()
            self.assertEqual(self.everything()[0]["n"], 1)
            self.assertLess(time.monotonic() - begun, 0.5)
            self.assertGreater(cache.state()["busy"], -1)
            release.set()
            thread.join(5)

    def test_a_large_file_is_not_kept(self):
        file_cache.enable()
        with mock.patch.object(file_cache, "MAX_BYTES", 10):
            with file_cache.reading():
                read_json(self.folder / "a.json")
            self.blind()
            with file_cache.reading(), self.assertRaises(OSError):
                read_json(self.folder / "a.json")

    def test_unused_files_are_forgotten(self):
        cache = file_cache.enable()
        self.everything()
        with cache.lock:
            for entry in cache.entries.values():
                entry.used_at -= file_cache.EVICT + 1
        cache.round()
        self.assertEqual(cache.state()["files"], 0)
        self.assertEqual(cache.state()["bytes"], 0)


class HotTest(CacheCase):
    def test_only_a_file_read_look_after_look_is_looked_at_every_second(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        path = self.folder / "a.json"
        cache.stamp(path)
        cache.stamp(path)  # The same look again: not hot.
        entry = cache.entries[str(path)]
        self.assertFalse(entry.hot(now[0]))
        now[0] += 60  # The full pass, a minute later: still not.
        cache.stamp(path)
        self.assertFalse(entry.hot(now[0]))
        now[0] += 1  # The quick look, every second: hot.
        cache.stamp(path)
        self.assertTrue(entry.hot(now[0]))
        now[0] += file_cache.HOT_FOR
        self.assertFalse(entry.hot(now[0]))


class MoreReadersTest(CacheCase):
    def test_a_topics_project_is_asked_of_the_copy(self):
        from covey.core import projects
        state = self.root / "state"
        topic = state / "topics" / "t1"
        topic.mkdir(parents=True)
        write_json(topic / "topic.json", {"project": {"id": projects.new_id(), "role": projects.MEMBER}, "chat_id": "c"})
        file_cache.enable()
        with file_cache.reading():
            first = projects.topic_project(state, "t1")
        self.assertIsNotNone(first)
        self.blind()
        with file_cache.reading():
            self.assertEqual(projects.topic_project(state, "t1"), first)

    def test_a_file_renamed_in_changes_its_stamp_in_the_kept_listing(self):
        cache = file_cache.enable()
        with file_cache.reading():
            before = file_cache.stamps(self.folder)["a.json"]
        (self.folder / "new.tmp").write_text("{}")
        os.replace(self.folder / "new.tmp", self.folder / "a.json")
        os.utime(self.folder, ns=(time.time_ns(), time.time_ns() + 10**9))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()
        with file_cache.reading():
            self.assertNotEqual(file_cache.stamps(self.folder)["a.json"], before)


class HotColdTest(CacheCase):
    def many(self, count, folder="history"):
        where = self.root / folder
        where.mkdir(exist_ok=True)
        for n in range(count):
            (where / f"f{n}.json").write_text(json.dumps({"n": n, "pad": "x" * 100}))
        return where

    def test_the_full_pass_takes_what_is_kept_and_keeps_nothing_new(self):
        cache = file_cache.enable()
        with file_cache.reading():
            read_object(self.folder / "a.json")  # The quick look's: kept.
        where = self.many(50)
        with file_cache.reading(keep=False):
            for n in range(50):
                read_object(where / f"f{n}.json")
                file_cache.stamp(where / f"f{n}.json")
            file_cache.paths(where)
        self.assertEqual(cache.state()["files"], 1)
        used = cache.entries[str(self.folder / "a.json")].used_at
        self.blind()
        with file_cache.reading(keep=False):
            self.assertEqual(read_object(self.folder / "a.json")["n"], 1)  # Taken from what the quick look kept.
        self.assertEqual(cache.entries[str(self.folder / "a.json")].used_at, used)  # Not kept warm by the pass.

    def test_a_tasks_trace_and_checkpoint_are_never_kept(self):
        cache = file_cache.enable()
        for folder in ("traces", "checkpoints"):
            (self.root / folder).mkdir()
            (self.root / folder / "k.json").write_text("{}")
            with file_cache.reading():
                read_object(self.root / folder / "k.json")
                file_cache.stamp(self.root / folder / "k.json")
        self.assertEqual(cache.state()["files"], 0)

    def test_past_the_limits_the_least_used_go_whole_and_the_page_config_stays(self):
        config = self.root / "web.json"
        write_json(config, {"page_url": "https://example.invalid/page"})
        where = self.many(30)
        with mock.patch.object(file_cache, "MAX_ENTRIES", 10), mock.patch.object(file_cache, "MAX_TOTAL", 1500):
            cache = file_cache.enable()
            with mock.patch.object(web_sync, "enabled", return_value=True):
                self.assertTrue(web_sync.page_url(config))
            with file_cache.reading():
                for n in range(30):
                    read_object(where / f"f{n}.json")
            found = cache.state()
            self.assertLessEqual(found["files"], 10)
            self.assertLessEqual(found["bytes"], 1500)
            self.assertGreaterEqual(found["evicted"], 20)
            self.assertEqual(found["pinned"], 1)
            self.assertIn(str(config), cache.entries)
            self.assertIn(str(where / "f29.json"), cache.entries)  # The newest stay.
            self.assertNotIn(str(where / "f0.json"), cache.entries)  # The oldest went whole, not just their bytes.

    def test_the_thread_looks_only_at_what_is_kept_and_not_at_each_file_of_a_listed_folder(self):
        cache = file_cache.enable()
        where = self.many(20)
        with file_cache.reading():
            file_cache.paths(where)
            for n in range(20):
                read_object(where / f"f{n}.json")
                file_cache.stamp(where / f"f{n}.json")
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        looked = []
        real = file_cache._stamp_of
        with mock.patch.object(file_cache, "_stamp_of", side_effect=lambda path: looked.append(path) or real(path)):
            cache.round()
        self.assertEqual(looked, [str(where)])
        self.assertGreaterEqual(cache.state()["round_ms"], 0)


class MissingTest(CacheCase):
    def test_a_file_its_listed_folder_does_not_have_is_neither_read_nor_kept_nor_counted_as_evicted(self):
        cache = file_cache.enable()
        with file_cache.reading():
            file_cache.paths(self.folder)
            before = cache.state()["files"]
            for n in range(20):
                self.assertEqual(read_object(self.folder / f"none{n}.json"), {})
        self.assertEqual(cache.state()["files"], before)
        (self.folder / "a.json").unlink()  # A kept file gone: let go at the next listing, not as an eviction.
        with file_cache.reading():
            read_object(self.folder / "a.json")
        os.utime(self.folder, ns=(time.time_ns(), time.time_ns() + 10**9))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()
        self.assertEqual(cache.state()["evicted"], 0)


class WriteReadsTheDiskTest(CacheCase):
    def test_a_write_inside_the_scope_reads_the_disk_not_the_copy(self):
        from covey.core.state import update_json
        cache = file_cache.enable()
        self.everything()
        (self.folder / "new.tmp").write_text(json.dumps({"id": "a", "n": 7}))  # Another process's write, not looked at yet.
        os.replace(self.folder / "new.tmp", self.folder / "a.json")
        with file_cache.reading():
            self.assertEqual(read_object(self.folder / "a.json")["n"], 1)  # The copy, until the next look.
            update_json(self.folder / "a.json", lambda value: value.update(m=1))
            self.assertEqual(read_object(self.folder / "a.json"), {"id": "a", "n": 7, "m": 1})
        self.assertEqual(json.loads((self.folder / "a.json").read_text()), {"id": "a", "n": 7, "m": 1})
        self.assertTrue(cache.entries)


class PageUrlTest(CacheCase):
    def test_the_page_url_is_read_once_and_then_from_memory_on_any_thread(self):
        config = self.root / "web.json"
        write_json(config, {"page_url": "https://example.invalid/page"})
        with mock.patch.object(web_sync, "enabled", return_value=True):
            self.assertEqual(web_sync.page_url(config), "https://example.invalid/page")  # Not enabled: from the disk.
            file_cache.enable()
            self.assertEqual(web_sync.page_url(config), "https://example.invalid/page")
            self.blind()
            self.assertEqual(web_sync.page_url(config), "https://example.invalid/page")  # Outside reading() too.
            self.assertEqual(web_sync.page_url(self.root / "missing.json"), "")


class DropTest(CacheCase):
    def test_drop_clears_cached_file_and_history_append_invalidates_copy(self):
        from covey.core.history_storage import append_history
        cache = file_cache.enable()
        history = self.root / "topics" / "t1" / "history.jsonl"
        history.parent.mkdir(parents=True)
        history.write_text(json.dumps({"role": "user", "content": "hi"}) + "\n", encoding="utf-8")
        with file_cache.reading():
            before = file_cache.read_text(history)
        self.assertEqual(len(before.splitlines()), 1)
        # External append bypasses file_cache until dropped.
        with history.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"role": "assistant", "content": "reply-1"}) + "\n")
        with file_cache.reading():
            self.assertEqual(len(file_cache.read_text(history).splitlines()), 1)
        file_cache.drop(history)
        self.assertEqual(cache.state()["bytes"], 0)
        with file_cache.reading():
            after_drop = file_cache.read_text(history)
        self.assertEqual(len(after_drop.splitlines()), 2)
        # Bridge's own append_history drops the cached entry immediately.
        append_history(history, "user", "next")
        with file_cache.reading():
            after_append = file_cache.read_text(history)
        self.assertEqual(len(after_append.splitlines()), 3)

    def test_peek_mode_skips_redundant_stat_on_uncached_reads_and_listings(self):
        file_cache.enable()
        with mock.patch.object(file_cache, "_stamp_of", side_effect=AssertionError("redundant stat in peek mode")):
            with file_cache.reading(keep=False):
                self.assertEqual(read_object(self.folder / "a.json")["n"], 1)
                self.assertEqual(file_cache.names(self.folder, dots=False), ["a.json"])

    def test_in_place_write_with_same_inode_reloads_in_listed_folder(self):
        cache = file_cache.enable()
        target = self.folder / "a.json"
        before_ino = target.stat().st_ino
        with file_cache.reading():
            file_cache.paths(self.folder)
            self.assertEqual(read_object(target)["n"], 1)
        # In-place write keeps the exact same inode (common on non-NFSv4 / FUSE filesystems) while changing size & mtime.
        with target.open("w", encoding="utf-8") as handle:
            handle.write(json.dumps({"id": "a", "n": 42, "extra": "changed-in-place"}))
        self.assertEqual(target.stat().st_ino, before_ino)
        now_ns = time.time_ns() + 2 * 10**9
        os.utime(target, ns=(now_ns, now_ns))
        os.utime(self.folder, ns=(now_ns, now_ns))
        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
                entry.listed_at = 0.0
        cache.round()
        with file_cache.reading():
            self.assertEqual(read_object(target)["n"], 42)

    def test_background_refresh_and_wrote_hook_log_rate_limited_warnings(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        calls = [0]

        def broken_round(whole=True):
            calls[0] += 1
            if calls[0] == 3:
                now[0] += file_cache.ERROR_LOG_INTERVAL + 1
            if calls[0] >= 3:
                cache.stopped.set()
            raise RuntimeError("disk vanished")

        cache.round = broken_round
        with mock.patch.object(cache.stopped, "wait", side_effect=lambda _: cache.stopped.is_set()), \
                self.assertLogs("covey.core.file_cache", level="WARNING") as logs:
            cache.run()
        self.assertEqual(len(logs.output), 2)
        self.assertTrue(all("file cache refresh failed" in line for line in logs.output))

        # wrote() hook also logs and rate-limits warnings instead of silently passing.
        file_cache._cache = cache
        try:
            with mock.patch.object(cache, "wrote", side_effect=RuntimeError("boom")), \
                    self.assertLogs("covey.core.file_cache", level="WARNING") as wrote_logs:
                file_cache.wrote(self.folder / "a.json", b"{}")
                file_cache.wrote(self.folder / "a.json", b"{}")
                now[0] += file_cache.ERROR_LOG_INTERVAL + 1
                file_cache.wrote(self.folder / "a.json", b"{}")
            self.assertEqual(len(wrote_logs.output), 2)
            self.assertTrue(all("file cache wrote hook failed" in line for line in wrote_logs.output))
        finally:
            file_cache._cache = None


class LockTest(CacheCase):
    """The thread holds the lock the page's readers take only for a step on one entry or to take the list: going over every
    entry, as each round and each relisted folder did under it, kept them waiting (12-09: 268 of a day's stuck web pushes)."""

    def many(self, count, folder):
        where = self.root / folder
        where.mkdir(exist_ok=True)
        for n in range(count):
            (where / f"f{n}.json").write_text(json.dumps({"n": n}))
        return where

    def test_a_round_going_over_the_entries_holds_up_no_reader(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        where = self.many(20, "history")
        for n in range(20):
            cache.read_bytes(where / f"f{n}.json")
        target = self.folder / "a.json"
        cache.read_bytes(target)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        real = file_cache._Entry.hot

        def slow(entry, at):
            if not entered.is_set():
                entered.set()
                release.wait(10)
            return real(entry, at)
        with mock.patch.object(file_cache._Entry, "hot", slow):
            looking = threading.Thread(target=cache.round, daemon=True)
            looking.start()
            self.assertTrue(entered.wait(5))
            read = []
            reader = threading.Thread(target=lambda: read.append(cache.read_bytes(target)), daemon=True)
            reader.start()
            reader.join(2)
            self.assertEqual(read, [target.read_bytes()])  # Not waiting for the round to go over the rest.
            release.set()
            looking.join(5)
        self.assertFalse(looking.is_alive())

    def test_a_relisted_folder_goes_over_its_own_entries_alone(self):
        cache = file_cache.Cache()
        other = self.many(30, "history")
        for n in range(30):
            cache.read_bytes(other / f"f{n}.json")
        mine = self.many(5, "topics")
        cache.listing(mine)
        for n in range(5):
            cache.read_bytes(mine / f"f{n}.json")
        (mine / "new.tmp").write_text(json.dumps({"n": "changed"}))  # Another process's write, renamed in: a new inode.
        os.replace(mine / "new.tmp", mine / "f1.json")
        (mine / "f2.json").unlink()

        class Walked(collections.OrderedDict):
            armed = False

            def walked(self):
                if Walked.armed:
                    raise AssertionError("went over every entry")

            def items(self):
                self.walked()
                return super().items()

            def values(self):
                self.walked()
                return super().values()

            def __iter__(self):
                self.walked()
                return super().__iter__()
        cache.entries = Walked(cache.entries)
        Walked.armed = True
        try:
            with cache.lock:
                cache._reload(str(mine), file_cache._list(str(mine)))
        finally:
            Walked.armed = False
        self.assertEqual(json.loads(cache.read_bytes(mine / "f1.json")), {"n": "changed"})
        self.assertNotIn(str(mine / "f2.json"), cache.entries)
        self.assertEqual((cache.gone, cache.evicted), (1, 0))
        self.assertTrue(all(str(other / f"f{n}.json") in cache.entries for n in range(30)))
        self.assert_indexed(cache)

    def test_rounds_between_whole_ones_look_at_the_hot_entries_alone(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        hot, cold = self.folder / "a.json", self.root / "cold.json"
        cold.write_text("{}")
        cache.stamp(cold)
        cache.stamp(hot)
        now[0] += 1
        cache.stamp(hot)  # Read look after look: hot.
        self.assertEqual(cache.hot_keys, {str(hot)})
        with cache.lock:
            cache.entries[str(cold)].checked_at = 0.0  # Due long since, but cold.
        now[0] += 2
        looked = []
        real = file_cache._stamp_of
        with mock.patch.object(file_cache, "_stamp_of", side_effect=lambda path: looked.append(path) or real(path)):
            cache.round(whole=False)
            self.assertEqual(looked, [str(hot)])
            looked.clear()
            now[0] += 2
            cache.round()
            self.assertEqual(sorted(looked), sorted([str(hot), str(cold)]))
            looked.clear()
            now[0] += file_cache.HOT_FOR + 1  # Cooled: it leaves the hot ones, and is due only COLD_EVERY after its look.
            cache.round(whole=False)
            self.assertEqual(looked, [])
        self.assertEqual(cache.hot_keys, set())
        now[0] += 1
        cache.stamp(hot)
        now[0] += 1
        cache.stamp(hot)
        self.assertEqual(cache.hot_keys, {str(hot)})  # Hot again by its reads.

    def test_the_thread_goes_over_every_entry_every_whole_every(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        rounds = []

        def wait(_):
            now[0] += file_cache.TICK
            return len(rounds) >= 25
        cache.round = lambda whole=True: rounds.append(whole)
        with mock.patch.object(cache.stopped, "wait", side_effect=wait):
            cache.run()
        every = round(file_cache.WHOLE_EVERY / file_cache.TICK)
        self.assertEqual([n for n, whole in enumerate(rounds) if whole], list(range(0, 25, every)))

    def test_the_indexes_follow_the_entries_as_they_come_and_go(self):
        now = [100.0]
        cache = file_cache.Cache(clock=lambda: now[0])
        first, second = self.many(12, "history"), self.many(12, "topics")
        with mock.patch.object(file_cache, "MAX_ENTRIES", 15):
            for n in range(12):
                for where in (first, second):
                    cache.read_bytes(where / f"f{n}.json")
                    now[0] += 1
                    cache.stamp(where / f"f{n}.json")
            cache.listing(first)
            cache.drop(second / "f11.json")
            self.assert_indexed(cache)
            self.assertLessEqual(len(cache.entries), 15)
            with cache.lock:
                for entry in cache.entries.values():
                    entry.used_at -= file_cache.EVICT + 1
            cache.round()
        self.assertEqual((len(cache.entries), cache.children, cache.hot_keys), (0, {}, set()))

    def assert_indexed(self, cache):
        with cache.lock:
            kept = set(cache.entries)
            indexed = {key for siblings in cache.children.values() for key in siblings}
            self.assertEqual(indexed, kept)
            for parent, siblings in cache.children.items():
                self.assertTrue(siblings)
                self.assertTrue(all(os.path.dirname(key) == parent for key in siblings))
            self.assertLessEqual(cache.hot_keys, kept)


class WroteStatAndJsonLockTest(CacheCase):
    def test_wrote_uses_real_stat_stamps_and_avoids_relist_and_reread_on_next_round(self):
        cache = file_cache.enable()
        self.everything()
        target = self.folder / "a.json"
        added = self.folder / "c.json"
        write_json(target, {"id": "a", "n": 11})
        write_json(added, {"id": "c", "n": 22})

        disk_target = target.stat()
        disk_added = added.stat()
        disk_folder = self.folder.stat()
        expected_target = (disk_target.st_ino, disk_target.st_mtime_ns, disk_target.st_size)
        expected_added = (disk_added.st_ino, disk_added.st_mtime_ns, disk_added.st_size)
        expected_folder = (disk_folder.st_ino, disk_folder.st_mtime_ns, disk_folder.st_size)

        with cache.lock:
            file_entry = cache.entries[str(target)]
            dir_entry = cache.entries[str(self.folder)]
            self.assertEqual(file_entry.stamp, expected_target)
            self.assertGreater(file_entry.stamp[0], 0)
            self.assertEqual(dir_entry.stamp, expected_folder)
            self.assertGreater(dir_entry.stamp[0], 0)
            self.assertEqual(dir_entry.names["a.json"][0], expected_target)
            self.assertEqual(dir_entry.names["c.json"][0], expected_added)
            for entry in cache.entries.values():
                entry.checked_at = 0.0

        with mock.patch.object(file_cache, "_list", side_effect=AssertionError("unexpected relist after own write")), \
                mock.patch.object(file_cache, "_read_with_stamp", side_effect=AssertionError("unexpected reread after own write")):
            cache.round()

        with file_cache.reading():
            self.assertEqual(read_object(target), {"id": "a", "n": 11})
            self.assertIn("c.json", file_cache.names(self.folder, dots=False))

    def test_wrote_falls_back_to_sentinel_when_stat_fails_and_recovers_on_refresh(self):
        cache = file_cache.enable()
        self.everything()
        target = self.folder / "a.json"
        with mock.patch.object(file_cache, "_stamp_of", return_value=None):
            write_json(target, {"id": "a", "n": 33})

        with cache.lock:
            file_entry = cache.entries[str(target)]
            dir_entry = cache.entries[str(self.folder)]
            self.assertLess(file_entry.stamp[0], 0)
            self.assertLess(dir_entry.stamp[0], 0)
            for entry in cache.entries.values():
                entry.checked_at = 0.0

        with file_cache.reading():
            self.assertEqual(read_object(target)["n"], 33)

        cache.round()
        with cache.lock:
            self.assertGreater(cache.entries[str(target)].stamp[0], 0)
            self.assertGreater(cache.entries[str(self.folder)].stamp[0], 0)

    def test_wrote_skips_disk_stat_for_uncached_file_and_folder(self):
        file_cache.enable()
        other_dir = self.root / "uncached"
        other_dir.mkdir()
        target = other_dir / "u.json"
        with mock.patch.object(file_cache, "_stamp_of", side_effect=AssertionError("unexpected stat for uncached write")):
            write_json(target, {"ok": True})
        self.assertEqual(json.loads(target.read_text()), {"ok": True})

    def test_cross_process_write_after_own_write_remains_visible_on_next_round(self):
        cache = file_cache.enable()
        self.everything()
        write_json(self.folder / "a.json", {"id": "a", "n": 12})

        # Simulate another process replacing a.json and adding ext.json after our own write.
        for name, payload in (("a.json", {"id": "a", "n": 99}), ("ext.json", {"id": "ext"})):
            tmp = self.folder / f".{name}.ext"
            tmp.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(tmp, self.folder / name)
        future = time.time_ns() + 2 * 10**9
        os.utime(self.folder, ns=(future, future))

        with cache.lock:
            for entry in cache.entries.values():
                entry.checked_at = 0.0
        cache.round()

        with file_cache.reading():
            self.assertEqual(read_object(self.folder / "a.json")["n"], 99)
            self.assertIn("ext.json", file_cache.names(self.folder, dots=False))

    def test_concurrent_wrote_and_look_never_clobbers_newer_content_or_loses_siblings(self):
        cache = file_cache.enable()
        self.everything()
        target = self.folder / "a.json"
        sibling = self.folder / "b.json"

        # Case 1: _look started reading old disk content before write_json finished; it must not overwrite the newer copy.
        entered, resume = threading.Event(), threading.Event()
        self.addCleanup(resume.set)
        real_list = file_cache._list

        def slow_list(path):
            found = real_list(path)
            if str(path) == str(self.folder) and not entered.is_set():
                entered.set()
                resume.wait(5)
            return found

        with cache.lock:
            dir_entry = cache.entries[str(self.folder)]
            dir_entry.checked_at = 0.0
            dir_entry.listed_at = 0.0
        with mock.patch.object(file_cache, "_list", side_effect=slow_list):
            look_thread = threading.Thread(target=cache.round, daemon=True)
            look_thread.start()
            self.assertTrue(entered.wait(5))
            write_json(target, {"id": "a", "n": 77})
            write_json(sibling, {"id": "b", "n": 88})
            resume.set()
            look_thread.join(5)
        self.assertFalse(look_thread.is_alive())
        with file_cache.reading():
            self.assertEqual(read_object(target)["n"], 77)
            self.assertIn("b.json", file_cache.names(self.folder, dots=False))

        # Case 2: two threads write sibling files concurrently into the same listed folder.
        errors = []

        def writer(idx):
            try:
                for step in range(8):
                    write_json(self.folder / f"w{idx}_{step}.json", {"w": idx, "s": step})
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(errors, [])
        with file_cache.reading():
            listed = set(file_cache.names(self.folder, dots=False))
        for i in range(4):
            for step in range(8):
                self.assertIn(f"w{i}_{step}.json", listed)

    def test_read_object_cached_runs_deepcopy_outside_json_lock_in_and_out_of_reading(self):
        target = self.folder / "a.json"
        other = self.folder / "other.json"
        write_json(other, {"id": "other", "ok": True})
        file_cache.enable()

        # Warm both outside and inside reading() so cache hits take the fast path.
        self.assertEqual(file_cache.read_object_cached(target), {"id": "a", "n": 1})
        self.assertEqual(file_cache.read_object_cached(other), {"id": "other", "ok": True})
        with file_cache.reading():
            self.assertEqual(file_cache.read_object_cached(target), {"id": "a", "n": 1})
            self.assertEqual(file_cache.read_object_cached(other), {"id": "other", "ok": True})

        real_deepcopy = file_cache.copy.deepcopy

        for inside_reading in (False, True):
            with self.subTest(inside_reading=inside_reading):
                lock_states = []
                entered, release = threading.Event(), threading.Event()
                self.addCleanup(release.set)

                def checked_deepcopy(obj):
                    if isinstance(obj, dict) and obj.get("id") == "a":
                        lock_states.append(file_cache._json_lock.locked())
                        entered.set()
                        release.wait(5)
                    return real_deepcopy(obj)

                def read_target():
                    if inside_reading:
                        with file_cache.reading():
                            return file_cache.read_object_cached(target, copy_result=True)
                    return file_cache.read_object_cached(target, copy_result=True)

                def read_other():
                    if inside_reading:
                        with file_cache.reading():
                            return file_cache.read_object_cached(other, copy_result=False)
                    return file_cache.read_object_cached(other, copy_result=False)

                results = []
                with mock.patch.object(file_cache.copy, "deepcopy", side_effect=checked_deepcopy):
                    slow_reader = threading.Thread(target=lambda: results.append(read_target()), daemon=True)
                    slow_reader.start()
                    self.assertTrue(entered.wait(5))
                    # Another thread must not be blocked on _json_lock while slow_reader is deep-copying.
                    fast_results = []
                    fast_reader = threading.Thread(target=lambda: fast_results.append(read_other()), daemon=True)
                    fast_reader.start()
                    fast_reader.join(2)
                    self.assertEqual(fast_results, [{"id": "other", "ok": True}])
                    release.set()
                    slow_reader.join(5)
                self.assertEqual(lock_states, [False])
                self.assertEqual(results, [{"id": "a", "n": 1}])


if __name__ == "__main__":
    unittest.main()
