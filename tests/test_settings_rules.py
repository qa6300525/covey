"""The rules of 配置 on the web page's 设置 (app/web/web_rules.py, cards/settings_rows.py): what a choice on a row saves,
what is no longer offered, what the retired rows change (nothing), a workspace's 用途, and when each change takes effect and what
the receipt says, with projects on and off."""
from __future__ import annotations

import unittest
from unittest import mock

from support.world import UnifiedCase
from support.butler import switch_on
from covey.app.web import web_rules as rules
from covey.app.web.web_rules import SettingsRules
from covey.cards import settings_rows as rows
from covey.core import butler_settings as settings


class SettingsRulesTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        switch_on(self)  # The butler on, as a new deployment starts.
        self.rules = SettingsRules(self.app.topics)

    def pick(self, kind, option):
        """What a choice of ``option`` on the row ``kind`` sets, saved as the page saves it."""
        changes = self.rules.changes(self.ctx, {}, {'kind': kind, 'option': option})
        if changes:
            settings.update(self.ctx.state_dir, **changes)
        return changes

    def settings(self):
        return settings.load(self.ctx.state_dir)

    def test_each_row_writes_its_field(self):
        steps = [
            # A model saves a budget by name with it (its 推荐 level), no empty one.
            ((rows.MODEL, 'claude-model'), lambda s: (s.model, s.effort), ('claude-model', 'xhigh')),
            ((rows.EFFORT, 'high'), lambda s: s.effort, 'high'),
            ((rows.COMPACT, '100000'), lambda s: s.compact_tokens, 100000),
            ((rows.TOPIC_HARNESS, 'codex'), lambda s: s.topic_defaults.harness, 'codex'),
            ((rows.TOPIC_MODEL, 'codex-model'), lambda s: s.topic_defaults.model, 'codex-model'),
            ((rows.TOPIC_EFFORT, 'low'), lambda s: s.topic_defaults.effort, 'low'),
            # Another Harness for a new topic empties its model and budget.
            ((rows.TOPIC_HARNESS, 'claude'), lambda s: (s.topic_defaults.harness, s.topic_defaults.model,
                                                         s.topic_defaults.effort), ('claude', '', '')),
            ((rows.SUBAGENTS, 'same'), lambda s: s.subagents, 'same'),
            ((rows.REPLY_DOC, 'doc'), lambda s: s.reply_doc, 'doc'),
        ]
        for (kind, option), field, expected in steps:
            self.assertTrue(self.pick(kind, option), kind)
            self.assertEqual(field(self.settings()), expected, kind)
        # The saved one again changes nothing.
        self.assertEqual(self.pick(rows.EFFORT, 'high'), {})

    def test_an_empty_new_topic_row_says_what_it_resolves_to(self):
        """What 新话题's empty options set now: the Bridge's default with the model's registered budget (core/budgets.py, as
        the launch card preselects it), then the chat's last launch once there is one."""
        from covey.app.launch.launch import chat_defaults_path
        from covey.app.launch_models import available_models
        from covey.core.state import write_json
        self.app.runtime.access.remember_owner_chat('dm')
        default = self.app.apps[self.app.topics.default]
        base = default.models.configured_context(default.harness.context)
        choices = available_models(self.app.topics, self.ctx)
        follows = self.rules.follows(self.ctx, self.settings().topic_defaults, choices, 'dm')
        self.assertNotEqual(base.effort, 'xhigh')  # Not the Bridge's own --reasoning-effort.
        self.assertEqual(follows['t_harness'], f"不固定（系统默认：{default.spec.title} · {base.model or 'Codex Model'} · xhigh）")
        write_json(chat_defaults_path(self.ctx.state_dir, 'dm'), {'chat_id': 'dm', 'model_choice': 'codex:codex-model',
                                                                   'effort': 'xhigh'})
        follows = self.rules.follows(self.ctx, self.settings().topic_defaults, choices, 'dm')
        self.assertEqual(follows['t_harness'], '不固定（跟上次：Codex · Codex Model · xhigh）')
        self.assertEqual(follows['t_effort'], '不固定（跟上次：xhigh）')

    def test_an_empty_row_on_a_gateways_model_says_it_pins_nothing_and_names_the_provider(self):
        """The 供应商 select's empty option sat right above the pinned Flux as '跟上次一样：Flux · Gemini 4 Neon 261118', read as a
        second Flux: it says it pins nothing (不固定), and the Harness row's names the provider as the selects name a model
        (Codex · Acme · …: core/providers.py, the Harness's own left out)."""
        from covey.app.launch.launch import chat_defaults_path
        from covey.app.launch_models import available_models
        from covey.core.state import write_json
        self.app.runtime.access.remember_owner_chat('dm')
        choices = available_models(self.app.topics, self.ctx)
        own = choices['codex:codex-model']
        choices['codex:acme/codex-model'] = {**own, 'model': 'acme/codex-model', 'provider': 'acme', 'provider_title': 'Acme',
                                             'source': 'Acme', 'label': 'Codex · Acme · Codex Model'}
        write_json(chat_defaults_path(self.ctx.state_dir, 'dm'), {'chat_id': 'dm', 'model_choice': 'codex:acme/codex-model',
                                                                   'effort': 'xhigh'})
        follows = self.rules.follows(self.ctx, self.settings().topic_defaults, choices, 'dm')
        self.assertEqual(follows['t_harness'], '不固定（跟上次：Codex · Acme · Codex Model · xhigh）')
        self.assertEqual(follows['t_provider'], '不固定（跟上次：Acme · Codex Model）')
        self.assertEqual(follows['t_model'], '不固定（跟上次：Codex Model）')
        # The Harness's own model: no provider in its name, as before.
        write_json(chat_defaults_path(self.ctx.state_dir, 'dm'), {'chat_id': 'dm', 'model_choice': 'codex:codex-model',
                                                                   'effort': 'xhigh'})
        follows = self.rules.follows(self.ctx, self.settings().topic_defaults, choices, 'dm')
        self.assertEqual(follows['t_harness'], '不固定（跟上次：Codex · Codex Model · xhigh）')

    def test_an_option_no_longer_offered_is_none_and_saves_nothing(self):
        before = self.settings()
        for kind, option in ((rows.SUBAGENTS, 'big'), (rows.REPLY_DOC, 'pages'), (rows.COMPACT, 'lots'),
                             (rows.TOPIC_HARNESS, 'nope'), (rows.MODEL, 'no-such-model'), (rows.HARNESS, 'nope')):
            self.assertIsNone(self.rules.changes(self.ctx, {}, {'kind': kind, 'option': option}), kind)
        self.assertIsNone(self.rules.changes(self.ctx, {}, {'kind': rows.MODEL, 'option': None}))
        self.assertEqual(self.settings(), before)

    def test_the_retired_rows_change_nothing(self):
        before = self.settings()
        for kind in (*rows.RETIRED_KINDS, *rows.MODE_KINDS, *rows.LEAD_KINDS):
            self.assertEqual(self.rules.changes(self.ctx, {}, {'kind': kind, 'option': 'codex'}), {}, kind)
        self.assertEqual(self.settings(), before)

    def test_a_workspaces_use_is_one_line_and_empty_removes_it(self):
        current = self.settings()
        changes = SettingsRules.notes(current, {'workspaces': ['project']}, {'note_0': '  主仓库\n  后端  '})
        self.assertEqual(dict(changes['workspace_notes']), {'project': '主仓库 后端'})
        settings.update(self.ctx.state_dir, **changes)
        gone = SettingsRules.notes(self.settings(), {'workspaces': ['project']}, {'note_0': ''})
        self.assertEqual(dict(gone['workspace_notes']), {})
        self.assertIsNone(SettingsRules.notes(current, {'workspaces': 'project'}, {}))

    def test_when_a_change_takes_effect_and_what_is_said_with_projects_on_and_off(self):
        with mock.patch('covey.core.projects.enabled', return_value=False):
            self.assertEqual(rules.takes_effect(rows.HARNESS), rules.WHEN_BUTLER_HARNESS)
            self.assertEqual(rules.takes_effect(rows.MODEL), rules.WHEN_BUTLER)
            self.assertEqual(rules.saved_notice(rows.MODEL), rules.SAVED[rules.BUTLER])
            self.assertEqual(rules.saved_notice(rows.HARNESS), rules.SAVED_NEW_SESSION)
            self.assertEqual(rules.takes_effect(rows.SUBAGENTS), rules.WHEN_SUBAGENTS)
        with mock.patch('covey.core.projects.enabled', return_value=True):
            self.assertEqual(rules.takes_effect(rows.HARNESS), rules.WHEN_ROLES_HARNESS)
            self.assertEqual(rules.saved_notice(rows.MODEL), rules.SAVED_ROLES)
            self.assertEqual(rules.saved_notice(rows.HARNESS), rules.SAVED_ROLES_SESSION)
            self.assertEqual(rules.takes_effect(rows.SUBAGENTS), rules.WHEN_SUBAGENTS_ROLES)
        self.assertEqual(rules.takes_effect(rows.TOPIC_MODEL), rules.WHEN_TOPIC)
        self.assertEqual(rules.saved_notice(rows.TOPIC_MODEL), rules.SAVED[rules.TOPIC])
        self.assertEqual(rules.takes_effect(rows.ASSIST), rules.WHEN_ASSIST)
        self.assertEqual(rules.takes_effect(rows.BACKUP_MODEL), rules.WHEN_BACKUP)
        self.assertEqual(rules.saved_notice(rows.BACKUP_MODEL), rules.SAVED_BACKUP)
        self.assertEqual(rules.takes_effect('bridge_main_unknown'), '')
        self.assertEqual(rules.saved_notice('bridge_main_unknown'), rules.SAVED_NOTE)


class DeclaredFallbackTests(unittest.TestCase):
    """The 管家 section reads what the menu declares: a menu entry without ``compaction`` (an older cache, a Harness that does
    not compact) is not taken to compact for being Claude Code's."""

    def test_only_an_entry_that_says_compaction_compacts(self):
        claude = {'claude:a1': {'harness': 'claude', 'model': 'a1', 'title': 'Claude Code'}}
        self.assertFalse(rows.compacts(claude, 'claude'))
        self.assertTrue(rows.compacts({'claude:a1': {**claude['claude:a1'], 'compaction': True}}, 'claude'))
        self.assertTrue(rows.compacts({'agy:n1': {'harness': 'agy', 'compaction': True}}, 'agy'))
        self.assertFalse(rows.compacts({}, 'claude'))


if __name__ == '__main__':
    unittest.main()
