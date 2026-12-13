"""Own Antigravity model sources through extensions: ``agy_models`` joined to the agy catalog (prefix check,
timeout isolation, native wins, offline fallback), ``agy_turn`` nested for prefixed providers while skipping
Google's account pool, PrivateHome isolating config.json under AGY_LLM_GATEWAY_URL, and plugins.agy_switching
allowing prefixed providers alongside core agy-accounts.json."""
from __future__ import annotations

import contextlib
import dataclasses
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from covey.backends.agy import accounts, bridge, errors, home as agy_home, judge, models
from covey.backends.claude import bridge as claude_bridge
from covey.core import extensions, providers
from covey.core.harness import BridgeContext, RunResult
from covey.service import plugins

PROVIDER = {"key": "acme-agy", "harness": "agy", "name": "Acme", "prefix": "acme/", "access": "gateway"}
CLAUDE_PROVIDER = {"key": "acme-cc", "harness": "claude", "name": "Acme", "prefix": "acme/", "access": "gateway"}


def extension(package, hooks=("agy_models", "agy_turn"), providers_list=(PROVIDER,)):
    return extensions.Extension(
        package, {}, tuple(providers_list), {}, {},
        hooks={name: f"{package}.{name}" for name in hooks},
    )


def row(slug, efforts=("low", "high"), default="high"):
    return models.catalog_row(slug, slug, efforts, default)


def _make_ctx(root: Path, *, cmd="agy", model="", effort="", topic_id="topic-1", options=None):
    state = root / "state"
    return BridgeContext(
        profile="test", workspace_name="ws", workdir=root, default_workdir=root,
        state_dir=state, history_path=state / "history.jsonl",
        session_path=state / "session_id", sessions_dir=state / "sessions",
        backend_cmd=[cmd], model=model, effort=effort, timeout=30,
        skip_permissions=True, topic_id=topic_id, options=dict(options or {}),
    )


class AgyModelsTests(unittest.TestCase):
    def setUp(self):
        models._REPORTED.clear()

    def patch(self, *exts, mods):
        def hook_module(package, name):
            return SimpleNamespace(models=mods[package])
        return mock.patch.multiple(extensions, manifests=mock.Mock(return_value=tuple(exts)), hook_module=hook_module)

    def test_rows_with_declared_prefix_join_catalog_and_native_wins(self):
        native = {"gemini-4-neon": {"display_name": "Gemini 4 Neon", "supported_reasoning_levels": [{"effort": "high"}]},
                  "acme/x": {"display_name": "Native X", "supported_reasoning_levels": []}}
        with self.patch(extension("one"), mods={"one": lambda: [row("acme/x"), row("acme/y")]}):
            merged = models.with_extension_models(native)
        self.assertEqual(sorted(merged), ["acme/x", "acme/y", "gemini-4-neon"])
        self.assertIs(merged["acme/x"], native["acme/x"])
        self.assertEqual([x["effort"] for x in merged["acme/y"]["supported_reasoning_levels"]], ["low", "high"])

    def test_row_outside_packages_prefix_is_dropped_and_logged_once(self):
        other = dict(PROVIDER, key="other-agy", prefix="other/")
        exts = (extension("one"), extension("two", providers_list=(other,)))
        mods = {"one": lambda: [row("other/z"), row("plain"), {"slug": 7}], "two": lambda: [row("other/z")]}
        with self.patch(*exts, mods=mods), self.assertLogs(models.LOG, "WARNING") as logs:
            self.assertEqual(sorted(models.extension_models()), ["other/z"])
            models.extension_models()
        self.assertEqual(len(logs.records), 3)

    def test_non_agy_provider_does_not_declare_agy_prefix(self):
        with self.patch(extension("one", providers_list=(CLAUDE_PROVIDER,)), mods={"one": lambda: [row("acme/x")]}), \
                self.assertLogs(models.LOG, "WARNING"):
            self.assertEqual(models.extension_models(), {})

    def test_failing_or_slow_hook_leaves_native_catalog(self):
        def slow():
            time.sleep(1)
            return [row("acme/late")]

        def boom():
            raise RuntimeError("down")

        native = {"gemini-4-neon": {"display_name": "Neon", "supported_reasoning_levels": []}}
        with mock.patch.object(models, "EXTENSION_MODELS_TIMEOUT", 0.05):
            for fn in (boom, slow):
                models._REPORTED.clear()
                with self.patch(extension("one"), mods={"one": fn}), self.assertLogs(models.LOG, "WARNING"):
                    self.assertEqual(models.with_extension_models(native), native)

    def test_refresh_model_catalog_falls_back_to_extension_models_when_native_not_logged_in(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = _make_ctx(root)
            (root / "state" / "tmp").mkdir(parents=True)
            backend = bridge.AntigravityBackend()
            fake_done = SimpleNamespace(returncode=1, stdout="", stderr="not signed in")
            with mock.patch.object(bridge.subprocess, "run", return_value=fake_done), \
                    self.patch(extension("one"), mods={"one": lambda: [row("acme/neon")]}):
                found = backend.refresh_model_catalog(ctx)
            self.assertEqual(sorted(found), ["acme/neon"])


class AgyProviderTurnTests(unittest.TestCase):
    def _ctx(self, root: Path, model="acme/neon", effort="xhigh"):
        return _make_ctx(root, cmd="agy", model=model, effort=effort)

    def test_prefixed_provider_nests_agy_turn_and_skips_google_accounts(self):
        seen = []

        def make_hook(tag):
            @contextlib.contextmanager
            def turn(ctx, env, *, run_id=""):
                seen.append(("enter", tag, ctx.model, run_id))
                try:
                    next_model = ctx.model.removeprefix("acme/") if tag == "a" else ctx.model
                    yield dataclasses.replace(ctx, model=next_model), {**env, f"TAG_{tag}": "1"}, None
                finally:
                    seen.append(("exit", tag))
            return SimpleNamespace(turn=turn)

        with tempfile.TemporaryDirectory() as td:
            ctx = self._ctx(Path(td))
            ext_provider = providers.Provider(**PROVIDER)
            with mock.patch.object(bridge, "provider_of", return_value=ext_provider), \
                    mock.patch.object(accounts, "configured", return_value=True), \
                    mock.patch.object(accounts, "turn") as acct_turn, \
                    mock.patch.object(extensions, "hooks", return_value=[("a", make_hook("a")), ("b", make_hook("b"))]):
                with bridge._turn_context(ctx, {"BASE": "1"}, run_id="r1") as (inner, env, switch):
                    self.assertEqual(inner.model, "neon")
                    self.assertEqual(env["TAG_a"], "1")
                    self.assertEqual(env["TAG_b"], "1")
                    self.assertIsNone(switch)
            acct_turn.assert_not_called()
            self.assertEqual(seen, [("enter", "a", "acme/neon", "r1"), ("enter", "b", "neon", "r1"),
                                    ("exit", "b"), ("exit", "a")])

    def test_a_native_turn_never_carries_a_gateway_relay_left_in_the_environment(self):
        # The catalog probe dropped them already; the turn itself went on through the leaked relay and got 404s.
        leaked = {name: "http://127.0.0.1:19999" for name in bridge._NATIVE_STRIP_ENV}
        seen = []

        @contextlib.contextmanager
        def turn(ctx, env, *, run_id="", session_id=""):
            seen.append(env)
            yield env, None

        with tempfile.TemporaryDirectory() as td:
            ctx = self._ctx(Path(td), model="gemini-4-neon")
            with mock.patch.object(bridge, "extension_turn", side_effect=turn):
                with bridge._turn_context(ctx, {"BASE": "1", **leaked}, run_id="r1") as (_inner, env, _switch):
                    self.assertEqual(env, {"BASE": "1", bridge.AGY_AUTO_COMPACT_ENV: str(bridge.DEFAULT_AUTO_COMPACT_TOKENS)})
        self.assertEqual(seen, [{"BASE": "1"}])

    def test_prefixed_provider_skips_start_refusal_session_refusal_and_accounts_hold(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ctx = self._ctx(root)
            backend = bridge.AntigravityBackend()
            ext_provider = providers.Provider(**PROVIDER)
            with mock.patch.object(bridge, "provider_of", return_value=ext_provider), \
                    mock.patch.object(errors, "provider_of", return_value=ext_provider), \
                    mock.patch.object(accounts, "configured", return_value=True), \
                    mock.patch.object(accounts, "refusal", side_effect=AssertionError("must skip")), \
                    mock.patch.object(accounts, "session_refusal", side_effect=AssertionError("must skip")), \
                    mock.patch.object(accounts, "hold", side_effect=AssertionError("must skip")), \
                    mock.patch.object(backend, "model_catalog", return_value={"acme/neon": row("acme/neon")}):
                self.assertIsNone(backend.start_refusal(ctx))
                self.assertEqual(backend.session_refusal(ctx, "sid-1"), "")
                with mock.patch.object(accounts, "configured", return_value=False):
                    failed = errors.failed_turn(RunResult(text="", session_id=None, is_error=True), ctx,
                                                "quota_exhausted", "quota", time.time() + 60, time.time())
                    self.assertTrue(failed.is_error)

    def test_plugins_agy_switching_allows_prefixed_provider_with_core_accounts(self):
        prefixed = extension("flux_pkg", hooks=("agy_turn",), providers_list=(PROVIDER,))
        switcher = SimpleNamespace(package="acct_pkg", hooks={"agy_turn": "acct_pkg.agy"}, providers=())
        with mock.patch.object(accounts, "configured", return_value=True):
            self.assertEqual(plugins.agy_switching([prefixed]), "")
            self.assertIn("acct_pkg", plugins.agy_switching([prefixed, switcher]))

    def test_private_home_hides_real_config_json_when_gateway_env_is_set(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real = root / "real"
            (real / ".gemini" / "config").mkdir(parents=True)
            (real / ".gemini" / "config" / "config.json").write_text('{"gateway":{"url":"http://other"}}')
            (real / ".gemini" / "config" / "extra.json").write_text("{}")
            state = root / "state"
            (state / "tmp").mkdir(parents=True)
            env = {"HOME": str(real), "AGY_LLM_GATEWAY_URL": "http://127.0.0.1:19999"}
            with agy_home.PrivateHome(state, real, None, env, key="t1", name_home=real) as ph:
                self.assertFalse((ph / ".gemini" / "config" / "config.json").exists())
                self.assertTrue((ph / ".gemini" / "config" / "extra.json").exists())

    def test_settings_args_merges_agy_settings_without_overriding_permissions(self):
        with tempfile.TemporaryDirectory() as td:
            ctx = dataclasses.replace(
                self._ctx(Path(td)),
                options={"tool_limit": "lead", "agy_settings": {"customFlag": True, "permissions": {"deny": []}}},
            )
            args = agy_home.settings_args(ctx)
            self.assertEqual(args[0], "--settings")
            parsed = json.loads(args[1])
            self.assertTrue(parsed["customFlag"])
            self.assertEqual(parsed["permissions"], agy_home.READ_ONLY_SETTINGS["permissions"])

    def test_judge_ask_once_routes_prefixed_provider_through_turn_context(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "state" / "tmp").mkdir(parents=True)
            ctx = self._ctx(root, model="acme/neon", effort="high")
            backend = bridge.AntigravityBackend()
            ext_provider = providers.Provider(**PROVIDER)
            captured = {}

            @contextlib.contextmanager
            def fake_turn(c, e, **kw):
                yield dataclasses.replace(c, model="neon"), {**e, "AGY_LLM_GATEWAY_URL": "http://127.0.0.1:12345"}, None

            def fake_ask(c, tag, *, cwd, limit, start, done, answer, skip, classify):
                with start(root, {"HOME": str(root)}) as (cmd, line, env):
                    captured["cmd"] = cmd
                    captured["env"] = env
                return "OK"

            with mock.patch.object(judge, "provider_of", return_value=ext_provider), \
                    mock.patch.object(backend, "turn_context", fake_turn), \
                    mock.patch.object(backend, "model_catalog", return_value={"acme/neon": row("acme/neon")}), \
                    mock.patch.object(judge, "home_of", side_effect=AssertionError("must skip")), \
                    mock.patch.object(judge, "signed_in", side_effect=AssertionError("must skip")), \
                    mock.patch.object(judge.one_shot, "ask", fake_ask):
                ans = judge.ask_once(backend, ctx, "sys", "data", limit=5, settings=agy_home.READ_ONLY_SETTINGS,
                                     follow="acme/neon", effort="high")
            self.assertEqual(ans, "OK")
            self.assertIn("neon", captured["cmd"])
            self.assertNotIn("acme/neon", captured["cmd"])
            self.assertEqual(captured["env"]["AGY_LLM_GATEWAY_URL"], "http://127.0.0.1:12345")


class ClaudeRetiredGatewayExtensionTests(unittest.TestCase):
    def test_declared_extension_provider_empty_prefix_not_treated_as_retired(self):
        with tempfile.TemporaryDirectory() as td:
            ctx = _make_ctx(Path(td), cmd="claude", model="acme/neon", effort="")
            backend = claude_bridge.ClaudeBackend()
            ext_provider = providers.Provider(**CLAUDE_PROVIDER)
            with mock.patch.object(claude_bridge, "provider_of", return_value=ext_provider):
                with mock.patch.object(backend, "model_catalog", return_value={"opus": {}}):
                    self.assertFalse(backend.retired_gateway(ctx))
                with mock.patch.object(backend, "model_catalog", return_value={"opus": {}, "acme/other": {}}):
                    self.assertTrue(backend.retired_gateway(ctx))
                with mock.patch.object(backend, "model_catalog", return_value={"opus": {}, "acme/neon": {}}):
                    self.assertFalse(backend.retired_gateway(ctx))


if __name__ == "__main__":
    unittest.main()
