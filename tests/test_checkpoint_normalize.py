"""A checkpoint's questions made into what a question card takes (W1-F step 7, T891 B5; core/checkpoint.py
normalize_questions, question_summary, needs_owner): what a model writes loosely is asked, what is already right comes
back as it was, a secret is never asked."""
from __future__ import annotations

import gzip
import json
import os
import tempfile
import unittest
from pathlib import Path

from covey.core import checkpoint as cp_mod
from covey.core.checkpoint import (
    MAX_CHECKPOINT_BYTES,
    needs_owner,
    normalize_questions,
    question_summary,
    read_checkpoint,
)


class NormalizeTest(unittest.TestCase):
    def test_questions_already_right_come_back_as_they_were(self):
        questions = [{"id": "plan", "header": "方案", "question": "按 A 做？", "kind": "deploy", "context": "背景",
                      "multiple": False, "options": [{"label": "是", "description": "照做", "sample": "/a.png"},
                                                     {"label": "否"}]},
                     {"id": "note", "question": "还有要补充的吗？"}]
        before = json.dumps(questions, ensure_ascii=False)
        made = normalize_questions(questions, "按 A 做？")
        self.assertEqual(made, questions)
        self.assertEqual(json.dumps(made, ensure_ascii=False), before)  # Field for field, in order.
        self.assertEqual(json.dumps(questions, ensure_ascii=False), before)  # The input left as it was.

    def test_ids_a_number_none_or_a_repeat(self):
        made = normalize_questions([{"id": 3, "question": "a"}, {"question": "b"}, {"id": "", "question": "c"},
                                    {"id": "x", "question": "d"}, {"id": "x", "question": "e"}, {"id": True, "question": "f"}], "")
        self.assertEqual([q["id"] for q in made], ["3", "q2", "q3", "x", "x-2", "q6"])

    def test_a_string_is_the_question_and_header_stands_for_empty_words(self):
        made = normalize_questions(["选哪个？", {"id": "h", "header": "范围", "question": " "}, {"id": "gone", "question": ""}], "")
        self.assertEqual([(q["id"], q["question"]) for q in made], [("q1", "选哪个？"), ("h", "范围")])
        self.assertEqual(made[1]["header"], "范围")

    def test_options_a_string_text_or_title_for_the_label_and_none_dropped(self):
        made = normalize_questions([{"id": "a", "question": "?", "options": [
            "甲", {"text": "乙", "description": "第二"}, {"title": "丙"}, {"description": "没名字"}, 7, None, True]}], "")
        self.assertEqual(made[0]["options"], [{"label": "甲"}, {"description": "第二", "label": "乙"}, {"label": "丙"},
                                              {"label": "7"}])
        none_left = normalize_questions([{"id": "b", "question": "?", "options": [{"description": "x"}]}], "")
        self.assertNotIn("options", none_left[0])  # A free answer then.
        self.assertEqual(normalize_questions([{"id": "c", "question": "?", "options": []}], "")[0]["options"], [])

    def test_multi_select_spellings_say_multiple(self):
        made = normalize_questions([{"id": "a", "question": "?", "multiSelect": True},
                                    {"id": "b", "question": "?", "multi_select": True},
                                    {"id": "c", "question": "?", "multiSelect": "yes"},
                                    {"id": "d", "question": "?", "multiple": False, "multiSelect": True}], "")
        self.assertEqual([q.get("multiple") for q in made], [True, True, False, False])
        self.assertFalse(any("multiSelect" in q or "multi_select" in q for q in made))

    def test_a_secret_is_never_asked(self):
        made = normalize_questions([{"id": "pw", "question": "密码？", "isSecret": True}, {"id": "ok", "question": "继续？"}], "")
        self.assertEqual([q["id"] for q in made], ["ok"])
        with self.assertRaises(ValueError):
            normalize_questions([{"id": "pw", "question": "密码？", "isSecret": True}], "要密码")

    def test_no_list_is_one_free_question_of_the_summary(self):
        for questions in (None, [], {"id": "a"}, "选哪个"):
            with self.subTest(questions=questions):
                self.assertEqual(normalize_questions(questions, " 按 A 做？ "),
                                 [{"id": "answer", "header": "补充信息", "question": "按 A 做？"}])
        with self.assertRaises(ValueError):
            normalize_questions([], "")
        with self.assertRaises(ValueError):
            normalize_questions(["", 5, None], "按 A 做？")  # A list with nothing to ask: refused, as before.


class OwnerTest(unittest.TestCase):
    def test_question_summary(self):
        self.assertEqual(question_summary({"question": "按 A 做？", "questions": [{"id": "a", "question": "别的"}]}), "按 A 做？")
        self.assertEqual(question_summary({"questions": [{"id": 1, "header": "范围"}, "继续？"]}), "范围\n继续？")
        self.assertEqual(question_summary({"questions": [{"isSecret": True, "question": "密码"}]}), "")
        self.assertEqual(question_summary({}), "")

    def test_needs_owner(self):
        self.assertTrue(needs_owner({"requires_user": True, "question": "按 A 做？"}))
        self.assertTrue(needs_owner({"requires_user": True, "questions": [{"id": "a", "question": "按 A 做？"}]}))
        self.assertFalse(needs_owner({"requires_user": True}))  # Waited with no card to answer.
        self.assertFalse(needs_owner({"requires_user": True, "question": "  ", "questions": []}))
        self.assertFalse(needs_owner({"requires_user": "true", "question": "按 A 做？"}))
        self.assertFalse(needs_owner({"question": "按 A 做？"}))
        self.assertFalse(needs_owner(None))


class SafeReadTest(unittest.TestCase):
    """Safety guards for ``read_checkpoint``: O_NOFOLLOW, regular-file check, size cap, and warning logs."""

    def test_reads_regular_json_and_gzip_files_and_missing_is_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            plain = root / "cp.json"
            plain.write_text(json.dumps({"phase": "运行中"}), encoding="utf-8")
            self.assertEqual(read_checkpoint(plain), {"phase": "运行中"})

            gz_path = root / "cp.json.gz"
            with gzip.open(gz_path, "wb") as stream:
                stream.write(json.dumps({"phase": "已归档"}).encode("utf-8"))
            self.assertEqual(read_checkpoint(gz_path), {"phase": "已归档"})

            with self.assertNoLogs(cp_mod.LOG, level="WARNING"):
                self.assertEqual(read_checkpoint(root / "missing.json"), {})

    def test_refuses_symlink_fifo_and_directory_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "real.json"
            target.write_text(json.dumps({"phase": "real"}), encoding="utf-8")
            link = root / "link.json"
            link.symlink_to(target)
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(link), {})
            self.assertTrue(any("symlink" in line for line in logs.output), logs.output)

            fifo = root / "pipe.json"
            os.mkfifo(fifo)
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(fifo), {})
            self.assertTrue(any("not regular file" in line for line in logs.output), logs.output)

            folder = root / "dir.json"
            folder.mkdir()
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(folder), {})
            self.assertTrue(any("not regular file" in line for line in logs.output), logs.output)

    def test_refuses_oversized_plain_and_gzip_bomb_and_malformed_json_with_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            huge = root / "huge.json"
            huge.write_bytes(b'{"phase":"' + b"a" * (MAX_CHECKPOINT_BYTES + 32) + b'"}')
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(huge), {})
            self.assertTrue(any("too large" in line for line in logs.output), logs.output)

            bomb = root / "bomb.json.gz"
            with gzip.open(bomb, "wb") as stream:
                stream.write(b'{"phase":"' + b"z" * (MAX_CHECKPOINT_BYTES + 128) + b'"}')
            self.assertLess(bomb.stat().st_size, MAX_CHECKPOINT_BYTES)
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(bomb), {})
            self.assertTrue(any("too large" in line for line in logs.output), logs.output)

            bad_json = root / "bad.json"
            bad_json.write_text("{broken", encoding="utf-8")
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(bad_json), {})
            self.assertTrue(any("parse failed" in line for line in logs.output), logs.output)

            not_obj = root / "list.json"
            not_obj.write_text("[1, 2, 3]", encoding="utf-8")
            with self.assertLogs(cp_mod.LOG, level="WARNING") as logs:
                self.assertEqual(read_checkpoint(not_obj), {})
            self.assertTrue(any("not json object" in line for line in logs.output), logs.output)


if __name__ == "__main__":
    unittest.main()
