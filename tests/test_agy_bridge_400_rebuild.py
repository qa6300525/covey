"""Regression tests for IMP-016: agy lead-* long-session second bare 400 clean-session rebuild."""
from __future__ import annotations

import dataclasses
import json
import logging
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]

from support import enter_context, make_context
from support.records import state_dir, write_job, write_topic
from support.sessions import write_session_id
from support.world import harness_app

from covey.app import project_lead
from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy.bridge import AGY_SPEC, AntigravityBackend, AntigravitySessionStore
from covey.core import background_usage, butler, projects
from covey.core import butler_settings as settings
from covey.core.harness import BridgeContext
from covey.core.jobs import BridgeReplyJob, job_key
from covey.core.reply_state import ReplyState
from covey.core.session_guard import session_is_blocked
from covey.core.state import read_object, write_json

CHAT = "oc_lead_400"
PID = "proj400a"
LEAD = projects.lead_topic_id(CHAT, PID)
ORDINARY = "ab" * 16
NOW = 1_800_000_000.0
SID_1 = "11111111-1111-4111-8111-111111111111"
SID_2 = "22222222-2222-4222-8222-222222222222"
SID_3 = "33333333-3333-4333-8333-333333333333"


class AgyBridgeBare400SurfaceTests(unittest.TestCase):
    """Bridge layer: never drop --conversation silently; surface bare_400_exhausted after 1 same-session retry."""

    def _run_fake_agy(self, mode: str, *, with_tool: bool = False):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            calls_path = root / "calls.jsonl"
            fake_cli = root / "fake_agy.py"
            fake_cli.write_text(
                "import json, os, sys\n"
                f"calls_path = {str(calls_path)!r}\n"
                "mode = os.environ['FAKE_MODE']\n"
                "with_tool = os.environ.get('WITH_TOOL') == '1'\n"
                "n = len(open(calls_path).read().splitlines()) if os.path.exists(calls_path) else 0\n"
                "open(calls_path, 'a').write(json.dumps({'argv': sys.argv[1:]}) + '\\n')\n"
                "conv = sys.argv[sys.argv.index('--conversation') + 1] if '--conversation' in sys.argv else 'new'\n"
                "print(json.dumps({'event': 'init', 'conversation_id': conv, 'init': {'cwd': '.', 'tools': []}}), flush=True)\n"
                "print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 0, 'step_type': 'user_input', 'state': 'DONE'}}), flush=True)\n"
                "if n == 0 and with_tool:\n"
                "    print(json.dumps({'event': 'step_update', 'step_update': {'conversation_id': conv, 'step_index': 1, 'step_type': 'tool', 'tool_name': 'topic_read', 'state': 'DONE', 'tool_info': {'name': 'topic_read', 'parameters': {}}}}), flush=True)\n"
                "if n == 1 and mode == 'reasoned_second':\n"
                "    err = 'INVALID_ARGUMENT (code 400): Unsupported mime_type video/mp4'\n"
                "else:\n"
                "    err = 'INVALID_ARGUMENT (code 400): Request contains an invalid argument.'\n"
                "print(json.dumps({'event': 'result', 'result': {'conversation_id': conv, 'status': 'ERROR', 'error': err}}), flush=True)\n"
                "sys.stderr.write('error: ' + err + '\\n')\n"
                "sys.exit(1)\n",
                encoding="utf-8",
            )
            ctx = BridgeContext(
                profile=None, workspace_name="ws", default_workdir=root, workdir=root, state_dir=root,
                history_path=root / "history.jsonl", session_path=root / "sid", sessions_dir=root / "sessions",
                model="gemini-4-neon", effort="", timeout=15, backend_cmd=[sys.executable, str(fake_cli)],
                skip_permissions=True, options={"harness_id": "agy", "harness_label": "Antigravity"},
            )
            events = []
            cancel = threading.Event()
            request = SimpleNamespace(
                context=ctx, prompt="hi", session_id=SID_1, instructions="", publish=lambda *a, **kw: None,
                inputs=SimpleNamespace(run_id="00000000-0000-4000-8000-000000000099", attachments=(),
                                       cancel_event=cancel, progress=lambda *a, **kw: None),
                observers=SimpleNamespace(control=lambda c: None, session=lambda s: None, process=lambda p: None,
                                          verified_reply=lambda r: None),
                emit=lambda name, data, cb=None: events.append((name, data)),
            )
            env = {**os.environ, "FAKE_MODE": mode, "WITH_TOOL": "1" if with_tool else "0"}
            argv = [sys.executable, str(fake_cli), "--conversation", SID_1]
            with mock.patch.object(cancel, "wait", return_value=False), \
                    self.assertLogs("covey.backends.agy.bridge", logging.WARNING) as logged:
                res = agy_bridge.run_stream(request, argv, "hi\n", env)
            calls = [json.loads(line) for line in calls_path.read_text(encoding="utf-8").splitlines()]
            return res, calls, events, "\n".join(logged.output)

    def test_second_bare_400_surfaces_exhausted_and_never_drops_conversation_in_bridge(self):
        res, calls, events, log_text = self._run_fake_agy("bare_twice", with_tool=False)
        self.assertTrue(res.is_error)
        self.assertEqual(res.outcome.error_code, "root_failed")
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertIn("--conversation", call["argv"])
            self.assertEqual(call["argv"][call["argv"].index("--conversation") + 1], SID_1)
        self.assertIsInstance(res.limit, dict)
        self.assertTrue(res.limit.get("bare_400_exhausted"))
        self.assertFalse(res.limit.get("tool_events_seen", False))
        failure = [data for kind, data in events if kind == "backend_failure"][-1]
        self.assertTrue(failure.get("bare_400_exhausted"))
        self.assertEqual(failure.get("lost_retries"), 1)
        self.assertIn("bare_400_exhausted=true", log_text)

        res_tool, _, _, _ = self._run_fake_agy("bare_twice", with_tool=True)
        self.assertTrue((res_tool.limit or {}).get("bare_400_exhausted"))
        self.assertTrue((res_tool.limit or {}).get("tool_events_seen"))

        res_reasoned, _, events_reasoned, _ = self._run_fake_agy("reasoned_second", with_tool=False)
        self.assertFalse((res_reasoned.limit or {}).get("bare_400_exhausted", False))
        failure_r = [data for kind, data in events_reasoned if kind == "backend_failure"][-1]
        self.assertFalse(failure_r.get("bare_400_exhausted", False))


class LeadBare400RebuildTests(unittest.TestCase):
    """Cross-turn rebuild, in-turn zero-side-effect rebuild with receipts reuse, tool guard, and 1-retry cap."""

    def setUp(self):
        self.state = state_dir(self)
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {**env, projects.ENV: "1"}, clear=True))
        write_json(self.state / settings.FILE, {"mode": "agent"})
        butler.forget_mode()
        self.record = projects.create(
            self.state,
            projects.new_record(chat_id=CHAT, name="巡检优化", goal="完成 W52 二次 400 兜底并保持增量",
                                project_id=PID, now=NOW),
        )[0]
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="agy", model="gemini-4-neon",
                    project=projects.project_field(PID, projects.LEAD))

    def _lead_ctx(self, topic_id: str = LEAD) -> BridgeContext:
        ctx = make_context(self.state.parent)
        topic_dir = self.state / "topics" / topic_id
        topic_dir.mkdir(parents=True, exist_ok=True)
        return dataclasses.replace(
            ctx,
            state_dir=self.state,
            topic_id=topic_id,
            history_path=topic_dir / "history.jsonl",
            session_path=topic_dir / "agy_session_id",
            model="gemini-4-neon",
            effort="high",
            options={**ctx.options, "harness_id": "agy", "harness_label": "Antigravity"},
        )

    def _make_app(self, backend):
        app = harness_app(AGY_SPEC, backend, AntigravitySessionStore())
        app.cards.streaming = False
        app.messenger.send_message = lambda *a, **k: "om_sent"
        app.cards.stream = dataclasses.replace(app.cards.stream, send_text_message=app.messenger.send_message)
        return app

    def test_cross_turn_rebuild_returns_prev_failed_and_forces_full_lead_pack(self):
        write_job(self.state, "lead-1", topic_id=LEAD, chat_id=CHAT, job_id=1, status="failed",
                  model="gemini-4-neon", session_id=SID_1, bare_400_exhausted=True,
                  lead_pack={"goal": "old-digest"}, timings={"execution_finished": NOW - 30})
        code, reason = project_lead.rebuild(self.state, LEAD, "lead-2", "gemini-4-neon", now=NOW, session_id=SID_1)
        self.assertEqual(code, "prev_failed")
        self.assertIn("bare_400_exhausted", reason)

        cleared_calls = []
        sessions = SimpleNamespace(
            clear_session=lambda ctx, rev, sid: (cleared_calls.append((rev, sid)) or True),
            capture_session=lambda ctx: (2, None),
        )
        logs = []
        runtime = SimpleNamespace(session_lock=threading.RLock(), log=logs.append)
        job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-2", job_id=2,
                              model="gemini-4-neon", kind="chat")
        ctx = self._lead_ctx()
        rev, sid = project_lead.settle_session(ctx, job, sessions, runtime, 1, SID_1, now=NOW)
        self.assertEqual((rev, sid), (2, None))
        self.assertEqual(cleared_calls, [(1, SID_1)])
        rec2 = read_object(self.state / "jobs" / f"{job_key(job.message_id, job.job_id)}.json")
        self.assertEqual(rec2.get("session_rebuild_reason"), "prev_failed")
        self.assertEqual(rec2.get("lead_400_rebuild"), {"mode": "cross_turn"})

        # Even if lead_turn were invoked with a stale session_id right after bare_400_exhausted, full=True is forced.
        _, msg_forced = project_lead.lead_turn(ctx, job, "继续跟进", SID_1, logs.append, "r1", now=NOW)
        self.assertIn("[负责人规则]", msg_forced)
        self.assertIn("目标和完成标准：", msg_forced)
        self.assertNotIn("[负责人规则（续接）]", msg_forced)

        # A healthy completed turn preserves incremental lead_pack and does not trigger rebuild.
        write_job(self.state, "lead-2", topic_id=LEAD, chat_id=CHAT, job_id=2, status="done",
                  model="gemini-4-neon", session_id=SID_2, lead_pack={"goal": "fresh-digest"},
                  timings={"execution_finished": NOW - 10})
        self.assertEqual(
            project_lead.rebuild(self.state, LEAD, "lead-3", "gemini-4-neon", now=NOW, session_id=SID_2),
            ("", ""),
        )

    def test_in_turn_rebuild_reuses_receipts_forces_full_pack_and_recovers_without_usage_pollution(self):
        ctx = self._lead_ctx()
        write_session_id(ctx.session_path, SID_1)
        # Seed a healthy Turn 1 so Turn 2 starts with incremental lead_pack + lead_resume_rules.
        seed_job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="lead-1", job_id=1,
                                   model="gemini-4-neon", kind="chat")
        write_job(self.state, job_key("lead-1", 1), topic_id=LEAD, chat_id=CHAT, job_id=1, status="done",
                  model="gemini-4-neon", session_id=SID_1, timings={"execution_finished": NOW - 60})
        project_lead.lead_turn(ctx, seed_job, "初始化", None, lambda *_: None, "r1", now=NOW - 60)

        r1 = project_lead.add_receipt(self.state, PID, "thread_done", "T101 完成核验", thread="aa" * 16, at=NOW - 20)
        r2 = project_lead.add_receipt(self.state, PID, "thread_done", "T102 交付补丁", thread="bb" * 16, at=NOW - 10)
        late_holder = {}
        seen_calls = []

        class RebuildBackend(AntigravityBackend):
            def run(self_inner, request):
                seen_calls.append({"session_id": request.session_id, "prompt": request.prompt})
                state = ReplyState(request.context.options, request.inputs.run_id, request.publish)
                state.invalidate()
                if len(seen_calls) == 1:
                    # Simulate a pure progress_note (agy-lost-1) and a newly arriving receipt R3 during Attempt 1.
                    request.emit("progress_note", {"id": "agy-lost-1", "text": "400 同会话续跑一次"}, None)
                    late_holder["r3"] = project_lead.add_receipt(
                        self.state, PID, "thread_done", "T103 晚到回执不应被当轮吞掉", thread="cc" * 16, at=NOW
                    )
                    res = state.finish("", SID_1, "failed", "root_failed", identity=True, cleanup=True)
                    return dataclasses.replace(res, limit={"bare_400_exhausted": True})
                request.observers.session(SID_2)
                state.preserve(SID_2, ("antigravity-stream", SID_2, state.run_id), ("final:" + state.run_id,), "已重建并处理回执")
                return state.finish("已重建并处理回执", SID_2, "completed", "", identity=True, cleanup=True)

        app = self._make_app(RebuildBackend())
        logs = []
        app.runtime.log = logs.append
        job = BridgeReplyJob(
            job_id=2, user_text="处理新回执", chat_id=CHAT, message_id="lead-2",
            topic_id=LEAD, timeout=0, model="gemini-4-neon", effort="high",
        )
        app.process_reply_job(job, ctx)

        self.assertEqual(len(seen_calls), 2)
        # Attempt 1 resumed SID_1 with incremental resume rules; Attempt 2 rebuilt with session_id=None and full lead_rules + full pack.
        self.assertEqual(seen_calls[0]["session_id"], SID_1)
        self.assertIn("[负责人规则（续接）]", seen_calls[0]["prompt"])
        self.assertNotIn("目标和完成标准：", seen_calls[0]["prompt"])
        self.assertIsNone(seen_calls[1]["session_id"])
        self.assertIn("[负责人规则]", seen_calls[1]["prompt"])
        self.assertNotIn("[负责人规则（续接）]", seen_calls[1]["prompt"])
        self.assertIn("目标和完成标准：", seen_calls[1]["prompt"])
        self.assertIn("T101 完成核验", seen_calls[1]["prompt"])
        self.assertIn("T102 交付补丁", seen_calls[1]["prompt"])
        self.assertNotIn("T103 晚到回执不应被当轮吞掉", seen_calls[1]["prompt"])

        k2 = job_key(job.message_id, job.job_id)
        rec = read_object(self.state / "jobs" / f"{k2}.json")
        self.assertEqual(rec.get("status"), "done", rec)
        self.assertEqual(rec.get("session_id"), SID_2)
        self.assertEqual(rec.get("session_rebuild_reason"), "prev_failed")
        self.assertEqual(rec.get("lead_400_rebuild"), {
            "mode": "in_turn", "old_session_id": SID_1, "attempt": 1, "recovered": True, "new_session_id": SID_2,
        })
        self.assertFalse(rec.get("bare_400_exhausted", False))
        self.assertTrue(session_is_blocked(ctx, "agy", SID_1))
        self.assertFalse(session_is_blocked(ctx, "agy", SID_2))
        self.assertEqual(app.sessions.read_session_id(ctx.session_path), SID_2)

        # Receipts R1 & R2 stay owned by key; late R3 remains untaken for the next turn.
        by_id = {item["id"]: item for item in project_lead.inbox_items(self.state, PID)}
        self.assertEqual(by_id[r1["id"]].get("taken_by"), k2)
        self.assertEqual(by_id[r2["id"]].get("taken_by"), k2)
        self.assertEqual(by_id[late_holder["r3"]["id"]].get("taken_by", ""), "")
        self.assertFalse((self.state / background_usage.FILE).exists())
        self.assertTrue(any("lead bare_400 in-turn rebuild" in line for line in logs))

    def test_in_turn_rebuild_forbidden_after_tool_event_and_defers_to_cross_turn(self):
        ctx = self._lead_ctx()
        write_session_id(ctx.session_path, SID_1)
        seen_calls = []

        class ToolThen400Backend(AntigravityBackend):
            def run(self_inner, request):
                seen_calls.append({"session_id": request.session_id, "prompt": request.prompt})
                state = ReplyState(request.context.options, request.inputs.run_id, request.publish)
                state.invalidate()
                if len(seen_calls) == 1:
                    request.emit("tool", {"id": "t1", "name": "topic_read", "detail": "T1",
                                          "status": "done", "started_at": NOW, "ended_at": NOW + 0.1}, None)
                    res = state.finish("", SID_1, "failed", "root_failed", identity=True, cleanup=True)
                    return dataclasses.replace(res, limit={"bare_400_exhausted": True})
                request.observers.session(SID_2)
                state.preserve(SID_2, ("antigravity-stream", SID_2, state.run_id), ("final:" + state.run_id,), "跨轮重建完成")
                return state.finish("跨轮重建完成", SID_2, "completed", "", identity=True, cleanup=True)

        app = self._make_app(ToolThen400Backend())
        logs = []
        app.runtime.log = logs.append
        job1 = BridgeReplyJob(
            job_id=10, user_text="推进任务", chat_id=CHAT, message_id="lead-10",
            topic_id=LEAD, timeout=0, model="gemini-4-neon", effort="high",
        )
        app.process_reply_job(job1, ctx)
        self.assertEqual(len(seen_calls), 1)
        rec1 = read_object(self.state / "jobs" / f"{job_key(job1.message_id, job1.job_id)}.json")
        self.assertEqual(rec1.get("status"), "failed")
        self.assertTrue(rec1.get("bare_400_exhausted"))
        self.assertNotIn("lead_400_rebuild", rec1)
        self.assertTrue(any("in-turn rebuild skipped" in line for line in logs))

        # Next turn starts cleanly via cross-turn prev_failed with full pack and dedicated tag.
        job2 = BridgeReplyJob(
            job_id=11, user_text="继续", chat_id=CHAT, message_id="lead-11",
            topic_id=LEAD, timeout=0, model="gemini-4-neon", effort="high",
        )
        app.process_reply_job(job2, ctx)
        self.assertEqual(len(seen_calls), 2)
        self.assertIsNone(seen_calls[1]["session_id"])
        self.assertIn("[负责人规则]", seen_calls[1]["prompt"])
        rec2 = read_object(self.state / "jobs" / f"{job_key(job2.message_id, job2.job_id)}.json")
        self.assertEqual(rec2.get("status"), "done")
        self.assertEqual(rec2.get("session_rebuild_reason"), "prev_failed")
        self.assertEqual(rec2.get("lead_400_rebuild"), {"mode": "cross_turn"})
        self.assertFalse((self.state / background_usage.FILE).exists())

    def test_in_turn_rebuild_capped_at_one_retry_and_ordinary_topic_not_retried(self):
        ctx = self._lead_ctx()
        write_session_id(ctx.session_path, SID_1)
        lead_calls = []

        class AlwaysExhaustedBackend(AntigravityBackend):
            def run(self_inner, request):
                lead_calls.append(request.session_id)
                state = ReplyState(request.context.options, request.inputs.run_id, request.publish)
                state.invalidate()
                sid = request.session_id or SID_3
                request.observers.session(sid)
                res = state.finish("", sid, "failed", "root_failed", identity=True, cleanup=True)
                return dataclasses.replace(res, limit={"bare_400_exhausted": True})

        app = self._make_app(AlwaysExhaustedBackend())
        job = BridgeReplyJob(
            job_id=20, user_text="检查进展", chat_id=CHAT, message_id="lead-20",
            topic_id=LEAD, timeout=0, model="gemini-4-neon", effort="high",
        )
        app.process_reply_job(job, ctx)
        # Hard cap: 1 initial attempt (SID_1) + 1 fresh-session rebuild (None) = 2 calls max.
        self.assertEqual(lead_calls, [SID_1, None])
        rec = read_object(self.state / "jobs" / f"{job_key(job.message_id, job.job_id)}.json")
        self.assertEqual(rec.get("status"), "failed")
        self.assertTrue(rec.get("bare_400_exhausted"))
        self.assertEqual(rec.get("lead_400_rebuild"), {
            "mode": "in_turn", "old_session_id": SID_1, "attempt": 1, "recovered": False,
        })

        # Ordinary non-lead topic never triggers lead in-turn rebuild.
        write_topic(self.state, topic_id=ORDINARY, chat_id=CHAT, harness_id="agy", model="gemini-4-neon")
        ord_ctx = self._lead_ctx(ORDINARY)
        write_session_id(ord_ctx.session_path, SID_2)
        ord_calls = []

        class OrdinaryBackend(AntigravityBackend):
            def run(self_inner, request):
                ord_calls.append(request.session_id)
                state = ReplyState(request.context.options, request.inputs.run_id, request.publish)
                state.invalidate()
                res = state.finish("", SID_2, "failed", "root_failed", identity=True, cleanup=True)
                return dataclasses.replace(res, limit={"bare_400_exhausted": True})

        ord_app = self._make_app(OrdinaryBackend())
        ord_job = BridgeReplyJob(
            job_id=21, user_text="普通话题消息", chat_id=CHAT, message_id="ord-21",
            topic_id=ORDINARY, timeout=0, model="gemini-4-neon", effort="high",
        )
        ord_app.process_reply_job(ord_job, ord_ctx)
        self.assertEqual(ord_calls, [SID_2])
        self.assertFalse((self.state / background_usage.FILE).exists())


if __name__ == "__main__":
    unittest.main()
