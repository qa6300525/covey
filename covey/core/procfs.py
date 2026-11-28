"""A process's /proc/<pid>/stat and this boot's id, read one way for every reader in the package. Standard library
only. The boot watchdog (service/boot.py), the memory watchdog (service/memguard.py) and an extension's runtime supervisor
(an extension's supervisor) keep their own readers: each of them runs without the rest of the package."""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import time

_HAS_PROC = os.path.isdir("/proc")
_BOOT_ID: str | None = None
_PAGE_SIZE = os.sysconf("SC_PAGE_SIZE") if hasattr(os, "sysconf") else 4096
_C_ENV = {**os.environ, "LC_ALL": "C"}


@dataclass(frozen=True)
class Stat:
    """What the Bridge reads of /proc/<pid>/stat: the command name (comm, between the first "(" and the last
    ")") and fields 3 to 6, 22 and 24 of proc(5)."""
    name: str
    state: str
    ppid: int
    pgrp: int
    session: int
    start_ticks: int
    rss_pages: int


def _darwin_ps_row(pid):
    try:
        pid_int = int(pid)
        if pid_int <= 0:
            return None
        out = subprocess.check_output(
            ["ps", "-ww", "-o", "uid=,state=,ppid=,pgid=,rss=,lstart=,comm=", "-p", str(pid_int)],
            env=_C_ENV, text=True, stderr=subprocess.DEVNULL, timeout=5,
        ).strip()
        if not out:
            return None
        parts = out.split(None, 10)
        if len(parts) < 11:
            return None
        uid = int(parts[0])
        state = parts[1][:1]
        ppid = int(parts[2])
        pgrp = int(parts[3])
        rss_kb = int(parts[4])
        lstart = " ".join(parts[5:10])
        comm = os.path.basename(parts[10].strip())
        start_sec = int(time.mktime(time.strptime(lstart, "%a %b %d %H:%M:%S %Y")))
        try:
            sess = os.getsid(pid_int)
        except OSError:
            sess = pgrp
        return uid, Stat(comm, state, ppid, pgrp, sess, start_sec, (rss_kb * 1024) // _PAGE_SIZE)
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def stat_with_uid(pid) -> tuple[int, Stat] | None:
    """``(uid, stat)`` of ``pid`` in a single lookup; None when gone or unreadable."""
    if not _HAS_PROC:
        return _darwin_ps_row(pid)
    found = stat(pid)
    if found is None:
        return None
    uid = pid_uid(pid)
    return None if uid is None else (uid, found)


def stat(pid) -> Stat | None:
    """``pid``'s stat; None when the process has gone or its stat cannot be read, decoded or parsed."""
    if not _HAS_PROC:
        row = _darwin_ps_row(pid)
        return None if row is None else row[1]
    try:
        raw = (Path("/proc") / str(pid) / "stat").read_text()
        fields = raw[raw.rindex(")") + 1:].split()
        return Stat(raw[raw.index("(") + 1:raw.rindex(")")], fields[0], int(fields[1]), int(fields[2]),
                    int(fields[3]), int(fields[19]), int(fields[21]))
    except (OSError, ValueError, IndexError):
        return None


def pid_uid(pid) -> int | None:
    """Owner UID of ``pid``, or None when it cannot be read."""
    if not _HAS_PROC:
        row = _darwin_ps_row(pid)
        return None if row is None else row[0]
    try:
        return (Path("/proc") / str(pid)).stat().st_uid
    except OSError:
        return None


def pid_args(pid) -> str | None:
    """Command line of ``pid`` as a string, or None when it cannot be read."""
    if not _HAS_PROC:
        try:
            pid_int = int(pid)
            if pid_int <= 0:
                return None
            out = subprocess.check_output(
                ["ps", "-ww", "-o", "args=", "-p", str(pid_int)],
                env=_C_ENV, text=True, stderr=subprocess.DEVNULL, timeout=5,
            ).strip()
            return out or None
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    try:
        return (Path("/proc") / str(pid) / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return None


def all_ppids() -> dict[int, int]:
    """Mapping of pid -> ppid for live processes."""
    parents: dict[int, int] = {}
    if not _HAS_PROC:
        try:
            out = subprocess.check_output(
                ["ps", "-axo", "pid=,ppid="], env=_C_ENV, text=True, stderr=subprocess.DEVNULL, timeout=5,
            )
            for line in out.splitlines():
                parts = line.split()
                if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
                    parents[int(parts[0])] = int(parts[1])
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        return parents
    for entry in os.scandir("/proc"):
        if entry.name.isdigit():
            row = stat(entry.name)
            if row is not None:
                parents[int(entry.name)] = row.ppid
    return parents


def boot_id() -> str:
    """This boot's id. Raises OSError when it cannot be read."""
    if _HAS_PROC:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    global _BOOT_ID
    if _BOOT_ID is None:
        try:
            value = subprocess.check_output(
                ["sysctl", "-n", "kern.bootsessionuuid"], env=_C_ENV, text=True, stderr=subprocess.DEVNULL, timeout=5,
            ).strip()
        except (OSError, subprocess.SubprocessError) as exc:
            raise OSError(f"kern.bootsessionuuid unavailable: {exc}") from None
        if not value:
            raise OSError("kern.bootsessionuuid empty")
        _BOOT_ID = value
    return _BOOT_ID
