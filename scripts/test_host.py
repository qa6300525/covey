#!/usr/bin/env python3
"""Cross-platform host resources shared by test runners: CPU quota, Linux tmpfs pyc cache, and host-wide test slots.

Standard library only (used by scripts/test_map.py and companion extension runners).

- ``cores()``: CPUs available to this process (Linux cgroup v2/v1 quota clamped to affinity; macOS os.cpu_count()).
- ``JOBS``: concurrent test workers for one run (up to MOST_JOBS=12).
- ``pyc_cache(checkout)``: compiled-file cache under /dev/shm when it is a writable tmpfs (Linux NAS speedup).
  Returns None on macOS: local APFS NVMe already serves source from OS page cache, and cross-directory pyc stat
  overhead was measured slower (0.83x-0.88x) than persistent worker import reuse (3.14x-7.36x).
- ``slot()``: host-wide flock slot across checkouts/worktrees. Uses /dev/shm on Linux and /tmp on macOS (local
  APFS kernel flock; never a network filesystem). Automatically released on process exit or SIGKILL.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import importlib.util
import json
import marshal
import os
import random
import re
import shutil
import subprocess
import sys
import sysconfig
import time
from importlib.machinery import SourceFileLoader
from pathlib import Path

try:
    import fcntl
except ImportError:  # Non-POSIX.
    fcntl = None

SHM = Path("/dev/shm")
CGROUP = Path("/sys/fs/cgroup")
MOST_JOBS = 12
SLOTS_MOST = 32
SLOT_ENV = "BRIDGE_TEST_SLOT"
SLOT_POLL = 0.25
FRESH = 10
IDLE_DAYS, MAX_DAYS = 3, 7
ALLOWED: set[str] = set()
MARKER = "checkout"
LIBRARY = "library"


def cores() -> int:
    """CPUs this process may use: cgroup CPU quota (Linux v2/v1) clamped to affinity, or os.cpu_count()."""
    usable = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    quota = None
    with contextlib.suppress(OSError, ValueError):
        limit, period = (CGROUP / "cpu.max").read_text().split()[:2]
        quota = int(limit) / int(period) if limit != "max" else None
    if quota is None:
        with contextlib.suppress(OSError, ValueError):
            limit = int((CGROUP / "cpu" / "cpu.cfs_quota_us").read_text())
            quota = limit / int((CGROUP / "cpu" / "cpu.cfs_period_us").read_text()) if limit > 0 else None
    return max(1, min(usable, int(quota))) if quota else usable


# On macOS workstations (hybrid P/E cores + Endpoint Security execve scanning), spawning >half-cores heavy
# subprocess-launching workers simultaneously causes kernel/EDR thrashing and timeout flakes; cap at cores()//2
# (up to 8) on AC power, and automatically throttle down on Battery Power / Low Power Mode (zero new env vars)
# to avoid heavy battery drain and Defender/epsext CPU spikes.
BATTERY_JOBS = 3
LOW_BATTERY_JOBS = 2
LOW_BATTERY_PCT = 30
_BATT_PCT_RE = re.compile(r"(\d+)%")
_LOW_POWER_RE = re.compile(r"^\s*(?:lowpowermode|powermode)\s+1\b", re.I | re.M)


@dataclasses.dataclass(frozen=True)
class PowerState:
    """Host power state used for adaptive throttling (currently macOS via pmset; AC-default elsewhere)."""

    on_battery: bool = False
    battery_pct: int | None = None
    low_power_mode: bool = False

    def describe(self) -> str:
        parts = []
        if self.on_battery:
            pct = f" ({self.battery_pct}%)" if self.battery_pct is not None else ""
            parts.append(f"Battery Power{pct}")
        else:
            parts.append("AC Power")
        if self.low_power_mode:
            parts.append("Low Power Mode")
        return ", ".join(parts)


def parse_macos_power(batt_text: str, settings_text: str = "") -> PowerState:
    """Parse ``pmset -g batt`` and ``pmset -g`` output into a ``PowerState``."""
    on_battery = "battery power" in (batt_text or "").lower()
    pct_match = _BATT_PCT_RE.search(batt_text or "")
    battery_pct = int(pct_match.group(1)) if pct_match else None
    low_power = bool(_LOW_POWER_RE.search(settings_text or ""))
    return PowerState(on_battery=on_battery, battery_pct=battery_pct, low_power_mode=low_power)


def power_state() -> PowerState:
    """Probe macOS power state via ``pmset``; returns AC default on non-darwin or if pmset is unavailable."""
    if sys.platform != "darwin":
        return PowerState()
    batt_text, settings_text = "", ""
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        batt_text = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=2).stdout
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        settings_text = subprocess.run(["pmset", "-g"], capture_output=True, text=True, timeout=2).stdout
    return parse_macos_power(batt_text, settings_text)


def recommended_limits(cpu_count: int | None = None, power: PowerState | None = None,
                       platform: str | None = None) -> tuple[int, int]:
    """Return ``(jobs, slots)`` for the host, throttling automatically on macOS battery / Low Power Mode."""
    plat = sys.platform if platform is None else platform
    cpus = cores() if cpu_count is None else max(1, int(cpu_count))
    if plat != "darwin":
        jobs = min(MOST_JOBS, cpus)
        return jobs, max(jobs, min(SLOTS_MOST, cpus // 2))
    ac_jobs = min(8, max(2, cpus // 2))
    p = power_state() if power is None else power
    if p.low_power_mode or (p.on_battery and p.battery_pct is not None and p.battery_pct <= LOW_BATTERY_PCT):
        cap = min(LOW_BATTERY_JOBS, ac_jobs)
        return cap, cap
    if p.on_battery:
        cap = min(BATTERY_JOBS, ac_jobs)
        return cap, cap
    return ac_jobs, max(ac_jobs, min(SLOTS_MOST, cpus // 2))


def effective_jobs(requested: int, power: PowerState | None = None,
                   slots: int | None = None) -> tuple[int, str | None]:
    """Clamp requested worker count to battery-safe host slots on battery/Low Power Mode; return ``(jobs, note)``."""
    want = max(1, int(requested))
    p = current_power() if power is None else power
    cap = _slots_limit() if slots is None else max(1, int(slots))
    if (p.on_battery or p.low_power_mode) and want > cap:
        return cap, f"power-save ({p.describe()}): capping jobs {want} -> {cap} (host slots={cap})"
    return want, None


_POWER_CACHE: PowerState | None = None
_LIMITS_CACHE: tuple[int, int] | None = None


def current_power() -> PowerState:
    """Lazily probe host power state once per process (zero subprocesses on module import)."""
    global _POWER_CACHE
    if _POWER_CACHE is None:
        _POWER_CACHE = power_state()
    return _POWER_CACHE


def host_limits() -> tuple[int, int]:
    """Lazily compute (jobs, slots) once per process using current_power()."""
    global _LIMITS_CACHE
    if _LIMITS_CACHE is None:
        _LIMITS_CACHE = recommended_limits(cores(), current_power())
    return _LIMITS_CACHE


def _slots_limit() -> int:
    override = globals().get("SLOTS")
    return override if isinstance(override, int) else host_limits()[1]


def __getattr__(name: str):
    if name == "POWER":
        return current_power()
    if name == "JOBS":
        return host_limits()[0]
    if name == "SLOTS":
        return host_limits()[1]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def shm_usable() -> bool:
    try:
        mounted = any(line.split()[1:3] == [str(SHM), "tmpfs"] for line in Path("/proc/mounts").read_text().splitlines())
    except OSError:
        return False
    return mounted and os.access(SHM, os.W_OK)


def cache_root() -> Path:
    return SHM / f"covey-pyc-{os.getuid()}"


def pyc_cache(checkout) -> Path | None:
    """Checkout compiled-file cache under /dev/shm tmpfs (Linux); None on macOS or where /dev/shm is unavailable."""
    if not shm_usable():
        return None
    checkout = Path(checkout).resolve()
    root = cache_root()
    folder = root / hashlib.sha256(str(checkout).encode()).hexdigest()[:16]
    folder.mkdir(parents=True, exist_ok=True)
    marker = folder / MARKER
    if not marker.exists():
        (folder / "created").touch()
    marker.write_text(f"{checkout}\n")
    share_library(root, folder)
    sweep(root, folder)
    return folder


def share_library(root: Path, folder: Path) -> None:
    library = root / LIBRARY
    library.mkdir(exist_ok=True)
    if not (library / "created").exists():
        (library / "created").touch()
    linked: list[str] = []
    for path in library_roots():
        if any(path.startswith(os.path.join(done, "")) for done in linked):
            continue
        linked.append(path)
        target, link = library / path.lstrip(os.sep), folder / path.lstrip(os.sep)
        target.mkdir(parents=True, exist_ok=True)
        if link.is_symlink():
            continue
        if link.is_dir():
            shutil.rmtree(link, ignore_errors=True)
        link.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.suppress(FileExistsError):
            link.symlink_to(target)


def sweep(root: Path, keep: Path) -> None:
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
        except FileNotFoundError:
            continue
        if not stale:
            continue
        aside = folder if folder.name.startswith(".gone-") else root / f".gone-{folder.name}-{os.getpid()}"
        try:
            if aside != folder:
                folder.rename(aside)
        except OSError:
            continue
        shutil.rmtree(aside, ignore_errors=True)
    for folder in (keep, root / LIBRARY):
        with contextlib.suppress(FileNotFoundError):
            if (folder / "created").stat().st_mtime < now - MAX_DAYS * 86400:
                restart(folder)


def restart(folder: Path) -> None:
    for child in folder.iterdir():
        if child.name != MARKER:
            if child.is_dir() and not child.is_symlink():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    (folder / "created").touch()


def library_roots() -> list[str]:
    paths = sysconfig.get_paths()
    found = {paths[key] for key in ("stdlib", "platstdlib", "purelib", "platlib") if key in paths}
    with contextlib.suppress(AttributeError):
        import site
        found.add(site.getusersitepackages())
    return sorted(found)


def cache_writes(roots) -> None:
    if not sys.pycache_prefix:
        return
    ALLOWED.update(os.path.join(str(Path(root).resolve()), "") for root in [*roots, *library_roots()])
    sys.dont_write_bytecode = False
    if getattr(SourceFileLoader.set_data, "test_host", False):
        return
    prefix, original = os.path.join(sys.pycache_prefix, ""), SourceFileLoader.set_data

    def set_data(self, path, data, _mode=0o666):
        if path.startswith(prefix) and (not self.path.startswith(tuple(ALLOWED)) or len(data) < 16
                                        or data[4:8] != b"\0\0\0\0"
                                        or int.from_bytes(data[8:12], "little") > time.time() - FRESH):
            return
        original(self, path, data, _mode=_mode)

    set_data.test_host = True
    SourceFileLoader.set_data = set_data


def seed(prefix, roots) -> int:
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
                stat = os.stat(source)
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
            except (OSError, SyntaxError, ValueError) as error:
                print(f"# compiled-file cache: {source} not written ({error})", file=sys.stderr)
    finally:
        sys.pycache_prefix = saved
    return written


def prelude(scripts, roots) -> str:
    return (f"import sys; sys.path.insert(0, {str(scripts)!r}); import test_host; sys.path.pop(0); "
            f"test_host.cache_writes({[str(root) for root in roots]!r})\n")


def slots_dir() -> Path | None:
    """Local host directory for flock test slots: /dev/shm on Linux tmpfs, /tmp on macOS/POSIX."""
    if fcntl is None:
        return None
    if shm_usable():
        return SHM / f"covey-test-slots-{os.getuid()}"
    local_tmp = Path("/tmp")
    if local_tmp.is_dir() and os.access(local_tmp, os.W_OK):
        return local_tmp / f"covey-test-slots-{os.getuid()}"
    return None


@contextlib.contextmanager
def slot(waiting=None, cancelled=None):
    """Hold one of SLOTS host-wide test slots while the block runs."""
    folder = slots_dir()
    if os.environ.get(SLOT_ENV) or folder is None:
        yield None
        return
    try:
        folder.mkdir(mode=0o700, exist_ok=True)
    except OSError:
        yield None
        return
    told = False
    limit = _slots_limit()
    while True:
        for number in random.sample(range(limit), limit):
            try:
                fd = os.open(folder / f"{number:02d}", os.O_RDWR | os.O_CREAT, 0o600)
            except OSError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                os.close(fd)
                continue
            try:
                yield number
            finally:
                os.close(fd)
            return
        if cancelled and cancelled():
            raise KeyboardInterrupt("stopped while waiting for a test slot")
        if not told and waiting:
            waiting()
        told = True
        time.sleep(SLOT_POLL * random.uniform(0.5, 1.5))


if __name__ == "__main__":
    jobs, slots = host_limits()
    print(json.dumps({
        "platform": sys.platform,
        "cores": cores(),
        "jobs": jobs,
        "slots": slots,
        "power": dataclasses.asdict(current_power()),
    }, ensure_ascii=False))
