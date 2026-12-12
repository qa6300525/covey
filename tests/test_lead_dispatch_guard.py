"""Guardrails against piling unrelated tasks into one member topic:
- project_topic_send defaults to queuing behind a running turn (steer=False, skipping workspace_command)
- queued-not-started turns still merge cleanly without interrupting
- heavy topics, auto-retry-waiting topics, and unconfirmed mid-turn steers are refused BEFORE take_in / claim_approval / opened ledger
- state pack surfaces load and write branches without breaking pack_sent dedup on ended rows
- project_remember refuses pinning recurring work to a T number
- project_topic_fork forks a finished member topic into the project with a short root card (no top-level thread forward),
  counts toward finish_gate, and refuses running/non-member/lead topics
- queued lead turns still relay conclusions via awaited_target
"""
from __future__ import annotations

import datetime as dt
import json
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import test_butler_relay as relay_tests
import test_project_ask as ask_tests
import test_project_lead as lead_tests
from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, PID, butler_topics_token

from covey.app.answers import AnswerBy
from covey.app.butler import relay_targets
from covey.app.project import lead_thread, project_approvals, project_lead, project_tools
from covey.core import butler, butler_opened, butler_tool_specs, deliveries, project_checklist, projects, revisits, turn_source
from covey.core.jobs import job_key, upsert_job_record
from covey.core.state import write_json
from covey.core.topics import load_topic


def _iso(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).isoformat()


class LeadDispatchGuardTest(lead_tests.ToolsCase):
    def _claude(self):
        return self.app.topics.apps["claude"]

    def _running_topic(self, req="open"):
        data = self.tool("project_topic_start", request_id=req, title="排查缓存映射", prompt="先查缓存映射",
                         readonly=True, why="独立任务")["data"]
        job = self.job(req)
        job.execution_started = True
        job.backend_control = SimpleNamespace(steer=mock.Mock(return_value=None), remote=False)
        started = _iso(time.time() - 180)
        upsert_job_record(self.state, job_key(job.message_id, job.job_id), job_id=job.job_id, message_id=job.message_id,
                          chat_id=CHAT, topic_id=data["topic_id"], status="running", created_at=started,
                          updated_at=started)
        return data, job

    def test_running_topic_defaults_to_queue_without_steer_or_workspace_command(self):
        data, job = self._running_topic()
        target_app = self.app.topics.apps[load_topic(self.state, data["topic_id"])["harness_id"]]
        with mock.patch.object(target_app, "workspace_command",
                               side_effect=AssertionError("must not call workspace_command")), \
                mock.patch.object(target_app.submission, "enqueue_chat_job",
                                  wraps=target_app.submission.enqueue_chat_job) as enq:
            answer = self.tool("project_topic_send", request_id="q1", thread=data["label"], text="下一轮再查一下配置")
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["data"]["queued"])
        self.assertFalse(answer["data"]["steered"])
        self.assertEqual(answer["data"]["after_job_id"], job.job_id)
        job.backend_control.steer.assert_not_called()
        enq.assert_called_once()
        self.assertFalse(enq.call_args.kwargs.get("steer", False))
        self.assertIn("不打断当前任务", answer["text"])
        # A second send while a queued turn already exists hits the heavy guard and refuses without reuse.
        second = self.tool("project_topic_send", request_id="q2", thread=data["label"], text="再排一件新事")
        self.assertFalse(second["ok"])
        self.assertEqual(second["data"].get("refused"), "reuse")
        self.assertIn("在排队", second["text"])

    def test_queued_not_started_job_merges_cleanly_under_default_delivery(self):
        data = self.tool("project_topic_start", request_id="open", title="排查队列", prompt="先看队列",
                         readonly=True, why="独立任务")["data"]
        job = self.job("open")
        self.assertEqual(self._claude().steering.steer_stage(job), "queued")
        answer = self.tool("project_topic_send", request_id="m1", thread=data["label"], text="顺便核对重试次数")
        self.assertTrue(answer["ok"], answer)
        self.assertTrue(answer["data"]["steered"])
        self.assertFalse(answer["data"].get("queued", False))

    def test_steer_on_running_topic_requires_fix_and_stops_at_two_active_steers(self):
        data, job = self._running_topic()
        refused = self.tool("project_topic_send", request_id="st0", thread=data["label"],
                            text="马上改方向", delivery="steer")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["data"].get("refused"), "reuse")
        self.assertIn("reuse=fix", refused["text"])
        job.backend_control.steer.assert_not_called()

        # First explicit delivery=steer + reuse=fix succeeds (records 1st delivery).
        ok = self.tool("project_topic_send", request_id="st1", thread=data["label"],
                       text="方向错了，改成查表 3", delivery="steer", reuse="fix")
        self.assertTrue(ok["ok"], ok)
        self.assertTrue(ok["data"]["steered"])

        # Add 1 more active supplement (total 2 on this running job) -> next steer is refused.
        key = job_key(job.message_id, job.job_id)
        deliveries.save_delivery(deliveries.delivery_path(self.state, data["topic_id"], "om_s2"),
                                 {"status": "sent", "job_key": key, "topic_id": data["topic_id"], "text": "补充 2"})
        blocked = self.tool("project_topic_send", request_id="st2", thread=data["label"],
                            text="再补一条", delivery="steer", reuse="fix")
        self.assertFalse(blocked["ok"])
        self.assertIn("本轮已补充 2 次", blocked["text"])

    def test_a_send_marked_as_rework_is_logged_whole_and_counted_for_its_items(self):
        data, _ = self._running_topic()
        topic = data["topic_id"]
        projects.update(self.state, PID, lambda record: record.update(checklist={"items": [
            {"id": "c1", "criterion": "缓存映射查清", "topic": topic}, {"id": "c2", "criterion": "回归测试补齐", "topic": "f" * 32}]}))
        plain = self.tool("project_topic_send", request_id="w0", thread=data["label"], text="下一轮再看一眼")
        self.assertTrue(plain["ok"], plain)
        self.assertEqual(project_checklist.reworks(self.state, PID), [])
        for request_id, reuse in (("w1", "fix"), ("w2", "fix")):
            sent = self.tool("project_topic_send", request_id=request_id, thread=data["label"], text="方向错了，改成查表 3",
                             delivery="steer", reuse=reuse)
            self.assertTrue(sent["ok"], sent)
        self.assertFalse(self.tool("project_topic_send", request_id="w3", thread=data["label"], text="再补一条",
                                   delivery="steer", reuse="fix")["ok"])
        rows = project_checklist.reworks(self.state, PID)
        self.assertEqual([(row.topic, row.items, row.reuse, row.job) for row in rows], [(topic, ("c1",), "fix", "lead-job")] * 2)
        self.assertEqual(project_checklist.rework_counts(rows), {"c1": 2})
        self.assertEqual(project_checklist.reworks(self.state, PID, since=rows[-1].at + 1), [])
        acted = projects.read_record(self.state, PID)["acted"]
        self.assertEqual([row.get("reuses") for row in acted if row["job"] == "lead-job"], [["fix", "fix"]])

    def test_heavy_topic_refusal_runs_before_take_in_approval_and_opened_ledger(self):
        from covey.app.topics import topic_target

        other = topic_target(self._claude(), CHAT, {"root_id": "om_heavy"}).topic_id
        path = self.state / "topics" / other / "topic.json"
        write_topic(self.state, json.loads(path.read_text()), topic_id=other, harness_id="claude", topic_number=88,
                    origin={"title": "老话题"})
        now = time.time()
        for i in range(1, 13):
            ts = _iso(now - (20 - i) * 60)
            write_job(self.state, f"om_h{i}-{i}", topic_id=other, chat_id=CHAT, job_id=i, status="done",
                      created_at=ts, updated_at=ts)
        commit = ask_tests.COMMIT
        q = ask_tests.question_record("tok-heavy", questions=[ask_tests.deploy_question(commits=(commit,))],
                                      status="submitting", answers={"dep": {"answers": ["部署"]}})
        approval_id = project_approvals.note(self.state, q, AnswerBy("owner", "card", open_id="ou_user"))["granted"][0]
        before_opened = set(butler_opened.folder(self.state).glob("*.json"))

        refused = self.tool("project_topic_send", request_id="h-refuse", thread="T88",
                            text=f"部署 {commit[:8]}", approval=approval_id)
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["data"].get("refused"), "reuse")
        self.assertIn("累计 12 轮", refused["text"])
        # Not taken into the project, approval still active, no opened ledger file written.
        self.assertNotIn(other, projects.read_record(self.state, PID).get("threads") or ())
        after_row = next(r for r in projects.read_record(self.state, PID)["approvals"] if r["id"] == approval_id)
        self.assertEqual(after_row["state"], project_approvals.ACTIVE)
        self.assertEqual(set(butler_opened.folder(self.state).glob("*.json")), before_opened)

        # Retrying with explicit reuse=rework succeeds, consumes approval, and records reuse in acted.
        ok = self.tool("project_topic_send", request_id="h-ok", thread="T88",
                       text=f"部署 {commit[:8]}", approval=approval_id, reuse="rework")
        self.assertTrue(ok["ok"], ok)
        self.assertIn(other, projects.read_record(self.state, PID).get("threads") or ())
        final_row = next(r for r in projects.read_record(self.state, PID)["approvals"] if r["id"] == approval_id)
        self.assertEqual(final_row["state"], project_approvals.CONSUMED)
        acted_rows = projects.read_record(self.state, PID).get("acted") or []
        self.assertTrue(any("rework" in (r.get("reuses") or ()) for r in acted_rows))

    def test_heavy_triggers_for_24h_lead_turns_context_pct_and_queued_turn_but_ignores_revisits(self):
        tid = "ab" * 16
        write_topic(self.state, {"topic_id": tid}, topic_id=tid, chat_id=CHAT, harness_id="claude", topic_number=19,
                    origin={"title": "轮询话题"}, project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, tid)
        now = time.time()
        # 15 revisit jobs + 3 retry jobs do NOT make a topic heavy.
        for i in range(1, 16):
            write_job(self.state, f"{revisits.PREFIX}{i}-{i}", message_id=f"{revisits.PREFIX}{i}",
                      topic_id=tid, chat_id=CHAT, job_id=i, status="done", created_at=_iso(now - 60))
        for i in range(16, 19):
            write_job(self.state, f"om_r{i}-{i}", message_id=f"om_r{i}", topic_id=tid, chat_id=CHAT, job_id=i,
                      status="done", retry_of="om_prev-1", created_at=_iso(now - 30))
        load = project_lead.topic_load(self.state, tid, now=now)
        self.assertEqual(load["turns"], 0)
        self.assertFalse(load["heavy"])

        # 4 lead turns in 24h trips heavy.
        src = turn_source.stamp(turn_source.LEAD, origin={"topic": LEAD}, via="lead")
        for i in range(20, 24):
            write_job(self.state, f"main-l{i}-{i}", message_id=f"main-l{i}", topic_id=tid, chat_id=CHAT, job_id=i,
                      status="done", turn_source=src, created_at=_iso(now - 300))
        load_24h = project_lead.topic_load(self.state, tid, now=now)
        self.assertTrue(load_24h["heavy"])
        self.assertTrue(any("近 24 小时已派 4 轮" in r for r in load_24h["reasons"]))

        # Context >= 60% of window trips heavy even on a 200k window.
        tid2 = "cd" * 16
        write_topic(self.state, {"topic_id": tid2}, topic_id=tid2, chat_id=CHAT, harness_id="claude", topic_number=20,
                    origin={"title": "大上下文"}, project=projects.project_field(PID, projects.MEMBER))
        write_job(self.state, "om_c1-1", message_id="om_c1", topic_id=tid2, chat_id=CHAT, job_id=1, status="done",
                  context_tokens=130_000, context_window=200_000, created_at=_iso(now - 60))
        load_ctx = project_lead.topic_load(self.state, tid2, now=now)
        self.assertEqual(load_ctx["ctx_pct"], 65)
        self.assertTrue(load_ctx["heavy"])
        self.assertTrue(any("上下文已占 65%" in r for r in load_ctx["reasons"]))

    def test_auto_retry_waiting_topic_refuses_send_without_reuse(self):
        data = self.tool("project_topic_start", request_id="ar-open", title="自动重试测试", prompt="跑个任务",
                         readonly=True, why="测试")["data"]
        job = self.job("ar-open")
        self.app.runtime.unregister_reply_job(job)
        write_job(self.state, job.message_id, status="failed", auto_retry_state="pending")
        refused = self.tool("project_topic_send", request_id="ar-1", thread=data["label"], text="顺便改一下")
        self.assertFalse(refused["ok"])
        self.assertEqual(refused["data"].get("refused"), "reuse")
        self.assertIn("自动重试", refused["text"])
        ok = self.tool("project_topic_send", request_id="ar-2", thread=data["label"], text="改由这次接手", reuse="rework")
        self.assertTrue(ok["ok"], ok)

    def test_project_remember_refuses_pinning_t_number_assignment(self):
        for bad in ("现网改动优先复用 T1152", "日志排查固定交给 T42 处理", "默认走 T9 推进发布"):
            with self.assertRaises(ValueError) as ctx:
                self.tool("project_remember", kind="rule", text=bad)
            self.assertIn("T 号", str(ctx.exception))

    def test_project_topic_fork_member_only_short_card_and_finish_gate(self):
        data = self.tool("project_topic_start", request_id="fk-open", title="缓存调研", prompt="查清楚缓存方案",
                         readonly=True, why="先调研")["data"]
        job = self.job("fk-open")
        # Running topic cannot be forked and refusal points to project_topic_start (not topic_send).
        running_refusal = self.tool("project_topic_fork", request_id="fk-run", thread=data["label"],
                                    title="分叉实验", prompt="用旧背景试另一种方案")
        self.assertFalse(running_refusal["ok"])
        self.assertIn("project_topic_start", running_refusal["text"])
        self.assertNotIn("topic_send", running_refusal["text"])

        # Finish source turn -> fork succeeds with forward=False (no thread forward spam to top-level chat).
        self.app.runtime.unregister_reply_job(job)
        upsert_job_record(self.state, job_key(job.message_id, job.job_id), job_id=job.job_id, message_id=job.message_id,
                          chat_id=CHAT, topic_id=data["topic_id"], status="done", user_text="查清楚缓存方案")
        with mock.patch.object(self.app.topics.apps[load_topic(self.state, data["topic_id"])["harness_id"]].forks,
                               "forward_thread", side_effect=AssertionError("lead fork must not forward thread")):
            forked = self.tool("project_topic_fork", request_id="fk-ok", thread=data["label"],
                               title="独立实现新映射", prompt="基于调研结果独立实现新映射")
        self.assertTrue(forked["ok"], forked)
        new_id = forked["data"]["topic_id"]
        self.assertIn(new_id, projects.read_record(self.state, PID).get("threads") or ())
        self.assertEqual(load_topic(self.state, new_id).get("project"), projects.project_field(PID, projects.MEMBER))
        self.assertIn("fork", project_tools.HANDED)
        self.assertTrue(project_tools.handed_out(projects.read_record(self.state, PID)))

        # Non-member topic is refused.
        from covey.app.topics import topic_target

        outside = topic_target(self._claude(), CHAT, {"root_id": "om_out"}).topic_id
        write_topic(self.state, json.loads((self.state / "topics" / outside / "topic.json").read_text()),
                    topic_id=outside, harness_id="claude", topic_number=99, origin={"title": "外部话题"})
        refused_out = self.tool("project_topic_fork", request_id="fk-out", thread="T99",
                                title="外部", prompt="测试")
        self.assertFalse(refused_out["ok"])
        self.assertIn("不是这个专项的成员话题", refused_out["text"])

    def test_lead_thread_words_supports_queue_and_fork(self):
        req_q = SimpleNamespace(args={"text": "排在后面做"})
        req_f = SimpleNamespace(args={"title": "分叉任务", "prompt": "带着背景做新事"})
        self.assertTrue(lead_thread.words(req_q, "queue", "T5").startswith("→ T5 排到下一轮"))
        self.assertTrue(lead_thread.words(req_f, "fork", "T6").startswith("→ T6 分叉：分叉任务"))
        self.assertIn("带着背景做新事", lead_thread.words(req_f, "fork", "T6"))

    def test_state_pack_shows_load_and_keeps_ended_row_dedup_stable(self):
        tid = "ef" * 16
        write_topic(self.state, {"topic_id": tid}, topic_id=tid, chat_id=CHAT, harness_id="claude", topic_number=31,
                    origin={"title": "分支改造"}, project=projects.project_field(PID, projects.MEMBER),
                    repos=[{"name": "covey", "mode": "write", "branch": "topic/T31"}])
        projects.add_member(self.state, PID, tid)
        now = time.time()
        for i in (1, 2, 3):
            write_job(self.state, f"om_e{i}-{i}", message_id=f"om_e{i}", topic_id=tid, chat_id=CHAT, job_id=i,
                      status="done", context_tokens=140_000, context_window=200_000,
                      created_at=_iso(now - 1000), updated_at=_iso(now - 900))
        record = projects.read_record(self.state, PID)
        keep1 = {}
        pack1 = project_lead.state_pack(self.state, record, "lead-1", full=True, receipts=[], keep=keep1)
        self.assertIn("3 轮", pack1)
        self.assertIn("上下文 70%", pack1)
        self.assertIn("分支 topic/T31", pack1)
        self.assertIn("较重，新事另开", pack1)
        # Ended row must NOT include elapsed minutes or live counters; next turn folds into TOPICS_LEFT.
        self.assertNotIn("分 ·", pack1)
        pack2 = project_lead.state_pack(self.state, record, "lead-2", full=False, receipts=[], sent=keep1, keep={})
        self.assertIn(project_lead.TOPICS_LEFT.format(count=1), pack2)

        # Starting a new turn makes the row show up again with live elapsed time.
        write_job(self.state, "om_e4-4", message_id="om_e4", topic_id=tid, chat_id=CHAT, job_id=4,
                  status="running", created_at=_iso(now - 300), updated_at=_iso(now - 300))
        pack3 = project_lead.state_pack(self.state, record, "lead-3", full=False, receipts=[], sent=keep1, keep={})
        self.assertIn("在做 5 分", pack3)
        self.assertNotIn("其余 1 个话题", pack3)

    def test_project_topic_fork_is_secondary_not_handing(self):
        self.assertIn("project_topic_fork", butler_tool_specs.SECONDARY)
        self.assertNotIn("project_topic_fork", butler_tool_specs.HANDING)
        self.assertLess(project_tools.FINISH_NEXT.index("project_topic_start"),
                        project_tools.FINISH_NEXT.index("project_topic_send"))


class QueuedLeadRelayTest(relay_tests.AwaitedCase):
    """A turn queued behind a running one via project_topic_send (main-<token>) still resolves awaited_target."""

    def test_queued_lead_turn_relays_conclusion_to_owner(self):
        previous = butler.configure_state(self.state)
        self.addCleanup(butler.configure_state, previous)
        projects.create(self.state, projects.new_record(chat_id=relay_tests.CHAT, name="测试专项", goal="测试",
                                                        project_id=self.PID))
        projects.add_member(self.state, self.PID, relay_tests.TOPIC)
        self.lead_turn("main-lead1")
        token = butler_topics_token("q-relay")
        lead_key = job_key("main-lead1", 7)
        write_json(butler_opened.folder(self.state) / f"{token}.json",
                   {"request": "q-relay", "job_key": lead_key, "chat_id": relay_tests.CHAT,
                    "topic_id": relay_tests.TOPIC, "by": "lead", "at": time.time(),
                    "answer": {"ok": True, "data": {"queued": True, "steered": False}}})
        target = relay_targets.awaited_target(self.state, self.job("main-" + token, 9))
        self.assertIsNotNone(target)
        self.assertEqual(target["reply_to"], "om_lead_card")
        self.assertEqual(target["main_key"], lead_key)


if __name__ == "__main__":
    unittest.main()
