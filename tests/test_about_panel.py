"""关于本机 (app/panels/about_panel.py): read-only live status of this machine as the web page's 设置 shows it
(app/web/web_settings.py ``about``): hostname, available/unavailable Harnesses, hosting status, and enabled extensions,
with wire-compatible empty ``groups``/``features`` lists."""
from __future__ import annotations

from unittest import mock

from support.world import UnifiedCase
from covey.app.panels import about_panel


class AboutFactsTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.state = self.ctx.state_dir

    def test_the_facts_return_live_machine_status_and_empty_retired_checklists(self):
        found = about_panel.facts(self.state, self.app.topics.apps, self.app.runtime)
        self.assertEqual(
            set(found),
            {'host', 'harnesses', 'down', 'groups', 'features', 'extensions', 'state_dir', 'hosting'},
        )
        self.assertIsInstance(found['host'], str)
        self.assertIsInstance(found['harnesses'], list)
        self.assertIsInstance(found['down'], list)
        self.assertEqual(found['groups'], [])
        self.assertEqual(found['features'], [])
        self.assertEqual(found['state_dir'], str(self.state))
        self.assertIn('summary', found['hosting'])
        self.assertEqual(about_panel.features(about_panel.Probe(self.state, self.app.topics.apps, self.app.runtime)), [])

    def test_unavailable_harnesses_and_extensions_errors_are_handled_cleanly(self):
        with mock.patch.object(about_panel.welcome, 'harnesses', return_value=(['Codex'], [('Antigravity', '没登录')])), \
                mock.patch.object(about_panel.extensions, 'enabled', side_effect=about_panel.extensions.ExtensionError('demo_ext', 'bad')):
            found = about_panel.facts(self.state, self.app.topics.apps, self.app.runtime)
        self.assertEqual(found['harnesses'], ['Codex'])
        self.assertEqual(found['down'], [('Antigravity', '没登录')])
        self.assertEqual(found['extensions'], [])
