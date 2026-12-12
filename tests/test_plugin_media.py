"""core/plugin_media.py: a chat plugin's picture is read only from inside its own data directory, never through a symlink."""

import os
import tempfile
import unittest
from pathlib import Path

from covey.core import plugin_media

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class ReadPictureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.root = base / "data" / "demo"
        (self.root / "media").mkdir(parents=True)
        self.pic = self.root / "media" / "a.png"
        self.pic.write_bytes(PNG)
        self.outside = base / "outside.png"
        self.outside.write_bytes(PNG)

    def refused(self, file_path, max_bytes=1024) -> str:
        with self.assertRaises(plugin_media.MediaRefused) as caught:
            plugin_media.read_picture(self.root, file_path, max_bytes)
        return str(caught.exception)

    def test_reads_a_picture_inside_the_data_directory(self):
        data, mime = plugin_media.read_picture(self.root, str(self.pic), 1024)
        self.assertEqual((data, mime), (PNG, "image/png"))

    def test_data_root_behind_a_link_is_fine(self):
        alias = Path(self.tmp.name) / "alias"
        alias.symlink_to(self.root.parent)
        data, _ = plugin_media.read_picture(alias / "demo", str(self.pic), 1024)
        self.assertEqual(data, PNG)

    def test_refuses_paths_outside_relative_or_not_normal(self):
        self.assertIn("不在插件自己的数据目录里", self.refused(str(self.outside)))
        self.assertIn("规范的绝对路径", self.refused("media/a.png"))
        self.assertIn("规范的绝对路径", self.refused(f"{self.root}/media/../media/a.png"))
        self.assertIn("没给出图片路径", self.refused(None))
        self.assertIn("没给出图片路径", self.refused(f"{self.pic}\x00"))
        self.assertIn("是目录", self.refused(str(self.root)))

    def test_refuses_symlinks_below_the_root(self):
        link = self.root / "media" / "link.png"
        link.symlink_to(self.outside)
        self.assertIn("软链", self.refused(str(link)))
        (self.root / "hop").symlink_to(self.outside.parent, target_is_directory=True)
        self.assertIn("软链", self.refused(str(self.root / "hop" / "outside.png")))

    def test_refuses_non_pictures_large_files_and_specials(self):
        fake = self.root / "media" / "fake.png"
        fake.write_bytes(b"not a picture at all")
        self.assertIn("不是能显示的图片格式", self.refused(str(fake)))
        self.assertIn("超出范围", self.refused(str(self.pic), max_bytes=8))
        empty = self.root / "media" / "empty.png"
        empty.write_bytes(b"")
        self.assertIn("超出范围", self.refused(str(empty)))
        fifo = self.root / "media" / "pipe.png"
        os.mkfifo(fifo)
        self.assertIn("不是普通文件", self.refused(str(fifo)))

    def test_sniffs_the_four_picture_types(self):
        self.assertEqual(plugin_media.sniff(b"\xff\xd8\xff\xe0rest"), "image/jpeg")
        self.assertEqual(plugin_media.sniff(b"GIF89a..."), "image/gif")
        self.assertEqual(plugin_media.sniff(b"RIFF\x00\x00\x00\x00WEBPVP8 "), "image/webp")
        self.assertIsNone(plugin_media.sniff(b"<svg xmlns='http://www.w3.org/2000/svg'/>"))

    def test_read_file_allows_non_image_inside_root_and_still_blocks_escapes(self):
        doc = self.root / "media" / "report.pdf"
        doc.write_bytes(b"%PDF-1.4 demo")
        self.assertEqual(plugin_media.read_file(self.root, str(doc), 1024), b"%PDF-1.4 demo")
        with self.assertRaises(plugin_media.MediaRefused) as caught:
            plugin_media.read_file(self.root, str(self.outside), 1024)
        self.assertIn("不在插件自己的数据目录里", str(caught.exception))
        link = self.root / "media" / "doc-link.pdf"
        link.symlink_to(self.outside)
        with self.assertRaises(plugin_media.MediaRefused) as caught:
            plugin_media.read_file(self.root, str(link), 1024)
        self.assertIn("软链", str(caught.exception))
        with self.assertRaises(plugin_media.MediaRefused) as caught:
            plugin_media.read_file(self.root, str(doc), 4)
        self.assertIn("超出范围", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
