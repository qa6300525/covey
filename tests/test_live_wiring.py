"""The 本机实时通道 wired in (app/turns/live.py): a runner's record write reaches the Bridge's memory with its catch-up stuck on
the disk, the Bridge's own write is in memory before its listeners hear, and with the channel off nothing starts."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from support import REPO
from covey.app.turns import live
from covey.core import file_cache, live_channel
from covey.core.jobs import upsert_job_record
from covey.core.store import directory_store, listen, unlisten

RUNNER = """
import sys
from covey.core import live_channel
from covey.core.jobs import upsert_job_record
state = sys.argv[1]
assert live_channel.connect(state) is not None
upsert_job_record(__import__("pathlib").Path(state), "om_run", status="running", topic_id="t", job_id=7)
assert live_channel.sender().flush(5)
"""


def stuck(store):
    """``store``'s catch-ups hang until the returned event is set (as on a network disk that does not answer)."""
    release = threading.Event()
    real = store._check

    def hang(now):
        release.wait(30)
        real(now)
    patcher = mock.patch.object(store, "_check", side_effect=hang)
    patcher.start()
    return release, patcher


class WiringCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = self.root / "state"
        (self.state / "jobs").mkdir(parents=True)
        env = {k: v for k, v in os.environ.items() if not k.endswith(("LIVE_CHANNEL", "LOCK_ROOT"))}
        env.update(COVEY_LIVE_CHANNEL="1", COVEY_LOCK_ROOT=str(self.root / "lr"))
        patcher = mock.patch.dict(os.environ, env, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.logs = []
        self.addCleanup(live.stop_hub)

    def start(self):
        hub = live.start_hub(self.state, self.logs.append)
        self.assertIsNotNone(hub)
        for folder in live_channel.FOLDERS:
            store = directory_store(self.state / folder)
            self.addCleanup(store.unfollow)
            store.catch_up()
        hub.follow()
        return hub


class RunnerWriteTest(WiringCase):
    def test_a_runners_write_reaches_the_bridges_memory_with_the_catch_up_stuck(self):
        upsert_job_record(self.state, "om_run", status="queued", topic_id="t", job_id=7)
        self.start()
        jobs = directory_store(self.state / "jobs")
        release, patcher = stuck(jobs)
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        jobs.kick.set()  # The follow thread goes into its catch-up, and hangs there.
        heard = threading.Event()

        def callback(folder, name):
            if (folder, name) == ("jobs", "om_run.json"):
                heard.set()
        listen(callback)
        self.addCleanup(unlisten, callback)
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        done = subprocess.run([sys.executable, "-B", "-c", RUNNER, str(self.state)], env=env, capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(heard.wait(10))
        begun = time.monotonic()
        found = [record["status"] for _, record in jobs.query(topic_id="t")]
        self.assertLess(time.monotonic() - begun, 1)
        self.assertEqual(found, ["running"])
        self.assertGreaterEqual(live.hub().counts["rec"], 1)


TRACER = """
import json, sys
from pathlib import Path
from covey.core import live_channel
from covey.core.trace_store import save_trace
state = Path(sys.argv[1])
assert live_channel.connect(state) is not None
for count in range(1, 4):
    save_trace(state, "om_run", {"steps": {f"s{n}": {"title": str(n)} for n in range(count)}, "summary": "x" * count})
point = state / "checkpoints" / "om_run.json"
point.parent.mkdir(exist_ok=True)
point.write_text(json.dumps({"phase": "p", "next_step": "n"}))
live_channel.sender().checkpoint("om_run", str(point), None, point.read_bytes())
assert live_channel.sender().flush(5)
"""


class RunnerTraceTest(WiringCase):
    def test_a_runners_trace_and_checkpoint_reach_the_bridges_copy(self):
        from covey.core.trace_store import load_trace
        hub = self.start()
        env = {**os.environ, "PYTHONPATH": str(REPO)}
        done = subprocess.run([sys.executable, "-B", "-c", TRACER, str(self.state)], env=env, capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        deadline = time.monotonic() + 10
        while (hub.book.trace("om_run") is None or hub.book.checkpoint(str(self.state / "checkpoints" / "om_run.json")) is None) \
                and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(hub.book.trace("om_run"), load_trace(self.state, {"key": "om_run"}))
        self.assertEqual(hub.book.checkpoint(str(self.state / "checkpoints" / "om_run.json"))["next_step"], "n")


class SignalTest(WiringCase):
    def test_a_runners_signal_wakes_the_watch_of_its_run_directory(self):
        from covey.app.turns import detached
        hub = self.start()
        event = live.waiter("om_sig")
        sender = live_channel.Sender(self.state)
        self.addCleanup(sender.close)
        looks = []
        gateway = mock.Mock()
        gateway.runtime.shutdown.is_set.return_value = False

        def here(directory):
            looks.append(time.monotonic())
            return len(looks) < 3
        with mock.patch.object(detached, "here", side_effect=here), mock.patch.object(detached, "serve_requests"):
            threading.Timer(0.05, sender.run, args=("om_sig", "exit")).start()
            threading.Timer(0.1, sender.run, args=("om_sig", "request")).start()
            begun = time.monotonic()
            self.assertTrue(detached.watch_until_exit(gateway, None, None, None, self.root / "runs" / "om_sig"))
        self.assertLess(time.monotonic() - begun, 0.45)  # Not two 0.5 s waits.
        self.assertGreaterEqual(hub.counts["run"], 1)
        self.assertNotIn("om_sig", hub.waiters)
        self.assertIsNot(live.waiter("om_sig"), event)


class DiagnosticsTest(WiringCase):
    def test_the_health_snapshot_and_the_doctor_say_what_the_channel_carries(self):
        from covey.service.doctor_words import NOTE, INFO, live_rows
        self.assertIsNone(live.snapshot())
        self.start()
        sender = live_channel.Sender(self.state)
        self.addCleanup(sender.close)
        sender.hello("om_x", "rel", "start")
        sender.record("jobs", "om_x.json", b'{"revision": 1, "status": "running"}', 1)
        deadline = time.monotonic() + 5
        while live.hub().counts["rec"] < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        found = live.snapshot()
        self.assertEqual((found["runners"], found["counts"]["rec"]), (1, 1))
        self.assertEqual(found["files"]["files"], 0)  # The copy of the page's files is on with the channel (core/file_cache.py).
        live.stop_hub()
        self.assertIsNone(file_cache.state())
        self.start()
        self.assertEqual(set(found["follow"]), set(live_channel.FOLDERS))
        rows = live_rows(found, "bridge.log")
        self.assertEqual([mark for mark, _, _ in rows], [INFO])
        self.assertIn("本机实时通道开着：1 个任务进程报到过，收到记录 1", rows[0][1])
        found["follow"]["jobs"]["busy"] = 45.0
        self.assertEqual([mark for mark, _, _ in live_rows(found, "bridge.log")], [INFO, NOTE])
        self.assertEqual(live_rows({}, "bridge.log"), [])


class BridgeWriteTest(WiringCase):
    def test_the_bridges_own_write_is_in_memory_before_its_listeners_hear(self):
        upsert_job_record(self.state, "om_b", status="queued", topic_id="t", job_id=1)
        self.start()
        jobs = directory_store(self.state / "jobs")
        release, patcher = stuck(jobs)
        self.addCleanup(patcher.stop)
        self.addCleanup(release.set)
        seen = []

        def callback(folder, name):
            if folder == "jobs":
                seen.append([record["status"] for _, record in jobs.query(topic_id="t")])
        listen(callback)
        self.addCleanup(unlisten, callback)
        upsert_job_record(self.state, "om_b", status="running", topic_id="t", job_id=1)
        self.assertEqual(seen, [["running"]])

    def test_live_ended_job_drops_cached_history_before_listeners_wake(self):
        topic = "t_live_drop"
        history = self.state / "topics" / topic / "history.jsonl"
        history.parent.mkdir(parents=True)
        history.write_text(json.dumps({"role": "user", "content": "ask"}) + "\n", encoding="utf-8")
        hub = self.start()
        with file_cache.reading():
            self.assertEqual(len(file_cache.read_text(history).splitlines()), 1)
        with history.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"role": "assistant", "content": "done-reply", "job_id": 9}) + "\n")
        seen_lines = []

        def callback(folder, name):
            if folder == "jobs":
                with file_cache.reading():
                    seen_lines.append(len(file_cache.read_text(history).splitlines()))

        listen(callback)
        self.addCleanup(unlisten, callback)
        body = json.dumps({"key": "om_9", "job_id": 9, "topic_id": topic, "status": "done"}).encode("utf-8")
        hub.dispatch({"t": "rec", "f": "jobs", "r": "om_9.json", "m": 1}, body, os.getpid())
        self.assertEqual(seen_lines, [2])


class OffTest(WiringCase):
    def test_off_no_socket_no_thread_and_the_runner_side_does_nothing(self):
        os.environ.pop("COVEY_LOCK_ROOT")
        self.assertIsNone(live.start_hub(self.state, self.logs.append))
        self.assertEqual(self.logs, [])
        self.assertFalse(any(t.name in ("live-channel",) or t.name.startswith("store-follow-") for t in threading.enumerate()))
        self.assertIsNone(live.runner_start(self.state, "k"))
        live.signal("k", "done")
        live.resync("k")
        live.flush()
        self.assertFalse((self.root / "lr").exists())

    def test_asked_for_without_a_lock_root_it_says_so_and_stays_off(self):
        os.environ.pop("COVEY_LOCK_ROOT")
        self.assertIsNone(live.start_hub(self.state, self.logs.append))
        self.assertEqual(self.logs, [])

    def test_a_socket_a_dead_bridge_left_is_taken_over(self):
        hub = self.start()
        hub.receiver.sock.close()  # Died: the file stays.
        hub.receiver.sock = None
        self.assertTrue(hub.receiver.path.exists())
        live.stop_hub()
        self.assertIsNotNone(live.start_hub(self.state, self.logs.append))


class ReleaseRootTest(unittest.TestCase):
    """runner.py and live.py find the release's root by their depth under it (app/turns/ since app/ was split)."""

    def test_the_release_a_runner_runs_and_names_is_the_checkouts_root(self):
        from covey.app.turns import runner
        self.assertEqual(runner.RELEASE, REPO)
        self.assertTrue((runner.RELEASE / "bin" / "covey_bridge.py").is_file())  # A prestarted runner's Bridge script.
        self.assertEqual(live.RELEASE, REPO.name)


if __name__ == "__main__":
    unittest.main()
