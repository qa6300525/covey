"""End to end through ``plugin_op``, data contract v93: what a page of chat messages says beside the messages (threads with new
replies only inside them, where the owner had read up to, the newest mention of him), the fields a message's attachments and
cards add (a voice message's transcript, a video's cover, a document's type and icon, up to 20 names per reaction), voice and
video played in the page (``im_media`` kinds ``audio`` and ``media``), and the actions a chat plugin may now declare: link
previews, the emoji panel, a chat's details and announcement, a person's profile card (reads), pin and mute a chat (writes)."""
from __future__ import annotations

import json
import os
import re
import tempfile
import textwrap
from pathlib import Path

from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugin_images, web_plugins
from covey.core import plugin_manifest, plugin_store, web_sync
import test_web_plugin_im_interactions as interactions
from test_web_plugin_im_ops import FAKE_IM_PLUGIN_SCRIPT, _im_manifest
from test_web_sync import WebCase

DETAIL_CAPABILITIES = ("link_preview", "emoji_catalog", "chat_info", "user_profile", "set_chat_pin", "set_chat_mute")
API = Path(__file__).resolve().parents[1] / "web" / "shared" / "api.interface.ts"

DETAIL_HANDLERS = '''
        if method == "im.messages" and params.get("chat_id") == "c_marks":
            reactors = [f"成员{i}" for i in range(25)]
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "chat_id": "c_marks",
                "messages": [
                    {
                        "msg_id": "v1", "position": 41, "msg_type": "audio", "text": "[语音]",
                        "attachments": [{"kind": "audio", "name": "[语音]", "duration_sec": 4,
                                         "transcript": "今晚 token=top-secret-token-value-123456 上线" + "长" * 5000}],
                        "reactions": [{"key": "THUMBSUP", "emoji": "👍", "label": "赞", "count": 25, "users": reactors}],
                    },
                    {
                        "msg_id": "v2", "position": True, "msg_type": "media", "text": "[视频]",
                        "attachments": [
                            {"kind": "media", "name": "[视频]", "cover_key": "cov_1", "cover_width": 720, "cover_height": -3,
                             "cover_image_id": "f" * 32},
                            {"kind": "media", "name": "[视频]", "cover_key": "", "cover_width": 720, "transcript": 5},
                        ],
                    },
                    {
                        "msg_id": "v3", "position": 0, "msg_type": "text", "text": "看文档",
                        "link_cards": [
                            {"variant": "doc", "title": "上线清单", "url": "https://docs.example.com/x", "doc_type": "Sheet",
                             "icon_key": "ic_1", "cover_key": "cv_1"},
                            {"variant": "doc", "title": "坏类型", "doc_type": "a b", "icon_key": 7},
                        ],
                    },
                ],
                "thread_activity": [
                    {"root_msg_id": "r1", "thread_id": "r1", "root_title": "查询近期 PR 状态", "latest_msg_id": "m9",
                     "sender_id": "u1", "sender_name": "我", "summary": "监听脚本刚抓到两处变化", "created_at": 1797000000.5,
                     "new_reply_count": 2, "reply_count": 13, "echo": "x"},
                    {"root_msg_id": "r2", "thread_id": "", "root_title": "没有话题号"},
                    {"root_msg_id": "r3", "thread_id": "t3", "root_title": "第二个", "created_at": "昨天", "reply_count": -1},
                    {"root_msg_id": "r4", "thread_id": "t4", "root_title": "第三个"},
                    {"root_msg_id": "r5", "thread_id": "t5", "root_title": "第四个，多出来的"},
                ],
                "effective_read_pos": 40,
                "at_me_pos": "41",
            }})
            continue

        if method == "im.messages" and params.get("chat_id") == "c_quiet":
            send({"jsonrpc": "2.0", "id": rid, "result": {"chat_id": "c_quiet", "messages": [], "thread_activity": []}})
            continue

        if method == "im.thread_messages" and params.get("thread_id") == "t_marks":
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "thread_id": "t_marks",
                "root_message": {"msg_id": "root", "text": "根", "position": 7},
                "messages": [{"msg_id": "rep", "text": "回", "position": -3}],
                "effective_read_pos": 7, "at_me_pos": True,
            }})
            continue

        if method == "im.chats" and params.get("folder") == "marks":
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "chats": [
                    {"chat_id": "c1", "title": "豆包", "last_message_in_thread": True},
                    {"chat_id": "c2", "title": "群", "last_message_in_thread": "yes"},
                ],
                "pinned": [{"chat_id": "c3", "title": "置顶", "last_message_in_thread": 1}],
            }})
            continue

        if method == "im.link_preview":
            rows = []
            for item in params.get("items") or []:
                url = item["url"]
                if "none" in url:
                    continue
                card = {"variant": "doc" if "doc" in url else "link", "title": "标题 " + url[-6:], "url": url,
                        "subtitle": "副标题", "doc_type": "docx", "icon_key": "ic"}
                if "chat" in url:
                    card = {"variant": "share_chat", "title": "一个群"}
                if "big" in url:
                    card["subtitle"] = "长" * 290
                rows.append({"url": url, "msg_id": item.get("msg_id"), "card": card})
            rows.append({"url": "https://not-asked.example.com", "card": {"variant": "link", "title": "没问的"}})
            send({"jsonrpc": "2.0", "id": rid, "result": {"previews": rows, "echo": params}})
            continue

        if method == "im.emoji_catalog":
            groups = [
                {"id": "default", "title": "默认", "emojis": [
                    {"key": "SMILE", "label": "微笑"}, {"key": "SMILE", "label": "重复"}, {"key": "OK"}, {"key": ""}, "x"]},
                {"id": "", "title": "没编号", "emojis": [{"key": "A", "label": "a"}]},
                {"id": "empty", "title": "空组", "emojis": []},
            ]
            groups += [{"id": f"g{i}", "title": f"组{i}", "emojis": [{"key": f"k{i}_{j}", "label": "x"} for j in range(40)]}
                       for i in range(40)]
            send({"jsonrpc": "2.0", "id": rid, "result": {"groups": groups}})
            continue

        if method == "im.chat_info":
            cid = params.get("chat_id")
            if cid == "c_denied":
                send({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32008, "message": "no scope", "data": {"missing_scopes": ["chat:read"]}}})
                continue
            chat = {"chat_id": "someone-else", "name": "研发群", "description": "说明", "member_count": 88,
                    "owner_id": "u_owner", "owner_name": "群主", "avatar_key": "av_g", "member_ids": ["u1", "u2"],
                    "announcement": {"text": "公告 " + "字" * 5000, "url": "javascript:alert(1)", "updated_at": 1797000000,
                                     "updater_name": "群主"}}
            if cid == "c_doc_notice":
                chat["announcement"] = {"url": "https://docs.example.com/notice", "updated_at": "now"}
            if cid == "c_no_notice":
                chat["announcement"] = {"url": "ftp://x"}
            send({"jsonrpc": "2.0", "id": rid, "result": {"chat": chat}})
            continue

        if method == "im.user_profile":
            uid = params.get("user_id")
            if uid == "u_nameless":
                send({"jsonrpc": "2.0", "id": rid, "result": {"profile": {"department": "研发"}}})
                continue
            send({"jsonrpc": "2.0", "id": rid, "result": {"profile": {
                "user_id": "other", "name": "林屿", "en_name": "Lin", "department": "研发部 / 平台组", "job_title": "工程师",
                "signature": "签名 token=top-secret-token-value-123456", "avatar_key": "av_lin", "is_bot": False,
                "can_dm": True, "email": "lin@example.com", "mobile": "13800000000", "echo": params,
            }}})
            continue

        if method in ("im.set_pin", "im.set_mute"):
            flag = "pinned" if method == "im.set_pin" else "muted"
            cid = params.get("chat_id")
            if cid == "c_crash":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "boom"}})
            elif cid == "c_refused":
                send({"jsonrpc": "2.0", "id": rid, "result": {
                    "ok": False, "error_code": "pin_limit", "error_text": "置顶的会话太多了"}})
            elif cid == "c_vague":
                send({"jsonrpc": "2.0", "id": rid, "result": {"done": True}})
            elif cid == "c_expired":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32003, "message": "login expired"}})
            else:
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, flag: params.get(flag), "echo": params}})
            continue

        if method == "im.media" and params.get("kind") in ("audio", "media"):
            import os

            root = os.environ["COVEY_PLUGIN_DATA_DIR"]
            os.makedirs(os.path.join(root, "media"), exist_ok=True)
            key = params.get("resource_key")
            name, mime, body = {
                "voice": ("voice.ogg", "audio/ogg; codecs=opus", b"OggS voice"),
                "clip": ("clip.mp4", "", b"....ftypmp42 clip"),
                "flash": ("clip.flv", "video/x-flv", b"FLV clip"),
            }[key]
            path = os.path.join(root, "media", name)
            with open(path, "wb") as out:
                out.write(body)
            result = {"file_path": path, "file_name": name, "size_bytes": len(body)}
            if mime:
                result["mime_type"] = mime
            send({"jsonrpc": "2.0", "id": rid, "result": result})
            continue

'''
_ANCHOR = '    if method == "im.chats":\n'
assert FAKE_IM_PLUGIN_SCRIPT.count(_ANCHOR) == 1
DETAIL_PLUGIN_SCRIPT = FAKE_IM_PLUGIN_SCRIPT.replace(_ANCHOR, textwrap.indent(textwrap.dedent(DETAIL_HANDLERS), "    ") + _ANCHOR)


def _manifest(plugin_id: str, caps: bool) -> dict:
    mf = _im_manifest(plugin_id, send_text=True, media_read=True)
    mf["contributes"]["workbench"][0]["capabilities"].update(dict.fromkeys(DETAIL_CAPABILITIES, caps))
    return mf


def _ts_array(name: str) -> list[str]:
    found = re.search(rf"export const {name} = \[(.*?)\] as const;", API.read_text(encoding="utf-8"), re.S)
    assert found, name
    return re.findall(r"'([^']+)'", found.group(1))


class WebPluginImDetailsTest(WebCase):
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
        self._install("chat-im", _manifest("chat-im", True), DETAIL_PLUGIN_SCRIPT)
        self._install("plain-im", _manifest("plain-im", False), DETAIL_PLUGIN_SCRIPT)
        # Declares every capability but predates the methods: each answers "unsupported", never an error.
        self._install("older-im", _manifest("older-im", True), FAKE_IM_PLUGIN_SCRIPT)
        self.sync.inbox_once()

    def tearDown(self):
        try:
            self.sync.ops.web_plugins.wait_workers(timeout=2.0)
        finally:
            self.mgr.close()
            self.plugin_tmp.cleanup()
        super().tearDown()

    # The same market install and the same do_op round trip as the earlier batch's tests (not their class: its tests would run here).
    _install = interactions.WebPluginImInteractionsTest._install
    _run_op = interactions.WebPluginImInteractionsTest._run_op

    def test_a_page_of_messages_carries_thread_activity_read_marks_and_the_new_message_fields(self):
        got = self._run_op(action="im_messages", plugin_id="chat-im", chat_id="c_marks")
        self.assertEqual(got["state"], "done", got)
        data = got["data"]
        self.assertNotIn("top-secret-token-value-123456", json.dumps(data, ensure_ascii=False))
        # Threads with replies only inside them: at most three, each with its root, thread and title.
        self.assertEqual([g["root_msg_id"] for g in data["thread_activity"]], ["r1", "r3", "r4"])
        self.assertEqual(data["thread_activity"][0], {
            "root_msg_id": "r1", "thread_id": "r1", "root_title": "查询近期 PR 状态", "latest_msg_id": "m9", "sender_id": "u1",
            "sender_name": "我", "summary": "监听脚本刚抓到两处变化", "created_at": 1797000000.5, "new_reply_count": 2,
            "reply_count": 13,
        })
        self.assertEqual(data["thread_activity"][1], {"root_msg_id": "r3", "thread_id": "t3", "root_title": "第二个"})
        self.assertEqual(data["effective_read_pos"], 40)
        self.assertNotIn("at_me_pos", data)  # A string is not a position.
        voice, video, doc = data["messages"]
        self.assertEqual(voice["position"], 41)
        self.assertNotIn("position", video)
        self.assertNotIn("position", doc)
        transcript = voice["attachments"][0]["transcript"]
        self.assertEqual(len(transcript), web_plugins.IM_TRANSCRIPT_MAX_CHARS)
        self.assertTrue(transcript.endswith("…"))
        users = voice["reactions"][0]["users"]
        self.assertEqual(len(users), web_plugins.IM_REACTION_USERS_MAX)
        self.assertEqual(voice["reactions"][0]["count"], 25)
        cover, bare = video["attachments"]
        self.assertEqual((cover["cover_key"], cover["cover_width"]), ("cov_1", 720))
        self.assertNotIn("cover_height", cover)
        self.assertNotIn("cover_image_id", cover)  # The Bridge's own, never the plugin's.
        for key in ("cover_key", "cover_width", "transcript"):
            self.assertNotIn(key, bare)
        good, odd = doc["link_cards"]
        self.assertEqual((good["doc_type"], good["icon_key"], good["cover_key"]), ("sheet", "ic_1", "cv_1"))
        self.assertNotIn("doc_type", odd)
        self.assertNotIn("icon_key", odd)

        quiet = self._run_op(action="im_messages", plugin_id="chat-im", chat_id="c_quiet")
        self.assertEqual(quiet["data"]["thread_activity"], [])  # An empty list clears what the page showed.

        thread = self._run_op(action="im_thread_messages", plugin_id="chat-im", chat_id="c_marks", thread_id="t_marks")
        self.assertEqual(thread["state"], "done", thread)
        self.assertEqual(thread["data"]["root_message"]["position"], 7)
        self.assertNotIn("position", thread["data"]["messages"][0])
        self.assertEqual(thread["data"]["effective_read_pos"], 7)
        self.assertNotIn("at_me_pos", thread["data"])

    def test_a_chat_row_says_its_latest_message_is_in_a_thread_only_when_it_is(self):
        got = self._run_op(action="im_chats", plugin_id="chat-im", folder="marks")
        self.assertEqual(got["state"], "done", got)
        rows = {row["chat_id"]: row for row in got["data"]["chats"] + got["data"]["pinned"]}
        self.assertIs(rows["c1"]["last_message_in_thread"], True)
        self.assertNotIn("last_message_in_thread", rows["c2"])
        self.assertNotIn("last_message_in_thread", rows["c3"])

    def test_a_video_cover_the_page_has_rides_on_the_attachment(self):
        messages = [{"msg_id": "v2", "attachments": [{"kind": "media", "cover_key": "cov_1"}, {"kind": "file", "cover_key": "x"}],
                     "card": {"blocks": [{"type": "note", "cover_key": "not_a_cover"}]}}]
        seen = web_plugin_images.found(messages)
        self.assertEqual(seen.pictures, {"cov_1": ("v2", "image"), "x": ("v2", "image")})
        put = web_plugin_images.attach(messages, {"cov_1": {"id": "a" * 32}}, {}, {})
        self.assertEqual(put, 1)
        self.assertEqual(messages[0]["attachments"][0]["cover_image_id"], "a" * 32)
        self.assertNotIn("cover_image_id", messages[0]["card"]["blocks"][0])

    def test_voice_and_video_go_up_as_files_and_say_whether_the_page_plays_them(self):
        base = {"action": "im_media", "plugin_id": "chat-im", "chat_id": "c_marks", "msg_id": "v1"}
        voice = self._run_op(**base, kind="audio", resource_key="voice")
        self.assertEqual(voice["state"], "done", voice)
        self.assertEqual(voice["message"], "已取到语音")
        self.assertIs(voice["data"]["playable"], True)
        self.assertEqual(b"".join(self.web.uploads[voice["data"]["file_id"]][1]), b"OggS voice")
        clip = self._run_op(**base, kind="media", resource_key="clip")
        self.assertEqual(clip["data"]["mime"], "video/mp4")  # Guessed from the name when the plugin does not say.
        self.assertIs(clip["data"]["playable"], True)
        flash = self._run_op(**base, kind="media", resource_key="flash")
        self.assertEqual(flash["state"], "done", flash)
        self.assertNotIn("playable", flash["data"])  # A type the page cannot play is a plain download.
        bad = self._run_op(**base, kind="video", resource_key="clip")
        self.assertEqual(bad["state"], "failed")
        self.assertIn("audio 或 media", bad["message"])

    def test_link_previews_keep_the_links_asked_for_in_order_and_say_which_are_missing(self):
        items = [
            {"url": "https://example.com/a-link", "msg_id": "m1"},
            {"url": "https://docs.example.com/doc-1", "msg_id": "m1"},
            {"url": "https://example.com/none"},
            {"url": "https://example.com/chat"},
            {"url": "https://example.com/a-link", "msg_id": "m1"},
        ]
        got = self._run_op(action="im_link_preview", plugin_id="chat-im", chat_id="c_marks", items=items)
        self.assertEqual(got["state"], "done", got)
        data = got["data"]
        self.assertNotIn("echo", data)
        self.assertEqual([(p["url"], p.get("msg_id")) for p in data["previews"]],
                         [("https://example.com/a-link", "m1"), ("https://docs.example.com/doc-1", "m1")])
        self.assertEqual(data["previews"][1]["card"]["variant"], "doc")
        self.assertEqual(data["previews"][1]["card"]["doc_type"], "docx")
        # Not answered, and a card that is no link or document: the page keeps the bare link.
        self.assertEqual(data["missing"], ["https://example.com/none", "https://example.com/chat"])

        many = [{"url": f"https://example.com/big-{i:03d}"} for i in range(web_plugins.IM_LINK_PREVIEW_MAX)]
        big = self._run_op(action="im_link_preview", plugin_id="chat-im", chat_id="c_marks", items=many)
        self.assertEqual(big["state"], "done", big)
        self.assertLessEqual(len(json.dumps(big["data"], ensure_ascii=False).encode()), web_plugins.IM_LINK_PREVIEW_MAX_BYTES)
        if big["data"].get("truncated"):
            self.assertEqual(len(big["data"]["previews"]) + len(big["data"]["missing"]), len(many))

        for bad_items, words in (
            ([], "非空列表"),
            ([{"url": "javascript:alert(1)"}], "不合法的链接"),
            ([{"url": "https:///nohost"}], "不合法的链接"),
            ([{"url": "https://a.example.com/x y"}], "不合法的链接"),
            ([{"url": "https://a.example.com", "title": "x"}], "只能有 url 和 msg_id"),
            ([{"url": "https://a.example.com"}] * (web_plugins.IM_LINK_PREVIEW_MAX + 1), "最多"),
        ):
            with self.subTest(words=words, n=len(bad_items)):
                refused = self._run_op(action="im_link_preview", plugin_id="chat-im", chat_id="c_marks", items=bad_items)
                self.assertEqual(refused["state"], "failed")
                self.assertIn(words, refused["message"])

    def test_the_emoji_panel_keeps_named_groups_with_emoji_once_each_and_bounded(self):
        got = self._run_op(action="im_emoji_catalog", plugin_id="chat-im")
        self.assertEqual(got["state"], "done", got)
        groups = got["data"]["groups"]
        self.assertEqual(groups[0], {"id": "default", "title": "默认", "emojis": [
            {"key": "SMILE", "label": "微笑"}, {"key": "OK", "label": "OK"}]})
        self.assertNotIn("empty", [g["id"] for g in groups])
        self.assertLessEqual(len(groups), web_plugins.IM_EMOJI_GROUPS_MAX)
        self.assertLessEqual(sum(len(g["emojis"]) for g in groups), web_plugins.IM_EMOJI_CATALOG_KEYS_MAX)
        self.assertIs(got["data"]["truncated"], True)

    def test_chat_details_and_profile_cards_carry_only_what_the_contract_names(self):
        got = self._run_op(action="im_chat_info", plugin_id="chat-im", chat_id="c_group_1")
        self.assertEqual(got["state"], "done", got)
        chat = got["data"]["chat"]
        self.assertEqual(chat["chat_id"], "c_group_1")  # The chat asked about, whatever the plugin says.
        self.assertNotIn("member_ids", chat)
        self.assertEqual((chat["name"], chat["member_count"], chat["owner_name"]), ("研发群", 88, "群主"))
        self.assertEqual(len(chat["announcement"]["text"]), web_plugins.IM_ANNOUNCEMENT_MAX_CHARS)
        self.assertNotIn("url", chat["announcement"])  # Not http(s).
        doc = self._run_op(action="im_chat_info", plugin_id="chat-im", chat_id="c_doc_notice")["data"]["chat"]
        self.assertEqual(doc["announcement"], {"url": "https://docs.example.com/notice"})
        none = self._run_op(action="im_chat_info", plugin_id="chat-im", chat_id="c_no_notice")["data"]["chat"]
        self.assertNotIn("announcement", none)
        denied = self._run_op(action="im_chat_info", plugin_id="chat-im", chat_id="c_denied")
        self.assertEqual(denied["state"], "done")
        self.assertEqual(denied["data"]["missing_scopes"], ["chat:read"])

        card = self._run_op(action="im_user_profile", plugin_id="chat-im", user_id="u_lin", chat_id="c_group_1")
        self.assertEqual(card["state"], "done", card)
        profile = card["data"]["profile"]
        self.assertEqual(profile["user_id"], "u_lin")
        for key in ("email", "mobile", "echo"):
            self.assertNotIn(key, profile)
        self.assertNotIn("top-secret-token-value-123456", profile["signature"])
        self.assertEqual((profile["department"], profile["is_bot"], profile["can_dm"]), ("研发部 / 平台组", False, True))
        nameless = self._run_op(action="im_user_profile", plugin_id="chat-im", user_id="u_nameless")
        self.assertEqual(nameless["state"], "failed")
        missing = self._run_op(action="im_user_profile", plugin_id="chat-im", chat_id="c_group_1")
        self.assertEqual(missing["state"], "failed")
        self.assertIn("user_id 不能为空", missing["message"])

    def test_pin_and_mute_change_the_owners_list_and_never_read_a_maybe_as_refused(self):
        for action, flag in (("im_set_pin", "pinned"), ("im_set_mute", "muted")):
            with self.subTest(action=action):
                done = self._run_op(action=action, plugin_id="chat-im", chat_id="c_group_1", **{flag: True})
                self.assertEqual(done["state"], "done", done)
                self.assertEqual(done["data"], {"ok": True, "chat_id": "c_group_1", flag: True})
                off = self._run_op(action=action, plugin_id="chat-im", chat_id="c_group_1", **{flag: False})
                self.assertIs(off["data"][flag], False)
                refused = self._run_op(action=action, plugin_id="chat-im", chat_id="c_refused", **{flag: True})
                self.assertEqual(refused["data"], {"ok": False, "chat_id": "c_refused", "error_code": "pin_limit",
                                                   "error_text": "置顶的会话太多了"})
                for chat in ("c_crash", "c_vague"):
                    unclear = self._run_op(action=action, plugin_id="chat-im", chat_id=chat, **{flag: True})
                    self.assertEqual(unclear["data"]["error_code"], "uncertain")
                    self.assertIn("核对", unclear["data"]["error_text"])
                expired = self._run_op(action=action, plugin_id="chat-im", chat_id="c_expired", **{flag: True})
                self.assertEqual(expired["data"]["error_code"], "auth_expired")
                for bad in ({flag: "yes"}, {}, {flag: True, "extra": 1}):
                    wrong = self._run_op(action=action, plugin_id="chat-im", chat_id="c_group_1", **bad)
                    self.assertEqual(wrong["state"], "failed", bad)

    def test_each_new_action_answers_unsupported_without_the_capability_or_the_method(self):
        cases = {
            "im_link_preview": {"chat_id": "c1", "items": [{"url": "https://example.com"}]},
            "im_emoji_catalog": {},
            "im_chat_info": {"chat_id": "c1"},
            "im_user_profile": {"user_id": "u1"},
            "im_set_pin": {"chat_id": "c1", "pinned": True},
            "im_set_mute": {"chat_id": "c1", "muted": False},
        }
        self.assertEqual(set(cases), {a for a, (cap, _) in web_plugins.IM_ACTION_CAPABILITY.items() if cap in DETAIL_CAPABILITIES})
        for plugin_id in ("plain-im", "older-im"):
            for action, extra in cases.items():
                with self.subTest(plugin=plugin_id, action=action):
                    got = self._run_op(action=action, plugin_id=plugin_id, **extra)
                    self.assertEqual(got["state"], "done", got)
                    self.assertEqual(got["data"]["error_code"], "unsupported")
                    self.assertEqual(got["data"]["ok"], False)

    def test_the_contract_lines_up_on_both_sides(self):
        for action, (capability, _) in web_plugins.IM_ACTION_CAPABILITY.items():
            self.assertIn(capability, plugin_manifest.WORKBENCH_CAPABILITY_KEYS)
            self.assertIn(web_plugins.WORKBENCH_RPC_SPEC[action][0], web_plugins.HOST_TO_PLUGIN_RPCS)
        self.assertLessEqual({"im_link_preview", "im_emoji_catalog", "im_chat_info", "im_user_profile"},
                             set(web_plugins.READ_ACTIONS))
        self.assertLessEqual({"im_set_pin", "im_set_mute"}, set(web_plugins.WRITE_ACTIONS))
        self.assertEqual(set(_ts_array("PLUGIN_READ_ACTIONS")), set(web_plugins.READ_ACTIONS))
        self.assertEqual(set(_ts_array("PLUGIN_WRITE_ACTIONS")), set(web_plugins.WRITE_ACTIONS))
        self.assertEqual(_ts_array("PLUGIN_IM_MEDIA_KINDS"), list(web_plugins.IM_MEDIA_KINDS))
        self.assertEqual(set(_ts_array("INLINE_MEDIA_MIMES")), set(web_plugins.IM_INLINE_MEDIA_MIMES))
        api = API.read_text(encoding="utf-8")
        for name, value in (("PLUGIN_IM_LINK_PREVIEW_MAX", web_plugins.IM_LINK_PREVIEW_MAX),
                            ("PLUGIN_IM_LINK_URL_MAX_CHARS", web_plugins.IM_LINK_URL_MAX_CHARS),
                            ("PLUGIN_IM_REACTION_USERS_MAX", web_plugins.IM_REACTION_USERS_MAX)):
            self.assertIn(f"export const {name} = {value};", api)
        self.assertIn("export const INLINE_MEDIA_MAX_BYTES = 20 * 1024 * 1024;", api)
        self.assertEqual(web_plugins.IM_INLINE_MEDIA_MAX_BYTES, 20 * 1024 * 1024)
        # Pin and mute change the platform's chat list: declaring either asks the owner again on upgrade.
        self.assertLessEqual({"set_chat_pin", "set_chat_mute"}, set(plugin_manifest.WORKBENCH_WRITE_GRANTS))
        lanes = {action: self.sync.lane_of({"kind": "plugin_op", "payload": {"action": action}}) for action in
                 ("im_link_preview", "im_emoji_catalog", "im_chat_info", "im_user_profile", "im_set_pin", "im_set_mute")}
        self.assertEqual(lanes, {"im_link_preview": "plugin-preview", "im_emoji_catalog": "plugin-read",
                                 "im_chat_info": "plugin-read", "im_user_profile": "plugin-read", "im_set_pin": "plugins",
                                 "im_set_mute": "plugins"})


if __name__ == "__main__":
    import unittest

    unittest.main()
