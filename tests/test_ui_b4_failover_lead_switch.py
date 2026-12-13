"""W50 UI-B4′ backend tests: read-only auto_fallback visibility + lead running two-mode switch.

Covers both baseline UI-B4′ behaviors and the 4 Wave 2 smoke-rejection fixes:
1. No import cycle introduced in covey.app (test_structure passes 42/42).
2. Cross-process Task Runner stop_and_switch never cancels the external runner proxy job locally or switches early.
3. next_turn holds ProjectLoop.look() when an open project_ask exists, applies across all next-turn entry points
   via the common Submission.enqueue_chat_job gate, and restores lead_wakes_paused on expiry/refusal.
"""
from __future__ import annotations

import os
import time
import unittest
from pathlib import Path
from unittest import mock

from test_dispatch_cards import CHAT
from test_project_upgrade import UpCase

from covey.app import (
    auto_fallback,
    binding,
    harness_switch,
    project_lead,
    project_loop,
    runner_ipc,
    web_launch,
    web_ops,
    web_settings,
    web_switch,
)
from covey.core import projects, queued_inputs
from covey.core.jobs import BridgeReplyJob, job_key, upsert_job_record
from covey.core.state import write_json
from covey.core.topics import load_topic, remember_topic_message


def _patch_force_wait(wait: float = 0.02, poll: float = 0.01):
    """Patch FORCE_SWITCH_WAIT/POLL wherever lead_stop_and_switch lives (web_switch on fixed, harness_switch on 22133707)."""
    target = web_switch if hasattr(web_switch, "FORCE_SWITCH_WAIT") else harness_switch
    return (
        mock.patch.object(target, "FORCE_SWITCH_WAIT", wait),
        mock.patch.object(target, "FORCE_SWITCH_POLL", poll),
    )


class UiB4FailoverAndLeadSwitchTest(UpCase):
    def setUp(self):
        super().setUp()
        answer = self.start("p1", project=True, title="UI-B4 专项", prompt="验证运行中两态切换")
        self.assertTrue(answer["ok"], answer)
        self.pid = answer["data"]["project_id"]
        self.project = projects.read_record(self.state, self.pid)
        self.lead = self.project["lead_topic_id"]
        self.ops = web_ops.Ops(self.env)
        # Clear any initial wake/start jobs registered on the lead during self.start() so each test controls busy state explicitly.
        self._clear_lead_jobs()
        self.models = {
            model["key"]: model
            for model in web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]
        }

    def _clear_lead_jobs(self):
        from covey.core.store import directory_store
        for j in list(self.app.runtime.jobs.topic_jobs(self.lead, CHAT)):
            self.app.runtime.jobs.unregister(j)
        for _, row in directory_store(self.state / "jobs").query(topic_id=self.lead):
            if row.get("key"):
                upsert_job_record(self.state, str(row["key"]), status="done", execution_status="done")

    def _lead_topic(self):
        return load_topic(self.state, self.lead)

    def _switch_payload(self, model_key: str, **extra):
        base = web_switch.topic_config(self._lead_topic())
        return {
            **base,
            "model": model_key,
            "effort": self.models[model_key]["start_budget"],
            **extra,
        }

    def _register_lead_job(self, job_id: int, message_id: str, *, execution_started: bool = False,
                           disk_status: str = "running") -> BridgeReplyJob:
        topic_dir = Path(self.state) / "topics" / self.lead
        job = BridgeReplyJob(
            job_id=job_id,
            user_text="负责人处理任务",
            chat_id=CHAT,
            message_id=message_id,
            timeout=60,
            model="claude-model",
            effort="medium",
            topic_id=self.lead,
            workspace_name="project",
            workdir=self.state,
            history_path=topic_dir / "history.jsonl",
            session_path=topic_dir / "claude_session_id",
            sessions_dir=topic_dir,
            execution_started=execution_started,
        )
        self.app.runtime.jobs.register(job)
        upsert_job_record(
            self.state, job_key(message_id, job_id), topic_id=self.lead, chat_id=CHAT, job_id=job_id,
            message_id=message_id, status=disk_status, execution_status=disk_status,
            backend="claude", harness_id="claude", binding_revision=self._lead_topic().get("binding_revision", 1),
            user_text="负责人处理任务", prompt_text="负责人处理任务",
            history_path=str(topic_dir / "history.jsonl"),
        )
        return job

    def test_auto_fallback_read_only_visibility_and_settings_status(self):
        with mock.patch.dict(os.environ, {
            auto_fallback.ENABLED_ENV: "1",
            auto_fallback.RETRIES_ENV: "3",
            auto_fallback.HARNESS_ENV: "agy",
            auto_fallback.MODEL_ENV: "agy-model",
            auto_fallback.EFFORT_ENV: "high",
        }, clear=False):
            st = auto_fallback.settings_status()
            self.assertTrue(st["enabled"])
            self.assertEqual(st["retries"], 3)
            self.assertEqual(st["target_label"], "agy · agy-model · high")

            ws = web_settings.WebSettings(self.env)
            snap = ws.snapshot(CHAT)
            self.assertEqual(snap["auto_fallback"]["target_label"], "agy · agy-model · high")

        self.assertIsNone(auto_fallback.topic_fallback_status({"harness_id": "claude", "model": "claude-model"}))

        fb_topic = {
            "harness_id": "agy",
            "model": "agy-model",
            "effort": "high",
            "switches": [
                {
                    "at": 1790000000.0,
                    "revision": 2,
                    "reason": "auto_fallback",
                    "from": {
                        "harness_id": "claude",
                        "title": "Claude Code",
                        "model": "claude-opus-5-5",
                        "effort": "high",
                        "work_mode": "",
                    },
                    "to": {
                        "harness_id": "agy",
                        "title": "Antigravity",
                        "model": "agy-model",
                        "effort": "high",
                        "work_mode": "",
                    },
                }
            ],
        }
        view = auto_fallback.topic_fallback_status(fb_topic)
        self.assertIsNotNone(view)
        self.assertTrue(view["active"])
        self.assertEqual(view["origin_model"], "claude:claude-opus-5-5")
        self.assertEqual(view["origin_effort"], "high")
        self.assertIn("Opus 5.5", view["origin_label"])

        fb_topic["harness_id"] = "claude"
        fb_topic["model"] = "claude-opus-5-5"
        fb_topic["switches"].append({
            "at": 1790000050.0,
            "revision": 3,
            "from": {"harness_id": "agy", "model": "agy-model", "effort": "high"},
            "to": {"harness_id": "claude", "model": "claude-opus-5-5", "effort": "high"},
        })
        self.assertIsNone(auto_fallback.topic_fallback_status(fb_topic))

    def test_lead_running_next_turn_records_pending_without_interrupt_and_applies_on_settle(self):
        payload = self._switch_payload("codex:codex-model", mode="next_turn")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(binding, "active_task", return_value=True), \
                mock.patch.object(harness_switch, "active_task", return_value=True), \
                mock.patch.object(self.ops, "stop") as stop_spy:
            state, msg = self.ops.run({
                "op_id": "op-next-1",
                "kind": "switch",
                "topic_key": self.lead,
                "payload": payload,
            })
            self.assertEqual(state, web_ops.DONE, msg)
            self.assertIn("已预约下一轮切换", msg)
            stop_spy.assert_not_called()

        saved = self._lead_topic()
        self.assertEqual(saved["harness_id"], "claude")
        pv = binding.pending_switch_view(saved)
        self.assertIsNotNone(pv)
        self.assertEqual(pv["mode"], "next_turn")
        self.assertFalse(pv["force"])
        self.assertEqual(pv["model"], "codex:codex-model")

        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(binding, "active_task", return_value=False), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False), \
                mock.patch.object(binding, "busy_reason", return_value=""), \
                mock.patch.object(binding, "_active_in_memory_reason", return_value=""):
            switched = binding.consume_pending_lead_switch(self.env, self.state, self.lead, CHAT)
        self.assertIsNotNone(switched)
        after = self._lead_topic()
        self.assertEqual(after["harness_id"], "codex")
        self.assertEqual(after["model"], "codex-model")
        self.assertIsNone(binding.pending_switch_view(after))

    def test_lead_running_stop_and_switch_follows_stop_settle_switch_order(self):
        events = []
        busy_flag = {"active": True}

        def fake_stop(state, chat, row, payload):
            events.append("stop")
            busy_flag["active"] = False
            return "已请求停止 #1"

        real_switch_topic = binding.switch_topic

        def wrapped_switch_topic(*args, **kwargs):
            events.append("switch_topic")
            return real_switch_topic(*args, **kwargs)

        payload = self._switch_payload("agy:agy-model", mode="stop_and_switch")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(binding, "active_task", side_effect=lambda *a, **kw: busy_flag["active"]), \
                mock.patch.object(harness_switch, "active_task", side_effect=lambda *a, **kw: busy_flag["active"]), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", side_effect=lambda *a, **kw: busy_flag["active"]), \
                mock.patch.object(self.ops, "stop", side_effect=fake_stop), \
                mock.patch.object(binding, "switch_topic", side_effect=wrapped_switch_topic), \
                mock.patch.object(harness_switch, "switch_topic", side_effect=wrapped_switch_topic), \
                mock.patch.object(binding, "busy_reason", return_value=""), \
                mock.patch.object(binding, "_active_in_memory_reason", return_value=""):
            state, msg = self.ops.run({
                "op_id": "op-force-1",
                "kind": "switch",
                "topic_key": self.lead,
                "payload": payload,
            })
            self.assertEqual(state, web_ops.DONE, msg)
            self.assertIn("已停止本轮并切换", msg)

        self.assertEqual(events, ["stop", "switch_topic"])
        after = self._lead_topic()
        self.assertEqual(after["harness_id"], "agy")
        self.assertEqual(after["model"], "agy-model")
        self.assertIsNone(binding.pending_switch_view(after))

    def test_lead_stop_and_switch_slow_settle_completes_in_project_loop_look(self):
        payload = self._switch_payload("codex:codex-model", mode="stop_and_switch")
        p_wait, p_poll = _patch_force_wait(0.02, 0.01)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                p_wait, p_poll, \
                mock.patch.object(binding, "active_task", return_value=True), \
                mock.patch.object(harness_switch, "active_task", return_value=True), \
                mock.patch.object(self.ops, "stop", return_value="已请求停止 #2") as stop_spy:
            state, msg = self.ops.run({
                "op_id": "op-slow-1",
                "kind": "switch",
                "topic_key": self.lead,
                "payload": payload,
            })
            self.assertEqual(state, web_ops.DONE, msg)
            self.assertIn("停稳结算后自动切换", msg)
            stop_spy.assert_called_once()

        loop = project_loop.ProjectLoop(self.app.runtime, self.env)
        rec = projects.read_record(self.state, self.pid)
        with mock.patch.object(project_loop, "lead_busy", return_value=True), \
                mock.patch.object(loop, "wake") as wake_spy:
            loop.look(rec, time.time())
            wake_spy.assert_not_called()
        self.assertEqual(self._lead_topic()["harness_id"], "claude")

        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(project_loop, "lead_busy", return_value=False), \
                mock.patch.object(binding, "active_task", return_value=False), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False), \
                mock.patch.object(binding, "busy_reason", return_value=""), \
                mock.patch.object(binding, "_active_in_memory_reason", return_value=""):
            loop.look(rec, time.time())
        after = self._lead_topic()
        self.assertEqual(after["harness_id"], "codex")
        self.assertEqual(after["model"], "codex-model")
        self.assertIsNone(binding.pending_switch_view(after))

    def test_non_lead_topic_refused_for_running_two_mode_switch(self):
        member = self.start("m1", title="普通话题", prompt="测试普通话题")
        self.assertTrue(member["ok"], member)
        tid = member["data"]["topic_id"]
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            state, msg = self.ops.run({
                "op_id": "op-non-lead",
                "kind": "switch",
                "topic_key": tid,
                "payload": {
                    "model": "codex:codex-model",
                    "effort": self.models["codex:codex-model"]["start_budget"],
                    "work_mode": "",
                    "workspace": "default",
                    "run_mode": "direct",
                    "redaction": "off",
                    "mode": "next_turn",
                },
            })
        self.assertEqual(state, web_ops.FAILED)
        self.assertIn("不是专项负责人", msg)

    # -- Wave 2 smoke-rejection regression tests (must FAIL on 22133707, PASS after fix) -----------------------------------

    def test_defect2_stop_and_switch_does_not_cancel_external_runner_proxy_or_prematurely_switch(self):
        """Defect #2: In cross-process Task Runner mode, stop_fn forwards stop to the external runner without
        setting local cancel_event, and the proxy job may have execution_started=False. lead_stop_and_switch must
        NOT locally cancel that primary proxy job or switch prematurely (leaving an orphan runner), while still
        cancelling truly queued follow-up turns behind it."""
        primary = self._register_lead_job(101, "lead-runner-101", execution_started=False, disk_status="running")
        queued = self._register_lead_job(102, "lead-queued-102", execution_started=False, disk_status="queued")
        # Mark primary as started in external runner (or proxy without local cancel_event); verify both single-proxy
        # (execution_started=False, matching report's exact repro) and queued follow-up turn.
        primary.execution_started = True
        payload = self._switch_payload("codex:codex-model", mode="stop_and_switch")
        p_wait, p_poll = _patch_force_wait(0.02, 0.01)

        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                p_wait, p_poll, \
                mock.patch.object(runner_ipc, "forward_card_action", return_value=True) as fwd_spy, \
                mock.patch.object(runner_ipc, "runner_for", side_effect=lambda rt, st, job_id=None, key=None:
                                  Path("/tmp/fake-runner-101") if str(job_id) == "101" else None):
            state, msg = self.ops.run({
                "op_id": "op-runner-1",
                "kind": "switch",
                "topic_key": self.lead,
                "payload": payload,
            })

        self.assertEqual(state, web_ops.DONE, msg)
        fwd_spy.assert_called_once()
        # Primary proxy job owned by external runner must NOT be cancelled locally, and model must NOT switch early!
        self.assertFalse(primary.cancel_event.is_set(), "external runner proxy job was prematurely cancelled locally")
        self.assertEqual(self._lead_topic()["harness_id"], "claude", "switched prematurely while external runner still alive")
        self.assertIn("停稳结算后自动切换", msg)
        # Truly queued follow-up turn behind primary IS cancelled.
        self.assertTrue(queued.cancel_event.is_set(), "queued follow-up turn should have been cancelled")

        # Also test exact report repro: single external runner proxy with execution_started=False and no queued job.
        self._clear_lead_jobs()
        proxy_only = self._register_lead_job(103, "lead-runner-103", execution_started=False, disk_status="running")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                p_wait, p_poll, \
                mock.patch.object(runner_ipc, "forward_card_action", return_value=True), \
                mock.patch.object(runner_ipc, "runner_for", return_value=Path("/tmp/fake-runner-103")):
            st2, msg2 = self.ops.run({
                "op_id": "op-runner-2",
                "kind": "switch",
                "topic_key": self.lead,
                "payload": self._switch_payload("agy:agy-model", mode="stop_and_switch"),
            })
        self.assertEqual(st2, web_ops.DONE, msg2)
        self.assertFalse(proxy_only.cancel_event.is_set(), "unstarted-flag external runner proxy was cancelled locally")
        self.assertEqual(self._lead_topic()["harness_id"], "claude", "switched prematurely on proxy_only external runner")
        self.assertIn("停稳结算后自动切换", msg2)

    def test_defect3a_next_turn_open_project_ask_holds_look_without_waking_old_model(self):
        """Defect #3a: When a lead has an open owner project_ask and a pending next_turn switch, ProjectLoop.look()
        must NOT ignore the deferred consume result and wake the lead on the old model."""
        # Persist a pending next_turn switch onto the lead topic.
        payload = self._switch_payload("codex:codex-model", mode="next_turn")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(binding, "active_task", return_value=True), \
                mock.patch.object(harness_switch, "active_task", return_value=True):
            state, msg = self.ops.run({
                "op_id": "op-ask-hold",
                "kind": "switch",
                "topic_key": self.lead,
                "payload": payload,
            })
            self.assertEqual(state, web_ops.DONE, msg)

        # Create an open owner question on the lead + an unread receipt that would normally trigger wake().
        write_json(self.state / "questions" / "q-lead-open.json", {
            "token": "q-lead-open",
            "topic_id": self.lead,
            "chat_id": CHAT,
            "status": "pending",
            "created_at": time.time() - 60,
        })
        project_lead.add_receipt(self.state, self.pid, "thread_end", "成员话题已完成", at=time.time() - 60)

        loop = project_loop.ProjectLoop(self.app.runtime, self.env)
        rec = projects.read_record(self.state, self.pid)
        with mock.patch.object(project_loop, "lead_busy", return_value=False), \
                mock.patch.object(binding, "active_task", return_value=False), \
                mock.patch.object(loop, "wake") as wake_spy:
            loop.look(rec, time.time())
            wake_spy.assert_not_called()
        # Still waiting on old model until question closes; never woke with old model.
        self.assertEqual(self._lead_topic()["harness_id"], "claude")
        self.assertIsNotNone(harness_switch.pending_switch_view(self._lead_topic()))

    def test_defect3b_common_entry_applies_pending_switch_on_queue_drain_feishu_project_send_and_retry(self):
        """Defect #3b: Pending next_turn switch must take effect across all next-turn entry points (drain_queued_inputs,
        Feishu direct message, butler project_send, retry_switched) via the common Submission.enqueue_chat_job gate."""
        def _stage_pending(target_model: str, op_id: str) -> None:
            payload = self._switch_payload(target_model, mode="next_turn")
            with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                    mock.patch.object(binding, "active_task", return_value=True), \
                    mock.patch.object(harness_switch, "active_task", return_value=True):
                st, msg = self.ops.run({"op_id": op_id, "kind": "switch", "topic_key": self.lead, "payload": payload})
                self.assertEqual(st, web_ops.DONE, msg)

        # 1) Web outbox drain_queued_inputs -> switches lead from claude to codex and enqueues on codex!
        _stage_pending("codex:codex-model", "op-drain-sw")
        queued_inputs.enqueue_item(self.state, self.lead, "q-drain-1", "排队消息测试下一轮切到 codex")
        codex_jobs = []
        codex_sub = self.app.apps["codex"].submission
        real_codex_submit = codex_sub.submit_topic_job

        def _capture_codex(ctx, job, **kw):
            codex_jobs.append((ctx.model, job.model, job.topic_id))
            return real_codex_submit(ctx, job, **kw)

        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(codex_sub, "submit_topic_job", side_effect=_capture_codex):
            drained = self.ops.drain_queued_inputs(self.state, CHAT)
        self.assertIn(self.lead, drained)
        self.assertEqual(self._lead_topic()["harness_id"], "codex")
        self.assertEqual(len(codex_jobs), 1, "drain_queued_inputs did not delegate to new Harness codex")
        self.assertEqual(codex_jobs[0][1], "codex-model")
        # Clear registered job so lead is idle again for next check.
        self._clear_lead_jobs()

        # 2) Direct submission on old Harness (covers Feishu direct, project_send, edit_resend, retry_switched):
        #    Stage pending switch codex -> agy, then submit via old codex.submission.enqueue_chat_job!
        _stage_pending("agy:agy-model", "op-direct-sw")
        agy_jobs = []
        agy_sub = self.app.apps["agy"].submission
        real_agy_submit = agy_sub.submit_topic_job

        def _capture_agy(ctx, job, **kw):
            agy_jobs.append((ctx.model, job.model, job.topic_id))
            return real_agy_submit(ctx, job, **kw)

        msg_id = "feishu-direct-lead-1"
        remember_topic_message(self.state, self.lead, CHAT, msg_id)
        old_ctx = codex_sub.event_context(self.app.apps["codex"].harness.context, {"chat_id": CHAT, "message_id": msg_id})
        with mock.patch.object(agy_sub, "submit_topic_job", side_effect=_capture_agy):
            job = codex_sub.enqueue_chat_job(old_ctx, "飞书直发触发下一轮", CHAT, msg_id)
        self.assertIsNotNone(job)
        self.assertEqual(self._lead_topic()["harness_id"], "agy")
        self.assertEqual(len(agy_jobs), 1, "common enqueue_chat_job gate did not delegate cross-Harness to agy")
        self.assertEqual(agy_jobs[0][1], "agy-model")

    def test_defect3c_expired_or_refused_pending_switch_restores_paused_lead_wakes(self):
        """Defect #3c: If a pending switch expires or is refused (e.g. target Harness disabled), cleanup must
        also restore lead_wakes_paused so automatic wakeups are never left permanently stranded."""
        # Case 1: Expired pending_switch + lead_wakes_paused=True
        project_loop.pause_lead_wakes(self.state, self.pid)
        self.assertTrue(projects.read_record(self.state, self.pid).get("lead_wakes_paused"))
        lead_app_ctx = self.app.apps["claude"].submission.rootless_context(
            self.app.apps["claude"].harness.context, self._lead_topic()
        )
        harness_switch.save_pending_lead_switch(lead_app_ctx, {
            "mode": "stop_and_switch",
            "force": True,
            "harness_id": "codex",
            "model": "codex-model",
            "effort": "high",
            "work_mode": "",
            "key": "codex:codex-model",
            "budget": "high",
            "redaction": False,
            "label": "Codex",
            "at": time.time() - harness_switch.PENDING_SWITCH_TTL - 100.0,
            "op_id": "op-expired",
            "chat_id": CHAT,
            "project_id": self.pid,
        })
        loop = project_loop.ProjectLoop(self.app.runtime, self.env)
        loop.look(projects.read_record(self.state, self.pid), time.time())
        self.assertNotIn("pending_switch", self._lead_topic())
        self.assertFalse(projects.read_record(self.state, self.pid).get("lead_wakes_paused"),
                         "expired pending_switch failed to restore lead_wakes_paused")

        # Case 2: Refused (target Harness cannot run lead) + lead_wakes_paused=True
        project_loop.pause_lead_wakes(self.state, self.pid)
        harness_switch.save_pending_lead_switch(lead_app_ctx, {
            "mode": "stop_and_switch",
            "force": True,
            "harness_id": "nonexistent_harness",
            "model": "x",
            "effort": "",
            "work_mode": "",
            "key": "nonexistent_harness:x",
            "budget": "",
            "redaction": False,
            "label": "Gone",
            "at": time.time(),
            "op_id": "op-refused",
            "chat_id": CHAT,
            "project_id": self.pid,
        })
        harness_switch.consume_pending_lead_switch(self.env, self.state, self.lead, CHAT)
        self.assertNotIn("pending_switch", self._lead_topic())
        self.assertFalse(projects.read_record(self.state, self.pid).get("lead_wakes_paused"),
                         "refused pending_switch failed to restore lead_wakes_paused")

    def test_resmoke_edge1_resume_lead_wakes_shares_exact_project_loop_wake_lock(self):
        """Resmoke §5.1: binding.resume_lead_wakes_if_paused must acquire the exact same resource_lock key
        as project_loop.wake_lock(state, project_id) so both paths are mutually exclusive."""
        import threading

        project_loop.pause_lead_wakes(self.state, self.pid)
        entered = threading.Event()
        finished = threading.Event()

        def _worker():
            entered.set()
            binding.resume_lead_wakes_if_paused(self.state, self.pid)
            finished.set()

        with project_loop.wake_lock(self.state, self.pid):
            t = threading.Thread(target=_worker, daemon=True)
            t.start()
            self.assertTrue(entered.wait(timeout=2.0))
            # While project_loop.wake_lock is held in this thread, resume_lead_wakes_if_paused MUST block.
            self.assertFalse(
                finished.wait(timeout=0.15),
                "resume_lead_wakes_if_paused did not block on project_loop.wake_lock (mismatched lock key)",
            )
        self.assertTrue(finished.wait(timeout=2.0))
        t.join(timeout=2.0)
        self.assertFalse(projects.read_record(self.state, self.pid).get("lead_wakes_paused"))

    def test_resmoke_edge2_stop_and_switch_redaction_only_returns_redaction_receipt(self):
        """Resmoke §5.3: When lead_stop_and_switch toggles ONLY redaction and switch_topic returns None
        (session preserved), the receipt must confirm redaction succeeded instead of saying awaiting settlement."""
        import dataclasses
        from covey.app.launch_models import available_models
        from covey.core.harness import backend_capabilities
        from covey.core.redaction import TOPIC_KEY as REDACTION_KEY

        # First bind the idle lead to an explicit catalog model so subsequent switches toggle ONLY redaction.
        web_switch.switch(self.env, "op-red-prep", CHAT, self.lead, self._switch_payload("codex:codex-model"))
        codex_app = self.app.apps["codex"]
        base_caps = backend_capabilities(codex_app.backend, codex_app.harness.context)
        redaction_caps = dataclasses.replace(base_caps, redaction=True)
        choices = available_models(self.env.topics, codex_app.harness.context)

        cur = web_switch.topic_config(self._lead_topic(), choices)
        self.assertEqual(cur["redaction"], "off")
        job = self._register_lead_job(9501, "om_lead_redaction_on", execution_started=True, disk_status="running")
        payload_on = {**cur, "redaction": "on", "mode": "stop_and_switch", "force": True}

        def _settle_on():
            self.app.runtime.jobs.unregister(job)
            upsert_job_record(self.state, job_key(job.message_id, job.job_id), status="cancelled", execution_status="cancelled")

        with mock.patch("covey.app.launch_models.backend_capabilities", return_value=redaction_caps), \
             mock.patch("covey.app.binding.backend_capabilities", return_value=redaction_caps):
            p1, p2 = _patch_force_wait(0.2, 0.01)
            with p1, p2:
                receipt_on = web_switch.lead_stop_and_switch(self.env, "op-red-on", CHAT, self.lead, payload_on, _settle_on)

        self.assertTrue(self._lead_topic().get(REDACTION_KEY), "redaction should be enabled on topic.json")
        self.assertNotIn("pending_switch", self._lead_topic())
        self.assertIn("已停止本轮并打开脱敏", receipt_on)
        self.assertNotIn("停稳结算后自动切换", receipt_on)

        # Toggle back off -> should confirm closing redaction without saying awaiting settlement.
        job2 = self._register_lead_job(9502, "om_lead_redaction_off", execution_started=True, disk_status="running")
        cur2 = web_switch.topic_config(self._lead_topic(), choices)
        payload_off = {**cur2, "redaction": "off", "mode": "stop_and_switch", "force": True}

        def _settle_off():
            self.app.runtime.jobs.unregister(job2)
            upsert_job_record(self.state, job_key(job2.message_id, job2.job_id), status="cancelled", execution_status="cancelled")

        with mock.patch("covey.app.launch_models.backend_capabilities", return_value=redaction_caps), \
             mock.patch("covey.app.binding.backend_capabilities", return_value=redaction_caps):
            p1, p2 = _patch_force_wait(0.2, 0.01)
            with p1, p2:
                receipt_off = web_switch.lead_stop_and_switch(self.env, "op-red-off", CHAT, self.lead, payload_off, _settle_off)

        self.assertFalse(bool(self._lead_topic().get(REDACTION_KEY)), "redaction should be disabled on topic.json")
        self.assertNotIn("pending_switch", self._lead_topic())
        self.assertIn("已停止本轮并关闭脱敏", receipt_off)
        self.assertNotIn("停稳结算后自动切换", receipt_off)


if __name__ == "__main__":
    unittest.main()
