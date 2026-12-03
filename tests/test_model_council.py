"""Tests for in-topic multi-model council persistence, two-round orchestration, synthesis handoff, and stop."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import model_council as app_mc
from covey.core import model_council as core_mc
from covey.core import project_memory, projects
from covey.core.history_storage import append_history

from support.records import write_topic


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

    def test_outbox_settles_synthesis_from_the_job_record_and_never_revives_a_stopped_council(self):
        from covey.app.unified import OUTBOX_STEPS
        from support.records import write_job
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic = 'topic1'
            ctx = SimpleNamespace(state_dir=state)
            runtime = SimpleNamespace(log=lambda _: None)
            gateway = SimpleNamespace(runtime=runtime)
            step = next((f for f in OUTBOX_STEPS if f.__name__ == 'settle_syntheses'), None)
            self.assertIsNotNone(step)
            for i, (status, end) in enumerate([('done', 'done'), ('continued', 'done'), ('failed', 'failed'),
                                               ('cancelled', 'stopped'), ('interrupted', 'failed')], 1):
                with self.subTest(status=status):
                    cid = f'mc-test-{i}'
                    rec = dict(id=cid, topic_key=topic, entries=[], status='synthesizing', stage='synthesizing', synth_job_id=str(i))
                    core_mc.save_council(state, topic, rec)
                    mid = 'web-council-synth-' + cid
                    write_job(state, mid, topic_id=topic, job_id=i, message_id=mid, status='running')
                    app_mc.watch_synthesis(state, topic, cid)
                    step(gateway, ctx)
                    self.assertEqual(core_mc.load_council(state, topic, cid)['status'], 'synthesizing')
                    write_job(state, mid, status='waiting_user' if status=='continued' else status)
                    if status == 'continued':
                        step(gateway, ctx)
                        self.assertEqual(core_mc.load_council(state, topic, cid)['status'], 'synthesizing')
                        write_job(state, mid, status=status)
                    step(gateway, ctx)
                    saved = core_mc.load_council(state, topic, cid)
                    self.assertEqual((saved['status'], saved['stage']), (end, end))
                    self.assertGreater(saved['ended_at'], 0)
                    core_mc.save_council(state, topic, rec)  # An earlier writer's late snapshot.
                    self.assertEqual(core_mc.load_council(state, topic, cid), saved)

    def test_cold_start_reconciles_the_old_synthesis_and_interrupts_only_orphan_invites(self):
        from covey.app.job_dispatch import JobDispatch
        from covey.core import subagents
        from support.records import write_job
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as tmp:
            state, topic = Path(tmp), 'topic1'
            ctx = SimpleNamespace(state_dir=state)
            gateway = SimpleNamespace(topics=None, apps={}, close_retired_jobs=Mock(), release_started_launches=Mock(),
                                      runtime=SimpleNamespace(log=Mock(), in_runner=False))
            cid = 'mc-old'
            core_mc.save_council(state, topic, dict(id=cid, topic_key=topic, status='synthesizing', synth_job_id='15'))
            mid = 'council-synth-' + cid  # Before the web-prefixed message ids.
            write_job(state, mid, topic_id=topic, job_id=15, message_id=mid, status='continued')
            for sid, status, source in [('orphan', 'running', 'invited'), ('live', 'preparing', 'invited'),
                                        ('native', 'running', 'rollout'), ('finished', 'completed', 'invited')]:
                row = dict(thread_id=sid, topic_id=topic, source=source, status=status, conclusion='kept')
                subagents._write_json_atomic(state/'subagents'/f'{sid}.json', row)
                subagents._write_json_atomic(state/'subagents'/f'{sid}.turns.json', {'turns': [dict(role='agent', status='running', body='partial')]})
            with patch.dict(app_mc._SUBAGENT_STOPS, {'live': app_mc.threading.Event()}), \
                    patch('covey.app.job_dispatch.recover_worktree_launches'), patch('covey.app.detached.adopt_runners'), \
                    patch('covey.app.detached.queue_stranded'), patch('covey.app.detached.end_stranded'):
                JobDispatch.notify_stale_jobs(gateway, ctx)
                before = (state/'subagents/orphan.json').read_bytes()
                JobDispatch.notify_stale_jobs(gateway, ctx)
                self.assertEqual((state/'subagents/orphan.json').read_bytes(), before)
            self.assertEqual(core_mc.load_council(state, topic, cid)['status'], 'done')
            rows = {r['thread_id']: r for r in subagents.list_persisted(state)}
            self.assertEqual({k:v['status'] for k,v in rows.items()},
                             dict(orphan='interrupted', live='preparing', native='running', finished='completed'))
            self.assertEqual(rows['orphan']['conclusion'], 'kept')
            turn, = subagents.load_invited_turns(state, 'orphan')
            self.assertEqual((turn['status'], turn['body']), ('stopped','partial'))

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
            # The actual enqueue path registered the watch. The runner finalizes the job independently.
            from support.records import write_job
            from covey.app.unified import settle_syntheses
            mid = enqueued[0]['msg_id']
            write_job(state, mid, topic_id=topic_id, job_id=9001, message_id=mid, status='done')
            settle_syntheses(env, SimpleNamespace(state_dir=state))
            self.assertEqual(core_mc.load_council(state, topic_id, 'mc-test2')['status'], 'done')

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

    def test_handoff_message_id_is_its_own_job_key(self) -> None:
        # The batch id is a web op id cut to 24 characters: of a uuid that ends at a dash. The handoff's checkpoint
        # question is saved under the message id and found its job by key: a key without the dash never matched, and
        # its question card was never sent (#1958, #2167).
        from covey.core.harness import RunResult
        from covey.core.jobs import job_key

        class DoneBackend:
            def run(self, request):
                return RunResult("查完了。", None, False)

        batch_id = "a770a157-eb07-48ab-be0d-cf0123456789"[:24]
        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), DoneBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record(f"at-{batch_id}-1", part)
            app_mc._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "交接", made.workdir, "ou_owner", batch_id,
                rec["task"], [part], [rec], [app_mc.threading.Event()], None,
            )
            self.assertEqual([e["msg_id"] for e in made.enqueued], ["web-subagent-handoff-a770a157-eb07-48ab-be0d"])
            msg_id = made.enqueued[0]["msg_id"]
            self.assertEqual(job_key(msg_id, 0), msg_id)

    def test_codex_rollout_supplies_missing_steps_on_cancel_and_exception(self) -> None:
        import json
        from covey.core import subagents as core_subagents
        from covey.core.harness import JobCancelled

        for error, status, turn_status in ((JobCancelled('stopped'), 'interrupted', 'stopped'),
                                            (RuntimeError('backend failed'), 'failed', 'failed')):
            with self.subTest(status), tempfile.TemporaryDirectory() as tmp:
                rollout = Path(tmp) / 'rollout.jsonl'
                rows = [dict(type='response_item', payload=p) for p in (
                    dict(type='function_call', name='read', call_id='read-1', arguments='{}'),
                    dict(type='function_call_output', call_id='read-1', output='ok'),
                    dict(type='function_call', name='search', call_id='search-2', arguments='{}'),
                )]
                rollout.write_text(''.join(json.dumps(row) + '\n' for row in rows))

                class Backend:
                    def run(self, request):
                        request.observers.session('session-1')
                        raise error

                made = _invited(Path(tmp), Backend(), harness='codex')
                part = made.participant('Gateway', 'gateway/model')
                rec = made.record('at-rollout-1', part)
                with patch.object(app_mc, '_session_record', return_value=str(rollout)):
                    app_mc._run_subagents_batch_bg(made.env, made.app, made.state, 'oc_chat', made.topic_id, 'topic',
                        made.workdir, 'ou_owner', 'replay', rec['task'], [part], [rec], [app_mc.threading.Event()], None)
                saved = core_subagents.list_persisted(made.state, made.topic_id)[0]
                self.assertEqual((saved['status'], saved['step_count']), (status, 2))
                self.assertEqual([s['status'] for s in saved['recent_steps']], ['done', 'failed'])
                turn = core_subagents.load_invited_turns(made.state, rec['thread_id'])[1]
                self.assertEqual(turn['status'], turn_status)
                self.assertEqual([(t['id'], t['status']) for t in turn['tool_calls']],
                                 [('read-1', 'done'), ('search-2', 'failed')])
                self.assertEqual(len(made.enqueued), int(status == 'failed'))
                self.assertEqual(saved.get('end_reason'), 'error' if status == 'failed' else None)
                self.assertEqual(core_subagents.parse_rollout(rollout)['recent_steps'][-1]['status'], 'running')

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

    def test_stop_signals_the_subagent_process_group(self) -> None:
        # T86 体检第 4 条: stop_group(proc) was called without its grace, the TypeError was swallowed and no stop ever
        # signalled the run's process group.
        import subprocess
        import sys
        from covey.core import subagents as core_subagents

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            topic_id, sub_id = "topic_stop_proc", "at-stopproc-1"
            core_subagents.save_invited_subagent(state, {
                "thread_id": sub_id, "topic_id": topic_id, "name": "@Gemini 4 Carbon", "model": "gemini-4-carbon",
                "status": "running", "started_at": 1700000000, "last_activity_at": 1700000005, "ended_at": 0,
                "source": "invited",
            }, [])
            proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
            self.addCleanup(lambda: proc.poll() is None and proc.kill())
            with patch.dict(app_mc._SUBAGENT_PROCS, {sub_id: proc}), \
                    patch.dict(app_mc._TOPIC_SUBAGENTS, {topic_id: {sub_id}}):
                self.assertEqual(app_mc.stop_subagent(state, topic_id, sub_id), "已停止该子 Agent")
                proc.wait(timeout=10)  # Before the fix: TimeoutExpired, nothing signalled it.
                self.assertEqual(app_mc.live_subagents(topic_id), 0)
            self.assertIsNotNone(proc.returncode)
            saved = core_subagents.list_persisted(state, topic_id)[0]
            self.assertEqual(saved["status"], "interrupted")
            self.assertNotIn("end_reason", saved)

    def test_an_event_after_the_stop_does_not_write_it_back_as_running(self) -> None:
        from covey.core import subagents as core_subagents
        from covey.core.harness import JobCancelled

        begun, halted = app_mc.threading.Event(), app_mc.threading.Event()
        seen_after: list[str] = []

        with tempfile.TemporaryDirectory() as tmp:
            made = None

            class LateBackend:
                def run(self, request):
                    request.emit("tool", {"id": "s1", "name": "read", "detail": "a.py", "status": "running"})
                    begun.set()
                    request.inputs.cancel_event.wait(10)
                    halted.wait(10)  # The stop wrote its record.
                    request.emit("tool", {"id": "s2", "name": "read", "detail": "b.py", "status": "running"})
                    seen_after.append(core_subagents.list_persisted(made.state, made.topic_id)[0]["status"])
                    raise JobCancelled("任务已停止")

            made = _invited(Path(tmp), LateBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-late-1", part)
            sev = app_mc.threading.Event()
            with patch.dict(app_mc._SUBAGENT_STOPS, {"at-late-1": sev}):
                worker = app_mc.threading.Thread(
                    target=app_mc._run_subagents_batch_bg,
                    args=(made.env, made.app, made.state, "oc_chat", made.topic_id, "停掉", made.workdir, "ou_owner",
                          "late", rec["task"], [part], [rec], [sev], None),
                )
                worker.start()
                self.assertTrue(begun.wait(10))
                app_mc.stop_subagent(made.state, made.topic_id, "at-late-1")
                halted.set()
                worker.join(15)
            self.assertFalse(worker.is_alive())
            self.assertEqual(seen_after, ["interrupted"])
            saved = core_subagents.list_persisted(made.state, made.topic_id)[0]
            self.assertEqual(saved["status"], "interrupted")
            self.assertEqual(made.enqueued, [])

    def test_a_failed_subagent_says_why_and_each_says_its_time_limit(self) -> None:
        from covey.core import subagents as core_subagents
        from covey.core.harness import RunResult
        from covey.core.result import ExecutionOutcome

        cases = [
            ("claude-time", ExecutionOutcome("timed_out", "background_timeout"), "timeout"),
            ("codex-time", ExecutionOutcome("timed_out", "timeout"), "timeout"),
            ("limit", ExecutionOutcome("failed", "rate_limited"), "rate_limited"),
            ("odd", ExecutionOutcome("failed", "process_exit"), "error"),
            ("raised", None, "error"),
            ("done", "ok", None),
        ]
        for name, outcome, reason in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                class Backend:
                    def run(self, request, outcome=outcome):
                        if outcome is None:
                            raise RuntimeError("坏了")
                        if outcome == "ok":
                            return RunResult("做完了。", None, False)
                        return RunResult("", None, True, outcome=outcome)

                made = _invited(Path(tmp), Backend())
                part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
                rec = made.record(f"at-why-{name}", part)
                app_mc._run_subagents_batch_bg(
                    made.env, made.app, made.state, "oc_chat", made.topic_id, "为什么", made.workdir, "ou_owner", name,
                    rec["task"], [part], [rec], [app_mc.threading.Event()], None,
                )
                cards, _ = core_subagents.sync_topic_subagents(made.state, made.topic_id, set())
                self.assertEqual(cards[0]["status"], "completed" if reason is None else "failed")
                self.assertEqual(cards[0].get("end_reason"), reason)
                self.assertEqual(cards[0]["time_limit"], app_mc.SUBAGENT_TIMEOUT)

        self.assertEqual(app_mc.end_reason("settle_timeout"), "timeout")
        self.assertEqual(app_mc.end_reason("", "timed_out"), "timeout")
        self.assertEqual(app_mc.end_reason("stopped"), "error")
        self.assertEqual(app_mc.end_reason("server_fault", "failed"), "server_fault")

    def test_the_batch_holds_the_queue_until_it_handed_over(self) -> None:
        from covey.core.harness import RunResult

        held: list[bool] = []

        class Backend:
            def run(self, request):
                held.append(app_mc.holds_queue(made.topic_id))
                return RunResult("查完了。", None, False)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(app_mc._TOPIC_BATCHES, {}, clear=True), \
                patch.dict(app_mc._TOPIC_SUBAGENTS, {}, clear=True):
            made = _invited(Path(tmp), Backend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-hold-1", part)
            app_mc._TOPIC_BATCHES[made.topic_id] = 1  # As start_model_subagents counts the batch it starts.

            def hand_over(*args, **kwargs):
                held.append(app_mc.holds_queue(made.topic_id))  # The handover is made while the queue is held.
                return True

            with patch.object(app_mc, "_hand_over", hand_over):
                app_mc._run_subagents_batch_bg(
                    made.env, made.app, made.state, "oc_chat", made.topic_id, "交接", made.workdir, "ou_owner", "hold",
                    rec["task"], [part], [rec], [app_mc.threading.Event()], None,
                )
            self.assertEqual(held, [True, True])
            self.assertFalse(app_mc.holds_queue(made.topic_id))

    def test_a_handover_that_must_be_queued_goes_before_what_the_owner_queued(self) -> None:
        from covey.core import queued_inputs

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), None)
            made.env.runtime.jobs = SimpleNamespace(topic_jobs=lambda tid, chat: [SimpleNamespace(job_id=5)])
            made.app.steering.steer_stage = lambda job: "paused"
            queued_inputs.enqueue_item(made.state, made.topic_id, "q-owner", "主人排着的话")
            finished = [{"thread_id": "at-q-1", "label": "Fast", "harness_title": "Codex", "status": "completed",
                         "conclusion": "查完了。", "artifacts": [], "touched_files": [], "rollout_path": ""}]
            self.assertTrue(app_mc._hand_over(made.env, made.app, made.state, "oc_chat", made.topic_id, "ou_owner", "看看",
                                              finished, [], "web-subagent-handoff-q", False, None))
            ids = [i["id"] for i in queued_inputs.list_items(made.state, made.topic_id)]
            self.assertEqual(ids, ["q-web-subagent-handoff-q", "q-owner"])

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


PID, CHAT, TOPIC = "a1b2c3d4e5f6", "oc_chat", "ab" * 8
MEMORY_ON = {projects.ENV: "1", projects.MEMORY_ENV: "1"}


class CouncilFactsAndHistoryTest(unittest.TestCase):
    """The facts an invited model gets carry the project's memory as an ordinary member turn reads it; the question is said once."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"

    def seed(self, *, redaction: bool = False) -> None:
        with patch.dict(os.environ, MEMORY_ON):
            projects.create(self.state, projects.new_record(chat_id=CHAT, name="迁移账单", goal="按年迁", project_id=PID))
            write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, project=projects.project_field(PID, projects.MEMBER),
                        **({"redaction": True} if redaction else {}))
            project_memory.add(self.state, PID, "先迁 2024 年", "decision", "owner_answer")
            project_memory.add(self.state, PID, "接口叫 bill_v2", "fact", "lead")
            gone, _ = project_memory.add(self.state, PID, "旧接口叫 bill_v1", "fact", "lead")
            project_memory.delete(self.state, PID, gone["id"])
            project_memory.add(self.state, PID, "客户名单 ACME", "fact", "lead", redacted=True)
            project_memory.set_style(self.state, PID, "回答用表格")

    def facts(self, env: dict) -> str:
        with patch.dict(os.environ, env):
            for key in MEMORY_ON:
                if key not in env:
                    os.environ.pop(key, None)
            return app_mc._local_topic_facts(self.state, TOPIC)

    def test_facts_carry_the_live_project_memory_and_not_a_deleted_line(self) -> None:
        self.seed()
        text = self.facts(MEMORY_ON)
        self.assertIn("- 所属专项：迁移账单", text)
        self.assertIn("- 专项共享记忆：", text)
        self.assertIn("先迁 2024 年", text)
        self.assertIn("接口叫 bill_v2", text)
        self.assertLess(text.index("先迁 2024 年"), text.index("接口叫 bill_v2"))
        self.assertNotIn("bill_v1", text)
        self.assertNotIn("回答用表格", text)  # the style line is left out, as memory_rows does

    def test_facts_carry_no_project_memory_with_the_switches_off(self) -> None:
        self.seed()
        for env in ({}, {projects.ENV: "1"}, {projects.MEMORY_ENV: "1"}):
            with self.subTest(env=env), patch.object(project_memory, "live", side_effect=AssertionError("read")):
                self.assertNotIn("专项共享记忆", self.facts(env))

    def test_a_redacted_line_is_never_leaked_into_unredacted_facts(self) -> None:
        self.seed()
        self.assertNotIn("ACME", self.facts(MEMORY_ON))
        write_topic(self.state, topic_id=TOPIC, chat_id=CHAT, project=projects.project_field(PID, projects.MEMBER),
                    redaction=True)
        text = self.facts(MEMORY_ON)
        self.assertNotIn("ACME", text)
        self.assertIn("先迁 2024 年", text)

    def test_redacted_topic_refuses_council_and_model_subagents_fail_closed(self) -> None:
        self.seed(redaction=True)
        app = SimpleNamespace(submission=SimpleNamespace(), harness=SimpleNamespace(context=SimpleNamespace()))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(owner_open_id="ou_owner", log=lambda msg: None,
                                                                            jobs=SimpleNamespace(topic_jobs=lambda *a: [])))
        with self.assertRaisesRegex(ValueError, "敏感词脱敏"):
            app_mc.start_council(env, app, self.state, CHAT, TOPIC, "op-red-1",
                                 {"text": "看看方案", "models": ["codex:gpt"]})
        with self.assertRaisesRegex(ValueError, "敏感词脱敏"):
            app_mc.start_model_subagents(env, app, self.state, CHAT, TOPIC, "op-red-2",
                                         "看看代码", ["codex:gpt"])
        self.assertFalse((self.state / "topics" / TOPIC / "history.jsonl").exists())
        # Corrupt topic.json: fail closed rather than leaking plaintext.
        (self.state / "topics" / TOPIC / "topic.json").write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "脱敏配置无法读取"):
            app_mc.start_council(env, app, self.state, CHAT, TOPIC, "op-red-3",
                                 {"text": "看看方案", "models": ["codex:gpt"]})
        with self.assertRaisesRegex(ValueError, "脱敏配置无法读取"):
            app_mc.start_model_subagents(env, app, self.state, CHAT, TOPIC, "op-red-4",
                                         "看看代码", ["codex:gpt"])

    def test_background_council_and_subagent_also_block_redacted_topic(self) -> None:
        self.seed(redaction=True)
        app = SimpleNamespace(submission=SimpleNamespace(
            enqueue_chat_job=lambda *a, **k: self.fail("should not enqueue")),
            harness=SimpleNamespace(context=SimpleNamespace()))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(owner_open_id="ou_owner", log=lambda msg: None,
                                                                            jobs=SimpleNamespace(topic_jobs=lambda *a: [])))
        rec = core_mc.make_council(council_id="mc-red", topic_id=TOPIC, message_id="web-red", prompt="秘密内容", rounds=1,
                                   participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex",
                                                  "model": "gpt", "label": "GPT"}])
        core_mc.save_council(self.state, TOPIC, rec)
        with patch.object(app_mc, "ask_council_model", side_effect=AssertionError("must not call model")):
            app_mc._run_council_bg(env, app, self.state, CHAT, TOPIC, "脱敏", None, "ou_owner", rec,
                                   app_mc.threading.Event(), None)
        saved = core_mc.load_council(self.state, TOPIC, "mc-red")
        self.assertEqual(saved["status"], "failed")
        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), SimpleNamespace(run=lambda *a, **k: self.fail("must not run backend")))
            write_topic(made.state, topic_id=made.topic_id, chat_id="oc_chat", redaction=True)
            part = made.participant("Fast", "gpt")
            sub_rec = made.record("at-red-1", part)
            out = app_mc._run_one_invited_subagent(
                made.env, made.state, made.topic_id, "脱敏", made.workdir, "", "", "秘密任务",
                part, ["Fast"], sub_rec, app_mc.threading.Event(), None,
            )
            self.assertEqual(out["status"], "failed")
            self.assertIn("敏感词脱敏", out["conclusion"])

    def run_council(self, *, later: str = "") -> list[str]:
        history = self.state / "topics" / TOPIC / "history.jsonl"
        history.parent.mkdir(parents=True, exist_ok=True)
        append_history(history, "assistant", "初版方案：直接覆盖目标文件")
        question = "评审上面的覆盖写入方案"
        append_history(history, "user", question, {"message_id": "web-q1", "chat_id": CHAT})
        if later:
            append_history(history, "user", later, {"message_id": "om_later", "chat_id": CHAT})
        app = SimpleNamespace(submission=SimpleNamespace(
            enqueue_chat_job=lambda *a, **k: SimpleNamespace(job_id=1)), harness=SimpleNamespace(context=SimpleNamespace()))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(owner_open_id="ou_owner", log=lambda msg: None,
                                                                            jobs=SimpleNamespace(topic_jobs=lambda *a: [])))
        rec = core_mc.make_council(council_id="mc-q1", topic_id=TOPIC, message_id="web-q1", prompt=question, rounds=1,
                                   participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex",
                                                  "model": "gpt", "label": "GPT"}], angle="balanced")
        core_mc.save_council(self.state, TOPIC, rec)
        asked: list[str] = []

        def fake_ask(_env, _state, harness, model, system, prompt, *, workdir=None, timeout=180):
            asked.append(system + "\n" + prompt)
            return True, "意见：加校验", ""

        with patch.object(app_mc, "ask_council_model", side_effect=fake_ask):
            app_mc._run_council_bg(env, app, self.state, CHAT, TOPIC, "方案", None, "ou_owner", rec,
                                   app_mc.threading.Event(), None)
        self.assertTrue(asked)
        return asked

    def test_the_question_is_said_once_in_the_council_prompt(self) -> None:
        for text in self.run_council():
            self.assertEqual(text.count("评审上面的覆盖写入方案"), 1)
            self.assertIn("初版方案：直接覆盖目标文件", text)

    def test_a_message_that_came_in_after_the_question_is_not_dropped(self) -> None:
        for text in self.run_council(later="顺便看看回滚"):
            self.assertIn("顺便看看回滚", text)
            self.assertIn("初版方案：直接覆盖目标文件", text)

    def test_recover_on_start_stops_orphan_running_council_and_facts_read_real_checkpoint_keys(self) -> None:
        import json
        from covey.core.jobs import job_key, upsert_job_record

        rec = core_mc.make_council(
            council_id="mc-orphan-run", topic_id=TOPIC, message_id="web-or1", prompt="讨论", rounds=1,
            participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex", "model": "gpt", "label": "GPT"}],
        )
        core_mc.save_council(self.state, TOPIC, rec)
        self.assertIn(TOPIC, core_mc.active_topic_ids(self.state))
        gw = SimpleNamespace(runtime=SimpleNamespace(in_runner=False, log=lambda *a: None))
        app_mc.recover_on_start(gw, SimpleNamespace(state_dir=self.state))
        recovered = core_mc.load_council(self.state, TOPIC, "mc-orphan-run")
        self.assertEqual(recovered["status"], "stopped")
        self.assertNotIn(TOPIC, core_mc.active_topic_ids(self.state))

        # _local_topic_facts must read real delivery keys (commit/deployed/verified) and step['state'] == 'done'.
        upsert_job_record(self.state, job_key("m-cp", 12), job_id=12, message_id="m-cp", topic_id=TOPIC,
                          chat_id=CHAT, status="done")
        cp_path = self.state / "checkpoints" / (job_key("m-cp", 12) + ".json")
        cp_path.parent.mkdir(parents=True, exist_ok=True)
        cp_path.write_text(json.dumps({
            "phase": "完成",
            "delivery": {"commit": "abcdef123456", "deployed": "gen410", "verified": "46/46 OK"},
            "steps": [{"title": "修完脱敏防线", "state": "done"}, {"title": "待部署", "state": "todo"}],
        }, ensure_ascii=False), encoding="utf-8")
        facts = app_mc._local_topic_facts(self.state, TOPIC)
        self.assertIn("abcdef123456", facts)
        self.assertIn("gen410", facts)
        self.assertIn("46/46 OK", facts)
        self.assertIn("修完脱敏防线", facts)

    def test_handover_only_marks_reported_after_delivery_and_stop_race_stays_interrupted(self) -> None:
        from covey.core import subagents as core_subagents

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), SimpleNamespace(run=lambda *a, **k: (_ for _ in ()).throw(RuntimeError("killed"))))
            part = made.participant("Fast", "gpt")
            rec = made.record("at-fail-handover", part)
            rec["status"] = "completed"
            core_subagents.save_invited_subagent(made.state, rec, [])
            made.app.submission.enqueue_chat_job = lambda *a, **k: None
            finished = [{"thread_id": "at-fail-handover", "label": "Fast", "harness_title": "Codex",
                         "status": "completed", "conclusion": "结果", "artifacts": [], "rollout_path": ""}]
            ok = app_mc._hand_over(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "ou_owner", "问",
                finished, [], "web-h-fail", False, None,
            )
            self.assertFalse(ok)
            saved = core_subagents.list_persisted(made.state, made.topic_id)[0]
            self.assertEqual(saved["reported_to_parent_at"], 0)

            # Exception raised after stop_event is set must still settle as interrupted, not failed.
            stop_ev = app_mc.threading.Event()
            def raise_after_stop(request):
                stop_ev.set()
                raise RuntimeError("broken pipe on SIGTERM")
            made2 = _invited(Path(tmp) / "s2", SimpleNamespace(run=raise_after_stop))
            rec2 = made2.record("at-stop-err", part)
            out = app_mc._run_one_invited_subagent(
                made2.env, made2.state, made2.topic_id, "停", made2.workdir, "", "", "干活",
                part, ["Fast"], rec2, stop_ev, None,
            )
            self.assertEqual(out["status"], "interrupted")

    def test_council_and_model_subagents_reject_mutual_concurrency(self) -> None:
        self.seed(redaction=False)
        app = SimpleNamespace(submission=SimpleNamespace(), harness=SimpleNamespace(context=SimpleNamespace()))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(owner_open_id="ou_owner", log=lambda msg: None,
                                                                            jobs=SimpleNamespace(topic_jobs=lambda *a: [])))
        with patch.dict(app_mc._TOPIC_BATCHES, {TOPIC: 1}, clear=True):
            with self.assertRaisesRegex(ValueError, "子 Agent"):
                app_mc.start_council(env, app, self.state, CHAT, TOPIC, "op-c-busy",
                                     {"text": "讨论", "models": ["codex:gpt"]})
        rec = core_mc.make_council(
            council_id="mc-active-1", topic_id=TOPIC, message_id="web-a1", prompt="讨论", rounds=1,
            participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex", "model": "gpt", "label": "GPT"}],
        )
        core_mc.save_council(self.state, TOPIC, rec)
        with self.assertRaisesRegex(ValueError, "多模型讨论"):
            app_mc.start_model_subagents(env, app, self.state, CHAT, TOPIC, "op-s-busy", "查代码", ["codex:gpt"])


if __name__ == "__main__":
    unittest.main()
