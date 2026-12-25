"""Regression tests for LLM session lifecycle, context deduplication, recovery digest, and auto-rollover."""
from __future__ import annotations

import dataclasses
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(REPO), str(REPO / "tests")]

from support import FIXTURES, make_context
from support.records import write_topic
from support.sessions import write_session_id
from support.world import harness_app

from covey.app import butler as butler_app
from covey.app import project_lead, session_recovery
from covey.backends.agy.bridge import AGY_SPEC, AntigravityBackend, AntigravitySessionStore, NOT_LOGGED_IN
from covey.backends.codex.bridge import CODEX_SPEC, CodexBackend
from covey.backends.codex.sessions import CodexSessionStore
from covey.core import butler, projects, topic_gist
from covey.core.harness import RunCallbacks, RunInputs, RunRequest, RunResult
from covey.core.history_storage import append_history
from covey.core.jobs import BridgeReplyJob, job_key, upsert_job_record
from covey.core.result import ExecutionOutcome, RECOVERY_UNTOUCHED, VerifiedRootReply
from covey.core.session_guard import session_is_blocked
from covey.core.state import read_object, write_json
from covey.feishu.message_request import configure_top_level

SID_1 = "01111111-1111-4111-8111-111111111111"
SID_2 = "02222222-2222-4222-8222-222222222222"
FAKE_AGY = FIXTURES / "harness/agy_stream.py"


class LeadSessionThresholdTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.env = mock.patch.dict(os.environ, {projects.ENV: "1", butler.ENV: "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.chat = "oc_lead_test"
        write_json(self.state / butler.SETTINGS_FILE, {"mode": "agent"})
        butler.configure_state(self.state)
        butler.forget_mode()
        self.addCleanup(butler.forget_mode)
        self.addCleanup(butler.configure_state, None)
        self.pid = "p123456789ab"
        self.record = projects.create(
            self.state,
            projects.new_record(chat_id=self.chat, name="联合评测集", goal="建设评测集", project_id=self.pid),
        )[0]
        self.lead_tid = projects.lead_topic_id(self.chat, self.pid)
        write_json(
            self.state / "topics" / self.lead_tid / "topic.json",
            {
                "topic_id": self.lead_tid,
                "chat_id": self.chat,
                "harness_id": "codex",
                "project": projects.project_field(self.pid, projects.LEAD),
            },
        )

    def test_cumulative_input_tokens_do_not_falsely_rebuild_when_context_tokens_under_limit(self):
        upsert_job_record(
            self.state,
            "lead-1",
            job_id=1,
            topic_id=self.lead_tid,
            chat_id=self.chat,
            status="done",
            model="ny-claude/claude/claude-opus-5-5",
            input_tokens=680_000,
            context_tokens=92_000,
            timings={"execution_finished": time.time() - 30},
        )
        reason = project_lead.rebuild_reason(
            self.state, self.lead_tid, "lead-2-2", "ny-claude/claude/claude-opus-5-5"
        )
        self.assertEqual(reason, "")

    def test_context_tokens_over_limit_rebuilds_and_resumed_lead_uses_compact_rules(self):
        upsert_job_record(
            self.state,
            "lead-1",
            job_id=1,
            topic_id=self.lead_tid,
            chat_id=self.chat,
            status="done",
            model="ny-claude/claude/claude-opus-5-5",
            input_tokens=380_000,
            context_tokens=315_000,
            timings={"execution_finished": time.time() - 30},
        )
        reason = project_lead.rebuild_reason(
            self.state, self.lead_tid, "lead-2-2", "ny-claude/claude/claude-opus-5-5"
        )
        self.assertEqual(reason, "上一轮结束时对话有 315000 token")

        ctx = make_context(self.state)
        ctx = dataclasses.replace(ctx, state_dir=self.state, topic_id=self.lead_tid)
        job = SimpleNamespace(topic_id=self.lead_tid, chat_id=self.chat, message_id="lead-2", job_id=2, kind="chat")
        # A session pointer alone is not a usable delta baseline, e.g. on the first turn after upgrade.
        upsert_job_record(self.state, "lead-1", session_id=SID_1)
        _, without_pack = project_lead.lead_turn(ctx, job, "跟进一下", SID_1, lambda _: None, REPO)
        self.assertTrue(without_pack.startswith("[负责人规则]"))
        self.assertIn("建设评测集", without_pack)
        # Record a fresh pack and resume the successful turn in the new session.
        upsert_job_record(self.state, "lead-2", job_id=2, topic_id=self.lead_tid, chat_id=self.chat, status="running")
        _, fresh_msg = project_lead.lead_turn(ctx, job, "跟进一下", None, lambda _: None, REPO)
        upsert_job_record(self.state, "lead-2", session_id=SID_2, status="done")
        job.job_id, job.message_id = 3, "lead-3"
        _, resumed_msg = project_lead.lead_turn(ctx, job, "跟进一下", SID_2, lambda _: None, REPO)
        self.assertNotIn("建设评测集", resumed_msg)
        self.assertTrue(fresh_msg.startswith("[负责人规则]"))
        self.assertTrue(resumed_msg.startswith("[负责人规则（续接）]"))
        self.assertLess(len(resumed_msg), len(fresh_msg) - 800)


class UntouchedSessionAndAgyContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_AGY")}
        self.env = mock.patch.dict(
            os.environ,
            {**clean, "HOME": str(self.root), "FAKE_AGY_RECORD": str(self.root / "record.json")},
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.addCleanup(configure_top_level, None)
        self.addCleanup(butler.forget_mode)
        self.addCleanup(butler.configure_state, None)

    def test_agy_reports_context_tokens_and_preserves_session_on_pre_init_auth_failure(self):
        ctx = make_context(self.root)
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        ctx = dataclasses.replace(
            ctx,
            backend_cmd=[sys.executable, "-I", str(FAKE_AGY)],
            model="gemini-4-carbon",
            effort="high",
            session_path=ctx.history_path.parent / "agy_session_id",
        )
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        backend = AntigravityBackend()

        # 1. Completed multi-step turn reports context_tokens & context_window from latest step
        os.environ["FAKE_AGY_SCENARIO"] = "ok"
        events = []
        res = backend.run(
            RunRequest(
                ctx,
                "检查目录",
                callbacks=RunCallbacks(event=lambda k, d, c: events.append((k, d))),
                inputs=RunInputs(threading.Event(), run_id="11111111-1111-4111-8111-111111111111"),
            )
        )
        self.assertFalse(res.is_error)
        usages = [d for k, d in events if k == "token_usage"]
        self.assertEqual(usages[0]["context_tokens"], 13187 + 91)
        self.assertEqual(usages[-1]["context_tokens"], 2249 + 11130 + 41)
        self.assertEqual(usages[-1]["context_window"], 1_000_000)

        # 2. Pre-init logged-out error preserves existing healthy session pointer & avoids blocking it
        app = harness_app(AGY_SPEC, backend, AntigravitySessionStore())
        app.cards.streaming = False
        write_session_id(ctx.session_path, SID_1)
        os.environ["FAKE_AGY_SCENARIO"] = "logged-out"
        job = BridgeReplyJob(
            job_id=2,
            user_text="继续分析",
            chat_id="oc_test",
            message_id="om_auth_fail",
            topic_id=ctx.topic_id,
            timeout=0,
            model="gemini-4-carbon",
            effort="high",
        )
        app.process_reply_job(job, ctx)
        self.assertFalse(session_is_blocked(ctx, "agy", SID_1))
        self.assertEqual(app.sessions.read_session_id(ctx.session_path), SID_1)
        rec = read_object(ctx.state_dir / "jobs" / f"{job_key(job.message_id, job.job_id)}.json")
        self.assertIn(NOT_LOGGED_IN, rec.get("final_text", ""))
        self.assertIn(RECOVERY_UNTOUCHED, rec.get("final_text", ""))

    def test_pre_start_refusal_preserves_existing_session_pointer(self):
        ctx = make_context(self.root)
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        missing_dir = self.root / "gone-workdir"
        ctx = dataclasses.replace(
            ctx,
            workdir=missing_dir,
            session_path=ctx.history_path.parent / "codex_session_id",
        )
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        write_session_id(ctx.session_path, SID_1)
        app = harness_app(CODEX_SPEC, CodexBackend(), CodexSessionStore())
        app.cards.streaming = False
        job = BridgeReplyJob(
            job_id=3,
            user_text="继续",
            chat_id="oc_test",
            message_id="om_missing_dir",
            topic_id=ctx.topic_id,
            timeout=0,
        )
        app.process_reply_job(job, ctx)
        self.assertFalse(session_is_blocked(ctx, "codex", SID_1))
        self.assertEqual(app.sessions.read_session_id(ctx.session_path), SID_1)


class InTurnFailoverSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_in_turn_failover_with_existing_session_avoids_guard_collision_and_updates_topic_model(self):
        ctx = make_context(self.root)
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        ctx = dataclasses.replace(
            ctx,
            topic_id="ab" * 16,
            history_path=ctx.state_dir / "topics" / ("ab" * 16) / "history.jsonl",
            model="trial-claude/claude/claude-opus-5-5",
            effort="high",
            session_path=ctx.state_dir / "topics" / ("ab" * 16) / "codex_session_id",
            options={**ctx.options, "fallback_models": ["codex:maso-cowork/gemini-4-carbon"]},
        )
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        write_topic(ctx, {"harness_id": "codex", "model": "trial-claude/claude/claude-opus-5-5", "effort": "high"})
        write_session_id(ctx.session_path, SID_1)
        write_json(
            ctx.state_dir / "launch-models" / "codex.json",
            {
                "models": {
                    "trial-claude/claude/claude-opus-5-5": {"levels": ["high"], "default": "high"},
                    "maso-cowork/gemini-4-carbon": {"levels": ["high"], "default": "high"},
                }
            },
        )
        calls = []

        class FailoverBackend(CodexBackend):
            def run(self_inner, request):
                calls.append((request.context.model, request.session_id, request.prompt))
                if request.context.model == "trial-claude/claude/claude-opus-5-5":
                    outcome = ExecutionOutcome(
                        "failed", "quota_exhausted", cleanup_confirmed=True, protection_confirmed=True, session_untouched=True
                    )
                    return RunResult("额度用完", None, True, None, outcome)
                sid = request.session_id or (SID_2 if len(calls) <= 2 else "33333333-3333-4333-8333-333333333333")
                request.observers.session(sid)
                reply = VerifiedRootReply(
                    "codex", request.inputs.run_id, sid, ("app-server", sid, f"t{len(calls)}"), (f"m{len(calls)}",), "切换成功回复"
                )
                request.observers.verified_reply(reply)
                outcome = ExecutionOutcome(
                    "completed",
                    identity_confirmed=True,
                    cleanup_confirmed=True,
                    protection_confirmed=True,
                    resume_allowed=True,
                    reply_fingerprint=reply.fingerprint,
                )
                return RunResult("切换成功回复", sid, False, reply, outcome)

        app = harness_app(CODEX_SPEC, FailoverBackend(), CodexSessionStore())
        app.cards.streaming = False
        app.messenger.send_message = lambda *a, **k: "om_sent"
        app.cards.stream = dataclasses.replace(app.cards.stream, send_text_message=app.messenger.send_message)
        job = BridgeReplyJob(
            job_id=5,
            user_text="继续推进任务",
            chat_id="oc_test",
            message_id="om_failover",
            topic_id=ctx.topic_id,
            timeout=0,
            model=ctx.model,
            effort=ctx.effort,
        )
        app.process_reply_job(job, ctx)
        rec = read_object(ctx.state_dir / "jobs" / f"{job_key(job.message_id, job.job_id)}.json")
        self.assertEqual(rec.get("status"), "done", rec)
        self.assertEqual(len(calls), 2)
        # Attempt 1 tried original model with SID_1; Attempt 2 switched across gateway/family so dropped SID_1 cleanly!
        self.assertEqual((calls[0][0], calls[0][1]), ("trial-claude/claude/claude-opus-5-5", SID_1))
        self.assertEqual((calls[1][0], calls[1][1]), ("maso-cowork/gemini-4-carbon", None))
        self.assertIn("最近的对话", calls[1][2])
        # Untouched SID_1 was released, not permanently poisoned; SID_2 became the topic pointer!
        self.assertFalse(session_is_blocked(ctx, "codex", SID_1))
        self.assertEqual(app.sessions.read_session_id(ctx.session_path), SID_2)
        # Option 3A: topic.json keeps the user's configured model untouched
        saved_topic = read_object(ctx.state_dir / "topics" / ctx.topic_id / "topic.json")
        self.assertEqual(saved_topic.get("model"), "trial-claude/claude/claude-opus-5-5")

        # Turn 2 while trial-claude is still in cooldown skips straight to gemini-4-carbon without calling trial-claude!
        job2 = BridgeReplyJob(
            job_id=6,
            user_text="下一轮继续",
            chat_id="oc_test",
            message_id="om_failover_2",
            topic_id=ctx.topic_id,
            timeout=0,
            model=ctx.model,
            effort=ctx.effort,
        )
        app.process_reply_job(job2, ctx)
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[2][0], "maso-cowork/gemini-4-carbon")


class ButlerIncrementalAndRecoveryRolloverTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()

    def test_butler_uses_incremental_snapshot_and_compact_rules_when_context_tokens_present(self):
        state = self.root / "state"
        state.mkdir(parents=True)
        chat = "oc_butler_inc"
        with mock.patch.dict(os.environ, {butler.ENV: "1"}):
            write_json(state / butler.SETTINGS_FILE, {"mode": "agent"})
            butler.configure_state(state)
            butler.forget_mode()
            self.addCleanup(butler.forget_mode)
            self.addCleanup(butler.configure_state, None)
            btid = butler.butler_topic_id(chat)
            ctx = make_context(self.root)
            ctx = dataclasses.replace(
                ctx,
                state_dir=state,
                topic_id=btid,
                history_path=state / "topics" / btid / "history.jsonl",
            )
            ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
            own_compaction = SimpleNamespace(request=lambda c: None, supported=lambda c: False)

            # Turn 1 (fresh) -> full snapshot + full rules
            j1 = SimpleNamespace(topic_id=btid, chat_id=chat, message_id="om_b1", job_id=1, kind="chat", user_text="看下")
            _, p1 = butler_app.butler_turn(ctx, j1, "看下", None, own_compaction, lambda _: None)
            self.assertTrue(p1.startswith("[管家规则]\n"))
            self.assertIn("：全部]", p1)

            # Turn 1 finishes with context_tokens=45000
            upsert_job_record(state, job_key("om_b1", 1), job_id=1, topic_id=btid, chat_id=chat, status="done", context_tokens=45_000)

            # Turn 2 (resumed, Codex/Agy with context_tokens) -> incremental snapshot + compact resume rules!
            j2 = SimpleNamespace(topic_id=btid, chat_id=chat, message_id="om_b2", job_id=2, kind="chat", user_text="继续")
            _, p2 = butler_app.butler_turn(ctx, j2, "继续", SID_1, own_compaction, lambda _: None)
            self.assertTrue(p2.startswith("[管家规则（续接）]\n"))
            self.assertIn("和上一轮相比没有变化", p2)
            self.assertLess(len(p2), len(p1) - 1000)

    def test_mid_topic_reset_and_high_water_rollover_and_edit_resend_digest(self):
        ctx = make_context(self.root)
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        tid = "cd" * 16
        tdir = ctx.state_dir / "topics" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        ctx = dataclasses.replace(
            ctx,
            topic_id=tid,
            history_path=tdir / "history.jsonl",
            session_path=tdir / "codex_session_id",
        )
        write_topic(ctx, {"topic_id": tid, "topic_number": 42, "harness_id": "codex", "model": "gpt-6-astra"})
        topic_gist.save(ctx.state_dir, tid, {"essence": "统一评测集 schema", "goal": "输出对齐报告"})

        # Seed 8 rounds (16 rows > recent_history's 12 rows) + 2 checkpoints (one early, one late)
        base_ts = 1_795_000_000
        for idx in range(1, 9):
            t_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(base_ts + idx * 60))
            append_history(ctx.history_path, "user", f"第 {idx} 轮需求说明", {"time": t_iso, "message_id": f"u{idx}"})
            append_history(ctx.history_path, "assistant", f"第 {idx} 轮交付结果", {"time": t_iso, "message_id": f"a{idx}"})

        cp1 = ctx.state_dir / "checkpoints" / "cp1.json"
        write_json(cp1, {"completed": ["完成早期数据清洗"], "artifacts": ["clean.parquet"], "next_step": "跑基线评测"})
        upsert_job_record(
            ctx.state_dir,
            "u2-2",
            job_id=2,
            topic_id=tid,
            chat_id="oc_t",
            status="done",
            checkpoint_path=str(cp1),
            created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(base_ts + 120)),
        )

        cp8 = ctx.state_dir / "checkpoints" / "cp8.json"
        write_json(cp8, {"completed": ["完成第8轮未来实验"], "artifacts": ["future_leak.json"], "next_step": "收尾"})
        upsert_job_record(
            ctx.state_dir,
            "u8-8",
            job_id=8,
            topic_id=tid,
            chat_id="oc_t",
            status="done",
            session_id=SID_1,
            context_tokens=225_000,
            context_window=258_400,
            checkpoint_path=str(cp8),
            created_at=time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(base_ts + 480)),
        )

        app = harness_app(CODEX_SPEC, CodexBackend(), CodexSessionStore())

        # Case A: High-water auto-rollover in settle_session (an ordinary topic only with
        # COVEY_TOPIC_ROLLOVER_TOKENS set) -> clears SID_1 and calls handoff_summary
        write_session_id(ctx.session_path, SID_1)
        rev, sid = app.sessions.capture_session(ctx)
        j9 = BridgeReplyJob(job_id=9, user_text="第 9 轮追问", chat_id="oc_t", message_id="u9", topic_id=tid, timeout=0)
        with mock.patch.dict(os.environ, {session_recovery.TOPIC_ROLLOVER_ENV: "200000"}):
            rev2, sid2 = session_recovery.settle_session(
                ctx, j9, app.sessions, app.runtime, rev, sid, compaction=app.compaction, harness_name="codex"
            )
        self.assertIsNone(sid2)
        self.assertGreater(rev2, rev)
        append_history(ctx.history_path, "user", "第 9 轮追问", {"message_id": "u9"})
        with mock.patch.object(app.backend, "handoff_summary", return_value=("前8轮核心结论摘要", "完成")) as sum_mock:
            _, prompt_rollover = app.runs._turn_message(ctx, j9, None)
        sum_mock.assert_called_once()
        self.assertIn("[上下文滚动精简]", prompt_rollover)
        self.assertIn("前8轮核心结论摘要", prompt_rollover)
        self.assertIn("完成早期数据清洗", prompt_rollover)
        self.assertIn("transcript-r1.md", prompt_rollover)
        (tdir / "handoff" / "rollover.json").unlink(missing_ok=True)

        # Case B: Mid-topic reset without rollover (>6 rounds) -> attaches local digest + transcript.md
        _, prompt_reset = app.runs._turn_message(ctx, j9, None)
        self.assertIn("[会话续接提炼与完整历史索引]", prompt_reset)
        self.assertIn("统一评测集 schema", prompt_reset)
        self.assertIn("clean.parquet", prompt_reset)
        self.assertIn("transcript-r1.md", prompt_reset)

        # Case C: Web edit_resend rewind at cutoff_time before job #8 -> excludes future_leak.json and future gist/subagents!
        topic_gist.save(ctx.state_dir, tid, {"essence": "未来要点不该回流"}, now=base_ts + 500)
        write_json(tdir / "handoff" / "rollover.json", {"version": 1, "at": base_ts + 100, "context_tokens": 250_000})
        session_recovery.record_rewind(ctx.history_path, seq=5, dropped=12, prev_session_id=SID_1, cutoff_time=base_ts + 180)
        _, prompt_rewound = app.runs._turn_message(ctx, j9, None)
        self.assertIn("[历史消息编辑重跑]", prompt_rewound)
        self.assertIn("clean.parquet", prompt_rewound)
        self.assertNotIn("future_leak.json", prompt_rewound)
        self.assertNotIn("未来要点不该回流", prompt_rewound)
        # _dead_subagents must also skip ended jobs created after rewound cutoff_time.
        upsert_job_record(
            ctx.state_dir, "u8-8", job_id=8, topic_id=tid, chat_id="oc_t", status="failed",
            created_at=time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(base_ts + 300)),
        )
        with mock.patch("covey.app.runs.subagent_recovery.collect") as collect_mock:
            app.runs._dead_subagents(ctx, j9)
        if collect_mock.called:
            self.assertNotEqual(collect_mock.call_args.args[2].get("job_id"), 8)


class TopicRolloverThresholdTests(unittest.TestCase):
    """settle_session: ordinary topics leave compaction to the Harness unless COVEY_TOPIC_ROLLOVER_TOKENS is set;
    the butler keeps rolling over at its compact_tokens on a Harness without native /compact."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.env = mock.patch.dict(os.environ)
        self.env.start()
        self.addCleanup(self.env.stop)
        for name in (session_recovery.TOPIC_ROLLOVER_ENV, "LARK_BRIDGE_TOPIC_ROLLOVER_TOKENS",
                     session_recovery.NET_COMPACT_ENV, "LARK_BRIDGE_TOPIC_COMPACT_TOKENS"):
            os.environ.pop(name, None)
        self.app = harness_app(CODEX_SPEC, CodexBackend(), CodexSessionStore())

    def topic(self, tid, *, chat="oc_t", status="done", tokens=300_000, window=1_000_000, **fields):
        ctx = make_context(self.root)
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        tdir = ctx.state_dir / "topics" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        ctx = dataclasses.replace(
            ctx, topic_id=tid, history_path=tdir / "history.jsonl", session_path=tdir / "codex_session_id"
        )
        write_topic(ctx, {"topic_id": tid, "topic_number": 7, "harness_id": "codex", "model": "gpt-6-astra"})
        upsert_job_record(
            ctx.state_dir, f"u1-{tid[:4]}", job_id=1, topic_id=tid, chat_id=chat, status=status,
            session_id=SID_1, context_tokens=tokens, context_window=window, **fields,
        )
        write_session_id(ctx.session_path, SID_1)
        return ctx, tdir

    def settle(self, ctx, tid, *, chat="oc_t", compaction=None):
        rev, sid = self.app.sessions.capture_session(ctx)
        self.assertEqual(sid, SID_1)
        job = BridgeReplyJob(job_id=2, user_text="接着做", chat_id=chat, message_id="u2", topic_id=tid, timeout=0)
        return session_recovery.settle_session(
            ctx, job, self.app.sessions, self.app.runtime, rev, sid,
            compaction=self.app.compaction if compaction is None else compaction, harness_name="codex",
        )

    def test_ordinary_topic_under_300k_keeps_its_session_by_default(self):
        tid = "a1" * 16
        ctx, tdir = self.topic(tid, tokens=290_000, window=1_000_000)
        _, sid = self.settle(ctx, tid)
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())
        self.assertEqual(session_recovery.rollover_threshold(ctx.state_dir), 0)

    def test_ordinary_topic_ignores_the_butler_compact_tokens(self):
        tid = "a2" * 16
        ctx, tdir = self.topic(tid, tokens=200_000, window=1_000_000)
        write_json(ctx.state_dir / butler.SETTINGS_FILE, {"mode": "agent", "compact_tokens": 100_000})
        _, sid = self.settle(ctx, tid)
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())

    def test_ordinary_topic_rolls_over_when_the_variable_is_set(self):
        tid = "a3" * 16
        ctx, tdir = self.topic(tid)
        os.environ[session_recovery.TOPIC_ROLLOVER_ENV] = "200000"
        rev_before = self.app.sessions.capture_session(ctx)[0]
        rev, sid = self.settle(ctx, tid)
        self.assertIsNone(sid)
        self.assertGreater(rev, rev_before)
        marker = read_object(tdir / "handoff" / session_recovery.ROLLOVER_FILE)
        self.assertEqual(marker["session_id"], SID_1)
        self.assertEqual(marker["context_tokens"], 300_000)

    def test_ordinary_topic_under_the_set_variable_keeps_its_session(self):
        tid = "a4" * 16
        ctx, tdir = self.topic(tid, tokens=150_000)
        os.environ[session_recovery.TOPIC_ROLLOVER_ENV] = "200000"
        _, sid = self.settle(ctx, tid)
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())

    def test_the_net_rolls_over_near_the_window_where_the_harness_cannot_compact(self):
        # 87% of the window: Codex's own compaction never ran. No variable set: the net is always there.
        tid = "b1" * 16
        ctx, tdir = self.topic(tid, tokens=330_000, window=380_000)
        _, sid = self.settle(ctx, tid)
        self.assertIsNone(sid)
        marker = read_object(tdir / "handoff" / session_recovery.ROLLOVER_FILE)
        self.assertEqual((marker["session_id"], marker["context_tokens"], marker["context_window"]),
                         (SID_1, 330_000, 380_000))

    def test_the_net_leaves_a_topic_under_the_share_under_the_floor_or_with_no_window_alone(self):
        # 76% of a 380k window (under 300k line); 86% of a small one but under MIN_SHARE_TOKENS; unknown window.
        for n, (tokens, window) in enumerate(((290_000, 380_000), (110_000, 128_000), (900_000, 0))):
            tid = f"b{2 + n}" * 16
            ctx, tdir = self.topic(tid, tokens=tokens, window=window)
            _, sid = self.settle(ctx, tid)
            self.assertEqual(sid, SID_1, (tokens, window))
            self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists(), (tokens, window))

    def test_the_net_holds_after_a_question_too(self):
        for n, status in enumerate(("continued", "waiting_user")):
            tid = f"b{6 + n}" * 16
            ctx, tdir = self.topic(tid, status=status, tokens=330_000, window=380_000)
            _, sid = self.settle(ctx, tid)
            self.assertIsNone(sid, status)
            self.assertTrue((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists(), status)

    def test_the_net_asks_for_a_compaction_and_keeps_the_session_where_the_harness_can_compact(self):
        asked = []
        compaction = SimpleNamespace(supported=lambda ctx: True,
                                     set_requested=lambda ctx, job_id=0, **sizes: asked.append((job_id, sizes)))
        tid = "b8" * 16
        ctx, tdir = self.topic(tid, tokens=850_000, window=1_000_000)
        _, sid = self.settle(ctx, tid, compaction=compaction)
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())
        self.assertEqual(asked, [(2, {"tokens": 850_000, "threshold": 820_000, "why": session_recovery.NET_WHY})])
        # Under the share and under net_compact_tokens nothing is asked.
        asked.clear()
        ctx, tdir = self.topic("b9" * 16, tokens=290_000, window=1_000_000)
        _, sid = self.settle(ctx, "b9" * 16, compaction=compaction)
        self.assertEqual((sid, asked), (SID_1, []))

    def test_the_net_compacts_at_300k_whatever_the_window_where_the_harness_can_compact(self):
        # T85 on Claude Code with a 1M window sat at 741K: 82% of it is 820K, so nothing compacted.
        asked = []
        compaction = SimpleNamespace(supported=lambda ctx: True,
                                     set_requested=lambda ctx, job_id=0, **sizes: asked.append((job_id, sizes)))
        why = session_recovery.net_tokens_why(300_000)
        self.assertEqual(why, "上一轮结束时上下文超过 30 万 token，先压缩再接着做")
        for n, (tokens, window) in enumerate(((300_000, 1_000_000), (741_000, 1_000_000), (310_000, 0))):
            asked.clear()
            tid = f"d{n}" * 16
            ctx, tdir = self.topic(tid, tokens=tokens, window=window)  # A window the backend did not report too.
            _, sid = self.settle(ctx, tid, compaction=compaction)
            self.assertEqual(sid, SID_1, (tokens, window))
            self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists(), (tokens, window))
            self.assertEqual(asked, [(2, {"tokens": tokens, "threshold": 300_000, "why": why})], (tokens, window))
        # Past 82% of a small window first: that line and its words.
        asked.clear()
        ctx, tdir = self.topic("d5" * 16, tokens=170_000, window=200_000)
        self.settle(ctx, "d5" * 16, compaction=compaction)
        self.assertEqual(asked, [(2, {"tokens": 170_000, "threshold": 164_000, "why": session_recovery.NET_WHY})])
        # After a question too.
        asked.clear()
        ctx, tdir = self.topic("d6" * 16, status="waiting_user", tokens=320_000, window=1_000_000)
        self.settle(ctx, "d6" * 16, compaction=compaction)
        self.assertEqual([sizes["threshold"] for _, sizes in asked], [300_000])

    def test_a_stopped_or_rate_limited_turn_that_kept_its_session_is_compacted_after_too(self):
        # T85 #2298: stopped at 793,722 tokens (cancelled, session_kept, no window reported), #2315 went on in the same
        # session without compacting, the stopped turn not being one of NET_STATUSES.
        asked = []
        compaction = SimpleNamespace(supported=lambda ctx: True,
                                     set_requested=lambda ctx, job_id=0, **sizes: asked.append((job_id, sizes)))
        why = session_recovery.net_tokens_why(300_000)
        for n, (status, extra) in enumerate((("cancelled", {}), ("failed", {"failure_code": "rate_limited"}))):
            asked.clear()
            tid = f"f{n}" * 16
            ctx, tdir = self.topic(tid, status=status, tokens=793_722, window=None, session_kept=True, **extra)
            _, sid = self.settle(ctx, tid, compaction=compaction)
            self.assertEqual(sid, SID_1, status)
            self.assertEqual(asked, [(2, {"tokens": 793_722, "threshold": 300_000, "why": why})], status)
        # Its session not kept (a stop that sealed it): nothing to compact.
        asked.clear()
        ctx, tdir = self.topic("f5" * 16, status="cancelled", tokens=793_722, window=None, session_kept=False)
        self.settle(ctx, "f5" * 16, compaction=compaction)
        self.assertEqual(asked, [])
        # A Harness that cannot compact: a kept session near the window is resumed as it is, never rolled over.
        ctx, tdir = self.topic("f6" * 16, status="cancelled", tokens=900_000, window=1_000_000, session_kept=True)
        _, sid = self.settle(ctx, "f6" * 16, compaction=SimpleNamespace(supported=lambda ctx: False))
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())

    def test_the_300k_line_follows_its_variable_and_rolls_over_large_window_without_compaction(self):
        asked = []
        compaction = SimpleNamespace(supported=lambda ctx: True,
                                     set_requested=lambda ctx, job_id=0, **sizes: asked.append((job_id, sizes)))
        for n, (raw, want) in enumerate((("400000", []), ("0", []), ("-5", []), ("250000", [250_000]),
                                         ("abc", [300_000]), ("", [300_000]))):
            asked.clear()
            os.environ[session_recovery.NET_COMPACT_ENV] = raw
            tid = f"e{n}" * 16
            ctx, tdir = self.topic(tid, tokens=320_000, window=1_000_000)
            _, sid = self.settle(ctx, tid, compaction=compaction)
            self.assertEqual(sid, SID_1, raw)
            self.assertEqual([sizes["threshold"] for _, sizes in asked], want, raw)
        os.environ.pop(session_recovery.NET_COMPACT_ENV)

        # Native compaction (Claude Code) always wins at 300k even when COVEY_TOPIC_ROLLOVER_TOKENS is also set.
        asked.clear()
        os.environ[session_recovery.TOPIC_ROLLOVER_ENV] = "300000"
        tid_claude = "e7" * 16
        ctx_claude, tdir_claude = self.topic(tid_claude, tokens=320_000, window=1_000_000)
        _, sid_claude = self.settle(ctx_claude, tid_claude, compaction=compaction)
        self.assertEqual(sid_claude, SID_1)
        self.assertFalse((tdir_claude / "handoff" / session_recovery.ROLLOVER_FILE).exists())
        self.assertEqual([sizes["threshold"] for _, sizes in asked], [300_000])
        os.environ.pop(session_recovery.TOPIC_ROLLOVER_ENV)

        # Large-window Harness without native compaction (e.g. Antigravity Gemini 1M): rolls over at 300k after done.
        no_compact = SimpleNamespace(supported=lambda ctx: False)
        tid_agy = "e8" * 16
        ctx_agy, tdir_agy = self.topic(tid_agy, tokens=300_000, window=1_000_000)
        rev_before = self.app.sessions.capture_session(ctx_agy)[0]
        job_agy = BridgeReplyJob(job_id=2, user_text="继续", chat_id="oc_t", message_id="u2", topic_id=tid_agy, timeout=0)
        rev_after, sid_agy = session_recovery.settle_session(
            ctx_agy, job_agy, self.app.sessions, self.app.runtime, rev_before, SID_1,
            compaction=no_compact, harness_name="agy",
        )
        self.assertIsNone(sid_agy)
        self.assertGreater(rev_after, rev_before)
        marker = read_object(tdir_agy / "handoff" / session_recovery.ROLLOVER_FILE)
        self.assertEqual((marker["session_id"], marker["harness_id"], marker["context_tokens"], marker["context_window"]),
                         (SID_1, "agy", 300_000, 1_000_000))

        # A waiting_user / continued turn at 350k on 1M window does not roll over (still far from 820k overflow).
        for idx, status in enumerate(("waiting_user", "continued")):
            tid_q = f"e{10 + idx:x}"[:2] * 16
            ctx_q, tdir_q = self.topic(tid_q, status=status, tokens=350_000, window=1_000_000)
            _, sid_q = self.settle(ctx_q, tid_q, compaction=no_compact)
            self.assertEqual(sid_q, SID_1, status)
            self.assertFalse((tdir_q / "handoff" / session_recovery.ROLLOVER_FILE).exists(), status)

        # Setting COVEY_TOPIC_COMPACT_TOKENS=0 disables the 300k line for large-window rollover too (only 82% remains).
        os.environ[session_recovery.NET_COMPACT_ENV] = "0"
        tid_off = "e9" * 16
        ctx_off, tdir_off = self.topic(tid_off, tokens=700_000, window=1_000_000)
        _, sid_off = self.settle(ctx_off, tid_off, compaction=no_compact)
        self.assertEqual(sid_off, SID_1)
        self.assertFalse((tdir_off / "handoff" / session_recovery.ROLLOVER_FILE).exists())

    def test_auto_compaction_harness_skips_300k_rollover_and_keeps_82_percent_net(self):
        from covey.app.compaction import Compaction
        from covey.backends.agy import bridge as agy_bridge

        saved = {k: os.environ.get(k) for k in (agy_bridge.AUTO_COMPACT_ENV, agy_bridge.AGY_AUTO_COMPACT_ENV)}
        try:
            os.environ.pop(agy_bridge.AUTO_COMPACT_ENV, None)
            os.environ.pop(agy_bridge.AGY_AUTO_COMPACT_ENV, None)
            agy_harness = SimpleNamespace(backend=agy_bridge.AntigravityBackend())
            agy_compaction = Compaction(agy_harness, runtime=self.app.runtime)

            # 300k-400k range: native auto-compaction is enabled (default 400k), so Covey does NOT roll over early.
            tid_mid = "f1" * 16
            ctx_mid, tdir_mid = self.topic(tid_mid, tokens=360_000, window=1_000_000)
            _, sid_mid = self.settle(ctx_mid, tid_mid, compaction=agy_compaction)
            self.assertEqual(sid_mid, SID_1)
            self.assertFalse((tdir_mid / "handoff" / session_recovery.ROLLOVER_FILE).exists())

            # 82% window net still triggers rollover as the last-resort safety net.
            tid_high = "f2" * 16
            ctx_high, tdir_high = self.topic(tid_high, tokens=820_000, window=1_000_000)
            _, sid_high = self.settle(ctx_high, tid_high, compaction=agy_compaction)
            self.assertIsNone(sid_high)
            marker = read_object(tdir_high / "handoff" / session_recovery.ROLLOVER_FILE)
            self.assertEqual((marker["session_id"], marker["context_tokens"], marker["context_window"]),
                             (SID_1, 820_000, 1_000_000))

            # Turning off COVEY_AGY_AUTO_COMPACT_TOKENS=0 restores the 300k large-window rollover fallback.
            os.environ[agy_bridge.AUTO_COMPACT_ENV] = "0"
            tid_back = "f3" * 16
            ctx_back, tdir_back = self.topic(tid_back, tokens=320_000, window=1_000_000)
            _, sid_back = self.settle(ctx_back, tid_back, compaction=agy_compaction)
            self.assertIsNone(sid_back)
            marker_back = read_object(tdir_back / "handoff" / session_recovery.ROLLOVER_FILE)
            self.assertEqual(marker_back["context_tokens"], 320_000)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_the_net_reads_only_the_turn_that_left_this_session(self):
        # The previous turn's record is of another session (a switch back, a session replaced meanwhile): not this one's size.
        tid = "c1" * 16
        ctx, tdir = self.topic(tid, tokens=330_000, window=380_000)
        upsert_job_record(ctx.state_dir, f"u1-{tid[:4]}", session_id="019e0000-0000-7000-8000-00000000ffff")
        _, sid = self.settle(ctx, tid)
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())

    def test_a_compaction_request_of_the_net_says_why_on_its_step(self):
        from covey.app.compaction import Compaction
        tid = "c2" * 16
        ctx, tdir = self.topic(tid)
        harness = SimpleNamespace(backend=SimpleNamespace(capabilities=lambda ctx: SimpleNamespace(compaction=True)))
        compaction = Compaction(harness, runtime=SimpleNamespace(log=lambda line: None, in_runner=True))
        compaction.set_requested(ctx, 1, tokens=850_000, threshold=820_000, why=session_recovery.NET_WHY)
        job = BridgeReplyJob(job_id=2, user_text="接着做", chat_id="oc_t", message_id="u2", topic_id=tid, timeout=0)
        taken = compaction.turn_context(ctx, job, SID_1)
        self.assertEqual((taken.options.get("compact_first"), taken.options.get("compact_why")),
                         (True, session_recovery.NET_WHY))
        self.assertIsNone(compaction.request(ctx))  # Taken by the turn, once.

    def test_a_turn_that_asked_a_question_never_rolls_over_before_its_answer(self):
        # ``waiting_user``, then ``continued`` once answered: the answer goes on in the session that asked.
        os.environ[session_recovery.TOPIC_ROLLOVER_ENV] = "200000"
        for n, status in enumerate(("continued", "waiting_user")):
            tid = f"a{5 + n}" * 16
            ctx, tdir = self.topic(tid, status=status)
            _, sid = self.settle(ctx, tid)
            self.assertIsNotNone(sid, status)
            self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists(), status)

    def test_zero_threshold_disables_the_window_share_too(self):
        record = {"context_tokens": 900_000, "context_window": 1_000_000}
        self.assertEqual(session_recovery._over_water(record, 0)[0], False)
        self.assertEqual(session_recovery._over_water(record, -5)[0], False)

    def test_unparsable_or_negative_variable_counts_as_zero(self):
        for raw, want in (("abc", 0), ("", 0), ("-3", 0), (" 250000 ", 250_000), ("1.5e5", 0)):
            self.assertEqual(
                session_recovery.topic_rollover_tokens({session_recovery.TOPIC_ROLLOVER_ENV: raw}), want, raw
            )

    def test_butler_keeps_rolling_over_at_compact_tokens_regardless_of_the_variable(self):
        chat = "oc_butler_roll"
        ctx = make_context(self.root)
        state = ctx.state_dir
        state.mkdir(parents=True, exist_ok=True)
        os.environ[butler.ENV] = "1"
        write_json(state / butler.SETTINGS_FILE, {"mode": "agent", "compact_tokens": 200_000})
        butler.configure_state(state)
        butler.forget_mode()
        self.addCleanup(butler.forget_mode)
        self.addCleanup(butler.configure_state, None)
        btid = butler.butler_topic_id(chat)
        ctx, tdir = self.topic(btid, chat=chat)
        no_compact = SimpleNamespace(request=lambda c: None, supported=lambda c: False)
        self.assertEqual(session_recovery.rollover_threshold(state, is_butler=True), 200_000)
        os.environ[session_recovery.TOPIC_ROLLOVER_ENV] = "0"
        _, sid = self.settle(ctx, btid, chat=chat, compaction=no_compact)
        self.assertIsNone(sid)
        self.assertTrue((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())

    def test_butler_under_compact_tokens_keeps_its_session_even_with_a_low_variable(self):
        chat = "oc_butler_keep"
        ctx = make_context(self.root)
        state = ctx.state_dir
        state.mkdir(parents=True, exist_ok=True)
        os.environ[butler.ENV] = "1"
        write_json(state / butler.SETTINGS_FILE, {"mode": "agent", "compact_tokens": 500_000})
        butler.configure_state(state)
        butler.forget_mode()
        self.addCleanup(butler.forget_mode)
        self.addCleanup(butler.configure_state, None)
        btid = butler.butler_topic_id(chat)
        ctx, tdir = self.topic(btid, chat=chat)
        os.environ[session_recovery.TOPIC_ROLLOVER_ENV] = "100000"
        no_compact = SimpleNamespace(request=lambda c: None, supported=lambda c: False)
        _, sid = self.settle(ctx, btid, chat=chat, compaction=no_compact)
        self.assertEqual(sid, SID_1)
        self.assertFalse((tdir / "handoff" / session_recovery.ROLLOVER_FILE).exists())


class AntigravityHandoffSummaryTests(unittest.TestCase):
    """AntigravityBackend.handoff_summary: isolated SQLite snapshot in HandoffHome, read-only, never mutates source."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        clean = {k: v for k, v in os.environ.items() if not k.startswith("FAKE_AGY")}
        self.record_path = self.root / "record.json"
        self.env = mock.patch.dict(
            os.environ,
            {**clean, "HOME": str(self.root), "FAKE_AGY_RECORD": str(self.record_path)},
            clear=True,
        )
        self.env.start()
        self.addCleanup(self.env.stop)

    def _seed_db(self, sid: str) -> Path:
        import sqlite3
        db = self.root / ".gemini" / "antigravity-cli" / "conversations" / f"{sid}.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db))
        try:
            con.execute("CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, step_payload BLOB)")
            con.execute("INSERT INTO steps VALUES (0, 14, ?)", (b"hello",))
            con.commit()
        finally:
            con.close()
        return db

    def _ctx(self):
        ctx = make_context(self.root)
        ctx.state_dir.mkdir(parents=True, exist_ok=True)
        ctx.history_path.parent.mkdir(parents=True, exist_ok=True)
        return dataclasses.replace(
            ctx,
            backend_cmd=[sys.executable, "-I", str(FAKE_AGY)],
            model="gemini-4-neon",
            effort="medium",
            session_path=ctx.history_path.parent / "agy_session_id",
        )

    def test_handoff_summary_snapshots_db_into_scratch_home_and_leaves_source_untouched(self):
        from covey.backends.agy.bridge import READ_ONLY_SETTINGS
        ctx = self._ctx()
        db = self._seed_db(SID_1)
        before_bytes = db.read_bytes()
        os.environ["FAKE_AGY_SCENARIO"] = "ok"

        text, outcome = AntigravityBackend().handoff_summary(ctx, SID_1, "写一份交接摘要", redact=False)
        self.assertEqual(outcome, "写好了")
        self.assertTrue(text.strip())
        self.assertEqual(db.read_bytes(), before_bytes)
        self.assertEqual(list((ctx.state_dir / "tmp").glob("agy-handoff-*")), [])

        recorded = read_object(self.record_path)
        argv = recorded.get("argv") or []
        self.assertIn("--conversation", argv)
        self.assertEqual(argv[argv.index("--conversation") + 1], SID_1)
        self.assertIn("--disable-slash-commands", argv)
        self.assertNotIn("--dangerously-skip-permissions", argv)
        self.assertIn("--settings", argv)
        self.assertEqual(json.loads(argv[argv.index("--settings") + 1]), READ_ONLY_SETTINGS)

    def test_handoff_summary_guards_and_fallback_to_local_digest_on_failure(self):
        from covey.backends.agy.handoff import NOT_REDACTED
        ctx = self._ctx()
        backend = AntigravityBackend()

        # Redaction, device, invalid id, missing db, cancelled all fail closed without touching source.
        self.assertEqual(backend.handoff_summary(ctx, SID_1, "p", redact=True), ("", NOT_REDACTED))
        self.assertEqual(
            backend.handoff_summary(dataclasses.replace(ctx, device="dev1"), SID_1, "p", redact=False),
            ("", "原会话在设备上"),
        )
        self.assertEqual(backend.handoff_summary(ctx, "not-a-uuid", "p", redact=False), ("", "原会话标识不对"))
        self.assertEqual(backend.handoff_summary(ctx, SID_1, "p", redact=False), ("", "找不到原会话文件"))

        self._seed_db(SID_1)
        stop = threading.Event()
        stop.set()
        self.assertEqual(backend.handoff_summary(ctx, SID_1, "p", redact=False, cancel=stop), ("", "已停止"))

        # CLI failure returns empty text with reason; recover_turn gracefully falls back to local digest + transcript.
        os.environ["FAKE_AGY_SCENARIO"] = "error"
        text, outcome = backend.handoff_summary(ctx, SID_1, "p", redact=False)
        self.assertEqual(text, "")
        self.assertTrue(outcome)

        tid = "af" * 16
        tdir = ctx.state_dir / "topics" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        ctx_t = dataclasses.replace(ctx, topic_id=tid, history_path=tdir / "history.jsonl", session_path=tdir / "agy_session_id")
        write_topic(ctx_t, {"topic_id": tid, "topic_number": 99, "harness_id": "agy", "model": "gemini-4-neon"})
        topic_gist.save(ctx_t.state_dir, tid, {"essence": "验证失败回退本地摘要", "goal": "不阻塞新会话"})
        append_history(ctx_t.history_path, "user", "上一轮问题", {"message_id": "u1"})
        append_history(ctx_t.history_path, "assistant", "上一轮回答", {"message_id": "a1"})
        write_json(tdir / "handoff" / session_recovery.ROLLOVER_FILE, {
            "version": 1, "session_id": SID_1, "harness_id": "agy", "model": "gemini-4-neon",
            "workdir": str(ctx_t.workdir), "context_tokens": 310_000, "context_window": 1_000_000, "at": time.time(),
        })
        app = harness_app(AGY_SPEC, backend, AntigravitySessionStore())
        job = BridgeReplyJob(job_id=3, user_text="继续", chat_id="oc_t", message_id="u3", topic_id=tid, timeout=0)
        _, note = session_recovery.recover_turn(ctx_t, job, [], harness=app.harness)
        self.assertIn("[上下文滚动精简]", note)
        self.assertIn("验证失败回退本地摘要", note)
        self.assertIn("transcript-r1.md", note)
        self.assertNotIn("前序会话交接摘要", note)

    def test_handoff_summary_downgrades_heavy_effort_and_caps_timeout(self):
        from covey.backends.agy import handoff as agy_handoff
        from covey.backends.claude import handoff as claude_handoff
        from covey.backends.codex import handoff as codex_handoff
        from covey.backends.pi import handoff as pi_handoff

        for mod in (agy_handoff, claude_handoff, codex_handoff, pi_handoff):
            self.assertEqual(mod.SUMMARY_SECONDS, 45)
        self.assertEqual(agy_handoff.summary_effort(["low", "medium", "high", "xhigh"], "high"), "low")
        self.assertEqual(agy_handoff.summary_effort(["low", "medium", "high", "xhigh"], "xhigh"), "low")
        self.assertEqual(agy_handoff.summary_effort(["medium", "high"], "high"), "medium")
        self.assertEqual(agy_handoff.summary_effort(["low", "medium", "high"], "medium"), "medium")
        self.assertEqual(agy_handoff.summary_effort([], "high"), "")
        self.assertEqual(agy_handoff.summary_effort(None, "high"), "high")

        backend = AntigravityBackend()
        ctx = dataclasses.replace(self._ctx(), model="gemini-4-neon", effort="high")
        with mock.patch.object(backend, "levels", return_value=["low", "medium", "high", "xhigh"]):
            argv = agy_handoff.summary_argv(backend, ctx, SID_1, {})
        self.assertEqual(argv[argv.index("--model") + 1], "gemini-4-neon-low")
        self.assertNotIn("--effort", argv)

    def test_snapshot_wal_zero_source_sidecars_active_wal_deadline_cancel_and_budget_deduction(self):
        import sqlite3
        from covey.backends.agy import handoff

        # 1. Cleanly closed WAL DB: snapshot leaves source directory untouched (no .db-shm / .db-wal created).
        closed_dir = self.root / "wal_closed"
        closed_dir.mkdir(parents=True)
        closed_db = closed_dir / f"{SID_1}.db"
        conn = sqlite3.connect(str(closed_db))
        self.assertEqual(conn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower(), "wal")
        conn.execute("CREATE TABLE t(v TEXT)")
        conn.execute("INSERT INTO t VALUES ('closed-row')")
        conn.commit()
        conn.close()
        before_entries = sorted(p.name for p in closed_dir.iterdir())
        before_bytes = closed_db.read_bytes()

        dst_closed = self.root / "out_closed.db"
        handoff.snapshot_db(closed_db, dst_closed)
        self.assertEqual(sorted(p.name for p in closed_dir.iterdir()), before_entries)
        self.assertEqual(closed_db.read_bytes(), before_bytes)
        with sqlite3.connect(str(dst_closed)) as c2:
            self.assertEqual(c2.execute("SELECT v FROM t").fetchall(), [("closed-row",)])

        # 2. Active uncheckpointed WAL DB: snapshot captures committed WAL rows accurately.
        active_dir = self.root / "wal_active"
        active_dir.mkdir(parents=True)
        active_db = active_dir / f"{SID_2}.db"
        aconn = sqlite3.connect(str(active_db))
        self.assertEqual(aconn.execute("PRAGMA journal_mode=WAL").fetchone()[0].lower(), "wal")
        aconn.execute("PRAGMA wal_autocheckpoint=0")
        aconn.execute("CREATE TABLE t(v TEXT)")
        aconn.execute("INSERT INTO t VALUES ('wal-only-row')")
        aconn.commit()
        self.assertTrue(Path(f"{active_db}-wal").exists() and Path(f"{active_db}-wal").stat().st_size > 0)
        dst_active = self.root / "out_active.db"
        try:
            handoff.snapshot_db(active_db, dst_active)
        finally:
            aconn.close()
        with sqlite3.connect(str(dst_active)) as c3:
            self.assertEqual(c3.execute("SELECT v FROM t").fetchall(), [("wal-only-row",)])

        # 3. Exclusive lock on source: deadline exits within budget without waiting for unlock.
        ctx = self._ctx()
        backend = AntigravityBackend()
        lock = sqlite3.connect(str(closed_db))
        try:
            lock.execute("PRAGMA locking_mode=EXCLUSIVE")
            lock.execute("BEGIN EXCLUSIVE")
            t0 = time.monotonic()
            res_timeout = handoff.summarize(
                backend, ctx, closed_db, SID_1, "p", {"HOME": str(self.root)}, {}, seconds=0.4
            )
            dt_timeout = time.monotonic() - t0
            self.assertEqual(res_timeout, ("", "超过 0.4 秒"))
            self.assertLess(dt_timeout, 1.2)

            # 4. Exclusive lock on source: cancel aborts quickly before unlock.
            stop = threading.Event()
            timer = threading.Timer(0.15, stop.set)
            timer.start()
            t1 = time.monotonic()
            try:
                res_cancel = handoff.summarize(
                    backend, ctx, closed_db, SID_1, "p", {"HOME": str(self.root)}, {}, cancel=stop, seconds=5
                )
            finally:
                timer.cancel()
            dt_cancel = time.monotonic() - t1
            self.assertEqual(res_cancel, ("", "已停止"))
            self.assertLess(dt_cancel, 1.0)
        finally:
            lock.close()

        # 5. Snapshot time is deducted from the timeout passed to stream_subprocess_lines.
        seen_timeouts = []

        def slow_snapshot(src, dst):
            time.sleep(0.25)
            return real_snapshot(src, dst)

        def fake_stream(argv, *, stdin_text, timeout, on_line, env, cwd, cancel_event):
            seen_timeouts.append(timeout)
            on_line(json.dumps({"event": "result", "result": {"status": "SUCCESS", "response": "ok"}}))
            return 0, ""

        real_snapshot = handoff.snapshot_db
        with mock.patch.object(handoff, "snapshot_db", side_effect=slow_snapshot), \
                mock.patch.object(handoff, "stream_subprocess_lines", side_effect=fake_stream):
            res_budget = handoff.summarize(
                backend, ctx, closed_db, SID_1, "p", {"HOME": str(self.root)}, {}, seconds=2
            )
        self.assertEqual(res_budget, ("ok", "写好了"))
        self.assertEqual(len(seen_timeouts), 1)
        self.assertGreater(seen_timeouts[0], 0)
        self.assertLess(seen_timeouts[0], 1.85)


class ManagerTransientPsTimeoutTests(unittest.TestCase):
    def test_transient_ps_timeout_does_not_orphan_live_child_into_unmanaged_pid_deadlock(self):
        from covey.service.manager import Manager, read_json, register, service_key, status_path

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / "state"
            state.mkdir()
            mgr_root = root / "services"
            mgr = Manager(mgr_root, base_delay=0, max_delay=0)
            code = (
                "import os, pathlib, time; "
                f"pathlib.Path({str(state / 'bridge.pid')!r}).write_text(str(os.getpid())); "
                "time.sleep(60)"
            )
            manifest = register(mgr_root, state, [sys.executable, "-B", "-c", code], workdir=root, profile="p1")
            try:
                mgr.reconcile(manifest)
                time.sleep(0.25)
                key = service_key(state)
                child = mgr.children[key]
                self.assertIsNone(child.poll())

                # Simulate macOS ps timeout returning False in is_owned while child.poll() is still None
                with mock.patch("covey.service.manager.is_owned", return_value=False):
                    mgr.reconcile(manifest)
                st = read_json(status_path(mgr_root, key), {})
                self.assertEqual(st.get("status"), "running")
                self.assertEqual(st.get("process", {}).get("pid"), child.pid)

                # Even if status['process'] was cleared on disk, _start re-adopts its own live child cleanly
                st["status"] = "backoff"
                st["process"] = None
                status_path(mgr_root, key).write_text(json.dumps(st))
                mgr.reconcile(manifest)
                st2 = read_json(status_path(mgr_root, key), {})
                self.assertEqual(st2.get("status"), "running")
                self.assertEqual(st2.get("process", {}).get("pid"), child.pid)
            finally:
                for ch in mgr.children.values():
                    ch.terminate()
                    ch.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
