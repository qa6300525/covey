"""Tests for per-model health tracking, circuit-breaker cooldowns, and backend probe hook."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from covey.app import model_probe
from covey.core import model_health


class ModelHealthCoreTest(unittest.TestCase):
    def test_cooldown_lifecycle_and_cancelled_preserves_retry_fault(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            t0 = 1_700_000_000.0
            model_health.observe(state, "codex", "trial/opus", status="degraded", error="rate_limited", retries=1, now=t0)
            cooling, info = model_health.is_cooling_down(state, "codex", "trial/opus", now=t0 + 5)
            self.assertFalse(cooling)
            self.assertEqual(info["health_state"], "degraded")

            # Owner manually cancels the stuck retrying task -> promoted to cooldown, NOT overwritten as cancelled.
            model_health.observe(state, "codex", "trial/opus", status="failed", error="cancelled",
                                 preserve_cooldown=True, now=t0 + 20)
            cooling, info = model_health.is_cooling_down(state, "codex", "trial/opus", now=t0 + 30)
            self.assertTrue(cooling)
            self.assertEqual(info["error"], "rate_limited")
            self.assertGreater(info["cooldown_remaining"], 200)

            # A subsequent successful response clears cooldown.
            model_health.observe(state, "codex", "trial/opus", status="responded", error="", now=t0 + 40)
            cooling, info = model_health.is_cooling_down(state, "codex", "trial/opus", now=t0 + 45)
            self.assertFalse(cooling)
            self.assertEqual(info["health_state"], "healthy")

    def test_degraded_enters_cooldown_at_retry_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            t0 = 1_700_000_000.0
            model_health.observe(state, "codex", "maso/argon", status="degraded", error="server_fault", retries=2, now=t0)
            cooling, info = model_health.is_cooling_down(state, "codex", "maso/argon", now=t0 + 10)
            self.assertTrue(cooling)
            self.assertEqual(info["error"], "server_fault")

    def test_summary_block_only_renders_when_unhealthy_models_exist(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            t0 = 1_700_000_000.0
            model_health.observe(state, "codex", "ny/opus", status="responded", now=t0)
            self.assertEqual(model_health.summary_block(state, now=t0 + 10), "")

            model_health.observe(state, "codex", "trial/opus", status="failed", error="rate_limited", now=t0 + 5)
            block = model_health.summary_block(state, now=t0 + 15)
            self.assertIn("模型可用性", block)
            self.assertIn("codex:trial/opus", block)
            self.assertIn("上游限流", block)
            self.assertIn("codex:ny/opus", block)

    def test_ordered_fallbacks_respects_priority_and_skips_cooling_models(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            t0 = 1_700_000_000.0
            model_health.observe(state, "codex", "m1", status="failed", error="rate_limited", now=t0)
            model_health.observe(state, "codex", "m2", status="failed", error="server_fault", now=t0)
            model_health.observe(state, "codex", "m3", status="responded", now=t0)
            choices = {
                "codex:m1": {"harness": "codex", "model": "m1", "levels": ["high"]},
                "codex:m2": {"harness": "codex", "model": "m2", "levels": ["high"]},
                "codex:m3": {"harness": "codex", "model": "m3", "levels": ["high"]},
                "agy:g1": {"harness": "agy", "model": "g1", "levels": ["high"]},
            }
            cands = model_health.ordered_fallbacks(
                state, "codex", "m1", choices,
                models_first={"codex": ("m1", "m2", "m3"), "agy": ("g1",)},
                now=t0 + 10,
            )
            self.assertEqual([(h, m) for h, m, _, _ in cands], [("codex", "m3"), ("agy", "g1")])

            same_only = model_health.ordered_fallbacks(
                state, "codex", "m1", choices,
                models_first={"codex": ("m1", "m2", "m3")},
                same_harness_only=True,
                now=t0 + 10,
            )
            self.assertEqual([(h, m) for h, m, _, _ in same_only], [("codex", "m3")])

    def test_model_probe_delegates_to_backend_probe_model_hook(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            seen = []

            class CustomBackend:
                def probe_model(self, ctx, model, *, timeout=35):
                    seen.append((ctx.options["port"], model, timeout))
                    return (True, "") if model == "good" else (False, "rate_limited")

            custom_ctx = SimpleNamespace(options={"port": 19999})
            topics = SimpleNamespace(apps={
                "ext": SimpleNamespace(harness=SimpleNamespace(backend=CustomBackend(), context=custom_ctx)),
            })
            ok_res = model_probe.probe_one(topics, state, "ext", "good", timeout=12)
            self.assertTrue(ok_res["ok"])
            self.assertEqual(ok_res["error"], "")
            self.assertEqual(model_health.badge(state, "ext", "good")["state"], "healthy")

            bad_res = model_probe.probe_one(topics, state, "ext", "limited", timeout=12)
            self.assertFalse(bad_res["ok"])
            self.assertEqual(bad_res["error"], "rate_limited")
            self.assertEqual(seen, [(19999, "good", 12), (19999, "limited", 12)])

    def test_authentication_error_cools_entire_agy_backend_and_clears_on_sibling_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            t0 = 1_800_000_000.0
            model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="authentication_error", now=t0)

            # Another agy model inherits the 1800s backend-wide authentication_error cooldown.
            cooling, info = model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=t0 + 30)
            self.assertTrue(cooling)
            self.assertEqual(info["error"], "authentication_error")
            self.assertGreater(info["cooldown_remaining"], 1700)
            self.assertEqual(model_health.badge(state, "agy", "gemini-4-carbon", now=t0 + 30)["label"], "登录失效")

            choices = {
                "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
                "agy:gemini-4-carbon": {"harness": "agy", "model": "gemini-4-carbon"},
                "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
                "claude:auto/claude-opus-5-5": {"harness": "claude", "model": "auto/claude-opus-5-5"},
            }
            ordered = model_health.ordered_fallbacks(
                state, "agy", "gemini-4-neon", choices,
                fallback_list=("codex:gpt-6.3-astra", "claude:auto/claude-opus-5-5"),
                now=t0 + 30,
            )
            self.assertEqual([(h, m) for h, m, _, _ in ordered],
                             [("codex", "gpt-6.3-astra"), ("claude", "auto/claude-opus-5-5")])

            # Once any sibling agy model succeeds after re-login, the entire backend (including the
            # originally failing model) exits cooldown immediately.
            model_health.observe(state, "agy", "gemini-4-carbon", status="responded", now=t0 + 60)
            self.assertFalse(model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=t0 + 65)[0])
            self.assertFalse(model_health.is_cooling_down(state, "agy", "gemini-4-pro", now=t0 + 65)[0])
            neon_cooling, neon_info = model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=t0 + 65)
            self.assertFalse(neon_cooling)
            self.assertEqual(neon_info["health_state"], "half_open")

            # Non-backend-wide errors (e.g. quota_exhausted) remain cooled even when a sibling responds.
            model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="quota_exhausted", now=t0 + 100)
            model_health.observe(state, "agy", "gemini-4-carbon", status="responded", now=t0 + 110)
            self.assertTrue(model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=t0 + 120)[0])


if __name__ == "__main__":
    unittest.main()
