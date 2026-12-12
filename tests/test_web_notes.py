"""End-to-end Bridge tests for v82 sidebar notes (note_op, note_meta, lanes, K5 AckBundle, left-group guard)."""
from __future__ import annotations

import dataclasses
import os
import unittest
from unittest import mock

from covey.app import prompts
from covey.app.turns import reply_docs
from covey.app.web.web_sync import WebSync
from covey.core import notes, projects
from covey.core.butler import butler_topic_id
from covey.feishu import docs as feishu_docs
from covey.feishu.drive import DriveError
from support.records import write_topic
from test_project_lead import CHAT
from test_web_sync import T0, TOPIC, WebCase


class NotesCase(WebCase):
    """The note_op tests' common setup: the owner, a Bridge profile, acks recorded; no tests of its own."""

    def setUp(self) -> None:
        super().setUp()
        notes.clear_meta_cache()
        feishu_docs.clear_probe_cache()
        self.addCleanup(notes.clear_meta_cache)
        self.addCleanup(feishu_docs.clear_probe_cache)
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.env.profile = "bot-profile"
        self.web.writes_acks = True

    def _latest_item(self, kind: str, key: str) -> dict:
        found = None
        for batch in self.web.upserts:
            for item in batch.get("items") or ():
                if item.get("type") == kind and item.get("key") == key:
                    found = item
        self.assertIsNotNone(found, f"missing item {kind}:{key} in upserts")
        assert found is not None
        return found

    def _ready_probe(self) -> feishu_docs.UserDocsProfile:
        return feishu_docs.UserDocsProfile(ready=True, profile="user-prof", app_id="cli_user")

    def _unready_probe(self) -> feishu_docs.UserDocsProfile:
        return feishu_docs.UserDocsProfile(
            ready=False,
            hint=feishu_docs.FEISHU_LOGIN_HINT,
            reason="本机尚未登录飞书用户态",
        )


class WebNotesTest(NotesCase):
    def test_note_op_lanes_isolate_doc_network_and_local_note_ops_from_say(self) -> None:
        self.assertEqual(WebSync.lane_of({"kind": "say", "topic_key": TOPIC, "payload": {"text": "hi"}}), f"topic:{TOPIC}")
        for act in ("doc_create", "doc_bind", "doc_sync"):
            self.assertEqual(
                WebSync.lane_of({"kind": "note_op", "topic_key": TOPIC, "payload": {"action": act, "scope": "topic"}}),
                "note_doc",
            )
        self.assertEqual(
            WebSync.lane_of({"kind": "note_op", "topic_key": TOPIC, "payload": {"action": "save", "scope": "topic"}}),
            f"note:topic:{TOPIC}",
        )
        self.assertEqual(
            WebSync.lane_of({"kind": "note_op", "project_key": "proj0001", "payload": {"action": "fetch", "scope": "project"}}),
            "note:project:proj0001",
        )

    def test_topic_note_fetch_save_conflict_force_and_k5_ack_meta_patch(self) -> None:
        self.topic(status="done", lines=(("user", "分析根因"), ("assistant", "这是长回答正文")))
        self.sync.push_once(T0 + 10)
        topic_item = self._latest_item("topic", TOPIC)
        self.assertNotIn("note_meta", topic_item["data"])

        # 1. fetch on absent note returns empty markdown + feishu_ready status without extra upserts.
        upserts_before = len(self.web.upserts)
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._unready_probe()):
            self.web.op("note_op", 1, "op-nf-1", TOPIC, action="fetch", scope="topic")
            self.sync.inbox_once()
        ack1 = self.web.acks[-1]
        self.assertEqual((ack1["op_id"], ack1["state"]), ("op-nf-1", "done"))
        self.assertEqual(ack1["data"]["markdown"], "")
        self.assertEqual(ack1["data"]["feishu_ready"], False)
        self.assertEqual(ack1["data"]["feishu_hint"], feishu_docs.FEISHU_LOGIN_HINT)
        self.assertNotIn("meta", ack1["data"])
        self.assertEqual(len(self.web.upserts), upserts_before)

        # 2. save creates note.md and K5-patches topic.note_meta on /sync/ack.
        self.web.op(
            "note_op",
            2,
            "op-ns-1",
            TOPIC,
            action="save",
            scope="topic",
            markdown="- 问题一：检查锁竞争\n- 问题二：确认缓存失效",
            base_rev="",
        )
        self.sync.inbox_once()
        ack2 = self.web.acks[-1]
        self.assertEqual(ack2["state"], "done")
        rev1 = ack2["data"]["meta"]["rev"]
        self.assertEqual(ack2["data"]["meta"]["item_count"], 2)
        self.assertEqual(ack2["data"]["meta"]["unsent_count"], 2)
        patched_topic = self._latest_item("topic", TOPIC)
        self.assertEqual(patched_topic["data"]["note_meta"]["rev"], rev1)
        self.assertEqual(patched_topic["data"]["note_meta"]["unsent_count"], 2)
        self.assertTrue(
            any(it.get("type") == "topic" and it.get("key") == TOPIC for it in (self.web.ack_items[-1] if self.web.ack_items else ())),
            "save should ride updated topic.note_meta on K5 AckBundle",
        )

        # 3. stale base_rev returns state=done + structured local_rev_mismatch conflict (not failed/500).
        self.web.op(
            "note_op",
            3,
            "op-ns-conflict",
            TOPIC,
            action="save",
            scope="topic",
            markdown="另一标签页陈旧内容",
            base_rev="0000000000000000",
        )
        self.sync.inbox_once()
        ack3 = self.web.acks[-1]
        self.assertEqual(ack3["state"], "done")
        self.assertEqual(ack3["data"]["conflict"]["kind"], "local_rev_mismatch")
        self.assertEqual(ack3["data"]["conflict"]["remote_rev"], rev1)
        self.assertIn("检查锁竞争", ack3["data"]["markdown"])

        # 4. force=True succeeds, writes local backup note.bak.*.md, and refreshes note_meta.
        self.web.op(
            "note_op",
            4,
            "op-ns-force",
            TOPIC,
            action="save",
            scope="topic",
            markdown="- 合并后的最终条目",
            base_rev="0000000000000000",
            force=True,
        )
        self.sync.inbox_once()
        ack4 = self.web.acks[-1]
        self.assertEqual(ack4["state"], "done")
        self.assertNotIn("conflict", ack4["data"])
        self.assertEqual(ack4["data"]["meta"]["item_count"], 1)
        backups = list(notes.note_path(self.state, "topic", TOPIC).parent.glob("note.bak.*.md"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(self._latest_item("topic", TOPIC)["data"]["note_meta"]["rev"], ack4["data"]["meta"]["rev"])

    def test_project_note_and_butler_note_with_feishu_create_bind_sync_and_bot_fallback(self) -> None:
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            rec = projects.new_record(chat_id=CHAT, name="精读专项", goal="验证专项总记")
            projects.create(self.state, rec)
            pid = rec["id"]
            self.sync.push_once(T0 + 20)

            # Project note save + K5 project patch.
            self.web.op(
                "note_op",
                10,
                "op-pn-save",
                project=pid,
                action="save",
                scope="project",
                markdown="- 专项总记第一条\n- 专项总记第二条",
                base_rev="",
            )
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "done")
            proj_item = self._latest_item("project", pid)
            self.assertEqual(proj_item["data"]["note_meta"]["item_count"], 2)
            self.assertTrue(
                any(it.get("type") == "project" and it.get("key") == pid for it in (self.web.ack_items[-1] if self.web.ack_items else ())),
                "project note save should ride updated project.note_meta on K5 AckBundle",
            )

            # doc_create (user mode ready) binds feishu meta and pushes project note_meta.feishu.
            fake_created = {
                "url": "https://example.feishu.cn/docx/doxcnProj001",
                "token": "doxcnProj001",
                "doc_type": "docx",
                "title": "专项「精读专项」 · 精读笔记",
                "revision_id": 3,
                "mode": "user",
            }
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "create_doc", return_value=fake_created) as mk_create:
                self.web.op("note_op", 11, "op-pn-create", project=pid, action="doc_create", scope="project")
                self.sync.inbox_once()

            mk_create.assert_called_once()
            ack_c = self.web.acks[-1]
            self.assertEqual(ack_c["state"], "done")
            self.assertEqual(ack_c["data"]["doc"]["token"], "doxcnProj001")
            self.assertEqual(self._latest_item("project", pid)["data"]["note_meta"]["feishu"]["doc_token"], "doxcnProj001")

            # Append new line then doc_sync(append) sends only the delta.
            cur_rev = notes.read_note(self.state, "project", pid).rev
            notes.write_note(
                self.state,
                "project",
                pid,
                "- 专项总记第一条\n- 专项总记第二条\n- 新增第三条",
                base_rev=cur_rev,
            )
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "append_doc", return_value={"token": "doxcnProj001", "revision_id": 4}) as mk_append:
                self.web.op("note_op", 12, "op-pn-append", project=pid, action="doc_sync", scope="project", sync_mode="append")
                self.sync.inbox_once()

            self.assertEqual(self.web.acks[-1]["state"], "done")
            self.assertEqual(mk_append.call_args.args[2], "- 新增第三条")
            self.assertEqual(notes.read_note(self.state, "project", pid).feishu.last_revision_id, 4)

            # overwrite_check blocked by comments/rich blocks returns structured conflict + one-time confirm_token.
            blocked = feishu_docs.OverwriteSafety(
                safe=False,
                revision_id=5,
                comment_count=1,
                rich_blocks=("callout", "whiteboard"),
                conflict_kind="feishu_has_comments_or_rich",
                message="飞书文档里包含1 条未解决评论和富文本块（callout, whiteboard）",
                remote_content="<document><paragraph>飞书远端旧正文</paragraph></document>",
            )
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "check_overwrite_safety", return_value=blocked), \
                    mock.patch.object(feishu_docs, "overwrite_doc") as mk_over:
                self.web.op("note_op", 13, "op-pn-owc", project=pid, action="doc_sync", scope="project", sync_mode="overwrite_check")
                self.sync.inbox_once()

            mk_over.assert_not_called()
            ack_owc = self.web.acks[-1]
            self.assertEqual(ack_owc["state"], "done")
            self.assertEqual(ack_owc["data"]["conflict"]["kind"], "feishu_has_comments_or_rich")
            self.assertEqual(ack_owc["data"]["conflict"]["comment_count"], 1)
            self.assertEqual(ack_owc["data"]["conflict"]["rich_blocks"], ["callout", "whiteboard"])
            confirm_token = ack_owc["data"]["conflict"].get("confirm_token")
            self.assertTrue(isinstance(confirm_token, str) and len(confirm_token) >= 16)

            # overwrite_force without confirm_token is refused.
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "overwrite_doc") as mk_over_blocked:
                self.web.op("note_op", 14, "op-pn-owf-notok", project=pid, action="doc_sync", scope="project", sync_mode="overwrite_force")
                self.sync.inbox_once()
            mk_over_blocked.assert_not_called()
            self.assertEqual(self.web.acks[-1]["state"], "failed")

            # overwrite_force with valid confirm_token passes revision_id=5, backs up local & remote content, and consumes token.
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "overwrite_doc", return_value={"token": "doxcnProj001", "revision_id": 6}) as mk_over2:
                self.web.op(
                    "note_op",
                    15,
                    "op-pn-owf",
                    project=pid,
                    action="doc_sync",
                    scope="project",
                    sync_mode="overwrite_force",
                    confirm_token=confirm_token,
                )
                self.sync.inbox_once()

            mk_over2.assert_called_once()
            self.assertEqual(mk_over2.call_args.kwargs["revision_id"], 5)
            self.assertEqual(self.web.acks[-1]["state"], "done")
            note_dir = notes.note_path(self.state, "project", pid).parent
            self.assertTrue(list(note_dir.glob("note.bak.*.md")))
            remote_baks = list(note_dir.glob("feishu-remote.bak.*.md"))
            self.assertEqual(len(remote_baks), 1)
            self.assertIn("飞书远端旧正文", remote_baks[0].read_text(encoding="utf-8"))

            # Replaying the same confirm_token is refused.
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "overwrite_doc") as mk_over_replay:
                self.web.op(
                    "note_op",
                    16,
                    "op-pn-owf-replay",
                    project=pid,
                    action="doc_sync",
                    scope="project",
                    sync_mode="overwrite_force",
                    confirm_token=confirm_token,
                )
                self.sync.inbox_once()
            mk_over_replay.assert_not_called()
            self.assertEqual(self.web.acks[-1]["state"], "failed")

            # doc_bind unwraps /wiki/ URL cleanly.
            fake_wiki = {
                "url": "https://example.feishu.cn/wiki/wikcnBound001",
                "token": "doxcnUnwrapped01",
                "doc_type": "wiki",
                "title": "专项 Wiki 总记",
                "revision_id": 9,
                "mode": "user",
            }
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "inspect_doc", return_value=fake_wiki):
                self.web.op(
                    "note_op",
                    17,
                    "op-pn-bind",
                    project=pid,
                    action="doc_bind",
                    scope="project",
                    doc_url="https://example.feishu.cn/wiki/wikcnBound001",
                )
                self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "done")
            self.assertEqual(notes.read_note(self.state, "project", pid).feishu.doc_token, "doxcnUnwrapped01")
            self.assertEqual(notes.read_note(self.state, "project", pid).feishu.doc_type, "wiki")

            # fallback_bot=True when user not ready exports bot copy and surfaces docs:document:import hint on scope error.
            fake_bot_copy = {"url": "https://example.feishu.cn/docx/doxcnBotCopy1", "token": "doxcnBotCopy1", "title": "副本"}
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._unready_probe()), \
                    mock.patch.object(reply_docs, "export_markdown_doc", return_value=fake_bot_copy):
                self.web.op(
                    "note_op",
                    18,
                    "op-pn-botcopy",
                    project=pid,
                    action="doc_create",
                    scope="project",
                    fallback_bot=True,
                )
                self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "done")
            self.assertEqual(self.web.acks[-1]["data"]["doc"]["mode"], "bot_copy")

            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._unready_probe()), \
                    mock.patch.object(
                        reply_docs,
                        "export_markdown_doc",
                        side_effect=DriveError("机器人应用缺少云空间权限：docs:document:import"),
                    ):
                self.web.op(
                    "note_op",
                    19,
                    "op-pn-botscope",
                    project=pid,
                    action="doc_create",
                    scope="project",
                    fallback_bot=True,
                )
                self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "failed")
            self.assertIn("docs:document:import", self.web.acks[-1]["message"])
            self.assertIn(feishu_docs.FEISHU_LOGIN_HINT, self.web.acks[-1]["message"])

        # Butler topic also supports notes.
        butler_id = butler_topic_id(CHAT)
        self.web.op("note_op", 20, "op-butler-save", butler_id, action="save", scope="topic", markdown="管家笔记", base_rev="")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(notes.read_note(self.state, "topic", butler_id).markdown, "管家笔记")

    def test_left_group_allows_only_fetch_and_blocks_writes_and_non_owner(self) -> None:
        group_chat = "oc_group_left_01"
        group_topic = "b" * 32
        write_topic(self.state, topic_id=group_topic, chat_id=group_chat, harness_id="claude")
        notes.write_note(self.state, "topic", group_topic, "退群前记录的笔记", base_rev="")
        self.sync.ops.shown = lambda: {group_chat: {"left": True, "name": "已退出的群"}}

        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._unready_probe()):
            self.web.op("note_op", 20, "op-lg-fetch", group_topic, action="fetch", scope="topic")
            self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.web.acks[-1]["data"]["markdown"], "退群前记录的笔记")

        self.web.op("note_op", 21, "op-lg-save", group_topic, action="save", scope="topic", markdown="试图修改", force=True)
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("只能查看", self.web.acks[-1]["message"])

        # Scope mismatch (topic scope with project_key) is refused.
        self.web.op("note_op", 22, "op-bad-scope", TOPIC, project="proj0001", action="fetch", scope="topic")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")

        # Non-owner is refused.
        self.runtime.access.is_owner = lambda _open_id: False
        self.web.op("note_op", 23, "op-non-owner", group_topic, action="fetch", scope="topic")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("使用者", self.web.acks[-1]["message"])

    def test_doc_create_idempotent_append_divergence_race_timeout_late_ack_probe_and_utf8(self) -> None:
        import subprocess
        from covey.app.web.web_push_client import WebError

        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        notes.write_note(self.state, "topic", TOPIC, "- 条目一\n- 条目二", base_rev="")

        # 1. doc_create twice does not create a second doc or rebind.
        created = {
            "url": "https://example.feishu.cn/docx/doxcnOnce0001",
            "token": "doxcnOnce0001",
            "doc_type": "docx",
            "title": "精读笔记",
            "revision_id": 1,
            "mode": "user",
        }
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "create_doc", return_value=created) as mk_create:
            self.web.op("note_op", 30, "op-c1", TOPIC, action="doc_create", scope="topic")
            self.sync.inbox_once()
            self.web.op("note_op", 31, "op-c2", TOPIC, action="doc_create", scope="topic")
            self.sync.inbox_once()
        self.assertEqual(mk_create.call_count, 1)
        self.assertEqual(self.web.acks[-1]["state"], "done")
        self.assertEqual(self.web.acks[-1]["data"]["doc"]["token"], "doxcnOnce0001")

        # 2. Editing above synced prefix marks diverged and refuses append (guides to overwrite_check).
        cur = notes.read_note(self.state, "topic", TOPIC)
        notes.write_note(self.state, "topic", TOPIC, "- 顶部插入\n- 条目一\n- 条目二", base_rev=cur.rev)
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "append_doc") as mk_append:
            self.web.op("note_op", 32, "op-div", TOPIC, action="doc_sync", scope="topic", sync_mode="append")
            self.sync.inbox_once()
        mk_append.assert_not_called()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("已分叉", self.web.acks[-1]["message"])

        # 3. Concurrent save shrinking note during append does not leave cursor past EOF.
        cur = notes.read_note(self.state, "topic", TOPIC)
        notes.write_note(self.state, "topic", TOPIC, "- 条目一\n- 条目二\n- 条目三", base_rev=cur.rev)

        def racing_append(*args, **kwargs):
            now_doc = notes.read_note(self.state, "topic", TOPIC)
            notes.write_note(self.state, "topic", TOPIC, "- 只剩一条", base_rev=now_doc.rev)
            return {"token": "doxcnOnce0001", "revision_id": 2}

        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "append_doc", side_effect=racing_append):
            self.web.op("note_op", 33, "op-race", TOPIC, action="doc_sync", scope="topic", sync_mode="append")
            self.sync.inbox_once()
        raced = notes.read_note(self.state, "topic", TOPIC)
        self.assertLessEqual(raced.feishu.synced_cursor_line, len(raced.markdown.splitlines()))
        self.assertTrue(raced.to_meta()["feishu"].get("diverged"))

        # 4. Append timeout marks append_uncertain and blocks blind duplicate append retry.
        cur = notes.read_note(self.state, "topic", TOPIC)
        items_s, pref_s, lines_s = notes.feishu_sync_snapshot("- 只剩一条")
        notes.update_feishu_meta(
            self.state,
            "topic",
            TOPIC,
            notes.NoteFeishuMeta(
                doc_token="doxcnOnce0001",
                doc_url="https://example.feishu.cn/docx/doxcnOnce0001",
                last_revision_id=2,
                synced_at=100,
                synced_cursor_line=lines_s,
                last_local_sha256=cur.rev,
                synced_items=items_s,
                synced_prefix_sha256=pref_s,
            ),
        )
        cur = notes.read_note(self.state, "topic", TOPIC)
        notes.write_note(self.state, "topic", TOPIC, "- 只剩一条\n- 待追加条", base_rev=cur.rev)
        cli_calls = 0

        def timeout_once(argv, **kwargs):
            nonlocal cli_calls
            cli_calls += 1
            raise subprocess.TimeoutExpired(argv, 90)

        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "_lark_env", return_value={}), \
                mock.patch.object(feishu_docs, "cli_result", side_effect=timeout_once):
            self.web.op("note_op", 34, "op-to1", TOPIC, action="doc_sync", scope="topic", sync_mode="append")
            self.sync.inbox_once()
            first_ack = self.web.acks[-1]
            self.web.op("note_op", 35, "op-to2", TOPIC, action="doc_sync", scope="topic", sync_mode="append")
            self.sync.inbox_once()
            second_ack = self.web.acks[-1]
        self.assertEqual(first_ack["state"], "failed")
        self.assertIn("不确定", first_ack["message"])
        self.assertEqual(second_ack["state"], "failed")
        self.assertEqual(cli_calls, 1)

        # 5. Late ack replay preserves note_op data and clears stored data from ledger after ack.
        real_req = self.sync.client.request
        failed_once = []

        def fail_first_ack(method, path, *args, **kwargs):
            if method == "POST" and path.startswith("/sync/ack") and not failed_once:
                failed_once.append(path)
                raise WebError("ack failed once", 400)
            return real_req(method, path, *args, **kwargs)

        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(self.sync.client, "request", side_effect=fail_first_ack):
            self.web.op("note_op", 36, "op-late-note", TOPIC, action="fetch", scope="topic")
            self.sync.inbox_once()
            self.assertFalse([a for a in self.web.acks if a["op_id"] == "op-late-note"])
            self.sync.inbox_once()
        replayed = [a for a in self.web.acks if a["op_id"] == "op-late-note"]
        self.assertEqual(len(replayed), 1)
        self.assertEqual(replayed[0]["state"], "done")
        self.assertIn("markdown", replayed[0].get("data") or {})
        self.assertNotIn("data", self.sync.ledger.get("op-late-note") or {})

        # 6. End-to-end probe (without stubbing probe_user_docs_profile) reads runtime.access.app_id and blocks other open_id.
        self.runtime.access.app_id = "cli_bot_real"
        all_scopes = " ".join(feishu_docs.REQUIRED_USER_SCOPES)
        other_user_status = {
            "appId": "cli_bot_real",
            "identities": {"user": {"status": "ready", "openId": "ou_someone_else", "scope": all_scopes}},
        }
        feishu_docs.clear_probe_cache()
        with mock.patch.object(feishu_docs, "_lark_env", return_value={"HOME": "/nonexistent"}), \
                mock.patch.object(feishu_docs, "cli_result", return_value=(other_user_status, None)):
            self.web.op("note_op", 37, "op-probe-e2e", TOPIC, action="fetch", scope="topic")
            self.sync.inbox_once()
        probe_ack = self.web.acks[-1]
        self.assertEqual(probe_ack["state"], "done")
        self.assertFalse(probe_ack["data"]["feishu_ready"])

        # 7. Non-UTF-8 project note does not abort push_once real-time sync.
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            rec = projects.new_record(chat_id=CHAT, name="乱码笔记专项", goal="g")
            projects.create(self.state, rec)
            self.sync.push_once(T0 + 20)
            path = notes.note_path(self.state, "project", rec["id"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"- \xc4\xe3\xba\xc3\n")
            before_upserts = len(self.web.upserts)
            self.sync.push_once(T0 + 400)
            self.assertGreater(len(self.web.upserts), before_upserts)
            proj_item = self._latest_item("project", rec["id"])
            self.assertTrue(proj_item["data"]["note_meta"].get("encoding_error"))

    def test_doc_bind_and_create_over_a_non_utf8_note_fail_and_keep_its_bytes(self) -> None:
        """A page loaded before the note went bad can still send doc_bind or doc_create: both fail and note.md keeps its bytes."""
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        path = notes.note_path(self.state, "topic", TOPIC)
        path.parent.mkdir(parents=True, exist_ok=True)
        raw_gbk = b"---\nscope: topic\n---\n- \xc4\xe3\xba\xc3 GBK\n"
        path.write_bytes(raw_gbk)
        bound = {
            "url": "https://example.feishu.cn/docx/doxcnBadEnc01",
            "token": "doxcnBadEnc01",
            "doc_type": "docx",
            "title": "精读笔记",
            "revision_id": 3,
            "mode": "user",
        }
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "inspect_doc", return_value=bound), \
                mock.patch.object(feishu_docs, "create_doc", return_value=bound):
            self.web.op("note_op", 40, "op-enc-bind", TOPIC, action="doc_bind", scope="topic",
                        doc_url="https://example.feishu.cn/docx/doxcnBadEnc01")
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "failed")
            self.assertIn("编码异常", self.web.acks[-1]["message"])
            self.assertEqual(path.read_bytes(), raw_gbk)
            self.web.op("note_op", 41, "op-enc-create", TOPIC, action="doc_create", scope="topic")
            self.sync.inbox_once()
            self.assertEqual(self.web.acks[-1]["state"], "failed")
            self.assertIn("编码异常", self.web.acks[-1]["message"])
        self.assertEqual(path.read_bytes(), raw_gbk)
        self.assertEqual(list(path.parent.glob("note.bak.*")), [])

    def test_doc_create_over_a_non_utf8_note_creates_nothing_in_feishu(self) -> None:
        """Binding refuses a note that is not UTF-8, so a document created first would stay behind in Feishu, empty and
        unbound: doc_create refuses before it creates one, as the user and as the bot's copy."""
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        path = notes.note_path(self.state, "topic", TOPIC)
        path.parent.mkdir(parents=True, exist_ok=True)
        raw_gbk = b"---\nscope: topic\n---\n- \xc4\xe3\xba\xc3 GBK\n"
        path.write_bytes(raw_gbk)
        created = {"url": "https://example.feishu.cn/docx/doxcnEmpty01", "token": "doxcnEmpty01", "title": "精读笔记",
                   "revision_id": 1}
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "create_doc", return_value=created) as mk_create:
            self.web.op("note_op", 42, "op-enc-user", TOPIC, action="doc_create", scope="topic")
            self.sync.inbox_once()
        mk_create.assert_not_called()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("编码异常", self.web.acks[-1]["message"])

        bot_copy = {"url": "https://example.feishu.cn/docx/doxcnBotEnc01", "token": "doxcnBotEnc01", "title": "副本"}
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._unready_probe()), \
                mock.patch.object(reply_docs, "export_markdown_doc", return_value=bot_copy) as mk_export:
            self.web.op("note_op", 43, "op-enc-bot", TOPIC, action="doc_create", scope="topic", fallback_bot=True)
            self.sync.inbox_once()
        mk_export.assert_not_called()
        self.assertEqual(self.web.acks[-1]["state"], "failed")
        self.assertIn("编码异常", self.web.acks[-1]["message"])
        self.assertEqual(path.read_bytes(), raw_gbk)


class FeishuNoteOpsTest(NotesCase):
    """The Feishu doc is the note (方案 1): unbind without touching the doc, the 精读 view, its comments and an excerpt
    appended to it, for a topic and for a project, and read-only once the project has ended."""

    DOC = "doxcnBound0001"
    PAGE = "https://example.invalid/app/x"

    def _bind(self, scope: str, key: str, title: str = "精读笔记") -> None:
        notes.update_feishu_meta(self.state, scope, key, notes.NoteFeishuMeta(
            doc_token=self.DOC, doc_url=f"https://example.feishu.cn/wiki/wikcn{key[:8]}", doc_type="wiki",
            doc_title=title, last_revision_id=7, synced_at=100))

    def _ack(self, op_id: str) -> dict:
        ack = self.web.acks[-1]
        self.assertEqual(ack["op_id"], op_id)
        return ack

    def _project(self, name: str = "精读专项") -> str:
        rec = projects.new_record(chat_id=CHAT, name=name, goal="验证专项总记")
        projects.create(self.state, rec)
        return rec["id"]

    def test_new_actions_take_the_right_lanes(self) -> None:
        for act in ("doc_unbind", "doc_append_excerpt"):  # In order with doc_bind / doc_create: 解绑再换 never races.
            self.assertEqual(WebSync.lane_of({"kind": "note_op", "topic_key": TOPIC,
                                              "payload": {"action": act, "scope": "topic"}}), "note_doc")
        for act in ("doc_fetch_view", "doc_comments"):  # A slow read never holds up a write.
            self.assertEqual(WebSync.lane_of({"kind": "note_op", "project_key": "proj0001",
                                              "payload": {"action": act, "scope": "project"}}), "note_view")

    def test_doc_unbind_keeps_the_old_body_and_the_feishu_doc_and_refreshes_note_meta(self) -> None:
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        path = notes.note_path(self.state, "topic", TOPIC)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("- 改版前写的本地笔记\n", encoding="utf-8")  # Plain Markdown, no frontmatter: a note from before.

        # The old body reads back as it was (the page offers 一键迁入 from it).
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()):
            self.web.op("note_op", 50, "op-legacy", TOPIC, action="fetch", scope="topic")
            self.sync.inbox_once()
        self.assertEqual(self._ack("op-legacy")["data"]["markdown"], "- 改版前写的本地笔记\n")

        self._bind("topic", TOPIC)
        with mock.patch("covey.feishu.docs.subprocess.run") as run:
            self.web.op("note_op", 51, "op-unbind-stale", TOPIC, action="doc_unbind", scope="topic", doc_token="doxcnOther0001")
            self.sync.inbox_once()
            self.assertEqual(self._ack("op-unbind-stale")["state"], "failed")
            self.assertEqual(notes.read_note(self.state, "topic", TOPIC).feishu.doc_token, self.DOC)

            self.web.op("note_op", 52, "op-unbind", TOPIC, action="doc_unbind", scope="topic", doc_token=self.DOC)
            self.sync.inbox_once()
            ack = self._ack("op-unbind")
            self.assertEqual(ack["state"], "done")
            self.assertIn("飞书里的文档没动", ack["message"])
            self.assertEqual(ack["data"]["doc"]["token"], self.DOC)
            self.assertNotIn("feishu", ack["data"]["meta"])
            self.assertNotIn("feishu", self._latest_item("topic", TOPIC)["data"]["note_meta"])

            self.web.op("note_op", 53, "op-unbind-again", TOPIC, action="doc_unbind", scope="topic")
            self.sync.inbox_once()
            self.assertEqual(self._ack("op-unbind-again")["state"], "done")
            self.assertIn("没有关联", self._ack("op-unbind-again")["message"])
        run.assert_not_called()  # Feishu is never asked: unbinding deletes nothing there.
        after = notes.read_note(self.state, "topic", TOPIC)
        self.assertEqual((after.markdown, after.feishu), ("- 改版前写的本地笔记\n", None))

        self.web.op("note_op", 54, "op-unbind-extra", TOPIC, action="doc_unbind", scope="topic", delete_remote=True)
        self.sync.inbox_once()
        self.assertEqual(self._ack("op-unbind-extra")["state"], "failed")

    def test_doc_fetch_view_and_doc_comments_read_the_bound_doc_for_a_topic_and_a_project(self) -> None:
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            pid = self._project()

            # Nothing bound yet: refused before lark-cli is asked.
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "fetch_view") as mk_view:
                self.web.op("note_op", 60, "op-view-unbound", TOPIC, action="doc_fetch_view", scope="topic")
                self.sync.inbox_once()
            mk_view.assert_not_called()
            self.assertEqual(self._ack("op-view-unbound")["state"], "failed")
            self.assertIn("还没有关联飞书文档", self._ack("op-view-unbound")["message"])

            self._bind("topic", TOPIC)
            self._bind("project", pid, title="专项总记")
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._unready_probe()):
                self.web.op("note_op", 61, "op-view-login", TOPIC, action="doc_fetch_view", scope="topic")
                self.sync.inbox_once()
            self.assertEqual(self._ack("op-view-login")["state"], "failed")
            self.assertIn(feishu_docs.FEISHU_LOGIN_HINT, self._ack("op-view-login")["message"])

            view = {"markdown": "# 远端新标题\n\n正文", "title": "远端新标题", "revision_id": 12, "truncated": False}
            listed = {"unresolved": [{"comment_id": "c1", "quote": "原句", "text": "改一下", "replies": [], "created_at": 1,
                                      "updated_at": 2, "whole": False}],
                      "resolved": [], "truncated": False}
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "fetch_view", return_value=view) as mk_view, \
                    mock.patch.object(feishu_docs, "list_comments", return_value=listed) as mk_list:
                self.web.op("note_op", 62, "op-view", TOPIC, action="doc_fetch_view", scope="topic")
                self.sync.inbox_once()
                topic_view = self._ack("op-view")
                self.web.op("note_op", 63, "op-cmt", project=pid, action="doc_comments", scope="project")
                self.sync.inbox_once()
                project_comments = self._ack("op-cmt")
            self.assertEqual(mk_view.call_args.args[:2], ("user-prof", self.DOC))
            self.assertEqual(topic_view["state"], "done")
            self.assertEqual(topic_view["data"]["view"]["markdown"], "# 远端新标题\n\n正文")
            self.assertEqual(topic_view["data"]["view"]["title"], "远端新标题")
            self.assertEqual(topic_view["data"]["view"]["revision_id"], 12)
            self.assertNotIn("truncated", topic_view["data"]["view"])
            self.assertEqual(topic_view["data"]["doc"]["token"], self.DOC)
            # Reading moves no sync cursor: the revision the old overwrite check compares against stays.
            self.assertEqual(notes.read_note(self.state, "topic", TOPIC).feishu.last_revision_id, 7)

            self.assertEqual(mk_list.call_args.args[:2], ("user-prof", self.DOC))
            self.assertEqual(project_comments["state"], "done")
            self.assertEqual(project_comments["data"]["comments"]["unresolved"][0]["text"], "改一下")
            self.assertEqual(project_comments["data"]["comments"]["resolved"], [])
            self.assertIn("未解决 1 条", project_comments["message"])

    def test_doc_fetch_view_stores_the_title_renamed_in_feishu(self) -> None:
        """A doc renamed in Feishu after it was bound: reading it for 精读 stores the new title in the binding, so the page and
        each turn's prompt tail stop naming the old one. The body and the rest of the binding stay; an unchanged or missing
        title writes nothing, and a note rebound to another doc while the title was being read keeps its own."""
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        notes.write_note(self.state, "topic", TOPIC, "- 本地留的一条\n", base_rev="")
        self._bind("topic", TOPIC, title="绑定时的旧名")
        path = notes.note_path(self.state, "topic", TOPIC)
        bound = notes.read_note(self.state, "topic", TOPIC)

        renamed = {"markdown": "# 飞书里改过的名字\n\n正文", "title": "飞书里改过的名字", "revision_id": 12, "truncated": False}
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "fetch_view", return_value=renamed):
            self.web.op("note_op", 130, "op-rename", TOPIC, action="doc_fetch_view", scope="topic")
            self.sync.inbox_once()
        ack = self._ack("op-rename")
        self.assertEqual(ack["state"], "done")
        self.assertEqual(ack["data"]["doc"]["title"], "飞书里改过的名字")
        after = notes.read_note(self.state, "topic", TOPIC)
        self.assertEqual(after.feishu, dataclasses.replace(bound.feishu, doc_title="飞书里改过的名字"))
        self.assertEqual((after.markdown, after.rev, after.updated_at), (bound.markdown, bound.rev, bound.updated_at))
        self.assertEqual(self._latest_item("topic", TOPIC)["data"]["note_meta"]["feishu"]["doc_title"], "飞书里改过的名字")
        tail = prompts.note_docs_block(self.state, TOPIC)
        self.assertIn("《飞书里改过的名字》", tail)
        self.assertNotIn("绑定时的旧名", tail)

        before = path.read_bytes()
        untitled = {"markdown": "正文第一行不是标题", "title": "", "truncated": False}
        for seq, (op_id, view) in enumerate((("op-same", renamed), ("op-untitled", untitled)), start=131):
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "fetch_view", return_value=view):
                self.web.op("note_op", seq, op_id, TOPIC, action="doc_fetch_view", scope="topic")
                self.sync.inbox_once()
            self.assertEqual(self._ack(op_id)["state"], "done")
            self.assertEqual(path.read_bytes(), before, op_id)

        other = notes.NoteFeishuMeta(doc_token="doxcnOther0001", doc_url="https://example.feishu.cn/docx/doxcnOther0001",
                                     doc_title="另一个文档")

        def rebound_meanwhile(*_args, **_kwargs) -> dict:
            notes.update_feishu_meta(self.state, "topic", TOPIC, other)
            return {"markdown": "# 旧文档又改了名\n", "title": "旧文档又改了名", "truncated": False}

        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "fetch_view", side_effect=rebound_meanwhile):
            self.web.op("note_op", 133, "op-race", TOPIC, action="doc_fetch_view", scope="topic")
            self.sync.inbox_once()
        self.assertEqual(self._ack("op-race")["state"], "done")
        self.assertEqual(notes.read_note(self.state, "topic", TOPIC).feishu.doc_title, "另一个文档")

    def test_doc_append_excerpt_adds_the_words_and_a_link_back_and_leaves_the_local_note_alone(self) -> None:
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        self._bind("topic", TOPIC)
        before = notes.note_path(self.state, "topic", TOPIC).read_bytes()

        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch("covey.core.web_sync.page_url", return_value=self.PAGE), \
                mock.patch.object(feishu_docs, "append_doc", return_value={"token": self.DOC, "revision_id": 9}) as mk_append:
            self.web.op("note_op", 70, "op-ex", TOPIC, action="doc_append_excerpt", scope="topic",
                        excerpt="> 锁竞争是根因\n> 先查缓存", source_seq=3)
            self.sync.inbox_once()
        ack = self._ack("op-ex")
        self.assertEqual(ack["state"], "done")
        self.assertEqual(mk_append.call_args.args[:2], ("user-prof", self.DOC))
        self.assertEqual(mk_append.call_args.args[2],
                         f"> 锁竞争是根因\n> 先查缓存\n\n来源：[T7 第 3 轮]({self.PAGE}/topics/{TOPIC}?seq=3)")
        self.assertIsNone(mk_append.call_args.kwargs.get("revision_id"))  # Onto the latest: the doc is edited in place.
        self.assertEqual(ack["data"]["doc"]["revision_id"], 9)
        self.assertEqual(notes.note_path(self.state, "topic", TOPIC).read_bytes(), before)

        # Without a page address the source is still named, with no link.
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch("covey.core.web_sync.page_url", return_value=""), \
                mock.patch.object(feishu_docs, "append_doc", return_value={"token": self.DOC}) as mk_plain:
            self.web.op("note_op", 71, "op-ex-plain", TOPIC, action="doc_append_excerpt", scope="topic", excerpt="一句话")
            self.sync.inbox_once()
        self.assertEqual(self._ack("op-ex-plain")["state"], "done")
        self.assertEqual(mk_plain.call_args.args[2], "一句话\n\n来源：T7")

        # A timeout may have written it: said so, and the local note keeps no mark that would block the next excerpt.
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "append_doc",
                                  side_effect=feishu_docs.DocsError("飞书文档写入超时，远端可能已生效（结果不确定）", uncertain=True)):
            self.web.op("note_op", 72, "op-ex-timeout", TOPIC, action="doc_append_excerpt", scope="topic", excerpt="再一句")
            self.sync.inbox_once()
        self.assertEqual(self._ack("op-ex-timeout")["state"], "failed")
        self.assertIn("不确定", self._ack("op-ex-timeout")["message"])
        self.assertFalse(notes.read_note(self.state, "topic", TOPIC).feishu.append_uncertain)

        bad = ({"excerpt": "  "}, {"excerpt": "x", "source_seq": 0}, {"excerpt": "x", "source_seq": True},
               {"excerpt": "x", "source_topic_key": "f" * 32}, {"excerpt": "长" * notes.MAX_BYTES})
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "append_doc") as mk_never:
            for n, extra in enumerate(bad):
                with self.subTest(extra=str(extra)[:40]):
                    self.web.op("note_op", 73 + n, f"op-ex-bad-{n}", TOPIC, action="doc_append_excerpt", scope="topic", **extra)
                    self.sync.inbox_once()
                    self.assertEqual(self._ack(f"op-ex-bad-{n}")["state"], "failed")
        mk_never.assert_not_called()

    def test_project_excerpt_names_the_member_topic_it_came_from(self) -> None:
        self.topic(status="done")
        self.sync.push_once(T0 + 10)
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            pid = self._project()
            self._bind("project", pid, title="专项总记")
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch("covey.core.web_sync.page_url", return_value=self.PAGE), \
                    mock.patch.object(feishu_docs, "append_doc", return_value={"token": self.DOC}) as mk_append:
                self.web.op("note_op", 80, "op-pex", project=pid, action="doc_append_excerpt", scope="project",
                            excerpt="负责人房间里划的一句", source_topic_key=TOPIC, source_seq=5)
                self.sync.inbox_once()
                self.web.op("note_op", 81, "op-pex-nosrc", project=pid, action="doc_append_excerpt", scope="project",
                            excerpt="没说出处", source_seq=5)
                self.sync.inbox_once()
        self.assertEqual(self._ack("op-pex-nosrc")["state"], "failed")  # A turn number means nothing without its topic.
        self.assertEqual(mk_append.call_count, 1)
        self.assertEqual(mk_append.call_args.args[2], f"负责人房间里划的一句\n\n来源：[T7 第 5 轮]({self.PAGE}/topics/{TOPIC}?seq=5)")

    def test_an_ended_project_reads_its_notes_but_writes_none(self) -> None:
        with mock.patch.dict(os.environ, {projects.ENV: "1"}):
            pid = self._project("收尾了的专项")
            lead = projects.lead_topic_id(CHAT, pid)
            write_topic(self.state, topic_id=lead, chat_id=CHAT, harness_id="claude",
                        project=projects.project_field(pid, projects.LEAD))
            for scope, key in (("project", pid), ("topic", lead)):
                notes.write_note(self.state, scope, key, "- 收尾前的记录", base_rev="")
                self._bind(scope, key)
            projects.set_state(self.state, pid, projects.DONE)

            view = {"markdown": "正文", "title": "专项总记", "truncated": False}
            listed = {"unresolved": [], "resolved": [], "truncated": False}
            writes = (("save", {"markdown": "改", "force": True}), ("doc_unbind", {}), ("doc_append_excerpt", {"excerpt": "x"}),
                      ("doc_bind", {"doc_url": "https://example.feishu.cn/docx/doxcnNew00001"}), ("doc_create", {}),
                      ("doc_sync", {"sync_mode": "append"}))
            seq = 90
            with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                    mock.patch.object(feishu_docs, "fetch_view", return_value=view), \
                    mock.patch.object(feishu_docs, "list_comments", return_value=listed), \
                    mock.patch.object(feishu_docs, "append_doc") as mk_append, \
                    mock.patch.object(feishu_docs, "create_doc") as mk_create, \
                    mock.patch.object(feishu_docs, "inspect_doc") as mk_inspect:
                for scope, key in (("project", pid), ("topic", lead)):
                    target = {"project": key} if scope == "project" else {"topic": key}
                    for action in ("fetch", "doc_fetch_view", "doc_comments"):
                        seq += 1
                        self.web.op("note_op", seq, f"op-end-{seq}", action=action, scope=scope, **target)
                        self.sync.inbox_once()
                        self.assertEqual(self._ack(f"op-end-{seq}")["state"], "done", (scope, action))
                    for action, extra in writes:
                        seq += 1
                        self.web.op("note_op", seq, f"op-end-{seq}", action=action, scope=scope, **target, **extra)
                        self.sync.inbox_once()
                        ack = self._ack(f"op-end-{seq}")
                        self.assertEqual(ack["state"], "failed", (scope, action))
                        self.assertIn("已经结束", ack["message"])
            for mk in (mk_append, mk_create, mk_inspect):
                mk.assert_not_called()
            for scope, key in (("project", pid), ("topic", lead)):
                kept = notes.read_note(self.state, scope, key)
                self.assertEqual((kept.markdown, kept.feishu.doc_token), ("- 收尾前的记录", self.DOC))
                self.assertEqual(kept.feishu.doc_title, "精读笔记")  # The doc's title as read is not written back either.

    def test_a_left_group_still_reads_the_doc_but_appends_nothing(self) -> None:
        group_chat = "oc_group_left_02"
        group_topic = "c" * 32
        write_topic(self.state, topic_id=group_topic, chat_id=group_chat, harness_id="claude")
        self._bind("topic", group_topic)
        self.sync.ops.shown = lambda: {group_chat: {"left": True, "name": "已退出的群"}}
        view = {"markdown": "正文", "title": "群里的笔记", "truncated": False}
        with mock.patch.object(feishu_docs, "probe_user_docs_profile", return_value=self._ready_probe()), \
                mock.patch.object(feishu_docs, "fetch_view", return_value=view), \
                mock.patch.object(feishu_docs, "append_doc") as mk_append:
            self.web.op("note_op", 120, "op-lg-view", group_topic, action="doc_fetch_view", scope="topic")
            self.sync.inbox_once()
            self.assertEqual(self._ack("op-lg-view")["state"], "done")
            self.web.op("note_op", 121, "op-lg-ex", group_topic, action="doc_append_excerpt", scope="topic", excerpt="x")
            self.sync.inbox_once()
            self.assertEqual(self._ack("op-lg-ex")["state"], "failed")
            self.assertIn("只能查看", self._ack("op-lg-ex")["message"])
        mk_append.assert_not_called()
        self.assertEqual(notes.read_note(self.state, "topic", group_topic).feishu.doc_title, "精读笔记")


if __name__ == "__main__":
    unittest.main()
