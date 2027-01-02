"""Read-only, bounded local health snapshots; silence is not a connection failure."""
from __future__ import annotations

import os
import threading
import time

from covey.feishu import ws_intake
from covey.feishu.events import consumers_snapshot
from covey.core import keychain, project_memory
from covey.core.loops import degraded_workers
from covey.core.process import process_identity

WATERLINE_REFRESH_SECONDS = 60.0
_MOCK_SHUTDOWN_POLL_SECONDS = 0.05
_WATERLINE_LOCK = threading.Lock()
_WATERLINE_CACHE: dict[str, _WaterlineEntry] = {}


class _WaterlineEntry:
    __slots__ = ('key', 'state_dir', 'value', 'refreshed_at', 'last_error', 'active', 'thread', 'stop')

    def __init__(self, key: str, state_dir):
        self.key = key
        self.state_dir = state_dir
        self.value = None
        self.refreshed_at = None
        self.last_error = None
        self.active = False
        self.thread = None
        self.stop = threading.Event()


def _normalize_state_dir(state_dir) -> str | None:
    if not state_dir:
        return None
    try:
        raw = os.fspath(state_dir)
    except TypeError:
        return None
    if not raw:
        return None
    if isinstance(raw, bytes):
        raw = os.fsdecode(raw)
    return os.path.normpath(raw)


def _shutdown_is_set(shutdown) -> bool:
    is_set = getattr(shutdown, 'is_set', None)
    if callable(is_set):
        try:
            return bool(is_set())
        except Exception:
            return False
    return bool(shutdown)


def _wait_waterline_interval(entry: _WaterlineEntry, shutdown, interval: float) -> None:
    if interval <= 0:
        return
    wait = getattr(shutdown, 'wait', None)
    if callable(wait):
        started = time.monotonic()
        try:
            wait(interval)
        except TypeError:
            pass
        else:
            if entry.stop.is_set() or _shutdown_is_set(shutdown):
                return
            remaining = interval - (time.monotonic() - started)
            if remaining <= 0:
                return
            interval = remaining
    if shutdown is None or not callable(getattr(shutdown, 'is_set', None)):
        entry.stop.wait(interval)
        return
    deadline = time.monotonic() + interval
    while not entry.stop.is_set() and not _shutdown_is_set(shutdown):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        entry.stop.wait(min(remaining, _MOCK_SHUTDOWN_POLL_SECONDS))


def _waterline_loop(entry: _WaterlineEntry, shutdown) -> None:
    try:
        while not entry.stop.is_set() and not _shutdown_is_set(shutdown):
            try:
                diag = project_memory.diagnose_waterline(entry.state_dir)
                next_value = diag if isinstance(diag, dict) and diag.get('flagged_count') else None
                with _WATERLINE_LOCK:
                    if not entry.stop.is_set():
                        entry.value = next_value
                        entry.refreshed_at = time.monotonic()
                        entry.last_error = None
            except Exception as exc:
                with _WATERLINE_LOCK:
                    if not entry.stop.is_set():
                        entry.last_error = type(exc).__name__
            if entry.stop.is_set() or _shutdown_is_set(shutdown):
                break
            _wait_waterline_interval(entry, shutdown, max(0.0, float(WATERLINE_REFRESH_SECONDS)))
    finally:
        with _WATERLINE_LOCK:
            entry.active = False
            entry.thread = None
            if entry.stop.is_set() and _WATERLINE_CACHE.get(entry.key) is entry:
                _WATERLINE_CACHE.pop(entry.key, None)


def _waterline_snapshot(resolved_state, runtime):
    key = _normalize_state_dir(resolved_state)
    if not key:
        return None
    shutdown = getattr(runtime, 'shutdown', None)
    to_start = None
    with _WATERLINE_LOCK:
        entry = _WATERLINE_CACHE.get(key)
        if entry is None or entry.stop.is_set():
            entry = _WaterlineEntry(key, resolved_state)
            _WATERLINE_CACHE[key] = entry
        value = entry.value
        if not entry.active and not _shutdown_is_set(shutdown):
            entry.active = True
            thread = threading.Thread(
                target=_waterline_loop,
                args=(entry, shutdown),
                name='bridge-waterline',
                daemon=True,
            )
            entry.thread = thread
            to_start = thread
    if to_start is not None:
        try:
            to_start.start()
        except BaseException:
            with _WATERLINE_LOCK:
                entry.active = False
                if entry.thread is to_start:
                    entry.thread = None
            raise
    return dict(value) if isinstance(value, dict) else None


def stop_waterline_refreshers(state_dir=None, *, timeout: float = 0.0) -> None:
    """Stop cached waterline refresher thread(s) for ``state_dir`` (or all when None); used by tests."""
    key = _normalize_state_dir(state_dir) if state_dir is not None else None
    threads = []
    with _WATERLINE_LOCK:
        keys = [key] if key is not None else list(_WATERLINE_CACHE)
        for item_key in keys:
            entry = _WATERLINE_CACHE.pop(item_key, None)
            if entry is None:
                continue
            entry.stop.set()
            if entry.thread is not None:
                threads.append(entry.thread)
    if timeout > 0:
        deadline = time.monotonic() + timeout
        for thread in threads:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            thread.join(remaining)


def bridge_snapshot(runtime, workers, state_dir=None):

    consumers = consumers_snapshot()
    threads = {
        name: bool(thread.is_alive() or getattr(thread, '_run_once_done', False))
        for name, thread in tuple(workers.items())
    }
    required = ('im.message.receive_v1', 'card.action.trigger')
    healthy = (all(consumers.get(key, {}).get('ready') and consumers[key]['handling_seconds'] < 60
                   for key in required) and all(threads.values()))
    connection = runtime.connection_health
    if connection.get('status') in {'stalled', 'disconnected', 'unresponsive'}:
        healthy = False
    availability = runtime.availability_health
    degraded = degraded_workers(runtime)
    resolved_state = state_dir or getattr(runtime, 'state_dir', None)
    memory_health = _waterline_snapshot(resolved_state, runtime) if resolved_state else None
    transport = {'event_transport': 'sdk'} if ws_intake.enabled() else {}  # Only then: the default snapshot is unchanged.
    kc = keychain.session_info(include_runtime=True)
    return {**transport, 'schema_version': 1, 'process': process_identity(os.getpid()),
            'status': 'ready' if healthy and not _shutdown_is_set(getattr(runtime, 'shutdown', None)) else 'degraded',
            'consumers': consumers, 'workers': threads,
            **({'worker_health': degraded} if degraded else {}),
            **({'project_memory': memory_health} if memory_health else {}),
            **({'keychain': kc} if kc is not None else {}),
            'queued_jobs': runtime.jobs.queue.qsize(),
            'remote_connection': connection or {'status': 'starting'},
            'model_access': availability or 'not_probed'}
