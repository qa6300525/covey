"""scripts/lock_root_switch.py: docs/runtime-locks.md 切换锁目录 as one command (T1136). Its helpers, and a dry run on a
service of a temporary root, which looks and changes nothing."""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from support import REPO

SCRIPT = Path(REPO) / "scripts" / "lock_root_switch.py"


def load():
    spec = importlib.util.spec_from_file_location("lock_root_switch_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class HelperTests(unittest.TestCase):
    def setUp(self):
        self.switch = load()

    def test_flocks_names_the_holders_on_one_device_only(self):
        text = ("1: FLOCK  ADVISORY  WRITE 4062854 00:13b:5066550679766382 0 EOF\n"
                "2: FLOCK  ADVISORY  WRITE 4062854 00:141:77 0 EOF\n"
                "3: POSIX  ADVISORY  WRITE 4062854 00:13b:9 0 EOF\n"
                "4: FLOCK  ADVISORY  WRITE 999 00:13b:10 0 EOF\n"
                "5: -> FLOCK  ADVISORY  WRITE 4062854 00:13b:11 0 EOF\n")
        self.assertEqual(self.switch.flocks(text, "00:13b", {4062854}),
                         ["1: FLOCK  ADVISORY  WRITE 4062854 00:13b:5066550679766382 0 EOF"])
        self.assertEqual(self.switch.flocks(text, "00:141", {4062854, 999}), ["2: FLOCK  ADVISORY  WRITE 4062854 00:141:77 0 EOF"])

    def test_the_device_is_written_as_proc_locks_writes_it(self):
        dev = os.stat("/").st_dev
        self.assertEqual(self.switch.device_of("/"), f"{os.major(dev):02x}:{os.minor(dev):02x}")

    def test_a_release_without_the_switchs_support_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / "releases" / "old"
            (release / "bin").mkdir(parents=True)
            (release / "covey" / "service").mkdir(parents=True)
            (release / "covey" / "service" / "manager.py").write_text("def state_processes(state):\n")
            self.assertEqual(self.switch.release_of(["/usr/bin/python3", "-B", str(release / "bin" / "covey_bridge.py"),
                                                     "--state-dir", tmp]), release.resolve())
            self.assertIsNone(self.switch.release_of(["/usr/bin/python3", "-c", "pass"]))
            missing = self.switch.lacks(release)
            self.assertIn("covey/service/manager.py: def lock_root_refusals", missing)
            self.assertIn("covey/service/doctor.py", missing)
            self.assertNotIn("covey/service/manager.py: def state_processes", missing)
        self.assertEqual(self.switch.lacks(Path(REPO)), [])
        self.assertEqual(self.switch.lacks(None), ["no release"])


class BackupWaitTests(unittest.TestCase):
    def test_the_service_stops_only_once_the_daily_backup_being_written_is_done(self):
        """The 12-01 backup was cut short by two deploys: the switch waits for one being written before it stops the
        service (not part of the drain), and past --backup-wait-minutes goes on, said (T1136)."""
        import argparse
        switch = load()
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            args = argparse.Namespace(root=home / "root", state_dir=home / "state", off=False, to=home / "locks",
                                      dry_run=False, backup_wait_minutes=1)
            log = switch.Log(home / "log")
            runner = switch.Switch(args, log)
            writing = {"writing": [{"name": "bridge-1.tmp", "bytes": 1}], "last_backup": None, "hours_since": None}
            done = {"writing": [], "last_backup": "now", "hours_since": 0.0}
            with mock.patch.object(runner, "backup", side_effect=[writing, writing, done]), \
                    mock.patch.object(switch.time, "sleep") as sleep:
                runner.wait_for_backup()
            self.assertEqual(sleep.call_count, 2)
            self.assertEqual([step["step"] for step in log.result["steps"]], ["waiting-for-backup", "no-backup-running"])
            with mock.patch.object(runner, "backup", return_value=writing), mock.patch.object(switch.time, "sleep"), \
                    mock.patch.object(switch.time, "time", side_effect=[0, 0, 61, 61, 61]):
                runner.wait_for_backup()
            self.assertEqual(log.result["steps"][-1]["step"], "backup-not-waited")


class DryRunTests(unittest.TestCase):
    def test_a_dry_run_says_what_stands_in_the_way_and_changes_nothing(self):
        from covey.service.manager import register, read_json, service_key
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            root, state = home / "services", home / "state"
            state.mkdir()
            command = [sys.executable, "-B", str(Path(REPO) / "bin" / "covey_bridge.py"), "--state-dir", str(state)]
            first = register(root, state, command, workdir=home)
            locks = home / "locks"
            # A process on the state's files that is not a task runner (it waits for nothing): not an orphan, as it is
            # younger than the window.
            other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", str(state / "x")])
            self.addCleanup(other.wait)
            self.addCleanup(other.kill)
            out = io.StringIO()
            with mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
                for name in ("COVEY_LOCK_ROOT", "LARK_BRIDGE_LOCK_ROOT", "COVEY_MANAGED"):
                    os.environ.pop(name, None)
                code = load().main(["--root", str(root), "--state-dir", str(state), "--to", str(locks), "--release", str(REPO),
                                    "--dry-run", "--log-dir", str(home / "log"), "--boot-config", str(home / "none")])
            self.assertEqual(code, 1)  # No Manager runs here.
            result = json.loads((home / "log" / "result.json").read_text())
            steps = {step["step"]: step for step in result["steps"]}
            self.assertTrue(result["dry_run"])
            self.assertIn("manager_release_lacks: ['no Manager']", steps["preconditions"]["problems"])
            self.assertEqual(steps["preconditions"]["service_release_lacks"], [])
            self.assertEqual(steps["deploy-lock"], {**steps["deploy-lock"], "free": True, "held": False})
            self.assertIn(str(state / "x"), " ".join(steps["would-wait-for"]["others"]))
            self.assertEqual(steps["would-wait-for"]["runners"], [])
            self.assertEqual(steps["would-wait-for"]["backup"]["writing"], [])  # No Bridge: nothing being written.
            self.assertEqual(read_json(root / "services" / (service_key(state) + ".json")), first)
            self.assertFalse(locks.exists())
            self.assertFalse((root / "deploy.lock").read_text())  # Only looked at: no holder written.


if __name__ == "__main__":
    unittest.main()
