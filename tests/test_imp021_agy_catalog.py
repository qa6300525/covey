"""Regression and race-reproduction tests for W01 W1-B (IMP-021):
AGY model catalog auth-timeout misclassification, 30m capped exponential backoff,
symlink read-empty / ENOENT transient tolerance, and immediate recovery on valid re-login.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from covey.app import launch_models
from covey.backends.agy import bridge as agy_bridge
from covey.core.state import write_json


def _make_topics(backend, logs: list[str], *, shutdown=None):
    app = SimpleNamespace(
        spec=SimpleNamespace(name="agy", title="Antigravity"),
        backend=backend,
        harness=SimpleNamespace(context=None),
        models=SimpleNamespace(backend_model_catalog=lambda ctx: backend.model_catalog(ctx)),
    )
    topics = SimpleNamespace(
        apps={"agy": app},
        runtime=SimpleNamespace(
            shutdown=shutdown if shutdown is not None else threading.Event(),
            log=logs.append,
        ),
    )
    return topics, app


class Imp021AgyCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.cli_dir = self.root / ".gemini" / "antigravity-cli"
        self.cli_dir.mkdir(parents=True)
        self.logs: list[str] = []
        self.clean_env = {"HOME": str(self.root), "COVEY_DATA_HOME": str(self.root / "data")}
        self.ctx = SimpleNamespace(
            state_dir=self.state,
            workdir=self.root,
            device="",
            backend_cmd=["agy"],
            options={},
        )

    def _seed_catalog(self, *, updated_at: float | None = None) -> Path:
        path = self.state / "launch-models" / "agy.json"
        write_json(path, {
            "updated_at": time.time() if updated_at is None else updated_at,
            "models": {
                "gemini-4-neon": {"display_name": "Gemini 4 Neon", "levels": ["low", "high"], "default": "high"},
            },
        })
        return path

    def test_oauth_and_tls_timeouts_do_not_misclassify_not_logged_in_or_lock_auth_fail_fp(self):
        tok = self.cli_dir / "antigravity-oauth-token"
        tok.write_text("valid-oauth-token-v1", encoding="utf-8")
        cat_path = self._seed_catalog(updated_at=time.time() - launch_models.FRESH - 60)

        timeout_cases = (
            "error: authentication failed or timed out (dial tcp 142.250.80.10:443: i/o timeout)\n",
            "proxy TLS handshake timeout during oauth token exchange\n",
            "Post https://oauth2.googleapis.com/token: TLS handshake timeout\n"
            "error: authentication failed or timed out\n",
            "Post https://oauth2.googleapis.com/token: context deadline exceeded\n"
            "error: authentication required\n",
        )
        with mock.patch.dict(os.environ, self.clean_env, clear=True):
            for stderr in timeout_cases:
                with self.subTest(stderr=stderr.splitlines()[0]):
                    backend = agy_bridge.AntigravityBackend()
                    logs: list[str] = []
                    topics, app = _make_topics(backend, logs)
                    proc = CompletedProcess([], 1, "", stderr)
                    with mock.patch.object(agy_bridge.subprocess, "run", return_value=proc):
                        # Explicit refresh raises RuntimeError (transient), never NOT_LOGGED_IN.
                        with self.assertRaises(RuntimeError):
                            backend.refresh_model_catalog(self.ctx, background=False)
                        # Background refresh preserves last catalog, never locks _native_catalog_auth_fail_fp.
                        launch_models.refresh_once(topics, app, self.ctx)
                    self.assertIsNone(getattr(backend, "_native_catalog_auth_fail_fp", None))
                    self.assertFalse(backend.catalog_refresh_skip(self.ctx))
                    saved = json.loads(cat_path.read_text(encoding="utf-8"))
                    self.assertGreater(saved.get("unanswered_at", 0), saved["updated_at"])
                    self.assertEqual(getattr(app, "_catalog_transient_failures", 0), 1)
                    self.assertTrue(any("error=RuntimeError" in line for line in logs), logs)

            # Genuine sign-out (401 / interactive login URL) still raises NOT_LOGGED_IN and preserves FEAT-047 skip.
            for genuine in (
                "401 unauthorized\n",
                "Authentication required. Please visit the URL to log in:\n"
                "  https://accounts.google.com/o/oauth2/auth?x=1\n"
                "error: authentication failed or timed out\n",
            ):
                with self.subTest(genuine=genuine.splitlines()[0]):
                    backend = agy_bridge.AntigravityBackend()
                    logs = []
                    topics, app = _make_topics(backend, logs)
                    proc = CompletedProcess([], 1, "", genuine)
                    with mock.patch.object(agy_bridge.subprocess, "run", return_value=proc) as run_mock:
                        launch_models.refresh_once(topics, app, self.ctx)
                        self.assertIsNotNone(getattr(backend, "_native_catalog_auth_fail_fp", None))
                        self.assertTrue(backend.catalog_refresh_skip(self.ctx))
                        # Second background tick skips without invoking subprocess again.
                        launch_models.refresh_once(topics, app, self.ctx)
                        self.assertEqual(run_mock.call_count, 1)
                        # Explicit manual refresh still probes and raises NOT_LOGGED_IN.
                        with self.assertRaisesRegex(ValueError, "Antigravity 还没有登录"):
                            launch_models.refresh_catalog(app, self.ctx)
                        self.assertEqual(run_mock.call_count, 2)

    def test_transient_failures_keep_last_catalog_and_backoff_exponentially_capped_at_30m(self):
        tok = self.cli_dir / "antigravity-oauth-token"
        tok.write_text("valid-oauth-token-v1", encoding="utf-8")
        cat_path = self._seed_catalog(updated_at=time.time() - launch_models.FRESH - 120)
        backend = agy_bridge.AntigravityBackend()
        topics, app = _make_topics(backend, self.logs)

        failures_seq = [
            TimeoutExpired(["agy", "models"], 15),
            CompletedProcess([], 1, "", "Post https://oauth2.googleapis.com/token: TLS handshake timeout\n"),
            CompletedProcess([], 1, "", "temporary upstream 503"),
            TimeoutExpired(["agy", "models"], 15),
            TimeoutExpired(["agy", "models"], 15),
        ]
        expected_waits = [600, 1200, 1800, 1800, 1800]

        def fake_run(*_args, **_kwargs):
            nxt = failures_seq.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            return nxt

        with mock.patch.dict(os.environ, self.clean_env, clear=True):
            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=fake_run):
                for step, want_wait in enumerate(expected_waits, start=1):
                    launch_models.refresh_once(topics, app, self.ctx)
                    self.assertEqual(app._catalog_transient_failures, step)
                    self.assertEqual(launch_models._refresh_wait_seconds(app._catalog_transient_failures), want_wait)
                    self.assertIn(f"backoff={want_wait}s", self.logs[-1])
                    saved = json.loads(cat_path.read_text(encoding="utf-8"))
                    self.assertIn("gemini-4-neon", saved["models"])
                    self.assertGreater(saved.get("unanswered_at", 0), saved["updated_at"])

            # Recovery on next successful probe resets backoff to normal 300s interval.
            ok_proc = CompletedProcess([], 0, "gemini-4-neon\tGemini 4 Neon\tlow,high\thigh\n", "")
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=ok_proc):
                launch_models.refresh_once(topics, app, self.ctx)
            self.assertEqual(app._catalog_transient_failures, 0)
            self.assertEqual(launch_models._refresh_wait_seconds(0), launch_models.CATALOG_REFRESH_SECONDS)

    def test_symlink_read_empty_and_enoent_race_ignored_without_poisoning_auth_cache(self):
        real_dir = self.root / "real-tokens"
        real_dir.mkdir()
        target_v1 = real_dir / "token-v1"
        target_v1.write_text("valid-oauth-token-v1", encoding="utf-8")
        tok_link = self.cli_dir / "antigravity-oauth-token"
        os.symlink(target_v1, tok_link)

        backend = agy_bridge.AntigravityBackend()
        topics, app = _make_topics(backend, self.logs)
        ok_proc = CompletedProcess([], 0, "gemini-4-neon\tGemini 4 Neon\tlow,high\thigh\n", "")

        with mock.patch.dict(os.environ, self.clean_env, clear=True):
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=ok_proc):
                launch_models.refresh_once(topics, app, self.ctx)
            cat_path = self.state / "launch-models" / "agy.json"
            self.assertTrue(cat_path.is_file())
            fp_v1 = backend.catalog_fingerprint(self.ctx)
            cred_v1 = backend.catalog_credential_fingerprint(self.ctx)
            self.assertIsNotNone(cred_v1)

            # Phase A: symlink target momentarily truncated to 0 bytes (read-empty).
            target_v1.write_text("", encoding="utf-8")
            self.assertEqual(backend.catalog_fingerprint(self.ctx), fp_v1)
            self.assertIsNone(backend.catalog_credential_fingerprint(self.ctx))
            self.assertFalse(backend.catalog_refresh_skip(self.ctx))
            with mock.patch.object(agy_bridge.subprocess, "run") as run_mock:
                launch_models.refresh_once(topics, app, self.ctx)
            run_mock.assert_not_called()
            self.assertIsNone(getattr(backend, "_native_catalog_auth_fail_fp", None))
            self.assertTrue(cat_path.is_file())
            self.assertEqual(app._catalog_transient_failures, 1)

            # Phase B: dangling symlink (ENOENT during atomic swap).
            target_v1.unlink()
            self.assertEqual(backend.catalog_fingerprint(self.ctx), fp_v1)
            self.assertIsNone(backend.catalog_credential_fingerprint(self.ctx))
            self.assertFalse(backend.catalog_refresh_skip(self.ctx))
            with mock.patch.object(agy_bridge.subprocess, "run") as run_mock:
                launch_models.refresh_once(topics, app, self.ctx)
            run_mock.assert_not_called()
            self.assertIsNone(getattr(backend, "_native_catalog_auth_fail_fp", None))
            self.assertTrue(cat_path.is_file())
            self.assertEqual(app._catalog_transient_failures, 2)

            # Phase C: mid-probe symlink race (valid before spawn, replaced/empty while agy models runs).
            target_v1.write_text("valid-oauth-token-v1", encoding="utf-8")

            def race_during_probe(*_args, **_kwargs):
                target_v1.write_text("", encoding="utf-8")
                return CompletedProcess([], 1, "", "Authentication required. Please visit the URL to log in:\n")

            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=race_during_probe):
                launch_models.refresh_once(topics, app, self.ctx)
            self.assertIsNone(getattr(backend, "_native_catalog_auth_fail_fp", None))
            self.assertTrue(cat_path.is_file())
            self.assertEqual(app._catalog_transient_failures, 3)

            # Phase D: mid-probe swap completes with a brand new token before subprocess exits.
            target_v1.write_text("valid-oauth-token-v1", encoding="utf-8")
            target_v2 = real_dir / "token-v2"

            def swap_to_v2_during_probe(*_args, **_kwargs):
                target_v2.write_text("fresh-relogin-token-v2", encoding="utf-8")
                tmp_link = self.cli_dir / "antigravity-oauth-token.new"
                os.symlink(target_v2, tmp_link)
                os.replace(tmp_link, tok_link)
                return CompletedProcess([], 1, "", "401 unauthorized")

            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=swap_to_v2_during_probe):
                launch_models.refresh_once(topics, app, self.ctx)
            self.assertIsNone(getattr(backend, "_native_catalog_auth_fail_fp", None))
            self.assertFalse(backend.catalog_refresh_skip(self.ctx))

    def test_backoff_ignores_unrelated_fingerprints_and_symlink_blips_but_wakes_immediately_on_relogin(self):
        real_dir = self.root / "real-tokens"
        real_dir.mkdir()
        target_v1 = real_dir / "token-v1"
        target_v1.write_text("valid-oauth-token-v1", encoding="utf-8")
        tok_link = self.cli_dir / "antigravity-oauth-token"
        os.symlink(target_v1, tok_link)

        backend = agy_bridge.AntigravityBackend()
        clock = {"now": 1000.0}
        poll_count = {"n": 0}
        woke_at_poll = {}

        class FakeShutdown:
            def is_set(self_inner):
                return False

            def wait(self_inner, timeout):
                poll_count["n"] += 1
                clock["now"] += timeout
                step = poll_count["n"]
                if step == 1:
                    # Unrelated fingerprint change #1: refresh hint touched.
                    agy_bridge._touch_catalog_refresh_hint(self.state)
                elif step == 2:
                    # Unrelated fingerprint change #2: unified-session file changes.
                    (self.cli_dir / "antigravity-oauth-token-unified-session").write_text("sess-2", encoding="utf-8")
                elif step == 3:
                    # Symlink transient read-empty (0 bytes).
                    target_v1.write_text("", encoding="utf-8")
                elif step == 4:
                    # Symlink transient ENOENT (dangling).
                    target_v1.unlink()
                elif step == 5:
                    # Symlink restored to exact same old content/mtime/size.
                    target_v1.write_text("valid-oauth-token-v1", encoding="utf-8")
                    os.utime(target_v1, ns=(saved_stat.st_atime_ns, saved_stat.st_mtime_ns))
                elif step == 6:
                    # Genuine re-login with fresh non-empty credentials (0ms mtime age, no 2s window!).
                    target_v2 = real_dir / "token-v2"
                    target_v2.write_text("fresh-relogin-token-v2", encoding="utf-8")
                    tmp_link = self.cli_dir / "antigravity-oauth-token.new"
                    os.symlink(target_v2, tmp_link)
                    os.replace(tmp_link, tok_link)
                    woke_at_poll["step"] = step
                return False

        saved_stat = target_v1.stat()
        topics, app = _make_topics(backend, self.logs, shutdown=FakeShutdown())

        with mock.patch.dict(os.environ, self.clean_env, clear=True):
            # Seed baseline & enter backoff (2 consecutive timeouts -> 1200s wait).
            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=TimeoutExpired(["agy", "models"], 15)):
                launch_models.refresh_once(topics, app, self.ctx)
                launch_models.refresh_once(topics, app, self.ctx)
            self.assertEqual(app._catalog_transient_failures, 2)
            last_fp = backend.catalog_fingerprint(self.ctx)

            with mock.patch.object(launch_models.time, "monotonic", side_effect=lambda: clock["now"]):
                stopped = launch_models._wait_for_next_refresh(topics, "agy", app, self.ctx, last_fp, clock["now"])

            self.assertFalse(stopped)
            # Must NOT wake on steps 1..5 (hint, session, empty, ENOENT, restored-same); wakes right after step 6.
            self.assertEqual(poll_count["n"], 6)
            self.assertEqual(woke_at_poll.get("step"), 6)
            self.assertEqual(app._catalog_transient_failures, 0)
            self.assertTrue(any("clearing backoff" in line for line in self.logs), self.logs)

            # Immediate follow-up refresh succeeds with new credentials.
            ok_proc = CompletedProcess([], 0, "gemini-4-neon\tGemini 4 Neon\tlow,high\thigh\n", "")
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=ok_proc):
                launch_models.refresh_once(topics, app, self.ctx)
            self.assertTrue((self.state / "launch-models" / "agy.json").is_file())

    def test_multi_account_transient_empty_does_not_puncture_backoff_while_relogin_recovers(self):
        acct_a = self.root / "acct-a"
        acct_b = self.root / "acct-b"
        for home, content in ((acct_a, "tok-a-v1"), (acct_b, "tok-b-v1")):
            d = home / ".gemini" / "antigravity-cli"
            d.mkdir(parents=True)
            (d / "antigravity-oauth-token").write_text(content, encoding="utf-8")
        cfg = self.root / "agy-accounts.json"
        cfg.write_text(json.dumps({
            "accounts": [
                {"name": "主号", "home": str(acct_a)},
                {"name": "副号", "home": str(acct_b)},
            ]
        }), encoding="utf-8")
        multi_env = {**self.clean_env, "COVEY_AGY_ACCOUNTS": str(cfg)}

        backend = agy_bridge.AntigravityBackend()
        clock = {"now": 2000.0}
        poll_count = {"n": 0}
        tok_b = acct_b / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"

        class FakeShutdown:
            def is_set(self_inner):
                return False

            def wait(self_inner, timeout):
                poll_count["n"] += 1
                clock["now"] += timeout
                if poll_count["n"] == 1:
                    # Secondary account token transiently truncated to 0 bytes.
                    tok_b.write_text("", encoding="utf-8")
                elif poll_count["n"] == 2:
                    # Secondary account real re-login with new non-empty token.
                    tok_b.write_text("tok-b-v2-refreshed", encoding="utf-8")
                return False

        topics, app = _make_topics(backend, self.logs, shutdown=FakeShutdown())
        with mock.patch.dict(os.environ, multi_env, clear=True):
            with mock.patch.object(agy_bridge.subprocess, "run", side_effect=TimeoutExpired(["agy", "models"], 15)):
                launch_models.refresh_once(topics, app, self.ctx)
            self.assertEqual(app._catalog_transient_failures, 1)
            last_fp = backend.catalog_fingerprint(self.ctx)
            with mock.patch.object(launch_models.time, "monotonic", side_effect=lambda: clock["now"]):
                stopped = launch_models._wait_for_next_refresh(topics, "agy", app, self.ctx, last_fp, clock["now"])
            self.assertFalse(stopped)
            self.assertEqual(poll_count["n"], 2)
            self.assertEqual(app._catalog_transient_failures, 0)


if __name__ == "__main__":
    unittest.main()
