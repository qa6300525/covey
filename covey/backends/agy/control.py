"""The controls of a running agy turn: supplements and stopping a command (AgyControl), and the watch that stops a
process whose model request hung (StallWatch, COVEY_AGY_STALL_MINUTES; core/process.py IdleWatch)."""
from __future__ import annotations

import logging
import os
import signal
import threading
import time

from covey.backends.agy.words import BETWEEN_RESUMED, RESUMED
from covey.core.process import GRACE, IdleWatch, descendants, kill_leftovers, stop_group, stop_left
from covey.core.steer import SteerRefused, keeps_running, refuse_steer, steer_text

STOP_SECONDS = GRACE  # How long the commands a stopped turn left running get to exit before they are killed.
# StallWatch (T1051): a process that printed nothing this long while none of its steps was under way is stopped, its
# model request hung. agy prints nothing while its model thinks; of 1842 requests to an overloaded endpoint that came
# back (2026-11-27 to 11-30) the slowest took 59 s to its first event and at most 298 s more to the next line of agy's
# log, while seven it left open hung their turns 13 to 103 minutes, each until the owner stopped it.
STALL_MINUTES = 10
STALL_LOOK = 5.0  # Seconds between two looks of StallWatch.


def stall_seconds() -> float:
    """How long agy may stay silent before StallWatch stops it, in seconds."""
    return float(STALL_MINUTES * 60)


class AgyControl:
    """The task's controls: a supplement is held and is the next process's message. While a tool or subagent step runs
    it waits for the step to end (``step_done``), then stops the running agy (SIGINT); with no step running it stops it
    at once. ``stop_command`` stops the step's command for an urgent one. Writes are never replayed (rule 6): an
    accepted supplement is held here until a process takes it. On a device (``device``) there is no supplement:
    ``supports_steer`` is false, so app/steer/steering.py sends none."""
    native_blocking_questions = False
    supports_steer = True
    awaiting_answer = False

    def __init__(self, emit, *, device=False):
        self.emit = emit
        self.device = bool(device)
        if self.device:
            self.supports_steer = False
        self.user_requests = set()
        self.lock = threading.Lock()
        self.process = None
        # The running process took its words in (its root user_input step, StreamRows.on_line); a supplement before it
        # is not ready (SteerNotReady): app/steer/steering.py holds it and sends it again once it is.
        self.ready = False
        self.closing = False
        self.pending = []  # (text, event id), until a process takes them
        self.reaper = None  # The thread that stops what a stopped process left running, once it has exited.
        self.stopping = False
        self.steps = {}  # The running process's tool and subagent steps still running: step key -> its command ("" none).
        self.cut = False  # The process was stopped while a step ran or at once (not between two steps): RESUMED says so.
        self.note = ""  # What stop_command tells the model of why its command ended, ahead of the supplements.
        self.stalled = False  # StallWatch stopped the running process: its model request hung (``take_stall``).

    def steer(self, text, event_id):
        if self.device:
            raise SteerRefused("设备上的 Antigravity 不能在执行中补充，请发送下一轮要求")
        with self.lock:
            refuse_steer(text, closing=self.closing, ready=self.ready or self.stopping, label="Antigravity")
            self.pending.append((steer_text(text), event_id))
            if self.stopping or self.steps:
                # Already stopping for an earlier one: both go on together. A step runs: its end (step_done) stops the
                # process, so a command such as the whole test run is not cut off by a supplement.
                return
            self.interrupt(cut=True)

    def interrupt(self, *, cut):
        """Stop the running agy with SIGINT, its reaper after it. Under ``self.lock``. Nothing when there is none
        running (between two processes: the next one takes the supplements)."""
        process = self.process
        if self.stopping or process is None or process.poll() is not None:
            return False
        self.stopping = True
        self.cut = self.cut or cut
        left = descendants(process.pid)
        try:
            os.kill(process.pid, signal.SIGINT)
        except OSError:
            pass
        # Once agy has exited: a command it left may hold its output open, so this cannot wait for its end.
        self.reaper = threading.Thread(target=self.reap, args=(process, left), daemon=True)
        self.reaper.start()
        return True

    def step_started(self, key, command=""):
        with self.lock:
            self.steps[key] = str(command or "")

    def step_done(self, key):
        """A step ended. The last one running with a supplement held stops the process, once (``stopping``)."""
        with self.lock:
            self.steps.pop(key, None)
            if self.steps or not self.pending or self.closing:
                return
            self.interrupt(cut=False)

    def stop_command(self, note="", only=None):
        """Stop the command the running step is, so the supplements held are read now (app/steer/steer_interrupt.py): the
        same SIGINT as a supplement at once, ``note`` (why the command ended) ahead of them in the next process's
        message; ``only``: only when it holds for each command (core/steer.py ``waits_only``). Returns {"stopped":
        [commands]}, {"kept": command} for one never stopped (core/steer.py ``keeps_running``), or {"reason": why
        nothing was stopped}."""
        with self.lock:
            if self.device:
                return {"reason": "任务在设备上运行，不能从这里停命令"}
            if self.closing:
                return {"reason": "任务正在收尾"}
            if self.stopping:
                return {"reason": "任务正在停下来读补充"}
            if not self.steps:
                return {"reason": "模型现在没有在等命令"}
            commands = [command for command in self.steps.values() if command]
            if not commands:
                return {"reason": "模型现在在等子任务，不是命令"}
            kept = next((command for command in commands if keeps_running(command)), None)
            if kept is not None:
                return {"kept": kept}
            if only is not None and not all(only(command) for command in commands):
                return {"reason": "正在跑的命令不只是在等测试或等待"}
            if not self.pending:
                return {"reason": "没有等着读的补充"}
            if not self.interrupt(cut=True):
                return {"reason": "任务进程已经结束"}
            if note:
                self.note = steer_text(note)
        return {"stopped": commands}

    @staticmethod
    def reap(process, left):
        """Until agy has exited, keep adding what runs under it (a command it was starting as it was stopped), then
        stop what is left; one that will not exit in STOP_SECONDS * 6 is stopped with its group."""
        seen = {identity["pid"]: identity for identity in left}
        deadline = time.monotonic() + STOP_SECONDS * 6
        while process.poll() is None and time.monotonic() < deadline:
            seen.update((identity["pid"], identity) for identity in descendants(process.pid))
            time.sleep(0.05)
        if process.poll() is None:
            stop_group(process, STOP_SECONDS)
        stop_left(list(seen.values()), STOP_SECONDS)

    def take(self):
        """The held supplements as the next process's message and their event ids; ('', []) when none. Taken when
        the task ends (stopped, closed) they are not read: no ``steer_read`` follows, so app/steer/steering.py
        end_unread_steers tells the owner of each."""
        with self.lock:
            reaper, self.reaper = self.reaper, None
        if reaper is not None:
            reaper.join()
        with self.lock:
            pending, self.pending = self.pending, []
            cut, note, self.cut, self.note = self.cut, self.note, False, ""
            self.stopping, self.ready = False, False
            self.steps.clear()
        if not pending:
            return "", []
        words = "\n\n".join(text for text, _ in pending)
        return (RESUMED if cut else BETWEEN_RESUMED) + (note + "\n\n" if note else "") + words, [event_id for _, event_id in pending]

    def stall(self, process):
        """StallWatch found ``process``'s request hung: stop it as for a supplement between two steps, once. False when
        it is not the running one (a watch late after its process ended), stopping already, ending or gone."""
        with self.lock:
            if (process is None or process is not self.process or self.closing or self.stopping
                    or not self.interrupt(cut=False)):
                return False
            self.stalled = True
            return True

    def take_stall(self):
        """Whether StallWatch stopped the process that ended, once (after ``take``)."""
        with self.lock:
            stalled, self.stalled = self.stalled, False
        return stalled

    def started(self, process):
        with self.lock:
            self.process, self.ready = process, False

    def answer(self, request_id, answers):
        raise SteerRefused("Antigravity 没有原生问题")

    def reject_question(self, request_id, reason):
        raise SteerRefused("Antigravity 没有原生问题")

    def wait_for_answer(self, question):
        pass

    def close(self):
        with self.lock:
            self.closing, self.ready = True, False
            process = self.process
        if process is not None:
            # Its commands too, when agy has exited and one holds its output open: the turn waits on that, not agy.
            stop_group(process, STOP_SECONDS)
            kill_leftovers(process)


class StallWatch(IdleWatch):
    """One agy process's watch (core/process.py IdleWatch): once it has printed nothing for ``seconds`` (``rows.last``, or
    the end of a timer it waits for, ``rows.quiet_until``) while none of its tool or subagent steps is under way
    (``rows.under_way``), its model request hung, and ``control.stall`` stops it. Looks every ``look`` seconds until
    ``stop``; ``seconds`` 0: never."""
    name = "agy-stall-watch"

    def __init__(self, control, rows, seconds, look=None):
        super().__init__(seconds, STALL_LOOK if look is None else look)
        self.control, self.rows = control, rows

    def hung(self, now):
        rows = self.rows
        # Once agy said its result the turn is over: a process slow to exit after it is no hung request.
        return (rows.result is None and not rows.under_way
                and now - max(rows.last, rows.quiet_until) >= self.seconds)

    def idle(self, now):
        return self.hung(now)

    def on_idle(self):
        if not self.control.stall(self.rows.process):
            return False
        logging.getLogger(__name__).warning("agy printed nothing for %ss with no step under way: its model "
                                            "request hung, stopped to go on in the same conversation",
                                            round(self.seconds))
        return True
