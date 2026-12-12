from __future__ import annotations

import io
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from covey.service.manager import instance_lock, service_key
from covey.service.boot import boot_health, supervise, watch
from covey.feishu.events import consume_event_stream
from covey.core.process import query
from covey.service.boot import serve
from covey.feishu.events import ConsumerHealth, consumer


class HealthTests(unittest.TestCase):
    def wait_for(self, predicate, timeout=8):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            value = predicate()
            if value:
                return value
            time.sleep(.02)
        self.fail('condition timed out')

    def test_health_protocol_is_bounded_and_read_only(self):
        name = 'test-health-' + str(os.getpid())
        sock = instance_lock(name)
        stop = threading.Event()
        thread = threading.Thread(target=serve, args=(sock, lambda: {'status': 'ready'}, stop))
        thread.start()
        try:
            # serve() starts listening in its own thread: a query made before that is refused, not answered.
            self.assertEqual(self.wait_for(lambda: query(name)), {'status': 'ready'})
            self.assertIsNone(query(name + '-missing', timeout=.01))
        finally:
            stop.set()
            thread.join(2)
            sock.close()

    def test_quiet_ready_consumer_is_healthy_and_errors_are_redacted(self):
        health = ConsumerHealth('test')
        health.starting(mock.Mock(pid=12, poll=lambda: None))
        health.stderr('[event] ready event_key=another')
        self.assertFalse(health.snapshot()['ready'])
        health.stderr('[event] ready event_key=test')
        health.started -= 86400
        self.assertTrue(health.snapshot()['ready'])
        self.assertIsNone(health.snapshot()['last_event_age_seconds'])
        health.stderr('{"error":{"type":"auth","message":"secret-token"}}')
        snapshot = health.snapshot()
        self.assertFalse(snapshot['ready'])
        self.assertEqual(snapshot['error'], 'auth')
        self.assertNotIn('secret-token', json.dumps(snapshot))

    def run_consumer(self, code, *, timeout=.3):
        key = 'test-' + self.id()
        stop = threading.Event()
        processes, events = [], []
        thread = threading.Thread(target=consume_event_stream, kwargs={
            'argv': [sys.executable, '-B', '-u', '-c', code, 'consume', key],
            'start_log': '', 'exit_label': key, 'shutdown': stop,
            'set_process': lambda proc: processes.append(proc) if proc else None,
            'handle_event': events.append, 'log': lambda _: None, 'restart_delay': .01,
            'ready_timeout': timeout, 'handler_error_label': 'test'})
        thread.start()

        def cleanup():
            stop.set()
            thread.join(15)
            self.assertFalse(thread.is_alive())
            self.assertTrue(all(proc.poll() is not None for proc in processes))
        self.addCleanup(cleanup)
        return key, processes, events

    def test_stuck_startup_replaces_only_consumer(self):
        key, processes, _ = self.run_consumer('import time; time.sleep(60)')
        self.wait_for(lambda: len(processes) >= 2)
        self.assertIsNotNone(processes[0].poll())
        self.assertGreater(consumer(key).snapshot()['restarts'], 0)

    def test_killed_consumer_recovers_and_silence_does_not_restart(self):
        code = "import sys,time; print('[event] ready event_key='+sys.argv[-1],file=sys.stderr,flush=True); time.sleep(60)"
        key, processes, _ = self.run_consumer(code)
        self.wait_for(lambda: consumer(key).snapshot()['ready'])
        time.sleep(.7)
        self.assertEqual(len(processes), 1)
        os.kill(processes[0].pid, signal.SIGKILL)
        self.wait_for(lambda: len(processes) == 2 and consumer(key).snapshot()['ready'])

    def test_bad_events_do_not_kill_reader_and_timing_is_collected(self):
        code = ("import sys,time; print('[event] ready event_key='+sys.argv[-1],file=sys.stderr,flush=True); "
                "print('bad-json'); print('[]'); print('{\"type\":\"test\"}',flush=True); time.sleep(60)")
        key, _, events = self.run_consumer(code)
        self.wait_for(lambda: len(events) == 1)
        self.assertEqual(consumer(key).snapshot()['handler_ms']['samples'], 1)

    def test_boot_watchdog_exposes_waiting_mount_without_nas_io(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'boot.json'
            config.write_text(json.dumps({'enabled': True, 'devbox_id': 'test-job',
                                          'root': '/missing/services', 'mountpoint': '/missing'}))
            stop = threading.Event()
            # The host's PID 1 may be another user's (CI runners): its environment is not what is under test.
            patch = mock.patch('covey.service.boot.hosting_job', return_value='test-job')
            patch.start()
            self.addCleanup(patch.stop)
            thread = threading.Thread(target=watch, args=(config,), kwargs={'stop': stop, 'interval': .02})
            thread.start()
            try:
                report = self.wait_for(lambda: (h if (h := boot_health(config)) and h['state'] == 'waiting_mount' else None))
                self.assertEqual(report['mode'], 'standalone')
                self.assertLess(report['lag'], 1)
            finally:
                stop.set()
                thread.join(3)

    def test_unreadable_init_environment_leaves_the_host_unknown_and_the_watchdog_retrying(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'boot.json'
            config.write_text(json.dumps({'enabled': True, 'devbox_id': 'test-job', 'root': tmp, 'mountpoint': '/'}))
            stop = threading.Event()
            with mock.patch('covey.service.boot.hosting_job', side_effect=PermissionError(13, 'denied')):
                thread = threading.Thread(target=watch, args=(config,), kwargs={'stop': stop, 'interval': .02})
                thread.start()
                try:
                    report = self.wait_for(lambda: (h if (h := boot_health(config)) and h['state'] == 'retrying' else None))
                    self.assertEqual(report['error'], 'PermissionError')
                finally:
                    stop.set()
                    thread.join(3)

    def test_outer_loop_survives_unexpected_watchdog_exception(self):
        with mock.patch('covey.service.boot.watch', side_effect=[RuntimeError('fault'), None]) as run:
            supervise('/unused', interval=.001)
        self.assertEqual(run.call_count, 2)

    def test_unresponsive_manager_uses_only_previously_verified_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'boot.json'
            config.write_text(json.dumps({'enabled': True, 'devbox_id': 'test-job',
                                          'root': tmp, 'mountpoint': '/', 'watchdog_seconds': 0}))
            stop = threading.Event()
            identity = {'pid': 987654321, 'start_ticks': '123', 'boot_id': 'test'}
            with mock.patch('covey.service.boot.manager_health', side_effect=[{'process': identity, 'lag': 0}, None]), \
                 mock.patch('covey.service.boot.process_matches', return_value=True), \
                 mock.patch('covey.service.boot.hosting_job', return_value='test-job'), \
                 mock.patch('covey.service.boot.os.kill', side_effect=lambda *_: stop.set()) as kill, \
                 mock.patch('covey.service.boot.subprocess.Popen') as spawn:
                watch(config, stop=stop, interval=.001)
            kill.assert_called_once_with(identity['pid'], signal.SIGTERM)
            spawn.assert_not_called()

    def test_doctor_rejects_process_only_and_wrong_generation(self):
        from covey.service.doctor import diagnose
        from covey.service.manager import process_identity, register, save

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root)
            identity = process_identity(os.getpid())
            save(root / 'status' / (service_key(state) + '.json'), {'process': identity, 'generation': 0})
            with mock.patch('covey.service.doctor.manager_health', return_value={'process': identity, 'lag': 0}), \
                 mock.patch('covey.service.doctor.query', return_value={'process': identity, 'status': 'ready'}):
                report = diagnose(root, check_events=False)
                self.assertEqual(report['runtime_status'], 'degraded')
                save(root / 'status' / (service_key(state) + '.json'), {'process': identity, 'generation': manifest['generation']})
                report = diagnose(root, check_events=False)
                self.assertEqual(report['runtime_status'], 'ready')
                self.assertEqual(report['status'], 'degraded')  # no outer supervisor


    def test_doctor_says_where_each_service_locks_and_on_what_file_system(self):
        """The report said nothing of COVEY_LOCK_ROOT or the file systems under the locks (T1136, from T1135's survey): each
        service's row has them now, its lock directory looked at and never made, and it never changes a status."""
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            mountinfo = root / 'mountinfo'
            mountinfo.write_text(
                '22 1 0:20 / / rw - overlay overlay rw\n'
                f'30 22 0:40 / {root}/cloud rw,relatime - nfs4 server:/ rw\n'
                f'31 22 0:41 / {root}/ram\\040disk rw - tmpfs shm rw\n')
            self.assertEqual([doctor.filesystem(path, mountinfo) for path in
                              (root / 'cloud' / 'state', root / 'ram disk' / 'locks', root / 'cloudy', root / 'cloud')],
                             ['nfs4', 'tmpfs', 'overlay', 'nfs4'])
            self.assertIsNone(doctor.filesystem(root, root / 'gone'))
            locks = root / 'locks'
            manifest = {'state_dir': str(root / 'state'), 'environment': {'LARK_BRIDGE_LOCK_ROOT': str(locks)}}
            self.assertEqual(doctor.locks_row(manifest)['lock_dir'], 'missing')
            self.assertFalse(locks.exists())
            locks.mkdir()
            locks.chmod(0o755)
            self.assertTrue(doctor.locks_row(manifest)['lock_dir'].startswith('not private'))
            locks.chmod(0o700)
            self.assertEqual(doctor.locks_row(manifest)['lock_dir'], 'private')
            state = root / 'state'
            registered = register(root, state, [sys.executable, '-c', 'pass'], workdir=root)
            identity = process_identity(os.getpid())
            save(root / 'status' / (service_key(state) + '.json'), {'process': identity, 'generation': registered['generation']})
            with mock.patch.object(doctor, 'manager_health', return_value={'process': identity, 'lag': 0}), \
                    mock.patch.object(doctor, 'query', return_value={'process': identity, 'status': 'ready'}):
                report = doctor.diagnose(root, check_events=False)
            self.assertEqual(report['runtime_status'], 'ready')
            row = report['services'][0]['locks']
            self.assertEqual((row['lock_root'], row['state_fs']), (None, doctor.filesystem(state)))
            self.assertNotIn('lock_dir', row)

    def test_doctor_fails_on_a_permission_variable_kept_in_the_manifest(self):
        # LARK_BRIDGE_CODEX_SANDBOX and LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS are no longer read
        # (core/ignored_env.py): a manifest keeping one that restricted runs looser than registered.
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        identity = process_identity(os.getpid())
        cases = (({}, []), ({'LARK_BRIDGE_CODEX_SANDBOX': 'danger-full-access',
                             'LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS': '1', 'LARK_CLAUDE_BRIDGE_MODEL': 'x'}, []),
                 ({'LARK_BRIDGE_CODEX_SANDBOX': 'workspace-write'}, ['LARK_BRIDGE_CODEX_SANDBOX=workspace-write']),
                 ({'LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS': 'no'}, ['LARK_CLAUDE_BRIDGE_SKIP_PERMISSIONS=no']))
        for environment, flagged in cases:
            with self.subTest(environment=environment), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state = root / 'state'
                manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root, environment=environment)
                save(root / 'status' / (service_key(state) + '.json'),
                     {'process': identity, 'generation': manifest['generation']})
                with mock.patch.object(doctor, 'manager_health', return_value={'process': identity, 'lag': 0}), \
                        mock.patch.object(doctor, 'query', return_value={'process': identity, 'status': 'ready'}), \
                        mock.patch.object(sys, 'argv', ['covey_doctor.py', '--root', str(root), '--skip-events',
                                                        '--runtime-only']), \
                        mock.patch('sys.stdout', new_callable=io.StringIO) as out, \
                        mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                    code = doctor.main()
                row = json.loads(out.getvalue())['services'][0]
                self.assertEqual([line.split(' ', 1)[0] for line in row.get('permission_env', [])], flagged)
                self.assertEqual((code, row['status']), (2, 'degraded') if flagged else (0, 'ready'))
                for name in flagged:  # What to do, on stderr too.
                    self.assertIn(f"service {row['id']}: {name} is no longer read", err.getvalue())
                    self.assertIn('unset it and put --', err.getvalue())
                self.assertEqual(bool(err.getvalue()), bool(flagged))

    def test_the_report_lists_what_the_person_still_has_to_add_and_it_changes_no_status(self):
        # 'todo' of each service row: the event channel still a lark-cli consumer, 飞书应用待补 from app-setup/state.json
        # (no network). Only said.
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        identity = process_identity(os.getpid())
        cases = (
            ('sdk and nothing to add', True, None, []),
            ('lark-cli event consumers', False, None,
             ['事件通道当前是 lark-cli 消费进程；装好 lark-oapi 和 cryptography 且用本地 keychain 凭据后会自动切到飞书 SDK']),
            ('app still lacks things', True, ['scope:im:message', 'event:im.message.receive_v1'],
             ['飞书应用还缺 2 项：权限 im:message（撤回消息）、事件 im.message.receive_v1（收消息）；'
              '私聊里的「飞书应用待补」卡点「扫码自动补齐」，或照 docs/feishu-app.md 补']))
        for name, sdk_on, lacking, expected in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state = root / 'state'
                manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root)
                save(root / 'status' / (service_key(state) + '.json'), {'process': identity, 'generation': manifest['generation']})
                if lacking is not None:
                    (state / 'app-setup').mkdir(parents=True)
                    (state / 'app-setup' / 'state.json').write_text(json.dumps({'lacking': lacking}))
                health = {'process': identity, 'status': 'ready', **({'event_transport': 'sdk'} if sdk_on else {})}
                with mock.patch.object(doctor, 'manager_health', return_value={'process': identity, 'lag': 0}), \
                        mock.patch.object(doctor, 'query', return_value=health), \
                        mock.patch.object(doctor.feishu_sdk, 'available', return_value=sdk_on):
                    report = doctor.diagnose(root, check_events=False)
                row = report['services'][0]
                self.assertEqual(row['todo'], expected)
                self.assertEqual((row['status'], report['runtime_status']), ('ready', 'ready'))

    def test_a_stopped_service_s_permission_variable_fails_the_full_report_only(self):
        # r4 review C1: --runtime-only (the deploy's post-check) counts only running services' permission variables,
        # as the deploy's pre-check does; a stopped service's is said on stderr and fails the full report.
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        identity = process_identity(os.getpid())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root)
            save(root / 'status' / (service_key(state) + '.json'),
                 {'process': identity, 'generation': manifest['generation']})
            old = register(root, root / 'old-state', [sys.executable, '-c', 'pass'], workdir=root, profile='old',
                           environment={'LARK_BRIDGE_CODEX_SANDBOX': 'workspace-write'})
            path = root / 'services' / (old['id'] + '.json')
            path.write_text(json.dumps({**json.loads(path.read_text()), 'desired_state': 'stopped'}))
            for argv, expected in ((['--runtime-only'], 0), ([], 2)):
                with self.subTest(argv=argv), \
                        mock.patch.object(doctor, 'manager_health', return_value={'process': identity, 'lag': 0}), \
                        mock.patch.object(doctor, 'query', return_value={'process': identity, 'status': 'ready'}), \
                        mock.patch.object(doctor, 'boot_report', return_value={'status': 'ready'}), \
                        mock.patch.object(sys, 'argv', ['covey_doctor.py', '--root', str(root), '--skip-events',
                                                        *argv]), \
                        mock.patch('sys.stdout', new_callable=io.StringIO) as out, \
                        mock.patch('sys.stderr', new_callable=io.StringIO) as err:
                    code = doctor.main()
                report = json.loads(out.getvalue())
                rows = {row['id']: row for row in report['services']}
                self.assertEqual((code, report['runtime_status'], report['status']), (expected, 'ready', 'degraded'))
                self.assertEqual((rows[manifest['id']]['status'], rows[old['id']]['status']), ('ready', 'stopped'))
                self.assertEqual([line.split(' ', 1)[0] for line in rows[old['id']]['permission_env']],
                                 ['LARK_BRIDGE_CODEX_SANDBOX=workspace-write'])
                self.assertIn(f"service {old['id']}: LARK_BRIDGE_CODEX_SANDBOX=workspace-write is no longer read",
                              err.getvalue())

    def test_doctor_reports_sustained_web_sync_failures_without_blocking_runtime_only(self):
        from covey.app.health import bridge_snapshot
        from covey.app.runtime import Runtime
        from covey.app.web.web_push_client import WebError
        from covey.app.web.web_sync import WebSync
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        identity = process_identity(os.getpid())
        now = 1_795_600_000.0
        runtime = Runtime(script_path=Path(__file__), log_sink=lambda _: None)
        env = mock.Mock(state_dir=None)
        sync = WebSync(runtime, env)
        for n in range(1, 13):
            sync.note_loop_error('push', n, WebError('http 500', 500), now=now - 1200 + n * 30)
            sync.note_loop_error('touch', n, WebError('http 500', 500), now=now - 900 + n * 30)
        snap = bridge_snapshot(runtime, {})
        self.assertEqual(snap['web_sync']['loops']['push']['failures'], 12)
        self.assertEqual(snap['web_sync']['loops']['push']['last_error'], 'WebError: http 500')

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'harness-cli_demo'
            manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root,
                                environment={'COVEY_WEB_CONFIG': str(state / 'web' / 'web.json')})
            save(root / 'status' / (service_key(state) + '.json'),
                 {'process': identity, 'generation': manifest['generation']})
            live_health = {'process': identity, 'status': 'ready', 'web_sync': snap['web_sync']}
            with mock.patch.object(doctor, 'manager_health', return_value={'process': identity, 'lag': 0}), \
                    mock.patch.object(doctor, 'query', return_value=live_health), \
                    mock.patch.object(doctor, 'boot_report', return_value={'status': 'ready', 'mode': 'systemd-user'}), \
                    mock.patch.object(doctor.time, 'time', return_value=now):
                # Full doctor fails (exit 2) and flags web_sync as degraded; --runtime-only stays 0.
                for argv, want_code in (([], 2), (['--runtime-only'], 0)):
                    with mock.patch.object(sys, 'argv', ['covey_doctor.py', '--root', str(root), '--skip-events', *argv]), \
                            mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                        code = doctor.main()
                    report = json.loads(out.getvalue())
                    self.assertEqual(code, want_code)
                    self.assertEqual(report['runtime_status'], 'ready')
                    self.assertEqual(report['status'], 'degraded')
                    ws = report['services'][0]['web_sync']
                    self.assertEqual(ws['status'], 'degraded')
                    self.assertEqual(ws['source'], 'health')
                    self.assertEqual(ws['failing']['push']['failures'], 12)
                    self.assertEqual(ws['failing']['touch']['failures'], 12)
                    self.assertEqual(ws['problems'][0]['level'], 'fault')
                    self.assertIn('http 500', ws['problems'][0]['what'])
                    self.assertIn('数据库迁移', ws['problems'][0]['next'])
                    self.assertIn('web/deploy/', ws['problems'][0]['next'])

                # Terminal summary never reports "都正常" while web sync is continuously failing.
                with mock.patch.object(sys, 'argv', ['covey_doctor.py', '--root', str(root), '--skip-events', '--summary']), \
                        mock.patch('sys.stdout', new_callable=io.StringIO) as out:
                    code = doctor.main()
                summary = out.getvalue()
                self.assertEqual(code, 2)
                self.assertNotIn('结论：都正常', summary)
                self.assertIn('结论：机器人在运行；有 1 项要看', summary)
                self.assertIn('✗ 网页同步持续失败：push 连续失败 12 次', summary)
                self.assertIn('touch 连续失败 12 次', summary)

            # Duration threshold (2 failures lasting >= 5 minutes) also triggers fault.
            slow_row = doctor.web_sync_row(
                manifest,
                {'web_sync': {'enabled': True, 'loops': {
                    'push': {'failures': 2, 'failing_since': now - 360, 'last_error': 'WebError: TimeoutError'},
                }}},
                now=now,
            )
            self.assertEqual(slow_row['status'], 'degraded')
            self.assertEqual(slow_row['problems'][0]['level'], 'fault')

            # Low retry count (3-9 failures, < 5 minutes) yields a warning note without marking degraded.
            warn_row = doctor.web_sync_row(
                manifest,
                {'web_sync': {'enabled': True, 'loops': {
                    'push': {'failures': 4, 'failing_since': now - 40, 'last_error': 'WebError: http 502'},
                }}},
                now=now,
            )
            self.assertEqual(warn_row['status'], 'warning')
            self.assertEqual(warn_row['problems'][0]['level'], 'note')

            # Once loops recover, doctor returns ready again.
            sync.note_loop_ok('push', now=now + 10)
            sync.note_loop_ok('touch', now=now + 10)
            ok_row = doctor.web_sync_row(manifest, {'web_sync': bridge_snapshot(runtime, {})['web_sync']}, now=now + 10)
            self.assertEqual(ok_row['status'], 'ready')
            self.assertEqual(ok_row['problems'], [])

    def test_doctor_web_sync_log_fallback_detects_older_bridge_and_clears_on_recovery_or_restart(self):
        from datetime import datetime, timezone
        from covey.service import doctor

        now = datetime(2026, 12, 6, 6, 10, 0, tzinfo=timezone.utc).timestamp()
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            manifest = {'state_dir': str(state), 'environment': {'COVEY_WEB_CONFIG': str(state / 'web.json')}}
            log = state / 'bridge.log'
            log.write_text(
                '[2026-12-06T05:02:02.000+00:00] bridge started pid=100 generation=20 release=8832b049\n'
                '[2026-12-06T05:55:00.000+00:00] web sync push failed (10): WebError: http 500\n'
                '[2026-12-06T06:06:40.000+00:00] web sync push failed (120): WebError: http 500\n'
                '[2026-12-06T06:09:11.000+00:00] web sync touch failed (120): WebError: http 500\n',
                encoding='utf-8',
            )
            found = doctor.web_sync_row(manifest, {'status': 'ready'}, now=now)
            self.assertEqual(found['status'], 'degraded')
            self.assertEqual(found['source'], 'log')
            self.assertEqual(found['failing']['push']['failures'], 120)
            self.assertEqual(found['failing']['touch']['failures'], 120)

            # Recovery clears both channels.
            with log.open('a', encoding='utf-8') as out:
                out.write('[2026-12-06T06:09:40.000+00:00] web sync push recovered\n')
                out.write('[2026-12-06T06:09:41.000+00:00] web sync touch recovered\n')
            self.assertIsNone(doctor.web_sync_row(manifest, {'status': 'ready'}, now=now))

            # Restart resets prior failures so stale pre-restart errors never false-alarm.
            with log.open('a', encoding='utf-8') as out:
                out.write('[2026-12-06T06:09:45.000+00:00] web sync push failed (50): WebError: http 500\n')
                out.write('[2026-12-06T06:09:50.000+00:00] bridge started pid=200 generation=21 release=9999aaaa\n')
            self.assertIsNone(doctor.web_sync_row(manifest, {'status': 'ready'}, now=now))

    def test_agy_tools_left_out_surfaces_in_health_snapshot_and_doctor_without_blocking_runtime_ready(self):
        from types import SimpleNamespace
        from covey.app.health import bridge_snapshot
        from covey.core import agy_tools
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            state.mkdir()
            runtime = SimpleNamespace(
                feishu_enabled=False,
                channels=None,
                connection_health={},
                web_sync_health=None,
                availability_health='ok',
                shutdown=threading.Event(),
                jobs=SimpleNamespace(queue=SimpleNamespace(qsize=lambda: 0)),
            )
            # Clean state omits agy_tools_left_out completely.
            clean_snap = bridge_snapshot(runtime, {}, state_dir=state)
            self.assertNotIn('agy_tools_left_out', clean_snap)
            self.assertEqual(clean_snap['status'], 'ready')

            # Persisted alert surfaces in both bridge_snapshot and doctor.diagnose without flipping runtime_status.
            agy_tools.record_left_out(
                state,
                topic_id='butler-1',
                role='butler',
                server='bridge',
                missing=['topic_start'],
                listed_count=22,
                conversation='11111111-2222-3333-4444-555555555555',
            )
            snap = bridge_snapshot(runtime, {}, state_dir=state)
            self.assertEqual(snap['status'], 'ready')
            self.assertEqual(len(snap['agy_tools_left_out']), 1)
            self.assertEqual(snap['agy_tools_left_out'][0]['core_missing'], ['topic_start'])

            manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root)
            identity = process_identity(os.getpid())
            save(root / 'status' / (service_key(state) + '.json'), {'process': identity, 'generation': manifest['generation']})
            with mock.patch('covey.service.doctor.manager_health', return_value={'process': identity, 'lag': 0}), \
                 mock.patch('covey.service.doctor.query', return_value={'process': identity, 'status': 'ready'}):
                report = doctor.diagnose(root, check_events=False)
            self.assertEqual(report['runtime_status'], 'ready')
            self.assertEqual(report['services'][0]['agy_tools_left_out']['items'][0]['missing'], ['topic_start'])

            # Recovery clears both snapshot and doctor rows.
            self.assertTrue(agy_tools.clear_left_out(state, 'butler-1'))
            self.assertNotIn('agy_tools_left_out', bridge_snapshot(runtime, {}, state_dir=state))
            self.assertIsNone(doctor.agy_tools_row(state))

    def test_project_memory_waterline_surfaces_in_health_snapshot_and_doctor_without_degrading(self):
        from types import SimpleNamespace
        from covey.app.health import bridge_snapshot
        from covey.core import project_memory, projects
        from covey.service import doctor
        from covey.service.manager import process_identity, register, save

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            state.mkdir()
            runtime = SimpleNamespace(
                feishu_enabled=False,
                channels=None,
                connection_health={},
                web_sync_health=None,
                availability_health='ok',
                shutdown=threading.Event(),
                jobs=SimpleNamespace(queue=SimpleNamespace(qsize=lambda: 0)),
            )
            clean = bridge_snapshot(runtime, {}, state_dir=state)
            self.assertNotIn('project_memory', clean)
            self.assertIsNone(doctor.project_memory_row(state))

            now = time.time()
            projects.create(state, projects.new_record(chat_id='oc_dm', name='超限专项', project_id='pm0001', now=now - 3600))
            for i in range(51):
                project_memory.add(state, 'pm0001', f'条目 {i}', 'fact', now=now - 3600 + i)
            done_rec = projects.new_record(chat_id='oc_dm', name='待归档结项', project_id='pm0002', now=now - 86400)
            done_rec['state'] = projects.DONE
            projects.create(state, done_rec)
            project_memory.add(state, 'pm0002', '遗留结论', 'fact', now=now - 86400)

            snap = bridge_snapshot(runtime, {}, state_dir=state)
            self.assertEqual(snap['status'], 'ready')
            self.assertEqual(snap['project_memory']['over_waterline_count'], 1)
            self.assertEqual(snap['project_memory']['needs_archive_count'], 1)

            manifest = register(root, state, [sys.executable, '-c', 'pass'], workdir=root)
            identity = process_identity(os.getpid())
            save(root / 'status' / (service_key(state) + '.json'), {'process': identity, 'generation': manifest['generation']})
            with mock.patch('covey.service.doctor.manager_health', return_value={'process': identity, 'lag': 0}), \
                 mock.patch('covey.service.doctor.query', return_value={'process': identity, 'status': 'ready'}):
                report = doctor.diagnose(root, check_events=False)
            self.assertEqual(report['runtime_status'], 'ready')
            pm = report['services'][0]['project_memory']
            self.assertEqual(pm['over_waterline'][0]['project_id'], 'pm0001')
            self.assertEqual(pm['needs_archive'][0]['project_id'], 'pm0002')

    def test_bridge_snapshot_survives_early_startup_with_plugin_static_view(self):
        from covey.app.health import bridge_snapshot
        from covey.app.unified import UnifiedBridgeApp
        from covey.core.plugin_inject import PluginStaticView

        repo_root = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / 'state'
            work = root / 'work'
            state.mkdir()
            work.mkdir()
            app = UnifiedBridgeApp(script_path=repo_root / 'bin' / 'covey_bridge.py')
            args = app.build_parser().parse_args(['--workdir', str(work), '--state-dir', str(state), '--profile', 'demo'])
            ctx = app.build_context(args)
            self.assertIsInstance(app.runtime.plugins, PluginStaticView)
            self.assertEqual(app.runtime.plugins.health_snapshot(), {})

            # Immediately after build_context (before _start_plugins and workers start), bridge_snapshot succeeds.
            snap = bridge_snapshot(app.runtime, {}, state_dir=ctx.state_dir)
            self.assertEqual(snap['schema_version'], 1)
            self.assertEqual(snap['workers'], {})
            self.assertNotIn('plugins', snap)
            self.assertEqual(snap['status'], 'degraded')
            json.dumps(snap)

            # Defensive guards: missing health_snapshot or a raising plugin snapshot never crashes bridge_snapshot.
            app.runtime.plugins = object()
            self.assertNotIn('plugins', bridge_snapshot(app.runtime, {}, state_dir=ctx.state_dir))

            logs = []
            app.runtime.log_sink = logs.append

            class _BrokenPlugins:
                def health_snapshot(self):
                    raise RuntimeError('supervisor busy')

            app.runtime.plugins = _BrokenPlugins()
            snap_after_err = bridge_snapshot(app.runtime, {}, state_dir=ctx.state_dir)
            self.assertNotIn('plugins', snap_after_err)
            self.assertTrue(any('plugin health snapshot failed: RuntimeError: supervisor busy' in line for line in logs))

    def test_health_serve_isolates_snapshot_error_and_stays_alive(self):
        name = 'test-health-isolate-' + str(os.getpid())
        sock = instance_lock(name)
        stop = threading.Event()
        calls = 0

        def flaky_snapshot():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise AttributeError("'PluginStaticView' object has no attribute 'health_snapshot'")
            if calls == 2:
                return {'bad': object()}  # Triggers json.dumps TypeError
            return {'status': 'ready', 'calls': calls}

        err_buf = io.StringIO()
        with mock.patch('sys.stderr', err_buf):
            thread = threading.Thread(target=serve, args=(sock, flaky_snapshot, stop))
            thread.start()
            try:
                # Wait until serve() is listening by issuing probes until the failing ones run and recovery answers.
                self.assertEqual(self.wait_for(lambda: query(name, timeout=.5)), {'status': 'ready', 'calls': 3})
                self.assertTrue(thread.is_alive())
            finally:
                stop.set()
                thread.join(2)
                sock.close()
        stderr_out = err_buf.getvalue()
        self.assertIn('health snapshot failed: AttributeError:', stderr_out)
        self.assertIn('health snapshot failed: TypeError:', stderr_out)

    def test_health_serve_uses_explicit_log_callback_on_snapshot_error(self):
        name = 'test-health-log-' + str(os.getpid())
        sock = instance_lock(name)
        stop = threading.Event()
        logs = []
        calls = 0

        def flaky_snapshot():
            nonlocal calls
            calls += 1
            if calls == 1:
                raise RuntimeError('transient glitch')
            return {'status': 'ready', 'calls': calls}

        thread = threading.Thread(target=serve, args=(sock, flaky_snapshot, stop), kwargs={'log': logs.append})
        thread.start()
        try:
            self.assertEqual(self.wait_for(lambda: query(name, timeout=.5)), {'status': 'ready', 'calls': 2})
            self.assertTrue(thread.is_alive())
        finally:
            stop.set()
            thread.join(2)
            sock.close()
        self.assertTrue(any('health snapshot failed: RuntimeError: transient glitch' in line for line in logs))


if __name__ == '__main__':
    unittest.main()
