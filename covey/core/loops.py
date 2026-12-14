"""The Bridge's background threads: ``supervised`` keeps one running, ``every`` is the loop most of them run.
``runtime`` is anything with a ``shutdown`` event and a ``log(line)``, as app/runtime.py's Runtime. Standard library
only, and here rather than in app/runtime.py: core/maintenance.py runs one, and app/runtime.py imports modules
that start them."""
from __future__ import annotations

import threading
import time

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
                err_name = type(exc).__name__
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
                if getattr(target, "_run_once", False):
                    thread._run_once_done = True
                    break
            if runtime.shutdown.wait(delay):
                break
    thread = threading.Thread(target=run, name=name, daemon=True)
    thread._run_once_done = False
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
                runtime.log(f"{isolate} step {step.__module__}.{step.__name__} failed: {type(exc).__name__}")
        runtime.shutdown.wait(seconds)
