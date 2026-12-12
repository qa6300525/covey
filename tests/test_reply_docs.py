"""What a card keeps of a reply too long for it (app/turns/reply_docs.py ``brief``, app/artifacts.py over_page_fallback):
its conclusion and what it asks the owner, the rest left in the file."""
from __future__ import annotations

import unittest

from covey.app.turns import reply_docs

TABLE = "| 做法 | 指标 | 耗时 | P99 | 时长 | 风险 |\n| --- | --- | --- | --- | --- | --- |\n| A | 无 | — | 4.8 s | 100% | 排队 |"
LONG = ("## 结论\n推荐按 QPS 和排队时长双指标扩缩容。\n\n## 对比\n" + TABLE + "\n\n## 细节\n" + "压测记录与分析。" * 500
        + "\n\n## 待你确认\n- 最小副本数：2 还是 4")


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


if __name__ == "__main__":
    unittest.main()
