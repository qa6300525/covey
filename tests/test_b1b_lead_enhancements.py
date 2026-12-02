"""Unit tests for Module B1-B Project Lead enhancements and trimmed COVEY_TOPIC_FIRST."""
from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import enter_context
from support.records import state_dir, write_job, write_topic

from covey.app import butler as butler_app, project_end, project_lead, project_loop, project_tools, revisits
from covey.core import butler, butler_settings, butler_tool_specs, failure, project_checklist, project_memory, projects, role_rules, topic_first, turn_source
from covey.core.butler_requests import Request
from covey.core.jobs import checkpoint_file, find_job_record
from covey.core.state import read_json, write_json

CHAT = "oc_owner_dm"
PID = "b1b2c3d4e5f6"
LEAD = projects.lead_topic_id(CHAT, PID)
NOW = 1_800_000_000.0


class LeadB1BCase(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {
            **clean,
            projects.ENV: "1",
            projects.AUTOWAKE_ENV: "1",
            "COVEY_COLLAB": "1",
        }, clear=True))
        write_json(self.state / butler_settings.FILE, {"mode": "agent"})
        butler.forget_mode()
        self.record = projects.create(
            self.state,
            projects.new_record(chat_id=CHAT, name="测试专项", goal="验证负责人增强套件", project_id=PID, now=NOW),
        )[0]
        write_topic(
            self.state,
            topic_id=LEAD,
            chat_id=CHAT,
            harness_id="claude",
            project=projects.project_field(PID, projects.LEAD),
        )
        self.logs: list[str] = []
        self.env = SimpleNamespace(
            state_dir=self.state,
            chat=lambda: CHAT,
            topics=SimpleNamespace(apps={}, runtime=SimpleNamespace(log=self.logs.append)),
            runtime=SimpleNamespace(log=self.logs.append),
        )

    def lead_job(self, key="om_lead_1", job_id=1, **fields):
        return write_job(self.state, key, topic_id=LEAD, chat_id=CHAT, job_id=job_id, **fields)

    def call(self, tool_fn, job_key="om_lead_1", req_id="req1", **args):
        return tool_fn(self.env, Request(id=req_id, tool=tool_fn.__name__, args=args, job_key=job_key, created_at=NOW))


class TopicFirstAndRoleRulesTests(LeadB1BCase):
    def test_topic_first_rules_omit_mandatory_verification_topic_spawn(self):
        with mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}):
            rules = project_lead.lead_rules()
            tools = [t["name"] for t in butler_tool_specs.lead_tools(os.environ)]
        self.assertIn("做跨线收口", rules)
        self.assertIn("project_downgrade", rules)
        self.assertIn("project_downgrade", tools)
        self.assertNotIn("开一个只读的验收话题", rules)

    def test_role_rules_append_to_butler_and_lead_with_optimistic_conflict_guard(self):
        saved = role_rules.save(self.state, "lead", "- 先结论后明细", base="")
        self.assertTrue(saved["changed"])
        with self.assertRaises(role_rules.Conflict):
            role_rules.save(self.state, "lead", "- 冲突覆盖", base="stale_sha")
        self.assertIn("[主人追加的负责人做法]", project_lead.lead_rules(state_dir=self.state))
        self.assertIn("- 先结论后明细", project_lead.lead_resume_rules(state_dir=self.state))
        role_rules.save(self.state, "butler", "- 管家追加规则", base="")
        self.assertIn("- 管家追加规则", butler_app.own_rules(self.state, resumed=True))


class ProjectAskAndEndLifecycleTests(LeadB1BCase):
    def _write_pending_ask(self, token: str, job_key: str, job_id: int, qid: str, question: str, origin="project_ask"):
        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        record = {
            "token": token,
            "topic_id": LEAD,
            "chat_id": CHAT,
            "job_id": job_id,
            "job_key": job_key,
            "status": "pending",
            "origin": origin,
            "created_at": NOW + job_id,
            "questions": [{"id": qid, "question": question, "options": [{"label": "方案A（推荐）"}, {"label": "方案B"}]}],
        }
        write_json(qdir / f"{token}.json", record)
        return record

    def test_project_ask_merges_pending_asks_and_does_not_block_lead_busy(self):
        self.lead_job("om_lead_1", job_id=1, status="waiting_user")
        self._write_pending_ask("1111111111111111", "om_lead_1", 1, "q1", "第一题选哪个？")
        self.assertFalse(project_loop.lead_busy(self.state, LEAD))

        self.lead_job("om_lead_2", job_id=2, status="running")
        ans = self.call(
            project_tools.project_ask,
            job_key="om_lead_2",
            summary="请拍板方案",
            questions=[{"id": "q2", "question": "第二题选哪个？", "options": [{"label": "A"}, {"label": "B"}]}],
        )
        self.assertTrue(ans["ok"])
        self.assertEqual(ans["data"]["questions"], ["q1", "q2"])
        cp = read_json(checkpoint_file(self.state, "om_lead_2"), {})
        self.assertEqual(cp["origin"], "project_ask")
        self.assertTrue(cp["requires_user"])
        self.assertEqual([q["id"] for q in cp["questions"]], ["q1", "q2"])

    def test_project_ask_close_and_asks_block_in_state_pack(self):
        self.lead_job("om_lead_1", job_id=1, status="waiting_user")
        self._write_pending_ask("2222222222222222", "om_lead_1", 1, "q1", "是否先发灰度？")
        pack = project_lead.state_pack(self.state, projects.read_record(self.state, PID), "om_lead_2", full=False)
        self.assertIn("token=2222222222222222", pack)
        self.assertIn("project_ask_close", pack)

        self.lead_job("om_lead_2", job_id=2, status="running")
        closed = self.call(project_tools.project_ask_close, job_key="om_lead_2", reason="主人已在私聊拍板先发灰度")
        self.assertTrue(closed["ok"])
        self.assertEqual(closed["data"]["closed"], 1)
        qrec = read_json(self.state / "questions" / "2222222222222222.json", {})
        self.assertEqual(qrec["status"], "cancelled")
        self.assertEqual(qrec["cancel_reason"], "lead_closed")
        self.assertEqual(qrec["cancel_note"], "主人已在私聊拍板先发灰度")
        self.assertEqual(find_job_record(self.state, "om_lead_1")["status"], "continued")

    def test_project_finish_puts_away_pending_asks_and_drops_same_turn_ask(self):
        self.lead_job("om_lead_1", job_id=1, status="waiting_user")
        self._write_pending_ask("3333333333333333", "om_lead_1", 1, "q1", "旧问题")
        self.lead_job("om_lead_2", job_id=2, status="running")
        self.call(project_tools.project_ask, job_key="om_lead_2", questions=[{"id": "q2", "question": "同轮提问"}])
        done = self.call(project_tools.project_finish, job_key="om_lead_2", summary="第一行结论\n- 明细一\n- 明细二")
        self.assertTrue(done["ok"], done)
        qrec = read_json(self.state / "questions" / "3333333333333333.json", {})
        self.assertEqual(qrec["status"], "cancelled")
        self.assertEqual(qrec["cancel_reason"], "project_done")
        cp = read_json(checkpoint_file(self.state, "om_lead_2"), {})
        self.assertFalse(cp.get("requires_user"))
        rec = projects.read_record(self.state, PID)
        self.assertEqual(rec["notes"][-1]["text"], "第一行结论\n- 明细一\n- 明细二")


class MemoryReviseNoteChecklistTests(LeadB1BCase):
    def test_snapshot_refused_and_memory_revise_enforces_owner_guard(self):
        self.lead_job("om_lead_1", job_id=1, status="running")
        with self.assertRaisesRegex(ValueError, "快照"):
            self.call(project_tools.project_remember, kind="fact", text="现网第 73 代部署已完成，进度 80%")

        saved = self.call(project_tools.project_remember, kind="fact", text="对账库默认只读账号 readonly_v1")
        mid = saved["data"]["id"]
        updated = self.call(project_tools.project_memory_revise, op="update", id=mid, text="对账库只读账号改为 readonly_v2", why="DBA 轮换")
        self.assertTrue(updated["ok"])
        retired = self.call(project_tools.project_memory_revise, op="retire", id=mid, why="迁移结束后下线")
        self.assertTrue(retired["ok"])

        owner_rule, _ = project_memory.add(self.state, PID, "严禁直接删线上表", "constraint", "owner")
        with self.assertRaisesRegex(ValueError, "主人的长期约定"):
            self.call(project_tools.project_memory_revise, op="update", id=owner_rule["id"], text="可以删表")

    def test_note_overlong_counts_zi_and_names_longest_lines(self):
        self.lead_job("om_lead_1", job_id=1, status="running")
        long_line = "中" * 350
        short_line = "短结论"
        with self.assertRaises(ValueError) as ctx:
            self.call(project_tools.project_note, text=f"{short_line}\n{long_line}\n{long_line}")
        msg = str(ctx.exception)
        self.assertIn("最多 600 字", msg)
        self.assertIn("第 2 行 350 字", msg)

    def test_checklist_short_titles_and_long_title_hint(self):
        self.lead_job("om_lead_1", job_id=1, status="running")
        ans = self.call(
            project_tools.project_checklist,
            items=[{"title": "这是一个超过十四个字的检查表短标题测试", "criterion": "所有单测全部通过"}],
        )
        self.assertTrue(ans["ok"], ans)
        self.assertIn("超过 14 字", ans["text"])
        self.assertIn("「这是一个超过十四个字的检查表短标题测试」", ans["text"])


class ProjectLoopTopicFirstAndLimitWaitTests(LeadB1BCase):
    def test_limit_wait_and_quiet_start_prevent_rapid_failed_wake_loops(self):
        self.lead_job(
            "lead-b1b2c3d4e5f6-1",
            job_id=1,
            status="failed",
            status_message=failure.STARTUP_FAILED + "RuntimeError: auth expired",
            timings={"execution_finished": NOW - 15},
        )
        record = projects.read_record(self.state, PID)
        pending = [project_lead.add_receipt(self.state, PID, "thread_end", "T1 的任务 #2 做完", at=NOW - 10)]
        why, until = project_loop.limit_wait(self.state, record, pending, NOW)
        self.assertEqual(why, "down")
        self.assertEqual(until, NOW - 15 + 60)

        second_wake = SimpleNamespace(message_id="lead-b1b2c3d4e5f6-2", job_id=2, topic_id=LEAD)
        self.assertTrue(project_loop.quiet_start(self.state, second_wake, now=NOW))

    def test_topic_first_rousing_gathering_and_member_revisit(self):
        member1, member2 = "11" * 16, "22" * 16
        write_topic(self.state, topic_id=member1, chat_id=CHAT, harness_id="codex", topic_number=11,
                    project=projects.project_field(PID, projects.MEMBER))
        write_topic(self.state, topic_id=member2, chat_id=CHAT, harness_id="codex", topic_number=12,
                    project=projects.project_field(PID, projects.MEMBER))
        projects.add_member(self.state, PID, member1)
        projects.add_member(self.state, PID, member2)
        write_job(self.state, "m1-1", topic_id=member1, chat_id=CHAT, job_id=11, status="done")
        write_job(self.state, "m2-1", topic_id=member2, chat_id=CHAT, job_id=12, status="running")

        with mock.patch.dict(os.environ, {topic_first.SWITCH: "1"}):
            self.assertTrue(revisits.may_revisit(self.state, member1, CHAT))
            self.assertFalse(revisits.may_revisit(self.state, LEAD, CHAT))
            rec = projects.read_record(self.state, PID)
            quiet = [
                {"id": "r1", "kind": "joined", "thread": member1, "at": NOW},
                {"id": "r2", "kind": "asked", "thread": member1, "at": NOW},
            ]
            self.assertEqual(project_loop.rousing(self.state, rec, quiet), [])
            done_item = [{"id": "r3", "kind": "thread_end", "thread": member1, "outcome": "done",
                          "text": "T11 的任务 #11 做完", "at": NOW - 30}]
            self.assertTrue(project_loop.gathering(self.state, rec, done_item, NOW))
            self.assertFalse(project_loop.gathering(self.state, rec, done_item, NOW + 150))


if __name__ == "__main__":
    unittest.main()
