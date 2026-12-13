"""Tests for macOS keychain/session stale detection, launchd Aqua pinning, error classification and Manager auto-recovery."""
from __future__ import annotations

import contextlib
import io
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from covey.backends.agy import bridge as agy_bridge
from covey.core import failure, keychain, result
from covey.core.process import is_owned, process_identity, query, service_key, terminate_owned
from covey.core.state import read_json
from covey.feishu import connections, delivery, events, transport
from covey.service import doctor, doctor_words, launchd, manager
from covey.service.manager import Manager, register


class KeychainClassifierTests(unittest.TestCase):
    def setUp(self):
        keychain.clear_runtime_error()
        self.addCleanup(keychain.clear_runtime_error)

    def test_distinguishes_keychain_errors_from_real_auth_and_proxy_errors(self):
        for text in (
            "keychain Get failed: keychain not initialized",
            "lark-cli failed: keychain Get failed: keychain access blocked",
            "SDK app Keychain item unavailable",
            "SecKeychainCopyDefault failed: User interaction is not allowed (-25308)",
            "The specified keychain could not be found.",
            "SecKeychainGetStatus error -25307",
        ):
            with self.subTest(keychain_error=text):
                self.assertTrue(keychain.is_keychain_error(text))

        for text in (
            "Error: authentication required. Run 'agy' to log in, then retry.",
            "error: authentication failed or timed out",
            "401 Unauthorized: invalid_grant",
            "token expired, please re-authenticate",
            "WebError: gaierror",
            "connection refused: http://127.0.0.1:33002",
            "",
        ):
            with self.subTest(non_keychain_error=text):
                self.assertFalse(keychain.is_keychain_error(text))

    def test_runtime_error_tracks_safe_kind_and_clears_on_success(self):
        keychain.note_runtime_error("keychain Get failed: keychain not initialized secret=xyz", source="delivery", now=100.0)
        keychain.note_runtime_error("keychain Get failed: keychain not initialized", source="event_status", now=105.0)
        err = keychain.runtime_error(now=110.0)
        self.assertEqual(err["kind"], "not_initialized")
        self.assertEqual(err["count"], 2)
        self.assertEqual(err["first_at"], 100.0)
        self.assertEqual(err["last_at"], 105.0)
        self.assertNotIn("secret", json.dumps(err))
        self.assertIsNone(keychain.runtime_error(now=1000.0))
        keychain.clear_runtime_error()
        self.assertIsNone(keychain.runtime_error(now=110.0))

    def test_stale_session_reason_rules_prevent_false_restarts(self):
        mgr_ok = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        brg_ok = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        self.assertIsNone(keychain.stale_session_reason(mgr_ok, brg_ok, now=100.0))

        # Manager locked or non-GUI -> NEVER restart Bridge.
        mgr_locked = {"ok": False, "has_graphic_access": True, "session_id": 200, "reason": "locked"}
        mgr_nongui = {"ok": True, "has_graphic_access": False, "session_id": 200, "reason": "ok"}
        brg_stale = {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "no_default_keychain"}
        self.assertIsNone(keychain.stale_session_reason(mgr_locked, brg_stale, now=100.0))
        self.assertIsNone(keychain.stale_session_reason(mgr_nongui, brg_stale, now=100.0))

        # Mismatched GUI session -> immediate session_mismatch.
        brg_old_sid = {"ok": True, "has_graphic_access": True, "session_id": 100, "reason": "ok"}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_old_sid, now=100.0), "session_mismatch")

        # Same session, Bridge keychain broken while Manager is healthy -> keychain_unavailable.
        brg_broken = {"ok": False, "has_graphic_access": True, "session_id": 200, "reason": "interaction_not_allowed"}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_broken, now=100.0), "keychain_unavailable")

        # Single brief transient runtime error -> wait; repeated or persisted -> keychain_error.
        brg_blip = {**brg_ok, "runtime_error": {"kind": "not_initialized", "count": 1, "first_at": 98.0, "last_at": 98.0}}
        self.assertIsNone(keychain.stale_session_reason(mgr_ok, brg_blip, now=100.0))
        brg_persist = {**brg_ok, "runtime_error": {"kind": "not_initialized", "count": 1, "first_at": 85.0, "last_at": 85.0}}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_persist, now=100.0), "keychain_error")
        brg_repeat = {**brg_ok, "runtime_error": {"kind": "not_initialized", "count": 2, "first_at": 98.0, "last_at": 99.0}}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_repeat, now=100.0), "keychain_error")


class TransportAndAgyClassificationTests(unittest.TestCase):
    def setUp(self):
        keychain.clear_runtime_error()
        self.addCleanup(keychain.clear_runtime_error)

    def test_transport_classifies_keychain_error_as_retryable_unambiguous_and_not_auth(self):
        proc = subprocess.CompletedProcess(
            ["lark-cli"], 1,
            stdout=json.dumps({"ok": False, "error": {"type": "auth", "message": "keychain Get failed: keychain not initialized"}}),
            stderr="",
        )
        payload, fail = transport.decode(proc)
        self.assertIsNone(payload)
        self.assertEqual(fail.category, "keychain")
        self.assertTrue(fail.retryable)
        self.assertFalse(fail.ambiguous)
        self.assertGreaterEqual(fail.retry_after, 10)
        self.assertIn("keychain", delivery.CARD_KEPT)

        # Plain stderr non-JSON keychain failure is also classified as keychain.
        raw_proc = subprocess.CompletedProcess(["lark-cli"], 1, stdout="", stderr="keychain Get failed: keychain access blocked\n")
        _, raw_fail = transport.decode(raw_proc)
        self.assertEqual(raw_fail.category, "keychain")

        # Real Feishu auth failure stays authentication (not keychain).
        auth_proc = subprocess.CompletedProcess(
            ["lark-cli"], 3,
            stdout=json.dumps({"ok": False, "error": {"type": "auth", "message": "invalid app_secret"}}),
            stderr="",
        )
        _, auth_fail = transport.decode(auth_proc)
        self.assertEqual(auth_fail.category, "authentication")
        self.assertFalse(auth_fail.retryable)

    def test_event_status_and_consumer_record_and_clear_keychain_runtime_error(self):
        bad = subprocess.CompletedProcess(["lark-cli"], 1, stdout="", stderr="keychain Get failed: keychain not initialized")
        with mock.patch("covey.feishu.connections.run_cli", return_value=bad):
            with self.assertRaises(connections.EventStatusUnavailable):
                connections.event_status_apps("covey")
        self.assertEqual(keychain.runtime_error()["kind"], "not_initialized")

        good = subprocess.CompletedProcess(["lark-cli"], 0, stdout=json.dumps({"apps": []}), stderr="")
        with mock.patch("covey.feishu.connections.run_cli", return_value=good):
            self.assertEqual(connections.event_status_apps("covey"), [])
        self.assertIsNone(keychain.runtime_error())

        health = events.ConsumerHealth("im.message.receive_v1")
        health.stderr(json.dumps({"error": {"type": "internal", "message": "keychain Get failed: keychain access blocked"}}))
        self.assertEqual(keychain.runtime_error()["kind"], "access_blocked")
        health.stderr("[event] ready event_key=im.message.receive_v1")
        self.assertIsNone(keychain.runtime_error())

    def test_agy_outcome_distinguishes_keychain_unavailable_from_real_login_expiry(self):
        rows = mock.Mock(invalid=False, result=None, sid=None)
        stderr = "Error: authentication required. Run 'agy' to log in, then retry.\n"
        with mock.patch("covey.backends.agy.bridge.keychain.is_session_broken", return_value=True):
            status, code = agy_bridge.outcome(rows, 1, stderr, None)
        self.assertEqual((status, code), ("failed", "keychain_unavailable"))

        with mock.patch("covey.backends.agy.bridge.keychain.is_session_broken", return_value=False):
            status, code = agy_bridge.outcome(rows, 1, stderr, None)
        self.assertEqual((status, code), ("failed", "authentication_error"))

        self.assertIn("keychain_unavailable", result.ERROR_CODES)
        view = failure.failure_view({"status": "failed", "failure_code": "keychain_unavailable", "backend": "agy",
                                     "topic_id": "t1"})
        self.assertIn("钥匙串", view["title"])
        self.assertNotIn("重新登录", view["title"])

    def test_init_target_accepts_keychain_not_initialized_with_saved_binding(self):
        from covey.app.unified import UnifiedBridgeApp
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bot-identity.json").write_text(json.dumps({
                "app_id": "cli_app", "owner": "ou_owner1", "profile": "covey", "bot_open_id": "ou_bot1",
            }))
            app = UnifiedBridgeApp.__new__(UnifiedBridgeApp)
            app.expected_app_id = "cli_app"
            app.owner = ""
            app.pairing_file = None
            app.runtime = mock.MagicMock()
            app.runtime.access = mock.MagicMock()
            app.bot_open_id = mock.MagicMock(return_value="")
            ctx = SimpleNamespace(state_dir=state, profile="covey")
            with mock.patch("covey.app.unified.run_json",
                            side_effect=RuntimeError("lark-cli failed: keychain Get failed: keychain not initialized")):
                app.init_target(ctx)
            self.assertEqual(app.runtime.owner_open_id, "ou_owner1")
            self.assertEqual(keychain.runtime_error()["kind"], "not_initialized")


class LaunchdAndEnsureManagerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.root = Path(self.tmp.name) / "services"

    def test_plist_pins_aqua_session_and_status_parses_asid(self):
        data = plistlib.loads(plistlib.dumps(launchd.plist_data(self.root, python="/py/python3", environ={})))
        self.assertEqual(data["LimitLoadToSessionType"], "Aqua")
        self.assertTrue(data["AbandonProcessGroup"])

        launchd.install(self.root, home=self.home, environ={})
        printed = "gui/501/com.covey.manager = {\n\tstate = running\n\tdomain = gui/501 [113934]\n\tasid = 113934\n}\n"
        calls = []

        def fake_run(argv, **kwargs):
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, printed, "")

        row = launchd.status(run=fake_run, home=self.home)
        self.assertEqual(row["asid"], 113934)
        self.assertEqual(row["domain"], "gui/501")
        self.assertTrue(launchd.kickstart(run=fake_run, home=self.home))
        self.assertEqual(calls[-1][:2], ["launchctl", "kickstart"])

    def test_ensure_manager_prefers_launchd_kickstart_on_macos(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "boot-installation.json").write_text(json.dumps({"mode": "launchd", "label": "com.covey.manager"}))
        locks = iter([mock.MagicMock(), None])  # First probe free -> kickstart -> second probe locked (started!).
        with mock.patch.object(manager.sys, "platform", "darwin"), \
             mock.patch.object(manager, "instance_lock", side_effect=lambda _: next(locks)), \
             mock.patch("covey.service.launchd.kickstart", return_value=True) as kick, \
             mock.patch.object(manager.subprocess, "Popen") as popen:
            manager.ensure_manager(self.root)
        kick.assert_called_once_with("com.covey.manager")
        popen.assert_not_called()


class ManagerAutoRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        (self.state / "bot-identity.json").write_text(json.dumps({
            "app_id": "cli_test", "owner": "ou_owner123", "profile": "covey", "schema_version": 1,
        }))
        self.manager_root = self.root / "services"
        self.manager = Manager(self.manager_root, base_delay=0, max_delay=0)
        self.addCleanup(self.stop_children)

    def stop_children(self):
        self.manager.notices.wait(timeout=5)
        for child in self.manager.children.values():
            identity = process_identity(child.pid)
            if identity:
                terminate_owned(identity, timeout=1)
            with contextlib.suppress(subprocess.TimeoutExpired):
                child.wait(timeout=5)

    def register(self, code="import time; time.sleep(60)"):
        return register(self.manager_root, self.state, [sys.executable, "-B", "-c", code],
                        workdir=self.root, profile="covey")

    def status(self):
        return read_json(self.manager_root / "status" / (service_key(self.state) + ".json"), {})

    def test_defers_restart_while_in_flight_tasks_block_then_replaces_when_idle(self):
        manifest = self.register()
        self.manager.reconcile(manifest)
        first = self.status()["process"]
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        stale_health = {"process": first, "status": "ready",
                        "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}
        said = io.StringIO()
        with contextlib.redirect_stdout(said), \
             mock.patch("covey.service.manager.query", return_value=stale_health), \
             mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.restart_refusals", return_value=["job #42 (running) would be interrupted"]):
            self.manager.reconcile(manifest)
        self.assertEqual(self.status()["process"], first)
        self.assertEqual(self.status()["keychain_recovery"]["state"], "deferred")
        self.assertIn("deferring restart while busy", said.getvalue())

        # Once blockers clear, Manager replaces the stale Bridge.
        with contextlib.redirect_stdout(said), \
             mock.patch("covey.service.manager.query", return_value=stale_health), \
             mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.restart_refusals", return_value=[]):
            self.manager.reconcile(manifest)
        second = self.status()["process"]
        self.assertNotEqual(second["pid"], first["pid"])
        self.assertFalse(is_owned(first))
        self.assertTrue(is_owned(second))

    def test_healthy_keychain_never_triggers_restart_even_on_external_auth_or_proxy_errors(self):
        manifest = self.register()
        self.manager.reconcile(manifest)
        first = self.status()["process"]
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        healthy = {"process": first, "status": "degraded", "keychain": dict(mgr_kc)}
        with mock.patch("covey.service.manager.query", return_value=healthy), \
             mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.restart_refusals", return_value=[]):
            self.manager.reconcile(manifest)
        self.assertEqual(self.status()["process"], first)
        self.assertNotIn("keychain_recovery", self.status())

    def test_cooldown_stops_restart_loop_and_alerts_owner_once(self):
        manifest = self.register()
        self.manager.reconcile(manifest)
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        sent = []

        def fake_send(argv, **kwargs):
            sent.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "code": 0}), "")

        now = [1000.0]
        with mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.restart_refusals", return_value=[]), \
             mock.patch("covey.service.manager.time.time", side_effect=lambda: now[0]), \
             mock.patch("covey.service.down_notice.subprocess.run", side_effect=fake_send):
            for _ in range(manager.KEYCHAIN_MAX_ATTEMPTS):
                cur = self.status()["process"]
                stale = {"process": cur, "status": "ready",
                         "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}
                with mock.patch("covey.service.manager.query", return_value=stale):
                    self.manager.reconcile(manifest)
                now[0] += manager.KEYCHAIN_MIN_INTERVAL + 5
            cur = self.status()["process"]
            stale = {"process": cur, "status": "ready",
                     "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}
            with mock.patch("covey.service.manager.query", return_value=stale):
                self.manager.reconcile(manifest)
                self.manager.reconcile(manifest)
            self.manager.notices.wait(timeout=5)
        self.assertEqual(self.status()["process"], cur)
        self.assertEqual(self.status()["keychain_recovery"]["state"], "cooldown")
        self.assertEqual(len(sent), 1)
        self.assertIn("仍未恢复", sent[0][sent[0].index("--text") + 1])

    def test_end_to_end_simulated_stale_session_auto_recovers_and_notifies(self):
        """Real subprocess Bridge serving a real Unix health socket: run 1 reports stale session_id, Manager replaces
        it with run 2 in the active session, verifies ready health, and dispatches one Feishu recovery notice."""
        repo = str(Path(__file__).resolve().parents[1])
        counter_file = self.root / "starts.txt"
        sock_name = "state-" + service_key(self.state)
        bridge_script = self.root / "fake_bridge.py"
        bridge_script.write_text(
            "import os, signal, sys, threading, time\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {repo!r})\n"
            "from covey.core.process import instance_lock, process_identity\n"
            "from covey.service.boot import serve\n"
            f"counter = Path({str(counter_file)!r})\n"
            "count = int(counter.read_text().strip()) + 1 if counter.exists() else 1\n"
            "counter.write_text(str(count))\n"
            "stop = threading.Event()\n"
            "signal.signal(signal.SIGTERM, lambda *_: stop.set())\n"
            f"sock = instance_lock({sock_name!r})\n"
            "if sock is None:\n"
            "    sys.exit(2)\n"
            "ident = process_identity(os.getpid())\n"
            "def snap():\n"
            "    kc = ({'ok': False, 'has_graphic_access': True, 'session_id': 100001, 'reason': 'no_default_keychain'}\n"
            "          if count == 1 else {'ok': True, 'has_graphic_access': True, 'session_id': 200002, 'reason': 'ok'})\n"
            "    return {'schema_version': 1, 'process': ident, 'status': 'ready', 'keychain': kc}\n"
            "try:\n"
            "    serve(sock, snap, stop)\n"
            "finally:\n"
            "    sock.close()\n",
            encoding="utf-8",
        )
        manifest = register(self.manager_root, self.state, [sys.executable, "-B", str(bridge_script)],
                            workdir=self.root, profile="covey")
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200002, "reason": "ok"}
        sent = []

        def fake_send(argv, **kwargs):
            sent.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "code": 0}), "")

        with mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.down_notice.subprocess.run", side_effect=fake_send):
            # 1. Start run #1 (simulated stale-session Bridge).
            self.manager.reconcile(manifest)
            first = self.status()["process"]
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not query(sock_name, timeout=0.2):
                time.sleep(0.05)
            snap1 = query(sock_name, timeout=1.0)
            self.assertEqual(snap1["keychain"]["session_id"], 100001)

            # 2. Reconcile detects stale session_mismatch and replaces run #1 with run #2.
            self.manager.reconcile(manifest)
            second = self.status()["process"]
            self.assertNotEqual(second["pid"], first["pid"])
            self.assertFalse(is_owned(first))

            # 3. Wait for run #2's real health socket to come up healthy in session 200002.
            deadline = time.monotonic() + 5
            snap2 = None
            while time.monotonic() < deadline:
                cand = query(sock_name, timeout=0.2)
                if cand and cand.get("process") == second:
                    snap2 = cand
                    break
                time.sleep(0.05)
            self.assertIsNotNone(snap2)
            self.assertEqual(snap2["keychain"]["session_id"], 200002)

            # 4. Next reconcile verifies recovery and dispatches owner Feishu notice.
            self.manager.reconcile(manifest)
            self.manager.notices.wait(timeout=5)
            self.manager.tell(manifest, None, alive=True)

        self.assertEqual(counter_file.read_text().strip(), "2")
        self.assertEqual(len(sent), 1)
        text = sent[0][sent[0].index("--text") + 1]
        self.assertIn("macOS 钥匙串会话失效", text)
        self.assertIn("自动重启机器人并恢复正常", text)


class DoctorKeychainTests(unittest.TestCase):
    def test_doctor_flags_stale_bridge_keychain_and_locked_manager_keychain(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            manifest = register(root, state, [sys.executable, "-c", "pass"], workdir=root)
            identity = process_identity(os.getpid())
            manager.save(root / "status" / (service_key(state) + ".json"),
                         {"process": identity, "generation": manifest["generation"]})
            mgr_health = {"process": identity, "lag": 1.0,
                          "keychain": {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}}
            brg_health = {"process": identity, "status": "ready",
                          "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}
            with mock.patch("covey.service.doctor.manager_health", return_value=mgr_health), \
                 mock.patch("covey.service.doctor.query", return_value=brg_health):
                report = doctor.diagnose(root, check_events=False)
            self.assertEqual(report["runtime_status"], "degraded")
            self.assertEqual(report["services"][0]["keychain_stale"], "session_mismatch")
            summary = "\n".join(doctor_words.lines(report, root=str(root), states={manifest["id"]: str(state)}))
            self.assertIn("旧的 macOS 桌面会话", summary)
            self.assertIn("restart", summary)

            locked_mgr = {"process": identity, "lag": 1.0,
                          "keychain": {"ok": False, "has_graphic_access": True, "session_id": 200, "reason": "locked"}}
            level, text, nxt = doctor_words.manager_row(locked_mgr, "")
            self.assertEqual(level, doctor_words.NOTE)
            self.assertIn("拿不到 macOS 登录钥匙串", text)
            self.assertIn("launchctl kickstart -k", nxt)


if __name__ == "__main__":
    unittest.main()
