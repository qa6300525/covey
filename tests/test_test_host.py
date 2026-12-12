"""scripts/test_host.py: the container's CPU quota, the compiled-file cache of the test processes on /dev/shm (a changed
source is never read from an old compiled file) and the machine's test slots (a run waits for one, a process that
dies gives its slot back)."""

import importlib.util
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import REPO

_spec = importlib.util.spec_from_file_location("test_host_script", REPO / "scripts" / "test_host.py")
test_host = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(test_host)


class CoresTest(unittest.TestCase):
    def cores(self, files, usable=240):
        with tempfile.TemporaryDirectory() as root:
            for name, text in files.items():
                (Path(root) / name).parent.mkdir(parents=True, exist_ok=True)
                (Path(root) / name).write_text(text)
            with mock.patch.object(test_host, "CGROUP", Path(root)), \
                    mock.patch.object(test_host.os, "sched_getaffinity", return_value=set(range(usable)), create=True):
                return test_host.cores()

    def test_the_quota_of_the_container_not_the_cpus_of_the_host(self):
        v1 = {"cpu/cpu.cfs_quota_us": "5600000\n", "cpu/cpu.cfs_period_us": "100000\n"}
        cases = (({"cpu.max": "5600000 100000\n"}, 240, 56), (v1, 240, 56), ({"cpu.max": "5600000 100000\n"}, 4, 4),
                 ({"cpu.max": "max 100000\n"}, 8, 8), ({}, 8, 8), ({"cpu.max": "50000 100000\n"}, 240, 1),
                 ({"cpu/cpu.cfs_quota_us": "-1\n", "cpu/cpu.cfs_period_us": "100000\n"}, 6, 6))
        for files, usable, wanted in cases:
            with self.subTest(files=files, usable=usable):
                self.assertEqual(self.cores(files, usable), wanted)


class CompiledCacheTest(unittest.TestCase):
    """A child started as test_map starts one (-B -X pycache_prefix, then cache_writes) imports ``mod`` from a folder."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        self.code, self.prefix = self.root / "code", self.root / "pyc"
        self.code.mkdir()

    def write(self, name, text, age, mtime=None):
        path = self.code / f"{name}.py"
        path.write_text(text)
        stamp = mtime if mtime is not None else time.time() - age
        os.utime(path, (stamp, stamp))
        return stamp

    def load(self, name, roots=None, writes=True):
        script = (test_host.prelude(REPO / "scripts", [self.code] if roots is None else roots) if writes else "")
        child = subprocess.run([sys.executable, "-B", "-X", f"pycache_prefix={self.prefix}", "-c",
                                script + f"import {name}; print({name}.VALUE)"], cwd=self.root,
                               env={**os.environ, "PYTHONPATH": str(self.code)}, capture_output=True, text=True, timeout=60)
        self.assertEqual(child.returncode, 0, child.stderr)
        return child.stdout.strip()

    def compiled(self, name):
        return sorted(self.prefix.rglob(f"{name}.*.pyc"))

    def test_a_changed_source_is_compiled_again_not_read_from_the_cache(self):
        self.write("mod", "VALUE = 1\n", age=100)
        self.assertEqual((self.load("mod"), len(self.compiled("mod"))), ("1", 1))
        self.write("mod", "VALUE = 2\n", age=50)  # The same size, written later.
        self.assertEqual(self.load("mod"), "2")
        self.write("mod", "VALUE = 33\n", age=50)  # Another size in the same second.
        self.assertEqual(self.load("mod"), "33")

    def test_the_cache_is_what_a_child_reads(self):
        stamp = self.write("mod", "VALUE = 1\n", age=100)
        self.assertEqual(self.load("mod"), "1")
        self.write("mod", "VALUE = 2\n", age=0, mtime=stamp)  # What the cached file was made from, by mtime and size.
        self.assertEqual(self.load("mod", writes=False), "1")

    def test_a_source_written_moments_ago_is_not_cached(self):
        stamp = self.write("fresh", "VALUE = 1\n", age=0)
        self.assertEqual(self.load("fresh"), "1")
        self.assertEqual(self.compiled("fresh"), [])
        self.write("fresh", "VALUE = 2\n", age=0, mtime=stamp)  # Rewritten within that second, the same size.
        self.assertEqual(self.load("fresh"), "2")

    def test_a_source_outside_the_checkouts_and_the_library_is_not_cached(self):
        self.write("other", "VALUE = 1\n", age=100)
        self.assertEqual(self.load("other", roots=[self.root / "elsewhere"]), "1")
        self.assertEqual(self.compiled("other"), [])

    def test_seed_writes_what_a_process_loaded_once(self):
        self.write("mod", "VALUE = 1\n", age=100)
        script = (f"import sys; sys.path.insert(0, {str(REPO / 'scripts')!r}); import test_host, mod; "
                  f"print(test_host.seed({str(self.prefix)!r}, [{str(self.code)!r}]), "
                  f"test_host.seed({str(self.prefix)!r}, [{str(self.code)!r}]))")
        child = subprocess.run([sys.executable, "-B", "-c", script], env={**os.environ, "PYTHONPATH": str(self.code)},
                               capture_output=True, text=True, timeout=60)
        self.assertEqual(child.returncode, 0, child.stderr)
        first, second = child.stdout.split()
        self.assertGreater(int(first), 1)  # mod and the library's modules that process had loaded.
        self.assertEqual(second, "0")
        self.assertEqual(len(self.compiled("mod")), 1)
        self.assertEqual(self.load("mod", writes=False), "1")


class CacheFolderTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        self.enterContext(mock.patch.object(test_host, "SHM", self.root / "shm"))
        self.enterContext(mock.patch.object(test_host, "shm_usable", return_value=True))
        (self.root / "shm").mkdir()

    def folder(self, name, checkout, used=0, created=0):
        folder = test_host.cache_root() / name
        (folder / "usr").mkdir(parents=True)
        (folder / "usr" / "x.pyc").write_text("x")
        for file, age in (("checkout", used), ("created", created)):
            (folder / file).write_text(f"{checkout}\n" if file == "checkout" else "")
            stamp = time.time() - age * 86400
            os.utime(folder / file, (stamp, stamp))
        return folder

    def test_one_folder_per_checkout_marked_with_its_path(self):
        one, two = self.root / "one", self.root / "two"
        one.mkdir()
        two.mkdir()
        first = test_host.pyc_cache(one)
        self.assertEqual((first / "checkout").read_text(), f"{one.resolve()}\n")
        self.assertEqual(test_host.pyc_cache(one), first)
        self.assertNotEqual(test_host.pyc_cache(two), first)

    def test_python_s_own_library_is_compiled_once_for_every_checkout(self):
        one, two = self.root / "one", self.root / "two"
        one.mkdir()
        two.mkdir()
        library = test_host.library_roots()[0].lstrip(os.sep)
        first, second = test_host.pyc_cache(one), test_host.pyc_cache(two)
        shared = test_host.cache_root() / test_host.LIBRARY / library
        self.assertTrue((first / library).is_symlink())
        self.assertEqual(((first / library).resolve(), (second / library).resolve()), (shared.resolve(),) * 2)
        (first / library / "x.cpython-312.pyc").write_text("x")
        self.assertTrue((second / library / "x.cpython-312.pyc").exists())
        test_host.restart(first)  # The link goes, the shared copy stays.
        self.assertTrue((shared / "x.cpython-312.pyc").exists())

    def test_gone_idle_and_old_caches_go_and_an_old_own_one_starts_over(self):
        here = self.root / "here"
        here.mkdir()
        self.folder("gone", self.root / "removed-worktree")
        self.folder("idle", here, used=test_host.IDLE_DAYS + 1)
        self.folder("old", here, created=test_host.MAX_DAYS + 1)
        self.folder("live", here, used=1, created=2)
        aside = test_host.cache_root() / ".gone-x-1"
        aside.mkdir()
        os.utime(aside, (time.time() - 7200, time.time() - 7200))
        keep = self.folder("keep", here, created=test_host.MAX_DAYS + 1)
        self.folder(test_host.LIBRARY, "", used=test_host.IDLE_DAYS + 1)  # Shared: never idle, emptied when old.
        test_host.sweep(test_host.cache_root(), keep)
        self.assertEqual(sorted(path.name for path in test_host.cache_root().iterdir()), ["keep", "library", "live"])
        self.assertEqual(sorted(path.name for path in keep.iterdir()), ["checkout", "created"])
        self.assertGreater((keep / "created").stat().st_mtime, time.time() - 60)


class SlotTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(subprocess.run, ["rm", "-rf", str(self.root)])
        self.enterContext(mock.patch.object(test_host, "SHM", self.root))
        self.enterContext(mock.patch.object(test_host, "shm_usable", return_value=True))
        self.enterContext(mock.patch.object(test_host, "SLOTS", 2))
        self.enterContext(mock.patch.object(test_host, "SLOT_POLL", 0.05))
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop(test_host.SLOT_ENV, None)

    def test_when_all_are_taken_a_run_waits_and_goes_on_when_one_is_given_back(self):
        told, got = threading.Event(), []

        def third():
            with test_host.slot(told.set) as number:
                got.append(number)

        with test_host.slot() as one:
            with test_host.slot() as two:
                self.assertEqual({one, two}, {0, 1})
                waiter = threading.Thread(target=third)
                waiter.start()
                self.assertTrue(told.wait(10))
                self.assertEqual(got, [])
            waiter.join(10)
            self.assertEqual(got, [two])

    def test_a_process_that_dies_gives_its_slots_back(self):
        folder = test_host.slots_dir()
        folder.mkdir()
        holder = subprocess.Popen(
            [sys.executable, "-c", "import fcntl, os, sys, time\n"
             "for n in (0, 1):\n    fd = os.open(f'{sys.argv[1]}/{n:02d}', os.O_RDWR | os.O_CREAT); fcntl.flock(fd, fcntl.LOCK_EX)\n"
             "print('held', flush=True); time.sleep(60)", str(folder)], stdout=subprocess.PIPE, text=True)
        self.addCleanup(holder.kill)
        self.assertEqual(holder.stdout.readline().strip(), "held")
        with self.assertRaises(KeyboardInterrupt), test_host.slot(cancelled=lambda: True):
            pass
        holder.send_signal(signal.SIGKILL)
        holder.wait(10)
        with test_host.slot() as number:
            self.assertIn(number, (0, 1))

    def test_inside_a_test_process_its_slot_is_the_one(self):
        os.environ[test_host.SLOT_ENV] = "7"
        with test_host.slot() as number:
            self.assertIsNone(number)
        self.assertFalse(test_host.slots_dir().exists())


if __name__ == "__main__":
    unittest.main()
