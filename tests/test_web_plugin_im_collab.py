"""Data contract v95, the chat area's third batch: the state of a 直答话题 under the owner's own messages in a plugin's chat
(``covey_topic``) and the topic fetched, looked at and stopped from there; a 代发 draft's and a 代答 contact's ids on the platform,
with the 代答 replies held back; Markdown sending (``format``, ``send_markdown``), the platform's recall and edit windows, search
filters (``search_filters``) and a chat's resources (``im_chat_resources``); and the card contract: words cleaned only of the
plugin's own secrets, column width and alignment, coloured words and inline tags (``rich``), the last row of buttons kept."""
from __future__ import annotations

import dataclasses
import json
import os
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.plugins.manager import PluginManager
from covey.app.turns import saved_send
from covey.app.web import web_collect, web_panels, web_plugins
from covey.core import agent_command, channel_ids, plugin_logs, plugin_manifest, plugin_store, web_sync
from covey.core.channels import ChannelTarget
from covey.core.topics import message_topic, remember_topic_message
from support.records import write_job, write_topic
import test_web_plugin_im_interactions as interactions
from test_web_plugin_im_ops import FAKE_IM_PLUGIN_SCRIPT, _im_manifest
from test_web_sync import T0, WebCase

NEW_CAPABILITIES = ("send_markdown", "search_filters", "chat_resources")
SECRET = "plugin-own-secret-0001"
ACCOUNT = "acct-1"
SPACE = channel_ids.make_chat_id("chat-im", ACCOUNT, "c_agent")
AGENT_TOPIC = "d" * 32

COLLAB_HANDLERS = '''
        if method == "im.send" and params.get("chat_id") == "c_md":
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "outcome": "SENT", "msg_id": "md_" + params.get("format", "plain"), "chat_id": "c_md"}})
            continue

        if method == "im.edit" and params.get("chat_id") == "c_md":
            send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "msg_id": "e_" + params.get("format", "plain")}})
            continue

        if method == "im.search" and params.get("chat_id") == "c_filter":
            said = "|".join(str(params.get(k)) for k in ("query", "sender_ids", "time_from", "time_to", "attachment_types"))
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "contacts": [], "chats": [], "messages": [{"msg_id": "f1", "chat_id": "c_filter", "text": said}]}})
            continue

        if method == "im.chat_resources":
            items = [
                {"msg_id": "r1", "kind": "file", "title": "周报.pdf", "sender_id": "u1", "sender_name": "甲",
                 "created_at": 1796000000, "resource_key": "file_k", "size_bytes": 2048, "mime": "application/pdf", "echo": 1},
                {"msg_id": "r2", "kind": "doc", "title": "设计 token=top-secret-token-value-123456",
                 "url": "https://docs.example.com/d", "doc_type": "Docx"},
                {"msg_id": "r3", "kind": "link", "title": "坏链接", "url": "javascript:alert(1)"},
                {"msg_id": "", "kind": "file", "title": "没编号"},
                {"msg_id": "r5", "kind": "song", "title": "不认识的类别"},
                {"msg_id": "r6", "kind": "image", "title": " "},
                {"msg_id": "r7", "kind": "image",
                 "title": params["kind"] + "|" + ",".join(params.get("sender_ids") or []) + "|" + str(params.get("time_from"))},
            ]
            send({"jsonrpc": "2.0", "id": rid, "result": {"items": items, "has_more": True, "cursor": "next-1", "echo": params}})
            continue

        if method == "im.messages" and params.get("chat_id") == "c_agent":
            me = {"id": "u_self", "name": "我", "is_self": True}
            send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_agent", "messages": [
                {"msg_id": "9001", "sender": me, "text": "/agent 查一下"},
                {"msg_id": "9002", "sender": me, "text": "查到了"},
                {"msg_id": "9003", "sender": {"id": "u2", "name": "乙"}, "text": "/agent 别人发的"},
                {"msg_id": "9004", "sender": me, "text": "随便说一句"},
            ], "recall_window_seconds": 86400, "edit_window_seconds": -5}})
            continue

        if method == "im.merge_forward" and params.get("msg_id") == "mf_pic":
            send({"jsonrpc": "2.0", "id": rid, "result": {"messages": [
                {"msg_id": "in_pic", "text": "", "card": {"blocks": [
                    {"type": "image", "resource_key": "img_known", "alt": "图", "image_id": "b" * 32}]}},
            ]}})
            continue

'''
_ANCHOR = '    if method == "im.chats":\n'
assert FAKE_IM_PLUGIN_SCRIPT.count(_ANCHOR) == 1
COLLAB_PLUGIN_SCRIPT = FAKE_IM_PLUGIN_SCRIPT.replace(_ANCHOR, textwrap.indent(textwrap.dedent(COLLAB_HANDLERS), "    ") + _ANCHOR)


def _manifest(plugin_id: str, caps: bool) -> dict:
    mf = _im_manifest(plugin_id, send_text=True, media_read=True)
    mf["contributes"]["workbench"][0]["capabilities"].update(
        dict.fromkeys((*NEW_CAPABILITIES, "edit_own_message", "merge_forward_detail"), caps))
    return mf


def _norm(raw: dict, redactor) -> dict | None:
    return web_plugins._normalize_im_card(raw, redactor)


class CardContractTest(unittest.TestCase):
    def setUp(self):
        self.redactor = plugin_logs.PluginLogRing("chat-im")
        self.redactor.set_secrets([SECRET])

    def test_card_words_keep_their_code_spans_and_hide_only_the_plugins_own_secrets(self):
        card = _norm({"header": {"title": "复审 Bearer 说明", "tags": [{"text": "token=x", "tone": "red"}]}, "blocks": [
            {"type": "markdown", "content": f"过滤 `token=` 等敏感参数，可选 bearer 鉴权，`Authorization: <redacted>` 已修；密钥 {SECRET}"},
            {"type": "fields", "items": [{"markdown": "**参数** `password=` 只写不读"}]},
        ]}, self.redactor)
        content = card["blocks"][0]["content"]
        self.assertIn("`token=` 等敏感参数", content)
        self.assertIn("可选 bearer 鉴权", content)
        self.assertIn("`Authorization: <redacted>` 已修", content)
        self.assertEqual(content.count("`"), 4, "every code span closed as written")
        self.assertNotIn(SECRET, content)
        self.assertTrue(content.endswith("密钥 ***"))
        self.assertEqual(card["blocks"][1]["items"][0]["markdown"], "**参数** `password=` 只写不读")
        self.assertEqual(card["header"]["title"], "复审 Bearer 说明")
        self.assertEqual(card["header"]["tags"][0]["text"], "token=x")
        # Outside a card (a message's text, a transcript, a profile) the generic patterns still hold.
        self.assertEqual(web_plugins._clean_card_text("token=abc123", self.redactor, 100)[0], "token=***")
        self.assertEqual(self.redactor.strip_known(f"a {SECRET} token=abc"), "a [已隐藏] token=abc")

    def test_columns_keep_the_width_and_alignment_the_page_draws(self):
        card = _norm({"blocks": [{"type": "columns", "columns": [
            {"width": "Auto", "align": "center", "valign": "center", "blocks": [{"type": "markdown", "content": "左"}]},
            {"width": 120, "weight": 2, "blocks": [{"type": "markdown", "content": "中"}]},
            {"width": "huge", "align": "middle", "valign": "baseline", "blocks": [{"type": "markdown", "content": "右"}]},
            {"width": 9000, "blocks": [{"type": "markdown", "content": "宽"}]},
            {"width": True, "blocks": []},
        ]}]}, self.redactor)
        first, second, third, fourth, empty = card["blocks"][0]["columns"]
        self.assertEqual((first["width"], first["align"], first["valign"]), ("auto", "center", "center"))
        self.assertEqual((second["width"], second["weight"]), (120, 2))
        for key in ("width", "align", "valign"):
            self.assertNotIn(key, third)
        self.assertNotIn("width", fourth)
        self.assertEqual(empty, {"blocks": []}, "an empty column keeps its place beside the others")
        self.assertIsNone(_norm({"blocks": [{"type": "columns", "columns": [{"blocks": []}, {"blocks": []}]}]}, self.redactor),
                          "a set of empty columns draws nothing")

    def test_a_rich_block_carries_coloured_words_and_inline_tags(self):
        card = _norm({"blocks": [{"type": "rich", "blocks": [
            {"type": "paragraph", "spans": [
                {"type": "text", "text": "失败", "tone": "red", "marks": ["bold"]},
                {"type": "text", "text": "默认", "tone": "default"},
                {"type": "text", "text": "怪色", "tone": "rainbow"},
                {"type": "tag", "text": "P0", "tone": "orange"},
                {"type": "tag", "text": "灰", "tone": "plaid"},
                {"type": "tag", "text": " "},
            ]},
            {"type": "list_item", "ordered": True, "index": 2, "spans": [{"type": "text", "text": "第二步 `token=` 原样"}]},
            {"type": "nonsense"},
        ]}]}, self.redactor)
        rich = card["blocks"][0]
        self.assertEqual(rich["type"], "rich")
        para, item = rich["blocks"]
        self.assertEqual(para["spans"], [
            {"type": "text", "text": "失败", "marks": ["bold"], "tone": "red"},
            {"type": "text", "text": "默认"},
            {"type": "text", "text": "怪色"},
            {"type": "tag", "text": "P0", "tone": "orange"},
            {"type": "tag", "text": "灰"},
        ])
        self.assertEqual(item, {"type": "list_item", "ordered": True, "index": 2,
                                "spans": [{"type": "text", "text": "第二步 `token=` 原样"}]})
        self.assertIsNone(_norm({"blocks": [{"type": "rich", "blocks": [{"type": "paragraph", "spans": []}]}]}, self.redactor))
        # A message's own rich text takes the colour and the tags too, and keeps the generic rule.
        blocks = web_plugins._normalize_rich_blocks([{"type": "paragraph", "spans": [
            {"type": "text", "text": "token=abc", "tone": "green"}, {"type": "tag", "text": "新", "tone": "blue"}]}], self.redactor)
        self.assertEqual(blocks[0]["spans"], [{"type": "text", "text": "token=***", "tone": "green"},
                                              {"type": "tag", "text": "新", "tone": "blue"}])

    def test_the_last_row_of_buttons_stays_however_long_the_card(self):
        body = [{"type": "markdown", "content": f"第 {i} 段"} for i in range(80)]
        buttons = {"type": "actions", "items": [{"label": "批准", "kind": "button", "style": "primary"}]}
        card = _norm({"blocks": [*body, buttons]}, self.redactor)
        self.assertIs(card["truncated"], True)
        self.assertEqual(len(card["blocks"]), web_plugins.IM_CARD_MAX_BLOCKS)
        self.assertEqual(card["blocks"][-1], {"type": "actions", "items": [{"label": "批准", "kind": "button", "style": "primary"}]})
        self.assertEqual(card["blocks"][-2]["content"], f"第 {web_plugins.IM_CARD_MAX_BLOCKS - 2} 段")
        # A bar of buttons made of a column set with one button a column is a row of buttons too.
        bar = {"type": "columns", "columns": [{"blocks": [{"type": "actions", "items": [{"label": "打开"}]}]},
                                              {"blocks": [{"type": "actions", "items": [{"label": "关闭"}]}]}]}
        card = _norm({"blocks": [*body, bar]}, self.redactor)
        self.assertEqual(card["blocks"][-1]["type"], "columns")
        self.assertEqual([col["blocks"][0]["items"][0]["label"] for col in card["blocks"][-1]["columns"]], ["打开", "关闭"])
        # A row with a word in it is content, cut like the rest.
        mixed = {"type": "columns", "columns": [{"blocks": [{"type": "markdown", "content": "说明"}]},
                                                {"blocks": [{"type": "actions", "items": [{"label": "去看"}]}]}]}
        card = _norm({"blocks": [*body, mixed]}, self.redactor)
        self.assertEqual(card["blocks"][-1]["type"], "markdown")
        # Over 16 KiB: the body is cut before the buttons and a note says so.
        big = [{"type": "markdown", "content": "长" * 3900} for _ in range(8)]
        card = _norm({"blocks": [*big, buttons]}, self.redactor)
        self.assertEqual(card["blocks"][-1]["type"], "actions")
        self.assertEqual(card["blocks"][-2], {"type": "note", "content": web_plugins.IM_CARD_TRUNCATED_NOTE})
        self.assertLessEqual(web_plugins._json_bytes(card), web_plugins.IM_CARD_MAX_BYTES)
        self.assertIs(card["truncated"], True)

    def test_the_wrappers_count_for_nothing_only_what_they_hold(self):
        wrapped = [{"type": "container", "blocks": [{"type": "panel", "title": "x", "blocks": [
            {"type": "markdown", "content": f"{i}"}]}]} for i in range(web_plugins.IM_CARD_MAX_BLOCKS)]
        card = _norm({"blocks": wrapped}, self.redactor)
        self.assertNotIn("truncated", card)
        self.assertEqual(len(card["blocks"]), web_plugins.IM_CARD_MAX_BLOCKS)
        empty_panel = _norm({"blocks": [{"type": "panel", "title": "只有标题", "blocks": []}]}, self.redactor)
        self.assertEqual(empty_panel["blocks"], [{"type": "panel", "title": "只有标题", "blocks": []}])


class PayloadTest(unittest.TestCase):
    def check(self, **payload):
        return web_plugins._validate_payload({"plugin_id": "chat-im", **payload})

    def test_format_is_passed_on_only_when_it_is_markdown(self):
        base = {"action": "im_send", "client_msg_id": "c1", "chat_id": "c_md", "text": "**粗**"}
        self.assertEqual(self.check(**base, format="markdown")["format"], "markdown")
        self.assertNotIn("format", self.check(**base, format="plain"))
        self.assertNotIn("format", self.check(**base))
        with self.assertRaisesRegex(ValueError, "plain 或 markdown"):
            self.check(**base, format="html")
        reply = self.check(action="im_reply", client_msg_id="c2", chat_id="c_md", reply_to_msg_id="m1", text="x", format="markdown")
        self.assertEqual(reply["format"], "markdown")
        edit = self.check(action="im_edit", chat_id="c_md", msg_id="m1", text="x", format="markdown")
        self.assertEqual(edit["format"], "markdown")

    def test_search_filters_and_an_empty_query_with_them(self):
        clean = self.check(action="im_search", query="", chat_id="c_filter", sender_ids=["u1", "u1", "u2"], time_from=10,
                           time_to=20, attachment_types=["file", "doc", "file"])
        self.assertEqual((clean["query"], clean["sender_ids"], clean["attachment_types"]), ("", ["u1", "u2"], ["file", "doc"]))
        self.assertEqual((clean["time_from"], clean["time_to"]), (10, 20))
        with self.assertRaisesRegex(ValueError, "query 不能为空"):
            self.check(action="im_search", query="")
        with self.assertRaisesRegex(ValueError, "不能晚于"):
            self.check(action="im_search", query="周报", time_from=30, time_to=20)
        with self.assertRaisesRegex(ValueError, "秒级时间戳"):
            self.check(action="im_search", query="周报", time_from=True)
        with self.assertRaisesRegex(ValueError, "attachment_types"):
            self.check(action="im_search", query="周报", attachment_types=["zip"])
        with self.assertRaisesRegex(ValueError, "一次最多"):
            self.check(action="im_search", query="周报", sender_ids=[f"u{i}" for i in range(11)])

    def test_chat_resources_take_a_kind_and_the_same_filters(self):
        clean = self.check(action="im_chat_resources", chat_id="c1", kind="media", limit=50, sender_ids=["u1"])
        self.assertEqual((clean["kind"], clean["limit"], clean["sender_ids"]), ("media", web_plugins.IM_RESOURCES_MAX, ["u1"]))
        self.assertEqual(self.check(action="im_chat_resources", chat_id="c1", kind="doc")["limit"], 30)
        with self.assertRaisesRegex(ValueError, "limit"):
            self.check(action="im_chat_resources", chat_id="c1", kind="file", limit=51)
        with self.assertRaisesRegex(ValueError, "kind"):
            self.check(action="im_chat_resources", chat_id="c1", kind="image")
        with self.assertRaisesRegex(ValueError, "chat_id"):
            self.check(action="im_chat_resources", kind="file")
        with self.assertRaisesRegex(ValueError, "attachment_types"):
            self.check(action="im_chat_resources", chat_id="c1", kind="file", attachment_types=["file"])

    def test_the_new_capabilities_are_known_and_none_asks_for_more_permission(self):
        for capability in NEW_CAPABILITIES:
            self.assertIn(capability, plugin_manifest.WORKBENCH_CAPABILITY_KEYS)
            self.assertNotIn(capability, plugin_manifest.WORKBENCH_WRITE_GRANTS)
        self.assertEqual(web_plugins.IM_ACTION_CAPABILITY["im_chat_resources"][0], "chat_resources")
        self.assertIn("im_chat_resources", web_plugins.READ_ACTIONS)
        self.assertIn("im.chat_resources", web_plugins.HOST_TO_PLUGIN_RPCS)


class OutsideTopicTest(unittest.TestCase):
    def test_only_a_plugins_direct_answer_topic_outside_the_owners_chats_is_one(self):
        base = {"chat_id": SPACE, "answer_only": True, "external_session": {"channel": "chat-im"}}
        self.assertEqual(agent_command.outside_chat(base), SPACE)
        self.assertEqual(agent_command.outside_chat({**base, "answer_only": False}), "")
        self.assertEqual(agent_command.outside_chat({**base, "proxy": {"name": "张三"}}), "")
        self.assertEqual(agent_command.outside_chat({**base, "external_session": None}), "")
        self.assertEqual(agent_command.outside_chat({**base, "chat_id": "oc_demo_chat"}), "", "a chat of the bot's own")
        self.assertEqual(agent_command.outside_chat({**base, "chat_id": "ch_web_owner"}), "")
        self.assertEqual(agent_command.outside_chat(None), "")

    def test_a_reply_sent_on_a_plugins_channel_is_noted_as_the_topics(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            ctx = SimpleNamespace(state_dir=state, topic_id=AGENT_TOPIC)
            target = ChannelTarget(channel="chat-im", account_id=ACCOUNT, chat_id=SPACE)
            canonical = channel_ids.make_message_id("chat-im", ACCOUNT, "9100")
            runtime = SimpleNamespace(log=mock.Mock())
            saved_send._remember_sent(runtime, ctx, target, ["9002", canonical, ""])
            self.assertEqual(message_topic(state, SPACE, channel_ids.make_message_id("chat-im", ACCOUNT, "9002")), AGENT_TOPIC)
            self.assertEqual(message_topic(state, SPACE, canonical), AGENT_TOPIC, "an id already canonical is kept as it is")
            with mock.patch.object(saved_send, "remember_topic_message", side_effect=OSError("disk")):
                saved_send._remember_sent(runtime, ctx, target, ["9003"])
            runtime.log.assert_called_once()


class OwnerSendAndProxyTest(unittest.TestCase):
    def test_a_draft_says_the_chat_and_the_person_it_goes_to(self):
        row = {"id": "d1", "status": "drafted", "text": "周三见", "created_at": 1796000000.0,
               "recipient": {"kind": "p2p", "name": "张三", "open_id": "ou_demo_person", "chat_id": "oc_demo_chat"}}
        view = web_collect.draft_view(row)
        self.assertEqual((view["target_chat_id"], view["target_open_id"]), ("oc_demo_chat", "ou_demo_person"))
        self.assertNotIn("open_id", view["recipient"])
        bare = web_collect.draft_view({**row, "recipient": {"kind": "group", "name": "群", "chat_id": "has space"}})
        self.assertNotIn("target_chat_id", bare)
        self.assertNotIn("target_open_id", bare)

    def test_a_contact_says_its_ids_and_the_replies_held_back(self):
        self.assertEqual(web_panels.proxy_targets({"kind": "p2p", "target": "ou_demo_person", "chat_id": "oc_demo_p2p"}),
                         {"target_open_id": "ou_demo_person", "target_chat_id": "oc_demo_p2p"})
        self.assertEqual(web_panels.proxy_targets({"kind": "group", "target": "oc_demo_group"}), {"target_chat_id": "oc_demo_group"})
        batches = [{"id": f"b{i}", "contact": "p2p:ou_demo_person", "reply": f"回复 {i}", "updated_at": 100 + i,
                    "reason": "命中发前检查"} for i in range(5)]
        batches += [{"id": "long", "contact": "group:oc_demo_group", "reply": "长" * 3000, "updated_at": 50},
                    {"id": "none", "contact": "group:oc_demo_group", "reply": "", "updated_at": 60}]
        held = web_panels.proxy_held(batches)
        person = held["p2p:ou_demo_person"]
        self.assertEqual([row["id"] for row in person["held"]], ["b4", "b3", "b2"])
        self.assertEqual(person["held_more"], 2)
        self.assertEqual(person["held"][0], {"id": "b4", "text": "回复 4", "at": 104, "reason": "命中发前检查"})
        group = held["group:oc_demo_group"]["held"]
        self.assertEqual(len(group), 1)
        self.assertEqual(len(group[0]["text"]), web_panels.PROXY_HELD_CHARS)
        self.assertTrue(group[0]["text"].endswith("…"))


class WebPluginImCollabTest(WebCase):
    def setUp(self):
        super().setUp()
        self.plugin_tmp = tempfile.TemporaryDirectory(dir=os.environ.get("BRIDGE_TEST_EXEC_TMPDIR") or None)
        self.plugin_root = Path(self.plugin_tmp.name)
        self.paths = plugin_store.resolve_paths(data_home=self.plugin_root / "data", state_dir=self.state)
        plugin_store.ensure_layout(self.paths)
        self.mgr = PluginManager(self.paths)
        self.runtime.plugins = self.mgr
        self.runtime.access.is_owner = lambda uid: True
        self.env.features = ()
        self.web.contract = web_sync.CONTRACT_VERSION
        self.web.writes_acks = True
        self.seq = 0
        self._install("chat-im", _manifest("chat-im", True), COLLAB_PLUGIN_SCRIPT)
        self._install("plain-im", _manifest("plain-im", False), COLLAB_PLUGIN_SCRIPT)
        self.sync.inbox_once()

    def tearDown(self):
        try:
            self.sync.ops.web_plugins.wait_workers(timeout=2.0)
        finally:
            self.mgr.close()
            self.plugin_tmp.cleanup()
        super().tearDown()

    _install = interactions.WebPluginImInteractionsTest._install
    _run_op = interactions.WebPluginImInteractionsTest._run_op

    def test_markdown_goes_to_the_plugin_only_when_its_entry_declares_it(self):
        base = {"action": "im_send", "chat_id": "c_md", "text": "**粗** 和 `码`"}
        sent = self._run_op(**base, plugin_id="chat-im", client_msg_id="md-1", format="markdown")
        self.assertEqual((sent["state"], sent["data"]["outcome"], sent["data"]["msg_id"]), ("done", "SENT", "md_markdown"))
        plain = self._run_op(**base, plugin_id="chat-im", client_msg_id="md-2")
        self.assertEqual(plain["data"]["msg_id"], "md_plain", "plain is not passed on")
        refused = self._run_op(**base, plugin_id="plain-im", client_msg_id="md-3", format="markdown")
        self.assertEqual((refused["data"]["outcome"], refused["data"]["error_code"]), ("NOT_SENT", "unsupported"))
        edit = self._run_op(action="im_edit", plugin_id="chat-im", chat_id="c_md", msg_id="m1", text="**改**", format="markdown")
        self.assertEqual((edit["data"]["ok"], edit["data"]["msg_id"]), (True, "e_markdown"))
        no_edit = self._run_op(action="im_edit", plugin_id="plain-im", chat_id="c_md", msg_id="m1", text="改", format="markdown")
        self.assertEqual((no_edit["data"]["ok"], no_edit["data"]["error_code"]), (False, "unsupported"))

    def test_search_filters_reach_a_plugin_that_declares_them_and_no_other(self):
        got = self._run_op(action="im_search", plugin_id="chat-im", query="", chat_id="c_filter", sender_ids=["u1"],
                           time_from=100, attachment_types=["file"])
        self.assertEqual(got["state"], "done", got)
        self.assertEqual(got["data"]["messages"][0]["text"], "None|['u1']|100|None|['file']", "an empty query is not passed on")
        refused = self._run_op(action="im_search", plugin_id="plain-im", query="周报", chat_id="c_filter", sender_ids=["u1"])
        self.assertEqual((refused["data"]["ok"], refused["data"]["error_code"]), (False, "unsupported"))
        plain = self._run_op(action="im_search", plugin_id="plain-im", query="周报", chat_id="c_filter")
        self.assertEqual(plain["state"], "done", "no filter, nothing to declare")

    def test_a_chats_resources_come_cleaned_a_page_at_a_time(self):
        got = self._run_op(action="im_chat_resources", plugin_id="chat-im", chat_id="c1", kind="file", sender_ids=["u1"],
                           time_from=5)
        self.assertEqual(got["state"], "done", got)
        data = got["data"]
        self.assertNotIn("echo", data)
        self.assertNotIn("top-secret-token-value-123456", json.dumps(data, ensure_ascii=False))
        self.assertEqual((data["kind"], data["has_more"], data["cursor"]), ("file", True, "next-1"))
        self.assertEqual([item["msg_id"] for item in data["items"]], ["r1", "r2", "r3", "r7"])
        first, doc, bad_link, echo = data["items"]
        self.assertEqual(first, {"msg_id": "r1", "kind": "file", "title": "周报.pdf", "sender_id": "u1", "sender_name": "甲",
                                 "created_at": 1796000000, "resource_key": "file_k", "size_bytes": 2048, "mime": "application/pdf"})
        self.assertEqual((doc["url"], doc["doc_type"]), ("https://docs.example.com/d", "docx"))
        self.assertNotIn("url", bad_link)
        self.assertEqual(echo["title"], "file|u1|5")
        refused = self._run_op(action="im_chat_resources", plugin_id="plain-im", chat_id="c1", kind="link")
        self.assertEqual((refused["data"]["ok"], refused["data"]["error_code"]), (False, "unsupported"))

    def test_a_merge_forwards_pictures_get_the_ids_the_page_has(self):
        known = {"img_known": {"id": "a" * 32, "w": 10, "h": 10}}
        plugins = self.sync.ops.web_plugins
        images = dataclasses.replace(plugins.images, known=lambda pid, kind, keys: {k: known[k] for k in keys if k in known})
        with mock.patch.object(plugins, "images", images):
            got = self._run_op(action="im_merge_forward", plugin_id="chat-im", chat_id="c1", msg_id="mf_pic")
        self.assertEqual(got["state"], "done", got)
        block = got["data"]["messages"][0]["card"]["blocks"][0]
        self.assertEqual(block["image_id"], "a" * 32, "Covey's id, never the plugin's")

    def _agent_topic(self, status="running"):
        write_topic(self.state, topic_id=AGENT_TOPIC, chat_id=SPACE, harness_id="claude", topic_number=2047,
                    answer_only=True, external_session={"channel": "chat-im", "account_id": ACCOUNT, "chat_id": SPACE,
                                                        "chat_title": "项目群", "isolated": True})
        write_job(self.state, "k-agent", topic_id=AGENT_TOPIC, chat_id=SPACE, job_id=1, status=status, model="opus",
                  message_id=channel_ids.make_message_id("chat-im", ACCOUNT, "9001"))
        remember_topic_message(self.state, AGENT_TOPIC, SPACE, channel_ids.make_message_id("chat-im", ACCOUNT, "9001"))
        saved_send._remember_sent(self.runtime, SimpleNamespace(state_dir=self.state, topic_id=AGENT_TOPIC),
                                  ChannelTarget(channel="chat-im", account_id=ACCOUNT, chat_id=SPACE), ["9002"])
        adapter = SimpleNamespace(plugin_id="chat-im", channel_id="chat-im", status=lambda: SimpleNamespace(account_id=ACCOUNT))
        self.runtime.channels = SimpleNamespace(list_channels=lambda: [adapter])

    def test_the_owners_messages_of_a_direct_answer_topic_carry_its_state(self):
        self._agent_topic()
        got = self._run_op(action="im_messages", plugin_id="chat-im", chat_id="c_agent")
        self.assertEqual(got["state"], "done", got)
        data = got["data"]
        mark = {"key": AGENT_TOPIC, "number": 2047, "state": "在做", "tone": "running", "can_open": True}
        by_id = {msg["msg_id"]: msg for msg in data["messages"]}
        self.assertEqual(by_id["9001"]["covey_topic"], mark)
        self.assertEqual(by_id["9002"]["covey_topic"], mark, "its answer, noted when it went out")
        self.assertNotIn("covey_topic", by_id["9003"], "someone else's message is never looked up")
        self.assertNotIn("covey_topic", by_id["9004"])
        self.assertEqual(data["recall_window_seconds"], 86400)
        self.assertNotIn("edit_window_seconds", data, "a negative window is no window")
        # No channel of the plugin running: no state, the page as before.
        self.runtime.channels = SimpleNamespace(list_channels=lambda: [])
        again = self._run_op(action="im_messages", plugin_id="chat-im", chat_id="c_agent")
        self.assertNotIn("covey_topic", json.dumps(again["data"], ensure_ascii=False))

    def test_a_chat_reads_on_an_env_without_state_dir_when_no_channel_runs(self):
        # How an extension builds its own WebPlugins: the env is {features, runtime}, the state directory only on the runtime,
        # and no channel runs there. The page of messages comes as is, without the topic's state and without an error.
        self._agent_topic()
        runtime = SimpleNamespace(state_dir=self.state, plugins=self.mgr, log=lambda _m: None)
        light = web_plugins.WebPlugins(SimpleNamespace(features=(), runtime=runtime))
        self.addCleanup(light.wait_workers, 2.0)
        _, data, _ = light.execute({"action": "im_messages", "plugin_id": "chat-im", "chat_id": "c_agent"})
        self.assertEqual([msg["msg_id"] for msg in data["messages"]], ["9001", "9002", "9003", "9004"])
        self.assertNotIn("covey_topic", json.dumps(data, ensure_ascii=False))

    def test_the_page_fetches_such_a_topic_looks_at_it_and_may_stop_it_but_never_write_into_it(self):
        self._agent_topic(status="done")
        self.sync.push_once(T0)
        self.web.op("topic_fetch", 900, "op-fetch", AGENT_TOPIC)
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1])
        self.sync.touch_once(T0 + 10)
        item = [row for row in self.web.items("topic") if row["key"] == AGENT_TOPIC][-1]["data"]
        self.assertEqual(item["number"], 2047)
        self.assertEqual(item["outside"], {"title": "项目群"})
        self.assertEqual(item["ops"], list(web_sync.OUTSIDE_TOPIC_OPS))
        self.web.op("say", 901, "op-say", AGENT_TOPIC, text="接着做")
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "failed", "a write into it stays in the owner's chat, where it is no topic")
        self.web.op("seen", 902, "op-seen", AGENT_TOPIC)
        self.assertEqual(self.sync.inbox_once(), 1)
        self.assertEqual(self.web.acks[-1]["state"], "done", self.web.acks[-1])


if __name__ == "__main__":
    unittest.main()
