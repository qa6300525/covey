#!/usr/bin/env python3
"""What the test runners share on one machine: its CPU quota, a compiled-file cache and test slots on /dev/shm.

Used by scripts/test_map.py (``run``, ``build``) and by the company extension's dev/ext_tests.py (from the core
checkout it tests with); standard library only.

- ``cores()``: the CPUs this container may use, from its cgroup's CPU quota; ``os.cpu_count()`` is the host's (240
  where the quota is 56). ``JOBS``: test processes one run starts at once.
- ``pyc_cache(checkout)``: a directory on /dev/shm for the compiled files of one checkout's test processes
  (``python3 -X pycache_prefix=DIR``), None where /dev/shm is no writable tmpfs. Importing a test module
  compiled from source takes 2.7-3.5 s on the NAS, from compiled files ~0.7 s; the service and its releases still run
  with -B, so this cache is for tests only. Python's own library is compiled once for all checkouts (LIBRARY,
  linked from each). On the way it removes the directories of checkouts that are gone, of checkouts unused for
  IDLE_DAYS and any older than MAX_DAYS (what a long-lived checkout piled up).
- ``cache_writes(roots)``: in a test process started with that prefix (and -B), write compiled files there for
  sources under ``roots`` (the checkouts and Python's own library), not for one changed in the last FRESH seconds.
- ``slot()``: one of SLOTS slots every test process of the machine takes while it runs (topics' own runs, the
  batch merge's full run and the release rounds alike); a run waits, it does not fail, when all are taken. A
  slot is an flock on a file under /dev/shm (never the NAS: its locks are not this machine's), so a process that
  dies gives its slot back. Children of a test process (BRIDGE_TEST_SLOT set) run inside its slot.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import marshal
import os
import random
import shutil
import sys
import sysconfig
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

SHM = Path("/dev/shm")
CGROUP = Path("/sys/fs/cgroup")
# Test processes one run starts at once: 8 left a 56-core quota mostly idle (10 cores on average, 2026-12-11); past
# 12 the slowest modules bound a full run.
MOST_JOBS = 12
SLOTS_MOST = 32  # Slots on the machine: half its cores, at least one run's JOBS, at most this.
SLOT_ENV = "BRIDGE_TEST_SLOT"  # Set in a test process holding a slot: a run it starts uses that slot.
SLOT_POLL = 0.5  # Seconds between tries when every slot is taken.
FRESH = 10  # Seconds: a compiled file keeps its source's mtime in whole seconds and its size, so it would pass a
# rewrite of the same size within that second (tests write modules and import them at once).
IDLE_DAYS, MAX_DAYS = 3, 7  # A cache unused this long goes; a cache older than MAX_DAYS starts over.
ALLOWED: set[str] = set()  # cache_writes(): the directories (each ending in a separator) whose sources it caches.
MARKER = "checkout"  # In each cache directory: the checkout's path; its mtime is when a run last used it.
LIBRARY = "library"  # The compiled files of Python's own library, one copy for every checkout (each links to it).


def cores() -> int:
    """CPUs this process may use: its cgroup's CPU quota (v2 cpu.max, v1 cfs quota) when there is one, at most the
    CPUs it may run on."""
    usable = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    quota = None
    with contextlib.suppress(OSError, ValueError):  # No cgroup v2 file here (macOS, cgroup v1): try the next.
        limit, period = (CGROUP / "cpu.max").read_text().split()[:2]
        quota = int(limit) / int(period) if limit != "max" else None
    if quota is None:
        with contextlib.suppress(OSError, ValueError):
            limit = int((CGROUP / "cpu" / "cpu.cfs_quota_us").read_text())
            quota = limit / int((CGROUP / "cpu" / "cpu.cfs_period_us").read_text()) if limit > 0 else None
    return max(1, min(usable, int(quota))) if quota else usable


JOBS = min(MOST_JOBS, cores())
SLOTS = max(JOBS, min(SLOTS_MOST, cores() // 2))


def shm_usable() -> bool:
    try:
        mounted = any(line.split()[1:3] == [str(SHM), "tmpfs"] for line in Path("/proc/mounts").read_text().splitlines())
    except OSError:  # No /proc (macOS): no /dev/shm tmpfs either.
        return False
    return mounted and os.access(SHM, os.W_OK)


def cache_root() -> Path:
    return SHM / f"covey-pyc-{os.getuid()}"


def pyc_cache(checkout) -> Path | None:
    """This checkout's compiled-file cache directory (made, marked as used now), after removing the stale ones;
    None where /dev/shm is no writable tmpfs."""
    if not shm_usable():
        return None
    checkout = Path(checkout).resolve()
    root = cache_root()
    folder = root / hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / MARKER
    if not marker.exists():
        (folder / "created").touch()
    marker.write_text(f"{checkout}\n")  # Its mtime: used now.
    share_library(root, folder)
    sweep(root, folder)
    return folder


def share_library(root, folder) -> None:
    """Point the library roots under ``folder`` at one shared copy (root/LIBRARY): the standard library's and the
    installed packages' compiled files are the same for every checkout (~60 MB a checkout otherwise)."""
    library = root / LIBRARY
    library.mkdir(exist_ok=True)
    if not (library / "created").exists():
        (library / "created").touch()
    linked: list[str] = []
    for path in library_roots():
        if any(path.startswith(os.path.join(done, "")) for done in linked):
            continue  # Inside a root linked already (site-packages under the standard library).
        linked.append(path)
        target, link = library / path.lstrip(os.sep), folder / path.lstrip(os.sep)
        target.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            continue
        if link.is_dir():  # Made before the library was shared: its files go, the link takes its place.
            shutil.rmtree(link, ignore_errors=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):  # Another run linked it just now.
            link.symlink_to(target)


def sweep(root, keep) -> None:
    """Remove the cache directories under ``root`` (not ``keep``) whose checkout is gone, unused for IDLE_DAYS or
    older than MAX_DAYS; one moved aside by a sweep that did not finish goes too."""
    now = time.time()
    for folder in root.iterdir():
        if folder in (keep, root / LIBRARY) or not folder.is_dir():
            continue
        try:
            if folder.name.startswith(".gone-"):
                stale = folder.stat().st_mtime < now - 3600
            else:
                marker, created = folder / MARKER, folder / "created"
                path = marker.read_text().strip()
                gone = bool(path) and not Path(path).exists()
                stale = (gone or marker.stat().st_mtime < now - IDLE_DAYS * 86400
                         or created.stat().st_mtime < now - MAX_DAYS * 86400)
        except FileNotFoundError:  # Being made or removed by another run right now.
            continue
        if not stale:
            continue
        aside = folder if folder.name.startswith(".gone-") else root / f".gone-{folder.name}-{os.getpid()}"
        try:
            if aside != folder:
                folder.rename(aside)  # Only one of two sweeps at once gets it.
        except OSError:
            continue
        shutil.rmtree(aside, ignore_errors=True)
    for folder in (keep, root / LIBRARY):  # In use: emptied in place when older than MAX_DAYS.
        with contextlib.suppress(FileNotFoundError):  # Made by another run that has not marked it yet.
            if (folder / "created").stat().st_mtime < now - MAX_DAYS * 86400:
                restart(folder)


def restart(folder) -> None:
    """Empty a cache older than MAX_DAYS in place (a run may be reading it: files go, the directory stays; links
    to the shared library go, not what they point at)."""
    for child in folder.iterdir():
        if child.name != MARKER:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    (folder / "created").touch()


def library_roots() -> list[str]:
    """Where Python's own modules and installed packages are."""
    paths = sysconfig.get_paths()
    found = {paths[key] for key in ("stdlib", "platstdlib", "purelib", "platlib") if key in paths}
    with contextlib.suppress(AttributeError):  # A virtual environment without user site-packages.
        import site
        found.add(site.getusersitepackages())
    return sorted(found)


def cache_writes(roots) -> None:
    """In a process started with -X pycache_prefix=DIR and -B: write the compiled files of the modules it imports
    from now on to DIR, for sources under ``roots`` or Python's own library that did not change in the last FRESH
    seconds (a source under a test's temp directory never: nothing would read it again). Grandchildren keep -B
    unless they say otherwise: only the test processes themselves write. Called again, it adds ``roots``."""
    if not sys.pycache_prefix:
        return
    ALLOWED.update(os.path.join(str(Path(root).resolve()), "") for root in [*roots, *library_roots()])
    sys.dont_write_bytecode = False
    if getattr(SourceFileLoader.set_data, "test_host", False):
        return
    prefix, original = os.path.join(sys.pycache_prefix, ""), SourceFileLoader.set_data

    def set_data(self, path, data, _mode=0o666):
        """SourceFileLoader writes nothing but compiled files: header (magic, flags, source mtime, size), code."""
        if path.startswith(prefix) and (not self.path.startswith(tuple(ALLOWED)) or len(data) < 16
                                        or data[4:8] != b"\0\0\0\0"
                                        or int.from_bytes(data[8:12], "little") > time.time() - FRESH):
            return
        original(self, path, data, _mode=_mode)

    set_data.test_host = True
    SourceFileLoader.set_data = set_data


def seed(prefix, roots) -> int:
    """Write to ``prefix`` the compiled files of the modules this process has loaded from under ``roots`` or Python's
    own library (FRESH as in cache_writes): a test process loads them before it can call cache_writes. -> how many
    it wrote."""
    allowed = tuple(os.path.join(str(Path(root).resolve()), "") for root in [*roots, *library_roots()])
    header = importlib.util.MAGIC_NUMBER + b"\0\0\0\0"
    saved, sys.pycache_prefix = sys.pycache_prefix, str(prefix)
    written = 0
    try:
        for module in list(sys.modules.values()):
            spec = getattr(module, "__spec__", None)
            source = spec.origin if spec and isinstance(spec.loader, SourceFileLoader) else None
            if not source or not source.startswith(allowed):
                continue
            target = importlib.util.cache_from_source(source)
            try:
                data = Path(source).read_bytes()
                stat = os.stat(source)  # After the read: a rewrite in between shows as fresh and is skipped.
                stamp = (int(stat.st_mtime) & 0xFFFFFFFF).to_bytes(4, "little") + (len(data) & 0xFFFFFFFF).to_bytes(4, "little")
                with contextlib.suppress(FileNotFoundError):
                    with open(target, "rb") as compiled:
                        if compiled.read(16) == header + stamp:
                            continue
                if stat.st_mtime > time.time() - FRESH or stat.st_size != len(data):
                    continue
                code = compile(data, source, "exec", dont_inherit=True)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                partial = f"{target}.{os.getpid()}"
                Path(partial).write_bytes(header + stamp + marshal.dumps(code))
                os.replace(partial, target)
                written += 1
            except (OSError, SyntaxError, ValueError) as error:  # That module stays uncached: say which.
                print(f"# compiled-file cache: {source} not written ({error})", file=sys.stderr)
    finally:
        sys.pycache_prefix = saved
    return written


def prelude(scripts, roots) -> str:
    """Python source a ``-c`` test process (started with -B -X pycache_prefix) runs first: cache_writes(roots),
    this module loaded from ``scripts`` (and that path taken off sys.path again)."""
    return (f"import sys; sys.path.insert(0, {str(scripts)!r}); import test_host; sys.path.pop(0); "
            f"test_host.cache_writes({[str(root) for root in roots]!r})\n")


def slots_dir() -> Path:
    return SHM / f"covey-test-slots-{os.getuid()}"


@contextlib.contextmanager
def slot(waiting=None, cancelled=None):
    """Hold one of SLOTS machine-wide test slots while the block runs (it yields the slot's number; None: no slot is
    needed, inside a test process that holds one, or no /dev/shm here). ``waiting()`` is called once when every slot
    is taken and this has to wait; ``cancelled()`` true while waiting raises KeyboardInterrupt (the run is stopping)."""
    if os.environ.get(SLOT_ENV) or not shm_usable():
        yield None
        return
    import fcntl  # POSIX only; shm_usable() is False elsewhere.

    folder = slots_dir()
    folder.mkdir(exist_ok=True)
    told = False
    while True:
        for number in random.sample(range(SLOTS), SLOTS):
            fd = os.open(folder / f"{number:02d}", os.O_RDWR | os.O_CREAT, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                continue
            try:
                yield number
            finally:
                os.close(fd)  # Gives the slot back (so does the process ending).
            return
        if cancelled and cancelled():
            raise KeyboardInterrupt("stopped while waiting for a test slot")
        if not told and waiting:
            waiting()
        told = True
        time.sleep(SLOT_POLL * random.uniform(0.5, 1.5))
