"""core/storage_watch.py, app/panels/storage_alerts.py and the diagnostics' lines (T784): a write refused for want of space is
kept, told once and said by the doctor; a lock or a record read that hangs has its stack logged once."""
import errno
import json
import os
import shutil
import sys
import sysconfig
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.panels import storage_alerts
from covey.app.panels.storage_alerts import StorageAlerts, alert_text
from covey.app.web import web_collect
from covey.core import locks, loops, state, storage_watch, trace_store
from covey.core import store as store_module
from covey.service import doctor_words


def quota_error():
    return OSError(errno.EDQUOT, "Disk quota exceeded", "/absolute/state/jobs/.index.tmp")


class StorageWatchTests(unittest.TestCase):
    def setUp(self):
        storage_watch.reset()
        self.addCleanup(storage_watch.reset)

    def test_a_write_refused_for_want_of_space_is_kept_and_nothing_else_is(self):
        self.assertFalse(storage_watch.note_failure(OSError(errno.EACCES, "Permission denied"), "x"))
        self.assertFalse(storage_watch.note_failure(ValueError("Disk quota exceeded"), "x"))
        self.assertEqual(storage_watch.snapshot(), {})
        self.assertTrue(storage_watch.note_failure(quota_error(), "outbox step a.b"))
        self.assertTrue(storage_watch.note_failure(OSError(errno.ENOSPC, "No space left on device"), "outbox step a.b"))
        full = storage_watch.snapshot()["full"]
        self.assertEqual((full["error"], full["where"], full["count"]), ("No space left on device", "outbox step a.b", 2))
        self.assertEqual(storage_watch.snapshot(now=time.time() + storage_watch.RECENT + 1), {})

    def test_a_loop_step_says_an_oserrors_words_and_keeps_a_full_disk(self):
        """The log said "save_record_indexes failed: OSError" 130 times a day, never why."""
        lines, calls = [], []
        runtime = SimpleNamespace(shutdown=threading.Event(), log=lines.append)

        def step():
            calls.append(1)
            runtime.shutdown.set()
            raise quota_error()

        loops.every(runtime, 0, step, isolate="outbox")
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith("step.<locals>.step failed: OSError: Disk quota exceeded") or
                        lines[0].endswith("failed: OSError: Disk quota exceeded"), lines[0])
        self.assertNotIn("/absolute/state", lines[0])  # The words, not the path.
        self.assertEqual(storage_watch.snapshot()["full"]["directory"], "/absolute/state/jobs")
        self.assertEqual(storage_watch.reason(RuntimeError("secret words")), "RuntimeError")  # Others as before.

    def test_a_step_past_its_time_is_logged_once_with_its_stack_and_how_long_it_took_in_the_end(self):
        lines = []
        with mock.patch.object(storage_watch, "_log", lines.append):
            step = storage_watch.watched("读记录 x.json").enter()
            started = storage_watch._inflight[id(step)][2]
            self.assertEqual(storage_watch.look(now=started + 1.0), [])  # Not yet.
            rows = storage_watch.look(now=started + storage_watch.SLOW_SECONDS + 0.5)
            self.assertEqual(len(rows), 1)
            self.assertEqual(storage_watch.look(now=started + 10), [])  # Once.
            step.leave()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("slow 读记录 x.json: 2.5 s so far, at "), lines[0])
        self.assertIn("test_storage_watch.py", lines[0])  # The waiting thread's own stack.
        slow = storage_watch.snapshot()["slow"]
        self.assertEqual((slow[0]["what"], slow[0]["ended"]), ("读记录 x.json", True))
        self.assertEqual(storage_watch._inflight, {})

    def test_a_held_lock_is_watched_and_reentry_and_timeouts_behave_as_an_rlock(self):
        lock = locks.WatchedRLock("TEST")
        with lock:
            self.assertTrue(lock._is_owned())
            held = [entry[0] for entry in storage_watch._inflight.values()]
            self.assertEqual(held, ["持锁 TEST"])
            with lock:  # Reentrant: still the one hold.
                self.assertEqual(len(storage_watch._inflight), 1)
            self.assertEqual(len(storage_watch._inflight), 1)
            other = []
            thread = threading.Thread(target=lambda: other.append(lock.acquire(timeout=0.05)))
            thread.start()
            thread.join(5)
            self.assertEqual(other, [False])
        self.assertFalse(lock._is_owned())
        self.assertEqual(storage_watch._inflight, {})
        self.assertTrue(lock.acquire(blocking=False))
        lock.release()
        self.assertIsInstance(locks.LOCK, locks.WatchedRLock)

    def test_a_shared_file_lock_is_watched_while_held(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as folder:
            lock = locks.shared_file_lock(Path(folder) / "record.json")
            with lock:
                self.assertEqual([entry[0] for entry in storage_watch._inflight.values()], ["持锁 record.json.lock"])
                with lock:
                    self.assertEqual(len(storage_watch._inflight), 1)
            self.assertEqual(storage_watch._inflight, {})


FAKE_STACK = ("[<0>] rpc_wait_bit_killable+0x1e/0xa0 [sunrpc]\n[<0>] __rpc_execute+0x2c/0x3a0 [sunrpc]\n"
              "[<0>] nfs4_do_open+0x1/0x2 [nfsv4]\n[<0>] 0xffffffffffffffff\n")


class KernelSideTests(unittest.TestCase):
    """P0 of keeping live state off the network disk: a step slow on the disk, or a web sync step left behind as stuck,
    says where the kernel holds its thread (the system call, the wchan, and the kernel stack where it may be read), not
    only its Python stack, which ends at the open() an NFS call hangs in; off Linux, or without the right to, the line
    is as before. 2026-12-01: a task runner stuck 5.8 days in D state read wchan 0 on every sample here (kernel 5.4),
    its /proc syscall said openat and getdents64."""

    def setUp(self):
        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        self.proc = Path(tempfile.mkdtemp(prefix="proc-"))
        self.addCleanup(shutil.rmtree, self.proc, True)
        for name, value in (("PROC_TASKS", str(self.proc)), ("LINUX", True), ("SYSCALL_NAMES", {257: "openat"})):
            patched = mock.patch.object(storage_watch, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def fake(self, native_id, wchan="rpc_wait_bit_killable\n", stack=FAKE_STACK, syscall="257 0xffffff9c 0x7f00 0x0 0x0\n"):
        folder = self.proc / str(native_id)
        folder.mkdir(exist_ok=True)
        if syscall is not None:
            (folder / "syscall").write_text(syscall)
        if wchan is not None:
            (folder / "wchan").write_text(wchan)
        if stack is not None:
            (folder / "stack").write_text(stack)

    def test_the_wchan_and_the_kernel_stack_are_read_and_each_left_out_when_it_cannot_be(self):
        self.fake(101)
        self.assertEqual(storage_watch.kernel_of(101), {
            "syscall": "openat", "wchan": "rpc_wait_bit_killable",
            "kernel": "rpc_wait_bit_killable ← __rpc_execute ← nfs4_do_open"})
        self.fake(102, stack=None)  # /proc/<pid>/task/<tid>/stack without CAP_SYS_ADMIN: EACCES, as no file.
        self.assertEqual(storage_watch.kernel_of(102), {"syscall": "openat", "wchan": "rpc_wait_bit_killable"})
        self.fake(104, wchan="0\n", stack=None, syscall="217 0x3 0x7f00 0x8000\n")  # This kernel: wchan 0 in D state.
        self.assertEqual(storage_watch.kernel_of(104), {"syscall": "#217"})  # A number not in the table.
        self.fake(105, wchan="0\n", stack=None, syscall="running\n")
        self.assertEqual(storage_watch.kernel_of(105), {})
        self.assertEqual(storage_watch.kernel_of(103), {})  # A thread that ended.
        self.assertEqual(storage_watch.kernel_of(None), {})
        with mock.patch.object(storage_watch, "LINUX", False):
            self.assertEqual(storage_watch.kernel_of(101), {})
        self.assertEqual(storage_watch.kernel_words({}), "")
        self.assertEqual(storage_watch.kernel_words({"syscall": "openat"}), "; syscall openat")

    def test_a_slow_step_logs_its_kernel_side_its_kind_and_file_and_then_how_long_it_took(self):
        self.fake(threading.get_native_id())
        lines = []
        with mock.patch.object(storage_watch, "_log", lines.append):
            step = storage_watch.watched("读记录 jobs/x.json").enter()
            started = storage_watch._inflight[id(step)][2]
            row, = storage_watch.look(now=started + storage_watch.SLOW_SECONDS + 0.5)
            self.assertEqual((row["op"], row["file"], row["wchan"]), ("读记录", "jobs/x.json", "rpc_wait_bit_killable"))
            step.leave()
            self.assertEqual(storage_watch.look(), [])
        self.assertEqual(len(lines), 2, lines)
        self.assertTrue(lines[0].startswith("slow 读记录 jobs/x.json: 2.5 s so far, at "), lines[0])
        self.assertIn("test_storage_watch.py", lines[0])
        self.assertTrue(lines[0].endswith("; syscall openat; wchan rpc_wait_bit_killable; kernel at rpc_wait_bit_killable"
                                          " ← __rpc_execute ← nfs4_do_open"), lines[0])
        self.assertRegex(lines[1], r"^slow 读记录 jobs/x\.json ended after \d+(\.\d)? s$")
        self.assertEqual(storage_watch.snapshot()["slow"][0]["ended"], True)

    def test_without_the_kernel_side_the_line_is_as_before(self):
        lines = []
        with mock.patch.object(storage_watch, "_log", lines.append), mock.patch.object(storage_watch, "LINUX", False):
            step = storage_watch.watched("等锁 LOCK").enter()
            storage_watch.look(now=storage_watch._inflight[id(step)][2] + 3)
            step.leave()
        self.assertNotIn("wchan", lines[0])
        self.assertNotIn("syscall", lines[0])
        self.assertNotIn("wchan", storage_watch.snapshot()["slow"][0])

    def test_a_worker_step_left_behind_says_where_its_thread_hangs(self):
        release = threading.Event()
        self.addCleanup(release.set)

        def hangs_on_the_disk():
            release.wait(10)
        worker = loops.Worker("test-step")
        with self.assertRaises(loops.Stuck) as caught:
            worker.call(hangs_on_the_disk, 0.2)
        self.assertTrue(caught.exception.trace.startswith("at "), caught.exception.trace)
        self.assertIn("hangs_on_the_disk", caught.exception.trace)
        release.set()
        worker.thread.join(5)
        self.assertEqual(loops.Stuck().trace, "")
        self.assertEqual(storage_watch.thread_words(worker.thread), "")  # Ended: nothing to say.

    def test_a_stack_outside_this_code_ends_with_the_innermost_frame_of_it(self):
        """An HTTPS read under a card's lock: its eight innermost frames were all in ssl, http.client and urllib3."""
        library = {}  # Code of a library: where the frames of ssl, http.client and urllib3 come from.
        exec(compile("def deep(n, then):\n    return then() if n == 0 else deep(n - 1, then)\n",
                     os.path.join(sysconfig.get_paths()["stdlib"], "fake.py"), "exec"), library)

        def held_while_sending():
            return library["deep"](storage_watch.FRAMES + 2, lambda: storage_watch.stack_of(sys._getframe(1)))
        words = held_while_sending()
        self.assertTrue(words.startswith("fake.py:2 deep ← "), words)
        self.assertIn(" ← … ← ", words)
        self.assertTrue(words.endswith("held_while_sending"), words)
        mine = storage_watch.stack_of(sys._getframe())
        self.assertNotIn("…", mine)  # Its own frames among the innermost: as before.

    @unittest.skipUnless(os.path.exists(f"/proc/self/task/{threading.get_native_id()}/syscall"), "no /proc syscall here")
    def test_on_linux_a_waiting_threads_system_call_is_read(self):
        release, ready = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        thread = threading.Thread(target=lambda: (ready.set(), release.wait(10)), daemon=True)
        thread.start()
        ready.wait(5)
        time.sleep(0.05)
        with mock.patch.object(storage_watch, "PROC_TASKS", "/proc/self/task"):
            found = storage_watch.kernel_of(thread.native_id)
            words = storage_watch.thread_words(thread)
        release.set()
        thread.join(5)
        self.assertTrue(found.get("syscall"), found)  # Asleep in a futex wait (wchan may say 0: kernel 5.4 does).
        self.assertIn("; syscall ", words)


class Recorder:
    """storage_watch.watched, recording what each step is."""
    seen = []

    def __init__(self, what):
        self.what = what
        Recorder.seen.append(what)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def enter(self):
        return self

    def leave(self):
        pass


class WatchedReadsTests(unittest.TestCase):
    """The reads of the record index's catch-up (core/store.py: the directory's stat and listing, the journal's stat and read,
    .index, each record's stat and read), topic.json and other JSON read with read_json, traces/, and the web page's stat of a
    topic's files are each watched, named by their kind and file: a hang in any of them is logged with its stack."""

    def setUp(self):
        Recorder.seen = []
        root = Path(tempfile.mkdtemp(prefix="watched-reads-"))
        self.addCleanup(shutil.rmtree, root, True)
        self.root = root
        for target, name, value in ((storage_watch, "watched", Recorder), (store_module, "FRESH_SECONDS", 0.0)):
            patched = mock.patch.object(target, name, value)
            patched.start()
            self.addCleanup(patched.stop)

    def elsewhere(self, folder, name, **record):
        """Another process's write: noted in the folder's journal, not told to this process's store."""
        temp = folder / f".{name}.tmp"
        temp.write_text(json.dumps(record))
        temp.replace(folder / name)
        store_module.note_change(folder, name)
        self.assertTrue(store_module.flush_notes())  # In the journal, as that process's note would be.

    def test_the_catch_up_watches_each_read_of_the_disk(self):
        jobs = self.root / "jobs"
        jobs.mkdir()
        self.elsewhere(jobs, "a.json", topic_id="t", job_id=1)
        store = store_module.JsonDirectoryStore(jobs)
        self.assertEqual(len(store.query(topic_id="t")), 1)
        first = set(Recorder.seen)
        for what in ("查目录 jobs", "列目录 jobs", "查文件 jobs/.journal", "读文件 jobs/.index", "查文件 jobs/a.json",
                     "读记录 jobs/a.json"):
            self.assertIn(what, first)
        Recorder.seen = []
        self.elsewhere(jobs, "b.json", topic_id="t", job_id=2)
        self.assertEqual(len(store.query(topic_id="t")), 2)  # From the journal's new line.
        for what in ("查文件 jobs/.journal", "读文件 jobs/.journal", "查文件 jobs/b.json", "读记录 jobs/b.json"):
            self.assertIn(what, Recorder.seen)
        self.assertNotIn("列目录 jobs", Recorder.seen)

    def test_a_record_writes_folder_and_journal_append_are_watched_and_no_writer_waits_for_the_append(self):
        """A click hung 33 s on 2026-12-12 between its record lock and its new turn, in the making of jobs/ (a chmod) or the
        journal append after the write (a stuck loop's stack showed a writer waiting for it, 76 s, on 2026-12-11): the
        append is the journal thread's now, and no writer waits for it; the append is watched, and so is a handoff's wait
        for it (flush_notes)."""
        jobs = self.root / "jobs"
        state.ensure_private_dir(jobs)
        self.assertIn("建目录 " + storage_watch.named(jobs), Recorder.seen)
        opening, release, real_open = threading.Event(), threading.Event(), os.open
        self.addCleanup(release.set)

        def slow_open(path, *args, **kwargs):
            if Path(path).name == store_module.JOURNAL and not opening.is_set():
                opening.set()
                release.wait(5)
            return real_open(path, *args, **kwargs)

        with mock.patch.object(store_module.os, "open", side_effect=slow_open):
            began = time.monotonic()
            store_module.note_change(jobs, "a.json")
            self.assertTrue(opening.wait(5))  # The journal thread is in the append, stuck.
            store_module.note_change(jobs, "b.json")
            self.assertLess(time.monotonic() - began, 1)  # Neither writer waited for it.
            flushing = threading.Thread(target=store_module.flush_notes)
            flushing.start()
            end = time.monotonic() + 5
            while time.monotonic() < end and "等写完 .journal" not in Recorder.seen:
                time.sleep(0.01)
            release.set()
            flushing.join(5)
            self.assertTrue(store_module.flush_notes())
        self.assertIn("写文件 jobs/.journal", Recorder.seen)
        self.assertIn("等写完 .journal", Recorder.seen)
        self.assertEqual((jobs / store_module.JOURNAL).read_text().split(), ["a.json", "b.json"])

    def test_topic_json_traces_and_the_web_pages_stat_are_watched(self):
        topic = "0" * 64
        path = self.root / "topics" / topic / "topic.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"topic_number": 7}))
        self.assertEqual(state.read_json(path), {"topic_number": 7})
        self.assertIn("读文件 000000000000/topic.json", Recorder.seen)
        self.assertIsNotNone(web_collect.file_stamp(path))
        self.assertIn("查文件 000000000000/topic.json", Recorder.seen)
        Recorder.seen = []
        self.assertIsNone(trace_store.load_trace(self.root, {"key": "k"}))
        self.assertTrue(Recorder.seen and all(what.startswith("查文件 traces/") for what in Recorder.seen), Recorder.seen)
        self.assertEqual(storage_watch.named("/absolute/state/jobs/x.json"), "jobs/x.json")
        self.assertEqual(storage_watch.named("x.json"), "x.json")


class StorageAlertTests(unittest.TestCase):
    def setUp(self):
        storage_watch.reset()
        self.addCleanup(storage_watch.reset)
        self.sent = []
        messenger = SimpleNamespace(send_message=lambda profile, chat, text, key, **kw: self.sent.append((chat, text)) or True)
        voice = SimpleNamespace(safe_key=lambda key: key)
        runtime = SimpleNamespace(log=lambda line: None, access=SimpleNamespace(notify_chat=lambda: "oc_owner"))
        self.alerts = StorageAlerts(runtime, messenger, voice)
        self.ctx = SimpleNamespace(profile="bot", state_dir="/absolute/state")

    def test_a_full_disk_is_told_once_then_again_only_after_a_while(self):
        now = time.time()
        self.assertFalse(self.alerts.tick(self.ctx, now=now))  # Nothing seen.
        storage_watch.note_failure(quota_error(), "outbox step a.b")
        self.assertTrue(self.alerts.tick(self.ctx, now=now + 1))
        self.assertEqual(self.sent[0][0], "oc_owner")
        self.assertIn("状态目录的磁盘写不进了：Disk quota exceeded（/absolute/state/jobs）", self.sent[0][1])
        storage_watch.note_failure(quota_error(), "outbox step a.b")
        self.assertFalse(self.alerts.tick(self.ctx, now=now + 60))
        storage_watch._full["at"] = now + storage_alerts.EVERY  # Still refused six hours on.
        self.assertTrue(self.alerts.tick(self.ctx, now=now + storage_alerts.EVERY + 2))
        self.assertIn("，2 次", self.sent[1][1])

    def test_a_send_that_failed_is_tried_again_later(self):
        storage_watch.note_failure(quota_error(), "x")
        self.alerts.messenger = SimpleNamespace(send_message=lambda *a, **k: False)
        now = time.time()
        self.assertFalse(self.alerts.tick(self.ctx, now=now))
        self.alerts.messenger = SimpleNamespace(send_message=lambda *a, **k: True)
        self.assertFalse(self.alerts.tick(self.ctx, now=now + 30))  # Within RETRY.
        self.assertTrue(self.alerts.tick(self.ctx, now=now + storage_alerts.RETRY + 1))

    def test_the_text_names_no_path_when_there_is_none(self):
        self.assertNotIn("（", alert_text({"error": "No space left on device", "at": time.time()}).split("。")[0])


class DoctorWordsTests(unittest.TestCase):
    def test_the_doctor_says_a_refused_write_and_slow_steps(self):
        storage = {"full": {"at": time.time(), "error": "Disk quota exceeded", "count": 3},
                   "slow": [{"at": time.time(), "what": "持锁 LOCK", "seconds": 2.4},
                            {"at": time.time(), "what": "读记录 a.json", "seconds": 7.0}]}
        rows = doctor_words.storage_rows(storage, "/absolute/state", "/absolute/state/bridge.log")
        self.assertEqual(rows[0][0], doctor_words.FAULT)
        self.assertIn("状态目录的磁盘写不进：Disk quota exceeded（最近一次 ", rows[0][1])
        self.assertIn("共 3 次", rows[0][1])
        self.assertEqual(rows[1][0], doctor_words.NOTE)
        self.assertIn("最近 2 次持锁或读盘超过 2 秒，最长 7.0 秒：读记录 a.json", rows[1][1])
        self.assertEqual(doctor_words.storage_rows({}, "", ""), [])


if __name__ == "__main__":
    unittest.main()
