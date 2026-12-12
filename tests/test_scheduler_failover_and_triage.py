"""Behavior tests for scheduler backup model failover and upstream error triage.

Covers:
1. Optional backup scheduler model settings (default off, stored in main-thread.json, no new env toggles).
2. Multi-subpool matching preventing false failover of healthy pools (AGY gemini vs 3p, Claude multi-subpool,
   external prefixed provider vs own login, same-pool backup refusal).
3. Automatic scheduler failover (butler and project lead) on quota exhaustion or sustained rate limiting,
   immediate re-enqueue on backup, lead limit_wait exemption, pinned lead preservation, one-click restore,
   and strict non-switching for ordinary working topics and project member topics.
4. Remaining cooldown/recovery duration visibility across failure/quota surfaces.
5. Claude mid-stream drop bounded JSONL tail inspection (<=128 KB / <=64 lines, never crossing turns)
   short-circuiting implicit safety-filter drops (PROHIBITED_CONTENT / SAFETY).
6. Proxy-drift region-400 single silent 2.5s fast retry without session_guard conflicts.
7. AGY transient model-mapping loss auto-retry vs deterministic effort mismatch failure.
8. Unresumable native session automatic summary relay reopening with zero session_guard conflict.
"""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import make_job
from support.butler import switch_on
from support.world import UnifiedCase
from covey.core.harness import HarnessCapabilities, RunResult
from covey.app import butler_harness
from covey.app.panels import quota_notice
from covey.app.project import lead_harness, project_loop
from covey.app.turns import auto_retry, quota_failure
from covey.app.turns import scheduler_failover as turn_failover
from covey.app.turns import worker as turn_worker
from covey.backends.agy import errors as agy_errors
from covey.backends.agy import runtime as agy_runtime
from covey.backends.agy.runtime import run_stream as agy_run_stream
from covey.backends.claude import policy as claude_policy
from covey.core import butler as butler_contract
from covey.core import butler_settings, failure, gateways, limit_reset, model_policy, projects, quota, quota_hold
from covey.core import scheduler_failover as core_failover
from covey.core.history_storage import append_history
from covey.core.jobs import upsert_job_record
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.app.turns.sessions import claim_native_session
from covey.core.state import write_json
from covey.core.topics import load_topic, topic_file
from covey.core.trace import ToolTrace


class LimitResetAndCooldownTests(unittest.TestCase):
    def test_remaining_words_and_cooldown_formatting(self):
        now = 1_795_600_000.0
        self.assertEqual(limit_reset.remaining_words(now - 5, now), "")
        self.assertEqual(limit_reset.remaining_words(now + 25, now), "约 1 分钟")
        self.assertEqual(limit_reset.remaining_words(now + 18 * 60, now), "约 18 分钟")
        self.assertEqual(limit_reset.remaining_words(now + 2 * 3600 + 15 * 60, now), "约 2 小时 15 分")
        self.assertEqual(limit_reset.remaining_words(now + 27 * 3600, now), "约 1 天 3 小时")
        cw = limit_reset.cooldown_words(now + 18 * 60, now)
        self.assertIn("剩约 18 分钟", cw)
        self.assertIn("恢复", cw)

    def test_failure_and_quota_surfaces_expose_remaining_cooldown(self):
        now = time.time()
        reset_at = now + 28 * 60
        rec = {
            "status": "failed",
            "failure_code": "rate_limited",
            "auto_retry_state": "pending",
            "auto_retry_at": reset_at,
            "auto_retry_attempt": 1,
            "auto_retry_total": 1,
        }
        view = failure.failure_view(rec, now=now)
        self.assertIn("约 28 分钟后", view["title"])

        qrec = {
            "status": "failed",
            "failure_code": "quota_exhausted",
            "limit": {"reset_at": reset_at},
        }
        qview = failure.failure_view(qrec, now=now)
        self.assertIn("还剩约 28 分钟", qview["title"])

        agy_ctx = SimpleNamespace(model="gemini-3.1-pro")
        agy_words = agy_errors.failure_words(agy_ctx, "quota_exhausted", "", reset_at, now)
        self.assertIn("还剩约 28 分钟", agy_words)

        gw = SimpleNamespace(name="mygw", display="MyGW", prefix="mygw/")
        with mock.patch.object(gateways, "quota_share", return_value=gateways.QuotaShare()):
            hold_words = quota_hold.failure_words(gw, {"reset_at": reset_at}, now=now, catalog={})
        self.assertIn("距离恢复还剩约 28 分钟", hold_words)

        notice = quota_notice.facts({
            "at": now,
            "sources": [{"id": "gw", "title": "Claude 网关", "dry": True, "next_available_at": reset_at}],
        })["dry"]["gw"]
        self.assertIn("还剩约 28 分钟", notice)

    def test_region_400_and_session_unresumable_classifiers(self):
        self.assertTrue(limit_reset.is_region_400("HTTP 400: User location is not supported for the API use"))
        self.assertTrue(limit_reset.is_region_400("API Error: 400 unsupported_country_region_territory"))
        self.assertFalse(limit_reset.is_region_400("HTTP 403 Forbidden: region blocked"))
        self.assertFalse(limit_reset.is_region_400("HTTP 400: invalid parameter temperature"))

        self.assertTrue(limit_reset.is_session_unresumable("No conversation found with session ID: 1234"))
        self.assertTrue(limit_reset.is_session_unresumable("Error: Session not found for resume"))
        self.assertFalse(limit_reset.is_session_unresumable("HTTP 500 internal server error"))
        # Auth/login session errors and AGY transient model-map misses must never seal native sessions.
        self.assertFalse(limit_reset.is_session_unresumable("Error: Your session has expired, please sign in again"))
        self.assertFalse(limit_reset.is_session_unresumable("Invalid session token"))
        self.assertFalse(limit_reset.is_session_unresumable("HTTP 401: invalid session"))
        self.assertFalse(limit_reset.is_session_unresumable("unknown model key MODEL_PLACEHOLDER_M535: model not found"))


class MultiSubpoolAndFailoverDecisionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_backup_settings_default_off_and_roundtrip(self):
        loaded = butler_settings.load(self.state)
        self.assertEqual(loaded.fallback, butler_settings.FallbackChoice())
        self.assertNotIn("fallback", butler_settings.to_json(loaded))

        updated = butler_settings.update(
            self.state,
            fallback=butler_settings.FallbackChoice(harness="codex", model="gpt-5.4", effort="high"),
        )
        self.assertEqual(updated.fallback.harness, "codex")
        self.assertEqual(updated.fallback.model, "gpt-5.4")
        self.assertEqual(updated.fallback.effort, "high")
        reloaded = butler_settings.load(self.state)
        self.assertEqual(reloaded.fallback, updated.fallback)

    def test_agy_subpool_mismatch_blocks_false_failover(self):
        backup = {"harness": "codex", "model": "gpt-5.4", "effort": "high"}
        # Active model is AGY 3p (claude-opus), failure names gemini subpool -> MUST NOT switch.
        rec = {
            "backend": "agy",
            "model": "claude-opus-4-6-thinking",
            "failure_code": "quota_exhausted",
            "limit": {"group": "gemini"},
            "failure_detail": "gemini quota reached",
        }
        ok, why = core_failover.should_failover(self.state, "agy", "claude-opus-4-6-thinking", rec, backup)
        self.assertFalse(ok)
        self.assertIn("group_mismatch", why)

        # Even without limit.group, error text mentioning only gemini while active is 3p must not switch.
        rec_text = {
            "backend": "agy",
            "model": "claude-opus-4-6-thinking",
            "failure_code": "quota_exhausted",
            "failure_detail": "Gemini Pro model pool exhausted",
        }
        ok2, why2 = core_failover.should_failover(self.state, "agy", "claude-opus-4-6-thinking", rec_text, backup)
        self.assertFalse(ok2)
        self.assertEqual(why2, "error_names_gemini_not_3p")

        # Matching 3p failure DOES trigger immediate failover on quota_exhausted.
        rec_match = {
            "backend": "agy",
            "model": "claude-opus-4-6-thinking",
            "failure_code": "quota_exhausted",
            "limit": {"group": "3p"},
        }
        ok3, why3 = core_failover.should_failover(self.state, "agy", "claude-opus-4-6-thinking", rec_match, backup)
        self.assertTrue(ok3, why3)

        # Persisted agy-accounts/state.json `groups` map overrides fallback regex heuristics.
        agy_state = self.state / "agy-accounts" / "state.json"
        agy_state.parent.mkdir(parents=True, exist_ok=True)
        agy_state.write_text(json.dumps({"groups": {"custom-lab-x": "3p"}}), encoding="utf-8")
        ident = core_failover.pool_identity(self.state, "agy", "custom-lab-x")
        self.assertEqual(ident["key"], "agy:3p")
        ok4, why4 = core_failover.should_failover(
            self.state,
            "agy",
            "custom-lab-x",
            {"backend": "agy", "model": "custom-lab-x", "failure_code": "quota_exhausted", "limit": {"group": "gemini"}},
            backup,
        )
        self.assertFalse(ok4)
        self.assertIn("group_mismatch", why4)

    def test_claude_multi_subpool_healthy_active_subpool_prevents_false_failover(self):
        now = 1_795_600_000.0
        snap = {
            "pooled": False,
            "accounts": [
                {"alias": "claude-opus-4-6", "state": quota.OK},
                {"alias": "claude-sonnet-4-6", "state": quota.SPENT, "available_at": now + 3600},
            ],
        }
        backup = {"harness": "codex", "model": "gpt-5.4", "effort": "high"}
        rec = {"backend": "claude", "model": "claude-opus-4-6", "failure_code": "quota_exhausted"}
        ok, why = core_failover.should_failover(
            self.state, "claude", "claude-opus-4-6", rec, backup, claude_snapshot=snap, now=now,
        )
        self.assertFalse(ok)
        self.assertEqual(why, "active_subpool_healthy")

        # When the active subpool itself IS spent, failover proceeds.
        rec_sonnet = {"backend": "claude", "model": "claude-sonnet-4-6", "failure_code": "quota_exhausted"}
        ok2, why2 = core_failover.should_failover(
            self.state, "claude", "claude-sonnet-4-6", rec_sonnet, backup, claude_snapshot=snap, now=now,
        )
        self.assertTrue(ok2, why2)

    def test_same_pool_backup_is_refused(self):
        # AGY gemini primary + AGY gemini backup share the same subpool -> refuse pointless switch.
        backup = {"harness": "agy", "model": "gemini-3.1-flash", "effort": "high"}
        rec = {"backend": "agy", "model": "gemini-3.1-pro", "failure_code": "quota_exhausted", "limit": {"group": "gemini"}}
        ok, why = core_failover.should_failover(self.state, "agy", "gemini-3.1-pro", rec, backup)
        self.assertFalse(ok)
        self.assertEqual(why, "same_pool_backup")

        # Claude own-login Opus -> Opus is refused as same pool, whereas Opus -> Sonnet is allowed.
        opus_rec = {"backend": "claude", "model": "claude-opus-4-6", "failure_code": "quota_exhausted"}
        ok_same, why_same = core_failover.should_failover(
            self.state, "claude", "claude-opus-4-6", opus_rec,
            {"harness": "claude", "model": "claude-opus-4-6", "effort": "medium"},
        )
        self.assertEqual((ok_same, why_same), (False, "same_pool_backup"))
        ok_sonnet, why_sonnet = core_failover.should_failover(
            self.state, "claude", "claude-opus-4-6", opus_rec,
            {"harness": "claude", "model": "claude-sonnet-4-6", "effort": "high"},
        )
        self.assertEqual((ok_sonnet, why_sonnet), (True, "quota_exhausted"))

    def test_plugin_pools_sibling_models_and_pooled_healthy_accounts(self):
        now = 1_795_600_000.0
        # Real parse_plugin_payload multi-pool snapshot stores subpools on top-level `pools`.
        plugin_snap = quota.parse_plugin_payload({"pools": [
            {"id": "opus", "label": "opus", "windows": [{"used": 1.0, "resets_at": now + 3600}]},
            {"id": "sonnet", "label": "sonnet", "windows": [{"used": 0.1}]},
        ]}, now=now)
        sub_opus = core_failover.subpool_health(plugin_snap, "claude-opus-4-6", now)
        self.assertIsNotNone(sub_opus)
        self.assertEqual((sub_opus["matched"], sub_opus["usable"], sub_opus["total"]), (True, 0, 1))
        sub_sonnet = core_failover.subpool_health(plugin_snap, "claude-sonnet-4-6", now)
        self.assertEqual((sub_sonnet["matched"], sub_sonnet["usable"], sub_sonnet["other_spent"]), (True, 1, True))

        # Sibling versioned models must not false-match via substring (claude-opus-4 vs claude-opus-4-6).
        sibling_snap = {"pooled": False, "accounts": [
            {"alias": "claude-opus-4", "state": quota.SPENT, "available_at": now + 3600},
            {"alias": "claude-opus-4-6", "state": quota.OK},
        ]}
        sub_v4 = core_failover.subpool_health(sibling_snap, "claude-opus-4", now)
        self.assertEqual((sub_v4["matched"], sub_v4["usable"], sub_v4["total"]), (True, 0, 1))
        ok_v4, why_v4 = core_failover.should_failover(
            self.state, "claude", "claude-opus-4",
            {"backend": "claude", "model": "claude-opus-4", "failure_code": "quota_exhausted"},
            {"harness": "codex", "model": "gpt-5.4", "effort": "high"},
            claude_snapshot=sibling_snap, now=now,
        )
        self.assertEqual((ok_v4, why_v4), (True, "quota_exhausted"))

        # Multi-account pooled Claude gateway with healthy accounts vetoes a single long 429 failover.
        pooled_snap = {"accounts": [
            {"alias": "acct-a", "state": quota.OK},
            {"alias": "acct-b", "state": quota.OK},
            {"alias": "acct-c", "state": quota.COOLING, "available_at": now + 300},
        ]}
        rec_429 = {"key": "j1", "backend": "claude", "model": "claude-opus-4-6", "failure_code": "rate_limited",
                   "limit": {"reset_at": now + 300}}
        ok_pool, why_pool = core_failover.should_failover(
            self.state, "claude", "claude-opus-4-6", rec_429,
            {"harness": "codex", "model": "gpt-5.4", "effort": "high"},
            claude_snapshot=pooled_snap, now=now,
        )
        self.assertEqual((ok_pool, why_pool), (False, "active_subpool_healthy"))

    def test_sustained_rate_limit_threshold_and_clear_streak(self):
        now = 1_795_600_000.0
        backup = {"harness": "codex", "model": "gpt-5.4", "effort": "high"}
        first = {"key": "job-1", "backend": "claude", "model": "claude-opus-4-6", "failure_code": "rate_limited"}
        ok1, why1 = core_failover.should_failover(self.state, "claude", "claude-opus-4-6", first, backup, now=now)
        self.assertFalse(ok1)
        self.assertEqual(why1, "transient_rate_limit")

        # Second hit within window is sustained -> triggers failover.
        second = {"key": "job-2", "backend": "claude", "model": "claude-opus-4-6", "failure_code": "rate_limited"}
        ok2, why2 = core_failover.should_failover(self.state, "claude", "claude-opus-4-6", second, backup, now=now + 30)
        self.assertTrue(ok2, why2)

        # Single hit with a long reset window (>= 120s) is immediately considered sustained.
        core_failover.clear_streak(self.state, "claude", "claude-opus-4-6")
        long_rl = {
            "key": "job-3",
            "backend": "claude",
            "model": "claude-opus-4-6",
            "failure_code": "rate_limited",
            "limit": {"reset_at": now + 600},
        }
        ok3, why3 = core_failover.should_failover(self.state, "claude", "claude-opus-4-6", long_rl, backup, now=now)
        self.assertTrue(ok3, why3)

    def test_quota_failure_refine_respects_active_subpool_and_exposes_remaining(self):
        now = 1_795_600_000.0
        snap = {
            "pooled": False,
            "accounts": [
                {"alias": "claude-opus-4-6", "state": quota.OK},
                {"alias": "claude-sonnet-4-6", "state": quota.SPENT, "available_at": now + 1800},
            ],
        }
        ctx_ok = SimpleNamespace(state_dir=self.state, model="claude-opus-4-6", options={})
        ctx_spent = SimpleNamespace(state_dir=self.state, model="claude-sonnet-4-6", options={})
        rate_res = RunResult(
            "rate limit",
            None,
            True,
            outcome=ExecutionOutcome("failed", "rate_limited", False, True, True, False, ""),
        )
        with mock.patch.object(quota_failure, "own_login", return_value=True), \
                mock.patch.object(quota_failure, "snapshot", return_value=snap), \
                mock.patch.object(quota_failure.quota_sources, "enabled", return_value=True):
            r_ok = quota_failure.refine("claude", ctx_ok, rate_res, now=now)
            self.assertEqual(r_ok.outcome.error_code, "rate_limited")  # Active opus subpool is healthy; must not mark exhausted.
            r_spent = quota_failure.refine("claude", ctx_spent, rate_res, now=now)
            self.assertEqual(r_spent.outcome.error_code, "quota_exhausted")
            self.assertIn("还剩约 30 分钟", r_spent.failure_detail)

        # Unmatched model on a pooled:False snapshot whose accounts are all spent still falls back to whole-pool exhaustion.
        all_spent = {
            "pooled": False,
            "accounts": [
                {"alias": "claude-opus-4-6", "state": quota.SPENT, "available_at": now + 1800},
                {"alias": "claude-sonnet-4-6", "state": quota.SPENT, "available_at": now + 1800},
            ],
        }
        ctx_empty = SimpleNamespace(state_dir=self.state, model="", options={})
        with mock.patch.object(quota_failure, "own_login", return_value=True), \
                mock.patch.object(quota_failure, "snapshot", return_value=all_spent), \
                mock.patch.object(quota_failure.quota_sources, "enabled", return_value=True):
            r_all = quota_failure.refine("claude", ctx_empty, rate_res, now=now)
            self.assertEqual(r_all.outcome.error_code, "quota_exhausted")
            self.assertIn("还剩约 30 分钟", r_all.failure_detail)


class SchedulerFailoverOrchestrationTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        switch_on(self)
        self.app.runtime.access.remember_owner_chat("oc_dm")
        self.claude_app = self.app.apps["claude"]
        self.codex_app = self.app.apps["codex"]
        self.apps = {"claude": self.claude_app, "codex": self.codex_app}
        self.gateway = SimpleNamespace(runtime=self.app.runtime, apps=self.apps, web_sync=None)
        butler_settings.update(
            self.ctx.state_dir,
            harness="claude",
            model="claude-opus-4-6",
            effort="high",
            fallback=butler_settings.FallbackChoice(harness="codex", model="gpt-5.4", effort="high"),
        )

    def _seed_topic(self, topic_id: str, chat_id: str, extra: dict | None = None) -> Path:
        path = topic_file(self.ctx.state_dir, topic_id)
        data = {
            "topic_id": topic_id,
            "chat_id": chat_id,
            "harness_id": "claude",
            "model": "claude-opus-4-6",
            "effort": "high",
            "workspace_name": "main",
            "workdir": str(self.work),
            "binding_revision": 1,
            **(extra or {}),
        }
        write_json(path, data, ensure_ascii=False, indent=2)
        return path

    def _seed_failed_job(self, topic_id: str, chat_id: str, msg_id: str, *, failure_code="quota_exhausted", reset_at=None):
        rec = {
            "key": msg_id,
            "job_id": 11,
            "message_id": msg_id,
            "reply_to_message_id": msg_id,
            "chat_id": chat_id,
            "topic_id": topic_id,
            "sender_id": self.app.runtime.owner_open_id,
            "backend": "claude",
            "model": "claude-opus-4-6",
            "effort": "high",
            "workspace_name": "main",
            "workdir": str(self.work),
            "prompt": "查一下状态",
            "status": "failed",
            "failure_code": failure_code,
            "failure_detail": "额度用完了",
            "limit": {"reset_at": reset_at} if reset_at else {},
            "created_at": time.time(),
            "updated_at": time.time(),
        }
        upsert_job_record(self.ctx.state_dir, rec["key"], **{k: v for k, v in rec.items() if k != "key"})
        job = SimpleNamespace(job_id=11, message_id=msg_id, chat_id=chat_id, topic_id=topic_id)
        return job, rec

    def test_butler_auto_failover_requeues_on_backup_and_one_click_restore_returns_primary(self):
        tid = butler_contract.butler_topic_id("oc_dm")
        self._seed_topic(tid, "oc_dm", {"main_thread": True})
        (topic_file(self.ctx.state_dir, tid).parent / self.codex_app.spec.session_filename).write_text("old-codex-sid\n", encoding="utf-8")
        job, _ = self._seed_failed_job(tid, "oc_dm", "om_butler_1", reset_at=time.time() + 1800)

        enqueued = []
        with mock.patch.object(self.codex_app.controls, "requeue", side_effect=lambda *a, **kw: enqueued.append((a, kw)) or (True, "ok")), \
                mock.patch.object(quota_failure, "own_login", return_value=False):
            switched = turn_failover.after_turn(self.gateway, self.claude_app, job, self.ctx)

        self.assertTrue(switched)
        self.assertEqual(len(enqueued), 1)
        self.assertEqual(enqueued[0][1]["model_override"], ("gpt-5.4", "high"))
        self.assertIn("管家与负责人备用", enqueued[0][1]["queued_note"])

        # Effective switches to backup while configured primary remains untouched.
        eff = butler_harness.effective(self.ctx.state_dir, self.apps)
        cfg = butler_harness.configured(self.ctx.state_dir, self.apps)
        self.assertEqual((eff["harness"], eff["model"], eff["backup"]), ("codex", "gpt-5.4", True))
        self.assertEqual((cfg["harness"], cfg["model"]), ("claude", "claude-opus-4-6"))

        # Topic rebound to codex backup and old session pointer cleared.
        saved = load_topic(self.ctx.state_dir, tid)
        self.assertEqual((saved["harness_id"], saved["model"], saved.get("failover_active")), ("codex", "gpt-5.4", True))

        # One-click restore returns butler to primary model.
        receipt = turn_failover.restore_primary(self.ctx.state_dir, self.apps, runtime=self.app.runtime)
        self.assertIn("已切回原主模型", receipt)
        self.assertIsNone(core_failover.active(self.ctx.state_dir, cfg))
        restored = load_topic(self.ctx.state_dir, tid)
        self.assertEqual((restored["harness_id"], restored["model"]), ("claude", "claude-opus-4-6"))
        self.assertNotIn("failover_active", restored)

    def test_ordinary_topic_and_project_member_topic_never_auto_failover(self):
        # Ordinary working topic
        self._seed_topic("om_work_1", "oc_dm")
        job_ord, _ = self._seed_failed_job("om_work_1", "oc_dm", "om_msg_ord", reset_at=time.time() + 1800)
        with mock.patch.object(self.codex_app.controls, "requeue") as req:
            self.assertFalse(turn_failover.after_turn(self.gateway, self.claude_app, job_ord, self.ctx))
            req.assert_not_called()

        # Project member topic (non-lead)
        self._seed_topic("om_member_1", "oc_dm", {"project": {"key": "p1", "role": "member"}})
        job_mem, _ = self._seed_failed_job("om_member_1", "oc_dm", "om_msg_mem", reset_at=time.time() + 1800)
        with mock.patch.object(self.codex_app.controls, "requeue") as req:
            self.assertFalse(turn_failover.after_turn(self.gateway, self.claude_app, job_mem, self.ctx))
            req.assert_not_called()

        self.assertFalse(core_failover.path(self.ctx.state_dir).exists())
        self.assertEqual(load_topic(self.ctx.state_dir, "om_work_1")["harness_id"], "claude")
        self.assertEqual(load_topic(self.ctx.state_dir, "om_member_1")["harness_id"], "claude")

    def test_lead_failover_preserves_pinned_lead_and_exempts_old_limit_wait(self):
        # Create two leads: one following main settings, one manually pinned to a different model.
        lead_follow = projects.lead_topic_id("oc_dm", "proj_follow")
        lead_pinned = projects.lead_topic_id("oc_dm", "proj_pinned")
        self._seed_topic(lead_follow, "oc_dm", {"project": {"key": "proj_follow", "role": "lead"}})
        self._seed_topic(lead_pinned, "oc_dm", {
            "harness_id": "claude",
            "model": "claude-sonnet-4-6",
            "project": {"key": "proj_pinned", "role": "lead"},
        })

        # Activate failover via lead_follow hitting quota_exhausted.
        job, _ = self._seed_failed_job(lead_follow, "oc_dm", "om_lead_1", reset_at=time.time() + 1800)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}), \
                mock.patch.object(self.codex_app.controls, "requeue", return_value=(True, "ok")), \
                mock.patch.object(quota_failure, "own_login", return_value=False), \
                mock.patch.object(projects, "is_lead_topic", return_value=True):
            self.assertTrue(turn_failover.after_turn(self.gateway, self.claude_app, job, self.ctx))

        # lead_harness.follow keeps pinned lead on its explicit choice while following lead tracks effective backup.
        lead_harness.follow(
            SimpleNamespace(apps=self.apps, runtime=self.app.runtime),
            self.ctx.state_dir,
            {"id": "proj_pinned", "chat_id": "oc_dm", "lead_topic_id": lead_pinned},
        )
        self.assertEqual(load_topic(self.ctx.state_dir, lead_pinned)["model"], "claude-sonnet-4-6")

        # project_loop.limit_wait exempts old primary model's pending retry/rest once lead rebound to backup codex.
        now = time.time()
        upsert_job_record(
            self.ctx.state_dir,
            "om_lead_old_fail",
            job_id=12,
            message_id="om_lead_old_fail",
            chat_id="oc_dm",
            topic_id=lead_follow,
            backend="claude",
            model="claude-opus-4-6",
            status="failed",
            failure_code="quota_exhausted",
            auto_retry_state="pending",
            auto_retry_at=now + 1800,
            created_at=now - 10,
            updated_at=now - 5,
        )
        self.assertEqual(
            project_loop.limit_wait(
                self.ctx.state_dir,
                {"lead_topic_id": lead_follow, "chat_id": "oc_dm"},
                [{"kind": "thread_end"}],
                now,
            ),
            ("", 0.0),
        )

    def test_pinned_lead_never_fails_over_and_pin_during_failover_survives_follow_and_restore(self):
        primary = butler_harness.configured(self.ctx.state_dir, self.apps)
        # Path 1: lead pinned with same harness+model as primary but different effort.
        lead_eff = projects.lead_topic_id("oc_dm", "proj_pin_eff")
        self._seed_topic(lead_eff, "oc_dm", {
            "effort": "low",
            "project": {"key": "proj_pin_eff", "role": "lead"},
            projects.LEAD_OWN: dict(primary),
        })
        job_eff, _ = self._seed_failed_job(lead_eff, "oc_dm", "om_pin_eff", reset_at=time.time() + 1800)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}), \
                mock.patch.object(self.codex_app.controls, "requeue") as req, \
                mock.patch.object(quota_failure, "own_login", return_value=False), \
                mock.patch.object(projects, "is_lead_topic", return_value=True):
            self.assertFalse(turn_failover.after_turn(self.gateway, self.claude_app, job_eff, self.ctx))
            req.assert_not_called()
        self.assertEqual(load_topic(self.ctx.state_dir, lead_eff)["harness_id"], "claude")

        # Path 2: primary with empty default model (codex '') + lead pinned to specific model.
        butler_settings.update(
            self.ctx.state_dir, harness="codex", model="", effort="",
            fallback=butler_settings.FallbackChoice(harness="claude", model="claude-opus-4-6", effort="high"),
        )
        codex_primary = butler_harness.configured(self.ctx.state_dir, self.apps)
        lead_def = projects.lead_topic_id("oc_dm", "proj_pin_def")
        self._seed_topic(lead_def, "oc_dm", {
            "harness_id": "codex", "model": "gpt-5.4-mini", "effort": "high",
            "project": {"key": "proj_pin_def", "role": "lead"},
            projects.LEAD_OWN: dict(codex_primary),
        })
        upsert_job_record(
            self.ctx.state_dir, "om_pin_def", job_id=21, message_id="om_pin_def", reply_to_message_id="om_pin_def",
            chat_id="oc_dm", topic_id=lead_def, sender_id=self.app.runtime.owner_open_id,
            backend="codex", model="gpt-5.4-mini", effort="high", workspace_name="main", workdir=str(self.work),
            prompt="x", status="failed", failure_code="quota_exhausted", failure_detail="额度用完了",
            limit={"reset_at": time.time() + 1800}, created_at=time.time(), updated_at=time.time(),
        )
        job_def = SimpleNamespace(job_id=21, message_id="om_pin_def", chat_id="oc_dm", topic_id=lead_def)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}), \
                mock.patch.object(self.claude_app.controls, "requeue") as req, \
                mock.patch.object(projects, "is_lead_topic", return_value=True):
            self.assertFalse(turn_failover.after_turn(self.gateway, self.codex_app, job_def, self.ctx))
            req.assert_not_called()

        # Path 3: pinning a lead during active failover via switch_topic stores configured primary in lead_own
        # and stays intact across follow() and restore_primary().
        butler_settings.update(
            self.ctx.state_dir, harness="claude", model="claude-opus-4-6", effort="high",
            fallback=butler_settings.FallbackChoice(harness="codex", model="gpt-5.4", effort="high"),
        )
        primary = butler_harness.configured(self.ctx.state_dir, self.apps)
        backup = butler_harness.backup_configured(self.ctx.state_dir, self.apps)
        core_failover.activate(self.ctx.state_dir, primary=primary, backup=backup, reason_code="quota_exhausted")
        lead_sw = projects.lead_topic_id("oc_dm", "proj_pin_sw")
        tpath = self._seed_topic(lead_sw, "oc_dm", {
            "harness_id": "codex", "model": "gpt-5.4", "effort": "high",
            "project": {"key": "proj_pin_sw", "role": "lead"},
        })
        from covey.app.binding import switch_topic
        sw_ctx = dataclasses.replace(
            self.ctx, topic_id=lead_sw, history_path=tpath.parent / "history.jsonl",
            session_path=tpath.parent / self.codex_app.spec.session_filename, sessions_dir=tpath.parent,
        )
        topics_ns = SimpleNamespace(apps=self.apps, runtime=self.app.runtime)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}), \
                mock.patch.object(self.app.runtime.jobs, "in_topic", return_value=False):
            switch_topic(
                topics_ns, sw_ctx, "oc_dm",
                {"harness_id": "codex", "binding_revision": 1, "job_id": None},
                "codex", "gpt-5.4-mini", "high",
            )
            saved = load_topic(self.ctx.state_dir, lead_sw)
            self.assertEqual(saved[projects.LEAD_OWN], primary)
            self.assertEqual(
                lead_harness.follow(topics_ns, self.ctx.state_dir, {"id": "proj_pin_sw", "chat_id": "oc_dm", "lead_topic_id": lead_sw}),
                "",
            )
            self.assertEqual(load_topic(self.ctx.state_dir, lead_sw)["model"], "gpt-5.4-mini")
            turn_failover.restore_primary(self.ctx.state_dir, self.apps, runtime=self.app.runtime)
            self.assertEqual(
                lead_harness.follow(topics_ns, self.ctx.state_dir, {"id": "proj_pin_sw", "chat_id": "oc_dm", "lead_topic_id": lead_sw}),
                "",
            )
            self.assertEqual(load_topic(self.ctx.state_dir, lead_sw)["model"], "gpt-5.4-mini")

    def test_disabling_or_changing_backup_immediately_clears_active_failover_and_cancel_and_wake_work(self):
        primary = butler_harness.configured(self.ctx.state_dir, self.apps)
        backup = butler_harness.backup_configured(self.ctx.state_dir, self.apps)
        core_failover.activate(self.ctx.state_dir, primary=primary, backup=backup, reason_code="quota_exhausted")
        self.assertTrue(butler_harness.effective(self.ctx.state_dir, self.apps)["backup"])

        # Disabling backup in main-thread.json immediately ends failover.
        butler_settings.update(self.ctx.state_dir, fallback=butler_settings.FallbackChoice())
        eff = butler_harness.effective(self.ctx.state_dir, self.apps)
        self.assertEqual((eff["harness"], eff["backup"]), ("claude", False))
        self.assertIsNone(core_failover.active(self.ctx.state_dir, primary))

        # Cancelling pending auto-retry with reason="failover" succeeds without KeyError.
        lead = projects.lead_topic_id("oc_dm", "proj_ar")
        self._seed_topic(lead, "oc_dm", {"project": {"key": "proj_ar", "role": "lead"}})
        upsert_job_record(
            self.ctx.state_dir, "om_ar_fo", job_id=31, message_id="om_ar_fo", reply_to_message_id="om_ar_fo",
            chat_id="oc_dm", topic_id=lead, sender_id=self.app.runtime.owner_open_id,
            backend="claude", model="claude-opus-4-6", effort="high", workspace_name="main", workdir=str(self.work),
            prompt="x", status="failed", failure_code="quota_exhausted", auto_retry_state="pending",
            auto_retry_at=time.time() + 600, created_at=time.time(), updated_at=time.time(),
        )
        from covey.core.jobs import find_job_record
        rec = find_job_record(self.ctx.state_dir, "om_ar_fo")
        self.assertTrue(auto_retry.cancel(self.claude_app.controls, self.ctx, rec, "failover"))
        self.assertEqual(find_job_record(self.ctx.state_dir, "om_ar_fo")["auto_retry_state"], "cancelled")

        # _wake_web passes (chat, now, need=("config",)) matching WebSync.push_settings signature.
        import inspect
        from covey.app.web.web_sync import WebSync
        captured = []
        sync = SimpleNamespace(
            settings_due=False,
            task_ended=lambda tid: captured.append(("ended", tid)),
            push_settings=lambda *a, **kw: (
                inspect.signature(WebSync.push_settings).bind(object(), *a, **kw),
                captured.append(("push", a, kw)),
            ),
        )
        gw = SimpleNamespace(runtime=self.app.runtime, apps=self.apps, web_sync=sync)
        turn_failover._wake_web(gw, topic_id="t1", chat_id="oc_dm")
        self.assertTrue(sync.settings_due)
        self.assertEqual(captured[0], ("ended", "t1"))
        self.assertEqual(captured[1][1][0], "oc_dm")
        self.assertEqual(captured[1][2], {"need": ("config",)})

        # backup_usable logs instead of silently swallowing start_refusal exceptions.
        logs = []
        broken_app = SimpleNamespace(
            backend=SimpleNamespace(
                capabilities=lambda ctx: HarnessCapabilities(bridge_tools=True),
                start_refusal=mock.MagicMock(side_effect=RuntimeError("probe boom")),
            ),
            harness=SimpleNamespace(context=self.ctx),
        )
        with mock.patch.object(butler_harness, "takes_tools", return_value=True):
            usable, _ = turn_failover.backup_usable(self.ctx.state_dir, broken_app, backup, log=logs.append)
        self.assertTrue(usable)
        self.assertTrue(any("RuntimeError" in line for line in logs), logs)


class ClaudeBoundedTailSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _write_lines(self, name: str, rows: list[dict]) -> Path:
        p = self.root / name
        with p.open("w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return p

    def test_detects_implicit_safety_filter_and_ignores_plain_prose_and_prior_turns(self):
        # Prior turn had PROHIBITED_CONTENT, followed by a new user message and clean turn -> MUST NOT trigger.
        rows_prev = [
            {"type": "user", "uuid": "u1", "message": {"role": "user", "content": "prev"}},
            {"type": "assistant", "isApiErrorMessage": True, "error": "PROHIBITED_CONTENT", "message": {"role": "assistant", "content": "PROHIBITED_CONTENT"}},
            {"type": "user", "uuid": "u2", "message": {"role": "user", "content": "new question"}},
            {"type": "assistant", "message": {"role": "assistant", "content": "normal discussion mentioning PROHIBITED_CONTENT and SAFETY in prose"}},
        ]
        p1 = self._write_lines("t1.jsonl", rows_prev)
        sig, tok = claude_policy.tail_safety_signal(p1, min_offset=0, turn_inputs={"u2"})
        self.assertIsNone(sig)
        self.assertEqual(tok, "")

        # Current turn drops with API error containing PROHIBITED_CONTENT -> detected immediately.
        rows_cur = [
            {"type": "user", "uuid": "u1", "message": {"role": "user", "content": "old"}},
            {"type": "user", "uuid": "u2", "message": {"role": "user", "content": "now"}},
            {"type": "assistant", "isApiErrorMessage": True, "message": {"role": "assistant", "content": "Stream aborted: PROHIBITED_CONTENT"}},
        ]
        p2 = self._write_lines("t2.jsonl", rows_cur)
        sig2, tok2 = claude_policy.tail_safety_signal(p2, min_offset=0, turn_inputs={"u2"})
        self.assertIsNotNone(sig2)
        self.assertEqual(tok2, "PROHIBITED_CONTENT")
        self.assertTrue(model_policy.valid_policy_event(sig2))

        # Structured finishReason: SAFETY in current turn -> detected.
        rows_fin = [
            {"type": "user", "uuid": "u3", "message": {"role": "user", "content": "now"}},
            {"type": "assistant", "finishReason": "SAFETY", "message": {"role": "assistant", "content": ""}},
        ]
        p3 = self._write_lines("t3.jsonl", rows_fin)
        sig3, tok3 = claude_policy.tail_safety_signal(p3, min_offset=0, turn_inputs={"u3"})
        self.assertIsNotNone(sig3)
        self.assertEqual(tok3, "SAFETY")

        # Line-aligned min_offset (start of current turn right after previous turn's newline) keeps the first row.
        p4 = self._write_lines("t4.jsonl", [
            {"type": "user", "uuid": "u0", "message": {"role": "user", "content": "old"}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "ok"}]}},
        ])
        offset = p4.stat().st_size
        with p4.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "type": "assistant", "isApiErrorMessage": True, "error": "unknown",
                "message": {"content": [{"type": "text", "text": "API Error: 400 PROHIBITED_CONTENT"}]},
            }) + "\n")
        sig4, tok4 = claude_policy.tail_safety_signal(p4, min_offset=offset)
        self.assertIsNotNone(sig4)
        self.assertEqual(tok4, "PROHIBITED_CONTENT")

    def test_bounded_tail_respects_64_lines_and_128kb_cap(self):
        # Put an error line 80 lines back (outside the 64-line tail cap): must not trigger.
        rows = [{"type": "assistant", "isApiErrorMessage": True, "error": "PROHIBITED_CONTENT"}]
        for i in range(70):
            rows.append({"type": "progress", "seq": i, "content": "ok"})
        p = self._write_lines("long.jsonl", rows)
        sig, _ = claude_policy.tail_safety_signal(p, min_offset=0)
        self.assertIsNone(sig)

        # Put an error line >128 KB back: must not trigger.
        p_big = self.root / "big.jsonl"
        with p_big.open("w", encoding="utf-8") as fh:
            fh.write(json.dumps({"type": "assistant", "isApiErrorMessage": True, "error": "PROHIBITED_CONTENT"}) + "\n")
            for i in range(20):
                fh.write(json.dumps({"type": "progress", "seq": i, "pad": "x" * 8000}) + "\n")
        sig_big, _ = claude_policy.tail_safety_signal(p_big, min_offset=0)
        self.assertIsNone(sig_big)

    def test_policy_stop_short_circuits_auto_retry(self):
        # Verify auto_retry refuses to schedule backoff retries when policy_stop / policy_refusal stops the turn.
        job = make_job(job_id=7, chat_id="oc_1", message_id="om_p7", topic_id="om_p7", prompt="test")
        turn = SimpleNamespace(
            status="cancelled",
            policy_stop=True,
            failure_code="policy_refusal",
            outcome=ExecutionOutcome("cancelled", "policy_refusal", False, True, True, False, ""),
            limit=None,
        )
        ctx = SimpleNamespace(state_dir=self.root, options={})
        planned = auto_retry.plan_and_cap("claude", ctx, job, turn, now=time.time())
        self.assertEqual(planned, (None, False))


class Region400AndAgyAndUnresumableTests(UnifiedCase):
    def test_runs_region_400_fast_retry_once_and_clears_stale_claim(self):
        claude_app = self.app.apps["claude"]
        runs = claude_app.runs
        job = make_job(
            job_id=1, chat_id="oc_1", message_id="om_1", topic_id="om_1",
            prompt="hello", checkpoint_path=str(self.ctx.state_dir / "cp.json"),
        )
        job.cancel_event = threading.Event()
        job.tool_trace = ToolTrace()
        job.native_session_claims = set()
        callbacks = SimpleNamespace(
            session=lambda sid: job.native_session_claims.add(sid),
            control=lambda c: None,
            process=lambda p: None,
            verified_reply=lambda r: None,
            event=lambda *a, **kw: None,
        )

        calls = []
        waits = []

        def fake_run(req):
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                req.observers.session("stale-sid-1")
                return RunResult(
                    "HTTP 400: User location is not supported for the API use",
                    "stale-sid-1",
                    True,
                    outcome=ExecutionOutcome("failed", "transport_error", False, True, True, False, ""),
                    backend_said="HTTP 400: User location is not supported for the API use",
                )
            req.observers.session("good-sid-2")
            return RunResult(
                "已成功回答",
                "good-sid-2",
                False,
                outcome=ExecutionOutcome("completed", "", True, True, True, True, "a" * 64),
                public_reply="已成功回答",
            )

        with mock.patch.object(claude_app.harness.backend, "run", side_effect=fake_run), \
                mock.patch.object(job.cancel_event, "wait", side_effect=lambda s: waits.append(s) or False):
            res = runs._run(self.ctx, job, None, None, callbacks, "hello", "", ())

        self.assertFalse(res.is_error)
        self.assertEqual(res.text, "已成功回答")
        self.assertEqual(len(calls), 2)
        self.assertEqual(waits, [limit_reset.REGION_400_DELAY])
        # Stale first-attempt claim removed so session_guard sees only good-sid-2.
        self.assertEqual(job.native_session_claims, {"good-sid-2"})

    def test_runs_region_400_stops_after_single_retry_if_still_failing(self):
        claude_app = self.app.apps["claude"]
        runs = claude_app.runs
        job = make_job(
            job_id=2, chat_id="oc_1", message_id="om_2", topic_id="om_2",
            prompt="hello", checkpoint_path=str(self.ctx.state_dir / "cp2.json"),
        )
        job.cancel_event = threading.Event()
        job.tool_trace = ToolTrace()
        job.native_session_claims = set()
        callbacks = SimpleNamespace(
            session=lambda sid: None, control=lambda c: None, process=lambda p: None,
            verified_reply=lambda r: None, event=lambda *a, **kw: None,
        )
        calls = []

        def always_region_400(req):
            calls.append(1)
            return RunResult(
                "HTTP 400: User location is not supported for the API use",
                None,
                True,
                outcome=ExecutionOutcome("failed", "transport_error", False, True, True, False, ""),
                backend_said="HTTP 400: User location is not supported for the API use",
            )

        with mock.patch.object(claude_app.harness.backend, "run", side_effect=always_region_400), \
                mock.patch.object(job.cancel_event, "wait", return_value=False):
            res = runs._run(self.ctx, job, None, None, callbacks, "hello", "", ())

        self.assertTrue(res.is_error)
        self.assertEqual(len(calls), 2)  # Initial + 1 retry only.

    def test_agy_transient_model_map_retries_once_and_succeeds(self):
        self.assertTrue(agy_errors.is_transient_model_map("unknown model key MODEL_PLACEHOLDER_M26"))
        self.assertFalse(agy_errors.is_transient_model_map("--effort is not supported by this model"))

        # Spawn a tiny python fake agy CLI that fails with transient model-map error on 1st call, succeeds on 2nd.
        marker = self.ctx.state_dir / "agy-call-count.txt"
        fake_cli = self.ctx.state_dir / "fake_agy.py"
        fake_cli.write_text(
            "import json, sys\n"
            f"p = {str(marker)!r}\n"
            "try:\n"
            "    n = int(open(p).read().strip())\n"
            "except Exception:\n"
            "    n = 0\n"
            "n += 1\n"
            "open(p, 'w').write(str(n))\n"
            "if n == 1:\n"
            "    sys.stderr.write('error: unknown model key MODEL_PLACEHOLDER_M26\\n')\n"
            "    sys.exit(1)\n"
            "sid = '055a398f-db14-4c5f-abbb-1bf03f8120a7'\n"
            "print(json.dumps({'event': 'init', 'conversation_id': sid, 'init': {'cwd': '.', 'tools': []}}), flush=True)\n"
            "print(json.dumps({'event': 'result', 'result': {'conversation_id': sid, 'status': 'SUCCESS', 'response': '重试成功', 'error': ''}}), flush=True)\n",
            encoding="utf-8",
        )
        ctx = dataclasses.replace(self.ctx, model="gemini-3.1-pro", timeout=15)
        cancel = threading.Event()
        events = []
        request = SimpleNamespace(
            context=ctx,
            prompt="hi",
            session_id=None,
            instructions="",
            publish=lambda *a, **kw: None,
            inputs=SimpleNamespace(run_id="run-agy-1", attachments=(), cancel_event=cancel, progress=lambda *a, **kw: None),
            observers=SimpleNamespace(
                control=lambda c: None,
                session=lambda sid: None,
                process=lambda p: None,
                verified_reply=lambda r: None,
            ),
            emit=lambda name, data, cb=None: events.append((name, data)),
        )
        with mock.patch("covey.backends.agy.runtime.MAP_RETRY_DELAY", 0.01):
            res = agy_run_stream(request, [sys.executable, str(fake_cli)], "hi\n", os.environ.copy())

        self.assertFalse(res.is_error, res.text)
        self.assertEqual(res.text, "重试成功")
        self.assertEqual(int(marker.read_text().strip()), 2)

    def test_agy_model_map_retry_goes_on_in_the_conversation_the_failed_process_opened(self):
        # The first process opens a conversation and takes the words in, then misses its model mapping: the retry
        # resumes that conversation with a note (not the words again). A new conversation would fail session_guard.
        sid = "055a398f-db14-4c5f-abbb-1bf03f8120a7"
        calls = self.ctx.state_dir / "agy-calls.jsonl"
        fake_cli = self.ctx.state_dir / "fake_agy_resume.py"
        fake_cli.write_text(
            "import json, os, sys\n"
            f"p = {str(calls)!r}\n"
            "n = len(open(p).read().splitlines()) if os.path.exists(p) else 0\n"
            "open(p, 'a').write(json.dumps({'argv': sys.argv[1:], 'stdin': sys.stdin.read()}) + '\\n')\n"
            "opened = ['055a398f-db14-4c5f-abbb-1bf03f8120a7', '9b1c2d3e-0f4a-4b5c-8d6e-7f8091a2b3c4'][min(n, 1)]\n"
            "conv = sys.argv[sys.argv.index('--conversation') + 1] if '--conversation' in sys.argv else opened\n"
            "print(json.dumps({'event': 'init', 'conversation_id': conv, 'init': {'cwd': '.', 'tools': []}}), flush=True)\n"
            "if n == 0:\n"
            "    print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 0, 'step_type': 'user_input', 'state': 'DONE'}}), flush=True)\n"
            "    sys.stderr.write('error: unknown model key MODEL_PLACEHOLDER_M26\\n')\n"
            "    sys.exit(1)\n"
            "print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'SUCCESS', 'response': '接着做完了', 'error': ''}}), flush=True)\n",
            encoding="utf-8",
        )
        ctx = dataclasses.replace(self.ctx, model="gemini-3.1-pro", timeout=15)
        request = SimpleNamespace(
            context=ctx, prompt="hi", session_id=None, instructions="", publish=lambda *a, **kw: None,
            inputs=SimpleNamespace(run_id="run-agy-2", attachments=(), cancel_event=threading.Event(),
                                   progress=lambda *a, **kw: None),
            observers=SimpleNamespace(control=lambda c: None, session=lambda sid: None, process=lambda p: None,
                                      verified_reply=lambda r: None),
            emit=lambda name, data, cb=None: None,
        )
        with mock.patch("covey.backends.agy.runtime.MAP_RETRY_DELAY", 0.01), \
                mock.patch("covey.backends.agy.runtime.StreamRows", wraps=agy_runtime.StreamRows) as rows:
            res = agy_run_stream(request, [sys.executable, str(fake_cli)], "hi\n", os.environ.copy())

        first, second = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()]
        self.assertNotIn("--conversation", first["argv"])
        self.assertEqual(second["argv"][second["argv"].index("--conversation") + 1], sid)
        self.assertIn("没找到模型映射", second["stdin"])
        self.assertFalse(res.is_error, res.text)
        self.assertEqual((res.text, res.session_id), ("接着做完了", sid))
        retried = rows.call_args_list[-1]
        self.assertEqual((retried.args[2], retried.kwargs.get("resumed")), (sid, True))

    def test_worker_unresumable_session_reopens_with_summary_and_zero_session_guard(self):
        claude_app = self.app.apps["claude"]
        claude_app.cards.streaming = False
        tid = "om_unresumable_1"
        tdir = topic_file(self.ctx.state_dir, tid).parent
        tdir.mkdir(parents=True, exist_ok=True)
        # Write a prior turn to history.jsonl via real history_storage so unresumable relay includes a concise summary.
        append_history(tdir / "history.jsonl", "user", "先核对部署脚本")
        append_history(tdir / "history.jsonl", "assistant", "已检查完 deploy.sh，待确认回滚步骤")
        old_sid = str(uuid.uuid4())
        fresh_sid = str(uuid.uuid4())
        session_pointer = tdir / claude_app.spec.session_filename
        session_pointer.write_text(f"{old_sid}\n", encoding="utf-8")

        job = make_job(
            job_id=99, chat_id="oc_dm", message_id="om_u99", topic_id=tid,
            prompt="继续把回滚步骤补齐", checkpoint_path=str(tdir / "cp.json"),
        )
        job.cancel_event = threading.Event()
        job.tool_trace = ToolTrace()
        job.native_session_claims = {old_sid}
        ctx = dataclasses.replace(
            self.ctx,
            topic_id=tid,
            history_path=tdir / "history.jsonl",
            session_path=session_pointer,
            sessions_dir=tdir,
        )
        revision, captured_sid = claude_app.sessions.capture_session(ctx)
        self.assertEqual(captured_sid, old_sid)

        # Verify _should_reopen_unresumable gates properly.
        err_result = RunResult(
            f"No conversation found with session ID: {old_sid}",
            old_sid,
            True,
            outcome=ExecutionOutcome("failed", "process_exit", False, True, True, False, ""),
            backend_said=f"No conversation found with session ID: {old_sid}",
        )
        self.assertTrue(turn_worker._should_reopen_unresumable(job, old_sid, err_result))

        # Now run _run_turn end-to-end with a stub runs object: 1st call returns unresumable error, 2nd succeeds with new session.
        seen_calls = []

        class StubRuns:
            def generate_reply_for_worker(self, run_ctx, run_job, sid, progress):
                seen_calls.append((sid, dict(run_job.session_relay or {})))
                if len(seen_calls) == 1:
                    run_job.bridge_run_id = run_job.bridge_run_id or str(uuid.uuid4())
                    claim_native_session(run_ctx, "claude", sid, run_job.bridge_run_id)
                    run_job.native_session_claims.add(sid)
                    return err_result
                run_id = run_job.bridge_run_id or str(uuid.uuid4())
                run_job.bridge_run_id = run_id
                run_job.verified_reply_generation = 1
                run_job.result_backend = "claude"
                claim_native_session(run_ctx, "claude", fresh_sid, run_id)
                run_job.native_session_claims.add(fresh_sid)
                verified = VerifiedRootReply(
                    "claude",
                    run_id,
                    fresh_sid,
                    ("turn", fresh_sid),
                    ("msg-1",),
                    "已基于上下文继续补齐回滚步骤",
                )
                return RunResult(
                    "已基于上下文继续补齐回滚步骤",
                    fresh_sid,
                    False,
                    outcome=ExecutionOutcome("completed", "", True, True, True, True, verified.fingerprint),
                    public_reply=verified,
                )

        with mock.patch.object(claude_app.cards, "update_card_activity", lambda *a, **kw: None):
            turn, _snap = turn_worker._run_turn(
                job,
                ctx,
                harness=claude_app.harness,
                runtime=claude_app.runtime,
                cards=claude_app.cards,
                sessions=claude_app.sessions,
                runs=StubRuns(),
                record_job_state=lambda *a, **kw: None,
                send_text=lambda *a, **kw: None,
                capabilities=HarnessCapabilities(),
                revision=revision,
                session_id=old_sid,
            )
        self.assertEqual(len(seen_calls), 2)
        self.assertEqual(seen_calls[0][0], old_sid)
        self.assertIsNone(seen_calls[1][0])
        self.assertEqual(seen_calls[1][1].get("mode"), "unresumable")
        self.assertEqual(turn.status, "done")
        self.assertEqual(turn.final_text, "已基于上下文继续补齐回滚步骤")
        self.assertEqual(job.native_session_claims, {fresh_sid})
        self.assertEqual(session_pointer.read_text(encoding="utf-8").strip(), fresh_sid)

        # Verify Runs._turn_message builds the unresumable history summary when invoked with that relay.
        notes = []
        with mock.patch.object(claude_app.runs, "_bridge_note", side_effect=lambda *a: notes.append(a[-1])):
            _ctx2, msg = claude_app.runs._turn_message(ctx, job, None)
        self.assertIn("原原生会话已不可续接", msg)
        self.assertIn("已检查完 deploy.sh", msg)
        self.assertNotIn("不带到别的账号上续", msg)
        self.assertTrue(any("原原生会话已不可续接" in n for n in notes))

    def test_agy_group_healthy_reads_dot_separated_quota_snapshot_keys(self):
        from covey.core import quota, scheduler_failover
        now = time.time()
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            store = quota.Store(state)
            snap_ok = quota.parse({
                "schema": quota.SCHEMA, "title": "Antigravity · Gemini", "collected_at": now, "ttl": 600,
                "accounts": [{"alias": "主号", "state": quota.OK, "windows": []}],
            })
            snap_out = quota.parse({
                "schema": quota.SCHEMA, "title": "Antigravity · Claude/GPT", "collected_at": now, "ttl": 600,
                "accounts": [{"alias": "副号", "state": quota.LOGIN, "windows": []}],
            })
            store.saved("agy.gemini", "agy", snap_ok, title="Antigravity · Gemini", now=now, group="gemini")
            store.saved("agy.3p", "agy", snap_out, title="Antigravity · Claude/GPT", now=now, group="3p")
            self.assertIs(scheduler_failover._agy_group_healthy(state, "gemini", now), True)
            self.assertIs(scheduler_failover._agy_group_healthy(state, "3p", now), False)


if __name__ == "__main__":
    unittest.main()
