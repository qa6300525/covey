"""Cross-project topic move (app/project_members.py move_topic & app/web_ops.py project_move):
atomic switch under topic_lock without setting never_auto, bidirectional joins/receipts, checklist warnings,
triage held-question escalation & isolation, lane sync, tidy non-pullback, pinned/ended/lead/butler/proxy guards."""
from __future__ import annotations

import os
import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.app import (  # noqa: E402
    lane_routing,
    project_end,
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
from covey.core.topics import set_topic_lane, topic_lane  # noqa: E402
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

    def test_race_dest_ended_before_move_refuses_cleanly(self):
        """先收尾、后移动: destination cancelled under its record lock before move acquires it -> move refuses cleanly."""
        end_holding = threading.Event()
        release_end = threading.Event()
        move_result: dict = {}

        def end_dest():
            def also(_rec):
                end_holding.set()
                release_end.wait(2.0)

            project_end.end(self.state, DEST_PID, projects.CANCELLED, "并发取消", also=also)

        t_end = threading.Thread(target=end_dest)
        t_end.start()
        self.assertTrue(end_holding.wait(2.0))

        def do_move():
            try:
                move_result["res"] = project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
            except Exception as exc:  # noqa: BLE001
                move_result["exc"] = exc

        # Pre-lock check sees ACTIVE because end_dest has not committed yet; move blocks on DEST_PID's record lock.
        t_move = threading.Thread(target=do_move)
        t_move.start()
        time.sleep(0.05)
        release_end.set()
        t_end.join(timeout=3.0)
        t_move.join(timeout=3.0)

        self.assertIsInstance(move_result.get("exc"), ValueError)
        self.assertIn("目标专项已经结束了", str(move_result["exc"]))
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, PID)
        self.assertIn(TOPIC, projects.read_record(self.state, PID)["threads"])
        self.assertNotIn(TOPIC, projects.read_record(self.state, DEST_PID)["threads"])
        self.assertEqual(projects.read_record(self.state, DEST_PID)["state"], projects.CANCELLED)

    def test_race_move_before_dest_end_serializes_under_record_lock(self):
        """先移动、后收尾: once move holds DEST_PID's record lock, concurrent project_end must wait until move commits."""
        end_entered = threading.Event()
        events: list[str] = []
        end_thread: list[threading.Thread] = []
        real_set = project_members.set_topic_project

        def end_dest():
            def also(_rec):
                events.append("end_write")
                end_entered.set()

            project_end.end(self.state, DEST_PID, projects.CANCELLED, "并发取消", also=also)

        def wrapped_set(state, topic, pid, role):
            # Trigger concurrent cancellation right before writing topic.json; must wait for move's record lock.
            t = threading.Thread(target=end_dest)
            end_thread.append(t)
            t.start()
            # Under the old code (no record lock), end_dest commits immediately here before set_topic_project runs.
            self.assertFalse(end_entered.wait(0.15), "project_end entered before move released destination record lock")
            events.append("move_write")
            return real_set(state, topic, pid, role)

        with mock.patch.object(project_members, "set_topic_project", side_effect=wrapped_set):
            project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")

        self.assertEqual(len(end_thread), 1)
        end_thread[0].join(timeout=3.0)
        self.assertTrue(end_entered.is_set())
        self.assertEqual(events, ["move_write", "end_write"])
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, DEST_PID)
        self.assertIn(TOPIC, projects.read_record(self.state, DEST_PID)["threads"])
        self.assertNotIn(TOPIC, projects.read_record(self.state, PID)["threads"])
        self.assertEqual(projects.read_record(self.state, DEST_PID)["state"], projects.CANCELLED)

    def test_race_source_ended_before_move_refuses_cleanly(self):
        """来源专项在锁前校验后被并发取消 -> 锁内重读拒绝，不改动两边归属。"""
        end_holding = threading.Event()
        release_end = threading.Event()
        move_result: dict = {}

        def end_src():
            def also(_rec):
                end_holding.set()
                release_end.wait(2.0)

            project_end.end(self.state, PID, projects.CANCELLED, "并发取消来源", also=also)

        t_end = threading.Thread(target=end_src)
        t_end.start()
        self.assertTrue(end_holding.wait(2.0))

        def do_move():
            try:
                move_result["res"] = project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")
            except Exception as exc:  # noqa: BLE001
                move_result["exc"] = exc

        t_move = threading.Thread(target=do_move)
        t_move.start()
        time.sleep(0.05)
        release_end.set()
        t_end.join(timeout=3.0)
        t_move.join(timeout=3.0)

        self.assertIsInstance(move_result.get("exc"), ValueError)
        self.assertIn("来源专项已经结束了", str(move_result["exc"]))
        self.assertEqual(projects.topic_project(self.state, TOPIC).id, PID)
        self.assertIn(TOPIC, projects.read_record(self.state, PID)["threads"])
        self.assertNotIn(TOPIC, projects.read_record(self.state, DEST_PID)["threads"])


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

    def test_race_move_before_lead_answer_blocks_old_snapshot_claim(self):
        """先移动、后领取: source lead holds an old project snapshot and calls triage.answer after move_topic committed
        but before escalate_moved runs -> answer must be refused without calling submit_answer, and escalate_moved hands off."""
        qpath = self._write_held_question(token="q_race_move_first", pid=PID)
        stale_src_snapshot = projects.read_record(self.state, PID)
        submitted = []
        app = SimpleNamespace(questions=SimpleNamespace(submit_answer=lambda *a, **k: submitted.append((a, k))))

        project_members.move_topic(self.state, PID, DEST_PID, TOPIC, by="owner")

        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            with self.assertRaisesRegex(ValueError, "不在这个专项里"):
                triage_flow.answer(self.env, app, Ctx(TOPIC, self.state), CHAT, stale_src_snapshot, {"q1": "A"}, "ev-stale")
            self.assertEqual(submitted, [])
            self.assertEqual(triage.state(read_object(qpath)), triage.HELD)
            self.assertFalse(triage.of(read_object(qpath)).get("answering"))

            with mock.patch.object(triage_flow, "show", return_value=True) as mocked_show:
                esc = triage_flow.escalate_moved(self.env, TOPIC, PID, "迁移账单", "对账报表")
            self.assertEqual((esc.sent, esc.pending), (1, 0))
            mocked_show.assert_called_once()
            self.assertEqual(triage.state(read_object(qpath)), triage.ESCALATED)

    def test_race_lead_claim_before_move_handoff_is_not_overwritten(self):
        """先领取、后转交: escalate_moved reads a stale snapshot (answering=0), source lead claims the question before
        escalate writes -> escalate checks the latest answering claim under the question lock and must not overwrite it."""
        qpath = self._write_held_question(token="q_race_claim_first", pid=PID)
        src_record = projects.read_record(self.state, PID)
        submitted = []
        real_held = triage_flow.held_questions

        def submit_and_mark(ctx, chat, token, fields, event_id):
            submitted.append((token, fields, event_id))
            cur = read_object(qpath)
            write_json(qpath, {**cur, "status": "answered", "answers": {"q1": {"answers": ["A"]}}})

        claim_ready = threading.Event()
        allow_submit = threading.Event()
        answer_result: dict = {}

        def submit_with_pause(ctx, chat, token, fields, event_id):
            claim_ready.set()
            allow_submit.wait(2.0)
            submit_and_mark(ctx, chat, token, fields, event_id)

        app = SimpleNamespace(questions=SimpleNamespace(submit_answer=submit_with_pause))

        def run_lead_answer():
            answer_result["done"] = triage_flow.answer(
                self.env, app, Ctx(TOPIC, self.state), CHAT, src_record, {"q1": "A"}, "ev-claim"
            )

        lead_thread: list[threading.Thread] = []

        def stale_held_then_claim(state, topic_ids):
            # Capture snapshot while answering is still 0, then let source lead claim before escalate writes.
            snap = real_held(state, topic_ids)
            if not lead_thread:
                t = threading.Thread(target=run_lead_answer)
                lead_thread.append(t)
                t.start()
                self.assertTrue(claim_ready.wait(2.0))
            return snap

        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            with mock.patch.object(triage_flow, "held_questions", side_effect=stale_held_then_claim):
                with mock.patch.object(triage_flow, "show", return_value=True) as mocked_show:
                    esc = triage_flow.escalate_moved(self.env, TOPIC, PID, "迁移账单", "对账报表")
            allow_submit.set()
            self.assertEqual(len(lead_thread), 1)
            lead_thread[0].join(timeout=3.0)

        mocked_show.assert_not_called()
        self.assertEqual(len(submitted), 1)
        self.assertEqual(triage.state(read_object(qpath)), triage.ANSWERED)
        self.assertEqual((esc.sent, esc.pending), (0, 0))

    def test_web_move_triage_card_send_failure_reports_pending_not_handed_over(self):
        """飞书发卡失败时，问题保持待投递(display_pending=True)，网页回执不能谎称「已转给你处理」。"""
        qpath = self._write_held_question(token="q_fail_card", pid=PID)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            with mock.patch.object(triage_flow, "show", return_value=False):
                ack = self.run_move("op-m-triage-fail", from_project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertNotIn("已转给你处理", ack["message"])
        self.assertIn("卡片暂未送出，请在话题里重新投递", ack["message"])
        self.assertNotIn("自动重试", ack["message"])
        saved = read_object(qpath)
        self.assertEqual(triage.state(saved), triage.ESCALATED)
        self.assertTrue(saved["display_pending"])

    def test_web_move_checkpoint_question_card_failure_guides_manual_redelivery(self):
        """检查点问题发卡失败后不会自动重显（reshow_due=False），网页必须仅指引手动重新投递而非等自动重试。"""
        qpath = self._write_held_question(token="q_fail_ckpt", pid=PID)
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            with mock.patch.object(triage_flow, "show", return_value=False):
                ack = self.run_move("op-m-triage-ckpt-fail", from_project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertTrue(
            ack["message"].endswith("；原专项分流中的问题已撤回分流，但卡片暂未送出，请在话题里重新投递"),
            ack["message"],
        )
        self.assertNotIn("自动重试", ack["message"])
        saved = read_object(qpath)
        self.assertFalse(triage_flow.reshow_due(saved, time.time() + 3600))

    def test_web_move_triage_mixed_delivery_reports_both_sent_and_pending(self):
        """多题转交时部分送出、部分失败，回执如实区分。"""
        self._write_held_question(token="q_mix_1", pid=PID)
        self._write_held_question(token="q_mix_2", pid=PID)
        results = iter([True, False])
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TRIAGE": "1"}):
            with mock.patch.object(triage_flow, "show", side_effect=lambda *a, **k: next(results)):
                ack = self.run_move("op-m-triage-mix", from_project=PID)
        self.assertEqual(ack["state"], "done", ack)
        self.assertIn("部分已转给你处理", ack["message"])
        self.assertIn("另有 1 个卡片暂未送出", ack["message"])


class WebProjectMoveTest(MoveCase):
    def test_steward_and_expired_destination_never_detach_the_source(self):
        write_topic(self.state, topic_id=OTHER, chat_id=CHAT, harness_id="claude")
        for changes, reason in (({"expired": True}, "过期"), ({"expired": False, "coordinating": {}}, "幕僚长")):
            projects.update(self.state, DEST_PID, lambda record: record.update(changes))
            with self.assertRaisesRegex(ValueError, reason):
                project_members.join_topic(self.state, DEST_PID, OTHER, by="owner")
            with self.assertRaisesRegex(ValueError, reason):
                project_members.move_topic(self.state, PID, DEST_PID, TOPIC)
            ack = self.run_move("op-block-" + str(len(self.web.outbox)))
            self.assertIn(reason, ack["message"])
            self.assertIsNone(projects.topic_project(self.state, OTHER))
            self.assertEqual(projects.topic_project(self.state, TOPIC).id, PID)
            self.assertFalse(self.receipts(DEST_PID))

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
