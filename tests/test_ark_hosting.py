from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import stat
import subprocess
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from support import exec_tempdir
from covey.service import ark_hosting as ah


def _proc(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class ArkHostingUnitTests(unittest.TestCase):
    def test_backend_auto_detection_prefers_systemd_then_falls_back_to_runit(self):
        ok_run = mock.Mock(return_value=_proc(0, "PATH=/usr/bin\n"))
        fail_run = mock.Mock(return_value=_proc(1, "", "Failed to connect to bus"))

        with mock.patch.object(ah.shutil, "which", side_effect=lambda c: f"/usr/bin/{c}"):
            backend, _ = ah.detect_backend("auto", run=ok_run, environ={})
            self.assertEqual(backend, "systemd")

            backend, reason = ah.detect_backend("auto", run=fail_run, environ={})
            self.assertEqual(backend, "runit")
            self.assertIn("runit", reason)

            backend, _ = ah.detect_backend("auto", run=ok_run, environ={ah.BACKEND_ENV: "runit"})
            self.assertEqual(backend, "runit")

        with mock.patch.object(ah.shutil, "which", return_value=None):
            with self.assertRaises(ValueError):
                ah.detect_backend("auto", run=fail_run, environ={})
            with self.assertRaises(ValueError):
                ah.detect_backend("systemd", run=fail_run, environ={})

    def test_service_specs_reuse_official_commands_and_clean_env(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        fake_ark = root / "ark"
        cfg = ah.HostingConfig(
            backend="runit",
            hosting_dir=root / "host",
            runtime_dir=root / "run",
            state_home=root / "state",
            ark_root=fake_ark,
            system_runit_dir=root / "etc-svc",
            user="tester",
            uid=os.getuid(),
            gid=os.getgid(),
            home=root / "home",
            dbus_address=f"unix:path={root / 'run' / 'bus'}",
            manage_dbus=True,
        )
        specs = ah.service_specs(cfg)
        self.assertEqual(list(specs.keys()), list(ah.ALL_RUNIT_SERVICES))
        self.assertEqual(specs[ah.KEYRING_SERVICE].argv[-2:], ("-I", str(fake_ark / "libexec/ark-keyring.py")))
        self.assertEqual(specs[ah.AGENTD_SERVICE].argv, (str(fake_ark / "bin/ark-agentd"),))
        self.assertEqual(specs[ah.BROKER_SERVICE].argv, (str(fake_ark / "bin/ark-connector-cli"), "--arkcli-broker"))

        env_script = ah.render_env_script(cfg)
        self.assertIn("unset LD_LIBRARY_PATH", env_script)
        self.assertIn("unset HTTP_PROXY HTTPS_PROXY", env_script)
        self.assertIn("umask 077", env_script)
        self.assertIn("127.0.0.1,localhost,::1", env_script)
        self.assertIn(f"XDG_STATE_HOME={cfg.state_home}", env_script)
        self.assertNotIn("localKey", env_script)
        self.assertNotIn("unlock.secret", env_script)

    def test_cli_proxy_probe_redacts_sensitive_fields(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        fake_cli = root / "ark-connector"
        fake_cli.write_text("#!/bin/sh\nexit 0\n")
        fake_cli.chmod(0o755)
        cfg = ah.HostingConfig(
            backend="runit",
            hosting_dir=root / "host",
            runtime_dir=root / "run",
            state_home=root / "state",
            ark_root=root / "ark",
            system_runit_dir=root / "etc-svc",
            user="tester",
            uid=os.getuid(),
            gid=os.getgid(),
            home=root / "home",
            dbus_address=f"unix:path={root / 'run' / 'bus'}",
            manage_dbus=True,
            ark_cli_bin=str(fake_cli),
        )
        raw_out = json.dumps({
            "schemaVersion": 1,
            "ok": True,
            "data": {
                "state": "ready",
                "proxyState": "ready",
                "baseUrl": "http://127.0.0.1:18322/v1",
                "localKey": "fake-secret-value-never-leak",
                "accessToken": "fake-token-never-leak",
            },
        })
        fake_run = mock.Mock(return_value=_proc(0, raw_out))
        res = ah.probe_ark_cli_proxy(cfg, run=fake_run)
        self.assertTrue(res["ok"])
        self.assertEqual(res["proxyState"], "ready")
        serialized = json.dumps(res)
        self.assertNotIn("fake-secret-value-never-leak", serialized)
        self.assertNotIn("fake-token-never-leak", serialized)

    def test_systemd_backend_uses_official_units_and_preserves_state_on_rollback(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        state_home = root / "official-state"
        state_home.mkdir(mode=0o700)
        sentinel = state_home / "sentinel.txt"
        sentinel.write_text("do-not-delete")

        calls = []

        def fake_run(argv, **_kwargs):
            calls.append(argv)
            if "show" in argv:
                return _proc(0, "LoadState=loaded\nActiveState=active\nSubState=running\nMainPID=4321\n")
            return _proc(0, "")

        cfg = ah.HostingConfig(
            backend="systemd",
            hosting_dir=root / "host",
            runtime_dir=root / "run",
            state_home=state_home,
            ark_root=root / "ark",
            system_runit_dir=root / "etc-svc",
            user="tester",
            uid=os.getuid(),
            gid=os.getgid(),
            home=root / "home",
            dbus_address=f"unix:path={root / 'run' / 'bus'}",
            manage_dbus=False,
        )
        backend = ah.SystemdUserBackend(cfg, run=fake_run)
        receipt = backend.install(activate=True)
        self.assertEqual(receipt["backend"], "systemd")
        self.assertTrue(receipt["started"])
        self.assertIn(["systemctl", "--user", "daemon-reload"], calls)
        self.assertIn(["systemctl", "--user", "start", "ark-keyring.service", "ark-agentd.service",
                       "ark-connector-broker.service"], calls)

        st = backend.status()
        self.assertTrue(all(v["running"] and v["pid"] == 4321 for v in st["services"].values()))

        stop_res = backend.stop()
        self.assertTrue(stop_res["ok"])
        self.assertEqual(stop_res["units"], ["ark-connector-broker.service", "ark-agentd.service",
                                             "ark-keyring.service"])

        rb = backend.rollback()
        self.assertTrue(rb["ok"])
        self.assertTrue(sentinel.is_file())
        self.assertEqual(sentinel.read_text(), "do-not-delete")
        self.assertFalse((cfg.hosting_dir / ah.HOSTING_RECEIPT).exists())

    def test_cli_env_and_status_readonly_smoke(self):
        import contextlib
        import io
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = ah.main([
                "env", "--backend", "runit", "--hosting-dir", str(root / "h"),
                "--runtime-dir", str(root / "r"), "--state-home", str(root / "s"), "--json",
            ])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["backend"], "runit")
        self.assertEqual(payload["env"]["XDG_STATE_HOME"], str(root / "s"))
        self.assertEqual(payload["env"]["XDG_RUNTIME_DIR"], str(root / "r"))

        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            code2 = ah.main([
                "status", "--backend", "runit", "--hosting-dir", str(root / "h"),
                "--runtime-dir", str(root / "r"), "--state-home", str(root / "s"), "--json",
            ])
        self.assertEqual(code2, 0)
        st = json.loads(buf2.getvalue())
        self.assertEqual(st["backend"], "runit")
        self.assertFalse(st["supervisor"]["running"])


@unittest.skipUnless(ah.runit_usable(), "runit toolchain (runsvdir/runsv/sv) is required")
class ArkHostingRunitIntegrationTests(unittest.TestCase):
    def _write_stub(self, path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    def _build_stub_environment(self, root: Path):
        ark_root = root / "ark"
        bin_dir = root / "bin"
        bin_dir.mkdir(parents=True, exist_ok=True)

        # Stub dbus-daemon: binds a real AF_UNIX listening socket at --address=unix:path=...
        stub_dbus = bin_dir / "dbus-daemon"
        self._write_stub(
            stub_dbus,
            f"#!{sys.executable}\n"
            "import os, signal, socket, sys, time\n"
            "addr = ''\n"
            "for a in sys.argv[1:]:\n"
            "    if a.startswith('--address=unix:path='):\n"
            "        addr = a.split('unix:path=', 1)[1]\n"
            "os.makedirs(os.path.dirname(addr), exist_ok=True)\n"
            "try:\n"
            "    os.unlink(addr)\n"
            "except FileNotFoundError:\n"
            "    pass\n"
            "sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "sock.bind(addr)\n"
            "sock.listen(8)\n"
            "stop = False\n"
            "def _stop(*_):\n"
            "    global stop; stop = True\n"
            "signal.signal(signal.SIGTERM, _stop)\n"
            "sock.settimeout(0.2)\n"
            "while not stop:\n"
            "    try:\n"
            "        conn, _ = sock.accept()\n"
            "        conn.close()\n"
            "    except socket.timeout:\n"
            "        pass\n"
            "    except OSError:\n"
            "        break\n"
            "sock.close()\n",
        )

        # Stub gdbus: reflects real bus socket and keyring ready flag file under XDG_RUNTIME_DIR
        stub_gdbus = bin_dir / "gdbus"
        self._write_stub(
            stub_gdbus,
            f"#!{sys.executable}\n"
            "import os, sys\n"
            "args = ' '.join(sys.argv[1:])\n"
            "rt = os.environ.get('XDG_RUNTIME_DIR', '')\n"
            "bus = os.path.join(rt, 'bus')\n"
            "if not os.path.exists(bus):\n"
            "    sys.exit(1)\n"
            "if 'GetId' in args:\n"
            "    print(\"('stub-bus-id',)\")\n"
            "    sys.exit(0)\n"
            "kr_ready = os.path.exists(os.path.join(rt, 'keyring.ready'))\n"
            "if 'NameHasOwner' in args:\n"
            "    print('(true,)' if kr_ready else '(false,)')\n"
            "    sys.exit(0)\n"
            "if 'Properties.Get' in args:\n"
            "    if kr_ready:\n"
            "        print('(<false>,)')\n"
            "        sys.exit(0)\n"
            "    sys.exit(1)\n"
            "sys.exit(0)\n",
        )

        # Stub ark-keyring.py: touches keyring.ready and stays alive until SIGTERM
        self._write_stub(
            ark_root / "libexec" / "ark-keyring.py",
            "import os, signal, time\n"
            "rt = os.environ['XDG_RUNTIME_DIR']\n"
            "flag = os.path.join(rt, 'keyring.ready')\n"
            "open(flag, 'w').write(str(os.getpid()))\n"
            "stop = False\n"
            "def _stop(*_):\n"
            "    global stop; stop = True\n"
            "signal.signal(signal.SIGTERM, _stop)\n"
            "while not stop:\n"
            "    time.sleep(0.1)\n",
        )

        # Stub ark-agentd: verifies LD_LIBRARY_PATH unset, binds real agentd.sock & agentd-broker.sock
        self._write_stub(
            ark_root / "bin" / "ark-agentd",
            f"#!{sys.executable}\n"
            "import os, signal, socket, sys, time\n"
            "if 'LD_LIBRARY_PATH' in os.environ:\n"
            "    sys.exit(42)\n"
            "ipc = os.path.join(os.environ['XDG_RUNTIME_DIR'], 'ark-connector')\n"
            "os.makedirs(ipc, mode=0o700, exist_ok=True)\n"
            "socks = []\n"
            "for name in ('agentd.sock', 'agentd-broker.sock'):\n"
            "    p = os.path.join(ipc, name)\n"
            "    try:\n"
            "        os.unlink(p)\n"
            "    except FileNotFoundError:\n"
            "        pass\n"
            "    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)\n"
            "    s.bind(p)\n"
            "    s.listen(8)\n"
            "    s.settimeout(0.2)\n"
            "    socks.append(s)\n"
            "stop = False\n"
            "def _stop(*_):\n"
            "    global stop; stop = True\n"
            "signal.signal(signal.SIGTERM, _stop)\n"
            "while not stop:\n"
            "    for s in socks:\n"
            "        try:\n"
            "            c, _ = s.accept()\n"
            "            c.close()\n"
            "        except socket.timeout:\n"
            "            pass\n"
            "        except OSError:\n"
            "            pass\n"
            "for s in socks:\n"
            "    s.close()\n",
        )

        # Stub ark-connector-cli --arkcli-broker
        self._write_stub(
            ark_root / "bin" / "ark-connector-cli",
            f"#!{sys.executable}\n"
            "import os, signal, sys, time\n"
            "assert '--arkcli-broker' in sys.argv\n"
            "if 'LD_LIBRARY_PATH' in os.environ:\n"
            "    sys.exit(43)\n"
            "stop = False\n"
            "def _stop(*_):\n"
            "    global stop; stop = True\n"
            "signal.signal(signal.SIGTERM, _stop)\n"
            "while not stop:\n"
            "    time.sleep(0.1)\n",
        )
        return ark_root, stub_dbus, stub_gdbus

    def test_full_runit_lifecycle_start_health_restart_crash_recovery_and_rollback(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        ark_root, stub_dbus, stub_gdbus = self._build_stub_environment(root)
        state_home = root / "st"
        state_home.mkdir(mode=0o700)
        official_sentinel = state_home / "unlock.marker"
        official_sentinel.write_text("official-state-preserved")
        sys_runit = root / "etc"
        sys_runit.mkdir()

        cfg = ah.HostingConfig(
            backend="runit",
            hosting_dir=root / "h",
            runtime_dir=root / "r",
            state_home=state_home,
            ark_root=ark_root,
            system_runit_dir=sys_runit,
            user=ah._user_info()[0],
            uid=os.getuid(),
            gid=os.getgid(),
            home=root / "hm",
            dbus_address=f"unix:path={root / 'r' / 'bus'}",
            manage_dbus=True,
            python_bin=sys.executable,
            dbus_bin=str(stub_dbus),
            gdbus_bin=str(stub_gdbus),
        )
        backend = ah.RunitBackend(cfg)
        self.addCleanup(backend.rollback)

        # 1. Install (not activated, with optional system_runit_dir attach rendered into temp dir)
        receipt = backend.install(activate=False, attach_system=True)
        self.assertEqual(receipt["backend"], "runit")
        self.assertTrue(receipt["system_attach"]["attached"])
        self.assertEqual(stat.S_IMODE(cfg.runtime_dir.stat().st_mode), 0o700)
        self.assertTrue((backend.sv_root / ah.AGENTD_SERVICE / "down").is_file())
        sys_run_text = (backend.system_service_dir / "run").read_text()
        self.assertIn("chpst -u", sys_run_text)
        self.assertIn(str(backend.services_dir), sys_run_text)

        # 2. Start all services in order
        start_res = backend.start()
        self.assertTrue(start_res["ok"], f"start failed: {start_res}")
        for svc in ah.ALL_RUNIT_SERVICES:
            self.assertTrue(start_res["services"][svc]["ok"], f"{svc} not started: {start_res}")

        # 3. Health check passes across supervisor, D-Bus, keyring unlock, and IPC sockets
        health = backend.health()
        self.assertTrue(health["healthy"], f"health failed: {health}")
        self.assertTrue(health["dbus"]["bus_ready"])
        self.assertTrue(health["dbus"]["secrets_unlocked"])
        self.assertTrue(health["ipc"]["agentd_sock"]["connectable"])
        self.assertTrue(health["ipc"]["broker_sock"]["connectable"])

        # 4. Restart ark-agentd only: agentd gets a new PID while ark-keyring PID stays untouched
        kr_pid_before = health["services"][ah.KEYRING_SERVICE]["pid"]
        ag_pid_before = health["services"][ah.AGENTD_SERVICE]["pid"]
        rst = backend.restart([ah.AGENTD_SERVICE])
        self.assertTrue(rst["ok"], f"restart failed: {rst}")
        st_after = backend.status()
        self.assertEqual(st_after["services"][ah.KEYRING_SERVICE]["pid"], kr_pid_before)
        self.assertNotEqual(st_after["services"][ah.AGENTD_SERVICE]["pid"], ag_pid_before)
        self.assertTrue(st_after["services"][ah.AGENTD_SERVICE]["running"])

        # 5. Crash self-healing: kill ark-agentd with SIGKILL and verify runsv revives it
        crashed_pid = st_after["services"][ah.AGENTD_SERVICE]["pid"]
        os.kill(crashed_pid, signal.SIGKILL)
        revived_pid = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            now = backend.status()["services"][ah.AGENTD_SERVICE]
            if now["running"] and now["pid"] and now["pid"] != crashed_pid:
                revived_pid = now["pid"]
                break
            time.sleep(0.25)
        self.assertIsNotNone(revived_pid, "runsv did not revive ark-agentd after SIGKILL")
        self.assertTrue(backend.health()["healthy"])

        # 6. Targeted stop of broker leaves keyring and agentd running
        stop_one = backend.stop([ah.BROKER_SERVICE])
        self.assertTrue(stop_one["ok"])
        st_partial = backend.status()
        self.assertFalse(st_partial["services"][ah.BROKER_SERVICE]["running"])
        self.assertTrue(st_partial["services"][ah.AGENTD_SERVICE]["running"])
        self.assertTrue(st_partial["services"][ah.KEYRING_SERVICE]["running"])

        # 7. Rollback stops supervisor, cleans hosting & system attach, preserves official state
        rb = backend.rollback()
        self.assertTrue(rb["ok"], f"rollback failed: {rb}")
        self.assertTrue(rb["system_detach"]["detached"])
        self.assertFalse(backend.system_service_dir.exists())
        self.assertFalse(backend.services_dir.exists())
        self.assertFalse(backend.env_file.exists())
        self.assertIsNone(backend._supervisor_pid())
        self.assertTrue(official_sentinel.is_file())
        self.assertEqual(official_sentinel.read_text(), "official-state-preserved")

    @unittest.skipUnless(
        bool(shutil.which("dbus-daemon") and shutil.which("gdbus")),
        "real dbus-daemon and gdbus are required",
    )
    def test_real_dbus_daemon_supervised_by_runit(self):
        tmp = exec_tempdir()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        cfg = ah.HostingConfig(
            backend="runit",
            hosting_dir=root / "h",
            runtime_dir=root / "r",
            state_home=root / "st",
            ark_root=root / "ark",
            system_runit_dir=root / "etc",
            user=ah._user_info()[0],
            uid=os.getuid(),
            gid=os.getgid(),
            home=root / "hm",
            dbus_address=f"unix:path={root / 'r' / 'bus'}",
            manage_dbus=True,
            dbus_bin=shutil.which("dbus-daemon"),
            gdbus_bin=shutil.which("gdbus"),
        )
        backend = ah.RunitBackend(cfg)
        self.addCleanup(backend.rollback)
        backend.install(activate=False)
        res = backend.start([ah.DBUS_SERVICE])
        self.assertTrue(res["ok"], f"real ark-dbus failed to start: {res}")
        dbus = ah.probe_dbus(cfg)
        self.assertTrue(dbus["socket_connectable"])
        self.assertTrue(dbus["bus_ready"])
        rb = backend.rollback()
        self.assertTrue(rb["ok"])


if __name__ == "__main__":
    unittest.main()
