"""Failure boundaries of launch records, process cleanup and background helpers."""
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import model_council
from covey.app.launch import launch_submit
from covey.app.turns import runner, runner_spawn


class FailureBoundaryTests(unittest.TestCase):
    def test_launch_form_read_falls_back_for_io_and_bad_json_but_reports_a_programming_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'form.json'
            self.assertIsNone(launch_submit._form_status(path))
            for body in ('{', 'null', '[]'):
                path.write_text(body)
                self.assertIsNone(launch_submit._form_status(path))
            with mock.patch.object(launch_submit, 'read_json', side_effect=TypeError('wrong interface')):
                with self.assertRaises(TypeError):
                    launch_submit._form_status(path)

    def test_abandoned_process_allows_a_timeout_but_exposes_an_incorrect_wait_call(self):
        with mock.patch.object(runner_spawn, 'signal_group'):
            for failure in (ChildProcessError(), subprocess.TimeoutExpired('test', 5)):
                process = mock.Mock()
                process.wait.side_effect = failure
                runner_spawn._abandon(process)
                process.wait.assert_called_once_with(timeout=5)
            with self.assertRaises(TypeError):
                runner_spawn._abandon(SimpleNamespace(wait=lambda: None))

    def test_failed_record_warmup_names_the_operation_without_the_record_contents(self):
        log = 'covey.app.turns.runner'
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(runner, 'directory_store', side_effect=TypeError('synthetic private contents')):
            with self.assertLogs(log, level='WARNING') as lines:
                thread = runner.warm_records(Path(folder))
                thread.join(5)
            self.assertFalse(thread.is_alive())
            message = ' '.join(lines.output)
            self.assertIn('warm', message)
            self.assertIn('TypeError', message)
            self.assertNotIn('synthetic private contents', message)

    def test_failed_round_worker_settles_its_entry_and_lets_the_successful_result_through(self):
        env = SimpleNamespace(runtime=SimpleNamespace(log=mock.Mock()))
        parts = [{'key': k, 'harness': 'test', 'model': k} for k in ('bad', 'good')]
        record = {'id': 'mc-test', 'status': 'running', 'entries': [{'round': 1, 'key': p['key'], 'status': 'running'} for p in parts]}
        def ask(env, state, harness, model, *args, **kwargs):
            if model == 'bad':
                raise TypeError('synthetic private contents')
            return True, 'worked', ''
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(model_council, 'ask_council_model', side_effect=ask):
            model_council.store_mc.save_council(Path(folder), 'topic', record)
            result = model_council._run_round(env, Path(folder), 'topic', record, threading.Lock(), threading.Event(),
                                              1, [(p, '', '') for p in parts], None, None)
            saved = model_council.store_mc.load_council(Path(folder), 'topic', record['id'])
        self.assertEqual(result, {'good': 'worked'})
        self.assertEqual([row['status'] for row in record['entries']], ['failed', 'done'])
        self.assertEqual([row['status'] for row in saved['entries']], ['failed', 'done'])
        logs = str(env.runtime.log.call_args_list)
        self.assertIn('TypeError', logs)
        self.assertNotIn('synthetic private contents', logs)
