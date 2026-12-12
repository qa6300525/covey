"""The checks on a reply that need no model: local file links taken out wherever it is shown (core/text.py local_links,
cards/elements.py md, app/turns/turn_delivery.py), the next turn told when a reply was long to read on a phone
(core/reply_check.py format_reminder, app/turns/runs.py _context_note), and what a reply names looked at against what is
there (core/fact_check.py)."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from support import make_job
from support.git import commit_all, init_git_repo, run_git
from support.world import UnifiedCase
from covey.cards.elements import md
from covey.core import fact_check
from covey.core.jobs import find_job_record, upsert_job_record
from covey.core.reply_check import (READABLE_CHARS, SHAPE_RULE, ReplyShape, format_reminder, reply_shape, shape_record,
                                     shown_shape)
from covey.core.text import local_links
from covey.core.trace import ToolTrace


class LocalLinksTest(unittest.TestCase):
    def test_a_bare_file_address_is_the_files_name_in_code_and_code_or_a_web_address_is_left(self):
        for text, shown in (("报告在 file:///mnt/a/b/REPORT.md 里", "报告在 `REPORT.md` 里"),
                            ("见 <file:///a/b/c.md>。", "见 `c.md`。"),
                            ("FILE:///a/b.txt，看完再说", "`b.txt`，看完再说"),
                            ("[报告](file:///a/REPORT.md) 和 file:///c/d.py", "报告（`REPORT.md`） 和 `d.py`"),
                            ("`file:///x/y.md` 原样", "`file:///x/y.md` 原样"),
                            ("```\nfile:///x/y.md\n```", "```\nfile:///x/y.md\n```"),
                            ("https://example.com/file://y", "https://example.com/file://y")):
            with self.subTest(text=text):
                self.assertEqual(local_links(text), shown)

    def test_every_cards_markdown_element_drops_local_links(self):
        self.assertEqual(md("问题背景见 [笔记](file:///abs/notes.md)")["content"], "问题背景见 笔记（`notes.md`）")
        self.assertEqual(md("普通文字")["content"], "普通文字")


def reminder(text):
    return format_reminder(reply_shape(text))


class FormatReminderTest(unittest.TestCase):
    def test_a_long_reply_or_a_wide_table_is_said_once_and_what_is_folded_or_code_is_not_counted(self):
        self.assertEqual(reminder("结论一句。"), "")
        long = "结论。\n\n" + "这一段说明写得很长。" * 160
        self.assertIn("正文约 1,6", reminder(long))
        self.assertTrue(reminder(long).startswith("[Bridge 提醒]"))
        table = "| a | b | c | d | e |\n|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 |\n"
        self.assertIn("有一张 5 列的表", reminder(table))
        folded = "结论。\n\n<details><summary>明细</summary>\n\n" + "明细" * READABLE_CHARS + "\n\n" + table + "</details>"
        self.assertEqual(reminder(folded), "")
        self.assertEqual(reminder("结论。\n\n```\n" + "x = 1\n" * 2000 + "```"), "")

    def test_a_long_reply_and_a_wide_table_each_say_what_they_are_in_plain_words(self):
        long, wide = reminder("这一段说明写得很长。" * 160), reminder("| a | b | c | d | e | f |\n|---|---|---|---|---|---|\n| 1 | 2 | 3 | 4 | 5 | 6 |\n")
        self.assertIn("超过 1,500 字", long)
        self.assertIn("正文只留结论和依据", long)
        self.assertNotIn("表", long)
        self.assertIn("有一张 6 列的表", wide)
        self.assertIn("表最多 4 列", wide)
        self.assertNotIn("字（", wide)
        both = format_reminder(ReplyShape(1600, 6))
        self.assertIn("超过 1,500 字，还有一张 6 列的表", both)
        for said in (long, wide, both):
            self.assertNotIn("读着累", said)
            self.assertNotIn("手机上读", said)

    def test_the_shape_is_the_one_shown_kept_at_delivery_else_the_polished_reply_else_the_final_text(self):
        raw = "这一段说明写得很长。" * 160
        self.assertEqual(shown_shape({"final_text": raw}), reply_shape(raw))
        record = {"final_text": raw, "polished_reply": True, "polished_final_text": "结论一句。"}
        self.assertEqual(shown_shape(record), reply_shape("结论一句。"))
        self.assertEqual(shown_shape({**record, "polished_reply": False}), reply_shape(raw))  # Not this turn's.
        kept = {**record, "shown_shape": shape_record(raw)}
        self.assertEqual(shown_shape(kept), reply_shape(raw))
        older = {**record, "shown_shape": {"chars": 9999, "cols": 9, "rule": SHAPE_RULE + 1}}
        self.assertEqual(shown_shape(older), reply_shape("结论一句。"))  # Another rule's figures: measured again.


class NextTurnTest(UnifiedCase):
    """The turn after a long reply is told so in its message, once, for an ordinary topic's resumed turn."""

    def note(self, final_text, status="done", **fields):
        runs = self.app.apps["claude"].runs
        upsert_job_record(self.ctx.state_dir, "om_prev", job_id=1, topic_id=self.ctx.topic_id, chat_id="oc_1",
                          status=status, final_text=final_text, created_at=time.time() - 60, **fields)
        job = make_job(job_id=2, chat_id="oc_1", message_id="om_next", topic_id=self.ctx.topic_id,
                       checkpoint_path=str(self.ctx.state_dir / "cp-next.json"))
        records = [find_job_record(self.ctx.state_dir, "om_prev")]
        with mock.patch.object(runs.harness, "earlier_turns", return_value=iter(records)):
            return runs._context_note(self.ctx, job, "sid-1")

    def test_the_turn_after_a_long_reply_is_told_and_after_a_short_or_a_failed_one_it_is_not(self):
        self.assertIn("[Bridge 提醒] 上一条回复正文约", self.note("结论。\n\n" + "很长的说明。" * 300))
        self.assertEqual(self.note("短回复"), "")
        self.assertEqual(self.note("很长的说明。" * 300, status="failed"), "")

    def test_the_turn_after_a_long_draft_whose_polished_reply_went_out_short_is_not_told(self):
        raw = "很长的说明。" * 300
        self.assertEqual(self.note(raw, polished_reply=True, polished_final_text="结论一句。"), "")
        self.assertEqual(self.note(raw, shown_shape=shape_record("结论一句。")), "")
        self.assertIn("正文约", self.note("短回复", shown_shape=shape_record(raw)))


class FactCheckTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "pkg" / "core").mkdir(parents=True)
        (self.root / "pkg" / "core" / "real.py").write_text("x = 1\n")
        init_git_repo(self.root)
        commit_all(self.root)
        self.head = run_git(self.root, "rev-parse", "--short=9", "HEAD").strip()

    def test_files_commits_and_tests_the_reply_names_are_looked_at_without_a_model(self):
        reply = (f"改了 core/real.py:3 和 core/gone.py，提交 {self.head} 和 0bad0bad1 已推，全量 120 例通过。"
                 "详情见 https://example.com/a/b.py")
        found = fact_check.check(reply, workdir=str(self.root))
        self.assertEqual(found["files"], {"named": 2, "unfound": ["core/gone.py"]})
        self.assertEqual(found["commits"], {"named": 2, "unknown": ["0bad0bad1"]})
        self.assertEqual(found["tests"], {"claimed": True, "ran": False})
        self.assertTrue(fact_check.doubtful(found))
        self.assertLess(found["ms"], 2000)

    def test_what_the_turn_did_backs_the_reply(self):
        trace = ToolTrace()
        now = time.time()
        trace.accept("tool", {"id": "s1", "name": "bash", "detail": "python3 -B -m pytest tests -q", "status": "completed",
                              "started_at": now})
        trace.accept("tool", {"id": "s2", "name": "edit", "detail": str(self.root / "pkg" / "core" / "moved.py"),
                              "status": "completed", "started_at": now})
        found = fact_check.check("改了 core/moved.py，测试全部通过。", trace=trace, workdir=str(self.root))
        self.assertEqual(found["files"]["unfound"], [])
        self.assertEqual(found["tests"], {"claimed": True, "ran": True})
        self.assertFalse(fact_check.doubtful(found))

    def test_a_reply_naming_nothing_is_not_kept_and_a_devices_files_are_not_looked_for_here(self):
        self.assertEqual(fact_check.check("好的，我想想。"), {})
        found = fact_check.check("改了 core/gone.py", workdir=str(self.root), device=True)
        self.assertEqual(found["files"], {"named": 0, "unfound": []})

    def test_the_finding_goes_on_the_jobs_record(self):
        state = self.root / "state"
        state.mkdir()
        ctx = mock.Mock(state_dir=state, workdir=str(self.root), device="", topic_id="t1")
        job = make_job(job_id=5, message_id="om_fc", topic_id="t1")
        job.tool_trace = ToolTrace()
        upsert_job_record(state, "om_fc", job_id=5, topic_id="t1")
        logs = []
        with mock.patch.object(fact_check, "read_topic", return_value={}):
            fact_check.settle(ctx, job, "改了 core/gone.py", logs.append)
        self.assertEqual(find_job_record(state, "om_fc")[fact_check.FIELD]["files"]["unfound"], ["core/gone.py"])
        self.assertTrue(any(line.startswith("fact check job=#5") for line in logs), logs)
        with mock.patch.object(fact_check, "read_topic", return_value={"proxy": True}):
            fact_check.settle(ctx, make_job(job_id=6, message_id="om_px"), "改了 core/gone.py", logs.append)
        self.assertIsNone(find_job_record(state, "om_px"))


if __name__ == "__main__":
    unittest.main()
