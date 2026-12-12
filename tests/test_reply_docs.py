"""全文文档 (app/turns/reply_docs.py, 长回答 on the 设置 page): at its default every card as it was; at 转成云文档, a long
reply's card keeps its conclusion and what it asks, and one line opens the whole reply in a cloud document made once."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import dataclasses

from covey.app.turns import reply_docs
from covey.core import butler_settings
from covey.core.groups import save_group
from covey.core.state import read_object, write_json
from covey.core.trace import STAGE_HEADING



def choose(state, mode):
    """长回答 set to ``mode`` (core/butler_settings.py REPLY_DOCS) as the 设置 card saves it."""
    write_json(butler_settings.path(state), butler_settings.to_json(dataclasses.replace(butler_settings.Settings(), reply_doc=mode)))
TABLE = "| 做法 | 指标 | 耗时 | P99 | 时长 | 风险 |\n| --- | --- | --- | --- | --- | --- |\n| A | 无 | — | 4.8 s | 100% | 排队 |"
LONG = ("## 结论\n推荐按 QPS 和排队时长双指标扩缩容。\n\n## 对比\n" + TABLE + "\n\n## 细节\n" + "压测记录与分析。" * 500
        + "\n\n## 待你确认\n- 最小副本数：2 还是 4")


class ThresholdTest(unittest.TestCase):
    def test_whole_on_the_card_unless_the_setting_says_documents(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            self.assertEqual(reply_docs.threshold(state), 0)  # No settings file: the default.
            choose(state, "card")
            self.assertEqual(reply_docs.threshold(state), 0)
            choose(state, "doc")
            self.assertEqual(reply_docs.threshold(state), reply_docs.CHARS)
            write_json(butler_settings.path(state), {"reply_doc": "everything"})
            self.assertEqual(reply_docs.threshold(state), 0)  # Unknown: the default.


class LongTest(unittest.TestCase):
    def test_a_reply_over_the_characters_or_with_wide_or_many_tables(self):
        self.assertFalse(reply_docs.long(LONG, 0))
        self.assertTrue(reply_docs.long(LONG, 3000))
        self.assertFalse(reply_docs.long("短回答。" * 100, 3000))
        wide = "说明。" * 300 + "\n\n" + TABLE
        self.assertEqual(reply_docs.tables(wide), [6])
        self.assertTrue(reply_docs.long(wide, 3000))
        self.assertFalse(reply_docs.long("说明。\n\n" + TABLE, 3000))  # Short: stays on its card, tables and all.

    def test_a_table_in_code_is_no_table(self):
        self.assertEqual(reply_docs.tables("```\n" + TABLE + "\n```"), [])


class BriefTest(unittest.TestCase):
    def test_the_conclusion_and_what_asks_the_owner(self):
        brief = reply_docs.brief(LONG)
        self.assertIn("推荐按 QPS", brief)
        self.assertIn("## 待你确认\n- 最小副本数", brief)
        self.assertNotIn("压测记录", brief)
        self.assertNotIn("| 做法", brief)

    def test_an_opening_of_a_few_words_takes_the_next_part_in(self):
        brief = reply_docs.brief("结论：\n\n## 推荐\n按 C 做。\n\n## 细节\n很多。")
        self.assertIn("按 C 做", brief)
        self.assertNotIn("很多", brief)

    def test_one_very_long_paragraph_is_cut_after_its_sentences(self):
        brief = reply_docs.brief("这是一句结论。" * 300)
        self.assertLessEqual(reply_docs.size(brief), reply_docs.OPENING + 1)
        self.assertTrue(brief.endswith("。…"))

    def test_a_reply_with_no_headings_is_cut_after_its_paragraphs(self):
        brief = reply_docs.brief("\n\n".join(["这一段说了很多事情。" * 20] * 10))
        self.assertLess(reply_docs.size(brief), reply_docs.OPENING + 300)
        self.assertTrue(brief.endswith("…"))


class ShownTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name)
        write_json(self.state / "owner-chat.json", {"owner": "ou_owner", "chat_id": "oc_owner"})
        choose(self.state, "doc")
        self.calls = []
        self.count = 0

    def drive(self, profile, *args, cwd=None, timeout=120, log=None):
        self.calls.append(args)
        if args[0] == "+create-folder":
            self.count += 1
            return {"folder_token": f"fld{self.count}", "url": f"https://x/drive/folder/fld{self.count}"}
        if args[0] == "+import":
            self.imported = (Path(cwd) / args[args.index("--file") + 1]).read_text(encoding="utf-8")
            return {"token": "doc1", "url": "https://x/docx/doc1", "type": "docx"}
        return {}

    def shown(self, text=LONG, chat="oc_owner"):
        with mock.patch("covey.feishu.drive.drive_call", side_effect=self.drive):
            return reply_docs.shown(self.state, "bot", text, chat_id=chat, title="T7 · 扩缩容")

    def ops(self):
        return [args[0] for args in self.calls]

    def test_at_the_default_nothing_is_called_and_the_reply_is_whole(self):
        choose(self.state, "card")
        self.assertEqual(self.shown(), LONG)
        self.assertEqual(self.calls, [])

    def test_on_the_card_has_the_conclusion_and_the_documents_line(self):
        card = self.shown()
        self.assertIn("推荐按 QPS", card)
        self.assertIn("[打开全文](https://x/docx/doc1)", card)
        self.assertIn("只有你能看", card)
        self.assertNotIn("压测记录", card)
        self.assertIn("压测记录", self.imported)  # The document has the whole reply.
        self.assertEqual(self.ops(), ["+create-folder", "+member-add", "+create-folder", "+import"])
        share = self.calls[1]
        self.assertEqual(share[share.index("--member-id") + 1], "ou_owner")

    def test_the_same_words_link_the_same_document_without_importing_again(self):
        first = self.shown()
        self.calls.clear()
        self.assertEqual(self.shown(), first)
        self.assertEqual(self.calls, [])

    def test_a_groups_document_is_shared_with_the_group_read_only_once(self):
        save_group(self.state, "oc_group", lambda record: {**record, "active": True})
        card = self.shown(chat="oc_group")
        self.assertIn("本群成员可看", card)
        share = [args for args in self.calls if args[0] == "+member-add" and "openchat" in args]
        self.assertEqual(len(share), 1)
        self.assertEqual(share[0][share[0].index("--perm") + 1], "view")
        self.calls.clear()
        self.shown(chat="oc_group")
        self.assertEqual(self.calls, [])  # Shared already.
        saved = read_object(self.state / "reply-docs" / f"{reply_docs.digest(LONG)}.json")
        self.assertEqual(saved["chats"], ["oc_group"])

    def test_a_failure_leaves_the_reply_whole(self):
        from covey.feishu.drive import DriveError

        def refuse(profile, *args, **kwargs):
            if args[0] == "+import":
                raise DriveError("no permission")
            return self.drive(profile, *args, **kwargs)
        with mock.patch("covey.feishu.drive.drive_call", side_effect=refuse):
            self.assertEqual(reply_docs.shown(self.state, "bot", LONG, chat_id="oc_owner"), LONG)

    def test_no_document_while_the_owner_is_unknown(self):
        (self.state / "owner-chat.json").unlink()
        self.assertEqual(self.shown(), LONG)
        self.assertEqual(self.calls, [])

    def test_the_rounds_reports_stay_under_the_card(self):
        text = LONG + f"\n\n---\n{STAGE_HEADING}\n- 读了代码\n- 跑了测试"
        card = self.shown(text)
        self.assertTrue(card.endswith(f"---\n{STAGE_HEADING}\n- 读了代码\n- 跑了测试"))
        self.assertNotIn("读了代码", self.imported)


if __name__ == "__main__":
    unittest.main()
