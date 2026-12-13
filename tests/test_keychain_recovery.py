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


if __name__ == "__main__":
    unittest.main()
