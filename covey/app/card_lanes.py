"""Card clicks run in order within a topic and in parallel across topics.

One consumer thread reads every card click. Handling a click on that thread
made a slow one (开始任务 creates and sends a task card, 2.9–4.2 s; 提交回答
4.4 s; 分叉 3.5–5.2 s) hold every other card's next click. Each
click now goes to its topic's lane: a later click in the same topic still waits
for the earlier one (a model choice before 开始任务 on a launch card), clicks
in other topics do not. Clicks without a topic get a lane per card message.

A click is acknowledged when its handler returns (its ``card action`` log line),
and Feishu wants that within 3 s. What a handler leaves for after that
(``after_ack``: every new task card and notice a click sends — 提交回答, 开始任务,
检查并继续, 重新排队执行, 留作下一轮) runs in its topic's
follow-up lane: the topic's follow-ups in order, while the topic's next click
need not wait. A follow-up ``beside`` the others (开始任务's receipt on its launch card,
S36) runs in a lane of its own, at the same time as the task cards.

A clean stop (``drain``) lets the clicks being handled and the acknowledged clicks'
follow-ups finish, for at most DRAIN_SECONDS: the user was told an answer is being sent.
Clicks not yet started are left. With lark-cli they were never acknowledged; over the
SDK connection they were (its toast), so each stays kept on disk until its run is
over (feishu/event_spool.py ``hold``) and a click left at a stop runs at the next start.
The clicks a controller's CardActionQueue accepted (app/card_queue.py,
Runtime.card_queues) run within the same time.
"""
from __future__ import annotations

from collections import deque
from contextlib import contextmanager
import functools
import queue
import threading
import time
import uuid

from covey.app.card_actions import click_kind
from covey.core import timing
from covey.feishu.event_spool import hold, settling

WORKERS = 4
FOLLOWUP_WORKERS = 8
LIMIT = 256  # Beyond this backlog a click is handled on the consumer thread, as before.
SLOW_WAIT_MS = 1000
DRAIN_SECONDS = 6  # Within the Manager's 15 s between SIGTERM and SIGKILL, with the rest of the stop.
_click = threading.local()  # On a thread handling a click: its follow-ups, and how they report a failure.


def is_collecting() -> bool:
    """Whether the current thread is inside ``collecting()`` or a card click lane deferring follow-ups."""
    return getattr(_click, "pending", None) is not None


def after_ack(work, *, beside=False):
    """Run ``work()`` once the click being handled is acknowledged, in its topic's follow-up lane;
    ``beside``: in a second lane of the topic, so the follow-ups need not wait for it nor it for them
    (a write to a card none of them touches). Off a card lane (a typed answer, a test calling a
    handler) it runs now and its exceptions reach the caller, as they did before follow-ups existed."""
    pending = getattr(_click, "pending", None)
    if pending is None:
        work()
    else:
        pending.append((work, getattr(_click, "report", None), beside))


def clicked_message() -> str:
    """The message id of the card whose click this thread is handling (before its acknowledgement), '' elsewhere: a
    write to several cards puts the one the owner is looking at first."""
    return getattr(_click, "message", "") or ""


def in_collecting() -> bool:
    """Whether this thread is inside ``collecting()`` (follow-ups collected for sequential kind-ordered execution)."""
    return bool(getattr(_click, "collecting", False))


def deferring() -> bool:
    """Whether ``after_ack`` on this thread keeps its work for after an acknowledgement (a card lane's click, ``collecting``)
    rather than running it now (a typed answer, a test calling a handler)."""
    return getattr(_click, "pending", None) is not None


@contextmanager
def collecting():
    """Off a card lane, the way a lane handles a click: inside this block ``after_ack`` keeps its work in the list it yields,
    [(work, report, beside)], for the caller to run once it has acknowledged what it was doing (app/web/web_sync.py: an operation
    of the web page, acknowledged at /sync/ack before the new task's card and the notices are sent, as a card click is)."""
    previous = getattr(_click, "pending", None)
    was_collecting = getattr(_click, "collecting", False)
    pending = []
    _click.pending = pending
    _click.collecting = True
    try:
        yield pending
    finally:
        _click.pending = previous
        _click.collecting = was_collecting


def run_follow_ups(pending, log):
    """Run the work ``collecting`` kept, non-``beside`` items before ``beside`` items so state-producing
    follow-ups (e.g. creating a continuation turn) are not delayed by independent card repaints; one that
    raises is logged and reported as a lane's follow-up is (``reporting``)."""
    ordered = [item for item in pending if not item[2]] + [item for item in pending if item[2]]
    for work, report, _ in ordered:
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - acknowledged already: its follow-up reports instead
            log(f"web op follow-up error: {type(exc).__name__}")
            if report is not None:
                try:
                    report(exc)
                except Exception as error:  # noqa: BLE001
                    log(f"web op follow-up failure not reported: {type(error).__name__}")


@contextmanager
def reporting(report):
    """Inside this block, a follow-up that fails calls ``report(exc)``: the reply its click's handler
    would have sent had the failure happened before the acknowledgement."""
    previous = getattr(_click, "report", None)
    _click.report = report
    try:
        yield
    finally:
        _click.report = previous


TOLD_KEPT = 500  # Card-and-button pairs whose failure was already told (the oldest forgotten first).


class CardLanes:
    def __init__(self, handle, lane_key, log, shutdown, health=None, notify=None):
        """``notify(event, ctx, exc)``: says under the card that its click was not handled (a click is acknowledged first,
        so no toast can); called at most once for one button of one card (``_tell``), outside the lock, a failure only logged."""
        self.handle, self.lane_key, self.log, self.shutdown, self.health = handle, lane_key, log, shutdown, health
        self.notify, self.told = notify, deque(maxlen=TOLD_KEPT)
        self.lock = threading.Lock()
        self.settled = threading.Condition(self.lock)
        self.lanes = {}  # lane -> deque of (work, queued_at, what); present while a worker owns it
        self.ready = queue.Queue()
        self.followup_ready = queue.Queue()
        self.size = 0
        self.followup_size = 0
        self.unsettled = 0  # Clicks being handled and follow-ups not yet run: what a clean stop waits for.
        self.started = False
        self.followup_started = False

    def submit(self, event, ctx):
        try:
            lane = self.lane_key(event, ctx)
        except Exception as exc:  # noqa: BLE001 - a lane is a scheduling hint, never a reason to drop a click
            self.log(f"card lane unavailable: {type(exc).__name__}")
            lane = ""
        arrival = timing.take_arrival()  # The click's flow counts from the consumer reading it.
        # Over the SDK connection the click stays kept on disk until its run is over, on whichever thread it runs.
        work = functools.partial(self.run, event, ctx, lane, arrival, hold())
        if not self._queue(lane, work, "card action"):
            if lane:
                self.log(f"card lanes busy backlog={self.size}; handling on the consumer thread")
            work()

    def _queue(self, lane, work, what, followup=False):
        """Queue ``work`` at the end of ``lane``; False when it is to run on this thread instead
        (no lane, or a backlog beyond LIMIT)."""
        with self.lock:
            if followup:
                if not self.followup_started:
                    self.followup_started = True
                    for n in range(FOLLOWUP_WORKERS):
                        threading.Thread(
                            target=self._work,
                            args=(self.followup_ready, True),
                            name=f"card-followup-{n}",
                            daemon=True,
                        ).start()
                if not lane or self.followup_size >= LIMIT:
                    return False
                self.followup_size += 1
                ready = self.followup_ready
            else:
                if not self.started:
                    self.started = True
                    for n in range(WORKERS):
                        threading.Thread(
                            target=self._work,
                            args=(self.ready, False),
                            name=f"card-lane-{n}",
                            daemon=True,
                        ).start()
                if not lane or self.size >= LIMIT:
                    return False
                self.size += 1
                ready = self.ready
            if lane in self.lanes:
                self.lanes[lane].append((work, time.monotonic(), what))
            else:
                self.lanes[lane] = deque([(work, time.monotonic(), what)])
                ready.put(lane)
        return True

    def run(self, event, ctx, lane="", arrival=None, settle=None):
        """Handle the click, then queue its follow-ups. ``settle`` (feishu/event_spool.py) is called once the handler
        is over, unless the handler queued the click's work for another thread (``hold``)."""
        token = uuid.uuid4().hex
        self._unsettle(1)
        flow = None
        try:
            # One timing line per click (core/timing.py): from its arrival to its last follow-up.
            flow = timing.begin("click", started=arrival, kind=click_kind(event), event=str(event.get("event_id") or "")[-10:],
                                message=str(event.get("message_id") or "")[-10:])
            if flow is not None:
                flow.note(feishu_ms=timing.delay_ms(event.get("timestamp"), flow.wall))
                flow.mark("lane")
            if self.health is not None:
                self.health.begin(token)
            message = str(event.get("message_id") or "")
            _click.pending, _click.report, _click.message = [], None, message
            try:
                with settling(settle):
                    self.handle(event, ctx)
            except Exception as exc:  # noqa: BLE001 - one click must not end a lane
                self.log(f"handle_card_action_event error: {exc}")
                self._tell(event, ctx, exc)
            finally:
                follow_ups, _click.pending, _click.message = _click.pending, None, ""
                timing.mark("ack")
                if self.health is not None:
                    self.health.end(token)
            label = (f"kind={click_kind(event)} "
                     f"event={str(event.get('event_id') or '')[-10:]}")
            for work, report, beside in follow_ups:
                name = "beside" if beside else "followup"
                follow_up = functools.partial(self._follow_up, timing.carry(work, name), report, label, message)
                self._unsettle(1)  # Before it is queued: a stop sees it from here until it has run.
                if not self._queue((name, lane) if lane else "", follow_up, "card follow-up", followup=True):
                    follow_up()
        finally:
            timing.end(flow)
            self._unsettle(-1)

    def _tell(self, event, ctx, exc):
        """The owner told once per card and button that the click failed: the next failure of the same one is only logged."""
        if self.notify is None:
            return
        key = (str(event.get("message_id") or ""), click_kind(event))
        with self.lock:
            if key in self.told:
                return
            self.told.append(key)
        try:
            self.notify(event, ctx, exc)
        except Exception as error:  # noqa: BLE001 - telling is a courtesy, never a reason to end the lane
            self.log(f"card click failure not told: {type(error).__name__}")

    def _unsettle(self, change):
        with self.settled:
            self.unsettled += change
            if not self.unsettled:
                self.settled.notify_all()

    def drain(self, timeout=DRAIN_SECONDS, queues=()):
        """On a clean stop, once ``shutdown`` is set: wait up to ``timeout`` seconds for the clicks
        being handled, the follow-ups of acknowledged clicks and then the clicks ``queues``
        (CardActionQueue) hold. False when some were left."""
        deadline = time.monotonic() + timeout
        settled = True
        with self.settled:
            while self.unsettled:
                left = deadline - time.monotonic()
                if left <= 0:
                    self.log(f"card follow-ups not finished at stop: {self.unsettled} left after {timeout} s")
                    settled = False
                    break
                self.settled.wait(left)
        return all([actions.wait_queued(deadline, timeout) for actions in queues]) and settled

    def _follow_up(self, work, report, label, message=""):
        token, started = uuid.uuid4().hex, time.monotonic()
        if self.health is not None:
            self.health.begin(token)
        previous_message = getattr(_click, "message", "")
        _click.message = message
        try:
            work()
        except Exception as exc:  # noqa: BLE001 - the click is acknowledged: its follow-up reports instead
            self.log(f"card follow-up error: {type(exc).__name__}")
            if report is not None:
                try:
                    report(exc)
                except Exception as error:  # noqa: BLE001
                    self.log(f"card follow-up failure not reported: {type(error).__name__}")
        finally:
            _click.message = previous_message
            if self.health is not None:
                self.health.end(token)
            self.log(f"card follow-up {label} elapsed_ms={(time.monotonic() - started) * 1000:.0f}")
            self._unsettle(-1)

    def _work(self, ready=None, followup=False):
        target_ready = self.ready if ready is None else ready
        # Stopping, a worker stays while drain waits: follow-ups still run, new clicks do not start.
        while not self.shutdown.is_set() or self.unsettled:
            try:
                lane = target_ready.get(timeout=.5)
            except queue.Empty:
                continue
            while True:
                with self.lock:
                    items = self.lanes[lane]
                    if items and self.shutdown.is_set() and items[0][2] == "card action":
                        # Not started while stopping: with lark-cli never acknowledged; over the SDK connection
                        # kept on disk, as nothing settled them, and run by the next start (feishu/event_spool.py).
                        self.size -= len(items)
                        items.clear()
                    if not items:
                        del self.lanes[lane]
                        break
                    work, queued_at, what = items[0]
                waited = (time.monotonic() - queued_at) * 1000
                if waited > SLOW_WAIT_MS:
                    behind = "clicks" if what == "card action" else "follow-ups"
                    self.log(f"{what} waited_ms={waited:.0f} behind earlier {behind} in its topic")
                work()
                with self.lock:
                    items.popleft()
                    if followup:
                        self.followup_size -= 1
                    else:
                        self.size -= 1
