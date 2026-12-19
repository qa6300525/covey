"""Regression tests for W51 Wave 4 (FEAT-028/030) backend fields: per-item ``must_owner``
projection (excluding tier-1 high-risk, owner_asked, approval metadata, secret, and steward
questions) and ordered ``asks.waiting_keys`` sync while preserving contract v63."""
from __future__ import annotations

import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app import answers, web_collect, web_pairing, web_sync
from covey.core import butler_tracks, web_sync as core_web_sync
from covey.core.butler import butler_topic_id


CHAT = "oc_owner_w51"


def _make_record(**overrides):
    base = {
        "token": "0123456789abcdef",
        "status": "pending",
        "topic_id": "topic-speed-w51",
        "chat_id": CHAT,
        "job_id": 101,
        "blocking": True,
        "created_at": 1700000000,
        "questions": [
            {
                "id": "q1",
                "kind": "other",
                "header": "格式",
                "question": "报告输出成什么格式？",
                "options": [
                    {"label": "Markdown 表格（推荐）", "description": "手机端更易读"},
                    {"label": "纯文本列表", "description": ""},
                ],
            },
        ],
    }
    base.update(overrides)
    return base


class QuestionMustOwnerTest(unittest.TestCase):
    def test_contract_version_stays_v63(self):
        self.assertEqual(core_web_sync.CONTRACT_VERSION, 63)
        self.assertEqual(core_web_sync.WAITING_KEYS_MAX, 500)

    def test_safe_and_tier1_high_risk_owner_asked_approval_secret_and_steward_classification(self):
        safe_q = {
            "id": "q_safe",
            "kind": "other",
            "question": "报告输出成什么格式？",
            "options": [{"label": "表格（推荐）"}, {"label": "列表"}],
        }
        self.assertFalse(answers.question_must_owner(safe_q))
        # 幕僚长审核题：即使题干和选项看起来安全，也严格标记 must_owner=True
        self.assertTrue(answers.question_must_owner(safe_q, steward=True))
        # 非映射防御
        self.assertTrue(answers.question_must_owner(None))

        blocked_cases = [
            ("deploy", {"id": "q", "kind": "deploy", "question": "继续发布吗？",
                        "options": [{"label": "发布（推荐）"}, {"label": "暂缓"}]}),
            ("delete", {"id": "q", "kind": "delete", "question": "清理旧目录吗？",
                        "options": [{"label": "清理（推荐）"}, {"label": "保留"}]}),
            ("spend", {"id": "q", "kind": "spend", "question": "升级付费档位吗？",
                       "options": [{"label": "升级（推荐）"}, {"label": "不升"}]}),
            ("send", {"id": "q", "kind": "send", "question": "发给群里所有人吗？",
                      "options": [{"label": "发送（推荐）"}, {"label": "只留本地"}]}),
            ("occupy", {"id": "q", "kind": "occupy", "question": "开 8 卡跑通宵吗？",
                        "options": [{"label": "开始（推荐）"}, {"label": "先不跑"}]}),
            ("owner_asked", {"id": "q", "kind": "owner_asked", "question": "按你前面交代的先定方案？",
                             "options": [{"label": "方案 A（推荐）"}, {"label": "方案 B"}]}),
            ("implicit_deploy_text", {"id": "q", "kind": "other", "question": "改完后直接部署上线吗？",
                                      "options": [{"label": "直接部署上线（推荐）"}, {"label": "只停分支"}]}),
            ("grants_approval_true", {"id": "q", "kind": "other", "question": "放行该命令吗？",
                                      "options": [{"label": "放行（推荐）", "grants_approval": True}, {"label": "拒绝"}]}),
            ("grants_approval_false", {"id": "q", "kind": "other", "question": "普通题？",
                                       "options": [{"label": "A（推荐）", "grants_approval": False}, {"label": "B"}]}),
            ("approval_meta", {"id": "q", "kind": "other", "approval": {"scope": "prod"}, "question": "确认？",
                               "options": [{"label": "是（推荐）"}, {"label": "否"}]}),
            ("deploy_meta", {"id": "q", "kind": "other", "deploy": True, "question": "确认？",
                             "options": [{"label": "是（推荐）"}, {"label": "否"}]}),
            ("is_secret", {"id": "q", "kind": "other", "isSecret": True, "question": "输入口令？",
                           "options": [{"label": "默认（推荐）"}, {"label": "手输"}]}),
        ]
        for name, item in blocked_cases:
            with self.subTest(case=name):
                self.assertTrue(answers.question_must_owner(item))

    def test_web_pairing_emits_must_owner_per_item_and_forces_true_for_steward(self):
        row = _make_record(
            questions=[
                {"id": "q1", "kind": "other", "question": "输出格式？",
                 "options": [{"label": "表格（推荐）"}, {"label": "列表"}]},
                {"id": "q2", "kind": "deploy", "question": "现在发布吗？",
                 "options": [{"label": "发布（推荐）"}, {"label": "暂缓"}]},
                {"id": "q3", "kind": "owner_asked", "question": "由你拍板命名？",
                 "options": [{"label": "短名（推荐）"}, {"label": "全名"}]},
                {"id": "q4", "kind": "other", "question": "普通确认",
                 "options": [{"label": "允许（推荐）", "grants_approval": True}, {"label": "拒绝"}]},
            ],
        )
        view = web_pairing.question(row, "topic-speed-w51", 1)
        self.assertIsNotNone(view)
        self.assertEqual([item["must_owner"] for item in view["questions"]], [False, True, True, True])

        steward_row = _make_record(
            steward={
                "id": "sw1",
                "name": "幕僚长",
                "project_key": "proj1",
                "project_name": "巡检",
                "lead": False,
                "risk": "",
            },
            questions=[
                {"id": "q1", "kind": "other", "question": "选哪套格式？",
                 "options": [{"label": "表格（推荐）"}, {"label": "列表"}]},
                {"id": "q2", "kind": "other", "question": "需要附明细吗？",
                 "options": [{"label": "附（推荐）"}, {"label": "不附"}]},
            ],
        )
        steward_view = web_pairing.question(steward_row, "topic-speed-w51", 1)
        self.assertIsNotNone(steward_view)
        self.assertEqual([item["must_owner"] for item in steward_view["questions"]], [True, True])


class WaitingKeysSyncTest(unittest.TestCase):
    def test_collector_counted_emits_ordered_waiting_keys_with_butler_track_folding_and_cap(self):
        root = butler_topic_id(CHAT)
        track1 = butler_tracks.track_topic_id(CHAT, 1)
        track2 = butler_tracks.track_topic_id(CHAT, 2)
        fake_asks = SimpleNamespace(
            waiting=(track1, "topic-a", root, track2, "topic-b", "topic-a"),
            counts=lambda: {"waiting": 6, "stopped": 1, "stuck": 0},
        )
        fake_looked = SimpleNamespace(dismissed={}, asks=lambda *a, **kw: fake_asks)
        with mock.patch.object(web_collect.web_ended, "active", return_value={}), \
                mock.patch.object(web_collect.board_read, "waits", return_value=SimpleNamespace(all=())):
            counts = web_collect.Collector.counted(Path("/tmp/nonexistent-state"), CHAT, 1700000000.0, fake_looked)
        self.assertEqual(counts["waiting"], 3)
        self.assertEqual(counts["waiting_keys"], [root, "topic-a", "topic-b"])
        self.assertNotIn("waiting_keys_truncated", counts)

        # 超过 500 条时截断并显式标记 waiting_keys_truncated
        many = tuple(f"t-{i}" for i in range(505))
        fake_many = SimpleNamespace(waiting=many, counts=lambda: {"waiting": 505, "stopped": 0, "stuck": 0})
        fake_looked_many = SimpleNamespace(dismissed={}, asks=lambda *a, **kw: fake_many)
        with mock.patch.object(web_collect.web_ended, "active", return_value={}), \
                mock.patch.object(web_collect.board_read, "waits", return_value=SimpleNamespace(all=())):
            many_counts = web_collect.Collector.counted(Path("/tmp/nonexistent-state"), CHAT, 1700000000.0, fake_looked_many)
        self.assertEqual(len(many_counts["waiting_keys"]), 500)
        self.assertEqual(many_counts["waiting_keys"][0], "t-0")
        self.assertEqual(many_counts["waiting_keys"][-1], "t-499")
        self.assertTrue(many_counts["waiting_keys_truncated"])

    def test_push_asks_dedupes_and_caps_waiting_keys(self):
        sync = object.__new__(web_sync.WebSync)
        sync.sent = {}
        sync.asks_tried = ""
        sync.asks_failed = 0
        sync.sent_changed = False
        sync.backlog_lock = threading.Lock()
        sync.runtime = SimpleNamespace(log=lambda *_: None)
        posted = []
        sync._stamp_sync_seq = lambda items, locked=False: items
        sync._post_upsert = lambda payload: posted.append(payload)
        sync._record_sent_locked = lambda sent, items: sent.update({(i["type"], i["key"]): i["rev"] for i in items})

        collector = SimpleNamespace(
            asks={"waiting": 2, "stopped": 0, "stuck": 0, "waiting_keys": [" t2 ", "", "t1", "t2"]},
        )
        self.assertEqual(sync.push_asks(collector), 1)
        data = posted[0]["items"][0]["data"]
        self.assertEqual(data["waiting_keys"], ["t2", "t1"])
        self.assertNotIn("waiting_keys_truncated", data)

        collector.asks = {
            "waiting": 505,
            "stopped": 0,
            "stuck": 0,
            "waiting_keys": [f"k-{i}" for i in range(505)],
        }
        self.assertEqual(sync.push_asks(collector), 1)
        capped = posted[1]["items"][0]["data"]
        self.assertEqual(len(capped["waiting_keys"]), 500)
        self.assertTrue(capped["waiting_keys_truncated"])


if __name__ == "__main__":
    unittest.main()
