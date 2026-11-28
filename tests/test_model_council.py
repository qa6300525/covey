"""Tests for in-topic multi-model council persistence, two-round orchestration, synthesis handoff, and stop."""
from __future__ import annotations

from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import model_council as app_mc
from covey.core import model_council as core_mc


class ModelCouncilTest(unittest.TestCase):
    def test_council_persistence_and_web_view(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            rec = core_mc.make_council(
                council_id="mc-op1",
                topic_id="topic123",
                message_id="web-op1",
                prompt="请评审这个分片合并方案",
                participants=[
                    {"key": "agy:gemini-4-carbon", "harness": "agy", "harness_title": "Antigravity", "model": "gemini-4-carbon", "label": "Gemini 4 Carbon"},
                    {"key": "codex:gpt-6-astra", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-astra", "label": "GPT-6 Astra"},
                ],
                rounds=2,
                angle="critique",
                now=1000.0,
            )
            core_mc.save_council(state, "topic123", rec)

            self.assertIn("topic123", core_mc.active_topic_ids(state))
            loaded = core_mc.load_council(state, "topic123", "mc-op1")
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["rounds"], 2)
            self.assertEqual(len(loaded["entries"]), 4)

            loaded["status"] = "synthesizing"
            loaded["stage"] = "synthesizing"
            view_live = core_mc.web_view(loaded, synth_job={"status": "running"})
            self.assertEqual(view_live["status"], "synthesizing")
            view_done = core_mc.web_view(loaded, synth_job={"status": "done", "updated_at": 1050.0})
            self.assertEqual(view_done["status"], "done")
            self.assertEqual(view_done["stage"], "done")
            self.assertEqual(view_done["ended_at"], 1050.0)
            # A synthesis turn that asked a follow-up question and moved to continued/waiting_user is also settled
            view_cont = core_mc.web_view(loaded, synth_job={"status": "continued", "updated_at": 1060.0})
            self.assertEqual(view_cont["status"], "done")
            view_wait = core_mc.web_view(loaded, synth_job={"status": "waiting_user", "updated_at": 1055.0})
            self.assertEqual(view_wait["status"], "done")

    def test_extract_gateway_text(self) -> None:
        self.assertEqual(app_mc._extract_gateway_text('{"output_text": "hello world"}'), "hello world")
        nested = '{"output": [{"type": "message", "content": [{"type": "output_text", "text": "part 1"}, {"type": "output_text", "text": "part 2"}]}]}'
        self.assertEqual(app_mc._extract_gateway_text(nested), "part 1\n\npart 2")

    def test_two_round_council_runs_and_enqueues_synthesis(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            topic_id = "abcdef1234567890"
            history_path = state / "topics" / topic_id / "history.jsonl"
            history_path.parent.mkdir(parents=True, exist_ok=True)
            history_path.write_text('{"role": "assistant", "content": "初版方案：直接覆盖目标文件"}\n', encoding="utf-8")

            enqueued: list[dict] = []

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
                    enqueued.append({"topic_id": where.topic_id, "text": text, "msg_id": msg_id})
                    return SimpleNamespace(job_id=9001)

            app = SimpleNamespace(submission=FakeSubmission(), harness=SimpleNamespace(context=SimpleNamespace()))
            env = SimpleNamespace(
                state_dir=state,
                runtime=SimpleNamespace(
                    owner_open_id="ou_owner",
                    jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                    log=lambda msg: None,
                ),
                topics=SimpleNamespace(apps={"agy": app, "codex": app}, default="codex"),
            )

            calls: list[tuple[str, str, int]] = []

            def fake_ask(_env, _state, harness, model, system, prompt, *, workdir=None, timeout=180):
                rnd = 2 if "第 2 轮" in system else 1
                calls.append((harness, model, rnd))
                return True, f"{model} 第 {rnd} 轮意见：建议增加 SHA 校验", ""

            rec = core_mc.make_council(
                council_id="mc-test2",
                topic_id=topic_id,
                message_id="web-test2",
                prompt="评审上面的覆盖写入方案",
                participants=[
                    {"key": "agy:gemini-4-carbon", "harness": "agy", "harness_title": "Antigravity", "model": "gemini-4-carbon", "label": "Gemini 4 Carbon"},
                    {"key": "codex:gpt-6-astra", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-astra", "label": "GPT-6 Astra"},
                ],
                rounds=2,
                angle="balanced",
            )
            core_mc.save_council(state, topic_id, rec)

            touches: list[int] = []
            with patch.object(app_mc, "ask_council_model", side_effect=fake_ask):
                app_mc._run_council_bg(
                    env, app, state, "oc_chat", topic_id, "分片合并方案", None, "ou_owner", rec,
                    app_mc.threading.Event(), lambda: touches.append(1),
                )

            self.assertEqual(len(calls), 4)
            self.assertEqual(len(enqueued), 1)
            self.assertIn("Gemini 4 Carbon", enqueued[0]["text"])
            self.assertIn("GPT-6 Astra", enqueued[0]["text"])
            self.assertIn("第 2 轮", enqueued[0]["text"])
            saved = core_mc.load_council(state, topic_id, "mc-test2")
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved["status"], "synthesizing")
            self.assertEqual(saved["synth_job_id"], "9001")
            self.assertGreaterEqual(len(touches), 5)

    def test_stop_council_marks_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            rec = core_mc.make_council(
                council_id="mc-stop1",
                topic_id="topic999",
                message_id="web-stop1",
                prompt="测试停止",
                participants=[{"key": "agy:gemini-4-carbon", "harness": "agy", "harness_title": "Antigravity", "model": "gemini-4-carbon", "label": "Gemini 4 Carbon"}],
                rounds=1,
            )
            core_mc.save_council(state, "topic999", rec)
            msg = app_mc.stop_council(state, "topic999", "mc-stop1")
            self.assertIn("已停止", msg)
            saved = core_mc.load_council(state, "topic999", "mc-stop1")
            self.assertIsNotNone(saved)
            assert saved is not None
            self.assertEqual(saved["status"], "stopped")
            self.assertTrue(all(e["status"] == "skipped" for e in saved["entries"]))

    def test_stage0_explorer_injects_context_brief_into_rounds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "topic_stage0_001"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "topic.json").write_text(
                '{"topic_id": "topic_stage0_001", "workspace_name": "URM", "workdir": "' + str(workdir) + '", "harness_id": "agy", "model": "gemini-4-carbon"}',
                encoding="utf-8",
            )
            (tdir / "history.jsonl").write_text('{"role": "user", "content": "先看 sync 模块"}\n', encoding="utf-8")

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=tdir / "history.jsonl")

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
                    return SimpleNamespace(job_id=9002)

            app = SimpleNamespace(
                spec=SimpleNamespace(name="agy"),
                submission=FakeSubmission(),
                harness=SimpleNamespace(context=SimpleNamespace(model="gemini-4-carbon")),
            )
            env = SimpleNamespace(
                state_dir=state,
                runtime=SimpleNamespace(owner_open_id="ou_1", jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []), log=lambda msg: None),
                topics=SimpleNamespace(apps={"agy": app, "codex": app}, default="agy"),
            )
            seen_prompts: list[tuple[str, str]] = []

            def fake_ask(_env, _state, harness, model, system, prompt, *, workdir=None, timeout=180):
                seen_prompts.append((system, prompt))
                if "Stage 0" in system:
                    return True, "关键事实：`web_sync.py` 使用 `Ledger.after()` 控制幂等游标。", ""
                return True, f"{model} 评审通过", ""

            rec = core_mc.make_council(
                council_id="mc-stage0",
                topic_id=topic_id,
                message_id="web-stage0",
                prompt="评审 inbox 快慢分离方案",
                participants=[{"key": "codex:gpt-6-astra", "harness": "codex", "harness_title": "Codex", "model": "gpt-6-astra", "label": "GPT-6 Astra"}],
                rounds=1,
            )
            core_mc.save_council(state, topic_id, rec)
            with patch.object(app_mc, "ask_council_model", side_effect=fake_ask):
                app_mc._run_council_bg(env, app, state, "oc_chat", topic_id, "同步优化", workdir, "ou_1", rec, app_mc.threading.Event(), None)

            self.assertEqual(len(seen_prompts), 2)
            self.assertIn("Stage 0", seen_prompts[0][0])
            self.assertIn("Ledger.after()", seen_prompts[1][1])
            saved = core_mc.load_council(state, topic_id, "mc-stage0")
            assert saved is not None
            self.assertIn("Ledger.after()", saved.get("brief", ""))
            self.assertIn("Ledger.after()", core_mc.web_view(saved).get("brief", ""))

    def test_invited_model_subagent_runs_full_backend_and_hands_off(self) -> None:
        from covey.core import subagents as core_subagents
        from covey.core.harness import BridgeContext, RunResult

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            workdir = root / "repo"
            workdir.mkdir(parents=True, exist_ok=True)
            topic_id = "topic_at_sub_001"
            tdir = state / "topics" / topic_id
            tdir.mkdir(parents=True, exist_ok=True)
            history_path = tdir / "history.jsonl"
            history_path.write_text('{"role": "assistant", "content": "正在排查锁竞争"}\n', encoding="utf-8")

            enqueued: list[dict] = []

            class FakeSubmission:
                def event_context(self, _ctx, _evt):
                    return SimpleNamespace(topic_id=topic_id, history_path=history_path)

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
                    enqueued.append({"topic_id": where.topic_id, "text": text, "msg_id": msg_id})
                    return SimpleNamespace(job_id=9101)

            class FakeSteering:
                def steer_stage(self, _job):
                    return "ended"

            rejected_questions: list[str] = []

            class FakeControl:
                def reject_question(self, req_id, reason):
                    rejected_questions.append(f"{req_id}:{reason[:12]}")

                def close(self):
                    pass

            class FakeBackend:
                def normalize_model_settings(self, _ctx, model, effort):
                    return model, effort

                def run(self, request):
                    import uuid
                    from covey.core.result import VerifiedRootReply
                    assert request.context.skip_permissions is True
                    assert request.context.workdir == workdir
                    assert str(uuid.UUID(request.inputs.run_id)) == request.inputs.run_id
                    # Verify VerifiedRootReply succeeds with this run_id (Codex/Agy/Claude invariant)
                    VerifiedRootReply("codex", request.inputs.run_id, "01a222b9-5091-7370-844d-ccc58ab35139",
                                      ("app-server", "t1"), ("m1",), "ok", 2)
                    ctrl = FakeControl()
                    request.observers.control(ctrl)
                    request.emit("question", {"request_id": "q1"}, ctrl)
                    request.emit("progress_note", {"text": "先读取 covey/core/locks.py"})
                    request.emit("tool", {"id": "s1", "name": "read", "detail": "covey/core/locks.py", "status": "running", "started_at": 1700000001})
                    request.emit("tool", {"id": "s1", "name": "read", "detail": "covey/core/locks.py", "status": "done", "started_at": 1700000001})
                    request.emit("token_usage", {"input_tokens": 1200, "output_tokens": 300, "cache_read_tokens": 800})
                    request.emit("turn_finished", {})
                    return RunResult("已定位并修复 `covey/core/locks.py` 的重入问题，单测全绿。", "sess-123", False)

            base_ctx = BridgeContext(
                profile=None,
                workspace_name="URM",
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=history_path,
                session_path=tdir / "session_id",
                sessions_dir=state / "sessions",
                model="claude/claude-opus-5-5[1m]",
                effort="high",
                timeout=0,
                backend_cmd=["claude"],
                skip_permissions=True,
                options={"tool_limit": "consult"},
            )
            claude_app = SimpleNamespace(
                spec=SimpleNamespace(name="claude"),
                submission=FakeSubmission(),
                steering=FakeSteering(),
                harness=SimpleNamespace(context=base_ctx, backend=FakeBackend()),
                models=SimpleNamespace(configured_context=lambda ctx: ctx),
            )
            env = SimpleNamespace(
                state_dir=state,
                runtime=SimpleNamespace(
                    owner_open_id="ou_owner",
                    jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                    log=lambda msg: None,
                ),
                topics=SimpleNamespace(apps={"claude": claude_app}, default="claude"),
            )

            participant = {
                "key": "claude:claude/claude-opus-5-5[1m]",
                "harness": "claude",
                "harness_title": "Claude Code",
                "model": "claude/claude-opus-5-5[1m]",
                "label": "Claude Opus 5.5 · routing group (1M context)",
                "effort": "high",
            }
            sub_id = "at-testop-1"
            init_rec = {
                "thread_id": sub_id,
                "topic_id": topic_id,
                "parent_thread_id": "",
                "parent_agent_id": "",
                "name": f"@{participant['label']}",
                "agent_path": participant["key"],
                "role": "subagent",
                "depth": 1,
                "model": participant["model"],
                "model_name": f"Claude Code · {participant['label']}",
                "task": "@Claude Opus 5.5 帮我直接修掉锁重入并跑单测",
                "rollout_path": "",
                "status": "preparing",
                "started_at": 1700000000,
                "last_activity_at": 1700000000,
                "ended_at": 0,
                "tokens": {"input": 0, "output": 0, "cache_read": 0, "total": 0},
                "recent_steps": [],
                "step_count": 0,
                "conclusion": "",
                "artifacts": [],
                "reported_to_parent_at": 0,
                "source": "invited",
            }
            core_subagents.save_invited_subagent(state, init_rec, [{"role": "owner", "status": "done", "body": init_rec["task"], "thinking": [], "tool_calls": [], "started_at": 1700000000, "ended_at": 1700000000}])

            touches: list[int] = []
            app_mc._run_subagents_batch_bg(
                env,
                claude_app,
                state,
                "oc_chat",
                topic_id,
                "排查锁重入",
                workdir,
                "ou_owner",
                "testop",
                init_rec["task"],
                [participant],
                [init_rec],
                [app_mc.threading.Event()],
                lambda: touches.append(1),
            )

            self.assertEqual(len(rejected_questions), 1)
            cards, turns_map = core_subagents.sync_topic_subagents(state, topic_id, set())
            self.assertEqual(len(cards), 1)
            self.assertEqual(cards[0]["status"], "completed")
            self.assertEqual(cards[0]["step_count"], 1)
            self.assertEqual(cards[0]["tokens"]["total"], 1500)
            self.assertIn("covey/core/locks.py", cards[0]["conclusion"])
            self.assertIn("covey/core/locks.py", cards[0]["artifacts"])
            self.assertEqual(len(turns_map.get(sub_id) or []), 2)
            self.assertEqual(turns_map[sub_id][1]["tool_calls"][0]["name"], "读取文件")
            self.assertEqual(len(enqueued), 1)
            self.assertTrue(enqueued[0]["msg_id"].startswith("web-"), enqueued[0]["msg_id"])
            self.assertIn("Claude Opus 5.5", enqueued[0]["text"])
            self.assertIn("covey/core/locks.py", enqueued[0]["text"])
            # Already marked reported_to_parent_at so prompt_block does not duplicate it
            self.assertEqual(core_subagents.prompt_block(state, topic_id, set()), "")

    def test_stop_invited_subagent_marks_interrupted(self) -> None:
        from covey.core import subagents as core_subagents

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            topic_id = "topic_stop_sub"
            rec = {
                "thread_id": "at-stopop-1",
                "topic_id": topic_id,
                "name": "@Gemini 4 Carbon",
                "model": "gemini-4-carbon",
                "model_name": "Antigravity · Gemini 4 Carbon",
                "status": "running",
                "started_at": 1700000000,
                "last_activity_at": 1700000005,
                "ended_at": 0,
                "source": "invited",
            }
            core_subagents.save_invited_subagent(state, rec, [])
            self.assertIn(topic_id, core_subagents.active_topic_ids(state))
            stopped_count = app_mc.stop_topic_subagents(state, topic_id)
            self.assertEqual(stopped_count, 1)
            self.assertNotIn(topic_id, core_subagents.active_topic_ids(state))
            cards, _ = core_subagents.sync_topic_subagents(state, topic_id, set())
            self.assertEqual(cards[0]["status"], "interrupted")


if __name__ == "__main__":
    unittest.main()
