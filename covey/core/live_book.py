"""The Bridge's copy of running tasks' traces and checkpoints, as the 本机实时通道 brings them (core/live_channel.py,
app/turns/live.py): read there by the web page and the boards instead of from the network disk while a task runs.

A trace is put together from the lines its runner appends, each with its place in the file ([start, end) in bytes); a
line that does not follow the last one makes the copy read what it missed from the file (``load``, never on a reader's
thread) before it goes on; until then ``trace`` says None and the reader reads the file as without the channel. A
checkpoint is kept as last sent. Memory only: a task ended BOOK_KEEP seconds ago is let go, TRACES_MOST at most."""
from __future__ import annotations

import collections
import json
import threading
import time

from covey.core.trace_store import apply_lines, snapshot_of

BOOK_KEEP = 600.0
TRACES_MOST = 64


class _Trace:
    __slots__ = ("flat", "at", "loading", "waiting", "broken", "snapshot", "ended")

    def __init__(self):
        self.flat = {}
        self.at = 0  # Bytes of the file put in so far.
        self.loading = False  # What it missed is being read from the file.
        self.waiting = []  # (start, end, line) that came meanwhile, put in after it.
        self.broken = False  # What it missed could not be read: None until a whole file (``full``) comes.
        self.snapshot = None  # The last ``trace`` answer, until the next line.
        self.ended = None  # When its task ended (``ended``).


class LiveBook:
    def __init__(self, load=None, notify=None, clock=time.monotonic):
        """``load(key, start, end)``: bytes start..end of ``key``'s trace file, or None (run on the caller's thread of
        ``fill``, which ``schedule`` hands it to); ``notify(folder, key)``: a reader may want to look again."""
        self.load, self.notify, self.clock = load, notify, clock
        self.lock = threading.Lock()
        self.traces = collections.OrderedDict()  # key -> _Trace
        self.checkpoints = collections.OrderedDict()  # path -> (key, stamp, checkpoint, ended at or None)
        self.gaps = 0  # Lines that did not follow the last one.
        self.queue = collections.deque()  # keys whose missing part ``fill`` reads
        self.wake = threading.Event()

    # What comes ---------------------------------------------------------------------------------------------------

    def on_trace(self, key, start, end, full, line: bytes):
        with self.lock:
            trace = self._trace(key)
            if full:
                trace.flat, trace.at = apply_lines({}, line.decode("utf-8", "replace").splitlines()), end
                trace.loading, trace.waiting, trace.broken, trace.snapshot = False, [], False, None
            elif trace.broken or end <= trace.at:
                return
            elif start == trace.at and not trace.loading:
                trace.flat = apply_lines(trace.flat, line.decode("utf-8", "replace").splitlines())
                trace.at, trace.snapshot = end, None
            else:
                trace.waiting.append((start, end, line))
                if not trace.loading:
                    trace.loading = True
                    self.gaps += 1
                    self.queue.append(key)
                    self.wake.set()
                return
        self._told("traces", key)

    def on_checkpoint(self, key, path, stamp, body: bytes):
        try:
            value = json.loads(body)
        except (ValueError, UnicodeDecodeError):
            return
        if not isinstance(value, dict):
            return
        with self.lock:
            self.checkpoints.pop(path, None)
            self.checkpoints[path] = (key, stamp, value, None)
            self._prune()
        self._told("checkpoints", key)

    def ended(self, key):
        """``key``'s task ended: its copy is not read any more (the record says so) and goes after BOOK_KEEP."""
        now = self.clock()
        with self.lock:
            trace = self.traces.get(key)
            if trace is not None and trace.ended is None:
                trace.ended = now
            for path, (owner, stamp, value, ended) in list(self.checkpoints.items()):
                if owner == key and ended is None:
                    self.checkpoints[path] = (owner, stamp, value, now)
            self._prune()

    # What readers get --------------------------------------------------------------------------------------------

    def trace(self, key):
        """``key``'s trace snapshot (as core/trace_store.py load_trace's: shared, read only), or None: not here, or
        being put together from the file."""
        with self.lock:
            trace = self.traces.get(key)
            if trace is None or trace.loading or trace.broken or not trace.at:
                return None
            if trace.snapshot is None:
                trace.snapshot = snapshot_of(trace.flat)
            return trace.snapshot

    def checkpoint(self, path):
        """The checkpoint at ``path`` as last sent, or None."""
        with self.lock:
            found = self.checkpoints.get(str(path))
            return None if found is None else found[2]

    # Filling a gap, on a thread of its own (app/turns/live.py) ----------------------------------------------------------

    def fill(self, stop=None, wait=1.0):
        """Read what the traces queued for it missed, until ``stop`` is set: the ``live-trace-load`` thread's loop."""
        while stop is None or not stop.is_set():
            self.wake.wait(wait)
            self.wake.clear()
            while self.queue:
                self.fill_one(self.queue.popleft())
            if stop is None:
                return

    def fill_one(self, key):
        with self.lock:
            trace = self.traces.get(key)
            if trace is None or not trace.loading:
                return
            begin = trace.at
            until = min(start for start, _, _ in trace.waiting) if trace.waiting else begin
        data = self.load(key, begin, until) if self.load is not None and until > begin else b""
        with self.lock:
            trace = self.traces.get(key)
            if trace is None or not trace.loading or trace.at != begin:
                return
            if data is None:
                trace.loading, trace.waiting, trace.broken = False, [], True
                return
            trace.flat = apply_lines(trace.flat, data.decode("utf-8", "replace").splitlines())
            trace.at = until
            for start, end, line in sorted(trace.waiting):
                if end <= trace.at:
                    continue
                if start != trace.at:  # Another gap: read again.
                    trace.waiting = [item for item in trace.waiting if item[1] > trace.at]
                    self.queue.append(key)
                    self.wake.set()
                    return
                trace.flat = apply_lines(trace.flat, line.decode("utf-8", "replace").splitlines())
                trace.at = end
            trace.loading, trace.waiting, trace.snapshot = False, [], None
        self._told("traces", key)

    # --------------------------------------------------------------------------------------------------------------

    def _trace(self, key):
        trace = self.traces.get(key)
        if trace is None:
            trace = self.traces[key] = _Trace()
            self._prune()
        else:
            self.traces.move_to_end(key)
        return trace

    def _prune(self):
        now = self.clock()
        for key in [key for key, trace in self.traces.items() if trace.ended is not None and now - trace.ended > BOOK_KEEP]:
            del self.traces[key]
        for path in [path for path, entry in self.checkpoints.items() if entry[3] is not None and now - entry[3] > BOOK_KEEP]:
            del self.checkpoints[path]
        while len(self.traces) > TRACES_MOST:
            ended = next((key for key, trace in self.traces.items() if trace.ended is not None), None)
            self.traces.pop(ended if ended is not None else next(iter(self.traces)))
        while len(self.checkpoints) > TRACES_MOST:
            self.checkpoints.popitem(last=False)

    def _told(self, folder, key):
        if self.notify is not None:
            try:
                self.notify(folder, key)
            except Exception:  # noqa: BLE001 - a reader's wake-up never fails the copy
                pass
