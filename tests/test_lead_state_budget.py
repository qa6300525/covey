"""Regression tests for lead/butler state budget folding, user-message protection, full-text paths in handoff
transcripts and recent history, and the raised checklist total cap."""
from __future__ import annotations

import dataclasses
import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import UNSET_OFF, enter_context
from support.butler import switch_on
from support.fake_backends import codex_context
from support.records import state_dir, write_job, write_topic

from covey.app.butler import butler as butler_mod
from covey.app.launch import switch_handoff
from covey.app.project import project_lead
from covey.core import butler, limits, project_checklist, projects, turn_source
from covey.core.history_storage import append_history
from covey.core.state import write_json
from covey.core.topics import topic_file

CHAT = "oc_budget_dm"
PID = "b2c3d4e5f6a1"
LEAD = projects.lead_topic_id(CHAT, PID)
NOW = 1_800_100_000.0


def _topic_id(index: int) -> str:
    return f"{index:032x}"


class RealScaleLeadStateBudgetTest(unittest.TestCase):
    """235-topic, 100-checklist, 50-decision project must fold cleanly and never crowd out user words or inbox."""

    def setUp(self):
        self.state = state_dir(self)
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(
            os.environ,
            {**env, **UNSET_OFF, projects.ENV: "1", turn_source.SWITCH: "1", projects.MEMORY_ENV: "1"},
            clear=True,
        ))
        switch_on(self)
        self.record = projects.create(
            self.state,
            projects.new_record(chat_id=CHAT, name="体验优化专项", goal="持续打磨工作台体验并及时修缺陷",
                                project_id=PID, now=NOW),
        )[0]
        write_topic(self.state, topic_id=LEAD, chat_id=CHAT, harness_id="agy",
                    project=projects.project_field(PID, projects.LEAD))

    def _add_member(self, index: int, title: str, *, status: str = "done", phase: str = "",
                    summary: str = "", artifacts: list[str] | None = None, updated_at: float | None = None,
                    register: bool = False) -> str:
        tid = _topic_id(index)
        write_topic(self.state, {"topic_id": tid}, topic_id=tid, chat_id=CHAT, harness_id="claude",
                    topic_number=1000 + index, origin={"title": title},
                    project=projects.project_field(PID, projects.MEMBER))
        if register:
            projects.add_member(self.state, PID, tid)
        cp_path = ""
        if artifacts:
            cp_file = self.state / "checkpoints" / f"cp-{index}.json"
            write_json(cp_file, {"phase": phase or "收尾", "artifacts": artifacts})
            cp_path = str(cp_file)
        ts = NOW - (500 - index) * 60 if updated_at is None else updated_at
        iso = __import__("datetime").datetime.fromtimestamp(ts, __import__("datetime").timezone.utc).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )
        write_job(
            self.state,
            f"job-{index}",
            topic_id=tid,
            chat_id=CHAT,
            job_id=index,
            status=status,
            phase=phase,
            status_message=phase or summary,
            final_text=summary or f"已完成第 {index} 项优化，提交 abc{index:04x}，部署第 {index} 代，全量单测与烟测均通过。",
            checkpoint_path=cp_path,
            created_at=iso,
            updated_at=iso,
            timings={"execution_finished": ts},
        )
        return tid

    def _seed_real_scale(self) -> dict[str, str]:
        # 235 topics: 229 older ended, 2 linked to unmet checklist/gap, 1 just ended in inbox, 3 live.
        long_summary = (
            "已完成端到端改造与回归验证；提交 45f9940；部署 本机第 188 代并完成线上烟测；"
            "验收 单测 1531 条与真实浏览器截图对比全部通过，无回归问题。"
        )
        sample_artifacts = [
            "/mnt/data/runs/20261210-topic-aaaa/full-verification-report.md",
            "/mnt/data/runs/20261210-topic-aaaa/before-after-comparison.png",
            "/mnt/data/runs/20261210-topic-aaaa/smoke-and-regression-verify.log",
        ]
        all_tids: list[str] = []
        oldest_ended = ""
        newest_ended = ""
        for i in range(1, 230):
            tid = self._add_member(i, f"历史优化话题 {i}", status="done", summary=long_summary,
                                   artifacts=sample_artifacts, updated_at=NOW - (400 - i) * 60)
            all_tids.append(tid)
            if i == 1:
                oldest_ended = tid
            if i == 229:
                newest_ended = tid
        unmet_tid = self._add_member(230, "关联未满足检查项的话题", status="done", summary="已交初稿待核对",
                                     updated_at=NOW - 10_000)
        gap_tid = self._add_member(231, "有协作缺口的话题", status="done", summary="尚有跨线缺口",
                                   updated_at=NOW - 10_000)
        just_ended_tid = self._add_member(232, "刚结束回执点到的话题", status="done", summary="刚做完发回执",
                                          updated_at=NOW - 30)
        running_tid = self._add_member(233, "正在跑的群聊优化", status="running", phase="正在跑回归测试",
                                       updated_at=NOW - 10)
        waiting_tid = self._add_member(234, "等用户拍板的话题", status="waiting_user", phase="等待用户确认方案",
                                       updated_at=NOW - 5)
        running2_tid = self._add_member(235, "正在跑的卡片修复", status="running", phase="合入主干中",
                                        updated_at=NOW - 2)
        all_tids.extend([unmet_tid, gap_tid, just_ended_tid, running_tid, waiting_tid, running2_tid])

        # 100 checklist items: 98 met with long criteria/evidence, 2 unmet.
        checklist_rows = [
            {
                "criterion": f"完成第 {n} 项产品打磨并在双端验证无回归，满足全部验收条款" + "细" * 80,
                "title": f"打磨项{n}",
                "topic": _topic_id(min(n, 229)),
                "state": "done",
                "evidence": f"提交 a{n:06x}，报告 /mnt/data/runs/report-{n}.md，单测与线上截图验收均通过" + "证" * 70,
            }
            for n in range(1, 99)
        ]
        checklist_rows += [
            {"criterion": "补齐群聊发送人实名识别与只读查询", "title": "群聊实名查询", "topic": unmet_tid,
             "state": "open", "gap": "等待核对交付证据"},
            {"criterion": "修掉状态超长吞掉用户原话", "title": "修状态超长", "topic": running_tid,
             "state": "blocked", "gap": "等待回归单测通过"},
        ]
        decisions = [{"id": f"d{n}", "at": NOW - (60 - n) * 60,
                      "text": f"第 {n} 条阶段决定：统一按精简版规范推进并留存验证证据" + "决" * 40}
                     for n in range(1, 51)]

        def change(rec):
            rec["threads"] = all_tids
            project_checklist.apply(rec, checklist_rows, now=NOW - 500)
            rec["decisions"] = decisions
            rec["lead_goal"] = {"text": "持续打磨工作台体验并及时修缺陷", "at": NOW, "job": "lead-0"}
        projects.update(self.state, PID, change)
        project_lead.add_receipt(self.state, PID, "thread_end", "T1232 刚做完：已合入主干", thread=just_ended_tid, at=NOW - 20)
        project_lead.add_receipt(self.state, PID, "collab_gap", "T1231 缺少跨端验收截图", thread=gap_tid, at=NOW - 15)
        return {
            "oldest_ended": oldest_ended,
            "newest_ended": newest_ended,
            "unmet_tid": unmet_tid,
            "gap_tid": gap_tid,
            "just_ended_tid": just_ended_tid,
            "running_tid": running_tid,
            "waiting_tid": waiting_tid,
            "running2_tid": running2_tid,
        }

    def test_real_scale_state_pack_folds_history_and_keeps_live_unmet_and_inbox(self):
        self._seed_real_scale()
        record = projects.read_record(self.state, PID)
        pack = project_lead.state_pack(self.state, record, "lead-99", full=True)
        pack_bytes = len(pack.encode("utf-8"))
        # Previously > 190 KB; with folding must stay compact (< 48 KB).
        self.assertLess(pack_bytes, 48 * 1024, f"folded state_pack too large: {pack_bytes} bytes")
        # Live, inbox-named, unmet-checklist-linked, gap-linked, and newest ended topics must stay visible.
        for label in ("T1235", "T1234", "T1233", "T1232", "T1231", "T1230", "T1229"):
            self.assertIn(label, pack)
        # Very old ended topics are folded away with count and tool query hints.
        self.assertNotIn("历史优化话题 1 ·", pack)
        self.assertIn("topics_list", pack)
        # Unmet checklist items and open collab gaps stay in full; old met items fold with hint.
        self.assertIn("补齐群聊发送人实名识别与只读查询", pack)
        self.assertIn("修掉状态超长吞掉用户原话", pack)
        self.assertIn("T1231 缺少跨端验收截图", pack)
        self.assertNotIn("完成第 1 项产品打磨", pack)
        self.assertIn("project_checklist", pack)
        # Older decisions fold with count and memory_search hint.
        self.assertIn("memory_search", pack)
        # Inbox receipt must remain intact.
        self.assertIn("T1232 刚做完：已合入主干", pack)

    def test_lead_turn_preserves_full_user_prompt_and_transfer_notes_under_safe_budget(self):
        self._seed_real_scale()
        transfer_tail = "第三项收尾要求：确保交接记录和最近对话都能直达全文路径 END_MARKER_999"
        user_prompt = (
            "当前时间：2026-12-10 15:54:00 CST\n\n"
            "用户最新的消息：\n"
            "管家整理的说明：\n"
            + ("请承接插件专项转来的三项工作台与群聊深度修复。\n" * 40)
            + transfer_tail
        )
        ctx = dataclasses.replace(codex_context(self.state, "stream-json"), state_dir=self.state, topic_id=LEAD)
        job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id="main-xfer", job_id=500, kind="chat",
                              user_text=user_prompt, prompt_text=user_prompt)
        logs: list[str] = []
        _, message = project_lead.lead_turn(ctx, job, user_prompt, None, logs.append, Path("/r"))
        total_bytes = len(message.encode("utf-8"))
        # Must stay well below agy CLI's ~191.6 KB truncation cliff.
        self.assertLess(total_bytes, 150 * 1024, f"lead_turn prompt too large: {total_bytes} bytes")
        self.assertIn(transfer_tail, message)
        self.assertIn("T1232 刚做完：已合入主干", message)
        user_offset = len(message[:message.index("用户最新的消息：")].encode("utf-8"))
        self.assertLess(user_offset, 64 * 1024, f"user prompt pushed too far: byte {user_offset}")

    def test_extreme_live_state_trims_only_state_and_logs_trimmed_bytes(self):
        # Even if 90 topics are simultaneously running, budget trimming must cut from state, log bytes, and keep inbox + user prompt intact.
        live_tids = []
        for i in range(1, 91):
            live_tids.append(self._add_member(i, f"同时在跑的重型任务 {i} " + "题" * 20, status="running",
                                              phase="执行阶段 " + "进" * 180,
                                              artifacts=[f"/mnt/data/run-{i}/out-a.md", f"/mnt/data/run-{i}/out-b.png"]))
        projects.update(self.state, PID, lambda rec: rec.update(threads=live_tids))
        project_lead.add_receipt(self.state, PID, "owner_said", "用户急令：必须完整送达 INBOX_KEEP_777", at=NOW)
        record = projects.read_record(self.state, PID)
        logs: list[str] = []
        pack = project_lead.state_pack(
            self.state, record, "lead-100", full=True,
            budget=project_lead.PackBudget(state_bytes=12 * 1024, log=logs.append),
        )
        self.assertIn("INBOX_KEEP_777", pack)
        self.assertIn("裁剪", pack)
        self.assertTrue(any("trimmed" in line and "before=" in line and "after=" in line for line in logs), logs)
        # Foldable part before inbox is bounded; inbox stays complete.
        self.assertLess(len(pack.encode("utf-8")), 16 * 1024)


class ButlerSnapshotBudgetTest(unittest.TestCase):
    """Butler snapshot must enforce a byte budget, preserve waiting items and user words, and log any trimming."""

    def test_large_butler_snapshot_trims_with_log_and_keeps_waiting(self):
        groups = {
            "waiting": {f"w{i}": f"T{i} 关键问题等待用户确认：请选择方案 A 或 B" for i in range(5)},
            "result": {f"r{i}": f"T{100+i} 结果标题 " + "结" * 70 for i in range(15)},
            "running": {f"u{i}": f"T{200+i} 在做任务 " + "跑" * 70 for i in range(15)},
            "opened": {f"o{i}": f"T{300+i} 管家开过的话题 " + "开" * 60 for i in range(30)},
            "projects": {f"p{i}": f"pid{i:04d} · 专项名称 {i} · 收起 · 目标：" + "目" * 180 for i in range(50)},
        }
        logs: list[str] = []
        text = butler_mod.render_snapshot(groups, {}, full=True, at="12-10 16:00", receipts=True,
                                          budget_bytes=8 * 1024, log=logs.append)
        self.assertLessEqual(len(text.encode("utf-8")), 9 * 1024)
        for i in range(5):
            self.assertIn(f"T{i} 关键问题等待用户确认", text)
        self.assertIn("projects_list", text)
        self.assertTrue(any("trimmed" in line and "before=" in line for line in logs), logs)


class TruncatedMessageFullTextPathTest(unittest.TestCase):
    """Long or handoff-summarized messages must carry a readable full-text file path in transcripts and recent history."""

    def setUp(self):
        self.state = state_dir(self)
        self.addCleanup(butler.configure_state, butler.configure_state(self.state))
        env = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {**env, **UNSET_OFF, projects.ENV: "1"}, clear=True))
        switch_on(self)
        self.topic_id = "ab" * 16
        self.topic_dir = self.state / "topics" / self.topic_id
        self.history_path = self.topic_dir / "history.jsonl"
        write_topic(self.state, topic_id=self.topic_id, chat_id=CHAT, harness_id="claude",
                    binding_revision=4, workspace_name="covey", workdir="/tmp/work")
        self.ctx = SimpleNamespace(
            state_dir=self.state,
            topic_id=self.topic_id,
            history_path=self.history_path,
            workdir=Path("/tmp/work"),
            workspace_name="covey",
        )

    def test_legacy_short_shown_history_recovers_full_prompt_path_in_transcript_and_capped(self):
        short_shown = "↪ 专项「插件」负责人 转给管家\n转交说明：" + "简" * 450 + "…"
        full_prompt = (
            "[Bridge 说明] 管家转给你\n\n管家整理的说明：\n"
            + "详细修复条目一二三：" + "全" * 2600 + "TAIL_FULL_TOKEN"
        )
        mid = "main-417aab2127880c9942ee529a5fa11329"
        append_history(self.history_path, "user", short_shown, {"message_id": mid})
        append_history(self.history_path, "assistant", "这一轮没看到原话。", {"job_id": 14688})
        write_job(self.state, mid, topic_id=self.topic_id, chat_id=CHAT, job_id=14682,
                  user_text=short_shown, prompt_text=full_prompt, status="failed")

        topic = json.loads(topic_file(self.state, self.topic_id).read_text(encoding="utf-8"))
        transcript_path, rounds = switch_handoff.write_transcript(self.ctx, topic)
        self.assertEqual(rounds, 1)
        transcript_text = transcript_path.read_text(encoding="utf-8")
        self.assertIn("完整原文见", transcript_text)
        expected_msg = self.topic_dir / "messages" / f"{mid}.md"
        self.assertIn(str(expected_msg), transcript_text)
        self.assertTrue(expected_msg.is_file())
        self.assertIn("TAIL_FULL_TOKEN", expected_msg.read_text(encoding="utf-8"))

        rows = [json.loads(line) for line in self.history_path.read_text(encoding="utf-8").splitlines()]
        capped_rows = switch_handoff.capped(rows, transcript_path=transcript_path, ctx=self.ctx)
        self.assertIn(str(expected_msg), capped_rows[0]["content"])

    def test_long_raw_message_in_recent_history_attaches_full_text_path_with_and_without_transcript(self):
        long_msg = "长需求内容：" + "文" * 2600 + "RAW_END_TOKEN"
        rows = [{"role": "user", "message_id": "om_long1", "content": long_msg}]
        # With switch transcript path.
        tpath = self.topic_dir / "handoff" / "transcript-r4.md"
        with_t = switch_handoff.capped(rows, transcript_path=tpath, ctx=self.ctx)
        self.assertIn(switch_handoff.CUT, with_t[0]["content"])
        self.assertIn(str(tpath), with_t[0]["content"])
        self.assertNotIn("RAW_END_TOKEN", with_t[0]["content"])
        # Without switch transcript path (e.g. prev_failed fresh session): persists full text file and links it.
        without_t = switch_handoff.capped(rows, ctx=self.ctx)
        self.assertIn(switch_handoff.CUT, without_t[0]["content"])
        saved_file = self.topic_dir / "messages" / "om_long1.md"
        self.assertIn(str(saved_file), without_t[0]["content"])
        self.assertTrue(saved_file.is_file())
        self.assertIn("RAW_END_TOKEN", saved_file.read_text(encoding="utf-8"))

    def test_recent_history_caps_total_bytes_on_non_switch_fresh_session(self):
        from covey.app.turns import runs

        for i in range(1, 12):
            append_history(self.history_path, "user", f"第 {i} 轮长消息：" + "详" * 2500 + f"END_{i}",
                           {"message_id": f"om_big_{i}"})
            append_history(self.history_path, "assistant", f"第 {i} 轮长回复：" + "答" * 2500, {"job_id": i})
        ctx = SimpleNamespace(
            state_dir=self.state,
            topic_id=self.topic_id,
            history_path=self.history_path,
            workdir=Path("/tmp/work"),
            workspace_name="covey",
            options={},
            device="",
        )
        job = SimpleNamespace(
            chat_id=CHAT,
            message_id="om_cur",
            prompt_text="本轮最新原话 KEEP_CUR_USER",
            user_text="本轮最新原话 KEEP_CUR_USER",
            history_snapshot=None,
        )
        runner = runs.Runs(
            SimpleNamespace(backend=None),
            runtime=SimpleNamespace(log=lambda *_: None, access=None),
            interaction=None,
            forks=SimpleNamespace(fork_start=lambda c, h: (c, h)),
            switch=SimpleNamespace(switch_handoff=lambda c, h, *a, **k: (h, "")),
            cards=None,
            questions=None,
            compaction=None,
            rewinds=None,
            record_job_state=None,
        )
        _, msg = runner._turn_message(ctx, job, None)
        self.assertLess(len(msg.encode("utf-8")), 22 * 1024)
        self.assertIn("KEEP_CUR_USER", msg)
        self.assertIn(switch_handoff.CUT, msg)
        self.assertIn(str(self.topic_dir / "messages"), msg)


class ChecklistCapTest(unittest.TestCase):
    """Total checklist ceiling is raised from 100 to 300 while keeping open items capped at 20."""

    def test_checklist_allows_past_100_done_items_up_to_300_and_keeps_open_at_20(self):
        self.assertEqual(limits.CHECKLIST_OPEN_MAX, 20)
        self.assertEqual(limits.CHECKLIST_TOTAL_MAX, 300)
        self.assertEqual(project_checklist.MAX_TOTAL, 300)
        record = {"id": PID}
        project_checklist.apply(
            record,
            [{"criterion": f"历史条目 {i}", "title": f"条目{i}", "state": "done", "evidence": f"提交 {i:07x}"}
             for i in range(1, 121)],
            now=NOW,
        )
        self.assertEqual(len(project_checklist.items(record)), 120)
        # 20 open items still allowed, 21st refused.
        project_checklist.apply(
            record,
            [{"criterion": f"进行中 {i}", "title": f"待办{i}"} for i in range(1, 21)],
            now=NOW + 1,
        )
        with self.assertRaisesRegex(ValueError, "没满足的条目最多 20 条"):
            project_checklist.apply(record, [{"criterion": "第 21 条进行中", "title": "超限"}], now=NOW + 2)

    def test_checklist_block_folds_older_met_on_edit_and_compacts_on_large_read(self):
        state = state_dir(self)
        record = {"id": PID}
        project_checklist.apply(
            record,
            [{"criterion": f"历史条款 {i} " + "细" * 60, "title": f"项{i}", "state": "done",
              "evidence": f"提交 {i:07x} " + "证" * 60}
             for i in range(1, 121)]
            + [{"criterion": "当前未满足项", "title": "当前项", "state": "open", "gap": "待核对"}],
            now=NOW,
        )
        edit_view = project_lead.checklist_block(
            state, record, [], detail=True, met_limit=project_lead.MET_CHECKLIST_SHOWN, keep_ids={"c10"}
        )
        self.assertIn("当前未满足项", edit_view)
        self.assertIn("c10", edit_view)
        self.assertIn("历史条款 10 ", edit_view)
        self.assertIn("更早满足或不做了", edit_view)
        self.assertNotIn("历史条款 1 ", edit_view)
        read_view = project_lead.checklist_block(state, record, [], detail=True, compact_met=True)
        self.assertIn("当前未满足项", read_view)
        self.assertIn("「项1」", read_view)
        self.assertIn("「项120」", read_view)
        self.assertLess(len(read_view.encode("utf-8")), 30 * 1024)


if __name__ == "__main__":
    unittest.main()
