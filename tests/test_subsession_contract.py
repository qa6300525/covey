"""Tests for the unified SubSession contract (core/subsession.py) and shared dispatch layer (app/council_shared.py)."""
from __future__ import annotations

from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from covey.app import collab_channel, council_shared, invited_subagents, model_council
from covey.core import collab, subsession, turn_source
from covey.core.harness import BridgeContext, CONSULT, READ, TOOL_LIMIT


class SubSessionContractTest(unittest.TestCase):
    def test_boundaries_and_permission_policies_enforce_invariants(self) -> None:
        council_pol = subsession.permission_for(subsession.KIND_COUNCIL)
        self.assertEqual(council_pol.boundary, subsession.READONLY)
        self.assertEqual(council_pol.tool_limit, READ)
        self.assertFalse(council_pol.allow_questions)

        collab_pol = subsession.permission_for(subsession.KIND_COLLAB_ASK)
        self.assertEqual(collab_pol.boundary, subsession.READONLY)
        self.assertEqual(collab_pol.tool_limit, CONSULT)
        self.assertEqual(collab_channel.POLICY, collab_pol)
        self.assertFalse(collab_pol.allow_questions)

        invited_pol = subsession.permission_for(subsession.KIND_INVITED)
        self.assertEqual(invited_pol.boundary, subsession.WORKTREE)
        self.assertEqual(invited_pol.tool_limit, "")
        self.assertFalse(invited_pol.allow_questions)

        # Invalid boundary / tool_limit combinations fail fast.
        with self.assertRaises(ValueError):
            subsession.PermissionPolicy(boundary="invalid")
        with self.assertRaises(ValueError):
            subsession.PermissionPolicy(boundary=subsession.READONLY, tool_limit="")
        with self.assertRaises(ValueError):
            subsession.permission_for(subsession.KIND_COUNCIL, boundary=subsession.WORKTREE)
        with self.assertRaises(ValueError):
            subsession.permission_for("unknown")

    def test_build_options_scrubs_parent_leaks_and_enforces_boundary_per_harness(self) -> None:
        parent_opts = {
            TOOL_LIMIT: "lead",
            "mcp_config": "/tmp/bridge-tools.json",
            "fork_session": "s-parent",
            "fork_at": "u-parent",
            "resume_at": "r-parent",
            "council_read_only": True,
            "maso_port": 9999,
            "custom_flag": "kept",
        }

        # Worktree boundary scrubs parent leaks without injecting READ/CONSULT.
        wt_opts = subsession.build_options(parent_opts, subsession.permission_for(subsession.KIND_INVITED), "claude")
        self.assertNotIn(TOOL_LIMIT, wt_opts)
        self.assertNotIn("mcp_config", wt_opts)
        self.assertNotIn("fork_session", wt_opts)
        self.assertEqual(wt_opts["custom_flag"], "kept")

        # Readonly council enforces per-harness read-only flags.
        council_pol = subsession.permission_for(subsession.KIND_COUNCIL)
        self.assertEqual(
            subsession.build_options(parent_opts, council_pol, "maso"),
            {"maso_port": 9999, TOOL_LIMIT: READ},
        )
        codex_opts = subsession.build_options(parent_opts, council_pol, "codex")
        self.assertEqual(codex_opts[TOOL_LIMIT], READ)
        self.assertEqual(codex_opts["sandbox"], "read-only")
        self.assertNotIn("mcp_config", codex_opts)

        agy_opts = subsession.build_options(parent_opts, council_pol, "agy")
        self.assertEqual(agy_opts[TOOL_LIMIT], READ)
        self.assertTrue(agy_opts["council_read_only"])

        # Readonly consult cannot be downgraded by extra options.
        consult_pol = subsession.permission_for(subsession.KIND_COLLAB_ASK)
        consult_opts = subsession.build_options(
            parent_opts,
            consult_pol,
            "claude",
            extra={"fork_session": "s-helper", TOOL_LIMIT: ""},
        )
        self.assertEqual(consult_opts[TOOL_LIMIT], CONSULT)
        self.assertEqual(consult_opts["fork_session"], "s-helper")

    def test_budget_limits_and_timeout_helpers(self) -> None:
        budget = subsession.BudgetLimits(timeout_seconds=900, wrap_up_lead_seconds=120, max_concurrency=6)
        self.assertEqual(subsession.effective_timeout(0, budget), 900)
        self.assertEqual(subsession.effective_timeout(300, budget), 900)
        self.assertEqual(subsession.effective_timeout(1200, budget), 1200)
        self.assertEqual(subsession.wrap_up_delay(900, budget), 780)
        self.assertEqual(subsession.wrap_up_delay(100, budget), 0)

        cb = subsession.collab_budget()
        self.assertEqual(cb.queue_timeout_seconds, collab.QUEUE_SECONDS)
        self.assertEqual(cb.window_seconds, collab.WINDOW_SECONDS)
        self.assertEqual(cb.max_retries, collab.RETRIES)
        self.assertEqual(cb.max_concurrency, collab.HELPERS_NAMED)
        self.assertEqual(subsession.collab_budget(topic_ask=True).window_seconds, collab.TOPIC_WINDOW_SECONDS)

    def test_delivery_ownership_and_turn_source_invariants(self) -> None:
        ask_owner = subsession.DeliveryOwnership(
            owner_topic="t-integrator",
            chat_id="oc_1",
            turn_source_kind=turn_source.ASK,
            direct_delivery=False,
            asserted_by=turn_source.PARTY_OWNER,
            origin_message_id="om_root",
            collab_id="c123",
            ask_id="a1",
        )
        ask_ts = subsession.make_turn_source(ask_owner)
        self.assertEqual(ask_ts["kind"], turn_source.ASK)
        self.assertEqual(ask_ts["origin"]["message_id"], "om_root")
        self.assertFalse(turn_source.behavior({"turn_source": ask_ts}).own_delivery)
        self.assertTrue(turn_source.behavior({"turn_source": ask_ts}).read_only)

        synth_owner = subsession.DeliveryOwnership(
            owner_topic="t-host",
            chat_id="oc_1",
            turn_source_kind=turn_source.COUNCIL_SYNTH,
            direct_delivery=True,
            asserted_by=turn_source.PARTY_BRIDGE,
        )
        synth_ts = subsession.make_turn_source(synth_owner)
        self.assertEqual(synth_ts["kind"], turn_source.COUNCIL_SYNTH)
        self.assertTrue(turn_source.behavior({"turn_source": synth_ts}).own_delivery)

        # Claiming direct_delivery=True for collab_ask violates single-owner invariant.
        with self.assertRaises(ValueError):
            subsession.make_turn_source(
                subsession.DeliveryOwnership(
                    owner_topic="t-1",
                    turn_source_kind=turn_source.ASK,
                    direct_delivery=True,
                )
            )
        # Non-subsession turn_source kinds cannot be forged through DeliveryOwnership.
        with self.assertRaises(ValueError):
            subsession.DeliveryOwnership(owner_topic="t-1", turn_source_kind=turn_source.HANDOVER)

    def test_stop_signal_and_error_normalization_shared_across_entries(self) -> None:
        self.assertIs(model_council._StopSignal, subsession.StopSignal)
        self.assertEqual(invited_subagents.END_REASONS, subsession.RETRYABLE_END_REASONS)
        self.assertIs(council_shared._ERROR_ZH, subsession.ERROR_ZH)

        sig = subsession.StopSignal()
        subsession.trigger_stop(sig, "decide")
        self.assertTrue(sig.is_set())
        self.assertEqual(subsession.stop_reason(sig), "decide")

        plain = threading.Event()
        subsession.trigger_stop(plain, "stop")
        self.assertTrue(plain.is_set())
        self.assertEqual(subsession.stop_reason(plain), "")

        self.assertEqual(subsession.normalize_end_reason("background_timeout"), "timeout")
        self.assertEqual(subsession.normalize_end_reason("unknown_err", "timed_out"), "timeout")
        self.assertEqual(subsession.normalize_end_reason("rate_limited"), "rate_limited")
        self.assertEqual(subsession.normalize_end_reason("weird"), "error")
        self.assertEqual(invited_subagents.end_reason("settle_timeout"), "timeout")

        self.assertEqual(council_shared.human_error("timeout"), "响应超时已跳过")
        self.assertEqual(council_shared.human_error("error", "详细原因"), "详细原因")
        self.assertEqual(subsession.normalize_stop_source("web"), "web")
        self.assertEqual(subsession.normalize_stop_source("guard"), "guard")
        self.assertEqual(subsession.normalize_stop_source("unexpected"), "card")
        self.assertEqual(subsession.health_observation(True), (True, False))
        self.assertEqual(subsession.health_observation(False, "rate_limited"), (True, True))
        self.assertEqual(subsession.health_observation(False, "bad_output"), (False, False))


class SharedDispatchHelperTest(unittest.TestCase):
    def test_prepare_subsession_context_and_question_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True)
            base_ctx = BridgeContext(
                profile=None,
                workspace_name="covey",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=state / "history.jsonl",
                session_path=state / "session_id",
                sessions_dir=state / "sessions",
                model="base-model",
                effort="high",
                timeout=300,
                backend_cmd=["codex"],
                skip_permissions=True,
                options={"mcp_config": "/tmp/mcp.json", "fork_session": "s-old"},
                topic_id="parent-topic",
                reply_to_message_id="om_parent",
                device="gpu1",
                remote_workdir="/remote",
            )
            backend = SimpleNamespace(normalize_model_settings=lambda _ctx, m, e: (m + "-norm", e or "low"))
            spec = subsession.SubSessionSpec(
                session_key="council-mc1-1",
                kind=subsession.KIND_COUNCIL,
                harness="codex",
                model="gpt-x",
                effort="",
                workdir=workdir,
                run_dir=state / "subagents" / "runs" / "council-mc1-1",
                permission=subsession.permission_for(subsession.KIND_COUNCIL),
                budget=subsession.BudgetLimits(timeout_seconds=180),
                ownership=subsession.DeliveryOwnership(owner_topic="parent-topic"),
            )
            sub_ctx, norm_model, norm_effort = council_shared.prepare_subsession_context(base_ctx, backend, state, spec)
            self.assertEqual((norm_model, norm_effort), ("gpt-x-norm", "low"))
            self.assertEqual(sub_ctx.options[TOOL_LIMIT], READ)
            self.assertEqual(sub_ctx.options["sandbox"], "read-only")
            self.assertNotIn("mcp_config", sub_ctx.options)
            self.assertEqual((sub_ctx.topic_id, sub_ctx.reply_to_message_id, sub_ctx.device, sub_ctx.remote_workdir), ("", "", "", ""))
            self.assertTrue((state / "subagents" / "runs" / "council-mc1-1").is_dir())

            rejected: list[tuple[str, str]] = []
            ctrl = SimpleNamespace(reject_question=lambda rid, note: rejected.append((rid, note)), close=mock.Mock())
            self.assertTrue(
                council_shared.reject_subsession_question({"request_id": "q-1"}, ctrl, None, spec.permission)
            )
            self.assertEqual(rejected, [("q-1", subsession.COUNCIL_QUESTION_REFUSAL)])
            council_shared.close_subsession_control(ctrl, "test")
            ctrl.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
