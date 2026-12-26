"""Regression tests for W52 W2-B: FEAT-041 (default model cleanup) and FEAT-047 (catalog polling anti-spam)."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from subprocess import CompletedProcess
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

from covey.app import butler_model_choice, launch_models
from covey.app.unified import UnifiedBridgeApp
from covey.backends.agy import accounts as agy_accounts
from covey.backends.agy import bridge as agy_bridge
from covey.backends.claude import bridge as claude_bridge
from covey.backends.dsh import bridge as dsh_bridge
from covey.core import gateways
from covey.core.butler_settings import TopicDefaults
from covey.core.state import write_json


def _make_dsh_gateway(root: Path, *, url: str = "https://dsh-gw.example.invalid", key_file: Path | None = None):
    return gateways.Gateway(
        name="acme",
        display="Acme",
        base_url=url,
        key_env="ACME_TEST_KEY",
        key_file=str(key_file) if key_file is not None else str(root / "acme-key"),
        harnesses=("dsh",),
    )


class Feat041DefaultModelTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(parents=True)

    def test_claude_default_model_is_opus_and_native_catalog_wins_over_gateway(self):
        self.assertEqual(claude_bridge.DEFAULT_MODEL, "opus")
        backend = claude_bridge.ClaudeBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        cfg = backend.build_config(parser.parse_args([]))
        self.assertEqual(cfg.model, "opus")

        ctx = SimpleNamespace(state_dir=self.state, workdir=self.root, device="", options={})
        native = {
            "opus": {"display_name": "Native Opus", "supported_reasoning_levels": [{"effort": "xhigh"}]},
            "sonnet": {"display_name": "Native Sonnet", "supported_reasoning_levels": [{"effort": "high"}]},
        }
        gw = {
            "opus": {"display_name": "Gateway Shadow Opus", "supported_reasoning_levels": []},
            "ark/claude-opus-5": {"display_name": "Ark Opus 5", "supported_reasoning_levels": [{"effort": "high"}]},
        }
        with mock.patch.object(claude_bridge, "model_catalog", return_value=native), \
                mock.patch.object(claude_bridge.claude_gateway, "cached", return_value=gw), \
                mock.patch.object(claude_bridge.claude_gateway, "refresh", return_value=gw):
            merged_cached = backend.model_catalog(ctx)
            merged_refreshed = backend.refresh_model_catalog(ctx)
        for merged in (merged_cached, merged_refreshed):
            self.assertEqual(list(merged.keys()), ["opus", "sonnet", "ark/claude-opus-5"])
            self.assertEqual(merged["opus"]["display_name"], "Native Opus")

    def test_dsh_default_model_is_empty_and_normalize_falls_back_to_first_catalog_entry(self):
        self.assertEqual(dsh_bridge.DEFAULT_MODEL, "")
        backend = dsh_bridge.DshBackend()
        parser = argparse.ArgumentParser()
        backend.add_cli_args(parser)
        cfg = backend.build_config(parser.parse_args([]))
        self.assertEqual(cfg.model, "")
        self.assertEqual(cfg.effort, "high")

        gw = _make_dsh_gateway(self.root)
        ctx = SimpleNamespace(state_dir=self.state, workdir=self.root, model="", effort="high")
        catalog = {
            "deepseek-v4-pro": {
                "display_name": "DeepSeek V4 Pro",
                "supported_reasoning_levels": [{"effort": "high"}],
            },
            "deepseek-v4-flash": {
                "display_name": "DeepSeek V4 Flash",
                "supported_reasoning_levels": [{"effort": "high"}],
            },
        }
        with mock.patch.object(gateways, "dsh_gateway", return_value=gw), \
                mock.patch.object(backend, "model_catalog", return_value=catalog), \
                mock.patch.object(dsh_bridge.connection, "check_model") as check_mock:
            model, effort = backend.normalize_model_settings(ctx, "", "high")
        self.assertEqual((model, effort), ("deepseek-v4-pro", "high"))
        check_mock.assert_called_once_with(gw, self.state, dsh_bridge.connection.MESSAGES, "deepseek-v4-pro", "high")

        with mock.patch.object(gateways, "dsh_gateway", return_value=gw), \
                mock.patch.object(backend, "model_catalog", return_value={}):
            with self.assertRaisesRegex(ValueError, "dsh 必须选择 Acme 模型"):
                backend.normalize_model_settings(ctx, "", "high")

    def test_butler_model_choice_empty_default_falls_back_to_local_catalog_and_keeps_t386_probe(self):
        app = UnifiedBridgeApp(script_path=Path(__file__).resolve().parents[1] / "bin/covey_bridge.py")
        with mock.patch.dict(os.environ, {"HOME": str(self.root), "COVEY_DATA_HOME": str(self.root / "data")}):
            app.build_context(app.build_parser().parse_args(
                ["--workdir", str(self.root), "--state-dir", str(self.state), "--profile", "unit"]
            ))
        dsh_app = app.apps["dsh"]
        local_catalog = {
            "deepseek-first": {"display_name": "DeepSeek First", "supported_reasoning_levels": [{"effort": "high"}]},
            "deepseek-second": {"display_name": "DeepSeek Second", "supported_reasoning_levels": [{"effort": "high"}]},
        }
        probed = []

        def fake_probe(_topics, _st, harness, model, timeout=20):
            probed.append((harness, model))
            return {"ok": True, "error": ""}

        from covey.app import model_probe
        with mock.patch.object(dsh_app.backend, "model_catalog", return_value=local_catalog), \
                mock.patch.object(butler_model_choice, "available_models", return_value={}), \
                mock.patch.object(model_probe, "probe_one", side_effect=fake_probe):
            chosen = butler_model_choice.resolve(
                app.topics, self.state, "oc_chat",
                TopicDefaults(harness="dsh", model="", effort=""),
                args={},
                probe=True,
            )
        self.assertIsInstance(chosen, dict)
        self.assertEqual(chosen["harness"], "dsh")
        self.assertEqual(chosen["model"], "deepseek-first")
        self.assertEqual(probed, [("dsh", "deepseek-first")])


class Feat047CatalogPollingAntiSpamTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.state = self.root / "state"
        self.state.mkdir(parents=True)
        self.logs: list[str] = []

    def _topics(self, name: str, backend):
        app = SimpleNamespace(
            spec=SimpleNamespace(name=name),
            backend=backend,
            models=SimpleNamespace(backend_model_catalog=lambda ctx: backend.model_catalog(ctx)),
        )
        topics = SimpleNamespace(
            apps={name: app},
            runtime=SimpleNamespace(shutdown=threading.Event(), log=self.logs.append),
        )
        return topics, app

    def test_dsh_without_gateway_skips_background_and_prunes_cache_while_explicit_raises(self):
        backend = dsh_bridge.DshBackend()
        topics, app = self._topics("dsh", backend)
        ctx = SimpleNamespace(state_dir=self.state, workdir=self.root, device="", options={})

        stale_cache = self.state / "launch-models" / "dsh.json"
        write_json(stale_cache, {"updated_at": time.time(), "models": {"old": {"display_name": "Old", "levels": []}}})
        self.assertTrue(stale_cache.is_file())

        with mock.patch.object(gateways, "dsh_gateway", return_value=None):
            self.assertTrue(backend.catalog_refresh_skip(ctx))
            fp_missing = backend.catalog_fingerprint(ctx)
            self.assertEqual(fp_missing, (None,))

            launch_models.refresh_once(topics, app, ctx)
            launch_models.refresh_once(topics, app, ctx)
            self.assertFalse(stale_cache.exists())
            self.assertEqual(self.logs, [])

            with self.assertRaisesRegex(ValueError, "没有配置给 dsh 用的模型网关"):
                launch_models.refresh_catalog(app, ctx)
            with self.assertRaisesRegex(ValueError, "没有配置给 dsh 用的模型网关"):
                backend.refresh_model_catalog(ctx)

        key_file = self.root / "acme-key"
        gw = _make_dsh_gateway(self.root, key_file=key_file)
        with mock.patch.object(gateways, "dsh_gateway", return_value=gw):
            self.assertFalse(backend.catalog_refresh_skip(ctx))
            fp_gw1 = backend.catalog_fingerprint(ctx)
            self.assertNotEqual(fp_gw1, fp_missing)
            key_file.write_text("sk-fake-1", encoding="utf-8")
            fp_gw2 = backend.catalog_fingerprint(ctx)
            self.assertNotEqual(fp_gw2, fp_gw1)

    def test_agy_single_account_unsigned_skips_background_and_wakes_on_local_oauth_file(self):
        backend = agy_bridge.AntigravityBackend()
        topics, app = self._topics("agy", backend)
        clean_env = {"HOME": str(self.root), "COVEY_DATA_HOME": str(self.root / "data")}
        ctx = SimpleNamespace(state_dir=self.state, workdir=self.root, device="", backend_cmd=["agy"], options={})
        stale_cache = self.state / "launch-models" / "agy.json"
        write_json(stale_cache, {"updated_at": time.time(), "models": {"old": {"display_name": "Old", "levels": []}}})

        ok_proc = CompletedProcess([], 0, "gemini-4-neon\tGemini 4 Neon\tlow,high\thigh\n", "")
        with mock.patch.dict(os.environ, clean_env, clear=True), \
                mock.patch.object(agy_bridge.subprocess, "run", return_value=ok_proc) as run_mock:
            with self.assertLogs("covey.backends.agy.bridge", level="WARNING"):
                self.assertTrue(backend.catalog_refresh_skip(ctx))
            fp_unsigned = backend.catalog_fingerprint(ctx)
            # First background call clears stale cache and logs nothing to bridge.log.
            with self.assertNoLogs("covey.backends.agy.bridge", level="WARNING"):
                launch_models.refresh_once(topics, app, ctx)
                launch_models.refresh_once(topics, app, ctx)
            self.assertEqual(run_mock.call_count, 0)
            self.assertFalse(stale_cache.exists())
            self.assertEqual(self.logs, [])

            # Explicit refresh still raises NOT_LOGGED_IN clearly.
            with self.assertRaisesRegex(ValueError, "Antigravity 还没有登录"):
                launch_models.refresh_catalog(app, ctx)
            with self.assertRaisesRegex(ValueError, "Antigravity 还没有登录"):
                backend.refresh_model_catalog(ctx)

            # Local unified OAuth token appears -> fingerprint changes, skip clears, background refresh recovers.
            cli_dir = self.root / ".gemini" / "antigravity-cli"
            cli_dir.mkdir(parents=True, exist_ok=True)
            (cli_dir / "antigravity-oauth-token-unified").write_text("oauth-token", encoding="utf-8")
            self.assertNotEqual(backend.catalog_fingerprint(ctx), fp_unsigned)
            self.assertFalse(backend.catalog_refresh_skip(ctx))
            launch_models.refresh_once(topics, app, ctx)
            self.assertEqual(run_mock.call_count, 1)
            self.assertTrue(stale_cache.is_file())
            self.assertEqual(self.logs, [])

    def test_agy_single_account_expired_token_skips_after_first_auth_failure_until_relogin(self):
        backend = agy_bridge.AntigravityBackend()
        topics, app = self._topics("agy", backend)
        clean_env = {"HOME": str(self.root), "COVEY_DATA_HOME": str(self.root / "data")}
        ctx = SimpleNamespace(state_dir=self.state, workdir=self.root, device="", backend_cmd=["agy"], options={})
        cli_dir = self.root / ".gemini" / "antigravity-cli"
        cli_dir.mkdir(parents=True, exist_ok=True)
        tok = cli_dir / "antigravity-oauth-token"
        tok.write_text("expired-v1", encoding="utf-8")

        unauth_proc = CompletedProcess([], 1, "", "401 unauthorized")
        ok_proc = CompletedProcess([], 0, "gemini-4-neon\tGemini 4 Neon\tlow,high\thigh\n", "")
        with mock.patch.dict(os.environ, clean_env, clear=True):
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=unauth_proc) as run_mock:
                # First background probe hits 401 and records auth_fail fingerprint.
                launch_models.refresh_once(topics, app, ctx)
                self.assertEqual(run_mock.call_count, 1)
                self.assertEqual(len(self.logs), 1)
                self.assertIn("launch catalog unavailable harness=agy", self.logs[0])

                # Subsequent background refreshes with unchanged token file skip silently without running subprocess.
                fp_failed = backend.catalog_fingerprint(ctx)
                launch_models.refresh_once(topics, app, ctx)
                launch_models.refresh_once(topics, app, ctx)
                self.assertEqual(run_mock.call_count, 1)
                self.assertEqual(len(self.logs), 1)

                # Explicit manual refresh still probes and raises NOT_LOGGED_IN.
                with self.assertRaisesRegex(ValueError, "Antigravity 还没有登录"):
                    launch_models.refresh_catalog(app, ctx)
                self.assertEqual(run_mock.call_count, 2)

            # Re-login changes token file -> fingerprint changes and background refresh resumes automatically.
            tok.write_text("fresh-token-v2-longer", encoding="utf-8")
            st = tok.stat()
            os.utime(tok, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
            self.assertNotEqual(backend.catalog_fingerprint(ctx), fp_failed)
            self.assertFalse(backend.catalog_refresh_skip(ctx))
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=ok_proc) as run_mock:
                launch_models.refresh_once(topics, app, ctx)
                self.assertEqual(run_mock.call_count, 1)
            self.assertTrue((self.state / "launch-models" / "agy.json").is_file())

    def test_agy_multi_account_all_held_skips_background_and_recovers_on_token_or_env_change(self):
        backend = agy_bridge.AntigravityBackend()
        topics, app = self._topics("agy", backend)
        acct_a = self.root / "acct-a"
        acct_b = self.root / "acct-b"
        for home in (acct_a, acct_b):
            cli_dir = home / ".gemini" / "antigravity-cli"
            cli_dir.mkdir(parents=True, exist_ok=True)
            (cli_dir / "antigravity-oauth-token").write_text("stale", encoding="utf-8")
        cfg = self.root / "agy-accounts.json"
        cfg.write_text(json.dumps({
            "accounts": [
                {"name": "主号", "home": str(acct_a)},
                {"name": "副号", "home": str(acct_b)},
            ]
        }), encoding="utf-8")

        base_env = {"HOME": str(self.root), "COVEY_DATA_HOME": str(self.root / "data"), "COVEY_AGY_ACCOUNTS": str(cfg)}
        ctx = SimpleNamespace(state_dir=self.state, workdir=self.root, device="", backend_cmd=["agy"], options={})

        # Mark both accounts as login-held with current token marks.
        loaded = agy_accounts.load(base_env)
        records = agy_accounts.Records(self.state)
        records.change(lambda s: s["login"].update({
            acc.name: {"at": time.time(), "mark": agy_accounts.login_mark(acc, self.root)} for acc in loaded
        }))

        ok_proc = CompletedProcess([], 0, "gemini-4-neon\tGemini 4 Neon\tlow,high\thigh\n", "")
        with mock.patch.dict(os.environ, base_env, clear=True):
            fp_held = backend.catalog_fingerprint(ctx)
            with mock.patch.object(agy_bridge.subprocess, "run", return_value=ok_proc) as run_mock:
                with self.assertLogs("covey.backends.agy.bridge", level="WARNING"):
                    launch_models.refresh_once(topics, app, ctx)
                with self.assertNoLogs("covey.backends.agy.bridge", level="WARNING"):
                    launch_models.refresh_once(topics, app, ctx)
                self.assertEqual(run_mock.call_count, 0)
                self.assertEqual(self.logs, [])

                # Re-login on 副号 changes fingerprint -> wakes and clears login hold on success.
                tok_b = acct_b / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
                tok_b.write_text("refreshed-token-b", encoding="utf-8")
                st = tok_b.stat()
                os.utime(tok_b, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))
                self.assertNotEqual(backend.catalog_fingerprint(ctx), fp_held)
                self.assertFalse(backend.catalog_refresh_skip(ctx))
                launch_models.refresh_once(topics, app, ctx)
                self.assertEqual(run_mock.call_count, 1)
                self.assertNotIn("副号", records.read().get("login") or {})


if __name__ == "__main__":
    unittest.main()
