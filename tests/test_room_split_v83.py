"""v83 纯管家与全部动态拆分后端边界单测：
覆盖契约版本 83、is_butler_root_or_track、turn_project_key 冻结与历史回填（升降级/成员进出）、
多轨并行槽归一、飞书路由按最终目标定 home_room、told_already 与网页 feishu_deduped 解耦、
web_only 无 relays/ 完整 feed_scopes、opened/ 清空后 handoff_ref 永久配对，以及 Ops.say target_room/source_op。"""
from __future__ import annotations

import datetime
import json
import shutil
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from support.records import write_job, write_topic

from covey.app.butler import butler_handoff
from covey.app.project import project_lead, project_loop, project_tools
from covey.app.submission import Submission
from covey.app.web import web_collect as app_collect, web_ops, web_room
from covey.core import butler, butler_opened, butler_tracks, projects, web_sync
from covey.core.history_storage import append_history, recent_history
from covey.core.jobs import find_job_record, job_path, record_bridge_job_state
from covey.core.state import write_json
from covey.core.topics import set_topic_project

from test_project_lead import CHAT, LEAD, PID
from test_web_sync import BUTLER, OTHER, T0, TOPIC, WebCase


def _iso(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).isoformat(timespec="seconds")


def _hist_at(path: Path, role: str, content: str, ts: float, **extra) -> None:
    row = {"time": _iso(ts), "role": role, "content": content, **extra}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")


def _job_at(state: Path, key: str, *, ts_start: float, ts_end: float, **fields) -> dict:
    rec = write_job(state, key, **fields)
    rec["created_at"] = _iso(ts_start)
    rec["updated_at"] = _iso(ts_end)
    rec["timings"] = {"backend_started": ts_start, "backend_ended": ts_end}
    write_json(job_path(state, key), rec)
    return rec


class RoomSplitMetaTest(WebCase):
    def setUp(self):
        super().setUp()
        self.proj_env = mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"})
        self.proj_env.start()
        self.addCleanup(self.proj_env.stop)

    def _seed_project(self, pid: str = PID, lead: str = LEAD, *, threads=(), state: str = projects.ACTIVE,
                      state_reason: str = "", joined=None, joins=None, undo=None, origin=None,
                      created_at: float | None = None, name: str = "迁移账单"):
        record = {
            "id": pid,
            "chat_id": CHAT,
            "name": name,
            "goal": "核对迁移",
            "lead_topic_id": lead,
            "threads": list(threads),
            "state": state,
            "state_reason": state_reason,
            "style": {"report": "each_thread", "detail": "简"},
            "created_at": created_at or (T0 - 600),
            "updated_at": T0,
        }
        if joined is not None:
            record["joined"] = dict(joined)
        if joins is not None:
            record["joins"] = list(joins)
        if undo is not None:
            record["undo"] = dict(undo)
        if origin is not None:
            record["origin"] = dict(origin)
        write_json(projects.record_path(self.state, pid), record)
        write_topic(self.state, topic_id=lead, title=name, chat_id=CHAT, project={"id": pid, "role": projects.LEAD})
        return record

    def test_contract_version_is_83_and_butler_root_or_track_excludes_leads(self):
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, 83)
        self._seed_project()
        write_topic(self.state, topic_id=TOPIC, title="普通独立话题", number=12, chat_id=CHAT)
        # 无论 COVEY_BUTLER_TRACKS 开或关，0..4 槽位都归为纯管家，负责人和普通话题绝不误判
        for tracks_flag in ("0", "1"):
            with mock.patch.dict("os.environ", {"COVEY_BUTLER_TRACKS": tracks_flag}):
                self.assertEqual(butler_tracks.slot_of(BUTLER, CHAT), 0)
                self.assertTrue(butler.is_butler_root_or_track(BUTLER, CHAT))
                for slot in range(1, butler_tracks.SLOTS + 1):
                    tid = butler_tracks.track_topic_id(CHAT, slot)
                    self.assertEqual(butler_tracks.slot_of(tid, CHAT), slot)
                    self.assertTrue(butler.is_butler_root_or_track(tid, CHAT))
                self.assertIsNone(butler_tracks.slot_of(LEAD, CHAT))
                self.assertFalse(butler.is_butler_root_or_track(LEAD, CHAT))
                self.assertTrue(butler.is_butler_topic(LEAD, CHAT))  # 旧函数仍含负责人
                self.assertIsNone(butler_tracks.slot_of(TOPIC, CHAT))
                self.assertFalse(butler.is_butler_root_or_track(TOPIC, CHAT))

    def test_boundary_1_upgrade_downgrade_undo_downgrade_never_drifts_history(self):
        """边界 ①：话题 upgrade → downgrade → undo_downgrade，冻结快照与历史区间回填都不漂移。"""
        t_before = T0 - 500
        t_upgrade = T0 - 400
        t_in_proj = T0 - 350
        t_down = T0 - 300
        t_while_down = T0 - 250
        t_undo = T0 - 200
        t_after_undo = T0 - 100

        proj = self._seed_project(
            threads=[TOPIC],
            joined={TOPIC: t_upgrade},
            origin={"topic_id": TOPIC},
            undo={
                "at": t_down,
                "until": T0 + 86400,
                "used_at": t_undo,
                "topics": [{"topic": TOPIC, "role": projects.MEMBER}],
            },
            created_at=t_upgrade,
        )
        write_topic(self.state, topic_id=TOPIC, title="升降级话题", number=31, chat_id=CHAT,
                    project={"id": PID, "role": projects.MEMBER})
        # 4 轮无冻结快照的历史轮次（分别落在升级前、升级后、降级窗口、撤销降级后）+ 1 轮带冻结空快照的轮次
        hist = self.state / "topics" / TOPIC / "history.jsonl"
        specs = [
            ("om_u1", 101, t_before, "升级前独立结论", None),
            ("om_u2", 102, t_in_proj, "专项内结论", None),
            ("om_u3", 103, t_while_down, "降级期间独立结论", None),
            ("om_u4", 104, t_after_undo, "撤销降级后专项结论", None),
            ("om_u5", 105, t_after_undo + 10, "显式冻结独立归属", ""),
        ]
        for mid, jid, ts, answer, frozen in specs:
            _hist_at(hist, "user", f"问 {jid}", ts - 2, message_id=mid)
            _hist_at(hist, "assistant", answer, ts)
            extra = {"turn_project_key": frozen} if frozen is not None else {}
            _job_at(self.state, mid, ts_start=ts - 2, ts_end=ts, job_id=jid, topic_id=TOPIC, chat_id=CHAT,
                    message_id=mid, status="done", **extra)

        self.sync.push_once(T0)
        agents = {
            t["body"]: t
            for item in self.web.items("turn")
            for t in (item["data"],)
            if t["topic_key"] == TOPIC and t["role"] == "agent"
        }
        self.assertEqual(agents["升级前独立结论"]["turn_project_key"], "")
        self.assertEqual(agents["升级前独立结论"]["feed_scopes"], ["butler", "activity"])
        self.assertEqual(agents["专项内结论"]["turn_project_key"], PID)
        self.assertEqual(agents["专项内结论"]["feed_scopes"], [f"lead:{PID}", "activity"])
        self.assertEqual(agents["降级期间独立结论"]["turn_project_key"], "")
        self.assertEqual(agents["降级期间独立结论"]["feed_scopes"], ["butler", "activity"])
        self.assertEqual(agents["撤销降级后专项结论"]["turn_project_key"], PID)
        self.assertEqual(agents["撤销降级后专项结论"]["feed_scopes"], [f"lead:{PID}", "activity"])
        self.assertEqual(agents["显式冻结独立归属"]["turn_project_key"], "")
        self.assertEqual(agents["显式冻结独立归属"]["feed_scopes"], ["butler", "activity"])

        # 再核对一次仍处于降级态（未撤销）的场景：降级后不归属专项，降级前保持归属专项
        down_proj = {**proj, "state": projects.CANCELLED, "state_reason": projects.DOWNGRADED,
                     "threads": [], "undo": {"at": t_down, "until": T0 + 86400, "topics": [{"topic": TOPIC, "role": projects.MEMBER}]}}
        self.assertEqual(app_collect.resolve_turn_project_key(t_in_proj, {}, app_collect._topic_project_intervals(TOPIC, [down_proj])), PID)
        self.assertEqual(app_collect.resolve_turn_project_key(t_while_down, {}, app_collect._topic_project_intervals(TOPIC, [down_proj])), "")

    def test_old_turns_work_out_the_topics_project_intervals_once_per_topic_not_per_turn(self):
        """Turns from before v83 carry no frozen turn_project_key, so every topic build backfills it; the topic's membership
        intervals over all projects are worked out once per build, not once per old turn (30 projects x 300 turns was 40 ms)."""
        self._seed_project(threads=[TOPIC], joined={TOPIC: T0 - 1000})
        write_topic(self.state, topic_id=TOPIC, title="老话题", number=41, chat_id=CHAT, project={"id": PID, "role": projects.MEMBER})
        hist = self.state / "topics" / TOPIC / "history.jsonl"
        for n in range(12):
            ts = T0 - 895 + n * 10
            _hist_at(hist, "user", f"老问题 {n}", ts - 5, message_id=f"om_old{n}")
            _hist_at(hist, "assistant", f"老结论 {n}", ts)
            _job_at(self.state, f"om_old{n}", ts_start=ts - 5, ts_end=ts, job_id=300 + n, topic_id=TOPIC, chat_id=CHAT,
                    message_id=f"om_old{n}", status="done")
        stamped, worked_out = [], []
        real_stamp, real_intervals = app_collect.Collector._stamp_room_meta, app_collect._topic_project_intervals

        def stamp_spy(collector, state, chat, topic, *args, **kwargs):
            stamped.append(topic)
            return real_stamp(collector, state, chat, topic, *args, **kwargs)

        def intervals_spy(topic, all_projects):
            worked_out.append(topic)
            return real_intervals(topic, all_projects)

        with mock.patch.object(app_collect.Collector, "_stamp_room_meta", stamp_spy), \
                mock.patch.object(app_collect, "_topic_project_intervals", intervals_spy):
            self.sync.push_once(T0)
        self.assertGreater(stamped.count(TOPIC), 0)
        self.assertEqual(worked_out.count(TOPIC), stamped.count(TOPIC))
        agents = [item["data"] for item in self.web.items("turn")
                  if item["data"]["topic_key"] == TOPIC and item["data"]["role"] == "agent"]
        self.assertEqual(len(agents), 12)
        self.assertEqual({t["turn_project_key"] for t in agents}, {PID})

    def test_boundary_2_join_leave_move_and_enqueue_freeze(self):
        """边界 ②：join / leave / move 按时间戳精准切分归属；enqueue_chat_job 入队即冻结 turn_project_key。"""
        pid2 = "proj2move001"
        lead2 = "e" * 32
        p1 = self._seed_project(
            PID, LEAD, threads=[],
            joins=[{"topic": TOPIC, "by": "owner", "why": "加入 P1", "at": T0 - 400, "left_at": T0 - 200}],
        )
        p2 = self._seed_project(
            pid2, lead2, threads=[],
            joins=[{"topic": TOPIC, "by": "owner", "why": "转入 P2", "at": T0 - 200, "left_at": T0 - 100}],
            name="二号专项",
        )
        self.assertEqual(app_collect.resolve_turn_project_key(T0 - 450, {}, app_collect._topic_project_intervals(TOPIC, [p1, p2])), "")
        self.assertEqual(app_collect.resolve_turn_project_key(T0 - 300, {}, app_collect._topic_project_intervals(TOPIC, [p1, p2])), PID)
        self.assertEqual(app_collect.resolve_turn_project_key(T0 - 150, {}, app_collect._topic_project_intervals(TOPIC, [p1, p2])), pid2)
        self.assertEqual(app_collect.resolve_turn_project_key(T0 - 50, {}, app_collect._topic_project_intervals(TOPIC, [p1, p2])), "")

        # 验证 enqueue_chat_job 在入队时冻结 turn_project_key，落盘保留 "" 与 None 的语义区分
        write_topic(self.state, topic_id=TOPIC, title="成员话题", number=32, chat_id=CHAT,
                    project={"id": PID, "role": projects.MEMBER})
        write_topic(self.state, topic_id=OTHER, title="独立话题", number=33, chat_id=CHAT)

        class _StubSubmitter(Submission):
            def __init__(self, state_dir: Path):
                self.runtime = mock.MagicMock()
                self.runtime.state_dir = state_dir
                self.runtime.refuse_new_job = mock.MagicMock()
                self.runtime.jobs.next_id.side_effect = [201, 202, 203]
                self.models = mock.MagicMock()
                self.models.prepare_submission_context.side_effect = lambda c: c
                self.messenger = mock.MagicMock()
                self.voice = mock.MagicMock()
                self.steering = mock.MagicMock()
                self.submit_topic_job = mock.MagicMock(return_value={"steer": False})

        def _make_ctx(tid: str):
            tdir = self.state / "topics" / tid
            tdir.mkdir(parents=True, exist_ok=True)
            return SimpleNamespace(
                topic_id=tid, state_dir=self.state, workspace_name="ws", workdir=self.state,
                timeout=60, model="opus", effort="high", work_mode="", reply_to_message_id="",
                history_path=tdir / "history.jsonl", session_path=tdir / "session.json",
                sessions_dir=tdir / "sessions", channel="feishu", account_id="", options={},
            )

        sub = _StubSubmitter(self.state)
        q_member = sub.enqueue_chat_job(_make_ctx(TOPIC), "hi", CHAT, "om_f1")
        q_indep = sub.enqueue_chat_job(_make_ctx(OTHER), "hi", CHAT, "om_f2")
        q_butler = sub.enqueue_chat_job(_make_ctx(BUTLER), "hi", CHAT, "om_f3")
        self.assertEqual(q_member.turn_project_key, PID)
        self.assertEqual(q_indep.turn_project_key, "")
        self.assertEqual(q_butler.turn_project_key, "")
        record_bridge_job_state(state_dir=self.state, backend="claude", job=q_member, status="queued")
        record_bridge_job_state(state_dir=self.state, backend="claude", job=q_indep, status="queued")
        self.assertEqual(find_job_record(self.state, "om_f1").get("turn_project_key"), PID)
        self.assertEqual(find_job_record(self.state, "om_f2").get("turn_project_key"), "")
        # 后期把 OTHER 移入专项，已冻结的 "" 绝不漂移
        set_topic_project(self.state, OTHER, PID, projects.MEMBER)
        self.assertEqual(
            app_collect.resolve_turn_project_key(T0, {"project": {"id": PID, "role": projects.MEMBER}}, app_collect._topic_project_intervals(OTHER, [p1]),
                                                 job=find_job_record(self.state, "om_f2")),
            "",
        )

    def test_boundary_3_multi_track_butler_normalizes_to_butler(self):
        """边界 ③：管家多轨并行槽 0..4 全部归一 home_room='butler'、feed_scopes=['butler', 'activity']。"""
        self._seed_project()
        track1 = butler_tracks.track_topic_id(CHAT, 1)
        write_topic(self.state, topic_id=BUTLER, title="管家", chat_id=CHAT)
        write_topic(self.state, topic_id=track1, title="管家", chat_id=CHAT)
        append_history(self.state / "topics" / BUTLER / "history.jsonl", "user", "主轨问句", {"message_id": "om_b0", "at": T0 - 40})
        append_history(self.state / "topics" / BUTLER / "history.jsonl", "assistant", "主轨答复", {"at": T0 - 35})
        write_job(self.state, "om_b0", job_id=301, topic_id=BUTLER, chat_id=CHAT, message_id="om_b0",
                  status="done", created_at=T0 - 40, updated_at=T0 - 35)
        append_history(self.state / "topics" / track1 / "history.jsonl", "user", "1号槽问句", {"message_id": "om_b1", "at": T0 - 20})
        append_history(self.state / "topics" / track1 / "history.jsonl", "assistant", "1号槽答复", {"at": T0 - 15})
        write_job(self.state, "om_b1", job_id=302, topic_id=track1, chat_id=CHAT, message_id="om_b1",
                  status="done", created_at=T0 - 20, updated_at=T0 - 15)
        append_history(self.state / "topics" / LEAD / "history.jsonl", "user", "负责人问句", {"message_id": "om_l1", "at": T0 - 10})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "负责人答复", {"at": T0 - 5})
        write_job(self.state, "om_l1", job_id=303, topic_id=LEAD, chat_id=CHAT, message_id="om_l1",
                  status="done", created_at=T0 - 10, updated_at=T0 - 5)

        with mock.patch.dict("os.environ", {"COVEY_BUTLER_TRACKS": "1"}):
            self.sync.push_once(T0)
        turns = [item["data"] for item in self.web.items("turn")]
        b_turns = [t for t in turns if t["topic_key"] == BUTLER]
        l_turns = [t for t in turns if t["topic_key"] == LEAD]
        self.assertTrue(any(t.get("track") == 1 for t in b_turns), "1 号槽轮次必须采集进管家流")
        for t in b_turns:
            self.assertEqual(t["home_room"], "butler")
            self.assertEqual(t["turn_project_key"], "")
            self.assertEqual(t["feed_scopes"], ["butler", "activity"])
        for t in l_turns:
            self.assertEqual(t["home_room"], f"lead:{PID}")
            self.assertEqual(t["turn_project_key"], PID)
            self.assertEqual(t["feed_scopes"], [f"lead:{PID}", "activity"])

    def test_boundary_4_and_6_feishu_routing_roles_and_web_only_without_relays(self):
        """边界 ④ & ⑥：各角色目标定 home_room；web_only 空 relays/ 下仍写完整 feed_scopes 与 room_at，不伪造 relayed_at。"""
        self._seed_project(threads=[TOPIC])
        write_topic(self.state, topic_id=TOPIC, title="专项子话题", number=41, chat_id=CHAT,
                    project={"id": PID, "role": projects.MEMBER})
        write_topic(self.state, topic_id=OTHER, title="独立话题", number=42, chat_id=CHAT)
        proxy_tid = "f" * 32
        write_topic(self.state, topic_id=proxy_tid, title="只答话题", number=43, chat_id=CHAT, proxy=True)

        # 确认 relays 目录为空（模拟 web_only 部署，无任何飞书回带记录）
        self.assertFalse((self.state / "main-thread" / "relays").exists())

        for tid, mid, jid, answer in (
            (TOPIC, "om_m1", 401, "成员话题结论 https://example.feishu.cn/docx/demo1"),
            (OTHER, "om_i1", 402, "独立话题结论"),
            (proxy_tid, "om_p1", 403, "agent 模式回复"),
        ):
            _hist_at(self.state / "topics" / tid / "history.jsonl", "user", "追问", int(T0) - 30, message_id=mid)
            _hist_at(self.state / "topics" / tid / "history.jsonl", "assistant", answer, int(T0) - 10)
            _job_at(self.state, mid, ts_start=int(T0) - 30, ts_end=int(T0) - 10, job_id=jid, topic_id=tid,
                    chat_id=CHAT, message_id=mid, status="done")

        self.sync.push_once(T0)
        by_topic = {}
        for item in self.web.items("turn"):
            t = item["data"]
            by_topic.setdefault(t["topic_key"], []).append(t)

        m_agent = next(t for t in by_topic[TOPIC] if t["role"] == "agent")
        self.assertEqual(m_agent["home_room"], f"topic:{TOPIC}")
        self.assertEqual(m_agent["turn_project_key"], PID)
        self.assertEqual(m_agent["feed_scopes"], [f"lead:{PID}", "activity"])
        self.assertEqual(m_agent["room_at"], int(T0) - 10)
        self.assertNotIn("relayed_at", m_agent)

        m_owner = next(t for t in by_topic[TOPIC] if t["role"] == "owner")
        self.assertEqual(m_owner["feed_scopes"], [])
        self.assertEqual(m_owner["room_at"], int(T0) - 30)

        i_agent = next(t for t in by_topic[OTHER] if t["role"] == "agent")
        self.assertEqual(i_agent["home_room"], f"topic:{OTHER}")
        self.assertEqual(i_agent["turn_project_key"], "")
        self.assertEqual(i_agent["feed_scopes"], ["butler", "activity"])
        self.assertNotIn("relayed_at", i_agent)

        p_agent = next(t for t in by_topic[proxy_tid] if t["role"] == "agent")
        self.assertEqual(p_agent["feed_scopes"], [], "proxy / /agent 话题不得进入管家或全部动态")

    def test_boundary_5_told_already_skips_feishu_but_web_lead_keeps_agent_body(self):
        """边界 ⑤：told_already 命中时飞书跳过发卡并标 feishu_deduped=True，网页负责人仍输出 role='agent' 正文。"""
        self._seed_project(threads=[TOPIC])
        write_topic(self.state, topic_id=TOPIC, title="成员话题", number=55, chat_id=CHAT,
                    project={"id": PID, "role": projects.MEMBER})
        wake_mid = projects.wake_id(PID, 1)
        write_job(self.state, wake_mid, job_id=501, topic_id=LEAD, chat_id=CHAT, message_id=wake_mid,
                  status="done", source={"kind": "wake"}, created_at=T0 - 40, updated_at=T0 - 20,
                  timings={"backend_started": T0 - 40, "backend_ended": T0 - 20})
        # 模拟负责人取走的回执已由子话题回带告知过用户（told_already=True）
        write_json(project_lead.inbox_dir(self.state, PID) / "r1.json", {
            "id": "r1", "kind": "thread_end", "thread": TOPIC, "label": "T55",
            "job": "om_mem_done", "relayed": True,
            "taken_by": wake_mid, "text": "T55 的任务做完：已修复", "at": T0 - 45,
        })
        write_json(self.state / "main-thread" / "relays" / "om_mem_done.json", {
            "job_key": "om_mem_done", "topic_id": TOPIC, "chat_id": CHAT, "state": "sent", "at": T0 - 44,
        })
        # 负责人调用 project_note(report=True, kind='thread') 写面向用户的汇报
        req = mock.MagicMock(
            args={"kind": "thread", "text": "T55 已完成并合入主干。", "report": True},
            job_key=wake_mid, topic_id=LEAD, chat_id=CHAT,
        )
        project_tools.project_note(self.env, req)
        append_history(self.state / "topics" / LEAD / "history.jsonl", "user", "[Bridge 唤醒] 收件箱有新回执", {"message_id": wake_mid, "at": T0 - 40})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "T55 已完成并合入主干。", {"at": T0 - 20})

        # 飞书发送路：report_rows 为空，report_out 不发飞书卡片，并在 note 上打 feishu_deduped=True
        rec = projects.read_record(self.state, PID)
        self.assertEqual(project_loop.report_rows(self.state, PID, rec, wake_mid), [])
        has_sem, deduped = project_loop.web_report_info(self.state, PID, rec, wake_mid)
        self.assertEqual((has_sem, deduped), (True, True))

        fake_ctx = SimpleNamespace(state_dir=self.state, topic_id=LEAD)
        fake_messenger = mock.MagicMock()
        fake_job = SimpleNamespace(topic_id=LEAD, chat_id=CHAT, message_id=wake_mid, job_id=501)
        sent = project_loop.report_out(SimpleNamespace(ctx=fake_ctx, job=fake_job, messenger=fake_messenger))
        self.assertFalse(sent)
        fake_messenger.send_message.assert_not_called()
        updated_notes = projects.read_record(self.state, PID).get("notes") or []
        self.assertTrue(any(n.get("job") == wake_mid and n.get("feishu_deduped") is True for n in updated_notes))

        # 网页采集路：必须输出 role='agent' 正文并带 feishu_deduped=True 与 ['lead:<PID>', 'activity']
        # 同时再放一条纯静默唤醒（无 report=True），验证其仍折叠为 role='event' 且只进 ['lead:<PID>']
        quiet_mid = projects.wake_id(PID, 2)
        write_job(self.state, quiet_mid, job_id=502, topic_id=LEAD, chat_id=CHAT, message_id=quiet_mid,
                  status="done", source={"kind": "wake"}, created_at=T0 - 15, updated_at=T0 - 10,
                  timings={"backend_started": T0 - 15, "backend_ended": T0 - 10})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "user", "[Bridge 唤醒] 收件箱有新回执", {"message_id": quiet_mid, "at": T0 - 15})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "调度记录：继续等待外部任务", {"at": T0 - 10})

        self.sync.push_once(T0)
        lead_turns = [item["data"] for item in self.web.items("turn") if item["data"]["topic_key"] == LEAD]
        dedup_turn = next(t for t in lead_turns if "T55 已完成并合入主干" in t["body"])
        self.assertEqual(dedup_turn["role"], "agent")
        self.assertTrue(dedup_turn.get("feishu_deduped"))
        self.assertEqual(dedup_turn["feed_scopes"], [f"lead:{PID}", "activity"])

        quiet_turn = next(t for t in lead_turns if t.get("event") == "wake")
        self.assertEqual(quiet_turn["role"], "event")
        self.assertEqual(quiet_turn["feed_scopes"], [f"lead:{PID}"])

    def test_boundary_7_handoff_ref_survives_opened_cleanup(self):
        """边界 ⑦：清空 main-thread/opened/（模拟 7 天清理）后，handoff_ref 与 handed 仍永久配对。"""
        self._seed_project(threads=[TOPIC])
        write_topic(self.state, topic_id=BUTLER, title="管家", chat_id=CHAT)
        write_topic(self.state, topic_id=TOPIC, title="成员话题", number=66, chat_id=CHAT,
                    project={"id": PID, "role": projects.MEMBER})

        # 构造各种 handoff_ref 并写入 job 记录（含 butler -> lead 的 project_send）
        ref_send = butler_handoff.make_handoff_ref(
            "project_send", from_room="butler", to_room=f"lead:{PID}",
            from_job_key="om_b_send", source_message_id="om_b_send",
        )
        self.assertEqual(ref_send["kind"], "project_send")
        write_job(self.state, "om_b_send", job_id=601, topic_id=BUTLER, chat_id=CHAT,
                  message_id="om_b_send", status="done", created_at=T0 - 50, updated_at=T0 - 40)
        butler_handoff.record_source_handoff(
            self.state, "om_b_send", ref_send,
            target={"key": LEAD, "kind": "lead", "number": 0, "title": "迁移账单", "project_key": PID, "how": "send"},
        )
        append_history(self.state / "topics" / BUTLER / "history.jsonl", "user", "交给迁移账单处理", {"message_id": "om_b_send", "at": T0 - 50})
        append_history(self.state / "topics" / BUTLER / "history.jsonl", "assistant", "已转交负责人", {"at": T0 - 40})

        write_job(self.state, "om_l_recv", job_id=602, topic_id=LEAD, chat_id=CHAT,
                  message_id="om_l_recv", status="done", created_at=T0 - 45, updated_at=T0 - 30,
                  handoff_ref=ref_send)
        append_history(self.state / "topics" / LEAD / "history.jsonl", "user", "交给迁移账单处理",
                       {"message_id": "om_l_recv", "at": T0 - 45, "handoff_ref": ref_send})
        append_history(self.state / "topics" / LEAD / "history.jsonl", "assistant", "收到，马上查", {"at": T0 - 30})

        # 验证 dispatch / ask_butler / ask_lead 构造器也都生成合规 handoff_ref
        disp_ref = butler_handoff.make_handoff_ref(
            "dispatch", from_room="butler", to_room=f"topic:{TOPIC}", from_job_key="om_b_disp",
        )
        self.assertEqual((disp_ref["kind"], disp_ref["from_room"], disp_ref["to_room"]), ("dispatch", "butler", f"topic:{TOPIC}"))
        disp_payload = butler_handoff.build_handoff(
            "dispatch", by="butler", task_text="核对", meta={"handoff_ref": disp_ref},
        )
        self.assertEqual(disp_payload.get("handoff_ref"), disp_ref)
        ask_ref = butler_handoff.make_handoff_ref("ask_butler", from_room=f"lead:{PID}", to_room="butler", from_job_key="om_l_ask")
        self.assertEqual(ask_ref["kind"], "ask_butler")
        lead_ask_ref = project_loop._member_ask_handoff_ref(
            PID, [{"kind": "member_ask", "thread": TOPIC, "ask_key": "om_m_ask", "message_id": "om_m_ask"}],
        )
        self.assertEqual((lead_ask_ref["kind"], lead_ask_ref["from_room"], lead_ask_ref["to_room"]),
                         ("ask_lead", f"topic:{TOPIC}", f"lead:{PID}"))

        # 模拟 7 天后彻底清空 main-thread/opened/
        opened_dir = self.state / butler_opened.OPENED
        if opened_dir.exists():
            shutil.rmtree(opened_dir)

        self.sync.push_once(T0)
        butler_agent = next(
            item["data"] for item in self.web.items("turn")
            if item["data"]["topic_key"] == BUTLER and item["data"]["role"] == "agent"
        )
        lead_owner = next(
            item["data"] for item in self.web.items("turn")
            if item["data"]["topic_key"] == LEAD and item["data"]["role"] == "owner"
        )
        self.assertEqual([h["key"] for h in butler_agent.get("handed") or ()], [LEAD])
        self.assertEqual(butler_agent.get("handoff_ref", {}).get("to_room"), f"lead:{PID}")
        self.assertEqual(lead_owner.get("handoff_ref"), ref_send)
        # Room.handed 直接读取也能在 opened/ 清空后还原
        self.assertEqual([h["key"] for h in web_room.Room().handed(self.state, find_job_record(self.state, "om_b_send"))], [LEAD])

    def test_ops_say_target_room_from_activity_and_source_op(self):
        """Ops.say：target_room='lead:<pid>' 强制落位负责人（含已做完专项重开）绝不落入管家，并落盘 source_op。"""
        self._seed_project(state=projects.DONE)
        write_topic(self.state, topic_id=BUTLER, title="管家", chat_id=CHAT)
        write_topic(self.state, topic_id=TOPIC, title="独立话题", number=77, chat_id=CHAT)

        butler_calls = []

        def on_butler(event):
            butler_calls.append((event["content"], event["message_id"]))
            append_history(self.state / "topics" / BUTLER / "history.jsonl", "user", event["content"],
                           {"message_id": event["message_id"]})

        ops = web_ops.Ops(self.env, on_butler)
        lead_ctx = mock.MagicMock(topic_id=LEAD, state_dir=self.state,
                                  history_path=self.state / "topics" / LEAD / "history.jsonl")

        with mock.patch("covey.app.butler.butler_projects.lead_target", return_value=(self.app, lead_ctx)), \
                mock.patch("covey.core.avatars.reopen_lead") as mock_reopen:
            # 1. target_room='lead:<PID>' 即使 row.topic_key 写成 BUTLER 也强制落位 LEAD 并调用 reopen_lead，绝不落入管家
            state1, msg1 = ops.run({
                "kind": "say", "op_id": "op-lead-01", "topic_key": BUTLER,
                "payload": {"text": "请重开专项查单", "target_room": f"lead:{PID}", "from_activity": True},
            })
            self.assertEqual(state1, web_ops.DONE, msg1)
            self.assertEqual(butler_calls, [])
            self.assertEqual(self.app.queued[-1][0], LEAD)
            self.assertEqual(self.app.queued[-1][1], "web-op-lead-01")
            mock_reopen.assert_called_once()
            lead_hist = recent_history(self.state / "topics" / LEAD / "history.jsonl")
            self.assertEqual(lead_hist[-1].get("source_op"), "op-lead-01")

            # 2. target_room='topic:<TOPIC>' 强制落位该话题并写 source_op
            state2, msg2 = ops.run({
                "kind": "say", "op_id": "op-topic-02", "topic_key": "",
                "payload": {"text": "补一条说明", "target_room": f"topic:{TOPIC}", "from_activity": True},
            })
            self.assertEqual(state2, web_ops.DONE, msg2)
            self.assertEqual(self.app.queued[-1][0], TOPIC)
            self.assertEqual(recent_history(self.state / "topics" / TOPIC / "history.jsonl")[-1].get("source_op"), "op-topic-02")

            # 3. target_room='butler' 走 tell_butler 并写 source_op
            state3, msg3 = ops.run({
                "kind": "say", "op_id": "op-butler-03", "topic_key": LEAD,
                "payload": {"text": "只问管家一件事", "target_room": "butler", "from_activity": True},
            })
            self.assertEqual(state3, web_ops.DONE, msg3)
            self.assertEqual(len(butler_calls), 1)
            self.assertEqual(json.loads(butler_calls[0][0])["text"], "只问管家一件事")
            self.assertEqual(butler_calls[0][1], "web-op-butler-03")
            self.assertEqual(recent_history(self.state / "topics" / BUTLER / "history.jsonl")[-1].get("source_op"), "op-butler-03")

            # 4. 非法 target_room 或非法 from_activity 全部拒绝
            for bad_payload in (
                {"text": "x", "target_room": "lead:not_found_pid"},
                {"text": "x", "target_room": f"topic:{LEAD}"},
                {"text": "x", "target_room": f"topic:{BUTLER}"},
                {"text": "x", "target_room": "unknown:room"},
                {"text": "x", "target_room": "butler", "from_activity": "yes"},
            ):
                st, _ = ops.run({"kind": "say", "op_id": "op-bad", "topic_key": "", "payload": bad_payload})
                self.assertEqual(st, web_ops.FAILED, bad_payload)


if __name__ == "__main__":
    unittest.main()
