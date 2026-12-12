"""What the hot paths build from the plugin files, kept in memory and built again only when those files change.

The ACP agents (core/acp_agents.py ``plugin_agents``, ``agent_dirs``), the 代答 sender (core/app_manifest.py
``find_proxy_plugin``) and a turn's plugin entries (core/plugin_inject.py ``enabled_entries``) are asked for on every look of
the web page, for every row of a model menu, for every topic and 产物 the page builds. Each ask read registry.json, every
enabled plugin's covey-plugin.json and config/<id>.json, and resolved its folders; on the network disk one such open took
7.8-43 s while a stat of the same file came back at once (2026-12-09: once two plugins were installed, the page's quick look,
touch and pass were left behind on these reads again and again, and a message sent on the page showed there 53 s later).

``kept(key, build)`` builds a value once and keeps it with the stamps (inode, mtime_ns, size) its files had before they were
read: ``read_bytes`` and ``present`` note them, and a ``kept`` used inside another's build passes its own on. Every use stats
those files (a stat, never an open) and the value is built again

- when one of the stamps moved: another process wrote the file (the command line, a task runner, a hand edit), or this one;
- after a read that failed for anything but a missing file (UNREAD never matches a stamp, and wins over a stamp noted before);
- at its next use after this process wrote a plugin file (``changed``: core/plugin_store.py's writes call it), even within
  the same stamp (a file rewritten in the same tick at the same size).

The stats of a use run on a few stat threads of their own, and the use waits at most STAT_WAIT_SECONDS for them. When the
network disk stalls, a stat can hang as long as an open (2-10 s: the Bridge's log has stats of 2.0-3.7 s, and 2026-12-12 a
page's plugin read held 10.3 s while the plugin answered in 13 ms); the caller then goes on with the value kept (logged once
a stall) instead of waiting with it. The stat still comes back, and when its file moved the next use builds the value
again. A file is stat'ed by one thread at a time: those who ask while it is stuck do not wait again. A value built from a
failed read is never handed out so, and a build stats and reads on its own thread as before. ``stamps_now`` lends the same
stat threads to other small files asked for on every operation (app/access.py ``saved``: the owner's identity files).

A use does not stat a file again that was stat'ed less than STAT_REUSE_SECONDS ago (by a use or a build), unless this process
wrote a plugin file since that stat started (``changed``). One model menu (app/launch_models.py ``available_models``) asks
for the same twenty-odd files hundreds of times: each ask sent them to the stat threads and waited for them, and with the
Bridge's other threads holding the GIL each round trip waited its turn again (2026-12-12, a menu the size of one machine's,
13 plugins and 73 entries: 815 uses and 15,113 stats, 0.6 s alone and 1.3-1.8 s beside one half-busy thread). Another
process's write is seen at most that much later; the network disk's attribute cache (acregmin=30) already holds another
machine's for up to 30 s.

Only the files read are watched: a plugin's entry program, its venv and where a symlink of its folder points are checked when
the value is built (core/plugin_manifest.py resolve_plugin_command). The Bridge runs the commands kept so (an ACP agent's
``models_command``, listing its models); a turn's own agent process is started by its task runner, a process of its own that
builds its agents again. Installs make the venv before they write registry.json; one removed or changed by hand is seen at the
next write of a plugin file or restart. What is kept is shared between threads: callers hand out copies of what is mutable. Keys carry
the plugin folders they read, so two data homes (a test's temporary folder) never share a value. Standard library only: the
task runner and the deploy checks import core/acp_agents.py.
"""
from __future__ import annotations

import contextlib
import logging
import os
import queue
import threading
import time
from concurrent.futures import Future, TimeoutError as FutureTimeout
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Hashable

from covey.core import file_cache, storage_watch

LOG = logging.getLogger(__name__)

MAX_KEPT = 256  # Values kept at most (one per kind and data home): past it the oldest goes.
UNREAD = ("unread",)  # Noted for a file whose read failed: never a stamp, so the value is built again at its next use.
STAT_WAIT_SECONDS = 1.0  # How long a use waits for its files' stats: past it the disk is stuck and the value kept is used.
# Not shorter: with 0.25 s, sixteen stats in half an hour went past it (2026-12-12), none past 2 s (no slow-stat log),
# most in the minutes after the Bridge started while its threads were busy; each handed out a kept value for nothing.
STAT_THREADS = 4  # Stat threads at most: one stuck file holds one of them, the others go on with the rest.
STAT_IDLE_SECONDS = 0.5  # A stat thread with nothing to stat for this long ends (the next use starts one again).
STAT_REUSE_SECONDS = 1.0  # A use takes a file's stamp from a stat started this recently instead of stat'ing it again.


@dataclass(frozen=True)
class _Kept:
    value: Any
    stamps: tuple  # ((path, stamp), ...): each file the build looked at, with its stamp before the read (None: not there).
    generation: int


@dataclass
class Tally:
    """What the uses on one thread cost inside ``tallied``: for the slow-build line of whoever asked."""
    uses: int = 0  # ``kept`` calls.
    stats: int = 0  # Files sent to the stat threads.
    reused: int = 0  # Stamps taken from a stat of the last STAT_REUSE_SECONDS instead.


_lock = threading.Lock()
_kept: dict = {}
_generation = 0
_written_at = float("-inf")  # Monotonic of this process's last write of a plugin file (``changed``).
_building = threading.local()  # ``files``: {path: stamp} of the build under way on this thread; None outside one.
_tally = threading.local()  # ``now``: the Tally of the ``tallied`` under way on this thread; None outside one.

_stat_lock = threading.Lock()
_stating: dict = {}  # {path: (Future, monotonic it was asked at)}: the stat of each file under way, one at a time.
_seen: dict = {}  # {path: (stamp, monotonic the stat started at)}: what the last stat of each file that came back saw.
_stuck_told: set = set()  # Files whose stuck stat was logged: once a stall.
_stat_queue: queue.SimpleQueue = queue.SimpleQueue()
_stat_pid = None  # The process the stat threads run in (a forked child starts its own).
_stat_threads = 0  # Stat threads running, of them idle (waiting for a stat), and stats queued that none has taken yet.
_stat_idle = 0
_stat_waiting = 0


def stamp_of(path) -> tuple | None:
    """(inode, mtime_ns, size) of ``path``, following a link; None when there is none."""
    started = time.monotonic()
    try:
        with storage_watch.watched("查文件 " + storage_watch.named(path)):
            stat = os.stat(path)
    except OSError:
        stamp = None
    else:
        stamp = stat.st_ino, stat.st_mtime_ns, stat.st_size
    _seen[str(path)] = stamp, started
    return stamp


def _stat_loop(jobs: queue.SimpleQueue) -> None:
    global _stat_threads, _stat_idle, _stat_waiting
    while True:
        try:
            path, future = jobs.get(timeout=STAT_IDLE_SECONDS)
        except queue.Empty:
            with _stat_lock:
                if jobs is not _stat_queue or not _stat_waiting:
                    if jobs is _stat_queue:
                        _stat_threads -= 1
                        _stat_idle -= 1
                    return
            continue
        with _stat_lock:
            if jobs is _stat_queue:
                _stat_idle -= 1
                _stat_waiting -= 1
        try:
            stamp = stamp_of(path)
        except BaseException as exc:  # noqa: BLE001 - handed to whoever waits for it
            stamp, error = None, exc
        else:
            error = None
        with _stat_lock:
            going = _stating.get(path)
            if going is not None and going[0] is future:
                del _stating[path]
            if path in _stuck_told:
                _stuck_told.discard(path)
                LOG.info("file %s answered its stat again", storage_watch.named(path))
            if jobs is _stat_queue:
                _stat_idle += 1
        if error is not None:
            future.set_exception(error)
        else:
            future.set_result(stamp)


def _stat_soon(path: str) -> tuple:
    """(Future of ``path``'s stamp, monotonic it was asked at): the stat under way when there is one, else a new one, taken by
    an idle stat thread or one started for it (at most STAT_THREADS)."""
    global _stat_pid, _stat_queue, _stat_threads, _stat_idle, _stat_waiting
    with _stat_lock:
        if _stat_pid != os.getpid():  # The first use, or a forked child: the threads counted are its parent's.
            _stat_pid, _stat_queue = os.getpid(), queue.SimpleQueue()
            _stat_threads = _stat_idle = _stat_waiting = 0
            _stating.clear()
        going = _stating.get(path)
        if going is not None:
            return going
        going = _stating[path] = (Future(), time.monotonic())
        _stat_queue.put((path, going[0]))
        _stat_waiting += 1
        if _stat_waiting > _stat_idle and _stat_threads < STAT_THREADS:
            _stat_threads += 1
            _stat_idle += 1
            threading.Thread(target=_stat_loop, args=(_stat_queue,), name="plugin-stat", daemon=True).start()
    return going


def stamps_now(paths, reuse=0.0) -> list | None:
    """The stamps of ``paths`` now, stat'ed on the stat threads; None when one has not come back within STAT_WAIT_SECONDS of
    when it was asked for (asked for by an earlier use and still stuck: not waited for again). A file whose last stat started
    less than ``reuse`` seconds ago, after this process last wrote a plugin file, is not stat'ed again: that stat's stamp."""
    paths = [str(path) for path in paths]
    now = time.monotonic()
    recent = {}
    for path in paths if reuse > 0 else ():
        seen = _seen.get(path)
        if seen is not None and _written_at < seen[1] and now - seen[1] < reuse:
            recent[path] = seen[0]
    asked = [(path, *_stat_soon(path)) for path in paths if path not in recent]
    tally = getattr(_tally, "now", None)
    if tally is not None:
        tally.stats += len(asked)
        tally.reused += len(recent)
    for path, future, at in asked:
        try:
            recent[path] = future.result(timeout=max(0.0, at + STAT_WAIT_SECONDS - time.monotonic()))
        except FutureTimeout:
            with _stat_lock:
                first = path not in _stuck_told
                _stuck_told.add(path)
            if first:
                LOG.warning("file %s: its stat is stuck (network disk?), going on with what was kept",
                            storage_watch.named(path))
            return None
    return [recent[path] for path in paths]


def _note(path, stamp) -> None:
    files = getattr(_building, "files", None)
    if files is None:
        return
    key = str(path)
    if stamp == UNREAD or key not in files:  # A failed read wins over a stamp noted before it (``present`` first).
        files[key] = stamp


def present(path) -> bool:
    """Whether ``path`` is there, noted for the value being built (one that appears or goes builds it again). Outside a build
    a stat stuck past STAT_WAIT_SECONDS answers with what the file's last stat saw (once it has been seen)."""
    if getattr(_building, "files", None) is None and str(path) in _seen:
        now = stamps_now([path])
        stamp = now[0] if now is not None else _seen[str(path)][0]
    else:
        stamp = stamp_of(path)
    _note(path, stamp)
    return stamp is not None


def read_bytes(path) -> bytes:
    """``Path(path).read_bytes()`` (its OSError as it raises it), the file's stamp before the read noted for the value being
    built; a read that failed notes UNREAD, so a passing error of the disk is not kept."""
    stamp = stamp_of(path)
    try:
        with storage_watch.watched("读文件 " + storage_watch.named(path)):
            data = file_cache.retry_transient(Path(path).read_bytes)
    except FileNotFoundError:
        _note(path, None if stamp is None else UNREAD)
        raise
    except OSError:
        _note(path, UNREAD)
        raise
    _note(path, stamp)
    return data


def _pass_on(stamps) -> None:
    """A kept value used inside another's build: its files are that build's too."""
    for path, stamp in stamps:
        _note(path, stamp)


def kept(key: Hashable, build: Callable[[], Any]) -> Any:
    """``build()``'s value for ``key``, built again only as the module says. What ``build`` raises reaches the caller and
    nothing is kept. The value is shared: the caller copies what it hands out that can be changed."""
    tally = getattr(_tally, "now", None)
    if tally is not None:
        tally.uses += 1
    with _lock:
        generation = _generation
        entry = _kept.get(key)
    if entry is not None and entry.generation == generation and all(stamp != UNREAD for _, stamp in entry.stamps):
        now = stamps_now([path for path, _ in entry.stamps], STAT_REUSE_SECONDS)
        if now is None or all(seen == stamp for seen, (_, stamp) in zip(now, entry.stamps)):
            _pass_on(entry.stamps)
            return entry.value
    outer = getattr(_building, "files", None)
    _building.files = {}
    try:
        value = build()
        stamps = tuple(_building.files.items())
    finally:
        _building.files = outer
    with _lock:
        # Built from what was there before a write of this process (``changed`` since): kept under its generation, so the next
        # use builds it again; never over a value built after that write.
        current = _kept.get(key)
        if current is None or current.generation <= generation:
            _kept.pop(key, None)
            _kept[key] = _Kept(value, stamps, generation)
            while len(_kept) > MAX_KEPT:
                _kept.pop(next(iter(_kept)))
    _pass_on(stamps)
    return value


@contextlib.contextmanager
def writing():
    """Around a write of a plugin file: ``changed`` after it, whether it went through or not."""
    try:
        yield
    finally:
        changed()


def changed() -> None:
    """This process wrote a plugin file (registry.json, a plugin's config, an installed version): every value is built again
    at its next use, and no stat from before the write is taken again (STAT_REUSE_SECONDS)."""
    global _generation, _written_at
    with _lock:
        _generation += 1
        _written_at = time.monotonic()
        _kept.clear()


@contextlib.contextmanager
def tallied():
    """Count this thread's uses and their stats while inside, in the Tally it gives; an outer one counts them too."""
    outer = getattr(_tally, "now", None)
    tally = _tally.now = Tally()
    try:
        yield tally
    finally:
        _tally.now = outer
        if outer is not None:
            outer.uses, outer.stats, outer.reused = (outer.uses + tally.uses, outer.stats + tally.stats,
                                                     outer.reused + tally.reused)
