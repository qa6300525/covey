"""T225 tests: native AGY 400k auto-compact env injection (without overriding gateway thresholds) and dead code cleanup."""
from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.butler.compaction import Compaction
from covey.backends.agy import bridge as agy_bridge
from covey.core.gateways import Gateway


@dataclasses.dataclass
class _FakeCtx:
    model: str
    effort: str
    state_dir: Path
    options: dict
    device: str = ""


class AgyNativeAutoCompactTest(unittest.TestCase):
    """COVEY_AGY_AUTO_COMPACT_TOKENS injects AGY_CLI_AUTO_COMPACT_OVERRIDE=400000 for native AGY only."""

    def test_auto_compact_tokens_parsing_and_env_helper(self):
        self.assertEqual(agy_bridge.auto_compact_tokens({}), 400_000)
        self.assertEqual(agy_bridge.auto_compact_tokens({"COVEY_AGY_AUTO_COMPACT_TOKENS": "not-an-int"}), 400_000)
        self.assertEqual(agy_bridge.auto_compact_tokens({"COVEY_AGY_AUTO_COMPACT_TOKENS": "0"}), 0)
        self.assertEqual(agy_bridge.auto_compact_tokens({"COVEY_AGY_AUTO_COMPACT_TOKENS": "-5"}), 0)
        self.assertEqual(agy_bridge.auto_compact_tokens({"COVEY_AGY_AUTO_COMPACT_TOKENS": "350000"}), 350_000)

        # Default injects 400000.
        injected = agy_bridge.with_auto_compact_env({"PATH": "/usr/bin"}, {})
        self.assertEqual(injected["AGY_CLI_AUTO_COMPACT_OVERRIDE"], "400000")

        # Existing explicit override is preserved untouched.
        kept = agy_bridge.with_auto_compact_env({"AGY_CLI_AUTO_COMPACT_OVERRIDE": "256K"}, {})
        self.assertEqual(kept["AGY_CLI_AUTO_COMPACT_OVERRIDE"], "256K")

        # COVEY_AGY_AUTO_COMPACT_TOKENS=0 disables injection.
        disabled = agy_bridge.with_auto_compact_env({"PATH": "/usr/bin"}, {"COVEY_AGY_AUTO_COMPACT_TOKENS": "0"})
        self.assertNotIn("AGY_CLI_AUTO_COMPACT_OVERRIDE", disabled)

    def test_turn_context_injects_for_native_and_device_native_without_touching_gateway(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state_dir = Path(tmp.name)

        # 1. Local native AGY model -> gets 400000.
        native_ctx = _FakeCtx(model="gemini-3-pro", effort="", state_dir=state_dir, options={}, device="")

        @contextlib.contextmanager
        def fake_ext_turn(ctx, env, *, run_id="", session_id=""):
            yield dict(env), None

        with mock.patch.dict(os.environ, {}, clear=False), \
                mock.patch.object(agy_bridge.gateways, "for_model", return_value=None), \
                mock.patch.object(agy_bridge, "_external_provider", return_value=False), \
                mock.patch.object(agy_bridge, "extension_turn", side_effect=fake_ext_turn):
            os.environ.pop("COVEY_AGY_AUTO_COMPACT_TOKENS", None)
            with agy_bridge._turn_context(native_ctx, {"HOME": str(state_dir)}) as (_, next_env, _):
                self.assertEqual(next_env.get("AGY_CLI_AUTO_COMPACT_OVERRIDE"), "400000")

        # 2. Device native AGY model -> also gets 400000.
        device_ctx = _FakeCtx(model="gemini-3-pro", effort="", state_dir=state_dir, options={}, device="dev1")
        with mock.patch.object(agy_bridge.gateways, "for_model", return_value=None), \
                mock.patch.object(agy_bridge, "_external_provider", return_value=False):
            with agy_bridge._turn_context(device_ctx, {"HOME": str(state_dir)}) as (_, dev_env, _):
                self.assertEqual(dev_env.get("AGY_CLI_AUTO_COMPACT_OVERRIDE"), "400000")

        # 3. Unified gateway 200K model -> MUST NOT receive 400000 (keeps unset).
        gw = Gateway(name="gw", display="GW", base_url="https://gw.example", key_env="GW_KEY", prefix="gw/", harnesses=("agy",))
        gw_ctx = _FakeCtx(model="gw/claude-sonnet", effort="", state_dir=state_dir, options={}, device="")

        @contextlib.contextmanager
        def fake_relay(request, gateway, state, harness, *, model="", effort="", env=None):
            spec = SimpleNamespace(id="claude-sonnet", target_id="claude-sonnet", max_tokens=200_000, max_output_tokens=8192)
            yield SimpleNamespace(base_url="http://127.0.0.1:9999"), [spec]

        with mock.patch.object(agy_bridge.gateways, "for_model", return_value=gw), \
                mock.patch.object(agy_bridge, "gateway_relay", side_effect=fake_relay):
            with agy_bridge._turn_context(gw_ctx, {"HOME": str(state_dir)}) as (_, gw_env, _):
                self.assertNotIn("AGY_CLI_AUTO_COMPACT_OVERRIDE", gw_env)

        # 4. Unified gateway 1M model -> keeps gateway catalog's 512K (not downgraded to 400000).
        gw_1m_ctx = _FakeCtx(model="gw/gemini-2.5-pro", effort="", state_dir=state_dir, options={}, device="")

        @contextlib.contextmanager
        def fake_relay_1m(request, gateway, state, harness, *, model="", effort="", env=None):
            spec = SimpleNamespace(id="gemini-2.5-pro", target_id="gemini-2.5-pro", max_tokens=1_000_000, max_output_tokens=65536)
            yield SimpleNamespace(base_url="http://127.0.0.1:9999"), [spec]

        with mock.patch.object(agy_bridge.gateways, "for_model", return_value=gw), \
                mock.patch.object(agy_bridge, "gateway_relay", side_effect=fake_relay_1m):
            with agy_bridge._turn_context(gw_1m_ctx, {"HOME": str(state_dir)}) as (_, gw_env, _):
                self.assertEqual(gw_env.get("AGY_CLI_AUTO_COMPACT_OVERRIDE"), "512K")

    def test_dead_handoff_module_and_broken_auto_supported_are_removed(self):
        self.assertIsNone(importlib.util.find_spec("covey.backends.agy.handoff"))
        self.assertFalse(hasattr(Compaction, "auto_supported"))


if __name__ == "__main__":
    unittest.main()
