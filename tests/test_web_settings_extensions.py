"""The extensions' sections of the web page's 设置 › 配置 (data contract v64, app/web/web_settings.py ``extensions``): a feature object
with ``web_settings`` and ``web_change`` adds one, the files it names move the part, a page's {what: extension} reaches it,
and one that fails or draws nothing well formed is left out while the rest of 配置 goes on."""
from __future__ import annotations

import unittest
from pathlib import Path
from types import SimpleNamespace

from support import make_context
from covey.app.web.web_settings import CHANGES, PARTS_OF, WebSettings
from covey.app.web.web_settings import CONFIG
from covey.core import web_sync


class Feature:
    def __init__(self, key="ext", fail=False):
        self.key, self.fail, self.changes = key, fail, []

    def web_settings(self, ctx):
        if self.fail:
            raise RuntimeError("broken")
        return {"key": self.key, "title": "扩展", "rows": [{"id": "word", "label": "词", "kind": "text", "value": "/a"}]}

    def web_change(self, ctx, row, value):
        if value == "bad":
            raise ValueError("不行")
        self.changes.append((row, value))
        return "已保存"

    def web_settings_paths(self, state):
        return [Path(state) / "ext.json"]


class ExtensionSectionTest(unittest.TestCase):
    ctx = make_context(Path("/nonexistent/state-root"))

    def settings(self, *features):
        logs = []
        env = SimpleNamespace(features=features, runtime=SimpleNamespace(log=logs.append))
        return WebSettings(env), logs

    def test_a_feature_adds_its_section_and_takes_its_changes(self):
        good, broken = Feature("ext"), Feature("bad", fail=True)
        page, logs = self.settings(good, broken, object())
        self.assertEqual([s["key"] for s in page.extensions(self.ctx)], ["ext"])
        self.assertTrue(any("extension section unreadable" in line for line in logs))
        self.assertEqual(page.change_extension(self.ctx, {"section": "ext", "row": "word", "value": "/b"}), "已保存")
        self.assertEqual(good.changes, [("word", "/b")])
        with self.assertRaises(ValueError):
            page.change_extension(self.ctx, {"section": "ext", "row": "word", "value": "bad"})
        with self.assertRaises(ValueError):
            page.change_extension(self.ctx, {"section": "nobody", "row": "word", "value": "x"})
        self.assertIn(Path("/state/ext.json"), page.extension_paths("/state"))

    def test_none_without_features_and_the_operation_is_known(self):
        page, _ = self.settings()
        self.assertEqual((page.extensions(self.ctx), page.extension_paths("/state")), ([], []))
        self.assertIn("extension", CHANGES)
        self.assertEqual(PARTS_OF["extension"], (CONFIG,))
        self.assertGreaterEqual(web_sync.CONTRACT_VERSION, 64)


if __name__ == "__main__":
    unittest.main()
