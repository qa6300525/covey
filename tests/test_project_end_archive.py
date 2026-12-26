"""IMP-018 tests: best-effort memory archiving on project_end.end(), reopen compatibility & restore,
and active-project >60 waterline compacting reminder at the tail of state_pack() without touching lead_rules."""
from __future__ import annotations

import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import state_dir, write_job

from covey.app import project_end, project_lead, project_loop, project_tools
from covey.app.prompt_delta import PromptDelta
from covey.core import butler, project_memory as memory, projects
from covey.core.harness import BridgeContext
from covey.core.topics import set_topic_project, topic_file
from covey.core.state import write_json

CHAT = "oc_owner_dm"
PID = "a1b2c3d4e5f6"
LEAD = projects.lead_topic_id(CHAT, PID)
NOW = 1_800_000_000.0


class Case(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, {butler.ENV: "1", projects.ENV: "1", "COVEY_COLLAB": "0"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = state_dir(self)
        prev_state = butler._state
        butler.configure_state(self.state)
        self.addCleanup(butler.configure_state, prev_state)
        rec = projects.new_record(chat_id=CHAT, name="巡检专项", project_id=PID, now=NOW)
        rec["lead_topic_id"] = LEAD
        rec["goal"] = "完成全量巡检并收口"
        rec["owner_at"] = NOW
        projects.create(self.state, rec)
        write_json(topic_file(self.state, LEAD), {
            "topic_id": LEAD,
            "chat_id": CHAT,
            "title": "巡检专项",
            "harness_id": "agy",
            "workdir": "/tmp",
        })
        set_topic_project(self.state, LEAD, PID, projects.LEAD)

    def reload(self):
        return projects.read_record(self.state, PID)

    def seed_memories(self, count: int, *, start: int = 0):
        for i in range(start, start + count):
            memory.add(self.state, PID, f"有效约束条目 {i}", "fact", "lead", now=NOW + i)


class EndArchiveTest(Case):
    def test_end_done_archives_active_memory_keeps_style_tombstone_and_answers(self):
        rule, _ = memory.add(self.state, PID, "上线前必须经过主线回归", "constraint", "owner",
                             now=NOW, origin={"message_id": "om_r1", "quote": "上线前必须经过主线回归"})
        deleted, _ = memory.add(self.state, PID, "已废除旧规则", "fact", "lead", now=NOW + 1)
        memory.delete(self.state, PID, deleted["id"], now=NOW + 2)
        memory.set_style(self.state, PID, "汇报风格：report=milestones；detail=简", now=NOW + 3)
        token = "b" * 16
        memory.note_answers(
            self.state, PID,
            {"token": token, "topic_id": "t1", "job_id": 2, "questions": [{"id": "q1"}], "answers": {"q1": {"answers": ["A"]}}},
            [{"index": 1, "item": "q1", "text": "主人答：选 A"}],
            now=NOW + 4,
        )

        logs = []
        record, retired = project_end.end(self.state, PID, projects.DONE, "全部交付完成", log=logs.append)
        self.assertEqual((record["state"], retired), (projects.DONE, []))
        self.assertEqual(memory.effective_count(self.state, self.reload()), 0)
        self.assertEqual(memory.diagnose_waterline(self.state, now=NOW + 10)["needs_archive_count"], 0)
        self.assertEqual([r["kind"] for r in memory.live(self.state, self.reload())], ["style"])
        self.assertEqual([r["id"] for r in memory.tombstones(self.state, self.reload(), now=NOW + 10)], [deleted["id"]])
        self.assertEqual(memory.answer_record(self.state, PID, token)["token"], token)

        arch = memory.archived(self.state, PID)
        self.assertEqual(len(arch), 2)
        self.assertEqual({item["id"] for item in arch}, {rule["id"], memory.answer_id(token, 1)})
        self.assertTrue(all(item.get("archive_reason") == project_end.DONE for item in arch))
        self.assertTrue(any("archived memory=2" in line for line in logs))

    def test_end_cancelled_downgraded_and_merged_archive_memory(self):
        # 1) Downgraded (CANCELLED)
        self.seed_memories(3)
        record, _ = project_end.end(self.state, PID, projects.CANCELLED, projects.DOWNGRADED)
        self.assertEqual(record["state"], projects.CANCELLED)
        self.assertEqual(memory.effective_count(self.state, self.reload()), 0)
        arch = memory.archived(self.state, PID)
        self.assertEqual(len(arch), 3)
        self.assertTrue(all(item.get("archive_reason") == project_end.CANCELLED for item in arch))

        # 2) Merged (CANCELLED with state_reason=MERGED)
        pid2 = "112233445566"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="待合并专项", project_id=pid2, now=NOW))
        memory.add(self.state, pid2, "合并前遗留事实", "fact", "lead", now=NOW + 1)
        rec2, _ = project_end.end(self.state, pid2, projects.CANCELLED, projects.MERGED)
        self.assertEqual(rec2["state"], projects.CANCELLED)
        self.assertEqual(memory.effective_count(self.state, projects.read_record(self.state, pid2)), 0)
        arch2 = memory.archived(self.state, pid2)
        self.assertEqual(len(arch2), 1)
        self.assertEqual(arch2[0].get("archive_reason"), project_end.MERGED)

        # 3) Illegal transition raises ValueError and does not archive.
        pid3 = "665544332211"
        projects.create(self.state, projects.new_record(chat_id=CHAT, name="活跃专项", project_id=pid3, now=NOW))
        memory.add(self.state, pid3, "不应被归档", "fact", "lead", now=NOW + 1)
        with self.assertRaises(ValueError):
            project_end.end(self.state, pid3, "paused", "bad")
        self.assertEqual(memory.effective_count(self.state, projects.read_record(self.state, pid3)), 1)

    def test_archive_failure_is_best_effort_and_never_blocks_end(self):
        self.seed_memories(2)
        logs = []
        with mock.patch.object(memory, "archive_on_end", side_effect=OSError("disk full")) as archive_mock:
            record, retired = project_end.end(self.state, PID, projects.DONE, "收尾成功", log=logs.append)
        self.assertEqual((record["state"], retired), (projects.DONE, []))
        self.assertEqual(self.reload()["state"], projects.DONE)
        archive_mock.assert_called_once_with(self.state, PID, reason=project_end.DONE)
        self.assertTrue(any("memory not archived" in line and "OSError" in line for line in logs))
        # Original memories remain intact when archiving failed.
        self.assertEqual(memory.effective_count(self.state, self.reload()), 2)

    def test_project_finish_tool_archives_memory_end_to_end(self):
        self.seed_memories(3)
        write_job(self.state, "lead-fin", topic_id=LEAD, chat_id=CHAT, status="running")
        env = SimpleNamespace(state_dir=self.state, runtime=SimpleNamespace(log=lambda _: None), topics=None)
        req = SimpleNamespace(args={"summary": "全部验收通过"}, job_key="lead-fin", lead_project=PID)
        res = project_tools.project_finish(env, req)
        self.assertTrue(res["ok"], res)
        self.assertEqual(self.reload()["state"], projects.DONE)
        self.assertEqual(memory.effective_count(self.state, self.reload()), 0)
        self.assertEqual(len(memory.archived(self.state, PID)), 3)

    def test_reopen_after_end_is_compatible_and_supports_restore(self):
        rule, _ = memory.add(self.state, PID, "保留重开后的核心约束", "constraint", "owner",
                             now=NOW, origin={"message_id": "om_keep"})
        memory.set_style(self.state, PID, "汇报风格：report=each_thread；detail=全", now=NOW + 1)
        project_end.end(self.state, PID, projects.DONE, "一期收尾")
        self.assertEqual(memory.effective_count(self.state, self.reload()), 0)

        # Owner speaks -> project reopens cleanly without error.
        with mock.patch("covey.app.project_loop.time.time", return_value=NOW + 120):
            project_loop.owner_turn(self.state, LEAD, CHAT, "om_reopen")
        reopened = self.reload()
        self.assertEqual(reopened["state"], projects.ACTIVE)
        pack = project_lead.state_pack(self.state, reopened, "lead-2", full=True, receipts=[])
        self.assertIn("重开：这个专项收过尾（一期收尾）", pack)
        self.assertNotIn("记忆水位提醒", pack)

        # New memories can be added after reopen, and archived entries can be restored cleanly.
        memory.add(self.state, PID, "二期新增要求", "decision", "owner", now=NOW + 130)
        restored = memory.restore_archived(self.state, PID, now=NOW + 140)
        self.assertEqual(restored, 1)
        live = {row["id"]: row for row in memory.live(self.state, self.reload(), style=False)}
        self.assertIn(rule["id"], live)
        self.assertEqual(live[rule["id"]]["origin"]["message_id"], "om_keep")
        self.assertEqual(len(live), 2)
        self.assertEqual(memory.restore_archived(self.state, PID, now=NOW + 150), 0)


class WaterlineReminderTest(Case):
    def test_waterline_notice_at_state_pack_tail_with_bucket_dedup(self):
        # At 60 entries -> no reminder.
        self.seed_memories(60, start=0)
        d0 = PromptDelta()
        pack60 = project_lead.state_pack(self.state, self.reload(), "lead-0", full=True, receipts=[], delta=d0)
        self.assertNotIn("记忆水位提醒", pack60)
        self.assertIn("memory_waterline", d0.current)

        # At 61 entries -> 60+ reminder appended at the tail (after inbox_block).
        self.seed_memories(1, start=60)
        d1 = PromptDelta(d0.current)
        pack61 = project_lead.state_pack(self.state, self.reload(), "lead-1", full=False, receipts=[], delta=d1)
        self.assertIn("记忆水位提醒", pack61)
        self.assertIn("60+", pack61)
        self.assertIn("project_memory_revise", pack61)
        self.assertGreater(pack61.index("记忆水位提醒"), pack61.index("自上次唤醒以来的收件箱"))

        # Same 60+ bucket (65 entries) on resumed turn -> deduped via include("memory_waterline", bucket).
        self.seed_memories(4, start=61)
        d2 = PromptDelta(d1.current)
        pack65 = project_lead.state_pack(self.state, self.reload(), "lead-2", full=False, receipts=[], delta=d2)
        self.assertNotIn("记忆水位提醒", pack65)
        self.assertEqual(d2.current["memory_waterline"], d1.current["memory_waterline"])

        # Cross into 80+ bucket -> reminded once.
        self.seed_memories(15, start=65)
        d3 = PromptDelta(d2.current)
        pack80 = project_lead.state_pack(self.state, self.reload(), "lead-3", full=False, receipts=[], delta=d3)
        self.assertIn("记忆水位提醒", pack80)
        self.assertIn("80+", pack80)

        # Same 80+ bucket (85 entries) -> deduped again.
        self.seed_memories(5, start=80)
        d4 = PromptDelta(d3.current)
        pack85 = project_lead.state_pack(self.state, self.reload(), "lead-4", full=False, receipts=[], delta=d4)
        self.assertNotIn("记忆水位提醒", pack85)

        # Cross into 100+ bucket -> reminded once.
        self.seed_memories(15, start=85)
        d5 = PromptDelta(d4.current)
        pack100 = project_lead.state_pack(self.state, self.reload(), "lead-5", full=False, receipts=[], delta=d5)
        self.assertIn("记忆水位提醒", pack100)
        self.assertIn("100+", pack100)

        # Non-active (paused) project with >60 entries -> no reminder.
        projects.update(self.state, PID, lambda r: r.update(state=projects.PAUSED, state_reason="主人停止"))
        pack_paused = project_lead.state_pack(self.state, self.reload(), "lead-6", full=True, receipts=[])
        self.assertNotIn("记忆水位提醒", pack_paused)

    def test_lead_rules_static_prefix_unchanged_and_w1a_prev_failed_intact(self):
        rules_empty = project_lead.lead_rules(state_dir=self.state)
        resume_empty = project_lead.lead_resume_rules(state_dir=self.state)

        self.seed_memories(65, start=0)
        rules_over = project_lead.lead_rules(state_dir=self.state)
        resume_over = project_lead.lead_resume_rules(state_dir=self.state)

        # Static prefix must remain byte-for-byte identical regardless of memory count.
        self.assertEqual(rules_empty, rules_over)
        self.assertEqual(resume_empty, resume_over)
        self.assertNotIn("记忆水位提醒", rules_over)
        self.assertNotIn("记忆水位提醒", resume_over)

        # W1-A prev_failed rebuild & full=True lead_turn behavior stay intact while tail reminder fires.
        write_job(
            self.state, "om_fail", topic_id=LEAD, chat_id=CHAT, job_id=10,
            status="failed", model="gemini-4-neon", session_id="sid-old",
            bare_400_exhausted=True, lead_pack={"goal": "old-digest"},
            timings={"execution_finished": NOW + 100},
        )
        code, reason = project_lead.rebuild(self.state, LEAD, "om_next-11", "gemini-4-neon", now=NOW + 120, session_id="sid-old")
        self.assertEqual(code, "prev_failed")
        self.assertIn("bare_400_exhausted", reason)

        ctx = BridgeContext(
            profile=None, workspace_name="ws", default_workdir=self.state, workdir=self.state,
            state_dir=self.state, history_path=self.state / "topics" / LEAD / "history.jsonl",
            session_path=self.state / "topics" / LEAD / "agy_session_id", sessions_dir=self.state,
            model="gemini-4-neon", effort="", timeout=0, backend_cmd="agy", skip_permissions=True,
            options={}, topic_id=LEAD,
        )
        job = SimpleNamespace(kind="chat", message_id="om_next", job_id=11, topic_id=LEAD, chat_id=CHAT, model="gemini-4-neon")
        _, message = project_lead.lead_turn(ctx, job, "继续推进", "sid-old", lambda _: None, Path("."), now=NOW + 120)
        self.assertTrue(message.startswith(rules_over))
        self.assertIn("记忆水位提醒", message)
        self.assertIn("60+", message)


if __name__ == "__main__":
    unittest.main()
