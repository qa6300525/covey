"""End to end through ``plugin_op``: the chat interactions a workbench chat plugin can declare beyond reading and sending:
open a merge-forward (``im_merge_forward``), emoji pictures (``im_emojis``), read receipts (``im_read_state``), forward
(``im_forward``), recall and edit the owner's own message (``im_recall``, ``im_edit``), and the message fields that go with them."""
from __future__ import annotations

import hashlib
import io
import json
import os
import tarfile
import tempfile
import textwrap
import time
from pathlib import Path
from unittest import mock

from covey.app.plugins.manager import PluginManager
from covey.app.web import web_plugins, web_sync as app_web
from covey.core import plugin_market, plugin_store, web_sync
from test_web_plugin_im_ops import FAKE_IM_PLUGIN_SCRIPT, _im_manifest
from test_web_sync import WebCase

NEW_CAPABILITIES = (
    "merge_forward_detail", "emoji_assets", "message_read_state", "search_in_chat", "search_remote_messages",
    "forward_message", "recall_own_message", "edit_own_message",
)

# Handlers of the newer methods, put in front of the older fake plugin's so they answer first.
INTERACTION_HANDLERS = '''
        if method == "im.merge_forward":
            if params.get("msg_id") == "mf_auth":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32003, "message": "login expired"}})
                continue
            if params.get("msg_id") == "mf_big":
                rows = [{"msg_id": f"in_{i}", "text": "长" * 2000, "sender": {"name": "某人"}} for i in range(200)]
                send({"jsonrpc": "2.0", "id": rid, "result": {"messages": rows}})
                continue
            inner = [
                {
                    "msg_id": "in_1",
                    "sender": {"id": "u_lin", "name": "林屿"},
                    "msg_type": "text",
                    "text": "第一条 token=top-secret-token-value-123456",
                    "open_url": "javascript:alert(1)",
                    "is_thread_root": True,
                    "reply_count": 5,
                    "thread_preview": [
                        {"sender_name": "甲", "text": "回复一", "msg_id": "r1", "avatar_key": "av_a", "created_at": 1796000001},
                        {"sender_name": "乙", "text": "回复二" * 200},
                        {"sender_name": "丙", "text": "回复三"},
                    ],
                    "read_state": {"read_count": 3, "unread_count": 2, "total_count": 5, "all_read": False},
                    "can_edit": "yes",
                    "can_recall": True,
                },
                {
                    "msg_id": "in_2",
                    "msg_type": "merge_forward",
                    "summary_card": {"variant": "forward", "title": "更早的聊天记录", "count": 4},
                    "read_state": {"read_count": -1, "unread_count": 2},
                    "thread_preview": [{"sender_name": "", "text": "没名字"}, "x"],
                },
                "not a message",
            ]
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "title": "群聊的聊天记录", "messages": inner, "depth_limited": True, "truncated": "yes", "echo": params,
            }})
            continue

        if method == "im.emojis":
            import base64
            import os

            root = os.environ["COVEY_PLUGIN_DATA_DIR"]
            os.makedirs(os.path.join(root, "emojis"), exist_ok=True)
            png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC")
            rows = []
            for key in params.get("keys") or []:
                if key == "em_none":
                    continue
                path = os.path.join(root, "emojis", key + ".png")
                if key == "em_out":
                    path = os.path.join(os.path.dirname(root), "em_out.png")
                with open(path, "wb") as out:
                    out.write(png if key != "em_fake" else b"<svg/>")
                rows.append({"key": key, "file_path": path, "size_bytes": os.path.getsize(path), "label": "label-" + key})
            rows.append({"key": "not_asked", "file_path": os.path.join(root, "emojis", "em_ok.png"), "label": "x"})
            send({"jsonrpc": "2.0", "id": rid, "result": {"emojis": rows}})
            continue

        if method == "im.read_state":
            if params.get("detail_msg_id") == "rs_denied":
                send({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32008, "message": "no scope", "data": {"missing_scopes": ["message:read_receipt"]}}})
                continue
            res = {"echo": params}
            if params.get("msg_ids"):
                res["states"] = [
                    {"msg_id": mid, "read_count": 1, "unread_count": 2, "total_count": 3, "all_read": False}
                    for mid in params["msg_ids"]
                ] + [
                    {"msg_id": "m_not_asked", "read_count": 9, "unread_count": 0},
                    {"msg_id": params["msg_ids"][0], "read_count": 5, "unread_count": 0},
                    {"msg_id": "m_bad", "read_count": "3", "unread_count": 1},
                ]
            if params.get("detail_msg_id"):
                res["read_users"] = [
                    {"id": "u_1", "name": "甲", "avatar_key": "av_1"},
                    {"id": "", "name": "无编号"},
                    {"id": "u_2", "name": "乙 token=top-secret-token-value-123456"},
                ]
                res["unread_users"] = [{"id": f"u_un_{i}", "name": f"成员{i}"} for i in range(250)]
                res["next_cursor"] = "c2"
                res["has_more"] = True
            send({"jsonrpc": "2.0", "id": rid, "result": res})
            continue

        if method == "im.forward":
            comment = params.get("comment") or ""
            if comment == "TRIGGER_NOT_SENT":
                send({"jsonrpc": "2.0", "id": rid, "error": {
                    "code": -32006, "message": "target refused", "data": {"retryable": False}}})
                continue
            if comment == "TRIGGER_UNCERTAIN":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32005, "message": "timed out upstream"}})
                continue
            if comment == "TRIGGER_BAD":
                send({"jsonrpc": "2.0", "id": rid, "result": {"outcome": "maybe"}})
                continue
            per_target = len(params["msg_ids"]) if params.get("mode") == "single" else 1
            sent = per_target * len(params["target_chat_ids"])
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "outcome": "SENT",
                "msg_ids": [f"fw_{i}" for i in range(sent)],
                "sent_count": sent,
                "failed_count": 0,
                "echo": params,
            }})
            continue

        if method == "im.recall":
            mid = params.get("msg_id")
            if mid == "m_self":
                send({"jsonrpc": "2.0", "id": rid, "result": {"ok": True, "msg_id": mid, "deleted": True}})
            elif mid == "m_other":
                send({"jsonrpc": "2.0", "id": rid, "result": {
                    "ok": False, "error_code": "not_own_message", "error_text": "只能撤回自己发的消息"}})
            elif mid == "m_notsent":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32006, "message": "window passed"}})
            elif mid == "m_crash":
                send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32603, "message": "boom"}})
            else:
                send({"jsonrpc": "2.0", "id": rid, "result": "ok"})
            continue

        if method == "im.edit":
            mid = params.get("msg_id")
            send({"jsonrpc": "2.0", "id": rid, "result": {
                "ok": True,
                "msg_id": mid,
                "is_edited": True,
                "message": {
                    "msg_id": mid,
                    "text": params.get("text"),
                    "mentions": params.get("mentions"),
                    "is_edited": True,
                    "can_edit": True,
                    "open_url": "javascript:alert(1)",
                },
            }})
            continue

        if method == "im.search" and params.get("chat_id") == "c_hits":
            send({"jsonrpc": "2.0", "id": rid, "result": {"contacts": [], "chats": [], "messages": [
                {"msg_id": "h1", "chat_id": "c_hits", "snippet": "a", "position": 42, "source": "remote"},
                {"msg_id": "h2", "chat_id": "c_hits", "snippet": "b", "position": 0, "source": "cloud"},
                {"msg_id": "h3", "chat_id": "c_hits", "snippet": "c", "position": True, "pos": 7, "match_source": "local"},
            ], "source": "merged"}})
            continue

'''
_ANCHOR = '    if method == "im.chats":\n'
assert FAKE_IM_PLUGIN_SCRIPT.count(_ANCHOR) == 1
INTERACTION_PLUGIN_SCRIPT = FAKE_IM_PLUGIN_SCRIPT.replace(
    _ANCHOR, textwrap.indent(textwrap.dedent(INTERACTION_HANDLERS), "    ") + _ANCHOR
)


def _manifest(plugin_id: str, new_caps: bool) -> dict:
    mf = _im_manifest(plugin_id, send_text=True, media_read=True)
    mf["contributes"]["workbench"][0]["capabilities"].update(dict.fromkeys(NEW_CAPABILITIES, new_caps))
    return mf


class WebPluginImInteractionsTest(WebCase):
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
        self._install("chat-im", _manifest("chat-im", True), INTERACTION_PLUGIN_SCRIPT)
        self._install("plain-im", _manifest("plain-im", False), INTERACTION_PLUGIN_SCRIPT)
        # Declares every capability but predates the methods: each action answers "unsupported", never an error.
        self._install("older-im", _manifest("older-im", True), FAKE_IM_PLUGIN_SCRIPT)
        self.sync.inbox_once()

    def tearDown(self):
        try:
            self.sync.ops.web_plugins.wait_workers(timeout=2.0)
        finally:
            self.mgr.close()
            self.plugin_tmp.cleanup()
        super().tearDown()

    def _install(self, plugin_id: str, mf: dict, script: str) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tf:
            for name, data in (("covey-plugin.json", json.dumps(mf, ensure_ascii=False).encode("utf-8")), ("run.py", script.encode("utf-8"))):
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
        tar_path = self.plugin_root / f"{plugin_id}-1.0.0.tar.gz"
        tar_path.write_bytes(buf.getvalue())
        idx_path = self.plugin_root / f"{plugin_id}-market.json"
        idx_path.write_text(json.dumps({
            "index_version": 1,
            "market_id": f"mkt-{plugin_id}",
            "name": "测试市场",
            "trust_tier": "private",
            "updated_at": "2026-12-08T00:00:00Z",
            "plugins": [{
                "id": plugin_id,
                "manifest": mf,
                "packages": [{
                    "platforms": ["any"],
                    "url": tar_path.as_uri(),
                    "sha256": hashlib.sha256(buf.getvalue()).hexdigest(),
                    "size_bytes": len(buf.getvalue()),
                }],
            }],
        }, ensure_ascii=False), encoding="utf-8")
        plugin_market.add_market_source(self.paths, f"mkt-{plugin_id}", idx_path.as_uri(), name="测试市场", trust_tier="private")
        plugin_market.refresh_all_markets(self.paths, market_id=f"mkt-{plugin_id}")
        plan = plugin_market.preview_install(self.paths, plugin_id, market_id=f"mkt-{plugin_id}")
        plugin_market.commit_install(
            self.paths, plan["plan_id"], plan["plan_hash"], risk_acknowledged=True, enable_after=True, install_deps=False,
        )

    def _run_op(self, **payload) -> dict:
        self.seq += 1
        row = {"seq": self.seq, "op_id": f"wb-op-{self.seq}", "kind": "plugin_op", "payload": payload}
        before = len(self.web.acks)
        self.sync.do_op(row, time.time())
        self.assertGreater(len(self.web.acks), before)
        return self.web.acks[-1]

    def test_merge_forward_opens_the_inner_messages_cleaned_like_chat_messages(self):
        got = self._run_op(action="im_merge_forward", plugin_id="chat-im", chat_id="c_group_1", msg_id="mf_1")
        self.assertEqual(got["state"], "done", got)
        data = got["data"]
        self.assertEqual(data["title"], "群聊的聊天记录")
        self.assertIs(data["depth_limited"], True)
        self.assertNotIn("truncated", data)  # Only a real true counts.
        self.assertNotIn("echo", data)  # Fields outside the contract do not reach the page.
        self.assertEqual([m["msg_id"] for m in data["messages"]], ["in_1", "in_2"])
        first, nested = data["messages"]
        self.assertNotIn("top-secret-token-value-123456", json.dumps(data, ensure_ascii=False))
        self.assertNotIn("open_url", first)
        # Thread preview: at most two rows, each line clipped with an ellipsis.
        self.assertEqual([row["sender_name"] for row in first["thread_preview"]], ["甲", "乙"])
        self.assertEqual(first["thread_preview"][0], {
            "sender_name": "甲", "text": "回复一", "msg_id": "r1", "avatar_key": "av_a", "created_at": 1796000001,
        })
        self.assertEqual(len(first["thread_preview"][1]["text"]), web_plugins.IM_THREAD_PREVIEW_TEXT_MAX_CHARS)
        self.assertTrue(first["thread_preview"][1]["text"].endswith("…"))
        self.assertEqual(first["read_state"], {"read_count": 3, "unread_count": 2, "total_count": 5, "all_read": False})
        self.assertIs(first["is_thread_root"], True)
        self.assertIs(first["can_recall"], True)
        self.assertNotIn("can_edit", first)  # "yes" is not true.
        self.assertEqual(nested["summary_card"]["variant"], "forward")
        self.assertNotIn("read_state", nested)  # A negative count drops the whole read state.
        self.assertNotIn("thread_preview", nested)

        big = self._run_op(action="im_merge_forward", plugin_id="chat-im", chat_id="c_group_1", msg_id="mf_big")
        self.assertEqual(big["state"], "done")
        self.assertIs(big["data"]["truncated"], True)
        self.assertNotIn("has_more", big["data"])
        self.assertLess(len(big["data"]["messages"]), 200)
        self.assertLessEqual(len(json.dumps(big["data"], ensure_ascii=False).encode("utf-8")), web_plugins.IM_MERGE_FORWARD_MAX_BYTES)

        expired = self._run_op(action="im_merge_forward", plugin_id="chat-im", chat_id="c_group_1", msg_id="mf_auth")
        self.assertEqual(expired["state"], "done")
        self.assertEqual(expired["data"]["ok"], False)
        self.assertEqual(expired["data"]["error_code"], "auth_expired")

    def test_emojis_go_up_the_avatars_small_picture_way_and_map_keys_to_page_images(self):
        plugins = self.sync.ops.web_plugins
        put_files = plugins.put_image_files
        self.assertIsNotNone(put_files)
        thumb_flags: list[bool] = []

        def record(items, thumb_only=True):
            thumb_flags.append(thumb_only)
            return put_files(items, thumb_only=thumb_only)

        with mock.patch.object(plugins, "put_image_files", side_effect=record):
            got = self._run_op(action="im_emojis", plugin_id="chat-im", keys=["em_ok", "em_ok", "em_out", "em_fake", "em_none"])
        self.assertEqual(got["state"], "done", got)
        rows = {row["key"]: row for row in got["data"]["emojis"]}
        self.assertEqual(set(rows), {"em_ok"})  # A repeated key is asked once; a key the page did not ask is ignored.
        self.assertRegex(rows["em_ok"]["image_id"], r"^[0-9a-f]{32}$")
        self.assertEqual(rows["em_ok"]["label"], "label-em_ok")
        self.assertEqual(got["data"]["missing"], ["em_out", "em_fake", "em_none"])
        self.assertNotIn("file_path", json.dumps(got["data"]))
        # Thumbnails only, through the same small-picture batch as avatars.
        self.assertEqual(thumb_flags, [True])
        self.assertTrue([path for method, path, _ in self.web.seen if method == "POST" and path == "/sync/image"])

        most = web_plugins.IM_EMOJI_KEYS_MAX
        self.assertEqual(most, 64)
        full = self._run_op(action="im_emojis", plugin_id="chat-im", keys=[f"em_{i}" for i in range(most)])
        self.assertEqual(full["state"], "done")
        self.assertEqual(len(full["data"]["emojis"]) + len(full["data"]["missing"]), most)
        for bad in ([], [f"k{i}" for i in range(most + 1)], [""], [3], "em_ok", ["x" * 129]):
            with self.subTest(keys=bad):
                self.assertEqual(self._run_op(action="im_emojis", plugin_id="chat-im", keys=bad)["state"], "failed")

    def test_read_state_is_a_read_only_query_by_message_or_by_member(self):
        batch = self._run_op(action="im_read_state", plugin_id="chat-im", chat_id="c_group_1", msg_ids=["m1", "m2", "m1"])
        self.assertEqual(batch["state"], "done", batch)
        self.assertEqual(batch["data"]["states"], [
            {"msg_id": "m1", "read_count": 1, "unread_count": 2, "total_count": 3, "all_read": False},
            {"msg_id": "m2", "read_count": 1, "unread_count": 2, "total_count": 3, "all_read": False},
        ])  # Not asked, asked twice, or a count that is not an integer: left out.
        self.assertNotIn("read_users", batch["data"])

        detail = self._run_op(action="im_read_state", plugin_id="chat-im", chat_id="c_group_1", detail_msg_id="m1", cursor="c1")
        data = detail["data"]
        self.assertEqual([u["id"] for u in data["read_users"]], ["u_1", "u_2"])
        self.assertNotIn("top-secret-token-value-123456", json.dumps(data, ensure_ascii=False))
        self.assertEqual(len(data["unread_users"]), web_plugins.IM_READ_USERS_MAX)
        self.assertIs(data["truncated"], True)
        self.assertEqual((data["next_cursor"], data["has_more"]), ("c2", True))

        denied = self._run_op(action="im_read_state", plugin_id="chat-im", chat_id="c_group_1", detail_msg_id="rs_denied")
        self.assertEqual(denied["data"]["error_code"], "permission_denied")
        self.assertEqual(denied["data"]["missing_scopes"], ["message:read_receipt"])

        for bad in (
            {"msg_ids": []},
            {},
            {"msg_ids": ["m1"], "cursor": "c1"},
            {"msg_ids": [f"m{i}" for i in range(web_plugins.IM_READ_STATE_MSGS_MAX + 1)]},
            {"detail_msg_id": "m1", "limit": 5},
        ):
            with self.subTest(payload=bad):
                self.assertEqual(self._run_op(action="im_read_state", plugin_id="chat-im", chat_id="c_group_1", **bad)["state"], "failed")

        lane = app_web.WebSync.lane_of
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_read_state", "msg_ids": ["m1"]}}), "plugin-poll")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_read_state", "detail_msg_id": "m1"}}), "plugin-read")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_emojis", "keys": ["a"]}}), "plugin-avatar")
        self.assertEqual(lane({"kind": "plugin_op", "payload": {"action": "im_merge_forward"}}), "plugin-read")
        for action in ("im_merge_forward", "im_emojis", "im_read_state"):
            self.assertTrue(app_web.WebSync.is_readonly_plugin_op({"kind": "plugin_op", "payload": {"action": action}}))

    def test_forward_is_a_three_state_write_one_by_one_or_merged(self):
        base = {"action": "im_forward", "plugin_id": "chat-im", "chat_id": "c_group_1", "msg_ids": ["m1", "m2", "m1"]}
        single = self._run_op(**base, target_chat_ids=["c_a", "c_b"], mode="single", comment="看一下", client_msg_id="cvm_f1")
        self.assertEqual(single["state"], "done", single)
        self.assertEqual(single["data"]["outcome"], "SENT")
        self.assertEqual(single["data"]["sent_count"], 4)
        self.assertNotIn("echo", single["data"])
        self.assertEqual(single["message"], "消息已转发")
        merged = self._run_op(**base, target_chat_ids=["c_a", "c_b"], mode="merge")
        self.assertEqual(merged["data"]["sent_count"], 2)

        not_sent = self._run_op(**base, target_chat_ids=["c_a"], mode="merge", comment="TRIGGER_NOT_SENT")
        self.assertEqual((not_sent["data"]["outcome"], not_sent["data"]["retryable"]), ("NOT_SENT", False))
        unsure = self._run_op(**base, target_chat_ids=["c_a"], mode="merge", comment="TRIGGER_UNCERTAIN")
        self.assertEqual((unsure["data"]["outcome"], unsure["data"]["retryable"]), ("UNCERTAIN", False))
        garbled = self._run_op(**base, target_chat_ids=["c_a"], mode="merge", comment="TRIGGER_BAD")
        self.assertEqual(garbled["data"]["outcome"], "UNCERTAIN")

        for bad in (
            {"target_chat_ids": ["c_a"], "mode": "copy"},
            {"target_chat_ids": [], "mode": "single"},
            {"target_chat_ids": [f"c_{i}" for i in range(web_plugins.IM_FORWARD_TARGETS_MAX + 1)], "mode": "single"},
            {"target_chat_ids": ["c_a"], "mode": "single", "msg_ids": []},
            {"target_chat_ids": ["c_a"], "mode": "single", "comment": "长" * (web_plugins.IM_FORWARD_COMMENT_MAX_CHARS + 1)},
            {"target_chat_ids": ["c_a"], "mode": "single", "client_msg_id": "bad id"},
            {"target_chat_ids": ["c_a"], "mode": "single", "text": "hi"},
        ):
            with self.subTest(payload=bad):
                self.assertEqual(self._run_op(**{**base, **bad})["state"], "failed")
        self.assertEqual(app_web.WebSync.lane_of({"kind": "plugin_op", "payload": {"action": "im_forward"}}), "plugins")
        self.assertFalse(app_web.WebSync.is_readonly_plugin_op({"kind": "plugin_op", "payload": {"action": "im_forward"}}))

    def test_recall_and_edit_own_message_never_read_a_maybe_as_refused(self):
        base = {"plugin_id": "chat-im", "chat_id": "c_group_1"}
        done = self._run_op(action="im_recall", **base, msg_id="m_self")
        self.assertEqual(done["data"], {"ok": True, "msg_id": "m_self", "deleted": True})
        self.assertEqual(done["message"], "消息已撤回")
        other = self._run_op(action="im_recall", **base, msg_id="m_other")
        self.assertEqual(other["data"], {"ok": False, "error_code": "not_own_message", "error_text": "只能撤回自己发的消息"})
        refused = self._run_op(action="im_recall", **base, msg_id="m_notsent")
        self.assertEqual(refused["data"]["ok"], False)
        self.assertNotEqual(refused["data"]["error_code"], "uncertain")
        for mid in ("m_crash", "m_garbage"):
            with self.subTest(msg_id=mid):
                maybe = self._run_op(action="im_recall", **base, msg_id=mid)
                self.assertEqual(maybe["state"], "done")
                self.assertEqual(maybe["data"]["error_code"], "uncertain")

        edited = self._run_op(
            action="im_edit", **base, msg_id="m_self", text="改过的正文 @林屿", mentions=[{"id": "u_lin", "name": "林屿"}],
        )
        self.assertEqual(edited["state"], "done", edited)
        self.assertEqual(edited["data"]["ok"], True)
        self.assertIs(edited["data"]["is_edited"], True)
        msg = edited["data"]["message"]
        self.assertEqual(msg["text"], "改过的正文 @林屿")
        self.assertEqual(msg["mentions"], [{"id": "u_lin", "name": "林屿"}])
        self.assertIs(msg["can_edit"], True)
        self.assertNotIn("open_url", msg)
        self.assertEqual(edited["message"], "消息已编辑")

        for bad in (
            {"action": "im_edit", "msg_id": "m_self", "text": "   "},
            {"action": "im_edit", "msg_id": "m_self", "text": "a" * (web_plugins.IM_TEXT_MAX_BYTES + 1)},
            {"action": "im_edit", "msg_id": "", "text": "x"},
            {"action": "im_edit", "msg_id": "m_self", "text": "x", "files": []},
            {"action": "im_recall", "msg_id": ""},
            {"action": "im_recall", "msg_id": "m_self", "text": "x"},
        ):
            with self.subTest(payload=bad):
                self.assertEqual(self._run_op(**base, **bad)["state"], "failed")
        for action in ("im_recall", "im_edit"):
            self.assertEqual(app_web.WebSync.lane_of({"kind": "plugin_op", "payload": {"action": action}}), "plugins")

    def test_each_action_answers_unsupported_without_the_capability_or_the_method(self):
        calls = {
            "im_merge_forward": {"chat_id": "c_group_1", "msg_id": "mf_1"},
            "im_emojis": {"keys": ["em_ok"]},
            "im_read_state": {"chat_id": "c_group_1", "msg_ids": ["m1"]},
            "im_forward": {"chat_id": "c_group_1", "msg_ids": ["m1"], "target_chat_ids": ["c_a"], "mode": "single"},
            "im_recall": {"chat_id": "c_group_1", "msg_id": "m_self"},
            "im_edit": {"chat_id": "c_group_1", "msg_id": "m_self", "text": "x"},
        }
        # The capabilities of this batch (NEW_CAPABILITIES); tests/test_web_plugin_im_details.py covers the later ones.
        self.assertEqual(set(calls), {a for a, (cap, _) in web_plugins.IM_ACTION_CAPABILITY.items() if cap in NEW_CAPABILITIES})
        for plugin_id in ("plain-im", "older-im"):
            for action, extra in calls.items():
                with self.subTest(plugin=plugin_id, action=action):
                    got = self._run_op(action=action, plugin_id=plugin_id, **extra)
                    self.assertEqual(got["state"], "done", got)
                    self.assertEqual(got["data"]["error_code"], "unsupported")
                    if action == "im_forward":
                        self.assertEqual(got["data"]["outcome"], "NOT_SENT")
                    else:
                        self.assertIs(got["data"]["ok"], False)

    def test_search_hits_keep_position_and_source_only_when_valid(self):
        got = self._run_op(action="im_search", plugin_id="chat-im", query="上线", chat_id="c_hits")
        self.assertEqual(got["state"], "done", got)
        hits = {hit["msg_id"]: hit for hit in got["data"]["messages"]}
        self.assertEqual((hits["h1"]["position"], hits["h1"]["source"]), (42, "remote"))
        self.assertNotIn("position", hits["h2"])
        self.assertNotIn("source", hits["h2"])
        self.assertNotIn("position", hits["h3"])
        self.assertEqual((hits["h3"]["pos"], hits["h3"]["match_source"]), (7, "local"))

    def test_actions_rpc_methods_and_capabilities_line_up(self):
        from covey.core import plugin_manifest

        for action, (capability, _) in web_plugins.IM_ACTION_CAPABILITY.items():
            self.assertIn(capability, plugin_manifest.WORKBENCH_CAPABILITY_KEYS)
            method = web_plugins.WORKBENCH_RPC_SPEC[action][0]
            self.assertIn(method, web_plugins.HOST_TO_PLUGIN_RPCS)
        self.assertEqual(set(NEW_CAPABILITIES) - plugin_manifest.WORKBENCH_CAPABILITY_KEYS, set())
        self.assertLessEqual({"im_merge_forward", "im_emojis", "im_read_state"}, set(web_plugins.READ_ACTIONS))
        self.assertLessEqual({"im_forward", "im_recall", "im_edit"}, set(web_plugins.WRITE_ACTIONS))
        api = (Path(__file__).resolve().parents[1] / "web" / "shared" / "api.interface.ts").read_text(encoding="utf-8")
        for action in web_plugins.IM_ACTION_CAPABILITY:
            self.assertIn(f"'{action}'", api)


if __name__ == "__main__":
    import unittest

    unittest.main()
