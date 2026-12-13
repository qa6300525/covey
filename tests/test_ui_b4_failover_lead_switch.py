"""W50 UI-B4′ backend tests: read-only auto_fallback visibility + lead running two-mode switch.

Fails on baseline d3cda3b7; passes on UI-B4′ implementation.
"""
from __future__ import annotations

import os
import time
import unittest
from unittest import mock

from test_dispatch_cards import CHAT
from test_project_upgrade import UpCase

from covey.app import (
    auto_fallback,
    binding,
    harness_switch,
    project_loop,
    web_launch,
    web_ops,
    web_settings,
    web_switch,
)
from covey.core import projects
from covey.core.topics import load_topic


class UiB4FailoverAndLeadSwitchTest(UpCase):
    def setUp(self):
        super().setUp()
        answer = self.start("p1", project=True, title="UI-B4 专项", prompt="验证运行中两态切换")
        self.assertTrue(answer["ok"], answer)
        self.pid = answer["data"]["project_id"]
        self.project = projects.read_record(self.state, self.pid)
        self.lead = self.project["lead_topic_id"]
        self.ops = web_ops.Ops(self.env)
        self.models = {
            model["key"]: model
            for model in web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]
        }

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

        # Topic without switches -> None
        self.assertIsNone(auto_fallback.topic_fallback_status({"harness_id": "claude", "model": "claude-model"}))

        # Topic whose latest switch has reason='auto_fallback' -> exposes active + origin model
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

        # Once user switches back manually (no reason='auto_fallback'), banner disappears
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

        # Pending switch persisted in topic.json without changing current harness yet
        saved = self._lead_topic()
        self.assertEqual(saved["harness_id"], "claude")
        pv = harness_switch.pending_switch_view(saved)
        self.assertIsNotNone(pv)
        self.assertEqual(pv["mode"], "next_turn")
        self.assertFalse(pv["force"])
        self.assertEqual(pv["model"], "codex:codex-model")

        # Once active task finishes, consume_pending_lead_switch applies via binding.switch_topic and clears pending
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(harness_switch, "active_task", return_value=False), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False), \
                mock.patch.object(binding, "busy_reason", return_value=""), \
                mock.patch.object(binding, "_active_in_memory_reason", return_value=""):
            switched = harness_switch.consume_pending_lead_switch(self.env, self.state, self.lead, CHAT)
        self.assertIsNotNone(switched)
        after = self._lead_topic()
        self.assertEqual(after["harness_id"], "codex")
        self.assertEqual(after["model"], "codex-model")
        self.assertIsNone(harness_switch.pending_switch_view(after))

    def test_lead_running_stop_and_switch_follows_stop_settle_switch_order(self):
        events = []
        busy_flag = {"active": True}

        def fake_stop(state, chat, row, payload):
            events.append("stop")
            # Simulate existing stop flow transitioning task to settled state
            busy_flag["active"] = False
            return "已请求停止 #1"

        real_switch_topic = harness_switch.switch_topic

        def wrapped_switch_topic(*args, **kwargs):
            events.append("switch_topic")
            return real_switch_topic(*args, **kwargs)

        payload = self._switch_payload("agy:agy-model", mode="stop_and_switch")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(harness_switch, "active_task", side_effect=lambda *a, **kw: busy_flag["active"]), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", side_effect=lambda *a, **kw: busy_flag["active"]), \
                mock.patch.object(self.ops, "stop", side_effect=fake_stop), \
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

        # Strictly Stop -> Settle -> Switch order
        self.assertEqual(events, ["stop", "switch_topic"])
        after = self._lead_topic()
        self.assertEqual(after["harness_id"], "agy")
        self.assertEqual(after["model"], "agy-model")
        self.assertIsNone(harness_switch.pending_switch_view(after))

    def test_lead_stop_and_switch_slow_settle_completes_in_project_loop_look(self):
        payload = self._switch_payload("codex:codex-model", mode="stop_and_switch")
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(harness_switch, "FORCE_SWITCH_WAIT", 0.02), \
                mock.patch.object(harness_switch, "FORCE_SWITCH_POLL", 0.01), \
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

        # ProjectLoop.look() holds while busy, then applies cleanly once lead_busy is False
        loop = project_loop.ProjectLoop(self.app.runtime, self.env)
        rec = projects.read_record(self.state, self.pid)
        with mock.patch.object(project_loop, "lead_busy", return_value=True), \
                mock.patch.object(loop, "wake") as wake_spy:
            loop.look(rec, time.time())
            wake_spy.assert_not_called()
        self.assertEqual(self._lead_topic()["harness_id"], "claude")

        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(project_loop, "lead_busy", return_value=False), \
                mock.patch.object(harness_switch, "active_task", return_value=False), \
                mock.patch.object(self.app.topics.runtime.jobs, "in_topic", return_value=False), \
                mock.patch.object(binding, "busy_reason", return_value=""), \
                mock.patch.object(binding, "_active_in_memory_reason", return_value=""):
            loop.look(rec, time.time())
        after = self._lead_topic()
        self.assertEqual(after["harness_id"], "codex")
        self.assertEqual(after["model"], "codex-model")
        self.assertIsNone(harness_switch.pending_switch_view(after))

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


if __name__ == "__main__":
    unittest.main()
