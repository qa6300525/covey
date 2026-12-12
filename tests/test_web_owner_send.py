"""Data contract v79 of the web page (docs/web.md): 代发草稿网页确认的完整字段采集、发件箱接线与双向 WebSync 触发。"""
from __future__ import annotations

import inspect
import sys
import time
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from covey.app import unified
from covey.app.proxy import owner_send
from covey.app.web import web_collect, web_settings, web_sync as web_sync_app
from covey.core import owner_send as owner_send_records
from test_web_sync import CHAT, TOPIC, WebCase
from test_web_v34 import V34Case

DRAFT_ID = "a" * 32


class DraftCollectV79Test(WebCase):
    def test_draft_view_and_later_and_drafts_emit_full_v79_fields_and_filter_old_uncertain(self):
        now = time.time()
        rows = [
            {
                "id": "1" * 32,
                "status": "drafted",
                "to_label": "张三",
                "recipient": {"name": "张三", "department": "基础平台", "email": "zs@example.com", "kind": "p2p", "open_id": "ou_secret", "chat_id": "oc_secret"},
                "why": "把联调结论同步给对方",
                "text": "第一行\n请确认【截止日期】和 {{版本}}",
                "link": "https://feishu.cn/msg/1",
                "created_at": now - 60,
                "updated_at": now - 10,
            },
            {
                "id": "2" * 32,
                "status": "drafted",
                "view": {"state": "choose"},
                "to": {"name": "张敏"},
                "text": "请帮忙看一下单子",
                "candidates": [
                    {"name": "张敏", "department": "算法", "email": "zm1@example.com", "kind": "p2p", "open_id": "ou_1"},
                    {"name": "张敏", "department": "产品", "email": "zm2@example.com", "kind": "p2p", "open_id": "ou_2"},
                ],
                "created_at": now - 50,
            },
            {
                "id": "3" * 32,
                "status": "sending",
                "to_label": "项目群",
                "recipient": {"name": "项目群", "kind": "group", "chat_id": "oc_grp"},
                "text": "发布完成了",
                "created_at": now - 40,
            },
            {
                "id": "4" * 32,
                "status": "unsent",
                "to_label": "李四",
                "text": "上次超时没发出去",
                "reason": "登录态过期",
                "created_at": now - 30,
            },
            {
                "id": "5" * 32,
                "status": "uncertain",
                "to_label": "王五",
                "text": "结果不确定但 24 小时内可见",
                "reason": "网络断开未收到回执",
                "created_at": now - 20,
                "ended_at": now - 600,
            },
            {
                "id": "6" * 32,
                "status": "uncertain",
                "to_label": "旧记录",
                "text": "超过 24 小时的 uncertain 不再推送",
                "created_at": now - 90000,
                "ended_at": now - 90000,
            },
            {
                "id": "7" * 32,
                "status": "sent",
                "to_label": "已发出",
                "text": "不再推送",
                "created_at": now - 10,
            },
        ]
        with mock.patch.object(web_collect.revisits, "enabled", return_value=False), \
                mock.patch.object(web_collect.owner_send, "enabled", return_value=True), \
                mock.patch.object(web_collect.owner_send_records, "topic_records", return_value=rows):
            out = web_collect.later_and_drafts(self.state, TOPIC)

        drafts = out["owner_send"]
        self.assertEqual([d["id"] for d in drafts], ["1" * 32, "2" * 32, "3" * 32, "4" * 32, "5" * 32])
        self.assertEqual([d["state"] for d in drafts], ["drafted", "choose", "sending", "unsent", "uncertain"])

        first = drafts[0]
        self.assertEqual(first["to_kind"], "p2p")
        self.assertEqual(first["recipient"], {"name": "张三", "department": "基础平台", "email": "zs@example.com"})
        self.assertNotIn("open_id", first["recipient"])
        self.assertEqual(first["why"], "把联调结论同步给对方")
        self.assertEqual(first["text"], "第一行\n请确认【截止日期】和 {{版本}}")
        self.assertEqual(first["digest"], owner_send_records.digest(first["text"]))
        self.assertEqual(first["placeholders"], ["【截止日期】", "{{版本}}"])
        self.assertEqual(first["preview"], "第一行 请确认【截止日期】和 {{版本}}")
        self.assertEqual(first["link"], "https://feishu.cn/msg/1")
        self.assertEqual(first["updated_at"], round(now - 10))

        choose = drafts[1]
        self.assertEqual(choose["to_kind"], "p2p")
        self.assertEqual(choose["candidates"], [
            {"index": 0, "name": "张敏", "department": "算法", "email": "zm1@example.com"},
            {"index": 1, "name": "张敏", "department": "产品", "email": "zm2@example.com"},
        ])
        self.assertNotIn("open_id", choose["candidates"][0])

        self.assertEqual(drafts[2]["to_kind"], "group")
        self.assertEqual(drafts[3]["reason"], "登录态过期")
        self.assertEqual(drafts[4]["reason"], "网络断开未收到回执")


class WebOwnerSendOpsTest(V34Case):
    def setUp(self):
        super().setUp()
        self.topic()
        self.sender = mock.Mock()
        self.sender.web_act.return_value = (True, "已开始以你的身份发给张三")
        self.env.owner_send = self.sender

    def test_owner_send_act_delegates_to_sender_and_pushes_updated_topic_with_ack(self):
        self.assertIn("owner_send_act", web_sync_app.PATCHES)
        ack = self.run_op(
            "owner_send_act",
            "op-os-1",
            topic=TOPIC,
            draft_id=DRAFT_ID,
            action="send",
            digest="a1b2c3d4e5f6",
            text="改过的正文",
        )
        self.assertEqual(ack["state"], "done", ack)
        self.assertIn("张三", ack["message"])
        self.sender.web_act.assert_called_once()
        args, kwargs = self.sender.web_act.call_args
        self.assertEqual((args[1], args[2]), (DRAFT_ID, "send"))
        self.assertEqual(args[3]["text"], "改过的正文")
        self.assertEqual((kwargs["owner"], kwargs["operator_id"], kwargs["op_id"], kwargs["chat_id"]),
                         (True, "ou_owner", "op-os-1", CHAT))

    def test_owner_send_act_enforces_owner_only_and_rejects_bad_inputs(self):
        # Extra key rejected.
        ack = self.run_op("owner_send_act", "op-os-bad1", topic=TOPIC, draft_id=DRAFT_ID, action="drop", extra="x")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("不认识 extra", ack["message"])

        # Project key rejected.
        ack = self.run_op("owner_send_act", "op-os-bad2", topic=TOPIC, project="proj1", draft_id=DRAFT_ID, action="drop")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("不带专项编号", ack["message"])

        # Non-owner refused.
        self.runtime.access.is_owner = lambda open_id: False
        ack = self.run_op("owner_send_act", "op-os-bad3", topic=TOPIC, draft_id=DRAFT_ID, action="drop")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("只有机器人的使用者", ack["message"])
        self.sender.web_act.assert_not_called()

        # Missing sender refused cleanly.
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.env.owner_send = None
        ack = self.run_op("owner_send_act", "op-os-bad4", topic=TOPIC, draft_id=DRAFT_ID, action="drop")
        self.assertEqual(ack["state"], "failed")
        self.assertIn("未启用代发", ack["message"])

    def test_websync_owner_send_changed_touches_topic_and_wakes_loop(self):
        self.sync.collector.touch = mock.Mock()
        self.sync.touch_soon = mock.Mock()
        self.sync.wake.clear()
        with mock.patch.object(web_sync_app.web_sync, "enabled", return_value=True):
            self.sync.owner_send_changed(TOPIC)
        self.sync.collector.touch.assert_called_once_with(TOPIC)
        self.assertTrue(self.sync.wake.is_set())
        self.sync.touch_soon.assert_called_once_with([TOPIC])

    def test_page_ops_exposes_owner_send_act_iff_enabled_and_unified_wires_hooks(self):
        with mock.patch.object(owner_send, "enabled", return_value=True):
            self.assertIn("owner_send_act", web_settings.page_ops())
        with mock.patch.object(owner_send, "enabled", return_value=False):
            self.assertNotIn("owner_send_act", web_settings.page_ops())
        src = inspect.getsource(unified.UnifiedBridgeApp._build_parts)
        self.assertIn("owner_send=self.proxy.owner_send", src)
        self.assertIn("self.proxy.owner_send.on_change = self.web_sync.owner_send_changed", src)


if __name__ == "__main__":
    import unittest

    unittest.main()
