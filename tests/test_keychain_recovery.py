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
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from covey.app import detached, job_dispatch, launch_submit, proxy as proxy_mod
from covey.backends.agy import bridge as agy_bridge
from covey.core import failure, keychain, result, run_dir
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

    def test_runtime_error_tracks_safe_kind_on_macos_and_is_noop_on_linux(self):
        with mock.patch.object(keychain.sys, "platform", "linux"):
            keychain.note_runtime_error("keychain Get failed: keychain not initialized", source="delivery", now=100.0)
            self.assertIsNone(keychain.runtime_error(now=100.0))

        with mock.patch.object(keychain.sys, "platform", "darwin"):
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

    def test_stale_session_reason_requires_verified_graphic_access_and_repeated_runtime_errors(self):
        mgr_ok = {"ok": True, "has_graphic_access": True, "graphic_access_verified": True, "session_id": 200, "reason": "ok"}
        brg_ok = {"ok": True, "has_graphic_access": True, "graphic_access_verified": True, "session_id": 200, "reason": "ok"}
        self.assertIsNone(keychain.stale_session_reason(mgr_ok, brg_ok, now=100.0))

        # Manager locked, non-GUI, or unverified graphic access (None / omitted) -> NEVER restart Bridge.
        brg_stale = {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "no_default_keychain"}
        for bad_mgr in (
            {"ok": False, "has_graphic_access": True, "session_id": 200, "reason": "locked"},
            {"ok": True, "has_graphic_access": False, "graphic_access_verified": True, "session_id": 200, "reason": "ok"},
            {"ok": True, "has_graphic_access": None, "graphic_access_verified": False, "reason": "ok"},
            {"ok": True, "reason": "ok"},
        ):
            with self.subTest(manager_info=bad_mgr):
                self.assertIsNone(keychain.stale_session_reason(bad_mgr, brg_stale, now=100.0))

        # Mismatched GUI session -> immediate session_mismatch.
        brg_old_sid = {"ok": True, "has_graphic_access": True, "session_id": 100, "reason": "ok"}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_old_sid, now=100.0), "session_mismatch")

        # Same session, Bridge keychain broken while Manager is healthy -> keychain_unavailable.
        brg_broken = {"ok": False, "has_graphic_access": True, "session_id": 200, "reason": "interaction_not_allowed"}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_broken, now=100.0), "keychain_unavailable")

        # Single isolated runtime error NEVER triggers restart (even after 15s); count >= 2 triggers keychain_error.
        brg_single_fresh = {**brg_ok, "runtime_error": {"kind": "not_initialized", "count": 1, "first_at": 98.0, "last_at": 98.0}}
        self.assertIsNone(keychain.stale_session_reason(mgr_ok, brg_single_fresh, now=100.0))
        brg_single_old = {**brg_ok, "runtime_error": {"kind": "not_initialized", "count": 1, "first_at": 85.0, "last_at": 85.0}}
        self.assertIsNone(keychain.stale_session_reason(mgr_ok, brg_single_old, now=100.0))
        brg_repeat = {**brg_ok, "runtime_error": {"kind": "not_initialized", "count": 2, "first_at": 98.0, "last_at": 99.0}}
        self.assertEqual(keychain.stale_session_reason(mgr_ok, brg_repeat, now=100.0), "keychain_error")

    def test_session_info_distinguishes_unverified_from_confirmed_graphic_access(self):
        fake_sec = mock.MagicMock()
        fake_sec.SessionGetInfo.return_value = -60008  # Session probe failed -> unverified.
        fake_sec.SecKeychainCopyDefault.side_effect = lambda ref: (setattr(ref._obj, "value", 1), 0)[1]
        fake_sec.SecKeychainGetStatus.side_effect = lambda _kc, bits: (setattr(bits._obj, "value", 0x3), 0)[1]
        fake_cf = mock.MagicMock()
        with mock.patch.object(keychain.sys, "platform", "darwin"), \
             mock.patch.object(keychain, "_load_darwin_security", return_value=(fake_sec, fake_cf)):
            info = keychain.session_info()
        self.assertTrue(info["ok"])
        self.assertIsNone(info["has_graphic_access"])
        self.assertFalse(info["graphic_access_verified"])
        self.assertIsNone(keychain.stale_session_reason(
            info, {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}, now=100.0,
        ))


class TransportAndAgyClassificationTests(unittest.TestCase):
    def setUp(self):
        keychain.clear_runtime_error()
        self.addCleanup(keychain.clear_runtime_error)

    def test_transport_classifies_local_cli_keychain_error_and_preserves_remote_errors(self):
        with mock.patch.object(keychain.sys, "platform", "darwin"):
            # Real local lark-cli storage error -> keychain (retryable, unambiguous).
            local_proc = subprocess.CompletedProcess(
                ["lark-cli"], 1,
                stdout=json.dumps({"ok": False, "error": {
                    "type": "internal", "subtype": "storage",
                    "message": "keychain Get failed: keychain not initialized",
                }}),
                stderr="",
            )
            payload, fail = transport.decode(local_proc, local_cli=True)
            self.assertIsNone(payload)
            self.assertEqual(fail.category, "keychain")
            self.assertTrue(fail.retryable)
            self.assertFalse(fail.ambiguous)
            self.assertGreaterEqual(fail.retry_after, 10)
            self.assertIn("keychain", delivery.CARD_KEPT)

            # Plain stderr non-JSON local CLI keychain failure -> keychain.
            raw_proc = subprocess.CompletedProcess(["lark-cli"], 1, stdout="", stderr="keychain Get failed: keychain access blocked\n")
            _, raw_fail = transport.decode(raw_proc, local_cli=True)
            self.assertEqual(raw_fail.category, "keychain")

            # Synthetic remote Feishu permission/auth errors whose message mentions keychain MUST stay authentication.
            for remote_payload, expected_cat, rc in (
                ({"ok": False, "error": {"type": "authorization", "code": 99991672,
                                         "message": "permission denied: keychain not initialized"}}, "authentication", 1),
                ({"ok": False, "error": {"type": "auth", "message": "keychain Get failed: keychain not initialized"}}, "authentication", 1),
                ({"ok": False, "error": {"type": "permission", "status_code": 403,
                                         "message": "User interaction is not allowed"}}, "authentication", 1),
                ({"ok": False, "error": {"type": "internal", "message": "keychain not initialized"}}, "authentication", 3),
                ({"ok": False, "error": {"type": "network", "status_code": 502,
                                         "message": "proxy connection refused: keychain access blocked"}}, "network", 1),
                ({"ok": False, "error": {"type": "internal", "code": 99991663,
                                         "message": "keychain not initialized"}}, "api_rejected", 1),
            ):
                with self.subTest(remote=remote_payload, rc=rc):
                    proc = subprocess.CompletedProcess(["lark-cli"], rc, stdout=json.dumps(remote_payload), stderr="")
                    _, got = transport.decode(proc, local_cli=True)
                    self.assertEqual(got.category, expected_cat)

            # Delivery path with remote SDK runner (via='sdk') MUST NOT classify as keychain or write runtime marker.
            def fake_sdk_runner(argv, **kwargs):
                return subprocess.CompletedProcess(
                    argv, 1, stdout="",
                    stderr=json.dumps({"ok": False, "error": {"type": "authorization", "code": 99991672,
                                                              "message": "keychain not initialized"}}),
                )
            fake_sdk_runner.via = "sdk"
            self.assertIsNone(transport.call(["lark-cli", "api", "POST", "/open-apis/im/v1/messages"], runner=fake_sdk_runner))
            self.assertEqual(transport.last_failure().category, "authentication")
            self.assertIsNone(keychain.runtime_error())

            # Even if SDK runner returned type='internal' with keychain text, local_cli=False refuses keychain classification.
            def fake_sdk_internal(argv, **kwargs):
                return subprocess.CompletedProcess(
                    argv, 1, stdout="",
                    stderr=json.dumps({"ok": False, "error": {"type": "internal", "message": "keychain not initialized"}}),
                )
            fake_sdk_internal.via = "sdk"
            self.assertIsNone(transport.call(["lark-cli", "api", "POST", "/open-apis/im/v1/messages"], runner=fake_sdk_internal))
            self.assertEqual(transport.last_failure().category, "unconfirmed")
            self.assertIsNone(keychain.runtime_error())

    def test_non_macos_keeps_exact_baseline_classification_and_no_runtime_markers(self):
        with mock.patch.object(keychain.sys, "platform", "linux"):
            # Synthetic permission error -> authentication (exact baseline).
            perm_proc = subprocess.CompletedProcess(
                ["lark-cli"], 1,
                stdout=json.dumps({"ok": False, "error": {"type": "authorization", "code": 99991672,
                                                          "message": "keychain not initialized"}}),
                stderr="",
            )
            _, perm_fail = transport.decode(perm_proc, local_cli=True)
            self.assertEqual(perm_fail.category, "authentication")

            # Even local storage JSON or plain stderr with keychain text stays unconfirmed on Linux (exact baseline).
            local_proc = subprocess.CompletedProcess(
                ["lark-cli"], 1,
                stdout=json.dumps({"ok": False, "error": {"type": "internal", "subtype": "storage",
                                                          "message": "keychain Get failed: keychain not initialized"}}),
                stderr="",
            )
            _, local_fail = transport.decode(local_proc, local_cli=True)
            self.assertEqual(local_fail.category, "unconfirmed")

            raw_proc = subprocess.CompletedProcess(["lark-cli"], 1, stdout="", stderr="keychain Get failed: keychain access blocked")
            _, raw_fail = transport.decode(raw_proc, local_cli=True)
            self.assertEqual(raw_fail.category, "unconfirmed")

            # Connections, events, and agy on Linux never write runtime markers or reclassify to keychain_unavailable.
            with mock.patch("covey.feishu.connections.run_cli", return_value=raw_proc):
                with self.assertRaises(connections.EventStatusUnavailable):
                    connections.event_status_apps("covey")
            health = events.ConsumerHealth("im.message.receive_v1")
            health.stderr(json.dumps({"error": {"type": "internal", "message": "keychain Get failed: keychain access blocked"}}))
            self.assertIsNone(keychain.runtime_error())

            rows = mock.Mock(invalid=False, result=None, sid=None)
            self.assertEqual(
                agy_bridge.outcome(rows, 1, "Error: authentication required\nkeychain not initialized\n", None),
                ("failed", "authentication_error"),
            )

    def test_event_status_and_consumer_record_local_only_and_clear_on_success(self):
        with mock.patch.object(keychain.sys, "platform", "darwin"):
            # Remote auth error on event consumer must NOT write runtime marker.
            health = events.ConsumerHealth("im.message.receive_v1")
            health.stderr(json.dumps({"error": {"type": "permission", "code": 99991672,
                                                "message": "keychain not initialized"}}))
            self.assertIsNone(keychain.runtime_error())

            # Local CLI storage error on event_status writes marker, success clears it.
            bad = subprocess.CompletedProcess(["lark-cli"], 1, stdout="", stderr="keychain Get failed: keychain not initialized")
            with mock.patch("covey.feishu.connections.run_cli", return_value=bad):
                with self.assertRaises(connections.EventStatusUnavailable):
                    connections.event_status_apps("covey")
            self.assertEqual(keychain.runtime_error()["kind"], "not_initialized")

            good = subprocess.CompletedProcess(["lark-cli"], 0, stdout=json.dumps({"apps": []}), stderr="")
            with mock.patch("covey.feishu.connections.run_cli", return_value=good):
                self.assertEqual(connections.event_status_apps("covey"), [])
            self.assertIsNone(keychain.runtime_error())

            health.stderr(json.dumps({"error": {"type": "internal", "subtype": "storage",
                                                "message": "keychain Get failed: keychain access blocked"}}))
            self.assertEqual(keychain.runtime_error()["kind"], "access_blocked")
            health.stderr("[event] ready event_key=im.message.receive_v1")
            self.assertIsNone(keychain.runtime_error())

    def test_agy_outcome_distinguishes_keychain_unavailable_and_ignores_lark_cli_runtime_markers(self):
        rows = mock.Mock(invalid=False, result=None, sid=None)
        stderr = "Error: authentication required. Run 'agy' to log in, then retry.\n"
        with mock.patch.object(keychain.sys, "platform", "darwin"):
            # Even with repeated lark-cli runtime errors recorded, a healthy macOS session keeps agy as authentication_error.
            keychain.note_runtime_error("keychain Get failed: keychain not initialized", source="delivery", now=100.0)
            keychain.note_runtime_error("keychain Get failed: keychain not initialized", source="delivery", now=101.0)
            with mock.patch.object(keychain, "session_info", return_value={"ok": True, "has_graphic_access": True, "reason": "ok"}):
                self.assertEqual(agy_bridge.outcome(rows, 1, stderr, None), ("failed", "authentication_error"))

            # When macOS session probe itself reports broken keychain, agy classifies as keychain_unavailable.
            with mock.patch.object(keychain, "session_info", return_value={"ok": False, "has_graphic_access": True, "reason": "no_default_keychain"}):
                self.assertEqual(agy_bridge.outcome(rows, 1, stderr, None), ("failed", "keychain_unavailable"))

        self.assertIn("keychain_unavailable", result.ERROR_CODES)
        view = failure.failure_view({"status": "failed", "failure_code": "keychain_unavailable", "backend": "agy",
                                     "topic_id": "t1"})
        self.assertIn("钥匙串", view["title"])
        self.assertNotIn("重新登录", view["title"])

    def test_init_target_accepts_local_keychain_and_rejects_remote_auth(self):
        from covey.app import unified
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bot-identity.json").write_text(json.dumps({
                "app_id": "cli_app", "owner": "ou_owner1", "profile": "covey", "bot_open_id": "ou_bot1",
            }))

            def make_app():
                app = unified.UnifiedBridgeApp.__new__(unified.UnifiedBridgeApp)
                app.expected_app_id = "cli_app"
                app.owner = ""
                app.pairing_file = None
                app.runtime = mock.MagicMock()
                app.runtime.access = mock.MagicMock()
                app.bot_open_id = mock.MagicMock(return_value="")
                return app

            ctx = SimpleNamespace(state_dir=state, profile="covey")
            with mock.patch.object(unified.sys, "platform", "darwin"), \
                 mock.patch.object(keychain.sys, "platform", "darwin"):
                app = make_app()
                with mock.patch("covey.app.unified.run_json",
                                side_effect=RuntimeError("lark-cli failed: keychain Get failed: keychain not initialized")):
                    app.init_target(ctx)
                self.assertEqual(app.runtime.owner_open_id, "ou_owner1")

                # Remote authorization JSON carrying keychain text must NOT be treated as transient.
                remote_err = json.dumps({"ok": False, "error": {
                    "type": "authorization", "code": 99991672, "message": "keychain not initialized",
                }})
                with mock.patch("covey.app.unified.run_json", side_effect=RuntimeError(f"lark-cli failed: {remote_err}")):
                    with self.assertRaises(RuntimeError):
                        make_app().init_target(ctx)

            # On Linux: keep exact baseline behavior (access blocked falls back, not initialized raises).
            with mock.patch.object(unified.sys, "platform", "linux"), \
                 mock.patch.object(keychain.sys, "platform", "linux"):
                app = make_app()
                with mock.patch("covey.app.unified.run_json",
                                side_effect=RuntimeError("lark-cli failed: keychain Get failed: keychain access blocked")):
                    app.init_target(ctx)
                self.assertEqual(app.runtime.owner_open_id, "ou_owner1")
                with mock.patch("covey.app.unified.run_json",
                                side_effect=RuntimeError("lark-cli failed: keychain Get failed: keychain not initialized")):
                    with self.assertRaises(RuntimeError):
                        make_app().init_target(ctx)

    def test_init_target_preserves_cli_exit_code_and_stdout_json_on_macos(self):
        """Regression for Blocker 4: run_json must preserve returncode and both stdout+stderr so macOS
        init_target rejects remote permission/auth errors even when stderr mentions keychain."""
        from covey.app import unified
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / "bot-identity.json").write_text(json.dumps({
                "app_id": "cli_app", "owner": "ou_owner1", "profile": "covey", "bot_open_id": "ou_bot1",
            }))

            def make_app():
                app = unified.UnifiedBridgeApp.__new__(unified.UnifiedBridgeApp)
                app.expected_app_id = "cli_app"
                app.owner = ""
                app.pairing_file = None
                app.runtime = mock.MagicMock()
                app.runtime.access = mock.MagicMock()
                app.bot_open_id = mock.MagicMock(return_value="")
                return app

            ctx = SimpleNamespace(state_dir=state, profile="covey")
            with mock.patch.object(unified.sys, "platform", "darwin"), \
                 mock.patch.object(keychain.sys, "platform", "darwin"):
                # 1. Exit code 3 (remote permission/auth) with keychain text on stderr must NOT use saved binding.
                rc3 = subprocess.CompletedProcess(
                    ["lark-cli"], 3, stdout="", stderr="keychain Get failed: keychain not initialized\n",
                )
                with mock.patch("covey.app.unified.subprocess.run", return_value=rc3):
                    with self.assertRaises(RuntimeError):
                        make_app().init_target(ctx)

                # 2. Structured authorization JSON on stdout + non-empty keychain stderr must NOT use saved binding.
                both = subprocess.CompletedProcess(
                    ["lark-cli"], 1,
                    stdout=json.dumps({"ok": False, "error": {
                        "type": "authorization", "code": 99991672, "message": "keychain not initialized",
                    }}),
                    stderr="keychain Get failed: keychain not initialized\n",
                )
                with mock.patch("covey.app.unified.subprocess.run", return_value=both):
                    with self.assertRaises(RuntimeError):
                        make_app().init_target(ctx)

                # 3. Real local CLI storage keychain failure (rc=1, no remote code/type) still falls back safely.
                local = subprocess.CompletedProcess(
                    ["lark-cli"], 1,
                    stdout=json.dumps({"ok": False, "error": {
                        "type": "internal", "subtype": "storage",
                        "message": "keychain Get failed: keychain not initialized",
                    }}),
                    stderr="",
                )
                app = make_app()
                with mock.patch("covey.app.unified.subprocess.run", return_value=local):
                    app.init_target(ctx)
                self.assertEqual(app.runtime.owner_open_id, "ou_owner1")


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

    def test_ensure_manager_refuses_direct_fallback_when_launchd_gui_domain_unavailable(self):
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "boot-installation.json").write_text(json.dumps({"mode": "launchd", "label": "com.covey.manager"}))
        with mock.patch.object(manager.sys, "platform", "darwin"), \
             mock.patch.object(manager, "instance_lock", side_effect=lambda _: mock.MagicMock()), \
             mock.patch("covey.service.launchd.kickstart", return_value=False) as kick, \
             mock.patch.object(manager.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError) as ctx:
                manager.ensure_manager(self.root)
        self.assertIn("refusing direct fallback", str(ctx.exception))
        kick.assert_called_once_with("com.covey.manager")
        popen.assert_not_called()

        # Even if kickstart returns True, failing to acquire the manager lock must still refuse Popen fallback.
        now = [0.0]

        def fake_monotonic():
            now[0] += 1.5
            return now[0]

        with mock.patch.object(manager.sys, "platform", "darwin"), \
             mock.patch.object(manager, "instance_lock", side_effect=lambda _: mock.MagicMock()), \
             mock.patch("covey.service.launchd.kickstart", return_value=True) as kick2, \
             mock.patch.object(manager.time, "monotonic", side_effect=fake_monotonic), \
             mock.patch.object(manager.time, "sleep"), \
             mock.patch.object(manager.subprocess, "Popen") as popen2:
            with self.assertRaises(RuntimeError):
                manager.ensure_manager(self.root)
        kick2.assert_called_once_with("com.covey.manager")
        popen2.assert_not_called()

    def test_ensure_manager_allows_direct_popen_without_launchd(self):
        # No boot-installation.json -> direct Popen allowed (no launchd installed).
        with mock.patch.object(manager.sys, "platform", "darwin"), \
             mock.patch.object(manager, "instance_lock", side_effect=lambda _: mock.MagicMock()), \
             mock.patch("covey.service.launchd.kickstart") as kick, \
             mock.patch.object(manager.subprocess, "Popen") as popen:
            manager.ensure_manager(self.root)
        kick.assert_not_called()
        popen.assert_called_once()

        # mode == 'manager' (explicit non-launchd install) -> direct Popen allowed.
        (self.root / "boot-installation.json").write_text(json.dumps({"mode": "manager"}))
        with mock.patch.object(manager.sys, "platform", "darwin"), \
             mock.patch.object(manager, "instance_lock", side_effect=lambda _: mock.MagicMock()), \
             mock.patch("covey.service.launchd.kickstart") as kick2, \
             mock.patch.object(manager.subprocess, "Popen") as popen2:
            manager.ensure_manager(self.root)
        kick2.assert_not_called()
        popen2.assert_called_once()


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

    def test_race_unprotected_job_arriving_between_idle_check_and_stop_aborts_restart(self):
        """Adversarial TOCTOU test: initial check sees idle, then an unprotected running job appears before stop;
        post-gate re-check under restart_gate_lock must abort and NEVER call terminate_owned."""
        manifest = self.register()
        self.manager.reconcile(manifest)
        first = self.status()["process"]
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        stale_health = {"process": first, "status": "ready",
                        "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}

        real_refusals = manager.restart_refusals
        calls = [0]

        def racing_refusals(state_path):
            calls[0] += 1
            if calls[0] == 1:
                # Initial check is idle; simulate an unprotected running job arriving right before the gate closes.
                jobs_dir = Path(state_path) / "jobs"
                jobs_dir.mkdir(parents=True, exist_ok=True)
                (jobs_dir / "race.json").write_text(json.dumps({
                    "key": "race-key", "job_id": 99, "status": "running",
                }))
                return []
            return real_refusals(state_path)

        with mock.patch("covey.service.manager.query", return_value=stale_health), \
             mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.restart_refusals", side_effect=racing_refusals), \
             mock.patch("covey.service.manager.terminate_owned") as stop_mock:
            self.manager.reconcile(manifest)

        stop_mock.assert_not_called()
        self.assertEqual(calls[0], 2)
        self.assertEqual(self.status()["process"], first)
        self.assertEqual(self.status()["keychain_recovery"]["state"], "deferred")
        self.assertTrue(is_owned(first))
        self.assertFalse(run_dir.restart_gate_path(self.state).exists())

    def test_deploy_lock_held_across_stop_and_start_blocks_concurrent_deploy(self):
        manifest = self.register()
        self.manager.reconcile(manifest)
        first = self.status()["process"]
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        stale_health = {"process": first, "status": "ready",
                        "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}

        # 1. Another deploy already holds deploy.lock -> keychain recovery defers without stopping Bridge.
        with manager.deploy_lock(self.manager_root, take=True, what="concurrent deploy"):
            with mock.patch("covey.service.manager.query", return_value=stale_health), \
                 mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
                 mock.patch("covey.service.manager.terminate_owned") as stop_mock:
                self.manager.reconcile(manifest)
        stop_mock.assert_not_called()
        self.assertEqual(self.status()["keychain_recovery"]["state"], "deferred_deploy")
        self.assertTrue(is_owned(first))

        # 2. While keychain recovery stops AND restarts Bridge, deploy.lock stays held (concurrent deploy refused).
        observed = {}
        real_terminate = manager.terminate_owned
        real_start = self.manager._start

        def assert_locked_during(label):
            with self.assertRaises(ValueError):
                with manager.deploy_lock(self.manager_root, take=True, what="probe"):
                    pass
            holder = json.loads((self.manager_root / "deploy.lock").read_text())
            observed[label] = {
                "command": holder.get("command"),
                "gate_exists": run_dir.restart_gate_path(self.state).exists(),
            }

        def wrapped_terminate(ident, *args, **kwargs):
            assert_locked_during("terminate")
            return real_terminate(ident, *args, **kwargs)

        def wrapped_start(*args, **kwargs):
            assert_locked_during("start")
            return real_start(*args, **kwargs)

        with mock.patch("covey.service.manager.query", return_value=stale_health), \
             mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.terminate_owned", side_effect=wrapped_terminate), \
             mock.patch.object(self.manager, "_start", side_effect=wrapped_start):
            self.manager.reconcile(manifest)

        self.assertEqual(observed["terminate"], {"command": "keychain auto-recovery", "gate_exists": True})
        self.assertEqual(observed["start"], {"command": "keychain auto-recovery", "gate_exists": False})
        # After reconcile completes, deploy.lock is released again.
        with manager.deploy_lock(self.manager_root, take=True, what="after"):
            pass

    def test_restart_gate_seals_bridge_unprotected_entries_and_self_heals_stale_gate(self):
        # Stale gate owned by a dead PID self-heals immediately.
        run_dir.restart_gate_path(self.state).write_text(json.dumps({
            "schema_version": 1, "reason": "stale", "at": time.time(), "expires_at": time.time() + 60,
            "process": {"pid": 999999, "start_ticks": 1},
        }))
        self.assertFalse(run_dir.restart_gate_active(self.state))
        self.assertFalse(run_dir.restart_gate_path(self.state).exists())

        # Active gate seals: detached runner spawn, non-detached JobDispatch, proxy send, and launch worktree start.
        with mock.patch.object(run_dir, "RESTART_GATE_WAIT", 0.05), \
             run_dir.restart_gate(self.state, reason="keychain:session_mismatch"):
            self.assertTrue(run_dir.restart_gate_active(self.state))

            # 1. detached.run_detached refuses to spawn runner while gate is active.
            fake_job = SimpleNamespace(
                detached_run_dir=None, execution_lock=threading.Lock(),
                cancelled_before_start=False, execution_started=False,
            )
            fake_gw = SimpleNamespace(runtime=SimpleNamespace(shutdown=threading.Event()))
            fake_app = SimpleNamespace(spec=SimpleNamespace(name="codex"), runtime=mock.MagicMock())
            fake_ctx = SimpleNamespace(state_dir=self.state)
            with mock.patch("covey.app.detached.start_runner") as spawn_mock:
                detached.run_detached(fake_gw, fake_app, fake_job, fake_ctx)
            spawn_mock.assert_not_called()
            self.assertFalse(fake_job.execution_started)

            # 2. Non-detached JobDispatch refuses to mark running / execute job while gate is active.
            class FakeDispatch(job_dispatch.JobDispatch):
                def __init__(self, app_obj):
                    self.apps = {"codex": app_obj}
                    self.runtime = SimpleNamespace(
                        in_runner=False, shutdown=threading.Event(), detached=lambda: False, log=lambda *_: None,
                    )
                def refuse_source(self, *args):
                    return False

            harness_app = mock.MagicMock()
            harness_app.harness.context = SimpleNamespace(state_dir=self.state, topic_id="")
            disp = FakeDispatch(harness_app)
            job2 = SimpleNamespace(
                job_id=7, message_id="m7", harness_id="codex", detached_run_dir=None,
                cancelled_before_start=False, topic_id="", binding_revision=0, progress=None,
            )
            with mock.patch("covey.app.job_dispatch.check_or_raise"), \
                 mock.patch("covey.app.job_dispatch.context_for_job", return_value=harness_app.harness.context):
                disp._process_reply_job(job2, SimpleNamespace(state_dir=self.state))
            harness_app.record_job_state.assert_not_called()
            harness_app.process_reply_job.assert_not_called()

            # 3. Proxy.send defers (returns LATER) without moving batch to 'sending'.
            p = proxy_mod.Proxy.__new__(proxy_mod.Proxy)
            p.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None)
            p.lock = threading.Lock()
            p.web_lock = threading.Lock()
            p.stopped = lambda *a: None
            p.web = SimpleNamespace(owner_replied=lambda *a: False, web_send=mock.MagicMock())
            batch = {"id": "b12345678", "contact": "c1", "status": "submitted", "attempts": 0}
            with mock.patch("covey.app.proxy.records.read_batches", return_value=[]), \
                 mock.patch("covey.app.proxy.records.move_batch") as move_mock:
                res = p.send(SimpleNamespace(state_dir=self.state), {}, {"key": "c1"}, batch, "hi", 1)
            self.assertEqual(res, proxy_mod.LATER)
            move_mock.assert_not_called()
            p.web.web_send.assert_not_called()

            # 4. launch_submit worktree start raises ValueError without writing creating_worktree.
            token = "a" * 24
            forms_dir = self.state / "launch-forms"
            forms_dir.mkdir(parents=True, exist_ok=True)
            form_path = forms_dir / f"{token}.json"
            form_path.write_text(json.dumps({
                "topic_id": "t1", "chat_id": "oc_1", "new_topic": False,
                "status": "ready", "selected_model": "m1", "selected_run_mode": "worktree",
            }))
            topic_dir = self.state / "topics" / "t1"
            topic_dir.mkdir(parents=True, exist_ok=True)
            launch_ctx = SimpleNamespace(
                state_dir=self.state, topic_id="t1", default_workdir=self.root,
                history_path=topic_dir / "history.jsonl",
            )
            launch_app = SimpleNamespace(
                runtime=SimpleNamespace(
                    shutdown=threading.Event(),
                    access=SimpleNamespace(is_owner=lambda *_: True, allows_device=lambda *_: True),
                    log=lambda *_: None,
                ),
            )
            choice = {"harness": "codex", "label": "Codex", "model": "gpt-5", "effort": "medium"}
            binding = SimpleNamespace(value=str(self.root), workdir=self.root, device="")
            with mock.patch("covey.app.launch_submit._launch_record_state", return_value=None), \
                 mock.patch("covey.app.launch_submit._launch_fields", return_value={}), \
                 mock.patch("covey.app.launch_submit._launch_model", return_value=("m1", choice)), \
                 mock.patch("covey.app.launch_submit._launch_effort", return_value=("medium", "medium")), \
                 mock.patch("covey.app.launch_submit.run_choice", return_value=("gpt-5", "medium")), \
                 mock.patch("covey.app.launch_submit.chosen_work_mode", return_value="focus"), \
                 mock.patch("covey.app.launch_submit._launch_workspace", return_value=("ws", "worktree")), \
                 mock.patch("covey.app.launch_submit.route_locked", return_value=False), \
                 mock.patch("covey.app.launch_submit.workspace_locked", return_value=False), \
                 mock.patch("covey.app.launch_submit._waiting_jobs", return_value=[{"key": "j1"}]), \
                 mock.patch("covey.app.launch_submit.resolve_binding", return_value=("ws", binding)), \
                 mock.patch("covey.app.launch_submit.check_execution_target"), \
                 mock.patch("covey.app.launch_submit.plan_topic_worktree", return_value={"path": str(self.root / "wt")}):
                with self.assertRaises(ValueError) as lctx:
                    launch_submit._submit_launch_form(
                        launch_app, launch_ctx,
                        {"action_name": f"{launch_submit.SUBMIT_PREFIX}{token}", "chat_id": "oc_1", "operator_id": "ou_1"},
                    )
            self.assertIn("自动重启恢复", str(lctx.exception))
            self.assertEqual(read_json(form_path)["status"], "ready")

            # 5. enter_unprotected yields False while gate is active.
            with run_dir.enter_unprotected(self.state, wait=0.05) as allowed:
                self.assertFalse(allowed)

        # Gate cleared -> enter_unprotected succeeds.
        self.assertFalse(run_dir.restart_gate_active(self.state))
        with run_dir.enter_unprotected(self.state, wait=0.05) as allowed:
            self.assertTrue(allowed)

    def test_restart_gate_stays_sealed_when_owned_state_is_indeterminate_until_exit_or_expiry(self):
        """Regression for Blocker 1: transient identity-lookup unavailability (owned_state -> None while
        same-UID PID still exists) must keep the gate sealed until confirmed exit (False) or TTL expiry."""
        manifest = self.register()
        self.manager.reconcile(manifest)
        first = self.status()["process"]
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        stale_health = {"process": first, "status": "ready",
                        "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}
        real_terminate = manager.terminate_owned
        probe = {}

        def check_during_stop(ident, *args, **kwargs):
            # Simulate transient macOS ps timeout (process_identity=None, is_zombie_or_gone=None, PID alive -> owned_state=None).
            with mock.patch("covey.core.process.process_identity", return_value=None), \
                 mock.patch("covey.core.process.procfs.is_zombie_or_gone", return_value=None), \
                 mock.patch("covey.core.process.os.path.isdir", return_value=False):
                probe["active"] = run_dir.restart_gate_active(self.state)
                probe["exists_after"] = run_dir.restart_gate_path(self.state).exists()
                with run_dir.enter_unprotected(self.state, wait=0.05) as allowed:
                    probe["allowed"] = allowed
            return real_terminate(ident, *args, **kwargs)

        with mock.patch("covey.service.manager.query", return_value=stale_health), \
             mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
             mock.patch("covey.service.manager.terminate_owned", side_effect=check_during_stop):
            self.manager.reconcile(manifest)

        self.assertEqual(probe, {"active": True, "exists_after": True, "allowed": False})

        # Also verify TTL expiry releases an indeterminate gate, and confirmed exit (False) releases it early.
        with run_dir.restart_gate(self.state, reason="ttl-test", ttl=5.0):
            expires = read_json(run_dir.restart_gate_path(self.state))["expires_at"]
            with mock.patch("covey.core.process.process_identity", return_value=None), \
                 mock.patch("covey.core.process.procfs.is_zombie_or_gone", return_value=None), \
                 mock.patch("covey.core.process.os.path.isdir", return_value=False):
                self.assertTrue(run_dir.restart_gate_active(self.state, now=expires - 1.0))
                self.assertTrue(run_dir.restart_gate_path(self.state).exists())
                self.assertFalse(run_dir.restart_gate_active(self.state, now=expires + 1.0))
                self.assertFalse(run_dir.restart_gate_path(self.state).exists())

    def test_restart_gate_lock_coordinates_across_processes_with_different_lock_roots(self):
        """Regression for Blocker 2: Manager (no COVEY_LOCK_ROOT) and Bridge (with COVEY_LOCK_ROOT)
        must lock the exact same inode so their restart gate and admission checks serialize properly."""
        repo = str(Path(__file__).resolve().parents[1])
        bridge_lock_root = self.root / "bridge-lock-root"
        bridge_lock_root.mkdir(mode=0o700)
        held_flag = self.root / "held.txt"
        release_flag = self.root / "release.txt"
        acquired_flag = self.root / "acquired.txt"
        waiter_ready = self.root / "waiter_ready.txt"

        holder_code = (
            "import sys, time\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {repo!r})\n"
            "from covey.core import run_dir\n"
            f"state = Path({str(self.state)!r})\n"
            f"held = Path({str(held_flag)!r})\n"
            f"rel = Path({str(release_flag)!r})\n"
            "with run_dir.restart_gate_lock(state):\n"
            "    held.write_text('1')\n"
            "    deadline = time.monotonic() + 10.0\n"
            "    while not rel.exists() and time.monotonic() < deadline:\n"
            "        time.sleep(0.02)\n"
        )
        waiter_code = (
            "import sys\n"
            "from pathlib import Path\n"
            f"sys.path.insert(0, {repo!r})\n"
            "from covey.core import run_dir\n"
            f"state = Path({str(self.state)!r})\n"
            f"ready = Path({str(waiter_ready)!r})\n"
            f"acq = Path({str(acquired_flag)!r})\n"
            "ready.write_text('1')\n"
            "with run_dir.restart_gate_lock(state):\n"
            "    acq.write_text('1')\n"
        )
        bridge_env = {**os.environ, "COVEY_LOCK_ROOT": str(bridge_lock_root)}
        manager_env = {k: v for k, v in os.environ.items() if k != "COVEY_LOCK_ROOT"}

        holder = subprocess.Popen([sys.executable, "-B", "-c", holder_code], env=bridge_env)
        waiter = None
        try:
            deadline = time.monotonic() + 5.0
            while not held_flag.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(held_flag.exists(), "holder failed to acquire restart_gate_lock")

            waiter = subprocess.Popen([sys.executable, "-B", "-c", waiter_code], env=manager_env)
            deadline = time.monotonic() + 5.0
            while not waiter_ready.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(waiter_ready.exists(), "waiter failed to start")
            time.sleep(0.4)
            # Manager MUST still be waiting while Bridge holds the lock (same inode despite different COVEY_LOCK_ROOT).
            self.assertIsNone(waiter.poll(), "Manager bypassed Bridge's lock across different COVEY_LOCK_ROOT!")
            self.assertFalse(acquired_flag.exists())

            release_flag.write_text("go")
            self.assertEqual(holder.wait(timeout=5), 0)
            self.assertEqual(waiter.wait(timeout=5), 0)
            self.assertTrue(acquired_flag.exists())
        finally:
            release_flag.write_text("go")
            for proc in (holder, waiter):
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=3)

    def test_submission_gate_rejection_never_leaves_dangling_queued_card(self):
        """Regression for Blocker 3: active restart gate must reject submission BEFORE prestart_runner and
        BEFORE sending an '已入队' streaming card; if the gate opens mid-card-send, not_queued must settle it."""
        from covey.app.submission import Submission

        def make_submission(create_card_side_effect=None):
            runtime = SimpleNamespace(
                shutdown=threading.Event(),
                log=lambda *_: None,
                unregister_reply_job=mock.MagicMock(),
                enqueue_reply_job=mock.MagicMock(),
            )
            cards = SimpleNamespace(
                streaming=True,
                create_streaming_reply=mock.MagicMock(side_effect=create_card_side_effect),
                card_facts=mock.MagicMock(),
            )
            controls = SimpleNamespace(
                prepare_waiting_answer=mock.MagicMock(return_value=None),
                not_queued=mock.MagicMock(),
            )
            harness = SimpleNamespace(name="codex", voice=mock.MagicMock())
            record_job_state = mock.MagicMock()
            sub = Submission(
                harness,
                runtime=runtime,
                messenger=mock.MagicMock(),
                cards=cards,
                models=mock.MagicMock(),
                controls=controls,
                record_job_state=record_job_state,
                topics=mock.MagicMock(),
            )
            job = SimpleNamespace(
                job_id=55, message_id="om_gate_55", chat_id="oc_chat", topic_id="t_55",
                progress=None, card_deferred=False, card_after=0, top_message="",
                source=None, start_held_until=0, workspace_name="", workdir="",
                model="gpt-5.4", effort="high", harness_capabilities=SimpleNamespace(steering=False),
                user_text="hi", steer_target_job_id=0,
            )
            ctx = SimpleNamespace(state_dir=self.state, profile="covey", topic_id="t_55")
            plan = {"ahead": 0, "jobs_ahead": [], "capacity_full": False, "steer": False, "follow_up": False}
            return sub, runtime, cards, controls, record_job_state, job, ctx, plan

        # Path A: Gate already active before publish_submission -> NO prestart_runner, NO card sent, NO record written.
        sub, runtime, cards, controls, record_job_state, job, ctx, plan = make_submission(
            create_card_side_effect=lambda *a, **k: SimpleNamespace(card_id="c_should_not_exist"),
        )
        with mock.patch.object(run_dir, "RESTART_GATE_WAIT", 0.05), \
             mock.patch("covey.app.submission.prestart_runner") as prestart, \
             mock.patch("covey.app.submission.placement.quiet", return_value=False), \
             run_dir.restart_gate(self.state, reason="keychain:session_mismatch"):
            with self.assertRaises(RuntimeError):
                sub.publish_submission(ctx, job, plan)
        prestart.assert_not_called()
        cards.create_streaming_reply.assert_not_called()
        record_job_state.assert_not_called()
        runtime.enqueue_reply_job.assert_not_called()
        runtime.unregister_reply_job.assert_called_once_with(job)

        # Path B: Gate opens DURING create_streaming_reply -> card was sent, enter_unprotected rejects,
        # and controls.not_queued MUST be called to transition the card/record to explicit failure.
        gate_holder = []

        def open_gate_while_sending(*a, **k):
            cm = run_dir.restart_gate(self.state, reason="keychain:session_mismatch")
            cm.__enter__()
            gate_holder.append(cm)
            return SimpleNamespace(card_id="c_sent_before_gate")

        sub2, runtime2, cards2, controls2, record_job_state2, job2, ctx2, plan2 = make_submission(
            create_card_side_effect=open_gate_while_sending,
        )
        try:
            with mock.patch.object(run_dir, "RESTART_GATE_WAIT", 0.05), \
                 mock.patch("covey.app.submission.prestart_runner"), \
                 mock.patch("covey.app.submission.placement.quiet", return_value=False):
                with self.assertRaises(RuntimeError):
                    sub2.publish_submission(ctx2, job2, plan2)
        finally:
            for cm in gate_holder:
                cm.__exit__(None, None, None)
        cards2.create_streaming_reply.assert_called_once()
        runtime2.enqueue_reply_job.assert_not_called()
        runtime2.unregister_reply_job.assert_called_once_with(job2)
        controls2.not_queued.assert_called_once()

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


class InflightWindowRecoveryTests(unittest.TestCase):
    """Per-window regression tests closing the card-send / pre-commit restart interleave across all Bridge entry classes.

    Every test here fails on old candidate 99a8744b and passes after the unified pending-intents mechanism:
      1) While external card/send acknowledgement is pending, Manager's restart_refusals sees busy and defers stop.
      2) When old Bridge exits before acknowledgement returns, reconcile_pending_intents marks the intent uncertain
         (auto_resend=False) and a replay never auto-resends.
    """

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.state = self.root / "state"
        self.state.mkdir(parents=True, exist_ok=True)
        self.svc_root = self.root / "svc"
        self.manager = Manager(self.svc_root)

    def tearDown(self):
        try:
            for path in (self.svc_root / "status").glob("*.json"):
                row = manager.read_json(path, {}) or {}
                proc = row.get("process")
                if isinstance(proc, dict):
                    manager.terminate_owned(proc, timeout=2)
            for proc in list(self.manager.children.values()):
                if proc.poll() is None:
                    proc.kill()
                proc.wait(timeout=2)
        finally:
            self._tmp.cleanup()

    def _stale_reconcile(self):
        manifest = register(self.svc_root, self.state, [sys.executable, "-c", "import time; time.sleep(30)"],
                            workdir=self.root)
        self.manager.reconcile(manifest)
        status_path = self.svc_root / "status" / (service_key(self.state) + ".json")
        first = json.loads(status_path.read_text())["process"]
        mgr_kc = {"ok": True, "has_graphic_access": True, "session_id": 200, "reason": "ok"}
        stale = {"process": first, "status": "ready",
                 "keychain": {"ok": False, "has_graphic_access": True, "session_id": 100, "reason": "locked"}}
        return manifest, status_path, first, mgr_kc, stale

    def test_submission_and_retry_window_blocks_manager_while_card_ack_pending_and_reconciles_exit_as_uncertain(self):
        """Window 1 (Submission & Retry): reproduces T159 card-restart-interleave.log verbatim."""
        from covey.app.submission import Submission
        from covey.app.task_controls import TaskControls

        manifest, status_path, first, mgr_kc, stale = self._stale_reconcile()
        in_card = threading.Event()
        release_card = threading.Event()
        seen_refusals = []
        stop_called = []

        def slow_card(*a, **k):
            in_card.set()
            release_card.wait(5)
            return SimpleNamespace(card_id="c_live_1", message_id="om_card_1")

        runtime = SimpleNamespace(
            shutdown=threading.Event(),
            log=lambda *_: None,
            unregister_reply_job=mock.MagicMock(),
            enqueue_reply_job=mock.MagicMock(),
        )
        cards = SimpleNamespace(streaming=True, create_streaming_reply=mock.MagicMock(side_effect=slow_card),
                                card_facts=mock.MagicMock())
        controls = SimpleNamespace(prepare_waiting_answer=mock.MagicMock(return_value=None), not_queued=mock.MagicMock())
        harness = SimpleNamespace(name="codex", voice=mock.MagicMock())
        sub = Submission(harness, runtime=runtime, messenger=mock.MagicMock(), cards=cards,
                         models=mock.MagicMock(), controls=controls, record_job_state=mock.MagicMock(),
                         topics=mock.MagicMock())
        job = SimpleNamespace(
            job_id=71, message_id="om_interleave_71", chat_id="oc_chat", topic_id="t_71",
            progress=None, card_deferred=False, card_after=0, top_message="",
            source=None, start_held_until=0, workspace_name="", workdir="",
            model="gpt-5.4", effort="high", harness_capabilities=SimpleNamespace(steering=False),
            user_text="hi", steer_target_job_id=0,
        )
        ctx = SimpleNamespace(state_dir=self.state, profile="covey", topic_id="t_71")
        plan = {"ahead": 0, "jobs_ahead": [], "capacity_full": False, "steer": False, "follow_up": False}

        err = []

        def run_sub():
            try:
                with mock.patch("covey.app.submission.prestart_runner"), \
                     mock.patch("covey.app.submission.placement.quiet", return_value=False):
                    sub.publish_submission(ctx, job, plan)
            except BaseException as exc:  # noqa: BLE001
                err.append(exc)

        t = threading.Thread(target=run_sub)
        t.start()
        self.assertTrue(in_card.wait(5), "submission did not enter create_streaming_reply")
        try:
            # While Feishu card ack is pending, Manager idle check MUST see busy and NEVER stop Bridge.
            seen_refusals.extend(manager.restart_refusals(self.state))
            with mock.patch("covey.service.manager.query", return_value=stale), \
                 mock.patch("covey.service.manager.keychain.session_info", return_value=mgr_kc), \
                 mock.patch("covey.service.manager.terminate_owned",
                            side_effect=lambda *a, **k: stop_called.append(True)):
                self.manager.reconcile(manifest)
        finally:
            release_card.set()
            t.join(5)

        self.assertEqual(err, [])
        self.assertTrue(any("submission" in r for r in seen_refusals), f"expected refusal, got {seen_refusals}")
        self.assertEqual(stop_called, [], "Manager stopped Bridge while card ack was pending!")
        st = json.loads(status_path.read_text())
        self.assertEqual(st["process"], first)
        self.assertEqual(st["keychain_recovery"]["state"], "deferred")
        # After commit, pending intent is cleaned up.
        self.assertEqual(manager.restart_refusals(self.state), [])

        # Simulate old Bridge exiting before Feishu card ack returns (SystemExit mid-card-send).
        send_count = [0]

        def crash_mid_card(*a, **k):
            send_count[0] += 1
            raise SystemExit(143)

        cards2 = SimpleNamespace(streaming=True, create_streaming_reply=mock.MagicMock(side_effect=crash_mid_card),
                                 card_facts=mock.MagicMock())
        sub2 = Submission(harness, runtime=runtime, messenger=mock.MagicMock(), cards=cards2,
                          models=mock.MagicMock(), controls=controls, record_job_state=mock.MagicMock(),
                          topics=mock.MagicMock())
        job2 = SimpleNamespace(**{**vars(job), "job_id": 72, "message_id": "om_exit_before_ack_72", "progress": None})
        with mock.patch("covey.app.submission.prestart_runner"), \
             mock.patch("covey.app.submission.placement.quiet", return_value=False):
            with self.assertRaises(SystemExit):
                sub2.publish_submission(ctx, job2, plan)
        intent_path = run_dir.pending_intent_path(self.state, "submission", "om_exit_before_ack_72")
        saved_intent = json.loads(intent_path.read_text())
        self.assertEqual(saved_intent["status"], "uncertain")
        self.assertFalse(saved_intent["auto_resend"])
        # Replay of the same message_id MUST refuse without auto-resending a second card.
        with mock.patch("covey.app.submission.prestart_runner"), \
             mock.patch("covey.app.submission.placement.quiet", return_value=False):
            with self.assertRaises(run_dir.UncertainIntentError):
                sub2.publish_submission(ctx, job2, plan)
        self.assertEqual(send_count[0], 1)

        # Also verify TaskControls.requeue holds a visible retry intent while card ack is pending.
        requeue_refusals = []
        tc_cards = SimpleNamespace(
            streaming=True,
            render_stream_status=lambda *a, **k: "重试已入队",
            create_streaming_reply=mock.MagicMock(side_effect=lambda *a, **k: (
                requeue_refusals.extend(manager.restart_refusals(self.state)),
                SimpleNamespace(card_id="c_retry_1"),
            )[1]),
            replace_record_card=mock.MagicMock(),
        )
        tc_runtime = SimpleNamespace(
            shutdown=threading.Event(),
            refuse_new_job=lambda: None,
            jobs=SimpleNamespace(next_id=lambda: 73, register=lambda *_: None),
            enqueue_reply_job=mock.MagicMock(),
            unregister_reply_job=mock.MagicMock(),
            log=lambda *_: None,
        )
        tc_harness = SimpleNamespace(name="codex", voice=mock.MagicMock(),
                                     spec=SimpleNamespace(native_default_model="gpt-5.4"))
        tc_models = SimpleNamespace(effort_preset=lambda ctx, m, e: (m or "gpt-5.4", e or "high"))
        tc = TaskControls(tc_harness, runtime=tc_runtime, messenger=mock.MagicMock(), cards=tc_cards,
                          questions=mock.MagicMock(), artifacts=mock.MagicMock(), models=tc_models,
                          steering=mock.MagicMock(), record_job_state=mock.MagicMock())
        hist = self.root / "topic" / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        tc_ctx = SimpleNamespace(
            state_dir=self.state, profile="covey", topic_id="t_73", timeout=60,
            reply_to_message_id="om_root", workspace_name="ws", workdir=self.root,
            history_path=hist, session_path=hist.parent / "s.json", sessions_dir=hist.parent,
            options={"binding_revision": 1}, model="gpt-5.4", effort="high",
        )
        old_rec = {"key": "om_old_73", "job_id": 70, "status": "failed", "user_text": "retry me",
                   "model": "gpt-5.4", "effort": "high", "model_settings_snapshot": True,
                   "card_message_id": "om_c70", "chat_id": "oc_chat"}
        with mock.patch("covey.app.task_controls.placement.quiet", return_value=False), \
             mock.patch("covey.app.task_controls.remember_topic_message"), \
             mock.patch("covey.app.task_controls.upsert_job_record"), \
             mock.patch("covey.app.task_controls.recovery_card", return_value={}):
            tc.requeue(tc_ctx, "oc_chat", "om_retry_73", old_rec)
        self.assertTrue(any("retry" in r for r in requeue_refusals), f"expected retry refusal, got {requeue_refusals}")
        self.assertEqual(manager.restart_refusals(self.state), [])

    def test_steer_and_held_note_window_blocks_manager_and_reconciles_exit_before_ack(self):
        """Window 2 (Steering & Held Notes): in-flight steer/hold_note visible to restart_refusals; exit -> uncertain."""
        from covey.app.held_notes import HeldNotes
        from covey.app.steering import SteerUncertain, Steering

        steer_refusals = []
        calls = [0]

        def slow_steer(text, mid):
            calls[0] += 1
            steer_refusals.extend(manager.restart_refusals(self.state))
            return "sent"

        runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None)
        harness = SimpleNamespace(name="codex", voice=mock.MagicMock())
        st = Steering(harness, runtime=runtime, messenger=mock.MagicMock(), cards=mock.MagicMock(),
                      record_job_state=mock.MagicMock(), enqueue_chat_job=mock.MagicMock())
        hist = self.root / "steer_topic" / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        ctx = SimpleNamespace(state_dir=self.state, profile="covey", topic_id="t_steer", history_path=hist)
        job = SimpleNamespace(
            job_id=81, message_id="om_job_81", topic_id="t_steer", chat_id="oc_chat",
            cancel_event=threading.Event(), answer_finalized=False, progress=None,
            backend_control=SimpleNamespace(supports_steer=True, remote=True, steer=slow_steer),
        )
        with mock.patch.object(st, "steer_stage", return_value="running"), \
             mock.patch.object(st, "merge_before_start", return_value=None), \
             mock.patch.object(st, "reports_reads", return_value=False), \
             mock.patch.object(st, "stops_commands", return_value=False):
            st._deliver_steer(ctx, job, "extra detail", "om_steer_1")
        self.assertTrue(any("steer" in r for r in steer_refusals), f"expected steer refusal, got {steer_refusals}")
        self.assertEqual(manager.restart_refusals(self.state), [])

        # Simulate old Bridge exiting before steer ack (SystemExit inside control.steer).
        crash_calls = [0]

        def crash_steer(text, mid):
            crash_calls[0] += 1
            raise SystemExit(143)

        job2 = SimpleNamespace(**{**vars(job), "backend_control": SimpleNamespace(
            supports_steer=True, remote=True, steer=crash_steer)})
        with mock.patch.object(st, "steer_stage", return_value="running"), \
             mock.patch.object(st, "merge_before_start", return_value=None), \
             mock.patch.object(st, "reports_reads", return_value=False), \
             mock.patch.object(st, "stops_commands", return_value=False):
            with self.assertRaises(SystemExit):
                st._deliver_steer(ctx, job2, "extra detail", "om_steer_exit")
        intent_path = run_dir.pending_intent_path(self.state, "steer", "t_steer:om_steer_exit")
        self.assertEqual(json.loads(intent_path.read_text())["status"], "uncertain")
        # Replay refuses without calling control.steer again.
        with mock.patch.object(st, "steer_stage", return_value="running"), \
             mock.patch.object(st, "merge_before_start", return_value=None):
            with self.assertRaises(SteerUncertain):
                st._deliver_steer(ctx, job2, "extra detail", "om_steer_exit")
        self.assertEqual(crash_calls[0], 1)

        # Also verify HeldNotes.hold_note blocks restart while publish_card ack is pending.
        note_refusals = []
        messenger = SimpleNamespace(
            publish_card=mock.MagicMock(side_effect=lambda *a, **k: (
                note_refusals.extend(manager.restart_refusals(self.state)), True)[1]),
            reply=mock.MagicMock(),
        )
        notes = HeldNotes(harness, messenger=messenger, cards=mock.MagicMock(), questions=mock.MagicMock())
        notes.hold_note(ctx, "oc_chat", "wait note", "om_note_1", [{"token": "q1", "questions": []}])
        self.assertTrue(any("held_note" in r for r in note_refusals), f"expected held_note refusal, got {note_refusals}")
        self.assertEqual(manager.restart_refusals(self.state), [])

    def test_answer_and_question_card_window_blocks_manager_across_after_ack_and_reconciles_exit(self):
        """Window 3 (Answers): intent stays visible across async after_ack continuation; exit before ack -> uncertain."""
        import dataclasses
        from covey.app.card_lanes import collecting
        from covey.app.questions import Questions

        @dataclasses.dataclass
        class _Ctx:
            state_dir: Path
            profile: str
            topic_id: str
            history_path: Path
            model: str = "gpt-5.4"
            effort: str = "high"
            work_mode: str = ""

        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        token = "1" * 16
        qpath = qdir / f"{token}.json"
        qrec = {
            "schema_version": 1, "token": token, "topic_id": "t_ans", "chat_id": "oc_chat",
            "job_id": 91, "status": "pending", "blocking": False, "request_id": "req_91",
            "questions": [{"id": "q1", "question": "pick?", "options": [{"label": "A"}]}],
        }
        qpath.write_text(json.dumps(qrec))

        hist = self.root / "ans_topic" / "history.jsonl"
        hist.parent.mkdir(parents=True, exist_ok=True)
        ctx = _Ctx(state_dir=self.state, profile="covey", topic_id="t_ans", history_path=hist)
        runtime = SimpleNamespace(
            in_runner=False, shutdown=threading.Event(), log=lambda *_: None,
            jobs=SimpleNamespace(by_id={}, live_job=lambda *a: None, find=lambda *a: None),
        )
        harness = SimpleNamespace(
            name="codex", voice=mock.MagicMock(), backend=None,
            spec=SimpleNamespace(native_default_model="gpt-5.4"),
            topic_record=lambda *a: {"key": "om_91", "job_id": 91, "model": "gpt-5.4", "effort": "high",
                                     "model_settings_snapshot": True},
        )
        enqueue = mock.MagicMock(return_value=SimpleNamespace(job_id=92))
        q = Questions(harness, runtime=runtime, messenger=mock.MagicMock(), cards=mock.MagicMock(),
                      enqueue_chat_job=enqueue)
        q.enqueue_continuation = enqueue
        q.notes = SimpleNamespace(claim_held=lambda *a, **k: [], settle_notes=lambda *a, **k: None,
                                  answer_unconfirmed=lambda *a, **k: None)
        q.paint_question_state = mock.MagicMock()
        q.reconcile_checkpoint_questions = mock.MagicMock()

        with mock.patch("covey.app.questions.project_context.remember_answer"), \
             mock.patch("covey.app.questions.backend_capabilities",
                        return_value=SimpleNamespace(system_instructions=False)):
            with collecting() as follow_ups:
                q.submit_answer(ctx, "oc_chat", token, {"option_0": "0"}, "evt_ans_1")
                # submit_answer returned and deferred _queue_continuation to after_ack:
                # Manager MUST STILL see the in-flight answer intent!
                refusals_between_ack_and_continuation = manager.restart_refusals(self.state)
            self.assertTrue(any("answer" in r for r in refusals_between_ack_and_continuation),
                            f"expected answer refusal across after_ack, got {refusals_between_ack_and_continuation}")
            for item in follow_ups:
                (item[0] if isinstance(item, tuple) else item)()
        self.assertEqual(manager.restart_refusals(self.state), [])
        enqueue.assert_called_once()

        # Simulate old Bridge exiting while answer continuation was still pending on disk (dead PID).
        token2 = "2" * 16
        qpath2 = qdir / f"{token2}.json"
        qpath2.write_text(json.dumps({**qrec, "token": token2}))
        dead_intent_path = run_dir.pending_intent_path(self.state, "answer", token2)
        run_dir.write_json(dead_intent_path, {
            "schema_version": 1, "id": dead_intent_path.stem, "kind": "answer", "key": token2,
            "status": "submitting", "io_started": True, "auto_resend": False,
            "created_at": time.time(), "updated_at": time.time(),
            "process": {"pid": 99999999, "started_at": "dead"},
        }, ensure_ascii=False)
        reconciled = run_dir.reconcile_pending_intents(self.state)
        self.assertEqual(len(reconciled), 1)
        self.assertEqual(json.loads(dead_intent_path.read_text())["status"], "uncertain")
        # Automatic replay of the same answer token MUST fail closed without re-enqueueing.
        with self.assertRaises(ValueError):
            q.submit_answer(ctx, "oc_chat", token2, {"option_0": "0"}, "evt_ans_2")

    def test_launch_card_and_direct_submit_window_blocks_manager_and_reconciles_exit_before_ack(self):
        """Window 4 (Launch Card): publish_launch_cards blocks Manager while send ack pending; exit -> uncertain."""
        from covey.app import launch as launch_mod

        launch_refusals = []
        token = "launch_tok_1"
        card = {"token": token}
        form_path = self.state / "launch-forms" / f"{token}.json"
        form_path.parent.mkdir(parents=True, exist_ok=True)
        form_path.write_text(json.dumps({"token": token, "status": "publishing", "topic_id": "t_l1", "chat_id": "oc_chat"}))

        def send_card(*a, **k):
            launch_refusals.extend(manager.restart_refusals(self.state))
            return ("c_launch_1", "om_launch_1")

        topics = SimpleNamespace(
            runtime=SimpleNamespace(shutdown=threading.Event()),
            messenger=SimpleNamespace(create_and_send_card=mock.MagicMock(side_effect=send_card),
                                      reply=mock.MagicMock(), log=lambda *_: None),
        )
        ctx = SimpleNamespace(state_dir=self.state, profile="covey", topic_id="t_l1", reply_to_message_id="om_r")
        voice = SimpleNamespace(key=lambda *a: "k_launch")
        with mock.patch("covey.app.launch.build_launch_card", return_value=card), \
             mock.patch("covey.app.launch.card_token", return_value=token), \
             mock.patch("covey.app.launch.publish_form",
                        side_effect=lambda p, rec, send_fn, **kw: send_fn()):
            launch_mod.publish_launch_cards(topics, voice, ctx, "oc_chat", "om_m1")
        self.assertTrue(any("launch_card" in r for r in launch_refusals),
                        f"expected launch_card refusal, got {launch_refusals}")
        self.assertEqual(manager.restart_refusals(self.state), [])

        # Simulate old Bridge exiting before launch card ack returns -> uncertain, replay blocked.
        token2 = "launch_tok_exit"
        form_path2 = self.state / "launch-forms" / f"{token2}.json"
        form_path2.write_text(json.dumps({"token": token2, "status": "publishing", "topic_id": "t_l2", "chat_id": "oc_chat"}))
        send_count = [0]

        def crash_launch(*a, **k):
            send_count[0] += 1
            raise SystemExit(143)

        topics2 = SimpleNamespace(
            runtime=SimpleNamespace(shutdown=threading.Event()),
            messenger=SimpleNamespace(create_and_send_card=mock.MagicMock(side_effect=crash_launch),
                                      reply=mock.MagicMock(), log=lambda *_: None),
        )
        with mock.patch("covey.app.launch.build_launch_card", return_value={"token": token2}), \
             mock.patch("covey.app.launch.card_token", return_value=token2), \
             mock.patch("covey.app.launch.publish_form", side_effect=lambda p, rec, send_fn, **kw: send_fn()):
            with self.assertRaises(SystemExit):
                launch_mod.publish_launch_cards(topics2, voice, ctx, "oc_chat", "om_m2")
        self.assertEqual(json.loads(run_dir.pending_intent_path(self.state, "launch_card", "om_m2").read_text())["status"],
                         "uncertain")
        with mock.patch("covey.app.launch.build_launch_card", return_value={"token": token2}), \
             mock.patch("covey.app.launch.card_token", return_value=token2), \
             mock.patch("covey.app.launch.publish_form", side_effect=lambda p, rec, send_fn, **kw: send_fn()):
            with self.assertRaises(run_dir.UncertainIntentError):
                launch_mod.publish_launch_cards(topics2, voice, ctx, "oc_chat", "om_m2")
        self.assertEqual(send_count[0], 1)

    def test_proxy_submit_and_owner_send_window_blocks_manager_and_reconciles_exit_before_ack(self):
        """Window 5 (Proxy & Owner Send): mirror card & owner-send block Manager; exit before ack -> uncertain."""
        from covey.app.owner_send import OwnerSend, SEND, TEXT_FIELD
        from covey.app.proxy import Proxy
        from covey.core import owner_send as os_records

        # 5A: Proxy.submit mirror card send
        proxy_refusals = []
        proxy_calls = [0]

        def mirror_send(*a, **k):
            proxy_calls[0] += 1
            proxy_refusals.extend(manager.restart_refusals(self.state))
            raise SystemExit(143)

        proxy = Proxy.__new__(Proxy)
        proxy.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None, owner_open_id="ou_owner")
        proxy.messenger = SimpleNamespace(create_and_send_card=mock.MagicMock(side_effect=mirror_send))
        proxy.voice = SimpleNamespace(key=lambda *a: "k_proxy")
        proxy.web = SimpleNamespace(owner_replied=lambda *a: False)
        proxy.recent_chat = lambda *a: []
        proxy.owner_quiet_until = lambda *a: 0
        proxy.contact_topics = SimpleNamespace(ensure_topic=lambda ctx, s, c: c)

        ctx = SimpleNamespace(state_dir=self.state, profile="covey")
        settings = {"group_chat_id": "oc_group"}
        contact = {"key": "p2p:ou_alice", "name": "Alice", "kind": "p2p", "root_id": "om_root_a", "topic_id": "t_a"}
        batch = {"id": "batch_exit_1", "messages": [{"sender_name": "Alice", "content": "hello", "time": "21:55"}]}
        with self.assertRaises(SystemExit):
            proxy.submit(ctx, settings, contact, batch)
        self.assertTrue(any("proxy_submit" in r for r in proxy_refusals),
                        f"expected proxy_submit refusal, got {proxy_refusals}")
        self.assertEqual(json.loads(run_dir.pending_intent_path(self.state, "proxy_submit", "batch_exit_1").read_text())["status"],
                         "uncertain")
        # Next poll MUST skip without re-calling create_and_send_card.
        proxy.submit(ctx, settings, contact, batch)
        self.assertEqual(proxy_calls[0], 1)

        # 5B: OwnerSend decide -> send async window + exit before web_send ack
        draft_id = "a" * 32
        draft = {
            "id": draft_id, "status": "drafted", "text": "hello Alice", "attempts": 0,
            "recipient": {"open_id": "ou_alice", "chat_id": "oc_alice", "name": "Alice"},
            "card_id": "c_os_1", "message_id": "om_os_1", "chat_id": "oc_chat", "topic_id": "t_os",
        }
        os_records.write(self.state, draft)
        os_proxy = SimpleNamespace(
            runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None),
            settings=lambda *a: {"owner_user_id": "ou_owner"},
            web_lock=threading.Lock(),
            web=SimpleNamespace(web_send=mock.MagicMock(side_effect=SystemExit(143))),
            web_login=SimpleNamespace(login_gone=mock.MagicMock()),
        )
        osend = OwnerSend(os_proxy)
        osend.publish = mock.MagicMock()
        event = {"operator_id": "ou_owner", "message_id": "om_os_1", "form_value": {TEXT_FIELD: "hello Alice"}}
        value = {"kind": SEND, "draft": draft_id, "text": os_records.digest("hello Alice")}
        view, outcome, moved = osend.decide(ctx, draft, value, event, {"state": "drafted"})
        self.assertEqual(outcome, "owner_send")
        # Between decide() and after_ack(send()), Manager MUST see owner_send as busy!
        between_refusals = manager.restart_refusals(self.state)
        self.assertTrue(any("owner_send" in r for r in between_refusals),
                        f"expected owner_send refusal before send(), got {between_refusals}")
        # Simulate old Bridge dying mid-web_send (dead PID on disk, no cleanup).
        intent_path = run_dir.pending_intent_path(self.state, "owner_send", f"{draft_id}:1")
        raw_intent = json.loads(intent_path.read_text())
        raw_intent["process"] = {"pid": 99999999, "started_at": "dead"}
        run_dir.write_json(intent_path, raw_intent, ensure_ascii=False)
        reconciled = run_dir.reconcile_pending_intents(self.state)
        self.assertEqual(len(reconciled), 1)
        self.assertEqual(json.loads(intent_path.read_text())["status"], "uncertain")
        # Both pending-intents AND owner-send draft MUST transition from sending -> uncertain!
        self.assertEqual(os_records.read(self.state, draft_id)["status"], "uncertain")

    def test_inbound_dedup_and_topic_entry_window_blocks_manager_and_preserves_spooled_event(self):
        """Window 6 (Inbound Dedup & Butler topic_send): gate preserves spooled msg; topic_send blocks restart."""
        from covey.app import butler_topics
        from covey.app.card_routing import CardRouting, INBOUND_DIR
        from covey.feishu import event_spool

        # 6A: Inbound message under active restart gate MUST NOT claim inbound-messages and MUST hold spool.
        class DummyRouter(CardRouting):
            def __init__(self, rt):
                self.runtime = rt
                self.pairing_file = None
                self.menu = SimpleNamespace(owner_said=lambda *_: None)
                self.group_boards = SimpleNamespace(owner_active=lambda *_: None)
                self.topics = SimpleNamespace(resolve=lambda *a, **k: None)

            def route_message(self, *a, **k):
                return None

        rt = SimpleNamespace(
            owner_open_id="ou_owner",
            shutdown=threading.Event(),
            log=lambda *_: None,
            access=SimpleNamespace(admit=lambda ev: SimpleNamespace(owner=True, group=False)),
        )
        router = DummyRouter(rt)
        ctx = SimpleNamespace(state_dir=self.state, profile="covey")
        settled = []
        with mock.patch.object(run_dir, "RESTART_GATE_WAIT", 0.05), \
             run_dir.restart_gate(self.state, reason="keychain:session_mismatch"):
            with event_spool.settling(lambda: settled.append(True)):
                router._handle_event({"message_id": "om_inbound_1", "chat_id": "oc_chat", "chat_type": "p2p"}, ctx)
        self.assertEqual(settled, [], "spooled event was settled/dropped during active restart gate!")
        self.assertFalse((self.state / INBOUND_DIR).exists() and any((self.state / INBOUND_DIR).iterdir()),
                         "inbound-messages claimed message while restart gate was active!")

        # 6B: butler_topics.topic_send holds visible intent during hand_line and reconciles exit -> uncertain.
        send_refusals = []
        hand_calls = [0]

        def crash_hand_line(*a, **k):
            hand_calls[0] += 1
            send_refusals.extend(manager.restart_refusals(self.state))
            raise SystemExit(143)

        topic_ctx = SimpleNamespace(state_dir=self.state, topic_id="t_bt_1", profile="covey",
                                    history_path=self.root / "bt" / "history.jsonl")
        app = SimpleNamespace(runtime=SimpleNamespace(shutdown=threading.Event(), jobs=SimpleNamespace(settling=lambda *_: False)))
        env = SimpleNamespace(state_dir=self.state, chat=lambda: "oc_chat",
                              runtime=SimpleNamespace(shutdown=threading.Event()))
        req = SimpleNamespace(id="req_bt_exit_1", job_key="jk_1",
                              args={"topic": "T1", "text": "do work", "note": ""})
        with mock.patch("covey.app.butler_topics.lead_of", return_value=None), \
             mock.patch("covey.app.butler_topics.butler_handoff.asked", return_value=None), \
             mock.patch("covey.app.butler_topics.butler_handoff.message_error", return_value=""), \
             mock.patch("covey.app.butler_topics.find_topic", return_value=(app, topic_ctx, {})), \
             mock.patch("covey.app.butler_topics.topic_label", return_value="T1"), \
             mock.patch("covey.app.butler_topics.projects.enabled", return_value=False), \
             mock.patch("covey.app.butler_topics.set_criteria", return_value=None), \
             mock.patch("covey.app.butler_topics.topic_title", return_value="Title"), \
             mock.patch("covey.app.butler_topics.handed", return_value=("", [])), \
             mock.patch("covey.app.butler_topics.live_turn", return_value=None), \
             mock.patch("covey.app.butler_topics.workspace_locked", return_value=True), \
             mock.patch("covey.app.butler_topics.hand_line", side_effect=crash_hand_line):
            with self.assertRaises(SystemExit):
                butler_topics.topic_send(env, req)
            self.assertTrue(any("topic_send" in r for r in send_refusals),
                            f"expected topic_send refusal, got {send_refusals}")
            # Replay of same request id MUST return uncertain=True without calling hand_line again.
            ans = butler_topics.topic_send(env, req)
            self.assertFalse(ans["ok"])
            self.assertTrue(ans.get("uncertain") or (ans.get("data") or {}).get("uncertain"))
            self.assertEqual(hand_calls[0], 1)

    def test_inbound_dedup_interleave_with_manager_gate_never_swallows_message(self):
        """Regression for T159 round-4 blocker (inbound_replay.py): dedup + intent atomic under gate lock;
        pre-IO gate refusal rolls back dedup & holds spool; post-IO exit keeps dedup & marks uncertain."""
        from contextlib import ExitStack
        import hashlib
        from covey.app.card_routing import CardRouting, INBOUND_DIR
        from covey.app.submission import Submission
        from covey.feishu import event_spool

        def make_router(log, submit, after_dedup):
            r = CardRouting()
            r.runtime = SimpleNamespace(
                owner_open_id="test-owner",
                shutdown=threading.Event(),
                log=log.append,
                unregister_reply_job=mock.MagicMock(),
                access=SimpleNamespace(admit=lambda _: SimpleNamespace(owner=True, group=False)),
            )
            r.menu = SimpleNamespace(owner_said=after_dedup)
            r.extension_features = []
            r.butler = SimpleNamespace(handle_event=lambda *_: False)
            r.topics = SimpleNamespace(route_or_refuse=lambda *args: (SimpleNamespace(handle_event=submit), args[0]))
            return r

        # Case A: Exact T159 inbound_replay.py interleave — the instant dedup marker lands on disk,
        # Manager's restart_refusals(state) under restart_gate_lock MUST see the in-flight inbound intent
        # and refuse to stop Bridge!
        ev_a = {"message_id": "om_test_inbound_a", "chat_id": "oc_test", "chat_type": "p2p"}
        marker_a = self.state / INBOUND_DIR / hashlib.sha256(ev_a["message_id"].encode()).hexdigest()
        seen_refusals = []
        submitted_a = []

        def after_dedup_a(_chat):
            self.assertTrue(marker_a.exists())
            with run_dir.restart_gate(self.state, reason="test recovery"):
                with run_dir.restart_gate_lock(self.state):
                    seen_refusals.extend(manager.restart_refusals(self.state))

        router_a = make_router([], lambda e, t: submitted_a.append(e["message_id"]), after_dedup_a)
        ctx = SimpleNamespace(state_dir=self.state, profile="covey")
        router_a._handle_event(ev_a, ctx)
        self.assertTrue(any("inbound" in r and "om_test_inbound_a" in r for r in seen_refusals),
                        f"Manager saw idle after dedup persisted! refusals={seen_refusals}")
        self.assertEqual(submitted_a, ["om_test_inbound_a"])
        self.assertEqual(manager.restart_refusals(self.state), [])

        # Case B: Even if a forced restart gate + shutdown blocks downstream publish_submission BEFORE
        # external I/O starts, dedup marker MUST roll back and event_spool MUST stay unsettled so replay runs.
        ev_b = {"message_id": "om_test_inbound_b", "chat_id": "oc_test", "chat_type": "p2p"}
        marker_b = self.state / INBOUND_DIR / hashlib.sha256(ev_b["message_id"].encode()).hexdigest()
        log_b, settled_b = [], []
        sub_b = SimpleNamespace(cards=mock.MagicMock(), record_job_state=mock.MagicMock())
        job_b = SimpleNamespace(job_id=1, message_id=ev_b["message_id"], progress=None)

        def submit_b(_ev, target):
            return Submission.publish_submission(sub_b, target, job_b, {"ahead": 0, "capacity_full": False})

        with ExitStack() as forced_gate:
            def after_dedup_b(_chat):
                self.assertTrue(marker_b.exists())
                forced_gate.enter_context(run_dir.restart_gate(self.state, reason="forced gate"))
                router_b.runtime.shutdown.set()

            router_b = make_router(log_b, submit_b, after_dedup_b)
            sub_b.runtime = router_b.runtime
            with event_spool.settling(lambda: settled_b.append("original")):
                router_b._handle_event(ev_b, ctx)

        sub_b.cards.create_streaming_reply.assert_not_called()
        sub_b.record_job_state.assert_not_called()
        self.assertEqual(settled_b, [], f"spool must remain held for replay, got settled={settled_b}")
        self.assertFalse(marker_b.exists(), "pre-IO gate refusal must roll back inbound dedup marker!")

        replay_submit_b = mock.MagicMock()
        replacement_b = make_router(log_b, replay_submit_b, mock.MagicMock())
        with event_spool.settling(lambda: settled_b.append("replay")):
            replacement_b._handle_event(ev_b, ctx)
        replay_submit_b.assert_called_once()
        self.assertEqual(settled_b, ["replay"])

        # Case C: Once external I/O has started (mark_io_started), exit before ack MUST keep dedup marker
        # and mark intent uncertain (never auto-resend on replay).
        ev_c = {"message_id": "om_test_inbound_c", "chat_id": "oc_test", "chat_type": "p2p"}
        marker_c = self.state / INBOUND_DIR / hashlib.sha256(ev_c["message_id"].encode()).hexdigest()
        send_calls_c = [0]

        def crash_card(*a, **k):
            send_calls_c[0] += 1
            raise SystemExit(143)

        sub_c = SimpleNamespace(
            cards=SimpleNamespace(create_streaming_reply=mock.MagicMock(side_effect=crash_card), streaming=True),
            record_job_state=mock.MagicMock(),
            controls=SimpleNamespace(not_queued=mock.MagicMock()),
        )
        job_c = SimpleNamespace(job_id=2, message_id=ev_c["message_id"], progress=None,
                                card_deferred=False, topic_id="t_c", chat_id="oc_test")

        def submit_c(_ev, target):
            return Submission.publish_submission(sub_c, target, job_c, {"ahead": 0, "capacity_full": False})

        router_c = make_router([], submit_c, lambda *_: None)
        sub_c.runtime = router_c.runtime
        with mock.patch("covey.app.submission.prestart_runner"), \
             mock.patch("covey.app.submission.placement.quiet", return_value=False):
            with self.assertRaises(SystemExit):
                router_c._handle_event(ev_c, ctx)
        self.assertEqual(send_calls_c[0], 1)
        self.assertTrue(marker_c.exists(), "post-IO exit must keep dedup marker to prevent duplicate send!")
        self.assertEqual(
            json.loads(run_dir.pending_intent_path(self.state, "inbound", ev_c["message_id"]).read_text())["status"],
            "uncertain",
        )
        replay_submit_c = mock.MagicMock()
        replacement_c = make_router([], replay_submit_c, mock.MagicMock())
        replacement_c._handle_event(ev_c, ctx)
        replay_submit_c.assert_not_called()

    def test_other_entries_never_persist_unrolled_state_before_restart_gate(self):
        """Audit regression across Windows 1-4 & 6: active restart gate must block BEFORE durable
        state mutation (auto_retry, steer_requeue, held_notes, resume_saved_answer, launch_card,
        scheduled_topics, revisits, bot_menu)."""
        import hashlib
        from covey.app import auto_retry, bot_menu, launch as launch_mod
        from covey.app.held_notes import HeldNotes
        from covey.app.questions import Questions
        from covey.app.revisits import Revisits
        from covey.app.scheduled_topics import ScheduledTopics
        from covey.app.steer_receipts_flow import SteerReceiptFlow, REQUEUE_KIND
        from covey.core import jobs as job_records, revisits as revisit_records, scheduled_topics as sched_records
        from covey.core.state import keyed_json_path, write_private_text
        from covey.feishu import event_spool

        ctx = SimpleNamespace(state_dir=self.state, topic_id="t_pre", profile="covey",
                              reply_to_message_id="om_root", history_path=self.root / "pre" / "history.jsonl")
        shutdown = threading.Event()
        shutdown.set()

        with mock.patch.object(run_dir, "RESTART_GATE_WAIT", 0.01), \
             run_dir.restart_gate(self.state, reason="keychain:session_mismatch"):

            # Window 1: auto_retry.fire must NOT flip pending -> submitting/uncertain while gate is sealed.
            job_records.upsert_job_record(
                self.state, "job_ar_1", job_id=10, topic_id="t_pre", chat_id="oc_chat",
                status="failed", auto_retry_state="pending",
                auto_retry_kind=next(iter(auto_retry.KINDS)), auto_retry_attempt=1,
            )
            ar_app = SimpleNamespace(runtime=SimpleNamespace(shutdown=shutdown, log=lambda *_: None),
                                     controls=SimpleNamespace(retry_topic=mock.MagicMock()))
            auto_retry.fire(ar_app, ctx, ctx, job_records.find_job_record(self.state, "job_ar_1"))
            self.assertEqual(job_records.find_job_record(self.state, "job_ar_1")["auto_retry_state"], "pending")
            ar_app.controls.retry_topic.assert_not_called()

            # Window 2A: steer_receipt_action(REQUEUE_KIND) must NOT persist requeue_state="submitting".
            s_tok = "b" * 64
            d_path = self.state / "interaction-deliveries" / (s_tok + ".json")
            write_private_text(d_path, json.dumps({
                "token": s_tok, "topic_id": "t_pre", "chat_id": "oc_chat", "job_id": 10, "job_key": "job_ar_1",
                "status": "refused", "requeue": {"text": "try again"},
            }))
            s_flow = SteerReceiptFlow.__new__(SteerReceiptFlow)
            s_flow.runtime = SimpleNamespace(shutdown=shutdown, log=lambda *_: None)
            s_flow.requeuing = set()
            with self.assertRaises(run_dir.RestartGateBlockedValueError):
                s_flow.steer_receipt_action(ctx, "oc_chat", REQUEUE_KIND, {"token": s_tok}, "om_s")
            self.assertFalse(json.loads(d_path.read_text()).get("requeue_state"))

            # Window 2B: held_notes.queue_notes must NOT flip next_round -> queued while gate is sealed.
            h_tok = "c" * 32
            h_path = keyed_json_path(self.state, "held-notes", h_tok)
            write_private_text(h_path, json.dumps({
                "token": h_tok, "topic_id": "t_pre", "chat_id": "oc_chat", "text": "note text",
                "message_id": "om_h", "status": "next_round",
            }))
            h_notes = HeldNotes(
                SimpleNamespace(voice=SimpleNamespace()),
                messenger=SimpleNamespace(),
                cards=SimpleNamespace(),
                questions=SimpleNamespace(runtime=SimpleNamespace(shutdown=shutdown),
                                          enqueue_continuation=mock.MagicMock()),
            )
            with self.assertRaises(run_dir.RestartGateBlockedError):
                h_notes.queue_notes(ctx, "oc_chat", [json.loads(h_path.read_text())])
            self.assertEqual(json.loads(h_path.read_text())["status"], "next_round")

            # Window 3: questions.resume_saved_answer must NOT flip uncertain -> pending while gate is sealed.
            q_tok = "d" * 16
            q_path = keyed_json_path(self.state, "questions", q_tok)
            write_private_text(q_path, json.dumps({
                "token": q_tok, "topic_id": "t_pre", "chat_id": "oc_chat", "job_id": 10,
                "status": "uncertain", "questions": [{"id": "q0", "question": "Q?"}],
                "answers": {"q0": {"answers": ["A"]}},
            }))
            qs = Questions.__new__(Questions)
            qs.runtime = SimpleNamespace(shutdown=shutdown, jobs=SimpleNamespace(live_job=lambda *a: None))
            with self.assertRaises(run_dir.RestartGateBlockedValueError):
                qs.resume_saved_answer(ctx, "oc_chat", q_tok, "om_q")
            self.assertEqual(json.loads(q_path.read_text())["status"], "uncertain")

            # Window 4: launch.publish_launch_cards must NOT write an orphan launch-forms/*.json before gate.
            forms_dir = self.state / "launch-forms"
            before_forms = set(forms_dir.iterdir()) if forms_dir.is_dir() else set()
            with mock.patch("covey.app.launch.build_launch_card") as build_mock:
                with self.assertRaises(run_dir.RestartGateBlockedError):
                    launch_mod.publish_launch_cards(
                        SimpleNamespace(runtime=SimpleNamespace(shutdown=shutdown)),
                        SimpleNamespace(key=lambda *a: "k"), ctx, "oc_chat", "om_lc_gate",
                    )
                build_mock.assert_not_called()
            after_forms = set(forms_dir.iterdir()) if forms_dir.is_dir() else set()
            self.assertEqual(before_forms, after_forms)

            # Window 6A: scheduled_topics._run_rule must NOT claim slot or advance last_slot while gate is sealed.
            now = 1796691660.0  # Tue 2026-12-08 09:01 CST
            rule = {"id": "r1", "weekdays": [1], "minute": 540, "catch_up": 3600,
                    "title": "Daily", "prompt": "Go", "enabled": True}
            sched = ScheduledTopics.__new__(ScheduledTopics)
            sched.runtime = SimpleNamespace(shutdown=shutdown, log=lambda *_: None)
            sched.butler_env = SimpleNamespace()
            sched._run_rule(ctx, rule, now)
            self.assertEqual(sched_records.read_state(self.state).get("rules", {}), {})

            # Window 6B: revisits.fire must NOT flip PENDING -> FIRED while gate is sealed.
            rev_rec = {"topic_id": "t_pre", "chat_id": "oc_chat", "state": revisit_records.PENDING,
                       "set_at": 100.0, "due_at": 100.0, "tries": 0, "look": "check"}
            revisit_records.change(self.state, "t_pre", lambda _: dict(rev_rec))
            rev = Revisits.__new__(Revisits)
            rev.runtime = SimpleNamespace(shutdown=shutdown, log=lambda *_: None)
            rev.enqueue = mock.MagicMock()
            rev.fire(self.state, rev_rec, 120.0)
            self.assertEqual(revisit_records.read(self.state, "t_pre")["state"], revisit_records.PENDING)
            rev.enqueue.assert_not_called()

            # Window 6C: bot_menu.handle must NOT claim inbound marker and MUST hold spool while gate is sealed.
            menu = bot_menu.BotMenu.__new__(bot_menu.BotMenu)
            menu.runtime = SimpleNamespace(shutdown=shutdown, access=SimpleNamespace(is_owner=lambda _: True))
            menu.actions = {"board": mock.MagicMock()}
            menu.inbound = "inbound-messages"
            menu_settled = []
            with event_spool.settling(lambda: menu_settled.append("menu")):
                outcome = menu.handle({"operator_id": "owner", "event_key": "board", "event_id": "ev_menu_1"}, ctx)
            self.assertEqual(outcome, "deferred")
            self.assertEqual(menu_settled, [])
            self.assertFalse((self.state / "inbound-messages" /
                              hashlib.sha256(b"menu:ev_menu_1").hexdigest()).exists())

    def test_r6_question_card_timeout_marks_uncertain_blocks_outbox_resend_and_allows_definite_retry(self):
        """Regression for T159 round-5 blocker (question_replay.py): CardKit create timeout -> fallback
        browse-error reply timeout -> outbox.tick due MUST preserve uncertain intent, pause outbox, never
        create a 2nd card, and NOT block Manager idle checks; definite non-creation MUST still retry."""
        from covey.app.outbox import tick
        from covey.core.jobs import find_job_record, job_key, upsert_job_record
        from covey.core.state import read_json, write_json
        from covey.core.store import directory_store
        from covey.feishu.transport import Failure, set_failure
        from support import make_context, make_job
        from support.world import build_claude_app

        # Part A: Exact T159 3-step repro — create_card succeeds remotely then times out,
        # fallback browse-error notice ALSO times out, then outbox.tick runs past backoff.
        state_a = self.root / "r6_q_ambig"
        state_a.mkdir(parents=True, exist_ok=True)
        app = build_claude_app()
        self.addCleanup(app.runtime.shutdown.set)
        ctx = make_context(state_a, topic_id="topic-q-replay")
        state_a = ctx.state_dir
        app.harness.context = ctx
        write_json(ctx.history_path.parent / "topic.json", {"chat_id": "oc_chat", "harness_id": "claude"})

        job = make_job(job_id=7, message_id="om_q_replay", chat_id="oc_chat", topic_id="topic-q-replay",
                       reply_to_message_id="om_root", checkpoint_path=str(state_a / "cp.json"))
        upsert_job_record(
            state_a, job.message_id, job_id=7, message_id="om_q_replay", chat_id="oc_chat", topic_id="topic-q-replay",
            backend="claude", harness_id="claude", kind="chat", status="waiting_user",
            execution_status="waiting_user", delivery_ok=True, question_delivery_ok=False,
            checkpoint_question_deferred=True, outbox_version=1,
            verified_reply_authorized=True, verified_reply_state="authorized",
            reply_to_message_id="om_root", session_id="sess-1", workdir=str(state_a),
        )
        app.questions.defer_checkpoint_question(ctx, job, [{
            "id": "q1", "header": "确认", "question": "要继续吗？",
            "options": [{"label": "继续", "description": "继续执行"}],
        }])
        token = next(row["token"] for _, row in directory_store(state_a / "questions").query(job_id=7))
        jk = job_key(job.message_id, job.job_id)
        app.questions.triage.route = lambda *_a, **_k: "owner"

        creates = []
        reply_calls = []

        def create_card_timeout(_profile, _card):
            creates.append(f"standalone-{len(creates) + 1}")
            set_failure(Failure("network_timeout", True, True))
            return None

        def reply_also_timeout(*_a, **_k):
            reply_calls.append(True)
            set_failure(Failure("network_timeout", True, True))
            return False

        app.messenger.create_card = create_card_timeout
        app.messenger.reply = reply_also_timeout
        app.messenger.send_card = lambda *_a, **_k: ("om_card_unexpected", False)

        from covey.app.turn_delivery import TurnDelivery
        turn = SimpleNamespace(status="waiting_user", status_message="", final_text="正文已送达")
        td = TurnDelivery(
            job, ctx, turn, prefix=app.harness.spec.idempotency_prefix,
            cards=app.cards, runtime=app.runtime, artifacts=app.artifacts,
            questions=app.questions, steering=None, record_job_state=lambda *_a, **_k: None,
            send_text=lambda *_a, **_k: True,
        )
        td.deliver_questions(True, False, "waiting_user", {}, "正文已送达", False, True, True)

        self.assertEqual(creates, ["standalone-1"])
        self.assertGreaterEqual(len(reply_calls), 1)
        intent_path = run_dir.pending_intent_path(state_a, "question_card", token)
        self.assertTrue(intent_path.exists(), "question_card intent was deleted instead of marked uncertain!")
        intent_rec = read_json(intent_path, {})
        self.assertEqual(intent_rec.get("status"), "uncertain")
        self.assertIs(intent_rec.get("auto_resend"), False)
        rec = find_job_record(state_a, jk)
        self.assertEqual(rec.get("outbox_state"), "paused")
        self.assertEqual(rec.get("delivery_error"), "reconciliation_required")
        # Manager idle check MUST NOT block on settled uncertain intents (would deadlock recovery for 7 days).
        self.assertEqual(manager.restart_refusals(state_a), [])

        # Even if CardKit recovers later and outbox.tick runs well past backoff (or redeliver is invoked),
        # NO 2nd card creation may happen!
        app.messenger.create_card = lambda _p, _c: (creates.append(f"standalone-{len(creates) + 1}"), {"data": {"card_id": f"cid-{len(creates)}"}})[1]
        app.messenger.send_card = lambda *_a, **_k: ("om_card_2", False)
        tick(SimpleNamespace(runtime=app.runtime, apps={"claude": app}), ctx, now=time.time() + 3600)
        self.assertEqual(creates, ["standalone-1"], "outbox.tick created a duplicate question card!")
        # Direct redelivery attempt is ALSO blocked by the uncertain intent on disk.
        self.assertFalse(app.questions.deliver_checkpoint_questions(ctx, job, False))
        self.assertEqual(creates, ["standalone-1"])
        self.assertEqual(read_json(intent_path, {}).get("status"), "uncertain")

        # Part B: Definite non-creation (keychain failure, ambiguous=False) MUST abort intent and allow retry.
        state_b = self.root / "r6_q_def"
        state_b.mkdir(parents=True, exist_ok=True)
        app_b = build_claude_app()
        self.addCleanup(app_b.runtime.shutdown.set)
        ctx_b = make_context(state_b, topic_id="topic-q-def")
        state_b = ctx_b.state_dir
        app_b.harness.context = ctx_b
        write_json(ctx_b.history_path.parent / "topic.json", {"chat_id": "oc_chat", "harness_id": "claude"})

        job_b = make_job(job_id=8, message_id="om_q_def", chat_id="oc_chat", topic_id="topic-q-def",
                         reply_to_message_id="om_root", checkpoint_path=str(state_b / "cp.json"))
        upsert_job_record(
            state_b, job_b.message_id, job_id=8, message_id="om_q_def", chat_id="oc_chat", topic_id="topic-q-def",
            backend="claude", harness_id="claude", kind="chat", status="waiting_user",
            execution_status="waiting_user", delivery_ok=True, question_delivery_ok=False,
            checkpoint_question_deferred=True, outbox_version=1,
            verified_reply_authorized=True, verified_reply_state="authorized",
            reply_to_message_id="om_root", session_id="sess-2", workdir=str(state_b),
        )
        app_b.questions.defer_checkpoint_question(ctx_b, job_b, [{
            "id": "q1", "header": "确认", "question": "继续吗？",
            "options": [{"label": "继续", "description": "继续执行"}],
        }])
        token_b = next(row["token"] for _, row in directory_store(state_b / "questions").query(job_id=8))
        jk_b = job_key(job_b.message_id, job_b.job_id)
        app_b.questions.triage.route = lambda *_a, **_k: "owner"

        creates_b = []

        def create_card_keychain_fail(_profile, _card):
            creates_b.append("keychain-fail")
            set_failure(Failure("keychain", True, False))
            return None

        app_b.messenger.create_card = create_card_keychain_fail
        app_b.messenger.reply = lambda *_a, **_k: True  # not_shown succeeds; MUST still preserve keychain failure!

        td_b = TurnDelivery(
            job_b, ctx_b, SimpleNamespace(status="waiting_user", status_message="", final_text="正文已送达"),
            prefix=app_b.harness.spec.idempotency_prefix,
            cards=app_b.cards, runtime=app_b.runtime, artifacts=app_b.artifacts,
            questions=app_b.questions, steering=None, record_job_state=lambda *_a, **_k: None,
            send_text=lambda *_a, **_k: True,
        )
        td_b.deliver_questions(True, False, "waiting_user", {}, "正文已送达", False, True, True)

        intent_path_b = run_dir.pending_intent_path(state_b, "question_card", token_b)
        self.assertFalse(intent_path_b.exists(), "definite non-creation should abort intent, not lock it uncertain")
        rec_b = find_job_record(state_b, jk_b)
        self.assertEqual(rec_b.get("outbox_state"), "pending")
        self.assertEqual(rec_b.get("delivery_error"), "keychain")

        # Once keychain recovers, retry succeeds and delivers the card.
        app_b.messenger.create_card = lambda _p, _c: (creates_b.append("recovered"), {"data": {"card_id": "cid-rec"}})[1]
        app_b.messenger.send_card = lambda *_a, **_k: ("om_card_rec", False)
        self.assertTrue(app_b.questions.deliver_checkpoint_questions(ctx_b, job_b, False))
        self.assertEqual(creates_b, ["keychain-fail", "recovered"])
        saved_q = next(row for _, row in directory_store(state_b / "questions").query(job_id=8))
        self.assertFalse(saved_q.get("display_pending"))

    def test_r6_other_five_entries_ambiguous_timeout_vs_definite_non_creation(self):
        """Regression for T159 round-5 requirement 2: audit & enforce uncertain-on-timeout (no auto-resend)
        vs abort-on-definite-failure across the remaining 5 entry classes."""
        from covey.app import butler_topics, forks as forks_mod, held_notes, proxy as proxy_mod, proxy_topics
        from covey.app import revisits as revisits_mod, scheduled_topics as sched_mod, web_launch
        from covey.app.cards import Cards
        from covey.app.task_card import StreamingCard
        from covey.core import proxy as proxy_records, revisits as revisit_records, scheduled_topics as sched_records
        from covey.core.state import read_json, write_json, write_private_text
        from covey.feishu.transport import Failure, set_failure
        from support import make_context, make_job
        from support.world import build_claude_app

        # 1. Window 1 (StreamingCard.create + Cards.create_streaming_reply):
        #    Ambiguous timeout stops after 1 create_card (no essential=True retry) and keeps card_missing=False.
        create_calls = []

        def ambig_create(_p, _c):
            create_calls.append("ambig")
            set_failure(Failure("network_timeout", True, True))
            return None

        sc = StreamingCard.__new__(StreamingCard)
        object.__setattr__(sc, "messenger", SimpleNamespace(create_card=ambig_create))
        object.__setattr__(sc, "log", lambda *_: None)
        object.__setattr__(sc, "_suppress_top", lambda *_: False)
        object.__setattr__(sc, "idempotency_prefix", "claude-lark")
        object.__setattr__(sc, "look", lambda *_: SimpleNamespace(slim=False, show_title=True, show_meta=True))
        object.__setattr__(sc, "cards", None)
        job1 = make_job(job_id=91, message_id="om_sc_1", chat_id="oc_chat", topic_id="t_sc_1")
        with mock.patch("covey.app.task_card.build_stream_card", return_value={"schema": "2.0"}):
            cards_obj = Cards.__new__(Cards)
            cards_obj.runtime = SimpleNamespace(log=lambda *_: None, state_dir=self.state)
            cards_obj.streaming = True
            cards_obj._state_dir = self.state
            cards_obj.card_facts = lambda *_a, **_k: None
            cards_obj.speaker_facts = lambda *_a, **_k: None
            cards_obj.stream = sc
            ctx1 = make_context(self.state, topic_id="t_sc_1")
            self.assertIsNone(cards_obj.create_streaming_reply(ctx1, job1, "已入队"))
            self.assertEqual(len(create_calls), 1, "StreamingCard.create retried essential=True after ambiguous timeout!")
            self.assertFalse(job1.card_missing, "Cards.create_streaming_reply scheduled resend_missing after ambiguous timeout!")

            # Definite rejection (300301) STILL retries essential=True and marks card_missing=True.
            def_calls = []

            def def_create(_p, _c):
                def_calls.append("def")
                set_failure(Failure("api_rejected", False, False, code="300301"))
                return None

            object.__setattr__(sc, "messenger", SimpleNamespace(create_card=def_create))
            job1b = make_job(job_id=92, message_id="om_sc_2", chat_id="oc_chat", topic_id="t_sc_1")
            self.assertIsNone(cards_obj.create_streaming_reply(ctx1, job1b, "已入队"))
            self.assertEqual(len(def_calls), 2)
            self.assertTrue(job1b.card_missing)

        # 2. Window 2 (HeldNotes.hold_note):
        #    Ambiguous publish_card timeout marks held_note uncertain and skips duplicate note-held fallback text.
        ctx2 = make_context(self.root / "r6_hn", topic_id="t_hn_1")
        hn_replies = []
        hn = held_notes.HeldNotes.__new__(held_notes.HeldNotes)
        hn.voice = SimpleNamespace(key=lambda *a: "-".join(map(str, a)))
        hn.questions = SimpleNamespace(runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None))
        hn._log = lambda *_: None
        hn.top_of = lambda *_: False
        hn.messenger = SimpleNamespace(
            publish_card=lambda *_a, **_k: (set_failure(Failure("network_timeout", True, True)), False)[1],
            reply=lambda *_a, **_k: hn_replies.append(True) or True,
        )
        import hashlib
        pending = [{"token": "qtok1", "job_id": 1, "created_at": 1.0, "questions": [{"id": "q0", "question": "?"}]}]
        hn.hold_note(ctx2, "oc_chat", "补充一下", "om_hn_ambig", pending)
        hn_tok_a = hashlib.sha256(f"{ctx2.topic_id}-om_hn_ambig".encode()).hexdigest()[:32]
        hn_path_a = run_dir.pending_intent_path(ctx2.state_dir, "held_note", hn_tok_a)
        self.assertTrue(hn_path_a.exists())
        self.assertEqual(read_json(hn_path_a, {}).get("status"), "uncertain")
        self.assertEqual(hn_replies, [], "ambiguous held_note sent duplicate fallback text!")
        self.assertEqual(manager.restart_refusals(ctx2.state_dir), [])

        # Definite failure aborts intent and sends fallback text.
        hn.messenger = SimpleNamespace(
            publish_card=lambda *_a, **_k: (set_failure(Failure("rate_limited", True, False)), False)[1],
            reply=lambda *_a, **_k: hn_replies.append("fallback") or True,
        )
        hn.hold_note(ctx2, "oc_chat", "再补一句", "om_hn_def", pending)
        hn_tok_d = hashlib.sha256(f"{ctx2.topic_id}-om_hn_def".encode()).hexdigest()[:32]
        self.assertFalse(run_dir.pending_intent_path(ctx2.state_dir, "held_note", hn_tok_d).exists())
        self.assertEqual(hn_replies, ["fallback"])

        # 3. Window 3 (NativeQuestions.show + retry_live):
        #    Ambiguous publish_question_card marks question_card uncertain; retry_live refuses 2nd publish!
        app3 = build_claude_app()
        self.addCleanup(app3.runtime.shutdown.set)
        ctx3 = make_context(self.root / "r6_nq", topic_id="t_nq_1")
        job3 = make_job(job_id=93, message_id="om_nq_1", chat_id="oc_chat", topic_id="t_nq_1",
                        checkpoint_path=str(self.root / "cp_nq.json"))
        q3_tok = "e" * 16
        q3_path = ctx3.state_dir / "questions" / f"{q3_tok}.json"
        q3_rec = {
            "token": q3_tok, "topic_id": "t_nq_1", "chat_id": "oc_chat", "job_id": 93,
            "status": "pending", "blocking": False, "display_pending": True,
            "native_live_question": True, "questions": [{"id": "q0", "question": "选哪个？"}],
        }
        write_private_text(q3_path, json.dumps(q3_rec))
        pub3_calls = []
        app3.questions.triage.route = lambda *_a, **_k: "owner"
        app3.questions.native.live_control = lambda *_a, **_k: SimpleNamespace(control_lock=threading.Lock())
        app3.questions.publish_question_card = lambda *_a, **_k: (
            pub3_calls.append(1), set_failure(Failure("network_timeout", True, True)), False
        )[2]
        rpc3 = SimpleNamespace(control_lock=threading.Lock())
        job3.backend_control = rpc3
        app3.questions.native.show(ctx3, job3, rpc3, q3_path, q3_rec, False, True)
        q3_intent = run_dir.pending_intent_path(ctx3.state_dir, "question_card", q3_tok)
        self.assertEqual(read_json(q3_intent, {}).get("status"), "uncertain")
        retry_msg = app3.questions.native.retry_live(ctx3, "oc_chat", job3)
        self.assertEqual(len(pub3_calls), 1, "retry_live called publish_question_card again after uncertain timeout!")
        self.assertIn("未确认", retry_msg)

        # 4. Window 4 (web_launch.launch):
        #    Ambiguous send_root timeout marks web_launch uncertain and blocks replay for same op_id;
        #    definite failure aborts intent.
        wl_ctx = make_context(self.root / "r6_wl", topic_id="t_wl")
        wl_state = wl_ctx.state_dir
        wl_env = SimpleNamespace(
            state_dir=wl_state,
            profile="covey",
            runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None, owner_open_id="ou_1"),
            topics=SimpleNamespace(default="claude", apps={"claude": SimpleNamespace(
                harness=SimpleNamespace(context=wl_ctx),
                models=SimpleNamespace(configured_context=lambda c: c),
            )}),
            chat=lambda: "oc_chat",
        )
        wl_path = wl_state / "web" / "launches"
        wl_path.mkdir(parents=True, exist_ok=True)
        send_root_calls = []

        def fake_send_root_ambig(*_a, **_k):
            send_root_calls.append("ambig")
            set_failure(Failure("network_timeout", True, True))
            return False

        plan = {"harness": "claude", "model": "m", "effort": "", "workspace": "w", "workdir": str(wl_state), "start": True}
        with mock.patch.object(web_launch, "plan_of", return_value=plan), \
             mock.patch.object(web_launch, "staged_files", return_value=[]), \
             mock.patch.object(butler_topics, "config_line", return_value="cfg"), \
             mock.patch.object(butler_topics, "send_root", side_effect=fake_send_root_ambig):
            with self.assertRaisesRegex(ValueError, "未确认"):
                web_launch.launch(wl_env, "op_wl_ambig", "oc_chat", {"text": "开个话题"})
            self.assertEqual(read_json(run_dir.pending_intent_path(wl_state, "web_launch", "op_wl_ambig"), {}).get("status"), "uncertain")
            with self.assertRaisesRegex(ValueError, "不确定"):
                web_launch.launch(wl_env, "op_wl_ambig", "oc_chat", {"text": "开个话题"})
            self.assertEqual(send_root_calls, ["ambig"])

        def fake_send_root_def(*_a, **_k):
            set_failure(Failure("keychain", True, False))
            return False

        with mock.patch.object(web_launch, "plan_of", return_value=plan), \
             mock.patch.object(web_launch, "staged_files", return_value=[]), \
             mock.patch.object(butler_topics, "config_line", return_value="cfg"), \
             mock.patch.object(butler_topics, "send_root", side_effect=fake_send_root_def):
            with self.assertRaisesRegex(ValueError, "没有发出去"):
                web_launch.launch(wl_env, "op_wl_def", "oc_chat", {"text": "开个话题"})
            self.assertFalse(run_dir.pending_intent_path(wl_state, "web_launch", "op_wl_def").exists())

        # 5. Window 5 (proxy.submit + proxy_topics.ensure_topic):
        #    proxy.submit ambiguous mirror timeout marks uncertain -> next poll skips (no duplicate mirror card);
        #    proxy_topics.ensure_topic ambiguous -> uncertain, definite keychain -> abort (no 7-day lockout!).
        px_ctx = make_context(self.root / "r6_proxy", topic_id="t_px")
        px_state = px_ctx.state_dir
        px_calls = []
        px = proxy_mod.Proxy.__new__(proxy_mod.Proxy)
        px.lock = threading.Lock()
        px.web = SimpleNamespace(owner_replied=lambda *_a, **_k: False)
        px.recent_chat = lambda *_a, **_k: []
        px.owner_quiet_until = lambda *_a, **_k: 0.0
        px.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None, owner_open_id="ou_1")
        px.voice = SimpleNamespace(key=lambda *a: "-".join(map(str, a)))
        px.messenger = SimpleNamespace(
            create_and_send_card=lambda *_a, **_k: (
                px_calls.append(1), set_failure(Failure("network_timeout", True, True)), ("", "")
            )[2]
        )
        contact = {"key": "p2p:ou_c1", "name": "Alice", "kind": "p2p", "topic_id": "t_px_c1", "root_id": "om_px_root", "added_at": 100}
        px.contact_topics = SimpleNamespace(ensure_topic=lambda *_a, **_k: contact)
        settings = {"group_chat_id": "oc_group", "harness": "claude", "workspace": "w", "workdir": str(px_state)}
        batch = {"id": "batch_ambig_1", "contact": contact["key"], "status": "collecting",
                 "messages": [{"sender_name": "Alice", "content": "hi", "at": 1.0, "time": "2026-12-08 09:00"}]}
        px.submit(px_ctx, settings, contact, batch)
        self.assertEqual(read_json(run_dir.pending_intent_path(px_state, "proxy_submit", "batch_ambig_1"), {}).get("status"), "uncertain")
        px.submit(px_ctx, settings, contact, batch)
        self.assertEqual(len(px_calls), 1, "proxy.submit created a 2nd mirror card after ambiguous timeout!")

        # proxy_topics.ensure_topic: definite keychain failure MUST abort (not lock contact uncertain).
        pt = proxy_topics.ProxyTopics(px)
        pt.earlier_root = lambda *_a, **_k: ""
        pt.app_for = lambda *_: SimpleNamespace()
        px.messenger = SimpleNamespace(
            create_and_send_card=lambda *_a, **_k: (set_failure(Failure("keychain", True, False)), ("", ""))[1]
        )
        c_def = {"key": "p2p:ou_c_def", "name": "Bob", "kind": "p2p", "added_at": 200}
        with self.assertRaisesRegex(RuntimeError, "发送失败"):
            pt.ensure_topic(px_ctx, settings, c_def)
        pt_key_def = f"{proxy_records.digest(c_def['key'])}-200"
        self.assertFalse(run_dir.pending_intent_path(px_state, "proxy_topic", pt_key_def).exists())

        # proxy_topics.ensure_topic: ambiguous timeout MUST mark uncertain.
        px.messenger = SimpleNamespace(
            create_and_send_card=lambda *_a, **_k: (set_failure(Failure("network_timeout", True, True)), ("", ""))[1]
        )
        c_amb = {"key": "p2p:ou_c_amb", "name": "Carol", "kind": "p2p", "added_at": 300}
        with self.assertRaisesRegex(RuntimeError, "未确认"):
            pt.ensure_topic(px_ctx, settings, c_amb)
        pt_key_amb = f"{proxy_records.digest(c_amb['key'])}-300"
        self.assertEqual(read_json(run_dir.pending_intent_path(px_state, "proxy_topic", pt_key_amb), {}).get("status"), "uncertain")

        # 6A. Window 6 (butler_topics.topic_start + scheduled_topics._run_rule):
        #     Ambiguous send_root marks topic_start uncertain & returns uncertain=True;
        #     scheduled_topics settles slot as uncertain + marks scheduled_topic uncertain and skips replay.
        st_ctx = make_context(self.root / "r6_sched", topic_id="t_st")
        st_state = st_ctx.state_dir
        st_env = SimpleNamespace(
            state_dir=st_state,
            runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None),
            topics=SimpleNamespace(apps={"claude": SimpleNamespace()}),
            chat=lambda: "oc_chat",
        )
        now_st = 1796691660.0  # Tue 2026-12-08 09:01 CST
        slot_st = int(sched_records.due([1, 2, 3, 4, 5, 6, 7], 540, now_st, None, catch_up=3600))
        rule_st = {"id": "r6-rule", "weekdays": [1, 2, 3, 4, 5, 6, 7], "minute": 540, "catch_up": 3600,
                   "title": "Daily", "prompt": "Go", "enabled": True}
        st_calls = []

        def fake_st_send_root(*_a, **_k):
            st_calls.append(1)
            set_failure(Failure("network_timeout", True, True))
            return False

        sched_feat = sched_mod.ScheduledTopics(st_env.runtime, st_env)
        with mock.patch.object(butler_topics, "plan_start", return_value={"harness": "claude", "run_mode": "direct", "model": "m", "effort": "", "workspace": "w", "workdir": str(st_state)}), \
             mock.patch.object(butler_topics, "config_line", return_value="cfg"), \
             mock.patch.object(butler_topics, "_place", return_value=None), \
             mock.patch.object(butler_topics, "send_root", side_effect=fake_st_send_root):
            sched_feat._run_rule(st_ctx, rule_st, now_st)
            st_state_data = sched_records.read_state(st_state)["rules"]["r6-rule"]
            self.assertEqual(st_state_data["last_status"], "uncertain")
            self.assertEqual(read_json(run_dir.pending_intent_path(st_state, "scheduled_topic", f"r6-rule-{slot_st}"), {}).get("status"), "uncertain")
            # Next tick MUST NOT replay or raise!
            sched_feat._run_rule(st_ctx, rule_st, now_st + 60)
            self.assertEqual(st_calls, [1])

        # 6B. Window 6 (forks.create_fork / forward_thread):
        #     Ambiguous forward_thread timeout MUST NOT fall through to merge_forward or fork_root_card!
        fk_ctx = make_context(self.root / "r6_fork", topic_id="t_fk_src")
        fk_state = fk_ctx.state_dir
        write_json(fk_ctx.history_path.parent / "topic.json", {"chat_id": "oc_chat", "root_id": "om_src_root", "harness_id": "claude"})
        fk = forks_mod.Forks.__new__(forks_mod.Forks)
        fk.runtime = SimpleNamespace(log=lambda *_: None)
        fk.harness = SimpleNamespace(spec=SimpleNamespace(name="claude"), store=SimpleNamespace(sessions_dir=fk_state / "s"))
        fk_cardkit_calls = []
        fk.messenger = SimpleNamespace(
            cardkit=lambda *_a, **_k: (fk_cardkit_calls.append(_a[2]), set_failure(Failure("network_timeout", True, True)), None)[2]
        )
        fk.fork_root_card = mock.MagicMock(return_value="om_dup_root")
        with mock.patch("covey.feishu.message_read.fetch_message_detail", return_value={}), \
             mock.patch("covey.feishu.message_read.message_item", return_value={"thread_id": "omt_1"}), \
             mock.patch("covey.feishu.message_read.list_thread_messages") as list_mock:
            with self.assertRaisesRegex(ValueError, "未确认"):
                fk.create_fork(fk_ctx, "oc_chat", {"job_id": 1, "status": "done", "user_text": "hi"}, "click-1")
            self.assertEqual(len(fk_cardkit_calls), 1)
            list_mock.assert_not_called()
            fk.fork_root_card.assert_not_called()

        # 6C. Window 6 (revisits.fire):
        #     RestartGateBlockedError after io_started MUST mark revisit intent uncertain (not commit/delete it!).
        rv_state = self.root / "r6_rev"
        rv_state.mkdir(parents=True, exist_ok=True)
        rv_rec = {"topic_id": "t_rv_1", "chat_id": "oc_chat", "state": revisit_records.PENDING,
                  "set_at": 100.0, "due_at": 100.0, "tries": 0, "look": "check"}
        revisit_records.change(rv_state, "t_rv_1", lambda _: dict(rv_rec))
        rv = revisits_mod.Revisits.__new__(revisits_mod.Revisits)
        rv.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None)

        def enqueue_after_io(_st, _marked):
            stack = run_dir._intent_stack()
            if stack:
                stack[-1].mark_io_started()
            raise run_dir.RestartGateBlockedError("gate")

        rv.enqueue = enqueue_after_io
        rv.fire(rv_state, rv_rec, 120.0)
        self.assertEqual(read_json(run_dir.pending_intent_path(rv_state, "revisit", "t_rv_1-100.0"), {}).get("status"), "uncertain")

    def test_r7_revisit_normal_enqueue_commits_intent_while_post_io_gate_keeps_uncertain(self):
        """Regression for T159 round-6 blocker (revisit_receipt.py): normal Revisits.fire enqueue with
        non-deferred task card MUST commit and delete its revisit intent (no GeneratorExit -> uncertain),
        while preserving the post-IO RestartGateBlockedError -> uncertain branch."""
        from covey.app import revisits as revisits_mod, scheduled_topics as sched_mod
        from covey.core import revisits as revisit_records, scheduled_topics as sched_records
        from covey.core.state import read_json
        from support import make_context
        from test_revisits import MINUTE, RevisitCase

        # Part A: Exact T159 revisit_receipt.py flow — real Revisits.fire -> real enqueue_chat_job -> card path.
        case = RevisitCase()
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.end(case.first, revisit={"minutes": 30, "look": "r7 normal enqueue check"})
        saved = case.record()
        intent_path = run_dir.pending_intent_path(case.state, "revisit", f"{case.topic}-{saved['set_at']}")
        self.assertFalse(intent_path.exists())
        case.tick(after=31 * MINUTE)
        job = case.app.runtime.jobs.queue.get_nowait()
        self.assertEqual((case.record()["state"], case.record()["message"], case.saved(job)["status"]),
                         (revisit_records.FIRED, job.message_id, "queued"))
        self.assertFalse(job.card_deferred, "must exercise non-deferred card submission path where io_started=True")
        self.assertFalse(intent_path.exists(),
                         f"confirmed revisit enqueue left stale intent: {read_json(intent_path, None)}")
        self.assertEqual(run_dir.pending_intent_refusals(case.state), [])

        # Also verify an early-return branch (already not PENDING) commits cleanly without GeneratorExit.
        case.app.revisits.fire(case.state, saved, saved["due_at"] + 60)
        self.assertFalse(intent_path.exists())

        # Part B: Preserve post-IO RestartGateBlockedError -> uncertain AND skip subsequent replay cleanly.
        rv_state = self.root / "r7_rev_post_io"
        rv_state.mkdir(parents=True, exist_ok=True)
        rv_rec = {"topic_id": "t_rv_r7", "chat_id": "oc_chat", "state": revisit_records.PENDING,
                  "set_at": 200.0, "due_at": 200.0, "tries": 0, "look": "check"}
        revisit_records.change(rv_state, "t_rv_r7", lambda _: dict(rv_rec))
        rv = revisits_mod.Revisits.__new__(revisits_mod.Revisits)
        rv.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None)
        enq_calls = []

        def enqueue_post_io(_st, _marked):
            enq_calls.append(1)
            stack = run_dir._intent_stack()
            if stack:
                stack[-1].mark_io_started()
            raise run_dir.RestartGateBlockedError("gate")

        rv.enqueue = enqueue_post_io
        rv.fire(rv_state, rv_rec, 220.0)
        rv_intent = run_dir.pending_intent_path(rv_state, "revisit", "t_rv_r7-200.0")
        rec_u = read_json(rv_intent, {})
        self.assertEqual(rec_u.get("status"), "uncertain")
        self.assertEqual(rec_u.get("reason"), "RestartGateBlockedError")
        self.assertIs(rec_u.get("auto_resend"), False)
        # Re-firing the same uncertain revisit MUST skip cleanly without calling enqueue again or raising.
        revisit_records.change(rv_state, "t_rv_r7", lambda d: {**d, "state": revisit_records.PENDING})
        rv.fire(rv_state, rv_rec, 250.0)
        self.assertEqual(enq_calls, [1])

        # Part C: scheduled_topics._run_rule normal completion commits its intent cleanly.
        st_ctx = make_context(self.root / "r7_sched_ok", topic_id="t_st_ok")
        st_state = st_ctx.state_dir
        st_env = SimpleNamespace(
            state_dir=st_state,
            runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None),
            topics=SimpleNamespace(apps={"claude": SimpleNamespace()}),
            chat=lambda: "oc_chat",
        )
        now_st = 1796691660.0
        slot_st = int(sched_records.due([1, 2, 3, 4, 5, 6, 7], 540, now_st, None, catch_up=3600))
        rule_st = {"id": "r7-ok", "weekdays": [1, 2, 3, 4, 5, 6, 7], "minute": 540, "catch_up": 3600,
                   "title": "Daily", "prompt": "Go", "enabled": True}
        sched_feat = sched_mod.ScheduledTopics(st_env.runtime, st_env)
        with mock.patch("covey.app.butler_topics.topic_start",
                        return_value={"ok": True, "text": "ok", "data": {"topic_id": "t_new", "label": "T99"}}):
            sched_feat._run_rule(st_ctx, rule_st, now_st)
        self.assertFalse(run_dir.pending_intent_path(st_state, "scheduled_topic", f"r7-ok-{slot_st}").exists())

    def test_r8_scheduled_topic_interrupted_settles_record_to_uncertain_without_replay(self):
        """Regression for T159 round-7 blocker (scheduled_receipt.py): crash/BaseException after
        external send and before receipt MUST settle scheduled-topics.json on the next tick to
        pending.status='uncertain', last_status='uncertain', last_slot=slot, with zero replay.
        Fails on ab03d37f (leaves pending='submitting', last_status=None, last_slot=None)."""
        from covey.app import scheduled_topics as sched_mod
        from covey.core import scheduled_topics as sched_records
        from covey.core.state import read_json
        from support import make_context

        st_ctx = make_context(self.root / "r8_sched_crash", topic_id="t_r8_sched")
        st_state = st_ctx.state_dir
        st_env = SimpleNamespace(
            state_dir=st_state,
            runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None),
            topics=SimpleNamespace(apps={"claude": SimpleNamespace()}),
            chat=lambda: "oc_chat",
        )
        now_st = 1796691660.0  # Tue 2026-12-08 09:01 CST
        slot = sched_records.due([1, 2, 3, 4, 5, 6, 7], 540, now_st, None, catch_up=3600)
        self.assertIsNotNone(slot)
        rule = {
            "id": "r8-crash",
            "weekdays": [1, 2, 3, 4, 5, 6, 7],
            "minute": 540,
            "catch_up": 3600,
            "title": "Daily {date}",
            "prompt": "Go",
            "enabled": True,
        }
        sched_feat = sched_mod.ScheduledTopics(st_env.runtime, st_env)

        calls = []

        def crash_after_io(_env, _req):
            calls.append("first")
            stack = run_dir._intent_stack()
            if stack:
                stack[-1].mark_io_started()
            raise SystemExit("simulated crash after external send before receipt")

        with mock.patch("covey.app.butler_topics.topic_start", side_effect=crash_after_io):
            with self.assertRaises(SystemExit):
                sched_feat._run_rule(st_ctx, rule, now_st)

        intent_path = run_dir.pending_intent_path(st_state, "scheduled_topic", f"r8-crash-{int(slot)}")
        intent_rec = read_json(intent_path, {})
        self.assertEqual(intent_rec.get("status"), "uncertain")
        self.assertIs(intent_rec.get("auto_resend"), False)

        # Next tick MUST settle scheduled-topics.json to uncertain (parity with baseline) and never replay.
        replayed = []
        with mock.patch("covey.app.butler_topics.topic_start",
                        side_effect=lambda *_a, **_k: (replayed.append(1), {"ok": True, "data": {"topic_id": "t_bad"}})[1]):
            sched_feat._run_rule(st_ctx, rule, now_st + 60)
            sched_feat._run_rule(st_ctx, rule, now_st + 120)

        self.assertEqual(replayed, [], "scheduled_topics replayed an uncertain slot!")
        entry = (sched_records.read_state(st_state).get("rules") or {}).get("r8-crash") or {}
        self.assertEqual((entry.get("pending") or {}).get("status"), "uncertain")
        self.assertEqual(entry.get("last_status"), "uncertain")
        self.assertEqual(entry.get("last_slot"), slot)

    def test_r8_intent_parity_proxy_revisit_answer_recovery_auto_retry_held_note_and_checkpoint(self):
        """Regression for round-8 4-path baseline parity audit fixes across proxy, revisits,
        manual answer recovery, auto_retry, held_notes, and multi-question checkpoint delivery."""
        import hashlib
        from covey.app import (
            auto_retry as auto_retry_mod,
            held_notes,
            proxy as proxy_mod,
            revisits as revisits_mod,
        )
        from covey.core import proxy as proxy_records, revisits as revisit_records
        from covey.core.jobs import upsert_job_record
        from covey.core.state import read_json, write_private_text
        from covey.feishu.transport import Failure, last_failure, set_failure
        from support import make_context, make_job
        from support.world import build_claude_app

        # 1. Proxy.submit: received batch transitions to 'skipped' on ambiguous mirror timeout AND
        #    on UncertainIntentError so subsequent contact messages are not trapped in a poisoned batch.
        px_ctx = make_context(self.root / "r8_proxy", topic_id="t_r8_px")
        px_state = px_ctx.state_dir
        px = proxy_mod.Proxy.__new__(proxy_mod.Proxy)
        px.lock = threading.Lock()
        px.web = SimpleNamespace(owner_replied=lambda *_a, **_k: False)
        px.recent_chat = lambda *_a, **_k: []
        px.owner_quiet_until = lambda *_a, **_k: 0.0
        px.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None, owner_open_id="ou_1")
        px.voice = SimpleNamespace(key=lambda *a: "-".join(map(str, a)))
        px.messenger = SimpleNamespace(
            create_and_send_card=lambda *_a, **_k: (set_failure(Failure("network_timeout", True, True)), ("", ""))[1]
        )
        contact = {"key": "p2p:ou_r8", "name": "Dana", "kind": "p2p", "topic_id": "t_r8_c1", "root_id": "om_r8_r", "added_at": 100}
        px.contact_topics = SimpleNamespace(ensure_topic=lambda *_a, **_k: contact)
        settings = {"group_chat_id": "oc_group", "harness": "claude", "workspace": "w", "workdir": str(px_state)}
        b1 = proxy_records.new_batch(contact, [{"id": "om_px_1", "sender_name": "Dana", "content": "hello", "time": "2026-12-08 09:00"}])
        proxy_records.write_batch(px_state, b1)
        px.submit(px_ctx, settings, contact, b1)
        self.assertEqual(proxy_records.read_batch(px_state, b1["id"])["status"], "skipped")

        # Pre-existing uncertain intent on a fresh received batch also moves it to 'skipped'.
        b2 = proxy_records.new_batch(contact, [{"id": "om_px_2", "sender_name": "Dana", "content": "hello2", "time": "2026-12-08 09:01"}])
        proxy_records.write_batch(px_state, b2)
        u_path = run_dir.pending_intent_path(px_state, "proxy_submit", b2["id"])
        write_private_text(u_path, json.dumps({"kind": "proxy_submit", "key": b2["id"], "status": "uncertain",
                                               "auto_resend": False, "updated_at": time.time()}))
        px.submit(px_ctx, settings, contact, b2)
        self.assertEqual(proxy_records.read_batch(px_state, b2["id"])["status"], "skipped")

        # 2. Revisits.fire: UncertainIntentError drops the revisit record so look() stops looping forever.
        rv_state = self.root / "r8_revisit"
        rv_state.mkdir(parents=True, exist_ok=True)
        rv_rec = {"topic_id": "t_r8_rv", "chat_id": "oc_chat", "state": revisit_records.PENDING,
                  "set_at": 300.0, "due_at": 300.0, "tries": 0, "look": "check"}
        revisit_records.change(rv_state, "t_r8_rv", lambda _: dict(rv_rec))
        rv_u = run_dir.pending_intent_path(rv_state, "revisit", "t_r8_rv-300.0")
        write_private_text(rv_u, json.dumps({"kind": "revisit", "key": "t_r8_rv-300.0", "status": "uncertain",
                                             "auto_resend": False, "updated_at": time.time()}))
        rv = revisits_mod.Revisits.__new__(revisits_mod.Revisits)
        rv.runtime = SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None)
        rv.enqueue = lambda *_a, **_k: self.fail("must not enqueue uncertain revisit")
        rv.fire(rv_state, rv_rec, 310.0)
        self.assertEqual(revisit_records.read(rv_state, "t_r8_rv"), {})

        # 3. Manual answer recovery (resume_saved_answer) passes allow_uncertain=True through to submission.
        app_ans = build_claude_app()
        self.addCleanup(app_ans.runtime.shutdown.set)
        ans_ctx = make_context(self.root / "r8_ans", topic_id="t_r8_ans")
        tok = "a" * 16
        # Pre-seed BOTH answer and submission intents as uncertain (simulating crash mid-submission).
        for kind, key in (("answer", tok), ("submission", "answer-" + tok)):
            p = run_dir.pending_intent_path(ans_ctx.state_dir, kind, key)
            write_private_text(p, json.dumps({"kind": kind, "key": key, "status": "uncertain",
                                              "auto_resend": False, "updated_at": time.time()}))
        captured_allow = []
        orig_enqueue = app_ans.questions.enqueue_chat_job

        def spy_enqueue(*args, **kwargs):
            captured_allow.append(bool(kwargs.get("allow_uncertain")))
            return orig_enqueue(*args, **kwargs)

        app_ans.questions.enqueue_chat_job = spy_enqueue
        # Call enqueue_continuation directly with allow_uncertain=True to verify threading into submission.
        app_ans.submission.publish_submission = lambda _c, _j, _p, **kw: captured_allow.append(f"pub:{kw.get('allow_uncertain')}")
        app_ans.submission.models.prepare_submission_context = lambda c: c
        app_ans.submission.reserve_submission = lambda _c, _j, **_k: {"ahead": 0, "capacity_full": False}
        app_ans.questions.enqueue_continuation(ans_ctx, "ans", "oc_chat", "answer-" + tok, None, allow_uncertain=True)
        self.assertEqual(captured_allow, [True, "pub:True"])

        # 4. auto_retry.fire: pre-I/O RestartGateBlockedError rolls back submitting -> pending & aborts intent;
        #    pre-existing uncertain intent settles pending -> uncertain without raising out of tick().
        ar_ctx = make_context(self.root / "r8_ar", topic_id="t_r8_ar")
        ar_key = "om_ar_1"
        upsert_job_record(ar_ctx.state_dir, ar_key, job_id=501, chat_id="oc_chat", topic_id="t_r8_ar",
                          status="failed", auto_retry_state="pending", auto_retry_kind=auto_retry_mod.RATE_LIMITED,
                          auto_retry_attempt=1, auto_retry_at=1.0)
        ar_rec = read_json(ar_ctx.state_dir / "jobs" / f"{ar_key}.json", {})
        ar_app = SimpleNamespace(
            runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None),
            controls=SimpleNamespace(retry_topic=mock.Mock(side_effect=run_dir.RestartGateBlockedError("gate"))),
        )
        auto_retry_mod.fire(ar_app, ar_ctx, ar_ctx, ar_rec)
        after_gate = read_json(ar_ctx.state_dir / "jobs" / f"{ar_key}.json", {})
        self.assertEqual(after_gate.get("auto_retry_state"), "pending")
        self.assertFalse(run_dir.pending_intent_path(ar_ctx.state_dir, "auto_retry", f"{ar_key}-1").exists())

        # Uncertain intent caught cleanly without throwing out of fire()/tick().
        ar_u = run_dir.pending_intent_path(ar_ctx.state_dir, "auto_retry", f"{ar_key}-1")
        write_private_text(ar_u, json.dumps({"kind": "auto_retry", "key": f"{ar_key}-1", "status": "uncertain",
                                             "auto_resend": False, "updated_at": time.time()}))
        with mock.patch.object(auto_retry_mod, "show"):
            auto_retry_mod.fire(ar_app, ar_ctx, ar_ctx, after_gate)
        after_uncertain = read_json(ar_ctx.state_dir / "jobs" / f"{ar_key}.json", {})
        self.assertEqual(after_uncertain.get("auto_retry_state"), "uncertain")

        # 5. HeldNotes.hold_note: redelivered event with existing note file silently returns even when intent is uncertain.
        hn_ctx = make_context(self.root / "r8_hn", topic_id="t_r8_hn")
        hn = held_notes.HeldNotes.__new__(held_notes.HeldNotes)
        hn.voice = SimpleNamespace(key=lambda *a: "-".join(map(str, a)))
        hn.questions = SimpleNamespace(runtime=SimpleNamespace(shutdown=threading.Event(), log=lambda *_: None))
        hn._log = lambda *_: None
        hn.top_of = lambda *_: False
        hn.messenger = SimpleNamespace(
            publish_card=lambda *_a, **_k: (set_failure(Failure("network_timeout", True, True)), False)[1],
            reply=lambda *_a, **_k: self.fail("must not send duplicate reply"),
        )
        pending_q = [{"token": "qtok_r8", "job_id": 1, "created_at": 1.0, "questions": [{"id": "q0", "question": "?"}]}]
        hn.hold_note(hn_ctx, "oc_chat", "note", "om_hn_r8", pending_q)
        hn_tok = hashlib.sha256(f"{hn_ctx.topic_id}-om_hn_r8".encode()).hexdigest()[:32]
        self.assertEqual(read_json(run_dir.pending_intent_path(hn_ctx.state_dir, "held_note", hn_tok), {}).get("status"), "uncertain")
        # Redelivery MUST silently dedup (no UncertainIntentError).
        hn.hold_note(hn_ctx, "oc_chat", "note", "om_hn_r8", pending_q)

        # 6. checkpoint_questions.deliver: preserves reconciliation_required when Q1 fails ambiguously and Q2 succeeds.
        app_cp = build_claude_app()
        self.addCleanup(app_cp.runtime.shutdown.set)
        cp_ctx = make_context(self.root / "r8_cp", topic_id="t_r8_cp")
        cp_job = make_job(job_id=601, message_id="om_cp_601", chat_id="oc_chat", topic_id="t_r8_cp")
        for idx, tok_cp in enumerate(("f" * 16, "0" * 16)):
            q_p = cp_ctx.state_dir / "questions" / f"{tok_cp}.json"
            write_private_text(q_p, json.dumps({
                "token": tok_cp, "job_id": 601, "topic_id": "t_r8_cp", "chat_id": "oc_chat",
                "status": "pending", "display_pending": True, "body_delivery_required": True,
                "questions": [{"id": f"q{idx}", "question": f"Q{idx}?"}],
            }))
        app_cp.questions.checkpoints.result_delivered = lambda *_a, **_k: True
        app_cp.questions.triage.route = lambda *_a, **_k: "owner"
        app_cp.questions.display.commit_display = lambda *_a, **_k: {}
        pub_seq = iter([False, True])

        def fake_pub_cp(*_a, **_k):
            res = next(pub_seq)
            if not res:
                set_failure(Failure("network_timeout", True, True))
            return res

        app_cp.questions.publish_question_card = fake_pub_cp
        ok_cp = app_cp.questions.checkpoints.deliver(cp_ctx, cp_job, use_result_card=False)
        self.assertFalse(ok_cp)
        self.assertEqual(getattr(last_failure(), "category", ""), "reconciliation_required")


if __name__ == "__main__":
    unittest.main()
