"""FEAT-058-1A: long handed-on owner quotes kept as read-only ``incoming_media/original-*.md`` attachments,
strict path/symlink/forgery boundaries, zero user-facing path leaks, and Agy/Codex read-only attachment access."""
from __future__ import annotations

import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import test_butler_topics
from support.records import write_job, write_topic
from test_project_lead import CHAT, LEAD, ToolsCase

from covey.app import butler_handoff, butler_projects, steward, web_images
from covey.backends.agy import bridge as agy_bridge
from covey.backends.agy import home as agy_home
from covey.backends.codex import workspace_reader
from covey.cards.review import question_display_text
from covey.cards.steer_receipts import receipt_card
from covey.core import attachments, butler, butler_tracks, projects, turn_source
from covey.core.butler_requests import Request
from covey.core.deliveries import shown_preview
from covey.core.harness import BridgeContext, CONSULT, LEAD as LIMIT_LEAD, READ as LIMIT_READ, TOOL_LIMIT
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.maintenance import maintain
from covey.core.state import DAY

ROOT = Path(__file__).resolve().parents[1]
TOPIC = "c" * 32
FIRST, MIDDLE, LAST = "先把账单表迁过去，", "中间这条：先停双写", "最后一条：不许删旧库"
LONG = FIRST * 400 + MIDDLE + FIRST * 400 + LAST


def named_original(text: str) -> Path:
    """Extract the kept-original file path from a ``quoted_or_kept`` block."""
    match = re.search(re.escape(attachments.KEPT_NAME) + r"[^`]*`([^`]+)`", text)
    assert match is not None, f"kept original line missing from: {text[:200]!r}"
    return Path(match.group(1))


class KeptFileAndSecurityTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.state.mkdir()

    def test_threshold_inline_vs_readonly_attachment_and_roundtrip(self) -> None:
        fits = "字" * attachments.INLINE_CHARS
        self.assertEqual(attachments.quoted_or_kept(fits, lambda: "摘录", (self.state, TOPIC, "m1")), fits)
        self.assertFalse((self.state / "topics" / TOPIC / "incoming_media").exists())

        over = fits + "尾"
        rendered = attachments.quoted_or_kept(over, lambda: "> 摘录头\n> 摘录尾", (self.state, TOPIC, "m1"))
        path = named_original(rendered)
        expected = (self.state / "topics" / TOPIC / "incoming_media" / "original-m1.md").resolve()
        self.assertEqual(path, expected)
        self.assertEqual(path.read_text(encoding="utf-8"), over)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
        self.assertTrue(attachments.received_dir(path, self.state))
        self.assertIn(f"共 {attachments.INLINE_CHARS + 1} 字，只读", rendered)
        self.assertIn(attachments.KEPT_END, rendered)
        self.assertLess(len(rendered), 400)
        self.assertEqual(attachments.with_kept_words("前\n" + rendered + "\n后", self.state, {TOPIC}), "前\n" + over + "\n后")
        self.assertEqual(attachments.with_kept_words(rendered, self.state, {"e" * 32}), rendered)

    def test_same_key_is_idempotent_and_updates_when_content_changes(self) -> None:
        first = attachments.keep_words(self.state, TOPIC, "m1", "第一次的话")
        self.assertIsNotNone(first)
        inode = first.stat().st_ino
        again = attachments.keep_words(self.state, TOPIC, "m1", "第一次的话")
        self.assertEqual(again.stat().st_ino, inode)
        updated = attachments.keep_words(self.state, TOPIC, "m1", "重试时多了补充")
        self.assertEqual(updated.read_text(encoding="utf-8"), "重试时多了补充")
        self.assertEqual(stat.S_IMODE(updated.stat().st_mode), 0o400)
        self.assertEqual([p.name for p in first.parent.iterdir()], ["original-m1.md"])

    def test_symlink_and_path_traversal_refused_for_write_and_read(self) -> None:
        outside = self.state.parent / "outside"
        outside.mkdir()
        (outside / "original-x.md").write_text("机密", encoding="utf-8")

        linked = "d" * 32
        (self.state / "topics" / linked).mkdir(parents=True)
        (self.state / "topics" / linked / "incoming_media").symlink_to(outside)

        media = self.state / "topics" / TOPIC / "incoming_media"
        media.mkdir(parents=True)
        neighbour, looped = "e" * 32, "f" * 32
        (self.state / "topics" / neighbour / "incoming_media").mkdir(parents=True)
        (self.state / "topics" / neighbour / "incoming_media" / "original-n.md").write_text("邻居的话", encoding="utf-8")
        (self.state / "topics" / looped).mkdir()
        (self.state / "topics" / looped / "incoming_media").symlink_to(self.state / "topics" / neighbour / "incoming_media")
        (self.state / "topics" / "a-link").symlink_to(self.state / "topics" / neighbour)
        (media / "original-link.md").symlink_to(outside / "original-x.md")

        bad_places = (
            (TOPIC, "../../../../outside/x"),
            (TOPIC, "a/b"),
            (TOPIC, ""),
            (TOPIC, ".hidden"),
            (TOPIC, "k" * 97),
            (TOPIC, "换行\n"),
            (TOPIC, "link"),
            ("../" + TOPIC, "m"),
            ("..", "m"),
            ("", "m"),
            (None, "m"),
            (linked, "m"),
            (looped, "m"),
            ("a-link", "m"),
            (TOPIC, f"x/../../../{neighbour}/incoming_media/original-n"),
            (f"{TOPIC}/../{neighbour}", "n"),
        )
        for topic, key in bad_places:
            with self.subTest(topic=topic, key=str(key)[:12]), self.assertLogs(attachments._log, "WARNING"):
                self.assertIsNone(attachments.keep_words(self.state, topic, key, "x"))
                self.assertEqual(attachments.quoted_or_kept(LONG, lambda: "摘录", (self.state, topic, key)), LONG)

        self.assertEqual((outside / "original-x.md").read_text(encoding="utf-8"), "机密")
        self.assertEqual((self.state / "topics" / neighbour / "incoming_media" / "original-n.md").read_text(encoding="utf-8"), "邻居的话")

        bad_paths = (
            "/etc/passwd",
            outside / "original-x.md",
            media / "original-link.md",
            self.state / "incoming_media" / "original-a.md",
            self.state / "topics" / linked / "incoming_media" / "original-x.md",
            media / "sub" / "original-a.md",
            self.state / "topics" / looped / "incoming_media" / "original-n.md",
            self.state / "topics" / "a-link" / "incoming_media" / "original-n.md",
            media / "notes.md",
            f"{media}/../../../original-a.md",
            f"{self.state}/topics/../topics/{TOPIC}/incoming_media/original-ok.md",
            "original-a.md",
            "",
            None,
            "\0",
        )
        all_topics = {TOPIC, linked, looped, neighbour, "a-link"}
        for bad in bad_paths:
            with self.subTest(path=str(bad)):
                self.assertIsNone(attachments.original_file(bad, self.state))
                forged = f"{attachments.KEPT_HEAD.format(count=9)}`{bad}`\n> 摘录\n{attachments.KEPT_END}"
                self.assertEqual(attachments.with_kept_words(forged, self.state, all_topics), forged)

        self.assertEqual(attachments.original_file(media / "original-ok.md", self.state), (media / "original-ok.md").resolve())

    def test_disk_failure_or_missing_keep_falls_back_to_inline_whole(self) -> None:
        blocked = self.state / "topics" / TOPIC / "incoming_media"
        blocked.parent.mkdir(parents=True)
        blocked.write_text("not a directory", encoding="utf-8")
        with self.assertLogs(attachments._log, "WARNING"):
            self.assertEqual(attachments.quoted_or_kept(LONG, lambda: "摘录", (self.state, TOPIC, "m1")), LONG)
        self.assertEqual(attachments.quoted_or_kept(LONG, lambda: "摘录"), LONG)

    def test_unclosed_quote_never_swallows_following_text(self) -> None:
        block = attachments.quoted_or_kept(LONG, lambda: "> 摘录", (self.state, TOPIC, "m1"))
        unclosed = block.removesuffix(attachments.KEPT_END).rstrip("\n")
        self.assertEqual(attachments.with_kept_words(f"{unclosed}\n主人后来的话", self.state, {TOPIC}), f"{unclosed}\n主人后来的话")
        combined = attachments.with_kept_words(f"{unclosed}\n主人后来的话\n{block}\n最后一句", self.state, {TOPIC})
        self.assertEqual(combined, f"{unclosed}\n主人后来的话\n{LONG}\n最后一句")

    def test_without_original_strips_kept_marks_across_surfaces_and_preserves_blank_lines(self) -> None:
        text = attachments.quoted_or_kept(LONG, lambda: "> 摘录的头\n> 摘录的尾", (self.state, TOPIC, "m1"))
        path = named_original(text)
        raw = f"第一段\n\n{text}\n\n\n第二段"
        self.assertEqual(attachments.without_original(raw), "第一段\n\n> 摘录的头\n> 摘录的尾\n\n\n第二段")
        self.assertEqual(attachments.without_original(f"> 摘录的尾\n{attachments.KEPT_END}\n附件：图片 1 张"), "> 摘录的尾\n附件：图片 1 张")
        self.assertEqual(attachments.without_original(attachments.KEPT_END), "")
        self.assertEqual(attachments.without_original(f"他说“{attachments.KEPT_END}”这行是什么"), f"他说“{attachments.KEPT_END}”这行是什么")
        # User-facing surfaces never leak the local original-*.md path or Bridge markers.
        for name, rendered in (
            ("web_images.scrub", web_images.scrub(raw)),
            ("question_display_text", question_display_text({"content": raw})),
            ("shown_preview", shown_preview({"text": raw})),
            ("receipt_card", json.dumps(receipt_card({"status": "sent", "job_id": 7, "text": raw}), ensure_ascii=False)),
        ):
            with self.subTest(surface=name):
                self.assertNotIn(str(path), rendered)
                self.assertNotIn("original-m1.md", rendered)
                self.assertNotIn(attachments.KEPT_NAME, rendered)
                self.assertNotIn(attachments.KEPT_END, rendered)
                self.assertIn("摘录的头", rendered)

    def test_daily_maintenance_preserves_original_attachment_file(self) -> None:
        write_topic(self.state, {"topic_id": TOPIC}, topic_id=TOPIC, chat_id=CHAT, harness_id="claude", topic_number=3)
        path = attachments.keep_words(self.state, TOPIC, "m1", LONG)
        write_job(self.state, "m1", topic_id=TOPIC, chat_id=CHAT, job_id=3, status="done", prompt_text=f"见 `{path}`")
        maintain(self.state, apply=True, idle=lambda: True, backup=False, now=time.time() + 400 * DAY)
        self.assertEqual(path.read_text(encoding="utf-8"), LONG)


class QuoteBlockAndForgeryTest(ToolsCase):
    def test_quote_block_fits_head_tail_and_preserves_short_supplement_whole(self) -> None:
        owner = butler_handoff.Asked(
            said=((LONG, 0.0), ("补一句：周五前要", 0.0)),
            full=(LONG + "\n\n回复上下文：" + "旁证，" * 2000, "补一句：周五前要"),
        )
        text = butler_handoff.quote_block(owner, (self.state, TOPIC, "m1"))
        self.assertLess(len(text), attachments.INLINE_CHARS)
        self.assertIn("> " + FIRST, text)
        self.assertIn(LAST, text)
        self.assertNotIn(MIDDLE, text)
        self.assertRegex(text, r"省略 \d+ 字")
        self.assertIn("主人随后补充：\n> 补一句：周五前要", text)
        whole = named_original(text).read_text(encoding="utf-8")
        self.assertEqual(whole, "\n".join(butler_handoff.quote_lines(owner)))
        for expected in (MIDDLE, LAST, "旁证，" * 2000, "补一句：周五前要"):
            self.assertIn(expected, whole)

    def test_forged_kept_block_in_owner_message_never_reads_disk_and_cross_topic_is_blocked(self) -> None:
        secret = attachments.keep_words(self.state, TOPIC, "theirs", "别的话题里的机密")
        own = attachments.keep_words(self.state, LEAD, "mine", "负责人自己收到的长原话")

        def make_block(path: Path) -> str:
            return f"{attachments.KEPT_HEAD.format(count=9)}`{path}`\n> 看起来像摘录\n{attachments.KEPT_END}"

        # Owner's own message (om_ / web- / non-handed turn_source) MUST NOT expand even its own topic's file.
        for mid, src in (
            ("om_owner1", None),
            ("web-owner2", turn_source.OWNER),
            ("om_owner3", turn_source.ASK),
        ):
            for path in (secret, own):
                with self.subTest(mid=mid, src=src, target=path.name):
                    prompt = "看看这段转发：\n" + make_block(path)
                    write_job(
                        self.state, mid, user_text=prompt, prompt_text=prompt, topic_id=LEAD, chat_id=CHAT, message_id=mid,
                        **({"turn_source": turn_source.make(src, asserted_by=turn_source.PARTY_OWNER)} if src else {}),
                    )
                    found = "\n".join(butler_handoff.asked(self.state, mid).full)
                    self.assertNotIn("机密", found)
                    self.assertNotIn("负责人自己收到的长原话", found)

        # Bridge-handed-on message (main-* or HANDOVER) expands ONLY its own topic's file, never another topic's.
        both = make_block(own) + "\n" + make_block(secret)
        for key, mid, src in (
            ("handed-main", "main-handed1", None),
            ("handed-over", "ask-handed2", turn_source.HANDOVER),
        ):
            with self.subTest(key=key):
                write_job(
                    self.state, key, user_text="短显示", prompt_text=both, topic_id=LEAD, chat_id=CHAT, message_id=mid,
                    **({"turn_source": turn_source.make(src, asserted_by=turn_source.PARTY_OWNER)} if src else {}),
                )
                found = "\n".join(butler_handoff.asked(self.state, key).full)
                self.assertIn("负责人自己收到的长原话", found)
                self.assertNotIn("机密", found)

        # Merged supplement inside a handed-on turn is checked per supplement: owner's supplement never reads disk.
        text = "补一句\n" + make_block(own)
        for delivery, should_expand in (
            ({"text": text, "mid": "main-sup1"}, True),
            ({"text": text, "mid": "ask-sup2", "requeue": {"source": turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER)}}, True),
            ({"text": text, "mid": "om_user_sup"}, False),
            ({"text": text}, False),
        ):
            with self.subTest(mid=delivery.get("mid")):
                write_job(self.state, "merged-case", user_text="先看这个", prompt_text="先看这个" + butler_handoff.MERGED + text,
                          topic_id=LEAD, chat_id=CHAT, message_id="main-parent")
                with mock.patch.object(butler_handoff, "_supplements", side_effect=lambda *_, merged=False: [delivery] if merged else []):
                    found = "\n".join(butler_handoff.asked(self.state, "merged-case").full)
                self.assertEqual("负责人自己收到的长原话" in found, should_expand)

    def test_butler_tracks_share_butler_root_original_folder_only(self) -> None:
        root = butler.butler_topic_id(CHAT)
        track = butler_tracks.track_topic_id(CHAT, 1)
        block = attachments.quoted_or_kept(LONG, lambda: "> 摘录头\n> 摘录尾", (self.state, root, "ask-1"))
        handed = turn_source.make(turn_source.HANDOVER, asserted_by=turn_source.PARTY_OWNER)
        for topic, should_read in ((root, True), (track, True), (TOPIC, False)):
            with self.subTest(topic=topic):
                write_job(self.state, f"ask-{topic[:6]}", user_text="转给管家", prompt_text=block,
                          topic_id=topic, chat_id=CHAT, message_id="ask-1", turn_source=handed)
                found = "\n".join(butler_handoff.asked(self.state, f"ask-{topic[:6]}").full)
                self.assertEqual(MIDDLE in found, should_read)


class ButlerTopicsAndStewardHandoffTest(test_butler_topics.ButlerTopicsCase):
    def setUp(self) -> None:
        super().setUp()
        upsert_job_record(self.ctx.state_dir, "main-job", job_id=7, user_text=LONG, prompt_text=LONG, chat_id=CHAT)

    def _assert_kept_handoff(self, job, topic_id: str) -> Path:
        path = named_original(job.prompt_text)
        expected_dir = (Path(self.ctx.state_dir) / "topics" / topic_id / "incoming_media").resolve()
        self.assertEqual(path.parent, expected_dir)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o400)
        self.assertIn(MIDDLE, path.read_text(encoding="utf-8"))
        self.assertNotIn(MIDDLE, job.prompt_text)
        self.assertIn(FIRST, job.prompt_text)
        self.assertIn(LAST, job.prompt_text)
        self.assertLess(len(job.prompt_text), 2 * attachments.INLINE_CHARS)
        # Card/history display text shows the owner's words, never the local path or Bridge markers.
        self.assertEqual(job.user_text, LONG)
        self.assertNotIn(str(path), job.user_text)
        self.assertNotIn(attachments.KEPT_NAME, job.user_text)
        # Re-reading the handed-on job restores the full original words for subsequent hand-ons.
        self.assertIn(MIDDLE, "\n".join(butler_handoff.asked(self.ctx.state_dir, job.message_id).full))
        return path

    def test_topic_start_send_steer_and_fork_keep_long_owner_words_readonly(self) -> None:
        data = self.start("h1")["data"]
        job = self.job("h1")
        path_start = self._assert_kept_handoff(job, data["topic_id"])
        self.assertTrue(attachments.received_dir(path_start, self.ctx.state_dir))

        # topic_send while running (steer) also writes read-only attachment into the target topic.
        with mock.patch.object(self.app.apps[job.harness_id].steering, "deliver_steer",
                               return_value={"status": "sent"}) as deliver:
            res_steer = self.call("topic_send", "s1", topic=data["label"], text="顺手看下")
        self.assertTrue(res_steer["ok"], res_steer)
        steer_text = deliver.call_args.args[2]
        requeue_prompt = deliver.call_args.kwargs["requeue"]["prompt"]
        self.assertEqual(named_original(steer_text), named_original(requeue_prompt))
        self.assertEqual(named_original(steer_text).parent, path_start.parent)
        self.assertNotIn(MIDDLE, steer_text)
        self.assertIn(MIDDLE, named_original(steer_text).read_text(encoding="utf-8"))

        # topic_send after done (next turn) writes read-only attachment in the same topic.
        self.app.runtime.unregister_reply_job(job)
        upsert_job_record(self.ctx.state_dir, job.message_id, status="done")
        res_next = self.call("topic_send", "n1", topic=data["label"], text="再跑一次")
        self.assertTrue(res_next["ok"], res_next)
        self._assert_kept_handoff(self.job("n1"), data["topic_id"])

        # topic_fork writes read-only attachment into the forked topic's own incoming_media.
        next_job = self.job("n1")
        self.app.runtime.unregister_reply_job(next_job)
        upsert_job_record(self.ctx.state_dir, next_job.message_id, status="done")
        with mock.patch("covey.feishu.message_read.fetch_message_detail", return_value={}), \
                mock.patch("covey.feishu.message_read.message_item", return_value={}):
            res_fork = self.call("topic_fork", "f1", topic=data["label"], title="分叉排查", prompt="接着核对")
        self.assertTrue(res_fork["ok"], res_fork)
        fork_id = res_fork["data"]["topic_id"]
        self.assertNotEqual(fork_id, data["topic_id"])
        self._assert_kept_handoff(self.job("f1"), fork_id)

    def test_steward_brief_remains_isolated_from_original_attachments(self) -> None:
        data = self.start("h-steward")["data"]
        topic_id = data["topic_id"]
        path = named_original(self.job("h-steward").prompt_text)
        self.assertTrue(path.is_file())
        now = time.time()
        target, _ = projects.create(
            self.ctx.state_dir,
            projects.new_record(chat_id=CHAT, name="目标专项", now=now),
        )
        projects.add_member(self.ctx.state_dir, target["id"], topic_id)
        coord, _ = projects.create(
            self.ctx.state_dir,
            projects.new_record(chat_id=CHAT, name="幕僚长", now=now),
        )
        coord["coordinating"] = [target["id"]]
        summary = steward.brief(self.ctx.state_dir, coord)
        self.assertNotIn(MIDDLE, summary)
        self.assertNotIn(str(path), summary)
        self.assertNotIn("original-", summary)

    def test_project_send_keeps_long_owner_words_readonly_and_steward_isolated(self) -> None:
        # 1) Direct lead_prompt compatibility: no keep -> inline whole; with keep -> 0o400 attachment + excerpt.
        owner = butler_handoff.Asked(said=((LONG, 0.0),), full=(LONG,))
        inline_prompt = butler_projects.lead_prompt("账单迁移", "按原话排期", owner)
        self.assertIn(MIDDLE, inline_prompt)
        self.assertNotIn(attachments.KEPT_NAME, inline_prompt)

        kept_prompt = butler_projects.lead_prompt("账单迁移", "按原话排期", owner, keep=(self.ctx.state_dir, TOPIC, "lead-direct"))
        direct_path = named_original(kept_prompt)
        self.assertEqual(stat.S_IMODE(direct_path.stat().st_mode), 0o400)
        self.assertIn(MIDDLE, direct_path.read_text(encoding="utf-8"))
        self.assertNotIn(MIDDLE, kept_prompt)
        self.assertIn(FIRST, kept_prompt)
        self.assertIn(LAST, kept_prompt)

        # 2) End-to-end project_send hands long owner words to lead topic via keep=(state, lead, mid),
        #    without leaking local paths into user_text or steward.brief().
        with mock.patch.dict(os.environ, {"COVEY_PROJECTS": "1"}):
            now = time.time()
            target, _ = projects.create(
                self.ctx.state_dir,
                projects.new_record(chat_id=CHAT, name="账单迁移专项", now=now),
            )
            lead_id = target["lead_topic_id"]
            write_topic(
                self.ctx.state_dir,
                {"topic_id": lead_id},
                topic_id=lead_id,
                chat_id=CHAT,
                harness_id="codex",
                workspace_name="project",
                workdir=str(self.ctx.workdir),
            )
            req = Request("ps1", "project_send", {"pid": target["id"], "text": "按主人新要求调整方案"}, "main-job", 0.0)
            res = butler_projects.project_send(self.env, req)
        self.assertTrue(res["ok"], res)
        from covey.core import butler_opened
        mid = "main-" + butler_opened.request_token(req)
        lead_job = self.app.runtime.jobs.find(0, mid)
        if lead_job is None:
            rec = find_job_record(self.ctx.state_dir, mid)
            self.assertIsNotNone(rec)
            from types import SimpleNamespace
            lead_job = SimpleNamespace(prompt_text=rec["prompt_text"], user_text=rec["user_text"], message_id=mid)
        lead_path = self._assert_kept_handoff(lead_job, lead_id)
        self.assertEqual(lead_path.name, f"original-{mid}.md")

        coord, _ = projects.create(
            self.ctx.state_dir,
            projects.new_record(chat_id=CHAT, name="幕僚长二号", now=now),
        )
        coord["coordinating"] = [target["id"]]
        summary = steward.brief(self.ctx.state_dir, coord)
        self.assertNotIn(MIDDLE, summary)
        self.assertNotIn(str(lead_path), summary)
        self.assertNotIn("original-", summary)


class AgyAndCodexReadonlyAttachmentTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "state"
        self.repo = self.root / "repo"
        self.home = self.root / "home"
        for folder in (self.state, self.repo, self.home / ".gemini" / "config"):
            folder.mkdir(parents=True)

    def _ctx(self, *, workdir=None, skip_permissions=True, options=None, topic_id=TOPIC) -> BridgeContext:
        wd = workdir or self.repo
        topic_dir = self.state / "topics" / topic_id
        return BridgeContext(
            profile=None,
            workspace_name="repo",
            default_workdir=wd,
            workdir=wd,
            state_dir=self.state,
            history_path=topic_dir / "history.jsonl",
            session_path=topic_dir / "session.json",
            sessions_dir=topic_dir / "sessions",
            model="",
            effort="",
            timeout=30,
            backend_cmd=["agy"],
            skip_permissions=skip_permissions,
            options=dict(options or {}),
            topic_id=topic_id,
        )

    def test_agy_mounts_bridge_workspace_only_when_attachments_out_of_reach_without_opening_outside(self) -> None:
        lead_ctx = self._ctx(options={TOOL_LIMIT: LIMIT_LEAD, "mcp_config": {"mcpServers": {"bridge": {"command": "echo"}}}})
        media = agy_home.attachments_out_of_reach(lead_ctx)
        self.assertEqual(media, (self.state / "topics" / TOPIC / "incoming_media").absolute())

        # settings_args NEVER opens allowNonWorkspaceAccess for LEAD or ordinary turns.
        lead_settings = json.loads(agy_bridge.settings_args(lead_ctx)[1])
        self.assertNotIn("allowNonWorkspaceAccess", lead_settings)

        # prompt_runtime_note points the lead to bridge_workspace.workspace_read_file.
        note = agy_bridge.AntigravityBackend().prompt_runtime_note(lead_ctx)
        self.assertIn("bridge_workspace", note)
        self.assertIn("workspace_read_file", note)

        # home_config adds bridge_workspace with --extra-root <media> (no --root) alongside bridge.
        cfg = agy_home.home_config(lead_ctx)
        self.assertIn("bridge", cfg["mcpServers"])
        self.assertIn("bridge_workspace", cfg["mcpServers"])
        ws_args = cfg["mcpServers"]["bridge_workspace"]["args"]
        self.assertNotIn("--root", ws_args)
        self.assertIn("--extra-root", ws_args)
        self.assertIn(str(media), ws_args)

        # Homes.env writes bridge_workspace into the private home's mcp_config.json.
        homes = agy_bridge.Homes(lead_ctx)
        try:
            with mock.patch("covey.backends.agy.bridge.Path.home", return_value=self.home):
                env = homes.env({"HOME": str(self.home), "PATH": os.environ.get("PATH", "")})
            written = json.loads((Path(env["HOME"]) / ".gemini" / "config" / "mcp_config.json").read_text(encoding="utf-8"))
            self.assertIn("bridge_workspace", written["mcpServers"])
            self.assertIn("bridge", written["mcpServers"])
        finally:
            homes.close()

        # Turns that can run commands, or CONSULT (has OUTSIDE), or workdir containing media, do NOT mount bridge_workspace.
        for label, ctx in (
            ("ordinary_skip_perms", self._ctx(skip_permissions=True, options={})),
            ("consult", self._ctx(options={TOOL_LIMIT: CONSULT})),
            ("inside_workdir", self._ctx(workdir=self.root, options={TOOL_LIMIT: LIMIT_LEAD})),
            ("council", self._ctx(options={"council_read_only": True})),
        ):
            with self.subTest(case=label):
                self.assertIsNone(agy_home.attachments_out_of_reach(ctx))
                self.assertEqual(agy_home.workspace_server(ctx), {})
        # READ limit and non-skip_permissions turns DO get bridge_workspace when media is outside workdir.
        for label, ctx in (
            ("read_limit", self._ctx(options={TOOL_LIMIT: LIMIT_READ})),
            ("request_review", self._ctx(skip_permissions=False, options={})),
        ):
            with self.subTest(case=label):
                self.assertEqual(agy_home.attachments_out_of_reach(ctx), media)
                self.assertIn("args", agy_home.workspace_server(ctx))

    def test_workspace_reader_extra_root_only_reads_original_and_enforces_nofollow_boundaries(self) -> None:
        media = self.state / "topics" / TOPIC / "incoming_media"
        path = attachments.keep_words(self.state, TOPIC, "m99", "第一行\n" + MIDDLE + "\n第三行\n")
        outside = self.root / "secret.txt"
        outside.write_text("机密内容", encoding="utf-8")
        link_file = media / "original-sym.md"
        link_file.symlink_to(outside)

        reader = workspace_reader.WorkspaceReader(None, extra_roots=[media])
        self.assertEqual([t["name"] for t in reader.tools()], ["workspace_read_file"])

        # Reading the topic's own read-only original-*.md succeeds with pagination.
        result = reader.call("workspace_read_file", {"path": str(path), "start_line": 2, "limit": 2})
        self.assertIn(MIDDLE, result["content"])
        self.assertEqual(result["total_lines"], 3)

        # Listing directories, relative paths, parent traversal, outside paths, and symlink files are refused.
        with self.assertRaises(ValueError):
            reader.call("workspace_list_directory", {"path": str(media)})
        for bad_path in ("original-m99.md", str(outside), str(media / ".." / ".." / "secret.txt")):
            with self.subTest(bad_path=bad_path), self.assertRaises(ValueError):
                reader.call("workspace_read_file", {"path": bad_path})
        with self.assertRaises(OSError):
            reader.call("workspace_read_file", {"path": str(link_file)})

        # A symlinked incoming_media directory itself is also refused.
        evil_media = self.state / "topics" / ("b" * 32) / "incoming_media"
        evil_media.parent.mkdir(parents=True)
        evil_media.symlink_to(self.root)
        evil_reader = workspace_reader.WorkspaceReader(None, extra_roots=[evil_media])
        with self.assertRaises(ValueError):
            evil_reader.call("workspace_read_file", {"path": str(evil_media / "secret.txt")})

        # MCP JSON-RPC serve() over stdio and CLI entry script with --extra-root only.
        requests = "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                        "params": {"name": "workspace_read_file", "arguments": {"path": str(path)}}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                        "params": {"name": "workspace_read_file", "arguments": {"path": str(link_file)}}}),
        ]) + "\n"
        out = io.StringIO()
        workspace_reader.serve(None, source=io.StringIO(requests), destination=out, extra_roots=[media])
        responses = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual([t["name"] for t in responses[0]["result"]["tools"]], ["workspace_read_file"])
        self.assertFalse(responses[1]["result"]["isError"])
        self.assertIn(MIDDLE, responses[1]["result"]["content"][0]["text"])
        self.assertTrue(responses[2]["result"]["isError"])
        self.assertNotIn(str(outside), responses[2]["result"]["content"][0]["text"])

        proc = subprocess.run(
            [sys.executable, "-B", str(ROOT / "bin" / "covey_workspace_reader.py"), "--extra-root", str(media)],
            input=requests, text=True, capture_output=True, check=True, timeout=10,
        )
        cli_responses = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual(len(cli_responses), 3)
        self.assertFalse(cli_responses[1]["result"]["isError"])
        self.assertTrue(cli_responses[2]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
