"""W51 Wave 3 (FEAT-027 块2+块3): 网页管家页 ConfigBar 双向同步、并行支线折回主线与 6 条 Steward 铁律自动化断言。"""
from __future__ import annotations

import json
import os
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import butler_harness, question_display, web_launch, web_settings, web_switch
from covey.app.web_collect import Collector, Shared
from covey.app.web_live import WebLive
from covey.app.web_ops import Ops
from covey.app.web_sync import PATCHES, WebSync
from covey.cards import butler_panel as butler_panel_cards
from covey.core import (
    butler,
    butler_settings,
    butler_tracks,
    projects,
    queued_inputs,
    triage,
)
from covey.core.jobs import job_key
from covey.core.state import read_object, write_json
from covey.core.topics import topic_file
from support.records import write_job, write_topic
from test_butler import ButlerUnifiedCase

CHAT = "oc_owner_w51"
OWNER = "ou_owner"
T0 = 1797693000.0


def _fake_job(job_id: int, topic_id: str, chat_id: str = CHAT, *, status: str = "running", message_id: str = ""):
    ev = threading.Event()
    return SimpleNamespace(
        job_id=job_id,
        topic_id=topic_id,
        chat_id=chat_id,
        message_id=message_id or f"m-{job_id}",
        status=status,
        cancel_event=ev,
        cancelled_before_start=False,
        answer_finalized=False,
        execution_started=True,
        backend_control=SimpleNamespace(pause_for_question="", awaiting_answer=False),
        runner_pid=None,
    )


class ButlerWebTracksAndSwitchTest(ButlerUnifiedCase):
    """覆盖 FEAT-027 块 2（管家页 ConfigBar 与设置页双向同步）、块 3（并行支线折回主线）及 6 条 Steward 铁律。"""

    def setUp(self) -> None:
        super().setUp()
        self.addCleanup(os.environ.__setitem__, "COVEY_PROJECTS", os.environ.get("COVEY_PROJECTS", "")) if "COVEY_PROJECTS" in os.environ else self.addCleanup(os.environ.pop, "COVEY_PROJECTS", None)
        self.addCleanup(os.environ.__setitem__, "COVEY_BUTLER_TRACKS", os.environ.get("COVEY_BUTLER_TRACKS", "")) if "COVEY_BUTLER_TRACKS" in os.environ else self.addCleanup(os.environ.pop, "COVEY_BUTLER_TRACKS", None)
        os.environ["COVEY_PROJECTS"] = "1"
        os.environ["COVEY_BUTLER_TRACKS"] = "1"
        butler.configure_state(self.state)
        self.root = butler.butler_topic_id(CHAT)
        self.track1 = butler_tracks.track_topic_id(CHAT, 1)
        self.track2 = butler_tracks.track_topic_id(CHAT, 2)
        self.env = SimpleNamespace(
            runtime=self.app.runtime,
            state_dir=self.state,
            topics=self.app.topics,
            profile="test",
            messenger=self.app.messenger,
            chat=lambda: CHAT,
        )
        self.app.runtime.owner_open_id = OWNER
        # 写入主线与支线 topic.json，并预置独立工作区配置
        ws_main = self.state / "ws_main"
        ws_docs = self.state / "ws_docs"
        ws_main.mkdir(parents=True, exist_ok=True)
        ws_docs.mkdir(parents=True, exist_ok=True)
        write_json(self.state / "workspaces.json", {
            "default": "main",
            "workspaces": {"main": str(ws_main), "docs": str(ws_docs)},
        })
        write_topic(
            self.state,
            topic_id=self.root,
            chat_id=CHAT,
            harness_id="claude",
            model="claude-model",
            effort="high",
            main_thread=True,
            workspace_name="main",
            workdir=str(ws_main),
        )
        write_topic(
            self.state,
            topic_id=self.track1,
            chat_id=CHAT,
            harness_id="claude",
            model="claude-model",
            effort="high",
            main_thread=True,
            track=1,
            workspace_name="main",
            workdir=str(ws_main),
        )
        write_topic(
            self.state,
            topic_id=self.track2,
            chat_id=CHAT,
            harness_id="claude",
            model="claude-model",
            effort="high",
            main_thread=True,
            track=2,
            workspace_name="main",
            workdir=str(ws_main),
        )

    def _create_lead_and_steward(self) -> tuple[dict, dict]:
        lead_raw = projects.new_record(chat_id=CHAT, name="普通专项", goal="推进任务")
        lead_rec, _ = projects.create(self.state, lead_raw)
        write_topic(
            self.state,
            topic_id=lead_rec["lead_topic_id"],
            chat_id=CHAT,
            harness_id="claude",
            project={"id": lead_rec["id"], "role": projects.LEAD},
        )
        steward_raw = projects.new_record(chat_id=CHAT, name="幕僚长", goal="协调多个专项")
        steward_raw["coordinating"] = [lead_rec["id"]]
        steward_rec, _ = projects.create(self.state, steward_raw)
        write_topic(
            self.state,
            topic_id=steward_rec["lead_topic_id"],
            chat_id=CHAT,
            harness_id="claude",
            project={"id": steward_rec["id"], "role": projects.LEAD},
        )
        return lead_rec, steward_rec

    def _seed_main_thread_with_steward(self, *, redaction: bool = False) -> Path:
        path = butler_settings.path(self.state)
        valid_persona = next((k for k in butler_settings.STEWARD_STYLES if k), "")
        initial = butler_settings.Settings(
            enabled=True,
            harness="",
            model="claude-model",
            effort="high",
            redaction=redaction,
            workspace="main",
            lead=butler_settings.LeadModel(harness="codex", model="lead-kept", effort="medium"),
            steward=butler_settings.LeadModel(harness="codex", model="steward-kept", effort="high"),
            steward_profile=butler_settings.StewardProfile(name="子房", persona=valid_persona, traits="先核对再推进"),
        )
        butler_settings.save(self.state, initial)
        return path

    # ---- 铁律 1：严禁用 is_butler_topic，必须用 is_butler_root_or_track ----

    def test_iron_rule_1_is_butler_root_or_track_excludes_lead_and_steward(self) -> None:
        lead_rec, steward_rec = self._create_lead_and_steward()
        ordinary = "11223344556677889900aabbccddeeff"

        # 开关开启时：root 与 slots 1..4 均为 True；普通 lead、幕僚长 steward、普通话题均为 False
        self.assertTrue(butler.is_butler_root_or_track(self.root, CHAT))
        for slot in range(1, butler_tracks.SLOTS + 1):
            tid = butler_tracks.track_topic_id(CHAT, slot)
            self.assertTrue(butler.is_butler_root_or_track(tid, CHAT))
            self.assertEqual(butler_tracks.slot_of(tid, CHAT), slot)
        self.assertFalse(butler.is_butler_root_or_track(lead_rec["lead_topic_id"], CHAT))
        self.assertFalse(butler.is_butler_root_or_track(steward_rec["lead_topic_id"], CHAT))
        self.assertFalse(butler.is_butler_root_or_track(ordinary, CHAT))
        self.assertFalse(butler.is_butler_root_or_track("", CHAT))

        # 显式对照：旧 is_butler_topic 会把 lead 与 steward 判成 True，故块 2/3 绝不可混用
        self.assertTrue(butler.is_butler_topic(lead_rec["lead_topic_id"], CHAT))
        self.assertTrue(butler.is_butler_topic(steward_rec["lead_topic_id"], CHAT))

        # 即使关闭 COVEY_BUTLER_TRACKS，历史支线仍能被 is_butler_root_or_track 识别折回，但 lead/steward 仍为 False
        os.environ["COVEY_BUTLER_TRACKS"] = "0"
        self.assertTrue(butler.is_butler_root_or_track(self.root, CHAT))
        self.assertTrue(butler.is_butler_root_or_track(self.track1, CHAT))
        self.assertFalse(butler.is_butler_root_or_track(lead_rec["lead_topic_id"], CHAT))
        self.assertFalse(butler.is_butler_root_or_track(steward_rec["lead_topic_id"], CHAT))

    # ---- 铁律 2：switch_butler 只写 main-thread.json 管家节，steward 节零字节变更 ----

    def test_iron_rule_2_switch_butler_keeps_steward_section_zero_byte_diff(self) -> None:
        settings_path = self._seed_main_thread_with_steward(redaction=False)
        before_raw = json.loads(settings_path.read_text(encoding="utf-8"))
        before_steward_bytes = json.dumps(before_raw["steward"], ensure_ascii=False).encode("utf-8")
        before_lead_bytes = json.dumps(before_raw["lead"], ensure_ascii=False).encode("utf-8")

        ops = Ops(self.env)
        models = {
            m["key"]: m
            for m in web_launch.catalog(self.env, self.app.apps["claude"].harness.context, CHAT)["models"]
        }
        codex_entry = models["codex:codex-model"]

        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.runtime.access, "is_owner", return_value=True):
            # 1) 拒绝改工作区
            bad_ws = ops.run({
                "kind": "switch",
                "op_id": "op-sw-ws",
                "topic_key": self.root,
                "payload": {"model": "codex:codex-model", "effort": codex_entry["start_budget"], "workspace": "docs"},
            })
            self.assertEqual(bad_ws, ("failed", web_switch.BUTLER_PLACE))

            # 2) 拒绝直接传并行支线 key
            bad_track = ops.run({
                "kind": "switch",
                "op_id": "op-sw-track",
                "topic_key": self.track1,
                "payload": {"model": "codex:codex-model", "effort": codex_entry["start_budget"]},
            })
            self.assertEqual(bad_track[0], "failed")

            # 3) 拒绝不支持 bridge_tools 的模型
            with mock.patch.object(butler_harness, "takes_tools", side_effect=lambda app: getattr(getattr(app, "spec", None), "name", "") != "codex"):
                bad_tools = ops.run({
                    "kind": "switch",
                    "op_id": "op-sw-notools",
                    "topic_key": self.root,
                    "payload": {"model": "codex:codex-model", "effort": codex_entry["start_budget"]},
                })
                self.assertEqual(bad_tools, ("failed", web_switch.BUTLER_CANNOT))

            # 4) 空闲时切管家到 codex：写 main-thread.json 并同步 root & track topic.json
            ok = ops.run({
                "kind": "switch",
                "op_id": "op-sw-ok",
                "topic_key": self.root,
                "payload": {"model": "codex:codex-model", "effort": codex_entry["start_budget"]},
            })
            self.assertEqual(ok[0], "done", ok)
            self.assertIn("已同步到设置页", ok[1])

        after_raw = json.loads(settings_path.read_text(encoding="utf-8"))
        after_steward_bytes = json.dumps(after_raw["steward"], ensure_ascii=False).encode("utf-8")
        after_lead_bytes = json.dumps(after_raw["lead"], ensure_ascii=False).encode("utf-8")
        # 核心铁律 2：steward 节与 lead 节零字节变更
        self.assertEqual(before_steward_bytes, after_steward_bytes)
        self.assertEqual(before_lead_bytes, after_lead_bytes)
        self.assertEqual(after_raw["harness"], "codex")
        self.assertEqual(after_raw["model"], "codex-model")

        # 空闲管家 root 和 track1 的 topic.json 均同步切换到 codex
        self.assertEqual(read_object(topic_file(self.state, self.root))["harness_id"], "codex")
        self.assertEqual(read_object(topic_file(self.state, self.track1))["harness_id"], "codex")

        # 5) 缺少 workspace_name 的 topic.json 仍能经 butler_config 兜底非空 workspace（防 workbench.v4 丢弃 config）
        cfg = web_switch.butler_config(self.state, self.app.topics.apps, topic={"harness_id": "codex"}, choices={})
        self.assertIsNotNone(cfg)
        self.assertTrue(cfg["workspace"])

        # 6) 运行中跨引擎切换：写 main-thread.json，但跳过正在跑的 root 的 topic.json 并提示当前轮结束后生效
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.runtime.access, "is_owner", return_value=True), \
                mock.patch.object(self.app.runtime.jobs, "in_topic", side_effect=lambda tid: tid == self.root):
            running_sw = ops.run({
                "kind": "switch",
                "op_id": "op-sw-run",
                "topic_key": self.root,
                "payload": {"model": "claude:claude-model", "effort": "high"},
            })
        self.assertEqual(running_sw[0], "done", running_sw)
        self.assertIn("当前轮结束后", running_sw[1])
        self.assertEqual(butler_settings.load(self.state).harness, "")
        # root 在跑中保留旧 harness_id=codex；空闲的 track1 已同步为 claude
        self.assertEqual(read_object(topic_file(self.state, self.root))["harness_id"], "codex")
        self.assertEqual(read_object(topic_file(self.state, self.track1))["harness_id"], "claude")
        # 再次校验 steward 节零字节变更
        final_raw = json.loads(settings_path.read_text(encoding="utf-8"))
        self.assertEqual(before_steward_bytes, json.dumps(final_raw["steward"], ensure_ascii=False).encode("utf-8"))

        # 7) 管家开启脱敏时，切到不支持脱敏的模型被拒绝
        self._seed_main_thread_with_steward(redaction=True)
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.runtime.access, "is_owner", return_value=True):
            refused_redact = ops.run({
                "kind": "switch",
                "op_id": "op-sw-redact",
                "topic_key": self.root,
                "payload": {"model": "codex:codex-model", "effort": codex_entry["start_budget"]},
            })
        self.assertEqual(refused_redact[0], "failed")
        self.assertIn("脱敏", refused_redact[1])

    # ---- 块 2：设置页改动与管家页双向同步 + web_sync 互推 ----

    def test_block2_settings_and_butler_bidirectional_sync(self) -> None:
        from covey.app.web_sync import BUTLER_MODEL_SETTINGS_KINDS
        self._seed_main_thread_with_steward(redaction=False)
        self.assertIn("switch", PATCHES)
        self.assertIn(butler_panel_cards.MODEL, BUTLER_MODEL_SETTINGS_KINDS)

        # 1) WebSettings.apply 改管家模型，立即同步空闲管家 topic.json
        self.env.settings = mock.Mock()
        ws = web_settings.WebSettings(self.env)
        fake_panel = mock.Mock()
        fake_panel.changes.return_value = {"harness": "codex", "model": "codex-model", "effort": "high"}
        ws.panel = lambda: fake_panel
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            ws.apply(SimpleNamespace(state_dir=self.state), butler_panel_cards.MODEL, {"option": "codex:codex-model"})
        self.assertEqual(read_object(topic_file(self.state, self.root))["harness_id"], "codex")
        self.assertEqual(read_object(topic_file(self.state, self.root))["model"], "codex-model")

        # 2) Collector.inputs 感知 main-thread.json 变化
        col = Collector(self.env, shared=Shared())
        write_job(self.state, "k-b-done", topic_id=self.root, chat_id=CHAT, job_id=1, status="done")
        records = [read_object(self.state / "jobs" / "k-b-done.json")]
        stamp1 = col.inputs(self.state, CHAT, self.root, records)
        self.assertIsNotNone(stamp1)
        time.sleep(0.01)
        butler_settings.update(self.state, effort="low")
        stamp2 = col.inputs(self.state, CHAT, self.root, records)
        self.assertNotEqual(stamp1, stamp2)

        # 3) WebSync.inbox_once 双向互推：switch 管家推 settings + patch_topic；settings 改管家推 patch_topic
        posted = []
        inbox_rows = []

        class _Client:
            def request(self, method, path, body=None):
                posted.append((method, path, body))
                if path.startswith("/sync/inbox"):
                    rows = list(inbox_rows)
                    inbox_rows.clear()
                    return {"items": rows}
                return {"ok": True}

        sync = WebSync(self.app.runtime, self.env)
        sync.client = _Client()
        # 预置 topic_items 与 sent，使 patch_topic 能直接命中
        kept_item = {"type": "topic", "key": self.root, "rev": "rev-init", "data": {
            "kind": "butler", "harness": "codex", "model": "codex-model", "workspace": "main",
        }}
        sync.topic_items[self.root] = kept_item
        sync.sent[("topic", self.root)] = "rev-init"

        inbox_rows.append({
            "seq": 1,
            "op_id": "op-sync-sw",
            "kind": "switch",
            "topic_key": self.root,
            "payload": {"model": "claude:claude-model", "effort": "high"},
        })
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.runtime.access, "is_owner", return_value=True), \
                mock.patch.object(sync, "push_settings", return_value=1) as mock_push_settings:
            sync.inbox_once(concurrent=False, async_slow=False)
            self.assertGreaterEqual(mock_push_settings.call_count, 1)

        upserts = [body for m, p, body in posted if p == "/sync/upsert"]
        self.assertTrue(any(it["key"] == self.root and it["data"].get("harness") == "claude" for u in upserts for it in u["items"]))

        # 反方向：settings 改管家模型，触发 patch_topic(self.root, "switch")
        posted.clear()
        sync.topic_items[self.root] = {"type": "topic", "key": self.root, "rev": "rev-2", "data": {
            "kind": "butler", "harness": "claude", "model": "claude-model", "workspace": "main",
        }}
        sync.sent[("topic", self.root)] = "rev-2"
        butler_settings.update(self.state, harness="codex", model="codex-model", effort="high")
        inbox_rows.append({
            "seq": 2,
            "op_id": "op-sync-set",
            "kind": "settings",
            "topic_key": None,
            "payload": {"what": "row", "kind": butler_panel_cards.MODEL, "option": "codex:codex-model"},
        })
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(sync.ops, "run", return_value=("done", "已保存")), \
                mock.patch.object(sync, "push_settings", return_value=1):
            sync.inbox_once(concurrent=False, async_slow=False)

        upserts2 = [body for m, p, body in posted if p == "/sync/upsert"]
        self.assertTrue(any(it["key"] == self.root and it["data"].get("harness") == "codex" for u in upserts2 for it in u["items"]))

    # ---- 块 3：等答态锁保护（butler_harness.waits + Butler.write_topic + sync_topic_binding）----

    def test_block3_waits_guard_protects_butler_topic_on_open_question(self) -> None:
        self._seed_main_thread_with_steward(redaction=False)
        self.assertFalse(butler_harness.waits(self.state, self.root, CHAT))

        # 写入一个 open question 与 session 指针
        tok = "abcd1234abcd1234"
        write_json(self.state / "questions" / f"{tok}.json", {
            "token": tok, "topic_id": self.root, "chat_id": CHAT, "status": "pending", "created_at": T0,
            "questions": [{"id": "q1", "question": "继续吗？", "options": [{"label": "是"}]}],
        })
        self.assertTrue(butler_harness.waits(self.state, self.root, CHAT))

        codex_app = self.app.apps["codex"]
        session_file = topic_file(self.state, self.root).parent / codex_app.spec.session_filename
        session_file.write_text("01900000-0000-7000-8000-000000000001", encoding="utf-8")

        # 切主线配置到 codex：因为 root 正在等答，sync_topic_binding 不得覆盖 root 的 harness_id 也不得清 session
        butler_settings.update(self.state, harness="codex", model="codex-model", effort="high")
        butler_harness.sync_topic_binding(self.state, self.app.topics.apps, CHAT, runtime=self.app.runtime)
        self.assertEqual(read_object(topic_file(self.state, self.root))["harness_id"], "claude")
        self.assertEqual(session_file.read_text(encoding="utf-8"), "01900000-0000-7000-8000-000000000001")
        # track1 没在等答，已同步
        self.assertEqual(read_object(topic_file(self.state, self.track1))["harness_id"], "codex")

        # Butler.write_topic 同样受 waits 保护，不会在等答期间强改 harness_id
        ctx = SimpleNamespace(state_dir=self.state)
        kept = self.app.butler.write_topic(
            ctx,
            codex_app,
            self.root,
            "main",
            str(self.state / "ws_main"),
            lambda saved: {**(saved or {}), "chat_id": CHAT},
            next_model=("codex-model", "high"),
        )
        self.assertEqual(kept, "claude")
        self.assertEqual(read_object(topic_file(self.state, self.root))["harness_id"], "claude")

        # 关闭问题后，waits 变 False，同步生效
        write_json(self.state / "questions" / f"{tok}.json", {
            "token": tok, "topic_id": self.root, "chat_id": CHAT, "status": "answered", "created_at": T0,
            "questions": [{"id": "q1", "question": "继续吗？"}],
        })
        self.assertFalse(butler_harness.waits(self.state, self.root, CHAT))
        butler_harness.sync_topic_binding(self.state, self.app.topics.apps, CHAT, runtime=self.app.runtime)
        self.assertEqual(read_object(topic_file(self.state, self.root))["harness_id"], "codex")

    # ---- 块 3 + 铁律 3：支线运行轮、历史轮、问题卡、SSE 与看板计数折回且隔离 steward ----

    def test_block3_track_turns_questions_live_and_counted_fold_to_butler(self) -> None:
        self._seed_main_thread_with_steward(redaction=False)
        lead_rec, steward_rec = self._create_lead_and_steward()

        # 主线：1 轮已完成 + 1 道待答问题
        (self.state / "topics" / self.root / "history.jsonl").write_text(
            json.dumps({"role": "user", "content": "主线问", "time": T0, "message_id": "om_root_1"}) + "\n"
            + json.dumps({"role": "assistant", "content": "主线答", "time": T0 + 2, "job_id": 10}) + "\n",
            encoding="utf-8",
        )
        write_job(self.state, "k-root-10", topic_id=self.root, chat_id=CHAT, job_id=10, status="done", updated_at=T0 + 2)

        # 并行支线 track1：1 轮已完成 + 1 个在跑任务 + 1 道待答问题
        (self.state / "topics" / self.track1 / "history.jsonl").write_text(
            json.dumps({"role": "user", "content": "支线1问", "time": T0 + 1, "message_id": "om_t1_1"}) + "\n"
            + json.dumps({"role": "assistant", "content": "支线1答", "time": T0 + 3, "job_id": 11}) + "\n",
            encoding="utf-8",
        )
        write_job(self.state, "k-t1-11", topic_id=self.track1, chat_id=CHAT, job_id=11, status="done", updated_at=T0 + 3)
        write_job(self.state, "k-t1-12", topic_id=self.track1, chat_id=CHAT, job_id=12, message_id="om_t1_12", status="running", updated_at=T0 + 5)
        write_json(self.state / "questions" / "toktrack00000001.json", {
            "token": "toktrack00000001", "topic_id": self.track1, "chat_id": CHAT, "job_id": 12,
            "question_message_id": "om_q_track1", "status": "pending", "created_at": T0 + 5,
            "questions": [{"id": "q1", "question": "支线确认？", "options": [{"label": "好"}]}],
        })
        # 幕僚长独立在跑任务与带 steward 标记的问题（必须与管家严格隔离）
        write_job(self.state, "k-steward-20", topic_id=steward_rec["lead_topic_id"], chat_id=CHAT, job_id=20, status="running", updated_at=T0 + 6)
        write_json(self.state / "questions" / "toksteward000001.json", {
            "token": "toksteward000001", "topic_id": steward_rec["lead_topic_id"], "chat_id": CHAT, "job_id": 20,
            "question_message_id": "om_q_steward1", "status": "pending", "created_at": T0 + 6,
            "steward": {"id": steward_rec["id"], "name": "子房"},
            "questions": [{"id": "q1", "question": "幕僚长请示？", "options": [{"label": "准"}]}],
        })

        # 1) family_live 折回 track1 -> root，不吞 steward lead
        live_set = Collector.family_live(self.state, CHAT, [self.root, steward_rec["lead_topic_id"], lead_rec["lead_topic_id"]])
        self.assertIn(self.root, live_set)
        self.assertIn(steward_rec["lead_topic_id"], live_set)
        self.assertNotIn(self.track1, live_set)

        # 2) topic_items(root) 折回支线已完成轮、在跑 progress.job_id、状态与支线问题卡
        shared = Shared()
        col = Collector(self.env, shared=shared)
        root_records = [read_object(self.state / "jobs" / "k-root-10.json")]
        items = col.topic_items(self.state, CHAT, self.root, root_records, now=T0 + 10)
        by_type = {}
        for it in items:
            by_type.setdefault(it["type"], []).append(it)

        topic_body = by_type["topic"][0]["data"]
        self.assertEqual(topic_body["state"], "等你")
        self.assertEqual(topic_body["tone"], "waiting")
        self.assertEqual(topic_body["progress"]["job_id"], 12)
        self.assertIn("config", topic_body)

        turn_keys = {it["key"]: it["data"] for it in by_type["turn"]}
        self.assertIn(f"{self.root}:t1-1", turn_keys)
        self.assertEqual(turn_keys[f"{self.root}:t1-1"]["track"], 1)
        self.assertEqual(turn_keys[f"{self.root}:t1-1"]["track_seq"], 1)
        # 支线问题卡挂在主线 topic_key 下，绝不含幕僚长问题
        q_items = {it["key"]: it["data"] for it in by_type.get("question", [])}
        self.assertIn("toktrack00000001", q_items)
        self.assertEqual(q_items["toktrack00000001"]["topic_key"], self.root)
        self.assertNotIn("toksteward000001", q_items)

        # 3) WebLive._build_item 支线 SSE 实时流折回主线 topic_key
        t1_job = read_object(self.state / "jobs" / "k-t1-12.json")
        self.assertIn(job_key(t1_job["message_id"], t1_job["job_id"]), shared.live_turn_seq)
        live = WebLive(self.app.runtime, self.env, mock.Mock(), shared, lambda: 1)
        item, _ = live._build_item(self.state, t1_job, now_mono=100.0)
        self.assertIsNotNone(item)
        self.assertEqual(item["topic_key"], self.root)
        self.assertTrue(item["turn_key"].startswith(f"{self.root}:"))

        # 4) Collector.counted 对管家主线 + 支线多题折叠去重，不影响幕僚长问题计数
        fake_asks = SimpleNamespace(
            waiting=[self.root, self.track1, self.track2, steward_rec["lead_topic_id"]],
            counts=lambda: {"waiting": 4, "stopped": 0, "stuck": 0},
        )
        fake_looked = SimpleNamespace(dismissed={}, asks=lambda *a, **kw: fake_asks)
        counts = Collector.counted(self.state, CHAT, T0 + 10, fake_looked)
        # root + track1 + track2 折成 1，加上 steward = 2
        self.assertEqual(counts["waiting"], 2)

    # ---- 块 3：web_sync 支线键折叠与 lane 共享 ----

    def test_block3_web_sync_folds_track_keys_and_lanes(self) -> None:
        lead_rec, steward_rec = self._create_lead_and_steward()
        sync = WebSync(self.app.runtime, self.env)
        sync.client = mock.Mock()
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT):
            self.assertEqual(sync._butler_key(self.track1), self.root)
            self.assertEqual(sync._butler_key(self.root), self.root)
            self.assertEqual(sync._butler_key(lead_rec["lead_topic_id"]), lead_rec["lead_topic_id"])
            self.assertEqual(sync._butler_key(steward_rec["lead_topic_id"]), steward_rec["lead_topic_id"])

            self.assertEqual(WebSync.lane_of({"topic_key": self.track1}, CHAT), f"topic:{self.root}")
            self.assertEqual(WebSync.lane_of({"topic_key": steward_rec["lead_topic_id"]}, CHAT), f"topic:{steward_rec['lead_topic_id']}")

            sync.touch_soon([self.track1, self.track2, steward_rec["lead_topic_id"]])
            self.assertEqual(sync.touch_due, {self.root, steward_rec["lead_topic_id"]})

    # ---- 块 3 + 铁律 3/4/5/6：主线答支线卡、不处理收支线题、精准停支线、队列与降级文案 ----

    def test_block3_web_ops_answer_aside_and_stop_tracks_with_iron_rules_3_4_5_6(self) -> None:
        self._seed_main_thread_with_steward(redaction=False)
        _, steward_rec = self._create_lead_and_steward()
        touched = []
        ops = Ops(self.env, on_touch=touched.append)

        # 准备支线 1 和支线 2 的问题卡与等待任务
        tok1, tok2 = "1111222233334444", "5555666677778888"
        write_job(self.state, "k-t1-wait", topic_id=self.track1, chat_id=CHAT, job_id=101, status="waiting_user", backend="claude")
        write_job(self.state, "k-t2-wait", topic_id=self.track2, chat_id=CHAT, job_id=102, status="waiting_user", backend="claude")
        write_json(self.state / "questions" / f"{tok1}.json", {
            "token": tok1, "topic_id": self.track1, "chat_id": CHAT, "job_id": 101, "job_key": "k-t1-wait",
            "status": "pending", "created_at": T0,
            "questions": [{"id": "q1", "question": "支线1方案？", "options": [{"label": "A"}, {"label": "B"}]}],
        })
        write_json(self.state / "questions" / f"{tok2}.json", {
            "token": tok2, "topic_id": self.track2, "chat_id": CHAT, "job_id": 102, "job_key": "k-t2-wait",
            "status": "pending", "created_at": T0 + 1,
            "questions": [{"id": "q1", "question": "支线2方案？", "options": [{"label": "X"}, {"label": "Y"}]}],
        })

        submitted = []
        claude_app = self.app.apps["claude"]
        with mock.patch.object(self.app.runtime.access, "owner_chat", return_value=CHAT), \
                mock.patch.object(self.app.runtime.access, "is_owner", return_value=True), \
                mock.patch.object(claude_app.questions, "submit_answer", side_effect=lambda ctx, chat, tok, fields, ev: submitted.append((ctx.topic_id, tok, fields))):
            # 1) 直接传 track1 答卡必须拒绝
            bad_ans = ops.run({"kind": "answer", "op_id": "op-a-bad", "topic_key": self.track1, "payload": {"token": tok1, "answers": {"q1": "A"}}})
            self.assertEqual(bad_ans[0], "failed")

            # 2) 从管家主线 BUTLER 答支线 1 的卡：成功并路由到原支线 track1
            ok_ans = ops.run({"kind": "answer", "op_id": "op-a-ok", "topic_key": self.root, "payload": {"token": tok1, "answers": {"q1": "A"}}})
            self.assertEqual(ok_ans[0], "done", ok_ans)
            self.assertEqual(submitted[0][0], self.track1)
            self.assertEqual(submitted[0][1], tok1)

            # 3) 铁律 5：保留「不处理」触发 retire_open_questions，对支线 2 收题不波及支线 1
            ok_aside = ops.run({"kind": "answer", "op_id": "op-aside", "topic_key": self.root, "payload": {"token": tok2, "aside": True}})
            self.assertEqual(ok_aside[0], "done", ok_aside)
            self.assertIn("已收掉", ok_aside[1])
            self.assertEqual(read_object(self.state / "questions" / f"{tok2}.json")["status"], "cancelled")
            self.assertEqual(read_object(self.state / "jobs" / "k-t2-wait.json")["status"], "cancelled")
            # 支线 1 任务保持原样
            self.assertEqual(read_object(self.state / "jobs" / "k-t1-wait.json")["status"], "waiting_user")

            # 4) stop 精准停支线（target_job_id）+ 过期 target_job_id 拒绝误停其他支线 + 直接传支线 key 被拒
            j1 = _fake_job(201, self.track1)
            j2 = _fake_job(202, self.track2)
            cancelled_jobs = []
            with mock.patch.object(self.app.runtime.jobs, "topic_jobs", side_effect=lambda tid, c: [j1] if tid == self.track1 else ([j2] if tid == self.track2 else [])), \
                    mock.patch.object(claude_app.controls, "cancel_reply_job_from_card", side_effect=lambda ctx, act, c, m: cancelled_jobs.append((act["job_id"], ctx.topic_id))):
                bad_stop_track = ops.run({"kind": "stop", "op_id": "op-st-bad", "topic_key": self.track1, "payload": {}})
                self.assertEqual(bad_stop_track[0], "failed")

                stale_stop = ops.run({"kind": "stop", "op_id": "op-st-stale", "topic_key": self.root, "payload": {"target_job_id": 199}})
                self.assertEqual(stale_stop[0], "failed")
                self.assertIn("#199", stale_stop[1])

                ok_stop = ops.run({"kind": "stop", "op_id": "op-st-202", "topic_key": self.root, "payload": {"target_job_id": 202}})
                self.assertEqual(ok_stop[0], "done", ok_stop)
                self.assertIn("#202", ok_stop[1])
                self.assertEqual(cancelled_jobs[0][0], "202")

            # 5) 铁律 3：幕僚长审阅中问题拒绝文案隔离不受影响
            tok_st = "9999000011112222"
            write_json(self.state / "questions" / f"{tok_st}.json", {
                "token": tok_st, "topic_id": steward_rec["lead_topic_id"], "chat_id": CHAT,
                "status": "pending", "created_at": T0,
                "triage": {"state": triage.HELD, "at": T0},
                "steward": {"id": steward_rec["id"], "name": "子房"},
                "questions": [{"id": "q1", "question": "审阅中？"}],
            })
            held_res = ops.run({"kind": "answer", "op_id": "op-st-held", "topic_key": steward_rec["lead_topic_id"], "payload": {"token": tok_st, "answers": {"q1": "好"}}})
            self.assertEqual(held_res[0], "failed")
            self.assertIn("审阅中", held_res[1])

            # 6) 铁律 4：独立 queued_inputs 托盘体系完整未改；stop_and_switch 拒绝管家与支线
            self.assertEqual(queued_inputs.list_items(self.state, self.root), [])
            refuse_ss = ops.run({"kind": "stop_and_switch", "op_id": "op-ss", "topic_key": self.track1, "payload": {"model": "codex:codex-model"}})
            self.assertEqual(refuse_ss[0], "failed")

        # 7) 铁律 6：question_display.answer_where 对管家/支线均附网页答题提示（不改 cards/question_cards.py）
        ctx = SimpleNamespace(state_dir=self.state)
        self.assertIn("网页工作台", question_display.answer_where(ctx, {"topic_id": self.root, "chat_id": CHAT}))
        self.assertIn("网页工作台", question_display.answer_where(ctx, {"topic_id": self.track1, "chat_id": CHAT}))


if __name__ == "__main__":
    unittest.main()
