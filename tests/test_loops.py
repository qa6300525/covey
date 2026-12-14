"""core/loops.py: the Bridge's worker threads (supervised) and the periodic loop most of them run (every)."""
from __future__ import annotations

import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from covey.core.loops import BASE_DELAY, MAX_DELAY, STABLE_SECONDS, degraded_workers, every, supervised, worker_health_snapshot


class Shutdown(threading.Event):
    """Set after ``rounds`` timed waits, each recorded and returned at once."""

    def __init__(self, rounds):
        super().__init__()
        self.rounds, self.waits = rounds, []

    def wait(self, timeout=None):
        if timeout is None:
            return super().wait()
        self.waits.append(timeout)
        if len(self.waits) >= self.rounds:
            self.set()
        return self.is_set()


def runtime(rounds):
    logs = []
    return SimpleNamespace(shutdown=Shutdown(rounds), log=logs.append, logs=logs)


def failing(*args):
    raise KeyError("x")


class EveryTests(unittest.TestCase):
    def test_steps_run_in_turn_with_the_arguments_then_the_wait(self):
        rt, calls = runtime(2), []
        every(rt, 7, lambda *a: calls.append(("a", a)), lambda *a: calls.append(("b", a)), args=(1, 2))
        self.assertEqual(calls, [("a", (1, 2)), ("b", (1, 2))] * 2)
        self.assertEqual(rt.shutdown.waits, [7, 7])

    def test_an_isolated_step_that_fails_is_logged_and_the_next_runs(self):
        rt, calls = runtime(1), []
        every(rt, 5, failing, lambda: calls.append(1), isolate="outbox")
        self.assertEqual(rt.logs, [f"outbox step {__name__}.failing failed: KeyError"])
        self.assertEqual(calls, [1])

    def test_without_isolation_a_failure_ends_the_loop(self):
        rt, calls = runtime(5), []
        with self.assertRaises(KeyError):
            every(rt, 5, failing, lambda: calls.append(1))
        self.assertEqual((calls, rt.shutdown.waits, rt.logs), ([], [], []))

    def test_nothing_runs_after_shutdown(self):
        rt = runtime(1)
        rt.shutdown.set()
        every(rt, 5, failing)


class SupervisedTests(unittest.TestCase):
    def test_a_thread_restarts_its_target_with_exponential_backoff_and_never_trips_permanently(self):
        rt, calls = runtime(8), []

        def target(ctx):
            calls.append((ctx, threading.current_thread().name))
            raise OSError("down")

        thread = supervised(rt, "outbox", target, "CTX")
        thread.join(10)
        self.assertEqual((thread.name, thread.daemon, thread.is_alive()), ("outbox", True, False))
        self.assertEqual(calls, [("CTX", "outbox")] * 8)
        self.assertEqual(rt.shutdown.waits, [5, 10, 20, 40, 80, 160, 300, 300])
        self.assertEqual(rt.logs[0], "worker outbox failed: OSError; consecutive=1 backoff=5s; restarting")
        self.assertEqual(rt.logs[-1], "worker outbox failed: OSError; consecutive=8 backoff=300s; restarting")
        degraded = degraded_workers(rt)
        self.assertEqual(len(degraded), 1)
        self.assertEqual(degraded[0]["name"], "outbox")
        self.assertEqual(degraded[0]["consecutive_failures"], 8)
        self.assertEqual(degraded[0]["total_failures"], 8)
        self.assertEqual(degraded[0]["backoff_seconds"], MAX_DELAY)
        self.assertEqual(degraded[0]["last_error"], "OSError")
        self.assertEqual(degraded[0]["state"], "retrying")

    def test_clean_return_resets_consecutive_failures_and_backoff(self):
        rt, outcomes = runtime(5), [ValueError("e1"), ValueError("e2"), None, KeyError("e3"), None]
        idx = 0

        def target():
            nonlocal idx
            item = outcomes[idx]
            idx += 1
            if item is not None:
                raise item

        thread = supervised(rt, "scheduled-topics", target)
        thread.join(10)
        self.assertEqual(rt.shutdown.waits, [5, 10, BASE_DELAY, 5, BASE_DELAY])
        self.assertEqual(degraded_workers(rt), [])
        snap = worker_health_snapshot(rt)["scheduled-topics"]
        self.assertEqual((snap["state"], snap["consecutive_failures"], snap["total_failures"], snap["backoff_seconds"]),
                         ("ok", 0, 3, 0))

    def test_stable_run_resets_backoff_before_counting_next_failure(self):
        rt = runtime(4)
        # 4 calls: first 3 fail quickly (0s elapsed), 4th runs STABLE_SECONDS+5 before failing.
        clocks = iter([100.0, 100.1, 101.0, 101.1, 102.0, 102.1, 200.0, 200.0 + STABLE_SECONDS + 5])

        def target():
            raise RuntimeError("boom")

        with mock.patch("covey.core.loops.time.monotonic", side_effect=lambda: next(clocks)):
            thread = supervised(rt, "sync", target)
            thread.join(10)
        self.assertEqual(rt.shutdown.waits, [5, 10, 20, 5])
        self.assertEqual(degraded_workers(rt)[0]["consecutive_failures"], 1)
        self.assertEqual(degraded_workers(rt)[0]["total_failures"], 4)

    def test_worker_health_is_observable_in_bridge_snapshot_and_doctor_words(self):
        import queue
        from covey.app.health import bridge_snapshot
        from covey.service.doctor_words import bridge_problems

        rt = SimpleNamespace(
            shutdown=threading.Event(),
            connection_health={"status": "receiving"},
            availability_health="not_probed",
            jobs=SimpleNamespace(queue=queue.Queue()),
            worker_health={
                "scheduled-topics": {
                    "name": "scheduled-topics",
                    "state": "retrying",
                    "consecutive_failures": 4,
                    "total_failures": 4,
                    "backoff_seconds": 40,
                    "last_error": "AttributeError",
                    "last_failed_at": 1700000000.0,
                    "last_started_at": 1700000000.0,
                }
            },
        )
        alive_thread = SimpleNamespace(is_alive=lambda: True)
        with mock.patch("covey.app.health.consumers_snapshot", return_value={
            "im.message.receive_v1": {"ready": True, "handling_seconds": 0},
            "card.action.trigger": {"ready": True, "handling_seconds": 0},
        }):
            snap = bridge_snapshot(rt, {"scheduled-topics": alive_thread})
        self.assertEqual(snap["status"], "ready")
        self.assertEqual(len(snap["worker_health"]), 1)
        self.assertEqual(snap["worker_health"][0]["backoff_seconds"], 40)
        problems = bridge_problems({"alive": True, "bridge": snap})
        self.assertTrue(any("scheduled-topics" in p and "退避 40s" in p for p in problems), problems)

    def test_run_once_worker_exits_cleanly_without_restarting(self):
        rt, calls = runtime(5), []

        def target(ctx):
            calls.append(ctx)

        target._run_once = True
        thread = supervised(rt, "main-search", target, "CTX")
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(getattr(thread, "_run_once_done", False))
        self.assertEqual(calls, ["CTX"])
        self.assertEqual(rt.shutdown.waits, [])

    def test_run_once_completed_worker_stays_healthy_in_bridge_snapshot(self):
        import queue
        from covey.app.health import bridge_snapshot

        rt = SimpleNamespace(
            shutdown=threading.Event(),
            connection_health={"status": "receiving"},
            availability_health="not_probed",
            jobs=SimpleNamespace(queue=queue.Queue()),
            worker_health={},
        )
        def warm_once():
            return None

        warm_once._run_once = True
        done_thread = supervised(rt, "main-search", warm_once)
        done_thread.join(5)
        self.assertFalse(done_thread.is_alive())
        alive_thread = SimpleNamespace(is_alive=lambda: True)
        dead_thread = SimpleNamespace(is_alive=lambda: False)
        consumers = {
            "im.message.receive_v1": {"ready": True, "handling_seconds": 0},
            "card.action.trigger": {"ready": True, "handling_seconds": 0},
        }
        with mock.patch("covey.app.health.consumers_snapshot", return_value=consumers):
            ready_snap = bridge_snapshot(rt, {"main-search": done_thread, "outbox": alive_thread})
            degraded_snap = bridge_snapshot(rt, {"main-search": done_thread, "outbox": dead_thread})
        self.assertEqual(ready_snap["status"], "ready")
        self.assertTrue(ready_snap["workers"]["main-search"])
        self.assertEqual(degraded_snap["status"], "degraded")
        self.assertTrue(degraded_snap["workers"]["main-search"])
        self.assertFalse(degraded_snap["workers"]["outbox"])


if __name__ == "__main__":
    unittest.main()
