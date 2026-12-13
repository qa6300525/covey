"""Unit tests for T152 Phase 1 (Feishu origin note, notification preview & web deep link) and Phase 2
(48h cold-topic auto-folding, member context checklist/goal focus, project_goal lock, and project_branch with seed_from)."""
from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support import enter_context
from support.records import state_dir, write_job, write_topic
from test_project_lead import CHAT, LEAD, NOW, PID, ToolsCase

from covey.app import project_context, project_facts, project_lead, project_tools
from covey.cards import answer_card, project_card, question_cards, relay_card
from covey.core import board_read, butler_tool_specs, project_checklist, project_memory, projects, topic_gist, web_sync
from covey.core.butler_requests import Request
from covey.core.state import write_json


class Phase1OriginAndDeepLinkTests(unittest.TestCase):
    def setUp(self):
        self.state = state_dir(self)
        cfg_path = self.state / "web_cfg.json"
        write_json(cfg_path, {"page_url": "https://web.example.test/workbench/"})
        clean = {k: v for k, v in os.environ.items() if not k.startswith(("COVEY_", "LARK_BRIDGE_"))}
        enter_context(self, mock.patch.dict(os.environ, {
            **clean,
            projects.ENV: "1",
            web_sync.ENV: "1",
            web_sync.CONFIG_ENV: str(cfg_path),
        }, clear=True))
        projects.create(
            self.state,
            projects.new_record(chat_id=CHAT, name="评测集迭代", goal="构建高质量评测集", project_id=PID, now=NOW),
        )
        self.member_tid = "11" * 16
        write_topic(
            self.state,
            topic_id=self.member_tid,
            chat_id=CHAT,
            harness_id="claude",
            topic_number=46,
            workspace_name="covey",
            origin={"title": "最开始的旧标题"},
            project=projects.project_field(PID, projects.MEMBER),
        )
        projects.add_member(self.state, PID, self.member_tid)
        topic_gist.save(
            self.state,
            self.member_tid,
            {"essence": "清洗并抽检线上漏召回坏例", "goal": "产出 v2 评测子集", "involves": "eval", "changed": "第一次"},
            job="5",
            now=NOW,
        )

        self.plain_tid = "22" * 16
        write_topic(
            self.state,
            topic_id=self.plain_tid,
            chat_id=CHAT,
            harness_id="codex",
            topic_number=52,
            workspace_name="covey",
            origin={"title": "排查慢查询"},
        )

    def test_topic_url_builds_project_graph_or_topic_deep_link(self):
        self.assertEqual(
            web_sync.topic_url(self.member_tid, project_id=PID),
            f"https://web.example.test/workbench/projects/{PID}/graph?sel={self.member_tid}",
        )
        self.assertEqual(
            web_sync.topic_url(self.plain_tid),
            f"https://web.example.test/workbench/topics/{self.plain_tid}",
        )
        with mock.patch.dict(os.environ, {web_sync.ENV: "0"}):
            self.assertEqual(web_sync.topic_url(self.member_tid, project_id=PID), "")

    def test_topic_origin_and_speaker_prefer_project_and_essence(self):
        orig = board_read.topic_origin(self.state, self.member_tid)
        self.assertEqual(orig["project_id"], PID)
        self.assertEqual(orig["scope"], "评测集迭代")
        self.assertEqual(orig["essence"], "清洗并抽检线上漏召回坏例")
        self.assertIn(f"/projects/{PID}/graph?sel={self.member_tid}", orig["web_url"])

        who = board_read.speaker_of(self.state, self.member_tid, CHAT)
        self.assertIn("T46", who)
        self.assertIn("评测集迭代 › 清洗并抽检线上漏召回坏例", who)

        plain_orig = board_read.topic_origin(self.state, self.plain_tid)
        self.assertEqual(plain_orig["scope"], "covey")
        self.assertIn(f"/topics/{self.plain_tid}", plain_orig["web_url"])
        self.assertIn(f"[打开 Covey ↗]({plain_orig['web_url']})", answer_card.origin_note(plain_orig)["content"])

    def test_question_and_relay_cards_carry_scoped_summary_and_origin_note(self):
        orig = board_read.topic_origin(self.state, self.member_tid)
        meta = answer_card.ask_block(
            "",
            who=board_read.speaker_of(self.state, self.member_tid, CHAT),
            doing="member",
            url="https://applink.feishu.cn/client/chat/open?openChatId=oc_x",
            scope=orig["scope"],
            project_id=orig["project_id"],
            web_url=orig["web_url"],
            web_label=orig["web_label"],
        )
        qcard = question_cards.mirror_card(
            {
                "token": "tok123",
                "topic_id": self.member_tid,
                "chat_id": CHAT,
                "status": "pending",
                "blocking": True,
                "questions": [{"id": "q1", "header": "抽样比例", "question": "坏例抽样按 10% 还是 20%？", "options": [{"label": "10%（推荐）"}, {"label": "20%"}]}],
            },
            topic="T46",
            ask=meta,
        )
        self.assertTrue(qcard["config"]["summary"]["content"].startswith("评测集迭代 › T46 "))
        self.assertIn("评测集迭代 › 清洗并抽检线上漏召回坏例", json.dumps(qcard["body"]["elements"][0], ensure_ascii=False))
        elem_ids = [e.get("element_id") for e in qcard["body"]["elements"]]
        self.assertIn(answer_card.ORIGIN_ID, elem_ids)
        origin_el = qcard["body"]["elements"][elem_ids.index(answer_card.ORIGIN_ID)]
        self.assertIn(f"[{orig['web_label']}]({orig['web_url']})", origin_el["content"])

        rcard, _ = relay_card.relay_card(relay_card.DONE, "T46", text="已完成清洗。", ask=meta)
        self.assertIn("评测集迭代", rcard["config"]["summary"]["content"])
        r_ids = [e.get("element_id") for e in rcard["body"]["elements"]]
        self.assertIn(answer_card.ORIGIN_ID, r_ids)


class Phase2DynamicProjectFoldAndBranchTests(ToolsCase):
    def setUp(self):
        super().setUp()
        enter_context(self, mock.patch.dict(os.environ, {
            projects.ENV: "1",
            projects.MEMORY_ENV: "1",
            "COVEY_COLLAB": "1",
        }))
        self.chat = CHAT
        self.lead_tid = LEAD

    def _add_member(self, tid: str, num: int, title: str, *, status: str, updated_at: float) -> None:
        write_topic(
            self.state,
            {"topic_id": tid},
            topic_id=tid,
            chat_id=self.chat,
            harness_id="claude",
            topic_number=num,
            workspace_name="covey",
            workdir=str(self.work),
            origin={"title": title},
            project=projects.project_field(PID, projects.MEMBER),
        )
        projects.add_member(self.state, PID, tid)
        write_job(
            self.state,
            f"job-{num}",
            topic_id=tid,
            chat_id=self.chat,
            job_id=num,
            status=status,
            final_text=f"{title} 结论",
            timings={"execution_finished": updated_at},
        )

    def test_cold_idle_topics_auto_fold_unless_bound_to_unmet_checklist(self):
        hot_tid = "a1" * 16
        cold_tid = "b2" * 16
        pinned_tid = "c3" * 16
        self._add_member(hot_tid, 11, "刚跑完的热话题", status="done", updated_at=NOW - 3600)
        self._add_member(cold_tid, 12, "三天前失败搁置的旧话题", status="failed", updated_at=NOW - 72 * 3600)
        self._add_member(pinned_tid, 13, "三天前做完但挂在未完成检查表的话题", status="done", updated_at=NOW - 72 * 3600)

        def _set_cl(rec):
            project_checklist.apply(
                rec,
                [{"title": "核验基线", "criterion": "对比新旧基线一致", "topic": pinned_tid, "state": "open"}],
                now=NOW,
            )

        projects.update(self.state, PID, _set_cl)
        rec = projects.read_record(self.state, PID)

        view = project_facts.facts(self.state, rec, NOW)
        by_label = {m.label: m for m in view.members}
        self.assertFalse(by_label["T11"].cold)
        self.assertTrue(by_label["T12"].cold)
        self.assertFalse(by_label["T13"].cold)

        built = project_card.project_card(view)
        raw_card = json.dumps(built, ensure_ascii=False)
        self.assertIn("已收起 1 个", raw_card)

        with mock.patch("covey.app.project_lead.time.time", return_value=NOW):
            pack = project_lead.state_pack(self.state, rec, "lead-job-1", full=True, receipts=[])
        self.assertIn("已自动收起 1 个闲置超 48 小时且不在未完检查表上的话题：T12", pack)
        self.assertIn("T11 · 刚跑完的热话题", pack)
        self.assertIn("T13 · 三天前做完但挂在未完成检查表的话题", pack)

    def test_member_topic_context_receives_lead_goal_and_own_checklist_items(self):
        mem_tid = "d4" * 16
        self._add_member(mem_tid, 21, "实现评测加载器", status="running", updated_at=NOW)

        def _setup(rec):
            rec["lead_goal"] = "周五前完成 v2 评测加载器与回归对账"
            project_checklist.apply(
                rec,
                [
                    {"title": "加载器实现", "criterion": "支持 parquet 分片读取", "topic": mem_tid, "state": "open"},
                    {"title": "无关条目", "criterion": "另一话题做的事", "topic": "", "state": "open"},
                ],
                now=NOW,
            )

        projects.update(self.state, PID, _setup)
        ctx = SimpleNamespace(
            state_dir=self.state,
            topic_id=mem_tid,
            history_path=self.state / "topics" / mem_tid / "history.jsonl",
        )
        block = project_context.block(ctx, SimpleNamespace(topic_id=mem_tid, job_id=1), resumed=False)
        self.assertIn("专项当前目标：周五前完成 v2 评测加载器与回归对账", block)
        self.assertIn("加载器实现", block)
        self.assertNotIn("无关条目", block)

    def test_project_goal_locks_after_initial_write_until_owner_speaks_or_evidence_given(self):
        env = self.env
        write_job(self.state, "lead-j1", topic_id=self.lead_tid, chat_id=self.chat, job_id=1, status="running")
        with mock.patch("covey.app.project_tools.time.time", return_value=NOW):
            first = project_tools.project_goal(
                env,
                Request(id="r1", tool="project_goal", args={"text": "第一阶段：完成评测集清洗"}, job_key="lead-j1", created_at=NOW),
            )
        self.assertTrue(first["ok"], first)

        # Second unsolicited rewrite by lead without owner message or evidence is refused
        write_job(self.state, "lead-j2", topic_id=self.lead_tid, chat_id=self.chat, job_id=2, status="running")
        refused = project_tools.project_goal(
            env,
            Request(id="r2", tool="project_goal", args={"text": "擅自扩大范围做训练"}, job_key="lead-j2", created_at=NOW + 10),
        )
        self.assertFalse(refused["ok"], refused)
        self.assertIn("目标已锁定", refused["text"])
        self.assertIn("project_branch", refused["text"])

        # Owner speaks in the lead topic -> goal update with msg: evidence succeeds
        write_job(
            self.state,
            "om_owner_new",
            topic_id=self.lead_tid,
            chat_id=self.chat,
            job_id=3,
            message_id="om_owner_new",
            status="done",
            user_text="第二阶段把线上回放对账也加进来",
            timings={"execution_finished": NOW + 20},
        )
        write_job(self.state, "lead-j4", topic_id=self.lead_tid, chat_id=self.chat, job_id=4, status="running")
        second = project_tools.project_goal(
            env,
            Request(
                id="r3",
                tool="project_goal",
                args={"text": "第二阶段：完成评测集清洗与线上回放对账", "evidence": "msg:om_owner_new"},
                job_key="lead-j4",
                created_at=NOW + 30,
            ),
        )
        self.assertTrue(second["ok"], second)
        lead_goal = projects.read_record(self.state, PID)["lead_goal"]
        self.assertEqual(lead_goal["text"] if isinstance(lead_goal, dict) else lead_goal, "第二阶段：完成评测集清洗与线上回放对账")

    def test_project_goal_ask_evidence_authorizes_owner_answer_and_rejects_unauthorized(self):
        from covey.core.state import write_json

        env = self.env
        write_job(self.state, "lead-a1", topic_id=self.lead_tid, chat_id=self.chat, job_id=10, status="running")
        with mock.patch("covey.app.project_tools.time.time", return_value=NOW):
            first = project_tools.project_goal(
                env,
                Request(id="ra1", tool="project_goal", args={"text": "原目标：完成清洗"}, job_key="lead-a1", created_at=NOW),
            )
        self.assertTrue(first["ok"], first)

        qdir = self.state / "questions"
        qdir.mkdir(parents=True, exist_ok=True)
        # 1) 未回答的问题不能授权
        write_json(qdir / "q_open.json", {"topic_id": self.lead_tid, "status": "open", "created_at": NOW + 5})
        # 2) 早于锁定时间的回答不能授权
        write_json(qdir / "q_old.json", {"topic_id": self.lead_tid, "status": "answered", "answered_at": NOW - 5,
                                         "answer_by": {"party": "owner"}})
        # 3) 跨专项话题的问题不能授权
        write_json(qdir / "q_other.json", {"topic_id": "99" * 16, "status": "answered", "answered_at": NOW + 15,
                                           "answer_by": {"party": "owner"}})
        # 4) 负责人代答（triage answered 或 party=lead）不能授权
        write_json(qdir / "q_lead.json", {"topic_id": self.lead_tid, "status": "answered", "answered_at": NOW + 15,
                                          "answer_by": {"party": "lead"}})
        write_json(qdir / "q_triage.json", {"topic_id": self.lead_tid, "status": "answered", "answered_at": NOW + 15,
                                            "triage": {"state": "answered_by_lead"}})
        # 5) 合法的主人回答可授权更新专项目标
        write_json(qdir / "q_ok.json", {"topic_id": self.lead_tid, "status": "answered", "answered_at": NOW + 20,
                                        "answer_by": {"party": "owner"}})

        write_job(self.state, "lead-a2", topic_id=self.lead_tid, chat_id=self.chat, job_id=11, status="running")
        for bad in ("ask:q_missing", "ask:q_open", "ask:q_old", "ask:q_other", "ask:q_lead", "ask:q_triage"):
            with self.subTest(evidence=bad):
                res = project_tools.project_goal(
                    env,
                    Request(id="ra_bad", tool="project_goal", args={"text": "非法修改目标", "evidence": bad},
                            job_key="lead-a2", created_at=NOW + 25),
                )
                self.assertFalse(res["ok"], res)
                self.assertIn("目标已锁定", res["text"])
        self.assertEqual(projects.read_record(self.state, PID)["lead_goal"]["text"], "原目标：完成清洗")

        ok = project_tools.project_goal(
            env,
            Request(id="ra_ok", tool="project_goal", args={"text": "新目标：清洗并回归对账", "evidence": "ask:q_ok"},
                    job_key="lead-a2", created_at=NOW + 30),
        )
        self.assertTrue(ok["ok"], ok)
        rec = projects.read_record(self.state, PID)
        self.assertEqual(rec["lead_goal"]["text"], "新目标：清洗并回归对账")
        self.assertEqual(rec["goal_history"][-1]["text"], "原目标：完成清洗")

    def test_project_branch_splits_out_new_project_and_seeds_long_term_rule_memories(self):
        move_tid = "e5" * 16
        stay_tid = "f6" * 16
        self._add_member(stay_tid, 31, "留在原专项的话题", status="running", updated_at=NOW)
        self._add_member(move_tid, 32, "派生出去的新话题", status="done", updated_at=NOW)

        rule_entry, _ = project_memory.add(self.state, PID, "所有评测脚本禁止直接连线上写库", "constraint", "owner", now=NOW)
        fact_entry, _ = project_memory.add(self.state, PID, "原专项临时表名 tmp_eval_v1", "fact", "lead", now=NOW)
        lead_dec, _ = project_memory.add(self.state, PID, "原专项先跑第一批样本", "decision", "lead", now=NOW)
        redacted_rule, _ = project_memory.add(
            self.state, PID, "脱敏规则条目", "constraint", "owner", redacted=True, now=NOW
        )

        env = self.env
        write_job(self.state, "lead-branch", topic_id=self.lead_tid, chat_id=self.chat, job_id=5, status="running")
        branched = project_tools.project_branch(
            env,
            Request(
                id="req-branch-1",
                tool="project_branch",
                args={
                    "request_id": "branch-rl-1",
                    "title": "RL注入专项",
                    "goal": "独立推进 RL 注入管线与回归评测",
                    "topics": ["T32"],
                    "why": "RL 注入属于独立新目标，从评测集专项分芽出去",
                },
                job_key="lead-branch",
                created_at=NOW + 5,
            ),
        )
        self.assertTrue(branched["ok"], branched)
        new_pid = branched["data"]["project_id"]
        self.assertNotEqual(new_pid, PID)
        self.assertEqual(branched["data"]["seeded"], 2)

        # Moved topic now belongs to new_pid; stay_tid remains in PID
        self.assertEqual(projects.topic_project(self.state, move_tid).id, new_pid)
        self.assertEqual(projects.topic_project(self.state, stay_tid).id, PID)

        # Long-term owner rule memories were seeded (preserving redacted flag); lead's temporary fact & decision were not
        new_rec = projects.read_record(self.state, new_pid)
        seeded = project_memory.live(self.state, new_rec, style=False)
        by_text = {m["text"]: m for m in seeded}
        self.assertIn("所有评测脚本禁止直接连线上写库", by_text)
        self.assertFalse(by_text["所有评测脚本禁止直接连线上写库"].get("redacted"))
        self.assertIn("脱敏规则条目", by_text)
        self.assertTrue(by_text["脱敏规则条目"].get("redacted"))
        self.assertNotIn("原专项临时表名 tmp_eval_v1", by_text)
        self.assertNotIn("原专项先跑第一批样本", by_text)

        # Glossary check on project_branch tool schema
        from test_glossary import RETIRED, strings
        branch_spec = [t for t in butler_tool_specs.lead_tools() if t["name"] == "project_branch"]
        self.assertEqual([s for s in strings(branch_spec) if RETIRED.search(s)], [])

    def test_project_topic_add_and_send_require_owner_authorization_and_respect_never_auto(self) -> None:
        from covey.core import project_proposals
        from test_glossary import RETIRED, strings

        specs = [t for t in butler_tool_specs.lead_tools() if t["name"] in ("project_topic_add", "project_topic_send")]
        self.assertEqual(len(specs), 2)
        self.assertEqual([s for s in strings(specs) if RETIRED.search(s)], [])

        t147 = "a" * 32
        t151 = "b" * 32
        t_removed = "c" * 32
        for tid, num, title in ((t147, 147, "改A"), (t151, 151, "改B"), (t_removed, 159, "曾移出")):
            write_topic(
                self.state,
                {"topic_id": tid},
                topic_id=tid,
                chat_id=self.chat,
                harness_id="claude",
                workdir=str(self.ctx.workdir),
                workspace_name="project",
                topic_number=num,
                origin={"title": title},
            )
        project_proposals.change_topic(self.state, t_removed, lambda flags: flags.update(never_auto=True))

        # 1) Autonomous wake-up turn without owner message or evidence -> REFUSED (no silent scope creep)
        write_job(self.state, "lead-wake", topic_id=self.lead_tid, chat_id=self.chat, job_id=11, status="running", message_id="lead-pid-wake")
        denied = project_tools.project_topic_add(
            self.env,
            Request(id="add-denied", tool="project_topic_add", args={"threads": ["T147", "T151"]}, job_key="lead-wake", created_at=NOW + 1),
        )
        self.assertFalse(denied["ok"])
        self.assertIsNone(projects.topic_project(self.state, t147))

        # 2) Wake-up turn that received an owner supplement in interaction-deliveries -> AUTHORIZED!
        deliv_dir = self.state / "interaction-deliveries"
        deliv_dir.mkdir(parents=True, exist_ok=True)
        (deliv_dir / "sup1.json").write_text(
            json.dumps({"job_key": "lead-wake", "message_id": "om_owner_sup", "status": "sent"}), encoding="utf-8"
        )
        added = project_tools.project_topic_add(
            self.env,
            Request(
                id="add-ok",
                tool="project_topic_add",
                args={"threads": ["T147", "T159"], "why": "主人要求收拢在改的话题"},
                job_key="lead-wake",
                created_at=NOW + 2,
            ),
        )
        self.assertTrue(added["ok"], added)
        self.assertEqual(projects.topic_project(self.state, t147).id, PID)
        # Owner-removed topic (never_auto) is still refused
        self.assertIsNone(projects.topic_project(self.state, t_removed))
        self.assertTrue(any("移出过专项" in r for r in added["data"]["refused"]))

        # 3) Direct owner-triggered turn (om_...) or wake-up with msg:<id> evidence can also adopt T151
        write_job(
            self.state,
            "om_owner_ask",
            topic_id=self.lead_tid,
            chat_id=self.chat,
            job_id=12,
            status="done",
            message_id="om_owner_ask",
            created_at=NOW + 3,
            timings={"execution_finished": NOW + 4},
        )
        write_job(self.state, "lead-wake-2", topic_id=self.lead_tid, chat_id=self.chat, job_id=13, status="running", message_id="lead-pid-wake-2")
        added_ev = project_tools.project_topic_add(
            self.env,
            Request(
                id="add-ev",
                tool="project_topic_add",
                args={"threads": ["T151"], "evidence": "msg:om_owner_ask"},
                job_key="lead-wake-2",
                created_at=NOW + 5,
            ),
        )
        self.assertTrue(added_ev["ok"], added_ev)
        self.assertEqual(projects.topic_project(self.state, t151).id, PID)
        rec = projects.read_record(self.state, PID)
        join_by_tid = {j["topic"]: j["by"] for j in rec.get("joins") or ()}
        self.assertEqual(join_by_tid.get(t147), "lead")
        self.assertEqual(join_by_tid.get(t151), "lead")


if __name__ == "__main__":
    unittest.main()
