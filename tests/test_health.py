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
            guard = threading.Timer(5.0, stop.set)
            guard.daemon = True
            guard.start()
            try:
                with mock.patch('covey.service.boot.mounted', return_value=True), \
                     mock.patch('covey.service.boot.manager_health', side_effect=[{'process': identity, 'lag': 0}, None]), \
                     mock.patch('covey.service.boot.process_matches', return_value=True), \
                     mock.patch('covey.service.boot.hosting_job', return_value='test-job'), \
                     mock.patch('covey.service.boot.os.kill', side_effect=lambda *_: stop.set()) as kill, \
                     mock.patch('covey.service.boot.subprocess.Popen') as spawn:
                    watch(config, stop=stop, interval=.001)
            finally:
                guard.cancel()
            kill.assert_called_once_with(identity['pid'], signal.SIGTERM)
            spawn.assert_not_called()

    def test_mounted_fallback_without_mountinfo_and_watch_cleans_socket(self):
        from covey.service.boot import boot_address, mounted
        with mock.patch('covey.service.boot.Path.exists', return_value=False), \
             mock.patch('covey.service.boot.sys.platform', 'darwin'), \
             mock.patch('covey.service.boot.os.path.ismount', side_effect=lambda p: p == '/'):
            self.assertTrue(mounted('/tmp/sub', '/'))
            self.assertFalse(mounted('/missing/services', '/missing'))
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / 'boot.json'
            config.write_text(json.dumps({'enabled': False, 'devbox_id': 'test-job',
                                          'root': tmp, 'mountpoint': '/'}))
            addr = boot_address(config)
            watch(config, stop=threading.Event(), interval=.01)
            if isinstance(addr, str) and not addr.startswith('\0'):
                self.assertFalse(Path(addr).exists())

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


class BridgeSnapshotWaterlineTests(unittest.TestCase):
    FAKE_CONSUMERS = {
        'im.message.receive_v1': {'ready': True, 'handling_seconds': 0},
        'card.action.trigger': {'ready': True, 'handling_seconds': 0},
    }

    def setUp(self):
        self._shutdowns = []
        self._states = []

    def tearDown(self):
        from covey.app import health
        for ev in self._shutdowns:
            if hasattr(ev, 'set'):
                ev.set()
        stop = getattr(health, 'stop_waterline_refreshers', None)
        if callable(stop):
            for state in self._states:
                stop(state, timeout=2.0)

    def _runtime(self, state_dir, *, shutdown=None, omit_shutdown=False):
        from types import SimpleNamespace
        if not omit_shutdown and shutdown is None:
            shutdown = threading.Event()
        if shutdown is not None:
            self._shutdowns.append(shutdown)
        if state_dir is not None:
            self._states.append(state_dir)
        attrs = {
            'state_dir': state_dir,
            'connection_health': {'status': 'connected'},
            'availability_health': 'configured',
            'jobs': SimpleNamespace(queue=SimpleNamespace(qsize=lambda: 0)),
            'worker_health': {},
        }
        if not omit_shutdown:
            attrs['shutdown'] = shutdown
        return SimpleNamespace(**attrs)

    def _wait_for(self, predicate, timeout=3.0):
        until = time.monotonic() + timeout
        while time.monotonic() < until:
            value = predicate()
            if value:
                return value
            time.sleep(0.01)
        self.fail('condition timed out')

    def test_cold_start_and_slow_disk_never_block_or_scan_synchronously(self):
        from covey.app import health

        entered = threading.Event()
        release = threading.Event()
        caller_tids = set()
        diag_tids = []
        diag_payload = {
            'thresholds': {'active_entries': 50, 'paused_days': 7.0},
            'scanned': 3,
            'over_waterline_count': 1,
            'needs_archive_count': 1,
            'flagged_count': 2,
            'over_waterline': [{'project_id': 'p00010', 'name': 'A', 'active_entries': 55}],
            'needs_archive': [{'project_id': 'p00011', 'name': 'B', 'active_entries': 2}],
        }

        def slow_diag(_state):
            diag_tids.append(threading.get_ident())
            entered.set()
            release.wait(0.15)
            return dict(diag_payload)

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            rt = self._runtime(state)
            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=slow_diag):
                try:
                    # Cold start: concurrent probes must return immediately without scanning on caller thread
                    # or spawning duplicate background refreshers.
                    barrier = threading.Barrier(4)
                    concurrent_results = []

                    def probe_worker():
                        caller_tids.add(threading.get_ident())
                        barrier.wait(2.0)
                        t0 = time.perf_counter()
                        snap = health.bridge_snapshot(rt, {})
                        concurrent_results.append((snap, (time.perf_counter() - t0) * 1000.0))

                    probe_threads = [threading.Thread(target=probe_worker) for _ in range(4)]
                    for t in probe_threads:
                        t.start()
                    for t in probe_threads:
                        t.join(2.0)
                        self.assertFalse(t.is_alive())
                    self.assertEqual(len(concurrent_results), 4)
                    for first, first_ms in concurrent_results:
                        self.assertEqual(first['status'], 'ready')
                        self.assertNotIn('project_memory', first)
                        self.assertLess(first_ms, 5.0)
                    self.assertTrue(entered.wait(2.0))

                    # Repeated probes while background refresh is blocked: single instance, pure memory read, <5ms.
                    for _ in range(5):
                        t0 = time.perf_counter()
                        snap = health.bridge_snapshot(rt, {})
                        elapsed_ms = (time.perf_counter() - t0) * 1000.0
                        self.assertEqual(snap['status'], 'ready')
                        self.assertNotIn('project_memory', snap)
                        self.assertLess(elapsed_ms, 5.0)

                    self.assertEqual(len(diag_tids), 1)
                    self.assertTrue(caller_tids.isdisjoint(diag_tids))

                    # Once background scan finishes, subsequent probes expose the exact contract purely from memory.
                    release.set()
                    ready = self._wait_for(
                        lambda: (s if 'project_memory' in (s := health.bridge_snapshot(rt, {})) else None)
                    )
                    self.assertEqual(ready['status'], 'ready')
                    self.assertEqual(ready['project_memory'], diag_payload)
                    t0 = time.perf_counter()
                    cached = health.bridge_snapshot(rt, {})
                    cached_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertEqual(cached['project_memory'], diag_payload)
                    self.assertLess(cached_ms, 5.0)
                    self.assertEqual(len(diag_tids), 1)
                finally:
                    release.set()

    def test_expired_snapshot_and_refresh_errors_preserve_safe_value_without_sync_scan(self):
        from covey.app import health

        v1 = {
            'thresholds': {'active_entries': 50, 'paused_days': 7.0},
            'scanned': 2,
            'over_waterline_count': 1,
            'needs_archive_count': 0,
            'flagged_count': 1,
            'over_waterline': [{'project_id': 'p00001', 'name': 'Big', 'active_entries': 60}],
            'needs_archive': [],
        }
        clean = {
            'thresholds': {'active_entries': 50, 'paused_days': 7.0},
            'scanned': 2,
            'over_waterline_count': 0,
            'needs_archive_count': 0,
            'flagged_count': 0,
            'over_waterline': [],
            'needs_archive': [],
        }
        call_count = 0
        error_happened = threading.Event()
        third_entered = threading.Event()
        third_release = threading.Event()
        third_done = threading.Event()
        diag_tids = []

        def flaky_diag(_state):
            nonlocal call_count
            diag_tids.append(threading.get_ident())
            call_count += 1
            if call_count == 1:
                return dict(v1)
            if call_count == 2:
                error_happened.set()
                raise OSError('simulated storage hiccup')
            if call_count == 3:
                third_entered.set()
                third_release.wait(0.15)
                third_done.set()
                return dict(clean)
            return dict(clean)

        with tempfile.TemporaryDirectory() as tmp1, tempfile.TemporaryDirectory() as tmp2:
            state_ok = Path(tmp1)
            state_err = Path(tmp2)
            rt_ok = self._runtime(state_ok)
            rt_err = self._runtime(state_err)
            caller_tid = threading.get_ident()

            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch.object(health, 'WATERLINE_REFRESH_SECONDS', 0.02, create=True), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=flaky_diag):
                try:
                    health.bridge_snapshot(rt_ok, {})
                    warmed = self._wait_for(
                        lambda: (s if 'project_memory' in (s := health.bridge_snapshot(rt_ok, {})) else None)
                    )
                    self.assertEqual(warmed['project_memory']['flagged_count'], 1)

                    # 2nd refresh raises OSError; 3rd refresh enters and blocks past the 20ms refresh window (expired).
                    self._wait_for(lambda: (health.bridge_snapshot(rt_ok, {}), error_happened.is_set())[1])
                    self._wait_for(lambda: (health.bridge_snapshot(rt_ok, {}), third_entered.is_set())[1])
                    time.sleep(0.03)  # Snapshot is now older than WATERLINE_REFRESH_SECONDS while refresh is stalled.

                    t0 = time.perf_counter()
                    stale = health.bridge_snapshot(rt_ok, {})
                    stale_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertEqual(stale['status'], 'ready')
                    self.assertEqual(stale['project_memory'], v1)
                    self.assertLess(stale_ms, 5.0)
                    self.assertNotIn(caller_tid, diag_tids)

                    # Once 3rd refresh returns flagged_count=0, project_memory is omitted again.
                    third_release.set()
                    self.assertTrue(third_done.wait(2.0))
                    cleared = self._wait_for(
                        lambda: (s if 'project_memory' not in (s := health.bridge_snapshot(rt_ok, {})) else None)
                    )
                    self.assertEqual(cleared['status'], 'ready')
                    self.assertNotIn('project_memory', cleared)
                finally:
                    third_release.set()
                    rt_ok.shutdown.set()

            # Cold-start refresh failure must keep status ready, omit project_memory, and never scan synchronously.
            err_seen = threading.Event()

            def always_fail(_state):
                err_seen.set()
                raise RuntimeError('corrupt state')

            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=always_fail):
                t0 = time.perf_counter()
                snap = health.bridge_snapshot(rt_err, {})
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                self.assertEqual(snap['status'], 'ready')
                self.assertNotIn('project_memory', snap)
                self.assertLess(elapsed_ms, 5.0)
                self.assertTrue(err_seen.wait(2.0))
                after = health.bridge_snapshot(rt_err, {})
                self.assertEqual(after['status'], 'ready')
                self.assertNotIn('project_memory', after)

    def test_state_dir_isolation_and_shutdown_lifecycle_for_lightweight_mocks(self):
        from covey.app import health

        done_a = threading.Event()
        done_b = threading.Event()
        calls_by_dir = {}

        def per_dir_diag(state):
            key = os.path.normpath(os.fspath(state))
            calls_by_dir[key] = calls_by_dir.get(key, 0) + 1
            if key.endswith('state-a'):
                done_a.set()
                return {'flagged_count': 1, 'scanned': 1, 'over_waterline_count': 1, 'needs_archive_count': 0,
                        'over_waterline': [{'project_id': 'p1'}], 'needs_archive': []}
            done_b.set()
            return {'flagged_count': 3, 'scanned': 2, 'over_waterline_count': 2, 'needs_archive_count': 1,
                    'over_waterline': [{'project_id': 'p2'}], 'needs_archive': [{'project_id': 'p3'}]}

        with tempfile.TemporaryDirectory() as root:
            state_a = Path(root) / 'state-a'
            state_b = Path(root) / 'state-b'
            state_c = Path(root) / 'state-c'
            state_d = Path(root) / 'state-d'
            for path in (state_a, state_b, state_c, state_d):
                path.mkdir()

            rt_a = self._runtime(state_a)
            rt_b = self._runtime(state_b)
            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=per_dir_diag):
                health.bridge_snapshot(rt_a, {})
                health.bridge_snapshot(rt_b, {})
                self.assertTrue(done_a.wait(2.0))
                self.assertTrue(done_b.wait(2.0))

                snap_a = self._wait_for(
                    lambda: (s if 'project_memory' in (s := health.bridge_snapshot(rt_a, {}, state_dir=str(state_a) + '/.')) else None)
                )
                snap_b = self._wait_for(
                    lambda: (s if 'project_memory' in (s := health.bridge_snapshot(rt_b, {})) else None)
                )
                self.assertEqual(snap_a['project_memory']['flagged_count'], 1)
                self.assertEqual(snap_b['project_memory']['flagged_count'], 3)
                # Normalized alias for state-a reuses the single cached snapshot within TTL.
                key_a = os.path.normpath(os.fspath(state_a))
                self.assertEqual(calls_by_dir[key_a], 1)

                # One-shot background thread exits cleanly after refreshing (zero resident daemon thread).
                entry_a = health._WATERLINE_CACHE[key_a]
                self._wait_for(lambda: not entry_a.active and entry_a.thread is None)

                # After shutdown, even when TTL expires, no new background refresh thread is started.
                rt_a.shutdown.set()
                with mock.patch.object(health, 'WATERLINE_REFRESH_SECONDS', 0.0, create=True):
                    snap_after_stop = health.bridge_snapshot(rt_a, {})
                self.assertEqual(snap_after_stop['status'], 'degraded')
                self.assertFalse(entry_a.active)
                self.assertEqual(calls_by_dir[key_a], 1)

            # Mock runtime with non-blocking mock shutdown.wait() must not busy-loop, and mock without shutdown works.
            mock_calls = 0
            mock_done = threading.Event()

            def count_diag(_state):
                nonlocal mock_calls
                mock_calls += 1
                mock_done.set()
                return {'flagged_count': 0, 'scanned': 0}

            fake_shutdown = mock.Mock()
            fake_shutdown.is_set.return_value = False
            rt_mock_wait = self._runtime(state_c, shutdown=fake_shutdown)
            rt_no_shutdown = self._runtime(state_d, omit_shutdown=True)
            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=count_diag):
                health.bridge_snapshot(rt_mock_wait, {})
                self.assertTrue(mock_done.wait(2.0))
                key_c = os.path.normpath(os.fspath(state_c))
                entry_c = health._WATERLINE_CACHE[key_c]
                self._wait_for(lambda: not entry_c.active and entry_c.thread is None)
                time.sleep(0.05)
                self.assertEqual(mock_calls, 1)

                no_sd_snap = health.bridge_snapshot(rt_no_shutdown, {})
                self.assertEqual(no_sd_snap['status'], 'ready')
                key_d = os.path.normpath(os.fspath(state_d))
                entry_d = health._WATERLINE_CACHE[key_d]
                self._wait_for(lambda: not entry_d.active and entry_d.thread is None)
                health.stop_waterline_refreshers(state_d, timeout=2.0)
                self.assertNotIn(key_d, health._WATERLINE_CACHE)

    def test_stop_refresher_wakes_without_shutdown_and_missing_state_dir_auto_exits(self):
        from covey.app import health

        entered_a = threading.Event()
        release_a = threading.Event()
        done_b = threading.Event()

        def diag_for_stop(state):
            if os.path.normpath(os.fspath(state)).endswith('state-a'):
                entered_a.set()
                release_a.wait(0.5)
                return {'flagged_count': 1, 'scanned': 1}
            done_b.set()
            return {'flagged_count': 1, 'scanned': 1}

        with tempfile.TemporaryDirectory() as root:
            state_a = Path(root) / 'state-a'
            state_b = Path(root) / 'state-b'
            state_a.mkdir()
            state_b.mkdir()
            key_a = os.path.normpath(os.fspath(state_a))
            key_b = os.path.normpath(os.fspath(state_b))

            rt_a = self._runtime(state_a)
            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=diag_for_stop):
                try:
                    health.bridge_snapshot(rt_a, {})
                    self.assertTrue(entered_a.wait(2.0))
                    thread_a = health._WATERLINE_CACHE[key_a].thread
                    self.assertIsNotNone(thread_a)
                    self.assertTrue(thread_a.daemon)
                    release_a.set()
                    # Even without rt_a.shutdown.set(), stop_waterline_refreshers evicts cache and joins promptly.
                    t0 = time.perf_counter()
                    health.stop_waterline_refreshers(state_a, timeout=1.0)
                    stop_ms = (time.perf_counter() - t0) * 1000.0
                    self.assertFalse(thread_a.is_alive())
                    self.assertLess(stop_ms, 300.0)
                    self.assertNotIn(key_a, health._WATERLINE_CACHE)
                finally:
                    release_a.set()

            rt_b = self._runtime(state_b)
            with mock.patch('covey.app.health.consumers_snapshot', return_value=self.FAKE_CONSUMERS), \
                 mock.patch.object(health, 'WATERLINE_REFRESH_SECONDS', 0.01, create=True), \
                 mock.patch('covey.app.health.project_memory.diagnose_waterline', side_effect=diag_for_stop):
                health.bridge_snapshot(rt_b, {})
                self.assertTrue(done_b.wait(2.0))
                entry_b = health._WATERLINE_CACHE[key_b]
                self._wait_for(lambda: not entry_b.active and entry_b.thread is None)
                # Removing state_dir causes the next triggered refresh to self-exit and evict its cache entry.
                state_b.rmdir()
                time.sleep(0.02)
                self._wait_for(lambda: (health.bridge_snapshot(rt_b, {}), key_b not in health._WATERLINE_CACHE)[1])
                self.assertNotIn(key_b, health._WATERLINE_CACHE)


if __name__ == '__main__':
    unittest.main()
