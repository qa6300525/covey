"""T187 regressions: S9 (collab continuation non-enqueue & crash reconciliation) and D1 (settle & council decoupling)."""
from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.world import UnifiedCase
from covey.app import (butler_asks, butler_relay, collab_flow, council_cards, detached, knowledge_collect,
                       memory_collect, model_council, owner_send, project_loop, revisits, runner_spawn)
from covey.cards import collab_card
from covey.core import collab, run_dir as rd, turn_source
from covey.core import collab_records as records
from covey.core.history_storage import append_history, history_lines
from covey.core.jobs import BridgeReplyJob, context_for_job, find_job_record, upsert_job_record
from covey.core.result import ExecutionOutcome, VerifiedRootReply
from covey.core.saved_results import authorize_verified_reply, observe_verified_reply
from covey.core.state import write_json
from covey.core.topics import load_topic, topic_file

SESSION = "11111111-2222-4333-8444-555555555555"


def _history_ids(path: Path) -> list[str]:
    if not path.is_file():
        return []
    found = []
    for line in history_lines(path):
        item = json.loads(line)
        if item.get("message_id"):
            found.append(str(item["message_id"]))
    return found


class TestS9CollabReplyFailureAndReconcile(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {turn_source.SWITCH: "1"}))
        self.app.runtime.access.agent_chat = lambda chat, group=None: chat == "chat"
        self.app.messenger.create_and_send_card = mock.Mock(return_value=("", ""))
        self.state = self.ctx.state_dir
        self.flow = self.app.collab

    def _topic(self, mid: str) -> str:
        self.receive(mid, "initial " + mid)
        _, ctx = self.route(mid)
        self.app.topics.select_harness(ctx, "chat", "claude")
        app, ctx = self.route(mid)
        app.submission.start_workspace(ctx, "chat", ctx.workspace_name)
        job = self.app.runtime.jobs.queue.get_nowait()
        upsert_job_record(self.state, job.message_id, status="done", prompt_uuid="u-" + mid,
                          prompt_session=SESSION, final_text="T done " + mid)
        self.app.runtime.unregister_reply_job(job)
        (topic_file(self.state, ctx.topic_id).parent / "claude_session_id").write_text(SESSION)
        return ctx.topic_id

    def _label(self, topic: str) -> str:
        return f"T{load_topic(self.state, topic)['topic_number']}"

    def _queued(self) -> list:
        jobs = []
        while not self.app.runtime.jobs.queue.empty():
            jobs.append(self.app.runtime.jobs.queue.get_nowait())
        return jobs

    def _start_and_get_ask_job(self):
        helper, integrator = self._topic("om_h"), self._topic("om_i")
        key = "om_root"
        checkpoint = self.state / "checkpoints" / f"{key}.json"
        asks = [{"to": self._label(helper), "question": "确认下方案"}]
        write_json(checkpoint, {"phase": "完成", collab_flow.FIELD: asks}, ensure_ascii=False)
        append_history(topic_file(self.state, integrator).parent / "history.jsonl",
                       "user", "问问对方", {"message_id": key})
        upsert_job_record(self.state, key, status="done", verified_reply_authorized=True, job_id=50,
                          topic_id=integrator, chat_id="chat", message_id=key, sender_id="owner",
                          user_text="问问对方", checkpoint_path=str(checkpoint), backend="claude", harness_id="claude")
        rec = find_job_record(self.state, key)
        self.flow.after_runner(SimpleNamespace(message_id=rec["message_id"], job_id=rec["job_id"]), self.ctx)
        [ask_job] = self._queued()
        return helper, integrator, ask_job

    def _finish_ask(self, ask_job, text: str = "结论是采用方案 B"):
        app = self.app.apps[ask_job.harness_id]
        ctx = context_for_job(app.harness.context, ask_job)
        ask_job.bridge_run_id = str(uuid.uuid4())
        reply = VerifiedRootReply(backend="claude", run_id=ask_job.bridge_run_id,
                                  session_id="22222222-2222-4333-8444-555555555555",
                                  boundary=("u1",), message_ids=("a1",), text=text)
        observe_verified_reply(ctx, ask_job, "claude", reply)
        outcome = ExecutionOutcome(status="completed", identity_confirmed=True, cleanup_confirmed=True,
                                   protection_confirmed=True, resume_allowed=True, reply_fingerprint=reply.fingerprint)
        self.assertTrue(authorize_verified_reply(ctx, ask_job, "claude", reply, outcome))
        upsert_job_record(self.state, ask_job.message_id, status="done")
        self.app.runtime.unregister_reply_job(ask_job)
        self.flow.after_runner(ask_job, self.ctx)

    def test_s9_explicit_non_enqueue_fails_once_keeps_replies_and_writes_history_once(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        claude_app = self.app.apps["claude"]
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"

        with mock.patch.object(claude_app.models, "prepare_submission_context",
                               side_effect=ValueError("模型未配置")), \
                mock.patch.object(self.app.messenger, "send_message",
                                  wraps=self.app.messenger.send_message) as send_msg:
            self._finish_ask(ask_job, "结论是采用方案 B")
            base_now = time.time()
            # Four scans across LOST and past the 1800s window must not rewrite history or requeue.
            for delta in (collab_flow.LOST + 10, collab_flow.LOST * 3, 1000, collab.WINDOW_SECONDS + 60):
                self.flow.tick(self.ctx, now=base_now + delta)

        [record] = records.records(self.state)
        self.assertEqual(len(record["replies"]), 1)
        reply = record["replies"][0]
        reply_mid = reply["message_id"]
        self.assertEqual(reply["state"], "failed")
        self.assertTrue(reply.get("reason"))
        # Settled ask reply is preserved intact.
        self.assertEqual(record["asks"][0]["reply"]["text"], "结论是采用方案 B")
        # Zero continuation jobs enqueued; history has at most one row for this continuation.
        self.assertIsNone(find_job_record(self.state, reply_mid))
        self.assertEqual(self._queued(), [])
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)
        # Visible failure on view & card, and stop button is no longer shown.
        view = records.view(record)
        self.assertEqual(view["replies"][0]["state"], "failed")
        self.assertTrue(view["replies"][0].get("reason"))
        self.assertFalse(collab_card.stoppable(view))
        card_json = json.dumps(collab_card.collab_card(view), ensure_ascii=False)
        self.assertIn("续接没有排上", card_json)
        # Failure notice sent once (idempotent key).
        failed_notices = [call for call in send_msg.call_args_list
                          if "续接没能排上" in str(call)]
        self.assertEqual(len(failed_notices), 1)

    def test_s9_restart_with_existing_job_does_not_requeue_or_duplicate_history(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"
        self._finish_ask(ask_job, "已有任务不重排")
        [cont_job] = self._queued()
        reply_mid = cont_job.message_id
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)

        # Simulate restart while job is still running and reply stayed queued.
        upsert_job_record(self.state, reply_mid, status="running")
        self.app.runtime.unregister_reply_job(cont_job)
        now = time.time() + collab_flow.LOST + 30
        self.flow.tick(self.ctx, now=now)
        self.flow.tick(self.ctx, now=now + collab_flow.LOST + 30)
        self.assertEqual(self._queued(), [])
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)
        [record] = records.records(self.state)
        self.assertEqual(record["replies"][0]["state"], "queued")

        # Once the existing job finishes, look reconciles it to done without requeuing.
        upsert_job_record(self.state, reply_mid, status="done")
        self.flow.tick(self.ctx, now=now + collab_flow.LOST + 60)
        self.assertEqual(self._queued(), [])
        [record] = records.records(self.state)
        self.assertEqual(record["state"], collab.DONE)
        self.assertEqual(record["replies"][0]["state"], "done")

    def test_s9_restart_without_job_reconciles_intent_and_writes_history_once(self):
        _, integrator, ask_job = self._start_and_get_ask_job()
        hist_path = topic_file(self.state, integrator).parent / "history.jsonl"
        # Simulate crash between advance() + append_history() and enqueue_chat_job() persistence:
        # intercept queue_reply during advance so reply stays queued with no job record yet,
        # and pre-write history once as if crash happened right after append_history.
        with mock.patch.object(self.flow, "queue_reply", return_value=None):
            self._finish_ask(ask_job, "崩溃前尚未入队")
        [record] = records.records(self.state)
        reply = record["replies"][0]
        reply_mid = reply["message_id"]
        self.assertEqual(reply["state"], "queued")
        self.assertIsNone(find_job_record(self.state, reply_mid))
        append_history(hist_path, "user", "pre-crash line", {"message_id": reply_mid, "chat_id": "chat"})
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)

        # After restart and LOST window, look reconciles the orphan intent by original message_id.
        self.flow.tick(self.ctx, now=time.time() + collab_flow.LOST + 5)
        [requeued] = self._queued()
        self.assertEqual(requeued.message_id, reply_mid)
        self.assertIsNotNone(find_job_record(self.state, reply_mid))
        # History was NOT duplicated on retry.
        self.assertEqual(_history_ids(hist_path).count(reply_mid), 1)


class TestD1SettleDecouplingTraces(UnifiedCase):
    def _record_hooks(self, stack, trace: list):
        def rec(name):
            def _fn(*args, **kwargs):
                trace.append((name, args, kwargs))
            return _fn

        stack.enter_context(mock.patch.object(knowledge_collect, "collect", side_effect=rec("knowledge")))
        stack.enter_context(mock.patch.object(memory_collect, "collect", side_effect=rec("memory")))
        stack.enter_context(mock.patch.object(owner_send, "collect", side_effect=rec("owner_send")))
        stack.enter_context(mock.patch.object(butler_asks, "collect", side_effect=rec("butler_asks.collect")))
        stack.enter_context(mock.patch.object(butler_asks, "answered", side_effect=rec("butler_asks.answered")))
        stack.enter_context(mock.patch.object(detached, "collab_after", side_effect=rec("collab")))
        stack.enter_context(mock.patch.object(project_loop, "after_runner", side_effect=rec("project_loop")))
        stack.enter_context(mock.patch.object(revisits, "after_runner", side_effect=rec("revisits")))
        stack.enter_context(mock.patch.object(butler_relay, "after_runner", side_effect=rec("butler_relay")))
        stack.enter_context(mock.patch.object(self.app, "council_after", side_effect=rec("model_council")))

    def _job(self, mid: str = "om_d1", job_id: int = 11):
        app = self.app.apps["claude"]
        ctx = app.harness.context
        job = BridgeReplyJob(job_id=job_id, user_text="hi", chat_id="chat", message_id=mid,
                             timeout=60, topic_id="t" * 16)
        upsert_job_record(ctx.state_dir, mid, status="done", job_id=job_id, topic_id=job.topic_id, chat_id="chat")
        return app, ctx, job

    def test_d1_normal_finish_guarded_stop_stranded_start_and_runner_traces(self):
        import contextlib

        app, ctx, job = self._job("om_d1_norm", 11)
        expected_normal = [
            "knowledge", "memory", "owner_send", "butler_asks.collect", "butler_asks.answered",
            "collab", "project_loop", "revisits", "butler_relay", "model_council",
        ]

        # 1. Normal finish (finish_detached -> after_job)
        d1 = rd.run_dir(ctx.state_dir, job.message_id)
        d1.mkdir(parents=True, exist_ok=True)
        write_json(d1 / rd.EXIT, {"status": "finished", "finished_at": time.time()})
        trace_normal: list = []
        with contextlib.ExitStack() as stack:
            self._record_hooks(stack, trace_normal)
            detached.finish_detached(self.app, app, job, ctx, d1)
        self.assertEqual([t[0] for t in trace_normal], expected_normal)
        proj_call = next(t for t in trace_normal if t[0] == "project_loop")
        rev_call = next(t for t in trace_normal if t[0] == "revisits")
        relay_call = next(t for t in trace_normal if t[0] == "butler_relay")
        mc_call = next(t for t in trace_normal if t[0] == "model_council")
        self.assertEqual(proj_call[1], (self.app.runtime.log, ctx.state_dir, job))
        self.assertEqual(rev_call[1], (self.app.runtime.log, ctx.state_dir, job))
        self.assertEqual(relay_call[1], (self.app, job, ctx))
        self.assertEqual(mc_call[1], (self.app, job, ctx))

        # 2. Guarded stop (finish_detached when policy_guard.requested is True)
        trace_guarded: list = []
        with contextlib.ExitStack() as stack:
            self._record_hooks(stack, trace_guarded)
            stack.enter_context(mock.patch.object(detached, "requested", return_value=True))
            detached.finish_detached(self.app, app, job, ctx, d1)
        self.assertEqual([t[0] for t in trace_guarded], ["collab", "project_loop", "revisits", "butler_relay"])
        self.assertEqual(trace_guarded[1][1], (self.app.runtime.log, ctx.state_dir, job))
        self.assertEqual(trace_guarded[2][1], (self.app.runtime.log, ctx.state_dir, job))
        self.assertEqual(trace_guarded[3][1], (self.app, job, ctx))

        # 3. Stranded start (end_stranded -> after_job)
        _, _, job2 = self._job("om_d1_strand", 12)
        d2 = rd.run_dir(ctx.state_dir, job2.message_id)
        d2.mkdir(parents=True, exist_ok=True)
        write_json(d2 / rd.HANDOFF, {"harness": app.spec.name, "job": runner_spawn.dump_job(job2)})
        write_json(d2 / rd.EXIT, {"status": "finished", "finished_at": time.time()})
        detached.end_due(ctx.state_dir, job2, lambda _m: None)
        trace_stranded: list = []
        with contextlib.ExitStack() as stack:
            self._record_hooks(stack, trace_stranded)
            detached.end_stranded(self.app, ctx)
            detached.end_stranded(self.app, ctx)  # Idempotent: second call runs nothing.
        self.assertEqual([t[0] for t in trace_stranded], expected_normal)

        # 4. Task runner process (in_runner=True -> after_job is a strict no-op)
        trace_runner: list = []
        self.app.runtime.runner = object()
        try:
            with contextlib.ExitStack() as stack:
                self._record_hooks(stack, trace_runner)
                detached.after_job(self.app, app, job, ctx)
        finally:
            self.app.runtime.runner = None
        self.assertEqual(trace_runner, [])

    def test_d1_decoupling_boundaries_and_switches_off_noop(self):
        # CouncilCards no longer proxies after_runner; unified gateway attaches model_council.after_runner directly
        # as gateway.council_after, and council_after calls it without going through council_cards.
        self.assertFalse(hasattr(council_cards.CouncilCards, "after_runner"))
        self.assertIs(self.app.council_after, model_council.after_runner)
        _, ctx, job = self._job("om_d1_bound", 13)
        mc_after = mock.Mock()
        gw_no_cards = SimpleNamespace(runtime=SimpleNamespace(log=lambda _m: None, in_runner=False),
                                      council_after=mc_after)
        detached.council_after(gw_no_cards, job, ctx)
        mc_after.assert_called_once_with(gw_no_cards, job, ctx)

        # butler_relay.after_runner no longer calls project_loop or revisits behind the scenes.
        with mock.patch.object(project_loop, "after_runner") as pl, \
                mock.patch.object(revisits, "after_runner") as rv:
            butler_relay.after_runner(gw_no_cards, job, ctx)
        pl.assert_not_called()
        rv.assert_not_called()

        # With optional core switches off, after_job writes no project/revisit/collab/council artifacts.
        env_off = {"COVEY_PROJECTS": "", "COVEY_REVISIT": "", turn_source.SWITCH: ""}
        with mock.patch.dict(os.environ, env_off):
            detached.after_job(self.app, self.app.apps["claude"], job, ctx)
        self.assertFalse((ctx.state_dir / "projects").exists())
        self.assertFalse((ctx.state_dir / "revisits").exists())
        self.assertFalse((ctx.state_dir / "collab").exists())
