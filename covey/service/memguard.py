#!/usr/bin/env python3
"""Memory watchdog: stop runaway search tools before they exhaust the machine (docs/operations.md 内存看门狗).

Standalone and standard library only: ``enable`` copies this file to the local disk (INSTALLED) and runs it from
there, so a hung NAS never stops it; the Manager starts it again when it is not running (service/manager.py).

The worker scans /proc every few seconds and applies these rules (thresholds come from the config; by default
they scale with the container's memory limit):

  search_rss   search tool (rg, grep, find, ...) above the kill threshold: capture evidence, then SIGKILL
  orphan       search tool adopted by PID 1 whose stdout pipe has no reader: capture, then SIGKILL
  big_process  any other process crossing an alert level: capture and alert, never signalled
  container    container anonymous memory above container_alert_ratio: alert with the top processes
  long_search  search tool running longer than search_long_run_seconds: alert, never signalled

The two rules that kill only capture and alert unless ``kill_enabled`` (off by default, ``enable --kill on``).
With ``rg_guard`` on it keeps an address-space wrapper in front of Codex's vendored rg and puts it back after a
Codex reinstall restores the plain binary. Alerts are files in <data_dir>/outbox/ that the Bridge sends: to the
topic of the task whose marker (COVEY_TASK_DIR, core/task_processes.py) the process carries, otherwise to
the owner's private chat (app/memguard_alerts.py). Of a process's environment only that marker is read.

Subcommands: status | enable | disable | uninstall | daemon | run | rg-guard {status,install,uninstall}
"""
import argparse
import collections
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import resource
import select
import shlex
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time

OWNER = 'lark-bridge-memguard'
HOME = Path.home()
INSTALLED = HOME / '.local/libexec/lark-bridge/memguard.py'
CONFIG = HOME / '.config/lark-bridge-service/memguard.json'
GUIDE = 'harness-bridge docs/operations.md 内存看门狗'
TASK_DIR_ENV = 'COVEY_TASK_DIR'  # core/task_processes.py; this file imports nothing of the package.
TASK_DIR_ENVS = (TASK_DIR_ENV, 'LARK_BRIDGE_TASK_DIR')  # The second is what a task runner of an older release sets.
OWNER_TOPIC_ENV = 'COVEY_OWNER_TOPIC'
OWNER_JOB_ENV = 'COVEY_OWNER_JOB'
OWNER_ENVS = (OWNER_TOPIC_ENV, OWNER_JOB_ENV)
WRAPPER_MARK = 'memory-guard rg wrapper'

MIB = 1 << 20
GIB = 1 << 30
PAGE = os.sysconf('SC_PAGE_SIZE')
HZ = os.sysconf('SC_CLK_TCK')

SEARCH_NAMES = ['rg', 'grep', 'egrep', 'fgrep', 'zgrep', 'find', 'bfs', 'fd', 'fdfind', 'ag', 'ack',
                'ugrep', 'tree', 'du', 'locate']
HARD_PROTECTED_COMMS = frozenset({'init', 'systemd', 'sshd', 'tmux', 'tmux: server', 'dockerd', 'containerd', 'login'})
SHELL_COMMS = frozenset({'bash', 'zsh', 'fish'})
# Why a group off the whitelist is named in the alert and not stopped -> what the alert says of it.
HOLD_TAGS = {'unreadable': '【读不到进程信息，只告警不限速】'}
GROUP_PROTECTED_CMD_PATTERNS = [
    'covey_bridge.py',
    'covey_service.py',
    'covey_runner.py',
    'covey_workspace_reader.py',
    'covey_butler_mcp.py',
    'covey_state.py',
    'covey_browser.py',
    'covey_browser_mcp.py',
    'covey_hub.py',
    'server/selfhost/main.js',
    'egress_failover_proxy.py',
    'memguard.py',
]
DISK_WCHANS = ('lookup_slow', 'path_openat', 'nfs_', 'rpc_wait', 'rpc_', 'inode_lock', 'iterate_dir', 'vfs_', 'fuse_')
NETWORK_FSTYPES = frozenset({'nfs', 'nfs4', 'cifs', 'smb3', 'fuse', 'ceph', 'lustre', 'glusterfs', 'gpfs', 'beegfs', '9p'})
TEST_ORPHAN_MARKERS = (
    ('scripts/test_map.py', 'child'),
    ('tests/support/fake_app_server.py', ''),
    ('tests/fixtures/harness/agy_stream.py', ''),
)
PROTECTED_SERVICE_SCRIPTS = (
    'covey_bridge.py',
    'covey_runner.py',
    'covey_service.py',
    'covey_workspace_reader.py',
    'server/selfhost/main.js',
    'egress_failover_proxy.py',
)
FIND_ACTIONS = {'-exec', '-execdir', '-ok', '-okdir', '-delete', '-fprint', '-fprint0', '-fprintf', '-fls'}
STATUS_KEYS = {'State', 'PPid', 'Threads', 'VmPeak', 'VmSize', 'VmHWM', 'VmRSS', 'RssAnon', 'RssFile',
               'RssShmem', 'VmSwap', 'voluntary_ctxt_switches', 'nonvoluntary_ctxt_switches'}
CAPTURE_RE = re.compile(r'^\d{8}T\d{6}Z-[a-z_]+-.+\.json$')

DEFAULTS = {
    'owner': OWNER,
    'enabled': True,
    'data_dir': None,
    'data_mount': None,
    'interval_seconds': 2.0,
    'search_names': SEARCH_NAMES,
    'find_names': ['find'],
    'group_protected_cmd_patterns': GROUP_PROTECTED_CMD_PATTERNS,
    'only_comms': None,
    'kill_enabled': False,
    # Thresholds in MiB; None: these shares of the container's memory limit, or the fixed values without a limit.
    'search_kill_mib': None,
    'search_kill_ratio': 0.035,
    'alert_levels_mib': None,
    'alert_ratios': [0.14, 0.28, 0.56],
    'orphan_min_age_seconds': 120,
    'orphan_reaper_pids': [1],
    'search_long_run_seconds': 7200,
    'container_alert_ratio': 0.8,
    'container_rearm_ratio': 0.7,
    'capture_max_files': 300,
    'capture_max_mib': 256,
    'outbox_max_files': 200,
    'self_as_mib': 1024,
    # Shared-disk latency watchdog (5 s lightweight read probe, yellow >20 ms for 30 s, red >50 ms -> pulse throttle,
    # auto-release after <5 ms for 60 s).
    'disk_probe_enabled': True,
    'disk_probe_path': None,
    'disk_probe_interval_seconds': 5.0,
    'disk_yellow_ms': 20.0,
    'disk_yellow_hold_seconds': 30.0,
    'disk_red_ms': 50.0,
    'disk_red_hold_seconds': 10.0,
    'disk_recover_ms': 5.0,
    'disk_recover_hold_seconds': 60.0,
    'disk_alert_cooldown_seconds': 180.0,
    'disk_throttle_enabled': True,
    'disk_throttle_min_d_procs': 8,
    'disk_high_io_ops_per_s': 500.0,
    'disk_attribution_budget_seconds': 1.5,
    'disk_throttle_stop_seconds': 0.8,
    'disk_throttle_run_seconds': 0.2,
    'rg_guard': {'enabled': False, 'target': None, 'as_mib': 4096, 'check_seconds': 60,
                 'settle_seconds': 120, 'max_reinstalls_per_hour': 3},
}
FIXED_KILL_MIB, FIXED_LEVELS_MIB = 8192, [32768, 65536, 131072]


def thresholds(cfg, limit):
    """(search kill MiB, alert levels MiB): the config's, else its ratios of ``limit`` bytes, else the fixed ones."""
    known = bool(limit) and limit < 1 << 60
    kill = cfg['search_kill_mib'] or (max(1024, int(limit * cfg['search_kill_ratio']) // MIB) if known
                                      else FIXED_KILL_MIB)
    levels = cfg['alert_levels_mib'] or ([int(limit * r) // MIB for r in cfg['alert_ratios']] if known
                                         else FIXED_LEVELS_MIB)
    return kill, sorted(levels)


# ---------- /proc and cgroup helpers ----------

def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='milliseconds')


def read_bytes(path, limit=65536):
    try:
        with open(path, 'rb') as f:
            return f.read(limit)
    except OSError:
        return None


def read_text(path, limit=65536):
    raw = read_bytes(path, limit)
    return None if raw is None else raw.decode('utf-8', 'replace')


def readlink(path):
    try:
        return os.readlink(path)
    except OSError:
        return None


def int_or(text):
    try:
        return int((text or '').strip())
    except ValueError:
        return None


def parse_kv(text):
    out = {}
    for line in (text or '').splitlines():
        parts = line.split()
        if len(parts) >= 2:
            key = parts[0].rstrip(':')
            try:
                out[key] = int(parts[1])
            except ValueError:
                out[key] = parts[1]
    return out


def parse_fdinfo(text):
    info = {}
    for line in (text or '').splitlines():
        key, _, value = line.partition(':')
        try:
            if key == 'flags':
                info['flags'] = int(value.strip(), 8)
            elif key in ('pos', 'mnt_id', 'ino'):
                info[key] = int(value.strip())
        except ValueError:
            pass
    return info


def parse_stat(path, pid):
    raw = read_text(path, 4096)
    if not raw:
        return None
    try:
        comm = raw[raw.index('(') + 1:raw.rindex(')')]
        f = raw[raw.rindex(')') + 2:].split()
        return {'pid': pid, 'comm': comm, 'state': f[0], 'ppid': int(f[1]), 'pgrp': int(f[2]),
                'utime': int(f[11]), 'stime': int(f[12]), 'threads': int(f[17]),
                'starttime': int(f[19]), 'rss': int(f[21]) * PAGE}
    except (ValueError, IndexError):
        return None


def _parse_etime_seconds(text):
    """Parse ps etime ([[dd-]hh:]mm:ss) into elapsed seconds."""
    text = (text or '').strip()
    if not text:
        return 0.0
    days = 0
    if '-' in text:
        day_s, text = text.split('-', 1)
        try:
            days = int(day_s)
        except ValueError:
            return 0.0
    parts = text.split(':')
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return 0.0
    if len(nums) == 3:
        return float(days * 86400 + nums[0] * 3600 + nums[1] * 60 + nums[2])
    if len(nums) == 2:
        return float(days * 86400 + nums[0] * 60 + nums[1])
    if len(nums) == 1:
        return float(days * 86400 + nums[0])
    return 0.0


def _parse_size_bytes(text):
    """Parse macOS footprint size like '8045 MB', '1.2 GB', '512 KB' into bytes."""
    parts = (text or '').strip().split()
    if len(parts) < 2:
        return None
    try:
        val = float(parts[0])
    except ValueError:
        return None
    unit = parts[1].upper()
    scale = {'B': 1, 'KB': 1024, 'K': 1024, 'MB': MIB, 'M': MIB, 'GB': GIB, 'G': GIB}.get(unit)
    return int(val * scale) if scale else None


def darwin_footprint_bytes(pid, timeout=2.0):
    """Return macOS phys_footprint in bytes for ``pid`` (includes compressed dirty pages), or None."""
    try:
        out = subprocess.run(['footprint', str(pid)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=timeout, text=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        if 'phys_footprint:' in line:
            return _parse_size_bytes(line.split('phys_footprint:', 1)[1])
    return None


def darwin_memsize():
    """Return total physical memory in bytes on macOS, or None."""
    try:
        out = subprocess.run(['sysctl', '-n', 'hw.memsize'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, timeout=2.0, text=True).stdout
        return int_or(out)
    except (OSError, subprocess.SubprocessError):
        return None


def _parse_lstart_epoch(tokens):
    """Parse 5 C-locale ps lstart tokens ('Mon Dec 14 18:21:38 2026') into an immutable integer epoch."""
    try:
        return int(dt.datetime.strptime(' '.join(tokens), '%a %b %d %H:%M:%S %Y').timestamp())
    except (ValueError, OverflowError):
        return 0


def darwin_procs(timeout=5.0):
    """Sample live non-zombie processes on macOS via ps using immutable lstart (standard library only)."""
    env = {**os.environ, 'LC_ALL': 'C'}
    try:
        raw = subprocess.run(['ps', '-axww', '-o', 'pid=,ppid=,pgid=,state=,etime=,rss=,lstart=,args='],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=env, timeout=timeout).stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.SubprocessError):
        return []
    procs = []
    for line in raw.splitlines():
        parts = line.split(None, 11)
        if len(parts) < 12:
            continue
        try:
            pid, ppid, pgrp = int(parts[0]), int(parts[1]), int(parts[2])
            rss_kib = int(parts[5])
        except ValueError:
            continue
        state = parts[3][:1]
        if state == 'Z':
            continue
        age = round(_parse_etime_seconds(parts[4]), 1)
        starttime = _parse_lstart_epoch(parts[6:11])
        args_str = parts[11]
        try:
            argv = shlex.split(args_str)
        except ValueError:
            argv = args_str.split()
        comm = os.path.basename(argv[0]) if argv and argv[0] else '?'
        procs.append({'pid': pid, 'comm': comm, 'state': state, 'ppid': ppid, 'pgrp': pgrp,
                      'utime': 0, 'stime': 0, 'threads': 1, 'starttime': starttime,
                      'rss': rss_kib * 1024, 'age': age, '_argv': redact_argv(argv)})
    return procs


def is_test_orphan_argv(argv):
    """Whether argv unambiguously belongs to an orphaned test worker/fixture (never a live Covey service)."""
    if not argv:
        return False
    joined = ' '.join(argv)
    if any(svc in joined for svc in PROTECTED_SERVICE_SCRIPTS):
        return False
    for needle, extra in TEST_ORPHAN_MARKERS:
        if needle in joined and (not extra or extra in argv):
            return True
    if 'shim.py' in joined and 'spawn' in argv and ('/tmp/' in joined or 'bridge-tests-' in joined):
        return True
    return False


def proc_stat(pid):
    if os.path.isdir('/proc'):
        return parse_stat(f'/proc/{pid}/stat', pid)
    env = {**os.environ, 'LC_ALL': 'C'}
    try:
        raw = subprocess.run(['ps', '-ww', '-o', 'ppid=,pgid=,state=,etime=,rss=,lstart=,args=', '-p', str(pid)],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=env, timeout=2.0).stdout.decode('utf-8', 'replace').strip()
    except (OSError, subprocess.SubprocessError):
        return None
    parts = raw.split(None, 10)
    if len(parts) < 11:
        return None
    try:
        ppid, pgrp, rss_kib = int(parts[0]), int(parts[1]), int(parts[4])
    except ValueError:
        return None
    age = round(_parse_etime_seconds(parts[3]), 1)
    starttime = _parse_lstart_epoch(parts[5:10])
    args_str = parts[10]
    try:
        argv = shlex.split(args_str)
    except ValueError:
        argv = args_str.split()
    comm = os.path.basename(argv[0]) if argv and argv[0] else '?'
    return {'pid': pid, 'comm': comm, 'state': parts[2][:1], 'ppid': ppid, 'pgrp': pgrp,
            'utime': 0, 'stime': 0, 'threads': 1, 'starttime': starttime,
            'rss': rss_kib * 1024, 'age': age, '_argv': redact_argv(argv)}


def uptime():
    return float((read_text('/proc/uptime', 128) or '0').split()[0])


def read_cgroup():
    v1 = '/sys/fs/cgroup/memory'
    if os.path.exists(v1 + '/memory.usage_in_bytes'):
        stat = parse_kv(read_text(v1 + '/memory.stat'))
        oom = parse_kv(read_text(v1 + '/memory.oom_control'))
        return {'usage': int_or(read_text(v1 + '/memory.usage_in_bytes')),
                'limit': int_or(read_text(v1 + '/memory.limit_in_bytes')),
                'anon': stat.get('total_rss', stat.get('rss')),
                'cache': stat.get('total_cache', stat.get('cache')),
                'failcnt': int_or(read_text(v1 + '/memory.failcnt')), 'oom_kill': oom.get('oom_kill')}
    v2 = '/sys/fs/cgroup'
    if os.path.exists(v2 + '/memory.current') or os.path.exists(v2 + '/memory.max'):
        stat = parse_kv(read_text(v2 + '/memory.stat'))
        events = parse_kv(read_text(v2 + '/memory.events'))
        return {'usage': int_or(read_text(v2 + '/memory.current')), 'limit': int_or(read_text(v2 + '/memory.max')),
                'anon': stat.get('anon'), 'cache': stat.get('file'), 'oom_kill': events.get('oom_kill')}
    if sys.platform == 'darwin':
        return {'usage': None, 'limit': darwin_memsize(), 'anon': None, 'cache': None, 'oom_kill': None}
    return {'usage': None, 'limit': None, 'anon': None, 'cache': None, 'oom_kill': None}


def cg_ratio(cg):
    limit, anon = cg.get('limit'), cg.get('anon')
    if not limit or anon is None or limit >= 1 << 60:
        return None
    return anon / limit


def gib(n):
    return f'{(n or 0) / GIB:.1f} GiB'


def mount_of(path):
    """(mount point, file system type) holding ``path``, from mountinfo only: never stat a hard NFS mount that may
    be hung. None for a relative path or unreadable mountinfo."""
    path = Path(path)
    if not path.is_absolute():
        return None
    best = None
    try:
        lines = Path('/proc/self/mountinfo').read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        left, _, right = line.partition(' - ')
        fields = left.split()
        if len(fields) < 5:
            continue
        point = Path(fields[4].replace('\\040', ' '))
        if path.is_relative_to(point) and (best is None or len(str(point)) > len(str(best[0]))):
            best = (point, right.split()[0] if right else '')
    return None if best is None else [str(best[0]), best[1]]


# Command lines are kept for evidence but obvious credentials are masked first; environ is never read.
SECRET_KV = re.compile(r'(?i)([\w.-]*(?:token|secret|passw(?:or)?d|api[_-]?key|access[_-]?key|auth|cookie|'
                       r'credential)[\w.-]*\s*[=:])(.+)')
SECRET_FLAG = re.compile(r'(?i)^--?[\w-]*(?:token|secret|password|passwd|api-?key|access-?key|cookie|credential)')
LONG = re.compile(r'[A-Za-z0-9_\-]{40,}')


def redact_argv(argv):
    out, prev = [], ''
    for arg in argv:
        if SECRET_FLAG.search(prev) and '=' not in prev:
            out.append('<redacted>')
        else:
            out.append(LONG.sub('<long>', SECRET_KV.sub(lambda m: m.group(1) + '<redacted>', arg)))
        prev = arg
    return out


def short_cmd(argv, limit=300):
    if not argv:
        return '?'
    text = ' '.join(shlex.quote(a) for a in argv)
    return text if len(text) <= limit else text[:limit] + '…'


def is_network_fstype(fstype):
    name = str(fstype or '').strip().lower()
    if not name:
        return False
    return name in NETWORK_FSTYPES or name.startswith(('nfs', 'fuse.', 'ceph', 'smb', 'cifs'))


def is_disk_wchan(wchan):
    name = str(wchan or '').strip()
    if not name or name == '0':
        return False
    return any(name.startswith(prefix) or prefix in name for prefix in DISK_WCHANS)


def _ensure_disk_probe_file(path, create_parent=False):
    """Return the concrete probe file for ``path``, creating it when its parent exists (or with ``create_parent``)."""
    target = Path(path)
    if target.is_dir():
        probe = target / '.memguard-probe'
    else:
        probe = target
        if not probe.parent.is_dir():
            if not create_parent:
                return None
            probe.parent.mkdir(parents=True, exist_ok=True)
    if not probe.exists():
        try:
            fd = os.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'wb') as f:
                f.write(b'covey-probe\n')
        except FileExistsError:
            pass
    return probe


def probe_shared_disk_once(path):
    """Single lightweight stat + 64-byte read on ``path``; auto-creates missing probe file when parent exists."""
    t0 = time.monotonic()
    try:
        probe = _ensure_disk_probe_file(path, create_parent=False)
        if probe is None:
            return None
        st = os.stat(probe)
        if st.st_size >= 0:
            with open(probe, 'rb') as f:
                f.read(64)
    except OSError:
        return None
    return round((time.monotonic() - t0) * 1000.0, 2)


class DiskProbe:
    """Non-blocking shared-disk latency probe: runs at most one probe thread so a wedged NAS never stalls heartbeats."""

    def __init__(self, path, interval_seconds=5.0):
        self.path = Path(path) if path else None
        self.interval = max(0.5, float(interval_seconds))
        self._lock = threading.Lock()
        self._inflight_since = None
        self._last_started = -1e9
        self._last_ms = None
        self._samples = collections.deque(maxlen=24)

    def _run_once(self, started):
        ms = probe_shared_disk_once(self.path)
        done = time.monotonic()
        with self._lock:
            self._inflight_since = None
            if ms is not None:
                self._last_ms = ms
                self._samples.append((done, ms))

    def poll(self, now=None):
        """Kick off a probe if due and return ``(effective_ms, in_flight)`` without blocking the scan thread."""
        if self.path is None:
            return None, False
        now = time.monotonic() if now is None else float(now)
        start_thread = False
        with self._lock:
            if self._inflight_since is not None:
                elapsed_ms = round((now - self._inflight_since) * 1000.0, 2)
                return max(elapsed_ms, self._last_ms or 0.0), True
            if now - self._last_started >= self.interval:
                self._inflight_since = now
                self._last_started = now
                start_thread = True
        if start_thread:
            t = threading.Thread(target=self._run_once, args=(now,), name='disk-probe', daemon=True)
            t.start()
            # Give a fast local/healthy NAS (~2 ms) a tiny window so the fresh reading is available immediately.
            t.join(0.08)
        with self._lock:
            if self._inflight_since is not None:
                elapsed_ms = round((time.monotonic() - self._inflight_since) * 1000.0, 2)
                return max(elapsed_ms, self._last_ms or 0.0), True
            return self._last_ms, False

    def summary(self):
        with self._lock:
            recent = [ms for _, ms in self._samples]
            inflight = self._inflight_since is not None
            last = self._last_ms
        if not recent:
            return {'last_ms': last, 'p50_ms': None, 'p95_ms': None, 'samples': 0, 'in_flight': inflight}
        ordered = sorted(recent)
        p50 = ordered[len(ordered) // 2]
        p95 = ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))]
        return {'last_ms': last, 'p50_ms': p50, 'p95_ms': p95, 'samples': len(ordered), 'in_flight': inflight}


class PulseThrottler:
    """Duty-cycle SIGSTOP / SIGCONT pulse throttler for runaway shared-disk scan process groups.

    Preserves computation progress without killing processes; always sends SIGCONT on release or worker shutdown, and
    re-checks the core-daemon whitelist before every SIGSTOP pulse.
    """

    def __init__(self, guard, stop_seconds=0.8, run_seconds=0.2):
        self.guard = guard
        self.stop_seconds = max(0.02, float(stop_seconds))
        self.run_seconds = max(0.02, float(run_seconds))
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._stop = False
        self._version = 0
        self._targets = {}
        self._thread = None

    def active_pgrps(self):
        with self._lock:
            return {pgrp: dict(info) for pgrp, info in self._targets.items()}

    def engage(self, pgrp, member_keys, label):
        """Start pulsing ``pgrp``; returns True when newly engaged, False when already active."""
        with self._cond:
            if self._stop:
                return False
            if self._thread is None:
                self._thread = threading.Thread(target=self._loop, name='pulse-throttler', daemon=True)
                self._thread.start()
            if pgrp in self._targets:
                self._targets[pgrp]['members'] = set(member_keys)
                return False
            self._targets[pgrp] = {
                'pgrp': pgrp,
                'members': set(member_keys),
                'label': label,
                'started_at': now_iso(),
                'pulses': 0,
                'stopped_now': False,
            }
            self._version += 1
            self._cond.notify_all()
            return True

    def release(self, pgrp):
        with self._cond:
            info = self._targets.pop(pgrp, None)
            if info is None:
                return None
            self._version += 1
            self._cond.notify_all()
        try:
            os.killpg(pgrp, signal.SIGCONT)
        except OSError:
            pass
        return info

    def release_all(self):
        with self._cond:
            items = list(self._targets.items())
            self._targets.clear()
            self._version += 1
            self._cond.notify_all()
        for pgrp, _ in items:
            try:
                os.killpg(pgrp, signal.SIGCONT)
            except OSError:
                pass
        return [info for _, info in items]

    def stop(self, timeout=3.0):
        with self._cond:
            self._stop = True
            items = list(self._targets.items())
            self._targets.clear()
            self._version += 1
            self._cond.notify_all()
            thread = self._thread
        for pgrp, _ in items:
            try:
                os.killpg(pgrp, signal.SIGCONT)
            except OSError:
                pass
        if thread is not None:
            thread.join(timeout)

    def _pgrp_still_valid(self, pgrp, recorded_members):
        live = []
        try:
            names = os.listdir('/proc')
        except OSError:
            return False
        for name in names:
            if not name.isdigit():
                continue
            st = proc_stat(int(name))
            if st and st['state'] != 'Z' and st['pgrp'] == pgrp:
                live.append(st)
        if not live:
            return False
        if recorded_members and not any((st['pid'], st['starttime']) in recorded_members for st in live):
            return False
        return not self.guard.is_pgrp_protected(pgrp, live)

    def _wait_slice(self, seconds, version):
        deadline = time.monotonic() + seconds
        with self._cond:
            while not self._stop and self._version == version:
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                self._cond.wait(left)

    def _loop(self):
        while True:
            with self._cond:
                while not self._stop and not self._targets:
                    self._cond.wait(0.5)
                if self._stop:
                    return
                pgrps = [(p, dict(info)) for p, info in self._targets.items()]
                ver = self._version
            stopped_batch = []
            for pgrp, info in pgrps:
                if self._stop:
                    break
                if not self._pgrp_still_valid(pgrp, info['members']):
                    self.release(pgrp)
                    continue
                try:
                    os.killpg(pgrp, signal.SIGSTOP)
                except OSError:
                    self.release(pgrp)
                    continue
                with self._lock:
                    cur = self._targets.get(pgrp)
                    if cur is not None:
                        cur['stopped_now'] = True
                        cur['pulses'] += 1
                stopped_batch.append(pgrp)
            if not stopped_batch:
                continue
            self._wait_slice(self.stop_seconds, ver)
            for pgrp in stopped_batch:
                try:
                    os.killpg(pgrp, signal.SIGCONT)
                except OSError:
                    pass
                with self._lock:
                    cur = self._targets.get(pgrp)
                    if cur is not None:
                        cur['stopped_now'] = False
            if self._stop:
                return
            self._wait_slice(self.run_seconds, ver)


class Reader:
    """Reads files that take the target's mmap lock (cmdline), or lie on a disk that may hang, in a helper thread with a
    deadline."""

    def __init__(self, max_inflight=4):
        self.lock = threading.Lock()
        self.inflight = 0
        self.max_inflight = max_inflight

    def read(self, path, limit=8192, timeout=1.5):
        return self.call(lambda: read_bytes(path, limit), timeout)

    def call(self, func, timeout):
        """What ``func()`` returns; None when it takes longer than ``timeout``, or every slot is still held by such a one."""
        with self.lock:
            if self.inflight >= self.max_inflight:
                return None
            self.inflight += 1
        box = {}

        def work():
            try:
                box['value'] = func()
            finally:
                with self.lock:
                    self.inflight -= 1

        t = threading.Thread(target=work, name='reader', daemon=True)
        t.start()
        t.join(timeout)
        return box.get('value')


# ---------- output: evidence and alerts on the data dir ----------

class Writer(threading.Thread):
    """Writes evidence to the NAS data dir off the kill path; drops items while NAS is not mounted."""

    def __init__(self, data_dir, max_files, max_mib, mount=None, outbox_max=200):
        super().__init__(name='writer', daemon=True)
        self.dir = Path(data_dir) if data_dir else None
        self.mount = mount  # As at enable: a data dir whose mount went away is not written (no local fallback).
        self.q = queue.Queue(maxsize=256)
        self.max_files, self.max_bytes, self.outbox_max = max_files, max_mib * MIB, outbox_max
        self.stats = {'written': 0, 'dropped': 0, 'errors': 0, 'last_error': None, 'alerts': 0}

    def put(self, kind, name, payload):
        try:
            self.q.put_nowait((kind, name, payload))
        except queue.Full:
            self.stats['dropped'] += 1

    def stop(self, timeout=5):
        try:
            self.q.put(None, timeout=timeout)
        except queue.Full:
            return
        self.join(timeout)

    def run(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            try:
                self.stats['written' if self.write(*item) else 'dropped'] += 1
            except Exception as e:
                self.stats['errors'] += 1
                self.stats['last_error'] = f'{type(e).__name__}: {e}'[:300]

    def write(self, kind, name, payload):
        if self.dir is None or (self.mount is not None and mount_of(self.dir) != self.mount):
            return False
        if kind == 'capture':
            d = self.dir / 'captures'
            d.mkdir(parents=True, exist_ok=True)
            fd = os.open(d / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(payload, f, ensure_ascii=False)
            self.prune(d)
        elif kind == 'line':
            p = self.dir / name
            if p.exists() and p.stat().st_size > 16 * MIB:
                os.replace(p, p.with_suffix('.1.jsonl'))
            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, 'a') as f:
                f.write(json.dumps(payload, ensure_ascii=False) + '\n')
        elif kind == 'alert':
            # One file each, for the Bridge to send and delete (app/memguard_alerts.py); written whole, then renamed.
            d = self.dir / 'outbox'
            d.mkdir(parents=True, exist_ok=True)
            if len([e for e in os.scandir(d) if e.name.endswith('.json')]) >= self.outbox_max:
                return False  # No Bridge is taking them; alerts.jsonl still has every one.
            tmp = d / f'.{name}.tmp'
            tmp.write_text(json.dumps(payload, ensure_ascii=False))
            os.replace(tmp, d / name)
            self.stats['alerts'] += 1
        elif kind == 'status':
            tmp = self.dir / f'.status.{os.getpid()}.tmp'
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
            os.replace(tmp, self.dir / 'status.json')
        return True

    def prune(self, d):
        files = sorted((e for e in os.scandir(d) if CAPTURE_RE.match(e.name)), key=lambda e: e.name)
        sizes = [e.stat().st_size for e in files]
        total = sum(sizes)
        while files and (len(files) > self.max_files or total > self.max_bytes):
            os.unlink(files.pop(0).path)
            total -= sizes.pop(0)


# ---------- rg wrapper ----------

def wrapper_text(real, as_mib):
    return f'''#!/bin/sh
# {WRAPPER_MARK}: caps rg's address space so a runaway walk aborts within seconds instead of
# exhausting the container. Details: {GUIDE}
# RG_GUARD_AS_MIB overrides the cap in MiB (0 disables it); RG_GUARD_TIMEOUT adds a wall-clock limit.
real={shlex.quote(str(real))}
if [ ! -x "$real" ]; then
    echo "rg: memory-guard wrapper cannot find $real; reinstall Codex or run bin/covey_memguard.py rg-guard install" >&2
    exit 127
fi
as_mib=${{RG_GUARD_AS_MIB:-{as_mib}}}
case $as_mib in
    ''|*[!0-9]*) as_mib={as_mib} ;;
esac
[ "$as_mib" -gt 0 ] && ulimit -v $((as_mib * 1024)) 2>/dev/null
# core_pattern pipes to a host handler, which ignores a zero core limit; one byte makes the kernel skip the dump.
pre=
if [ -x /usr/bin/prlimit ]; then
    pre="/usr/bin/prlimit --core=1 --"
else
    ulimit -c 0 2>/dev/null
fi
case ${{RG_GUARD_TIMEOUT:-0}} in
    ''|0|*[!0-9]*) exec $pre "$real" "$@" ;;
esac
exec $pre /usr/bin/timeout --foreground --kill-after=10 "$RG_GUARD_TIMEOUT" "$real" "$@"
'''


def rg_state(target):
    head = read_bytes(target, 4096)
    if head is None:
        return 'missing'
    if head.startswith(b'\x7fELF'):
        return 'elf'
    if WRAPPER_MARK.encode() in head:
        return 'wrapped' if os.access(Path(target).parent / '.real' / 'rg', os.X_OK) else 'wrapped_missing_real'
    return 'unknown'


def runs_ok(cmd):
    env = {k: v for k, v in os.environ.items() if not k.startswith('RG_GUARD_')}
    try:
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=15, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0 and b'ripgrep' in r.stdout


def settled(target, seconds):
    """True once a reinstall has stopped touching the binary and its directory."""
    now = time.time()
    try:
        return all(now - os.stat(p).st_ctime >= seconds for p in (target, Path(target).parent))
    except OSError:
        return False


def write_wrapper(target, real, as_mib):
    wtmp = target.parent / f'.rg.memguard.{os.getpid()}.tmp'
    wtmp.write_text(wrapper_text(real, as_mib))
    os.chmod(wtmp, 0o755)
    os.replace(wtmp, target)


def rg_install(target, as_mib):
    """Wrap a plain rg, or refresh an existing wrapper whose text is out of date."""
    target = Path(target)
    state = rg_state(target)
    real = target.parent / '.real' / 'rg'
    if state == 'wrapped':
        if target.read_text() == wrapper_text(real, as_mib):
            return {'result': 'already_wrapped'}
        old = target.read_bytes()
        write_wrapper(target, real, as_mib)
        if runs_ok([str(target), '--version']):
            return {'result': 'updated', 'real': str(real), 'as_mib': as_mib}
        wtmp = target.parent / f'.rg.memguard.{os.getpid()}.tmp'
        wtmp.write_bytes(old)
        os.chmod(wtmp, 0o755)
        os.replace(wtmp, target)
        return {'result': 'update_rolled_back'}
    if state != 'elf':
        return {'result': f'skipped_{state}'}
    real.parent.mkdir(exist_ok=True)
    os.chmod(real.parent, 0o755)
    tmp = real.parent / f'.rg.{os.getpid()}.tmp'
    if os.path.lexists(tmp):
        tmp.unlink()
    os.link(target, tmp)
    os.replace(tmp, real)
    if not runs_ok([str(real), '--version']):
        return {'result': 'real_binary_check_failed', 'real': str(real)}
    write_wrapper(target, real, as_mib)
    if runs_ok([str(target), '--version']):
        return {'result': 'installed', 'real': str(real), 'as_mib': as_mib}
    rtmp = target.parent / f'.rg.restore.{os.getpid()}.tmp'
    os.link(real, rtmp)
    os.replace(rtmp, target)
    return {'result': 'rolled_back', 'reason': 'wrapper --version failed'}


def rg_uninstall(target):
    target = Path(target)
    state = rg_state(target)
    real = target.parent / '.real' / 'rg'
    if state != 'wrapped':
        return {'result': f'not_wrapped_{state}'}
    rtmp = target.parent / f'.rg.restore.{os.getpid()}.tmp'
    os.link(real, rtmp)
    os.replace(rtmp, target)
    real.unlink()
    try:
        real.parent.rmdir()
    except OSError:
        pass
    return {'result': 'restored', 'state': rg_state(target)}


# ---------- worker ----------

class Guard:
    def __init__(self, cfg):
        self.cfg = cfg
        self.search = set(cfg['search_names'])
        self.find_names = set(cfg['find_names'])
        self.group_protected_patterns = list(cfg.get('group_protected_cmd_patterns') or ())
        # Tests restrict the per-process rules to their own throwaway command names.
        self.only = set(cfg['only_comms']) if cfg.get('only_comms') is not None else None
        self.kill_mib, levels = thresholds(cfg, read_cgroup().get('limit'))
        self.kill_bytes = self.kill_mib * MIB
        self.levels = [level * MIB for level in levels]
        self.protected = {1, os.getpid(), os.getppid()}
        self.own_pgrp = os.getpgrp()
        self.reapers = set(cfg['orphan_reaper_pids'])
        self.reader = Reader()
        # Separate slots: a shared disk that hangs its readers must not starve /proc reads or hide a daemon.
        self.file_reader = Reader()
        self.writer = Writer(cfg['data_dir'], cfg['capture_max_files'], cfg['capture_max_mib'], cfg.get('data_mount'),
                             cfg['outbox_max_files'])
        self.writer.start()
        self.seen = {}
        self.seq = 0
        self.container_armed = True
        self.events = collections.deque(maxlen=20)
        self.counters = collections.Counter()
        self.scans = 0
        self.last_scan = {}
        self.errors = 0
        self.last_error = None
        self.rg = {'state': None, 'checked': -1e9, 'reinstalls': collections.deque(), 'broken_alerted': False}
        self.last_status_write = -1e9
        self.io_prev = {}
        probe_path = self._resolve_disk_probe_path(cfg)
        self.disk_probe = (
            DiskProbe(probe_path, cfg.get('disk_probe_interval_seconds', 5.0))
            if cfg.get('disk_probe_enabled', True) and probe_path else None
        )
        self.disk_probe_mount = mount_of(probe_path) if probe_path else None
        self.disk_state = 'normal'
        self.disk_yellow_since = None
        self.disk_red_since = None
        self.disk_recover_since = None
        self.disk_last_alert = -1e9
        self.disk_last_ms = None
        self.disk_throttle_min_d = max(1, int(cfg.get('disk_throttle_min_d_procs') or 8))
        self.disk_high_io_ops = float(cfg.get('disk_high_io_ops_per_s') or 500.0)
        self.disk_attribution_budget = max(0.01, float(cfg.get('disk_attribution_budget_seconds') or 1.5))
        self.throttler = PulseThrottler(
            self,
            stop_seconds=float(cfg.get('disk_throttle_stop_seconds') or 0.8),
            run_seconds=float(cfg.get('disk_throttle_run_seconds') or 0.2),
        )

    def shutdown(self):
        """Release all active pulse throttles (sending SIGCONT) and flush the background writer."""
        self.throttler.stop()
        self.writer.stop()

    def _resolve_disk_probe_path(self, cfg):
        explicit = str(cfg.get('disk_probe_path') or '').strip()
        if explicit:
            return explicit
        data_dir = str(cfg.get('data_dir') or '').strip()
        data_mount = cfg.get('data_mount')
        if data_dir and isinstance(data_mount, (list, tuple)) and len(data_mount) >= 2 and is_network_fstype(data_mount[1]):
            return str(Path(data_dir) / '.disk-probe')
        return None

    # --- evidence ---

    def cmdline(self, pid, st=None):
        if st and st.get('_argv') is not None:
            return st['_argv']
        if os.path.isdir('/proc'):
            raw = self.reader.read(f'/proc/{pid}/cmdline')
            if raw is None:
                return None
            return redact_argv([a.decode('utf-8', 'replace') for a in raw.split(b'\0') if a])
        info = proc_stat(pid)
        return info.get('_argv') if info else None

    def threads(self, pid, limit=64):
        try:
            tids = sorted(int(t) for t in os.listdir(f'/proc/{pid}/task'))
        except OSError:
            return []
        out = []
        for tid in tids[:limit]:
            d = f'/proc/{pid}/task/{tid}'
            st = parse_stat(d + '/stat', tid) or {}
            out.append({'tid': tid, 'comm': st.get('comm'), 'state': st.get('state'),
                        'wchan': read_text(d + '/wchan', 128),
                        'syscall': (read_text(d + '/syscall', 256) or '').strip()})
        return out

    def fds(self, pid, limit=256):
        try:
            names = sorted(os.listdir(f'/proc/{pid}/fd'), key=int)
        except (OSError, ValueError):
            return {'total': None, 'items': []}
        items = []
        for n in names[:limit]:
            info = parse_fdinfo(read_text(f'/proc/{pid}/fdinfo/{n}', 1024))
            item = {'fd': int(n), 'target': readlink(f'/proc/{pid}/fd/{n}'), 'pos': info.get('pos')}
            if info.get('flags', 0) & os.O_DIRECTORY:
                item['dir'] = True
            items.append(item)
        return {'total': len(names), 'items': items}

    def ancestors(self, ppid, depth=12):
        out = []
        pid = ppid
        while pid > 1 and len(out) < depth:
            st = proc_stat(pid)
            if not st:
                break
            argv = self.cmdline(pid)
            out.append({'pid': pid, 'comm': st['comm'], 'exe': readlink(f'/proc/{pid}/exe'),
                        'cmd': short_cmd(argv, 300) if argv is not None else None,
                        'run_dir': run_dir_of(argv)})
            pid = st['ppid']
        return out

    def capture(self, st, rule, detail, resample):
        pid = st['pid']
        d = f'/proc/{pid}'
        t0 = time.monotonic()
        has_proc = os.path.isdir('/proc')
        status = (read_text(d + '/status', 8192) or '') if has_proc else ''
        argv = self.cmdline(pid, st)
        clean_st = {k: v for k, v in st.items() if not k.startswith('_')}
        cap = {'schema': 1, 'time': now_iso(), 'host': socket.gethostname(), 'rule': rule, 'detail': detail,
               'process': clean_st, 'exe': readlink(d + '/exe') if has_proc else None,
               'cwd': readlink(d + '/cwd') if has_proc else None,
               'argv': argv, 'cmd': short_cmd(argv, 2000) if argv is not None else None,
               'status': {k: v.strip() for k, _, v in (line.partition(':') for line in status.splitlines())
                          if k in STATUS_KEYS},
               'io': parse_kv(read_text(d + '/io', 2048)) if has_proc else {},
               'wchan': read_text(d + '/wchan', 128) if has_proc else None,
               'oom_score': int_or(read_text(d + '/oom_score', 64)) if has_proc else None,
               'threads': self.threads(pid) if has_proc else [], 'fds': self.fds(pid) if has_proc else {'total': None, 'items': []},
               'task_dir': self.task_dir(pid) if has_proc else None}
        dirs = [item for item in cap['fds']['items'] if item.get('dir')]
        if has_proc and resample and dirs:
            # Directory read positions one second apart show whether a walk is advancing or looping.
            time.sleep(1.0)
            for item in dirs:
                item['pos_after_1s'] = parse_fdinfo(read_text(f'{d}/fdinfo/{item["fd"]}', 1024)).get('pos')
            cap['io_after_1s'] = parse_kv(read_text(d + '/io', 2048))
            cap['rss_after_1s'] = (proc_stat(pid) or {}).get('rss')
        cap['ancestors'] = self.ancestors(st['ppid'])
        cap['container'] = read_cgroup()
        cap['pressure'] = ({k: (read_text(f'/proc/pressure/{k}', 512) or '').strip() for k in ('memory', 'io', 'cpu')}
                           if has_proc else {})
        cap['capture_seconds'] = round(time.monotonic() - t0, 3)
        return cap

    def save_capture(self, cap, label):
        self.seq += 1
        ts = dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        name = f'{ts}-{cap["rule"]}-{re.sub(r"[^A-Za-z0-9._-]", "_", label)[:32]}-{self.seq}.json'
        self.writer.put('capture', name, cap)
        return str(Path(self.cfg['data_dir'] or '.') / 'captures' / name)

    def record(self, kind, rule, st, extra):
        ev = {'time': now_iso(), 'kind': kind, 'rule': rule}
        if st:
            ev.update({'pid': st['pid'], 'comm': st['comm'], 'rss_mib': st['rss'] // MIB, 'age_s': st.get('age')})
        ev.update(extra)
        self.events.append(ev)
        self.counters[f'{kind}:{rule}'] += 1
        self.writer.put('line', 'events.jsonl', ev)

    def env_markers(self, pid):
        """Extract ONLY allowlisted Covey ownership markers from ``/proc/<pid>/environ`` (never retains other env)."""
        raw = self.reader.read(f'/proc/{pid}/environ', limit=1 << 20, timeout=0.5)
        found = {'task_dir': None, 'topic': None, 'job': None, 'topic_id': None}
        if not raw:
            return found
        key_map = {
            b'COVEY_TASK_DIR=': 'task_dir',
            b'COVEY_OWNER_TOPIC=': 'topic',
            b'COVEY_OWNER_JOB=': 'job',
            b'COVEY_TOPIC=': 'topic_id',
        }
        legacy_prefix = b'LARK_BRIDGE_TASK_DIR='
        legacy_task_dir = None
        for entry in raw.split(b'\0'):
            if entry.startswith(legacy_prefix):
                if legacy_task_dir is None:
                    legacy_task_dir = entry[len(legacy_prefix):].decode('utf-8', 'replace').strip() or None
                continue
            for prefix, field in key_map.items():
                if entry.startswith(prefix) and not found[field]:
                    val = entry[len(prefix):].decode('utf-8', 'replace').strip()
                    if val:
                        found[field] = val
                    break
        if not found['task_dir'] and legacy_task_dir:
            found['task_dir'] = legacy_task_dir
        return found

    def task_dir(self, pid):
        """The task marker in ``pid``'s environment (the run directory of the Bridge task that started it), the only
        entry of it read; None without one or when it cannot be read in time."""
        return self.env_markers(pid)['task_dir']

    def _lookup_attribution_files(self, info):
        """Best-effort bounded lookup in ``handoff.json`` / ``topic.json`` when env markers are partial. They lie on the
        shared disk: nothing here touches it outside ``file_reader``, and a red light does not come here at all."""
        task_dir = info.get('task_dir')
        if not task_dir:
            return
        tdir = Path(task_dir)
        state_dir = tdir.parents[1] if tdir.parent.name == 'runs' else None
        if not info.get('job') or not info.get('topic_id'):
            raw = self.file_reader.read(str(tdir / 'handoff.json'), limit=65536, timeout=0.4)
            if raw:
                try:
                    fields = (json.loads(raw.decode('utf-8', 'replace')).get('job') or {}).get('fields') or {}
                    if not info.get('job') and fields.get('job_id'):
                        info['job'] = f"#{fields['job_id']}"
                    if not info.get('topic_id') and fields.get('topic_id'):
                        info['topic_id'] = str(fields['topic_id'])
                except (ValueError, AttributeError):
                    pass
        if not info.get('topic') and info.get('topic_id') and state_dir is not None:
            raw = self.file_reader.read(str(state_dir / 'topics' / info['topic_id'] / 'topic.json'), limit=16384, timeout=0.3)
            if raw:
                try:
                    num = json.loads(raw.decode('utf-8', 'replace')).get('topic_number')
                    if type(num) is int and num > 0:
                        info['topic'] = f'T{num}'
                except (ValueError, AttributeError):
                    pass

    @staticmethod
    def attribution(pgrp):
        return {'task_dir': None, 'topic': None, 'job': None, 'topic_id': None, 'label': f'pgid={pgrp}'}

    @staticmethod
    def _owner_conflicts(info, task_dir):
        """Whether an ancestor's ``task_dir`` belongs to a different task than ``info``."""
        if info['task_dir'] and task_dir and os.path.normpath(info['task_dir']) != os.path.normpath(task_dir):
            return True
        return False

    def attribute_pgrp(self, pgrp, members, deadline=None, read_files=True):
        """Attribute process group ``pgrp`` to ``Txxx / job-#xxx`` via member /proc env markers first, falling back to
        same-owner ancestors and, only with ``read_files`` (never on red light), the task's files."""
        info = self.attribution(pgrp)
        ordered = sorted(members, key=lambda s: (s['pid'] != pgrp, s['pid']))
        for st in ordered[:4]:
            if deadline is not None and time.monotonic() >= deadline:
                break
            marks = self.env_markers(st['pid'])
            for k, v in marks.items():
                if v and not info[k]:
                    info[k] = v
            if info['topic'] and info['job'] and info['task_dir']:
                break
        if read_files and info['task_dir'] and not (info['topic'] and info['job']):
            if deadline is None or time.monotonic() < deadline:
                self._lookup_attribution_files(info)
        if not (info['topic'] and info['job'] and info['task_dir']) and ordered:
            pid = ordered[0]['ppid']
            for _ in range(8):
                if pid <= 1 or (deadline is not None and time.monotonic() >= deadline):
                    break
                pst = proc_stat(pid)
                if not pst:
                    break
                marks = self.env_markers(pid)
                if not marks['task_dir'] and (not info['task_dir'] or marks['topic'] or marks['job'] or marks['topic_id']):
                    argv = self.cmdline(pid)
                    if argv and '--run-dir' in argv[:-1]:
                        marks['task_dir'] = argv[argv.index('--run-dir') + 1]
                if self._owner_conflicts(info, marks['task_dir']):
                    break
                for k, v in marks.items():
                    if v and not info[k]:
                        info[k] = v
                if info['topic'] and info['job'] and info['task_dir']:
                    break
                pid = pst['ppid']
            if read_files and info['task_dir'] and not (info['topic'] and info['job']):
                if deadline is None or time.monotonic() < deadline:
                    self._lookup_attribution_files(info)
        parts = []
        topic = info.get('topic') or (info['topic_id'][:8] if info.get('topic_id') else '')
        if topic:
            parts.append(topic)
        if info.get('job'):
            job_val = info['job']
            parts.append(job_val if job_val.startswith('job-') else f'job-{job_val}')
        info['label'] = ' / '.join(parts) if parts else f'pgid={pgrp}'
        return info

    def cmd_whitelisted(self, st, memo):
        """Whether ``st``'s command line is on the configured whitelist; None while it cannot be read. That is asked again the
        next time and never kept as a no: a daemon asked about while the readers hang would stay unprotected for good."""
        if 'group_protected' not in memo:
            argv = self.cmdline(st['pid'], st)
            if argv is None:
                return None
            cmd = ' '.join(argv)
            memo['group_protected'] = any(pat in cmd for pat in self.group_protected_patterns)
        return memo['group_protected']

    def is_pgrp_protected(self, pgrp, members):
        """Why ``pgrp`` must not be throttled, '' when nothing speaks against it: 'whitelist' (it contains ANY core
        service/daemon) or 'unreadable' (it may contain one: a running member's command line cannot be read now)."""
        if pgrp <= 1 or pgrp == self.own_pgrp:
            return 'whitelist'
        unreadable = False
        non_shell_d = 0
        has_shell = False
        for st in members:
            if st['pid'] in self.protected or st['comm'] in HARD_PROTECTED_COMMS:
                return 'whitelist'
            if self.group_protected_patterns:
                listed = self.cmd_whitelisted(st, self.seen.setdefault((st['pid'], st['starttime']), {}))
                if listed:
                    return 'whitelist'
                if listed is None:  # Unless it has just exited.
                    if (proc_stat(st['pid']) or {}).get('starttime') == st['starttime']:
                        unreadable = True
            if st['comm'] in SHELL_COMMS:
                has_shell = True
            elif st['state'] == 'D':
                non_shell_d += 1
        if has_shell and non_shell_d < self.disk_throttle_min_d:
            return 'whitelist'
        return 'unreadable' if unreadable else ''

    def alert(self, rule, text, st=None, task=None):
        """alerts.jsonl keeps every alert; the outbox file is the Bridge's to send (to the task's topic if any).
        ``task``: the marker read before the process was signalled (a capture's)."""
        self.counters['alerts'] += 1
        stamp = now_iso()
        task = task or (self.task_dir(st['pid']) if st else None)
        self.writer.put('line', 'alerts.jsonl', {'time': stamp, 'rule': rule, 'task_dir': task, 'text': text})
        self.seq += 1
        name = f'{dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")}-{os.getpid()}-{self.seq}.json'
        self.writer.put('alert', name, {'schema': 1, 'id': name[:-5], 'time': stamp, 'rule': rule, 'text': text,
                                        'task_dir': task, 'pid': st['pid'] if st else None,
                                        'comm': st['comm'] if st else None})

    def describe(self, st, cap, path):
        chain = ' ← '.join(a['comm'] for a in cap['ancestors'][:6]) or ('已被 PID 1 收养，原父进程已退出'
                                                                      if st['ppid'] == 1 else '?')
        run = next((a['run_dir'] for a in cap['ancestors'] if a.get('run_dir')), None)
        cg = cap['container']
        lines = [f'进程：{st["comm"]} PID {st["pid"]}，RSS {gib(st["rss"])}，已运行 {st.get("age", 0):.0f} 秒',
                 f'命令：{cap["cmd"] or "?"}', f'目录：{cap["cwd"] or "?"}',
                 f'来源：{chain}' + (f'（run {run}）' if run else '')]
        if cg_ratio(cg) is not None:
            lines.append(f'容器匿名内存：{gib(cg["anon"])} / {gib(cg["limit"])}')
        lines.append(f'现场：{path}')
        return '\n'.join(lines)

    # --- rules ---

    def scan(self):
        t0 = time.monotonic()
        has_proc = os.path.isdir('/proc')
        cg = read_cgroup()
        procs = []
        if has_proc:
            up = uptime()
            for name in os.listdir('/proc'):
                if name.isdigit():
                    st = proc_stat(int(name))
                    if st and st['state'] != 'Z':
                        st['age'] = round(up - st['starttime'] / HZ, 1)
                        procs.append(st)
        elif sys.platform == 'darwin':
            procs = darwin_procs()
        live, orphans = set(), []
        for st in procs:
            key = (st['pid'], st['starttime'])
            live.add(key)
            if st['pid'] in self.protected or (self.only is not None and st['comm'] not in self.only):
                continue
            memo = self.seen.setdefault(key, {})
            if memo.get('killed'):
                continue
            if not has_proc and sys.platform == 'darwin':
                self._enrich_darwin_footprint(st, memo)
            named = st['comm'] in self.search
            if st['rss'] >= self.kill_bytes and (named or self.search_by_exe(st, memo)):
                self.kill(st, 'search_rss', {'threshold_mib': self.kill_mib}, memo, cg)
            elif named:
                if has_proc and self.orphan_due(st, memo):
                    orphans.append((st, memo))
                self.check_long(st, memo)
            else:
                self.check_test_orphan(st, memo, cg)
                self.check_big(st, memo)
        if orphans:
            self.reap_orphans(orphans, procs, cg)
        for key in [k for k in self.seen if k not in live]:
            del self.seen[key]
        for key in [k for k in self.io_prev if k not in live]:
            del self.io_prev[key]
        self.check_container(cg, procs)
        self.check_shared_disk(procs)
        self.scans += 1
        self.last_scan = {'time': now_iso(), 'procs': len(procs), 'ms': round((time.monotonic() - t0) * 1000, 1),
                          'container_anon_ratio': None if cg_ratio(cg) is None else round(cg_ratio(cg), 4)}

    def _enrich_darwin_footprint(self, st, memo):
        """Sample macOS phys_footprint periodically for orphan test candidates or heavy processes so compressed leaks are visible."""
        argv = st.get('_argv') or []
        candidate = (st['ppid'] in self.reapers and is_test_orphan_argv(argv)) or st['rss'] >= 256 * MIB
        if not candidate:
            return
        now_t = time.monotonic()
        if now_t - memo.get('fp_checked', -1e9) < 30.0:
            if memo.get('fp_bytes'):
                st['rss'] = max(st['rss'], memo['fp_bytes'])
            return
        memo['fp_checked'] = now_t
        fp = darwin_footprint_bytes(st['pid'])
        if fp is not None:
            memo['fp_bytes'] = fp
            st['rss'] = max(st['rss'], fp)

    def check_test_orphan(self, st, memo, cg):
        """Alert on (or, only if kill_enabled, reap) unambiguous orphaned test processes; never touch live Covey services."""
        if memo.get('test_orphan') or st['ppid'] not in self.reapers or st['age'] < self.cfg['orphan_min_age_seconds']:
            return
        argv = self.cmdline(st['pid'], st)
        if not is_test_orphan_argv(argv):
            return
        memo['test_orphan'] = True
        if self.cfg['kill_enabled']:
            self.kill(st, 'test_orphan', {'ppid': st['ppid']}, memo, cg)
            return
        cap = self.capture(st, 'test_orphan', {'ppid': st['ppid']}, resample=False)
        path = self.save_capture(cap, st['comm'])
        self.record('alert', 'test_orphan', st, {'capture': path, 'cmd': cap['cmd']})
        self.alert('test_orphan', '【内存看门狗】发现残留孤儿测试进程（默认仅告警不终止）\n'
                   + self.describe(st, cap, path), st, cap['task_dir'])

    def search_by_exe(self, st, memo):
        if 'search_exe' not in memo:
            exe = os.path.basename(readlink(f'/proc/{st["pid"]}/exe') or '') if os.path.isdir('/proc') else ''
            argv = self.cmdline(st['pid'], st) or ['']
            memo['search_exe'] = exe in self.search or os.path.basename(argv[0]) in self.search
        return memo['search_exe']

    def kill(self, st, rule, detail, memo, cg):
        pid = st['pid']
        ratio = cg_ratio(cg)
        cap = self.capture(st, rule, detail, resample=ratio is None or ratio < 0.9)
        cur = proc_stat(pid)
        outcome = {'rss_before_signal': cur['rss'] if cur else None}
        if not self.cfg['kill_enabled']:
            outcome['result'] = 'not_enabled'
        elif cap.get('argv') and any(pat in ' '.join(cap['argv']) for pat in self.group_protected_patterns):
            outcome['result'] = 'protected'
        elif not cur or cur['starttime'] != st['starttime'] or cur['state'] == 'Z':
            outcome['result'] = 'exited_before_kill'
        else:
            try:
                os.kill(pid, signal.SIGKILL)
                outcome['result'] = 'killed' if wait_gone(pid, st['starttime'], 5.0) else 'kill_pending'
            except ProcessLookupError:
                outcome['result'] = 'exited_before_kill'
            except PermissionError:
                outcome['result'] = 'permission_denied'
        memo['killed'] = True
        cap['kill'] = outcome
        path = self.save_capture(cap, st['comm'])
        self.record('kill', rule, st, {'result': outcome['result'], 'capture': path, 'cmd': cap['cmd']})
        if outcome['result'] == 'protected':
            title = '【内存看门狗】进程命中白名单保护，未终止'
        elif outcome['result'] == 'not_enabled':
            if rule == 'search_rss':
                title = '【内存看门狗】发现失控搜索进程，没有终止（本机没有开启终止）'
            elif rule == 'test_orphan':
                title = '【内存看门狗】发现残留孤儿测试进程，没有终止（本机没有开启终止）'
            else:
                title = '【内存看门狗】发现输出已无人读取的孤儿搜索进程，没有终止（本机没有开启终止）'
        else:
            if rule == 'search_rss':
                title = f'【内存看门狗】已终止失控搜索进程（{outcome["result"]}）'
            elif rule == 'test_orphan':
                title = f'【内存看门狗】已回收残留孤儿测试进程（{outcome["result"]}）'
            else:
                title = f'【内存看门狗】已回收孤儿搜索进程（输出管道已无人读取）（{outcome["result"]}）'
        self.alert(rule, title + '\n' + self.describe(st, cap, path), st, cap['task_dir'])

    def orphan_due(self, st, memo):
        if st['ppid'] not in self.reapers or st['age'] < self.cfg['orphan_min_age_seconds']:
            return False
        now = time.monotonic()
        if now - memo.get('orphan_checked', -1e9) < 30:
            return False
        memo['orphan_checked'] = now
        return True

    def reap_orphans(self, orphans, procs, cg):
        targets = {}
        for st, memo in orphans:
            target = readlink(f'/proc/{st["pid"]}/fd/1')
            if target and target.startswith('pipe:['):
                targets.setdefault(target, []).append((st, memo))
        if not targets:
            return
        readers = pipe_readers(set(targets), procs)
        for target, group in targets.items():
            for st, memo in group:
                if readers.get(target, set()) - {st['pid']}:
                    continue
                if st['comm'] in self.find_names:
                    argv = self.cmdline(st['pid'])
                    if argv is None or FIND_ACTIONS.intersection(argv):
                        continue
                self.kill(st, 'orphan', {'stdout': target, 'ppid': st['ppid']}, memo, cg)

    def check_long(self, st, memo):
        if memo.get('long') or st['age'] < self.cfg['search_long_run_seconds']:
            return
        memo['long'] = True
        argv = self.cmdline(st['pid'])
        cwd = readlink(f'/proc/{st["pid"]}/cwd')
        self.record('alert', 'long_search', st, {'cmd': short_cmd(argv)})
        self.alert('long_search', f'【内存看门狗】搜索进程已运行 {st["age"] / 3600:.1f} 小时（未处理）\n'
                   f'进程：{st["comm"]} PID {st["pid"]}，RSS {gib(st["rss"])}\n命令：{short_cmd(argv)}\n目录：{cwd or "?"}', st)

    def check_big(self, st, memo):
        crossed = [level for level in self.levels if st['rss'] >= level]
        if not crossed or crossed[-1] <= memo.get('alert_level', 0):
            return
        memo['alert_level'] = crossed[-1]
        level = f'{crossed[-1] / GIB:g}'
        cap = self.capture(st, 'big_process', {'level_gib': level}, resample=False)
        path = self.save_capture(cap, st['comm'])
        self.record('alert', 'big_process', st, {'level_gib': level, 'capture': path, 'cmd': cap['cmd']})
        nxt = [f'{lv / GIB:g}' for lv in self.levels if lv > crossed[-1]]
        self.alert('big_process', f'【内存看门狗】进程内存超过 {level} GiB 告警线（未处理，只记录现场）\n'
                   + self.describe(st, cap, path) + (f'\n超过 {nxt[0]} GiB 时再次提醒。' if nxt else ''), st,
                   cap['task_dir'])

    def check_container(self, cg, procs):
        ratio = cg_ratio(cg)
        if ratio is None:
            return
        if ratio < self.cfg['container_rearm_ratio']:
            self.container_armed = True
        if ratio < self.cfg['container_alert_ratio'] or not self.container_armed:
            return
        self.container_armed = False
        top = sorted(procs, key=lambda p: -p['rss'])[:10]
        cap = {'schema': 1, 'time': now_iso(), 'rule': 'container', 'container': cg,
               'pressure': {k: (read_text(f'/proc/pressure/{k}', 512) or '').strip() for k in ('memory', 'io', 'cpu')},
               'top': [{k: p.get(k) for k in ('pid', 'comm', 'ppid', 'state', 'rss', 'threads', 'age')} for p in top]}
        path = self.save_capture(cap, 'all')
        self.record('alert', 'container', None, {'ratio': round(ratio, 4), 'capture': path})
        lines = [f'{p["comm"]} PID {p["pid"]} {gib(p["rss"])}' for p in top[:5]]
        self.alert('container', f'【内存看门狗】容器匿名内存已达 {ratio:.0%}（{gib(cg["anon"])} / {gib(cg["limit"])}）\n'
                   f'占用最多：' + '；'.join(lines) + f'\n现场：{path}')

    def _sample_proc_io_rates(self, procs, now):
        """Compute per-process ``syscr + syscw`` ops/s since last sample without blocking."""
        rates = {}
        for st in procs:
            if self.only is not None and st['comm'] not in self.only:
                continue
            io_kv = parse_kv(read_text(f'/proc/{st["pid"]}/io', 1024))
            if not io_kv:
                continue
            ops = int(io_kv.get('syscr') or 0) + int(io_kv.get('syscw') or 0)
            key = (st['pid'], st['starttime'])
            prev = self.io_prev.get(key)
            self.io_prev[key] = (now, ops)
            if prev is not None and now > prev[0]:
                rates[st['pid']] = max(0.0, (ops - prev[1]) / (now - prev[0]))
        return rates

    def analyze_disk_culprits(self, procs, now, level='red'):
        """Group live user processes by ``pgrp``, filter to real pressure candidates, and attribute within a time budget. On a
        red light /proc alone is read: the tasks' files are on the disk that does not answer."""
        rates = self._sample_proc_io_rates(procs, now)
        by_pgrp = {}
        for st in procs:
            if st['pgrp'] > 1 and st['pgrp'] != self.own_pgrp:
                by_pgrp.setdefault(st['pgrp'], []).append(st)
        mount_root = self.disk_probe_mount[0] if self.disk_probe_mount else None
        prelim = []
        for pgrp, members in by_pgrp.items():
            if self.only is not None and not any(st['comm'] in self.only for st in members):
                continue
            d_count = 0
            disk_d_count = 0
            wchans = collections.Counter()
            io_ops = 0.0
            search_count = 0
            on_mount = False
            for st in members:
                if st['comm'] in self.search:
                    search_count += 1
                io_ops += rates.get(st['pid'], 0.0)
                if st['state'] == 'D':
                    d_count += 1
                    wc = (read_text(f'/proc/{st["pid"]}/wchan', 128) or '').strip()
                    if wc:
                        wchans[wc] += 1
                    if is_disk_wchan(wc):
                        disk_d_count += 1
                if mount_root and not on_mount:
                    cwd = readlink(f'/proc/{st["pid"]}/cwd') or ''
                    if cwd == mount_root or cwd.startswith(mount_root.rstrip('/') + '/'):
                        on_mount = True
            has_pressure = d_count >= 1 or io_ops >= self.disk_high_io_ops
            if not (has_pressure or (search_count > 0 and on_mount)):
                continue
            prelim.append((pgrp, members, d_count, disk_d_count, wchans, io_ops, search_count, on_mount, has_pressure))
        prelim.sort(key=lambda r: (-r[3], -r[2], -r[5], -r[6], -len(r[1])))
        attr_deadline = time.monotonic() + self.disk_attribution_budget
        candidates = []
        for pgrp, members, d_count, disk_d_count, wchans, io_ops, search_count, on_mount, has_pressure in prelim:
            if time.monotonic() < attr_deadline:
                attr = self.attribute_pgrp(pgrp, members, deadline=attr_deadline, read_files=level != 'red')
            else:
                attr = self.attribution(pgrp)
            spared = self.is_pgrp_protected(pgrp, members)
            protected = spared == 'whitelist'
            hold = 'unreadable' if spared == 'unreadable' else ''
            throttle_eligible = (not protected) and (not hold) and (
                d_count >= self.disk_throttle_min_d
                or (search_count >= 1 and has_pressure)
            )
            top_st = max(members, key=lambda s: (s['state'] == 'D', rates.get(s['pid'], 0.0), s['rss']))
            argv = self.cmdline(top_st['pid'], top_st)
            candidates.append({
                'pgrp': pgrp,
                'count': len(members),
                'member_keys': {(st['pid'], st['starttime']) for st in members},
                'd_count': d_count,
                'disk_d_count': disk_d_count,
                'top_wchans': wchans.most_common(3),
                'io_ops_per_s': round(io_ops, 1),
                'search_count': search_count,
                'on_mount': on_mount,
                'protected': protected,
                'throttle_eligible': throttle_eligible,
                'hold': hold,
                'attribution': attr,
                'sample_comm': top_st['comm'],
                'sample_pid': top_st['pid'],
                'sample_cmd': short_cmd(argv, 240) if argv is not None else '?',
            })
        candidates.sort(key=lambda c: (c['protected'], -c['disk_d_count'], -c['d_count'], -c['io_ops_per_s'], -c['count']))
        return candidates

    def check_shared_disk(self, procs, now=None):
        """Poll the 5 s shared-disk latency probe; alert on yellow/red, pulse-throttle culprits on red, auto-recover."""
        if self.disk_probe is None:
            return
        now = time.monotonic() if now is None else float(now)
        latency_ms, in_flight = self.disk_probe.poll(now=now)
        if latency_ms is None:
            return
        self.disk_last_ms = latency_ms
        yellow_ms = float(self.cfg.get('disk_yellow_ms') or 20.0)
        yellow_hold = float(self.cfg.get('disk_yellow_hold_seconds') or 30.0)
        red_ms = float(self.cfg.get('disk_red_ms') or 50.0)
        red_hold = float(self.cfg.get('disk_red_hold_seconds') or 10.0)
        recover_ms = float(self.cfg.get('disk_recover_ms') or 5.0)
        recover_hold = float(self.cfg.get('disk_recover_hold_seconds') or 60.0)
        cooldown = float(self.cfg.get('disk_alert_cooldown_seconds') or 180.0)

        if latency_ms > red_ms:
            if self.disk_red_since is None:
                self.disk_red_since = now
            if self.disk_yellow_since is None:
                self.disk_yellow_since = now
            self.disk_recover_since = None
        elif latency_ms > yellow_ms:
            if self.disk_yellow_since is None:
                self.disk_yellow_since = now
            self.disk_red_since = None
            self.disk_recover_since = None
        else:
            self.disk_yellow_since = None
            self.disk_red_since = None
            if latency_ms < recover_ms:
                if self.disk_recover_since is None:
                    self.disk_recover_since = now
            else:
                self.disk_recover_since = None

        # Auto-release all active throttles once latency stays below 5 ms for 60 s continuously.
        if (self.disk_recover_since is not None
                and now - self.disk_recover_since >= recover_hold
                and (self.disk_state != 'normal' or self.throttler.active_pgrps())):
            released = self.throttler.release_all()
            prev_state = self.disk_state
            self.disk_state = 'normal'
            self.record('recover', 'disk_slow', None, {
                'prev_state': prev_state,
                'latency_ms': latency_ms,
                'released_pgrps': [item['pgrp'] for item in released],
                'released_labels': [item['label'] for item in released],
            })
            if released:
                labels = '、'.join(item['label'] for item in released[:5])
                if len(released) > 5:
                    labels += f' 等共 {len(released)} 个进程组'
                self.alert(
                    'disk_recovered',
                    f'【共享盘看门狗】共享盘延迟已回落至 {latency_ms:.1f} ms（持续 {int(recover_hold)} 秒 < {recover_ms:g} ms），'
                    f'已自动解除脉冲限速并恢复全速。\n已恢复进程组：{labels}',
                )
            return

        red_due = self.disk_red_since is not None and (now - self.disk_red_since >= red_hold)
        yellow_due = self.disk_yellow_since is not None and (now - self.disk_yellow_since >= yellow_hold)
        if not red_due and not yellow_due:
            return

        level = 'red' if red_due else 'yellow'
        culprits = self.analyze_disk_culprits(procs, now, level)
        engaged = []
        if level == 'red' and self.cfg.get('disk_throttle_enabled', True):
            for item in culprits:
                if item['throttle_eligible']:
                    if self.throttler.engage(
                        item['pgrp'],
                        item['member_keys'],
                        item['attribution']['label'],
                    ):
                        engaged.append(item)

        state_escalated = (level == 'red' and self.disk_state != 'red') or (level == 'yellow' and self.disk_state == 'normal')
        self.disk_state = level
        if not (state_escalated or engaged or (now - self.disk_last_alert >= cooldown)):
            return
        self.disk_last_alert = now

        probe_stats = self.disk_probe.summary()
        top_task_dir = next((c['attribution']['task_dir'] for c in culprits if c['attribution'].get('task_dir')), None)
        serial_culprits = [{k: v for k, v in c.items() if k != 'member_keys'} for c in culprits[:8]]
        cap = {
            'schema': 1, 'time': now_iso(), 'host': socket.gethostname(), 'rule': 'disk_slow',
            'level': level, 'latency_ms': latency_ms, 'in_flight': in_flight,
            'probe': probe_stats, 'probe_path': str(self.disk_probe.path),
            'throttled_pgrps': [c['pgrp'] for c in engaged],
            'active_throttles': sorted(self.throttler.active_pgrps()),
            'culprits': serial_culprits,
        }
        path = self.save_capture(cap, f'disk-{level}')
        self.record('throttle' if engaged else 'alert', 'disk_slow', None, {
            'level': level, 'latency_ms': latency_ms, 'in_flight': in_flight,
            'culprit_count': len(culprits), 'throttled_pgrps': [c['pgrp'] for c in engaged],
            'capture': path,
        })
        if level == 'red':
            stop_ms = int(round(self.throttler.stop_seconds * 1000))
            run_ms = int(round(self.throttler.run_seconds * 1000))
            if engaged:
                title = (f'【共享盘看门狗】红灯：共享盘延迟持续超 {red_ms:g} ms（当前 {latency_ms:.1f} ms），'
                         f'已自动对元凶进程组启用温和脉冲限速（SIGSTOP {stop_ms} ms / SIGCONT {run_ms} ms，不杀进程）')
            else:
                title = f'【共享盘看门狗】红灯：共享盘延迟持续超 {red_ms:g} ms（当前 {latency_ms:.1f} ms）'
        else:
            title = (f'【共享盘看门狗】黄灯：共享盘延迟超 {yellow_ms:g} ms 已持续 {int(yellow_hold)} 秒'
                     f'（当前 {latency_ms:.1f} ms，仅点名告警未限速）')
        lines = [title]
        if probe_stats.get('p95_ms') is not None:
            lines.append(
                f'探针：{self.disk_probe.path}，近 {probe_stats["samples"]} 次 '
                f'P50 {probe_stats["p50_ms"]:.1f} ms / P95 {probe_stats["p95_ms"]:.1f} ms'
            )
        if culprits:
            active_now = self.throttler.active_pgrps()
            for c in culprits[:5]:
                wchan_txt = ', '.join(f'{w}×{n}' for w, n in c['top_wchans']) if c['top_wchans'] else '无'
                if c['pgrp'] in active_now:
                    tag = '【已限速】'
                else:
                    tag = '【白名单保护】' if c['protected'] else HOLD_TAGS.get(c['hold'], '')
                lines.append(
                    f'- {tag}{c["attribution"]["label"]}（pgid={c["pgrp"]}，{c["count"]} 进程，'
                    f'D 状态 {c["d_count"]} 个 [{wchan_txt}]，I/O {c["io_ops_per_s"]:.0f} ops/s）：{c["sample_cmd"]}'
                )
            if len(culprits) > 5:
                lines.append(f'- 另有 {len(culprits) - 5} 个高 I/O 进程组未展开，详见现场文件。')
        else:
            lines.append('暂未扫到显著 D 状态或高 I/O 本机进程组（可能是共享盘上游拥塞或他机负载）。')
        if engaged:
            lines.append(f'延迟回落至 {recover_ms:g} ms 以下持续 {int(recover_hold)} 秒后将自动解除限速恢复全速。')
        lines.append(f'现场：{path}')
        self.alert('disk_throttle' if engaged else 'disk_slow', '\n'.join(lines), None, top_task_dir)

    def maintain_rg(self):
        rc = self.cfg['rg_guard']
        if not rc.get('enabled'):
            self.rg['state'] = 'disabled'
            return
        now = time.monotonic()
        if now - self.rg['checked'] < rc['check_seconds']:
            return
        self.rg['checked'] = now
        target = Path(rc['target'])
        state = rg_state(target)
        self.rg['state'] = state
        if state == 'wrapped_missing_real' and not self.rg['broken_alerted']:
            self.rg['broken_alerted'] = True
            self.record('rg_guard', 'broken', None, {'target': str(target)})
            self.alert('rg_guard', f'【内存看门狗】rg 包装找不到原始程序，rg 当前不可用：{target}\n'
                       f'修复：重新安装 @openai/codex，看门狗会自动补装包装。')
        if state == 'wrapped' and read_text(target, 8192) != wrapper_text(target.parent / '.real' / 'rg', rc['as_mib']):
            result = rg_install(target, rc['as_mib'])
            self.record('rg_guard', 'update', None, {'target': str(target), **result})
            return
        if state != 'elf' or not settled(target, rc['settle_seconds']):
            return
        hist, t = self.rg['reinstalls'], time.time()
        while hist and t - hist[0] > 3600:
            hist.popleft()
        if len(hist) >= rc['max_reinstalls_per_hour']:
            self.rg['state'] = 'elf_reinstall_limited'
            return
        hist.append(t)
        self.rg['broken_alerted'] = False
        result = rg_install(target, rc['as_mib'])
        self.rg['state'] = rg_state(target)
        self.record('rg_guard', 'install', None, {'target': str(target), **result})

    def heartbeat(self, fd):
        hb = {'time': now_iso(), 'pid': os.getpid(), 'scans': self.scans, 'last_scan': self.last_scan,
              'counters': dict(self.counters), 'recent': list(self.events)[-8:], 'rg_guard': self.rg['state'],
              'writer': dict(self.writer.stats), 'kill_enabled': self.cfg['kill_enabled'],
              'thresholds_mib': {'search_kill': self.kill_mib, 'alert_levels': [lv // MIB for lv in self.levels]},
              'disk_probe': ({'state': self.disk_state, 'last_ms': self.disk_last_ms,
                              'throttled_pgrps': sorted(self.throttler.active_pgrps()),
                              **self.disk_probe.summary()} if self.disk_probe is not None else None),
              'errors': self.errors, 'last_error': self.last_error}
        if fd is not None:
            try:
                os.write(fd, (json.dumps(hb, ensure_ascii=False, default=str) + '\n').encode())
            except (BlockingIOError, BrokenPipeError):
                pass
        if time.monotonic() - self.last_status_write >= 30:
            self.last_status_write = time.monotonic()
            self.writer.put('status', 'status.json', hb)
        return hb

    def fail(self, exc):
        self.errors += 1
        self.last_error = f'{now_iso()} {type(exc).__name__}: {exc}'[:400]
        self.writer.put('line', 'events.jsonl', {'time': now_iso(), 'kind': 'error', 'error': self.last_error})


def run_dir_of(argv):
    if argv and '--run-dir' in argv[:-1]:
        return os.path.basename(argv[argv.index('--run-dir') + 1].rstrip('/'))
    return None


def wait_gone(pid, starttime, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        st = proc_stat(pid)
        if not st or st['starttime'] != starttime or st['state'] == 'Z':
            return True
        time.sleep(0.1)
    return False


def pipe_readers(targets, procs):
    """Map each pipe target to the PIDs holding it open for reading."""
    found = {}
    for st in procs:
        pid = st['pid']
        try:
            names = os.listdir(f'/proc/{pid}/fd')
        except OSError:
            continue
        for n in names:
            link = readlink(f'/proc/{pid}/fd/{n}')
            if link in targets:
                flags = parse_fdinfo(read_text(f'/proc/{pid}/fdinfo/{n}', 512)).get('flags')
                if flags is None or flags & os.O_ACCMODE != os.O_WRONLY:
                    found.setdefault(link, set()).add(pid)
    return found


# ---------- config, control socket, supervisor ----------

def load_config(path):
    raw = json.loads(Path(path).read_text())
    if raw.get('owner') != OWNER:
        raise SystemExit(f'{path}: owner is {raw.get("owner")!r}, expected {OWNER}')
    cfg = json.loads(json.dumps(DEFAULTS))
    for k, v in raw.items():
        if isinstance(v, dict) and isinstance(cfg.get(k), dict):
            cfg[k].update(v)
        else:
            cfg[k] = v
    return cfg


def socket_name(config_path):
    digest = hashlib.sha1(str(Path(config_path).absolute()).encode()).hexdigest()[:12]
    return f'\0memory-guard-{os.getuid()}-{digest}'


def query(config_path, request=b'status', timeout=5):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        s.connect(socket_name(config_path))
        s.sendall(request + b'\n')
        chunks = []
        while True:
            b = s.recv(65536)
            if not b:
                break
            chunks.append(b)
    except OSError:
        return None
    finally:
        s.close()
    return json.loads(b''.join(chunks) or b'null')


def limit_self(as_mib):
    # Soft limit only: the supervisor's children must stay free to pick their own cap.
    _, hard = resource.getrlimit(resource.RLIMIT_AS)
    soft = as_mib * MIB if hard == resource.RLIM_INFINITY else min(as_mib * MIB, hard)
    try:
        resource.setrlimit(resource.RLIMIT_AS, (soft, hard))
    except (ValueError, OSError):
        pass


def set_pdeathsig():
    import ctypes
    ctypes.CDLL(None, use_errno=True).prctl(1, int(signal.SIGTERM), 0, 0, 0)  # PR_SET_PDEATHSIG


def serve(sock, state):
    while True:
        try:
            conn, _ = sock.accept()
        except OSError:
            return
        with conn:
            try:
                conn.settimeout(3)
                _, uid, _ = struct.unpack('3i', conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                                struct.calcsize('3i')))
                if uid != os.getuid():
                    continue
                req = conn.recv(64).strip()
                if req == b'stop':
                    state['stopping'] = True
                    reply = {'ok': True, 'stopping': True}
                else:
                    reply = {k: v for k, v in state.items() if k != 'beat_mono'}
                    reply['heartbeat_age_s'] = round(time.monotonic() - state['beat_mono'], 1)
                conn.sendall(json.dumps(reply, ensure_ascii=False, default=str).encode())
            except OSError:
                pass


def cmd_daemon(args):
    cfg = load_config(args.config)
    if not cfg.get('enabled'):
        return 0
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.bind(socket_name(args.config))
    except OSError:
        return 0  # another supervisor for this config already runs in this container
    sock.listen(4)
    limit_self(256)
    me = Path(__file__).resolve()
    state = {'owner': OWNER, 'pid': os.getpid(), 'started_at': now_iso(), 'config': str(args.config),
             'version': hashlib.sha256(me.read_bytes()).hexdigest()[:16], 'worker': None, 'restarts': 0,
             'stalls': 0, 'stopping': False, 'heartbeat': None, 'beat_mono': time.monotonic()}
    threading.Thread(target=serve, args=(sock, state), name='control', daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: state.update(stopping=True))
    env = dict(os.environ, MALLOC_ARENA_MAX='2')
    backoff = 5
    while not state['stopping']:
        started = time.monotonic()
        p = subprocess.Popen([sys.executable, '-B', str(me), 'run', '--config', str(args.config),
                              '--parent-pid', str(os.getpid())],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             close_fds=True, env=env)
        state['worker'] = {'pid': p.pid, 'started_at': now_iso()}
        state['beat_mono'] = time.monotonic()
        buf = b''
        while not state['stopping']:
            ready, _, _ = select.select([p.stdout], [], [], 5)
            if ready:
                chunk = os.read(p.stdout.fileno(), 65536)
                if not chunk:
                    break
                buf += chunk
                *lines, buf = buf.split(b'\n')
                for line in reversed(lines):
                    try:
                        state['heartbeat'] = json.loads(line)
                        state['beat_mono'] = time.monotonic()
                        break
                    except ValueError:
                        continue
            if p.poll() is not None:
                break
            if time.monotonic() - state['beat_mono'] > 90:
                state['stalls'] += 1
                p.kill()
                break
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(10)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        p.stdout.close()
        if state['stopping']:
            break
        state['restarts'] += 1
        backoff = 5 if time.monotonic() - started > 60 else min(backoff * 2, 300)
        deadline = time.monotonic() + backoff
        while time.monotonic() < deadline and not state['stopping']:
            time.sleep(1)
    sock.close()
    return 0


def cmd_run(args):
    cfg = load_config(args.config)
    if args.parent_pid:
        set_pdeathsig()
        if os.getppid() != args.parent_pid:
            return 1
    limit_self(cfg['self_as_mib'])
    threading.stack_size(1 << 20)
    guard = Guard(cfg)
    stop = threading.Event()
    for s in (signal.SIGTERM, signal.SIGINT):
        signal.signal(s, lambda *_: stop.set())
    fd = None
    if args.parent_pid:
        fd = sys.stdout.fileno()
        os.set_blocking(fd, False)
    guard.record('worker', 'start', None, {'version': hashlib.sha256(Path(__file__).read_bytes()).hexdigest()[:16],
                                           'search_kill_mib': guard.kill_mib, 'kill_enabled': cfg['kill_enabled'],
                                           'alert_levels_mib': [lv // MIB for lv in guard.levels]})
    end = time.monotonic() + args.duration if args.duration else None
    hb = None
    try:
        while not stop.is_set():
            t0 = time.monotonic()
            for step in (guard.scan, guard.maintain_rg):
                try:
                    step()
                except Exception as e:
                    guard.fail(e)
            hb = guard.heartbeat(fd)
            if end is not None and time.monotonic() >= end:
                break
            stop.wait(max(0.2, cfg['interval_seconds'] - (time.monotonic() - t0)))
    finally:
        guard.record('worker', 'stop', None, {})
        guard.shutdown()
    if fd is None:
        print(json.dumps(hb, ensure_ascii=False, default=str))
    return 0


# ---------- installation ----------

def codex_rg():
    """Codex's vendored rg, first on PATH in Codex's sessions and the Bridge's (an npm install of @openai/codex),
    found from the codex on PATH; None without one."""
    codex = shutil.which('codex')
    if not codex:
        return None
    package = Path(codex).resolve().parents[1]  # <prefix>/lib/node_modules/@openai/codex/bin/codex.js
    found = sorted(package.glob('node_modules/@openai/codex-*/vendor/*/codex-path/rg'))
    return found[0] if found else None


def atomic_write(path, data, mode):
    path = Path(path)
    if path.exists() and OWNER.encode() not in path.read_bytes():
        raise SystemExit(f'refusing to overwrite {path}: not installed by {OWNER}')
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f'.{path.name}.{os.getpid()}.tmp'
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def stop_daemon(timeout=30):
    if query(CONFIG) is None:
        return False
    query(CONFIG, b'stop')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if query(CONFIG, timeout=2) is None:
            return True
        time.sleep(1)
    raise SystemExit('daemon did not stop in time')


def spawn_daemon(python=None):
    """Start the installed copy's supervisor in a session of its own: it outlives whoever started it. Without a
    task's marker: started from a task's shell, it would be counted among what that task left running."""
    strip = set(TASK_DIR_ENVS) | set(OWNER_ENVS)
    env = {k: v for k, v in os.environ.items() if k not in strip}
    return subprocess.Popen([python or sys.executable, '-B', str(INSTALLED), 'daemon', '--config', str(CONFIG)],
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            start_new_session=True, close_fds=True, env=env)


def start_daemon():
    spawn_daemon()
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        st = query(CONFIG, timeout=2)
        if st and st.get('heartbeat'):
            return st
        time.sleep(1)
    return query(CONFIG)


_ensured = {'checked': -1e9, 'started': -1e9, 'child': None}


def ensure(check_every=30, start_every=60):
    """What the Manager calls on each pass (service/manager.py): every ``check_every`` seconds, start the installed
    watchdog when it is enabled and not running, at most once every ``start_every`` seconds. 'running', 'started',
    'disabled', 'not_installed' or 'waiting'."""
    now = time.monotonic()
    if now - _ensured['checked'] < check_every:
        return 'waiting'
    _ensured['checked'] = now
    if _ensured['child'] is not None and _ensured['child'].poll() is not None:
        _ensured['child'] = None  # Reaped: one that found another supervisor running exits at once.
    if not INSTALLED.exists() or not CONFIG.exists():
        return 'not_installed'
    if query(CONFIG, timeout=2) is not None:
        return 'running'
    try:
        cfg = json.loads(CONFIG.read_text())
    except (OSError, ValueError):
        return 'not_installed'
    if cfg.get('owner') != OWNER or not cfg.get('enabled'):
        return 'disabled'
    if now - _ensured['started'] < start_every:
        return 'waiting'
    _ensured['started'] = now
    _ensured['child'] = spawn_daemon()
    return 'started'


def cmd_enable(args):
    cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {'owner': OWNER}
    if cfg.get('owner') != OWNER:
        raise SystemExit(f'{CONFIG} belongs to {cfg.get("owner")!r}')
    data_dir = Path(args.data_dir or cfg.get('data_dir') or args.default_data_dir or '')
    if not data_dir.is_absolute():
        raise SystemExit('--data-dir must be an absolute path')
    data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not os.access(data_dir, os.W_OK):
        raise SystemExit(f'{data_dir} is not writable')
    cfg.update(enabled=True, data_dir=str(data_dir), data_mount=mount_of(data_dir))
    if args.kill is not None:
        cfg['kill_enabled'] = args.kill == 'on'
    if args.search_kill_mib is not None:
        cfg['search_kill_mib'] = args.search_kill_mib or None
    if args.alert_levels_mib is not None:
        cfg['alert_levels_mib'] = [int(v) for v in args.alert_levels_mib.split(',') if v.strip()] or None
    if args.rg_guard is not None:
        rg = cfg.setdefault('rg_guard', {})
        rg['enabled'] = args.rg_guard == 'on'
        if rg['enabled'] and not rg.get('target'):
            target = codex_rg()
            if target is None:
                raise SystemExit('--rg-guard on: no Codex vendored rg found from the codex on PATH')
            rg['target'] = str(target)
    # Merge newly added built-in targets/protections into existing configs (outside test only_comms isolation).
    if cfg.get('only_comms') is None:
        for key, builtin in (('search_names', SEARCH_NAMES),
                             ('group_protected_cmd_patterns', GROUP_PROTECTED_CMD_PATTERNS)):
            if isinstance(cfg.get(key), list):
                cfg[key] = list(dict.fromkeys([*cfg[key], *builtin]))
    # Write every effective setting so the thresholds are visible in the config file.
    full = json.loads(json.dumps(DEFAULTS))
    for k, v in cfg.items():
        if isinstance(v, dict) and isinstance(full.get(k), dict):
            full[k].update(v)
        else:
            full[k] = v
    plan = {'install': [str(INSTALLED), str(CONFIG)], 'config': full}
    if args.dry_run:
        print(json.dumps(plan, ensure_ascii=False, indent=1))
        return 0
    if full.get('disk_probe_enabled', True):
        probe_target = full.get('disk_probe_path')
        if not probe_target:
            dm = full.get('data_mount')
            if isinstance(dm, (list, tuple)) and len(dm) >= 2 and is_network_fstype(dm[1]):
                probe_target = str(data_dir / '.disk-probe')
        if probe_target:
            try:
                _ensure_disk_probe_file(probe_target, create_parent=True)
            except OSError as exc:
                sys.stderr.write(f'warning: could not initialize disk probe {probe_target}: {exc}\n')
    source = Path(__file__).resolve().read_bytes()
    stop_daemon()
    atomic_write(INSTALLED, source, 0o644)
    atomic_write(CONFIG, json.dumps(full, ensure_ascii=False, indent=1) + '\n', 0o600)
    print(json.dumps({'installed': plan['install'], 'daemon': start_daemon()}, ensure_ascii=False, indent=1,
                     default=str))
    return 0


def cmd_disable(args):
    cfg = json.loads(CONFIG.read_text())
    if cfg.get('owner') != OWNER:
        raise SystemExit(f'{CONFIG} belongs to {cfg.get("owner")!r}')
    cfg['enabled'] = False
    atomic_write(CONFIG, json.dumps(cfg, ensure_ascii=False, indent=1) + '\n', 0o600)
    print(json.dumps({'disabled': True, 'stopped': stop_daemon()}))
    return 0


def cmd_uninstall(args):
    stopped = stop_daemon() if CONFIG.exists() else False
    removed = []
    for path in (INSTALLED, CONFIG):
        if path.exists() and OWNER.encode() in path.read_bytes():
            path.unlink()
            removed.append(str(path))
    # The rg wrapper needs nothing of this tool; `rg-guard uninstall` puts Codex's binary back.
    print(json.dumps({'stopped': stopped, 'removed': removed}))
    return 0


def rg_target(config_path=CONFIG):
    try:
        target = load_config(config_path)['rg_guard'].get('target')
    except (OSError, ValueError, SystemExit):
        target = None
    return Path(target) if target else codex_rg()


def cmd_status(args):
    target = args.config or CONFIG
    live = query(target)
    files = {str(p): p.exists() for p in (INSTALLED, CONFIG)}
    rg = rg_target(target)
    print(json.dumps({'running': live is not None, 'daemon': live, 'files': files,
                      'rg_guard': {'target': str(rg) if rg else None, 'state': rg_state(rg) if rg else 'missing'}},
                     ensure_ascii=False, indent=1, default=str))
    return 0


def cmd_rg_guard(args):
    target = Path(args.target) if args.target else rg_target()
    if target is None:
        raise SystemExit('no rg to guard: give --target (no Codex vendored rg found from the codex on PATH)')
    if args.action == 'status':
        out = {'target': str(target), 'state': rg_state(target)}
    elif args.action == 'install':
        out = rg_install(target, args.as_mib)
    else:
        out = rg_uninstall(target)
    print(json.dumps(out, ensure_ascii=False))
    return 0


def main(argv=None, default_data_dir=None):
    """``default_data_dir``: where ``enable`` puts the data without --data-dir (bin/covey_memguard.py passes
    <service root>/memory-guard)."""
    ap = argparse.ArgumentParser(prog='covey_memguard.py', description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('status')
    p.add_argument('--config')
    p = sub.add_parser('enable')
    p.add_argument('--data-dir')
    p.add_argument('--kill', choices=['on', 'off'], help='end runaway search tools (off: capture and alert only)')
    p.add_argument('--rg-guard', choices=['on', 'off'], help="wrap Codex's vendored rg with an address-space cap")
    p.add_argument('--search-kill-mib', type=int, help='0: a share of the container limit (the default)')
    p.add_argument('--alert-levels-mib', help='comma-separated; empty: shares of the container limit')
    p.add_argument('--dry-run', action='store_true')
    sub.add_parser('disable')
    sub.add_parser('uninstall')
    p = sub.add_parser('daemon')
    p.add_argument('--config', required=True)
    p = sub.add_parser('run')
    p.add_argument('--config', required=True)
    p.add_argument('--parent-pid', type=int, default=0)
    p.add_argument('--duration', type=float, default=0, help='seconds; 0 runs until signalled')
    p = sub.add_parser('rg-guard')
    p.add_argument('action', choices=['status', 'install', 'uninstall'])
    p.add_argument('--target')
    p.add_argument('--as-mib', type=int, default=DEFAULTS['rg_guard']['as_mib'])
    args = ap.parse_args(argv)
    args.default_data_dir = default_data_dir
    handlers = {'status': cmd_status, 'enable': cmd_enable, 'disable': cmd_disable, 'uninstall': cmd_uninstall,
                'daemon': cmd_daemon, 'run': cmd_run, 'rg-guard': cmd_rg_guard}
    return handlers[args.cmd](args)


if __name__ == '__main__':
    default = None
    if sys.argv[1:2] == ['enable']:
        try:  # From the repository (bin/covey_memguard.py): the data goes under the service root by default.
            from covey.core.paths import service_root
            default = str(service_root() / 'memory-guard')
        except ImportError:
            pass  # The installed copy: its config names the data dir.
    sys.exit(main(default_data_dir=default))
