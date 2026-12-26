#!/usr/bin/env python3
"""Read-only layered diagnostics. No messages or state repair; model requests only with --probe-harnesses."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

from covey.core.process import descendant, is_owned, query, service_key
from covey.core.state import read_json
from covey.service.boot import boot_health, init_identity, manager_health
from covey.feishu.connections import EventStatusUnavailable, event_status_apps
from covey.core.paths import service_root
from covey.core import claude_retention
from covey.core import env as cenv
from covey.core import keychain
from covey.core import model_overrides
from covey.core.ignored_env import loosened
from covey.core.switches import shown as switches_set
from covey.service import doctor_words, web_selfhost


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
    receipt = read_json(root / 'boot-installation.json', {})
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
    return {'status': 'ready' if hosted else 'degraded',
            'registered': config.get('enabled') is True and Path(receipt.get('hook', '')).is_file(),
            'active_pid1_hook': active, 'login_hook': login if by_login else None, 'watchdog': health,
            'new_init_since_install': bool(config.get('installed_init_identity')
                                          and config['installed_init_identity'] != init_identity()),
            'reboot_verified': receipt.get('reboot_verified', False),
            'reason': None if hosted else 'PID-1 hook takes effect at the next platform restart; standalone watchdog is temporary'}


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


def harness_config_path(manifest):
    command = [str(part) for part in manifest.get('command') or ()]
    if '--harness-config' in command[:-1]:
        return Path(command[command.index('--harness-config') + 1])
    from covey.core.paths import data_home
    return data_home() / 'harnesses.json'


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
    ``~/.gemini/config``, and the workspace roots of its workdir and of each configured workspace on this machine), and
    an agy command in harnesses.json (``--agy-cmd``) that picks one with ``--agent``: agy bills their requests at four times
    the quota of its default agent. None without the agy Harness or with none found, so the report is the same as before.
    Said, never makes the service degraded."""
    try:
        if not harness_enabled(manifest, 'agy'):
            return None
        from covey.backends.agy import custom_agents
        from covey.core import devices, workspaces
        environment = {**os.environ, **(manifest.get('environment') or {})}
        home = str(environment.get('HOME') or '').strip() or str(Path.home())
        ws_cfg = read_json(workspaces.config_path(Path(manifest['state_dir'])), {})
        ws_map = ws_cfg.get('workspaces') if isinstance(ws_cfg, dict) else None
        repos = [str(path) for path in (ws_map.values() if isinstance(ws_map, dict) else ())
                 if isinstance(path, str) and not devices.is_device_value(path) and Path(path).is_absolute()]
        rows = custom_agents.found(home, [manifest.get('workdir'), *repos])
        path = harness_config_path(manifest)
        config = read_json(path, {})
        args = [str(arg) for arg in ((((config.get('harnesses') if isinstance(config, dict) else None) or {}).get('agy')
                                      or {}).get('args') or ())]
        if '--agy-cmd' in args[:-1] and custom_agents.names_agent(shlex.split(args[args.index('--agy-cmd') + 1])):
            rows.insert(0, {'path': str(path), 'agents': [], 'kind': 'command'})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None  # a check that cannot be made is left out
    return {'found': [custom_agents.said(row) for row in rows], 'advice': custom_agents.ADVICE} if rows else None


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


def model_overrides_row(manifest, identity=None, manager=None) -> dict | None:
    """External model-pinning variables, Claude settings overrides, or wrapper pins for ``manifest``.

    Independent advisory row: read-only, never modifies external configs, and never makes the service degraded.
    """
    try:
        if not claude_enabled(manifest):
            return None
        manifest_env = manifest.get('environment') or {}
        merged_env = {**os.environ, **manifest_env}
        bridge_pid = identity.get('pid') if isinstance(identity, dict) and is_owned(identity) else None
        mgr_proc = (manager or {}).get('process') if isinstance(manager, dict) else None
        manager_pid = mgr_proc.get('pid') if isinstance(mgr_proc, dict) and is_owned(mgr_proc) else None
        return model_overrides.report(
            manifest.get('state_dir'),
            environ=merged_env,
            bridge_env=model_overrides.read_proc_model_overrides(bridge_pid),
            manager_env=model_overrides.read_proc_model_overrides(manager_pid),
            shell_env=os.environ,
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def diagnose(root, *, check_events=True, probe=False):
    manager = manager_health(str(root))
    manager_ok = bool(manager and is_owned(manager.get('process')) and manager.get('lag', 999) < 120)
    services = []
    for path in sorted((root / 'services').glob('*.json')):
        manifest = read_json(path, None)
        row = {'id': manifest['id'], 'desired_state': manifest['desired_state']}
        # A permission variable the backend no longer reads, kept in the manifest: the service runs looser
        # than it was registered to (core/ignored_env.py). A running service fails until it is registered again
        # without it; a stopped one only once started: until then it fails the full report, not the runtime's
        # (--runtime-only, which scripts/deploy_bridge.sh checks after a deploy, as its pre-check does).
        loose = loosened(manifest.get('environment') or {})
        if loose:
            row['permission_env'] = loose
        # The optional switches this service has set (core/switches.py: known names only, no credential-like name or value).
        row['switches'] = [list(pair) for pair in switches_set(manifest.get('environment') or {})]
        if (retention := retention_row(manifest)) is not None:
            row['claude_cleanup'] = retention  # Said on the 诊断 tab; never makes the service degraded.
        if (custom := agy_custom_row(manifest)) is not None:
            row['agy_custom_agents'] = custom  # Antigravity's custom agents (4x the quota): said, never degraded.
        if (found := project_memory_row(manifest['state_dir'])) is not None:
            row['project_memory'] = found  # Project memory waterline diagnostics: read-only, never makes the service degraded.
        if manifest['desired_state'] != 'running':
            if (found := model_overrides_row(manifest, manager=manager)) is not None:
                row['model_overrides'] = found  # External model pins: said, never makes the service degraded.
            row['status'] = 'stopped'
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
        if (found := model_overrides_row(manifest, identity=identity, manager=manager)) is not None:
            row['model_overrides'] = found  # External model pins: said, never makes the service degraded.
        if check_events and (health or {}).get('event_transport') == 'sdk':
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
        stale_kc = keychain.stale_session_reason((manager or {}).get('keychain'), (health or {}).get('keychain'))
        if stale_kc:
            row['keychain_stale'] = stale_kc
            row['status'] = 'degraded'
        services.append(row)
    runtime_ok = manager_ok and bool(services) and all(s['status'] in {'ready', 'stopped'} for s in services)
    stopped_loose = any(s['status'] == 'stopped' and s.get('permission_env') for s in services)
    boot = boot_report(root)
    return {'schema_version': 1,
            'status': 'ready' if runtime_ok and not stopped_loose and boot['status'] == 'ready' else 'degraded',
            'runtime_status': 'ready' if runtime_ok else 'degraded',
            'boot': boot, 'manager': manager, 'services': services,
            'model_access': 'probed' if probe else 'not_probed', 'harness_probe': probe_report(run=probe),
            'events_checked': check_events}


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
