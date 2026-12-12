"""The Feishu 设置 card was taken out: settings are changed on the web page's 设置 alone. An older card's buttons (its tab row,
配置, 设备, 记忆), the bot menu's 设置 and the butler's older key, a personal group's 设置 and 整理专项's 换辅助模型 / 看诊断 say where
settings are now in one line and change nothing; the butler has no settings_panel any more; 采纳 on an answer card's line still
acts; the retired 工作区 manager card and the older menu keys still say where their pages went."""
from __future__ import annotations

import os
from unittest import mock

from support.proxy import ProxyCase
from covey.app.card_actions import ACTIONS, SETTINGS_KINDS, SETTINGS_RETIRED
from covey.app.launch import workspace_manager
from covey.app.panels import bot_menu, group_menu
from covey.core import app_manifest, butler_tool_specs
from covey.core import butler_settings as settings

MEMBER = 'ou_member0012345678'
TOKEN = 'a' * 24


class RetiredSettingsTests(ProxyCase):
    def setUp(self):
        self.enterContext(mock.patch.dict(os.environ, {'COVEY_BUTLER': '1'}))  # The menu is built with it.
        super().setUp()
        self.app.runtime.access.remember_owner_chat('dm')
        self.cards = mock.Mock(return_value=('card', 'om_new'))
        self.app.messenger.create_and_send_card = self.cards
        self.app.messenger.put_card = mock.Mock(return_value={})

    def press(self, value, event_id, operator='owner', **more):
        return self.app._handle_card_action_event({'event_id': event_id, 'operator_id': operator, 'chat_id': 'dm',
                                                   'message_id': 'om_old', 'action_value': value, **more}, self.ctx)

    def open(self, event_id, key):
        self.app.handle_menu_event({'event_id': event_id, 'event_key': key, 'operator_open_id': 'owner'}, self.ctx)

    def test_every_button_of_an_older_settings_card_says_it_is_gone_and_changes_nothing(self):
        before = settings.load(self.state)
        values = {'option': 'codex', 'tab': 'config', 'from': 'doctor', 'open': 'assist', 'alias': 'gpu1', 'op': 'confirm',
                  'key': 'review:x', 'scope': 'review', 'page': 1, 'run': ''}
        with mock.patch.object(self.app.messenger, 'reply') as reply:
            for n, kind in enumerate(SETTINGS_KINDS):
                self.assertNotIn(kind, ACTIONS)
                value = {'kind': kind, 'token': TOKEN, 'revision': 3, **values}
                self.assertEqual(self.press(value, f'ev-{n}'), 'extension_missing', kind)
                self.assertEqual(reply.call_args.args[2], SETTINGS_RETIRED)
        self.assertEqual(reply.call_count, len(SETTINGS_KINDS))
        self.assertEqual(settings.load(self.state), before)
        self.cards.assert_not_called()
        self.app.messenger.put_card.assert_not_called()

    def test_accept_without_a_job_is_the_old_memory_tab_and_with_one_is_an_answer_cards_line(self):
        with mock.patch.object(self.app.messenger, 'reply') as reply:
            outcome = self.press({'kind': 'bridge_memory_pin', 'token': TOKEN, 'revision': 1, 'key': 'review:x', 'op': 'accept'},
                                 'ev-a1')
        self.assertEqual(outcome, 'settings_retired')
        self.assertEqual(reply.call_args.args[2], SETTINGS_RETIRED)
        # 采纳 under an answer card's line (cards/answer_card.py MEMORY_ACCEPT_KIND, the value naming the job) still acts:
        # a job that is not there says why under the card; anyone but the owner is refused.
        line = {'kind': 'bridge_memory_pin', 'job_id': 'nope', 'topic_id': 't1', 'entry_id': 'e1'}
        with mock.patch.object(self.app.messenger, 'reply') as reply:
            self.assertEqual(self.press(line, 'ev-a2'), 'memory_accept_refused')
            self.assertIn('找不到这条记忆所在的任务', reply.call_args.args[2])
            self.assertEqual(self.press(line, 'ev-a3', operator=MEMBER), 'not_owner')

    def test_the_menus_settings_and_the_butlers_older_key_say_where_settings_are_and_send_no_card(self):
        for event_id, key in (('ev-s', 'bridge_settings'), ('ev-m', 'main_thread_settings')):
            self.open(event_id, key)
            self.assertEqual(self.app.messenger.send_text.call_args.args[2], bot_menu.SETTINGS_GONE)
        self.assertEqual(self.app.messenger.send_text.call_count, 2)
        self.cards.assert_not_called()
        # Off the app's menu and the group menu's card, and not a stale item a sync offers to take off (no 飞书应用待补 card).
        self.assertNotIn('bridge_settings', [key for key, _, _ in app_manifest.MENU])
        self.assertNotIn('bridge_settings', app_manifest.STALE_MENU_KEYS)
        self.assertNotIn('bridge_settings', dict(group_menu.ITEMS))
        self.assertNotIn('bridge_settings', bot_menu.GROUP_SLASH_KEYS)

    def test_the_old_keys_say_where_their_pages_went_and_open_no_card(self):
        self.open('ev-w', 'manage_workspaces')
        self.assertIn('网页工作台设置页的「工作空间」', self.app.messenger.send_text.call_args.args[2])
        self.open('ev-g', 'manage_groups')
        self.assertIn('群聊设置已下线', self.app.messenger.send_text.call_args.args[2])
        self.open('ev-r', 'redaction_dashboard')
        self.assertEqual(self.app.messenger.send_text.call_args.args[2], '敏感词脱敏已下线，菜单里的「脱敏」没有用了。')
        self.cards.assert_not_called()

    def test_a_click_on_the_retired_manager_card_says_it_is_gone_and_changes_nothing(self):
        from covey.cards import launch_config
        from covey.cards.workspace_manager import MANAGER_PREFIX
        manager = self.app.workspace_manager
        manager.started = True  # The test runs each queued request itself.
        sent = self.app.messenger.send_message = mock.Mock()
        for n, verb in enumerate(('refresh', 'notes', 'add')):
            self.assertEqual(self.press({}, f'ev-d{n}', action_name=f'{MANAGER_PREFIX}{TOKEN}:1:{verb}', form_value={}),
                             'workspace_manager')
            handler, ctx, event = manager.queue.get_nowait()
            handler(ctx, event)
            self.assertEqual(sent.call_args.args[2], workspace_manager.RETIRED_TEXT)
        self.assertEqual(self.press({'kind': launch_config.WORKSPACE_ACTION, 'token': TOKEN}, 'ev-l1',
                                    option=launch_config.MANAGE_OPTION), 'workspace_manager')
        self.cards.assert_not_called()

    def test_the_butler_has_no_settings_tool_and_its_rules_send_the_owner_to_the_web_page(self):
        from covey.app.prompts import SHARED_RULES
        names = [tool['name'] for tool in butler_tool_specs.TOOLS]
        self.assertNotIn('settings_panel', names)
        self.assertNotIn('settings_panel', butler_tool_specs.SECONDARY)
        self.assertNotIn('settings_panel', self.app.butler_tools.handlers)
        rules = '\n'.join(SHARED_RULES)
        self.assertNotIn('settings_panel', rules)
        self.assertIn('网页工作台的设置页', rules)


class GroupMenuTests(ProxyCase):
    def setUp(self):
        super().setUp()
        access = type(self.app.runtime.access)
        self.enterContext(mock.patch.object(access, 'agent_groups', new_callable=mock.PropertyMock,
                                            return_value=frozenset({'oc_mine'})))
        self.menu = self.app.group_menu

    def test_the_card_has_no_settings_and_a_settings_click_on_an_older_card_says_where_settings_are(self):
        self.assertEqual([label for _, label in self.menu.items()], ['用量', '看板'])
        self.assertEqual(group_menu.VERSION, 2)  # A pinned card of version 1, with 设置 on it, is replaced.
        outcome = self.menu.claim(self.ctx, {'chat_id': 'oc_mine', 'event_id': 'ev-g1'},
                                  {'kind': group_menu.KIND, 'key': 'bridge_settings'}, True)
        self.assertEqual(outcome, 'group_menu')
        self.assertEqual(self.app.messenger.send_text.call_args.args[1:3], ('oc_mine', bot_menu.SETTINGS_GONE))
        self.assertEqual(self.menu.claim(self.ctx, {'chat_id': 'oc_mine', 'event_id': 'ev-g2'},
                                         {'kind': group_menu.KIND, 'key': 'proxy_settings'}, True), 'group_menu_ignored')
