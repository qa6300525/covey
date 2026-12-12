"""The shared base of the backends that run a Harness in a process of their own: the process on pipes and JSON-RPC over
it (core/stdio_process.py), how a turn of it ends (core/turn_outcome.py), a turn's tool limit (core/tool_limits_map.py)
and stopping, time limits and the quiet-process watch (core/process.py). One rule a test; the backends' own tests and
tests/test_harness_scenarios.py run them through each Harness."""

from __future__ import annotations

import collections
import os
import signal
import subprocess
import sys
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from support import REPO

from covey.core import harness, process as cprocess, tool_limits_map, turn_outcome
from covey.core.harness import RunResult
from covey.core.process import JobCancelled
from covey.core.stdio_process import JsonRpcProcess, StdioProcess, keep_lines

# A JSON-RPC peer: answers each request with its method and id, says a notification first, prints a line that is no
# object, writes its stderr, and leaves when its input closes (unless "stay" is its argument: then only a signal ends it).
PEER = r"""
import json, signal, sys, time
stay = sys.argv[1:] == ["stay"]
if stay:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
sys.stderr.write("  first  \nsecond\n"); sys.stderr.flush()
print(json.dumps({"jsonrpc": "2.0", "method": "hello", "params": {}}), flush=True)
print("not json", flush=True)
for line in sys.stdin:
    row = json.loads(line)
    if "method" in row and "id" in row:
        print(json.dumps({"jsonrpc": "2.0", "id": row["id"], "result": {"method": row["method"]}}), flush=True)
    else:
        print(json.dumps({"jsonrpc": "2.0", "method": "echo", "params": row}), flush=True)
while stay:
    time.sleep(0.1)
"""


class Peer(JsonRpcProcess):
    def __init__(self, *args):
        self.open([sys.executable, "-c", PEER, *args], cwd=str(REPO), env=dict(os.environ))
        self.rows = []
        self.done = threading.Event()
        self.start()

    def received(self, row):
        self.rows.append(row)

    def ended(self):
        self.done.set()

    def close(self):
        self.end(1)
        self.join_readers(5)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            stream.close()


def wait_for(check, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


class StdioProcessTest(unittest.TestCase):
    def test_keep_lines_keeps_what_keep_returns_and_only_the_last_ones(self):
        ring = collections.deque(maxlen=2)
        keep_lines(["a\n", "skip\n", "b\n", "c\n"], ring, lambda line: None if "skip" in line else line.strip())
        self.assertEqual(list(ring), ["b", "c"])

    def test_json_rpc_ids_rows_notifications_answers_and_what_is_no_object(self):
        peer = Peer()
        self.addCleanup(peer.close)
        first, second = peer.next_id(), peer.next_id()
        self.assertEqual((first, second), (1, 2))
        peer.send(peer.row(id=first, method="ping", params={}))
        peer.notify("note", {"x": 1})
        peer.reply(7, {"ok": True})
        peer.reply(8, error=(-32601, "no"))
        self.assertTrue(wait_for(lambda: len(peer.rows) >= 5), peer.rows)
        self.assertEqual(peer.rows[0], {"jsonrpc": "2.0", "method": "hello", "params": {}})
        self.assertEqual(peer.rows[1], {"jsonrpc": "2.0", "id": 1, "result": {"method": "ping"}})
        echoed = [row["params"] for row in peer.rows[2:5]]
        self.assertEqual(echoed, [{"jsonrpc": "2.0", "method": "note", "params": {"x": 1}},
                                  {"jsonrpc": "2.0", "id": 7, "result": {"ok": True}},
                                  {"jsonrpc": "2.0", "id": 8, "error": {"code": -32601, "message": "no"}}])
        self.assertEqual(peer.invalid, 1)
        self.assertTrue(wait_for(lambda: len(peer.stderr_tail) == 2))
        self.assertEqual(list(peer.stderr_tail), ["first", "second"])

    def test_rows_without_a_version_for_a_peer_that_takes_none(self):
        class Bare(JsonRpcProcess):
            VERSION = None
        self.assertEqual(Bare().row(id=3, method="m", params={}), {"id": 3, "method": "m", "params": {}})

    def test_a_peer_that_leaves_when_its_input_closes_is_gone_without_a_signal(self):
        peer = Peer()
        self.addCleanup(peer.close)
        self.assertTrue(peer.end(5))
        self.assertTrue(peer.join_readers(5))
        self.assertTrue(peer.done.is_set())
        self.assertEqual(peer.process.returncode, 0)

    def test_a_peer_that_stays_is_stopped_with_its_group_after_the_wait(self):
        peer = Peer("stay")
        self.addCleanup(peer.close)
        self.assertTrue(wait_for(lambda: peer.rows))  # Its SIGTERM handler is in place.
        started = time.monotonic()
        self.assertTrue(peer.end(0.3, grace=0.5))
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(peer.process.returncode, -signal.SIGKILL)  # TERM ignored: KILL after the grace.

    def test_a_write_that_fails_raises_what_the_backend_says(self):
        class Broken(JsonRpcProcess):
            def write_failed(self):
                return LookupError("closed")

        class Pipe:
            def write(self, data):
                raise BrokenPipeError
        peer = Broken()
        peer.lock = threading.RLock()
        peer.process = SimpleNamespace(stdin=Pipe())
        with self.assertRaises(LookupError) as caught:
            peer.send({"id": 1})
        self.assertIsInstance(caught.exception.__cause__, BrokenPipeError)

    def test_an_exited_process_is_not_waited_on_but_what_it_left_in_its_group_goes(self):
        stdio = StdioProcess()
        stdio.process = SimpleNamespace(poll=lambda: 0)  # No stdin, no wait: neither is touched.
        with mock.patch("covey.core.stdio_process.kill_leftovers") as leftovers:  # A stand-in: no group to signal.
            self.assertTrue(stdio.end(5))
        leftovers.assert_called_once_with(stdio.process)


class Code:
    def __init__(self, enabled=True, storage_failed=False):
        self.enabled, self.storage_failed = enabled, storage_failed


class TurnOutcomeTest(unittest.TestCase):
    def test_what_ended_a_turn_as_its_status_and_code(self):
        state = Code()
        self.assertEqual(turn_outcome.ended(JobCancelled("x"), state, "failed"), ("cancelled", "cancelled"))
        self.assertEqual(turn_outcome.ended(JobCancelled("x"), state, "failed", why="timeout"), ("timed_out", "timeout"))
        self.assertEqual(turn_outcome.ended(subprocess.TimeoutExpired("x", 1), state, "failed"), ("timed_out", "timeout"))
        self.assertEqual(turn_outcome.ended(OSError(), state, "failed"), ("failed", "process_exit"))
        self.assertEqual(turn_outcome.ended(OSError(), state, "failed", rc=0), ("failed", "transport_error"))
        self.assertEqual(turn_outcome.ended(ValueError(), state, "failed"), ("failed", "protocol_error"))
        self.assertEqual(turn_outcome.ended(ValueError(), Code(storage_failed=True), "failed"), ("failed", "storage_failed"))
        # A failure that does not decide the status leaves it as the turn had come to it.
        self.assertEqual(turn_outcome.ended(ValueError(), state, "completed"), ("completed", "protocol_error"))

    def test_the_old_protocol_raises_the_stop_as_before(self):
        state = Code(enabled=False)
        stop = JobCancelled("x")
        with self.assertRaises(JobCancelled) as caught:
            turn_outcome.ended(stop, state, "failed")
        self.assertIs(caught.exception, stop)
        with self.assertRaises(subprocess.TimeoutExpired) as caught:
            turn_outcome.ended(subprocess.TimeoutExpired("inner", 1), state, "failed", label="agy", timeout=30)
        self.assertEqual((caught.exception.cmd, caught.exception.timeout), ("agy", 30))
        self.assertTrue(caught.exception.__suppress_context__)
        self.assertEqual(turn_outcome.ended(OSError(), state, "failed"), ("failed", "process_exit"))

    def test_a_process_left_running_is_stopped_and_not_counted_cleaned_up(self):
        class Proc:
            code = None

            def poll(self):
                return self.code
        proc = Proc()
        stopped = []
        original = turn_outcome.stop_group
        turn_outcome.stop_group = lambda process, grace: (stopped.append(grace), setattr(process, "code", -15))
        self.addCleanup(setattr, turn_outcome, "stop_group", original)
        self.assertTrue(turn_outcome.reap(proc))
        self.assertEqual(stopped, [cprocess.GRACE])
        self.assertFalse(turn_outcome.cleaned_up(proc, None, True))
        self.assertFalse(turn_outcome.reap(proc))  # Gone: nothing more.
        self.assertFalse(turn_outcome.reap(None))
        self.assertTrue(turn_outcome.cleaned_up(proc, None, False))
        self.assertTrue(turn_outcome.cleaned_up(proc, -15, False))
        self.assertFalse(turn_outcome.cleaned_up(proc, 0, False))  # Not the exit its reader saw.
        self.assertFalse(turn_outcome.cleaned_up(None, None, False))

    def test_the_failure_event_and_the_words_on_a_failed_result(self):
        self.assertEqual(list(turn_outcome.failure_data("failed", "x", rc=2, stderr=("a",))),
                         ["status", "code", "stage", "exit_code", "stderr"])
        data = turn_outcome.failure_data("failed", "x", "initialize", rc=2, stderr=[], reason="r", process_exit_code=1)
        self.assertEqual(data, {"status": "failed", "code": "x", "stage": "initialize", "reason": "r",
                                "process_exit_code": 1, "stderr": []})
        failed = RunResult("text", "sid", True, failure_detail="kept")
        self.assertEqual(turn_outcome.with_said(failed, "said").backend_said, "said")
        self.assertEqual(turn_outcome.with_said(failed, "said").failure_detail, "kept")
        self.assertEqual(turn_outcome.with_said(failed, "", "detail").failure_detail, "detail")
        self.assertIs(turn_outcome.with_said(failed), failed)
        done = RunResult("text", "sid", False)
        self.assertIs(turn_outcome.with_said(done, "said", "detail"), done)


class ToolLimitsMapTest(unittest.TestCase):
    def ctx(self, limit=None):
        return SimpleNamespace(options={} if limit is None else {tool_limits_map.TOOL_LIMIT: limit})

    def test_each_limit_and_what_it_holds_a_turn_to(self):
        read, proxy, consult, lead = (tool_limits_map.READ, tool_limits_map.PROXY, tool_limits_map.CONSULT,
                                      tool_limits_map.LEAD)
        self.assertEqual([tool_limits_map.reading(self.ctx(each)) for each in (None, read, proxy, consult, lead)],
                         [False, True, False, True, True])
        self.assertEqual([tool_limits_map.bridge_tools(self.ctx(each)) for each in (None, read, proxy, consult, lead)],
                         [True, True, True, False, True])
        self.assertEqual(tool_limits_map.DEVICE_TOOLS, (lead, read))
        table = {consult: "c", lead: "l"}
        self.assertEqual([tool_limits_map.by_limit(self.ctx(each), table, "d") for each in (None, consult, lead, read)],
                         ["d", "c", "l", "d"])

    def test_the_harness_names_them_where_they_were_always_imported_from(self):
        self.assertEqual((harness.TOOL_LIMIT, harness.READ, harness.PROXY, harness.CONSULT, harness.LEAD),
                         ("tool_limit", "read", "proxy", "consult", "lead"))


class ProcessStopsTest(unittest.TestCase):
    def test_a_time_limit_and_the_seconds_a_next_process_gets(self):
        self.assertIsNone(cprocess.deadline(0))
        self.assertFalse(cprocess.expired(None))
        self.assertEqual(cprocess.seconds_left(None), 0)
        at = cprocess.deadline(100)
        self.assertFalse(cprocess.expired(at))
        self.assertTrue(cprocess.expired(at, at))
        self.assertIn(cprocess.seconds_left(at), (99, 100))
        self.assertEqual(cprocess.seconds_left(time.monotonic() - 5), 1)  # Past it: at least one second.

    def test_kill_group_kills_what_a_leader_left_in_its_group(self):
        leader = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time;"
                                   "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']);"
                                   "print('up', flush=True); time.sleep(60)"],
                                  stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.addCleanup(lambda: leader.poll() is None and leader.kill())
        self.assertEqual(leader.stdout.readline().strip(), "up")
        cprocess.kill_group(leader.pid)
        self.assertEqual(leader.wait(timeout=10), -signal.SIGKILL)
        self.assertTrue(wait_for(lambda: not any(pid for pid in _members(leader.pid))))
        leader.stdout.close()
        cprocess.kill_group(leader.pid)  # Gone: never raises.

    def test_stop_pidfds_terms_then_kills_what_stays(self):
        code = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); print('up', flush=True); time.sleep(60)"
        stays = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        leaves = subprocess.Popen([sys.executable, "-c", "print('up', flush=True); import time; time.sleep(60)"],
                                  stdout=subprocess.PIPE, text=True)
        for proc in (stays, leaves):
            self.addCleanup(lambda proc=proc: proc.poll() is None and proc.kill())
            self.assertEqual(proc.stdout.readline().strip(), "up")
            self.addCleanup(proc.stdout.close)
        start = {proc.pid: cprocess.procfs.stat(proc.pid).start_ticks for proc in (stays, leaves)}
        self.assertIsNone(cprocess.pidfd_of(stays.pid, start[stays.pid] + 1))  # Another process's start: none.
        fds = {cprocess.pidfd_of(proc.pid, start[proc.pid]): proc for proc in (stays, leaves)}
        sent = []

        def send(fd, proc, signum):
            sent.append((proc.pid, signum))
            signal.pidfd_send_signal(fd, signum)
        try:
            cprocess.stop_pidfds(fds, send, grace=2, kill_wait=5)
        finally:
            for fd in fds:
                os.close(fd)
        self.assertEqual(fds, {})
        self.assertEqual(sent, [(stays.pid, signal.SIGTERM), (leaves.pid, signal.SIGTERM), (stays.pid, signal.SIGKILL)])
        self.assertEqual((stays.wait(5), leaves.wait(5)), (-signal.SIGKILL, -signal.SIGTERM))

    def test_the_idle_watch_acts_once_when_quiet_too_long(self):
        acted = []

        class Watch(cprocess.IdleWatch):
            name = "test-idle"
            quiet = False

            def idle(self, now):
                return self.quiet

            def on_idle(self):
                acted.append(threading.current_thread().name)
                return True
        watch = Watch(60, 0.02).start()
        self.addCleanup(watch.stop)
        time.sleep(0.1)
        self.assertEqual(acted, [])
        watch.quiet = True
        self.assertTrue(wait_for(lambda: acted))
        time.sleep(0.1)
        self.assertEqual(acted, ["test-idle"])
        off = Watch(0, 0.02).start()  # No limit: no watch at all.
        off.quiet = True
        time.sleep(0.1)
        self.assertEqual(acted, ["test-idle"])


def _members(pgid):
    found = []
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            row = cprocess.procfs.stat(entry.name)
            if row is not None and row.pgrp == pgid and row.state != "Z":
                found.append(int(entry.name))
    return found


if __name__ == "__main__":
    unittest.main()
