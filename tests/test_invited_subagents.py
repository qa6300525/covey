"""Tests for @-model invited writable subagent execution, progressive handover, queue holding, and module boundaries."""
from __future__ import annotations

import ast
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from covey.app import council_shared, invited_subagents as app_sub, model_council as app_mc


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


class InvitedSubagentsTest(unittest.TestCase):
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
            app_sub._run_subagents_batch_bg(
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
                [threading.Event()],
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
            stopped_count = app_sub.stop_topic_subagents(state, topic_id)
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
            app_sub._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "打磨交互", made.workdir, "ou_owner", "fail",
                rec["task"], [part], [rec], [threading.Event()], None,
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
            self.assertEqual(len(calls), app_sub.KEPT_TOOL_CALLS)
            self.assertEqual(calls[-1]["id"], "e4")  # The newest are kept, not the first.
            self.assertEqual(calls[0]["id"], "r10")

    def test_batch_hands_over_who_ended_without_waiting_for_the_slowest(self) -> None:
        from covey.core.harness import RunResult

        release = threading.Event()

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
            with patch.object(app_sub, "HANDOFF_GRACE", 0.05):
                worker = threading.Thread(
                    target=app_sub._run_subagents_batch_bg,
                    args=(made.env, made.app, made.state, "oc_chat", made.topic_id, "两个一起", made.workdir, "ou_owner",
                          "two", "一起看看", [fast, slow], recs, [threading.Event(), threading.Event()], None),
                )
                worker.start()
                try:
                    deadline = app_sub.time.monotonic() + 10
                    while not made.enqueued and app_sub.time.monotonic() < deadline:
                        app_sub.time.sleep(0.02)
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
            app_sub._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "交接", made.workdir, "ou_owner", batch_id,
                rec["task"], [part], [rec], [threading.Event()], None,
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
                with patch.object(app_sub, '_session_record', return_value=str(rollout)):
                    app_sub._run_subagents_batch_bg(made.env, made.app, made.state, 'oc_chat', made.topic_id, 'topic',
                        made.workdir, 'ou_owner', 'replay', rec['task'], [part], [rec], [threading.Event()], None)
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

    def test_running_subagent_is_told_once_that_its_time_is_nearly_up(self) -> None:
        from covey.core.harness import RunResult

        told: list[str] = []
        heard = threading.Event()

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

        with tempfile.TemporaryDirectory() as tmp, patch.object(app_sub, "SUBAGENT_TIMEOUT", 1), \
                patch.object(app_sub, "WRAP_UP_LEAD", 0.9):
            made = _invited(Path(tmp), SlowBackend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-wrap-1", part)
            app_sub._run_subagents_batch_bg(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "收尾", made.workdir, "ou_owner", "wrap",
                rec["task"], [part], [rec], [threading.Event()], None,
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
            with patch.dict(app_sub._SUBAGENT_PROCS, {sub_id: proc}), \
                    patch.dict(app_sub._TOPIC_SUBAGENTS, {topic_id: {sub_id}}):
                self.assertEqual(app_sub.stop_subagent(state, topic_id, sub_id), "已停止该子 Agent")
                proc.wait(timeout=10)  # Before the fix: TimeoutExpired, nothing signalled it.
                self.assertEqual(app_sub.live_subagents(topic_id), 0)
            self.assertIsNotNone(proc.returncode)
            saved = core_subagents.list_persisted(state, topic_id)[0]
            self.assertEqual(saved["status"], "interrupted")
            self.assertNotIn("end_reason", saved)

    def test_an_event_after_the_stop_does_not_write_it_back_as_running(self) -> None:
        from covey.core import subagents as core_subagents
        from covey.core.harness import JobCancelled

        begun, halted = threading.Event(), threading.Event()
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
            sev = threading.Event()
            with patch.dict(app_sub._SUBAGENT_STOPS, {"at-late-1": sev}):
                worker = threading.Thread(
                    target=app_sub._run_subagents_batch_bg,
                    args=(made.env, made.app, made.state, "oc_chat", made.topic_id, "停掉", made.workdir, "ou_owner",
                          "late", rec["task"], [part], [rec], [sev], None),
                )
                worker.start()
                self.assertTrue(begun.wait(10))
                app_sub.stop_subagent(made.state, made.topic_id, "at-late-1")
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
                app_sub._run_subagents_batch_bg(
                    made.env, made.app, made.state, "oc_chat", made.topic_id, "为什么", made.workdir, "ou_owner", name,
                    rec["task"], [part], [rec], [threading.Event()], None,
                )
                cards, _ = core_subagents.sync_topic_subagents(made.state, made.topic_id, set())
                self.assertEqual(cards[0]["status"], "completed" if reason is None else "failed")
                self.assertEqual(cards[0].get("end_reason"), reason)
                self.assertEqual(cards[0]["time_limit"], app_sub.SUBAGENT_TIMEOUT)

        self.assertEqual(app_sub.end_reason("settle_timeout"), "timeout")
        self.assertEqual(app_sub.end_reason("", "timed_out"), "timeout")
        self.assertEqual(app_sub.end_reason("stopped"), "error")
        self.assertEqual(app_sub.end_reason("server_fault", "failed"), "server_fault")

    def test_the_batch_holds_the_queue_until_it_handed_over(self) -> None:
        from covey.core.harness import RunResult

        held: list[bool] = []

        class Backend:
            def run(self, request):
                held.append(app_sub.holds_queue(made.topic_id))
                return RunResult("查完了。", None, False)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(app_sub._TOPIC_BATCHES, {}, clear=True), \
                patch.dict(app_sub._TOPIC_SUBAGENTS, {}, clear=True):
            made = _invited(Path(tmp), Backend())
            part = made.participant("Gemini 4 Carbon", "gemini-4-carbon")
            rec = made.record("at-hold-1", part)
            app_sub._TOPIC_BATCHES[made.topic_id] = 1  # As start_model_subagents counts the batch it starts.

            def hand_over(*args, **kwargs):
                held.append(app_sub.holds_queue(made.topic_id))  # The handover is made while the queue is held.
                return True

            with patch.object(app_sub, "_hand_over", hand_over):
                app_sub._run_subagents_batch_bg(
                    made.env, made.app, made.state, "oc_chat", made.topic_id, "交接", made.workdir, "ou_owner", "hold",
                    rec["task"], [part], [rec], [threading.Event()], None,
                )
            self.assertEqual(held, [True, True])
            self.assertFalse(app_sub.holds_queue(made.topic_id))

    def test_a_handover_that_must_be_queued_goes_before_what_the_owner_queued(self) -> None:
        from covey.core import queued_inputs

        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), None)
            made.env.runtime.jobs = SimpleNamespace(topic_jobs=lambda tid, chat: [SimpleNamespace(job_id=5)])
            made.app.steering.steer_stage = lambda job: "paused"
            queued_inputs.enqueue_item(made.state, made.topic_id, "q-owner", "主人排着的话")
            finished = [{"thread_id": "at-q-1", "label": "Fast", "harness_title": "Codex", "status": "completed",
                         "conclusion": "查完了。", "artifacts": [], "touched_files": [], "rollout_path": ""}]
            self.assertTrue(app_sub._hand_over(made.env, made.app, made.state, "oc_chat", made.topic_id, "ou_owner", "看看",
                                              finished, [], "web-subagent-handoff-q", False, None))
            ids = [i["id"] for i in queued_inputs.list_items(made.state, made.topic_id)]
            self.assertEqual(ids, ["q-web-subagent-handoff-q", "q-owner"])

    def test_subagent_prompt_says_the_limit_and_what_to_do_when_refused(self) -> None:
        words = app_sub._subagent_prompt("Fast", "Codex", "话题", None, "", "", "看看交互", ["Fast"], 900)
        self.assertIn("限时约 15 分钟", words)
        self.assertIn("被拦的操作", words)
        self.assertIn("不要换写法绕过", words)
        self.assertEqual(app_sub._edit_paths("web/a.tsx, web/b.tsx\nweb/a.tsx"), ["web/a.tsx", "web/b.tsx"])
        self.assertEqual(app_sub._edit_paths("npm run build"), [])
        self.assertEqual(app_sub._edit_paths("/Users/x/My Docs/a.ts"), ["/Users/x/My Docs/a.ts"])
        self.assertEqual(app_sub._said_with_note("写" * 5000, "改过 a.ts")[-7:], "改过 a.ts")
        self.assertEqual(len(app_sub._said_with_note("写" * 5000, "")), 3000)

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
            ok = app_sub._hand_over(
                made.env, made.app, made.state, "oc_chat", made.topic_id, "ou_owner", "问",
                finished, [], "web-h-fail", False, None,
            )
            self.assertFalse(ok)
            saved = core_subagents.list_persisted(made.state, made.topic_id)[0]
            self.assertEqual(saved["reported_to_parent_at"], 0)

            # Exception raised after stop_event is set must still settle as interrupted, not failed.
            stop_ev = threading.Event()
            def raise_after_stop(request):
                stop_ev.set()
                raise RuntimeError("broken pipe on SIGTERM")
            made2 = _invited(Path(tmp) / "s2", SimpleNamespace(run=raise_after_stop))
            rec2 = made2.record("at-stop-err", part)
            out = app_sub._run_one_invited_subagent(
                made2.env, made2.state, made2.topic_id, "停", made2.workdir, "", "", "干活",
                part, ["Fast"], rec2, stop_ev, None,
            )
            self.assertEqual(out["status"], "interrupted")

    def test_claim_topic_start_serializes_concurrent_council_and_subagent_starts_and_releases(self) -> None:
        from support.records import write_topic

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp) / "state"
            topic_id = "ab" * 8
            write_topic(state, topic_id=topic_id, chat_id="oc_chat")
            app = SimpleNamespace(submission=SimpleNamespace(), harness=SimpleNamespace(context=SimpleNamespace()))
            env = SimpleNamespace(
                state_dir=state,
                runtime=SimpleNamespace(owner_open_id="ou_owner", log=lambda _: None,
                                        jobs=SimpleNamespace(topic_jobs=lambda *a: [])),
            )
            with council_shared.claim_topic_start(topic_id):
                with self.assertRaisesRegex(ValueError, "正在发起讨论或子 Agent"):
                    app_mc.start_council(env, app, state, "oc_chat", topic_id, "op-c1",
                                         {"text": "讨论", "models": ["codex:gpt"]})
                with self.assertRaisesRegex(ValueError, "正在发起讨论或子 Agent"):
                    app_sub.start_model_subagents(env, app, state, "oc_chat", topic_id, "op-s1",
                                                  "查代码", ["codex:gpt"])
            # Once exited, the topic gate is released cleanly even after inner exceptions.
            with council_shared.claim_topic_start(topic_id):
                pass

    def test_missing_target_app_uses_injected_ask_model_without_importing_model_council(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            made = _invited(Path(tmp), None)
            made.env.topics = SimpleNamespace(apps={}, default="codex")
            part = made.participant("Fast", "gpt-fast")
            rec1 = made.record("at-inj-1", part)
            calls: list[tuple[str, str]] = []

            def injected_ask(_env, _state, harness, model, _sys, _prompt, *, workdir=None, timeout=900):
                calls.append((harness, model))
                return True, "单轮注入执行完成 `covey/app/invited_subagents.py`", ""

            out_ok = app_sub._run_one_invited_subagent(
                made.env, made.state, made.topic_id, "单轮注入", made.workdir, "", "", "查一下",
                part, ["Fast"], rec1, threading.Event(), None, ask_model=injected_ask,
            )
            self.assertEqual(calls, [("claude", "gpt-fast")])
            self.assertEqual(out_ok["status"], "completed")
            self.assertIn("invited_subagents.py", out_ok["conclusion"])

            # Without injected ask_model and without a live target_app, it fails cleanly with error end_reason.
            rec2 = made.record("at-inj-2", part)
            out_fail = app_sub._run_one_invited_subagent(
                made.env, made.state, made.topic_id, "无注入", made.workdir, "", "", "查一下",
                part, ["Fast"], rec2, threading.Event(), None,
            )
            self.assertEqual((out_fail["status"], out_fail["end_reason"]), ("failed", "error"))

    def test_one_way_dependency_direction_and_private_state_encapsulation(self) -> None:
        def imported_app_modules(rel_path: str) -> set[str]:
            tree = ast.parse(Path(rel_path).read_text(encoding="utf-8"), filename=rel_path)
            found: set[str] = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module:
                    if node.module == "covey.app":
                        found.update(f"covey.app.{a.name}" for a in node.names)
                    elif node.module.startswith("covey.app."):
                        found.add(node.module)
                elif isinstance(node, ast.Import):
                    for a in node.names:
                        if a.name.startswith("covey.app."):
                            found.add(a.name)
            return found

        shared_deps = imported_app_modules("covey/app/council_shared.py")
        sub_deps = imported_app_modules("covey/app/invited_subagents.py")
        mc_deps = imported_app_modules("covey/app/model_council.py")

        # Strict one-way DAG: model_council -> invited_subagents -> council_shared
        self.assertNotIn("covey.app.model_council", shared_deps)
        self.assertNotIn("covey.app.invited_subagents", shared_deps)
        self.assertNotIn("covey.app.model_council", sub_deps)
        self.assertIn("covey.app.council_shared", sub_deps)
        self.assertIn("covey.app.invited_subagents", mc_deps)
        self.assertIn("covey.app.council_shared", mc_deps)

        # Exclusive mutable state stays module-private and is not leaked onto model_council or council_shared
        for leaked in ("_SUBAGENT_STOPS", "_SUBAGENT_CONTROLS", "_SUBAGENT_PROCS", "_TOPIC_SUBAGENTS", "_TOPIC_BATCHES",
                       "SUBAGENT_STOPS", "TOPIC_SUBAGENTS", "TOPIC_BATCHES", "STARTING_TOPICS"):
            self.assertFalse(hasattr(app_mc, leaked), leaked)
            self.assertFalse(hasattr(council_shared, leaked), leaked)


class InvitedSubagentOrphanProcessRecoveryTest(unittest.TestCase):
    def test_recover_orphan_invites_kills_persisted_orphan_process_group(self) -> None:
        import json
        import os
        import signal
        import subprocess
        import sys
        import time
        from covey.core import process as core_process, subagents as core_subagents

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            orphan = subprocess.Popen(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                start_new_session=True,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                ident = core_process.process_identity(orphan.pid)
                self.assertIsNotNone(ident)
                now = int(time.time())
                rec = {
                    "thread_id": "inv-orphan-proc-1",
                    "topic_id": "topic_orphan",
                    "source": "invited",
                    "status": "running",
                    "started_at": now,
                    "last_activity_at": now,
                    "process": {
                        "pid": orphan.pid,
                        "pgid": os.getpgid(orphan.pid),
                        "started_at": now,
                        "identity": ident,
                    },
                }
                core_subagents.save_invited_subagent(state, rec)
                logs: list[str] = []
                app_sub.recover_orphan_invites(state, logs.append)
                deadline = time.monotonic() + 4.0
                while orphan.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertIsNotNone(orphan.poll(), "orphan invited subagent process should be terminated on cold restart")
                saved = json.loads((state / "subagents" / "inv-orphan-proc-1.json").read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "interrupted")
            finally:
                if orphan.poll() is None:
                    try:
                        os.killpg(orphan.pid, signal.SIGKILL)
                    except OSError:
                        orphan.kill()
                    orphan.wait(timeout=3)

    def test_save_and_recover_use_cross_process_record_lock(self) -> None:
        import time
        from covey.core import subagents as core_subagents

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            locked: list[tuple[str, str]] = []
            real_lock = core_subagents.resource_lock

            def spy_lock(kind, key):
                locked.append((str(kind), str(key)))
                return real_lock(kind, key)

            with patch.object(core_subagents, "resource_lock", side_effect=spy_lock):
                core_subagents.save_invited_subagent(
                    state,
                    {"thread_id": "inv-lock-1", "topic_id": "t_lock", "status": "running", "started_at": int(time.time())},
                    turns=[{"role": "agent", "status": "running", "body": ""}],
                )
                core_subagents.interrupt_orphan_invites(state, set(), lambda _m: None)
            self.assertTrue(any(k == "record" and p.endswith("inv-lock-1.json") for k, p in locked))
            self.assertGreaterEqual(sum(1 for k, p in locked if k == "record" and p.endswith("inv-lock-1.json")), 2)

    def test_on_process_persists_pid_pgid_started_at_to_disk(self) -> None:
        import json
        import os
        import threading
        import time
        from covey.core.harness import RunResult

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            workdir = state / "work"
            workdir.mkdir(parents=True)
            seen_disk: dict = {}

            class FakeBackend:
                def run(self, req):
                    fake_proc = SimpleNamespace(pid=os.getpid())
                    req.callbacks.process(fake_proc)
                    p = state / "subagents" / "inv-persist-pid.json"
                    if p.is_file():
                        seen_disk.update(json.loads(p.read_text(encoding="utf-8")))
                    return RunResult(text="done", session_id="sid-1", is_error=False)

            tctx = SimpleNamespace(
                timeout=60,
                options={},
                default_workdir=workdir,
                workdir=workdir,
                state_dir=state,
                history_path=workdir / "h.jsonl",
                session_path=workdir / "s",
                model="gpt",
                effort="",
                topic_id="",
                reply_to_message_id="",
                device="",
                remote_workdir="",
            )
            target_app = SimpleNamespace(harness=SimpleNamespace(context=tctx, backend=FakeBackend()))
            env = SimpleNamespace(
                runtime=SimpleNamespace(log=lambda _m: None),
                topics=SimpleNamespace(apps={"codex": target_app}),
            )
            now = int(time.time())
            rec = {
                "thread_id": "inv-persist-pid",
                "topic_id": "t_pid",
                "source": "invited",
                "status": "preparing",
                "started_at": now,
                "last_activity_at": now,
            }
            part = {"harness": "codex", "model": "gpt", "label": "GPT", "harness_title": "Codex", "effort": ""}
            with patch.object(council_shared.dataclasses, "replace", side_effect=lambda obj, **kw: SimpleNamespace(**{**vars(obj), **kw})):
                app_sub._run_one_invited_subagent(
                    env, state, "t_pid", "测试", workdir, "", "", "查代码", part, ["GPT"], rec, threading.Event(), None
                )
            proc_meta = seen_disk.get("process") or {}
            self.assertEqual(proc_meta.get("pid"), os.getpid())
            self.assertEqual(proc_meta.get("pgid"), os.getpgid(os.getpid()))
            self.assertIsInstance(proc_meta.get("started_at"), int)
            self.assertEqual(seen_disk.get("pid"), os.getpid())
            self.assertEqual(seen_disk.get("pgid"), os.getpgid(os.getpid()))


if __name__ == "__main__":
    unittest.main()
