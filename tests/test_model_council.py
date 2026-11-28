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

    def test_failed_subagent_hands_over_what_it_changed_and_keeps_newest_steps(self) -> None:
        from covey.core import subagents as core_subagents
        from covey.core.harness import RunResult

        class TimedOutBackend:
            def run(self, request):
                for n in range(1, 66):
                    request.emit("tool", {"id": f"r{n}", "name": "read", "detail": f"web/read{n}.tsx", "status": "done"})
                request.emit("tool", {"id": "e1", "name": "edit", "detail": "web/a.tsx", "status": "done"})
                request.emit("tool", {"id": "e2", "name": "修改文件", "detail": "web/b.tsx, web/a.tsx", "status": "done"})
                request.emit("tool", {"id": "e3", "name": "edit", "detail": "web/refused.tsx", "status": "failed"})
                request.emit("tool", {"id": "e4", "name": "write", "detail": "web/half.tsx", "status": "running"})
                return RunResult("", None, True, failure_detail="本轮任务已超时。任务执行时间已到。")

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), TimedOutBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-fail-1", part)
            app_mc._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "打磨交互", made.workdir, "ou_owner", "fail",
                rec["task"], [part], [rec], [app_mc.threading.Event()], None,
            )

            # A subagent that did not complete is handed over too, with what the Bridge saw it change.
            self.assertEqual([e["msg_id"] for e in made.enqueued], ["web-subagent-handoff-fail"])
            words = made.enqueued[0]["text"]
            self.assertIn("本轮任务已超时", words)
            for path in ("web/a.tsx", "web/b.tsx", "web/half.tsx"):
                self.assertIn(path, words)
            changed = next(line for line in words.splitlines() if line.startswith("结束前它的工具记录里改过这些文件"))
            self.assertNotIn("web/refused.tsx", changed)  # A refused edit changed nothing.
            self.assertIn("修改文件 web/refused.tsx（没成功）", words)
            self.assertIn("被拦的操作", words)

            saved = core_subagents.list_persisted(made.state, made.topic_id)[0]
            self.assertEqual(saved["status"], "failed")
            self.assertEqual(saved["touched_files"], ["web/a.tsx", "web/b.tsx", "web/half.tsx"])
            self.assertIn("web/a.tsx", saved["conclusion"])
            self.assertEqual(saved["step_count"], 69)
            calls = core_subagents.load_invited_turns(made.state, "at-fail-1")[1]["tool_calls"]
            self.assertEqual(len(calls), app_mc.KEPT_TOOL_CALLS)
            self.assertEqual(calls[-1]["id"], "e4")  # The newest are kept, not the first.
            self.assertEqual(calls[0]["id"], "r10")

    def test_batch_hands_over_who_ended_without_waiting_for_the_slowest(self) -> None:
        from covey.core.harness import RunResult

        release = app_mc.threading.Event()

        class TwoSpeedBackend:
            def run(self, request):
                if request.context.model == "slow-model":
                    release.wait(10)
                    return RunResult("慢的也查完了。", None, False)
                return RunResult("快的已修好 `web/fast.tsx`。", None, False)

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), TwoSpeedBackend())
            fast = made.participant("Fast", "fast-model")
            slow = made.participant("Slow", "slow-model")
            recs = [made.record("at-two-1", fast), made.record("at-two-2", slow)]
            with patch.object(app_mc, "HANDOFF_GRACE", 0.05):
                worker = app_mc.threading.Thread(
                    target=app_mc._run_subagents_batch_bg,
                    args=(made.env, made.app, made.state, "oc_chat", made.topic_id, "两个一起", made.workdir, "ou_owner",
                          "two", "一起看看", [fast, slow], recs, [app_mc.threading.Event(), app_mc.threading.Event()], None),
                )
                worker.start()
                try:
                    deadline = app_mc.time.monotonic() + 10
                    while not made.enqueued and app_mc.time.monotonic() < deadline:
                        app_mc.time.sleep(0.02)
                    self.assertEqual(len(made.enqueued), 1)  # The fast one's, while the slow one still runs.
                    first = made.enqueued[0]
                    self.assertEqual(first["msg_id"], "web-subagent-handoff-two")
                    self.assertIn("web/fast.tsx", first["text"])
                    self.assertIn("仍在运行的子 Agent：`@Slow`", first["text"])
                    self.assertNotIn("慢的也查完了", first["text"])
                finally:
                    release.set()
                    worker.join(15)
            self.assertFalse(worker.is_alive())
            self.assertEqual([e["msg_id"] for e in made.enqueued], ["web-subagent-handoff-two", "web-subagent-handoff-two-2"])
            second = made.enqueued[1]["text"]
            self.assertIn("慢的也查完了", second)
            self.assertIn("其余受邀子 Agent 也已结束", second)
            self.assertNotIn("web/fast.tsx", second)

    def test_stopped_subagents_wake_nobody(self) -> None:
        from covey.core.harness import JobCancelled

        class StoppedBackend:
            def run(self, request):
                raise JobCancelled("任务已停止")

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), StoppedBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-stop-1", part)
            app_mc._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "停掉", made.workdir, "ou_owner", "stop",
                rec["task"], [part], [rec], [app_mc.threading.Event()], None,
            )
            self.assertEqual(made.enqueued, [])

    def test_subagent_keeps_the_harness_permission_settings(self) -> None:
        from covey.core.harness import RunResult

        seen: list = []

        class Backend:
            def run(self, request):
                seen.append(request.context)
                return RunResult("看完了。", None, False)

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), Backend(), harness="codex", skip_permissions=False,
                            options={"sandbox": "workspace-write", "tool_limit": "consult"})
            part = made.participant("GPT-6.2 Astra", "gpt-6.2-astra")
            rec = made.record("at-perm-1", part)
            app_mc._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "权限", made.workdir, "ou_owner", "perm",
                rec["task"], [part], [rec], [app_mc.threading.Event()], None,
            )
            self.assertEqual(len(seen), 1)
            self.assertIs(seen[0].skip_permissions, False)
            self.assertEqual(seen[0].options, {"sandbox": "workspace-write"})

    def test_running_subagent_is_told_once_that_its_time_is_nearly_up(self) -> None:
        from covey.core.harness import RunResult

        told: list[str] = []
        heard = app_mc.threading.Event()

        class Control:
            supports_steer = True

            def steer(self, text, event_id):
                told.append(text)
                heard.set()

            def close(self):
                pass

        class SlowBackend:
            def run(self, request):
                request.observers.control(Control())
                heard.wait(10)
                return RunResult("收尾：改了 `web/a.tsx`。", None, False)

        with tempfile.TemporaryDirectory() as tmp, patch.object(app_mc, "SUBAGENT_TIMEOUT", 1), \
                patch.object(app_mc, "WRAP_UP_LEAD", 0.9):
            made = _invited(Path(tmp), SlowBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-wrap-1", part)
            app_mc._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "收尾", made.workdir, "ou_owner", "wrap",
                rec["task"], [part], [rec], [app_mc.threading.Event()], None,
            )
            self.assertEqual(len(told), 1)
            self.assertIn("时间提醒", told[0])
            self.assertEqual(len(made.enqueued), 1)

    def test_subagent_prompt_says_the_limit_and_what_to_do_when_refused(self) -> None:
        words = app_mc._subagent_prompt("Fast", "Codex", "话题", None, "", "", "看看交互", ["Fast"], 900)
        self.assertIn("限时约 15 分钟", words)
        self.assertIn("被拦的操作", words)
        self.assertIn("不要换写法绕过", words)
        self.assertEqual(app_mc._edit_paths("web/a.tsx, web/b.tsx\nweb/a.tsx"), ["web/a.tsx", "web/b.tsx"])
        self.assertEqual(app_mc._edit_paths("npm run build"), [])
        self.assertEqual(app_mc._edit_paths("/Users/x/My Docs/a.ts"), ["/Users/x/My Docs/a.ts"])
        self.assertEqual(app_mc._said_with_note("写" * 5000, "改过 a.ts")[-7:], "改过 a.ts")
        self.assertEqual(len(app_mc._said_with_note("写" * 5000, "")), 3000)


def _invited(root: Path, backend, *, harness: str = "claude", skip_permissions: bool = True, options: dict | None = None):
    """A topic, its Harness with ``backend`` and what was handed to its main model (``enqueued``), for the tests of the
    @-model subagents; ``participant`` and ``record`` make what start_model_subagents would."""
    from covey.core import subagents as core_subagents
    from covey.core.harness import BridgeContext

    state = root / "state"
    workdir = root / "repo"
    workdir.mkdir(parents=True, exist_ok=True)
    topic_id = "topic_invited_001"
    tdir = state / "topics" / topic_id
    tdir.mkdir(parents=True, exist_ok=True)
    history_path = tdir / "history.jsonl"
    history_path.write_text('{"role": "assistant", "content": "上一轮的回答"}\n', encoding="utf-8")
    enqueued: list[dict] = []

    class FakeSubmission:
        def event_context(self, _ctx, _evt):
            return SimpleNamespace(topic_id=topic_id, history_path=history_path)

        def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id=""):
            enqueued.append({"topic_id": where.topic_id, "text": text, "msg_id": msg_id})
            return SimpleNamespace(job_id=9100 + len(enqueued))

    class FakeSteering:
        def steer_stage(self, _job):
            return "ended"

    base_ctx = BridgeContext(
        profile=None,
        workspace_name="URM",
        default_workdir=workdir,
        workdir=workdir,
        state_dir=state,
        history_path=history_path,
        session_path=tdir / "session_id",
        sessions_dir=state / "sessions",
        model="some/model",
        effort="high",
        timeout=0,
        backend_cmd=[harness],
        skip_permissions=skip_permissions,
        options=dict(options or {}),
    )
    app = SimpleNamespace(
        spec=SimpleNamespace(name=harness),
        submission=FakeSubmission(),
        steering=FakeSteering(),
        harness=SimpleNamespace(context=base_ctx, backend=backend),
        models=SimpleNamespace(configured_context=lambda ctx: ctx),
    )
    env = SimpleNamespace(
        state_dir=state,
        runtime=SimpleNamespace(owner_open_id="ou_owner", jobs=SimpleNamespace(topic_jobs=lambda tid, chat: []),
                                log=lambda msg: None),
        topics=SimpleNamespace(apps={harness: app}, default=harness),
    )

    def participant(label: str, model: str) -> dict:
        return {"key": f"{harness}:{model}", "harness": harness, "harness_title": harness.title(), "model": model,
                "label": label, "effort": ""}

    def record(sub_id: str, part: dict) -> dict:
        rec = {
            "thread_id": sub_id, "topic_id": topic_id, "parent_thread_id": "", "parent_agent_id": "",
            "name": f"@{part['label']}", "agent_path": part["key"], "role": "subagent", "depth": 1, "model": part["model"],
            "model_name": f"{part['harness_title']} · {part['label']}", "task": "整体看一下交互和移动端", "rollout_path": "",
            "status": "preparing", "started_at": 1700000000, "last_activity_at": 1700000000, "ended_at": 0,
            "tokens": {"input": 0, "output": 0, "cache_read": 0, "total": 0}, "recent_steps": [], "step_count": 0,
            "conclusion": "", "artifacts": [], "reported_to_parent_at": 0, "source": "invited",
        }
        core_subagents.save_invited_subagent(state, rec, [{"role": "owner", "status": "done", "body": rec["task"],
                                                           "thinking": [], "tool_calls": [], "started_at": 1700000000,
                                                           "ended_at": 1700000000}])
        return rec

    return SimpleNamespace(env=env, app=app, state=state, workdir=workdir, topic_id=topic_id, enqueued=enqueued,
                           participant=participant, record=record)


if __name__ == "__main__":
    unittest.main()
