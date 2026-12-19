"""Shared validation and job-record retention for checkpoint ``show_images`` (core/shown_images.py)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from covey.core import shown_images


class ShownImagesCoreTest(unittest.TestCase):
    def test_remember_and_remembered_keep_order_latest_note_and_cap_to_kept(self):
        kept = []
        for n in range(shown_images.KEPT + 2):
            updated = shown_images.remember(kept, [(f"/absolute/{n}.png", str(n))])
            self.assertIsNotNone(updated)
            kept = [(entry["path"], entry["note"]) for entry in updated]
        self.assertEqual([path for path, _ in kept], [f"/absolute/{n}.png" for n in range(2, shown_images.KEPT + 2)])
        # Unchanged input returns None so callers skip redundant disk writes.
        self.assertIsNone(shown_images.remember(kept, [("/absolute/5.png", "5")]))
        # Existing path stays in its original slot with its updated note.
        again = shown_images.remember(kept, [("/absolute/5.png", "换了说明")])
        self.assertIsNotNone(again)
        self.assertEqual(again[3], {"path": "/absolute/5.png", "note": "换了说明"})
        # Invalid or empty entries in stored job records are safely ignored.
        self.assertEqual(
            shown_images.remembered({shown_images.RECORD: [{"path": "/absolute/a.png"}, "x", {"note": "n"}, {"path": ""}]}),
            [("/absolute/a.png", "")],
        )
        self.assertEqual(shown_images.remembered({shown_images.RECORD: "坏的"}), [])
        self.assertEqual(shown_images.remembered(None), [])

    def test_problem_validates_path_suffix_regular_file_and_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ok = root / "qr.png"
            ok.write_bytes(b"\x89PNG\r\n\x1a\n ok")
            empty = root / "empty.png"
            empty.write_bytes(b"")
            big = root / "big.png"
            with big.open("wb") as handle:
                handle.truncate(shown_images.MAX_BYTES + 1)
            txt = root / "note.txt"
            txt.write_text("hi", encoding="utf-8")
            folder_png = root / "dir.png"
            folder_png.mkdir()

            self.assertEqual(shown_images.problem(str(ok)), "")
            self.assertEqual(shown_images.problem(""), "要写图片文件的路径")
            self.assertEqual(shown_images.problem(123), "要写图片文件的路径")
            self.assertEqual(shown_images.problem("qr.png"), "要是绝对路径")
            self.assertIn("不是图片文件", shown_images.problem(str(txt)))
            self.assertEqual(shown_images.problem(str(root / "missing.png")), "文件不存在")
            self.assertEqual(shown_images.problem(str(folder_png)), "不是普通文件")
            self.assertEqual(shown_images.problem(str(empty)), "是空文件")
            self.assertIn("超过", shown_images.problem(str(big)))


if __name__ == "__main__":
    unittest.main()
