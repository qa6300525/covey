"""Regression and concurrency tests for T184 (T179 batch 2): S4, S5, D3, S6.

- S4: Same-harness rebind (effort or workdir) and cross-harness rebind between snapshot and
  registration must never admit a stale snapshot under the new binding_revision.
- S5: switch_topic question/wait retirement must only retire the replaced binding's questions
  and waiting jobs (plus pre-switch legacy records without binding_revision), leaving newly
  created v2 questions/waits intact and keeping other callers' scope unchanged.
- D3: switch_topic must run slow per-topic directory queries under topic_lock only, keeping
  global LOCK short so another topic can register concurrently while topic A stays protected.
- S6: join_topic and leave_topic must check and mutate ownership atomically under topic_lock,
  emitting receipts only for actual ownership changes across concurrent claim, duplicate claim,
  and stale leave interleavings.
"""

from __future__ import annotations

import json
import os
import tempfile
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

from support.processes import leftover_check
from support.records import write_topic
from support.sessions import write_session_id
from support.world import UnifiedCase

from covey.app import binding, project_lead, project_members
from covey.app.submission import HarnessChanged
from covey.app.web_ops import Ops
from covey.backends.codex.bridge import CodexBackend
from covey.backends.pi.bridge import PiBackend
from covey.core import projects
from covey.core.jobs import context_for_job, find_job_record, job_path, list_job_records, upsert_job_record
from covey.core.locks import LOCK, resource_lock
from covey.core.state import write_private_text
from covey.core.store import JsonDirectoryStore, invalidate_directory
from covey.core.topics import read_topic, topic_file

setUpModule, tearDownModule = leftover_check()


def _write_question(state_dir: Path, token: str, payload: dict) -> Path:
    path = state_dir / "questions" / f"{token}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"schema_version": 1, "revision": 1, "token": token, **payload}
    write_private_text(path, json.dumps(record, ensure_ascii=False))
    invalidate_directory(path.parent)
    return path


class SwitchRaceAndLockTests(UnifiedCase):
    """Tests for S4, S5, and D3 on UnifiedCase."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex-home")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for backend in (CodexBackend, PiBackend):
            p = mock.patch.object(backend, "handoff_summary", autospec=True, return_value=("", "测试不写"))
            p.start()
            self.addCleanup(p.stop)
        self.receive("src", "first question")
        _, self.source = self.route("src")
        data = read_topic(self.source)
        data.update(
            harness_id="codex",
            model="codex-model",
            effort="high",
            model_settings_snapshot=True,
            binding_revision=1,
            workspace_locked=True,
            harness_locked=True,
        )
        write_topic(self.source, data)
        self.codex, self.source = self.route("src")
        write_session_id(self.source.session_path, str(uuid.uuid4()))
        for record in list_job_records(self.ctx.state_dir, limit=0):
            job_path(self.ctx.state_dir, record["key"]).unlink()
        invalidate_directory(job_path(self.ctx.state_dir, "x").parent)
        self.app.runtime.jobs.by_id.clear()
        upsert_job_record(
            self.ctx.state_dir,
            "job-1",
            topic_id=self.source.topic_id,
            chat_id="chat",
            job_id=1,
            status="done",
            backend="codex",
            harness_id="codex",
            kind="chat",
            binding_revision=1,
        )

    def _switch_form(self) -> dict:
        topic = read_topic(self.source)
        return {
            "harness_id": topic["harness_id"],
            "binding_revision": int(topic.get("binding_revision", 1)),
            "job_id": 1,
        }

    # --- S4: same-harness effort change, workdir change, and cross-harness switch ---

    def test_s4_same_harness_effort_change_rejects_stale_snapshot_and_reroutes(self):
        # 1) Internal direct enqueue_chat_job with stale v1/high snapshot after switching to v2/low must fail.
        codex_app, stale_ctx = self.route("src")
        self.assertEqual((stale_ctx.effort, stale_ctx.options.get("binding_revision")), ("high", 1))
        binding.switch_topic(
            self.app.topics,
            self.source,
            "chat",
            self._switch_form(),
            "codex",
            "codex-model",
            "low",
        )
        with self.assertRaises(HarnessChanged):
            codex_app.submission.enqueue_chat_job(stale_ctx, "internal msg", "chat", "m-int-effort")
        self.assertEqual(self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat"), [])

        # 2) Feishu handle_message_event reroutes cleanly when same-harness effort switches between snapshot & reserve.
        codex_app, v2_ctx = self.route("src")
        self.assertEqual((v2_ctx.effort, v2_ctx.options.get("binding_revision")), ("low", 2))
        switched_once = False
        orig_reserve = codex_app.submission.reserve_submission

        def switch_before_reserve(ctx, job, *, steer=False):
            nonlocal switched_once
            if not switched_once and job.message_id == "m-feishu-effort":
                switched_once = True
                binding.switch_topic(
                    self.app.topics,
                    self.source,
                    "chat",
                    self._switch_form(),
                    "codex",
                    "codex-model",
                    "medium",
                )
            return orig_reserve(ctx, job, steer=steer)

        with mock.patch.object(codex_app.submission, "reserve_submission", side_effect=switch_before_reserve):
            self.receive("m-feishu-effort", "feishu effort", root="src")
        jobs = self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat")
        self.assertEqual(len(jobs), 1)
        run_ctx = context_for_job(codex_app.harness.context, jobs[0])
        self.assertEqual((jobs[0].binding_revision, run_ctx.effort), (3, "medium"))

    def test_s4_same_harness_workdir_change_rejects_stale_snapshot_and_web_rebuilds(self):
        dir_b = self.root / "workspace-b"
        dir_b.mkdir(parents=True, exist_ok=True)
        place_b = {"workspace": "ws-b", "workdir": str(dir_b), "run_mode": "direct"}

        # 1) Direct submission with stale workdir snapshot must raise HarnessChanged.
        codex_app, stale_ctx = self.route("src")
        old_workdir = str(stale_ctx.workdir)
        binding.switch_topic(
            self.app.topics,
            self.source,
            "chat",
            self._switch_form(),
            "codex",
            "codex-model",
            "high",
            place=place_b,
        )
        with self.assertRaises(HarnessChanged):
            codex_app.submission.enqueue_chat_job(stale_ctx, "stale dir", "chat", "m-int-dir")
        self.assertEqual(self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat"), [])

        # 2) Web say rebuilds under new binding when workdir switches between event_context and reserve.
        dir_c = self.root / "workspace-c"
        dir_c.mkdir(parents=True, exist_ok=True)
        place_c = {"workspace": "ws-c", "workdir": str(dir_c), "run_mode": "direct"}
        web = Ops(self.app)
        switched_once = False
        orig_reserve = codex_app.submission.reserve_submission

        def switch_dir_before_reserve(ctx, job, *, steer=False):
            nonlocal switched_once
            if not switched_once and job.message_id == "web-op-dir":
                switched_once = True
                binding.switch_topic(
                    self.app.topics,
                    self.source,
                    "chat",
                    self._switch_form(),
                    "codex",
                    "codex-model",
                    "high",
                    place=place_c,
                )
            return orig_reserve(ctx, job, steer=steer)

        with mock.patch.object(codex_app.submission, "reserve_submission", side_effect=switch_dir_before_reserve):
            msg = web.say(
                self.ctx.state_dir,
                "chat",
                {"op_id": "op-dir", "topic_key": self.source.topic_id},
                {"text": "hello new dir"},
            )
        self.assertIn("已开下一轮", msg)
        jobs = self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat")
        self.assertEqual(len(jobs), 1)
        run_ctx = context_for_job(codex_app.harness.context, jobs[0])
        self.assertNotEqual(str(run_ctx.workdir), old_workdir)
        self.assertEqual((jobs[0].binding_revision, str(run_ctx.workdir)), (3, str(dir_c)))

        # 3) If binding keeps changing on retry, web say explicitly refuses without queueing.
        self.app.runtime.jobs.by_id.clear()
        with mock.patch.object(codex_app.submission, "reserve_submission", side_effect=HarnessChanged("still changing")):
            with self.assertRaises(ValueError) as err:
                web.say(
                    self.ctx.state_dir,
                    "chat",
                    {"op_id": "op-dir-refuse", "topic_key": self.source.topic_id},
                    {"text": "refused msg"},
                )
        self.assertIn("未入队", str(err.exception))
        self.assertEqual(self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat"), [])

    def test_s4_cross_harness_switch_reroutes_feishu_and_rebuilds_web(self):
        codex_app, v1_ctx = self.route("src")
        switched_once = False
        orig_reserve = codex_app.submission.reserve_submission

        def switch_to_claude(ctx, job, *, steer=False):
            nonlocal switched_once
            if not switched_once and job.message_id == "m-cross-feishu":
                switched_once = True
                binding.switch_topic(
                    self.app.topics,
                    self.source,
                    "chat",
                    self._switch_form(),
                    "claude",
                    "sonnet",
                    "high",
                )
            return orig_reserve(ctx, job, steer=steer)

        with mock.patch.object(codex_app.submission, "reserve_submission", side_effect=switch_to_claude):
            self.receive("m-cross-feishu", "cross feishu", root="src")
        jobs = self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat")
        self.assertEqual(len(jobs), 1)
        self.assertEqual((jobs[0].harness_id, jobs[0].binding_revision), ("claude", 2))

        # Web say when switching claude -> codex mid-flight must rebuild on codex v3.
        upsert_job_record(self.ctx.state_dir, "m-cross-feishu", status="done")
        self.app.runtime.jobs.by_id.clear()
        claude_app = self.app.apps["claude"]
        web = Ops(self.app)
        switched_web = False
        orig_claude_reserve = claude_app.submission.reserve_submission

        def switch_back_to_codex(ctx, job, *, steer=False):
            nonlocal switched_web
            if not switched_web and job.message_id == "web-op-cross":
                switched_web = True
                binding.switch_topic(
                    self.app.topics,
                    self.source,
                    "chat",
                    self._switch_form(),
                    "codex",
                    "codex-model",
                    "low",
                )
            return orig_claude_reserve(ctx, job, steer=steer)

        with mock.patch.object(claude_app.submission, "reserve_submission", side_effect=switch_back_to_codex):
            msg = web.say(
                self.ctx.state_dir,
                "chat",
                {"op_id": "op-cross", "topic_key": self.source.topic_id},
                {"text": "cross web"},
            )
        self.assertIn("已开下一轮", msg)
        jobs = self.app.runtime.jobs.topic_jobs(self.source.topic_id, "chat")
        self.assertEqual(len(jobs), 1)
        run_ctx = context_for_job(codex_app.harness.context, jobs[0])
        self.assertEqual((jobs[0].harness_id, jobs[0].binding_revision, run_ctx.effort), ("codex", 3, "low"))

    # --- S5: switch_topic retirement only cancels old generation ---

    def test_s5_switch_retires_v1_only_and_leaves_concurrent_v2_question_answerable(self):
        q1_path = _write_question(
            self.ctx.state_dir,
            "tok_v1_q",
            {
                "topic_id": self.source.topic_id,
                "chat_id": "chat",
                "job_id": 11,
                "job_key": "job-v1-wait",
                "harness_id": "codex",
                "binding_revision": 1,
                "status": "pending",
                "questions": [{"id": "q1", "header": "h", "question": "v1?", "options": [{"label": "A"}]}],
            },
        )
        upsert_job_record(
            self.ctx.state_dir,
            "job-v1-wait",
            topic_id=self.source.topic_id,
            chat_id="chat",
            job_id=11,
            status="waiting_user",
            backend="codex",
            harness_id="codex",
            binding_revision=1,
        )

        orig_retire = binding.retire_open_questions
        q2_holder: dict[str, Path] = {}

        def inject_v2_before_retire(*args, **kwargs):
            # Simulate v2 running right after switch_topic released topic_lock and before retirement runs.
            q2_holder["path"] = _write_question(
                self.ctx.state_dir,
                "tok_v2_q",
                {
                    "topic_id": self.source.topic_id,
                    "chat_id": "chat",
                    "job_id": 12,
                    "job_key": "job-v2-wait",
                    "harness_id": "codex",
                    "binding_revision": 2,
                    "status": "pending",
                    "questions": [{"id": "q2", "header": "h", "question": "v2?", "options": [{"label": "B"}]}],
                },
            )
            upsert_job_record(
                self.ctx.state_dir,
                "job-v2-wait",
                topic_id=self.source.topic_id,
                chat_id="chat",
                job_id=12,
                status="waiting_user",
                backend="codex",
                harness_id="codex",
                binding_revision=2,
            )
            return orig_retire(*args, **kwargs)

        with mock.patch.object(binding, "retire_open_questions", side_effect=inject_v2_before_retire):
            binding.switch_topic(
                self.app.topics,
                self.source,
                "chat",
                self._switch_form(),
                "codex",
                "codex-model",
                "low",
            )

        q1 = json.loads(q1_path.read_text())
        q2 = json.loads(q2_holder["path"].read_text())
        j1 = find_job_record(self.ctx.state_dir, "job-v1-wait")
        j2 = find_job_record(self.ctx.state_dir, "job-v2-wait")
        self.assertEqual(q1["status"], "cancelled")
        self.assertEqual(j1["status"], "continued")
        self.assertEqual(q2["status"], "pending")
        self.assertEqual(j2["status"], "waiting_user")

    def test_s5_legacy_records_without_revision_retired_by_preswitch_set_and_other_callers_unchanged(self):
        legacy_q = _write_question(
            self.ctx.state_dir,
            "tok_legacy_old",
            {
                "topic_id": self.source.topic_id,
                "chat_id": "chat",
                "job_id": 21,
                "job_key": "job-legacy-old",
                "harness_id": "codex",
                "status": "pending",
                "questions": [{"id": "q1", "header": "h", "question": "legacy?", "options": [{"label": "A"}]}],
            },
        )
        upsert_job_record(
            self.ctx.state_dir,
            "job-legacy-old",
            topic_id=self.source.topic_id,
            chat_id="chat",
            job_id=21,
            status="waiting_user",
            backend="codex",
            harness_id="codex",
        )

        orig_retire = binding.retire_open_questions
        after_q_holder: dict[str, Path] = {}

        def inject_after_switch(*args, **kwargs):
            after_q_holder["path"] = _write_question(
                self.ctx.state_dir,
                "tok_after_no_rev",
                {
                    "topic_id": self.source.topic_id,
                    "chat_id": "chat",
                    "job_id": 22,
                    "job_key": "job-after-no-rev",
                    "harness_id": "codex",
                    "status": "pending",
                    "questions": [{"id": "q2", "header": "h", "question": "after?", "options": [{"label": "B"}]}],
                },
            )
            upsert_job_record(
                self.ctx.state_dir,
                "job-after-no-rev",
                topic_id=self.source.topic_id,
                chat_id="chat",
                job_id=22,
                status="waiting_user",
                backend="codex",
                harness_id="codex",
            )
            return orig_retire(*args, **kwargs)

        with mock.patch.object(binding, "retire_open_questions", side_effect=inject_after_switch):
            binding.switch_topic(
                self.app.topics,
                self.source,
                "chat",
                self._switch_form(),
                "codex",
                "codex-model",
                "low",
            )

        self.assertEqual(json.loads(legacy_q.read_text())["status"], "cancelled")
        self.assertEqual(find_job_record(self.ctx.state_dir, "job-legacy-old")["status"], "continued")
        self.assertEqual(json.loads(after_q_holder["path"].read_text())["status"], "pending")
        self.assertEqual(find_job_record(self.ctx.state_dir, "job-after-no-rev")["status"], "waiting_user")

        # Non-switch caller (e.g. project_end / default retire_open_questions) still retires all open questions.
        binding.retire_open_questions(self.app.topics, self.codex, self.source, "chat", reason="project_done")
        self.assertEqual(json.loads(after_q_holder["path"].read_text())["status"], "cancelled")
        self.assertEqual(find_job_record(self.ctx.state_dir, "job-after-no-rev")["status"], "continued")

    # --- D3: slow per-topic directory queries do not hold global LOCK ---

    def test_d3_slow_switch_query_does_not_block_other_topic_registration_and_protects_topic_a(self):
        # Create a second independent topic B.
        self.receive("src_b", "topic B first")
        _, topic_b_ctx = self.route("src_b")
        data_b = read_topic(topic_b_ctx)
        data_b.update(
            harness_id="codex",
            model="codex-model",
            effort="high",
            model_settings_snapshot=True,
            binding_revision=1,
            workspace_locked=True,
            harness_locked=True,
        )
        write_topic(topic_b_ctx, data_b)
        codex_b, topic_b_ctx = self.route("src_b")
        for rec in list_job_records(self.ctx.state_dir, limit=0):
            if rec.get("topic_id") == topic_b_ctx.topic_id:
                job_path(self.ctx.state_dir, rec["key"]).unlink(missing_ok=True)
        invalidate_directory(job_path(self.ctx.state_dir, "x").parent)
        self.app.runtime.jobs.by_id.clear()

        entered_query = threading.Event()
        release_query = threading.Event()
        orig_query = JsonDirectoryStore.query

        def paused_jobs_query(store_self, predicate=None, **equals):
            if store_self.directory.name == "jobs" and equals.get("topic_id") == self.source.topic_id and not entered_query.is_set():
                entered_query.set()
                release_query.wait(timeout=5.0)
            return orig_query(store_self, predicate, **equals)

        switch_error: list[BaseException] = []

        def run_switch():
            try:
                binding.switch_topic(
                    self.app.topics,
                    self.source,
                    "chat",
                    self._switch_form(),
                    "codex",
                    "codex-model",
                    "low",
                )
            except BaseException as exc:  # noqa: BLE001
                switch_error.append(exc)

        with mock.patch.object(JsonDirectoryStore, "query", paused_jobs_query):
            t_switch = threading.Thread(target=run_switch)
            t_switch.start()
            self.assertTrue(entered_query.wait(timeout=3.0), "switch_topic did not reach jobs query")
            try:
                # While topic A is paused inside jobs directory query, LOCK must be free for topic B.
                acquired = LOCK.acquire(blocking=False)
                if acquired:
                    LOCK.release()
                self.assertTrue(acquired, "global LOCK was held during switch_topic slow directory query")
                job_b = codex_b.submission.enqueue_chat_job(topic_b_ctx, "concurrent B", "chat", "m-topic-b")
                self.assertIsNotNone(job_b)
                self.assertEqual(len(self.app.runtime.jobs.topic_jobs(topic_b_ctx.topic_id, "chat")), 1)
            finally:
                release_query.set()
            t_switch.join(timeout=5.0)

        self.assertEqual(switch_error, [])
        self.assertEqual((read_topic(self.source)["binding_revision"], read_topic(self.source)["effort"]), (2, "low"))

    def test_d3_topic_a_still_refuses_switch_when_answer_turns_submitting(self):
        q_path = _write_question(
            self.ctx.state_dir,
            "tok_submitting_a",
            {
                "topic_id": self.source.topic_id,
                "chat_id": "chat",
                "job_id": 31,
                "job_key": "job-a-wait",
                "harness_id": "codex",
                "binding_revision": 1,
                "status": "pending",
                "questions": [{"id": "q1", "header": "h", "question": "ok?", "options": [{"label": "A"}]}],
            },
        )
        orig_busy = binding.busy_reason

        def mark_submitting_after_busy(topics, ctx, chat, action="确认更换"):
            res = orig_busy(topics, ctx, chat, action=action)
            # Independent question answer write under its own question lock right after busy_reason returns.
            with resource_lock("question", q_path):
                rec = json.loads(q_path.read_text())
                rec["status"] = "submitting"
                write_private_text(q_path, json.dumps(rec, ensure_ascii=False))
                invalidate_directory(q_path.parent)
            return res

        with mock.patch.object(binding, "busy_reason", side_effect=mark_submitting_after_busy):
            with self.assertRaises(ValueError) as ctx_err:
                binding.switch_topic(
                    self.app.topics,
                    self.source,
                    "chat",
                    self._switch_form(),
                    "codex",
                    "codex-model",
                    "low",
                )
        self.assertIn("回答正在提交", str(ctx_err.exception))
        self.assertEqual(read_topic(self.source)["binding_revision"], 1)


class ProjectClaimConcurrencyTests(unittest.TestCase):
    """Tests for S6: concurrent project claim, duplicate claim, and stale leave."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        patcher = mock.patch.dict(os.environ, {projects.ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.topic_id = "a" * 32
        tfile = topic_file(self.state, self.topic_id)
        tfile.parent.mkdir(parents=True, exist_ok=True)
        write_private_text(
            tfile,
            json.dumps(
                {
                    "topic_id": self.topic_id,
                    "chat_id": "oc_chat",
                    "harness_id": "codex",
                    "origin": {"title": "并发归属测试话题"},
                },
                ensure_ascii=False,
            )
            + "\n",
        )
        self.pid1 = "proj11"
        self.pid2 = "proj22"
        for pid, name in ((self.pid1, "专项一"), (self.pid2, "专项二")):
            rec = projects.new_record(chat_id="oc_chat", name=name, goal="g", project_id=pid, now=1000.0)
            projects.create(self.state, rec)

    def _receipts(self, pid: str) -> list[dict]:
        inbox = project_lead.inbox_dir(self.state, pid)
        if not inbox.exists():
            return []
        return [json.loads(p.read_text()) for p in sorted(inbox.glob("*.json"))]

    def test_s6_two_projects_claim_same_topic_concurrently(self):
        barrier = threading.Barrier(2, timeout=5.0)
        orig_read = projects.read_record
        seen = 0
        seen_lock = threading.Lock()

        def synced_read(state_dir, pid):
            nonlocal seen
            res = orig_read(state_dir, pid)
            with seen_lock:
                first_two = seen < 2
                if first_two:
                    seen += 1
            if first_two:
                barrier.wait()
            return res

        outcomes: dict[str, str] = {}

        def worker(pid: str):
            try:
                project_members.join_topic(self.state, pid, self.topic_id, why="并发收进", by="tidy")
                outcomes[pid] = "ok"
            except ValueError as exc:
                outcomes[pid] = f"err:{exc}"

        with mock.patch.object(projects, "read_record", side_effect=synced_read):
            t1 = threading.Thread(target=worker, args=(self.pid1,))
            t2 = threading.Thread(target=worker, args=(self.pid2,))
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        winners = [pid for pid, val in outcomes.items() if val == "ok"]
        losers = [pid for pid, val in outcomes.items() if val.startswith("err:")]
        self.assertEqual(len(winners), 1, f"expected exactly 1 winner, got {outcomes}")
        self.assertEqual(len(losers), 1, f"expected exactly 1 loser, got {outcomes}")
        winner, loser = winners[0], losers[0]

        owner = projects.topic_project(self.state, self.topic_id)
        self.assertIsNotNone(owner)
        self.assertEqual(owner.id, winner)
        self.assertIn(self.topic_id, projects.read_record(self.state, winner).get("threads") or [])
        self.assertNotIn(self.topic_id, projects.read_record(self.state, loser).get("threads") or [])
        self.assertEqual(len(self._receipts(winner)), 1)
        self.assertEqual(len(self._receipts(loser)), 0)

    def test_s6_same_project_duplicate_concurrent_claim_emits_single_receipt(self):
        barrier = threading.Barrier(2, timeout=5.0)
        orig_read = projects.read_record
        seen = 0
        seen_lock = threading.Lock()

        def synced_read(state_dir, pid):
            nonlocal seen
            res = orig_read(state_dir, pid)
            with seen_lock:
                first_two = seen < 2
                if first_two:
                    seen += 1
            if first_two:
                barrier.wait()
            return res

        errors: list[BaseException] = []

        def worker():
            try:
                project_members.join_topic(self.state, self.pid1, self.topic_id, why="重复收进", by="owner")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with mock.patch.object(projects, "read_record", side_effect=synced_read):
            t1 = threading.Thread(target=worker)
            t2 = threading.Thread(target=worker)
            t1.start()
            t2.start()
            t1.join(timeout=5.0)
            t2.join(timeout=5.0)

        self.assertEqual(errors, [])
        rec = projects.read_record(self.state, self.pid1)
        self.assertEqual(rec.get("threads"), [self.topic_id])
        self.assertEqual(len(self._receipts(self.pid1)), 1)

    def test_s6_stale_leave_from_old_project_cannot_clear_new_owner(self):
        # Topic starts in pid1.
        project_members.join_topic(self.state, self.pid1, self.topic_id, why="初始归入", by="owner")
        before_receipts_p1 = len(self._receipts(self.pid1))

        # Interleave: stale leave from pid1 reads pid1 before topic moves to pid2, then tries to release.
        orig_release = project_members.project_clicks.release
        moved = False

        def move_to_p2_before_release(state, topic, pid):
            nonlocal moved
            if not moved and pid == self.pid1:
                moved = True
                # Simulate legitimate move from pid1 -> pid2 happening before stale leave finishes.
                orig_release(state, topic, self.pid1)
                projects.remove_member(state, self.pid1, topic)
                project_members.join_topic(state, self.pid2, topic, why="已转入专项二", by="owner")
            return orig_release(state, topic, pid)

        with mock.patch.object(project_members.project_clicks, "release", side_effect=move_to_p2_before_release):
            left = project_members.leave_topic(self.state, self.pid1, self.topic_id, why="迟到移出")

        self.assertFalse(left)
        owner = projects.topic_project(self.state, self.topic_id)
        self.assertIsNotNone(owner)
        self.assertEqual(owner.id, self.pid2)
        self.assertIn(self.topic_id, projects.read_record(self.state, self.pid2).get("threads") or [])
        self.assertNotIn(self.topic_id, projects.read_record(self.state, self.pid1).get("threads") or [])
        self.assertEqual(len(self._receipts(self.pid1)), before_receipts_p1)
        self.assertEqual(len(self._receipts(self.pid2)), 1)


if __name__ == "__main__":
    unittest.main()
