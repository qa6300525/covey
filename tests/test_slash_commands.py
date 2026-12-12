"""Feishu official slash commands (core/app_manifest.py, feishu/slash_commands.py, app/panels/bot_menu.py,
app/clicks/card_routing.py, service/app_check.py): manifest filtering, exact slash parsing, idempotent Bot OpenAPI sync
(create, skip unchanged, update changed, keep unrelated commands, tolerate missing scope or older lark-cli),
routing in private chat and personal groups with strict owner/scope boundaries, and zero-browser app_check apply."""
from __future__ import annotations

import io
import json
import subprocess
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

from support.world import UnifiedCase

from covey.core import app_manifest, spaces
from covey.core.groups import group_path
from covey.core.state import write_json
from covey.feishu import slash_commands
from covey.service import app_check


class ManifestSlashTests(unittest.TestCase):
    def test_slash_commands_retire_legacy_menu_four_and_keep_project_picker(self):
        with mock.patch.object(app_manifest, "proxy_sender", return_value=False):
            self.assertEqual([c.command for c in app_manifest.slash_commands({})], ["p", "report"])
            self.assertEqual([c.command for c in app_manifest.slash_commands({"COVEY_PROJECTS": "0"})], ["report"])
            self.assertEqual([c.command for c in app_manifest.retired_slash_commands({})],
                             ["usage", "board", "proxy", "settings"])
        with mock.patch.object(app_manifest, "proxy_sender", return_value=True):
            self.assertEqual([c.command for c in app_manifest.slash_commands({})], ["p", "report"])
            self.assertEqual([c.command for c in app_manifest.retired_slash_commands({})],
                             ["usage", "board", "proxy", "settings"])
            self.assertEqual([c.command for c in app_manifest.slash_commands({"COVEY_PROJECTS": "0"})], ["report"])

    def test_slash_key_matches_exact_commands_and_aliases_only(self):
        cases = {
            "/usage": "weekly_usage",
            "/USAGE ": "weekly_usage",
            "/用量": "weekly_usage",
            "/board": "digest_board",
            " /看板\u200b": "digest_board",
            "/proxy": "proxy_settings",
            "/代答\u00a0": "proxy_settings",
            "/settings": "bridge_settings",
            "/Settings": "bridge_settings",
            "/设置": "bridge_settings",
            "/p": "project_talk_picker",
            "/负责人": "project_talk_picker",
        }
        for raw, expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(app_manifest.slash_key(raw), expected)

        non_matches = (
            "", "/", "settings", "设置", "/settings 改模型", "/settings\n第二行",
            "/settings/sub", "/absolute/work/project", "/compact", "/goal", "/pair 123456",
            "/help", "帮我打开 /settings", None, 123,
        )
        for raw in non_matches:
            with self.subTest(raw=raw):
                self.assertEqual(app_manifest.slash_key(raw), "")


class SlashSyncTests(unittest.TestCase):
    def _item(self, spec, *, desc=None, icon_key=None):
        text = spec.description if desc is None else desc
        return {
            "command_id": "cmd_" + spec.command,
            "command": spec.command,
            "description": {"default_value": text, "i18n": {"zh_cn": text, "en_us": spec.en_description}},
            "icon": {"icon_key": icon_key or spec.icon_key},
        }

    def test_sync_creates_missing_updates_drifted_and_preserves_other_commands(self):
        specs = {s.command: s for s in app_manifest.SLASH_COMMANDS}
        existing = [
            self._item(specs["p"], desc="旧说明"),
            {"command_id": "cmd_custom", "command": "custom", "description": {"default_value": "用户自定义"}},
        ]
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            if "+slash-command-list" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": existing}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                return subprocess.CompletedProcess(
                    argv, 0, json.dumps({"ok": True, "data": {"command_id": "new_" + cmd, "command": cmd}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        with mock.patch.object(app_manifest, "proxy_sender", return_value=False):
            result = slash_commands.sync("covey", {"COVEY_PROJECTS": "1"}, runner=runner)

        self.assertTrue(result["ok"])
        self.assertEqual(result["wanted"], ["p", "report"])
        self.assertEqual(result["unchanged"], [])
        self.assertEqual(result["synced"], ["p", "report"])
        self.assertEqual(result["failed"], [])
        self.assertEqual(len(calls), 3)  # 1 list + 2 creates (p, report); custom untouched.
        for write_argv in calls[1:]:
            self.assertIn("--force", write_argv)
            self.assertIn("--as", write_argv)
            self.assertEqual(write_argv[write_argv.index("--icon-key") + 1],
                             specs[write_argv[write_argv.index("--command") + 1]].icon_key)
            self.assertFalse(any("delete" in part for part in write_argv))

    def test_sync_makes_zero_writes_when_everything_already_matches(self):
        specs = {s.command: s for s in app_manifest.SLASH_COMMANDS}
        existing = [self._item(specs["p"]), self._item(specs["report"])]
        calls = []

        def runner(argv, **kwargs):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": existing}}), "")

        with mock.patch.object(app_manifest, "proxy_sender", return_value=False):
            result = slash_commands.sync("covey", {"COVEY_PROJECTS": "1"}, runner=runner)

        self.assertTrue(result["ok"])
        self.assertEqual(result["synced"], [])
        self.assertEqual(result["unchanged"], ["p", "report"])
        self.assertEqual(len(calls), 1)

    def test_sync_tolerates_missing_scope_and_older_lark_cli(self):
        no_scope = lambda argv, **kw: subprocess.CompletedProcess(
            argv, 1, json.dumps({"ok": False, "error": {"code": 99991672, "message": "Access denied: missing scope"}}), "")
        old_cli = lambda argv, **kw: subprocess.CompletedProcess(
            argv, 1, "", 'Error: unknown command "+slash-command-list" for "lark-cli application"')

        with mock.patch.object(app_manifest, "proxy_sender", return_value=False):
            r1 = slash_commands.sync("covey", {}, runner=no_scope)
            r2 = slash_commands.sync("covey", {}, runner=old_cli)
        self.assertEqual((r1["ok"], r1["error"]), (False, "no_scope"))
        self.assertEqual((r2["ok"], r2["error"]), (False, "unsupported"))

    def test_sync_with_menu_slash_off_deletes_legacy_four_and_preserves_p_dynamic_and_custom(self):
        specs = {s.command: s for s in app_manifest.SLASH_COMMANDS}
        online = [
            self._item(specs["usage"]),
            self._item(specs["board"]),
            self._item(specs["proxy"]),
            self._item(specs["settings"]),
            {"command_id": "cmd_dyn", "command": "p_demo_1234", "description": {"default_value": "找 演示 负责人"}},
            {"command_id": "cmd_custom", "command": "custom", "description": {"default_value": "用户自定义"}},
        ]
        deleted_ids = []
        created = []

        def runner(argv, **kwargs):
            if "+slash-command-list" in argv:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"items": list(online)}}), "")
            if "+slash-command-create" in argv:
                cmd = argv[argv.index("--command") + 1]
                created.append(cmd)
                online.append(self._item(specs[cmd]))
                return subprocess.CompletedProcess(
                    argv, 0, json.dumps({"ok": True, "data": {"command_id": "cmd_" + cmd, "command": cmd}}), "")
            if "+slash-command-delete" in argv:
                cid = argv[argv.index("--command-id") + 1]
                deleted_ids.append(cid)
                online[:] = [row for row in online if row.get("command_id") != cid]
                return subprocess.CompletedProcess(argv, 0, json.dumps({"ok": True, "data": {"command_id": cid}}), "")
            raise AssertionError(f"unexpected argv: {argv}")

        env = {"COVEY_PROJECTS": "1"}
        with mock.patch.object(app_manifest, "proxy_sender", return_value=True):
            first = slash_commands.sync("covey", env, runner=runner)
            second = slash_commands.sync("covey", env, runner=runner)

        self.assertTrue(first["ok"])
        self.assertEqual(first["wanted"], ["p", "report"])
        self.assertEqual(first["synced"], ["p", "report"])
        self.assertEqual(first["deleted"], ["usage", "board", "proxy", "settings"])
        self.assertEqual(created, ["p", "report"])
        self.assertEqual(deleted_ids, ["cmd_usage", "cmd_board", "cmd_proxy", "cmd_settings"])
        self.assertEqual([row["command"] for row in online], ["p_demo_1234", "custom", "p", "report"])
        self.assertTrue(second["ok"])
        self.assertEqual((second["synced"], second["unchanged"], second["deleted"]), ([], ["p", "report"], []))


class SlashRoutingTests(UnifiedCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}))
        self.menu_calls = []
        self.butler_calls = []
        self.topic_calls = []
        self.sent_ids = iter([f"om_card_{i}" for i in range(1, 20)])
        self.keys = ("weekly_usage", "digest_board", "proxy_settings", "bridge_settings", "project_talk_picker")
        self.app.menu.actions = {
            key: (lambda k: lambda ctx, chat, source, shown: (
                self.menu_calls.append((k, chat, source)), shown(next(self.sent_ids))))(key)
            for key in self.keys
        }
        self.app.project_slash.handle_event = lambda *args, **kwargs: False
        self.app.butler.handle_event = lambda ctx, event, owner: self.butler_calls.append(event["message_id"]) or False
        self.app.topics.route_or_refuse = lambda ctx, event: (self.topic_calls.append(event["message_id"]), None)[1]

    def send(self, content, *, mid="m1", chat_id="oc_dm", chat_type="p2p", sender="owner", **extra):
        event = {"chat_id": chat_id, "chat_type": chat_type, "sender_type": "user", "sender_id": sender,
                 "message_id": mid, "content": content, **extra}
        self.app.handle_event(event, self.ctx)

    def test_owner_dm_project_slash_opens_picker_while_retired_menu_slashes_go_to_butler(self):
        self.send("/p", mid="m1")
        self.send(json.dumps({"text": "/负责人 "}), mid="m2", message_type="text")
        self.send("/settings", mid="m3")
        self.send("/board", mid="m4")
        self.send("/用量\u200b", mid="m5")
        self.send("/代答", mid="m6")
        self.assertEqual(self.menu_calls, [
            ("project_talk_picker", "oc_dm", "m1"),
            ("project_talk_picker", "oc_dm", "m2"),
        ])
        self.assertEqual(self.butler_calls, ["m3", "m4", "m5", "m6"])
        self.assertEqual(self.topic_calls, ["m3", "m4", "m5", "m6"])

    def test_repeated_slash_command_sends_fresh_card_and_recalls_previous_and_dedups_message_id(self):
        self.send("/p", mid="m1")
        self.send("/p", mid="m1")  # Duplicate delivery of same message_id: skipped.
        self.assertEqual(len(self.menu_calls), 1)
        self.send("/p", mid="m2")  # New /p message: fresh card, recalls om_card_1.
        self.assertEqual(len(self.menu_calls), 2)
        self.app.messenger.recall.assert_called_once_with(self.ctx.profile, "om_card_1")

    def test_threads_quotes_attachments_args_paths_and_other_slash_messages_are_not_intercepted(self):
        self.send("/p", mid="m_thread", thread_id="omt_1")
        self.send("/p", mid="m_reply", reply_to="om_prev")
        self.send("/p", mid="m_parent", parent_id="om_prev")
        self.send("/p", mid="m_root", root_id="om_root")
        self.send("/p", mid="m_img", message_type="image")
        self.send(json.dumps({"text": "/p ![Image](img_v3_0123456789abcdef)"}), mid="m_attach")
        self.send("/p 帮我改模型", mid="m_args")
        self.send("/absolute/work/project", mid="m_path")
        self.send("/compact", mid="m_other")
        self.assertEqual(self.menu_calls, [])
        self.assertEqual(len(self.butler_calls), 9)

    def test_disabled_menu_command_is_not_intercepted(self):
        del self.app.menu.actions["project_talk_picker"]
        self.send("/p", mid="m1")
        self.assertEqual(self.menu_calls, [])
        self.assertEqual(self.butler_calls, ["m1"])

    def test_retired_four_never_intercept_while_project_picker_stays_active(self):
        with mock.patch.dict("os.environ", {"COVEY_PROJECTS": "1"}):
            for idx, text in enumerate(("/usage", "/board", "/proxy", "/settings", "/设置"), start=1):
                self.send(text, mid=f"m_off_{idx}")
            self.send("/p", mid="m_p")
        self.assertEqual(self.menu_calls, [("project_talk_picker", "oc_dm", "m_p")])
        self.assertEqual(self.butler_calls, ["m_off_1", "m_off_2", "m_off_3", "m_off_4", "m_off_5"])

    def test_stranger_and_team_group_never_open_menu_and_personal_group_passes_retired_slashes_to_butler(self):
        # Stranger in DM is refused by access.admit.
        self.send("/p", mid="m_stranger", sender="ou_stranger")
        self.assertEqual(self.menu_calls, [])

        # Active team group: even the owner's @bot /p must not open the picker in a team chat.
        self.app.runtime.access.identify(app_id="cli_bot", bot_open_id="ou_bot")
        write_json(group_path(self.ctx.state_dir, "oc_team"), {"chat_id": "oc_team", "active": True, "external": False})
        mention = [{"id": "ou_bot", "key": "@_user_1", "name": "Covey"}]
        self.send("@_user_1 /p", mid="m_team_owner", chat_id="oc_team", chat_type="group",
                  sender="owner", mentions=mention)
        self.send("@_user_1 /p", mid="m_team_member", chat_id="oc_team", chat_type="group",
                  sender="ou_colleague", mentions=mention)
        self.assertEqual(self.menu_calls, [])

        # Personal group: retired menu slashes go to butler, /p is DM-only too or check menu action.
        self.app.runtime.access.spaces = spaces.Settings(personal_groups=frozenset({"oc_personal"}))
        self.send("@_user_1 /settings", mid="m_pg1", chat_id="oc_personal", chat_type="group",
                  sender="owner", mentions=mention)
        self.send("@_user_1 /board", mid="m_pg2", chat_id="oc_personal", chat_type="group",
                  sender="owner", mentions=mention)
        self.send("@_user_1 /proxy", mid="m_pg3", chat_id="oc_personal", chat_type="group",
                  sender="owner", mentions=mention)
        self.assertEqual(self.menu_calls, [])
        self.assertEqual(self.butler_calls[-3:], ["m_pg1", "m_pg2", "m_pg3"])


class AppCheckSlashTests(unittest.TestCase):
    def test_apply_syncs_slash_commands_without_needing_playwright_when_app_needs_no_console_changes(self):
        args = SimpleNamespace(profile="covey", app_id="cli_x", review=False, python="", login_from="", work="")
        synced = {"ok": True, "error": "", "detail": "", "wanted": ["usage", "settings"],
                  "synced": ["usage", "settings"], "unchanged": [], "failed": []}
        out = io.StringIO()
        with mock.patch.object(slash_commands, "sync", return_value=synced) as sync_mock, \
                mock.patch.object(app_check, "survey", return_value=({"version": "1.0.2"}, [], [])), \
                mock.patch.object(app_check, "playwright_python", side_effect=AssertionError("browser not needed")), \
                redirect_stdout(out):
            code = app_check.apply(args)
        self.assertEqual(code, app_check.NOTHING)
        sync_mock.assert_called_once_with("covey")
        self.assertIn("斜杠命令已注册：/usage、/settings", out.getvalue())

    def test_check_reports_missing_slash_commands_in_json(self):
        args = SimpleNamespace(profile="covey", app_id="cli_x", review=False, json=True)
        out = io.StringIO()
        missing_specs = [app_manifest.SLASH_COMMANDS[0]]
        with mock.patch.object(app_check, "survey", return_value=({"version": "1.0.2"}, [], [])), \
                mock.patch.object(slash_commands, "missing", return_value=(missing_specs, "")), \
                redirect_stdout(out):
            code = app_check.check(args)
        self.assertEqual(code, app_check.SOMETHING)
        report = json.loads(out.getvalue())
        self.assertEqual(report["offer"], [])
        self.assertEqual(report["slash_missing"], ["usage"])

    def test_apply_prints_deleted_retired_slash_commands(self):
        args = SimpleNamespace(profile="covey", app_id="cli_x", review=False, python="", login_from="", work="")
        synced = {"ok": True, "error": "", "detail": "", "wanted": ["p"],
                  "synced": [], "unchanged": ["p"], "deleted": ["usage", "board"], "failed": []}
        out = io.StringIO()
        with mock.patch.object(slash_commands, "sync", return_value=synced), \
                mock.patch.object(app_check, "survey", return_value=({"version": "1.0.2"}, [], [])), \
                redirect_stdout(out):
            code = app_check.apply(args)
        self.assertEqual(code, app_check.NOTHING)
        self.assertIn("斜杠命令已移除：/usage、/board", out.getvalue())
        self.assertNotIn("没有要补的", out.getvalue())


if __name__ == "__main__":
    unittest.main()
