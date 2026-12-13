"""Tests for per-model health tracking, circuit-breaker cooldowns, retry fast-fail, and automatic failover."""
from __future__ import annotations

import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.world import UnifiedCase

from covey.app import availability, butler, butler_model_choice, project_lead
from covey.backends.agy import bridge as agy_bridge
from covey.backends.codex import turn as codex_turn
from covey.core import model_health, projects
from covey.core.harness import BridgeContext, RunResult
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.state import write_json
from covey.core.trace import task_trace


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


class BackendClassificationAndFastFailTest(unittest.TestCase):
    def test_codex_failure_code_classifies_upstream_messages_and_retry_fallback(self):
        self.assertEqual(codex_turn.codex_failure_code({"message": "503 Service Unavailable"}), "server_fault")
        self.assertEqual(codex_turn.codex_failure_code({"message": "Upstream temporarily unavailable"}), "server_fault")
        self.assertEqual(codex_turn.codex_failure_code({"message": "HTTP 429 too many requests"}), "rate_limited")
        self.assertEqual(codex_turn.codex_failure_code({"message": "User location is not supported for the API use."}), "region_blocked")
        self.assertEqual(codex_turn.codex_failure_code({"message": "opaque error"}, last_retry_code="server_fault"), "server_fault")
        self.assertEqual(codex_turn.codex_failure_code({"message": "opaque error"}), "root_failed")

    def test_agy_classifies_region_blocked_and_skips_startup_retry(self):
        err = "FAILED_PRECONDITION (code 400): User location is not supported for the API use."
        self.assertEqual(agy_bridge.error_code(err), "region_blocked")
        rows = SimpleNamespace(sid=None, result={"error": err}, kinds={})
        adapter = SimpleNamespace(steps=SimpleNamespace(steps={}))
        self.assertFalse(agy_bridge._can_startup_retry(rows, adapter, "failed", "region_blocked", err))

    def test_codex_read_turn_fast_fails_on_pre_progress_retry_loop_and_records_cooldown(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            events = queue.Queue()
            for _ in range(3):
                events.put({
                    "method": "error",
                    "params": {
                        "threadId": "thr-1",
                        "turnId": "turn-1",
                        "willRetry": True,
                        "error": {"message": "503 Service Unavailable"},
                    },
                    "_received_at": time.time(),
                })
            interrupted = []
            rpc = SimpleNamespace(
                events=events,
                thread_id="thr-1",
                turn_id="turn-1",
                request=lambda method, params, timeout=3: interrupted.append((method, params)) or {},
            )
            ctx = SimpleNamespace(state_dir=state, model="maso/argon", timeout=0)
            req = SimpleNamespace(inputs=SimpleNamespace(cancel_event=threading.Event()))
            emitted = []
            status, code, text, native_q, paused_id, finished = codex_turn.read_turn(
                rpc, req, ctx, None, None, None, 0.0,
                lambda k, d, r: emitted.append((k, d)),
                time.monotonic(), None, "",
            )
            self.assertEqual((status, code, finished), ("failed", "server_fault", False))
            self.assertEqual(len(interrupted), 1)
            self.assertEqual(interrupted[0][0], "turn/interrupt")
            cooling, info = model_health.is_cooling_down(state, "codex", "maso/argon")
            self.assertTrue(cooling)
            self.assertEqual(info["error"], "server_fault")


class PreDispatchAndInTurnFailoverTest(UnifiedCase):
    def test_butler_model_choice_falls_back_when_default_model_is_cooling_down(self):
        state = self.ctx.state_dir
        write_json(state / "launch-models" / "codex.json", {
            "updated_at": time.time(),
            "models": {
                "trial/opus": {"display_name": "Opus Trial", "levels": ["high"], "default": "high"},
                "ny/opus": {"display_name": "Opus NY", "levels": ["high"], "default": "high"},
            },
        })
        self.app.apps["codex"].harness.context.options["models_first"] = ("trial/opus", "ny/opus")
        model_health.observe(state, "codex", "trial/opus", status="failed", error="rate_limited")

        from covey.core.butler_settings import TopicDefaults
        chosen = butler_model_choice.resolve(
            self.app.topics, state, "oc_chat",
            TopicDefaults(harness="codex", model="trial/opus", effort="high"),
            args={},
        )
        self.assertIsInstance(chosen, dict)
        self.assertEqual((chosen["harness"], chosen["model"]), ("codex", "ny/opus"))
        self.assertEqual(chosen["fallback_from"]["model"], "trial/opus")
        self.assertEqual(chosen["fallback_from"]["error"], "rate_limited")

    def test_butler_model_choice_probes_and_avoids_unavailable_models_on_start(self):
        state = self.ctx.state_dir
        write_json(state / "launch-models" / "codex.json", {
            "updated_at": time.time(),
            "models": {
                "trial/opus": {"display_name": "Opus Trial", "levels": ["high"], "default": "high"},
                "ny/opus": {"display_name": "Opus NY", "levels": ["high"], "default": "high"},
            },
        })
        self.app.apps["codex"].harness.context.options["models_first"] = ("trial/opus", "ny/opus")
        from covey.core.butler_settings import TopicDefaults
        from covey.app import model_probe

        probed = []
        def fake_probe(topics, st, harness, model, timeout=20):
            probed.append((harness, model))
            if model == "trial/opus":
                model_health.observe(st, harness, model, status="failed", error="quota_exhausted")
                return {"ok": False, "error": "quota_exhausted"}
            model_health.observe(st, harness, model, status="responded")
            return {"ok": True, "error": ""}

        with mock.patch.object(model_probe, "probe_one", side_effect=fake_probe):
            chosen = butler_model_choice.resolve(
                self.app.topics, state, "oc_chat",
                TopicDefaults(harness="codex", model="trial/opus", effort="high"),
                args={"model": "trial/opus"},
                probe=True,
            )
        self.assertIsInstance(chosen, dict)
        self.assertEqual((chosen["harness"], chosen["model"]), ("codex", "ny/opus"))
        self.assertEqual(probed, [("codex", "trial/opus"), ("codex", "ny/opus")])
        self.assertTrue(chosen["fallback_from"]["probed"])

        # When every candidate fails probe, resolve refuses to assign an unavailable model.
        model_health.observe(state, "codex", "ny/opus", status="failed", error="rate_limited")
        with mock.patch.object(model_probe, "probe_one", return_value={"ok": False, "error": "server_fault"}):
            refused = butler_model_choice.resolve(
                self.app.topics, state, "oc_chat",
                TopicDefaults(harness="codex", model="trial/opus", effort="high"),
                args={"harness": "codex"},
                probe=True,
            )
        self.assertIsInstance(refused, str)
        self.assertIn("不可用", refused)

    def test_runs_in_turn_zero_progress_failover_switches_model_and_clears_stale_claims(self):
        codex_app = self.app.apps["codex"]
        state = self.ctx.state_dir
        write_json(state / "launch-models" / "codex.json", {
            "updated_at": time.time(),
            "models": {
                "trial/opus": {"display_name": "Opus Trial", "levels": ["high"], "default": "high"},
                "ny/opus": {"display_name": "Opus NY", "levels": ["high"], "default": "high"},
            },
        })
        ctx = BridgeContext(
            profile="test",
            workspace_name="ws",
            default_workdir=self.work,
            workdir=self.work,
            state_dir=state,
            history_path=state / "topics" / "t1" / "history.jsonl",
            session_path=state / "topics" / "t1" / "codex_session_id",
            sessions_dir=state / "sessions",
            model="trial/opus",
            effort="high",
            timeout=0,
            backend_cmd=["codex"],
            skip_permissions=True,
            options={"harness_id": "codex", "models_first": ("trial/opus", "ny/opus")},
            topic_id="t1",
        )
        job = make_job(
            job_id=77,
            message_id="web-failover-1",
            topic_id="t1",
            chat_id="oc_chat",
            model="trial/opus",
            effort="high",
            tool_trace=task_trace(),
            checkpoint_path=str(state / "checkpoints" / "web-failover-1.json"),
        )
        seen_models = []

        def fake_backend_run(req):
            seen_models.append(req.context.model)
            if len(seen_models) == 1:
                req.observers.session("00000000-0000-0000-0000-000000000001")
                return RunResult(
                    "限流", "00000000-0000-0000-0000-000000000001", True, None,
                    ExecutionOutcome("failed", "rate_limited", cleanup_confirmed=True, protection_confirmed=True),
                )
            sid = "00000000-0000-0000-0000-000000000002"
            req.observers.session(sid)
            reply = VerifiedRootReply("codex", req.inputs.run_id, sid, ("b1",), ("m1",), "成功完成")
            return RunResult(
                "成功完成", sid, False, reply,
                ExecutionOutcome("completed", "", True, True, True, True, reply.fingerprint),
            )

        try:
            with mock.patch.object(codex_app.harness.backend, "run", side_effect=fake_backend_run):
                callbacks = codex_app.runs._callbacks(SimpleNamespace(ctx=ctx, rules_session=False), job, None)
                result = codex_app.runs._run(ctx, job, None, lambda *a: None, callbacks, "hi", "", [])
        finally:
            codex_app.cards.finalize_trace(ctx, job)

        self.assertEqual(seen_models, ["trial/opus", "ny/opus"])
        self.assertFalse(result.is_error)
        self.assertEqual(job.model, "ny/opus")
        # Stale session claim from failed attempt 1 must not pollute attempt 2's claims.
        self.assertEqual(job.native_session_claims, {"00000000-0000-0000-0000-000000000002"})
        cooling, _ = model_health.is_cooling_down(state, "codex", "trial/opus")
        self.assertTrue(cooling)

    def test_butler_snapshot_and_lead_pack_show_unhealthy_models(self):
        state = self.ctx.state_dir
        model_health.observe(state, "codex", "trial/opus", status="failed", error="rate_limited")
        snap = butler.take_snapshot(self.ctx, "oc_chat", "job-1", full=True, save=False)
        self.assertIn("模型可用性", snap)
        self.assertIn("codex:trial/opus", snap)

        rec = {"id": "proj1234", "name": "测试专项", "goal": "测试", "threads": [], "state": projects.ACTIVE}
        pack = project_lead.state_pack(state, rec, "lead-1", full=True, receipts=[])
        self.assertIn("模型可用性", pack)
        self.assertIn("codex:trial/opus", pack)

    def test_health_badges_appear_in_web_catalog_feishu_tiers_and_models_health_tool(self):
        from covey.app import butler_tools, model_probe, web_launch, web_settings
        from covey.core import menu_choice

        state = self.ctx.state_dir
        write_json(state / "launch-models" / "codex.json", {
            "updated_at": time.time(),
            "models": {
                "trial/opus": {"display_name": "Opus Trial", "levels": ["high"], "default": "high"},
                "ny/opus": {"display_name": "Opus NY", "levels": ["high"], "default": "high"},
            },
        })
        model_health.observe(state, "codex", "trial/opus", status="failed", error="rate_limited")
        model_health.observe(state, "codex", "ny/opus", status="responded")

        # Feishu tiers append concise suffix for observed models only.
        from covey.app.launch_models import available_models
        choices = available_models(self.app.topics, self.ctx)
        _, _, models_map = menu_choice.tiers(choices, "codex")
        self.assertIn(" · 冷却 ", models_map["codex:trial/opus"])
        self.assertTrue(models_map["codex:ny/opus"].endswith(" · 可用"))

        # Web catalog keeps clean label and attaches structured health badge.
        env = SimpleNamespace(
            topics=self.app.topics,
            runtime=self.app.runtime,
            state_dir=state,
            profile="test-bot",
            settings=None,
        )
        cat = web_launch.catalog(env, self.ctx, "chat")
        by_key = {item["key"]: item for item in cat["models"]}
        self.assertEqual(by_key["codex:trial/opus"]["label"], "Opus Trial")
        self.assertEqual(by_key["codex:trial/opus"]["health"]["state"], "cooldown")
        self.assertEqual(by_key["codex:ny/opus"]["health"]["state"], "healthy")
        self.assertEqual(by_key["codex:ny/opus"]["health"]["label"], "可用")

        # Butler / Lead models_health tool reads states and supports on-demand probe.
        ans = butler_tools.models_health(env, SimpleNamespace(args={"harness": "codex"}))
        self.assertTrue(ans["ok"])
        self.assertIn("codex:trial/opus", ans["text"])
        self.assertIn("codex:ny/opus", ans["text"])

        def fake_probe(topics, sdir, harness, model, timeout=35):
            row = model_health.observe(sdir, harness, model, status="responded")
            return {"ok": True, "harness": harness, "model": model, "error": "", "elapsed_ms": 800,
                    "badge": model_health.badge_from_state(model_health.evaluate(row))}

        with mock.patch.object(model_probe, "probe_one", side_effect=fake_probe):
            ws = web_settings.WebSettings(env)
            before_stamp = ws.stamps()
            receipt = ws.change_probe_model(self.ctx, {"what": "probe_model", "model": "codex:trial/opus"})
            self.assertIn("可用", receipt)
            after_stamp = ws.stamps()
            self.assertNotEqual(before_stamp, after_stamp)
            self.assertEqual(model_health.badge(state, "codex", "trial/opus")["state"], "healthy")

    def test_model_probe_delegates_to_backend_probe_model_hook(self):
        from covey.app import model_probe

        seen = []

        class CustomBackend:
            def probe_model(self, ctx, model, *, timeout=35):
                seen.append((ctx.options["port"], model, timeout))
                return (True, "") if model == "good" else (False, "rate_limited")

        custom_ctx = SimpleNamespace(options={"port": 19999})
        topics = SimpleNamespace(apps={
            "ext": SimpleNamespace(harness=SimpleNamespace(backend=CustomBackend(), context=custom_ctx)),
        })
        state = self.ctx.state_dir
        ok_res = model_probe.probe_one(topics, state, "ext", "good", timeout=12)
        self.assertTrue(ok_res["ok"])
        self.assertEqual(ok_res["error"], "")
        self.assertEqual(model_health.badge(state, "ext", "good")["state"], "healthy")

        bad_res = model_probe.probe_one(topics, state, "ext", "limited", timeout=12)
        self.assertFalse(bad_res["ok"])
        self.assertEqual(bad_res["error"], "rate_limited")
        self.assertEqual(seen, [(19999, "good", 12), (19999, "limited", 12)])

    def test_region_blocked_cools_entire_backend_and_falls_back_to_healthy_list(self):
        state = self.ctx.state_dir
        now = 1_800_000_000.0
        model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="region_blocked", now=now)
        # Another model on the same backend inherits the active region_blocked cooldown.
        cooling, info = model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=now + 30)
        self.assertTrue(cooling)
        self.assertEqual(info["error"], "region_blocked")
        choices = {
            "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
            "agy:gemini-4-carbon": {"harness": "agy", "model": "gemini-4-carbon"},
            "codex:gpt-6.2-astra": {"harness": "codex", "model": "gpt-6.2-astra"},
            "claude:auto/claude-opus-5-5": {"harness": "claude", "model": "auto/claude-opus-5-5"},
        }
        ordered = model_health.ordered_fallbacks(
            state,
            "agy",
            "gemini-4-neon",
            choices,
            fallback_list=("codex:gpt-6.2-astra", "claude:auto/claude-opus-5-5"),
            now=now + 30,
        )
        self.assertEqual([(h, m) for h, m, _, _ in ordered],
                         [("codex", "gpt-6.2-astra"), ("claude", "auto/claude-opus-5-5")])
        # A newer healthy response on agy clears the backend-wide region block.
        model_health.observe(state, "agy", "gemini-4-neon", status="responded", now=now + 60)
        cooling_after, _ = model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=now + 65)
        self.assertFalse(cooling_after)

    def test_region_blocked_failed_turn_does_not_retry_in_turn(self):
        import dataclasses
        import threading
        from covey.app.runs import Runs
        from covey.core.harness import RunResult
        from covey.core.result import ExecutionOutcome

        calls = []

        class FakeBackend:
            def run(self, request):
                calls.append(request.context.model)
                out = ExecutionOutcome("failed", "region_blocked", cleanup_confirmed=True,
                                       protection_confirmed=True, session_untouched=True)
                return RunResult(out.summary(), None, True, None, out)

        harness = SimpleNamespace(
            spec=SimpleNamespace(name="agy", title="Antigravity"),
            backend=FakeBackend(),
        )
        runtime = SimpleNamespace(log=lambda *a, **k: None)
        runs = Runs(harness, runtime=runtime, interaction=None, forks=None, switch=None,
                    cards=None, questions=None, compaction=None, rewinds=None, record_job_state=None)
        runs._backend_refusal = lambda ctx: None
        runs._same_harness_fallbacks = lambda ctx, tried: [("gemini-4-carbon", {"levels": []})]
        runs._leave_checkpoint_question = lambda ctx, job, result: None
        ctx = dataclasses.replace(self.ctx, model="gemini-4-neon")
        job = SimpleNamespace(
            job_id=99, chat_id="oc_1", topic_id="t_1", message_id="m_1", user_text="hi",
            prompt_text="hi", recovery_context={}, cancel_event=threading.Event(),
            interrupted=False, checkpoint_path=self.ctx.state_dir / "cp.json",
            bridge_run_id="run-99", tool_trace=SimpleNamespace(total=0),
            verified_result_key="", session_touched=False,
        )
        callbacks = SimpleNamespace(session=lambda sid: None, process=lambda p: None, control=lambda c: None, event=lambda *a: None)
        with mock.patch("covey.app.runs.stop_task_leftovers"):
            res = runs._run(ctx, job, None, lambda *a: None, callbacks, "hi", "", ())
        self.assertTrue(res.is_error)
        self.assertEqual(res.outcome.error_code, "region_blocked")
        self.assertEqual(calls, ["gemini-4-neon"])

    def test_authentication_error_cools_entire_agy_backend_and_skips_in_turn_retry(self):
        import dataclasses
        from covey.app.runs import Runs

        state = self.ctx.state_dir
        now = 1_800_000_000.0
        model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="authentication_error", now=now)
        # Another agy model inherits the 1800s backend-wide authentication_error cooldown.
        cooling, info = model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=now + 30)
        self.assertTrue(cooling)
        self.assertEqual(info["error"], "authentication_error")
        self.assertGreater(info["cooldown_remaining"], 1700)
        choices = {
            "agy:gemini-4-neon": {"harness": "agy", "model": "gemini-4-neon"},
            "agy:gemini-4-carbon": {"harness": "agy", "model": "gemini-4-carbon"},
            "codex:gpt-6.3-astra": {"harness": "codex", "model": "gpt-6.3-astra"},
            "claude:auto/claude-opus-5-5": {"harness": "claude", "model": "auto/claude-opus-5-5"},
        }
        ordered = model_health.ordered_fallbacks(
            state, "agy", "gemini-4-neon", choices,
            fallback_list=("codex:gpt-6.3-astra", "claude:auto/claude-opus-5-5"),
            now=now + 30,
        )
        self.assertEqual([(h, m) for h, m, _, _ in ordered],
                         [("codex", "gpt-6.3-astra"), ("claude", "auto/claude-opus-5-5")])

        # After re-login succeeds on any agy model, backend-wide cooldown clears immediately.
        model_health.observe(state, "agy", "gemini-4-neon", status="responded", now=now + 60)
        self.assertFalse(model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=now + 65)[0])

        # In-turn failover does not waste another call on a sibling agy model after authentication_error.
        calls = []

        class FakeAuthFailBackend:
            def run(self, request):
                calls.append(request.context.model)
                out = ExecutionOutcome("failed", "authentication_error", cleanup_confirmed=True,
                                       protection_confirmed=True, session_untouched=True)
                return RunResult(out.summary(), None, True, None, out)

        harness = SimpleNamespace(spec=SimpleNamespace(name="agy", title="Antigravity"), backend=FakeAuthFailBackend())
        runtime = SimpleNamespace(log=lambda *a, **k: None)
        runs = Runs(harness, runtime=runtime, interaction=None, forks=None, switch=None,
                    cards=None, questions=None, compaction=None, rewinds=None, record_job_state=None)
        runs._backend_refusal = lambda ctx: None
        runs._same_harness_fallbacks = lambda ctx, tried: [("gemini-4-carbon", {"levels": []})]
        runs._leave_checkpoint_question = lambda ctx, job, result: None
        ctx = dataclasses.replace(self.ctx, model="gemini-4-neon")
        job = SimpleNamespace(
            job_id=100, chat_id="oc_1", topic_id="t_1", message_id="m_1", user_text="hi",
            prompt_text="hi", recovery_context={}, cancel_event=threading.Event(),
            interrupted=False, checkpoint_path=self.ctx.state_dir / "cp.json",
            bridge_run_id="run-100", tool_trace=SimpleNamespace(total=0),
            verified_result_key="", session_touched=False,
        )
        callbacks = SimpleNamespace(session=lambda sid: None, process=lambda p: None, control=lambda c: None, event=lambda *a: None)
        with mock.patch("covey.app.runs.stop_task_leftovers"):
            res = runs._run(ctx, job, None, lambda *a: None, callbacks, "hi", "", ())
        self.assertTrue(res.is_error)
        self.assertEqual(res.outcome.error_code, "authentication_error")
        self.assertEqual(calls, ["gemini-4-neon"])

    def test_authentication_cooldown_thaws_when_sibling_recovers_but_quota_does_not(self):
        state = self.ctx.state_dir
        now = 1_700_000_000.0
        # authentication_error on neon cools both neon and sibling carbon.
        model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="authentication_error", now=now)
        self.assertTrue(model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=now + 5)[0])
        self.assertTrue(model_health.is_cooling_down(state, "agy", "gemini-4-carbon", now=now + 5)[0])
        # After re-login, sibling carbon responds -> neon's backend-wide auth cooldown immediately thaws.
        model_health.observe(state, "agy", "gemini-4-carbon", status="responded", now=now + 10)
        neon_state = model_health.model_state(state, "agy", "gemini-4-neon", now=now + 15)
        self.assertEqual(neon_state["health_state"], "half_open")
        self.assertEqual(neon_state["cooldown_remaining"], 0)
        self.assertFalse(model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=now + 15)[0])

        # Guardrail: quota_exhausted is NOT a backend-wide error and must never be thawed by a sibling recovery.
        model_health.observe(state, "agy", "gemini-4-neon", status="failed", error="quota_exhausted", now=now + 20)
        self.assertTrue(model_health.is_cooling_down(state, "agy", "gemini-4-neon", now=now + 25)[0])
        model_health.observe(state, "agy", "gemini-4-carbon", status="responded", now=now + 30)
        still_cooled = model_health.model_state(state, "agy", "gemini-4-neon", now=now + 35)
        self.assertEqual(still_cooled["health_state"], "cooldown")
        self.assertGreater(still_cooled["cooldown_remaining"], 0)
        self.assertEqual(still_cooled["error"], "quota_exhausted")


if __name__ == "__main__":
    unittest.main()
