"""Shared-disk anti-scan watchdog (FEAT-051, stripped of bg.py): 5 s probe, red-light pure /proc attribution,
pulse throttling, four mandatory local protected processes, and ownership env stamping/stripping."""
from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from support.memguard import GuardCase, alive
from support.processes import leftover_check

from covey.app import runner_spawn
from covey.core import task_processes
from covey.service import manager, memguard

setUpModule, tearDownModule = leftover_check(timeout=5)
SLEEP = 'import time; time.sleep(60)'


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


@unittest.skipUnless(os.path.isdir('/proc'), 'requires Linux /proc for shared-disk watchdog inspection')
class SharedDiskWatchdogTests(GuardCase):
    def _make_guard(self, probe_path, **overrides):
        config, data = self.config(
            disk_probe_enabled=True,
            disk_probe_path=str(probe_path),
            disk_probe_interval_seconds=0.5,
            disk_yellow_ms=20.0,
            disk_yellow_hold_seconds=30.0,
            disk_red_ms=50.0,
            disk_red_hold_seconds=10.0,
            disk_recover_ms=5.0,
            disk_recover_hold_seconds=60.0,
            disk_alert_cooldown_seconds=180.0,
            disk_throttle_enabled=True,
            disk_throttle_min_d_procs=8,
            disk_throttle_stop_seconds=0.06,
            disk_throttle_run_seconds=0.04,
            container_alert_ratio=2.0,
            **overrides,
        )
        guard = memguard.Guard(memguard.load_config(config))
        self.addCleanup(guard.shutdown)
        return guard, data

    def _wait_outbox(self, data, rule, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            found = []
            outbox = data / 'outbox'
            if outbox.is_dir():
                for path in sorted(outbox.glob('*.json')):
                    try:
                        item = json.loads(path.read_text())
                    except (OSError, ValueError):
                        continue
                    if item.get('rule') == rule:
                        found.append(item)
            if found:
                return found
            time.sleep(0.05)
        return []

    def _runaway(self, prog='mgt-bigpy', **marks):
        env = {k: v for k, v in os.environ.items() if k not in (*memguard.TASK_DIR_ENVS, *memguard.OWNER_ENVS)}
        proc = subprocess.Popen(
            [self.prog(prog), '-c', SLEEP],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True,
            env={**env, **marks},
        )
        self.children.append(proc)
        deadline = time.monotonic() + 5.0
        st = None
        while time.monotonic() < deadline:
            st = memguard.proc_stat(proc.pid)
            if st and st['comm'] == prog:
                break
            time.sleep(0.02)
        self.assertIsNotNone(st)
        return proc, {**st, 'comm': prog, 'ppid': 1, 'state': 'D', 'age': 5.0}

    @staticmethod
    def _swarm(st, count=8):
        return [st] + [{**st, 'pid': (1 << 23) + st['pid'] * 8 + n, 'ppid': st['pid']} for n in range(1, count)]

    @contextlib.contextmanager
    def _touches(self, folder):
        seen, here, under = [], threading.get_ident(), str(folder)

        def spied(name, call):
            def spy(path='.', *args, **kwargs):
                if os.fspath(path).startswith(under):
                    seen.append((name, os.fspath(path), threading.get_ident() == here))
                return call(path, *args, **kwargs)
            return spy

        with contextlib.ExitStack() as stack:
            for owner, name in ((os, 'scandir'), (os, 'listdir'), (os, 'stat'), (memguard, 'read_bytes'),
                                (memguard, 'read_text'), (Path, 'is_dir'), (Path, 'exists')):
                stack.enter_context(mock.patch.object(owner, name, spied(name, getattr(owner, name))))
            yield seen

    def test_defaults_bfs_enable_merge_and_probe_auto_creation(self):
        self.assertEqual(memguard.OWNER_ENVS, task_processes.OWNER_ENVS)
        self.assertIn('bfs', memguard.SEARCH_NAMES)
        self.assertIn('bfs', task_processes.SEARCH_TOOLS)
        self.assertEqual(memguard.DEFAULTS['disk_probe_interval_seconds'], 5.0)
        self.assertEqual(memguard.DEFAULTS['disk_yellow_ms'], 20.0)
        self.assertEqual(memguard.DEFAULTS['disk_yellow_hold_seconds'], 30.0)
        self.assertEqual(memguard.DEFAULTS['disk_red_ms'], 50.0)
        self.assertEqual(memguard.DEFAULTS['disk_red_hold_seconds'], 10.0)
        self.assertEqual(memguard.DEFAULTS['disk_recover_ms'], 5.0)
        self.assertEqual(memguard.DEFAULTS['disk_recover_hold_seconds'], 60.0)
        self.assertEqual(memguard.DEFAULTS['disk_throttle_stop_seconds'], 0.8)
        self.assertEqual(memguard.DEFAULTS['disk_throttle_run_seconds'], 0.2)
        self.assertEqual(memguard.DEFAULTS['disk_throttle_min_d_procs'], 8)
        self.assertEqual(memguard.DEFAULTS['disk_high_io_ops_per_s'], 500.0)
        self.assertEqual(memguard.DEFAULTS['disk_attribution_budget_seconds'], 1.5)

        # cmd_enable merges built-ins (bfs + mandatory whitelist patterns) into existing configs.
        old_cfg = self.run_dir / 'legacy-memguard.json'
        old_cfg.write_text(json.dumps({
            'owner': memguard.OWNER,
            'enabled': True,
            'data_dir': str(self.run_dir / 'data'),
            'search_names': ['rg', 'find'],
            'group_protected_cmd_patterns': ['covey_bridge.py', 'custom_watchdog.py'],
        }))
        buf = io.StringIO()
        args = SimpleNamespace(
            data_dir=str(self.run_dir / 'data'), default_data_dir=None, kill=None,
            search_kill_mib=None, alert_levels_mib=None, rg_guard=None, dry_run=True,
        )
        with mock.patch.object(memguard, 'CONFIG', old_cfg), contextlib.redirect_stdout(buf):
            self.assertEqual(memguard.cmd_enable(args), 0)
        merged = json.loads(buf.getvalue())['config']
        self.assertIn('bfs', merged['search_names'])
        for pat in ('server/selfhost/main.js', 'egress_failover_proxy.py', 'covey_runner.py',
                    'covey_workspace_reader.py', 'custom_watchdog.py'):
            self.assertIn(pat, merged['group_protected_cmd_patterns'])

        # Auto-fallback probe path on network mount auto-creates .disk-probe when parent exists.
        nfs_data = self.run_dir / 'nfs-guard'
        nfs_data.mkdir(parents=True)
        expected_probe = nfs_data / '.disk-probe'
        cfg = json.loads(json.dumps(memguard.DEFAULTS))
        cfg.update(data_dir=str(nfs_data), data_mount=[str(nfs_data), 'nfs4'], disk_probe_path=None, only_comms=['mgt-bigpy'])
        guard = memguard.Guard(cfg)
        self.addCleanup(guard.shutdown)
        self.assertEqual(guard.disk_probe.path, expected_probe)
        ms, _ = guard.disk_probe.poll(now=100.0)
        self.assertIsNotNone(ms)
        self.assertTrue(expected_probe.is_file())
        self.assertEqual(guard.disk_probe.summary()['samples'], 1)

        # Missing parent directory is never fabricated (prevents writing onto unmounted NAS mountpoint).
        missing_parent = self.run_dir / 'unmounted-nas' / '.disk-probe'
        self.assertIsNone(memguard.probe_shared_disk_once(missing_parent))
        self.assertFalse(missing_parent.parent.exists())

        # Orphaned bfs adopted by PID 1 with no pipe reader is reaped.
        bfs_bin = Path(self.bin.name) / 'mgt-bfs'
        bfs_bin.symlink_to(sys.executable)
        config, data = self.config(search_names=['mgt-bfs'], only_comms=['mgt-bfs'], container_alert_ratio=2.0)
        orphan = self.spawn('pipe', str(bfs_bin), SLEEP)
        time.sleep(0.5)
        self.assertEqual(memguard.proc_stat(orphan['pid'])['ppid'], 1)
        beat = self.run_worker(config, 4)
        self.assertEqual(beat['errors'], 0, beat.get('last_error'))
        self.assertFalse(alive(orphan['pid']))
        self.assertTrue(any(e['rule'] == 'orphan' and e['pid'] == orphan['pid'] for e in read_jsonl(data / 'events.jsonl')))

    def test_yellow_alert_attributes_culprit_and_never_throttles(self):
        probe_file = self.run_dir / 'probe-yellow.dat'
        probe_file.write_bytes(b'ok\n')
        state = self.run_dir / 'state'
        tdir = state / 'runs' / 'om_scan1'
        tdir.mkdir(parents=True)
        _, d_proc = self._runaway(
            'mgt-rg',
            **{
                memguard.TASK_DIR_ENV: str(tdir),
                memguard.OWNER_TOPIC_ENV: 'T569',
                memguard.OWNER_JOB_ENV: '#23237',
            },
        )
        # Yellow fallback via handoff.json + topic.json when COVEY_OWNER_* are absent.
        tdir_fb = state / 'runs' / 'om_fallback'
        tdir_fb.mkdir(parents=True)
        (state / 'topics' / 'tid-99').mkdir(parents=True)
        (tdir_fb / 'handoff.json').write_text(json.dumps({'job': {'fields': {'job_id': 9001, 'topic_id': 'tid-99'}}}))
        (state / 'topics' / 'tid-99' / 'topic.json').write_text(json.dumps({'topic_id': 'tid-99', 'topic_number': 4001}))
        _, st_fb = self._runaway('mgt-bigpy', **{memguard.TASK_DIR_ENV: str(tdir_fb)})

        guard, data = self._make_guard(probe_file, only_comms=['mgt-rg', 'mgt-bigpy'])
        with self._touches(state) as touched:
            fb_attr = guard.attribute_pgrp(st_fb['pgrp'], [st_fb], read_files=True)
        self.assertEqual(fb_attr['label'], 'T4001 / job-#9001')
        self.assertTrue(touched)
        self.assertEqual([t for t in touched if t[2]], [])  # Shared-disk reads stay off main scan thread.

        orig_read_text = memguard.read_text

        def fake_read_text(path, limit=65536):
            if path == f'/proc/{d_proc["pid"]}/wchan':
                return 'lookup_slow'
            return orig_read_text(path, limit)

        with mock.patch.object(guard.disk_probe, 'poll', return_value=(25.0, False)), \
                mock.patch.object(memguard, 'read_text', side_effect=fake_read_text):
            guard.check_shared_disk([d_proc], now=100.0)
            guard.check_shared_disk([d_proc], now=120.0)  # 20 s < 30 s: no alert yet.
            self.assertEqual(self._wait_outbox(data, 'disk_slow', timeout=0.2), [])
            guard.check_shared_disk([d_proc], now=131.0)  # 31 s >= 30 s: yellow alert fires.

        alerts = self._wait_outbox(data, 'disk_slow')
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]['task_dir'], str(tdir))
        self.assertIn('黄灯', alerts[0]['text'])
        self.assertIn('T569 / job-#23237', alerts[0]['text'])
        self.assertIn('lookup_slow', alerts[0]['text'])
        self.assertEqual(guard.throttler.active_pgrps(), {})

    def test_red_light_pure_proc_zero_disk_and_pulse_throttle_auto_recover(self):
        probe_file = self.run_dir / 'probe-red.dat'
        probe_file.write_bytes(b'ok\n')
        tick_file = self.run_dir / 'counter.txt'
        loop_code = (
            'import time; f = open(' + repr(str(tick_file)) + ', "a", encoding="utf-8")\n'
            'end = time.monotonic() + 60\n'
            'while time.monotonic() < end:\n'
            '    f.write("1\\n"); f.flush(); time.sleep(0.02)\n'
        )
        shared = self.run_dir / 'shared-state'
        tdir = shared / 'runs' / 'om_red'
        tdir.mkdir(parents=True)
        (tdir / 'handoff.json').write_text(json.dumps({'job': {'fields': {'job_id': 777, 'topic_id': 'tid-77'}}}))
        (shared / 'topics' / 'tid-77').mkdir(parents=True)
        (shared / 'topics' / 'tid-77' / 'topic.json').write_text(json.dumps({'topic_id': 'tid-77', 'topic_number': 777}))
        env = {
            **os.environ,
            memguard.TASK_DIR_ENV: str(tdir),
            memguard.OWNER_TOPIC_ENV: 'T569',
            memguard.OWNER_JOB_ENV: '#23237',
        }
        proc = subprocess.Popen(
            [self.prog('mgt-rg'), '-c', loop_code],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True, env=env,
        )
        self.children.append(proc)
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline and not tick_file.exists():
            time.sleep(0.02)
        st = memguard.proc_stat(proc.pid)
        self.assertIsNotNone(st)
        d_proc = {**st, 'comm': 'mgt-rg', 'ppid': 1, 'state': 'D', 'age': 5.0}
        # Another process with only COVEY_TASK_DIR (no COVEY_OWNER_*): red light must NEVER read its handoff.json.
        _, stray_st = self._runaway('mgt-bigpy', **{memguard.TASK_DIR_ENV: str(tdir)})

        guard, data = self._make_guard(probe_file, only_comms=['mgt-rg', 'mgt-bigpy'])
        self.assertEqual(guard.disk_attribution_budget, 1.5)
        orig_read_text = memguard.read_text

        def fake_read_text(path, limit=65536):
            if path == f'/proc/{proc.pid}/wchan':
                return 'nfs_lookup'
            return orig_read_text(path, limit)

        procs = [d_proc, *self._swarm(stray_st)]
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(68.0, False)), \
                mock.patch.object(memguard, 'read_text', side_effect=fake_read_text), \
                self._touches(shared) as touched:
            guard.check_shared_disk(procs, now=200.0)
            self.assertEqual(guard.throttler.active_pgrps(), {})
            guard.check_shared_disk(procs, now=211.0)  # >= 10 s: red fires and engages pulse throttle!

        self.assertEqual(touched, [])  # Red light is strictly pure /proc zero-disk.
        self.assertEqual(set(guard.throttler.active_pgrps()), {st['pgrp'], stray_st['pgrp']})
        red_alerts = self._wait_outbox(data, 'disk_throttle')
        self.assertEqual(len(red_alerts), 1)
        self.assertIn('红灯', red_alerts[0]['text'])
        self.assertIn('T569 / job-#23237', red_alerts[0]['text'])
        self.assertIn(f'pgid={stray_st["pgrp"]}', red_alerts[0]['text'])
        self.assertIn('SIGSTOP', red_alerts[0]['text'])

        # Progress is preserved across pulse cycles without killing the process.
        before_pulse = len(tick_file.read_text().splitlines())
        time.sleep(0.28)
        active = guard.throttler.active_pgrps()
        self.assertIn(st['pgrp'], active)
        self.assertGreaterEqual(active[st['pgrp']]['pulses'], 1)
        self.assertIsNone(proc.poll())
        self.assertGreater(len(tick_file.read_text().splitlines()), before_pulse)

        # Filling file_reader slots never starves /proc cmdline reads.
        held = threading.Event()
        self.addCleanup(held.set)
        for _ in range(guard.file_reader.max_inflight):
            self.assertIsNone(guard.file_reader.call(held.wait, 0.01))
        self.assertEqual(guard.cmdline(stray_st['pid'])[0], self.prog('mgt-bigpy'))

        # Auto-recovery requires unbroken < 5 ms for 60 s; any spike resets the countdown.
        with mock.patch.object(guard.disk_probe, 'poll', return_value=(3.0, False)):
            guard.check_shared_disk(procs, now=220.0)
            guard.check_shared_disk(procs, now=260.0)
        self.assertIn(st['pgrp'], guard.throttler.active_pgrps())

        with mock.patch.object(guard.disk_probe, 'poll', return_value=(12.0, False)):
            guard.check_shared_disk(procs, now=270.0)
        self.assertIn(st['pgrp'], guard.throttler.active_pgrps())

        with mock.patch.object(guard.disk_probe, 'poll', return_value=(2.0, False)):
            guard.check_shared_disk(procs, now=275.0)
            guard.check_shared_disk(procs, now=325.0)
            self.assertIn(st['pgrp'], guard.throttler.active_pgrps())
            guard.check_shared_disk(procs, now=336.0)

        self.assertEqual(guard.throttler.active_pgrps(), {})
        rec_alerts = self._wait_outbox(data, 'disk_recovered')
        self.assertEqual(len(rec_alerts), 1)
        self.assertIn('自动解除脉冲限速', rec_alerts[0]['text'])
        after_release = len(tick_file.read_text().splitlines())
        time.sleep(0.15)
        self.assertGreater(len(tick_file.read_text().splitlines()), after_release)
        self.assertNotEqual((memguard.proc_stat(proc.pid) or {}).get('state'), 'T')

    def test_mandatory_four_local_processes_never_frozen_or_killed(self):
        mandatory = (
            'server/selfhost/main.js',
            'egress_failover_proxy.py',
            'covey_runner.py',
            'covey_workspace_reader.py',
        )
        for pat in mandatory:
            self.assertIn(pat, memguard.GROUP_PROTECTED_CMD_PATTERNS)
            self.assertIn(pat, memguard.DEFAULTS['group_protected_cmd_patterns'])

        probe_file = self.run_dir / 'probe-wl.dat'
        probe_file.write_bytes(b'ok\n')
        guard, _ = self._make_guard(
            probe_file,
            only_comms=['node', 'python3', 'mgt-bigpy', 'systemd', 'bash'],
            kill_enabled=True,
        )

        protected_cases = [
            ('selfhost', 'node', ['node', '/opt/covey/dist-selfhost/server/selfhost/main.js', '--port', '18650']),
            ('egress_proxy', 'python3', ['python3', '/opt/covey/scripts/egress_failover_proxy.py', '--port', '33002']),
            ('runner', 'python3', ['python3', '-B', '/opt/covey/bin/covey_runner.py', '--run-dir', '/state/runs/om_1']),
            ('workspace_reader', 'python3', ['python3', '-B', '/opt/covey/bin/covey_workspace_reader.py', '--root', '/repo']),
            ('bridge', 'python3', ['python3', 'bin/covey_bridge.py']),
            ('service', 'python3', ['python3', 'bin/covey_service.py']),
            ('butler_mcp', 'python3', ['python3', 'bin/covey_butler_mcp.py']),
            ('memguard', 'python3', ['python3', 'memguard.py', 'run']),
            ('systemd', 'systemd', ['systemd']),
            ('plain_shell', 'bash', ['bash', '-l']),
        ]
        all_procs = []
        cmd_by_pid = {}
        pgrp_by_label = {}
        for idx, (label, comm, argv) in enumerate(protected_cases, start=1):
            pgrp = 90000 + idx * 20
            pgrp_by_label[label] = pgrp
            count = 1 if label == 'plain_shell' else 10
            members = [
                {'pid': pgrp + j, 'comm': comm, 'state': 'D', 'ppid': 1, 'pgrp': pgrp,
                 'starttime': 100 + j, 'rss': 1024, 'age': 10.0}
                for j in range(count)
            ]
            for m in members:
                cmd_by_pid[m['pid']] = argv
            all_procs.extend(members)
            with mock.patch.object(guard, 'cmdline', return_value=argv):
                self.assertEqual(guard.is_pgrp_protected(pgrp, members), 'whitelist', label)
            self.assertFalse(memguard.is_test_orphan_argv(argv), label)

        # Red-light analyze_disk_culprits and check_shared_disk NEVER throttle any protected group.
        empty_marks = {'task_dir': None, 'topic': None, 'job': None, 'topic_id': None}
        with mock.patch.object(guard, 'cmdline', side_effect=lambda pid, st=None: cmd_by_pid[pid]), \
                mock.patch.object(guard, 'env_markers', return_value=empty_marks), \
                mock.patch.object(guard, '_sample_proc_io_rates', return_value={p['pid']: 900.0 for p in all_procs}), \
                mock.patch.object(memguard, 'read_text', return_value='path_openat'), \
                mock.patch.object(guard.disk_probe, 'poll', return_value=(90.0, False)), \
                mock.patch('os.killpg', side_effect=AssertionError('must never SIGSTOP any protected process group')):
            culprits = {c['pgrp']: c for c in guard.analyze_disk_culprits(all_procs, now=100.0, level='red')}
            for label, pgrp in pgrp_by_label.items():
                self.assertTrue(culprits[pgrp]['protected'], label)
                self.assertFalse(culprits[pgrp]['throttle_eligible'], label)
            guard.check_shared_disk(all_procs, now=100.0)
            guard.check_shared_disk(all_procs, now=115.0)
        self.assertEqual(guard.throttler.active_pgrps(), {})

        # Defense-in-depth: kill() with kill_enabled=True refuses to SIGKILL any of the 4 mandatory processes.
        for label, comm, argv in protected_cases[:4]:
            st = {'pid': 95000, 'comm': comm, 'state': 'R', 'ppid': 1, 'pgrp': 95000,
                  'starttime': 12345, 'rss': 200 * memguard.MIB, 'age': 600.0, '_argv': argv}
            with mock.patch.object(memguard, 'proc_stat', return_value=st), \
                    mock.patch('os.kill', side_effect=AssertionError(f'must never SIGKILL {label}')):
                guard.kill(st, 'search_rss', {'threshold_mib': 60}, {}, {'limit': None})

    def test_search_pressure_budget_unreadable_and_shutdown_resumes(self):
        probe_file = self.run_dir / 'probe-p2.dat'
        probe_file.write_bytes(b'ok\n')
        guard, _ = self._make_guard(
            probe_file,
            only_comms=['mgt-bigpy', 'mgt-rg', 'bfs'],
            search_names=['mgt-rg', 'bfs'],
            disk_high_io_ops_per_s=500.0,
            disk_attribution_budget_seconds=0.05,
        )
        mount_root = str(self.run_dir)
        guard.disk_probe_mount = (mount_root, 'nfs4')

        # 80001: single idle non-search -> not eligible.
        # 80002: idle rg on mount (d=0, io=0) -> reported, NOT throttled.
        # 80003: high-IO rg (d=0, io=800 ops/s) -> throttled!
        # 80004: D-state bfs (d=1, io=0) -> throttled!
        # 80005: single D-state non-search (d=1 < 8) -> NOT throttled!
        procs = [
            {'pid': 80001, 'comm': 'mgt-bigpy', 'state': 'S', 'ppid': 1, 'pgrp': 80001, 'starttime': 1, 'rss': 1024, 'age': 5.0},
            {'pid': 80002, 'comm': 'mgt-rg', 'state': 'S', 'ppid': 1, 'pgrp': 80002, 'starttime': 2, 'rss': 1024, 'age': 5.0},
            {'pid': 80003, 'comm': 'mgt-rg', 'state': 'R', 'ppid': 1, 'pgrp': 80003, 'starttime': 3, 'rss': 1024, 'age': 5.0},
            {'pid': 80004, 'comm': 'bfs', 'state': 'D', 'ppid': 1, 'pgrp': 80004, 'starttime': 4, 'rss': 1024, 'age': 5.0},
            {'pid': 80005, 'comm': 'mgt-bigpy', 'state': 'D', 'ppid': 1, 'pgrp': 80005, 'starttime': 5, 'rss': 1024, 'age': 5.0},
        ]
        empty_marks = {'task_dir': None, 'topic': None, 'job': None, 'topic_id': None}
        with mock.patch.object(guard, '_sample_proc_io_rates', return_value={80003: 800.0}), \
                mock.patch.object(guard, 'env_markers', return_value=empty_marks), \
                mock.patch.object(guard, 'cmdline', return_value=['rg', '--files']), \
                mock.patch.object(memguard, 'readlink', return_value=mount_root + '/work'), \
                mock.patch.object(memguard, 'read_text', return_value='nfs_lookup'):
            by_pg = {c['pgrp']: c for c in guard.analyze_disk_culprits(procs, now=100.0, level='red')}

        self.assertNotIn(80001, by_pg)
        self.assertIn(80002, by_pg)
        self.assertFalse(by_pg[80002]['throttle_eligible'])
        self.assertTrue(by_pg[80003]['throttle_eligible'])
        self.assertTrue(by_pg[80004]['throttle_eligible'])
        self.assertFalse(by_pg[80005]['throttle_eligible'])

        # Attribution time budget truncates early while keeping >=8 D-state eligibility and pgid fallback.
        swarm_procs = [
            {'pid': 81000 + idx * 20 + j, 'comm': 'mgt-bigpy', 'state': 'D', 'ppid': 1,
             'pgrp': 81000 + idx * 20, 'starttime': 10 + j, 'rss': 1024, 'age': 5.0}
            for idx in range(5) for j in range(8)
        ]
        attr_calls = []

        def slow_attr(pgrp, members, deadline=None, **_):
            attr_calls.append(pgrp)
            time.sleep(0.035)
            return {'task_dir': None, 'topic': 'T569', 'job': None, 'topic_id': None, 'label': f'T569 ({pgrp})'}

        with mock.patch.object(guard, '_sample_proc_io_rates', return_value={}), \
                mock.patch.object(guard, 'attribute_pgrp', side_effect=slow_attr), \
                mock.patch.object(guard, 'cmdline', return_value=['python3', 'scan.py']), \
                mock.patch.object(memguard, 'readlink', return_value=mount_root + '/work'), \
                mock.patch.object(memguard, 'read_text', return_value='lookup_slow'):
            culprits = guard.analyze_disk_culprits(swarm_procs, now=100.0)

        self.assertEqual(len(culprits), 5)
        self.assertLess(len(attr_calls), 5)
        fallback = [c for c in culprits if c['pgrp'] not in attr_calls]
        self.assertTrue(fallback)
        for item in fallback:
            self.assertEqual(item['attribution']['label'], f'pgid={item["pgrp"]}')
            self.assertTrue(item['throttle_eligible'])

        # Unreadable daemon cmdline is held, never cached as False, and re-evaluated next scan.
        guard2, _ = self._make_guard(probe_file, only_comms=['mgt-bigpy'], group_protected_cmd_patterns=['time.sleep(60)'])
        _, daemon = self._runaway('mgt-bigpy')
        swarm, memo = self._swarm(daemon), guard2.seen.setdefault((daemon['pid'], daemon['starttime']), {})
        with mock.patch.object(guard2.reader, 'read', return_value=None):
            found, = guard2.analyze_disk_culprits(swarm, now=100.0)
            self.assertEqual((found['throttle_eligible'], found['protected'], found['hold']), (False, False, 'unreadable'))
        self.assertNotIn('group_protected', memo)
        found, = guard2.analyze_disk_culprits(swarm, now=101.0)
        self.assertEqual((found['throttle_eligible'], found['protected'], found['hold']), (False, True, ''))
        # Exited unreadable process does not hold throttling up.
        with mock.patch.object(guard2.reader, 'read', return_value=None):
            gone = [{**st, 'pid': st['pid'] + (1 << 24), 'pgrp': 1 << 24} for st in swarm]
            self.assertTrue(guard2.analyze_disk_culprits(gone, now=102.0)[0]['throttle_eligible'])

        # Worker shutdown immediately sends SIGCONT and never leaves a throttled child stuck in 'T'.
        child, cst = self._runaway('mgt-bigpy')
        guard.throttler.engage(cst['pgrp'], {(cst['pid'], cst['starttime'])}, 'T569')
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            active = guard.throttler.active_pgrps().get(cst['pgrp'])
            if active and active['pulses'] >= 1:
                break
            time.sleep(0.02)
        self.assertGreaterEqual(guard.throttler.active_pgrps()[cst['pgrp']]['pulses'], 1)
        guard.shutdown()
        time.sleep(0.05)
        self.assertEqual(guard.throttler.active_pgrps(), {})
        self.assertNotEqual((memguard.proc_stat(child.pid) or {}).get('state'), 'T')

    def test_runner_spawn_stamps_owner_envs_and_manager_memguard_strip_them(self):
        state = self.run_dir / 'env-state'
        (state / 'topics' / 'tid-569').mkdir(parents=True)
        (state / 'topics' / 'tid-569' / 'topic.json').write_text(json.dumps({'topic_number': 569}))
        job = SimpleNamespace(topic_id='tid-569', job_id=42)
        ctx = SimpleNamespace(state_dir=state, topic_id='tid-569')

        env = runner_spawn.runner_env(job=job, ctx=ctx)
        self.assertEqual(env.get(task_processes.OWNER_TOPIC_ENV), 'T569')
        self.assertEqual(env.get(task_processes.OWNER_JOB_ENV), '#42')
        self.assertEqual(task_processes.owner_tags(env), {'topic': 'T569', 'job': '#42'})

        # Manager never persists or leaks COVEY_OWNER_* out of a turn shell.
        for key in task_processes.OWNER_ENVS:
            self.assertFalse(manager.persistable(key), key)
        turn_env = {
            'PATH': '/usr/bin',
            task_processes.TASK_DIR_ENV: str(state / 'runs' / 'om_1'),
            task_processes.OWNER_TOPIC_ENV: 'T569',
            task_processes.OWNER_JOB_ENV: '#42',
        }
        cleaned = manager.outside_turn(turn_env)
        self.assertNotIn(task_processes.OWNER_TOPIC_ENV, cleaned)
        self.assertNotIn(task_processes.OWNER_JOB_ENV, cleaned)

        # memguard.spawn_daemon strips COVEY_OWNER_* when launching the daemon.
        captured = {}

        def fake_popen(*args, **kwargs):
            captured['env'] = kwargs.get('env')
            return SimpleNamespace(pid=1)

        with mock.patch.dict(os.environ, turn_env, clear=False), \
                mock.patch.object(memguard.subprocess, 'Popen', side_effect=fake_popen):
            memguard.spawn_daemon()
        self.assertNotIn(memguard.TASK_DIR_ENV, captured['env'])
        self.assertNotIn(memguard.OWNER_TOPIC_ENV, captured['env'])
        self.assertNotIn(memguard.OWNER_JOB_ENV, captured['env'])

        # Canonical COVEY_TASK_DIR always beats legacy LARK_BRIDGE_TASK_DIR regardless of environ ordering.
        probe_file = self.run_dir / 'probe-env.dat'
        probe_file.write_bytes(b'ok\n')
        guard, _ = self._make_guard(probe_file)
        with mock.patch.object(guard.reader, 'read', return_value=b'LARK_BRIDGE_TASK_DIR=/old\0COVEY_TASK_DIR=/new\0'):
            self.assertEqual(guard.env_markers(12345)['task_dir'], '/new')
        with mock.patch.object(guard.reader, 'read', return_value=b'LARK_BRIDGE_TASK_DIR=/old\0'):
            self.assertEqual(guard.env_markers(12345)['task_dir'], '/old')


if __name__ == '__main__':
    unittest.main()
