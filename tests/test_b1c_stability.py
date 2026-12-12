"""Tests for Module B1-C: reserved scheduler slots, per-job saved_results lock, runner.lock,
read_for_write/Unreadable, checkpoint question 2nd-failure stop_question_wait, backend error
classification & said_of redaction, AGY ended states & StallWatch & custom_agents, CardKit >200
node guards, and criteria prefix matching."""
from __future__ import annotations

import os
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

from covey.app.project import project_loop
from covey.app.turns import redelivery
from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import custom_agents
from covey.backends.claude import completion as claude_completion
from covey.backends.codex import turn as codex_turn
from covey.cards import elements, launch_config, pages, question_cards, relay_card
from covey.core import criteria, failure, limit_reset, run_dir, saved_results, scheduler
from covey.core import state as cstate
from covey.feishu import messenger, transport


class B1CStabilityTests(unittest.TestCase):
    def test_scheduler_reserves_slots_for_lead_and_butler(self):
        import queue
        import threading
        from covey.core import butler
        sched = scheduler.WorkspaceScheduler(threading.Event(), queue.Queue(), lambda _: None, lambda _: None)
        with mock.patch.dict(os.environ, {"COVEY_MAX_WORKERS": "4", "COVEY_BUTLER": "1"}):
            self.assertEqual(scheduler.worker_limit(), 4)
            self.assertEqual(scheduler.topic_limit(4), 2)
            butler_job = types.SimpleNamespace(topic_id=butler.butler_topic_id("oc_1"), chat_id="oc_1", message_id="om_b")
            worker_job = types.SimpleNamespace(topic_id="t_worker", chat_id="oc_1", message_id="om_w")
            # When 2 regular topic tasks are running, ordinary topics queue, while Butler/Lead still have room.
            self.assertFalse(scheduler.room_for(worker_job, 2, 4))
            self.assertTrue(scheduler.room_for(butler_job, 2, 4))
            self.assertTrue(scheduler.room_for(butler_job, (3, 2), 4))
            self.assertFalse(scheduler.room_for(butler_job, 4, 4))
            # Scheduler object tracks keeps_slot per chat/topic.
            self.assertTrue(sched.keeps(butler_job))
            self.assertFalse(sched.keeps(worker_job))

    def test_run_lock_and_runner_here(self):
        import subprocess
        import sys
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "runs" / "job1"
            directory.mkdir(parents=True)
            self.assertFalse(run_dir.run_lock_held(directory))
            self.assertIs(run_dir.hold_run_lock(directory, wait=0.1), True)
            try:
                self.assertTrue(run_dir.run_lock_held(directory))
                self.assertTrue(run_dir.runner_here(directory))
                # Another process sees the exclusive lock held and gets False immediately.
                repo_root = str(Path(__file__).resolve().parents[1])
                probe = subprocess.run(
                    [sys.executable, "-B", "-c",
                     "import sys; from pathlib import Path; from covey.core import run_dir; "
                     "print(run_dir.hold_run_lock(Path(sys.argv[1]), wait=0))",
                     str(directory)],
                    env={**os.environ, "PYTHONPATH": repo_root},
                    capture_output=True, text=True, timeout=10,
                )
                self.assertEqual(probe.stdout.strip(), "False", probe.stderr)
            finally:
                run_dir.release_run_lock(directory)
            self.assertFalse(run_dir.run_lock_held(directory))

    def test_read_for_write_refuses_corrupt_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            self.assertEqual(cstate.read_for_write(missing), {})
            corrupt = Path(tmp) / "main-thread.json"
            corrupt.write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(cstate.Unreadable):
                cstate.read_for_write(corrupt)
            with self.assertRaises(cstate.Unreadable):
                cstate.update_json(corrupt, lambda d: {**d, "x": 1})
            self.assertEqual(corrupt.read_text(encoding="utf-8"), "{corrupt")

    def test_per_job_saved_results_lock_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            ctx = types.SimpleNamespace(state_dir=state_dir)
            with saved_results._locked_results(ctx, "om_msg_1", create=True):
                index_path = saved_results._index(state_dir, "om_msg_1")
                lock_file = index_path.parent / ".locks" / (index_path.name + ".lock")
                self.assertTrue(lock_file.exists())

    def test_stop_question_wait_cancels_after_second_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_dir = Path(tmp)
            cp_path = state_dir / "cp.json"
            cstate.write_json(cp_path, {"requires_user": True, "question": "要继续部署吗？"})
            cstate.write_json(state_dir / "jobs" / "om_q1.json", {
                "key": "om_q1", "job_id": 12, "message_id": "om_q1", "status": "failed",
                "execution_status": "waiting_user", "checkpoint_question_tries": 1,
            })
            replies = []
            fake_messenger = types.SimpleNamespace(
                reply=lambda ctx, chat_id, text, key, voice=None, **kw: (replies.append(text) or True)
            )
            fake_runtime = types.SimpleNamespace(log=lambda _: None)
            rd = redelivery.Redelivery()
            rd.voice = messenger.Voice("codex-lark", "COVEY")
            rd.runtime = fake_runtime
            rd.messenger = fake_messenger
            ctx = types.SimpleNamespace(state_dir=state_dir, topic_id="t1", profile=None, reply_to_message_id="")
            saved_job = types.SimpleNamespace(checkpoint_path=str(cp_path))
            msg = rd.stop_question_wait(
                ctx, ctx, "oc_1", {"key": "om_q1"}, saved_job, ValueError("bad form"), 2, "k1"
            )
            self.assertEqual(msg, redelivery.QUESTION_STOPPED_REPLY)
            self.assertEqual(len(replies), 1)
            self.assertIn("要继续部署吗？", replies[0])
            cp_after = cstate.read_json(cp_path)
            self.assertFalse(cp_after.get("requires_user", False))
            job_after = cstate.read_json(state_dir / "jobs" / "om_q1.json")
            self.assertTrue(job_after.get("checkpoint_question_stopped"))

    def test_account_fault_and_error_classification_and_said_of(self):
        self.assertEqual(limit_reset.account_fault("502 Bad Gateway: could not authenticate this account"), "authentication_error")
        self.assertEqual(limit_reset.account_fault("503 insufficient_quota: credit balance is too low"), "quota_exhausted")
        self.assertEqual(limit_reset.account_fault("502 Bad Gateway: upstream connection reset"), "")

        self.assertEqual(
            codex_turn.codex_failure_code({"codexErrorInfo": "other", "message": "Invalid prompt: flagged as potentially violating our usage policy."}),
            "policy_refusal",
        )
        self.assertEqual(
            codex_turn.codex_failure_code({"codexErrorInfo": {"modelNotFound": {}}}),
            "model_unavailable",
        )
        self.assertEqual(
            claude_completion.result_failure({"type": "result", "is_error": True, "api_error_status": 502, "errors": ["sign in again"]}),
            ("failed", "authentication_error"),
        )
        self.assertEqual(agy_bridge.error_code("PROHIBITED_CONTENT: blocked by safety policy"), "policy_refusal")
        self.assertEqual(agy_bridge.error_code("invalid model selection: model not found"), "model_unavailable")

        scrubbed = failure.said_of(
            "responseStreamConnectionFailed: user@example.com at /Users/alice/secret/file.py "
            "https://internal.example.com/v1 sk-1234567890abcdef token_abc123456789 198.51.100.40"
        )
        self.assertIn("responseStreamConnectionFailed", scrubbed)
        self.assertNotIn("user@example.com", scrubbed)
        self.assertNotIn("/Users/alice", scrubbed)
        self.assertNotIn("https://internal", scrubbed)
        self.assertNotIn("sk-123456", scrubbed)
        self.assertNotIn("198.51.100.40", scrubbed)

        view = failure.failure_view({
            "status": "failed",
            "topic_id": "t1",
            "job_id": 7,
            "backend": "agy",
            "failure_code": "model_unavailable",
            "failure_detail": "Antigravity 不认 gemini-old",
            "failure_said": "unknown model key",
        })
        self.assertIn("所选模型在当前账号里用不了", view["title"])
        self.assertIn("Antigravity 原话：unknown model key", view["detail"])

    def test_project_loop_stuck_recognizes_wont_heal_and_zero_token_failure(self):
        self.assertTrue(project_loop.stuck({"status": "failed", "failure_code": "policy_refusal", "output_tokens": 50}))
        self.assertTrue(project_loop.stuck({"status": "failed", "failure_code": "root_failed", "tool_uses": 0, "output_tokens": 0}))
        self.assertFalse(project_loop.stuck({"status": "failed", "failure_code": "network_error", "tool_uses": 2, "output_tokens": 100}))

    def test_agy_ended_states_custom_agents_and_stall_watch(self):
        self.assertTrue(agy_bridge.ended("DONE"))
        self.assertTrue(agy_bridge.ended("ERROR"))
        self.assertTrue(agy_bridge.ended("CANCELED"))
        self.assertFalse(agy_bridge.ended("ACTIVE"))
        self.assertFalse(agy_bridge.ended(""))

        events = []
        adapter = agy_bridge.AntigravityEventAdapter(lambda k, d: events.append((k, d)))
        control = agy_bridge.AgyControl(lambda k, d: None)
        adapter.control = control
        adapter.accept({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "step_index": 1,
                "tool_name": "read_file",
                "state": "ACTIVE",
                "tool_info": {"parameters": {"Path": "AGENTS.md"}},
            },
        }, time.time())
        self.assertIn("step-1", control.steps)
        adapter.accept({
            "event": "step_update",
            "step_update": {
                "step_type": "tool",
                "step_index": 1,
                "tool_name": "read_file",
                "state": "ERROR",
                "tool_info": {"parameters": {"Path": "AGENTS.md"}, "error": "file does not exist"},
            },
        }, time.time())
        self.assertNotIn("step-1", control.steps)
        self.assertEqual(adapter.steps.running(), [])

        # Custom subagent detection (4x quota warning)
        self.assertEqual(custom_agents.custom_subagent("invoke_subagent", {"TypeName": "research"}), "")
        self.assertEqual(custom_agents.custom_subagent("invoke_subagent", {}, {"subagents": [{"type_name": "my-reviewer"}]}), "my-reviewer")
        self.assertEqual(custom_agents.custom_subagent("define_subagent", {"Name": "helper"}), "helper")

        # StallWatch hung check
        req = types.SimpleNamespace(observers=types.SimpleNamespace(process=lambda p: None, session=lambda s: None))
        rows = agy_bridge.StreamRows(req, adapter, None, control)
        rows.last = time.monotonic() - 20.0
        watch = agy_bridge.StallWatch(control, rows, seconds=5.0)
        self.assertTrue(watch.hung(time.monotonic()))
        rows.under_way.add(("conv", 1))
        self.assertFalse(watch.hung(time.monotonic()))

    def test_cardkit_200_node_guards_and_transport_reason(self):
        # 12 questions with 4 options each would exceed 200 CardKit nodes uncompacted; question_card compacts <= 195.
        many_questions = [
            {
                "id": f"q{i}",
                "header": f"第{i}题",
                "question": f"请选择方案 {i} 的执行策略与回滚条件",
                "context": "影响线上配置更新顺序",
                "options": [{"label": f"选项{j}", "description": f"说明 {j}"} for j in range(4)],
            }
            for i in range(1, 13)
        ]
        record = {
            "token": "tok12345678",
            "topic_id": "t_many",
            "chat_id": "oc_1",
            "job_id": 88,
            "status": "pending",
            "blocking": True,
            "questions": many_questions,
        }
        card = question_cards.question_card(record, topic="T88", title="多题测试")
        self.assertLessEqual(elements.element_count(card), question_cards.CARD_NODES)
        mirror = question_cards.mirror_card(record, topic="T88", output="前置说明正文")
        self.assertLessEqual(elements.element_count(mirror), question_cards.CARD_NODES)

        # Launch card with 90 models stays <= 200 CardKit nodes.
        choices = {
            f"codex/m{i}": {
                "harness": "codex",
                "title": "Codex",
                "provider": "openai",
                "provider_title": "自带",
                "display_name": f"Model {i}",
                "levels": ["medium", "high"],
                "default": "high",
            }
            for i in range(90)
        }
        lcard = launch_config.launch_form_card(
            "tok_launch", model="codex/m89", choices=choices, effort="high",
            workspace="ws1", names=["ws1"], run_mode="direct",
        )
        self.assertLessEqual(elements.element_count(lcard), elements.CARD_NODES)

        # Merged relay card with more overflow note
        mcard, mtext = relay_card.merged_card(
            [{"label": f"T{i}", "title": f"任务{i}", "lead": "完成"} for i in range(5)],
            more=[{"label": "T6", "title": "任务6"}, {"label": "T7", "title": "任务7"}],
        )
        self.assertTrue(pages.fits(mcard))
        self.assertIn("7 个话题做完了", mtext)

        # Transport reason formatting
        f305 = transport.Failure("api_rejected", code="300305", detail="too many nodes")
        self.assertIn("200 个组件的上限（300305）", transport.reason(f305))

    def test_criteria_prefix_and_duplicate_matching(self):
        clipped = "1. 完成第一批模块 C 的并发槽位、文件锁与报错透传，并跑通全部单元测试…"
        full = "完成第一批模块 C 的并发槽位、文件锁与报错透传，并跑通全部单元测试与结构检查"
        cp = {
            "criteria": [
                {"item": full, "state": "满足", "evidence": "unittest OK"},
                {"item": full, "state": "满足", "evidence": "duplicate mark should not spill to item 2"},
            ]
        }
        unmet = criteria.unmet([clipped, "部署并确认现网健康检查通过"], cp)
        self.assertEqual(unmet, [("没查", "部署并确认现网健康检查通过")])


if __name__ == "__main__":
    unittest.main()
