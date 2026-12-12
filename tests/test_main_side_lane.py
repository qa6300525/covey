"""Regression tests for main/side lane metadata, weekday quiet-window DM gating, context injection,
butler project_lane switching, new-project lane count reminder, and web contract."""
from __future__ import annotations

import os
import tempfile
import threading
import unittest
from dataclasses import dataclass, field
from datetime import datetime, timezone, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import lane_routing, prompts
from covey.app.butler import butler_projects, butler_relay
from covey.app.project import project_cards, project_loop, project_tools
from covey.app.turns import turn_images
from covey.app.questions.question_display import QuestionDisplay
from covey.app.questions.questions import Questions
from covey.app.turns.turn_delivery import TurnDelivery
from covey.app.web.web_ops import Ops
from covey.app.web.web_settings import WebSettings
from covey.core import butler, butler_tool_specs, lanes, projects, revisits, turn_source, web_sync
from covey.core.checkpoint import read_checkpoint
from covey.core.jobs import checkpoint_file, job_key, upsert_job_record
from covey.core.state import write_json
from covey.core.store import directory_store
from covey.core.topics import set_topic_lane, topic_file, topic_lane

CST = timezone(timedelta(hours=8))
# 2026-12-07 is Monday
MON_QUIET = datetime(2026, 12, 7, 10, 30, tzinfo=CST)
MON_BEFORE = datetime(2026, 12, 7, 9, 29, tzinfo=CST)
MON_START = datetime(2026, 12, 7, 9, 30, tzinfo=CST)
MON_END = datetime(2026, 12, 7, 18, 30, tzinfo=CST)
SAT_DAYTIME = datetime(2026, 12, 12, 14, 0, tzinfo=CST)


def _write_topic(state: Path, topic_id: str, chat_id: str = "oc_owner", *, project: dict | None = None, lane: str = ""):
    path = topic_file(state, topic_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "topic_id": topic_id,
        "chat_id": chat_id,
        "root_id": f"om_root_{topic_id}",
        "thread_id": f"omt_{topic_id}",
        "workspace_name": "covey",
        "workdir": "/tmp",
        "topic_number": 101,
    }
    if project is not None:
        data["project"] = project
    if lane:
        data["lane"] = lane
    write_json(path, data, ensure_ascii=False, indent=2)
    return path


def _make_project(state: Path, pid: str, name: str, *, chat_id: str = "oc_owner", lane: str = "", threads=()):
    rec = projects.new_record(chat_id=chat_id, name=name, goal="test goal", project_id=pid, lane=lane)
    rec["threads"] = list(threads)
    projects.create(state, rec)
    return projects.read_record(state, pid)


@dataclass
class _FakeCtx:
    state_dir: Path
    profile: object
    reply_to_message_id: str = ""
    topic_id: str = ""
    chat_id: str = "oc_owner"
    root_message_id: str = ""
    thread_id: str = ""
    workspace_name: str = "covey"
    workdir: str = "/tmp"
    options: dict = field(default_factory=dict)
    history_path: Path = Path("/tmp/unused-history.jsonl")
    model: str = ""
    effort: str = ""
    work_mode: str = ""
    session_path: Path = Path("/tmp/unused-session")
    sessions_dir: Path = Path("/tmp/unused-sessions")
    device: str = ""
    remote_workdir: str = ""


class LaneConfigAndDefaultOffTest(unittest.TestCase):
    """Default-off zero-behaviour-change guarantees and quiet-window parsing."""

    def test_disabled_by_default_zero_change(self):
        env = {"COVEY_PROJECTS": "1"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(lanes.enabled())
            self.assertFalse(lanes.in_quiet_window(MON_QUIET))
            with tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                _write_topic(state, "t_side", lane="side")
                job = {"topic_id": "t_side", "chat_id": "oc_owner", "message_id": f"{revisits.PREFIX}t_side-1-1"}
                self.assertFalse(lane_routing.should_suppress_dm(state, job, now=MON_QUIET))
                self.assertEqual(lane_routing.turn_lane_note(state, "t_side"), "")
            tool_names = [t["name"] for t in butler_tool_specs.listed(env)]
            self.assertNotIn("project_lane", tool_names)
            self.assertFalse(any("project_lane" in r for r in prompts.project_rules()))

    def test_quiet_window_boundaries_and_custom_config(self):
        env = {"COVEY_SIDE_QUIET": "1"}
        self.assertTrue(lanes.in_quiet_window(MON_START, env))
        self.assertTrue(lanes.in_quiet_window(MON_QUIET, env))
        self.assertFalse(lanes.in_quiet_window(MON_BEFORE, env))
        self.assertFalse(lanes.in_quiet_window(MON_END, env))
        self.assertFalse(lanes.in_quiet_window(SAT_DAYTIME, env))

        custom = {"COVEY_SIDE_QUIET": "1", "COVEY_SIDE_QUIET_HOURS": "10:00–12:00", "COVEY_SIDE_QUIET_DAYS": "sat"}
        self.assertFalse(lanes.in_quiet_window(MON_QUIET, custom))
        self.assertTrue(lanes.in_quiet_window(datetime(2026, 12, 12, 11, 0, tzinfo=CST), custom))


class LaneMetadataAndSwitchingTest(unittest.TestCase):
    """Project/topic lane persistence, legacy compatibility, inheritance, and switching."""

    def test_legacy_record_compat_and_inheritance_and_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            # Legacy project without lane field
            legacy = _make_project(state, "projlegacy1", "旧专项", lane="", threads=["t_member"])
            self.assertEqual(projects.lane_of(legacy), "")
            self.assertEqual(projects.effective_lane(legacy), lanes.SIDE)

            _write_topic(state, "t_member", project={"id": "projlegacy1", "role": projects.MEMBER})
            self.assertEqual(lane_routing.effective_topic_lane(state, "t_member"), lanes.SIDE)

            # Switch project to main -> member topic resolves to main and syncs topic.json
            saved, changed = projects.set_lane(state, "projlegacy1", "主线")
            self.assertTrue(changed)
            self.assertEqual(projects.lane_of(saved), lanes.MAIN)
            self.assertEqual(lane_routing.effective_topic_lane(state, "t_member"), lanes.MAIN)
            synced = lane_routing.sync_project_topics_lane(state, saved, lanes.MAIN)
            self.assertEqual(synced, 1)
            self.assertEqual(topic_lane(state, "t_member"), lanes.MAIN)

            # Standalone topic with explicit lane
            _write_topic(state, "t_plain")
            self.assertEqual(lane_routing.effective_topic_lane(state, "t_plain"), lanes.SIDE)
            self.assertTrue(set_topic_lane(state, "t_plain", "main"))
            self.assertEqual(lane_routing.effective_topic_lane(state, "t_plain"), lanes.MAIN)

    def test_butler_and_lead_project_lane_tool(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projmain01", "AV效果提升", lane="main", threads=["t_m1"])
            _make_project(state, "projside01", "Covey协作体验改造", lane="side", threads=["t_s1"])
            _write_topic(state, "t_s1", project={"id": "projside01", "role": projects.MEMBER}, lane="side")

            env = SimpleNamespace(state_dir=str(state), chat=lambda: "oc_owner")
            req = SimpleNamespace(id="req1", job_key="om_1#1", args={"pid": "Covey协作", "lane": "主线"})
            with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_SIDE_QUIET": "1"}, clear=False):
                with mock.patch("covey.app.butler.butler_topics.lead_of", return_value=None):
                    res = butler_projects.project_lane(env, req)
                self.assertTrue(res["ok"])
                self.assertEqual(res["data"]["lane"], lanes.MAIN)
                self.assertEqual(res["data"]["lane_counts"][lanes.MAIN], 2)
                self.assertEqual(res["data"]["lane_counts"][lanes.SIDE], 0)
                self.assertEqual(topic_lane(state, "t_s1"), lanes.MAIN)

                # Lead can switch its own project without pid, and cannot switch another project
                lead_req = SimpleNamespace(id="req2", job_key="om_2#2", args={"lane": "side"})
                with mock.patch("covey.app.butler.butler_topics.lead_of", return_value=("projside01", {})):
                    res2 = butler_projects.project_lane(env, lead_req)
                self.assertTrue(res2["ok"])
                self.assertEqual(res2["data"]["lane"], lanes.SIDE)

                other_req = SimpleNamespace(id="req3", job_key="om_3#3", args={"pid": "projmain01", "lane": "side"})
                with mock.patch("covey.app.butler.butler_topics.lead_of", return_value=("projside01", {})):
                    res3 = butler_projects.project_lane(env, other_req)
                self.assertFalse(res3["ok"])

                # Tool spec & rules exposed when COVEY_SIDE_QUIET=1
                listed = [t["name"] for t in butler_tool_specs.listed({"COVEY_PROJECTS": "1", "COVEY_SIDE_QUIET": "1"})]
                self.assertIn("project_lane", listed)
                self.assertTrue(any("project_lane" in r for r in prompts.project_rules()))


class AcceptanceCriteriaRoutingTest(unittest.TestCase):
    """Covers all 3 acceptance criteria from covey_main_side_lane_spec.md."""

    def test_ac1_side_lane_background_suppressed_in_quiet_window(self):
        """AC1: Weekday 09:30-18:30, side-lane background completion/question/urgent stays in topic, no DM push."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projside99", "副线专项", lane="side", threads=["t_side_bg"])
            _write_topic(state, "t_side_bg", project={"id": "projside99", "role": projects.MEMBER}, lane="side")

            bg_job = SimpleNamespace(
                job_id=7,
                topic_id="t_side_bg",
                chat_id="oc_owner",
                message_id=f"{revisits.PREFIX}t_side_bg-1000-1",
                sender_id="",
                turn_source="",
                status="waiting_user",
            )
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_FEISHU_QUIET": "0"}):
                with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                    # 1) Core predicate suppresses DM
                    self.assertTrue(lane_routing.should_suppress_dm(state, bg_job))

                    # 2) butler_relay.after_turn does not call mirror_questions or relay
                    delivery = SimpleNamespace(
                        job=bg_job,
                        turn=SimpleNamespace(status="waiting_user", verified_delivery=None),
                        ctx=SimpleNamespace(state_dir=state),
                        retry=None,
                        runtime=SimpleNamespace(log=lambda *a, **k: None),
                    )
                    with mock.patch("covey.app.butler.butler_relay.mirror_questions") as m_mirror, \
                         mock.patch("covey.app.butler.butler_relay.relay") as m_relay:
                        res = butler_relay.after_turn(delivery, True, "waiting_user",
                                                      messenger=mock.Mock(), profile=mock.Mock(), voice=mock.Mock())
                    self.assertIsNone(res)
                    m_mirror.assert_not_called()
                    m_relay.assert_not_called()

                    # 3) QuestionDisplay.mirror does not publish top-level question copy
                    q_display = QuestionDisplay(
                        harness=mock.Mock(),
                        runtime=SimpleNamespace(log=lambda *a, **k: None),
                        messenger=mock.Mock(),
                        cards=mock.Mock(),
                        questions=mock.Mock(),
                    )
                    q_ctx = _FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id="om_root_t_side_bg")
                    q_rec = {"chat_id": "oc_owner", "topic_id": "t_side_bg", "token": "tok1", "status": "pending"}
                    self.assertEqual(q_display.mirror(q_ctx, q_rec, "需要确认", job=bg_job), "")
                    q_display.messenger.publish_card.assert_not_called()

                    # 4) TurnImages.send(urgent=True) sends in thread only, no top-level push
                    img = state / "demo.png"
                    img.write_bytes(b"png")
                    messenger = mock.Mock()
                    messenger.send_image.return_value = "om_img_thread"
                    ti = turn_images.TurnImages(
                        ctx=_FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id="om_root_t_side_bg"),
                        job=bg_job,
                        messenger=messenger,
                        voice=mock.Mock(),
                        log=lambda *a, **k: None,
                    )
                    ti.send(img, "截图", urgent=True, mark="m1")
                    # Thread note + thread image sent; no top-level message/image (reply_to_message_id="")
                    self.assertEqual(messenger.send_image.call_count, 1)
                    self.assertEqual(messenger.send_image.call_args.kwargs["reply_to_message_id"], "om_root_t_side_bg")

                    # 5) ProjectLoop.silent suppresses side-lane lead wake-up DM
                    lead_tid = projects.lead_topic_id("oc_owner", "projside99")
                    _write_topic(state, lead_tid, project={"id": "projside99", "role": projects.LEAD}, lane="side")
                    lead_job = SimpleNamespace(
                        job_id=8,
                        topic_id=lead_tid,
                        chat_id="oc_owner",
                        message_id=f"{projects.WAKE_PREFIX}projside99-1",
                        paused_question_delivery=None,
                    )
                    lead_delivery = SimpleNamespace(
                        job=lead_job,
                        turn=SimpleNamespace(status="done", verified_delivery=object(),
                                             verified_outcome=SimpleNamespace(status="completed")),
                        ctx=SimpleNamespace(state_dir=state),
                        runtime=SimpleNamespace(log=lambda *a, **k: None),
                    )
                    self.assertTrue(project_loop.silent(lead_delivery))

                    # 6) ProjectCards.send_ask suppresses side-lane pause ask card
                    pc = project_cards.ProjectCards(
                        runtime=SimpleNamespace(log=lambda *a, **k: None),
                        messenger=mock.Mock(),
                        voice=mock.Mock(),
                    )
                    rec = projects.read_record(state, "projside99")
                    pc.send_ask(SimpleNamespace(state_dir=state, profile=mock.Mock()), rec,
                                {"reason": "stall", "why": "卡住", "at": 1.0}, {}, {"failures": 0, "next": 0.0},
                                MON_QUIET.timestamp())
                    pc.messenger.create_and_send_card.assert_not_called()

    def test_ac2_main_lane_delivers_normally_in_quiet_window(self):
        """AC2: Same weekday quiet window, main-lane notifications and question mirrors deliver normally."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projmain99", "主线专项", lane="main", threads=["t_main_bg"])
            _write_topic(state, "t_main_bg", project={"id": "projmain99", "role": projects.MEMBER}, lane="main")

            bg_job = SimpleNamespace(
                job_id=9,
                topic_id="t_main_bg",
                chat_id="oc_owner",
                message_id=f"{revisits.PREFIX}t_main_bg-1000-1",
                sender_id="",
                turn_source="",
            )
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
                self.assertFalse(lane_routing.should_suppress_dm(state, bg_job, now=MON_QUIET))
                rec = projects.read_record(state, "projmain99")
                self.assertFalse(lane_routing.should_suppress_project_dm(state, rec, now=MON_QUIET))

                # Urgent image pushes to both thread and top-level for main lane
                img = state / "main.png"
                img.write_bytes(b"png")
                messenger = mock.Mock()
                messenger.send_image.return_value = "om_img"
                ti = turn_images.TurnImages(
                    ctx=_FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id="om_root_t_main_bg"),
                    job=bg_job,
                    messenger=messenger,
                    voice=mock.Mock(),
                    log=lambda *a, **k: None,
                    link=lambda *a, **k: "",
                )
                with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                    ti.send(img, "主线图", urgent=True, mark="m2")
                self.assertEqual(messenger.send_image.call_count, 2)

    def test_ac3_owner_initiated_side_turn_allowed_then_returns_to_quiet(self):
        """AC3: Owner actively messaging a side-lane topic in daytime is allowed; next background turn is quiet."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projside88", "副线测试", lane="side", threads=["t_side_owner"])
            _write_topic(state, "t_side_owner", project={"id": "projside88", "role": projects.MEMBER}, lane="side")

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
                # 1) Owner Feishu direct message -> allowed
                owner_dm = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "om_owner_msg_1", "sender_id": "ou_owner"}
                self.assertTrue(lane_routing.owner_initiated_turn(state, owner_dm))
                self.assertFalse(lane_routing.should_suppress_dm(state, owner_dm, now=MON_QUIET))

                # 2) Owner web message & web recover -> suppressed in Feishu during quiet window
                web_msg = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": f"{web_sync.PREFIX}op123"}
                self.assertFalse(lane_routing.owner_initiated_turn(state, web_msg))
                self.assertTrue(lane_routing.should_suppress_dm(state, web_msg, now=MON_QUIET))
                web_recover = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "recover-op123"}
                self.assertFalse(lane_routing.owner_initiated_turn(state, web_recover))
                self.assertTrue(lane_routing.should_suppress_dm(state, web_recover, now=MON_QUIET))

                # 3) Owner answered question card: Feishu card click -> allowed; web answer & triage-answered -> suppressed
                q_dir = state / "questions"
                q_dir.mkdir(parents=True, exist_ok=True)
                write_json(q_dir / "q_owner.json", {"token": "q_owner", "answer_event": "evt_feishu_1", "triage": {"state": "shown"}})
                write_json(q_dir / "q_web.json", {"token": "q_web", "answer_event": f"{web_sync.PREFIX}op456", "triage": {"state": "shown"}})
                write_json(q_dir / "q_lead.json", {"token": "q_lead", "triage": {"state": "answered"}})
                ans_owner = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "answer-q_owner"}
                ans_web = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "answer-q_web"}
                ans_lead = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "answer-q_lead"}
                self.assertFalse(lane_routing.should_suppress_dm(state, ans_owner, now=MON_QUIET))
                self.assertTrue(lane_routing.should_suppress_dm(state, ans_web, now=MON_QUIET))
                self.assertTrue(lane_routing.should_suppress_dm(state, ans_lead, now=MON_QUIET))

                # 3b) Handover & Feishu interactive prefixes: Feishu allowed, web handover suppressed
                ho_feishu = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "ho_1",
                             "turn_source": {"kind": turn_source.HANDOVER, "origin": {"message_id": "om_ho_1"}}}
                ho_web = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "ho_2",
                          "turn_source": {"kind": turn_source.HANDOVER, "origin": {"message_id": f"{web_sync.PREFIX}ho2"}}}
                self.assertFalse(lane_routing.should_suppress_dm(state, ho_feishu, now=MON_QUIET))
                self.assertTrue(lane_routing.should_suppress_dm(state, ho_web, now=MON_QUIET))
                for prefix in ("note-1", "ask-1", "triage-fix-1", "edit-om_1-1", "requeue-1"):
                    feishu_inter = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": prefix}
                    self.assertFalse(lane_routing.should_suppress_dm(state, feishu_inter, now=MON_QUIET), prefix)

                # 4) Subsequent background revisit / collab turn -> quiet again
                bg_next = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": f"{revisits.PREFIX}t_side_owner-2-1"}
                self.assertTrue(lane_routing.should_suppress_dm(state, bg_next, now=MON_QUIET))
                collab_turn = {"topic_id": "t_side_owner", "chat_id": "oc_owner", "message_id": "om_x",
                               "turn_source": {"kind": turn_source.ASK}}
                self.assertTrue(lane_routing.should_suppress_dm(state, collab_turn, now=MON_QUIET))

    def test_side_quiet_suppresses_web_and_lead_dispatched_subtopics_but_allows_feishu_direct(self):
        """Regression for T255 / 12-09 tightening: during weekday quiet window, side-lane subtopics dispatched
        by a project lead (whether triggered from web, Feishu, or wake-up) and butler web dispatches are all
        suppressed in Feishu; only direct Feishu chat and Feishu-DM butler dispatches are allowed."""
        from covey.core import butler_opened

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            lead_tid = projects.lead_topic_id("oc_owner", "projt255")
            child_tid = "t_side_child_255"
            butler_tid = butler.butler_topic_id("oc_owner")
            _make_project(state, "projt255", "副线T255", lane="side", threads=[child_tid])
            _write_topic(state, lead_tid, project={"id": "projt255", "role": projects.LEAD}, lane="side")
            _write_topic(state, child_tid, project={"id": "projt255", "role": projects.MEMBER}, lane="side")

            jobs_dir = state / "jobs"
            jobs_dir.mkdir(parents=True, exist_ok=True)

            def _save_dispatch(req_id: str, parent_mid: str, parent_job_id: int, parent_tid: str):
                from covey.core.jobs import find_job_record, job_path

                p_path = job_path(state, parent_mid)
                p_path.parent.mkdir(parents=True, exist_ok=True)
                write_json(
                    p_path,
                    {
                        "key": parent_mid,
                        "job_id": parent_job_id,
                        "message_id": parent_mid,
                        "chat_id": "oc_owner",
                        "topic_id": parent_tid,
                        "sender_id": "ou_owner",
                    },
                )
                self.assertIsNotNone(find_job_record(state, parent_mid))
                req = SimpleNamespace(id=req_id)
                tok = butler_opened.request_token(req)
                butler_opened.save(
                    butler_opened.record_path(state, req),
                    {
                        "token": tok,
                        "kind": butler_opened.START,
                        "job_key": f"{parent_mid}#{parent_job_id}",
                        "topic_id": child_tid,
                    },
                )
                self.assertEqual(butler_opened.by_token(state, tok).get("job_key"), f"{parent_mid}#{parent_job_id}")
                return {
                    "job_id": parent_job_id + 100,
                    "message_id": f"main-{tok}",
                    "chat_id": "oc_owner",
                    "topic_id": child_tid,
                }

            # 1) Exact T255 incident: owner triggers side project lead on web -> lead dispatches child topic (main-...)
            child_from_lead_web = _save_dispatch("tok_lead_web", f"{web_sync.PREFIX}op_lead_1", 10, lead_tid)
            # 2) Owner messages side project lead on Feishu -> lead dispatches child topic (still quiet!)
            child_from_lead_feishu = _save_dispatch("tok_lead_om", "om_lead_direct_1", 11, lead_tid)
            # 3) Side project lead wakes in background -> lead dispatches child topic (quiet)
            child_from_lead_wake = _save_dispatch("tok_lead_wake", f"{projects.WAKE_PREFIX}projt255-1", 12, lead_tid)
            # 4) Butler root triggered from web -> dispatches child topic (quiet)
            child_from_butler_web = _save_dispatch("tok_butler_web", f"{web_sync.PREFIX}op_butler_1", 13, butler_tid)
            # 5) Butler root triggered from Feishu DM -> dispatches child topic (allowed: direct Feishu DM to butler)
            child_from_butler_feishu = _save_dispatch("tok_butler_om", "om_butler_direct_1", 14, butler_tid)
            # 6) Direct Feishu message in the side child topic (allowed)
            direct_feishu_child = {
                "job_id": 200,
                "message_id": "om_child_direct_1",
                "chat_id": "oc_owner",
                "topic_id": child_tid,
                "sender_id": "ou_owner",
            }

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
                for label, job in (
                    ("lead_web", child_from_lead_web),
                    ("lead_feishu", child_from_lead_feishu),
                    ("lead_wake", child_from_lead_wake),
                    ("butler_web", child_from_butler_web),
                ):
                    self.assertFalse(lane_routing.owner_initiated_turn(state, job), label)
                    self.assertTrue(lane_routing.should_suppress_dm(state, job, now=MON_QUIET), label)

                for label, job in (
                    ("butler_feishu", child_from_butler_feishu),
                    ("direct_feishu", direct_feishu_child),
                ):
                    self.assertTrue(lane_routing.owner_initiated_turn(state, job), label)
                    self.assertFalse(lane_routing.should_suppress_dm(state, job, now=MON_QUIET), label)

    def test_web_handover_ask_butler_skips_feishu_top_send_under_side_quiet(self):
        """Regression for T244 #4789 P1: side-lane web turn ask_butler hand_on must skip Feishu top-level
        send_text during quiet window while preserving handover record, butler history (web visibility), and turn."""
        from covey.app.butler import butler_asks
        from covey.core.jobs import BridgeReplyJob
        from covey.core.state import read_object

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            topic = "t_side_ho_web"
            butler_tid = butler.butler_topic_id(chat)
            _make_project(state, "projho1", "副线交接", lane="side", threads=[topic])
            _write_topic(state, topic, project={"id": "projho1", "role": projects.MEMBER}, lane="side")
            butler_hist = state / "topics" / butler_tid / "history.jsonl"
            butler_hist.parent.mkdir(parents=True, exist_ok=True)

            queued_jobs = []
            fake_submission = SimpleNamespace(
                event_context=lambda _base, ev: SimpleNamespace(
                    topic_id=butler_tid, history_path=butler_hist, state_dir=state, profile="p"
                ),
                precheck=lambda *_a, **_kw: False,
                enqueue_chat_job=lambda target, text, c, mid, **kw: (
                    queued_jobs.append((mid, text, kw.get("source"))),
                    SimpleNamespace(message_id=mid, job_id=77),
                )[1],
            )
            fake_app = SimpleNamespace(
                harness=SimpleNamespace(context=SimpleNamespace(state_dir=state, profile="p", model_settings_snapshot=lambda: {})),
                submission=fake_submission,
            )
            send_text = mock.Mock(return_value="om_handover_sent")
            access = SimpleNamespace(
                spaces=SimpleNamespace(personal_groups=()),
                owner_turn=lambda *_a, **_kw: True,
                agent_chat=lambda *_a, **_kw: True,
                notify_chat=lambda: chat,
                owner_chat=lambda: chat,
                is_owner=lambda *_a, **_kw: True,
            )
            gateway = SimpleNamespace(
                runtime=SimpleNamespace(log=lambda *_a, **_kw: None, owner_open_id="ou_owner", access=access),
                topics=SimpleNamespace(default="codex", apps={"codex": fake_app}),
                butler=SimpleNamespace(app_for=lambda *_a, **_kw: fake_app, keep_topic=lambda *_a, **_kw: "codex"),
                messenger=SimpleNamespace(send_text=send_text, send_message=mock.Mock()),
                voice=SimpleNamespace(safe_key=lambda k: k, key=lambda *a: "-".join(str(x) for x in a)),
            )
            ctx = _FakeCtx(state_dir=state, profile="p", topic_id=topic, chat_id=chat, reply_to_message_id="")
            ask = {"ask": "帮我把这个副线收尾交给管家", "why": "网页触发"}

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_FEISHU_QUIET": "0"}), \
                 mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                # 1) Web-initiated side-lane turn -> 0 Feishu send_text, record & web history & butler turn preserved
                web_rec = {
                    "key": "web-ho-1#10", "job_id": 10, "topic_id": topic,
                    "chat_id": chat, "message_id": f"{web_sync.PREFIX}ho-1", "status": "done",
                    "verified_reply_authorized": True,
                }
                butler_asks.hand_on(gateway, BridgeReplyJob(job_id=10, user_text="hi", chat_id=chat, message_id=web_rec["message_id"], timeout=60, topic_id=topic, reply_to_message_id=""), ctx, web_rec, ask)
                self.assertEqual(send_text.call_count, 0)
                saved = read_object(butler_asks.record_path(state, web_rec["key"]))
                self.assertEqual(saved.get("state"), "sent")
                self.assertTrue(saved.get("dm_suppressed"))
                self.assertTrue(str(saved.get("butler_job") or ""))
                self.assertEqual(len(queued_jobs), 1)
                self.assertIn("帮我把这个副线收尾交给管家", butler_hist.read_text(encoding="utf-8"))

                # 2) Control: direct Feishu turn on same side topic -> Feishu send_text called once
                om_rec = {
                    "key": "om_ho_2#11", "job_id": 11, "topic_id": topic,
                    "chat_id": chat, "message_id": "om_ho_2", "sender_id": "ou_owner", "status": "done",
                    "verified_reply_authorized": True,
                }
                ask2 = {"ask": "飞书直聊转给管家另一件事", "why": "飞书触发"}
                butler_asks.hand_on(gateway, BridgeReplyJob(job_id=11, user_text="hi", chat_id=chat, message_id="om_ho_2", timeout=60, topic_id=topic, reply_to_message_id="om_ho_2"), ctx, om_rec, ask2)
                self.assertEqual(send_text.call_count, 1)

    def test_feishu_recovery_card_click_allowed_while_web_recover_suppressed(self):
        """Regression for T244 #4789 P2: Feishu recovery card click (task_action) must preserve Feishu origin
        and be allowed during side quiet window, while web recover- stays suppressed."""
        from covey.app.clicks.task_controls import TaskControls

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic = "t_side_recover"
            _make_project(state, "projrec1", "副线恢复", lane="side", threads=[topic])
            _write_topic(state, topic, project={"id": "projrec1", "role": projects.MEMBER}, lane="side")

            captured_mids = []
            controls = SimpleNamespace(
                retry_topic=lambda _ctx, _chat, mid, job_id=None, operator_id="": (captured_mids.append(mid), "已重新入队")[1],
                messenger=SimpleNamespace(reply=mock.Mock()),
                voice=SimpleNamespace(key=lambda *a: "-".join(str(x) for x in a)),
            )
            ctx = SimpleNamespace(topic_id=topic)
            event = {
                "chat_id": "oc_owner",
                "event_id": "evt_feishu_retry_99",
                "action_value": {"kind": "bridge_job_retry", "topic_id": topic, "job_id": 42},
            }
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
                with mock.patch("covey.app.clicks.task_controls.after_ack", lambda fn: fn()):
                    TaskControls.task_action(controls, ctx, event)
                self.assertEqual(len(captured_mids), 1)
                feishu_retry_job = {"topic_id": topic, "chat_id": "oc_owner", "message_id": captured_mids[0]}
                web_recover_job = {"topic_id": topic, "chat_id": "oc_owner", "message_id": "recover-op99"}
                self.assertTrue(lane_routing.owner_initiated_turn(state, feishu_retry_job))
                self.assertFalse(lane_routing.should_suppress_dm(state, feishu_retry_job, now=MON_QUIET))
                self.assertFalse(lane_routing.owner_initiated_turn(state, web_recover_job))
                self.assertTrue(lane_routing.should_suppress_dm(state, web_recover_job, now=MON_QUIET))

    def test_lead_answer_in_flight_intermediate_state_suppressed_before_triage_settled(self):
        """Regression for T244 #4789 P2: project lead triage answer (lead-<id>) must be suppressed immediately
        in the submitting/held intermediate window before triage.state transitions to answered."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            topic = "t_side_lead_ans"
            _make_project(state, "projlans1", "副线代答", lane="side", threads=[topic])
            _write_topic(state, topic, project={"id": "projlans1", "role": projects.MEMBER}, lane="side")
            q_dir = state / "questions"
            q_dir.mkdir(parents=True, exist_ok=True)
            # Intermediate window: status=submitting, triage.state still held, answer_event=lead-...
            write_json(q_dir / "q_lead_mid.json", {
                "token": "q_lead_mid", "status": "submitting", "answer_event": "lead-req-42",
                "triage": {"state": "held", "answering": 1700000000.0},
            })
            # Pure lead- answer_event without answering timestamp
            write_json(q_dir / "q_lead_evt.json", {
                "token": "q_lead_evt", "status": "submitting", "answer_event": "lead-req-43",
                "triage": {"state": "held"},
            })
            # Butler synthetic answer_event (main-...)
            write_json(q_dir / "q_main_evt.json", {
                "token": "q_main_evt", "status": "submitting", "answer_event": "main-req-44",
                "triage": {"state": "shown"},
            })
            # Control: direct Feishu card click
            write_json(q_dir / "q_feishu_ok.json", {
                "token": "q_feishu_ok", "status": "submitting", "answer_event": "evt_feishu_45",
                "triage": {"state": "shown"},
            })

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
                for tok in ("q_lead_mid", "q_lead_evt", "q_main_evt"):
                    job = {"topic_id": topic, "chat_id": "oc_owner", "message_id": f"answer-{tok}"}
                    self.assertFalse(lane_routing.owner_initiated_turn(state, job), tok)
                    self.assertTrue(lane_routing.should_suppress_dm(state, job, now=MON_QUIET), tok)
                feishu_job = {"topic_id": topic, "chat_id": "oc_owner", "message_id": "answer-q_feishu_ok"}
                self.assertTrue(lane_routing.owner_initiated_turn(state, feishu_job))
                self.assertFalse(lane_routing.should_suppress_dm(state, feishu_job, now=MON_QUIET))

    def test_side_web_handover_butler_turn_suppressed_for_questions_and_failures(self):
        """Regression for T244 #4799 P1: a butler root HANDOVER turn originating from a side-lane web turn
        (web-handover-...) must be suppressed during weekday quiet window (0 Feishu top-level sends for
        questions and terminal failures), while direct butler chat, side Feishu handover, and main web handover
        remain allowed."""
        from covey.app.butler import quiet_delivery
        from covey.app.questions import question_display

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            butler_tid = butler.butler_topic_id(chat)
            side_tid = "t_side_ho_origin"
            main_tid = "t_main_ho_origin"
            _make_project(state, "projhoside", "副线交接源", lane="side", threads=[side_tid])
            _make_project(state, "projhomain", "主线交接源", lane="main", threads=[main_tid])
            _write_topic(state, side_tid, project={"id": "projhoside", "role": projects.MEMBER}, lane="side")
            _write_topic(state, main_tid, project={"id": "projhomain", "role": projects.MEMBER}, lane="main")

            side_web_handover = SimpleNamespace(
                job_id=80,
                topic_id=butler_tid,
                chat_id=chat,
                message_id=f"{web_sync.PREFIX}handover-abc123",
                sender_id="ou_owner",
                turn_source=turn_source.make(
                    turn_source.HANDOVER,
                    asserted_by=turn_source.PARTY_OWNER,
                    origin={"topic": side_tid, "message_id": f"{web_sync.PREFIX}op-side-1", "chat": chat},
                ),
            )
            side_feishu_handover = SimpleNamespace(
                job_id=81,
                topic_id=butler_tid,
                chat_id=chat,
                message_id="om_handover_feishu_1",
                sender_id="ou_owner",
                turn_source=turn_source.make(
                    turn_source.HANDOVER,
                    asserted_by=turn_source.PARTY_OWNER,
                    origin={"topic": side_tid, "message_id": "om_side_direct_1", "chat": chat},
                ),
            )
            main_web_handover = SimpleNamespace(
                job_id=82,
                topic_id=butler_tid,
                chat_id=chat,
                message_id=f"{web_sync.PREFIX}handover-main1",
                sender_id="ou_owner",
                turn_source=turn_source.make(
                    turn_source.HANDOVER,
                    asserted_by=turn_source.PARTY_OWNER,
                    origin={"topic": main_tid, "message_id": f"{web_sync.PREFIX}op-main-1", "chat": chat},
                ),
            )
            direct_butler_dm = SimpleNamespace(
                job_id=83,
                topic_id=butler_tid,
                chat_id=chat,
                message_id="om_butler_dm_1",
                sender_id="ou_owner",
                turn_source="",
            )

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_FEISHU_QUIET": "0"}):
                # 1) Core gate assertions
                self.assertTrue(lane_routing.should_suppress_dm(state, side_web_handover, now=MON_QUIET))
                self.assertFalse(lane_routing.should_suppress_dm(state, side_feishu_handover, now=MON_QUIET))
                self.assertFalse(lane_routing.should_suppress_dm(state, main_web_handover, now=MON_QUIET))
                self.assertFalse(lane_routing.should_suppress_dm(state, direct_butler_dm, now=MON_QUIET))

                # 2) Question display & terminal failure delivery under quiet window -> 0 Feishu sends
                from covey.core.jobs import job_path
                jp = job_path(state, side_web_handover.message_id)
                jp.parent.mkdir(parents=True, exist_ok=True)
                write_json(jp, {
                    "key": side_web_handover.message_id,
                    "job_id": side_web_handover.job_id,
                    "topic_id": butler_tid,
                    "chat_id": chat,
                    "message_id": side_web_handover.message_id,
                    "sender_id": "ou_owner",
                    "turn_source": side_web_handover.turn_source,
                })
                with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                    messenger = mock.Mock()
                    q_ctx = _FakeCtx(state_dir=state, profile=mock.Mock(), topic_id=butler_tid, reply_to_message_id="")
                    q_record = {
                        "token": "q_ho_1",
                        "job_id": 80,
                        "job_key": f"{side_web_handover.message_id}#80",
                        "topic_id": butler_tid,
                        "chat_id": chat,
                        "status": "pending",
                        "questions": [{"id": "q1", "question": "确认吗？"}],
                    }
                    self.assertTrue(
                        question_display.QuestionDisplay._suppressed_top_publish(
                            SimpleNamespace(), q_ctx, q_record, True
                        )
                    )
                    qd = SimpleNamespace(
                        ctx=q_ctx,
                        job=side_web_handover,
                        messenger=messenger,
                        voice=SimpleNamespace(key=lambda *a: "-".join(str(x) for x in a)),
                        runtime=SimpleNamespace(log=lambda *_a, **_kw: None),
                    )
                    quiet_delivery.QuietDelivery.undelivered_notice(qd, "failed")
                    self.assertEqual(messenger.send_message.call_count, 0)
                    self.assertEqual(messenger.send_text.call_count, 0)

    def test_side_web_handover_turn_delivery_suppresses_verified_and_partial_failed_top_sends(self):
        """Regression for T244 #4804 P1: TurnDelivery.deliver / AnswerParts._answer_apart must suppress
        top-level Feishu sends for side-lane web handover butler turns (both status=done and status=failed
        with verified_delivery partial reply, under COVEY_FEISHU_QUIET=0 and 1), preserving history for web
        and delivery_ok=True without triggering redelivery; non-silent controls deliver normally."""
        from covey.app.turns.turn_delivery import TurnDelivery

        cases = [
            # (name, origin_lane, origin_mid, turn_status, feishu_quiet, in_quiet, expected_sends)
            ("side_web_done_fq0", "side", f"{web_sync.PREFIX}op-1", "done", "0", True, 0),
            ("side_web_done_fq1", "side", f"{web_sync.PREFIX}op-2", "done", "1", True, 0),
            ("side_web_failed_partial_fq0", "side", f"{web_sync.PREFIX}op-3", "failed", "0", True, 0),
            ("side_web_failed_partial_fq1", "side", f"{web_sync.PREFIX}op-4", "failed", "1", True, 0),
            ("butler_feishu_direct", None, "om_direct_1", "done", "0", True, 1),
            ("main_web_handover", "main", f"{web_sync.PREFIX}op-m1", "done", "0", True, 1),
            ("side_feishu_handover", "side", "om_side_ho_1", "done", "0", True, 1),
            ("side_web_outside_quiet", "side", f"{web_sync.PREFIX}op-5", "done", "0", False, 1),
        ]

        for idx, (name, origin_lane, origin_mid, turn_status, fq_env, in_quiet, expected_sends) in enumerate(cases, 1):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                chat = "oc_owner"
                butler_tid = butler.butler_topic_id(chat)
                origin_tid = f"t_{name}_origin"
                if origin_lane is not None:
                    pid = f"projho{idx:02d}"
                    _make_project(state, pid, f"专项-{name}", lane=origin_lane, threads=[origin_tid])
                    _write_topic(state, origin_tid, project={"id": pid, "role": projects.MEMBER}, lane=origin_lane)
                history_path = state / "topics" / butler_tid / "history.jsonl"
                history_path.parent.mkdir(parents=True, exist_ok=True)

                is_handover = origin_lane is not None
                job_mid = (f"{web_sync.PREFIX}handover-{name}" if is_handover and origin_mid.startswith(web_sync.PREFIX)
                           else origin_mid)
                ts_val = (
                    turn_source.make(
                        turn_source.HANDOVER,
                        asserted_by=turn_source.PARTY_OWNER,
                        origin={"topic": origin_tid, "message_id": origin_mid, "chat": chat},
                    )
                    if is_handover else ""
                )
                body = f"已授权结果正文-{name}"
                verified = SimpleNamespace(
                    text=body,
                    fingerprint=f"fp-{name}",
                    kind="final_answer",
                    source="test",
                    authoritative=True,
                )
                job = SimpleNamespace(
                    job_id=90,
                    topic_id=butler_tid,
                    chat_id=chat,
                    message_id=job_mid,
                    sender_id="ou_owner",
                    reply_to_message_id="",
                    user_text="交接任务",
                    progress=None,
                    answer_finalized=False,
                    checkpoint_path="",
                    checkpoint_question_deferred=False,
                    checkpoint_question_error="",
                    checkpoint_question_registration_pending=False,
                    paused_question_delivery=None,
                    turn_source=ts_val,
                    reaction_message="",
                    top_message="",
                    card_deferred=False,
                    tool_trace=None,
                )
                ctx = _FakeCtx(
                    state_dir=state,
                    profile=mock.Mock(),
                    topic_id=butler_tid,
                    reply_to_message_id="",
                    history_path=history_path,
                )
                turn = SimpleNamespace(
                    status=turn_status,
                    status_message="未全部完成" if turn_status == "failed" else "已完成",
                    final_text=body,
                    allow_resume=False,
                    verified_delivery=verified,
                    verified_outcome=SimpleNamespace(
                        status="failed" if turn_status == "failed" else "completed",
                        notice=lambda **_kw: ("本轮未全部完成" if turn_status == "failed" else ""),
                    ),
                    outcome=SimpleNamespace(error_code="partial" if turn_status == "failed" else "", policy_event=None),
                )

                recorded = []
                def fake_record_job_state(_ctx, _job, status, msg, **kw):
                    recorded.append((status, msg, kw))

                sent_calls = []
                def fake_send_text(_ctx, _chat, text, key, **_kw):
                    sent_calls.append((key, text))
                    return True

                cards = SimpleNamespace(
                    render_stream_final=lambda _j, txt, **_kw: {"body": txt},
                    exceeds_stream_card_limit=lambda _c: False,
                    body_cut=lambda _j: False,
                    harness=None,
                )
                logs = []
                runtime = SimpleNamespace(log=logs.append)
                artifacts = SimpleNamespace(
                    voice=SimpleNamespace(key=lambda *a: "-".join(str(x) for x in a), safe_key=lambda k: k),
                    send_result_file=lambda *_a, **_kw: False,
                )
                questions = SimpleNamespace(deliver_checkpoint_questions=lambda *_a, **_kw: True)
                steering = SimpleNamespace(close_task_controls=lambda *_a, **_kw: None)

                env_vars = {
                    "COVEY_PROJECTS": "1",
                    "COVEY_BUTLER": "1",
                    "COVEY_SIDE_QUIET": "1",
                    "COVEY_FEISHU_QUIET": fq_env,
                }
                with mock.patch.dict(os.environ, env_vars, clear=False):
                    old_state = butler._state
                    butler.configure_state(state)
                    try:
                        with mock.patch("covey.core.lanes.in_quiet_window", return_value=in_quiet), \
                             mock.patch("covey.app.turns.answer_delivery.saved_send.send_saved",
                                        side_effect=lambda *_a, **_kw: (sent_calls.append(("saved", body)), (True, "om_ans"))[1]):
                            td = TurnDelivery(
                                job, ctx, turn, prefix="codex", cards=cards, runtime=runtime,
                                artifacts=artifacts, questions=questions, steering=steering,
                                record_job_state=fake_record_job_state, send_text=fake_send_text,
                            )
                            td.deliver(None)

                            self.assertEqual(len(sent_calls), expected_sends, f"{name}: sent={sent_calls} logs={logs}")
                            # History always preserves the authorized body for web visibility
                            self.assertTrue(history_path.exists())
                            self.assertIn(body, history_path.read_text(encoding="utf-8"))
                            # Final recorded state marks delivery_ok=True so no spurious redelivery is triggered
                            self.assertTrue(recorded)
                            self.assertTrue(recorded[-1][2].get("delivery_ok"), f"{name}: recorded={recorded[-1]} logs={logs}")
                    finally:
                        butler._state = old_state

    def test_side_web_handover_long_turn_cards_reveal_and_silent_partial_finish_no_top_card(self):
        """Regression for T244 #4810 P1: a long-running side-lane web handover turn on butler root
        (past CARD_AFTER, COVEY_FEISHU_QUIET=0) must NOT reveal a top-level progress card via Cards.reveal,
        and TurnDelivery.finish_card under self.silent=True must not claim '已送达'; non-silent controls
        (butler Feishu direct chat / outside quiet window) still reveal normally."""
        import time
        from covey.app.clicks.cards import Cards, held_due
        from covey.app.turns.turn_delivery import TurnDelivery

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            butler_tid = butler.butler_topic_id(chat)
            side_tid = "t_side_long_ho"
            _make_project(state, "projlong1", "副线长轮次", lane="side", threads=[side_tid])
            _write_topic(state, side_tid, project={"id": "projlong1", "role": projects.MEMBER}, lane="side")

            def _make_cards():
                created = []
                stream = SimpleNamespace(
                    create=lambda _p, j, content, **_kw: (
                        created.append((j.message_id, content)),
                        SimpleNamespace(card_id="c_1", message_id="om_card_1", outcome=""),
                    )[1]
                )
                cards = SimpleNamespace(
                    streaming=True,
                    stream=stream,
                    runtime=SimpleNamespace(log=lambda *_a, **_kw: None),
                    card_facts=lambda *_a, **_kw: None,
                    speaker_facts=lambda *_a, **_kw: None,
                    create_streaming_reply=None,
                    _send_held=None,
                )
                cards.create_streaming_reply = lambda c, j, ic, **kw: Cards.create_streaming_reply(cards, c, j, ic, **kw)
                cards._send_held = lambda c, j, ic, why="": Cards._send_held(cards, c, j, ic, why=why)
                return cards, created

            def _make_job(mid, *, handover=True):
                ts = (
                    turn_source.make(
                        turn_source.HANDOVER,
                        asserted_by=turn_source.PARTY_OWNER,
                        origin={"topic": side_tid, "message_id": f"{web_sync.PREFIX}op-long", "chat": chat},
                    )
                    if handover else ""
                )
                return SimpleNamespace(
                    job_id=95,
                    topic_id=butler_tid,
                    chat_id=chat,
                    message_id=mid,
                    sender_id="ou_owner",
                    reply_to_message_id="",
                    card_deferred=True,
                    card_missing=False,
                    card_after=0.0,
                    timings={"backend_requested": time.time() - (butler.CARD_AFTER + 10)},
                    cancel_requested_at=0.0,
                    answer_finalized=False,
                    progress=None,
                    turn_source=ts,
                    reaction_message="",
                    last_card_error="",
                )

            ctx = _FakeCtx(state_dir=state, profile=mock.Mock(), topic_id=butler_tid, reply_to_message_id="")
            env_vars = {"COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_SIDE_QUIET": "1", "COVEY_FEISHU_QUIET": "0"}
            with mock.patch.dict(os.environ, env_vars, clear=False):
                old_state = butler._state
                butler.configure_state(state)
                try:
                    # 1) Side-lane web handover in quiet window with COVEY_FEISHU_QUIET=0 -> 0 top progress cards
                    with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                        cards_q, created_q = _make_cards()
                        job_q = _make_job(f"{web_sync.PREFIX}handover-long1", handover=True)
                        self.assertTrue(held_due(job_q))
                        self.assertFalse(Cards.reveal(cards_q, ctx, job_q, "执行中"))
                        self.assertEqual(created_q, [])
                        self.assertIsNone(job_q.progress)
                        self.assertFalse(job_q.card_deferred)
                        # Direct create_streaming_reply also suppressed
                        self.assertIsNone(Cards.create_streaming_reply(cards_q, ctx, job_q, "执行中"))
                        self.assertEqual(created_q, [])
                        self.assertFalse(job_q.card_missing)

                        # Control A: direct Feishu butler turn in quiet window -> reveals normally (1 card)
                        cards_dm, created_dm = _make_cards()
                        job_dm = _make_job("om_butler_long_dm", handover=False)
                        self.assertTrue(Cards.reveal(cards_dm, ctx, job_dm, "执行中"))
                        self.assertEqual(len(created_dm), 1)
                        self.assertIsNotNone(job_dm.progress)

                    # Control B: side-lane web handover OUTSIDE quiet window -> reveals normally (1 card)
                    with mock.patch("covey.core.lanes.in_quiet_window", return_value=False):
                        cards_out, created_out = _make_cards()
                        job_out = _make_job(f"{web_sync.PREFIX}handover-long2", handover=True)
                        self.assertTrue(Cards.reveal(cards_out, ctx, job_out, "执行中"))
                        self.assertEqual(len(created_out), 1)

                    # 2) TurnDelivery.finish_card with self.silent=True and partial failed result must not say '已送达'
                    painted_texts = []
                    job_p = _make_job(f"{web_sync.PREFIX}handover-long3", handover=True)
                    job_p.progress = SimpleNamespace(card_id="c_p", message_id="om_p", outcome="")
                    td_stub = SimpleNamespace(
                        job=job_p,
                        ctx=ctx,
                        turn=SimpleNamespace(status="failed", status_message="未全部完成", final_text="部分正文"),
                        prefix="codex",
                        cards=SimpleNamespace(
                            render_stream_final=lambda _j, txt, **_kw: (painted_texts.append(txt), {"body": txt})[1],
                            exceeds_stream_card_limit=lambda _c: False,
                            finish_result_controls=lambda *_a, **_kw: None,
                        ),
                        runtime=SimpleNamespace(log=lambda *_a, **_kw: None),
                        record_job_state=lambda *_a, **_kw: None,
                        send_text=lambda *_a, **_kw: False,
                        in_place=False,
                        web_only=False,
                        external_channel=False,
                        silent=True,
                        cut=False,
                        listed=False,
                        retry=None,
                        bare=lambda: False,
                        refused=lambda: False,
                        _paint=lambda *_a, **_kw: True,
                    )
                    with mock.patch("covey.app.turns.turn_delivery.butler_reply.show_dropped", return_value=False), \
                         mock.patch("covey.app.turns.turn_delivery.butler_reply.say_outcome"), \
                         mock.patch("covey.app.turns.turn_delivery.close_streaming_reply_async"), \
                         mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                        TurnDelivery.finish_card(td_stub, True, "failed", {"body": "部分正文"}, True, False)
                    self.assertEqual(len(painted_texts), 1)
                    self.assertNotIn("已送达", painted_texts[0])
                    self.assertIn("仅留存在网页工作台", painted_texts[0])
                finally:
                    butler._state = old_state

    def test_side_quiet_streaming_card_replace_and_thread_2200_fallback_no_top_leak(self):
        """Regression for T244 #4822 P1-1 & P1-2:
        1) replace_card (normal & replacement_limit & failed create) on a side-lane web handover butler turn
           with no om_ reply anchor must NOT create a new top-level card or send top-level fallback text
           during quiet hours; controls (outside quiet window / Feishu direct DM) still replace & fallback.
        2) _send_elsewhere on a side-lane web turn targeting an om_ thread root whose send_card is refused
           outright (2200) must NOT fall back to ('top', '', '改发到会话顶层') during quiet hours; controls
           (Feishu direct DM / outside quiet window) still fall back to top level."""
        from covey.app.clicks.cards import Cards
        from covey.app.clicks.task_card import StreamingReply
        from covey.core.jobs import BridgeReplyJob

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            butler_tid = butler.butler_topic_id(chat)
            side_tid = "t_side_card_p1"
            _make_project(state, "projcard1", "副线卡片兜底", lane="side", threads=[side_tid])
            _write_topic(state, side_tid, project={"id": "projcard1", "role": projects.MEMBER}, lane="side")

            def _build_cards(*, send_card_fn):
                created_cards = []
                sent_cards = []
                sent_texts = []

                def _create_card(_profile, _card):
                    cid = f"c_{len(created_cards) + 1}"
                    created_cards.append(cid)
                    return {"data": {"card_id": cid}}

                def _send_card(profile, chat_id, card_id, key, *, reply_to_message_id="", voice=None):
                    sent_cards.append((card_id, key, reply_to_message_id))
                    return send_card_fn(card_id, key, reply_to_message_id)

                def _send_message(profile, chat_id, text, key, *, reply_to_message_id="", voice=None):
                    sent_texts.append((text, reply_to_message_id))
                    return True

                harness = SimpleNamespace(
                    spec=SimpleNamespace(idempotency_prefix="codex-lark", title="Codex"),
                    voice=SimpleNamespace(safe_key=lambda k: k),
                )
                runtime = SimpleNamespace(state_dir=state, log=lambda *_a, **_kw: None)
                messenger = SimpleNamespace(
                    create_card=_create_card,
                    send_card=_send_card,
                    send_message=_send_message,
                )
                cards = Cards(harness, runtime=runtime, messenger=messenger, record_job_state=lambda *_a, **_kw: None)
                return cards, created_cards, sent_cards, sent_texts

            def _handover_job(mid, *, replacements=0):
                job = BridgeReplyJob(
                    job_id=96,
                    user_text="继续处理",
                    chat_id=chat,
                    message_id=mid,
                    timeout=60,
                    topic_id=butler_tid,
                    sender_id="ou_owner",
                    reply_to_message_id="",
                    progress=StreamingReply(card_id="c_old", message_id="om_old"),
                    stream_replacements=replacements,
                )
                job.turn_source = turn_source.make(
                    turn_source.HANDOVER,
                    asserted_by=turn_source.PARTY_OWNER,
                    origin={"topic": side_tid, "message_id": f"{web_sync.PREFIX}op-p1", "chat": chat},
                )
                return job

            def _dm_butler_job(mid, *, replacements=0):
                return BridgeReplyJob(
                    job_id=97,
                    user_text="主人直聊",
                    chat_id=chat,
                    message_id=mid,
                    timeout=60,
                    topic_id=butler_tid,
                    sender_id="ou_owner",
                    reply_to_message_id="",
                    progress=StreamingReply(card_id="c_old_dm", message_id="om_old_dm"),
                    stream_replacements=replacements,
                )

            def _side_thread_job(mid):
                return BridgeReplyJob(
                    job_id=98,
                    user_text="网页触发副线",
                    chat_id=chat,
                    message_id=mid,
                    timeout=60,
                    topic_id=side_tid,
                    sender_id="ou_owner",
                    reply_to_message_id="om_thread_root_1",
                )

            env_vars = {"COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_SIDE_QUIET": "1", "COVEY_FEISHU_QUIET": "0"}
            with mock.patch.dict(os.environ, env_vars, clear=False):
                old_state = butler._state
                butler.configure_state(state)
                try:
                    # --- P1-1: replace_card in quiet window ---
                    with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                        # (a) Normal replace_card on silent side handover -> disables old card, 0 new card, 0 text
                        cards_r, created_r, sent_r, texts_r = _build_cards(
                            send_card_fn=lambda cid, _k, _rt: (f"om_{cid}", False)
                        )
                        job_r = _handover_job(f"{web_sync.PREFIX}handover-r1", replacements=0)
                        old_prog = job_r.progress
                        self.assertFalse(
                            cards_r.stream.replace_card(None, job_r, "更新中", "原卡更新失败", "codex-lark")
                        )
                        self.assertTrue(old_prog.disabled)
                        self.assertIsNone(job_r.progress)
                        self.assertEqual(created_r, [])
                        self.assertEqual(sent_r, [])
                        self.assertEqual(texts_r, [])

                        # (b) Replacement limit reached on silent side handover -> 0 fallback text
                        cards_lim, _, _, texts_lim = _build_cards(
                            send_card_fn=lambda cid, _k, _rt: (f"om_{cid}", False)
                        )
                        job_lim = _handover_job(f"{web_sync.PREFIX}handover-r2", replacements=cards_lim.stream.replacement_limit)
                        old_prog_lim = job_lim.progress
                        self.assertFalse(
                            cards_lim.stream.replace_card(None, job_lim, "更新中", "原卡更新失败", "codex-lark")
                        )
                        self.assertTrue(old_prog_lim.disabled)
                        self.assertIsNone(job_lim.progress)
                        self.assertEqual(texts_lim, [])

                        # (c) Control: Feishu direct DM butler turn in quiet window -> replaces card normally (1 card)
                        cards_dm, created_dm, sent_dm, texts_dm = _build_cards(
                            send_card_fn=lambda cid, _k, _rt: (f"om_{cid}", False)
                        )
                        job_dm = _dm_butler_job("om_dm_replace_1", replacements=0)
                        self.assertTrue(
                            cards_dm.stream.replace_card(None, job_dm, "更新中", "原卡更新失败", "codex-lark")
                        )
                        self.assertEqual(len(created_dm), 1)
                        self.assertEqual(len(sent_dm), 1)
                        self.assertEqual(texts_dm, [])

                    # (d) Control: side handover OUTSIDE quiet window -> replaces card & limit fallback works
                    with mock.patch("covey.core.lanes.in_quiet_window", return_value=False):
                        cards_out, created_out, sent_out, texts_out = _build_cards(
                            send_card_fn=lambda cid, _k, _rt: (f"om_{cid}", False)
                        )
                        job_out = _handover_job(f"{web_sync.PREFIX}handover-r3", replacements=0)
                        self.assertTrue(
                            cards_out.stream.replace_card(None, job_out, "更新中", "原卡更新失败", "codex-lark")
                        )
                        self.assertEqual(len(created_out), 1)
                        self.assertEqual(len(sent_out), 1)
                        self.assertEqual(texts_out, [])

                        # At limit outside quiet window -> sends 1 fallback text
                        job_out_lim = _handover_job(
                            f"{web_sync.PREFIX}handover-r4", replacements=cards_out.stream.replacement_limit
                        )
                        self.assertFalse(
                            cards_out.stream.replace_card(None, job_out_lim, "更新中", "原卡更新失败", "codex-lark")
                        )
                        self.assertEqual(len(texts_out), 1)

                    # --- P1-2: _send_elsewhere after 2200 outright refusal in thread ---
                    refusal_2200 = SimpleNamespace(
                        code="230011", category="bad_request", detail="reply target deleted",
                        ambiguous=False, retryable=False,
                    )

                    def _refuse_thread_allow_top(cid, _key, reply_to):
                        if reply_to:
                            return ("", False)
                        return (f"om_top_{cid}", False)

                    with mock.patch("covey.app.clicks.task_card.last_failure", return_value=refusal_2200):
                        # (a) Side-lane web turn in quiet window: thread send + 'again' fail with 2200 -> NO top fallback
                        with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                            cards_t, _, sent_t, _ = _build_cards(send_card_fn=_refuse_thread_allow_top)
                            job_t = _side_thread_job(f"{web_sync.PREFIX}op-thread-1")
                            self.assertIsNone(cards_t.stream.create(None, job_t, "开始执行"))
                            top_sends = [item for item in sent_t if not item[2]]
                            thread_sends = [item for item in sent_t if item[2] == "om_thread_root_1"]
                            self.assertEqual(top_sends, [])
                            self.assertEqual(len(thread_sends), 2)  # initial + 'again' retry in thread only

                            # (b) Control: Feishu direct turn in same side topic in quiet window -> falls back to top
                            cards_tdm, _, sent_tdm, _ = _build_cards(send_card_fn=_refuse_thread_allow_top)
                            job_tdm = _side_thread_job("om_owner_thread_dm")
                            res_tdm = cards_tdm.stream.create(None, job_tdm, "开始执行")
                            self.assertIsNotNone(res_tdm)
                            self.assertEqual(len([item for item in sent_tdm if not item[2]]), 1)

                        # (c) Control: side-lane web turn OUTSIDE quiet window -> falls back to top
                        with mock.patch("covey.core.lanes.in_quiet_window", return_value=False):
                            cards_tout, _, sent_tout, _ = _build_cards(send_card_fn=_refuse_thread_allow_top)
                            job_tout = _side_thread_job(f"{web_sync.PREFIX}op-thread-2")
                            res_tout = cards_tout.stream.create(None, job_tout, "开始执行")
                            self.assertIsNotNone(res_tout)
                            self.assertEqual(len([item for item in sent_tout if not item[2]]), 1)
                finally:
                    butler._state = old_state

    def test_side_quiet_transition_boundaries_and_synthetic_root_submission(self):
        """Regression for T244 #4838 (4 items):
        1) StreamingCard.create re-checks _suppress_top AFTER create_card returns (crossing into quiet window).
        2) StreamingCard._send_elsewhere re-checks _suppress_top AFTER 'again' fails before trying 'top'.
        3) Cards.update_card_activity handles job.progress cleared to None by silent replace_card without AttributeError.
        4) Submissions.publish_submission suppresses top-level missing-card/queued text for synthetic-root
           quiet-topic-web-* side-lane turns during quiet hours, while still sending outside quiet hours."""
        from covey.app.clicks.cards import Cards
        from covey.app.submission import Submission
        from covey.app.clicks.task_card import StreamingReply
        from covey.core.jobs import BridgeReplyJob

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            chat = "oc_owner"
            butler_tid = butler.butler_topic_id(chat)
            side_tid = "quiet-topic-web-1"
            _make_project(state, "projedge1", "副线边界回归", lane="side", threads=[side_tid])
            _write_topic(state, side_tid, project={"id": "projedge1", "role": projects.MEMBER}, lane="side")

            env_vars = {"COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_SIDE_QUIET": "1", "COVEY_FEISHU_QUIET": "0"}
            with mock.patch.dict(os.environ, env_vars, clear=False):
                old_state = butler._state
                butler.configure_state(state)
                try:
                    # --- 1) Crossing into quiet window during CardKit create_card ---
                    quiet_flag = {"on": False}
                    sent_1 = []

                    def _create_flips_quiet(_profile, _card):
                        quiet_flag["on"] = True
                        return {"data": {"card_id": "c_cross_1"}}

                    def _send_1(_p, _c, cid, key, *, reply_to_message_id="", voice=None):
                        sent_1.append((cid, key, reply_to_message_id))
                        return (f"om_{cid}", False)

                    harness = SimpleNamespace(
                        name="codex",
                        backend=SimpleNamespace(),
                        spec=SimpleNamespace(idempotency_prefix="codex-lark", title="Codex"),
                        voice=SimpleNamespace(safe_key=lambda k: k, key=lambda kind, mid: f"{kind}-{mid}"),
                    )
                    runtime = SimpleNamespace(state_dir=state, log=lambda *_a, **_kw: None)
                    cards_1 = Cards(
                        harness,
                        runtime=runtime,
                        messenger=SimpleNamespace(
                            create_card=_create_flips_quiet,
                            send_card=_send_1,
                            send_message=lambda *_a, **_kw: True,
                        ),
                        record_job_state=lambda *_a, **_kw: None,
                    )
                    job_1 = BridgeReplyJob(
                        job_id=101, user_text="跨窗口创建", chat_id=chat,
                        message_id=f"{web_sync.PREFIX}handover-cross-1", timeout=60,
                        topic_id=butler_tid, sender_id="ou_owner", reply_to_message_id="",
                    )
                    job_1.turn_source = turn_source.make(
                        turn_source.HANDOVER,
                        asserted_by=turn_source.PARTY_OWNER,
                        origin={"topic": side_tid, "message_id": f"{web_sync.PREFIX}op-c1", "chat": chat},
                    )
                    with mock.patch("covey.core.lanes.in_quiet_window", side_effect=lambda *_a, **_kw: quiet_flag["on"]):
                        self.assertIsNone(cards_1.stream.create(None, job_1, "开始执行"))
                    self.assertEqual(sent_1, [])

                    # --- 2) Crossing into quiet window during _send_elsewhere 'again' retry ---
                    quiet_flag_2 = {"on": False}
                    sent_2 = []
                    refusal_2200 = SimpleNamespace(
                        code="230011", category="bad_request", detail="reply target deleted",
                        ambiguous=False, retryable=False,
                    )

                    def _send_2(_p, _c, cid, key, *, reply_to_message_id="", voice=None):
                        sent_2.append((cid, key, reply_to_message_id))
                        if key.endswith("-again"):
                            quiet_flag_2["on"] = True
                            return ("", False)
                        if reply_to_message_id:
                            return ("", False)
                        return (f"om_top_{cid}", False)

                    cards_2 = Cards(
                        harness,
                        runtime=runtime,
                        messenger=SimpleNamespace(
                            create_card=lambda _p, _c: {"data": {"card_id": "c_cross_2"}},
                            send_card=_send_2,
                            send_message=lambda *_a, **_kw: True,
                        ),
                        record_job_state=lambda *_a, **_kw: None,
                    )
                    job_2 = BridgeReplyJob(
                        job_id=102, user_text="跨窗口重试", chat_id=chat,
                        message_id=f"{web_sync.PREFIX}op-cross-2", timeout=60,
                        topic_id=side_tid, sender_id="ou_owner", reply_to_message_id="om_thread_root_2",
                    )
                    with mock.patch("covey.app.clicks.task_card.last_failure", return_value=refusal_2200), \
                         mock.patch("covey.core.lanes.in_quiet_window", side_effect=lambda *_a, **_kw: quiet_flag_2["on"]):
                        self.assertIsNone(cards_2.stream.create(None, job_2, "开始执行"))
                    self.assertEqual([item for item in sent_2 if not item[2]], [])
                    self.assertEqual(len([item for item in sent_2 if item[2] == "om_thread_root_2"]), 2)

                    # --- 3) Real Cards.update_card_activity when silent replace_card clears job.progress ---
                    sent_3_cards = []
                    sent_3_texts = []
                    cards_3 = Cards(
                        harness,
                        runtime=runtime,
                        messenger=SimpleNamespace(
                            create_card=lambda _p, _c: {"data": {"card_id": "c_never"}},
                            send_card=lambda *a, **kw: (sent_3_cards.append(a), ("om_never", False))[1],
                            send_message=lambda *a, **kw: (sent_3_texts.append(a), True)[1],
                            patch_card=lambda *_a, **_kw: None,
                            write_card=lambda *_a, **_kw: None,
                        ),
                        record_job_state=lambda *_a, **_kw: None,
                    )
                    job_3 = BridgeReplyJob(
                        job_id=103, user_text="进度刷新", chat_id=chat,
                        message_id=f"{web_sync.PREFIX}handover-act-1", timeout=60,
                        topic_id=butler_tid, sender_id="ou_owner", reply_to_message_id="",
                        progress=StreamingReply(card_id="c_old_3", message_id="om_old_3", update_failures=2),
                    )
                    job_3.body_clear_pending = True
                    job_3.turn_source = turn_source.make(
                        turn_source.HANDOVER,
                        asserted_by=turn_source.PARTY_OWNER,
                        origin={"topic": side_tid, "message_id": f"{web_sync.PREFIX}op-c3", "chat": chat},
                    )
                    ctx_3 = _FakeCtx(state_dir=state, profile=None, topic_id=butler_tid, reply_to_message_id="")

                    def _fail_update(_self, _p, prog, _content, force=False, urgent=False):
                        prog.update_failures += 1
                        return False

                    with mock.patch("covey.core.lanes.in_quiet_window", return_value=True), \
                         mock.patch.object(cards_3, "_start_top", return_value=False), \
                         mock.patch("covey.app.clicks.task_card.StreamingCard.update_activity", autospec=True, side_effect=_fail_update):
                        self.assertFalse(cards_3.update_card_activity(ctx_3, job_3, "执行中"))
                    self.assertIsNone(job_3.progress)
                    self.assertIsNone(cards_3.steer_relabel(job_3))
                    self.assertEqual(sent_3_cards, [])
                    self.assertEqual(sent_3_texts, [])

                    # --- 4) Submission.publish_submission on synthetic-root quiet-topic-web-* ---
                    def _run_publish(*, in_quiet: bool):
                        replies = []
                        sub = Submission.__new__(Submission)
                        sub.harness = harness
                        sub.voice = harness.voice
                        sub.runtime = SimpleNamespace(
                            state_dir=state,
                            log=lambda *_a, **_kw: None,
                            enqueue_reply_job=lambda *_a, **_kw: None,
                            unregister_reply_job=lambda *_a, **_kw: None,
                            jobs=SimpleNamespace(queue=SimpleNamespace(qsize=lambda: 0), register=lambda *_a, **_kw: None),
                        )
                        sub.messenger = SimpleNamespace(
                            reply=lambda _ctx, _chat, text, key, **_kw: replies.append((text, key)),
                        )
                        sub.cards = Cards(
                            harness,
                            runtime=sub.runtime,
                            messenger=SimpleNamespace(
                                create_card=lambda *_a, **_kw: None,
                                send_card=lambda *_a, **_kw: ("", False),
                                send_message=lambda *_a, **_kw: True,
                            ),
                            record_job_state=lambda *_a, **_kw: None,
                        )
                        sub.controls = SimpleNamespace(
                            prepare_waiting_answer=lambda *_a, **_kw: None,
                            confirm_waiting_answer=lambda *_a, **_kw: None,
                            acknowledge_waiting_answer=lambda *_a, **_kw: None,
                            not_queued=lambda *_a, **_kw: None,
                        )
                        sub.record_job_state = lambda *_a, **_kw: None
                        job_4 = BridgeReplyJob(
                            job_id=104, user_text="网页发一句话", chat_id=chat,
                            message_id=f"{web_sync.PREFIX}op-sub-{'q' if in_quiet else 'o'}", timeout=60,
                            topic_id=side_tid, sender_id="ou_owner", reply_to_message_id="",
                        )
                        ctx_4 = _FakeCtx(state_dir=state, profile=None, topic_id=side_tid, reply_to_message_id="")
                        plan = {"ahead": 0, "jobs_ahead": [], "capacity_full": False, "steer": False, "follow_up": False}
                        with mock.patch("covey.core.lanes.in_quiet_window", return_value=in_quiet), \
                             mock.patch("covey.app.submission.prestart_runner"), \
                             mock.patch("covey.app.submission.web_hold", return_value=0), \
                             mock.patch("covey.core.placement.quiet", return_value=False):
                            sub.publish_submission(ctx_4, job_4, plan)
                        return replies

                    self.assertEqual(_run_publish(in_quiet=True), [])
                    self.assertEqual(len(_run_publish(in_quiet=False)), 1)
                finally:
                    butler._state = old_state

    def test_side_lead_background_image_suppressed_from_dm_top(self):
        """Regression for blocker 1: side-lane lead wake-up images (urgent=False) must NOT leak to DM top level."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projslead1", "副线负责人专项", lane="side")
            _make_project(state, "projmlead1", "主线负责人专项", lane="main")
            side_lead = projects.lead_topic_id("oc_owner", "projslead1")
            main_lead = projects.lead_topic_id("oc_owner", "projmlead1")
            _write_topic(state, side_lead, project={"id": "projslead1", "role": projects.LEAD}, lane="side")
            _write_topic(state, main_lead, project={"id": "projmlead1", "role": projects.LEAD}, lane="main")
            img = state / "lead.png"
            img.write_bytes(b"png")

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_FEISHU_QUIET": "0"}):
                old_state = butler._state
                butler.configure_state(state)
                try:
                    with mock.patch("covey.core.lanes.in_quiet_window", return_value=True):
                        self.assertTrue(butler.is_butler_topic(side_lead, "oc_owner"))
                        # 1) Side lead background wake-up with no reply_to: suppressed completely (no DM top leak)
                        bg_side_job = SimpleNamespace(
                            job_id=21, topic_id=side_lead, chat_id="oc_owner",
                            message_id=f"{projects.WAKE_PREFIX}projslead1-1", sender_id="", turn_source="",
                        )
                        m1 = mock.Mock()
                        m1.send_image.return_value = "om_img"
                        ti1 = turn_images.TurnImages(
                            ctx=_FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id=""),
                            job=bg_side_job, messenger=m1, voice=mock.Mock(), log=lambda *a, **k: None,
                        )
                        ti1.send(img, "后台截图", urgent=False, mark="l1")
                        m1.send_image.assert_not_called()
                        m1.send_message.assert_not_called()

                        # 2) Side lead background wake-up with a thread reply_to: stays in thread only, no top push
                        m2 = mock.Mock()
                        m2.send_image.return_value = "om_img_thread"
                        ti2 = turn_images.TurnImages(
                            ctx=_FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id="om_lead_thread"),
                            job=bg_side_job, messenger=m2, voice=mock.Mock(), log=lambda *a, **k: None,
                        )
                        ti2.send(img, "后台截图", urgent=False, mark="l2")
                        self.assertEqual(m2.send_image.call_count, 1)
                        self.assertEqual(m2.send_image.call_args.kwargs["reply_to_message_id"], "om_lead_thread")

                        # 3) Main lead background wake-up: delivers to DM top level normally
                        bg_main_job = SimpleNamespace(
                            job_id=22, topic_id=main_lead, chat_id="oc_owner",
                            message_id=f"{projects.WAKE_PREFIX}projmlead1-1", sender_id="", turn_source="",
                        )
                        m3 = mock.Mock()
                        m3.send_image.return_value = "om_img_top"
                        ti3 = turn_images.TurnImages(
                            ctx=_FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id=""),
                            job=bg_main_job, messenger=m3, voice=mock.Mock(), log=lambda *a, **k: None,
                        )
                        ti3.send(img, "主线负责人截图", urgent=False, mark="l3")
                        self.assertEqual(m3.send_image.call_count, 1)
                        self.assertNotIn("reply_to_message_id", m3.send_image.call_args.kwargs)

                        # 4) Side lead owner-initiated daytime turn: delivers normally
                        owner_side_job = SimpleNamespace(
                            job_id=23, topic_id=side_lead, chat_id="oc_owner",
                            message_id="om_owner_to_lead", sender_id="ou_owner", turn_source="",
                        )
                        m4 = mock.Mock()
                        m4.send_image.return_value = "om_img_top"
                        ti4 = turn_images.TurnImages(
                            ctx=_FakeCtx(state_dir=state, profile=mock.Mock(), reply_to_message_id=""),
                            job=owner_side_job, messenger=m4, voice=mock.Mock(), log=lambda *a, **k: None,
                        )
                        ti4.send(img, "主人触发截图", urgent=False, mark="l4")
                        self.assertEqual(m4.send_image.call_count, 1)
                finally:
                    butler.configure_state(old_state)

    def test_project_ask_four_way_quiet_control_matrix(self):
        """Regression for T159 #4188: real project_ask -> defer_checkpoint_question -> deliver_checkpoint_questions
        4-way matrix (side-bg quiet, main-bg quiet, side-owner quiet, side-bg quiet-off)."""
        cases = [
            # (case_name, lane, message_id, side_quiet_env, expected_top_calls)
            ("side_bg_quiet", "side", f"{projects.WAKE_PREFIX}projask01-1", "1", 0),
            ("main_bg_quiet", "main", f"{projects.WAKE_PREFIX}projask02-1", "1", 1),
            ("side_owner_quiet", "side", "om_owner_proj_ask_3", "1", 1),
            ("side_bg_quiet_off", "side", f"{projects.WAKE_PREFIX}projask04-1", "0", 1),
        ]
        for idx, (name, lane, mid, quiet_env, expected_top) in enumerate(cases, 1):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                pid = f"projask0{idx}"
                _make_project(state, pid, f"专项-{name}", lane=lane)
                lead_tid = projects.lead_topic_id("oc_owner", pid)
                _write_topic(state, lead_tid, project={"id": pid, "role": projects.LEAD}, lane=lane)

                job_id = 500 + idx
                jkey = job_key(mid, job_id)
                cp_path = checkpoint_file(state, jkey)
                upsert_job_record(
                    state, mid,
                    job_id=job_id, message_id=mid, topic_id=lead_tid, chat_id="oc_owner",
                    sender_id="ou_owner" if mid.startswith("om_") else "",
                    status="waiting_user", execution_status="waiting_user", delivery_ok=True,
                )

                top_calls = []

                def fake_publish_card(ctx, chat_id, key, card, on_sent=None, voice=None, about=None):
                    if not str(getattr(ctx, "reply_to_message_id", "") or ""):
                        top_calls.append((chat_id, key))
                    return "om_q_card_" + str(idx)

                messenger = mock.Mock()
                messenger.publish_card.side_effect = fake_publish_card
                harness = SimpleNamespace(
                    spec=SimpleNamespace(name="agy"),
                    voice=SimpleNamespace(safe_key=lambda s: str(s), key=lambda *a: "-".join(map(str, a))),
                )
                logs = []
                runtime = SimpleNamespace(
                    log=lambda msg, *a, **k: logs.append(str(msg)),
                    in_runner=False,
                    runner=None,
                    access=SimpleNamespace(notify_chat=lambda: "", agent_groups=(), feishu_deliverable=lambda *_a, **_kw: True),
                    jobs=SimpleNamespace(by_id={}, find=lambda *a, **k: None, live_job=lambda *a, **k: None),
                )
                cards = SimpleNamespace(set_task_element=lambda *a, **k: False)
                qs = Questions(harness, runtime=runtime, messenger=messenger, cards=cards, enqueue_chat_job=mock.Mock(), precheck=None)

                ctx = _FakeCtx(
                    state_dir=state, profile=mock.Mock(), reply_to_message_id="",
                    topic_id=lead_tid, chat_id="oc_owner",
                )
                job = SimpleNamespace(
                    job_id=job_id, key=jkey, message_id=mid, topic_id=lead_tid, chat_id="oc_owner",
                    sender_id="ou_owner" if mid.startswith("om_") else "",
                    checkpoint_path=str(cp_path), checkpoint_question_deferred=False,
                    checkpoint_question_error="", trace_lock=threading.RLock(),
                    progress=None, cancel_event=threading.Event(),
                )
                env = SimpleNamespace(state_dir=str(state), chat=lambda: "oc_owner")
                req = SimpleNamespace(
                    id=f"req-ask-{idx}", job_key=jkey,
                    args={"summary": "需要确认方案", "questions": [{"id": "q1", "header": "方案", "kind": "owner_asked", "question": "选 A 还是 B？"}]},
                )

                env_vars = {"COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_SIDE_QUIET": quiet_env}
                with mock.patch.dict(os.environ, env_vars, clear=False):
                    old_state = butler._state
                    butler.configure_state(state)
                    try:
                        with mock.patch("covey.core.lanes.in_quiet_window", return_value=(quiet_env == "1")), \
                             mock.patch("covey.app.butler.butler_topics.lead_of", return_value=(pid, projects.read_record(state, pid))):
                            ask_res = project_tools.project_ask(env, req)
                            self.assertTrue(ask_res["ok"])
                            cp = read_checkpoint(cp_path)
                            self.assertEqual(cp.get("origin"), "project_ask")
                            qs.defer_checkpoint_question(ctx, job, cp["questions"], origin="project_ask")
                            delivered_ok = qs.deliver_checkpoint_questions(ctx, job, use_result_card=False)
                            self.assertTrue(delivered_ok)
                            self.assertEqual(len(top_calls), expected_top)

                            rows = directory_store(state / "questions").query(job_id=job_id, topic_id=lead_tid)
                            self.assertEqual(len(rows), 1)
                            saved_q = rows[0][1]
                            self.assertEqual(saved_q["status"], "pending")
                            self.assertFalse(saved_q["display_pending"])
                            self.assertTrue(saved_q["body_delivery_confirmed"])
                            pending = qs.pending_questions(ctx, "oc_owner")
                            self.assertEqual(len(pending), 1)
                            self.assertEqual(pending[0]["token"], saved_q["token"])
                            if expected_top == 0:
                                self.assertTrue(saved_q.get("dm_suppressed"))
                            else:
                                self.assertFalse(saved_q.get("dm_suppressed"))
                    finally:
                        butler.configure_state(old_state)

    def test_codex_native_paused_question_four_way_matrix_and_answer_continuation(self):
        """Regression for T159 #4204: Codex native paused question (standalone_question / paused_question_delivery)
        4-way matrix asserting both body & form DM top calls (0/1/1/1), history persistence, and answer continuation."""
        cases = [
            ("side_bg_quiet", "side", f"{projects.WAKE_PREFIX}projcdx01-1", "1", 0),
            ("main_bg_quiet", "main", f"{projects.WAKE_PREFIX}projcdx02-1", "1", 1),
            ("side_owner_quiet", "side", "om_owner_codex_3", "1", 1),
            ("side_bg_quiet_off", "side", f"{projects.WAKE_PREFIX}projcdx04-1", "0", 1),
        ]
        for idx, (name, lane, mid, quiet_env, expected_top) in enumerate(cases, 1):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                state = Path(tmp)
                pid = f"projcdx0{idx}"
                _make_project(state, pid, f"Codex专项-{name}", lane=lane)
                lead_tid = projects.lead_topic_id("oc_owner", pid)
                _write_topic(state, lead_tid, project={"id": pid, "role": projects.LEAD}, lane=lane)

                job_id = 600 + idx
                jkey = job_key(mid, job_id)
                history_path = state / "topics" / lead_tid / "history.jsonl"
                cp_path = checkpoint_file(state, jkey)
                upsert_job_record(
                    state, mid,
                    job_id=job_id, message_id=mid, topic_id=lead_tid, chat_id="oc_owner",
                    sender_id="ou_owner" if mid.startswith("om_") else "",
                    status="running", model="gpt-5.4", effort="high", model_settings_snapshot=True,
                )

                body_top_calls = []
                form_top_calls = []
                continued_jobs = []

                def fake_send_text(target_ctx, chat_id, text, key, **kwargs):
                    if not str(getattr(target_ctx, "reply_to_message_id", "") or ""):
                        body_top_calls.append((chat_id, key, text))
                    return f"om_body_{idx}"

                def fake_publish_card(target_ctx, chat_id, key, card, on_sent=None, voice=None, about=None):
                    if not str(getattr(target_ctx, "reply_to_message_id", "") or ""):
                        form_top_calls.append((chat_id, key))
                    return f"om_cdx_card_{idx}"

                def fake_record_job_state(c, j, status, status_message, **fields):
                    upsert_job_record(c.state_dir, j.message_id, status=status, status_message=status_message, **fields)

                def fake_enqueue(target_ctx, prompt, chat_id, msg_id, **kwargs):
                    cont = SimpleNamespace(job_id=900 + idx, message_id=msg_id, prompt=prompt, kwargs=kwargs)
                    continued_jobs.append(cont)
                    return cont

                messenger = mock.Mock()
                messenger.publish_card.side_effect = fake_publish_card
                harness = SimpleNamespace(
                    spec=SimpleNamespace(name="codex", idempotency_prefix="codex", native_default_model=""),
                    voice=SimpleNamespace(safe_key=lambda s: str(s), key=lambda *a: "-".join(map(str, a))),
                    topic_record=lambda *a, **k: {"model": "gpt-5.4", "effort": "high", "model_settings_snapshot": True},
                    backend=SimpleNamespace(),
                )
                logs = []
                runtime = SimpleNamespace(
                    log=lambda msg, *a, **k: logs.append(str(msg)),
                    in_runner=False,
                    runner=None,
                    access=SimpleNamespace(notify_chat=lambda: "", agent_groups=(), feishu_deliverable=lambda *_a, **_kw: True),
                    jobs=SimpleNamespace(by_id={}, find=lambda *a, **k: None, live_job=lambda *a, **k: None),
                )
                cards = SimpleNamespace(
                    render_stream_final=lambda j, text, status="": {"text": text, "status": status},
                    exceeds_stream_card_limit=lambda card: False,
                    set_task_element=lambda *a, **k: False,
                    stream=SimpleNamespace(element_id="el_stream"),
                )
                artifacts = SimpleNamespace(
                    send_result_file=lambda *a, **k: False,
                    note_delivery=lambda *a, **k: None,
                )
                steering = SimpleNamespace(
                    close_task_controls=lambda *a, **k: None,
                    drain_pending_supplements=lambda *a, **k: None,
                )
                qs = Questions(harness, runtime=runtime, messenger=messenger, cards=cards, enqueue_chat_job=fake_enqueue, precheck=None)

                ctx = _FakeCtx(
                    state_dir=state, profile=mock.Mock(), reply_to_message_id="",
                    topic_id=lead_tid, chat_id="oc_owner", history_path=history_path,
                )
                job = SimpleNamespace(
                    job_id=job_id, key=jkey, message_id=mid, topic_id=lead_tid, chat_id="oc_owner",
                    sender_id="ou_owner" if mid.startswith("om_") else "",
                    checkpoint_path=str(cp_path), checkpoint_question_deferred=False,
                    checkpoint_question_error="", checkpoint_question_registration_pending=False,
                    checkpoint_question_stopped=False, trace_lock=threading.RLock(),
                    progress=None, cancel_event=threading.Event(),
                    paused_question_delivery={"request_id": f"req-cdx-{idx}", "run_id": f"run-cdx-{idx}",
                                              "generation": 1, "version": 1},
                    timings={}, answer_finalized=False, supplements=[], turn_source="",
                    reaction_message="", retry_of="", card_message_id="", harness_id="codex",
                )
                turn = SimpleNamespace(
                    status="waiting_user",
                    status_message="等待你回答问题",
                    final_text="请确认是否采用方案 A？",
                    allow_resume=True,
                    verified_delivery=None,
                    verified_outcome=None,
                    outcome=None,
                )

                env_vars = {"COVEY_PROJECTS": "1", "COVEY_BUTLER": "1", "COVEY_SIDE_QUIET": quiet_env}
                with mock.patch.dict(os.environ, env_vars, clear=False):
                    old_state = butler._state
                    butler.configure_state(state)
                    try:
                        with mock.patch("covey.core.lanes.in_quiet_window", return_value=(quiet_env == "1")):
                            qs.defer_checkpoint_question(
                                ctx, job,
                                [{"id": "q_0", "header": "方案", "question": "采用方案 A 还是 B？",
                                  "options": [{"label": "方案 A", "description": "推荐"}, {"label": "方案 B", "description": "备选"}]}],
                            )
                            td = TurnDelivery(
                                job, ctx, turn, prefix="codex", cards=cards, runtime=runtime,
                                artifacts=artifacts, questions=qs, steering=steering,
                                record_job_state=fake_record_job_state, send_text=fake_send_text,
                            )
                            td.deliver(None)

                            self.assertEqual(len(body_top_calls), expected_top, f"logs={logs}")
                            self.assertEqual(len(form_top_calls), expected_top, f"logs={logs}")
                            self.assertEqual(turn.status, "waiting_user")
                            # History always preserves the paused question body for web & topic view
                            self.assertTrue(history_path.exists())
                            self.assertIn("请确认是否采用方案 A", history_path.read_text(encoding="utf-8"))

                            rows = directory_store(state / "questions").query(job_id=job_id, topic_id=lead_tid)
                            self.assertEqual(len(rows), 1)
                            saved_q = rows[0][1]
                            self.assertEqual(saved_q["status"], "pending")
                            self.assertFalse(saved_q["display_pending"])
                            self.assertTrue(saved_q["body_delivery_confirmed"])

                            # For side-lane suppressed case, verify answering transitions state & queues continuation
                            if expected_top == 0:
                                self.assertTrue(saved_q.get("dm_suppressed"))
                                qs.submit_answer(ctx, "oc_owner", saved_q["token"], {"answer_0": "方案 A"}, f"ev-cdx-{idx}")
                                updated_q = directory_store(state / "questions").query(job_id=job_id, topic_id=lead_tid)[0][1]
                                self.assertEqual(updated_q["status"], "answered")
                                self.assertEqual(len(continued_jobs), 1)
                                self.assertIn("方案 A", continued_jobs[0].prompt)
                    finally:
                        butler.configure_state(old_state)


class ContextInjectionAndWebContractTest(unittest.TestCase):
    """Per-turn lane prompt injection and web project_lane op contract."""

    def test_turn_lane_note_and_butler_root_exemption(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projm1", "主线", lane="main", threads=["t_m"])
            _make_project(state, "projs1", "副线", lane="side", threads=["t_s"])
            _write_topic(state, "t_m", project={"id": "projm1", "role": projects.MEMBER}, lane="main")
            _write_topic(state, "t_s", project={"id": "projs1", "role": projects.MEMBER}, lane="side")

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_PROJECTS": "1", "COVEY_FEISHU_QUIET": "0"}):
                note_m = lane_routing.turn_lane_note(state, "t_m", chat_id="oc_owner")
                note_s = lane_routing.turn_lane_note(state, "t_s", chat_id="oc_owner")
                self.assertIn("主线（main）", note_m)
                self.assertIn("副线（side）", note_s)
                self.assertIn("单步收尾", note_s)
                # Butler root topic gets no lane note
                butler_tid = butler.butler_topic_id("oc_owner")
                self.assertEqual(lane_routing.turn_lane_note(state, butler_tid, chat_id="oc_owner"), "")

    def test_web_ops_project_lane_and_kinds(self):
        self.assertIn("project_lane", web_sync.KINDS)
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projweb1", "网页专项", lane="side", threads=["t_w1"])
            _write_topic(state, "t_w1", project={"id": "projweb1", "role": projects.MEMBER}, lane="side")

            env = SimpleNamespace(
                state_dir=str(state),
                runtime=SimpleNamespace(
                    owner_open_id="ou_owner",
                    access=SimpleNamespace(owner_id=lambda: "ou_owner", owner_chat=lambda: "oc_owner", owner_space=lambda: "oc_owner", is_owner=lambda uid: uid == "ou_owner"),
                    log=lambda *a: None,
                ),
            )
            ops = Ops(env=env)
            with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_SIDE_QUIET": "1"}):
                status, msg = ops.run({"kind": "project_lane", "project_key": "projweb1", "payload": {"lane": "main"}})
                self.assertEqual(status, "done")
                self.assertIn("主线", msg)
                self.assertEqual(projects.lane_of(projects.read_record(state, "projweb1")), lanes.MAIN)
                self.assertEqual(topic_lane(state, "t_w1"), lanes.MAIN)

                status_bad, _ = ops.run({"kind": "project_lane", "project_key": "projweb1", "payload": {"lane": "invalid"}})
                self.assertEqual(status_bad, "failed")

    def test_disabled_hides_web_ops_and_rejects_lane_writes(self):
        """Regression for blocker 2: when COVEY_SIDE_QUIET is off, WebSettings omits project_lane and writes fail."""
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            _make_project(state, "projoff1", "关闭开关专项", lane="side", threads=["t_off1"])
            _write_topic(state, "t_off1", project={"id": "projoff1", "role": projects.MEMBER}, lane="side")

            env = SimpleNamespace(
                state_dir=str(state),
                chat=lambda: "oc_owner",
                topics=SimpleNamespace(apps=lambda: {}),
                runtime=SimpleNamespace(
                    owner_open_id="ou_owner",
                    access=SimpleNamespace(owner_id=lambda: "ou_owner", owner_chat=lambda: "oc_owner", owner_space=lambda: "oc_owner", is_owner=lambda uid: uid == "ou_owner", app_id=""),
                    log=lambda *a: None,
                ),
            )
            ops = Ops(env=env)
            ws = WebSettings(env)

            with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_SIDE_QUIET": "0"}, clear=False):
                with mock.patch.object(ws, "context", return_value=_FakeCtx(state_dir=state, profile=mock.Mock())), \
                     mock.patch.object(ws, "apps", return_value={}), \
                     mock.patch.object(ws, "choices", return_value=[]), \
                     mock.patch.object(ws, "proxy_panel", return_value=None), \
                     mock.patch("covey.app.web.web_settings.web_tabs", return_value=()), \
                     mock.patch("covey.app.web.web_settings.butler_harness.drawn", return_value=SimpleNamespace()), \
                     mock.patch("covey.app.web.web_settings.butler_settings.load", return_value=SimpleNamespace()), \
                     mock.patch("covey.app.web.web_settings.web_launch.catalog", return_value={}):
                    snap_off = ws.snapshot("oc_owner")
                self.assertNotIn("project_lane", snap_off["ops"])

                # Web op write rejected & disk unchanged
                st, _ = ops.run({"kind": "project_lane", "project_key": "projoff1", "payload": {"lane": "main"}})
                self.assertEqual(st, "failed")
                self.assertEqual(projects.lane_of(projects.read_record(state, "projoff1")), lanes.SIDE)
                self.assertEqual(topic_lane(state, "t_off1"), lanes.SIDE)

                # Butler/lead tool write rejected consistently & disk unchanged
                req = SimpleNamespace(id="r_off", job_key="om_off#1", args={"pid": "projoff1", "lane": "main"})
                with mock.patch("covey.app.butler.butler_topics.lead_of", return_value=None):
                    res = butler_projects.project_lane(env, req)
                self.assertFalse(res["ok"])
                self.assertEqual(projects.lane_of(projects.read_record(state, "projoff1")), lanes.SIDE)

            # When COVEY_SIDE_QUIET=1, WebSettings advertises project_lane
            with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_SIDE_QUIET": "1"}, clear=False):
                with mock.patch.object(ws, "context", return_value=_FakeCtx(state_dir=state, profile=mock.Mock())), \
                     mock.patch.object(ws, "apps", return_value={}), \
                     mock.patch.object(ws, "choices", return_value=[]), \
                     mock.patch.object(ws, "proxy_panel", return_value=None), \
                     mock.patch("covey.app.web.web_settings.web_tabs", return_value=()), \
                     mock.patch("covey.app.web.web_settings.butler_harness.drawn", return_value=SimpleNamespace()), \
                     mock.patch("covey.app.web.web_settings.butler_settings.load", return_value=SimpleNamespace()), \
                     mock.patch("covey.app.web.web_settings.web_launch.catalog", return_value={}):
                    snap_on = ws.snapshot("oc_owner")
                self.assertIn("project_lane", snap_on["ops"])


class LaneQuietConfigTest(unittest.TestCase):
    def test_save_and_load_runtime_override_affects_quiet_window_and_dm_gating(self) -> None:
        from zoneinfo import ZoneInfo

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            mon_1030 = datetime(2026, 6, 1, 10, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
            mon_1400 = datetime(2026, 6, 1, 14, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
            sat_1100 = datetime(2026, 6, 6, 11, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False):
                # Default before saving override: weekday 09:30-18:30
                cfg0 = lanes.load_config(state)
                self.assertTrue(cfg0["enabled"])
                self.assertEqual(cfg0["start"], "09:30")
                self.assertEqual(cfg0["end"], "18:30")
                self.assertEqual(cfg0["days"], [1, 2, 3, 4, 5])
                self.assertTrue(lanes.in_quiet_window(mon_1400, state_dir=state))
                self.assertFalse(lanes.in_quiet_window(sat_1100, state_dir=state))

                # Save custom window: 10:00-12:00 on Mon & Sat
                saved = lanes.save_config(
                    state,
                    enabled=True,
                    start="10:00",
                    end="12:00",
                    days=[1, 6],
                    tz="Asia/Shanghai",
                )
                self.assertEqual(saved["start"], "10:00")
                self.assertEqual(saved["end"], "12:00")
                self.assertEqual(saved["days"], [1, 6])
                self.assertIn("10:00–12:00", saved["summary"])
                self.assertTrue(lanes.in_quiet_window(mon_1030, state_dir=state))
                self.assertFalse(lanes.in_quiet_window(mon_1400, state_dir=state))
                self.assertTrue(lanes.in_quiet_window(sat_1100, state_dir=state))
                self.assertEqual(lanes.quiet_hours_text(state_dir=state), "10:00–12:00")

                # Pause quiet via enabled=False -> always notifies
                paused = lanes.save_config(
                    state,
                    enabled=False,
                    start="10:00",
                    end="12:00",
                    days=[1, 6],
                    tz="Asia/Shanghai",
                )
                self.assertFalse(paused["enabled"])
                self.assertFalse(lanes.in_quiet_window(mon_1030, state_dir=state))
                self.assertFalse(lanes.in_quiet_window(sat_1100, state_dir=state))

                # Validation errors
                with self.assertRaises(ValueError):
                    lanes.save_config(state, enabled=True, start="10:00", end="10:00", days=[1])
                with self.assertRaises(ValueError):
                    lanes.save_config(state, enabled=True, start="bad", end="18:00", days=[1])
                with self.assertRaises(ValueError):
                    lanes.save_config(state, enabled=True, start="09:00", end="18:00", days=[])

            # Master env switch off still disables quiet window even if file has enabled=True
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False):
                lanes.save_config(state, enabled=True, start="09:00", end="18:00", days=[1, 2, 3, 4, 5])
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "0"}, clear=False):
                self.assertFalse(lanes.in_quiet_window(mon_1030, state_dir=state))

    def test_cross_midnight_quiet_window_weekday_attribution(self) -> None:
        """Regression for T159 #4232: cross-midnight window (start > end) must check current day for >= start
        and previous day for < end, including Sun(7) <-> Mon(1) week boundary."""
        from zoneinfo import ZoneInfo

        tz = ZoneInfo("Asia/Shanghai")
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1"}, clear=False):
                # Only Monday 22:00-02:00 (2026-06-01 is Monday, 2026-06-02 is Tuesday)
                lanes.save_config(state, enabled=True, start="22:00", end="02:00", days=[1], tz="Asia/Shanghai")
                self.assertFalse(lanes.in_quiet_window(datetime(2026, 6, 1, 1, 0, tzinfo=tz), state_dir=state))
                self.assertFalse(lanes.in_quiet_window(datetime(2026, 6, 1, 21, 59, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 1, 22, 0, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 1, 23, 59, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 2, 0, 0, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 2, 1, 59, tzinfo=tz), state_dir=state))
                self.assertFalse(lanes.in_quiet_window(datetime(2026, 6, 2, 2, 0, tzinfo=tz), state_dir=state))

                # Sun(7) <-> Mon(1) week boundary: only Sunday 22:00-02:00 (2026-06-07 is Sunday, 2026-06-08 is Monday)
                lanes.save_config(state, enabled=True, start="22:00", end="02:00", days=[7], tz="Asia/Shanghai")
                self.assertFalse(lanes.in_quiet_window(datetime(2026, 6, 7, 1, 0, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 7, 22, 0, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 8, 0, 0, tzinfo=tz), state_dir=state))
                self.assertTrue(lanes.in_quiet_window(datetime(2026, 6, 8, 1, 59, tzinfo=tz), state_dir=state))
                self.assertFalse(lanes.in_quiet_window(datetime(2026, 6, 8, 2, 0, tzinfo=tz), state_dir=state))
                self.assertFalse(lanes.in_quiet_window(datetime(2026, 6, 8, 22, 0, tzinfo=tz), state_dir=state))

    def test_web_settings_lane_quiet_config_and_change(self) -> None:
        from covey.app.web.web_settings import WebSettings

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            env_stub = SimpleNamespace(
                state_dir=state,
                default_workdir=str(state),
                runtime=SimpleNamespace(access=SimpleNamespace(app_id="cli_test"), log=lambda *_a, **_kw: None),
                topics=SimpleNamespace(harnesses={}),
            )
            ws = WebSettings(env_stub)
            ctx = SimpleNamespace(state_dir=state, default_workdir=str(state))

            # Disabled: config() omits lane_quiet and change_lane_quiet rejects
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "0", "COVEY_REVIEW": "0"}, clear=False):
                with mock.patch.object(ws, "topic", return_value={"rows": [], "note": ""}), \
                     mock.patch.object(ws, "council", return_value={"title": "多模型讨论室"}), \
                     mock.patch.object(ws, "panel", return_value=SimpleNamespace(claude_used=lambda *_a, **_kw: None)), \
                     mock.patch("covey.app.web.web_settings.butler.available", return_value=False), \
                     mock.patch("covey.app.web.web_settings.projects.enabled", return_value=False), \
                     mock.patch("covey.app.web.web_settings.settings_rows.config_subtitle", return_value="ok"), \
                     mock.patch("covey.app.web.web_settings.settings_rows.subagent_setting", return_value=SimpleNamespace(key="sub", kind="sub", label="子", current="", text="", editable=False, options=())), \
                     mock.patch("covey.app.web.web_settings.rows_of", return_value=[]):
                    from covey.core import butler_settings
                    cfg_off = ws.config(ctx, butler_settings.load(state), [], "oc_owner")
                self.assertNotIn("lane_quiet", cfg_off)
                with self.assertRaises(ValueError):
                    ws.change_lane_quiet(
                        ctx,
                        {"what": "lane_quiet", "enabled": True, "start": "09:00", "end": "18:00", "days": [1, 2, 3, 4, 5]},
                    )

            # Enabled: config() includes lane_quiet and change_lane_quiet persists
            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_REVIEW": "0"}, clear=False):
                msg = ws.change_lane_quiet(
                    ctx,
                    {"what": "lane_quiet", "enabled": True, "start": "10:00", "end": "17:30", "days": [1, 2, 3, 4, 5, 6]},
                )
                self.assertIn("10:00–17:30", msg)
                with mock.patch.object(ws, "topic", return_value={"rows": [], "note": ""}), \
                     mock.patch.object(ws, "council", return_value={"title": "多模型讨论室"}), \
                     mock.patch.object(ws, "panel", return_value=SimpleNamespace(claude_used=lambda *_a, **_kw: None)), \
                     mock.patch("covey.app.web.web_settings.butler.available", return_value=False), \
                     mock.patch("covey.app.web.web_settings.projects.enabled", return_value=False), \
                     mock.patch("covey.app.web.web_settings.settings_rows.config_subtitle", return_value="ok"), \
                     mock.patch("covey.app.web.web_settings.settings_rows.subagent_setting", return_value=SimpleNamespace(key="sub", kind="sub", label="子", current="", text="", editable=False, options=())), \
                     mock.patch("covey.app.web.web_settings.rows_of", return_value=[]):
                    from covey.core import butler_settings
                    cfg_on = ws.config(ctx, butler_settings.load(state), [], "oc_owner")
                self.assertIn("lane_quiet", cfg_on)
                self.assertEqual(cfg_on["lane_quiet"]["start"], "10:00")
                self.assertEqual(cfg_on["lane_quiet"]["end"], "17:30")
                self.assertEqual(cfg_on["lane_quiet"]["days"], [1, 2, 3, 4, 5, 6])


class FeishuResponseOnlyModeTest(unittest.TestCase):
    def test_runtime_toggle_overrides_feishu_quiet_and_persists_in_web_settings(self) -> None:
        from covey.app.web.web_settings import WebSettings
        from covey.core import placement

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            env_stub = SimpleNamespace(
                state_dir=state,
                default_workdir=str(state),
                runtime=SimpleNamespace(access=SimpleNamespace(app_id="cli_test"), log=lambda *_a, **_kw: None),
                topics=SimpleNamespace(harnesses={}),
            )
            ws = WebSettings(env_stub)
            ctx = SimpleNamespace(state_dir=state, default_workdir=str(state))

            with mock.patch.dict(os.environ, {"COVEY_SIDE_QUIET": "1", "COVEY_FEISHU_QUIET": "0", "COVEY_REVIEW": "0"}, clear=False):
                self.assertFalse(placement.feishu_quiet(state))
                msg = ws.change_lane_quiet(
                    ctx,
                    {
                        "what": "lane_quiet",
                        "enabled": True,
                        "start": "09:30",
                        "end": "18:30",
                        "days": [1, 2, 3, 4, 5],
                        "feishu_response_only": True,
                    },
                )
                self.assertIn("飞书仅需回应时提醒", msg)
                self.assertTrue(placement.feishu_quiet(state))

                # Turning off overrides even when COVEY_FEISHU_QUIET=1
                with mock.patch.dict(os.environ, {"COVEY_FEISHU_QUIET": "1"}, clear=False):
                    ws.change_lane_quiet(
                        ctx,
                        {
                            "what": "lane_quiet",
                            "enabled": True,
                            "start": "09:30",
                            "end": "18:30",
                            "days": [1, 2, 3, 4, 5],
                            "feishu_response_only": False,
                        },
                    )
                    self.assertFalse(placement.feishu_quiet(state))

    def test_proactive_non_response_push_paths_suppressed_under_feishu_response_only(self) -> None:
        from covey.app.butler import butler_relay
        from covey.app.nodes import node_alerts
        from covey.app.panels import digest
        from covey.app.project import tidy_proposals, tidy_run
        from covey.app.turns import turn_images
        from covey.core.state import read_object

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            lanes.save_config(
                state,
                enabled=False,
                start="09:30",
                end="18:30",
                days=[1, 2, 3, 4, 5],
                feishu_response_only=True,
            )
            ctx = SimpleNamespace(state_dir=state, profile="p", reply_to_message_id="om_thread_1")
            sent_calls: list[tuple] = []
            messenger = SimpleNamespace(
                send_message=lambda *a, **kw: sent_calls.append(("msg", a, kw)) or True,
                send_image=lambda *a, **kw: sent_calls.append(("img", a, kw)) or "om_img",
            )
            runtime = SimpleNamespace(log=lambda *_a, **_kw: None)
            voice = SimpleNamespace(key=lambda *a: "-".join(str(x) for x in a), safe_key=lambda k: k)

            # 1. turn_images: non-Feishu (web-...) suppressed even when urgent=True; om_... allowed
            img_file = state / "pic.png"
            img_file.write_bytes(b"png")
            web_job = SimpleNamespace(job_id=1, message_id="web-1", chat_id="oc_1", topic_id="t1")
            ti_web = turn_images.TurnImages(ctx, web_job, messenger=messenger, voice=voice, log=runtime.log)
            ti_web.send(img_file, "截图", True, "m1")
            self.assertEqual(sent_calls, [])

            om_job = SimpleNamespace(job_id=2, message_id="om_owner_1", chat_id="oc_1", topic_id="t1")
            ti_om = turn_images.TurnImages(ctx, om_job, messenger=messenger, voice=voice, log=runtime.log)
            ti_om.send(img_file, "截图", False, "m2")
            self.assertEqual(len(sent_calls), 2)
            sent_calls.clear()

            # 2. digest.send: pure informational digest suppressed; evening digest with OPEN memory candidates delivered
            dg = digest.Digest(runtime=runtime, messenger=messenger, voice=voice)
            saved_slots: list[dict] = []
            dg.save = lambda _ctx, **kw: saved_slots.append(kw)
            dg.send(
                ctx,
                100.0,
                {"chat_id": "oc_1", "text": "汇总", "key": "k", "view": {"done": [{"title": "x"}]}, "card": {}, "tries": 0},
                100.0,
            )
            self.assertEqual(sent_calls, [])
            self.assertTrue(saved_slots and saved_slots[-1].get("pending") is None)

            # Evening digest containing an interactive action button (e.g. worktrees 清掉) MUST be delivered
            import json
            remember_view = {
                "slot": 200.0,
                "since": 100.0,
                "waiting": [],
                "stale": [],
                "running": [],
                "done": [],
                "worktrees": {"count": 2, "bytes": 1024 * 1024, "cleanable": 2},
            }
            remember_card = digest.digest_card(remember_view)
            dg.send(
                ctx,
                200.0,
                {"chat_id": "oc_1", "text": "晚间汇总", "key": "k2", "view": remember_view, "card": remember_card, "tries": 0},
                200.0,
            )
            self.assertEqual(len(sent_calls), 1)
            sent_card_json = json.dumps(sent_calls[0][2].get("card") or {}, ensure_ascii=False)
            self.assertIn("清掉", sent_card_json)
            sent_calls.clear()

            # 3. tidy_proposals.send_proposal & tidy_run.send_tidy: suppressed in Feishu,
            #    AND web-only real-time CREATE proposal stays visible in waiting() and decidable via TidyWeb.decide()
            from covey.app.project import tidy_clicks, tidy_state, tidy_web
            from covey.core import project_proposals
            words_stub = SimpleNamespace(
                topic_rows=lambda *_a, **_kw: [],
                row_item=lambda _ctx, rec: {
                    "id": rec["id"],
                    "kind": rec["kind"],
                    "tag": "新建",
                    "verb": "建专项",
                    "headline": rec.get("name", ""),
                    "from": "",
                    "topics": [],
                },
            )
            tp = tidy_proposals.ProposalCards(runtime, messenger, voice, SimpleNamespace(), words_stub, SimpleNamespace())
            t_a, t_b = "a" * 64, "b" * 64
            saved_prop, _ = project_proposals.put_proposal(
                state,
                {
                    "id": "a1b2c3d4e5f60718",
                    "kind": project_proposals.CREATE,
                    "name": "新专项提议",
                    "topics": [t_a, t_b],
                    "state": project_proposals.OPEN,
                    "created_at": 1000.0,
                },
            )
            self.assertEqual(tp.send_proposal(ctx, "oc_1", saved_prop), "")
            self.assertEqual(sent_calls, [])
            # Visible in project_proposals.waiting() and TidyWeb.web_view()
            waiting_ids = [r["id"] for r in project_proposals.waiting(state)]
            self.assertIn(saved_prop["id"], waiting_ids)

            shared = tidy_state.TidyState()
            tr = tidy_run.Runs(runtime, messenger, voice, SimpleNamespace(), shared, words_stub, SimpleNamespace(), tp)
            clicks = tidy_clicks.Clicks(runtime, messenger, voice, shared, words_stub, SimpleNamespace(), tp, tr)
            web_env = SimpleNamespace(state_dir=state, profile="p")
            web_runtime = SimpleNamespace(
                log=runtime.log,
                access=SimpleNamespace(notify_chat=lambda: "oc_1", owner_chat=lambda: "oc_1", owner_space=lambda: "oc_1"),
            )
            tw = tidy_web.WebSide(web_runtime, web_env, shared, words_stub, clicks)
            with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TIDY": "suggest"}):
                view_before = tw.view()
                self.assertIsNotNone(view_before)
                self.assertEqual([p["id"] for p in view_before["proposals"]], [saved_prop["id"]])

                # Decidable on web ("decline") -> persists DECLINED without needing a Feishu card or tidy run
                ok, msg = tw.decide(saved_prop["id"], "decline")
                self.assertTrue(ok, msg)
                after_prop = project_proposals.read_proposal(state, saved_prop["id"])
                self.assertEqual(after_prop.get("state"), project_proposals.DECLINED)
                self.assertEqual(sent_calls, [])

                # Re-reading web panel within 24h retains the decided result
                view_after = tw.view()
                self.assertIsNotNone(view_after)
                after_rows = {p["id"]: p for p in view_after["proposals"]}
                self.assertIn(saved_prop["id"], after_rows)
                self.assertEqual(after_rows[saved_prop["id"]]["state"], "declined")
                self.assertEqual(after_rows[saved_prop["id"]]["project"], "")

            self.assertEqual(tr.send_tidy(ctx, "oc_1", "run1", {}), "")
            self.assertEqual(sent_calls, [])

            # 4. node_alerts.send: suppressed and marked unsent/feishu_quiet
            na = node_alerts.NodeAlerts(runtime, messenger, voice)
            alert_path = state / "alert.json"
            na.send(ctx, alert_path, {"event": {"alias": "n1", "rule": "cpu"}, "key": "a1"})
            self.assertEqual(sent_calls, [])
            saved_alert = read_object(alert_path)
            self.assertEqual(saved_alert.get("state"), "unsent")
            self.assertEqual(saved_alert.get("why"), "feishu_quiet")

            # 5. butler_relay.after_turn: awaited DONE relay suppressed for web-initiated turn
            delivery = SimpleNamespace(
                ctx=ctx,
                job=SimpleNamespace(job_id=9, message_id="web-9", chat_id="oc_1", topic_id="t9"),
                turn=SimpleNamespace(status="done", verified_delivery=SimpleNamespace(text="done")),
                retry=None,
                runtime=runtime,
                cards=SimpleNamespace(harness=None),
                artifacts=SimpleNamespace(),
            )
            fake_plan = SimpleNamespace(row=SimpleNamespace(question_copy="top", conclusion="", stop=""))
            with mock.patch("covey.app.butler.butler_relay.placement.plan", return_value=fake_plan), \
                 mock.patch("covey.app.butler.butler_relay.outcome_of", return_value=butler_relay.DONE), \
                 mock.patch("covey.app.butler.butler_relay.awaited_target", return_value=("t0", "om_0")), \
                 mock.patch("covey.app.butler.butler_relay.relay") as mock_relay:
                res = butler_relay.after_turn(delivery, True, "done", messenger=messenger, profile="p", voice=voice)
            self.assertIsNone(res)
            mock_relay.assert_not_called()

    def test_feishu_quiet_tidy_proposals_keep_24h_decided_results_and_project_link_on_web(self) -> None:
        """Under feishu_response_only, both real-time and scheduled-batch CREATE proposals stay visible for 24h after
        accept/decline on web, and accepted rows retain the project id for the 去专项 link."""
        import time
        from covey.app.project import tidy_clicks, tidy_proposals, tidy_run, tidy_state, tidy_web
        from covey.core import project_proposals

        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            lanes.save_config(
                state,
                enabled=False,
                start="09:30",
                end="18:30",
                days=[1, 2, 3, 4, 5],
                feishu_response_only=True,
            )
            ctx = SimpleNamespace(state_dir=state, profile="p", model="", effort="", service_tier="", sandbox_mode="", fast_mode=None, work_mode="", model_settings_snapshot=lambda: {})
            sent_calls = []
            messenger = SimpleNamespace(
                send_message=lambda *a, **kw: (sent_calls.append((a, kw)), True)[1],
                patch_card=lambda *a, **kw: True,
            )
            voice = SimpleNamespace(key=lambda *a: ":".join(str(x) for x in a), safe_key=lambda k: k)
            runtime = SimpleNamespace(
                log=lambda *_a, **_kw: None,
                access=SimpleNamespace(notify_chat=lambda: "oc_1", owner_chat=lambda: "oc_1", owner_space=lambda: "oc_1"),
            )
            words_stub = SimpleNamespace(
                topic_rows=lambda *_a, **_kw: [],
                row_item=lambda _ctx, rec: {
                    "id": rec["id"],
                    "kind": rec["kind"],
                    "tag": "新建",
                    "verb": "建专项",
                    "headline": f"新建专项「{rec.get('name', '')}」",
                    "from": "",
                    "topics": [],
                },
                line=lambda *_a, **_kw: "line",
            )

            def fake_create(_ctx, chat, rec, **_kw):
                proj_rec = projects.new_record(chat_id=chat, name=rec.get("name") or "新专项")
                created, _ = projects.create(state, proj_rec)
                return created["id"]

            applier_stub = SimpleNamespace(create=fake_create)
            shared = tidy_state.TidyState()
            tp = tidy_proposals.ProposalCards(runtime, messenger, voice, SimpleNamespace(), words_stub, applier_stub)
            tr = tidy_run.Runs(runtime, messenger, voice, SimpleNamespace(), shared, words_stub, applier_stub, tp)
            clicks = tidy_clicks.Clicks(runtime, messenger, voice, shared, words_stub, applier_stub, tp, tr)
            tw = tidy_web.WebSide(runtime, SimpleNamespace(state_dir=state, profile="p"), shared, words_stub, clicks)

            with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1", "COVEY_PROJECT_TIDY": "suggest"}), \
                 mock.patch("covey.app.project.tidy_proposals.quiet_hours.quiet", return_value=False), \
                 mock.patch.object(tp, "gists", return_value=None):
                # 1. Real-time CREATE proposal -> accept ("ok") -> 24h decided result + 去专项 project link
                rt_ok_id = "1111222233334444"
                rt_ok, _ = project_proposals.put_proposal(
                    state,
                    {
                        "id": rt_ok_id,
                        "kind": project_proposals.CREATE,
                        "name": "实时接受专项",
                        "topics": ["1" * 64, "2" * 64],
                        "state": project_proposals.OPEN,
                        "created_at": 1000.0,
                    },
                )
                self.assertEqual(tp.send_proposal(ctx, "oc_1", rt_ok), "")
                self.assertEqual(sent_calls, [])
                ok, msg = tw.decide(rt_ok_id, "ok")
                self.assertTrue(ok, msg)
                rt_ok_saved = project_proposals.read_proposal(state, rt_ok_id)
                self.assertEqual(rt_ok_saved.get("state"), project_proposals.DONE)
                rt_ok_proj = rt_ok_saved.get("project_made") or ""
                self.assertTrue(rt_ok_proj)

                # 2. Real-time CREATE proposal -> decline ("decline") -> 24h decided result
                rt_no_id = "2222333344445555"
                rt_no, _ = project_proposals.put_proposal(
                    state,
                    {
                        "id": rt_no_id,
                        "kind": project_proposals.CREATE,
                        "name": "实时拒绝专项",
                        "topics": ["3" * 64, "4" * 64],
                        "state": project_proposals.OPEN,
                        "created_at": 1001.0,
                    },
                )
                self.assertEqual(tp.send_proposal(ctx, "oc_1", rt_no), "")
                ok, msg = tw.decide(rt_no_id, "decline")
                self.assertTrue(ok, msg)

                # 3. Scheduled-batch CREATE proposals (via tidy_run.settle + send_tidy) -> accept & decline
                run_view = {"run": "run-batch-1", "state": "running", "did": [], "rows": [], "skipped": []}
                run_record = {"run": "run-batch-1", "chat_id": "oc_1", "origin": "scheduled", "started_at": time.time(), "view": run_view}
                run_record["message_id"] = tr.send_tidy(ctx, "oc_1", "run-batch-1", run_view)
                self.assertEqual(run_record["message_id"], "")
                tr.save_run(state, run_record)

                batch_ok_id = "3333444455556666"
                batch_no_id = "4444555566667777"
                tr.settle(
                    ctx,
                    "oc_1",
                    run_record,
                    [
                        {
                            "id": batch_ok_id,
                            "kind": project_proposals.CREATE,
                            "name": "批次接受专项",
                            "topics": ["5" * 64, "6" * 64],
                            "confidence": 0.9,
                            "state": project_proposals.OPEN,
                            "created_at": 1002.0,
                        },
                        {
                            "id": batch_no_id,
                            "kind": project_proposals.CREATE,
                            "name": "批次拒绝专项",
                            "topics": ["7" * 64, "8" * 64],
                            "confidence": 0.9,
                            "state": project_proposals.OPEN,
                            "created_at": 1003.0,
                        },
                    ],
                )
                self.assertEqual(sent_calls, [])

                ok, msg = tw.decide(batch_ok_id, "ok")
                self.assertTrue(ok, msg)
                batch_ok_proj = project_proposals.read_proposal(state, batch_ok_id).get("project_made") or ""
                self.assertTrue(batch_ok_proj)

                ok, msg = tw.decide(batch_no_id, "decline")
                self.assertTrue(ok, msg)
                self.assertEqual(sent_calls, [])

                # Re-read web panel within 24h: all 4 decided items (2 real-time + 2 scheduled-batch) remain visible,
                # and both accepted rows retain their project id for 去专项.
                view_after = tw.view()
                self.assertIsNotNone(view_after)
                by_id = {p["id"]: p for p in view_after["proposals"]}
                self.assertEqual(set(by_id.keys()), {rt_ok_id, rt_no_id, batch_ok_id, batch_no_id})
                self.assertEqual((by_id[rt_ok_id]["state"], by_id[rt_ok_id]["project"]), ("done", rt_ok_proj))
                self.assertEqual((by_id[rt_no_id]["state"], by_id[rt_no_id]["project"]), ("declined", ""))
                self.assertEqual((by_id[batch_ok_id]["state"], by_id[batch_ok_id]["project"]), ("done", batch_ok_proj))
                self.assertEqual((by_id[batch_no_id]["state"], by_id[batch_no_id]["project"]), ("declined", ""))

                # Past 24h window: decided results expire cleanly
                view_expired = tw.view(now=time.time() + (tidy_web.WEB_DECIDED_HOURS + 1) * 3600)
                self.assertEqual(view_expired["proposals"], [])

    def test_replace_card_preserves_turn_source_and_terminal_notices_respect_side_quiet(self):
        from covey.app.clicks.task_card import StreamingCard
        from covey.app.turns.turn_delivery import TurnDelivery
        from covey.core import turn_source
        from covey.core.jobs import BridgeReplyJob

        seen_sources = []

        def fake_create(_profile, replacement_job, _content, **_kw):
            seen_sources.append(getattr(replacement_job, "turn_source", None))
            return None

        sc = StreamingCard(
            idempotency_prefix="p",
            default_title="t",
            element_id="e",
            progress_factory=mock.Mock(),
            log=lambda _m: None,
            safe_idempotency_key=lambda s: s,
            send_text_message=mock.Mock(),
            compact_text=lambda s, _n=0: s,
            messenger=mock.Mock(),
            send_card=mock.Mock(),
            suppress_top=lambda _j: False,
        )
        job = BridgeReplyJob(
            job_id=501, user_text="x", chat_id="oc_dm", message_id="web-handover-1",
            timeout=60, topic_id="t" * 32, sender_id="ou_owner", reply_to_message_id="",
        )
        job.turn_source = {"kind": turn_source.HANDOVER, "asserted_by": "butler", "topic_id": "s" * 32}
        with mock.patch.object(StreamingCard, "create", side_effect=fake_create):
            sc.replace_card(None, job, "body", "reason", "p")
        self.assertEqual(seen_sources, [job.turn_source])

        sent = []
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, profile=None, topic_id=job.topic_id, reply_to_message_id="")
            td = TurnDelivery.__new__(TurnDelivery)
            td.ctx = ctx
            td.job = job
            td.turn = SimpleNamespace(status="failed", status_message="fail", final_text="x", outcome=None)
            td.prefix = "p"
            td.silent = True
            td.web_only = False
            td.external_channel = False
            td.in_place = False
            td.cut = False
            td.retry = None
            td.answer_message = ""
            td.listed = False
            td.cards = SimpleNamespace(
                exceeds_stream_card_limit=lambda _c: False,
                render_stream_final=lambda *a, **kw: "card",
                finish_result_controls=lambda *a, **kw: None,
                close_streaming_reply=lambda *a, **kw: None,
            )
            td.runtime = SimpleNamespace(log=lambda *_a: None)
            td.record_job_state = lambda *a, **kw: None
            td.send_text = lambda *a, **kw: sent.append(a) or True
            td.bare = lambda: False
            td.refused = lambda: False
            td.notice_words = lambda: "fail"
            td._paint = lambda *a, **kw: True
            job.progress = SimpleNamespace(card_id="c1", message_id="m1")
            with mock.patch("covey.app.lane_routing.should_suppress_dm", return_value=True), \
                 mock.patch("covey.core.placement.quiet", return_value=False), \
                 mock.patch("covey.app.turns.turn_delivery.butler_reply.show_dropped", return_value=False):
                td.finish_card(True, "failed", "card", False, False)
            self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
