#!/usr/bin/env python3
"""Read-only layered diagnostics. No messages or state repair; model requests only with --probe-harnesses."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
import subprocess
import sys
import time

from covey.core.process import descendant, is_owned, query, service_key
from covey.core.state import read_json
from covey.service.boot import boot_health, init_identity, manager_health
from covey.feishu.connections import EventStatusUnavailable, event_status_apps
from covey.feishu import sdk as feishu_sdk
from covey.core.paths import service_root
from covey.core import claude_retention
from covey.core import env as cenv
from covey.core import web_sync as core_web_sync
from covey.core.file_lock import LOCK_ROOT_ENV
from covey.core.ignored_env import loosened
from covey.core.switches import shown as switches_set
from covey.service import doctor_baseline, doctor_words, web_selfhost


def hosting_report(receipt, run=subprocess.run, root=None):
    """What the core's own hosting modes (service/install.py, service/launchd.py) look like now; None for any
    other receipt (the PID-1 hook's has a ``config``)."""
    mode = receipt.get('mode')
    if mode == 'manager':
        # Chosen on purpose where nothing can host it: the Manager runs, a reboot stops it.
        return {'status': 'ready', 'mode': mode, 'autostart': False, 'reason': receipt.get('note')}
    if mode == 'cron':
        from covey.service.install import cron_status
        try:
            ok = bool(cron_status(run, root=root).get('registered'))
        except (OSError, subprocess.SubprocessError):
            ok = False
        report = {'status': 'ready' if ok else 'degraded', 'mode': mode, 'registered': ok, 'autostart': 'cron @reboot',
                  'reboot_verified': receipt.get('reboot_verified', False)}
        if not ok:
            report['reason'] = 'the crontab @reboot line is gone; run ./install again (docs/operations.md 服务托管)'
        return report
    if mode == 'launchd':
        from covey.service import launchd
        now = launchd.status(receipt.get('label') or launchd.DEFAULT_LABEL, run=run)
        ok = bool(now.get('registered') and now.get('loaded'))
    elif mode == 'systemd-user':
        from covey.service.install import systemd_status
        now = systemd_status(run)
        ok = bool(now.get('registered') and now.get('enabled') and now.get('active'))
    else:
        return None
    report = {'status': 'ready' if ok else 'degraded', 'mode': mode, 'registered': bool(now.get('registered')),
              'reboot_verified': receipt.get('reboot_verified', False), **{
                  k: v for k, v in now.items() if k in ('loaded', 'running', 'enabled', 'active')}}
    if receipt.get('hint'):
        report['hint'] = receipt['hint']
    if not ok:
        report['reason'] = f'{mode} registration is not loaded or not enabled; install it again (docs/operations.md 服务托管)'
    return report


def boot_report(root):
    """How this deployment comes back after a reboot, from the hosting receipt ``boot-installation.json`` (service/install.py
    or an extension's hosting writes it). A receipt's ``display`` (its own short name for a mode the core does not know)
    rides along for service/doctor_words.py ``boot_row``."""
    receipt = read_json(root / 'boot-installation.json', {})
    report = _boot_report(root, receipt)
    display = receipt.get('display')
    if isinstance(display, str) and display.strip():
        display = display.strip()
        report['display'] = display if len(display) <= 40 else display[:39] + '…'
    return report


def _boot_report(root, receipt):
    path = receipt.get('config')
    if not path:
        hosted = hosting_report(receipt, root=root)
        return hosted or {'status': 'unverified', 'mode': receipt.get('mode', 'not_installed')}
    config = read_json(Path(path), {})
    health = boot_health(path)
    fresh = bool(health and health.get('lag', 999) < config.get('watchdog_seconds', 120))
    active = fresh and health.get('mode') == 'pid1' and health.get('init_identity') == init_identity()
    # A host whose PID 1 loads no hook (the extension's rh2 case) starts the standalone watchdog from a login file
    # the receipt names; a running one is then the hosting itself, not a stopgap until the next restart.
    login = receipt.get('login_hook')
    try:
        by_login = bool(login) and str(path) in Path(login).read_text(errors='replace')
    except OSError:
        by_login = False
    hosted = active or (fresh and by_login and health.get('mode') == 'standalone')
    is_login_mode = receipt.get('mode') == 'login-watchdog'
    registered = config.get('enabled') is True and Path(receipt.get('hook', '')).is_file() and (by_login if is_login_mode else True)
    degraded_reason = (
        'login-watchdog is not running or login hook is missing; open a new shell or run install --mode login-watchdog --activate'
        if is_login_mode
        else 'PID-1 hook takes effect at the next platform restart; standalone watchdog is temporary'
    )
    report = {'status': 'ready' if hosted else 'degraded',
              'registered': registered,
              'active_pid1_hook': active, 'login_hook': login if by_login else None, 'watchdog': health,
              'new_init_since_install': bool(config.get('installed_init_identity')
                                            and config['installed_init_identity'] != init_identity()),
              'reboot_verified': receipt.get('reboot_verified', False),
              'reason': None if hosted else degraded_reason}
    if is_login_mode:
        report['mode'] = 'login-watchdog'
    return report


def event_report(profile):
    try:
        apps = event_status_apps(profile)
    except EventStatusUnavailable as exc:
        return {'status': 'unavailable', 'exit_code': exc.returncode}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {'status': 'unavailable'}
    # Explicit fields only: never echo CLI output, credentials or identities.
    consumers = [c for app in apps for c in app.get('consumers', [])]
    return {'status': 'ready' if len(apps) == 1 and apps[0].get('running') else 'degraded',
            'scope': 'local_event_bus', 'consumers': [
                {k: c.get(k) for k in ('pid', 'event_key', 'received', 'dropped')} for c in consumers],
            'websocket_heartbeat': 'not_exposed_by_cli'}


def probe_report(names=('claude', 'codex'), *, run=False):
    """What the last live probe of each Harness said (core/harness_probe.py), read from its cache; ``run`` makes
    the call now (a real, short model request per Harness that is installed) and refreshes the cache."""
    from covey.core import harness_probe
    probe_directory = harness_probe.probe_directory
    rows = {}
    for name in names:
        if run:
            result = harness_probe.cached_probe(probe_directory(), name, refresh=True)
        else:
            result = harness_probe.read_cache(probe_directory(), name)
        if result:
            rows[name] = {k: result.get(k) for k in ('ok', 'reason', 'detail', 'checked_at')}
            if not result.get('ok'):
                rows[name]['advice'] = harness_probe.advice(result.get('reason'))
    return rows


def devices_row(state_dir):
    """Each device's last self-check (``covey_devices.py check``), read from the service's state directory; asks no
    device. None when devices are off or none is listed, so the report is the same as before then."""
    from covey.service.device_check import devices_report
    report = devices_report(Path(state_dir))
    if not report:
        return None
    if 'error' in report:
        return {'status': 'degraded', 'reason': report['error']}
    rows = {alias: {'title': row['title'], 'status': row['status'], 'check': row['check']} for alias, row in report.items()}
    return {'status': 'ready' if all((row['check'] or {}).get('ok') for row in rows.values()) else 'unverified',
            'devices': rows, 'advice': 'a device that is not passed: covey_devices.py --state-dir <state> check <alias>'}


def ledger_row(state_dir):
    """等用户的账 as the Bridge's last 对账 left it (core/owner_ledger.py summary: its counts, the cards missing from the chat,
    the tries at sending them again and how many went out); None before any 对账, so the report is the same as before.
    Read only, never makes the service degraded."""
    from covey.core import owner_ledger
    record = owner_ledger.read(Path(state_dir))
    return owner_ledger.summary(record) if record else None


def filesystem(path, mountinfo="/proc/self/mountinfo"):
    """The type of the file system ``path`` is on (the longest mount point over it in ``mountinfo``); None when unknown."""
    target, best, kind = os.path.realpath(path), "", None
    try:
        with open(mountinfo, encoding="utf-8", errors="replace") as file:
            for line in file:
                left, _, right = line.partition(" - ")
                fields = left.split()
                if len(fields) < 5 or not right.split():
                    continue
                point = fields[4].replace("\\040", " ")
                if (target == point or target.startswith(point.rstrip("/") + "/")) and len(point) >= len(best):
                    best, kind = point, right.split()[0]
    except OSError:
        return None
    return kind


def locks_row(manifest):
    """Where the service's locks are (docs/runtime-locks.md): its manifest's COVEY_LOCK_ROOT (None: on the files in its
    state directory, flock on that file system) and the file systems of the state directory and of the lock directory,
    which is looked at, never made. Said, never makes the service degraded: what a switch of the lock directory checks."""
    root = cenv.get(LOCK_ROOT_ENV, None, manifest.get('environment') or {})
    row = {'lock_root': root, 'state_fs': filesystem(manifest['state_dir'])}
    if root:
        row['lock_fs'] = filesystem(root)
        try:
            info = os.stat(root, follow_symlinks=False)
        except FileNotFoundError:
            row['lock_dir'] = 'missing'  # Made by the first lock.
        except OSError as exc:
            row['lock_dir'] = f'unreadable: {exc}'
        else:
            private = stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid() and stat.S_IMODE(info.st_mode) == 0o700
            row['lock_dir'] = 'private' if private else 'not private: an owner-only (0700) directory of this user is needed'
    return row


def agy_row(manifest):
    """Antigravity 多账号 (backends/agy/accounts.py): how many accounts are on, or why the file cannot be used; None when it is not
    set up, so the report is the same as before. Never makes the service degraded. (An agy-as to install again is in
    ``todo_row``.)"""
    from covey.backends.agy import accounts
    environment = {**os.environ, **(manifest.get('environment') or {})}
    try:
        found, error = accounts.load(environment), ''
    except ValueError as exc:
        found, error = [], str(exc)
    if not (found or error):
        return None
    return {'accounts': len(found), 'error': error[:200]}


def agy_tools_row(state_dir):
    """Recent Antigravity turns where Bridge MCP tools were dropped by budget trimming; None when clean."""
    from covey.core import agy_tools
    try:
        items = agy_tools.active_left_out(state_dir)
    except (OSError, ValueError, TypeError):
        return None
    return {'items': items} if items else None


def project_memory_row(state_dir, *, now=None):
    """Read-only project memory waterline diagnostics (core/project_memory.py ``diagnose_waterline``); None when clean.
    Never modifies memory files and never makes the service degraded."""
    from covey.core import project_memory
    try:
        found = project_memory.diagnose_waterline(state_dir, now=now)
    except (OSError, ValueError, TypeError):
        return None
    return found if found.get('flagged_count') else None


def agy_custom_row(manifest):
    """Antigravity's custom agents on this machine (backends/agy/custom_agents.py ``found``: the service's HOME's
    ``~/.gemini/config``, and the workspace roots of its workdir and of each repository of the repo map on this machine), and
    an agy command in harnesses.json (``--agy-cmd``) that picks one with ``--agent``: agy bills their requests at four times
    the quota of its default agent. None without the agy Harness or with none found, so the report is the same as before.
    Said, never makes the service degraded."""
    try:
        if not harness_enabled(manifest, 'agy'):
            return None
        from covey.backends.agy import custom_agents
        from covey.core import repomap
        environment = {**os.environ, **(manifest.get('environment') or {})}
        home = str(environment.get('HOME') or '').strip() or str(Path.home())
        repos = [repo.path for repo in repomap.read(manifest['state_dir']) if not repo.device and Path(repo.path).is_absolute()]
        rows = custom_agents.found(home, [manifest.get('workdir'), *repos])
        command = agy_command(manifest)
        if command is not None and custom_agents.names_agent(command):
            rows.insert(0, {'path': str(harness_config_path(manifest)), 'agents': [], 'kind': 'command'})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None  # a check that cannot be made is left out
    return {'found': [custom_agents.said(row) for row in rows], 'advice': custom_agents.ADVICE} if rows else None


def agy_command(manifest):
    """The words of the agy command harnesses.json gives the service ``manifest`` (``--agy-cmd`` of the agy Harness's args); None
    when it gives none (the Harness runs ``agy``). ValueError for one shlex cannot split."""
    config = read_json(harness_config_path(manifest), {})
    args = [str(arg) for arg in ((((config.get('harnesses') if isinstance(config, dict) else None) or {}).get('agy')
                                  or {}).get('args') or ())]
    return shlex.split(args[args.index('--agy-cmd') + 1]) if '--agy-cmd' in args[:-1] else None


def agy_baseline_row(manifest):
    """What the service's HOME has of agy's user configuration that keeps it saying how it goes (service/doctor_baseline.py
    ``agy_baseline``: a rule of 中途汇报 in GEMINI.md, a PreInvocation nudge hook whose script is an absolute path that is
    there). None without the agy Harness on or without its program on the service's PATH, so the report is the same as before.
    Read only (the files are the user's), said, never makes the service degraded."""
    try:
        if not harness_enabled(manifest, 'agy'):
            return None
        environment = {**os.environ, **(manifest.get('environment') or {})}
        program = (agy_command(manifest) or ['agy'])[0]
        if not (os.path.isfile(program) if os.path.isabs(program) else shutil.which(program, path=environment.get('PATH'))):
            return None
        home = str(environment.get('HOME') or '').strip() or str(Path.home())
        return doctor_baseline.agy_baseline(home)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
        return None  # a check that cannot be made is left out


def data_home_of(manifest, root):
    """The data home of the service ``manifest`` of the service root ``root``: its COVEY_DATA_HOME, else the folder the root is
    the bridge-services of, else this process's data home."""
    override = str(cenv.get('COVEY_DATA_HOME', '', manifest.get('environment') or {}) or '').strip()
    if override:
        return Path(override).expanduser()
    if Path(root).name == 'bridge-services':
        return Path(root).parent
    from covey.core.paths import data_home
    return data_home()


def upgrade_row(manifest, root):
    """The release the service ``manifest`` runs, how far its last check found it behind (and whether that check is older than
    the release) and how its daily automatic upgrade went (service/doctor_baseline.py ``upgrade_row``); None without an upgrade
    record, so the report is the same as before. Read from the state directory only: nothing is fetched. Said, never degraded."""
    try:
        release = doctor_baseline.release_of(manifest.get('command'), data_home_of(manifest, root))
        return doctor_baseline.upgrade_row(manifest['state_dir'], release, manifest.get('environment') or {})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def instances_row(root, manifests, now=None):
    """What the bots of the service root ``root`` (their ``manifests``) do to each other (service/doctor_baseline.py
    ``instances``: a shared state directory; in a data home of several bots, one without an upgrade.json of its own, more than
    one with COVEY_AUTO_UPGRADE, one unused for long); None for nothing, so the report is the same as before. Said, never
    degraded."""
    try:
        bots = [{'id': str(manifest.get('id') or ''), 'state': str(manifest['state_dir']), 'home': data_home_of(manifest, root),
                 'running': manifest.get('desired_state') == 'running', 'command': manifest.get('command') or [],
                 'environment': manifest.get('environment') or {}} for manifest in manifests if isinstance(manifest, dict)]
        return doctor_baseline.instances(bots, time.time() if now is None else now)
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


WEB_SYNC_CORE_LOOPS = ('push', 'touch', 'inbox', 'pass', 'reread')
WEB_SYNC_WARN_FAILURES = 3
WEB_SYNC_FAULT_FAILURES = 10
WEB_SYNC_FAULT_SECONDS = 300.0
WEB_SYNC_LOG_TAIL_BYTES = 65536
WEB_SYNC_LOG_RECENT_SECONDS = 1800.0
_WEB_SYNC_LOG_FAIL_RE = re.compile(
    r'^\[(?P<ts>[^\]]+)\]\s+web sync (?P<label>push|touch|inbox|pass|reread|upgrade) '
    r'failed \((?P<count>\d+)\):\s*(?P<err>.*?)\s*$'
)
_WEB_SYNC_LOG_OK_RE = re.compile(
    r'^\[(?P<ts>[^\]]+)\]\s+web sync (?P<label>push|touch|inbox|pass|reread|upgrade) recovered\b'
)
_BRIDGE_START_RE = re.compile(r'^\[(?P<ts>[^\]]+)\]\s+bridge started\b')


def web_sync_duration(seconds: float) -> str:
    """Format a failure duration in seconds as concise Chinese words."""
    total = int(max(0.0, seconds))
    if total >= 3600:
        hours, rem = divmod(total, 3600)
        minutes = rem // 60
        return f'{hours} 小时 {minutes} 分钟' if minutes else f'{hours} 小时'
    if total >= 60:
        return f'{total // 60} 分钟'
    return f'{total} 秒'


def web_sync_log_loops(state_dir, now: float) -> dict:
    """Read-only tail fallback for an older running Bridge whose health snapshot predates ``web_sync``."""
    log_path = Path(state_dir) / 'bridge.log'
    try:
        with log_path.open('rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            truncated = size > WEB_SYNC_LOG_TAIL_BYTES
            if truncated:
                handle.seek(-WEB_SYNC_LOG_TAIL_BYTES, os.SEEK_END)
            else:
                handle.seek(0)
            text = handle.read().decode('utf-8', errors='replace')
    except OSError:
        return {}
    lines = text.splitlines()
    if truncated and lines:
        lines = lines[1:]
    active: dict = {}
    for line in lines:
        if _BRIDGE_START_RE.match(line):
            active.clear()
            continue
        ok_match = _WEB_SYNC_LOG_OK_RE.match(line)
        if ok_match:
            active.pop(ok_match.group('label'), None)
            continue
        fail_match = _WEB_SYNC_LOG_FAIL_RE.match(line)
        if not fail_match:
            continue
        try:
            at = datetime.fromisoformat(fail_match.group('ts')).timestamp()
        except ValueError:
            continue
        if now - at > WEB_SYNC_LOG_RECENT_SECONDS:
            continue
        label = fail_match.group('label')
        count = int(fail_match.group('count'))
        prev = active.get(label)
        since = prev['failing_since'] if prev and count >= prev['failures'] else at
        active[label] = {
            'failures': count,
            'failing_since': since,
            'last_error': fail_match.group('err').strip().rstrip(':').strip(),
            'last_error_at': at,
            'last_ok_at': None,
        }
    return active


def web_sync_row(manifest, health, now=None) -> dict | None:
    """Inspect web workbench sync health from the Bridge health snapshot (falling back to the tail of ``bridge.log``
    for an older running Bridge without ``web_sync`` in its snapshot). Returns None when web sync is not configured
    and absent from the snapshot.
    """
    now = time.time() if now is None else float(now)
    environment = manifest.get('environment') or {}
    configured = core_web_sync.enabled(environment)
    snap = health.get('web_sync') if isinstance(health, dict) else None
    if isinstance(snap, dict) and (snap.get('enabled') is True or isinstance(snap.get('loops'), dict)):
        source = 'health'
        loops = snap.get('loops') if isinstance(snap.get('loops'), dict) else {}
        contract = snap.get('contract')
    elif configured and manifest.get('state_dir'):
        source = 'log'
        loops = web_sync_log_loops(manifest['state_dir'], now)
        contract = None
        if not loops:
            return None
    else:
        return None

    order = {name: idx for idx, name in enumerate(WEB_SYNC_CORE_LOOPS)}
    failing: dict = {}
    for label in sorted(loops, key=lambda name: (order.get(name, len(order)), str(name))):
        entry = loops.get(label)
        if not isinstance(entry, dict):
            continue
        failures = entry.get('failures')
        if not isinstance(failures, int) or isinstance(failures, bool) or failures <= 0:
            continue
        raw_since = entry.get('failing_since')
        failing_since = float(raw_since) if isinstance(raw_since, (int, float)) and not isinstance(raw_since, bool) else None
        failing_seconds = round(max(0.0, now - failing_since), 1) if failing_since is not None else 0.0
        if label in WEB_SYNC_CORE_LOOPS:
            if failures >= WEB_SYNC_FAULT_FAILURES or failing_seconds >= WEB_SYNC_FAULT_SECONDS:
                level = 'fault'
            elif failures >= WEB_SYNC_WARN_FAILURES:
                level = 'note'
            else:
                continue
        elif failures >= WEB_SYNC_FAULT_FAILURES or failing_seconds >= WEB_SYNC_FAULT_SECONDS:
            level = 'note'
        else:
            continue
        failing[str(label)] = {
            'failures': failures,
            'failing_seconds': failing_seconds,
            'failing_since': failing_since,
            'last_error': str(entry.get('last_error') or ''),
            'last_error_at': entry.get('last_error_at'),
            'last_ok_at': entry.get('last_ok_at'),
            'level': level,
        }

    if source == 'log' and not failing:
        return None

    state_dir = manifest.get('state_dir')
    log_path = f'{state_dir}/bridge.log' if state_dir else '<状态目录>/bridge.log'
    problems: list[dict] = []
    for level, prefix in (('fault', '网页同步持续失败：'), ('note', '网页同步近期出错：')):
        items = [(name, info) for name, info in failing.items() if info['level'] == level]
        if not items:
            continue
        parts = []
        server_5xx = False
        for name, info in items:
            details = []
            if info['failing_seconds'] >= 1.0:
                details.append(f"已持续 {web_sync_duration(info['failing_seconds'])}")
            if info['last_error']:
                details.append(info['last_error'])
                if any(code in info['last_error'] for code in ('http 500', 'http 502', 'http 503')):
                    server_5xx = True
            suffix = f"（{'，'.join(details)}）" if details else ''
            parts.append(f"{name} 连续失败 {info['failures']} 次{suffix}")
        if level == 'fault':
            advice = (f"看日志：grep 'web sync' {log_path}；若刚升级过网页应用，请核对数据库迁移是否已执行并发布（见 web/deploy/）"
                      if server_5xx else
                      f"看日志：grep 'web sync' {log_path}；检查网页服务状态、网络代理与 web.json 配置")
        else:
            advice = f"看日志：grep 'web sync' {log_path}"
        problems.append({'what': prefix + '；'.join(parts), 'next': advice, 'level': level})

    if any(p['level'] == 'fault' for p in problems):
        status = 'degraded'
    elif problems:
        status = 'warning'
    else:
        status = 'ready'
    result = {'status': status, 'source': source, 'failing': failing, 'problems': problems}
    if isinstance(contract, int) and not isinstance(contract, bool) and contract > 0:
        result['contract'] = contract
    return result


def web_selfhost_row(manifest):
    """The self-hosted page's check (service/web_selfhost.py ``check``) for a running service whose manifest has COVEY_WEB_SELFHOST=1;
    None otherwise, so nothing is asked and the report is the same as before. Never makes the service degraded."""
    environment = {'PATH': os.environ.get('PATH', ''), **(manifest.get('environment') or {})}
    if not web_selfhost.enabled(environment):
        return None
    try:
        from covey.core.paths import data_home
        override = str(cenv.get('COVEY_DATA_HOME', '', environment)).strip()
        return web_selfhost.check(environment, Path(override).expanduser() if override else data_home())
    except Exception as exc:  # noqa: BLE001 - the report never fails on it
        return {'status': 'degraded', 'problems': [{'what': f'自托管网页的体检出错了：{type(exc).__name__}', 'next': '', 'level': 'fault'}]}


def harness_enabled(manifest, name):
    """Whether the Harness ``name`` is enabled for the service ``manifest``: its harnesses.json (``harness_config_path``: the
    ``--harness-config`` of its command, else the data root's) has no ``enabled_harnesses`` or lists it; a file that cannot be
    read counts as enabled."""
    config = read_json(harness_config_path(manifest), {})
    names = config.get('enabled_harnesses') if isinstance(config, dict) else None
    return not isinstance(names, list) or name in names


def claude_enabled(manifest):
    """Whether the Claude Harness is enabled for the service ``manifest`` (``harness_enabled``)."""
    return harness_enabled(manifest, 'claude')


def harness_config_path(manifest):
    """The harnesses.json of the service ``manifest``: its command's ``--harness-config``, else the data root's."""
    command = [str(part) for part in manifest.get('command') or ()]
    if '--harness-config' in command[:-1]:
        return Path(command[command.index('--harness-config') + 1])
    from covey.core.paths import data_home
    return data_home() / 'harnesses.json'


def dropped_row(manifest):
    """What the service ``manifest`` has set up that this release no longer uses (core/dropped_config.py), a line each; said,
    never a fault (the service runs without it). [] for none, and when it cannot be read."""
    from covey.core.dropped_config import dropped, read_config, words
    try:
        command = [str(part) for part in manifest.get('command') or ()]
        return words(dropped(read_config(harness_config_path(manifest)), command[3:], manifest.get('environment') or {}))
    except (OSError, ValueError, TypeError, AttributeError):
        return []


def retention_row(manifest):
    """How long Claude Code keeps session transcripts for the service ``manifest`` (core/claude_retention.py: its settings,
    as the service's CLAUDE_CONFIG_DIR says), None without the Claude Harness. Read only: the setting is the user's."""
    try:
        if not claude_enabled(manifest):
            return None
    except (OSError, ValueError, TypeError):
        return None
    found = claude_retention.check({**os.environ, **(manifest.get('environment') or {})})
    row = {key: found[key] for key in ('state', 'days', 'path')}
    if claude_retention.needs_hint(found):
        row['hint'] = claude_retention.hint(found)
    return row


NEED_KINDS = {'scope': '权限', 'event': '事件', 'callback': '回调'}


def app_setup_todo(state_dir, environment):
    """The 飞书应用待补 the Bridge last found (app/panels/app_setup.py writes <state>/app-setup/state.json ``lacking``: need ids
    ``kind:name``), one line naming each missing thing and the feature that needs it (core/app_manifest.py ``required``);
    [] when nothing is missing or the check has not run. Read from the record only: nothing is asked of Feishu."""
    from covey.core import app_manifest
    record = read_json(Path(state_dir) / 'app-setup' / 'state.json', {})
    lacking = [str(one) for one in record.get('lacking') or ()] if isinstance(record, dict) else []
    if not lacking:
        return []
    words = {need.id: need.words for need in app_manifest.required({**os.environ, **environment}, bottom_menu=True)}
    words[f'event:{app_manifest.MENU_EVENT}'] = '机器人菜单的点击'
    parts = []
    for one in lacking:
        kind, _, name = one.partition(':')
        if kind in NEED_KINDS:
            parts.append(f"{NEED_KINDS[kind]} {name}" + (f"（{words[one]}）" if one in words else ''))
        else:
            parts.append(words.get(one) or one)
    return [f"飞书应用还缺 {len(lacking)} 项：" + '、'.join(parts)
            + '；私聊里的「飞书应用待补」卡点「扫码自动补齐」，或照 docs/feishu-app.md 补']


def todo_row(manifest, health):
    """Lines of what the person still has to add (the report's ``todo``, said under 要你补的): the event channel still a lark-cli
    consumer, 飞书应用待补, an agy-as to install again. Only said: never touches a status or the exit code. (What the web's own deploy tool needs it checks
    itself before it writes anything: web/deploy/.)"""
    environment = manifest.get('environment') or {}
    todo = []
    feishu_off = (health.get('event_transport') == 'none' if isinstance(health, dict)
                  else not str(manifest.get('profile') or '').strip())
    if not feishu_off:
        sdk = (health or {}).get('event_transport') == 'sdk' or feishu_sdk.available(manifest.get('profile'))
        if not sdk:
            todo.append('事件通道当前是 lark-cli 消费进程；装好 lark-oapi 和 cryptography 且用本地 keychain 凭据后会自动切到飞书 SDK')
        try:
            todo += app_setup_todo(manifest['state_dir'], environment)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass  # a hint that cannot be worked out is left out
    from covey.backends.agy import account_homes, accounts
    # agy-as left behind by Antigravity 多账号's move out of an extension (docs/quota.md); it matters only with the accounts on.
    problem = account_homes.link_problem() if accounts.configured({**os.environ, **environment}) else ''
    if problem:
        todo.append(f'agy-as 要重装（{problem}）：python3 -B bin/agy_as.py --install')
    return todo


def diagnose(root, *, check_events=True, probe=False):
    manager = manager_health(str(root))
    manager_ok = bool(manager and is_owned(manager.get('process')) and manager.get('lag', 999) < 120)
    services, manifests = [], []
    for path in sorted((root / 'services').glob('*.json')):
        manifest = read_json(path, None)
        row = {'id': manifest['id'], 'desired_state': manifest['desired_state']}
        manifests.append(manifest)
        # A permission variable the backend no longer reads, kept in the manifest: the service runs looser
        # than it was registered to (core/ignored_env.py). A running service fails until it is registered again
        # without it; a stopped one only once started: until then it fails the full report, not the runtime's
        # (--runtime-only, which scripts/deploy_bridge.sh checks after a deploy, as its pre-check does).
        loose = loosened(manifest.get('environment') or {})
        if loose:
            row['permission_env'] = loose
        # The optional switches this service has set (core/switches.py: known names only, no credential-like name or value).
        row['switches'] = [list(pair) for pair in switches_set(manifest.get('environment') or {})]
        row['locks'] = locks_row(manifest)  # Said, never makes it degraded.
        if (retention := retention_row(manifest)) is not None:
            row['claude_cleanup'] = retention  # Said on the 诊断 tab; never makes the service degraded.
        if (custom := agy_custom_row(manifest)) is not None:
            row['agy_custom_agents'] = custom  # Antigravity's custom agents (4x the quota): said, never degraded.
        if dropped := dropped_row(manifest):
            row['dropped_config'] = dropped  # Set up and no longer used (an upgrade retired it): said, never degraded.
        if (baseline := agy_baseline_row(manifest)) is not None:
            row['agy_baseline'] = baseline  # agy's 中途汇报 rule and nudge hook in the service's HOME: said, never degraded.
        if (found := project_memory_row(manifest['state_dir'])) is not None:
            row['project_memory'] = found  # Project memory waterline diagnostics: read-only, never makes the service degraded.
        if manifest['desired_state'] != 'running':
            row['status'] = 'stopped'
            row['todo'] = todo_row(manifest, None)
            services.append(row)
            continue
        status = read_json(root / 'status' / path.name, {})
        identity = status.get('process')
        health = query('state-' + service_key(Path(manifest['state_dir']))) if is_owned(identity) else None
        ready = bool(health and health.get('process') == identity and health.get('status') == 'ready'
                     and status.get('generation') == manifest['generation'])
        row.update(status='ready' if ready else 'degraded', alive=is_owned(identity), bridge=health,
                   generation=manifest['generation'])
        # Devices (COVEY_DEVICES=1) are reported but never make the service degraded: a device that is off is its
        # own topics' trouble.
        if (found := devices_row(manifest['state_dir'])) is not None:
            row['devices'] = found
        if (found := web_selfhost_row(manifest)) is not None:
            row['web_selfhost'] = found  # Like devices: said, never makes the service degraded.
        if (found := web_sync_row(manifest, health)) is not None:
            row['web_sync'] = found  # Sustained sync failures fail full doctor, never --runtime-only.
        if (found := ledger_row(manifest['state_dir'])) is not None:
            row['owner_ledger'] = found  # 等用户的账 and its 补发: said, never makes the service degraded.
        if (found := agy_row(manifest)) is not None:
            row['agy_accounts'] = found  # Antigravity 多账号: said, never makes the service degraded.
        if (found := agy_tools_row(manifest['state_dir'])) is not None:
            row['agy_tools_left_out'] = found  # Antigravity core Bridge tools dropped: said, never blocks runtime-only.
        if (found := upgrade_row(manifest, root)) is not None:
            row['upgrade'] = found  # How far behind, and the daily automatic upgrade: said, never makes the service degraded.
        feishu_off = (health.get('event_transport') == 'none' if isinstance(health, dict)
                      else not str(manifest.get('profile') or '').strip())
        if check_events and feishu_off:
            channels = (health or {}).get('channels') if isinstance(health, dict) else None
            channels = channels if isinstance(channels, dict) else {}
            connected = all(bool(one.get('ready')) for one in channels.values() if isinstance(one, dict))
            row['events'] = {'status': 'ready' if connected else 'degraded', 'scope': 'web_only',
                             'owned_required_consumers': connected, 'dropped': 0,
                             **({'channels': channels} if channels else {})}
            if not connected:
                row['status'] = 'degraded'
        elif check_events and (health or {}).get('event_transport') == 'sdk':
            # COVEY_EVENT_TRANSPORT=sdk: there is no lark-cli bus; the Bridge's own consumers say whether they are up.
            consumers = (health or {}).get('consumers') or {}
            connected = all((consumers.get(key) or {}).get('ready') for key in ('im.message.receive_v1', 'card.action.trigger'))
            row['events'] = {'status': 'ready' if connected else 'degraded', 'scope': 'sdk_websocket',
                             'owned_required_consumers': connected, 'dropped': 0}
            if not connected:
                row['status'] = 'degraded'
        elif check_events:
            events = event_report(manifest['profile'])
            owned = [c for c in events.get('consumers', [])
                     if identity and descendant(c.get('pid'), identity['pid'])]
            keys = {c['event_key'] for c in owned}
            connected = events['status'] == 'ready' and {'im.message.receive_v1', 'card.action.trigger'} <= keys
            events['owned_required_consumers'] = connected
            events['dropped'] = sum(c.get('dropped') or 0 for c in owned)
            row['events'] = events
            if not connected or events['dropped']:
                row['status'] = 'degraded'
        if loose:
            row['status'] = 'degraded'
        row['todo'] = todo_row(manifest, health)  # Said under 要你补的; never changes a status.
        services.append(row)
    runtime_ok = manager_ok and bool(services) and all(s['status'] in {'ready', 'stopped'} for s in services)
    stopped_loose = any(s['status'] == 'stopped' and s.get('permission_env') for s in services)
    web_sync_degraded = any((s.get('web_sync') or {}).get('status') == 'degraded' for s in services)
    boot = boot_report(root)
    report = {'schema_version': 1,
              'status': 'ready' if runtime_ok and not stopped_loose and not web_sync_degraded and boot['status'] == 'ready' else 'degraded',
              'runtime_status': 'ready' if runtime_ok else 'degraded',
              'boot': boot, 'manager': manager, 'services': services,
              'model_access': 'probed' if probe else 'not_probed', 'harness_probe': probe_report(run=probe),
              'events_checked': check_events}
    if (found := instances_row(root, manifests)) is not None:
        report['instances'] = found  # Bots of one root or data home in each other's way: said, never degraded.
    return report


def service_states(root):
    """{service id: its state directory} of the manifests under ``root`` (for the summary's commands); {} when unreadable."""
    found = {}
    for path in sorted((root / 'services').glob('*.json')):
        manifest = read_json(path, None)
        if isinstance(manifest, dict) and manifest.get('id') and manifest.get('state_dir'):
            found[manifest['id']] = str(manifest['state_dir'])
    return found


def main():
    parser = argparse.ArgumentParser(prog="covey_doctor.py", description=__doc__ + (
        " In a terminal it prints a short report in Chinese with the next step for each fault; a pipe or a script gets "
        "the JSON report as before."))
    parser.add_argument('--root', type=Path, default=service_root())
    parser.add_argument('--skip-events', action='store_true', help='local process diagnostics only')
    parser.add_argument('--probe-harnesses', action='store_true',
                        help='also make one short real call per Harness (claude -p, codex exec) and report why one fails')
    parser.add_argument('--runtime-only', action='store_true', help='exit code ignores boot readiness; report still includes it')
    shape = parser.add_mutually_exclusive_group()
    shape.add_argument('--json', action='store_true', help='print the full JSON report (the default when stdout is not a terminal)')
    shape.add_argument('--summary', action='store_true',
                       help='print the short report in Chinese with next steps (the default in a terminal)')
    args = parser.parse_args()
    root = args.root.expanduser().resolve()
    summary = args.summary or (not args.json and sys.stdout.isatty())
    root_arg = '' if root == service_root().expanduser().resolve() else f' --root {root}'
    try:
        report = diagnose(root, check_events=not args.skip_events, probe=args.probe_harnesses)
    except (OSError, ValueError, KeyError):
        if summary:
            print('\n'.join(doctor_words.unavailable_lines(root, root_arg)))
        else:
            print(json.dumps({'status': 'unavailable', 'reason': 'invalid or unreadable service configuration'}))
        return 2
    if summary:
        try:
            states = service_states(root)
        except (OSError, ValueError):
            states = {}
        print('\n'.join(doctor_words.lines(report, root=str(root), states=states, root_arg=root_arg)))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        for service in report['services']:
            for line in service.get('permission_env', ()):
                print(f"service {service['id']}: {line}, then register it again (docs/troubleshooting.md)", file=sys.stderr)
    return 0 if report['runtime_status' if args.runtime_only else 'status'] == 'ready' else 2


if __name__ == '__main__':
    sys.exit(main())
