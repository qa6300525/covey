"""Cross-project topic move (app/project_members.py move_topic & app/web_ops.py project_move):
atomic switch under topic_lock without setting never_auto, bidirectional joins/receipts, checklist warnings,
triage held-question escalation & isolation, lane sync, tidy non-pullback, pinned/ended/lead/butler/proxy guards."""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.app import (  # noqa: E402
    lane_routing,
    project_facts,
    project_lead,
    project_loop,
    project_members,
    project_sorter,
    project_tools,
    tidy_proposals,
    tidy_realtime,
    triage as triage_flow,
    triage_view,
)
from covey.core import (  # noqa: E402
    project_checklist,
    project_proposals,
    projects,
    triage,
    web_sync,
)
from covey.core.jobs import job_key  # noqa: E402
from covey.core.state import read_object, write_json  # noqa: E402
from covey.core.topics import set_topic_lane, topic_file, topic_lane  # noqa: E402
from support.records import write_job, write_topic  # noqa: E402
from test_project_lead import LEAD, PID  # noqa: E402
from test_web_sync import BUTLER, CHAT, OTHER, TOPIC, Ctx, WebCase  # noqa: E402

DEST_PID = "f6e5d4c3b2a1"
THIRD_PID = "123456abcdef"


class MoveCase(WebCase):
    def setUp(self):
        super().setUp()
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.topic()  # T7「整理账单」
        projects.create(
            self.state,
            projects.new_record(chat_id=CHAT, name="对账报表", goal="目标B", project_id=DEST_PID),
        )
        # Put TOPIC into source project PID (迁移账单).
        write_topic(
            self.state,
            {"topic_id": TOPIC, "title": "整理账单", "topic_number": 7},
            topic_id=TOPIC,
            chat_id=CHAT,
            harness_id="claude",
            project=projects.project_field(PID, projects.MEMBER),
        )
        projects.add_member(self.state, PID, TOPIC)
        self.marked = []
        self.env.tidy = SimpleNamespace(show_joined=lambda topic, pid: self.marked.append((topic, pid)))

    def target(self, state, topic, chat):
        if topic not in (TOPIC, OTHER, LEAD, BUTLER) or chat != CHAT:
            return None
        return self.app, Ctx(topic, state), {}

    def run_move(self, op_id, topic=TOPIC, project=DEST_PID, **payload):
        self.web.op("project_move", len(self.web.outbox) + 1, op_id, topic, project=project, **payload)
        self.sync.inbox_once()
        return self.web.acks[-1]

    def receipts(self, pid):
        return [read_object(path) for path in sorted(project_lead.inbox_dir(self.state, pid).glob("*.json"))]


class MoveTopicCoreTest(MoveCase):
    def test_atomic_move_without_intermediate_or_never_auto(self):
        with mock.patch("covey.core.topics.clear_topic_project") as mocked_clear:
            res = project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
        mocked_clear.assert_not_called()

        found = projects.topic_project(self.state, TOPIC)
        self.assertEqual((found.id, found.role), (DEST_PID, projects.MEMBER))
        self.assertFalse(project_proposals.never_auto(self.state, TOPIC))

        src = projects.read_record(self.state, PID)
        dst = projects.read_record(self.state, DEST_PID)
        self.assertNotIn(TOPIC, src["threads"])
        self.assertIn(TOPIC, dst["threads"])
        self.assertEqual(res.affected_checklist, [])

        # Both projects' 归入记录 capture provenance (even though TOPIC had no prior join row in source).
        src_lines = project_facts.join_lines(self.state, src)
        dst_lines = project_facts.join_lines(self.state, dst)
        self.assertTrue(any("已移去专项「对账报表」" in line for line, _ in src_lines), src_lines)
        self.assertTrue(any("从专项「迁移账单」移来" in line for line, _ in dst_lines), dst_lines)

        # Both leads receive receipts with clear provenance.
        [src_rcpt] = self.receipts(PID)
        [dst_rcpt] = self.receipts(DEST_PID)
        self.assertEqual((src_rcpt["kind"], src_rcpt["thread"]), (project_members.LEFT, TOPIC))
        self.assertIn("对账报表", src_rcpt["text"])
        self.assertNotIn("checklist_affected", src_rcpt)
        self.assertEqual((dst_rcpt["kind"], dst_rcpt["thread"]), (project_members.JOINED, TOPIC))
        self.assertIn("迁移账单", dst_rcpt["text"])

    def test_folded_dest_reopens_and_pinned_source_stays_pinned_and_unfolded(self):
        projects.set_pin(self.state, PID, True, now=100.0)
        projects.update(self.state, DEST_PID, lambda r: r.update(state=projects.PAUSED, state_reason=projects.IDLE))
        self.assertTrue(projects.folded(projects.read_record(self.state, DEST_PID)))

        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")

        src = projects.read_record(self.state, PID)
        dst = projects.read_record(self.state, DEST_PID)
        self.assertTrue(projects.is_pinned(src))
        self.assertEqual(src["state"], projects.ACTIVE)
        self.assertEqual(dst["state"], projects.ACTIVE)
        self.assertFalse(projects.folded(dst))

    def test_unmet_checklist_items_flagged_and_still_gate_finish(self):
        def add_items(rec):
            project_checklist.apply(
                rec,
                [
                    {"title": "数据迁移脚本", "criterion": "完成数据迁移并自测通过", "topic": TOPIC, "state": "open"},
                    {"title": "旧版调研", "criterion": "已完成调研", "topic": TOPIC, "state": "done", "evidence": "commit abc"},
                ],
                titled=True,
            )

        projects.update(self.state, PID, add_items)
        res = project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")

        self.assertEqual([it["id"] for it in res.affected_checklist], ["c1"])
        [src_rcpt] = self.receipts(PID)
        self.assertEqual(src_rcpt.get("checklist_affected"), ["c1"])
        self.assertIn("c1「数据迁移脚本」", src_rcpt["text"])

        # Under topic_first, a left receipt with checklist_affected still wakes source lead.
        src = projects.read_record(self.state, PID)
        self.assertEqual(project_loop.rousing(self.state, src, [src_rcpt]), [src_rcpt])

        # checklist_block warns that TOPIC left the project and c1 is still unmet.
        block = project_lead.checklist_block(self.state, src, project_lead.member_rows(self.state, src))
        self.assertIn("⚠️", block)
        self.assertIn("已不在本专项里", block)
        self.assertIn("c1", block)

        # inbox_block puts checklist_affected receipt in 先看 when COVEY_COLLAB=1.
        with mock.patch.dict(os.environ, {"COVEY_COLLAB": "1"}):
            inbox_text = project_lead.inbox_block(self.state, [src_rcpt], src)
            self.assertIn("先看：", inbox_text)
            why, unmet_ids, _ = project_tools.checklist_gate(self.state, src)
            self.assertIn("c1", unmet_ids)
            self.assertTrue(why)

    def test_lane_sync_across_main_side_and_legacy_projects(self):
        projects.set_lane(self.state, PID, "main")
        set_topic_lane(self.state, TOPIC, "main")
        # Legacy destination without explicit lane (effective_lane == 'side'): must reset stale 'main'.
        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
        self.assertEqual(topic_lane(self.state, TOPIC), "side")
        self.assertEqual(lane_routing.effective_topic_lane(self.state, TOPIC), "side")

        # Move back to explicit main project: lane updates to 'main'.
        project_members.move_topic(self.state, DEST_PID, PID, TOPIC, by="owner")
        self.assertEqual(topic_lane(self.state, TOPIC), "main")
        self.assertEqual(lane_routing.effective_topic_lane(self.state, TOPIC), "main")

        # Move to explicit side project: lane updates to 'side'.
        projects.set_lane(self.state, DEST_PID, "side")
        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
        self.assertEqual(topic_lane(self.state, TOPIC), "side")
        self.assertEqual(lane_routing.effective_topic_lane(self.state, TOPIC), "side")

    def test_held_ends_cleaned_on_source_and_running_turn_reports_to_dest(self):
        projects.update(
            self.state,
            PID,
            lambda r: r.update(
                {
                    project_loop.RETRY_HELD: [
                        {"key": "om_1#1", "topic": TOPIC, "at": 1.0},
                        {"key": "om_2#2", "topic": OTHER, "at": 1.0},
                    ],
                    project_loop.COUNCIL_HELD: [
                        {"key": "om_3#3", "topic": TOPIC, "at": 1.0, "council_id": "c1"},
                    ],
                }
            ),
        )
        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
        src = projects.read_record(self.state, PID)
        self.assertEqual([x["topic"] for x in src.get(project_loop.RETRY_HELD) or ()], [OTHER])
        self.assertNotIn(project_loop.COUNCIL_HELD, src)

        # In-flight turn finishes after move -> tokens & thread_end receipt go to DEST_PID.
        job_rec = write_job(
            self.state,
            job_key("om_run1", 10),
            message_id="om_run1",
            job_id=10,
            chat_id=CHAT,
            topic_id=TOPIC,
            status="done",
            final_text="迁移已完成",
            input_tokens=120,
            output_tokens=30,
        )
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            project_loop.after_runner(lambda *_: None, self.state, job_rec)
        dst = projects.read_record(self.state, DEST_PID)
        self.assertEqual(dst.get("tokens_used"), 150)
        self.assertTrue(any(r["kind"] == "thread_end" and r["thread"] == TOPIC for r in self.receipts(DEST_PID)))
        self.assertFalse(any(r["kind"] == "thread_end" and r["thread"] == TOPIC for r in self.receipts(PID)))

    def test_tidy_realtime_sorter_and_open_proposals_do_not_pull_back(self):
        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TIDY": "1"}):
            rt = tidy_realtime.Realtime(self.runtime, self.env, SimpleNamespace(), SimpleNamespace(), SimpleNamespace())
            self.assertEqual(rt.handle(Ctx(TOPIC, self.state), CHAT, TOPIC, "turn", time.time()), "skipped")

            # Sorter parser drops any JOIN targeting a topic already in DEST_PID.
            recs = [projects.read_record(self.state, PID), projects.read_record(self.state, DEST_PID)]
            item = project_sorter.Topic(
                topic=TOPIC, label="T7", title="整理账单", gist={}, owner=[], conclusions=[],
                workspace="ws", project=DEST_PID, days=0.1, turns=1, updated=0.0, last_job=1,
            )
            raw = '{"suggestions":[{"kind":"join","topic":1,"project":1,"confidence":0.99,"why":"回拉"}]}'
            self.assertEqual(project_sorter.parse(raw, recs, [item]), [])

            # An open LEAVE proposal for TOPIC on PID is retired by ProposalCards.follow_project.
            prop = project_proposals.new_proposal(project_proposals.LEAVE, topics=[TOPIC], project=PID, why="旧建议")
            project_proposals.put_proposal(self.state, prop)
            cards = tidy_proposals.ProposalCards(
                self.runtime,
                SimpleNamespace(patch_card=lambda *a, **k: True),
                SimpleNamespace(),
                self.env,
                SimpleNamespace(),
                SimpleNamespace(),
            )
            self.assertEqual(cards.follow_project(Ctx(TOPIC, self.state), prop), 1)
            self.assertEqual(project_proposals.read_proposal(self.state, prop["id"]).get("state"), project_proposals.EXPIRED)


class MoveTriageTest(MoveCase):
    def _write_held_question(self, token="q_move_1", pid=PID, *, answering=0.0):
        qpath = triage_flow.question_path(self.state, token)
        now = time.time()
        write_json(
            qpath,
            {
                "token": token,
                "topic_id": TOPIC,
                "chat_id": CHAT,
                "job_id": 11,
                "job_key": "om_q1#11",
                "status": "pending",
                "blocking": True,
                "display_pending": True,
                "questions": [{"id": "q1", "question": "选哪个？", "options": [{"label": "A"}, {"label": "B"}]}],
                "triage": {
                    "state": triage.HELD,
                    "at": now - 5,
                    "deadline": now + 175,
                    "project": pid,
                    "receipt": True,
                    **({"answering": answering} if answering else {}),
                },
            },
        )
        return qpath

    def test_web_project_move_escalates_source_held_question_and_isolates_dest(self):
        qpath = self._write_held_question()
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            with mock.patch.object(triage_flow, "show", return_value=True) as mocked_show:
                ack = self.run_move("op-m-triage", from_project=PID)
            self.assertEqual(ack["state"], "done", ack)
            self.assertIn("原专项分流中的问题已转给你处理", ack["message"])
            mocked_show.assert_called_once()
            saved = read_object(qpath)
            self.assertEqual(triage.state(saved), triage.ESCALATED)
            self.assertIn("迁移账单", triage.of(saved).get("why", ""))
            self.assertIn("对账报表", triage.of(saved).get("why", ""))

    def test_triage_sweep_and_pack_block_isolate_moved_topic_question(self):
        qpath = self._write_held_question(token="q_move_2", pid=PID)
        # Move directly via core move_topic (without web_ops calling escalate_moved) to test defense-in-depth.
        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            # Dest project's pack_block must NOT show a question held for source PID.
            dst = projects.read_record(self.state, DEST_PID)
            self.assertEqual(triage_view.pack_block(self.state, dst), "")

            # Dest lead calling triage.answer must be refused.
            with self.assertRaises(ValueError):
                triage_flow.answer(self.env, self.app, Ctx(TOPIC, self.state), CHAT, dst, {"q1": "A"}, "ev1")

            # Sweep detects topic left held_pid and escalates immediately.
            with mock.patch.object(triage_flow, "show", return_value=True):
                triage_flow.sweep(self.env, now=time.time())
            self.assertEqual(triage.state(read_object(qpath)), triage.ESCALATED)

    def test_owner_pending_question_stays_with_owner(self):
        qpath = triage_flow.question_path(self.state, "q_owner_1")
        write_json(
            qpath,
            {
                "token": "q_owner_1",
                "topic_id": TOPIC,
                "chat_id": CHAT,
                "job_id": 12,
                "job_key": "om_q2#12",
                "status": "pending",
                "blocking": True,
                "display_pending": False,
                "questions": [{"id": "q1", "question": "确认？", "options": [{"label": "是"}]}],
            },
        )
        ack = self.run_move("op-m-ownerq", from_project=PID)
        self.assertEqual(ack["state"], "done", ack)
        saved = read_object(qpath)
        self.assertEqual(saved["status"], "pending")
        self.assertFalse(saved["display_pending"])


class WebProjectMoveTest(MoveCase):
    def test_web_move_happy_path_with_checklist_and_card_mark(self):
        projects.update(
            self.state,
            PID,
            lambda rec: project_checklist.apply(
                rec,
                [{"title": "交付项", "criterion": "完成交付", "topic": TOPIC, "state": "open"}],
                titled=True,
            ),
        )
        ack = self.run_move("op-m1", from_project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertIn("已从专项「迁移账单」移到「对账报表」", ack["message"])
        self.assertIn("c1", ack["message"])
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, DEST_PID)
        self.assertEqual(self.marked, [(TOPIC, DEST_PID)])

    def test_same_project_move_is_idempotent(self):
        ack = self.run_move("op-m-same", project=PID, from_project=PID)
        self.assertEqual((ack["state"], ack["message"]), ("done", "这个话题已经在专项「迁移账单」里了"))
        self.assertEqual(self.receipts(PID), [])

    def test_refusals_ended_source_dest_lead_butler_proxy_cas_loose_non_owner(self):
        # Ended destination (DONE / CANCELLED).
        projects.update(self.state, DEST_PID, lambda r: r.update(state=projects.DONE))
        ack = self.run_move("op-mr1")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("已经做完了", ack["message"])
        projects.update(self.state, DEST_PID, lambda r: r.update(state=projects.ACTIVE))
        projects.create(
            self.state,
            projects.new_record(chat_id=CHAT, name="已取消专项", goal="目标C", project_id=THIRD_PID),
        )
        projects.update(self.state, THIRD_PID, lambda r: r.update(state=projects.CANCELLED))
        ack = self.run_move("op-mr2", project=THIRD_PID)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("已经取消了", ack["message"])

        # Ended source (DONE / CANCELLED).
        projects.update(self.state, PID, lambda r: r.update(state=projects.DONE))
        ack = self.run_move("op-mr3")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("来源专项「迁移账单」已经做完了", ack["message"])
        projects.update(self.state, PID, lambda r: r.update(state=projects.ACTIVE))

        # CAS from_project mismatch.
        ack = self.run_move("op-mr4", from_project=THIRD_PID)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("已经不在原专项里了", ack["message"])

        # Lead topic, butler topic, proxy topic, loose topic, unknown/peer topic, non-owner.
        ack = self.run_move("op-mr5", topic=LEAD)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("负责人话题", ack["message"])

        self.butler_topic()
        ack = self.run_move("op-mr6", topic=BUTLER)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("管家的对话", ack["message"])

        ack = self.run_move("op-mr7", topic="e" * 32)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("不认识", ack["message"])

        write_topic(self.state, {"topic_id": OTHER}, topic_id=OTHER, chat_id=CHAT, harness_id="claude")
        ack = self.run_move("op-mr8", topic=OTHER)
        self.assertEqual(ack["state"], "failed")
        self.assertIn("不在任何专项里", ack["message"])

        write_topic(
            self.state,
            {"topic_id": TOPIC},
            topic_id=TOPIC,
            chat_id=CHAT,
            harness_id="claude",
            project=projects.project_field(PID, projects.MEMBER),
            proxy=True,
        )
        ack = self.run_move("op-mr9")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("代答话题", ack["message"])

        self.runtime.access.is_owner = lambda open_id: False
        ack = self.run_move("op-mr10")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("只有主人", ack["message"])

    def test_protocol_registration(self):
        self.assertIn("project_move", web_sync.KINDS)
        self.assertLessEqual(len("project_move"), 16)


if __name__ == "__main__":
    unittest.main()
