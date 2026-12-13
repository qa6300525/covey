"""Tests for in-topic multi-model council persistence, two-round orchestration, synthesis handoff, and stop."""
from __future__ import annotations

import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import council_shared, invited_subagents as app_sub, model_council as app_mc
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
                                      runtime=SimpleNamespace(log=Mock(), in_runner=False, adopted_keys=set()))
            cid = 'mc-old'
            core_mc.save_council(state, topic, dict(id=cid, topic_key=topic, status='synthesizing', synth_job_id='15'))
            mid = 'council-synth-' + cid  # Before the web-prefixed message ids.
            write_job(state, mid, topic_id=topic, job_id=15, message_id=mid, status='continued')
            for sid, status, source in [('orphan', 'running', 'invited'), ('live', 'preparing', 'invited'),
                                        ('native', 'running', 'rollout'), ('finished', 'completed', 'invited')]:
                row = dict(thread_id=sid, topic_id=topic, source=source, status=status, conclusion='kept')
                subagents._write_json_atomic(state/'subagents'/f'{sid}.json', row)
                subagents._write_json_atomic(state/'subagents'/f'{sid}.turns.json', {'turns': [dict(role='agent', status='running', body='partial')]})
            with patch.dict(app_sub._SUBAGENT_STOPS, {'live': app_mc.threading.Event()}), \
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

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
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

                def enqueue_chat_job(self, where, text, chat, msg_id, *, prompt_content="", sender_id="", source=None):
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



    def test_stopped_subagents_wake_nobody(self) -> None:
        from covey.core.harness import JobCancelled

        class StoppedBackend:
            def run(self, request):
                raise JobCancelled("任务已停止")

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), StoppedBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-stop-1", part)
            app_sub._run_subagents_batch_bg(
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
            app_sub._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "权限", made.workdir, "ou_owner", "perm",
                rec["task"], [part], [rec], [app_mc.threading.Event()], None,
            )
            self.assertEqual(len(seen), 1)
            self.assertIs(seen[0].skip_permissions, False)
            self.assertEqual(seen[0].options, {"sandbox": "workspace-write"})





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
            return council_shared.local_topic_facts(self.state, TOPIC)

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
            app_sub.start_model_subagents(env, app, self.state, CHAT, TOPIC, "op-red-2",
                                         "看看代码", ["codex:gpt"])
        self.assertFalse((self.state / "topics" / TOPIC / "history.jsonl").exists())
        # Corrupt topic.json: fail closed rather than leaking plaintext.
        (self.state / "topics" / TOPIC / "topic.json").write_text("{broken", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "脱敏配置无法读取"):
            app_mc.start_council(env, app, self.state, CHAT, TOPIC, "op-red-3",
                                 {"text": "看看方案", "models": ["codex:gpt"]})
        with self.assertRaisesRegex(ValueError, "脱敏配置无法读取"):
            app_sub.start_model_subagents(env, app, self.state, CHAT, TOPIC, "op-red-4",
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
            out = app_sub._run_one_invited_subagent(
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
        facts = council_shared.local_topic_facts(self.state, TOPIC)
        self.assertIn("abcdef123456", facts)
        self.assertIn("gen410", facts)
        self.assertIn("46/46 OK", facts)
        self.assertIn("修完脱敏防线", facts)


    def test_council_and_model_subagents_reject_mutual_concurrency(self) -> None:
        self.seed(redaction=False)
        app = SimpleNamespace(submission=SimpleNamespace(), harness=SimpleNamespace(context=SimpleNamespace()))
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(owner_open_id="ou_owner", log=lambda msg: None,
                                                                            jobs=SimpleNamespace(topic_jobs=lambda *a: [])))
        with patch.dict(app_sub._TOPIC_BATCHES, {TOPIC: 1}, clear=True):
            with self.assertRaisesRegex(ValueError, "子 Agent"):
                app_mc.start_council(env, app, self.state, CHAT, TOPIC, "op-c-busy",
                                     {"text": "讨论", "models": ["codex:gpt"]})
        rec = core_mc.make_council(
            council_id="mc-active-1", topic_id=TOPIC, message_id="web-a1", prompt="讨论", rounds=1,
            participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex", "model": "gpt", "label": "GPT"}],
        )
        core_mc.save_council(self.state, TOPIC, rec)
        with self.assertRaisesRegex(ValueError, "多模型讨论"):
            app_sub.start_model_subagents(env, app, self.state, CHAT, TOPIC, "op-s-busy", "查代码", ["codex:gpt"])

    def test_custom_moderator_cold_restart_falls_back_to_awaiting_owner_and_refreshes_card(self) -> None:
        self.seed(redaction=False)
        rec = core_mc.make_council(
            council_id="mc-custom-mod-cold",
            topic_id=TOPIC,
            message_id="web-cm-1",
            prompt="自定义主持人冷重启测试",
            rounds=1,
            mode="chatroom",
            participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex", "model": "gpt", "label": "GPT"}],
            moderator_custom=True,
            moderator_harness="agy",
            moderator_model="gemini-4-neon-low",
            moderator_label="Gemini 4 Neon",
        )
        core_mc.append_message(
            rec,
            role="guest",
            speaker_key="codex:gpt",
            speaker_label="GPT",
            harness="codex",
            stage="opening",
            rnd=1,
            status="done",
            body="这是已完成的一轮嘉宾发言。",
        )
        rec["status"] = "synthesizing"
        rec["stage"] = "synthesizing"
        core_mc.save_council(self.state, TOPIC, rec)

        refreshed: list[tuple[str, str, bool]] = []
        cards = SimpleNamespace(refresh=lambda ctx, tid, cid, create=False: refreshed.append((tid, cid, create)))
        touched: list[str] = []
        ctx = SimpleNamespace(state_dir=self.state)
        gateway = SimpleNamespace(
            runtime=SimpleNamespace(in_runner=False, log=lambda _msg: None),
            council_cards=cards,
            web_touch=touched.append,
            topics=None,
        )
        app_mc.recover_on_start(gateway, ctx)
        after = core_mc.load_council(self.state, TOPIC, "mc-custom-mod-cold")
        self.assertIsNotNone(after)
        self.assertEqual(after["status"], "awaiting_owner")
        self.assertEqual(after["stage"], "awaiting_owner")
        self.assertIn("重启", str(after.get("error") or ""))
        self.assertNotIn("ended_at", after)
        self.assertEqual(refreshed, [(TOPIC, "mc-custom-mod-cold", False)])
        self.assertEqual(touched, [TOPIC])

    def test_default_synthesis_enqueue_exception_recovers_instead_of_orphan_synthesizing(self) -> None:
        import threading
        self.seed(redaction=False)
        rec = core_mc.make_council(
            council_id="mc-synth-exc",
            topic_id=TOPIC,
            message_id="web-se-1",
            prompt="入队异常兜底测试",
            rounds=1,
            mode="chatroom",
            participants=[{"key": "codex:gpt", "harness": "codex", "harness_title": "Codex", "model": "gpt", "label": "GPT"}],
        )
        core_mc.append_message(
            rec,
            role="guest",
            speaker_key="codex:gpt",
            speaker_label="GPT",
            harness="codex",
            stage="opening",
            rnd=1,
            status="done",
            body="已完成嘉宾发言。",
        )
        rec["status"] = "awaiting_owner"
        rec["stage"] = "awaiting_owner"
        core_mc.save_council(self.state, TOPIC, rec)

        class BrokenSubmission:
            def event_context(self, _ctx, _evt):
                return SimpleNamespace(topic_id=TOPIC)

            def enqueue_chat_job(self, *args, **kwargs):
                raise RuntimeError("queue backend down")

        app = SimpleNamespace(
            submission=BrokenSubmission(),
            harness=SimpleNamespace(context=SimpleNamespace(workdir=str(self.state))),
        )
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=lambda _m: None))
        ok = app_mc._enqueue_council_synthesis(
            env,
            app,
            self.state,
            CHAT,
            TOPIC,
            "ou_owner",
            rec,
            threading.Lock(),
            threading.Event(),
            None,
        )
        self.assertFalse(ok)
        after = core_mc.load_council(self.state, TOPIC, "mc-synth-exc")
        self.assertIsNotNone(after)
        self.assertEqual(after["status"], "awaiting_owner")
        self.assertIn("入队异常", str(after.get("error") or ""))

    def test_read_context_file_enforces_workdir_sandbox_and_blocks_sensitive_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            workdir = base / "repo"
            topic_dir = base / "state" / "topics" / TOPIC
            outside = base / "outside"
            workdir.mkdir(parents=True)
            topic_dir.mkdir(parents=True)
            outside.mkdir(parents=True)

            ok_in_work = workdir / "evidence.md"
            ok_in_work.write_text("VALID_WORK_EVIDENCE", encoding="utf-8")
            ok_in_topic = topic_dir / "pack.txt"
            ok_in_topic.write_text("VALID_TOPIC_EVIDENCE", encoding="utf-8")
            outside_secret = outside / "secret.txt"
            outside_secret.write_text("TOP_SECRET_OUTSIDE", encoding="utf-8")
            symlink_escape = workdir / "link.txt"
            symlink_escape.symlink_to(outside_secret)

            # Allowed paths inside workdir / topic dir
            self.assertEqual(app_mc._read_context_file(str(ok_in_work), workdir=workdir), "VALID_WORK_EVIDENCE")
            self.assertEqual(app_mc._read_context_file("evidence.md", workdir=workdir), "VALID_WORK_EVIDENCE")
            self.assertEqual(
                app_mc._read_context_file(str(ok_in_topic), workdir=workdir, allowed_roots=(topic_dir,)),
                "VALID_TOPIC_EVIDENCE",
            )

            # Out-of-bounds absolute, traversal, symlink escape, and missing workdir must be rejected
            self.assertEqual(app_mc._read_context_file(str(outside_secret), workdir=workdir), "")
            self.assertEqual(app_mc._read_context_file("../outside/secret.txt", workdir=workdir), "")
            self.assertEqual(app_mc._read_context_file(str(symlink_escape), workdir=workdir), "")
            self.assertEqual(app_mc._read_context_file(str(ok_in_work), workdir=None), "")

            # Sensitive files inside workdir must be rejected
            (workdir / ".ssh").mkdir()
            for rel, body in (
                (".env", "API_KEY=secret"),
                (".env.local", "TOKEN=secret"),
                ("private.key", "KEYDATA"),
                ("cert.pem", "PEMDATA"),
                ("auth.json", '{"token":"x"}'),
                (".ssh/id_rsa", "SSHKEY"),
            ):
                p = workdir / rel
                p.write_text(body, encoding="utf-8")
                self.assertEqual(app_mc._read_context_file(str(p), workdir=workdir), "", f"should block {rel}")

            env_example = workdir / ".env.example"
            env_example.write_text("FOO=bar", encoding="utf-8")
            self.assertEqual(app_mc._read_context_file(str(env_example), workdir=workdir), "FOO=bar")


if __name__ == "__main__":
    unittest.main()
