"""Tests for model resource attribution, USD/1M-token pricing, Feishu card model breakdown, and end-to-end usage."""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support.records import write_job
from support.world import UnifiedCase

from covey.app import weekly_usage
from covey.app.web_sync import WebSync
from covey.cards.card_cost import CARD_COST_BUDGET, card_cost
from covey.cards.weekly_usage import usage_card, usage_text
from covey.core import model_pricing, trace, web_sync

NOW = 1793635200.0  # 2026-11-03 00:00:00+08:00
DAY = 86400
TITLES = {"claude": "Claude Code", "codex": "Codex", "agy": "Antigravity", "maso": "MASO Cowork"}


def iso(seconds: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


class ModelPricingUnitTests(unittest.TestCase):
    def test_model_identity_normalizes_routes_presets_and_resolved_models(self):
        self.assertEqual(
            model_pricing.model_identity("codex", "ny-claude/claude/claude-opus-5-5"),
            {"key": "claude-opus-5.5", "title": "Claude Opus 5.5", "vendor": "anthropic"},
        )
        self.assertEqual(
            model_pricing.model_identity("claude", "opus", resolved_model="claude-opus-5-5[1m]"),
            {"key": "claude-opus-5.5", "title": "Claude Opus 5.5", "vendor": "anthropic"},
        )
        self.assertEqual(
            model_pricing.model_identity("codex", "maso-cowork/gemini-4-carbon_reasoning_medium"),
            {"key": "gemini-4-carbon", "title": "Gemini 4 Carbon", "vendor": "google"},
        )
        self.assertEqual(
            model_pricing.model_identity("codex", "llmgw-sso/ali-deepseek-v4.1-flash"),
            {"key": "deepseek-v4.1-flash", "title": "DeepSeek V4.1 Flash", "vendor": "deepseek"},
        )
        self.assertEqual(
            model_pricing.model_identity("codex", "", harness_title="Codex"),
            {"key": "codex:default", "title": "Codex（默认模型）", "vendor": "openai"},
        )

    def test_provider_identity_unifies_maso_cowork_and_distinguishes_gateways(self):
        self.assertEqual(
            model_pricing.provider_identity("codex", "maso-cowork/gemini-4-carbon", "Codex"),
            {"key": "maso-cowork", "title": "MASO Cowork"},
        )
        self.assertEqual(
            model_pricing.provider_identity("maso", "gemini-4-carbon_reasoning_medium", "MASO Cowork"),
            {"key": "maso-cowork", "title": "MASO Cowork"},
        )
        self.assertEqual(
            model_pricing.provider_identity("codex", "llmgw-sso/gpt-6.1-sol", "Codex"),
            {"key": "llmgw-sso", "title": "LLMGW SSO"},
        )
        self.assertEqual(
            model_pricing.provider_identity("claude", "auto/claude-opus-5-5", "Claude Code"),
            {"key": "auto", "title": "Auto 路由"},
        )
        self.assertEqual(
            model_pricing.provider_identity("claude", "codex/gpt-6.2-astra", "Claude Code"),
            {"key": "codex", "title": "Codex 路由"},
        )
        self.assertEqual(
            model_pricing.provider_identity("codex", "gpt-6.2-astra", "Codex"),
            {"key": "codex:openai", "title": "Codex 自带"},
        )

    def test_cost_splits_uncached_cache_read_and_cache_write_and_ignores_zero_recorded_for_nonzero_tokens(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            counts = {
                "input_tokens": 1_000_000,
                "cache_read_tokens": 700_000,
                "cache_write_tokens": 100_000,
                "output_tokens": 40_000,
            }
            cost, src = model_pricing.job_cost_usd({}, counts, "claude-opus-5.5")
            self.assertEqual(src, "builtin")
            self.assertAlmostEqual(cost, 2.975, places=6)

            # Positive recorded cost_usd wins when no custom override is set; 0.0 on non-zero tokens falls back to builtin
            rec_cost, rec_src = model_pricing.job_cost_usd({"cost_usd": 3.12}, counts, "claude-opus-5.5")
            self.assertEqual((rec_cost, rec_src), (3.12, "recorded"))
            zero_cost, zero_src = model_pricing.job_cost_usd({"cost_usd": 0.0}, counts, "claude-opus-5.5")
            self.assertEqual(zero_src, "builtin")
            self.assertAlmostEqual(zero_cost, 2.975, places=6)

            # Unknown internal model is unpriced until configured
            unk_cost, unk_src = model_pricing.job_cost_usd({}, counts, "es1-grape-g61s")
            self.assertEqual((unk_cost, unk_src), (None, "unpriced"))

            # Custom rate overrides both unpriced and recorded
            receipt = model_pricing.update_custom_rate(
                state,
                "es1-grape-g61s",
                {"input": 1.0, "output": 4.0, "cache_read": 0.1, "cache_write": 1.0},
            )
            self.assertIn("es1-grape-g61s", receipt)
            custom = model_pricing.load_custom_rates(state)
            c_cost, c_src = model_pricing.job_cost_usd({"cost_usd": 99.0}, counts, "es1-grape-g61s", custom)
            self.assertEqual(c_src, "custom")
            self.assertAlmostEqual(c_cost, 0.53, places=6)

            model_pricing.update_custom_rate(state, "es1-grape-g61s", None)
            self.assertEqual(model_pricing.load_custom_rates(state), {})

    def test_heterogeneous_subagent_models_are_priced_separately_and_conserve_totals(self):
        reduced = trace.reduce_subtask_usage({
            "agents": {
                "a1": {
                    "name": "explore",
                    "level": 1,
                    "model": "claude-haiku-4-5-20251001",
                    "input_tokens": 500_000,
                    "cache_read_tokens": 400_000,
                    "cache_write_tokens": 0,
                    "output_tokens": 20_000,
                }
            },
            "unreported": 0,
            "pending": 0,
        })
        self.assertIn("models", reduced)
        record = {
            "harness_id": "claude",
            "model": "auto/claude-opus-5-5",
            "status": "done",
            "created_at": iso(NOW - 3600),
            "topic_id": "t-mix",
            "timings": {"backend_requested": NOW - 3600},
            "input_tokens": 1_000_000,
            "cache_read_tokens": 900_000,
            "cache_write_tokens": 0,
            "output_tokens": 40_000,
            "subtask_usage": reduced,
        }
        summary = weekly_usage.summarize([record], NOW, TITLES)
        # Main Opus 5.5: 0.1M*5 + 0.9M*0.5 + 0.04M*25 = 0.5 + 0.45 + 1.0 = $1.95
        # Sub Haiku 4.5: 0.1M*1 + 0.4M*0.1 + 0.02M*5 = 0.1 + 0.04 + 0.1 = $0.24
        # Total = $2.19; total tokens = 1,040,000 + 520,000 = 1,560,000
        self.assertAlmostEqual(summary["cost_usd"], 2.19, places=4)
        by_key = {m["key"]: m for m in summary["models"]}
        self.assertAlmostEqual(by_key["claude-opus-5.5"]["cost_usd"], 1.95, places=4)
        self.assertAlmostEqual(by_key["claude-haiku-4.5"]["cost_usd"], 0.24, places=4)
        self.assertEqual(sum(m["tokens"] for m in summary["models"]), 1_560_000)

        # Feishu card & plain text include model breakdown and estimated cost within CardKit size budget
        card = usage_card(summary)
        self.assertLess(card_cost(card), CARD_COST_BUDGET)
        dumped = json.dumps(card, ensure_ascii=False)
        self.assertIn("估算费用", dumped)
        self.assertIn("各模型", dumped)
        self.assertIn("Claude Opus 5.5", dumped)
        self.assertIn("Claude Haiku 4.5", dumped)
        txt = usage_text(summary)
        self.assertIn("估算费用：≈$2.19", txt)
        self.assertIn("Claude Opus 5.5", txt)

    def test_history_aggregates_models_providers_nested_provider_models_and_daily_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            noon = NOW + 12 * 3600
            write_job(
                state,
                "j1",
                job_id=1,
                harness_id="codex",
                model="maso-cowork/gemini-4-carbon",
                topic_id="t1",
                status="done",
                created_at=iso(noon - 120),
                updated_at=iso(noon - 60),
                input_tokens=1_000_000,
                cache_read_tokens=800_000,
                cache_write_tokens=0,
                output_tokens=50_000,
                measured_output_tokens=50_000,
                generation_seconds=1000.0,
                ttft_seconds=8.0,
                timings={"backend_requested": noon - 120},
            )
            write_job(
                state,
                "j2",
                job_id=2,
                harness_id="maso",
                model="es1-grape-g61s",
                topic_id="t2",
                status="failed",
                created_at=iso(noon - 60),
                updated_at=iso(noon - 30),
                input_tokens=500_000,
                cache_read_tokens=0,
                output_tokens=10_000,
                timings={"backend_requested": noon - 60},
            )
            found = weekly_usage.history(state, noon, TITLES)
            today_span = found["today"]
            self.assertEqual(today_span["days"], 1)
            self.assertEqual(today_span["tasks"], 2)
            self.assertEqual(today_span["stopped"], 1)
            self.assertEqual(today_span["unpriced"], 1)
            self.assertAlmostEqual(today_span["cost_usd"], 1.16, places=4)
            self.assertEqual(today_span["tps"], 50.0)
            self.assertEqual(today_span["ttft_s"], 8.0)
            self.assertEqual([m["key"] for m in today_span["models"]], ["gemini-4-carbon", "es1-grape-g61s"])
            # Both codex maso-cowork/* and native maso harness unify under one MASO Cowork provider
            self.assertEqual([p["title"] for p in today_span["providers"]], ["MASO Cowork"])
            self.assertEqual([m["key"] for m in today_span["providers"][0]["models"]], ["gemini-4-carbon", "es1-grape-g61s"])
            last_detail = found["daily_details"][-1]
            self.assertAlmostEqual(last_detail["cost_usd"], 1.16, places=4)
            self.assertEqual(last_detail["by_provider"]["maso-cowork"]["tasks"], 2)
            self.assertEqual(last_detail["by_provider_model"]["maso-cowork"]["gemini-4-carbon"]["tokens"], 1_050_000)
            self.assertEqual({item["key"] for item in found["pricing_catalog"]}, {"gemini-4-carbon", "es1-grape-g61s"})

    def test_gpt_6_3_astra_identity_builtin_rate_and_usage_rollup(self):
        expected_ident = {"key": "gpt-6.3-astra", "title": "GPT-6.3 Astra", "vendor": "openai"}
        for harness, raw_model in (
            ("codex", "gpt-6.3-astra"),
            ("claude", "auto/gpt-6.3-astra"),
            ("claude", "codex/gpt-6.3-astra"),
            ("codex", "openai/gpt-6.3-astra"),
            ("codex", "gpt-6.3-astra-reasoning-max"),
            ("codex", "gpt-6.3-astra[1m]"),
            ("codex", "gpt-6.3-astra-2026-12-10"),
            ("codex", "gpt63-astra"),
            ("codex", "gpt-6-3-astra"),
            ("codex", "gpt_6_3_astra"),
        ):
            self.assertEqual(model_pricing.model_identity(harness, raw_model), expected_ident, raw_model)

        self.assertEqual(
            model_pricing.builtin_rate("gpt-6.3-astra"),
            {"input": 8.0, "output": 40.0, "cache_read": 0.4, "cache_write": 8.0},
        )
        # Other Astra models keep their existing builtin reference rate unchanged.
        self.assertEqual(
            model_pricing.builtin_rate("gpt-6.2-astra"),
            {"input": 2.5, "output": 10.0, "cache_read": 0.25, "cache_write": 2.5},
        )
        self.assertEqual(
            model_pricing.builtin_rate("gpt-6-astra"),
            {"input": 2.5, "output": 10.0, "cache_read": 0.25, "cache_write": 2.5},
        )

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            noon = NOW + 12 * 3600
            write_job(
                state,
                "j-astra63",
                job_id=11,
                harness_id="codex",
                model="gpt-6.3-astra",
                topic_id="t-astra63",
                status="done",
                created_at=iso(noon - 120),
                updated_at=iso(noon - 60),
                input_tokens=1_000_000,
                cache_read_tokens=800_000,
                cache_write_tokens=0,
                output_tokens=50_000,
                timings={"backend_requested": noon - 120},
            )
            write_job(
                state,
                "j-astra62",
                job_id=12,
                harness_id="codex",
                model="gpt-6.2-astra",
                topic_id="t-astra62",
                status="done",
                created_at=iso(noon - 90),
                updated_at=iso(noon - 30),
                input_tokens=1_000_000,
                cache_read_tokens=800_000,
                cache_write_tokens=0,
                output_tokens=50_000,
                timings={"backend_requested": noon - 90},
            )
            # GPT-6.3 Astra: 0.2M*8 + 0.8M*0.4 + 0.05M*40 = 1.6 + 0.32 + 2.0 = $3.92
            # GPT-6.2 Astra: 0.2M*2.5 + 0.8M*0.25 + 0.05M*10 = 0.5 + 0.2 + 0.5 = $1.20
            # Total: $5.12, tokens: 2,100,000
            found = weekly_usage.history(state, noon, TITLES)
            today_span = found["today"]
            self.assertEqual(today_span["tokens"], 2_100_000)
            self.assertAlmostEqual(today_span["cost_usd"], 5.12, places=4)
            by_key = {m["key"]: m for m in today_span["models"]}
            self.assertAlmostEqual(by_key["gpt-6.3-astra"]["cost_usd"], 3.92, places=4)
            self.assertAlmostEqual(by_key["gpt-6.2-astra"]["cost_usd"], 1.20, places=4)
            self.assertEqual(by_key["gpt-6.3-astra"]["price_source"], "builtin")
            self.assertEqual(by_key["gpt-6.3-astra"]["rate"]["input"], 8.0)

            cat_entry = next(x for x in found["pricing_catalog"] if x["key"] == "gpt-6.3-astra")
            self.assertEqual(cat_entry["source"], "builtin")
            self.assertEqual(cat_entry["builtin_rate"], {"input": 8.0, "output": 40.0, "cache_read": 0.4, "cache_write": 8.0})

            # Weekly summary card & text also reflect the updated GPT-6.3 Astra pricing.
            records = [
                json.loads((state / "jobs" / "j-astra63.json").read_text(encoding="utf-8")),
                json.loads((state / "jobs" / "j-astra62.json").read_text(encoding="utf-8")),
            ]
            summary = weekly_usage.summarize(records, noon, TITLES, state_dir=state)
            self.assertAlmostEqual(summary["cost_usd"], 5.12, places=4)
            self.assertIn("GPT-6.3 Astra", usage_text(summary))
            self.assertIn("≈$5.12", usage_text(summary))

            # Custom override and reset via model_pricing work for gpt-6.3-astra.
            model_pricing.update_custom_rate(
                state,
                "gpt-6.3-astra",
                {"input": 10.0, "output": 50.0, "cache_read": 0.5, "cache_write": 10.0},
            )
            overridden = weekly_usage.history(state, noon, TITLES)
            o_entry = next(x for x in overridden["pricing_catalog"] if x["key"] == "gpt-6.3-astra")
            self.assertEqual(o_entry["source"], "custom")
            self.assertAlmostEqual(o_entry["cost_usd"], 4.90, places=4)
            model_pricing.update_custom_rate(state, "gpt-6.3-astra", None)
            restored = weekly_usage.history(state, noon, TITLES)
            r_entry = next(x for x in restored["pricing_catalog"] if x["key"] == "gpt-6.3-astra")
            self.assertEqual(r_entry["source"], "builtin")
            self.assertAlmostEqual(r_entry["cost_usd"], 3.92, places=4)


class WebPricingSettingsTests(UnifiedCase):
    def test_saving_model_pricing_via_web_settings_triggers_immediate_usage_push(self):
        from covey.app.web_settings import WebSettings

        web = WebSettings(self.app.butler_env)
        with mock.patch.dict(os.environ, {web_sync.ENV: "1"}):
            sync = WebSync(self.app.runtime, self.app.butler_env)
        initial_keys = [i["key"] for i in sync.settings_items("oc_dm", 10.0, True)]
        self.assertEqual(initial_keys, ["settings", "usage"])
        sync.settings_items("oc_dm", 10.5, False)
        self.assertEqual(sync.settings_items("oc_dm", 11.0, False), [])

        msg = web.change(
            {
                "what": "model_pricing",
                "action": "set",
                "model_key": "es1-grape-g61s",
                "rate": {"input": 1.5, "output": 6.0, "cache_read": 0.15, "cache_write": 1.5},
            },
            owner=True,
        )
        self.assertIn("es1-grape-g61s", msg)
        updated_items = sync.settings_items("oc_dm", 12.0, False)
        self.assertEqual([i["key"] for i in updated_items], ["settings", "usage"])
        catalog = updated_items[1]["data"]["history"]["pricing_catalog"]
        entry = next(x for x in catalog if x["key"] == "es1-grape-g61s")
        self.assertEqual(entry["source"], "custom")
        self.assertEqual(entry["rate"]["input"], 1.5)


if __name__ == "__main__":
    unittest.main()
