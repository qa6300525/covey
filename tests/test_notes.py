"""Behavior unit tests for covey/core/notes.py (local Markdown note storage, optimistic lock, meta cache, escaping)."""
from __future__ import annotations

import dataclasses
import tempfile
import unittest
from pathlib import Path

from covey.core import notes

TOPIC_A = "a" * 32
PROJECT_A = "proj0001"


class NotesStorageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "state"
        self.state.mkdir(parents=True)
        notes.clear_meta_cache()
        self.addCleanup(notes.clear_meta_cache)

    def test_note_path_validates_scope_and_rejects_traversal(self) -> None:
        self.assertEqual(
            notes.note_path(self.state, "topic", TOPIC_A),
            self.state / "topics" / TOPIC_A / "note.md",
        )
        self.assertEqual(
            notes.note_path(self.state, "project", PROJECT_A),
            self.state / "projects" / PROJECT_A / "note.md",
        )
        for bad_scope, bad_key in (
            ("other", TOPIC_A),
            ("topic", "../escape"),
            ("topic", "short"),
            ("topic", "Z" * 32),
            ("project", "../etc"),
            ("project", "ab"),
        ):
            with self.assertRaises(ValueError, msg=f"{bad_scope}:{bad_key}"):
                notes.note_path(self.state, bad_scope, bad_key)

    def test_frontmatter_roundtrip_is_lossless_and_handles_plain_markdown(self) -> None:
        body = "---\n# 第一节：结论\n\n- 要点 1：保留引文\n- 要点 2：保留末尾换行\n"
        saved, backup = notes.write_note(
            self.state,
            "topic",
            TOPIC_A,
            body,
            base_rev="",
            last_sent_at=1700000100,
            now=1700000200,
        )
        self.assertIsNone(backup)
        self.assertTrue(saved.exists)
        self.assertEqual(saved.rev, notes.content_rev(body))
        self.assertEqual(saved.updated_at, 1700000200)
        self.assertEqual(saved.last_sent_at, 1700000100)

        feishu = notes.NoteFeishuMeta(
            doc_token="doxcn12345678",
            doc_url="https://example.feishu.cn/docx/doxcn12345678",
            doc_type="docx",
            doc_title='标题含 "引号" 和: 冒号',
            last_revision_id=7,
            synced_at=1700000300,
            synced_cursor_line=2,
            last_local_sha256=saved.rev,
        )
        notes.update_feishu_meta(self.state, "topic", TOPIC_A, feishu, now=1700000300)

        reloaded = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertEqual(reloaded.markdown, body)
        self.assertEqual(reloaded.rev, saved.rev)
        self.assertEqual(reloaded.last_sent_at, 1700000100)
        self.assertIsNotNone(reloaded.feishu)
        assert reloaded.feishu is not None
        self.assertEqual(reloaded.feishu.doc_title, '标题含 "引号" 和: 冒号')
        self.assertEqual(reloaded.feishu.last_revision_id, 7)
        self.assertEqual(reloaded.feishu.synced_cursor_line, 2)

        # Plain hand-edited Markdown file without YAML frontmatter still reads cleanly.
        plain_path = notes.note_path(self.state, "project", PROJECT_A)
        plain_path.parent.mkdir(parents=True, exist_ok=True)
        plain_path.write_text("---\n手写内容，不含 frontmatter\n", encoding="utf-8")
        plain = notes.read_note(self.state, "project", PROJECT_A)
        self.assertTrue(plain.exists)
        self.assertEqual(plain.markdown, "---\n手写内容，不含 frontmatter\n")

    def test_optimistic_lock_conflict_and_force_overwrite_creates_bounded_backups(self) -> None:
        first, _ = notes.write_note(self.state, "topic", TOPIC_A, "第一版内容", base_rev="", now=1700000001)
        second, _ = notes.write_note(self.state, "topic", TOPIC_A, "第二版内容", base_rev=first.rev, now=1700000002)

        # Stale base_rev fails without modifying disk.
        with self.assertRaises(notes.NoteConflict) as ctx:
            notes.write_note(self.state, "topic", TOPIC_A, "陈旧覆盖", base_rev=first.rev, now=1700000003)
        self.assertEqual(ctx.exception.current.rev, second.rev)
        self.assertEqual(ctx.exception.current.markdown, "第二版内容")
        self.assertEqual(notes.read_note(self.state, "topic", TOPIC_A).markdown, "第二版内容")

        # force=True writes backup snapshot note.bak.<ts>.md before replacing.
        forced, backup = notes.write_note(
            self.state,
            "topic",
            TOPIC_A,
            "强制覆盖版",
            base_rev=first.rev,
            force=True,
            now=1700000010,
        )
        self.assertEqual(forced.markdown, "强制覆盖版")
        self.assertIsNotNone(backup)
        assert backup is not None
        self.assertTrue(backup.name.startswith("note.bak.1700000010"))
        self.assertIn("第二版内容", backup.read_text(encoding="utf-8"))

        # Ensure backup count stays bounded by BACKUP_KEEP.
        for idx in range(notes.BACKUP_KEEP + 5):
            notes.backup_note(self.state, "topic", TOPIC_A, now=1700000100 + idx)
        backups = list(notes.note_path(self.state, "topic", TOPIC_A).parent.glob("note.bak.*.md"))
        self.assertLessEqual(len(backups), notes.BACKUP_KEEP)

        # Oversized body is rejected cleanly.
        with self.assertRaises(ValueError):
            notes.write_note(self.state, "topic", TOPIC_A, "a" * (notes.MAX_BYTES + 1), force=True)

    def test_note_meta_omits_empty_caches_by_stamp_and_counts_pending_append(self) -> None:
        self.assertIsNone(notes.note_meta(self.state, "topic", TOPIC_A))

        # Empty body without Feishu link is omitted from note_meta.
        notes.write_note(self.state, "topic", TOPIC_A, "   \n", base_rev="", now=1700000001)
        self.assertIsNone(notes.note_meta(self.state, "topic", TOPIC_A))

        # Non-empty body with archive divider counts total and unsent items.
        md = (
            "<!-- anchor: seq=1 sent=true -->\n> 旧摘录\n\n"
            "--- 上次汇总已发给 T1 · 10:00（1 条）---\n\n"
            "- 新问题一\n- 新问题二\n"
        )
        saved, _ = notes.write_note(self.state, "topic", TOPIC_A, md, force=True, now=1700000050)
        meta = notes.note_meta(self.state, "topic", TOPIC_A)
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertEqual(meta["rev"], saved.rev)
        self.assertEqual(meta["item_count"], 3)
        self.assertEqual(meta["unsent_count"], 2)
        self.assertNotIn("feishu", meta)

        # Linking a Feishu doc at line 3 yields pending_append = 2 for the two trailing items.
        notes.update_feishu_meta(
            self.state,
            "topic",
            TOPIC_A,
            notes.NoteFeishuMeta(
                doc_token="doxcn99998888",
                doc_url="https://example.feishu.cn/docx/doxcn99998888",
                doc_type="wiki",
                doc_title="精读笔记",
                last_revision_id=4,
                synced_at=1700000060,
                synced_cursor_line=4,
            ),
            now=1700000060,
        )
        meta2 = notes.note_meta(self.state, "topic", TOPIC_A)
        assert meta2 is not None
        self.assertEqual(meta2["feishu"]["doc_type"], "wiki")
        self.assertEqual(meta2["feishu"]["pending_append"], 2)

        # Mutating returned dict does not poison the cache.
        meta2["item_count"] = 999
        self.assertEqual(notes.note_meta(self.state, "topic", TOPIC_A)["item_count"], 3)

    def test_extract_unsent_delta_advances_cursor(self) -> None:
        md = "第一行\n第二行\n第三行\n第四行"
        full_delta, cur = notes.extract_unsent_delta(md, 0)
        self.assertEqual(full_delta, md)
        self.assertEqual(cur, 4)

        tail, cur2 = notes.extract_unsent_delta(md, 2)
        self.assertEqual(tail, "第三行\n第四行")
        self.assertEqual(cur2, 4)

        empty, cur3 = notes.extract_unsent_delta(md, 4)
        self.assertEqual(empty, "")
        self.assertEqual(cur3, 4)

    def test_escape_feishu_markdown_protects_code_blocks_and_inline_code(self) -> None:
        raw = (
            "正文里有 <topic_id> 和 </tag> 还有 <div class=\"x\">，以及已有 \\<kept>。\n"
            "比较表达式 a < b and c > d 不动，链接 <https://example.feishu.cn/docx/abc12345> 也不动。\n"
            "<!-- anchor: seq=3 sent=false -->\n"
            "行内代码 `<raw_tag>` 与双反引号 ``<keep_me>`` 保持原样，但后面 <outside> 要转义。\n"
            "```xml\n"
            "<callout><topic_id>inside fence</topic_id></callout>\n"
            "```\n"
            "~~~html\n"
            "<section>tilde fence</section>\n"
            "~~~\n"
            "围栏外的 <after_fence> 需要转义。\n"
        )
        escaped = notes.escape_feishu_markdown(raw)
        self.assertIn("\\<topic_id>", escaped)
        self.assertIn("\\</tag>", escaped)
        self.assertIn('\\<div class="x">', escaped)
        self.assertIn("\\<kept>", escaped)
        self.assertNotIn("\\\\<kept>", escaped)
        self.assertIn("a < b and c > d", escaped)
        self.assertIn("<https://example.feishu.cn/docx/abc12345>", escaped)
        self.assertIn("<!-- anchor: seq=3 sent=false -->", escaped)
        self.assertIn("`<raw_tag>`", escaped)
        self.assertIn("``<keep_me>``", escaped)
        self.assertIn("\\<outside>", escaped)
        self.assertIn("<callout><topic_id>inside fence</topic_id></callout>", escaped)
        self.assertIn("<section>tilde fence</section>", escaped)
        self.assertIn("\\<after_fence>", escaped)

    def test_plain_horizontal_rules_are_not_archive_dividers(self) -> None:
        md = "- 第一条\n\n---\n\n- 第二条\n\n***\n\n- 第三条\n"
        self.assertEqual(notes.count_items(md), 5)  # 3 list items + 2 horizontal rules (not archive dividers)
        self.assertEqual(notes.count_unsent(md), 5)

        archived = "- 旧条目\n\n<!-- archive: sent_at=1700000000 -->\n\n- 新条目\n"
        self.assertEqual(notes.count_items(archived), 2)
        self.assertEqual(notes.count_unsent(archived), 1)

    def test_feishu_delta_tracks_item_fingerprints_and_detects_prefix_divergence(self) -> None:
        base = "\n".join(f"- 旧条目{i}" for i in range(5))
        doc, _ = notes.write_note(self.state, "topic", TOPIC_A, base, base_rev="", now=1700000001)
        items_snap, prefix_snap, line_snap = notes.feishu_sync_snapshot(base)
        notes.update_feishu_meta(
            self.state,
            "topic",
            TOPIC_A,
            notes.NoteFeishuMeta(
                doc_token="doxcnTrack001",
                doc_url="https://example.feishu.cn/docx/doxcnTrack001",
                last_revision_id=1,
                synced_at=1700000002,
                synced_cursor_line=line_snap,
                last_local_sha256=doc.rev,
                synced_items=items_snap,
                synced_prefix_sha256=prefix_snap,
            ),
            now=1700000002,
        )

        # Normal append at tail produces exact delta and is not diverged.
        cur = notes.read_note(self.state, "topic", TOPIC_A)
        notes.write_note(self.state, "topic", TOPIC_A, base + "\n- 新增条目A\n- 新增条目B", base_rev=cur.rev)
        appended = notes.read_note(self.state, "topic", TOPIC_A)
        delta_ok = notes.compute_feishu_delta(appended.markdown, appended.feishu)
        self.assertFalse(delta_ok.diverged)
        self.assertEqual(delta_ok.pending_count, 2)
        self.assertEqual(delta_ok.delta, "- 新增条目A\n\n- 新增条目B")  # Entries go to Feishu a blank line apart.
        self.assertEqual(appended.to_meta()["feishu"]["pending_append"], 2)
        self.assertNotIn("diverged", appended.to_meta()["feishu"])

        # Rewriting/deleting synced lines marks diverged instead of silently dropping new entries.
        notes.write_note(self.state, "topic", TOPIC_A, "- 全新重写A\n- 全新重写B", base_rev=appended.rev)
        rewritten = notes.read_note(self.state, "topic", TOPIC_A)
        delta_rw = notes.compute_feishu_delta(rewritten.markdown, rewritten.feishu)
        self.assertTrue(delta_rw.diverged)
        self.assertEqual(delta_rw.delta, "")
        self.assertTrue(rewritten.to_meta()["feishu"].get("diverged"))

        # Inserting above the synced prefix marks diverged instead of re-sending the last synced line.
        notes.write_note(self.state, "topic", TOPIC_A, "- 插在最前面\n" + base, base_rev=rewritten.rev)
        inserted = notes.read_note(self.state, "topic", TOPIC_A)
        delta_ins = notes.compute_feishu_delta(inserted.markdown, inserted.feishu)
        self.assertTrue(delta_ins.diverged)
        self.assertEqual(delta_ins.delta, "")
        self.assertTrue(inserted.to_meta()["feishu"].get("diverged"))

    def test_idempotent_save_non_utf8_recovery_backup_pruning_and_frontmatter_hardening(self) -> None:
        # 1. Saving identical markdown with a stale base_rev succeeds idempotently (no false conflict).
        v1, _ = notes.write_note(self.state, "topic", TOPIC_A, "- 内容一", base_rev="", now=1700000001)
        v2, _ = notes.write_note(self.state, "topic", TOPIC_A, "- 内容二", base_rev=v1.rev, now=1700000002)
        same, backup = notes.write_note(self.state, "topic", TOPIC_A, "- 内容二", base_rev=v1.rev, now=1700000003)
        self.assertEqual(same.rev, v2.rev)
        self.assertIsNone(backup)

        # 2. Frontmatter survives U+2028 in doc_title and hand-edited YAML list fields.
        notes.update_feishu_meta(
            self.state,
            "topic",
            TOPIC_A,
            notes.NoteFeishuMeta(
                doc_token="doxcnHard001",
                doc_url="https://example.feishu.cn/docx/doxcnHard001",
                doc_title="标题\u2028第二行",
            ),
            now=1700000004,
        )
        reloaded = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertIsNotNone(reloaded.feishu)
        assert reloaded.feishu is not None
        self.assertEqual(reloaded.feishu.doc_title, "标题\u2028第二行")

        path = notes.note_path(self.state, "topic", TOPIC_A)
        raw = path.read_text(encoding="utf-8")
        path.write_text(raw.replace("unsent_count:", "tags:\n  - 精读\nunsent_count:", 1), encoding="utf-8")
        with_list = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertIsNotNone(with_list.feishu)
        self.assertEqual(with_list.markdown, "- 内容二")

        # 3. Same-second backup pruning drops oldest and retains newest BACKUP_KEEP files.
        for _ in range(notes.BACKUP_KEEP + 3):
            notes._write_backup_unlocked(path, now=1_700_000_000)
        names = [p.name for p in sorted(path.parent.glob("note.bak.*.md"), key=notes._backup_sort_key)]
        self.assertEqual(len(names), notes.BACKUP_KEEP)
        self.assertNotIn("note.bak.1700000000.md", names)
        self.assertIn(f"note.bak.1700000000-{notes.BACKUP_KEEP + 2}.md", names)

        # 4. backup_remote_doc persists remote Feishu snapshot locally.
        remote_bak = notes.backup_remote_doc(
            self.state,
            "topic",
            TOPIC_A,
            doc_token="doxcnHard001",
            revision_id=8,
            content="<document><paragraph>远端原文</paragraph></document>",
            comment_count=2,
            rich_blocks=("callout",),
            now=1_700_000_500,
        )
        self.assertTrue(remote_bak.exists())
        text = remote_bak.read_text(encoding="utf-8")
        self.assertIn("远端原文", text)
        self.assertIn("revision_id: 8", text)

        # 5. Non-UTF-8 file does not crash read_note / note_meta and can be repaired via force=True with raw backup.
        raw_gbk = b"---\nscope: topic\n---\n- \xc4\xe3\xba\xc3 GBK\n"
        path.write_bytes(raw_gbk)
        notes.clear_meta_cache()
        meta = notes.note_meta(self.state, "topic", TOPIC_A)
        self.assertIsNotNone(meta)
        assert meta is not None
        self.assertTrue(meta.get("encoding_error"))
        corrupt = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertTrue(corrupt.decode_error)
        repaired, raw_backup = notes.write_note(self.state, "topic", TOPIC_A, "- 修复后的 UTF-8 笔记", force=True, now=1_700_000_600)
        self.assertFalse(repaired.decode_error)
        self.assertEqual(repaired.markdown, "- 修复后的 UTF-8 笔记")
        self.assertIsNotNone(raw_backup)
        assert raw_backup is not None
        self.assertEqual(raw_backup.read_bytes(), raw_gbk)


    def test_feishu_append_keeps_entries_apart_and_archive_dividers_only_at_line_start(self) -> None:
        """An excerpt followed by a remark, and two paragraphs, stay separate blocks in what is appended to Feishu; the words
        上次汇总已发给 inside an entry do not make it an archive divider (the page only takes them at the start of a line)."""
        base = "- 已同步条目"
        notes.write_note(self.state, "topic", TOPIC_A, base, base_rev="", now=1700000001)
        items_snap, prefix_snap, line_snap = notes.feishu_sync_snapshot(base)
        notes.update_feishu_meta(
            self.state, "topic", TOPIC_A,
            notes.NoteFeishuMeta(doc_token="doxcnJoin001", doc_url="https://example.feishu.cn/docx/doxcnJoin001",
                                 synced_cursor_line=line_snap, synced_items=items_snap, synced_prefix_sha256=prefix_snap),
            now=1700000002,
        )
        cur = notes.read_note(self.state, "topic", TOPIC_A)
        tail = "<!-- anchor: seq=3 sent=false -->\n> 摘录一行\n\n这是批注第一段\n\n这是批注第二段"
        notes.write_note(self.state, "topic", TOPIC_A, base + "\n\n" + tail, base_rev=cur.rev, now=1700000003)
        after = notes.read_note(self.state, "topic", TOPIC_A)
        delta = notes.compute_feishu_delta(after.markdown, after.feishu)
        self.assertFalse(delta.diverged)
        self.assertEqual(delta.pending_count, 3)
        self.assertEqual(delta.delta, tail)

        quoting = "- 第一条\n\n我记一下：上次汇总已发给张三的那版有错\n"
        self.assertEqual(notes.count_items(quoting), 2)
        self.assertEqual(notes.count_unsent(quoting), 2)
        self.assertEqual(len(notes.split_note_items(quoting)), 2)
        divider = "- 第一条\n\n--- 上次汇总已发给 T1 · 10:00（1 条） ---\n\n- 第二条\n"
        self.assertEqual(notes.count_items(divider), 2)
        self.assertEqual(notes.count_unsent(divider), 1)

    def test_plain_save_over_a_non_utf8_note_is_refused_and_keeps_its_bytes(self) -> None:
        """Only the forced repair (which backs the raw bytes up first) may replace a note.md that is not UTF-8: a plain save,
        with no base_rev or with the one the page was shown, is refused and the file keeps its bytes."""
        path = notes.note_path(self.state, "topic", TOPIC_A)
        path.parent.mkdir(parents=True, exist_ok=True)
        raw_gbk = b"---\nscope: topic\n---\n- \xc4\xe3\xba\xc3 GBK\n"
        path.write_bytes(raw_gbk)
        corrupt = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertTrue(corrupt.decode_error)
        for base_rev in (None, corrupt.rev):
            with self.subTest(base_rev=base_rev):
                with self.assertRaises(notes.NoteConflict) as caught:
                    notes.write_note(self.state, "topic", TOPIC_A, "- 新内容", base_rev=base_rev, now=1_700_000_700)
                self.assertTrue(caught.exception.current.decode_error)
                self.assertEqual(path.read_bytes(), raw_gbk)
                self.assertEqual(list(path.parent.glob("note.bak.*")), [])
        repaired, backup = notes.write_note(self.state, "topic", TOPIC_A, "- 新内容", force=True, now=1_700_000_800)
        self.assertEqual(repaired.markdown, "- 新内容")
        self.assertIsNotNone(backup)

    def test_feishu_binding_over_a_non_utf8_note_is_refused_and_keeps_its_bytes(self) -> None:
        """Binding or creating a Feishu doc rewrites the frontmatter: over a note.md that is not UTF-8 it would replace the body
        it could not read with an empty one, so it is refused and the file keeps its bytes."""
        path = notes.note_path(self.state, "topic", TOPIC_A)
        path.parent.mkdir(parents=True, exist_ok=True)
        raw_gbk = b"---\nscope: topic\n---\n- \xc4\xe3\xba\xc3 GBK\n"
        path.write_bytes(raw_gbk)
        meta = notes.NoteFeishuMeta(
            doc_token="doxcnFake0001",
            doc_url="https://example.feishu.cn/docx/doxcnFake0001",
            doc_type="docx",
            doc_title="精读笔记",
            synced_at=1_700_000_900,
        )
        with self.assertRaises(notes.NoteConflict) as caught:
            notes.update_feishu_meta(self.state, "topic", TOPIC_A, meta, now=1_700_000_900)
        self.assertTrue(caught.exception.current.decode_error)
        self.assertEqual(path.read_bytes(), raw_gbk)
        self.assertEqual(list(path.parent.glob("note.bak.*")), [])

    def test_clear_feishu_meta_drops_only_the_binding_guards_the_token_and_repeats_quietly(self) -> None:
        """Unbinding a Feishu doc (doc_unbind) takes the ``feishu`` block out of the frontmatter and nothing else: an old note's
        body and its own keys stay for 一键迁入, and the doc in Feishu is not this module's to touch."""
        path = notes.note_path(self.state, "project", PROJECT_A)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("- 旧笔记第一条\n- 旧笔记第二条\n", encoding="utf-8")  # A note from before frontmatter, plain Markdown.
        meta = notes.NoteFeishuMeta(doc_token="doxcnBound01", doc_url="https://example.feishu.cn/docx/doxcnBound01",
                                    doc_title="专项总记", last_revision_id=7, synced_at=1_700_000_100)
        bound = notes.update_feishu_meta(self.state, "project", PROJECT_A, meta, now=1_700_000_100)
        self.assertEqual(bound.feishu.doc_token, "doxcnBound01")

        with self.assertRaises(ValueError) as caught:
            notes.clear_feishu_meta(self.state, "project", PROJECT_A, expected_doc_token="doxcnOther99", now=1_700_000_200)
        self.assertIn("换", str(caught.exception))
        self.assertEqual(notes.read_note(self.state, "project", PROJECT_A).feishu.doc_token, "doxcnBound01")

        cleared, removed = notes.clear_feishu_meta(self.state, "project", PROJECT_A, expected_doc_token="doxcnBound01",
                                                   now=1_700_000_300)
        self.assertEqual(removed, bound.feishu)
        self.assertIsNone(cleared.feishu)
        self.assertEqual(cleared.markdown, "- 旧笔记第一条\n- 旧笔记第二条\n")
        self.assertEqual(cleared.updated_at, 1_700_000_300)
        again = notes.read_note(self.state, "project", PROJECT_A)
        self.assertIsNone(again.feishu)
        self.assertEqual((again.markdown, again.rev), (cleared.markdown, bound.rev))
        self.assertNotIn("doxcnBound01", path.read_text(encoding="utf-8"))
        self.assertNotIn("feishu", notes.note_meta(self.state, "project", PROJECT_A))

        before = path.read_bytes()
        same, none = notes.clear_feishu_meta(self.state, "project", PROJECT_A)  # Nothing bound: nothing written.
        self.assertIsNone(none)
        self.assertEqual((same.markdown, path.read_bytes()), (cleared.markdown, before))
        absent, nothing = notes.clear_feishu_meta(self.state, "topic", TOPIC_A)
        self.assertEqual((absent.exists, nothing), (False, None))
        self.assertFalse(notes.note_path(self.state, "topic", TOPIC_A).exists())

    def test_refresh_feishu_title_changes_only_the_title_of_the_doc_still_bound(self) -> None:
        """A doc renamed in Feishu: its new title replaces ``doc_title`` and nothing else (body, updated_at, sync cursor and
        the note's own frontmatter keys stay). An empty or unchanged title, another doc bound by now, no binding and a
        note.md that is not UTF-8 write nothing."""
        path = notes.note_path(self.state, "topic", TOPIC_A)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("---\nscope: topic\ncustom_key: 留着\n---\n- 第一条\n- 第二条\n", encoding="utf-8")
        meta = notes.NoteFeishuMeta(doc_token="doxcnBound01", doc_url="https://example.feishu.cn/docx/doxcnBound01",
                                    doc_title="旧名", last_revision_id=7, synced_at=1_700_000_100, synced_cursor_line=1)
        bound = notes.update_feishu_meta(self.state, "topic", TOPIC_A, meta, now=1_700_000_100)
        self.assertEqual(notes.note_meta(self.state, "topic", TOPIC_A)["feishu"]["doc_title"], "旧名")  # Cached now.

        fresh = notes.refresh_feishu_title(self.state, "topic", TOPIC_A, expected_doc_token="doxcnBound01",
                                           title="  飞书里的新名字 ")
        self.assertEqual(fresh, dataclasses.replace(bound.feishu, doc_title="飞书里的新名字"))
        again = notes.read_note(self.state, "topic", TOPIC_A)
        self.assertEqual(again.feishu, fresh)
        self.assertEqual((again.markdown, again.rev, again.updated_at), (bound.markdown, bound.rev, bound.updated_at))
        self.assertEqual(again.extra_frontmatter, bound.extra_frontmatter)
        self.assertIn("custom_key: 留着", path.read_text(encoding="utf-8"))
        self.assertEqual(notes.note_meta(self.state, "topic", TOPIC_A)["feishu"]["doc_title"], "飞书里的新名字")

        before = path.read_bytes()
        for title, token in (("飞书里的新名字", "doxcnBound01"), ("  ", "doxcnBound01"), ("别的文档的名字", "doxcnOther99")):
            with self.subTest(title=title, token=token):
                self.assertIsNone(notes.refresh_feishu_title(self.state, "topic", TOPIC_A, expected_doc_token=token,
                                                             title=title))
                self.assertEqual(path.read_bytes(), before)

        self.assertIsNone(notes.refresh_feishu_title(self.state, "project", PROJECT_A, expected_doc_token="doxcnBound01",
                                                     title="没绑过"))
        self.assertFalse(notes.note_path(self.state, "project", PROJECT_A).exists())
        raw_gbk = b"---\nscope: topic\n---\n- \xc4\xe3\xba\xc3 GBK\n"
        path.write_bytes(raw_gbk)
        self.assertIsNone(notes.refresh_feishu_title(self.state, "topic", TOPIC_A, expected_doc_token="doxcnBound01",
                                                     title="编码坏了也不写"))
        self.assertEqual(path.read_bytes(), raw_gbk)


if __name__ == "__main__":
    unittest.main()
