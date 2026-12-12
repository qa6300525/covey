"""The Bridge's background threads: ``supervised`` keeps one running, ``every`` is the loop most of them run, ``Worker`` runs
the steps of a loop that must go on when one of them is stuck in a system call (an NFS open that never returns).
``runtime`` is anything with a ``shutdown`` event and a ``log(line)``, as app/runtime.py's Runtime. Standard library
only, and here rather than in app/runtime.py: core/maintenance.py runs one, and app/runtime.py imports modules
that start them."""
from __future__ import annotations

import queue
import threading
import time

from covey.core import storage_watch

BASE_DELAY = 5
MAX_DELAY = 300
STABLE_SECONDS = 60

_HEALTH_LOCK = threading.Lock()


def _health_bucket(runtime) -> dict:
    with _HEALTH_LOCK:
        bucket = getattr(runtime, "worker_health", None)
        if not isinstance(bucket, dict):
            bucket = {}
            try:
                setattr(runtime, "worker_health", bucket)
            except (AttributeError, TypeError):
                return bucket
        return bucket


def _record_worker_health(runtime, name: str, *, state: str, consecutive: int, total_failures: int,
                          backoff_seconds: int, last_error: str, last_failed_at: float | None,
                          last_started_at: float) -> None:
    bucket = _health_bucket(runtime)
    with _HEALTH_LOCK:
        bucket[name] = {
            "name": name,
            "state": state,
            "consecutive_failures": consecutive,
            "total_failures": total_failures,
            "backoff_seconds": backoff_seconds,
            "last_error": last_error,
            "last_failed_at": last_failed_at,
            "last_started_at": last_started_at,
        }


def worker_health_snapshot(runtime) -> dict[str, dict]:
    """Read-only copy of every supervised worker's crash/backoff state on ``runtime``."""
    bucket = getattr(runtime, "worker_health", None)
    if not isinstance(bucket, dict):
        return {}
    with _HEALTH_LOCK:
        return {name: dict(row) for name, row in bucket.items() if isinstance(row, dict)}


def degraded_workers(runtime) -> list[dict]:
    """Supervised workers currently in consecutive-failure backoff, worst first."""
    rows = [row for row in worker_health_snapshot(runtime).values() if int(row.get("consecutive_failures") or 0) > 0]
    rows.sort(key=lambda row: (-int(row.get("consecutive_failures") or 0), str(row.get("name") or "")))
    return rows


def supervised(runtime, name, target, *args):
    """Start the daemon thread ``name`` that calls ``target(*args)`` until ``runtime.shutdown``.

    On failure, backs off exponentially from ``BASE_DELAY`` (5 s) up to ``MAX_DELAY`` (300 s) without ever
    permanently tripping; a clean return or a run that stayed up for ``STABLE_SECONDS`` resets the backoff.
    Crash/backoff state is exposed on ``runtime.worker_health`` for logs, health IPC and web diagnostics.
    """
    def run():
        consecutive = 0
        total_failures = 0
        last_failed_at = None
        while not runtime.shutdown.is_set():
            started_mono = time.monotonic()
            started_wall = time.time()
            _record_worker_health(
                runtime, name,
                state="retrying" if consecutive else "ok",
                consecutive=consecutive,
                total_failures=total_failures,
                backoff_seconds=min(MAX_DELAY, BASE_DELAY * (2 ** (consecutive - 1))) if consecutive else 0,
                last_error=(worker_health_snapshot(runtime).get(name) or {}).get("last_error", "") if consecutive else "",
                last_failed_at=last_failed_at,
                last_started_at=started_wall,
            )
            delay = BASE_DELAY
            try:
                target(*args)
            except Exception as exc:  # noqa: BLE001
                elapsed = time.monotonic() - started_mono
                if elapsed >= STABLE_SECONDS:
                    consecutive = 0
                consecutive += 1
                total_failures += 1
                last_failed_at = time.time()
                delay = min(MAX_DELAY, BASE_DELAY * (2 ** (consecutive - 1)))
                storage_watch.note_failure(exc, f"worker {name}")
                err_name = storage_watch.reason(exc)
                _record_worker_health(
                    runtime, name,
                    state="retrying",
                    consecutive=consecutive,
                    total_failures=total_failures,
                    backoff_seconds=delay,
                    last_error=err_name,
                    last_failed_at=last_failed_at,
                    last_started_at=started_wall,
                )
                runtime.log(
                    f'worker {name} failed: {err_name}; consecutive={consecutive} backoff={delay}s; restarting'
                )
            else:
                consecutive = 0
                _record_worker_health(
                    runtime, name,
                    state="ok",
                    consecutive=0,
                    total_failures=total_failures,
                    backoff_seconds=0,
                    last_error="",
                    last_failed_at=last_failed_at,
                    last_started_at=started_wall,
                )
            if runtime.shutdown.wait(delay):
                break
    thread = threading.Thread(target=run, name=name, daemon=True)
    thread.start()
    return thread


def every(runtime, seconds, *steps, args=(), isolate=""):
    """Until ``runtime.shutdown``: call each of ``steps`` with ``args``, then wait ``seconds``. A step that raises
    ends the loop, unless ``isolate`` names it: then the failure is logged as "<isolate> step <module>.<name>
    failed: <type>" and the next step runs."""
    while not runtime.shutdown.is_set():
        for step in steps:
            try:
                step(*args)
            except Exception as exc:
                if not isolate:
                    raise
                where = f"{isolate} step {step.__module__}.{step.__name__}"
                storage_watch.note_failure(exc, where)
                runtime.log(f"{where} failed: {storage_watch.reason(exc)}")
        runtime.shutdown.wait(seconds)


class Stuck(Exception):
    """A step that did not end within its time. ``trace``: where its thread was when it was left behind, for the caller's
    log line (core/storage_watch.py thread_words: its Python stack and, on Linux, its wchan and kernel stack); '' when
    unknown."""

    def __init__(self, trace=""):
        super().__init__()
        self.trace = trace


class Worker:
    """A thread that runs the steps it is handed, one at a time. A step stuck in a system call is left to it: the caller hands the
    next steps to a new Worker, and this thread ends when the stuck step does."""

    def __init__(self, name) -> None:
        self.steps, self.ends = queue.Queue(), queue.Queue()
        self.thread = threading.Thread(target=self.run, name=name, daemon=True)
        self.thread.start()

    def run(self) -> None:
        while True:
            step = self.steps.get()
            if step is None:
                return
            try:
                self.ends.put((step(), None))
            except Exception as exc:  # noqa: BLE001 - raised in the caller's thread
                self.ends.put((None, exc))

    def call(self, step, seconds, moved=None):
        """``step``'s value (its exception is raised here). Stuck when it has not ended ``seconds`` after it began, or, with ``moved`` (the
        monotonic time of the step's last progress), ``seconds`` after its last progress: a long first push that keeps sending is not stuck.
        The Stuck says where this Worker's thread was then (``trace``)."""
        self.steps.put(step)
        last = time.monotonic()
        while True:
            try:
                value, exc = self.ends.get(timeout=max(0.0, last + seconds - time.monotonic()))
                break
            except queue.Empty:
                newer = moved() if moved is not None else 0.0
                if newer <= last:
                    trace = storage_watch.thread_words(self.thread)  # Before anything else: where it is stuck now.
                    self.steps.put(None)
                    raise Stuck(trace) from None
                last = newer
        if exc is not None:
            raise exc
        return value
