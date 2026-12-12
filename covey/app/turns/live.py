"""The 本机实时通道 at the Bridge and in a task runner (core/live_channel.py, docs/runtime-locks.md 本机实时通道): the Bridge's
socket and what comes over it put in memory, its record stores following the disk; a runner's hello, signals and resync.

Off unless core/live_channel.py ``enabled``: then no socket, no thread, and every function here returns at once."""
from __future__ import annotations

import collections
import json
import os
import stat
import threading
import time
from pathlib import Path

from covey.core import background, checkpoint as checkpoints
from covey.core import file_cache, live_channel, storage_watch, trace_store
from covey.core.jobs import job_file, job_key
from covey.core.live_book import LiveBook
from covey.core.statuses import ENDED
from covey.core.store import directory_store, notify

RELEASE = Path(__file__).resolve().parents[3].name  # A runner's release (app/turns/ -> the root), in its hello.
LOG_EVERY = 60.0  # A failure handling a message is logged once in this long; what came, once a minute (``report``).

_hub = None


class Hub:
    """The Bridge's end of the channel: the socket (core/live_channel.py Receiver), the ``live-channel`` thread that
    takes each message to the record stores (JsonDirectoryStore.apply), and what the diagnostics say of it."""

    def __init__(self, state_dir, log):
        self.state = Path(state_dir)
        self.log = log
        self.receiver = live_channel.Receiver(state_dir)
        self.stopped = threading.Event()
        self.counts = collections.Counter()  # Messages taken, by type; "failed": handling one raised.
        self.runners = {}  # job key -> {"pid", "release", "why", "at"} of each runner's latest hello
        self.dropped = {}  # pid -> how many messages that runner said it dropped (its latest ``d``)
        self.last_at = None  # monotonic time of the latest message
        self.logged_at = 0.0
        self.reported_at = time.monotonic()
        self.reported = collections.Counter()  # ``counts`` as of the last report
        self.thread = None
        # Running tasks' traces and checkpoints (core/live_book.py): what the web page reads of them while they run.
        self.book = LiveBook(load=lambda key, start, end: trace_store.read_range(self.state, key, start, end), notify=notify)
        self.loader = None
        self.waiters = {}  # run directory name -> Event: its runner said done, exit or request (app/turns/detached.py)
        self.waiters_lock = threading.Lock()

    def start(self):
        self.receiver.bind()
        live_channel.serve_local(self.state, self.local, self.book.on_trace)
        checkpoints.use_live(self.book.checkpoint)
        file_cache.enable(background.FILE_CACHE)  # What the page and the boards read of the disk, from memory (core/file_cache.py).
        self.thread = threading.Thread(target=self.run, name="live-channel", daemon=True)
        self.thread.start()
        self.loader = threading.Thread(target=self.book.fill, args=(self.stopped,), name="live-trace-load", daemon=True)
        self.loader.start()
        return self

    def follow(self):
        """The record stores of the channel's folders follow the disk on their own threads (JsonDirectoryStore.follow):
        once the start's first read of the records is done (app/unified.py warm_records)."""
        for folder in sorted(live_channel.FOLDERS):
            store = directory_store(self.state / folder)
            if folder not in ("jobs", "questions"):  # Those the start read; this one too, so no query reads a record later.
                try:
                    store.warm()
                except Exception:  # noqa: BLE001 - only a head start: its follow thread catches up anyway
                    pass
            store.follow()

    def store(self, folder):
        return directory_store(self.state / folder)

    def local(self, folder, name, data, mono):
        """This process's own write (core/state.py atomic_write_bytes): into memory at once, before its listeners hear."""
        self.store(folder).apply(name, data, mono=mono, origin="local")

    def run(self):
        while not self.stopped.is_set():
            try:
                got = self.receiver.receive(1.0)
            except (OSError, AttributeError):  # Closed by stop().
                if self.stopped.is_set():
                    return
                time.sleep(0.5)
                continue
            if time.monotonic() - self.reported_at >= LOG_EVERY:
                self.report()
            if got is None or self.stopped.is_set():
                continue
            try:
                self.dispatch(*got)
            except Exception as exc:  # noqa: BLE001 - one message never stops the channel
                self.counts["failed"] += 1
                now = time.monotonic()
                if now - self.logged_at > LOG_EVERY:
                    self.logged_at = now
                    self.log(f"live channel: a {got[0].get('t')} message failed: {type(exc).__name__}")

    def dispatch(self, header, body, pid):
        kind = header["t"]
        self.counts[kind] += 1
        self.last_at = time.monotonic()
        self.dropped[pid] = int(header.get("d") or 0)
        if kind == "rec":
            if header["f"] == "jobs":
                try:
                    parsed = json.loads(body) if body else {}
                except (ValueError, TypeError):
                    parsed = {}
                if isinstance(parsed, dict) and (parsed.get("status") in ENDED or parsed.get("status") == "waiting_user"):
                    topic = str(parsed.get("topic_id") or "")
                    if topic:
                        file_cache.drop(self.state / "topics" / topic / "history.jsonl")
                        file_cache.drop(self.state / "topics" / topic / "topic.json")
            store = self.store(header["f"])
            store.apply(header["r"], body, rev=header.get("rev"), mono=header["m"], origin="live")
            if header["f"] == "jobs" and (store.records.get(header["r"]) or {}).get("status") in ENDED:
                self.book.ended(header["r"][:-len(".json")])
        elif kind == "trace":
            self.book.on_trace(header["key"], header["s"], header["e"], header["full"], body)
        elif kind == "cp":
            self.book.on_checkpoint(header["key"], header["path"], header.get("st"), body)
        elif kind == "run":
            self.waiter(header["key"]).set()
        elif kind == "hello":
            self.runners[header["key"]] = {"pid": pid, "release": header.get("rel", ""), "why": header["why"],
                                           "at": time.time()}
            while len(self.runners) > 256:
                self.runners.pop(next(iter(self.runners)))

    def report(self):
        """One log line of what came in the last minute, when anything did, and of a follow thread stuck on the disk."""
        self.reported_at = time.monotonic()
        came = {kind: count - self.reported.get(kind, 0) for kind, count in self.counts.items() if count > self.reported.get(kind, 0)}
        self.reported = collections.Counter(self.counts)
        stuck = [f"{folder}:{round(state['busy'])}s" for folder, state in self.follow_states().items() if state["busy"] > 5]
        if came or stuck:
            words = " ".join(f"{kind}={count}" for kind, count in sorted(came.items()))
            self.log(f"live channel: last minute {words or 'nothing'}" + (f"; catch-up stuck {' '.join(stuck)}" if stuck else ""))

    def follow_states(self):
        return {folder: self.store(folder).follow_state() for folder in sorted(live_channel.FOLDERS)}

    def snapshot(self):
        """What the Bridge's health snapshot says of the channel (app/health.py, service/doctor_words.py live_rows)."""
        follow = self.follow_states()
        return {"socket": str(self.receiver.path), "counts": dict(self.counts), "refused": dict(self.receiver.refused),
                "runners": len(self.runners), "dropped": sum(self.dropped.values()),
                "last_age": None if self.last_at is None else round(time.monotonic() - self.last_at, 1),
                "gaps": self.book.gaps, "files": file_cache.state(),
                "stale": sum(state["stale"] for state in follow.values()),
                "follow": {folder: {"busy": round(state["busy"], 1),
                                    "since": None if state["since"] is None else round(state["since"], 1)}
                           for folder, state in follow.items()}}

    def waiter(self, key):
        """The Event a runner's signals set, for the watch of its run directory ``key`` (made when first asked)."""
        with self.waiters_lock:
            event = self.waiters.get(key)
            if event is None:
                event = self.waiters[key] = threading.Event()
                while len(self.waiters) > 1024:
                    self.waiters.pop(next(iter(self.waiters)))
            return event

    def stop(self):
        self.stopped.set()
        with self.waiters_lock:
            for event in self.waiters.values():
                event.set()  # The watches look at the stop now.
        live_channel.reset()
        checkpoints.use_live(None)
        file_cache.disable()
        self.receiver.wake()
        self.book.wake.set()
        for thread in (self.thread, self.loader):
            if thread is not None and thread is not threading.current_thread():
                thread.join(timeout=2)
        self.receiver.close()


def start_hub(state_dir, log):
    """The Bridge's channel, started (app/unified.py main, before the records are read): the Hub, or None when it is off
    or cannot be had (said in one line, never in the way of the start)."""
    global _hub
    if not live_channel.enabled():
        return None
    try:
        hub = Hub(state_dir, log).start()
    except (OSError, ValueError) as exc:
        log(f"live channel off: {type(exc).__name__}: {exc}")
        return None
    _hub = hub
    log(f"live channel on at {hub.receiver.path}")
    return hub


def hub():
    """The Bridge's Hub while it runs; None without one (off, or a task runner)."""
    return _hub


def waiter(key):
    """What app/turns/detached.py watch_until_exit waits on besides its 0.5 s look: the Event the runner of run directory ``key``
    sets with its done, exit and requests; None without the channel."""
    current = _hub
    return None if current is None else current.waiter(key)


def forget_waiter(key, event):
    current = _hub
    if current is not None and event is not None:
        with current.waiters_lock:
            if current.waiters.get(key) is event:
                del current.waiters[key]


def snapshot():
    """The channel's part of the Bridge's health snapshot; None when it is off."""
    current = _hub
    return None if current is None else current.snapshot()


def book():
    """The Bridge's copy of running tasks' traces and checkpoints (core/live_book.py), None without the channel."""
    current = _hub
    return None if current is None else current.book


def stop_hub():
    global _hub
    if _hub is not None:
        _hub.stop()
    _hub = None


# A task runner's side ----------------------------------------------------------------------------------------------

def runner_start(state_dir, key, log=None):
    """A runner sends its writes from now on, and says hello: app/turns/runner.py _build, before the job runs."""
    sender = live_channel.connect(state_dir, log=log)
    if sender is not None:
        sender.hello(key, RELEASE, "start")
    return sender


def resync(key):
    """The Bridge restarted (the inbox's bridge_restarted): what this runner last sent, again."""
    sender = live_channel.sender()
    if sender is not None:
        sender.resync(key)


def signal(key, what):
    """``done``, ``exit`` (app/turns/runner.py _finish) or ``request`` (app/runner_ipc.py RunnerLink.enqueue) to the Bridge."""
    sender = live_channel.sender()
    if sender is not None:
        sender.run(key, what)


class CheckpointWatch:
    """A runner's look at its turn's checkpoint, every EVERY seconds on ``live-checkpoint``: when it changed (its inode,
    time or size), its content to the Bridge. The model writes it, not this process; the task monitor reads it only every
    2 s (15 s for a long task, core/longtask.py), later than the web page read it before the channel."""

    EVERY = 1.0

    def __init__(self, sender, key, path):
        self.sender, self.key, self.path = sender, key, str(path)
        self.stamp = None
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self.run, name="live-checkpoint", daemon=True)

    def start(self):
        self.thread.start()
        return self

    def run(self):
        while True:
            self.look()
            if self.stopped.wait(self.EVERY):
                return

    def look(self):
        try:
            with storage_watch.watched("查文件 " + storage_watch.named(self.path)):
                info = os.lstat(self.path)
            if not stat.S_ISREG(info.st_mode) or info.st_size > checkpoints.MAX_CHECKPOINT_BYTES:
                return
            stamp = (info.st_ino, info.st_mtime_ns, info.st_size)
            if stamp == self.stamp:
                return
            data = checkpoints.read_checkpoint_bytes(Path(self.path))
            if data is None:
                self.stamp = stamp
                return
            try:
                parsed = json.loads(data)
            except (UnicodeDecodeError, ValueError):
                self.stamp = stamp
                return
            if not isinstance(parsed, dict):
                self.stamp = stamp
                return
        except OSError:
            return
        self.stamp = stamp
        self.sender.checkpoint(self.key, self.path, stamp, data)

    def stop(self):
        """Stopped after one last look: the checkpoint as the turn left it goes too."""
        self.stopped.set()
        if self.thread.is_alive() and self.thread is not threading.current_thread():
            self.thread.join(timeout=2)
        self.look()


def watch_checkpoint(ctx, job):
    """The CheckpointWatch of ``job``'s turn in this runner, started (app/turns/worker.py, with the task monitor); None when
    the channel is off here or the turn has no checkpoint."""
    sender = live_channel.sender()
    path = str(getattr(job, "checkpoint_path", "") or "")
    if sender is None or not path:
        return None
    key = job_file(ctx.state_dir, job_key(job.message_id, job.job_id)).stem
    return CheckpointWatch(sender, key, path).start()


def flush(timeout=0.5):
    """What is still kept, sent before the runner exits: ``timeout`` seconds at most, none when no Bridge is there."""
    sender = live_channel.sender()
    if sender is not None:
        sender.flush(timeout)
