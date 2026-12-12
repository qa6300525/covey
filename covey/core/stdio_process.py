"""A Harness's process on pipes (StdioProcess) and JSON-RPC over its stdin and stdout (JsonRpcProcess), for the backends
that keep one process for a turn: Claude Code's JSONL, Codex's App Server, an ACP agent.

The process is started in a session of its own, or on a device (core/process.py spawn_process); its stdout is read on a
thread, the last lines of its stderr kept on another (``keep_lines``, a bounded ring that never lets the pipe fill), its
writes go under one lock, and ``end`` closes its input, gives it a while to leave and then stops its whole group. Over it
JSON-RPC numbers our requests (``next_id``), hands each object the peer sends to ``received`` (its notifications, its own
requests, the answers to ours), counts the lines that are no object (``invalid``) and writes notifications and answers. A
write that fails raises and is never replayed. Standard library only.
"""
from __future__ import annotations

import collections
import json
import subprocess
import threading

from covey.core.process import GRACE, device_of, kill_leftovers, spawn_process, stop_group


def keep_lines(lines, ring, keep):
    """Each of ``lines`` (a stream's, read to its end) as ``keep`` returns it, into ``ring`` (a deque with a maxlen: the
    last ones only); a line ``keep`` returns empty or None for is left out."""
    for line in lines:
        kept = keep(line)
        if kept:
            ring.append(kept)


class StdioProcess:
    """A process a turn talks to over its stdin and stdout (``process``: the Popen face of core/process.py spawn_process, a
    device's included). ``spawn`` starts it; ``start_reader`` reads it on a daemon thread of its own (``readers``);
    ``_stderr`` keeps ``keep_stderr`` of each line of its stderr in ``stderr_tail``; ``lock`` is its writes'; ``end`` ends
    it. A subclass reads its stdout as its protocol says."""
    STDERR_KEPT = 30  # The last lines of stderr kept, for a failure no answer explains.
    device = False  # True for a process on a device (ctx.device): no pid, no group of ours.
    stopped = False  # True once ``end`` had to stop it: its exit code is then our signal's, not an error of its own.

    def spawn(self, argv, *, ctx, cwd, env, text=True, stderr=True, spawn=spawn_process):
        """Start ``argv`` with its three pipes: line-buffered text (``text``) or bytes; ``stderr`` false sends its stderr to
        /dev/null. ``spawn``: core/process.py spawn_process, or the name a backend imported it under, which its tests may
        replace."""
        self.device = bool(device_of(ctx))
        self.process = spawn(argv, ctx=ctx, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE if stderr else subprocess.DEVNULL,
                             **({"text": True, "bufsize": 1} if text else {}))
        self.lock = threading.RLock()
        self.stderr_tail = collections.deque(maxlen=self.STDERR_KEPT)
        self.readers = []
        return self.process

    def start_reader(self, target, *args, name=None):
        """Run ``target(*args)`` on a daemon thread (``name``, else the default with ``target``'s), kept in ``readers``."""
        thread = threading.Thread(target=target, args=args, daemon=True, name=name)
        self.readers.append(thread)
        thread.start()
        return thread

    def _stderr(self):
        """Read stderr to its end: ``keep_stderr`` of each line into ``stderr_tail``."""
        keep_lines(self.process.stderr, self.stderr_tail, self.keep_stderr)

    def keep_stderr(self, line):
        """What is kept of a line of stderr (empty or None: nothing): the line without the blanks at its ends."""
        return line.strip()

    def end(self, wait, grace=GRACE):
        """End the process: its input closed and ``wait`` seconds to leave by itself, then its whole group stopped
        (core/process.py stop_group with ``grace``), and what a command of it left in the group killed whether it left by
        itself or not (kill_leftovers): once it has exited, stop_group alone signals nothing. Whether it is gone."""
        if self.process.poll() is None:
            try:
                self.process.stdin.close()
                self.process.wait(timeout=wait)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                pass
        running = self.process.poll() is None
        self.stopped = self.stopped or running
        gone = not running or stop_group(self.process, grace)
        kill_leftovers(self.process)
        return gone

    def join_readers(self, timeout=1):
        """Wait up to ``timeout`` seconds for each reader; whether none is still reading."""
        for reader in self.readers:
            reader.join(timeout=timeout)
        return not any(reader.is_alive() for reader in self.readers)


class JsonRpcProcess(StdioProcess):
    """JSON-RPC 2.0 over the process's stdin and stdout, one JSON object a line each way; ``VERSION`` None writes rows
    without the ``jsonrpc`` member (as Codex's App Server takes them). ``open`` starts the process, ``start`` its readers:
    ``_read`` hands each object the peer sends to ``received`` and counts the lines that are none (``invalid``), and its
    end goes to ``ended``. ``send`` raises ``write_failed()`` for a row it could not write: never written again."""
    VERSION = "2.0"

    def open(self, argv, *, cwd, env, ctx=None):
        self.spawn(argv, ctx=ctx, cwd=cwd, env=env)
        self.counter = 0
        self.invalid = 0

    def start(self):
        """Read the process's stdout (``_read``) and stderr (``_stderr``), each on a thread of its own."""
        self.start_reader(self._read)
        self.start_reader(self._stderr)

    def _read(self):
        try:
            for line in self.process.stdout:
                try:
                    row = json.loads(line)
                except ValueError:
                    row = None
                if isinstance(row, dict):
                    self.received(row)
                elif line.strip():
                    self.invalid += 1
        finally:
            self.ended()

    def received(self, row):
        """One object the peer sent: a notification, a request of its own or the answer to one of ours."""
        raise NotImplementedError

    def ended(self):
        """The peer's stdout ended, or its reader failed: nothing more comes."""

    def write_failed(self):
        """The exception a row that could not be written raises."""
        return OSError("the process's input is closed")

    def send(self, row):
        with self.lock:
            try:
                self.process.stdin.write(json.dumps(row, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError) as exc:
                raise self.write_failed() from exc

    def next_id(self) -> int:
        """The id of our next request."""
        with self.lock:
            self.counter += 1
            return self.counter

    def row(self, **fields) -> dict:
        """A row to send with ``fields``, under the ``jsonrpc`` member when ``VERSION`` names one."""
        return {"jsonrpc": self.VERSION, **fields} if self.VERSION else fields

    def notify(self, method, params=None):
        self.send(self.row(method=method, params=params or {}))

    def reply(self, rid, result=None, error=None):
        """Answer a request of the peer's: ``result``, or ``error`` as (code, message)."""
        row = self.row(id=rid)
        if error is not None:
            row["error"] = {"code": error[0], "message": error[1]}
        else:
            row["result"] = result if result is not None else {}
        self.send(row)
