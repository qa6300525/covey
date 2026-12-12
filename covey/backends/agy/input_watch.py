"""A command of agy's that waits for keyboard input nobody will type (InputWatch).

agy runs a ``run_command`` in a pseudo-terminal of its own, and in a headless turn nothing ever writes to it: a command
that reads its terminal waits there for good. ``tail -n 30 $(ls -t *.log | head -n 1)`` with no log to name reads its
standard input; measured 2026-12-10 on agy 1.5.27, it sat in read(0) on /dev/pts/5 for hours. Sent to the background, its
step stays under way and every later row of the stream waits behind it, the model's answer among them
(backends/agy/transcript.py), so the turn never ends and the page shows it as possibly stuck. Under Claude Code the same
command reads an empty standard input and ends at once.

So while a step is under way, every ``LOOK`` seconds InputWatch looks at the processes under the agy process: one that
has sat in a read of its terminal for ``WAIT`` seconds without a read finishing in between (core/procfs.py
``terminal_read``) is stopped alone (TERM, KILL after ``GRACE``). The rest of the command goes on, its step ends, agy
prints what it held back, and 执行过程 says which command waited and was stopped. Linux only (it reads /proc); not on a
device, whose processes are not here."""
from __future__ import annotations

import logging
from pathlib import Path
import platform
import threading
import time

from covey.core import procfs
from covey.core.process import GRACE, descendants, stop_left

WAIT = 120.0  # Seconds a process may sit in a read of its terminal before it is stopped.
LOOK = 10.0  # Seconds between two looks.
JOIN_SECONDS = 2.0  # How long ``stop`` waits for a look under way.
NOTE = "命令里的 `{command}` 在等键盘输入，Antigravity 的命令没人能输入，等了 {minutes} 分钟，已停下它，命令接着往下跑"


def command_of(pid) -> str:
    """What ``pid`` runs, for the note: its command line, at most 60 characters."""
    try:
        words = (Path("/proc") / str(pid) / "cmdline").read_bytes().split(b"\0")
    except OSError:
        return str(pid)
    line = " ".join(word.decode("utf-8", "replace") for word in words if word)
    return line if len(line) <= 60 else line[:59] + "…"


class InputWatch:
    """One agy process's watch (module docstring). ``start`` does nothing on a device (``adapter.home`` None) or where
    /proc cannot say what a process waits in; ``stop`` waits for a look under way, so nothing is stopped once the
    process has ended."""
    name = "agy-input-watch"

    def __init__(self, adapter, rows):
        self.adapter, self.rows = adapter, rows
        self.number = procfs.READ_SYSCALL.get(platform.machine().lower())
        self.done = threading.Event()
        self.thread = None
        self.seen = {}  # (pid, start_ticks) -> ((terminal, read count), since when (time.monotonic)), of the last look

    def start(self):
        if self.adapter.home is not None and self.number is not None and Path("/proc/self/syscall").exists():
            self.thread = threading.Thread(target=self.run, name=self.name, daemon=True)
            self.thread.start()
        return self

    def stop(self):
        self.done.set()
        if self.thread is not None:
            self.thread.join(JOIN_SECONDS)

    def run(self):
        while not self.done.wait(LOOK):
            try:
                self.look(time.monotonic())
            except Exception:
                # Never the turn's outcome: the command goes on waiting, as before.
                logging.getLogger(__name__).exception("agy input watch stopped")
                return

    def look(self, now):
        rows = self.rows
        process = rows.process
        if process is None or process.poll() is not None or rows.result is not None or not rows.under_way:
            self.seen = {}
            return
        seen = {}
        for identity in descendants(process.pid):
            pid = int(identity["pid"])
            found = procfs.terminal_read(pid, self.number)
            if found is None:
                continue
            key = (pid, identity["start_ticks"])
            before = self.seen.get(key)
            since = before[1] if before is not None and before[0] == found else now
            if now - since < WAIT:
                seen[key] = (found, since)
            elif not self.done.is_set():
                self.stop_reader(identity, found[0])
        self.seen = seen

    def stop_reader(self, identity, terminal):
        command = command_of(identity["pid"])
        logging.getLogger(__name__).warning("agy command %r sat in a read of %s for %ss: stopped it", command, terminal,
                                            round(WAIT))
        stop_left([identity], GRACE)
        now = time.time()
        with self.adapter.lock:
            self.adapter.emit("progress_note", {
                "id": f"agy-input-{identity['pid']}", "received_at": now,
                "text": NOTE.format(command=command, minutes=max(1, round(WAIT / 60)))})
