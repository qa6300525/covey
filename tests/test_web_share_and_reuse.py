"""Web share_doc export, historical image reuse forwarding, and project library archiving tests."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from covey.app.butler import butler_projects
from covey.app.turns import reply_docs
from covey.app.web import web_files, web_images
from covey.core import project_library, projects, web_sync
from covey.core.state import write_json
from support.records import write_topic
from test_project_lead import CHAT
from test_web_sync import T0, TOPIC, WebCase


class ShareDocTest(WebCase):
    """Data contract v71 ``share_doc``: exports selected Markdown to Feishu cloud docx and returns link via ack data."""

    def test_export_markdown_doc_creates_folder_and_imports_docx(self):
        calls = []

        def fake_drive(profile, sub, *args, **kwargs):
            calls.append((profile, sub, args))
            if sub == "+create-folder" and "--folder-token" not in args:
                return {"folder_token": "fld_root", "url": "https://feishu.cn/drive/folder/fld_root"}
            if sub == "+member-add":
                return {"ok": True}
            if sub == "+create-folder" and "--folder-token" in args:
                return {"folder_token": "fld_day"}
            if sub == "+import":
                return {"url": "https://feishu.cn/docx/doc_abc123", "token": "doc_abc123"}
            raise AssertionError(f"unexpected drive call: {sub} {args}")

        with mock.patch("covey.feishu.drive.drive_call", side_effect=fake_drive):
            res = reply_docs.export_markdown_doc(
                self.state, "bot-profile", "# 方案对比\n\n- 结论已确认",
                title="网页分享测试", log=self.logs.append, owner=("ou_owner", CHAT),
            )

        self.assertEqual(res["url"], "https://feishu.cn/docx/doc_abc123")
        self.assertEqual(res["token"], "doc_abc123")
        self.assertEqual(res["title"], "网页分享测试")
        self.assertEqual([c[1] for c in calls], ["+create-folder", "+member-add", "+create-folder", "+import"])

    def test_share_doc_outbox_delivers_link_in_ack_without_extra_upserts(self):
        self.runtime.access.is_owner = lambda open_id: open_id == "ou_owner"
        self.env.profile = "bot-profile"
        self.topic(status="done", lines=(("user", "整理一下"), ("assistant", "这是完整方案")))
        self.sync.push_once(T0 + 10)
        upserts_before = len(self.web.upserts)

        self.assertIn("share_doc", web_sync.KINDS)
        self.assertIn("share_doc", web_sync.LEFT_GROUP_OPS)

        fake_doc = {"url": "https://feishu.cn/docx/doc_xyz", "token": "doc_xyz", "title": "方案整理"}
        with mock.patch.object(reply_docs, "export_markdown_doc", return_value=fake_doc) as exp:
            self.web.op("share_doc", 1, "op-sd-1", TOPIC, title="方案整理", markdown="# 方案\n\n正文内容")
            self.sync.inbox_once()

        exp.assert_called_once()
        ack = self.web.acks[-1]
        self.assertEqual((ack["op_id"], ack["state"]), ("op-sd-1", "done"))
        self.assertEqual(ack["data"], fake_doc)
        self.assertEqual(len(self.web.upserts), upserts_before, "share_doc does not force extra snapshot upserts")
        self.assertNotIn("data", self.sync.ledger.ops["op-sd-1"])

        # Empty markdown is rejected cleanly.
        self.web.op("share_doc", 2, "op-sd-empty", TOPIC, title="空", markdown="   ")
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")

        # Oversized markdown (>200 KB) is rejected cleanly.
        self.web.op("share_doc", 3, "op-sd-big", TOPIC, title="超大", markdown="x" * 200_050)
        self.sync.inbox_once()
        self.assertEqual(self.web.acks[-1]["state"], "failed")


class ReuseImagesAndLeadArchiveTest(unittest.TestCase):
    """Historical synced images can be reused on web say (rejecting path traversal) and archived into project library."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {projects.ENV: "1"})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir(parents=True)

    def test_resolve_local_files_and_copy_reused_reject_outside_state_dir(self):
        img_id = "0123456789abcdef01234567"
        bad_id = "fedcba9876543210fedcba98"
        src = self.state / "topics" / "src_topic" / "incoming_media" / "shot.png"
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-bytes")
        outside = Path(self.tmp.name) / "secret.png"
        outside.write_bytes(b"secret")

        write_json(self.state / "web" / "images.json", {
            "files": {
                str(src): [src.stat().st_size, int(src.stat().st_mtime), img_id],
                str(outside): [outside.stat().st_size, int(outside.stat().st_mtime), bad_id],
            },
        })

        resolved = web_images.resolve_local_files(self.state, [img_id, bad_id, "not-an-id"])
        self.assertEqual(resolved, [(img_id, src.resolve())])

        dest_dir = self.state / "topics" / "lead_topic" / "incoming_media"
        copied = web_files.copy_reused(self.state, dest_dir, [img_id, bad_id])
        self.assertEqual(len(copied), 1)
        self.assertEqual(copied[0].kind, "image")
        copied_path = Path(copied[0].path)
        self.assertTrue(copied_path.is_file())
        self.assertEqual(copied_path.read_bytes(), b"\x89PNG\r\n\x1a\nfake-png-bytes")
        self.assertEqual(copied_path.parent, dest_dir)

    def test_resolve_local_files_filters_card_fallback_image_id(self):
        from covey.feishu import message_parts

        keep_id = "0123456789abcdef0123456789abcdef"
        rocket_id = "931bf7a54fa7ccf25a2bbdc23118e580"
        keep_path = self.state / "topics" / "src_topic" / "incoming_media" / "keep.png"
        rocket_path = self.state / "topics" / "src_topic" / "incoming_media" / "rocket.png"
        keep_path.parent.mkdir(parents=True, exist_ok=True)
        keep_path.write_bytes(b"\x89PNG\r\n\x1a\nkeep")
        rocket_path.write_bytes(b"\x89PNG\r\n\x1a\nrocket")
        write_json(self.state / "web" / "images.json", {
            "files": {
                str(keep_path): [keep_path.stat().st_size, int(keep_path.stat().st_mtime), keep_id],
                str(rocket_path): [rocket_path.stat().st_size, int(rocket_path.stat().st_mtime), rocket_id],
            },
        })
        with mock.patch.object(message_parts, "CARD_FALLBACK_IMAGE_IDS", frozenset({rocket_id})):
            resolved = web_images.resolve_local_files(self.state, [rocket_id, keep_id])
        self.assertEqual(resolved, [(keep_id, keep_path.resolve())])

    def test_listed_reuse_images_validates_format_and_cap(self):
        valid = "abcdef0123456789abcdef01"
        self.assertEqual(web_files.listed_reuse_images([valid, valid.upper()]), [valid])
        self.assertEqual(web_files.listed_reuse_images(None), [])
        with self.assertRaises(ValueError):
            web_files.listed_reuse_images("not-a-list")
        with self.assertRaises(ValueError):
            web_files.listed_reuse_images(["../bad"])
        with self.assertRaises(ValueError):
            web_files.listed_reuse_images([f"{i:024x}" for i in range(10)])

    def test_butler_project_send_archives_carried_media_into_project_library(self):
        from covey.app.butler import butler_handoff, butler_topics

        record = projects.new_record(chat_id=CHAT, name="归档测试专项", goal="核查附件归档")
        lead_topic = projects.lead_topic_id(CHAT, record["id"])
        record["lead_topic_id"] = lead_topic
        projects.create(self.state, record)
        write_topic(self.state, topic_id=lead_topic, chat_id=CHAT, harness_id="claude", kind="lead", project_id=record["id"])

        src_media = self.state / "topics" / "butler_root" / "incoming_media" / "design_spec.png"
        src_media.parent.mkdir(parents=True, exist_ok=True)
        src_media.write_bytes(b"\x89PNG\r\n\x1a\narchived-content")

        enqueued = []
        fake_app = SimpleNamespace(
            harness=SimpleNamespace(context=SimpleNamespace(state_dir=self.state, topic_id=lead_topic)),
            runtime=SimpleNamespace(jobs=SimpleNamespace(settling=lambda _m: False), log=lambda _m: None),
            submission=SimpleNamespace(precheck=lambda *a, **k: "", enqueue_chat_job=lambda ctx, text, chat, mid, **kw: enqueued.append(text) or SimpleNamespace(job_id=7)),
        )
        fake_ctx = SimpleNamespace(state_dir=self.state, topic_id=lead_topic, history_path=self.state / "topics" / lead_topic / "history.jsonl")
        env = SimpleNamespace(
            state_dir=self.state,
            runtime=SimpleNamespace(log=lambda _m: None, owner_open_id="ou_owner"),
            topics=SimpleNamespace(apps={"claude": fake_app}),
        )
        request = SimpleNamespace(id="req-1", job_key="job-k1", args={"pid": record["id"], "text": "请收下这份设计图"})
        owner_msg = butler_handoff.Asked(
            said=(("请收下", 1700000000.0),),
            roots=(src_media.parent,),
            full=("请收下",),
            message_id="om_fwd_1",
        )
        carried = [SimpleNamespace(path=str(src_media), name="design_spec.png", kind="image")]

        with mock.patch.dict(os.environ, {projects.MEMORY_ENV: "1"}), \
                mock.patch.object(butler_projects, "lead_target", return_value=(fake_app, fake_ctx)), \
                mock.patch.object(butler_handoff, "asked", return_value=owner_msg), \
                mock.patch.object(butler_handoff, "chosen", return_value=(owner_msg, carried)), \
                mock.patch.object(butler_handoff, "carry", return_value=carried), \
                mock.patch.object(butler_handoff, "shown", return_value="请收下这份设计图"), \
                mock.patch.object(butler_topics, "live_turn", return_value=None):
            res = butler_projects._send(
                env, request, CHAT, self.state, "请收下这份设计图",
                self.state / "main-thread" / "opened" / "req-1.json", "tok1",
            )

        self.assertTrue(res.get("ok"), res)
        rows = project_library.entries(self.state, record["id"])
        self.assertEqual(len(rows), 1, f"expected 1 library entry, got {rows}")
        self.assertIn("design_spec", rows[0]["name"])
        self.assertEqual(len(enqueued), 1)


if __name__ == "__main__":
    unittest.main()
