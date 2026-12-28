"""Regression tests for ``support.processes.Leftovers.threads`` and ``leftover_check``."""
from __future__ import annotations

import sys
import threading
import unittest

from support.processes import Leftovers, leftover_check


class LeftoversThreadsTest(unittest.TestCase):
    def test_short_child_spawned_before_parent_exits_finishes_within_timeout(self):
        leftovers = Leftovers()
        parent_ready = threading.Event()
        parent_go = threading.Event()
        child_done = threading.Event()
        holder: list[threading.Thread] = []

        def child_run():
            child_done.wait(0.02)

        def parent_run():
            parent_ready.set()
            parent_go.wait(2.0)
            child = threading.Thread(target=child_run, daemon=True, name="short-child")
            holder.append(child)
            child.start()

        parent = threading.Thread(target=parent_run, daemon=True, name="short-parent")
        parent.start()
        try:
            self.assertTrue(parent_ready.wait(2.0))
            parent_go.set()
            leaked = leftovers.threads(timeout=1.0)
            self.assertEqual(leaked, [])
            self.assertEqual(len(holder), 1)
            self.assertFalse(holder[0].is_alive())
        finally:
            parent_go.set()
            child_done.set()
            parent.join(2.0)
            for child in holder:
                child.join(2.0)

    def test_persistent_leaked_thread_detected_at_deadline(self):
        leftovers = Leftovers()
        started = threading.Event()
        release = threading.Event()

        def worker():
            started.set()
            release.wait(5.0)

        leaked_thread = threading.Thread(target=worker, daemon=True, name="persistent-leak")
        leaked_thread.start()
        try:
            self.assertTrue(started.wait(2.0))
            self.assertIn(leaked_thread, leftovers.threads(timeout=0))
            self.assertIn(leaked_thread, leftovers.threads(timeout=0.06))
        finally:
            release.set()
            leaked_thread.join(2.0)

    def test_parent_spawns_long_child_after_enumerate_snapshot_must_be_detected(self):
        for timeout in (0, 0.06):
            with self.subTest(timeout=timeout):
                self._assert_handoff_detected(timeout=timeout, via_module_check=False)
        with self.subTest(timeout=0.06, via_module_check=True):
            self._assert_handoff_detected(timeout=0.06, via_module_check=True)

    def _assert_handoff_detected(self, *, timeout: float, via_module_check: bool):
        if via_module_check:
            set_up, tear_down = leftover_check(timeout=timeout)
            set_up()
            leftovers = None
        else:
            leftovers = Leftovers()
            tear_down = None

        parent_ready = threading.Event()
        handover_go = threading.Event()
        child_started = threading.Event()
        release_child = threading.Event()
        holder: list[threading.Thread] = []

        def child_run():
            child_started.set()
            release_child.wait(5.0)

        def parent_run():
            parent_ready.set()
            handover_go.wait(2.0)
            child = threading.Thread(target=child_run, daemon=True, name="handoff-long-child")
            holder.append(child)
            child.start()

        parent = threading.Thread(target=parent_run, daemon=True, name="handoff-parent")
        parent.start()
        triggered = False
        old_trace = sys.gettrace()

        def trace_hook(frame, event, arg):
            nonlocal triggered
            if (not triggered and event == "return"
                    and frame.f_code is Leftovers._started.__code__
                    and isinstance(arg, list) and parent in arg):
                triggered = True
                handover_go.set()
                child_started.wait(2.0)
                parent.join(2.0)
            return trace_hook

        try:
            self.assertTrue(parent_ready.wait(2.0))
            sys.settrace(trace_hook)
            try:
                if via_module_check:
                    with self.assertRaises(AssertionError) as ctx:
                        tear_down()
                    self.assertIn("handoff-long-child", str(ctx.exception))
                else:
                    leaked = leftovers.threads(timeout=timeout)
                    self.assertTrue(triggered)
                    self.assertEqual([t.name for t in leaked], ["handoff-long-child"])
            finally:
                sys.settrace(old_trace)
            self.assertTrue(triggered)
        finally:
            handover_go.set()
            release_child.set()
            parent.join(2.0)
            for child in holder:
                child.join(2.0)


if __name__ == "__main__":
    unittest.main()
